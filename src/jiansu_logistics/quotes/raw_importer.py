"""原始货代报价表解析(先支持智谷 .xls 这类多 sheet 报价)。

表结构:每个 sheet 一个渠道大类,区块标题=服务名,表头是重量段(21-50KG…),
数据行按国家/仓库列价,交货代码列可回查「下单渠道代码」拿货代原渠道名。
"""
import re
from pathlib import Path

import openpyxl
import xlrd

from .raw_common import (CITY_TOKENS, country_of, currency_of,
                         is_weight_header_row, parse_weight_header)

WEIGHT_RE = re.compile(r"(\d+)\s*-\s*(\d+)\s*KG", re.I)
CODE_RE = re.compile(r"(FBA-[A-Z0-9]+|ZG-[A-Z0-9]+)", re.I)
TRANSIT_RE = re.compile(r"(\d+)\s*(?:-\s*(\d+))?")

COUNTRY_NAMES = {
    "英国": "GB", "德国": "DE", "法国": "FR", "西班牙": "ES", "意大利": "IT",
    "波兰": "PL", "捷克": "CZ", "荷兰": "NL", "比利时": "BE", "奥地利": "AT",
    "丹麦": "DK", "瑞典": "SE", "芬兰": "FI", "爱尔兰": "IE", "葡萄牙": "PT",
    "希腊": "GR", "匈牙利": "HU", "罗马尼亚": "RO", "保加利亚": "BG",
    "斯洛伐克": "SK", "斯洛文尼亚": "SI", "立陶宛": "LT", "爱沙尼亚": "EE",
    "拉脱维亚": "LV", "卢森堡": "LU", "克罗地亚": "HR", "美国": "US",
    "日本": "JP", "加拿大": "CA",
}


def _text(v) -> str:
    return str(v).strip() if v not in (None, "") else ""


def _num(v):
    try:
        f = float(str(v).replace(",", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _mode(sheet: str, title: str) -> str:
    text = f"{sheet} {title}"
    for word, code in (("空运", "air"), ("海运", "sea"), ("铁路", "rail"),
                       ("卡航", "truck"), ("快递", "express")):
        if word in text:
            return code
    return "other"


def _transit(text: str):
    m = TRANSIT_RE.search(text or "")
    if not m:
        return None, None
    lo = int(m.group(1))
    return lo, int(m.group(2)) if m.group(2) else lo


def _countries(text: str) -> list[str]:
    found = [code for name, code in COUNTRY_NAMES.items() if name in text]
    for name, code in CITY_TOKENS.items():
        if name in text and code not in found:
            found.append(code)
    return found


def _load_sheets(path: Path) -> dict[str, list[list[str]]]:
    """xls 用 xlrd,xlsx 用 openpyxl;统一成 {sheet: [[cell,...], ...]}。"""
    if path.suffix.lower() == ".xls":
        wb = xlrd.open_workbook(str(path))
        return {name: [[_text(wb.sheet_by_name(name).cell_value(r, c))
                        for c in range(wb.sheet_by_name(name).ncols)]
                       for r in range(wb.sheet_by_name(name).nrows)]
                for name in wb.sheet_names()}
    wb = openpyxl.load_workbook(path, data_only=True)
    out = {}
    for ws in wb.worksheets:
        out[ws.title] = [[_text(v) for v in row]
                         for row in ws.iter_rows(values_only=True)]
    return out


def _code_map(sheets: dict[str, list[list[str]]]) -> dict[str, str]:
    rows = sheets.get("下单渠道代码") or []
    header_row = None
    ch_col = code_col = None
    for r, vals in enumerate(rows[:10]):
        if "渠道" in vals and "交货代码" in vals:
            header_row = r
            ch_col = vals.index("渠道")
            code_col = vals.index("交货代码")
            break
    if header_row is None:
        return {}
    out = {}
    for vals in rows[header_row + 1:]:
        if code_col >= len(vals) or ch_col >= len(vals):
            continue
        code, channel = vals[code_col], vals[ch_col]
        m = CODE_RE.search(code)
        if m and channel:
            out[m.group(1).upper()] = channel
    return out


def _header_cols(row: list[str]) -> dict | None:
    weights = {}
    for i in range(len(row)):
        pass
    weights = is_weight_header_row(row, need=1)
    if not weights:
        return None
    cols = {"weights": weights}
    for i, h in enumerate(row):
        if "清关手续费" in h:
            cols["clearance"] = i
        elif "提取时效" in h or h == "时效":
            cols["transit"] = i
        elif "派送方式" in h:
            cols["delivery"] = i
        elif "交货代码" in h:
            cols["code"] = i
        elif "备注" in h:
            cols["note"] = i
        elif "国家" in h or "类别" in h:
            cols["label"] = i
    return cols


def parse_zhigu(path: Path, carrier: str = "智谷供应链") -> list[dict]:
    sheets = _load_sheets(path)
    codes = _code_map(sheets)
    rows = []
    seen = set()
    skip_sheets = {"目录", "下单渠道代码", "赔付说明", "英国包税渠道附加费",
                   "欧洲包税渠道附加费", "GLS常见偏远", "DPD常见偏远",
                   "欧洲专线发票", "交货交接单", "开户申请表", "保险理赔资料"}
    for sheet_name, sh_rows in sheets.items():
        if sheet_name in skip_sheets:
            continue
        service = ""
        header = None
        cols = None
        for vals in sh_rows:
            joined = " ".join(v for v in vals if v)
            if not joined:
                continue
            hc = _header_cols(vals)
            if hc:
                header, cols = vals, hc
                continue
            if not header or not cols:
                # 区块标题:少量非空单元格,不是国家数据行
                filled = [v for v in vals if v]
                if 1 <= len(filled) <= 2 and not any(k in joined for k in ("特别提示", "温馨提示")):
                    service = filled[0]
                continue
            filled_title = [v for v in vals if v]
            if len(filled_title) <= 2 and not _countries(joined):
                service = filled_title[0] if filled_title else service
                continue
            label = ""
            for key in ("label", 0, 1):
                idx = cols.get(key) if isinstance(key, str) else key
                if idx is not None and idx < len(vals) and vals[idx]:
                    label = vals[idx]
                    break
            if not label:
                continue
            if any(k in label for k in ("联系电话", "网址", "特别提示", "温馨提示",
                                         "关税递延", "材积重", "尺寸限制")):
                break
            country_codes = _countries(label)
            if not country_codes:
                continue
            tax = "包税" if "包税" in label else ("自税/递延" if any(
                k in label for k in ("不包税", "递延", "自税")) else "")
            code_text = vals[cols["code"]] if "code" in cols and cols["code"] < len(vals) else ""
            m = CODE_RE.search(code_text)
            channel = codes.get(m.group(1).upper(), "") if m else ""
            if not channel:
                channel = f"{service}{tax}".strip() or service
            t_lo, t_hi = _transit(vals[cols["transit"]] if "transit" in cols
                                  and cols["transit"] < len(vals) else "")
            for col, (lo, hi) in cols["weights"].items():
                price = _num(vals[col]) if col < len(vals) else None
                if price is None:
                    continue
                for cty in country_codes:
                    key = (carrier, channel, cty, label, lo, hi)
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append({
                        "carrier": carrier,
                        "product": "",
                        "channel": channel,
                        "channel_original": channel,
                        "mode": _mode(sheet_name, service),
                        "country": cty,
                        "destination": label,
                        "weight_min": lo,
                        "weight_max": hi,
                        "price": price,
                        "currency": currency_of(sheet_name, joined, str(path)),
                        "transit_min": t_lo,
                        "transit_max": t_hi,
                        "raw_json": {"sheet": sheet_name, "service": service,
                                     "header": header, "row": vals},
                    })
    return rows


def parse_raw_quote(path: Path, carrier: str = "") -> list[dict]:
    """只解析已支持的结构;认不出就返回空,由调用方存档,不乱猜。"""
    try:
        sheets = _load_sheets(path)
    except Exception:
        return []
    name = Path(path).name
    if "智谷" in name:
        return parse_zhigu(path, "智谷供应链")
    from . import raw_nextsls, raw_providers
    if "嘀嗒" in name:
        return raw_nextsls.parse_didadi(path)
    if "六陆" in name or "AAF" in name.upper() or "美通" in name:
        return raw_nextsls.parse_liulu(path)
    if "第一卡航" in name:
        return raw_providers.parse_first_card(path)
    if "开源通达" in name:
        return raw_providers.parse_kaiyuan(path)
    # 认出货代但版式未登记 → 通用块解析兜底;仍读不到就返回空让调用方存档
    known = {"顺丰": "顺丰", "纽酷": "纽酷国际", "乐天": "乐天集运",
             "新启天": "新启天", "胜云": "胜云国际", "欧克": "欧克",
             "顺利速运": "欧克国际", "百易": "百易",
             "英美跨境": "英美跨境"}
    for token, carrier_name in known.items():
        if token in name:
            return raw_nextsls.parse_generic_blocks(path, carrier_name)
    return []
