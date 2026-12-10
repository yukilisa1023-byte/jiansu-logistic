from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops


DETAIL = "/erp/sc/routing/storage/shipment/getInboundShipmentListMwsDetail"


class Command(BaseCommand):
    help = "发货并扣减库存。必须 --confirm <发货单号,列全>;只发 status=0"

    def add_arguments(self, parser):
        parser.add_argument("--sn", required=True, help="发货单号,逗号分隔可多张")
        parser.add_argument("--confirm", default="", help="确认闸:原样列全发货单号")

    def handle(self, *args, sn: str, confirm: str, **opts):
        sns = [s.strip() for s in sn.replace("，", ",").split(",") if s.strip()]
        # 发货前四项硬闸:商品/辅料/装箱/物流,任一没齐不发
        ready, skipped, err = sp_ops.ready_shipment_nos(sns)
        if err:
            raise CommandError(err)
        for note in skipped:
            self.stdout.write(self.style.WARNING(note))
        if not ready:
            self.stdout.write(self.style.WARNING("没有四项齐全、可发货的单"))
            return
        err = sp_ops.require_confirm(confirm, set(ready))
        if err:
            raise CommandError(err)
        data, err = sp_ops.send_goods(ready)
        if err:
            raise CommandError(err)
        state, still = sp_ops.verify_shipped(ready)
        if still:
            raise CommandError(f"已提交发货,但回读仍未变成已发货: {still}")
        self.stdout.write(self.style.SUCCESS(
            f"已发货 {ready};状态回读 {state};返回 {data}"))
