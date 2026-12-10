"""商品库同步:领星产品详情 → Product/Aux;计划明细 → Listing/Unclaimed;模板 → Customs。"""
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

from jiansu_logistics.lingxing import client
from jiansu_logistics.lingxing.models import PlanItem, Product
from jiansu_logistics.lingxing.sync import _dec, _int

from .extraction import scan_file, scan_items
from .models import Aux, Customs, Listing, Unclaimed, Verdict

DETAIL_PATH = "/erp/sc/routing/data/local_inventory/batchGetProductInfo"


def _stable_id(sku: str) -> int:
    """详情缺 id 时的稳定兜底键(md5 截断);不能用 hash() —— 每进程加盐,重跑会插重复行。"""
    import hashlib
    return int(hashlib.md5(sku.encode("utf-8")).hexdigest()[:12], 16)


def enrich_products(skus: list[str]) -> tuple[int, str | None]:
    """批量拉领星产品详情(100/次),补 Product 细节 + Aux。返回 (更新数, err)。
    只更新接口实际返回的字段 —— 不拿空串覆盖已有值。"""
    n = 0
    for i in range(0, len(skus), 100):
        chunk = skus[i:i + 100]
        data, err = client.call(DETAIL_PATH, {"skus": chunk})
        if err:
            return n, err
        rows = data if isinstance(data, list) else (data or {}).get("list") or []
        for r in rows:
            sku = r.get("sku")
            if not sku:
                continue
            field_map = {
                "product_name": ("product_name", lambda v: v or ""),
                "cg_price": ("cg_price", _dec),
                "brand_name": ("brand_name", lambda v: v or ""),
                "category_name": ("category_name", lambda v: v or ""),
                "unit": ("unit", lambda v: v or ""),
                "net_g": ("cg_product_net_weight", _dec),
                "gross_g": ("cg_product_gross_weight", _dec),
                "box_l": ("cg_box_length", _dec), "box_w": ("cg_box_width", _dec),
                "box_h": ("cg_box_height", _dec),
                "box_weight": ("cg_box_weight", _dec),
                "box_pcs": ("cg_box_pcs", _int),
                "description": ("description", lambda v: v or ""),
            }
            defaults = {"raw_json": r}
            for field, (src, conv) in field_map.items():
                if src in r:
                    defaults[field] = conv(r[src])
            existing = Product.objects.filter(sku=sku).first()
            if existing:
                Product.objects.filter(pk=existing.pk).update(**defaults)
            else:
                Product.objects.create(
                    lingxing_id=_int(r.get("id")) or _stable_id(sku), sku=sku, **defaults)
            n += 1
            aux_list = r.get("aux_relation_list")
            keep = []
            for a in aux_list or []:
                if a.get("aux_sku"):
                    keep.append(a["aux_sku"])
                    Aux.objects.update_or_create(
                        sku=sku, aux_sku=a["aux_sku"],
                        defaults={"aux_name": a.get("aux_name") or "",
                                  "qty": _dec(a.get("aux_qty")) or 0,
                                  "sku_qty": _int(a.get("sku_qty")) or 1})
            if aux_list is not None:
                Aux.objects.filter(sku=sku).exclude(aux_sku__in=keep).delete()
    return n, None


def link_listings() -> dict:
    """计划明细 → Listing;msku 换不出 SKU 的进 Unclaimed(绝不猜)。"""
    stats = {"listing": 0, "unclaimed": 0}
    for it in PlanItem.objects.exclude(msku="").values(
            "msku", "fnsku", "sku", "sid", "shop_name").distinct():
        Listing.objects.update_or_create(
            msku=it["msku"], sid=it["sid"],
            defaults={"fnsku": it["fnsku"] or "", "sku": it["sku"] or "",
                      "shop_name": it["shop_name"] or ""})
        stats["listing"] += 1
        key = f"msku:{it['msku']}"
        if it["sku"]:
            # 映射补上了就清掉旧待认领,别让缺口列表永远挂着
            Unclaimed.objects.filter(key=key).delete()
        else:
            _, created = Unclaimed.objects.update_or_create(
                key=key,
                defaults={"msku": it["msku"], "reason": "计划明细没给 sku",
                          "detail": f"fnsku={it['fnsku'] or ''}", "seen_in": "计划明细"})
            stats["unclaimed"] += bool(created)
    return stats


def exact_sku_by_name(name_cn: str, skus: list[str]) -> str:
    """产品库精确品名 → SKU;唯一同名才返回,否则空(不猜)。"""
    name = (name_cn or "").strip()
    if not name or not skus:
        return ""
    hits = list(Product.objects.filter(
        sku__in=skus, product_name=name).values_list("sku", flat=True))
    return hits[0] if len(hits) == 1 else ""


def _skus_for_fba(fba: str) -> list[str]:
    skus = set()
    for it in PlanItem.objects.values("raw_json", "sku"):
        if fba in str(it.get("raw_json") or ""):
            if it.get("sku"):
                skus.add(it["sku"])
    return sorted(skus)


def attach_sku(fba: str) -> tuple[str, list[str], str]:
    """FBA → (唯一 SKU, SKU 列表, 原因)。多 SKU 不靠前缀猜,交给品名/箱数匹配。"""
    skus = _skus_for_fba(fba)
    if not skus:
        return "", [], "计划行里查不到这个货件的 SKU"
    if len(skus) == 1:
        return skus[0], skus, ""
    return "", skus, f"货件含多 SKU,需按装箱行/产品库品名核对: {skus}"


def _price_key(v) -> str:
    try:
        return str(Decimal(str(v)).normalize()) if v not in (None, "") else ""
    except (InvalidOperation, ValueError):
        return str(v or "")


def item_signature(it: dict) -> tuple:
    """同一产品行的身份键:品名+HS+单价+型号/材质/用途/品牌/链接。"""
    return (it.get("name_cn") or "", it.get("hs_code") or "",
            _price_key(it.get("price")), it.get("model") or "",
            it.get("material") or "", it.get("usage") or "",
            it.get("brand") or "", it.get("link") or "")


def row_signature(c: Customs) -> tuple:
    return (c.name_cn or "", c.hs_code or "", _price_key(c.price), c.model or "",
            c.material or "", c.usage or "", c.brand or "", c.link or "")


def item_identity(it: dict) -> tuple:
    """报关产品身份:品名+HS+单价(换货代/国家后仍能认回同一产品)。"""
    return ((it.get("name_cn") or "").strip(), it.get("hs_code") or "",
            _price_key(it.get("price")))


def row_identity(c: Customs) -> tuple:
    return ((c.name_cn or "").strip(), c.hs_code or "", _price_key(c.price))


def unclaimed_key(src_file: str, country: str, line_key: str = "") -> str:
    key = f"customs:{Path(src_file).name}:{country or '-'}"
    return f"{key}:{line_key}" if line_key else key


def _plan_provider(fba: str, cache: dict | None = None) -> str:
    """FBA → 发货计划渠道 → 渠道货代名;唯一时才用,文件夹名兜底。"""
    if cache is not None and fba in cache:
        return cache[fba]
    from jiansu_logistics.lingxing.models import Channel
    provider_names = set()
    for it in PlanItem.objects.values("raw_json", "logistics_channel_id", "logistics_name"):
        if fba not in str(it.get("raw_json") or ""):
            continue
        ch = None
        if it.get("logistics_channel_id"):
            ch = Channel.objects.filter(lingxing_id=str(it["logistics_channel_id"])).first()
        if ch is None and it.get("logistics_name"):
            ch = Channel.objects.filter(channel_name=it["logistics_name"]).first()
        if ch and ch.provider_name:
            provider_names.add(ch.provider_name)
    out = next(iter(provider_names)) if len(provider_names) == 1 else ""
    if cache is not None:
        cache[fba] = out
    return out


def _plan_country(fba: str, cache: dict | None = None) -> str:
    """FBA → 发货计划行国家码(唯一时采用);查不到/多国返回空,由文件名兜底。"""
    if cache is not None and fba in cache:
        return cache[fba]
    from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS
    nations = set()
    for it in PlanItem.objects.values("raw_json", "nation"):
        if fba in str(it.get("raw_json") or "") and it.get("nation"):
            nations.add(it["nation"])
    out = ""
    if len(nations) == 1:
        nation = next(iter(nations))
        out = (COUNTRY_TOKENS.get(nation) if nation in COUNTRY_TOKENS
               else (nation.upper() if re.fullmatch(r"[A-Za-z]{2}", nation) else ""))
    if cache is not None:
        cache[fba] = out
    return out


def scan_customs(base_dir: Path) -> dict:
    """扫 货件信息\\<货代>\\*.xls(x) → Customs。判定为 reject 的跳过。
    有 FBA 的按货件挂 SKU;无 FBA 的多产品表按行拆(各带 line_key),判定/认领按行走。"""
    stats = {"files": 0, "rows": 0, "skipped": 0, "unclaimed": 0}
    base_dir = Path(base_dir)
    if not base_dir.exists():
        return {**stats, "error": f"目录不存在: {base_dir}"}
    rejected = {(v.src_file, v.sku, v.line_key or "")
                for v in Verdict.objects.filter(verdict="reject")}
    country_cache: dict[str, str] = {}
    provider_cache: dict[str, str] = {}
    for provider_dir in sorted(p for p in base_dir.iterdir() if p.is_dir()):
        provider = provider_dir.name
        for f in sorted(provider_dir.glob("*")):
            if f.suffix.lower() not in (".xls", ".xlsx") or f.name.startswith("~$"):
                continue
            stats["files"] += 1
            row = scan_file(f, provider)
            if not row:
                stats["skipped"] += 1
                continue
            sku = ""
            note = ""
            # FBA 号不一定在文件名里 —— 老模板常把它写在明细行首个单元格
            fba_text = " ".join([f.name] + [
                str(x) for x in (row.get("raw_json") or {}).get("data") or []])
            fba = re.search(r"FBA[0-9A-Z]{9}", fba_text)
            # 国家/货代:发货计划优先;用了文件名/文件夹兜底就标 suspect 等人工核
            plan_country = _plan_country(fba.group(0), country_cache) if fba else ""
            plan_provider = _plan_provider(fba.group(0), provider_cache) if fba else ""
            country = plan_country or row["country"]
            provider = plan_provider or provider
            review = []
            if not plan_country:
                review.append("国家来自文件名兜底" if row["country"] else "国家缺失")
            if not plan_provider:
                review.append("货代来自文件夹兜底")
            suspect = bool(review)
            review_note = ";".join(review)
            row = {**row, "country": country}
            if fba:
                kind, skus, why = attach_sku(fba.group(0))
                sku = kind
                note = why
                if not sku and skus:
                    # 多 SKU:只认产品库精确同名,不按前缀/相似度猜
                    sku = exact_sku_by_name(row.get("name_cn"), skus)
                    if sku:
                        note = ""
            if not fba:
                items = scan_items(f, provider)
                if items:
                    # 同一产品多箱重复行只留一条报关行(报关按产品,不按箱)
                    seen_sig = set()
                    unique = []
                    for it in items:
                        sig = item_signature(it)
                        if sig in seen_sig:
                            continue
                        seen_sig.add(sig)
                        unique.append(it)
                    items = unique
                    # 无 FBA:清旧占位/旧国家/已删行,再按产品行重建
                    Customs.objects.filter(src_file=str(f), sku="").delete()
                    # 已人工挂过 SKU 的同产品行不再回填成未认领,避免一事两行
                    mapped_rows = list(Customs.objects.filter(src_file=str(f)).exclude(sku=""))
                    mapped_sigs = {row_signature(c) for c in mapped_rows}
                    mapped_ids = {row_identity(c) for c in mapped_rows}
                    base_key = unclaimed_key(str(f), row["country"])
                    Unclaimed.objects.filter(key__startswith=base_key).delete()
                    for idx, it in enumerate(items, 1):
                        lk = f"L{idx:03d}"
                        if ((str(f), "", lk) in rejected
                                or (str(f), "", "") in rejected):
                            continue
                        if (item_signature(it) in mapped_sigs
                                or item_identity(it) in mapped_ids):
                            continue
                        raw = {"header": it["header"], "data": it["data"]}
                        if review_note:
                            raw["review"] = review_note
                        defaults = {**{k: it.get(k) for k in
                                       ("name_cn", "hs_code", "material", "usage",
                                        "brand", "model", "currency", "link")},
                                    "price": it.get("price"), "src": row["src"],
                                    "raw_json": raw}
                        obj, _ = Customs.objects.update_or_create(
                            src_file=str(f), sku="", provider=provider,
                            country=row["country"], line_key=lk, defaults=defaults)
                        if suspect:
                            Customs.objects.filter(pk=obj.pk).exclude(
                                checked__in=("accepted", "rejected")).update(checked="suspect")
                        else:
                            Customs.objects.filter(pk=obj.pk, checked="suspect").update(checked="")
                        stats["rows"] += 1
                        _, created = Unclaimed.objects.update_or_create(
                            key=unclaimed_key(str(f), row["country"], lk),
                            defaults={"msku": "", "reason": "模板行没挂到 SKU",
                                      "detail": f"{provider} {it.get('name_cn') or ''} {lk}",
                                      "seen_in": str(f)})
                        stats["unclaimed"] += bool(created)
                    continue
            if (str(f), sku, "") in rejected:
                continue
            # 有 FBA 的文件:先清旧泛未认领行(换货代/国家会留下孤儿)
            Customs.objects.filter(src_file=str(f), sku="", line_key="").delete()
            gap_key = f"customs:{f.name}:{row['country']}"
            if not sku and Customs.objects.filter(src_file=str(f)).exclude(sku="").exists():
                # 已有人工挂好的报关行,不再回填一条泛未认领
                Unclaimed.objects.filter(key=gap_key).delete()
                continue
            if sku:
                # 国家/货代被计划纠正后,同 SKU 旧行别留两份
                Customs.objects.filter(src_file=str(f), sku=sku, line_key="").exclude(
                    country=row["country"], provider=provider).delete()
            raw = dict(row.get("raw_json") or {})
            if review_note:
                raw["review"] = review_note
            obj, _ = Customs.objects.update_or_create(
                src_file=str(f), sku=sku, provider=provider, country=row["country"],
                defaults={**{k: v for k, v in row.items()
                             if k in ("name_cn", "hs_code", "material", "usage", "brand",
                                      "model", "price", "currency", "link", "src")},
                          "raw_json": raw})
            if suspect:
                Customs.objects.filter(pk=obj.pk).exclude(
                    checked__in=("accepted", "rejected")).update(checked="suspect")
            else:
                Customs.objects.filter(pk=obj.pk, checked="suspect").update(checked="")
            stats["rows"] += 1
            if sku:
                Unclaimed.objects.filter(key=gap_key).delete()
            else:
                _, created = Unclaimed.objects.update_or_create(
                    key=gap_key,
                    defaults={"msku": "", "reason": note or "模板行没挂到 SKU",
                              "detail": f"{provider} {row.get('name_cn') or ''}",
                              "seen_in": str(f)})
                stats["unclaimed"] += bool(created)
    return stats


FBA_RE = re.compile(r"FBA[0-9A-Z]{9}")
VINE_RE = re.compile(r"(?i)(?<![a-z])vn(?![a-z])")


def is_vine_file(name: str) -> bool:
    """文件名带 VN = Vine 先行测试货件(先发亚马逊少量测试);SKU 常是 CP-*/测评款。"""
    return bool(VINE_RE.search(Path(name).stem))


def find_fbas(src_file: str, raw_json: dict | None) -> list[str]:
    """报关行出处里的 FBA 号(文件名 + 原始行),去重保序。"""
    text = f"{Path(src_file).name} {raw_json or ''}"
    return list(dict.fromkeys(FBA_RE.findall(text.upper())))


VERDICT_FILE = Path(__file__).resolve().parents[3] / "data" / "customs_verdicts.json"


def drop_verdict(src_file: str, sku: str = "", line_key: str = "") -> None:
    """删除判定(DB + 镜像):未认领行被 accept 后,旧的 reject 不能留。"""
    import json

    Verdict.objects.filter(src_file=src_file, sku=sku, line_key=line_key).delete()
    if not VERDICT_FILE.exists():
        return
    try:
        blob = json.loads(VERDICT_FILE.read_text(encoding="utf-8"))
    except ValueError:
        return
    blob = [b for b in blob if not (b.get("src_file") == src_file
                                    and b.get("sku") == sku
                                    and (b.get("line_key") or "") == line_key)]
    tmp = VERDICT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(VERDICT_FILE)


def record_verdict(src_file: str, sku: str, verdict: str, reason: str = "",
                   line_key: str = "") -> Verdict:
    """人工判定入库 + 镜像 JSON(库可重建,判定不能丢)。"""
    import json

    obj, _ = Verdict.objects.update_or_create(
        src_file=src_file, sku=sku, line_key=line_key,
        defaults={"verdict": verdict, "reason": reason})
    VERDICT_FILE.parent.mkdir(parents=True, exist_ok=True)
    blob = []
    if VERDICT_FILE.exists():
        try:
            blob = json.loads(VERDICT_FILE.read_text(encoding="utf-8"))
        except ValueError:
            blob = []
    blob = [b for b in blob if not (b.get("src_file") == src_file
                                    and b.get("sku") == sku
                                    and (b.get("line_key") or "") == line_key)]
    blob.append({"src_file": src_file, "sku": sku, "line_key": line_key,
                 "verdict": verdict, "reason": reason})
    tmp = VERDICT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(VERDICT_FILE)
    return obj
