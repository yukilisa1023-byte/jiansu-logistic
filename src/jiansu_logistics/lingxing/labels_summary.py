"""货唛文字摘要:按箱顺序压缩同货物连续箱号。"""


def goods_by_box(boxes: list[dict], name_by_sku: dict[str, str]) -> str:
    """boxes=[{box_id, products:[{sku}]}]; 输出「蓝1-2箱、银3箱」。"""
    ordered = sorted(boxes or [], key=lambda b: str(b.get("box_id") or ""))
    groups = []
    for idx, box in enumerate(ordered, 1):
        names = []
        for p in box.get("products") or []:
            name = name_by_sku.get(p.get("sku") or "") or p.get("sku") or ""
            if name and name not in names:
                names.append(name)
        key = "+".join(names) if names else "-"
        if groups and groups[-1]["key"] == key and groups[-1]["end"] == idx - 1:
            groups[-1]["end"] = idx
        else:
            groups.append({"key": key, "start": idx, "end": idx})
    parts = []
    for g in groups:
        span = (f"{g['start']}箱" if g["start"] == g["end"]
                else f"{g['start']}-{g['end']}箱")
        parts.append(f"{g['key']}{span}")
    return "、".join(parts)
