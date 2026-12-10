"""领星开放平台客户端(签名/限流/白名单处理)。

签名算法: sign = base64(AES-ECB(key=app_id, pkcs7(md5(参数串).hexdigest().upper())))
参数串 = query+body 合并按 key ASCII 排序,跳过 None/"",dict/list 转紧凑 JSON 拼 k=v&k=v。

IP 白名单只放行云服务器,本机调用需 SOCKS 隧道:
    ssh -i ~/.ssh/<你的密钥> -N -D 127.0.0.1:1080 <用户>@<云服务器IP>
    HTTPS_PROXY=socks5h://127.0.0.1:1080 HTTP_PROXY=socks5h://127.0.0.1:1080 \
      NO_PROXY=127.0.0.1,localhost uv run python manage.py sync_shipments

移植自 meayll-kol/influencers/lingxing.py(已 production 验证),凭证改读环境变量。
"""
import base64
import hashlib
import json
import os
import re
import threading
import time

import requests
from Crypto.Cipher import AES

TIMEOUT = 40
IP_CACHE_TTL = 600

_token = None
_LAST_REQ = [0.0]
# 多线程 web/gunicorn 下限流计数要串行;命令单线程时无额外开销
_RATE_LOCK = threading.Lock()

_PATH_GAP = {
    "/erp/sc/data/fba_report/shipmentPlanLists": 3.0,
}

# 写接口(有副作用) —— 网络异常时绝不自动重试:重试写可能重复建 STA/重复发货
WRITE_PATHS = {
    "/amzStaServer/openapi/inbound-plan/createInboundPlan",
    "/amzStaServer/openapi/inbound-plan/cancelInboundPlan",
    "/amzStaServer/openapi/inbound-packing/setPackingInformation",
    "/amzStaServer/openapi/inbound-packing/updateShipmentPacking",
    "/amzStaServer/openapi/inbound-packing/setLocalPackingInformation",
    "/amzStaServer/openapi/inbound-shipment/generatePlacementOptions",
    "/amzStaServer/openapi/inbound-shipment/confirmPlacementOption",
    "/amzStaServer/openapi/inbound-shipment/generateTransportList",
    "/amzStaServer/openapi/inbound-shipment/generateDeliveryDateList",
    "/amzStaServer/openapi/inbound-shipment/commitStaDeliverTime",
    "/amzStaServer/openapi/inbound-shipment/setDeliveryService",
    "/erp/sc/storage/shipment/printFbaLabels",
    "/amzStaServer/openapi/inbound-shipment/updateShipmentTrack",
    "/erp/sc/routing/storage/shipment/updateListLogistics",
    "/erp/sc/routing/storage/shipment/updateCustomCost",
    "/erp/sc/storage/shipment/sendGoods",
    "/erp/sc/routing/storage/shipment/createReadySendOrder",
    "/erp/sc/routing/storage/shipment/createReadySendOrderByShipmentPlan",
    "/erp/sc/routing/storage/shipment/createSendedOrder",
    "/erp/sc/routing/storage/shipment/releaseStock",
    "/erp/sc/routing/storage/shipment/lockStock",
    "/basicOpen/openapi/fbaShipment/deleteShipmentList",
}


def _cred() -> dict:
    return {
        "app_id": os.environ["LINGXING_APP_ID"],
        "app_secret": os.environ["LINGXING_APP_SECRET"],
        "host": os.environ.get("LINGXING_HOST", "openapi.lingxingerp.com"),
    }


def current_ip():
    cached = getattr(current_ip, "_cache", None)
    if cached and time.time() - cached[1] < IP_CACHE_TTL:
        return cached[0]
    for url in ("https://api.ipify.org", "https://myip.ipip.net",
                "https://ifconfig.me/ip", "https://ip.3322.net"):
        try:
            r = requests.get(url, timeout=8)
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)", r.text)
            if m:
                current_ip._cache = (m.group(1), time.time())
                return m.group(1)
        except Exception:
            continue
    return None


def get_token(force: bool = False):
    global _token
    if not force and _token and time.time() < _token["expires_at"]:
        return _token["access_token"], None
    cred = _cred()
    host = cred["host"]
    try:
        resp = requests.post(
            f"https://{host}/api/auth-server/oauth/access-token",
            data={"appId": cred["app_id"], "appSecret": cred["app_secret"]},
            timeout=TIMEOUT,
        )
    except requests.exceptions.Timeout:
        return None, f"领星请求超时({TIMEOUT}s)"
    except requests.exceptions.ConnectionError:
        return None, f"连不上领星({host})—— 检查网络/SOCKS 隧道"
    if resp.status_code == 403 and "not allowed" in resp.text:
        return None, (f"领星IP白名单未放行当前出口IP {current_ip()} —— "
                      "领星后台 设置→业务配置→全局→开放接口 添加;本机先开 SOCKS 隧道")
    if resp.status_code != 200:
        return None, f"领星token接口 HTTP {resp.status_code}: {resp.text[:120]}"
    try:
        data = resp.json()
    except ValueError:
        return None, f"领星token接口返回非 JSON: {resp.text[:120]}"
    if data.get("code") not in (0, "200", 200):
        return None, f"领星token接口 code {data.get('code')}: {data.get('msg', '')}"
    d = data.get("data") or {}
    if not d.get("access_token"):
        return None, f"领星token接口没返回 access_token: {str(data)[:120]}"
    _token = {
        "access_token": d["access_token"],
        "expires_at": time.time() + int(d.get("expires_in", 3600)) - 300,
    }
    return _token["access_token"], None


def _pkcs7(b: bytes) -> bytes:
    n = 16 - len(b) % 16
    return b + bytes([n]) * n


def _compact(val) -> str:
    # 不要 sort_keys: 嵌套 dict/list 必须与请求体逐字节一致,否则 2001006 sign not correct
    return json.dumps(val, ensure_ascii=False, separators=(",", ":"))


def generate_sign(params: dict, app_id: str) -> str:
    items = []
    for key in sorted(params.keys()):
        val = params[key]
        if val is None or val == "":
            continue
        if isinstance(val, (dict, list, tuple)):
            val = _compact(val)
        items.append(f"{key}={val}")
    md5hex = hashlib.md5("&".join(items).encode("utf-8")).hexdigest().upper()
    cipher = AES.new(app_id.encode("utf-8"), AES.MODE_ECB)
    return base64.b64encode(cipher.encrypt(_pkcs7(md5hex.encode("utf-8")))).decode()


def fetch_all(path: str, extra_body: dict | None = None, page_size: int = 100,
              max_pages: int = 500):
    """分页拉全量:返回 (rows, 错误串)。接口回 list 或 {list: [...]} 都兼容,
    页不满 page_size 即结束。"""
    rows = []
    offset = 0
    for _ in range(max_pages):
        body = {"offset": offset, "length": page_size, **(extra_body or {})}
        data, err = call(path, body)
        if err:
            return None, err
        if isinstance(data, list):
            page = data
        elif isinstance(data, dict):
            page = data.get("list") or data.get("data") or []
        else:
            page = []
        rows.extend(page)
        if len(page) < page_size:
            return rows, None
        offset += len(page)
    return None, f"超过 {max_pages} 页未拉完: {path}"


def call(path: str, body: dict | None = None, method: str = "POST"):
    """业务接口调用(默认 POST,个别主数据接口是 GET);
    返回 (data, 错误串)。token 过期重取;限流 3001008 退避重试。
    GET 时 body 转为 query 参数,其余逻辑一致。"""
    cred = _cred()
    host = cred["host"]
    for attempt in (0, 1, 2, 3, 4):
        with _RATE_LOCK:
            gap = time.time() - _LAST_REQ[0]
            need = max(0.6, _PATH_GAP.get(path, 0))
            if gap < need:
                time.sleep(need - gap)
            _LAST_REQ[0] = time.time()
        token, err = get_token(force=attempt == 1)
        if err:
            return None, err
        params = {
            "app_key": cred["app_id"],
            "access_token": token,
            "timestamp": int(time.time()),
        }
        sign_params = dict(params)
        if body:
            sign_params.update(body)
        params["sign"] = generate_sign(sign_params, cred["app_id"])
        try:
            if method == "GET":
                q = dict(params)
                q.update(body or {})
                resp = requests.get(f"https://{host}{path}", params=q, timeout=TIMEOUT)
            else:
                resp = requests.post(f"https://{host}{path}", params=params,
                                     json=body or {}, timeout=TIMEOUT)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            if path in WRITE_PATHS:
                return None, (f"连不上领星({host}): {e.__class__.__name__} —— 写接口不自动重试,"
                              "确认服务端没收到后手动重发")
            if attempt >= 2:
                return None, f"连不上领星({host}): {e.__class__.__name__} —— 已重试 2 次"
            time.sleep((2, 5)[attempt])
            continue
        if resp.status_code == 403 and "not allowed" in resp.text:
            return None, (f"领星IP白名单未放行当前出口IP {current_ip()} —— "
                          "领星后台 设置→业务配置→全局→开放接口 添加")
        try:
            data = resp.json()
        except ValueError:
            return None, f"领星返回非JSON HTTP {resp.status_code}: {resp.text[:120]}"
        code = data.get("code")
        if code == 0:
            return data.get("data"), None
        if code in (2001003, 2001008) and attempt == 0:
            continue
        if code == 3001008:
            # 写接口被限流时请求可能已到达 —— 不自动重发(同网络异常分支策略)
            if path in WRITE_PATHS:
                return None, f"领星接口 {path}: 请求频率过高(限流),写接口不自动重试,确认未生效后再手动发"
            if attempt < 4:
                # 读接口短退避:长轮询里 5/15/30/60s 会把建单确认拖成分钟级
                time.sleep((2, 4, 8, 12)[attempt])
                continue
        if code == 3001008:
            return None, f"领星接口 {path}: 一直限流,已退避 4 次"
        msg = data.get("message", data.get("msg", ""))
        detail = data.get("error_details") or ""
        return None, (f"领星接口 {path} code {code}: {msg}"
                      + (f" | {detail}" if detail else ""))
    return None, f"领星接口 {path}: 限流重试后仍失败"
