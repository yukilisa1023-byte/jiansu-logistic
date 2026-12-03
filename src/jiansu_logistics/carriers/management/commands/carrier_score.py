"""物流商人工评分:补录系统看不到的丢件/服务问题。

人工分只能把最终信用分压低(最终分=min(自动分,人工分)),不能抬高。
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.carriers.models import Carrier
from jiansu_logistics.carriers.services import carrier_for_name, name_variants, trust_score
from jiansu_logistics.lingxing.models import Shipment


class Command(BaseCommand):
    help = "物流商人工评分(0-100,只压低最终信用分);--clear 清除"

    def add_arguments(self, parser):
        parser.add_argument("--carrier", required=True)
        parser.add_argument("--score", type=int, default=None, help="0-100")
        parser.add_argument("--note", default="", help="为什么人工扣分(补录丢件等)")
        parser.add_argument("--clear", action="store_true", help="清除人工评分")
        parser.add_argument("--list", action="store_true", help="列出现有人工评分")

    def handle(self, *args, carrier, score, note, clear, list, **opts):
        if list:
            rows = Carrier.objects.exclude(manual_score=None).order_by("-manual_updated_at")
            if not rows:
                self.stdout.write("还没有人工评分")
                return
            for c in rows:
                self.stdout.write(f"{c.name}: {c.manual_score} | {c.manual_note} | "
                                  f"{c.manual_updated_at:%Y-%m-%d %H:%M}")
            return
        c = carrier_for_name(carrier)
        if not c:
            raise CommandError(f"物流商不存在: {carrier}(先 carrier_sync/建档案)")
        before = {"manual_score": c.manual_score, "manual_note": c.manual_note}
        if clear:
            c.manual_score = None
            c.manual_note = ""
            c.manual_updated_at = None
            c.save(update_fields=["manual_score", "manual_note", "manual_updated_at"])
            log_action("carrier_score.clear", target=c.name, before=before, after={})
            self.stdout.write(self.style.SUCCESS(f"已清除 {c.name} 人工评分"))
            return
        if score is None or not 0 <= score <= 100:
            raise CommandError("--score 必须是 0-100 的整数")
        c.manual_score = score
        c.manual_note = (note or "").strip()[:256]
        c.manual_updated_at = timezone.now()
        c.save(update_fields=["manual_score", "manual_note", "manual_updated_at"])
        log_action("carrier_score.set", target=c.name, detail=c.manual_note,
                   before=before,
                   after={"manual_score": c.manual_score, "manual_note": c.manual_note})

        q = Q()
        for v in name_variants(c):
            q |= Q(logistics_provider_name__contains=v)
        ships = Shipment.objects.filter(q).count()
        inc = c.incidents
        auto, _ = trust_score(ships, inc.filter(kind="lost").count(),
                              inc.filter(kind="delayed").count(),
                              inc.filter(claim_status="rejected").count(),
                              inc.filter(kind="lost", claim_status="none").count())
        final, grade = trust_score(
            ships, inc.filter(kind="lost").count(),
            inc.filter(kind="delayed").count(),
            inc.filter(claim_status="rejected").count(),
            inc.filter(kind="lost", claim_status="none").count(),
            manual_score=score)
        self.stdout.write(self.style.SUCCESS(
            f"{c.name} 人工分 {score};自动分 {auto} → 最终 {final}({grade})"
            + (f";{c.manual_note}" if c.manual_note else "")))
