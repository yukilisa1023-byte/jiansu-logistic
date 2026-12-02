"""未挂 SKU 的报关行补挂。三级来源,都不猜:

- 箱子逐行(--online,--primary):报关表逐行解析(品名/HS/单价 + 行内箱号 + 申报数量),
  对领星 listShipmentBoxes 的箱内 SKU/数量做唯一匹配 —— 混款票、多 FBA 混单票都靠这个
- 本地:出处里的 FBA → 计划明细 PlanItem 反查 SKU,唯一命中才挂
- 同父体兄弟款(同款不同色/码)按 scan 口径每款各挂一条

匹配不到 / 品名对不上 → 只报告,等人工 products_verdict。
"""
import difflib
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import track_ops
from jiansu_logistics.lingxing.models import Product, Seller
from jiansu_logistics.products.extraction import scan_items
from jiansu_logistics.products.models import Customs, Unclaimed
from jiansu_logistics.products.sync import (
    _same_parent, _skus_for_fba, find_fbas, is_vine_file)


def _dec(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None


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


def fetch_products(fba: str) -> list[dict]:
    """FBA → 箱内明细 [{sku, qty, box}];逐店铺试。"""
    for seller in Seller.objects.all():
        boxes, err = track_ops.fetch_boxes(seller.sid, fba)
        if err:
            continue
        prods = [{"sku": p["sku"], "qty": _dec(p.get("quantity")),
                  "box": (b.get("box_id") or "").upper()}
                 for b in boxes or [] for p in b["products"] if p.get("sku")]
        if prods:
            return prods
    return []


def looks_like(name_cn: str, product_name: str) -> bool:
    """报关品名和产品名是否像同一个东西(至少共享一个字或相似度够)。
    对不上 = 文件品名和实际出货不符,挂上去会把错的 HS/单价带进发票。"""
    if not name_cn or not product_name:
        return True
    if any(ch in product_name for ch in name_cn):
        return True
    return difflib.SequenceMatcher(None, name_cn, product_name).ratio() >= 0.15


def name_score(name_cn: str, product_name: str) -> float:
    """品名相似度:互相包含 = 强命中(0.85),否则字符级相似度。"""
    if not name_cn or not product_name:
        return 0.0
    if name_cn in product_name or product_name in name_cn:
        return 0.85
    return difflib.SequenceMatcher(None, name_cn, product_name).ratio()


def _name_pick(item: dict, skus: list[str]) -> str:
    names = {p.sku: p.product_name for p in Product.objects.filter(sku__in=skus)}
    scores = {s: name_score(item.get("name_cn") or "", names.get(s, "")) for s in skus}
    best = max(scores.values(), default=0.0)
    winners = [s for s, v in scores.items() if v == best]
    return winners[0] if best >= 0.3 and len(winners) == 1 else ""


def match_file(items: list[dict], prods: list[dict]) -> tuple[dict, list]:
    """报关表逐行 → {sku: item}。两遍:

    ① 单 SKU 行:行内箱号缩小箱内明细,申报数量找唯一 SKU,数量撞车用品名兜底
    ② 整箱/剩余合计行:申报数量 == 箱内全部(或尚未认领的)数量之和 → 该行申报值套到这些 SKU

    都靠箱里真实数量,不猜。对不上的行原样返回,等人工。
    """
    result: dict[str, dict] = {}
    assigned: set[int] = set()

    def lines(item: dict) -> list[dict]:
        box = (item.get("box_no") or "").upper()
        sub = [p for p in prods if p["box"] == box] if box else []
        return sub or prods

    for it in items:
        ps = lines(it)
        cand, qty_hit = ps, True
        if it.get("qty") is not None:
            q = [p for p in cand if p["qty"] == it["qty"]]
            qty_hit = bool(q)
            cand = q or cand
        skus = sorted({p["sku"] for p in cand})
        pick = ""
        if qty_hit and skus:
            pick = skus[0] if len(skus) == 1 else _name_pick(it, skus)
        if pick:
            result.setdefault(pick, it)
            assigned.add(id(it))

    for it in items:
        if id(it) in assigned:
            continue
        ps = lines(it)
        if not ps or it.get("qty") is None:
            continue
        all_sum = sum((p["qty"] or 0) for p in ps)
        rest = [p for p in ps if p["sku"] not in result]
        rest_sum = sum((p["qty"] or 0) for p in rest)
        if it["qty"] == all_sum:
            targets = sorted({p["sku"] for p in ps})
        elif rest and it["qty"] == rest_sum:
            targets = sorted({p["sku"] for p in rest})
        else:
            continue
        for s in targets:
            result.setdefault(s, it)
        assigned.add(id(it))

    bad = [(it.get("name_cn") or "?", "数量/箱号对不上")
           for it in items if id(it) not in assigned]
    return result, bad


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
                    # 箱子对上了但报关品名和产品名对不上 = 文件本身申报数据可疑,不挂
                    names = {p.sku: p.product_name
                             for p in Product.objects.filter(sku__in=mapping)}
                    for s in [s for s, it in mapping.items()
                              if names.get(s) and not looks_like(
                                  it.get("name_cn") or "", names[s])]:
                        bad.append((f"{s}({names[s]})", f"品名对不上 {mapping.pop(s).get('name_cn')}"))
                    if mapping:
                        attach.append((c, sorted(mapping.items())))
                        self.stdout.write(
                            f"[箱] {tag} 逐行匹配 {len(mapping)} 款: {sorted(mapping)}"
                            + (f";未匹配 {bad}" if bad else ""))
                        extra = sorted({p["sku"] for p in prods} - set(mapping))
                        if extra:
                            self.stdout.write(f"      箱内有、报关表没对上的 SKU: {extra}")
                        continue

            # ② 回退:FBA 并集 + 同父体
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
                p = Product.objects.filter(sku=sku).first()
                if p and not looks_like(c.name_cn, p.product_name):
                    self.stdout.write(
                        f"[疑] {tag} 计划只有 {sku}({p.product_name}),品名对不上,不自动挂")
                    continue
                attach.append((c, [(sku, None)]))
                self.stdout.write(f"[挂] {tag} → {sku}  ({Path(c.src_file).name})")
            elif skus and all(_same_parent(sorted(skus)[0], s) for s in sorted(skus)[1:]):
                attach.append((c, [(s, None) for s in sorted(skus)]))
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
