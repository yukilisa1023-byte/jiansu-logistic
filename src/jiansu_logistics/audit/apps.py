from django.apps import AppConfig


class AuditConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "jiansu_logistics.audit"
    verbose_name = "操作审计"
