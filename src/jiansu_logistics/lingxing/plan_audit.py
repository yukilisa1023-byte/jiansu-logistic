"""发货计划实时审计:领星计划状态 vs 本地缓存 vs STA/分仓 FBA 一致性。

体检页/弹窗用。领星查不到或隧道不通时只报「无法实时核对」,不阻塞页面。
"""
from . import client, packing_ops, placement_ops, sta_ops
from .util import is_accepted

PLAN_PATH = "/erp/sc/data/fba_report/shipmentPlanLists"


def _fbas(items) -> set[str]:
    out = set()
    for it in items or []:
        for rel in it.get("mws_relate") or []:
            code = rel.get("shipment_mws_sn") or rel.get("shipment_id") or ""
            if code:
                out.add(code)
    return out


def _sp_sns(items) -> list[str]:
    out = []
    for it in items or []:
        for rel in it.get("mws_relate") or []:
            sn = rel.get("shipment_list_sn")
            if sn and sn not in out:
                out.append(sn)
    return out


def audit_plan_online(plan_seq: str, forwarder: bool = True) -> list[dict]:
    """返回实时检查项 [{level,name,ok,note}]。"""
    checks = []

    def add(level, name, ok, note=""):
        checks.append({"level": level if not ok else "ok", "name": name,
                       "ok": ok, "note": note})

    rows, err = client.fetch_all(PLAN_PATH, {"search_field_time": "gmt_create"})
    if err:
        add("warn", "实时计划", False, f"领星查询失败: {err}")
        return checks
    live = [r for r in rows if r.get("seq") == plan_seq]
    if not live:
        add("warn", "实时计划", False, "领星计划列表查不到该批次(可能已作废/拆分)")
        return checks
    live_items = [it for r in live for it in (r.get("list") or [])]
    if not live_items:
        add("warn", "实时计划", False, "领星返回的计划没有明细行")
        return checks
    add("ok", "实时计划", True, f"{len(live_items)} 行")

    # 建单超时/进程中断留下的复查标记:结果未知,必须先核实,别直接重跑
    from pathlib import Path
    from django.conf import settings
    pending = Path(settings.BASE_DIR) / "data" / "sp_pending" / f"{plan_seq}.json"
    if pending.exists():
        try:
            import json as _json
            flag = (_json.loads(pending.read_text(encoding="utf-8")) or {}).get("flag") or "?"
        except (OSError, ValueError):
            flag = "?"
        add("err", "建单待复查", False,
            f"上次建单结果未知(request_flag={flag}),先核实领星计划是否已关联发货单")

    statuses = {it.get("status_name") or it.get("status") for it in live_items}
    add("warn", "计划状态", len(statuses) == 1, "/".join(str(x) for x in statuses))
    rel_list = any(bool(it.get("is_relate_list")) for it in live_items)
    add("err" if rel_list else "ok", "发货单关联", not rel_list,
        "已生成过发货单,别重复建" if rel_list else "未建")

    live_fbas = _fbas(live_items)
    from .models import PlanItem
    local = list(PlanItem.objects.filter(plan__seq=plan_seq))
    local_fbas = _fbas([it.raw_json or {} for it in local])
    add("warn" if live_fbas != local_fbas else "ok", "FBA同步",
        live_fbas == local_fbas,
        f"实时={sorted(live_fbas) or '-'} 本地={sorted(local_fbas) or '-'}")

    live_qty = {it.get("msku"): int(it.get("shipment_plan_quantity") or 0)
                for it in live_items}
    local_qty = {it.msku: int(it.quantity or 0) for it in local}
    diff = {k: (live_qty.get(k), local_qty.get(k))
            for k in set(live_qty) | set(local_qty)
            if live_qty.get(k) != local_qty.get(k)}
    add("warn", "数量同步", not diff,
        "一致" if not diff else "; ".join(f"{k} 实时{v[0]}/本地{v[1]}"
                                          for k, v in list(diff.items())[:4]))

    # 库存:商品缺货会卡建单/配货;辅料填进去后同样可能缺料
    from . import sp_ops
    need_items = [{"sku": it.get("sku") or "",
                   "num": int(it.get("shipment_plan_quantity") or 0)}
                  for it in live_items if it.get("sku")]
    wid = live_items[0].get("wid")
    all_gaps, _notes = sp_ops.stock_audit(need_items, wid=wid)
    goods_gaps = [g for g in all_gaps if g.get("kind") != "aux"]
    aux_gaps = [g for g in all_gaps if g.get("kind") == "aux"]
    # 库存缺货只影响「发货单/发货」阶段;货代下单之前不报红
    from .status import plan_stages as _ps
    _stage = next((r.get("stage") for r in _ps(300, days=None)
                   if r.get("plan") == plan_seq), "")
    _early = _stage in ("待建STA", "待装箱", "待分仓", "待分仓确认",
                        "待货代下单", "待同步", "待下单/待同步")
    add("ok" if (not goods_gaps or _early) else "err", "商品库存",
        (not goods_gaps) or _early,
        ("; ".join(f"{g['sku']} 需{g['need']} 可用{g['available']}"
                   f" 锁定{g['locked']} 缺{g['gap']}" for g in goods_gaps[:4])
         + ("(到发货单阶段再补货)" if _early else "; 补货/调拨到发货仓后重试(领星 库存管理)"))
        if goods_gaps else "够用")
    aux_notes = []
    if need_items and not aux_gaps:
        _, aux_notes = sp_ops.aux_stock_audit(need_items, wid=wid)
    add("err" if aux_gaps else "ok", "辅料库存", not aux_gaps,
        ("; ".join(f"辅料 {g['sku']} 需{g['need']} 可用{g['available']}"
                   f" 锁定{g['locked']} 缺{g['gap']}" for g in aux_gaps[:4])
         + "; 补辅料后重试(领星 商品管理→辅料/库存)")
        if aux_gaps else (aux_notes[0] if aux_notes else "够用"))

    link, lerr = packing_ops.sta_link(plan_seq)
    detail = None
    if not lerr:
        detail, derr = sta_ops.fetch_detail(link["sid"], link["inbound_plan_id"])
        if derr:
            add("warn", "STA实时", False, f"读 STA 详情失败: {derr}")
            detail = None
    if detail is None and not live_fbas:
        add("warn", "STA实时", False, lerr or "没有有效 STA,计划也没有关联 FBA")
        return checks
    sta_status = str((detail or {}).get("status") or "").upper()
    # 亚马逊后台自建货件:没有有效 STA,按计划关联 FBA 走,不算异常
    external = bool(live_fbas) and (detail is None or sta_status == "VOIDED")
    from .sp_ops import had_rebuild
    rebuilt = had_rebuild(plan_seq)
    fba_by_shid = {s.get("shipmentId"): s.get("shipmentConfirmationId")
                   for s in (detail or {}).get("shipmentList") or []}
    sta_fbas = {v for v in fba_by_shid.values() if v}
    if external:
        add("ok", "STA任务状态", True, "外部货件(亚马逊后台建),无有效 STA,正常")
        add("ok", "货件状态", True, f"计划关联 {len(live_fbas)} 个货件")
        add("ok", "分仓实时", True, "外部货件无分仓流程")
        fba_list = sorted(live_fbas)
    else:
        add("err" if sta_status == "VOIDED" else "ok", "STA任务状态",
            sta_status != "VOIDED",
            "已作废,必须重新建 STA(刷仓库)" if sta_status == "VOIDED"
            else (sta_status or "未知"))
        ship_states = [str(s.get("status") or "").upper()
                       for s in (detail or {}).get("shipmentList") or []]
        cancelled = [s for s in ship_states if "CANCEL" in s]
        add("err" if cancelled else "ok", "货件状态", not cancelled,
            f"货件已取消 {len(cancelled)} 个" if cancelled
            else "/".join(sorted(set(ship_states))) or "无货件")
        sta_ok = not sta_fbas or live_fbas == sta_fbas
        add("ok" if sta_ok else ("warn" if rebuilt else "err"),
            "FBA一致(计划/STA)", sta_ok,
            f"计划={sorted(live_fbas) or '-'} STA={sorted(sta_fbas) or '-'}"
            + ("(刷过仓库,计划关联可能过期,以 STA 为准)" if not sta_ok and rebuilt else ""))

        view, verr = placement_ops.placement_options(plan_seq)
        accepted = [o for o in (view or {}).get("options") or []
                    if is_accepted(o.get("status"))] if not verr else []
        if verr:
            if any(k in str(verr) for k in ("3001008", "too frequently", "too frequent")):
                add("ok", "分仓实时", True, "接口限流,稍后刷新再查")
            else:
                add("warn", "分仓实时", False, f"读分仓方案失败: {verr}")
        elif not accepted:
            add("err", "分仓实时", False, "实时没有已确认分仓方案")
        else:
            placed = {fba_by_shid.get(s.get("shipment_id"))
                      for s in accepted[0].get("shipments") or []}
            placed.discard(None)
            placed_ok = not placed or live_fbas == placed
            add("ok" if placed_ok else ("warn" if rebuilt else "err"),
                "FBA一致(计划/分仓)", placed_ok,
                f"计划={sorted(live_fbas) or '-'} 分仓={sorted(placed) or '-'}"
                + ("(刷过仓库,以分仓为准)" if not placed_ok and rebuilt else ""))
        fba_list = sorted(sta_fbas or live_fbas)

    # —— 后续阶段实时审计:装箱 → 货代下单 → 追踪码 → 发货单状态 ——
    from . import track_ops
    audit_sid = link["sid"] if link else next(
        (it.get("sid") for it in live_items if it.get("sid")), 0)
    live_boxes = {}
    for fba in fba_list:
        boxes, berr = track_ops.fetch_boxes(audit_sid, fba)
        if berr:
            add("warn", f"装箱(实时) {fba[-6:]}", False, berr)
        else:
            live_boxes[fba] = boxes or []
            add("ok", f"装箱(实时) {fba[-6:]}", True, f"{len(boxes or [])} 箱")

    if forwarder:
        from .tracking_pull import pull_plan
        pulled = pull_plan(plan_seq, fba_list)
        for fba in fba_list:
            info = pulled.get(fba) or {}
            if info.get("error"):
                if _early and "查不到" in str(info["error"]):
                    continue      # 还没下单,不是问题
                add("warn", f"货代下单 {fba[-6:]}", False, info["error"])
                continue
            sn = info.get("sn") or ""
            add("ok" if sn else "warn", f"货代下单 {fba[-6:]}", bool(sn),
                f"运单 {sn}" if sn else "货代平台查不到运单,可能还没下单")
            pairs = info.get("pairs") or {}
            total = info.get("n_boxes") or 0
            add("ok" if pairs else "warn", f"追踪码 {fba[-6:]}", bool(pairs),
                f"{len(pairs)}/{total} 箱有码" if total else "还没出逐箱码")

    # 发货单:以计划实时关联的 shipment_list_sn 为准(发货单 raw 里没有 FBA,
    # 按 FBA 字符串匹配会误报「没有发货单」),再对一次本地缓存是否同步。
    from . import sp_ops
    from .models import Shipment
    sp_sns = _sp_sns(live_items)
    # 发货单在追踪码回填后才该生成;还没追踪码时不提前报「未关联发货单」
    has_tracking = bool(forwarder) and any(
        (pulled.get(f) or {}).get("pairs") for f in fba_list)
    if not sp_sns and has_tracking:
        add("warn", "发货单", False, "计划未关联发货单(未建/已删除)")
    for sn in sp_sns:
        detail, derr = client.call(sp_ops.DETAIL, {"shipment_sn": sn})
        if derr:
            add("err", f"发货单(实时) {sn}", False,
                f"计划关联了 {sn} 但实时查不到(可能已删除/接口异常): {derr}")
            continue
        state = (detail or {}).get("status_name") or (detail or {}).get("status")
        add("ok", f"发货单(实时) {sn}", True, str(state))
        local = Shipment.objects.filter(shipment_sn=sn).first()
        if not local:
            add("warn", f"发货单本地缓存 {sn}", False, "本地缓存还没同步到该单")
        elif local.status != (detail or {}).get("status"):
            add("warn", f"发货单本地缓存 {sn}", False,
                f"本地={local.status_name or local.status} 实时={state}")
        # 单据明细三项:箱数对物理箱、物流费用已填、辅料已关联
        sn_fbas = {x.get("shipment_id") for b in (detail or {}).get("box_list") or []
                   for x in b.get("box_skus") or []}
        sn_fbas.discard(None)
        expected = sum(len(live_boxes.get(f) or []) for f in sn_fbas
                       if f in live_boxes)
        total = ((detail or {}).get("box_total") or {}).get("total_box_num")
        if sn_fbas and sn_fbas <= set(live_boxes):
            ok = int(total or 0) == expected
            add("ok" if ok else "err", f"装箱对齐 {sn}", ok,
                f"发货单 {total} 箱 / 实际装箱 {expected} 箱"
                + ("" if ok else "(box_num 口径错或装箱未同步)"))
        estimate = (((detail or {}).get("head_logistics_list") or {})
                    .get("estimate_expenses_list") or {})
        fee = estimate.get("logistics_fee")
        add("ok" if fee not in (None, "", "0.00", 0) else "warn",
            f"物流费用 {sn}", fee not in (None, "", "0.00", 0),
            f"预估 {fee or '未填'} {estimate.get('logistics_fee_currency') or ''}"
            f" 计费重 {estimate.get('chargeable_weight') or '-'}")
        actual_list = ((detail or {}).get("head_logistics_list") or {}) \
            .get("actual_expenses_list") or {}
        actual = actual_list.get("logistics_fee")
        add("ok" if actual not in (None, "", "0.00", 0) else "warn",
            f"实际费用 {sn}", actual not in (None, "", "0.00", 0),
            f"实际 {actual or '未回填'} {actual_list.get('logistics_fee_currency') or ''}"
            + ("" if actual else "(货代出账后跑 sp_actual_fee)"))
        auxs = (detail or {}).get("auxs") or []
        add("ok" if auxs else "warn", f"辅料 {sn}", bool(auxs),
            f"{len(auxs)} 项" if auxs else
            "未关联辅料(领星「关联辅料→自动填写」或开启业务配置)")
    return checks
