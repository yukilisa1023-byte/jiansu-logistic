from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.products.sync import scan_customs

DEFAULT_DIR = Path(r"C:\Users\admin\Desktop\货件信息")


class Command(BaseCommand):
    help = "扫货代模板/表单明细首行 → 报关行(报关以模板首行为准)"

    def add_arguments(self, parser):
        parser.add_argument("--dir", default=str(DEFAULT_DIR), help="货件信息根目录")

    def handle(self, *args, dir: str, **opts):
        stats = scan_customs(Path(dir))
        if stats.get("error"):
            raise CommandError(stats["error"])
        self.stdout.write(self.style.SUCCESS(
            f"扫 {stats['files']} 个文件,入库 {stats['rows']} 行,"
            f"认出不了表头跳过 {stats['skipped']},新增待认领 {stats['unclaimed']}"))
