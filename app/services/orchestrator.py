"""Migration job orchestrator."""

import asyncio
import traceback
from typing import Callable

from app.services.migrators.base import MigrationJob
from app.services.migrators.panel_import import PanelImportMigrator

from app.services.panel_import import IMPORTERS
from app.services.panel_job_lock import (
    PanelJobAlreadyRunning,
    acquire_panel_busy,
    ensure_panel_idle,
    release_panel_busy,
)

from app.services.safe_run import run_with_rollback


def _cleanup_job_workdirs(job_id: str) -> None:
    """Remove source copies (DB + .env) left under BACKUP_DIR after a successful run.

    Best-effort and conservative: only scratch dirs named after this job.
    """
    import shutil

    from app.config import BACKUP_DIR

    if not job_id or "/" in job_id or ".." in job_id:
        return
    shutil.rmtree(BACKUP_DIR / f"import-{job_id}", ignore_errors=True)


_active_jobs: dict[str, MigrationJob] = {}
_job_tasks: set[asyncio.Task] = set()
MAX_FINISHED_JOBS = 20


def _prune_finished_jobs() -> None:
    finished = [j for j in _active_jobs.values() if j.status in ("success", "error")]
    for job in finished[: max(0, len(finished) - MAX_FINISHED_JOBS)]:
        _active_jobs.pop(job.job_id, None)
        job.clear_log_callbacks()


def get_job(job_id: str) -> MigrationJob | None:
    return _active_jobs.get(job_id)


def get_running_migration_job() -> MigrationJob | None:
    """Return the in-flight job if any (pending/running)."""
    for job in _active_jobs.values():
        if job.status in ("pending", "running"):
            return job
    return None


# Backward-compatible alias used by API / older imports.
MigrationAlreadyRunning = PanelJobAlreadyRunning


async def start_migration(params: dict, on_log: Callable | None = None) -> MigrationJob:
    panel = str(params.get("source_panel") or "")
    if panel not in IMPORTERS:
        raise ValueError(f"Unsupported panel: {panel}")

    ensure_panel_idle()

    _prune_finished_jobs()
    job = MigrationJob()
    _active_jobs[job.job_id] = job

    if on_log:
        job.on_log(on_log)

    try:
        acquire_panel_busy(kind="migrate", job_id=job.job_id)
    except Exception:
        _active_jobs.pop(job.job_id, None)
        raise

    async def _run():
        try:
            job.status = "running"

            async def _attempt(_stronger: bool) -> dict:
                job.set_progress(1, "Starting migration...")
                run_params = dict(params)
                return await PanelImportMigrator(job, run_params).run(run_params)

            result = await run_with_rollback(
                job, kind="migrate", attempt=_attempt,
                allow_without_rollback=bool(params.get("allow_without_rollback")),
            )
            result["panel_healthy"] = True
            job.result = result
            job.status = "success"
            job.set_progress(100, "Migration completed successfully!")
            try:
                await asyncio.to_thread(_cleanup_job_workdirs, job.job_id)
            except Exception:
                pass
        except Exception as e:
            from app.services.panel_restore import explain_restore_error

            explain = explain_restore_error(e)
            job.status = "error"
            job.message = explain.get("fa") or explain.get("en") or str(e)
            job.log(f"Error: {explain.get('detail') or e}")
            job.log(traceback.format_exc())
            job.result = {"error": str(e), "error_explain": explain, "rollback": getattr(job, "rollback", None)}
        finally:
            release_panel_busy(job_id=job.job_id)

    task = asyncio.create_task(_run())
    _job_tasks.add(task)
    task.add_done_callback(_job_tasks.discard)
    return job
