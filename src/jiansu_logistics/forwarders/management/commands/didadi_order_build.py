"""按发货计划生成嘀嗒嘀「客户货物运输托运书」导入模板,并可上传下单。

模板=平台 id 226(标准模板,数据从第 2 行起);上传即导入,校验通过直接建单。
图片按 WPS 浮动图片插入(图片列)。
"""
from pathlib import Path

import openpyxl
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from openpyxl.utils import get_column_letter

from jiansu_logistics.forwarders import didadi, wps_fill
from jiansu_logistics.lingxing import packing_ops, placement_ops, track_ops
from jiansu_logistics.lingxing.models import PlanItem, Product
from jiansu_logistics.lingxing.views import NATION_CODE
from jiansu_logistics.products.english import material_en, to_en
from jiansu_logistics.products.invoice_ops import (en_from_raw, plan_provider,
                                                   product_pic, resolve_customs)

TEMPLATE = settings.BASE_DIR / "data" / "templates" / "嘀嗒嘀_托运书模板.xlsx"
TEMPLATE_ID = "226"


def _plan_fba(plan: str) -> str:
    for it in PlanItem.objects.filter(plan__seq=plan):
        raw = it.raw_json or {}
        for rel in (raw.get("mws_relate") or []) + (raw.get("list_relate") or []):
            fba = str((rel or {}).get("shipment_mws_sn") or "")
            if fba.startswith("FBA"):
                return fba[:12]
    return ""


def _route(dest_id: int, channel: str, override: str) -> str:
    rs = didadi.routes(dest_id)
    if override:
        return override
    tax_self = any(k in channel for k in ("自税", "递延"))
    tax_incl = "包税" in channel
    mode = next((m for m in ("卡航", "海运", "铁路", "空运") if m in channel), "")
    deliver = "快递派" if "快递派" in channel else ("卡派" if "卡派" in channel else "")
    region = "华南" if "华南" in channel else ("华东" if "华东" in channel else "")
    best, score = None, 0
    for r in rs:
        text = f"{r.get('code')} {r.get('name')} {r.get('nameCn')}"
        s = 0
        if tax_self and ("递延" in text or "(ZS)" in text):
            s += 3
        elif tax_incl and ("包税" in text or "(BS)" in text):
            s += 3
        if mode and mode in text:
            s += 2
        if deliver and deliver in text:
            s += 1
        if region and region in text:
            s += 1
        if s > score:
            best, score = r.get("code") or r.get("name"), s
    if not best or score < 4:
        raise CommandError(f"匹配不到路线(score={score});用 --route 指定。渠道={channel}")
    return best


def _norm_header(h: str) -> str:
    return "".join(str(h or "").replace("\n", "").split())


class Command(BaseCommand):
    help = "生成嘀嗒嘀托运书导入模板(默认只落本地;--apply --confirm 上传,上传即导入)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True)
        parser.add_argument("--route", default="")
        parser.add_argument("--out", default="")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--confirm", default="", help="原样输计划号")

    def handle(self, *args, **opts):
        plan = opts["plan"].strip()
        if not TEMPLATE.exists():
            raise CommandError(f"缺模板 {TEMPLATE}")
        fba = _plan_fba(plan)
        if not fba:
            raise CommandError("计划下找不到 FBA 货件号")
        link, err = packing_ops.sta_link(plan)
        if err:
            raise CommandError(err)
        boxes, err = track_ops.fetch_boxes(link["sid"], fba)
        if err:
            raise CommandError(f"取箱失败: {err}")
        if not boxes:
            raise CommandError("没有装箱数据")
        view, _e = placement_ops.placement_options(plan)
        acc = next((o for o in (view or {}).get("options") or []
                    if o["status"] == "ACCEPTED"), None)
        if not acc:
            raise CommandError("还没有 ACCEPTED 的分仓方案")
        wh = acc["shipments"][0]["wh"]
        first = PlanItem.objects.filter(plan__seq=plan).first()
        country = NATION_CODE.get(getattr(first, "nation", "") or "", "")
        if not country:
            raise CommandError("计划国家识别失败")
        wh_row = next((w for w in didadi.fba_warehouses()
                       if w.get("destCode") == country and wh in str(w.get("company") or "")), None)
        if not wh_row:
            raise CommandError(f"嘀嗒嘀仓库表找不到 {wh}/{country}")
        provider = plan_provider(plan)
        channel = (getattr(first, "logistics_name", "") or "")
        wh_name = str(((first.raw_json or {}).get("wname") if first else "") or "")
        if "华南" not in channel and "华东" not in channel:
            if "深圳" in wh_name or "广州" in wh_name:
                channel += " 华南"
            elif "上海" in wh_name or "宁波" in wh_name:
                channel += " 华东"
        route = _route(wh_row.get("destId"), channel, opts["route"])

        ws = openpyxl.load_workbook(TEMPLATE, read_only=True).worksheets[0]
        hdr = [_norm_header(c.value) for c in next(ws.iter_rows(min_row=1, max_row=1))]
        def cidx(key):
            for i, h in enumerate(hdr):
                if key in h:
                    return i
            raise CommandError(f"模板缺列: {key}")
        col = {
            "fba": cidx("FBA箱号"), "cn": cidx("中文品名"), "en": cidx("英文品名"),
            "sku": cidx("SKU码"), "hs": cidx("海关编码"), "mat_cn": cidx("材质（中文）"),
            "mat_en": cidx("材质（英文）"), "brand": cidx("品牌"), "brand_type": cidx("品牌类型"),
            "model": cidx("型号"), "usage": cidx("用途"), "danger": cidx("带电"),
            "ctns": cidx("总箱数"), "net": cidx("单箱净重"), "gross": cidx("单箱毛重"),
            "per_box": cidx("单箱个数"), "total": cidx("产品总个数"),
            "price": cidx("申报单价"), "total_price": cidx("申报总价"),
            "cur": cidx("申报币种"), "buy": cidx("采购单价"), "buy_total": cidx("采购总价"),
            "buy_cur": cidx("采购币种"), "l": cidx("长"), "w": cidx("宽"), "h": cidx("高"),
            "ref": cidx("REFERENCE"), "wh": cidx("仓库代码"), "addr": cidx("FBA仓库地址"),
            "img": cidx("图片"), "link": cidx("平台链接"),
        }
        cells, images = {}, []
        r = 2
        for box in boxes:
            for p in box.get("products") or []:
                sku, qty = p.get("sku"), int(p.get("quantity") or 0)
                if not (sku and qty):
                    continue
                cus = resolve_customs(sku, provider, country)
                if not cus:
                    raise CommandError(f"{sku} 缺报关行({provider}/{country})")
                prod = Product.objects.filter(sku=sku).first()
                net = float(prod.net_g or 0) / 1000 if prod and prod.net_g else ""
                gross = box.get("weight") or ""
                cg = float(prod.cg_price) if prod and prod.cg_price else ""
                price = float(cus.price)
                vals = {
                    "fba": box.get("box_id") or "",
                    "cn": cus.name_cn,
                    "en": en_from_raw(cus.raw_json or {}) or to_en(cus.name_cn)
                          or (prod.product_name if prod else "") or "",
                    "sku": sku, "hs": cus.hs_code,
                    "mat_cn": cus.material, "mat_en": material_en(cus.material),
                    "brand": cus.brand or "无",
                    "brand_type": "境内自主品牌" if cus.brand else "无品牌",
                    "model": "无", "usage": cus.usage or "无", "danger": "普货",
                    "ctns": 1, "net": net, "gross": gross,
                    "per_box": qty, "total": qty, "price": price,
                    "total_price": round(price * qty, 2), "cur": "欧元",
                    "buy": cg, "buy_total": round(cg * qty, 2) if cg else "",
                    "buy_cur": "RMB", "l": box.get("length"), "w": box.get("width"),
                    "h": box.get("height"), "ref": "", "wh": wh,
                    "addr": wh_row.get("address") or "",
                    "wh": wh_row.get("warehouseNo") or wh,
                    "link": p.get("url") or cus.link,
                }
                for k, v in vals.items():
                    cells[f"{get_column_letter(col[k] + 1)}{r}"] = v
                url = product_pic(prod, p.get("url") or "")
                path = None
                if url:
                    from jiansu_logistics.products.invoice_ops import _download_pic
                    path = _download_pic(url)
                if path:
                    images.append({"cell": f"{get_column_letter(col['img'] + 1)}{r}",
                                   "path": str(path), "size": 54})
                r += 1

        out = Path(opts["out"]) if opts["out"] else (
            Path(settings.BASE_DIR) / "data" / "forms" / f"嘀嗒嘀_{plan}.xlsx")
        out.parent.mkdir(parents=True, exist_ok=True)
        wps_fill.fill(TEMPLATE, out, cells, images, clear_from=2, clear_to=500)
        self.stdout.write(f"模板已生成: {out} 箱={len(boxes)} 行={r-2} 路线={route}")
        if not opts["apply"]:
            self.stdout.write(self.style.WARNING("只落本地;上传加 --apply --confirm <计划号>"))
            return
        if opts["confirm"].strip() != plan:
            raise CommandError(f"确认闸不匹配:--confirm {plan}")
        batch = didadi.upload_order_template(str(out), template_id=TEMPLATE_ID)
        res = didadi.order_import_result(batch)
        status = str(res.get("status"))
        if status == "12":
            self.stdout.write(self.style.SUCCESS(f"导入成功 batch={batch}"))
            return
        for x in (res.get("value") or [])[:20]:
            self.stdout.write(self.style.ERROR(f"行 {x.get('rowNum')}: {x.get('errorMsg')}"))
        raise CommandError(f"导入失败 status={status} batch={batch}")
