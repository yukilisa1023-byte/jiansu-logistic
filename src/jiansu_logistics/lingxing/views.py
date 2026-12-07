import json

from django.conf import settings
import os
import time

from django.contrib.admin.views.decorators import staff_member_required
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


from jiansu_logistics.roles import can_write as _can_write  # noqa: E402


def staff_write_required(view):
    """staff 且非只读角色才放行写接口;viewer 一律 403。"""

    @staff_member_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not _can_write(request.user):
            return JsonResponse({"ok": False, "error": "只读账号无写权限"}, status=403)
        return view(request, *args, **kwargs)

    return wrapper


def _masked_app_id() -> str:
    ai = os.environ.get("LINGXING_APP_ID", "")
    return ai[:6] + "…" + ai[-4:] if len(ai) > 12 else (ai or "(没配)")


@staff_member_required
def progress(request):
    """物流进度看板:待生成(计划行未建货件) / 待配货(-1) / 待发货(0)。已发货不出现。"""
    to_generate = PlanItem.objects.filter(
        sta_inbound_plan_id="", is_relate_mws=False, is_relate_list=False,
    ).select_related("plan").order_by("shipment_date", "plan__seq")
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
        "last_sync": last_sync,
    })


NATION_CODE = {"德国": "DE", "法国": "FR", "英国": "GB", "意大利": "IT",
               "西班牙": "ES", "波兰": "PL", "荷兰": "NL", "比利时": "BE",
               "美国": "US", "加拿大": "CA", "日本": "JP"}


@staff_member_required
def pipeline_page(request):
    return render(request, "lingxing/pipeline.html", {"rows": plan_stages(50)})


@staff_member_required
def customs_missing(request):
    """运营补报关行:按批次/FBA 列出缺 name_cn/hs_code/price 的 SKU。"""
    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    fba = (request.GET.get("fba") or request.POST.get("fba") or "").strip()
    saved = request.GET.get("saved") == "1"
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
                "plan": plan, "fba": fba, "rows": _missing_rows(plan, fba),
                "error": "SKU/国家/中文品名/HS/申报价必填",
            })
        from decimal import Decimal, InvalidOperation
        try:
            price = Decimal(str(price))
        except InvalidOperation:
            return render(request, "lingxing/customs_missing.html", {
                "plan": plan, "fba": fba, "rows": _missing_rows(plan, fba),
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
        return redirect(f"{request.path}?plan={plan}&fba={fba}&saved=1")
    return render(request, "lingxing/customs_missing.html", {
        "plan": plan, "fba": fba, "rows": _missing_rows(plan, fba),
        "saved": saved, "error": "",
    })


def _missing_rows(plan: str, fba: str) -> list[dict]:
    items = PlanItem.objects.filter(plan__seq=plan) if plan else PlanItem.objects.none()
    seen, rows = set(), []
    for it in items:
        if fba and fba not in str(it.raw_json or ""):
            continue
        if not it.sku or it.sku in seen:
            continue
        seen.add(it.sku)
        country = NATION_CODE.get(it.nation or "", "")
        cus = (Customs.objects.filter(sku=it.sku, country=country).first()
               if country else Customs.objects.filter(sku=it.sku).first())
        missing = not cus or not cus.name_cn or not cus.hs_code or cus.price is None
        if missing:
            rows.append({"sku": it.sku, "name": it.product_name,
                         "country": country, "nation": it.nation,
                         "cus": cus})
    return rows



def _plan_choices():
    """计划下拉带 meta:seq + 国家 + 渠道 + SKU 数 + 当前阶段(本地判定)。"""
    from .status import plan_stages
    stages = {r["plan"]: r["stage"] for r in plan_stages(300)}
    rows = (PlanItem.objects.exclude(sta_inbound_plan_id="")
            .select_related("plan").order_by("-plan__seq"))
    seen, out = set(), []
    for it in rows:
        seq = it.plan.seq
        if seq in seen:
            continue
        seen.add(seq)
        out.append({"seq": seq, "nation": it.nation or "-",
                    "channel": it.logistics_name or it.method_name or "-",
                    "n_sku": PlanItem.objects.filter(plan__seq=seq).count(),
                    "stage": stages.get(seq, "-")})
    return out


@staff_member_required
def packing_page(request):
    plans = _plan_choices()
    plan = (request.GET.get("plan") or "").strip()
    ctx = {"plans": plans, "plan": plan, "error": "", "skus": [],
           "boxes": [], "defaults": {}, "archive": None}
    if plan:
        items = list(PlanItem.objects.filter(plan__seq=plan))
        raw = items[0].raw_json if items else {}
        ctx["defaults"] = {
            "length": raw.get("cg_box_length") or "",
            "width": raw.get("cg_box_width") or "",
            "height": raw.get("cg_box_height") or "",
            "weight": raw.get("cg_box_weight") or "",
        }
        link, err = packing_ops.sta_link(plan)
        if err:
            ctx["error"] = err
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
    return JsonResponse({"ok": True, "archive": result["archive"]})


@staff_member_required
def placement_page(request):
    plans = _plan_choices()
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
    _, err = placement_ops.generate_placement(plan)
    if err:
        return JsonResponse({"ok": False, "error": err})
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
    print(f"[confirm] plan={plan} option={body.get('option_id')} ships={body.get('shipment_ids')}", flush=True)
    result, err = placement_ops.confirm_placement(
        plan, str(body.get("option_id") or ""), body.get("shipment_ids") or [])
    print(f"[confirm] done err={err}", flush=True)
    if err:
        return JsonResponse({"ok": False, "error": err})
    return JsonResponse({"ok": True, "note": result.get("note") or ""})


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


@staff_member_required
def invoice_page(request):
    """物流发票/货单预览:列出 data/forms 里本计划 FBA 的产物,PDF 内嵌,XLSX 表格化预览。"""
    import re as _re
    from pathlib import Path as _P
    from jiansu_logistics.lingxing.models import PlanItem as _PI

    plan = (request.GET.get("plan") or "").strip()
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
                if hit:
                    files.append({"fba": hit, "name": f.name, "size": f.stat().st_size,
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
    return render(request, "lingxing/invoice.html",
                  {"plan": plan, "groups": groups,
                   "plans": _plan_choices(), "forms_dir": str(forms_dir)})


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
    if not str(target).startswith(str(forms_dir)) or not target.is_file():
        raise Http404
    ctype = "application/pdf" if target.suffix.lower() == ".pdf" else \
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return FileResponse(open(target, "rb"), content_type=ctype,
                        filename=target.name)


@staff_member_required
def delivery_page(request):
    plans = _plan_choices()
    plan = (request.GET.get("plan") or "").strip()
    ctx = {"plans": plans, "plan": plan, "error": "", "view": None}
    if plan:
        view, err = delivery_ops.delivery_view(plan)
        if err:
            ctx["error"] = err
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
            return JsonResponse({"ok": False, "error": f"{sid} 没有 SPD 承运选项"},
                                status=400)
        # 不兜底陆运:渠道时效未知时必须让运营在页面选,空值交给 delivery_commit 拦
        mode = sel.get("transport_mode") or s.get("transport_mode") or ""
        selections.append({"shipment_id": sid, "window_id": w["window_id"],
                           "start": w["start"], "end": w["end"],
                           "option_id": opt, "transport_mode": mode,
                           "ship_date": view.get("ship_date") or ""})
    results = delivery_ops.delivery_commit(plan, selections)
    ok = all(r.get("ok") for r in results) and bool(results)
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
