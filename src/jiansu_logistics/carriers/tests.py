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
