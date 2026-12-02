"""物流商骨架同步:规范名 + 别名,合并重复物流商,补齐领星发货单里出现的物流商。

- KNOWN: 规范名 -> 别名(报价表/领星写法不同:欧克 vs 欧克国际…)
- 合并:别名同名的 Carrier 上的报价/事故转到规范 Carrier 后删除(confirm 闸)
- 补齐:领星 Shipment.logistics_provider_name 里出现但 Carrier 表没有的,建骨架
默认 dry-run;--write --confirm <合并+新建总数> 才落库。
"""
from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.carriers.models import Carrier, CarrierIncident
from jiansu_logistics.carriers.services import provider_matches
from jiansu_logistics.lingxing.models import Shipment
from jiansu_logistics.quotes.models import Quote

KNOWN = {
    "欧克国际": ["欧克"],
    "运达通卡航": ["运达通"],
    "百易卡航": ["百易"],
    "智谷供应链": ["智谷"],
    "六陆-AAF": ["六陆", "美通", "AAF"],
    "嘀嗒嘀": [],
    "第一卡航": [],
    "开源通达": [],
    "乐天集运": ["乐天"],
    "胜云国际": ["胜云"],
    "纽酷国际": ["纽酷"],
    "诺派星云": ["诺派"],
    "鸿泰辉": [],
    "新启天": [],
    "宁致物流": ["宁致"],
    "英美跨境": [],
    "运达通": [],
}


def _merge_aliases(existing: str, new: list[str], canonical: str) -> list[str]:
    out = {a.strip() for a in (existing or "").split(",") if a.strip()}
    out |= {a for a in new if a and a != canonical}
    return sorted(out)


class Command(BaseCommand):
    help = "物流商骨架:规范名+别名,合并重复,补领星里出现的物流商"

    def add_arguments(self, parser):
        parser.add_argument("--write", action="store_true")
        parser.add_argument("--confirm", default="", help="dry-run 报的条数,原样输入")

    def handle(self, *args, write: bool, confirm: str, **opts):
        merges, creates, alias_updates = [], [], []
        for canonical, aliases in KNOWN.items():
            c = Carrier.objects.filter(name=canonical).first()
            if not c:
                creates.append(canonical)
            else:
                if any(a not in (c.aliases or "") for a in aliases if a):
                    alias_updates.append((c, aliases))
            for alias in aliases:
                dup = Carrier.objects.filter(name=alias).exclude(name=canonical).first()
                if dup:
                    merges.append((dup, canonical))
        # 领星供应商名补齐(只做欧洲;日本/美国等历史线路不建骨架,自提/海外仓不是货代)
        known_variants = set(KNOWN.keys())
        for aliases in KNOWN.values():
            known_variants |= set(aliases)
        for c in Carrier.objects.all():
            known_variants |= set(([c.name] + [a.strip() for a in (c.aliases or "").split(",")
                                               if a.strip()]))
        SKIP_TOKENS = ("日本", "美国", "加拿大", "澳洲", "墨西哥", "韩国",
                       "新加坡", "马来西亚", "自提", "海外仓", "亚马逊")
        for (prov,) in Shipment.objects.values_list("logistics_provider_name").distinct():
            if not prov:
                continue
            if any(k in prov for k in SKIP_TOKENS):
                continue
            if any(v and v in prov for v in known_variants):
                continue
            if Carrier.objects.filter(name=prov).exists() or prov in creates:
                continue
            creates.append(prov)

        for dup, canonical in merges:
            nq = Quote.objects.filter(carrier=dup).count()
            ni = CarrierIncident.objects.filter(carrier=dup).count()
            self.stdout.write(f"[合并] {dup.name} → {canonical} (报价 {nq} / 事故 {ni})")
        for c, aliases in alias_updates:
            self.stdout.write(f"[别名] {c.name}: {','.join(_merge_aliases(c.aliases, aliases, c.name))}")
        for name in creates:
            self.stdout.write(f"[新建] {name}")

        total = len(merges) + len(creates)
        if not write:
            self.stdout.write(f"\n合并 {len(merges)} 个 + 新建 {len(creates)} 个 = {total} 条。"
                              f"写库: --write --confirm {total}")
            return
        if confirm != str(total):
            raise CommandError(f"--confirm 应原样输入 {total},收到 {confirm!r}")
        for canonical, aliases in KNOWN.items():
            c, _ = Carrier.objects.get_or_create(name=canonical)
            c.aliases = ",".join(_merge_aliases(c.aliases, aliases, canonical))
            c.save()
        for dup, canonical in merges:
            target = Carrier.objects.get(name=canonical)
            Quote.objects.filter(carrier=dup).update(carrier=target)
            CarrierIncident.objects.filter(carrier=dup).update(carrier=target)
            dup.delete()
        for name in creates:
            Carrier.objects.get_or_create(name=name, defaults={"notes": "carrier_sync 自动补骨架"})
        self.stdout.write(self.style.SUCCESS(
            f"完成:合并 {len(merges)},新建 {len(creates)};Carrier 共 {Carrier.objects.count()}"))
