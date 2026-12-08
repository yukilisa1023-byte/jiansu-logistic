from unittest.mock import patch

from django.test import SimpleTestCase

from . import delivery_ops


class TransportSpdFilterTest(SimpleTestCase):
    def call(self, items):
        with patch.object(delivery_ops.client, "call",
                          return_value=({"transportVOList": items}, None)):
            return delivery_ops.transport_spd(1, "pid", "shid")

    def test_only_spd_kept(self) -> None:
        out, err = self.call([
            {"alphaCode": "Other", "shippingMode": "FREIGHT_LTL",
             "shippingSolution": "USE_YOUR_OWN_CARRIER"},
            {"alphaCode": "Other", "shippingMode": "GROUND_SMALL_PARCEL",
             "shippingSolution": "USE_YOUR_OWN_CARRIER", "transportationOptionId": "x"},
        ])
        self.assertIsNone(err)
        self.assertEqual([x["shippingMode"] for x in out], ["GROUND_SMALL_PARCEL"])

    def test_ltl_only_reports_reason(self) -> None:
        out, err = self.call([
            {"alphaCode": "Other", "shippingMode": "FREIGHT_LTL",
             "shippingSolution": "USE_YOUR_OWN_CARRIER"},
        ])
        self.assertEqual(out, [])
        self.assertIn("零担", err)
