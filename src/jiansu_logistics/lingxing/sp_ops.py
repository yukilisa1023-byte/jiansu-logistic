"""发货单(SP)操作层:生成 → 发货。

写操作走官方开放接口(网页 cookie 方案已弃,见 README 决策)。
分配库存(lockStock)不在本工具职责内 —— 那是采购管理的事;
本工具只依赖其结果(status -1 待配货 → 0 待发货)。
全部为显式单步函数,不做自动串联 —— 确认闸在 CLI/视图层,这里只干活。
创建是异步的:createReadySendOrder 拿 request_flag → searchProcessResult 轮询。
"""
import time
import uuid

from . import client
from .util import is_accepted
from .models import InventoryStock

CREATE_READY = "/erp/sc/routing/storage/shipment/createReadySendOrder"
CREATE_SENDED = "/erp/sc/routing/storage/shipment/createSendedOrder"
SEARCH_RESULT = "/erp/sc/routing/storage/shipment/searchProcessResult"
SEND_GOODS = "/erp/sc/storage/shipment/sendGoods"
DETAIL = "/erp/sc/routing/storage/shipment/getInboundShipmentListMwsDetail"
DELETE_ORDER = "/basicOpen/openapi/fbaShipment/deleteShipmentList"
PLAN_PATH = "/erp/sc/data/fba_report/shipmentPlanLists"


def _read_sn(sn: str):
    detail, err = client.call(DETAIL, {"shipment_sn": sn})
    return sn, detail, err


SHIP_TABS = ("发货商品", "关联辅料", "装箱信息", "物流信息")


def ship_readiness(detail: dict) -> list[str]:
    """发货前四项硬检:发货商品 / 关联辅料 / 装箱信息 / 物流信息。

    返回问题列表;空列表才允许发货。"""
    problems = []
    items = detail.get("items") or []
    total_qty = sum(int(x.get("num") or 0) for x in items)
    if not items or total_qty <= 0:
        problems.append("发货商品为空")
    elif any(not x.get("sku") or int(x.get("num") or 0) <= 0 for x in items):
        problems.append("发货商品有缺 SKU/数量")

    if not (detail.get("auxs") or []):
        problems.append("未关联辅料")

    boxes = detail.get("box_list") or []
    box_total = (detail.get("box_total") or {}).get("total_box_num")
    if not boxes or not int(box_total or 0):
        problems.append("装箱信息为空")
    else:
        bad = [b.get("box_num") for b in boxes
               if not b.get("cg_box_weight")
               or not (b.get("cg_box_length") and b.get("cg_box_width")
                       and b.get("cg_box_height"))]
        if bad:
            problems.append(f"装箱缺尺寸/重量: {bad[:3]}")

    head = detail.get("head_logistics_list") or {}
    est = head.get("estimate_expenses_list") or {}
    actual = head.get("actual_expenses_list") or {}
    if not (detail.get("logistics_provider_name")
            and detail.get("logistics_channel_name")):
        problems.append("物流商/渠道为空")
    if not est.get("logistics_fee"):
        problems.append("物流费用(预估)未填")
    if not actual.get("logistics_fee"):
        problems.append("物流费用(实际)未回填")
    return problems


def ready_shipment_nos(sns: list[str]) -> tuple[list[str], list[str], str | None]:
    """实时核对:返回 (可发单号, 跳过说明, 错误串)。

    可发 = status=0 且发货商品/辅料/装箱/物流四项齐全。"""
    from concurrent.futures import ThreadPoolExecutor
    ready, skipped = [], []
    with ThreadPoolExecutor(max_workers=min(4, len(sns) or 1)) as pool:
        results = list(pool.map(_read_sn, sns))
    for sn, detail, err in results:
        if err:
            return [], skipped, f"{sn} 读发货单失败: {err}"
        if detail.get("status") != 0:
            skipped.append(f"{sn} 状态={detail.get('status_name') or detail.get('status')},跳过")
            continue
        problems = ship_readiness(detail)
        if problems:
            skipped.append(f"{sn} 未就绪: " + "; ".join(problems))
        else:
            ready.append(sn)
    return ready, skipped, None


def create_ready_send_order(payload: dict) -> tuple[str | None, str | None]:
    """生成待发货的发货单(异步)。返回 (request_flag, 错误串)。

    payload 见 docs/FBA/createReadySendOrder:wid|sys_wid + list[{seller_id,
    marketplace_id, shipment_id, fulfillment_network_sku, sku, num, ...}]。"""
    flag = uuid.uuid4().hex
    clean = {k: v for k, v in payload.items() if not k.startswith("_")}
    data, err = client.call(CREATE_READY, dict(clean, request_flag=flag))
    if err:
        return None, err
    if isinstance(data, dict) and data.get("request_flag"):
        flag = data["request_flag"]
    return flag, None


def wait_process_result(request_flag: str, timeout: float = 90, interval: float = 2.0):
    """轮询创建结果。返回 (行 dict | None, 是否失败, 错误串)。
    process_status: 0 处理中 / 1 成功 / 2 失败。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        data, err = client.call(SEARCH_RESULT, {"request_flag": request_flag})
        if err:
            return None, None, err
        rows = data if isinstance(data, list) else (data or {}).get("list") or []
        for row in rows:
            status = row.get("process_status")
            if status == 1:
                return row, False, None
            if status == 2:
                return row, True, row.get("process_msg") or "创建失败"
        time.sleep(interval)
    return None, None, f"{timeout:.0f}s 内未拿到结果(可能仍在处理,稍后用 request_flag 复查)"


def delete_send_orders(sns: list[str]):
    """删除待配货/待审批/待发货的发货单(已发货不能删)。"""
    if not sns:
        return None, "没有发货单号"
    return client.call(DELETE_ORDER, {"shipment_nos": sns})


def plan_shipment_sns(plan_seq: str) -> tuple[list[str] | None, str | None]:
    """实时从计划行读已关联的发货单号(mws_relate.shipment_list_sn)。

    searchProcessResult 只跟踪 createSendedOrder,不记录 createReadySendOrder,
    所以建单是否成功只能靠计划关联结果确认(2026-12-10 实测)。"""
    # 一次拉 500 行:133 条计划只发 1 个请求(默认 100 行要 2 页,每页限流 3s)
    rows, err = client.fetch_all(PLAN_PATH, {"search_field_time": "gmt_create"},
                                 page_size=500)
    if err:
        return None, err
    sns = []
    for r in rows or []:
        if r.get("seq") != plan_seq:
            continue
        for it in r.get("list") or []:
            for rel in it.get("mws_relate") or []:
                sn = rel.get("shipment_list_sn")
                if sn and sn not in sns:
                    sns.append(sn)
    return sns, None


def wait_plan_order(plan_seq: str, timeout: float = 24, interval: float = 1.5):
    """建单后轮询计划关联,返回 (单号列表 | None, 错误串)。[] 表示超时未关联。

    单页 500 行后每次轮询只剩 1 个请求;单子通常几秒内关联,超时不用 60s。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        sns, err = plan_shipment_sns(plan_seq)
        if err:
            return None, err
        if sns:
            return sns, None
        time.sleep(interval)
    return [], None


def send_goods(shipment_nos: list[str]):
    """发货并扣减发货仓库存。"""
    if not shipment_nos:
        return None, "没有发货单号"
    return client.call(SEND_GOODS, {"shipment_nos": shipment_nos})


def verify_shipped(sns: list[str], tries: int = 3, gap: float = 2.0) -> tuple[dict, list[str]]:
    """发货后回读状态:返回 ({sn: 状态名}, 仍未变成已发货的单号)。"""
    from concurrent.futures import ThreadPoolExecutor

    def check(sn: str):
        status = 0
        name = ""
        for attempt in range(tries):
            detail, err = client.call(DETAIL, {"shipment_sn": sn})
            if err:
                return sn, f"回读失败:{err}", None
            status = detail.get("status")
            name = detail.get("status_name") or str(status)
            if status != 0:
                return sn, name, status
            if attempt < tries - 1:
                time.sleep(gap)
        return sn, name, status

    with ThreadPoolExecutor(max_workers=min(4, len(sns) or 1)) as pool:
        results = list(pool.map(check, sns))
    state = {sn: name for sn, name, _ in results}
    pending = [sn for sn, _, status in results if status == 0]
    return state, pending


def had_rebuild(plan_seq: str) -> bool:
    """该批次跑过「刷仓库/重建」:计划关联的旧 FBA 可能没跟上,以 STA/分仓为准。"""
    from pathlib import Path
    from django.conf import settings
    return (Path(settings.BASE_DIR) / "data" / "rebuild_logs" / f"{plan_seq}.json").exists()


def _box_entries(boxes, by_msku, seller, fba):
    """物理箱 → box_list 条目(按箱规+箱内内容合并)。

    box_num 的口径是「同规格箱数」而不是箱序号:之前传 1,2,3,4 被领星当成
    1+2+3+4=10 箱,装箱总数/计费重/物流费全跟着错。合并后箱数=物理箱数。
    返回 (entries, 箱内商品总数, 错误串)。"""
    groups, order, total = {}, [], 0
    for b in boxes:
        skus = []
        for p in b.get("products") or []:
            item = by_msku.get(p.get("msku"))
            if not item or not item.fnsku:
                return None, 0, (f"箱子 {b.get('box_id')} 的 MSKU {p.get('msku')} "
                                 "对不上计划行")
            q = int(p.get("quantity") or 0)
            total += q
            skus.append({
                "seller_id": seller.seller_id,
                "marketplace_id": seller.marketplace_id,
                "shipment_id": fba,
                "fulfillment_network_sku": item.fnsku,
                "quantity_in_case": q,
                "sku": item.sku,
            })
        dims = [b.get("length"), b.get("width"), b.get("height"), b.get("weight")]
        if not skus or any(v in (None, "") for v in dims):
            return None, total, f"箱子 {b.get('box_id') or '?'} 缺 SKU 或尺寸/重量"
        if str(b.get("weight_unit") or "KG").upper() != "KG":
            return None, total, f"箱子 {b.get('box_id')} 重量单位不是 KG"
        key = (tuple(float(v) for v in dims),
               tuple(sorted((s["fulfillment_network_sku"], s["quantity_in_case"])
                            for s in skus)))
        g = groups.get(key)
        if g is None:
            g = {"box_num": 0,
                 "cg_box_length": float(dims[0]), "cg_box_width": float(dims[1]),
                 "cg_box_height": float(dims[2]), "cg_box_weight": float(dims[3]),
                 "box_skus": skus}
            groups[key] = g
            order.append(g)
        g["box_num"] += 1
    for g in order:
        g["box_num"] = str(g["box_num"])
    return order, total, None


def _fee_block(plan_seq: str, items, box_list: list[dict]):
    """新版本费用/轨迹:算计费重、取渠道分档价,填预估物流费。返回 (dict, err)。"""
    from .models import Channel, Seller
    from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS
    from .management.commands.estimate_fees import (
        chargeable_kg, min_box_kg, pick_rate,
    )

    cid = items[0].logistics_channel_id
    chan = Channel.objects.filter(lingxing_id=cid).first() if cid else None
    if not chan:
        chan = Channel.objects.filter(channel_name=items[0].logistics_name).first()
    if not chan:
        return None, (f"本地渠道表找不到 {items[0].logistics_name},"
                      "先 sync_master --only channels")
    seller = Seller.objects.filter(sid=items[0].sid).first()
    country = COUNTRY_TOKENS.get((seller.country or "").strip(), "") if seller else ""
    boxes = []
    for b in box_list:
        n = max(1, int(b.get("box_num") or 1))  # box_num=同规格箱数
        boxes.extend([{"weight": b["cg_box_weight"], "length": b["cg_box_length"],
                       "width": b["cg_box_width"], "height": b["cg_box_height"]}] * n)
    kg = chargeable_kg(boxes, min_box_kg(chan.provider_name or "",
                                         chan.channel_name or "", country))
    rate = pick_rate((chan.raw_json or {}).get("freight") or [], country, kg)
    if not rate:
        return None, (f"渠道「{chan.channel_name}」没有 {country or '?'} 分档价,"
                      "无法录物流费用;先补报价再建单")
    fee = round(kg * rate, 2)
    return {
        "tracking_list": [],
        "estimate_expenses_list": {
            "chargeable_weight": f"{kg:.2f}",
            "price": f"{rate:.2f}", "price_currency": "CNY",
            "logistics_fee": f"{fee:.2f}", "logistics_fee_currency": "CNY",
            "other_fee_arr": [],
        },
    }, None


def _external_spec(plan_seq: str, items, plan_fbas: set[str]):
    """亚马逊后台自行建的货件(无 STA):按计划关联 FBA + listShipmentBoxes 生成清单。"""
    from . import track_ops
    from .models import Seller

    seller = Seller.objects.filter(sid=items[0].sid).first()
    if not seller or not seller.seller_id or not seller.marketplace_id:
        return None, (f"店铺 sid={items[0].sid} 在本地 Seller 表缺 seller_id/marketplace_id —— "
                      "先 sync_master --only sellers")
    by_msku = {it.msku: it for it in items}
    sources: dict[str, dict[str, int]] = {}
    for it in items:
        for rel in (it.raw_json or {}).get("mws_relate") or []:
            fba = rel.get("shipment_mws_sn") or ""
            if fba not in plan_fbas:
                continue
            qty = int(rel.get("shipment_mws_quantity")
                      or rel.get("shipment_plan_quantity") or it.quantity or 0)
            bucket = sources.setdefault(fba, {})
            bucket[it.msku] = bucket.get(it.msku, 0) + qty
    rows, box_list = [], []
    for fba in sorted(plan_fbas):
        need = sources.get(fba) or {}
        if not need:
            return None, f"{fba} 在计划行里没有关联数量,不能建发货单"
        for msku, qty in need.items():
            item = by_msku.get(msku)
            if not item or not item.fnsku:
                return None, f"{fba} 的 MSKU {msku} 对不上计划行或缺 FNSKU"
            rows.append({
                "seller_id": seller.seller_id,
                "marketplace_id": seller.marketplace_id,
                "shipment_id": fba,
                "fulfillment_network_sku": item.fnsku,
                "sku": item.sku,
                "num": int(qty),
            })
        boxes, berr = track_ops.fetch_boxes(items[0].sid, fba)
        if berr:
            return None, f"读箱子失败 {fba}: {berr}"
        if not boxes:
            return None, f"{fba} 没有箱子,不能建发货单"
        entries, box_qty, berr2 = _box_entries(boxes, by_msku, seller, fba)
        if berr2:
            return None, berr2
        box_list.extend(entries)
        if box_qty != sum(need.values()):
            return None, (f"{fba} 箱子合计 {box_qty} ≠ 计划关联 {sum(need.values())},"
                          "先核对")
    head, herr = _fee_block(plan_seq, items, box_list)
    if herr:
        return None, herr
    first = items[0]
    return {
        "_external": True, "_plan": plan_seq,
        "sys_wid": first.wid,
        "logistics_channel_id": int(first.logistics_channel_id)
        if str(first.logistics_channel_id).isdigit() else None,
        "box_type": "MULTIPLE" if any(len(b["box_skus"]) > 1 for b in box_list) else "SINGLE",
        "head_fee_type": 0, "tax_fee_type": 0,
        "is_points_behind": 0, "points_behind_coeffient": 0,
        "list": rows, "box_list": box_list, "logistics_list_type": 1,
        "head_logistics_list": head,
    }, None


def prepare_spec(plan_seq: str):
    """按 已确认分仓方案 + STA 详情 自动生成 createReadySendOrder 的 spec。
    返回 (payload, 错误串)。payload 是可直接交给 sp_create 的 JSON。"""
    from . import packing_ops, placement_ops, sta_ops
    from .models import PlanItem, Seller

    items = list(PlanItem.objects.filter(plan__seq=plan_seq))
    if not items:
        return None, f"本地没有批次 {plan_seq} 的行,先 sync_master --only plans"
    if any(it.is_relate_list for it in items):
        return None, "计划已关联发货单(is_relate_list),先核对已有单,别重复建"
    plan_fbas = set()
    for it in items:
        for rel in (it.raw_json or {}).get("mws_relate") or []:
            code = rel.get("shipment_mws_sn") or ""
            if code:
                plan_fbas.add(code)

    link, err = packing_ops.sta_link(plan_seq)
    detail = None
    if not err:
        detail, derr = sta_ops.fetch_detail(link["sid"], link["inbound_plan_id"])
        if derr or str((detail or {}).get("status") or "").upper() == "VOIDED":
            detail = None
    if detail is None:
        # 无有效 STA:亚马逊后台自己建的货件,按计划关联 FBA 出清单
        if plan_fbas:
            return _external_spec(plan_seq, items, plan_fbas)
        return None, (err or "没有有效 STA,计划也没有关联 FBA(外部建单需先有货件号)")
    view, err = placement_ops.placement_options(plan_seq)
    if err:
        return None, err
    accepted = [o for o in view["options"] if is_accepted(o["status"])]
    if not accepted:
        return None, "分仓还没确认,不能生成发货单"
    if len(accepted) > 1:
        return None, (f"有 {len(accepted)} 个已确认分仓方案,不能自动选;"
                      "先在领星核对/清理只留一个")
    fba_by_shid = {s.get("shipmentId"): s.get("shipmentConfirmationId")
                   for s in (detail or {}).get("shipmentList") or []}

    seller = Seller.objects.filter(sid=link["sid"]).first()
    if not seller or not seller.seller_id or not seller.marketplace_id:
        return None, (f"店铺 sid={link['sid']} 在本地 Seller 表缺 seller_id/marketplace_id —— "
                      "先 sync_master --only sellers")
    sta_fbas = {v for v in fba_by_shid.values() if v}
    if plan_fbas and sta_fbas and plan_fbas != sta_fbas and not had_rebuild(plan_seq):
        return None, (f"计划/STA 货件号不一致: 计划={sorted(plan_fbas)} "
                      f"STA={sorted(sta_fbas)};先核对/重新同步再建单"
                      "(刷过仓库的批次以 STA 为准)")
    from . import track_ops

    by_msku = {it.msku: it for it in items}
    rows = []
    box_list = []
    for s in accepted[0]["shipments"]:
        fba = fba_by_shid.get(s["shipment_id"])
        if not fba:
            return None, f"货件 {s['shipment_id'][:10]}… 在 STA 详情里没有 FBA 号"
        item_qty = 0
        for it in s.get("items_raw") or []:
            plan_item = by_msku.get(it["msku"])
            if not plan_item:
                return None, (f"异常:货件明细 MSKU {it['msku']} 在计划行里找不到"
                              "(计划可能换过物流商/待重建,需人工核对)")
            if not plan_item.fnsku:
                return None, f"计划行 {it['msku']} 缺 FNSKU,不能生成发货单"
            item_qty += int(it["quantity"])
            rows.append({
                "seller_id": seller.seller_id,
                "marketplace_id": seller.marketplace_id,
                "shipment_id": fba,
                "fulfillment_network_sku": plan_item.fnsku,
                "sku": plan_item.sku,
                "num": int(it["quantity"]),
            })
        boxes, berr = track_ops.fetch_boxes(link["sid"], fba)
        if berr:
            return None, f"读箱子失败 {fba}: {berr}"
        if not boxes:
            return None, f"{fba} 没有箱子(货件未装箱?),不能建发货单"
        entries, box_qty, berr2 = _box_entries(boxes, by_msku, seller, fba)
        if berr2:
            return None, berr2
        box_list.extend(entries)
        if box_qty != item_qty:
            return None, (f"{fba} 箱子合计 {box_qty} ≠ 货件明细 {item_qty},先核对装箱")
    if not rows:
        return None, "已确认方案里没有任何货件明细"
    head, herr = _fee_block(plan_seq, items, box_list)
    if herr:
        return None, herr
    first = items[0]
    return {
        "sys_wid": first.wid,
        "logistics_channel_id": int(first.logistics_channel_id)
        if str(first.logistics_channel_id).isdigit() else None,
        "box_type": "MULTIPLE" if any(len(b["box_skus"]) > 1 for b in box_list) else "SINGLE",
        "head_fee_type": 0, "tax_fee_type": 0,
        "is_points_behind": 0, "points_behind_coeffient": 0,
        "list": rows,
        "box_list": box_list,
        "logistics_list_type": 1,
        "head_logistics_list": head,
    }, None


def require_confirm(confirm: str, expected: set[str]) -> str | None:
    """确认闸:--confirm 必须把待操作单号**全部**原样列出(逗号分隔),集合全等才放行。"""
    exp = {str(x).strip() for x in expected if str(x).strip()}
    got = {s.strip() for s in str(confirm or "").split(",") if s.strip()}
    if not got:
        return "确认闸: 必须传 --confirm <单号,原样列全>"
    if got != exp:
        return f"确认闸不匹配: 需原样列全 {sorted(exp)},收到 {sorted(got)}"
    return None


def _stock_rows(sku: str, wid=None):
    qs = InventoryStock.objects.filter(sku=sku)
    if wid:
        qs = qs.filter(wid=wid)
    rows = list(qs)
    return (sum(r.valid for r in rows), sum(r.locked for r in rows))


def aux_demands(items: list[dict]) -> dict[str, int]:
    """按领星辅料关联算需求:每 sku_qty 件商品用 qty 个辅料。

    例:外箱关联 205 件/个,640 件 → ceil(640/205)=4 个;说明书 1 件/份 → 按件数。
    领星是按商品行向上取整(438 件/600 也只算 1 箱),不能直接用 qty×数量。"""
    import math
    from jiansu_logistics.products.models import Aux
    skus = {it["sku"] for it in items}
    per: dict[str, list[tuple[str, float, int]]] = {}
    for a in Aux.objects.filter(sku__in=skus):
        per.setdefault(a.sku, []).append(
            (a.aux_sku, float(a.qty or 0), max(1, int(a.sku_qty or 1))))
    need: dict[str, int] = {}
    for it in items:
        num = int(it["num"])
        for aux_sku, qty, sku_qty in per.get(it["sku"], []):
            use = math.ceil(num * qty / sku_qty) if qty else 0
            need[aux_sku] = need.get(aux_sku, 0) + max(0, use)
    return need


def aux_stock_audit(items: list[dict], wid=None) -> tuple[list[dict], list[str]]:
    """辅料库存预检:缺辅料同样会卡配货/发货,口径与商品一致(可用+锁定)。

    不在任何仓库库存表里的辅料 = 未纳入库存管理,只提示不拦。"""
    need = aux_demands(items)
    gaps, notes = [], []
    if not need:
        return gaps, notes
    tracked = set(InventoryStock.objects.filter(
        sku__in=list(need)).values_list("sku", flat=True).distinct())
    for aux_sku, qty in need.items():
        if aux_sku not in tracked:
            notes.append(f"辅料 {aux_sku} 不在领星库存表里,跳过核对")
            continue
        valid, locked = _stock_rows(aux_sku, wid)
        physical = valid + locked
        if physical < qty:
            gaps.append({"sku": aux_sku, "kind": "aux", "need": qty,
                         "available": valid, "locked": locked,
                         "gap": qty - physical})
        elif valid < qty:
            notes.append(f"辅料 {aux_sku}: 可用 {valid},锁定 {locked},"
                         f"合计 {physical} 够 {qty}(锁定部分需确认是本批预留)")
    return gaps, notes


def stock_audit(items: list[dict], wid=None) -> tuple[list[dict], list[str]]:
    """库存预检:返回 (真缺口, 锁定提示)。商品 + 辅料都查。

    物理在库 = 可用 + 锁定(被采购/其他单据预留)。锁定能补足缺口时不算缺货,
    但会给提示,让运营确认锁定是不是本批预留。宽(qc)不计。
    按发货仓过滤(别仓库存不能顶账);wid 不传才汇总全仓。"""
    wanted: dict[str, int] = {}
    for it in items:
        wanted[it["sku"]] = wanted.get(it["sku"], 0) + int(it["num"])
    gaps, notes = [], []
    for sku, need in wanted.items():
        valid, locked = _stock_rows(sku, wid)
        physical = valid + locked
        if physical < need:
            gaps.append({"sku": sku, "need": need, "available": valid,
                         "locked": locked, "gap": need - physical})
        elif valid < need:
            notes.append(f"{sku}: 可用 {valid},锁定 {locked},合计 {physical} 够 {need}"
                         "(锁定部分需确认是本批预留)")
    aux_gaps, aux_notes = aux_stock_audit(items, wid=wid)
    return gaps + aux_gaps, notes + aux_notes


def stock_precheck(items: list[dict], wid=None) -> list[dict]:
    """返回真缺口列表;锁定补足的只算提示,见 stock_audit。"""
    return stock_audit(items, wid=wid)[0]
