"""第⑩步全自动:已配货(status=0)的发货单逐计划发货。

安全前提(硬闸):
- 计划阶段必须是「待追踪/待发货」(发货单已存在且待发货)
- 货代实时查单必须通过:每票有运单、逐箱追踪码全齐;少一箱都不发
- 只发 status=0;待配货/已发货自然跳过

默认 dry-run;autosync 传 dry_run=False 才真正发货。
"""
import io
import re

from django.core.management import call_command
from django.core.management.base import BaseCommand

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.lingxing.models import Shipment
from jiansu_logistics.lingxing.status import plan_stages, tracking_done


def live_tracking_ok(plan: str, fbas: list[str]) -> bool:
    """货代实时查单:每票都有运单且逐箱码全齐,才算追踪完成。"""
    if not fbas:
        return False
    from jiansu_logistics.lingxing.tracking_pull import pull_plan
    pulled = pull_plan(plan, fbas)
    if not pulled:
        return False
    for fba in fbas:
        info = pulled.get(fba) or {}
        if info.get("error"):
            return False
        pairs = info.get("pairs") or {}
        total = int(info.get("n_boxes") or 0)
        if total <= 0 or len(pairs) < total:
            return False
    return True


def sns_for_fbas(fbas: list[str]) -> list[str]:
    """本地发货单里 status=0 且属于这些 FBA 的单号(去重保序)。"""
    pats = [re.compile(r"(?<![A-Z0-9])" + re.escape(f) + r"(?![A-Z0-9])")
            for f in fbas if f]
    sns = []
    for s in Shipment.objects.filter(status=0, is_delete=False).order_by("lingxing_created_at"):
        text = str(s.raw_json or "")
        if any(p.search(text) for p in pats) and s.shipment_sn not in sns:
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
            fbas = [x for x in (r.get("fba") or "").split(",") if x]
            # 只认货代实时查单:每票运单在、逐箱码全齐才发,不信历史审计(可能只回填了部分箱)
            if not live_tracking_ok(plan, fbas):
                skipped.append((plan, "追踪未完成或货代查不到(运单缺失/码不齐)"))
                continue
            sns = sns_for_fbas(fbas)
            if not sns:
                skipped.append((plan, "本地没有 status=0 发货单"))
                continue
            from jiansu_logistics.lingxing import sp_ops
            ready, bad, rerr = sp_ops.ready_shipment_nos(sns)
            if rerr:
                skipped.append((plan, rerr))
                continue
            if not ready:
                skipped.append((plan, "实时状态已不是待发货:" + ";".join(bad)))
                continue
            sns = ready
            buf = io.StringIO()
            sn = ",".join(sns)
            try:
                call_command("pipeline_send", sn=sn, write=not dry_run,
                             confirm=sn if not dry_run else "",
                             stdout=buf, stderr=buf)
                if dry_run:
                    self.stdout.write(f"{plan}: 可发 {sn}(试跑)")
                    continue
                from jiansu_logistics.lingxing import sp_ops
                state, still = sp_ops.verify_shipped(sns)
                log_action("ship.auto", target=plan,
                           detail=buf.getvalue().strip()[-400:],
                           after={"ok": True, "sns": sns, "state": state,
                                  "pending": still}, actor="cli")
                ok.append((plan, sns))
                self.stdout.write(self.style.SUCCESS(f"{plan}: 已发货 {sn} 回读={state}"))
                if still:
                    self.stdout.write(self.style.WARNING(
                        f"{plan}: 回读仍未变成已发货 {','.join(still)}(可能延迟)"))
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
