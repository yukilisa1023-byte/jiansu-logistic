"""计划异常巡检:本地规则 + (--online)分仓货件明细 vs 计划行 核对。

只读。--online 需要 SOCKS 隧道(领星开放接口)。
异常口径:
- 本地:混国家/多 STA/缺 FNSKU/缺 SKU 映射
- 在线:已确认分仓货件里的 MSKU 在计划行找不到(换物流商/待重建常见)、计划行 MSKU 没进任何货件
"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import placement_ops
from jiansu_logistics.lingxing.status import plan_stages
from jiansu_logistics.lingxing.util import is_accepted
from jiansu_logistics.lingxing.models import PlanItem


class Command(BaseCommand):
    help = "计划异常巡检:本地规则 + 在线货件/计划 MSKU 对账(只读)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=30)
        parser.add_argument("--plan", default="", help="只查一个批次")
        parser.add_argument("--online", action="store_true",
                            help="查已确认分仓货件明细对账(需 SOCKS 隧道)")

    def handle(self, *args, limit: int, plan: str, online: bool, **opts):
        rows = plan_stages(limit)
        if plan:
            rows = [r for r in rows if r["plan"] == plan]
            if not rows:
                rows = [{"plan": plan, "nation": "", "stage": "", "issues": "", "next": ""}]
        found = 0
        for r in rows:
            seq = r["plan"]
            issues = [x for x in (r.get("issues") or "").split(",") if x]
            if issues:
                found += 1
                self.stdout.write(f"[本地异常] {seq} {r.get('nation') or ''}: {', '.join(issues)}")
            if not online:
                continue
            view, err = placement_ops.placement_options(seq)
            if err:
                self.stdout.write(self.style.WARNING(f"[在线跳过] {seq}: {err}"))
                continue
            accepted = [o for o in (view or {}).get("options") or []
                        if is_accepted(o.get("status"))]
            if not accepted:
                continue
            plan_mskus = set(PlanItem.objects.filter(plan__seq=seq)
                             .exclude(msku="").values_list("msku", flat=True))
            box_mskus = {str(i.get("msku")) for o in accepted
                         for s in o.get("shipments") or []
                         for i in s.get("items_raw") or [] if i.get("msku")}
            extra = sorted(box_mskus - plan_mskus)
            missing = sorted(plan_mskus - box_mskus)
            if extra:
                found += 1
                self.stdout.write(self.style.ERROR(
                    f"[异常] {seq}: 货件里有、计划缺: {', '.join(extra)}"
                    "(计划可能换物流商/待重建)"))
            if missing:
                self.stdout.write(self.style.WARNING(
                    f"[提示] {seq}: 计划行未进已确认货件: {', '.join(missing)}"))
        if not found:
            self.stdout.write(self.style.SUCCESS("未发现异常"))
        else:
            self.stdout.write(f"共 {found} 条计划有异常(见上;在线核对需 --online)")
