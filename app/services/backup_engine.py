"""Create Rebecca full-bundle backups compatible with RClockMG restore."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from app.config import (
    BACKUP_DIR,
    R_BACKUP_INSTALL_DIR,
    BACKUP_JOBS_DIR,
    REBECCA_DATA,
    REBECCA_DIR,
    REBECCA_ENV,
    WORK_DIR,
)
from app.services import db_copy, rebecca_ops
from app.services.env_migration import read_env_var
from app.services.sql_dump_counts import (
    STAT_TABLES,
    assert_dump_compatible_with_live_users,
    dump_versions,
    scan_sql_dump_file,
)

# Dumped separately, made again by Rebecca, or not needed on another server.
_NOT_COPIED = {"db.sqlite3", "db.sqlite3-wal", "db.sqlite3-shm", "mysql", "mariadb", "logs", "xray-core", "backup", "backups"}

_CREATE_LOCK = threading.Lock()
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()

# Minimal markers that a real mysqldump / pg_dump payload must contain.
# Rejects header-only / auth-failure stubs that can still exceed a tiny size floor.
_SQL_DUMP_MARKERS = re.compile(
    rb"(?is)(?:CREATE\s+TABLE|INSERT\s+INTO|\bCOPY\s+(?:public\.)?[\"']?\w+|PRAGMA\s+)"
)


def _sql_dump_looks_complete(path: Path) -> bool:
    """True when dump file contains schema/data markers, not just a banner."""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size < 64:
        return False
    try:
        with path.open("rb") as f:
            head = f.read(min(size, 256 * 1024))
            if _SQL_DUMP_MARKERS.search(head):
                return True
            if size > 512 * 1024:
                f.seek(max(0, size // 2))
                if _SQL_DUMP_MARKERS.search(f.read(128 * 1024)):
                    return True
    except OSError:
        return False
    return False


def _dump_footer_present(path: Path, db_type: str) -> bool:
    """True when the dump ends with the engine's completion marker (warning-only check)."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - 8192))
            tail = f.read().lower()
    except OSError:
        return True  # cannot tell — never warn on I/O doubt
    if db_type in ("mysql", "mariadb"):
        return b"dump completed" in tail
    return True


def _dump_artifact_ok(dest: Path, *, sql: bool) -> bool:
    if not dest.is_file():
        return False
    try:
        if dest.stat().st_size < 64:
            return False
    except OSError:
        return False
    if sql:
        return _sql_dump_looks_complete(dest)
    return True


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _log(job: dict, msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    job.setdefault("logs", []).append(line)
    if len(job["logs"]) > 500:
        job["logs"] = job["logs"][-400:]


def _set_progress(job: dict, pct: int, phase: str | None = None) -> None:
    job["progress"] = max(0, min(100, int(pct)))
    if phase:
        job["phase"] = phase
        _log(job, phase)


def cleanup_stale_staging(max_age_sec: int = 6 * 3600) -> int:
    """Remove orphaned ``r-backup-*`` staging dirs left by a crash/restart mid-backup.

    Only dirs older than ``max_age_sec`` and only while no backup is running here.
    """
    if _CREATE_LOCK.locked():
        return 0
    removed = 0
    now = time.time()
    try:
        candidates = list(WORK_DIR.glob("r-backup-*"))
    except OSError:
        return 0
    for path in candidates:
        if not path.is_dir() or path.name.startswith("r-backup-analyze-"):
            continue
        try:
            if now - path.stat().st_mtime < max_age_sec:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed


def get_backup_job(job_id: str) -> dict | None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def _counts_from_dump_artifact(dump_path: Path, db_type: str) -> dict[str, int | None]:
    if db_type == "sqlite":
        return _sqlite_counts(dump_path)
    try:
        meta = scan_sql_dump_file(dump_path)
        counts = meta.get("counts") or {}
        return {t: counts.get(t) for t in STAT_TABLES}
    except OSError:
        return {t: None for t in STAT_TABLES}


def _merge_counts(
    primary: dict | None,
    fallback: dict | None,
) -> dict[str, int | None]:
    primary = primary or {}
    fallback = fallback or {}
    out: dict[str, int | None] = {}
    for t in STAT_TABLES:
        a = primary.get(t)
        b = fallback.get(t)
        if isinstance(a, int):
            out[t] = a
        elif isinstance(b, int):
            out[t] = b
        else:
            out[t] = None
    return out


def _enrich_manifest_from_zip(path: Path, meta: dict) -> dict:
    """Fill missing counts/db_type from the zip's rclockmg-manifest.json."""
    counts = meta.get("counts") if isinstance(meta.get("counts"), dict) else {}
    has_counts = any(isinstance(counts.get(t), int) for t in STAT_TABLES)
    if has_counts and meta.get("db_type"):
        return meta
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            man_name = next(
                (n for n in names if n == "rclockmg-manifest.json" or n.endswith("/rclockmg-manifest.json")),
                None,
            )
            if not man_name:
                return meta
            inner = json.loads(zf.read(man_name).decode("utf-8", errors="ignore"))
    except Exception:
        return meta
    if not isinstance(inner, dict):
        return meta
    merged = dict(meta)
    if not merged.get("db_type") and inner.get("db_type"):
        merged["db_type"] = inner.get("db_type")
    inner_counts = inner.get("counts") if isinstance(inner.get("counts"), dict) else {}
    merged["counts"] = _merge_counts(counts, inner_counts)
    return merged


def resolve_backup_manifest(path: Path) -> dict:
    """Sidecar meta merged with in-zip rclockmg-manifest (fills missing counts)."""
    meta = _read_sidecar_meta(path) or {}
    return _enrich_manifest_from_zip(path, meta)


def server_backup_dirs() -> list[Path]:
    """The wizard's own folder and the backup panel's, which is a separate install."""
    return list(dict.fromkeys([BACKUP_DIR, R_BACKUP_INSTALL_DIR / "backups"]))


def list_backup_files(folders: list[Path] | None = None) -> list[dict]:
    items: list[dict] = []
    found = {p.name: p for d in reversed(folders or [BACKUP_DIR]) for p in d.glob("rclockmg-*.zip")}
    for path in sorted(found.values(), key=lambda p: p.stat().st_mtime, reverse=True):
        meta = resolve_backup_manifest(path)
        st = path.stat()
        items.append({
            "id": path.stem,
            "filename": path.name,
            "size_bytes": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "manifest": meta,
        })
    return items


def resolve_backup_path(backup_id: str, folders: list[Path] | None = None) -> Path | None:
    if not backup_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", backup_id):
        return None
    # accept with or without .zip
    name = backup_id if backup_id.endswith(".zip") else f"{backup_id}.zip"
    return next((d / name for d in folders or [BACKUP_DIR] if (d / name).is_file()), None)


def test_backup_file(backup_id: str) -> dict | None:
    """Restore a stored backup into a throwaway database and remember the result."""
    from app.services.backup_check import restore_test

    path = resolve_backup_path(backup_id)
    if not path:
        return None
    result = restore_test(path)
    if path.is_file():
        _write_sidecar_meta(path, resolve_backup_manifest(path) | {"restore_test": result})
    return result


def add_backup_file(source) -> dict:
    """Store an uploaded backup next to the others, once it has proved to be one."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    out_path = BACKUP_DIR / f"rclockmg-{_stamp()}-upload.zip"
    partial = out_path.with_suffix(".zip.partial")
    try:
        with partial.open("wb") as out:
            shutil.copyfileobj(source, out, 1024 * 1024)
        verified = verify_backup_archive(partial)
        if not verified.get("ok"):
            raise ValueError(verified.get("error") or "bad_zip")
        os.replace(partial, out_path)
    finally:
        partial.unlink(missing_ok=True)
    meta = _enrich_manifest_from_zip(out_path, {}) | {
        "trigger": "upload", "sha256": verified["sha256"], "size_bytes": verified["size_bytes"],
        "filename": out_path.name, "verified": True, "verified_at": verified["verified_at"],
    }
    _write_sidecar_meta(out_path, meta)
    return {"id": out_path.stem, "filename": out_path.name}


def delete_backup_file(backup_id: str) -> bool:
    path = resolve_backup_path(backup_id)
    if not path:
        return False
    try:
        path.unlink(missing_ok=True)
        meta = path.with_suffix(path.suffix + ".json")
        meta.unlink(missing_ok=True)
        return True
    except OSError:
        return False


PRE_RESTORE_KEEP_COUNT = 3
PRE_RESTORE_KEEP_DAYS = 7


def _backup_trigger_of(path: Path) -> str:
    """Read trigger from sidecar JSON only — never open the zip during retention."""
    meta = _read_sidecar_meta(path) or {}
    trigger = meta.get("trigger")
    if isinstance(trigger, str) and trigger.strip():
        return trigger.strip()
    return ""


def _backup_is_verified(path: Path) -> bool:
    """Sidecar-only verified flag — opening large zips here would stall retention."""
    meta = _read_sidecar_meta(path) or {}
    return meta.get("verified") is True


def apply_retention(keep: int | None = None, keep_days: int | None = None, *, keep_count: int | None = None) -> int:
    """
    Delete old backups by count and/or age.

    - Always keep at most ``keep_count`` newest *regular* files (default 10).
    - ``pre_restore`` safety backups are retained separately (3 newest or 7 days)
      and do not consume the normal quota.
    - The newest verified backup is never deleted.
    - If ``keep_days`` > 0, also delete regular files older than that many days.
    """
    count = keep_count if keep_count is not None else keep
    count = max(1, int(count if count is not None else 10))
    days = max(0, int(keep_days if keep_days is not None else 0))
    files = sorted(BACKUP_DIR.glob("rclockmg-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    now = time.time()

    newest_verified: Path | None = None
    for path in files:
        if _backup_is_verified(path):
            newest_verified = path
            break

    pre_restore = [p for p in files if _backup_trigger_of(p) == "pre_restore"]
    regular = [p for p in files if p not in pre_restore]

    removed = 0

    def _delete(path: Path) -> bool:
        nonlocal removed
        if newest_verified is not None and path.resolve() == newest_verified.resolve():
            return False
        try:
            path.unlink(missing_ok=True)
            path.with_suffix(path.suffix + ".json").unlink(missing_ok=True)
            removed += 1
            return True
        except OSError:
            return False

    for idx, path in enumerate(regular):
        too_many = idx >= count
        too_old = False
        if days > 0:
            try:
                age_days = (now - path.stat().st_mtime) / 86400.0
            except OSError:
                age_days = 0
            too_old = age_days > days
        if too_many or too_old:
            _delete(path)

    for idx, path in enumerate(pre_restore):
        too_many = idx >= PRE_RESTORE_KEEP_COUNT
        try:
            age_days = (now - path.stat().st_mtime) / 86400.0
        except OSError:
            age_days = 0
        too_old = age_days > PRE_RESTORE_KEEP_DAYS
        if too_many or too_old:
            _delete(path)

    return removed


def verify_backup_archive(
    path: Path,
    *,
    expected_sha256: str | None = None,
) -> dict:
    """
    Light integrity check after create: sha256, Zip CRC (testzip), required members.
    """
    if not path.is_file():
        return {"ok": False, "error": "file_missing"}
    try:
        size = path.stat().st_size
    except OSError as exc:
        return {"ok": False, "error": f"stat_failed:{exc}"}
    if size < 64:
        return {"ok": False, "error": "file_too_small"}

    digest = _sha256_file(path)
    if expected_sha256 and digest.lower() != str(expected_sha256).lower():
        return {"ok": False, "error": "sha256_mismatch", "sha256": digest}

    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                return {"ok": False, "error": f"zip_crc_failed:{bad}", "sha256": digest}
            names = set(zf.namelist())
            # Touch central metadata for a light dry-read of each member header.
            for info in zf.infolist():
                if info.file_size < 0 or info.compress_size < 0:
                    return {"ok": False, "error": f"zip_bad_member:{info.filename}", "sha256": digest}
    except zipfile.BadZipFile:
        return {"ok": False, "error": "bad_zip", "sha256": digest}
    except Exception as exc:
        return {"ok": False, "error": f"zip_verify_failed:{exc}", "sha256": digest}

    has_env = ".env" in names or any(n.endswith("/.env") for n in names)
    has_dump = (
        "db_backup.sql" in names
        or "db.sqlite3" in names
        or any(n.endswith("/db_backup.sql") or n.endswith("/db.sqlite3") for n in names)
    )
    if not has_env:
        return {"ok": False, "error": "missing_env", "sha256": digest}
    if not has_dump:
        return {"ok": False, "error": "missing_db_dump", "sha256": digest}

    return {
        "ok": True,
        "sha256": digest,
        "size_bytes": size,
        "crc_ok": True,
        "members": len(names),
        "verified_at": _utc_now(),
    }


def estimate_backup_source_bytes() -> int:
    """Best-effort size of data that will be dumped/copied into the backup zip.

    Must mirror ``_collect_extra_files`` — never walk all of ``/opt/rebecca``
    (compose caches / project trees are not packaged and inflated disk preflight
    falsely blocked backups after the v4.6.0 UX harden).
    """
    floor = 64 * 1024 * 1024  # 64 MiB
    try:
        if not rebecca_ops.installed() or not REBECCA_ENV.is_file():
            return floor
        database = rebecca_ops.database()
        # A server's dump size is unknown cheaply — use a conservative floor.
        total = Path(database.path).stat().st_size if database.sqlite and Path(database.path).is_file() else 256 * 1024 * 1024

        def _add_file(p: Path) -> None:
            nonlocal total
            try:
                if p.is_file():
                    total += int(p.stat().st_size)
            except OSError:
                pass

        def _add_tree(root: Path) -> None:
            if not root.exists():
                return
            if root.is_file():
                _add_file(root)
                return
            for dirpath, _dirnames, filenames in os.walk(root):
                for name in filenames:
                    _add_file(Path(dirpath) / name)
                    if total > 20 * 1024 * 1024 * 1024:
                        return

        # Same payload as _collect_extra_files (data tree + light opt extras).
        if REBECCA_DATA.is_dir():
            for child in REBECCA_DATA.iterdir():
                if child.name in _NOT_COPIED or ".bak" in child.name:
                    continue
                if child.is_file():
                    _add_file(child)
                elif child.is_dir():
                    _add_tree(child)
                    if total > 20 * 1024 * 1024 * 1024:
                        return total

        _add_file(REBECCA_ENV)
        for name in (
            "docker-compose.yml",
            "docker-compose.yaml",
            "compose.yml",
            "compose.yaml",
            "xray_config.json",
            "config.json",
        ):
            _add_file(REBECCA_DIR / name)

        return max(total, floor)
    except Exception:
        return floor


def required_free_bytes_for_backup(estimate_bytes: int) -> int:
    """Need room for staging copy + final zip (+ margin)."""
    estimate = max(int(estimate_bytes or 0), 32 * 1024 * 1024)
    # staging + zip ≈ 2× payload, plus margin. A hard 1 GiB floor blocked small
    # sqlite panels on modest VPS disks after the v4.6.0 disk preflight.
    return max(estimate * 2 + 128 * 1024 * 1024, 256 * 1024 * 1024)


def assert_enough_disk_for_backup() -> dict:
    """Fail fast before dump/zip when free space is clearly insufficient."""
    estimate = estimate_backup_source_bytes()
    need = required_free_bytes_for_backup(estimate)
    checked: list[dict] = []
    for label, path in (("work", WORK_DIR), ("backup", BACKUP_DIR)):
        try:
            path.mkdir(parents=True, exist_ok=True)
            free = int(shutil.disk_usage(str(path)).free)
        except OSError as exc:
            raise RuntimeError(f"Cannot check free disk on {path}: {exc}") from exc
        checked.append({"path": str(path), "role": label, "free_bytes": free})
        if free < need:
            raise RuntimeError(
                f"Not enough free disk for backup on {path} "
                f"(need about {need // (1024 * 1024)} MiB free, "
                f"have {free // (1024 * 1024)} MiB). Free space and retry."
            )
    return {
        "estimate_bytes": estimate,
        "required_bytes": need,
        "paths": checked,
    }


def _read_sidecar_meta(path: Path) -> dict | None:
    meta = path.with_suffix(path.suffix + ".json")
    if not meta.is_file():
        return None
    try:
        return json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_sidecar_meta(path: Path, data: dict) -> None:
    meta = path.with_suffix(path.suffix + ".json")
    meta.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(meta, 0o600)
        os.chmod(path, 0o600)
    except OSError:
        pass


def _run(cmd: list[str], *, cwd: str | None = None, env: dict | None = None, timeout: int = 600) -> tuple[bool, str]:
    try:
        r = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        return r.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _copy_tree_filtered(
    src: Path,
    dest: Path,
    *,
    skip_names: set[str] | None = None,
    skipped: list[dict] | None = None,
) -> None:
    skip_names = skip_names or set()
    if not src.is_dir():
        return
    dest.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        # prune heavy/irrelevant dirs
        dirs[:] = [
            d for d in dirs
            if d not in skip_names and d not in {".git", "__pycache__", "node_modules"}
        ]
        target_dir = dest / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            if name in skip_names:
                continue
            sp = Path(root) / name
            # skip huge sqlite wal copies if we already dump db separately — still include certs etc.
            try:
                if sp.stat().st_size > 2 * 1024 * 1024 * 1024:
                    if skipped is not None:
                        skipped.append({"path": str(sp), "reason": "larger_than_2GiB"})
                    continue
            except OSError as exc:
                if skipped is not None:
                    skipped.append({"path": str(sp), "reason": f"stat_failed:{exc.__class__.__name__}"})
                continue
            dp = target_dir / name
            try:
                shutil.copy2(sp, dp)
            except OSError as exc:
                if skipped is not None:
                    skipped.append({"path": str(sp), "reason": f"copy_failed:{exc.__class__.__name__}"})
                continue


def live_panel_stats() -> dict:
    """Best-effort live counts from the installed Rebecca database."""
    result = {
        "ok": False,
        "db_type": None,
        "counts": {t: None for t in STAT_TABLES},
        "error": None,
    }
    if not rebecca_ops.installed():
        result["error"] = "rebecca_not_installed"
        return result
    try:
        database = rebecca_ops.database()
        result["db_type"] = database.engine
        if database.sqlite and not Path(database.path).is_file():
            result["error"] = "sqlite_missing"
            return result
        result["counts"] = db_copy.live_counts(database, STAT_TABLES)
        result["ok"] = any(v is not None for v in result["counts"].values())
        return result
    except Exception as exc:
        result["error"] = str(exc)
        return result


def _sqlite_counts(path: Path) -> dict[str, int | None]:
    try:
        return db_copy.live_counts(rebecca_ops.Database("sqlite", path=str(path)), STAT_TABLES)
    except sqlite3.Error:
        return dict.fromkeys(STAT_TABLES)


def _dump_sqlite(source: Path, dest: Path, job: dict) -> None:
    if not source.is_file():
        raise RuntimeError(f"SQLite database not found at {source}")
    _log(job, f"Copying SQLite database from {source}…")
    src, dst = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=120), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _collect_extra_files(staging: Path, job: dict) -> None:
    """Copy panel assets into a restore-compatible layout.

    Layout matches what ``panel_restore._restore_files`` expects:
      .env, certs/, templates/,
      and other /var/lib/rebecca files under var/lib/rebecca/.
    """
    skipped = job.setdefault("skipped_files", [])
    if REBECCA_ENV.is_file():
        shutil.copy2(REBECCA_ENV, staging / ".env")
        _log(job, f"Included .env from {REBECCA_ENV}")
    else:
        raise RuntimeError(f"Missing Rebecca .env at {REBECCA_ENV}")

    # Official data root used by restore
    data_root = staging / "var" / "lib" / "rebecca"
    data_root.mkdir(parents=True, exist_ok=True)

    certs = REBECCA_DATA / "certs"
    if certs.is_dir():
        _copy_tree_filtered(certs, staging / "certs", skipped=skipped)
        _copy_tree_filtered(certs, data_root / "certs", skipped=skipped)
        _log(job, f"Included certs/ from {certs}")

    # The panel's own certificate may live outside (certbot folder mounted in compose).
    env = REBECCA_ENV.read_text(encoding="utf-8", errors="ignore")
    outside = [
        Path(p) for p in (read_env_var(env, "UVICORN_SSL_CERTFILE"), read_env_var(env, "UVICORN_SSL_KEYFILE"))
        if p and not p.startswith("/var/lib/rebecca/") and Path(p).is_file()
    ]
    if len(outside) == 2:
        target = staging / "certs" / outside[0].parent.name
        target.mkdir(parents=True, exist_ok=True)
        for path in outside:
            shutil.copy2(path, target / path.name)
        _log(job, f"Included the panel certificate from {outside[0].parent}")

    templates = REBECCA_DATA / "templates"
    if templates.is_dir():
        _copy_tree_filtered(templates, staging / "templates", skipped=skipped)
        _copy_tree_filtered(templates, data_root / "templates", skipped=skipped)
        _log(job, f"Included templates/ from {templates}")

    # Skip live DB files / engine datadirs — dumps are produced separately
    if REBECCA_DATA.is_dir():
        for child in REBECCA_DATA.iterdir():
            if child.name in _NOT_COPIED or ".bak" in child.name:
                continue
            if child.name in ("certs", "templates"):
                continue  # already mirrored at zip root + data tree
            if child.is_file():
                # Prefer restore hot-paths at zip root for xray_config.json
                if child.name == "xray_config.json":
                    shutil.copy2(child, staging / "xray_config.json")
                    shutil.copy2(child, data_root / "xray_config.json")
                    _log(job, "Included xray_config.json")
                    continue
                try:
                    shutil.copy2(child, data_root / child.name)
                except OSError as exc:
                    skipped.append({"path": str(child), "reason": f"copy_failed:{exc.__class__.__name__}"})
                    _log(job, f"Skip data file {child.name}: {exc}")
            elif child.is_dir():
                try:
                    _copy_tree_filtered(child, data_root / child.name, skipped=skipped)
                    _log(job, f"Included data/{child.name}/ from {REBECCA_DATA}")
                except OSError as exc:
                    skipped.append({"path": str(child), "reason": f"copy_failed:{exc.__class__.__name__}"})
                    _log(job, f"Skip data dir {child.name}: {exc}")

    # Light extras from /opt/rebecca (not the whole tree)
    for name in ("xray_config.json", "config.json"):
        p = REBECCA_DIR / name
        if p.is_file() and not (staging / name).exists():
            shutil.copy2(p, staging / name)
            _log(job, f"Included {name} from {REBECCA_DIR}")

    # r-redirect (old 3x-ui / Hiddify subscription links) — restored automatically.
    try:
        from app.services.redirect_ops import CONFIG_DIR, collect_r_redirect_for_backup

        copied = collect_r_redirect_for_backup(staging)
        if copied:
            _log(job, f"Included r-redirect ({', '.join(copied)}) from {CONFIG_DIR}")
    except OSError as exc:
        skipped.append({"path": "/etc/r-redirect", "reason": f"copy_failed:{exc.__class__.__name__}"})
        _log(job, f"Skip r-redirect files: {exc}")


def _write_zip(staging: Path, target: Path) -> None:
    # Files dated before 1980 (common in container images) are stored as 1980 instead of failing.
    with zipfile.ZipFile(
        target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True, strict_timestamps=False,
    ) as zf:
        for path in staging.rglob("*"):
            if path.is_file():
                zf.write(path, arcname=str(path.relative_to(staging)))


def _component_versions(database: rebecca_ops.Database, dump_path: Path) -> dict[str, str]:
    """What this backup came from: panel, database server, schema version."""
    found = {"panel": rebecca_ops.version()}
    if database.sqlite:
        found["schema"] = str(db_copy.schema_version(dump_path) or "")
        found["database"] = f"sqlite {sqlite3.sqlite_version}"
    else:
        found |= dump_versions(dump_path)
    return {k: v for k, v in found.items() if v}


def _reject_if_panel_busy(*, trigger: str) -> dict | None:
    """Block manual/scheduled creates while restore/migrate holds the disk lock.

    ``pre_restore`` safety backups are exempt (taken before the lock is written).
    """
    if str(trigger or "").startswith("pre_restore"):
        return None
    from app.services.panel_job_lock import PanelBusyLocked, is_panel_busy_locked, read_panel_busy

    if not is_panel_busy_locked():
        return None
    info = read_panel_busy() or {}
    return {
        "job_id": None,
        "status": "error",
        "trigger": trigger,
        "error": str(PanelBusyLocked(info)),
        "finished_at": _utc_now(),
    }


def create_backup_bundle(*, trigger: str = "manual") -> dict:
    """Synchronously build a full-bundle zip. Returns job dict."""
    blocked = _reject_if_panel_busy(trigger=trigger)
    if blocked is not None:
        blocked["job_id"] = uuid.uuid4().hex[:12]
        return blocked
    for left in BACKUP_DIR.glob("*.zip.partial"):  # a crash or power cut during writing
        if time.time() - left.stat().st_mtime > 6 * 3600:
            left.unlink(missing_ok=True)
    job_id = uuid.uuid4().hex[:12]
    with _jobs_lock:
        _jobs[job_id] = {
            "job_id": job_id,
            "status": "running",
            "trigger": trigger,
            "logs": [],
            "progress": 0,
            "phase": "starting",
            "started_at": _utc_now(),
            "finished_at": None,
            "backup_id": None,
            "filename": None,
            "size_bytes": None,
            "manifest": None,
            "error": None,
        }
    result = _create_backup_into(job_id, trigger=trigger)
    # Telegram must never run under the create lock or delay this return.
    if (result or {}).get("status") == "success":
        _enqueue_telegram_auto_send(result)
    try:
        BACKUP_JOBS_DIR.mkdir(parents=True, exist_ok=True)
        (BACKUP_JOBS_DIR / f"{job_id}.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass
    return result


def start_backup_async(*, trigger: str = "manual") -> dict:
    """Start backup in a background thread; return running job stub."""
    blocked = _reject_if_panel_busy(trigger=trigger)
    if blocked is not None:
        job_id = uuid.uuid4().hex[:12]
        blocked["job_id"] = job_id
        with _jobs_lock:
            _jobs[job_id] = blocked
        return dict(blocked)
    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "status": "queued",
        "trigger": trigger,
        "logs": [],
        "progress": 0,
        "phase": "queued",
        "started_at": _utc_now(),
        "finished_at": None,
        "backup_id": None,
        "filename": None,
        "size_bytes": None,
        "manifest": None,
        "error": None,
    }
    with _jobs_lock:
        _jobs[job_id] = job

    def _safe_runner():
        try:
            with _jobs_lock:
                _jobs[job_id]["status"] = "running"
                _jobs[job_id]["logs"].append(f"[{time.strftime('%H:%M:%S')}] Starting backup…")
            result = _create_backup_into(job_id, trigger=trigger)
            with _jobs_lock:
                _jobs[job_id] = result
            # Telegram must never block backup completion or hold the create lock.
            if (result or {}).get("status") == "success":
                _enqueue_telegram_auto_send(result)
        except Exception as exc:
            with _jobs_lock:
                j = _jobs.get(job_id) or job
                j["status"] = "error"
                j["error"] = str(exc)
                j["finished_at"] = _utc_now()
                _jobs[job_id] = j

    threading.Thread(target=_safe_runner, name=f"backup-{job_id}", daemon=True).start()
    return dict(job)


def _enqueue_telegram_auto_send(job_snapshot: dict) -> None:
    """Fire-and-forget Telegram delivery after a successful backup job.

    Never called while holding ``_CREATE_LOCK``. Failures here cannot change
    the backup job status away from success.
    """
    snap = dict(job_snapshot or {})
    job_id = str(snap.get("job_id") or "")

    def _run() -> None:
        try:
            from app.services.backup_telegram import maybe_auto_send_backup

            tg_send = maybe_auto_send_backup({**snap, "status": "success"})
            with _jobs_lock:
                job = _jobs.get(job_id)
                if not job:
                    return
                if tg_send is None:
                    job["telegram"] = {"skipped": True}
                    _jobs[job_id] = job
                    return
                job["telegram"] = tg_send
                try:
                    from app.services.backup_telegram_queue import record_delivery

                    record_delivery(str(snap.get("backup_id") or ""), tg_send)
                except Exception:
                    pass
                logs = list(job.get("logs") or [])
                if tg_send.get("ok"):
                    logs.append(f"[{time.strftime('%H:%M:%S')}] Telegram: backup document sent")
                else:
                    err = tg_send.get("error") or "unknown"
                    logs.append(f"[{time.strftime('%H:%M:%S')}] Telegram send failed: {err}")
                job["logs"] = logs[-500:]
                _jobs[job_id] = job
        except Exception as exc:
            with _jobs_lock:
                job = _jobs.get(job_id)
                if job is not None:
                    job["telegram"] = {"ok": False, "error": str(exc)}
                    logs = list(job.get("logs") or [])
                    logs.append(f"[{time.strftime('%H:%M:%S')}] Telegram send failed: {exc}")
                    job["logs"] = logs[-500:]
                    _jobs[job_id] = job

    threading.Thread(
        target=_run,
        name=f"backup-tg-{job_id[:8] or 'auto'}",
        daemon=True,
    ).start()


def _create_backup_into(job_id: str, *, trigger: str) -> dict:
    """Like create_backup_bundle but writes into an existing job_id."""
    with _jobs_lock:
        job = _jobs.setdefault(job_id, {
            "job_id": job_id,
            "status": "running",
            "trigger": trigger,
            "logs": [],
            "progress": 0,
            "phase": "starting",
            "started_at": _utc_now(),
            "finished_at": None,
            "backup_id": None,
            "filename": None,
            "size_bytes": None,
            "manifest": None,
            "error": None,
        })
        job["status"] = "running"
        job["progress"] = max(int(job.get("progress") or 0), 2)
        job["phase"] = "starting"

    if not _CREATE_LOCK.acquire(blocking=False):
        job["status"] = "error"
        job["error"] = "Another backup is already running"
        job["finished_at"] = _utc_now()
        _log(job, job["error"])
        return dict(job)

    staging: Path | None = None
    partial: Path | None = None
    try:
        if not rebecca_ops.installed():
            raise RuntimeError("Rebecca is not installed on this server")
        if not REBECCA_ENV.is_file():
            raise RuntimeError("Rebecca .env not found")

        _set_progress(job, 5, "Checking free disk space…")
        disk_info = assert_enough_disk_for_backup()
        _log(
            job,
            "Disk preflight OK — "
            f"estimate≈{int(disk_info['estimate_bytes']) // (1024 * 1024)} MiB, "
            f"required≈{int(disk_info['required_bytes']) // (1024 * 1024)} MiB",
        )

        _set_progress(job, 8, "Reading Rebecca environment…")
        env_text = REBECCA_ENV.read_text(encoding="utf-8", errors="ignore")
        database = rebecca_ops.database_of(env_text)
        db_type = database.engine
        _set_progress(job, 14, f"Detected database: {db_type}")

        staging = Path(tempfile.mkdtemp(prefix="r-backup-", dir=str(WORK_DIR)))
        _set_progress(job, 22, "Collecting panel files…")
        _collect_extra_files(staging, job)

        _set_progress(job, 35, f"Dumping {db_type} database…")
        if database.sqlite:
            _dump_sqlite(Path(database.path), staging / "db.sqlite3", job)
        else:
            rebecca_ops.dump_mysql(database, staging / "db_backup.sql")

        # Verify dump artifact before zipping
        if db_type == "sqlite":
            dump_path = staging / "db.sqlite3"
            if not _dump_artifact_ok(dump_path, sql=False):
                raise RuntimeError(f"Database dump missing or empty: {dump_path.name}")
        else:
            dump_path = staging / "db_backup.sql"
            if not _dump_artifact_ok(dump_path, sql=True):
                raise RuntimeError(
                    f"Database dump missing, empty, or incomplete: {dump_path.name}"
                )
        from app.services.core_certs import collect_outside

        outside = collect_outside(dump_path, staging)
        if outside:
            _log(job, f"Included {len(outside)} certificate file(s) the cores use outside the panel folder")
        _set_progress(job, 55, f"Dump ready: {dump_path.name} ({dump_path.stat().st_size} bytes)")

        stats = live_panel_stats()
        counts = stats.get("counts") or {}
        # Prefer live COUNTs; fall back to full-file dump scan for UI specs.
        dump_meta = None
        if db_type == "sqlite":
            dump_counts = _sqlite_counts(dump_path)
        else:
            try:
                dump_meta = scan_sql_dump_file(dump_path)
                dump_counts = {t: (dump_meta.get("counts") or {}).get(t) for t in STAT_TABLES}
            except OSError:
                dump_meta = None
                dump_counts = {t: None for t in STAT_TABLES}
        counts = _merge_counts(counts, dump_counts)
        if any(isinstance(counts.get(t), int) for t in STAT_TABLES):
            _set_progress(
                job,
                62,
                "Panel counts: "
                + ", ".join(f"{k}={counts.get(k)}" for k in STAT_TABLES if counts.get(k) is not None),
            )
        else:
            _set_progress(job, 62, "Panel counts unavailable (live query + dump estimate both empty)")

        # Refuse only when the dump is *confirmed* empty vs a live panel with users.
        # Never treat "users DDL early / data late" as empty.
        live_users = (stats.get("counts") or {}).get("users")
        sqlite_n = dump_counts.get("users") if db_type == "sqlite" else None
        refuse_msg = assert_dump_compatible_with_live_users(
            db_type=db_type,
            dump_path=dump_path,
            live_users=live_users if isinstance(live_users, int) else None,
            dump_meta=dump_meta,
            sqlite_user_count=sqlite_n if isinstance(sqlite_n, int) else None,
        )
        if refuse_msg:
            raise RuntimeError(refuse_msg)

        version = rebecca_ops.version() or None

        warnings: list[str] = []
        skipped_files = list(job.get("skipped_files") or [])
        if skipped_files:
            warnings.append(f"{len(skipped_files)} file(s) could not be included")
            _log(job, f"WARN: {len(skipped_files)} file(s) skipped (first: {skipped_files[0]})")
        if db_type != "sqlite" and not _dump_footer_present(dump_path, db_type):
            warnings.append("db dump footer not found (dump may be incomplete)")
            _log(job, "WARN: database dump end marker not found — verify this backup before relying on it")

        manifest = {
            "format": "rclockmg-full-bundle",
            "format_version": 2,
            "created_at": _utc_now(),
            "trigger": trigger,
            "hostname": os.uname().nodename if hasattr(os, "uname") else "",
            "rebecca_version": version,
            "db_type": db_type,
            "versions": _component_versions(database, dump_path),
            "dump_sha256": _sha256_file(dump_path),
            "counts": {k: counts.get(k) for k in STAT_TABLES},
            **({"warnings": warnings, "skipped_files": skipped_files[:50]} if warnings else {}),
            "files": sorted(str(p.relative_to(staging)) for p in staging.rglob("*") if p.is_file()),
        }
        (staging / "rclockmg-manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        filename = f"rclockmg-{_stamp()}.zip"
        out_path = BACKUP_DIR / filename
        _set_progress(job, 72, f"Writing zip {filename}…")
        # A half-written archive must never appear in the list: the final name comes last.
        partial = out_path.with_suffix(".zip.partial")
        _write_zip(staging, partial)
        with partial.open("rb+") as fh:
            os.fsync(fh.fileno())

        _set_progress(job, 86, "Verifying backup archive…")
        verified = verify_backup_archive(partial)
        if not verified.get("ok"):
            raise RuntimeError(f"Backup integrity check failed: {verified.get('error')}")
        digest = verified["sha256"]
        manifest |= {
            "sha256": digest, "size_bytes": verified["size_bytes"], "filename": filename,
            "verified": True, "verified_at": verified["verified_at"], "crc_ok": True,
        }
        _set_progress(job, 88, "Integrity OK (sha256 + zip CRC)")

        from app.services.backup_settings import load_settings as _load_settings

        if ((_load_settings().get("integrity") or {})).get("restore_test") and not trigger.startswith("pre_"):
            from app.services.backup_check import restore_test

            _set_progress(job, 89, "Restoring the backup into an empty test database…")
            manifest["restore_test"] = restore_test(partial, log=lambda m: _log(job, m))
            if manifest["restore_test"]["ok"] is False:
                raise RuntimeError(f"This backup cannot be restored: {manifest['restore_test']['error']}")
        os.chmod(partial, 0o600)
        os.replace(partial, out_path)
        _write_sidecar_meta(out_path, manifest)

        job["backup_id"] = out_path.stem
        job["filename"] = filename
        job["size_bytes"] = out_path.stat().st_size
        job["manifest"] = manifest
        _set_progress(job, 90, f"Backup ready ({job['size_bytes']} bytes)")

        from app.services.backup_settings import update_settings
        update_settings({
            "last_backup": {
                "backup_id": job["backup_id"],
                "filename": filename,
                "created_at": manifest["created_at"],
                "size_bytes": job["size_bytes"],
                "db_type": db_type,
                "counts": manifest["counts"],
                "sha256": digest,
                "verified": bool(manifest.get("verified")),
            },
            "last_error": None,
        })

        # Apply retention after every successful create (count + optional days).
        try:
            cfg_ret = _load_settings()
            apply_retention(
                keep_count=int(cfg_ret.get("retention_count") or 10),
                keep_days=int(cfg_ret.get("retention_days") or 0),
            )
        except Exception as exc:
            _log(job, f"Retention warning: {exc}")

        # Backup is complete here. Telegram (if any) is queued by the caller
        # AFTER this function returns and the create lock is released.
        job["status"] = "success"
        job["progress"] = 100
        job["phase"] = "done"
        job["finished_at"] = _utc_now()
        _set_progress(job, 100, "Backup complete")
        return dict(job)
    except Exception as exc:
        job["status"] = "error"
        job["error"] = str(exc)
        job["finished_at"] = _utc_now()
        _log(job, f"ERROR: {exc}")
        try:
            from app.services.backup_settings import update_settings
            update_settings({"last_error": {"at": _utc_now(), "message": str(exc)}})
        except Exception:
            pass
        return dict(job)
    finally:
        _CREATE_LOCK.release()
        if staging and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if partial:
            partial.unlink(missing_ok=True)
