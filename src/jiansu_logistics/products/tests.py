import io
import json
from decimal import Decimal
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from jiansu_logistics.lingxing.models import PlanItem
from jiansu_logistics.lingxing.sync import upsert_plan

from . import extraction, sync
from .models import Customs, Listing, Verdict


class ExtractionTest(SimpleTestCase):
    def test_country_from_name(self) -> None:
        self.assertEqual(extraction.country_from_name("百易滑雪镜DE.xls"), "DE")
        self.assertEqual(extraction.country_from_name("发票-德国.xlsx"), "DE")
        self.assertEqual(extraction.country_from_name("x.xlsx"), "")

    def test_header_and_fields(self) -> None:
        rows = [
            ["下单表"],
            ["中文品名", "HS编码", "材质", "申报单价", "币种", "品牌"],
            ["护膝", "6307909000", "涤纶", "2.5", "USD", "MEAYLL"],
        ]
        hi = extraction.find_header(rows)
        self.assertEqual(hi, 1)
        f = extraction.map_fields(rows[hi], rows[hi + 1])
        self.assertEqual(f["hs_code"], "6307909000")
        self.assertEqual(f["name_cn"], "护膝")
        self.assertEqual(str(f["price"]), "2.5")
        self.assertEqual(f["currency"], "USD")

    def test_price_prefers_declared_not_link_price(self) -> None:
        header = ["产品链接销售价格", "产品申报单价", "产品海关编码"]
        data = ["8.99", "1.5", "6307909000"]
        f = extraction.map_fields(header, data)
        self.assertEqual(str(f["price"]), "1.5")

    def test_ambiguous_number_cells_return_none(self) -> None:
        f = extraction.map_fields(["中文品名", "HS编码", "申报单价"],
                                  ["护膝", "6307909000", "1.5*2"])
        self.assertIsNone(f["price"])
        with tempfile.TemporaryDirectory() as tmp:
            import openpyxl
            wb = openpyxl.Workbook(); ws = wb.active
            ws.append(["货箱编号", "中文品名", "HS编码", "申报单价", "申报数量"])
            ws.append(["FBA15M06DHM5U000001", "牙套", "3923300000", "2.5", "10/20"])
            p = Path(tmp) / "x.xlsx"; wb.save(p)
            items = extraction.scan_items(p, "百易")
        self.assertIsNone(items[0]["qty"])

    def test_hs_never_scanned_from_other_cells(self) -> None:
        header = ["中文品名", "海关编码", "申报单价"]
        data = ["护膝", "见附件", "6307909000"]
        f = extraction.map_fields(header, data)
        self.assertEqual(f["hs_code"], "")

    def test_name_cn_skips_english_column(self) -> None:
        # 欧克模板「产品英文品名」在「产品中文品名」前面,不能把英文当中文名
        header = ["产品英文品名*", "产品中文品名*", "产品海关编码*", "产品申报单价*"]
        data = ["anti snoring device", "止鼾器", "3926909790", "1.5"]
        f = extraction.map_fields(header, data)
        self.assertEqual(f["name_cn"], "止鼾器")
        self.assertEqual(f["hs_code"], "3926909790")

    def test_scan_file_xlsx(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["品名", "HS编码", "单价"])
        ws.append(["滑雪镜", "9004909000", 3.2])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "开源通达滑雪镜DE.xlsx"
            wb.save(p)
            row = extraction.scan_file(p, "开源通达")
        self.assertEqual(row["provider"], "开源通达")
        self.assertEqual(row["country"], "DE")
        self.assertEqual(row["src"], "template")
        self.assertEqual(row["hs_code"], "9004909000")

    def test_scan_file_skips_blank_rows_after_header(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["品名", "HS编码", "单价"])
        ws.append([])
        ws.append(["", "", ""])
        ws.append(["护膝", "6307909000", 2.5])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "欧克护膝DE.xlsx"
            wb.save(p)
            row = extraction.scan_file(p, "欧克")
        self.assertIsNotNone(row)
        self.assertEqual(row["name_cn"], "护膝")


class LinkTest(TestCase):
    def _plan(self, items) -> None:
        upsert_plan({"ispg_id": 1, "seq": "RP-L", "list": items})

    def test_single_sku_attach(self) -> None:
        self._plan([{"isp_id": 1, "sku": "A", "msku": "M1", "mws_relate": "[{'shipment_mws_sn': 'FBA15ABC123'}]"}])
        PlanItem.objects.filter(msku="M1").update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC123"}]})
        kind, skus, _ = sync.attach_sku("FBA15ABC123")
        self.assertEqual(kind, "A")
        self.assertEqual(skus, ["A"])

    def test_multi_sku_not_guessed(self) -> None:
        self._plan([{"isp_id": 1, "sku": "WIN-BUN-011P", "msku": "M1"},
                    {"isp_id": 2, "sku": "WIN-BUN-012P", "msku": "M2"}])
        PlanItem.objects.update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC123"}]})
        kind, skus, why = sync.attach_sku("FBA15ABC123")
        self.assertEqual(kind, "")          # 不再按 SKU 前缀猜同父体
        self.assertEqual(skus, ["WIN-BUN-011P", "WIN-BUN-012P"])
        self.assertIn("多 SKU", why)

    def test_different_skus_unclaimed(self) -> None:
        self._plan([{"isp_id": 1, "sku": "MEA-TLG-02DE", "msku": "M1"},
                    {"isp_id": 2, "sku": "MEA-LGT-01-1DE", "msku": "M2"}])
        PlanItem.objects.update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC123"}]})
        kind, skus, why = sync.attach_sku("FBA15ABC123")
        self.assertEqual(kind, "")
        self.assertIn("多 SKU", why)

    def test_link_listings_and_unclaimed(self) -> None:
        self._plan([{"isp_id": 1, "sku": "A", "msku": "M1", "fnsku": "X1", "sid": 7},
                    {"isp_id": 2, "sku": "", "msku": "M9", "fnsku": "X9", "sid": 7}])
        stats = sync.link_listings()
        self.assertEqual(stats["listing"], 2)
        self.assertEqual(Listing.objects.get(msku="M9").sku, "")
        self.assertTrue(sync.Unclaimed.objects.filter(key="msku:M9").exists())

    def test_link_listings_clears_stale_unclaimed(self) -> None:
        self._plan([{"isp_id": 1, "sku": "", "msku": "M9", "fnsku": "X9", "sid": 7}])
        sync.link_listings()
        self.assertTrue(sync.Unclaimed.objects.filter(key="msku:M9").exists())
        PlanItem.objects.filter(msku="M9").update(sku="FIXED-SKU")
        sync.link_listings()
        self.assertFalse(sync.Unclaimed.objects.filter(key="msku:M9").exists())

    def test_enrich_removes_stale_aux(self) -> None:
        from jiansu_logistics.lingxing.models import Product
        from .models import Aux
        Product.objects.create(lingxing_id=1, sku="P1")
        Aux.objects.create(sku="P1", aux_sku="OLD", qty=1)
        data = ([{"sku": "P1", "aux_relation_list": [
            {"aux_sku": "NEW", "aux_name": "新辅料", "aux_qty": 2}]}], None)
        with patch("jiansu_logistics.products.sync.client.call", return_value=data):
            n, err = sync.enrich_products(["P1"])
        self.assertIsNone(err)
        self.assertEqual(list(Aux.objects.filter(sku="P1").values_list("aux_sku", flat=True)),
                         ["NEW"])

    def test_verdict_mirrors_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "v.json"
            with patch.object(sync, "VERDICT_FILE", f):
                sync.record_verdict("a.xls", "A", "reject", "错挂")
            blob = json.loads(f.read_text(encoding="utf-8"))
        self.assertEqual(blob[0]["verdict"], "reject")
        self.assertEqual(Verdict.objects.count(), 1)


class MultiLineCustomsTest(TestCase):
    def _scan(self) -> None:
        import openpyxl
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "欧克"
            d.mkdir()
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["中文品名", "HS编码", "申报单价"])
            ws.append(["护膝", "6307909000", 2.5])
            ws.append(["跑步灯", "8513100000", 1.8])
            wb.save(d / "海外DE.xlsx")
            sync.scan_customs(Path(tmp))

    def test_no_fba_file_splits_by_product_line(self) -> None:
        from .models import Unclaimed
        self._scan()
        rows = list(Customs.objects.filter(sku="").order_by("line_key"))
        self.assertEqual([r.line_key for r in rows], ["L001", "L002"])
        self.assertEqual([r.name_cn for r in rows], ["护膝", "跑步灯"])
        self.assertEqual({r.country for r in rows}, {"DE"})   # 无计划,文件名兜底
        self.assertEqual({r.checked for r in rows}, {"suspect"})   # 兜底 → 人工核查
        self.assertEqual(Unclaimed.objects.filter(key__contains=":L00").count(), 2)

    def test_same_product_repeated_boxes_one_line(self) -> None:
        import openpyxl
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "运达通"
            d.mkdir()
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["货箱编号", "中文品名", "HS编码", "申报单价", "申报数量"])
            for i in range(1, 5):
                ws.append([f"ADSM{i}", "跑步灯", "8513100090", 3.5, 50])
            wb.save(d / "跑步灯DE.xlsx")
            sync.scan_customs(Path(tmp))
        rows = list(Customs.objects.filter(sku=""))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].line_key, "L001")

    def test_country_prefers_plan_over_filename(self) -> None:
        import openpyxl
        upsert_plan({"ispg_id": 77, "seq": "RP-CN", "list": [
            {"isp_id": 1, "sku": "KNEE-1", "msku": "M1", "nation": "法国"}]})
        PlanItem.objects.update(raw_json={"mws_relate": [
            {"shipment_mws_sn": "FBA15ABC1234"}]})
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "欧克"
            d.mkdir()
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["中文品名", "HS编码", "申报单价", "客户订单号"])
            ws.append(["护膝", "6307909000", 2.5, "FBA15ABC1234"])
            wb.save(d / "无国家.xlsx")
            sync.scan_customs(Path(tmp))
        c = Customs.objects.get(src_file__contains="无国家.xlsx")
        self.assertEqual(c.country, "FR")   # 计划国家优先,文件名没有国家也无所谓
        self.assertEqual(c.checked, "suspect")   # 货代仍靠文件夹兜底

    def test_provider_prefers_plan_channel(self) -> None:
        import openpyxl
        from jiansu_logistics.lingxing.models import Channel
        Channel.objects.create(lingxing_id="1001", channel_name="测试渠道",
                               provider_name="欧克国际")
        upsert_plan({"ispg_id": 79, "seq": "RP-PV", "list": [
            {"isp_id": 3, "sku": "KNEE-1", "msku": "M3", "nation": "德国",
             "logistics_channel_id": "1001", "logistics_name": "测试渠道"}]})
        PlanItem.objects.update(raw_json={"mws_relate": [
            {"shipment_mws_sn": "FBA15ABC7777"}]})
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "临时文件夹"
            d.mkdir()
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["中文品名", "HS编码", "申报单价", "客户订单号"])
            ws.append(["护膝", "6307909000", 2.5, "FBA15ABC7777"])
            wb.save(d / "表单.xlsx")
            sync.scan_customs(Path(tmp))
        c = Customs.objects.get(src_file__contains="表单.xlsx")
        self.assertEqual(c.provider, "欧克国际")
        self.assertEqual(c.checked, "")   # 国家/货代都来自计划,不需人工核查

    def test_plan_country_correction_does_not_duplicate(self) -> None:
        import openpyxl
        upsert_plan({"ispg_id": 78, "seq": "RP-CN2", "list": [
            {"isp_id": 2, "sku": "KNEE-1", "msku": "M2", "nation": "法国"}]})
        PlanItem.objects.update(raw_json={"mws_relate": [
            {"shipment_mws_sn": "FBA15ABC9999"}]})
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "欧克"
            d.mkdir()
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["中文品名", "HS编码", "申报单价", "客户订单号"])
            ws.append(["护膝", "6307909000", 2.5, "FBA15ABC9999"])
            wb.save(d / "无国家2.xlsx")
            sync.scan_customs(Path(tmp))
            PlanItem.objects.update(nation="德国")
            sync.scan_customs(Path(tmp))
        rows = Customs.objects.filter(src_file__contains="无国家2.xlsx")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().country, "DE")

    def test_verdict_one_line_does_not_touch_other(self) -> None:
        from django.core.management import call_command
        self._scan()
        call_command("products_verdict", file="海外DE.xlsx", sku="KNEE-1",
                     verdict="accept", line="L001", stdout=io.StringIO())
        self.assertEqual(Customs.objects.get(line_key="L001").sku, "KNEE-1")
        self.assertEqual(Customs.objects.get(line_key="L001").checked, "accepted")
        self.assertEqual(Customs.objects.get(line_key="L002").sku, "")
        call_command("products_verdict", file="海外DE.xlsx", sku="LIGHT-1",
                     verdict="reject", line="L002", stdout=io.StringIO())
        self.assertEqual(Customs.objects.get(line_key="L002").checked, "rejected")
        self.assertEqual(Verdict.objects.count(), 2)

    def test_accept_clears_prior_reject(self) -> None:
        from django.core.management import call_command
        from .models import Verdict
        self._scan()
        call_command("products_verdict", file="海外DE.xlsx", sku="KNEE-1",
                     verdict="reject", line="L001", stdout=io.StringIO())
        self.assertTrue(Verdict.objects.filter(line_key="L001", verdict="reject").exists())
        call_command("products_verdict", file="海外DE.xlsx", sku="KNEE-1",
                     verdict="accept", line="L001", stdout=io.StringIO())
        self.assertFalse(Verdict.objects.filter(line_key="L001", verdict="reject").exists())
        self.assertTrue(Verdict.objects.filter(line_key="L001", verdict="accept").exists())
        self.assertEqual(Customs.objects.get(line_key="L001").sku, "KNEE-1")


class FindFbasTest(SimpleTestCase):
    def test_fba_from_filename_and_raw(self) -> None:
        # 实际箱号 19 位(FBA+9位货件+FBA…U000001);截取前 12 位货件号并去重
        fbas = sync.find_fbas(r"D:\货件信息\欧克\FBA15M06DHM5U000001.xls",
                              {"data": ["FBA15AB12345", "FBA15M06DHM5U000001"]})
        self.assertEqual(fbas, ["FBA15M06DHM5", "FBA15AB12345"])

    def test_no_fba(self) -> None:
        self.assertEqual(sync.find_fbas("德国进口.xls", {"data": ["护膝"]}), [])


class AttachCommandTest(TestCase):
    def test_multi_sku_uses_exact_product_library_name(self) -> None:
        from django.core.management import call_command
        from jiansu_logistics.lingxing.models import Product
        upsert_plan({"ispg_id": 9, "seq": "RP-AT",
                     "list": [{"isp_id": 1, "sku": "WIN-BUN-011P", "msku": "M1"},
                              {"isp_id": 2, "sku": "WIN-BUN-012P", "msku": "M2"}]})
        PlanItem.objects.update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC1234"}]})
        Product.objects.create(lingxing_id=1, sku="WIN-BUN-011P", product_name="拇趾矫正套")
        Product.objects.create(lingxing_id=2, sku="WIN-BUN-012P", product_name="分趾垫")
        Customs.objects.create(sku="", provider="欧克", country="DE", name_cn="拇趾矫正套",
                               src_file=r"D:\货件信息\欧克\脚趾DE FBA15ABC1234.xls",
                               raw_json={"data": ["FBA15ABC1234"]})
        call_command("customs_attach", "--write", "--confirm", "1", verbosity=0)
        rows = sorted(Customs.objects.values_list("sku", flat=True))
        self.assertEqual(rows, ["WIN-BUN-011P"])


class ScanItemsTest(SimpleTestCase):
    def test_items_with_box_and_qty(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["货箱编号", "产品中文品名", "产品海关编码", "产品申报单价", "产品申报数量"])
        ws.append(["FBA15M06DHM5U000001", "牙套", "3923300000", 2.5, 30])
        ws.append(["FBA15M06DHM5U000002", "牙刷", "9603210000", 2.5, 10])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "百易牙套FR.xls.xlsx"
            wb.save(p)
            items = extraction.scan_items(p, "百易")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1]["box_no"], "FBA15M06DHM5U000002")
        self.assertEqual(items[1]["fba"], "FBA15M06DHM5")
        self.assertEqual(items[1]["name_cn"], "牙刷")
        self.assertEqual(str(items[1]["qty"]), "10")


class MatchFileTest(TestCase):
    def test_unique_qty_maps_line_to_sku(self) -> None:
        from .management.commands.customs_attach import match_file
        prods = [{"sku": "A", "qty": Decimal("61"), "box": "B1U000001"},
                 {"sku": "B", "qty": Decimal("1"), "box": "B1U000001"},
                 {"sku": "C", "qty": Decimal("120"), "box": "B2U000002"}]
        items = [{"box_no": "B1U000001", "qty": Decimal("61"), "name_cn": "车灯"},
                 {"box_no": "B1U000001", "qty": Decimal("62"), "name_cn": "合计"},
                 {"box_no": "B2U000002", "qty": Decimal("120"), "name_cn": "尾灯"}]
        mapping, bad = match_file(items, prods)
        self.assertEqual(sorted(mapping), ["A", "C"])
        self.assertEqual(mapping["A"]["name_cn"], "车灯")
        self.assertEqual([x[0] for x in bad], ["合计"])

    def test_qty_tie_is_not_guessed(self) -> None:
        from .management.commands.customs_attach import match_file
        prods = [{"sku": "12P", "qty": Decimal("10"), "box": "B1U000001"},
                 {"sku": "K2P", "qty": Decimal("10"), "box": "B1U000001"},
                 {"sku": "MIR", "qty": Decimal("10"), "box": "B1U000001"}]
        items = [{"box_no": "B1U000001", "qty": Decimal("10"), "name_cn": "牙套"}]
        mapping, bad = match_file(items, prods)
        self.assertEqual(mapping, {})
        self.assertEqual(len(bad), 1)


class DeclarationPrefillTest(TestCase):
    def test_parse_declaration_from_raw(self) -> None:
        from types import SimpleNamespace
        from .declaration import declaration_complete, declaration_from_product
        p = SimpleNamespace(raw_json={"declaration": {
            "customs_export_name": "滑雪镜",
            "customs_declaration_hs_code": "9004100000",
            "customs_import_price": "1.5",
            "customs_import_price_currency": "USD"}})
        dec = declaration_from_product(p)
        self.assertEqual(dec["name_cn"], "滑雪镜")
        self.assertEqual(dec["hs_code"], "9004100000")
        self.assertEqual(dec["price"], Decimal("1.5"))
        self.assertTrue(declaration_complete(dec))

    def test_resolve_customs_falls_back_same_country_only(self) -> None:
        from .invoice_ops import resolve_customs
        # 报关值按 SKU×国家 固定:同国其他货代可沿用,但不借别国
        Customs.objects.create(sku="S1", provider="百易", country="DE",
                               name_cn="x", hs_code="1", price=Decimal("1"))
        self.assertIsNotNone(resolve_customs("S1", "欧克", "DE"))
        self.assertIsNone(resolve_customs("S1", "欧克", "FR"))
        # 精确行优先
        Customs.objects.create(sku="S1", provider="欧克", country="DE",
                               name_cn="y", hs_code="2", price=Decimal("2"))
        self.assertEqual(resolve_customs("S1", "欧克", "DE").name_cn, "y")


class HarvestHelperTest(SimpleTestCase):
    def test_material_keeps_one_main_ingredient(self) -> None:
        from .management.commands.customs_harvest_invoices import main_material
        self.assertEqual(main_material("15% 羊毛，15% 锦纶，70% 聚酯纤维"), "羊毛")
        self.assertEqual(main_material("TPU+PC"), "TPU")
        self.assertEqual(main_material("尼龙,SBR,聚酯纤维"), "尼龙")
        self.assertEqual(main_material(""), "")

    def test_name_related_filters_template_leftovers(self) -> None:
        from .management.commands.customs_harvest_invoices import _name_related
        self.assertTrue(_name_related("物流下单发票-滑雪运动袜.xlsx", "及膝针织滑雪运动袜"))
        self.assertFalse(_name_related("物流下单发票-滑雪镜.xlsx", "及膝针织滑雪运动袜"))


class FamilyBackfillTest(TestCase):
    def test_inherits_uniform_family_and_skips_conflict(self) -> None:
        from django.core.management import call_command
        from jiansu_logistics.lingxing.models import Product
        for i, sku in enumerate(("A-B-01", "A-B-02", "C-D-01", "C-D-02", "C-D-03")):
            Product.objects.create(lingxing_id=i + 1, sku=sku)
        Customs.objects.create(sku="A-B-01", provider="", country="DE",
                               name_cn="耳塞", hs_code="4016100090",
                               price=Decimal("1.5"), material="硅胶",
                               brand="tekkapoi")
        Customs.objects.create(sku="C-D-01", provider="", country="DE",
                               name_cn="甲", hs_code="111", price=Decimal("1"))
        Customs.objects.create(sku="C-D-02", provider="", country="DE",
                               name_cn="乙", hs_code="222", price=Decimal("2"))
        call_command("customs_backfill_family", apply=True, stdout=io.StringIO())
        got = Customs.objects.filter(sku="A-B-02", country="DE").first()
        self.assertIsNotNone(got)
        self.assertEqual(got.hs_code, "4016100090")
        self.assertEqual(got.material, "硅胶")
        self.assertEqual(got.brand, "tekkapoi")
        self.assertEqual(got.checked, "suspect")
        self.assertFalse(Customs.objects.filter(sku="C-D-03", country="DE").exists())



