import io
from datetime import date

from django.core.management import call_command
from django.test import TestCase

from .models import Carrier, CarrierIncident
from .services import trust_score


class ManualScoreTest(TestCase):
    def test_manual_score_only_caps(self) -> None:
        self.assertEqual(trust_score(100, 0, 0, 0, 0, manual_score=60), (60.0, "C"))
        auto, _ = trust_score(10, 1, 0, 0, 0)
        capped, _ = trust_score(10, 1, 0, 0, 0, manual_score=95)
        self.assertEqual(capped, auto, "人工分不能抬高自动分")

    def test_command_set_and_clear(self) -> None:
        c = Carrier.objects.create(name="测试物流")
        call_command("carrier_score", carrier="测试物流", score=55,
                     note="私下知道丢过件", stdout=io.StringIO())
        c.refresh_from_db()
        self.assertEqual(c.manual_score, 55)
        self.assertIn("丢过件", c.manual_note)
        call_command("carrier_score", carrier="测试物流", clear=True, stdout=io.StringIO())
        c.refresh_from_db()
        self.assertIsNone(c.manual_score)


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


class ResolveShipmentTest(TestCase):
    def test_ambiguous_reference_returns_none(self) -> None:
        from jiansu_logistics.lingxing.models import Shipment
        from .services import resolve_shipment
        Shipment.objects.create(lingxing_id=1, shipment_sn="A", raw_json={"x": "REF1"})
        Shipment.objects.create(lingxing_id=2, shipment_sn="B", raw_json={"x": "REF1"})
        self.assertIsNone(resolve_shipment("REF1"))
        Shipment.objects.create(lingxing_id=3, shipment_sn="C", raw_json={"x": "ONLY"})
        self.assertEqual(resolve_shipment("ONLY").shipment_sn, "C")


class TrustScoreTest(TestCase):
    def test_score_and_grade(self) -> None:
        from .services import trust_score
        self.assertEqual(trust_score(1000, 1, 0, 0, 0), (99.0, "A"))
        self.assertEqual(trust_score(1000, 2, 1, 1, 0)[1], "B")
        self.assertEqual(trust_score(0, 3, 0, 2, 3)[1], "D")


class IncidentAddCommandTest(TestCase):
    def test_add_command_links_shipment(self) -> None:
        from jiansu_logistics.lingxing.models import Shipment
        from .models import Carrier, CarrierIncident
        Carrier.objects.create(name="运达通")
        ship = Shipment.objects.create(lingxing_id=9, shipment_sn="SP-T9",
                                       logistics_provider_name="运达通")
        call_command("carrier_incident_add", "--carrier", "运达通", "--kind", "lost",
                     "--ref", "SP-T9", "--sku", "MEA-RFG-01GN", "--qty", "2",
                     "--desc", "测试")
        inc = CarrierIncident.objects.get(description="测试")
        self.assertEqual(inc.shipment_id, ship.pk)


class CarrierAliasTest(TestCase):
    def test_alias_resolution_and_provider_match(self):
        from .services import carrier_for_name, provider_matches
        c = Carrier.objects.create(name="欧克国际", aliases="欧克")
        self.assertEqual(carrier_for_name("欧克"), c)
        self.assertEqual(carrier_for_name("欧克国际"), c)
        self.assertTrue(provider_matches("欧克国际", c))
        self.assertFalse(provider_matches("百易卡航", c))

    def test_incident_add_uses_alias_and_snapshot(self):
        from datetime import date
        from django.core.management import call_command
        from jiansu_logistics.lingxing.models import Shipment
        c = Carrier.objects.create(name="运达通卡航", aliases="运达通")
        Shipment.objects.create(lingxing_id=77, shipment_sn="SP-ALIAS",
                                logistics_provider_name="运达通卡航")
        call_command("carrier_incident_add", "--carrier", "运达通", "--ref", "SP-ALIAS",
                     "--desc", "别名录入", stdout=type("W", (), {"write": lambda *a: None})())
        inc = CarrierIncident.objects.get(description="别名录入")
        self.assertEqual(inc.carrier_id, c.pk)
        self.assertEqual(inc.shipment_sn, "SP-ALIAS")
