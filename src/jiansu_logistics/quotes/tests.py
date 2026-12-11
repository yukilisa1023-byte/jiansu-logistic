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
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from jiansu_logistics.carriers.models import Carrier

from . import analysis, importers, invoice_analysis, raw_importer
from . import views as quote_views
from .models import Quote, QuoteSource
from .source_sync import sync_to_source


class SourceSyncTest(SimpleTestCase):
    def test_copies_and_never_overwrites_different_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "源表"; root.mkdir()
            src = Path(tmp) / "a.xlsx"; src.write_bytes(b"v1")
            with patch.dict(os.environ, {"QUOTE_SOURCE_DIR": str(root)}):
                p1, err = sync_to_source(src, "德国报价.xlsx")
                self.assertIsNone(err)
                self.assertEqual(p1, root / "德国报价.xlsx")
                p2, _ = sync_to_source(src, "德国报价.xlsx")
                self.assertEqual(p2, p1)          # 同内容不重复写
                src.write_bytes(b"v2")
                p3, _ = sync_to_source(src, "德国报价.xlsx")
                self.assertNotEqual(p3, p1)      # 同名不同内容加时间戳
                self.assertTrue(p3.exists())
                self.assertEqual(p1.read_bytes(), b"v1")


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
        rows, stats = importers.parse_workbook(path, "DE")
        self.assertEqual(len(rows), 9, "3 个渠道行 × 3 个重量档")
        rep = importers.import_workbook(path)
        self.assertEqual(rep["written"], 9)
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
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "源表"; source.mkdir()
            with patch.dict(os.environ, {"QUOTE_SOURCE_DIR": str(source)}), \
                    patch.object(quote_views, "INBOX", Path(tmp) / "inbox"):
                resp = self.client.post(reverse("quotes:index"), {"file": upload})
            synced = QuoteSource.objects.exclude(synced_path="").first()
            self.assertIsNotNone(synced)
            self.assertTrue(Path(synced.synced_path).exists())
            self.assertEqual(Path(synced.synced_path).parent, source)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Quote.objects.count(), 9)
        self.assertContains(resp, "报价行=9")
        self.assertContains(resp, "已同步源表")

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
            rows, _ = importers.parse_workbook(path, "DE")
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
        resp = self.client.get(reverse("quotes:compare"), {"country": "DE"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "第一卡航")
        self.assertContains(resp, "33.0")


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

    def test_price_cells_not_mistaken_for_weight_headers(self) -> None:
        from jiansu_logistics.quotes import raw_providers
        # 数据行价格(13/12.4)不能被 parse_weight_header 当单值表头
        self.assertEqual(raw_providers._weights(["德国", "13", "13", "12.4", "12.2"]), [])
        self.assertEqual(
            [w[1] for w in raw_providers._weights(
                ["国家/重量", "21-45KG", "46-100KG", "101KG", "1001KG+"])],
            [21.0, 46.0, 101.0, 1001.0])
        # 无单位的区间表头仍要认(21-50 / 0-1)
        self.assertEqual(
            [w[1] for w in raw_providers._weights(["国家", "21-50", "0-1"])],
            [21.0, 0.0])

    def test_first_card_bare_price_rows_parse(self) -> None:
        import openpyxl
        from jiansu_logistics.quotes import raw_providers
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "欧洲KK-BS K01"
        ws.append(["深圳市第一卡航国际物流有限公司"])
        ws.append(["欧洲卡航包税 ：渠道代码欧洲KK-BS K01"])
        ws.append(["国家/重量", "21-45KG", "46-100KG", "101KG", "1001KG+"])
        ws.append(["德国", "13", "13", "12.4", "12.2"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "第一卡航.xlsx"
            wb.save(path)
            rows = raw_providers.parse_first_card(path)
        self.assertGreaterEqual(len(rows), 4)
        self.assertEqual({r["country"] for r in rows}, {"DE"})
        self.assertEqual(min(r["weight_min"] for r in rows), 21.0)
        self.assertEqual(rows[0]["price"], 13)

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
    def test_failed_import_can_retry_same_message_id(self) -> None:
        bad = base64.b64encode(b"not an excel").decode()
        resp = self.client.post(reverse("quotes:bot"), data=json.dumps({
            "sender": "同事", "message_id": "m-retry",
            "file_name": "坏.xlsx", "file_b64": bad,
        }), content_type="application/json", HTTP_X_BOT_TOKEN="t0k")
        self.assertEqual(resp.status_code, 400)
        resp2 = self.client.post(reverse("quotes:bot"), data=json.dumps({
            "sender": "同事", "message_id": "m-retry",
            "file_name": "德国好.xlsx", "file_b64": self._file_b64(),
        }), content_type="application/json", HTTP_X_BOT_TOKEN="t0k")
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["quotes"], 1)

    @patch.dict(os.environ, {"WECHAT_BOT_TOKEN": "t0k"})
    def test_xlsx_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "源表"; source.mkdir()
            with patch.dict(os.environ, {"QUOTE_SOURCE_DIR": str(source)}), \
                    patch.object(quote_views, "INBOX", Path(tmp) / "inbox"):
                resp = self.client.post(reverse("quotes:bot"), data=json.dumps({
                    "sender": "同事", "message_id": "m2",
                    "file_name": "德国测试.xlsx", "file_b64": self._file_b64(),
                }), content_type="application/json", HTTP_X_BOT_TOKEN="t0k")
            self.assertTrue(Path(resp.json()["synced_path"]).exists())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["quotes"], 1)
        self.assertEqual(Quote.objects.count(), 1)
        self.assertEqual(QuoteSource.objects.get().kind, "bot")

    @patch.dict(os.environ, {"WECHAT_BOT_TOKEN": "t0k"})
    def test_archived_xls_duplicate_is_idempotent(self) -> None:
        payload = {"sender": "同事", "message_id": "m-xls",
                   "file_name": "旧报价.xls",
                   "file_b64": base64.b64encode(b"not really xls").decode()}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(quote_views, "INBOX", Path(tmp) / "inbox"):
            r1 = self.client.post(reverse("quotes:bot"), data=json.dumps(payload),
                                  content_type="application/json",
                                  HTTP_X_BOT_TOKEN="t0k")
            r2 = self.client.post(reverse("quotes:bot"), data=json.dumps(payload),
                                  content_type="application/json",
                                  HTTP_X_BOT_TOKEN="t0k")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json().get("duplicate"))
        self.assertEqual(QuoteSource.objects.count(), 1)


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


class ImportCoverageRegressionTest(TestCase):
    def _book(self):
        import openpyxl, tempfile
        from pathlib import Path
        wb = openpyxl.Workbook(); ws = wb.active
        ws.title = "01测试 — 德国 经济性排名"
        head = ["物流商", "渠道路径（领星命名）", "时效", "20KG元/KG", "50KG元/KG", "100KG元/KG"]
        ws.append(["空运（含新增报价）"]); ws.append(head)
        ws.append(["第一卡航", "空运A", "10-15天", 40.7, 33, 30])
        ws.append([])
        # 承运商残缺行(只有名字):不能把表头清掉
        ws.append(["欧克国际"])
        ws.append(["开源通达", "空运C", "8-12天", 50, 45, 40])
        # 承运商名带 mode 关键字,单独一行
        ws.append(["第一卡航"])
        ws.append(["百易卡航", "卡航D", "20-25天", 19.5, 17.5, 17])
        tmp = Path(tempfile.mkdtemp()) / "德国测试.xlsx"
        wb.save(tmp)
        return tmp

    def test_section_and_partial_rows_keep_header(self):
        from jiansu_logistics.quotes import importers
        rows, stats = importers.parse_workbook(self._book(), "DE")
        carriers = {r["carrier"] for r in rows}
        self.assertIn("开源通达", carriers)
        self.assertIn("百易卡航", carriers)
        self.assertEqual(len(rows), 9)


class ReimportVersionTest(TestCase):
    def test_reimport_refreshes_version_and_keeps_rows(self) -> None:
        from datetime import timedelta
        from django.utils import timezone
        from jiansu_logistics.quotes.importers import import_workbook
        path = QuoteImportTest()._book()
        rep = import_workbook(path)
        src = QuoteSource.objects.get()
        old = timezone.now() - timedelta(days=20)
        QuoteSource.objects.filter(pk=src.pk).update(captured_at=old)
        rep2 = import_workbook(path)
        src.refresh_from_db()
        self.assertEqual(QuoteSource.objects.count(), 1)
        self.assertGreater(src.captured_at, old)
        self.assertEqual(Quote.objects.filter(source=src).count(), rep2["written"])


class RetentionCrossCountryTest(TestCase):
    def test_same_channel_across_countries_kept(self):
        from datetime import timedelta
        from django.utils import timezone
        from jiansu_logistics.carriers.models import Carrier
        from jiansu_logistics.quotes.importers import retain_two_versions
        from jiansu_logistics.quotes.models import Quote, QuoteSource
        c = Carrier.objects.create(name="纽酷国际")
        now = timezone.now()
        for i, cty in enumerate(("DE", "FR", "GB")):
            src = QuoteSource.objects.create(kind="excel", ref=f"src{i}")
            QuoteSource.objects.filter(pk=src.pk).update(captured_at=now - timedelta(days=3 - i))
            Quote.objects.create(carrier=c, source=src, channel="欧盟海运快递专线",
                                 channel_original="欧盟海运快递专线", country=cty,
                                 price=10, weight_min=20, weight_max=100)
        removed = retain_two_versions({"纽酷国际"})
        self.assertEqual(removed, 0)  # 跨国同名不是"同渠道多版本"
        self.assertEqual(Quote.objects.count(), 3)


class TierMappingTest(TestCase):
    def setUp(self):
        from jiansu_logistics.carriers.models import Carrier
        from jiansu_logistics.quotes.models import Quote, QuoteSource
        c = Carrier.objects.create(name="第一卡航")
        src = QuoteSource.objects.create(kind="excel", ref="x")
        for lo, hi, price in ((21, 50, 33), (51, 100, 30), (101, 300, 28)):
            Quote.objects.create(carrier=c, source=src, channel="空派A", country="DE",
                                 product="", mode="air", weight_min=lo,
                                 weight_max=hi, price=price, transit_min=10, transit_max=15)

    def test_bands_map_to_20_50_100(self):
        from jiansu_logistics.quotes.analysis import tier_rows
        rows = tier_rows("DE", "通用")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["p20"], rows[0]["p50"], rows[0]["p100"]), (33.0, 30.0, 28.0))
        self.assertEqual(rows[0]["time"], "10-15天")

    def test_candidates_dedupe_by_channel(self):
        from jiansu_logistics.carriers.models import Carrier
        from jiansu_logistics.quotes.analysis import candidates
        from jiansu_logistics.quotes.models import Quote, QuoteSource
        c2 = Carrier.objects.create(name="乐天集运")
        src = QuoteSource.objects.create(kind="excel", ref="y")
        for i in range(10):
            Quote.objects.create(carrier=c2, source=src, channel="经济线",
                                 channel_original="经济线", country="DE",
                                 product=f"P{i}", mode="air", weight_min=20,
                                 weight_max=49, price=50 + i, transit_min=9,
                                 transit_max=12)
        got = candidates("DE", 20, mode="air", top=5)
        keys = {(q.carrier_id, q.channel) for q in got}
        self.assertEqual(len(keys), len(got))  # 同渠道不重复占名额


class NextslsParserTest(TestCase):
    def test_didadi_blocks(self):
        import openpyxl, tempfile
        from pathlib import Path
        from jiansu_logistics.quotes.raw_nextsls import parse_didadi
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "欧卡航专线(BS)"
        ws.append(["收货地", "目的区域", "仓库编码/派送区域", "(按KG计价)"])
        ws.append(["", "", "", "≥21KG+", "≥51KG+"])
        ws.append(["东莞", "德国", "WRO5/DTM2", 17, 16.5, "23-30天"])
        ws.append(["", "法国", "CDG7", 20.5, 20, "23-30天"])
        p = Path(tempfile.mkdtemp()) / "26-11-30 嘀嗒嘀最新欧英包税(BS)·报价表.xlsx"
        wb.save(p)
        rows = parse_didadi(p)
        self.assertTrue(rows)
        self.assertEqual({r["country"] for r in rows}, {"DE", "FR"})
        self.assertTrue(any("包税" in r["channel"] for r in rows))


class EuropeOnlyTest(TestCase):
    def _us_book(self):
        import openpyxl, tempfile
        from pathlib import Path
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "01测试 — 美国 经济性排名"
        ws.append(["物流商", "渠道路径（领星命名）", "时效", "20KG元/KG"])
        ws.append(["某货代", "美国空派", "8-10天", 50])
        p = Path(tempfile.mkdtemp()) / "美国测试.xlsx"
        wb.save(p)
        return p

    def test_non_europe_import_rejected(self):
        from jiansu_logistics.quotes.importers import import_workbook
        with self.assertRaises(ValueError):
            import_workbook(self._us_book(), "US")

    def test_prune_command(self):
        from django.core.management import call_command
        from jiansu_logistics.carriers.models import Carrier
        from jiansu_logistics.quotes.models import Quote, QuoteSource
        c = Carrier.objects.create(name="某货代")
        src = QuoteSource.objects.create(kind="excel", ref="p")
        for cty in ("DE", "US", "JP"):
            Quote.objects.create(carrier=c, source=src, channel="X", channel_original="X",
                                 country=cty, price=10, weight_min=20, weight_max=100)
        call_command("quotes_prune_non_europe", "--write", "--confirm", "2",
                     stdout=type("W", (), {"write": lambda *a: None})())
        self.assertEqual(sorted(Quote.objects.values_list("country", flat=True)), ["DE"])


class LogisticsPreviewTest(TestCase):
    def setUp(self):
        from jiansu_logistics.carriers.models import Carrier
        from jiansu_logistics.quotes.models import Quote, QuoteSource
        src = QuoteSource.objects.create(kind="excel", ref="p")
        def add(name, price, tmin, tmax, channel):
            c, _ = Carrier.objects.get_or_create(name=name)
            Quote.objects.create(carrier=c, source=src, channel=channel,
                                 channel_original=channel, country="DE", product="",
                                 price=price, weight_min=20, weight_max=49,
                                 transit_min=tmin, transit_max=tmax, mode="truck")
        add("快线货代", 20, 10, 12, "快线包税")
        add("慢线货代", 10, 30, 40, "慢线包税")
        add("无时效货代", 5, None, None, "未知包税")

    def test_days_filter_and_unknown_excluded(self):
        from django.core.management import call_command
        out = []
        call_command("logistics_preview", "--country", "DE", "--weight", "20",
                     "--days", "15", stdout=type("W", (), {"write": out.append})())
        text = "".join(out)
        self.assertIn("快线货代", text)
        self.assertNotIn("慢线货代 ·", text)
        self.assertIn("400.00", text)

    def test_warehouse_filter(self):
        from django.core.management import call_command
        from jiansu_logistics.carriers.models import Carrier
        from jiansu_logistics.quotes.models import Quote, QuoteSource
        c = Carrier.objects.create(name="法线货代")
        src = QuoteSource.objects.create(kind="excel", ref="pf")
        Quote.objects.create(carrier=c, source=src, channel="法线包税CDG7",
                             channel_original="法线包税CDG7", country="FR", product="",
                             destination="CDG7", price=18, weight_min=20,
                             weight_max=99, transit_min=10, transit_max=12, mode="truck")
        Quote.objects.create(carrier=c, source=src, channel="法线包税XOR1",
                             channel_original="法线包税XOR1", country="FR", product="",
                             destination="XOR1", price=10, weight_min=20,
                             weight_max=99, transit_min=10, transit_max=12, mode="truck")
        out = []
        call_command("logistics_preview", "--country", "FR", "--weight", "20",
                     "--warehouse", "CDG7", stdout=type("W", (), {"write": out.append})())
        text = "".join(out)
        self.assertIn("目标仓=CDG7", text)
        self.assertIn("18.00", text)
        self.assertNotIn("10.00", text)

    def test_cheapest_without_days(self):
        from django.core.management import call_command
        out = []
        call_command("logistics_preview", "--country", "DE", "--weight", "20",
                     stdout=type("W", (), {"write": out.append})())
        self.assertIn("无时效货代", "".join(out))


class LogisticsPreviewInteractiveTest(TestCase):
    def setUp(self):
        from jiansu_logistics.carriers.models import Carrier
        from jiansu_logistics.quotes.models import Quote, QuoteSource
        c = Carrier.objects.create(name="快线货代")
        src = QuoteSource.objects.create(kind="excel", ref="pi")
        Quote.objects.create(carrier=c, source=src, channel="快线包税",
                             channel_original="快线包税", country="DE", product="",
                             price=20, weight_min=20, weight_max=99,
                             transit_min=10, transit_max=12, mode="truck")

    def test_interactive_prompts_and_recommends(self):
        import io as _io
        from unittest.mock import patch
        from django.core.management import call_command
        inputs = iter(["DE", "", "耳塞", "50", "3", "30", "1", "n"])
        out = []
        # 强制非 TTY:否则 Windows 环境下拉选择会等真实键盘
        with patch("sys.stdin", _io.StringIO()), \
                patch("builtins.input", side_effect=lambda *_: next(inputs)):
            call_command("logistics_preview", "--interactive",
                         stdout=type("W", (), {"write": out.append})())
        text = "".join(out)
        self.assertIn("快线货代", text)
        self.assertIn("1000.00", text)

    def test_missing_args_non_interactive_errors(self):
        import io as _io
        from unittest.mock import patch
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with patch("sys.stdin", _io.StringIO()):  # 强制非 TTY,避免交互挂起
            with self.assertRaises(CommandError):
                call_command("logistics_preview")


class QuotesSyncCommandTest(TestCase):
    """排名表变化检测:dry-run 不写,--apply 后幂等。"""

    def _book(self, path: Path, price: float = 19) -> None:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "01测试 — 德国 经济性排名"
        ws.append(["空运（含新增报价）"])
        ws.append(["物流商", "渠道", "渠道路径（领星命名）", "时效", "20KG元/KG"])
        ws.append(["百易", "BY16-中欧卡航包税-快卡",
                   "德国 卡航 带电 包税 快递派（普卡）", "20-25天", price])
        wb.save(path)

    def test_dry_run_then_apply_is_idempotent(self) -> None:
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "德国物流渠道产品经济性排名-20261211.xlsx"
            self._book(path)
            call_command("quotes_sync", dir=tmp, stdout=io.StringIO())
            self.assertEqual(Quote.objects.count(), 0)      # dry-run 不写
            self.assertEqual(QuoteSource.objects.count(), 0)
            call_command("quotes_sync", dir=tmp, apply=True, stdout=io.StringIO())
            self.assertEqual(Quote.objects.count(), 1)
            src = QuoteSource.objects.get()
            self.assertEqual(len(src.sha256), 64)
            call_command("quotes_sync", dir=tmp, stdout=io.StringIO())
            self.assertEqual(Quote.objects.count(), 1)      # 未变化不重导

    def test_picks_newest_by_filename_date_not_mtime(self) -> None:
        from .freshness import ranking_files
        with tempfile.TemporaryDirectory() as tmp:
            old_date = Path(tmp) / "德国物流渠道产品经济性排名-20261101.xlsx"
            new_date = Path(tmp) / "德国物流渠道产品经济性排名-20261201.xlsx"
            old_date.write_bytes(b"old")
            new_date.write_bytes(b"new")
            os.utime(old_date, None)                     # 旧日期反而是最后修改
            picked = ranking_files(Path(tmp))
            self.assertEqual(picked["DE"].name, new_date.name)

    def test_apply_continues_when_one_country_fails(self) -> None:
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with tempfile.TemporaryDirectory() as tmp:
            self._book(Path(tmp) / "德国物流渠道产品经济性排名-20261211.xlsx")
            import openpyxl
            wb = openpyxl.Workbook()
            wb.active.title = "说明"
            wb.active.append(["某货代报价,无欧洲价格行"])
            wb.save(Path(tmp) / "法国物流渠道产品经济性排名-20261211.xlsx")
            with self.assertRaises(CommandError):
                call_command("quotes_sync", dir=tmp, apply=True, stdout=io.StringIO())
            self.assertEqual(Quote.objects.count(), 1)   # 德国照常入库

    def test_stale_banner_detects_changed_file(self) -> None:
        from django.core.management import call_command
        from .freshness import stale_countries
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "德国物流渠道产品经济性排名-20261211.xlsx"
            self._book(path)
            with patch.dict(os.environ, {"QUOTE_RANKING_DIR": tmp}):
                self.assertEqual(stale_countries(), ["DE"])  # 从未导入
                call_command("quotes_sync", dir=tmp, apply=True, stdout=io.StringIO())
                self.assertEqual(stale_countries(), [])
                self._book(path, price=20)                  # 内容变了
                self.assertEqual(stale_countries(), ["DE"])
                # 文件被占用/读不了:提示重导,不能抛异常
                with patch("pathlib.Path.read_bytes", side_effect=OSError("locked")):
                    self.assertEqual(stale_countries(), ["DE"])
