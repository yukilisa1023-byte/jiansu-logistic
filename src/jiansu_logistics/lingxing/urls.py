from django.urls import path

from . import views

app_name = "lingxing"

urlpatterns = [
    path("", views.index, name="index"),
    path("api-check/", views.api_check, name="api-check"),
    path("progress/", views.progress, name="progress"),
    path("pipeline/", views.pipeline_page, name="pipeline"),
    path("pipeline/advance/", views.pipeline_advance, name="pipeline-advance"),
    path("pipeline/continue/", views.pipeline_continue, name="pipeline-continue"),
    path("customs-missing/", views.customs_missing, name="customs-missing"),
    path("labels/", views.labels_page, name="labels"),
    path("labels/file/", views.labels_file, name="labels-file"),
    path("track/", views.track_page, name="track"),
    path("track/watch/", views.track_watch_page, name="track-watch"),
    path("sp/", views.sp_page, name="sp"),
    path("estimate/api/", views.estimate_api, name="estimate-api"),
    path("fw/", views.fw_page, name="fw"),
    path("assets/", views.assets_page, name="assets"),
    path("audit/", views.audit_page, name="audit"),
    path("anomalies/", views.pipeline_anomalies_page, name="anomalies"),
    path("plan-preview/", views.plan_preview_page, name="plan-preview"),
    path("checkup/", views.checkup_page, name="checkup"),
    path("checkup/api/", views.checkup_api, name="checkup-api"),
    path("sta-create/", views.pipeline_sta_create, name="sta-create"),
    path("sync/", views.sync_page, name="sync"),
    path("invoice/", views.invoice_page, name="invoice"),
    path("invoice/file/", views.invoice_file, name="invoice-file"),
    path("packing/", views.packing_page, name="packing"),
    path("packing/save/", views.packing_save_view, name="packing-save"),
    path("packing/factory/", views.packing_factory_view, name="packing-factory"),
    path("placement/", views.placement_page, name="placement"),
    path("placement/generate/", views.placement_generate_view, name="placement-generate"),
    path("placement/confirm/", views.placement_confirm_view, name="placement-confirm"),
    path("placement/rebuild/", views.placement_rebuild_view, name="placement-rebuild"),
    path("placement/rebuild-status/", views.placement_rebuild_status, name="placement-rebuild-status"),
    path("delivery/", views.delivery_page, name="delivery"),
    path("delivery/commit/", views.delivery_commit_view, name="delivery-commit"),
]
