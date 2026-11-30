import tempfile
from pathlib import Path

import openpyxl
from django.test import TestCase

from jiansu_logistics.products.models import Customs

from . import form_builder


class FormBuildTest(TestCase):
    def _customs(self, sku="CP-CHF-EAR-SL4P"):
        Customs.objects.create(
            sku=sku, provider="欧克", country="DE", name_cn="耳塞",
            hs_code="4016100090", material="硅胶", usage="降噪", brand="无",
            model="无", price="1.5", currency="EUR", src="template",
            src_file="t.xls")

    def _boxes(self):
        return [
            {"box_id": "FBA15MZNTW5NU000001", "weight": 19.3, "length": 59,
             "width": 48, "height": 36,
             "products": [{"sku": "CP-CHF-EAR-SL4P", "quantity": 10}]},
            {"box_id": "FBA15MZNTW5NU000002", "weight": 12.1, "length": 50,
             "width": 40, "height": 30,
             "products": [{"sku": "CP-CHF-EAR-SL4P", "quantity": 8}]},
        ]

    def test_build_fills_header_and_rows(self) -> None:
        self._customs()
        addr = {"city": "Helmstedt", "postalCode": "38350", "countryCode": "DE"}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "o.xlsx"
            p = form_builder.build_form("欧克", "FBA15MZNTW5N", self._boxes(), addr,
                                        warehouse_code="BER8", country="DE", out=out)
            ws = openpyxl.load_workbook(p)["模板"]
        self.assertEqual(ws["B1"].value, "FBA15MZNTW5N")
        self.assertEqual(ws["B3"].value, "BER8")
        self.assertEqual(ws["B9"].value, "Helmstedt")
        self.assertEqual(ws["B11"].value, "38350")
        self.assertEqual(ws["B16"].value, 2)
        self.assertEqual(ws["A18"].value, "FBA15MZNTW5NU000001")
        self.assertEqual(ws["G18"].value, "耳塞")
        self.assertEqual(ws["K18"].value, "4016100090")
        self.assertEqual(ws["I18"].value, 10)
        # 第二箱第二行
        self.assertEqual(ws["A19"].value, "FBA15MZNTW5NU000002")
        self.assertEqual(ws["I19"].value, 8)

    def test_missing_customs_stops(self) -> None:
        addr = {"countryCode": "DE"}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                form_builder.build_form("欧克", "FBA15MZNTW5N", self._boxes(), addr,
                                        country="DE", out=Path(tmp) / "o.xlsx")
        self.assertIn("报关行不全", str(ctx.exception))
        self.assertIn("CP-CHF-EAR-SL4P", str(ctx.exception))
