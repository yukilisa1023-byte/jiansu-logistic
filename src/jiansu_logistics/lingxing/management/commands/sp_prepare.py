import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops


class Command(BaseCommand):
    help = "第⑨步前置:按已确认分仓方案自动生成发货单 spec(不调用任何写接口)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")

    def handle(self, *args, plan: str, **opts):
        payload, err = sp_ops.prepare_spec(plan)
        if err:
            raise CommandError(err)
        out_dir = Path(settings.BASE_DIR) / "data" / "sp_specs"
        out_dir.mkdir(parents=True, exist_ok=True)
        f = out_dir / f"{plan}.json"
        f.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        self.stdout.write(f"发货清单已生成 {f}({len(payload['list'])} 行)")
        self.stdout.write(f"  箱 {len(payload.get('box_list') or [])} 个 / 仓库 {payload.get('sys_wid')}")
        for r in payload["list"]:
            self.stdout.write(f"  {r['shipment_id']} {r['sku']} ({r['fulfillment_network_sku']}) ×{r['num']}")
        self.stdout.write(f"核对后: sp_precheck --spec {f} → sp_create --spec {f} --confirm <FBA号>")
