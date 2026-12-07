"""货代单票导入单生成器(第④步 货代表单)。

移植自 meayll-kol/influencers/ydt_form.py(坐标逐格核对过)。差异:
- 报关字段按 SKU 从 products.Customs 取(SKU×货代×国家);缺任何一 SKU 的报关行直接报错,不猜
- 明细行 = 一箱多行(混装箱展开);箱号/尺寸/重量来自领星 listShipmentBoxes(与模板同口径)
- 收件人 = 已确认分仓方案的 address 块,直接填值;模板空着的收件人格不补
- 不做 WPS 公式重算(openpyxl 直写值);DISPIMG 嵌入图片格清掉(平台拒收)
"""
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import openpyxl
from openpyxl.drawing.image import Image as XLImage

from django.conf import settings

from jiansu_logistics.products.extraction import cell_from_raw, en_name_from_raw
from jiansu_logistics.products.invoice_ops import _download_pic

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
                 "company": "B5", "addr1": "B6", "addr2": "B7", "addr3": "B8",
                 "city": "B9",
                 "state": "B10", "zip": "B11", "country": "B12", "phone": "B13",
                 "customs": "F6", "clearance": "F7", "tax": "F8",
                 "vat": "F10", "eori": "F11", "remark": "F13",
                 "currency": "F14", "box_count": "B16"},
        "detail_start": 18,
        "cols": {"box": "A", "bw": "B", "bl": "C", "bd": "D", "bh": "E",
                 "en": "F", "cn": "G", "price": "H", "qty": "I",
                 "material": "J", "hs": "K", "use": "L", "brand": "M",
                 "model": "N", "url": "O"},
        "pic_col": "P",
        "defaults": {"customs": "买单报关", "channel": None},
    },
    "百易": {
        "template": "baiyi_template.xlsx",
        "head": {"order": "B1", "channel": "B2", "warehouse": "B3", "name": "B4",
                 "company": "B5", "addr1": "B6", "addr2": "B7", "addr3": "B8",
                 "city": "B9", "state": "B10", "zip": "B11", "country": "B12",
                 "phone": "B13", "email": "B14", "box_count": "B16",
                 "customs": "F6", "vat": "F9", "eori": "F10", "remark": "F13",
                 "currency": "F14"},
        "detail_start": 18,
        "cols": {"box": "A", "bw": "B", "bl": "C", "bd": "D", "bh": "E",
                 "en": "F", "cn": "G", "price": "H", "qty": "I",
                 "qty_total": "J", "material": "K", "hs": "L", "use": "M",
                 "brand": "N", "model": "O", "url": "P", "url_price": "Q",
                 "unit_kg": "S", "amount": "T", "cube": "U", "net_kg": "V"},
        "pic_col": "R",
        "total_across_boxes": True,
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
                 "amount": "N", "unit_kg": "P"},
        "defaults": {"customs": "买单报关", "tax": "包税", "channel": None},
    },
}

# 申报币种:英国英镑,其余欧元。各家模板写法不同(中文/代码)
CURRENCY_BY_LAYOUT = {
    "欧克": {"GB": "英镑", "*": "欧元"},
    "第一卡航": {"GB": "英镑", "*": "欧元"},
    "百易": {"GB": "GBP", "*": "EUR"},
}

PER_BOX_COLS = ("box", "qty", "qty_total", "bw", "bl", "bd", "bh",
                "amount", "cube", "net_kg")
NUMERIC_COLS = ("qty", "qty_total", "price", "unit_kg", "bw", "bl", "bd", "bh",
                "amount", "cube", "net_kg", "url_price")
ADDR_FIELDS = ("name", "company", "addr1", "addr2", "addr3",
               "city", "state", "zip", "country", "phone", "email")

INVOICE_DIR = Path.home() / "Desktop" / "货件信息"
_DEFAULTS_CACHE: dict[tuple[str, str, str], dict] = {}
# 发票头部字段全部按「标签→右侧值」读:各家模板坐标不同,不能共用一套固定坐标
INVOICE_LABELS = {
    "channel": ("服务", "渠道"),
    "customs": ("报关方式",),
    "clearance": ("清关方式", "清关"),
    "tax": ("交税方式", "税费方式", "税制"),
    "currency": ("申报币种", "币种"),
    "vat": ("VAT号", "VAT"),
    "eori": ("EORI", "EORI号"),
}


def label_value(cells: dict, labels: tuple[str, ...]) -> str:
    """找文字等于 labels 之一的格子,取右侧最近的非空值。"""
    norm = lambda s: re.sub(r"[\s*＊：:]|（[^）]*）|\([^)]*\)", "", str(s))
    for coord, v in cells.items():
        if norm(v) not in labels:
            continue
        col = openpyxl.utils.column_index_from_string(
            re.match(r"[A-Z]+", coord).group(0))
        row = int(re.sub(r"[A-Z]+", "", coord))
        for c in range(col + 1, col + 4):
            hit = cells.get(f"{openpyxl.utils.get_column_letter(c)}{row}")
            if hit not in (None, ""):
                return str(hit)
    return ""


def _sheet_cells(path: Path) -> dict:
    """读第一张表前 20 行,返回 {'A1': value, ...}。xls/xlsx 都认。"""
    out = {}
    if path.suffix.lower() == ".xls":
        import xlrd
        sh = xlrd.open_workbook(str(path)).sheet_by_index(0)
        for r in range(min(sh.nrows, 20)):
            for c in range(min(sh.ncols, 20)):
                v = sh.cell_value(r, c)
                if v not in (None, ""):
                    out[f"{openpyxl.utils.get_column_letter(c + 1)}{r + 1}"] = v
        return out
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[wb.sheetnames[0]]
    for row in ws.iter_rows(max_row=20, max_col=20):
        for cell in row:
            if cell.value not in (None, ""):
                out[cell.coordinate] = cell.value
    return out


def invoice_defaults(provider: str, fba: str) -> dict:
    """同 FBA 已有真发票 → 复用其渠道/税号等头部值(不猜别的渠道)。
    结果按目录+货代+FBA 缓存:一次管线里多票 FBA 不重复扫同一堆历史发票。"""
    key = (str(INVOICE_DIR), provider, fba)
    if key in _DEFAULTS_CACHE:
        return dict(_DEFAULTS_CACHE[key])
    folder = INVOICE_DIR / provider
    if not folder.exists():
        _DEFAULTS_CACHE[key] = {}
        return {}
    hits = []
    for f in sorted(folder.iterdir()):
        if f.suffix.lower() not in (".xls", ".xlsx") or f.name.startswith("~$"):
            continue
        try:
            cells = _sheet_cells(f)
        except Exception:
            continue
        if any(str(v).strip() == fba for v in cells.values()):
            hits.append((f, cells))  # FBA 各家位置不同,扫全表找
    if len(hits) > 1:
        raise ValueError(
            f"同 FBA {fba} 命中 {len(hits)} 份历史发票({', '.join(f.name for f, _ in hits)}),"
            "不能自动选默认值;先清理到只剩一份")
    if not hits:
        _DEFAULTS_CACHE[key] = {}
        return {}
    out = {}
    for k, labels in INVOICE_LABELS.items():
        v = label_value(hits[0][1], labels)
        if v:
            out[k] = v
    _DEFAULTS_CACHE[key] = out
    return dict(out)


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
    """SKU 报关行必须精确命中 (SKU × 规范货代 × 国家);没有就报错人工补,不借别家。"""
    from jiansu_logistics.products.invoice_ops import resolve_customs
    from jiansu_logistics.products.models import Customs
    row = resolve_customs(sku, provider, country)
    if row:
        return row, None
    base = Customs.objects.filter(sku=sku)
    if not base.exists():
        return None, f"{sku} 没有任何报关行"
    have = ", ".join(sorted({f"{p}/{c}" for p, c in
                            base.values_list("provider", "country")})[:6])
    return None, (f"{sku} 没有精确报关行(货代={provider} 国家={country});"
                  f"现有: {have} —— 补精确行,不借别家/别国")


def build_form(provider: str, fba: str, boxes: list[dict], address: dict,
               warehouse_code: str = "", channel: str = "", country: str = "",
               template: str = "", out: Path | None = None,
               header_defaults: dict | None = None, images: bool = True,
               layout_override: dict | None = None,
               image_resolver=None, shop_sid: int | None = None) -> Path:
    """生成货代单票导入单,返回输出路径。缺报关行抛 ValueError(不猜)。"""
    header_defaults = header_defaults or {}
    if layout_override:
        lay = layout_override
    else:
        if provider not in LAYOUTS:
            raise ValueError(f"不支持的货代 {provider},可选 {list(LAYOUTS)}")
        lay = LAYOUTS[provider]
    tpl_path = Path(template or lay["template"])
    tpl = tpl_path if tpl_path.is_absolute() else TEMPLATE_DIR / tpl_path
    if not tpl.exists():
        raise ValueError(f"模板不存在: {tpl}")
    wb = openpyxl.load_workbook(tpl)
    ws = (wb[lay["sheet"]] if lay.get("sheet") in wb.sheetnames
          else wb[wb.sheetnames[0]])
    h, cols, start = lay["head"], lay["cols"], lay["detail_start"]
    ws._images = []          # 模板里的样例图片不能跟发票一起发出去

    # 报关行先全查齐,缺一个就停
    from jiansu_logistics.products.models import Customs  # noqa: F401
    from jiansu_logistics.products.models import Listing
    sku_cache: dict[str, str] = {}

    def sku_of(p: dict) -> str:
        raw = (p.get("sku") or "").strip()
        if raw:
            return raw
        msku = (p.get("msku") or "").strip()
        if not msku:
            return ""
        if msku not in sku_cache:
            qs = Listing.objects.filter(msku=msku, sku__gt="")
            if shop_sid is not None:
                qs = qs.filter(sid=shop_sid)
            skus = {x.sku for x in qs}
            sku_cache[msku] = skus.pop() if len(skus) == 1 else ""
        return sku_cache[msku]

    customs_by_sku = {}
    missing = []
    for b in boxes:
        if not (b.get("products") or []):
            missing.append(f"箱 {b.get('box_id') or '?'} 没有产品明细")
        for p in b.get("products") or []:
            sku = sku_of(p)
            if not sku:
                missing.append(f"msku={p.get('msku') or '?'} 缺 SKU 映射(不猜)")
                continue
            if sku not in customs_by_sku:
                row, err = customs_row_for(sku, provider, country)
                if err:
                    missing.append(err)
                else:
                    customs_by_sku[sku] = row
    if missing:
        raise ValueError("报关行不全,停止生成:\n  " + "\n  ".join(sorted(set(missing))))

    # 头部
    from jiansu_logistics.products.models import Customs
    defaults = lay.get("defaults") or {}
    channel_used = (header_defaults.get("channel") or channel
                    or defaults.get("channel") or "")
    from jiansu_logistics.quotes.analysis import tax_of
    tx = tax_of(channel_used)
    tax_label = ("自税递延" if tx == "自税/递延"
                 else (tx or defaults.get("tax") or ""))
    ctry = (country or address.get("countryCode") or "").upper()
    currency = (CURRENCY_BY_LAYOUT.get(provider) or {}).get(
        "GB" if ctry == "GB" else "*", "")
    # 清关方式跟着税制:递延/自税 = 一般贸易清关;包税 = 买单报关
    clearance = ("一般贸易清关" if tax_label == "自税递延"
                 else ("买单报关" if tax_label == "包税"
                       else defaults.get("clearance", "")))
    vals = {
        "order": fba, "customs": defaults.get("customs") or "",
        "channel": channel_used,
        "tax": tax_label, "clearance": clearance,
        "currency": currency, "remark": "",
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
        if key in header_defaults:          # 同 FBA 真发票的头部值优先(含清空)
            ws[cell] = header_defaults[key] or None
            continue
        v = vals.get(key)
        # 税号/电话/税制/清关/备注绝不留模板样例值(旧票 VAT、包税样例、样例备注)
        if key in ("vat", "eori", "phone", "tax", "clearance", "remark"):
            if key == "phone" and str(v or "").strip() in ("0", "0.0"):
                v = ""
            ws[cell] = v or None
            continue
        if v in (None, ""):
            continue
        ws[cell] = v  # 收件人模板空位也补(已确认分仓地址为准)
    if "box_count" in h:
        ws[h["box_count"]] = len(boxes)

    # 自税递延必须有 VAT/EORI(按店铺绑定),没有来源就停,不生成空税号
    if tax_label == "自税递延":
        missing_tax = [k for k in ("vat", "eori")
                       if k in h and not header_defaults.get(k)]
        if missing_tax:
            raise ValueError(
                f"自税递延缺 {missing_tax}: VAT/EORI 暂时缺失待补充(找运营);"
                "补到 ShopTax/--vat --eori 再生成,不落空税号")

    # 明细:一箱每个 SKU 一行。
    # 模板首行是上一票的样例产品,只继承「单位」这种非产品字段;
    # 品名/HS/价格等一律来自报关行,缺就留空(交给人工核验),绝不拿样例顶。
    base = {k: v for k, v in inherited_detail(ws, cols, start).items() if k == "unit"}
    totals = {}
    if lay.get("total_across_boxes"):
        for b in boxes:
            for p in b.get("products") or []:
                sku = sku_of(p)
                totals[sku] = totals.get(sku, 0) + int(p.get("quantity") or 0)
    _clear_rows(ws, cols, start, keep=0)
    pic_cache: dict[str, Path | None] = {}
    if images and lay.get("pic_col"):
        # 先把带链接的图并发下好(缓存命中直接返回);缺图的留给主线程走本地目录/弹窗
        want: dict[str, str] = {}
        for b in boxes:
            for p in b.get("products") or []:
                key = sku_of(p) or (p.get("msku") or "")
                if key and key not in want:
                    want[key] = p.get("url") or ""
        with ThreadPoolExecutor(max_workers=min(6, len(want) or 1)) as pool:
            got = list(pool.map(_download_pic, want.values()))
        pic_cache.update({k: v for k, v in zip(want, got) if v is not None})
    missing_pics: list[str] = []
    r = start
    for b in boxes:
        for p in b.get("products") or []:
            sku = sku_of(p)
            c = customs_by_sku.get(sku)
            if c is None:
                raise ValueError(f"{sku or p.get('msku') or '?'} 缺报关行,停止生成(不猜)")
            row = dict(base)
            if c:
                row.update({
                    "en": en_name_from_raw(c.raw_json) or base.get("en", ""),
                    "cn": c.name_cn or base.get("cn", ""),
                    "hs": c.hs_code or base.get("hs", ""),
                    "material": c.material or base.get("material", ""),
                    "use": c.usage or base.get("use", ""),
                    "brand": c.brand or base.get("brand", ""),
                    "model": c.model or base.get("model", ""),
                    "price": c.price if c.price is not None else base.get("price"),
                    "url": c.link or base.get("url", ""),
                    # 源表里的销售链接价/单品重量;报关行没有就留空,别继承模板首行的雨伞值
                    "url_price": cell_from_raw(c.raw_json or {}, ("链接销售价格", "销售链接价格")),
                    "unit_kg": cell_from_raw(c.raw_json or {}, ("产品重量",)),
                })
            row.update({
                "box": b.get("box_id") or "",
                "qty": p.get("quantity"),
                "qty_total": totals.get(sku, p.get("quantity")),
                "bw": b.get("weight"), "bl": b.get("length"),
                "bd": b.get("width"), "bh": b.get("height"),
            })
            for key, cell in cols.items():
                v = row.get(key)
                if v not in (None, ""):
                    ws[f"{cell}{r}"] = _num(v) if key in NUMERIC_COLS else v
            if images and lay.get("pic_col"):
                key = sku or (p.get("msku") or "")
                if key not in pic_cache:
                    pic = (image_resolver(sku, p.get("msku") or "", p.get("url") or "")
                           if image_resolver else None)
                    pic_cache[key] = pic
                pic = pic_cache[key]
                if pic:
                    try:
                        im = XLImage(str(pic))
                        im.width, im.height = 72, 72
                        ws.add_image(im, f"{lay['pic_col']}{r}")
                        ws.row_dimensions[r].height = 1.9 / 0.0353
                    except Exception:
                        missing_pics.append(key or "?")
                else:
                    missing_pics.append(key or "?")
            r += 1
    if missing_pics:
        raise ValueError(
            "产品图片缺失/打不开: " + ", ".join(sorted(set(missing_pics)))
            + "(链接没图时用 --pic-dir 指定本地图片目录,或弹窗逐张选;"
              "确实不贴图加 --no-images)")

    cleared = strip_dispimg(ws)
    safe = re.sub(r'[\\/:*?"<>|\s]+', "", f"{provider}_{fba}")
    out = Path(out or OUT_DIR / f"{safe}.xlsx")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    wb.save(tmp)
    tmp.replace(out)
    return out
