"""Where the installed Rebecca is reached, and the short guide for after the install."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from app.panels import CREATE_ADMIN_CMD, DOCS_NODE_URL, PANEL_GITHUB_URL
from app.services import rebecca_ops
from app.services.env_migration import read_env_var
from app.services.public_ip import public_ip


def _has_ssl(env_text: str) -> bool:
    cert = read_env_var(env_text, "UVICORN_SSL_CERTFILE")
    key = read_env_var(env_text, "UVICORN_SSL_KEYFILE")
    return bool(cert and key and not str(cert).startswith("#") and not str(key).startswith("#"))


def _looks_like_ip(host: str | None) -> bool:
    if not host:
        return False
    return bool(re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", host.strip()))


def _hostname_from_url(val: str) -> str | None:
    raw = (val or "").strip()
    if not (raw.startswith("http://") or raw.startswith("https://")):
        return None
    host = urlparse(raw).hostname or ""
    if host and "." in host and host not in ("localhost", "127.0.0.1") and not _looks_like_ip(host):
        return host
    return None


def _guess_domain(env_text: str) -> str | None:
    for key in (
        "SUBSCRIPTION_URL_PREFIX",
        "XRAY_SUBSCRIPTION_URL_PREFIX",
        "XRAY_SUBSCRIPTION_URL",
        "SUBSCRIPTION_URL",
        "PUBLIC_URL",
        "UVICORN_PUBLIC_URL",
        "ALLOWED_ORIGINS",
    ):
        raw = read_env_var(env_text, key) or ""
        if key == "ALLOWED_ORIGINS":
            for part in re.split(r"[\s,]+", raw):
                host = _hostname_from_url(part.strip().rstrip("/"))
                if host:
                    return host
            continue
        host = _hostname_from_url(raw.strip().rstrip("/"))
        if host:
            return host
    cert = read_env_var(env_text, "UVICORN_SSL_CERTFILE") or ""
    m = re.search(r"/certs/([^/]+)/", cert.replace("\\", "/"))
    if m and "." in m.group(1) and m.group(1) != "ip" and not _looks_like_ip(m.group(1)):
        return m.group(1)
    return None


def resolve_rebecca_public_base(env_text: str | None = None) -> str:
    """Public Rebecca base URL (no trailing slash): domain preferred, else IP.

    Used for subscription redirect targets and related links. Prefer explicit
    subscription/public URL keys, then cert/ALLOWED_ORIGINS domain, then IP.
    """
    text = env_text if env_text is not None else rebecca_ops.env_text()
    for key in (
        "SUBSCRIPTION_URL_PREFIX",
        "XRAY_SUBSCRIPTION_URL_PREFIX",
        "XRAY_SUBSCRIPTION_URL",
        "SUBSCRIPTION_URL",
        "PUBLIC_URL",
        "UVICORN_PUBLIC_URL",
    ):
        val = (read_env_var(text, key) or "").strip().rstrip("/")
        if val.startswith("http://") or val.startswith("https://"):
            if val.endswith("/sub"):
                val = val[:-4]
            return val.rstrip("/")

    port = (read_env_var(text, "UVICORN_PORT") or "8000").strip() or "8000"
    scheme = "https" if _has_ssl(text) else "http"
    host = _guess_domain(text) or public_ip()
    return f"{scheme}://{host}:{port}"


def dashboard_path() -> str:
    """Path of the dashboard, which Rebecca keeps in its database."""
    path = ""
    try:
        conn = rebecca_ops.connect(rebecca_ops.database())
        try:
            cur = conn.cursor()
            cur.execute("SELECT dashboard_path FROM settings ORDER BY id LIMIT 1")
            path = str((cur.fetchone() or [""])[0] or "")
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - stopped database or older schema: the default is right for most
        pass
    return f"/{path.strip('/') or 'dashboard'}/"


def get_panel_access_info() -> dict:
    """Login URL, addresses and the guide for the installed Rebecca."""
    installed = rebecca_ops.installed()
    env = rebecca_ops.env_text()
    ip, port = public_ip(), str(rebecca_ops.port())
    path = dashboard_path() if installed else "/dashboard/"
    ssl, domain = _has_ssl(env), _guess_domain(env)
    public = f"https://{domain or ip}:{port}{path}"
    local = f"{'https' if ssl else 'http'}://localhost:{port}{path}"
    tunnel = f"ssh -L {port}:localhost:{port} root@{ip}"
    # Rebecca shows the dashboard only under a domain with a certificate, never under the bare address.
    ready = bool(ssl and domain)

    def section(title: str, *items: tuple[str, str | None]) -> dict:
        return {"title": title, "items": [{"text": text, "copy": copy} for text, copy in items]}

    guide = {
        "en": [
            section("1) Create an admin", ("If you have no admin yet, run this on the server:", CREATE_ADMIN_CMD)),
            section("2) Panel address", ("Dashboard URL:", public if ready else local), ("Config file:", "/opt/rebecca/.env")),
            *([] if ready else [section(
                "3) Without a domain and SSL", ("Rebecca opens its dashboard only under a domain with a certificate:", "rebecca ssl issue"),
                ("Until then, open a tunnel from your PC:", tunnel), ("Then open:", local))]),
            section("4) Nodes", ("Rebecca runs Xray on nodes only. Install rebecca-node on each server and add it in the panel:", DOCS_NODE_URL)),
        ],
        "fa": [
            section("۱) ساخت ادمین", ("اگر هنوز ادمین ندارید، روی سرور بزنید:", CREATE_ADMIN_CMD)),
            section("۲) آدرس پنل", ("لینک داشبورد:", public if ready else local), ("فایل تنظیمات:", "/opt/rebecca/.env")),
            *([] if ready else [section(
                "۳) بدون دامنه و SSL", ("ربکا داشبورد را فقط با دامنه و سرتیفیکیت باز می‌کند:", "rebecca ssl issue"),
                ("تا آن موقع از سیستم خودتان تونل بزنید:", tunnel), ("بعد این آدرس را باز کنید:", local))]),
            section("۴) نود", ("ربکا Xray را فقط روی نود اجرا می‌کند. روی هر سرور rebecca-node نصب و در پنل اضافه کنید:", DOCS_NODE_URL)),
        ],
        "ru": [
            section("1) Создать админа", ("Если админа ещё нет, выполните на сервере:", CREATE_ADMIN_CMD)),
            section("2) Адрес панели", ("URL дашборда:", public if ready else local), ("Файл настроек:", "/opt/rebecca/.env")),
            *([] if ready else [section(
                "3) Без домена и SSL", ("Rebecca открывает дашборд только по домену с сертификатом:", "rebecca ssl issue"),
                ("Пока его нет, откройте туннель с вашего ПК:", tunnel), ("Затем откройте:", local))]),
            section("4) Узлы", ("Rebecca запускает Xray только на узлах. Установите rebecca-node на каждый сервер и добавьте его в панели:", DOCS_NODE_URL)),
        ],
    }
    return {
        "installed": installed, "ssl": ssl, "domain": domain, "host": domain or ip, "ip": ip, "port": port,
        "dashboard_path": path, "public_url": public, "localhost_url": local, "login_url": public if ready else local,
        "ssh_tunnel": tunnel, "owner_cmd": CREATE_ADMIN_CMD, "db_type": rebecca_ops.database_type(),
        "version": rebecca_ops.version() if installed else None, "guide": guide, "node_url": DOCS_NODE_URL,
        "docs_url": PANEL_GITHUB_URL, "env_path": "/opt/rebecca/.env",
    }
