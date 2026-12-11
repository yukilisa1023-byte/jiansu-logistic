from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import didadi


class Command(BaseCommand):
    help = "上传嘀嗒嘀专线单票导入模板(上传即导入;校验通过会直接建单)"

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="按官方模板填好的 xlsx")
        parser.add_argument("--apply", action="store_true",
                            help="真正上传(不加=只做本地检查,不上传)")

    def handle(self, *args, file: str, apply: bool, **opts):
        import openpyxl
        try:
            wb = openpyxl.load_workbook(file, data_only=True)
        except Exception as e:  # noqa: BLE001
            raise CommandError(f"打不开文件: {e}")
        ws = wb.worksheets[0]
        hdr = [str(c or "").strip() for c in next(ws.iter_rows(min_row=14, max_row=14, values_only=True))]
        need = ["中文品名", "申报单价", "SKU", "海关编码"]
        missing = [x for x in need if x not in hdr]
        if missing:
            raise CommandError(f"模板表头缺列: {missing}")
        if not apply:
            self.stdout.write(self.style.WARNING(
                "本地检查通过。加 --apply 上传(上传即导入,校验通过会直接建单)"))
            return
        batch = didadi.upload_order_template(file)
        res = didadi.order_import_result(batch)
        status = str(res.get("status"))
        if status == "12":
            self.stdout.write(self.style.SUCCESS(f"导入成功 batch={batch}"))
            return
        rows = res.get("value") or []
        self.stdout.write(self.style.ERROR(f"导入失败 batch={batch} status={status}"))
        for r in rows[:20]:
            self.stdout.write(f"  行 {r.get('rowNum')}: {r.get('errorMsg')}")
        raise CommandError("按上面错误改模板后重传")
