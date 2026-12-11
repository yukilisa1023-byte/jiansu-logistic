"""从货代平台历史运单的发票明细回收报关信息。

货代文档详情里有 invoice 行:name_zh/name_en/hscode/unit_value/material/
usage/brand/model/sale_url;SKU 多数为空,用运单的 FBA → 发货计划明细反查。
默认 dry-run;--apply 写入(src=form, checked=suspect)。会话过期先 fw_login。
"""
from collections import defaultdict

from django.core.management.base import BaseCommand

from jiansu_logistics.forwarders import portal
from jiansu_logistics.forwarders.sites import FORWARDERS
from jiansu_logistics.products.invoice_ops import norm_provider
from jiansu_logistics.products.management.commands.customs_harvest_invoices import (
    _fba_items, _msku_to_sku, _name_related, _product_skus, main_material)
from jiansu_logistics.products.models import Customs


def _invoice_rows(detail: dict) -> list[dict]:
    """详情里所有 name_zh+hscode 的发票行(结构对不上返回空,不猜)。"""
    out = []
    def walk(o):
        if isinstance(o, dict):
            if o.get("name_zh") and (o.get("hscode") or o.get("hs_code")):
                out.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(detail or {})
    return out


def _num(v):
    try:
        f = float(str(v).replace(",", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


class Command(BaseCommand):
    help = "从货代平台运单发票回收报关信息(dry-run 默认,--apply 写入)"

    def add_arguments(self, parser):
        parser.add_argument("--site", default="", help="只跑某家;空=全部已接入")
        parser.add_argument("--limit", type=int, default=30, help="每家最多查多少运单")
        parser.add_argument("--fba", default="", help="只查这些 FBA(逗号分隔)")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        sites = [opts["site"]] if opts["site"] else list(FORWARDERS)
        prod_skus = _product_skus()
        msku_map = _msku_to_sku()
        fba_map = _fba_items()
        from jiansu_logistics.lingxing.models import PlanItem, Product
        # FBA → {(sku): 计划数量},用于一票多 SKU 时按发票数量消歧
        fba_qty: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
        import re as _re
        for it in PlanItem.objects.all():
            raw = it.raw_json or {}
            for rel in (raw.get("mws_relate") or []) + (raw.get("list_relate") or []):
                if not isinstance(rel, dict):
                    continue
                for fba in _re.findall(r"FBA[0-9A-Z]{6,}", str(rel.get("shipment_mws_sn") or "")):
                    q = rel.get("shipment_plan_quantity")
                    if q is not None and it.sku in prod_skus:
                        fba_qty[fba[:12]][it.sku].add(int(q))

        cand: dict[tuple, dict] = defaultdict(dict)
        stats = []
        for site in sites:
            if site not in FORWARDERS:
                self.stderr.write(f"{site}: 未接入")
                continue
            provider = norm_provider(site)
            try:
                if opts["fba"]:
                    rows, seen = [], set()
                    for fba in [x.strip() for x in opts["fba"].split(",") if x.strip()]:
                        for r in portal.find_by_fba(site, fba, include_cancelled=True):
                            if r["运单号"] not in seen:
                                seen.add(r["运单号"])
                                rows.append(r)
                else:
                    rows = portal.all_shipments(site, size=50)[:opts["limit"]]
            except portal.SessionExpired:
                stats.append(f"{site}: 会话失效,先 fw_login --site {site}")
                continue
            except Exception as e:  # noqa: BLE001
                stats.append(f"{site}: 拉运单失败 {e.__class__.__name__}: {e}")
                continue
            n_rows = 0
            for r in rows:
                try:
                    d = portal.get(site, portal.ENDPOINTS["detail"], {"id": r["_id"]},
                                   retries=1)
                except Exception:  # noqa: BLE001
                    continue
                invs = _invoice_rows(d)
                if not invs:
                    continue
                country = (r.get("国家") or "").strip().upper()
                fbas = r.get("FBA货件号列表") or []
                fba_skus = set()
                for fba in fbas:
                    for sku, _n in (fba_map.get(fba[:12]) or set()):
                        if sku in prod_skus:
                            fba_skus.add(sku)
                for inv in invs:
                    name = str(inv.get("name_zh") or "").strip()
                    hs = str(inv.get("hscode") or inv.get("hs_code") or "").strip()
                    price = _num(inv.get("unit_value")) or _num(inv.get("sale_price"))
                    if not (name and hs and price):
                        continue
                    skus = []
                    raw_sku = str(inv.get("sku") or "").strip()
                    if raw_sku:
                        s2 = raw_sku if raw_sku in prod_skus else msku_map.get(raw_sku.upper(), "")
                        if s2 in prod_skus:
                            skus = [s2]
                    if not skus and len(fba_skus) == 1:
                        skus = list(fba_skus)
                    if not skus and len(fba_skus) > 1:
                        # 先按该 FBA 下每款计划数量对发票行数量,唯一才用
                        try:
                            qty = int(float(inv.get("qty") or 0))
                        except (TypeError, ValueError):
                            qty = 0
                        pools: set = set()
                        for fba in fbas:
                            for sk, qs in (fba_qty.get(fba[:12]) or {}).items():
                                if qty and qty in qs:
                                    pools.add(sk)
                        if len(pools) == 1:
                            skus = list(pools)
                        else:
                            # 再用品名(商品名 / 已备案报关名)3 字重合挑唯一
                            hits = []
                            for s0 in fba_skus:
                                names = list(Product.objects.filter(sku=s0)
                                             .values_list("product_name", flat=True)) + \
                                    list(Customs.objects.filter(sku=s0)
                                         .values_list("name_cn", flat=True))
                                if any(n and _name_related(n, name) for n in names):
                                    hits.append(s0)
                            if len(hits) == 1:
                                skus = hits
                    if not skus:
                        continue
                    material = main_material(str(inv.get("material") or ""))
                    usage = str(inv.get("usage") or "").strip()
                    brand = str(inv.get("brand") or "").strip()
                    model = str(inv.get("model") or "").strip()
                    if model in ("无", "个", "N/A"):
                        model = ""
                    import re as _re
                    m = _re.search(r'href="([^"]+)"', str(inv.get("sale_url") or ""))
                    link = m.group(1) if m else str(inv.get("sale_url") or "").strip()
                    val = (name, hs, price, "", material, usage, brand, model, link)
                    trusted = _name_related(provider, name) or True  # 平台数据本身可信
                    for sku in skus:
                        key = (sku, provider, country)
                        cand[key][val] = cand[key].get(val, False) or trusted
                    n_rows += 1
            stats.append(f"{site}: 运单 {len(rows)}, 发票行 {n_rows}")

        ok, conflict = {}, {}
        for k, vals in cand.items():
            if len(vals) == 1:
                ok[k] = next(iter(vals))
            else:
                conflict[k] = vals
        if opts["apply"]:
            for (sku, prov, country), (name, hs, price, currency, material,
                                       usage, brand, model, link) in ok.items():
                Customs.objects.update_or_create(
                    src_file="forwarder:harvest", sku=sku, provider=prov,
                    country=country, line_key="",
                    defaults={"name_cn": name, "hs_code": hs, "price": price,
                              "currency": currency, "material": material,
                              "usage": usage, "brand": brand, "model": model,
                              "link": link, "src": "form", "checked": "suspect",
                              "raw_json": {"source": "forwarder_harvest",
                                           "site": prov}})
        for s in stats:
            self.stdout.write("  " + s)
        self.stdout.write(f"可写 {len(ok)} 组;同组多版本 {len(conflict)} 组")
        if not opts["apply"]:
            self.stdout.write(self.style.WARNING("dry-run;加 --apply 写入(checked=suspect)"))
        else:
            self.stdout.write(self.style.SUCCESS(f"已写入 {len(ok)} 组"))
