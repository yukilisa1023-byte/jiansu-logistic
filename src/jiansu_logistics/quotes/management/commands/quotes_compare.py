from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import Q

from jiansu_logistics.quotes.models import Quote


class Command(BaseCommand):
    help = "按国家+计费重查报价,从低到高列渠道"

    def add_arguments(self, parser):
        parser.add_argument("--country", required=True, help="国家码 DE/FR/GB/ES")
        parser.add_argument("--weight", required=True, type=float, help="计费重 kg")
        parser.add_argument("--mode", default="",
                            choices=["", *[c for c, _ in Quote.MODE_CHOICES]])
        parser.add_argument("--product", default="", help="产品/品类关键词(sheet 名)")
        parser.add_argument("--top", type=int, default=15)

    def handle(self, *args, country: str, weight: float, mode: str,
               product: str, top: int, **opts):
        w = Decimal(str(weight))
        qs = Quote.objects.filter(
            country=country.upper(), price__isnull=False, weight_min__lte=w,
        ).filter(Q(weight_max__isnull=True) | Q(weight_max__gte=w)).order_by("price")
        if mode:
            qs = qs.filter(mode=mode)
        if product:
            qs = qs.filter(product__icontains=product)
        rows = list(qs.select_related("carrier")[:max(1, top)])
        if not rows:
            self.stdout.write(self.style.WARNING("没有命中报价"))
            return
        self.stdout.write(f"{country.upper()} {w}kg 命中 {len(rows)} 条:")
        for q in rows:
            transit = (f"{q.transit_min}-{q.transit_max}天"
                       if q.transit_min else "-")
            self.stdout.write(
                f"  {q.price:>8} {q.currency}/kg | {q.carrier.name} | "
                f"{q.product or '-'} | {q.get_mode_display()} | {q.channel} | {transit}")
