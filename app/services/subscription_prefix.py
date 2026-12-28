"""Public address of the panel and its subscriptions, and an optional Certbot certificate (fail-soft)."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from app.config import REBECCA_DATA
from app.services import rebecca_ops
from app.services.certificates import cert_info
from app.services.env_migration import _set_env_var_simple, read_env_var
from app.services.panel_access import resolve_rebecca_public_base

_SAFE_HOST = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)+"
    r"[a-zA-Z]{2,}$|^(?:\d{1,3}\.){3}\d{1,3}$"
)


def default_redirect_fields(env_text: str | None = None) -> dict:
    """Defaults for the migrate wizard redirect form."""
    text = rebecca_ops.env_text() if env_text is None else env_text
    base = resolve_rebecca_public_base(text or "")
    parsed = urlparse(base)
    host = (parsed.hostname or "").strip()
    port = parsed.port
    if not port:
        raw = (read_env_var(text or "", "UVICORN_PORT") or "8000").strip()
        try:
            port = int(raw)
        except ValueError:
            port = 8000
    scheme = (parsed.scheme or "https").lower()
    if scheme not in ("http", "https"):
        scheme = "https"
    return {
        "base": base,
        "domain": host,
        "port": int(port),
        "scheme": scheme,
    }


def normalize_public_base(
    domain: str | None,
    port: int | str | None = None,
    scheme: str | None = None,
    *,
    fallback: str | None = None,
) -> str:
    """Build ``scheme://host:port`` from wizard fields or fall back."""
    raw = (domain or "").strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        host = (parsed.hostname or "").strip()
        sch = (parsed.scheme or scheme or "https").lower()
        prt = parsed.port
    else:
        host = raw.split("/")[0].split(":")[0].strip().lower().rstrip(".")
        sch = (scheme or "https").lower().strip()
        prt = None
    if not host:
        return (fallback or "").rstrip("/")
    if sch not in ("http", "https"):
        sch = "https"
    if prt is None:
        try:
            prt = int(port) if port not in (None, "") else 8000
        except (TypeError, ValueError):
            prt = 8000
    if prt <= 0 or prt > 65535:
        prt = 8000
    return f"{sch}://{host}:{int(prt)}"


def is_plausible_hostname(host: str) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h or len(h) > 253:
        return False
    return bool(_SAFE_HOST.match(h))


def write_subscription_prefix(base: str, land: Path) -> None:
    """The address Rebecca puts into new links, and in .env the one r-redirect sends old links to."""
    base = base.strip().rstrip("/")
    with sqlite3.connect(land) as db:
        if not db.execute("UPDATE subscription_settings SET subscription_url_prefix=?", (base,)).rowcount:
            db.execute("INSERT INTO subscription_settings (id, subscription_url_prefix, created_at, updated_at) "
                       "VALUES (1, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)", (base,))
    rebecca_ops.write_env(_set_env_var_simple(rebecca_ops.env_text(), "SUBSCRIPTION_URL_PREFIX", base))


def write_ssl_env_paths(cert: Path, key: Path) -> bool:
    if not cert.is_file() or not key.is_file():
        return False
    text = _set_env_var_simple(rebecca_ops.env_text(), "UVICORN_SSL_CERTFILE", str(cert))
    text = _set_env_var_simple(text, "UVICORN_SSL_KEYFILE", str(key))
    # The panel refuses to start on a self-signed certificate it takes for a public one.
    ca_type = "private" if cert_info(cert)["self_signed"] else "public"
    rebecca_ops.write_env(_set_env_var_simple(text, "UVICORN_SSL_CA_TYPE", ca_type))
    return True


def _chmod_readable(path: Path) -> None:
    try:
        if path.is_dir():
            os.chmod(path, 0o755)
            for child in path.rglob("*"):
                try:
                    os.chmod(child, 0o755 if child.is_dir() else 0o644)
                except OSError:
                    pass
        elif path.is_file():
            os.chmod(path, 0o644)
    except OSError:
        pass


def install_cert_pair_into_rebecca(
    cert_src: Path,
    key_src: Path,
    domain: str,
) -> tuple[Path, Path] | None:
    """Copy cert/key into ``/var/lib/rebecca/certs/<domain>/`` with readable perms."""
    host = (domain or "").strip().lower().rstrip(".")
    if not host or not cert_src.is_file() or not key_src.is_file():
        return None
    dest_dir = REBECCA_DATA / "certs" / host
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        cert_dst = dest_dir / "fullchain.pem"
        key_dst = dest_dir / "privkey.pem"
        shutil.copy2(cert_src, cert_dst)
        shutil.copy2(key_src, key_dst)
        _chmod_readable(dest_dir)
        return cert_dst, key_dst
    except OSError:
        return None


def try_certbot_issue(
    domains: list[str],
    *,
    email: str | None = None,
    work_dir: Path | None = None,
) -> dict:
    """Optional Let's Encrypt issue (standalone). Never raises.

    Returns ``{ok, domains, cert, key, error, skipped}``.
    """
    hosts: list[str] = []
    for d in domains or []:
        h = (d or "").strip().lower().rstrip(".")
        if h.startswith("http://") or h.startswith("https://"):
            h = urlparse(h).hostname or ""
        h = (h or "").split(":")[0].strip().lower().rstrip(".")
        if h and is_plausible_hostname(h) and not re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", h):
            if h not in hosts:
                hosts.append(h)
    if not hosts:
        return {
            "ok": False,
            "skipped": True,
            "domains": [],
            "cert": "",
            "key": "",
            "error": "no valid domains for certbot",
        }
    certbot = shutil.which("certbot")
    if not certbot:
        return {
            "ok": False,
            "skipped": True,
            "domains": hosts,
            "cert": "",
            "key": "",
            "error": "certbot not installed",
        }

    wd = Path(work_dir) if work_dir else REBECCA_DATA / "certbot-work"
    try:
        wd.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {
            "ok": False,
            "skipped": False,
            "domains": hosts,
            "cert": "",
            "key": "",
            "error": f"work dir: {e}",
        }

    primary = hosts[0]
    cmd = [
        certbot, "certonly", "--standalone", "--non-interactive", "--agree-tos",
        "--preferred-challenges", "http",
        "--keep-until-expiring",
        "-d", primary,
    ]
    for extra in hosts[1:]:
        cmd.extend(["-d", extra])
    if email:
        cmd.extend(["--email", email])
    else:
        cmd.append("--register-unsafely-without-email")

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except Exception as e:
        return {
            "ok": False,
            "skipped": False,
            "domains": hosts,
            "cert": "",
            "key": "",
            "error": str(e),
        }

    live = Path("/etc/letsencrypt/live") / primary
    cert = live / "fullchain.pem"
    key = live / "privkey.pem"
    if proc.returncode == 0 and cert.is_file() and key.is_file():
        installed = install_cert_pair_into_rebecca(cert, key, primary)
        if installed:
            return {
                "ok": True,
                "skipped": False,
                "domains": hosts,
                "cert": str(installed[0]),
                "key": str(installed[1]),
                "error": "",
            }
        return {
            "ok": False,
            "skipped": False,
            "domains": hosts,
            "cert": str(cert),
            "key": str(key),
            "error": "issued but failed to copy into rebecca certs/",
        }

    err = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
    if len(err) > 800:
        err = "…" + err[-800:]
    return {
        "ok": False,
        "skipped": False,
        "domains": hosts,
        "cert": "",
        "key": "",
        "error": err or f"certbot exit {proc.returncode}",
    }


def manual_cert_guide(domains: list[str], *, lang: str = "en") -> list[str]:
    """Short manual steps when certbot was skipped/failed."""
    joined = ", ".join(domains) if domains else "your-domain.com"
    if lang == "fa":
        return [
            f"برای دامنه‌(ها)ی {joined} یک سرت multi-domain (SAN) بگیرید یا آپلود کنید.",
            "فایل‌ها را در /var/lib/rebecca/certs/<دامنه>/ بگذارید "
            "(fullchain.pem و privkey.pem) و دسترسی خواندن بدهید.",
            "در .env مقدارهای UVICORN_SSL_CERTFILE و UVICORN_SSL_KEYFILE را به همان مسیرها "
            "تنظیم و پنل + r-redirect را ری‌استارت کنید.",
            "قبل از صدور: DNS هر دامنه به این سرور و پورت 80 آزاد باشد.",
        ]
    if lang == "ru":
        return [
            f"Получите или загрузите multi-domain (SAN) сертификат для: {joined}.",
            "Положите fullchain.pem и privkey.pem в "
            "/var/lib/rebecca/certs/<domain>/ с правами чтения.",
            "Пропишите UVICORN_SSL_CERTFILE / UVICORN_SSL_KEYFILE в .env и "
            "перезапустите панель + r-redirect.",
            "Перед выпуском: DNS на этот сервер и свободный порт 80.",
        ]
    return [
        f"Obtain or upload a multi-domain (SAN) certificate for: {joined}.",
        "Place fullchain.pem and privkey.pem under "
        "/var/lib/rebecca/certs/<domain>/ with read permissions.",
        "Set UVICORN_SSL_CERTFILE and UVICORN_SSL_KEYFILE in .env, then restart "
        "the panel and r-redirect.",
        "Before issuing: point DNS to this server and free port 80.",
    ]
