from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.products.models import Customs, Verdict
from jiansu_logistics.products.sync import record_verdict


class Command(BaseCommand):
    help = "人工判定报关行对/错(入库并镜像 data/customs_verdicts.json)"

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="来源文件(路径或文件名片段)")
        parser.add_argument("--sku", required=True)
        parser.add_argument("--verdict", required=True, choices=["accept", "reject"])
        parser.add_argument("--reason", default="")

    def handle(self, *args, file: str, sku: str, verdict: str, reason: str, **opts):
        matches = [c for c in Customs.objects.all() if c.src_file.endswith(file)
                   or file in c.src_file]
        if not matches:
            raise CommandError(f"没有来源含 {file} 的报关行")
        for c in matches:
            record_verdict(c.src_file, sku, verdict, reason)
            if verdict == "accept":
                Customs.objects.filter(src_file=c.src_file, sku="").update(sku=sku)
            else:
                Customs.objects.filter(src_file=c.src_file, sku=sku).update(checked="rejected")
        self.stdout.write(self.style.SUCCESS(
            f"已记录 {len(matches)} 个文件的判定 {verdict};文件镜像 {Verdict.objects.count()} 条"))
