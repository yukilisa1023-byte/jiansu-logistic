# -*- coding: utf-8 -*-
"""给 Trilium 笔记里的 HTML 附件补一个「打开交互图」链接(手动拖附件后跑)。

用法: python tools/trilium_attach_link.py [--note wKtQQHjYBVsN] [--match .html]
"""
import argparse
import io
import os
import re
import sys
import urllib.parse
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parents[1]
MARK = "见素物流 · 领星流程图（交互版）"


def load_env() -> dict:
    env = {}
    p = BASE_DIR / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--note", default=os.environ.get("TRILIUM_JOURNAL_ID", ""))
    ap.add_argument("--match", default=".html")
    args = ap.parse_args()
    env = load_env()
    note = args.note or env.get("TRILIUM_JOURNAL_ID")
    if not (note and env.get("TRILIUM_TOKEN") and env.get("TRILIUM_BASE")):
        sys.exit("缺 TRILIUM_JOURNAL_ID/TRILIUM_TOKEN/TRILIUM_BASE(.env)")
    H = {"Authorization": f"Bearer {env['TRILIUM_TOKEN']}"}
    base = env["TRILIUM_BASE"].rstrip("/")
    r = requests.get(f"{base}/etapi/notes/{note}/attachments", headers=H, timeout=10)
    r.raise_for_status()
    att = next((a for a in r.json() if args.match in a.get("title", "")), None)
    if not att:
        sys.exit(f"笔记 {note} 里没有 *{args.match} 附件,先在 Trilium 编辑器里把 HTML 拖进来")
    href = (f"api/attachments/{att['attachmentId']}/download/"
            f"{urllib.parse.quote(att['title'])}")
    block = (f'<h3>{MARK}</h3><p><a href="{href}" target="_blank">'
             f'打开交互流程图（浏览器标签页）</a> —— {att["title"]}</p>')
    cur = requests.get(f"{base}/etapi/notes/{note}/content", headers=H, timeout=10).text
    if MARK in cur:
        cur = re.sub(rf"<h3>{re.escape(MARK)}</h3>.*?(?=<h[23]>|$)", block, cur, flags=re.S)
    else:
        cur = cur.rstrip() + "\n" + block
    r = requests.put(f"{base}/etapi/notes/{note}/content",
                     headers={**H, "Content-Type": "text/plain"},
                     data=cur.encode("utf-8"), timeout=20)
    r.raise_for_status()
    print(f"链接已写入:{att['title']} -> {href}")


if __name__ == "__main__":
    main()
