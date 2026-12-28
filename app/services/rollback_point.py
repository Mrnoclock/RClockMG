"""Physical rollback point for the live Rebecca install.

A restore, a migration and an engine change all replace the live database and .env.
Before any of them starts we stop the panel for a moment and copy its files as they are,
and dump the database when a server holds it; if the job fails (or the wizard dies
half-way) the copy is put back and the previous panel is started again.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from app.config import BACKUP_HOME, REBECCA_DATA, REBECCA_DIR
from app.services import rebecca_ops
from app.services.sqlite_files import side_files

ROLLBACK_DIR = BACKUP_HOME / "rollback"
_CONFIG_MAX_BYTES = 8 * 1024 * 1024
# Free space that must remain after the copy so the job itself can still work.
_DISK_RESERVE = 512 * 1024 * 1024

LogFn = Callable[[str], None]


class RollbackUnavailable(RuntimeError):
    """A rollback point could not be created (nothing was changed)."""


def _sh(args: list[str], timeout: int = 300) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            args, cwd=str(REBECCA_DIR), capture_output=True, text=True,
            errors="replace", timeout=timeout,
        )
    except FileNotFoundError:
        return False, f"{args[0]}: command not found"
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    return proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            # Sparse files: allocated blocks, not apparent size.
            total += min(st.st_size, st.st_blocks * 512) if st.st_blocks else st.st_size
    return total


def _copy_tree(src: Path | str, dst: Path) -> None:
    """cp -a keeps owner/mode/xattrs; reflink makes it instant on btrfs/xfs."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["cp", "-a", "--reflink=auto", "--sparse=always", str(src), str(dst)],
        capture_output=True, text=True, errors="replace",
    )
    if proc.returncode != 0:
        raise OSError(f"copy {src} failed: {(proc.stderr or '').strip()[-300:]}")


def _mounts_in(path: Path) -> list[Path]:
    """``path`` itself and folders below it that are mount points (bind mounts included)."""
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [path] if os.path.ismount(path) else []
    points = [Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), ln.split()[4])) for ln in lines]
    return [m for m in points if m == path or path in m.parents]


def clear_folder(folder: Path) -> None:
    """Delete everything in a folder; the folder, a link to it and mounts in it stay."""
    folder = folder.resolve()
    mounts = _mounts_in(folder)
    for child in folder.iterdir():
        if child.is_symlink() or not child.is_dir():
            child.unlink()
        elif any(m == child or child in m.parents for m in mounts):
            clear_folder(child)
        else:
            shutil.rmtree(child)


def _config_files() -> list[Path]:
    out: list[Path] = []
    try:
        entries = sorted(REBECCA_DIR.iterdir())
    except OSError:
        return out
    for p in entries:
        try:
            if p.is_file() and p.stat().st_size <= _CONFIG_MAX_BYTES:
                out.append(p)
        except OSError:
            continue
    return out


def _panel_entries() -> list[Path]:
    """Top level of the panel data folder, without a database server's own data and old backups."""
    if not REBECCA_DATA.is_dir():
        return []
    skip = ("mysql", "mariadb", "logs", "backup", "backups")
    return [p for p in sorted(REBECCA_DATA.iterdir()) if p.name not in skip and ".bak" not in p.name]


def _redirect_files() -> list[Path]:
    """Config, code and unit of the service for old subscription links."""
    from app.services import redirect_ops as ro

    return [Path(ro.CONFIG_DIR), Path(ro.INSTALL_ROOT), Path(ro.SERVICE_FILE)]


def _redirect_active() -> bool:
    return _sh(["systemctl", "is-active", "--quiet", "r-redirect"], timeout=30)[0]


def _redirect_back(was_active: bool) -> None:
    _sh(["systemctl", "daemon-reload"], timeout=60)
    if was_active:
        _sh(["systemctl", "enable", "r-redirect"], timeout=60)
        _sh(["systemctl", "restart", "r-redirect"], timeout=60)


def _point_dir(job_id: str) -> Path:
    if not job_id or "/" in job_id or ".." in job_id:
        raise ValueError("invalid job id")
    return ROLLBACK_DIR / job_id


def discard(job_id: str) -> None:
    shutil.rmtree(_point_dir(job_id), ignore_errors=True)


def load(job_id: str) -> dict[str, Any] | None:
    try:
        data = json.loads((_point_dir(job_id) / "point.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("complete") else None


def still_needed() -> list[Path]:
    """Points whose files never went back completely: the only good copy of that panel."""
    if not ROLLBACK_DIR.is_dir():
        return []
    return [p for p in ROLLBACK_DIR.iterdir() if load(p.name) and not (p / "files_back").exists()]


def prune(*, everything: bool = False) -> None:
    """Drop leftovers of older jobs. ``everything``: a job succeeded, no old copy matters."""
    if not ROLLBACK_DIR.is_dir():
        return
    keep = [] if everything else still_needed()
    for p in ROLLBACK_DIR.iterdir():
        if p not in keep:
            shutil.rmtree(p, ignore_errors=True)


def _write_point(folder: Path, point: dict[str, Any]) -> None:
    tmp = folder / "point.json.tmp"
    tmp.write_text(json.dumps(point, indent=2), encoding="utf-8")
    os.replace(tmp, folder / "point.json")


def finish_snapshot(job_id: str, log: LogFn) -> dict[str, Any]:
    """The wizard died while the panel was stopped for the copy: nothing changed, start it."""
    try:
        running = json.loads((_point_dir(job_id) / "point.json").read_text(encoding="utf-8")).get("running")
    except (OSError, ValueError, AttributeError):
        running = False  # it had not been stopped yet
    if running:
        log("The panel was stopped for a copy that did not finish — starting it again")
        try:
            rebecca_ops.start()
        except RuntimeError as exc:
            log(str(exc))
            return {"ok": False, "reason": str(exc)[-300:]}
    discard(job_id)
    return {"ok": True, "nothing_changed": True}


def create(job_id: str, log: LogFn) -> dict[str, Any]:
    """Stop the panel, copy it, start it again. Raises RollbackUnavailable."""
    prune()
    panel = _panel_entries()
    config = _config_files()
    if not config or not rebecca_ops.installed():
        raise RollbackUnavailable(f"No Rebecca install found in {REBECCA_DIR}")
    try:
        database = rebecca_ops.database()
        need = _server_size(database)
    except Exception as exc:
        raise RollbackUnavailable(f"The live database cannot be read: {exc}") from exc
    if database.sqlite and not Path(database.path).is_file():
        raise RollbackUnavailable(f"The live database {database.path} was not found")
    if database.sqlite and REBECCA_DATA.resolve() not in Path(database.path).resolve().parents:
        panel += [Path(database.path), *side_files(Path(database.path))]
    need += sum(_dir_size(p) if p.is_dir() else p.stat().st_size for p in panel if p.exists())
    ROLLBACK_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(ROLLBACK_DIR, 0o700)
    free = shutil.disk_usage(ROLLBACK_DIR).free
    if free < need + _DISK_RESERVE:
        raise RollbackUnavailable(
            f"Not enough disk for a rollback point: need {(need + _DISK_RESERVE) >> 20} MB, "
            f"free {free >> 20} MB"
            + "".join(f". An earlier rollback did not finish; its copy is in {p}" for p in still_needed())
        )
    dest = _point_dir(job_id)
    dest.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    log(f"Creating rollback point ({max(1, need >> 20)} MB)…")
    running = rebecca_ops.is_running()
    # Known to the next start of the wizard, should this one die while the panel is stopped.
    _write_point(dest, {"job_id": job_id, "running": running, "complete": False})
    if running:
        try:
            rebecca_ops.stop()
        except RuntimeError as exc:
            raise RollbackUnavailable(str(exc)) from exc
    files: list[dict[str, Any]] = []

    def save(path: Path) -> None:
        """Copy what ``path`` leads to; a link is remembered next to it."""
        real = path.resolve()
        if not real.exists():
            return
        copy = f"files/{len(files)}"
        _copy_tree(real, dest / copy)
        files.append({
            "path": str(real), "copy": copy,
            "link": [str(path), os.readlink(path)] if path.is_symlink() else None,
        })

    try:
        linked = REBECCA_DATA / "db.sqlite3"
        extra = side_files(linked.resolve()) if linked.is_symlink() else []
        for p in [*panel, *config, *extra, *_redirect_files()]:
            save(p)
        if not database.sqlite:
            rebecca_ops.dump_mysql(database, dest / "database.sql")
        _write_point(dest, {
            "job_id": job_id, "created_at": time.time(), "running": running, "files": files, "complete": True,
            "redirect_active": _redirect_active(),
        })
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise RollbackUnavailable(str(exc)) from exc
    finally:
        if running:
            try:
                rebecca_ops.start()
            except RuntimeError as exc:  # not caused by the copy; the job starts it again anyway
                log(f"The panel does not answer after the copy: {exc}")
    log(f"Rollback point ready in {time.monotonic() - started:.0f}s")
    return {"job_id": job_id, "path": str(dest), "size_bytes": need}


def _server_size(database: rebecca_ops.Database) -> int:
    """About how large a dump gets; also proves that the login works."""
    if database.sqlite:
        return 0
    conn = rebecca_ops.connect(database)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COALESCE(SUM(data_length),0) FROM information_schema.tables WHERE table_schema=DATABASE()")
        return int(cur.fetchone()[0]) * 2  # numbers take more room as text
    finally:
        conn.close()


def _swap_in(copy: Path, live: Path, *, keep_copy: bool) -> None:
    """Replace ``live`` with ``copy`` so an interrupted rollback can be repeated."""
    failed = live.with_name(f"{live.name}.failed-rollback")
    shutil.rmtree(failed, ignore_errors=True)
    if live.is_dir() and not live.is_symlink() and copy.is_dir():
        # A mount point cannot be renamed or removed, only filled again.
        in_place = bool(_mounts_in(live))
        if not in_place:
            try:
                os.rename(live, failed)
            except OSError as exc:
                if exc.errno != errno.EBUSY:
                    raise
                in_place = True
        if in_place:
            clear_folder(live)
            _copy_tree(f"{copy}/.", live)
            return
    elif live.is_symlink() or live.is_file():
        if live in _mounts_in(live):
            shutil.copyfile(copy, live)
            return
        live.unlink()
    elif live.exists():
        os.rename(live, failed)
    if keep_copy:
        _copy_tree(copy, live)
    else:
        live.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(copy, live)
        except OSError:  # other filesystem
            _copy_tree(copy, live)
    shutil.rmtree(failed, ignore_errors=True)


def _put_link_back(path: Path, target: str) -> None:
    if path.is_symlink() and os.readlink(path) == target:
        return
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, path)


def rollback(job_id: str, log: LogFn, *, keep: bool = False, health_timeout: int = 180) -> dict[str, Any]:
    """Put the previous panel back. ``keep=True`` leaves the point usable for a retry."""
    point = load(job_id)
    if not point:
        return {"ok": False, "reason": "no_rollback_point"}
    src = _point_dir(job_id)
    started = time.monotonic()
    log("Restoring the previous panel from the rollback point…")
    try:
        rebecca_ops.stop()
        files = point["files"]
        links = {item["link"][0]: item["link"][1] for item in files if item["link"]}
        saved = {item["path"] for item in files} | set(links)
        for link, target in links.items():
            _put_link_back(Path(link), target)
        # SQLite would replay side files of the failed job into the old database.
        live = REBECCA_DATA / "db.sqlite3"
        for stale in {live, *side_files(live), *side_files(live.resolve())}:
            if str(stale) not in saved:
                stale.unlink(missing_ok=True)
        for p in _config_files():
            if str(p) not in saved and p.name.startswith(("docker-compose", "compose")):
                p.unlink(missing_ok=True)
        if "redirect_active" in point:  # not in points of an older version
            if not point["redirect_active"]:
                _sh(["systemctl", "disable", "--now", "r-redirect"], timeout=60)
            for p in _redirect_files():
                if str(p.resolve()) not in saved and p.exists():
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
        for item in files:
            # The copy is kept until everything is back.
            _swap_in(src / item["copy"], Path(item["path"]), keep_copy=True)
        if (src / "database.sql").is_file():  # .env is back, so this is the old database again
            rebecca_ops.load_mysql(rebecca_ops.database(), src / "database.sql")
    except Exception as exc:  # noqa: BLE001 - whatever it was, the copy must stay
        log(f"Rollback could not put everything back: {exc}. The copy is kept at {src}")
        return {"ok": False, "reason": str(exc), "path": str(src)}
    if not keep:
        (src / "files_back").touch()
    if "redirect_active" in point:
        _redirect_back(point["redirect_active"])
    healthy = not point.get("running")
    if not healthy:
        try:
            rebecca_ops.start(timeout=health_timeout)
            healthy = True
        except RuntimeError as exc:
            log(str(exc))
    if healthy:
        state = "back and healthy" if point.get("running") else "back; it was not running before, so it was not checked"
        log(f"Previous panel is {state} ({time.monotonic() - started:.0f}s)")
        if not keep:
            discard(job_id)
        return {"ok": True}
    log(f"Files are restored but the panel is not healthy yet. The copy is kept at {src}")
    (src / "files_back").touch()
    return {"ok": False, "reason": "panel_not_healthy", "path": str(src), "files_restored": True}
