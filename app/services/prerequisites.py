"""System prerequisite checks."""

import os
import shutil
from pathlib import Path

from app.config import BACKUP_DIR, REBECCA_DIR, UPLOAD_DIR
from app.panels import PANELS
from app.services import rebecca_ops
from app.services.panel_import.live import is_installed


def _read_mem_value_bytes(label: str) -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith(label):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) * 1024
    except Exception:
        return None
    return None


def _disk_stats(path: Path) -> dict | None:
    try:
        usage = shutil.disk_usage(str(path))
    except Exception:
        return None
    return {
        "path": str(path),
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
    }


def _classify_resources(resources: dict) -> tuple[str, list[str]]:
    reasons: list[str] = []
    memory = resources.get("memory") or {}
    storage = resources.get("storage") or {}
    upload = storage.get("upload") or {}
    backup = storage.get("backup") or {}

    mem_avail = memory.get("available_bytes") or 0
    mem_total = memory.get("total_bytes") or 0
    upload_free = upload.get("free_bytes") or 0
    backup_free = backup.get("free_bytes") or 0
    cpu_count = resources.get("cpu_count") or 0
    load_ratio = resources.get("load_ratio_1m")

    # 2 GB RAM + 2 CPU is considered a normal baseline for this panel family.
    if mem_avail and mem_avail < 768 * 1024 * 1024:
        reasons.append("low_ram")
    if upload_free and upload_free < 4 * 1024 * 1024 * 1024:
        reasons.append("low_upload_disk")
    if backup_free and backup_free < 4 * 1024 * 1024 * 1024:
        reasons.append("low_backup_disk")
    if cpu_count and cpu_count <= 1:
        reasons.append("low_cpu")
    if isinstance(load_ratio, (int, float)) and load_ratio >= 1.6:
        reasons.append("high_load")

    if reasons:
        return "weak", reasons

    strong_signals = 0
    if mem_total >= 8 * 1024 * 1024 * 1024 and mem_avail >= 3 * 1024 * 1024 * 1024:
        strong_signals += 1
    if upload_free >= 16 * 1024 * 1024 * 1024 and backup_free >= 16 * 1024 * 1024 * 1024:
        strong_signals += 1
    if cpu_count >= 4:
        strong_signals += 1
    if isinstance(load_ratio, (int, float)) and load_ratio <= 0.65:
        strong_signals += 1

    if strong_signals >= 3:
        return "strong", []
    return "normal", []


def _resource_status() -> dict:
    load_average = None
    load_ratio = None
    try:
        one, five, fifteen = os.getloadavg()
        load_average = {"1m": one, "5m": five, "15m": fifteen}
    except Exception:
        pass

    cpu_count = os.cpu_count() or 0
    if load_average and cpu_count:
        load_ratio = round(load_average["1m"] / cpu_count, 2)

    resources = {
        "cpu_count": cpu_count or None,
        "load_average": load_average,
        "load_ratio_1m": load_ratio,
        "memory": {
            "total_bytes": _read_mem_value_bytes("MemTotal:"),
            "available_bytes": _read_mem_value_bytes("MemAvailable:"),
        },
        "storage": {
            "upload": _disk_stats(UPLOAD_DIR),
            "backup": _disk_stats(BACKUP_DIR),
        },
    }
    profile, reasons = _classify_resources(resources)
    resources["profile"] = profile
    resources["profile_reasons"] = reasons
    return resources


def is_root() -> bool:
    return os.geteuid() == 0 if hasattr(os, "geteuid") else True


def get_system_status() -> dict:
    """Server-wide detection for step 0 and install recheck."""
    return {
        "rebecca": rebecca_ops.installed(),
        "root": is_root(),
        "rebecca_db": rebecca_ops.database_type(),
        "rebecca_version": rebecca_ops.version() if rebecca_ops.installed() else None,
        "rebecca_path": str(REBECCA_DIR) if rebecca_ops.installed() else None,
        "resources": _resource_status(),
    }


def check_prerequisites(panel_id: str) -> dict:
    panel = PANELS.get(panel_id)
    if not panel:
        return {"ok": False, "checks": [], "message": {"en": "Invalid panel", "fa": "پنل نامعتبر", "ru": "Неверная панель"}}
    root_ok, installed, here = is_root(), rebecca_ops.installed(), is_installed(panel_id)
    name = panel.name["en"]
    checks = [
        {
            "id": "root",
            "label": {"en": "Root access", "fa": "دسترسی root", "ru": "Root доступ"},
            "ok": root_ok,
            "detail": {
                "en": "OK" if root_ok else "Required to change the panel's files",
                "fa": "فعال" if root_ok else "برای تغییر فایل‌های پنل لازم است",
                "ru": "OK" if root_ok else "Нужен для изменений",
            },
        },
        {
            "id": "rebecca",
            "label": {"en": "Rebecca installed", "fa": "ربکا نصب شده", "ru": "Rebecca установлена"},
            "ok": installed,
            "required_before": True,
            "detail": {
                "en": f"Found at {REBECCA_DIR}" if installed else "Install Rebecca first",
                "fa": f"نصب در {REBECCA_DIR}" if installed else "ابتدا ربکا را نصب کنید",
                "ru": f"Найдена в {REBECCA_DIR}" if installed else "Сначала установите Rebecca",
            },
        },
        {
            "id": "import_source",
            "label": {"en": f"{name} database", "fa": f"دیتابیس {name}", "ru": f"База {name}"},
            "ok": here,
            "optional": True,
            "detail": {
                "en": "Found on this server" if here else "Upload it in step 2 (required before migration)",
                "fa": "روی همین سرور پیدا شد" if here else "در مرحله ۲ آپلود کنید",
                "ru": "Найдена на сервере" if here else "Загрузите на шаге 2",
            },
        },
    ]
    ok = root_ok and installed
    return {
        "ok": ok,
        "checks": checks,
        "install_notes": panel.prerequisites.install_notes,
        "message": {
            "en": "Ready to migrate" if ok else "Missing prerequisites",
            "fa": "آماده مهاجرت" if ok else "پیش‌نیازهای ناقص",
            "ru": "Готово" if ok else "Не хватает условий",
        },
        "detected": {"rebecca": installed, "rebecca_db": rebecca_ops.database_type()},
    }
