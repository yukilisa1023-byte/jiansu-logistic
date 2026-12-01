import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.quotes.invoice_analysis import analyze_file


class Command(BaseCommand):
    help = "分析物流发票(物流下单发票/货代账单),按费用项汇总"

    def add_arguments(self, parser):
        parser.add_argument("--file", action="append", required=True, help="xlsx/xls,可重复")
        parser.add_argument("--provider", default="", help="货代名(启用专用解析器)")
        parser.add_argument("--json", dest="json_out", action="store_true", help="输出 JSON")
        parser.add_argument("--out", default="", help="结果写文件")

    def handle(self, *args, file: list[str], provider: str, json_out: bool,
               out: str, **opts):
        reports = []
        for f in file:
            try:
                reports.append(analyze_file(Path(f), provider))
            except ValueError as e:
                raise CommandError(str(e))
        if json_out or out:
            payload = json.dumps(reports, ensure_ascii=False, indent=2)
            if out:
                Path(out).write_text(payload, encoding="utf-8")
                self.stdout.write(self.style.SUCCESS(f"结果已写 {out}"))
            else:
                self.stdout.write(payload)
            return
        for rep in reports:
            meta = rep.get("meta") or {}
            self.stdout.write(self.style.SUCCESS(f"\n{rep['file']}"))
            self.stdout.write(
                f"  表={rep['sheet']} 表头行={rep['header_row']} "
                f"渠道={meta.get('channel') or '-'} 订单={meta.get('order') or '-'} "
                f"箱数={rep.get('boxes') or '-'} 明细={len(rep['lines'])} 行")
            for cur, total in rep["totals"].items():
                self.stdout.write(f"  申报/费用合计: {total} {cur}")
            for desc, total in list(rep["by_description"].items())[:15]:
                self.stdout.write(f"    {desc}: {total}")
