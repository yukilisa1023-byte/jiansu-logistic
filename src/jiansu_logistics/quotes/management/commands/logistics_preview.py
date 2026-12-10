"""第⓪步 物流预览:按 国家/重量/时效要求/品类 从报价库挑最合适渠道报运营。

两种用法:
1) 交互式(运营直接跑): `python manage.py logistics_preview` 或 `--interactive`
   按提示填:国家→货物/品类→总重→运输方式→时效要求→税制;出建议后可连续再查。
2) 参数式(脚本/自动化): 全部用参数,缺参报错。

只读,不写领星、不写库。欧洲白名单内。
"""
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.carriers.models import Carrier
from jiansu_logistics.carriers.services import name_variants, trust_score
from jiansu_logistics.lingxing.models import Shipment
from jiansu_logistics.lingxing.warehouses import (find_country_of_warehouse,
                                                  warehouses_by_country)
from jiansu_logistics.quotes.analysis import candidates, quote_tax, tax_of
from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS, EUROPE_CODES

MODES = {"air": "空运", "sea": "海运", "rail": "铁路", "truck": "卡航",
         "express": "快递", "other": "其他"}
MODE_MENU = [("", "不限"), ("air", "空运"), ("truck", "卡航"),
             ("rail", "铁路"), ("sea", "海运")]


def _credit(carrier: Carrier) -> tuple[float, str]:
    from django.db.models import Q
    q = Q()
    for v in name_variants(carrier):
        q |= Q(logistics_provider_name__contains=v)
    ships = Shipment.objects.filter(q).count()
    inc = carrier.incidents
    return trust_score(ships,
                       inc.filter(kind="lost").count(),
                       inc.filter(kind="delayed").count(),
                       inc.filter(claim_status="rejected").count(),
                       inc.filter(kind="lost", claim_status="none").count(),
                       manual_score=carrier.manual_score)


class Command(BaseCommand):
    help = "物流预览:国家+重量+时效要求 → 最合适渠道(交互式或参数式,只读)"

    def add_arguments(self, parser):
        parser.add_argument("--country", default="", help="国家码(DE/FR/GB/ES…)")
        parser.add_argument("--weight", type=float, default=0, help="货物总重 kg")
        parser.add_argument("--days", type=int, default=0, help="时效要求:最晚天数(不填=不限)")
        parser.add_argument("--mode", default="", choices=["", *MODES],
                            help="运输方式偏好;不填=全方式比较")
        parser.add_argument("--product", default="", help="品类/产品关键词")
        parser.add_argument("--warehouse", default="",
                            help="目标仓库(可多选,逗号分隔,如 DTM2,BER8);空=不限")
        parser.add_argument("--tax", default="", help="税制偏好: 包税 / 自税递延")
        parser.add_argument("--top", type=int, default=5, help="展示前 N 个渠道")
        parser.add_argument("--interactive", action="store_true",
                            help="交互式逐项输入(不带参数直接跑也行)")

    # ---------------- 交互输入 ----------------
    def _ask(self, prompt: str, default: str = "", required: bool = False, cast=None):
        while True:
            hint = f"[{default}]" if default else ""
            raw = input(f"{prompt}{hint}: ").strip()
            raw = raw or default
            if not raw:
                if required:
                    self.stdout.write(self.style.WARNING("  必填,再输一次"))
                    continue
                return ""
            if cast:
                try:
                    return cast(raw)
                except ValueError:
                    self.stdout.write(self.style.WARNING("  格式不对,再输一次"))
                    continue
            return raw

    def _ask_country(self) -> str:
        while True:
            raw = self._ask("国家(如 DE 或 德国)", required=True)
            code = raw.upper()
            if code in EUROPE_CODES:
                return code
            for name, c in COUNTRY_TOKENS.items():
                if raw == name and c in EUROPE_CODES:
                    return c
            self.stdout.write(self.style.WARNING("  只做欧洲:DE/FR/GB/ES/IT/PL… 再输一次"))

    def _select(self, prompt: str, options: list[str], default: int = 0) -> int:
        """终端下拉:方向键/j k 移动,回车选定,数字直选,Esc 取默认。非交互退化为数字输入。"""
        import sys
        esc = chr(27)
        if not sys.stdin.isatty():
            listing = "  ".join(f"{i + 1}){lbl}" for i, lbl in enumerate(options))
            while True:
                raw = self._ask(f"{prompt}[{options[default]}]({listing})",
                                default=str(default + 1))
                if raw.isdigit() and 1 <= int(raw) <= len(options):
                    return int(raw) - 1
                for i, lbl in enumerate(options):
                    if raw == lbl:
                        return i
                self.stdout.write(self.style.WARNING("  输入序号或名称"))
        try:
            import ctypes
            import msvcrt
            handle = ctypes.windll.kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint()
            ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 0x0004)

            def draw(cur: int, first: bool) -> None:
                if not first:
                    print(f"{esc}[{len(options)}A", end="")
                for i, lbl in enumerate(options):
                    if i == cur:
                        print(f"{esc}[K{esc}[7m> {i + 1}) {lbl}{esc}[0m")
                    else:
                        print(f"{esc}[K   {i + 1}) {lbl}")

            self.stdout.write(prompt + "(↑/↓ 选择,回车确认)")
            draw(default, True)
            cur = default
            up = chr(0)
            down = chr(224)
            enter = (chr(13), chr(10))
            escape = chr(27)
            while True:
                ch = msvcrt.getwch()
                if ch in (up, down):
                    k = msvcrt.getwch()
                    if k == "H":
                        cur = (cur - 1) % len(options)
                    elif k == "P":
                        cur = (cur + 1) % len(options)
                    else:
                        continue
                    draw(cur, False)
                elif ch in enter:
                    return cur
                elif ch == escape:
                    return default
                elif ch in "jk":
                    cur = (cur - 1) % len(options) if ch == "k" else (cur + 1) % len(options)
                    draw(cur, False)
                elif ch.isdigit() and 1 <= int(ch) <= len(options):
                    return int(ch) - 1
        except Exception:
            listing = "  ".join(f"{i + 1}){lbl}" for i, lbl in enumerate(options))
            raw = self._ask(f"{prompt}[{options[default]}]({listing})",
                            default=str(default + 1))
            return int(raw) - 1 if raw.isdigit() else default

    def _multi(self, prompt: str, options: list[str], default: list[int] | None = None) -> list[int]:
        """终端多选:空格勾选/取消,↑↓移动,回车确认,a 全选,Esc 清空。非交互退化为逗号序号。"""
        import sys
        esc = chr(27)
        chosen = set(default or [])
        if not sys.stdin.isatty():
            listing = "  ".join(f"{i + 1}){lbl}" for i, lbl in enumerate(options))
            raw = self._ask(f"{prompt}(可多选,逗号分隔;空=不限)({listing})", default="")
            if not raw:
                return []
            picked = []
            for tok in raw.replace("，", ",").split(","):
                tok = tok.strip()
                if not tok:
                    continue
                if tok.isdigit() and 1 <= int(tok) <= len(options):
                    picked.append(int(tok) - 1)
                else:
                    up = tok.upper()
                    for i, lbl in enumerate(options):
                        if up == lbl.upper():
                            picked.append(i)
            return sorted(set(picked))
        try:
            import ctypes
            import msvcrt
            handle = ctypes.windll.kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint()
            ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 0x0004)

            def draw(cur: int, first: bool) -> None:
                if not first:
                    print(f"{esc}[{len(options)}A", end="")
                for i, lbl in enumerate(options):
                    box = "x" if i in chosen else " "
                    if i == cur:
                        print(f"{esc}[K{esc}[7m> [{box}] {lbl}{esc}[0m")
                    else:
                        print(f"{esc}[K  [{box}] {lbl}")

            self.stdout.write(prompt + "(空格勾选,↑/↓移动,回车确认,a 全选,Esc 清空)")
            draw(0, True)
            cur = 0
            up, down = chr(0), chr(224)
            enter = (chr(13), chr(10))
            while True:
                ch = msvcrt.getwch()
                if ch in (up, down):
                    k = msvcrt.getwch()
                    if k == "H":
                        cur = (cur - 1) % len(options)
                    elif k == "P":
                        cur = (cur + 1) % len(options)
                    else:
                        continue
                    draw(cur, False)
                elif ch == " ":
                    if cur in chosen:
                        chosen.discard(cur)
                    else:
                        chosen.add(cur)
                    draw(cur, False)
                elif ch in enter:
                    return sorted(chosen)
                elif ch == esc:
                    return []
                elif ch in "aA":
                    chosen = set(range(len(options)))
                    draw(cur, False)
                elif ch in "jk":
                    cur = (cur - 1) % len(options) if ch == "k" else (cur + 1) % len(options)
                    draw(cur, False)
        except Exception:
            listing = "  ".join(f"{i + 1}){lbl}" for i, lbl in enumerate(options))
            raw = self._ask(f"{prompt}(可多选,逗号分隔;空=不限)({listing})", default="")
            return []

    def _ask_warehouses(self, country: str) -> list[str]:
        codes = warehouses_by_country().get(country, [])
        if not codes:
            raw = self._ask("目标仓库(该国家暂无仓库库,可手输代码,空=不限)")
            return [raw.upper()] if raw else []
        idx = self._multi(f"目标仓库 {country}", codes)
        return [codes[i] for i in idx]

    def _ask_mode(self) -> str:
        idx = self._select("运输方式", [lbl for _, lbl in MODE_MENU], default=0)
        return MODE_MENU[idx][0]

    def _ask_tax(self) -> str:
        idx = self._select("税制", ["不限", "包税", "自税递延"], default=0)
        return ["", "包税", "自税递延"][idx]

    def _interactive(self, args: dict) -> bool:
        """返回 True = continue 查下一票。"""
        self.stdout.write(self.style.SUCCESS(
            "\n== 物流预览(第0步)== 按提示填写;回车用方括号默认值"))
        args["country"] = args.get("country") or self._ask_country()
        if not args.get("warehouse"):
            args["warehouse"] = ",".join(self._ask_warehouses(args["country"]))
        args["product"] = args.get("product") or self._ask("货物/品类关键词(可空)")
        if not args.get("weight"):
            args["weight"] = self._ask(
                "货物总重 kg", required=True,
                cast=lambda s: float(s.lower().replace("kg", "").strip()))
        if not args.get("mode"):
            args["mode"] = self._ask_mode()
        if not args.get("days"):
            args["days"] = self._ask(
                "时效要求:最晚几天到(可空=不限)",
                cast=lambda s: int(s.lower().replace("天", "").strip()))
        if not args.get("tax"):
            args["tax"] = self._ask_tax()
        self._run(**args)
        raw = self._ask("再查一票吗?(y/n)", default="n")
        return raw.lower().startswith("y")

    # ---------------- 推荐 ----------------
    def _run(self, country: str, weight: float, days: int, mode: str,
             product: str, tax: str, top: int = 5, warehouse: str = "", **_) -> list[dict]:
        ctry = country.upper()
        if ctry not in ("DE", "FR", "GB", "ES", "IT"):
            raise CommandError("只支持德国/法国/英国/西班牙/意大利")
        if ctry not in EUROPE_CODES:
            raise CommandError(f"{ctry} 不在欧洲业务范围(只做欧洲)")
        if weight <= 0:
            raise CommandError("--weight 必须大于 0")
        whs = [w.strip().upper() for w in (warehouse or "").replace("，", ",").split(",")
               if w.strip()]
        for w in whs:
            owner = find_country_of_warehouse(w)
            if owner and owner != ctry:
                self.stdout.write(self.style.WARNING(
                    f"  目标仓 {w} 属于 {owner},与所选国家 {ctry} 不一致(仍按输入继续)"))
        rows = candidates(ctry, weight, mode=mode, product=product, top=500)
        wh_note = ""
        if whs:
            hit = [q for q in rows
                   if any(w in str(q.destination or "").upper() for w in whs)]
            if hit:
                rows = hit
                wh_note = "(已按目标仓过滤报价行)"
            else:
                wh_note = "(报价表无目标仓明细,按该国家通用价)"
        if not rows:
            raise CommandError(f"{ctry} {weight:g}KG 没有匹配报价;先导入报价表或换国家/方式")
        need_tax = "递延" in tax or "自税" in tax
        slowest, unknown = None, 0
        best_by_channel: dict[tuple, dict] = {}
        credit_cache: dict[int, tuple[float, str]] = {}
        for q in rows:
            qtax = quote_tax(q)
            if tax:
                if need_tax and qtax != "自税/递延":
                    continue
                if not need_tax and qtax != "包税":
                    continue
            if days:
                if q.transit_max is None:
                    unknown += 1
                    continue
                if q.transit_max > days:
                    if slowest is None or q.transit_max < slowest.transit_max:
                        slowest = q
                    continue
            price = Decimal(str(q.price or 0))
            freight = price * Decimal(str(weight))
            if q.min_charge:
                freight = max(freight, Decimal(str(q.min_charge)))
            carrier = q.carrier
            cached = credit_cache.get(carrier.pk)
            if cached is None:
                cached = _credit(carrier)
                credit_cache[carrier.pk] = cached
            score, grade = cached
            ch_key = (carrier.name, q.channel_original or q.channel, q.mode)
            item = {
                "carrier": carrier.name, "channel": q.channel_original or q.channel,
                "mode": MODES.get(q.mode, q.mode), "tax": qtax or "未标注",
                "transit": (f"{q.transit_min}-{q.transit_max}天"
                            if q.transit_max is not None
                            else (f"{q.transit_min}天起"
                                  if q.transit_min is not None else "未知")),
                "price": price, "freight": freight, "grade": grade, "score": score,
            }
            old = best_by_channel.get(ch_key)
            if old is None or item["freight"] < old["freight"]:
                best_by_channel[ch_key] = item
        picked = list(best_by_channel.values())
        if not picked:
            hint = ""
            if slowest is not None:
                hint = (f";已知最快的是 {slowest.carrier.name} "
                        f"{slowest.transit_min}-{slowest.transit_max}天,超 {days} 天要求")
            if unknown:
                hint += f";另有 {unknown} 条渠道时效未标注,未计入"
            raise CommandError(
                f"没有渠道同时满足 时效≤{days}天/税制={tax or '不限'}{hint}")
        picked.sort(key=lambda x: (x["freight"], x["score"] * -1))
        self.stdout.write(self.style.SUCCESS(
            f"\n{ctry} {weight:g}KG 时效≤{days or '不限'}天 税制={tax or '不限'} "
            f"方式={MODES.get(mode, '全部')} 品类={product or '全部'} "
            f"目标仓={','.join(whs) or '不限'}{wh_note}"))
        self.stdout.write(f"{'#':<3}{'物流商':<10}{'渠道':<34}{'方式':<5}{'税制':<10}"
                          f"{'时效':<10}{'元/KG':>8}{'预估运费':>10}{'信用':>5}")
        for i, r in enumerate(picked[:max(1, top)], 1):
            self.stdout.write(
                f"{i:<3}{r['carrier'][:9]:<10}{r['channel'][:33]:<34}{r['mode']:<5}"
                f"{r['tax']:<10}{r['transit']:<10}{float(r['price']):>8.2f}"
                f"{float(r['freight']):>10.2f}{r['grade']:>5}")
        best = picked[0]
        self.stdout.write(self.style.SUCCESS(
            f"建议:{best['carrier']} · {best['channel']}({best['tax']},{best['transit']}),"
            f"约 {float(best['freight']):.2f} 元/{weight:g}KG"
            f"{';目标仓 ' + ','.join(whs) if whs else ''};下单前再核报关行与最新报价。"))
        self.stdout.write("提示:价格不含偏远/超材积/单票最低计费;实际以下单当日报价为准。")
        return picked

    def handle(self, *args, country: str, weight: float, days: int, mode: str,
               product: str, tax: str, top: int, warehouse: str,
               interactive: bool, **opts):
        if interactive or not (country and weight):
            import sys
            if not interactive and not sys.stdin.isatty():
                raise CommandError("非交互环境请给全参数: --country --weight [--days …]")
            args = {"country": country, "weight": weight, "days": days,
                    "mode": mode, "product": product, "tax": tax,
                    "warehouse": warehouse, "top": top}
            while True:
                try:
                    if not self._interactive(args):
                        break
                    args = {"country": "", "weight": 0, "days": 0, "mode": "",
                            "product": "", "tax": "", "warehouse": "", "top": top}
                except CommandError as e:
                    self.stdout.write(self.style.ERROR(f"  {e}"))
        else:
            self._run(country=country, weight=weight, days=days, mode=mode,
                      product=product, tax=tax, warehouse=warehouse, top=top)
