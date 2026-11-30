from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import portal
from jiansu_logistics.forwarders.sites import DEFAULT_SITE, FORWARDERS


class Command(BaseCommand):
    help = "取消货代运单。必须 --confirm <运单号>(平台可能拒,如已收货)"

    def add_arguments(self, parser):
        parser.add_argument("--site", default=DEFAULT_SITE, choices=list(FORWARDERS))
        parser.add_argument("--sn", required=True, help="货代运单号")
        parser.add_argument("--confirm", default="", help="确认闸:原样输运单号")

    def handle(self, *args, site: str, sn: str, confirm: str, **opts):
        try:
            hit = portal.find_by_sn(site, sn)
        except portal.SessionExpired as e:
            raise CommandError(f"{e}\n先跑: fw_login --site {site}")
        if not hit:
            raise CommandError(f"{site} 查不到运单 {sn}")
        self.stdout.write(f"即将取消: {hit['运单号']} | FBA {', '.join(hit['FBA货件号列表'])} | {hit['最新轨迹']}")
        if confirm != hit["运单号"]:
            raise CommandError(f"确认闸不匹配:--confirm {hit['运单号']}")
        ok, msg = portal.cancel_shipment(site, hit["_id"])
        if not ok:
            raise CommandError(f"平台拒绝取消: {msg}")
        self.stdout.write(self.style.SUCCESS(f"已取消 {hit['运单号']} {msg}"))
