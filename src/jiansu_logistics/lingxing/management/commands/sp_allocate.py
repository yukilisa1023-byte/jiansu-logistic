"""分配库存:待配货 → 待发货(lockStock)。

自动化的后半段用;分配后发货前仍走四项硬闸(ready_shipment_nos)。
按先进先出锁数量,不指定批次(is_auto_batch=0)。默认 dry-run。
"""
import time

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.lingxing import client, sp_ops

LOCK = "/erp/sc/routing/storage/shipment/lockStock"


class Command(BaseCommand):
    help = "发货单分配库存(待配货→待发货)。默认 dry-run"

    def add_arguments(self, parser):
        parser.add_argument("--sn", required=True, help="发货单号,逗号分隔")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="写库时原样列全单号")

    def handle(self, *args, sn: str, write: bool, confirm: str, **opts):
        sns = [x.strip() for x in sn.replace("，", ",").split(",") if x.strip()]
        if not sns:
            raise CommandError("--sn 为空")
        for s in sns:
            d, err = client.call(sp_ops.DETAIL, {"shipment_sn": s})
            if err:
                raise CommandError(f"{s} 读发货单失败: {err}")
            print_state = (d or {}).get("status_name")
            self.stdout.write(f"{s} {print_state}")
            if (d or {}).get("status") != -1:
                raise CommandError(f"{s} 不是待配货,不能分配库存")
        if not write:
            self.stdout.write(self.style.WARNING(
                "dry-run。写入加 --write --confirm " + ",".join(sns)))
            return
        exp = {x.strip() for x in confirm.replace("，", ",").split(",") if x.strip()}
        if exp != set(sns):
            raise CommandError("--confirm 必须与目标单号完全一致: " + ",".join(sns))

        data, err = client.call(LOCK, {"shipment_nos": sns, "is_auto_batch": 0})
        if err:
            raise CommandError(f"分配库存失败: {err}")
        for s in sns:
            ok = False
            for _ in range(15):
                d, derr = client.call(sp_ops.DETAIL, {"shipment_sn": s})
                if not derr and (d or {}).get("status") == 0:
                    ok = True
                    break
                time.sleep(2)
            if not ok:
                raise CommandError(f"{s} 分配后 30s 内没变成待发货")
            log_action("sp.allocate", target=s, detail="分配库存 → 待发货",
                       actor="cli")
            self.stdout.write(self.style.SUCCESS(f"{s} 已分配 → 待发货"))
