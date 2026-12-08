from django.test import TestCase

from .models import PlanItem, ShipmentPlan
from .sync import prune_missing_plans


class PruneMissingPlansTest(TestCase):
    def make(self, seq, ispg, sta="", mws=None):
        plan = ShipmentPlan.objects.create(ispg_id=ispg, seq=seq)
        PlanItem.objects.create(plan=plan, isp_id=ispg, sta_inbound_plan_id=sta,
                                raw_json={"mws_relate": mws} if mws else {})
        return plan

    def test_prunes_only_unbuilt_missing_plans(self) -> None:
        kept_seen = self.make("RP-SEEN", 1)
        deleted = self.make("RP-GONE", 2)
        kept_sta = self.make("RP-STA", 3, sta="wf-1")
        kept_fba = self.make("RP-FBA", 4, mws=[{"shipment_mws_sn": "FBA15TEST0001"}])

        removed = prune_missing_plans([{"ispg_id": 1}])

        self.assertEqual(removed, 1)
        self.assertTrue(ShipmentPlan.objects.filter(pk=kept_seen.pk).exists())
        self.assertFalse(ShipmentPlan.objects.filter(pk=deleted.pk).exists())
        self.assertTrue(ShipmentPlan.objects.filter(pk=kept_sta.pk).exists())
        self.assertTrue(ShipmentPlan.objects.filter(pk=kept_fba.pk).exists())

    def test_empty_fetch_does_not_prune(self) -> None:
        self.make("RP-X", 9)
        self.assertEqual(prune_missing_plans([]), 0)
        self.assertEqual(ShipmentPlan.objects.count(), 1)
