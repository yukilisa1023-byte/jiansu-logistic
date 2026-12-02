from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops


DETAIL = "/erp/sc/routing/storage/shipment/getInboundShipmentListMwsDetail"


class Command(BaseCommand):
    help = "发货并扣减库存。必须 --confirm <发货单号,列全>;只发 status=0"

    def add_arguments(self, parser):
        parser.add_argument("--sn", required=True, help="发货单号,逗号分隔可多张")
        parser.add_argument("--confirm", default="", help="确认闸:原样列全发货单号")

    def handle(self, *args, sn: str, confirm: str, **opts):
        from jiansu_logistics.lingxing import client
        ready = []
        for sno in [s.strip() for s in sn.split(",") if s.strip()]:
            detail, err = client.call(DETAIL, {"shipment_sn": sno})
            if err:
                raise CommandError(f"{sno} 读发货单失败: {err}")
            if detail.get("status") != 0:
                self.stdout.write(self.style.WARNING(
                    f"{sno} 状态={detail.get('status_name') or detail.get('status')},"
                    "不是待发货,跳过"))
                continue
            ready.append(sno)
        if not ready:
            self.stdout.write(self.style.WARNING("没有可发货的单"))
            return
        err = sp_ops.require_confirm(confirm, set(ready))
        if err:
            raise CommandError(err)
        data, err = sp_ops.send_goods(ready)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"已发货 {ready};返回 {data}"))
