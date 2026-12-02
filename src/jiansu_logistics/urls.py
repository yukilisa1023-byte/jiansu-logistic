from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("", RedirectView.as_view(url="/lingxing/progress/", permanent=False)),
    path("admin/", admin.site.urls),
    path("lingxing/", include("jiansu_logistics.lingxing.urls")),
    path("quotes/", include("jiansu_logistics.quotes.urls")),
    path("carriers/", include("jiansu_logistics.carriers.urls")),
]
