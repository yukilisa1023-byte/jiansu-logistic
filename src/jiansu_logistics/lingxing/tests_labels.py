from django.test import SimpleTestCase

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
        boxes = [{"box_id": "FBA1U000001",
                  "products": [{"sku": "A"}, {"sku": "B"}]}]
        self.assertEqual(goods_by_box(boxes, {"A": "甲", "B": "乙"}), "甲+乙1箱")
