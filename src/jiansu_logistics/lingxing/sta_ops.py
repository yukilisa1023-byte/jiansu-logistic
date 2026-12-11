"""第①步:发货计划 → 分批提案 → 建 STA 货件。

移植自 meayll-kol/influencers/sta_flow.py(已生产验证),改为读本地 PlanItem。
规则(用户定):
- 分批键 = 目的地国家 + 物流渠道;一批内店铺必须一致,不一致不出提案
- 绑定发货计划用行自己的 order_sn(R 号),不是批次号 RP
- 发货地址按店铺 sid 取地址簿:0 条报错;1 条自动;多条取第一条并记 note
- 建 STA 是异步任务:taskId → task-plan/operate 轮询,taskStatus success 拿 inboundPlanId
- SKU 不支持 SELLER 预处理时,领星报错里带合法选项,逐 SKU 覆写重试一次
"""
import hashlib
import json
import time
from pathlib import Path

from django.conf import settings

from . import client
from .models import PlanItem

CREATE_PATH = "/amzStaServer/openapi/inbound-plan/createInboundPlan"
PREP_PATH = "/amzStaServer/openapi/inbound-packing/getPrepDetails"
WAIT_PATH = "/amzStaServer/openapi/task-plan/operate"
ADDRESS_PATH = "/erp/sc/routing/fba/shipment/shipFromAddressList"

PENDING_DIR = Path(settings.BASE_DIR) / "data" / "sta_pending"
# 这些错误代表「建单请求可能已到达领星」,标记不能删,重跑必须先回查
_UNCERTAIN = ("不自动重试", "请求可能已到达", "限流", "轮询超时", "状态未知")

ADDR_MAP = {
    "addressLine1": "street_detail1", "addressLine2": "street_detail2",
    "city": "city", "companyName": "company_name", "countryCode": "country_code",
    "email": "email", "phoneNumber": "phone", "postalCode": "zip_code",
    "shipperName": "sender_name", "stateOrProvinceCode": "province",
}
ADDR_REQUIRED = ("addressLine1", "city", "countryCode", "phoneNumber",
                 "postalCode", "shipperName", "stateOrProvinceCode")


def clean_items() -> list[PlanItem]:
    """待建 STA 的干净行:未挂 STA、未关联 FBA、未生成发货单。"""
    return list(PlanItem.objects.filter(
        sta_inbound_plan_id="", is_relate_mws=False, is_relate_list=False,
    ).select_related("plan"))


def propose_batches(items: list[PlanItem]) -> list[dict]:
    """按 (国家, 渠道) 分组。返回批次 dict 列表;跨店铺批次带 error,不出提案文件。"""
    groups: dict[tuple, list[PlanItem]] = {}
    for it in items:
        key = (it.nation or "?", it.logistics_channel_id or it.method_name or "?")
        groups.setdefault(key, []).append(it)
    batches = []
    for (nation, channel_id), rows in groups.items():
        sids = sorted({r.sid for r in rows if r.sid is not None})
        batches.append({
            "batch_key": f"{nation}-{rows[0].logistics_name or rows[0].method_name}",
            "nation": nation,
            "channel_id": channel_id,
            "channel_name": rows[0].logistics_name or rows[0].method_name or "",
            "sids": sids,
            "error": (f"批次内店铺不一致 {sids} —— 国家+渠道相同还不该跨店,人工看"
                      if len(sids) > 1 else None),
            "lines": rows,
        })
    return batches


def batch_to_payload(batch: dict) -> dict:
    """批次 → 可核查、可提交的 JSON。_meta 仅供人工核对,提交前剥离。"""
    if batch.get("error"):
        raise ValueError(batch["error"])
    sid = batch["sids"][0]
    seq = next((r.plan.seq for r in batch["lines"]), "")
    return {
        "batch_key": batch["batch_key"],
        "sid": sid,
        # 领星 createInboundPlan 的 name 限制 ≤40 字符;seq 在前保唯一可查
        "plan_name": f"{seq}-{batch['nation']}-{batch['channel_name']}"[:40],
        "items": [
            {"msku": r.msku, "quantity": r.quantity,
             "labelOwner": "SELLER", "prepOwner": "SELLER",
             # 业务口径(2026-12-07 用户定):预处理分类 = 无需预处理;
             # create_sta 里会用 getPrepDetails 的权威值覆盖
             "prepCategory": "NONE", "prepTypes": ["ITEM_NO_PREP"],
             "order_sn": r.order_sn or ""}
            for r in batch["lines"]
        ],
        # 建 STA 成功后用它回写本地行的 sta_inbound_plan_id(不再靠 planName 猜)
        "_isp_ids": [r.isp_id for r in batch["lines"]],
        "_meta": [f"{r.plan.seq} isp={r.isp_id} sku={r.sku} 数量{r.quantity}"
                  for r in batch["lines"]],
    }


def ship_from_address(sid: int) -> tuple[dict | None, str | None]:
    """按店铺 sid 取发货地址;多条取第一条并在 _note 里记下其余。"""
    data, err = client.call(ADDRESS_PATH, {"sid": [int(sid)], "offset": 0, "length": 50})
    if err:
        return None, err
    rows = data if isinstance(data, list) else (data or {}).get("list") or []
    if not rows:
        return None, f"店铺 sid={sid} 在领星地址簿没有发货地址 —— 先补一条,别继续"
    r = rows[0]
    addr = {k: (r.get(v) or "") for k, v in ADDR_MAP.items()}
    addr["_id"] = r.get("id")
    addr["_alias"] = r.get("alias_name")
    if len(rows) > 1:
        names = ", ".join(str(x.get("alias_name") or x.get("id")) for x in rows[1:])
        addr["_note"] = f"店铺有 {len(rows)} 条地址,自动取第一条[{r.get('alias_name')}],其余未用: {names}"
    return addr, None


DETAIL_PATH = "/amzStaServer/openapi/inbound-plan/detail"
TASK_PAGE = "/amzStaServer/openapi/inbound-plan/page"


TASK_UNCERTAIN = object()   # 回查失败/同名任务不唯一:调用方必须停,不能当"没有"


def find_task_by_plan_name(sid: int, plan_name: str, strict: bool = False):
    """异步建单回查:planName 必须**完全相等**,sid 必须匹配。
    有效任务唯一才返回 id;strict=True 时,接口失败/同名不唯一返回 TASK_UNCERTAIN,
    不再把「查不清」当成「不存在」直接新建。"""
    from datetime import date, timedelta
    if not plan_name:
        return None
    today = date.today()
    data, err = client.call(TASK_PAGE, {
        "page": 1, "length": 40, "dateBegin": str(today - timedelta(days=7)),
        "dateEnd": str(today), "dateType": 1})
    if err:
        return TASK_UNCERTAIN if strict else None
    recs = [t for t in (data or {}).get("records") or []
            if str(t.get("planName") or "") == plan_name]
    if not recs:
        return None
    if sid:
        recs = [t for t in recs
                if str(t.get("sid") or t.get("shopId") or t.get("shop_id") or "") == str(sid)]
    ids = set()
    for t in recs:
        st = str(t.get("status") or t.get("planStatus") or "").upper()
        pid = t.get("inboundPlanId")
        if "VOID" not in st and pid:
            ids.add(str(pid))
    if len(ids) == 1:
        return ids.pop()
    if not ids:
        # 同名任务全是已作废(如刚取消过)——等于没有,不能报「不确定」
        return None
    return TASK_UNCERTAIN if strict else None


def fetch_detail(sid: int, inbound_plan_id: str):
    """STA 任务详情(sid + inboundPlanId 都必填)。返回 (data, err)。"""
    return client.call(DETAIL_PATH, {"sid": sid, "inboundPlanId": inbound_plan_id})


def find_active_sta(plan_seq: str, sid: int, days: int = 180):
    """按自动建单的 planName 前缀找该计划当前有效 STA。

    返回 (inboundPlanId or "", err);没有有效 STA 时返回 ("", None)。
    """
    from datetime import date, timedelta
    today = date.today()
    data, err = client.call(TASK_PAGE, {
        "page": 1, "length": 100, "dateBegin": str(today - timedelta(days=days)),
        "dateEnd": str(today), "dateType": 1, "planName": plan_seq})
    if err:
        return "", err
    ids = set()
    for t in (data or {}).get("records") or []:
        name = str(t.get("planName") or "")
        st = str(t.get("status") or t.get("planStatus") or "").upper()
        op_sid = str(t.get("sid") or t.get("shopId") or t.get("shop_id") or "")
        if "VOID" in st or not t.get("inboundPlanId"):
            continue
        if not name.startswith(plan_seq + "-"):
            continue
        if sid and op_sid and op_sid != str(sid):
            continue
        ids.add(str(t["inboundPlanId"]))
    if len(ids) == 1:
        return ids.pop(), None
    if not ids:
        return "", None
    return "", f"该计划有多个有效 STA: {sorted(ids)} —— 先人工确认用哪个"


def ensure_active_sta(plan_seq: str):
    """本地 STA 指向已作废任务时,自动查活跃 STA 并回写;找不到明确报错。"""
    from .models import PlanItem
    it = PlanItem.objects.filter(plan__seq=plan_seq).first()
    if not it or not it.sta_inbound_plan_id:
        return "", "该计划还没有 STA,先建 STA"
    pids = set(PlanItem.objects.filter(plan__seq=plan_seq)
               .exclude(sta_inbound_plan_id="")
               .values_list("sta_inbound_plan_id", flat=True))
    if len(pids) > 1:
        return "", f"该计划有多个 STA {sorted(pids)},先人工拆批"
    pid = it.sta_inbound_plan_id
    detail, err = fetch_detail(it.sid, pid)
    if err:
        return "", f"读 STA 状态失败: {err}"
    status = str((detail or {}).get("status") or "").upper()
    if status != "VOIDED":
        return pid, None
    new_pid, ferr = find_active_sta(plan_seq, it.sid)
    if ferr:
        return "", ferr
    if not new_pid:
        return "", (f"本地 STA {pid[:12]}… 已被取消,未找到新的有效 STA;"
                    "请重新建 STA(刷仓库)")
    PlanItem.objects.filter(plan__seq=plan_seq,
                            sta_inbound_plan_id=pid).update(
        sta_inbound_plan_id=new_pid)
    return new_pid, None


def wait_sta_task(task_id: str, interval: float = 5.0, timeout: float = 300):
    """轮询 STA 异步任务。返回 (inboundPlanId, 错误串)。连续 3 次读失败才认输。"""
    deadline = time.time() + timeout
    fails = 0
    while time.time() < deadline:
        data, err = client.call(WAIT_PATH, {"taskId": task_id})
        if err:
            fails += 1
            if fails >= 3:
                return None, err
            time.sleep(interval)
            continue
        fails = 0
        status = (data or {}).get("taskStatus")
        if status == "success":
            return (data or {}).get("inboundPlanId"), None
        if status in ("failure", "local_failure"):
            return None, f"异步任务失败: {(data or {}).get('errorMsg', status)}"
        time.sleep(interval)
    return None, f"异步任务轮询超时({timeout:.0f}s), taskId={task_id}"


def _pending_file(sid: int, plan_name: str) -> Path:
    key = hashlib.sha256(f"{sid}:{plan_name}".encode("utf-8")).hexdigest()[:16]
    return PENDING_DIR / f"{key}.json"


def clear_pending(sid: int, plan_name: str) -> None:
    """建单成功且 inboundPlanId 已回写本地后调用。"""
    if plan_name:
        _pending_file(int(sid), plan_name).unlink(missing_ok=True)


def pick_prep_owner(options: list[str]) -> str:
    """领星报错给的 prepOwner 候选中挑一个:卖家自理优先,其次 NONE/AMAZON。"""
    for want in ("SELLER", "NONE", "AMAZON"):
        if want in options:
            return want
    return ""


def create_sta(payload: dict, address: dict | None = None, sandbox_body: dict | None = None,
               adopt_existing: bool = True):
    """建 STA。payload = batch_to_payload() 的结果;返回 (inboundPlanId, 错误串)。

    防重复建单(崩溃窗口):建单前先按 planName 回查,已存在就复用;
    提交前落 pending 标记,进程在回写 inboundPlanId 前死掉时,重跑会被拦住
    (确认领星没建出来后删 data/sta_pending/ 对应文件再重试)。调用方回写本地后
    必须调 clear_pending()。"""
    sid = int(payload["sid"])
    plan_name = payload.get("plan_name") or ""
    if plan_name:
        existing = (find_task_by_plan_name(sid, plan_name, strict=True)
                    if adopt_existing else None)
        if existing is TASK_UNCERTAIN:
            return None, ("回查领星同名 STA 失败或结果不唯一,不能确认是否已建;"
                          "先去 STA 页人工核对,避免重复建单")
        if existing:
            print(f"领星已有同名 STA {existing}(planName={plan_name}),复用不重建")
            return existing, None
        pending = _pending_file(sid, plan_name)
        if pending.exists():
            return None, (f"上次建 STA 中断(标记 {pending.name}),领星这次也没回查到,"
                          "先去 STA 页核对有没有建出来;确认没有后删标记再重试")
    if address is None:
        address, err = ship_from_address(sid)
        if err:
            return None, err
        print(f"发货地址: {address.get('_alias')} (id={address.get('_id')})")
        if address.get("_note"):
            print("注意:", address["_note"])
    addr = {k: v for k, v in address.items() if not k.startswith("_")}
    missing = [k for k in ADDR_REQUIRED if not addr.get(k)]
    if missing:
        return None, f"发货地址缺必填字段 {missing} (地址簿 id={address.get('_id')})"

    items = [{k: v for k, v in it.items() if not k.startswith("_")}
             for it in payload["items"]]
    # 每行关联发货计划 = 行自己的 R 号(order_sn),不是 RP 计划号
    items = [dict(it, invoiceSns=[it["order_sn"]]) if it.get("order_sn") else it
             for it in items]
    # 预处理信息以领星商品档案为准(缺 prepCategory 会被亚马逊拒):
    # getPrepDetails 返回 prepOwner/labelOwner/prepCategory/prepTypes
    details, _err = client.call(PREP_PATH, {"sid": sid,
                                            "msku": [it["msku"] for it in items]})
    prep = {r.get("msku"): r for r in (details or []) if isinstance(r, dict)}
    for it in items:
        d = prep.get(it["msku"]) or {}
        for k in ("labelOwner", "prepOwner", "prepCategory", "prepTypes"):
            if d.get(k):
                it[k] = d[k]
    body = dict(sandbox_body or {}, **addr, sid=sid, positionType="1",
                inboundPlanItems=items)
    if plan_name:
        body["planName"] = plan_name

    if plan_name:
        PENDING_DIR.mkdir(parents=True, exist_ok=True)
        pending = _pending_file(sid, plan_name)
        pending.write_text(json.dumps({"sid": sid, "plan_name": plan_name}),
                           encoding="utf-8")
    data, err = client.call(CREATE_PATH, body)
    # 商品档案给的预处理信息可能与亚马逊要求冲突:
    # 按报错把 prepOwner/prepTypes/prepCategory 改成领星要求的选项,最多纠正两轮
    import re

    fixes: list[str] = []

    def _apply_prep_fixes(message: str) -> bool:
        patched = False

        def _set(msku: str, key: str, value) -> bool:
            nonlocal patched
            for it in body["inboundPlanItems"]:
                if it.get("msku") == msku and it.get(key) != value:
                    old = it.get(key)
                    it[key] = value
                    fixes.append(f"{msku}.{key}: {old!r} -> {value!r}")
                    patched = True
                    return True
            return False

        for m in re.finditer(r"商品([^\s:：。]+)[:：]prepOwner应选择下述选项之一\[([^\]]+)\]", message):
            # 选项可能用顿号或英文逗号分隔;多候选按业务偏好选卖家自理,不拼成非法值
            opts = [x.strip() for x in re.split(r"[,、]", m.group(2)) if x.strip()]
            pick = pick_prep_owner(opts)
            if pick:
                _set(m.group(1), "prepOwner", pick)
        for m in re.finditer(r"商品([^\s:：。]+)[:：]prepTypes改为\[([^\]]+)\]", message):
            opts = [x.strip() for x in re.split(r"[,、]", m.group(2)) if x.strip()]
            if opts:
                _set(m.group(1), "prepTypes", opts)
        for m in re.finditer(r"商品([^\s:：。]+)[:：]prepCategory改为\[([^\]]+)\]", message):
            if m.group(2).strip():
                _set(m.group(1), "prepCategory", m.group(2).strip())
        return patched

    for _ in range(2):
        if not err:
            break
        if not _apply_prep_fixes(err):
            break
        data, err = client.call(CREATE_PATH, body)
    if fixes:
        try:
            from jiansu_logistics.audit.models import log_action
            log_action("sta.prep_fix", target=plan_name or str(sid),
                       detail=json.dumps(fixes, ensure_ascii=False)[:500],
                       actor="cli")
        except Exception:  # noqa: BLE001
            pass
    if err:
        if not any(x in err for x in _UNCERTAIN):
            clear_pending(sid, plan_name)
        return None, err
    sync_id = (data or {}).get("inboundPlanId")
    task_id = (data or {}).get("taskId") or (data or {}).get("operationId") or ""
    pid, err = wait_sta_task(task_id) if task_id else (sync_id, None)
    if err is None and not (pid or sync_id):
        # 异步 success 响应里 inboundPlanId 常为 null —— 按 planName 回查一次
        pid = find_task_by_plan_name(sid, plan_name)
        if not pid:
            return None, ("STA 异步任务成功但拿不到 inboundPlanId(请去领星核对,别重复建单)")
    return pid or sync_id, err
