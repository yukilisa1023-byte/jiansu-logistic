"""领星数据落库:纯函数在此,网络调用在 management command。

本地表是领星派生的 7 天工作缓存,不是源数据 —— 超期直接删,重拉可还原。
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (
    Channel, InventoryStock, PlanItem, Product, Seller, Shipment, ShipmentPlan,
)

CST = ZoneInfo("Asia/Shanghai")


def _dt(value) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=CST)
        except ValueError:
            continue
    raise ValueError(f"无法解析领星时间: {value!r}")


def _date(value) -> date | None:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d").date()


def is_prunable_shipment(row: dict, days: int) -> bool:
    """终态(已发货/已删除)且创建时间早于 days 天:同步时直接跳过,不写入再删。

    否则每轮同步先把旧行补进来、随后又 prune 掉,1487 行/10 分钟反复增删
    (2026-12-10 实测),白耗写锁还撑大 WAL。"""
    if (row.get("status") or 0) != 1 and not row.get("is_delete"):
        return False
    try:
        created = _dt(row.get("gmt_create"))
    except ValueError:
        return False
    return bool(created) and created < timezone.now() - timedelta(days=days)


def upsert_shipment(row: dict) -> tuple[Shipment, bool]:
    """getInboundShipmentList 的一行 -> Shipment。"""
    defaults = {
        "shipment_sn": row.get("shipment_sn") or "",
        "status": row.get("status") or 0,
        "status_name": row.get("status_name") or "",
        "warehouse_name": row.get("wname") or "",
        "create_user": row.get("create_user") or "",
        "shipment_user": row.get("shipment_user") or "",
        "logistics_provider_id": str(row.get("logistics_provider_id") or ""),
        "logistics_provider_name": row.get("logistics_provider_name") or "",
        "logistics_channel_name": row.get("logistics_channel_name") or "",
        "method_name": row.get("method_name") or "",
        "destination_fulfillment_center_id": row.get("destination_fulfillment_center_id") or "",
        "head_fee_type": row.get("head_fee_type") or 0,
        "head_fee_type_name": row.get("head_fee_type_name") or "",
        "tracking_number": row.get("logistics_tracking_number") or "",
        "pay_status": row.get("pay_status") or 0,
        "expected_arrival_date": _date(row.get("expected_arrival_date")),
        "etd_date": _date(row.get("etd_date")),
        "eta_date": _date(row.get("eta_date")),
        "delivery_date": _date(row.get("delivery_date")),
        "shipment_time": _dt(row.get("shipment_time")),
        "actual_shipment_time": _dt(row.get("actual_shipment_time")),
        "is_delete": bool(row.get("is_delete")),
        "lingxing_created_at": _dt(row.get("gmt_create")),
        "lingxing_updated_at": _dt(row.get("gmt_modified") or row.get("update_time")),
        "raw_json": row,
    }
    return Shipment.objects.update_or_create(lingxing_id=int(row["id"]), defaults=defaults)


def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _dec(value):
    from decimal import Decimal, InvalidOperation

    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None


def _bool(value) -> bool:
    return _int(value, 0) == 1


def upsert_seller(row: dict) -> tuple[Seller, bool]:
    return Seller.objects.update_or_create(
        sid=_int(row["sid"]),
        defaults={
            "mid": _int(row.get("mid")),
            "name": row.get("name") or "",
            "seller_id": row.get("seller_id") or "",
            "marketplace_id": row.get("marketplace_id") or "",
            "region": row.get("region") or "",
            "country": row.get("country") or "",
            "status": _int(row.get("status"), 1),
        },
    )


def upsert_channel(row: dict) -> tuple[Channel, bool]:
    provider = row.get("provider") or {}
    return Channel.objects.update_or_create(
        lingxing_id=str(row["id"]),
        defaults={
            "channel_name": row.get("channel_name") or "",
            "method_id": str(row.get("method_id") or ""),
            "method_name": row.get("method_name") or "",
            "provider_id": str(provider.get("id") or ""),
            "provider_name": provider.get("logistics_provider_name") or "",
            "valid_period": _int(row.get("valid_period")),
            "is_include_tax": _bool(row.get("is_include_tax")),
            "enabled": _bool(row.get("enabled")),
            "receive_country_codes": row.get("receive_country_codes") or "",
            "raw_json": row,
        },
    )


def upsert_product(row: dict) -> tuple[Product, bool]:
    return Product.objects.update_or_create(
        lingxing_id=_int(row["id"]),
        defaults={
            "sku": row.get("sku") or "",
            "product_name": row.get("product_name") or "",
            "spu": row.get("spu") or "",
            "cg_price": _dec(row.get("cg_price")),
            "status": _int(row.get("status"), 0),
            "status_text": row.get("status_text") or "",
            "brand_name": row.get("brand_name") or "",
            "category_name": row.get("category_name") or "",
            "raw_json": row,
        },
    )


def upsert_stock(row: dict) -> tuple[InventoryStock, bool]:
    return InventoryStock.objects.update_or_create(
        wid=_int(row["wid"], 0),
        sku=row.get("sku") or "",
        seller_id=str(row.get("seller_id") or ""),
        fnsku=row.get("fnsku") or "",
        defaults={
            "total": _int(row.get("product_total"), 0),
            "valid": _int(row.get("product_valid_num"), 0),
            "qc": _int(row.get("product_qc_num"), 0),
            "locked": _int(row.get("product_lock_num"), 0),
            "onway": _int(row.get("product_onway"), 0),
            "raw_json": row,
        },
    )


def prune_missing_plans(rows: list[dict]) -> int:
    """清掉领星已不存在、本地残留的未建单计划。

    rows = 本次全量拉取的计划行。只删从没建过 STA、没有 FBA 关联的残留;
    有 STA/货件历史的计划一律保留(接口查不回也要留本地记录)。
    """
    seen = {_int(r.get("ispg_id")) for r in rows if r.get("ispg_id")}
    if not seen:
        return 0
    removed = 0
    for plan in ShipmentPlan.objects.exclude(ispg_id__in=seen):
        items = list(plan.items.all())
        if any(i.sta_inbound_plan_id or i.is_relate_mws or i.is_relate_list
               for i in items):
            continue
        if any((i.raw_json or {}).get("mws_relate") for i in items):
            continue
        plan.delete()
        removed += 1
    return removed


@transaction.atomic
def upsert_plan(row: dict) -> tuple[ShipmentPlan, bool]:
    plan, created = ShipmentPlan.objects.update_or_create(
        ispg_id=_int(row["ispg_id"]),
        defaults={
            "seq": row.get("seq") or "",
            "create_user": row.get("create_user") or "",
            "remark": row.get("remark") or "",
            "lingxing_created_at": _dt(row.get("create_time")),
            "raw_json": row,
        },
    )
    # 保留已有行的 STA 回写值(接口不回 sta_inbound_plan_id,删了重建会丢)
    kept_sta = dict(plan.items.exclude(sta_inbound_plan_id="")
                    .values_list("isp_id", "sta_inbound_plan_id"))
    items = []
    if not isinstance(row.get("list"), list):
        return plan, created  # 行缺 list(降级/重复页):保留现有明细,别清空
    plan.items.all().delete()
    for it in row["list"]:
        items.append(PlanItem(
            plan=plan,
            isp_id=_int(it.get("isp_id"), 0),
            sku=it.get("sku") or "",
            msku=it.get("msku") or "",
            fnsku=it.get("fnsku") or "",
            product_name=it.get("product_name") or "",
            wid=_int(it.get("wid")),
            warehouse_name=it.get("wname") or "",
            sid=_int(it.get("sid")),
            shop_name=it.get("sname") or "",
            nation=it.get("nation") or "",
            method_name=it.get("method_name") or "",
            logistics_channel_id=str(it.get("logistics_channel_id") or ""),
            logistics_name=it.get("logistics_name") or "",
            quantity=_int(it.get("shipment_plan_quantity"), 0),
            quantity_in_case=_int(it.get("quantity_in_case")),
            box_num=_int(it.get("box_num")),
            diff_num=_int(it.get("diff_num")),
            status=_int(it.get("status")),
            status_name=it.get("status_name") or "",
            order_sn=it.get("order_sn") or "",
            shipment_date=_date(it.get("shipment_time")),
            sta_inbound_plan_id=(str(it.get("sta_inbound_plan_id") or "")
                                 or kept_sta.get(_int(it.get("isp_id")), "")),
            is_relate_mws=_bool(it.get("is_relate_mws")),
            is_relate_list=_bool(it.get("is_relate_list")),
            remark=it.get("remark") or "",
            raw_json=it,
        ))
    PlanItem.objects.bulk_create(items)
    return plan, created


def prune_shipments(days: int, vacuum: bool = True) -> int:
    """删除领星创建时间早于 days 天的发货单,返回删除条数;删了才 VACUUM 回收文件。"""
    cutoff = timezone.now() - timedelta(days=days)
    # 只清终态(已发货/已删除)的旧行;在途、待配货(-1)、待发货(0)不能删,
    # 海运/卡航在途 30-45 天,删了 progress/status 会漏单。
    qs = Shipment.objects.filter(lingxing_created_at__lt=cutoff).filter(
        Q(status=1) | Q(is_delete=True))
    n, _ = qs.delete()
    if n and vacuum:
        from django.db import connection

        # 事务内不能 VACUUM(TestCase 跑在事务里,直接跳过)
        if connection.vendor == "sqlite" and not connection.in_atomic_block:
            connection.cursor().execute("VACUUM")
    return n
