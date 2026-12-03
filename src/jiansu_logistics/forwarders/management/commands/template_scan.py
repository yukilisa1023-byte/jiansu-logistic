import json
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
            lay = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(f"layout 已生成: {path}"))
        self.stdout.write(f"  sheet={lay.get('sheet')} detail_start={lay.get('detail_start')}")
        self.stdout.write(f"  明细列: {', '.join(f'{k}={v}' for k, v in (lay.get('cols') or {}).items())}")
        self.stdout.write(f"  头部: {', '.join(f'{k}={v}' for k, v in (lay.get('head') or {}).items())}")
        self.stdout.write(self.style.WARNING(
            "人工核对这五项后再用: sheet / detail_start / head / cols / template;"
            "缺的字段手补坐标,别直接当可信模板"))
        self.stdout.write("核对通过后: form_build --layout-file <该文件> ...")
