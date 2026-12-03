from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing.models import Product
from jiansu_logistics.products.models import Aux, Customs, Listing


class Command(BaseCommand):
    help = "看一个 SKU 的商品库全貌"

    def add_arguments(self, parser):
        parser.add_argument("--sku", required=True)

    def handle(self, *args, sku: str, **opts):
        p = Product.objects.filter(sku=sku).first()
        if not p:
            raise CommandError(f"产品库没有 SKU {sku}(先 sync_master --only products)")
        self.stdout.write(f"{p.sku} | {p.product_name} | {p.brand_name} | 采购价 {p.cg_price}")
        self.stdout.write(f"  净重 {p.net_g}g 毛重 {p.gross_g}g 箱规 "
                          f"{p.box_l}×{p.box_w}×{p.box_h}cm {p.box_weight}kg ×{p.box_pcs}")
        for l in Listing.objects.filter(sku=sku):
            self.stdout.write(f"  msku {l.msku} fnsku {l.fnsku} 店铺 {l.shop_name}")
        for a in Aux.objects.filter(sku=sku):
            self.stdout.write(f"  辅料 {a.aux_sku} {a.aux_name} ×{a.qty}")
        for c in Customs.objects.filter(sku=sku):
            flag = " [待核查]" if c.checked == "suspect" else ""
            self.stdout.write(f"  报关[{c.provider}/{c.country}] {c.name_cn} HS {c.hs_code} "
                              f"单价 {c.price} {c.currency} 来源 {c.src} {c.src_file}{flag}")
