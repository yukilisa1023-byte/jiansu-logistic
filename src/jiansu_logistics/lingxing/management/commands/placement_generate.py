from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import placement_ops


class Command(BaseCommand):
    help = "第③步:生成/重新生成分仓方案(异步)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")

    def handle(self, *args, plan: str, **opts):
        self.stdout.write("生成中(异步,最多 300s)…")
        data, err = placement_ops.generate_placement(plan)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"方案已生成 {plan};用 placement_show 查看"))
