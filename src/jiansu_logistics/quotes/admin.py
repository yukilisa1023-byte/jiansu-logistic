from django.contrib import admin

from .models import Quote, QuoteSource


@admin.register(QuoteSource)
class QuoteSourceAdmin(admin.ModelAdmin):
    list_display = ("kind", "ref", "sha256", "synced_path", "captured_at")
    list_filter = ("kind",)
    search_fields = ("ref", "note", "sha256", "synced_path")


@admin.register(Quote)
class QuoteAdmin(admin.ModelAdmin):
    list_display = (
        "carrier", "product", "channel_original", "channel", "mode", "country", "destination",
        "weight_min", "weight_max", "price", "currency", "valid_to",
    )
    list_filter = ("carrier", "mode", "country", "currency")
    search_fields = ("product", "channel", "channel_original", "destination", "country", "surcharge")
    date_hierarchy = "created_at"
    raw_id_fields = ("carrier", "source")


