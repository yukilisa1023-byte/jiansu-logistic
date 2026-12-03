from django.contrib import admin

from .models import Aux, Customs, Listing, ShopTax, Unclaimed, Verdict


@admin.register(Listing)
class ListingAdmin(admin.ModelAdmin):
    list_display = ("msku", "sku", "fnsku", "shop_name", "sid")
    list_filter = ("sid",)
    search_fields = ("msku", "sku", "fnsku")


@admin.register(Customs)
class CustomsAdmin(admin.ModelAdmin):
    list_display = ("sku", "provider", "country", "name_cn", "hs_code", "price",
                    "currency", "src", "checked", "line_key")
    list_filter = ("provider", "country", "src", "checked")
    search_fields = ("sku", "name_cn", "hs_code", "src_file")


@admin.register(ShopTax)
class ShopTaxAdmin(admin.ModelAdmin):
    list_display = ("sid", "shop_name", "country", "vat", "eori", "updated_at")
    list_filter = ("country",)
    search_fields = ("sid", "shop_name", "vat", "eori")


@admin.register(Aux)
class AuxAdmin(admin.ModelAdmin):
    list_display = ("sku", "aux_sku", "aux_name", "qty")
    search_fields = ("sku", "aux_sku", "aux_name")


@admin.register(Unclaimed)
class UnclaimedAdmin(admin.ModelAdmin):
    list_display = ("key", "msku", "reason", "detail", "seen_in", "created_at")
    search_fields = ("key", "reason", "detail")


@admin.register(Verdict)
class VerdictAdmin(admin.ModelAdmin):
    list_display = ("src_file", "sku", "line_key", "verdict", "reason", "created_at")
    list_filter = ("verdict",)
