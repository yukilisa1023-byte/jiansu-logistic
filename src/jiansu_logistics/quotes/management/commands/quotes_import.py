from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.quotes.importers import import_workbook


class Command(BaseCommand):
    help = "导入『物流渠道产品经济性排名』Excel → Quote(每重量档一条)"

    def add_arguments(self, parser):
        parser.add_argument("--file", action="append", required=True,
                            help="xlsx 路径,可重复")
        parser.add_argument("--country", default="", help="覆盖国家码(DE/FR/GB/ES),默认从文件名认")

    def handle(self, *args, file: list[str], country: str, **opts):
        total = 0
        for f in file:
            try:
                rep = import_workbook(Path(f), country)
            except ValueError as e:
                raise CommandError(str(e))
            total += rep["written"]
            self.stdout.write(
                f"{f}: 解析={rep['parser']} 渠道={rep['channels']} "
                f"Quote行={rep['written']} 源行={rep['rows']} 跳过={rep['skipped']} "
                f"非欧忽略={rep.get('non_europe', 0)}")
            for sample in rep.get("skip_samples") or []:
                self.stdout.write(f"  跳过样例: {sample}")
        self.stdout.write(self.style.SUCCESS(
            f"共写入 {total} 条报价(源行>解析行说明有漏读,见上)"))
