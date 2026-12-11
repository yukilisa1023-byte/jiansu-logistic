import io
import json
import tempfile
import urllib.error
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from . import feishu, form_builder, portal, session, template_scan
from .sites import site_for_provider


class SessionRetryTest(SimpleTestCase):
    def setUp(self) -> None:
        session._LOGGED.clear()

    def test_relogin_then_retry(self) -> None:
        calls = []

        def fn():
            calls.append(1)
            if len(calls) == 1:
                raise portal.SessionExpired("会话失效")
            return "ok"

        with patch.object(session, "login", return_value=(True, "")):
            self.assertEqual(session.call("百易", fn), "ok")
        self.assertEqual(len(calls), 2)

    def test_relogin_failure_reraises(self) -> None:
        with patch.object(session, "login", return_value=(False, "登录失败")):
            with self.assertRaises(portal.SessionExpired):
                session.call("欧克", lambda: (_ for _ in ()).throw(
                    portal.SessionExpired("会话失效")))

    def test_relogin_once_per_site(self) -> None:
        with patch.object(session, "login", return_value=(True, "")) as login:
            session.relogin_once("百易")
            session.relogin_once("百易")
        login.assert_called_once()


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

    def test_login_passes_site_url(self) -> None:
        from django.core.management import call_command
        with patch("jiansu_logistics.forwarders.session.subprocess.call",
                   return_value=0) as call:
            call_command("fw_login", site="欧克", stdout=io.StringIO())
        args = call.call_args[0][0]
        self.assertIn("--url", args)
        self.assertIn("https://sheu56.nextsls.com", args)
        self.assertIn("欧克", args)

    def test_find_by_fba_excludes_cancelled(self) -> None:
        rows = [{"运单号": "A", "FBA货件号列表": ["FBA15TEST001"], "最新轨迹": "已取消"},
                {"运单号": "B", "FBA货件号列表": ["FBA15TEST001"], "最新轨迹": "已下单"}]
        with patch.object(portal, "shipments", return_value=(rows, 2)):
            self.assertEqual([r["运单号"] for r in portal.find_by_fba("运达通", "FBA15TEST001")],
                             ["B"])
            self.assertEqual(len(portal.find_by_fba("运达通", "FBA15TEST001",
                                                    include_cancelled=True)), 2)

    def test_get_retries_transient_read_once(self) -> None:
        class Resp:
            def read(self):
                return json.dumps({"success": 1, "data": {"x": 1}}).encode()
        with patch.object(portal, "_OPENER") as opener, \
                patch.object(portal, "cookies", return_value="a=b"), \
                patch.object(portal.time, "sleep"):
            opener.open.side_effect = [urllib.error.URLError("boom"), Resp()]
            self.assertEqual(portal.get("欧克", "/rest/x", {}, retries=1),
                             {"x": 1})
            self.assertEqual(opener.open.call_count, 2)

    def test_get_no_retry_by_default(self) -> None:
        with patch.object(portal, "_OPENER") as opener, \
                patch.object(portal, "cookies", return_value="a=b"):
            opener.open.side_effect = urllib.error.URLError("boom")
            with self.assertRaises(portal.TransientError):
                portal.get("欧克", "/rest/tms/wos/shipment/cancel?id=1", None)
            self.assertEqual(opener.open.call_count, 1)

    def test_provider_mapping(self) -> None:
        self.assertEqual(site_for_provider("百易卡航"), "百易")
        self.assertEqual(site_for_provider("运达通卡航"), "运达通")
        self.assertEqual(site_for_provider("欧克国际"), "欧克")
        self.assertEqual(site_for_provider(" 第一卡航 "), "第一卡航")
        self.assertIsNone(site_for_provider("未知欧克货代"))   # 不再按包含猜站点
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

    def test_invoice_defaults_refuses_ambiguous_fba(self) -> None:
        import openpyxl
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "欧克"; d.mkdir()
            for name in ("a.xlsx", "b.xlsx"):
                wb = openpyxl.Workbook(); ws = wb.active
                ws["B1"] = "FBA15TEST001"
                wb.save(d / name)
            with patch.object(form_builder, "INVOICE_DIR", Path(tmp)):
                with self.assertRaises(ValueError) as ctx:
                    form_builder.invoice_defaults("欧克", "FBA15TEST001")
        self.assertIn("命中 2 份", str(ctx.exception))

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
        self.assertIn("PDF 物流发票随后发送", body)


class FileGateTest(SimpleTestCase):
    def _xlsx(self, cells: dict, sheet2: dict | None = None):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        for ref, val in cells.items():
            ws[ref] = val
        if sheet2:
            ws2 = wb.create_sheet("第二页")
            for ref, val in sheet2.items():
                ws2[ref] = val
        tmp = tempfile.TemporaryDirectory()
        path = Path(tmp.name) / "form.xlsx"
        wb.save(path)
        self.addCleanup(tmp.cleanup)
        return path

    def test_order_no_normalizes_case(self) -> None:
        p = self._xlsx({"B4": "fba15mzntw5n"})
        self.assertEqual(portal.order_no_in_file(str(p)), "FBA15MZNTW5N")

    def test_formula_without_cached_value_falls_back(self) -> None:
        p = self._xlsx({"B4": '="FBA15MZNTW5N"'})
        self.assertEqual(portal.order_no_in_file(str(p)), "FBA15MZNTW5N")

    def test_fba_on_second_sheet_beyond_30_rows(self) -> None:
        p = self._xlsx({"A1": "无关"}, {"A80": "FBA15SECOND1"})
        self.assertIn("FBA15SECOND1", portal.fbas_in_file(str(p)))

    def test_import_rejects_wrong_extension(self) -> None:
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "form.txt"
            p.write_text("FBA15MZNTW5N", encoding="utf-8")
            with self.assertRaises(CommandError):
                call_command("fw_import", file=str(p), confirm="FBA15MZNTW5N")

    def test_import_multi_fba_requires_all_in_confirm(self) -> None:
        from django.core.management import call_command
        from django.core.management.base import CommandError
        p = self._xlsx({"B4": "FBA000000001", "B5": "FBA000000002"})
        with patch.object(portal, "find_by_fba", return_value=[]), \
                patch.object(portal, "upload_form",
                             return_value={"success": 1, "info": "ok"}) as up:
            with self.assertRaises(CommandError):
                call_command("fw_import", file=str(p), confirm="FBA000000001",
                             stdout=io.StringIO())
            up.assert_not_called()
            call_command("fw_import", file=str(p),
                         confirm="FBA000000001,FBA000000002", stdout=io.StringIO())
            up.assert_called_once()


class PicSourceTest(SimpleTestCase):
    def test_pic_from_dir_case_insensitive(self) -> None:
        from jiansu_logistics.forwarders.management.commands.form_build import pic_from_dir
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "cp-x.PNG"
            f.write_bytes(b"x")
            self.assertEqual(pic_from_dir(Path(tmp), "CP-X", ""), f)
            self.assertEqual(pic_from_dir(Path(tmp), "", "cp-x"), f)
            self.assertIsNone(pic_from_dir(Path(tmp), "OTHER", ""))


class FormBuildProviderTest(TestCase):
    def test_missing_provider_and_plan_channel_errors(self) -> None:
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError) as ctx:
            call_command("form_build", plan="RP-NO", fba="FBA15TEST001",
                         warehouse="X", stdout=io.StringIO())
        self.assertIn("必须 --provider", str(ctx.exception))


class FormBuildShopTaxTest(TestCase):
    def test_vat_eori_from_shop_tax_db(self) -> None:
        from django.core.management import call_command
        from jiansu_logistics.products.models import ShopTax
        ShopTax.objects.create(sid=7, country="FR", vat="FRV", eori="FRE")
        captured = {}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "f.xlsx"
            out.write_bytes(b"x")

            def fake_build(*a, **kw):
                captured.update(kw)
                return out

            with patch("jiansu_logistics.forwarders.management.commands.form_build.packing_ops.sta_link_for_fba",
                       return_value=({"sid": 7, "inbound_plan_id": "p"}, None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.track_ops.fetch_boxes",
                          return_value=([{"box_id": "B1", "products": []}], None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.placement_ops.placement_options",
                          return_value=({"options": [{"status": "ACCEPTED", "shipments": [
                              {"shipment_id": "sh1", "wh": "CDG7",
                               "address": {"countryCode": "FR"}}]}]}, None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.sta_ops.fetch_detail",
                          return_value=({"shipmentList": [
                              {"shipmentId": "sh1",
                               "shipmentConfirmationId": "FBA15TEST001"}]}, None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.form_builder.build_form",
                          side_effect=fake_build), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.form_builder.invoice_defaults",
                          return_value={}), \
                    patch("jiansu_logistics.products.invoice_ops.plan_context",
                          return_value=({"sid": 7, "country": "FR"}, None)):
                call_command("form_build", plan="RP1", fba="FBA15TEST001",
                             provider="欧克", warehouse="CDG7",
                             channel="法国 卡航 普货 自税递延 快递派", country="FR",
                             stdout=io.StringIO())
        self.assertEqual(captured["header_defaults"]["vat"], "FRV")
        self.assertEqual(captured["header_defaults"]["eori"], "FRE")


class FeishuDedupTest(SimpleTestCase):
    def test_rerun_skips_resent_files(self) -> None:
        import json as _json
        from django.core.management import call_command
        from jiansu_logistics.forwarders.management.commands import feishu_send_labels as cmd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fw_labels"
            d = root / "欧克" / "RP1"
            d.mkdir(parents=True)
            pdf = d / "a.pdf"
            pdf.write_bytes(b"%PDF-1.4 test")
            (d / "manifest.json").write_text(_json.dumps([
                {"fba": "FBA15TEST001", "file": str(pdf), "country": "DE",
                 "box_count": 2, "goods": "耳塞"}]), encoding="utf-8")
            with patch.object(cmd, "LABEL_ROOT", root), \
                    patch.object(cmd, "SENT_DIR", Path(tmp) / "sent"), \
                    patch("jiansu_logistics.forwarders.feishu.text") as text, \
                    patch("jiansu_logistics.forwarders.feishu.file_message") as fm:
                args = dict(plan="RP1", to="u1", to_type="chat_id")
                call_command("feishu_send_labels", **args, stdout=io.StringIO())
                self.assertEqual((text.call_count, fm.call_count), (1, 1))
                out = io.StringIO()
                call_command("feishu_send_labels", **args, stdout=out)
            self.assertEqual((text.call_count, fm.call_count), (1, 1))
            self.assertIn("已发过", out.getvalue())


class FormBuildMarkerTest(TestCase):
    def test_generated_form_is_unverified(self) -> None:
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "f.xlsx"
            out.write_bytes(b"x")
            with patch("jiansu_logistics.forwarders.management.commands.form_build.packing_ops.sta_link_for_fba",
                       return_value=({"sid": 1, "inbound_plan_id": "p"}, None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.track_ops.fetch_boxes",
                          return_value=([{"box_id": "B1", "products": []}], None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.placement_ops.placement_options",
                          return_value=({"options": [{"status": "ACCEPTED", "shipments": [
                              {"shipment_id": "sh1", "wh": "BER8",
                               "address": {"countryCode": "DE"}}]}]}, None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.sta_ops.fetch_detail",
                          return_value=({"shipmentList": [
                              {"shipmentId": "sh1",
                               "shipmentConfirmationId": "FBA15TEST001"}]}, None)), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.form_builder.build_form",
                          return_value=out), \
                    patch("jiansu_logistics.forwarders.management.commands.form_build.form_builder.invoice_defaults",
                          return_value={}):
                call_command("form_build", plan="RP1", fba="FBA15TEST001",
                             provider="欧克", warehouse="BER8", stdout=io.StringIO())
            self.assertTrue(Path(str(out) + ".UNVERIFIED").exists())


class CancelGateTest(SimpleTestCase):
    HIT = {"运单号": "YDT1", "FBA货件号列表": ["FBA15TEST001"],
           "最新轨迹": "已下单", "_id": 9}

    def _run(self, hit, cancelled, cancel_ok=True):
        from django.core.management import call_command
        out = io.StringIO()
        with patch.object(portal, "find_by_sn", return_value=hit), \
                patch.object(portal, "cancel_shipment",
                             return_value=(cancel_ok, "" if cancel_ok else "平台拒绝")), \
                patch.object(portal, "is_cancelled", return_value=cancelled), \
                patch("jiansu_logistics.forwarders.management.commands.fw_cancel.time.sleep"):
            call_command("fw_cancel", sn="YDT1", confirm="YDT1", stdout=out)
        return out.getvalue()

    def test_blocked_state_refused(self) -> None:
        from django.core.management import call_command
        from django.core.management.base import CommandError
        hit = dict(self.HIT, 最新轨迹="已收货")
        with patch.object(portal, "find_by_sn", return_value=hit), \
                patch.object(portal, "cancel_shipment") as cancel, \
                patch("jiansu_logistics.forwarders.management.commands.fw_cancel.time.sleep"):
            with self.assertRaises(CommandError):
                call_command("fw_cancel", sn="YDT1", confirm="YDT1",
                             stdout=io.StringIO())
        cancel.assert_not_called()

    def test_accept_but_not_cancelled_errors(self) -> None:
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError) as ctx:
            self._run(self.HIT, cancelled=False)
        self.assertIn("没进「已取消」页签", str(ctx.exception))

    def test_verified_cancelled_success(self) -> None:
        self.assertIn("已取消 YDT1", self._run(self.HIT, cancelled=True))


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


class GatewayDispatchTest(SimpleTestCase):
    def test_didadi_routes_to_adapter(self) -> None:
        from . import gateway
        with patch.object(gateway.didadi, "shipment_rows", return_value=["x"]) as m:
            self.assertEqual(gateway.find_by_fba("嘀嗒嘀", "FBA1"), ["x"])
            m.assert_called_once_with("FBA1")
        with patch.object(gateway.portal, "find_by_fba", return_value=["y"]) as m:
            self.assertEqual(gateway.find_by_fba("欧克", "FBA1"), ["y"])
            m.assert_called_once()

    def test_site_mapping_includes_didadi(self) -> None:
        self.assertEqual(site_for_provider("嘀嗒嘀"), "嘀嗒嘀")


class DidadiParseTest(SimpleTestCase):
    def test_invoice_rows_from_detail(self) -> None:
        from . import didadi
        body = {"orderPacklists": [{"fbaNo": "FBA15LY8HBF3", "invoiceList": [{
            "descr_name": "自行车坐垫", "e_descr_namee": "Bicycle saddle",
            "hs_code": "8714950000", "price": 5.0, "qty": 20,
            "material": "PU，Plastic，Foam", "uses": "骑行/cycling",
            "brand": "无", "specs": "无",
            "transactionUrl": "https://www.amazon.de/dp/B0GL1WNCK9"}]}]}
        rows = didadi.invoice_rows(body)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["fba"], "FBA15LY8HBF3")
        self.assertEqual(r["name_zh"], "自行车坐垫")
        self.assertEqual(r["hs_code"], "8714950000")
        self.assertEqual(str(r["price"]), "5.0")
        self.assertEqual(r["link"], "https://www.amazon.de/dp/B0GL1WNCK9")
