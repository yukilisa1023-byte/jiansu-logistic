"""第⓪步 物流预览:按 国家/重量/时效要求/品类 从报价库挑最合适渠道报运营。

输入(填):
  --country DE --weight 50 --days 30 [--mode air] [--product 耳塞]
  [--tax 包税|自税递延] [--sku 领星SKU] [--top 5]

输出:满足时效的渠道按「该重量预估运费」低到高排名,附物流商信用级与报关行提示。
只读,不写领星、不写库。欧洲白名单内。
"""
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.carriers.models import Carrier
from jiansu_logistics.carriers.services import name_variants, trust_score
from jiansu_logistics.lingxing.models import Shipment
from jiansu_logistics.quotes.analysis import candidates, tax_of
from jiansu_logistics.quotes.raw_common import EUROPE_CODES

MODES = {"air": "空运", "sea": "海运", "rail": "铁路", "truck": "卡航",
         "express": "快递", "other": "其他"}


def _credit(carrier: Carrier) -> tuple[float, str]:
    q = None
    from django.db.models import Q
    q = Q()
    for v in name_variants(carrier):
        q |= Q(logistics_provider_name__contains=v)
    ships = Shipment.objects.filter(q).count() if q else 0
    inc = carrier.incidents
    return trust_score(ships,
                       inc.filter(kind="lost").count(),
                       inc.filter(kind="delayed").count(),
                       inc.filter(claim_status="rejected").count(),
                       inc.filter(kind="lost", claim_status="none").count())


class Command(BaseCommand):
    help = "物流预览:国家+重量+时效要求 → 最合适渠道(只读)"

    def add_arguments(self, parser):
        parser.add_argument("--country", required=True, help="国家码(DE/FR/GB/ES…)")
        parser.add_argument("--weight", required=True, type=float, help="货物总重 kg")
        parser.add_argument("--days", type=int, default=0, help="时效要求:最晚天数(不填=不限)")
        parser.add_argument("--mode", default="", choices=["", *MODES],
                            help="运输方式偏好;不填=全方式比较")
        parser.add_argument("--product", default="", help="品类/产品关键词(报价表产品页)")
        parser.add_argument("--tax", default="", help="税制偏好: 包税 / 自税递延")
        parser.add_argument("--top", type=int, default=5, help="展示前 N 个渠道")

    def handle(self, *args, country: str, weight: float, days: int, mode: str,
               product: str, tax: str, top: int, **opts):
        ctry = country.upper()
        if ctry not in EUROPE_CODES:
            raise CommandError(f"{ctry} 不在欧洲业务范围(只做欧洲)")
        if weight <= 0:
            raise CommandError("--weight 必须大于 0")
        rows = candidates(ctry, weight, mode=mode, product=product, top=500)
        if not rows:
            raise CommandError(f"{ctry} {weight}KG 没有匹配报价;先导入报价表或换国家/方式")
        need_tax = "递延" in tax or "自税" in tax

        picked, slowest, unknown = [], None, 0
        best_by_channel: dict[tuple, dict] = {}
        for q in rows:
            qtax = tax_of(q.channel)
            if tax:
                if need_tax and qtax != "自税/递延":
                    continue
                if not need_tax and qtax != "包税":
                    continue
            if days:
                if q.transit_max is None:
                    unknown += 1
                    continue  # 时效未知的不算满足"≤N天"
                if q.transit_max > days:
                    slowest = q if slowest is None else slowest
                    continue
            price = Decimal(str(q.price or 0))
            freight = price * Decimal(str(weight))
            if q.min_charge:
                freight = max(freight, Decimal(str(q.min_charge)))
            carrier = q.carrier
            score, grade = _credit(carrier)
            ch_key = (carrier.name, q.channel_original or q.channel, q.mode)
            item = {
                "carrier": carrier.name, "channel": q.channel_original or q.channel,
                "mode": MODES.get(q.mode, q.mode), "tax": qtax or "未标注",
                "transit": (f"{q.transit_min}-{q.transit_max}天"
                            if q.transit_min is not None else "未知"),
                "price": price, "freight": freight, "grade": grade, "score": score,
            }
            old_item = best_by_channel.get(ch_key)
            if old_item is None or item["freight"] < old_item["freight"]:
                best_by_channel[ch_key] = item
        picked = list(best_by_channel.values())
        if not picked:
            hint = ""
            if slowest is not None:
                hint = (f";已知最快的是 {slowest.carrier.name} "
                        f"{slowest.transit_min}-{slowest.transit_max}天,超 {days} 天要求")
            if unknown:
                hint += f";另有 {unknown} 条渠道时效未标注,未计入"
            raise CommandError(f"没有渠道同时满足 时效≤{days}天/税制={tax or '不限'}"
                               f"{hint}")
        picked.sort(key=lambda x: (x["freight"], x["score"] * -1))
        self.stdout.write(self.style.SUCCESS(
            f"{ctry} {weight:g}KG 时效≤{days or '不限'}天 税制={tax or '不限'} "
            f"方式={MODES.get(mode, '全部')} 品类={product or '全部'}"))
        self.stdout.write(f"{'#':<3}{'物流商':<10}{'渠道':<34}{'方式':<5}{'税制':<10}"
                          f"{'时效':<10}{'元/KG':>8}{'预估运费':>10}{'信用':>5}")
        for i, r in enumerate(picked[:max(1, top)], 1):
            self.stdout.write(
                f"{i:<3}{r['carrier'][:9]:<10}{r['channel'][:33]:<34}{r['mode']:<5}"
                f"{r['tax']:<10}{r['transit']:<10}{float(r['price']):>8.2f}"
                f"{float(r['freight']):>10.2f}{r['grade']:>5}")
        best = picked[0]
        self.stdout.write(self.style.SUCCESS(
            f"\n建议:{best['carrier']} · {best['channel']}({best['tax']},{best['transit']}),"
            f"约 {float(best['freight']):.2f} 元/{weight:g}KG;下单前再核报关行与最新报价。"))
        self.stdout.write("提示:价格不含偏远/超材积/单票最低计费;实际以下单当日报价为准。")
