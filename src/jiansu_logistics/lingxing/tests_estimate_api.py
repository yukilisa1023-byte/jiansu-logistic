import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Channel, PlanItem, ShipmentPlan


class EstimateApiTest(TestCase):
    def setUp(self) -> None:
        user = User.objects.create_user("运营", password="x", is_staff=True)
        self.client.force_login(user)
        self.plan = ShipmentPlan.objects.create(ispg_id=1, seq="RP1")
        PlanItem.objects.create(plan=self.plan, isp_id=1, nation="德国",
                                logistics_name="欧克德国卡航")
        Channel.objects.create(
            lingxing_id="C1", channel_name="欧克德国卡航",
            provider_name="欧克国际",
            raw_json={"freight": [
                {"country_code": "DE", "billing_weight_start": "0",
                 "billing_price": "20"},
                {"country_code": "DE", "billing_weight_start": "12",
                 "billing_price": "18"},
            ]})
        self.url = reverse("lingxing:estimate-api")

    def post(self, boxes):
        return self.client.post(self.url, data=json.dumps(
            {"plan": "RP1", "boxes": boxes}), content_type="application/json")

    def test_chargeable_weight_min_box_and_rate(self) -> None:
        r = self.post([{"l": 10, "w": 10, "h": 10, "kg": 5}])
        d = r.json()
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["weight"], 12.0, "欧克德国每箱底重 12kg")
        self.assertEqual(d["rate"], 18.0)
        self.assertEqual(d["fee"], 216.0)
        self.assertEqual(d["country"], "DE")

    def test_incomplete_box_rejected(self) -> None:
        d = self.post([{"l": 10, "w": 10, "h": 10, "kg": 0}]).json()
        self.assertFalse(d["ok"])
        self.assertIn("箱规", d["error"])

    def test_unknown_channel(self) -> None:
        Channel.objects.all().delete()
        d = self.post([{"l": 10, "w": 10, "h": 10, "kg": 5}]).json()
        self.assertFalse(d["ok"])
        self.assertIn("渠道", d["error"])
