from decimal import Decimal

from django.db.models import Q

from .models import Quote

GAP = 2
CROSS_SPAN = 8
WEIGHTS = (20, 50, 100)


def tax_of(channel: str) -> str:
    text = channel or ""
    if any(k in text for k in ("自税", "递延", "PVA", "VAT")):
        return "自税/递延"
    if "包税" in text:
        return "包税"
    return ""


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


def tier_rows(country: str, product: str) -> list[dict]:
    """产品下按 (物流商,渠道,方式) 合并 20/50/100 档 → 一行。"""
    grouped: dict[tuple, dict] = {}
    qs = Quote.objects.filter(country=country.upper(), product=product,
                              price__isnull=False).select_related("carrier")
    for q in qs:
        key = (q.carrier.name, q.channel, q.channel_original, q.mode)
        row = grouped.setdefault(key, {
            "mode": q.mode, "prov": q.carrier.name,
            "path": q.channel_original or q.channel,
            "channel_lx": q.channel if q.channel_original else "",
            "time": "", "lo": None, "hi": None,
            "p20": None, "p50": None, "p100": None,
            "tax": tax_of(q.channel),
        })
        if q.transit_min is not None:
            row["lo"] = q.transit_min if row["lo"] is None else min(row["lo"], q.transit_min)
            row["hi"] = q.transit_max if row["hi"] is None else max(row["hi"], q.transit_max)
            row["time"] = (f"{row['lo']}天" if row["lo"] == row["hi"]
                           else f"{row['lo']}-{row['hi']}天")
        w = int(q.weight_min) if q.weight_min is not None else None
        if w in WEIGHTS:
            row[f"p{w}"] = float(q.price)
    return [r for r in grouped.values() if r["lo"] is not None]



def candidates(country: str, weight: float, mode: str = "",
               product: str = "", top: int = 50):
    """按国家+计费重取报价,低到高。"""
    w = Decimal(str(weight))
    qs = Quote.objects.filter(
        country=(country or "").upper(), price__isnull=False, weight_min__lte=w,
    ).filter(Q(weight_max__isnull=True) | Q(weight_max__gte=w))
    if mode:
        qs = qs.filter(mode=mode)
    if product:
        qs = qs.filter(product__icontains=product)
    return qs.select_related("carrier").order_by("price")[:max(1, top)]
