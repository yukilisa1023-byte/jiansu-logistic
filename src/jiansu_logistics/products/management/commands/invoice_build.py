"""出物流下单发票。各家货代用各家自己的模板,不套通用票。

- 欧克/百易/第一卡航/运达通:发票=该家下单表,走 form_build 的内置模板
- 开源通达:独立发票模板(嵌产品图)
- 通用:data/templates 通用模板(显式 --layout 通用)

2026-12 收紧:缺字段整单失败不落盘;生成后写 .UNVERIFIED 标记,
必须人工核对后 `invoice_verify --file … --by 姓名` 才能进入下单。
"""
import hashlib
import json
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import form_builder
from jiansu_logistics.products import invoice_ops


def mark_unverified(path: Path, fba: str) -> Path:
    marker = Path(str(path) + ".UNVERIFIED")
    marker.write_text(json.dumps({
        "file": str(path), "fba": fba,
        "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "note": "生成后必须人工核对;核对完成跑 invoice_verify 清标记"},
        ensure_ascii=False, indent=1), encoding="utf-8")
    return marker


class Command(BaseCommand):
    help = "按 FBA 货件出物流发票;缺字段整单失败,生成后必须人工核验"

    def add_arguments(self, parser):
        parser.add_argument("--fba", required=True, help="FBA 货件号")
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--layout", default="auto",
                            choices=["auto", *invoice_ops.LAYOUTS],
                            help="auto=按货代自动选;手动指定仅调试用")
        parser.add_argument("--out", default="", help="输出路径(默认 data/forms/)")
        parser.add_argument("--warehouse", default="",
                            help="货代地址库编码(内置货代表单必填,如 CDG7-60300)")
        parser.add_argument("--no-images", action="store_true", help="开源通达:不下载/嵌图")
        parser.add_argument("--tax", default="", help="交税方式: 包税 / 自税递延(默认按渠道名推断)")
        parser.add_argument("--customs-mode", default="买单报关", help="报关方式(默认 买单报关)")
        parser.add_argument("--clearance", default="", help="清关方式(可选)")
        parser.add_argument("--vat", default="", help="VAT号(自税递延必填)")
        parser.add_argument("--eori", default="", help="EORI号(自税递延必填)")
        parser.add_argument("--reg-company", default="", help="注册公司(自税递延)")
        parser.add_argument("--reg-addr", default="", help="注册地址(自税递延)")
        parser.add_argument("--shop-link", default="", help="店铺链接(开源通达必填)")
        parser.add_argument("--insurance-amount", default="", help="保险金额(默认清空模板样例)")
        parser.add_argument("--overwrite", action="store_true", help="覆盖已存在的发票文件")

    def handle(self, *args, **opts):
        layout = opts["layout"]
        ctx, ctx_err = invoice_ops.plan_context(opts["plan"], opts["fba"])
        if ctx_err:
            raise CommandError(ctx_err)
        # 税号按发货店铺×国家取档案;命令行显式值优先
        from jiansu_logistics.products.tax_ids import lookup as tax_lookup
        tax_db = tax_lookup(ctx.get("sid"), "", ctx.get("country") or "")
        vat = opts["vat"] or tax_db.get("vat", "")
        eori = opts["eori"] or tax_db.get("eori", "")
        reg_company = opts["reg_company"] or tax_db.get("reg_company", "")
        reg_addr = opts["reg_addr"] or tax_db.get("reg_addr", "")
        shop_link = opts["shop_link"] or tax_db.get("shop_link", "")
        tax_label = opts["tax"] or invoice_ops.derive_tax(ctx.get("channel") or "", ctx.get("country") or "")
        if tax_label == "自税递延" and not (vat and eori):
            from jiansu_logistics.products.tax_ids import note_missing
            key = note_missing(ctx.get("sid"), "", ctx.get("country") or "",
                               f"{opts['plan']}/{opts['fba']}")
            raise CommandError(
                "VAT/EORI 信息暂时缺失,待运营补充(已记待认领 "
                f"{key});拿到后跑 shop_tax --sid <店铺> --country "
                f"{ctx.get('country') or '<国家>'} --vat … --eori …,再重跑")
        if layout == "auto":
            provider = invoice_ops.norm_provider(ctx.get("provider") or "")
            if provider in form_builder.LAYOUTS:
                out = Path(opts["out"] or (Path(settings.BASE_DIR) / "data" / "forms"
                                           / f"{provider}_{opts['fba']}.xlsx"))
                if out.exists() and not opts["overwrite"]:
                    raise CommandError(f"目标文件已存在: {out}(确认覆盖加 --overwrite)")
                if not opts["warehouse"]:
                    raise CommandError(
                        f"{provider} 表单调 form_build,必须给 --warehouse 地址库编码")
                call_command("form_build", plan=opts["plan"], fba=opts["fba"],
                             provider=provider, out=str(out),
                             warehouse=opts["warehouse"],
                             channel=ctx.get("channel") or "",
                             vat=vat, eori=eori, stdout=self.stdout)
                mark_unverified(out, opts["fba"])
                self.stdout.write(self.style.SUCCESS(f"{provider} 发票已出: {out}"))
                self._verify_notice(out)
                return
            if provider == "开源通达":
                layout = "开源通达"
            else:
                raise CommandError(f"{provider or '未知货代'} 没有对应发票模板;"
                                   f"现有: {'/'.join(form_builder.LAYOUTS)}/开源通达/通用")

        rep, err = invoice_ops.build(
            opts["fba"], opts["plan"], layout=layout,
            out=opts["out"] or None, images=not opts["no_images"],
            tax=opts["tax"], customs_mode=opts["customs_mode"],
            clearance=opts["clearance"], vat=vat, eori=eori,
            reg_company=reg_company, reg_addr=reg_addr,
            shop_link=shop_link, insurance_amount=opts["insurance_amount"],
            overwrite=opts["overwrite"])
        if err:
            raise CommandError(err)
        path = rep.get("path")
        if not path:
            raise CommandError("发票没有产出(检查明细)")
        mark_unverified(Path(path), opts["fba"])
        self.stdout.write(self.style.SUCCESS(f"发票已出: {path}"))
        self.stdout.write(f"明细 {rep['rows']} 行 | 图片 {rep['images']} 张 | "
                          f"箱 {rep['boxes']} 个 | sha256 {rep.get('sha256', '')[:12]}…")
        self._verify_notice(path)

    def _verify_notice(self, path) -> None:
        self.stdout.write(self.style.WARNING(
            "⚠ 生成 ≠ 可下单:必须人工核对发票与货单(品名/HS/单价/税号/地址/金额),"
            "核对无误后执行:"))
        self.stdout.write(f"  invoice_verify --file \"{path}\" --by <核对人>")
