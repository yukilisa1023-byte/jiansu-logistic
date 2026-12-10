"""货代平台(nextsls 系)客户端:会话 cookie + /rest 接口 + 下单导入 + 标签 + 取消。

移植自 meayll-kol/influencers/ydt_portal.py(2026-09/10 生产验证)。要点:
- 登录不在这里:react SPA 表单直登不通,登录桥接 meayll-kol 的 Playwright 命令(fw_login)
- 查询走 stdlib urllib 直连;强制不走系统代理(货代域名配 SOCKS 会挂)
- 平台形态:服务端驱动 UI,数据在 components.gridView.table.dataSource,字段是 HTML 片段
- **上传表单 = 下单**(没有二次提交),调用方必须带确认闸
- 下载系统标签是 GET;POST 会 500
"""
import base64
import json
import os

import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .sites import FORWARDERS, HOME_PATH, state_path

ENDPOINTS = {
    "shipments": "/rest/tms/wos/shipment/lists",
    "detail": "/rest/tms/wos/shipment/view",
    "labels": "/rest/tms/wos/shipment/download_label",
}
IMPORT_UPLOAD = "/rest/tms/wos/shipment/excel_new_import_save"
IMPORT_MIME = {
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
TABS = ("ready", "picked", "in_transit", "delivered", "returned", "cancelled", "all")
TAB_CN = {"ready": "已下单", "picked": "已收货", "in_transit": "转运中",
          "delivered": "已签收", "returned": "退件", "cancelled": "已取消", "all": "全部"}

# 强制直连:进程里可能挂着 SOCKS 代理(领星隧道),货代域名不能走它
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SessionExpired(Exception):
    pass


class TransientError(RuntimeError):
    """网络抖动(可安全重试的读请求);仍是 RuntimeError,调用方原有捕获不变。"""


def cookies(site: str) -> str:
    st = state_path(site)
    if not st.exists():
        raise SessionExpired(f"无会话文件 {st.name},先跑 fw_login --site {site}")
    try:
        blob = json.loads(st.read_text(encoding="utf-8"))
    except ValueError:
        raise SessionExpired(f"会话文件损坏,重跑 fw_login --site {site}")
    return "; ".join(f"{c['name']}={c['value']}" for c in blob.get("cookies", []))


def _request(site: str, path: str, body=None, method=None, timeout=30):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        FORWARDERS[site] + path, data=data,
        headers={"Content-Type": "application/json", "Cookie": cookies(site),
                 "X-Requested-With": "XMLHttpRequest",
                 "Referer": FORWARDERS[site] + HOME_PATH},
        method=method or ("POST" if data is not None else "GET"))
    try:
        return _OPENER.open(req, timeout=timeout).read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise SessionExpired(f"HTTP {e.code}(会话多半失效,重跑 fw_login --site {site})")
        raise RuntimeError(f"{site} 接口 HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TransientError(f"连不上 {site}: {getattr(e, 'reason', e)}")


def get(site: str, path: str, body=None, method=None, retries: int = 0):
    """retries 只给只读查询用;取消/下单等有副作用的 GET 保持 0,绝不自动重发。"""
    attempt = 0
    while True:
        try:
            raw = _request(site, path, body, method)
            break
        except TransientError:
            if attempt >= retries:
                raise
            attempt += 1
            time.sleep(attempt)
    try:
        env = json.loads(raw)
    except ValueError:
        raise SessionExpired(f"返回非 JSON(多半被踢回登录页),重跑 fw_login: {raw[:80]}")
    if not isinstance(env, dict):
        raise RuntimeError(f"返回结构异常: {raw[:120]}")
    if str(env.get("success")) not in ("1", "True"):
        info = env.get("info", "")
        if "unauthorized" in info or env.get("errorCode") == 10001:
            raise SessionExpired(f"会话失效,重跑 fw_login --site {site}")
        raise RuntimeError(f"接口报错: {info}")
    return env.get("data")


def _lines(html) -> list[str]:
    return [x for x in (re.sub(r"<[^>]*>", "", p).strip()
                        for p in re.split(r"<br\s*/?>", html or "")) if x]


def _qty(v):
    if isinstance(v, (int, float)):
        return int(v)
    m = re.match(r"(\d+)", re.sub(r"<[^>]*>", "", str(v or "")).strip())
    return int(m.group(1)) if m else ""


def _num(v):
    """重量/金额保留小数(不能复用 _qty,2509.47 会被截成 2509)。"""
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"-?\d+(?:\.\d+)?", re.sub(r"<[^>]*>", "", str(v or "")).strip())
    return float(m.group(0)) if m else None


def _tracking(carrier_html) -> str:
    ln = _lines(carrier_html)
    for x in ln[1:]:
        if re.fullmatch(r"[A-Z0-9]{10,}", x):
            return x
    m = re.search(r"\b([A-Z0-9]{12,})\b", re.sub(r"<[^>]*>", " ", carrier_html or ""))
    return m.group(1) if m else ""


def fba_in_text(text) -> str:
    """FBA 货件号 = FBA + 9 位,共 12 位。长度必须写死,否则贪婪匹配会吞掉箱号。"""
    m = re.search(r"FBA[0-9A-Z]{9}", str(text or ""))
    return m.group(0) if m else ""


def parse_shipments(data: dict) -> list[dict]:
    """解析运单列表。结构对不上必须抛错(fail-closed):静默返回 [] 会让查重放行。"""
    try:
        table = data["components"]["gridView"]["table"]
    except (KeyError, TypeError):
        raise RuntimeError("运单列表结构无法解析(平台页面可能改版),停止查重/查单,先人工核实")
    out = []
    for r in table.get("dataSource") or []:
        sid = _lines(r.get("shipment_id"))
        loc = _lines(r.get("to_address_country"))
        last = _lines(r.get("last_tracking"))
        fbas = [x for x in sid[1:] if re.fullmatch(r"FBA[0-9A-Z]{9}", x)]
        out.append({
            "运单号": r.get("shipment_number") or (sid[0] if sid else ""),
            "FBA货件号": fbas[0] if fbas else "",
            "FBA货件号列表": fbas,
            "服务": r.get("service", ""),
            "仓码": r.get("to_warehouse_code", ""),
            "收件人": r.get("to_address_name", ""),
            "国家": loc[0] if loc else "",
            "邮编": loc[1] if len(loc) > 1 else "",
            "箱数": _qty(r.get("parcel_count")),
            "承运商": (_lines(r.get("outer_carrier")) or [""])[0],
            "追踪码": _tracking(r.get("outer_carrier")),
            "最新轨迹": last[-1] if last else "",
            "实重": _num(r.get("actual_weight")),
            "计费重": _num(r.get("chargeable_weight")),
            "运费": _num(r.get("sell_charge_amount")),
            "_id": r.get("id", ""),
        })
    return out


def shipments(site: str, tab="all", page=1, size=100, keyword=""):
    body = {"timeLimit": 0, "page": page, "pageSize": size, "activeTab": tab,
            "scenes": 0, "keywords": keyword}
    data = get(site, ENDPOINTS["shipments"], body, retries=1)
    total = (((data or {}).get("components") or {}).get("gridView") or {}).get(
        "table", {}).get("pagination", {}).get("total")
    return parse_shipments(data), total


def all_shipments(site: str, keyword="", size=100) -> list[dict]:
    """keywords 是模糊匹配 —— 翻全量后自己精确比对。"""
    seen, out, page, prev = set(), [], 1, 0
    while True:
        rows, total = shipments(site, tab="all", page=page, size=size, keyword=keyword)
        for r in rows:
            if r["运单号"] not in seen:
                seen.add(r["运单号"])
                out.append(r)
        if not rows or (total is not None and len(out) >= total):
            break
        if len(out) == prev:
            break
        prev = len(out)
        page += 1
    return out


def find_by_fba(site: str, fba: str, include_cancelled: bool = False) -> list[dict]:
    """按 FBA 号精确找运单(先模糊搜再精确过滤)。
    默认排除已取消:取消后重下同一 FBA 时不能被旧单挡查重,也不能拿旧单去下标签。"""
    rows, _ = shipments(site, tab="all", size=100, keyword=fba)
    rows = [r for r in rows if fba in r["FBA货件号列表"]]
    if include_cancelled:
        return rows
    return [r for r in rows if "已取消" not in (r.get("最新轨迹") or "")]


def find_by_sn(site: str, sn: str) -> dict | None:
    rows, _ = shipments(site, tab="all", size=100, keyword=sn)
    return next((r for r in rows if r["运单号"] == sn), None)


def _walk_objs(node, key):
    out = []
    if isinstance(node, dict):
        if key in node:
            out.append(node)
        for v in node.values():
            out += _walk_objs(v, key)
    elif isinstance(node, list):
        for v in node:
            out += _walk_objs(v, key)
    return out


def fee_lines(site: str, sn: str, row_id=None) -> list[dict] | None:
    """货代详情的费用行[{type, amount, currency}]。没费用表返回 None。

    type 形如「运费 (51.00/KG)」,金额在 charge 里(可能带 HTML)。"""
    hit = {"_id": row_id} if row_id is not None else find_by_sn(site, sn)
    if not hit:
        return None
    d = get(site, ENDPOINTS["detail"], {"id": hit["_id"]}, retries=1)
    out = []
    for obj in _walk_objs(d, "charge_type"):
        txt = re.sub(r"<[^>]*>", " ", str(obj.get("charge") or ""))
        m = re.search(r"-?\d+(?:\.\d+)?", txt)
        if not m:
            continue
        kind = re.sub(r"<[^>]*>", " ", str(obj.get("charge_type") or ""))
        kind = " ".join(kind.split())
        if not kind:
            continue
        out.append({"type": kind, "amount": float(m.group()),
                    "currency": (obj.get("currency") or "CNY").strip()})
    return out or None


def box_tracking_map(site: str, sn: str, row_id=None):
    """{领星箱号: 承运商单号} —— 每箱一个单号,不是共用主单号。
    已有列表行(_id)时传入 row_id,省一次 find_by_sn 查询。"""
    hit = {"_id": row_id} if row_id is not None else find_by_sn(site, sn)
    if not hit:
        return None
    d = get(site, ENDPOINTS["detail"], {"id": hit["_id"]}, retries=1)
    out = {}
    for obj in _walk_objs(d, "outer_carrier_code"):
        box = next((x for x in _lines(obj.get("number"))
                    if re.fullmatch(r"FBA[0-9A-Z]{6,}U\d+", x)), "")
        if box:
            out[box] = _tracking(obj.get("outer_carrier_code"))
    return out or None


UA =("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def _raw_post(site: str, path: str, body: bytes, ctype: str) -> dict:
    req = urllib.request.Request(
        FORWARDERS[site] + path, data=body,
        headers={"Cookie": cookies(site), "Content-Type": ctype,
                 "X-Requested-With": "XMLHttpRequest", "User-Agent": UA,
                 "Origin": FORWARDERS[site],
                 "Referer": FORWARDERS[site] + "/tms/wos/shipment"})
    try:
        raw = _OPENER.open(req, timeout=180).read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise SessionExpired(f"HTTP {e.code}(会话多半失效,重跑 fw_login --site {site})")
        return {"success": 0, "info": f"HTTP {e.code}"}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"success": 0,
                "info": f"网络异常({getattr(e, 'reason', e)}),下单状态未知 —— "
                        f"先 fw_query --site {site} --fba <FBA> 核实是否已生成运单,别直接重跑"}
    try:
        env = json.loads(raw)
    except ValueError:
        return {"success": 0, "info": raw[:200]}
    return env if isinstance(env, dict) else {"success": 0, "info": str(env)[:200]}


def upload_form(site: str, path: str) -> dict:
    """上传填好的货代表单。⚠️ 上传成功 = 下单成功,没有二次提交。调用方带确认闸。
    2026-12 平台把入口从 multipart 改成 JSON(name + data-URI),multipart 会被 nginx 403。"""
    p = Path(path)
    mime = IMPORT_MIME.get(p.suffix.lower(), "application/octet-stream")
    data_uri = "data:%s;base64,%s" % (mime, base64.b64encode(p.read_bytes()).decode())
    body = json.dumps({"name": p.name, "file": data_uri}).encode("utf-8")
    return _raw_post(site, IMPORT_UPLOAD, body, "application/json")


def cancel_shipment(site: str, row_id) -> tuple[bool, str]:
    """提交取消请求。⚠️ 返回 True 只代表平台接受了请求,不等于已取消 ——
    调用方必须 is_cancelled() 回查(有些平台/状态根本不支持接口取消)。"""
    try:
        env = get(site, "/rest/tms/wos/shipment/cancel?id=%s" % row_id, None)
    except RuntimeError as e:  # get() 对 success!=1 已抛错:平台拒绝/接口报错
        return False, f"平台拒绝取消: {e}"
    return True, (env or {}).get("info", "") if isinstance(env, dict) else ""


def is_cancelled(site: str, sn: str) -> bool:
    """按运单号查「已取消」页签,精确命中才算真取消。"""
    rows, _ = shipments(site, tab="cancelled", size=50, keyword=sn)
    return any(r["运单号"] == sn for r in rows)


SCAN_ROWS, SCAN_COLS = 100, 50


def _sheet_text(rows) -> str:
    """二维单元格 → 空格拼接;None/公式空值跳过。"""
    out = []
    for row in rows:
        for c in row:
            v = getattr(c, "value", c)   # openpyxl Cell / xlrd 裸值
            if v not in (None, ""):
                out.append(str(v))
    return " ".join(out)


def _file_text(path: str) -> str:
    """读表单文本:所有 sheet、前 100 行×50 列;公式无缓存值时再读公式串兜底。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    if p.suffix.lower() == ".xls":
        import warnings

        import xlrd
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wb = xlrd.open_workbook(str(p))
            texts = []
            for sh in wb.sheets():
                rows = [[sh.cell_value(r, c) for c in range(min(sh.ncols, SCAN_COLS))]
                        for r in range(min(sh.nrows, SCAN_ROWS))]
                texts.append(_sheet_text(rows))
        return " ".join(texts)

    import openpyxl
    texts = []
    for data_only in (True, False):
        wb = openpyxl.load_workbook(p, data_only=data_only)
        for ws in wb.worksheets:
            rows = ws.iter_rows(min_row=1, max_row=SCAN_ROWS, max_col=SCAN_COLS)
            texts.append(_sheet_text(rows))
        if any(re.search(r"FBA[0-9A-Z]{9}", t.upper()) for t in texts):
            break   # 有缓存值就够了,不再读公式串(避免公式里的无关文本)
    return " ".join(texts)


def order_no_in_file(path: str) -> str:
    """从货代表单抓客户单号(FBA 形态)当确认闸凭据;大小写归一。"""
    return fba_in_text(_file_text(path).upper())


def fbas_in_file(path: str) -> list[str]:
    """文件里出现的全部 FBA 货件号(查重要覆盖所有,不只第一个)。"""
    return sorted(set(re.findall(r"FBA[0-9A-Z]{9}", _file_text(path).upper())))


def download_labels(site: str, ids: list[str], out_dir: Path,
                    label_type="system_parcel", data_type="one",
                    tab="all") -> tuple[Path | None, str | None]:
    """下载系统标签(GET!POST 会 500)。ids = 列表行的 _id。"""
    q = {
        "data_type": data_type, "type": label_type, "form_id": "more-shipment-export",
        "change_fields[type]": "", "ids": ",".join(str(i) for i in ids),
        "search": json.dumps({"page": 1, "pageSize": 30, "activeTab": tab},
                             separators=(",", ":")),
    }
    url = FORWARDERS[site] + ENDPOINTS["labels"] + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={
        "Cookie": cookies(site), "X-Requested-With": "XMLHttpRequest",
        "Referer": FORWARDERS[site] + HOME_PATH})
    try:
        resp = _OPENER.open(req, timeout=120)
        raw = resp.read()
        disp = resp.headers.get("content-disposition", "")
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}: {e.read()[:120].decode('utf-8', 'ignore')}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return None, f"连不上 {site}: {getattr(e, 'reason', e)}"
    if raw.lstrip()[:1] == b"<":
        return None, f"返回 HTML(多半会话失效或参数不对): {raw[:120].decode('utf-8', 'ignore')}"
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disp)
    name = m.group(1) if m else f"{ids[0]}.pdf"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / re.sub(r'[\\/:*?"<>|]', "_", name)
    # 并发下载多个 FBA 时写临时文件再原子替换,避免同目录写交锋/读半包
    tmp = path.with_name(
        path.name + f".{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    return path, None
