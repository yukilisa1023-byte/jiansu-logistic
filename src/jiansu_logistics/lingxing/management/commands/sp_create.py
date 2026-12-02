import json

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops

REQUIRED = ("seller_id", "marketplace_id", "shipment_id", "fulfillment_network_sku", "sku", "num")


class Command(BaseCommand):
    help = "按 spec JSON 生成待发货的发货单(异步,轮询结果)。必须 --confirm <FBA号>"

    def add_arguments(self, parser):
        parser.add_argument("--spec", required=True, help="JSON 文件路径")
        parser.add_argument("--confirm", default="", help="确认闸:原样输 FBA 货件号")

    def handle(self, *args, spec: str, confirm: str, **opts):
        try:
            payload = json.loads(open(spec, encoding="utf-8").read())
        except (OSError, json.JSONDecodeError) as e:
            raise CommandError(f"读 spec 失败: {e}")

        rows = payload.get("list") or []
        if not rows:
            raise CommandError("spec 里 list 为空")
        for i, row in enumerate(rows, 1):
            missing = [k for k in REQUIRED if not row.get(k)]
            if missing:
                raise CommandError(f"spec 第 {i} 行缺必填字段: {missing}")
        if not payload.get("wid") and not payload.get("sys_wid"):
            raise CommandError("spec 必须带 wid 或 sys_wid")

        fba_ids = {row["shipment_id"] for row in rows}
        err = sp_ops.require_confirm(confirm, fba_ids)
        if err:
            raise CommandError(err)

        flag, err = sp_ops.create_ready_send_order(payload)
        if err:
            raise CommandError(err)
        self.stdout.write(f"已提交,request_flag={flag},轮询结果…")
        row, failed, err = sp_ops.wait_process_result(flag)
        if failed:
            raise CommandError(f"创建失败: {err}")
        if err:
            # 超时不等于失败:服务端可能已建单,再查一次,避免重跑重复建
            row, failed2, err2 = sp_ops.wait_process_result(flag, timeout=5)
            if failed2:
                raise CommandError(f"创建失败: {err2}")
            if row is None:
                raise CommandError(
                    f"{err2 or err};服务端可能已建单。先复查 request_flag={flag}"
                    "(searchProcessResult)再决定是否重跑,别直接重跑")
        order_sn = row.get("order_sn") or (row.get("process_result") or {}).get("data", {}).get("order_sn")
        self.stdout.write(self.style.SUCCESS(f"发货单已生成: {order_sn or row}"))
