"""一键推进全流程(发货段):建单 → 辅料 → 分配 → 实际费 → 四项闸 → 发货。

供页面「自动推进」调用;任一步失败即停,由页面渲染报错页。
已有发货单直接续跑,不重复建单;--no-send 只演练到发货闸。
"""
import json
import time
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

SPEC_DIR = Path(settings.BASE_DIR) / "data" / "sp_specs"


class Command(BaseCommand):
    help = "一键推进全流程:建单→辅料→分配→实际费→追踪/四项闸→发货"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True)
        parser.add_argument("--no-send", action="store_true",
                            help="四项齐后不发货,只演练到闸口")

    def handle(self, *args, plan: str, no_send: bool = False, **opts):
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

        # 分配库存(待配货→待发货)
        if (detail or {}).get("status") == -1:
            log(f"{sn} 分配库存…")
            call_command("sp_allocate", sn=sn, write=True, confirm=sn,
                         stdout=self.stdout, stderr=self.stderr)

        # 实际费用(发货四项闸要求)
        detail, err = sp_ops.client.call(sp_ops.DETAIL, {"shipment_sn": sn})
        if err:
            raise CommandError(f"读 {sn} 失败: {err}")
        actual = (((detail or {}).get("head_logistics_list") or {})
                  .get("actual_expenses_list") or {})
        if not actual.get("logistics_fee"):
            log(f"{sn} 回填实际费用…")
            call_command("sp_actual_fee", sn=sn, write=True, confirm=sn,
                         stdout=self.stdout, stderr=self.stderr)

        # 四项闸 + 追踪硬闸(逐箱码不齐不发,同 ship_auto 口径)
        ready, skipped, rerr = sp_ops.ready_shipment_nos([sn])
        if rerr:
            raise CommandError(rerr)
        if not ready:
            raise CommandError(f"{sn} 四项未齐: " + "; ".join(skipped))
        fbas = sorted({x.get("shipment_id") for b in (detail or {}).get("box_list") or []
                       for x in b.get("box_skus") or [] if x.get("shipment_id")})
        from jiansu_logistics.lingxing.management.commands.ship_auto import (
            live_tracking_ok,
        )
        if not live_tracking_ok(plan, fbas):
            raise CommandError(
                f"{sn} 追踪未完成(货代运单/逐箱码不齐),先去追踪页回填再发货")
        if no_send:
            log(f"{sn} 四项齐全,停在发货闸(未发货)"
                f"(总用时 {time.time() - t0:.1f}s)")
            return
        log(f"{sn} 四项齐全,发货…")
        call_command("sp_send", sn=sn, confirm=sn,
                     stdout=self.stdout, stderr=self.stderr)
        log(f"完成:{sn} 已发货(总用时 {time.time() - t0:.1f}s)")
