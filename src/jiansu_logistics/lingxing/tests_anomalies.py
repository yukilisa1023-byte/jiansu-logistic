import io
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from .sync import upsert_plan


class PipelineAnomaliesTest(TestCase):
    def _plan(self):
        upsert_plan({"ispg_id": 99, "seq": "RP-ANO", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "fnsku": "X1", "nation": "德国",
             "sta_inbound_plan_id": "wf-a"}]})

    def test_online_msku_mismatch(self):
        self._plan()
        option = {"id": "o1", "status": "ACCEPTED", "shipments": [
            {"shipment_id": "sh1", "wh": "BER8", "items_raw": [
                {"msku": "M1", "quantity": 5}, {"msku": "M9", "quantity": 2}]}]}
        out = []
        with patch("jiansu_logistics.lingxing.placement_ops.placement_options",
                   return_value=({"options": [option]}, None)):
            call_command("pipeline_anomalies", "--plan", "RP-ANO", "--online",
                         stdout=type("W", (), {"write": out.append})())
        text = "".join(out)
        self.assertIn("[异常] RP-ANO", text)
        self.assertIn("M9", text)

    def test_local_issue_reported(self):
        upsert_plan({"ispg_id": 100, "seq": "RP-ANO2", "list": [
            {"isp_id": 2, "sku": "B", "msku": "M2", "fnsku": "", "nation": "德国"}]})
        out = []
        call_command("pipeline_anomalies", "--plan", "RP-ANO2",
                     stdout=type("W", (), {"write": out.append})())
        self.assertIn("缺FNSKU", "".join(out))
