"""追踪回填:从货代平台查逐箱追踪码 → 回填领星。

默认 dry-run,只查/打印;--write 才写,且必须 --confirm <批次号>。
"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import portal
from jiansu_logistics.forwarders.sites import site_for_provider, unknown_site_hint
from jiansu_logistics.lingxing import packing_ops, sp_ops, sta_ops, track_ops
from jiansu_logistics.products.invoice_ops import plan_context, plan_provider


def ready_pairs(box_map: dict) -> list[dict]:
    return [{"box_id": box, "tracking_id": code}
            for box, code in (box_map or {}).items() if code]


class Command(BaseCommand):
    help = "查货代逐箱追踪码并回填领星(默认 dry-run)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--write", action="store_true", help="回填领星")
        parser.add_argument("--confirm", default="", help="写库时原样输批次号")

    def handle(self, *args, plan: str, write: bool, confirm: str, **opts):
        link, err = packing_ops.sta_link(plan)
        if err:
            raise CommandError(err)
        detail, err = sta_ops.fetch_detail(link["sid"], link["inbound_plan_id"])
        if err:
            raise CommandError(f"读 STA 详情失败: {err}")
        ships = [{"fba": s.get("shipmentConfirmationId"), "ship_id": s.get("shipmentId")}
                 for s in (detail or {}).get("shipmentList") or []
                 if s.get("shipmentConfirmationId")]
        if not ships:
            raise CommandError("STA 里没有 FBA 货件")

        todo = []
        for s in ships:
            provider = self._provider(plan, s["fba"])
            site = site_for_provider(provider)
            if not site:
                raise CommandError(f"{s['fba']}: {unknown_site_hint(provider)}")
            try:
                rows = portal.find_by_fba(site, s["fba"])
            except portal.SessionExpired as e:
                raise CommandError(f"{e}\n先跑: fw_login --site {site}")
            if not rows:
                self.stdout.write(f"{s['fba']} @ {site}: 货代平台查不到,可能还没下单")
                continue
            sn = rows[0]["运单号"]
            boxes = portal.box_tracking_map(site, sn)
            pairs = ready_pairs(boxes)
            if not pairs:
                self.stdout.write(f"{s['fba']} {sn}: 还没出逐箱追踪码")
                continue
            if len(pairs) < len(boxes or {}):
                self.stdout.write(self.style.WARNING(
                    f"{s['fba']} {sn}: {len(pairs)}/{len(boxes)} 箱有码,缺的等下轮"))
            self.stdout.write(f"{s['fba']} {sn}:")
            for p in pairs:
                self.stdout.write(f"  {p['box_id']} <- {p['tracking_id']}")
            todo.append({**s, "site": site, "sn": sn, "pairs": pairs})

        if not todo:
            self.stdout.write(self.style.WARNING("没有可回填的追踪码"))
            return
        if not write:
            self.stdout.write(self.style.WARNING(
                f"dry-run。写入加 --write --confirm {plan}"))
            self.stdout.write(f"回填后生成发货单: pipeline_sp --plan {plan}")
            return
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        for t in todo:
            data, err = track_ops.upload_track(plan, t["ship_id"], t["fba"],
                                               pairs=t["pairs"])
            if err:
                raise CommandError(f"{t['fba']} 回填失败: {err}")
            self.stdout.write(self.style.SUCCESS(f"{t['fba']} 已回填;返回 {data}"))
        self.stdout.write("注意:开放接口读不回追踪码,去领星页面人工核一次")
        self.stdout.write(f"下一步: 生成发货单 → pipeline_sp --plan {plan}")

    def _provider(self, plan: str, fba: str) -> str:
        ctx, _ = plan_context(plan, fba)
        return (ctx or {}).get("provider") or plan_provider(plan)
