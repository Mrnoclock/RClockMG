"""Panel definitions and migration capability matrix."""

from app.models import PanelInfo, PanelPrerequisites

PANEL_GITHUB_URL = "https://github.com/rebeccapanel/Rebecca"
DOCS_NODE_URL = "https://github.com/rebeccapanel/rebecca-node"
CREATE_ADMIN_CMD = "rebecca cli admin create --role full_access"
_SCRIPT_URL = "https://raw.githubusercontent.com/rebeccapanel/Rebecca/master/scripts/rebecca/rebecca-binary.sh"


def _install(name: str, engine: str, en: str, fa: str, ru: str) -> dict:
    return {
        "label": {lang: name for lang in ("en", "fa", "ru")}, "desc": {"en": en, "fa": fa, "ru": ru},
        "cmd": f"curl -fsSL {_SCRIPT_URL} -o /tmp/rebecca.sh \\\n  && sudo bash /tmp/rebecca.sh install --database {engine}",
    }


# Commands of Rebecca's own installer (shown to copy — the wizard never runs them).
REBECCA_INSTALL_COMMANDS: dict[str, dict] = {
    "mariadb": _install("MariaDB", "mariadb", "For panels with many users.", "برای پنل‌های پرکاربر.", "Для панелей с большим числом пользователей."),
    "mysql": _install("MySQL", "mysql", "Rebecca's own default for servers.", "پیش‌فرض خود ربکا برای سرور.", "Вариант Rebecca по умолчанию."),
    "sqlite": _install("SQLite", "sqlite", "One file, no database server. For small panels.",
                       "یک فایل، بدون سرور دیتابیس. برای پنل کوچک.", "Один файл, без сервера БД. Для небольших панелей."),
}
REBECCA_INSTALL_DBS = list(REBECCA_INSTALL_COMMANDS)


def _import_panel(
    panel_id: str, title: str, icon: str, engines: list[str], *, file: dict[str, str],
    experimental: bool = True, admins: bool = True, users_only: bool = False,
) -> PanelInfo:
    """Panels moved by ``migrators/panel_import.py``; they differ only in their files."""
    warnings = {
        "en": [
            "Install Rebecca on this server first; its admins, nodes and settings are kept.",
            f"Upload: {file['en']} (one ZIP or separate files). If the panel runs on this server, no upload is needed.",
            "Users, limits, inbounds, hosts, services and certificates are moved; passwords and UUIDs do not change.",
            "Rebecca runs Xray on nodes: install rebecca-node on each server afterwards, or users cannot connect.",
            "The old panel is switched off on this server so its ports are free; nothing of it is deleted.",
        ],
        "fa": [
            "اول Rebecca را روی همین سرور نصب کنید؛ ادمین‌ها، نودها و تنظیمات آن حفظ می‌شود.",
            f"آپلود کنید: {file['fa']} (یک ZIP یا فایل‌های جدا). اگر پنل روی همین سرور است، آپلود لازم نیست.",
            "کاربران، محدودیت‌ها، اینباندها، هاست‌ها، سرویس‌ها و سرتیفیکیت‌ها منتقل می‌شوند؛ رمزها و UUIDها عوض نمی‌شوند.",
            "ربکا Xray را روی نود اجرا می‌کند: بعد از مهاجرت روی هر سرور rebecca-node نصب کنید، وگرنه کاربران وصل نمی‌شوند.",
            "پنل قبلی روی این سرور خاموش می‌شود تا پورت‌هایش آزاد شود؛ چیزی از آن حذف نمی‌شود.",
        ],
        "ru": [
            "Сначала установите Rebecca на этот сервер; его админы, ноды и настройки сохранятся.",
            f"Загрузите: {file['ru']} (один ZIP или отдельные файлы). Если панель на этом сервере, загрузка не нужна.",
            "Переносятся пользователи, лимиты, inbound, хосты, сервисы и сертификаты; пароли и UUID не меняются.",
            "Rebecca запускает Xray на узлах: затем установите rebecca-node на каждый сервер, иначе пользователи не подключатся.",
            "Старая панель на этом сервере будет остановлена, чтобы освободить порты; ничего не удаляется.",
        ],
    }
    everything = {
        "en": f"Everything from {title}: users, inbounds, hosts, services and certificates. Old links keep working.",
        "fa": f"همه‌چیز از {title}: کاربر، اینباند، هاست، سرویس و سرتیفیکیت. لینک‌های قدیمی کار می‌کنند.",
        "ru": f"Всё из {title}: пользователи, inbound, хосты, сервисы, сертификаты. Старые ссылки работают.",
    }
    if users_only:
        everything = {
            "en": f"All users of {title} with their UUIDs and limits. Old links keep working.",
            "fa": f"همهٔ کاربران {title} با همان UUID و محدودیت‌ها. لینک‌های قدیمی کار می‌کنند.",
            "ru": f"Все пользователи {title} с их UUID и лимитами. Старые ссылки работают.",
        }
        warnings["en"][2] = "Users join your Rebecca and get its inbounds; Hiddify's own inbounds are not moved."
        warnings["fa"][2] = "کاربران به ربکای شما اضافه می‌شوند و اینباندهای آن را می‌گیرند؛ اینباندهای هیدیفای منتقل نمی‌شود."
        warnings["ru"][2] = "Пользователи добавятся в ваш Rebecca и получат его inbound; inbound Hiddify не переносятся."
    if not admins:
        warnings["en"].append("Admins cannot be moved (their password format differs).")
        warnings["fa"].append("ادمین‌ها منتقل نمی‌شوند (قالب رمزشان فرق دارد).")
        warnings["ru"].append("Админы не переносятся (другой формат пароля).")
    return PanelInfo(
        id=panel_id, name={lang: title for lang in ("en", "fa", "ru")}, icon=icon,
        support_level="experimental" if experimental else "full", subscription_mode="redirect",
        description=everything,
        warnings=warnings,
        prerequisites=PanelPrerequisites(
            rebecca_required=True, rebecca_required_before=True,
            source_panel_required=False, source_panel_required_before=False,
            install_notes={
                "en": f"1) Install Rebecca. 2) Upload {file['en']}.",
                "fa": f"۱) Rebecca را نصب کنید. ۲) {file['fa']} را آپلود کنید.",
                "ru": f"1) Установите Rebecca. 2) Загрузите {file['ru']}.",
            },
        ),
        supported_source_dbs=engines,
    )


PANELS: dict[str, PanelInfo] = {
    "pasarguard": _import_panel(
        "pasarguard", "PasarGuard", "🛡️", ["sqlite", "mysql", "mariadb", "postgresql", "timescaledb"], experimental=False,
        file={
            "en": "its backup ZIP, or db.sqlite3 / the SQL dump together with .env and certs",
            "fa": "بکاپ ZIP آن، یا db.sqlite3 / دامپ SQL همراه .env و پوشهٔ certs",
            "ru": "ZIP-копию или db.sqlite3 / SQL-дамп вместе с .env и certs",
        },
    ),
    "marzban": _import_panel(
        "marzban", "Marzban", "🧱", ["sqlite", "mysql", "mariadb"], experimental=False,
        file={
            "en": "its backup, or db.sqlite3 / the SQL dump, always with xray_config.json; .env and certs if you have them",
            "fa": "بکاپ آن، یا db.sqlite3 / دامپ SQL؛ همیشه همراه xray_config.json، و در صورت وجود ‎.env و certs",
            "ru": "копию или db.sqlite3 / SQL-дамп, обязательно с xray_config.json; .env и certs, если есть",
        },
    ),
    "3x-ui": _import_panel(
        "3x-ui", "3X-UI / X-UI", "📡", ["sqlite"], experimental=False,
        file={"en": "x-ui.db", "fa": "فایل x-ui.db", "ru": "x-ui.db"},
    ),
    "marzneshin": _import_panel(
        "marzneshin", "Marzneshin", "🌿", ["sqlite", "mysql", "mariadb"],
        file={
            "en": "db.sqlite3 or the SQL dump, together with xray_config.json, .env and certs",
            "fa": "db.sqlite3 یا دامپ SQL، همراه xray_config.json و .env و پوشهٔ certs",
            "ru": "db.sqlite3 или SQL-дамп вместе с xray_config.json, .env и certs",
        },
    ),
    "remnawave": _import_panel(
        "remnawave", "Remnawave", "🌊", ["postgresql"],
        file={
            "en": "PostgreSQL dump (.sql or .sql.gz), together with .env",
            "fa": "دامپ PostgreSQL (‎.sql یا ‎.sql.gz) همراه .env",
            "ru": "Дамп PostgreSQL (.sql или .sql.gz) вместе с .env",
        },
        admins=False,
    ),
    "s-ui": _import_panel(
        "s-ui", "S-UI", "🧩", ["sqlite"],
        file={"en": "s-ui.db", "fa": "فایل s-ui.db", "ru": "s-ui.db"},
    ),

    "hiddify": _import_panel(
        "hiddify", "Hiddify Manager", "🔮", ["mysql", "mariadb"],
        file={
            "en": "the JSON export from the panel, or its SQL dump",
            "fa": "فایل JSON خروجی پنل، یا دامپ SQL",
            "ru": "JSON-экспорт панели или SQL-дамп",
        },
        experimental=False, admins=False, users_only=True,
    ),
}

DATABASE_TYPES = {
    "sqlite": {"name": {"en": "SQLite", "fa": "SQLite", "ru": "SQLite"}},
    "mysql": {"name": {"en": "MySQL", "fa": "MySQL", "ru": "MySQL"}},
    "mariadb": {"name": {"en": "MariaDB", "fa": "MariaDB", "ru": "MariaDB"}},
    "postgresql": {"name": {"en": "PostgreSQL", "fa": "PostgreSQL", "ru": "PostgreSQL"}},
    "timescaledb": {"name": {"en": "TimescaleDB", "fa": "TimescaleDB", "ru": "TimescaleDB"}},
}

SUBSCRIPTION_LABELS = {
    "native": {"en": "Links preserved", "fa": "لینک‌ها حفظ می‌شوند", "ru": "Ссылки сохраняются"},
    "redirect": {"en": "Links preserved via redirect", "fa": "لینک‌ها با redirect حفظ می‌شوند", "ru": "Ссылки через redirect"},
    "changed": {"en": "Links will change", "fa": "لینک‌ها تغییر می‌کنند", "ru": "Ссылки изменятся"},
}
