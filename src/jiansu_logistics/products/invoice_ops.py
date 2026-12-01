"""物流下单发票:按 FBA 货件出一张货代发票(一箱一行)。

移植自 meayll-kol/influencers/invoice.py,数据源改本项目:
- 箱/箱内 SKU:领星 listShipmentBoxes(自带 productList/图片 URL)
- 报关字段:products.Customs(SKU × 货代 × 国家),英文名从 raw_json 表头取
- 采购价/净重/描述:lingxing.Product
规则(沿用):
- 混装箱(一箱多 SKU)不自动拆,报出来人工处理
- 产品图片要嵌图,不是填 URL
- 只填模板带 * 的列
"""
import hashlib
import re
import urllib.request
from pathlib import Path

import openpyxl
from django.conf import settings
from openpyxl.drawing.image import Image as XLImage

from jiansu_logistics.lingxing import client
from jiansu_logistics.lingxing.models import Channel, PlanItem, Product, Shipment
from jiansu_logistics.lingxing.placement_ops import placement_options
from .extraction import en_name_from_raw
from .models import Customs, Listing

BOXES_PATH = "/amzStaServer/openapi/inbound-shipment/listShipmentBoxes"
OUT_DIR = Path(settings.BASE_DIR) / "data" / "forms"
IMG_DIR = Path(settings.BASE_DIR) / "data" / "img_cache"

NATION_CODE = {
    "德国": "DE", "法国": "FR", "英国": "GB", "意大利": "IT", "西班牙": "ES",
    "波兰": "PL", "荷兰": "NL", "比利时": "BE", "瑞典": "SE", "美国": "US",
}

LAYOUTS = {
    "开源通达": {
        "template": Path.home() / "Desktop" / "货件信息" / "开源通达" / "开源通达滑雪镜德国.xlsx",
        "sheet": "发票模板",
        "head": {"order": "B1", "channel": "B2", "warehouse": "B3", "contact": "B4",
                 "company": "B5", "addr1": "B6", "city": "B7", "state": "B8",
                 "zip": "B9", "country": "B10", "phone": "B11", "email": "B12",
                 "tax": "B13", "box_count": "B14", "customs": "B15", "clearance": "B16"},
        "flags": {"currency": "F10"},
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
        "template": Path.home() / "Desktop" / "货件信息" / "物流下单发票-资料填写 - 海外仓.xlsx",
        "head": {"order": "B2", "channel": "B3", "addr_type": "B4", "warehouse": "B5",
                 "contact": "B6", "company": "B7", "addr1": "B8", "addr2": "B9",
                 "city": "B10", "state": "B11", "zip": "B12", "country": "B13",
                 "phone": "B14", "email": "B15", "box_count": "B17"},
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


def norm_provider(name: str) -> str:
    for key in PROVIDER_ALIASES:
        if key in (name or ""):
            return key
    return name or ""


def en_from_raw(raw: dict) -> str:
    return en_name_from_raw(raw)


def resolve_customs(sku: str, provider: str, country: str):
    """SKU × 货代 × 国家优先,逐级放宽;都不中返回 None。"""
    qs = Customs.objects.filter(sku=sku)
    if not qs.exists():
        return None
    p = norm_provider(provider)
    for flt in ({"provider": p, "country": country},
                {"provider": p}, {"country": country}, {}):
        row = qs.filter(**flt).order_by("-updated_at").first()
        if row:
            return row
    return None


def product_pic(product: Product | None, fallback: str = "") -> str:
    if fallback:
        return fallback
    raw = (product.raw_json if product else None) or {}
    pics = raw.get("picture_list") or []
    return (pics[0].get("pic_url") if pics and isinstance(pics[0], dict) else "") \
        or raw.get("pic_url") or ""


def _download_pic(url: str) -> Path | None:
    if not url:
        return None
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(url.split("?")[0]).suffix.lower() or ".jpg"
    dst = IMG_DIR / (hashlib.md5(url.encode()).hexdigest()[:16] + ext)
    if dst.exists() and dst.stat().st_size > 0:
        return dst
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        # 图片走直连:SOCKS 代理只有 requests 能识别,urllib 碰到 socks5h 会直接失败
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        data = opener.open(req, timeout=30).read()
        if len(data) < 200:
            return None
        dst.write_bytes(data)
        return dst
    except Exception:
        return None


def _clear_detail(ws, start: int, keep_rows: int = 300):
    for r in range(start, start + keep_rows):
        for c in range(1, ws.max_column + 1):
            ws.cell(row=r, column=c).value = None
        if r > start and ws.cell(row=r, column=1).value in (None, ""):
            break


_DETAIL = "/erp/sc/routing/storage/shipment/getInboundShipmentListMwsDetail"
_verified: dict[tuple[str, str], bool] = {}


def _shipment_has_fba(ship, fba: str) -> bool:
    """本地 raw 只当线索;必须用实时发货单详情确认这张 FBA 还在单里。"""
    key = (ship.shipment_sn, fba)
    if key in _verified:
        return _verified[key]
    detail, err = client.call(_DETAIL, {"shipment_sn": ship.shipment_sn})
    ok = False
    if not err:
        for b in (detail or {}).get("box_list") or []:
            for p in b.get("box_skus") or []:
                if p.get("shipment_id") == fba:
                    ok = True
                    break
    _verified[key] = ok
    return ok


def shipment_for_fba(fba: str):
    """本地 raw 找到候选后再实时核验;防止重建 STA 后的旧映射误挂。"""
    for s in Shipment.objects.only("shipment_sn", "logistics_channel_name",
                                   "logistics_provider_name",
                                   "destination_fulfillment_center_id", "raw_json"):
        if fba in str(s.raw_json or "") and _shipment_has_fba(s, fba):
            return s
    return None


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
                else (channel.provider_name if channel else ""))
    return {
        "seq": plan_seq, "fba": fba, "sid": sid,
        "channel": (ship.logistics_channel_name if ship
                    else (it.logistics_name or it.method_name)),
        "provider": provider,
        "country": NATION_CODE.get(it.nation or "", ""),
        "wh": ((ship.destination_fulfillment_center_id or "").split(",")[0]
               if ship else ""),
    }, None


def stamp_address(plan_seq: str, target_wh: str = "") -> dict:
    """已确认分仓方案的地址;按目标仓选货件,拿不到返回空 dict(不阻塞出发票)。"""
    view, err = placement_options(plan_seq)
    if err or not view:
        return {}
    for opt in view.get("options") or []:
        if str(opt.get("status")).upper() != "ACCEPTED":
            continue
        ships = opt.get("shipments") or []
        if not ships:
            continue
        pick = next((s for s in ships if s.get("wh") == target_wh), ships[0])
        a = pick.get("address") or {}
        return {
            "warehouse": pick.get("wh") or "",
            "contact": a.get("name") or a.get("shipperName") or "",
            "company": a.get("company") or a.get("companyName") or "",
            "addr1": a.get("addressLine1") or "",
            "addr2": a.get("addressLine2") or "",
            "city": a.get("city") or "",
            "state": a.get("stateOrProvinceCode") or "",
            "zip": a.get("postalCode") or "",
            "country": a.get("countryCode") or "",
            "phone": a.get("phoneNumber") or "",
        }
    return {}


def qty_totals(rows: list[dict]) -> dict[str, int]:
    """同一 SKU 跨箱合计(模板「总数量*」列)。"""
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


def build_rows(ctx: dict, boxes: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    rows, mixed, missing = [], [], []
    for b in boxes:
        prods = b.get("productList") or []
        if len(prods) > 1:
            mixed.append({"箱号": b.get("boxId"),
                          "内容": " + ".join(f"{p.get('sku') or p.get('msku')}×{p.get('quantityInBox')}"
                                            for p in prods)})
            continue
        if not prods:
            missing.append({"箱号": b.get("boxId"), "原因": "领星这箱没有产品明细"})
            continue
        p0 = prods[0]
        sku = p0.get("sku") or ""
        if not sku:
            hit = Listing.objects.filter(msku=p0.get("msku")).first()
            sku = hit.sku if hit else ""
        if not sku:
            missing.append({"箱号": b.get("boxId"),
                            "原因": f"msku {p0.get('msku')} 换算不出本地 SKU"})
            continue
        cus = resolve_customs(sku, ctx["provider"], ctx["country"])
        prod = Product.objects.filter(sku=sku).first()
        en = en_from_raw(cus.raw_json) if cus else ""
        lack = [k for k, v in (("cn", cus.name_cn if cus else ""),
                               ("en", en),
                               ("hs", cus.hs_code if cus else ""),
                               ("price", cus.price if cus else "")) if not v]
        if lack:
            missing.append({"箱号": b.get("boxId"), "sku": sku,
                            "原因": "报关行缺 " + "/".join(lack) +
                                    f"(货代={ctx['provider']} 国家={ctx['country']})"})
        qty = p0.get("quantityInBox") or b.get("total") or 0
        rows.append({
            "box": b.get("boxId"), "box_ref": "",
            "bw": b.get("weight"), "bl": b.get("length"),
            "bd": b.get("width"), "bh": b.get("height"),
            "en": en, "cn": cus.name_cn if cus else "",
            "price": cus.price if cus else "", "cg_price": prod.cg_price if prod else "",
            "qty": qty, "qty_total": qty, "sku": sku,
            "hs": cus.hs_code if cus else "", "brand": cus.brand if cus else "",
            "model": cus.model if cus else "", "material": cus.material if cus else "",
            "use": cus.usage if cus else "",
            "url": (cus.link if cus else "") or p0.get("url") or "",
            "pic": product_pic(prod, p0.get("url") or ""),
            "unit_kg": (round(float(prod.net_g) / 1000.0, 4)
                        if prod and prod.net_g else ""),
            "descr": (prod.description if prod else "")[:200],
        })
    return rows, mixed, missing


def build(fba: str, plan_seq: str, layout: str | None = None,
          out: str | None = None, images: bool = True) -> tuple[dict | None, str | None]:
    ctx, err = plan_context(plan_seq, fba)
    if err:
        return None, err
    key = layout or "通用"
    lay = LAYOUTS.get(key)
    if not lay:
        return None, f"没有 {key} 的发票模板(现有: {' / '.join(LAYOUTS)})"
    if not lay["template"].exists():
        return None, f"模板不在了: {lay['template']}"
    if not ctx["sid"]:
        return None, f"批次 {plan_seq} 没有店铺 sid"

    boxes, err = fetch_boxes(ctx["sid"], fba)
    if err:
        return None, err
    rows, mixed, missing = build_rows(ctx, boxes)
    if not rows:
        return {"fba": fba, "path": None, "rows": 0, "images": 0,
                "boxes": len(boxes), "mixed": mixed, "missing": missing}, None

    # 总数量 = 同一 SKU 跨箱合计(模板「总数量*」列);同 SKU 每行都用同一个总数
    totals = qty_totals(rows)
    for row in rows:
        row["qty_total"] = totals[row["sku"]]

    addr = stamp_address(plan_seq, ctx.get("wh") or "")
    wb = openpyxl.load_workbook(lay["template"])
    ws = wb[lay["sheet"]] if lay.get("sheet") in wb.sheetnames else wb[wb.sheetnames[0]]
    _clear_detail(ws, lay["detail_start"])
    ws._images = []

    vals = {"order": fba, "channel": ctx["channel"], "addr_type": "FBA仓库",
            "box_count": len(boxes), **addr}
    for k, cell in lay["head"].items():
        if vals.get(k) not in (None, ""):
            ws[cell] = vals[k]
    if lay.get("flags", {}).get("currency"):
        ws[lay["flags"]["currency"]] = {"GB": "GBP", "US": "USD"}.get(
            ctx.get("country"), "EUR")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    r = lay["detail_start"]
    n_img = 0
    for row in rows:
        row["box_qty"] = row.get("qty")
        if lay.get("box_format"):
            row["box"] = lay["box_format"].format(box=row.get("box"), qty=row.get("qty"))
        for k, col in lay["cols"].items():
            if k not in lay["required"] or k == "pic":
                continue
            v = row.get(k)
            if v in (None, ""):
                continue
            ws[f"{col}{r}"] = float(v) if k in lay["numeric"] else v
        if images:
            pic = _download_pic(row.get("pic"))
            if not pic:
                missing.append({"箱号": row.get("box"), "sku": row.get("sku"),
                                "原因": "产品图片没拿到(URL 空的或下载失败)"})
            else:
                try:
                    im = XLImage(str(pic))
                    im.width, im.height = 72, 72
                    ws.add_image(im, f"{lay['cols']['pic']}{r}")
                    ws.row_dimensions[r].height = 1.9 / 0.0353
                    n_img += 1
                except Exception:
                    missing.append({"箱号": row.get("box"), "sku": row.get("sku"),
                                    "原因": "图片嵌表失败"})
        r += 1

    out = out or str(OUT_DIR / f"{key}发票_{fba}.xlsx")
    wb.save(out)
    return {"fba": fba, "path": out, "rows": len(rows), "images": n_img,
            "boxes": len(boxes), "mixed": mixed, "missing": missing}, None
