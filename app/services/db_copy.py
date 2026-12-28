"""Copy a Rebecca database between SQLite, MySQL and MariaDB.

Rebecca builds the same tables on every engine, so a new schema comes from Rebecca itself
(``rebecca-cli migrate up``) and only the rows are carried over.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from app.services.rebecca_ops import Database, connect, migrate_up

LogFn = Callable[[str], None]
VERSION_TABLE = "goose_db_version"
SUMMARY_TABLES = ("users", "admins", "services", "hosts", "inbounds", "nodes")
_BATCH = 1000


def _columns(conn: Any, db: Database) -> dict[str, dict[str, str]]:
    """table → column → declared type."""
    found: dict[str, dict[str, str]] = {}
    if db.sqlite:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            found[name] = {r[1]: str(r[2]).lower() for r in conn.execute(f'PRAGMA table_info("{name}")')}
        return found
    with conn.cursor() as cur:
        cur.execute(
            "SELECT c.table_name, c.column_name, c.column_type FROM information_schema.columns c "
            "JOIN information_schema.tables t ON t.table_schema=c.table_schema AND t.table_name=c.table_name "
            "WHERE c.table_schema=DATABASE() AND t.table_type='BASE TABLE' ORDER BY c.table_name, c.ordinal_position"
        )
        for table, column, kind in cur.fetchall():
            found.setdefault(table, {})[column] = str(kind).lower()
    return found


def _to_sqlite(value: Any, _kind: str) -> Any:
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S" + (".%f" if value.microsecond else ""))
    if isinstance(value, Decimal):
        return float(value)
    return value


def _to_mysql(value: Any, kind: str) -> Any:
    if isinstance(value, str) and kind.startswith(("datetime", "timestamp")):
        # "2026-12-25T10:00:00Z", "… +00:00" and Go's "… +0000 UTC" are all UTC in Rebecca.
        text = re.sub(r"(?:Z|\s*[+-]00:?00(?:\s+UTC)?)$", "", value.strip()).replace("T", " ")
        return text[:26] or None
    if isinstance(value, bytes) and not kind.startswith(("binary", "varbinary", "blob", "tinyblob", "mediumblob", "longblob")):
        return value.decode("utf-8", errors="replace")
    return value


def copy_rows(source: Database, target: Database, log: LogFn = lambda _m: None) -> dict[str, int]:
    """Replace all rows of ``target`` with those of ``source``; both have the same schema version.

    Returns the rows per table. Any difference in the row count is an error.
    """
    src, dst = connect(source), connect(target)
    q = '"' if target.sqlite else "`"
    sq = '"' if source.sqlite else "`"
    mark, convert = ("?", _to_sqlite) if target.sqlite else ("%s", _to_mysql)
    counts: dict[str, int] = {}
    try:
        if not source.sqlite:
            import pymysql.cursors

            src.begin()
        have, want = _columns(src, source), _columns(dst, target)
        lost = [t for t in have if t not in want and t != VERSION_TABLE and _count(src, f"{sq}{t}{sq}")]
        if lost:
            raise RuntimeError(f"The installed Rebecca has no table for: {', '.join(lost)}. Update Rebecca first")
        out = dst.cursor()
        if target.sqlite:
            dst.execute("PRAGMA foreign_keys=OFF")
        for table in want:
            if table != VERSION_TABLE:
                out.execute(f"DELETE FROM {q}{table}{q}")
        for table, kinds in want.items():
            if table == VERSION_TABLE or table not in have:
                continue
            columns = [c for c in kinds if c in have[table]]
            into = f"INSERT INTO {q}{table}{q} ({','.join(f'{q}{c}{q}' for c in columns)}) VALUES ({','.join([mark] * len(columns))})"
            reader = src.cursor() if source.sqlite else src.cursor(pymysql.cursors.SSCursor)
            reader.execute(f"SELECT {','.join(f'{sq}{c}{sq}' for c in columns)} FROM {sq}{table}{sq}")
            types = [kinds[c] for c in columns]
            total = 0
            while batch := reader.fetchmany(_BATCH):
                rows = [tuple(map(convert, row, types)) for row in batch]
                try:
                    out.executemany(into, rows)
                except Exception as exc:
                    raise RuntimeError(f"Table {table} could not be copied: {exc}") from exc
                total += len(rows)
            reader.close()
            counts[table] = total
        dst.commit()
        for table, total in counts.items():
            if (landed := _count(dst, f"{q}{table}{q}")) != total:
                raise RuntimeError(f"Table {table} has {landed} of {total} rows after the copy")
    finally:
        src.close()
        dst.close()
    log("Copied: " + ", ".join(f"{t}={n}" for t, n in counts.items() if n))
    return counts


def _count(conn: Any, table: str) -> int:
    cur = conn.cursor()
    cur.execute(f"SELECT COUNT(*) FROM {table}")
    return int(cur.fetchone()[0])


def live_counts(db: Database, tables: tuple[str, ...] = SUMMARY_TABLES) -> dict[str, int | None]:
    found: dict[str, int | None] = dict.fromkeys(tables)
    conn = connect(db)
    try:
        for table in tables:
            try:
                found[table] = _count(conn, table)
            except Exception:  # noqa: BLE001 - an older schema may lack a table
                continue
    finally:
        conn.close()
    return found


def fresh_sqlite(path: Path, version: int | None = None) -> Database:
    """An empty Rebecca database in a new SQLite file."""
    for old in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        old.unlink(missing_ok=True)
    db = Database("sqlite", path=str(path))
    migrate_up(db, version)
    return db


def settle(path: str | Path) -> None:
    """Fold SQLite's side files back in, so that the one file is complete."""
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()


def schema_version(path: Path) -> int:
    """Version of a Rebecca database file; 0 for one made before Rebecca 1.0."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (VERSION_TABLE,)).fetchone():
            return 0
        return int(conn.execute(f"SELECT COALESCE(MAX(version_id),0) FROM {VERSION_TABLE} WHERE is_applied").fetchone()[0])
    finally:
        conn.close()


def upgrade_file(staged: Path, work: Path, log: LogFn = lambda _m: None, *, native: bool) -> Path:
    """The rows of ``staged`` in a file with the installed Rebecca's schema.

    ``native``: ``staged`` is a SQLite file Rebecca itself made, not one read from a dump.
    """
    version = schema_version(staged)
    head_file = work / "head.sqlite3"
    newest = schema_version(Path(fresh_sqlite(head_file).path))
    if version > newest:
        raise RuntimeError(
            f"The backup is from a newer Rebecca than the installed one (schema {version}, here {newest}). "
            "Update Rebecca on this server first (rebecca update)"
        )
    if native:
        log(f"Schema {version or 'of an early version'} → {newest}")
        migrate_up(Database("sqlite", path=str(staged)))
        settle(staged)
        return staged
    if not version:
        raise RuntimeError(
            "The dump is from a Rebecca older than 1.0. Update that panel, make a new backup and use that one"
        )
    # A dump has rows but no usable schema: Rebecca makes the schema of the same version first.
    log(f"Schema {version} → {newest}")
    same = fresh_sqlite(work / "same.sqlite3", version)
    copy_rows(Database("sqlite", path=str(staged)), same)
    migrate_up(same)
    settle(same.path)
    return Path(same.path)


def summary(counts: dict | None) -> list[dict]:
    """Main table counts for the result page; empty ones are left out."""
    return [{"table": t, "count": n} for t in SUMMARY_TABLES if isinstance(n := (counts or {}).get(t), int) and n > 0]
