"""Change the database engine of the Rebecca on this server, keeping all its data.

The new database is built beside the live one, which stays where it is and is never
deleted. Only the copy itself needs the panel to be down. ``run_with_rollback`` puts
the old settings back if anything fails.
"""

from __future__ import annotations

import asyncio
import secrets
import shutil
import subprocess
import time
import traceback
from pathlib import Path

from app.config import BACKUP_DIR, REBECCA_DATA
from app.services import db_copy, rebecca_ops
from app.services.env_migration import _set_env_var_simple, read_env_var
from app.services.migrators.base import MigrationJob
from app.services.rebecca_ops import Database
from app.services.safe_run import run_with_rollback
from app.services.sqlite_files import SIDE_SUFFIXES

SQLITE_FILE = REBECCA_DATA / "db.sqlite3"
_PACKAGE = {"mysql": "mysql-server", "mariadb": "mariadb-server"}
_CONFIG = {
    "mysql": Path("/etc/mysql/mysql.conf.d/rebecca.cnf"), "mariadb": Path("/etc/mysql/mariadb.conf.d/60-rebecca.cnf"),
}
# The settings Rebecca's own installer writes.
_CNF = """[mysqld]
bind-address=127.0.0.1
skip-name-resolve=ON
local-infile=0
symbolic-links=0
character-set-server=utf8mb4
collation-server=utf8mb4_unicode_ci
max_connections=200
"""
_jobs: dict[str, MigrationJob] = {}
_tasks: set[asyncio.Task] = set()


class SwitchRefused(ValueError):
    """The live install cannot be switched; nothing was changed."""


def get_switch_job(job_id: str) -> MigrationJob | None:
    return _jobs.get(job_id)


def get_running_switch_job() -> MigrationJob | None:
    return next((j for j in _jobs.values() if j.status in ("pending", "running")), None)


def local_server() -> str | None:
    """The database server installed on this machine; it can hold only one of the two."""
    for binary in ("mariadbd", "mysqld"):
        path = shutil.which(binary, path="/usr/sbin:/usr/bin:/usr/local/sbin:/usr/libexec")
        if path:
            version = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30).stdout
            return "mariadb" if "mariadb" in version.lower() else "mysql"
    return None


def switch_status() -> dict:
    """What the button shows: current engine, possible targets, and why not if blocked."""
    if not rebecca_ops.installed():
        return {"available": False, "reason": "not_installed", "targets": []}
    try:
        engine = rebecca_ops.database().engine
    except RuntimeError as exc:
        return {"available": False, "reason": "database", "detail": str(exc), "targets": []}
    if rebecca_ops.is_docker():
        return {"available": False, "reason": "docker_install", "current": engine, "targets": []}
    server = local_server()
    targets = [server] if server else ["mysql", "mariadb"]
    if engine != "sqlite":
        targets = ["sqlite", *targets]
    return {"available": True, "reason": None, "current": engine, "targets": [t for t in targets if t != engine]}


async def start_switch(target: str) -> MigrationJob:
    from app.services.panel_job_lock import acquire_panel_busy, ensure_panel_idle, release_panel_busy
    from app.services.panel_restore import explain_restore_error

    status = await asyncio.to_thread(switch_status)
    if not status["available"]:
        raise SwitchRefused(f"This install cannot be switched ({status['reason']})")
    if target not in status["targets"]:
        raise SwitchRefused(f"Target must be one of: {', '.join(status['targets'])}")
    ensure_panel_idle()
    job = MigrationJob()
    for old in [j for j in _jobs.values() if j.status in ("success", "error")][:-10]:
        _jobs.pop(old.job_id, None)
    _jobs[job.job_id] = job
    acquire_panel_busy(kind="change_db", job_id=job.job_id)

    async def _run() -> None:
        source = status["current"]
        try:
            job.status = "running"
            job.result = await run_with_rollback(
                job, kind="change_db", attempt=lambda _stronger: asyncio.to_thread(switch, job, target),
            )
            job.status = "success"
            job.set_progress(100, "Database changed")
        except Exception as exc:
            explain = explain_restore_error(exc)
            job.status = "error"
            job.message = explain["fa"]
            job.log(f"ERROR: {exc}")
            job.log(traceback.format_exc())
            job.result = {"error": str(exc), "error_explain": explain, "rollback": job.rollback, "backup_db": source}
        finally:
            release_panel_busy(job_id=job.job_id)

    task = asyncio.create_task(_run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return job


def switch(job: MigrationJob, engine: str) -> dict:
    from app.services.panel_access import get_panel_access_info

    env = rebecca_ops.env_text()
    old = rebecca_ops.database_of(env)
    job.add_secret(old.password)
    job.set_progress(10, f"Preparing an empty {engine} database...")
    if engine == "sqlite":
        new, set_aside = Database("sqlite", path=str(SQLITE_FILE)), _set_sqlite_aside(job)
    else:
        new, set_aside = _prepare_server(job, engine, env)
    rebecca_ops.migrate_up(old)  # a panel updated but not started since
    rebecca_ops.migrate_up(new)
    if new.sqlite:
        db_copy.settle(new.path)

    job.set_progress(40, "Stopping the panel...")
    down = time.monotonic()
    rebecca_ops.stop()
    job.set_progress(45, "Copying all data...")
    counts = db_copy.copy_rows(old, new, job.log)
    job.set_progress(80, "Switching to the new database...")
    rebecca_ops.write_env(_env_for(env, new))
    job.set_progress(88, "Starting the panel...")
    rebecca_ops.start()
    seconds = round(time.monotonic() - down)
    job.log(f"Panel is healthy on {engine}; it was down for {seconds}s")
    return {
        **get_panel_access_info(), "method": f"{old.engine} → {engine}", "backup_db": old.engine, "final_db": engine,
        "copy_stats": counts, "transfer_summary": db_copy.summary(counts), "downtime_seconds": seconds,
        "panel_healthy": True, "set_aside": set_aside,
    }


def _env_for(env: str, db: Database) -> str:
    values = {"REBECCA_DATABASE_FLAVOR": db.engine, "SQLALCHEMY_DATABASE_URL": db.url}
    if not db.sqlite:
        values |= {"MYSQL_DATABASE": db.name, "MYSQL_USER": db.user, "MYSQL_PASSWORD": db.password}
    for key, value in values.items():
        env = _set_env_var_simple(env, key, value)
    return env


def _set_sqlite_aside(job: MigrationJob) -> str | None:
    """A file of an earlier time is renamed, never deleted."""
    if not SQLITE_FILE.exists():
        return None
    kept = SQLITE_FILE.with_name(f"{SQLITE_FILE.name}.bak-{job.job_id}")
    if kept.exists():  # second attempt: what is there now came from the first
        for side in ("", *SIDE_SUFFIXES):
            SQLITE_FILE.with_name(SQLITE_FILE.name + side).unlink(missing_ok=True)
        return str(kept)
    for side in ("", *SIDE_SUFFIXES):
        path = SQLITE_FILE.with_name(SQLITE_FILE.name + side)
        if path.exists():
            path.rename(kept.with_name(kept.name + side))
    job.log(f"{SQLITE_FILE} held an older database; it was kept as {kept}")
    return str(kept)


def _password(env: str) -> str:
    """The one Rebecca's installer chose before, else a new one its rules accept."""
    return read_env_var(env, "MYSQL_PASSWORD") or f"{secrets.token_urlsafe(24)}-aA1"


def _prepare_server(job: MigrationJob, engine: str, env: str) -> tuple[Database, str | None]:
    """An empty database for Rebecca on this machine's server, installed first when missing."""
    if local_server() is None:
        _install_server(job, engine)
    db = Database(engine, user="rebecca", password=_password(env), name="rebecca")
    job.add_secret(db.password)
    secret = db.password.replace("\\", "\\\\").replace("'", "''")
    users = "".join(
        f"CREATE USER IF NOT EXISTS 'rebecca'@'{host}' IDENTIFIED BY '{secret}';\n"
        f"ALTER USER 'rebecca'@'{host}' IDENTIFIED BY '{secret}';\n"
        f"GRANT ALL PRIVILEGES ON `rebecca`.* TO 'rebecca'@'{host}';\n" for host in ("127.0.0.1", "localhost")
    )
    rebecca_ops.root_sql(
        f"CREATE DATABASE IF NOT EXISTS `rebecca` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n{users}FLUSH PRIVILEGES;\n"
    )
    counts = db_copy.live_counts(db, ("users",))
    kept = BACKUP_DIR / f"mysql-rebecca-before-{job.job_id}.sql"
    if counts["users"] is not None:
        if not kept.exists():
            rebecca_ops.dump_mysql(db, kept)
            job.log(f"The database rebecca held older data; it was saved to {kept}")
        rebecca_ops.drop_tables(db)
    return db, str(kept) if kept.exists() else None


def _install_server(job: MigrationJob, engine: str) -> None:
    if not shutil.which("apt-get"):
        raise RuntimeError(f"{engine} is not installed on this server and must be installed manually on this system")
    job.set_progress(12, f"Installing {_PACKAGE[engine]}...")
    for args in (["apt-get", "update"], ["apt-get", "install", "-y", _PACKAGE[engine]]):
        ok, out = rebecca_ops.run(args, timeout=1800, env={"DEBIAN_FRONTEND": "noninteractive"})
    if not ok:
        raise RuntimeError(f"{_PACKAGE[engine]} could not be installed: {out[-400:]}")
    _CONFIG[engine].parent.mkdir(parents=True, exist_ok=True)
    _CONFIG[engine].write_text(_CNF, encoding="utf-8")
    for args in (["systemctl", "enable", "--now", engine], ["systemctl", "restart", engine]):
        ok, out = rebecca_ops.run(args)
    if not ok:
        raise RuntimeError(f"The new {engine} server did not start: {out[-400:]}")
