from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import packing_ops, track_ops


class Command(BaseCommand):
    help = "第⑤步前置:按 FBA 号列箱子(boxId/尺寸重量/箱内 SKU/追踪号),用于逐箱配对与表单生成"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")
        parser.add_argument("--fba", required=True, help="FBA 货件号(shipmentConfirmationId)")

    def handle(self, *args, plan: str, fba: str, **opts):
        link, err = packing_ops.sta_link(plan)
        if err:
            raise CommandError(err)
        boxes, err = track_ops.fetch_boxes(link["sid"], fba)
        if err:
            raise CommandError(err)
        for b in boxes:
            items = ", ".join(f"{p['sku']}×{p['quantity']}" for p in b["products"])
            self.stdout.write(
                f"{b['box_id']} | {b['length']}×{b['width']}×{b['height']}cm "
                f"{b['weight']}kg | {items} | tracking={b['tracking'] or '(空)'}")
        if not boxes:
            self.stdout.write("没有箱子数据 —— 分仓/装箱还没完成?")
