"""第①步:发货计划 → 分批提案 → 建 STA 货件。

移植自 meayll-kol/influencers/sta_flow.py(已生产验证),改为读本地 PlanItem。
规则(用户定):
- 分批键 = 目的地国家 + 物流渠道;一批内店铺必须一致,不一致不出提案
- 绑定发货计划用行自己的 order_sn(R 号),不是批次号 RP
- 发货地址按店铺 sid 取地址簿:0 条报错;1 条自动;多条取第一条并记 note
- 建 STA 是异步任务:taskId → task-plan/operate 轮询,taskStatus success 拿 inboundPlanId
- SKU 不支持 SELLER 预处理时,领星报错里带合法选项,逐 SKU 覆写重试一次
"""
import time

from . import client
from .models import PlanItem

CREATE_PATH = "/amzStaServer/openapi/inbound-plan/createInboundPlan"
WAIT_PATH = "/amzStaServer/openapi/task-plan/operate"
ADDRESS_PATH = "/erp/sc/routing/fba/shipment/shipFromAddressList"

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
        "plan_name": f"{seq}-{batch['nation']}-{batch['channel_name']}",
        "items": [
            {"msku": r.msku, "quantity": r.quantity,
             "labelOwner": "SELLER", "prepOwner": "SELLER",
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


def find_task_by_plan_name(sid: int, plan_name: str) -> str | None:
    """异步建单成功但响应没带 inboundPlanId 时,按 planName 前缀回查(近 7 天任务)。"""
    from datetime import date, timedelta
    if not plan_name:
        return None
    today = date.today()
    data, err = client.call(TASK_PAGE, {
        "page": 1, "length": 40, "dateBegin": str(today - timedelta(days=7)),
        "dateEnd": str(today), "dateType": 1})
    if err:
        return None
    recs = [t for t in (data or {}).get("records") or []
            if str(t.get("planName") or "").startswith(plan_name)]
    if sid:
        same = [t for t in recs
                if str(t.get("sid") or t.get("shopId") or t.get("shop_id") or "") == str(sid)]
        if same:
            recs = same
    # 同计划名可能残留作废任务,取最新创建的一条,跳过 VOIDED
    recs.sort(key=lambda t: str(t.get("createTime") or t.get("updateTime")
                                or t.get("gmtCreate") or ""), reverse=True)
    for t in recs:
        st = str(t.get("status") or t.get("planStatus") or "").upper()
        if "VOID" in st:
            continue
        return t.get("inboundPlanId")
    return None


def fetch_detail(sid: int, inbound_plan_id: str):
    """STA 任务详情(sid + inboundPlanId 都必填)。返回 (data, err)。"""
    return client.call(DETAIL_PATH, {"sid": sid, "inboundPlanId": inbound_plan_id})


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


def create_sta(payload: dict, address: dict | None = None, sandbox_body: dict | None = None):
    """建 STA。payload = batch_to_payload() 的结果;返回 (inboundPlanId, 错误串)。"""
    sid = int(payload["sid"])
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
    body = dict(sandbox_body or {}, **addr, sid=sid, positionType="1",
                inboundPlanItems=items)
    if payload.get("plan_name"):
        body["planName"] = payload["plan_name"]

    data, err = client.call(CREATE_PATH, body)
    if err and "prepOwner应选择下述选项之一" in err:
        import re
        for m in re.finditer(r"商品([^\s:：。]+):prepOwner应选择下述选项之一\[([^\]]+)\]", err):
            msku, opts = m.group(1), [x.strip() for x in m.group(2).split("、") if x.strip()]
            if opts:
                for it in body["inboundPlanItems"]:
                    if it.get("msku") == msku:
                        it["prepOwner"] = opts[0]
        data, err = client.call(CREATE_PATH, body)
    if err:
        return None, err
    sync_id = (data or {}).get("inboundPlanId")
    task_id = (data or {}).get("taskId") or (data or {}).get("operationId") or ""
    pid, err = wait_sta_task(task_id) if task_id else (sync_id, None)
    if err is None and not (pid or sync_id):
        # 异步 success 响应里 inboundPlanId 常为 null —— 按 planName 回查一次
        pid = find_task_by_plan_name(sid, body.get("planName", ""))
        if not pid:
            return None, ("STA 异步任务成功但拿不到 inboundPlanId(请去领星核对,别重复建单)")
    return pid or sync_id, err
