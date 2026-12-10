"""把货代平台实际运费回填到领星发货单「实际费用」。

数据源:货代运单列表的 sell_charge_amount / actual_weight / chargeable_weight。
领星 updateListLogistics 新版是覆盖式更新 —— 必须同时回传现有预估费用,
否则预估栏会被清空。默认 dry-run;写库要 --write + --confirm 原样单号。
"""
import re

from django.core.management.base import BaseCommand, CommandError

from jiansu_logistics.audit.models import log_action
from jiansu_logistics.forwarders import portal
from jiansu_logistics.forwarders.session import call as fw_call
from jiansu_logistics.forwarders.sites import site_for_provider, unknown_site_hint
from jiansu_logistics.lingxing import client, sp_ops
from jiansu_logistics.lingxing.management.commands.estimate_fees import DETAIL_PATH

UPDATE_PATH = "/erp/sc/routing/storage/shipment/updateListLogistics"
FEE_TYPE_PATH = "/erp/sc/routing/fba/shipment/getHeadLogisticsFeeTypes"


def _money(v: float) -> str:
    return f"{v:.2f}"


def _fee_type_ids() -> dict[str, str]:
    """领星「其他费」类型:名称 → fee_type_id。拿不到就全部落「其他费用(0)」。"""
    data, err = client.call(FEE_TYPE_PATH, {})
    if err:
        return {}
    out = {}
    for row in data or []:
        name = (row.get("name") or "").strip()
        if name:
            out[name] = str(row.get("fee_type_id") or "0")
    return out


# 货代常见叫法 → 领星费用类型名(包含匹配仍优先,这里只补同义词)
FEE_ALIASES = {
    "报关费": "清关费用",
    "清关费": "清关费用",
    "ENS": "欧盟ICS2ENS费",
    "ICS2": "欧盟ICS2ENS费",
    "查验收货": "查验仓储费",
    "仓储费": "查验仓储费",
    "提货费": "货拉拉费用",
    "柜费": "装柜费",
    "附加": "附加费",
    "买单": "买单费用",
}


def _classify(lines: list[dict], type_ids: dict[str, str]):
    """按 charge_type 分三类:运费 / 税金 / 其他费(映射领星 fee_type_id)。

    找不到对应类型的 → 落「其他费用(fee_type_id=0)」,原始叫法进 unmatched 备注。
    """
    logistics = tax = 0.0
    others: dict[str, float] = {}
    unmatched: list[tuple[str, float]] = []
    currency = "CNY"
    for ln in lines:
        currency = ln.get("currency") or currency
        name = re.sub(r"\s*[\(（].*?[\)）]\s*", "", ln["type"]).strip()
        amount = float(ln["amount"])
        if "运费" in name or "运输费" in name:
            logistics += amount
            continue
        if "税" in name:
            tax += amount
            continue
        fid = ""
        for type_name, tid in type_ids.items():
            if type_name and (type_name in name or name in type_name):
                fid = tid
                break
        if not fid:
            for alias, target in FEE_ALIASES.items():
                if alias.lower() in name.lower():
                    fid = type_ids.get(target, "")
                    break
        if not fid:
            fid = "0"
            unmatched.append((name, amount))
        others[fid] = others.get(fid, 0.0) + amount
    return logistics, tax, others, currency, unmatched


class Command(BaseCommand):
    help = "按货代平台账单回填领星发货单实际费用(默认 dry-run)"

    def add_arguments(self, parser):
        parser.add_argument("--sn", default="", help="领星发货单号 SP…,逗号分隔")
        parser.add_argument("--plan", default="", help="批次号 RP…(取计划关联的发货单)")
        parser.add_argument("--write", action="store_true", help="写入领星实际费用")
        parser.add_argument("--confirm", default="", help="写库时把目标单号原样列全")

    def handle(self, *args, sn: str, plan: str, write: bool, confirm: str, **opts):
        sns = [s.strip() for s in sn.replace("，", ",").split(",") if s.strip()]
        if plan:
            linked, err = sp_ops.plan_shipment_sns(plan)
            if err:
                raise CommandError(f"查 {plan} 关联发货单失败: {err}")
            if not linked:
                raise CommandError(f"{plan} 没有关联发货单")
            sns.extend(s for s in linked if s not in sns)
        if not sns:
            raise CommandError("给 --sn 或 --plan")

        rows = []
        for s in sns:
            try:
                rows.append(self._collect(s))
            except CommandError:
                raise
            except (portal.SessionExpired, RuntimeError) as e:
                raise CommandError(f"{s} 查货代失败: {e}")

        for r in rows:
            self.stdout.write(
                f"{r['sn']} {r['site']} 运单 {','.join(r['ways'])} "
                f"计费重 {r['charge']:.2f}kg 实重 {r['weight']:.2f}kg "
                f"费用 {r['fee']:.2f} {r['currency']} "
                f"[运费 {r['logistics_fee']:.2f} 税金 {r['tax_fee']:.2f}"
                + (f" 其他 {';'.join(r['other_desc'])}" if r["other_desc"] else "")
                + f"] (预估 {r['estimate_fee'] or '-'})")
        if not write:
            self.stdout.write(self.style.WARNING(
                "dry-run。写入加 --write --confirm " + ",".join(r["sn"] for r in rows)))
            return

        exp = {x.strip() for x in confirm.replace("，", ",").split(",") if x.strip()}
        if exp != {r["sn"] for r in rows}:
            raise CommandError("--confirm 必须与目标单号完全一致: "
                               + ",".join(r["sn"] for r in rows))

        for r in rows:
            self._write(r)
            log_action("sp.actual_fee", target=r["sn"],
                       detail=f"{r['site']} 运单 {','.join(r['ways'])} "
                              f"运费 {r['logistics_fee']:.2f} "
                              f"税金 {r['tax_fee']:.2f} "
                              f"其他 {';'.join(r['other_desc']) or '-'} "
                              f"合计 {r['fee']:.2f} {r['currency']}",
                       after={"fee": r["fee"], "logistics": r["logistics_fee"],
                              "tax": r["tax_fee"], "others": r["other_desc"],
                              "chargeable": r["charge"],
                              "weight": r["weight"]}, actor="cli")
        self.stdout.write(self.style.SUCCESS(f"已回填 {len(rows)} 单实际费用"))

    def _collect(self, sn: str) -> dict:
        detail, err = client.call(DETAIL_PATH, {"shipment_sn": sn})
        if err:
            raise CommandError(f"{sn} 读发货单失败: {err}")
        provider = (detail or {}).get("logistics_provider_name") or ""
        site = site_for_provider(provider)
        if not site:
            raise CommandError(unknown_site_hint(provider))
        fbas = []
        for b in (detail or {}).get("box_list") or []:
            for sku in b.get("box_skus") or []:
                fba = sku.get("shipment_id")
                if fba and fba not in fbas:
                    fbas.append(fba)
        if not fbas:
            raise CommandError(f"{sn} 发货单里没有 FBA 货件号")

        ways, fee, charge, weight = [], 0.0, 0.0, 0.0
        lines: list[dict] = []
        for fba in fbas:
            rows = fw_call(site, lambda fba=fba: portal.find_by_fba(site, fba))
            rows = [r for r in rows or [] if "已取消" not in (r.get("最新轨迹") or "")]
            if not rows:
                raise CommandError(f"{sn} {site} 查不到 {fba} 的运单")
            if len(rows) > 1:
                raise CommandError(
                    f"{sn} {fba} 对应 {len(rows)} 个未取消运单"
                    f"({','.join(r['运单号'] for r in rows)}),人工核对")
            r = rows[0]
            if not r.get("运费"):
                raise CommandError(f"{sn} 运单 {r['运单号']} 没出运费(未出账?)")
            ways.append(r["运单号"])
            fee += float(r["运费"] or 0)
            charge += float(r.get("计费重") or 0)
            weight += float(r.get("实重") or 0)
            fl = fw_call(site, lambda way=r["运单号"], rid=r.get("_id"):
                         portal.fee_lines(site, way, row_id=rid))
            if fl:
                lines.extend(fl)
            else:  # 详情没费用表:退回列表总运费,只算运费
                lines.append({"type": "运费", "amount": float(r["运费"] or 0),
                              "currency": "CNY"})
        if fee <= 0:
            raise CommandError(f"{sn} 货代运费为 0,不写")
        total_lines = sum(float(x["amount"]) for x in lines)
        if abs(total_lines - fee) > 0.05:
            raise CommandError(
                f"{sn} 费用分行合计 {total_lines:.2f} ≠ 平台总运费 {fee:.2f}"
                "(分行可能不全,拒绝乱分摊): " + "; ".join(
                    f"{x['type']}={x['amount']:.2f}" for x in lines))
        logistics_fee, tax_fee, others, currency, unmatched = _classify(
            lines, _fee_type_ids())
        other_desc = [f"{k}={v:.2f}" for k, v in others.items()]
        remark = "实际费用(货代分行:" + "; ".join(
            f"{x['type']}={x['amount']:.2f}" for x in lines) + ")"
        if unmatched:
            remark += "; 未匹配领星类型→其他费用: " + "; ".join(
                f"{n}={v:.2f}" for n, v in unmatched)

        head = (detail or {}).get("head_logistics_list") or {}
        est = head.get("estimate_expenses_list") or {}
        track = [{
            "tracking_no": t.get("tracking_no") or "",
            "transport_type": t.get("transport_type") or "",
            "order_type_code": t.get("order_type_code") or "",
            "shippers": t.get("shippers") or "",
            "remark": t.get("remark") or "",
        } for t in head.get("track_list") or []]
        volume = ((detail or {}).get("box_total") or {}).get("total_box_volume") or ""
        price = logistics_fee / charge if charge else 0.0
        return {
            "sn": sn, "site": site, "ways": ways,
            "fee": fee, "charge": charge, "weight": weight,
            "currency": currency, "volume": str(volume),
            "logistics_fee": logistics_fee, "tax_fee": tax_fee,
            "other_desc": other_desc,
            "estimate_fee": est.get("logistics_fee") or "",
            "tracking": track,
            "estimate": {
                "chargeable_weight": est.get("chargeable_weight") or "",
                "price": est.get("price") or "",
                "price_currency": est.get("price_currency") or "CNY",
                "logistics_fee": est.get("logistics_fee") or "",
                "logistics_fee_currency": est.get("logistics_fee_currency") or "CNY",
                "remark": est.get("remark") or "",
                "other_fee_arr": [],
            },
            "actual": {
                "tax_fee": _money(tax_fee), "tax_fee_currency": currency,
                "weight": _money(weight), "volume": str(volume),
                "price": _money(price), "price_currency": currency,
                "logistics_fee": _money(logistics_fee),
                "logistics_fee_currency": currency,
                "remark": remark,
                "other_fee_arr": [
                    {"fee_type_id": fid, "other_amount": _money(amt),
                     "other_currency": currency}
                    for fid, amt in others.items()],
            },
        }

    def _write(self, r: dict) -> None:
        body = {"order_sn": r["sn"], "logistics_list_type": 1,
                "head_logistics_list": {
                    "tracking_list": r["tracking"],
                    "estimate_expenses_list": r["estimate"],
                    "actual_expenses_list": r["actual"],
                }}
        data, err = client.call(UPDATE_PATH, {"data": [body]})
        if err:
            raise CommandError(f"{r['sn']} 写入失败: {err}")
        detail, err = client.call(DETAIL_PATH, {"shipment_sn": r["sn"]})
        if err:
            raise CommandError(f"{r['sn']} 回读失败: {err}")
        head = (detail or {}).get("head_logistics_list") or {}
        actual = head.get("actual_expenses_list") or {}
        got = actual.get("logistics_fee")
        if _money(float(got or 0)) != _money(r["logistics_fee"]):
            raise CommandError(
                f"{r['sn']} 实际运费回读不一致: {got} != {r['logistics_fee']:.2f}")
        got_tax = actual.get("tax_fee")
        if _money(float(got_tax or 0)) != _money(r["tax_fee"]):
            raise CommandError(
                f"{r['sn']} 实际税金回读不一致: {got_tax} != {r['tax_fee']:.2f}")
        est_got = (head.get("estimate_expenses_list") or {}).get("logistics_fee")
        if r["estimate"]["logistics_fee"] and est_got != r["estimate"]["logistics_fee"]:
            raise CommandError(
                f"{r['sn']} 预估费用被覆盖: {est_got} != {r['estimate']['logistics_fee']}")
        self.stdout.write(self.style.SUCCESS(f"{r['sn']} 实际费用已写 {r['fee']:.2f}"))
