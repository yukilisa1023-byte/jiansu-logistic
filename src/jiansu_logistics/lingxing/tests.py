import io
import json
from datetime import date, datetime
from unittest.mock import patch

from django.test import TestCase

from . import delivery_ops, packing_ops, placement_ops, sp_ops, sta_ops, track_ops
from django.contrib.auth.models import Group, User


def _ops_user(username: str) -> User:
    u = User.objects.create_user(username, password="x", is_staff=True)
    u.groups.add(Group.objects.get_or_create(name="运营")[0])
    return u

from .models import (
    Channel, InventoryStock, PlanItem, Product, Shipment, ShipmentPlan,
)
from .sync import (
    prune_shipments, upsert_channel, upsert_plan, upsert_product, upsert_stock,
    upsert_shipment,
)


class PlacementTest(TestCase):
    def test_options_with_warehouse(self) -> None:
        options = [
            {"id": "a", "shipments": [{"wh": "BER8"}]},
            {"id": "b", "shipments": [{"wh": "POZ1"}]},
            {"id": "c", "shipments": [{"wh": "BER8"}, {"wh": "HAJ1"}]},
        ]
        self.assertEqual([o["id"] for o in placement_ops.options_with_warehouse(options, "ber8")],
                         ["a"], "混仓方案不算命中目标仓")
        self.assertEqual(placement_ops.options_with_warehouse(options, ""), [])

    def test_map_options(self) -> None:
        data = {"placementOptionList": [{
            "placementOptionId": "opt-1", "placementStatus": "OFFERED",
            "fees": [{"amount": 12.5, "code": "USD"}],
            "expiration": {"year": 2026, "monthValue": 12, "dayOfMonth": 1,
                           "hour": 8, "minute": 30},
            "shipmentInformationList": [{
                "shipmentId": "sh-1", "wareHouseId": "BER8",
                "shipmentName": "STAR-1",
                "address": {"city": "Berlin", "postalCode": "10115"},
                "itemList": [{"msku": "M1", "quantity": 5}],
            }],
        }]}
        out = placement_ops.map_options(data)
        self.assertEqual(len(out), 1)
        o = out[0]
        self.assertEqual(o["id"], "opt-1")
        self.assertEqual(o["fee"], "12.5 USD")
        self.assertEqual(o["shipment_ids"], ["sh-1"])
        self.assertEqual(o["shipments"][0]["wh"], "BER8")
        self.assertEqual(o["shipments"][0]["items"], ["M1×5"])

    def test_rebuild_view_requires_confirm(self) -> None:
        staff = _ops_user("_staff5")
        self.client.force_login(staff)
        resp = self.client.post("/lingxing/placement/rebuild/",
                                data=json.dumps({"plan": "RP9", "confirm": "NO"}),
                                content_type="application/json")
        self.assertFalse(resp.json()["ok"])
        self.assertIn("确认闸", resp.json()["error"])

    def test_confirm_view_requires_confirm(self) -> None:
        staff = _ops_user("_staff3")
        self.client.force_login(staff)
        resp = self.client.post("/lingxing/placement/confirm/",
                                data=json.dumps({"plan": "RP9", "confirm": "NO",
                                                 "option_id": "o", "shipment_ids": ["s"]}),
                                content_type="application/json")
        self.assertFalse(resp.json()["ok"])
        self.assertIn("确认闸", resp.json()["error"])


class BoxEntriesTest(TestCase):
    def test_identical_boxes_grouped_as_count(self) -> None:
        """box_num 是同规格箱数:两箱一样 → 一个条目 box_num=2,不能写序号 1,2。"""
        from types import SimpleNamespace
        item = SimpleNamespace(fnsku="X1", sku="S1")
        seller = SimpleNamespace(seller_id="A1", marketplace_id="M1")
        box = {"box_id": "FBA15XU000001", "length": "50", "width": "40",
               "height": "30", "weight": "12.5",
               "products": [{"msku": "M1", "quantity": 5}]}
        entries, total, err = sp_ops._box_entries(
            [box, dict(box, box_id="FBA15XU000002")], {"M1": item}, seller, "FBA15X")
        self.assertIsNone(err)
        self.assertEqual(total, 10)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["box_num"], "2")


class PlanStageSnTest(TestCase):
    def test_stage_maps_by_shipment_list_sn(self) -> None:
        """API 建的单 raw 里没有 FBA:阶段必须按计划行的 shipment_list_sn 对上。"""
        from django.utils import timezone
        from .status import plan_stages
        upsert_plan({"ispg_id": 77, "seq": "RP77", "list": [{
            "isp_id": 7, "sku": "S1", "msku": "M1", "fnsku": "X1",
            "shipment_plan_quantity": "5", "wid": 9120, "sid": 7,
            "sta_inbound_plan_id": "wf-77",
            "mws_relate": [{"shipment_mws_sn": "FBA15XXXXXX1",
                            "shipment_list_sn": "SP77"}]}]})
        ShipmentPlan.objects.filter(seq="RP77").update(
            placement_accepted_at=timezone.now())
        Shipment.objects.create(lingxing_id=99, shipment_sn="SP77",
                                status=0, status_name="待发货")
        row = next(r for r in plan_stages(50, days=None) if r["plan"] == "RP77")
        self.assertEqual(row["stage"], "待追踪/待发货")


class AuxStockTest(TestCase):
    def test_aux_demand_and_shortage(self) -> None:
        from jiansu_logistics.products.models import Aux
        Aux.objects.create(sku="S1", aux_sku="A1", aux_name="袋子", qty=2)
        InventoryStock.objects.create(wid=1, sku="A1", seller_id="", fnsku="",
                                      total=10, valid=3, locked=0)
        gaps, _notes = sp_ops.stock_audit([{"sku": "S1", "num": 3}], wid=1)
        aux = [g for g in gaps if g.get("kind") == "aux"]
        self.assertEqual(len(aux), 1)
        self.assertEqual(aux[0]["need"], 6)   # 3 件 × 每件 2 个
        self.assertEqual(aux[0]["gap"], 3)

    def test_aux_ratio_rounds_up_per_sku_qty(self) -> None:
        from jiansu_logistics.products.models import Aux
        Aux.objects.create(sku="S3", aux_sku="BOX", aux_name="外箱",
                           qty=1, sku_qty=205)
        need = sp_ops.aux_demands([{"sku": "S3", "num": 640}])
        self.assertEqual(need["BOX"], 4)   # ceil(640/205),不是 640
        need = sp_ops.aux_demands([{"sku": "S3", "num": 600}])
        self.assertEqual(need["BOX"], 3)   # ceil(600/205)

    def test_aux_not_tracked_only_note(self) -> None:
        from jiansu_logistics.products.models import Aux
        Aux.objects.create(sku="S2", aux_sku="A9", aux_name="未管理辅料", qty=1)
        gaps, notes = sp_ops.aux_stock_audit([{"sku": "S2", "num": 5}], wid=1)
        self.assertFalse(gaps)
        self.assertTrue(any("跳过核对" in n for n in notes))


class ActualFeeTest(TestCase):
    DETAIL = {
        "status": 1, "logistics_provider_name": "欧克国际",
        "box_list": [{"box_num": "1", "box_skus": [
            {"shipment_id": "FBA15N0TMKG1"}]}],
        "box_total": {"total_box_volume": "0.30"},
        "head_logistics_list": {
            "track_list": [],
            "estimate_expenses_list": {
                "chargeable_weight": "53.10", "price": "38.50",
                "price_currency": "CNY", "logistics_fee": "1925.00",
                "logistics_fee_currency": "CNY"},
            "actual_expenses_list": {},
        },
    }
    WAY = {"运单号": "SO26001309", "最新轨迹": "", "运费": 2509.47,
           "计费重": 56.0, "实重": 48.11}

    def test_write_keeps_estimate_and_sets_actual(self) -> None:
        from django.core.management import call_command
        from unittest.mock import patch
        from . import client

        sent = {}

        def fake_call(path, body):
            if path.endswith("updateListLogistics"):
                sent.update(body["data"][0])
                return ({"success": True}, None)
            if path.endswith("getHeadLogisticsFeeTypes"):
                return ([{"fee_type_id": "9", "name": "附加费"}], None)
            detail = dict(self.DETAIL)
            if sent:  # 回读:实际费用已写
                detail["head_logistics_list"] = dict(
                    self.DETAIL["head_logistics_list"],
                    actual_expenses_list={"logistics_fee": "2409.47",
                                          "tax_fee": "0.00",
                                          "logistics_fee_currency": "CNY"})
            return (detail, None)

        with patch.object(client, "call", side_effect=fake_call), \
             patch("jiansu_logistics.lingxing.management.commands."
                   "sp_actual_fee.portal.find_by_fba",
                   return_value=[self.WAY]), \
             patch("jiansu_logistics.lingxing.management.commands."
                   "sp_actual_fee.portal.fee_lines",
                   return_value=[{"type": "运费 (51.00/KG)",
                                  "amount": 2409.47, "currency": "CNY"},
                                 {"type": "码头操作费", "amount": 100.0,
                                  "currency": "CNY"}]):
            call_command("sp_actual_fee", sn="SP1", write=True,
                         confirm="SP1", stdout=io.StringIO())
        head = sent["head_logistics_list"]
        actual = head["actual_expenses_list"]
        self.assertEqual(actual["logistics_fee"], "2409.47")
        self.assertEqual(head["estimate_expenses_list"]["logistics_fee"], "1925.00")
        self.assertEqual(actual["weight"], "48.11")
        # 无对应类型 → 其他费用(id=0),原叫法写备注
        self.assertEqual(actual["other_fee_arr"][0]["fee_type_id"], "0")
        self.assertEqual(actual["other_fee_arr"][0]["other_amount"], "100.00")
        self.assertIn("码头操作费", actual["remark"])


class AuxFillTest(TestCase):
    def test_release_fill_restore_flow(self) -> None:
        from django.core.management import call_command
        from unittest.mock import patch
        from types import SimpleNamespace
        from . import client

        calls = []

        def fake_call(path, body):
            calls.append(path)
            if path.endswith("getInboundShipmentListMwsDetail"):
                released = any(p.endswith("releaseStock") for p in calls)
                locked = any(p.endswith("lockStock") for p in calls)
                status = 0 if (locked or not released) else -1
                return ({"status": status,
                         "status_name": "待发货" if status == 0 else "待配货",
                         "id": 88,
                         "auxs": [{"aux_sku": "A"}] if released else [],
                         "head_logistics_list": {}}, None)
            return ({}, None)

        run = SimpleNamespace(returncode=0, stdout='{"ok": true}', stderr="")
        with patch.object(client, "call", side_effect=fake_call), \
             patch("jiansu_logistics.lingxing.management.commands."
                   "sp_aux_fill.subprocess.run", return_value=run):
            call_command("sp_aux_fill", sn="SP1", write=True, confirm="SP1",
                         stdout=io.StringIO())
        paths = [p.rsplit("/", 1)[-1] for p in calls]
        self.assertIn("releaseStock", paths)
        self.assertIn("lockStock", paths)


class PrepareSpecTest(TestCase):
    def test_builds_spec_from_placement_and_detail(self) -> None:
        from .models import Seller
        upsert_plan({"ispg_id": 5, "seq": "RP5", "list": [
            {"isp_id": 1, "sku": "S1", "msku": "M1", "fnsku": "X1",
             "shipment_plan_quantity": "5", "wid": 9120, "sid": 7,
             "logistics_channel_id": "100", "shipment_time": "2026-12-01",
             "sta_inbound_plan_id": "wf-5"},
        ]})
        Seller.objects.create(sid=7, seller_id="AZTOL", marketplace_id="ATVPD")
        Channel.objects.create(lingxing_id="100", channel_name="测试渠道",
                               raw_json={"freight": [
                                   {"billing_weight_start": "0",
                                    "billing_price": "10"}]})
        with patch.object(packing_ops, "sta_link",
                          return_value=({"sid": 7, "inbound_plan_id": "wf-5"}, None)), \
             patch.object(placement_ops, "placement_options", return_value=(
                 {"options": [{"status": "ACCEPTED", "shipments": [
                     {"shipment_id": "sh-1",
                      "items_raw": [{"msku": "M1", "quantity": "5"}]}]}]}, None)), \
             patch.object(sta_ops, "fetch_detail", return_value=(
                 {"shipmentList": [{"shipmentId": "sh-1",
                                    "shipmentConfirmationId": "FBA15X"}]}, None)), \
             patch.object(track_ops, "fetch_boxes", return_value=([
                 {"box_id": "FBA15XU000001", "length": "50", "width": "40",
                  "height": "30", "weight": "12.5",
                  "products": [{"msku": "M1", "sku": "S1", "fnsku": "X1",
                                "quantity": 5}]}], None)):
            payload, err = sp_ops.prepare_spec("RP5")
        self.assertIsNone(err)
        self.assertEqual(payload["sys_wid"], 9120)
        self.assertEqual(payload["list"][0]["shipment_id"], "FBA15X")
        self.assertEqual(payload["list"][0]["fulfillment_network_sku"], "X1")
        self.assertEqual(payload["list"][0]["num"], 5)
        self.assertEqual(payload["list"][0]["marketplace_id"], "ATVPD")
        self.assertEqual(payload["box_list"][0]["box_skus"][0]["quantity_in_case"], 5)
        fee = payload["head_logistics_list"]["estimate_expenses_list"]
        self.assertEqual(fee["logistics_fee_currency"], "CNY")
        self.assertGreater(float(fee["logistics_fee"]), 0)
        self.assertEqual(payload["head_fee_type"], 0)

    def test_rejects_multiple_accepted_options(self) -> None:
        from .models import Seller
        upsert_plan({"ispg_id": 6, "seq": "RP6", "list": [
            {"isp_id": 2, "sku": "S1", "msku": "M1", "fnsku": "X1",
             "shipment_plan_quantity": "5", "wid": 9120, "sid": 8,
             "logistics_channel_id": "100", "shipment_time": "2026-12-01",
             "sta_inbound_plan_id": "wf-6"}]})
        Seller.objects.create(sid=8, seller_id="AZTOL2", marketplace_id="ATVPD")
        opt = {"status": "ACCEPTED", "shipments": [
            {"shipment_id": "sh-1", "items_raw": [{"msku": "M1", "quantity": "5"}]}]}
        with patch.object(packing_ops, "sta_link",
                          return_value=({"sid": 8, "inbound_plan_id": "wf-6"}, None)), \
             patch.object(sta_ops, "fetch_detail", return_value=(
                 {"status": "ACTIVE", "shipmentList": [
                     {"shipmentId": "sh-1", "shipmentConfirmationId": "FBA15Z"}]},
                 None)), \
             patch.object(placement_ops, "placement_options",
                          return_value=({"options": [opt, opt]}, None)):
            payload, err = sp_ops.prepare_spec("RP6")
        self.assertIsNone(payload)
        self.assertIn("已确认分仓方案", err)

    def test_rejects_box_quantity_mismatch(self) -> None:
        from .models import Seller
        upsert_plan({"ispg_id": 7, "seq": "RP7", "list": [
            {"isp_id": 3, "sku": "S1", "msku": "M1", "fnsku": "X1",
             "shipment_plan_quantity": "5", "wid": 9120, "sid": 9,
             "logistics_channel_id": "100", "shipment_time": "2026-12-01",
             "sta_inbound_plan_id": "wf-7"}]})
        Seller.objects.create(sid=9, seller_id="AZTOL3", marketplace_id="ATVPD")
        with patch.object(packing_ops, "sta_link",
                          return_value=({"sid": 9, "inbound_plan_id": "wf-7"}, None)), \
             patch.object(placement_ops, "placement_options", return_value=(
                 {"options": [{"status": "ACCEPTED", "shipments": [
                     {"shipment_id": "sh-1",
                      "items_raw": [{"msku": "M1", "quantity": "5"}]}]}]}, None)), \
             patch.object(sta_ops, "fetch_detail", return_value=(
                 {"shipmentList": [{"shipmentId": "sh-1",
                                    "shipmentConfirmationId": "FBA15Y"}]}, None)), \
             patch.object(track_ops, "fetch_boxes", return_value=([
                 {"box_id": "FBA15YU000001", "length": "50", "width": "40",
                  "height": "30", "weight": "12.5",
                  "products": [{"msku": "M1", "sku": "S1", "fnsku": "X1",
                                "quantity": 3}]}], None)):
            payload, err = sp_ops.prepare_spec("RP7")
        self.assertIsNone(payload)
        self.assertIn("箱子合计", err)


class TrackBodyTest(TestCase):
    def test_spd_pairs_body(self) -> None:
        body = track_ops.build_track_body(7, "wf-1", "FBA15X", "sh-1",
                                          pairs=[{"box_id": "b1", "tracking_id": "1550"}])
        self.assertEqual(body["trackBOList"], [{"boxId": "b1", "trackingId": "1550"}])
        self.assertEqual(body["shipmentConfirmationId"], "FBA15X")
        self.assertNotIn("freightBillNumber", body)

    def test_ltl_freight_bill_body(self) -> None:
        body = track_ops.build_track_body(7, "wf-1", "FBA15X", "sh-1",
                                          freight_bill="LTL-001")
        self.assertEqual(body["freightBillNumber"], "LTL-001")
        self.assertNotIn("trackBOList", body)


class DeliveryTest(TestCase):
    def test_pick_window_prefers_covering(self) -> None:
        wins = [{"deliveryWindowOptionId": "w1", "startDate": "2026-12-06", "endDate": "2026-12-12"},
                {"deliveryWindowOptionId": "w2", "startDate": "2026-12-13", "endDate": "2026-12-19"}]
        w, why = delivery_ops.pick_window(wins, "2026-12-15")
        self.assertEqual(w["deliveryWindowOptionId"], "w2")
        self.assertIn("覆盖", why)

    def test_pick_window_next_after_est(self) -> None:
        wins = [{"deliveryWindowOptionId": "w2", "startDate": "2026-12-13", "endDate": "2026-12-19"}]
        w, why = delivery_ops.pick_window(wins, "2026-12-01")
        self.assertEqual(w["deliveryWindowOptionId"], "w2")
        self.assertIn("最近一档", why)

    def test_mode_from_channel(self) -> None:
        self.assertEqual(delivery_ops.mode_from_channel("德国 卡航 普货")[0], "陆运")
        self.assertEqual(delivery_ops.mode_from_channel("英国 海派 包税")[0], "海运")
        self.assertEqual(delivery_ops.mode_from_channel("美国 空派 带电")[0], "空运")
        self.assertEqual(delivery_ops.mode_from_channel("")[0], "")   # 无法推断→人工选

    def test_delivery_commit_requires_confirm(self) -> None:
        staff = _ops_user("_staff4")
        self.client.force_login(staff)
        resp = self.client.post("/lingxing/delivery/commit/",
                                data=json.dumps({"plan": "RP9", "confirm": "NO",
                                                 "selections": []}),
                                content_type="application/json")
        self.assertFalse(resp.json()["ok"])
        self.assertIn("确认闸", resp.json()["error"])


class PackingTest(TestCase):
    plan_qty = {"M1": 10, "M2": 5}
    owners = {"M1": ("SELLER", "SELLER"), "M2": ("SELLER", "NONE")}

    def _box(self, items, dims=("50", "40", "30"), weight="12"):
        return {"items": items,
                "dimensions": {"length": dims[0], "width": dims[1], "height": dims[2]},
                "weight": {"value": weight}}

    def test_build_ok_mixed_box(self) -> None:
        boxes = [self._box([{"msku": "M1", "quantity": 6}, {"msku": "M2", "quantity": 5}]),
                 self._box([{"msku": "M1", "quantity": 4}])]
        payload, err = packing_ops.build_boxes(boxes, self.plan_qty, self.owners)
        self.assertIsNone(err)
        self.assertEqual(len(payload), 2)
        self.assertEqual(payload[0]["weight"], {"value": "12", "unit": "KG"})
        self.assertEqual(payload[1]["items"][0]["prepOwner"], "SELLER")
        self.assertEqual(payload[0]["items"][1]["prepOwner"], "NONE")

    def test_build_rejects_unknown_sku(self) -> None:
        boxes = [self._box([{"msku": "M1", "quantity": 10}]),
                 self._box([{"msku": "XX", "quantity": 1}, {"msku": "M2", "quantity": 5}])]
        _, err = packing_ops.build_boxes(boxes, self.plan_qty, self.owners)
        self.assertIn("计划外", err)

    def test_build_rejects_totals_mismatch(self) -> None:
        boxes = [self._box([{"msku": "M1", "quantity": 9}, {"msku": "M2", "quantity": 5}])]
        _, err = packing_ops.build_boxes(boxes, self.plan_qty, self.owners)
        self.assertIn("M1 已装9/计划10", err)

    def test_build_rejects_bad_dimensions(self) -> None:
        boxes = [self._box([{"msku": "M1", "quantity": 10}, {"msku": "M2", "quantity": 5}],
                           weight="abc")]
        _, err = packing_ops.build_boxes(boxes, self.plan_qty, self.owners)
        self.assertIn("尺寸/重量", err)

    def test_box_sku_qty_fallback_only_single_sku(self) -> None:
        single = {"total": 7, "productList": [{"msku": "A"}]}
        mixed = {"total": 7, "productList": [{"msku": "A"}, {"msku": "B"}]}
        self.assertEqual(packing_ops.box_sku_qty(single, {"msku": "A"}), 7)
        self.assertEqual(packing_ops.box_sku_qty(mixed, {"msku": "A"}), 0)
        self.assertEqual(packing_ops.box_sku_qty(mixed, {"msku": "A", "quantityInBox": 3}), 3)


class StaBatchTest(TestCase):
    def _plan_with(self, items: list[dict]) -> None:
        upsert_plan({"ispg_id": 1, "seq": "RP1", "list": items})

    def test_batches_group_by_nation_and_channel(self) -> None:
        self._plan_with([
            {"isp_id": 1, "sku": "A", "msku": "M1", "shipment_plan_quantity": "10",
             "nation": "德国", "logistics_channel_id": "100", "order_sn": "R1", "sid": 6404},
            {"isp_id": 2, "sku": "B", "msku": "M2", "shipment_plan_quantity": "20",
             "nation": "德国", "logistics_channel_id": "100", "order_sn": "R1", "sid": 6404},
            {"isp_id": 3, "sku": "C", "msku": "M3", "shipment_plan_quantity": "30",
             "nation": "法国", "logistics_channel_id": "200", "order_sn": "R2", "sid": 6404},
        ])
        batches = sta_ops.propose_batches(sta_ops.clean_items())
        self.assertEqual(len(batches), 2)
        by_nation = {b["nation"]: b for b in batches}
        self.assertEqual(len(by_nation["德国"]["lines"]), 2)
        payload = sta_ops.batch_to_payload(by_nation["德国"])
        self.assertEqual(payload["sid"], 6404)
        self.assertTrue(payload["plan_name"].startswith("RP1-德国"))
        self.assertEqual(payload["items"][0]["order_sn"], "R1")
        self.assertEqual(payload["_isp_ids"], [1, 2], "建 STA 后要用它回写本地行")

    def test_sta_link_single_and_mixed(self) -> None:
        self._plan_with([
            {"isp_id": 1, "sku": "A", "msku": "M1", "shipment_plan_quantity": "1",
             "nation": "德国", "sta_inbound_plan_id": "wf-a", "sid": 7},
        ])
        link, err = packing_ops.sta_link("RP1")
        self.assertIsNone(err)
        self.assertEqual(link["inbound_plan_id"], "wf-a")
        self.assertEqual(link["sid"], 7)

        upsert_plan({"ispg_id": 2, "seq": "RP2", "list": [
            {"isp_id": 11, "sku": "A", "msku": "M1", "shipment_plan_quantity": "1",
             "nation": "英国", "sta_inbound_plan_id": "wf-b"},
            {"isp_id": 12, "sku": "B", "msku": "M2", "shipment_plan_quantity": "1",
             "nation": "法国", "sta_inbound_plan_id": "wf-c"},
        ]})
        link, err = packing_ops.sta_link("RP2")
        self.assertIsNone(link)
        self.assertIn("混了", err)
        self.assertIn("拆批次", err)

    def test_cross_shop_batch_rejected(self) -> None:
        self._plan_with([
            {"isp_id": 1, "sku": "A", "msku": "M1", "shipment_plan_quantity": "10",
             "nation": "德国", "logistics_channel_id": "100", "sid": 1},
            {"isp_id": 2, "sku": "B", "msku": "M2", "shipment_plan_quantity": "10",
             "nation": "德国", "logistics_channel_id": "100", "sid": 2},
        ])
        batch = sta_ops.propose_batches(sta_ops.clean_items())[0]
        self.assertIsNotNone(batch["error"])
        with self.assertRaises(ValueError):
            sta_ops.batch_to_payload(batch)

    def test_clean_items_excludes_linked_rows(self) -> None:
        self._plan_with([
            {"isp_id": 1, "sku": "A", "msku": "M1", "shipment_plan_quantity": "10",
             "nation": "德国", "sta_inbound_plan_id": "123"},
            {"isp_id": 2, "sku": "B", "msku": "M2", "shipment_plan_quantity": "10",
             "nation": "德国", "is_relate_mws": "1"},
            {"isp_id": 3, "sku": "C", "msku": "M3", "shipment_plan_quantity": "10",
             "nation": "德国", "is_relate_list": "1"},
            {"isp_id": 4, "sku": "D", "msku": "M4", "shipment_plan_quantity": "10",
             "nation": "德国"},
        ])
        self.assertEqual([it.isp_id for it in sta_ops.clean_items()], [4])


class PackingViewTest(TestCase):
    def setUp(self) -> None:
        self.staff = _ops_user("_staff2")
        self.client.force_login(self.staff)
        upsert_plan({"ispg_id": 9, "seq": "RP9", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "shipment_plan_quantity": "3",
             "sta_inbound_plan_id": "wf-9", "sid": 7},
        ]})

    def test_page_lists_skus_from_sta(self) -> None:
        from jiansu_logistics.lingxing import views
        with patch.object(views.packing_ops, "sta_link",
                          return_value=({"sid": 7, "inbound_plan_id": "wf-9"}, None)), \
             patch.object(views.packing_ops, "capture",
                          return_value=({"skus": [{"msku": "M1", "quantity": 3,
                                                   "labelOwner": "SELLER", "prepOwner": "SELLER"}],
                                         "packageGroupings": [{"packingGroupId": "g1", "boxes": []}]},
                                        None)):
            resp = self.client.get("/lingxing/packing/?plan=RP9")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("M1", resp.content.decode())

    def test_save_requires_confirm(self) -> None:
        resp = self.client.post("/lingxing/packing/save/",
                                data=json.dumps({"plan": "RP9", "confirm": "WRONG", "boxes": []}),
                                content_type="application/json")
        self.assertFalse(resp.json()["ok"])
        self.assertIn("确认闸", resp.json()["error"])

    def test_save_calls_service_on_confirm(self) -> None:
        from jiansu_logistics.lingxing import views
        with patch.object(views.packing_ops, "save_packing",
                          return_value=({"archive": "x.json"}, None)) as m:
            resp = self.client.post("/lingxing/packing/save/",
                                    data=json.dumps({"plan": "RP9", "confirm": "RP9",
                                                     "boxes": [{"items": []}]}),
                                    content_type="application/json")
        self.assertTrue(resp.json()["ok"])
        m.assert_called_once()
        self.assertEqual(m.call_args[0][0], "RP9")


class ProgressViewTest(TestCase):
    def test_board_shows_pending_and_hides_shipped(self) -> None:
        staff = User.objects.create_user("_staff", password="x", is_staff=True)
        upsert_shipment(dict(SAMPLE, id=1, shipment_sn="SP-PICK", status=-1))
        upsert_shipment(dict(SAMPLE, id=2, shipment_sn="SP-SHIP", status=0))
        upsert_shipment(dict(SAMPLE, id=3, shipment_sn="SP-DONE", status=10))
        upsert_plan({"ispg_id": 1, "seq": "RP1",
                     "list": [{"isp_id": 1, "sku": "A", "shipment_plan_quantity": "9",
                               "shipment_time": "2026-12-01", "sta_inbound_plan_id": "",
                               "is_relate_mws": "0", "is_relate_list": "0"}]})
        self.client.force_login(staff)
        resp = self.client.get("/lingxing/progress/")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        for text in ("SP-PICK", "SP-SHIP", "RP1"):
            self.assertIn(text, html)
        self.assertNotIn("SP-DONE", html)


class StatusMultiFbaTest(TestCase):
    def test_worst_fba_wins(self) -> None:
        from .status import plan_stages
        upsert_plan({"ispg_id": 11, "seq": "RP-M", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1",
             "mws_relate": [{"shipment_mws_sn": "FBA00000001A"}]},
            {"isp_id": 2, "sku": "B", "msku": "M2",
             "mws_relate": [{"shipment_mws_sn": "FBA00000002A"}]},
        ]})
        PlanItem.objects.filter(isp_id=1).update(raw_json={
            "mws_relate": [{"shipment_mws_sn": "FBA00000001A"}]})
        PlanItem.objects.filter(isp_id=2).update(raw_json={
            "mws_relate": [{"shipment_mws_sn": "FBA00000002A"}]})
        upsert_shipment(dict(SAMPLE, id=21, shipment_sn="SP-A", status=0,
                             raw_json={"fba": "FBA00000001A"}))
        upsert_shipment(dict(SAMPLE, id=22, shipment_sn="SP-B", status=-1,
                             raw_json={"fba": "FBA00000002A"}))
        row = [r for r in plan_stages(50) if r["plan"] == "RP-M"][0]
        self.assertEqual(row["stage"], "待配货")
        self.assertIn("FBA00000001A", row["fba"])
        self.assertIn("FBA00000002A", row["fba"])


class StaRequeryTest(TestCase):
    def test_skip_voided_and_refuse_ambiguous(self) -> None:
        records = [
            {"planName": "RP-1-德国-C", "inboundPlanId": "voided", "sid": 7,
             "status": "VOIDED"},
            {"planName": "RP-1-德国-C", "inboundPlanId": "one", "sid": 7},
        ]
        with patch("jiansu_logistics.lingxing.client.call",
                   return_value=({"records": records}, None)):
            self.assertEqual(sta_ops.find_task_by_plan_name(7, "RP-1-德国-C"), "one")
        records.append({"planName": "RP-1-德国-C", "inboundPlanId": "two", "sid": 7})
        with patch("jiansu_logistics.lingxing.client.call",
                   return_value=({"records": records}, None)):
            self.assertIsNone(sta_ops.find_task_by_plan_name(7, "RP-1-德国-C"))
            # 建单前严格回查:不唯一必须停,不能当成"没有"继续建
            self.assertIs(sta_ops.find_task_by_plan_name(7, "RP-1-德国-C", strict=True),
                          sta_ops.TASK_UNCERTAIN)
        with patch("jiansu_logistics.lingxing.client.call",
                   return_value=(None, "接口超时")):
            self.assertIs(sta_ops.find_task_by_plan_name(7, "RP-1-德国-C", strict=True),
                          sta_ops.TASK_UNCERTAIN)


class AcceptedStageTest(TestCase):
    def test_placement_stage(self) -> None:
        from .status import stage_of
        stage, nxt = stage_of(True, True, True, None, False)
        self.assertEqual(stage, "待分仓确认")
        self.assertIn("placement", nxt)
        # 未知(领星网页确认的旧数据)维持旧判定
        self.assertEqual(stage_of(True, True, True, None, None)[0], "待下单/待同步")
        self.assertEqual(stage_of(True, True, True, None, True)[0], "待下单/待同步")

    def test_mark_accepted(self) -> None:
        from .placement_ops import _mark_accepted
        upsert_plan({"ispg_id": 12, "seq": "RP-ACC", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1"}]})
        _mark_accepted("RP-ACC", "opt-1")
        plan = ShipmentPlan.objects.get(seq="RP-ACC")
        self.assertIsNotNone(plan.placement_accepted_at)
        self.assertEqual(plan.placement_option_id, "opt-1")


class DeliveryRebuildTest(TestCase):
    def setUp(self) -> None:
        self.staff = _ops_user("_ops_deliv")
        self.client.force_login(self.staff)

    def test_server_rebuilds_window(self) -> None:
        from jiansu_logistics.lingxing import views
        ready = {"ready": True, "ship_date": "2026-12-03", "shipments": [{
            "shipment_id": "sh1", "wh": "BER8",
            "spd": [{"option_id": "spd1"}],
            "windows": [{"window_id": "w1", "start": "2026-12-10", "end": "2026-12-12"}],
            "auto_window": "w1", "transport_mode": "陆运"}]}
        with patch.object(views.delivery_ops, "delivery_view", return_value=(ready, None)), \
             patch.object(views.delivery_ops, "delivery_commit",
                          return_value=[{"ok": True}]) as commit:
            resp = self.client.post("/lingxing/delivery/commit/",
                                    data=json.dumps({"plan": "RP9", "confirm": "RP9",
                                                     "selections": [{
                                                         "shipment_id": "sh1",
                                                         "window_id": "STALE",
                                                         "start": "2000-01-01",
                                                         "end": "2000-01-02"}]}),
                                    content_type="application/json")
        self.assertTrue(resp.json()["ok"])
        sel = commit.call_args[0][1][0]
        self.assertEqual(sel["window_id"], "w1")   # 前端过期时段被服务端重建
        self.assertEqual(sel["start"], "2026-12-10")

    def test_unknown_shipment_rejected(self) -> None:
        from jiansu_logistics.lingxing import views
        ready = {"ready": True, "shipments": []}
        with patch.object(views.delivery_ops, "delivery_view", return_value=(ready, None)):
            resp = self.client.post("/lingxing/delivery/commit/",
                                    data=json.dumps({"plan": "RP9", "confirm": "RP9",
                                                     "selections": [{"shipment_id": "ghost"}]}),
                                    content_type="application/json")
        self.assertEqual(resp.status_code, 400)


class SpFindTest(TestCase):
    def test_find_prints_status(self) -> None:
        from django.core.management import call_command
        with patch("jiansu_logistics.lingxing.client.call",
                   return_value=([{"process_status": 1, "order_sn": "SP-NEW"}], None)):
            out = []
            call_command("sp_find", "--flag", "abc",
                         stdout=type("W", (), {"write": out.append})())
        self.assertIn("SP-NEW", "".join(out))


class ShipmentOpsTest(TestCase):
    def test_confirm_gate(self) -> None:
        self.assertIn("必须", sp_ops.require_confirm("", {"SP1"}))
        self.assertIn("不匹配", sp_ops.require_confirm("SP2", {"SP1"}))
        self.assertIsNone(sp_ops.require_confirm("SP1", {"SP1"}))
        # 多单:只确认一张不算,必须全列
        self.assertIn("不匹配", sp_ops.require_confirm("SP1", {"SP1", "SP2"}))
        self.assertIsNone(sp_ops.require_confirm("SP1,SP2", {"SP1", "SP2"}))

    def test_sp_send_skips_not_ready(self) -> None:
        from django.core.management import call_command
        with patch("jiansu_logistics.lingxing.client.call",
                   return_value=({"status": -1, "status_name": "待配货"}, None)), \
             patch.object(sp_ops, "send_goods") as send:
            call_command("sp_send", "--sn", "SP-PICK", "--confirm", "SP-PICK")
        send.assert_not_called()

    def test_wait_process_success(self) -> None:
        with patch.object(sp_ops.client, "call", side_effect=[
            ([{"process_status": 0}], None),
            ([{"process_status": 1, "order_sn": "SP261130002"}], None),
        ]), patch.object(sp_ops.time, "sleep", lambda s: None):
            row, failed, err = sp_ops.wait_process_result("flag", interval=0)
        self.assertFalse(failed)
        self.assertEqual(row["order_sn"], "SP261130002")

    def test_wait_process_failure(self) -> None:
        with patch.object(sp_ops.client, "call",
                          return_value=([{"process_status": 2, "process_msg": "库存不足"}], None)), \
             patch.object(sp_ops.time, "sleep", lambda s: None):
            row, failed, err = sp_ops.wait_process_result("flag", interval=0)
        self.assertTrue(failed)
        self.assertEqual(err, "库存不足")

    def test_stock_precheck_reports_gap(self) -> None:
        upsert_stock({"wid": 9120, "sku": "A", "seller_id": "0", "fnsku": "",
                      "product_valid_num": 3})
        upsert_stock({"wid": 9121, "sku": "A", "seller_id": "0", "fnsku": "",
                      "product_valid_num": 2})
        self.assertEqual(sp_ops.stock_precheck([{"sku": "A", "num": 5}]), [])
        gaps = sp_ops.stock_precheck([{"sku": "A", "num": 8}])
        self.assertEqual(gaps, [{"sku": "A", "need": 8, "available": 5,
                                 "locked": 0, "gap": 3}])

    def test_stock_precheck_respects_warehouse(self) -> None:
        upsert_stock({"wid": 9120, "sku": "A", "seller_id": "0", "fnsku": "",
                      "product_valid_num": 3})
        upsert_stock({"wid": 9121, "sku": "A", "seller_id": "0", "fnsku": "",
                      "product_valid_num": 2})
        gaps = sp_ops.stock_precheck([{"sku": "A", "num": 4}], wid=9120)
        self.assertEqual(gaps, [{"sku": "A", "need": 4, "available": 3,
                                 "locked": 0, "gap": 1}])

SAMPLE = {
    "id": 17494782,
    "shipment_sn": "SP261130002",
    "status": 0,
    "status_name": "待发货",
    "wname": "深圳仓",
    "create_user": "浩轩",
    "shipment_user": "",
    "logistics_provider_id": "10000475",
    "logistics_provider_name": "百易卡航",
    "logistics_channel_name": "法国 卡航 普货 自税 快递派(中欧卡航不包税）",
    "method_name": "卡航",
    "destination_fulfillment_center_id": "CDG7",
    "head_fee_type": 0,
    "head_fee_type_name": "按计费重",
    "logistics_tracking_number": "",
    "pay_status": 4,
    "expected_arrival_date": "2026-12-15",
    "etd_date": "",
    "eta_date": "",
    "delivery_date": "",
    "shipment_time": "",
    "actual_shipment_time": "",
    "is_delete": 0,
    "gmt_create": "2026-11-30 15:12:58",
    "gmt_modified": "2026-11-30 15:13:02",
}


class ShipmentUpsertTest(TestCase):
    def test_upsert_inserts_then_updates_by_lingxing_id(self) -> None:
        obj, created = upsert_shipment(SAMPLE)
        self.assertTrue(created)
        self.assertEqual(obj.expected_arrival_date, date(2026, 12, 15))
        self.assertIsNotNone(obj.lingxing_created_at)
        self.assertEqual(obj.raw_json["id"], 17494782, "raw_json 必须保留原始行")

        changed = dict(SAMPLE, status=10, status_name="已发货")
        obj2, created2 = upsert_shipment(changed)
        self.assertFalse(created2)
        self.assertEqual(obj2.pk, obj.pk)
        self.assertEqual(Shipment.objects.count(), 1)
        self.assertEqual(obj2.status_name, "已发货")

    def test_channel_upsert_dedupes_by_id(self) -> None:
        row = {
            "id": "10011640", "channel_name": "英国 海运 平邮 含税 包清关",
            "method_id": 241372120317800453, "method_name": "卡航", "valid_period": 18,
            "is_include_tax": 1, "enabled": 1, "receive_country_codes": "GB",
            "provider": {"id": "10000475", "logistics_provider_name": "百易卡航"},
        }
        obj, created = upsert_channel(row)
        self.assertTrue(created)
        self.assertEqual(obj.provider_name, "百易卡航")
        self.assertTrue(obj.is_include_tax)
        upsert_channel(dict(row, channel_name="改名"))
        self.assertEqual(Channel.objects.count(), 1)
        self.assertEqual(Channel.objects.get().channel_name, "改名")

    def test_product_and_stock_upsert(self) -> None:
        upsert_product({"id": 142787, "sku": "Pink3", "product_name": "背包",
                        "cg_price": "12.30", "status": 1, "status_text": "启用"})
        upsert_product({"id": 142787, "sku": "Pink3", "product_name": "背包2",
                        "cg_price": "12.30", "status": 1, "status_text": "启用"})
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(Product.objects.get().product_name, "背包2")

        _, created = upsert_stock({"wid": 9120, "sku": "Pink3", "seller_id": "0", "fnsku": "",
                                   "product_total": 10, "product_valid_num": 8,
                                   "product_qc_num": 1, "product_lock_num": 0,
                                   "product_onway": 5})
        self.assertTrue(created)
        _, created2 = upsert_stock({"wid": 9120, "sku": "Pink3", "seller_id": "0", "fnsku": "",
                                    "product_total": 11, "product_valid_num": 9})
        self.assertFalse(created2)

    def test_plan_resync_preserves_local_sta_id(self) -> None:
        row = {"ispg_id": 7, "seq": "RP7", "list": [
            {"isp_id": 1, "sku": "A", "msku": "M1", "shipment_plan_quantity": "1"}]}
        upsert_plan(row)
        PlanItem.objects.update(sta_inbound_plan_id="wf-keep")
        upsert_plan(row)   # 重同步,接口仍不带 sta id
        self.assertEqual(PlanItem.objects.get().sta_inbound_plan_id, "wf-keep")

    def test_plan_upsert_replaces_items(self) -> None:
        row = {
            "ispg_id": 26196, "seq": "RP261130001", "create_user": "炜侃",
            "create_time": "2026-11-30 10:49:24",
            "list": [{
                "isp_id": 318739, "msku": "AIO-BRE-03CL1P-FG-IT-1030", "sku": "AIO-BRE-03CL1P",
                "shipment_plan_quantity": "250", "box_num": "1", "order_sn": "R261130001",
                "shipment_time": "2026-11-30", "is_relate_mws": "0", "is_relate_list": "0",
                "status_name": "待生成", "diff_num": "-250",
            }],
        }
        plan, created = upsert_plan(row)
        self.assertTrue(created)
        self.assertEqual(PlanItem.objects.count(), 1)
        self.assertEqual(plan.items.get().quantity, 250)
        self.assertEqual(plan.items.get().shipment_date, date(2026, 11, 30))

        row2 = dict(row, list=row["list"] + [dict(row["list"][0], isp_id=318740)])
        upsert_plan(row2)
        self.assertEqual(PlanItem.objects.count(), 2)
        self.assertEqual(ShipmentPlan.objects.count(), 1)

    def test_prune_keeps_recent_and_drops_old(self) -> None:
        old_done = dict(SAMPLE, id=1, shipment_sn="OLD", status=1,
                        gmt_create="2025-01-01 00:00:00")
        old_pending = dict(SAMPLE, id=3, shipment_sn="OLD-PENDING", status=0,
                           gmt_create="2025-01-01 00:00:00")
        new = dict(SAMPLE, id=2, shipment_sn="NEW")
        for row in (old_done, old_pending, new):
            upsert_shipment(row)
        self.assertEqual(prune_shipments(7), 1)
        self.assertEqual(sorted(Shipment.objects.values_list("shipment_sn", flat=True)),
                         ["NEW", "OLD-PENDING"])


class PrepOwnerPickTests(TestCase):
    def test_prefers_seller_not_joined_value(self) -> None:
        from jiansu_logistics.lingxing import sta_ops
        # 2026-12-11 事故:逗号分隔的候选被拼成 "AMAZON, SELLER" 遭领星 400
        self.assertEqual(sta_ops.pick_prep_owner(["AMAZON", "SELLER", "NONE"]), "SELLER")
        self.assertEqual(sta_ops.pick_prep_owner(["NONE"]), "NONE")
        self.assertEqual(sta_ops.pick_prep_owner(["AMAZON"]), "AMAZON")
        self.assertEqual(sta_ops.pick_prep_owner(["OTHER"]), "")
