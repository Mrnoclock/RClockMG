"""Write a Rebecca database (SQLite, schema of the installed panel) from another panel's data."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
import unicodedata
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from app.services.panel_import.client_masks import final_mask, inbound_masks

PROTOCOLS = ("vmess", "vless", "trojan", "shadowsocks", "hysteria")
HYSTERIA = "hysteria"  # version 2
DEFAULT_SS_METHOD = "chacha20-ietf-poly1305"
NAME_MAX = 32  # user and admin names
VISION = "xtls-rprx-vision"
_FINGERPRINTS = {
    "chrome", "firefox", "safari", "ios", "android", "edge", "360", "qq", "random",
    "randomized", "randomizednoalpn", "unsafe",
}


def as_json(value: Any, default: Any = None) -> Any:
    """Decode a JSON column that may already be decoded, bytes, empty or broken."""
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        value = bytes(value).decode("utf-8", errors="replace")
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def served_links(port: int, tls: bool, path: str, public: dict[str, str], typed: dict[str, str]) -> dict:
    """Every address old links may have, for a panel with its own subscription server.

    ``public``: client type ("" for the normal one) → the address the panel put in the
    links instead, usually of a web server in front of it.
    """
    scheme = {port: tls}
    paths, typed = [path], dict(typed)
    for client, url in public.items():
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            continue
        secure = parts.scheme == "https"
        try:
            at = parts.port or (443 if secure else 80)
        except ValueError:
            continue
        scheme[at] = scheme.get(at, False) or secure
        below = parts.path.strip("/")
        if client:
            typed.setdefault(below, client)
        elif below not in paths:
            paths.append(below)
    return {
        "port": port, "https": scheme[port], "path": path, "paths": paths,
        "typed": {p: c for p, c in typed.items() if p not in paths},
        "extra_ports": [p for p in scheme if p != port], "plain_ports": [p for p, s in scheme.items() if not s],
    }


def link_paths(served: dict, name: str) -> tuple[list[str], dict[str, str]]:
    """``old_paths`` and ``typed_paths`` of one user."""
    def join(folder: str) -> str:
        return f"/{folder}/{name}" if folder else f"/{name}"

    return [join(p) for p in served["paths"]], {join(p): c for p, c in served["typed"].items()}


def set_vision_flow(config: dict) -> None:
    """Offer XTLS Vision on every VLESS inbound that can carry it (raw TCP with TLS/REALITY)."""
    for inbound in config.get("inbounds") or []:
        if can_vision(inbound):
            inbound.setdefault("settings", {}).setdefault("flow", VISION)


def can_vision(inbound: dict) -> bool:
    stream = inbound.get("streamSettings") or {}
    raw = stream.get("tcpSettings") or stream.get("rawSettings") or {}
    return (
        inbound.get("protocol") == "vless" and stream.get("network", "tcp") in ("tcp", "raw")
        and stream.get("security") in ("tls", "reality")
        and (raw.get("header") or {}).get("type", "none") == "none"
    )


def sql_time(value: Any) -> str | None:
    """Unix seconds, ISO text or datetime → the text form Rebecca stores (UTC)."""
    if value in (None, "", 0, "0"):
        return None
    if isinstance(value, (int, float)):
        try:
            value = dt.datetime.fromtimestamp(value, dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = re.sub(r" [+-]\d{4} \w+$", "", value.strip()).replace("Z", "+00:00")
        text = re.sub(r"\.(\d{6})\d+", r".\1", text)
        try:
            value = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
    if not isinstance(value, dt.datetime):
        return None
    if value.tzinfo is not None:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%d %H:%M:%S")


def epoch(value: Any) -> int | None:
    text = sql_time(value)
    return int(dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc).timestamp()) if text else None


def valid_uuid(value: Any) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return None


def derived(seed: str, purpose: str) -> bytes:
    """Stable bytes for a credential the source does not have, so a re-run repeats them."""
    return hashlib.sha256(f"rclock:{purpose}:{seed}".encode()).digest()


def _signature(data: str, secret: str) -> str:
    digest = hmac.new(secret.encode(), data.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def subscription_token(user_id: int, secret: str) -> str:
    """A signed subscription token that Rebecca accepts."""
    data = base64.urlsafe_b64encode(f"v3,{int(user_id)},{int(time.time()) + 1}".encode()).decode().rstrip("=")
    return f"{data}.{_signature(data, secret)}"


def token_is_valid(token: str, secret: str) -> bool:
    data, _, signature = token.partition(".")
    return hmac.compare_digest(_signature(data, secret).encode(), signature.encode())


_LATIN = {
    **dict(zip("اآبپتثجحخدذرزژسشصضطظعغفقکكگلمنوهیيئة", (
        "a a b p t s j h kh d z r z zh s sh s z t z a gh f gh k k g l m n v h y y y h").split())), "چ": "ch",
    **dict(zip("абвгдеёжзийклмнопрстуфхцчшщыэюя", (
        "a b v g d e e zh z i y k l m n o p r s t u f kh ts ch sh sch y e yu ya").split())),
}


def panel_username(name: str) -> str:
    """Rebecca takes Latin letters, digits and ``-_@.``. Other names (Persian, Cyrillic, emoji)
    are written in Latin."""
    if re.fullmatch(r"[A-Za-z0-9@._-]+", name):
        return name
    out = "".join(_LATIN.get(c, _LATIN.get(c.lower(), c)) for c in unicodedata.normalize("NFKC", name))
    out = "".join(str(unicodedata.digit(c, "")) or c for c in out)
    out = unicodedata.normalize("NFKD", out).encode("ascii", "ignore").decode()
    out = re.sub(r"[^A-Za-z0-9@.-]+", "_", out)
    out = re.sub(r"([-_@.])[-_@.]+", r"\1", out).strip("-_@.")
    return out if len(out) >= 3 else f"user_{out}".rstrip("_")


# Everything else in the installed panel belongs to the users, services and hosts that are replaced.
_KEPT_TABLES = {
    "goose_db_version", "admins", "admin_api_keys", "admin_sessions", "admin_usage_logs", "admin_push_subscriptions",
    "auth_secrets", "nodes", "settings", "panel_settings", "subscription_settings", "subscription_domains",
    "telegram_settings", "default_certificates", "web_push_config", "mcp_settings", "mcp_memories", "mcp_tokens",
    "warp_accounts", "nordvpn_settings", "outbound_subscriptions", "panel_defaults", "master_usage",
    "node_control_transports", "node_revoked_control_identities", "pending_node_certificates", "notification_rules",
    "haproxy_configs", "haproxy_targets", "haproxy_templates",
}


class Landing:
    """One open target database plus everything worth telling the operator."""

    def __init__(self, path: Path, *, merge: bool = False, server_ip: str = ""):
        """``merge`` keeps the users and inbounds that are already in the database."""
        self.server_ip = server_ip or "{SERVER_IP}"
        self.path = Path(path)
        self.db = sqlite3.connect(str(self.path))
        self.db.row_factory = sqlite3.Row
        self.now = sql_time(time.time())
        self._columns: dict[str, set[str]] = {}
        self._names: dict[str, set[str]] = {k: set() for k in ("users", "admins", "services", "nodes")}
        self._masks: dict[str, dict] = {}
        self._keys: set[str] = set()
        self._services: dict[int, dict] = {}  # id → name and inbound tags
        self._joined: dict[frozenset[int], int] = {}
        self._admins: dict[int, set[int] | None] = {}  # admins made here → their services, None for all
        self._has_config = False
        self.tags: dict[str, int] = {}
        self.protocols = PROTOCOLS
        self.links: list[dict] = []
        self.renamed: dict[str, int] = {}  # former name → id
        self.notes: Counter[str] = Counter()
        self.samples: dict[str, list[str]] = {}
        self.merge = merge
        if merge:
            self.tags = {r["tag"]: r["id"] for r in self.db.execute("SELECT id, tag FROM inbounds")}
            self._names["users"] = {r[0].casefold() for r in self.db.execute("SELECT username FROM users WHERE username IS NOT NULL")}
            self._names["services"] = {r[0].casefold() for r in self.db.execute("SELECT name FROM services")}
            self._keys = {r[0] for r in self.db.execute("SELECT credential_key FROM users WHERE credential_key IS NOT NULL")}
        else:
            for (table,) in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                if table not in _KEPT_TABLES and not table.startswith("sqlite_"):
                    self.db.execute(f'DELETE FROM "{table}"')
            # Nodes that are already here run the imported configuration.
            self.db.execute("UPDATE nodes SET xray_config_mode='default', xray_config=NULL")
        self._names["nodes"] = {str(r[0]).casefold() for r in self.db.execute("SELECT name FROM nodes")}
        self._kept_admins = {
            str(r["username"]).casefold(): r["id"]
            for r in self.db.execute("SELECT id, username FROM admins WHERE status != 'deleted'")
        }
        self._names["admins"].update(self._kept_admins)

    def finish(self) -> None:
        """Connect services with hosts and admins, and queue the new configuration for the nodes."""
        served: set[str] = set()
        for service_id, service in self._services.items():
            for n, host in enumerate(self.db.execute("SELECT id, inbound_tag, is_disabled FROM hosts ORDER BY id").fetchall()):
                if host["inbound_tag"] in service["tags"]:
                    self.insert("service_hosts", service_id=service_id, host_id=host["id"], sort=n, created_at=self.now)
                    if not host["is_disabled"]:
                        served.add(host["inbound_tag"])
        for tag in sorted({t for s in self._services.values() for t in s["tags"]} - served):
            self.note("inbound_without_host", tag)
        for admin_id, services in self._admins.items():
            for service_id in self._services if services is None else services:
                self.insert("service_admins", admin_id=admin_id, service_id=service_id, created_at=self.now, updated_at=self.now)
        if not self.merge:
            for node in self.db.execute("SELECT id FROM nodes WHERE status NOT IN ('disabled', 'deleted')").fetchall():
                self.insert(
                    "node_operations", operation_type="sync_config", node_id=node["id"], payload={"node_id": node["id"]},
                    status="pending", attempts=0, idempotency_key=os.urandom(16).hex(), created_at=self.now, updated_at=self.now,
                )
        self.db.commit()

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    def note(self, code: str, item: Any = "") -> None:
        """Count something that could not be carried over one-to-one, with examples."""
        self.notes[code] += 1
        kept = self.samples.setdefault(code, [])
        if item and len(kept) < 5:
            kept.append(str(item)[:80])

    def columns(self, table: str) -> set[str]:
        if table not in self._columns:
            self._columns[table] = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
        return self._columns[table]

    def insert(self, table: str, **values: Any) -> int:
        """Insert the columns this panel version has; JSON is encoded here."""
        known = self.columns(table)
        row = {
            k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
            for k, v in values.items() if k in known
        }
        cur = self.db.execute(
            f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
            list(row.values()),
        )
        return int(cur.lastrowid)

    def unique(self, kind: str, name: Any, limit: int, fallback: str) -> str:
        """A name that is unique without regard to case, the way MySQL compares it."""
        base = re.sub(r"[\x00-\x1f]", "", str(name or "")).strip()
        base = base.replace("/", "-")[:limit] or fallback  # names are part of API paths
        name, n, used = base, 1, self._names[kind]
        while name.casefold() in used:
            n += 1
            tail = f"_{n}"
            name = base[: limit - len(tail)] + tail
        used.add(name.casefold())
        return name

    def by_uuid(self) -> dict[str, dict]:
        """Users already here, by VLESS id."""
        found = {}
        own = {
            r["user_id"]: (as_json(r["settings"], {}) or {}).get("id")
            for r in self.db.execute("SELECT user_id, settings FROM user_credentials WHERE type='vless'")
        }
        for row in self.db.execute("SELECT id, username, credential_key FROM users WHERE status != 'deleted'"):
            if uid := valid_uuid(own.get(row["id"]) or row["credential_key"]):
                found[uid] = {"id": row["id"], "username": row["username"]}
        return found

    # ── configuration ────────────────────────────────────────────────

    def core(self, name: str, config: dict, *, keep_tags: bool = False) -> tuple[int, dict[str, str]]:
        """Store an xray config. Returns its node id (0 for the panel's own) and old tag → stored tag.

        Rebecca has one main configuration; any other lives on a node. Further ones therefore get
        a switched-off node of their own, which the operator connects to a real server.
        ``keep_tags``: the same tag in two configurations means the same inbound.
        """
        renamed = self._clean(config := dict(config), keep_tags)
        self._register(config)
        if not self._has_config:
            self._has_config = True
            self.insert("xray_config", id=1, data=config, created_at=self.now, updated_at=self.now)
            return 0, renamed
        self.note("core_on_node", name)
        return self.node(name, "", config=config, status="disabled", note="RClockMG: install rebecca-node and set the address"), renamed

    def extra_config(self, config: dict) -> dict:
        """A configuration for nodes that exist, with its inbounds registered. Tags stay."""
        self._clean(config := dict(config), True)
        self._register(config)
        return config

    def _register(self, config: dict) -> None:
        for inbound in config["inbounds"]:
            if inbound.get("protocol") in self.protocols and inbound["tag"] not in self.tags:
                self.tags[inbound["tag"]] = self.insert("inbounds", tag=inbound["tag"])
        self._masks.update(inbound_masks([config]))

    def node(self, name: Any, address: str, *, config: dict | None = None, **extra: Any) -> int:
        return self.insert("nodes", **{
            "name": self.unique("nodes", name, 200, "node"), "address": str(address)[:256], "port": 62050, "api_port": 62051,
            "status": "disabled", "last_status_change": self.now, "created_at": self.now,
            "xray_config_mode": "custom" if config else "default", "xray_config": config, **extra,
        })

    def _clean(self, config: dict, keep_tags: bool) -> dict[str, str]:
        renamed: dict[str, str] = {}
        inbounds = [x for x in config.get("inbounds") or [] if isinstance(x, dict) and not _is_api(x)]
        for key in ("api", "stats", "policy"):  # Rebecca adds its own
            config.pop(key, None)
        # Neither Xray nor the panel accepts Hysteria without TLS, and one bad inbound stops the core.
        for bad in [x for x in inbounds if x.get("protocol") == HYSTERIA
                    and (x.get("streamSettings") or {}).get("security") != "tls"]:
            inbounds.remove(bad)
            self.note("unsupported_inbound", f"{bad.get('tag')} (hysteria without TLS)")
        config["inbounds"] = inbounds
        routing = config.get("routing")
        if isinstance(routing, dict):
            config["routing"] = {**routing, "rules": [
                r for r in routing.get("rules") or []
                if isinstance(r, dict) and str(r.get("outboundTag")).lower() not in ("api", "api_outbound")
            ]}
        if not config.get("outbounds"):
            config["outbounds"] = [{"protocol": "freedom", "tag": "DIRECT"}]
        for n, inbound in enumerate(inbounds, 1):
            old = str(inbound.get("tag") or f"{inbound.get('protocol', 'inbound')}-{inbound.get('port', n)}")
            base = old.replace(",", "-").replace("<=>", "-")[:250]
            tag, k = base, 1
            while tag in renamed.values() or (tag in self.tags and not keep_tags):
                k += 1
                tag = f"{base[:245]}_{k}"
            renamed[old], inbound["tag"] = tag, tag
            reality = (inbound.get("streamSettings") or {}).get("realitySettings")
            if isinstance(reality, dict) and not reality.get("privateKey"):
                reality["privateKey"] = _x25519_private_key()
            if not isinstance(inbound.get("settings"), dict):
                inbound["settings"] = {}
            settings = inbound["settings"]
            if inbound.get("protocol") in self.protocols:
                settings["clients"] = []
                if inbound["protocol"] == "vless" and settings.get("decryption", "none") == "none":
                    settings["decryption"] = "none"
                    settings.pop("encryption", None)
        if any(old != new for old, new in renamed.items()):
            for rule in (config.get("routing") or {}).get("rules") or []:
                if isinstance(rule.get("inboundTag"), list):
                    rule["inboundTag"] = [renamed.get(t, t) for t in rule["inboundTag"]]
        return renamed

    def configs(self) -> list[tuple[str, int, dict]]:
        """(table, row id, configuration) of every xray config in this database."""
        return stored_configs(self.db)

    def set_flow(self, tags: Iterable[str], flow: str = VISION) -> None:
        """Rebecca keeps the VLESS flow with the inbound, not with the user."""
        wanted = set(tags)
        for table, row_id, config in self.configs():
            hits = [x for x in config["inbounds"] if x["tag"] in wanted and can_vision(x)]
            for inbound in hits:
                inbound["settings"]["flow"] = flow
            if hits:
                store_config(self.db, table, row_id, config)

    def host(self, tag: str, remark: Any, address: Any, port: Any = None, **extra: Any) -> int | None:
        if tag not in self.tags:
            return None
        addresses = [a.replace("{SERVER_IP}", self.server_ip) for a in _split(address)] or [self.server_ip]
        names, hosts = _split(extra.get("sni")), _split(extra.get("host"))
        own = extra.get("finalmask")
        mask, lost = final_mask(extra.get("fragment_settings"), extra.get("noise_settings"), own, self._masks.get(tag))
        if lost:
            self.note("host_mask_dropped", remark or tag)
        if (mask or own) and not extra.get("is_disabled"):
            self.note("host_mask_client_formats", remark or tag)
        security = str(extra.get("security") or "inbound_default").lower()
        if security == "none":
            # Rebecca reads "none" as "like the inbound".
            self.note("host_security_none", remark or tag)
        fingerprint = str(extra.get("fingerprint") or "none").lower()
        return self.insert(
            "hosts", remark=str(remark or tag)[:256], inbound_tag=tag, port=_port(port),
            address=addresses[0][:256], address_options=addresses if len(addresses) > 1 else None,
            sni=names[0][:1000] if names else None, sni_options=names if len(names) > 1 else None,
            host=hosts[0][:1000] if hosts else None, host_options=hosts if len(hosts) > 1 else None,
            path=str(extra["path"])[:256] if extra.get("path") else None,
            security=security if security in ("tls", "reality") else "inbound_default",
            alpn=",".join(a for a in _split(extra.get("alpn")) if a in ("h2", "h3", "http/1.1")) or "none",
            fingerprint=fingerprint if fingerprint in _FINGERPRINTS else "none",
            allowinsecure=1 if extra.get("allowinsecure") else None,
            is_disabled=int(bool(extra.get("is_disabled"))), mux_enable=int(bool(extra.get("mux_enable"))),
            random_user_agent=int(bool(extra.get("random_user_agent"))),
            use_sni_as_host=int(bool(extra.get("use_sni_as_host"))), finalmask=mask or own or None,
            pinned_peer_cert_sha256=extra.get("pinned_peer_cert_sha256") or None,
            verify_peer_cert_by_name=",".join(_split(extra.get("verify_peer_cert_by_name"))) or None,
            client_settings=extra.get("client_settings") or None,
        )

    def group(self, name: Any, tags: Iterable[str]) -> int:
        """A set of inbounds users can have. In Rebecca that is a service."""
        tags = {t for t in tags if t in self.tags}
        if self.merge:  # a second run uses the service of the first
            row = self.db.execute("SELECT id FROM services WHERE name=?", (str(name),)).fetchone()
            if row:
                return int(row["id"])
        name = self.unique("services", name, 128, "service")
        service_id = self.insert("services", name=name, created_at=self.now, updated_at=self.now)
        self._services[service_id] = {"name": name, "tags": tags}
        return service_id

    def service_tags(self, service_id: int) -> set[str]:
        return self._services[service_id]["tags"]

    def _one_service(self, groups: Iterable[int]) -> int | None:
        """A Rebecca user has one service: several groups become one that holds all their inbounds."""
        ids = frozenset(groups)
        if len(ids) < 2:
            return next(iter(ids), None)
        if ids not in self._joined:
            parts = [self._services[i] for i in sorted(ids)]
            tags = set().union(*(p["tags"] for p in parts))
            same = next((i for i in sorted(ids) if self._services[i]["tags"] == tags), None)
            self._joined[ids] = same or self.group(" + ".join(p["name"] for p in parts), tags)
            if not same:
                self.note("groups_joined", " + ".join(p["name"] for p in parts))
        return self._joined[ids]

    # ── people ───────────────────────────────────────────────────────

    def admin(
        self, username: Any, hashed_password: Any, *, role: str = "standard", services: Iterable[int] | None = None,
        **extra: Any,
    ) -> int | None:
        """Only bcrypt hashes work here; anything else cannot log in and is skipped.

        An admin of the same name in the installed panel is kept as it is.
        ``services``: the only ones this admin may use; None for every one.
        """
        kept = self._kept_admins.get(str(username or "").strip().casefold())
        if kept:
            self.note("admin_kept", username)
            return kept
        if not re.match(r"^\$2[abxy]\$\d\d\$.{53}$", str(hashed_password or "")):
            self.note("admin_password_unusable", username)
            return None
        admin_id = self.insert("admins", **{
            "username": self.unique("admins", username, NAME_MAX, "admin"), "hashed_password": str(hashed_password),
            "role": role, "permissions": {}, "created_at": self.now, "status": "active", **extra,
        })
        if role == "standard":
            self._admins[admin_id] = None if services is None else set(services)
        return admin_id

    def user(
        self, username: Any, groups: Iterable[int], *, uid: Any = None, trojan: Any = None,
        ss_password: Any = None, ss_method: Any = None, hysteria: Any = None, vmess_id: Any = None, masque: Any = None,
        status: str = "active", used: Any = 0, limit: Any = None, reset: str = "no_reset",
        expire: Any = None, hold_seconds: Any = None, on_hold_timeout: Any = None, lifetime: Any = None,
        last_reset: Any = None, online_at: Any = None, sub_revoked_at: Any = None,
        old_paths: Iterable[str] = (), typed_paths: dict[str, str] | None = None, **extra: Any,
    ) -> int:
        """Create a user. ``old_paths`` are the subscription paths it had before and
        ``typed_paths`` those that always answered in one client's format."""
        asked = str(username or "").strip()
        name = self.unique("users", panel_username(asked), NAME_MAX, "user")
        if asked and name != asked:
            self.note("renamed_user", f"{asked} → {name}")
            extra["note"] = " – ".join(x for x in (asked, str(extra.get("note") or "")) if x)
        vless = valid_uuid(uid) or str(uuid.UUID(bytes=derived(asked or name, "uuid")[:16], version=4))
        # The key opens the new form of the links and stands for every credential not listed below.
        key: str | None = vless.replace("-", "")
        if key in self._keys:
            key = os.urandom(16).hex()
        self._keys.add(key)
        own: dict[str, dict] = {}
        if key != vless.replace("-", ""):
            own["vless"] = {"id": vless}
        if (vmess := valid_uuid(vmess_id) or vless).replace("-", "") != key:
            own["vmess"] = {"id": vmess}
        if trojan:
            own["trojan"] = {"password": str(trojan)}
        if ss_password or trojan:
            own["shadowsocks"] = {"password": str(ss_password or trojan), "method": str(ss_method or "").lower() or DEFAULT_SS_METHOD}
        if hysteria:
            own["hysteria"] = {"auth": str(hysteria)}
        if masque:
            own["masque"] = {"password": str(masque)}
        if _int(extra.pop("hwid_limit", 0)) > 0:
            self.note("hwid_limit_dropped", name)
        used, limit = max(0, _int(used)), max(0, _int(limit)) or None
        expire_at, hold = epoch(expire), _int(hold_seconds)
        if status == "on_hold" and hold <= 0:
            status = "active"
        if status == "active":
            if limit and used >= limit:
                status = "limited"
            elif expire_at and expire_at <= time.time():
                status = "expired"
        user_id = self.insert("users", **{
            "username": name, "credential_key": key, "subscription_token": "", "status": status, "used_traffic": used,
            "data_limit": limit,
            "data_limit_reset_strategy": reset if reset in ("day", "week", "month", "year") else "no_reset",
            "expire": None if status == "on_hold" else expire_at,
            "on_hold_expire_duration": hold if status == "on_hold" else None,
            "on_hold_timeout": sql_time(on_hold_timeout) if status == "on_hold" else None,
            "service_id": self._one_service(groups), "last_status_change": self.now, "sub_revoked_at": sql_time(sub_revoked_at),
            **extra,
            "created_at": sql_time(extra.get("created_at")) or self.now,
            "note": str(extra["note"])[:500] if extra.get("note") else None,
        })
        for kind, settings in own.items():
            self.insert("user_credentials", user_id=user_id, type=kind, settings=settings)
        if asked and name != asked:
            self.renamed[asked] = user_id
        if sql_time(online_at):
            self.insert("user_presence", user_id=user_id, online_at=sql_time(online_at))
        # Rebecca counts the next periodic reset from the newest of these rows.
        if _int(lifetime) > used or (last_reset and reset != "no_reset"):
            self.insert(
                "user_usage_logs", user_id=user_id, used_traffic_at_reset=max(0, _int(lifetime) - used),
                reset_at=sql_time(last_reset) or self.now,
            )
        paths = [p for p in dict.fromkeys(old_paths) if p]
        if paths:
            self.links.append({"id": user_id, "username": name, "paths": paths, "typed": typed_paths or {}})
        return user_id

    def history(self, src: Any, users: set[int], nodes: dict[int, int]) -> None:
        """Usage history of a panel of Marzban's family; user ids are the same here, node ids may not be."""
        # Traffic the old panel carried itself has no node; Rebecca shows it as the master's.
        for hour, user, node, used in src.hourly("node_user_usages", ("user_id", "node_id"), ("used_traffic",)):
            if user in users and used:
                self.insert("node_user_usages", created_at=hour, user_id=user, node_id=nodes.get(node), used_traffic=used)
        for hour, node, up, down in src.hourly("node_usages", ("node_id",), ("uplink", "downlink")):
            self.insert("node_usages", created_at=hour, node_id=nodes.get(node), uplink=up or 0, downlink=down or 0)
        for r in src.rows("user_usage_logs", "id"):
            if r.get("user_id") in users:
                self.insert("user_usage_logs", user_id=r["user_id"], used_traffic_at_reset=_int(r.get("used_traffic_at_reset")),
                            reset_at=sql_time(r.get("reset_at")) or self.now)

    # ── result ───────────────────────────────────────────────────────

    def counts(self) -> dict[str, int]:
        return {
            t: self.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("users", "admins", "services", "inbounds", "hosts", "nodes")
        }

    def subscription(self, **values: Any) -> None:
        """Change Rebecca's subscription settings; a fresh panel has no row yet."""
        if not self.db.execute("SELECT 1 FROM subscription_settings").fetchone():
            self.insert("subscription_settings", id=1, created_at=self.now, updated_at=self.now)
        for column, value in values.items():
            if value not in (None, ""):
                self.db.execute(f"UPDATE subscription_settings SET {column}=?", (value,))

    def sub_path(self) -> str:
        row = self.db.execute("SELECT subscription_path FROM subscription_settings ORDER BY id LIMIT 1").fetchone()
        return (str(row[0]).strip("/") if row and row[0] else "") or "sub"

    def link_mapping(
        self, client_suffixes: dict[str, str] | None = None, query_formats: dict[str, dict] | None = None,
        *, tokens: dict | None = None, passthrough: Iterable[str] = (),
    ) -> dict:
        """Old subscription path → new one, in the form r-redirect reads.

        ``tokens`` are links whose signature Rebecca does not check itself (see OldTokens in
        r_redirect), and below the ``passthrough`` paths are links Rebecca understands.
        """
        sub_path = self.sub_path()
        secret = self.db.execute("SELECT subscription_secret_key FROM auth_secrets ORDER BY id LIMIT 1").fetchone()[0]

        def new(user_id: int) -> str:
            return f"/{sub_path}/{subscription_token(user_id, secret)}"

        mappings: dict[str, dict] = {}
        by_path: dict[str, dict] = {}
        for link in self.links:
            shared = by_path.get(link["paths"][0])
            if shared:  # one old link for several users
                shared.setdefault("new_subscription_urls", [shared["new_subscription_url"]]).append(new(link["id"]))
                continue
            mappings[link["username"]] = by_path[link["paths"][0]] = {
                "user_id": link["id"],
                "old_subscription_url": link["paths"][0],
                "old_paths": link["paths"][1:],
                "typed_paths": link["typed"],
                "new_subscription_url": new(link["id"]),
            }
        out = {"client_suffixes": client_suffixes or {}, "query_formats": query_formats or {}, "mappings": mappings}
        if tokens:
            some = [i for i, in self.db.execute("SELECT id FROM users WHERE status='active' ORDER BY id LIMIT 12")]
            out["old_tokens"] = [{**tokens, "to": sub_path, "names": self.renamed, "samples": some}]
        if passthrough:
            out["passthrough"] = [{"from": p, "to": sub_path} for p in dict.fromkeys(passthrough) if p]
        return out


def stored_configs(db: sqlite3.Connection) -> list[tuple[str, int, dict]]:
    rows = [("xray_config", i, raw) for i, raw in db.execute("SELECT id, data FROM xray_config ORDER BY id")]
    rows += [("nodes", i, raw) for i, raw in db.execute("SELECT id, xray_config FROM nodes WHERE xray_config IS NOT NULL ORDER BY id")]
    return [(table, i, json.loads(raw)) for table, i, raw in rows]


def store_config(db: sqlite3.Connection, table: str, row_id: int, config: dict) -> None:
    column = "data" if table == "xray_config" else "xray_config"
    db.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (json.dumps(config, ensure_ascii=False), row_id))


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _is_api(inbound: dict) -> bool:
    return str(inbound.get("tag") or "").lower() in ("api", "api_inbound") and inbound.get("protocol") not in PROTOCOLS


def _x25519_private_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")


def _port(value: Any) -> int | None:
    port = _int(value)
    return port if 1 <= port <= 65535 else None


def _split(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        text = str(value or "")
        items = as_json(text, None) if text.startswith("[") else None
        items = items if isinstance(items, list) else text.split(",")
    return [s for s in (str(i).strip() for i in items) if s and s.lower() != "none"]
