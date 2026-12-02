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

    def test_label_value_reads_tax_cells_by_label(self) -> None:
        cells = {"E9": "VAT号", "F9": "FR90910819259",
                 "E10": "EORI号", "F10": "FRCN910819259",
                 "E11": "VAT号公司信息", "F11": ""}
        self.assertEqual(form_builder.label_value(cells, ("VAT号",)), "FR90910819259")
        self.assertEqual(
            form_builder.label_value(cells, ("EORI", "EORI号")), "FRCN910819259")

    def test_baiyi_fills_url_price_and_weight_from_raw(self) -> None:
        Customs.objects.create(
            sku="CP-X", provider="百易", country="FR", name_cn="牙刷",
            hs_code="96032100", price="2.5", link="https://x", src="manual",
            src_file="t.xls", raw_json={
                "header": ["产品英文品名", "产品链接销售价格", "产品重量(kg)"],
                "data": ["toothbrush", "8.99", "0.3"]})
        boxes = [{"box_id": "FBA15MZNTW5NU000001", "weight": 8.5, "length": 50,
                  "width": 29, "height": 31,
                  "products": [{"sku": "CP-X", "quantity": 10, "url": ""}]}]
        with tempfile.TemporaryDirectory() as tmp:
            p = form_builder.build_form("百易", "FBA15MZNTW5N", boxes,
                                        {"countryCode": "FR"}, country="FR",
                                        out=Path(tmp) / "o.xlsx", images=False)
            ws = openpyxl.load_workbook(p)["模板"]
        self.assertEqual(ws["F18"].value, "toothbrush")
        self.assertEqual(ws["Q18"].value, 8.99)
        self.assertEqual(ws["S18"].value, 0.3)


class FormSkuSafetyTest(FormBuildTest):
    def _boxes_no_sku(self):
        b = self._boxes()
        b[0]["products"] = [{"sku": "", "msku": "UNKNOWN-MSKU", "quantity": 10}]
        return b

    def test_missing_sku_stops_not_template_sample(self) -> None:
        self._customs()
        addr = {"city": "Helmstedt", "postalCode": "38350", "countryCode": "DE"}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                form_builder.build_form("欧克", "FBA15MZNTW5N", self._boxes_no_sku(), addr,
                                        warehouse_code="BER8", country="DE",
                                        out=Path(tmp) / "o.xlsx")
        self.assertIn("缺 SKU 映射", str(ctx.exception))

    def test_msku_falls_back_to_listing(self) -> None:
        from jiansu_logistics.products.models import Listing
        self._customs()
        Listing.objects.create(msku="M-OK", sid=1, sku="CP-CHF-EAR-SL4P")
        boxes = self._boxes()
        boxes[0]["products"] = [{"sku": "", "msku": "M-OK", "quantity": 10}]
        addr = {"city": "Helmstedt", "postalCode": "38350", "countryCode": "DE"}
        with tempfile.TemporaryDirectory() as tmp:
            p = form_builder.build_form("欧克", "FBA15MZNTW5N", boxes, addr,
                                        warehouse_code="BER8", country="DE",
                                        out=Path(tmp) / "o.xlsx")
            ws = openpyxl.load_workbook(p)["模板"]
        self.assertEqual(ws["G18"].value, "耳塞")

    def test_first_card_no_url_column(self) -> None:
        self.assertNotIn("url", form_builder.LAYOUTS["第一卡航"]["cols"])
