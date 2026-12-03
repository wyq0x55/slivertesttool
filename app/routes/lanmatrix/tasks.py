"""Project upload-task (test execution) endpoints for the LAN Test Matrix API."""

from __future__ import annotations

import datetime as _dt
import json
import secrets
import socket
import threading
import time
from pathlib import Path

from flask import (
    Blueprint, Response, current_app, g, has_app_context, request, send_file,
    session, stream_with_context,
)

from ...extensions import db
from ...models import (
    DataJob, FieldDefinition, LMUser, Project, Task, TaskStatus, TestItemRow,
)
from ...services import (
    event_service, license_service, project_model_service,
    report_service, task_service, upload_service,
    run_evidence_service,
)
from ...services.upload_service import UploadError
from ...services.lanmatrix import (
    dbadmin, excel_service, permissions, review_service, service, settings,
)
from ...services.lanmatrix.service import ServiceError
from ._base import (
    ok, err, current_user, login_required, system_admin_required,
    register_common, _project_and_role, _client_ip,
    _LOCK_THRESHOLD, _LOCK_MINUTES,
)

bp = Blueprint("lanmatrix_tasks", __name__, url_prefix="/api/v1")
register_common(bp)

_SSE_PROBE_TTL_SECONDS = 2.0
_sse_probe_cache: dict[int, tuple[float, bool]] = {}
_sse_probe_lock = threading.Lock()


def _collab_port_reachable(port: int) -> bool:
    """Probe whether the local collab ASGI server is listening on ``port``."""
    port = int(port)
    now = time.monotonic()
    with _sse_probe_lock:
        cached = _sse_probe_cache.get(port)
        if cached is not None and (now - cached[0]) < _SSE_PROBE_TTL_SECONDS:
            return cached[1]
    reachable = False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.05):
            reachable = True
    except OSError:
        reachable = False
    with _sse_probe_lock:
        _sse_probe_cache[port] = (time.monotonic(), reachable)
    return reachable


def _extract_host_for_url(raw_host: str) -> str:
    """Extract the host literal from ``req.host`` while preserving IPv6 brackets."""
    host = (raw_host or "").strip()
    if not host:
        return "127.0.0.1"
    if host.startswith("["):
        end = host.find("]")
        if end != -1:
            return host[: end + 1]
    if host.count(":") > 1:
        return f"[{host}]"
    host_only, _, _port = host.partition(":")
    return host_only or "127.0.0.1"


def _resolve_sse_gateway_base(cfg, req) -> str:
    """Resolve the async collab/SSE gateway HTTP base URL, or ``""`` for local stream."""
    from ...config import Config as _BaseConfig

    app_cfg = current_app.config if has_app_context() else {}
    use_app_cfg = has_app_context() and cfg is getattr(current_app, "config_obj", None)

    explicit = (
        getattr(cfg, "COLLAB_SSE_BASE_URL", "")
        or app_cfg.get("COLLAB_SSE_BASE_URL")
        or ""
    ).strip().rstrip("/")
    if explicit:
        return explicit

    is_testing = (
        bool(app_cfg.get("TESTING"))
        if use_app_cfg and "TESTING" in app_cfg
        else bool(getattr(cfg, "TESTING", False) or app_cfg.get("TESTING"))
    )
    if is_testing:
        return ""

    auto_enabled = (
        bool(app_cfg["COLLAB_SSE_AUTO"])
        if use_app_cfg and "COLLAB_SSE_AUTO" in app_cfg
        else bool(getattr(cfg, "COLLAB_SSE_AUTO", False))
    )
    if not auto_enabled:
        return ""

    cfg_port = getattr(cfg, "COLLAB_PORT", None)
    raw_port = (
        cfg_port
        if not use_app_cfg or (cfg_port is not None and cfg_port != _BaseConfig.COLLAB_PORT)
        else app_cfg.get("COLLAB_PORT", cfg_port)
    )
    try:
        collab_port = int(raw_port or 1234)
    except (TypeError, ValueError):
        return ""
    if collab_port <= 0 or not _collab_port_reachable(collab_port):
        return ""

    ws_url = (
        getattr(cfg, "COLLAB_WS_URL", "")
        or (app_cfg.get("COLLAB_WS_URL") if use_app_cfg else "")
        or ""
    ).strip().rstrip("/")
    if ws_url:
        if ws_url.startswith("wss://"):
            return "https://" + ws_url[len("wss://") :]
        if ws_url.startswith("ws://"):
            return "http://" + ws_url[len("ws://") :]
        if ws_url.startswith(("http://", "https://")):
            return ws_url

    scheme = (getattr(req, "scheme", "") or "http").strip() or "http"
    host_only = _extract_host_for_url(getattr(req, "host", ""))
    return f"{scheme}://{host_only}:{collab_port}"


def _enqueue_task(task: Task) -> None:
    from ...jobqueue.tasks import run_task
    run_task(task.id, task.run_count or 1)

def _form_items(files_field: str, paths_field: str):
    files = request.files.getlist(files_field)
    if not files:
        return []
    paths = request.form.getlist(paths_field)
    if len(paths) == len(files):
        return list(zip(paths, files))
    return [(f.filename, f) for f in files]

def _resolve_model_ref(project_id: int, ref: str):
    """Resolve a ``name@version`` model reference for a run submission.

    Returns ``(model_id, name, version, absolute_sil_path)``. A pinned version
    selects that saved copy and is not replaced by a newer registration.
    """
    model_id, name, version, path = project_model_service.resolve_ref(project_id, ref)
    return model_id, name, version, str(Path(path).resolve())


def _task_reviews(tasks) -> dict:
    """Review summaries for a page of tasks, with reviewer names resolved.

    Two queries total (matrix rows, then the reviewers they name), no matter how
    long the page is.
    """
    reviews = review_service.reviews_for_tasks(tasks)
    ids = review_service.task_review_user_ids(reviews)
    if not ids:
        return reviews
    users = {u.id: u for u in LMUser.query.filter(LMUser.id.in_(ids)).all()}
    for entry in reviews.values():
        user = users.get(entry.get("reviewer_id"))
        if user:
            entry["reviewer_name"] = user.display_name or user.username or ""
    return reviews


def _attach_book_names(project_id: int, tasks: list, payload: list) -> list:
    book_ids = {t.book_id for t in tasks if getattr(t, "book_id", None)}
    if not book_ids:
        return payload
    from ...models import TestBook
    names = {
        row.id: row.name
        for row in TestBook.query.filter(
            TestBook.project_id == project_id,
            TestBook.id.in_(book_ids),
        ).all()
    }
    for task, data in zip(tasks, payload):
        if task.book_id:
            data["book_name"] = names.get(task.book_id, "")
    return payload


def _attach_case_purpose(project_id: int, task: Task, data: dict) -> dict:
    """Attach the matrix row's ``purpose`` to a task detail payload.

    A task stores only the row identity; the human-readable test purpose stays
    on the matrix row and is what the detail page needs to say what the run is
    for. Rows are matched by ``row_uuid`` when present (book-independent), with
    the legacy test-id fallback for tasks created before rows carried uuids.
    """
    row = None
    query = TestItemRow.query.filter_by(
        project_id=project_id, sheet="test", deleted_at=None)
    row_uuid = (task.row_uuid or "").strip()
    if row_uuid:
        row = query.filter_by(uuid=row_uuid).first()
    else:
        test_id = (task.test_id or "").strip()
        if test_id:
            if task.book_id:
                query = query.filter_by(book_id=task.book_id)
            row = (
                query.filter(db.or_(
                    TestItemRow.case_id == test_id,
                    TestItemRow.custom_values["test_id"].as_string() == test_id,
                ))
                .order_by(TestItemRow.row_order, TestItemRow.id)
                .first()
            )
    data["purpose"] = row.get_field("purpose") if row is not None else ""
    return data


def _require_task(project_id: int, task_key: str, capability: str):
    project, _ = _project_and_role(project_id, capability)
    task = task_service.get_project_task(project_id, task_key)
    if task is None:
        raise ServiceError("任务不存在", code="NOT_FOUND")
    return project, task

@bp.get("/projects/<int:project_id>/tasks")
@login_required
def list_project_tasks(project_id):
    _, role = _project_and_role(project_id, "task.view")
    # A growing window ("show more"), not offset pagination. Tasks are inserted
    # at the head continuously, so page 2 of an offset query would repeat rows
    # that page 1 already pushed down -- and skip others entirely. Always
    # returning "the newest N" keeps the client's diffing and select-all sane.
    limit = task_service.clamp_limit(request.args.get("limit"))
    tasks = task_service.list_tasks(project_id=project_id, limit=limit)
    total = task_service.count_tasks(project_id=project_id)
    status = license_service.get_status()
    status["queued_jobs"] = task_service.live(Task.query).filter_by(
        project_id=project_id, status=TaskStatus.QUEUED.value).count()
    # The sign-off of the verdict this run produced. Without it the executor
    # sees their claim and never the decision on it, which is the whole reason
    # a rejection used to be invisible outside the reviewer's own queue.
    payload = review_service.attach_reviews(
        tasks, [t.to_dict() for t in tasks], _task_reviews(tasks))
    _attach_book_names(project_id, tasks, payload)
    return ok({"tasks": payload,
               "total": total,
               "limit": limit,
               "truncated": total > len(tasks),
               "models": project_model_service.list_models(project_id),
               "license": status,
               "role": role,
               "can_delete": permissions.can("task.delete", role,
                                              is_system_admin=g.user.is_system_admin)})

@bp.get("/projects/<int:project_id>/tasks/preflight")
@login_required
def task_preflight(project_id):
    """Reference data the submit form needs to warn *before* an upload.

    Only the module-name vocabulary lives here. The counts the preflight bar
    also shows (models, licence) already ride along on ``list_project_tasks``,
    so this endpoint deliberately adds no queries.

    ``stdlib`` is served rather than hard-coded in JavaScript on purpose:
    the authoritative set is ``sys.stdlib_module_names``, a *runtime* value that
    differs between Python versions. A copy pinned in the front end would drift
    from the interpreter that actually runs the judges, and the failure mode of
    a stale copy is the worst kind -- a confident warning about a module that is
    perfectly fine, which teaches people to ignore the warnings.
    """
    _project_and_role(project_id, "task.upload")
    from ...runners.judge_bundler import _SILVER_ROOTS, _STDLIB_NAMES
    return ok({"stdlib": sorted(_STDLIB_NAMES),
               "silver_roots": sorted(_SILVER_ROOTS)})


@bp.post("/projects/<int:project_id>/tasks/upload-tree")
@login_required
def upload_project_tree(project_id):
    """Upload a test-case folder tree and queue the chosen test ids for a
    project. Only project members reach this (``task.upload``)."""
    from pathlib import Path

    import shutil

    from ...runners import run_layout

    project, _ = _project_and_role(project_id, "task.upload")
    if project.project_type == "silver_books":
        return err(
            "UNSUPPORTED_FOR_BOOKS",
            "多式样书项目按式样书绑定模型并允许跨书重复测试 ID，请在测试矩阵中选择式样书及用例运行",
            status=409,
        )
    cfg = current_app.config_obj
    if not project_model_service.has_models(project_id):
        return err("NO_MODEL", "该项目尚未添加 .sil 模型，请先在“模型管理”中添加", status=409)

    try:
        _model_id, model_name, model_version, sil_ref = _resolve_model_ref(
            project_id, request.form.get("model") or "")
    except project_model_service.ModelVersionMismatch as exc:
        return err("MODEL_VERSION_MISMATCH", str(exc), status=409)
    except project_model_service.ModelError as exc:
        return err("BAD_MODEL", str(exc), status=400)

    if not request.files.getlist("files"):
        return err("VALIDATION_ERROR", "未收到文件，请选择测试用例文件夹", status=400)

    try:
        info = upload_service.stage_tree(
            _form_items("files", "paths"),
            cfg.WORKSPACE_DIR,
            lib_items=_form_items("lib_files", "lib_paths"),
            stdlib_items=_form_items("stdlib_files", "stdlib_paths"),
        )
    except UploadError as exc:
        return err("UPLOAD_ERROR", str(exc), status=400)

    valid = set(info["test_ids"])
    selected = [t for t in request.form.getlist("test_ids") if t in valid]
    if not selected:
        upload_service.cleanup_staging(cfg.WORKSPACE_DIR, info["upload_key"])
        return err("VALIDATION_ERROR", "请至少选择一个 test id 提交", status=400,
                   details={"test_ids": info["test_ids"]})

    # Submitter identity comes from the authenticated account, not a free field.
    submitter = g.user.username
    folder_name = (request.form.get("folder_name") or "").strip() or "(folder upload)"

    created, duplicates, errors = [], [], []
    try:
        for test_id in selected:
            task_service.lock_submission(project.id, test_id)
            existing = task_service.active_submission(project.id, test_id)
            if existing is not None:
                duplicates.append({"test_id": test_id, "task_id": existing.task_key})
                db.session.rollback()
                continue
            committed_attempt = None
            try:
                task = task_service.create_task(
                    task_name=test_id, file_name=folder_name,
                    submitter=submitter, test_id=test_id,
                    sil_relpath=sil_ref, sil_name=model_name,
                    sil_version=model_version, sil_model_id=_model_id, workspace="",
                    project_id=project.id, submitter_id=g.user.id, commit=False)
                proj_root = run_layout.project_root(cfg, project)
                case_dir = run_layout.staging_dir(proj_root, test_id) / test_id
                run_evidence_service.validate_segment(test_id)
                run_evidence_service.checked_path(proj_root, case_dir)
                shutil.rmtree(case_dir.parent, ignore_errors=True)
                upload_service.materialise_one(
                    cfg.WORKSPACE_DIR, info["upload_key"], case_dir, test_id)
                task.workspace = str(proj_root)
                run_evidence_service.pin_attempt(
                    task, case_dir, approved_inputs={"source": "human submitted bundle"})
                submission_attempt = (task.id, task.run_count)
                db.session.commit()
                committed_attempt = submission_attempt
                _enqueue_task(task)
                created.append({"test_id": test_id, "task_id": task.task_key})
            except Exception as exc:
                db.session.rollback()
                if committed_attempt is not None:
                    task_service.fail_submission(*committed_attempt, str(exc))
                errors.append({"test_id": test_id, "error": str(exc)})
    finally:
        upload_service.cleanup_staging(cfg.WORKSPACE_DIR, info["upload_key"])

    return ok({"created": created, "duplicates": duplicates,
               "errors": errors, "notes": info.get("notes", [])}, status=201)


def _logical_test_rows(rows):
    from ...services.lanmatrix import silver_json_export as sje
    grouped = {}
    for row in rows:
        tid = sje.row_test_id(row)
        if tid:
            grouped.setdefault(tid, []).append(row)
    return grouped


def _ambiguous_test_ids(grouped, test_ids):
    return [test_id for test_id in test_ids if len(grouped.get(test_id, [])) > 1]


def _reject_unmaterialized_inputs(project_id, snapshot, *, test_ids=None,
                                  book_ids=None, row_uuids=None):
    """Reject a run whose edited inputs are not yet committed."""
    from ...services.lanmatrix import run_input_service

    try:
        run_input_service.assert_materialized(
            project_id, snapshot, test_ids=test_ids, book_ids=book_ids,
            row_uuids=row_uuids)
    except run_input_service.RunInputsNotMaterialized as exc:
        db.session.rollback()
        return err(
            "COLLAB_INPUTS_NOT_MATERIALIZED",
            "协同编辑尚未写入数据库，请等待同步后重新运行",
            details={"conflicts": exc.conflicts}, status=409)
    except Exception as exc:
        from ...services.run_evidence_service import EvidenceError
        if not isinstance(exc, EvidenceError):
            raise
        db.session.rollback()
        return err("VALIDATION_ERROR", "运行输入快照无效", status=400)
    return None


@bp.post("/projects/<int:project_id>/tasks/run-selected")
@login_required
def run_selected_tasks(project_id):
    """Queue the chosen ``test`` rows for JSON-runner execution (no upload).

    The three runner inputs (``testcase_<id>.json`` / ``lib.json`` /
    ``constants.json``) are generated straight from the project's ``test`` /
    ``lib`` / ``const`` sheet rows, then the task is upserted by ``test_id``
    (a re-run overwrites the stored result) and enqueued.
    """
    import shutil
    from pathlib import Path

    from ...models import TestItemRow
    from ...runners import run_layout
    from ...services.lanmatrix import silver_json_export as sje

    project, _ = _project_and_role(project_id, "task.upload")
    cfg = current_app.config_obj
    if not project_model_service.has_models(project_id):
        return err("NO_MODEL", "该项目尚未添加 .sil 模型，请先在“模型管理”中添加", status=409)

    body = request.get_json(silent=True) or {}
    if project.project_type == "silver_books":
        return _run_selected_books(project, body, cfg)
    raw_ids = body.get("test_ids") or []
    if not isinstance(raw_ids, list) or not raw_ids:
        return err("VALIDATION_ERROR", "请至少选择一个 test id 提交", status=400)
    selected = [str(t).strip() for t in raw_ids if str(t).strip()]

    try:
        model_id, model_name, model_version, sil_ref = _resolve_model_ref(
            project_id, body.get("model") or "")
    except project_model_service.ModelVersionMismatch as exc:
        return err("MODEL_VERSION_MISMATCH", str(exc), status=409)
    except project_model_service.ModelError as exc:
        return err("BAD_MODEL", str(exc), status=400)

    def _rows(sheet):
        return (TestItemRow.query
                .filter(TestItemRow.project_id == project.id,
                        TestItemRow.sheet == sheet,
                        TestItemRow.deleted_at.is_(None))
                .order_by(TestItemRow.row_order.asc(), TestItemRow.id.asc())
                .all())

    ordered = []
    seen = set()
    for test_id in selected:
        if test_id not in seen:
            seen.add(test_id)
            ordered.append(test_id)
    selected = ordered

    snapshot = body.get("expected_inputs") if isinstance(body, dict) else None
    if snapshot is not None:
        conflict = _reject_unmaterialized_inputs(project.id, snapshot, test_ids=selected)
        if conflict is not None:
            return conflict

    const_rows = _rows("const")
    lib_rows = _rows("lib")
    test_rows = _rows("test")
    grouped = _logical_test_rows(test_rows)
    ambiguous = _ambiguous_test_ids(grouped, selected)
    if ambiguous:
        return err("AMBIGUOUS_TEST_ID", "同一个 test id 对应多行，无法确定要运行的用例",
                   details={"test_ids": ambiguous}, status=409)
    by_test_id = {test_id: rows[0] for test_id, rows in grouped.items() if len(rows) == 1}

    submitter = g.user.username
    clean_room = bool(body.get("clean_room", False)) if isinstance(body, dict) else False
    created, missing, errors, duplicates = [], [], [], []
    for test_id in selected:
        row = by_test_id.get(test_id)
        if row is None:
            missing.append(test_id)
            continue
        committed_attempt = None
        try:
            if snapshot is not None:
                conflict = _reject_unmaterialized_inputs(project.id, snapshot, test_ids=selected)
                if conflict is not None:
                    return conflict
            task, started = task_service.upsert_task(
                task_name=test_id, file_name="(json runner)",
                submitter=submitter, test_id=test_id,
                sil_relpath=sil_ref, sil_name=model_name,
                sil_version=model_version, sil_model_id=model_id, workspace="",
                project_id=project.id, submitter_id=g.user.id, commit=False,
                recover_stale=True, clean_room=clean_room)
            if not started:
                duplicates.append({"test_id": test_id, "task_id": task.task_key})
                db.session.rollback()
                continue
            proj_root = run_layout.project_root(cfg, project)
            case_dir = run_layout.staging_dir(proj_root, test_id) / test_id
            run_evidence_service.validate_segment(test_id)
            run_evidence_service.checked_path(proj_root, case_dir)
            shutil.rmtree(case_dir.parent, ignore_errors=True)
            sje.materialise_run_dir(case_dir, row, const_rows, lib_rows, task)
            task.workspace = str(proj_root)
            submission_attempt = (task.id, task.run_count)
            db.session.commit()
            committed_attempt = submission_attempt
            _enqueue_task(task)
            created.append({"test_id": test_id, "task_id": task.task_key})
        except Exception as exc:  # noqa: BLE001 - surface per-row failure
            db.session.rollback()
            if committed_attempt is not None:
                task_service.fail_submission(*committed_attempt, str(exc))
            errors.append({"test_id": test_id, "error": str(exc)})

    return ok({"created": created, "missing": missing, "errors": errors,
               "duplicates": duplicates},
              status=201)


def _run_selected_books(project, body, cfg):
    """Queue rows of a multi-book project, keyed by row UUID.

    A test id alone cannot identify a row here: OPEINHIB and OPEINHIB_STD (for
    example) share every id. The client therefore submits the rows it selected,
    and each row's book supplies both the pinned model version and the isolated
    staging workspace, so two books never share a log or task directory.
    """
    import shutil

    from ...models import TestBook, TestItemRow
    from ...runners import run_layout
    from ...services.lanmatrix import books_service as books
    from ...services.lanmatrix import silver_json_export as sje

    raw_rows = body.get("items")
    if not isinstance(raw_rows, list) or not raw_rows:
        return err("VALIDATION_ERROR",
                   "多式样书项目请选择具体的测试行（按行 UUID）后再运行",
                   status=400)
    wanted_uuids = []
    for entry in raw_rows:
        uuid = (entry or {}).get("uuid") if isinstance(entry, dict) else None
        uuid = str(uuid or "").strip()
        if uuid and uuid not in wanted_uuids:
            wanted_uuids.append(uuid)
    if not wanted_uuids:
        return err("VALIDATION_ERROR", "缺少测试行 UUID", status=400)

    rows = (TestItemRow.query
            .filter(TestItemRow.project_id == project.id,
                    TestItemRow.sheet == "test",
                    TestItemRow.deleted_at.is_(None),
                    TestItemRow.uuid.in_(wanted_uuids))
            .all())
    by_uuid = {row.uuid: row for row in rows}
    missing = [uuid for uuid in wanted_uuids if uuid not in by_uuid]
    selected = [by_uuid[uuid] for uuid in wanted_uuids if uuid in by_uuid]
    if not selected:
        return err("VALIDATION_ERROR", "选择的测试行已不存在", status=404,
                   details={"missing": missing})

    book_ids = {row.book_id for row in selected}
    if None in book_ids:
        return err("VALIDATION_ERROR",
                   "所选行没有式样书归属，无法确定要绑定哪个模型", status=409)
    books_by_id = {
        book.id: book for book in TestBook.query.filter(
            TestBook.project_id == project.id, TestBook.id.in_(book_ids)).all()
    }
    if len(books_by_id) != len(book_ids):
        return err("VALIDATION_ERROR", "所选行引用的式样书已不存在", status=409)

    resolved_models = {}
    for book_id, book in books_by_id.items():
        try:
            resolved_models[book_id] = books.require_model(project.id, book)
        except ServiceError as exc:
            return err(exc.code, str(exc), status=409)

    snapshot = body.get("expected_inputs")
    selected_uuids = [row.uuid for row in selected if row.uuid]
    if snapshot is not None:
        conflict = _reject_unmaterialized_inputs(
            project.id, snapshot, row_uuids=selected_uuids)
        if conflict is not None:
            return conflict

    const_rows = (TestItemRow.query
                  .filter_by(project_id=project.id, sheet="const", deleted_at=None)
                  .order_by(TestItemRow.row_order.asc(), TestItemRow.id.asc())
                  .all())
    lib_rows = (TestItemRow.query
                .filter_by(project_id=project.id, sheet="lib", deleted_at=None)
                .order_by(TestItemRow.row_order.asc(), TestItemRow.id.asc())
                .all())

    submitter = g.user.username
    clean_room = bool(body.get("clean_room", False))
    proj_root = run_layout.project_root(cfg, project)
    created, errors, duplicates = [], [], []
    for row in selected:
        test_id = sje.row_test_id(row)
        book_id = row.book_id
        model_id, model_name, model_version, sil_ref = resolved_models[book_id]
        book_root = proj_root / "books" / f"book_{book_id}"
        committed_attempt = None
        try:
            task, started = task_service.upsert_task(
                task_name=test_id, file_name="(json runner)",
                submitter=submitter, test_id=test_id,
                sil_relpath=str(Path(sil_ref).resolve()),
                sil_name=model_name, sil_version=model_version,
                sil_model_id=model_id, workspace=str(book_root),
                project_id=project.id, submitter_id=g.user.id, commit=False,
                recover_stale=True, clean_room=clean_room,
                book_id=book_id, row_uuid=row.uuid,
            )
            if not started:
                duplicates.append({"test_id": test_id, "task_id": task.task_key,
                                   "book_id": book_id, "uuid": row.uuid})
                db.session.rollback()
                continue
            case_dir = run_layout.staging_dir(book_root, test_id) / test_id
            run_evidence_service.validate_segment(test_id)
            run_evidence_service.checked_path(book_root, case_dir)
            shutil.rmtree(case_dir.parent, ignore_errors=True)
            sje.materialise_run_dir(case_dir, row, const_rows, lib_rows, task)
            submission_attempt = (task.id, task.run_count)
            db.session.commit()
            committed_attempt = submission_attempt
            _enqueue_task(task)
            created.append({"test_id": test_id, "task_id": task.task_key,
                            "book_id": book_id, "uuid": row.uuid})
        except Exception as exc:  # noqa: BLE001 - surface per-row failure
            db.session.rollback()
            if committed_attempt is not None:
                task_service.fail_submission(*committed_attempt, str(exc))
            errors.append({"test_id": test_id, "book_id": book_id,
                           "uuid": row.uuid, "error": str(exc)})

    return ok({"created": created, "missing": missing, "errors": errors,
               "duplicates": duplicates}, status=201)

@bp.post("/projects/<int:project_id>/tasks/rerun-selected")
@login_required
def rerun_selected_tasks(project_id):
    """Re-queue existing tasks by ``task_key`` ("重新测试" / retest).

    Each chosen task is re-run with the model it was originally submitted with:
    the JSON-runner inputs are regenerated from the current project ``test`` /
    ``lib`` / ``const`` sheet rows and the task row is reset to QUEUED and
    enqueued (the stored result is overwritten). Live attempts are skipped,
    stale queued rows can be retried, and tasks whose ``test_id`` no
    longer exists in the project sheets are reported as missing.
    """
    import shutil
    from pathlib import Path

    from ...models import ProjectModel, TestBook, TestItemRow
    from ...runners import run_layout
    from ...services.lanmatrix import silver_json_export as sje

    project, _ = _project_and_role(project_id, "task.upload")
    cfg = current_app.config_obj
    if not project_model_service.has_models(project_id):
        return err("NO_MODEL", "该项目尚未添加 .sil 模型，请先在“模型管理”中添加", status=409)

    body = request.get_json(silent=True) or {}
    raw_keys = body.get("task_keys") or []
    if not isinstance(raw_keys, list) or not raw_keys:
        return err("VALIDATION_ERROR", "请至少选择一个任务重新测试", status=400)
    keys = [str(k).strip() for k in raw_keys if str(k).strip()]

    def _rows(sheet):
        return (TestItemRow.query
                .filter(TestItemRow.project_id == project.id,
                        TestItemRow.sheet == sheet,
                        TestItemRow.deleted_at.is_(None))
                .order_by(TestItemRow.row_order.asc(), TestItemRow.id.asc())
                .all())

    rerun_test_ids = []
    rerun_book_ids = set()
    rerun_row_uuids = []
    for key in keys:
        existing = task_service.get_project_task(project_id, key)
        if existing is not None and existing.test_id:
            rerun_test_ids.append(existing.test_id)
        if existing is not None and existing.book_id:
            rerun_book_ids.add(existing.book_id)
        if existing is not None and existing.row_uuid:
            rerun_row_uuids.append(existing.row_uuid)
    # Exact UUID scope when every selected task has one; otherwise fall back to
    # the legacy id/book scope for pre-UUID tasks.
    snapshot_scope = (
        {"row_uuids": rerun_row_uuids}
        if len(rerun_row_uuids) == len(keys)
        else {"test_ids": rerun_test_ids,
              "book_ids": sorted(rerun_book_ids) if rerun_book_ids else None}
    )

    snapshot = body.get("expected_inputs") if isinstance(body, dict) else None
    if snapshot is not None:
        conflict = _reject_unmaterialized_inputs(
            project.id, snapshot, **snapshot_scope)
        if conflict is not None:
            return conflict

    const_rows = _rows("const")
    lib_rows = _rows("lib")
    test_rows = _rows("test")
    grouped = _logical_test_rows(test_rows)
    by_row_uuid = {row.uuid: row for row in test_rows if row.uuid}
    ambiguous = [tid for tid in rerun_test_ids if len(grouped.get(tid, [])) > 1]
    # A multi-book project repeats ids by design; each task points at its own
    # row UUID, so the id-level ambiguity check does not apply there.
    if ambiguous and project.project_type != "silver_books":
        return err("AMBIGUOUS_TEST_ID", "同一个 test id 对应多行，无法确定要运行的用例",
                   details={"test_ids": ambiguous}, status=409)
    by_test_id = {test_id: rows[0] for test_id, rows in grouped.items() if len(rows) == 1}

    submitter = g.user.username
    clean_room = bool(body.get("clean_room", False)) if isinstance(body, dict) else False
    created, skipped, missing, errors = [], [], [], []
    for key in keys:
        task = task_service.get_project_task(project_id, key)
        if task is None:
            missing.append({"task_id": key, "error": "任务不存在"})
            continue
        test_id = task.test_id
        row = by_row_uuid.get(task.row_uuid) if task.row_uuid else None
        if task.book_id:
            if not task.row_uuid:
                matching = [item for item in grouped.get(test_id, [])
                            if item.book_id == task.book_id]
                row = matching[0] if len(matching) == 1 else None
            if row is not None and row.book_id != task.book_id:
                row = None
        elif row is None:
            row = by_test_id.get(test_id)
        if row is None:
            missing.append({"task_id": key, "test_id": test_id,
                            "error": "test id 已不在项目表中"})
            continue

        # A retest is a new enqueue of the copy this task already captured.
        # It does not follow a newer registration of the same model name.
        model_name = (task.sil_name or "").strip()
        model_version = (task.sil_version or "").strip()
        model_id = task.sil_model_id
        sil_ref = (task.sil_relpath or "").strip()
        if task.book_id:
            book = TestBook.query.filter_by(
                id=task.book_id, project_id=project.id).first()
            if book is None:
                missing.append({"task_id": key, "test_id": test_id,
                                "error": "式样书已不存在"})
                continue
        committed_attempt = None
        try:
            if snapshot is not None:
                conflict = _reject_unmaterialized_inputs(
                    project.id, snapshot, **snapshot_scope)
                if conflict is not None:
                    return conflict
            # requeue_task (not upsert_task): upsert resolves its target by
            # ``(project_id, test_id)`` and would reset the NEWEST task carrying
            # this test id, which is not necessarily the row the user selected.
            proj_root = run_layout.project_root(cfg, project)
            if task.book_id:
                proj_root = proj_root / "books" / f"book_{task.book_id}"
                previous_model_dir = run_evidence_service.attempt_dir(
                    task, workspace=proj_root) / "model"
            task_service.requeue_task(
                task, sil_relpath=sil_ref, sil_name=model_name,
                sil_version=model_version, sil_model_id=model_id,
                workspace=str(proj_root), task_name=test_id,
                submitter=submitter, submitter_id=g.user.id, commit=False,
                clean_room=clean_room)
            if not sil_ref or not Path(sil_ref).is_file():
                raise ValueError("保存的模型副本不存在")
            if task.book_id:
                captured = Path(sil_ref).resolve()
                model = db.session.get(ProjectModel, model_id) if model_id is not None else None
                if model is not None and model.project_id != project.id:
                    raise ValueError("保存的模型不属于当前项目")
                if captured.parent != previous_model_dir.resolve():
                    registered = ProjectModel.query.filter_by(project_id=project.id)
                    if model_id is not None:
                        registered = registered.filter_by(id=model_id)
                    if not any(entry.sil_path and Path(entry.sil_path).resolve() == captured
                               for entry in registered):
                        raise ValueError("保存的模型不属于当前项目")
            case_dir = run_layout.staging_dir(proj_root, test_id) / test_id
            run_evidence_service.validate_segment(test_id)
            run_evidence_service.checked_path(proj_root, case_dir)
            shutil.rmtree(case_dir.parent, ignore_errors=True)
            sje.materialise_run_dir(case_dir, row, const_rows, lib_rows, task)
            submission_attempt = (task.id, task.run_count)
            db.session.commit()
            committed_attempt = submission_attempt
            _enqueue_task(task)
            created.append({"test_id": test_id, "task_id": task.task_key,
                            "run_count": task.run_count})
        except task_service.TaskStillActive as exc:
            db.session.rollback()
            if committed_attempt is not None:
                task_service.fail_submission(*committed_attempt, str(exc))
            skipped.append({"task_id": key, "test_id": test_id,
                            "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - surface per-row failure
            db.session.rollback()
            if committed_attempt is not None:
                task_service.fail_submission(*committed_attempt, str(exc))
            errors.append({"task_id": key, "test_id": test_id, "error": str(exc)})

    return ok({"created": created, "skipped": skipped,
               "missing": missing, "errors": errors}, status=201)

@bp.get("/projects/<int:project_id>/tasks/latest")
@login_required
def project_latest_tasks(project_id):
    """The newest run of every test id, with no recent-window truncation."""
    _project_and_role(project_id, "task.view")
    tasks = task_service.latest_per_test(project_id)
    payload = [task.to_dict() for task in tasks]
    _attach_book_names(project_id, tasks, payload)
    return ok({"tasks": payload, "total": len(tasks)})

@bp.get("/projects/<int:project_id>/tasks/<task_key>")
@login_required
def project_task_status(project_id, task_key):
    _, task = _require_task(project_id, task_key, "task.view")
    data = task.to_dict()
    _attach_book_names(project_id, [task], [data])
    return ok({"task": data})

@bp.get("/projects/<int:project_id>/tasks/<task_key>/detail")
@login_required
def project_task_detail(project_id, task_key):
    _, task = _require_task(project_id, task_key, "task.view")
    events = event_service.fetch_since(task.id, 0, limit=5000)
    data = task.to_dict(detail=True)
    data["events"] = [e.to_dict() for e in events]
    # The detail panel is where the task key now lives (the list dropped its
    # column), so it is also where the sign-off has to be readable in full.
    review_service.attach_reviews([task], [data], _task_reviews([task]))
    _attach_book_names(project_id, [task], [data])
    _attach_case_purpose(project_id, task, data)
    return ok({"task": data})

@bp.get("/projects/<int:project_id>/tasks/<task_key>/stream")
@login_required
def project_task_stream(project_id, task_key):
    _, task = _require_task(project_id, task_key, "task.view")
    task_pk = task.id
    cfg = current_app.config_obj
    poll = cfg.SSE_POLL_SECONDS
    heartbeat = cfg.SSE_HEARTBEAT_SECONDS
    max_seconds = getattr(cfg, "SSE_MAX_STREAM_SECONDS", 1800) or 0
    try:
        last_id = int(request.headers.get("Last-Event-ID")
                      or request.args.get("last_id") or 0)
    except (TypeError, ValueError):
        last_id = 0

    sse_base = _resolve_sse_gateway_base(cfg, request)
    if sse_base and request.args.get("direct") != "1":
        from urllib.parse import urlencode
        from flask import redirect
        from ...collab import tokens as collab_tokens

        token = collab_tokens.mint_sse(
            current_app.config["SECRET_KEY"],
            user_id=g.user.id,
            project_id=project_id,
            task_id=task_pk,
            task_key=task.task_key,
        )
        qs = urlencode({"token": token, **({"last_id": last_id} if last_id else {})})
        return redirect(
            f"{sse_base}/sse/tasks/{project_id}/{task.task_key}?{qs}",
            code=307,
        )

    @stream_with_context
    def generate():
        nonlocal last_id
        import time
        since_beat = 0.0
        started = time.monotonic()
        try:
            while True:
                # Keep the DB touch in a short scope, then RELEASE the pooled
                # connection with ``db.session.remove()`` so it is not held idle
                # across the ``sleep`` below. On a sync WSGI worker each open SSE
                # still pins one worker, so also cap the total stream lifetime;
                # for real scale run this endpoint under an async worker
                # (gevent/eventlet) and/or push events via Redis/LISTEN-NOTIFY.
                events = event_service.fetch_since(task_pk, last_id, limit=500)
                current = db.session.get(Task, task_pk)
                is_final = (current is not None
                            and TaskStatus(current.status).is_final)
                db.session.remove()

                if events:
                    for ev in events:
                        last_id = ev.id
                        yield event_service.format_sse(ev)
                    since_beat = 0.0

                if is_final:
                    # Drain events emitted right around the status flip so the
                    # client never misses the final progress/result frames.
                    tail = event_service.fetch_since(task_pk, last_id, limit=500)
                    db.session.remove()
                    for ev in tail:
                        last_id = ev.id
                        yield event_service.format_sse(ev)
                    yield "event: end\ndata: {}\n\n"
                    return

                if not events:
                    time.sleep(poll)
                    since_beat += poll
                    if since_beat >= heartbeat:
                        since_beat = 0.0
                        yield ": keep-alive\n\n"

                if max_seconds and (time.monotonic() - started) >= max_seconds:
                    # Reconnect handoff: EventSource resumes from Last-Event-ID.
                    yield 'event: end\ndata: {"reason":"stream-timeout"}\n\n'
                    return
        finally:
            db.session.remove()

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@bp.get("/projects/<int:project_id>/tasks/<task_key>/jdgrslt")
@login_required
def project_task_jdgrslt(project_id, task_key):
    _, task = _require_task(project_id, task_key, "task.view")
    path = report_service.jdgrslt_path(task)
    if path is None:
        return ok({"available": False, "verdict": task.result, "content": ""})
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ok({"available": False, "verdict": task.result, "content": "",
                   "message": f"无法读取 jdgrslt.log: {exc}"})
    from ...runners.test_runner import (
        count_failed_steps, extract_case_section, parse_step_results,
        parse_verdict_text,
    )
    content = extract_case_section(raw, task.test_id)
    verdict = task.result
    if not str(verdict or '').strip() or str(verdict).strip().upper() == 'UNKNOWN':
        verdict = parse_verdict_text(raw, task.test_id)
    return ok({"available": True, "verdict": verdict,
               "failed_steps": count_failed_steps(raw, task.test_id),
               "content": content, "steps": parse_step_results(content)})

@bp.post("/projects/<int:project_id>/tasks/<task_key>/cancel")
@login_required
def cancel_project_task(project_id, task_key):
    _, task = _require_task(project_id, task_key, "task.cancel")
    result = task_service.request_cancel(task)
    return ok({"task_id": task.task_key, "result": result, "message": task.message})

@bp.delete("/projects/<int:project_id>/tasks/<task_key>")
@login_required
def delete_project_task(project_id, task_key):
    _, task = _require_task(project_id, task_key, "task.delete")
    if not TaskStatus(task.status).is_final:
        task_service.request_cancel(task)
    task_service.delete_task(task, actor_id=g.user.id)
    return ok({"deleted": True})

@bp.get("/projects/<int:project_id>/tasks/<task_key>/download")
@login_required
def download_project_task(project_id, task_key):
    _, task = _require_task(project_id, task_key, "task.download")
    buffer = report_service.build_report_stream(task)
    if buffer is None:
        return err("NOT_FOUND", "该任务暂无可下载的报告", status=404)
    from ...runners import run_layout
    # ``test_id`` is unique within a project, so it alone identifies a run's
    # results; no ``<task_key>_`` prefix is needed to disambiguate downloads.
    return send_file(buffer, mimetype="application/zip", as_attachment=True,
                     download_name=f"{run_layout.safe_tid(task.test_id)}_report.zip")


def _qualification_download(project):
    from ...services.qualification_report_service import build_qualification_report

    try:
        buffer, filename = build_qualification_report(project)
    except run_evidence_service.EvidenceError:
        return err("EVIDENCE_INVALID", "执行证据不完整或校验失败，无法生成报告", status=409)
    except OSError:
        return err("REPORT_UNAVAILABLE", "无法读取执行报告", status=409)
    return send_file(buffer, mimetype="application/zip", as_attachment=True,
                     download_name=filename)


@bp.get("/projects/<int:project_id>/tasks/<task_key>/qualification-report")
@login_required
def download_project_task_qualification_report(project_id, task_key):
    project, _ = _require_task(project_id, task_key, "task.download")
    return _qualification_download(project)


@bp.get("/projects/<int:project_id>/tasks/qualification-report")
@login_required
def download_project_qualification_report(project_id):
    project, _ = _project_and_role(project_id, "task.download")
    return _qualification_download(project)


def _parse_keys(raw) -> list[str]:
    """Normalise a ``keys`` payload (list and/or comma string) into a clean list."""
    items = [raw] if isinstance(raw, str) else list(raw or [])
    out = []
    for item in items:
        for key in str(item).split(","):
            key = key.strip()
            if key:
                out.append(key)
    return out

@bp.post("/projects/<int:project_id>/tasks/delete_batch")
@login_required
def delete_project_tasks_batch(project_id):
    """Delete several of a project's tasks (and their workspaces) at once.

    Body: ``{"keys": ["T000001", ...]}``. Requires ``task.delete``; each key is
    resolved within the project so cross-project deletion is impossible.
    """
    _project_and_role(project_id, "task.delete")
    body = request.get_json(silent=True) or {}
    keys = _parse_keys(body.get("keys"))
    results = []
    for key in keys:
        task = task_service.get_project_task(project_id, key)
        if task is None:
            results.append({"task_id": key, "result": "not_found"})
            continue
        if not TaskStatus(task.status).is_final:
            task_service.request_cancel(task)
        task_service.delete_task(task, actor_id=g.user.id)
        results.append({"task_id": key, "result": "deleted"})
    return ok({"results": results})

@bp.get("/projects/<int:project_id>/tasks/download_batch")
@login_required
def download_project_tasks_batch(project_id):
    """Bundle the reports of several of a project's tasks into one zip.

    Query: ``?keys=T000001,T000002`` (or repeated ``keys`` params). Requires
    ``task.download``; keys are resolved within the project.
    """
    project, _ = _project_and_role(project_id, "task.download")
    keys = _parse_keys(request.args.getlist("keys"))
    tasks = (task for key in dict.fromkeys(keys)
             if (task := task_service.get_project_task(project_id, key)) is not None)
    buffer, added = report_service.build_project_reports_stream(project.id, tasks)
    if buffer is None:
        return err("NOT_FOUND", "所选任务均无可下载的报告", status=404)
    return send_file(buffer, mimetype="application/zip", as_attachment=True,
                     download_name=f"{project.code}_reports_{added}.zip")
