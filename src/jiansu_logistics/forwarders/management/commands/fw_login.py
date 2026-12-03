import os
import subprocess
import sys
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders.sites import DEFAULT_SITE, FORWARDERS, YDT_HOME

# 登录脚本要 playwright,项目 venv 没装 —— 用装了 playwright 的解释器
_GLOBAL_PY = Path(r"C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe")


def _login_python() -> str:
    if os.environ.get("YDT_PYTHON"):
        return os.environ["YDT_PYTHON"]
    if _GLOBAL_PY.exists():
        return str(_GLOBAL_PY)
    raise CommandError("找不到装了 playwright 的 Python:设 YDT_PYTHON 指向它")


class Command(BaseCommand):
    help = "货代平台登录:桥接 meayll-kol 的 Playwright 登录,会话存 .ydt_state.<货代>.json"

    def add_arguments(self, parser):
        parser.add_argument("--site", default=DEFAULT_SITE, choices=list(FORWARDERS))

    def handle(self, *args, site: str, **opts):
        if not (YDT_HOME / "influencers" / "ydt_portal.py").exists():
            raise CommandError(f"{YDT_HOME} 下没有 influencers/ydt_portal.py,检查 YDT_HOME")
        self.stdout.write(f"调用 {YDT_HOME} 的登录(会开浏览器,无头失败转可见窗口)…")
        # 站点 URL 由本项目传入:meayll 的站点表不用跟着加,避免两处维护
        code = subprocess.call([_login_python(), "-m", "influencers.ydt_portal",
                                "login", "--site", site, "--url", FORWARDERS[site]],
                               cwd=str(YDT_HOME))
        if code != 0:
            raise CommandError(f"登录失败(exit {code});重跑或到浏览器里手工登录后复制会话")
        self.stdout.write(self.style.SUCCESS(f"{site} 登录完成,会话已存档"))
