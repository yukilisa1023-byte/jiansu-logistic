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

INBOX = Path(settings.BASE_DIR) / "data" / "quote_inbox"


@staff_member_required
def index(request):
    error = ""
    message = ""
    if request.method == "POST":
        f = request.FILES.get("file")
        country = (request.POST.get("country") or "").strip().upper()
        if not f:
            error = "没选文件"
        else:
            INBOX.mkdir(parents=True, exist_ok=True)
            path = INBOX / f"{timezone.now():%Y%m%d_%H%M%S}_{f.name}"
            with open(path, "wb") as out:
                for chunk in f.chunks():
                    out.write(chunk)
            try:
                n = import_workbook(path, country)
                message = f"{f.name}: 导入 {n} 条报价"
            except Exception as e:  # xls 等暂不自动解析,先存档
                QuoteSource.objects.update_or_create(
                    ref=str(path.resolve()),
                    defaults={"kind": "excel", "note": f.name})
                if path.suffix.lower() == ".xls":
                    message = f"{f.name}: 已存档(xls 暂不自动解析)"
                else:
                    error = f"{f.name}: {e}"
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
    clusters, cross = [], []
    if country and product:
        rows = tier_rows(country, product)
        clusters = _decorate(cluster(rows))
        cross = _decorate(cross_clusters(rows))
    return render(request, "quotes/tiers.html", {
        "country": country, "product": product, "products": products,
        "clusters": clusters, "cross": cross,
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
    if ref and QuoteSource.objects.filter(ref=ref).exists():
        return JsonResponse({"ok": True, "duplicate": True, "message": "已处理过"})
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

    file_name = Path(str(data.get("file_name") or "")).name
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
    path = INBOX / f"{timezone.now():%Y%m%d_%H%M%S}_{safe_mid or 'bot'}_{file_name}"
    path.write_bytes(raw)
    try:
        n = import_workbook(path, country, kind="bot",
                            ref=ref or str(path.resolve()),
                            note=note or file_name)
        return JsonResponse({"ok": True, "message": f"导入 {n} 条", "quotes": n,
                             "path": str(path)})
    except Exception as e:
        QuoteSource.objects.update_or_create(
            ref=ref or str(path.resolve()),
            defaults={"kind": "bot", "note": note or file_name})
        if ext == ".xls":
            return JsonResponse({"ok": True, "message": "xls 已存档", "quotes": 0,
                                 "path": str(path)})
        return JsonResponse({"ok": False, "error": str(e)}, status=400)
