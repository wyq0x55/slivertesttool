"""Huey task definitions (run in the worker process).

The single ``run_task`` task waits for a license slot (via the DB-backed gate),
marks the task RUNNING, delegates execution to :mod:`app.runners.test_runner`,
and always releases its slot afterwards. A Flask app + context is created lazily
so the worker shares the exact same models, database and configuration as the
web process.
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import socket
import threading
import time
from pathlib import Path

from huey import crontab

from .huey_app import aux_huey, huey

logger = logging.getLogger("silvetestapp.tasks")

_LICENSE_POLL_SECONDS = 0.5

# A run that cannot start yet waits on a Huey consumer thread. Those threads are
# shared with AI generation and the unit-test pipeline, so the number of run
# attempts allowed to *wait* in one worker is bounded (see _wait_capacity). An
# attempt over that bound goes back on the schedule after this delay instead of
# blocking a thread; enough waiters remain to take every license as it frees.
_OVERFLOW_RETRY_SECONDS = 30.0

# Dispatch lease: a dequeued run message is invisible to huey.pending() and
# huey.scheduled() while its thread waits for a license or pool instance, so the
# periodic recovery used to re-publish it every minute. The waiting thread keeps
# a heartbeat in Huey's PostgreSQL key/value table instead; recovery treats a
# fresh heartbeat as "already published". The heartbeat stops with the thread
# (or the process), so a lost message is recovered once the lease goes stale.
_DISPATCH_LEASE_TTL_SECONDS = 120.0
_DISPATCH_LEASE_RENEW_SECONDS = 15.0

_waiters_lock = threading.Lock()
_waiters = 0

# Lazily-created worker-side Flask application (avoids an import cycle with the
# app factory and keeps a single app per worker process).
_worker_app = None


def _get_app():
    global _worker_app
    if _worker_app is None:
        from .. import create_app

        _worker_app = create_app()
    return _worker_app


def _utcnow() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


# --------------------------------------------------------------------------- #
# Pre-warmed Silver instance pool (worker-process singleton)
# --------------------------------------------------------------------------- #
def _pooling_enabled(config, app=None) -> bool:
    """Whether the pre-warmed pool path is used for a run.

    ``SILVER_POOL_ENABLED`` is runtime-adjustable from the admin console; when an
    ``app`` is supplied we read the live override (inside an app context), else we
    fall back to the ``.env``-derived Config default. The runner backend still
    gates pooling (only the ``silver``/``mock`` backends support it) and is fixed
    at start-up.
    """
    enabled = bool(getattr(config, "SILVER_POOL_ENABLED", True))
    if app is not None:
        try:
            from ..services import runtime_config

            with app.app_context():
                enabled = runtime_config.get_bool("silver_pool_enabled")
        except Exception:  # noqa: BLE001 - defensive: fall back to the static default
            pass
    return enabled and (config.RUNNER_BACKEND or "").strip().lower() in ("silver", "mock")


def get_pool(app, config):
    """Return the process-wide Silver instance pool, initialising it lazily.

    Pre-warm needs only a valid seed model to start Silver early. The seed comes
    from the project model table (current models first); each real task still
    re-opens its own ``sil_path`` before execution, so the seed has no model
    selection semantics.
    """
    from ..runners.silver_pool import build_driver, get_pool as _get_pool

    def _default_sil():
        try:
            with app.app_context():
                from ..models import ProjectModel
                row = (
                    ProjectModel.query
                    .filter(
                        ProjectModel.deprecated_at.is_(None),
                        ProjectModel.sil_path != "",
                    )
                    .order_by(ProjectModel.is_current.desc(), ProjectModel.id.asc())
                    .first()
                )
                path = Path(row.sil_path) if row and row.sil_path else None
        except Exception:  # noqa: BLE001 - prewarm may defer safely
            return None
        return path if path is not None and path.is_file() else None

    driver = build_driver(
        config.RUNNER_BACKEND,
        gui=bool(getattr(config, "SILVER_GUI", False)),
    )
    pool = _get_pool(driver, Path(config.POOL_DIR), _default_sil)
    pool.set_target(_current_pool_target(app))
    if hasattr(pool, "set_max_runs"):
        max_runs = int(getattr(config, "SILVER_MAX_RUNS_PER_INSTANCE", 50) or 0)
        try:
            from ..services import runtime_config

            with app.app_context():
                max_runs = runtime_config.get_int("silver_max_runs_per_instance")
        except Exception:  # noqa: BLE001
            pass
        pool.set_max_runs(max_runs)
    return pool


def _current_pool_target(app) -> int:
    from ..services import license_service

    with app.app_context():
        return 0 if license_service.is_draining() else license_service.get_limit()


def _lease_key(task_id: int, run_count: int) -> str:
    return f"run-dispatch-lease:{int(task_id)}:{int(run_count)}"


class _DispatchLease:
    """Heartbeat proving a worker thread currently holds one attempt's message."""

    def __init__(self, task_id: int, run_count: int) -> None:
        self._key = _lease_key(task_id, run_count)
        self._renewed_at: float | None = None
        self._owner = (socket.gethostname(), os.getpid())

    def renew(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if (not force and self._renewed_at is not None
                and now - self._renewed_at < _DISPATCH_LEASE_RENEW_SECONDS):
            return
        try:
            huey.put(self._key, (time.time(), *self._owner))
            self._renewed_at = now
        except Exception:  # noqa: BLE001 - a missed beat only risks a duplicate
            logger.warning("Could not renew dispatch lease %s", self._key, exc_info=True)

    def release(self) -> None:
        if self._renewed_at is None:
            return
        try:
            huey.delete(self._key)
        except Exception:  # noqa: BLE001 - the lease expires on its own
            logger.warning("Could not release dispatch lease %s", self._key, exc_info=True)
        self._renewed_at = None


def dispatch_lease_is_live(task_id: int, run_count: int, now: float | None = None) -> bool:
    """Whether a worker thread is holding this attempt's dequeued message.

    Read failures propagate: they are not evidence that the attempt is lost.
    """
    lease = huey.get(_lease_key(task_id, run_count), peek=True)
    if lease is None:
        return False
    stamp, host, pid = lease
    if (time.time() if now is None else now) - float(stamp) >= _DISPATCH_LEASE_TTL_SECONDS:
        return False
    # A lease left by a dead worker on this host (crash, kill, restart) does
    # not have to age out: its message is gone with the process.
    if host == socket.gethostname() and int(pid) != os.getpid():
        from ..runners.process_guard import pid_is_running

        return pid_is_running(int(pid))
    return True


def _wait_capacity(app) -> int:
    """How many run attempts may block a consumer thread while waiting.

    One waiter per license is enough to start a run the moment any license
    frees; the cap also leaves at least one thread for non-Silver tasks.
    """
    from ..services import license_service

    workers = max(1, int(getattr(app.config_obj, "HUEY_WORKERS", 16) or 1))
    reserved = max(1, int(getattr(app.config_obj, "HUEY_RESERVED_WORKERS", 1) or 1))
    with app.app_context():
        limit = max(1, license_service.get_limit())
    return max(1, min(limit, workers - limit - reserved))


def _try_enter_wait(app) -> bool:
    global _waiters
    capacity = _wait_capacity(app)
    with _waiters_lock:
        if _waiters >= capacity:
            return False
        _waiters += 1
        return True


def _leave_wait() -> None:
    global _waiters
    with _waiters_lock:
        _waiters = max(0, _waiters - 1)


def _reschedule(task_pk: int, run_count: int, delay: float) -> None:
    from ..extensions import db

    if huey.immediate:
        return
    try:
        run_task.schedule(args=(task_pk, run_count), delay=delay)
    except Exception:  # noqa: BLE001 - recovery republishes a lost attempt
        db.session.rollback()
        logger.exception("Task retry publication failed for pk=%s", task_pk)


def _wake_next_queued_run(app) -> None:
    """Immediately dispatch the oldest waiting queued run when a slot frees.

    Overflow attempts sit on Huey's schedule for ``_OVERFLOW_RETRY_SECONDS`` so
    they do not occupy consumer threads. Waking the head queued attempt on slot
    release eliminates the 30s idle bubble between back-to-back batches.
    """
    if huey.immediate:
        return
    try:
        from ..extensions import db
        from ..models import Task, TaskStatus
        from ..services import license_service, worker_lock

        if worker_lock.ownership_was_lost():
            return
        with app.app_context():
            if license_service.is_draining():
                return
            pending_args = {
                tuple(t.args)
                for t in huey.pending()
                if isinstance(t, run_task.task_class)
            }
            candidates = (
                Task.query.filter_by(
                    status=TaskStatus.QUEUED.value,
                    deleted_at=None,
                    cancel_requested=False,
                )
                .order_by(Task.id.asc())
                .limit(8)
                .all()
            )
            db.session.rollback()
            for candidate in candidates:
                identity = (candidate.id, candidate.run_count)
                if identity in pending_args:
                    return
                if dispatch_lease_is_live(candidate.id, candidate.run_count):
                    continue
                run_task.schedule(args=identity, delay=0)
                return
    except Exception:  # noqa: BLE001 - best-effort wakeup
        logger.debug("Immediate queue wakeup skipped", exc_info=True)


def _claim_run(database, task_pk: int, expected_run_count: int):
    from ..models import Task, TaskStatus
    from ..services import worker_lock

    with worker_lock.ownership_guard() as owned:
        if not owned:
            database.session.rollback()
            return None
        task = (Task.query.filter_by(id=task_pk, run_count=expected_run_count,
                                     status=TaskStatus.QUEUED.value, deleted_at=None,
                                     cancel_requested=False)
                .populate_existing().with_for_update().first())
        if task is None:
            database.session.rollback()
            return None
        task.status = TaskStatus.RUNNING.value
        task.started_at = _utcnow()
        task.message = "Running on Silver."
        database.session.commit()
        return task


@huey.task()
def run_task(task_pk: int, expected_run_count: int | None = None) -> None:
    # Claim the dequeued message before anything slow (app/DB setup), so that
    # recovery never sees it as neither queued nor held.
    lease = _DispatchLease(task_pk, expected_run_count or 1)
    lease.renew(force=True)
    try:
        app = _get_app()
        config = app.config_obj
        if _pooling_enabled(config, app):
            _run_task_pooled(app, config, task_pk, expected_run_count)
        else:
            _run_task_dedicated(app, config, task_pk, expected_run_count)
    finally:
        lease.release()


def _has_pending_outcome(task_pk, run_count):
    from ..extensions import db
    from ..models import RunEvidence
    record = db.session.get(RunEvidence, (task_pk, run_count))
    return record is not None and bool(record.outcome_sha256) and not record.finalised


def _run_task_pooled(app, config, task_pk: int, expected_run_count=None) -> None:
    """Execute a task on a pre-warmed, reusable pooled Silver instance."""
    from ..extensions import db
    from ..models import Task, TaskStatus

    with app.app_context():
        task = db.session.get(Task, task_pk)
        if task is None:
            logger.error("Task pk=%s vanished before execution", task_pk)
            return
        if TaskStatus(task.status) != TaskStatus.QUEUED:
            logger.info("Task %s no longer queued (%s); skipping",
                        task.task_key, task.status)
            return
        if expected_run_count is None:
            expected_run_count = 1
        if task.deleted_at is not None or task.run_count != expected_run_count:
            return
        from ..runners import run_layout
        sil_ref = Path(task.sil_relpath)
        # Model path is normally absolute (admin registry); the legacy in-bundle
        # flow resolves it against the enqueue-time staging scripts.
        staged = run_layout.staging_dir(task.workspace, task.test_id) / task.test_id
        sil_path = sil_ref if sil_ref.is_absolute() else (staged / sil_ref).resolve()
        task_clean_room = bool(getattr(task, "clean_room", False))

    pool = get_pool(app, config)
    lease = _DispatchLease(task_pk, expected_run_count)
    lease.renew(force=True)
    try:
        _run_pooled_attempt(
            app, pool, task_pk, expected_run_count, sil_path, lease,
            task_clean_room=task_clean_room,
        )
    finally:
        lease.release()


def _run_pooled_attempt(
    app,
    pool,
    task_pk,
    expected_run_count,
    sil_path,
    lease,
    *,
    task_clean_room: bool = False,
) -> None:
    from ..extensions import db
    from ..models import Task, TaskStatus
    from ..runners import test_runner
    from ..services import event_service, license_service, worker_lock

    # --- Phase 1: borrow a pooled instance, cancellable while queued. ---
    def _should_cancel() -> bool:
        if worker_lock.ownership_was_lost():
            return True
        lease.renew()
        with app.app_context():
            db.session.expire_all()
            t = db.session.get(Task, task_pk)
            return (license_service.is_draining()
                    or t is None or t.cancel_requested or t.deleted_at is not None
                    or t.status != TaskStatus.QUEUED.value or t.run_count != expected_run_count)

    waiting = _try_enter_wait(app)
    clean_room = bool(task_clean_room or getattr(app.config_obj, "SILVER_CLEAN_ROOM", False))
    if not clean_room:
        try:
            from ..services import runtime_config

            with app.app_context():
                clean_room = runtime_config.get_bool("silver_clean_room")
        except Exception:  # noqa: BLE001
            pass
    acquire_kw = {"clean_room": True} if clean_room else {}
    try:
        instance = pool.acquire(sil_path, should_cancel=_should_cancel,
                                poll=_LICENSE_POLL_SECONDS, blocking=waiting,
                                **acquire_kw)
    finally:
        if waiting:
            _leave_wait()
    if instance is None:
        with app.app_context():
            task = db.session.get(Task, task_pk)
            if (task is not None and task.run_count == expected_run_count
                    and task.status == TaskStatus.QUEUED.value and task.cancel_requested):
                _mark_cancelled(db, task)
            elif not waiting and not _should_cancel():
                # No free instance and no waiter slot: retry later rather than
                # occupy a consumer thread.
                _reschedule(task_pk, expected_run_count, _OVERFLOW_RETRY_SECONDS)
        return

    # --- Phase 2: run, always returning the instance to the pool. ---
    with app.app_context():
        acquired = False
        claimed = False
        try:
            acquired = license_service.try_acquire()
            if not acquired:
                if not _should_cancel():
                    _reschedule(task_pk, expected_run_count, _LICENSE_POLL_SECONDS)
                return
            task = _claim_run(db, task_pk, expected_run_count)
            if task is None:
                return
            claimed = True
            event_service.emit_status(task, "running", "Running on Silver.")

            test_runner.execute(app, app.config_obj, task, pool=pool, instance=instance)
        except Exception as exc:  # noqa: BLE001
            logger.exception("run_task failed for pk=%s", task_pk)
            db.session.rollback()
            with worker_lock.ownership_guard() as owned:
                if owned:
                    task = db.session.get(Task, task_pk)
                    if (claimed and task is not None and task.run_count == expected_run_count
                            and not TaskStatus(task.status).is_final and not _has_pending_outcome(task_pk, expected_run_count)):
                        task.status = TaskStatus.FAILED.value
                        task.message = f"Internal error: {exc}"
                        task.finished_at = _utcnow()
                        db.session.commit()
        finally:
            try:
                if acquired:
                    license_service.release()
            finally:
                pool.release(instance)
            if claimed:
                _wake_next_queued_run(app)


def _run_task_dedicated(app, config, task_pk: int, expected_run_count=None) -> None:
    """Classic path: launch a dedicated Silver instance per task."""
    from ..extensions import db
    from ..models import Task, TaskStatus

    with app.app_context():
        task = db.session.get(Task, task_pk)
        if task is None:
            logger.error("Task pk=%s vanished before execution", task_pk)
            return
        if TaskStatus(task.status) != TaskStatus.QUEUED:
            logger.info("Task %s no longer queued (%s); skipping", task.task_key, task.status)
            return
        if expected_run_count is None:
            expected_run_count = 1
        if task.deleted_at is not None or task.run_count != expected_run_count:
            return

        lease = _DispatchLease(task_pk, expected_run_count)
        lease.renew(force=True)
        try:
            if not _wait_for_dedicated_license(app, db, task_pk, expected_run_count, lease):
                return
            _run_dedicated_attempt(app, db, task_pk, expected_run_count)
        finally:
            lease.release()


def _wait_for_dedicated_license(app, db, task_pk, expected_run_count, lease) -> bool:
    """Phase 1 of the classic path: take a license slot, cancellable while queued.

    Returns ``True`` with a license held, or ``False`` when the attempt must not
    run now (gone, cancelled, draining, or rescheduled because the worker
    already has enough waiting threads).
    """
    from ..models import Task, TaskStatus
    from ..services import license_service, worker_lock

    waiting = False
    try:
        while True:
            if worker_lock.ownership_was_lost():
                return False
            lease.renew()
            db.session.expire_all()
            task = db.session.get(Task, task_pk)
            if task is None:
                return False
            if (task.deleted_at is not None or task.run_count != expected_run_count
                    or task.status != TaskStatus.QUEUED.value):
                return False
            if task.cancel_requested:
                _mark_cancelled(db, task)
                return False
            if license_service.is_draining():
                return False
            if license_service.try_acquire():
                return True
            if worker_lock.ownership_was_lost():
                return False
            if not waiting:
                waiting = _try_enter_wait(app)
                if not waiting:
                    _reschedule(task_pk, expected_run_count, _OVERFLOW_RETRY_SECONDS)
                    return False
            time.sleep(_LICENSE_POLL_SECONDS)
    finally:
        if waiting:
            _leave_wait()


def _run_dedicated_attempt(app, db, task_pk, expected_run_count) -> None:
    """Phase 2 of the classic path: run, always releasing the license slot."""
    from ..models import Task, TaskStatus
    from ..runners import test_runner
    from ..services import event_service, license_service, worker_lock

    # Reserve a bounded, reused run-folder slot so the classic path also
    # labels its directory ``inst_<n>`` (recycled on release) instead of a
    # unique ``inst_dedicated_<task_id>`` per task that piles up on disk.
    from ..runners.slots import dedicated_allocator
    slot = dedicated_allocator().acquire()
    claimed = False
    try:
        task = _claim_run(db, task_pk, expected_run_count)
        if task is None:
            return
        claimed = True
        event_service.emit_status(task, "running", "Running on Silver.")

        test_runner.execute(app, app.config_obj, task, dedicated_slot=slot)
    except Exception as exc:  # noqa: BLE001
        logger.exception("run_task failed for pk=%s", task_pk)
        db.session.rollback()
        with worker_lock.ownership_guard() as owned:
            if owned:
                task = db.session.get(Task, task_pk)
                if (claimed and task is not None and task.run_count == expected_run_count
                        and not TaskStatus(task.status).is_final and not _has_pending_outcome(task_pk, expected_run_count)):
                    task.status = TaskStatus.FAILED.value
                    task.message = f"Internal error: {exc}"
                    task.finished_at = _utcnow()
                    db.session.commit()
    finally:
        dedicated_allocator().release(slot)
        license_service.release()
        if claimed:
            _wake_next_queued_run(app)


def publish_ai_generation(draft_pk: int) -> None:
    from ..services.ai import jobs

    jobs.publish_once(draft_pk, run_ai_generation)


@aux_huey.task()
def run_ai_generation(draft_pk: int, attempt: str | None = None) -> None:
    """Consume a fenced generation attempt without taking a Silver license."""
    app = _get_app()
    with app.app_context():
        import json

        from ..extensions import db
        from ..models import AiDraft
        from ..services.ai import scenarios as ai_scenarios
        from ..services.ai import jobs as ai_jobs

        draft = db.session.get(AiDraft, draft_pk)
        if draft is None or draft.status != AiDraft.STATUS_RUNNING:
            return

        if attempt is None:
            attempt = (ai_jobs.metadata(draft).get("job") or {}).get("attempt")
        if attempt is None:
            attempt = ai_jobs.prepare(draft)
            db.session.commit()
        job = ai_jobs.metadata(draft).get("job") or {}
        if job.get("attempt") != attempt or job.get("state") != "queued":
            return
        if not ai_jobs.acquire_slot():
            if not (aux_huey.immediate and huey.immediate):
                run_ai_generation.schedule(args=(draft_pk, attempt), delay=2)
            return
        checkpoint_token = None
        try:
            if not ai_jobs.claim(draft_pk, attempt):
                return
            draft = db.session.get(AiDraft, draft_pk)
            payload = json.loads(draft.input_json) if draft.input_json else {}
            scenario = draft.scenario
            checkpoint_token = ai_jobs.install_checkpoint(lambda: ai_jobs.touch(draft_pk, attempt))
            result = ai_scenarios.run_scenario(
                scenario, payload, on_event=lambda event: ai_jobs.touch(draft_pk, attempt, event))
            ai_jobs.checkpoint()
            ai_jobs.finish(draft_pk, attempt, output=result.output,
                           result_meta={"model": result.model, "rounds": result.rounds,
                                        "usage": result.usage, "log": result.log})
        except ai_jobs.AttemptStopped:
            db.session.rollback()
        except Exception as exc:
            logger.exception("AI generation failed for draft=%s", draft_pk)
            db.session.rollback()
            ai_jobs.finish(draft_pk, attempt, error=str(exc))
        finally:
            if checkpoint_token is not None:
                ai_jobs.reset_checkpoint(checkpoint_token)
            ai_jobs.release_slot()


run_ai_generation_task = run_ai_generation


@huey.periodic_task(crontab(minute="*"))
def recover_ai_generation_job() -> None:
    app = _get_app()
    with app.app_context():
        from ..services.ai import jobs
        jobs.recover(publish_ai_generation)


def recover_run_attempts(*, startup=False) -> dict:
    """Reconcile sealed outcomes and publish only pinned approved queued attempts."""
    from ..extensions import db
    from ..models import Task, TaskStatus
    from ..services.run_evidence_service import recover_queued_attempts
    from ..services.run_finalisation_service import finalise_attempt
    from ..services.run_recovery_service import recover_interrupted_attempts

    if not isinstance(startup, bool):
        raise ValueError("Recovery startup must be a boolean")
    pages = 1
    if startup:
        interrupted_count = Task.query.filter_by(status=TaskStatus.RUNNING.value, deleted_at=None).count()
        pages = max(1, (interrupted_count + 99) // 100)
        db.session.rollback()
    result = {"recovered": [], "skipped": [], "errors": []}
    for _page in range(pages):
        recovered = recover_interrupted_attempts(finalise_attempt, startup=startup)
        for key in result:
            result[key].extend(recovered[key])

    # An attempt is already published when its message is waiting in the
    # queue, sits on the schedule (license / overflow retries), or is held by a
    # worker thread (dispatch lease). Only the rest are re-published.
    def snapshot():
        return {tuple(task.args) for task in (*huey.pending(), *huey.scheduled())
                if isinstance(task, run_task.task_class)}

    published = snapshot()

    def is_published(task_id, run_count):
        identity = (task_id, run_count)
        if identity in published or dispatch_lease_is_live(task_id, run_count):
            return True
        # A held message is rescheduled *before* its lease is released, so a
        # queue read taken after the lease miss sees any hand-off the earlier
        # snapshot missed.
        published.update(snapshot())
        return identity in published

    def enqueue(task_id, run_count):
        message = run_task.s(task_id, run_count)
        huey.storage.enqueue(huey.serialize_task(message), message.priority)

    queued = recover_queued_attempts(enqueue, is_pending=is_published)
    for key in result:
        result[key].extend(queued[key])
    return result


@huey.periodic_task(crontab(minute="*"))
def recover_run_attempts_job() -> None:
    app = _get_app()
    with app.app_context():
        result = recover_run_attempts()
        if result["errors"]:
            logger.warning("Run publication recovery failed: %s", result["errors"])


@huey.periodic_task(crontab(hour="3", minute="0"))
def prune_task_events_job() -> None:
    """Daily off-peak sweep that bounds ``TaskEvent`` growth.

    Runs on the Huey consumer's periodic scheduler (03:00 local). The retention
    count is read live from ``runtime_config`` so an admin can retune it without a
    restart; only terminal tasks are trimmed so a live run's stream is untouched.
    """
    app = _get_app()
    from ..extensions import db
    from ..services import event_service, runtime_config

    with app.app_context():
        try:
            keep_last = runtime_config.get_int("task_event_retention")
        except Exception:  # noqa: BLE001 - fall back to the static default
            keep_last = int(getattr(app.config_obj, "TASK_EVENT_RETENTION", 5000))
        try:
            summary = event_service.prune_all_task_events(
                keep_last=keep_last, only_final=True)
        except Exception:  # noqa: BLE001 - maintenance must never crash the worker
            db.session.rollback()
            logger.exception("Task-event prune sweep failed")
            return
    logger.info(
        "Task-event prune sweep: trimmed %s task(s), deleted %s row(s) "
        "(keep_last=%s)", summary["tasks"], summary["deleted"], keep_last)


def _mark_cancelled(db, task) -> None:
    from ..models import TaskStatus
    from ..services import worker_lock

    with worker_lock.ownership_guard() as owned:
        if not owned:
            db.session.rollback()
            return
        if not TaskStatus(task.status).is_final:
            task.status = TaskStatus.CANCELLED.value
            task.message = "Cancelled by user."
            task.finished_at = _utcnow()
            db.session.commit()


# Registers the unit-test pipeline tasks with the same Huey instance so the
# worker (which imports only this module) consumes them as well.
from . import ut_tasks  # noqa: E402,F401

from . import model_upload_tasks  # noqa: E402,F401
