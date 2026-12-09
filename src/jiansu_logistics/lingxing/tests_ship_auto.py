import io
from unittest.mock import patch

from django.core.management import call_command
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
