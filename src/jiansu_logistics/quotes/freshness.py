"""排名表新鲜度:检测源目录里哪些国家的排名表与库不一致(未重导)。"""
import hashlib
import os
import re
from pathlib import Path

from .models import QuoteSource
from .raw_common import COUNTRY_TOKENS

RANKING_COUNTRIES = ("DE", "FR", "GB", "ES")   # IT 无独立排名表,不监控
MARKER = "物流渠道产品经济性排名"
DATE_RE = re.compile(r"(\d{8})")


def _sort_key(f: Path) -> tuple[int, float, str]:
    """文件名里的日期优先,再按 mtime/文件名。拷贝保留旧时间戳时也能选中新表。"""
    m = DATE_RE.search(f.stem)
    try:
        mtime = f.stat().st_mtime
    except OSError:
        mtime = 0.0
    return (int(m.group(1)) if m else 0, mtime, f.name)


def ranking_files(root: Path | None = None) -> dict[str, Path]:
    """目录下每个国家取最新的一份排名表;目录没配置/不存在返回空。"""
    if root is None:
        raw = (os.environ.get("QUOTE_RANKING_DIR") or "").strip()
        root = Path(raw) if raw else None
    if not root or not root.is_dir():
        return {}
    latest: dict[str, Path] = {}
    try:
        files = list(root.glob("*.xlsx"))
    except OSError:
        return {}
    for f in files:
        if f.name.startswith("~$") or MARKER not in f.name:
            continue
        code = next((c for name, c in COUNTRY_TOKENS.items() if name in f.name), "")
        if code not in RANKING_COUNTRIES:
            continue
        if code not in latest or _sort_key(f) > _sort_key(latest[code]):
            latest[code] = f
    return latest


def stale_countries() -> list[str]:
    """文件内容与已导入的 sha256 不一致(或从未导入)的国家。

    页面每次渲染都会调用,任何文件 IO 错误都不能冒出去把报价页打成 500。
    """
    files = ranking_files()
    if not files:
        return []
    refs: dict[str, str] = {}
    try:
        for code, f in files.items():
            refs[str(f.resolve())] = code
    except OSError:
        return []
    sources = {s.ref: s for s in QuoteSource.objects.filter(ref__in=refs)}
    stale = []
    for ref, code in sorted(refs.items(), key=lambda kv: kv[1]):
        src = sources.get(ref)
        if not src:                      # 旧文件路径变了也按未导入提醒
            stale.append(code)
            continue
        try:
            digest = hashlib.sha256(Path(ref).read_bytes()).hexdigest()
        except OSError:                  # 文件被占用/共享断开:提示重导,不报 500
            stale.append(code)
            continue
        if digest != src.sha256:
            stale.append(code)
    return stale
