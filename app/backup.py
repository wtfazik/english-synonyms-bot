"""Daily SQLite snapshot on a separate mounted disk."""

import asyncio
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


log=logging.getLogger(__name__)


def backup_once(connection, directory, today=None):
    directory=Path(directory)
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    day=today or datetime.now(timezone.utc).date().isoformat()
    target=directory/f"daily-{day}.sqlite3"
    if target.exists():
        with closing(sqlite3.connect(target,timeout=5)) as snapshot:
            if snapshot.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
                snapshot.execute("PRAGMA journal_mode=DELETE")
            if snapshot.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                raise ValueError("Existing backup integrity check failed")
        return target
    temporary=directory/f"daily-{day}.sqlite3.tmp"
    with closing(sqlite3.connect(temporary)) as snapshot:
        connection.backup(snapshot)
        snapshot.execute("PRAGMA journal_mode=DELETE")
        if snapshot.execute("PRAGMA quick_check").fetchone()[0]!="ok":
            raise ValueError("Backup integrity check failed")
    os.chmod(temporary,0o600)
    temporary.replace(target)
    for previous in directory.glob("daily-????-??-??.sqlite3"):
        if previous.name < f"daily-{day}":
            try:
                age=(datetime.fromisoformat(day).date()-datetime.fromisoformat(previous.stem[6:]).date()).days
            except ValueError:
                continue
            if age>14:
                previous.unlink()
    return target


async def run_backups(connection,directory):
    while True:
        try:
            backup_once(connection,directory)
        except (OSError,sqlite3.Error,ValueError) as error:
            log.warning("Database backup failed: %s",type(error).__name__)
        await asyncio.sleep(3600)
