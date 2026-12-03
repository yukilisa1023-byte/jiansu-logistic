from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.products.models import Customs, Unclaimed, Verdict
from jiansu_logistics.products.sync import drop_verdict, record_verdict, unclaimed_key


class Command(BaseCommand):
    help = "人工判定报关行对/错(入库并镜像 data/customs_verdicts.json)"

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="来源文件(路径或文件名片段)")
        parser.add_argument("--sku", required=True)
        parser.add_argument("--verdict", required=True, choices=["accept", "reject"])
        parser.add_argument("--reason", default="")
        parser.add_argument("--line", default="", help="源表行标识 L001…(多产品文件必填)")
        parser.add_argument("--name", default="", help="按中文品名片段选行")
        parser.add_argument("--hs", default="", help="按 HS 片段选行")

    def handle(self, *args, file: str, sku: str, verdict: str, reason: str,
               line: str, name: str, hs: str, **opts):
        src_files = sorted({c.src_file for c in Customs.objects.all()
                            if c.src_file.endswith(file) or file in c.src_file})
        if not src_files:
            raise CommandError(f"没有来源含 {file} 的报关行")
        if len(src_files) > 1:
            raise CommandError(
                f"「{file}」匹配 {len(src_files)} 个来源文件,给更长的路径/文件名;"
                "逐文件判定,避免一枪打多份")
        src = src_files[0]
        qs = Customs.objects.filter(src_file=src)
        if line:
            qs = qs.filter(line_key=line)
        if name:
            qs = qs.filter(name_cn__contains=name)
        if hs:
            qs = qs.filter(hs_code__contains=hs)

        if verdict == "accept":
            targets = list(qs.filter(sku=""))
            if not targets:
                raise CommandError("没有未挂 SKU 的行可认领(或已挂过)")
            if len(targets) > 1 and not (line or name or hs):
                detail = "; ".join(f"{c.line_key or '-'} {c.name_cn}" for c in targets)
                raise CommandError(
                    f"文件有 {len(targets)} 条未挂产品行,用 --line/--name/--hs 指定一条: {detail}")
            if len(targets) > 1:
                raise CommandError(f"选择器命中 {len(targets)} 条,用更精确的 --line")
            target = targets[0]
            before = {"sku": target.sku, "checked": target.checked}
            target.sku = sku
            target.checked = "accepted"
            target.save(update_fields=["sku", "checked", "updated_at"])
            log_action("products_verdict.accept", target=f"{src}#{target.line_key}",
                       detail=f"{target.name_cn} → {sku}", before=before,
                       after={"sku": sku, "checked": "accepted"})
            # 之前的 reject 必须撤掉,否则以后重扫还会跳过这一行
            drop_verdict(src, "", target.line_key or "")
        else:
            targets = list(qs)
            if not (line or name or hs):
                if len(targets) > 1:
                    unmatched = [c for c in targets if c.sku == ""]
                    if len(unmatched) == 1:
                        targets = unmatched
            if not targets:
                raise CommandError("没有匹配的报关行")
            if len(targets) > 1 and not (line or name or hs):
                raise CommandError(
                    f"文件有 {len(targets)} 条匹配行,用 --line/--name/--hs 指定")
            if len(targets) > 1:
                raise CommandError(f"选择器命中 {len(targets)} 条,用更精确的 --line")
            target = targets[0]
            before = {"sku": target.sku, "checked": target.checked}
            target.checked = "rejected"
            target.save(update_fields=["checked", "updated_at"])
            log_action("products_verdict.reject", target=f"{src}#{target.line_key}",
                       detail=reason, before=before,
                       after={"checked": "rejected"})

        record_verdict(src, target.sku if verdict == "reject" else sku,
                       verdict, reason, line_key=target.line_key)
        Unclaimed.objects.filter(
            key=unclaimed_key(src, target.country, target.line_key)).delete()
        self.stdout.write(self.style.SUCCESS(
            f"已记录 {verdict}: {src} {target.line_key or '-'} "
            f"{target.name_cn} → {sku};判定镜像 {Verdict.objects.count()} 条"))
