"""货代单票导入单生成器(第④步 货代表单)。

移植自 meayll-kol/influencers/ydt_form.py(坐标逐格核对过)。差异:
- 报关字段按 SKU 从 products.Customs 取(SKU×货代×国家);缺任何一 SKU 的报关行直接报错,不猜
- 明细行 = 一箱多行(混装箱展开);箱号/尺寸/重量来自领星 listShipmentBoxes(与模板同口径)
- 收件人 = 已确认分仓方案的 address 块,直接填值;模板空着的收件人格不补
- 不做 WPS 公式重算(openpyxl 直写值);DISPIMG 嵌入图片格清掉(平台拒收)
"""
import re
from decimal import Decimal
from pathlib import Path

import openpyxl

from django.conf import settings

TEMPLATE_DIR = Path(settings.BASE_DIR) / "data" / "templates"
OUT_DIR = Path(settings.BASE_DIR) / "data" / "forms"

# 明细列序同 meayll: box/cn/en/hs/use/unit/qty/price/brand/material/model/url/unit_kg/bw/bl/bd/bh
LAYOUTS = {
    "运达通": {
        "template": "ydt_real.xlsx",
        "head": {"order": "B4", "customs": "F4", "channel": "B5", "vat": "F5",
                 "eori": "F6", "name": "B7", "company": "F7", "addr1": "B8",
                 "phone": "F8", "addr2": "B9", "city": "B10", "state": "B11",
                 "zip": "B12", "country": "B13", "remark": "F11",
                 "warehouse": "B6", "box_count": "B14"},
        "detail_start": 16,
        "cols": {"box": "A", "cn": "B", "en": "C", "hs": "D", "use": "E",
                 "unit": "F", "qty": "G", "price": "H", "brand": "I",
                 "material": "J", "model": "L", "url": "M", "unit_kg": "N",
                 "bw": "O", "bl": "P", "bd": "Q", "bh": "R"},
        "defaults": {"customs": "买单报关", "channel": "欧盟卡航-包税"},
    },
    "欧克": {
        "template": "ouke_real.xlsx",
        "head": {"order": "B1", "channel": "B2", "warehouse": "B3", "name": "B4",
                 "company": "B5", "addr1": "B6", "addr2": "B7", "city": "B9",
                 "state": "B10", "zip": "B11", "country": "B12", "phone": "B13",
                 "customs": "F6", "vat": "F10", "eori": "F11",
                 "remark": "F13", "box_count": "B16"},
        "detail_start": 18,
        "cols": {"box": "A", "bw": "B", "bl": "C", "bd": "D", "bh": "E",
                 "en": "F", "cn": "G", "price": "H", "qty": "I",
                 "material": "J", "hs": "K", "use": "L", "brand": "M",
                 "model": "N", "url": "O"},
        "defaults": {"customs": "买单报关", "channel": None},
    },
    "百易": {
        "template": "baiyi_template.xlsx",
        "head": {"order": "B1", "channel": "B2", "warehouse": "B3", "name": "B4",
                 "company": "B5", "addr1": "B6", "addr2": "B7", "addr3": "B8",
                 "city": "B9", "state": "B10", "zip": "B11", "country": "B12",
                 "phone": "B13", "email": "B14", "box_count": "B16",
                 "customs": "F6", "vat": "F9", "eori": "F10", "remark": "F13"},
        "detail_start": 18,
        "cols": {"box": "A", "bw": "B", "bl": "C", "bd": "D", "bh": "E",
                 "en": "F", "cn": "G", "price": "H", "qty": "I",
                 "qty_total": "J", "material": "K", "hs": "L", "use": "M",
                 "brand": "N", "model": "O", "url": "P", "url_price": "Q",
                 "unit_kg": "S", "amount": "T", "cube": "U", "net_kg": "V"},
        "defaults": {"customs": "买单报关", "channel": None},
    },
    "第一卡航": {
        "template": "diyikahang_template.xlsx",
        "head": {"order": "B1", "channel": "B2", "warehouse": "B3", "name": "B4",
                 "company": "B5", "addr1": "B6", "addr2": "B7", "addr3": "B8",
                 "city": "B9", "state": "B10", "zip": "B11", "country": "B12",
                 "phone": "B13", "email": "B14", "box_count": "B16",
                 "tax": "F6", "customs": "F7", "vat": "F10", "eori": "F11",
                 "insurance": "F14", "currency": "F15", "remark": "F16"},
        "detail_start": 18,
        "cols": {"box": "A", "bw": "B", "bl": "C", "bd": "D", "bh": "E",
                 "en": "F", "cn": "G", "price": "H", "qty": "I",
                 "material": "J", "hs": "K", "use": "L", "brand": "M",
                 "amount": "N", "url": "O", "unit_kg": "P"},
        "defaults": {"customs": "买单报关", "tax": "包税", "channel": None},
    },
}

PER_BOX_COLS = ("box", "qty", "qty_total", "bw", "bl", "bd", "bh",
                "amount", "cube", "net_kg")
NUMERIC_COLS = ("qty", "qty_total", "price", "unit_kg", "bw", "bl", "bd", "bh",
                "amount", "cube", "net_kg", "url_price")
ADDR_FIELDS = ("name", "company", "addr1", "addr2", "addr3",
               "city", "state", "zip", "country", "phone", "email")


def _num(v):
    try:
        d = Decimal(str(v))
        return int(d) if d == d.to_integral_value() else float(d)
    except Exception:
        return v


def strip_dispimg(ws) -> int:
    cleared = 0
    for row in ws.iter_rows():
        for c in row:
            if isinstance(c.value, str) and "DISPIMG" in c.value.upper():
                c.value = None
                cleared += 1
    return cleared


def _clear_rows(ws, cols: dict, start: int, keep: int, extra: int = 60) -> None:
    last_col = max(c for c in cols.values())
    for r in range(start, start + keep + extra):
        for col in range(1, openpyxl.utils.column_index_from_string(last_col) + 1):
            cell = ws.cell(row=r, column=col)
            if r >= start + keep:
                cell.value = None
            cell.hyperlink = None


def inherited_detail(ws, cols: dict, start: int) -> dict:
    """模板首行 = 报关静态默认值,只在模板有值时继承。"""
    out = {}
    for key, cell in cols.items():
        if key in PER_BOX_COLS:
            continue
        v = ws[f"{cell}{start}"].value
        if v not in (None, ""):
            out[key] = v
    return out


def customs_row_for(sku: str, provider: str, country: str):
    """(SKU×货代×国家) 报关行;国家不符时退该 SKU 该货代的唯一一条,多条又不唯一定不可猜。"""
    from jiansu_logistics.products.models import Customs
    qs = Customs.objects.filter(sku=sku, provider=provider)
    if not qs.exists():
        return None, f"{sku} 没有 {provider} 的报关行"
    exact = qs.filter(country=country) if country else qs.none()
    if exact.exists():
        return exact.first(), None
    if country:
        return None, f"{sku} 在 {provider}/{country} 没有报关行(有此货代其他国家:{list(qs.values_list('country',flat=True))})"
    if qs.count() == 1:
        return qs.first(), None
    return None, f"{sku} 在 {provider} 有多国报关行 {list(qs.values_list('country', flat=True))},指定 --country"


def build_form(provider: str, fba: str, boxes: list[dict], address: dict,
               warehouse_code: str = "", channel: str = "", country: str = "",
               template: str = "", out: Path | None = None) -> Path:
    """生成货代单票导入单,返回输出路径。缺报关行抛 ValueError(不猜)。"""
    if provider not in LAYOUTS:
        raise ValueError(f"不支持的货代 {provider},可选 {list(LAYOUTS)}")
    lay = LAYOUTS[provider]
    tpl = TEMPLATE_DIR / (template or lay["template"])
    if not tpl.exists():
        raise ValueError(f"模板不存在: {tpl}")
    wb = openpyxl.load_workbook(tpl)
    ws = wb["模板"] if "模板" in wb.sheetnames else wb[wb.sheetnames[0]]
    h, cols, start = lay["head"], lay["cols"], lay["detail_start"]

    # 报关行先全查齐,缺一个就停
    from jiansu_logistics.products.models import Customs  # noqa: F401
    customs_by_sku = {}
    missing = []
    for b in boxes:
        for p in b.get("products") or []:
            sku = p.get("sku") or ""
            if sku and sku not in customs_by_sku:
                row, err = customs_row_for(sku, provider, country)
                if err:
                    missing.append(err)
                else:
                    customs_by_sku[sku] = row
    if missing:
        raise ValueError("报关行不全,停止生成:\n  " + "\n  ".join(sorted(set(missing))))

    # 头部
    from jiansu_logistics.products.models import Customs
    vals = {
        "order": fba, "customs": lay["defaults"].get("customs") or "",
        "channel": channel or lay["defaults"].get("channel") or "",
        "warehouse": warehouse_code or "",
        "name": address.get("name") or address.get("shipperName") or "",
        "company": address.get("companyName") or "",
        "addr1": address.get("addressLine1") or "",
        "addr2": address.get("addressLine2") or "",
        "addr3": address.get("addressLine3") or "",
        "city": address.get("city") or "",
        "state": address.get("stateOrProvinceCode") or "",
        "zip": address.get("postalCode") or "",
        "country": address.get("countryCode") or "",
        "phone": address.get("phoneNumber") or "",
        "email": address.get("email") or "",
        "box_count": len(boxes),
    }
    for key, cell in h.items():
        v = vals.get(key)
        if v in (None, ""):
            continue
        if key in ADDR_FIELDS and ws[cell].value in (None, ""):
            continue  # 模板空着的收件人格不补
        ws[cell] = v
    ws[h["box_count"]] = len(boxes)

    # 明细:一箱每个 SKU 一行
    base = inherited_detail(ws, cols, start)
    _clear_rows(ws, cols, start, keep=0)
    r = start
    for b in boxes:
        for p in b.get("products") or []:
            c = customs_by_sku.get(p.get("sku") or "")
            row = dict(base)
            if c:
                row.update({
                    "cn": c.name_cn or base.get("cn", ""),
                    "hs": c.hs_code or base.get("hs", ""),
                    "material": c.material or base.get("material", ""),
                    "use": c.usage or base.get("use", ""),
                    "brand": c.brand or base.get("brand", ""),
                    "model": c.model or base.get("model", ""),
                    "price": c.price if c.price is not None else base.get("price"),
                    "url": c.link or base.get("url", ""),
                })
            row.update({
                "box": b.get("box_id") or "",
                "qty": p.get("quantity"),
                "qty_total": p.get("quantity"),
                "bw": b.get("weight"), "bl": b.get("length"),
                "bd": b.get("width"), "bh": b.get("height"),
            })
            for key, cell in cols.items():
                v = row.get(key)
                if v not in (None, ""):
                    ws[f"{cell}{r}"] = _num(v) if key in NUMERIC_COLS else v
            r += 1

    cleared = strip_dispimg(ws)
    out = Path(out or OUT_DIR / f"{provider}_{fba}.xlsx")
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out
