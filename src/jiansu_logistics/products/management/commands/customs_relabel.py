"""已挂报关行的品名/HS/单价,按原始表的申报行重新对齐。

同父体展开时每个 SKU 抄的都是首行数据,但原表里其实每款一行
(如假睫毛文件有 粉三/黑三/粉二/黑二 四行)。

对齐顺序(都靠数据,不猜):
- `--online`:箱号+申报数量 → 领星箱内 SKU(match_file),发票行和装箱就是同一票的两面
- 兜底:SKU 的领星产品名对表内各行打分(颜色/数字特征加权),唯一最高且高 0.15 才改
"""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing.models import Product
from jiansu_logistics.products.extraction import scan_items
from jiansu_logistics.products.models import Customs
from jiansu_logistics.products.management.commands.customs_attach import (
    ITEM_FIELDS, fields_for, fetch_products, looks_like, match_file,
    name_score)
from jiansu_logistics.products.sync import find_fbas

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
        parser.add_argument("--online", action="store_true",
                            help="按箱号+申报数量对领星箱子,箱子映射优先于品名打分")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的可改条数,原样输入")

    def handle(self, *args, online: bool, write: bool, confirm: str, **opts):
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
                    names = {x.sku: x.product_name
                             for x in Product.objects.filter(sku__in=mapping)}
                    for s in [s for s, it in mapping.items()
                              if names.get(s) and not looks_like(
                                  it.get("name_cn") or "", names[s])]:
                        self.stdout.write(f"[疑] {p.name} {s}: 箱子对上但品名 "
                                          f"{mapping.pop(s).get('name_cn')} 对不上,不动")
            for c in Customs.objects.filter(src_file=sf).exclude(sku=""):
                proc = Product.objects.filter(sku=c.sku).first()
                if c.sku in mapping:
                    it = mapping[c.sku]
                    cur = (c.name_cn, c.hs_code, _num(c.price))
                    new = (it.get("name_cn") or "", it.get("hs_code") or "",
                           _num(it.get("price")))
                    if cur != new:
                        changes.append((c, it))
                        self.stdout.write(
                            f"[箱改] {c.provider}/{c.country} {c.sku}  "
                            f"{cur[0]}/{cur[1]}/{cur[2]} → {new[0]}/{new[1]}/{new[2]}")
                    continue
                if not proc:
                    continue
                scored = sorted(
                    ((row_score(it.get("name_cn") or "", proc.product_name), i)
                     for i, it in enumerate(items)), reverse=True)
                best, bi = scored[0]
                old = row_score(c.name_cn or "", proc.product_name)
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
