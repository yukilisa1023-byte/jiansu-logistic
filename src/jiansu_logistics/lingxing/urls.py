from django.urls import path

from . import views

app_name = "lingxing"

urlpatterns = [
    path("", views.index, name="index"),
    path("api-check/", views.api_check, name="api-check"),
    path("progress/", views.progress, name="progress"),
    path("pipeline/", views.pipeline_page, name="pipeline"),
    path("customs-missing/", views.customs_missing, name="customs-missing"),
    path("invoice/", views.invoice_page, name="invoice"),
    path("invoice/file/", views.invoice_file, name="invoice-file"),
    path("packing/", views.packing_page, name="packing"),
    path("packing/save/", views.packing_save_view, name="packing-save"),
    path("placement/", views.placement_page, name="placement"),
    path("placement/generate/", views.placement_generate_view, name="placement-generate"),
    path("placement/confirm/", views.placement_confirm_view, name="placement-confirm"),
    path("placement/rebuild/", views.placement_rebuild_view, name="placement-rebuild"),
    path("placement/rebuild-status/", views.placement_rebuild_status, name="placement-rebuild-status"),
    path("delivery/", views.delivery_page, name="delivery"),
    path("delivery/commit/", views.delivery_commit_view, name="delivery-commit"),
]
