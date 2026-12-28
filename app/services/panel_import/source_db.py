"""Read another panel's database, whatever engine it came from.

SQLite files are opened directly and SQL dumps are read into one (sql_dump.py), so the
importers only ever see rows as dicts.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import shutil
import sqlite3
import subprocess
import zlib
from pathlib import Path
from typing import Any, Callable, Iterator

from app.services.panel_import import sql_dump
from app.services.sqlite_files import copy_sqlite

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_]+$")


class SourceDb:
    """Read-only access to one source database."""

    def __init__(self, conn: Any, tables: dict[str, set[str]]):
        self._conn, self.tables = conn, tables
        self.engine = "sqlite"

    def has(self, *names: str) -> bool:
        return all(n in self.tables for n in names)

    def rows(self, table: str, order: str = "") -> Iterator[dict]:
        """All rows of a table; an absent table is simply empty."""
        if table not in self.tables or not _SAFE_NAME.match(table):
            return iter(())
        sql = f'SELECT * FROM "{table}"'
        if order and order in self.tables[table]:
            sql += f' ORDER BY "{order}"'
        cur = self._conn.cursor()
        cur.execute(sql)
        names = [d[0] for d in cur.description]
        return (dict(zip(names, row)) for row in _batches(cur))

    def count(self, table: str) -> int:
        cur = self._conn.cursor()
        cur.execute(f'SELECT count(*) FROM "{table}"')
        return int(cur.fetchone()[0])

    def hourly(self, table: str, keys: tuple[str, ...], sums: tuple[str, ...]) -> Iterator[tuple]:
        """A usage table added up per hour (UTC): ``(hour, *keys, *sums)``."""
        if not self.has(table):
            return iter(())
        names = ", ".join(keys)
        cur = self._conn.cursor()
        cur.execute(
            f"SELECT strftime('%Y-%m-%d %H:00:00', created_at) AS hour, {names}, "
            f"{', '.join(f'SUM({c})' for c in sums)} FROM \"{table}\" GROUP BY hour, {names} HAVING hour IS NOT NULL"
        )
        return _batches(cur)

    def one(self, table: str) -> dict:
        return next(self.rows(table), {})

    def close(self) -> None:
        self._conn.close()


def _batches(cur: Any) -> Iterator[tuple]:
    while batch := cur.fetchmany(2000):
        yield from batch


def open_sqlite(path: Path) -> SourceDb:
    conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, check_same_thread=False)
    conn.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    tables = {
        n: {r[1] for r in conn.execute(f'PRAGMA table_info("{n}")')}
        for n in names if _SAFE_NAME.match(n)
    }
    return SourceDb(conn, tables)


class _JsonSource(SourceDb):
    """An export made of named lists of rows."""

    def __init__(self, data: dict):
        lists = {k: [r for r in v if isinstance(r, dict)] for k, v in data.items() if isinstance(v, list)}
        super().__init__(None, {k: set().union(*(r.keys() for r in v)) for k, v in lists.items()})
        self._lists = lists
        self.engine = "json"

    def rows(self, table: str, order: str = "") -> Iterator[dict]:
        return iter(self._lists.get(table) or [])

    def count(self, table: str) -> int:
        return len(self._lists.get(table) or [])

    def close(self) -> None:
        pass


def open_json(path: Path) -> SourceDb | None:
    """A Hiddify export, or None for any other JSON file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return _JsonSource(data) if isinstance(data, dict) and "hconfigs" in data and "users" in data else None


# ── finding and opening ──────────────────────────────────────────────


def dump_engine(path: Path) -> str | None:
    """Engine of an SQL dump, from its first lines."""
    head = _head(path)
    if head.startswith("PGDMP") or "PostgreSQL database dump" in head or "SET statement_timeout" in head:
        return "postgresql"
    if "MariaDB dump" in head:
        return "mariadb"
    if "MySQL dump" in head or "ENGINE=InnoDB" in head or re.search(r"/\*!\d{5} SET", head):
        return "mysql"
    return None


def _head(path: Path, size: int = 200_000) -> str:
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    data = b""
    try:
        with opener(path, "rb") as fh:
            while len(data) < size and (chunk := fh.read(min(8192, size - len(data)))):
                data += chunk
    except (OSError, EOFError, zlib.error):
        pass  # a file that breaks off still shows what it is
    return data.decode("utf-8", errors="ignore")


def is_sqlite(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def candidates(root: Path) -> list[Path]:
    """Database files in an upload, most likely first (largest, live copies before backups)."""
    if root.is_file():
        return [root]
    found = []
    for p in root.rglob("*"):
        if p.is_symlink() or not p.is_file() or p.stat().st_size < 100:
            continue
        if is_sqlite(p) or (p.name.lower().endswith((".sql", ".sql.gz", ".dump", ".gz")) and dump_engine(p)):
            found.append(p)
        elif p.suffix.lower() == ".json" and b'"hconfigs"' in p.read_bytes() and open_json(p):
            found.append(p)
    return sorted(found, key=lambda p: ("bak" in p.name.lower(), -p.stat().st_size))


async def open_source(migrator: Any, path: Path, work: Path) -> SourceDb:
    """Open a database file or dump. Close it with ``close_source``."""
    return await asyncio.to_thread(open_file, Path(path), work, migrator.job.log)


def open_file(path: Path, work: Path, log: Callable[[str], None] = lambda _m: None) -> SourceDb:
    local = work / "source.sqlite3"
    if is_sqlite(path):
        copy_sqlite(path, local)
        return open_sqlite(local)
    if path.suffix.lower() == ".json" and (export := open_json(path)):
        return export
    engine = dump_engine(path)
    if not engine:
        raise RuntimeError(f"{path.name} is not a SQLite database or an SQL dump")
    if path.suffix.lower() == ".gz":
        plain = work / path.stem
        try:
            with gzip.open(path, "rb") as src, open(plain, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
        except (EOFError, zlib.error) as exc:
            raise RuntimeError(f"{path.name} is damaged or incomplete: {exc}") from exc
        path = plain
    if _head(path, 5) == "PGDMP":
        path = _plain_postgres(path, work / "pg_dump.sql")
    log(f"Reading {path.name} ({path.stat().st_size >> 20} MB)...")
    try:
        sql_dump.load(path, local, postgres=engine == "postgresql")
    except (ValueError, sqlite3.Error) as exc:
        raise RuntimeError(f"{path.name} is damaged or incomplete: {exc}") from exc
    source = open_sqlite(local)
    source.engine = engine
    return source


def _plain_postgres(path: Path, target: Path) -> Path:
    """Only PostgreSQL's own tool reads the compressed form of pg_dump."""
    if tool := shutil.which("pg_restore"):
        command = [tool, "--no-owner", "-f", str(target), str(path)]
    elif shutil.which("docker"):
        command = ["docker", "run", "--rm", "--network", "none", "-v", f"{path.parent}:/in:ro", "-v", f"{target.parent}:/out",
                   "--entrypoint", "pg_restore", "postgres:18", "--no-owner", "-f", f"/out/{target.name}", f"/in/{path.name}"]
    else:
        raise RuntimeError(
            f"{path.name} is a compressed pg_dump. Install postgresql-client on this server, or upload a plain .sql dump"
        )
    done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=3600)
    if done.returncode:
        raise RuntimeError(f"{path.name} could not be read: {done.stderr[-300:]}")
    return target


async def close_source(_migrator: Any, source: SourceDb | None) -> None:
    if source is not None:
        source.close()
