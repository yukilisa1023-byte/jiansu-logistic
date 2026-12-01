import io
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from .management.commands.pipeline_run import provider_of
from .management.commands.pipeline_track import ready_pairs
from .models import Shipment


class PipelineTests(TestCase):
    def test_provider_of_normalizes(self) -> None:
        Shipment.objects.create(
            lingxing_id=1, shipment_sn="SP1", logistics_provider_name="欧克国际",
            raw_json={"relate_list": [{"shipment_id": "FBA15ABC123"}]})
        self.assertEqual(provider_of("FBA15ABC123"), "欧克")

    def test_ready_pairs_drops_empty_codes(self) -> None:
        got = ready_pairs({"BOX1": "TRK1", "BOX2": "", "BOX3": None})
        self.assertEqual(got, [{"box_id": "BOX1", "tracking_id": "TRK1"}])

    @patch("jiansu_logistics.lingxing.packing_ops.capture",
           return_value=(None, "该 STA 任务还没有包装组"))
    @patch("jiansu_logistics.lingxing.packing_ops.sta_link",
           return_value=({"sid": 1, "inbound_plan_id": "p1"}, None))
    def test_stops_at_packing_gate(self, _link, _cap) -> None:
        buf = io.StringIO()
        call_command("pipeline_run", plan="RP-T", stdout=buf)
        self.assertIn("人工装箱", buf.getvalue())
