"""SQLite 备份:用 sqlite3 backup API(WAL 下也一致),保留最近 N 份。

自检页的 auto-sync 状态会显示最近一次备份结果。数据库切 Postgres 后此命令报错。
"""
import datetime
import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


def sqlite_source() -> Path:
    db = settings.DATABASES["default"]
    if "sqlite" not in (db.get("ENGINE") or ""):
        raise CommandError("只支持 SQLite;当前数据库不是 SQLite,请用数据库自带备份")
    name = str(db.get("NAME") or "")
    if not name or name == ":memory:" or name.startswith("file:"):
        raise CommandError(f"当前数据库不是磁盘文件({name or '-'}),不能备份")
    path = Path(name)
    return path if path.is_absolute() else Path(settings.BASE_DIR) / path


def backup_dir(out_dir=None) -> Path:
    return Path(out_dir) if out_dir else Path(settings.BASE_DIR) / "data" / "backups"


def last_backup_mtime(out_dir=None) -> float | None:
    """最近一份备份的 mtime(秒);没有返回 None。"""
    files = sorted(backup_dir(out_dir).glob("db-*.sqlite3"))
    return files[-1].stat().st_mtime if files else None


def quick_check(path) -> bool:
    """SQLite 完整性自检;返回 True=ok。"""
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
    except sqlite3.DatabaseError:
        return False
    finally:
        conn.close()
    return bool(row) and str(row[0]).lower() == "ok"


def backup_db(keep: int = 14, out_dir=None, source=None) -> tuple[Path, int]:
    """复制一份一致快照到 out_dir,删掉超出 keep 的旧份;返回 (路径, 删除数)。"""
    src = Path(source) if source else sqlite_source()
    if not src.exists():
        raise CommandError(f"数据库文件不存在: {src}")
    out = backup_dir(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    dst = out / f"db-{stamp}.sqlite3"
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    if not quick_check(dst):
        dst.unlink(missing_ok=True)
        raise CommandError(f"备份校验失败,已删除坏文件: {dst.name}")
    removed = 0
    if keep > 0:
        for old in sorted(out.glob("db-*.sqlite3"))[:-keep]:
            old.unlink(missing_ok=True)
            removed += 1
    return dst, removed


class Command(BaseCommand):
    help = "备份 SQLite 数据库到 data/backups,保留最近 N 份"

    def add_arguments(self, parser):
        parser.add_argument("--keep", type=int, default=14, help="保留份数,默认 14")
        parser.add_argument("--out", default="", help="备份目录,默认 data/backups")

    def handle(self, *args, keep: int, out: str, **opts):
        dst, removed = backup_db(keep=keep, out_dir=out or None)
        size = dst.stat().st_size / 1024 / 1024
        self.stdout.write(self.style.SUCCESS(
            f"备份完成: {dst} ({size:.1f} MB)" + (f",清理旧份 {removed}" if removed else "")))
