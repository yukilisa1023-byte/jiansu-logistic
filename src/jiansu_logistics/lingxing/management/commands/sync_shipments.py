from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import client
from jiansu_logistics.lingxing.sync import (
    is_prunable_shipment, prune_shipments, upsert_shipment,
)

LIST_PATH = "/erp/sc/routing/storage/shipment/getInboundShipmentList"


class Command(BaseCommand):
    help = "同步领星发货单(全量分页 upsert)"

    def add_arguments(self, parser):
        parser.add_argument("--page-size", type=int, default=100)
        parser.add_argument("--max-pages", type=int, default=200, help="安全上限,防死循环")
        parser.add_argument("--prune-days", type=int, default=7,
                            help="同步后删除早于 N 天的发货单,0=不清")

    def handle(self, *args, page_size: int, max_pages: int, prune_days: int, **opts):
        created = updated = skipped = offset = 0
        seen: set[int] = set()
        for _ in range(max_pages):
            data, err = client.call(LIST_PATH, {"offset": offset, "length": page_size, "time_type": 2})
            if err:
                raise CommandError(err)
            rows = (data or {}).get("list") or []
            total = int((data or {}).get("total") or 0)
            for row in rows:
                try:
                    seen.add(int(row["id"]))
                except (KeyError, TypeError, ValueError):
                    pass
                if prune_days and is_prunable_shipment(row, prune_days):
                    skipped += 1
                    continue
                _, is_new = upsert_shipment(row)
                created += is_new
                updated += not is_new
            offset += len(rows)
            self.stdout.write(f"已拉取 {offset}/{total}")
            if not rows or offset >= total:
                break
        else:
            raise CommandError(f"超过 {max_pages} 页仍未拉完,检查是否分页失效")

        # 全量拉完了:本地有、领星已不存在 = 下游删单,缓存跟着删
        # (留着的 status=-1 会让阶段一直卡「待配货」)
        from jiansu_logistics.lingxing.models import Shipment
        gone = 0
        if seen:
            stale = Shipment.objects.exclude(lingxing_id__in=seen)
            gone = stale.count()
            stale.delete()
        self.stdout.write(self.style.SUCCESS(
            f"完成: 新增 {created} 条,更新 {updated} 条,"
            f"跳过 {prune_days} 天前终态 {skipped} 条,"
            f"清理已删除单 {gone} 条"))
        if prune_days > 0:
            n = prune_shipments(prune_days)
            self.stdout.write(f"清理 {prune_days} 天前发货单: 删除 {n} 条")
