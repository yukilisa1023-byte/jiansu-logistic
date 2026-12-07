import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import form_builder
from jiansu_logistics.lingxing import packing_ops, placement_ops, sta_ops, track_ops
from jiansu_logistics.lingxing.util import is_accepted

PIC_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def pic_from_dir(root: Path, sku: str, msku: str) -> Path | None:
    """按 SKU 或 MSKU 文件名找本地图片(大小写不敏感)。"""
    if not root.is_dir():
        return None
    stems = {str(x).lower() for x in (sku, msku) if x}
    for f in root.iterdir():
        if f.is_file() and f.suffix.lower() in PIC_EXTS and f.stem.lower() in stems:
            return f
    return None


def ask_pic(sku: str, msku: str) -> Path | None:
    """弹文件选择框要一张本地图片;无 GUI/非交互返回 None。"""
    import sys
    if not sys.stdin.isatty():   # cron/管线里别弹窗卡住
        return None
    label = sku or msku or "?"
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askopenfilename(
            title=f"{label} 没有图片,选择本地图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp"),
                       ("所有文件", "*.*")])
        root.destroy()
        return Path(chosen) if chosen else None
    except Exception:
        import sys
        if not sys.stdin.isatty():
            return None
        raw = input(f"[{label}] 缺图片,输入本地图片路径(回车跳过): ").strip()
        return Path(raw) if raw and Path(raw).exists() else None


class Command(BaseCommand):
    help = "第④步:按已确认分仓+领星箱+商品库报关行,生成货代单票导入单(不调用任何写接口)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--fba", required=True, help="FBA 货件号")
        parser.add_argument("--provider", default="",
                            help="货代(决定模板与报关行键);不填按计划渠道解析,解析不出报错")
        parser.add_argument("--layout-file", default="",
                            help="template_scan 生成的 layout JSON(新货代用这个)")
        parser.add_argument("--country", default="", help="报关国家码(DE/GB/FR…),不给我用分仓地址国家")
        parser.add_argument("--channel", default="", help="服务渠道(模板默认空时必填)")
        parser.add_argument("--warehouse", required=True, help="货代地址库编码(如 CDG7-60300)")
        parser.add_argument("--template", default="", help="覆盖模板文件名(data/templates/ 下)")
        parser.add_argument("--out", default="", help="输出路径")
        parser.add_argument("--no-images", action="store_true", help="不嵌产品图")
        parser.add_argument("--pic-dir", default="",
                            help="本地图片目录(文件名=SKU 或 MSKU);链接没图时用")
        parser.add_argument("--vat", default="", help="VAT号(自税递延必填,按店铺,如 FR90910819259)")
        parser.add_argument("--eori", default="", help="EORI号(自税递延必填,按店铺,如 FRCN910819259)")

    def handle(self, *args, plan: str, fba: str, provider: str, country: str,
               channel: str, warehouse: str, template: str, out: str,
               no_images: bool, layout_file: str, vat: str, eori: str,
               pic_dir: str, **opts):
        from jiansu_logistics.products.invoice_ops import norm_provider, plan_provider
        if not provider:
            if layout_file:
                raise CommandError("--layout-file 必须显式 --provider(报关行键要用)")
            provider = norm_provider(plan_provider(plan))
            if not provider:
                raise CommandError("计划渠道解析不出货代,必须 --provider")
            self.stdout.write(f"货代按计划渠道解析: {provider}")
        elif not layout_file:
            provider = norm_provider(provider)   # 新货代 layout-file 保留原名,报关行按原名找
        link, err = packing_ops.sta_link_for_fba(plan, fba)
        if err:
            raise CommandError(err)
        # 箱/分仓方案/STA 详情三个只读接口互不依赖,并发拉
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_boxes = pool.submit(track_ops.fetch_boxes, link["sid"], fba)
            f_view = pool.submit(placement_ops.placement_options, plan, fba)
            f_detail = pool.submit(sta_ops.fetch_detail, link["sid"],
                                   link["inbound_plan_id"])
            boxes, err = f_boxes.result()
            if err:
                raise CommandError(f"查箱失败: {err}")
            if not boxes:
                raise CommandError("该 FBA 没有箱子(分仓/装箱未完成?)")
            view, err = f_view.result()
            if err:
                raise CommandError(err)
            detail, err = f_detail.result()
            if err:
                raise CommandError(f"读 STA 详情失败: {err}")
        accepted = [o for o in view["options"] if is_accepted(o["status"])]
        if not accepted:
            raise CommandError("分仓还没确认,不能生成表单")
        fba_by_shid = {s.get("shipmentId"): s.get("shipmentConfirmationId")
                       for s in (detail or {}).get("shipmentList") or []}
        ship = next((s for s in accepted[0]["shipments"]
                     if fba_by_shid.get(s["shipment_id"]) == fba), None)
        if not ship:
            raise CommandError(f"已确认分仓方案里没有 {fba}")
        address = ship.get("address") or {}
        wh = warehouse or ""
        if not wh:
            # 货代地址库编码约定 = 仓码-邮编(如 CDG7-60300)。
            # 领星没有货代地址库,但有分仓仓码和邮编,能拼就先拼并告警。
            base_wh = (ship.get("wh") or "").strip().upper()
            if base_wh:
                wh = base_wh
                self.stdout.write(self.style.WARNING(
                    f"未给 --warehouse,直接用分仓仓库代码作地址库编码: {wh}"))
            else:
                raise CommandError("必须 --warehouse 指定货代地址库编码(如 POZ1)")
        ctry = country or (address.get("countryCode") or "")
        if not ctry:
            raise CommandError("地址里没有国家码,给 --country")

        from jiansu_logistics.products.invoice_ops import plan_context
        ctx, _ = plan_context(plan, fba)   # 渠道优先用它,少扫一遍发货单表
        if not channel:
            channel = (ctx or {}).get("channel") or ""
        if not channel:   # 详情实时核验失败时退回本地发货单列表(老行为兜底)
            from jiansu_logistics.lingxing.models import Shipment
            ship_row = next((s for s in Shipment.objects.only(
                "logistics_channel_name", "raw_json")
                if fba in str(s.raw_json or "")), None)
            if ship_row:
                channel = ship_row.logistics_channel_name

        layout_override = None
        if layout_file:
            try:
                layout_override = json.loads(Path(layout_file).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                raise CommandError(f"读 layout 失败: {e}")
        elif provider not in form_builder.LAYOUTS:
            raise CommandError(f"不支持的货代 {provider}; 新货代先 template_scan 再用 --layout-file")

        try:
            # 税号按发货店铺×国家取档案;命令行显式值优先
            from jiansu_logistics.products.tax_ids import lookup as tax_lookup
            tax_db = tax_lookup((ctx or {}).get("sid"), "", ctry)
            vat = vat or tax_db.get("vat", "")
            eori = eori or tax_db.get("eori", "")
            defaults = form_builder.invoice_defaults(provider, fba)
            if vat:
                defaults["vat"] = vat
            if eori:
                defaults["eori"] = eori
            from jiansu_logistics.products.tax_ids import note_missing
            from jiansu_logistics.quotes.analysis import tax_of
            channel_used = channel or defaults.get("channel") or ""
            if tax_of(channel_used) == "自税/递延" and not (vat and eori):
                key = note_missing((ctx or {}).get("sid"), "", ctry, f"{plan}/{fba}")
                raise CommandError(
                    "VAT/EORI 信息暂时缺失,待运营补充(已记待认领 "
                    f"{key});拿到后跑 shop_tax --sid <店铺> --country {ctry} "
                    "--vat … --eori …,再重跑 form_build")
            if provider == "运达通" and (vat or eori) and not (channel or defaults.get("channel")):
                raise CommandError(
                    "运达通自税递延:必须 --channel 指定服务名(如 英国卡航-自税递延 /"
                    " 欧盟卡航-自税递延),不默认包税")
            pic_root = Path(pic_dir) if pic_dir else None
            pic_cache: dict[str, Path | None] = {}

            def resolver(sku: str, msku: str, url: str) -> Path | None:
                key = sku or msku or "?"
                if key in pic_cache:
                    return pic_cache[key]
                got = pic_from_dir(pic_root, sku, msku) if pic_root else None
                if got is None:
                    got = ask_pic(sku, msku)
                pic_cache[key] = got
                return got

            path = form_builder.build_form(
                provider, fba, boxes, address, warehouse_code=wh, channel=channel,
                country=ctry, template=template, out=Path(out) if out else None,
                header_defaults=defaults,
                images=not no_images, layout_override=layout_override,
                image_resolver=None if no_images else resolver,
                shop_sid=(ctx or {}).get("sid"))
        except ValueError as e:
            raise CommandError(str(e))

        # 和 invoice_build 同一道闸:生成 ≠ 可下单,人工核对后 invoice_verify 清标记
        from jiansu_logistics.products.management.commands.invoice_build import (
            mark_unverified,
        )
        mark_unverified(Path(path), fba)

        self.stdout.write(self.style.SUCCESS(f"表单已生成: {path}"))
        self.stdout.write(f"  货代 {provider} / FBA {fba} / 仓码 {wh} / 国家 {ctry} / "
                          f"{len(boxes)} 箱")
        self.stdout.write(self.style.WARNING(
            f"未核验,不能下单。先核对: invoice_verify --file \"{path}\" --by <核对人>"))
        self.stdout.write("核对后才下单: "
                          f"fw_import --site {provider} --file {path} --confirm {fba}")
