"""计划阶段判定(本地数据,不打接口)。"""
from pathlib import Path

from django.conf import settings


def stage_of(has_sta: bool, has_box_archive: bool, has_fba: bool,
             ship_status: int | None) -> tuple[str, str]:
    """返回 (阶段, 下一步命令提示)。ship_status=None 表示本地没有发货单。"""
    if not has_sta:
        return "待建STA", "pipeline_run --plan {plan} --confirm {plan}"
    if not has_fba:
        if not has_box_archive:
            return "待装箱", "http://127.0.0.1:8010/lingxing/packing/?plan={plan}"
        return "待分仓", "http://127.0.0.1:8010/lingxing/placement/?plan={plan}"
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
    return (Path(settings.BASE_DIR) / "data" / "packing" / f"{plan_seq}.json").exists()


def plan_stages(limit: int = 50) -> list[dict]:
    """最近计划 → 阶段。用本地数据;装箱页归档缺失时可能显示待装箱。"""
    from .models import PlanItem, Shipment

    items_by_plan: dict[str, list] = {}
    for it in PlanItem.objects.select_related("plan").order_by("-plan__seq"):
        items_by_plan.setdefault(it.plan.seq, []).append(it)
        if len(items_by_plan) >= limit:
            break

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

    out = []
    for seq, items in items_by_plan.items():
        first = items[0]
        has_sta = any(it.sta_inbound_plan_id for it in items) or any(
            (it.raw_json or {}).get("mws_relate") for it in items)
        fba = ""
        for it in items:
            for rel in (it.raw_json or {}).get("mws_relate") or []:
                fba = fba or rel.get("shipment_mws_sn") or rel.get("shipment_id") or ""
        stage, nxt = stage_of(has_sta, box_archive(seq), bool(fba),
                              ship_status.get(fba) if fba else None)
        out.append({
            "plan": seq, "nation": first.nation, "channel": first.logistics_name,
            "stage": stage, "next": nxt.format(plan=seq), "fba": fba,
        })
    return out
