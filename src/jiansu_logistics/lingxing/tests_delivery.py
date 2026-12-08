from unittest.mock import patch

from django.test import SimpleTestCase

from . import delivery_ops


class DeliveryCommitValidationTest(SimpleTestCase):
    def test_requires_mode_and_window(self) -> None:
        view = {"sid": 1, "inbound_plan_id": "p1", "options": [{
            "status": "ACCEPTED", "shipments": [{"shipment_id": "sh-1", "wh": "B"}]}]}
        with patch.object(delivery_ops.placement_ops, "placement_options",
                          return_value=(view, None)), \
                patch.object(delivery_ops.sta_ops, "ensure_active_sta",
                             return_value=("p1", None)):
            res = delivery_ops.delivery_commit("RP1", [
                {"shipment_id": "sh-1", "window_id": "w1", "transport_mode": ""},
                {"shipment_id": "sh-1", "window_id": "", "transport_mode": "陆运"},
            ])
        self.assertIn("运输方式", res[0]["error"])
        self.assertIn("送达档位", res[1]["error"])


class DeliveryViewConcurrencyTest(SimpleTestCase):
    def test_queries_every_shipment_and_keeps_order(self) -> None:
        view = {"sid": 1, "inbound_plan_id": "p1", "options": [{
            "status": "ACCEPTED", "shipments": [
                {"shipment_id": "sh-1", "wh": "BER8"},
                {"shipment_id": "sh-2", "wh": "DTM2"},
            ]}]}

        def wins(_sid, _pid, shid):
            return [{"deliveryWindowOptionId": f"w-{shid}", "startDate": "2027-01-01",
                     "endDate": "2027-12-31"}], None

        def spd(_sid, _pid, shid):
            return [{"transportationOptionId": f"o-{shid}", "alphaCode": "Other",
                     "shippingMode": delivery_ops.placement_ops.SPD_MODE,
                     "shippingSolution": delivery_ops.placement_ops.OWN_CARRIER}], None

        with patch.object(delivery_ops.placement_ops, "placement_options",
                          return_value=(view, None)), \
                patch.object(delivery_ops.sta_ops, "ensure_active_sta",
                             return_value=("p1", None)), \
                patch.object(delivery_ops, "channel_aging",
                             return_value=(30, "测试", "德国空派")), \
                patch.object(delivery_ops, "ensure_windows", side_effect=wins) as ew, \
                patch.object(delivery_ops, "transport_spd", side_effect=spd) as ts:
            out, err = delivery_ops.delivery_view("RP1")

        self.assertIsNone(err)
        self.assertEqual([s["shipment_id"] for s in out["shipments"]], ["sh-1", "sh-2"])
        self.assertEqual(ew.call_count, 2)
        self.assertEqual(ts.call_count, 2)
        self.assertEqual(out["shipments"][1]["auto_window"], "w-sh-2")
