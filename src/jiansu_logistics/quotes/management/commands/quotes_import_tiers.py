"""把四国「时效分层」对比表里某物流商的行导入报价库(Quote)。

用途:源表更新后,让 logistics_preview / 比价 用上最新渠道价。
- 每行 = 渠道×20/50/100KG(weight_max 49/99/空)
- product = 表内产品页标题;channel/channel_original = 路径
- --replace-provider:先清掉该物流商全部旧 Quote(含历史排名表行),再写本次
只读 Excel;写库前请备份 data/db.sqlite3。
"""
import re
from decimal import Decimal
from pathlib import Path

import openpyxl
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.carriers.models import Carrier
from jiansu_logistics.quotes.models import Quote, QuoteSource

MODES = {"空运": "air", "海运": "sea", "铁路": "rail", "卡航": "truck",
         "快递": "express"}
COUNTRY = {"德国": "DE", "法国": "FR", "英国": "GB", "西班牙": "ES"}


def _dec(v):
    try:
        return Decimal(str(v))
    except Exception:
        return None


def _transit(text):
    ns = [int(x) for x in re.findall(r"\d+", str(text or ""))]
    if not ns:
        return None, None
    return (ns[0], ns[1]) if len(ns) > 1 else (ns[0], ns[0])


class Command(BaseCommand):
    help = "从四国时效分层表导入某物流商的渠道价到报价库"

    def add_arguments(self, parser):
        parser.add_argument("--dir", required=True, help="新增报价时效分层目录")
        parser.add_argument("--provider", default="欧克国际")
        parser.add_argument("--replace-provider", action="store_true",
                            help="先删除该物流商所有旧报价(含排名表来源)")

    def handle(self, *args, dir: str, provider: str, replace_provider: bool, **opts):
        base = Path(dir)
        files = sorted(base.glob("*物流时效性对比-*.xlsx"))
        if not files:
            raise CommandError(f"{base} 下没有时效性对比工作簿")
        carrier, _ = Carrier.objects.get_or_create(name=provider)
        rows = {}
        for f in files:
            country = next((c for cn, c in COUNTRY.items() if cn in f.name), "")
            if not country:
                continue
            wb = openpyxl.load_workbook(f, data_only=True)
            for ws in wb.worksheets:
                if ws.title.startswith("00") or not ws.title[0].isdigit():
                    continue
                for r in ws.iter_rows(min_row=3, max_col=14, values_only=True):
                    a = str(r[0] or "").strip()
                    if a not in MODES or str(r[1] or "").strip() != provider:
                        continue
                    path = str(r[2] or "").strip()
                    time_s = str(r[3] or "").strip()
                    tax = str(r[4] or "").strip()
                    prices = (_dec(r[5]), _dec(r[6]), _dec(r[7]))
                    key = (country, ws.title, a, path, time_s, tax, prices)
                    rows[key] = True
            wb.close()
        if not rows:
            raise CommandError(f"表里没有 {provider} 的行")
        if replace_provider:
            n_old = Quote.objects.filter(carrier=carrier).count()
            Quote.objects.filter(carrier=carrier).delete()
            self.stdout.write(f"已清旧报价 {n_old} 行")
        src, _ = QuoteSource.objects.update_or_create(
            ref=f"tiers:{provider}",
            defaults={"kind": "excel", "note": f"{provider} 时效分层表导入"})
        Quote.objects.filter(source=src).delete()
        objs = []
        for (country, sheet, lane, path, time_s, tax, prices) in rows:
            lo, hi = _transit(time_s)
            for w, price in zip((20, 50, 100), prices):
                if price is None:
                    continue
                objs.append(Quote(
                    carrier=carrier, source=src, product=sheet, channel=path,
                    channel_original=path, mode=MODES[lane], country=country,
                    weight_min=w, weight_max={20: 49, 50: 99, 100: None}[w],
                    price=price, currency="CNY", transit_min=lo, transit_max=hi,
                    raw_json={"sheet": sheet, "lane": lane, "tax": tax,
                              "import": "tiers"}))
        Quote.objects.bulk_create(objs)
        chans = {(o.channel, o.country) for o in objs}
        self.stdout.write(self.style.SUCCESS(
            f"导入 {provider}: 渠道×国家 {len(chans)},Quote {len(objs)} 行"))
