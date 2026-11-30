from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops


class Command(BaseCommand):
    help = "发货并扣减库存。必须 --confirm <发货单号>"

    def add_arguments(self, parser):
        parser.add_argument("--sn", required=True, help="发货单号,逗号分隔可多张")
        parser.add_argument("--confirm", default="", help="确认闸:原样输发货单号")

    def handle(self, *args, sn: str, confirm: str, **opts):
        sns = [s.strip() for s in sn.split(",") if s.strip()]
        err = sp_ops.require_confirm(confirm, set(sns))
        if err:
            raise CommandError(err)
        data, err = sp_ops.send_goods(sns)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"发货成功: {sns};返回 {data}"))
