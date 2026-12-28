"""Define which files the wizard must collect per panel / migration context."""

from __future__ import annotations

from app.panels import PANELS
from app.services.panel_import.live import is_installed

SLOT_DEFS: dict[str, dict] = {
    "bundle_zip": {
        "accept": [".zip", ".gz", ".tgz", ".tar"],
        "label": {
            "en": "Full backup ZIP",
            "fa": "بکاپ کامل (ZIP)",
            "ru": "Полная копия (ZIP)",
        },
        "hint": {
            "en": "All files in one zip — db, .env, certs, xray_config",
            "fa": "همه فایل‌ها در یک zip — دیتابیس، .env، گواهی‌ها، xray_config",
            "ru": "Все файлы в одном zip",
        },
    },
    "database": {
        "accept": [".sqlite3", ".db", ".sql"],
        "label": {
            "en": "Database file",
            "fa": "فایل دیتابیس",
            "ru": "Файл базы данных",
        },
        "hint": {
            "en": "db.sqlite3 (SQLite) or .sql dump (MySQL/MariaDB)",
            "fa": "db.sqlite3 برای SQLite یا فایل .sql برای MySQL",
            "ru": "db.sqlite3 или .sql дамп",
        },
    },
    "env": {
        "accept": [".env", ".txt"],
        "label": {
            "en": "Environment file (.env)",
            "fa": "فایل .env",
            "ru": "Файл .env",
        },
        "hint": {
            "en": "The panel's .env — subscription URL, SSL, DB password",
            "fa": "‎.env پنل — لینک اشتراک، SSL، رمز DB",
            "ru": ".env панели — подписка, SSL, пароль БД",
        },
    },
    "xray_config": {
        "accept": [".json"],
        "label": {
            "en": "Xray config",
            "fa": "تنظیمات Xray",
            "ru": "Конфиг Xray",
        },
        "hint": {
            "en": "xray_config.json from the panel's data folder",
            "fa": "xray_config.json از پوشهٔ دادهٔ پنل",
            "ru": "xray_config.json из папки данных панели",
        },
    },
    "certs": {
        "accept": [".zip"],
        "label": {
            "en": "SSL certificates (zip)",
            "fa": "گواهی SSL (zip)",
            "ru": "SSL сертификаты (zip)",
        },
        "hint": {
            "en": "Zip of certs/ folder — keeps subscription links working",
            "fa": "zip پوشه certs/ — برای حفظ لینک‌ها",
            "ru": "zip папки certs/",
        },
    },
}


def _slot(id_: str, required: bool, **extra) -> dict:
    base = {**SLOT_DEFS[id_], "id": id_, "required": required}
    base.update(extra)
    return base


def get_upload_requirements(panel_id: str) -> dict:
    """Return upload policy and slot list for the wizard."""
    if panel_id not in PANELS:
        return {"upload_mode": "none", "reason": {}, "slots": []}
    here = is_installed(panel_id)
    reason = {
        "en": "This panel was found on this server — upload only to use another backup",
        "fa": "این پنل روی همین سرور پیدا شد — فقط برای بکاپ دیگر آپلود کنید",
        "ru": "Панель найдена на этом сервере — загрузка только для другой копии",
    } if here else {
        "en": "Upload the panel's database or its full backup",
        "fa": "دیتابیس پنل یا بکاپ کاملش را آپلود کنید",
        "ru": "Загрузите базу панели или её полную копию",
    }
    engines = PANELS[panel_id].supported_source_dbs
    accept = [".db", ".sqlite3"] if "sqlite" in engines else []
    accept += [".sql", ".gz", ".dump"] if engines != ["sqlite"] else []
    if panel_id == "hiddify":
        accept.append(".json")
    slots = [
        _slot("bundle_zip", False, exclusive=True),
        _slot("database", True, accept=accept, db_types=engines, hint={
            lang: f"{note}: {' / '.join(accept)}"
            for lang, note in (("en", "Database file"), ("fa", "فایل دیتابیس"), ("ru", "Файл базы"))
        }),
        _slot("env", False),
        _slot("certs", False),
    ]
    if panel_id in ("marzban", "marzneshin"):
        # Marzban keeps its inbounds only in this file.
        slots.insert(3, _slot("xray_config", panel_id == "marzban"))
    return {
        "upload_mode": "optional" if here else "required",
        "allow_zip": True, "allow_separate": True, "reason": reason, "slots": slots,
    }
