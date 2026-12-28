"""PasarGuard → Rebecca (every database PasarGuard runs on).

User ids, names and the signing key are kept, because the links are signed for them.
Groups become services, cores become the main configuration and those of the nodes.
"""

from __future__ import annotations

import re
from collections import Counter

from app.services.panel_import import marzban
from app.services.panel_import.landing import (
    VISION, Landing, _int, as_json, sql_time,
)
from app.services.panel_import.source_db import SourceDb

NAME = "pasarguard"
# What a host of PasarGuard can set for the clients → where Rebecca keeps it.
_XHTTP = {"sc_max_each_post_bytes": "scMaxEachPostBytes", "sc_min_posts_interval_ms": "scMinPostsIntervalMs"}
_XMUX = {"max_concurrency": "maxConcurrency", "max_connections": "maxConnections", "c_max_reuse_times": "cMaxReuseTimes",
         "h_max_request_times": "hMaxRequestTimes", "h_max_reusable_secs": "hMaxReusableSecs",
         "h_keep_alive_period": "hKeepAlivePeriod"}
_MUX = {"concurrency": "concurrency", "xudp_concurrency": "xudpConcurrency", "xudp_proxy_udp_443": "xudpProxyUDP443"}
_HEADERS = {"ws": "wsSettings", "httpupgrade": "httpupgradeSettings", "xhttp": "xhttpSettings", "splithttp": "xhttpSettings"}


def matches(src: SourceDb) -> bool:
    return src.has("users", "groups", "core_configs", "users_groups_association") and "proxy_settings" in src.tables["users"]


def _subscription(src: SourceDb) -> dict:
    return as_json(src.one("settings").get("subscription"), {}) or {}


def listen(src: SourceDb, env: dict) -> dict:
    prefix = str(_subscription(src).get("url_prefix") or "").replace("*", "sub")
    return marzban.listen(src, env, prefix)


def convert(src: SourceDb, out: Landing, files: dict) -> dict:
    network, nodes = _cores(src, out)
    _hosts(src, out, network)

    group_tags: dict[int, set[str]] = {}
    tag_of = {i["id"]: i["tag"] for i in src.rows("inbounds")}
    for r in src.rows("inbounds_groups_association"):
        group_tags.setdefault(r["group_id"], set()).add(str(tag_of.get(r["inbound_id"])))
    # A switched-off group gives its users nothing.
    group_of = {
        g["id"]: out.group(g["name"], group_tags.get(g["id"], ()))
        for g in src.rows("groups", "id") if not g.get("is_disabled")
    }
    member: dict[int, list[int]] = {}
    for r in src.rows("users_groups_association"):
        if r["groups_id"] in group_of:
            member.setdefault(r["user_id"], []).append(group_of[r["groups_id"]])
    no_group: int | None = None

    admin_of = _admins(src, out)
    access = {r["user_id"]: r for r in src.rows("user_subscription_updates", "created_at")}  # the newest stays
    vision: set[str] = set()
    ids: set[int] = set()
    for u in src.rows("users", "id"):
        own = as_json(u.get("proxy_settings"), {}) or {}
        groups = member.get(u["id"], [])
        if not groups:
            no_group = no_group or out.group("PasarGuard (no group)", ())
            groups = [no_group]
            out.note("user_without_inbound", u["username"])

        def cred(kind: str, field: str) -> str:
            return str((own.get(kind) or {}).get(field) or "")

        if cred("vless", "flow").startswith(VISION):  # versions before 3 kept it with the user
            vision |= {t for g in groups for t in out.service_tags(g)}
        if (own.get("wireguard") or {}).get("peer_ips"):
            out.note("wireguard_dropped", u["username"])
        status = str(u["status"]).split(".")[-1]
        ids.add(user_id := out.user(
            u["username"], groups, id=u["id"], uid=cred("vless", "id"), vmess_id=cred("vmess", "id"),
            trojan=cred("trojan", "password"), ss_password=cred("shadowsocks", "password"),
            ss_method=cred("shadowsocks", "method"), hysteria=cred("hysteria", "auth"), masque=cred("masque", "password"),
            status=status if status in marzban.STATUSES else "active", used=u.get("used_traffic"), limit=u.get("data_limit"),
            reset=str(u.get("data_limit_reset_strategy")).split(".")[-1], expire=u.get("expire"),
            hold_seconds=u.get("on_hold_expire_duration"), on_hold_timeout=u.get("on_hold_timeout"),
            admin_id=admin_of.get(u.get("admin_id")), created_at=u.get("created_at"), note=u.get("note"),
            auto_delete_in_days=u.get("auto_delete_in_days"), online_at=u.get("online_at"),
            sub_revoked_at=u.get("sub_revoked_at"), edit_at=sql_time(u.get("edit_at")), hwid_limit=u.get("hwid_limit"),
        ))
        if u["id"] in access and (seen := sql_time(access[u["id"]].get("created_at"))):
            out.insert("user_subscription_access", user_id=user_id, updated_at=seen,
                       user_agent=str(access[u["id"]].get("user_agent") or "")[:512])
    if vision:
        out.set_flow(vision)

    out.history(src, ids, nodes)
    marzban.next_plans(src, out, ids, relative=True)
    for t in src.rows("user_templates"):
        out.note("template_dropped", t["name"])
    sub = _subscription(src)
    out.subscription(
        subscription_support_url=sub.get("support_url"), subscription_profile_title=sub.get("profile_title"),
        subscription_update_interval=str(sub.get("update_interval") or ""),
        subscription_announce=sub.get("announce"), subscription_announce_url=sub.get("announce_url"),
    )
    # From April to June 2026 PasarGuard signed its links in a form Rebecca does not know.
    return marzban.finish(out, len(ids), marzban.sub_path(files.get("env") or {}), src.one("jwt").get("secret_key"), old_form=True)


def _cores(src: SourceDb, out: Landing) -> tuple[dict[str, str], dict[int, int]]:
    """Store the cores and nodes. Returns tag → transport and old → new node id."""
    nodes = list(src.rows("nodes", "id"))
    used = Counter(n.get("core_config_id") for n in nodes)
    cores = []
    for c in src.rows("core_configs", "id"):
        if str(c.get("type") or "xray").split(".")[-1] != "xray":
            out.note("core_dropped", f"{c['name']} ({c['type']})")
            continue
        cores.append((c, as_json(c["config"], {}) or {}))
    # The core most nodes run becomes Rebecca's main configuration.
    cores.sort(key=lambda c: (-used[c[0]["id"]], c[0]["id"]))
    network: dict[str, str] = {}
    configs: dict[int, dict] = {}
    for n, (row, config) in enumerate(cores):
        hidden = {t for t in str(row.get("exclude_inbound_tags") or "").split(",") if t}
        for inbound in config.get("inbounds") or []:
            if isinstance(inbound, dict) and inbound.get("tag"):
                network.setdefault(str(inbound["tag"]), str((inbound.get("streamSettings") or {}).get("network") or "tcp"))
                if inbound["tag"] in hidden:
                    out.note("inbound_was_excluded", inbound["tag"])
        if n == 0 or not used[row["id"]]:
            out.core(row["name"], config, keep_tags=True)
        else:
            configs[row["id"]] = out.extra_config(config)
    return network, {
        n["id"]: marzban.add_node(
            out, n, config=configs.get(n.get("core_config_id")), data_limit=_int(n.get("data_limit")) or None,
        ) for n in nodes
    }


def _camel(value: object) -> object:
    """PasarGuard stores FinalMask with its own field names; Xray's are in camel case."""
    if isinstance(value, dict):
        return {re.sub(r"_([a-z])", lambda m: m[1].upper(), k): _camel(v) for k, v in value.items() if v not in (None, "", [], {})}
    return [_camel(v) for v in value] if isinstance(value, list) else value


def _renamed(values: object, names: dict[str, str]) -> dict:
    values = values if isinstance(values, dict) else {}
    # Both spellings occur: the model's own and its alias.
    found = {new: values.get(old, values.get(new)) for old, new in names.items()}
    return {k: int(v) if str(v).isdigit() else v for k, v in found.items() if v not in (None, "")}


def _client_settings(h: dict, network: str) -> tuple[dict, bool]:
    """Rebecca's ``client_settings`` of a host, and whether something has no place there."""
    found: dict[str, dict] = {}
    transport = as_json(h.get("transport_settings"), {}) or {}
    ech = (as_json(h.get("ech"), {}) or {}).get("xray") or {}
    tls = {"echConfigList": ech.get("config_list"), "cipherSuites": h.get("cipher_suites")}
    if tls := {k: v for k, v in tls.items() if v}:
        found["tlsSettings"] = tls
    headers = {k: str(v) for k, v in (as_json(h.get("http_headers"), {}) or {}).items() if k.lower() != "host"}
    if headers and network in _HEADERS:
        found.setdefault(_HEADERS[network], {})["headers"] = headers
    xhttp = transport.get("xhttp_settings") or {}
    if tuned := _renamed(xhttp, _XHTTP):
        found.setdefault("xhttpSettings", {}).update(tuned)
    if xmux := _renamed(xhttp.get("xmux"), _XMUX):
        found.setdefault("xhttpSettings", {})["xmux"] = xmux
    if beat := _int((transport.get("websocket_settings") or {}).get("heartbeatPeriod")):
        found.setdefault("wsSettings", {})["heartbeatPeriod"] = beat
    if mux := _renamed((as_json(h.get("mux_settings"), {}) or {}).get("xray"), _MUX):
        found["mux"] = mux
    known = {*_XHTTP, "xmux"}
    lost = any(v not in (None, "", False) for k, v in xhttp.items() if k not in known)
    lost = lost or bool(headers and network not in _HEADERS)
    lost = lost or bool(h.get("vless_route") or h.get("status") or as_json(h.get("subscription_templates"), None))
    return found, lost


def _hosts(src: SourceDb, out: Landing, network: dict[str, str]) -> None:
    for h in sorted(src.rows("hosts"), key=lambda h: (_int(h.get("priority")), h["id"])):
        tag = str(h.get("inbound_tag") or "")
        if tag not in out.tags:
            out.note("host_without_inbound", h["remark"])
            continue
        client, lost = _client_settings(h, network.get(tag, "tcp"))
        if lost:
            out.note("host_extras_dropped", h["remark"])
        mux = (as_json(h.get("mux_settings"), {}) or {}).get("xray") or {}
        out.host(
            tag, h["remark"], h["address"], h.get("port"), path=h.get("path"), sni=h.get("sni"), host=h.get("host"),
            security=str(h.get("security") or "").split(".")[-1], alpn=h.get("alpn"),
            fingerprint=str(h.get("fingerprint") or "").split(".")[-1], allowinsecure=h.get("allowinsecure"),
            is_disabled=h.get("is_disabled"), random_user_agent=h.get("random_user_agent"),
            use_sni_as_host=h.get("use_sni_as_host"), pinned_peer_cert_sha256=h.get("pinned_peer_cert_sha256"),
            verify_peer_cert_by_name=h.get("verify_peer_cert_by_name"), mux_enable=mux.get("enabled"),
            fragment_settings=as_json(h.get("fragment_settings")), noise_settings=as_json(h.get("noise_settings")),
            finalmask=_camel(as_json(h.get("final_mask_settings"))) or None, client_settings=client or None,
        )


def _admins(src: SourceDb, out: Landing) -> dict[int, int | None]:
    roles = {r["id"]: r for r in src.rows("admin_roles")}

    def role(a: dict) -> str:
        known = roles.get(a.get("role_id"))
        if known is None:  # before roles existed
            return "full_access" if a.get("is_sudo") else "standard"
        return "full_access" if known.get("is_owner") else "sudo" if known["name"] == "administrator" else "standard"

    order = {"full_access": 0, "sudo": 1, "standard": 2}
    found = {}
    for a in sorted(src.rows("admins"), key=lambda a: (order[role(a)], a["id"])):
        if (known := roles.get(a.get("role_id"))) and _int(known["id"]) > 3:
            out.note("admin_role_simplified", f"{a['username']} ({known['name']})")
        off = str(a.get("status") or "").split(".")[-1] == "disabled" or bool(a.get("is_disabled"))
        found[a["id"]] = out.admin(
            a["username"], a["hashed_password"], role=role(a), status="disabled" if off else "active",
            telegram_id=a.get("telegram_id"), data_limit=_int(a.get("data_limit")) or None,
            users_usage=max(0, _int(a.get("used_traffic") if "used_traffic" in a else a.get("users_usage"))),
            created_at=sql_time(a.get("created_at")) or out.now,
        )
    return found

