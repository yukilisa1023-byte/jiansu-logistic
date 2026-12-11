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
        if attempt == 0:      # token 过期 → 重登再试一次
            st = _login(username, password)
            s = _session(st)
            continue
        raise DidadiError(f"{path}: {d.get('message') or d}")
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
