"""第一卡航 / 开源通达原始报价表解析。

两家版式都是「重量档表头 + 国家/仓库行」;开源通达有左右并排渠道块,
按表头上方的渠道名/税制列归位。
"""
import re
from pathlib import Path

from .raw_importer import (
    _countries, _load_sheets, _mode, _num, _text, _transit,
)

RANGE_RE = re.compile(r"(\d+)\s*-\s*(\d+)\s*KG", re.I)
PLUS_RE = re.compile(r"(\d+)\s*KG\s*\+", re.I)
TAX_WORDS = ("包税", "自税", "递延", "PVA")
NOTE_WORDS = ("备注", "说明", "特别提示", "温馨提示", "报关费", "清关费",
              "热线", "尺寸", "赔付", "生效")


def _weight(text: str):
    m = RANGE_RE.search(text)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = PLUS_RE.search(text)
    if m:
        return int(m.group(1)), None
    m = re.search(r"^(\d+)\s*KG\s*$", text.strip(), re.I)
    if m:
        return int(m.group(1)), None
    return None


def _weights(row: list[str]):
    items = [(i, *_weight(h)) for i, h in enumerate(row) if _weight(h)]
    out = []
    for n, (col, lo, hi) in enumerate(items):
        if hi is None and n + 1 < len(items) and items[n + 1][1] > lo:
            hi = items[n + 1][1] - 1
        out.append((col, lo, hi))
    return out


def _empty(row) -> bool:
    return not any(_text(v) for v in row)


def _find_channel_above(rows, hi, col):
    for r in range(hi - 1, max(-1, hi - 6), -1):
        row = rows[r]
        for c in range(min(col, len(row) - 1), -1, -1):
            t = _text(row[c])
            if not t or _weight(t) or any(k in t for k in TAX_WORDS):
                continue
            if any(k in t for k in NOTE_WORDS) or len(t) > 90:
                continue
            return t
    return ""


def _find_tax(rows, hi, col):
    for r in range(hi - 1, max(-1, hi - 4), -1):
        row = rows[r]
        for c in range(min(col, len(row) - 1), -1, -1):
            t = _text(row[c])
            if any(k in t for k in TAX_WORDS):
                return "包税" if "包税" in t else "自税/递延"
    return ""


def parse_first_card(path: Path) -> list[dict]:
    sheets = _load_sheets(path)
    out, seen = [], set()
    for sheet, rows in sheets.items():
        if any(k in sheet for k in ("首页", "说明")):
            continue
        title = ""
        for r in rows[:8]:
            joined = " ".join(r)
            if "渠道代码" in joined:
                title = joined.split("渠道代码")[0].strip(" ：:")
                break
        channel_base = title or sheet
        if "国家/重量" in channel_base or len(channel_base) < 4:
            channel_base = sheet
        mode = _mode(sheet, channel_base)
        for hi, row in enumerate(rows):
            ws = _weights(row)
            if not ws:
                continue
            end = hi + 1
            while end < len(rows) and not _weights(rows[end]):
                if _empty(rows[end]):
                    break
                end += 1
            for r in rows[hi + 1:end]:
                label = next((_text(v) for v in r[:2] if _text(v)), "")
                if not label or any(k in label for k in NOTE_WORDS):
                    continue
                countries = _countries(" ".join(r[:2]))
                if not countries:
                    continue
                for col, lo, hi_w in ws:
                    price = _num(r[col]) if col < len(r) else None
                    if price is None:
                        continue
                    for cty in countries:
                        key = (cty, channel_base, lo, hi_w)
                        if key in seen:
                            continue
                        seen.add(key)
                        out.append({
                            "carrier": "第一卡航", "product": "",
                            "channel": channel_base, "channel_original": channel_base,
                            "mode": mode, "country": cty,
                            "destination": label[:120],
                            "weight_min": lo, "weight_max": hi_w,
                            "price": price, "currency": "CNY",
                            "transit_min": None, "transit_max": None,
                            "raw_json": {"sheet": sheet, "row": r},
                        })
    return out


def parse_kaiyuan(path: Path) -> list[dict]:
    sheets = _load_sheets(path)
    out, seen = [], set()
    for sheet, rows in sheets.items():
        if any(k in sheet for k in ("目录", "附加费", "须知")):
            continue
        uk_sheet = "英国" in sheet
        for hi, row in enumerate(rows):
            ws = _weights(row)
            if not ws:
                continue
            # 数据到下一个重量表头
            end = hi + 1
            while end < len(rows) and not _weights(rows[end]):
                if _empty(rows[end]):
                    break
                end += 1
            # 英国表:渠道在数据行首列;欧洲表:渠道在表头上方
            for r in rows[hi + 1:end]:
                if _empty(r):
                    continue
                label = next((_text(v) for v in r[:2] if _text(v)), "")
                if any(k in label for k in NOTE_WORDS):
                    continue
                row_channel = _text(r[0]) if uk_sheet else ""
                countries = _countries(" ".join(r[:2])) or (["GB"] if uk_sheet else [])
                if not countries:
                    continue
                for col, lo, hi_w in ws:
                    price = _num(r[col]) if col < len(r) else None
                    if price is None:
                        continue
                    ch = row_channel or _find_channel_above(rows, hi, col)
                    tax = _find_tax(rows, hi, col)
                    if not ch or re.fullmatch(r"[A-Z]{2}(包税|自税/递延)?", ch):
                        ch = sheet
                    if not any(k in ch for k in TAX_WORDS) and tax:
                        ch = f"{ch}{tax}"
                    if len(ch) > 100 or any(k in ch for k in NOTE_WORDS):
                        continue
                    for cty in countries:
                        key = (cty, ch, lo, hi_w)
                        if key in seen:
                            continue
                        seen.add(key)
                        out.append({
                            "carrier": "开源通达", "product": "",
                            "channel": ch, "channel_original": ch,
                            "mode": _mode(sheet, ch), "country": cty,
                            "destination": label[:120],
                            "weight_min": lo, "weight_max": hi_w,
                            "price": price, "currency": "CNY",
                            "transit_min": None, "transit_max": None,
                            "raw_json": {"sheet": sheet, "row": r},
                        })
    return out
