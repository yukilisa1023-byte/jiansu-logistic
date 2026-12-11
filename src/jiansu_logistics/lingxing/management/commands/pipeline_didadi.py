"""嘀嗒嘀全自动:生成模板 → 上传下单 → 拉 FBA箱唛 + 货代货唛 → 发飞书打包群。

前提:分仓已 ACCEPTED、FBA 箱号存在。上传即导入,校验通过直接建单。
"""
import json
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import didadi, gateway
from jiansu_logistics.lingxing import labels_ops
from jiansu_logistics.forwarders.management.commands.didadi_order_build import _plan_fba


class Command(BaseCommand):
    help = "嘀嗒嘀自动下单 + 拉两种标签 + 发飞书"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True)
        parser.add_argument("--no-feishu", action="store_true")

    def handle(self, *args, plan: str, no_feishu: bool, **opts):
        fba = _plan_fba(plan)
        if not fba:
            raise CommandError("计划下没有 FBA 货件号")
        rows = gateway.find_by_fba("嘀嗒嘀", fba)      # 已下过单就别重复下
        if not rows:
            # 1) 生成本地模板
            call_command("didadi_order_build", plan=plan, stdout=self.stdout)
            tpl = Path(settings.BASE_DIR) / "data" / "forms" / f"嘀嗒嘀_{plan}.xlsx"
            if not tpl.exists():
                raise CommandError(f"模板没生成: {tpl}")
            # 2) 上传下单
            batch = didadi.upload_order_template(str(tpl))
            res = didadi.order_import_result(batch)
            status = str(res.get("status"))
            if status != "12":
                lines = [f"行 {x.get('rowNum')}: {x.get('errorMsg')}"
                         for x in (res.get("value") or [])[:15]]
                raise CommandError(f"嘀嗒嘀导入失败 status={status} batch={batch}\n" + "\n".join(lines))
            self.stdout.write(self.style.SUCCESS(f"嘀嗒嘀下单成功 batch={batch}"))
        else:
            self.stdout.write("嘀嗒嘀已有该 FBA 订单,跳过下单")
        # 3) 查订单
        for _ in range(3):
            rows = gateway.find_by_fba("嘀嗒嘀", fba)
            if rows:
                break
        if not rows:
            raise CommandError("下单成功但平台按 FBA 查不到订单,稍后手动查")
        row = rows[0]
        sn = row.get("运单号") or ""
        # 4) 货代货唛
        out_dir = Path(settings.BASE_DIR) / "data" / "fw_labels" / "嘀嗒嘀" / plan
        label_pdf = didadi.download_labels([row["_id"]], out_dir)
        self.stdout.write(self.style.SUCCESS(f"货唛: {label_pdf}"))
        # 5) FBA 箱唛
        fba_pdf, lerr = labels_ops.save_labels(plan, [fba])
        if lerr:
            self.stdout.write(self.style.WARNING(f"FBA箱唛没拉到: {lerr}"))
        # 6) manifest(飞书按清单发)
        (out_dir / "manifest.json").write_text(json.dumps([{
            "fba": fba, "sn": sn, "site": "嘀嗒嘀", "file": str(label_pdf),
            "country": row.get("国家") or "", "box_count": row.get("箱数") or 0,
            "goods": []}], ensure_ascii=False, indent=2), encoding="utf-8")
        if fba_pdf:
            fdir = Path(settings.BASE_DIR) / "data" / "fw_labels" / "fba" / plan
            fdir.mkdir(parents=True, exist_ok=True)
            (fdir / "manifest.json").write_text(json.dumps([{
                "kind": "fba_label", "file": str(fba_pdf), "fba": fba}],
                ensure_ascii=False, indent=2), encoding="utf-8")
        # 7) 发飞书
        if not no_feishu:
            call_command("feishu_send_labels", plan=plan, stdout=self.stdout)
        self.stdout.write(self.style.SUCCESS(f"完成 {plan}: 下单 {sn}"))
