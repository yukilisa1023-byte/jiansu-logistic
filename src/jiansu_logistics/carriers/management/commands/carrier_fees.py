"""从时效对比工作簿导入各物流商的「单票操作费」。

用法:
    uv run python manage.py carrier_fees --file "D:\\...\\德国物流时效性对比-20261123.xlsx"
可重复跑;工作簿里有值的会覆盖 Carrier.op_fee,查不到的物流商打印出来人工处理。
"""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

try:
    from openpyxl import load_workbook
except ImportError:  # pragma: no cover
    load_workbook = None

from jiansu_logistics.carriers.services import carrier_for_name


def fees_from_workbook(path: Path) -> dict[str, Decimal]:
    wb = load_workbook(path, data_only=True)
    out: dict[str, Decimal] = {}
    conflicts: list[tuple[str, Decimal, Decimal]] = []
    for name in wb.sheetnames:
        ws = wb[name]
        header, ci, fi = None, None, None
        for row in ws.iter_rows(values_only=True):
            vals = [str(v).strip() if v is not None else "" for v in row]
            if "物流商" in vals and any("操作费" in x for x in vals):
                header = vals
                ci = vals.index("物流商")
                fi = next(i for i, x in enumerate(vals) if "操作费" in x)
                continue
            if header is None or ci is None or len(vals) <= max(ci, fi):
                continue
            carrier, fee = vals[ci], vals[fi]
            if not carrier or not fee:
                continue
            try:
                val = Decimal(fee)
            except InvalidOperation:
                continue
            if carrier in out and out[carrier] != val:
                conflicts.append((carrier, out[carrier], val))
                continue
            out[carrier] = val
    for carrier, a, b in conflicts:
        out.pop(carrier, None)
        print(f"[冲突] {carrier}: 多个 sheet 操作费不一致 {a} / {b},不自动落库")
    return out


class Command(BaseCommand):
    help = "从时效工作簿导入物流商单票操作费"

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, file: str, dry_run: bool, **opts):
        if load_workbook is None:
            raise CommandError("没装 openpyxl")
        path = Path(file)
        if not path.is_file():
            raise CommandError(f"文件不存在: {path}")
        fees = fees_from_workbook(path)
        if not fees:
            raise CommandError("工作簿里没找到「物流商 / 操作费」表头")
        updated, missing = 0, []
        for name, fee in sorted(fees.items()):
            carrier = carrier_for_name(name)
            if not carrier:
                missing.append(name)
                continue
            self.stdout.write(f"{carrier.name}: 操作费 {fee}")
            if not dry_run:
                carrier.op_fee = fee
                carrier.save(update_fields=["op_fee"])
            updated += 1
        if missing:
            self.stdout.write(self.style.WARNING("没匹配到物流商档案: " + "、".join(missing)))
        self.stdout.write(self.style.SUCCESS(
            f"{'试跑' if dry_run else '已更新'} {updated}/{len(fees)} 家"))
