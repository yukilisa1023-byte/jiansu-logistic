from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import gateway, portal
from jiansu_logistics.forwarders.sites import DEFAULT_SITE, FORWARDERS, DIDADI_SITE


class Command(BaseCommand):
    help = "查货代平台运单(按 FBA 货件号或运单号),含逐箱追踪码"

    def add_arguments(self, parser):
        parser.add_argument("--site", default=DEFAULT_SITE,
                            choices=list(FORWARDERS) + [DIDADI_SITE])
        parser.add_argument("--fba", default="", help="FBA 货件号")
        parser.add_argument("--sn", default="", help="货代运单号")

    def handle(self, *args, site: str, fba: str, sn: str, **opts):
        if not fba and not sn:
            raise CommandError("给 --fba 或 --sn")
        try:
            if fba:
                rows = gateway.find_by_fba(site, fba)
                if not rows:
                    self.stdout.write(f"{site} 查不到 {fba}(模糊搜后精确比对)")
                    return
                for r in rows:
                    self.stdout.write(
                        f"{r['运单号']} | FBA {', '.join(r['FBA货件号列表'])} | "
                        f"{r['服务']} | {r['国家']} {r['邮编']} | {r['箱数']} 箱 | "
                        f"{r['最新轨迹']}")
                    boxes = gateway.box_tracking_map(site, r["运单号"], row_id=r.get("_id"))
                    if boxes is None:
                        self.stdout.write("   (还没出逐箱追踪码,或箱明细解析失败)")
                    for box, code in (boxes or {}).items():
                        self.stdout.write(f"   {box} <- {code or '(未出单号)'}")
            else:
                hit = gateway.find_by_sn(site, sn)
                if not hit:
                    raise CommandError(f"{site} 查不到运单 {sn}")
                boxes = gateway.box_tracking_map(site, sn, row_id=hit.get("_id"))
                self.stdout.write(f"{hit['运单号']} | FBA {', '.join(hit['FBA货件号列表'])} | {hit['最新轨迹']}")
                for box, code in (boxes or {}).items():
                    self.stdout.write(f"   {box} <- {code or '(未出单号)'}")
        except portal.SessionExpired as e:
            raise CommandError(f"{e}\n先跑: fw_login --site {site}")
        except RuntimeError as e:
            raise CommandError(str(e))
