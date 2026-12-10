"""计划阶段判定(本地数据,不打接口)。"""
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.conf import settings

# 需要查货代逐箱码的阶段:已确认分仓有 FBA,但本地还没有可发货发货单。
# 「待下单/待同步」可能是货代已下单未回同步,一并尝试;查不到只报不下单。
TRACK_STAGES = ("待追踪/待发货", "待下单/待同步")

# 给运营看的阶段名:内部键保持不变,页面显示 label。
STAGE_LABELS = {
    "待建STA": "待建领星STA",
    "待装箱": "待装箱",
    "待分仓": "待生成分仓方案",
    "待分仓确认": "待确认分仓方案",
    "待配货": "等采购配货",
    "已发货": "已发货",
}


def _evidence(action: str, after: dict) -> bool:
    if not after.get("ok", True):
        return False
    if action == "track.upload":
        return int(after.get("pairs") or 0) > 0
    if action == "track.auto":
        return int(after.get("wrote") or 0) > 0
    return False


def tracking_done(plan: str) -> bool:
    """本计划有成功追踪回填记录(track.auto 写入数>0 或页面 track.upload 条数>0)。"""
    from jiansu_logistics.audit.models import AuditLog
    qs = AuditLog.objects.filter(
        target=plan, action__in=("track.auto", "track.upload")).order_by("-created_at")[:5]
    return any(_evidence(r.action, r.after or {}) for r in qs)


def stage_label(stage: str, tracked: bool) -> str:
    """合并阶段按追踪证据拆成单义名称。"""
    if stage == "待下单/待同步":
        return "待建发货单" if tracked else "待货代下单"
    if stage == "待追踪/待发货":
        return "待发货" if tracked else "待追踪码"
    return STAGE_LABELS.get(stage, stage)


def stage_of(has_sta: bool, has_box_archive: bool, has_fba: bool,
             ship_status: int | None, has_accepted: bool | None = None
             ) -> tuple[str, str]:
    """返回 (阶段, 下一步命令提示)。ship_status=None 表示本地没有发货单。
    has_accepted: True=本工具确认过分仓;False=确认过但未生效;None=未知(领星网页确认的旧数据)。"""
    if not has_sta:
        return "待建STA", "pipeline_run --plan {plan} --confirm {plan}"
    if not has_fba:
        if not has_box_archive:
            return "待装箱", "/lingxing/packing/?plan={plan}"
        return "待分仓", "/lingxing/placement/?plan={plan}"
    if has_accepted is False:
        return "待分仓确认", "/lingxing/placement/?plan={plan}"
    if ship_status is None:
        return "待下单/待同步", "/lingxing/fw/?plan={plan}"
    if ship_status == -1:
        return "待配货", "采购 lockStock"
    if ship_status == 0:
        return "待追踪/待发货", "/lingxing/track/?plan={plan}"
    if ship_status == 1:
        return "已发货", "-"
    return f"状态{ship_status}", "-"


def box_archive(plan_seq: str) -> bool:
    from jiansu_logistics.lingxing.packing_ops import archive_path
    return archive_path(plan_seq).exists()


def _online_state(plan_seq: str):
    """打接口核对真实状态(装箱/分仓/货件)。返回 (dict, err)。
    err 时调用方退回本地判定并在异常列标注。"""
    from jiansu_logistics.lingxing.util import is_accepted

    from . import packing_ops, placement_ops, sta_ops
    link, err = packing_ops.sta_link(plan_seq)
    if err:
        return None, err
    # STA 详情 / 装箱 / 分仓方案互不依赖,并发核对(限流由 client 锁串行)
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_detail = pool.submit(sta_ops.fetch_detail, link["sid"],
                               link["inbound_plan_id"])
        f_cap = pool.submit(packing_ops.capture, link["sid"], link["inbound_plan_id"])
        f_view = pool.submit(placement_ops.placement_options, plan_seq)
        detail, err = f_detail.result()
        if err:
            return None, f"读STA详情: {err}"
        cap, cerr = f_cap.result()
        view, verr = f_view.result()
    fbas = [s.get("shipmentConfirmationId")
            for s in (detail or {}).get("shipmentList") or []
            if s.get("shipmentConfirmationId")]
    has_boxes = bool(cap and any(g.get("boxes") for g in cap.get("packageGroupings") or []))
    boxes_known = bool(cap) or "还没有包装组" in (cerr or "")
    accepted = None
    if not verr:
        accepted = any(is_accepted(o.get("status") or "")
                       for o in (view or {}).get("options") or [])
    return {"fbas": fbas, "has_boxes": has_boxes, "boxes_known": boxes_known,
            "accepted": accepted}, None


def plan_stages(limit: int = 50, online: bool = False,
                days: int | None = None) -> list[dict]:
    """最近计划 → 阶段。默认本地数据;--online 时打接口校正装箱/分仓/货件。

    days: 只取最近 N 天创建的计划(None=全部);发货单缓存只留 7 天,
    更早计划的阶段会退化成「待同步」,页面默认隐藏。
    """
    from datetime import timedelta

    from django.utils import timezone

    from .models import PlanItem, Shipment

    since = timezone.now() - timedelta(days=days) if days else None
    items_by_plan: dict[str, list] = {}
    for it in PlanItem.objects.select_related("plan").order_by("-plan__seq"):
        plan = it.plan
        if since and plan.lingxing_created_at and plan.lingxing_created_at < since:
            continue
        seq = plan.seq
        if seq not in items_by_plan:
            if len(items_by_plan) >= limit:
                break
            items_by_plan[seq] = []
        items_by_plan[seq].append(it)

    ship_status: dict[str, int] = {}
    for s in Shipment.objects.only("status", "raw_json"):
        text = str(s.raw_json or "").upper()
        for fba in re.findall(r"FBA[0-9A-Z]{9}", text):   # 严格 12 位,不再截任意 FBA 串
            ship_status.setdefault(fba, s.status)
    # 计划行直接带 shipment_list_sn,按单号对状态最可靠(API 建的单 raw 里没有 FBA)
    sn_status: dict[str, int] = dict(
        Shipment.objects.exclude(shipment_sn="").values_list("shipment_sn", "status"))

    def agg_status(keys: list[str], table: dict[str, int]) -> int | None:
        """多单/多 FBA 取最落后:任一未知→None;任一待配货→-1;任一待发货→0;全发货→1。"""
        vals = [table.get(f) for f in keys]
        if not vals or any(v is None for v in vals):
            return None
        if any(v == -1 for v in vals):
            return -1
        if any(v == 0 for v in vals):
            return 0
        if all(v == 1 for v in vals):
            return 1
        return vals[0]

    # --online:跨计划并发核对(每计划 3-4 个串行接口太慢);全局限流锁仍在 client 里
    online_states: dict[str, tuple] = {}
    if online:
        todo = [seq for seq, items in items_by_plan.items()
                if any(it.sta_inbound_plan_id for it in items)
                or any((it.raw_json or {}).get("mws_relate") for it in items)]
        if todo:
            with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
                for seq, state in zip(todo, pool.map(_online_state, todo)):
                    online_states[seq] = state

    from jiansu_logistics.audit.models import AuditLog
    tracked: set[str] = set()
    for log in AuditLog.objects.filter(
            action__in=("track.auto", "track.upload"),
            target__in=list(items_by_plan)).order_by("-created_at"):
        if _evidence(log.action, log.after or {}):
            tracked.add(log.target)
    # 查码总览缓存(1 小时内)里「全部有码」的计划也算追踪完成,修正标签滞后
    try:
        import json as _json
        from datetime import datetime as _dt, timedelta as _td
        _cache = Path(settings.BASE_DIR) / "data" / "track_watch.json"
        _data = _json.loads(_cache.read_text(encoding="utf-8"))
        ts = _dt.strptime(_data.get("ts") or "", "%Y-%m-%d %H:%M:%S")
        if _dt.now() - ts <= _td(hours=1):
            ok: dict[str, bool] = {}
            for row in _data.get("rows") or []:
                plan = row.get("plan") or ""
                good = bool(row.get("ready")) and row.get("ready") == row.get("total") \
                    and not row.get("error")
                ok[plan] = ok.get(plan, True) and good
            tracked.update(p for p, good in ok.items() if good)
    except (OSError, ValueError):
        pass

    out = []
    for seq, items in items_by_plan.items():
        first = items[0]
        has_sta = any(it.sta_inbound_plan_id for it in items) or any(
            (it.raw_json or {}).get("mws_relate") for it in items)
        fbas: list[str] = []
        sp_sns: list[str] = []
        for it in items:
            for rel in (it.raw_json or {}).get("mws_relate") or []:
                f = rel.get("shipment_mws_sn") or rel.get("shipment_id") or ""
                if f and f not in fbas:
                    fbas.append(f)
                sn = rel.get("shipment_list_sn")
                if sn and sn not in sp_sns:
                    sp_sns.append(sn)
        archived = box_archive(seq)
        accepted = True if first.plan.placement_accepted_at else None
        online_err = ""
        if online and has_sta:
            st, oerr = online_states.get(seq, (None, "状态未取到"))
            if st:
                fbas = st["fbas"]
                if st["boxes_known"]:
                    archived = st["has_boxes"]
                if st["accepted"] is not None:
                    accepted = st["accepted"]
            else:
                online_err = f"online:{oerr}"
        # 状态优先按计划关联的发货单号对(API 建的单 raw 里没有 FBA),再退回 FBA 匹配
        status_val = agg_status(sp_sns, sn_status) if sp_sns else None
        if status_val is None:
            status_val = agg_status(fbas, ship_status)
        # 已有 FBA = 外部货件(亚马逊后台自建),没有 STA 也跳过建 STA/装箱/分仓阶段
        stage, nxt = stage_of(has_sta or bool(fbas), archived, bool(fbas),
                              status_val, accepted)
        issues = []
        if online_err:
            issues.append(online_err)
        nations = sorted({it.nation for it in items if it.nation})
        if len(nations) > 1:
            issues.append("混国家:" + "/".join(nations))
        stas = {it.sta_inbound_plan_id for it in items if it.sta_inbound_plan_id}
        if len(stas) > 1:
            issues.append(f"多STA:{len(stas)}")
        if any(not it.fnsku for it in items):
            issues.append("缺FNSKU")
        if any(not it.sku for it in items):
            issues.append("缺SKU映射")
        out.append({
            "plan": seq, "nation": first.nation, "channel": first.logistics_name,
            "stage": stage, "label": stage_label(stage, seq in tracked),
            "next": nxt.format(plan=seq), "fba": ",".join(fbas),
            "issues": ",".join(issues),
        })
    return out
