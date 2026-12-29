"""Move another panel (PasarGuard, Marzban, 3x-ui, x-ui, S-UI, Marzneshin, Remnawave, Hiddify) to Rebecca.

1. Take the uploaded database, or read it from the panel installed on this server.
2. Build a new Rebecca database in SQLite from a copy of the installed one, keeping
   its admins, nodes and settings.
3. Bring certificates along, then write that file into the installed engine.
4. Keep the old subscription links alive: Rebecca answers them itself or through r-redirect.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.config import BACKUP_DIR, REBECCA_DATA
from app.panels import CREATE_ADMIN_CMD
from app.services import certificates, core_certs, db_copy, rebecca_ops
from app.services.detect_upload import identify_folder
from app.services.env_migration import _parse_env_lines, _set_env_var_simple, read_env_var
from app.services.migrators.import_base import ImportBase, detect_public_ip, host_points_to_this_server
from app.services.panel_import import IMPORTERS, identify, live
from app.services.panel_import.landing import Landing, as_json, token_is_valid
from app.services.panel_import.source_db import SourceDb, candidates, close_source, open_source
from app.services.panel_job_lock import remember_undo
from app.services.public_ip import is_public


class PanelImportMigrator(ImportBase):
    async def run(self, params: dict) -> dict:
        job = self.job
        if not rebecca_ops.installed():
            raise RuntimeError("Rebecca is not installed on this server")
        target = rebecca_ops.database()
        params["target_db"] = self.params["target_db"] = target.engine
        work = BACKUP_DIR / f"import-{job.job_id}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        os.chmod(work, 0o700)
        self.warnings: list[dict] = []
        undo: list[list[str]] = []
        source: SourceDb | None = None
        try:
            job.set_progress(5, "Looking for the old panel's database...")
            root, source, panel = await self._open(params, work)
            importer = IMPORTERS[panel]
            files = await asyncio.to_thread(self._side_files, panel, root)
            old = importer.listen(source, files["env"])
            merge = getattr(importer, "MERGES", False)
            if hasattr(importer, "certificate_files"):
                importer.certificate_files(source, work / "tls")
                files["roots"].append(work / "tls")
            here = detect_public_ip()
            if not is_public(here):
                self._warn("private_address", ip=here)
            files["address"] = _public_host(old) or here

            job.set_progress(20, "Preparing a new Rebecca database...")
            land = work / "new.sqlite3"
            replaced = await asyncio.to_thread(self._base_database, target, land)
            replaced = 0 if merge else replaced

            job.set_progress(35, "Converting users, inbounds, hosts and services...")
            summary = await asyncio.to_thread(self._convert, importer, source, land, files)
            await close_source(self, source)
            source = None
            if not summary["users"]:
                raise RuntimeError(f"The {panel} database has no users — nothing was changed")
            links_map = summary.pop("mapping")

            job.set_progress(50, "Checking certificates...")
            certs = {} if merge else await asyncio.to_thread(core_certs.transfer, land, files["roots"], job.log)
            if old["https"] and old.get("more_domains"):
                # With no SNI (notably IP links), the first certificate is served.
                # Prefer the selected link host when it is one of the source domains.
                chosen = _public_host({"domain": params.get("redirect_domain")})
                if chosen and chosen in old["more_domains"]:
                    old["more_domains"] = [old["domain"], *(d for d in old["more_domains"] if d != chosen)]
                    old["domain"] = chosen
            old_pair = await asyncio.to_thread(self._old_link_certificate, old, files["roots"])
            require_tls = (
                panel in {"hiddify", "remnawave"} and old["https"] and links_map
                and params.get("install_redirect", True)
            )
            if require_tls and not old_pair and not params.get("enable_certbot"):
                raise RuntimeError(
                    "No matching TLS certificate for the old HTTPS link. Nothing was replaced. "
                    "Include the proxy's full chain "
                    "and private key in certs/ in the backup, or enable Certbot for the old domain."
                )
            keep_earlier = merge or self._older_links_still_fit(land)

            job.set_progress(58, "Stopping the panels...")
            if live.is_installed(panel):
                undo = await asyncio.to_thread(live.switch_off, panel, remember_undo)
                if undo:
                    self.old_panel_stopped = True
                    self._warn("old_panel_stopped", panel=panel)
            await asyncio.to_thread(rebecca_ops.stop)
            native = summary.pop("native") and self._answers_at_old_address(old, old_pair)
            redirect = bool(params.get("install_redirect", True) and links_map and not native)
            if redirect and self._make_room_for_old_port(params, old) and merge:
                # The panel's own links used the port that now belongs to r-redirect.
                own = summary["sub_path"]
                links_map.setdefault("passthrough", []).append({"from": own, "to": own})
            mapping = work / "subscription_url_mapping.json"
            mapping.write_text(json.dumps(links_map, ensure_ascii=False), encoding="utf-8")
            self._adopt_certificate(params, old, old_pair)
            public = await asyncio.to_thread(self._apply_redirect_public_base, params, land, old_sub_host=old.get("domain") or "")
            certbot = public.get("certbot") or {}
            if require_tls and not old_pair:
                old_pair = await asyncio.to_thread(self._old_link_certificate, old, files["roots"])
                if not old_pair:
                    raise RuntimeError("Certbot did not provide a matching certificate for the old HTTPS link.")

            job.set_progress(65, f"Writing the new {target.engine} database...")
            if links_map.get("mappings"):  # else the links are not listed one by one
                self._xui_source_clients = summary["total"]
            landed = rebecca_ops.Database("sqlite", path=str(land))
            self.copy_stats = await asyncio.to_thread(db_copy.copy_rows, landed, target, job.log)

            job.set_progress(88, "Starting Rebecca...")
            await asyncio.to_thread(rebecca_ops.start)
            if undo and not await self._redirect_running():
                # It takes the old panel's port, which the old panel needs if this fails.
                undo.insert(0, ["systemctl", "disable", "--now", "r-redirect"])
                remember_undo(undo)
            links = await self._keep_old_links(
                redirect, mapping, old, old_pair, public["base"], work,
                more_certs=await asyncio.to_thread(self._more_certificates, old, files["roots"]), keep_earlier=keep_earlier,
            )
            links["native"] = native
        except BaseException:
            if undo:
                await asyncio.shield(asyncio.to_thread(live.switch_on, undo))
                remember_undo([])
                job.log("The old panel was started again")
            raise
        finally:
            await close_source(self, source)
        if replaced:
            self._warn("existing_users_replaced", count=replaced)
        self._note_warnings(summary["notes"], summary["samples"], certs)
        self.local_only = self._panel_local_only(public["base"])
        if self.local_only:
            self._warn("panel_local_only")
        if certbot.get("attempted") and not certbot.get("ok"):
            self._warn("certbot_failed", detail=str(certbot.get("error") or "")[-200:])
        job.set_progress(100, "Migration complete")
        return self._result(panel, target.engine, summary, certs, links, certbot, public["base"])

    # ── source ───────────────────────────────────────────────────────

    async def _open(self, params: dict, work: Path) -> tuple[Path | None, SourceDb, str]:
        """(upload folder, open database, panel). The panel is detected, not trusted."""
        wanted = str(params.get("source_panel") or "")
        upload = params.get("upload_work_dir") or params.get("upload_path")
        root: Path | None = None
        paths: list[Path] = []
        if upload and Path(upload).exists():
            root = await asyncio.to_thread(_unpack, Path(upload), work / "upload")
            paths = await asyncio.to_thread(candidates, root)
            best = await asyncio.to_thread(identify_folder, root)
            if best:
                paths.sort(key=lambda p: str(p) != best["path"])
            if not paths:
                raise RuntimeError("The upload holds no database file (SQLite or SQL dump)")
        else:
            found = await live.fetch(wanted, work)
            if not found:
                raise RuntimeError("No database was uploaded and the old panel is not installed on this server")
            self.job.log(f"Reading the {wanted} installed on this server")
            paths = [found]
        reasons = []
        for path in paths[:6]:
            try:
                source = await open_source(self, path, work)
            except Exception as exc:  # noqa: BLE001 - try the next file, report all at the end
                reasons.append(f"{path.name}: {exc}")
                continue
            panel = identify(source, wanted)
            if panel:
                self.job.log(f"Source: {panel} database in {path.name}")
                if wanted and panel != wanted:
                    self._warn("other_panel_detected", panel=panel, wanted=wanted)
                return root, source, panel
            reasons.append(f"{path.name}: not a known panel database")
            await close_source(self, source)
        raise RuntimeError("No supported panel database found. " + "; ".join(reasons)[:600])

    def _side_files(self, panel: str, root: Path | None) -> dict:
        """.env, xray configs and certificate folders next to the database."""
        # A live install only speaks for this data when nothing was uploaded.
        roots = [root] if root else live.config_roots(panel)
        env: dict[str, str] = {}
        configs = []
        for folder in roots:
            for path in sorted(folder.rglob("*")):
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 20_000_000:
                    continue
                if path.name == ".env" or path.suffix == ".env":
                    parsed = _parse_env_lines(path.read_text(encoding="utf-8", errors="ignore"))
                    env = {**{k: v.strip("\"' ") for k, v in parsed.items()}, **env}
                elif path.suffix == ".json":
                    config = as_json(path.read_text(encoding="utf-8", errors="ignore"))
                    if isinstance(config, dict) and config.get("inbounds") and "outbounds" in config:
                        configs.append(config)
        return {"env": env, "xray": configs, "roots": roots}

    # ── target database ──────────────────────────────────────────────

    def _base_database(self, target: rebecca_ops.Database, land: Path) -> int:
        """Current-schema SQLite with everything the installed panel holds. Returns its user count."""
        fresh = db_copy.fresh_sqlite(land)
        try:
            # A panel that was updated but not started since still has the older schema.
            rebecca_ops.migrate_up(target)
            counts = db_copy.copy_rows(target, fresh)
        except Exception as exc:
            raise RuntimeError(
                "The installed Rebecca's admins, nodes and settings could not be read, so nothing "
                f"was replaced: {exc}"
            ) from exc
        return counts.get("users", 0)

    def _convert(self, importer, source: SourceDb, land: Path, files: dict) -> dict:
        merge = getattr(importer, "MERGES", False)
        landing = Landing(land, merge=merge, server_ip=detect_public_ip())
        try:
            before = landing.counts()["users"]
            result = importer.convert(source, landing, files)
            landing.finish()
            counts = landing.counts()
            landed = counts["users"] - before + landing.notes["already_here"]
            if landed != result["users"]:
                raise RuntimeError(f"Only {landed} of {result['users']} users were converted")
            if not counts["admins"]:
                self._warn("no_admin", command=CREATE_ADMIN_CMD)
            if merge:
                self._warn("inbounds_not_moved")
            elif not counts["inbounds"]:
                raise RuntimeError("The old panel has no inbound that Xray can run (VMess, VLESS, Trojan, Shadowsocks, Hysteria 2)")
            self.job.log("Converted: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
            for code, n in sorted(landing.notes.items()):
                self.job.log(f"  note {code} × {n}: {', '.join(landing.samples.get(code) or [])}")
            mapping = landing.link_mapping(
                result.get("suffixes"), result.get("query_formats"),
                tokens=result.get("tokens"), passthrough=result.get("passthrough") or (),
            )
            return {
                "users": landed, "total": counts["users"], "counts": counts, "sub_path": landing.sub_path(),
                "notes": dict(landing.notes), "samples": landing.samples, "native": bool(result.get("native")),
                "mapping": mapping if mapping["mappings"] or mapping.get("old_tokens") else {},
            }
        finally:
            landing.close()

    # ── certificates and ports ───────────────────────────────────────

    def _old_link_certificate(self, old: dict, roots: list[Path]) -> tuple[Path, Path] | None:
        """The certificate clients already trust for the old subscription address."""
        host = _public_host(old)
        own = None
        for cert in certificates.locate(old.get("cert") or "", roots):
            for key in certificates.locate(old.get("key") or "", roots):
                if certificates.pair_ok(cert, key):
                    if not host or certificates.covers(cert, host):
                        return cert, key
                    own = own or (cert, key)
        # A web server in front of the panel has a certificate of its own.
        if host and old["https"]:
            proxy = certificates.nginx_pair(host)
            if proxy:
                return proxy
            env = rebecca_ops.env_text()
            cert, key = (Path(read_env_var(env, k) or "/-") for k in ("UVICORN_SSL_CERTFILE", "UVICORN_SSL_KEYFILE"))
            if (certificates.pair_ok(cert, key) and certificates.covers(cert, host)
                    and certificates.cert_info(cert)["expires"] > time.time()):
                return cert, key
        return (host and self._trusted_pair(host, roots)) or own

    def _trusted_pair(self, host: str, roots: list[Path]) -> tuple[Path, Path] | None:
        """Not the stand-in this import may just have made for an inbound of the same domain."""
        pair = certificates.find_pair(host, self._certificate_roots(roots))
        if pair and certificates.cert_info(pair[0])["self_signed"] and pair[0].is_relative_to(REBECCA_DATA / "certs"):
            # A self-signed one that the old panel itself used is still better than none.
            pair = certificates.find_pair(host, [*roots, *certificates.KNOWN_ROOTS])
        return pair if pair and certificates.cert_info(pair[0])["expires"] > time.time() else None

    @staticmethod
    def _certificate_roots(roots: list[Path]) -> list[Path]:
        return [*roots, REBECCA_DATA / "certs", *certificates.KNOWN_ROOTS]

    def _more_certificates(self, old: dict, roots: list[Path]) -> list[tuple[Path, Path]]:
        """For the other domains the old panel handed out links with."""
        found = (certificates.nginx_pair(d) or self._trusted_pair(d, roots) for d in old.get("more_domains") or [])
        return list(dict.fromkeys(p for p in found if p))

    def _adopt_certificate(self, params: dict, old: dict, pair: tuple[Path, Path] | None) -> None:
        """Give Rebecca the old panel's certificate when it has no working one itself."""
        from app.services.subscription_prefix import write_ssl_env_paths

        env = rebecca_ops.env_text()
        own = [Path(read_env_var(env, k) or "/-") for k in ("UVICORN_SSL_CERTFILE", "UVICORN_SSL_KEYFILE")]
        if not pair or certificates.pair_ok(*own):
            return
        names = certificates.cert_info(pair[0])["names"]
        host = _public_host(old) or next((n for n in sorted(names) if "*" not in n), "")
        if not host:
            return
        cert, key = certificates.install_pair(*pair, host, REBECCA_DATA / "certs")
        if write_ssl_env_paths(Path(cert), Path(key)):
            self.job.log(f"Rebecca had no certificate; it now uses the one of {host}")
            self._warn("certificate_adopted", host=host)
            if not params.get("redirect_domain") and host_points_to_this_server(host):
                params["redirect_domain"], params["redirect_scheme"] = host, "https"
            elif int(params.get("redirect_port") or rebecca_ops.port()) == rebecca_ops.port():
                # The wizard may still have the HTTP defaults from before adoption.
                params["redirect_scheme"] = "https"
                if str(params.get("redirect_domain") or "").startswith("http://"):
                    params["redirect_domain"] = "https://" + params["redirect_domain"][7:]

    def _make_room_for_old_port(self, params: dict, old: dict) -> bool:
        """Old links and Rebecca may use the same port (8000): move Rebecca."""
        env = rebecca_ops.env_text()
        port = int(read_env_var(env, "UVICORN_PORT") or 8000)
        taken = {old["port"], *(old.get("extra_ports") or [])}
        if port not in taken:
            return False
        new = next((p for p in range(port + 1, port + 200) if p not in taken and live.port_is_free(p)), None)
        if not new:
            return False
        env = _set_env_var_simple(env, "UVICORN_PORT", str(new))
        prefix = read_env_var(env, "SUBSCRIPTION_URL_PREFIX") or ""
        if re.search(rf":{port}(?=/|$)", prefix):
            env = _set_env_var_simple(env, "SUBSCRIPTION_URL_PREFIX", re.sub(rf":{port}(?=/|$)", f":{new}", prefix))
        rebecca_ops.write_env(env)
        if int(params.get("redirect_port") or port) == port:
            params["redirect_port"] = new
        self.job.log(f"Old links use port {port}: Rebecca moves to port {new}")
        self._warn("panel_port_moved", old=port, new=new)
        return True

    async def _keep_old_links(
        self, wanted: bool, mapping: Path, old: dict, pair: tuple[Path, Path] | None, base: str, work: Path,
        *, more_certs: list[tuple[Path, Path]] | None = None, keep_earlier: bool = False,
    ) -> dict:
        links: dict = {"installed": False, "port": old["port"], "path": old["path"], "https": old["https"]}
        if not wanted:
            return links
        self.job.set_progress(95, "Keeping the old subscription links alive...")
        from app.services.redirect_ops import _live_r_redirect_ports

        wanted_ports = [old["port"], *(old.get("extra_ports") or [])]
        ours = set(_live_r_redirect_ports()) if await self._redirect_running() else set()
        ports = [p for p in wanted_ports if p in ours or await asyncio.to_thread(live.free_port, p)]
        if old["port"] not in ports:  # another program's port is never taken by force
            self._warn("redirect_port_busy", port=old["port"], base=base)
            if not ports:
                return links
        plain = set(old.get("plain_ports") or ([] if old["https"] else ports))
        links["port"], links["https"] = ports[0], ports[0] not in plain
        ok, error = await self._install_redirect_server(
            mapping, listen_port=ports[0], redirect_domain=base,
            ssl_cert=str(pair[0]) if pair else "", ssl_key=str(pair[1]) if pair else "",
            ssl_wanted=not plain.issuperset(ports), work_dir=work, extra_ports=ports[1:],
            prefer_given_certificate=True, plain_ports=plain, more_certs=more_certs, keep_earlier=keep_earlier,
        )
        links["installed"], links["error"] = ok, error
        if not ok:
            self._warn("redirect_failed", detail=(error or "")[-280:])
            return links
        if getattr(self, "_redirect_tls_src", "") == "self-signed":
            self._warn("redirect_self_signed")
        self.job.set_progress(98, "Testing the old links...")
        links["selftest"], messages = await self._selftest_old_links(mapping, listen_port=links["port"])
        links["messages"] = messages
        return links

    @staticmethod
    def _older_links_still_fit(land: Path) -> bool:
        """Links of an even older panel led to the one that is moved now.

        PasarGuard's and Marzban's key and user ids are taken over, so those tokens open in
        Rebecca as well. Of any other panel they would not even pass the signature check.
        """
        from app.services.redirect_ops import CONFIG_DIR

        try:
            entries = json.loads((Path(CONFIG_DIR) / "mapping.json").read_text(encoding="utf-8"))["mappings"]
            token = next(e["new_subscription_url"] for e in entries.values()).rstrip("/").rpartition("/")[2]
        except (OSError, ValueError, LookupError, StopIteration, AttributeError, TypeError):
            return False
        with sqlite3.connect(land) as db:
            secret = db.execute("SELECT subscription_secret_key FROM auth_secrets").fetchone()[0]
        return token_is_valid(token, secret)

    @staticmethod
    def _answers_at_old_address(old: dict, pair: tuple[Path, Path] | None) -> bool:
        """Rebecca opens links of its own family itself, when they reach it as before."""
        tls = bool(pair or read_env_var(rebecca_ops.env_text(), "UVICORN_SSL_CERTFILE"))
        # On a further port stands the web server that led to the old panel, unless it is free.
        return old["port"] == rebecca_ops.port() and old["https"] == tls and not any(
            live.port_is_free(p) for p in old.get("extra_ports") or ()
        )

    async def _redirect_running(self) -> bool:
        from app.services.redirect_ops import r_redirect_is_active

        return await r_redirect_is_active(self)

    # ── result ───────────────────────────────────────────────────────

    @staticmethod
    def _panel_local_only(base: str) -> bool:
        """Nobody outside reaches it; only a web server in front helps."""
        host = (read_env_var(rebecca_ops.env_text(), "UVICORN_HOST") or "").strip()
        return host in ("127.0.0.1", "localhost", "::1") and base.startswith("http://")

    def _warn(self, code: str, **values) -> None:
        text = WARNINGS[code]
        self.warnings.append({"code": code, **{lang: text[lang].format(**values) for lang in text}})

    def _note_warnings(self, notes: dict[str, int], samples: dict[str, list[str]], certs: dict) -> None:
        for code, count in notes.items():
            if code in WARNINGS:
                self._warn(code, count=count, items=", ".join(samples.get(code) or []))
        for kind in ("replaced", "self_signed", "expired"):
            if certs.get(kind):
                self._warn(f"certificate_{kind}", items=", ".join(certs[kind]))

    def _result(
        self, panel: str, target_db: str, summary: dict, certs: dict, links: dict, certbot: dict, base: str,
    ) -> dict:
        from app.services.subscription_prefix import manual_cert_guide

        counts = getattr(self, "copy_stats", None) or summary["counts"]
        messages = links.get("messages") or {}
        warnings = {
            lang: [w[lang] for w in self.warnings] + ((messages.get("warnings") or {}).get(lang) or [])
            for lang in ("en", "fa", "ru")
        }
        domains = list(certbot.get("domains") or [])
        failed = certbot.get("attempted") and not certbot.get("ok")
        selftest = links.get("selftest")
        return {
            "panel_url": self._get_panel_url(), "source_panel": panel,
            "subscription_mode": "native" if links.get("native") else "redirect",
            "redirect_installed": links["installed"], "redirect_port": links["port"],
            "redirect_path": links["path"], "redirect_domain": base,
            "redirect_scheme": "https" if links["https"] else "http", "target_db": target_db,
            "migrated_counts": counts, "verified_counts": counts,
            "transfer_summary": db_copy.summary(counts), "certificates": certs,
            "notes": [{"code": c, "count": n, "samples": summary["samples"].get(c) or []}
                      for c, n in summary["notes"].items()],
            "redirect_selftest": dict(selftest, summary=messages.get("summary") or {}) if selftest else None,
            "certbot_attempted": bool(certbot.get("attempted")), "certbot_ok": bool(certbot.get("ok")),
            "certbot_manual_guide": {
                lang: manual_cert_guide(domains, lang=lang) for lang in ("en", "fa", "ru")
            } if failed else None,
            "warnings": warnings, "old_panel_stopped": getattr(self, "old_panel_stopped", False),
            "panel_local_only": getattr(self, "local_only", False),
        }


def _public_host(old: dict) -> str:
    for text in (old.get("public"), old.get("domain")):
        text = str(text or "").strip()
        host = (urlsplit(text if "://" in text else f"//{text}").hostname or "") if text else ""
        if host and "*" not in host:
            return host
    return ""


def _unpack(upload: Path, box: Path) -> Path:
    """Folder with the uploaded files; archives inside it are opened too."""
    from app.services.archive_guard import is_tar_or_zip, safe_extract_archive

    box.mkdir(parents=True, exist_ok=True)
    if upload.is_file():
        if is_tar_or_zip(upload):
            safe_extract_archive(upload, box)
        else:
            shutil.copy2(upload, box / upload.name)
        return box
    for n, item in enumerate(sorted(p for p in upload.rglob("*") if p.is_file())):
        if item.name.endswith((".zip", ".tgz", ".tar", ".tar.gz")) and is_tar_or_zip(item):
            inner = box / f"archive-{n}"
            inner.mkdir()
            safe_extract_archive(item, inner)
        else:
            dest = box / item.relative_to(upload)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)
    return box


def _msg(en: str, fa: str, ru: str) -> dict[str, str]:
    return {"en": en, "fa": fa, "ru": ru}


WARNINGS: dict[str, dict[str, str]] = {
    "other_panel_detected": _msg(
        "The file is a {panel} database, not {wanted}; it was imported as {panel}.",
        "فایل، دیتابیس {panel} بود نه {wanted}؛ به‌عنوان {panel} منتقل شد.",
        "Файл оказался базой {panel}, а не {wanted}; импортирован как {panel}."),
    "old_panel_stopped": _msg(
        "The {panel} on this server was switched off because it uses the same ports. Nothing of it was deleted.",
        "{panel} روی همین سرور خاموش شد چون همان پورت‌ها را می‌گیرد. چیزی از آن حذف نشده است.",
        "{panel} на этом сервере остановлен: он занимает те же порты. Ничего не удалено."),
    "existing_users_replaced": _msg(
        "Rebecca already had {count} user(s); they were replaced. They are in the safety backup.",
        "ربکا از قبل {count} کاربر داشت که جایگزین شدند. نسخهٔ آن‌ها در بکاپ ایمنی هست.",
        "В Rebecca уже было пользователей: {count}. Они заменены и есть в страховочной копии."),
    "panel_port_moved": _msg(
        "Old links use port {old}, so Rebecca now runs on port {new}. Open the panel with the new port.",
        "لینک‌های قدیمی روی پورت {old} هستند، پس ربکا به پورت {new} رفت. پنل را با پورت جدید باز کنید.",
        "Старые ссылки используют порт {old}, поэтому Rebecca теперь на порту {new}."),
    "certificate_adopted": _msg(
        "Rebecca had no certificate, so it now uses the old panel's certificate for {host}.",
        "ربکا سرتیفیکیت نداشت؛ حالا از سرتیفیکیت پنل قبلی برای {host} استفاده می‌کند.",
        "У Rebecca не было сертификата; теперь используется сертификат старой панели для {host}."),
    "certificate_replaced": _msg(
        "The original certificate files were not found; another valid certificate was used for: {items}.",
        "فایل اصلی سرتیفیکیت پیدا نشد؛ سرتیفیکیت معتبر دیگری برای این دامنه‌ها گذاشته شد: {items}.",
        "Исходные файлы сертификата не найдены; использован другой действующий для: {items}."),
    "certificate_self_signed": _msg(
        "No certificate found for {items}. A temporary self-signed one keeps the core running; "
        "put the real files in /var/lib/rebecca/certs/<domain>/ and restart the core.",
        "سرتیفیکیت {items} پیدا نشد. فعلاً یک گواهی موقت خودامضا گذاشته شد تا هسته کار کند؛ "
        "فایل اصلی را در ‎/var/lib/rebecca/certs/<دامنه>/‎ بگذارید و هسته را ری‌استارت کنید.",
        "Сертификат для {items} не найден. Временно установлен самоподписанный; положите настоящие "
        "файлы в /var/lib/rebecca/certs/<домен>/ и перезапустите ядро."),
    "certificate_expired": _msg(
        "The certificate of {items} has expired — renew it.",
        "سرتیفیکیت {items} منقضی شده است — تمدیدش کنید.",
        "Срок сертификата для {items} истёк — обновите его."),
    "certbot_failed": _msg(
        "Certbot did not issue a certificate. {detail}",
        "Certbot سرتیفیکیت صادر نکرد. {detail}",
        "Certbot не выпустил сертификат. {detail}"),
    "redirect_failed": _msg(
        "Everything was moved, but the service for old subscription links did not start. {detail}",
        "همه‌چیز منتقل شد، ولی سرویس لینک‌های قدیمی بالا نیامد. {detail}",
        "Всё перенесено, но сервис старых ссылок не запустился. {detail}"),
    "panel_local_only": _msg(
        "Rebecca listens only on this server itself (UVICORN_HOST in .env), so subscription links, old and new, do not open "
        "for users. Set it to 0.0.0.0, or put Nginx or Caddy with https in front of it.",
        "ربکا فقط روی خود همین سرور گوش می‌دهد (UVICORN_HOST در .env)؛ پس لینک‌های اشتراک، قدیمی و جدید، برای کاربران باز "
        "نمی‌شوند. آن را 0.0.0.0 کنید یا Nginx یا Caddy با https جلویش بگذارید.",
        "Rebecca слушает только сам этот сервер (UVICORN_HOST в .env), ссылки подписки не откроются у пользователей. "
        "Поставьте 0.0.0.0 или Nginx/Caddy с https перед ней."),
    "inbounds_not_moved": _msg(
        "Hiddify has no fixed inbounds to move. Users are in the service “Hiddify”, connected to the inbounds "
        "Rebecca already has; add or change inbounds there.",
        "هیدیفای اینباند ثابتی برای انتقال ندارد. کاربران در سرویس «Hiddify» هستند و به اینباندهای فعلی ربکا وصل‌اند؛ "
        "اینباندها را همان‌جا اضافه یا ویرایش کنید.",
        "У Hiddify нет постоянных inbound для переноса. Пользователи в сервисе «Hiddify» и подключены к текущим "
        "inbound Rebecca; добавляйте и меняйте их там."),
    "redirect_self_signed": _msg(
        "Old https links are served with a self-signed certificate; many apps refuse it. "
        "Add a valid certificate for the old domain and run the migration again.",
        "لینک‌های قدیمی https با گواهی خودامضا جواب می‌دهند و خیلی از برنامه‌ها آن را رد می‌کنند. "
        "سرتیفیکیت معتبر دامنهٔ قبلی را اضافه و مهاجرت را دوباره اجرا کنید.",
        "Старые https-ссылки обслуживаются самоподписанным сертификатом; многие приложения его отклонят. "
        "Добавьте действующий сертификат старого домена и повторите миграцию."),
    "unsupported_inbound": _msg(
        "{count} inbound(s) use a protocol Rebecca's Xray core does not support and were left out: {items}.",
        "{count} اینباند پروتکلی دارند که هستهٔ Xray ربکا پشتیبانی نمی‌کند و منتقل نشدند: {items}.",
        "Inbound с неподдерживаемым протоколом пропущены ({count}): {items}."),
    "inbound_rebuilt": _msg(
        "xray_config.json was not found, so {count} inbound(s) were rebuilt from the database: {items}. "
        "REALITY inbounds got a new key; users must update their subscription.",
        "فایل xray_config.json نبود و {count} اینباند از روی دیتابیس بازسازی شد: {items}. "
        "اینباندهای REALITY کلید تازه گرفتند؛ کاربران باید ساب را به‌روز کنند.",
        "xray_config.json не найден, inbound восстановлены из базы ({count}): {items}. "
        "REALITY получил новый ключ; пользователям нужно обновить подписку."),
    "host_without_inbound": _msg(
        "{count} host(s) point to an inbound that does not exist: {items}.",
        "{count} هاست به اینباندی وصل بودند که وجود ندارد: {items}.",
        "Хосты без inbound пропущены ({count}): {items}."),
    "host_chain_dropped": _msg(
        "Chained hosts are not supported; the chain of these was dropped: {items}.",
        "هاست زنجیره‌ای پشتیبانی نمی‌شود؛ زنجیرهٔ این‌ها حذف شد: {items}.",
        "Цепочки хостов не поддерживаются: {items}."),
    "bad_uuid": _msg(
        "{count} user(s) had no valid UUID and were left out: {items}.",
        "{count} کاربر UUID معتبر نداشتند و منتقل نشدند: {items}.",
        "Пользователи без корректного UUID пропущены ({count}): {items}."),
    "already_here": _msg(
        "{count} user(s) were already in Rebecca with the same UUID; they were kept and their old links renewed.",
        "{count} کاربر با همین UUID از قبل در ربکا بودند؛ دست نخوردند و لینک قدیمی‌شان دوباره وصل شد.",
        "Пользователи с тем же UUID уже были в Rebecca ({count}); они сохранены, старые ссылки обновлены."),
    "no_link_path": _msg(
        "The backup has no link path, so old subscription links may not open.",
        "مسیر لینک‌ها در بکاپ نیست؛ ممکن است لینک‌های قدیمی باز نشوند.",
        "В копии нет пути ссылок; старые ссылки могут не открываться."),
    "removed_user": _msg(
        "{count} user(s) deleted in the old panel were not imported.",
        "{count} کاربر که در پنل قبلی حذف شده بودند منتقل نشدند.",
        "Удалённые в старой панели пользователи не перенесены: {count}."),
    "renamed_user": _msg(
        "{count} user name(s) were changed because Rebecca cannot use them (not Latin, or the same as another); "
        "the old name is in the note of the user: {items}.",
        "نام {count} کاربر عوض شد چون ربکا آن را قبول نمی‌کند (حروف غیرلاتین یا نام تکراری)؛ "
        "نام قبلی در یادداشت کاربر است: {items}.",
        "Изменено имён: {count} – Rebecca их не принимает (не латиница или повтор); "
        "прежнее имя в заметке пользователя: {items}."),
    "host_mask_dropped": _msg(
        "The noise or fragment of {count} host(s) is not valid for this Rebecca and was left out: {items}.",
        "نویز یا فرگمنت {count} هاست برای این نسخهٔ ربکا معتبر نبود و منتقل نشد: {items}.",
        "Noise или fragment недопустимы для этой версии Rebecca и пропущены, хостов: {count}: {items}."),
    "private_address": _msg(
        "This server only knows its private address {ip}; its public one could not be found out. "
        "Check the address of hosts that have no domain.",
        "این سرور فقط آی‌پی داخلی خودش ({ip}) را می‌شناسد و آی‌پی عمومی پیدا نشد. "
        "آدرس هاست‌هایی را که دامنه ندارند بررسی کنید.",
        "Сервер знает только свой внутренний адрес {ip}; внешний определить не удалось. "
        "Проверьте адреса хостов без домена."),
    "user_without_inbound": _msg(
        "{count} user(s) had no inbound Rebecca supports. They were moved, but have no server until you give them "
        "a service: {items}.",
        "{count} کاربر روی هیچ اینباند قابل پشتیبانی نبودند. منتقل شدند، ولی تا سرویس دیگری به آن‌ها ندهید سروری ندارند: {items}.",
        "У пользователей ({count}) нет поддерживаемых inbound. Они перенесены, но без серверов, пока вы не дадите им "
        "сервис: {items}."),
    "reset_period_dropped": _msg(
        "Rebecca resets traffic daily, weekly, monthly or yearly; other periods were dropped for {count} user(s): {items}.",
        "ربکا ریست روزانه، هفتگی، ماهانه و سالانه دارد؛ دورهٔ دیگر برای {count} کاربر حذف شد: {items}.",
        "Нестандартный период сброса трафика убран у пользователей ({count}): {items}."),
    "rolling_month_reset": _msg(
        "{count} user(s) had a rolling-month reset; Rebecca counts 30 days from the last reset.",
        "{count} کاربر ریست ماهانهٔ شناور داشتند؛ ربکا ۳۰ روز از آخرین ریست می‌شمارد.",
        "Скользящий месячный сброс заменён 30-дневным: {count}."),
    "routing_rule_needs_file": _msg(
        "{count} routing rule(s) need a geo file Rebecca does not have and were left out.",
        "{count} قانون مسیریابی به فایل geo نیاز داشت که در ربکا نیست و منتقل نشد.",
        "Правила маршрутизации, требующие внешнего geo-файла, пропущены: {count}."),
    "admin_password_unusable": _msg(
        "These admins cannot log in with their old password and were not created: {items}. "
        "Use the Rebecca admin you already have.",
        "رمز این ادمین‌ها در ربکا قابل استفاده نیست و ساخته نشدند: {items}. با ادمین فعلی ربکا وارد شوید.",
        "Пароли этих админов не подходят, они не созданы: {items}. Используйте текущего админа Rebecca."),
    "admin_kept": _msg(
        "Rebecca already had admin(s) with these names; they were kept with their current password: {items}.",
        "ادمین‌هایی با این نام از قبل در ربکا بودند و با رمز فعلی‌شان ماندند: {items}.",
        "Админы с такими именами уже были и сохранены с текущим паролем: {items}."),
    "core_on_node": _msg(
        "Rebecca has one main Xray configuration. {count} further one(s) were stored as switched-off nodes: {items}. "
        "Install rebecca-node on a server, set its address there and switch the node on.",
        "ربکا یک کانفیگ اصلی Xray دارد. {count} کانفیگ دیگر به‌صورت نود خاموش ذخیره شد: {items}. "
        "روی سرورش rebecca-node نصب کنید، آدرسش را در همان نود بگذارید و روشنش کنید.",
        "В Rebecca одна основная конфигурация Xray. Остальные ({count}) сохранены как выключенные узлы: {items}. "
        "Установите rebecca-node на сервер, укажите адрес и включите узел."),
    "no_admin": _msg(
        "Rebecca has no admin yet, so nobody can log in. Run on the server: {command}",
        "ربکا هنوز ادمینی ندارد و کسی نمی‌تواند وارد شود. روی سرور بزنید: {command}",
        "В Rebecca ещё нет админа, войти нельзя. Выполните на сервере: {command}"),
    "node_needs_install": _msg(
        "{count} node(s) were moved switched off: {items}. The old panel's node program does not work with Rebecca, so "
        "users connect only after you install rebecca-node on each server and switch the node on.",
        "{count} نود به‌صورت خاموش منتقل شد: {items}. برنامهٔ نود پنل قبلی با ربکا کار نمی‌کند؛ تا روی هر سرور "
        "rebecca-node نصب و نود را روشن نکنید، کاربران وصل نمی‌شوند.",
        "Узлы перенесены выключенными ({count}): {items}. Программа узла старой панели не работает с Rebecca: пользователи "
        "подключатся только после установки rebecca-node на каждый сервер и включения узла."),
    "groups_joined": _msg(
        "A Rebecca user has one service. {count} new service(s) were made for users with several groups: {items}.",
        "هر کاربر ربکا یک سرویس دارد. برای کاربرانی که چند گروه داشتند {count} سرویس تازه ساخته شد: {items}.",
        "У пользователя Rebecca один сервис. Для пользователей с несколькими группами создано сервисов: {count}: {items}."),
    "inbound_without_host": _msg(
        "{count} inbound(s) have no active host: {items}. In Rebecca users reach an inbound only through a host, so add one.",
        "{count} اینباند هاست فعال ندارند: {items}. در ربکا کاربر فقط از راه هاست به اینباند می‌رسد؛ برایشان هاست بسازید.",
        "Inbound без активного хоста ({count}): {items}. В Rebecca доступ к inbound идёт только через хост; добавьте его."),
    "host_security_none": _msg(
        "{count} host(s) had TLS switched off for clients. Rebecca always uses the security of the inbound: {items}.",
        "{count} هاست TLS را برای کلاینت خاموش کرده بودند. ربکا همیشه امنیت خود اینباند را می‌گذارد: {items}.",
        "У хостов ({count}) TLS для клиентов был отключён. Rebecca всегда берёт настройку inbound: {items}."),
    "host_extras_dropped": _msg(
        "Some client settings of {count} host(s) have no place in Rebecca and were left out: {items}.",
        "بعضی تنظیمات کلاینت در {count} هاست معادلی در ربکا ندارد و منتقل نشد: {items}.",
        "Часть клиентских настроек хостов ({count}) не имеет аналога в Rebecca: {items}."),
    "host_mask_client_formats": _msg(
        "{count} host(s) use fragment, noise or FinalMask: {items}. Rebecca gives no Clash and no sing-box subscription to "
        "users of a service with such a host; v2ray clients work. Remove it from the host if you need those formats.",
        "{count} هاست فرگمنت، نویز یا FinalMask دارند: {items}. ربکا به کاربران سرویسی که چنین هاستی دارد اشتراک Clash و "
        "sing-box نمی‌دهد؛ کلاینت‌های v2ray کار می‌کنند. اگر آن فرمت‌ها را لازم دارید، این تنظیم را از هاست بردارید.",
        "Хосты с fragment, noise или FinalMask ({count}): {items}. Rebecca не отдаёт подписку Clash и sing-box пользователям "
        "сервиса с таким хостом; клиенты v2ray работают. Уберите настройку, если нужны эти форматы."),
    "hwid_limit_dropped": _msg(
        "The device (HWID) limit of {count} user(s) has no equivalent in Rebecca and was not moved.",
        "محدودیت دستگاه (HWID) برای {count} کاربر معادلی در ربکا ندارد و منتقل نشد.",
        "Лимит устройств (HWID) не имеет аналога в Rebecca: {count}."),
    "wireguard_dropped": _msg(
        "{count} user(s) had WireGuard. Rebecca makes its own WireGuard keys, so these connections were not moved.",
        "{count} کاربر WireGuard داشتند. ربکا کلیدهای WireGuard خودش را می‌سازد؛ این اتصال‌ها منتقل نشد.",
        "WireGuard был у пользователей: {count}. Rebecca создаёт свои ключи, эти подключения не перенесены."),
    "core_dropped": _msg(
        "{count} core(s) are not Xray cores and were left out: {items}.",
        "{count} هسته از نوع Xray نبودند و منتقل نشدند: {items}.",
        "Ядра другого типа, не Xray, пропущены ({count}): {items}."),
    "inbound_was_excluded": _msg(
        "{count} inbound(s) were hidden from the old panel. Rebecca manages the clients of every inbound, so clients "
        "written there by hand are gone: {items}.",
        "{count} اینباند از دید پنل قبلی پنهان بود. ربکا کلاینت‌های همهٔ اینباندها را خودش مدیریت می‌کند و کلاینت‌های "
        "دستی آن‌ها حذف شد: {items}.",
        "Inbound, скрытые от старой панели: {count}. Rebecca сама управляет клиентами, вписанные вручную удалены: {items}."),
    "template_dropped": _msg(
        "{count} user template(s) have no equivalent in Rebecca: {items}.",
        "{count} قالب کاربری (User Template) معادلی در ربکا ندارد: {items}.",
        "Шаблоны пользователей не имеют аналога в Rebecca ({count}): {items}."),
    "next_plan_fixed_date": _msg(
        "Rebecca stores a fixed end date for the next plan. For {count} user(s) it was counted from the end of the current one.",
        "ربکا برای پلن بعدی تاریخ پایان ثابت نگه می‌دارد. برای {count} کاربر از پایان پلن فعلی حساب شد.",
        "Rebecca хранит точную дату конца следующего плана. Для пользователей ({count}) она отсчитана от конца текущего."),
    "admin_role_simplified": _msg(
        "{count} admin(s) had a custom role and are standard admins now; check their permissions: {items}.",
        "{count} ادمین نقش سفارشی داشتند و حالا ادمین معمولی هستند؛ دسترسی‌هایشان را بررسی کنید: {items}.",
        "Админы с особой ролью ({count}) стали обычными; проверьте их права: {items}."),
}
