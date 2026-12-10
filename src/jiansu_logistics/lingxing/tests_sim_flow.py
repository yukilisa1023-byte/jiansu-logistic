# -*- coding: utf-8 -*-
"""离线全链路仿真单:假领星接口跑 10 单,不碰真实外部接口。

链路:建STA(命令层) → 装箱保存 → 分仓生成/确认 → 配送预约 → 箱唛 → 发货单 prepare/create/send。
第 9 单验证只读账号被拒;第 10 单验证装箱总量不符被拒。
产生的文件(data/packing、data/labels、data/sp_specs、data/sta_pending)在清理阶段删除。
"""
import base64
import json
import pathlib
import shutil
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import Client, TestCase

SID = 6394
DATA = pathlib.Path(settings.BASE_DIR) / "data"
N = 10


def fba_of(seq: str) -> str:
    body = (seq + "XXXXXXXXX")[:9]
    return "FBA" + body


class FakeLy:
    """假领星:按路径回 canned 数据;同一批对象在接口间串起来。"""

    def __init__(self):
        self.pid_of = {}     # seq -> pid
        self.confirmed = set()
        self.shipped = []
        self.sp_sn_of = {}   # seq -> 发货单号(建单后计划关联)

    def _seq_of_pid(self, pid: str) -> str:
        return pid.replace("wf-sim-", "") if pid else ""

    def call(self, path, body=None):
        body = body or {}
        p = path.rsplit("/", 1)[-1]
        if p == "shipFromAddressList":
            return ([{"id": 1, "alias_name": "SIM", "street_detail1": "st1",
                      "city": "Berlin", "country_code": "DE", "phone": "123",
                      "zip_code": "10115", "sender_name": "X", "province": "BE"}], None)
        if p == "createInboundPlan":
            seq = body["planName"].split("-")[0]
            self.pid_of[seq] = f"wf-sim-{seq}"
            return ({"taskId": f"t-{seq}", "inboundPlanId": self.pid_of[seq]}, None)
        if p == "operate":
            tid = body.get("taskId", "")
            seq = tid.replace("t-", "") if tid.startswith("t-") else ""
            return ({"taskStatus": "success",
                     "inboundPlanId": self.pid_of.get(seq, "wf-sim-any")}, None)
        if p == "page":
            recs = [{"planName": f"{s}-德国-德国-SIM", "sid": str(SID),
                     "status": "ACTIVE", "inboundPlanId": pid}
                    for s, pid in self.pid_of.items()]
            return ({"records": recs}, None)
        if p == "shipmentPlanLists":
            # 建单成功 = 计划行 mws_relate 里出现 shipment_list_sn
            rows = [{"seq": s, "list": [{"mws_relate": [{
                        "shipment_mws_sn": fba_of(s),
                        "shipment_list_sn": self.sp_sn_of.get(s)}]}]}
                    for s in self.pid_of]
            return ({"list": rows, "total": len(rows)}, None)
        if p == "listPackingGroupItems":
            return ({"packingGroupList": [{"packingGroupId": "pg-1",
                     "packingGroupItemList": [
                         {"msku": "M1", "fnsku": "XFN1", "quantity": 100,
                          "labelOwner": "SELLER", "prepOwner": "SELLER"},
                         {"msku": "M2", "fnsku": "XFN2", "quantity": 20,
                          "labelOwner": "SELLER", "prepOwner": "SELLER"}]}]}, None)
        if p == "listInboundPlanGroupPacking":
            return ({"packingGroupList": [{"packingGroupId": "pg-1",
                                           "shipmentPackingList": []}]}, None)
        if p == "setLocalPackingInformation":
            return ({}, None)
        if p == "setPackingInformation":
            return ({}, None)
        if p == "detail":
            seq = self._seq_of_pid(body.get("inboundPlanId", ""))
            return ({"inboundPlanId": body.get("inboundPlanId"), "status": "ACTIVE",
                     "addressVO": {"countryCode": "DE"},
                     "shipmentList": [{
                         "shipmentId": f"sh-sim-{seq}",
                         "shipmentConfirmationId": fba_of(seq),
                         "status": "READY_TO_SEND"}]}, None)
        if p == "shipmentPreView":
            return ({"placementOptionList": self._options(body)}, None)
        if p == "generatePlacementOptions":
            return ({"taskId": "tp-1"}, None)
        if p == "confirmPlacementOption":
            self.confirmed.add(self._seq_of_pid(body.get("inboundPlanId", "")))
            return ({"taskId": "tc-1"}, None)
        if p == "getTransportList":
            return ({"transportVOList": [{
                "transportationOptionId": "opt-1", "alphaCode": "Other",
                "alphaName": "SIM承运", "shippingMode": "GROUND_SMALL_PARCEL",
                "shippingSolution": "USE_YOUR_OWN_CARRIER"}]}, None)
        if p == "generateTransportList":
            return ({"operationId": "to-1"}, None)
        if p == "getDeliveryDateList":
            return ({"shipmentList": [{"deliveryWindowOptionId": "win-1",
                                       "startDate": "2026-12-10",
                                       "endDate": "2026-12-15"}]}, None)
        if p == "getInboundShipmentListMwsDetail":
            # 发货前四项齐全:商品/辅料/装箱/物流
            return ({
                "status": 0, "status_name": "待发货",
                "items": [{"sku": "S1", "num": 120}],
                "auxs": [{"aux_sku": "AUX1"}],
                "box_list": [{"box_num": "1", "cg_box_length": "50",
                              "cg_box_width": "40", "cg_box_height": "30",
                              "cg_box_weight": "12.5"}],
                "box_total": {"total_box_num": 1},
                "logistics_provider_name": "欧克国际",
                "logistics_channel_name": "德国-SIM",
                "head_logistics_list": {
                    "estimate_expenses_list": {"logistics_fee": "10.00"},
                    "actual_expenses_list": {"logistics_fee": "10.00"},
                },
            }, None)
        if p in ("commitStaDeliverTime", "setDeliveryService", "sendGoods"):
            if p == "sendGoods":
                self.shipped.extend(body.get("shipment_nos") or [])
            return ({}, None)
        if p == "listShipmentBoxes":
            return ({"shipmentList": [{"shipmentPackingList": [{
                "boxId": "FBA15SIM00001U000001", "localBoxId": "1",
                "total": 120, "weight": "12.5", "weightUnit": "KG",
                "length": "50", "width": "40", "height": "30",
                "productList": [
                    {"msku": "M1", "sku": "S1", "fnsku": "XFN1", "quantityInBox": 100},
                    {"msku": "M2", "sku": "S2", "fnsku": "XFN2", "quantityInBox": 20},
                ]}]}]}, None)
        if p == "printFbaLabels":
            return ({"file_base64": base64.b64encode(b"%PDF-1.4 SIM").decode()}, None)
        if p == "createReadySendOrder":
            fba = ((body.get("list") or [{}])[0]).get("shipment_id") or ""
            for s in self.pid_of:
                if fba_of(s) == fba:
                    self.sp_sn_of[s] = "SP-SIM-1"
            return ({"request_flag": "rf-1"}, None)
        if p == "searchProcessResult":
            return ([{"process_status": 1, "shipment_sn": "SP-SIM-1"}], None)
        return (None, f"[fake] 未定义接口 {path}")

    def _options(self, body):
        seq = self._seq_of_pid(body.get("inboundPlanId", ""))
        accepted = seq in self.confirmed or (not seq and bool(self.confirmed))
        return [{
            "placementOptionId": "po-1",
            "placementStatus": "ACCEPTED" if accepted else "OFFERED",
            "fees": [{"amount": 0, "code": "EUR"}],
            "expiration": {"year": 2026, "monthValue": 12, "dayOfMonth": 31,
                           "hour": 0, "minute": 0},
            "shipmentInformationList": [{
                "shipmentId": f"sh-sim-{seq}", "shipmentName": "SIM货件",
                "wareHouseId": "POZ1",
                "address": {"city": "Poznan", "postalCode": "61000",
                            "countryCode": "DE"},
                "itemList": [{"msku": "M1", "quantity": 100},
                             {"msku": "M2", "quantity": 20}]}]}]


class SimFlowTenRoundsTest(TestCase):
    def setUp(self):
        from jiansu_logistics.lingxing.models import Seller
        self.fake = FakeLy()
        self.patcher = patch("jiansu_logistics.lingxing.client.call",
                             side_effect=self.fake.call)
        self.patcher.start()
        self.patcher2 = patch("jiansu_logistics.lingxing.sp_ops.verify_shipped",
                              return_value=({"SP-SIM-1": "已发货"}, []))
        self.patcher2.start()
        g, _ = Group.objects.get_or_create(name="运营")
        self.op = User.objects.create_user("simop", password="x")
        self.op.is_staff = True
        self.op.groups.add(g)
        self.op.save()
        self.ro = User.objects.create_user("simro", password="x")
        self.ro.is_staff = True
        self.ro.save()
        Seller.objects.create(sid=SID, seller_id="SELLER1", marketplace_id="MKT1")
        self.c = Client()
        self.c.force_login(self.op)

    def tearDown(self):
        self.patcher.stop()
        self.patcher2.stop()
        for seq in [f"RPSIM{i:02d}" for i in range(1, N + 1)]:
            for path in (DATA / "packing" / f"{seq}.json",
                         DATA / "sp_specs" / f"{seq}.json",
                         DATA / "sp_pending" / f"{seq}.json"):
                path.unlink(missing_ok=True)
            shutil.rmtree(DATA / "labels" / seq, ignore_errors=True)
        shutil.rmtree(DATA / "sta_pending", ignore_errors=True)

    def _seed(self, seq: str):
        from jiansu_logistics.lingxing.models import (
            Channel, InventoryStock, PlanItem, ShipmentPlan)
        for sku in ("SKU-1", "SKU-2"):
            InventoryStock.objects.get_or_create(
                wid=1, sku=sku, seller_id="", fnsku="",
                defaults={"total": 1000, "valid": 1000})
        cid = "9" + seq[-2:]
        Channel.objects.create(lingxing_id=cid, channel_name="德国-SIM",
                               provider_name="运达通卡航", valid_period=15,
                               raw_json={"freight": [
                                   {"billing_weight_start": "0",
                                    "billing_price": "10"}]})
        sp = ShipmentPlan.objects.create(ispg_id=int(seq[-2:]), seq=seq,
                                            provider_name="运达通卡航")
        rows = [("M1", "XFN1", "SKU-1", 100), ("M2", "XFN2", "SKU-2", 20)]
        for i, (msku, fn, sku, qty) in enumerate(rows, 1):
            PlanItem.objects.create(
                plan=sp, isp_id=int(seq[-2:]) * 10 + i, sku=sku, msku=msku,
                fnsku=fn, product_name=f"仿真品{i}", nation="德国", sid=SID,
                logistics_channel_id=cid, logistics_name="德国-SIM",
                quantity=qty, method_name="空派", wid=1,
                raw_json={"mws_relate": [{"shipment_mws_sn": fba_of(seq)}]})

    def _flow(self, seq: str, boxes=None):
        self._seed(seq)
        call_command("pipeline_run", plan=seq, confirm=seq)
        from jiansu_logistics.lingxing.models import PlanItem
        assert PlanItem.objects.filter(plan__seq=seq).exclude(
            sta_inbound_plan_id="").exists(), "建STA 未回写"
        boxes = boxes or [{
            "dimensions": {"length": "40", "width": "30", "height": "20"},
            "weight": {"value": "10"},
            "items": [{"msku": "M1", "quantity": 100},
                      {"msku": "M2", "quantity": 20}]}]
        r = self.c.post("/lingxing/packing/save/",
                        json.dumps({"plan": seq, "confirm": seq, "boxes": boxes}),
                        content_type="application/json")
        assert r.json().get("ok"), r.content
        assert (DATA / "packing" / f"{seq}.json").exists(), "装箱归档未写"
        r = self.c.post("/lingxing/placement/generate/",
                        json.dumps({"plan": seq, "confirm": seq}),
                        content_type="application/json")
        assert r.json().get("ok"), r.content
        r = self.c.post("/lingxing/placement/confirm/", json.dumps(
            {"plan": seq, "confirm": seq, "option_id": "po-1",
             "shipment_ids": [f"sh-sim-{seq}"]}), content_type="application/json")
        assert r.json().get("ok"), r.content
        r = self.c.post("/lingxing/delivery/commit/", json.dumps(
            {"plan": seq, "confirm": seq, "selections": [{
                "shipment_id": f"sh-sim-{seq}", "window_id": "win-1",
                "start": "2026-12-10", "end": "2026-12-15",
                "option_id": "opt-1", "transport_mode": "空运",
                "shipping_mode": "GROUND_SMALL_PARCEL", "ship_date": "2026-12-08"}]}),
            content_type="application/json")
        assert r.json().get("ok"), r.content
        r = self.c.post("/lingxing/labels/", {"plan": seq, "kind": "box"})
        assert r.status_code == 200
        pdfs = list((DATA / "labels" / seq).glob("*.pdf"))
        assert pdfs and pdfs[0].read_bytes().startswith(b"%PDF"), "箱唛 PDF 未落盘"
        r = self.c.post("/lingxing/sp/", {"plan": seq, "action": "prepare"})
        assert "发货清单已生成" in r.content.decode(), r.content[-400:]
        spec = json.loads((DATA / "sp_specs" / f"{seq}.json").read_text(encoding="utf-8"))
        assert len(spec.get("list") or []) == 2, spec
        r = self.c.post("/lingxing/sp/", {"plan": seq, "action": "create",
                                          "hold_ms": "4000"})
        assert "已关联计划" in r.content.decode(), r.content[-400:]
        r = self.c.post("/lingxing/sp/", {"plan": seq, "action": "send",
                                          "shipment_nos": "SP-SIM-1",
                                          "hold_ms": "4000"})
        assert r.status_code == 200

    def test_ten_simulated_orders(self):
        for i in range(1, 9):
            self._flow(f"RPSIM{i:02d}")
        # 第 9 单:只读账号写操作 → 403
        seq = "RPSIM09"
        self._seed(seq)
        ro = Client()
        ro.force_login(self.ro)
        r = ro.post("/lingxing/packing/save/",
                    json.dumps({"plan": seq, "confirm": seq, "boxes": []}),
                    content_type="application/json")
        self.assertEqual(r.status_code, 403)
        # 第 10 单:装箱总量不符 → 拒绝
        seq = "RPSIM10"
        self._seed(seq)
        call_command("pipeline_run", plan=seq, confirm=seq)
        r = self.c.post("/lingxing/packing/save/", json.dumps(
            {"plan": seq, "confirm": seq, "boxes": [{
                "dimensions": {"length": "1", "width": "1", "height": "1"},
                "weight": {"value": "1"},
                "items": [{"msku": "M1", "quantity": 50}]}]}),
            content_type="application/json")
        self.assertFalse(r.json().get("ok"))
        self.assertIn("对不上", r.json().get("error", ""))
        self.assertEqual(len(self.fake.shipped), 8)
