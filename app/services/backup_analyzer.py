"""Analyze uploaded backup archives (PasarGuard, Marzban, x-ui, etc.)."""

from __future__ import annotations

from pathlib import Path

from app.services.archive_guard import resolve_within
from app.services.detect_upload import CUT_OFF, dump_cut_off, identify_folder
from app.services.env_migration import engine_of_env

# ``db_backup.sqlite`` is what marzban.sh ``backup`` writes for SQLite installs.
SQLITE_DB_NAMES = ("db.sqlite3", "marzban.db", "x-ui.db", "db_backup.sqlite", "db_backup.sqlite3")

def get_upload_dir(upload_id: str, base: Path) -> Path | None:
    d = resolve_within(base, upload_id)
    return d if d is not None and d.exists() else None


def resolve_extract_root(upload_dir: Path) -> Path:
    """Best directory to search for backup files (handles nested zip layouts)."""
    candidates: list[tuple[int, Path]] = []

    search_roots = []
    extracted = upload_dir / "extracted"
    if extracted.exists():
        search_roots.append(extracted)
    search_roots.append(upload_dir)

    for root in search_roots:
        score = _score_directory(root)
        if score > 0:
            candidates.append((score, root))

        for sub in root.rglob("*"):
            if not sub.is_dir():
                continue
            if sub.name in ("marzban", "pasarguard", "rebecca", "xray", "v2ray", "certs", "templates"):
                s = _score_directory(sub)
                if s > 0:
                    candidates.append((s, sub))
            if sub.parts[-2:] in (("lib", "marzban"), ("lib", "pasarguard")):
                s = _score_directory(sub)
                if s > 0:
                    candidates.append((s + 5, sub))

    if not candidates:
        return extracted if extracted.exists() else upload_dir

    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _score_directory(path: Path) -> int:
    score = 0
    for p in path.rglob("*"):
        if not p.is_file():
            continue
        name = p.name.lower()
        if name in SQLITE_DB_NAMES:
            score += 10
        if name.endswith(".sql"):
            score += 8
        if name.endswith(".json") and name not in ("xray_config.json", "package.json"):
            # Cheap boost; full Hiddify detect happens later
            score += 2
        if name == ".env":
            score += 6
        if name == "xray_config.json":
            score += 4
        if name in ("docker-compose.yml", "docker-compose.yaml"):
            score += 3
    return score


def _categorize_file(path: Path) -> str:
    name = path.name.lower()
    if name in SQLITE_DB_NAMES:
        return "database_sqlite"
    if name.endswith(".sql"):
        return "database_sql"
    if name == ".env":
        return "config_env"
    if name in ("docker-compose.yml", "docker-compose.yaml"):
        return "config_compose"
    if name == "xray_config.json":
        return "config_xray"
    if "certs" in path.parts and name.endswith((".pem", ".crt", ".key")):
        return "ssl_certs"
    if "templates" in path.parts:
        return "templates"
    if "v2ray" in path.parts or "xray" in path.parts:
        return "templates"
    return "other"


def analyze_upload_directory(upload_dir: Path) -> dict:
    root = resolve_extract_root(upload_dir)
    inventory: list[dict] = []
    categories: dict[str, int] = {}
    paths: dict[str, str | None] = {
        "sqlite": None,
        "sql": None,
        "env": None,
        "compose": None,
        "xray_config": None,
        "data_dir": None,
    }

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = str(p.relative_to(upload_dir)).replace("\\", "/")
        cat = _categorize_file(p)
        categories[cat] = categories.get(cat, 0) + 1
        inventory.append({
            "path": rel,
            "name": p.name,
            "category": cat,
            "size": p.stat().st_size,
        })

        name = p.name.lower()
        if name in SQLITE_DB_NAMES and not paths["sqlite"]:
            paths["sqlite"] = str(p)
            paths["data_dir"] = str(p.parent)
        if name.endswith(".sql") and (
            not paths["sql"]
            # marzban.sh dump name beats any other stray .sql in the archive
            or (name == "db_backup.sql" and Path(paths["sql"]).name.lower() != "db_backup.sql")
        ):
            paths["sql"] = str(p)
        if name == ".env" and not paths["env"]:
            paths["env"] = str(p)
        if name in ("docker-compose.yml", "docker-compose.yaml") and not paths["compose"]:
            paths["compose"] = str(p)
        if name == "xray_config.json" and not paths["xray_config"]:
            paths["xray_config"] = str(p)
            if not paths["data_dir"]:
                paths["data_dir"] = str(p.parent)

    # Also scan upload_dir for single-file uploads (sql/sqlite at top level)
    for p in upload_dir.iterdir():
        if not p.is_file():
            continue
        if p.name.lower().endswith(".sql") and not paths["sql"]:
            paths["sql"] = str(p)
        name_l = p.name.lower()
        if not paths["sqlite"] and (
            name_l in SQLITE_DB_NAMES or name_l.endswith((".db", ".sqlite3"))
        ):
            paths["sqlite"] = str(p)

    # What the tables say beats what the file is called.
    database = identify_folder(upload_dir)
    panel_hint = database["panel"] if database else _detect_panel(inventory, paths)
    if database:
        paths[{"sqlite": "sqlite", "json": "json"}.get(database["engine"], "sql")] = database["path"]
    engine = database["engine"] if database else None
    if not engine and paths["env"]:
        engine = engine_of_env(Path(paths["env"]).read_text(encoding="utf-8", errors="ignore"))
    if engine == "json":
        engine = "mysql"  # an export file is not an engine; Hiddify itself runs on MySQL

    missing: list[dict] = []
    if not database:
        missing.append(_msg(
            "No panel database was found in this file", "در این فایل دیتابیس هیچ پنلی پیدا نشد", "В файле не найдена база панели",
        ))
    elif engine != "sqlite" and dump_cut_off(Path(database["path"])):
        missing.append(CUT_OFF)
    elif panel_hint == "marzban" and not paths["xray_config"]:
        missing.append(_msg(
            "xray_config.json is missing. Marzban keeps its inbounds only in that file (/var/lib/marzban/xray_config.json)",
            "فایل xray_config.json نیست. مرزبان اینباندها را فقط در همین فایل نگه می‌دارد (/var/lib/marzban/xray_config.json)",
            "Нет xray_config.json. Marzban хранит inbound только в этом файле (/var/lib/marzban/xray_config.json)",
        ))

    return {
        "extract_root": str(root.relative_to(upload_dir)).replace("\\", "/") if root != upload_dir else ".",
        "total_files": len(inventory),
        "categories": categories,
        "inventory": inventory[:200],
        "inventory_truncated": len(inventory) > 200,
        "paths": {k: (str(Path(v).relative_to(upload_dir)).replace("\\", "/") if v else None) for k, v in paths.items()},
        "panel_hint": panel_hint,
        "database": {k: v for k, v in database.items() if k != "path"} if database else None,
        "detected_source_db": engine,
        "backup_ok": not missing,
        "missing": missing,
        "warnings": [],
        "has_certs": categories.get("ssl_certs", 0) > 0,
        "has_xray_config": paths["xray_config"] is not None,
    }


def _detect_panel(inventory: list[dict], paths: dict) -> str | None:
    """Best guess from file names, for uploads whose database could not be read."""
    if any(item["name"].lower() == "x-ui.db" for item in inventory):
        return "3x-ui"
    if any("hiddify" in item["path"].lower() for item in inventory):
        return "hiddify"
    if any("lib/rebecca/" in item["path"].lower() for item in inventory):
        return "rebecca"
    return None


def _msg(en: str, fa: str, ru: str) -> dict:
    return {"en": en, "fa": fa, "ru": ru}
