"""计划异常巡检:本地规则 + (--online)分仓货件明细 vs 计划行 核对。

只读。--online 需要 SOCKS 隧道(领星开放接口)。
异常口径:
- 本地:混国家/多 STA/缺 FNSKU/缺 SKU 映射
- 在线:已确认分仓货件里的 MSKU 在计划行找不到(换物流商/待重建常见)、计划行 MSKU 没进任何货件
- --stale-days N:阶段停滞超 N 天;--notify 把清单推飞书群(定频跑做日报)
"""
import os
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Max
from django.utils import timezone

from jiansu_logistics.lingxing import placement_ops
from jiansu_logistics.lingxing.models import PlanItem, Shipment, ShipmentPlan
from jiansu_logistics.lingxing.status import plan_stages
from jiansu_logistics.lingxing.util import is_accepted

SYNC_STALE_HOURS = 24


class Command(BaseCommand):
    help = "计划异常巡检:本地规则 + 在线对账 + 停滞/同步告警(只读,--notify 推飞书)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=30)
        parser.add_argument("--plan", default="", help="只查一个批次")
        parser.add_argument("--online", action="store_true",
                            help="查已确认分仓货件明细对账(需 SOCKS 隧道)")
        parser.add_argument("--stale-days", type=int, default=0,
                            help="阶段停滞超过 N 天也报(0=不查)")
        parser.add_argument("--notify", action="store_true", help="把清单推飞书")
        parser.add_argument("--chat", default=os.environ.get("FEISHU_CHAT_ID", ""),
                            help="飞书 chat_id(默认 FEISHU_CHAT_ID)")

    def handle(self, *args, limit: int, plan: str, online: bool, stale_days: int,
               notify: bool, chat: str, **opts):
        rows = plan_stages(limit)
        if plan:
            rows = [r for r in rows if r["plan"] == plan]
            if not rows:
                rows = [{"plan": plan, "nation": "", "stage": "", "issues": "", "next": ""}]
        report: list[str] = []
        found = 0
        for r in rows:
            seq = r["plan"]
            issues = [x for x in (r.get("issues") or "").split(",") if x]
            if issues:
                found += 1
                report.append(f"[本地异常] {seq} {r.get('nation') or ''}: {', '.join(issues)}")
            if not online:
                continue
            view, err = placement_ops.placement_options(seq)
            if err:
                report.append(f"[在线跳过] {seq}: {err}")
                continue
            accepted = [o for o in (view or {}).get("options") or []
                        if is_accepted(o.get("status"))]
            if not accepted:
                continue
            plan_mskus = set(PlanItem.objects.filter(plan__seq=seq)
                             .exclude(msku="").values_list("msku", flat=True))
            box_mskus = {str(i.get("msku")) for o in accepted
                         for s in o.get("shipments") or []
                         for i in s.get("items_raw") or [] if i.get("msku")}
            extra = sorted(box_mskus - plan_mskus)
            missing = sorted(plan_mskus - box_mskus)
            if extra:
                found += 1
                report.append(f"[异常] {seq}: 货件里有、计划缺: {', '.join(extra)}"
                              "(计划可能换物流商/待重建)")
            if missing:
                report.append(f"[提示] {seq}: 计划行未进已确认货件: {', '.join(missing)}")

        if stale_days > 0:
            report.extend(self._stagnant(rows, stale_days))
            report.extend(self._sync_stale())
            found += sum(1 for x in report if x.startswith(("[停滞]", "[同步]")))

        for line in report:
            self.stdout.write(line)
        if not found:
            self.stdout.write(self.style.SUCCESS("未发现异常"))
        else:
            self.stdout.write(f"共 {found} 条计划有异常(见上;在线核对需 --online)")

        if notify:
            if not chat:
                raise CommandError("--notify 需要飞书 chat_id: 传 --chat 或设 FEISHU_CHAT_ID")
            body = ("【见素物流·巡检】\n" + "\n".join(report)) if report \
                else "【见素物流·巡检】未发现异常"
            if len(body) > 3500:
                body = body[:3500] + "\n…(截断,完整清单跑 pipeline_anomalies)"
            from jiansu_logistics.forwarders import feishu
            try:
                feishu.text(chat, body)
                self.stdout.write(self.style.SUCCESS("已推送飞书"))
            except RuntimeError as e:
                raise CommandError(f"飞书推送失败: {e}")

    def _stagnant(self, rows: list[dict], stale_days: int) -> list[str]:
        cutoff = timezone.now() - timedelta(days=stale_days)
        created = dict(ShipmentPlan.objects.filter(
            seq__in=[r["plan"] for r in rows]
        ).values_list("seq", "lingxing_created_at"))
        out = []
        for r in rows:
            stage = r.get("stage") or ""
            if not stage or stage == "已发货" or stage.startswith("状态"):
                continue
            since = created.get(r["plan"])
            if since and since < cutoff:
                days = (timezone.now() - since).days
                out.append(f"[停滞] {r['plan']} 停在「{stage}」{days} 天;"
                           f"下一步 {r.get('next') or '-'}")
        return out

    def _sync_stale(self) -> list[str]:
        last_ship = Shipment.objects.aggregate(t=Max("synced_at"))["t"]
        last_plan = ShipmentPlan.objects.aggregate(t=Max("synced_at"))["t"]
        last = max([t for t in (last_ship, last_plan) if t], default=None)
        if last is None:
            return ["[同步] 本地没有发货单/计划快照,先跑 sync_master 和 sync_shipments"]
        hours = (timezone.now() - last).total_seconds() / 3600
        if hours > SYNC_STALE_HOURS:
            return [f"[同步] 最近一次同步已 {hours:.0f} 小时前 —— "
                    "检查领星接口/隧道/白名单,sync_master 是否失败"]
        return []
