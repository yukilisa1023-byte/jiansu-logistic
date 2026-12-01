"""读货代发票/下单模板,自动推断表头行、明细细列和头部字段坐标 → layout JSON。

新货代:template_scan 生成 layout,人工核一遍,再用 form_build --layout-file 填发票。
不改代码、不加硬编码坐标。
"""
import json
import re
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

DETAIL_ALIASES = {
    "box": ("货箱编号", "箱号", "货箱号"),
    "bw": ("货箱重量", "单箱重量", "重量(KG)", "重量（KG）"),
    "bl": ("货箱长度", "长度(CM)", "长度（CM）"),
    "bd": ("货箱宽度", "宽度(CM)", "宽度（CM）"),
    "bh": ("货箱高度", "高度(CM)", "高度（CM）"),
    "en": ("产品英文品名", "英文品名", "英文名称"),
    "cn": ("产品中文品名", "中文品名", "货物名称"),
    "price": ("产品申报单价", "申报单价", "单价"),
    "qty": ("产品申报数量", "申报数量", "单箱数量"),
    "material": ("产品材质", "材质"),
    "hs": ("产品海关编码", "海关编码", "HS编码"),
    "use": ("产品用途", "用途"),
    "brand": ("产品品牌", "品牌"),
    "model": ("产品型号", "型号"),
    "url": ("产品销售链接", "销售链接", "链接"),
    "sku": ("产品SKU", "SKU"),
}
HEAD_ALIASES = {
    "order": ("客户订单号", "订单号"),
    "channel": ("服务", "渠道", "服务/渠道"),
    "warehouse": ("地址库编码", "仓库代码"),
    "name": ("收件人姓名",),
    "company": ("收件人公司",),
    "addr1": ("收件人地址一",),
    "addr2": ("收件人地址二",),
    "addr3": ("收件人地址三",),
    "city": ("收件人城市",),
    "state": ("收件人省份", "省份/州"),
    "zip": ("收件人邮编",),
    "country": ("收件人国家代码", "国家代码"),
    "phone": ("收件人电话",),
    "email": ("收件人邮箱",),
    "customs": ("报关方式",),
    "vat": ("VAT号", "VAT"),
    "eori": ("EORI号", "EORI"),
    "box_count": ("箱数",),
    "currency": ("申报币种",),
    "remark": ("备注",),
}


def _text(v) -> str:
    return str(v).strip() if v not in (None, "") else ""


def _match(text: str, aliases) -> str:
    t = re.sub(r"[\s*＊（）()]", "", text)
    for a in sorted(aliases, key=len, reverse=True):
        if re.sub(r"[\s*＊（）()]", "", a) in t:
            return a
    return ""


def _next_value(ws, row: int, col: int, rows_limit: int) -> str:
    """只认右侧单元格的值;纵向模板留空,人工在 JSON 里补坐标,不猜。"""
    for c in range(col + 1, min(ws.max_column, col + 4) + 1):
        v = _text(ws.cell(row=row, column=c).value)
        if v:
            return get_column_letter(c)
    return ""


def scan_template(path: Path) -> dict:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["模板"] if "模板" in wb.sheetnames else wb[wb.sheetnames[0]]
    best = (0, None, {})
    for r in range(1, min(ws.max_row, 80) + 1):
        cols = {}
        for c in range(1, ws.max_column + 1):
            text = _text(ws.cell(row=r, column=c).value)
            if not text:
                continue
            for key, aliases in DETAIL_ALIASES.items():
                if key not in cols and _match(text, aliases):
                    cols[key] = get_column_letter(c)
                    break
        score = len(cols) + (2 if "box" in cols and "cn" in cols else 0)
        if score > best[0]:
            best = (score, r, cols)
    score, header_row, cols = best
    if score < 5:
        raise ValueError(f"认不出明细表头(匹配 {score} 列): {path.name}")

    head = {}
    for r in range(1, header_row):
        for c in range(1, ws.max_column + 1):
            text = _text(ws.cell(row=r, column=c).value)
            if not text:
                continue
            for key, aliases in HEAD_ALIASES.items():
                if key in head or not _match(text, aliases):
                    continue
                cell = _next_value(ws, r, c, header_row)
                if cell:
                    head[key] = f"{cell}{r}"

    return {
        "template": str(path.resolve()),
        "sheet": ws.title,
        "detail_start": header_row + 1,
        "head": head,
        "cols": cols,
        "numeric": ("price", "qty", "bw", "bl", "bd", "bh"),
        "required": tuple(cols),
    }


def main(path: Path, out: Path | None = None) -> Path:
    lay = scan_template(path)
    out = out or Path(path).with_suffix(".layout.json")
    out.write_text(json.dumps(lay, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
