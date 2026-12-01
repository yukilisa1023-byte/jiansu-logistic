import io
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from .management.commands.pipeline_run import provider_of
from .management.commands.pipeline_track import ready_pairs
from .models import Shipment
from .status import stage_of


class PipelineTests(TestCase):
    def test_provider_of_normalizes(self) -> None:
        Shipment.objects.create(
            lingxing_id=1, shipment_sn="SP1", logistics_provider_name="欧克国际",
            raw_json={"relate_list": [{"shipment_id": "FBA15ABC123"}]})
        with patch("jiansu_logistics.products.invoice_ops._shipment_has_fba",
                   return_value=True):
            self.assertEqual(provider_of("FBA15ABC123"), "欧克")

    def test_stage_machine(self) -> None:
        self.assertEqual(stage_of(False, False, False, None)[0], "待建STA")
        self.assertEqual(stage_of(True, False, False, None)[0], "待装箱")
        self.assertEqual(stage_of(True, True, False, None)[0], "待分仓")
        self.assertEqual(stage_of(True, True, True, None)[0], "待下单/待同步")
        self.assertEqual(stage_of(True, True, True, -1)[0], "待配货")
        self.assertEqual(stage_of(True, True, True, 0)[0], "待追踪/待发货")
        self.assertEqual(stage_of(True, True, True, 1)[0], "已发货")

    def test_pipeline_page_renders(self) -> None:
        user = get_user_model().objects.create_user("_staff_pipe", password="x",
                                                    is_staff=True)
        self.client.force_login(user)
        resp = self.client.get(reverse("lingxing:pipeline"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "管线阶段")

    def test_customs_missing_page_renders(self) -> None:
        user = get_user_model().objects.create_user("_staff_cm", password="x",
                                                    is_staff=True)
        self.client.force_login(user)
        resp = self.client.get(reverse("lingxing:customs-missing"),
                               {"plan": "RP0", "fba": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "补报关行")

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
