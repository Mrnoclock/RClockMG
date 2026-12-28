"""Certificates that inbounds point to: keep them in the backup, bring them along to a new server."""

from __future__ import annotations

import re
import shutil
import sqlite3
from pathlib import Path
from typing import Callable

from app.config import REBECCA_DATA
from app.services import certificates
from app.services.panel_import.landing import store_config, stored_configs

_PATH = re.compile(rb'(?:certificateFile|keyFile)[\\"]*\s*:\s*[\\"]*(/[^"\\]+)')


def referenced_paths(dump: Path) -> set[str]:
    """Certificate and key paths inside the Xray configurations of a database file or SQL dump."""
    if dump.suffix == ".sqlite3":
        try:
            with sqlite3.connect(f"file:{dump}?mode=ro", uri=True) as db:
                blobs = [str(r[0]).encode() for r in db.execute(
                    "SELECT data FROM xray_config UNION ALL SELECT xray_config FROM nodes WHERE xray_config IS NOT NULL"
                )]
        except sqlite3.Error:
            return set()
    else:
        with dump.open("rb") as fh:
            blobs = [line for line in fh if b"certificateFile" in line or b"keyFile" in line]
    return {m.decode("utf-8", "replace").strip() for blob in blobs for m in _PATH.findall(blob)}


def collect_outside(dump: Path, staging: Path) -> list[str]:
    """Copy certificates outside the panel's data folder to ``certs/outside/<full path>``."""
    copied = []
    for name in sorted(referenced_paths(dump)):
        source = Path(name)
        if ".." in source.parts or REBECCA_DATA in source.parents or not source.is_file():
            continue
        target = staging / "certs" / "outside" / name.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(name)
    return copied


def transfer(database: Path, roots: list[Path], log: Callable[[str], None]) -> dict[str, list[str]]:
    """Point every configuration in a SQLite file at certificates that exist on this server."""
    total: dict[str, list[str]] = {}
    with sqlite3.connect(database) as db:
        for table, row_id, config in stored_configs(db):
            for kind, domains in certificates.transfer(config, upload_roots=roots, log=log).items():
                total[kind] = sorted({*total.get(kind, []), *domains})
            store_config(db, table, row_id, config)
    return total
