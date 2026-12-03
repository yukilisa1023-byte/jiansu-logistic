"""已挂报关行的品名/HS/单价,按原始表的申报行重新对齐。

同父体展开时每个 SKU 抄的都是首行数据,但原表里其实每款一行
(如假睫毛文件有 粉三/黑三/粉二/黑二 四行)。

对齐只用装箱数据:箱号+申报数量 → 领星箱内 SKU(match_file)。
无唯一命中就跳过报人工;不按品名相似度猜。
"""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.products.extraction import scan_items
from jiansu_logistics.products.models import Customs
from jiansu_logistics.products.management.commands.customs_attach import (
    ITEM_FIELDS, fields_for, fetch_products, match_file)
from jiansu_logistics.products.sync import find_fbas


def _num(v):
    try:
        return Decimal(v).normalize() if v is not None else None
    except (InvalidOperation, TypeError, ValueError):
        return None


class Command(BaseCommand):
    help = "已挂报关行按原始表逐行对齐品名/HS/单价(同父体展开抄首行的问题)"

    def add_arguments(self, parser):
        parser.add_argument("--online", action="store_true",
                            help="按箱号+申报数量对领星装箱数据(必需)")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的可改条数,原样输入")

    def handle(self, *args, online: bool, write: bool, confirm: str, **opts):
        if not online:
            raise CommandError("必须加 --online:按装箱数据(箱号+申报数量)对齐;"
                               "品名相似度兜底已停用")
        files = (Customs.objects.exclude(src_file="").exclude(sku="")
                 .values_list("src_file", flat=True).distinct())
        prod_cache: dict[str, list] = {}
        changes = []  # (Customs, item)
        for sf in files:
            p = Path(sf)
            if not p.exists():
                continue
            try:
                items = scan_items(p, "")
            except Exception as e:  # 坏文件可跳过,不中断整批
                self.stdout.write(f"[跳过] {p.name}: {e}")
                continue
            if not items:
                continue
            mapping: dict[str, dict] = {}
            if online:
                prods = []
                for fba in find_fbas(sf, None):
                    if fba not in prod_cache:
                        prod_cache[fba] = fetch_products(fba)
                    prods += prod_cache[fba]
                if prods:
                    mapping, _ = match_file(items, prods)
            for c in Customs.objects.filter(src_file=sf).exclude(sku=""):
                if c.sku not in mapping:
                    self.stdout.write(
                        f"[跳过] {c.provider}/{c.country} {c.sku}: 无装箱数据唯一命中,"
                        "不按品名猜")
                    continue
                it = mapping[c.sku]
                cur = (c.name_cn, c.hs_code, _num(c.price))
                new = (it.get("name_cn") or "", it.get("hs_code") or "",
                       _num(it.get("price")))
                if cur != new:
                    changes.append((c, it))
                    self.stdout.write(
                        f"[箱改] {c.provider}/{c.country} {c.sku}  "
                        f"{cur[0]}/{cur[1]}/{cur[2]} → {new[0]}/{new[1]}/{new[2]}")

        if not write:
            self.stdout.write(f"\n可改 {len(changes)} 条。写库: --write --confirm {len(changes)}")
            return
        if confirm != str(len(changes)):
            raise CommandError(f"--confirm 应原样输入可改条数 {len(changes)},收到 {confirm!r}")
        for c, it in changes:
            fields = fields_for(c, it)
            fields.pop("src_file", None)
            # 逐行对齐是整行替换,空字段也覆盖(该行就是这一款的申报)
            for f in ITEM_FIELDS:
                fields[f] = it.get(f) or ""
            fields["price"] = it.get("price")
            Customs.objects.filter(pk=c.pk).update(**fields)
        self.stdout.write(self.style.SUCCESS(f"已改 {len(changes)} 条"))
