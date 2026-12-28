"""Read and change .env files, and find the certificates they name."""

import re
from pathlib import Path
from urllib.parse import unquote

from app.config import REBECCA_DATA, REBECCA_DIR


def read_env_var(text: str, key: str) -> str | None:
    # dotenv / python-decouple / docker compose all let the LAST assignment win, so a
    # backup .env with an old sqlite URL followed by the real mysql URL must resolve to
    # mysql. Horizontal whitespace only after "=" (``\s*`` used to swallow the newline
    # and read the NEXT line as the value of an empty ``KEY=``). Exact-case keys win;
    # a differently-cased duplicate is only used when no exact match exists.
    def _active(flags: int) -> list[str]:
        pattern = rf'^[ \t]*(?:export[ \t]+)?{re.escape(key)}[ \t]*=[ \t]*(.*?)[ \t]*$'
        return [
            m.group(1).strip()
            for m in re.finditer(pattern, text, re.MULTILINE | flags)
            if m.group(1).strip() and not m.group(1).strip().startswith("#")
        ]

    found = _active(0) or _active(re.IGNORECASE)
    if not found:
        return None
    raw = found[-1]
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        inner = raw[1:-1]
        if raw[0] == '"':
            inner = re.sub(r'\\(["\\])', r"\1", inner)
        return inner
    inline = re.search(r"\s#", raw)
    if inline:
        raw = raw[: inline.start()].strip()
    return raw.strip().strip('"').strip("'") or None


def _env_value_literal(value: str | None) -> str:
    v = "" if value is None else str(value)
    if '"' not in v and "\\" not in v:
        return f'"{v}"'
    if "'" not in v and "\\" not in v:
        return f"'{v}'"
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sqlite_fs_path_from_url(url: str) -> str | None:
    """Extract a normalized filesystem path from a SQLAlchemy SQLite URL.

    Handles the common Rebecca / SQLAlchemy forms without producing a leading
    double-slash path (``//var/...``), which breaks ``sqlite3`` URI mode
    (``file://var/...`` → ``invalid uri authority: var``):

    - ``sqlite+aiosqlite:////var/lib/rebecca/db.sqlite3`` (4+ slashes, absolute)
    - ``sqlite://///var/lib/...`` (extra slash from bad rebuilds)
    - ``sqlite:///relative.db`` (3 slashes, relative)
    - ``sqlite:///var/lib/...`` (3 slashes but absolute-looking — treat as abs)
    - ``sqlite://var/lib/...`` (mistaken host form)
    - query strings / fragments are stripped; percent-encoding is decoded
    """
    raw = (url or "").strip()
    if not raw or "sqlite" not in raw.lower():
        return None
    m = re.search(r"(?i)sqlite(?:\+\w+)?:(.+)$", raw)
    if not m:
        return None
    body = unquote(m.group(1).split("#", 1)[0].split("?", 1)[0].strip())
    if not body:
        return None

    if body.startswith("////"):
        # Absolute: sqlite:////abs or sqlite://///abs (normalize extra slashes)
        path = "/" + body.lstrip("/")
    elif body.startswith("///"):
        # SQLAlchemy relative (sqlite:///foo.db) — but many installs write
        # sqlite:///var/lib/... meaning an absolute Unix path.
        rel = body[3:]
        if rel.startswith("/"):
            path = "/" + rel.lstrip("/")
        elif rel.startswith(("var/", "opt/", "home/", "tmp/", "usr/", "data/")) or (
            "/" in rel and not rel.startswith((".", "./"))
        ):
            path = "/" + rel.lstrip("/")
        else:
            path = rel
    elif body.startswith("//"):
        # Host form: sqlite://localhost/tmp/x or mistaken sqlite://var/lib/...
        rest = body[2:]
        if "/" in rest:
            host, _, tail = rest.partition("/")
            if host in ("", "localhost", "127.0.0.1", "."):
                path = "/" + tail.lstrip("/")
            else:
                # Treat host as first path segment (fixes //var/lib/...)
                path = "/" + rest.lstrip("/")
        else:
            path = "/" + rest.lstrip("/")
    elif body.startswith("/"):
        path = "/" + body.lstrip("/")
    else:
        path = body

    path = path.strip()
    if not path:
        return None
    # Final collapse of accidental UNC-style leading slashes on Unix paths
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    return path


def _set_env_var_simple(text: str, key: str, value: str | None) -> str:
    """Set KEY=value, removing any prior duplicates of KEY (active or commented)."""
    pattern = rf"(?m)^\s*#?\s*{re.escape(key)}\s*=.*$"
    line = f"{key}={_env_value_literal(value)}"
    if re.search(pattern, text):
        # Drop all existing assignments, then append a single authoritative line.
        text = re.sub(pattern, "", text)
        text = re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"
        return text + line + "\n"
    return text.rstrip() + "\n" + line + "\n"


def _resolve_ssl_cert_path(path_str: str | None) -> Path | None:
    """Map container SSL paths to host paths under Rebecca install."""
    if not path_str:
        return None
    normalized = path_str.replace("\\", "/")
    if normalized.startswith("/var/lib/rebecca/"):
        host = REBECCA_DATA / normalized[len("/var/lib/rebecca/"):]
        if host.is_file():
            return host
    if normalized.startswith("/opt/rebecca/"):
        host = REBECCA_DIR / normalized[len("/opt/rebecca/"):]
        if host.is_file():
            return host
    p = Path(path_str)
    if p.is_file():
        return p
    for base in (REBECCA_DATA, REBECCA_DIR):
        candidate = base / path_str.lstrip("/")
        if candidate.is_file():
            return candidate
    # Same name below certs/: only when it is the one, or lies in a folder of the same domain.
    name = Path(normalized).name
    hits = sorted(h for h in (REBECCA_DATA / "certs").rglob(name) if h.is_file()) if name else []
    same_folder = [h for h in hits if h.parent.name == Path(normalized).parent.name]
    if len(same_folder or hits) == 1:
        return (same_folder or hits)[0]
    return p if p.is_absolute() else REBECCA_DIR / path_str


def _find_ssl_pair_under_certs(cert: str = "", key: str = "", host: str = "") -> tuple[Path, Path] | None:
    """A certificate and the key that belongs to it, from the panel's certs folder.

    The named files come first (wherever they are now), then the pair issued for the
    host, then the one that is valid longest.
    """
    from app.services import certificates

    roots = [REBECCA_DATA / "certs"]
    for c in certificates.locate(cert, roots):
        for k in certificates.locate(key, roots):
            if certificates.pair_ok(c, k):
                return c, k
    folder = Path((cert or "").replace("\\", "/")).parent.name
    for name in (host, folder):
        pair = certificates.find_pair(name.lower(), roots) if "." in name else None
        if pair:
            return pair
    # A self-signed one belongs to some inbound; browsers would reject the panel with it.
    pairs = [p for p in certificates.iter_pairs(roots) if not certificates.cert_info(p[0])["self_signed"]]
    return max(pairs, key=lambda p: certificates.cert_info(p[0])["expires"], default=None)


def _parse_env_lines(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, val = stripped.partition("=")
        out[key.strip()] = val.strip()
    return out


def engine_of_env(text: str) -> str | None:
    """Database engine an uploaded .env names."""
    url = (read_env_var(text, "SQLALCHEMY_DATABASE_URL") or read_env_var(text, "DATABASE_URL") or "").lower()
    for mark, engine in (("sqlite", "sqlite"), ("mariadb", "mariadb"), ("mysql", "mysql"), ("postgres", "postgresql")):
        if url.startswith(mark):
            return engine
    return None
