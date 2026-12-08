from django.contrib import admin, messages

from .models import Carrier, CarrierIncident
from .services import check_incident


@admin.register(Carrier)
class CarrierAdmin(admin.ModelAdmin):
    list_display = ("name", "op_fee", "contact", "manual_score",
                    "manual_updated_at", "created_at")
    list_editable = ("op_fee",)
    search_fields = ("name", "contact", "manual_note")


@admin.register(CarrierIncident)
class CarrierIncidentAdmin(admin.ModelAdmin):
    list_display = ("carrier", "kind", "occurred_on", "reference", "sku",
                    "qty", "amount", "claim_status", "claim_amount")
    list_filter = ("carrier", "kind", "claim_status")
    search_fields = ("reference", "sku", "description")
    date_hierarchy = "occurred_on"

    def save_model(self, request, obj, form, change):
        status, ship = check_incident(obj)
        if ship:
            obj.shipment = ship
            if status.startswith("物流商不一致"):
                messages.warning(request, status)
        super().save_model(request, obj, form, change)
