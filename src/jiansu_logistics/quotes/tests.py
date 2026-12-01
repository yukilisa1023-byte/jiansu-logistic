import tempfile
from decimal import Decimal
from pathlib import Path

from django.test import TestCase

from jiansu_logistics.carriers.models import Carrier

from . import importers
from .models import Quote, QuoteSource


class QuoteImportTest(TestCase):
    def _book(self) -> Path:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "01测试 — 德国 经济性排名（含新增报价）"
        ws.append(["01测试 — 德国 经济性排名（含新增报价）"])
        ws.append([])
        ws.append(["空运（含新增报价）"])
        ws.append(["物流商", "渠道路径（领星命名）", "时效", "20KG元/KG",
                   "50KG元/KG", "100KG元/KG"])
        ws.append(["第一卡航", "空运A", "10-15天", 40.7, 33, 30])
        ws.append(["欧克国际", "空运B", "8-12天", 43.98, 39.5, 37])
        ws.append([])
        ws.append(["卡航（含新增报价）"])
        ws.append(["物流商", "渠道路径（领星命名）", "时效", "20KG元/KG",
                   "50KG元/KG", "100KG元/KG"])
        ws.append(["百易卡航", "卡航C", "20-25天", 19.5, 17.5, 17])
        tmp = Path(tempfile.mkdtemp()) / "德国测试.xlsx"
        wb.save(tmp)
        return tmp

    def test_parse_and_import(self) -> None:
        path = self._book()
        rows = importers.parse_workbook(path, "DE")
        self.assertEqual(len(rows), 9, "3 个渠道行 × 3 个重量档")
        n = importers.import_workbook(path)
        self.assertEqual(n, 9)
        self.assertEqual(Quote.objects.count(), 9)
        air50 = Quote.objects.filter(
            country="DE", mode="air", weight_min=Decimal("50"))
        self.assertEqual(str(air50.order_by("price").first().price), "33.0000")
        self.assertEqual(air50.order_by("price").first().carrier.name, "第一卡航")
        q20 = Quote.objects.get(carrier__name="第一卡航",
                                weight_min=Decimal("20"), mode="air")
        self.assertEqual(str(q20.weight_max), "49.99")
        self.assertIn("01测试", q20.product)


class QuoteRoundTripTest(TestCase):
    def test_quote_keeps_raw_row_and_weight_lookup(self) -> None:
        carrier = Carrier.objects.create(name="第一卡航")
        source = QuoteSource.objects.create(kind="excel", ref="报价.xlsx")
        Quote.objects.create(
            carrier=carrier,
            channel="卡航普货",
            mode="truck",
            country="DE",
            weight_min=Decimal("21"),
            weight_max=Decimal("100"),
            price=Decimal("28.5"),
            min_charge=Decimal("300"),
            surcharge="眼镜+2/kg",
            source=source,
            raw_json={"原始列": "原始值"},
        )

        q = Quote.objects.get(country="DE")
        self.assertEqual(q.price, Decimal("28.5"))
        self.assertEqual(q.raw_json, {"原始列": "原始值"}, "raw_json 必须原样保存")
        self.assertEqual(str(q.carrier), "第一卡航")
