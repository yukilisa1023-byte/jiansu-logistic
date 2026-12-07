from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import placement_ops, sp_ops


class Command(BaseCommand):
    help = "刷仓库:作废STA→重建→装箱照搬→重新分仓→核对目标仓。必须 --confirm <批次号>"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--target-wh", default="", help="目标亚马逊仓代码(如 BER8),可空")
        parser.add_argument("--rounds", type=int, default=1, help="max rounds 1-10, stop when target wh matched")
        parser.add_argument("--confirm", default="", help="确认闸:原样输批次号(不可逆,会作废当前 STA)")

    def handle(self, *args, plan: str, target_wh: str, confirm: str, rounds: int = 1, **opts):
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        self.stdout.write("作废 + 重建 + 回填装箱 + 重新分仓中(可能 1-3 分钟)…")
        result, err = placement_ops.rebuild_placement(plan, target_wh=target_wh, rounds=rounds)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(
            f"新 STA: {result.get('inbound_plan_id')};{result.get('note') or ''}"))
        for m in result.get("matched_options") or []:
            self.stdout.write(f"  匹配方案 {m['id']} [{m['status']}]")
