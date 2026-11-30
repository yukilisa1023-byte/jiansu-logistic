from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import delivery_ops


class Command(BaseCommand):
    help = "第③步后半:查看配送预约预览(只读;transport_list 每货件约 14s)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")

    def handle(self, *args, plan: str, **opts):
        view, err = delivery_ops.delivery_view(plan)
        if err:
            raise CommandError(err)
        if not view.get("ready"):
            self.stdout.write(view.get("reason") or "未就绪")
            return
        self.stdout.write(f"发货日 {view['ship_date']} 时效 {view['aging_days']} 天 "
                          f"预估送达 {view['est_arrival']} 渠道「{view['channel']}」")
        for s in view["shipments"]:
            self.stdout.write(f"货件 {s['shipment_id'][:10]}… 仓 {s['wh']} "
                              f"方式 {s['transport_mode']}({s['transport_mode_how']})")
            self.stdout.write(f"  承运选项 {len(s['spd'])} 个;时段 {len(s['windows'])} 档")
            self.stdout.write(f"  自动选: {s['auto_window']} —— {s['auto_reason']}")
            if s["error"]:
                self.stdout.write(self.style.ERROR(f"  错误: {s['error']}"))
