"""Pre-migration validation — block migration if prerequisites fail."""

from app.panels import PANELS
from app.services.panel_import.live import is_installed
from app.services.prerequisites import check_prerequisites
from app.services.upload import get_upload_analysis, get_upload_path
from app.services.upload_bundle import get_bundle_status


def validate_migration(params: dict) -> dict:
    """Return {ok: bool, errors: [{en, fa, ru}]}"""
    panel_id = str(params.get("source_panel") or "")
    if panel_id not in PANELS:
        return {"ok": False, "errors": [_msg("Invalid panel", "پنل نامعتبر", "Неверная панель")]}
    errors = [c["label"] for c in check_prerequisites(panel_id)["checks"] if not c.get("optional") and not c["ok"]]

    bundle_id, upload_id = params.get("upload_bundle_id"), params.get("upload_id")
    bundle = get_bundle_status(bundle_id) if bundle_id else None
    uploaded = params.get("upload_path") or params.get("upload_work_dir") or (get_upload_path(upload_id) if upload_id else None)
    if bundle and not bundle.get("complete"):
        errors += [m["label"] for m in bundle.get("missing") or [] if m.get("label")]
    elif uploaded and not bundle:
        analysis = params.get("upload_analysis") or (get_upload_analysis(upload_id) if upload_id else None)
        if analysis and not analysis.get("backup_ok"):
            errors += analysis.get("missing") or [_msg(
                "No panel database was found in the upload", "در فایل آپلودشده دیتابیس پنل پیدا نشد",
                "В загруженном файле не найдена база панели",
            )]
    if not uploaded and not bundle and not is_installed(panel_id):
        errors.append(_msg(
            "The old panel is not on this server — upload its database",
            "پنل قبلی روی این سرور نیست — دیتابیسش را آپلود کنید",
            "Старой панели нет на сервере — загрузите её базу",
        ))
    return {"ok": not errors, "errors": errors}


def _msg(en: str, fa: str, ru: str) -> dict:
    return {"en": en, "fa": fa, "ru": ru}
