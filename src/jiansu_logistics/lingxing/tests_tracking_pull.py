from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import tracking_pull


class PullOneTest(SimpleTestCase):
    def test_filters_empty_codes(self) -> None:
        rows = [{"运单号": "BY1", "_id": 1}]
        with patch.object(tracking_pull, "plan_context",
                          return_value=({"provider": "百易卡航"}, None)), \
                patch.object(tracking_pull, "plan_provider", return_value="百易卡航"), \
                patch.object(tracking_pull.session, "call",
                             side_effect=lambda site, fn: fn()), \
                patch.object(tracking_pull.portal, "find_by_fba", return_value=rows), \
                patch.object(tracking_pull.portal, "box_tracking_map",
                             return_value={"FBA15TEST0001U000001": "T1",
                                           "FBA15TEST0001U000002": "",
                                           "FBA15OTHER99U000001": "T9"}):
            got = tracking_pull.pull_one("RP1", "FBA15TEST0001")
        self.assertEqual(got["pairs"], {"FBA15TEST0001U000001": "T1"})
        self.assertEqual(got["n_boxes"], 2, "别的 FBA 的箱不计入")
        self.assertEqual(got["sn"], "BY1")

    def test_unknown_site_reports_error(self) -> None:
        with patch.object(tracking_pull, "plan_context", return_value=(None, None)), \
                patch.object(tracking_pull, "plan_provider", return_value="嘀嗒嘀"):
            got = tracking_pull.pull_one("RP1", "FBA15TEST0001")
        self.assertIn("error", got)
        self.assertNotIn("pairs", got)


class TrackPullViewTest(TestCase):
    def test_pull_prefills_tracking_inputs(self) -> None:
        user = User.objects.create_superuser("超管2", "b@example.com", "x")
        self.client.force_login(user)
        ships = [{"shipment_id": "1", "wh": "W", "fba": "FBA15TEST0001",
                  "sid": 1, "inbound_plan_id": "wf-1"}]
        pulled = {"FBA15TEST0001": {"site": "百易", "sn": "BY1",
                                    "pairs": {"B1": "TRK123"}, "n_boxes": 1}}
        with patch("jiansu_logistics.lingxing.views._accepted_shipments",
                   return_value=(ships, None)), \
                patch("jiansu_logistics.lingxing.track_ops.fetch_boxes",
                      return_value=([{"box_id": "B1", "tracking": ""}], None)), \
                patch("jiansu_logistics.lingxing.tracking_pull.pull_plan",
                      return_value=pulled):
            resp = self.client.post(reverse("lingxing:track"),
                                    {"plan": "RP1", "action": "pull_fw"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "TRK123")
        self.assertContains(resp, "带出 1 箱")
