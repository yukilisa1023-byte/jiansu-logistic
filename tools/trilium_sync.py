# -*- coding: utf-8 -*-
"""把 docs/lingxing-flow.md 同步到 Trilium(幂等:同名子笔记存在则更新)。

用法: python tools/trilium_sync.py [--md docs/lingxing-flow.md] [--title 见素物流 · 领星全流程（2026-12-02）]
依赖 .env: TRILIUM_BASE / TRILIUM_TOKEN / TRILIUM_PARENT_ID
"""
import argparse
import base64
import os
import re
import sys
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parents[1]
TITLE = "见素物流 · 领星全流程（2026-12-02）"


def load_env() -> dict:
    env = {}
    p = BASE_DIR / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    env.update({k: os.environ[k] for k in ("TRILIUM_BASE", "TRILIUM_TOKEN", "TRILIUM_PARENT_ID")
                if k in os.environ})
    return env


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def inline(s: str) -> str:
    s = esc(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    return s


def md_to_html(md: str) -> str:
    out, i = [], 0
    lines = md.splitlines()
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            i += 1
            buf = []
            while i < len(lines) and not lines[i].startswith("```"):
                buf.append(esc(lines[i]))
                i += 1
            out.append("<pre><code>" + "\n".join(buf) + "</code></pre>")
            i += 1
            continue
        if line.startswith("#"):
            m = re.match(r"(#{1,6})\s+(.*)", line)
            if m:
                out.append(f"<h{len(m.group(1))}>{inline(m.group(2))}</h{len(m.group(1))}>")
                i += 1
                continue
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(lines[i])
                i += 1
            table = ["<table border='1' cellspacing='0' cellpadding='4'>"]
            for n, row in enumerate(rows):
                cells = [c.strip() for c in row.strip().strip("|").split("|")]
                if n == 1 and all(set(c) <= set("-: ") for c in cells):
                    continue
                tag = "th" if n == 0 else "td"
                table.append("<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>")
            table.append("</table>")
            out.append("\n".join(table))
            continue
        if re.match(r"^\s*[-*]\s+", line):
            items = []
            while i < len(lines) and re.match(r"^\s*[-*]\s+", lines[i]):
                items.append(inline(re.sub(r"^\s*[-*]\s+", "", lines[i])))
                i += 1
            out.append("<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>")
            continue
        if line.strip():
            out.append(f"<p>{inline(line)}</p>")
        i += 1
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", default=str(BASE_DIR / "docs" / "lingxing-flow.md"))
    ap.add_argument("--title", default=TITLE)
    ap.add_argument("--parent", default="", help="父笔记 ID(缺省用 .env TRILIUM_PARENT_ID)")
    ap.add_argument("--diagram", default="", help="流程图 PNG;给了就同步到原笔记(领星端后面)")
    args = ap.parse_args()
    env = load_env()
    for k in ("TRILIUM_BASE", "TRILIUM_PARENT_ID"):
        if not env.get(k):
            sys.exit(f"缺 {k}(写进 .env)")
    token = env.get("TRILIUM_TOKEN", "")
    if not token:
        token_file = Path.home() / ".trilium_etapi"
        token = token_file.read_text(encoding="utf-8").strip() if token_file.exists() else ""
    if not token:
        sys.exit("缺 TRILIUM_TOKEN(.env 或 ~/.trilium_etapi)")
    # TriliumNext 0.108 的 ETAPI 只认裸 token,不能加 Bearer/ETAPI 前缀
    H = {"Authorization": token}
    base = env["TRILIUM_BASE"].rstrip("/")
    parent = args.parent or env["TRILIUM_PARENT_ID"]
    content = md_to_html(Path(args.md).read_text(encoding="utf-8"))

    # 本版 TriliumNext 无 /children 接口;用 /etapi/notes?search= 查同名子笔记
    child = None
    r = requests.get(f"{base}/etapi/notes", params={"search": args.title[:16]},
                     headers=H, timeout=10)
    r.raise_for_status()
    for ch in r.json().get("results", []):
        if not ch.get("title", "").startswith(args.title[:16]):
            continue
        parents = ch.get("parentNoteIds") or []
        if not parents or parent in parents:
            child = ch["noteId"]
            break
    if child:
        r = requests.put(f"{base}/etapi/notes/{child}/content",
                         headers={**H, "Content-Type": "text/plain"},
                         data=content.encode("utf-8"), timeout=15)
        r.raise_for_status()
        print(f"已更新 Trilium 子笔记 {child}")
    else:
        r = requests.post(f"{base}/etapi/create-note", headers=H, timeout=15,
                          json={"parentNoteId": parent, "title": args.title,
                                "type": "text", "content": content})
        r.raise_for_status()
        child = r.json()["note"]["noteId"]
        print(f"已新建 Trilium 子笔记 {child}")
    back = requests.get(f"{base}/etapi/notes/{child}/content", headers=H, timeout=10).text
    print(f"回读 {len(back)} 字节;含表格={'<table' in back}")

    if args.diagram:
        journal = env.get("TRILIUM_JOURNAL_ID")
        if not journal:
            sys.exit("缺 TRILIUM_JOURNAL_ID(流程图挂在哪个笔记下)")
        diagram = Path(args.diagram)
        raw = diagram.read_bytes()
        b64 = base64.b64encode(raw).decode()
        mime = "image/svg+xml" if diagram.suffix.lower() == ".svg" else "image/png"
        import hashlib
        digest = hashlib.sha256(raw).hexdigest()[:16]
        mark = "见素物流 · 领星流程图"
        block = (f'<h2>{mark}</h2><!--diagram:{digest}--><p><img src="data:{mime};base64,{b64}" '
                 f'alt="领星全流程" style="max-width:100%"></p>')
        cur = requests.get(f"{base}/etapi/notes/{journal}/content",
                           headers=H, timeout=10).text
        if f"<!--diagram:{digest}-->" in cur:
            print("流程图未变化,跳过(避免重复附件)")
            return
        idx = cur.find(mark)
        if idx >= 0:
            # 手工编辑后标题可能带 <span>/样式,按位置替换整段,不用死板正则
            start = cur.rfind("<h2", 0, idx)
            end_h2 = cur.find("</h2>", idx)
            nxt = cur.find("<h2", end_h2 + 5) if end_h2 >= 0 else -1
            end = nxt if nxt >= 0 else len(cur)
            cur = cur[:start] + block + cur[end:]
            verb = "更新"
        else:
            cur = cur.rstrip() + chr(10) + block
            verb = "追加"
        r = requests.put(f"{base}/etapi/notes/{journal}/content",
                         headers={**H, "Content-Type": "text/plain"},
                         data=cur.encode("utf-8"), timeout=30)
        r.raise_for_status()
        print(f"原笔记流程图已{verb}（{journal}）")


if __name__ == "__main__":
    main()
