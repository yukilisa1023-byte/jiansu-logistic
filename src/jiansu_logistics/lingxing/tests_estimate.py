from django.test import SimpleTestCase, TestCase

from jiansu_logistics.lingxing.management.commands.estimate_fees import (
    boxes_from_detail,
    chargeable_kg,
    seller_country,
    min_box_kg,
    parse_box_count,
    pick_rate,
)


class EstimateFeesTests(SimpleTestCase):
    def test_box_range_counts(self):
        self.assertEqual(parse_box_count({"box_range": "1-3"}), 3)
        self.assertEqual(parse_box_count({"box_range": "4"}), 1)
        self.assertEqual(parse_box_count({"box_num": 3}), 3)
        self.assertEqual(parse_box_count({}), 1)

    def test_detail_boxes_expand_range(self):
        detail = {"box_list": [
            {"cg_box_weight": 12.6, "cg_box_length": 53, "cg_box_width": 40,
             "cg_box_height": 27, "box_range": "1-3"},
            {"cg_box_weight": 13.85, "cg_box_length": 50, "cg_box_width": 44,
             "cg_box_height": 31, "box_range": "4"},
        ]}
        boxes = boxes_from_detail(detail)
        self.assertEqual(len(boxes), 4)

    def test_chargeable_uses_volume_and_min_box(self):
        boxes = [
            {"weight": 10, "length": 60, "width": 50, "height": 40},  # 20kg 体积重
            {"weight": 11.5, "length": 51, "width": 31, "height": 42},  # 11.5kg 实重
        ]
        self.assertEqual(chargeable_kg(boxes), 31.5)
        self.assertEqual(chargeable_kg(boxes, min_box=12), 32.0)

    def test_pick_rate_picks_tier_and_skips_zero(self):
        freight = [
            {"country_code": "GB", "billing_weight_start": "12", "billing_price": 0},
            {"country_code": "GB", "billing_weight_start": "21", "billing_price": "18.5"},
            {"country_code": "GB", "billing_weight_start": "101", "billing_price": "16.5"},
            {"country_code": "FR", "billing_weight_start": "21", "billing_price": "42.05"},
            {"country_code": "FR", "billing_weight_start": "50", "billing_price": "29"},
        ]
        self.assertEqual(pick_rate(freight, "GB", 108), 16.5)
        self.assertEqual(pick_rate(freight, "GB", 15), 18.5)
        self.assertEqual(pick_rate(freight, "FR", 89.48), 29)
        self.assertIsNone(pick_rate(freight, "DE", 10))

    def test_min_box_by_provider(self):
        self.assertEqual(min_box_kg("欧克国际", "德国 限时达"), 12.0)
        self.assertEqual(min_box_kg("欧克国际", "英国 空派"), 10.0)
        self.assertEqual(min_box_kg("欧克国际", "", country="GB"), 10.0)
        self.assertEqual(min_box_kg("百易卡航", "法国 卡航"), 0.0)

    def test_min_box_env_override(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"ESTIMATE_MIN_BOX_JSON":
                                     '{"百易":{"*":5},"欧克":{"GB":9}}'}):
            self.assertEqual(min_box_kg("百易卡航", "法国 卡航"), 5.0)
            self.assertEqual(min_box_kg("欧克国际", "", country="GB"), 9.0)
            self.assertEqual(min_box_kg("欧克国际", "德国"), 12.0)

class SellerCountryTest(TestCase):
    def test_requires_seller_profile(self):
        code, err = seller_country("不存在的店铺")
        self.assertEqual(code, "")
        self.assertIn("店铺表没有", err)

    def test_reads_seller_country(self):
        from jiansu_logistics.lingxing.models import Seller
        Seller.objects.create(sid=1, name="测试店", country="法国")
        self.assertEqual(seller_country("测试店"), ("FR", None))
