"""店铺税号解析:VAT/EORI 按「发货店铺 × 国家」取。

优先级:命令行显式值 > ShopTax 档案 > 调用方已有默认值。
"""
from .models import ShopTax

TAX_FIELDS = ("vat", "eori", "reg_company", "reg_addr", "shop_link")


def lookup(sid=None, shop_name: str = "", country: str = "") -> dict:
    """返回该店铺在该国家的税号字段;查不到返回 {}。"""
    ctry = (country or "").upper().strip()
    if not ctry:
        return {}
    qs = ShopTax.objects.filter(country=ctry)
    hit = None
    if sid:
        hit = qs.filter(sid=sid).first()
    if hit is None and shop_name:
        hit = qs.filter(shop_name=shop_name).first()
    if hit is None and sid and not shop_name:
        from jiansu_logistics.lingxing.models import Seller
        name = Seller.objects.filter(sid=sid).values_list("name", flat=True).first()
        if name:
            hit = qs.filter(shop_name=name).first()
    if not hit:
        return {}
    return {k: getattr(hit, k) or "" for k in TAX_FIELDS}


def resolve(sid=None, shop_name: str = "", country: str = "",
            vat: str = "", eori: str = "") -> tuple[str, str, str]:
    """返回 (vat, eori, 来源说明)。显式值优先,其次档案。"""
    db = lookup(sid, shop_name, country)
    got_vat = vat or db.get("vat", "")
    got_eori = eori or db.get("eori", "")
    has_db = bool(db.get("vat") or db.get("eori"))
    how = "命令行" if vat or eori else ("店铺税号档案" if has_db else "未找到")
    return got_vat, got_eori, how


def _gap_key(sid, shop_name: str, country: str) -> str:
    return f"vat:{sid or shop_name or '-'}:{(country or '').upper()}"


def note_missing(sid, shop_name: str, country: str, context: str = "") -> str:
    """VAT/EORI 暂时缺失 → 记入待认领,提醒找运营补。返回提醒 key。"""
    from .models import Unclaimed
    key = _gap_key(sid, shop_name, country)
    Unclaimed.objects.update_or_create(
        key=key,
        defaults={
            "msku": "",
            "reason": "VAT信息暂时缺失待补充(找运营要)",
            "detail": f"店铺 {shop_name or sid or '-'} / {country or '-'};{context}".strip(";"),
            "seen_in": context or "form_build",
        })
    return key


def clear_missing(sid, shop_name: str, country: str) -> None:
    """档案补齐 VAT+EORI 后清掉提醒。"""
    from .models import Unclaimed
    row = lookup(sid, shop_name, country)
    if row.get("vat") and row.get("eori"):
        Unclaimed.objects.filter(key=_gap_key(sid, shop_name, country)).delete()
