"""领星网页:给待配货发货单点「关联辅料 → 自动填写辅料」并保存。

由 sp_aux_fill 命令调用(先把单释放回待配货,AI 侧用打开接口验辅料)。
输出最后一行 JSON: {"ok": true} / {"ok": false, "err": "..."}。
需要装了 playwright 的解释器 + 领星网页 cookie 文件。
"""
import json
import os
import sys

from playwright.sync_api import sync_playwright

COOKIE_FILE = os.environ.get(
    "LINGXING_WEB_COOKIES", r"D:\Claude\meayll-kol\.lx_cookies.json")
BASE = "https://erp.lingxing.com/erp/msupply/DeliveryOrderEdit"


def fill(page, sn: str, oid: str, dry: bool = False) -> dict:
    page.goto(f"{BASE}?order_sn={sn}&id={oid}&tag_name=deliveryOrderEdit",
              wait_until="domcontentloaded", timeout=60000)
    # 领星页面是异步渲染,轮询到 tab 出现为止(500ms 粒度,别干等)
    tab = page.get_by_text("关联辅料", exact=True)
    for _ in range(60):
        if tab.count():
            break
        page.wait_for_timeout(500)
    if not tab.count():
        return {"ok": False, "err": "页面没找到「关联辅料」标签(登录失效或页面超时)"}
    tab.first.click()
    auto = page.get_by_text("自动填写辅料", exact=True)
    for _ in range(24):
        if auto.count():
            break
        page.wait_for_timeout(500)
    if not auto.count():
        # 释放库存后页面可能还缓存着「待发货」,刷新一次再等
        page.reload(wait_until="domcontentloaded", timeout=60000)
        tab = page.get_by_text("关联辅料", exact=True)
        for _ in range(40):
            if tab.count():
                break
            page.wait_for_timeout(500)
        if tab.count():
            tab.first.click()
        auto = page.get_by_text("自动填写辅料", exact=True)
        for _ in range(24):
            if auto.count():
                break
            page.wait_for_timeout(500)
    if not auto.count():
        return {"ok": False, "err": "没有「自动填写辅料」按钮(单据不在待配货?)"}
    # 记下填写前行数,点完等数据回来
    before = page.evaluate("()=>document.body.innerText.split('关联商品').length-1")
    auto.first.click()
    # 先确认弹窗「自动填写发货单内所有商品的关联辅料」,否则不会真正写行
    clicked_dialog = False
    for _ in range(10):
        page.wait_for_timeout(300)
        clicked_dialog = page.evaluate("""()=>{
          const modals=[...document.querySelectorAll('.el-dialog,.vxe-modal--wrapper,[role=dialog]')];
          for(const m of modals){
            if(!m.innerText.includes('自动填写发货单内所有商品')) continue;
            const btns=[...m.querySelectorAll('button')]
              .filter(b=>b.innerText.replace(/\\s/g,'')==='确定');
            if(btns.length){btns[0].click();return true;}
          } return false;}""")
        if clicked_dialog:
            break
    if not clicked_dialog:
        return {"ok": False, "err": "自动填写确认弹窗没出来"}
    rows = before
    for _ in range(24):
        page.wait_for_timeout(400)
        rows = page.evaluate("()=>document.body.innerText.split('关联商品').length-1")
        if rows > before:
            break
    if rows <= before:
        return {"ok": False, "err": "点自动填写后没有辅料行(商品无辅料关联?)"}
    if dry:  # 验证选择器:点完不保存,直接取消
        for b in page.locator("button").all():
            try:
                if b.inner_text().strip() == "取消" and b.is_visible():
                    b.click()
                    break
            except Exception:
                continue
        return {"ok": True, "rows": rows, "dry": True}
    # 保存改动用底部「确定」,不要点「确定并分配库存」
    clicked = page.evaluate("""()=>{
      const h=window.innerHeight;
      for(const b of document.querySelectorAll('button')){
        if(b.innerText.trim()!=='确定') continue;
        const r=b.getBoundingClientRect();
        if(r.width>0&&r.height>0&&r.top>h*0.7){b.click();return 1;}
      } return 0;}""")
    if not clicked:
        return {"ok": False, "err": "没找到保存按钮"}
    page.wait_for_timeout(2000)
    # 可能有二次确认弹窗
    try:
        for _ in range(2):
            dlg_btn = page.get_by_text("确定", exact=True)
            if dlg_btn.count():
                for i in range(dlg_btn.count()):
                    btn = dlg_btn.nth(i)
                    box = btn.bounding_box()
                    if box and box["y"] < 500 and btn.is_visible():
                        btn.click()
                        page.wait_for_timeout(1000)
                        break
    except Exception:
        pass
    page.wait_for_timeout(1000)
    return {"ok": True, "rows": rows}


def main() -> int:
    sn, oid = sys.argv[1], sys.argv[2]
    dry = "--dry" in sys.argv[3:]
    try:
        cookies = json.load(open(COOKIE_FILE, encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(json.dumps({"ok": False, "err": f"cookie 读取失败: {e}"}))
        return 0
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(viewport={"width": 1700, "height": 1000})
        ctx.add_cookies([{"name": k, "value": v, "domain": ".lingxing.com",
                          "path": "/"} for k, v in cookies.items()])
        page = ctx.new_page()
        page.set_default_timeout(20000)

        def _route(route):
            rt = route.request.resource_type
            url = route.request.url.lower()
            if rt in ("image", "font", "media") or any(
                    x in url for x in ("google-analytics", "doubleclick", "hotjar",
                                       "clarity.ms", "sentry", "facebook.net",
                                       "googletagmanager")):
                route.abort()
            else:
                route.continue_()

        page.route("**/*", _route)
        try:
            out = fill(page, sn, oid, dry=dry)
        except Exception as e:  # noqa: BLE001 —— 页面异常要回报原因
            out = {"ok": False, "err": f"{e.__class__.__name__}: {e}"[:300]}
        finally:
            browser.close()
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
