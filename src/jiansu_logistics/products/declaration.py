"""领星商品档案的报关信息 → Customs 默认行/页面预填。

领星字段(批取商品详情 raw_json):
  declaration.customs_export_name / customs_import_name  报关品名
  bg_customs_export_name / bg_customs_import_name
  declaration.customs_declaration_hs_code / bg_export_hs_code / bg_import_hs_code
  declaration.customs_import_price / bg_customs_import_price
"""
from decimal import Decimal, InvalidOperation


def _num(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None


def declaration_from_product(product) -> dict:
    """返回 {name_cn, hs_code, price, currency};缺的给空串/None。"""
    if not product:
        return {"name_cn": "", "hs_code": "", "price": None, "currency": ""}
    raw = getattr(product, "raw_json", None) or {}
    d = raw.get("declaration") or {}
    name = (d.get("customs_export_name") or d.get("customs_import_name")
            or raw.get("bg_customs_export_name") or raw.get("bg_customs_import_name")
            or "").strip()
    hs = (d.get("customs_declaration_hs_code")
          or raw.get("bg_export_hs_code") or raw.get("bg_import_hs_code") or "").strip()
    price = _num(d.get("customs_import_price") or raw.get("bg_customs_import_price") or 0)
    if price is not None and price <= 0:
        price = None
    currency = (d.get("customs_import_price_currency") or raw.get("currency") or "").strip()
    return {"name_cn": name, "hs_code": hs, "price": price, "currency": currency}


def declaration_complete(dec: dict) -> bool:
    return bool(dec.get("name_cn") and dec.get("hs_code") and dec.get("price") is not None)
