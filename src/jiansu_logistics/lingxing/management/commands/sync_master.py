from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import client
from jiansu_logistics.lingxing.sync import (
    prune_missing_plans, upsert_channel, upsert_plan, upsert_product,
    upsert_seller, upsert_stock,
)

# 名称 -> (接口路径, 额外参数, upsert 函数);sellers 是 GET 非分页,单独处理
SOURCES = {
    "sellers": ("/erp/sc/data/seller/lists", None, upsert_seller),
    "channels": ("/erp/sc/data/local_inventory/channelList", None, upsert_channel),
    "products": ("/erp/sc/routing/data/local_inventory/productList", None, upsert_product),
    "inventory": ("/erp/sc/routing/data/local_inventory/inventoryDetails", None, upsert_stock),
    "plans": ("/erp/sc/data/fba_report/shipmentPlanLists",
              {"search_field_time": "gmt_create"}, upsert_plan),
}


class Command(BaseCommand):
    help = "同步领星主数据: 渠道 / 产品 / 库存 / 发货计划"

    def add_arguments(self, parser):
        parser.add_argument("--only", default="all",
                            help="逗号分隔: channels,products,inventory,plans;默认 all")

    def handle(self, *args, only: str, **opts):
        names = list(SOURCES) if only == "all" else [x.strip() for x in only.split(",")]
        unknown = set(names) - set(SOURCES)
        if unknown:
            raise CommandError(f"未知数据源: {unknown},可选 {list(SOURCES)}")
        for name in names:
            path, extra, upsert = SOURCES[name]
            if name == "sellers":
                data, err = client.call(path, method="GET")
                rows = data if isinstance(data, list) else (data or {}).get("list") or []
            else:
                rows, err = client.fetch_all(path, extra)
            if err:
                raise CommandError(f"{name}: {err}")
            created = 0
            for row in rows:
                _, is_new = upsert(row)
                created += is_new
            extra = ""
            if name == "plans":
                removed = prune_missing_plans(rows)
                if removed:
                    extra = f",清理领星已删除的未建单计划 {removed}"
            self.stdout.write(f"{name}: 拉取 {len(rows)} 条,新增 {created},"
                              f"更新 {len(rows) - created}{extra}")
        self.stdout.write(self.style.SUCCESS("主数据同步完成"))
