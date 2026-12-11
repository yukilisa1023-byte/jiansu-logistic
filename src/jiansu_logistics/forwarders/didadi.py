"""嘀嗒嘀(vip.mydidadi.com)适配:独立 SaaS,不是 nextsls 系。

登录用全局 Python 的 Playwright(venv 里没有 playwright),抓到 token 后
用 requests 直接调 /tms-saas-oms 接口。token 可复用,失效自动重登一次。
"""
import json
import subprocess
import time
from pathlib import Path

import requests

from .sites import YDT_HOME

BASE = "https://vip.mydidadi.com"
API = BASE + "/tms-saas-oms"
STATE = YDT_HOME / ".ydt_state.didadi.json"
_GLOBAL_PY = Path(r"C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe")

LOGIN_SCRIPT = r'''
import json
from playwright.sync_api import sync_playwright
STATE = r"%s"
with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context()
    pg = ctx.new_page()
    tok = {"v": None}
    pg.on("request", lambda r: tok.__setitem__("v", r.headers.get("token") or tok["v"])
          if r.resource_type in ("xhr", "fetch") and "dedicateline" in r.url else None)
    pg.goto("https://vip.mydidadi.com/viplogin", wait_until="domcontentloaded", timeout=60000)
    pg.wait_for_timeout(1200)
    pg.locator("input[type=text]").first.fill("%s")
    pg.locator("input[type=password]").first.fill("%s")
    pg.keyboard.press("Enter")
    pg.wait_for_timeout(4000)
    pg.evaluate("() => { const h=[...document.querySelectorAll('li.topNav')].find(e=>(e.innerText||'').includes('专线订单')); h&&h.click(); }")
    pg.wait_for_timeout(5000)
    cookies = ctx.cookies()
    json.dump({"token": tok["v"], "cookies": cookies, "saved_at": %d},
              open(STATE, "w", encoding="utf-8"))
    b.close()
'''


class DidadiError(RuntimeError):
    pass


def _login(username: str, password: str) -> dict:
    script = LOGIN_SCRIPT % (str(STATE), username, password, int(time.time()))
    r = subprocess.run([str(_GLOBAL_PY), "-c", script], capture_output=True,
                       text=True, timeout=120)
    if r.returncode != 0 or not STATE.exists():
        raise DidadiError(f"登录脚本失败: {r.stderr.strip()[:200]}")
    return json.loads(STATE.read_text(encoding="utf-8"))


def _state(max_age=6 * 3600) -> dict:
    if STATE.exists():
        st = json.loads(STATE.read_text(encoding="utf-8"))
        if st.get("token") and time.time() - float(st.get("saved_at") or 0) < max_age:
            return st
    return {}


def _session(st: dict) -> requests.Session:
    s = requests.Session()
    for c in st.get("cookies") or []:
        s.cookies.set(c.get("name"), c.get("value"),
                      domain=c.get("domain", ".mydidadi.com"), path="/")
    s.headers["token"] = st.get("token") or ""
    return s


def _get(username: str, password: str, path: str, params=None, method="GET", form=None):
    st = _state()
    if not st:
        st = _login(username, password)
    s = _session(st)
    for attempt in range(2):
        if method == "POST":
            r = s.post(API + path, data=form or {}, timeout=30)
        else:
            r = s.get(API + path, params=params or {}, timeout=30)
        try:
            d = r.json()
        except ValueError:
            raise DidadiError(f"{path} 返回非 JSON: {r.text[:120]}")
        if d.get("result_code") in (0, 200) or "body" in d:
            return d
        msg = str(d.get("message") or "")
        token_issue = d.get("result_code") == 10001 or "token" in msg.lower() \
            or "登录" in msg or "未授权" in msg
        if attempt == 0 and token_issue:      # token 过期 → 重登再试一次
            st = _login(username, password)
            s = _session(st)
            continue
        raise DidadiError(f"{path}: {msg or d}")
    return {}


def orders(username: str, password: str) -> list[dict]:
    """专线订单列表(近两年,1000 条);平台不支持按 FBA 过滤,本地筛。"""
    now = time.strftime("%Y-%m-%d")
    start = time.strftime("%Y-%m-%d", time.localtime(time.time() - 730 * 86400))
    d = _get(username, password, "/dedicateline/order/manage/list", method="POST",
             form={"startDate": f"{start} 00:00:00", "endDate": f"{now} 23:59:59",
                   "pageSize": "1000", "currentPage": "1", "nos": ""})
    return (d.get("body") or {}).get("list") or []


def find_by_fba(username: str, password: str, fba: str) -> list[dict]:
    return [r for r in orders(username, password) if fba in str(r.get("fbaNo") or "")]


def detail(username: str, password: str, order_id) -> dict:
    d = _get(username, password, "/dedicateline/order/manage/detail",
             params={"orderId": str(order_id)})
    return d.get("body") or {}


def _creds() -> tuple[str, str]:
    import os
    u, p = os.environ.get("DIDADI_USERNAME", ""), os.environ.get("DIDADI_PASSWORD", "")
    if not (u and p):
        raise DidadiError("缺 .env DIDADI_USERNAME / DIDADI_PASSWORD")
    return u, p


def relogin() -> None:
    u, p = _creds()
    _login(u, p)


def shipment_rows(fba: str) -> list[dict]:
    """转成 nextsls 查单用的行结构。"""
    u, p = _creds()
    out = []
    for r in find_by_fba(u, p, fba):
        fbas = [r.get("fbaNo")] if r.get("fbaNo") else []
        out.append({
            "运单号": r.get("refno") or "",
            "FBA货件号": r.get("fbaNo") or "",
            "FBA货件号列表": fbas,
            "服务": r.get("descrName") or "",
            "仓码": r.get("reWarehouseCode") or "",
            "收件人": r.get("reCompany") or "",
            "国家": r.get("destCode") or "",
            "邮编": r.get("reZip") or "",
            "箱数": r.get("pcs") or 0,
            "承运商": "",
            "追踪码": r.get("refno") or "",
            "最新轨迹": r.get("orderStateName") or "",
            "实重": r.get("actual"),
            "计费重": r.get("chargeableWeig"),
            "运费": r.get("orderCharge"),
            "_id": r.get("id"),
        })
    return out


def find_by_sn(sn: str) -> dict | None:
    u, p = _creds()
    for r in orders(u, p):
        if str(r.get("refno") or "") == sn:
            fba = r.get("fbaNo") or ""
            return {
                "运单号": sn, "FBA货件号": fba,
                "FBA货件号列表": [fba] if fba else [],
                "服务": r.get("descrName") or "",
                "仓码": r.get("reWarehouseCode") or "",
                "收件人": r.get("reCompany") or "",
                "国家": r.get("destCode") or "",
                "邮编": r.get("reZip") or "",
                "箱数": r.get("pcs") or 0, "承运商": "",
                "追踪码": sn, "最新轨迹": r.get("orderStateName") or "",
                "实重": r.get("actual"), "计费重": r.get("chargeableWeig"),
                "运费": r.get("orderCharge"), "_id": r.get("id"),
            }
    return None


def box_tracking(order_id) -> dict[str, str] | None:
    """订单详情 → {完整箱号(FBA…U000001): 逐箱追踪码}。"""
    u, p = _creds()
    det = detail(u, p, order_id)
    out = {}
    for pcs in det.get("manifestPcsList") or []:
        box = str(pcs.get("childJobno") or "").strip()
        code = str(pcs.get("refnoChild") or "").strip()
        if box:
            out[box] = code
    return out or None


def download_labels(ids: list, out_dir: Path, template: str = "",
                    label_type: str = "LABEL", page_size: int = 1000) -> Path:
    """下载货代系统标签 PDF(默认模板「专线面单-有fba」=304;可用 .env DIDADI_LABEL_TPL 改)。"""
    import os
    template = template or os.environ.get("DIDADI_LABEL_TPL", "304")
    u, p = _creds()
    st = _state() or _login(u, p)
    s = _session(st)
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / f"didadi_labels_{time.strftime('%Y%m%d_%H%M%S')}.pdf"
    r = s.post(API + "/dedicateline/order/manage/print", data={
        "currentPage": "0", "pageSize": str(page_size),
        "idLists": json.dumps([int(i) for i in ids]), "filename": dst.stem,
        "type": label_type, "id": template,
    }, timeout=60)
    ctype = r.headers.get("content-type") or ""
    if "pdf" not in ctype and not r.content[:5].startswith(b"%PDF"):
        raise DidadiError(f"标签下载失败: {r.text[:120]}")
    dst.write_bytes(r.content)
    return dst


def cancel(ids: list) -> tuple[bool, str]:
    """取消(彻底删除)订单;仅草稿/已预报状态通常允许。"""
    u, p = _creds()
    st = _state() or _login(u, p)
    s = _session(st)
    r = s.post(API + "/oms/ordermanage/delete", data={
        "ids": json.dumps([int(i) for i in ids]), "custIds": "[]"}, timeout=30)
    try:
        d = r.json()
    except ValueError:
        return False, f"返回非 JSON: {r.text[:120]}"
    ok = d.get("result_code") in (0, 200)
    return ok, str(d.get("message") or "")


def _api_get(path: str, params: dict):
    u, p = _creds()
    s = _session(_state() or _login(u, p))
    r = s.get(API + path, params=params, timeout=30)
    return (r.json().get("body") or [])


def fba_warehouses() -> list[dict]:
    """FBA 仓库表:code/收件人/地址/城市/邮编/国家/destId。"""
    return _api_get("/bas/fbaWarehouse/all", {"tableName": "bas_fba"})


def routes(dest_id) -> list[dict]:
    """目的国可走路线:code/name/nameCn。"""
    return _api_get("/bas/hubin/by/destid/list",
                    {"tableName": "bas_hub_in_dest", "str": f"{dest_id},"})


def upload_order_template(path: str, template_id: str = "") -> str:
    """上传导入模板;返回 batchNo。上传即触发导入,校验通过会直接建单。"""
    u, p = _creds()
    st = _state() or _login(u, p)
    s = _session(st)
    import os
    tid = template_id or os.environ.get("DIDADI_TEMPLATE_ID", "226")  # 不带会被判「未匹配到模板」
    with open(path, "rb") as fh:
        r = s.post(API + "/dedicateline/order/upload/dedicatedInvocie",
                   files={"file": (Path(path).name, fh,
                                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
                   data={"excelTemplateId": tid},
                   timeout=60)
    d = r.json()
    if d.get("result_code") not in (0, 200):
        raise DidadiError(f"上传失败: {d.get('message') or d}")
    batch = (d.get("body") or {}).get("batchNo")
    if not batch:
        raise DidadiError("上传成功但没返回批次号")
    return batch


def order_import_result(batch_no: str) -> dict:
    """轮询导入结果。status=12 导入成功;11=校验失败(逐行 errorMsg)。"""
    u, p = _creds()
    st = _state() or _login(u, p)
    s = _session(st)
    for _ in range(20):
        r = s.get(API + "/dedicateline/order/get/invoice",
                  params={"str": batch_no}, timeout=30)
        d = r.json()
        body = (d.get("body") or "")
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                body = {}
        status = str((body or {}).get("status") or "")
        if status in ("11", "12"):
            return body
        time.sleep(2)
    return {"status": "timeout", "value": []}


def invoice_rows(detail_body: dict) -> list[dict]:
    """订单详情 → 发票行(中文品名/HS/申报价/材质/用途/品牌/链接/FBA)。"""
    out = []
    for pack in detail_body.get("orderPacklists") or []:
        fba = pack.get("fbaNo") or ""
        for inv in pack.get("invoiceList") or []:
            name = (inv.get("descr_name") or inv.get("descrName") or "").strip()
            hs = str(inv.get("hs_code") or inv.get("hsCode") or "").strip()
            price = inv.get("price")
            if not (name and hs and price):
                continue
            out.append({
                "fba": fba,
                "name_zh": name,
                "name_en": (inv.get("e_descr_namee") or inv.get("nameEn") or "").strip(),
                "hs_code": hs,
                "price": price,
                "qty": inv.get("qty"),
                "material": (inv.get("material") or "").strip(),
                "usage": (inv.get("uses") or "").strip(),
                "brand": (inv.get("brand") or "").strip(),
                "model": (inv.get("specs") or "").strip(),
                "link": (inv.get("transactionUrl") or "").strip(),
            })
    return out
