"""物流商事故录入页:运营直接加记录(不用进 admin)。"""
from datetime import date, datetime

from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, Q
from django.shortcuts import redirect, render

from jiansu_logistics.lingxing.models import Shipment

from .models import Carrier, CarrierIncident
from .services import check_incident, trust_score


@staff_member_required
def incidents(request):
    msg = err = ""
    if request.method == "POST":
        f = request.POST
        try:
            carrier = Carrier.objects.get(pk=f.get("carrier") or 0)
            occurred = datetime.strptime(f.get("occurred_on") or "", "%Y-%m-%d").date()
        except (Carrier.DoesNotExist, ValueError):
            err = "物流商和日期必填(日期格式 YYYY-MM-DD)"
        else:
            inc = CarrierIncident(
                carrier=carrier, kind=f.get("kind") or "lost", occurred_on=occurred,
                reference=(f.get("reference") or "").strip(),
                sku=(f.get("sku") or "").strip(),
                qty=int(f.get("qty") or 0),
                amount=f.get("amount") or None,
                claim_amount=f.get("claim_amount") or None,
                claim_status=f.get("claim_status") or "none",
                description=(f.get("description") or "").strip())
            status, ship = check_incident(inc)
            if ship:
                inc.shipment = ship
            inc.save()
            msg = f"已添加:{carrier.name} {inc.get_kind_display()} {occurred}"
            if status.startswith("物流商不一致"):
                msg += f";⚠ {status}"
            return redirect(f"{request.path}?ok=1")

    carriers = Carrier.objects.order_by("name")
    qs = CarrierIncident.objects.select_related("carrier", "shipment")
    cid = request.GET.get("carrier")
    if cid:
        qs = qs.filter(carrier_id=cid)
    stats = Carrier.objects.annotate(
        total=Count("incidents"),
        lost=Count("incidents", filter=Q(incidents__kind="lost")),
        delayed=Count("incidents", filter=Q(incidents__kind="delayed")),
        rejected=Count("incidents", filter=Q(incidents__claim_status="rejected")),
        unclaimed=Count("incidents", filter=Q(incidents__kind="lost",
                                             incidents__claim_status="none")),
    ).filter(total__gt=0).order_by("-total")
    board = []
    for c in stats:
        ships = Shipment.objects.filter(logistics_provider_name__contains=c.name).count()
        score, grade = trust_score(ships, c.lost, c.delayed, c.rejected, c.unclaimed)
        board.append({"c": c, "ships": ships, "score": score, "grade": grade})
    return render(request, "carriers/incidents.html", {
        "carriers": carriers, "rows": qs.order_by("-occurred_on", "-id")[:300],
        "kind_choices": CarrierIncident.KIND_CHOICES,
        "claim_choices": CarrierIncident.CLAIM_CHOICES,
        "board": board, "cid": cid or "", "today": date.today().isoformat(),
        "err": err, "msg": msg or ("已添加" if request.GET.get("ok") else "")})
