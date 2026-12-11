"""排名表新鲜度:检测源目录里哪些国家的排名表与库不一致(未重导)。"""
import hashlib
import os
from pathlib import Path

from .models import QuoteSource
from .raw_common import COUNTRY_TOKENS

RANKING_COUNTRIES = ("DE", "FR", "GB", "ES")
MARKER = "物流渠道产品经济性排名"


def ranking_files(root: Path | None = None) -> dict[str, Path]:
    """目录下每个国家取最新的一份排名表;目录没配置/不存在返回空。"""
    if root is None:
        raw = (os.environ.get("QUOTE_RANKING_DIR") or "").strip()
        root = Path(raw) if raw else None
    if not root or not root.is_dir():
        return {}
    latest: dict[str, Path] = {}
    for f in root.glob("*.xlsx"):
        if f.name.startswith("~$") or MARKER not in f.name:
            continue
        code = next((c for name, c in COUNTRY_TOKENS.items() if name in f.name), "")
        if code not in RANKING_COUNTRIES:
            continue
        if code not in latest or f.stat().st_mtime > latest[code].stat().st_mtime:
            latest[code] = f
    return latest


def stale_countries() -> list[str]:
    """文件内容与已导入的 sha256 不一致(或从未导入)的国家。"""
    stale = []
    for code, f in sorted(ranking_files().items()):
        src = QuoteSource.objects.filter(ref=str(f.resolve())).first()
        if not src:                      # 旧文件路径变了也按未导入提醒
            stale.append(code)
            continue
        if hashlib.sha256(f.read_bytes()).hexdigest() != src.sha256:
            stale.append(code)
    return stale
