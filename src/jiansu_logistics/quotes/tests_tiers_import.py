import tempfile
from pathlib import Path

import openpyxl
from django.core.management import call_command
from django.test import TestCase

from .models import Quote


class TiersImportTest(TestCase):
    def test_imports_provider_rows(self):
        wb = openpyxl.Workbook(); ws = wb.active
        ws.title = "01测试 — 德国 经济性排名"
        ws.append([""])
        ws.append(["空运（含新增报价）"])
        ws.append(["路径", "物流商", "渠道", "时效", "税制", "20", "50", "100"])
        ws.append(["空运", "欧克国际", "德国 空派 普货 包税(欧克FBA空派)",
                   "8-12天", "包税", 43, 42, 40])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "德国物流时效性对比-20261123.xlsx"
            wb.save(p)
            call_command("quotes_import_tiers", "--dir", tmp, "--provider", "欧克国际")
        self.assertEqual(Quote.objects.count(), 3)
        q = Quote.objects.get(weight_min=20)
        self.assertEqual(str(q.price), "43.0000")
        self.assertEqual(q.country, "DE")
        self.assertEqual(q.mode, "air")
