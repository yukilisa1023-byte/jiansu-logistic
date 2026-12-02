"""第⑨步:自动生成发货单 spec → 库存预检 → 可选创建发货单。

默认 dry-run:只生成 spec + 预检。--write 必须 --confirm <FBA号>。
"""
import json
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops


class Command(BaseCommand):
    help = "按计划自动生成发货单 spec 并预检;--write 才创建"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--write", action="store_true", help="创建待发货发货单")
        parser.add_argument("--confirm", default="", help="创建时原样输任一 FBA 货件号")

    def handle(self, *args, plan: str, write: bool, confirm: str, **opts):
        call_command("sp_prepare", plan=plan)
        spec = Path(settings.BASE_DIR) / "data" / "sp_specs" / f"{plan}.json"
        payload = json.loads(spec.read_text(encoding="utf-8"))
        fba_ids = {r["shipment_id"] for r in payload.get("list") or []}

        try:
            call_command("sp_precheck", spec=str(spec))
        except CommandError as e:
            raise CommandError(str(e))

        if not write:
            self.stdout.write(self.style.WARNING(
                f"dry-run。确认后创建: pipeline_sp --plan {plan} --write --confirm <FBA号>"))
            return

        err = sp_ops.require_confirm(confirm, fba_ids)
        if err:
            raise CommandError(err)
        call_command("sp_create", spec=str(spec), confirm=confirm)
        self.stdout.write("下一步: 采购 lockStock 配货完成后 → pipeline_send --sn <SP单号>")
