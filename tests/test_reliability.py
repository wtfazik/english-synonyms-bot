import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.backup import backup_once
from app.db import DB
from app.health import check


class ReliabilityTests(unittest.TestCase):
    def test_sqlite_snapshot_is_readable_and_preserves_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            live=Path(directory)/"data"/"bot.sqlite3"
            db=DB(str(live),[42])
            db.update(42,levels="B1,C1",timezone="Europe/Moscow")
            backup_dir=Path(directory)/"backups"
            snapshot=backup_once(db.conn,backup_dir,"2026-12-27")
            check(live,backup_dir)
            with closing(sqlite3.connect(snapshot)) as restored:
                self.assertEqual(restored.execute("PRAGMA quick_check").fetchone()[0],"ok")
                self.assertEqual(restored.execute("PRAGMA journal_mode").fetchone()[0],"delete")
                self.assertEqual(restored.execute("SELECT levels FROM users WHERE id=42").fetchone()[0],"B1,C1")
            with closing(sqlite3.connect(snapshot)) as existing:
                existing.execute("PRAGMA journal_mode=WAL")
            self.assertEqual(backup_once(db.conn,backup_dir,"2026-12-27"),snapshot)
            with closing(sqlite3.connect(snapshot)) as restored:
                self.assertEqual(restored.execute("PRAGMA journal_mode").fetchone()[0],"delete")
            db.conn.close()

    def test_health_fails_without_database_or_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                check(Path(directory)/"missing.sqlite3")
            db=DB(str(Path(directory)/"bot.sqlite3"),[42])
            with self.assertRaises(ValueError):
                check(Path(directory)/"bot.sqlite3",Path(directory)/"empty")
            db.conn.close()


if __name__=="__main__":
    unittest.main()
