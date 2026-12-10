from decimal import Decimal

from django.db.models import Q

from .models import Quote
from .raw_common import EUROPE_CODES

GAP = 2
CROSS_SPAN = 8
WEIGHTS = (20, 50, 100)


def tax_of(channel: str) -> str:
    text = channel or ""
    # 否定写法先判:不包税/不含税 = 自税,不能落到下面被当成包税
    if any(k in text for k in ("不包税", "不含税", "非包税")):
        return "自税/递延"
    if any(k in text for k in ("自税", "递延", "PVA", "VAT")):
        return "自税/递延"
    if "包税" in text:
        return "包税"
    return ""


def quote_tax(q) -> str:
    """报价行税制:渠道/原渠道名 + 原始行所有文本(表头/备注/服务名)一起识别。

    报价表一般会在表头或备注写「包税/自税/递延」,先按原文判定;
    整行都没有线索才按业务口径兜底「自税/递延」(一般比包税便宜)。
    """
    import json as _json
    raw = q.raw_json or {}
    try:
        raw_text = _json.dumps(raw, ensure_ascii=False)
    except (TypeError, ValueError):
        raw_text = str(raw)
    text = f"{q.channel or ''} {q.channel_original or ''} {raw_text}"
    return tax_of(text) or "自税/递延"


def interval_gap(a: dict, b: dict) -> int:
    return max(0, max(a["lo"], b["lo"]) - min(a["hi"], b["hi"]))


def cluster(rows: list[dict]) -> list[dict]:
    """最快可达时效(区间起点) 与簇锚点差 ≤GAP 天;不链式串联。"""
    out = []
    for r in sorted(rows, key=lambda x: (x["lo"], x["hi"])):
        if out and r["lo"] - out[-1]["_lo"] <= GAP:
            out[-1]["rows"].append(r)
        else:
            out.append({"rows": [r], "_lo": r["lo"]})
    for c in out:
        lo = min(x["lo"] for x in c["rows"])
        hi = max(x["hi"] for x in c["rows"])
        c["label"] = f"{lo}天" if lo == hi else f"{lo}-{hi}天"
    return out


def cross_clusters(rows: list[dict]) -> list[dict]:
    """不同运输方式、时效区间相接/重叠(≤GAP) 的组,总跨度 ≤CROSS_SPAN。"""
    n = len(rows)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    edges = []
    for i in range(n):
        for j in range(i + 1, n):
            if rows[i]["mode"] != rows[j]["mode"]:
                g = interval_gap(rows[i], rows[j])
                if g <= GAP:
                    edges.append((g, min(rows[i]["lo"], rows[j]["lo"]), i, j))
    for _g, _lo, i, j in sorted(edges):
        if find(i) == find(j):
            continue
        ri, rj = find(i), find(j)
        members = [rows[k] for k in range(n) if find(k) in (ri, rj)]
        if (max(x["hi"] for x in members) - min(x["lo"] for x in members)) <= CROSS_SPAN:
            union(i, j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(rows[i])
    out = []
    for rs in groups.values():
        if len({x["mode"] for x in rs}) >= 2:
            lo = min(x["lo"] for x in rs)
            hi = max(x["hi"] for x in rs)
            out.append({"rows": rs, "label": f"{lo}天" if lo == hi else f"{lo}-{hi}天"})
    return sorted(out, key=lambda c: min(x["lo"] for x in c["rows"]))


def _ranks(vals):
    uniq = sorted({v for v in vals if v is not None})
    return {v: i + 1 for i, v in enumerate(uniq)}


def _band_price(bands: list[tuple], target: int):
    """重量档→20/50/100KG 价格。

    口径(见 README):21-50 档=20KG、51-100 档=50KG、101+ 档=100KG。
    规则:区间内部优先取本档;正好卡在上界(如 50==hi 且存在 51 起下一档)交给下一档;
    目标低于所有档下限(20 vs 21)取最近上档。
    """
    if not bands:
        return None
    starts = {b[0] for b in bands if b[0] is not None}
    ordered = sorted(bands, key=lambda b: (b[0] is None, b[0]))
    for lo, hi, price in ordered:
        lo = lo or 0
        if lo <= target and (hi is None or target < hi):
            return price
        if hi is not None and target == hi and (hi + 1) not in starts:
            return price
    ceils = [b for b in ordered if b[0] is not None and b[0] >= target]
    if ceils:
        return min(ceils, key=lambda b: b[0])[2]
    return ordered[-1][2]


def tier_rows(country: str, product) -> list[dict]:
    """产品下按 (物流商,渠道,方式) 合并档位 → 一行。

    product=None=全部产品(含通用);""/「通用」=原始货代表通用渠道;
    具体产品=该产品 + 通用行(通用行不区分品类,不能丢)。
    重量按区间映射到 20/50/100;无时效渠道保留,time 标「未知时效」。"""
    grouped: dict[tuple, dict] = {}
    qs = Quote.objects.filter(country=country.upper(), price__isnull=False,
                              country__in=EUROPE_CODES).select_related("carrier")
    if product is None:
        pass
    elif product in ("", "通用"):
        qs = qs.filter(product="")
    else:
        qs = qs.filter(Q(product__icontains=product) | Q(product=""))
    for q in qs:
        key = (q.carrier.name, q.channel, q.channel_original, q.mode)
        row = grouped.setdefault(key, {
            "mode": q.mode, "prov": q.carrier.name,
            "path": q.channel_original or q.channel,
            "channel_lx": q.channel if q.channel_original else "",
            "time": "", "lo": None, "hi": None,
            "p20": None, "p50": None, "p100": None,
            "tax": quote_tax(q), "bands": [],
            "op_fee": q.carrier.op_fee, "currency": q.currency or "CNY",
        })
        if row["currency"] != (q.currency or "CNY"):
            row["currency"] = "MIX"
        if q.transit_min is not None:
            row["lo"] = q.transit_min if row["lo"] is None else min(row["lo"], q.transit_min)
            if q.transit_max is not None:
                row["hi"] = (q.transit_max if row["hi"] is None
                             else max(row["hi"], q.transit_max))
            elif row["hi"] is None:
                row["hi"] = q.transit_min   # 只有下限:按起送天展示,不崩
        if q.weight_min is not None and q.price is not None:
            row["bands"].append((float(q.weight_min),
                                 float(q.weight_max) if q.weight_max is not None else None,
                                 float(q.price)))
    out = []
    for row in grouped.values():
        for w in WEIGHTS:
            row[f"p{w}"] = _band_price(row["bands"], w)
        row["time"] = ((f"{row['lo']}天" if row["lo"] == row["hi"]
                        else f"{row['lo']}-{row['hi']}天") if row["lo"] is not None
                       else "未知时效")
        row["mode_label"] = MODE_LABEL.get(row["mode"], row["mode"])
        row.pop("bands", None)
        out.append(row)
    return out


MODE_ORDER = ["air", "truck", "rail", "sea", "express", "other"]
MODE_LABEL = {"air": "空运", "truck": "卡航", "rail": "铁路",
              "sea": "海运", "express": "快递", "other": "其他"}


def competition_ranks(vals: list) -> dict:
    """并列名次:1 + 比它小的不同值个数(与 Excel 排名口径一致)。"""
    uniq = {v for v in vals if v is not None}
    return {v: 1 + sum(1 for x in uniq if x < v) for v in uniq}


def _rank_rows(rows: list[dict]) -> None:
    """同运输方式、同币种内排名;混币种不互相比。"""
    from collections import defaultdict

    buckets: dict[tuple, list] = defaultdict(list)
    for r in rows:
        buckets[(r["mode"], r.get("currency") or "CNY")].append(r)
    for bucket in buckets.values():
        for w in WEIGHTS:
            ranks = competition_ranks([r.get(f"p{w}") for r in bucket])
            for r in bucket:
                r[f"r{w}"] = ranks.get(r.get(f"p{w}"), "")


def econ_sections(country: str, product: str) -> list[dict]:
    """经济性排名:按运输方式分组,组内按 20KG 价排序,20/50/100 各自并列名次。"""
    rows = tier_rows(country, product)
    out = []
    for mode in MODE_ORDER:
        rs = [r for r in rows if r["mode"] == mode]
        if not rs:
            continue
        _rank_rows(rs)
        rs.sort(key=lambda r: (r["p20"] is None, r["p20"] or 0, r["p50"] or 0))
        out.append({"mode": mode, "label": MODE_LABEL.get(mode, mode),
                    "rows": rs, "n": len(rs)})
    return out


def tier_clusters(country: str, product: str) -> tuple[list, list, list]:
    """时效分层:名次按全产品同运输方式算,再按最快可达 ≤2 天聚簇。"""
    rows = tier_rows(country, product)
    for mode in MODE_ORDER:
        rs = [r for r in rows if r["mode"] == mode]
        if rs:
            _rank_rows(rs)
    known = [r for r in rows if r["lo"] is not None]
    unknown = [r for r in rows if r["lo"] is None]
    return cluster(known), cross_clusters(known), unknown


def candidates(country: str, weight: float, mode: str = "",
               product: str = "", top: int = 50):
    """按国家+计费重取报价,低到高;**按渠道去重**(同渠道多产品行只留最低价)。

    top 语义 = 渠道数,不是行数。product 为空 = 全部(含原始货代表无产品行)。
    """
    w = Decimal(str(weight))
    qs = Quote.objects.filter(
        country=(country or "").upper(), price__isnull=False, weight_min__lte=w,
        country__in=EUROPE_CODES,
    ).filter(Q(weight_max__isnull=True) | Q(weight_max__gte=w))
    if mode:
        qs = qs.filter(mode=mode)
    if product == "通用":
        qs = qs.filter(product="")
    elif product:
        # 具体产品 sheet + 通用货代行都可用(通用行不区分品类)
        qs = qs.filter(Q(product__icontains=product) | Q(product=""))
    best: dict[tuple, Quote] = {}
    for q in qs.select_related("carrier")[:8000]:
        key = (q.carrier_id, q.channel, q.channel_original, q.mode)
        old = best.get(key)
        if old is None or (q.price or 10 ** 9) < (old.price or 10 ** 9):
            best[key] = q
    return sorted(best.values(), key=lambda q: q.price or 10 ** 9)[:max(1, top)]
