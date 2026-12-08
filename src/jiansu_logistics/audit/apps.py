import json
import sys
from pathlib import Path

from django.apps import AppConfig

# 系统/管理类命令不审计,避免迁移、测试、收集静态文件时刷屏或写库失败
SKIP = {"test", "migrate", "makemigrations", "shell", "collectstatic",
        "runserver", "check", "showmigrations", "sqlmigrate", "dbshell",
        "flush", "createsuperuser", "changepassword"}


class AuditConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "jiansu_logistics.audit"
    verbose_name = "操作审计"

    def ready(self) -> None:
        from django.core.management.base import BaseCommand

        if getattr(BaseCommand, "_cli_audit_wrapped", False):
            return
        orig = BaseCommand.execute

        def _safe_log(name: str, ok: bool, options: dict, err: str = "") -> None:
            try:
                from .models import log_action
                target = next((str(options[k]) for k in
                               ("plan", "sn", "username", "file", "sku")
                               if options.get(k)), "")
                detail = json.dumps(options, ensure_ascii=False, default=str)[:800]
                if err:
                    detail += f" | ERROR: {err}"[:400]
                log_action(f"cli.{name}", target=target, detail=detail,
                           after={"ok": ok}, actor="cli")
            except Exception:  # noqa: BLE001 —— 审计不能影响命令
                pass

        def execute(self, *args, **options):
            name = self.__class__.__module__.rsplit(".", 1)[-1]
            cli = Path(sys.argv[0]).name.lower() == "manage.py" if sys.argv else False
            if not cli or name in SKIP or "test" in sys.argv[1:2]:
                return orig(self, *args, **options)
            secret_keys = ("password", "secret", "token", "key", "credential")
            safe = {k: v for k, v in options.items()
                    if isinstance(v, (str, int, float, bool, type(None)))
                    and k not in ("verbosity", "settings", "pythonpath",
                                  "traceback", "no_color", "force_color",
                                  "skip_checks")
                    and not any(s in k.lower() for s in secret_keys)}
            try:
                ret = orig(self, *args, **options)
            except Exception as e:  # noqa: BLE001 —— 先记失败再抛
                _safe_log(name, False, safe, f"{e.__class__.__name__}: {e}")
                raise
            _safe_log(name, True, safe)
            return ret

        BaseCommand.execute = execute
        BaseCommand._cli_audit_wrapped = True
