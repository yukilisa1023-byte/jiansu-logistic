"""按货代分家的源表解析器:嘀嗒嘀(nextsls 块状表) / 六陆-AAF。

两家版式各管各的:
- 嘀嗒嘀:每个 sheet = 若干「收货地/目的区域/仓库编码/(按KG计价)/参考时效」块,
  重量档在表头行(≥21KG+/100KG内/≥800KG…),数据行 = 国家/区域 + 仓库 + 时效 + 价格
- 六陆:每个 sheet = 一个专线,块标题行 + 「国家|邮编|渠道代码|时效|10KG+|…」表头,
  数据行按邮编仓群分区
公共件(重量表头/国家识别/合并单元格填充)在 raw_common。
"""
import re

from .raw_common import (country_of, currency_of, is_weight_header_row, load_sheets,
                         mode_of, num, text, transit)

SKIP_SHEET_WORDS = ("地址", "发票", "FBA分区", "FBN", "首页", "总介", "说明",
                    "附加费", "偏远", "赔付", "保险", "模板", "下单渠道代码")


def _tax_of(*texts: str) -> str:
    j = " ".join(texts)
    if "自税" in j or "递延" in j or "ZS" in j.upper():
        return "自税递延"
    if "包税" in j or "BS" in j.upper():
        return "包税"
    return ""


def _uniq(seq):
    out = []
    for x in seq:
        if x and x not in out:
            out.append(x)
    return out


def _countries_multi(texts: list[str]) -> list[str]:
    found = []
    for t in texts:
        code = country_of([t])
        if code:
            found.append(code)
    return _uniq(found)


def _base_row(carrier: str, sheet: str, channel: str, cty: str, dest: str,
              lo, hi, price, t_lo, t_hi, mode, cur, raw_extra) -> dict:
    return {
        "carrier": carrier, "product": "",
        "channel": channel, "channel_original": channel,
        "mode": mode, "country": cty, "destination": (dest or "")[:120],
        "weight_min": lo, "weight_max": hi, "price": price, "currency": cur,
        "transit_min": t_lo, "transit_max": t_hi,
        "raw_json": {"sheet": sheet, **raw_extra},
    }


def parse_didadi(path) -> list[dict]:
    """嘀嗒嘀 BS/ZS 块状表。"""
    carrier = "嘀嗒嘀"
    sheets = load_sheets(path)
    rows, seen = [], set()
    tax_file = _tax_of(str(path))
    for sheet, grid in sheets.items():
        if any(w in sheet for w in SKIP_SHEET_WORDS):
            continue
        sheet_tax = tax_file or _tax_of(sheet)
        weights = {}
        dest_col = None
        for vals in grid:
            wh = is_weight_header_row(vals, need=1)
            if wh and len(wh) >= 2:
                weights = wh
                for i, h in enumerate(vals):
                    if any(k in h for k in ("仓库编码", "派送区域", "目的区域")):
                        dest_col = i
                continue
            if not weights:
                continue
            if not any(num(v) is not None for i, v in enumerate(vals) if i in weights):
                continue
            cty_list = _countries_multi(vals[:5])
            if not cty_list:
                continue
            dest = text(vals[dest_col]) if dest_col is not None and dest_col < len(vals) else ""
            if not dest:
                dest = next((v for v in vals[:5] if v and num(v) is None
                             and not country_of([v])), "")
            t_lo, t_hi = transit(vals)
            mode = mode_of([sheet] + vals[:4])
            channel = f"{sheet} {dest}".strip()
            if sheet_tax and sheet_tax not in channel:
                channel = f"{channel} {sheet_tax}"
            for col, (lo, hi) in weights.items():
                price = num(vals[col]) if col < len(vals) else None
                if price is None:
                    continue
                for cty in cty_list:
                    key = (cty, channel, dest, lo, hi)
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(_base_row(carrier, sheet, channel, cty, dest,
                                          lo, hi, price, t_lo, t_hi, mode,
                                          currency_of(sheet, str(path)),
                                          {"header_weights": sorted(weights), "row": vals}))
    return rows


def parse_liulu(path) -> list[dict]:
    """六陆-AAF:块标题 + 国家/邮编/渠道代码/时效/重量档 表头。"""
    carrier = "六陆-AAF"
    sheets = load_sheets(path)
    rows, seen = [], set()
    for sheet, grid in sheets.items():
        if any(w in sheet for w in SKIP_SHEET_WORDS):
            continue
        service = ""
        cols, weights = None, {}
        for vals in grid:
            # 找表头:含 国家/邮编/渠道代码/时效 且重量列 ≥2
            joined = " ".join(v for v in vals if v)
            wh = is_weight_header_row(vals, need=2)
            if wh and ("渠道代码" in joined or "国家" in joined) and "时效" in joined:
                weights = wh
                cols = {}
                for i, h in enumerate(vals):
                    if "国家" in h and "country" not in cols:
                        cols["country"] = i
                    elif "邮编" in h and "zip" not in cols:
                        cols["zip"] = i
                    elif "渠道代码" in h:
                        cols["code"] = i
                    elif "时效" in h:
                        cols["transit"] = i
                continue
            if not cols:
                # 标题行:整行同一个非空值(合并填充后重复)
                uniq = _uniq([v for v in vals if v])
                if len(uniq) == 1 and uniq[0] and num(uniq[0]) is None \
                        and not any(k in uniq[0] for k in ("价格", "报价", "备注")):
                    service = uniq[0]
                continue
            if not any(num(v) is not None for i, v in enumerate(vals) if i in weights):
                # 新标题行(下一块)
                uniq = _uniq([v for v in vals if v])
                if len(uniq) == 1 and uniq[0] and num(uniq[0]) is None:
                    service = uniq[0]
                continue
            cty = country_of(vals[:4]) or ("US" if "美国" in sheet else
                                           "CA" if "加拿大" in sheet else
                                           "MX" if "墨西哥" in sheet else "")
            code = text(vals[cols["code"]]) if "code" in cols and cols["code"] < len(vals) else ""
            channel = code or service or sheet
            dest = text(vals[cols["zip"]]) if "zip" in cols and cols["zip"] < len(vals) else ""
            t_lo, t_hi = transit(vals[cols["transit"]] if "transit" in cols and
                                 cols["transit"] < len(vals) else [" ".join(vals)][0])
            mode = mode_of([sheet, channel, service])
            tax = _tax_of(str(path), sheet, channel)
            if tax and tax not in channel:
                channel = f"{channel} {tax}"
            for col, (lo, hi) in weights.items():
                price = num(vals[col]) if col < len(vals) else None
                if price is None:
                    continue
                key = (cty, channel, dest, lo, hi)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(_base_row(carrier, sheet, channel, cty, dest, lo, hi,
                                      price, t_lo, t_hi, mode,
                                      currency_of(sheet, str(path)),
                                      {"service": service, "row": vals}))
    return rows


def parse_generic_blocks(path, carrier: str) -> list[dict]:
    """兜底块解析:认不出专版式时,按「重量表头 + 国家行」通用结构读;读不到返回 []。"""
    if not carrier:
        return []
    sheets = load_sheets(path)
    rows, seen = [], set()
    for sheet, grid in sheets.items():
        if any(w in sheet for w in SKIP_SHEET_WORDS):
            continue
        weights = {}
        for vals in grid:
            wh = is_weight_header_row(vals, need=2)
            if wh:
                weights = wh
                continue
            if not weights:
                continue
            if not any(num(v) is not None for i, v in enumerate(vals) if i in weights):
                continue
            cty = country_of(vals[:5])
            if not cty:
                continue
            dest = next((v for v in vals[:5] if v and num(v) is None
                         and not country_of([v])), "")
            t_lo, t_hi = transit(vals)
            channel = f"{sheet} {dest}".strip()
            mode = mode_of([sheet] + vals[:4])
            for col, (lo, hi) in weights.items():
                price = num(vals[col]) if col < len(vals) else None
                if price is None:
                    continue
                key = (cty, channel, dest, lo, hi)
                if key in seen:
                    continue
                seen.add(key)
                rows.append(_base_row(carrier, sheet, channel, cty, dest, lo, hi,
                                      price, t_lo, t_hi, mode,
                                      currency_of(sheet, str(path)), {"row": vals}))
    return rows
