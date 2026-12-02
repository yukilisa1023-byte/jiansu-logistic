from datetime import date

from django.core.management import call_command
from django.test import TestCase

from .models import Carrier, CarrierIncident


class CarrierTrustTest(TestCase):
    def test_summary_counts_loss(self) -> None:
        c = Carrier.objects.create(name="运达通")
        CarrierIncident.objects.create(carrier=c, kind="lost", occurred_on=date.today(),
                                       reference="YDT1", qty=2)
        CarrierIncident.objects.create(carrier=c, kind="damaged", occurred_on=date.today())
        out = []
        call_command("carrier_trust", stdout=type("W", (), {"write": out.append})())
        text = "".join(out)
        self.assertIn("运达通", text)
        self.assertIn("丢货", text)


class IncidentLinkTest(TestCase):
    def test_link_by_shipment_sn_and_provider_mismatch(self) -> None:
        from datetime import date
        from jiansu_logistics.lingxing.models import Shipment
        from .models import Carrier, CarrierIncident
        ship = Shipment.objects.create(lingxing_id=1, shipment_sn="SP-T1",
                                       logistics_provider_name="运达通")
        c = Carrier.objects.create(name="运达通")
        inc = CarrierIncident.objects.create(carrier=c, kind="lost",
                                             occurred_on=date.today(), reference="SP-T1")
        from django.core.management import call_command
        out = []
        call_command("carrier_incident_link", "--write", "--confirm", "1",
                     stdout=type("W", (), {"write": out.append})())
        inc.refresh_from_db()
        self.assertEqual(inc.shipment_id, ship.pk)
        # 物流商不一致要报
        c2 = Carrier.objects.create(name="欧克")
        CarrierIncident.objects.create(carrier=c2, kind="lost",
                                       occurred_on=date.today(), reference="SP-T1")
        out2 = []
        call_command("carrier_incident_link", stdout=type("W", (), {"write": out2.append})())
        self.assertIn("物流商不一致", "".join(out2))


class TrustScoreTest(TestCase):
    def test_score_and_grade(self) -> None:
        from .services import trust_score
        self.assertEqual(trust_score(1000, 1, 0, 0, 0), (99.0, "A"))
        self.assertEqual(trust_score(1000, 2, 1, 1, 0)[1], "B")
        self.assertEqual(trust_score(0, 3, 0, 2, 3)[1], "D")


class IncidentPageTest(TestCase):
    def test_staff_can_add_incident(self) -> None:
        from django.contrib.auth import get_user_model
        from django.urls import reverse
        u = get_user_model().objects.create_user("op", password="x", is_staff=True)
        self.client.force_login(u)
        c = Carrier.objects.create(name="运达通")
        r = self.client.post(reverse("carriers:incidents"), {
            "carrier": c.pk, "kind": "lost", "occurred_on": date.today().isoformat(),
            "reference": "FBA15TEST", "sku": "MEA-RFG-01GN", "qty": "2",
            "claim_status": "filed", "description": "测试录入"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(CarrierIncident.objects.filter(description="测试录入").count(), 1)
