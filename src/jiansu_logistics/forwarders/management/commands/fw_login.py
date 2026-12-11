from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import didadi, session
from jiansu_logistics.forwarders.sites import DEFAULT_SITE, DIDADI_SITE, FORWARDERS


class Command(BaseCommand):
    help = "货代平台登录:桥接 meayll-kol 的 Playwright 登录,会话存 .ydt_state.<货代>.json"

    def add_arguments(self, parser):
        parser.add_argument("--site", default=DEFAULT_SITE,
                            choices=list(FORWARDERS) + [DIDADI_SITE])

    def handle(self, *args, site: str, **opts):
        if site == DIDADI_SITE:
            self.stdout.write("调用 Playwright 登录嘀嗒嘀…")
            try:
                didadi.STATE.unlink(missing_ok=True)
            except OSError:
                pass
            didadi.relogin()
            self.stdout.write(self.style.SUCCESS("嘀嗒嘀 登录完成,token 已存档"))
            return
        self.stdout.write("调用 Playwright 登录(会开浏览器,无头失败转可见窗口)…")
        ok, err = session.login(site)
        if not ok:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"{site} 登录完成,会话已存档"))
