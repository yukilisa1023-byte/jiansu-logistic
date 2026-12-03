"""未挂 SKU 的报关行补挂。三级来源,都不猜:

- 箱子逐行(--online,--primary):报关表逐行解析(品名/HS/单价 + 行内箱号 + 申报数量),
  对领星 listShipmentBoxes 的箱内 SKU/数量做唯一匹配 —— 混款票、多 FBA 混单票都靠这个
- 本地:出处里的 FBA → 计划明细 PlanItem 反查 SKU;多 SKU 只用产品库精确同名
- 匹配不到 → 只报告,等人工 products_verdict;不按品名相似度/前缀猜。
"""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import track_ops
from jiansu_logistics.lingxing.models import Seller
from jiansu_logistics.products.extraction import scan_items
from jiansu_logistics.products.models import Customs, Unclaimed
from jiansu_logistics.products.sync import (
    _skus_for_fba, exact_sku_by_name, find_fbas, is_vine_file)


def _dec(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None


def online_skus(fba: str) -> tuple[set[str], str]:
    """FBA → 箱子里的 SKU。多店铺结果必须一致;不一致就不判,不取第一家。"""
    errs, found = [], []
    for seller in Seller.objects.all():
        boxes, err = track_ops.fetch_boxes(seller.sid, fba)
        if err:
            errs.append(f"{seller.name or seller.sid}: {err}")
            continue
        skus = {p["sku"] for b in boxes or [] for p in b["products"] if p.get("sku")}
        if skus:
            found.append(skus)
    if not found:
        return set(), errs[0] if errs else "所有店铺都查不到该 FBA 的箱子"
    if len({frozenset(s) for s in found}) > 1:
        return set(), f"多个店铺都查到该 FBA 且 SKU 不一致: {found} —— 人工确认"
    return found[0], ""


def fetch_products(fba: str) -> list[dict]:
    """FBA → 箱内明细 [{sku, qty, box}];多店铺不一致返回空,不猜。"""
    found = []
    for seller in Seller.objects.all():
        boxes, err = track_ops.fetch_boxes(seller.sid, fba)
        if err:
            continue
        prods = [{"sku": p["sku"], "qty": _dec(p.get("quantity")),
                  "box": (b.get("box_id") or "").upper()}
                 for b in boxes or [] for p in b["products"] if p.get("sku")]
        if prods:
            found.append(prods)
    if not found:
        return []
    if any(f != found[0] for f in found[1:]):
        return []
    return found[0]


def match_file(items: list[dict], prods: list[dict]) -> tuple[dict, list]:
    """报关表逐行 → {sku: item}。

    一行 = 一个产品:行内箱号缩小箱子,申报数量必须**唯一命中**一个 SKU。
    数量撞车/没箱号对不上 → 不算匹配,交人工;不做合计分摊、不按品名猜。
    """
    result: dict[str, dict] = {}
    assigned: set[int] = set()
    for it in items:
        if it.get("qty") is None:
            continue
        box = (it.get("box_no") or "").upper()
        ps = [p for p in prods if p["box"] == box] if box else prods
        cand = [p for p in ps if p["qty"] == it["qty"]]
        skus = sorted({p["sku"] for p in cand})
        if len(skus) == 1:
            result.setdefault(skus[0], it)
            assigned.add(id(it))
    bad = [(it.get("name_cn") or "?", "数量/箱号不能唯一命中")
           for it in items if id(it) not in assigned]
    return result, bad


MERGE_FIELDS = ("name_cn", "hs_code", "material", "usage", "brand", "model",
                "price", "currency", "link", "src", "src_file", "raw_json")
ITEM_FIELDS = ("name_cn", "hs_code", "material", "usage", "brand", "model",
               "currency", "link")


def fields_for(c: Customs, item: dict | None) -> dict:
    fields = {f: getattr(c, f) for f in MERGE_FIELDS}
    if item:
        for f in ITEM_FIELDS:
            if item.get(f):
                fields[f] = item[f]
        if item.get("price") is not None:
            fields["price"] = item["price"]
        fields["raw_json"] = {"header": item["header"], "data": item["data"]}
    return fields


def _fill_blank(existing: Customs, fields: dict) -> None:
    for f, v in fields.items():
        if not getattr(existing, f) and v:
            setattr(existing, f, v)
    existing.save()


class Command(BaseCommand):
    help = "未挂 SKU 的报关行补挂:箱子逐行匹配(--online)/FBA 反查,唯一命中才挂"

    def add_arguments(self, parser):
        parser.add_argument("--online", action="store_true",
                            help="打领星 listShipmentBoxes 逐行匹配箱子(需 SOCKS 隧道)")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的可挂条数,原样输入")

    def handle(self, *args, online: bool, write: bool, confirm: str, **opts):
        attach = []  # (Customs, [(sku, item|None)])
        item_cache: dict[str, list] = {}
        prod_cache: dict[str, list] = {}
        for c in Customs.objects.filter(sku="").order_by("src_file"):
            fbas = find_fbas(c.src_file, c.raw_json)
            tag = (f"{'[VN]' if is_vine_file(c.src_file) else ''}"
                   f"{c.provider}/{c.country} {c.name_cn or '(无品名)'}")

            # ① 箱子逐行匹配:报关表每行(箱号+申报数量)→ 箱内唯一 SKU
            items = []
            if online and fbas:
                p = Path(c.src_file)
                if p.exists():
                    if c.src_file not in item_cache:
                        item_cache[c.src_file] = scan_items(p, c.provider)
                    items = item_cache[c.src_file]
            if items:
                prods = []
                for fba in fbas:
                    if fba not in prod_cache:
                        prod_cache[fba] = fetch_products(fba)
                    prods += prod_cache[fba]
                if prods:
                    mapping, bad = match_file(items, prods)
                    # 装箱数据(箱号+数量)唯一命中就挂;不再用品名相似度二次否决
                    if mapping:
                        attach.append((c, sorted(mapping.items())))
                        self.stdout.write(
                            f"[箱] {tag} 逐行匹配 {len(mapping)} 款: {sorted(mapping)}"
                            + (f";未匹配 {bad}" if bad else ""))
                        extra = sorted({p["sku"] for p in prods} - set(mapping))
                        if extra:
                            self.stdout.write(f"      箱内有、报关表没对上的 SKU: {extra}")
                        continue

            # ② 回退:FBA → 计划 SKU;多 SKU 只认产品库精确同名
            skus, why = set(), ""
            for fba in fbas:
                s = set(_skus_for_fba(fba))
                if not s and online:
                    s, err = online_skus(fba)
                    why = err
                if s:
                    skus |= s
            if len(skus) == 1:
                sku = next(iter(skus))
                attach.append((c, [(sku, None)]))
                self.stdout.write(f"[挂] {tag} → {sku}  ({Path(c.src_file).name})")
            elif skus:
                pick = exact_sku_by_name(c.name_cn, sorted(skus))
                if pick:
                    attach.append((c, [(pick, None)]))
                    self.stdout.write(f"[配] {tag} → {pick}(产品库精确同名)")
                else:
                    self.stdout.write(f"[多] {tag} 命中 {len(skus)} 个 SKU: {sorted(skus)}"
                                      " —— 产品库无精确同名,人工")
            elif fbas:
                self.stdout.write(f"[无] {tag} FBA {','.join(fbas)} 查不到 SKU"
                                  + (f"(最后错误 {why})" if why else ""))
            else:
                self.stdout.write(f"[无] {tag} 无 FBA,无法按货件/装箱数据关联,人工判定")

        if not write:
            self.stdout.write(f"\n可挂 {len(attach)} 条。写库: --write --confirm {len(attach)}")
            return
        if confirm != str(len(attach)):
            raise CommandError(f"--confirm 应原样输入可挂条数 {len(attach)},收到 {confirm!r}")
        for c, pairs in attach:
            for sku, item in pairs:
                fields = fields_for(c, item)
                dup = Customs.objects.filter(
                    src_file=c.src_file, sku=sku, provider=c.provider,
                    country=c.country).exclude(pk=c.pk).first()
                if dup:
                    _fill_blank(dup, fields)
                else:
                    Customs.objects.create(
                        sku=sku, provider=c.provider, country=c.country, **fields)
            Customs.objects.filter(pk=c.pk).delete()
            Unclaimed.objects.filter(
                key=f"customs:{Path(c.src_file).name}:{c.country}").delete()
        left = Customs.objects.filter(sku="").count()
        self.stdout.write(self.style.SUCCESS(
            f"已挂 {len(attach)} 条;报关行 {Customs.objects.count()},仍未挂 {left}"))
