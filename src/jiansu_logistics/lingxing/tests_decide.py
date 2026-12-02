import io
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase


def _opt(oid, whs, accepted="OFFERED", ship_ids=None):
    return {"id": oid, "status": accepted,
            "shipments": [{"shipment_id": sid, "wh": wh}
                          for sid, wh in zip(ship_ids or [f"sh{i}" for i in range(len(whs))], whs)]}


class PlacementDecideTest(TestCase):
    def _run(self, args):
        out = []
        call_command("placement_decide", *args,
                     stdout=type("W", (), {"write": out.append})())
        return "".join(out)

    def test_matched_readonly(self):
        view = {"options": [_opt("o1", ["BER8"])]}
        with patch("jiansu_logistics.lingxing.placement_ops.placement_options",
                   return_value=(view, None)):
            text = self._run(["--plan", "RP1", "--target-wh", "BER8"])
        self.assertIn("目标仓 BER8 已在方案里", text)
        self.assertIn("placement_confirm", text)

    def test_mismatch_requires_choice_non_tty(self):
        view = {"options": [_opt("o1", ["DTM2"])]}
        with patch("jiansu_logistics.lingxing.placement_ops.placement_options",
                   return_value=(view, None)), \
             patch("sys.stdin", io.StringIO()):
            with self.assertRaises(Exception) as ctx:
                self._run(["--plan", "RP1", "--target-wh", "BER8"])
        self.assertIn("--choice", str(ctx.exception))

    def test_accept_current_writes(self):
        view = {"options": [_opt("o1", ["DTM2", "HAJ1"])]}
        with patch("jiansu_logistics.lingxing.placement_ops.placement_options",
                   return_value=(view, None)), \
             patch("jiansu_logistics.lingxing.placement_ops.confirm_placement",
                   return_value=({"note": "ok"}, None)) as conf:
            text = self._run(["--plan", "RP1", "--target-wh", "BER8",
                              "--choice", "2", "--write", "--confirm", "RP1"])
        self.assertTrue(conf.called)
        self.assertIn("已按当前仓确认", text)

    def test_rebuild_writes(self):
        before = {"options": [_opt("o1", ["DTM2"])]}
        after = {"options": [_opt("o2", ["BER8"])]}
        with patch("jiansu_logistics.lingxing.placement_ops.placement_options",
                   side_effect=[(before, None), (after, None)]), \
             patch("jiansu_logistics.lingxing.placement_ops.rebuild_placement",
                   return_value=({"note": "重建完成"}, None)) as reb:
            text = self._run(["--plan", "RP1", "--target-wh", "BER8",
                              "--choice", "1", "--write", "--confirm", "RP1"])
        reb.assert_called_once()
        self.assertIn("目标仓已命中", text)
