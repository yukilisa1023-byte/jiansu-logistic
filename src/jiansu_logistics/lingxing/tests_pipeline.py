import io
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from .management.commands import pipeline_labels, pipeline_track
from .management.commands.pipeline_run import provider_of
from .management.commands.pipeline_track import ready_pairs
from .models import Shipment
from .status import stage_of
from .sync import upsert_plan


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
        self.assertContains(resp, "统筹起始台")
        self.assertContains(resp, "异常")   # 后端 issues 列已接页面

    @patch("jiansu_logistics.lingxing.views.plan_stages", return_value=[])
    def test_pipeline_page_online_flag(self, stages) -> None:
        user = get_user_model().objects.create_user("_staff_pipe2", password="x",
                                                    is_staff=True)
        self.client.force_login(user)
        resp = self.client.get(reverse("lingxing:pipeline"), {"online": "1"})
        self.assertEqual(resp.status_code, 200)
        stages.assert_called_once_with(50, online=True, days=14)
        self.assertContains(resp, "已在线校准")


    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="停在人工分仓")
    def test_pipeline_advance_runs_pipeline(self, run) -> None:
        user = get_user_model().objects.create_superuser("_adv", "a@example.com", "x")
        self.client.force_login(user)
        r = self.client.post(reverse("lingxing:pipeline-advance"), {"plan": "RP1"})
        run.assert_called_once_with("pipeline_run", plan="RP1", confirm="RP1")
        self.assertContains(r, "停在人工分仓")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="追踪已回填")
    @patch("jiansu_logistics.lingxing.status.plan_stages",
           return_value=[{"plan": "RP1", "stage": "待追踪/待发货"}])
    def test_pipeline_advance_track_stage(self, stages, run) -> None:
        user = get_user_model().objects.create_superuser("_adv3", "a@example.com", "x")
        self.client.force_login(user)
        resp = self.client.post(reverse("lingxing:pipeline-advance"),
                                {"plan": "RP1"})
        # 待追踪:先回填追踪,再走全流程发货段
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].kwargs,
                         {"plan": "RP1", "write": True, "confirm": "RP1"})
        self.assertEqual(run.call_args_list[1].kwargs, {"plan": "RP1"})
        self.assertContains(resp, "追踪已回填")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="已发货")
    @patch("jiansu_logistics.lingxing.status.plan_stages",
           return_value=[{"plan": "RP1", "stage": "待配货"}])
    def test_pipeline_advance_config_stage_runs_sp_auto(self, stages, run) -> None:
        """待配货不再提示等采购,自动分配+发货。"""
        user = get_user_model().objects.create_superuser("_adv4", "a@example.com", "x")
        self.client.force_login(user)
        self.client.post(reverse("lingxing:pipeline-advance"), {"plan": "RP1"})
        run.assert_called_once_with("pipeline_sp_auto", plan="RP1")

    @patch("jiansu_logistics.lingxing.sp_ops.ready_shipment_nos",
           return_value=(["SP1", "SP2"], [], None))
    @patch("jiansu_logistics.lingxing.management.commands.ship_auto.sns_for_fbas",
           return_value=["SP1", "SP2"])
    def test_sp_collect_sns_prefills(self, sns, ready) -> None:
        user = get_user_model().objects.create_superuser(
            "_sp_collect", "a@example.com", "x")
        self.client.force_login(user)
        resp = self.client.post(reverse("lingxing:sp"),
                                {"plan": "RP1", "action": "collect_sns"})
        self.assertContains(resp, "SP1,SP2")

    @patch("jiansu_logistics.lingxing.sp_ops.send_goods")
    def test_sp_send_requires_hold(self, send) -> None:
        user = get_user_model().objects.create_superuser(
            "_sp_hold", "a@example.com", "x")
        self.client.force_login(user)
        resp = self.client.post(reverse("lingxing:sp"),
                                {"plan": "RP1", "action": "send",
                                 "shipment_nos": "SP1", "hold_ms": "1200"})
        send.assert_not_called()
        self.assertContains(resp, "确认未完成")

    @patch("jiansu_logistics.lingxing.sp_ops.verify_shipped",
           return_value=({"SP1": "已发货"}, []))
    @patch("jiansu_logistics.lingxing.sp_ops.send_goods",
           return_value=("ok", None))
    @patch("jiansu_logistics.lingxing.sp_ops.ready_shipment_nos",
           return_value=(["SP1"], [], None))
    def test_sp_send_after_hold(self, ready, send, verify) -> None:
        user = get_user_model().objects.create_superuser(
            "_sp_hold2", "a@example.com", "x")
        self.client.force_login(user)
        resp = self.client.post(reverse("lingxing:sp"),
                                {"plan": "RP1", "action": "send",
                                 "shipment_nos": "SP1", "hold_ms": "4000"})
        send.assert_called_once_with(["SP1"])
        verify.assert_called_once_with(["SP1"])
        self.assertContains(resp, "发货提交完成")

    def test_customs_missing_page_renders(self) -> None:
        user = get_user_model().objects.create_user("_staff_cm", password="x",
                                                    is_staff=True)
        self.client.force_login(user)
        resp = self.client.get(reverse("lingxing:customs-missing"),
                               {"plan": "RP0", "fba": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "补全货件信息")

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


class StaCrashWindowTest(TestCase):
    PAYLOAD = {"sid": 7, "plan_name": "RP-1-德国-C",
               "items": [{"msku": "M1", "quantity": 1, "order_sn": "R1"}]}

    def test_adopts_existing_before_create(self) -> None:
        from jiansu_logistics.lingxing import sta_ops
        with patch.object(sta_ops, "find_task_by_plan_name", return_value="pid-old"), \
                patch.object(sta_ops.client, "call") as call:
            pid, err = sta_ops.create_sta(dict(self.PAYLOAD))
        self.assertEqual((pid, err), ("pid-old", None))
        call.assert_not_called()

    def test_pending_marker_blocks_blind_retry(self) -> None:
        from jiansu_logistics.lingxing import sta_ops
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(sta_ops, "PENDING_DIR", Path(tmp)), \
                patch.object(sta_ops, "find_task_by_plan_name", return_value=None), \
                patch.object(sta_ops.client, "call") as call:
            marker = sta_ops._pending_file(7, self.PAYLOAD["plan_name"])
            marker.write_text("{}", encoding="utf-8")
            pid, err = sta_ops.create_sta(dict(self.PAYLOAD))
        self.assertIsNone(pid)
        self.assertIn("中断", err)
        call.assert_not_called()


class ParallelInspectTest(TestCase):
    """并发查单的单元部件:单票 helper 的行为(线程池只是包一层)。"""

    def test_run_generate_buffers_and_reports(self):
        from .management.commands import pipeline_run as pr
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(pr, "FORMS_DIR", Path(tmp)), \
                patch.object(pr, "provider_of", return_value="欧克"), \
                patch.object(pr, "call_command",
                             side_effect=lambda name, **kw: kw["stdout"].write("发票ok")):
            ok = pr.Command()._generate("RP1", "FBA15AAA111", False, "CDG7-60300")
        self.assertEqual(ok["note"], "新生成")
        self.assertEqual(ok["log"], "发票ok")
        self.assertEqual(ok["path"].name, "欧克_FBA15AAA111.xlsx")

    def test_run_generate_unknown_provider(self):
        from .management.commands import pipeline_run as pr
        with patch.object(pr, "provider_of", return_value=""), \
                patch.object(pr, "plan_provider", return_value=""):
            r = pr.Command()._generate("RP1", "FBA15AAA111", False, "")
        self.assertIn("未知货代", r["error"])

    def test_track_inspect_found_and_not_found(self):
        cmd = pipeline_track.Command()
        with patch.object(pipeline_track, "plan_context",
                          return_value=({"provider": "欧克国际"}, None)), \
                patch.object(pipeline_track.portal, "find_by_fba",
                             side_effect=[[{"运单号": "SN1", "_id": 1}], []]), \
                patch.object(pipeline_track.portal, "box_tracking_map",
                             return_value={"FBA15AAA111U000001": "TRK1",
                                           "FBA15OTHER22U000001": "TRK9"}):
            hit = cmd._inspect("RP1", {"fba": "FBA15AAA111", "ship_id": "sh1"})
            miss = cmd._inspect("RP1", {"fba": "FBA15BBB222", "ship_id": "sh2"})
        self.assertEqual(hit["sn"], "SN1")
        self.assertEqual(hit["pairs"],
                         [{"box_id": "FBA15AAA111U000001", "tracking_id": "TRK1"}],
                         "混在同一运单里的别的 FBA 箱必须过滤掉")
        self.assertTrue(miss["not_found"])

    def test_labels_fetch_warns_and_succeeds(self):
        cmd = pipeline_labels.Command()
        with patch.object(pipeline_labels, "plan_context",
                          return_value=({"provider": "欧克国际"}, None)), \
                patch.object(pipeline_labels.portal, "find_by_fba",
                             side_effect=[[{"运单号": "SN1", "_id": 7}], []]), \
                patch.object(pipeline_labels.track_ops, "fetch_boxes",
                             return_value=([], None)), \
                patch.object(pipeline_labels.portal, "download_labels",
                             return_value=(Path("data/fw_labels/SN1.pdf"), None)):
            ok = cmd._fetch("RP1", "FBA15AAA111", 1)
            miss = cmd._fetch("RP1", "FBA15BBB222", 1)
        self.assertEqual(ok["manifest"]["sn"], "SN1")
        self.assertIn("还没下单", miss["warning"])


class OnlineStageTest(TestCase):
    def test_online_overrides_local_stage(self) -> None:
        from jiansu_logistics.lingxing.status import plan_stages
        upsert_plan({"ispg_id": 92, "seq": "RP-ON", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "nation": "德国",
             "sta_inbound_plan_id": "wf-1"}]})
        local = [r for r in plan_stages(50) if r["plan"] == "RP-ON"][0]
        self.assertEqual(local["stage"], "待装箱")
        state = {"fbas": ["FBA00000009X"], "has_boxes": True,
                 "boxes_known": True, "accepted": True}
        with patch("jiansu_logistics.lingxing.status._online_state",
                   return_value=(state, None)):
            row = [r for r in plan_stages(50, online=True) if r["plan"] == "RP-ON"][0]
        self.assertEqual(row["stage"], "待下单/待同步")


class PlanProviderSnapshotTest(TestCase):
    def test_channel_preferred_over_snapshot(self) -> None:
        """口径(用户 2026-12-07):以发货计划当前渠道为准;
        运营改过渠道后,分仓快照里的旧货代不能盖过计划渠道。"""
        from jiansu_logistics.products.invoice_ops import plan_provider

        from .models import Channel, ShipmentPlan
        Channel.objects.create(lingxing_id="1001", channel_name="德国卡航A",
                               provider_name="欧克国际")
        upsert_plan({"ispg_id": 91, "seq": "RP-P", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "nation": "德国",
             "logistics_channel_id": "1001", "logistics_name": "德国卡航A"}]})
        ShipmentPlan.objects.filter(seq="RP-P").update(provider_name="运达通卡航")
        # 渠道能解析 → 渠道赢,快照让位
        self.assertEqual(plan_provider("RP-P"), "欧克国际")

    def test_snapshot_fallback_when_channel_missing(self) -> None:
        from jiansu_logistics.products.invoice_ops import plan_provider

        from .models import ShipmentPlan
        upsert_plan({"ispg_id": 93, "seq": "RP-Q", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "nation": "德国",
             "logistics_channel_id": "9999", "logistics_name": "渠道不存在"}]})
        ShipmentPlan.objects.filter(seq="RP-Q").update(provider_name="运达通卡航")
        self.assertEqual(plan_provider("RP-Q"), "运达通卡航")


class AdvanceFlowSimTest(TestCase):
    """假设验证:推进路由 + 报错页 + 自动续推标记(全 mock,不碰接口)。"""

    def _login(self):
        u = get_user_model().objects.create_superuser(
            "_simadv", "a@example.com", "x")
        self.client.force_login(u)

    @patch("jiansu_logistics.lingxing.views._run_cmd",
           return_value="下一步:人工装箱\n  http://…/packing/?plan=RP1")
    @patch("jiansu_logistics.lingxing.views._plan_checks", return_value=[])
    @patch("jiansu_logistics.lingxing.views._plan_choices", return_value=[])
    @patch("jiansu_logistics.lingxing.status.plan_stages",
           return_value=[{"plan": "RP1", "stage": "待装箱"}])
    def test_blocked_advance_renders_error_page_and_marks_pending(
            self, stages, choices, checks, run) -> None:
        self._login()
        resp = self.client.post(reverse("lingxing:pipeline-advance"),
                                {"plan": "RP1"})
        self.assertContains(resp, "报错")
        self.assertContains(resp, "去处理")
        self.assertEqual(self.client.session.get("adv_plan"), "RP1")

    @patch("jiansu_logistics.lingxing.views._run_cmd", return_value="已发货")
    @patch("jiansu_logistics.lingxing.status.plan_stages",
           return_value=[{"plan": "RP1", "stage": "待下单/待同步"}])
    def test_advance_ship_stage_calls_sp_auto(self, stages, run) -> None:
        self._login()
        self.client.post(reverse("lingxing:pipeline-advance"), {"plan": "RP1"})
        run.assert_called_once_with("pipeline_sp_auto", plan="RP1")


class PlanIssuesTest(TestCase):
    def test_flags_mixed_country_and_missing_fields(self):
        from jiansu_logistics.lingxing.status import plan_stages
        upsert_plan({"ispg_id": 88, "seq": "RP-ISSUE", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "nation": "德国",
             "sta_inbound_plan_id": "wf-a"},
            {"isp_id": 2, "sku": "", "msku": "M2", "nation": "法国",
             "fnsku": "", "sta_inbound_plan_id": "wf-b"},
        ]})
        row = [r for r in plan_stages(100) if r["plan"] == "RP-ISSUE"][0]
        self.assertIn("混国家", row["issues"])
        self.assertIn("多STA", row["issues"])
        self.assertIn("缺FNSKU", row["issues"])
        self.assertIn("缺SKU映射", row["issues"])
