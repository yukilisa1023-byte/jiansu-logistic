import json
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


class LinkTest(TestCase):
    def _plan(self, items) -> None:
        upsert_plan({"ispg_id": 1, "seq": "RP-L", "list": items})

    def test_single_sku_attach(self) -> None:
        self._plan([{"isp_id": 1, "sku": "A", "msku": "M1", "mws_relate": "[{'shipment_mws_sn': 'FBA15ABC123'}]"}])
        PlanItem.objects.filter(msku="M1").update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC123"}]})
        kind, skus, _ = sync.attach_sku("FBA15ABC123")
        self.assertEqual(kind, "A")
        self.assertEqual(skus, ["A"])

    def test_same_parent_multi(self) -> None:
        self._plan([{"isp_id": 1, "sku": "WIN-BUN-011P", "msku": "M1"},
                    {"isp_id": 2, "sku": "WIN-BUN-012P", "msku": "M2"}])
        PlanItem.objects.update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC123"}]})
        kind, skus, _ = sync.attach_sku("FBA15ABC123")
        self.assertEqual(kind, "parent")
        self.assertEqual(skus, ["WIN-BUN-011P", "WIN-BUN-012P"])

    def test_different_skus_unclaimed(self) -> None:
        self._plan([{"isp_id": 1, "sku": "MEA-TLG-02DE", "msku": "M1"},
                    {"isp_id": 2, "sku": "MEA-LGT-01-1DE", "msku": "M2"}])
        PlanItem.objects.update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC123"}]})
        kind, skus, why = sync.attach_sku("FBA15ABC123")
        self.assertEqual(kind, "")
        self.assertIn("不同款", why)

    def test_link_listings_and_unclaimed(self) -> None:
        self._plan([{"isp_id": 1, "sku": "A", "msku": "M1", "fnsku": "X1", "sid": 7},
                    {"isp_id": 2, "sku": "", "msku": "M9", "fnsku": "X9", "sid": 7}])
        stats = sync.link_listings()
        self.assertEqual(stats["listing"], 2)
        self.assertEqual(Listing.objects.get(msku="M9").sku, "")
        self.assertTrue(sync.Unclaimed.objects.filter(key="msku:M9").exists())

    def test_verdict_mirrors_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "v.json"
            with patch.object(sync, "VERDICT_FILE", f):
                sync.record_verdict("a.xls", "A", "reject", "错挂")
            blob = json.loads(f.read_text(encoding="utf-8"))
        self.assertEqual(blob[0]["verdict"], "reject")
        self.assertEqual(Verdict.objects.count(), 1)


class FindFbasTest(SimpleTestCase):
    def test_fba_from_filename_and_raw(self) -> None:
        # 实际箱号 19 位(FBA+9位货件+FBA…U000001);截取前 12 位货件号并去重
        fbas = sync.find_fbas(r"D:\货件信息\欧克\FBA15M06DHM5U000001.xls",
                              {"data": ["FBA15AB12345", "FBA15M06DHM5U000001"]})
        self.assertEqual(fbas, ["FBA15M06DHM5", "FBA15AB12345"])

    def test_no_fba(self) -> None:
        self.assertEqual(sync.find_fbas("德国进口.xls", {"data": ["护膝"]}), [])


class LooksLikeTest(SimpleTestCase):
    def test_name_conflict_rejected(self) -> None:
        from .management.commands.customs_attach import looks_like
        self.assertFalse(looks_like("可充电跑步灯", "绑带护膝短款-黑色"))
        self.assertTrue(looks_like("跑步灯", "反光跑步马甲灯-1"))
        self.assertTrue(looks_like("扭矩扳手", "扭力扳手-15件套"))
        self.assertTrue(looks_like("", "随便"))


class AttachCommandTest(TestCase):
    def test_parent_expand_writes_each_sku(self) -> None:
        from django.core.management import call_command
        upsert_plan({"ispg_id": 9, "seq": "RP-AT",
                     "list": [{"isp_id": 1, "sku": "WIN-BUN-011P", "msku": "M1"},
                              {"isp_id": 2, "sku": "WIN-BUN-012P", "msku": "M2"}]})
        PlanItem.objects.update(raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15ABC1234"}]})
        Customs.objects.create(sku="", provider="欧克", country="DE", name_cn="拇趾矫正套",
                               src_file=r"D:\货件信息\欧克\脚趾DE FBA15ABC1234.xls",
                               raw_json={"data": ["FBA15ABC1234"]})
        call_command("customs_attach", "--write", "--confirm", "1", verbosity=0)
        rows = sorted(Customs.objects.values_list("sku", flat=True))
        self.assertEqual(rows, ["WIN-BUN-011P", "WIN-BUN-012P"])
