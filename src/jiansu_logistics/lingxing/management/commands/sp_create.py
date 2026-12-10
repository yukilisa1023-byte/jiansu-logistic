import json
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import sp_ops

REQUIRED = ("seller_id", "marketplace_id", "shipment_id", "fulfillment_network_sku", "sku", "num")
PENDING = Path(settings.BASE_DIR) / "data" / "sp_pending"


class Command(BaseCommand):
    help = "按 spec JSON 生成待发货的发货单(异步,轮询结果)。必须 --confirm <FBA号>"

    def add_arguments(self, parser):
        parser.add_argument("--spec", required=True, help="JSON 文件路径")
        parser.add_argument("--confirm", default="", help="确认闸:原样输 FBA 货件号")

    def handle(self, *args, spec: str, confirm: str, **opts):
        t0 = time.time()
        try:
            payload = json.loads(open(spec, encoding="utf-8").read())
        except (OSError, json.JSONDecodeError) as e:
            raise CommandError(f"读 spec 失败: {e}")

        rows = payload.get("list") or []
        if not rows:
            raise CommandError("spec 里 list 为空")
        for i, row in enumerate(rows, 1):
            missing = [k for k in REQUIRED if not row.get(k)]
            if missing:
                raise CommandError(f"spec 第 {i} 行缺必填字段: {missing}")
        if not payload.get("wid") and not payload.get("sys_wid"):
            raise CommandError("spec 必须带 wid 或 sys_wid")
        boxes = payload.get("box_list") or []
        if not boxes:
            raise CommandError("spec 缺 box_list(箱规),重新生成发货清单")
        for i, b in enumerate(boxes, 1):
            for k in ("box_num", "cg_box_length", "cg_box_width",
                      "cg_box_height", "cg_box_weight", "box_skus"):
                if not b.get(k):
                    raise CommandError(f"box_list 第 {i} 箱缺 {k}")
        if payload.get("logistics_list_type") != 1:
            raise CommandError("清单不是新版物流轨迹(logistics_list_type=1),重新生成发货清单")
        # 建单前先刷最新库存再预检:缺货停机,不绕道(5 分钟内刚刷过就不重复拉)
        import io
        from datetime import timedelta
        from django.core.management import call_command
        from django.db.models import Max
        from django.utils import timezone
        from jiansu_logistics.lingxing.models import InventoryStock
        last = InventoryStock.objects.aggregate(m=Max("synced_at"))["m"]
        if not last or timezone.now() - last > timedelta(minutes=5):
            try:
                call_command("sync_master", only="inventory", stdout=io.StringIO(),
                             stderr=io.StringIO())
            except Exception as e:  # noqa: BLE001 —— 同步失败用上次快照,但明确告警
                self.stdout.write(self.style.WARNING(f"库存同步失败,用上次快照: {e}"))
        call_command("sp_precheck", spec=spec, stdout=self.stdout)

        plan_name = payload.get("_plan") or Path(spec).stem
        # 关键步骤实时审计:计划/STA/分仓/FBA 有硬冲突不建单
        try:
            from jiansu_logistics.lingxing.plan_audit import audit_plan_online
            problems = [c for c in audit_plan_online(plan_name, forwarder=False)
                        if not c["ok"] and c["level"] == "err"]
            if problems:
                raise CommandError(
                    "实时审计未通过,停止建单: "
                    + "; ".join(f"{c['name']}({c['note']})" for c in problems))
        except CommandError:
            raise
        except Exception as e:  # noqa: BLE001 —— 审计接口异常只告警,不假装通过
            self.stdout.write(self.style.WARNING(f"实时审计跳过: {e}"))

        fba_ids = {row["shipment_id"] for row in rows}
        # spec 可能是旧的:再对一次 STA 实际货件号(外部建单没有 STA,跳过)
        if not payload.get("_external"):
            try:
                from jiansu_logistics.lingxing import packing_ops, sta_ops
                link, lerr = packing_ops.sta_link(plan_name)
                if not lerr:
                    detail, derr = sta_ops.fetch_detail(link["sid"], link["inbound_plan_id"])
                    if not derr and str((detail or {}).get("status") or "").upper() != "VOIDED":
                        sta_fbas = {s.get("shipmentConfirmationId")
                                    for s in (detail or {}).get("shipmentList") or []}
                        sta_fbas.discard(None)
                        if sta_fbas and sta_fbas != fba_ids:
                            hint = ("该批次刷过仓库,重新生成发货清单后会按 STA 新货件号"
                                    if sp_ops.had_rebuild(plan_name) else "")
                            raise CommandError(
                                f"清单货件号与 STA 不一致: 清单={sorted(fba_ids)} "
                                f"STA={sorted(sta_fbas)};{hint or '重新生成发货清单'}")
            except CommandError:
                raise
            except Exception as e:  # noqa: BLE001 —— 读取失败只告警,审计闸仍会兜底
                self.stdout.write(self.style.WARNING(f"STA 对比跳过: {e}"))

        err = sp_ops.require_confirm(confirm, fba_ids)
        if err:
            raise CommandError(err)

        key = Path(spec).stem
        pending = PENDING / f"{key}.json"
        if pending.exists():
            try:
                info = json.loads(pending.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise CommandError(
                    f"待复查标记损坏 {pending};先确认上次建单结果,再手动删该文件重试")
            raise CommandError(
                f"上次建单结果未知(request_flag={info.get('flag', '')});"
                f"先 sp_find --flag {info.get('flag', '')} 核实,确认没建出来再删 {pending} 重试")

        flag, err = sp_ops.create_ready_send_order(payload)
        if err:
            raise CommandError(err)
        PENDING.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps({"flag": flag, "spec": str(spec)},
                                      ensure_ascii=False), encoding="utf-8")
        self.stdout.write(f"已提交,request_flag={flag},等计划关联发货单…")
        # searchProcessResult 不记录 createReadySendOrder,建单成功只能看计划关联
        sns, werr = sp_ops.wait_plan_order(plan_name)
        if werr:
            raise CommandError(f"查询计划关联失败: {werr};标记保留 {pending}")
        if not sns:
            raise CommandError(
                "60s 内计划还没关联发货单(服务端仍可能在处理)。"
                "先去领星发货单列表按今天创建时间核实;"
                f"确认没建出来再删 {pending} 重试,别直接重跑")
        pending.unlink(missing_ok=True)
        self.stdout.write(self.style.SUCCESS(
            f"发货单已关联计划 {plan_name}: {', '.join(sns)}"
            f"(用时 {time.time() - t0:.1f}s)"))
        # 建完立即核对单据明细:箱数、物流费用、辅料(细节错了当场提示)
        expect_boxes = sum(int(b.get("box_num") or 1) for b in boxes)
        d, derr = sp_ops._read_sn(sns[0])[1:]
        if derr:
            self.stdout.write(self.style.WARNING(f"明细回读失败: {derr}"))
        else:
            total = ((d or {}).get("box_total") or {}).get("total_box_num")
            if total is not None and int(total) != expect_boxes:
                self.stdout.write(self.style.ERROR(
                    f"装箱不一致: 发货单 {total} 箱,实际 {expect_boxes} 箱"))
            estimate = (((d or {}).get("head_logistics_list") or {})
                        .get("estimate_expenses_list") or {})
            if not estimate.get("logistics_fee"):
                self.stdout.write(self.style.WARNING(
                    "物流费用未回填(渠道分档价缺失?)"))
            if not (d or {}).get("auxs"):
                # 去产品信息页核对:有辅料关联才值得跑自动填写
                aux_n = -1
                try:
                    skus = sorted({x.get("sku") for x in (d or {}).get("items") or []
                                   if x.get("sku")})
                    if skus:
                        info, ierr = client.call(
                            "/erp/sc/routing/data/local_inventory/batchGetProductInfo",
                            {"skus": skus})
                        rows = (info if isinstance(info, list)
                                else (info or {}).get("list") or [])
                        aux_n = sum(len(r.get("aux_relation_list") or []) for r in rows)
                except Exception:  # noqa: BLE001 —— 只是提示,不影响建单
                    aux_n = -1
                if aux_n == 0:
                    self.stdout.write(self.style.WARNING(
                        "辅料未关联:产品信息页也没有辅料关联,先去商品管理维护辅料"))
                elif aux_n > 0:
                    self.stdout.write(self.style.WARNING(
                        f"辅料未关联:产品信息页有 {aux_n} 条关联,跑 sp_aux_fill 自动填写"))
                else:
                    self.stdout.write(self.style.WARNING(
                        "辅料未关联:领星「关联辅料→自动填写」"))
