"""已挂报关行的品名/HS/单价,按原始表里的申报行重新对齐。

同父体展开时每个 SKU 抄的都是首行数据,但原表里其实每款一行
(如假睫毛文件有 粉三/黑三/粉二/黑二 四行)。这里拿 SKU 的领星产品名
对表内各申报行打分,唯一最高且 >=0.3 才改;平局/太低 → 留人工。
"""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing.models import Product
from jiansu_logistics.products.extraction import scan_items
from jiansu_logistics.products.models import Customs
from jiansu_logistics.products.management.commands.customs_attach import (
    ITEM_FIELDS, fields_for, name_score)

MIN_SCORE = 0.3
MARGIN = 0.15  # 新行要比旧行明显更像才改,防止箱子匹配结果/同价行被模糊品名覆盖

COLORS = {"黑": "black", "粉": "pink", "白": "white", "蓝": "blue", "红": "red",
          "绿": "green", "灰": "gray", "紫": "purple", "橙": "orange",
          "银": "silver", "金": "gold"}
CN_NUM = {"二": "2", "三": "3", "四": "4", "五": "5"}


def _feats(text: str) -> tuple[set[str], set[str]]:
    t = (text or "").lower()
    cols = {c for c, en in COLORS.items() if c in t or en in t}
    nums = {CN_NUM.get(ch, ch) for ch in t if ch.isdigit() or ch in CN_NUM}
    return cols, nums


def row_score(row_name: str, product_name: str) -> float:
    """在基础相似度上加减颜色/数字(层数、件数)特征:款式行之间靠这些区分。"""
    s = name_score(row_name, product_name)
    rc, rn = _feats(row_name)
    pc, pn = _feats(product_name)
    if rc and pc:
        s += 0.15 if rc & pc else -0.25
    if rn and pn:
        s += 0.1 if rn & pn else -0.15
    return s


def _num(v):
    try:
        return Decimal(v).normalize() if v is not None else None
    except (InvalidOperation, TypeError, ValueError):
        return None


class Command(BaseCommand):
    help = "已挂报关行按原始表逐行对齐品名/HS/单价(同父体展开抄首行的问题)"

    def add_arguments(self, parser):
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的可改条数,原样输入")

    def handle(self, *args, write: bool, confirm: str, **opts):
        files = (Customs.objects.exclude(src_file="").exclude(sku="")
                 .values_list("src_file", flat=True).distinct())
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
            for c in Customs.objects.filter(src_file=sf).exclude(sku=""):
                prod = Product.objects.filter(sku=c.sku).first()
                if not prod:
                    continue
                scored = sorted(
                    ((row_score(it.get("name_cn") or "", prod.product_name), i)
                     for i, it in enumerate(items)), reverse=True)
                best, bi = scored[0]
                old = row_score(c.name_cn or "", prod.product_name)
                if best < MIN_SCORE or best < old + MARGIN:
                    continue
                # 并列最高(多行同值重复不算并列)→ 不猜
                best_rows = {(items[i].get("name_cn"), items[i].get("hs_code"),
                              _num(items[i].get("price")))
                             for v, i in scored if v == best}
                if len(best_rows) > 1:
                    continue
                it = items[bi]
                cur = (c.name_cn, c.hs_code, _num(c.price))
                new = (it.get("name_cn") or "", it.get("hs_code") or "", _num(it.get("price")))
                if cur == new:
                    continue
                changes.append((c, it))
                self.stdout.write(
                    f"[改] {c.provider}/{c.country} {c.sku}  "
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
