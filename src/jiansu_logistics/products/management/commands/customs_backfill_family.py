"""按同产品线补报关信息:同 SKU 前缀(前两段,如 TEK-SKIG)的其他款已有
一致的 中文品名/HS/申报价 时,给缺失款补一条「继承」备案(checked=suspect)。

默认 dry-run;--apply 写入。同国家内同系列值互相矛盾就不补,不猜。
"""
from collections import defaultdict

from django.core.management.base import BaseCommand

from jiansu_logistics.lingxing.models import Product
from jiansu_logistics.products.models import Customs


def family_key(sku: str) -> str:
    parts = sku.upper().split("-")
    return "-".join(parts[:2]) if len(parts) >= 2 else parts[0]


class Command(BaseCommand):
    help = "按同产品线继承报关信息(默认 dry-run,加 --apply 写入,checked=suspect)"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="真正写入")

    def handle(self, *args, **opts):
        skus = {p.sku: p for p in Product.objects.exclude(sku="")}
        complete = defaultdict(dict)   # sku -> {country: (name, hs, price, currency)}
        for c in Customs.objects.exclude(sku=""):
            if c.name_cn and c.hs_code and c.price is not None:
                complete[c.sku][(c.country or "").upper()] = (
                    c.name_cn, c.hs_code, c.price, c.currency,
                    c.material, c.usage, c.brand, c.model, c.link)

        # 核心值(name/HS/价/币种)同国家必须一致;材质等属性取同系列唯一非空值
        ATTRS = ("material", "usage", "brand", "model", "link")
        fam_votes: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
        attr_votes: dict[str, dict[str, dict[str, set]]] = defaultdict(
            lambda: defaultdict(lambda: defaultdict(set)))
        for sku, by_c in complete.items():
            f = family_key(sku)
            for country, val in by_c.items():
                fam_votes[f][country].add(val[:4])
                for i, key in enumerate(ATTRS, start=4):
                    if val[i]:
                        attr_votes[f][country][key].add(val[i])

        todo, ambiguous, no_data, samples = [], [], [], []
        for sku in sorted(set(skus) - set(complete)):
            fam = family_key(sku)
            votes = fam_votes.get(fam) or {}
            rows = []
            for country, vals in votes.items():
                if len(vals) != 1:
                    ambiguous.append(f"{sku}/{country} 同系列值不一致")
                    continue
                attrs = {}
                for key, values in (attr_votes.get(fam, {}).get(country) or {}).items():
                    if len(values) == 1:
                        attrs[key] = next(iter(values))
                rows.append((country, *next(iter(vals)), attrs))
            if not rows:
                no_data.append(sku)
                continue
            todo.append((sku, rows))
            if len(samples) < 5:
                samples.append(f"{sku}: " + "; ".join(
                    f"{r[0] or '-'} {r[1]} HS {r[2]} {r[3]} {r[4]}" for r in rows))

        written = 0
        if opts["apply"]:
            for sku, rows in todo:
                for country, name, hs, price, currency, attrs in rows:
                    Customs.objects.update_or_create(
                        src_file="family:backfill", sku=sku, provider="",
                        country=country, line_key="",
                        defaults={"name_cn": name, "hs_code": hs, "price": price,
                                  "currency": currency, "src": "template",
                                  "checked": "suspect", **attrs,
                                  "raw_json": {"source": "family_backfill",
                                               "family": family_key(sku)}})
                    written += 1
        for s in samples:
            self.stdout.write(f"  {s}")
        self.stdout.write(
            f"可补 {len(todo)} 个 SKU / {sum(len(r) for _, r in todo)} 行;"
            f"同系列矛盾 {len(ambiguous)};无同系列数据 {len(no_data)}")
        if not opts["apply"]:
            self.stdout.write(self.style.WARNING(
                "dry-run;确认后加 --apply 写入(标记 checked=suspect 待核)"))
        else:
            self.stdout.write(self.style.SUCCESS(f"已写入 {written} 条继承备案"))
