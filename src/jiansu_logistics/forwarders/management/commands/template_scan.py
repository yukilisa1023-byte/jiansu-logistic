from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders.template_scan import main


class Command(BaseCommand):
    help = "读新货代发票模板,自动生成 layout JSON(人工核对后用于填发票)"

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="xlsx 模板")
        parser.add_argument("--out", default="", help="输出 JSON 路径")

    def handle(self, *args, file: str, out: str, **opts):
        try:
            path = main(Path(file), Path(out) if out else None)
        except (ValueError, OSError) as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(f"layout 已生成: {path}"))
        self.stdout.write("核对表头/字段坐标后: form_build --layout-file <该文件> ...")
