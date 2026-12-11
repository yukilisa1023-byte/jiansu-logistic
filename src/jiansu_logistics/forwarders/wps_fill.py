"""用 WPS COM 填 xlsx 模板并插入浮动图片(保留 sharedStrings/原格式)。

venv 没有 win32com,调用全局 Python 执行。
"""
import json
import subprocess
from pathlib import Path

_GLOBAL_PY = Path(r"C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe")

SCRIPT = r'''
import json, sys
import win32com.client as win32
spec = json.load(open(sys.argv[1], encoding="utf-8"))
app = win32.Dispatch("Ket.Application")
app.Visible = False
app.DisplayAlerts = False
wb = app.Workbooks.Open(spec["template"])
ws = wb.Worksheets(1)
if spec.get("clear_from"):
    start = spec["clear_from"]
    ws.Rows(f"{start}:{spec.get('clear_to', 500)}").ClearContents()
    for i in range(ws.Shapes.Count, 0, -1):
        try:
            if ws.Shapes(i).TopLeftCell.Row >= start:
                ws.Shapes(i).Delete()
        except Exception:
            pass
for addr, val in spec["cells"].items():
    ws.Range(addr).Value = val
for item in spec.get("images") or []:
    cell = ws.Range(item["cell"])
    shape = ws.Shapes.AddPicture(item["path"], False, True,
                                 cell.Left + 2, cell.Top + 2, item.get("size", 54),
                                 item.get("size", 54))
wb.SaveAs(spec["out"], FileFormat=51)
wb.Close(False)
app.Quit()
print("filled", spec["out"])
'''


def fill(template: Path, out: Path, cells: dict, images: list[dict],
         global_py: Path = _GLOBAL_PY, clear_from: int = 0,
         clear_to: int = 500) -> None:
    spec = Path(out).with_suffix(".fill.json")
    spec.write_text(json.dumps({"template": str(template), "out": str(out),
                                "cells": cells, "images": images,
                                "clear_from": clear_from, "clear_to": clear_to},
                               ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([str(global_py), "-c", SCRIPT, str(spec)],
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"WPS 填充失败: {r.stderr.strip()[:300]}")
    if not Path(out).exists():
        raise RuntimeError("WPS 没有产出文件")
