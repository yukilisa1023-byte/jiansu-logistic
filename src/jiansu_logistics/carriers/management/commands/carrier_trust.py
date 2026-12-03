"""物流信任档案:物流商事故汇总(丢货/破损/延误/理赔)。

发货票数取领星 Shipment(按 logistics_provider_name 含物流商名匹配,
仅作参考分母;匹配不上就只报事故数)。
--demo: 无事故数据时插入几条 [DEMO] 样例;--demo-clear 删除全部 [DEMO] 行。
"""
from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import Count, Q, Sum

from jiansu_logistics.carriers.models import Carrier, CarrierIncident
from jiansu_logistics.carriers.services import name_variants, trust_score
from jiansu_logistics.lingxing.models import Shipment


def seed_demo() -> int:
    samples = [
        ("运达通", "lost", "YDT0910110960", "MEA-RFG-01GN", 2, "3.5kg 跑步灯少 2 件,货代已立案"),
        ("运达通", "delayed", "FBA15MF730FP", "", 0, "卡航超承诺时效 9 天,未赔"),
        ("欧克", "damaged", "SO26001241", "CHF-EAR-01GY2PR", 40, "外箱破损,内件挤压变形"),
    ]
    n = 0
    for carrier_name, kind, ref, sku, qty, desc in samples:
        carrier, _ = Carrier.objects.get_or_create(name=carrier_name)
        _, created = CarrierIncident.objects.get_or_create(
            carrier=carrier, kind=kind, reference=ref,
            defaults={"occurred_on": date.today(), "sku": sku, "qty": qty,
                      "description": "[DEMO] " + desc,
                      "claim_status": "filed" if kind == "lost" else "none"})
        n += created
    return n


class Command(BaseCommand):
    help = "物流商事故/信任汇总;--demo 插样例,--demo-clear 清样例"

    def add_arguments(self, parser):
        parser.add_argument("--demo", action="store_true")
        parser.add_argument("--demo-clear", action="store_true")

    def handle(self, *args, demo: bool, demo_clear: bool, **opts):
        if demo_clear:
            n = CarrierIncident.objects.filter(description__startswith="[DEMO]").delete()[0]
            self.stdout.write(f"已删 DEMO 事故 {n} 条")
            return
        if demo:
            self.stdout.write(f"插入 DEMO 事故 {seed_demo()} 条")
        rows = Carrier.objects.annotate(
            total=Count("incidents"),
            lost=Count("incidents", filter=Q(incidents__kind="lost")),
            damaged=Count("incidents", filter=Q(incidents__kind="damaged")),
            delayed=Count("incidents", filter=Q(incidents__kind="delayed")),
            rejected=Count("incidents", filter=Q(incidents__claim_status="rejected")),
            unclaimed=Count("incidents", filter=Q(incidents__kind="lost",
                                                 incidents__claim_status="none")),
            claim=Sum("incidents__claim_amount"),
        ).filter(total__gt=0).order_by("-lost", "-total")
        if not rows:
            self.stdout.write("暂无事故记录。--demo 可插样例。")
            return
        self.stdout.write(f"{'物流商':<10}{'发货票':>6}{'丢货':>5}{'破损':>5}{'延误':>5}"
                          f"{'丢货率':>8}{'拒赔':>5}{'人工':>6}{'信用分':>7}{'级':>3}{'理赔合计':>10}")
        for c in rows:
            q = Q()
            for v in name_variants(c):
                q |= Q(logistics_provider_name__contains=v)
            ships = Shipment.objects.filter(q).count()
            rate = f"{c.lost / ships:.1%}" if ships else "-"
            score, grade = trust_score(ships, c.lost, c.delayed, c.rejected, c.unclaimed,
                                       manual_score=c.manual_score)
            manual = f"{c.manual_score:>6}" if c.manual_score is not None else f"{'-':>6}"
            self.stdout.write(f"{c.name:<10}{ships:>6}{c.lost:>5}{c.damaged:>5}"
                              f"{c.delayed:>5}{rate:>8}{c.rejected:>5}{manual}"
                              f"{score:>7}{grade:>3}{float(c.claim or 0):>10.0f}")
