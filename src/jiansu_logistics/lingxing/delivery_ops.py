"""第③步后半 配送预约:承运选项(其他承运人+SPD) → 送达时段 → 提交。

移植自 meayll-kol console.delivery_view/delivery_commit(2026-09-17 官方文档核实)。
规则(用户定):
- 承运固定「其他承运人 + SPD」;运输方式(陆运/海运/空运)按渠道名推断,人工可改
- 送达时段 = 发货日(明天) + 渠道时效 + 缓冲 3 天 → 取覆盖预估送达日的那一档,
  选的档必须把原因写出来
- 提交两步:commitStaDeliverTime 锁时段 → setDeliveryService 定服务,逐货件报成败
- 时段读取:领星对「档位没生成」回 -1 而不是空表 —— 当没档位处理,先触发生成
"""
import datetime
from concurrent.futures import ThreadPoolExecutor

from . import client, placement_ops, sta_ops
from .util import is_accepted

TRANSPORT_MODES = ("陆运", "海运", "空运")
MODE_CODE = {"陆运": "陆运", "海运": "海运", "空运": "空运"}
MODE_TOKENS = (("空派", "空运"), ("空运", "空运"), ("空卡", "空运"),
               ("海派", "海运"), ("海运", "海运"), ("海卡", "海运"),
               ("卡航", "陆运"), ("铁运", "陆运"), ("陆运", "陆运"))

TRANSPORT_LIST = "/amzStaServer/openapi/inbound-shipment/getTransportList"
GENERATE_TRANSPORT = "/amzStaServer/openapi/inbound-shipment/generateTransportList"
DELIVERY_GENERATE = "/amzStaServer/openapi/inbound-shipment/generateDeliveryDateList"
DELIVERY_LIST = "/amzStaServer/openapi/inbound-shipment/getDeliveryDateList"
DELIVERY_COMMIT = "/amzStaServer/openapi/inbound-shipment/commitStaDeliverTime"
DELIVERY_SERVICE = "/amzStaServer/openapi/inbound-shipment/setDeliveryService"

BUFFER_DAYS = 3


def mode_from_channel(channel_name: str) -> tuple[str, str]:
    """渠道名 → (运输方式, 来源说明)。匹配不到返回空,必须人工选,不默认陆运。"""
    n = channel_name or ""
    for tok, mode in MODE_TOKENS:
        if tok in n:
            return mode, f"按渠道「{n}」推断"
    return "", f"渠道「{n or '空'}」匹配不到运输方式 —— 必须人工选择"


def channel_aging(plan_seq: str) -> tuple[int, str, str]:
    """(时效天数, 来源说明, 渠道名)。只认渠道 ID 的 valid_period;
    查不到返回 0,人工选送达档位,不按名称众数/默认 30 天猜。"""
    from .models import Channel, PlanItem

    items = list(PlanItem.objects.filter(plan__seq=plan_seq))
    if not items:
        return 0, "本地没有计划行,时效未知", ""
    ch_id = items[0].logistics_channel_id
    ch_name = items[0].logistics_name or ""
    ch = Channel.objects.filter(lingxing_id=str(ch_id)).first() if ch_id else None
    if ch and ch.valid_period:
        return int(ch.valid_period), "按渠道ID精确匹配", ch_name
    return 0, f"渠道「{ch_name or '空'}」没有时效档案,人工选档", ch_name


def pick_window(windows: list[dict], est: str):
    """按预估送达日选时段:覆盖 est 的档优先;否则取 est 之后最近一档。纯函数。"""
    wins = sorted(windows, key=lambda w: str(w.get("startDate")))
    for w in wins:
        if str(w.get("startDate")) <= est <= str(w.get("endDate")):
            return w, "该档覆盖预估送达日"
    for w in wins:
        if str(w.get("endDate")) >= est:
            return w, "预估送达日之前没有档位,取其后最近一档"
    return None, None


def ensure_transport(sid: int, pid: str, shipment_ids: list[str], ship_date: str):
    """承运选项必须先「生成」(generateTransportList,带每个货件的发货日期),
    查询接口才会返回;从未生成时 getTransportList 恒为空。"""
    if not shipment_ids or not ship_date:
        return "缺货件或发货日期,无法生成承运方式"
    data, err = client.call(GENERATE_TRANSPORT, {
        "sid": sid, "inboundPlanId": pid,
        "shipmentIdList": [{"shipmentId": x, "shipingTime": ship_date}
                           for x in shipment_ids]})
    if err:
        return err
    task_id = (data or {}).get("operationId") or (data or {}).get("taskId") or ""
    if task_id:
        _, err = sta_ops.wait_sta_task(task_id, interval=2, timeout=90)
        if err:
            return err
    return None


def transport_spd(sid: int, pid: str, shid: str):
    """该货件「其他承运人 + SPD 小包」承运选项。

    业务只走 SPD,FREIGHT_LTL(零担)一律剔除;只剩 LTL 时明确报错,不静默。
    openapi 实测 14 秒,别高频调。"""
    data, err = client.call(TRANSPORT_LIST, {"sid": sid, "inboundPlanId": pid,
                                             "shipmentId": shid})
    if err:
        return [], err
    items = (data or {}).get("transportVOList") or []
    out = [t for t in items
           if t.get("shippingMode") == "GROUND_SMALL_PARCEL"
           and t.get("shippingSolution") == placement_ops.OWN_CARRIER]
    other = [t for t in out if t.get("alphaCode") == "Other"]
    out = other or out
    if not out and any(t.get("shippingMode") == "FREIGHT_LTL" for t in items):
        return [], ("领星只返回零担(FREIGHT_LTL),业务只走 SPD;"
                    "可改制装箱/发货日期让亚马逊重新给 SPD 选项")
    return out, None


def read_windows(sid: int, pid: str, shid: str):
    data, err = client.call(DELIVERY_LIST, {"sid": sid, "inboundPlanId": pid,
                                            "shipmentId": shid})
    if err:
        if "convertDeliveryDateVOList" in err:   # 档位没生成时领星回 -1
            return [], None
        return [], err
    return (data or {}).get("shipmentList") or [], None


def spd_check(sid: int, pid: str, shipment_ids: list[str]):
    """刷仓验收用:生成承运方式后逐票确认有 SPD。

    返回 (missing_shipment_ids, error)。error 表示无法确认,按不满足处理。
    """
    tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    err = ensure_transport(sid, pid, shipment_ids, tomorrow)
    if err:
        return [], f"生成承运方式失败: {err}"
    missing = []
    for shid in shipment_ids:
        spd, serr = transport_spd(sid, pid, shid)
        if serr:
            return [], serr
        if not spd:
            missing.append(shid)
    return missing, None


def ensure_windows(sid: int, pid: str, shid: str):
    """读时段;没有就触发生成(异步,30-60s)再读。"""
    wins, err = read_windows(sid, pid, shid)
    if wins or err:
        return wins, err
    data, err = client.call(DELIVERY_GENERATE, {"sid": sid, "inboundPlanId": pid,
                                                "shipmentId": shid})
    if err:
        return [], err
    task_id = (data or {}).get("operationId") or (data or {}).get("taskId") or ""
    if task_id:
        _, err = sta_ops.wait_sta_task(task_id, interval=2, timeout=60)
        if err:
            return [], err
    return read_windows(sid, pid, shid)


def delivery_view(plan_seq: str):
    """已确认分仓的每个货件:SPD 选项 + 送达档位 + 自动选中及原因 + 运输方式。只读。
    货件并发查:transport_list 每货件 ~14s,并发后约 1 个货件的耗时。
    ponytail: client 的限流计数不是线程安全的,并发打满可能触发 3001008 退避,可接受。"""
    _, sta_err = sta_ops.ensure_active_sta(plan_seq)
    if sta_err:
        return {"ready": False, "reason": sta_err}, None
    view, err = placement_ops.placement_options(plan_seq)
    if err:
        return None, err
    accepted = [o for o in view["options"] if is_accepted(o["status"])]
    if not accepted:
        return {"ready": False, "reason": "分仓还没确认 —— 先在分仓页确认一个方案"}, None

    aging, aging_how, ch_name = channel_aging(plan_seq)
    mode, mode_how = mode_from_channel(ch_name)
    if not mode:
        # 渠道名常只有「限时达/快递派」;退回计划行的运输方式(method_name)
        from .models import PlanItem
        method = (PlanItem.objects.filter(plan__seq=plan_seq)
                  .exclude(method_name="")
                  .values_list("method_name", flat=True).first())
        if method:
            fallback, _ = mode_from_channel(method)
            if fallback:
                mode = fallback
                mode_how = f"渠道名未带方式,按计划运输方式「{method}」"
    tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    est = ((datetime.date.today()
            + datetime.timedelta(days=1 + aging + BUFFER_DAYS)).isoformat()
           if aging > 0 else "")

    def fetch(s: dict):
        shid = s["shipment_id"]
        try:
            wins, werr = ensure_windows(view["sid"], view["inbound_plan_id"], shid)
            spd, terr = transport_spd(view["sid"], view["inbound_plan_id"], shid)
        except Exception as e:  # 单货件异常不拖垮整个预览
            return s, [], f"{e.__class__.__name__}: {e}", [], ""
        return s, wins, werr, spd, terr

    shipments = accepted[0]["shipments"]
    with ThreadPoolExecutor(max_workers=min(6, len(shipments) or 1)) as pool:
        results = list(pool.map(fetch, shipments))

    # 承运选项只有「生成」后才有;生成是写型操作,别每次打开页面都做。
    # 只有确实有货件查不到选项时,才生成一轮并只重查这些货件。
    missing = [r for r in results if not r[3]]
    gen_err = None
    if missing:
        gen_err = ensure_transport(view["sid"], view["inbound_plan_id"],
                                   [r[0]["shipment_id"] for r in missing], tomorrow)
        by_id = {r[0]["shipment_id"]: idx for idx, r in enumerate(results)}
        with ThreadPoolExecutor(max_workers=min(6, len(missing) or 1)) as pool:
            refetched = list(pool.map(lambda r: fetch(r[0]), missing))
        for r in refetched:
            results[by_id[r[0]["shipment_id"]]] = r

    ships = []
    for s, wins, werr, spd, terr in results:
        hit, why = pick_window(wins, est) if est else (None, "渠道时效未知,人工选送达档位")
        ships.append({
            "shipment_id": s["shipment_id"], "wh": s["wh"],
            "spd": [{"option_id": x.get("transportationOptionId"),
                     "code": x.get("alphaCode"), "alias": x.get("alphaAliasName"),
                     "shipping_mode": x.get("shippingMode") or placement_ops.SPD_MODE,
                     "name": f"{x.get('alphaName') or x.get('alphaCode')}({x.get('shippingMode')})"}
                    for x in spd],
            "windows": [{"window_id": w.get("deliveryWindowOptionId"),
                         "start": w.get("startDate"), "end": w.get("endDate")}
                        for w in wins],
            "auto_window": hit.get("deliveryWindowOptionId") if hit else None,
            "auto_reason": (f"发货日 {tomorrow} + 渠道「{ch_name or '-'}」时效 {aging} 天"
                            f"({aging_how}) + 缓冲 {BUFFER_DAYS} 天 ≈ 预估送达 {est},{why}"
                            if hit else why),
            "transport_mode": mode, "transport_mode_how": mode_how,
            "spd_empty": not spd,
            "error": werr or terr or None,
        })
    spd_empty = sum(1 for s in ships if s["spd_empty"])
    return {"ready": True, "seq": plan_seq, "ship_date": tomorrow,
            "aging_days": aging, "est_arrival": est, "channel": ch_name,
            "transport_gen_error": gen_err, "spd_empty": spd_empty,
            "shipments": ships}, None


def delivery_commit(plan_seq: str, selections: list[dict]) -> list[dict]:
    """提交配送预约(写操作,调用方带人工闸)。selections:
    [{shipment_id, window_id, start, end, option_id, transport_mode, ship_date}]
    两步逐货件:锁时段 → 定服务;逐货件报成败。"""
    _, sta_err = sta_ops.ensure_active_sta(plan_seq)
    if sta_err:
        return [{"error": sta_err}]
    view, err = placement_ops.placement_options(plan_seq)
    if err:
        return [{"error": err}]
    accepted = [o for o in view["options"] if is_accepted(o["status"])]
    if not accepted:
        return [{"error": "分仓还没确认"}]
    pid = view["inbound_plan_id"]
    results = []
    for s in selections:
        shid, wid = s.get("shipment_id"), s.get("window_id")
        mode = s.get("transport_mode") or ""
        if mode not in TRANSPORT_MODES:
            results.append({"shipment_id": shid, "step": "运输方式",
                            "error": "运输方式必须是 陆运/海运/空运,先人工选择"})
            continue
        if not wid:
            results.append({"shipment_id": shid, "step": "送达档位",
                            "error": "必须选择送达档位"})
            continue
        start, end = s.get("start") or "", s.get("end") or ""
        data, err = client.call(DELIVERY_COMMIT, {
            "sid": view["sid"], "inboundPlanId": pid, "shipmentId": shid,
            "deliveryWindowOptionId": wid, "startDate": start, "endDate": end})
        if err:
            results.append({"shipment_id": shid, "step": "锁送达时段", "error": err})
            continue
        task_id = (data or {}).get("operationId") or (data or {}).get("taskId") or ""
        if task_id:
            _, err = sta_ops.wait_sta_task(task_id, interval=2, timeout=60)
            if err:
                results.append({"shipment_id": shid, "step": "锁送达时段(异步)", "error": err})
                continue
        _, err = client.call(DELIVERY_SERVICE, {
            "sid": view["sid"], "inboundPlanId": pid,
            "shipmentDistributionInfo": [{
                "shipmentId": shid,
                "alphaCode": MODE_CODE.get(mode, mode),
                "alphaName": mode,
                "transportationOptionId": s.get("option_id"),
                "deliveryWindowOptionId": wid,
                "startDate": start, "endDate": end,
                "shipingTime": s.get("ship_date") or "",
                "shippingMode": s.get("shipping_mode") or placement_ops.SPD_MODE,
                "shippingSolution": placement_ops.OWN_CARRIER}]})
        if err:
            results.append({"shipment_id": shid, "step": "定配送服务(时段已锁)",
                            "error": err})
            continue
        results.append({"shipment_id": shid, "ok": True, "window_id": wid})
    return results
