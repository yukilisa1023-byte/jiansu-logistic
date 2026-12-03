import json

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops, sta_ops


class Command(BaseCommand):
    help = "第①步:按核查过的提案文件建 STA 货件(异步)。必须 --confirm <batch_key>"

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="data/sta_batches/*.json")
        parser.add_argument("--confirm", default="", help="确认闸:原样输提案里的 batch_key")

    def handle(self, *args, file: str, confirm: str, **opts):
        try:
            payload = json.loads(open(file, encoding="utf-8").read())
        except (OSError, json.JSONDecodeError) as e:
            raise CommandError(f"读提案失败: {e}")
        for key in ("batch_key", "sid", "items"):
            if not payload.get(key):
                raise CommandError(f"提案缺 {key},文件可能损坏")
        if not payload["items"]:
            raise CommandError("提案 items 为空")

        err = sp_ops.require_confirm(confirm, {payload["batch_key"]})
        if err:
            raise CommandError(err)

        self.stdout.write(f"提交 STA: {payload['plan_name']} ({len(payload['items'])} 行)")
        inbound_plan_id, err = sta_ops.create_sta(payload)
        if err:
            raise CommandError(f"建 STA 失败: {err}")
        self.stdout.write(self.style.SUCCESS(f"STA 已创建: inboundPlanId={inbound_plan_id}"))

        # 立刻把 inboundPlanId 记到本地行上(开放接口不回写,后面装箱就靠这个)
        isp_ids = payload.get("_isp_ids") or []
        if inbound_plan_id and isp_ids:
            from jiansu_logistics.lingxing.models import PlanItem
            n = PlanItem.objects.filter(isp_id__in=isp_ids).update(
                sta_inbound_plan_id=str(inbound_plan_id))
            sta_ops.clear_pending(payload["sid"], payload.get("plan_name") or "")
            self.stdout.write(f"本地 {n} 行已记录 STA id;再跑 sync_master --only plans 可同步其余状态")
        else:
            self.stdout.write("提案里没有 _isp_ids 或未拿到 inboundPlanId —— 本地未回写,跑 sync_master 刷新")
