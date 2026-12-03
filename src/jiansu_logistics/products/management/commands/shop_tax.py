"""店铺税号档案:店铺 × 国家 → VAT/EORI(自税递延按店铺绑定)。

不带参数 = 列出全部;给了 --country 且带税号字段 = 新增/更新。
也可以在 /admin/products/shoptax/ 维护。
"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.lingxing.models import Seller
from jiansu_logistics.products.models import ShopTax

FIELDS = ("vat", "eori", "reg_company", "reg_addr", "shop_link", "note")


class Command(BaseCommand):
    help = "店铺税号档案:列/增/改(VAT/EORI 按发货店铺×国家)"

    def add_arguments(self, parser):
        parser.add_argument("--sid", type=int, default=None, help="店铺 sid")
        parser.add_argument("--shop-name", default="", help="店铺名(无 sid 时用)")
        parser.add_argument("--country", default="", help="国家码 DE/FR/GB…")
        for f in FIELDS:
            parser.add_argument(f"--{f.replace('_', '-')}", default="", help=f)
        parser.add_argument("--list", action="store_true", help="只列出")

    def handle(self, *args, sid, shop_name, country, list: bool, **opts):
        ctry = (country or "").upper().strip()
        values = {f: (opts.get(f) or "").strip() for f in FIELDS}
        has_values = any(values.values())
        if list or not (has_values or sid or shop_name):
            return self._show(sid, shop_name, ctry)
        if not ctry:
            raise CommandError("给 --country(如 FR / GB / DE)")
        if not (sid or shop_name):
            raise CommandError("给 --sid 或 --shop-name")

        if sid and not shop_name:
            shop_name = Seller.objects.filter(sid=sid).values_list("name", flat=True).first() or ""

        row = None
        if sid:
            row = ShopTax.objects.filter(sid=sid, country=ctry).first()
        if row is None and shop_name:
            row = ShopTax.objects.filter(shop_name=shop_name, country=ctry).first()
        changed = {k: v for k, v in values.items() if v}   # 只改给了值的字段
        if row:
            before = {k: getattr(row, k) for k in FIELDS}
            for k, v in changed.items():
                setattr(row, k, v)
            if sid and not row.sid:
                row.sid = sid
            row.save()
            log_action("shop_tax.update", target=f"{row.sid}/{row.country}",
                       detail=row.shop_name,
                       before=before, after={k: getattr(row, k) for k in FIELDS})
            self.stdout.write(self.style.SUCCESS(f"已更新 {row}"))
        else:
            row = ShopTax.objects.create(sid=sid, shop_name=shop_name,
                                         country=ctry, **changed)
            log_action("shop_tax.create", target=f"{row.sid}/{row.country}",
                       detail=row.shop_name,
                       after={k: getattr(row, k) for k in FIELDS})
            self.stdout.write(self.style.SUCCESS(f"已新增 {row}"))
        from jiansu_logistics.products.tax_ids import clear_missing
        clear_missing(row.sid, row.shop_name, row.country)
        if row.vat and row.eori:
            self.stdout.write("VAT/EORI 已齐,相关待补充提醒已清")

    def _show(self, sid, shop_name, country):
        qs = ShopTax.objects.all().order_by("country", "shop_name")
        if sid:
            qs = qs.filter(sid=sid)
        if shop_name:
            qs = qs.filter(shop_name__contains=shop_name)
        if country:
            qs = qs.filter(country=country)
        if not qs.exists():
            self.stdout.write("没有店铺税号记录")
            return
        for r in qs:
            self.stdout.write(f"{r.country} sid={r.sid or '-'} {r.shop_name or '-'} "
                              f"VAT={r.vat or '-'} EORI={r.eori or '-'} "
                              f"公司={r.reg_company or '-'}")
