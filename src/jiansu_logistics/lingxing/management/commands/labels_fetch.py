from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import labels_ops, placement_ops
from jiansu_logistics.lingxing.util import is_accepted


class Command(BaseCommand):
    help = "第④步:下载 FBA FBA标签 PDF(热敏 100×100)到 data/labels/<批次号>/"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--ships", default="",
                            help="货件id,逗号分隔;不给则用已确认分仓方案的全部货件")

    def handle(self, *args, plan: str, ships: str, **opts):
        ids = [s.strip() for s in ships.split(",") if s.strip()]
        if not ids:
            view, err = placement_ops.placement_options(plan)
            if err:
                raise CommandError(err)
            accepted = [o for o in view["options"] if is_accepted(o["status"])]
            if not accepted:
                raise CommandError("分仓还没确认,也没有 --ships —— 先确认分仓")
            ids = [s["shipment_id"] for s in accepted[0]["shipments"]]
        path, err = labels_ops.save_labels(plan, ids)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"FBA标签已存: {path}"))
