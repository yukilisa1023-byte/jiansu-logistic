"""按发货计划生成嘀嗒嘀「专线单票导入」模板,并可上传导入。

默认只生成本地 xlsx;--apply --confirm <计划号> 才上传(上传即导入,校验通过直接建单)。
图片按 WPS 浮动图片插入(openpyxl 锚定到图片列)。
"""
from pathlib import Path

import openpyxl
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from openpyxl.drawing.image import Image as XLImage

from jiansu_logistics.forwarders import didadi
from jiansu_logistics.lingxing import packing_ops, placement_ops, track_ops
from jiansu_logistics.lingxing.models import PlanItem, Product
from jiansu_logistics.lingxing.views import NATION_CODE
from jiansu_logistics.products.english import material_en, to_en
from jiansu_logistics.products.invoice_ops import (en_from_raw, plan_provider,
                                                   product_pic, resolve_customs)

TEMPLATE = settings.BASE_DIR / "data" / "templates" / "嘀嗒嘀_专线单票导入模板.xlsx"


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


class Command(BaseCommand):
    help = "生成嘀嗒嘀专线单票导入模板(默认只落本地,加 --apply --confirm 上传)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True)
        parser.add_argument("--route", default="", help="指定路线代码;空=按渠道名自动匹配")
        parser.add_argument("--customer", default="SZADSM")
        parser.add_argument("--customs-mode", default="代理报关", help="报关方式(平台维护值,历史单=代理报关)")
        parser.add_argument("--clearance", default="包税", help="清关方式(平台维护值)")
        parser.add_argument("--out", default="")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--confirm", default="", help="确认闸:原样输计划号")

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
        view, err = placement_ops.placement_options(plan)
        acc = next((o for o in (view or {}).get("options") or []
                    if o["status"] == "ACCEPTED"), None)
        if not acc:
            raise CommandError("还没有 ACCEPTED 的分仓方案")
        ship = acc["shipments"][0]
        wh = ship["wh"]
        country = NATION_CODE.get(
            next((it.nation for it in PlanItem.objects.filter(plan__seq=plan) if it.nation), ""), "")
        if not country:
            raise CommandError("计划国家识别失败")
        wh_row = next((w for w in didadi.fba_warehouses()
                       if w.get("destCode") == country and wh in str(w.get("company") or "")
                       or w.get("destCode") == country and wh in str(w.get("consinee") or "")), None)
        if not wh_row:
            raise CommandError(f"嘀嗒嘀仓库表找不到 {wh}/{country}")
        provider = plan_provider(plan)
        first = PlanItem.objects.filter(plan__seq=plan).first()
        channel = (getattr(first, "logistics_name", "") or "")
        wh_name = str(((first.raw_json or {}).get("wname") if first else "") or "")
        if "华南" not in channel and "华东" not in channel:
            if "深圳" in wh_name or "广州" in wh_name:
                channel += " 华南"
            elif "上海" in wh_name or "宁波" in wh_name:
                channel += " 华东"
        route = _route(wh_row.get("destId"), channel, opts["route"])

        wb = openpyxl.load_workbook(TEMPLATE)
        ws = wb.worksheets[0]

        def put(addr, value):
            ws[addr] = value

        put("B1", opts["customer"]); put("D1", wh); put("H1", country); put("J1", route)
        put("B3", wh_row.get("consinee") or "")
        put("D3", opts["customs_mode"]); put("F3", wh_row.get("company") or "")
        put("H3", opts["clearance"]); put("J3", wh_row.get("address") or "")
        put("B5", len(boxes)); put("D5", "0000000000"); put("H5", wh_row.get("zip") or "")
        put("B7", wh_row.get("state") or ""); put("F7", wh_row.get("city") or "")
        put("B9", wh_row.get("address") or "")

        hdr = [str(c.value or "").strip() for c in ws[14]]
        col = {name: i + 1 for i, name in enumerate(hdr) if name}
        images = []
        r = 15
        for box in boxes:
            for p in box.get("products") or []:
                sku, qty = p.get("sku"), int(p.get("quantity") or 0)
                if not (sku and qty):
                    continue
                cus = resolve_customs(sku, provider, country)
                if not cus:
                    raise CommandError(f"{sku} 缺报关行({provider}/{country})")
                prod = Product.objects.filter(sku=sku).first()
                net_per = float(prod.net_g or 0) / 1000 if prod and prod.net_g else None
                cg = float(prod.cg_price) if prod and prod.cg_price else None
                row = {
                    "子单号码": box.get("box_id") or "", "箱实重": box.get("weight"),
                    "箱净重": round(net_per * qty, 3) if net_per else "",
                    "长(箱.cm)": box.get("length"), "宽(箱.cm)": box.get("width"),
                    "高(箱.cm)": box.get("height"), "件数": qty,
                    "英文品名": (en_from_raw(cus.raw_json or {})
                               or to_en(cus.name_cn)
                               or (prod.product_name if prod else "") or ""),
                    "中文品名": cus.name_cn,
                    "申报单价": float(cus.price), "箱数量": qty, "SKU": sku,
                    "采购单价": cg or "", "采购总价": round(cg * qty, 2) if cg else "",
                    "海关编码": cus.hs_code, "单位": "PCS",
                    "商品净重": round(net_per, 3) if net_per else "",
                    "英文材质": material_en(cus.material), "中文材质": cus.material,
                    "用途": cus.usage, "品牌": cus.brand,
                    "品牌类型": "境内自主品牌" if cus.brand else "无品牌",
                    "货物类型": "普货",
                    "商品链接地址": p.get("url") or cus.link, "申报价值币别": "欧元",
                }
                for k, v in row.items():
                    if k in col:
                        ws.cell(row=r, column=col[k], value=v)
                url = product_pic(prod, p.get("url") or "")
                images.append((r, url))
                r += 1
        # 图片列:下载后插入浮动图
        from jiansu_logistics.products.invoice_ops import _download_pic
        for row_no, url in images:
            path = _download_pic(url)
            if not path:
                continue
            img = XLImage(str(path))
            img.width, img.height = 60, 60
            anchor = f"{openpyxl.utils.get_column_letter(col['图片'])}{row_no}"
            ws.add_image(img, anchor)

        out = Path(opts["out"]) if opts["out"] else (
            Path(settings.BASE_DIR) / "data" / "forms" / f"嘀嗒嘀_{plan}.xlsx")
        out.parent.mkdir(parents=True, exist_ok=True)
        wb.save(out)
        self.stdout.write(f"模板已生成: {out} 箱={len(boxes)} 行={r-15} 路线={route}")
        if not opts["apply"]:
            self.stdout.write(self.style.WARNING("只落本地;上传加 --apply --confirm <计划号>(上传即导入)"))
            return
        if opts["confirm"].strip() != plan:
            raise CommandError(f"确认闸不匹配:--confirm {plan}")
        batch = didadi.upload_order_template(str(out))
        res = didadi.order_import_result(batch)
        status = str(res.get("status"))
        if status == "12":
            self.stdout.write(self.style.SUCCESS(f"导入成功 batch={batch}"))
            return
        for x in (res.get("value") or [])[:20]:
            self.stdout.write(self.style.ERROR(f"行 {x.get('rowNum')}: {x.get('errorMsg')}"))
        raise CommandError(f"导入失败 status={status} batch={batch}")
