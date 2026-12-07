from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from jiansu_logistics.lingxing.models import Product, Shipment
from jiansu_logistics.products import invoice_ops
from jiansu_logistics.products.models import Customs


class InvoicePureTests(SimpleTestCase):
    def test_english_name_from_raw_header(self):
        raw = {"header": ["产品中文品名*", "产品英文品名*", "HS"],
               "data": ["滑雪眼镜", "Ski goggles", "9004909000"]}
        self.assertEqual(invoice_ops.en_from_raw(raw), "Ski goggles")

    def test_provider_alias(self):
        self.assertEqual(invoice_ops.norm_provider("百易卡航"), "百易")
        self.assertEqual(invoice_ops.norm_provider("欧克国际"), "欧克")
        self.assertEqual(invoice_ops.norm_provider("开源通达"), "开源通达")

    def test_qty_totals_across_boxes(self):
        rows = [{"sku": "A", "qty": 205}, {"sku": "B", "qty": 205}, {"sku": "B", "qty": 205}]
        self.assertEqual(invoice_ops.qty_totals(rows), {"A": 205, "B": 410})


class ShipmentFbaCacheTests(TestCase):
    def setUp(self):
        invoice_ops._FBA_SET_CACHE.clear()

    def test_detail_called_once_per_shipment(self):
        # 一张发货单含两个 FBA:两个 FBA 都核验,只打一次详情接口
        ship = Shipment.objects.create(
            lingxing_id=5, shipment_sn="SPX1",
            raw_json={"relate_list": [{"shipment_id": "FBA15AAA111"},
                                      {"shipment_id": "FBA15BBB222"}]})
        detail = {"box_list": [{"box_skus": [{"shipment_id": "FBA15AAA111"},
                                             {"shipment_id": "FBA15BBB222"}]}]}
        with patch.object(invoice_ops.client, "call",
                          return_value=(detail, None)) as call:
            self.assertTrue(invoice_ops._shipment_has_fba(ship, "FBA15AAA111"))
            self.assertTrue(invoice_ops._shipment_has_fba(ship, "FBA15BBB222"))
        self.assertEqual(call.call_count, 1)

    def test_detail_error_fails_closed_without_poisoning_cache(self):
        ship = Shipment.objects.create(lingxing_id=6, shipment_sn="SPX2",
                                       raw_json={})
        with patch.object(invoice_ops.client, "call",
                          return_value=(None, "网络错误")) as call:
            self.assertFalse(invoice_ops._shipment_has_fba(ship, "FBA15AAA111"))
            self.assertFalse(invoice_ops._shipment_has_fba(ship, "FBA15BBB222"))
        # 失败不缓存:每次都能重试,不会把发货单永久判成无此 FBA
        self.assertEqual(call.call_count, 2)


class InvoiceDbTests(TestCase):
    def setUp(self):
        Product.objects.create(lingxing_id=1, sku="SKU1", cg_price="12.50",
                               net_g=250, description="desc",
                               raw_json={"picture_list": [{"pic_url": "http://x/p.jpg"}]})
        Customs.objects.create(
            sku="SKU1", provider="欧克", country="DE", name_cn="滑雪镜",
            hs_code="9004909000", material="TPU", usage="护眼", brand="Meayll",
            model="M1", price="5", link="https://amazon.de/dp/X",
            raw_json={"header": ["中文品名", "英文品名"], "data": ["滑雪镜", "Ski goggles"]})

    def test_resolve_customs_priority(self):
        hit = invoice_ops.resolve_customs("SKU1", "欧克国际", "DE")
        self.assertIsNotNone(hit)
        self.assertEqual(hit.name_cn, "滑雪镜")
        self.assertIsNone(invoice_ops.resolve_customs("NOPE", "欧克", "DE"))

    def test_unknown_country_currency_errors(self):
        from unittest.mock import patch
        with patch.object(invoice_ops, "plan_context",
                          return_value=({"provider": "欧克", "country": "XX",
                                         "sid": 1, "channel": "包税"}, None)):
            rep, err = invoice_ops.build("FBA15TEST001", "RP1")
        self.assertIn("币种映射", err)

    def test_build_rows_single_sku_box(self):
        box = {"boxId": "FBA1U000001", "weight": 10, "length": 40, "width": 30,
               "height": 20, "productList": [{"sku": "SKU1", "quantityInBox": 5,
                                              "url": "http://box/pic.jpg"}]}
        rows, mixed, missing = invoice_ops.build_rows(
            {"provider": "欧克国际", "country": "DE"}, [box])
        self.assertEqual(len(rows), 1)
        self.assertEqual(mixed, [])
        self.assertEqual(missing, [])
        r = rows[0]
        self.assertEqual(r["en"], "Ski goggles")
        self.assertEqual(r["cn"], "滑雪镜")
        self.assertEqual(r["hs"], "9004909000")
        self.assertEqual(r["qty"], 5)
        self.assertEqual(float(r["cg_price"]), 12.5)
        self.assertEqual(r["unit_kg"], 0.25)
        self.assertEqual(r["pic"], "http://box/pic.jpg")

    def test_mixed_box_reported_not_written(self):
        box = {"boxId": "FBA1U000001", "productList": [
            {"sku": "A", "quantityInBox": 1}, {"sku": "B", "quantityInBox": 2}]}
        rows, mixed, _missing = invoice_ops.build_rows(
            {"provider": "欧克国际", "country": "DE"}, [box])
        self.assertEqual(rows, [])
        self.assertEqual(len(mixed), 1)


class InvoiceFailClosedTest(TestCase):
    def setUp(self):
        Product.objects.create(lingxing_id=9, sku="SKU1", cg_price="12.50",
                               net_g=250, description="desc")
        Customs.objects.create(
            sku="SKU1", provider="欧克", country="DE", name_cn="滑雪镜",
            hs_code="9004909000", material="TPU", usage="护眼", brand="Meayll",
            model="M1", price="5", currency="EUR", link="https://amazon.de/dp/X",
            raw_json={"header": ["中文品名", "英文品名"], "data": ["滑雪镜", "Ski goggles"]})

    def _box(self, sku="SKU1"):
        return {"boxId": "FBA1U000001", "weight": 10, "length": 40, "width": 30,
                "height": 20, "productList": [{"sku": sku, "quantityInBox": 5,
                                               "url": "http://box/pic.jpg"}]}

    def test_cross_provider_not_reused(self):
        # 只有 欧克/DE 的报关行;查 开源通达/FR 必须 None,不能串用
        self.assertIsNone(invoice_ops.resolve_customs("SKU1", "开源通达", "FR"))
        self.assertIsNone(invoice_ops.resolve_customs("SKU1", "欧克", "FR"))
        self.assertIsNotNone(invoice_ops.resolve_customs("SKU1", "欧克国际", "DE"))

    def test_missing_customs_goes_to_missing(self):
        rows, mixed, missing = invoice_ops.build_rows(
            {"provider": "欧克", "country": "DE"}, [self._box("NO-SKU")])
        self.assertEqual(rows, [])
        self.assertTrue(missing)

    def test_currency_mismatch_blocks(self):
        Customs.objects.filter(sku="SKU1").update(currency="CNY")
        rows, _mixed, missing = invoice_ops.build_rows(
            {"provider": "欧克", "country": "DE"}, [self._box()])
        self.assertEqual(rows, [])
        self.assertIn("币种", missing[0]["原因"])


class InvoiceVerifyTest(TestCase):
    def test_verify_clears_marker(self):
        import tempfile
        from pathlib import Path
        from django.core.management import call_command
        from jiansu_logistics.products.management.commands.invoice_build import mark_unverified
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "发票.xlsx"
            p.write_bytes(b"fake-xlsx")
            marker = mark_unverified(p, "FBA1")
            self.assertTrue(marker.exists())
            call_command("invoice_verify", file=str(p), by="张三")
            self.assertFalse(marker.exists())
            self.assertTrue(Path(str(p) + ".verify.json").exists())
