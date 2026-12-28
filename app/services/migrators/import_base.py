"""Public address, certificate and r-redirect of an import."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from urllib.parse import urlparse

from app.config import BACKUP_DIR
from app.services import rebecca_ops
from app.services.migrators.base import BaseMigrator
from app.services.panel_access import get_panel_access_info, resolve_rebecca_public_base
from app.services.public_ip import public_ip


def _subscription_path_only(url: str) -> str:
    """Path used by redirect-server lookup (must match ``r.URL.Path``, no query)."""
    raw = (url or "").strip()
    if not raw:
        return "/"
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        path = parsed.path or "/"
    else:
        path = raw.split("?", 1)[0]
    if not path.startswith("/"):
        path = "/" + path
    return path or "/"


def normalize_subscription_mapping(mapping_path: Path) -> dict:
    """Fix official mapping so redirect-server can match client requests.

    Upstream writes ``/sub/{subId}?name={subId}`` but browsers/clients request
    ``/sub/{subId}`` (query is not part of ``URL.Path``) → permanent 404.
    """
    path = Path(mapping_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    mappings = data.get("mappings") or {}
    fixed = 0
    for _key, entry in mappings.items():
        if not isinstance(entry, dict):
            continue
        old = entry.get("old_subscription_url") or ""
        new = entry.get("new_subscription_url") or ""
        old_n = _subscription_path_only(old)
        if old_n != old:
            entry["old_subscription_url"] = old_n
            fixed += 1
        if new and not new.startswith("http"):
            new_n = _subscription_path_only(new)
            if new_n != new:
                entry["new_subscription_url"] = new_n
                fixed += 1
    data["url_formats"] = {
        "old_format": "/sub/{subId}",
        "new_format": "/sub/{token}",
    }
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    data["_normalized_entries"] = fixed
    return data


def detect_public_ip() -> str:
    return public_ip()


def _resolve_ipv4(host: str) -> set[str]:
    try:
        return {
            info[4][0]
            for info in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
        }
    except (OSError, UnicodeError):
        return set()


def host_points_to_this_server(host: str, *, also_like: str = "") -> bool:
    """True when ``host`` resolves to this server (or to the same IP as ``also_like``).

    Used before adding an extra name to Certbot: a name that does not point
    here would make the whole multi-domain request fail.
    """
    ips = _resolve_ipv4(host)
    if not ips:
        return False
    if detect_public_ip() in ips:
        return True
    if also_like:
        ref = _resolve_ipv4(also_like)
        return bool(ref and ips & ref)
    return False


class ImportBase(BaseMigrator):
    def _apply_redirect_public_base(self, params: dict, land_db: Path, *, old_sub_host: str = "") -> dict:
        """Write the wizard's domain and port to .env and the new database; optional Certbot (fail-soft).

        ``old_sub_host``: domain of the old subscription links. It is added to the
        Certbot request only when its DNS already points to this server, so the old
        ``https://`` links get a trusted certificate too.
        """
        from app.services.subscription_prefix import (
            default_redirect_fields, normalize_public_base, write_subscription_prefix,
        )

        defaults = default_redirect_fields()

        def public_base(certificate: bool) -> str:
            # https only when something there really speaks it.
            scheme = params.get("redirect_scheme") or (
                "https" if certificate or str(params.get("redirect_port")) == "443" else defaults.get("scheme")
            )
            return normalize_public_base(
                params.get("redirect_domain"), params.get("redirect_port") or defaults.get("port"), scheme,
                fallback=defaults.get("base"),
            ) or resolve_rebecca_public_base()

        base = public_base(False)
        certbot = self._ask_certbot(params, base, defaults, old_sub_host) if params.get("enable_certbot") else {
            "attempted": False, "ok": False, "domains": [], "error": "",
        }
        if certbot["ok"]:
            base = public_base(True)
            if not params.get("redirect_domain") and base.startswith("http://"):
                base = "https" + base[4:]

        write_subscription_prefix(base, land_db)
        self.job.log(f"Subscription public base → {base}")
        return {"base": base, "certbot": certbot}

    def _ask_certbot(self, params: dict, base: str, defaults: dict, old_sub_host: str) -> dict:
        """Certificate for the new address; its paths go to .env. Never stops the job."""
        from app.services.subscription_prefix import try_certbot_issue, write_ssl_env_paths

        certbot: dict = {"attempted": False, "ok": False, "domains": [], "error": ""}
        from urllib.parse import urlparse as _urlparse

        sub_host = _urlparse(base).hostname or defaults.get("domain") or ""
        panel_host = (params.get("panel_domain") or "").strip()
        if panel_host.startswith("http://") or panel_host.startswith("https://"):
            panel_host = _urlparse(panel_host).hostname or ""
        panel_host = (panel_host or "").split(":")[0].strip().lower().rstrip(".")
        domains = [h for h in (sub_host, panel_host) if h]
        old_host = (old_sub_host or "").strip().lower().rstrip(".")
        if old_host and old_host not in domains:
            if host_points_to_this_server(old_host, also_like=sub_host):
                domains.append(old_host)
                self.job.log(f"Certbot: adding old subscription domain {old_host}")
            else:
                self.job.log(
                    f"Certbot: old subscription domain {old_host} does not point to "
                    "this server yet — not added (would fail the whole request)"
                )
        # unique preserve order
        seen: set[str] = set()
        uniq: list[str] = []
        for h in domains:
            if h not in seen:
                seen.add(h)
                uniq.append(h)
        self.job.log(
            "Certbot requested for: "
            + (", ".join(uniq) if uniq else "(none)")
        )
        certbot["attempted"] = True
        certbot["domains"] = uniq
        try:
            result = try_certbot_issue(uniq, work_dir=BACKUP_DIR / "certbot-work")
            certbot["ok"] = bool(result.get("ok"))
            certbot["error"] = result.get("error") or ""
            certbot["domains"] = list(result.get("domains") or uniq)
            if result.get("ok") and result.get("cert") and result.get("key"):
                write_ssl_env_paths(Path(result["cert"]), Path(result["key"]))
                self.job.log(
                    f"Certbot OK — installed at {result['cert']}"
                )
            else:
                self.job.log(
                    "Certbot soft-fail — migration continues. "
                    f"{(result.get('error') or '')[:240]}"
                )
        except Exception as e:
            certbot["ok"] = False
            certbot["error"] = str(e)
            self.job.log(f"Certbot soft-fail — migration continues ({e})")
        return certbot

    async def _install_redirect_server(
        self,
        mapping_file: Path,
        *,
        listen_port: int = 2096,
        redirect_domain: str = "",
        ssl_cert: str = "",
        ssl_key: str = "",
        ssl_wanted: bool = False,
        work_dir: Path | None = None,
        extra_ports: list[int] | None = None,
        prefer_given_certificate: bool = False,
        plain_ports: set[int] | None = None,
        more_certs: list[tuple[Path, Path]] | None = None,
        keep_earlier: bool = False,
    ) -> tuple[bool, str]:
        """Install native r-redirect so old /sub links keep working.

        When the old panel had subscription TLS configured, old client links are almost
        always ``https://…:subPort/sub/…``. In that case we must speak HTTPS —
        falling back to plain HTTP silently breaks every old link.

        Returns ``(ok, error_detail)``. Uses bundled stdlib service — no GitHub download.
        """
        from app.services.redirect_ops import (
            generate_self_signed_pem,
            install_r_redirect,
            resolve_redirect_tls,
        )

        mapping = Path(mapping_file)
        if not mapping.is_file():
            self.job.log("Redirect install skipped: mapping file missing")
            return False, "mapping file missing"

        normalize_subscription_mapping(mapping)
        if not redirect_domain:
            redirect_domain = resolve_rebecca_public_base()

        env_text = rebecca_ops.env_text()

        # Listener scheme must match OLD client links, not Rebecca's URL:
        # - the old panel had a certificate → https://IP:subPort/sub/... → HTTPS redirect
        # - it had none → http://IP:subPort/sub/... → plain HTTP
        # (Rebecca being https://…:8000 must NOT force TLS on the old sub port.)
        want_tls = bool(ssl_wanted)
        self._redirect_tls_src = "none" if not want_tls else ""

        cert_pem, key_pem, tls_src = ("", "", "")
        if want_tls:
            cert_pem, key_pem, tls_src = resolve_redirect_tls(
                cert_path=ssl_cert,
                key_path=ssl_key,
                env_text=env_text,
                common_name=detect_public_ip(),
                work_dir=work_dir or mapping.parent,
                want_ssl=True,
                prefer_given=prefer_given_certificate,
            )
            if cert_pem and key_pem:
                self.job.log(f"r-redirect TLS material: {tls_src}")
                self._redirect_tls_src = tls_src
            else:
                self.job.log(
                    "r-redirect: old links need HTTPS but no cert found yet — "
                    "will try self-signed after first failure"
                )
        else:
            self.job.log(
                "r-redirect: the old panel had no subscription TLS — "
                "listening plain HTTP for old http://sub links"
            )

        if want_tls and not (cert_pem and key_pem):
            # Never install plain HTTP for old https:// links — go to self-signed.
            ok, err = False, "no TLS certificate available"
        else:
            ok, err = await install_r_redirect(
                self,
                mapping,
                listen_port=listen_port,
                redirect_base=redirect_domain,
                panel="x-ui",
                ssl_cert=cert_pem,
                ssl_key=key_pem,
                extra_ports=extra_ports,
                plain_ports=plain_ports,
                more_certs=more_certs,
                keep_earlier=keep_earlier,
            )
        if ok:
            return True, ""

        # If TLS material was bad/unreadable, retry with a fresh self-signed cert.
        if want_tls:
            self.job.log("Retrying r-redirect with self-signed HTTPS (for old https://sub links)...")
            generated = generate_self_signed_pem(
                detect_public_ip(),
                Path(work_dir or mapping.parent),
            )
            if generated:
                ok2, err2 = await install_r_redirect(
                    self,
                    mapping,
                    listen_port=listen_port,
                    redirect_base=redirect_domain,
                    panel="x-ui",
                    ssl_cert=generated[0],
                    ssl_key=generated[1],
                    extra_ports=extra_ports,
                    plain_ports=plain_ports,
                    more_certs=more_certs,
                    keep_earlier=keep_earlier,
                )
                if ok2:
                    self.job.log("r-redirect active with self-signed TLS")
                    self._redirect_tls_src = "self-signed"
                    return True, ""
                err = err2 or err
            else:
                self.job.log("self-signed cert generation failed (openssl missing?)")

            # Do NOT fall back to plain HTTP when clients expect https:// — that
            # "succeeds" install while every old subscription link stays broken.
            self.job.log(
                "r-redirect HTTPS install failed — refusing HTTP fallback "
                "(old https://IP:subPort/sub/… links would not work)"
            )
            return False, err or "HTTPS redirect required but TLS install failed"

        self.job.log(
            "r-redirect install failed — check logs above "
            "(common: port still busy, python3/systemd missing, or package not bundled)"
        )
        return False, err or "r-redirect install failed"

    async def _selftest_old_links(
        self,
        mapping_file: Path,
        *,
        listen_port: int,
    ) -> tuple[dict | None, dict]:
        """Run the read-only old-link self-test; never raises."""
        from app.services.redirect_ops import (
            CONFIG_DIR,
            run_redirect_selftest,
            selftest_messages,
        )

        try:
            ssl_on = False
            cfg_path = Path(CONFIG_DIR) / "config.json"
            if cfg_path.is_file():
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                ssl_on = bool((cfg.get("ssl") or {}).get("enabled"))
                listen_port = int(cfg.get("port") or listen_port)
            result = await asyncio.to_thread(
                run_redirect_selftest,
                Path(CONFIG_DIR) / "mapping.json"
                if (Path(CONFIG_DIR) / "mapping.json").is_file() else mapping_file,
                listen_port=int(listen_port),
                ssl_on=ssl_on,
            )
        except Exception as e:  # noqa: BLE001
            result = {"ran": False, "error": str(e)}
        msgs = selftest_messages(
            result, source_clients=getattr(self, "_xui_source_clients", None),
        )
        for line in (msgs.get("summary") or {}).get("en") or []:
            self.job.log(line)
        for line in (msgs.get("warnings") or {}).get("en") or []:
            self.job.log(f"WARNING: {line}")
        return result, msgs


    def _get_panel_url(self) -> str:
        return get_panel_access_info()["login_url"]
