"""货代模板扫描:从每家下单表里抠报价/报关行。

模板差异大,原则:能认的字段认出来,认不出的整行进 raw_json —— 不丢数据。
明细首行 = 该模板品类对应的报关行(用户定:报关以模板首行为准,不从产品库造)。
"""
import re
import warnings
from decimal import Decimal, InvalidOperation
from pathlib import Path

COUNTRY_TOKENS = {
    "德国": "DE", "法国": "FR", "英国": "GB", "美国": "US", "意大利": "IT",
    "西班牙": "ES", "波兰": "PL", "荷兰": "NL", "比利时": "BE", "瑞典": "SE", "捷克": "CZ",
}
HEADER_KEYS = {
    "name_cn": ("中文品名", "品名", "货物名称", "名称"),
    "hs_code": ("HS编码", "HS CODE", "HS", "海关编码"),
    "material": ("材质", "材料"),
    "usage": ("用途",),
    "brand": ("品牌",),
    "model": ("型号", "规格型号"),
    "price": ("申报单价", "申报价值", "单价", "售价"),
    "currency": ("币种", "货币"),
    "link": ("链接", "网址", "URL"),
}


def country_from_name(name: str) -> str:
    for token, code in COUNTRY_TOKENS.items():
        if token in (name or ""):
            return code
    # 文件名里的国家码:大小写都认,允许在中间(如 "第一卡航uk0813"、"欧克 UK 5箱")
    m = re.search(r"(?i)(?:^|[^a-z])(de|fr|gb|uk|us|it|es|pl|nl|be|se|cz)(?=[^a-z]|$)",
                  Path(name).stem)
    return {"UK": "GB", "uk": "GB"}.get(m.group(1), m.group(1).upper()) if m else ""


def read_rows(path: Path, limit=40) -> list[list]:
    """读前 limit 行(两维数组,值转 str)。xls 用 xlrd,xlsx 用 openpyxl。"""
    if path.suffix.lower() == ".xls":
        import xlrd
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            sh = xlrd.open_workbook(str(path)).sheet_by_index(0)
            return [[str(sh.cell_value(r, c)) for c in range(sh.ncols)]
                    for r in range(min(sh.nrows, limit))]
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = []
    for i, row in enumerate(ws.iter_rows(max_row=limit, values_only=True)):
        rows.append([str(v) if v is not None else "" for v in row])
    return rows


def _cell(row: list, idx: int) -> str:
    return row[idx].strip() if 0 <= idx < len(row) else ""


def cell_from_raw(raw: dict, keys: tuple[str, ...]) -> str:
    """报关源表里按表头关键词取对应数据格。"""
    header = raw.get("header") or []
    data = raw.get("data") or []
    for i, h in enumerate(header):
        if any(k in str(h) for k in keys):
            return str(data[i]).strip() if i < len(data) and data[i] is not None else ""
    return ""


def en_name_from_raw(raw: dict) -> str:
    """报关源表里找「英文品名」列(原始表头 + 数据行)。"""
    header = raw.get("header") or []
    data = raw.get("data") or []
    for i, h in enumerate(header):
        hu = str(h).upper()
        if ("英文" in str(h) or "ENGLISH" in hu) and ("品名" in str(h) or "NAME" in hu):
            return str(data[i]).strip() if i < len(data) and data[i] is not None else ""
    return ""


def find_header(rows: list[list]) -> int:
    """含 HS 类列且含 品名 类列的行为表头;找不到返回 -1。"""
    for i, row in enumerate(rows[:30]):
        txt = " ".join(row)
        has_hs = any(k in txt.upper() for k in ("HS编码", "HS CODE", "海关编码"))
        has_name = any(k in txt for k in ("品名", "货物名称", "名称"))
        if has_hs and has_name:
            return i
    return -1


def map_fields(header: list, data: list) -> dict:
    """按表头关键词定位列,抠字段。认不出为空串。"""
    out = {k: "" for k in HEADER_KEYS}
    for key, aliases in HEADER_KEYS.items():
        idx = None
        # 按别名优先级找列(申报单价 > 单价 > 售价),不是按表头从左到右
        for a in aliases:
            for i, h in enumerate(header):
                hu = h.strip().upper()
                if not hu:
                    continue
                # 中文品名别被「产品英文品名」先命中(欧克模板英文列在中文列前面)
                if key == "name_cn" and ("英文" in h or "ENGLISH" in hu):
                    continue
                # 售价别拿「链接销售价格」:那不是申报单价
                if key == "price" and ("链接" in h or "URL" in hu or "销售" in h):
                    continue
                if key == "hs_code":
                    match = a.upper() == hu or a.upper() in hu
                else:
                    match = a in h
                if match:
                    idx = i
                    break
            if idx is not None:
                break
        if idx is not None:
            out[key] = _cell(data, idx)
    price = None
    if out["price"]:
        m = re.search(r"-?\d[\d,]*(?:\.\d+)?", out["price"])
        if m:
            try:
                price = Decimal(m.group(0).replace(",", ""))
            except InvalidOperation:
                price = None
    out["price"] = price
    # HS 规范化:Excel 数字单元格会带 ".0";统一取前 8-10 位数字
    m = re.search(r"\d{8,10}", str(out["hs_code"]))
    if m:
        out["hs_code"] = m.group(0)
    else:
        out["hs_code"] = ""
        for v in data:  # 兜底:数据行里 8-10 位纯数字
            m = re.search(r"\d{8,10}", v)
            if m:
                out["hs_code"] = m.group(0)
                break
    return out


BOX_NO_RE = re.compile(r"FBA[0-9A-Z]{9}U\d{6}")


def scan_items(path: Path, provider: str) -> list[dict]:
    """逐行读报关表:每行 = 一条申报明细(品名/HS/单价) + 所在箱号 + 申报数量。

    混款票(一文件多品名)和混单票(一文件多 FBA)都靠行内箱号+数量对到箱子里的 SKU,
    scan_file 只取首行, 逐行解析用它。
    """
    rows = read_rows(path, limit=500)
    hi = find_header(rows)
    if hi < 0:
        return []
    header = rows[hi]

    def col(*keys: str) -> int | None:
        for i, h in enumerate(header):
            if any(k in str(h) for k in keys):
                return i
        return None

    box_i = col("货箱编号", "箱号", "货箱")
    qty_i = col("申报数量")
    out = []
    for row in rows[hi + 1:]:
        if not " ".join(row).strip():
            continue
        text = " ".join(row).upper()
        m = BOX_NO_RE.search(text)
        box_no = m.group(0) if m else ""
        qty = None
        if qty_i is not None and qty_i < len(row):
            m2 = re.search(r"\d[\d,.]*", row[qty_i])
            if m2:
                try:
                    qty = Decimal(m2.group(0).replace(",", ""))
                except InvalidOperation:
                    qty = None
        out.append({"box_no": box_no, "fba": box_no[:12] if box_no else "",
                    "qty": qty, **map_fields(header, row),
                    "header": header, "data": row})
    return out


def scan_file(path: Path, provider: str) -> dict | None:
    """扫描单个模板/表单,返回报关行 dict;认不出表头返回 None。"""
    rows = read_rows(path)
    hi = find_header(rows)
    if hi < 0:
        return None
    header = rows[hi]
    # 表头后可能有空行/分隔行,取第一条真正有内容的
    data = next((r for r in rows[hi + 1:hi + 11] if " ".join(r).strip()), None)
    if not data:
        return None
    fields = map_fields(header, data)
    return {
        "provider": provider,
        "country": country_from_name(path.name),
        "src": "form" if re.search(r"FBA[0-9A-Z]{9}", path.name) else "template",
        "src_file": str(path),
        "header_row": header,
        "raw_json": {"header": header, "data": data},
        **fields,
    }
