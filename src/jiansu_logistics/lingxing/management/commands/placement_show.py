from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import placement_ops


class Command(BaseCommand):
    help = "第③步:查看分仓方案(只读)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")

    def handle(self, *args, plan: str, **opts):
        view, err = placement_ops.placement_options(plan)
        if err:
            raise CommandError(err)
        if not view["options"]:
            self.stdout.write("没有分仓方案 —— 先 placement_generate,并且确认装箱已保存")
            return
        for o in view["options"]:
            self.stdout.write(f"方案 {o['id']} [{o['status']}] 费用 {o['fee']} 过期 {o['expire']}")
            for s in o["shipments"]:
                self.stdout.write(f"  仓 {s['wh']} {s['city']} {s['postal']} "
                                  f"{s['name']} | {', '.join(s['items'])}")
