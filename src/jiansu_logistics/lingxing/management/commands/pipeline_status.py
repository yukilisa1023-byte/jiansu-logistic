from django.core.management.base import BaseCommand

from jiansu_logistics.lingxing.status import plan_stages


class Command(BaseCommand):
    help = "最近计划的管线阶段(本地数据,不打接口)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=30)

    def handle(self, *args, limit: int, **opts):
        rows = plan_stages(limit)
        if not rows:
            self.stdout.write("没有计划")
            return
        self.stdout.write(f"{'计划':<12} {'国家':<6} {'阶段':<10} {'异常':<18} 下一步")
        for r in rows:
            self.stdout.write(
                f"{r['plan']:<12} {r['nation'] or '-':<6} {r['stage']:<10} "
                f"{r.get('issues') or '-':<18} {r['next']}")
