import json

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import delivery_ops, sp_ops


class Command(BaseCommand):
    help = "第③步后半:提交配送预约(写)。必须 --confirm <批次号>。未给 --selections 时用自动选中的时段"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--confirm", default="", help="确认闸:原样输批次号")
        parser.add_argument("--selections", default="",
                            help="可选 JSON 文件,覆盖自动选择;不给则全自动(自动时段+首个SPD+推断方式)")

    def handle(self, *args, plan: str, confirm: str, selections: str, **opts):
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        if selections:
            try:
                sels = json.loads(open(selections, encoding="utf-8").read())
            except (OSError, json.JSONDecodeError) as e:
                raise CommandError(f"读 selections 失败: {e}")
        else:
            view, err = delivery_ops.delivery_view(plan)
            if err:
                raise CommandError(err)
            if not view.get("ready"):
                raise CommandError(view.get("reason") or "未就绪")
            sels = []
            for s in view["shipments"]:
                w = next((x for x in s["windows"] if x["window_id"] == s["auto_window"]), None)
                if not w or not s["spd"]:
                    raise CommandError(
                        f"货件 {s['shipment_id'][:10]}… 无可用承运人或时段 —— "
                        "先到领星切换配送模式/承运人类型/发货日期或重新提交装箱信息,"
                        "再刷新配送页重试")
                sels.append({"shipment_id": s["shipment_id"], "window_id": w["window_id"],
                             "start": w["start"], "end": w["end"],
                             "option_id": s["spd"][0]["option_id"],
                             "transport_mode": s["transport_mode"],
                             "ship_date": view["ship_date"]})
        results = delivery_ops.delivery_commit(plan, sels)
        for r in results:
            if r.get("ok"):
                self.stdout.write(self.style.SUCCESS(f"{r['shipment_id'][:10]}… OK"))
            else:
                self.stdout.write(self.style.ERROR(
                    f"{r.get('shipment_id', '?')[:10]}… {r.get('step')}失败: {r.get('error')}"))
