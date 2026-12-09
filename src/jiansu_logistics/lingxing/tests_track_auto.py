import io
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase


class TrackAutoTest(SimpleTestCase):
    def test_only_pending_plans_dry_run(self) -> None:
        rows = [{"plan": "RP1", "stage": "待追踪/待发货"},
                {"plan": "RP2", "stage": "已发货"},
                {"plan": "RP3", "stage": "待追踪/待发货"},
                {"plan": "RP4", "stage": "待下单/待同步"}]
        with patch("jiansu_logistics.lingxing.management.commands.track_auto."
                   "plan_stages", return_value=rows), \
                patch("jiansu_logistics.lingxing.management.commands.track_auto."
                      "call_command") as cmd:
            call_command("track_auto", dry_run=True, stdout=io.StringIO())
        plans = [c.kwargs["plan"] for c in cmd.call_args_list]
        self.assertEqual(plans, ["RP1", "RP3", "RP4"])
        self.assertTrue(all(c.kwargs["write"] is False for c in cmd.call_args_list))
