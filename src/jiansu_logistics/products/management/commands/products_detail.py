from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing.models import Product
from jiansu_logistics.products.sync import enrich_products


class Command(BaseCommand):
    help = "补商品细节:领星 batchGetProductInfo → 净重/毛重/箱规/描述/辅料"

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="补全部本地产品")
        parser.add_argument("--skus", default="", help="指定 SKU,逗号分隔")

    def handle(self, *args, all: bool, skus: str, **opts):
        if skus:
            wanted = [s.strip() for s in skus.split(",") if s.strip()]
        elif all:
            wanted = list(Product.objects.values_list("sku", flat=True))
        else:
            raise CommandError("给 --all 或 --skus a,b")
        n, err = enrich_products(wanted)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"已更新 {n} 个产品详情(请求 {len(wanted)})"))
