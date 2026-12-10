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
from django.utils import timezone

from jiansu_logistics.carriers.models import Carrier
from jiansu_logistics.products.extraction import country_from_name

from .models import Quote, QuoteSource
from .raw_common import is_europe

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
        if any(k in h for k in ("物流商", "承运商", "货代名称", "物流服务商")):
            cols["carrier"] = i
        elif "渠道" in h:
            score = _channel_score(h)
            (lingxing if score < 0 else originals).append((score, i, h))
        elif "时效" in h:
            cols["transit"] = i
        m = WEIGHT_RE.search(h)
        if m:
            cols["weights"][int(m.group(1))] = i
        if any(k in h for k in ("币种", "currency")):
            cols["currency"] = i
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


def _detect_currency(vals: list[str], sheet: str, country: str) -> str:
    joined = " ".join(vals) + " " + sheet
    for word, code in (("英镑", "GBP"), ("GBP", "GBP"), ("美元", "USD"),
                       ("USD", "USD"), ("欧元", "EUR"), ("EUR", "EUR"),
                       ("人民币", "CNY"), ("RMB", "CNY")):
        if word in joined:
            return code
    return "CNY"


def _original_from_channel(channel: str) -> str:
    """渠道列只有领星命名时,从末尾括号里回抽货代原渠道名。"""
    m = re.search(r"[（(]([^（）()]+)[）)]\s*$", channel or "")
    return m.group(1).strip() if m else ""


def parse_workbook(path: Path, country: str) -> tuple[list[dict], dict]:
    """返回 (Quote 字段 dict 列表, 统计)。

    2026-12:章节标题/承运商残缺行**不再清空表头**(原实现会把它后面的渠道整段丢掉);
    跳过行计入 stats["skipped"],导入命令必须报出来。
    """
    wb = openpyxl.load_workbook(path, data_only=True)
    out = []
    stats = {"sheets": 0, "rows": 0, "skipped": 0, "sections": 0,
             "skip_samples": []}
    for ws in wb.worksheets:
        stats["sheets"] += 1
        mode = None
        header = None
        cols = None
        currency = "CNY"

        def _skip(reason: str, vals: list[str], sheet: str = ws.title) -> None:
            stats["skipped"] += 1
            if len(stats["skip_samples"]) < 15:
                stats["skip_samples"].append(
                    f"{sheet}: {reason} | " + " | ".join(vals)[:140])

        for row in ws.iter_rows(values_only=True):
            vals = [str(v).strip() if v is not None else "" for v in row]
            joined = " ".join(vals).strip()
            if not joined:
                continue  # 空行只跳过,不清表头
            if "物流商" in joined or "承运商" in joined:
                if "渠道" in joined:
                    header = vals
                    cols = _header_cols(header)
                    if cols.get("_channel_ambiguous"):
                        raise ValueError(
                            f"{ws.title} 有多个原渠道列 {cols['_channel_ambiguous']},"
                            "不猜,请只保留一列或改成标准列名")
                    if not any(k in cols for k in ("carrier", "channel")):
                        header, cols = None, None
                        continue
                    currency = _detect_currency(vals, ws.title, country)
                    m = mode_of(joined)
                    if m != "other":
                        mode = m
                    continue
            filled = [v for v in vals if v]
            if len(filled) <= 2 and "物流商" not in joined:
                m = mode_of(joined)
                if m != "other":
                    mode = m  # 章节标题:只切 mode,保留表头
                stats["sections"] += 1
                continue  # 承运商残缺行也走这里,只跳过本行
            if not header or not cols:
                _skip("无表头/列", vals)
                continue
            ci, chi = cols.get("carrier"), cols.get("channel")
            oi = cols.get("channel_original")
            if ci is None or chi is None or ci >= len(vals) or chi >= len(vals):
                _skip("缺承运商/渠道列", vals)
                continue
            carrier, channel = vals[ci], vals[chi]
            channel_original = (vals[oi] if oi is not None and oi < len(vals) else "") \
                or _original_from_channel(channel)
            if not carrier or not channel or carrier == "物流商":
                _skip("承运商/渠道为空", vals)
                continue
            t_lo, t_hi = _transit(vals[cols["transit"]] if "transit" in cols else "")
            weights = sorted(cols["weights"].items())
            wrote = 0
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
                    "mode": mode or mode_of(channel) or "other",
                    "country": country,
                    "weight_min": Decimal(w),
                    "weight_max": (Decimal(nxt) - Decimal("0.01")) if nxt else None,
                    "price": price,
                    "currency": currency,
                    "transit_min": t_lo,
                    "transit_max": t_hi,
                    "raw_json": {"sheet": ws.title, "header": header,
                                 "row": vals, "section": mode or ""},
                })
                wrote += 1
            if wrote:
                stats["rows"] += 1
            else:
                _skip("无可解析价格列", vals)
    return out, stats


def retain_two_versions(carrier_names: set[str]) -> int:
    """同一物流商+渠道只留最新两版导入报价(按 QuoteSource.captured_at)。"""
    removed = 0
    for name in carrier_names:
        carrier = Carrier.objects.filter(name=name).first()
        if not carrier:
            continue
        pairs = (Quote.objects.filter(
            carrier=carrier, source__kind__in=("excel", "bot"),
        ).values_list("country", "channel", "channel_original").distinct())
        groups: dict[tuple, list[tuple[str, str]]] = {}
        for cty, channel, original in pairs:
            # 国家必须在键里:泛欧同名渠道(德/法/英/西各一份)不是"同渠道多版本"
            groups.setdefault((cty or "", original or channel), []).append((channel, original))
        for key, members in groups.items():
            cty = key[0]
            ch_cond = Q()
            for channel, original in members:
                ch_cond |= Q(channel=channel, channel_original=original or "")
            cond = Q(country=cty) & ch_cond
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
                    ref: str = "", note: str = "") -> dict:
    """导入一个文件;同 ref 重导整体替换旧行。返回统计(渠道数/行数/跳过数/解析来源)。"""
    path = Path(path)
    country = (country or country_from_name(path.name)).upper()
    rows, stats, parser = [], {"sheets": 0, "rows": 0, "skipped": 0}, ""
    if path.suffix.lower() == ".xlsx":
        try:
            rows, stats = parse_workbook(path, country)
            parser = "排名表"
        except Exception:
            rows = []
    if not rows:
        from .raw_importer import parse_raw_quote
        rows = parse_raw_quote(path)
        parser = "货代源表"
        stats = {"sheets": 0, "rows": len(rows), "skipped": 0}
    dropped = [r for r in rows if not is_europe(r.get("country"))]
    rows = [r for r in rows if is_europe(r.get("country"))]
    stats["non_europe"] = len(dropped)
    if not rows:
        raise ValueError(f"没解析到欧洲报价行(非欧国家已忽略): {path}")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    src, _ = QuoteSource.objects.update_or_create(
        ref=ref or str(path.resolve()),
        defaults={"kind": kind, "sha256": sha, "note": note or path.name,
                      "captured_at": timezone.now()})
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
    return {"written": len(objs), "channels": len({(o.carrier_id, o.channel, o.channel_original, o.country)
                                                   for o in objs}),
            "parser": parser, **stats}
