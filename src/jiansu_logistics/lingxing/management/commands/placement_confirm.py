from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import placement_ops, sp_ops


class Command(BaseCommand):
    help = "第③步:确认分仓方案(写)。必须 --confirm <计划号>,并且人已核对目标仓"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")
        parser.add_argument("--option", required=True, help="placementOptionId")
        parser.add_argument("--ships", required=True, help="该方案的货件id,逗号分隔")
        parser.add_argument("--confirm", default="", help="确认闸:原样输计划号")

    def handle(self, *args, plan: str, option: str, ships: str, confirm: str, **opts):
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        shipment_ids = [s.strip() for s in ships.split(",") if s.strip()]
        result, err = placement_ops.confirm_placement(plan, option, shipment_ids)
        if err:
            raise CommandError(err)
        note = result.get("note") or ""
        self.stdout.write(self.style.SUCCESS(f"分仓已确认 {plan} {note}"))
