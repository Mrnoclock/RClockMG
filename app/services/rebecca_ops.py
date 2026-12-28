"""The Rebecca installed on this server: its database, its service and its own CLI.

Rebecca runs as a systemd service (official installer) or in Docker Compose. Both keep
settings in /opt/rebecca/.env and data in /var/lib/rebecca.
"""

from __future__ import annotations

import json
import os
import shutil
import ssl
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import quote, unquote, urlsplit

from app.config import REBECCA_DATA, REBECCA_DIR, REBECCA_ENV
from app.services.env_migration import read_env_var, sqlite_fs_path_from_url

SERVICE = "rebecca"
ENGINES = ("sqlite", "mysql", "mariadb")
HEALTH_PATH = "/__rebecca_go/api_healthz"
_COMPOSE_NAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")


@dataclass(frozen=True)
class Database:
    """One database. ``path`` for SQLite, the rest for MySQL and MariaDB."""

    engine: str
    path: str = ""
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = ""
    password: str = ""
    name: str = ""

    @property
    def sqlite(self) -> bool:
        return self.engine == "sqlite"

    @property
    def url(self) -> str:
        if self.sqlite:
            return f"sqlite:///{self.path}"
        login = f"{quote(self.user, safe='')}:{quote(self.password, safe='')}"
        return f"mysql+pymysql://{login}@{self.host}:{self.port}/{self.name}"


def installed() -> bool:
    return REBECCA_ENV.is_file()


def env_text() -> str:
    try:
        return REBECCA_ENV.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def write_env(text: str) -> None:
    """Replace .env in one step, with the owner and mode it had."""
    tmp = REBECCA_ENV.with_name(".env.new")
    tmp.write_text(text, encoding="utf-8")
    if REBECCA_ENV.exists():
        shutil.copystat(REBECCA_ENV, tmp)
        stat = REBECCA_ENV.stat()
        os.chown(tmp, stat.st_uid, stat.st_gid)
    os.replace(tmp, REBECCA_ENV)


def database_of(env: str) -> Database:
    """The database an .env points at."""
    url = read_env_var(env, "SQLALCHEMY_DATABASE_URL") or read_env_var(env, "DATABASE_URL") or ""
    if not url or url.lower().startswith("sqlite"):
        path = Path(sqlite_fs_path_from_url(url) or REBECCA_DATA / "db.sqlite3")
        return Database("sqlite", path=str(path if path.is_absolute() else REBECCA_DIR / path))
    parts = urlsplit(url)
    if not parts.scheme.startswith(("mysql", "mariadb")):
        raise RuntimeError(f"Rebecca does not support the database of its own .env ({parts.scheme})")
    flavor = (read_env_var(env, "REBECCA_DATABASE_FLAVOR") or "").lower()
    if flavor not in ("mysql", "mariadb"):
        flavor = "mariadb" if parts.scheme.startswith("mariadb") or "mariadb" in _compose_text() else "mysql"
    return Database(
        flavor, host=parts.hostname or "127.0.0.1", port=parts.port or 3306, user=unquote(parts.username or ""),
        password=unquote(parts.password or ""), name=parts.path.strip("/") or "rebecca",
    )


def database() -> Database:
    return database_of(env_text())


def database_type() -> str | None:
    try:
        return database().engine if installed() else None
    except RuntimeError:
        return None


def connect(db: Database):
    """DB-API connection. Times are UTC, as Rebecca itself reads them."""
    if db.sqlite:
        return sqlite3.connect(db.path, timeout=60)
    import pymysql

    return pymysql.connect(
        host=db.host, port=db.port, user=db.user, password=db.password, database=db.name or None, charset="utf8mb4",
        init_command="SET time_zone='+00:00', FOREIGN_KEY_CHECKS=0, sql_mode=CONCAT(@@sql_mode, ',NO_AUTO_VALUE_ON_ZERO')", connect_timeout=15,
    )


# ── service ──────────────────────────────────────────────────────────


def compose_file() -> Path | None:
    return next((REBECCA_DIR / n for n in _COMPOSE_NAMES if (REBECCA_DIR / n).is_file()), None)


def _compose_text() -> str:
    path = compose_file()
    return path.read_text(encoding="utf-8", errors="ignore").lower() if path else ""


def is_docker() -> bool:
    """The same order of checks as Rebecca's own script."""
    try:
        mode = (REBECCA_DIR / ".install-mode").read_text(encoding="utf-8").strip().lower()
    except OSError:
        mode = ""
    if mode:
        return mode != "binary"
    return not (REBECCA_DIR / "bin" / "rebecca-server").is_file() and compose_file() is not None


def _compose(*args: str) -> list[str]:
    return ["docker", "compose", "-f", str(compose_file() or REBECCA_DIR / "docker-compose.yml"), "-p", SERVICE, *args]


def run(args: list[str], *, timeout: int = 300, env: dict | None = None, stdin: IO | None = None) -> tuple[bool, str]:
    try:
        done = subprocess.run(
            args, cwd=REBECCA_DIR if REBECCA_DIR.is_dir() else None, env={**os.environ, **(env or {})},
            stdin=stdin or subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
        )
    except FileNotFoundError:
        return False, f"{args[0]}: command not found"
    except subprocess.TimeoutExpired:
        return False, f"{args[0]}: timed out after {timeout}s"
    return done.returncode == 0, done.stdout.decode("utf-8", errors="replace").strip()


def restart_command() -> list[str]:
    return _compose("restart", SERVICE) if is_docker() else ["systemctl", "restart", SERVICE]


def is_running() -> bool:
    if is_docker():
        ok, out = run(_compose("ps", "-q", "--status", "running", SERVICE), timeout=60)
        return ok and bool(out)
    return run(["systemctl", "is-active", "--quiet", SERVICE], timeout=30)[0]


def stop() -> None:
    """Stop the panel only; a database server beside it keeps running."""
    ok, out = run(_compose("stop", "-t", "30", SERVICE) if is_docker() else ["systemctl", "stop", SERVICE])
    if not ok:  # it would go on writing into the database that is being replaced
        raise RuntimeError(f"Rebecca could not be stopped: {out[-300:]}")


def start(timeout: int = 180) -> None:
    """Start the panel and wait until it answers."""
    # "up" also reads a changed .env, which "start" does not.
    ok, out = run(_compose("up", "-d", SERVICE) if is_docker() else ["systemctl", "restart", SERVICE], timeout=600)
    if not ok:
        raise RuntimeError(f"Rebecca did not start: {out[-600:]}\n{logs()}")
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if healthy():
            return
        time.sleep(1)
    raise RuntimeError(f"Rebecca is not healthy after the change:\n{logs()}")


def logs(lines: int = 60) -> str:
    command = _compose("logs", "--no-color", "--tail", str(lines), SERVICE) if is_docker() else [
        "journalctl", "-u", SERVICE, "-n", str(lines), "--no-pager", "-o", "cat"]
    return run(command, timeout=60)[1][-1500:]


def port() -> int:
    text = (read_env_var(env_text(), "UVICORN_PORT") or "8000").strip()
    return int(text) if text.isdigit() else 8000


def healthy(timeout: float = 3.0) -> bool:
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    schemes = ("https", "http") if read_env_var(env_text(), "UVICORN_SSL_CERTFILE") else ("http", "https")
    for scheme in schemes:
        try:
            with opener.open(f"{scheme}://127.0.0.1:{port()}{HEALTH_PATH}", timeout=timeout) as answer:
                if answer.status == 200:
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            continue
    return False


def version() -> str:
    try:
        return str(json.loads((REBECCA_DIR / ".binary-release.json").read_text(encoding="utf-8")).get("tag") or "")
    except (OSError, ValueError):
        pass
    return run(_compose("images", "--format", "{{.Tag}}", SERVICE), timeout=30)[1][:40] if is_docker() else ""


# ── Rebecca's own CLI ────────────────────────────────────────────────


def cli_path() -> str | None:
    own = REBECCA_DIR / "bin" / "rebecca-cli"
    return str(own) if own.is_file() else shutil.which("rebecca-cli")


def migrate_up(db: Database, to: int | None = None) -> None:
    """Bring a database to the schema of the installed Rebecca (or to an older version)."""
    args = ["migrate", "up", *(["--to", str(to)] if to else [])]
    if is_docker():
        folder = [] if not db.sqlite else ["-v", f"{Path(db.path).parent}:{Path(db.path).parent}"]
        command = _compose("run", "--rm", "--no-deps", "-T", "-e", "SQLALCHEMY_DATABASE_URL", "-e", "REBECCA_ENV_FILE", *folder,
                           "--entrypoint", "rebecca-cli", SERVICE, *args)
    else:
        cli = cli_path()
        if not cli:
            raise RuntimeError(f"rebecca-cli was not found in {REBECCA_DIR}/bin — Rebecca is not installed on this server")
        command = [cli, *args]
    # An .env file wins over the environment in this CLI: without an empty one it would
    # find the live .env and migrate the live database instead of ``db``.
    ok, out = run(command, timeout=3600, env={"SQLALCHEMY_DATABASE_URL": db.url, "REBECCA_ENV_FILE": os.devnull})
    if not ok:
        raise RuntimeError(f"The database did not reach the schema of the installed Rebecca: {out[-600:]}")


# ── MySQL tools ──────────────────────────────────────────────────────


def _mysql_tool(kind: str, db: Database) -> list[str]:
    """Client or dump command: from the host, else from the database container."""
    names = {"client": ("mariadb", "mysql"), "dump": ("mariadb-dump", "mysqldump")}[kind]
    login = ["-h", db.host, "-P", str(db.port), "--protocol=tcp", "-u", db.user, "--default-character-set=utf8mb4"]
    if found := next((p for n in names if (p := shutil.which(n))), None):
        return [found, *login]
    if is_docker():
        for service in ("mariadb", "mysql"):
            if f"{service}:" in _compose_text():
                pick = " || ".join(f"command -v {n}" for n in names)
                inner = f'exec "$({pick})" "$@"'
                return _compose("exec", "-T", "-e", "MYSQL_PWD", service, "sh", "-c", inner, "sh", *login)
    raise RuntimeError("The MySQL/MariaDB client is not installed on this server (apt install mariadb-client)")


def dump_mysql(db: Database, target: Path) -> None:
    command = [*_mysql_tool("dump", db), "--single-transaction", "--quick", "--triggers", "--hex-blob",
               "--no-tablespaces", "--skip-lock-tables", db.name]
    with open(target, "wb") as out:
        os.chmod(target, 0o600)
        done = subprocess.run(command, stdout=out, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=7200,
                              env={**os.environ, "MYSQL_PWD": db.password}, cwd=REBECCA_DIR if REBECCA_DIR.is_dir() else None)
    if done.returncode:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"The Rebecca database could not be dumped: {done.stderr.decode(errors='replace')[-400:]}")


def load_mysql(db: Database, dump: Path) -> None:
    """Replace everything in the database with a dump."""
    drop_tables(db)
    with open(dump, "rb") as src:
        ok, out = run([*_mysql_tool("client", db), db.name], timeout=7200, env={"MYSQL_PWD": db.password}, stdin=src)
    if not ok:
        raise RuntimeError(f"The dump could not be loaded: {out[-400:]}")


def root_sql(sql: str) -> None:
    """Run SQL as root through the server's local socket, the way Rebecca's own installer does."""
    client = shutil.which("mysql") or shutil.which("mariadb")
    if not client:
        raise RuntimeError("The MySQL/MariaDB client is not installed on this server")
    done = subprocess.run([client, "--protocol=socket", "-uroot"], input=sql.encode(), capture_output=True, timeout=120)
    if done.returncode:
        raise RuntimeError(f"root cannot use the local database server: {done.stderr.decode(errors='replace')[-300:]}")


def drop_tables(db: Database) -> None:
    conn = connect(db)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema=DATABASE() AND table_type='BASE TABLE'")
            for (name,) in cur.fetchall():
                cur.execute(f"DROP TABLE IF EXISTS `{name}`")
        conn.commit()
    finally:
        conn.close()
