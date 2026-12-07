from django.urls import path

from . import views

app_name = "quotes"

urlpatterns = [
    path("", views.index, name="index"),
    path("preview/", views.preview, name="preview"),
    path("compare/", views.compare, name="compare"),
    path("tiers/", views.tiers, name="tiers"),
    path("bot/", views.bot, name="bot"),
]
