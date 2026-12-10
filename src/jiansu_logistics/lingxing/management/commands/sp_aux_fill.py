"""自动填辅料:释放库存 → 网页「自动填写辅料」→ 恢复分配。

背景:开放接口建单不带辅料;领星「自动填写辅料」只在待配货可点。
流程:
1. 已有辅料/非待发货或待配货 → 跳过或报错
2. 待发货先 releaseStock 退回待配货(该权限已开)
3. 调 tools/lx_aux_fill_playwright.py 点自动填写并保存
4. 回读领星 detail 确认 auxs 非空
5. 原来是待发货的,默认 lockStock 恢复;--leave-pending 则留在待配货给采购

默认 dry-run;真跑 --write --confirm <SP…>。
"""
import json
import os
import subprocess
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.lingxing import client, sp_ops

RELEASE = "/erp/sc/routing/storage/shipment/releaseStock"
LOCK = "/erp/sc/routing/storage/shipment/lockStock"
PRODUCT_INFO = "/erp/sc/routing/data/local_inventory/batchGetProductInfo"
UI_PY = os.environ.get(
    "LINGXING_UI_PYTHON",
    r"C:\Users\admin\AppData\Local\Programs\Python\Python313\python.exe")
SCRIPT = Path(settings.BASE_DIR) / "tools" / "lx_aux_fill_playwright.py"


class Command(BaseCommand):
    help = "自动填发货单辅料(释放→网页自动填写→恢复分配)。默认 dry-run"

    def add_arguments(self, parser):
        parser.add_argument("--sn", required=True, help="发货单号,逗号分隔")
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="写库时原样列全单号")
        parser.add_argument("--leave-pending", action="store_true",
                            help="填完留在待配货,不恢复分配(交给采购)")

    def handle(self, *args, sn: str, write: bool, confirm: str,
               leave_pending: bool, **opts):
        sns = [x.strip() for x in sn.replace("，", ",").split(",") if x.strip()]
        if not sns:
            raise CommandError("--sn 为空")
        plans = []
        for s in sns:
            detail, err = client.call(sp_ops.DETAIL, {"shipment_sn": s})
            if err:
                raise CommandError(f"{s} 读发货单失败: {err}")
            status = (detail or {}).get("status")
            auxs = len((detail or {}).get("auxs") or [])
            plans.append({"sn": s, "status": status,
                          "status_name": (detail or {}).get("status_name"),
                          "auxs": auxs, "id": (detail or {}).get("id")})
            self.stdout.write(
                f"{s} {plans[-1]['status_name']} 辅料 {auxs} 项")
        for p in plans:
            if p["auxs"]:
                raise CommandError(f"{p['sn']} 已有 {p['auxs']} 项辅料,不覆盖")
            if p["status"] not in (-1, 0):
                raise CommandError(
                    f"{p['sn']} 状态 {p['status_name']},只有待配货/待发货能处理")
        if not write:
            self.stdout.write(self.style.WARNING(
                "dry-run。执行加 --write --confirm " + ",".join(sns)))
            return
        exp = {x.strip() for x in confirm.replace("，", ",").split(",") if x.strip()}
        if exp != set(sns):
            raise CommandError("--confirm 必须与目标单号完全一致: " + ",".join(sns))

        for p in plans:
            self._fill(p, leave_pending)

    def _wait_status(self, sn: str, want: int, timeout: float = 30) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            detail, err = client.call(sp_ops.DETAIL, {"shipment_sn": sn})
            if not err and (detail or {}).get("status") == want:
                return True
            time.sleep(2)
        return False

    def _product_aux_count(self, sn: str) -> int:
        """产品信息页该单 SKU 的辅料关联条数(核对自动填写是否该有数据)。"""
        detail, err = client.call(sp_ops.DETAIL, {"shipment_sn": sn})
        if err:
            return -1
        skus = sorted({x.get("sku") for x in (detail or {}).get("items") or []
                       if x.get("sku")})
        if not skus:
            return -1
        data, err = client.call(PRODUCT_INFO, {"skus": skus})
        if err:
            return -1
        rows = data if isinstance(data, list) else (data or {}).get("list") or []
        return sum(len(r.get("aux_relation_list") or []) for r in rows)

    def _fill(self, p: dict, leave_pending: bool) -> None:
        t0 = time.time()
        sn, oid, was = p["sn"], p["id"], p["status"]
        released = False
        try:
            expect = self._product_aux_count(sn)
            if expect == 0:
                raise CommandError(
                    f"{sn} 产品信息页没有辅料关联(商品管理→辅料),先维护再加")
            if expect > 0:
                self.stdout.write(f"{sn} 产品信息页有 {expect} 条辅料关联")
            if was == 0:
                data, err = client.call(RELEASE, {"shipment_nos": [sn]})
                if err:
                    raise CommandError(f"{sn} 释放库存失败: {err}")
                released = True
                if not self._wait_status(sn, -1):
                    raise CommandError(f"{sn} 释放后 30s 内没回到待配货")
                self.stdout.write(f"{sn} 已释放库存 → 待配货")

            proc = subprocess.run(
                [UI_PY, str(SCRIPT), sn, str(oid)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=240, cwd=str(settings.BASE_DIR))
            last = (proc.stdout or "").strip().splitlines()[-1:] or [""]
            try:
                res = json.loads(last[0])
            except ValueError:
                raise CommandError(
                    f"{sn} 网页脚本无结果: {(proc.stderr or proc.stdout)[-300:]}")
            if not res.get("ok"):
                hint = (f";产品信息页有 {expect} 条辅料关联,自动填写未带出,"
                        "核对辅料关联/页面状态") if expect > 0 else ""
                raise CommandError(f"{sn} 网页填辅料失败: {res.get('err')}{hint}")

            detail, err = client.call(sp_ops.DETAIL, {"shipment_sn": sn})
            if err:
                raise CommandError(f"{sn} 回读失败: {err}")
            got = len((detail or {}).get("auxs") or [])
            if not got:
                raise CommandError(f"{sn} 网页点了自动填写,但回读仍无辅料")
            self.stdout.write(self.style.SUCCESS(
                f"{sn} 辅料已填 {got} 项(用时 {time.time() - t0:.1f}s)"))
            log_action("sp.aux_fill", target=sn,
                       detail=f"辅料 {got} 项", actor="cli")

            if was == 0 and not leave_pending:
                data, err = client.call(LOCK, {"shipment_nos": [sn],
                                               "is_auto_batch": 0})
                if err:
                    raise CommandError(f"{sn} 辅料已填,但恢复分配失败: {err}")
                if not self._wait_status(sn, 0):
                    raise CommandError(f"{sn} 辅料已填,但 30s 内没回到待发货")
                self.stdout.write(f"{sn} 已恢复分配 → 待发货")
        except Exception:
            # 失败时如果动过状态,尽量恢复到原来,别把单卡在半路
            if released and was == 0:
                client.call(LOCK, {"shipment_nos": [sn], "is_auto_batch": 0})
            raise
