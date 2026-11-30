"""第⑤步 追踪码回填:SPD 逐箱 boxId+trackingId;LTL 传主运单号。

坑(已验证):
- 开放接口填进去读不回 —— 回填后人工去页面核
- 一个运单可挂多个 FBA:箱数校验按本 FBA 开头的箱号数算
- 单号不带承运商前缀(DPDUK… 只取数字;1Z 是 UPS 本体要留)
- 时序:货代收货后才出逐箱单号,发货时 tracking 为空是正常态,不挡发货
"""
from . import client, packing_ops

BOXES = "/amzStaServer/openapi/inbound-shipment/listShipmentBoxes"
UPLOAD = "/amzStaServer/openapi/inbound-shipment/updateShipmentTrack"


def fetch_boxes(sid: int, shipment_confirmation_id: str):
    """按 FBA 货件号查箱子(必须传 shipmentConfirmationId,传内部 shipmentId 会报
    「请传入货件单号」)。返回箱子含 boxId(=FBA…U000001 与货代模板箱号同口径)、
    重量尺寸、productList(msku/sku/fnsku/parentAsin/quantityInBox)。"""
    data, err = client.call(BOXES, {"sid": sid,
                                    "shipmentConfirmationId": shipment_confirmation_id})
    if err:
        return None, err
    boxes = []
    for sl in (data or {}).get("shipmentList") or []:
        boxes.extend(sl.get("shipmentPackingList") or [])
    return [{"box_id": b.get("boxId") or "",
             "local_box_id": b.get("localBoxId") or "",
             "total": b.get("total"),
             "weight": b.get("weight"), "weight_unit": b.get("weightUnit") or "KG",
             "length": b.get("length"), "width": b.get("width"), "height": b.get("height"),
             "products": [{"msku": p.get("msku"), "sku": p.get("sku"),
                           "fnsku": p.get("fnsku"), "asin": p.get("asin"),
                           "parent_asin": p.get("parentAsin"),
                           "quantity": p.get("quantityInBox"),
                           "url": p.get("url"), "title": p.get("title")}
                          for p in b.get("productList") or []],
             "tracking": b.get("trackingId") or ""}
            for b in boxes], None


def build_track_body(sid: int, inbound_plan_id: str, shipment_confirmation_id: str,
                     shipment_id: str, pairs: list[dict] | None = None,
                     freight_bill: str = "", bol: str = "") -> dict:
    """提交体。纯函数。pairs=[{box_id, tracking_id}](SPD 逐箱);LTL 用 freight_bill。"""
    body = {"sid": sid, "inboundPlanId": inbound_plan_id,
            "shipmentConfirmationId": shipment_confirmation_id,
            "shipmentId": shipment_id}
    if pairs:
        body["trackBOList"] = [{"boxId": p["box_id"], "trackingId": p["tracking_id"]}
                               for p in pairs]
    if freight_bill:
        body["freightBillNumber"] = freight_bill
    if bol:
        body["billOfLadingNumber"] = bol
    return body


def upload_track(plan_seq: str, shipment_id: str, shipment_confirmation_id: str,
                 pairs: list[dict] | None = None, freight_bill: str = "",
                 bol: str = ""):
    """回填追踪码(写操作,调用方带人工闸)。返回 (data, err)。"""
    link, err = packing_ops.sta_link(plan_seq)
    if err:
        return None, err
    if not pairs and not freight_bill and not bol:
        return None, "没有任何单号可填(SPD 给 pairs,LTL 给 freight_bill / bol)"
    return client.call(UPLOAD, build_track_body(
        link["sid"], link["inbound_plan_id"], shipment_confirmation_id, shipment_id,
        pairs=pairs, freight_bill=freight_bill, bol=bol))
