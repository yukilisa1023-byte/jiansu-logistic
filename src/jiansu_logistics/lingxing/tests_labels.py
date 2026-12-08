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

    @patch("jiansu_logistics.lingxing.views._run_cmd",
           return_value="完成 1/1 票")
    def test_fwlabels_button_runs_pipeline_labels(self, run) -> None:
        r = self.client.post(reverse("lingxing:labels"),
                             {"plan": "RP1", "action": "fwlabels"})
        run.assert_called_once_with("pipeline_labels", plan="RP1")
        self.assertContains(r, "完成 1/1 票")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="dry ok")
    @patch("jiansu_logistics.lingxing.labels_ops.save_labels")
    def test_feishu_action_does_not_regenerate_labels(self, save, run) -> None:
        self.client.post(reverse("lingxing:labels"),
                         {"plan": "RP1", "action": "feishu", "dry_run": "1"})
        save.assert_not_called()
        run.assert_called_once_with("feishu_send_labels", plan="RP1", dry_run=True)
