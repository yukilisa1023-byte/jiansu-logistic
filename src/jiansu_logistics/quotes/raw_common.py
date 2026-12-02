"""报价源表公共解析件(按货代分家的解析器共用)。

覆盖各家版式差异:
- 重量表头: 21-50KG / 21KG-100KG / ≥21KG+ / 10KG+ / 100KG内 / 0-1(CBM)
- 国家/区域: 中文国名 + 城市/分区(温哥华/美西/洛杉矶…)
- 合并单元格向下填充
- 运输方式/时效/币种识别
"""
import re

COUNTRY_TOKENS = {
    "英国": "GB", "德国": "DE", "法国": "FR", "西班牙": "ES", "意大利": "IT",
    "波兰": "PL", "捷克": "CZ", "荷兰": "NL", "比利时": "BE", "奥地利": "AT",
    "丹麦": "DK", "瑞典": "SE", "芬兰": "FI", "爱尔兰": "IE", "葡萄牙": "PT",
    "希腊": "GR", "匈牙利": "HU", "罗马尼亚": "RO", "保加利亚": "BG",
    "斯洛伐克": "SK", "斯洛文尼亚": "SI", "立陶宛": "LT", "爱沙尼亚": "EE",
    "拉脱维亚": "LV", "卢森堡": "LU", "克罗地亚": "HR", "美国": "US",
    "日本": "JP", "加拿大": "CA", "澳大利亚": "AU", "墨西哥": "MX",
    "瑞士": "CH", "挪威": "NO", "马耳他": "MT", "塞浦路斯": "CY",
}
# 城市 / 区域 / 仓群 → 国家
CITY_TOKENS = {
    "温哥华": "CA", "卡尔加里": "CA", "多伦多": "CA", "蒙特利尔": "CA",
    "美西": "US", "美东": "US", "美中": "US", "美国西部": "US",
    "美国东部": "US", "美国中部": "US", "洛杉矶": "US", "长滩": "US",
    "纽约": "US", "芝加哥": "US", "达拉斯": "US", "休斯顿": "US",
    "北安普顿": "GB", "伦敦": "GB", "曼彻斯特": "GB",
    "杜塞尔多夫": "DE", "汉堡": "DE", "不来梅": "DE", "法兰克福": "DE",
    "巴黎": "FR", "马赛": "FR", "里昂": "FR",
    "马德里": "ES", "巴塞罗那": "ES", "瓦伦西亚": "ES",
    "米兰": "IT", "罗马": "IT",
}
# 业务只做欧洲(EU + 英国/瑞士/挪威;美/加/日/澳/墨一律不要)
EUROPE_CODES = frozenset({
    "DE", "FR", "GB", "ES", "IT", "PL", "NL", "BE", "AT", "DK", "SE", "FI",
    "IE", "PT", "GR", "HU", "RO", "BG", "SK", "SI", "LT", "EE", "LV", "LU",
    "HR", "CZ", "CH", "NO", "MT", "CY",
})


def is_europe(code: str) -> bool:
    return (code or "").upper() in EUROPE_CODES


MODE_WORDS = (("空运", "air"), ("空派", "air"), ("海运", "sea"), ("海派", "sea"),
              ("铁路", "rail"), ("快铁", "rail"), ("陆运", "rail"),
              ("卡航", "truck"), ("卡车", "truck"), ("快递", "express"))


def text(v) -> str:
    return str(v).strip() if v not in (None, "") else ""


def num(v):
    try:
        f = float(str(v).replace(",", "").replace("¥", "").replace("￥", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def parse_weight_header(h: str):
    """一个表头/单元格 → (下限, 上限|None);认不出返回 None。

    支持: 21-50KG / 21KG-100KG / ≥21KG+ / 21KG+ / 10KG+ / 100KG内 / ≥100KG / 0-1 / 1.1-2。
    """
    s = text(h).replace(" ", "").replace("＋", "+").replace("≥", "").replace(">=", "")
    s = s.replace("KG+", "+").replace("KG", "").replace("公斤", "").upper()
    if not s:
        return None
    if "内" in s:  # 100KG内
        m = re.search(r"(\d+(?:\.\d+)?)", s)
        return (0.0, float(m.group(1))) if m else None
    if s.endswith("+"):
        m = re.search(r"(\d+(?:\.\d+)?)", s)
        return (float(m.group(1)), None) if m else None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)", s)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.fullmatch(r"(\d+(?:\.\d+)?)", s)
    if m:
        # 单值(如「21」)按该类表头惯例理解为该值起
        return float(m.group(1)), None
    return None


WEIGHT_HINT = re.compile(r"KG|公斤|内|≥|>=|\+|～|~|-", re.I)


def is_weight_header_row(row: list[str], need: int = 2) -> dict:
    """返回 {列号: (lo,hi)},少于 need 个重量列视为不是表头。
    纯数字单元格不算表头(数据行价格不能被当重量列)。"""
    cols = {}
    for i, h in enumerate(row):
        if not WEIGHT_HINT.search(h):
            continue
        w = parse_weight_header(h)
        if w:
            cols[i] = w
    return cols if len(cols) >= need else {}


def country_of(texts: list[str]) -> str:
    for t in texts:
        for name, code in COUNTRY_TOKENS.items():
            if name in t:
                return code
        for name, code in CITY_TOKENS.items():
            if name in t:
                return code
    return ""


def mode_of(texts: list[str]) -> str:
    joined = " ".join(texts)
    for word, code in MODE_WORDS:
        if word in joined:
            return code
    return "other"


def transit(texts: list[str]):
    joined = " ".join(texts)
    m = re.search(r"(\d+)\s*(?:-\s*(\d+))?\s*(?:天|工作日|自然日)", joined)
    if not m:
        return None, None
    lo = int(m.group(1))
    return lo, int(m.group(2)) if m.group(2) else lo


def currency_of(*texts: str) -> str:
    joined = " ".join(texts).upper()
    for word, code in (("英镑", "GBP"), ("GBP", "GBP"), ("欧元", "EUR"),
                       ("EUR", "EUR"), ("美元", "USD"), ("USD", "USD"),
                       ("加币", "CAD"), ("CAD", "CAD"), ("日元", "JPY"),
                       ("人民币", "CNY"), ("RMB", "CNY")):
        if word in joined:
            return code
    return "CNY"


def load_sheets(path) -> dict[str, list[list[str]]]:
    """读全部 sheet;xls/xlsx 都认,合并单元格向下/向右填充。"""
    import openpyxl
    import xlrd

    p = str(path)
    if str(path).lower().endswith(".xls"):
        wb = xlrd.open_workbook(p)
        out = {}
        for name in wb.sheet_names():
            sh = wb.sheet_by_name(name)
            grid = [[text(sh.cell_value(r, c)) for c in range(sh.ncols)]
                    for r in range(sh.nrows)]
            for rlo, rhi, clo, chi in sh.merged_cells:
                v = grid[rlo][clo] if rlo < len(grid) and clo < len(grid[rlo]) else ""
                for r in range(rlo, min(rhi, len(grid))):
                    for c in range(clo, min(chi, len(grid[r]))):
                        grid[r][c] = v
            out[name] = grid
        return out

    wb = openpyxl.load_workbook(path, data_only=True)
    out = {}
    for ws in wb.worksheets:
        grid = [[text(v) for v in row] for row in ws.iter_rows(values_only=True)]
        for mrange in ws.merged_cells.ranges:
            v = text(ws.cell(mrange.min_row, mrange.min_col).value)
            for r in range(mrange.min_row - 1, min(mrange.max_row, len(grid))):
                for c in range(mrange.min_col - 1, min(mrange.max_col, len(grid[r]))):
                    grid[r][c] = v
        out[ws.title] = grid
    return out
