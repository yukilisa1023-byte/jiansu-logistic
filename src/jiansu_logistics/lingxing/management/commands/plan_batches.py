import json
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from jiansu_logistics.lingxing import sta_ops


class Command(BaseCommand):
    help = "第①步前置:按 国家+渠道 出分批提案,写 data/sta_batches/*.json。不建任何东西"

    def add_arguments(self, parser):
        parser.add_argument("--plan", default="", help="只看一个批次 RP…(只出提案,仍不建)")

    def handle(self, *args, plan: str, **opts):
        items = sta_ops.clean_items()
        if plan:
            items = [it for it in items if it.plan.seq == plan]
        if not items:
            self.stdout.write("没有待建 STA 的干净计划行(先跑 sync_master 刷新计划,或确实没有)")
            return
        # 规则:一张计划 = 一个国家 + 一个目标仓。混国家计划要提示运营去拆,不硬分
        nations_by_plan: dict[str, set] = {}
        for it in items:
            nations_by_plan.setdefault(it.plan.seq, set()).add(it.nation or "?")
        for seq, nations in nations_by_plan.items():
            if len(nations) > 1:
                self.stdout.write(self.style.WARNING(
                    f"!! 批次 {seq} 混了多个国家 {sorted(nations)} —— "
                    "让运营按 国家+目标仓 拆批次,别在一张计划里装多批"))

        batches = sta_ops.propose_batches(items)
        out_dir = Path(settings.BASE_DIR) / "data" / "sta_batches"
        out_dir.mkdir(parents=True, exist_ok=True)

        for i, batch in enumerate(batches, 1):
            self.stdout.write(
                f"== 批次{i}: {batch['nation']} | 渠道 {batch['channel_name']}"
                f"({batch['channel_id']}) | {len(batch['lines'])} 行 | 店铺 {batch['sids']}"
            )
            for r in batch["lines"]:
                self.stdout.write(f"   {r.plan.seq} isp={r.isp_id} {r.sku} 数量{r.quantity}")
            if batch.get("error"):
                self.stdout.write(self.style.ERROR(f"   !! 不出提案文件: {batch['error']}"))
                continue
            try:
                payload = sta_ops.batch_to_payload(batch)
            except ValueError as e:
                self.stdout.write(self.style.ERROR(f"   !! {e}"))
                continue
            safe = re.sub(r"[^\w一-鿿-]+", "_", f"{batch['nation']}_{batch['channel_name']}")
            f = out_dir / f"batch{i}_{safe}.json"
            f.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            self.stdout.write(f"   提案已写 {f}")
            self.stdout.write(f"   人工核查后: sta_create --file {f} --confirm {payload['batch_key']}")

        self.stdout.write(self.style.SUCCESS(
            f"共 {len(batches)} 批;只出文件,未调用领星任何写接口"))
