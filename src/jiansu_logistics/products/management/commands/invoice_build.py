"""出物流下单发票。各家货代用各家自己的模板,不套通用票。

- 欧克/百易/第一卡航/运达通:发票=该家下单表,走 form_build 的内置模板
- 开源通达:独立发票模板(嵌产品图)
"""
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import form_builder
from jiansu_logistics.products import invoice_ops


class Command(BaseCommand):
    help = "按 FBA 货件出物流发票;自动按货代选模板"

    def add_arguments(self, parser):
        parser.add_argument("--fba", required=True, help="FBA 货件号")
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")
        parser.add_argument("--layout", default="auto",
                            choices=["auto", *invoice_ops.LAYOUTS],
                            help="auto=按货代自动选;手动指定仅调试用")
        parser.add_argument("--out", default="", help="输出路径(默认 data/forms/)")
        parser.add_argument("--no-images", action="store_true", help="开源通达:不下载/嵌图")

    def handle(self, *args, **opts):
        layout = opts["layout"]
        if layout == "auto":
            ctx, err = invoice_ops.plan_context(opts["plan"], opts["fba"])
            if err:
                raise CommandError(err)
            provider = invoice_ops.norm_provider(ctx["provider"])
            if provider in form_builder.LAYOUTS:
                out = opts["out"] or str(
                    Path(settings.BASE_DIR) / "data" / "forms" / f"{provider}_{opts['fba']}.xlsx")
                call_command("form_build", plan=opts["plan"], fba=opts["fba"],
                             provider=provider, out=out)
                self.stdout.write(self.style.SUCCESS(f"{provider} 发票已出: {out}"))
                return
            if provider == "开源通达":
                layout = "开源通达"
            else:
                raise CommandError(f"{provider or '未知货代'} 没有对应发票模板;"
                                   f"现有: {'/'.join(form_builder.LAYOUTS)}/开源通达")

        rep, err = invoice_ops.build(
            opts["fba"], opts["plan"], layout=layout,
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
