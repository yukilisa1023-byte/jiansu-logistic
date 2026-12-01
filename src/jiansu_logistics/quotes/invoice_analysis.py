"""物流发票分析:识别表头,按费用项汇总,保留原始行。

只做读和汇总,不写任何外部系统。新货代版式可往 PROVIDER_PARSERS 里加函数。
下单发票没有合计行,必须人工核对后带 --confirm 锁定。
"""
import hashlib
import json
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

import openpyxl
import xlrd

DESC_KEYS = ("description", "费用", "项目", "品名", "摘要", "charge", "说明")
AMOUNT_KEYS = ("line total", "金额", "小计", "amount", "总价", "费用金额")
QTY_KEYS = ("qty", "数量", "件数")
UNIT_KEYS = ("unit price", "单价")
CURRENCY_KEYS = ("currency", "币种")
TOTAL_WORDS = ("total", "合计", "总计", "subtotal", "小计")

PROVIDER_PARSERS = {}


def register(provider: str):
    def deco(fn):
        PROVIDER_PARSERS[provider] = fn
        return fn
    return deco


def _sheets(path: Path) -> dict[str, list[list[str]]]:
    if path.suffix.lower() == ".xls":
        wb = xlrd.open_workbook(str(path))
        return {
            name: [[str(wb.sheet_by_name(name).cell_value(r, c)).strip()
                    for c in range(wb.sheet_by_name(name).ncols)]
                   for r in range(wb.sheet_by_name(name).nrows)]
            for name in wb.sheet_names()
        }
    wb = openpyxl.load_workbook(path, data_only=True)
    return {
        ws.title: [[str(v).strip() if v is not None else "" for v in row]
                   for row in ws.iter_rows(values_only=True)]
        for ws in wb.worksheets
    }


def _currency_of(text: str) -> str:
    t = (text or "").upper()
    for word, code in (("英镑", "GBP"), ("GBP", "GBP"), ("欧元", "EUR"),
                       ("EUR", "EUR"), ("美元", "USD"), ("USD", "USD"),
                       ("人民币", "CNY"), ("RMB", "CNY"), ("CNY", "CNY")):
        if word in t:
            return code
    return ""


def _infer_currency(name: str) -> str:
    n = (name or "").upper()
    if "英国" in n or "UK" in n:
        return "GBP"
    if "美国" in n or "US" in n:
        return "USD"
    if any(k in n for k in ("德国", "法国", "欧洲", "意大利", "西班牙", "波兰")):
        return "EUR"
    return ""


def _num(v) -> Decimal | None:
    text = str(v or "").strip().replace(",", "").replace("￥", "").replace("$", "")
    text = text.replace("£", "").replace("€", "")
    if not text or text in ("-", "/", "—"):
        return None
    neg = text.startswith("(") and text.endswith(")")
    text = text.strip("()")
    m = re.search(r"-?\d+(?:\.\d+)?", text)
    if not m:
        return None
    try:
        value = Decimal(m.group(0))
    except InvalidOperation:
        return None
    return -value if neg else value


def _header_index(row: list[str]) -> dict:
    cols = {}
    for i, h in enumerate(row):
        hu = h.lower()
        if "desc" not in cols and any(k in hu or k in h for k in DESC_KEYS):
            cols["desc"] = i
        elif "amount" not in cols and any(k in hu or k in h for k in AMOUNT_KEYS):
            cols["amount"] = i
        elif "qty" not in cols and any(k in hu or k in h for k in QTY_KEYS):
            cols["qty"] = i
        elif "unit" not in cols and any(k in hu or k in h for k in UNIT_KEYS):
            cols["unit"] = i
        elif "currency" not in cols and any(k in hu or k in h for k in CURRENCY_KEYS):
            cols["currency"] = i
    return cols


def _int(v) -> int:
    n = _num(v)
    return int(n) if n is not None else 0


def parse_customs_invoice(rows: list[list[str]]) -> dict | None:
    """物流下单发票(中文表头):一箱一行,申报总额 = 单价 × 数量。"""
    for hi, row in enumerate(rows[:80]):
        joined = " ".join(row)
        if "品名" not in joined or "申报单价" not in joined or "数量" not in joined:
            continue
        cols = {}
        for i, h in enumerate(row):
            if "品名" in h and "英文" not in h and "desc" not in cols:
                cols["desc"] = i
            elif "申报单价" in h:
                cols["unit"] = i
            elif "数量" in h and "qty" not in cols and "总" not in h:
                cols["qty"] = i
            elif "货箱编号" in h or "箱号" in h:
                cols["box"] = i
            elif "SKU" in h.upper():
                cols["sku"] = i
        if "desc" not in cols or "qty" not in cols:
            continue
        lines = []
        boxes = set()
        for r in rows[hi + 1:hi + 1000]:
            desc = r[cols["desc"]] if cols["desc"] < len(r) else ""
            if not desc.strip():
                if lines:
                    break
                continue
            qty = _int(r[cols["qty"]]) if cols["qty"] < len(r) else 0
            unit = _num(r[cols["unit"]]) if "unit" in cols and cols["unit"] < len(r) else None
            box = r[cols["box"]].strip() if "box" in cols and cols["box"] < len(r) else ""
            if box:
                boxes.add(box)
            lines.append({
                "description": desc.strip(),
                "qty": qty,
                "unit_price": unit,
                "amount": (unit * qty) if unit is not None else None,
                "currency": "",
                "sku": r[cols["sku"]].strip() if "sku" in cols and cols["sku"] < len(r) else "",
                "box": box,
                "is_total": False,
            })
        # 头部服务/订单号/币种
        meta = {}
        for row2 in rows[:hi]:
            for i, cell in enumerate(row2):
                nxt = row2[i + 1] if i + 1 < len(row2) else ""
                if not nxt:
                    continue
                if cell in ("服务*", "服务", "渠道*", "渠道"):
                    meta.setdefault("channel", nxt)
                if "申报币种" in cell:
                    meta.setdefault("currency", _currency_of(nxt) or nxt)
                if "客户订单号" in cell:
                    meta.setdefault("order", nxt)
        for ln in lines:
            ln["currency"] = meta.get("currency", "")
        return {"header_row": hi + 1, "lines": lines,
                "boxes": len(boxes), "meta": meta}
    return None


def parse_generic(rows: list[list[str]]) -> dict | None:
    """找 Description + 金额 表头,往下读到连续空行/合计行。"""
    for hi, row in enumerate(rows[:80]):
        cols = _header_index(row)
        if "desc" in cols and "amount" in cols:
            lines = []
            for r in rows[hi + 1:hi + 500]:
                desc = r[cols["desc"]] if cols["desc"] < len(r) else ""
                amount = _num(r[cols["amount"]]) if cols["amount"] < len(r) else None
                if not desc.strip() and amount is None:
                    if lines:
                        break
                    continue
                if not desc.strip():
                    continue
                lines.append({
                    "description": desc.strip(),
                    "qty": _num(r[cols["qty"]]) if "qty" in cols and cols["qty"] < len(r) else None,
                    "unit_price": _num(r[cols["unit"]]) if "unit" in cols and cols["unit"] < len(r) else None,
                    "amount": amount,
                    "currency": (r[cols["currency"]].strip()
                                 if "currency" in cols and cols["currency"] < len(r) else ""),
                    "is_total": any(w in desc.lower() for w in TOTAL_WORDS),
                })
            return {"header_row": hi + 1, "lines": lines}
    return None


def analyze_file(path: Path, provider: str = "") -> dict:
    sheets = _sheets(path)
    parser = PROVIDER_PARSERS.get(provider)
    parsed = parser(sheets) if parser else None
    if parsed is None:
        # 优先 invoice 表,再按顺序找第一个有表头的表
        ordered = sorted(sheets, key=lambda n: 0 if "invoice" in n.lower() else 1)
        for name in ordered:
            parsed = parse_customs_invoice(sheets[name])
            if parsed is None:
                parsed = parse_generic(sheets[name])
            if parsed:
                parsed["sheet"] = name
                break
    if not parsed:
        raise ValueError(f"认不出发票表头(需要描述+金额列): {path.name}")

    lines = [ln for ln in parsed["lines"] if not ln["is_total"]]
    if lines and not any(ln["currency"] for ln in lines):
        found = ""
        for row in sheets.get(parsed.get("sheet", ""), []):
            for i, cell in enumerate(row):
                if "币种" in cell:
                    for nxt in row[i + 1:i + 4]:
                        found = _currency_of(nxt)
                        if found:
                            break
                if not found and any(k in cell for k in
                                     ("Subtotal", "合计", "总金额", "总计")):
                    found = _currency_of(cell)
                if found:
                    break
            if found:
                break
        found = found or _infer_currency(path.name)
        if found:
            for ln in parsed["lines"]:
                ln["currency"] = found
    totals = defaultdict(Decimal)
    by_desc = defaultdict(Decimal)
    for ln in lines:
        if ln["amount"] is not None:
            totals[ln["currency"] or "?"] += ln["amount"]
            by_desc[ln["description"]] += ln["amount"]

    # 发票自带 Subtotal/合计 时对账;不一致明确告警,不静默
    warnings = []
    declared = defaultdict(Decimal)
    for ln in parsed["lines"]:
        if ln["is_total"] and ln["amount"] is not None:
            declared[ln["currency"] or "?"] += ln["amount"]
    for cur, value in declared.items():
        got = totals.get(cur)
        if got is None:
            continue
        if abs(got - value) > Decimal("0.01"):
            warnings.append(
                f"{cur} 明细合计 {got} != 发票合计 {value}，差 {got - value}")

    return {
        "file": str(path), "provider": provider, "sheet": parsed.get("sheet"),
        "header_row": parsed["header_row"],
        "boxes": parsed.get("boxes"),
        "meta": parsed.get("meta") or {},
        "lines": lines,
        "totals": {k: str(v) for k, v in totals.items()},
        "by_description": {
            k: str(v) for k, v in sorted(by_desc.items(), key=lambda kv: kv[1],
                                         reverse=True)
        },
        "warnings": warnings,
    }


def review_token(path: Path, report: dict) -> str:
    """文件内容 + 总额的短指纹;文件或金额变了,核对失效。"""
    h = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    totals = json.dumps(report.get("totals") or {}, sort_keys=True,
                        ensure_ascii=False)
    return hashlib.sha256((h + totals).encode()).hexdigest()[:10]
