import base64
import json
import os
import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .analysis import _ranks, candidates, cluster, cross_clusters, tier_rows
from .importers import import_workbook
from .models import Quote, QuoteSource
from .source_sync import sync_to_source

INBOX = Path(settings.BASE_DIR) / "data" / "quote_inbox"


def _safe_name(name: str) -> str:
    """上传文件名只留 basename + 去掉 Windows 非法字符,防路径/超长。"""
    base = Path(str(name or "")).name
    cleaned = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in base).strip()
    return (cleaned or "upload.xlsx")[:120]


@staff_member_required
def index(request):
    error = ""
    message = ""
    if request.method == "POST":
        f = request.FILES.get("file")
        country = (request.POST.get("country") or "").strip().upper()
        f_name = _safe_name(f.name) if f else ""
        if not f:
            error = "没选文件"
        elif Path(f_name).suffix.lower() not in ALLOWED_EXT:
            error = "只收 xlsx/xls"
        elif f.size > MAX_UPLOAD:
            error = "文件超过 20MB"
        else:
            INBOX.mkdir(parents=True, exist_ok=True)
            path = INBOX / f"{timezone.now():%Y%m%d_%H%M%S_%f}_{f_name}"
            with open(path, "wb") as out:
                for chunk in f.chunks():
                    out.write(chunk)
            import hashlib as _h
            sha = _h.sha256(path.read_bytes()).hexdigest()
            synced, sync_err = sync_to_source(path, f_name)
            try:
                rep = import_workbook(path, country, ref=f"upload:{sha}")
                QuoteSource.objects.filter(ref=f"upload:{sha}").update(
                    synced_path=str(synced) if synced else "")
                message = (f"{f.name}: 解析={rep['parser']} 渠道={rep['channels']} "
                           f"报价行={rep['written']}(源行 {rep['rows']}, 跳过 {rep['skipped']})")
            except Exception as e:  # 解析不了就存档,留 sha + 文件副本,可补解析
                QuoteSource.objects.update_or_create(
                    ref=f"archive:{sha}",
                    defaults={"kind": "excel", "sha256": sha,
                              "synced_path": str(synced) if synced else "",
                              "note": f"{f.name} -> {path}"})
                if path.suffix.lower() == ".xls":
                    message = f"{f.name}: 已存档(xls 暂不自动解析,sha {sha[:10]})"
                else:
                    error = f"{f.name}: {e}"
            sync_note = (f"源表未同步: {sync_err}" if sync_err
                         else (f"已同步源表 {synced.name}" if synced else ""))
            message = ";".join(x for x in (message, sync_note) if x)
    return render(request, "quotes/index.html", {
        "error": error,
        "message": message,
        "sources": QuoteSource.objects.order_by("-captured_at")[:20],
        "n_quote": Quote.objects.count(),
        "n_source": QuoteSource.objects.count(),
    })


@staff_member_required
def compare(request):
    country = (request.GET.get("country") or "").upper()
    weight_s = (request.GET.get("weight") or "").strip()
    mode = (request.GET.get("mode") or "").strip()
    product = (request.GET.get("product") or "").strip()
    rows, error = [], ""
    if country and weight_s:
        try:
            weight = float(weight_s)
            rows = list(candidates(country, weight, mode, product, 80))
        except ValueError:
            error = "计费重必须是数字"
    elif request.GET:
        error = "国家、计费重必填"
    return render(request, "quotes/compare.html", {
        "country": country, "weight": weight_s, "mode": mode,
        "product": product, "rows": rows, "error": error,
        "modes": Quote.MODE_CHOICES,
    })


def _decorate(groups):
    for c in groups:
        r = {w: _ranks([x.get(f"p{w}") for x in c["rows"]]) for w in (20, 50, 100)}
        for x in c["rows"]:
            for w in (20, 50, 100):
                x[f"r{w}"] = r[w].get(x.get(f"p{w}"))
    return groups


@staff_member_required
def tiers(request):
    country = (request.GET.get("country") or "").upper()
    product = (request.GET.get("product") or "").strip()
    products = list(Quote.objects.filter(country=country).exclude(product="")
                    .values_list("product", flat=True).distinct().order_by("product")
                    ) if country else []
    has_generic = bool(country and Quote.objects.filter(country=country, product="").exists())
    clusters, cross = [], []
    if country:
        rows = tier_rows(country, product)
        known = [r for r in rows if r["lo"] is not None]
        unknown = [r for r in rows if r["lo"] is None]
        clusters = _decorate(cluster(known))
        cross = _decorate(cross_clusters(known))
        if unknown:
            clusters = clusters + _decorate([
                {"label": "未知时效(源表没写)", "rows": unknown}])
    return render(request, "quotes/tiers.html", {
        "country": country, "product": product, "products": products,
        "clusters": clusters, "cross": cross, "has_generic": has_generic,
    })


MAX_UPLOAD = 20 * 1024 * 1024
ALLOWED_EXT = {".xlsx", ".xls"}


@csrf_exempt
@require_POST
def bot(request):
    """AstrBot webhook:文本/Excel(base64) → QuoteSource + Quote。

    Header: X-Bot-Token = WECHAT_BOT_TOKEN。JSON:
      {sender, message_id, text, file_name, file_b64, country}
    message_id 相同视为重复,幂等返回。
    """
    token = os.environ.get("WECHAT_BOT_TOKEN", "")
    given = (request.headers.get("X-Bot-Token")
             or request.META.get("HTTP_AUTHORIZATION", "").removeprefix("Bearer ").strip())
    if not token or not secrets.compare_digest(given, token):
        return JsonResponse({"ok": False, "error": "token 不对"}, status=403)
    try:
        data = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "请求体不是 JSON"}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"ok": False, "error": "请求体必须是对象"}, status=400)

    mid = str(data.get("message_id") or "").strip()
    ref = f"bot:{mid}" if mid else ""
    old_src = QuoteSource.objects.filter(ref=ref).first() if ref else None
    if old_src and (not old_src.sha256                     # 文本消息:已有记录即重复
                    or Quote.objects.filter(source=old_src).exists()):
        return JsonResponse({"ok": True, "duplicate": True, "message": "已处理过"})
    # 有 sha 但没 Quote = 上次导入失败,允许同一 message_id 重试
    sender = str(data.get("sender") or data.get("sender_id") or "")
    text = str(data.get("text") or "").strip()
    note = f"{sender} {text}".strip()[:500]
    b64 = data.get("file_b64") or ""
    if not b64:
        if not text:
            return JsonResponse({"ok": False, "error": "空消息"}, status=400)
        QuoteSource.objects.create(kind="bot", ref=ref or timezone.now().isoformat(),
                                   note=note or "(文本)")
        return JsonResponse({"ok": True, "message": "文本已存档", "quotes": 0})

    file_name = _safe_name(str(data.get("file_name") or ""))
    ext = Path(file_name).suffix.lower()
    if ext not in ALLOWED_EXT:
        return JsonResponse({"ok": False, "error": "只收 xlsx/xls"}, status=400)
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return JsonResponse({"ok": False, "error": "file_b64 解码失败"}, status=400)
    if len(raw) > MAX_UPLOAD:
        return JsonResponse({"ok": False, "error": "文件超过 20MB"}, status=413)

    country = str(data.get("country") or "").strip().upper()
    INBOX.mkdir(parents=True, exist_ok=True)
    safe_mid = "".join(c for c in mid if c.isalnum() or c in "-_")[:40]
    path = INBOX / f"{timezone.now():%Y%m%d_%H%M%S_%f}_{safe_mid or 'bot'}_{file_name}"
    path.write_bytes(raw)
    synced, sync_err = sync_to_source(path, file_name)
    try:
        sha = __import__("hashlib").sha256(path.read_bytes()).hexdigest()
        rep = import_workbook(path, country, kind="bot",
                              ref=ref or f"bot:{mid}",
                              note=note or file_name)
        QuoteSource.objects.filter(ref=ref or f"bot:{mid}").update(
            synced_path=str(synced) if synced else "")
        return JsonResponse({"ok": True,
                             "message": f"解析={rep['parser']} 渠道={rep['channels']} "
                                        f"报价行={rep['written']}"
                                        + (f";已同步源表 {synced.name}" if synced else "")
                                        + (f";源表未同步: {sync_err}" if sync_err else ""),
                             "quotes": rep["written"], "path": str(path),
                             "synced_path": str(synced) if synced else "",
                             "sync_error": sync_err or ""})
    except Exception as e:
        sha = __import__("hashlib").sha256(path.read_bytes()).hexdigest()
        QuoteSource.objects.update_or_create(
            ref=ref or f"bot:{mid}",
            # .xls 只存档不解:sha 留空,重复 message_id 才不会被当失败反复重导
            defaults={"kind": "bot", "sha256": "" if ext == ".xls" else sha,
                      "note": note or file_name,
                      "synced_path": str(synced) if synced else ""})
        if ext == ".xls":
            return JsonResponse({"ok": True, "message": "xls 已存档", "quotes": 0,
                                 "path": str(path)})
        return JsonResponse({"ok": False, "error": str(e)}, status=400)


@staff_member_required
def preview(request):
    """第⓪步 物流预览:国家+重量(+仓/方式/时效/税制)→ 候选渠道建议(只读)。"""
    import io as _io
    from django.core.management import call_command
    from django.core.management.base import CommandError
    from jiansu_logistics.lingxing.warehouses import warehouses_by_country

    wh_map = warehouses_by_country()
    ctx = {"country": (request.GET.get("country") or "").strip().upper(),
           "weight": (request.GET.get("weight") or "").strip(),
           "days": (request.GET.get("days") or "").strip(),
           "mode": (request.GET.get("mode") or "").strip(),
           "tax": (request.GET.get("tax") or "").strip(),
           "product": (request.GET.get("product") or "").strip(),
           "warehouse": (request.GET.get("warehouse") or "").strip(),
           "top": (request.GET.get("top") or "5").strip(),
           "wh_map": wh_map, "out": "", "error": ""}
    if ctx["country"] or ctx["weight"]:
        buf = _io.StringIO()
        try:
            kw = {"country": ctx["country"],
                  "weight": float(ctx["weight"] or 0) or 0.0,
                  "days": int(ctx["days"] or 0), "mode": ctx["mode"],
                  "product": ctx["product"], "tax": ctx["tax"],
                  "warehouse": ctx["warehouse"], "top": int(ctx["top"] or 5)}
            call_command("logistics_preview", stdout=buf, stderr=buf, **kw)
            ctx["out"] = buf.getvalue()
        except (CommandError, ValueError) as e:
            ctx["error"] = f"参数不是数字或不合规: {e}"
        except Exception as e:  # noqa: BLE001
            ctx["error"] = f"{e.__class__.__name__}: {e}"
    return render(request, "quotes/preview.html", ctx)
