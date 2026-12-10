"""LAN Matrix route ownership: models."""

from __future__ import annotations

import csv
import datetime as _dt
import io
import secrets
import zipfile
from pathlib import Path

from flask import (
    Blueprint, Response, current_app, g, request, send_file, session,
    stream_with_context,
)

from ...extensions import db
from ...models import (
    DataJob, FieldDefinition, LMUser, ModelUploadJob, Project, ProjectMember, Task, TaskStatus,
)
from ...services import (
    event_service, license_service, model_upload_board, model_upload_service, project_model_service,
    report_service, task_service, upload_service,
)
from ...services.upload_service import UploadError
from ...services.lanmatrix import (
    audit, dbadmin, excel_service, fields, permissions, sbs_service, service,
    settings, trash_service,
)
from ...services.lanmatrix.permissions import PermissionDenied
from ...services.lanmatrix.service import ServiceError, VersionConflict
from ._base import (
    ok, err, arg_int, arg_json, arg_str, arg_date,
    current_user, login_required, system_admin_required,
    register_common, _project_and_role, _client_ip,
    _LOCK_THRESHOLD, _LOCK_MINUTES,
)



from .projects_items import bp


@bp.get("/projects/<int:project_id>/models")
@login_required
def list_project_models(project_id):
    _, role = _project_and_role(project_id, "project.view")
    can_manage = permissions.can("model.manage", role,
                                 is_system_admin=g.user.is_system_admin)
    data = {"models": project_model_service.list_models(project_id, include_path=can_manage),
            "can_manage": can_manage}
    if can_manage and request.args.get("include_upload_failures") == "1":
        data["upload_failures"] = project_model_service.recent_bundle_failures(project_id)
    return ok(data)

@bp.post("/projects/<int:project_id>/models")
@login_required
def add_project_model(project_id):
    _project_and_role(project_id, "model.manage")
    body = request.get_json(silent=True) or {}
    try:
        entry = project_model_service.add_path_model(
            project_id, body.get("name", ""), body.get("path", ""),
            created_by=g.user.id,
            version=body.get("version"), version_note=body.get("version_note"))
    except project_model_service.ModelError as exc:
        return err("VALIDATION_ERROR", str(exc), status=400)
    return ok({"model": entry,
               "models": project_model_service.list_models(
                   project_id, include_path=True)}, status=201)

@bp.post("/projects/<int:project_id>/models/upload")
@login_required
def upload_project_model(project_id):
    _project_and_role(project_id, "model.manage")
    submitted_at = _dt.datetime.now(_dt.timezone.utc)
    dll = request.files.get("dll")
    sbs = request.files.get("sbs")
    pdb = request.files.get("pdb")
    if dll is None or sbs is None or pdb is None:
        return err("VALIDATION_ERROR", "请同时上传 dll、sbs 与 pdb 文件", status=400)
    name = request.form.get("name", "")
    version = request.form.get("version", "")
    extra = request.files.getlist("extra")
    sil = request.files.get("sil")
    try:
        entry = project_model_service.add_bundle_model(
            project_id, name, dll, sbs, current_app.config_obj,
            pdb=pdb, extra=extra, created_by=g.user.id, version=version,
            version_note=request.form.get("version_note"), sil=sil, submitted_at=submitted_at)
    except project_model_service.ModelError as exc:
        failure = project_model_service.record_bundle_failure(
            project_id, g.user.id, name, version,
            [file.filename for file in (dll, sbs, pdb, sil, *extra) if file is not None],
            exc, submitted_at=submitted_at)
        return err("VALIDATION_ERROR", str(exc), details={"upload_failure": failure}, status=400)
    return ok({"model": entry,
               "models": project_model_service.list_models(
                   project_id, include_path=True)}, status=201)

@bp.post("/projects/<int:project_id>/models/upload-jobs")
@login_required
def create_model_upload_job(project_id):
    _project_and_role(project_id, "model.manage")
    submitted_at = _dt.datetime.now(_dt.timezone.utc)
    # Parsing multipart consumes the browser body. A 202 is intentionally not
    # returned until all parts and the job itself are durably stored.
    try:
        job = model_upload_service.submit_upload(
            project_id, request.form.get("name"), request.form.get("version"),
            request.form.get("version_note"), g.user.id,
            request.files.get("dll"), request.files.get("sbs"), request.files.get("pdb"),
            request.files.getlist("extra"), request.files.get("sil"))
    except model_upload_service.UploadConflict as exc:
        return err("MODEL_UPLOAD_CONFLICT", str(exc), status=409)
    except project_model_service.ModelError as exc:
        # This request reached the server but was rejected before acceptance.
        # Keep it in the existing validation-failure history; requests whose
        # multipart bodies never arrived are not fabricated as jobs.
        failure = project_model_service.record_bundle_failure(
            project_id, g.user.id, request.form.get("name", ""), request.form.get("version", ""),
            [part.filename for _, part in request.files.items(multi=True)], exc, submitted_at=submitted_at)
        return err("VALIDATION_ERROR", str(exc), details={"upload_failure": failure}, status=400)
    from ...jobqueue.model_upload_tasks import publish_upload
    publish_upload(job["id"])
    response, status = ok({"upload_job": job}, status=202)
    response.headers["Location"] = f"{request.path}/{job['id']}"
    return response, status


@bp.get("/projects/<int:project_id>/models/upload-jobs")
@login_required
def list_model_upload_jobs(project_id):
    _project_and_role(project_id, "model.manage")
    if request.args.get("view") == "board":
        response, status = ok(model_upload_board.snapshot(project_id))
        response.headers["Cache-Control"] = "no-store"
        return response, status
    return ok({"upload_jobs": model_upload_service.list_jobs(project_id)})


@bp.get("/projects/<int:project_id>/models/upload-jobs/<int:job_id>")
@login_required
def get_model_upload_job(project_id, job_id):
    _project_and_role(project_id, "model.manage")
    job = ModelUploadJob.query.filter_by(id=job_id, project_id=project_id).first()
    if job is None:
        return err("NOT_FOUND", "未找到该项目的模型上传任务。", status=404)
    response, status = ok({"upload_job": job.public(include_diagnostics=True)})
    response.headers["Cache-Control"] = "no-store"
    return response, status


@bp.post("/projects/<int:project_id>/models/current")
@login_required
def set_current_project_model(project_id):
    _project_and_role(project_id, "model.manage")
    body = request.get_json(silent=True) or {}
    try:
        models = project_model_service.set_current(
            project_id, (body.get("name") or "").strip(),
            model_id=body.get("model_id"))
    except project_model_service.ModelError as exc:
        return err("VALIDATION_ERROR", str(exc), status=400)
    return ok({"models": models})

@bp.patch("/projects/<int:project_id>/models/version")
@login_required
def update_project_model_version(project_id):
    """Relabel a registered model (version + release note).

    Separate from model creation on purpose: a version label is usually decided
    *after* the model has been uploaded and smoke-tested, and re-labelling
    changes how future test evidence is grouped, so it is an audited operation
    of its own rather than a silent field edit.
    """
    _project_and_role(project_id, "model.manage")
    body = request.get_json(silent=True) or {}
    try:
        entry = project_model_service.update_version(
            project_id, (body.get("name") or "").strip(),
            body.get("version"), body.get("version_note"),
            updated_by=g.user.id, model_id=body.get("model_id"))
    except project_model_service.ModelError as exc:
        return err("VALIDATION_ERROR", str(exc), status=400)
    return ok({"model": entry,
               "models": project_model_service.list_models(
                   project_id, include_path=True)})

@bp.post("/projects/<int:project_id>/models/deprecate")
@login_required
def deprecate_project_model(project_id):
    """Hide a superseded model from the pickers without deleting its history."""
    _project_and_role(project_id, "model.manage")
    body = request.get_json(silent=True) or {}
    try:
        entry = project_model_service.set_deprecated(
            project_id, (body.get("name") or "").strip(),
            bool(body.get("deprecated", True)),
            model_id=body.get("model_id"))
    except project_model_service.ModelError as exc:
        return err("VALIDATION_ERROR", str(exc), status=400)
    return ok({"model": entry,
               "models": project_model_service.list_models(
                   project_id, include_path=True)})

@bp.delete("/projects/<int:project_id>/models")
@login_required
def remove_project_model(project_id):
    _project_and_role(project_id, "model.manage")
    body = request.get_json(silent=True) or {}
    try:
        removed = project_model_service.remove_model(
            project_id, (body.get("name") or "").strip(),
            model_id=body.get("model_id"))
    except project_model_service.ModelError as exc:
        return err("MODEL_IN_USE", str(exc), status=409)
    return ok({"removed": removed,
               "models": project_model_service.list_models(
                   project_id, include_path=True)})

# --------------------------------------------------------------------------- #
# In-app SBS editor (bundle models): read / save (optimistic lock) + history
# --------------------------------------------------------------------------- #
@bp.get("/projects/<int:project_id>/models/sbs")
@login_required
def get_model_sbs(project_id):
    _project_and_role(project_id, "model.manage")
    name = (request.args.get("name") or "").strip()
    return ok({"sbs": sbs_service.read_sbs(
        project_id, name, model_id=request.args.get("model_id"))})

@bp.put("/projects/<int:project_id>/models/sbs")
@login_required
def save_model_sbs(project_id):
    _project_and_role(project_id, "model.manage")
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    try:
        result = sbs_service.write_sbs(
            project_id, name, body.get("content"),
            (body.get("base_version") or "").strip(),
            model_id=body.get("model_id"),
            author_id=g.user.id, client_ip=_client_ip())
    except sbs_service.SbsConflict as exc:
        return err(exc.code, str(exc), details=exc.server_data, status=409)
    return ok({"sbs": result})

@bp.get("/projects/<int:project_id>/models/sbs/revisions")
@login_required
def list_model_sbs_revisions(project_id):
    _project_and_role(project_id, "model.manage")
    name = (request.args.get("name") or "").strip()
    return ok({"revisions": sbs_service.list_revisions(
        project_id, name, model_id=request.args.get("model_id"))})

@bp.get("/projects/<int:project_id>/models/sbs/revisions/<int:revision_id>")
@login_required
def get_model_sbs_revision(project_id, revision_id):
    _project_and_role(project_id, "model.manage")
    name = (request.args.get("name") or "").strip()
    return ok({"revision": sbs_service.get_revision(
        project_id, name, revision_id,
        model_id=request.args.get("model_id"))})

@bp.post("/projects/<int:project_id>/models/sbs/revisions/<int:revision_id>/restore")
@login_required
def restore_model_sbs_revision(project_id, revision_id):
    _project_and_role(project_id, "model.manage")
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    try:
        result = sbs_service.restore_revision(
            project_id, name, revision_id,
            model_id=body.get("model_id"),
            author_id=g.user.id, client_ip=_client_ip())
    except sbs_service.SbsConflict as exc:
        return err(exc.code, str(exc), details=exc.server_data, status=409)
    return ok({"sbs": result})

