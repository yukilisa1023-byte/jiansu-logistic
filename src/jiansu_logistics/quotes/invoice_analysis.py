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
        out = {}
        for name in wb.sheet_names():
            sh = wb.sheet_by_name(name)
            out[name] = [[str(sh.cell_value(r, c)).strip() for c in range(sh.ncols)]
                         for r in range(sh.nrows)]
        return out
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
    if "英国" in n or re.search(r"(?<![A-Z])UK(?![A-Z])", n):
        return "GBP"
    if "美国" in n or re.search(r"(?<![A-Z])US(?![A-Z])", n):
        return "USD"
    if any(k in n for k in ("德国", "法国", "欧洲", "意大利", "西班牙", "波兰")):
        return "EUR"
    return ""


def _num(v) -> Decimal | None:
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    text = str(v or "").strip()
    if not text or text in ("-", "/", "—"):
        return None
    neg = text.startswith("(") and text.endswith(")")
    if neg:
        text = text.strip("()")
    text = re.sub(r"[￥$£€\s]", "", text)
    if re.search(r"-\s*$", text):  # 5.00- 尾负号
        neg = True
        text = re.sub(r"-\s*$", "", text)
    # 欧式 1.234,56 → 1234.56;其它按半角逗号千分位
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", text):
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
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
        if "amount" not in cols and any(k in hu or k in h for k in AMOUNT_KEYS):
            cols["amount"] = i
        elif "desc" not in cols and any(k in hu or k in h for k in DESC_KEYS):
            cols["desc"] = i
        elif "qty" not in cols and any(k in hu or k in h for k in QTY_KEYS):
            cols["qty"] = i
        elif "unit" not in cols and any(k in hu or k in h for k in UNIT_KEYS):
            cols["unit"] = i
        elif "currency" not in cols and any(k in hu or k in h for k in CURRENCY_KEYS):
            cols["currency"] = i
    return cols


def _is_total_desc(desc: str) -> bool:
    """整格等于合计词(可带币种后缀,如 SubtotalGBP)才算合计行;
    描述里带「合计」的真实费用行不能误杀。"""
    t = re.sub(r"[\s:：*]+", "", desc or "").lower()
    words = ("grandtotal", "subtotal", "amountdue", "total",
             "合计", "总计", "小计", "总金额", "合计金额")
    if t in words:
        return True
    for w in words:
        if t.startswith(w) and t[len(w):] in {"gbp", "eur", "usd", "cny", "rmb"}:
            return True
    return False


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
        # 数量列优先级:申报数量 > 裸「数量」> 单箱数量(有多个就按优先级取,不要最左乱选)
        qty_cols = [(i, h) for i, h in enumerate(row) if "数量" in h and "总" not in h]
        qty_cols.sort(key=lambda ih: (0 if "申报数量" in ih[1] else
                                       1 if "单箱" not in ih[1] else 2, ih[0]))
        if qty_cols:
            cols["qty"] = qty_cols[0][0]
        if "desc" not in cols or "qty" not in cols:
            continue
        lines = []
        boxes = set()
        for r in rows[hi + 1:hi + 5000]:
            desc = r[cols["desc"]] if cols["desc"] < len(r) else ""
            if not desc.strip() and not " ".join(r).strip():
                continue  # 空行跳过,别截断后面的明细
            if not desc.strip():
                continue
            qty = _int(r[cols["qty"]]) if cols["qty"] < len(r) else 0
            unit = _num(r[cols["unit"]]) if "unit" in cols and cols["unit"] < len(r) else None
            box = r[cols["box"]].strip() if "box" in cols and cols["box"] < len(r) else ""
            if box:
                boxes.add(box)
            if not box and qty == 0 and ("unit" not in cols or _num(
                    r[cols["unit"]] if cols["unit"] < len(r) else "") is None):
                continue  # 非明细行(备注/尾注)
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
            for r in rows[hi + 1:hi + 5000]:
                desc = r[cols["desc"]] if cols["desc"] < len(r) else ""
                amount = _num(r[cols["amount"]]) if cols["amount"] < len(r) else None
                if not desc.strip() and amount is None:
                    continue  # 空行跳过,不能截断后续明细/合计行
                if not desc.strip():
                    continue
                lines.append({
                    "description": desc.strip(),
                    "qty": _num(r[cols["qty"]]) if "qty" in cols and cols["qty"] < len(r) else None,
                    "unit_price": _num(r[cols["unit"]]) if "unit" in cols and cols["unit"] < len(r) else None,
                    "amount": amount,
                    "currency": (r[cols["currency"]].strip()
                                 if "currency" in cols and cols["currency"] < len(r) else ""),
                    "is_total": _is_total_desc(desc),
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
    by_desc = defaultdict(Decimal)  # key=(币种, 描述),不同币种不能相加
    warnings = []
    if provider and provider not in PROVIDER_PARSERS:
        warnings.append(f"没有 {provider} 专用解析器,按通用版式解析(结果仅参考,版式未核对)")
    for ln in lines:
        if ln["amount"] is not None:
            totals[ln["currency"] or "?"] += ln["amount"]
            by_desc[(ln["currency"] or "?", ln["description"])] += ln["amount"]
        elif ln["description"]:
            warnings.append(f"明细「{ln['description']}」金额缺失(空值/公式未计算?),未计入合计")
    if not lines:
        warnings.append("没有读到任何明细行(只有合计行/版式未识别?)")

    # 发票自带 Subtotal/合计 时对账;合计行没写币种时回退到明细唯一币种
    declared = defaultdict(Decimal)
    for ln in parsed["lines"]:
        if ln["is_total"] and ln["amount"] is not None:
            declared[ln["currency"] or "?"] += ln["amount"]
    line_currencies = {c for c in totals if c != "?"}
    for cur, value in declared.items():
        key = cur
        if cur == "?":
            if len(line_currencies) == 1:
                key = next(iter(line_currencies))
            else:
                warnings.append(f"发票合计 {value}(未标币种)无法与明细对账:"
                                f"明细币种 {sorted(line_currencies) or '无'}")
                continue
        got = totals.get(key)
        if got is None:
            warnings.append(f"发票合计币种 {key} 在明细里没有对应金额")
            continue
        if abs(got - value) > Decimal("0.01"):
            warnings.append(
                f"{key} 明细合计 {got} != 发票合计 {value}，差 {got - value}")

    return {
        "file": str(path), "provider": provider, "sheet": parsed.get("sheet"),
        "header_row": parsed["header_row"],
        "boxes": parsed.get("boxes"),
        "meta": parsed.get("meta") or {},
        "lines": lines,
        "totals": {k: str(v) for k, v in totals.items()},
        "by_description": {
            f"{cur} {desc}": str(v)
            for (cur, desc), v in sorted(by_desc.items(), key=lambda kv: kv[1],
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
