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

from .analysis import econ_sections, tier_clusters
from .freshness import stale_countries
from .importers import import_workbook
from .models import Quote, QuoteSource

from jiansu_logistics.audit.models import log_action  # noqa: E402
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
            log_action("quotes.import", target=_safe_name(f.name),
                       detail=(message or error)[:500],
                       after={"ok": not error},
                       actor=request.user.get_username())
    return render(request, "quotes/index.html", {
        "error": error,
        "message": message,
        "sources": QuoteSource.objects.order_by("-captured_at")[:20],
        "n_quote": Quote.objects.count(),
        "n_source": QuoteSource.objects.count(),
        "stale_quotes": stale_countries(),
    })


def _workbook_countries() -> list[str]:
    """有产品分表的国家:四国工作簿顺序在前,其余有数据的国家追加。"""
    have = set(Quote.objects.exclude(product="")
               .values_list("country", flat=True).distinct())
    ordered = [c for c in ("DE", "FR", "GB", "ES") if c in have]
    return ordered + sorted(have - set(ordered))


def _country_products(country: str) -> list[str]:
    if not country:
        return []
    return list(Quote.objects.filter(country=country).exclude(product="")
                .values_list("product", flat=True).distinct().order_by("product"))


def _has_generic(country: str) -> bool:
    return bool(country and Quote.objects.filter(country=country, product="").exists())


def _pick(country: str, product: str) -> tuple[str, str, list, list, bool]:
    countries = _workbook_countries()
    country = (country or (countries[0] if countries else "")).upper()
    if country not in countries:
        country = countries[0] if countries else ""
    products = _country_products(country)
    generic = _has_generic(country)
    requested = (product or "").strip()
    if requested == "通用":
        product = "" if generic else (products[0] if products else "")
    elif requested in products:
        product = requested
    else:
        product = products[0] if products else ""
    return country, product, countries, products, generic


@staff_member_required
def compare(request):
    """经济性排名(对齐「物流渠道产品经济性排名」工作簿)。"""
    country, product, countries, products, generic = _pick(
        request.GET.get("country") or "", request.GET.get("product") or "")
    sections = econ_sections(country, product) if country and (product or generic) else []
    return render(request, "quotes/compare.html", {
        "country": country, "product": product, "countries": countries,
        "products": products, "generic": generic, "sections": sections,
        "stale_quotes": stale_countries()})


@staff_member_required
def tiers(request):
    """时效分层(对齐「物流时效性对比」工作簿)。"""
    country, product, countries, products, generic = _pick(
        request.GET.get("country") or "", request.GET.get("product") or "")
    clusters, cross, unknown = ([], [], [])
    if country and (product or generic):
        clusters, cross, unknown = tier_clusters(country, product)
        if unknown:
            clusters = clusters + [{"label": "未知时效(源表没写)", "rows": unknown}]
    return render(request, "quotes/tiers.html", {
        "country": country, "product": product, "countries": countries,
        "products": products, "generic": generic,
        "clusters": clusters, "cross": cross,
        "stale_quotes": stale_countries()})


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
    from jiansu_logistics.quotes.raw_common import COUNTRY_TOKENS

    wh_map = warehouses_by_country()
    raw_country = (request.GET.get("country") or "").strip()
    country = COUNTRY_TOKENS.get(raw_country, raw_country.upper())
    bad_country = ""
    if country and country not in ("DE", "FR", "GB", "ES", "IT"):
        bad_country, country = country, ""
    # 业务只做这五国
    country_choices = [{"code": "DE", "name": "德国"},
                       {"code": "FR", "name": "法国"},
                       {"code": "GB", "name": "英国"},
                       {"code": "ES", "name": "西班牙"},
                       {"code": "IT", "name": "意大利"}]
    products = list(Quote.objects.filter(country=country).exclude(product="")
                    .values_list("product", flat=True).distinct().order_by("product")
                    ) if country else []
    has_generic = bool(country and Quote.objects.filter(
        country=country, product="").exists())
    product_sel = (request.GET.get("product") or "").strip()
    # 默认全部产品;之前默认第一个产品会把通用货代表渠道全过滤掉
    allowed = ["__all__"] + products + (["通用"] if has_generic else [])
    if product_sel not in allowed:
        product_sel = "__all__" if (products or has_generic) else ""
    product_arg = ("__all__" if product_sel == "__all__"
                   else "通用" if product_sel == "通用" else product_sel)
    ctx = {"country": country,
           "weight": (request.GET.get("weight") or "").strip(),
           "days": (request.GET.get("days") or "").strip(),
           "mode": (request.GET.get("mode") or "").strip(),
           "tax": (request.GET.get("tax") or "").strip(),
           "product": product_arg, "product_sel": product_sel,
           "products": products, "has_generic": has_generic,
           "warehouse": (request.GET.get("warehouse") or "").strip(),
           "top": (request.GET.get("top") or "5").strip(),
           "wh_map": wh_map, "country_choices": country_choices,
           "out": "", "error": (f"只支持德/法/英/西/意,不支持 {bad_country}"
                                if bad_country else ""),
           "stale_quotes": stale_countries()}
    if ctx["country"] and ctx["weight"]:
        buf = _io.StringIO()
        try:
            kw = {"country": ctx["country"],
                  "weight": float(ctx["weight"] or 0) or 0.0,
                  "days": int(ctx["days"] or 0), "mode": ctx["mode"],
                  "product": "" if ctx["product"] == "__all__" else ctx["product"],
                  "tax": ctx["tax"],
                  "warehouse": ctx["warehouse"], "top": int(ctx["top"] or 5)}
            call_command("logistics_preview", stdout=buf, stderr=buf, **kw)
            ctx["out"] = buf.getvalue()
        except CommandError as e:
            ctx["error"] = str(e)
        except ValueError as e:
            ctx["error"] = f"参数不是数字: {e}"
        except Exception as e:  # noqa: BLE001
            ctx["error"] = f"{e.__class__.__name__}: {e}"
    elif ctx["country"]:
        # 不填重量:直接给报价价格段(20/50/100KG)
        from .analysis import econ_sections

        if ctx["product_sel"] == "__all__":
            chosen = None          # 全部产品(含通用渠道)
        elif ctx["product_sel"] == "通用":
            chosen = ""
        elif ctx["product_sel"]:
            chosen = ctx["product_sel"]
        else:
            chosen = "" if has_generic else (products[0] if products else "")
        try:
            max_days = int(ctx["days"]) if ctx["days"] else 0
        except ValueError:
            ctx["error"] = "最晚天数必须是整数"
            return render(request, "quotes/preview.html", ctx)

        def _tax_key(value: str) -> str:
            return (value or "").replace("/", "").replace(" ", "")

        def _apply(secs: list) -> list:
            out = []
            for sec in secs:
                rows = [r for r in sec["rows"]
                        if (not ctx["mode"] or r["mode"] == ctx["mode"])
                        and (not ctx["tax"]
                             or _tax_key(r["tax"]) == _tax_key(ctx["tax"]))
                        # 时效未知(hi=None)不能按最晚天数删;标「未知时效」交给运营判断
                        and (not max_days
                             or r["hi"] is None or r["hi"] <= max_days)]
                if rows:
                    out.append({**sec, "rows": rows, "n": len(rows)})
            return out

        sections = econ_sections(ctx["country"], chosen)
        filtered = _apply(sections)
        fallback_note = ""
        if max_days:
            unknown = sum(1 for s in filtered for r in s["rows"]
                          if r["hi"] is None)
            if unknown:
                fallback_note = (f"含 {unknown} 条时效未知渠道,"
                                 f"未按最晚 {max_days} 天过滤")
        if not filtered and chosen is not None:
            # 当前产品筛选无结果:在该国家其它产品 sheet 里找,命中再切
            for p in products:
                if p == chosen:
                    continue
                secs = econ_sections(ctx["country"], p)
                got = _apply(secs)
                if got:
                    fallback_note = (f"「{ctx['product_sel'] or '通用渠道'}」没有符合"
                                     f"条件的渠道,已切到「{p}」")
                    chosen, sections, filtered = p, secs, got
                    ctx["product_sel"] = p
                    break
        if not filtered and sections:
            conds = []
            if ctx["mode"]:
                conds.append(f"方式={ctx['mode']}")
            if ctx["tax"]:
                conds.append(f"税制={ctx['tax']}")
            if max_days:
                conds.append(f"最晚 {max_days} 天")
            ctx["empty_note"] = ("没有符合筛选的渠道(" + "、".join(conds) +
                                 "),放宽条件再试")
        ctx["filter_note"] = fallback_note
        ctx["sections"] = filtered
        ctx["preview_product"] = ("全部产品(含通用渠道)" if chosen is None
                                 else chosen or "通用渠道")
    return render(request, "quotes/preview.html", ctx)
