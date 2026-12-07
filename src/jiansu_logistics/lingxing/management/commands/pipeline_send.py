"""第⑩步:发货前核对实时状态,确认后发货并扣库存。

默认 dry-run;--write 必须 --confirm <发货单号>。只发 status=0(待发货)。
"""
from concurrent.futures import ThreadPoolExecutor

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import client, sp_ops

DETAIL = "/erp/sc/routing/storage/shipment/getInboundShipmentListMwsDetail"


class Command(BaseCommand):
    help = "发货(扣库存);默认 dry-run,只核对状态"

    def add_arguments(self, parser):
        parser.add_argument("--sn", required=True, help="发货单号,逗号分隔可多张")
        parser.add_argument("--write", action="store_true", help="真正发货")
        parser.add_argument("--confirm", default="", help="写库时原样输发货单号")

    def handle(self, *args, sn: str, write: bool, confirm: str, **opts):
        sns = [s.strip() for s in sn.split(",") if s.strip()]
        ready = []
        def read(sno):
            detail, err = client.call(DETAIL, {"shipment_sn": sno})
            return sno, detail, err
        results = []
        if sns:
            with ThreadPoolExecutor(max_workers=min(4, len(sns))) as pool:
                results = list(pool.map(read, sns))
        for sno, detail, err in results:
            if err:
                raise CommandError(f"{sno} 读发货单失败: {err}")
            status = detail.get("status")
            name = detail.get("status_name") or status
            if status != 0:
                self.stdout.write(self.style.WARNING(f"{sno} 状态={name},不是待发货,跳过"))
                continue
            ready.append(sno)
            self.stdout.write(f"{sno} 待发货 ✔")
        if not ready:
            self.stdout.write(self.style.WARNING("没有可发货的单"))
            return
        if not write:
            self.stdout.write(self.style.WARNING(
                f"dry-run。确认后发货: pipeline_send --sn {','.join(ready)} "
                f"--write --confirm <单号>"))
            return
        err = sp_ops.require_confirm(confirm, set(ready))
        if err:
            raise CommandError(err)
        data, err = sp_ops.send_goods(ready)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"已发货 {ready};返回 {data}"))
