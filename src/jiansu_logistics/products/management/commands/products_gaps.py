from django.core.management.base import BaseCommand
from django.db.models import Count

from jiansu_logistics.lingxing.models import Product
from jiansu_logistics.products.models import Aux, Customs, Listing, Unclaimed


class Command(BaseCommand):
    help = "商品库缺口:未认领 / 未挂报关 / 缺细节"

    def handle(self, *args, **opts):
        self.stdout.write(f"产品 {Product.objects.count()} / 映射 {Listing.objects.count()} / "
                          f"报关 {Customs.objects.count()} / 辅料 {Aux.objects.count()}")
        nosku = Listing.objects.filter(sku="").count()
        self.stdout.write(f"映射缺 SKU(未认领): {nosku}")
        bare = Product.objects.filter(net_g__isnull=True).count()
        self.stdout.write(f"产品缺净重(跑 products_detail): {bare}")
        orphans = Customs.objects.filter(sku="").count()
        self.stdout.write(f"报关行没挂 SKU: {orphans}")
        vat_gaps = Unclaimed.objects.filter(key__startswith="vat:").count()
        self.stdout.write(f"VAT/EORI 待运营补充: {vat_gaps}(补后 shop_tax 自动清提醒)")
        suspect = Customs.objects.filter(checked="suspect").count()
        self.stdout.write(f"报关行待人工核查(兜底推测): {suspect}")
        for r in Unclaimed.objects.order_by("-created_at")[:10]:
            self.stdout.write(f"  待认领 {r.key} | {r.reason} | {r.detail[:60]}")
