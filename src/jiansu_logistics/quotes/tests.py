import base64
import io
import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from jiansu_logistics.carriers.models import Carrier

from . import analysis, importers, invoice_analysis, raw_importer
from . import views as quote_views
from .models import Quote, QuoteSource


class TierTests(TestCase):
    def setUp(self):
        a = Carrier.objects.create(name="A")
        b = Carrier.objects.create(name="B")
        c = Carrier.objects.create(name="C")
        for carrier, mode, lo, hi, prices in [
            (a, "air", 6, 9, (50, 47, 45)),
            (b, "truck", 7, 9, (40, 38, 36)),
            (c, "air", 12, 15, (30, 28, 26)),
        ]:
            for w, price in zip((20, 50, 100), prices):
                Quote.objects.create(
                    carrier=carrier, product="P1", channel=f"{carrier.name}-{mode}-包税",
                    mode=mode, country="DE", weight_min=w, weight_max=w + 29,
                    price=price, transit_min=lo, transit_max=hi)

    def test_rows_cluster_and_cross(self):
        rows = analysis.tier_rows("DE", "P1")
        self.assertEqual(len(rows), 3)
        cl = analysis.cluster(rows)
        self.assertEqual([c["label"] for c in cl], ["6-9天", "12-15天"])
        self.assertEqual(len(cl[0]["rows"]), 2)
        cross = analysis.cross_clusters(rows)
        self.assertEqual(len(cross), 1)
        self.assertEqual(len(cross[0]["rows"]), 2)

    def test_tiers_page_renders(self):
        user = get_user_model().objects.create_user("_staff_t", password="x",
                                                    is_staff=True)
        self.client.force_login(user)
        resp = self.client.get(reverse("quotes:tiers"),
                               {"country": "DE", "product": "P1"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "时效簇")
        self.assertContains(resp, "6-9天")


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

    def test_upload_page_imports(self) -> None:
        user = get_user_model().objects.create_user("_staff_q", password="x",
                                                    is_staff=True)
        self.client.force_login(user)
        path = self._book()
        upload = SimpleUploadedFile(
            "德国测试.xlsx", path.read_bytes(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp = self.client.post(reverse("quotes:index"), {"file": upload})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Quote.objects.count(), 9)
        self.assertContains(resp, "导入 9 条报价")

    def test_prefers_original_channel_name(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "01测试 — 德国 经济性排名"
        ws.append(["空运（含新增报价）"])
        ws.append(["物流商", "渠道", "渠道路径（领星命名）", "时效", "20KG元/KG"])
        ws.append(["百易", "BY16-中欧卡航包税-快卡",
                   "德国 卡航 带电 包税 快递派（普卡）", "20-25天", 19])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "德国报价.xlsx"
            wb.save(path)
            rows = importers.parse_workbook(path, "DE")
        self.assertEqual(rows[0]["channel_original"], "BY16-中欧卡航包税-快卡")
        self.assertEqual(rows[0]["channel"], "德国 卡航 带电 包税 快递派（普卡）")

    def test_ambiguous_channel_columns_fail_not_guess(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "01测试"
        ws.append(["物流商", "渠道", "渠道名称", "时效", "20KG元/KG"])
        ws.append(["百易", "A", "B", "20天", 19])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "德国报价.xlsx"
            wb.save(path)
            with self.assertRaises(ValueError):
                importers.parse_workbook(path, "DE")

    def test_compare_page(self) -> None:
        importers.import_workbook(self._book())
        user = get_user_model().objects.create_user("_staff_c", password="x",
                                                    is_staff=True)
        self.client.force_login(user)
        resp = self.client.get(reverse("quotes:compare"),
                               {"country": "DE", "weight": "50", "mode": "air"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "第一卡航")
        self.assertContains(resp, "33.0000")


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


class RetentionTest(TestCase):
    def test_keeps_latest_two_versions_only(self) -> None:
        from datetime import timedelta
        from django.utils import timezone
        a = Carrier.objects.create(name="A")
        b = Carrier.objects.create(name="B")
        srcs = []
        for i in range(3):
            src = QuoteSource.objects.create(kind="excel", ref=f"f{i}.xlsx")
            QuoteSource.objects.filter(pk=src.pk).update(
                captured_at=timezone.now() - timedelta(days=10 - i))
            Quote.objects.create(carrier=a, channel="DE卡航", country="DE",
                                 weight_min=20, price=10 + i, source=src)
            srcs.append(src)
        Quote.objects.create(carrier=b, channel="DE卡航", country="DE",
                             weight_min=20, price=5, source=srcs[0])
        Quote.objects.create(carrier=a, channel="FR卡航", country="FR",
                             weight_min=20, price=9, source=srcs[0])
        importers.retain_two_versions({"A"})
        self.assertEqual(Quote.objects.filter(carrier=a, channel="DE卡航").count(), 2)
        self.assertEqual(Quote.objects.filter(carrier=a, channel="FR卡航").count(), 1,
                         "不同渠道各留各的版本")
        self.assertEqual(Quote.objects.filter(carrier=b).count(), 1, "别家不受影响")
        self.assertFalse(Quote.objects.filter(carrier=a, channel="DE卡航",
                                              source=srcs[0]).exists())


class InvoiceAnalysisTests(TestCase):
    def test_customs_invoice_totals(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "模板"
        ws.append(["服务*", "欧洲海派-华南"])
        ws.append(["申报币种*", "EUR"])
        ws.append(["货箱编号*", "中文品名*", "申报单价*", "单箱数量*"])
        ws.append(["BOX1", "滑雪镜", 4, 5])
        ws.append(["BOX1", "滑雪镜", 4, 5])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "发票.xlsx"
            wb.save(p)
            rep = invoice_analysis.analyze_file(p)
        self.assertEqual(rep["boxes"], 1)
        self.assertEqual(rep["totals"], {"EUR": "40"})
        self.assertEqual(rep["meta"]["channel"], "欧洲海派-华南")

    def test_generic_bill_header(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "invoice"
        ws.append(["Description", "Qty", "Unit Price", "Line Total"])
        ws.append(["卸货费", 18, 2, 36])
        ws.append(["仓租", 1, 10, 10])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bill.xlsx"
            wb.save(p)
            rep = invoice_analysis.analyze_file(p)
            token = invoice_analysis.review_token(p, rep)
            changed = invoice_analysis.review_token(p, dict(rep, totals={"x": "1"}))
        self.assertEqual(rep["totals"], {"?": "46"})
        self.assertNotEqual(token, changed)

    def test_subtotal_mismatch_warns(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "invoice"
        ws.append(["Description", "Qty", "Unit Price", "Line Total"])
        ws.append(["卸货费", 18, 2, 36])
        ws.append(["SubtotalGBP", "", "", 40])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bill_uk.xlsx"
            wb.save(p)
            rep = invoice_analysis.analyze_file(p)
        self.assertEqual(rep["totals"], {"GBP": "36"})
        self.assertEqual(len(rep["warnings"]), 1)


class RawParserTests(TestCase):
    def test_weight_header_and_countries(self) -> None:
        cols = raw_importer._header_cols(
            ["国家", "21-50KG", "51-100KG", "清关手续费", "提取时效"])
        self.assertEqual(cols["weights"], {1: (21, 50), 2: (51, 100)})
        self.assertEqual(raw_importer._countries("德国、法国"), ["DE", "FR"])
        self.assertEqual(raw_importer._transit("8-12 天"), (8, 12))

    def test_unknown_structure_returns_empty(self) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        wb.active.title = "目录"
        wb.active.append(["某货代报价"])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "x.xlsx"
            wb.save(p)
            self.assertEqual(raw_importer.parse_raw_quote(p), [])


class BotApiTests(TestCase):
    def _file_b64(self) -> str:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "01测试 — 德国 经济性排名（含新增报价）"
        ws.append(["空运（含新增报价）"])
        ws.append(["物流商", "渠道路径（领星命名）", "时效", "20KG元/KG"])
        ws.append(["第一卡航", "空运A", "10-15天", 40.7])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "德国测试.xlsx"
            wb.save(p)
            return base64.b64encode(p.read_bytes()).decode()

    @patch.dict(os.environ, {"WECHAT_BOT_TOKEN": "t0k"})
    def test_token_required(self) -> None:
        resp = self.client.post(reverse("quotes:bot"),
                                data=json.dumps({"text": "hi"}),
                                content_type="application/json")
        self.assertEqual(resp.status_code, 403)

    @patch.dict(os.environ, {"WECHAT_BOT_TOKEN": "t0k"})
    def test_text_archived_and_duplicate(self) -> None:
        payload = {"sender": "货代A", "message_id": "m1", "text": "德国卡航 21kg+ 19.5"}
        for _ in range(2):
            resp = self.client.post(reverse("quotes:bot"), data=json.dumps(payload),
                                    content_type="application/json",
                                    HTTP_X_BOT_TOKEN="t0k")
            self.assertEqual(resp.status_code, 200)
        self.assertEqual(QuoteSource.objects.count(), 1)
        self.assertIn("德国卡航", QuoteSource.objects.get().note)

    @patch.dict(os.environ, {"WECHAT_BOT_TOKEN": "t0k"})
    def test_xlsx_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(quote_views, "INBOX", Path(tmp)):
                resp = self.client.post(reverse("quotes:bot"), data=json.dumps({
                    "sender": "同事", "message_id": "m2",
                    "file_name": "德国测试.xlsx", "file_b64": self._file_b64(),
                }), content_type="application/json", HTTP_X_BOT_TOKEN="t0k")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["quotes"], 1)
        self.assertEqual(Quote.objects.count(), 1)
        self.assertEqual(QuoteSource.objects.get().kind, "bot")


class ChannelMatchTest(TestCase):
    def test_best_channel_provider_aware(self) -> None:
        from .management.commands.quotes_channel_match import best_channel
        chs = [{"channel_name": "欧克 卡航 普货 包税 快递派", "provider_name": "欧克国际"},
               {"channel_name": "百易 卡航 普货 包税 卡派", "provider_name": "百易"}]
        name, score, prov = best_channel(["欧克 卡航 普货 包税 快递派"], "欧克国际", chs)
        self.assertEqual(name, "欧克 卡航 普货 包税 快递派")
        self.assertTrue(prov)
        self.assertGreaterEqual(score, 0.9)
        name, _, prov = best_channel(["完全不存在的渠道"], "无名货代", chs)
        self.assertFalse(prov)
        # 跨运输方式不给建议:海运报价 vs 空运渠道 → 无候选
        name2, _, _ = best_channel(["英国 海运 普货 包税 快递派"], "百易", chs)
        self.assertEqual(name2, "")


class InvoiceAnalysisHardeningTests(TestCase):
    def _file(self, rows, name="bill.xlsx"):
        import openpyxl, tempfile
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "invoice"
        for r in rows:
            ws.append(r)
        d = tempfile.mkdtemp()
        from pathlib import Path
        p = Path(d) / name
        wb.save(p)
        return p

    def test_blank_line_does_not_truncate(self):
        from jiansu_logistics.quotes import invoice_analysis
        p = self._file([["Description", "Qty", "Unit Price", "Line Total"],
                        ["A", 2, 5, 10], [], [None, None, None, None],
                        ["B", 2, 5, 10]])
        rep = invoice_analysis.analyze_file(p)
        self.assertEqual(str(sum(__import__("decimal").Decimal(v)
                                 for v in rep["totals"].values())), "20")

    def test_european_decimal(self):
        from jiansu_logistics.quotes.invoice_analysis import _num
        self.assertEqual(str(_num("1.234,56")), "1234.56")
        self.assertEqual(str(_num("5.00-")), "-5.00")

    def test_by_desc_keeps_currency(self):
        from jiansu_logistics.quotes import invoice_analysis
        p = self._file([["Description", "币种", "Line Total"],
                        ["卸货费", "EUR", 10], ["卸货费", "USD", 20]])
        rep = invoice_analysis.analyze_file(p)
        keys = set(rep["by_description"])
        self.assertTrue(any(k.startswith("EUR ") for k in keys))
        self.assertTrue(any(k.startswith("USD ") for k in keys))
