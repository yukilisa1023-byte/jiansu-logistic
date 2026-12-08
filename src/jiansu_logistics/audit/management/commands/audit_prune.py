"""清理过期的操作审计记录。默认保留 365 天,可用 AUDIT_KEEP_DAYS 覆盖。"""
import os
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from jiansu_logistics.audit.models import AuditLog


class Command(BaseCommand):
    help = "删除超过保留期的操作审计记录(AUDIT_KEEP_DAYS,默认 365)"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=0,
                            help="保留天数;0=读 AUDIT_KEEP_DAYS/默认 365")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, days: int, dry_run: bool, **opts):
        if days <= 0:
            try:
                days = int(os.environ.get("AUDIT_KEEP_DAYS", "365"))
            except ValueError:
                days = 365
        days = max(1, days)
        cutoff = timezone.now() - timedelta(days=days)
        qs = AuditLog.objects.filter(created_at__lt=cutoff)
        n = qs.count()
        if dry_run:
            self.stdout.write(f"将删除 {n} 条早于 {cutoff:%Y-%m-%d} 的审计记录")
            return
        deleted, _ = qs.delete()
        self.stdout.write(self.style.SUCCESS(
            f"已删除 {deleted} 条早于 {cutoff:%Y-%m-%d} 的审计记录(保留 {days} 天)"))
