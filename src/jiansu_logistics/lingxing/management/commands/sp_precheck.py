import json

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops


class Command(BaseCommand):
    help = "按 spec JSON 做本地库存预检。缺货必须停机报人"

    def add_arguments(self, parser):
        parser.add_argument("--spec", required=True, help="JSON 文件路径(读 list[].sku/num)")

    def handle(self, *args, spec: str, **opts):
        try:
            payload = json.loads(open(spec, encoding="utf-8").read())
        except (OSError, json.JSONDecodeError) as e:
            raise CommandError(f"读 spec 失败: {e}")
        items = [{"sku": r["sku"], "num": r.get("num") or 0} for r in payload.get("list") or []]
        if not items:
            raise CommandError("spec 里 list 为空")
        gaps, notes = sp_ops.stock_audit(
            items, wid=payload.get("sys_wid") or payload.get("wid"))
        if gaps:
            lines = "\n".join(
                f"  {'辅料 ' if g.get('kind') == 'aux' else ''}{g['sku']}: "
                f"需 {g['need']}, 可用 {g['available']},"
                f" 锁定 {g.get('locked', 0)}, 缺 {g['gap']}" for g in gaps
            )
            goods = any(g.get("kind") != "aux" for g in gaps)
            aux = any(g.get("kind") == "aux" for g in gaps)
            hint = []
            if goods:
                hint.append("商品缺货 → 领星 库存管理补货/调拨到发货仓")
            if aux:
                hint.append("辅料缺货 → 领星 商品管理(辅料关联)/库存 补料")
            raise CommandError(
                "库存不足,停止:\n" + lines + "\n先补货,别绕道\n"
                + "\n".join(hint)
                + "\n补完刷新页面: /lingxing/checkup/?plan=<批次号> 复检")
        for note in notes:
            self.stdout.write(self.style.WARNING(note))
        self.stdout.write(self.style.SUCCESS(
            f"本地库存足够(SKU {len(items)} 行);可用不足由锁定补足的已提示;"
            "权威判定以 lockStock 返回为准"))
