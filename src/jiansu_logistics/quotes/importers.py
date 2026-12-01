"""报价 Excel 导入:读「物流渠道产品经济性排名」工作表 → Quote。

表结构(2026-11 输出):
  物流商 | 渠道路径（领星命名） | 时效 | 20KG元/KG | 50KG元/KG | 100KG元/KG | 排名...
每个重量档一条 Quote;原始整行进 raw_json,不丢列。
"""
import hashlib
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

import openpyxl
from django.db.models import Q

from jiansu_logistics.carriers.models import Carrier
from jiansu_logistics.products.extraction import country_from_name

from .models import Quote, QuoteSource

MODE_WORDS = (("空运", "air"), ("海运", "sea"), ("铁路", "rail"),
              ("卡航", "truck"), ("快递", "express"))
WEIGHT_RE = re.compile(r"(\d+)\s*KG\s*元\s*/\s*KG", re.I)
TRANSIT_RE = re.compile(r"(\d+)\s*(?:-\s*(\d+))?")


def mode_of(text: str) -> str:
    for word, code in MODE_WORDS:
        if word in (text or ""):
            return code
    return "other"


def _dec(v):
    try:
        return Decimal(str(v).replace(",", ""))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _transit(text: str) -> tuple[int | None, int | None]:
    m = TRANSIT_RE.search(text or "")
    if not m:
        return None, None
    lo = int(m.group(1))
    return lo, int(m.group(2)) if m.group(2) else lo


def _channel_score(header: str) -> int:
    """货代原渠道名优先;「领星命名/系统命名」只作兜底,不能盖掉原渠道。"""
    h = (header or "").strip()
    if "领星" in h or "系统命名" in h or "标准命名" in h:
        return -1
    if "走货渠道" in h or "渠道名称" in h or h in ("渠道", "服务/渠道", "服务渠道"):
        return 3
    if "渠道" in h:
        return 1
    return 0


def _header_cols(row: list[str]) -> dict:
    cols = {"weights": {}}
    originals, lingxing = [], []
    for i, h in enumerate(row):
        if "物流商" in h:
            cols["carrier"] = i
        elif "渠道" in h:
            score = _channel_score(h)
            (lingxing if score < 0 else originals).append((score, i, h))
        elif "时效" in h:
            cols["transit"] = i
        m = WEIGHT_RE.search(h)
        if m:
            cols["weights"][int(m.group(1))] = i
    if originals:
        best = max(s for s, _, _ in originals)
        top = [c for c in originals if c[0] == best]
        if len(top) > 1:
            cols["_channel_ambiguous"] = [h for _, _, h in top]
        else:
            cols["channel_original"] = top[0][1]
            cols["channel"] = top[0][1]      # 没有领星列时,主渠道也用它
    if lingxing:
        cols["channel"] = lingxing[0][1]     # 有领星命名时,主渠道存领星名
    return cols


def parse_workbook(path: Path, country: str) -> list[dict]:
    """返回 Quote 字段 dict 列表。纯读,不写库。"""
    wb = openpyxl.load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        mode = None
        header = None
        cols = None
        for row in ws.iter_rows(values_only=True):
            vals = [str(v).strip() if v is not None else "" for v in row]
            joined = " ".join(vals).strip()
            if not joined:
                header = None
                cols = None
                continue
            if "物流商" in joined and "渠道" in joined:
                header = vals
                cols = _header_cols(header)
                if cols.get("_channel_ambiguous"):
                    raise ValueError(
                        f"{ws.title} 有多个原渠道列 {cols['_channel_ambiguous']},"
                        "不猜,请只保留一列或改成标准列名")
                if not any(k in cols for k in ("carrier", "channel")):
                    header = None
                continue
            filled = [v for v in vals if v]
            if len(filled) <= 2 and mode_of(joined) != "other" and "物流商" not in joined:
                mode = mode_of(joined)
                header = None
                cols = None
                continue
            if not header or not cols:
                continue
            ci, chi = cols.get("carrier"), cols.get("channel")
            oi = cols.get("channel_original")
            if ci is None or chi is None or ci >= len(vals) or chi >= len(vals):
                continue
            carrier, channel = vals[ci], vals[chi]
            channel_original = vals[oi] if oi is not None and oi < len(vals) else ""
            if not carrier or not channel:
                header = None
                cols = None
                continue
            if carrier == "物流商":
                continue
            t_lo, t_hi = _transit(vals[cols["transit"]] if "transit" in cols else "")
            weights = sorted(cols["weights"].items())
            for idx, (w, col) in enumerate(weights):
                if col >= len(vals):
                    continue
                price = _dec(vals[col])
                if price is None:
                    continue
                nxt = weights[idx + 1][0] if idx + 1 < len(weights) else None
                out.append({
                    "carrier": carrier,
                    "product": ws.title,
                    "channel": channel,
                    "channel_original": channel_original,
                    "mode": mode or "other",
                    "country": country,
                    "weight_min": Decimal(w),
                    "weight_max": (Decimal(nxt) - Decimal("0.01")) if nxt else None,
                    "price": price,
                    "currency": "CNY",
                    "transit_min": t_lo,
                    "transit_max": t_hi,
                    "raw_json": {"sheet": ws.title, "header": header,
                                 "row": vals, "section": mode or ""},
                })
    return out


def retain_two_versions(carrier_names: set[str]) -> int:
    """同一物流商+渠道只留最新两版导入报价(按 QuoteSource.captured_at)。"""
    removed = 0
    for name in carrier_names:
        carrier = Carrier.objects.filter(name=name).first()
        if not carrier:
            continue
        pairs = (Quote.objects.filter(
            carrier=carrier, source__kind__in=("excel", "bot"),
        ).values_list("channel", "channel_original").distinct())
        groups: dict[str, list[tuple[str, str]]] = {}
        for channel, original in pairs:
            groups.setdefault(original or channel, []).append((channel, original))
        for key, members in groups.items():
            cond = Q()
            for channel, original in members:
                cond |= Q(channel=channel, channel_original=original or "")
            src_ids = list(Quote.objects.filter(
                cond, carrier=carrier, source__kind__in=("excel", "bot"),
            ).values_list("source_id", flat=True).distinct())
            versions = list(QuoteSource.objects.filter(id__in=src_ids)
                            .order_by("-captured_at").values_list("id", flat=True))
            keep = set(versions[:2])
            qs = Quote.objects.filter(
                cond, carrier=carrier, source__kind__in=("excel", "bot"),
            ).exclude(source_id__in=keep)
            removed += qs.count()
            qs.delete()
    return removed


def import_workbook(path: Path, country: str = "", kind: str = "excel",
                    ref: str = "", note: str = "") -> int:
    """导入一个文件;同 ref 重导会整体替换旧行。返回写入条数。"""
    path = Path(path)
    country = (country or country_from_name(path.name)).upper()
    rows = []
    if path.suffix.lower() == ".xlsx":
        try:
            rows = parse_workbook(path, country)
        except Exception:
            rows = []
    if not rows:
        from .raw_importer import parse_raw_quote
        rows = parse_raw_quote(path)
    if not rows:
        raise ValueError(f"没解析到报价行: {path}")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    src, _ = QuoteSource.objects.update_or_create(
        ref=ref or str(path.resolve()),
        defaults={"kind": kind, "sha256": sha, "note": note or path.name})
    Quote.objects.filter(source=src).delete()
    carriers: dict[str, Carrier] = {}
    objs = []
    for r in rows:
        name = r.pop("carrier")
        carrier = carriers.get(name) or Carrier.objects.get_or_create(name=name)[0]
        carriers[name] = carrier
        objs.append(Quote(carrier=carrier, source=src, **r))
    Quote.objects.bulk_create(objs)
    retain_two_versions(set(carriers))
    return len(objs)
