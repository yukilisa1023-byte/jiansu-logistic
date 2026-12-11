"""从嘀嗒嘀(vip.mydidadi.com)专线订单发票回收报关信息。

账号读 .env DIDADI_USERNAME/DIDADI_PASSWORD;无 SKU 时用订单 FBA 关联计划明细,
一票多 SKU 先按数量再按品名挑唯一。默认 dry-run,--apply 写入。
"""
import os
import re
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import didadi
from jiansu_logistics.products.management.commands.customs_harvest_invoices import (
    _fba_items, _name_related, _product_skus, main_material)
from jiansu_logistics.products.models import Customs


class Command(BaseCommand):
    help = "从嘀嗒嘀订单发票回收报关信息(dry-run 默认,--apply 写入)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        user = os.environ.get("DIDADI_USERNAME", "")
        pwd = os.environ.get("DIDADI_PASSWORD", "")
        if not (user and pwd):
            raise CommandError("缺 .env DIDADI_USERNAME / DIDADI_PASSWORD")
        try:
            orders = didadi.orders(user, pwd)[:opts["limit"]]
        except Exception as e:  # noqa: BLE001
            raise CommandError(f"嘀嗒嘀拉单失败: {e.__class__.__name__}: {e}")
        from jiansu_logistics.lingxing.models import PlanItem, Product
        prod_skus = _product_skus()
        fba_map = _fba_items()
        fba_qty: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
        for it in PlanItem.objects.all():
            raw = it.raw_json or {}
            for rel in (raw.get("mws_relate") or []) + (raw.get("list_relate") or []):
                if not isinstance(rel, dict):
                    continue
                for fba in re.findall(r"FBA[0-9A-Z]{6,}", str(rel.get("shipment_mws_sn") or "")):
                    q = rel.get("shipment_plan_quantity")
                    if q is not None and it.sku in prod_skus:
                        fba_qty[fba[:12]][it.sku].add(int(q))

        cand: dict[tuple, dict] = defaultdict(dict)
        rows_seen = resolved = 0
        for r in orders:
            try:
                det = didadi.detail(user, pwd, r.get("id"))
            except Exception:  # noqa: BLE001
                continue
            country = (r.get("destCode") or "").strip().upper()
            for inv in didadi.invoice_rows(det):
                rows_seen += 1
                fba = inv.get("fba") or r.get("fbaNo") or ""
                cand_skus = {s for s, _n in (fba_map.get(fba[:12]) or set()) if s in prod_skus}
                skus = []
                if len(cand_skus) == 1:
                    skus = list(cand_skus)
                elif len(cand_skus) > 1:
                    qty = int(inv.get("qty") or 0)
                    pools = {s for s in cand_skus if qty and qty in (fba_qty.get(fba[:12], {}).get(s) or set())}
                    if len(pools) == 1:
                        skus = list(pools)
                if not skus:
                    continue
                val = (inv["name_zh"], str(inv["hs_code"]), inv["price"], "",
                       main_material(inv.get("material") or ""),
                       inv.get("usage") or "", inv.get("brand") or "",
                       inv.get("model") or "", inv.get("link") or "")
                for sku in skus:
                    key = (sku, "嘀嗒嘀", country)
                    cand[key][val] = True
                resolved += 1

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
                    src_file="didadi:harvest", sku=sku, provider=prov,
                    country=country, line_key="",
                    defaults={"name_cn": name, "hs_code": hs, "price": price,
                              "currency": currency, "material": material,
                              "usage": usage, "brand": brand, "model": model,
                              "link": link, "src": "form", "checked": "suspect",
                              "raw_json": {"source": "didadi_harvest"}})
        self.stdout.write(f"运单 {len(orders)},发票行 {rows_seen},SKU 命中 {resolved}")
        self.stdout.write(f"可写 {len(ok)} 组;同组多版本 {len(conflict)} 组")
        if not opts["apply"]:
            self.stdout.write(self.style.WARNING("dry-run;加 --apply 写入(checked=suspect)"))
        else:
            self.stdout.write(self.style.SUCCESS(f"已写入 {len(ok)} 组"))
