"""未挂 SKU 的报关行补挂。两条来源,都不猜:

- 本地:出处里的 FBA 号 → 计划明细 PlanItem 反查 SKU
- 在线(--online):本地对不上时,按 FBA 打领星 listShipmentBoxes 逐店铺查箱子

唯一命中才挂;同父体兄弟款(同款不同色/码)按 scan 口径每款各挂一条;
跨品类混装 / 查不到 → 只报告,等人工 products_verdict(一行的品名/HS/单价套不到别类)。
"""
import difflib
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import track_ops
from jiansu_logistics.lingxing.models import Product, Seller
from jiansu_logistics.products.models import Customs, Unclaimed
from jiansu_logistics.products.sync import (
    _same_parent, _skus_for_fba, find_fbas, is_vine_file)


def online_skus(fba: str) -> tuple[set[str], str]:
    """FBA → 箱子里的 SKU;逐店铺试,某店铺查不到箱子就换下一家。"""
    errs = []
    for seller in Seller.objects.all():
        boxes, err = track_ops.fetch_boxes(seller.sid, fba)
        if err:
            errs.append(f"{seller.name or seller.sid}: {err}")
            continue
        skus = {p["sku"] for b in boxes or [] for p in b["products"] if p.get("sku")}
        if skus:
            return skus, ""
    return set(), errs[0] if errs else "所有店铺都查不到该 FBA 的箱子"


def looks_like(name_cn: str, product_name: str) -> bool:
    """报关品名和产品名是否像同一个东西(至少共享一个字或相似度够)。
    对不上 = 文件品名和实际出货不符,挂上去会把错的 HS/单价带进发票。"""
    if not name_cn or not product_name:
        return True
    if any(ch in product_name for ch in name_cn):
        return True
    return difflib.SequenceMatcher(None, name_cn, product_name).ratio() >= 0.15


def name_hints(name_cn: str, top: int = 3) -> list[str]:
    """无 FBA 行的品名候选(只打印,不写库)。"""
    if not name_cn:
        return []
    scored = []
    for p in Product.objects.all():
        s = difflib.SequenceMatcher(None, name_cn, p.product_name).ratio()
        if name_cn in p.product_name or p.product_name in name_cn:
            s = max(s, 0.85)
        scored.append((s, p.sku, p.product_name))
    scored.sort(reverse=True)
    return [f"{sku}({name})" for _, sku, name in scored[:top]]


MERGE_FIELDS = ("name_cn", "hs_code", "material", "usage", "brand", "model",
                "price", "currency", "link", "src", "src_file", "raw_json")


def merge_into(existing: Customs, dup: Customs) -> None:
    """同一文件已有一行同 SKU 的:只补空字段,然后删重复行(唯一键 SKU 不同行并存是历史扫描残留)。"""
    for f in MERGE_FIELDS:
        if not getattr(existing, f) and getattr(dup, f):
            setattr(existing, f, getattr(dup, f))
    existing.save()


class Command(BaseCommand):
    help = "未挂 SKU 的报关行补挂:FBA 反查(本地/在线),唯一命中才挂"

    def add_arguments(self, parser):
        parser.add_argument("--online", action="store_true",
                            help="本地查不到时打领星 listShipmentBoxes(需 SOCKS 隧道)")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的可挂条数,原样输入")

    def handle(self, *args, online: bool, write: bool, confirm: str, **opts):
        attach = []  # (Customs, sku)
        for c in Customs.objects.filter(sku="").order_by("src_file"):
            fbas = find_fbas(c.src_file, c.raw_json)
            skus, why = set(), ""
            for fba in fbas:
                s = set(_skus_for_fba(fba))
                if not s and online:
                    s, err = online_skus(fba)
                    why = err
                if s:
                    skus |= s
            tag = (f"{'[VN]' if is_vine_file(c.src_file) else ''}"
                   f"{c.provider}/{c.country} {c.name_cn or '(无品名)'}")
            if len(skus) == 1:
                sku = next(iter(skus))
                p = Product.objects.filter(sku=sku).first()
                if p and not looks_like(c.name_cn, p.product_name):
                    self.stdout.write(
                        f"[疑] {tag} 计划只有 {sku}({p.product_name}),品名对不上,不自动挂")
                    continue
                attach.append((c, [sku]))
                self.stdout.write(f"[挂] {tag} → {sku}  ({Path(c.src_file).name})")
            elif skus and all(_same_parent(sorted(skus)[0], s) for s in sorted(skus)[1:]):
                attach.append((c, sorted(skus)))
                self.stdout.write(f"[展] {tag} → {len(skus)} 个同父体款: {sorted(skus)}"
                                  f"  ({Path(c.src_file).name})")
            elif skus:
                self.stdout.write(f"[多] {tag} 命中 {len(skus)} 个 SKU: {sorted(skus)}")
            elif fbas:
                self.stdout.write(f"[无] {tag} FBA {','.join(fbas)} 查不到 SKU"
                                  + (f"(最后错误 {why})" if why else ""))
            else:
                self.stdout.write(f"[猜] {tag} 无 FBA;品名候选 {name_hints(c.name_cn)}")

        if not write:
            self.stdout.write(f"\n可挂 {len(attach)} 条。写库: --write --confirm {len(attach)}")
            return
        if confirm != str(len(attach)):
            raise CommandError(f"--confirm 应原样输入可挂条数 {len(attach)},收到 {confirm!r}")
        for c, skus in attach:
            for sku in skus:
                dup = Customs.objects.filter(
                    src_file=c.src_file, sku=sku, provider=c.provider,
                    country=c.country).exclude(pk=c.pk).first()
                if dup:
                    merge_into(dup, c)
                else:
                    Customs.objects.create(
                        sku=sku, provider=c.provider, country=c.country,
                        **{f: getattr(c, f) for f in MERGE_FIELDS})
            Customs.objects.filter(pk=c.pk).delete()
            Unclaimed.objects.filter(
                key=f"customs:{Path(c.src_file).name}:{c.country}").delete()
        left = Customs.objects.filter(sku="").count()
        self.stdout.write(self.style.SUCCESS(
            f"已挂 {len(attach)} 条;报关行 {Customs.objects.count()},仍未挂 {left}"))
