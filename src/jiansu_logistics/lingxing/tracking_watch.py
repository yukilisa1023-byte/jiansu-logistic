"""批量查活跃待追踪计划的货代逐箱码(只读),结果缓存 data/track_watch.json。

给统筹起始台/追踪页一个总览:哪些计划的货代已经出码、哪些还没下单/没出码。
"""
import datetime
import json
from pathlib import Path

from django.conf import settings

from .status import TRACK_STAGES, plan_stages
from .tracking_pull import pull_plan

CACHE = Path(settings.BASE_DIR) / "data" / "track_watch.json"


def watch(days: int = 14) -> dict:
    rows = []
    for r in plan_stages(50, days=days):
        if r["stage"] not in TRACK_STAGES:
            continue
        fbas = [x for x in (r.get("fba") or "").split(",") if x]
        if not fbas:
            continue
        pulled = pull_plan(r["plan"], fbas)
        for fba, info in pulled.items():
            rows.append({
                "plan": r["plan"], "fba": fba,
                "site": info.get("site") or "", "sn": info.get("sn") or "",
                "ready": len(info.get("pairs") or {}),
                "total": info.get("n_boxes") or 0,
                "error": info.get("error") or "",
            })
    data = {"ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "days": days, "rows": rows}
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                         encoding="utf-8")
    except OSError:
        pass  # 缓存写不了不影响本页展示
    return data


def load() -> dict:
    try:
        data = json.loads(CACHE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"ts": "", "rows": []}
