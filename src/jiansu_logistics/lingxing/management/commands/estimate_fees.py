"""预估头程运费:按 STA 实际箱重算计费重,单价取领星渠道分档价。

只写预估栏,不发货、不碰库存。默认 dry-run;写库必须 --write + --confirm。
计费重 = 逐箱 max(毛重, 长宽高/6000);欧克箱重不足 12kg(英国 10kg)按底价计。
"""
import json
import os
import re
from decimal import Decimal, ROUND_HALF_UP

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.lingxing import client
from jiansu_logistics.lingxing.models import Channel, Seller

DETAIL_PATH = "/erp/sc/routing/storage/shipment/getInboundShipmentListMwsDetail"
UPDATE_PATH = "/erp/sc/routing/storage/shipment/updateListLogistics"
BOXES_PATH = "/amzStaServer/openapi/inbound-shipment/listShipmentBoxes"
VOLUME_DIVISOR = 6000.0


def parse_box_count(box: dict) -> int:
    """box_range '1-3' = 3 箱; '4' = 1 箱; 没范围时退回 box_num。"""
    rng = str(box.get("box_range") or "").strip()
    m = re.match(r"^(\d+)\s*-\s*(\d+)$", rng)
    if m:
        return max(1, int(m.group(2)) - int(m.group(1)) + 1)
    try:
        return max(1, int(box.get("box_num") or 1))
    except (TypeError, ValueError):
        return 1


def _box(weight, length, width, height) -> dict | None:
    try:
        weight = float(weight or 0)
        length = float(length or 0)
        width = float(width or 0)
        height = float(height or 0)
    except (TypeError, ValueError):
        return None
    if weight <= 0 and not (length and width and height):
        return None
    return {"weight": weight, "length": length, "width": width, "height": height}


def boxes_from_detail(detail: dict) -> list[dict]:
    """发货单详情自带的箱(已录入尺寸重量时最省一次 API)。"""
    out = []
    for b in detail.get("box_list") or []:
        box = _box(b.get("cg_box_weight"), b.get("cg_box_length"),
                   b.get("cg_box_width"), b.get("cg_box_height"))
        if box:
            out.extend([box] * parse_box_count(b))
    return out


def fba_ids_from_detail(detail: dict) -> list[str]:
    ids = []
    for b in detail.get("box_list") or []:
        for sku in b.get("box_skus") or []:
            sid = sku.get("shipment_id")
            if sid and sid not in ids:
                ids.append(sid)
    return ids


def seller_name_from_detail(detail: dict) -> str:
    for b in detail.get("box_list") or []:
        for sku in b.get("box_skus") or []:
            name = sku.get("seller_name")
            if name:
                return name
    return ""


def boxes_from_sta(sid: int, fba: str) -> tuple[list[dict], str | None]:
    data, err = client.call(BOXES_PATH, {"sid": sid, "shipmentConfirmationId": fba})
    if err:
        return [], f"{fba}: {err}"
    out = []
    for sh in (data or {}).get("shipmentList") or []:
        for b in sh.get("shipmentPackingList") or []:
            box = _box(b.get("weight"), b.get("length"), b.get("width"), b.get("height"))
            if box:
                out.append(box)
    return out, None


def chargeable_kg(boxes: list[dict], min_box: float = 0.0) -> float:
    total = 0.0
    for b in boxes:
        vol = b["length"] * b["width"] * b["height"] / VOLUME_DIVISOR
        b["chargeable"] = max(b["weight"], vol, min_box)
        total += b["chargeable"]
    return round(total, 2)


def pick_rate(freight: list[dict], country: str, kg: float) -> float | None:
    """国家内取 kg 所在档;跳过 price=0 的占位档。"""
    rows, wild = [], []
    for f in freight or []:
        code = str(f.get("country_code") or "").upper()
        if code and code != (country or "").upper():
            continue
        try:
            start = float(f.get("billing_weight_start"))
            price = float(f.get("billing_price"))
        except (TypeError, ValueError):
            continue
        if price > 0:
            (rows if code else wild).append((start, price))
    if not rows:
        rows = wild  # 无国家码的占位行只作兜底,不跟具体国家的档混用
    if not rows:
        return None
    rows.sort()
    eligible = [r for r in rows if r[0] <= kg]
    return eligible[-1][1] if eligible else rows[0][1]


# 最低计费重配置:货代 → {国家码: kg, "*": 默认kg}。"*" 缺省 0 = 不套底重。
# 实测口径:欧克欧洲 12kg、英国 10kg;百易按实重+超轻费,不套。其他家待货代确认。
MIN_BOX_DEFAULT = {
    "欧克": {"*": 12.0, "GB": 10.0},
}
MIN_BOX_ENV = "ESTIMATE_MIN_BOX_JSON"


def min_box_rules() -> dict:
    """默认配置 + `ESTIMATE_MIN_BOX_JSON` 覆盖(如 {"欧克":{"GB":10},"百易":{"*":5}})。"""
    rules = {k: dict(v) for k, v in MIN_BOX_DEFAULT.items()}
    raw = os.environ.get(MIN_BOX_ENV, "").strip()
    if not raw:
        return rules
    try:
        extra = json.loads(raw)
    except (ValueError, TypeError):
        return rules  # 配置坏不猜,按默认
    for name, cfg in (extra or {}).items():
        if isinstance(cfg, dict):
            rules.setdefault(name, {}).update({
                str(k).upper(): float(v) for k, v in cfg.items()})
    return rules


def min_box_kg(provider: str, channel: str, country: str = "") -> float:
    """该货代在该国家的最低计费重。国家优先用明确国家码,其次渠道名里的英国/UK。"""
    ctry = (country or "").upper()
    if not ctry and ("英国" in (channel or "") or "UK" in (channel or "").upper()):
        ctry = "GB"
    for name, cfg in min_box_rules().items():
        if name in (provider or ""):
            val = cfg.get(ctry) if ctry else None
            if val is None:
                val = cfg.get("*", 0.0)
            return float(val or 0.0)
    return 0.0


def seller_country(name: str) -> tuple[str, str | None]:
    """发货店铺名 → 国家码,只认本地 Seller 档案;查不到/不唯一报错,不从店名猜。"""
    from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS
    sellers = list(Seller.objects.filter(name=name))
    if not sellers:
        return "", f"本地店铺表没有「{name}」,先 sync_master --only sellers"
    codes = set()
    for s in sellers:
        c = (s.country or "").strip()
        code = COUNTRY_TOKENS.get(c) or (c.upper() if re.fullmatch(r"[A-Za-z]{2}", c) else "")
        if code:
            codes.add(code)
    if len(codes) == 1:
        return codes.pop(), None
    return "", f"店铺「{name}」国家不唯一/无法识别: {sorted(codes) or '空'} —— 补 Seller 档案"


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Command(BaseCommand):
    help = "预估头程运费(只写预估栏,不发货);默认 dry-run"

    def add_arguments(self, parser):
        parser.add_argument("--sn", action="append", required=True,
                            help="发货单号 SP…,可重复或逗号分隔")
        parser.add_argument("--rate", action="append", default=[],
                            help="手动覆盖单价 SP…=21(元/kg),可重复")
        parser.add_argument("--write", action="store_true", help="写入领星预估栏")
        parser.add_argument("--confirm", default="", help="写库时把目标单号原样列一遍,逗号分隔")

    def handle(self, *args, **opts):
        sns = [x.strip() for part in opts["sn"] for x in part.replace("，", ",").split(",") if x.strip()]
        overrides = {}
        for item in opts["rate"]:
            try:
                sn, price = item.split("=", 1)
                overrides[sn.strip()] = float(price)
            except ValueError:
                raise CommandError(f"--rate 格式应为 SP…=单价: {item}")

        results = []
        for sn in sns:
            row = self._estimate(sn, overrides.get(sn))
            if row:
                results.append(row)

        if not results:
            raise CommandError("没有可预估的单(只处理待发货 status=0)")

        self.stdout.write("")
        for r in results:
            self.stdout.write(
                f"{r['sn']} {r['provider']} {r['weight']:.2f}kg × {r['rate']:.2f} = "
                f"{r['fee']:.2f} (原预估 {r['old'] or '-'})"
            )

        if not opts["write"]:
            self.stdout.write(self.style.WARNING(
                "dry-run。写入加 --write --confirm " + ",".join(r["sn"] for r in results)))
            return

        confirm = {x.strip() for x in opts["confirm"].replace("，", ",").split(",") if x.strip()}
        if confirm != {r["sn"] for r in results}:
            raise CommandError("--confirm 必须与本次目标单号完全一致: " + ",".join(r["sn"] for r in results))

        for r in results:
            self._write(r)

    def _estimate(self, sn: str, rate_override: float | None) -> dict | None:
        detail, err = client.call(DETAIL_PATH, {"shipment_sn": sn})
        if err:
            raise CommandError(f"{sn} 读发货单失败: {err}")
        status = detail.get("status")
        if status != 0:
            self.stdout.write(f"{sn} 状态 {detail.get('status_name')} 非待发货,跳过")
            return None

        boxes = boxes_from_detail(detail)
        if not boxes:
            seller_name = seller_name_from_detail(detail)
            seller = Seller.objects.filter(name=seller_name).only("sid").first()
            if not seller:
                raise CommandError(f"{sn} 找不到店铺 sid: {seller_name or '-'}")
            for fba in fba_ids_from_detail(detail):
                got, err = boxes_from_sta(seller.sid, fba)
                if err:
                    raise CommandError(f"{sn} 查 STA 箱失败: {err}")
                boxes.extend(got)
        if not boxes:
            raise CommandError(f"{sn} 没有箱重数据,先去装箱页录入")

        channel_name = detail.get("logistics_channel_name") or ""
        provider = detail.get("logistics_provider_name") or ""
        country, cerr = seller_country(seller_name_from_detail(detail))
        if cerr:
            raise CommandError(f"{sn} {cerr}")
        weight = chargeable_kg(boxes, min_box_kg(provider, channel_name, country))

        if rate_override is not None:
            rate = rate_override
        else:
            channel = Channel.objects.filter(channel_name=channel_name).only("raw_json", "receive_country_codes").first()
            if not channel:
                raise CommandError(f"{sn} 找不到渠道: {channel_name}")
            rate = pick_rate((channel.raw_json or {}).get("freight"), country, weight)
            if rate is None:
                raise CommandError(f"{sn} 渠道没有 {country} 分档价: {channel_name}")

        hl = detail.get("head_logistics_list") or {}
        old = (hl.get("estimate_expenses_list") or {}).get("logistics_fee")
        return {
            "sn": sn,
            "provider": provider,
            "channel": channel_name,
            "weight": weight,
            "rate": rate,
            "fee": float(money(Decimal(str(rate)) * Decimal(str(weight)))),
            "old": old,
            "actual": hl.get("actual_expenses_list") or {},
            "boxes": len(boxes),
        }

    def _write(self, row: dict):
        body = {"order_sn": row["sn"], "logistics_list_type": 1, "head_logistics_list": {
            "estimate_expenses_list": {
                "price": f"{row['rate']:.2f}", "price_currency": "CNY",
                "logistics_fee": f"{row['fee']:.2f}", "logistics_fee_currency": "CNY",
                "undefined_other_amount": "", "undefined_other_currency": "CNY",
                "remark": "预估(渠道分档价×计费重)",
            },
            "actual_expenses_list": row["actual"],
        }}
        data, err = client.call(UPDATE_PATH, {"data": [body]})
        if err:
            raise CommandError(f"{row['sn']} 写入失败: {err}")
        detail, err = client.call(DETAIL_PATH, {"shipment_sn": row["sn"]})
        if err:
            raise CommandError(f"{row['sn']} 回读失败: {err}")
        new = ((detail.get("head_logistics_list") or {}).get("estimate_expenses_list") or {})
        if str(new.get("logistics_fee")) != f"{row['fee']:.2f}":
            raise CommandError(f"{row['sn']} 回读不一致: {new.get('logistics_fee')} != {row['fee']:.2f}")
        self.stdout.write(self.style.SUCCESS(f"{row['sn']} 已写 {row['fee']:.2f}"))
