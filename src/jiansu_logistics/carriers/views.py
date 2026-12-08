"""物流商信用档案(运营端):信用总表、事故录入、人工评分、骨架同步/关联回填。

口径与命令一致:carrier_trust 汇总、carrier_incident_add 录入、carrier_score 补录、
carrier_sync/carrier_incident_link 的 dry-run+confirm 闸原样保留。
"""
import io
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.contrib.admin.views.decorators import staff_member_required
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import Count, Q, Sum
from django.shortcuts import render
from django.utils import timezone

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.lingxing.models import Shipment
from jiansu_logistics.roles import can_write

from .models import Carrier, CarrierIncident
from .services import check_incident, name_variants, trust_score


def _ships(carrier) -> int:
    q = Q()
    for v in name_variants(carrier):
        q |= Q(logistics_provider_name__contains=v)
    return Shipment.objects.filter(q).count()


def _rows() -> list[dict]:
    """每个物流商一行:发货票数/事故计数/人工分/最终信用分与等级。"""
    rows = Carrier.objects.annotate(
        lost=Count("incidents", filter=Q(incidents__kind="lost")),
        damaged=Count("incidents", filter=Q(incidents__kind="damaged")),
        delayed=Count("incidents", filter=Q(incidents__kind="delayed")),
        rejected=Count("incidents", filter=Q(incidents__claim_status="rejected")),
        unclaimed=Count("incidents", filter=Q(incidents__kind="lost",
                                           incidents__claim_status="none")),
        claim=Sum("incidents__claim_amount"),
    ).order_by("name")
    out = []
    for c in rows:
        ships = _ships(c)
        score, grade = trust_score(ships, c.lost, c.delayed, c.rejected,
                                   c.unclaimed, c.manual_score)
        out.append({
            "carrier": c, "ships": ships, "lost": c.lost, "damaged": c.damaged,
            "delayed": c.delayed, "rejected": c.rejected, "unclaimed": c.unclaimed,
            "rate": (c.lost / ships) if ships else None,
            "rate_text": f"{c.lost / ships:.1%}" if ships else "-",
            "manual": c.manual_score, "score": score, "grade": grade,
            "claim_text": f"{c.claim:.2f}" if c.claim is not None else "-",
        })
    return out


def _run(name: str, **kwargs) -> str:
    """跑管理命令并把输出带回页面(与 lingxing 页面同一做法)。"""
    buf = io.StringIO()
    try:
        call_command(name, stdout=buf, stderr=buf, **kwargs)
    except CommandError as e:
        buf.write(f"\n[CommandError] {e}")
    except Exception as e:  # noqa: BLE001 —— 页面显示原因,不要 500
        buf.write(f"\n[Exception] {e.__class__.__name__}: {e}")
    return buf.getvalue().strip()


def _incident_add(request) -> tuple[str, str]:
    carrier = Carrier.objects.filter(pk=request.POST.get("carrier_id") or 0).first()
    if not carrier:
        return "", "先选物流商"
    kind = request.POST.get("kind") or "lost"
    if kind not in dict(CarrierIncident.KIND_CHOICES):
        return "", "事故类型不对"
    claim_status = request.POST.get("claim_status") or "none"
    if claim_status not in dict(CarrierIncident.CLAIM_CHOICES):
        return "", "理赔状态不对"
    try:
        occurred = (datetime.strptime(request.POST.get("occurred_on") or "",
                                      "%Y-%m-%d").date()
                    if request.POST.get("occurred_on") else date.today())
    except ValueError:
        return "", "发生日期格式应为 YYYY-MM-DD"
    try:
        qty = max(0, int(request.POST.get("qty") or 0))
    except (TypeError, ValueError):
        return "", "件数必须是整数"
    amounts = {}
    for field in ("amount", "claim_amount"):
        raw = (request.POST.get(field) or "").strip()
        if raw:
            try:
                amounts[field] = Decimal(raw)
            except InvalidOperation:
                return "", f"{'货值' if field == 'amount' else '理赔金额'}不是数字"
            if not amounts[field].is_finite():
                return "", f"{'货值' if field == 'amount' else '理赔金额'}不是有限数字"
        else:
            amounts[field] = None

    inc = CarrierIncident(
        carrier=carrier, kind=kind, occurred_on=occurred,
        reference=(request.POST.get("reference") or "").strip(),
        sku=(request.POST.get("sku") or "").strip(), qty=qty,
        amount=amounts["amount"], claim_amount=amounts["claim_amount"],
        claim_status=claim_status,
        description=(request.POST.get("description") or "").strip())
    status, ship = check_incident(inc)
    if ship:
        inc.shipment = ship
        inc.shipment_sn = ship.shipment_sn
    if not inc.reference:
        status = "未找到"
    inc.save()
    log_action("carrier_incident.add", target=f"{carrier.name} #{inc.pk}",
               detail=inc.description[:200],
               after={"kind": kind, "reference": inc.reference,
                      "shipment_sn": inc.shipment_sn},
               actor=request.user.get_username())

    msg = f"已记录 #{inc.pk}:{carrier.name} {inc.get_kind_display()} {occurred}"
    if ship:
        msg += f";已关联发货单 {ship.shipment_sn}({ship.logistics_provider_name})"
    if status.startswith("物流商不一致"):
        msg += f";⚠ {status}"
    elif inc.reference and not ship:
        msg += ";⚠ 未找到对应发货单,已先记录"
    return msg, ""


def _score_set(request) -> tuple[str, str]:
    c = Carrier.objects.filter(pk=request.POST.get("carrier_id") or 0).first()
    if not c:
        return "", "先选物流商"
    before = {"manual_score": c.manual_score, "manual_note": c.manual_note}
    if request.POST.get("clear") == "1":
        c.manual_score = None
        c.manual_note = ""
        c.manual_updated_at = None
        c.save(update_fields=["manual_score", "manual_note", "manual_updated_at"])
        log_action("carrier_score.clear", target=c.name, before=before,
                   actor=request.user.get_username())
        return f"已清除 {c.name} 的人工评分", ""
    try:
        score = int(request.POST.get("score") or "")
    except ValueError:
        return "", "人工评分必须是 0-100 的整数"
    if not 0 <= score <= 100:
        return "", "人工评分必须是 0-100 的整数"
    note = (request.POST.get("manual_note") or "").strip()[:256]
    c.manual_score = score
    c.manual_note = note
    c.manual_updated_at = timezone.now()
    c.save(update_fields=["manual_score", "manual_note", "manual_updated_at"])
    log_action("carrier_score.set", target=c.name, detail=note, before=before,
               after={"manual_score": c.manual_score, "manual_note": c.manual_note},
               actor=request.user.get_username())
    inc = c.incidents
    ships = _ships(c)
    final, grade = trust_score(
        ships, inc.filter(kind="lost").count(), inc.filter(kind="delayed").count(),
        inc.filter(claim_status="rejected").count(),
        inc.filter(kind="lost", claim_status="none").count(),
        manual_score=score)
    return f"{c.name} 人工分 {score};最终信用分 {final}({grade})", ""


@staff_member_required
def index(request):
    msg, error = "", ""
    out = ""
    if request.method == "POST":
        if not can_write(request.user):
            error = "只读账号无写权限"
        else:
            action = (request.POST.get("action") or "").strip()
            if action == "incident":
                msg, error = _incident_add(request)
            elif action == "score":
                msg, error = _score_set(request)
            elif action in ("sync", "link"):
                cmd = "carrier_sync" if action == "sync" else "carrier_incident_link"
                confirm = (request.POST.get("confirm") or "").strip()
                want_write = request.POST.get("run") == "write"
                if want_write and not confirm:
                    error = "先试跑,把报出的条数原样填入 confirm 再写库"
                else:
                    # 只有点「写库」才写;点「试跑」时残留的 confirm 文本不算数
                    kw = {"write": want_write}
                    if want_write:
                        kw["confirm"] = confirm
                    out = _run(cmd, **kw)
                    msg = "已写库(看输出)" if want_write else "试跑完成:核对输出,再原样输入条数写库"
            else:
                error = f"未知动作 {action}"

    inc_carrier = (request.GET.get("carrier") or "").strip()
    incidents = CarrierIncident.objects.select_related("carrier", "shipment")
    if inc_carrier:
        incidents = incidents.filter(carrier__name=inc_carrier)
    incidents = incidents.order_by("-occurred_on", "-id")[:200]
    carriers = Carrier.objects.order_by("name")
    return render(request, "carriers/index.html", {
        "rows": _rows(), "carriers": carriers, "incidents": incidents,
        "inc_carrier": inc_carrier, "today": date.today(), "msg": msg,
        "error": error, "out": out,
        "kind_choices": CarrierIncident.KIND_CHOICES,
        "claim_choices": CarrierIncident.CLAIM_CHOICES,
    })
