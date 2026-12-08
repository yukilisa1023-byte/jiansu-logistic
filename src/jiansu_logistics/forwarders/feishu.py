"""飞书应用机器人:发文本 + 上传 PDF 物流发票。

需要环境变量:
  FEISHU_APP_ID / FEISHU_APP_SECRET
  FEISHU_CHAT_ID (机器人所在群/会话的 chat_id)
应用需开启机器人能力,权限 im:message、im:resource。
"""
import json
import os
import time
from pathlib import Path

import requests

BASE = "https://open.feishu.cn/open-apis"
_token_cache = {"value": "", "expires_at": 0.0}


def tenant_token() -> str:
    now = time.time()
    if _token_cache["value"] and now < _token_cache["expires_at"]:
        return _token_cache["value"]
    app_id = os.environ.get("FEISHU_APP_ID", "")
    secret = os.environ.get("FEISHU_APP_SECRET", "")
    if not app_id or not secret:
        raise RuntimeError("缺 FEISHU_APP_ID / FEISHU_APP_SECRET")
    r = requests.post(f"{BASE}/auth/v3/tenant_access_token/internal",
                      json={"app_id": app_id, "app_secret": secret},
                      timeout=20, proxies={"http": None, "https": None})
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"飞书 token 失败: {data}")
    _token_cache["value"] = data["tenant_access_token"]
    _token_cache["expires_at"] = now + int(data.get("expire", 7200)) - 120
    return _token_cache["value"]


FILE_TYPES = {".pdf": "pdf", ".mp4": "mp4", ".opus": "opus", ".xls": "stream",
              ".xlsx": "stream", ".doc": "stream", ".docx": "stream",
              ".ppt": "stream", ".pptx": "stream"}


def upload_file(path: Path) -> str:
    token = tenant_token()
    mime = "application/pdf" if path.suffix.lower() == ".pdf" else "application/octet-stream"
    with open(path, "rb") as f:
        r = requests.post(
            f"{BASE}/im/v1/files",
            headers={"Authorization": f"Bearer {token}"},
            data={"file_type": FILE_TYPES.get(path.suffix.lower(), "stream"),
                  "file_name": Path(path).name},
            files={"file": (Path(path).name, f, mime)},
            timeout=120, proxies={"http": None, "https": None})
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"飞书上传失败 {Path(path).name}: {data}")
    return data["data"]["file_key"]


def send(receive_id: str, msg_type: str, content: dict,
         receive_id_type: str = "chat_id"):
    token = tenant_token()
    r = requests.post(
        f"{BASE}/im/v1/messages",
        params={"receive_id_type": receive_id_type},
        headers={"Authorization": f"Bearer {token}"},
        json={"receive_id": receive_id, "msg_type": msg_type,
              "content": json.dumps(content, ensure_ascii=False)},
        timeout=30, proxies={"http": None, "https": None})
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"飞书发送失败: {data}")
    return data


def text(receive_id: str, body: str, receive_id_type: str = "chat_id"):
    return send(receive_id, "text", {"text": body}, receive_id_type)


def file_message(receive_id: str, path: Path, receive_id_type: str = "chat_id"):
    key = upload_file(path)
    return send(receive_id, "file", {"file_key": key}, receive_id_type)


def list_chats(page_size: int = 50) -> list[dict]:
    token = tenant_token()
    out, page_token = [], ""
    while True:
        params = {"page_size": page_size}
        if page_token:
            params["page_token"] = page_token
        r = requests.get(f"{BASE}/im/v1/chats", params=params,
                         headers={"Authorization": f"Bearer {token}"},
                         timeout=20, proxies={"http": None, "https": None})
        data = r.json()
        if data.get("code") != 0:
            raise RuntimeError(f"飞书查群失败: {data}")
        d = data.get("data", {})
        out.extend(d.get("items") or [])
        page_token = d.get("page_token") or ""
        if not d.get("has_more") or not page_token:
            return out


COUNTRY_LABEL = {"DE": "德国", "FR": "法国", "GB": "英国", "IT": "意大利",
                 "ES": "西班牙", "PL": "波兰", "NL": "荷兰", "BE": "比利时",
                 "AT": "奥地利", "SE": "瑞典", "US": "美国", "CA": "加拿大",
                 "JP": "日本"}


def build_text(plan: str, manifest: list[dict]) -> str:
    lines = [f"【见素物流】批次 {plan} 物流发票，请按 FBA/箱号贴标："]
    for m in manifest:
        if m.get("kind") == "fba_label":
            continue
        country = COUNTRY_LABEL.get(m.get("country") or "", m.get("country") or "-")
        boxes = m.get("box_count")
        goods = m.get("goods") or "-"
        lines.append(
            f"{m['fba']} | {country} | {boxes if boxes is not None else '-'} 箱 | {goods}")
    if any(m.get("kind") == "fba_label" for m in manifest):
        lines.append("FBA FBA标签 + 货代物流发票 PDF 随后发送。")
    else:
        lines.append("PDF 物流发票随后发送。")
    return "\n".join(lines)
