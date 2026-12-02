"""清理非欧洲报价(业务只做欧洲;美/加/日/澳/墨等一律剔除)。默认 dry-run。"""
from collections import Counter

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.quotes.models import Quote
from jiansu_logistics.quotes.raw_common import EUROPE_CODES


class Command(BaseCommand):
    help = "删除非欧洲国家的报价行;--write --confirm <条数>"

    def add_arguments(self, parser):
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的可删条数,原样输入")

    def handle(self, *args, write: bool, confirm: str, **opts):
        bad = Quote.objects.exclude(country__in=EUROPE_CODES)
        cnt = Counter(bad.values_list("country", flat=True))
        n = bad.count()
        self.stdout.write("非欧洲报价:" + (", ".join(f"{k or '(空)'}×{v}" for k, v in sorted(cnt.items())) or "无"))
        if not write:
            self.stdout.write(f"可删 {n} 条。写库: --write --confirm {n}")
            return
        if confirm != str(n):
            raise CommandError(f"--confirm 应原样输入 {n},收到 {confirm!r}")
        bad.delete()
        self.stdout.write(self.style.SUCCESS(f"已删 {n} 条;剩余 {Quote.objects.count()}"))
