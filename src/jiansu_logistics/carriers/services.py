"""物流事故 → 领星发货单 自动关联 + 物流商别名解析。"""
from jiansu_logistics.lingxing.models import Shipment

MISMATCH = "物流商不一致"


def name_variants(carrier) -> list[str]:
    """物流商名 + 别名(报价表/领星写法不同:欧克 vs 欧克国际…)。"""
    out = [carrier.name]
    out += [a.strip() for a in (carrier.aliases or "").split(",") if a.strip()]
    return out


def carrier_for_name(name: str):
    """按名称或别名反查 Carrier(精确优先)。"""
    from .models import Carrier
    name = (name or "").strip()
    if not name:
        return None
    hit = Carrier.objects.filter(name=name).first()
    if hit:
        return hit
    for c in Carrier.objects.all():
        if name in name_variants(c):
            return c
    return None


def provider_matches(ship_provider: str, carrier) -> bool:
    prov = ship_provider or ""
    return any(v and v in prov for v in name_variants(carrier))


def resolve_shipment(reference: str) -> Shipment | None:
    """按运单号/FBA/计划号找发货单:先精确 shipment_sn;
    再扫 raw_json,必须唯一命中;多份命中返回 None(不猜)。"""
    ref = (reference or "").strip()
    if not ref:
        return None
    hit = Shipment.objects.filter(shipment_sn=ref).first()
    if hit:
        return hit
    hits = [s for s in Shipment.objects.all() if ref in str(s.raw_json or "")]
    return hits[0] if len(hits) == 1 else None


def check_incident(incident) -> tuple[str, Shipment | None]:
    """返回 (状态, 发货单)。状态: ok / 未找到 / 物流商不一致。<物流商名>"""
    ship = resolve_shipment(incident.reference)
    if not ship:
        return "未找到", None
    if not provider_matches(ship.logistics_provider_name, incident.carrier):
        return f"{MISMATCH}: 事故={incident.carrier.name} 发货单={ship.logistics_provider_name}", ship
    return "ok", ship


# 信用分权重(运营参考口径,可按需调)
W_LOSS = 10.0      # 每 1% 丢货率扣分
CAP_LOSS = 40.0
W_DELAY = 5.0      # 每 1% 延误率扣分
CAP_DELAY = 20.0
P_REJECTED = 8.0   # 每条拒赔
P_UNCLAIMED = 5.0  # 每条丢货未报


def grade_of(score: float) -> str:
    return "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D"


def apply_manual(score: float, manual_score: int | None) -> tuple[float, str]:
    """人工分只能压低,不能抬高:最终分 = min(自动分,人工分)。"""
    final = score if manual_score is None else min(score, float(manual_score))
    final = round(max(0.0, final), 1)
    return final, grade_of(final)


def trust_score(ships: int, lost: int, delayed: int,
                rejected: int, unclaimed_lost: int,
                manual_score: int | None = None) -> tuple[float, str]:
    """信用分 100 起扣:丢货率、延误率、拒赔、丢货未报。
    人工分补录系统不知道的问题,只压低最终分。等级 A≥90 B≥75 C≥60 D。"""
    if ships:
        loss_pts = min(CAP_LOSS, W_LOSS * lost / ships * 100)
        delay_pts = min(CAP_DELAY, W_DELAY * delayed / ships * 100)
    else:
        loss_pts = min(CAP_LOSS, lost * P_UNCLAIMED)
        delay_pts = min(CAP_DELAY, delayed * 3.0)
    score = max(0.0, 100 - loss_pts - delay_pts
                - rejected * P_REJECTED - unclaimed_lost * P_UNCLAIMED)
    return apply_manual(score, manual_score)
