"""第⑩步全自动:已配货(status=0)的发货单逐计划发货。

安全前提(硬闸):
- 计划阶段必须是「待追踪/待发货」(发货单已存在且待发货)
- 该计划必须有成功的追踪回填记录(track.auto 写入数>0 或页面 track.upload 条数>0),
  追踪没回填过的计划一律不发——避免货代码还没落库就扣库存发货
- 只发 status=0;待配货/已发货自然跳过

默认 dry-run;autosync 传 dry_run=False 才真正发货。
"""
import io

from django.core.management import call_command
from django.core.management.base import BaseCommand

from jiansu_logistics.audit.models import AuditLog, log_action
from jiansu_logistics.lingxing.models import Shipment
from jiansu_logistics.lingxing.status import plan_stages


def tracking_done(plan: str) -> bool:
    """本计划有成功追踪回填记录。"""
    qs = AuditLog.objects.filter(
        target=plan, action__in=("track.auto", "track.upload")).order_by("-created_at")[:5]
    for row in qs:
        after = row.after or {}
        if not after.get("ok", True):
            continue
        if row.action == "track.upload" and int(after.get("pairs") or 0) > 0:
            return True
        if row.action == "track.auto" and int(after.get("wrote") or 0) > 0:
            return True
    return False


def sns_for_fbas(fbas: list[str]) -> list[str]:
    """本地发货单里 status=0 且属于这些 FBA 的单号(去重保序)。"""
    sns = []
    for s in Shipment.objects.filter(status=0, is_delete=False).order_by("lingxing_created_at"):
        text = str(s.raw_json or "")
        if any(fba in text for fba in fbas) and s.shipment_sn not in sns:
            sns.append(s.shipment_sn)
    return sns


class Command(BaseCommand):
    help = "全自动发货已配货计划(默认 dry-run;追踪未回填不发)"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="只核对不发货")
        parser.add_argument("--days", type=int, default=14)

    def handle(self, *args, dry_run: bool, days: int, **opts):
        plans = [r for r in plan_stages(50, days=days)
                 if r["stage"] == "待追踪/待发货"]
        if not plans:
            self.stdout.write("没有待发货计划")
            return
        ok, skipped = [], []
        for r in plans:
            plan = r["plan"]
            if not tracking_done(plan):
                skipped.append((plan, "追踪未回填,先等 track_auto"))
                continue
            fbas = [x for x in (r.get("fba") or "").split(",") if x]
            sns = sns_for_fbas(fbas)
            if not sns:
                skipped.append((plan, "本地没有 status=0 发货单"))
                continue
            buf = io.StringIO()
            sn = ",".join(sns)
            try:
                call_command("pipeline_send", sn=sn, write=not dry_run,
                             confirm=sn if not dry_run else "",
                             stdout=buf, stderr=buf)
                if dry_run:
                    self.stdout.write(f"{plan}: 可发 {sn}(试跑)")
                    continue
                log_action("ship.auto", target=plan,
                           detail=buf.getvalue().strip()[-400:],
                           after={"ok": True, "sns": sns}, actor="cli")
                ok.append((plan, sns))
                self.stdout.write(self.style.SUCCESS(f"{plan}: 已发货 {sn}"))
            except Exception as e:  # noqa: BLE001 —— 单计划失败不影响其它
                skipped.append((plan, str(e)))
                if not dry_run:
                    log_action("ship.auto", target=plan,
                               detail=f"{e.__class__.__name__}: {e}"[:400],
                               after={"ok": False}, actor="cli")
                self.stdout.write(self.style.WARNING(f"{plan}: 跳过 — {e}"))
        for plan, why in skipped:
            self.stdout.write(f"{plan}: 跳过 — {why}")
        if not dry_run:
            self.stdout.write(f"自动发货完成: {len(ok)} 成功,{len(skipped)} 跳过")
