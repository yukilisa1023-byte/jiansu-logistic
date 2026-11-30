import json

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops, track_ops


class Command(BaseCommand):
    help = "第⑤步:回填追踪码(SPD 逐箱 / LTL 主运单号)。必须 --confirm <计划号>"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")
        parser.add_argument("--ship", required=True, help="shipmentId")
        parser.add_argument("--fba", required=True, help="FBA 货件号(shipmentConfirmationId)")
        parser.add_argument("--pairs", default="",
                            help="SPD 配对 JSON 文件:[{box_id,tracking_id}]")
        parser.add_argument("--freight-bill", default="", help="LTL 主运单号")
        parser.add_argument("--confirm", default="", help="确认闸:原样输计划号")

    def handle(self, *args, plan: str, ship: str, fba: str, pairs: str,
               freight_bill: str, confirm: str, **opts):
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        pair_list = None
        if pairs:
            try:
                pair_list = json.loads(open(pairs, encoding="utf-8").read())
            except (OSError, json.JSONDecodeError) as e:
                raise CommandError(f"读配对文件失败: {e}")
        data, err = track_ops.upload_track(plan, ship, fba, pairs=pair_list,
                                           freight_bill=freight_bill)
        if err:
            raise CommandError(f"回填失败: {err}")
        self.stdout.write(self.style.SUCCESS(f"追踪码已回填 {fba};返回 {data}"))
        self.stdout.write("注意:开放接口读不回追踪码,去领星页面人工核一次")
