import time

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import didadi, gateway, portal
from jiansu_logistics.forwarders.sites import DEFAULT_SITE, DIDADI_SITE, FORWARDERS

# 这些状态平台通常不允许取消,先拦住,别白打接口
BLOCKED_STATES = ("已收货", "转运中", "已签收", "退件", "已取消", "已发货")


class Command(BaseCommand):
    help = "取消货代运单。必须 --confirm <运单号>(平台可能拒,如已收货)"

    def add_arguments(self, parser):
        parser.add_argument("--site", default=DEFAULT_SITE,
                            choices=list(FORWARDERS) + [DIDADI_SITE])
        parser.add_argument("--sn", required=True, help="货代运单号")
        parser.add_argument("--confirm", default="", help="确认闸:原样输运单号")

    def handle(self, *args, site: str, sn: str, confirm: str, **opts):
        try:
            hit = gateway.find_by_sn(site, sn)
        except portal.SessionExpired as e:
            raise CommandError(f"{e}\n先跑: fw_login --site {site}")
        except RuntimeError as e:
            raise CommandError(f"{site}: {e}")
        if not hit:
            raise CommandError(f"{site} 查不到运单 {sn}")
        state = hit.get("最新轨迹") or ""
        self.stdout.write(f"即将取消: {hit['运单号']} | FBA {', '.join(hit['FBA货件号列表'])} | {state}")
        if "已取消" in state:
            raise CommandError(f"{hit['运单号']} 已经是「{state}」,无需重复取消")
        if any(x in state for x in BLOCKED_STATES):
            raise CommandError(
                f"{hit['运单号']} 当前状态「{state}」,平台通常不允许取消;"
                "若平台网页还能撤,直接在网页操作,否则联系货代")
        if confirm != hit["运单号"]:
            raise CommandError(f"确认闸不匹配:--confirm {hit['运单号']}")
        try:
            if site == DIDADI_SITE:
                ok, msg = didadi.cancel([hit["_id"]])
            else:
                ok, msg = portal.cancel_shipment(site, hit["_id"])
        except portal.SessionExpired as e:
            raise CommandError(f"{e}\n先跑: fw_login --site {site}")
        if not ok:
            raise CommandError(f"平台拒绝取消: {msg}")

        # 接口说成功 ≠ 真取消:回查「已取消」页签(有的平台只是受理,或根本不支持)
        for _ in range(3):
            try:
                if site == DIDADI_SITE:
                    cur = didadi.find_by_sn(hit["运单号"]) or {}
                    if "取消" in (cur.get("最新轨迹") or ""):
                        self.stdout.write(self.style.SUCCESS(
                            f"已取消 {hit['运单号']} {msg}".rstrip()))
                        return
                elif portal.is_cancelled(site, hit["运单号"]):
                    self.stdout.write(self.style.SUCCESS(
                        f"已取消 {hit['运单号']} {msg}".rstrip()))
                    return
            except portal.SessionExpired as e:
                raise CommandError(f"取消已提交,但回查时会话失效: {e}\n先 fw_login 再 fw_query 核实")
            except RuntimeError as e:
                self.stdout.write(self.style.WARNING(f"取消后回查失败: {e}"))
            time.sleep(2)
        raise CommandError(
            f"接口已接受取消,但 {hit['运单号']} 没进「已取消」页签 —— "
            "该平台可能不支持接口取消或仍在处理。去平台网页核实,必要时联系货代;"
            "别当已取消继续贴标")
