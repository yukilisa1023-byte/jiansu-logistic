from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .labels_summary import goods_by_box


class LabelsSummaryTests(SimpleTestCase):
    def test_consecutive_box_ranges(self):
        boxes = [
            {"box_id": "FBA1U000002", "products": [{"sku": "BLUE"}]},
            {"box_id": "FBA1U000001", "products": [{"sku": "BLUE"}]},
            {"box_id": "FBA1U000003", "products": [{"sku": "SILVER"}]},
        ]
        names = {"BLUE": "蓝瓶蓝塞", "SILVER": "银瓶黑塞"}
        self.assertEqual(goods_by_box(boxes, names),
                         "蓝瓶蓝塞1-2箱、银瓶黑塞3箱")

    def test_mixed_box(self):
        boxes = [{"box_id": "FBA1U000001", "products": [
            {"sku": "A", "quantity": 2}, {"sku": "B", "quantity": 1}]}]
        self.assertEqual(goods_by_box(boxes, {"A": "甲", "B": "乙"}),
                         "混装(甲×2+乙×1)1箱")


class LabelsPageTest(TestCase):
    def setUp(self) -> None:
        user = User.objects.create_superuser("_labels", "l@example.com", "x")
        self.client.force_login(user)

    @staticmethod
    def seed_invoice(tmp, verified=True):
        from pathlib import Path

        from jiansu_logistics.lingxing.models import PlanItem, ShipmentPlan
        plan, _ = ShipmentPlan.objects.get_or_create(ispg_id=1,
                                                     defaults={"seq": "RP1"})
        PlanItem.objects.create(
            plan=plan, isp_id=1,
            raw_json={"mws_relate": [{"shipment_mws_sn": "FBA15TEST001"}]})
        forms = Path(tmp) / "data" / "forms"
        forms.mkdir(parents=True, exist_ok=True)
        f = forms / "FBA15TEST001_欧克.xlsx"
        f.write_bytes(b"x")
        if not verified:
            Path(str(f) + ".UNVERIFIED").write_text("{}", encoding="utf-8")

    @patch("jiansu_logistics.lingxing.views._run_cmd",
           return_value="完成 1/1 票")
    def test_fwlabels_button_runs_pipeline_labels(self, run) -> None:
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, \
                self.settings(BASE_DIR=Path(tmp)):
            self.seed_invoice(tmp)
            r = self.client.post(reverse("lingxing:labels"),
                                 {"plan": "RP1", "action": "fwlabels"})
        run.assert_called_once_with("pipeline_labels", plan="RP1")
        self.assertContains(r, "完成 1/1 票")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="x")
    def test_unverified_invoice_blocks_fwlabels(self, run) -> None:
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, \
                self.settings(BASE_DIR=Path(tmp)):
            self.seed_invoice(tmp, verified=False)
            r = self.client.post(reverse("lingxing:labels"),
                                 {"plan": "RP1", "action": "fwlabels"})
        run.assert_not_called()
        self.assertContains(r, "未核验")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="dry ok")
    @patch("jiansu_logistics.lingxing.labels_ops.save_labels")
    def test_feishu_action_does_not_regenerate_labels(self, save, run) -> None:
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, \
                self.settings(BASE_DIR=Path(tmp)):
            self.seed_invoice(tmp)
            d = Path(tmp) / "data" / "fw_labels" / "百易" / "RP1"
            d.mkdir(parents=True)
            (d / "BY1.pdf").write_bytes(b"%PDF-1.4")
            fba = Path(tmp) / "data" / "labels" / "RP1"
            fba.mkdir(parents=True)
            (fba / "FBA1.pdf").write_bytes(b"%PDF-1.4")
            self.client.post(reverse("lingxing:labels"),
                             {"plan": "RP1", "action": "feishu", "dry_run": "1"})
        save.assert_not_called()
        run.assert_called_once_with("feishu_send_labels", plan="RP1", dry_run=True)

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="dry ok")
    def test_feishu_requires_fw_label(self, run) -> None:
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, \
                self.settings(BASE_DIR=Path(tmp)):
            r = self.client.post(reverse("lingxing:labels"),
                                 {"plan": "RP1", "action": "feishu", "dry_run": "1"})
        run.assert_not_called()
        self.assertContains(r, "物流发票")
