"""一键推进:发货计划 → 生成发货单(建单 + 补全辅料)为止。

不自动分配库存、不自动发货;分配/发货仍由后续人工或单独命令决定。
任何一步失败立即抛出,由页面渲染报错页。已有发货单直接续跑不掉单。
"""
import json
import time
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

SPEC_DIR = Path(settings.BASE_DIR) / "data" / "sp_specs"


class Command(BaseCommand):
    help = "一键推进:发货计划 → 生成发货单(建单+补全辅料);不分配不发货"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True)

    def handle(self, *args, plan: str, **opts):
        t0 = time.time()
        from jiansu_logistics.lingxing import sp_ops

        def log(msg):
            self.stdout.write(msg)

        sns, err = sp_ops.plan_shipment_sns(plan)
        if err:
            raise CommandError(f"查 {plan} 关联发货单失败: {err}")
        if not sns:
            # 1) 生成清单 + 库存闸 + 建单
            log("生成发货清单…")
            call_command("sp_prepare", plan=plan, stdout=self.stdout,
                         stderr=self.stderr)
            spec = SPEC_DIR / f"{plan}.json"
            payload = json.loads(spec.read_text(encoding="utf-8"))
            fbas = sorted({r["shipment_id"] for r in payload.get("list") or []
                           if r.get("shipment_id")})
            if not fbas:
                raise CommandError("发货清单没有 FBA 行")
            call_command("sp_precheck", spec=str(spec), stdout=self.stdout,
                         stderr=self.stderr)
            call_command("sp_create", spec=str(spec), confirm=",".join(fbas),
                         stdout=self.stdout, stderr=self.stderr)
            sns, err = sp_ops.plan_shipment_sns(plan)
            if err or not sns:
                raise CommandError(f"建单后查不到发货单: {err or '无关联'}")
        sn = sns[0]
        if len(sns) > 1:
            raise CommandError(f"{plan} 关联多张发货单 {sns},人工确认")

        detail, err = sp_ops.client.call(sp_ops.DETAIL, {"shipment_sn": sn})
        if err:
            raise CommandError(f"读 {sn} 失败: {err}")
        if (detail or {}).get("status") == 1:
            log(f"{sn} 已发货,无需推进")
            return

        if not (detail or {}).get("auxs"):
            log(f"{sn} 未关联辅料,自动填写…")
            call_command("sp_aux_fill", sn=sn, write=True, confirm=sn,
                         stdout=self.stdout, stderr=self.stderr)

        detail, err = sp_ops.client.call(sp_ops.DETAIL, {"shipment_sn": sn})
        if err:
            raise CommandError(f"读 {sn} 失败: {err}")
        if not (detail or {}).get("auxs"):
            raise CommandError(f"{sn} 辅料仍为空,生成未完成")
        status = (detail or {}).get("status_name") or (detail or {}).get("status")
        log(f"完成:{sn} 发货单已生成({status}),后续分配/发货走各自闸口"
            f"(总用时 {time.time() - t0:.1f}s)")
