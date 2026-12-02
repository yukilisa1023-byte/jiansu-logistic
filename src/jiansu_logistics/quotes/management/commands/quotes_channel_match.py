"""报价渠道 ↔ 领星渠道名对齐检查(只读,不改库)。

Quote.channel(领星命名)/channel_original(货代原名) 对 lingxing.Channel.channel_name:
- 精确命中 → OK
- 模糊命中(相似度高 + 物流商名对得上)→ 给建议
- 找不到 → 列出,手工确认
"""
import difflib
import re

from django.core.management.base import BaseCommand

from jiansu_logistics.lingxing.models import Channel
from jiansu_logistics.quotes.models import Quote


def _norm(s: str) -> str:
    return re.sub(r"[\s()（）\[\]【】*·\-_/]+", "", (s or "").lower())


COUNTRIES = ("德国", "法国", "英国", "西班牙", "意大利", "美国", "加拿大",
             "澳大利亚", "波兰", "捷克", "荷兰", "比利时", "欧洲")


def sig(text: str) -> tuple[str, str]:
    """(国家, 运输方式);方式= sea/truck/rail/air。用于挡住跨国家/跨方式的误配建议。"""
    t = text or ""
    country = next((c for c in COUNTRIES if c in t), "")
    if "海运" in t or "海派" in t or "快船" in t:
        mode = "sea"
    elif "空派" in t or "空运" in t:
        mode = "air"
    elif "卡航" in t or "卡车" in t:
        mode = "truck"
    elif "铁路" in t or "陆运" in t:
        mode = "rail"
    else:
        mode = ""
    return country, mode


def best_channel(texts: list[str], carrier: str,
                 channels: list[dict]) -> tuple[str, float, str]:
    """(最佳渠道名, 分数, 物流商是否对上)。分数=渠道名相似度,物流商对上 +0.15。
    只在 国家+运输方式 一致的候选里找,跨国家/跨方式一律不给建议。"""
    want = sig(texts[0] if texts else "")
    cands = []
    for ch in channels:
        if sig(ch["channel_name"]) != want:
            continue
        score = max((difflib.SequenceMatcher(None, _norm(t), _norm(ch["channel_name"])).ratio()
                     if _norm(t) else 0.0 for t in texts))
        prov = _norm(carrier)
        pname = _norm(ch["provider_name"])
        prov_ok = bool(prov and pname and (prov in pname or pname in prov))
        if prov_ok:
            score += 0.15
        cands.append((score, ch["channel_name"], prov_ok))
    if not cands:
        return "", 0.0, False
    score, name, prov_ok = max(cands)
    return name, score, prov_ok


class Command(BaseCommand):
    help = "报价渠道名 ↔ 领星渠道名对齐检查(只读):精确/建议/无候选"

    def add_arguments(self, parser):
        parser.add_argument("--min-score", type=float, default=0.6,
                            help="模糊建议的最低分(默认 0.6)")
        parser.add_argument("--carrier", default="", help="只看某物流商")

    def handle(self, *args, min_score: float, carrier: str, **opts):
        qs = Quote.objects.all()
        if carrier:
            qs = qs.filter(carrier__name__contains=carrier)
        rows = (qs.values_list("carrier__name", "channel", "channel_original")
                .distinct().order_by("carrier__name"))
        channels = list(Channel.objects.values("channel_name", "provider_name"))
        exact = fuzzy = none = 0
        for cname, chan, orig in rows:
            texts = [t for t in (chan, orig) if t]
            hit = None
            for t in texts:
                hit = next((ch for ch in channels if _norm(ch["channel_name"]) == _norm(t)), None)
                if hit:
                    break
            if hit:
                exact += 1
                continue
            name, score, prov_ok = best_channel(texts, cname, channels)
            if name and score >= min_score and prov_ok:
                fuzzy += 1
                self.stdout.write(f"[建议] {cname} | {chan or orig}  →  {name}  (score {score:.2f})")
            else:
                none += 1
                sug = f";最近候选 {name} ({score:.2f})" if name else ""
                self.stdout.write(f"[缺] {cname} | {chan or orig}{sug}")
        self.stdout.write(f"\n报价渠道组合 {len(rows)} 个:精确 {exact} / 有建议 {fuzzy} / 无候选 {none}")
