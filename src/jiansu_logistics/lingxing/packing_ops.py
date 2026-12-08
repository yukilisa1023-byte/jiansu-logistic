"""第②步 装箱:读回 STA 当前箱、校验、写入,并按发货计划归档。

移植自 meayll-kol/influencers/packing.py + console.packing_save(已生产验证)。
规则(用户定):
- 只用一个包装组(packingGroupId 取第一个),不合并多组
- SKU 装箱总量必须 == 计划量;出现计划外 SKU 直接拒
- 尺寸/重量必须为正数(长宽高 cm、重量 kg)
- 写入走 setLocalPackingInformation(领星装箱页同款)
归档:data/packing/<批次号>.json,原子写,坏档挪 .bad。
"""
import json
import math
import re
from datetime import date
from pathlib import Path

from django.conf import settings

from . import client
from .models import PlanItem

GROUP_LIST = "/amzStaServer/openapi/inbound-packing/listPackingGroupItems"
BOX_QUERY = "/amzStaServer/openapi/inbound-plan/listInboundPlanGroupPacking"
PACK_SAVE = "/amzStaServer/openapi/inbound-packing/setLocalPackingInformation"
# 提交到货件层(刷仓回填/分仓前真正落箱用;只存 local 会导致配送时货件箱数据为空)
PACK_SUBMIT = "/amzStaServer/openapi/inbound-packing/setPackingInformation"

PACK_DIR = Path(settings.BASE_DIR) / "data" / "packing"


def box_sku_qty(box: dict, prod: dict) -> int:
    """箱里某 SKU 的件数。quantityInBox 缺失时仅单 SKU 箱回退整箱数。"""
    q = prod.get("quantityInBox")
    if q:
        return q
    return (box.get("total") or 0) if len(box.get("productList") or []) == 1 else 0


def sta_link(plan_seq: str):
    """发货计划 → {sid, inbound_plan_id}。

    规则(用户 2026-11-30 定):一张发货计划 = 一个国家 + 一个目标仓,只能有一个 STA。
    计划行自带的 sta_inbound_plan_id 是按行的,直接用它;发现多值 = 计划混批,
    拒绝并让运营按规则拆批次 —— 不猜哪个才是对的。
    (web 端建的 STA 默认名是 "STA (11/27/2026 …)",planName 前缀匹配不可靠,已弃)"""
    items = list(PlanItem.objects.filter(plan__seq=plan_seq))
    if not items:
        return None, f"本地没有批次 {plan_seq} 的行,先 sync_master --only plans"
    sid = next((it.sid for it in items if it.sid), None)
    ids = {it.sta_inbound_plan_id for it in items if it.sta_inbound_plan_id}
    if not ids:
        # 旧数据:字段没回写,但计划行 raw_json.mws_relate 里有 STA id
        for it in items:
            for rel in (it.raw_json or {}).get("mws_relate") or []:
                pid = rel.get("sta_inbound_plan_id")
                if pid:
                    ids.add(str(pid))
    if not ids:
        return None, (f"批次 {plan_seq} 还没建 STA(本地没有 sta_inbound_plan_id),"
                      "先建 STA 或跑 sync_master --only plans")
    if len(ids) > 1:
        nations = {}
        for it in items:
            if it.sta_inbound_plan_id:
                nations.setdefault(it.sta_inbound_plan_id, set()).add(it.nation or "?")
        detail = "; ".join(f"{k[:12]}… 国家={sorted(v)}" for k, v in nations.items())
        return None, (f"批次 {plan_seq} 混了 {len(ids)} 个 STA 批次({detail})。\n"
                      "规则:一张计划 = 一个国家 + 一个目标仓。让运营按国家/仓拆批次,别硬装箱")
    return {"sid": sid, "inbound_plan_id": ids.pop()}, None


def sta_link_for_fba(batch_seq: str, fba: str):
    """批次内按 FBA 找它自己的 R 计划/STA,不要求整个批次只有一个 STA。"""
    items = list(PlanItem.objects.filter(plan__seq=batch_seq))
    if not items:
        return None, f"本地没有批次 {batch_seq} 的行,先 sync_master --only plans"
    hit = next((it for it in items if fba in str(it.raw_json or "")), None)
    if not hit:
        return None, f"批次 {batch_seq} 里没有 FBA {fba} 的计划行"
    ids = set()
    if hit.sta_inbound_plan_id:
        ids.add(hit.sta_inbound_plan_id)
    for rel in (hit.raw_json or {}).get("mws_relate") or []:
        if rel.get("shipment_mws_sn") == fba and rel.get("sta_inbound_plan_id"):
            ids.add(str(rel["sta_inbound_plan_id"]))
    if not ids:
        return None, f"{fba} 没有 STA id,先建 STA 或 sync_master"
    if len(ids) > 1:
        return None, f"{fba} 对应多个 STA {sorted(ids)},人工确认"
    return {"sid": hit.sid, "inbound_plan_id": ids.pop()}, None


def capture(sid: int, inbound_plan_id: str):
    """读 STA 当前装箱 → {"packageGroupings": [...], "skus": [...]}。
    skus 带 labelOwner/prepOwner(提交箱子时要原样带回)。"""
    grp, err = client.call(GROUP_LIST, {"sid": sid, "inboundPlanId": inbound_plan_id})
    if err:
        return None, f"读包装组失败: {err}"
    groups = (grp or {}).get("packingGroupList") or []
    if not groups:
        return None, "该 STA 任务还没有包装组"
    gids = [g.get("packingGroupId") for g in groups if g.get("packingGroupId")]
    # 坑(2026-12-07 实测):领星要 packingGroupIdList 传字符串,传数组报
    # 「包装组id与任务编号不匹配」;字符串传的是第一个(规则只用一个包装组)
    packs, err = client.call(BOX_QUERY, {
        "sid": sid, "inboundPlanId": inbound_plan_id, "packingGroupIdList": (gids[0] if gids else ""),
    })
    if err:
        packs, err = client.call(BOX_QUERY, {
            "sid": sid, "inboundPlanId": inbound_plan_id, "packingGroupIdList": gids,
        })
    if err:
        return None, f"读装箱信息失败: {err}"
    by_gid = {g.get("packingGroupId"): g.get("shipmentPackingList") or []
              for g in (packs or {}).get("packingGroupList") or []}
    skus = []
    out = []
    for g in groups:
        gid = g.get("packingGroupId")
        for x in g.get("packingGroupItemList") or []:
            skus.append({"msku": x.get("msku"), "fnsku": x.get("fnsku") or "",
                         "product_name": x.get("productName") or "",
                         "quantity": x.get("quantity"),
                         "labelOwner": x.get("labelOwner") or "SELLER",
                         "prepOwner": x.get("prepOwner") or "SELLER"})
        boxes = [{
            "boxName": b.get("boxName") or f"localBoxId={b.get('localBoxId')}",
            "dimensions": {"length": b.get("length"), "width": b.get("width"),
                           "height": b.get("height"), "unitOfMeasurement": "CM"},
            "weight": {"value": b.get("weight"), "unit": b.get("weightUnit") or "KG"},
            "items": [{"msku": x.get("msku"), "quantity": box_sku_qty(b, x)}
                      for x in b.get("productList") or [] if x.get("msku")],
        } for b in by_gid.get(gid, [])]
        out.append({"packingGroupId": gid, "boxes": boxes})
    # fnsku/品名:组接口常给空,用本地 PlanItem(发货计划明细)兜底
    plan_rows = PlanItem.objects.filter(sta_inbound_plan_id=str(inbound_plan_id))
    meta = {}
    for r in plan_rows:
        if r.msku:
            meta[r.msku] = (r.fnsku or "", r.product_name or "")
    for sk in skus:
        f, name = meta.get(sk["msku"], ("", ""))
        sk["fnsku"] = sk["fnsku"] or f
        sk["product_name"] = sk["product_name"] or name

    return {"packageGroupings": out, "skus": skus}, None


def build_boxes(boxes: list[dict], plan_qty: dict[str, int],
                owners: dict[str, tuple[str, str]]) -> tuple[list[dict] | None, str | None]:
    """校验 + 转提交载荷。纯函数。规则见模块头。"""
    got: dict[str, int] = {}
    payload = []
    for i, b in enumerate(boxes, 1):
        items = []
        for it in b.get("items") or []:
            msku = (it.get("msku") or "").strip()
            qty = it.get("quantity")
            if not msku or not qty:
                continue
            if msku not in plan_qty:
                return None, f"箱{i} 出现计划外的 SKU: {msku}"
            qty = int(qty)
            if qty <= 0:
                continue
            got[msku] = got.get(msku, 0) + qty
            lo, po = owners.get(msku, ("SELLER", "SELLER"))
            items.append({"msku": msku, "quantity": qty, "labelOwner": lo, "prepOwner": po})
        if not items:
            return None, f"箱{i} 没有商品"
        dims = b.get("dimensions") or {}
        wgt = b.get("weight") or {}
        try:
            L, W, H = (float(dims.get(k)) for k in ("length", "width", "height"))
            WG = float(wgt.get("value"))
        except (TypeError, ValueError):
            return None, f"箱{i} 尺寸/重量没填全或不是数字(长宽高cm+重量kg 都要数值)"
        if min(L, W, H, WG) <= 0:
            return None, f"箱{i} 尺寸/重量必须为正数"
        payload.append({
            "dimensions": {"length": f"{L:g}", "width": f"{W:g}", "height": f"{H:g}",
                           "unitOfMeasurement": "CM"},
            "weight": {"value": f"{WG:g}", "unit": "KG"},
            "items": items,
        })
    bad = {m: (got.get(m, 0), q) for m, q in plan_qty.items() if got.get(m, 0) != q}
    if bad:
        return None, "装箱总量跟计划对不上: " + ", ".join(
            f"{m} 已装{g}/计划{q}" for m, (g, q) in bad.items())
    return payload, None


def archive_path(plan_seq: str) -> Path:
    safe = re.sub(r'[\\/:*?"<>|\s]+', "", plan_seq)
    return PACK_DIR / f"{safe}.json"


def save_archive(plan_seq: str, sid: int, inbound_plan_id: str, boxes: list[dict],
                 note: str = "") -> Path:
    PACK_DIR.mkdir(parents=True, exist_ok=True)
    p = archive_path(plan_seq)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({
        "plan_seq": plan_seq, "sid": sid, "source_inbound_plan_id": inbound_plan_id,
        "note": note, "saved_at": str(date.today()),
        "boxes": boxes,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return p


def load_archive(plan_seq: str) -> dict | None:
    p = archive_path(plan_seq)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        bad = p.with_name(p.name + ".bad")
        p.replace(bad)
        print(f"!! 装箱档案坏了,已挪到 {bad.name} —— 重新读一次再保存")
        return None


def factory_boxes(plan_seq: str) -> tuple[list[dict] | None, str | None]:
    """按原厂包装生成箱数据:每箱数量取计划行,箱规取商品库。

    计划行 quantity_in_case/box_num 是原厂包装口径;箱规缺失直接报错,不猜。
    """
    from .models import Product

    items = list(PlanItem.objects.filter(plan__seq=plan_seq))
    if not items:
        return None, "本地没有该计划的行,先同步计划"
    boxes, missing = [], []
    for it in items:
        prods = list(Product.objects.filter(sku=it.sku))
        if len(prods) > 1:
            missing.append(f"{it.msku}(同 SKU 多条产品档案,先认款)")
            continue
        p = prods[0] if prods else None
        if not p or not (p.box_l and p.box_w and p.box_h and p.box_weight):
            missing.append(f"{it.msku}(缺箱规)")
            continue
        qty = int(it.quantity or 0)
        per = int(it.quantity_in_case or 0) or int(p.box_pcs or 0)
        if qty <= 0 or per <= 0:
            missing.append(f"{it.msku}(缺每箱数量)")
            continue
        expected = math.ceil(qty / per)
        if it.box_num and int(it.box_num) != expected:
            missing.append(f"{it.msku}(计划箱数 {it.box_num} 与每箱 {per} 件算出的 "
                           f"{expected} 箱不一致,先人工确认)")
            continue
        nb = expected
        remaining = qty
        for _ in range(nb):
            take = min(per, remaining)
            if take <= 0:
                break
            boxes.append({
                "dimensions": {"length": p.box_l, "width": p.box_w,
                               "height": p.box_h},
                "weight": {"value": p.box_weight},
                "items": [{"msku": it.msku, "quantity": take}],
            })
            remaining -= take
        if remaining > 0:
            missing.append(f"{it.msku}(计划量与箱数不一致)")
    if missing:
        return None, "原厂包装数据不全: " + "、".join(missing)
    return boxes, None


def save_packing(plan_seq: str, boxes: list[dict]):
    """校验并写入领星:先存 local,再提交货件层(setPackingInformation),成功后归档。

    只存 local 时,分仓确认后货件箱数据可能为空,配送会报「装箱数据为空」。
    """
    link, err = sta_link(plan_seq)
    if err:
        return None, err
    cur, err = capture(link["sid"], link["inbound_plan_id"])
    if err:
        return None, err
    groups = cur["packageGroupings"]
    if len(groups) != 1:
        return None, f"该任务有 {len(groups)} 个包装组 —— 本流程只支持 1 个,人工看"
    plan_qty = {s["msku"]: s["quantity"] for s in cur["skus"] if s["msku"]}
    owners = {s["msku"]: (s["labelOwner"], s["prepOwner"])
              for s in cur["skus"] if s["msku"]}
    payload, err = build_boxes(boxes, plan_qty, owners)
    if err:
        return None, err
    data, err = client.call(PACK_SAVE, {
        "sid": link["sid"], "inboundPlanId": link["inbound_plan_id"],
        "packingGroupId": groups[0]["packingGroupId"], "boxes": payload,
    })
    if err:
        return None, err
    # 先落归档,货件层提交失败时至少箱子数据不丢
    path = save_archive(plan_seq, link["sid"], link["inbound_plan_id"], payload,
                        note="packing_local_saved")
    sub_data, serr = client.call(PACK_SUBMIT, {
        "sid": link["sid"], "inboundPlanId": link["inbound_plan_id"],
        "packageGroupings": [{"packingGroupId": groups[0]["packingGroupId"],
                              "boxes": payload}],
    })
    if serr:
        return None, (f"本地装箱已保存并归档({path.name}),但提交货件装箱失败: {serr}")
    path = save_archive(plan_seq, link["sid"], link["inbound_plan_id"], payload,
                        note="packing_save+submit")
    return {"data": sub_data or data, "archive": str(path)}, None
