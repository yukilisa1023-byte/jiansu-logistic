from django.contrib import admin

from .models import (
    Channel, InventoryStock, PlanItem, Product, Seller, Shipment, ShipmentPlan,
)


@admin.register(Seller)
class SellerAdmin(admin.ModelAdmin):
    list_display = ("sid", "name", "seller_id", "marketplace_id", "region", "country", "status")
    search_fields = ("name", "seller_id")


@admin.register(Channel)
class ChannelAdmin(admin.ModelAdmin):
    list_display = ("channel_name", "method_name", "provider_name", "valid_period",
                    "is_include_tax", "enabled")
    list_filter = ("method_name", "provider_name", "enabled", "is_include_tax")
    search_fields = ("channel_name", "provider_name")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("sku", "product_name", "spu", "cg_price", "status_text", "brand_name")
    search_fields = ("sku", "product_name", "spu", "brand_name")


@admin.register(InventoryStock)
class InventoryStockAdmin(admin.ModelAdmin):
    list_display = ("sku", "wid", "seller_id", "fnsku", "total", "valid", "qc", "locked", "onway")
    list_filter = ("wid", "seller_id")
    search_fields = ("sku", "fnsku")


class PlanItemInline(admin.TabularInline):
    model = PlanItem
    extra = 0
    fields = ("sku", "msku", "quantity", "box_num", "status_name", "order_sn", "shipment_date")
    readonly_fields = fields


@admin.register(ShipmentPlan)
class ShipmentPlanAdmin(admin.ModelAdmin):
    list_display = ("seq", "create_user", "lingxing_created_at")
    search_fields = ("seq",)
    inlines = [PlanItemInline]


@admin.register(Shipment)
class ShipmentAdmin(admin.ModelAdmin):
    list_display = (
        "shipment_sn", "status_name", "logistics_provider_name", "method_name",
        "destination_fulfillment_center_id", "warehouse_name", "expected_arrival_date",
        "lingxing_updated_at",
    )
    list_filter = ("status_name", "logistics_provider_name", "method_name", "warehouse_name")
    search_fields = ("shipment_sn", "logistics_channel_name", "tracking_number")
    date_hierarchy = "lingxing_created_at"
    exclude = ("raw_json",)
    readonly_fields = ("lingxing_id", "synced_at")
