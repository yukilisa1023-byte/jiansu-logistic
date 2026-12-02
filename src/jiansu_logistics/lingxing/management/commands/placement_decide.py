"""第③步 分仓确认前的「仓库不符」决策:

系统分仓可能没分到目标仓。此时两个选项:
  1) 刷仓库 —— 作废当前 STA 重建并重新分仓,再看是否分到目标仓
  2) 接受当前仓 —— 就用平台分到的仓,继续确认

默认只读给建议;`--write --confirm <批次号>` 才执行所选动作。
非交互环境必须用 `--choice 1|2` 指定;TTY 下会弹出 1/2 选择。
"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import placement_ops, sp_ops
from jiansu_logistics.lingxing.util import is_accepted

CHOICES = ["1", "2"]


def _current_whs(options: list[dict]) -> list[str]:
    out = []
    for o in options:
        for s in o.get("shipments") or []:
            wh = (s.get("wh") or "").upper()
            if wh and wh not in out:
                out.append(wh)
    return out


class Command(BaseCommand):
    help = "分仓不符目标仓时的决策:1=刷仓库 2=接受当前仓(默认只读)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--target-wh", required=True, help="目标亚马逊仓,如 BER8")
        parser.add_argument("--choice", default="", choices=["", *CHOICES],
                            help="1=刷仓库 2=接受当前仓;不填则交互选择(仅 TTY)")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="执行时原样输批次号")

    def _ask_choice(self) -> str:
        import sys
        if not sys.stdin.isatty():
            raise CommandError("非交互环境必须给 --choice 1(刷仓库) 或 --choice 2(接受当前仓)")
        self.stdout.write("目标仓没分到,选择:")
        self.stdout.write("  1) 刷仓库(作废 STA→重建→重新分仓,再看目标仓)")
        self.stdout.write("  2) 接受当前仓(继续确认现在分到的仓)")
        while True:
            raw = input("输入 1 或 2: ").strip()
            if raw in CHOICES:
                return raw
            self.stdout.write(self.style.WARNING("  只能输 1 或 2"))

    def handle(self, *args, plan: str, target_wh: str, choice: str, write: bool,
               confirm: str, **opts):
        target = target_wh.strip().upper()
        view, err = placement_ops.placement_options(plan)
        if err:
            raise CommandError(err)
        options = view.get("options") or []
        if not options:
            raise CommandError(f"{plan} 还没有分仓方案,先 placement_generate")
        matched = placement_ops.options_with_warehouse(options, target)
        if matched:
            opt = matched[0]
            ships = ",".join(str(s["shipment_id"]) for s in opt.get("shipments") or [])
            self.stdout.write(self.style.SUCCESS(
                f"目标仓 {target} 已在方案里(option {opt['id'][:8]}…)"))
            self.stdout.write(f"  确认: placement_confirm --plan {plan} "
                              f"--option {opt['id']} --ships {ships} --confirm {plan}")
            if not write:
                return
            err = sp_ops.require_confirm(confirm, {plan})
            if err:
                raise CommandError(err)
            result, err = placement_ops.confirm_placement(
                plan, opt["id"], [str(s["shipment_id"]) for s in opt.get("shipments") or []])
            if err:
                raise CommandError(err)
            self.stdout.write(self.style.SUCCESS(
                f"分仓已确认 {plan} {result.get('note') or ''}"))
            return

        cur = _current_whs(options)
        self.stdout.write(self.style.WARNING(
            f"目标仓 {target} 不在当前方案里;平台分到: {','.join(cur) or '(无)'}"))
        if not choice:
            choice = self._ask_choice()
        if choice == "1":
            if not write:
                self.stdout.write(
                    f"刷仓库(写操作): placement_decide --plan {plan} "
                    f"--target-wh {target} --choice 1 --write --confirm {plan}")
                return
            err = sp_ops.require_confirm(confirm, {plan})
            if err:
                raise CommandError(err)
            result, err = placement_ops.rebuild_placement(plan, target_wh=target)
            if err:
                raise CommandError(f"刷仓库失败: {err}")
            self.stdout.write(self.style.SUCCESS(
                f"已刷仓库并重新分仓:{result.get('note') or ''}"))
            view2, _ = placement_ops.placement_options(plan)
            options2 = (view2 or {}).get("options") or []
            new_whs = _current_whs(options2)
            hit = bool(placement_ops.options_with_warehouse(options2, target))
            self.stdout.write(("目标仓已命中:" if hit else "仍没分到目标仓:")
                              + ",".join(new_whs))
            return

        # choice == "2":接受当前仓 —— 选第一个非 ACCEPTED 已存在方案里货件最多的
        pending = [o for o in options if not is_accepted(o.get("status"))] or options
        opt = max(pending, key=lambda o: len(o.get("shipments") or []))
        ships = [str(s["shipment_id"]) for s in opt.get("shipments") or []]
        if not ships:
            raise CommandError("当前方案没有货件,不能确认")
        if not write:
            self.stdout.write(
                f"接受当前仓 {','.join(cur)}: placement_confirm --plan {plan} "
                f"--option {opt['id']} --ships {','.join(ships)} --confirm {plan}")
            return
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        result, err = placement_ops.confirm_placement(plan, opt["id"], ships)
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(
            f"已按当前仓确认 {plan}({','.join(cur)}): {result.get('note') or ''}"))
