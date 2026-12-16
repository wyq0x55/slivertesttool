"""Project source-code and test-environment endpoints."""

from __future__ import annotations

from flask import Blueprint, g, request, send_file

from ...models import ProjectSource
from ...services import project_source_service
from ...services.lanmatrix import permissions
from ...services.lanmatrix.errors import RequestParamError
from ._base import _client_ip, _project_and_role, arg_int, arg_str, err, login_required, ok, register_common

bp = Blueprint("lanmatrix_sources", __name__, url_prefix="/api/v1")
register_common(bp)

_TRUE_TOKENS = {"1", "true", "yes", "on"}
_FALSE_TOKENS = {"0", "false", "no", "off"}


def _require_editable(project):
    if not project.is_editable:
        return err("PROJECT_LOCKED", "项目当前不可编辑", status=409)
    return None


def _parse_bool_flag(raw: str | None, *, default: bool, param: str) -> bool:
    if raw is None or raw.strip() == "":
        return default
    token = raw.strip().lower()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    raise RequestParamError(f"参数 {param} 必须为布尔值", param=param)


def _parse_optional_positive_int(raw: str | None, *, param: str) -> int | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise RequestParamError(f"参数 {param} 必须是整数", param=param) from exc
    if value < 1:
        raise RequestParamError(f"参数 {param} 不能小于 1", param=param)
    return value


@bp.get("/projects/<int:project_id>/sources")
@login_required
def list_project_sources(project_id):
    """List uploaded source-code and test-environment snapshots for a project."""
    project, role = _project_and_role(project_id, "source.view")
    kind = arg_str("kind", None, allowed=ProjectSource.SOURCE_KINDS)
    active_raw = arg_str("active_only", "", allowed=("", "0", "1", "true", "false"))
    active_only = active_raw in ("1", "true")
    payload = project_source_service.list_sources(
        project_id,
        kind=kind,
        active_only=active_only,
    )
    payload["can_upload"] = permissions.can(
        "source.upload",
        role,
        is_system_admin=bool(g.user.is_system_admin),
    )
    payload["can_delete"] = permissions.can(
        "source.delete",
        role,
        is_system_admin=bool(g.user.is_system_admin),
    )
    payload["project_editable"] = bool(project.is_editable)
    return ok(payload)


@bp.get("/projects/<int:project_id>/sources/<int:source_id>")
@login_required
def get_project_source(project_id, source_id):
    """Return metadata and file summary for one uploaded source snapshot."""
    _project_and_role(project_id, "source.view")
    row = project_source_service.get_source(project_id, source_id)
    return ok({"source": row.to_dict()})


@bp.post("/projects/<int:project_id>/sources/upload")
@login_required
def upload_project_source(project_id):
    """Upload a source-code or test-environment .zip archive or folder."""
    project, _ = _project_and_role(project_id, "source.upload")
    locked = _require_editable(project)
    if locked is not None:
        return locked

    kind = request.form.get("kind", "")
    name = request.form.get("name", "")
    version = request.form.get("version", "")
    note = request.form.get("note", "")
    folder_name = request.form.get("folder_name", "")
    activate = _parse_bool_flag(request.form.get("activate"), default=True, param="activate")
    parent_id = _parse_optional_positive_int(request.form.get("parent_id"), param="parent_id")
    archive = request.files.get("archive")
    files = request.files.getlist("files")
    paths = request.form.getlist("paths")

    created = project_source_service.upload_source(
        project_id,
        kind=kind,
        user_id=g.user.id,
        archive=archive,
        files=files,
        paths=paths or None,
        name=name,
        version=version,
        note=note,
        activate=activate,
        parent_id=parent_id,
        folder_name=folder_name,
        client_ip=_client_ip(),
    )
    return ok({"source": created}, status=201)


@bp.patch("/projects/<int:project_id>/sources/<int:source_id>")
@login_required
def update_project_source(project_id, source_id):
    """Update display name, version tag, or release note of a source revision."""
    project, _ = _project_and_role(project_id, "source.upload")
    locked = _require_editable(project)
    if locked is not None:
        return locked
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return err("BAD_REQUEST", "请求必须是 JSON 对象", status=400)
    updated = project_source_service.update_source(
        project_id,
        source_id,
        user_id=g.user.id,
        name=body.get("name") if "name" in body else None,
        version=body.get("version") if "version" in body else None,
        note=body.get("note") if "note" in body else None,
        client_ip=_client_ip(),
    )
    return ok({"source": updated})


@bp.post("/projects/<int:project_id>/sources/<int:source_id>/activate")
@login_required
def activate_project_source(project_id, source_id):
    """Set one source revision as the active revision for its category."""
    project, _ = _project_and_role(project_id, "source.upload")
    locked = _require_editable(project)
    if locked is not None:
        return locked
    activated = project_source_service.activate_source(
        project_id,
        source_id,
        user_id=g.user.id,
        client_ip=_client_ip(),
    )
    return ok({"source": activated})


@bp.delete("/projects/<int:project_id>/sources/<int:source_id>")
@login_required
def delete_project_source(project_id, source_id):
    """Delete an uploaded source revision and its stored files."""
    project, _ = _project_and_role(project_id, "source.delete")
    locked = _require_editable(project)
    if locked is not None:
        return locked
    removed = project_source_service.delete_source(
        project_id,
        source_id,
        user_id=g.user.id,
        client_ip=_client_ip(),
    )
    return ok({"removed": removed})


@bp.get("/projects/<int:project_id>/sources/<int:source_id>/download")
@login_required
def download_project_source(project_id, source_id):
    """Download the stored .zip archive for one source revision."""
    _project_and_role(project_id, "source.view")
    _row, bundle_path, download_name = project_source_service.archive_path_for_download(
        project_id, source_id
    )
    return send_file(
        bundle_path,
        mimetype="application/zip",
        as_attachment=True,
        download_name=download_name,
    )


@bp.get("/projects/<int:project_id>/sources/<int:source_id>/tree")
@login_required
def browse_project_source_tree(project_id, source_id):
    """List directory entries inside one uploaded source snapshot."""
    _project_and_role(project_id, "source.view")
    path = request.args.get("path", "")
    if len(path) > 4096:
        raise RequestParamError("参数 path 过长", param="path")
    return ok(project_source_service.browse_tree(project_id, source_id, path))


@bp.get("/projects/<int:project_id>/sources/<int:source_id>/file")
@login_required
def read_project_source_file(project_id, source_id):
    """Read a bounded line range from one file inside a source snapshot."""
    _project_and_role(project_id, "source.view")
    path = request.args.get("path", "")
    if len(path) > 4096:
        raise RequestParamError("参数 path 过长", param="path")
    start_line = arg_int("start_line", 1, minimum=1, maximum=10_000_000)
    end_line = arg_int("end_line", None, minimum=1, maximum=10_000_000)
    return ok(
        project_source_service.read_file(
            project_id,
            source_id,
            path,
            start_line=start_line,
            end_line=end_line,
        )
    )


@bp.get("/projects/<int:project_id>/sources/<int:source_id>/search")
@login_required
def search_project_source(project_id, source_id):
    """Search filenames or bounded text content inside one source snapshot."""
    _project_and_role(project_id, "source.view")
    query_text = request.args.get("q", "")
    mode = arg_str("mode", "content", allowed=("content", "name"))
    glob = request.args.get("glob", "")
    limit = arg_int("limit", 100, minimum=1, maximum=200)
    return ok(
        project_source_service.search_source(
            project_id,
            source_id,
            query_text,
            mode=mode,
            glob=glob,
            limit=limit,
        )
    )
