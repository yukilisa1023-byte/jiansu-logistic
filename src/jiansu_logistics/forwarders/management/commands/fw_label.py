from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import gateway, portal
from jiansu_logistics.forwarders.sites import DEFAULT_SITE, DIDADI_SITE, FORWARDERS


class Command(BaseCommand):
    help = "下载货代系统标签(按运单号;下单后立刻可下,不用等收货)"

    def add_arguments(self, parser):
        parser.add_argument("--site", default=DEFAULT_SITE,
                            choices=list(FORWARDERS) + [DIDADI_SITE])
        parser.add_argument("--sn", required=True, help="货代运单号,逗号分隔")
        parser.add_argument("--plan", default="", help="批次号;给了就按计划子目录存")

    def handle(self, *args, site: str, sn: str, plan: str, **opts):
        sns = [s.strip() for s in sn.split(",") if s.strip()]
        try:
            ids = []
            for s in sns:
                hit = gateway.find_by_sn(site, s)
                if not hit:
                    raise CommandError(f"{site} 查不到运单 {s}")
                ids.append(hit["_id"])
            out_dir = Path(settings.BASE_DIR) / "data" / "fw_labels" / site
            if plan:
                out_dir = out_dir / plan
            path, err = gateway.download_labels(site, ids, out_dir)
        except portal.SessionExpired as e:
            raise CommandError(f"{e}\n先跑: fw_login --site {site}")
        if err:
            raise CommandError(err)
        self.stdout.write(self.style.SUCCESS(f"标签已存: {path}"))
