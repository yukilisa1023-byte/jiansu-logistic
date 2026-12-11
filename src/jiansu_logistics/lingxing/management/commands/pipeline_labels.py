"""下单后从货代平台下载物流发票/系统标签。

按计划找已确认货件的 FBA;逐票查货代运单 → 下载系统标签 PDF。
只读货代平台,不下单、不改状态。会话失效先 fw_login。
"""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.forwarders import gateway, portal, session
from jiansu_logistics.forwarders.sites import (DIDADI_SITE, site_for_provider,
                                               unknown_site_hint)
from jiansu_logistics.lingxing import labels_ops, packing_ops, sta_ops, track_ops
from jiansu_logistics.lingxing.labels_summary import goods_by_box
from jiansu_logistics.lingxing.models import Product
from jiansu_logistics.products.invoice_ops import plan_context, plan_provider


class Command(BaseCommand):
    help = "从货代平台下载物流发票/系统标签(按 FBA 查运单)"

    def add_arguments(self, parser):
        parser.add_argument("--plan", required=True, help="批次号 RP…")
        parser.add_argument("--fba", action="append", default=[], help="只下一票,可重复")

    def handle(self, *args, plan: str, fba: list[str], **opts):
        sid_of: dict[str, int] = {}
        if fba:
            for code in fba:
                link_i, err = packing_ops.sta_link_for_fba(plan, code)
                if err:
                    raise CommandError(f"{code}: {err}")
                sid_of[code] = link_i["sid"]
            fbas = list(fba)
        else:
            link, err = packing_ops.sta_link(plan)
            if err:
                raise CommandError(err)
            detail, err = sta_ops.fetch_detail(link["sid"], link["inbound_plan_id"])
            if err:
                raise CommandError(f"读 STA 详情: {err}")
            fbas = [s.get("shipmentConfirmationId")
                    for s in (detail or {}).get("shipmentList") or []
                    if s.get("shipmentConfirmationId")]
            for code in fbas:
                sid_of[code] = link["sid"]
        if not fbas:
            raise CommandError("计划里没有 FBA 货件")

        fba_label_path = None
        if fbas:
            fba_label_path, lerr = labels_ops.save_labels(plan, fbas)
            if lerr:
                self.stdout.write(self.style.WARNING(f"FBA FBA标签没下到: {lerr}"))
                fba_label_path = None

        done = 0
        manifests: dict[Path, list] = {}
        # 每票 FBA 的货代查询/下载互不依赖:并发,打印按 FBA 顺序
        with ThreadPoolExecutor(max_workers=min(4, len(fbas))) as pool:
            results = list(pool.map(
                lambda c: self._fetch(plan, c, sid_of.get(c, 0)), fbas))
        for it in results:
            if it.get("warning"):
                self.stdout.write(self.style.WARNING(it["warning"]))
                continue
            self.stdout.write(self.style.SUCCESS(it["msg"]))
            manifests.setdefault(it["out_dir"], []).append(it["manifest"])
            done += 1
        for out_dir, items in manifests.items():
            (out_dir / "manifest.json").write_text(
                json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        if fba_label_path:
            fdir = Path(settings.BASE_DIR) / "data" / "fw_labels" / "fba" / plan
            fdir.mkdir(parents=True, exist_ok=True)
            (fdir / "manifest.json").write_text(json.dumps([{
                "kind": "fba_label", "file": str(fba_label_path),
                "fba": ",".join(fbas),
            }], ensure_ascii=False, indent=2), encoding="utf-8")
            self.stdout.write(self.style.SUCCESS(f"FBA FBA标签: {fba_label_path}"))
        self.stdout.write(f"完成 {done}/{len(fbas)} 票")
        self.stdout.write(f"下一步: 发打包群 → feishu_send_labels --plan {plan};"
                          f"次日追踪 → pipeline_track --plan {plan}")

    def _fetch(self, plan: str, code: str, sid: int) -> dict:
        """单票(线程内跑):查货代运单 + 下载系统标签 PDF。"""
        ctx, _ = plan_context(plan, code)
        provider = (ctx or {}).get("provider") or plan_provider(plan)
        site = site_for_provider(provider)
        if not site:
            return {"warning": f"{code}: {unknown_site_hint(provider)}"}
        try:
            if site == DIDADI_SITE:
                rows = gateway.find_by_fba(site, code)
            else:
                rows = session.call(site, lambda: portal.find_by_fba(site, code))
        except portal.SessionExpired as e:
            raise CommandError(f"{e}\n自动重登失败,先跑: fw_login --site {site}")
        except RuntimeError as e:
            raise CommandError(f"{code} @ {site}: {e}")
        if not rows:
            return {"warning": f"{code} @ {site}: 还没下单"}
        ids = [r["_id"] for r in rows]
        boxes, _ = track_ops.fetch_boxes(sid, code)
        skus = {p.get("sku") for b in boxes or [] for p in b.get("products") or []
                if p.get("sku")}
        name_by_sku = {p.sku: p.product_name
                       for p in Product.objects.filter(sku__in=skus)}
        goods = goods_by_box(boxes or [], name_by_sku)
        sn = rows[0]["运单号"]
        out_dir = Path(settings.BASE_DIR) / "data" / "fw_labels" / site / plan
        try:
            if site == DIDADI_SITE:
                path, err = gateway.download_labels(site, ids, out_dir)
            else:
                path, err = session.call(
                    site, lambda: portal.download_labels(site, ids, out_dir))
        except portal.SessionExpired as e:
            raise CommandError(f"{code} 下载标签时会话失效: {e}")
        except RuntimeError as e:
            raise CommandError(f"{code} 下载标签失败: {e}")
        if err:
            raise CommandError(f"{code} 下载标签失败: {err}")
        return {
            "ok": True, "msg": f"{code} {sn} → {path}", "out_dir": out_dir,
            "manifest": {
                "fba": code, "sn": sn, "site": site, "file": str(path),
                "country": (ctx or {}).get("country") or "",
                "box_count": len(boxes or []), "goods": goods,
            },
        }
