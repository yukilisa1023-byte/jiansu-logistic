import sqlite3
from pathlib import Path

from django.test import SimpleTestCase

from unittest.mock import patch

from django.core.management.base import CommandError

from .management.commands.db_backup import backup_db, last_backup_mtime


class DbBackupTest(SimpleTestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        self.src = self.tmp / "src.sqlite3"
        conn = sqlite3.connect(self.src)
        try:
            conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO t (v) VALUES ('quotes-only-copy')")
            conn.commit()
        finally:
            conn.close()
        self.out = self.tmp / "backups"

    def test_backup_copies_data(self) -> None:
        dst, removed = backup_db(keep=2, out_dir=self.out, source=self.src)
        self.assertTrue(dst.exists())
        self.assertEqual(removed, 0)
        conn = sqlite3.connect(dst)
        try:
            self.assertEqual(conn.execute("SELECT v FROM t").fetchone()[0],
                             "quotes-only-copy")
        finally:
            conn.close()

    def test_keeps_latest_n(self) -> None:
        for _ in range(4):
            backup_db(keep=2, out_dir=self.out, source=self.src)
        self.assertEqual(len(list(self.out.glob("db-*.sqlite3"))), 2)

    def test_last_backup_mtime_follows_new_backup(self) -> None:
        self.assertIsNone(last_backup_mtime(self.out))
        backup_db(keep=2, out_dir=self.out, source=self.src)
        self.assertIsNotNone(last_backup_mtime(self.out))

    def test_bad_backup_deleted(self) -> None:
        with patch("jiansu_logistics.lingxing.management.commands.db_backup.quick_check",
                   return_value=False):
            with self.assertRaisesMessage(CommandError, "校验失败"):
                backup_db(keep=2, out_dir=self.out, source=self.src)
        self.assertEqual(list(self.out.glob("db-*.sqlite3")), [])

    def test_missing_source_errors(self) -> None:
        with self.assertRaisesMessage(Exception, "不存在"):
            backup_db(keep=2, out_dir=self.out, source=self.tmp / "nope.sqlite3")
