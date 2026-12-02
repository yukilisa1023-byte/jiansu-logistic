"""回填事故 → 领星发货单 关联(按运单/FBA/计划号)。默认 dry-run。"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.carriers.models import CarrierIncident
from jiansu_logistics.carriers.services import check_incident


class Command(BaseCommand):
    help = "事故按运单/FBA 自动关联发货单:回填 FK + 报物流商不一致"

    def add_arguments(self, parser):
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的可关联条数,原样输入")

    def handle(self, *args, write: bool, confirm: str, **opts):
        todo = []
        for inc in CarrierIncident.objects.filter(shipment__isnull=True).exclude(reference=""):
            status, ship = check_incident(inc)
            if not ship:
                continue
            todo.append((inc, ship))
            tag = "[关联]" if status == "ok" else f"[!] {status}"
            self.stdout.write(f"{tag} {inc.carrier.name} {inc.reference} → "
                              f"{ship.shipment_sn} ({ship.logistics_provider_name})")
        if not write:
            self.stdout.write(f"\n可关联 {len(todo)} 条。写库: --write --confirm {len(todo)}")
            return
        if confirm != str(len(todo)):
            raise CommandError(f"--confirm 应原样输入可关联条数 {len(todo)},收到 {confirm!r}")
        for inc, ship in todo:
            CarrierIncident.objects.filter(pk=inc.pk).update(
                shipment=ship, shipment_sn=ship.shipment_sn)
        self.stdout.write(self.style.SUCCESS(f"已关联 {len(todo)} 条"))
