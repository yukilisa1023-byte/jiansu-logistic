from django.core.management.base import BaseCommand

from jiansu_logistics.quotes.analysis import candidates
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
        rows = list(candidates(country, weight, mode, product, top))
        if not rows:
            self.stdout.write(self.style.WARNING("没有命中报价"))
            return
        self.stdout.write(f"{country.upper()} {weight}kg 命中 {len(rows)} 条:")
        for q in rows:
            transit = (f"{q.transit_min}-{q.transit_max}天"
                       if q.transit_min else "-")
            self.stdout.write(
                f"  {q.price:>8} {q.currency}/kg | {q.carrier.name} | "
                f"{q.product or '-'} | {q.get_mode_display()} | "
                f"{q.channel_original or q.channel} | 领星:{q.channel} | {transit}")
