from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("lingxing/", include("jiansu_logistics.lingxing.urls")),
    path("quotes/", include("jiansu_logistics.quotes.urls")),
]
