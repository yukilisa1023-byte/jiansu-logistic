import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from . import feishu, form_builder, portal, template_scan
from .sites import site_for_provider


class PortalParseTest(SimpleTestCase):
    def test_fba_in_text_12_chars(self) -> None:
        self.assertEqual(portal.fba_in_text("客户单号 FBA15MZNTW5N 其他"),
                         "FBA15MZNTW5N")
        # 箱号 FBA…U000001:12 位写死保证只取货件号部分,不吞整串箱号
        self.assertEqual(portal.fba_in_text("FBA15M6F5GPXU000001"),
                         "FBA15M6F5GPX")
        self.assertEqual(portal.fba_in_text("无单号"), "")

    def test_parse_shipments(self) -> None:
        data = {"components": {"gridView": {"table": {
            "dataSource": [{
                "shipment_id": "YDT0917<br>FBA15MZS10T7<br>FBA15MZS0XQ3",
                "shipment_number": "YDT0917112176",
                "to_address_country": "德国<br>10115",
                "parcel_count": "2/2",
                "outer_carrier": "DPDUK<br>15503215896691",
                "last_tracking": "已下单",
                "id": 42,
            }],
            "pagination": {"total": 1},
        }}}}
        rows = portal.parse_shipments(data)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["运单号"], "YDT0917112176")
        self.assertEqual(r["FBA货件号列表"], ["FBA15MZS10T7", "FBA15MZS0XQ3"])
        self.assertEqual(r["箱数"], 2)
        self.assertEqual(r["追踪码"], "15503215896691")
        self.assertEqual(r["_id"], 42)

    def test_order_no_in_xlsx(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["B4"] = "FBA15MZNTW5N"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "form.xlsx"
            wb.save(p)
            self.assertEqual(portal.order_no_in_file(str(p)), "FBA15MZNTW5N")

    def test_provider_mapping(self) -> None:
        self.assertEqual(site_for_provider("百易卡航"), "百易")
        self.assertEqual(site_for_provider("运达通卡航"), "运达通")
        self.assertIsNone(site_for_provider("不存在的货代"))

    def test_invoice_defaults_reuse_same_fba(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws["B1"] = "FBA15TEST001"
        ws["A2"], ws["B2"] = "服务（渠道）*", "英国空派-普货5日提递延"
        ws["A10"], ws["B10"] = "VAT号", "GB313181148"
        ws["A11"], ws["B11"] = "EORI号", "GB313181148000"
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "欧克"
            d.mkdir()
            wb.save(d / "invoice.xlsx")
            with patch.object(form_builder, "INVOICE_DIR", Path(tmp)):
                got = form_builder.invoice_defaults("欧克", "FBA15TEST001")
        self.assertEqual(got["channel"], "英国空派-普货5日提递延")
        self.assertEqual(got["vat"], "GB313181148")
        self.assertEqual(got["eori"], "GB313181148000")

    def test_template_scan_detects_detail_and_head(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "模板"
        ws["A1"], ws["B1"] = "服务*", "英国空派"
        ws["A2"], ws["B2"] = "客户订单号*", "FBA15TEST001"
        ws.append([])
        ws.append(["货箱编号*", "产品中文品名*", "产品申报单价*", "产品申报数量*"])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "new_forwarder.xlsx"
            wb.save(p)
            lay = template_scan.scan_template(p)
        self.assertEqual(lay["detail_start"], 5)
        self.assertEqual(lay["cols"]["box"], "A")
        self.assertEqual(lay["cols"]["cn"], "B")
        self.assertEqual(lay["cols"]["price"], "C")
        self.assertEqual(lay["head"]["channel"], "B1")
        self.assertEqual(lay["head"]["order"], "B2")

    def test_feishu_text_lists_fba(self) -> None:
        body = feishu.build_text("RP1", [
            {"fba": "FBA15TEST001", "sn": "SO1", "country": "DE",
             "box_count": 3, "goods": "耳塞"},
        ])
        self.assertIn("RP1", body)
        self.assertIn("FBA15TEST001 | 德国 | 3 箱 | 耳塞", body)
        self.assertNotIn("SO1", body)
        self.assertIn("PDF 货唛随后发送", body)


class UploadFormTest(SimpleTestCase):
    def test_upload_posts_json_data_uri(self) -> None:
        import base64
        import json as _json
        from pathlib import Path as P
        from unittest.mock import patch

        captured = {}

        def fake(site, path, body, ctype):
            captured.update(site=site, path=path, body=body, ctype=ctype)
            return {"success": 1}

        with tempfile.TemporaryDirectory() as tmp:
            f = P(tmp) / "form.xlsx"
            f.write_bytes(b"PK\x03\x04fake")
            with patch.object(portal, "_raw_post", fake):
                portal.upload_form("运达通", str(f))
        payload = _json.loads(captured["body"])
        self.assertEqual(captured["ctype"], "application/json")
        self.assertEqual(captured["path"], portal.IMPORT_UPLOAD)
        self.assertEqual(payload["name"], "form.xlsx")
        self.assertTrue(payload["file"].startswith(
            "data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64,"))
        self.assertEqual(base64.b64decode(payload["file"].split(",", 1)[1]), b"PK\x03\x04fake")


class ParseFailClosedTest(TestCase):
    def test_broken_structure_raises(self) -> None:
        from . import portal
        with self.assertRaises(RuntimeError):
            portal.parse_shipments({})
        rows = portal.parse_shipments({"components": {"gridView": {"table": {
            "dataSource": [{"shipment_number": "YDT1", "shipment_id": "<br>YDT1<br>XB-1",
                            "to_address_country": "", "last_tracking": ""}]}}}})
        self.assertEqual(rows[0]["FBA货件号"], "")  # 非 FBA 不当 FBA 兜底
