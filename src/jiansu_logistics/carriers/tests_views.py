from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from jiansu_logistics.audit.models import AuditLog
from jiansu_logistics.lingxing.models import Shipment

from .models import Carrier, CarrierIncident


class CarrierPageTest(TestCase):
    def setUp(self) -> None:
        self.admin = User.objects.create_superuser("超管", "a@example.com", "x")
        self.carrier = Carrier.objects.create(name="运达通")
        self.ship = Shipment.objects.create(lingxing_id=1, shipment_sn="YDT001",
                                            logistics_provider_name="运达通卡航")

    def test_page_renders(self) -> None:
        self.client.force_login(self.admin)
        r = self.client.get(reverse("carriers:index"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "运达通")

    def test_incident_add_links_shipment(self) -> None:
        self.client.force_login(self.admin)
        r = self.client.post(reverse("carriers:index"), {
            "action": "incident", "carrier_id": self.carrier.pk, "kind": "lost",
            "occurred_on": date.today().isoformat(), "reference": "YDT001",
            "sku": "SKU1", "qty": "2", "claim_status": "filed",
        })
        self.assertEqual(r.status_code, 200)
        inc = CarrierIncident.objects.get()
        self.assertEqual(inc.shipment, self.ship)
        self.assertEqual(inc.shipment_sn, "YDT001")
        self.assertContains(r, "已关联发货单")

    def test_score_caps_and_audits(self) -> None:
        self.client.force_login(self.admin)
        self.client.post(reverse("carriers:index"), {
            "action": "score", "carrier_id": self.carrier.pk,
            "score": "40", "manual_note": "私下知道丢过件",
        })
        self.carrier.refresh_from_db()
        self.assertEqual(self.carrier.manual_score, 40)
        self.assertTrue(AuditLog.objects.filter(action="carrier_score.set").exists())

    def test_readonly_staff_cannot_write(self) -> None:
        user = User.objects.create_user("只读", password="x", is_staff=True)
        self.client.force_login(user)
        r = self.client.post(reverse("carriers:index"), {
            "action": "incident", "carrier_id": self.carrier.pk, "kind": "lost",
        })
        self.assertContains(r, "只读账号无写权限")
        self.assertFalse(CarrierIncident.objects.exists())

    def test_sync_write_requires_confirm(self) -> None:
        self.client.force_login(self.admin)
        r = self.client.post(reverse("carriers:index"), {
            "action": "sync", "run": "write", "confirm": "",
        })
        self.assertContains(r, "先试跑")

    @patch("jiansu_logistics.carriers.views._run", return_value="dry ok")
    def test_dry_button_never_writes_even_with_confirm_text(self, run) -> None:
        self.client.force_login(self.admin)
        self.client.post(reverse("carriers:index"), {
            "action": "sync", "run": "dry", "confirm": "5",
        })
        run.assert_called_once_with("carrier_sync", write=False)
