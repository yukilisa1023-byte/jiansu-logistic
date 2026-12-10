"""删除建错的发货单(待配货/待审批/待发货可删,已发货不行)。

只删不发货,不需要库存回退。确认闸:--confirm 原样列出全部单号。
"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops


class Command(BaseCommand):
    help = "按发货单号删除(仅待配货/待审批/待发货)。必须 --confirm <单号>"

    def add_arguments(self, parser):
        parser.add_argument("--sn", required=True, help="发货单号,逗号分隔")
        parser.add_argument("--confirm", default="", help="确认闸:原样列全部单号")

    def handle(self, *args, sn: str, confirm: str, **opts):
        sns = [s.strip() for s in sn.split(",") if s.strip()]
        if not sns:
            raise CommandError("--sn 为空")
        err = sp_ops.require_confirm(confirm, set(sns))
        if err:
            raise CommandError(err)
        data, err = sp_ops.delete_send_orders(sns)
        if err:
            raise CommandError(f"删除失败: {err}(写接口不自动重试,先核实状态)")
        self.stdout.write(self.style.SUCCESS(f"已删除: {', '.join(sns)}"))
        if data:
            self.stdout.write(f"领星返回: {data}")
