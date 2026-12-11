"""从货代平台查逐箱追踪码(只读),供追踪页带出预览。

与 pipeline_track 同口径:按计划的货代 → FBA 查运单 → 逐箱码;
会话失效由 forwarders.session.call 自动重登一次。
"""
from concurrent.futures import ThreadPoolExecutor

from jiansu_logistics.forwarders import gateway, portal, session
from jiansu_logistics.forwarders.sites import (DIDADI_SITE, site_for_provider,
                                               unknown_site_hint)
from jiansu_logistics.products.invoice_ops import plan_context, plan_provider


def pull_one(plan: str, fba: str) -> dict:
    ctx, _ = plan_context(plan, fba)
    provider = (ctx or {}).get("provider") or plan_provider(plan)
    site = site_for_provider(provider)
    if not site:
        return {"fba": fba, "error": unknown_site_hint(provider)}
    try:
        if site == DIDADI_SITE:
            rows = gateway.find_by_fba(site, fba)
        else:
            rows = session.call(site, lambda: portal.find_by_fba(site, fba))
        if not rows:
            return {"fba": fba, "site": site,
                    "error": "货代平台查不到,可能还没下单"}
        sn = (rows[0].get("运单号") or "").strip()
        if not sn:
            return {"fba": fba, "site": site, "error": "货代返回的运单号为空"}
        if site == DIDADI_SITE:
            boxes = gateway.box_tracking_map(site, sn, row_id=rows[0].get("_id"))
        else:
            boxes = session.call(
                site, lambda: portal.box_tracking_map(site, sn,
                                                      row_id=rows[0].get("_id")))
    except portal.SessionExpired as e:
        return {"fba": fba, "site": site,
                "error": f"{e};自动重登失败,先到「货代」页登录 {site}"}
    except Exception as e:  # noqa: BLE001 —— 页面降级显示,不要 500
        return {"fba": fba, "site": site,
                "error": f"{e.__class__.__name__}: {e}"}
    # 同一货代运单可能混多个 FBA:只算本票 FBA 的箱
    boxes = {b: c for b, c in (boxes or {}).items() if b.startswith(fba)}
    pairs = {box: code for box, code in boxes.items() if code}
    return {"fba": fba, "site": site, "sn": sn, "pairs": pairs,
            "n_boxes": len(boxes)}


def pull_plan(plan: str, fbas: list[str]) -> dict[str, dict]:
    """并发查多票;返回 {fba: pull_one 结果}。"""
    fbas = [f for f in fbas if f]
    if not fbas:
        return {}
    with ThreadPoolExecutor(max_workers=min(4, len(fbas))) as pool:
        out = list(pool.map(lambda f: pull_one(plan, f), fbas))
    return {r["fba"]: r for r in out}
