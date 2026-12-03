from django.db import models


class Seller(models.Model):
    """亚马逊店铺(领星 seller/lists)。发货单生成要 seller_id + marketplace_id。"""

    sid = models.BigIntegerField("店铺sid", unique=True)
    mid = models.BigIntegerField("站点id", null=True, blank=True)
    name = models.CharField("店铺名", max_length=128, blank=True, default="")
    seller_id = models.CharField("亚马逊店铺ID", max_length=64, blank=True, default="")
    marketplace_id = models.CharField("市场ID", max_length=64, blank=True, default="")
    region = models.CharField("站点", max_length=16, blank=True, default="")
    country = models.CharField("国家", max_length=32, blank=True, default="")
    status = models.SmallIntegerField("状态码", default=1)
    synced_at = models.DateTimeField("同步时间", auto_now=True)

    class Meta:
        verbose_name = "亚马逊店铺"
        verbose_name_plural = "亚马逊店铺"

    def __str__(self) -> str:
        return self.name or str(self.sid)


class Channel(models.Model):
    """领星物流渠道 channelList。"""

    lingxing_id = models.CharField("渠道ID", max_length=32, unique=True)
    channel_name = models.CharField("渠道名", max_length=256)
    method_id = models.CharField("运输方式ID", max_length=32, blank=True, default="")
    method_name = models.CharField("运输方式", max_length=32, blank=True, default="")
    provider_id = models.CharField("货代ID", max_length=32, blank=True, default="")
    provider_name = models.CharField("货代", max_length=64, blank=True, default="")
    valid_period = models.IntegerField("时效天数", null=True, blank=True)
    is_include_tax = models.BooleanField("含税", default=False)
    enabled = models.BooleanField("启用", default=True)
    receive_country_codes = models.CharField("目的国", max_length=128, blank=True, default="")
    raw_json = models.JSONField("原始行", default=dict, blank=True)
    synced_at = models.DateTimeField("同步时间", auto_now=True)

    class Meta:
        verbose_name = "物流渠道"
        verbose_name_plural = "物流渠道"

    def __str__(self) -> str:
        return self.channel_name


class Product(models.Model):
    """领星本地产品 productList。"""

    lingxing_id = models.BigIntegerField("产品ID", unique=True)
    sku = models.CharField("SKU", max_length=64, db_index=True)
    product_name = models.CharField("品名", max_length=256, blank=True, default="")
    spu = models.CharField("SPU", max_length=64, blank=True, default="")
    cg_price = models.DecimalField("采购价", max_digits=12, decimal_places=2, null=True, blank=True)
    status = models.SmallIntegerField("状态码", default=0)
    status_text = models.CharField("状态", max_length=32, blank=True, default="")
    brand_name = models.CharField("品牌", max_length=64, blank=True, default="")
    category_name = models.CharField("分类", max_length=128, blank=True, default="")
    # 商品库细节(batchGetProductInfo 补,发货单/发票用)
    unit = models.CharField("单位", max_length=16, blank=True, default="")
    net_g = models.DecimalField("单品净重g", max_digits=12, decimal_places=2, null=True, blank=True)
    gross_g = models.DecimalField("单品毛重g", max_digits=12, decimal_places=2, null=True, blank=True)
    box_l = models.DecimalField("箱长cm", max_digits=10, decimal_places=2, null=True, blank=True)
    box_w = models.DecimalField("箱宽cm", max_digits=10, decimal_places=2, null=True, blank=True)
    box_h = models.DecimalField("箱高cm", max_digits=10, decimal_places=2, null=True, blank=True)
    box_weight = models.DecimalField("箱重kg", max_digits=10, decimal_places=2, null=True, blank=True)
    box_pcs = models.IntegerField("每箱数量", null=True, blank=True)
    description = models.TextField("描述", blank=True, default="")
    raw_json = models.JSONField("原始行", default=dict, blank=True)
    synced_at = models.DateTimeField("同步时间", auto_now=True)

    class Meta:
        verbose_name = "产品"
        verbose_name_plural = "产品"

    def __str__(self) -> str:
        return f"{self.sku} {self.product_name}"


class InventoryStock(models.Model):
    """领星本地库存 inventoryDetails,维度 (仓, SKU, 店铺, FNSKU)。"""

    wid = models.IntegerField("仓库ID")
    warehouse_name = models.CharField("仓库", max_length=64, blank=True, default="")
    sku = models.CharField("SKU", max_length=64, db_index=True)
    seller_id = models.CharField("店铺ID", max_length=16, blank=True, default="")
    fnsku = models.CharField("FNSKU", max_length=32, blank=True, default="")
    total = models.IntegerField("总量", default=0)
    valid = models.IntegerField("可用", default=0)
    qc = models.IntegerField("待检", default=0)
    locked = models.IntegerField("锁定", default=0)
    onway = models.IntegerField("在途", default=0)
    raw_json = models.JSONField("原始行", default=dict, blank=True)
    synced_at = models.DateTimeField("同步时间", auto_now=True)

    class Meta:
        verbose_name = "库存"
        verbose_name_plural = "库存"
        constraints = [
            models.UniqueConstraint(
                fields=["wid", "sku", "seller_id", "fnsku"], name="uniq_stock_dim"
            )
        ]

    def __str__(self) -> str:
        return f"{self.sku}@{self.wid}"


class ShipmentPlan(models.Model):
    """发货批次 shipmentPlanLists(接口只回最近 69 条)。"""

    ispg_id = models.BigIntegerField("计划组ID", unique=True)
    seq = models.CharField("批次号 RP", max_length=32, db_index=True)
    create_user = models.CharField("创建人", max_length=64, blank=True, default="")
    remark = models.TextField("备注", blank=True, default="")
    lingxing_created_at = models.DateTimeField("领星创建时间", null=True, blank=True)
    raw_json = models.JSONField("原始行", default=dict, blank=True)
    placement_accepted_at = models.DateTimeField("分仓确认时间", null=True, blank=True)
    placement_option_id = models.CharField("分仓方案ID", max_length=64, blank=True, default="")
    # 分仓确认时按渠道快照货代;重分仓后本地发货单不含新 FBA 时仍能出表单/查货唛
    provider_name = models.CharField("货代(确认时快照)", max_length=64, blank=True, default="")
    synced_at = models.DateTimeField("同步时间", auto_now=True)

    class Meta:
        verbose_name = "发货批次"
        verbose_name_plural = "发货批次"

    def __str__(self) -> str:
        return self.seq


class PlanItem(models.Model):
    """发货批次明细行。"""

    plan = models.ForeignKey(ShipmentPlan, on_delete=models.CASCADE, related_name="items")
    isp_id = models.BigIntegerField("计划行ID")
    sku = models.CharField("SKU", max_length=64, blank=True, default="")
    msku = models.CharField("MSKU", max_length=128, blank=True, default="")
    fnsku = models.CharField("FNSKU", max_length=32, blank=True, default="")
    product_name = models.CharField("品名", max_length=256, blank=True, default="")
    wid = models.IntegerField("仓库ID", null=True, blank=True)
    warehouse_name = models.CharField("仓库", max_length=64, blank=True, default="")
    sid = models.IntegerField("店铺ID", null=True, blank=True)
    shop_name = models.CharField("店铺", max_length=128, blank=True, default="")
    nation = models.CharField("国家", max_length=32, blank=True, default="")
    method_name = models.CharField("运输方式", max_length=32, blank=True, default="")
    logistics_channel_id = models.CharField("渠道ID", max_length=32, blank=True, default="")
    logistics_name = models.CharField("渠道名", max_length=256, blank=True, default="")
    quantity = models.IntegerField("计划数量", default=0)
    quantity_in_case = models.IntegerField("每箱数量", null=True, blank=True)
    box_num = models.IntegerField("箱数", null=True, blank=True)
    diff_num = models.IntegerField("差额", null=True, blank=True)
    status = models.SmallIntegerField("状态码", null=True, blank=True)
    status_name = models.CharField("状态", max_length=32, blank=True, default="")
    order_sn = models.CharField("R号", max_length=32, blank=True, default="")
    shipment_date = models.DateField("计划发货日", null=True, blank=True)
    sta_inbound_plan_id = models.CharField("STA任务ID", max_length=32, blank=True, default="")
    is_relate_mws = models.BooleanField("已关联FBA", default=False)
    is_relate_list = models.BooleanField("已关联SP单", default=False)
    remark = models.TextField("备注", blank=True, default="")
    raw_json = models.JSONField("原始行", default=dict, blank=True)

    class Meta:
        verbose_name = "批次明细"
        verbose_name_plural = "批次明细"

    def __str__(self) -> str:
        return f"{self.msku} ×{self.quantity}"


class Shipment(models.Model):
    """领星发货单(头程),来源 getInboundShipmentList;raw_json 存 API 原始行。"""

    lingxing_id = models.BigIntegerField("领星ID", unique=True)
    shipment_sn = models.CharField("发货单号", max_length=32, db_index=True)
    status = models.SmallIntegerField("状态码", default=0)
    status_name = models.CharField("状态", max_length=32, blank=True, default="")
    warehouse_name = models.CharField("发货仓", max_length=64, blank=True, default="")
    create_user = models.CharField("创建人", max_length=64, blank=True, default="")
    shipment_user = models.CharField("发货人", max_length=64, blank=True, default="")
    logistics_provider_id = models.CharField("货代ID", max_length=32, blank=True, default="")
    logistics_provider_name = models.CharField("货代", max_length=64, blank=True, default="", db_index=True)
    logistics_channel_name = models.CharField("物流渠道", max_length=256, blank=True, default="")
    method_name = models.CharField("运输方式", max_length=32, blank=True, default="")
    destination_fulfillment_center_id = models.CharField("目的FBA仓", max_length=16, blank=True, default="")
    head_fee_type = models.SmallIntegerField("计费方式码", default=0)
    head_fee_type_name = models.CharField("计费方式", max_length=64, blank=True, default="")
    tracking_number = models.CharField("追踪号", max_length=128, blank=True, default="")
    pay_status = models.SmallIntegerField("付款状态码", default=0)
    expected_arrival_date = models.DateField("预计到仓", null=True, blank=True)
    etd_date = models.DateField("ETD", null=True, blank=True)
    eta_date = models.DateField("ETA", null=True, blank=True)
    delivery_date = models.DateField("派送时间", null=True, blank=True)
    shipment_time = models.DateTimeField("发货时间", null=True, blank=True)
    actual_shipment_time = models.DateTimeField("实际发货时间", null=True, blank=True)
    is_delete = models.BooleanField("已删除", default=False)
    lingxing_created_at = models.DateTimeField("领星创建时间", null=True, blank=True)
    lingxing_updated_at = models.DateTimeField("领星更新时间", null=True, blank=True)
    raw_json = models.JSONField("原始行", default=dict, blank=True)
    synced_at = models.DateTimeField("同步时间", auto_now=True)

    class Meta:
        verbose_name = "发货单"
        verbose_name_plural = "发货单"
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["lingxing_updated_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.shipment_sn} {self.logistics_provider_name} {self.status_name}"
