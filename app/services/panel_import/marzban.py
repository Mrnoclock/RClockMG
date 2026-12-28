"""Marzban → Rebecca (SQLite, MySQL and MariaDB).

Rebecca grew out of Marzban: it checks the same signed links, so ids, names and the signing
key are kept and old links open without a detour.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from app.services.panel_import.landing import VISION, Landing, _int, as_json, epoch, sql_time, store_config
from app.services.panel_import.source_db import SourceDb

NAME = "marzban"
STATUSES = ("active", "disabled", "on_hold", "limited", "expired")
_ALPN = {"h1": "http/1.1"}


def matches(src: SourceDb) -> bool:
    return (
        src.has("users", "proxies", "inbounds", "hosts", "jwt") and "status" in src.tables["users"]
        and not src.has("services") and "proxy_settings" not in src.tables["users"]
    )


def sub_path(env: dict) -> str:
    return str(env.get("XRAY_SUBSCRIPTION_PATH") or env.get("SUBSCRIPTION_PATH") or "sub").strip("/") or "sub"


def listen(src: SourceDb, env: dict, prefix: str = "") -> dict:
    """The panel itself serves the links, on its own port or behind a web server."""
    cert, key = env.get("UVICORN_SSL_CERTFILE") or "", env.get("UVICORN_SSL_KEYFILE") or ""
    public = str(prefix or env.get("XRAY_SUBSCRIPTION_URL_PREFIX") or env.get("SUBSCRIPTION_URL_PREFIX") or "")
    public = public if "://" in public else ""
    try:
        port = urlsplit(public).port
    except ValueError:
        port = None
    own = _int(env.get("UVICORN_PORT")) or 8000
    if public and not port:
        port = 443 if public.startswith("https") else 80
    tls = bool(cert and key)
    ports = {own: tls} | ({port: public.startswith("https")} if port else {})
    return {
        "port": own, "extra_ports": [p for p in ports if p != own], "plain_ports": [p for p, s in ports.items() if not s],
        "path": sub_path(env), "domain": urlsplit(public).hostname or "", "public": public,
        "cert": cert, "key": key, "https": tls,
    }


def _alpn(value: object) -> str:
    """The database holds the member name of the enum (h3_h2_h1), a dump of it as well."""
    text = str(value or "").split(".")[-1]
    return text if "," in text or "/" in text else ",".join(_ALPN.get(p, p) for p in text.split("_"))


def _noises(value: object) -> dict | None:
    """``rand:10-20,10&str:abc,5`` → the form ``Landing.host`` takes."""
    items = []
    for part in str(value or "").split("&"):
        kind, colon, rest = part.strip().partition(":")
        packet, _, delay = (rest if colon else kind).partition(",")
        if packet:
            items.append({"type": kind.lower() if colon else "rand", "packet": packet, "delay": delay or "0"})
    return {"xray": items} if items else None


def convert(src: SourceDb, out: Landing, files: dict) -> dict:
    configs = [c for c in files.get("xray") or [] if c.get("inbounds")]
    if not configs:
        raise RuntimeError(
            "xray_config.json of Marzban is missing from the upload; the database alone does not hold the inbounds"
        )
    _cid, stored = out.core("marzban", configs[0])
    protocol_of = {x["tag"]: x["protocol"] for x in configs[0]["inbounds"] if x.get("tag") in out.tags}

    for h in src.rows("hosts", "id"):
        tag = stored.get(str(h.get("inbound_tag")))
        if tag not in out.tags:
            out.note("host_without_inbound", h["remark"])
            continue
        parts = str(h.get("fragment_setting") or "").split(",")  # length,interval,packets
        out.host(
            tag, h["remark"], h["address"], h.get("port"), path=h.get("path"), sni=h.get("sni"), host=h.get("host"),
            security=str(h.get("security") or "").split(".")[-1], alpn=_alpn(h.get("alpn")),
            fingerprint=str(h.get("fingerprint") or "").split(".")[-1], allowinsecure=h.get("allowinsecure"),
            is_disabled=h.get("is_disabled"), mux_enable=h.get("mux_enable"),
            random_user_agent=h.get("random_user_agent"), use_sni_as_host=h.get("use_sni_as_host"),
            fragment_settings={"xray": dict(zip(("length", "interval", "packets"), parts))} if len(parts) == 3 else None,
            noise_settings=_noises(h.get("noise_setting")),
        )

    admin_of = {
        a["id"]: out.admin(
            a["username"], a["hashed_password"], role="full_access" if a.get("is_sudo") else "standard",
            telegram_id=a.get("telegram_id"), users_usage=max(0, _int(a.get("users_usage"))),
            created_at=sql_time(a.get("created_at")) or out.now,
        )
        for a in sorted(src.rows("admins"), key=lambda a: (not a.get("is_sudo"), a["id"]))
    }
    nodes = {n["id"]: add_node(out, n) for n in src.rows("nodes", "id")}

    # Every user has some protocols, each without a few inbounds. Equal choices are one service.
    excluded: dict[int, set[str]] = {}
    for r in src.rows("exclude_inbounds_association"):
        excluded.setdefault(r["proxy_id"], set()).add(stored.get(str(r["inbound_tag"]), ""))
    chosen: dict[int, set[str]] = {}
    creds: dict[int, dict[str, dict]] = {}
    for r in src.rows("proxies", "id"):
        kind = str(r["type"]).split(".")[-1].lower()
        creds.setdefault(r["user_id"], {})[kind] = as_json(r["settings"], {}) or {}
        chosen.setdefault(r["user_id"], set()).update(
            tag for tag, protocol in protocol_of.items() if protocol == kind and tag not in excluded.get(r["id"], ())
        )
    services: dict[frozenset[str], int] = {}
    vision: set[str] = set()
    ids: set[int] = set()
    for u in src.rows("users", "id"):
        own = creds.get(u["id"], {})
        tags = frozenset(chosen.get(u["id"], ()))
        if tags not in services:
            every = tags >= set(protocol_of)
            services[tags] = out.group("Marzban" if every else "Marzban: " + (", ".join(sorted(tags)) or "no inbound"), tags)
        if not tags:
            out.note("user_without_inbound", u["username"])
        if str((own.get("vless") or {}).get("flow") or "").startswith(VISION):
            vision |= {t for t in tags if protocol_of[t] == "vless"}
        status = str(u["status"]).split(".")[-1]
        ids.add(out.user(
            u["username"], [services[tags]], id=u["id"], uid=(own.get("vless") or own.get("vmess") or {}).get("id"),
            vmess_id=(own.get("vmess") or {}).get("id"), trojan=(own.get("trojan") or {}).get("password"),
            ss_password=(own.get("shadowsocks") or {}).get("password"), ss_method=(own.get("shadowsocks") or {}).get("method"),
            status=status if status in STATUSES else "active", used=u.get("used_traffic"), limit=u.get("data_limit"),
            reset=str(u.get("data_limit_reset_strategy")).split(".")[-1], expire=u.get("expire"),
            hold_seconds=u.get("on_hold_expire_duration"), on_hold_timeout=u.get("on_hold_timeout"),
            admin_id=admin_of.get(u.get("admin_id")), created_at=u.get("created_at"), note=u.get("note"),
            auto_delete_in_days=u.get("auto_delete_in_days"), online_at=u.get("online_at"),
            sub_revoked_at=u.get("sub_revoked_at"), edit_at=sql_time(u.get("edit_at")),
        ))
    if vision:
        out.set_flow(vision)
    out.history(src, ids, nodes)
    next_plans(src, out, ids, relative=False)
    return finish(out, len(ids), sub_path(files.get("env") or {}), src.one("jwt").get("secret_key"), old_form=False)


def add_node(out: Landing, n: dict, **extra: object) -> int:
    """Marzban's node program is not Rebecca's: the entry waits until rebecca-node is installed."""
    out.note("node_needs_install", n["name"])
    here = out.db.execute("SELECT id FROM nodes WHERE name=? AND address=?", (n["name"], n["address"])).fetchone()
    if here:  # from an earlier run of this migration, perhaps installed since
        if extra.get("config"):
            store_config(out.db, "nodes", here[0], extra["config"])
        return here[0]
    return out.node(
        n["name"], n["address"], usage_coefficient=n.get("usage_coefficient") or 1.0, uplink=max(0, _int(n.get("uplink"))),
        downlink=max(0, _int(n.get("downlink"))), created_at=sql_time(n.get("created_at")) or out.now, **extra,
    )


def next_plans(src: SourceDb, out: Landing, users: set[int], *, relative: bool) -> None:
    """``relative``: the plan's time counts from the day it starts, which Rebecca cannot store."""
    ends = {i: e for i, e in out.db.execute("SELECT id, expire FROM users")}
    templates = {t["id"]: t for t in src.rows("user_templates")}
    for p in src.rows("next_plans", "id"):
        if p["user_id"] not in users:
            continue
        template = templates.get(p.get("user_template_id")) or {}
        limit = _int(p.get("data_limit")) or _int(template.get("data_limit"))
        length = _int(p.get("expire")) or _int(template.get("expire_duration"))
        if relative and length:
            length += ends.get(p["user_id"]) or epoch(out.now) or 0
            out.note("next_plan_fixed_date")
        out.insert("next_plans", user_id=p["user_id"], position=0, data_limit=limit, expire=length or None,
                   add_remaining_traffic=int(bool(p.get("add_remaining_traffic"))),
                   fire_on_either=int(bool(p.get("fire_on_either"))), trigger_on="either")


def finish(out: Landing, users: int, path: str, secret: object, *, old_form: bool) -> dict:
    """Links stay valid: Rebecca takes over the signing key and the path.

    ``old_form``: there may be links whose signature form Rebecca does not know.
    """
    if not secret:
        raise RuntimeError("The database has no key for subscription links (table jwt is empty)")
    out.db.execute("UPDATE auth_secrets SET subscription_secret_key=?", (str(secret)[:64],))
    out.subscription(subscription_path=path)
    return {
        "users": users, "suffixes": {"xray": "v2ray-json", "links": "v2ray", "links_base64": "v2ray", "raw": "info"},
        "passthrough": [path], "tokens": {"prefix": path, "secret": str(secret)},
        # Without these, the old address itself is all a link needs.
        "native": not old_form and not out.renamed,
    }
