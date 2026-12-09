import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from jiansu_logistics.audit.models import AuditLog
from .models import Shipment
from .management.commands.ship_auto import sns_for_fbas, tracking_done


class TrackEvidenceTest(TestCase):
    def test_zero_writes_is_not_done(self) -> None:
        AuditLog.objects.create(action="track.auto", target="RP1",
                                after={"ok": True, "wrote": 0})
        self.assertFalse(tracking_done("RP1"))

    def test_wrote_or_upload_counts(self) -> None:
        AuditLog.objects.create(action="track.auto", target="RP2",
                                after={"ok": True, "wrote": 2})
        AuditLog.objects.create(action="track.upload", target="RP3",
                                after={"pairs": 1})
        AuditLog.objects.create(action="track.auto", target="RP4",
                                after={"ok": False, "wrote": 3})
        self.assertTrue(tracking_done("RP2"))
        self.assertTrue(tracking_done("RP3"))
        self.assertFalse(tracking_done("RP4"))


class SnsForFbasTest(TestCase):
    def test_only_status_zero_and_matching_fba(self) -> None:
        Shipment.objects.create(lingxing_id=1, shipment_sn="SP1", status=0,
                                raw_json={"fba": "FBA1"})
        Shipment.objects.create(lingxing_id=2, shipment_sn="SP2", status=1,
                                raw_json={"fba": "FBA1"})
        Shipment.objects.create(lingxing_id=3, shipment_sn="SP3", status=0,
                                raw_json={"fba": "FBA9"})
        self.assertEqual(sns_for_fbas(["FBA1"]), ["SP1"])


class StockAuditTest(TestCase):
    def test_locked_covers_gap_is_ok_with_note(self) -> None:
        from .models import InventoryStock
        from .sp_ops import stock_audit
        InventoryStock.objects.create(wid=1, sku="S1", total=10, valid=0, locked=10)
        gaps, notes = stock_audit([{"sku": "S1", "num": 5}], wid=1)
        self.assertEqual(gaps, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("锁定", notes[0])

    def test_physical_shortage_still_gap(self) -> None:
        from .models import InventoryStock
        from .sp_ops import stock_audit
        InventoryStock.objects.create(wid=1, sku="S2", total=2, valid=2, locked=0)
        gaps, _ = stock_audit([{"sku": "S2", "num": 5}], wid=1)
        self.assertEqual(gaps[0]["gap"], 3)


class VerifyShippedTest(SimpleTestCase):
    def test_pending_then_shipped(self) -> None:
        from .sp_ops import verify_shipped
        seen: dict[str, int] = {}

        def fake(path, body):
            sn = body["shipment_sn"]
            seen[sn] = seen.get(sn, 0) + 1
            status = 0 if seen[sn] == 1 else 1
            return ({"status": status,
                     "status_name": "待发货" if status == 0 else "已发货"}, None)

        with patch("jiansu_logistics.lingxing.sp_ops.client.call", side_effect=fake):
            state, pending = verify_shipped(["SP1", "SP2"], tries=2, gap=0)
        self.assertEqual(pending, [])
        self.assertEqual(state["SP1"], "已发货")

    def test_still_pending(self) -> None:
        from .sp_ops import verify_shipped
        with patch("jiansu_logistics.lingxing.sp_ops.client.call",
                   return_value=({"status": 0, "status_name": "待发货"}, None)):
            state, pending = verify_shipped(["SP1"], tries=2, gap=0)
        self.assertEqual(pending, ["SP1"])


class ShipAutoCommandTest(SimpleTestCase):
    def test_dry_run_collects_sns(self) -> None:
        rows = [{"plan": "RP1", "stage": "待追踪/待发货", "fba": "FBA1"}]
        with patch("jiansu_logistics.lingxing.management.commands."
                   "ship_auto.plan_stages", return_value=rows), \
                patch("jiansu_logistics.lingxing.management.commands."
                      "ship_auto.live_tracking_ok", return_value=True), \
                patch("jiansu_logistics.lingxing.management.commands."
                      "ship_auto.sns_for_fbas", return_value=["SP1", "SP2"]), \
                patch("jiansu_logistics.lingxing.sp_ops.ready_shipment_nos",
                      return_value=(["SP1", "SP2"], [], None)), \
                patch("jiansu_logistics.lingxing.management.commands."
                      "ship_auto.call_command") as cmd:
            call_command("ship_auto", dry_run=True, stdout=io.StringIO())
        cmd.assert_called_once()
        self.assertEqual(cmd.call_args.kwargs["sn"], "SP1,SP2")
        self.assertFalse(cmd.call_args.kwargs["write"])

    def test_skips_when_tracking_missing(self) -> None:
        rows = [{"plan": "RP1", "stage": "待追踪/待发货", "fba": "FBA1"}]
        with patch("jiansu_logistics.lingxing.management.commands."
                   "ship_auto.plan_stages", return_value=rows), \
                patch("jiansu_logistics.lingxing.management.commands."
                      "ship_auto.tracking_done", return_value=False), \
                patch("jiansu_logistics.lingxing.management.commands."
                      "ship_auto.live_tracking_ok", return_value=False), \
                patch("jiansu_logistics.lingxing.management.commands."
                      "ship_auto.call_command") as cmd:
            call_command("ship_auto", dry_run=True, stdout=io.StringIO())
        cmd.assert_not_called()
