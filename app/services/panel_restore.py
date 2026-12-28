"""Restore a Rebecca backup into the Rebecca installed on this server, whatever engine each has.

Accepted are backups of this tool, Rebecca's own ``.rbbackup`` and script backups, and a bare
database file or dump. The backup is brought to the installed schema in a SQLite file first;
the live database is only replaced when that file is complete.
"""

from __future__ import annotations

import asyncio
import ipaddress
import shutil
import sqlite3
import tempfile
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from app.config import BACKUP_DIR, REBECCA_DATA, WORK_DIR
from app.services import core_certs, db_copy, rebecca_ops
from app.services.archive_guard import is_tar_or_zip, safe_extract_archive
from app.services.detect_upload import CUT_OFF, dump_cut_off, identify_database, identify_folder
from app.services.env_migration import _parse_env_lines, _set_env_var_simple, read_env_var
from app.services.migrators.base import BaseMigrator, MigrationJob
from app.services.panel_import.source_db import dump_engine, is_sqlite, open_file
from app.services.public_ip import public_ip

# Of this server, not of the backup.
_OWN_KEYS = ("SQLALCHEMY_DATABASE_URL", "DATABASE_URL", "REBECCA_DATABASE_FLAVOR", "REBECCA_DB_ENGINE")
_NOT_DATA = {"db.sqlite3", "db.sqlite3-wal", "db.sqlite3-shm", "mysql", "mariadb", "logs", "xray-core", "backup", "backups"}
_jobs: dict[str, MigrationJob] = {}
_tasks: set[asyncio.Task] = set()


def get_restore_job(job_id: str) -> MigrationJob | None:
    return _jobs.get(job_id)


def get_running_restore_job() -> MigrationJob | None:
    return next((j for j in _jobs.values() if j.status in ("pending", "running")), None)


# ── what is in the backup ────────────────────────────────────────────


def _unpack(path: Path, dest: Path) -> Path:
    if path.is_dir():
        return path
    dest.mkdir(parents=True, exist_ok=True)
    if is_tar_or_zip(path):
        safe_extract_archive(path, dest, allow_large=True)
    else:
        shutil.copy2(path, dest / path.name)
    return dest


def backup_root(folder: Path) -> Path:
    """The folder with the backup's own files; some archives wrap everything in one more."""
    while True:
        inside = [p for p in folder.iterdir() if p.name != "__MACOSX"]
        if len(inside) != 1 or not inside[0].is_dir() or inside[0].name in ("var", "opt", "files"):
            return folder
        folder = inside[0]


def _find_env(root: Path) -> Path | None:
    found = [*root.rglob("rebecca_env"), root / ".env", *sorted(root.rglob(".env"), key=lambda p: len(p.parts))]
    return next((p for p in found if p.is_file()), None)


def find_database(root: Path) -> dict | None:
    """{"path", "panel", "engine", "users", "file"} of the database to restore."""
    for note, names in (("manifest.json", ("database.sqlite3", "database.sql")),
                        ("rclockmg-manifest.json", ("db.sqlite3", "db_backup.sql"))):
        for name in names if (root / note).is_file() else ():
            if (root / name).is_file() and (hit := identify_database(root / name)):
                return {**hit, "path": str(root / name)}
    best = identify_folder(root)
    env = _find_env(root)
    url = (read_env_var(env.read_text(encoding="utf-8", errors="ignore"), "SQLALCHEMY_DATABASE_URL") or "") if env else ""
    if best and best["engine"] == "sqlite" and url.startswith(("mysql", "mariadb")):
        # An old SQLite file stays in the data folder of a panel that moved to MySQL.
        dumps = [{**hit, "path": str(p)} for p in backup_dumps(root) if (hit := identify_database(p))]
        best = next((d for d in dumps if d["panel"] == best["panel"]), best)
    return best


def backup_dumps(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.sql") if p.is_file() and dump_engine(p))


def resolve_backup_sqlite(root: Path) -> Path | None:
    hit = find_database(root)
    return Path(hit["path"]) if hit and hit["engine"] == "sqlite" else None


def _counts(path: Path, engine: str) -> dict[str, int]:
    if engine == "sqlite":
        found = db_copy.live_counts(rebecca_ops.Database("sqlite", path=str(path)))
    else:
        from app.services.sql_dump_counts import scan_sql_dump_file

        found = scan_sql_dump_file(path)["counts"]
    return {t: n for t, n in found.items() if isinstance(n, int)}


def _msg(en: str, fa: str, ru: str) -> dict:
    return {"en": en, "fa": fa, "ru": ru}


def analyze_rebecca_backup(upload_id: str | None = None, path: str | Path | None = None) -> dict:
    """What the restore would do with this backup. Changes nothing."""
    if path is None:
        from app.services.upload import get_upload_path

        path = get_upload_path(upload_id or "")
        if not path:
            raise FileNotFoundError("Upload not found")
    work = Path(tempfile.mkdtemp(prefix="r-backup-analyze-", dir=str(WORK_DIR)))
    try:
        root = backup_root(_unpack(Path(path), work / "files"))
        found = find_database(root)
        installed = rebecca_ops.database_type()
        warnings: list[dict] = []
        if not found:
            warnings.append(_msg(
                "No Rebecca database was found in this file", "در این فایل دیتابیس ربکا پیدا نشد",
                "В файле не найдена база Rebecca",
            ))
        elif found["panel"] != "rebecca":
            warnings.append(_msg(
                f"This is a backup of {found['panel']}, not of Rebecca. Use Migrate for it.",
                f"این بکاپ {found['panel']} است، نه ربکا. برایش از بخش مهاجرت استفاده کنید.",
                f"Это копия {found['panel']}, а не Rebecca. Используйте миграцию.",
            ))
        elif found["engine"] != "sqlite" and dump_cut_off(Path(found["path"])):
            warnings.append(CUT_OFF)
        if not installed:
            warnings.append(_msg("Install Rebecca on this server first", "ابتدا ربکا را روی این سرور نصب کنید",
                                 "Сначала установите Rebecca на этот сервер"))
        engine = found["engine"] if found else None
        return {
            "ok": not warnings, "warnings": warnings, "backup_db": engine, "installed_db": installed,
            "db_match": engine == installed, "soft_match": {engine, installed} == {"mysql", "mariadb"},
            "convert_blocked": False, "layout": "none", "has_env": bool(_find_env(root)),
            "table_counts": _counts(Path(found["path"]), engine) if found and found["panel"] == "rebecca" else {},
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ── the restore ──────────────────────────────────────────────────────


async def start_rebecca_restore(params: dict) -> MigrationJob:
    from app.services.panel_job_lock import acquire_panel_busy, ensure_panel_idle, release_panel_busy
    from app.services.safe_run import run_with_rollback
    from app.services.upload import get_upload_path

    path = get_upload_path(str(params.get("upload_id") or ""))
    if not path:
        raise ValueError("Upload not found")
    ensure_panel_idle()
    analysis = await asyncio.to_thread(analyze_rebecca_backup, path=path)
    if not analysis["ok"]:
        raise ValueError(analysis["warnings"][0]["en"])
    ensure_panel_idle()
    job = MigrationJob()
    for old in [j for j in _jobs.values() if j.status in ("success", "error")][:-10]:
        _jobs.pop(old.job_id, None)
    _jobs[job.job_id] = job
    acquire_panel_busy(kind="restore", job_id=job.job_id)

    async def _run() -> None:
        try:
            job.status = "running"
            restore = PanelRestore(job, {**params, "path": path})
            job.result = await run_with_rollback(
                job, kind="restore", attempt=lambda _stronger: restore.run(restore.params),
                allow_without_rollback=bool(params.get("allow_without_rollback")),
            )
            job.status = "success"
            job.set_progress(100, "Restore complete")
        except Exception as exc:
            explain = explain_restore_error(exc)
            job.status = "error"
            job.message = explain["fa"]
            job.log(f"ERROR: {exc}")
            job.log(traceback.format_exc())
            job.result = {"error": str(exc), "error_explain": explain, "rollback": job.rollback}
        finally:
            release_panel_busy(job_id=job.job_id)

    task = asyncio.create_task(_run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return job


class PanelRestore(BaseMigrator):
    async def run(self, params: dict) -> dict:
        from app.services.panel_access import get_panel_access_info
        from app.services.redirect_ops import restore_r_redirect_from_backup, retire_links_of_other_users

        job = self.job
        work = BACKUP_DIR / f"restore-{job.job_id}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, mode=0o700)
        try:
            job.set_progress(10, "Reading the backup...")
            root = backup_root(await asyncio.to_thread(_unpack, Path(params["path"]), work / "files"))
            found = await asyncio.to_thread(find_database, root)
            if not found or found["panel"] != "rebecca":
                raise RuntimeError("Rebecca database not found in backup")
            target = rebecca_ops.database()
            job.log(f"Backup: {found['engine']}, {found['users']} users → installed {target.engine}")
            staged = await asyncio.to_thread(self._staged, Path(found["path"]), work, params)

            job.set_progress(45, "Stopping the panel...")
            await asyncio.to_thread(rebecca_ops.stop)
            job.set_progress(50, "Putting certificates and settings back...")
            await asyncio.to_thread(_restore_files, root, job.log)
            certs = await asyncio.to_thread(core_certs.transfer, staged, [root], job.log)
            await asyncio.to_thread(self._merge_env, root)
            job.set_progress(60, f"Writing the new {target.engine} database...")
            landed = rebecca_ops.Database("sqlite", path=str(staged))
            counts = await asyncio.to_thread(db_copy.copy_rows, landed, target, job.log)
            job.set_progress(88, "Starting Rebecca...")
            await asyncio.to_thread(rebecca_ops.start)
            links = await restore_r_redirect_from_backup(self, root, work)
            if not links.get("present"):
                try:
                    links = await retire_links_of_other_users(self)
                except Exception as exc:  # noqa: BLE001 - the panel itself is restored
                    job.log(f"The service for old links was not checked: {exc}")
        finally:
            await asyncio.to_thread(shutil.rmtree, work, True)
        return {
            **get_panel_access_info(), "backup_db": found["engine"], "final_db": target.engine,
            "auto_db_convert": found["engine"] != target.engine, "copy_stats": counts,
            "transfer_summary": db_copy.summary(counts), "certificates": certs, "redirect_restore": links,
            "nodes_disabled": bool(params.get("disable_nodes_after_restore")), "panel_healthy": True,
        }

    def _staged(self, database: Path, work: Path, params: dict) -> Path:
        """The backup's rows in a SQLite file with the installed schema."""
        native = is_sqlite(database)
        source = open_file(database, work, self.job.log)
        source.close()
        self.job.set_progress(25, "Bringing the backup to the installed version...")
        staged = db_copy.upgrade_file(work / "source.sqlite3", work, self.job.log, native=native)
        with sqlite3.connect(staged) as db:
            if not db.execute("SELECT COUNT(*) FROM admins").fetchone()[0]:
                raise RuntimeError("The backup has no admin, so nobody could log in — nothing was replaced")
            if params.get("disable_nodes_after_restore"):
                db.execute("UPDATE nodes SET status='disabled'")
        return staged

    def _merge_env(self, root: Path) -> None:
        """Settings of the backup, database login of this server."""
        path = _find_env(root)
        if not path:
            return
        old, env = path.read_text(encoding="utf-8", errors="ignore"), rebecca_ops.env_text()
        for key in _parse_env_lines(old):
            value = read_env_var(old, key)
            if key in _OWN_KEYS or key.startswith("MYSQL_") or value is None:
                continue
            if key.startswith("UVICORN_SSL_"):
                continue  # below, as a set
            if key == "SUBSCRIPTION_URL_PREFIX" and _address_of_another_server(value):
                continue
            env = _set_env_var_simple(env, key, value)
        pair = [_certificate_here(read_env_var(old, k)) for k in ("UVICORN_SSL_CERTFILE", "UVICORN_SSL_KEYFILE")]
        if all(pair):
            env = _set_env_var_simple(env, "UVICORN_SSL_CERTFILE", str(pair[0]))
            env = _set_env_var_simple(env, "UVICORN_SSL_KEYFILE", str(pair[1]))
            env = _set_env_var_simple(env, "UVICORN_SSL_CA_TYPE", read_env_var(old, "UVICORN_SSL_CA_TYPE") or "public")
        rebecca_ops.write_env(env)
        self.job.log("Settings of the backup were taken over (.env); the database login of this server stays")


def _address_of_another_server(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return host != public_ip()


def _certificate_here(name: str | None) -> Path | None:
    """The file itself, else its copy: one from outside the data folder is kept in certs/."""
    path = Path(name or "/")
    return next((p for p in (path, REBECCA_DATA / "certs" / path.parent.name / path.name) if p.is_file()), None)


def _restore_files(root: Path, log) -> None:
    """Certificates, templates and the other files of the panel's data folder."""
    sources = [root / "var" / "lib" / "rebecca", root / "files" / "var_lib_rebecca", root / "rebecca_data"]
    data = next((p for p in sources if p.is_dir()), None)
    items = [p for p in data.iterdir() if p.name not in _NOT_DATA] if data else []
    items += [root / name for name in ("certs", "templates") if (root / name).is_dir()]
    for item in items:
        target = REBECCA_DATA / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)
        # An archive does not keep modes, and Rebecca refuses to start on a key others can read.
        for path in ([target] if target.is_file() else target.rglob("*")) if item.name != "templates" else ():
            path.chmod(0o700 if path.is_dir() else 0o600)
    if items:
        log("Restored to the data folder: " + ", ".join(sorted({p.name for p in items})))


# ── errors in plain words ────────────────────────────────────────────

_REASONS = (
    (("no space left", "not enough disk", "not enough free disk"), _msg(
        "The server's disk is full. Free some space and try again.",
        "فضای دیسک سرور کافی نیست. کمی فضا آزاد کنید و دوباره بزنید.",
        "На диске нет места. Освободите его и повторите.")),
    (("newer rebecca than",), _msg(
        "The backup is from a newer Rebecca. Run «rebecca update» on this server, then try again.",
        "بکاپ از نسخهٔ جدیدتر ربکاست. روی این سرور «rebecca update» را بزنید و دوباره امتحان کنید.",
        "Копия от более новой Rebecca. Выполните «rebecca update» и повторите.")),
    (("older than 1.0",), _msg(
        "The dump is from a very old Rebecca. Update that panel first and make a new backup.",
        "این دامپ از ربکای خیلی قدیمی است. اول همان پنل را آپدیت کنید و بکاپ تازه بگیرید.",
        "Дамп от очень старой Rebecca. Обновите ту панель и сделайте новую копию.")),
    (("damaged", "incomplete", "malformed", "not a database"), _msg(
        "The backup file is damaged or incomplete. Make the backup again.",
        "فایل بکاپ خراب یا ناقص است. دوباره بکاپ بگیرید.",
        "Файл копии повреждён или неполон. Сделайте копию заново.")),
    (("has no admin",), _msg(
        "The backup has no admin account, so it was not used.", "در بکاپ هیچ ادمینی نیست؛ برای همین استفاده نشد.",
        "В копии нет админа, поэтому она не использована.")),
    (("access denied", "can't connect to mysql", "root cannot use"), _msg(
        "The database server refused the login or is not running. Check it with «systemctl status mysql» or «mariadb».",
        "سرور دیتابیس ورود را نپذیرفت یا روشن نیست. با «systemctl status mysql» یا «mariadb» بررسی کنید.",
        "Сервер БД отклонил вход или не запущен. Проверьте «systemctl status mysql» или «mariadb».")),
    (("rebecca is not healthy", "rebecca did not start"), _msg(
        "Rebecca did not start after the change. Its own message is in the details.",
        "ربکا بعد از تغییر بالا نیامد. پیام خودش در جزئیات هست.",
        "Rebecca не запустилась после изменения. Её сообщение в деталях.")),
    (("could not be created, so a failure", "rollback point"), _msg(
        "Nothing was changed: a copy of the current panel to go back to could not be made.",
        "چیزی تغییر نکرد: نسخهٔ برگشت از پنل فعلی ساخته نشد.",
        "Ничего не изменено: не удалось создать копию текущей панели.")),
)


def explain_restore_error(exc: BaseException) -> dict:
    detail = str(exc)
    low = detail.lower()
    known = next((text for marks, text in _REASONS if any(m in low for m in marks)), None)
    return {**(known or dict.fromkeys(("en", "fa", "ru"), detail)), "detail": detail}

