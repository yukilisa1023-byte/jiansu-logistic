from unittest.mock import patch

from django.test import SimpleTestCase

from . import delivery_ops


class AutoScheduleTest(SimpleTestCase):
    VIEW = {
        "ready": True, "ship_date": "2026-12-09",
        "shipments": [{
            "shipment_id": "sh1", "wh": "XVL1",
            "windows": [{"window_id": "w1", "start": "2026-12-12",
                         "end": "2026-12-15"}],
            "auto_window": "w1", "auto_reason": "按渠道时效推算",
            "spd": [{"option_id": "opt1", "shipping_mode": "GROUND_SMALL_PARCEL"}],
            "transport_mode": "陆运", "transport_mode_how": "按渠道推断",
        }],
    }

    @patch.object(delivery_ops, "delivery_commit",
                  return_value=[{"shipment_id": "sh1", "ok": True}])
    @patch.object(delivery_ops, "delivery_view", return_value=(VIEW, None))
    def test_builds_selections_and_commits(self, _view, commit) -> None:
        results, err = delivery_ops.auto_schedule("RP1")
        self.assertIsNone(err)
        self.assertTrue(results[0]["ok"])
        sel = commit.call_args[0][1][0]
        self.assertEqual(sel["window_id"], "w1")
        self.assertEqual(sel["option_id"], "opt1")
        self.assertEqual(sel["transport_mode"], "陆运")

    @patch.object(delivery_ops, "delivery_commit")
    @patch.object(delivery_ops, "delivery_view", return_value=(VIEW | {
        "shipments": [dict(VIEW["shipments"][0], auto_window=None)]}, None))
    def test_missing_auto_window_stops(self, _view, commit) -> None:
        results, err = delivery_ops.auto_schedule("RP1")
        self.assertIsNone(results)
        self.assertIn("没有自动送达档位", err)
        commit.assert_not_called()
