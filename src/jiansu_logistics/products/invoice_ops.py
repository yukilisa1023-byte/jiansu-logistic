"""物流下单发票:按 FBA 货件出一张货代发票(一箱一行)。

数据源:
- 箱/箱内 SKU:领星 listShipmentBoxes(自带 productList/图片 URL)
- 报关字段:products.Customs(SKU × 货代 × 国家,必须精确命中)
- 采购价/净重/描述:lingxing.Product

规则(2026-12 收紧,宁可报错不出错票):
- 缺任何必填字段 → 整单失败,不落盘;绝不继承模板样例值
- 混装箱/空箱 → 整单失败,列出来人工处理
- 收件人地址按 FBA 从已确认分仓方案精确取,取不到失败(不落模板样例地址)
- 头部报关方式/交税方式必须显式给;自税/递延必须 VAT+EORI
- 生成后写 .UNVERIFIED 标记,人工 invoice_verify 后才可下单
"""
import hashlib
import io as _io
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from pathlib import Path

import openpyxl
from django.conf import settings
from openpyxl.drawing.image import Image as XLImage

from jiansu_logistics.lingxing import client
from jiansu_logistics.lingxing.models import Channel, PlanItem, Product, Shipment
from .extraction import en_name_from_raw
from .models import Customs, Listing

BOXES_PATH = "/amzStaServer/openapi/inbound-shipment/listShipmentBoxes"
OUT_DIR = Path(settings.BASE_DIR) / "data" / "forms"
IMG_DIR = Path(settings.BASE_DIR) / "data" / "img_cache"
TPL_DIR = Path(settings.BASE_DIR) / "data" / "templates"

NATION_CODE = {
    "德国": "DE", "法国": "FR", "英国": "GB", "意大利": "IT", "西班牙": "ES",
    "波兰": "PL", "荷兰": "NL", "比利时": "BE", "瑞典": "SE", "美国": "US",
    "加拿大": "CA", "日本": "JP", "澳大利亚": "AU", "墨西哥": "MX",
}


def _tpl(rel: str, fallback: Path) -> Path:
    """模板优先用仓库内 data/templates,其次桌面(历史路径)。"""
    p = TPL_DIR / rel
    return p if p.exists() else fallback


LAYOUTS = {
    "开源通达": {
        "template": _tpl("开源通达发票模板.xlsx",
                         Path.home() / "Desktop" / "货件信息" / "开源通达" / "开源通达滑雪镜德国.xlsx"),
        "sheet": "发票模板",
        "head": {"order": "B1", "channel": "B2", "warehouse": "B3", "contact": "B4",
                 "company": "B5", "addr1": "B6", "city": "B7", "state": "B8",
                 "zip": "B9", "country": "B10", "phone": "B11", "email": "B12",
                 "tax": "B13", "box_count": "B14", "customs": "B15", "clearance": "B16",
                 "vat": "F10", "eori": "F11", "reg_company": "F12", "reg_addr": "F13",
                 "insurance_amount": "F14", "shop_link": "F16"},
        "flags": {"currency": "F9"},
        "detail_start": 18,
        "cols": {"box": "A", "box_qty": "B", "bw": "C", "bl": "D", "bd": "E", "bh": "F",
                 "cn": "G", "en": "H", "price": "I", "qty": "J", "material": "K",
                 "hs": "L", "use": "M", "brand": "N", "brand_type": "O", "model": "P",
                 "url": "Q", "pic": "R", "po": "S"},
        "numeric": ("price", "qty", "box_qty", "bw", "bl", "bd", "bh"),
        "required": ("box", "box_qty", "bw", "bl", "bd", "bh", "cn", "en", "price", "qty",
                     "material", "hs", "use", "brand", "model", "url", "pic"),
        "box_format": "{box}-{qty}",
    },
    "通用": {
        "template": _tpl("物流下单发票-海外仓模板.xlsx",
                         Path.home() / "Desktop" / "货件信息" / "物流下单发票-资料填写 - 海外仓.xlsx"),
        "head": {"order": "B2", "channel": "B3", "addr_type": "B4", "warehouse": "B5",
                 "contact": "B6", "company": "B7", "addr1": "B8", "addr2": "B9",
                 "city": "B10", "state": "B11", "zip": "B12", "country": "B13",
                 "phone": "B14", "email": "B15", "box_count": "B17",
                 "customs": "F10", "tax": "F11", "vat": "F12", "currency": "F14"},
        "flags": {"currency": "F14"},
        "detail_start": 19,
        "cols": {"box": "A", "box_ref": "B", "bw": "C", "bl": "D", "bd": "E", "bh": "F",
                 "en": "G", "cn": "H", "price": "I", "cg_price": "J", "qty": "K",
                 "qty_total": "L", "sku": "M", "hs": "N", "brand": "O", "model": "P",
                 "material": "Q", "use": "R", "url": "S", "pic": "T", "unit_kg": "U",
                 "descr": "V"},
        "numeric": ("price", "cg_price", "qty", "qty_total", "bw", "bl", "bd", "bh",
                    "unit_kg"),
        "required": ("box", "bw", "bl", "bd", "bh", "en", "cn", "price", "cg_price",
                     "qty", "qty_total", "hs", "brand", "model", "material", "use", "pic"),
    },
}

PROVIDER_ALIASES = ("开源通达", "欧克", "百易", "第一卡航", "运达通", "智谷",
                    "英美跨境", "顺利速运", "嘀嗒嘀", "六陆", "天美通", "胜云",
                    "纽酷", "新启天", "乐天", "鸿泰辉", "艾诞", "诺派星云")

CURRENCY_BY_COUNTRY = {
    **{c: "EUR" for c in ("DE", "FR", "IT", "ES", "NL", "BE", "AT", "IE", "PT",
                          "FI", "GR", "LT", "LV", "EE", "SK", "SI", "LU", "CY", "MT",
                          "HR")},
    "GB": "GBP", "UK": "GBP", "CH": "CHF", "NO": "NOK", "DK": "DKK", "SE": "SEK",
    "PL": "PLN", "CZ": "CZK", "HU": "HUF", "RO": "RON", "BG": "BGN",
    "US": "USD", "CA": "CAD", "JP": "JPY", "AU": "AUD", "MX": "MXN",
}
SRC_RANK = {"lingxing": 0, "form": 1, "manual": 2, "template": 3}


def norm_provider(name: str) -> str:
    for key in PROVIDER_ALIASES:
        if key in (name or ""):
            return key
    return name or ""


def en_from_raw(raw: dict) -> str:
    return en_name_from_raw(raw)


def resolve_customs(sku: str, provider: str, country: str):
    """报关行查找:先精确命中 (SKU × 规范货代 × 国家);没有就用同 SKU 同国家
    其他货代的备案(品名/HS/单价按 SKU 固定),仍不借别国。"""
    p, c = norm_provider(provider), (country or "").upper()
    if not (sku and p and c):
        return None
    rows = [r for r in Customs.objects.filter(sku=sku, country=c)
            if norm_provider(r.provider) == p and r.checked != "rejected"]
    if not rows:   # 同国其他货代备案:报关值按 SKU 固定,国家维度保留
        rows = [r for r in Customs.objects.filter(sku=sku, country=c)
                if r.checked != "rejected"
                and r.name_cn and r.hs_code and r.price is not None]
        if len({(r.name_cn, r.hs_code, str(r.price)) for r in rows}) > 1:
            return None      # 同国备案互相矛盾,不猜
    if not rows:
        return None
    rows.sort(key=lambda r: (SRC_RANK.get(r.src, 9), -r.updated_at.timestamp()))
    return rows[0]


def product_pic(product: Product | None, fallback: str = "") -> str:
    if fallback:
        return fallback
    raw = (product.raw_json if product else None) or {}
    pics = raw.get("picture_list") or []
    return (pics[0].get("pic_url") if pics and isinstance(pics[0], dict) else "") \
        or raw.get("pic_url") or ""


def _download_pic(url: str) -> Path | None:
    """下载并校验是真图片(PIL 能解码)才落缓存;失败返回 None。"""
    if not url:
        return None
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.md5(url.encode()).hexdigest()[:16]
    for ext in (".jpg", ".png", ".jpeg", ".webp"):
        p = IMG_DIR / (key + ext)
        if p.exists() and p.stat().st_size > 200:
            return p
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        data = opener.open(req, timeout=30).read()
        if len(data) < 200:
            return None
        from PIL import Image as PILImage
        im = PILImage.open(_io.BytesIO(data))
        im.verify()
        ext = "." + (im.format or "JPEG").lower().replace("jpeg", "jpg")
        dst = IMG_DIR / (key + ext)
        # 并发下载时写临时文件再原子替换,别让另一个线程/进程读到半张图。
        # Windows 上目标文件被别的线程打开时 replace 会 WinError 32,短暂重试。
        tmp = dst.with_name(
            dst.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        for attempt in range(3):
            try:
                tmp.replace(dst)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(0.1)
        return dst
    except Exception:
        return None


def _clear_detail(ws, start: int):
    """清空明细区(样例行+残留),从 start 到表尾。"""
    for r in range(start, ws.max_row + 1):
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            cell.value = None
            cell.hyperlink = None


_DETAIL = "/erp/sc/routing/storage/shipment/getInboundShipmentListMwsDetail"
# 发货单号 -> 实时核验过的 FBA 集合;None = 详情接口失败(本次进程内不再重试)
_FBA_SET_CACHE: dict[str, frozenset[str] | None] = {}


def _shipment_has_fba(ship, fba: str) -> bool:
    """本地 raw 只当线索;必须用实时发货单详情确认这张 FBA 还在单里。
    一张发货单只查一次详情:同单多 FBA / 同批次重复调用不再重复打接口。"""
    sn = ship.shipment_sn
    if sn in _FBA_SET_CACHE:
        got = _FBA_SET_CACHE[sn]
        return bool(got and fba in got)
    detail, err = client.call(_DETAIL, {"shipment_sn": sn})
    if err:   # 瞬时失败不缓存,下次调用还能再试(缓存 False 会把这张单永久判成无此 FBA)
        return False
    got = frozenset(
        p.get("shipment_id")
        for b in (detail or {}).get("box_list") or []
        for p in b.get("box_skus") or [] if p.get("shipment_id"))
    _FBA_SET_CACHE[sn] = got
    return fba in got


# FBA -> 候选发货单索引。每次调用都全表 string(raw_json) 太慢(1499 行 ≈ 0.2s,
# 一次管线要扫好几遍);按 (行数, 最后同步时间) 失效,同步落库后自动重建。
_FBA_INDEX: dict[str, list] | None = None
_FBA_INDEX_KEY: tuple | None = None
_INDEX_LOCK = threading.Lock()


def _fba_index() -> dict[str, list]:
    from django.db.models import Count, Max

    global _FBA_INDEX, _FBA_INDEX_KEY
    agg = Shipment.objects.aggregate(n=Count("id"), latest=Max("synced_at"))
    key = (agg["n"], agg["latest"])
    if _FBA_INDEX is not None and key == _FBA_INDEX_KEY:
        return _FBA_INDEX
    with _INDEX_LOCK:
        if _FBA_INDEX is not None and key == _FBA_INDEX_KEY:
            return _FBA_INDEX
        idx = _build_fba_index()
        _FBA_INDEX, _FBA_INDEX_KEY = idx, key
        return idx


def _build_fba_index() -> dict[str, list]:
    from types import SimpleNamespace

    idx: dict[str, list] = {}
    rows = Shipment.objects.only(
        "shipment_sn", "logistics_channel_name", "logistics_provider_name",
        "destination_fulfillment_center_id", "raw_json").order_by("id")
    for s in rows:
        keys = set()
        for tok in re.findall(r"FBA[0-9A-Z]{6,}", str(s.raw_json or "")):
            keys.update((tok, tok[:12]))   # 箱号/长串取前 12 位货件号
        if not keys:
            continue
        ns = SimpleNamespace(
            shipment_sn=s.shipment_sn,
            logistics_channel_name=s.logistics_channel_name,
            logistics_provider_name=s.logistics_provider_name,
            destination_fulfillment_center_id=s.destination_fulfillment_center_id)
        for f in keys:
            idx.setdefault(f, []).append(ns)
    return idx


def shipment_for_fba(fba: str):
    for s in _fba_index().get(fba, []):
        if _shipment_has_fba(s, fba):
            return s
    return None


def plan_provider(plan_seq: str) -> str:
    """计划 → 货代(原始领星名)。

    口径(用户 2026-12-07 定):以发货计划当前渠道为准 —— 运营改过渠道后,
    分仓快照里的旧货代不能盖过计划渠道;快照仅当渠道解析不到时兜底。"""
    from jiansu_logistics.lingxing.models import ShipmentPlan

    items = list(PlanItem.objects.filter(plan__seq=plan_seq))
    it = next((x for x in items if x.logistics_name), None) or (items[0] if items else None)
    channel = None
    if it is not None:
        if it.logistics_channel_id:
            channel = Channel.objects.filter(lingxing_id=str(it.logistics_channel_id)).first()
        if channel is None and it.logistics_name:
            channel = Channel.objects.filter(channel_name=it.logistics_name).first()
    if channel and channel.provider_name:
        return channel.provider_name
    plan = ShipmentPlan.objects.filter(seq=plan_seq).first()
    return (plan.provider_name if plan else "") or ""


def plan_context(plan_seq: str, fba: str) -> tuple[dict | None, str | None]:
    items = list(PlanItem.objects.filter(plan__seq=plan_seq))
    if not items:
        return None, f"本地没有批次 {plan_seq} 的行,先 sync_master --only plans"
    it = next((x for x in items if fba in str(x.raw_json or "")), None)
    if it is None:
        return None, f"批次 {plan_seq} 里没有 FBA {fba} 的计划行"
    sid = it.sid or next((x.sid for x in items if x.sid), None)
    ship = shipment_for_fba(fba)
    channel = Channel.objects.filter(channel_name=it.logistics_name).first()
    provider = (ship.logistics_provider_name if ship
                else (plan_provider(plan_seq) or (channel.provider_name if channel else "")))
    return {
        "seq": plan_seq, "fba": fba, "sid": sid,
        "channel": (ship.logistics_channel_name if ship
                    else (it.logistics_name or it.method_name)),
        "provider": provider,
        "country": NATION_CODE.get(it.nation or "", ""),
        "wh": ((ship.destination_fulfillment_center_id or "").split(",")[0]
               if ship else ""),
    }, None


ADDR_REQUIRED = ("(name|contact)", "company", "addr1", "city", "zip", "country")


def address_for_fba(plan_seq: str, fba: str) -> tuple[dict | None, str | None]:
    """已确认分仓方案里与这个 FBA 精确对应的货件地址;取不到报错,不落模板样例。"""
    from jiansu_logistics.lingxing import packing_ops, placement_ops, sta_ops
    from jiansu_logistics.lingxing.util import is_accepted

    link, err = packing_ops.sta_link_for_fba(plan_seq, fba)
    if err:
        return None, err
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_view = pool.submit(placement_ops.placement_options, plan_seq, fba)
        f_detail = pool.submit(sta_ops.fetch_detail, link["sid"],
                               link["inbound_plan_id"])
        view, err = f_view.result()
        if err:
            return None, err
        detail, err = f_detail.result()
        if err:
            return None, f"读 STA 详情失败: {err}"
    accepted = [o for o in view.get("options") or [] if is_accepted(o.get("status"))]
    if not accepted:
        return None, "分仓还没确认,不能出发票"
    shid_to_fba = {s.get("shipmentId"): s.get("shipmentConfirmationId")
                   for s in (detail or {}).get("shipmentList") or []}
    for opt in accepted:
        for s in opt.get("shipments") or []:
            if shid_to_fba.get(s.get("shipment_id")) != fba:
                continue
            a = s.get("address") or {}
            addr = {
                "warehouse": s.get("wh") or "",
                "contact": a.get("name") or a.get("shipperName") or "",
                "company": a.get("company") or a.get("companyName") or "",
                "addr1": a.get("addressLine1") or "",
                "addr2": a.get("addressLine2") or "",
                "city": a.get("city") or "",
                "state": a.get("stateOrProvinceCode") or "",
                "zip": a.get("postalCode") or "",
                "country": a.get("countryCode") or "",
                "phone": a.get("phoneNumber") or "",
                "email": a.get("email") or "",
            }
            lack = [k for k in ("contact", "company", "addr1", "city", "zip", "country")
                    if not addr[k]]
            if lack:
                return None, f"已确认分仓地址缺字段 {lack}(FBA {fba}),不出发票"
            return addr, None
    return None, f"已确认分仓方案里找不到 {fba} 的货件地址"


def qty_totals(rows: list[dict]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for row in rows:
        totals[row["sku"]] = totals.get(row["sku"], 0) + int(row["qty"] or 0)
    return totals


def fetch_boxes(sid: int, fba: str) -> tuple[list[dict], str | None]:
    data, err = client.call(BOXES_PATH, {"sid": sid, "shipmentConfirmationId": fba})
    if err:
        return [], err
    out = []
    for sh in (data or {}).get("shipmentList") or []:
        out.extend(sh.get("shipmentPackingList") or [])
    out.sort(key=lambda b: str(b.get("boxId") or ""))
    return out, (None if out else f"STA 没回箱子({fba})")


def _dec(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None


def build_rows(ctx: dict, boxes: list[dict], lay: dict | None = None
               ) -> tuple[list[dict], list[dict], list[dict]]:
    """逐箱校验并生成行。任何缺字段/混箱都进 missing/mixed,由 build() 统一判失败。"""
    lay = lay or LAYOUTS["通用"]
    need = set(lay.get("required") or ())
    rows, mixed, missing = [], [], []
    target_cur = CURRENCY_BY_COUNTRY.get((ctx.get("country") or "").upper(), "")

    def sku_for(p: dict) -> str:
        sku = (p.get("sku") or "").strip()
        if sku:
            return sku
        msku = (p.get("msku") or "").strip()
        if not msku:
            return ""
        hits = list(Listing.objects.filter(msku=msku, sku__gt=""))
        if ctx.get("sid"):
            hits = [h for h in hits if not h.sid or str(h.sid) == str(ctx["sid"])]
        skus = {h.sku for h in hits}
        return skus.pop() if len(skus) == 1 else ""

    for b in boxes:
        box_id = b.get("boxId")
        prods = b.get("productList") or []
        if not prods:
            missing.append({"箱号": box_id, "原因": "领星这箱没有产品明细"})
            continue
        if len(prods) > 1:
            mixed.append({"箱号": box_id,
                          "内容": " + ".join(f"{p.get('sku') or p.get('msku')}"
                                            f"×{p.get('quantityInBox')}" for p in prods)})
            continue
        p0 = prods[0]
        sku = sku_for(p0)
        if not sku:
            missing.append({"箱号": box_id,
                            "原因": f"msku {p0.get('msku') or '?'} 换算不出唯一本地 SKU"})
            continue
        cus = resolve_customs(sku, ctx.get("provider") or "", ctx.get("country") or "")
        prod = Product.objects.filter(sku=sku).first()
        en = en_from_raw(cus.raw_json) if cus else ""
        qty = p0.get("quantityInBox")
        try:
            qty = int(qty)
        except (TypeError, ValueError):
            qty = 0
        row = {
            "box": box_id, "box_ref": "",
            "bw": b.get("weight"), "bl": b.get("length"),
            "bd": b.get("width"), "bh": b.get("height"),
            "en": en, "cn": cus.name_cn if cus else "",
            "price": cus.price if cus else None,
            "cg_price": prod.cg_price if prod else None,
            "qty": qty, "qty_total": qty, "sku": sku,
            "hs": cus.hs_code if cus else "", "brand": cus.brand if cus else "",
            "model": cus.model if cus else "", "material": cus.material if cus else "",
            "use": cus.usage if cus else "",
            "url": (cus.link if cus else "") or "",
            "pic": product_pic(prod, p0.get("url") or ""),
            "unit_kg": (float(Decimal(str(prod.net_g)) / 1000) if prod and prod.net_g else ""),
            "descr": (prod.description if prod else "")[:200],
        }
        if qty <= 0:
            missing.append({"箱号": box_id, "sku": sku, "原因": f"箱内数量无效: {p0.get('quantityInBox')}"})
            continue
        if cus is None:
            missing.append({"箱号": box_id, "sku": sku,
                            "原因": f"没有精确报关行(SKU×{ctx.get('provider')}×{ctx.get('country')})"})
            continue
        if cus.currency and cus.currency.upper() != target_cur:
            missing.append({"箱号": box_id, "sku": sku,
                            "原因": f"报关币种 {cus.currency} ≠ 发票币种 {target_cur}"})
            continue
        lack = [k for k in need if row.get(k) in (None, "")]
        if lack:
            missing.append({"箱号": box_id, "sku": sku,
                            "原因": "缺 " + "/".join(sorted(lack))})
            continue
        rows.append(row)
    if not missing and not mixed and len(rows) != len(boxes):
        missing.append({"箱号": "-", "原因": f"明细行数 {len(rows)} ≠ 箱数 {len(boxes)}"})
    return rows, mixed, missing


# 国家 → 税制(业务口径:德国包税;法/英/西/意走自税递延,其余国家不默认)。
# 渠道名里常带「递延」二字(运输术语),不能拿来判税制。
COUNTRY_TAX = {"DE": "包税", "FR": "自税递延", "GB": "自税递延",
               "ES": "自税递延", "IT": "自税递延"}


def derive_tax(channel: str, country: str = "") -> str:
    ctry = (country or "").upper().strip()
    if ctry in COUNTRY_TAX:
        return COUNTRY_TAX[ctry]
    text = channel or ""
    if "自税" in text or "VAT" in text.upper() or "PVA" in text:
        return "自税递延"
    if "递延" in text:
        return "自税递延"
    if "包税" in text:
        return "包税"
    return ""


def build(fba: str, plan_seq: str, layout: str | None = None,
          out: str | None = None, images: bool = True, *,
          tax: str = "", customs_mode: str = "买单报关", clearance: str = "",
          vat: str = "", eori: str = "", reg_company: str = "", reg_addr: str = "",
          shop_link: str = "", insurance_amount: str = "",
          overwrite: bool = False) -> tuple[dict | None, str | None]:
    ctx, err = plan_context(plan_seq, fba)
    if err:
        return None, err
    if not (ctx.get("provider") and ctx.get("country")):
        return None, (f"批次 {plan_seq} 货代/国家解析失败"
                      f"(provider={ctx.get('provider') or '空'} country={ctx.get('country') or '空'}),"
                      "先补主数据,不出发票")
    key = layout or "通用"
    lay = LAYOUTS.get(key)
    if not lay:
        return None, f"没有 {key} 的发票模板(现有: {' / '.join(LAYOUTS)})"
    if not Path(lay["template"]).exists():
        return None, f"模板不在了: {lay['template']}"
    if not ctx["sid"]:
        return None, f"批次 {plan_seq} 没有店铺 sid"

    tax = tax or derive_tax(ctx.get("channel") or "", ctx.get("country") or "")
    if not tax:
        return None, "无法从渠道名推断交税方式:给 --tax(包税/自税递延)"
    need_tax_id = layout_has(lay, "vat") and ("自税" in tax or "递延" in tax)
    if need_tax_id and not (vat and eori):
        return None, f"交税方式「{tax}」必须给 --vat 和 --eori,不落模板样例"

    country_up = (ctx.get("country") or "").upper()
    if country_up not in CURRENCY_BY_COUNTRY:
        return None, (f"没有 {ctx.get('country') or '空'} 的申报币种映射;"
                      "先在 invoice_ops.CURRENCY_BY_COUNTRY 补,不默认 EUR")
    # 箱明细与分仓地址互不依赖,并发拉;build_rows 在等地址时先算
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_boxes = pool.submit(fetch_boxes, ctx["sid"], fba)
        f_addr = pool.submit(address_for_fba, plan_seq, fba)
        boxes, err = f_boxes.result()
        if err:
            return None, err
        rows, mixed, missing = build_rows(ctx, boxes, lay)
        rep = {"fba": fba, "path": None, "rows": len(rows), "images": 0,
               "boxes": len(boxes), "mixed": mixed, "missing": missing}
        if mixed or missing:
            tips = [f"混装箱 {m['箱号']} {m['内容']}" for m in mixed]
            tips += [f"{m.get('箱号')} {m.get('sku', '')}: {m['原因']}" for m in missing]
            return rep, "发票不能生成(整单失败,不落盘):\n  " + "\n  ".join(tips)
        addr, aerr = f_addr.result()
    if aerr:
        return rep, aerr

    # 图片先全部验证,缺一张就失败;按 SKU 去重后并发下载(外链 CDN,串行太慢)
    pics: dict[str, Path | None] = {}
    if images and lay.get("cols", {}).get("pic"):
        urls: dict[str, str] = {}
        for row in rows:
            urls.setdefault(row["sku"], row.get("pic") or "")
        with ThreadPoolExecutor(max_workers=min(6, len(urls) or 1)) as pool:
            pics_list = list(pool.map(_download_pic, urls.values()))
        pics = dict(zip(urls, pics_list))
        for row in rows:
            if not pics.get(row["sku"]):
                missing.append({"箱号": row["box"], "sku": row["sku"],
                                "原因": "产品图片没拿到/解码失败"})
    if missing:
        tips = [f"{m.get('箱号')} {m.get('sku', '')}: {m['原因']}" for m in missing]
        return rep, "发票不能生成(整单失败,不落盘):\n  " + "\n  ".join(tips)

    totals = qty_totals(rows)
    for row in rows:
        row["qty_total"] = totals[row["sku"]]

    wb = openpyxl.load_workbook(lay["template"])
    ws = wb[lay["sheet"]] if lay.get("sheet") in wb.sheetnames else wb[wb.sheetnames[0]]
    _clear_detail(ws, lay["detail_start"])
    ws._images = []

    currency = CURRENCY_BY_COUNTRY[country_up]
    vals = {"order": fba, "channel": ctx["channel"], "addr_type": "FBA仓库",
            "box_count": len(rows), "customs": customs_mode, "tax": tax,
            "clearance": clearance, "vat": vat, "eori": eori,
            "reg_company": reg_company, "reg_addr": reg_addr,
            "shop_link": shop_link, "insurance_amount": insurance_amount,
            **addr}
    # 头部全部显式写:有值写值,没值清空模板样例(绝不继承样例报关/税/地址)
    for k, cell in lay["head"].items():
        v = currency if k == "currency" else vals.get(k)
        ws[cell] = v if v not in (None, "") else None
    if lay.get("flags", {}).get("currency"):
        ws[lay["flags"]["currency"]] = currency

    r = lay["detail_start"]
    n_img = 0
    for row in rows:
        row["box_qty"] = row.get("qty")
        if lay.get("box_format"):
            row["box"] = lay["box_format"].format(box=row.get("box"), qty=row.get("qty"))
        for k, col in lay["cols"].items():
            if k == "pic":
                continue
            v = row.get(k)
            if v in (None, ""):
                continue
            if k in lay["numeric"]:
                d = _dec(v)
                v = int(d) if d is not None and d == d.to_integral_value() else (
                    float(d) if d is not None else v)
            ws[f"{col}{r}"] = v
        if images and lay.get("cols", {}).get("pic"):
            pic = pics.get(row["sku"])
            if pic:
                try:
                    im = XLImage(str(pic))
                    ratio = im.height / im.width if im.width else 1
                    im.width = 72
                    im.height = int(72 * ratio)
                    ws.add_image(im, f"{lay['cols']['pic']}{r}")
                    n_img += 1
                except Exception:
                    return rep, f"{row['sku']} 图片嵌表失败"
        r += 1

    safe = re.sub(r'[\\/:*?"<>|\s]+', "", f"{key}发票_{fba}")
    out_path = Path(out) if out else OUT_DIR / f"{safe}.xlsx"
    if out_path.exists() and not overwrite:
        return rep, f"目标文件已存在: {out_path}(确认覆盖加 --overwrite)"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    wb.save(tmp)
    tmp.replace(out_path)

    rep.update({"path": str(out_path), "images": n_img,
                "sha256": hashlib.sha256(Path(out_path).read_bytes()).hexdigest()})
    return rep, None


def layout_has(lay: dict, key: str) -> bool:
    return key in (lay.get("head") or {})
