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


def _run_cmd(name: str, **kwargs) -> str:
    """在请求线程里跑 management command,返回文本输出(用于把 CLI 能力接到页面)。"""
    import io as _io
    from django.core.management import call_command
    from django.core.management.base import CommandError
    buf = _io.StringIO()
    try:
        call_command(name, stdout=buf, stderr=buf, **kwargs)
    except CommandError as e:
        buf.write(f"\n[CommandError] {e}")
    except Exception as e:  # noqa: BLE001 —— 页面要显示原因而不是 500
        buf.write(f"\n[Exception] {e.__class__.__name__}: {e}")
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
    spec_path = _P(settings.BASE_DIR) / "data" / "sp_specs" / f"{plan}.json" if plan else None
    spec = None
    if spec_path and spec_path.exists():
        try:
            spec = _json.loads(spec_path.read_text(encoding="utf-8"))
        except ValueError:
            spec = None

    if request.method == "POST" and plan and action:
        if not _can_write(request.user):
            err = "只读账号无写权限"
        elif action == "prepare":
            payload, perr = sp_ops.prepare_spec(plan)
            if perr:
                err = perr
            else:
                spec_path.parent.mkdir(parents=True, exist_ok=True)
                spec_path.write_text(_json.dumps(payload, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
                spec = payload
                out = f"spec 已生成:{len(payload.get('list') or [])} 行(已存 {spec_path.name})"
        elif action == "precheck":
            if not spec:
                err = "先 prepare 生成 spec"
            else:
                lacks = sp_ops.stock_precheck(spec.get("list") or [], wid=spec.get("wid"))
                out = ("库存检查通过" if not lacks else
                       "缺货行:\n" + "\n".join(
                           f"{r.get('fulfillment_network_sku') or r.get('sku')} 需{r.get('num')} 缺{r.get('short')}"
                           for r in lacks))
        elif action == "create":
            if not spec:
                err = "先 prepare 生成 spec"
            else:
                rows = spec.get("list") or []
                need = ("seller_id", "marketplace_id", "shipment_id",
                        "fulfillment_network_sku", "sku", "num")
                miss = next((i for i, r in enumerate(rows, 1)
                             if any(not r.get(k) for k in need)), None)
                if miss:
                    err = f"spec 第 {miss} 行缺字段"
                else:
                    flag, cerr = sp_ops.create_ready_send_order(spec)
                    if cerr:
                        err = f"建单失败: {cerr}"
                    else:
                        row, failed, werr = sp_ops.wait_process_result(flag)
                        if werr:
                            err = f"处理结果未知: {werr} (request_flag={flag})"
                        elif failed:
                            err = f"建单失败: {(row or {}).get('process_msg')}"
                        else:
                            out = "发货单已生成:\n" + _json.dumps(row, ensure_ascii=False, indent=1)
        elif action == "send":
            sns = [x.strip() for x in (request.POST.get("shipment_nos") or "").split(",") if x.strip()]
            if not sns:
                err = "填发货单号(逗号分隔)"
            else:
                data, serr = sp_ops.send_goods(sns)
                out = serr or _json.dumps(data, ensure_ascii=False)

    return render(request, "lingxing/sp.html", {
        "plans": _plan_choices(), "plan": plan, "spec": spec,
        "sn_input": (request.POST.get("shipment_nos") or ""),
        "out": out, "error": err})


@staff_member_required
def fw_page(request):
    """货代单票操作:查询 / 标签 / 取消 / 登录 —— 包 management 命令。"""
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
        elif action == "login":
            kw = {"site": site} if site else {}
            out = _run_cmd("fw_login", **kw)
        elif action == "query":
            kw = {"fba": (request.POST.get("fba") or "").strip()}
            if site:
                kw["site"] = site
            out = _run_cmd("fw_query", **kw)
        elif action == "label":
            attrs = {"sn": (request.POST.get("sn") or "").strip(), "plan": plan}
            if site:
                attrs["site"] = site
            out = _run_cmd("fw_label", **attrs)
        elif action == "cancel":
            attrs = {"sn": (request.POST.get("sn") or "").strip(),
                     "confirm": (request.POST.get("sn") or "").strip()}
            if site:
                attrs["site"] = site
            out = _run_cmd("fw_cancel", **attrs)
    return render(request, "lingxing/fw.html", {
        "plans": _plan_choices(), "plan": plan, "fbas": fbas,
        "sites": list(FORWARDERS), "out": out, "error": err})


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
    return render(request, "lingxing/assets.html", {
        "q": q, "tab": tab, "products": products,
        "listings": listings, "customs": customs, "gaps": gaps})


@staff_member_required
def audit_page(request):
    from jiansu_logistics.audit.models import AuditLog
    rows = AuditLog.objects.order_by("-id")[:200]
    return render(request, "lingxing/audit.html", {"rows": rows})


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
    return HttpResponseRedirect(
        f"/lingxing/packing/?plan={plan}")


@staff_member_required
def pipeline_anomalies_page(request):
    out = ""
    if request.method == "POST":
        out = _run_cmd("pipeline_anomalies", online=(request.POST.get("online") == "1"))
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
    return render(request, "lingxing/sync_result.html", {"out": out})


@staff_member_required
def labels_page(request):
    """第④步 箱唛:生成(热敏100)/卡板标签,列出已下载文件并内嵌预览。"""
    from pathlib import Path as _P
    import re as _re
    from . import labels_ops

    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    msg, err = "", ""
    if request.method == "POST" and plan:
        if not _can_write(request.user):
            err = "只读账号无写权限"
        else:
            ships, serr = _accepted_shipments(plan)
            if serr:
                err = serr
            else:
                kind = "card" if request.POST.get("kind") == "card" else "box"
                ids = [x["shipment_id"] for x in ships if x["shipment_id"]]
                path, perr = labels_ops.save_labels(plan, ids, kind=kind)
                if perr:
                    err = perr
                else:
                    msg = f"已生成: {path.name}"

    shots = []
    if plan:
        d = labels_ops.LABEL_DIR / _re.sub(r'[\\/:*?"<>|\s]+', "", plan)
        if d.exists():
            shots = sorted([{"name": f.name, "size": f.stat().st_size}
                            for f in d.iterdir() if f.is_file()],
                           key=lambda x: x["name"], reverse=True)
    return render(request, "lingxing/labels.html", {
        "plans": _plan_choices(), "plan": plan, "files": shots,
        "msg": msg, "error": err})


@staff_member_required
def labels_file(request):
    from pathlib import Path as _P
    from django.http import FileResponse, Http404
    import re as _re
    plan = (request.GET.get("plan") or "").strip()
    name = (request.GET.get("name") or "").strip()
    base = (_P(settings.BASE_DIR).resolve() / "data" / "labels"
            / _re.sub(r'[\\/:*?"<>|\s]+', "", plan))
    target = (base / name).resolve()
    if not str(target).startswith(str(base)) or not target.is_file():
        raise Http404
    return FileResponse(open(target, "rb"), content_type="application/pdf",
                        filename=target.name)


@staff_member_required
def track_page(request):
    """第⑤步 追踪回填:SPD 逐箱填单号 / LTL 填主运单号。"""
    from . import track_ops

    plan = (request.GET.get("plan") or request.POST.get("plan") or "").strip()
    msg, err = "", ""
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
                    boxes = [{"box_id": b.get("boxId") or b.get("shipmentBoxId") or "",
                              "tracking": b.get("trackingId") or ""}
                             for b in (data or []) if (b.get("boxId") or b.get("shipmentBoxId"))]
                    if berr and not boxes:
                        err = err or f"{sh['fba']} 读箱失败: {berr}"
                rows.append({**sh, "boxes": boxes})

            if request.method == "POST":
                if not _can_write(request.user):
                    err = "只读账号无写权限"
                else:
                    freight = (request.POST.get("freight_bill") or "").strip()
                    ship = rows[0] if rows else None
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
        fname = (request.POST.get("file") or "").strip()
        who = (request.POST.get("by") or request.user.username).strip()
        if not _can_write(request.user):
            verify_msg = "只读账号无写权限"
        elif fname:
            verify_msg = _run_cmd("invoice_verify", file=str(
                _P(settings.BASE_DIR) / "data" / "forms" / fname), by=who).strip()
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
                  {"plan": plan, "groups": groups, "verify_msg": verify_msg,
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
