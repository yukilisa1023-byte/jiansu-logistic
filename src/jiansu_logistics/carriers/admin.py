from django.contrib import admin

from .models import Carrier, CarrierIncident


@admin.register(Carrier)
class CarrierAdmin(admin.ModelAdmin):
    list_display = ("name", "contact", "created_at")
    search_fields = ("name", "contact")


@admin.register(CarrierIncident)
class CarrierIncidentAdmin(admin.ModelAdmin):
    list_display = ("carrier", "kind", "occurred_on", "reference", "sku",
                    "qty", "amount", "claim_status", "claim_amount")
    list_filter = ("carrier", "kind", "claim_status")
    search_fields = ("reference", "sku", "description")
    date_hierarchy = "occurred_on"
