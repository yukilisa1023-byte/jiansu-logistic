"""录入物流商事故(后端入口;运营端页面后续再做)。填运单/FBA 自动关联发货单。"""
from datetime import date, datetime

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.carriers.models import Carrier, CarrierIncident
from decimal import Decimal, InvalidOperation

from jiansu_logistics.carriers.services import carrier_for_name, check_incident


class Command(BaseCommand):
    help = "录入物流商事故(丢货/破损/延误/理赔),按运单/FBA 自动关联发货单"

    def add_arguments(self, parser):
        parser.add_argument("--carrier", required=True)
        parser.add_argument("--kind", default="lost",
                            choices=[k for k, _ in CarrierIncident.KIND_CHOICES])
        parser.add_argument("--date", default="", help="发生日期 YYYY-MM-DD,默认今天")
        parser.add_argument("--ref", default="", help="运单/FBA/计划号")
        parser.add_argument("--sku", default="")
        parser.add_argument("--qty", type=int, default=0)
        parser.add_argument("--amount", default="", help="货值")
        parser.add_argument("--claim-status", default="none",
                            choices=[k for k, _ in CarrierIncident.CLAIM_CHOICES])
        parser.add_argument("--claim-amount", default="")
        parser.add_argument("--desc", default="", help="经过")

    def handle(self, *args, carrier, kind, date, ref, sku, qty, amount,
               claim_status, claim_amount, desc, **opts):
        c = carrier_for_name(carrier)
        if not c:
            raise CommandError(f"物流商不存在: {carrier}(先建 Carrier 或 carrier_sync)")
        for label, v in (("--amount", amount), ("--claim-amount", claim_amount)):
            if v:
                try:
                    Decimal(str(v))
                except InvalidOperation:
                    raise CommandError(f"{label} 不是数字: {v}")
        try:
            occurred = datetime.strptime(date, "%Y-%m-%d").date() if date else __import__("datetime").date.today()
        except ValueError:
            raise CommandError("--date 格式 YYYY-MM-DD")
        inc = CarrierIncident(
            carrier=c, kind=kind, occurred_on=occurred, reference=ref.strip(),
            sku=sku.strip(), qty=qty,
            amount=amount or None, claim_amount=claim_amount or None,
            claim_status=claim_status, description=desc.strip())
        status, ship = check_incident(inc)
        if ship:
            inc.shipment = ship
            inc.shipment_sn = ship.shipment_sn
        inc.save()
        msg = f"已记录 #{inc.pk}: {c.name} {inc.get_kind_display()} {occurred}"
        if ship:
            msg += f";关联发货单 {ship.shipment_sn}({ship.logistics_provider_name})"
        if status.startswith("物流商不一致"):
            msg += f";⚠ {status}"
        self.stdout.write(self.style.SUCCESS(msg))
