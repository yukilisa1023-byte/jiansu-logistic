import json

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import packing_ops, sp_ops


class Command(BaseCommand):
    help = "第②步:把装箱 JSON 写进 STA(总量必须==计划量)。必须 --confirm <计划号>"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")
        parser.add_argument("--file", required=True,
                            help="boxes JSON: [{items:[{msku,quantity}], dimensions:{length,width,height}, weight:{value}}]")
        parser.add_argument("--confirm", default="", help="确认闸:原样输计划号")

    def handle(self, *args, plan: str, file: str, confirm: str, **opts):
        try:
            boxes = json.loads(open(file, encoding="utf-8").read())
        except (OSError, json.JSONDecodeError) as e:
            raise CommandError(f"读装箱文件失败: {e}")
        if not isinstance(boxes, list) or not boxes:
            raise CommandError("装箱文件应为非空数组")
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        result, err = packing_ops.save_packing(plan, boxes)
        if err:
            raise CommandError(f"装箱写入失败: {err}")
        self.stdout.write(self.style.SUCCESS(
            f"装箱已写入 {plan},归档 {result['archive']};返回 {result['data']}"))
