"""第⑨步全自动:待下单计划自动生成发货单(spec → 库存预检 → 创建)。

- 只处理阶段「待下单/待同步」(已确认分仓、有 FBA、本地还没有发货单)
- 缺货/缺行/模板问题只跳过该计划并记审计,不影响其它计划
- 默认 dry-run;autosync 传 dry_run=False 才真正建单
"""
import io
import json
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.lingxing.status import plan_stages

SPEC_DIR = Path(settings.BASE_DIR) / "data" / "sp_specs"


class Command(BaseCommand):
    help = "全自动生成待下单计划的发货单(默认 dry-run)"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="只生成 spec+预检")
        parser.add_argument("--days", type=int, default=14)

    def handle(self, *args, dry_run: bool, days: int, **opts):
        plans = [r["plan"] for r in plan_stages(50, days=days)
                 if r["stage"] == "待下单/待同步"]
        if not plans:
            self.stdout.write("没有待建发货单的计划")
            return
        ok, failed = [], []
        for plan in plans:
            buf = io.StringIO()
            try:
                call_command("sp_prepare", plan=plan, stdout=buf, stderr=buf)
                spec = SPEC_DIR / f"{plan}.json"
                payload = json.loads(spec.read_text(encoding="utf-8"))
                fbas = sorted({r["shipment_id"] for r in payload.get("list") or []
                               if r.get("shipment_id")})
                if not fbas:
                    raise ValueError("spec 没有 FBA 行")
                call_command("sp_precheck", spec=str(spec), stdout=buf, stderr=buf)
                if dry_run:
                    self.stdout.write(f"{plan}: 可建单 {len(fbas)} 个 FBA(试跑)")
                    continue
                call_command("sp_create", spec=str(spec),
                             confirm=",".join(fbas), stdout=buf, stderr=buf)
                log_action("sp.auto", target=plan,
                           detail=buf.getvalue().strip()[-400:],
                           after={"ok": True, "fbas": fbas}, actor="cli")
                ok.append(plan)
                self.stdout.write(self.style.SUCCESS(f"{plan}: 发货单已建"))
            except Exception as e:  # noqa: BLE001 —— 单计划失败不影响其它
                failed.append((plan, str(e)))
                if not dry_run:
                    log_action("sp.auto", target=plan,
                               detail=f"{e.__class__.__name__}: {e}"[:400],
                               after={"ok": False}, actor="cli")
                self.stdout.write(self.style.WARNING(f"{plan}: 跳过 — {e}"))
        if not dry_run:
            self.stdout.write(f"发货单自动生成完成: {len(ok)} 成功,{len(failed)} 跳过")
