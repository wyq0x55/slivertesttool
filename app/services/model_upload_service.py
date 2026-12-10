"""Durable bundle handoff: staged originals -> isolated build -> atomic publication."""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from flask import current_app

from ..extensions import db
from ..models import ModelUploadJob
from ..models.lanmatrix import _utcnow
from ..runners.build_diagnostics import build_report
from . import license_service, project_model_service as models, worker_lock
from .lanmatrix import audit

log = logging.getLogger(__name__)
ACTIVE = ("queued", "running")
MAX_ACTIVE = 16  # per project; MAX_CONTENT_LENGTH also bounds each request
MAX_ATTEMPTS = 3
# Werkzeug's 16 KiB FileStorage.save default is for general-purpose forms.
# Bound the staging copy working set per request without buffering a whole PDB.
_COPY_BUFFER_BYTES = 1024 * 1024
_KEY = re.compile(r"[a-f0-9]{32}")
_local_lock = threading.Lock()
_local_jobs = set()


class UploadConflict(models.ModelError):
    pass


class LostClaim(Exception):
    pass


def _stage_root(cfg):
    return Path(cfg.UPLOAD_DIR) / "model-upload-staging"


def _input_dir(cfg, key):
    if not _KEY.fullmatch(key):
        raise ValueError("invalid upload storage key")
    return _stage_root(cfg) / key


def _work_dir(root, key, attempt):
    if not _KEY.fullmatch(key) or not 1 <= int(attempt) <= MAX_ATTEMPTS:
        raise ValueError("invalid build directory identity")
    return root / f"upload-{key}-{int(attempt)}"


def _remove_dir(path):
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("Could not clean up model upload directory %s", path, exc_info=True)
        return False
    return True


def _clean_terminal(cfg, root, key, attempt, *, ready):
    # A dead worker may have left an older epoch's output locked on Windows.
    # Keep the staging marker until *all* such directories have been removed,
    # so maintenance can retry cleanup without ever deleting a published model.
    for epoch in range(1, attempt + (0 if ready else 1)):
        if not _remove_dir(_work_dir(root, key, epoch)):
            return
    _remove_dir(_input_dir(cfg, key))


def _admit(project_id, name, version):
    query = ModelUploadJob.query.filter_by(project_id=project_id).filter(
        ModelUploadJob.status.in_(ACTIVE))
    if query.filter_by(name=name, version=version).first():
        raise UploadConflict("相同名称和版本的模型正在处理，请查看上传任务。")
    if query.count() >= MAX_ACTIVE:
        raise UploadConflict("本项目待处理的模型过多，请等待已有任务完成。")
    models._validate_identity(project_id, name, version)


def submit_upload(project_id, name, version, version_note, actor, dll, sbs, pdb, extra, sil):
    cfg = current_app.config_obj
    if len(extra) > 32:
        raise models.ModelError("每次最多上传 32 个附加文件。")
    version = models.normalise_version(version)
    name, manifest, parts = models.bundle_inputs(name, dll, sbs, pdb, extra, sil)
    note = (version_note or "").strip()
    if len(note) > 4000 or len(version) > 64 or "\0" in note:
        raise models.ModelError("版本或版本说明过长，或包含无效字符。")
    _admit(project_id, name, version)
    db.session.rollback()  # do not hold a transaction across file I/O
    key = uuid.uuid4().hex
    staged = _input_dir(cfg, key)
    committing = False
    try:
        staged.mkdir(parents=True)
        for part, filename in parts:
            with (staged / filename).open("xb") as stream:
                part.save(stream, buffer_size=_COPY_BUFFER_BYTES)
                if not stream.tell():
                    raise models.ModelError(f"文件为空：{filename}")
                stream.flush()
                os.fsync(stream.fileno())
        # Recheck identity and per-project bounds after the slow copy. All parts
        # are closed and durable before this transaction makes the job visible.
        models.lock_project(project_id)
        _admit(project_id, name, version)
        job = ModelUploadJob(project_id=project_id, created_by=actor, name=name,
                             version=version, version_note=note, input_key=key,
                             manifest=manifest, status="queued", stage="queued")
        db.session.add(job)
        db.session.flush()
        receipt = job.public()
        audit.record("model.upload.queued", object_type="model_upload_job", object_id=job.id,
                     actor_id=actor, project_id=project_id,
                     new_value={"upload_job_id": job.id, "name": name, "version": version})
        committing = True
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        # A disconnect during COMMIT may have committed. Never destroy accepted
        # inputs on an ambiguous outcome: maintenance reaps only unreferenced dirs.
        if not committing:
            _remove_dir(staged)
        if isinstance(exc, OSError):
            raise models.ModelError("无法保存上传文件，请检查服务器磁盘空间和写入权限。") from exc
        raise
    return receipt


def list_jobs(project_id):
    q = ModelUploadJob.query.filter_by(project_id=project_id)
    active = q.filter(ModelUploadJob.status.in_(ACTIVE)).order_by(ModelUploadJob.id.desc())
    recent = q.filter(~ModelUploadJob.status.in_(ACTIVE)).order_by(ModelUploadJob.id.desc()).limit(20)
    return [j.public() for j in [*active.all(), *recent.all()]]


@contextmanager
def _exclusive(job_id):
    """Prevent local redeliveries/reconciliation racing a live worker thread."""
    with _local_lock:
        entered = job_id not in _local_jobs
        if entered:
            _local_jobs.add(job_id)
    try:
        yield entered
    finally:
        if entered:
            with _local_lock:
                _local_jobs.discard(job_id)


@contextmanager
def _capacity(needs_silver):
    if not needs_silver:
        yield not license_service.is_draining() and not worker_lock.ownership_was_lost()
        return
    if not license_service.try_acquire():
        yield False
        return
    try:
        from ..jobqueue.tasks import get_pool
        app = current_app._get_current_object()
        pool = get_pool(app, app.config_obj)
        with pool.dedicated_capacity(license_service.get_limit()) as available:
            yield available and not worker_lock.ownership_was_lost()
    finally:
        db.session.rollback()
        license_service.release()


def _lock_job(job_id, status, attempt=None):
    q = ModelUploadJob.query.filter_by(id=job_id, status=status)
    if attempt is not None:
        q = q.filter_by(attempts=attempt)
    return q.populate_existing().with_for_update().first()


def _claim(job_id):
    with worker_lock.ownership_guard() as owned:
        job = _lock_job(job_id, "queued") if owned else None
        if not job or license_service.is_draining():
            db.session.rollback()
            return None
        job.attempts += 1
        job.status, job.stage, job.started_at = "running", "bundle_store", _utcnow()
        data = dict(job_id=job.id, project_id=job.project_id, name=job.name,
                    version=job.version, version_note=job.version_note, actor=job.created_by,
                    manifest=job.manifest, key=job.input_key, attempt=job.attempts,
                    root=models._models_root(current_app.config_obj, job.project_id))
        db.session.commit()
        return data


def _stage(job_id, attempt, stage):
    with worker_lock.ownership_guard() as owned:
        job = _lock_job(job_id, "running", attempt) if owned else None
        if job is None:
            db.session.rollback()
            raise LostClaim
        job.stage = stage
        db.session.commit()


# These are fixed product explanations, not parser messages or Silver's stderr,
# which can include local paths, stdout, or user-supplied script contents.
_FAILURES = {
    "bundle_store": ("无法读取或保存本次上传的文件。", "请检查磁盘空间和工作进程的文件读写权限。"),
    "bundle_dependencies": ("模型的依赖文件缺失或不匹配。", "请核对 SBS 引用的子模块以及对应的 DLL、PDB。"),
    "bundle_bind": ("上传的 .sil 配置无法绑定到这组文件。", "请检查 .sil 的 XML 格式、模块和附件。"),
    "bundle_generate": ("无法生成可用的 .sil 模型。", "请核对 DLL、PDB、SBS 来自同一次构建，并检查 Silver 日志。"),
    "silver_launch": ("Silver 未能启动模型生成会话。", "请检查工作进程的 Silver 安装、许可和服务账号。"),
    "silver_add_module": ("Silver 无法加载上传的模型模块。", "请核对模块位数、依赖文件和调试符号。"),
    "silver_configure": ("Silver 无法配置模型。", "请核对模型模块及 Silver 版本。"),
    "silver_save": ("Silver 无法保存生成的 .sil。", "请检查磁盘空间和模型目录写入权限。"),
    "bundle_publish": ("模型未能登记，现有可用模型未被替换。", "请检查是否已登记相同名称和版本。"),
    "worker_interrupted": ("后台处理反复中断，已停止自动重试。", "请检查工作进程状态，再重新上传。"),
}


def _fail_locked(job, stage, cause=None):
    message, hint = _FAILURES[stage]
    # List and audit summaries remain compact and server-authored. The bounded
    # evidence is persisted with the receipt, not copied into project audit.
    if isinstance(cause, models.ModelBuildError) and stage.startswith("silver_"):
        if cause.detail == "timeout":
            message, hint = "Silver 在此阶段超时。", "请管理员按任务编号检查工作进程的 Silver 日志。"
        elif "SILVER_HOME environment variable is not set" in cause.detail:
            message, hint = "工作进程未配置 Silver 安装路径。", "请管理员检查工作进程的 SILVER_HOME 并重启服务。"
        elif "ConnectionClosedError" in cause.detail:
            message = "Silver 在此阶段意外断开连接。"
    elif isinstance(cause, PermissionError):
        message = "工作进程没有读写模型文件的权限。"
    job.status, job.stage, job.finished_at = "failed", stage, _utcnow()
    summary = {"stage": stage, "message": message, "hint": hint}
    job.error = {**summary, "error_diagnostics": build_report(stage, cause)}
    audit.record("model.upload.failed", project_id=job.project_id, actor_id=job.created_by,
                 object_type="model_upload_job", object_id=job.id, result="failure",
                 new_value={"upload_job_id": job.id, "name": job.name, "version": job.version,
                            "files": job.public()["files"], **summary}, error_summary=message)


def _finish_failure(data, stage, cause):
    with worker_lock.ownership_guard() as owned:
        job = _lock_job(data["job_id"], "running", data["attempt"]) if owned else None
        if job is None:
            db.session.rollback()
            return False
        _fail_locked(job, stage, cause)
        db.session.commit()
        return True


def _build(data):
    cfg = current_app.config_obj
    job_id, attempt, key = data["job_id"], data["attempt"], data["key"]
    target = _work_dir(data["root"], key, attempt)
    inputs = _input_dir(cfg, key)
    stage = "bundle_store"

    def set_stage(value):
        nonlocal stage
        _stage(job_id, attempt, value)
        stage = value

    try:
        # Never mutate source bytes. Each execution epoch has a fresh workspace,
        # so a stale/dead builder cannot overwrite a newer .sil or ready model.
        shutil.copytree(inputs, target)
        sil = models.build_saved_bundle(target, cfg, data["name"], data["version"],
                                        data["manifest"], on_stage=set_stage)
        stage = "bundle_publish"
        with worker_lock.ownership_guard() as owned:
            if not owned:
                raise LostClaim
            models.lock_project(data["project_id"])
            job = _lock_job(job_id, "running", attempt)
            if job is None:
                raise LostClaim
            row = models.register_bundle(job.project_id, job.name, job.version, job.version_note,
                                         job.created_by, target, sil)
            job.status, job.stage = "succeeded", "completed"
            job.model_id, job.finished_at = row.id, _utcnow()
            audit.record("model.upload.succeeded", object_type="project_model", object_id=row.id,
                         project_id=job.project_id, actor_id=job.created_by,
                         new_value={"upload_job_id": job.id, "model_id": row.id})
            db.session.commit()  # model, current marker and receipt travel together
    except LostClaim:
        db.session.rollback()
        return
    except Exception as exc:
        db.session.rollback()
        reported = getattr(exc, "stage", stage)
        cause_stage = reported if reported in _FAILURES else stage
        log.warning("Model upload %s failed at %s (attempt %s, %s)",
                    job_id, cause_stage, attempt, type(exc).__name__)
        if _finish_failure(data, cause_stage, exc):
            _clean_terminal(cfg, data["root"], key, attempt, ready=False)
        return
    _clean_terminal(cfg, data["root"], key, attempt, ready=True)


def process_upload(job_id):
    """Consume one durable job in a worker app context, idempotent on redelivery."""
    with _exclusive(job_id) as entered:
        if not entered:
            return
        job = db.session.get(ModelUploadJob, job_id)
        if job is None or job.status != "queued":
            db.session.rollback()
            return
        needs_silver = (current_app.config_obj.RUNNER_BACKEND == "silver"
                        and not job.manifest.get("sil"))
        db.session.rollback()
        with _capacity(needs_silver) as available:
            if available:
                data = _claim(job_id)
                if data is not None:
                    _build(data)


def recover_interrupted():
    """Only the owning Silver worker calls this, on takeover or during maintenance."""
    ids = [pk for pk, in db.session.query(ModelUploadJob.id).filter_by(status="running").all()]
    db.session.rollback()
    for pk in ids:
        with _exclusive(pk) as entered:
            if not entered:
                continue
            with worker_lock.ownership_guard() as owned:
                job = _lock_job(pk, "running") if owned else None
                if job is None:
                    db.session.rollback()
                    continue
                root = models._models_root(current_app.config_obj, job.project_id)
                key, attempt = job.input_key, job.attempts
                failed = attempt >= MAX_ATTEMPTS
                if failed:
                    _fail_locked(job, "worker_interrupted")
                else:
                    job.status, job.stage, job.started_at = "queued", "queued", None
                db.session.commit()
            if failed:
                _clean_terminal(current_app.config_obj, root, key, attempt, ready=False)
            elif attempt:
                _remove_dir(_work_dir(root, key, attempt))


def reap_staged_files():
    """Reap abandoned/pre-COMMIT copies without touching any active transfer/job."""
    cfg = current_app.config_obj
    directory = _stage_root(cfg)
    if not directory.exists():
        return
    cutoff = time.time() - 48 * 3600
    for entry in directory.iterdir():
        try:
            if (not _KEY.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir()
                    or entry.stat().st_mtime >= cutoff):
                continue
        except FileNotFoundError:  # live worker just finished cleanup
            continue
        job = ModelUploadJob.query.filter_by(input_key=entry.name).first()
        if job is None:
            _remove_dir(entry)
        elif job.status not in ACTIVE:
            root = models._models_root(cfg, job.project_id)
            _clean_terminal(cfg, root, job.input_key, job.attempts, ready=job.status == "succeeded")
