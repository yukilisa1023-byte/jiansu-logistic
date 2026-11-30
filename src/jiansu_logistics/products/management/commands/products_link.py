from django.core.management.base import BaseCommand

from jiansu_logistics.products.sync import link_listings


class Command(BaseCommand):
    help = "计划明细 → MSKU 映射表;换不出 SKU 的进待认领"

    def handle(self, *args, **opts):
        stats = link_listings()
        self.stdout.write(self.style.SUCCESS(
            f"映射 {stats['listing']} 条,新增待认领 {stats['unclaimed']} 条"))
