"""出物流下单发票(一箱一行),不写任何外部系统。"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.products import invoice_ops


class Command(BaseCommand):
    help = "按 FBA 货件出物流下单发票(嵌产品图);默认布局=通用"

    def add_arguments(self, parser):
        parser.add_argument("--fba", required=True, help="FBA 货件号")
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")
        parser.add_argument("--layout", default="通用", choices=list(invoice_ops.LAYOUTS),
                            help="发票模板: 通用 / 开源通达")
        parser.add_argument("--out", default="", help="输出路径(默认 data/forms/)")
        parser.add_argument("--no-images", action="store_true", help="不下载/嵌产品图")

    def handle(self, *args, **opts):
        rep, err = invoice_ops.build(
            opts["fba"], opts["plan"], layout=opts["layout"],
            out=opts["out"] or None, images=not opts["no_images"])
        if err:
            raise CommandError(err)
        if not rep["rows"]:
            for m in rep["mixed"]:
                self.stdout.write(self.style.WARNING(f"混装箱(人工): {m['箱号']} {m['内容']}"))
            for m in rep["missing"]:
                self.stdout.write(self.style.WARNING(f"{m.get('箱号')}: {m['原因']}"))
            raise CommandError("这条 FBA 没有能自动写的箱")

        self.stdout.write(self.style.SUCCESS(f"发票已出: {rep['path']}"))
        self.stdout.write(f"明细 {rep['rows']} 行 | 图片 {rep['images']} 张 | 箱 {rep['boxes']} 个")
        for m in rep["mixed"]:
            self.stdout.write(self.style.WARNING(f"混装箱(没写,人工处理): {m['箱号']} {m['内容']}"))
        for m in rep["missing"]:
            self.stdout.write(self.style.WARNING(
                f"{m.get('箱号')} {m.get('sku', '')}: {m['原因']}"))
