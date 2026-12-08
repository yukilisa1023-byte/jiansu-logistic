"""管线串联:自动推进到人工闸。

流程:
  无 STA  → 建 STA(必须 --confirm RP,只支持单批次)→ 停在人工装箱
  有 STA  → 读装箱;没箱 → 停在人工装箱
  有箱    → 读分仓;没确认 → 停在人工分仓
  已确认  → 自动出FBA标签 + 各家发票/货单 → 停在人工核对后下单
"""
import io
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import form_builder
from jiansu_logistics.lingxing import (
    delivery_ops, labels_ops, packing_ops, placement_ops, sp_ops, sta_ops,
)
from jiansu_logistics.lingxing.models import PlanItem, Shipment
from jiansu_logistics.products.invoice_ops import (
    norm_provider, plan_provider, shipment_for_fba,
)

FORMS_DIR = Path(settings.BASE_DIR) / "data" / "forms"


def provider_of(fba: str) -> str:
    ship = shipment_for_fba(fba)
    return norm_provider(ship.logistics_provider_name) if ship else ""


class Command(BaseCommand):
    help = "按计划自动推进管线,停在人工装箱/分仓/下单三个闸口"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--confirm", default="", help="建 STA 时原样输批次号")
        parser.add_argument("--overwrite", action="store_true", help="覆盖已存在的发票/货单")
        parser.add_argument("--skip-labels", action="store_true", help="不下载FBA标签")
        parser.add_argument("--warehouse", default="",
                            help="货代地址库编码(自动出内置货代表单时必填,如 CDG7-60300)")

    def handle(self, *args, plan: str, confirm: str, overwrite: bool,
               skip_labels: bool, warehouse: str, **opts):
        link, err = packing_ops.sta_link(plan)
        if err:
            if "还没建 STA" in err:
                return self._create_sta(plan, confirm)
            raise CommandError(err)

        # 分仓确认后领星会清空包装组装箱(并进货件),此时「箱空」不代表没装箱。
        # 先看有没有已确认方案;有就跳过装箱闸继续。
        _view0, _verr0 = placement_ops.placement_options(plan)
        _accepted0 = [o for o in ((_view0 or {}).get("options") or [])
                      if str(o.get("status")).upper() == "ACCEPTED"] if not _verr0 else []

        cap, err = packing_ops.capture(link["sid"], link["inbound_plan_id"])
        if err:
            if _accepted0:
                self.stdout.write(self.style.WARNING(
                    f"装箱读取异常({err}),但分仓已确认 —— 跳过装箱闸继续"))
            else:
                self.stdout.write(self.style.WARNING(f"下一步:人工装箱 — {err}"))
                self.stdout.write(f"  http://127.0.0.1:8010/lingxing/packing/?plan={plan}")
                return
        elif not any(g.get("boxes") for g in cap.get("packageGroupings") or []):
            if not _accepted0:
                self.stdout.write(self.style.WARNING(
                    "下一步:人工装箱 — 包装组已存在但还没有箱子,别当已装箱推进分仓"))
                self.stdout.write(f"  http://127.0.0.1:8010/lingxing/packing/?plan={plan}")
                return
            self.stdout.write(self.style.WARNING(
                "包装组装箱为空但分仓已确认(领星确认后清空,正常)—— 继续"))

        view, err = placement_ops.placement_options(plan)
        if err:
            raise CommandError(err)
        accepted = [o for o in view["options"] if str(o.get("status")).upper() == "ACCEPTED"]
        if not accepted:
            self.stdout.write(self.style.WARNING("下一步:人工分仓"))
            self.stdout.write(f"  http://127.0.0.1:8010/lingxing/placement/?plan={plan}")
            self.stdout.write("  分到的仓不是目标仓时: placement_decide --plan "
                              f"{plan} --target-wh <目标仓>  (1=刷仓库 / 2=接受当前仓)")
            return
        ships = accepted[0].get("shipments") or []
        if not ships:
            raise CommandError("已确认分仓方案没有货件")

        if not skip_labels:
            path, err = labels_ops.save_labels(plan, [s["shipment_id"] for s in ships])
            if err:
                raise CommandError(f"FBA标签失败: {err}")
            self.stdout.write(self.style.SUCCESS(f"FBA标签: {path}"))

        # 配送预约自动化:自动档位 + 首个 SPD 承运 + 自动运输方式
        dres, derr = delivery_ops.auto_schedule(plan)
        if derr:
            self.stdout.write(self.style.WARNING(f"配送预约未自动完成: {derr}"))
        else:
            for r in dres or []:
                if r.get("ok"):
                    self.stdout.write(self.style.SUCCESS(
                        f"配送预约 OK {str(r.get('shipment_id') or '')[:12]}…"))
                else:
                    self.stdout.write(self.style.WARNING(
                        f"配送预约失败 {str(r.get('shipment_id') or '')[:12]}…: "
                        f"{r.get('error')}"))

        detail, err = sta_ops.fetch_detail(link["sid"], link["inbound_plan_id"])
        if err:
            raise CommandError(f"读 STA 详情失败: {err}")
        fba_by_shid = {s.get("shipmentId"): s.get("shipmentConfirmationId")
                       for s in (detail or {}).get("shipmentList") or []}
        fbas = [fba_by_shid.get(s["shipment_id"]) for s in ships]
        fbas = [f for f in fbas if f]
        if not fbas:
            raise CommandError("分仓货件没带 FBA 号")

        # 每票的货代解析 + 发票生成互不依赖:并发跑(每票输出缓冲后按顺序打印)。
        # 交互终端里 form_build 缺图会弹 Tk 选择框,Tk 不能进子线程 → 串行跑。
        workers = 1 if sys.stdin.isatty() else min(3, len(fbas))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(
                lambda f: self._generate(plan, f, overwrite, warehouse), fbas))

        produced = []
        errors = []
        for r in results:
            if r.get("log"):
                self.stdout.write(r["log"].rstrip())
            if r.get("error"):
                errors.append(r["error"])
            else:
                produced.append((r["fba"], r["provider"], r["path"], r["note"]))

        self.stdout.write("\n结果:")
        for fba, provider, path, note in produced:
            self.stdout.write(f"  {fba} {provider} {path} ({note})")
        for e in errors:
            self.stdout.write(self.style.WARNING(f"  !! {e}"))

        self.stdout.write(self.style.SUCCESS("\n下一步:人工核对货单/发票后下单"))
        for fba, provider, path, _ in produced:
            from pathlib import Path as _P
            if _P(str(path) + ".UNVERIFIED").exists():
                self.stdout.write(
                    f"  {path}: 先核验 → invoice_verify --file \"{path}\" --by <核对人>")
                continue
            self.stdout.write(
                f"  fw_import --site {provider} --file \"{path}\" --confirm {fba}")
        if errors:
            raise CommandError("有票未出单,先补报关行/模板再重跑")

    def _generate(self, plan: str, fba: str, overwrite: bool,
                  warehouse: str) -> dict:
        """单票(线程内跑):解析货代 → 出发票,输出收进缓冲,主线程按序打印。"""
        provider = provider_of(fba) or norm_provider(plan_provider(plan))
        if provider in form_builder.LAYOUTS:
            out = FORMS_DIR / f"{provider}_{fba}.xlsx"
        elif provider == "开源通达":
            out = FORMS_DIR / f"开源通达发票_{fba}.xlsx"
        else:
            return {"fba": fba, "error": (
                f"{fba}: 未知货代 {provider or '-'}(分仓确认时未快照货代,"
                "先 sync_master --only plans 并确认渠道有货代名)")}
        if out.exists() and not overwrite:
            return {"fba": fba, "provider": provider, "path": out, "note": "已存在,跳过"}
        buf = io.StringIO()
        try:
            call_command("invoice_build", fba=fba, plan=plan, out=str(out),
                         overwrite=overwrite, warehouse=warehouse,
                         stdout=buf, stderr=buf)
            return {"fba": fba, "provider": provider, "path": out, "note": "新生成",
                    "log": buf.getvalue()}
        except Exception as e:  # 单票失败不影响其他票
            return {"fba": fba, "error": f"{fba}: {e}", "log": buf.getvalue()}

    def _create_sta(self, plan: str, confirm: str):
        if PlanItem.objects.filter(plan__seq=plan).exclude(sta_inbound_plan_id="").exists():
            raise CommandError(f"批次 {plan} 已有部分行带 STA,先核对/拆批次,别重复建")
        items = [it for it in sta_ops.clean_items() if it.plan.seq == plan]
        if not items:
            raise CommandError(f"批次 {plan} 没有待建 STA 的干净行")
        batches = sta_ops.propose_batches(items)
        if len(batches) != 1:
            detail = "; ".join(b["batch_key"] for b in batches)
            raise CommandError(f"批次 {plan} 有 {len(batches)} 个批次({detail}),先拆批次")
        if batches[0].get("error"):
            raise CommandError(batches[0]["error"])
        err = sp_ops.require_confirm(confirm, {plan})
        if err:
            raise CommandError(err)
        payload = sta_ops.batch_to_payload(batches[0])
        pid, err = sta_ops.create_sta(payload)
        if err:
            raise CommandError(f"建 STA 失败: {err}")
        if pid:
            PlanItem.objects.filter(isp_id__in=payload["_isp_ids"]).update(
                sta_inbound_plan_id=str(pid))
            sta_ops.clear_pending(payload["sid"], payload["plan_name"])
        self.stdout.write(self.style.SUCCESS(f"STA 已建: {pid}"))
        self.stdout.write("下一步:人工装箱")
        self.stdout.write(f"  http://127.0.0.1:8010/lingxing/packing/?plan={plan}")
