"""Prove that a backup can be restored: load it into a throwaway database and count.

The same steps as a real restore, up to the point where the live database would be
replaced. The panel and its database are not touched.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

from app.config import WORK_DIR
from app.services import db_copy
from app.services.panel_import.source_db import dump_engine, is_sqlite, open_file

_TEST_LOCK = threading.Lock()


class RestoreTestFailed(RuntimeError):
    """The backup did not come back as a complete database."""


def _expected(manifest: dict) -> dict[str, int]:
    return {t: n for t, n in (manifest.get("counts") or {}).items() if isinstance(n, int)}


def _compare(found: dict[str, int | None], expected: dict[str, int]) -> dict[str, int]:
    """A user made while the dump ran may differ by a row or two; a missing table may not."""
    for table, want in expected.items():
        got = found.get(table)
        if got is None:
            raise RestoreTestFailed(f"table {table} is missing")
        if abs(got - want) > max(2, want // 100):
            raise RestoreTestFailed(f"table {table} has {got} rows, expected {want}")
    if not found.get("users") and expected.get("users"):
        raise RestoreTestFailed("no users came back")
    return {t: n for t, n in found.items() if n is not None}


def restore_test(zip_path: Path, *, log: Callable[[str], None] = lambda _m: None) -> dict:
    """Load the backup's database and bring it to the installed schema."""
    from app.services.backup_engine import _sqlite_counts

    started = time.time()
    with _TEST_LOCK:
        work = Path(tempfile.mkdtemp(prefix="r-backup-test-", dir=str(WORK_DIR)))
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = zf.namelist()
                manifest = json.loads(zf.read("rclockmg-manifest.json")) if "rclockmg-manifest.json" in names else {}
                member = "db.sqlite3" if "db.sqlite3" in names else "db_backup.sql"
                if shutil.disk_usage(work).free < zf.getinfo(member).file_size * 3:
                    raise RuntimeError("not enough free disk for the test")
                zf.extract(member, work)
            log("Restore test: loading the backup…")
            database = work / member
            engine = manifest.get("db_type") or dump_engine(database) or "sqlite"
            try:
                open_file(database, work).close()
            except RuntimeError as exc:
                raise RestoreTestFailed(str(exc)) from exc
            staged = work / "source.sqlite3"
            with sqlite3.connect(staged) as db:
                state = db.execute("PRAGMA integrity_check").fetchone()[0]
            if state != "ok":
                raise RestoreTestFailed(f"SQLite integrity: {state}")
            staged = db_copy.upgrade_file(staged, work, log, native=is_sqlite(database))
            counts = _compare(_sqlite_counts(staged), _expected(manifest))
            result = {"ok": True, "counts": counts, "engine": engine}
        except RestoreTestFailed as exc:
            result = {"ok": False, "error": str(exc)}
        except Exception as exc:  # the test itself could not run; says nothing about the backup
            result = {"ok": None, "error": str(exc)[:300]}
        finally:
            shutil.rmtree(work, ignore_errors=True)
    from app.services.backup_settings import utc_now_iso

    result |= {"at": utc_now_iso(), "seconds": round(time.time() - started, 1)}
    log(f"Restore test: {'passed' if result['ok'] else 'failed' if result['ok'] is False else 'could not run'} "
        f"in {result['seconds']}s" + (f" — {result['error']}" if result.get("error") else ""))
    return result
