import json

from django.conf import settings
import os
import time

from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from functools import wraps

from . import client, delivery_ops, packing_ops, placement_ops, sp_ops
from .status import plan_stages
from jiansu_logistics.products.models import Customs

from .models import (
    Channel, InventoryStock, PlanItem, Product, Shipment, ShipmentPlan,
)

PROBES = [
    ("发货计划 plan_list", "/erp/sc/data/fba_report/shipmentPlanLists",
     {"offset": 0, "length": 1, "search_field_time": "gmt_create"}),
    ("渠道 channels", "/erp/sc/data/local_inventory/channelList", {"offset": 0, "length": 1}),
    ("本地产品 productList", "/erp/sc/routing/data/local_inventory/productList",
     {"offset": 0, "length": 1}),
    ("本地库存 inventoryDetails", "/erp/sc/routing/data/local_inventory/inventoryDetails",
     {"offset": 0, "length": 1}),
]


def _json_body(request):
    """解析 JSON 请求体;坏请求返回 (None, 400 响应)。"""
    try:
        return json.loads(request.body or b"{}"), None
    except json.JSONDecodeError:
        return None, JsonResponse({"ok": False, "error": "请求体不是 JSON"}, status=400)


def _audit(request, action: str, target: str = "", detail: str = "",
           before: dict | None = None, after: dict | None = None) -> None:
    """页面写操作统一落 AuditLog;审计失败不影响业务。"""
    try:
        from jiansu_logistics.audit.models import log_action
        log_action(action, target=str(target or ""), detail=str(detail or ""),
                   before=before, after=after,
                   actor=request.user.get_username())
    except Exception as e:  # noqa: BLE001 —— 审计失败不影响业务,但要留痕
        import sys
        print(f"[audit] 写审计失败: {e.__class__.__name__}: {e}", file=sys.stderr)


from jiansu_logistics.roles import can_write as _can_write  # noqa: E402
from jiansu_logistics.roles import is_admin as _is_admin


def staff_write_required(view):
    """staff 且非只读角色才放行写接口;viewer 一律 403。"""

    @staff_member_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not _can_write(request.user):
            return JsonResponse({"ok": False, "error": "只读账号无写权限"}, status=403)
        return view(request, *args, **kwargs)

    return wrapper


def admin_required(view):
    """管理面(操作审计):仅超管/管理员组。"""

    @staff_member_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("只有管理员能看操作审计")
        return view(request, *args, **kwargs)

    return wrapper


def _masked_app_id() -> str:
    ai = os.environ.get("LINGXING_APP_ID", "")
    return ai[:6] + "…" + ai[-4:] if len(ai) > 12 else (ai or "(没配)")


@staff_member_required
def progress(request):
    """物流进度看板:待生成(计划行未建货件) / 待配货(-1) / 待发货(0)。已发货不出现。

    待生成默认只看近 14 天创建的计划(老计划多半已作废);days=0 看全部。
    """
    from datetime import timedelta

    from django.db.models import Q
    from django.utils import timezone

    try:
        days = int(request.GET.get("days", "14"))
    except ValueError:
        days = 14
    to_generate = PlanItem.objects.filter(
        sta_inbound_plan_id="", is_relate_mws=False, is_relate_list=False,
    ).select_related("plan")
    if days > 0:
        # 创建时间缺失的旧行保守保留,别因为过滤看不见
        to_generate = to_generate.filter(
            Q(plan__lingxing_created_at__gte=timezone.now() - timedelta(days=days))
            | Q(plan__lingxing_created_at__isnull=True))
    to_generate = to_generate.order_by("shipment_date", "plan__seq")
    to_pick = Shipment.objects.filter(status=-1, is_delete=False).order_by("lingxing_created_at")
    to_ship = Shipment.objects.filter(status=0, is_delete=False).order_by("lingxing_created_at")
    last_sync = Shipment.objects.order_by("-synced_at").values_list("synced_at", flat=True).first()
    return render(request, "lingxing/progress.html", {
        "to_generate": to_generate[:500],
        "to_pick": to_pick[:500],
        "to_ship": to_ship[:500],
        "n_generate": to_generate.count(),
        "n_pick": to_pick.count(),
        "n_ship": to_ship.count(),
        "last_sync": last_sync, "days": days,
    })


NATION_CODE = {"德国": "DE", "法国": "FR", "英国": "GB", "意大利": "IT",
               "西班牙": "ES", "波兰": "PL", "荷兰": "NL", "比利时": "BE",
               "美国": "US", "加拿大": "CA", "日本": "JP"}


def _set_advance_pending(request, plan: str) -> None:
    """报错页给出去处理后,记住计划;保存完成自动接着推进。"""
    request.session["adv_plan"] = plan


def _take_advance_pending(request, plan: str) -> str:
    """若当前计划有待续推进标记,返回自动续推 URL 并清标记。"""
    if request.session.get("adv_plan") != plan:
        return ""
    request.session.pop("adv_plan", None)
    return f"/lingxing/pipeline/continue/?plan={plan}"


@staff_member_required
def pipeline_continue(request):
    """自动续推中转页:自动 POST 回 pipeline-advance。"""
    plan = (request.GET.get("plan") or "").strip()
    if not plan:
        return redirect("/lingxing/pipeline/")
    return render(request, "lingxing/pipeline_continue.html", {"plan": plan})


@staff_member_required
@require_POST
def pipeline_advance(request):
    """一键自动推进:跑到下一个人工闸/问题为止。"""
    from django.http import HttpResponseRedirect
    plan = (request.POST.get("plan") or "").strip()
    # 手动点按钮 = 新一次推进,清掉自动续推标记
    request.session.pop("adv_plan", None)
    if not plan:
        return HttpResponseRedirect("/lingxing/pipeline/")
    if not _can_write(request.user):
        return render(request, "lingxing/sync_result.html", {
            "out": "只读账号无写权限", "next": "/lingxing/pipeline/"})
    if placement_ops.is_busy(plan):
        return render(request, "lingxing/sync_result.html", {
            "out": "该计划正在刷仓库/重建中,等它结束再自动推进",
            "next": "/lingxing/pipeline/"})
    from .status import plan_stages
    stage = next((r["stage"] for r in plan_stages(50, days=None)
                  if r["plan"] == plan), "")
    from jiansu_logistics.products.invoice_ops import plan_provider as _prov
    if "嘀嗒" in (_prov(plan) or "") and stage in ("待货代下单", "待同步"):
        # 嘀嗒嘀全自动:模板→下单→两种标签→飞书打包群
        out = _run_cmd("pipeline_didadi", plan=plan)
        _audit(request, "pipeline.didadi", plan, detail=out.strip()[-500:])
        if any(k in out for k in ("[CommandError]", "[Exception]", "导入失败")):
            return render(request, "lingxing/sync_result.html",
                          {"out": out, "next": f"/lingxing/invoice/?plan={plan}"})
        from urllib.parse import quote as _quote
        return HttpResponseRedirect(f"/lingxing/invoice/?plan={_quote(plan)}")
    if stage in ("待下单/待同步", "待配货"):
        # 全流程:建单→辅料→分配→实际费→四项闸→发货
        out = _run_cmd("pipeline_sp_auto", plan=plan)
    elif stage == "待追踪/待发货":
        # 先回填追踪,再走全流程发货段
        out = _run_cmd("pipeline_track", plan=plan, write=True, confirm=plan)
        if not any(k in out for k in ("[CommandError]", "[Exception]")):
            out += "\n" + _run_cmd("pipeline_sp_auto", plan=plan)
    else:
        out = _run_cmd("pipeline_run", plan=plan, confirm=plan)
    _audit(request, "pipeline.advance", plan, detail=out.strip()[-500:])
    # 推进报错 = 体检:不甩原始日志,直接给问题清单 + 去对应页面的入口
    blocked = any(k in out for k in (
        "[CommandError]", "[Exception]", "库存不足",
        "未通过", "不一致", "拒绝", "没有箱子",
        "下一步:人工", "人工装箱", "人工分仓", "人工核对", "后下单"))
    if blocked:
        _set_advance_pending(request, plan)
        problems = [c for c in _with_links(plan, _plan_checks(plan))
                    if not c["ok"]]
        return render(request, "lingxing/checkup.html", {
            "plans": _plan_choices(), "plan": plan, "checks": problems,
            "all_ok": False, "advance_out": out})
    # 嘀嗒嘀这类需要看发票/货单的计划:推进成功直接跳到物流发票浏览页
    from jiansu_logistics.products.invoice_ops import plan_provider
    if "嘀嗒" in (plan_provider(plan) or ""):
        from urllib.parse import quote as _quote
        return HttpResponseRedirect(f"/lingxing/invoice/?plan={_quote(plan)}")
    return render(request, "lingxing/sync_result.html",
                  {"out": out, "next": "/lingxing/pipeline/"})


@staff_member_required
def pipeline_page(request):
    online = request.GET.get("online") == "1"
    try:
        days = int(request.GET.get("days", "14"))
    except ValueError:
        days = 14
    days = days if days > 0 else None      # days=0 → 显示全部
    return render(request, "lingxing/pipeline.html", {
        "rows": plan_stages(50, online=online, days=days),
        "online": online, "days": days or 0})


@staff_member_required
def customs_missing(request):
    """运营补报关行:按批次/FBA 列出缺 name_cn/hs_code/price 的 SKU。"""
    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    fba = (request.GET.get("fba") or request.POST.get("fba") or "").strip()
    saved = request.GET.get("saved") == "1"
    plans = _plan_choices()
    fbas = _plan_fba_list(plan)
    if request.method == "POST":
        if not _can_write(request.user):
            return JsonResponse({"ok": False, "error": "只读账号无写权限"}, status=403)
        sku = (request.POST.get("sku") or "").strip()
        country = (request.POST.get("country") or "").strip().upper()
        provider = (request.POST.get("provider") or "manual").strip() or "manual"
        name_cn = (request.POST.get("name_cn") or "").strip()
        hs_code = (request.POST.get("hs_code") or "").strip()
        price = request.POST.get("price") or None
        if not (sku and country and name_cn and hs_code and price):
            return render(request, "lingxing/customs_missing.html", {
                "plan": plan, "fba": fba, "plans": plans, "fbas": fbas,
                "rows": _missing_rows(plan, fba),
                "error": "SKU/国家/中文品名/海关编码/申报价必填",
            })
        from decimal import Decimal, InvalidOperation
        try:
            price = Decimal(str(price))
        except InvalidOperation:
            return render(request, "lingxing/customs_missing.html", {
                "plan": plan, "fba": fba, "plans": plans, "fbas": fbas,
                "rows": _missing_rows(plan, fba),
                "error": "申报价必须是数字",
            })
        Customs.objects.update_or_create(
            src_file="manual:web", sku=sku, provider=provider, country=country,
            defaults={"name_cn": name_cn, "hs_code": hs_code,
                      "price": price, "material": request.POST.get("material") or "",
                      "usage": request.POST.get("usage") or "",
                      "brand": request.POST.get("brand") or "",
                      "model": request.POST.get("model") or "",
                      "link": request.POST.get("link") or "",
                      "src": "manual", "checked": "",
                      "raw_json": {"source": "customs_missing_web",
                                   "fba": fba, "plan": plan}})
        _audit(request, "customs.manual", f"{sku}/{country}",
               detail=f"fba={fba} plan={plan} price={price}",
               after={"name_cn": name_cn, "hs_code": hs_code})
        if plan and not _missing_rows(plan, fba):
            # 补全完成 → 直接去物流发票人工审核
            from urllib.parse import quote as _quote
            return redirect(f"/lingxing/invoice/?plan={_quote(plan)}")
        return redirect(f"{request.path}?plan={plan}&fba={fba}&saved=1")
    return render(request, "lingxing/customs_missing.html", {
        "plan": plan, "fba": fba, "plans": plans, "fbas": fbas,
        "rows": _missing_rows(plan, fba),
        "saved": saved, "error": "",
    })


def _plan_fba_list(plan: str) -> list[str]:
    """计划行里关联的 FBA 号,给报关缺件页的 FBA 下拉用。"""
    out: list[str] = []
    for it in PlanItem.objects.filter(plan__seq=plan):
        for rel in (it.raw_json or {}).get("mws_relate") or []:
            code = rel.get("shipment_mws_sn") or rel.get("shipment_id") or ""
            if code and code not in out:
                out.append(code)
    return out


def _missing_rows(plan: str, fba: str) -> list[dict]:
    from jiansu_logistics.products.declaration import declaration_from_product
    from jiansu_logistics.products.invoice_ops import plan_provider

    prov = plan_provider(plan) if plan else ""
    items = PlanItem.objects.filter(plan__seq=plan) if plan else PlanItem.objects.none()
    seen, rows = set(), []
    for it in items:
        if fba and fba not in str(it.raw_json or ""):
            continue
        if not it.sku or it.sku in seen:
            continue
        seen.add(it.sku)
        country = NATION_CODE.get(it.nation or "", "")
        from jiansu_logistics.products.invoice_ops import norm_provider
        from jiansu_logistics.products.invoice_ops import SRC_RANK

        same = [c for c in Customs.objects.filter(sku=it.sku, country=country)
                if c.checked != "rejected"] if country else []
        exact = [c for c in same
                 if norm_provider(c.provider) == norm_provider(prov)]
        same.sort(key=lambda c: (SRC_RANK.get(c.src, 9), -c.updated_at.timestamp()))
        cus = exact[0] if exact else (same[0] if same else None)
        borrowed = bool(cus and not exact)
        product = Product.objects.filter(sku=it.sku).first()
        dec = declaration_from_product(product)
        # 只做预填:已有报关行(含同国其他货代) > 商品档案 > 商品名
        name = ((cus and cus.name_cn) or dec["name_cn"] or "")
        hs = ((cus and cus.hs_code) or dec["hs_code"] or "")
        price = (cus.price if cus and cus.price is not None else dec["price"])
        note = ""
        if borrowed:
            note = f"沿用同国其他货代备案({cus.provider or '-'}),保存可建本货代行"
        elif not name and it.product_name:
            note = "中文品名按商品名预填,请核对"
        elif dec["name_cn"] or dec["hs_code"] or dec["price"] is not None:
            note = "品名/HS/单价来自商品档案,请核对"
        missing = []
        if not name:
            missing.append("中文品名")
        if not hs:
            missing.append("海关编码")
        if price is None:
            missing.append("申报单价")
        if not cus and not missing:
            missing.append("报关行(预填后保存)")   # 字段齐但还没有备案
        if missing:
            rows.append({"sku": it.sku, "name": it.product_name,
                         "country": country, "nation": it.nation,
                         "cus": cus, "missing": missing,
                         "provider": prov or (cus and cus.provider) or "manual",
                         "prefill": {"name_cn": name or it.product_name or "",
                                     "hs_code": hs, "price": price},
                         "prefill_note": note})
    return rows



def _plan_choices(stages: tuple[str, ...] | None = None, days: int | None = None,
                  exclude_related: bool = False):
    """计划下拉带 meta:seq + 国家 + 渠道 + SKU 数 + 当前阶段(本地判定)。

    stages: 只保留这些内部阶段的计划(None=全部);发送货页用来筛「能建发货单」的。
    days: 只取最近 N 天创建的计划(发货单缓存只留 7 天,老计划阶段不可信)。
    exclude_related: 只剔除「阶段仍是待下单/待同步但已关联发货单」的滞后项;
    待配货/待发货等已建单阶段照常列出(可在发货单页操作/重建)。"""
    from .status import plan_stages
    rows_stage = plan_stages(300, days=days)
    labels = {r["plan"]: r.get("label") or r["stage"] for r in rows_stage}
    stages_of = {r["plan"]: r["stage"] for r in rows_stage}
    related = set()
    if exclude_related:
        related = set(PlanItem.objects.filter(is_relate_list=True)
                      .values_list("plan__seq", flat=True))
    rows = (PlanItem.objects.select_related("plan").order_by("-plan__seq"))
    seen, out = set(), []
    for it in rows:
        seq = it.plan.seq
        if seq in seen:
            continue
        if (exclude_related and seq in related
                and stages_of.get(seq) in ("待下单/待同步",)):
            continue
        if stages is not None and stages_of.get(seq) not in stages:
            continue
        seen.add(seq)
        out.append({"seq": seq, "nation": it.nation or "-",
                    "channel": it.logistics_name or it.method_name or "-",
                    "n_sku": PlanItem.objects.filter(plan__seq=seq).count(),
                    "stage": labels.get(seq, "-")})
    return out


def _packing_defaults(items) -> dict:
    """装箱默认箱规:计划行自带 cg_* 优先,缺的字段回退商品库箱规。"""
    raw = items[0].raw_json if items else {}
    out = {"length": raw.get("cg_box_length") or "",
           "width": raw.get("cg_box_width") or "",
           "height": raw.get("cg_box_height") or "",
           "weight": raw.get("cg_box_weight") or ""}
    if all(out.values()):
        return out
    skus = [it.sku for it in items if it.sku]
    if len(set(skus)) != 1:
        return out  # 混装计划不同 SKU 箱规不同,不拿其中一个冒充默认值
    for p in Product.objects.filter(sku__in=skus).order_by("sku"):
        if p.box_l and p.box_w and p.box_h:
            out["length"] = out["length"] or p.box_l
            out["width"] = out["width"] or p.box_w
            out["height"] = out["height"] or p.box_h
            out["weight"] = out["weight"] or (p.box_weight or "")
            if all(out.values()):
                break
    return out


@staff_member_required
def packing_page(request):
    # 只列还需要装箱的计划:未建 STA(页面可一键建)+ 已建 STA 未装箱;
    # 有装箱数据/已分仓/已建单/已发货的都不出现
    plans = _plan_choices(("待建STA", "待装箱"), days=120)
    plan = (request.GET.get("plan") or "").strip()
    ctx = {"plans": plans, "plan": plan, "error": "", "skus": [],
           "boxes": [], "defaults": {}, "archive": None}
    if plan:
        items = list(PlanItem.objects.filter(plan__seq=plan))
        ctx["defaults"] = _packing_defaults(items)
        link, err = packing_ops.sta_link(plan)
        if err:
            ctx["error"] = err
            ctx["needs_sta"] = "还没建 STA" in err
        else:
            cur, err = packing_ops.capture(link["sid"], link["inbound_plan_id"])
            if err:
                ctx["error"] = err
            else:
                groups = cur["packageGroupings"]
                if len(groups) != 1:
                    ctx["error"] = f"该任务有 {len(groups)} 个包装组,只支持 1 个 —— 人工看"
                else:
                    ctx["skus"] = cur["skus"]
                    ctx["boxes"] = groups[0]["boxes"]
                    try:
                        _v, _e = placement_ops.placement_options(plan)
                        if not _e and any(str(o.get("status")).upper() == "ACCEPTED"
                                          for o in _v.get("options") or []):
                            ctx["lock_reason"] = ("分仓已确认:装箱已并入货件,"
                                                  "领星包装组清空,此页只读展示。改箱需刷仓库重建。")
                    except Exception:
                        pass
                    if not ctx["boxes"] and not ctx.get("lock_reason"):
                        # 领星没箱时按原厂包装预填,运营核对后再保存
                        fboxes, _ferr = packing_ops.factory_boxes(plan)
                        if fboxes:
                            ctx["boxes"] = fboxes
                            ctx["factory_prefill"] = len(fboxes)
        ctx["archive"] = packing_ops.load_archive(plan)
    return render(request, "lingxing/packing.html", ctx)


@staff_write_required
@require_POST
def packing_save_view(request):
    try:
        body = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "请求体不是 JSON"}, status=400)
    plan = str(body.get("plan") or "")
    err = sp_ops.require_confirm(str(body.get("confirm") or ""), {plan})
    if err:
        return JsonResponse({"ok": False, "error": err})
    boxes = body.get("boxes")
    if not isinstance(boxes, list):
        return JsonResponse({"ok": False, "error": "boxes 必须是数组"}, status=400)
    result, err = packing_ops.save_packing(plan, boxes)
    if err:
        return JsonResponse({"ok": False, "error": err})
    _audit(request, "packing.save", plan, f"{len(boxes)} 箱",
           after={"archive": result["archive"], "boxes": len(boxes)})
    return JsonResponse({"ok": True, "archive": result["archive"],
                         "next": _take_advance_pending(request, plan)})


@staff_write_required
@require_POST
def packing_factory_view(request):
    """按原厂包装(计划每箱数量 + 商品库箱规)一键装箱并写领星。"""
    body, bad = _json_body(request)
    if bad:
        return bad
    plan = str(body.get("plan") or "")
    err = sp_ops.require_confirm(str(body.get("confirm") or ""), {plan})
    if err:
        return JsonResponse({"ok": False, "error": err})
    boxes, ferr = packing_ops.factory_boxes(plan)
    if ferr:
        return JsonResponse({"ok": False, "error": ferr})
    result, serr = packing_ops.save_packing(plan, boxes)
    if serr:
        return JsonResponse({"ok": False, "error": serr})
    _audit(request, "packing.factory", plan, f"原厂包装 {len(boxes)} 箱",
           after={"archive": result["archive"]})
    return JsonResponse({"ok": True, "archive": result["archive"],
                         "boxes": len(boxes)})


@staff_member_required
def placement_page(request):
    # 有 FBA 号 = 分仓已完成,不再出现在下拉;只列待分仓/待确认的计划
    plans = _plan_choices(("待分仓", "待分仓确认"), days=30)
    plan = (request.GET.get("plan") or "").strip()
    ctx = {"plans": plans, "plan": plan, "error": "", "options": []}
    if plan:
        view, err = placement_ops.placement_options(plan)
        if err:
            ctx["error"] = err
        else:
            ctx["options"] = view["options"]
    return render(request, "lingxing/placement.html", ctx)


@staff_write_required
@require_POST
def placement_generate_view(request):
    body, bad = _json_body(request)
    if bad:
        return bad
    plan = str(body.get("plan") or "")
    if not plan:
        return JsonResponse({"ok": False, "error": "缺计划号"})
    err = sp_ops.require_confirm(str(body.get("confirm") or ""), {plan})
    if err:
        return JsonResponse({"ok": False, "error": err})
    import time as _time
    t0 = _time.time()
    _, err = placement_ops.generate_placement(plan)
    print(f"[placement.generate] {plan} {_time.time()-t0:.1f}s err={err}", flush=True)
    if err:
        return JsonResponse({"ok": False, "error": err})
    _audit(request, "placement.generate", plan,
           detail=f"{_time.time()-t0:.1f}s")
    return JsonResponse({"ok": True})


@staff_write_required
@require_POST
def placement_confirm_view(request):
    body, bad = _json_body(request)
    if bad:
        return bad
    plan = str(body.get("plan") or "")
    err = sp_ops.require_confirm(str(body.get("confirm") or ""), {plan})
    if err:
        return JsonResponse({"ok": False, "error": err})
    target = str(body.get("target_wh") or "").strip().upper()
    if target:
        view, verr = placement_ops.placement_options(plan)
        if verr:
            return JsonResponse({"ok": False, "error": verr})
        option = next((o for o in (view or {}).get("options") or []
                       if o["id"] == body.get("option_id")), None)
        if not option:
            return JsonResponse({"ok": False, "error": "方案不存在,刷新后重试"})
        whs = {str(s.get("wh") or "").upper() for s in option.get("shipments") or []}
        if whs != {target}:
            return JsonResponse({"ok": False,
                                 "error": f"目标仓 {target} 未覆盖方案全部货件"
                                          f"(实际 {','.join(sorted(whs))}),先刷仓库"})
    import time as _time
    t0 = _time.time()
    print(f"[confirm] plan={plan} option={body.get('option_id')} ships={body.get('shipment_ids')}", flush=True)
    result, err = placement_ops.confirm_placement(
        plan, str(body.get("option_id") or ""), body.get("shipment_ids") or [])
    print(f"[confirm] done {_time.time()-t0:.1f}s err={err}", flush=True)
    if err:
        return JsonResponse({"ok": False, "error": err})
    _audit(request, "placement.confirm", plan,
           detail=f"{body.get('option_id') or ''} {_time.time()-t0:.1f}s",
           after={"shipment_ids": body.get("shipment_ids") or [],
                  "note": result.get("note") or ""})
    from urllib.parse import quote as _quote
    nxt = _take_advance_pending(request, plan)
    if not nxt:
        # 分仓确认后:有报关缺口先去补全,没有就直接进物流发票人工审核
        if _missing_rows(plan, ""):
            nxt = f"/lingxing/customs-missing/?plan={_quote(plan)}"
        else:
            nxt = f"/lingxing/invoice/?plan={_quote(plan)}"
    return JsonResponse({"ok": True, "note": result.get("note") or "",
                         "next": nxt})


@staff_write_required
@require_POST
def placement_rebuild_view(request):
    body, bad = _json_body(request)
    if bad:
        return bad
    plan = str(body.get("plan") or "")
    err = sp_ops.require_confirm(str(body.get("confirm") or ""), {plan})
    if err:
        return JsonResponse({"ok": False, "error": err})
    try:
        rounds = int(body.get("rounds") or 1)
    except (TypeError, ValueError):
        rounds = 1
    result, err = placement_ops.rebuild_placement(
        plan, target_wh=str(body.get("target_wh") or ""), rounds=rounds)
    if err:
        return JsonResponse({"ok": False, "error": err})
    _audit(request, "placement.rebuild", plan,
           detail=f"target={str(body.get('target_wh') or '')} rounds={rounds}",
           after={"inbound_plan_id": result.get("inbound_plan_id"),
                  "rounds_used": result.get("rounds_used"),
                  "note": result.get("note") or ""})
    return JsonResponse({"ok": True, "note": result.get("note") or "",
                         "inbound_plan_id": result.get("inbound_plan_id"),
                         "rounds_used": result.get("rounds_used"),
                         "matched_options": result.get("matched_options") or []})


@staff_member_required
def placement_rebuild_status(request):
    plan = (request.GET.get("plan") or "").strip()
    snap = placement_ops.progress_snapshot(plan)
    snap["busy"] = snap["busy"] or placement_ops.is_busy(plan)
    return JsonResponse(snap)


def _accepted_shipments(plan: str):
    """已确认分仓的 (shipment_id, wh, fba, sid, inbound_plan_id);FBA 取自 STA 详情。"""
    from . import sta_ops as _sta
    view, err = placement_ops.placement_options(plan)
    if err:
        return None, err
    opts = [o for o in (view or {}).get("options") or []
            if str(o.get("status")).upper() == "ACCEPTED"]
    if not opts:
        return None, "分仓还没确认"
    sid = view["sid"]
    detail, derr = _sta.fetch_detail(sid, view["inbound_plan_id"])
    if derr:
        return None, derr
    fba_by_shid = {x.get("shipmentId"): x.get("shipmentConfirmationId")
                   for x in (detail or {}).get("shipmentList") or []}
    out = []
    for sh in opts[0].get("shipments") or []:
        out.append({"shipment_id": sh["shipment_id"], "wh": sh.get("wh") or "",
                    "fba": fba_by_shid.get(sh["shipment_id"]) or "",
                    "sid": sid, "inbound_plan_id": view["inbound_plan_id"]})
    return out, None


HEAVY_CMDS = {"sync_master", "sync_shipments", "sp_create", "products_link",
              "products_detail", "customs_scan", "customs_attach",
              "customs_relabel", "data_audit", "pipeline_anomalies",
              "plan_batches", "feishu_send_labels", "pipeline_labels",
              "pipeline_run", "track_auto", "pipeline_track", "sp_prepare",
              "pipeline_sp_auto"}
from .joblock import HEAVY as _HEAVY_LOCK


def _run_cmd(name: str, **kwargs) -> str:
    """在请求线程里跑 management command,返回文本输出(用于把 CLI 能力接到页面)。"""
    import io as _io
    from django.core.management import call_command
    from django.core.management.base import CommandError
    buf = _io.StringIO()
    held = False
    if name in HEAVY_CMDS:
        # 页面操作等一会儿锁:后台每 30 秒的计划同步只占锁 1-2 秒,不该让用户直接吃 [忙]
        held = _HEAVY_LOCK.acquire(timeout=20)
        if not held:
            return "[忙] 另一个重任务正在跑超过 20 秒(sync/建单/商品/报关/审计),稍后再试"
    try:
        call_command(name, stdout=buf, stderr=buf, **kwargs)
    except CommandError as e:
        buf.write(f"\n[CommandError] {e}")
    except Exception as e:  # noqa: BLE001 —— 页面要显示原因而不是 500
        buf.write(f"\n[Exception] {e.__class__.__name__}: {e}")
    finally:
        if held:
            _HEAVY_LOCK.release()
    return buf.getvalue()


@staff_member_required
def sp_page(request):
    """第⑨步 发货单:prepare → precheck → create → send。"""
    import json as _json
    from pathlib import Path as _P
    from . import sp_ops

    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    action = (request.POST.get("action") or "").strip()
    out, err = "", ""
    sn_input = (request.GET.get("shipment_nos")
                or request.POST.get("shipment_nos") or "")
    spec_path = _P(settings.BASE_DIR) / "data" / "sp_specs" / f"{plan}.json" if plan else None
    spec = None
    if spec_path and spec_path.exists():
        try:
            spec = _json.loads(spec_path.read_text(encoding="utf-8"))
        except ValueError:
            spec = None

    # 打开页面自动带出本计划 status=0 发货单号,不再手打
    if plan and not sn_input and request.method == "GET":
        import re as _re
        from .management.commands.ship_auto import sns_for_fbas
        fbas = set()
        for it in PlanItem.objects.filter(plan__seq=plan):
            fbas.update(_re.findall(r"FBA[0-9A-Z]{9}", str(it.raw_json or "")))
        sn_input = ",".join(sns_for_fbas(sorted(fbas)))

    # send 只要发货单号,不依赖计划;其余动作必须有计划
    if request.method == "POST" and action and action not in ("find", "send") and not plan:
        err = "缺计划号"
    elif request.method == "POST" and action:
        if not _can_write(request.user):
            err = "只读账号无写权限"
        elif action == "prepare":
            out = _run_cmd("sp_prepare", plan=plan)
            if (out.startswith("[忙]") or "[CommandError]" in out
                    or "[Exception]" in out):
                err, out = out, ""
            else:
                try:
                    spec = _json.loads(spec_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    spec = None
                _audit(request, "sp.prepare", plan,
                       detail=f"{len((spec or {}).get('list') or [])} 行")
        elif action == "precheck":
            if not spec:
                err = "先生成发货清单"
            else:
                # 先拉最新库存再查;5 分钟内刚刷过就用快照,避免每次点检查都等接口
                from datetime import timedelta

                from django.db.models import Max
                from django.utils import timezone
                from .models import InventoryStock
                last = InventoryStock.objects.aggregate(m=Max("synced_at"))["m"]
                stale = False
                if not last or timezone.now() - last > timedelta(minutes=5):
                    sync_out = _run_cmd("sync_master", only="inventory")
                    stale = sync_out.startswith("[忙]")
                lacks, notes = sp_ops.stock_audit(
                    spec.get("list") or [], wid=spec.get("sys_wid") or spec.get("wid"))
                out = ("[库存同步被占用,以下基于上次快照]\n" if stale else "") + (
                    "库存检查通过" if not lacks else
                    "缺货行:\n" + "\n".join(
                        f"{'辅料 ' if r.get('kind') == 'aux' else ''}{r.get('sku')} "
                        f"需{r.get('need')} 可用{r.get('available')}"
                        f" 锁定{r.get('locked', 0)} 缺{r.get('gap')}"
                        for r in lacks))
                if lacks:
                    # 缺货直接跳体检页:逐项红/黄+补货指引
                    return redirect(f"/lingxing/checkup/?plan={plan}")
                if notes:
                    out += "\n" + "\n".join(notes)
        elif action == "create":
            try:
                hold = int(request.POST.get("hold_ms") or 0)
            except (TypeError, ValueError):
                hold = 0
            if not spec or not spec_path.exists():
                err = "先生成发货清单"
            elif hold < 4000:
                err = "确认未完成:点按钮后等满 4 秒再执行"
            else:
                rows = spec.get("list") or []
                fbas = sorted({r["shipment_id"] for r in rows if r.get("shipment_id")})
                out = _run_cmd("sp_create", spec=str(spec_path),
                               confirm=",".join(fbas))
                if "库存不足" in out:
                    # 缺货不留在建单页,直接跳体检看缺口和补货指引
                    return redirect(f"/lingxing/checkup/?plan={plan}")
                if (out.startswith("[忙]") or "[CommandError]" in out
                        or "[Exception]" in out):
                    err, out = out, ""
                else:
                    _audit(request, "sp.create", plan,
                           detail=f"{len(rows)} 行", after={"output": out[-300:]})
        elif action == "find":
            flag = (request.POST.get("flag") or "").strip()
            if not flag:
                err = "填 request_flag"
            else:
                out = _run_cmd("sp_find", flag=flag)
        elif action == "collect_sns":
            from .management.commands.ship_auto import sns_for_fbas
            import re as _re
            fbas = set()
            for it in PlanItem.objects.filter(plan__seq=plan):
                fbas.update(_re.findall(r"FBA[0-9A-Z]{9}", str(it.raw_json or "")))
            sns = sns_for_fbas(sorted(fbas))
            if not sns:
                err = "本地没有 status=0 的待发货单"
            else:
                ready, skipped, rerr = sp_ops.ready_shipment_nos(sns)
                sn_input = ",".join(sns)
                if rerr:
                    err = rerr
                elif not ready:
                    err = ("没有可发货的单:" + ";".join(skipped)) if skipped else "没有可发货的单"
                else:
                    out = (f"可发 {len(ready)} 张:{','.join(ready)}"
                           + ("\n" + "\n".join(skipped) if skipped else ""))
        elif action == "send":
            sns = [x.strip() for x in (request.POST.get("shipment_nos") or "").split(",") if x.strip()]
            try:
                hold = int(request.POST.get("hold_ms") or 0)
            except (TypeError, ValueError):
                hold = 0
            if not sns:
                err = "没有发货单号(先带出单号)"
            elif hold < 4000:
                err = "确认未完成:点按钮后等满 4 秒再执行"
            else:
                ready, skipped, rerr = sp_ops.ready_shipment_nos(sns)
                if rerr:
                    err = rerr
                elif not ready:
                    out = "没有可发货的单(status=0):" + "\n".join(skipped)
                else:
                    data, serr = sp_ops.send_goods(ready)
                    if serr:
                        err = f"发货失败: {serr}"
                    else:
                        state, still = sp_ops.verify_shipped(ready)
                        out = (f"发货提交完成 {','.join(ready)};"
                               f"回读状态 {state}"
                               + (f"\n仍未变成已发货: {','.join(still)}(可能延迟,稍后核对)"
                                  if still else "")
                               + ("\n" + "\n".join(skipped) if skipped else ""))
                        _audit(request, "sp.send", ",".join(ready),
                               detail=f"长按确认 {hold}ms",
                               after={"output": out[-300:], "sns": ready,
                                      "state": state, "pending": still,
                                      "skipped": skipped})

    return render(request, "lingxing/sp.html", {
        # 下拉只列「还没建发货单、可生成」的计划;已建单的从进度页「去发货」进来
        "plans": _plan_choices(("待下单/待同步", "待配货", "待追踪/待发货"),
                               days=14, exclude_related=True),
        "plan": plan, "spec": spec,
        "sn_input": sn_input, "out": out, "error": err})


_FW_LOCK = __import__("threading").Lock()


@staff_member_required
def fw_page(request):
    """货代单票操作:登录 / 查询 / 标签 / 取消 / 上传导入。

    浏览器自动化(Portal/Playwright)不能并发:进程内单飞锁;抢不到直接提示。"""
    from jiansu_logistics.forwarders.sites import FORWARDERS
    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    action = (request.POST.get("action") or "").strip()
    site = (request.POST.get("site") or "").strip() or None
    out, err = "", ""
    fbas = []
    if plan:
        ships, _serr = _accepted_shipments(plan)
        fbas = [{"fba": x["fba"], "wh": x["wh"]} for x in (ships or []) if x["fba"]]

    if request.method == "POST" and action:
        if not _can_write(request.user):
            err = "只读账号无写权限"
        elif not _FW_LOCK.acquire(blocking=False):
            err = "已有货代操作在跑(浏览器自动化不能并发),等它完成再试"
        else:
            try:
                out, err = _fw_action(action, site, plan, request)
                if not err and action in ("import", "cancel", "label"):
                    _audit(request, f"fw.{action}", plan or site or "",
                           detail=f"site={site or ''} "
                                  f"fba={(request.POST.get('fba') or '').strip()} "
                                  f"sn={(request.POST.get('sn') or '').strip()}")
            except Exception as e:  # noqa: BLE001 —— 页面显示原因,不吞成 500
                err = f"{e.__class__.__name__}: {e}"
            finally:
                _FW_LOCK.release()
        if not err and action == "import" and plan:
            nxt = _take_advance_pending(request, plan)
            if nxt:
                return redirect(nxt)

    return render(request, "lingxing/fw.html", {
        "plans": _plan_choices(), "plan": plan, "fbas": fbas,
        "sites": list(FORWARDERS), "out": out, "error": err})


def _fw_action(action: str, site: str | None, plan: str, request) -> tuple[str, str]:
    """执行单个货代动作,返回 (输出, 错误)。调用方已持锁且已验写权限。"""
    if action == "login":
        return _run_cmd("fw_login", **({"site": site} if site else {})), ""
    if action == "query":
        kw = {"fba": (request.POST.get("fba") or "").strip()}
        if site:
            kw["site"] = site
        return _run_cmd("fw_query", **kw), ""
    if action == "label":
        attrs = {"sn": (request.POST.get("sn") or "").strip(), "plan": plan}
        if site:
            attrs["site"] = site
        return _run_cmd("fw_label", **attrs), ""
    if action == "cancel":
        sn = (request.POST.get("sn") or "").strip()
        attrs = {"sn": sn, "confirm": sn}
        if site:
            attrs["site"] = site
        return _run_cmd("fw_cancel", **attrs), ""
    if action == "import":
        f = request.FILES.get("file")
        if not f:
            return "", "没选文件"
        if f.size > 20 * 1024 * 1024:
            return "", "文件超过 20MB"
        if not f.name.lower().endswith((".xls", ".xlsx")):
            return "", "只收 xls/xlsx"
        import re as _re
        from pathlib import Path as _P
        inbox = _P(settings.BASE_DIR) / "data" / "fw_import"
        inbox.mkdir(parents=True, exist_ok=True)
        safe = _re.sub(r'[\\/:*?"<>|]+', "_", f.name)[-120:]
        fp = inbox / safe
        with open(fp, "wb") as fh:
            for chunk in f.chunks():
                fh.write(chunk)
        attrs = {"file": str(fp),
                 "confirm": (request.POST.get("confirm") or "").strip()}
        if site:
            attrs["site"] = site
        return _run_cmd("fw_import", **attrs), ""
    return "", f"未知动作 {action}"


@staff_member_required
def assets_page(request):
    """商品库 / MSKU 映射 / 报关行 搜索,以及缺口清单。"""
    from jiansu_logistics.lingxing.models import Product
    from jiansu_logistics.products.models import Customs, Listing
    q = (request.GET.get("q") or "").strip()
    tab = (request.GET.get("tab") or "products").strip()
    products = listings = customs = []
    gaps = ""
    if tab == "products":
        qs = Product.objects.all()
        if q:
            qs = qs.filter(sku__icontains=q) | qs.filter(product_name__icontains=q)
        products = qs.order_by("-id")[:100]
    elif tab == "listings":
        qs = Listing.objects.all()
        if q:
            qs = qs.filter(msku__icontains=q) | qs.filter(sku__icontains=q)
        listings = qs.order_by("msku")[:100]
    elif tab == "customs":
        qs = Customs.objects.all()
        if q:
            qs = qs.filter(sku__icontains=q)
        customs = qs.order_by("sku")[:100]
    elif tab == "gaps":
        gaps = _run_cmd("products_gaps")
    out = ""
    if request.method == "POST":
        if not _can_write(request.user):
            out = "只读账号无写权限"
        else:
            act = request.POST.get("action") or ""
            if act == "verdict":
                out = _run_cmd("products_verdict",
                               file=(request.POST.get("file") or "").strip(),
                               sku=(request.POST.get("sku") or "").strip(),
                               verdict=(request.POST.get("verdict") or "").strip(),
                               line=(request.POST.get("line") or "").strip())
            elif act == "link":
                # products_link 无参数(全量补);--skus/--all 是 products_detail 的
                out = _run_cmd("products_link")
                extra = (request.POST.get("skus") or "").strip()
                if extra:
                    out += "\n" + _run_cmd("products_detail", skus=extra)
            elif act == "detail":
                out = _run_cmd("products_detail", all=True)
            elif act == "scan":
                out = _run_cmd("customs_scan",
                               dir=(request.POST.get("dir") or "").strip())
            elif act in ("attach", "relabel"):
                kw = {"online": request.POST.get("online") == "1",
                      "write": (request.POST.get("confirm") or "").strip() != ""}
                c = (request.POST.get("confirm") or "").strip()
                if c:
                    kw["confirm"] = c
                out = _run_cmd("customs_" + act, **kw)
            if act:
                params = {k: (request.POST.get(k) or "").strip()
                          for k in ("file", "sku", "verdict", "line", "dir",
                                    "confirm", "skus")}
                params["online"] = request.POST.get("online") == "1"
                _audit(request, f"assets.{act}",
                       detail=json.dumps(params, ensure_ascii=False)[:500],
                       after={"output": (out or "")[-300:]})
    return render(request, "lingxing/assets.html", {
        "q": q, "tab": tab, "products": products,
        "listings": listings, "customs": customs, "gaps": gaps,
        "out": out})


@admin_required
def audit_page(request):
    """操作审计:按操作人/动作/关键字/日期筛,100 条一页。"""
    from datetime import datetime

    from django.core.paginator import Paginator
    from django.db.models import Q

    from jiansu_logistics.audit.models import AuditLog

    actor = (request.GET.get("actor") or "").strip()
    action = (request.GET.get("action") or "").strip()
    q = (request.GET.get("q") or "").strip()
    date_from = (request.GET.get("date_from") or "").strip()
    date_to = (request.GET.get("date_to") or "").strip()
    qs = AuditLog.objects.all().order_by("-id")
    if actor:
        qs = qs.filter(actor__icontains=actor)
    if action:
        qs = qs.filter(action__icontains=action)
    if q:
        qs = qs.filter(Q(target__icontains=q) | Q(detail__icontains=q))
    for key, op in (("date_from", "gte"), ("date_to", "lte")):
        raw = date_from if key == "date_from" else date_to
        if not raw:
            continue
        try:
            day = datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            continue
        qs = qs.filter(**{f"created_at__date__{op}": day})
    page_obj = Paginator(qs, 100).get_page(request.GET.get("page"))
    return render(request, "lingxing/audit.html", {
        "rows": page_obj, "page_obj": page_obj,
        "actor": actor, "action": action, "q": q,
        "date_from": date_from, "date_to": date_to})


@staff_member_required
def pipeline_sta_create(request):
    """待建STA:按计划建 STA(页面按钮,确认自动带计划号)。"""
    from django.http import HttpResponseRedirect
    plan = (request.POST.get("plan") or "").strip()
    if request.method != "POST" or not plan:
        return HttpResponseRedirect("/lingxing/pipeline/")
    if not _can_write(request.user):
        return HttpResponseRedirect("/lingxing/pipeline/")
    _run_cmd("pipeline_run", plan=plan, confirm=plan)
    _audit(request, "sta.create", plan)
    return HttpResponseRedirect(
        f"/lingxing/packing/?plan={plan}")


def _plan_checks(plan: str) -> list[dict]:
    """计划体检纯逻辑:返回 [{level,name,ok,note}]。"""
    from jiansu_logistics.lingxing.models import PlanItem
    from jiansu_logistics.products.models import Customs
    from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS

    checks = []

    def add(level, name, ok, note=""):
        checks.append({"level": level, "name": name, "ok": ok, "note": note})

    items = list(PlanItem.objects.filter(plan__seq=plan))
    if not items:
        add("err", "计划数据", False, "本地没有该计划的行(等 30s 自动同步,或 自检→同步计划)")
        return checks
    add("ok", "计划行", True, f"{len(items)} 行")

    miss_map = [i.msku for i in items if i.msku and not i.sku]
    miss_fn = [i.msku for i in items if i.msku and not i.fnsku]
    add("warn", "SKU 映射", not miss_map,
        "全部已认领" if not miss_map
        else f"未认领 MSKU: {', '.join(miss_map[:6])} → 商品库·MSKU 映射 认领")
    add("warn", "FNSKU", not miss_fn,
        "齐全" if not miss_fn else f"缺 FNSKU: {', '.join(miss_fn[:6])}")

    nations = {i.nation for i in items if i.nation}
    chans = {i.logistics_name for i in items if i.logistics_name}
    add("ok" if len(nations) == 1 else "err", "国家一致性",
        len(nations) == 1, "/".join(nations) or "空")
    add("ok" if len(chans) == 1 else "err", "渠道一致性",
        len(chans) == 1, "/".join(chans) or "空")
    nation = next(iter(nations), "")
    chan = next(iter(chans), "") or ""
    chan_tok = next((cn for cn in COUNTRY_TOKENS if cn in chan), "")
    if nation and chan_tok:
        same = COUNTRY_TOKENS.get(nation) == COUNTRY_TOKENS.get(chan_tok)
        add("ok" if same else "err", "国家 vs 渠道", same,
            f"计划国家={nation},渠道名含={chan_tok}"
            + ("" if same else " ← 运营数据疑似录错,先确认以哪个为准"))

    sids = {i.sid for i in items if i.sid}
    add("ok" if len(sids) == 1 else "err", "店铺一致性", len(sids) == 1, f"sid={sids}")

    ids = {i.sta_inbound_plan_id for i in items if i.sta_inbound_plan_id}
    if not ids:
        add("warn", "STA", False, "未建 STA → 装箱页有「建 STA」按钮")
    elif len(ids) > 1:
        add("err", "STA", False, f"多 STA({len(ids)} 个)→ 计划需拆批次")
    else:
        add("ok", "STA", True, next(iter(ids))[:14] + "…")

    try:
        from .packing_ops import load_archive
        arch = load_archive(plan)
    except Exception:
        arch = None
    add("ok", "装箱归档", bool(arch),
        f"{len((arch or {}).get('boxes') or [])} 箱" if arch else "无(未装过箱)")

    accepted = []
    if ids and len(ids) == 1:
        try:
            v, e = placement_ops.placement_options(plan)
            accepted = [o for o in (v or {}).get("options") or []
                        if str(o.get("status")).upper() == "ACCEPTED"] if not e else []
        except Exception:
            accepted = []
    add("ok", "分仓确认", bool(accepted), "已确认" if accepted else "未确认(分仓页生成/确认)")

    try:
        from jiansu_logistics.products.invoice_ops import plan_provider
        provider = plan_provider(plan)
    except Exception:
        provider = ""
    # 业务只追加西班牙/意大利,其余国家不猜
    country = {"德国": "DE", "法国": "FR", "英国": "GB",
               "西班牙": "ES", "意大利": "IT"}.get(nation, "")
    if provider and country:
        missing_cus = []
        for i in items:
            if not i.sku:
                missing_cus.append(f"{i.msku or '?'}(未认 SKU)")
                continue
            cus = Customs.objects.filter(
                sku=i.sku, country=country, provider__in=[provider, ""]).first()
            fields = []
            if not cus or not cus.name_cn:
                fields.append("中文品名")
            if not cus or not cus.hs_code:
                fields.append("海关编码")
            if not cus or cus.price is None:
                fields.append("申报单价")
            if fields:
                missing_cus.append(f"{i.sku}({'/'.join(fields)})")
        detail = "、".join(missing_cus[:4]) + ("…" if len(missing_cus) > 4 else "")
        add("warn", "报关行", not missing_cus,
            f"缺 {len(missing_cus)} 行: {detail} → 补全货件信息页补" if missing_cus
            else f"货代={provider} 国家={country} 齐")
    else:
        add("warn", "报关行", False,
            f"暂无法检查: 货代={provider or '解析不到'} "
            f"国家={nation or '空'}(代码 {country or '-'})")

    # 发货计划实时审计:计划状态 / FBA 同步 / 计划-STA-分仓一致性
    try:
        from .plan_audit import audit_plan_online
        checks.extend(audit_plan_online(plan))
    except Exception as e:  # noqa: BLE001 —— 隧道/接口异常不阻塞体检
        add("warn", "实时审计", False,
            f"实时核对失败: {e.__class__.__name__}: {e}")
    return checks


def _check_href(plan: str, name: str) -> str:
    """体检问题 → 该去哪个页面处理。"""
    p = f"?plan={plan}"
    # 库存类先去领星补货/补料,本工具没有库存操作页(必须排在「辅料」泛匹配前)
    if any(k in name for k in ("商品库存", "辅料库存")):
        return ""
    if any(k in name for k in ("装箱对齐", "物流费用", "实际费用", "辅料",
                               "建单待复查", "发货单")):
        return f"/lingxing/sp/{p}"
    if name == "STA":
        return f"/lingxing/packing/{p}"     # 装箱页有「建 STA」
    if "装箱" in name or "货件" in name:
        return f"/lingxing/packing/{p}"
    if "分仓" in name:
        return f"/lingxing/placement/{p}"
    if "货代下单" in name:
        return f"/lingxing/fw/{p}"
    if "报关行" in name:
        return f"/lingxing/customs-missing/{p}"   # 补全货件信息页
    if any(k in name for k in ("发票", "货单")):
        return f"/lingxing/invoice/{p}"
    if "追踪" in name:
        return f"/lingxing/track/{p}"
    if any(k in name for k in ("计划", "FBA", "数量", "SKU", "FNSKU",
                               "国家", "渠道")):
        return "/lingxing/pipeline/"
    return f"/lingxing/checkup/{p}"


def _with_links(plan: str, checks: list[dict]) -> list[dict]:
    for c in checks:
        c["href"] = _check_href(plan, c.get("name") or "")
    return checks


@staff_member_required
def checkup_page(request):
    plan = (request.GET.get("plan") or "").strip()
    checks = _with_links(plan, _plan_checks(plan)) if plan else []
    # 只列有问题的项;全通过显示「未发现问题」,不刷一屏绿
    problems = [c for c in checks if not c["ok"]]
    return render(request, "lingxing/checkup.html", {
        "plans": _plan_choices(), "plan": plan, "checks": problems,
        "all_ok": bool(plan) and not problems})


@staff_member_required
def checkup_api(request):
    """体检 JSON:弹窗用。problems = 未通过项数。"""
    plan = (request.GET.get("plan") or "").strip()
    checks = _with_links(plan, _plan_checks(plan)) if plan else []
    return JsonResponse({"checks": checks,
                         "problems": sum(1 for c in checks if not c["ok"]),
                         "errors": sum(1 for c in checks
                                       if not c["ok"] and c["level"] == "err")})


@staff_member_required
def plan_preview_page(request):
    """建 STA 前的分批提案预览(plan_batches,只读提案)。"""
    out = ""
    if request.method == "POST":
        out = _run_cmd("plan_batches")
    return render(request, "lingxing/anomalies.html", {"out": out, "online": False,
                                                       "title": "建 STA 分批提案"})


@staff_member_required
def pipeline_anomalies_page(request):
    out = ""
    if request.method == "POST":
        if not _can_write(request.user):
            return render(request, "lingxing/anomalies.html", {
                "out": "只读账号无写权限", "online": False})
        which = request.POST.get("which") or "pipeline"
        if which == "data":
            out = _run_cmd("data_audit")
        else:
            out = _run_cmd("pipeline_anomalies",
                           online=(request.POST.get("online") == "1"))
    return render(request, "lingxing/anomalies.html", {
        "out": out, "online": request.POST.get("online") == "1"})


@staff_member_required
def sync_page(request):
    """自检页主数据/发货单同步按钮(POST 到本视图)。"""
    out = ""
    if request.method == "POST":
        if not _can_write(request.user):
            out = "只读账号无写权限"
        else:
            what = request.POST.get("what") or "master"
            if what == "master":
                out = _run_cmd("sync_master")
            elif what == "plans":
                out = _run_cmd("sync_master", only="plans")
            else:
                out = _run_cmd("sync_shipments")
            _audit(request, f"sync.{what}", detail=out.strip()[-300:])
    nxt = (request.POST.get("next") or "").strip()
    if not nxt.startswith("/lingxing/"):
        nxt = "/lingxing/"
    return render(request, "lingxing/sync_result.html", {"out": out, "next": nxt})


@staff_member_required
def labels_page(request):
    """第④步 箱唛:生成(热敏100)/卡板标签,列出已下载文件并内嵌预览。"""
    from pathlib import Path as _P
    import re as _re
    from . import labels_ops

    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    action = (request.POST.get("action") or "").strip()
    msg, err = "", ""
    # 第②步:物流发票检查 + 人工审核。forms 里本计划文件全部核验后才放行后续
    forms_dir = _P(settings.BASE_DIR) / "data" / "forms"
    fbas = set()
    if plan:
        for it in PlanItem.objects.filter(plan__seq=plan):
            fbas.update(_re.findall(r"FBA[0-9A-Z]{9}", str(it.raw_json or "")))
    invoice_files = [f for f in forms_dir.glob("*")
                     if f.is_file() and any(fb in f.name for fb in fbas)] \
        if fbas and forms_dir.exists() else []
    invoice_unverified = sum(
        1 for f in invoice_files
        if f.with_suffix(f.suffix + ".UNVERIFIED").exists())
    invoice_ready = bool(invoice_files) and invoice_unverified == 0

    if request.method == "POST" and plan and action == "":
        if not _can_write(request.user):
            err = "只读账号无写权限"
        else:
            ships, serr = _accepted_shipments(plan)
            if serr:
                err = serr
            else:
                kind = "card" if request.POST.get("kind") == "card" else "box"
                ids = [x["shipment_id"] for x in ships if x["shipment_id"]]
                if not ids:
                    perr = "该计划没有已确认货件,先确认分仓"
                    path = None
                else:
                    path, perr = labels_ops.save_labels(plan, ids, kind=kind)
                if perr:
                    err = perr
                else:
                    msg = f"已生成: {path.name}"
                    _audit(request, "labels.fba", plan, f"{kind} {path.name}")

    if request.method == "POST" and plan and action == "fwlabels":
        if not _can_write(request.user):
            err = "只读账号无写权限"
        elif not invoice_ready:
            err = ("先完成第②步物流发票检查与人工审核:"
                   "物流发票页生成并逐份核验后才下载物流发票")
        else:
            out = _run_cmd("pipeline_labels", plan=plan)
            if "[CommandError]" in out or "[Exception]" in out:
                err = out
            else:
                msg = out.strip()[:2000]
                _audit(request, "labels.fw", plan, out.strip()[-300:])

    if request.method == "POST" and plan and request.POST.get("action") == "feishu":
        if not _can_write(request.user):
            err = err or "只读账号无写权限"
        else:
            safe_plan = _re.sub(r'[\\/:*?"<>|\s]+', "", plan)
            data_root = _P(settings.BASE_DIR) / "data"
            has_fw = any(any(site_dir.glob("*.pdf"))
                         for site_dir in (data_root / "fw_labels").glob(
                             f"*/{safe_plan}"))
            has_fba = any((data_root / "labels" / safe_plan).glob("*.pdf"))
            if not invoice_ready:
                err = ("先完成第②步物流发票检查与人工审核:"
                       "物流发票页生成并逐份核验后才能发飞书群")
            elif not has_fw:
                err = "物流发票还没下载,阿姨打包群要物流发票+FBA标签一起发"
            elif not has_fba:
                err = "FBA 标签还没生成,阿姨打包群要物流发票+FBA标签一起发"
        if err:
            pass
        else:
            kw = {"plan": plan}
            if request.POST.get("dry_run") == "1":
                kw["dry_run"] = True
            cid = (request.POST.get("chat_id") or "").strip()
            if cid:
                kw["chat_id"] = cid
            out_fs = _run_cmd("feishu_send_labels", **kw)
            msg = msg or out_fs.strip()[:800]
            _audit(request, "labels.feishu", plan,
                   f"dry_run={request.POST.get('dry_run') == '1'} "
                   f"chat_id={(request.POST.get('chat_id') or '').strip()}",
                   after={"output": out_fs.strip()[:500]})

    shots, fw_files = [], []
    if plan:
        safe_plan = _re.sub(r'[\\/:*?"<>|\s]+', "", plan)
        d = labels_ops.LABEL_DIR / safe_plan
        if d.exists():
            shots = sorted([{"name": f.name, "size": f.stat().st_size}
                            for f in d.iterdir() if f.is_file()],
                           key=lambda x: x["name"], reverse=True)
        # 货唛(物流商标签):data/fw_labels/<site>/<plan>/*.pdf
        fw_root = _P(settings.BASE_DIR) / "data" / "fw_labels"
        for site_dir in fw_root.glob(f"*/{safe_plan}"):
            for f in site_dir.iterdir():
                if f.is_file() and f.suffix.lower() == ".pdf":
                    fw_files.append({"site": site_dir.parent.name,
                                     "name": f.name, "size": f.stat().st_size})
        fw_files.sort(key=lambda x: x["name"], reverse=True)
    return render(request, "lingxing/labels.html", {
        "plans": _plan_choices(), "plan": plan, "files": shots,
        "fw_files": fw_files, "msg": msg, "error": err,
        "invoice_total": len(invoice_files),
        "invoice_unverified": invoice_unverified,
        "invoice_ready": invoice_ready})


@staff_member_required
def labels_file(request):
    from pathlib import Path as _P
    from django.http import FileResponse, Http404
    import re as _re
    from jiansu_logistics.forwarders.sites import FORWARDERS
    plan = (request.GET.get("plan") or "").strip()
    name = (request.GET.get("name") or "").strip()
    site = (request.GET.get("site") or "").strip()
    safe_plan = _re.sub(r'[\\/:*?"<>|\s]+', "", plan)
    if site:
        if site not in FORWARDERS:
            raise Http404
        base = (_P(settings.BASE_DIR).resolve() / "data" / "fw_labels"
                / site / safe_plan)
    else:
        base = (_P(settings.BASE_DIR).resolve() / "data" / "labels" / safe_plan)
    target = (base / name).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise Http404
    if not target.is_file():
        raise Http404
    return FileResponse(open(target, "rb"), content_type="application/pdf",
                        filename=target.name)


@staff_member_required
def track_watch_page(request):
    """待追踪计划批量查货代码(只读);结果缓存,可手动刷新。

    自动回填入口:track_auto 试跑/写库,与后台守护线程同一把重任务锁。"""
    from .tracking_watch import load, watch

    ran = request.GET.get("run") == "1"
    data = watch(days=14) if ran else load()
    auto_out, auto_err = "", ""
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if not _can_write(request.user):
            auto_err = "只读账号无写权限"
        elif action in ("auto_dry", "auto_write"):
            auto_out = _run_cmd("track_auto", dry_run=action == "auto_dry")
            if (auto_out.startswith("[忙]") or "[CommandError]" in auto_out
                    or "[Exception]" in auto_out):
                auto_err, auto_out = auto_out.strip(), ""
            else:
                _audit(request, "track.auto", "all",
                       detail=auto_out.strip()[-400:])
        else:
            auto_err = "未知操作"
    from .autosync import state_snapshot
    return render(request, "lingxing/track_watch.html",
                  {"data": data, "ran": ran, "auto_out": auto_out,
                   "auto_err": auto_err,
                   "auto_state": state_snapshot().get("track_auto") or {}})


@staff_member_required
def track_page(request):
    """第⑤步 追踪回填:SPD 逐箱填单号 / LTL 填主运单号。"""
    from . import track_ops

    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    action = (request.POST.get("action") or "").strip()
    msg, err = "", ""
    # 从货代带码是只读查询,只读账号也能用;回填才要写权限
    post_blocked = (request.method == "POST" and action != "pull_fw"
                    and not _can_write(request.user))
    if post_blocked:
        err = "只读账号无写权限"
    rows = []
    if plan:
        ships, serr = _accepted_shipments(plan)
        if serr:
            err = serr
        else:
            for sh in ships:
                boxes = []
                if sh["fba"]:
                    data, berr = track_ops.fetch_boxes(sh["sid"], sh["fba"])
                    boxes = [b for b in (data or []) if b.get("box_id")]
                    if berr and not boxes:
                        err = err or f"{sh['fba']} 读箱失败: {berr}"
                rows.append({**sh, "boxes": boxes})

            if request.method == "POST" and action == "pull_fw":
                from .tracking_pull import pull_plan
                pulled = pull_plan(plan, [r["fba"] for r in rows if r["fba"]])
                filled, notes = 0, []
                for row in rows:
                    info = pulled.get(row["fba"]) or {}
                    row["pull"] = info
                    pairs = info.get("pairs") or {}
                    for b in row["boxes"]:
                        code = pairs.get(b["box_id"])
                        if code:
                            b["tracking"] = code
                            filled += 1
                    if info.get("error"):
                        notes.append(f"{row['fba']}: {info['error']}")
                    elif pairs:
                        notes.append(f"{row['fba']} {info.get('sn', '')}: "
                                     f"{len(pairs)}/{info.get('n_boxes')} 箱有码")
                if filled:
                    msg = f"已从货代平台带出 {filled} 箱追踪码,核对后点回填"
                    if notes:
                        msg += ";" + "; ".join(notes)
                else:
                    err = err or ("; ".join(notes) or "货代平台还没出逐箱码")

            if request.method == "POST" and action in ("", "upload") and not post_blocked:
                freight = (request.POST.get("freight_bill") or "").strip()
                want_sid = (request.POST.get("shipment_id") or "").strip()
                ship = next((r for r in rows if r["shipment_id"] == want_sid),
                            rows[0] if rows else None)
                pairs = []
                for b in (ship or {}).get("boxes") or []:
                    tid = (request.POST.get(f"t_{b['box_id']}") or "").strip()
                    if tid:
                        pairs.append({"box_id": b["box_id"], "tracking_id": tid})
                _, uerr = track_ops.upload_track(
                    plan, ship["shipment_id"], ship["fba"],
                    pairs=pairs, freight_bill=freight)
                if uerr:
                    err = f"回填失败: {uerr}"
                else:
                    msg = "追踪码已回填"
                    _audit(request, "track.upload", plan,
                           detail=f"{ship['fba']} pairs={len(pairs)} ltl={freight}",
                           after={"shipment_id": ship["shipment_id"],
                                  "pairs": len(pairs),
                                  "freight_bill": freight})
    return render(request, "lingxing/track.html", {
        "plans": _plan_choices(), "plan": plan, "rows": rows,
        "msg": msg, "error": err})


@staff_member_required
def invoice_page(request):
    """物流发票/货单预览:列出 data/forms 里本计划 FBA 的产物,PDF 内嵌,XLSX 表格化预览。"""
    import re as _re
    from pathlib import Path as _P
    from jiansu_logistics.lingxing.models import PlanItem as _PI

    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    verify_msg = ""
    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        fname = (request.POST.get("file") or "").strip()
        who = (request.POST.get("by") or request.user.username).strip()
        if not _can_write(request.user):
            verify_msg = "只读账号无写权限"
        elif action == "build":
            if not plan:
                verify_msg = "先选发货计划"
            else:
                try:
                    _pv, _pe = placement_ops.placement_options(plan)
                    ready = bool(_pe is None and any(
                        str(o.get("status")).upper() == "ACCEPTED"
                        for o in (_pv or {}).get("options") or []))
                except Exception:
                    ready = False
                if not ready:
                    verify_msg = "分仓还没确认,先去分仓页确认后再生成"
                else:
                    verify_msg = _run_cmd("pipeline_run", plan=plan).strip()
                    _audit(request, "invoice.build", plan,
                           detail=verify_msg[-300:])
        elif fname:
            verify_msg = _run_cmd("invoice_verify", file=str(
                _P(settings.BASE_DIR) / "data" / "forms" / fname), by=who).strip()
            _audit(request, "invoice.verify", plan, f"file={fname} by={who}")
            if "已核验" in verify_msg:
                nxt = _take_advance_pending(request, plan)
                if nxt:
                    return redirect(nxt)
    forms_dir = _P(settings.BASE_DIR) / "data" / "forms"
    groups = {}
    if plan:
        fbas = set()
        for it in _PI.objects.filter(plan__seq=plan):
            fbas.update(_re.findall(r"FBA[0-9A-Z]{9}", str(it.raw_json or "")))
        files = []
        if forms_dir.exists():
            for f in sorted(forms_dir.iterdir(), key=lambda x: x.name):
                if not f.is_file():
                    continue
                hit = next((fb for fb in fbas if fb in f.name), None)
                if hit or plan in f.name:   # 计划级产物(如 嘀嗒嘀_<计划>.xlsx)也列出
                    files.append({"fba": hit or "计划文件", "name": f.name,
                                  "size": f.stat().st_size,
                                  "mtime": f.stat().st_mtime,
                                  "ext": f.suffix.lower(),
                                  "unverified": f.with_suffix(f.suffix + ".UNVERIFIED").exists()})
        groups = {}
        for f in files:
            groups.setdefault(f["fba"], []).append(f)

    for files in groups.values():
        for f in files:
            if f["ext"] == ".xlsx":
                f["preview"] = _preview_xlsx(forms_dir / f["name"])
    accepted = False
    if plan:
        try:
            _v, _e = placement_ops.placement_options(plan)
            accepted = bool(_e is None and any(
                str(o.get("status")).upper() == "ACCEPTED"
                for o in (_v or {}).get("options") or []))
        except Exception:
            accepted = False
    return render(request, "lingxing/invoice.html",
                  {"plan": plan, "groups": groups, "verify_msg": verify_msg,
                   "plans": _plan_choices(), "forms_dir": str(forms_dir),
                   "accepted": accepted})


def _preview_xlsx(path, max_rows=30, max_cols=12):
    """xlsx 前 30 行 × 12 列转 HTML 表格(只读预览,不修改文件)。"""
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= max_rows:
                break
            rows.append(["" if v is None else str(v) for v in row[:max_cols]])
        wb.close()
        return rows
    except Exception as e:  # 预览失败不挡页面
        return [[f"(预览失败: {e})"]]


@staff_member_required
def invoice_file(request):
    """下载/内嵌 data/forms 下的单个文件(路径白名单)。"""
    from pathlib import Path as _P
    from django.http import FileResponse, Http404
    name = (request.GET.get("name") or "").strip()
    forms_dir = _P(settings.BASE_DIR).resolve() / "data" / "forms"
    target = (forms_dir / name).resolve()
    try:
        target.relative_to(forms_dir)
    except ValueError:
        raise Http404
    if not target.is_file():
        raise Http404
    ctype = "application/pdf" if target.suffix.lower() == ".pdf" else \
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return FileResponse(open(target, "rb"), content_type=ctype,
                        filename=target.name)


@staff_member_required
@require_POST
def estimate_api(request):
    """装箱页内嵌运费预估:按当前箱规算计费重,取计划渠道分档价。

    不碰领星、不写库;箱规没填全或渠道无国家档价时返回原因,页面降级显示。
    """
    from decimal import Decimal
    from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS
    from .management.commands.estimate_fees import (
        chargeable_kg, min_box_kg, money, pick_rate, seller_country)

    body, bad = _json_body(request)
    if bad:
        return bad
    plan = str(body.get("plan") or "").strip()
    if not plan:
        return JsonResponse({"ok": False, "error": "没有计划号"}, status=400)
    parsed = []
    for b in body.get("boxes") or []:
        try:
            length = float(b.get("l") or 0)
            width = float(b.get("w") or 0)
            height = float(b.get("h") or 0)
            kg = float(b.get("kg") or 0)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "箱规没填全"})
        if not (length > 0 and width > 0 and height > 0 and kg > 0):
            return JsonResponse({"ok": False, "error": "箱规没填全或不是正数"})
        parsed.append({"weight": kg, "length": length,
                       "width": width, "height": height})
    if not parsed:
        return JsonResponse({"ok": False, "error": "还没有箱子"})

    item = PlanItem.objects.filter(plan__seq=plan).first()
    if not item:
        return JsonResponse({"ok": False, "error": "本地没有该计划数据"})
    channel = (Channel.objects.filter(channel_name=item.logistics_name).first()
               or Channel.objects.filter(lingxing_id=item.logistics_channel_id).first())
    if not channel:
        return JsonResponse({"ok": False,
                             "error": f"本地没有渠道「{item.logistics_name or '-'}」,先同步主数据"})
    provider = channel.provider_name or ""
    country = ""
    if item.shop_name:
        code, _err = seller_country(item.shop_name)
        country = code
    country = country or COUNTRY_TOKENS.get(item.nation, "")
    if not country:
        return JsonResponse({"ok": False,
                             "error": f"认不出计划国家「{item.nation or '-'}」"})
    min_kg = min_box_kg(provider, item.logistics_name, country)
    weight = chargeable_kg(parsed, min_kg)
    rate = pick_rate((channel.raw_json or {}).get("freight"), country, weight)
    if rate is None:
        return JsonResponse({"ok": False,
                             "error": f"渠道没有 {country} 分档价: {channel.channel_name}"})
    fee = money(Decimal(str(rate)) * Decimal(str(weight)))
    return JsonResponse({"ok": True, "weight": weight, "rate": rate,
                         "fee": float(fee), "country": country,
                         "channel": channel.channel_name, "provider": provider,
                         "min_box": min_kg, "boxes": len(parsed)})


@staff_member_required
def delivery_page(request):
    plans = _plan_choices()
    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    ctx = {"plans": plans, "plan": plan, "error": "", "msg": "", "view": None}
    if request.method == "POST" and plan and request.POST.get("action") == "auto":
        if not _can_write(request.user):
            ctx["error"] = "只读账号无写权限"
        else:
            out = _run_cmd("delivery_commit", plan=plan, confirm=plan)
            if "[CommandError]" in out or "[Exception]" in out:
                ctx["error"] = out
            else:
                ctx["msg"] = out.strip()[:1500]
                _audit(request, "delivery.auto", plan, detail=ctx["msg"][-300:])
    if plan:
        view, err = delivery_ops.delivery_view(plan)
        if err:
            ctx["error"] = ctx["error"] or err
        else:
            ctx["view"] = view
    return render(request, "lingxing/delivery.html", ctx)


@staff_write_required
@require_POST
def delivery_commit_view(request):
    body, bad = _json_body(request)
    if bad:
        return bad
    plan = str(body.get("plan") or "")
    err = sp_ops.require_confirm(str(body.get("confirm") or ""), {plan})
    if err:
        return JsonResponse({"ok": False, "error": err})
    view, err = delivery_ops.delivery_view(plan)
    if err:
        return JsonResponse({"ok": False, "error": err})
    if not view or not view.get("ready"):
        return JsonResponse({"ok": False, "error": (view or {}).get("reason")
                             or "分仓还没确认"})
    by_sh = {str(s["shipment_id"]): s for s in view["shipments"]}
    selections = []
    for sel in body.get("selections") or []:
        sid = str(sel.get("shipment_id") or "")
        s = by_sh.get(sid)
        if not s:
            return JsonResponse({"ok": False,
                                 "error": f"货件 {sid or '?'} 不在当前已确认方案里"},
                                status=400)
        want = sel.get("window_id") or s.get("auto_window")
        w = next((x for x in s["windows"] if x["window_id"] == want), None) \
            or next((x for x in s["windows"] if x["window_id"] == s.get("auto_window")), None)
        if not w:
            return JsonResponse({"ok": False, "error": f"{sid} 没有有效送达档位"},
                                status=400)
        opt = sel.get("option_id") or (s["spd"][0]["option_id"] if s["spd"] else "")
        if not opt:
            return JsonResponse({"ok": False, "error": f"{sid} 没有承运选项"},
                                status=400)
        opt_meta = next((x for x in s["spd"] if x["option_id"] == opt), s["spd"][0])
        # 不兜底陆运:渠道时效未知时必须让运营在页面选,空值交给 delivery_commit 拦
        mode = sel.get("transport_mode") or s.get("transport_mode") or ""
        selections.append({"shipment_id": sid, "window_id": w["window_id"],
                           "start": w["start"], "end": w["end"],
                           "option_id": opt, "transport_mode": mode,
                           "shipping_mode": opt_meta.get("shipping_mode") or "",
                           "ship_date": view.get("ship_date") or ""})
    results = delivery_ops.delivery_commit(plan, selections)
    ok = all(r.get("ok") for r in results) and bool(results)
    _audit(request, "delivery.commit", plan, f"{len(results)} 票",
           after={"ok": ok,
                  "results": [{"shipment_id": r.get("shipment_id"),
                               "ok": r.get("ok"), "error": r.get("error")}
                              for r in results]})
    return JsonResponse({"ok": ok, "results": results})


@staff_member_required
def index(request):
    ctx = {
        "app_id": _masked_app_id(),
        "host": os.environ.get("LINGXING_HOST", "openapi.lingxingerp.com"),
        "counts": {
            "渠道": Channel.objects.count(),
            "产品": Product.objects.count(),
            "库存行": InventoryStock.objects.count(),
            "发货计划": ShipmentPlan.objects.count(),
            "计划明细": PlanItem.objects.count(),
        },
        "autosync": __import__("jiansu_logistics.lingxing.autosync",
                               fromlist=["state_snapshot"]).state_snapshot(),
        "proxy_note": "本机需先开 SOCKS 隧道(命令见 README),"
                      "并以 HTTPS_PROXY=socks5h://127.0.0.1:1080 启动 runserver",
    }
    return render(request, "lingxing/index.html", ctx)


@staff_member_required
def api_check(request):
    """逐项打真实接口: token + 4 个读取接口。"""
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)
    checks = []
    ip = None

    t0 = time.time()
    token, err = client.get_token(force=True)
    checks.append({"name": "取 token", "ok": not err,
                   "seconds": round(time.time() - t0, 1),
                   "message": err or f"OK(长度 {len(token)})"})
    if err is None:
        ip = client.current_ip()
    for name, path, body in PROBES:
        t0 = time.time()
        data, err = client.call(path, body)
        n = len(data) if isinstance(data, list) else (len(data.get("list") or []) if isinstance(data, dict) else 0)
        checks.append({"name": name, "ok": not err,
                       "seconds": round(time.time() - t0, 1),
                       "message": err or f"OK(样本 {n} 行)"})
    return JsonResponse({"ip": ip or client.current_ip(), "checks": checks})
