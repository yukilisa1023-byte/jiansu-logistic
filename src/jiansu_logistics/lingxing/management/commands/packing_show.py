from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import packing_ops


class Command(BaseCommand):
    help = "第②步:查看发货计划对应的 STA 装箱现状(只读)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="发货计划号 RP…")

    def handle(self, *args, plan: str, **opts):
        link, err = packing_ops.sta_link(plan)
        if err:
            raise CommandError(err)
        cur, err = packing_ops.capture(link["sid"], link["inbound_plan_id"])
        if err:
            raise CommandError(err)
        self.stdout.write(f"计划 {plan} | sid={link['sid']} | inboundPlanId={link['inbound_plan_id']}")
        self.stdout.write("包装组计划量:")
        for s in cur["skus"]:
            self.stdout.write(f"  {s['msku']}: {s['quantity']} ({s['labelOwner']}/{s['prepOwner']})")
        for g in cur["packageGroupings"]:
            self.stdout.write(f"包装组 {g['packingGroupId']}: {len(g['boxes'])} 箱")
            for b in g["boxes"]:
                d, w = b["dimensions"], b["weight"]
                items = ", ".join(f"{i['msku']}×{i['quantity']}" for i in b["items"])
                self.stdout.write(
                    f"  {b['boxName']} {d['length']}×{d['width']}×{d['height']}cm "
                    f"{w['value']}kg | {items}")
        archive = packing_ops.load_archive(plan)
        if archive:
            self.stdout.write(f"本地归档: {packing_ops.archive_path(plan)} 已保存 {len(archive['boxes'])} 箱")
