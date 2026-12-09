"""追踪码全自动回填:扫描近 14 天「待追踪/待发货」计划,逐计划拉货代码写领星。

- 只处理有逐箱码的 FBA;没码/未下单/会话失败只记录,不中断其它计划
- 写库确认闸自动带本次计划号(全自动模式)
- 单计划失败不影响其它;结果落 AuditLog(track.auto)
"""
import io

from django.core.management import call_command
from django.core.management.base import BaseCommand

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.lingxing.status import TRACK_STAGES, plan_stages


class Command(BaseCommand):
    help = "全自动追踪码回填:待追踪计划逐个拉货代码并写回领星"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="只查不写")
        parser.add_argument("--days", type=int, default=14)

    def handle(self, *args, dry_run: bool, days: int, **opts):
        plans = [r["plan"] for r in plan_stages(50, days=days)
                 if r["stage"] in TRACK_STAGES]
        if not plans:
            self.stdout.write("没有待追踪计划")
            return
        ok, failed = [], []
        for plan in plans:
            buf = io.StringIO()
            try:
                call_command("pipeline_track", plan=plan,
                             write=not dry_run,
                             confirm="" if dry_run else plan,
                             stdout=buf, stderr=buf)
                out = buf.getvalue().strip()
                if not dry_run:
                    wrote = out.count("已回填;")
                    log_action("track.auto", target=plan,
                               detail=out[-400:],
                               after={"ok": True, "wrote": wrote}, actor="cli")
                ok.append(plan)
                self.stdout.write(self.style.SUCCESS(f"{plan}: 完成"))
                if out:
                    self.stdout.write(out)
            except Exception as e:  # noqa: BLE001 —— 单计划失败不影响其它计划
                failed.append((plan, str(e)))
                if not dry_run:
                    log_action("track.auto", target=plan,
                               detail=f"{e.__class__.__name__}: {e}"[:400],
                               after={"ok": False}, actor="cli")
                self.stdout.write(self.style.WARNING(f"{plan}: 跳过 — {e}"))
        self.stdout.write(
            f"追踪自动回填{'试跑' if dry_run else '完成'}: {len(ok)} 成功,"
            f"{len(failed)} 跳过")
