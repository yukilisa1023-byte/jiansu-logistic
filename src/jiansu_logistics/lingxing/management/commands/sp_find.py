"""按 request_flag 复查异步处理结果(只读)。

注意:领星 searchProcessResult 只跟踪 createSendedOrder,不记录
createReadySendOrder —— 建单成功后该接口常回空,不能当失败证据。
建单是否成功以「计划行出现 shipment_list_sn」为准(sp_create 已自动核对)。
"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops

STATUS = {0: "处理中", 1: "成功", 2: "失败"}


class Command(BaseCommand):
    help = "复查 createReadySendOrder 结果: --flag <request_flag>"

    def add_arguments(self, parser):
        parser.add_argument("--flag", required=True)

    def handle(self, *args, flag: str, **opts):
        rows, err = None, None
        from jiansu_logistics.lingxing import client
        data, err = client.call(sp_ops.SEARCH_RESULT, {"request_flag": flag})
        if err:
            raise CommandError(f"查询失败: {err}")
        rows = data if isinstance(data, list) else (data or {}).get("list") or []
        if not rows:
            self.stdout.write("暂无结果(任务可能仍在处理),稍后再查")
            return
        for r in rows:
            st = r.get("process_status")
            sn = r.get("order_sn") or (r.get("process_result") or {}).get("data", {}).get("order_sn")
            self.stdout.write(f"{STATUS.get(st, st)} {sn or ''} "
                              f"{r.get('process_msg') or ''}".strip())
