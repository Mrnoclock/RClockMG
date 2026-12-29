"""Read a mysqldump or pg_dump file into SQLite, without a database server.

Only what the dump tools themselves write is understood: CREATE TABLE, INSERT and COPY.
Everything else (indexes, triggers, grants) is of no use to an importer and is skipped.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator

_NAME = r'[`"]?([\w$]+)[`"]?'
_CREATE = re.compile(rf"CREATE (?:UNLOGGED )?TABLE (?:IF NOT EXISTS )?(?:{_NAME}\.)?{_NAME}\s*\(", re.I)
_INSERT = re.compile(rf"(?:INSERT|REPLACE)\s+(?:IGNORE\s+)?INTO\s+(?:{_NAME}\.)?{_NAME}\s*(\([^)]*\))?\s*VALUES?\s*", re.I)
_COPY = re.compile(rf"COPY (?:{_NAME}\.)?{_NAME}\s*\(([^)]*)\) FROM stdin;", re.I)
_USE = re.compile(rf"(?:USE|\\connect(?: -reuse-previous=on)?)\s+(?:\"dbname=')?{_NAME}", re.I)
_COLUMN = re.compile(r'\s*[`"]?([\w$]+)[`"]?\s+(.+)')
_NOT_COLUMNS = {"PRIMARY", "UNIQUE", "KEY", "CONSTRAINT", "INDEX", "FULLTEXT", "SPATIAL", "FOREIGN", "CHECK"}
_CHUNK = re.compile(r"_hyper_(\d+)_\d+_chunk$")
_MYSQL_TOKEN = re.compile(r"(_binary\s+)?'((?:[^'\\]|\\.|'')*)'|(0x[0-9A-Fa-f]+)|([()])|([^\s,();']+)", re.S)
_R_TOKEN = re.compile(r"()'((?:[^']|'')*)'|(\\x[0-9A-Fa-f]+)|([()])|([^\s,();']+)", re.S)
_MYSQL_ESCAPE = re.compile(r"\\(.)|''", re.S)
_MYSQL_CHARS = {"0": "\0", "n": "\n", "r": "\r", "t": "\t", "b": "\b", "Z": "\x1a"}
_COPY_ESCAPE = re.compile(r"\\(.)")
_COPY_CHARS = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v"}
_BATCH = 5000


class _Loader:
    def __init__(self, target: Path, postgres: bool):
        self.db = sqlite3.connect(target)
        self.db.execute("PRAGMA synchronous=OFF")
        self.db.execute("PRAGMA journal_mode=OFF")
        self.postgres = postgres
        self.database = 0  # one dump may hold several databases
        self.types: dict[tuple[int, str], dict[str, str]] = {}
        self.pending: list[tuple] = []
        self.sql = ""

    def table(self, name: str) -> str:
        return f'"{self.database}/{name}"'

    def create(self, name: str, columns: dict[str, str]) -> None:
        if not columns or (self.database, name) in self.types:
            return
        self.types[self.database, name] = columns
        # No declared types: SQLite then keeps every value as it was read.
        self.db.execute(f"CREATE TABLE {self.table(name)} ({', '.join(_quoted(c) for c in columns)})")

    def add(self, name: str, columns: list[str], row: tuple) -> None:
        if len(row) != len(columns):
            raise ValueError(f"The dump is damaged: a row of {name} has {len(row)} values for {len(columns)} columns")
        sql = f"INSERT INTO {self.table(name)} ({','.join(map(_quoted, columns))}) VALUES ({','.join('?' * len(row))})"
        if sql != self.sql or len(self.pending) >= _BATCH:
            self.flush()
            self.sql = sql
        self.pending.append(row)

    def flush(self) -> None:
        if not self.pending:
            return
        try:
            self.db.executemany(self.sql, self.pending)
        except UnicodeEncodeError:  # text that is not UTF-8; one bad character must not stop the import
            clean = [tuple(v.encode("utf-8", "surrogateescape").decode("utf-8", "replace") if isinstance(v, str) else v
                           for v in row) for row in self.pending]
            self.db.executemany(self.sql, clean)
        self.pending = []

    def finish(self) -> None:
        """Keep the database with the most tables, under their plain names."""
        self.flush()
        names: dict[int, list[str]] = {}
        for number, name in self.types:
            names.setdefault(number, []).append(name)
        best = max(names, key=lambda n: ("users" in names[n], len(names[n])), default=None)
        for number, tables in names.items():
            for name in tables:
                if number == best:
                    self.db.execute(f'ALTER TABLE "{number}/{name}" RENAME TO {_quoted(name)}')
                else:
                    self.db.execute(f'DROP TABLE "{number}/{name}"')
        self._join_chunks()
        self.db.commit()
        self.db.close()

    def _join_chunks(self) -> None:
        """TimescaleDB keeps the rows of a table in chunks beside it."""
        chunks = [r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE name GLOB '_hyper_[0-9]*'")]
        owners = {}
        if chunks and self.db.execute("SELECT 1 FROM sqlite_master WHERE name='hypertable'").fetchone():
            owners = {str(i): n for i, n in self.db.execute("SELECT id, table_name FROM hypertable")}
        for chunk in chunks:
            owner = owners.get(chunk.rpartition("_")[2])
            if owner and self.db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (owner,)).fetchone():
                columns = ",".join(_quoted(r[1]) for r in self.db.execute(f"PRAGMA table_info({_quoted(chunk)})"))
                self.db.execute(f"INSERT INTO {_quoted(owner)} ({columns}) SELECT {columns} FROM {_quoted(chunk)}")
            self.db.execute(f"DROP TABLE {_quoted(chunk)}")


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _copy_value(text: str, kind: str) -> Any:
    if text == "\\N":
        return None
    if "\\" in text:
        text = _COPY_ESCAPE.sub(lambda m: _COPY_CHARS.get(m[1], m[1]), text)
    return _typed(text, kind)


def _typed(text: str, kind: str) -> Any:
    """A PostgreSQL value as SQLite and the importers expect it."""
    if kind.startswith("bool"):
        return int(text in ("t", "true"))
    if kind.startswith(("bigint", "integer", "smallint")):
        return int(text)
    if kind.startswith(("double", "real", "numeric")):
        return float(text)
    if kind.startswith("bytea") and text.startswith("\\x"):
        return bytes.fromhex(text[2:])
    if kind.startswith("timestamp"):
        return re.sub(r"([+-]\d\d)$", r"\1:00", text)
    return text


def _rows(text: str, postgres: bool) -> Iterator[list]:
    """The tuples behind VALUES."""
    row: list | None = None
    for binary, string, hexed, paren, word in (_R_TOKEN if postgres else _MYSQL_TOKEN).findall(text):
        if paren == "(":
            row = []
        elif paren == ")":
            if row is not None:
                yield row
            row = None
        elif row is None:
            continue
        elif hexed:
            row.append(bytes.fromhex(hexed[2:]))
        elif word:
            low = word.lower()
            if low == "null":
                row.append(None)
            elif low in ("true", "false"):
                row.append(int(low == "true"))
            else:
                row.append(float(word) if re.search(r"[.eE]", word) else int(word))
        elif postgres:
            row.append(string.replace("''", "'"))
        else:
            value = string
            if "\\" in value or "''" in value:
                value = _MYSQL_ESCAPE.sub(lambda m: _MYSQL_CHARS.get(m[1], m[1]) if m[1] else "'", value)
            row.append(value.encode("utf-8", "surrogateescape") if binary else value)


def _statement(first: str, lines: Iterator[str], postgres: bool) -> str:
    """The whole INSERT, which may go on over many lines (also inside a string)."""
    parts, quoted = [first], False
    line = first
    while True:
        bare = line if postgres else re.sub(r"\\.", "", line, flags=re.S)
        quoted ^= bare.count("'") % 2 == 1
        if not quoted and line.rstrip().endswith(";"):
            return "".join(parts)
        line = next(lines, "")
        if not line:
            raise ValueError("The dump breaks off inside a statement")
        parts.append(line)


def load(dump: Path, target: Path, *, postgres: bool) -> None:
    """Write the tables of ``dump`` into a new SQLite file."""
    target.unlink(missing_ok=True)
    out = _Loader(target, postgres)
    with open(dump, encoding="utf-8", errors="surrogateescape", newline="\n") as fh:
        lines = iter(fh)
        for line in lines:
            if match := _COPY.match(line):
                _load_copy(out, match, lines)
            elif match := _INSERT.match(line):
                _load_insert(out, match, _statement(line, lines, postgres))
            elif match := _CREATE.match(line):
                schema, name = match.groups()
                if schema in (None, "public") or not postgres or name == "hypertable":
                    out.create(name, _columns(line, match.end(), lines, postgres))
            elif match := _USE.match(line):
                out.flush()
                out.database += 1
    out.finish()


def _columns(line: str, start: int, lines: Iterator[str], postgres: bool = False) -> dict[str, str]:
    columns: dict[str, str] = {}
    rest = line[start:].strip()
    if rest:  # everything on one line, which no dump tool does
        raise ValueError("This SQL file was not made by mysqldump or pg_dump")
    for row in lines:
        if row.lstrip().startswith(")"):
            break
        if not (m := _COLUMN.match(row)):
            continue
        # pg_dump can emit bare key. In MySQL, unquoted KEY declares an index.
        if m[1].upper() not in _NOT_COLUMNS or (
            m[1].upper() == "KEY" and (postgres or row.lstrip().startswith(('`', '"')))
        ):
            columns[m[1]] = m[2].lower()
    return columns


def _load_copy(out: _Loader, match: re.Match, lines: Iterator[str]) -> None:
    schema, name = match[1], match[2]
    columns = [c.strip().strip('"') for c in match[3].split(",")]
    chunk = _CHUNK.search(name)
    if chunk:  # rows of a TimescaleDB table; joined to it at the end
        name = f"_hyper_{chunk[1]}"
        out.create(name, dict.fromkeys(columns, ""))
    wanted = chunk or schema in (None, "public") or name == "hypertable"
    types = out.types.get((out.database, name), {})
    if wanted and not types:
        out.create(name, dict.fromkeys(columns, ""))
    kinds = [types.get(c, "") for c in columns]
    for line in lines:
        if line.rstrip("\r\n") == "\\.":
            return
        if wanted:
            out.add(name, columns, tuple(map(_copy_value, line.rstrip("\n").split("\t"), kinds)))
    raise ValueError(f"The dump breaks off inside the table {name}")


def _load_insert(out: _Loader, match: re.Match, text: str) -> None:
    schema, name, listed = match.groups()
    types = out.types.get((out.database, name))
    if types is None or (out.postgres and schema not in (None, "public")):
        return
    columns = [c.strip().strip('`"') for c in listed[1:-1].split(",")] if listed else list(types)
    kinds = [types.get(c, "") for c in columns]
    for row in _rows(text[match.end():], out.postgres):
        if out.postgres:
            row = [_typed(v, k) if isinstance(v, str) else v for v, k in zip(row, kinds, strict=True)]
        out.add(name, columns, tuple(row))
