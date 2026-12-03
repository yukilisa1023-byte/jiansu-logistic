"""把网页/Bot 收到的报价文件同步回货代源表目录。

目录来自环境变量 QUOTE_SOURCE_DIR;未配置时不同步(不报错)。
同名不同内容不覆盖原源表,改名加时间戳,避免丢历史版本。
"""
import hashlib
import os
import shutil
from datetime import datetime
from pathlib import Path


def source_dir() -> Path | None:
    raw = (os.environ.get("QUOTE_SOURCE_DIR") or "").strip()
    return Path(raw) if raw else None


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sync_to_source(src: Path, file_name: str = "") -> tuple[Path | None, str | None]:
    """复制到源表目录;返回 (目标路径, 错误串)。
    未配置目录 = (None, None);出错只报不影响入库。"""
    root = source_dir()
    if root is None:
        return None, None
    if not root.is_dir():
        return None, f"QUOTE_SOURCE_DIR 不存在: {root}"
    name = Path(file_name or src.name).name
    safe = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in name).strip() or src.name
    target = root / safe
    try:
        if target.exists() and _sha(target) == _sha(src):
            return target, None       # 同内容已存在,不重复写
        if target.exists():           # 同名不同内容:保留原文件,加时间戳
            stem, suffix = target.stem, target.suffix
            target = root / f"{stem}_{datetime.now():%Y%m%d-%H%M%S-%f}{suffix}"
        tmp = target.with_name(target.name + ".tmp")
        shutil.copyfile(src, tmp)
        os.replace(tmp, target)
        return target, None
    except OSError as e:
        return None, f"同步源表失败: {e}"
