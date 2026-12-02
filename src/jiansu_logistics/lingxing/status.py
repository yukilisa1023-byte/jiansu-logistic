"""计划阶段判定(本地数据,不打接口)。"""
from pathlib import Path

from django.conf import settings


def stage_of(has_sta: bool, has_box_archive: bool, has_fba: bool,
             ship_status: int | None, has_accepted: bool | None = None
             ) -> tuple[str, str]:
    """返回 (阶段, 下一步命令提示)。ship_status=None 表示本地没有发货单。
    has_accepted: True=本工具确认过分仓;False=确认过但未生效;None=未知(领星网页确认的旧数据)。"""
    if not has_sta:
        return "待建STA", "pipeline_run --plan {plan} --confirm {plan}"
    if not has_fba:
        if not has_box_archive:
            return "待装箱", "http://127.0.0.1:8010/lingxing/packing/?plan={plan}"
        return "待分仓", "http://127.0.0.1:8010/lingxing/placement/?plan={plan}"
    if has_accepted is False:
        return "待分仓确认", "http://127.0.0.1:8010/lingxing/placement/?plan={plan}"
    if ship_status is None:
        return "待下单/待同步", "fw_import 或 sync_shipments"
    if ship_status == -1:
        return "待配货", "采购 lockStock"
    if ship_status == 0:
        return "待追踪/待发货", "pipeline_track --plan {plan} → pipeline_send"
    if ship_status == 1:
        return "已发货", "-"
    return f"状态{ship_status}", "-"


def box_archive(plan_seq: str) -> bool:
    from jiansu_logistics.lingxing.packing_ops import archive_path
    return archive_path(plan_seq).exists()


def plan_stages(limit: int = 50) -> list[dict]:
    """最近计划 → 阶段。用本地数据;装箱页归档缺失时可能显示待装箱。"""
    from .models import PlanItem, Shipment

    items_by_plan: dict[str, list] = {}
    for it in PlanItem.objects.select_related("plan").order_by("-plan__seq"):
        seq = it.plan.seq
        if seq not in items_by_plan:
            if len(items_by_plan) >= limit:
                break
            items_by_plan[seq] = []
        items_by_plan[seq].append(it)

    ship_status: dict[str, int] = {}
    for s in Shipment.objects.only("status", "raw_json"):
        text = str(s.raw_json or "")
        for token in ("FBA",):
            start = 0
            while True:
                i = text.find(token, start)
                if i < 0:
                    break
                fba = text[i:i + 12]
                if len(fba) == 12 and fba[3:].isalnum():
                    ship_status.setdefault(fba, s.status)
                start = i + 3

    def agg_status(fbas: list[str]) -> int | None:
        """多 FBA 取最落后:任一未知→None;任一待配货→-1;任一待发货→0;全发货→1。"""
        vals = [ship_status.get(f) for f in fbas]
        if not vals or any(v is None for v in vals):
            return None
        if any(v == -1 for v in vals):
            return -1
        if any(v == 0 for v in vals):
            return 0
        if all(v == 1 for v in vals):
            return 1
        return vals[0]

    out = []
    for seq, items in items_by_plan.items():
        first = items[0]
        has_sta = any(it.sta_inbound_plan_id for it in items) or any(
            (it.raw_json or {}).get("mws_relate") for it in items)
        fbas: list[str] = []
        for it in items:
            for rel in (it.raw_json or {}).get("mws_relate") or []:
                f = rel.get("shipment_mws_sn") or rel.get("shipment_id") or ""
                if f and f not in fbas:
                    fbas.append(f)
        accepted = True if first.plan.placement_accepted_at else None
        stage, nxt = stage_of(has_sta, box_archive(seq), bool(fbas),
                              agg_status(fbas), accepted)
        issues = []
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
            "stage": stage, "next": nxt.format(plan=seq), "fba": ",".join(fbas),
            "issues": ",".join(issues),
        })
    return out
