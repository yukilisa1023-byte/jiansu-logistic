"""货唛文字摘要:按箱顺序压缩同货物连续箱号;混装箱列 SKU×数量。"""
import re


def clean_goods_name(name: str) -> str:
    """去掉平台品名里的「牙套类目Vine-」这类前缀。"""
    return re.sub(r"^.*?类目\s*Vine\s*[-－]\s*", "", name or "").strip()


def _box_items(box: dict, name_by_sku: dict[str, str]) -> list[str]:
    qty: dict[str, int] = {}
    for p in box.get("products") or []:
        name = clean_goods_name(name_by_sku.get(p.get("sku") or "")
                                or p.get("sku") or "")
        if not name:
            continue
        n = int(p.get("quantity") or 0)
        qty[name] = qty.get(name, 0) + n
    return [f"{name}×{n}" if n else name for name, n in qty.items()]


def goods_by_box(boxes: list[dict], name_by_sku: dict[str, str]) -> str:
    """boxes=[{box_id, products:[{sku,quantity}]}]; 输出「蓝1-2箱、银3箱」。"""
    ordered = sorted(boxes or [], key=lambda b: str(b.get("box_id") or ""))
    groups = []
    for idx, box in enumerate(ordered, 1):
        items = _box_items(box, name_by_sku)
        key = items[0] if len(items) == 1 else ("混装(" + "+".join(items) + ")")
        if not items:
            key = "-"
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
