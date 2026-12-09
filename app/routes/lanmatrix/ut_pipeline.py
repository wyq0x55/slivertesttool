"""Unit-test pipeline endpoints (``/api/v1/projects/<id>/ut/*``).

    GET  /config                         project binding (project.view)
    PUT  /config                         update binding (project.edit)
    GET  /budget/suggestion              ?target_obligations&safety_factor; read-only ceiling advice (project.view)
    GET  /server-paths                   ?kind=directory|csv&path; server listing (project.edit)
    POST /sources                        multipart source zip and/or index csv (project.edit)
    POST /targets/import                 re-read the project index (item.edit)
    GET  /targets                        実施一覧 with each target's latest job
    POST /batches                        {target_ids, label} → queue (item.edit)
    POST /batches/<id>/derive            {targets?, function_step_limit?, label?} → queue (item.edit)
    GET  /batches/<id>/compare           ?against=<id>; read-only per-function comparison
    GET  /batches                        batches with per-state counts
    GET  /jobs                           ?state&batch_id; host C0/C1/MC/DC digest per job
    GET  /repair-stats                   model-round outcomes per model
    GET  /approved/export                ?batch_id; zip of approved CSVs + manifest
    POST /testcsv/export                 {job_ids}; zip of current candidates by C source/function
    GET  /stubs/export                   ?job_ids; zip of isolated WinAMS STUBs
    POST /stubs/export                   {job_ids} or {scope: project}; zip of isolated WinAMS STUBs
    GET  /jobs/<id>                      job + every attempt (origin, verdict, evidence)
    GET  /jobs/<id>/attempts/<aid>/csv   CP932 download; ?format=text for preview
    GET  /jobs/<id>/attempts/<aid>/coverage  per-line host llvm-cov C0/C1/MC/DC report
    POST /jobs/<id>/revision             human revision: {csv, note} or multipart file
    POST /jobs/<id>/review               {decision: approve|reject, note} (item.review)
    POST /jobs/<id>/retry                blocked / error / stopped → resume (item.edit)
    POST /jobs/<id>/witness/triage       sort unsolved obligations (item.edit)
    POST /jobs/<id>/witness/propose      local model proposes candidates (item.edit)
    POST /jobs/<id>/witness/confirm      replay candidates on the host toolchain (item.edit)
    POST /jobs/<id>/stop                 stop an active job (item.edit)
    POST /batches/<id>/stop              stop every active job of a batch (item.edit)
"""

from __future__ import annotations

import logging

from flask import Blueprint, Response, g, request

from ...jobqueue import ut_tasks
from ...services.lanmatrix.errors import RequestParamError, ServiceError
from ...services.ut_pipeline import (
    budget,
    pipeline,
    server_paths,
    source_upload,
    stub_export,
    testcsv_export,
    toolchains,
    witness,
)
from ...services.ut_pipeline import export as ut_export
from ...services.ut_pipeline.repair import normalize_csv
from ._base import (
    _project_and_role,
    arg_int,
    arg_str,
    err,
    login_required,
    ok,
    register_common,
)

logger = logging.getLogger(__name__)

bp = Blueprint("lanmatrix_ut", __name__, url_prefix="/api/v1/projects/<int:project_id>/ut")
register_common(bp)

_STATES = ("queued", "generating", "executing", "repairing", "awaiting_review",
           "needs_human", "blocked", "error", "approved", "rejected", "stopped")


def _body() -> dict:
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ServiceError("请求必须是 JSON 对象", code="BAD_REQUEST")
    return body


def _dispatch_failed(project_id: int, exc: Exception, **owner):
    logger.exception("UT pipeline task could not be enqueued")
    pipeline.dispatch_failed(project_id, exc, **owner)
    return err("DISPATCH_FAILED", "后台任务投递失败，作业已转为异常，请稍后重试", status=503)


def _advance(project_id: int, job):
    """Enqueue the driver for a job the service just made active."""
    try:
        ut_tasks.ut_advance_job(job.id)
    except Exception as exc:  # noqa: BLE001 - any queue failure leaves the job without a worker
        return _dispatch_failed(project_id, exc, job_id=job.id)
    return ok(job.to_dict(), status=202)


@bp.get("/config")
@login_required
def get_config(project_id: int):
    _project_and_role(project_id, "project.view")
    config = pipeline.get_config(project_id)
    doc = pipeline.config_document(config)
    if arg_str("include_toolchains", "", allowed=("", "0", "1")) == "1":
        return ok({
            "config": doc,
            "available_toolchains": toolchains.list_profiles(),
        })
    if doc is not None:
        doc["available_toolchains"] = toolchains.list_profiles()
    return ok(doc)


@bp.put("/config")
@login_required
def put_config(project_id: int):
    _project_and_role(project_id, "project.edit")
    config = pipeline.save_config(project_id, _body(), g.user.id)
    return ok(pipeline.config_document(config))


@bp.get("/budget/suggestion")
@login_required
def budget_suggestion(project_id: int):
    """Advice for the next batch's ceiling, read-only.

    Nothing here is applied: an operator copies the number into the binding
    form, and the ordinary save path is what makes it reach a new batch.
    """
    _project_and_role(project_id, "project.view")
    raw = arg_str("safety_factor", "")
    try:
        safety_factor = float(raw) if raw else budget.DEFAULT_SAFETY_FACTOR
    except ValueError:
        raise ServiceError("安全系数必须是正数", code="BAD_REQUEST")
    return ok(budget.estimate(
        project_id=project_id,
        target_obligations=arg_int("target_obligations", None, minimum=1, maximum=1_000_000_000),
        safety_factor=safety_factor,
    ))


@bp.post("/manifest/validate")
@login_required
def validate_manifest(project_id: int):
    _project_and_role(project_id, "project.edit")
    return ok(pipeline.validate_manifest(project_id, _body().get("manifest_document")))


@bp.get("/manifest/options")
@login_required
def manifest_options(project_id: int):
    _project_and_role(project_id, "project.view")
    return ok(pipeline.manifest_options())


@bp.post("/sources")
@login_required
def upload_sources(project_id: int):
    """Upload a source zip and/or function-index CSV into this project."""
    _project_and_role(project_id, "project.edit")
    return ok(source_upload.store_sources(
        project_id,
        source=request.files.get("source"),
        index=request.files.get("index"),
        user_id=g.user.id,
    ))


@bp.get("/server-paths")
@login_required
def browse_server_paths(project_id: int):
    _project_and_role(project_id, "project.edit")
    path = request.args.get("path", "")
    if len(path) > 4096:
        raise RequestParamError("参数 path 过长", param="path")
    return ok(server_paths.browse(
        path,
        arg_str("kind", "directory", allowed=server_paths.KINDS),
        project_id=project_id,
    ))


@bp.post("/targets/import")
@login_required
def import_targets(project_id: int):
    _project_and_role(project_id, "item.edit")
    return ok(pipeline.import_targets(project_id, g.user.id))


@bp.get("/targets")
@login_required
def list_targets(project_id: int):
    _project_and_role(project_id, "project.view")
    return ok(pipeline.list_targets(project_id))


@bp.post("/batches")
@login_required
def create_batch(project_id: int):
    _project_and_role(project_id, "item.edit")
    body = _body()
    batch = pipeline.create_batch(project_id, body.get("target_ids"), g.user.id,
                                  str(body.get("label") or ""))
    try:
        ut_tasks.ut_generate_batch(batch.id)
    except Exception as exc:  # noqa: BLE001 - any queue failure leaves the batch without a worker
        return _dispatch_failed(project_id, exc, batch_id=batch.id)
    return ok(batch.to_dict(), status=202)


@bp.post("/batches/<int:batch_id>/derive")
@login_required
def derive_batch(project_id: int, batch_id: int):
    _project_and_role(project_id, "item.edit")
    batch = pipeline.derive_batch(project_id, batch_id, g.user.id, _body())
    try:
        ut_tasks.ut_generate_batch(batch.id)
    except Exception as exc:  # noqa: BLE001 - any queue failure leaves the batch without a worker
        return _dispatch_failed(project_id, exc, batch_id=batch.id)
    return ok(batch.to_dict(), status=202)


@bp.get("/batches/<int:batch_id>/compare")
@login_required
def compare_batches(project_id: int, batch_id: int):
    _project_and_role(project_id, "project.view")
    against = arg_int("against", None)
    if against is None:
        return err("VALIDATION_ERROR", "against 必须是对照批次的 id", status=400)
    return ok(ut_export.compare_batches(project_id, against, batch_id))


@bp.get("/batches")
@login_required
def list_batches(project_id: int):
    _project_and_role(project_id, "project.view")
    return ok(pipeline.list_batches(project_id))


@bp.get("/jobs")
@login_required
def list_jobs(project_id: int):
    _project_and_role(project_id, "project.view")
    batch_id = arg_int("batch_id", minimum=1)
    if arg_str("stub_candidates", "", allowed=("", "1")) == "1":
        if batch_id is None:
            raise RequestParamError("查询 STUB 作业时必须指定批次", param="batch_id")
        return ok(stub_export.list_candidates(project_id, batch_id))
    return ok(pipeline.list_jobs(
        project_id, state=arg_str("state", allowed=_STATES),
        batch_id=batch_id))


@bp.get("/jobs/<int:job_id>")
@login_required
def job_detail(project_id: int, job_id: int):
    _project_and_role(project_id, "project.view")
    return ok(pipeline.job_detail(project_id, job_id))


@bp.get("/jobs/<int:job_id>/attempts/<int:attempt_id>/csv")
@login_required
def attempt_csv(project_id: int, job_id: int, attempt_id: int):
    _project_and_role(project_id, "project.view")
    fmt = request.args.get("format")
    if fmt == "diagnostic":
        return ok(pipeline.attempt_diagnostic(project_id, job_id, attempt_id))
    if fmt == "text":
        return ok(pipeline.attempt_csv_preview(project_id, job_id, attempt_id))
    data, name = pipeline.attempt_csv(project_id, job_id, attempt_id)
    return Response(data, mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@bp.get("/jobs/<int:job_id>/attempts/<int:attempt_id>/coverage")
@login_required
def attempt_coverage(project_id: int, job_id: int, attempt_id: int):
    _project_and_role(project_id, "project.view")
    return ok(pipeline.attempt_coverage_report(project_id, job_id, attempt_id))


@bp.get("/jobs/<int:job_id>/attempts/<int:attempt_id>/artifacts/<artifact_id>")
@login_required
def attempt_artifact(project_id: int, job_id: int, attempt_id: int, artifact_id: str):
    _project_and_role(project_id, "project.view")
    data, name = pipeline.attempt_artifact(project_id, job_id, attempt_id, artifact_id)
    return Response(data, mimetype="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"})


@bp.post("/jobs/<int:job_id>/revision")
@login_required
def submit_revision(project_id: int, job_id: int):
    _project_and_role(project_id, "item.edit")
    upload = request.files.get("file")
    if upload is not None:
        data, note = upload.read(), request.form.get("note", "")
    else:
        body = _body()
        text = body.get("csv")
        if not isinstance(text, str) or not text.strip():
            return err("VALIDATION_ERROR", "csv 必须是非空文本", status=400)
        try:
            data = normalize_csv(text)
        except UnicodeEncodeError:
            return err("VALIDATION_ERROR", "CSV 含有 CP932 无法表示的字符", status=400)
        note = str(body.get("note") or "")
    job = pipeline.submit_revision(project_id, job_id, data, g.user.id, note)
    return _advance(project_id, job)


@bp.post("/jobs/<int:job_id>/review")
@login_required
def review(project_id: int, job_id: int):
    _project_and_role(project_id, "item.review")
    body = _body()
    expected_attempt_id = body.get("expected_attempt_id")
    if expected_attempt_id is not None and (
            type(expected_attempt_id) is not int or expected_attempt_id < 1):
        return err("VALIDATION_ERROR", "expected_attempt_id 必须是正整数", status=400)
    options = {"expected_attempt_id": expected_attempt_id} if "expected_attempt_id" in body else {}
    job = pipeline.review(project_id, job_id, str(body.get("decision") or ""),
                          g.user.id, str(body.get("note") or ""), **options)
    return ok(job.to_dict())


@bp.post("/jobs/<int:job_id>/retry")
@login_required
def retry(project_id: int, job_id: int):
    _project_and_role(project_id, "item.edit")
    job = pipeline.retry(project_id, job_id, g.user.id)
    return _advance(project_id, job)


@bp.post("/jobs/<int:job_id>/witness/triage")
@login_required
def witness_triage(project_id: int, job_id: int):
    """Sort this job's unsolved obligations. Operator-triggered, no model call."""
    _project_and_role(project_id, "item.edit")
    witness.check(project_id, job_id, "triage")
    ut_tasks.ut_witness_triage(job_id, g.user.id)
    return ok({"status": "QUEUED", "step": "triage"}, status=202)


@bp.post("/jobs/<int:job_id>/witness/propose")
@login_required
def witness_propose(project_id: int, job_id: int):
    """Ask the local model for candidates. Only this endpoint may call a model."""
    _project_and_role(project_id, "item.edit")
    witness.check(project_id, job_id, "propose")
    ut_tasks.ut_witness_propose(job_id, g.user.id)
    return ok({"status": "QUEUED", "step": "propose"}, status=202)


@bp.post("/jobs/<int:job_id>/witness/confirm")
@login_required
def witness_confirm(project_id: int, job_id: int):
    """Replay the proposed candidates on this batch's frozen host toolchain."""
    _project_and_role(project_id, "item.edit")
    body = _body()
    write = body.get("write", False)
    if not isinstance(write, bool):
        return err("VALIDATION_ERROR", "write 必须是布尔值", status=400)
    witness.check(project_id, job_id, "confirm", write=write)
    ut_tasks.ut_witness_confirm(job_id, g.user.id, write)
    return ok({"status": "QUEUED", "step": "confirm", "write": write}, status=202)


@bp.post("/jobs/<int:job_id>/stop")
@login_required
def stop_job(project_id: int, job_id: int):
    _project_and_role(project_id, "item.edit")
    job = pipeline.stop_job(project_id, job_id, g.user.id)
    return ok(job.to_dict(), status=202)


@bp.post("/batches/<int:batch_id>/stop")
@login_required
def stop_batch(project_id: int, batch_id: int):
    _project_and_role(project_id, "item.edit")
    return ok(pipeline.stop_batch(project_id, batch_id, g.user.id), status=202)


@bp.get("/repair-stats")
@login_required
def repair_stats(project_id: int):
    _project_and_role(project_id, "project.view")
    return ok(pipeline.repair_stats(project_id))


@bp.get("/approved/export")
@login_required
def export_approved(project_id: int):
    _project_and_role(project_id, "project.view")
    data, name = ut_export.build_archive(project_id, g.user.id, arg_int("batch_id", None))
    return Response(data, mimetype="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@bp.post("/testcsv/export")
@login_required
def export_selected_testcsv(project_id: int):
    _project_and_role(project_id, "project.view")
    body = _body()
    if set(body) != {"job_ids"}:
        raise ServiceError("请提供要导出的 job_ids", code="BAD_REQUEST")
    data, name = testcsv_export.build_archive(project_id, body["job_ids"])
    return Response(data, mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def _stub_export_query_ids() -> list[int]:
    values = request.args.getlist("job_ids")
    if len(values) != 1:
        raise RequestParamError("请提供一组要导出的 job_ids", param="job_ids")
    parts = values[0].split(",", stub_export.MAX_JOBS)
    if len(parts) > stub_export.MAX_JOBS:
        raise RequestParamError(f"一次最多导出 {stub_export.MAX_JOBS} 个作业", param="job_ids")
    if any(not part.isascii() or not part.isdecimal() or len(part) > 10
           or not 1 <= int(part) <= 2_147_483_647 for part in parts):
        raise RequestParamError("job_ids 必须是逗号分隔的正整数", param="job_ids")
    return list(map(int, parts))


@bp.route("/stubs/export", methods=["GET", "POST"])
@login_required
def export_stubs(project_id: int):
    _project_and_role(project_id, "project.view")
    project_scope = False
    if request.method == "POST":
        body = _body()
        project_scope = body == {"scope": "project"}
        if project_scope:
            job_ids = stub_export.project_job_ids(project_id)
        else:
            job_ids = body.get("job_ids")
            if (set(body) != {"job_ids"} or not isinstance(job_ids, list) or not job_ids
                    or any(type(job_id) is not int or not 1 <= job_id <= 2_147_483_647 for job_id in job_ids)):
                raise ServiceError("请提供要导出的 job_ids 正整数数组，或明确选择整个项目", code="BAD_REQUEST")
    else:
        job_ids = _stub_export_query_ids()
    data, name = stub_export.build_archive(
        project_id, list(dict.fromkeys(job_ids)), g.user.id, project_scope=project_scope)
    return Response(data, mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
