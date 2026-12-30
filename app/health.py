"""Docker health check: database can be read and is structurally sound."""

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def check(path,backup_dir=None,heartbeat_path=None,max_heartbeat_age=180):
    if not Path(path).is_file():
        raise ValueError("Database file is missing")
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as conn:
        if conn.execute("PRAGMA quick_check").fetchone()[0]!="ok":
            raise ValueError("Database integrity check failed")
        for table in ("users","history","deliveries"):
            conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
    if backup_dir:
        snapshots=list(Path(backup_dir).glob("daily-????-??-??.sqlite3"))
        if not snapshots or time.time()-max(item.stat().st_mtime for item in snapshots)>48*3600:
            raise ValueError("A recent backup is missing")
    if heartbeat_path:
        hb=Path(heartbeat_path)
        if not hb.is_file() or time.time()-hb.stat().st_mtime>max_heartbeat_age:
            raise ValueError("Polling heartbeat is stale or missing")


if __name__=="__main__":
    try:
        db_path=os.environ.get("DATABASE_PATH","data/bot.sqlite3")
        hb_default=db_path+".heartbeat"
        hb_path=hb_default if (os.environ.get("HEARTBEAT_REQUIRED","").lower()=="true" or Path(hb_default).is_file()) else None
        check(db_path,os.environ.get("BACKUP_DIR"),heartbeat_path=hb_path)
    except (OSError,sqlite3.Error,ValueError):
        raise SystemExit(1) from None
