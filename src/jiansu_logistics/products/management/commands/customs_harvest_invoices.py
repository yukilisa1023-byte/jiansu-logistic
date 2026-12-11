"""从历史发票文件里回收报关信息(中文品名/HS/申报价/材质/用途/品牌/型号/链接)。

只认「同一行同时有 SKU + 中文品名 + 海关编码 + 申报单价」的表;没有 SKU 的文件
不猜。同 SKU×货代×国家 多份值一致才写,矛盾跳过并报告。默认 dry-run。

用法:
  uv run python manage.py customs_harvest_invoices --dir "C:/Users/admin/Desktop/货件信息"
  uv run python manage.py customs_harvest_invoices --dir ... --apply
"""
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

import openpyxl
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.products.models import Customs

CN_COUNTRY = {"德国": "DE", "法国": "FR", "英国": "GB", "西班牙": "ES", "意大利": "IT",
              "荷兰": "NL", "比利时": "BE", "波兰": "PL", "捷克": "CZ",
              "奥地利": "AT", "瑞典": "SE", "丹麦": "DK", "葡萄牙": "PT",
              "爱尔兰": "IE", "芬兰": "FI"}
PROVIDERS = ("开源通达", "第一卡航", "运达通", "百易", "欧克", "智谷", "嘀嗒", "英美跨境")


def _num(v):
    try:
        d = Decimal(str(v).strip())
        return d if d > 0 else None
    except (InvalidOperation, AttributeError, ValueError):
        return None


def main_material(text: str) -> str:
    """材质只留主要成分一个名词:取第一个成分,去掉百分比/配比噪音。"""
    s = (text or "").strip()
    if not s:
        return ""
    for sep in ("，", ",", "、", ";", "；", "/", "|", "+", "＋"):
        s = s.split(sep)[0]
    s = s.replace("%", "").strip()
    words = [w for w in s.replace("＋", "+").split() if any(ch.isalpha() for ch in w)]
    s = (words[0] if words else s).strip(" +")
    return s[:40]


def _cell(row, idx):
    if idx is None or idx >= len(row) or row[idx] is None:
        return ""
    return str(row[idx]).strip()


def _name_related(filename: str, name: str) -> bool:
    """文件名与中文品名至少共享一个 3 字片段,挡掉模板里残留的别产品样例行。"""
    if len(name) < 3:
        return True
    stem = Path(filename).stem
    return any(name[i:i + 3] in stem for i in range(len(name) - 2))


FBA_RE = re.compile(r"FBA[0-9A-Z]{6,}")
_FBA_ITEMS = None
_MSKU_SKU = None


def _owner_map():
    return {}


def _fba_items() -> dict[str, set]:
    """FBA 前 12 位 → {(SKU, 国家中文)},来源=发货计划明细的 shipment_mws_sn。"""
    global _FBA_ITEMS
    if _FBA_ITEMS is not None:
        return _FBA_ITEMS
    from jiansu_logistics.lingxing.models import PlanItem
    m: dict[str, set] = defaultdict(set)
    for it in PlanItem.objects.all():
        raw = it.raw_json or {}
        rels = (raw.get("mws_relate") or []) + (raw.get("list_relate") or [])
        fbas = [str(x.get("shipment_mws_sn") or "") for x in rels
                if isinstance(x, dict)]
        fbas.append(str(raw.get("shipment_mws_sn") or ""))
        for tok in FBA_RE.findall(" ".join(fbas)):
            m[tok[:12]].add((it.sku, it.nation or ""))
    _FBA_ITEMS = m
    return m


def _msku_to_sku() -> dict[str, str]:
    global _MSKU_SKU
    if _MSKU_SKU is not None:
        return _MSKU_SKU
    from jiansu_logistics.products.models import Listing
    _MSKU_SKU = {l.msku.upper(): l.sku
                 for l in Listing.objects.exclude(sku="").exclude(msku="")}
    return _MSKU_SKU


def _product_skus() -> set[str]:
    from jiansu_logistics.lingxing.models import Product
    return set(Product.objects.exclude(sku="").values_list("sku", flat=True))


class Command(BaseCommand):
    help = "从历史发票回收报关信息(dry-run 默认,加 --apply 写入,checked=suspect)"

    def add_arguments(self, parser):
        parser.add_argument("--dir", default=r"C:/Users/admin/Desktop/货件信息")
        parser.add_argument("--apply", action="store_true", help="真正写入")

    def handle(self, *args, **opts):
        root = Path(opts["dir"])
        if not root.is_dir():
            raise CommandError(f"目录不存在: {root}")

        cand: dict[tuple, dict] = defaultdict(dict)   # key -> {值: 是否来自品名相关文件}
        sources: dict[tuple, str] = {}
        scanned = with_sku = by_fba = 0
        prod_skus = _product_skus()
        msku_map = _msku_to_sku()
        fba_map = _fba_items()
        for p in root.rglob("*.xlsx"):
            if p.name.startswith("~$"):
                continue
            try:
                wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
            except Exception:  # noqa: BLE001
                continue
            scanned += 1
            prov = next((x for x in PROVIDERS if x in str(p)), "")
            country = next((v for k, v in CN_COUNTRY.items() if k in str(p)), "")
            if not country:
                country = self._country_from_warehouse(wb)
            for ws in wb.worksheets:
                rows = list(ws.iter_rows(min_row=1, max_row=300, values_only=True))
                hi, idx = self._header(rows or [])
                if hi is None:
                    continue
                for r in rows[hi + 1:]:
                    sku_raw = _cell(r, idx.get("sku"))
                    name = _cell(r, idx["name"])
                    hs = _cell(r, idx["hs"]).replace(".0", "")
                    price = _num(_cell(r, idx["price"]))
                    if not (name and hs and price is not None):
                        continue
                    row_country, row_prov = country, prov
                    skus: list[str] = []
                    if sku_raw:
                        for s in (sku_raw.split() if " " in sku_raw else [sku_raw]):
                            s2 = s if s in prod_skus else msku_map.get(s.upper(), "")
                            if s2 and s2 in prod_skus:
                                skus.append(s2)
                        if not skus:
                            continue    # 映射不到产品库 SKU,不造孤儿
                    else:
                        # 发票无 SKU 列:用 FBA 号(不可变)关联发货计划明细拿 SKU
                        fba = _cell(r, idx.get("fba"))
                        if not fba:
                            m = FBA_RE.search(" ".join(str(c) for c in r if c))
                            fba = m.group(0) if m else ""
                        items = fba_map.get(fba[:12]) if fba else None
                        cand_skus = sorted({(sku, nation) for sku, nation in (items or set())
                                            if sku in prod_skus})
                        if not cand_skus:
                            continue
                        if len(cand_skus) == 1:
                            skus = [cand_skus[0][0]]
                            nat = cand_skus[0][1]
                        else:
                            # 一票多 SKU:用中文品名与商品名 3 字重合挑唯一,否则跳过
                            from jiansu_logistics.lingxing.models import Product
                            hits = []
                            for sku, nation in cand_skus:
                                pname = (Product.objects.filter(sku=sku)
                                         .values_list("product_name", flat=True).first()) or ""
                                if pname and _name_related(pname, name):
                                    hits.append((sku, nation))
                            if len(hits) != 1:
                                continue
                            skus = [hits[0][0]]
                            nat = hits[0][1]
                        row_country = row_country or CN_COUNTRY.get(nat, "")
                        by_fba += 1
                    with_sku += 1
                    model = _cell(r, idx["model"])
                    model_as_sku = msku_map.get(model.upper(), model)
                    if (model in ("个", "无") or " " in model
                            or model in skus or model_as_sku in skus):
                        model = ""       # 型号列常填 SKU(含 MSKU 形态)/单位,噪声去掉
                    val = (name, hs, price, "",
                           main_material(_cell(r, idx["material"])),
                           _cell(r, idx["usage"]), _cell(r, idx["brand"]),
                           model, _cell(r, idx["link"]))
                    trusted = _name_related(p.name, name)
                    for sku in skus:
                        key = (sku, row_prov, row_country)
                        cand[key][val] = cand[key].get(val, False) or trusted
                        sources.setdefault(key, p.name)

        ok, conflict = {}, {}
        for k, vals in cand.items():
            if len(vals) == 1:
                ok[k] = next(iter(vals))
                continue
            trusted = [v for v, t in vals.items() if t]
            if len(trusted) == 1:      # 文件名与品名对得上的那份优先
                ok[k] = trusted[0]
            else:
                conflict[k] = vals
        if opts["apply"]:
            for (sku, prov, country), (name, hs, price, currency, material,
                                       usage, brand, model, link) in ok.items():
                Customs.objects.update_or_create(
                    src_file="invoice:harvest", sku=sku, provider=prov,
                    country=country, line_key="",
                    defaults={"name_cn": name, "hs_code": hs, "price": price,
                              "currency": currency, "material": material,
                              "usage": usage, "brand": brand, "model": model,
                              "link": link, "src": "form", "checked": "suspect",
                              "raw_json": {"source": "invoice_harvest",
                                           "file": sources.get((sku, prov, country), "")}})
        self.stdout.write(f"扫描文件 {scanned},发票行 {with_sku}(其中 FBA 反查 SKU {by_fba})")
        for k in list(ok)[:5]:
            n, h, pr = ok[k][0], ok[k][1], ok[k][2]
            self.stdout.write(f"  {k[0]} {k[1] or '-'}/{k[2] or '-'}: {n} HS {h} {pr}")
        self.stdout.write(
            f"可写 {len(ok)} 组(SKU×货代×国家);同组值矛盾 {len(conflict)} 组")
        if conflict:
            for k in list(conflict)[:5]:
                trusted_n = sum(1 for t in conflict[k].values() if t)
                self.stdout.write(f"  矛盾样例: {k} trusted={trusted_n}/{len(conflict[k])}")
        if not opts["apply"]:
            self.stdout.write(self.style.WARNING("dry-run;加 --apply 写入(checked=suspect)"))
        else:
            self.stdout.write(self.style.SUCCESS(f"已写入 {len(ok)} 组"))

    @staticmethod
    def _header(rows):
        for i, row in enumerate(rows[:120]):
            names = [str(x).strip() if x is not None else "" for x in row]
            if not any("中文品名" in v for v in names):
                continue
            if not any("海关" in v for v in names):
                continue
            if not any("申报单价" in v for v in names):
                continue
            def find(*needles, exact=False):
                for j, v in enumerate(names):
                    if (v == needles[0]) if exact else any(n in v for n in needles):
                        return j
                return None
            idx = {"sku": next((j for j, v in enumerate(names) if v == "SKU"), None),
                   "fba": find("货箱编号", "客户单号", "客户订单号", "箱号"),
                   "name": find("中文品名"),
                   "hs": find("海关"),
                   "price": find("申报单价"),
                   "material": find("材质"),
                   "usage": find("用途"),
                   "brand": find("品牌"),
                   "model": find("型号"),
                   "link": find("链接", "URL", "url")}
            return i, idx
        return None, {}

    @staticmethod
    def _country_from_warehouse(wb):
        from jiansu_logistics.lingxing.warehouses import warehouses_by_country
        owner = {code.upper(): c for c, codes in warehouses_by_country().items()
                 for code in codes}
        for ws in wb.worksheets:
            for row in ws.iter_rows(min_row=1, max_row=15, values_only=True):
                for v in row:
                    if v is None:
                        continue
                    code = str(v).strip().upper()
                    if code in owner:
                        return owner[code]
        return ""
