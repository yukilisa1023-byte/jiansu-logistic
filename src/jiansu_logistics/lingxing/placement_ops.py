"""第③步 分仓:生成方案 → 人工核对目标仓 → 确认。

移植自 meayll-kol(console.placement_view/confirm + sta_flow.placement*,已验证)。
规则:
- 确认前必须人工核对目标亚马逊仓库 —— 此步就是本工具的两个人工点之一
- 确认报错 ≠ 没确认:报错多半在等异步结果那段,必须回查真实状态,ACCEPTED 就照常走
- 承运固定「其他承运人 + SPD」:GROUND_SMALL_PARCEL + USE_YOUR_OWN_CARRIER(预约配送时用)
"""
import time
import threading

from . import client, packing_ops, sta_ops
from .util import is_accepted

PREVIEW = "/amzStaServer/openapi/inbound-shipment/shipmentPreView"
GENERATE = "/amzStaServer/openapi/inbound-shipment/generatePlacementOptions"
CONFIRM = "/amzStaServer/openapi/inbound-shipment/confirmPlacementOption"
CANCEL = "/amzStaServer/openapi/inbound-plan/cancelInboundPlan"

SPD_MODE = "GROUND_SMALL_PARCEL"
OWN_CARRIER = "USE_YOUR_OWN_CARRIER"


def map_options(data: dict) -> list[dict]:
    """shipmentPreView 返回 → 页面用方案列表。纯函数。"""
    out = []
    for o in (data or {}).get("placementOptionList") or []:
        exp = o.get("expiration") or {}
        fee = (o.get("fees") or [{}])[0]
        shipments = o.get("shipmentInformationList") or []
        out.append({
            "id": o.get("placementOptionId"),
            "status": o.get("placementStatus") or "",
            "fee": f"{fee.get('amount', 0)} {fee.get('code', '')}".strip(),
            "expire": "%s-%02d-%02d %02d:%02d UTC" % (
                exp.get("year") or 0, exp.get("monthValue") or 0, exp.get("dayOfMonth") or 0,
                exp.get("hour") or 0, exp.get("minute") or 0),
            "shipment_ids": [s.get("shipmentId") for s in shipments if s.get("shipmentId")],
            "shipments": [{
                "shipment_id": s.get("shipmentId"),
                "wh": s.get("wareHouseId") or "",
                "city": (s.get("address") or {}).get("city") or "",
                "postal": (s.get("address") or {}).get("postalCode") or "",
                "name": s.get("shipmentName") or "",
                "address": s.get("address") or {},
                "items": [f"{i.get('msku')}×{i.get('quantity')}"
                          for i in s.get("itemList") or []],
                "items_raw": [{"msku": i.get("msku"), "quantity": i.get("quantity")}
                              for i in s.get("itemList") or []],
            } for s in shipments],
        })
    return out


def placement_options(plan_seq: str, fba: str = ""):
    """查分仓方案(只读)。返回 {"sid","inbound_plan_id","options"}, err。
    给 fba 时只查该 FBA 所属 STA(批次可含多国/多 STA)。"""
    if fba:
        link, err = packing_ops.sta_link_for_fba(plan_seq, fba)
    else:
        link, err = packing_ops.sta_link(plan_seq)
    if err:
        return None, err
    data, err = client.call(PREVIEW, {"sid": link["sid"], "inboundPlanId": link["inbound_plan_id"]})
    if err:
        if "货件预览异常" in err:
            return {"seq": plan_seq, "sid": link["sid"],
                    "inbound_plan_id": link["inbound_plan_id"], "options": []}, None
        return None, err
    return {"seq": plan_seq, "sid": link["sid"],
            "inbound_plan_id": link["inbound_plan_id"], "options": map_options(data)}, None


def generate_placement(plan_seq: str):
    """生成/重生成分仓方案(异步)。已确认的方案不受影响,未确认的旧方案废弃。"""
    link, err = packing_ops.sta_link(plan_seq)
    if err:
        return None, err
    data, err = client.call(GENERATE, {"sid": link["sid"],
                                       "inboundPlanId": link["inbound_plan_id"]})
    if err:
        return None, err
    task_id = (data or {}).get("taskId") or (data or {}).get("operationId") or ""
    if not task_id:
        return None, "生成方案未返回 taskId,去页面看是否已出方案"
    _, err = sta_ops.wait_sta_task(task_id, interval=3, timeout=300)
    return link["inbound_plan_id"], err


def _mark_accepted(plan_seq: str, option_id: str) -> None:
    """确认生效后写本地标记,status/pipeline 判定用(领星 web 端确认的不会标记)。
    同时快照货代:重分仓后领星发货单可能还没跟上新 FBA,靠这份快照出表单。"""
    from django.utils import timezone

    from jiansu_logistics.products.invoice_ops import plan_provider

    from .models import ShipmentPlan
    plan = ShipmentPlan.objects.filter(seq=plan_seq).first()
    fields = {"placement_accepted_at": timezone.now(),
              "placement_option_id": str(option_id or "")[:64]}
    provider = plan_provider(plan_seq)
    if provider and (not plan or not plan.provider_name):
        fields["provider_name"] = provider
    ShipmentPlan.objects.filter(seq=plan_seq).update(**fields)


def _early_labels(plan_seq: str, shipment_ids: list[str]) -> str:
    """分仓确认成功后立刻拉FBA标签缓存(SHIPPED 后接口就锁了)。失败只提示,不回滚确认。"""
    if not shipment_ids:
        return ""
    try:
        from . import labels_ops
        path, err = labels_ops.save_labels(plan_seq, shipment_ids)
    except Exception as e:  # FBA标签失败不影响分仓结果
        return f"FBA标签没拉到: {e.__class__.__name__}: {e}"
    return f"FBA标签已缓存 {path}" if path else f"FBA标签没拉到(下单前重试): {err}"


def confirm_placement(plan_seq: str, option_id: str, shipment_ids: list[str]):
    """确认分仓方案(写操作,调用方带人工闸)。
    报错后回查:已有 ACCEPTED 方案 = 其实确认成功,只捎带原因。"""
    view, err = placement_options(plan_seq)
    if err:
        return None, err
    option = next((o for o in view["options"] if o["id"] == option_id), None)
    if not option:
        return None, f"方案 {str(option_id)[:8]}… 不存在(列表可能已刷新,重新进入页面)"
    if is_accepted(option["status"]):
        _mark_accepted(plan_seq, option_id)
        note = _early_labels(plan_seq, option.get("shipment_ids") or shipment_ids)
        return {"already": True,
                "note": ";".join(x for x in ("该方案已是 ACCEPTED,无需重复确认", note) if x)}, None
    if not shipment_ids:
        return None, "方案里没有货件,没法确认"

    data, err = client.call(CONFIRM, {
        "sid": view["sid"], "inboundPlanId": view["inbound_plan_id"],
        "placementOptionId": option_id, "shipmentIds": shipment_ids,
    })
    if not err:
        task_id = (data or {}).get("taskId") or (data or {}).get("operationId") or ""
        if task_id:
            _, err = sta_ops.wait_sta_task(task_id, interval=3, timeout=300)
    if err:
        # 报错 ≠ 没确认 —— 回查真实状态;只认本方案 ACCEPTED(别的旧方案已确认过不算)
        view2, _ = placement_options(plan_seq)
        accepted = [o for o in (view2 or {}).get("options") or []
                    if is_accepted(o["status"]) and o["id"] == option_id]
        if accepted:
            _mark_accepted(plan_seq, option_id)
            note = _early_labels(plan_seq, shipment_ids)
            return {"already": False,
                    "note": ";".join(x for x in (
                        f"其实已确认生效(提交后等结果时报错: {err})", note) if x)}, None
        return None, err
    _mark_accepted(plan_seq, option_id)
    return {"inbound_plan_id": view["inbound_plan_id"],
            "note": _early_labels(plan_seq, shipment_ids)}, None


def options_with_warehouse(options: list[dict], wh: str) -> list[dict]:
    """筛出目标亚马逊仓(如 BER8)出现在货件里的方案。纯函数。"""
    wh = (wh or "").strip().upper()
    if not wh:
        return []
    return [o for o in options
            if wh in {str(s.get("wh") or "").upper() for s in o.get("shipments") or []}]


_PROGRESS: dict[str, dict] = {}
_PROG_LOCK2 = threading.Lock()


from pathlib import Path as _Path
from django.conf import settings as _settings

_LOG_DIR = _Path(_settings.BASE_DIR) / "data" / "rebuild_logs"


def _log_path(plan_seq: str):
    safe = "".join(ch for ch in plan_seq if ch.isalnum() or ch in "-_")[:64]
    return _LOG_DIR / f"{safe}.json"


def _persist(plan_seq: str) -> None:
    import json as _json
    p = _prog(plan_seq)
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"busy": p["busy"], "round": p["round"], "total": p["total"],
               "started_at": p.get("started_at") or "", "lines": p["lines"]}
    _log_path(plan_seq).write_text(
        _json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def _prog(plan_seq: str) -> dict:
    with _PROG_LOCK2:
        return _PROGRESS.setdefault(plan_seq, {"busy": False, "round": 0,
                                               "total": 1, "started_at": "",
                                               "lines": []})


def _log(plan_seq: str, text: str) -> None:
    import datetime
    p = _prog(plan_seq)
    with _PROG_LOCK2:
        p["lines"].append(f"{datetime.datetime.now().strftime('%H:%M:%S')}  {text}")
        p["lines"] = p["lines"][-300:]
    _persist(plan_seq)


def progress_snapshot(plan_seq: str) -> dict:
    p = _prog(plan_seq)
    with _PROG_LOCK2:
        snap = {"busy": p["busy"], "round": p["round"], "total": p["total"],
                "started_at": p.get("started_at") or "", "lines": list(p["lines"])}
    if not snap["lines"]:
        # 进程重启后内存丢了,读上次落盘记录(仅回看,不在跑)
        import json as _json
        f = _log_path(plan_seq)
        if f.exists():
            try:
                d = _json.loads(f.read_text(encoding="utf-8"))
                d["busy"] = False
                return d
            except ValueError:
                pass
    return snap


def _rebuild_once(plan_seq: str, target_wh: str = ""):
    """刷仓库(用户定)= 作废当前 STA 货件 → 按发货计划原样重建,装箱照搬 → 重新分仓
    → 检查新方案是否分到目标亚马逊仓(如 BER8)。

    亚马逊目的仓由平台分,接口不能直接指定 —— 刷仓库是"重建后再看分到哪"。
    沿用旧任务的发货地址;装箱先抓旧任务,读不到退回本地归档。
    返回 ({"inbound_plan_id","note","matched_options"}, err)。写操作,调用方带人工闸。"""
    from .models import PlanItem

    link, err = packing_ops.sta_link(plan_seq)
    if err:
        return None, err
    sid, old_pid = link["sid"], link["inbound_plan_id"]

    # ⓪ 先抓旧箱子(作废后读不到);线上失败退回本地归档
    old_boxes = []
    cap, cap_err = packing_ops.capture(sid, old_pid)
    if cap:
        old_boxes = (cap["packageGroupings"] or [{}])[0].get("boxes") or []
    if not old_boxes:
        arch = packing_ops.load_archive(plan_seq) or {}
        old_boxes = arch.get("boxes") or []
    if not old_boxes:
        # 原厂包装:计划每箱数量 + 商品库箱规,旧任务没箱时兜底
        fboxes, _ferr = packing_ops.factory_boxes(plan_seq)
        if fboxes:
            old_boxes = fboxes
            _log(plan_seq, f"旧任务无箱,按原厂包装生成 {len(fboxes)} 箱")
    if not old_boxes:
        reason = f"(读旧任务装箱失败: {cap_err})" if cap_err else "(旧任务无箱)"
        return None, (f"{reason} 本地也没有归档/原厂包装数据,不能作废重建;"
                      "先在装箱页补箱或人工确认")

    items = list(PlanItem.objects.filter(plan__seq=plan_seq))
    if not items:
        return None, f"本地没有批次 {plan_seq} 的行,先 sync_master --only plans"
    nation = items[0].nation or ""
    channel = items[0].logistics_name or items[0].method_name or ""

    # ⓪.5 旧任务的发货地址,重建沿用
    old_addr = None
    det, derr = sta_ops.fetch_detail(sid, old_pid)
    if not derr:
        old_addr = (det or {}).get("addressVO") or None

    # ① 作废旧任务(已 VOIDED 容错跳过)
    _log(plan_seq, f"作废旧 STA {old_pid[:12]}…")
    data, err = client.call(CANCEL, {"sid": sid, "inboundPlanId": old_pid})
    if err:
        det2, derr2 = sta_ops.fetch_detail(sid, old_pid)
        if derr2 or (det2 or {}).get("status") != "VOIDED":
            return None, f"作废旧任务失败: {err}"
    else:
        task_id = (data or {}).get("taskId") or (data or {}).get("operationId") or ""
        if task_id:
            _, err = sta_ops.wait_sta_task(task_id)
            if err:
                return None, f"作废未确认: {err}(人工去领星看旧任务状态)"

    _log(plan_seq, "旧任务已作废,开始重建")
    # ② 原样重建
    payload = {
        "sid": sid,
        "plan_name": f"{plan_seq}-{nation}-{channel}"[:40],
        "items": [{"msku": it.msku, "quantity": it.quantity,
                   "labelOwner": "SELLER", "prepOwner": "SELLER",
                   # 与 batch_to_payload 对齐:领星要求显式预处理信息;
                   # create_sta 拿到 getPrepDetails 权威值时会覆盖
                   "prepCategory": "NONE", "prepTypes": ["ITEM_NO_PREP"],
                   "order_sn": it.order_sn or ""} for it in items if it.msku],
    }
    # 刷仓是「作废后再建」,别按 planName 复用作废旧任务
    new_pid, err = sta_ops.create_sta(payload, address=old_addr, adopt_existing=False)
    if err:
        # 轮询超时时任务可能已建好 —— 按 planName 回查,避免人工再建出双 STA
        if "轮询超时" in err:
            found = sta_ops.find_task_by_plan_name(sid, payload["plan_name"])
            if found:
                new_pid, err = found, None
        if err:
            return None, f"旧任务已作废,但重建失败(人工去领星建): {err}"

    _log(plan_seq, f"新 STA 已建 {str(new_pid)[:12]}…")
    # 回写本地行
    PlanItem.objects.filter(plan__seq=plan_seq).update(sta_inbound_plan_id=str(new_pid))
    sta_ops.clear_pending(sid, payload["plan_name"])

    # ③ 装箱照搬 —— 新任务包装组要等亚马逊建好,轮询最多 55s
    if not old_boxes:
        return {"inbound_plan_id": new_pid, "note": "旧任务没有箱子,装箱要重新填"}, None
    last_err = ""
    for _ in range(11):
        _, err = packing_ops.capture(sid, new_pid)
        if not err:
            break
        last_err = err
        time.sleep(5)
    else:
        return {"inbound_plan_id": new_pid,
                "note": f"新任务建好,但包装组 55s 没就绪({last_err}),装箱没自动回填 "
                        "— 等会儿在装箱页重新保存"}, None
    _, err = packing_ops.save_packing(plan_seq, old_boxes)
    if err:
        return {"inbound_plan_id": new_pid,
                "note": f"新任务建好,装箱回填失败: {err} — 装箱页手动保存"}, None

    _log(plan_seq, f"装箱 {len(old_boxes)} 箱已照搬,生成分仓…")
    # ④ 自动重新分仓,并按目标仓核对
    note = f"装箱 {len(old_boxes)} 箱已照搬"
    _, gerr = generate_placement(plan_seq)
    if gerr:
        return {"inbound_plan_id": new_pid, "matched_options": [],
                "note": f"{note};但重新分仓失败: {gerr} — 手动点生成"}, None
    view, verr = placement_options(plan_seq)
    options = (view or {}).get("options") or []
    if verr:
        return {"inbound_plan_id": new_pid, "matched_options": [],
                "note": f"{note};分仓已重生成,但读方案失败: {verr}"}, None
    whs = sorted({str(s.get("wh") or "") for o in options for s in o.get("shipments") or []})
    _log(plan_seq, f"分到仓库 {whs}")
    if not target_wh:
        return {"inbound_plan_id": new_pid, "matched_options": [],
                "note": f"{note};新方案 {len(options)} 个,仓库 {whs}"}, None
    matched = options_with_warehouse(options, target_wh)
    if matched:
        # 硬闸:目标仓命中还不够,必须有 SPD 承运选项,否则继续刷
        from . import delivery_ops as _dops
        ok_opts, reasons = [], []
        for o in matched:
            ids = [s["shipment_id"] for s in o.get("shipments") or []]
            missing, serr = _dops.spd_check(sid, new_pid, ids)
            if serr:
                reasons.append(serr)
                continue
            if missing:
                reasons.append(f"{len(missing)} 票无 SPD")
                continue
            ok_opts.append(o)
        if ok_opts:
            return {"inbound_plan_id": new_pid,
                    "matched_options": [{"id": o["id"], "status": o["status"]}
                                        for o in ok_opts],
                    "note": f"{note};目标仓 {target_wh.upper()} + SPD 均满足"
                            f"(匹配 {len(ok_opts)} 个方案,待你核对后确认)"}, None
        _log(plan_seq, f"目标仓 {target_wh} 命中但 SPD 不满足({'; '.join(reasons)}),继续刷")
        return {"inbound_plan_id": new_pid, "matched_options": [],
                "note": f"{note};分到目标仓 {target_wh.upper()} 但 "
                        f"{'；'.join(reasons)} —— 继续刷下一轮"}, None
    return {"inbound_plan_id": new_pid, "matched_options": [],
            "note": f"{note};新方案没分到目标仓 {target_wh.upper()},实际仓库 {whs} —— "
                    "可再刷一次,或人工处理"}, None


_BUSY: set[str] = set()
_BUSY_LOCK = threading.Lock()


def is_busy(plan_seq: str) -> bool:
    with _BUSY_LOCK:
        return plan_seq in _BUSY


def rebuild_placement(plan_seq: str, target_wh: str = "", rounds: int = 1):
    """刷仓库多轮:每轮 作废→重建→装箱照搬→重新分仓;命中目标仓即停(最多 20 轮)。"""
    with _BUSY_LOCK:
        if plan_seq in _BUSY:
            return None, "该计划正在刷仓库/重建中,等它跑完再来(别并发操作)"
        _BUSY.add(plan_seq)
    import datetime as _dt
    p = _prog(plan_seq)
    with _PROG_LOCK2:
        p.update(busy=True, round=0, total=max(1, min(int(rounds or 1), 20)),
                 lines=[], started_at=_dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    _log(plan_seq, f"开始刷仓库,最多 {p['total']} 轮,目标仓 {(target_wh or '不指定').upper()}")
    try:
        result = _rebuild_rounds(plan_seq, target_wh, rounds)
        _log(plan_seq, "结束: " + ((result[0] or {}).get("note") or result[1] or ""))
        return result
    finally:
        with _PROG_LOCK2:
            p["busy"] = False
        _persist(plan_seq)
        with _BUSY_LOCK:
            _BUSY.discard(plan_seq)


def _rebuild_rounds(plan_seq: str, target_wh: str, rounds: int):
    rounds = max(1, min(int(rounds or 1), 20))
    result = {}
    for i in range(rounds):
        p = _prog(plan_seq)
        with _PROG_LOCK2:
            p["round"] = i + 1
        _log(plan_seq, f"—— 第 {i + 1}/{p['total']} 轮 ——")
        one, err = _rebuild_once(plan_seq, target_wh)
        if err:
            return one, err
        result = one or {}
        if result.get("matched_options"):
            result["rounds_used"] = i + 1
            return result, None
        if not target_wh:
            result["rounds_used"] = i + 1
            return result, None
    result["rounds_used"] = rounds
    base_note = result.get("note") or ""
    result["note"] = f"刷了 {rounds} 轮都没分到目标仓 {(target_wh or '').upper()};" + base_note
    return result, None
