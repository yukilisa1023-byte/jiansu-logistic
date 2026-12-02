"""物流事故 → 领星发货单 自动关联。"""
from jiansu_logistics.lingxing.models import Shipment

MISMATCH = "物流商不一致"


def resolve_shipment(reference: str) -> Shipment | None:
    """按运单号/FBA/计划号找发货单:先精确 shipment_sn,再扫 raw_json 全文。"""
    ref = (reference or "").strip()
    if not ref:
        return None
    hit = Shipment.objects.filter(shipment_sn=ref).first()
    if hit:
        return hit
    for s in Shipment.objects.all():
        if ref in str(s.raw_json or ""):
            return s
    return None


def check_incident(incident) -> tuple[str, Shipment | None]:
    """返回 (状态, 发货单)。状态: ok / 未找到 / 物流商不一致。<物流商名>"""
    ship = resolve_shipment(incident.reference)
    if not ship:
        return "未找到", None
    if incident.carrier.name not in (ship.logistics_provider_name or ""):
        return f"{MISMATCH}: 事故={incident.carrier.name} 发货单={ship.logistics_provider_name}", ship
    return "ok", ship
