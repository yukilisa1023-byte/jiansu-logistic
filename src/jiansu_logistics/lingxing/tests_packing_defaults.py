from decimal import Decimal

from django.test import TestCase

from .models import PlanItem, Product, ShipmentPlan
from .views import _packing_defaults


class PackingDefaultsTest(TestCase):
    def item(self, raw):
        plan = ShipmentPlan.objects.create(ispg_id=1, seq="RP1")
        return PlanItem.objects.create(plan=plan, isp_id=1, sku="SKU1",
                                       msku="MSKU1", raw_json=raw)

    def test_falls_back_to_product_box_specs(self) -> None:
        Product.objects.create(lingxing_id=1, sku="SKU1", box_l=Decimal("53"),
                               box_w=Decimal("40"), box_h=Decimal("27"),
                               box_weight=Decimal("12.6"))
        got = _packing_defaults([self.item({})])
        self.assertEqual(float(got["length"]), 53)
        self.assertEqual(float(got["height"]), 27)
        self.assertEqual(float(got["weight"]), 12.6)

    def test_plan_values_win(self) -> None:
        Product.objects.create(lingxing_id=2, sku="SKU1", box_l=Decimal("53"),
                               box_w=Decimal("40"), box_h=Decimal("27"),
                               box_weight=Decimal("12.6"))
        got = _packing_defaults([self.item({
            "cg_box_length": 60, "cg_box_width": "", "cg_box_height": 30,
            "cg_box_weight": ""})])
        self.assertEqual(got["length"], 60)
        self.assertEqual(got["height"], 30)
        self.assertEqual(float(got["width"]), 40)
        self.assertEqual(float(got["weight"]), 12.6)
