"""数据审计:规则化查孤儿/缺口/待处理,不猜业务。

只读;--notify 把清单推飞书。每日跑一次即可。
"""
import os
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count
from django.utils import timezone

from jiansu_logistics.carriers.models import CarrierIncident
from jiansu_logistics.carriers.services import carrier_for_name
from jiansu_logistics.lingxing.models import PlanItem, Product
from jiansu_logistics.products.models import Customs, Listing, ShopTax, Unclaimed
from jiansu_logistics.products.tax_ids import lookup as tax_lookup
from jiansu_logistics.quotes.analysis import tax_of
from jiansu_logistics.quotes.models import Quote, QuoteSource
from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS, EUROPE_CODES

BASE = Path(settings.BASE_DIR)


class Command(BaseCommand):
    help = "数据审计:孤儿/缺口/待处理清单(只读,--notify 推飞书)"

    def add_arguments(self, parser):
        parser.add_argument("--notify", action="store_true")
        parser.add_argument("--chat", default=os.environ.get("FEISHU_CHAT_ID", ""))

    def handle(self, *args, notify: bool, chat: str, **opts):
        issues = []
        add = issues.append

        # 商品库
        bare = Product.objects.filter(net_g__isnull=True).count()
        if bare:
            add(f"[产品] {bare} 个产品缺净重/箱规,跑 products_detail --all")
        blank = Listing.objects.filter(sku="").count()
        if blank:
            add(f"[映射] {blank} 条 MSKU 还没换出 SKU,跑 products_link 后人工认领")
        # MSKU 按店铺作用域:同 MSKU 不同店铺各挂各的 SKU 不算冲突
        # Listing 唯一键是 (msku, sid):同一 MSKU 不同店铺各挂各的 SKU 不算冲突,
        # 同店铺重复行被库约束挡住,无需再报"一码多 SKU"
        prod_skus = set(Product.objects.values_list("sku", flat=True))
        orphan = [c for c in Customs.objects.exclude(sku="").values_list("sku", flat=True).distinct()
                  if c not in prod_skus]
        if orphan:
            add(f"[报关] {len(orphan)} 个 SKU 不在产品库: {', '.join(sorted(orphan)[:8])}")
        no_sku = Customs.objects.filter(sku="").count()
        if no_sku:
            add(f"[报关] {no_sku} 行未挂 SKU(留人工 products_verdict)")
        suspect = Customs.objects.filter(checked="suspect").count()
        if suspect:
            add(f"[报关] {suspect} 行是文件名/文件夹兜底推断,待人工核查")
        bad_prov = []
        for prov in Customs.objects.exclude(provider="").values_list("provider", flat=True).distinct():
            if carrier_for_name(prov) is None:
                bad_prov.append(prov)
        if bad_prov:
            add(f"[报关] 货代未建档案: {', '.join(bad_prov[:8])}(先 carrier_sync)")

        # 报价
        non_eu = Quote.objects.exclude(country__in=EUROPE_CODES).count()
        if non_eu:
            add(f"[报价] {non_eu} 行非欧洲,跑 quotes_prune_non_europe")
        failed = QuoteSource.objects.exclude(sha256="").annotate(
            n=Count("quote")).filter(n=0).count()
        if failed:
            add(f"[报价] {failed} 个导入来源有 sha 无报价(导入失败/全非欧)")

        # 店铺税号
        vat_gap = Unclaimed.objects.filter(key__startswith="vat:").count()
        if vat_gap:
            add(f"[税号] {vat_gap} 个店铺×国家缺 VAT/EORI,找运营补 shop_tax")
        pairs = set()
        for sid, nation, channel in PlanItem.objects.exclude(logistics_name="").values_list(
                "sid", "nation", "logistics_name"):
            ctry = COUNTRY_TOKENS.get(nation or "", "")
            if ctry and tax_of(channel or "") == "自税/递延":
                pairs.add((sid, ctry))
        missing_tax = []
        for sid, ctry in sorted(pairs, key=lambda x: (str(x[0]), x[1])):
            tax = tax_lookup(sid, "", ctry)
            if not (tax.get("vat") and tax.get("eori")):
                missing_tax.append(f"{sid}/{ctry}")
        if missing_tax:
            add(f"[税号] {len(missing_tax)} 个自税递延计划缺店铺税号: "
                f"{', '.join(missing_tax[:8])}")

        # 计划规则:一张计划=一个国家+一个目标仓;混国家/多 STA 运营线外拆,工具不处理
        by_seq: dict[str, list] = {}
        for r in PlanItem.objects.values("plan__seq", "nation",
                                         "sta_inbound_plan_id", "status"):
            by_seq.setdefault(r["plan__seq"], []).append(r)
        split_needed = []
        for seq, its in by_seq.items():
            nations = sorted({i["nation"] for i in its if i["nation"]})
            stas = {i["sta_inbound_plan_id"] for i in its if i["sta_inbound_plan_id"]}
            if (len(nations) > 1 or len(stas) > 1) and any(
                    i["status"] not in (10, None) for i in its):
                tail = f",{len(stas)}STA" if len(stas) > 1 else ""
                split_needed.append(f"{seq}({'/'.join(nations)}{tail})")
        if split_needed:
            add(f"[计划] {len(split_needed)} 个计划混国家/多STA,必须运营在领星拆成"
                f"单国家计划后再用工具(不拆不给用): {', '.join(sorted(split_needed)[:8])}")

        # 物流商事故
        unlinked = CarrierIncident.objects.filter(shipment__isnull=True).exclude(reference="").count()
        if unlinked:
            add(f"[事故] {unlinked} 条有参考号但没关联发货单,跑 carrier_incident_link")

        # 文件/标记
        sta_pending = list((BASE / "data" / "sta_pending").glob("*.json")) \
            if (BASE / "data" / "sta_pending").exists() else []
        if sta_pending:
            add(f"[STA] {len(sta_pending)} 个建单中断标记,核对领星后清理")
        cutoff = timezone.now() - timedelta(days=7)
        stale_forms = [p for p in (BASE / "data" / "forms").glob("*.UNVERIFIED")
                       if timezone.datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.get_current_timezone()) < cutoff] \
            if (BASE / "data" / "forms").exists() else []
        if stale_forms:
            add(f"[表单] {len(stale_forms)} 份发票超过 7 天未核验/未下单")

        if not issues:
            self.stdout.write(self.style.SUCCESS("数据审计:未发现异常"))
        else:
            for line in issues:
                self.stdout.write(line)
            self.stdout.write(f"共 {len(issues)} 类问题")

        if notify:
            if not chat:
                raise CommandError("--notify 需要飞书 chat_id(--chat 或 FEISHU_CHAT_ID)")
            from jiansu_logistics.forwarders import feishu
            body = "【见素物流·数据审计】\n" + ("\n".join(issues) if issues else "未发现异常")
            try:
                feishu.text(chat, body[:3500])
            except RuntimeError as e:
                raise CommandError(f"飞书推送失败: {e}")
            self.stdout.write(self.style.SUCCESS("已推送飞书"))
