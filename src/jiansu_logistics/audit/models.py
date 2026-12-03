"""后端写操作审计:命令行/脚本没有 request.user,统一落 AuditLog。

Django admin 的改动由 admin.LogEntry 记录;手动改 Carrier/ShopTax/报关判定
走这里。只追加,不提供修改接口。
"""
import os

from django.db import models


class AuditLog(models.Model):
    actor = models.CharField("操作人", max_length=128, default="system")
    action = models.CharField("动作", max_length=64)          # shop_tax.set / carrier_score.set …
    target = models.CharField("对象", max_length=256, blank=True, default="")
    detail = models.TextField("说明", blank=True, default="")
    before = models.JSONField("修改前", default=dict, blank=True)
    after = models.JSONField("修改后", default=dict, blank=True)
    created_at = models.DateTimeField("时间", auto_now_add=True)

    class Meta:
        verbose_name = "操作审计"
        verbose_name_plural = "操作审计"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["action", "created_at"])]

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor} {self.action} {self.target}"


def log_action(action: str, target: str = "", detail: str = "",
               before: dict | None = None, after: dict | None = None,
               actor: str | None = None) -> AuditLog:
    return AuditLog.objects.create(
        actor=(actor or os.environ.get("AUDIT_ACTOR") or "cli")[:128],
        action=action[:64], target=(target or "")[:256], detail=detail or "",
        before=before or {}, after=after or {})
