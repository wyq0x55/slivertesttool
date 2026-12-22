"""Hardened storage, versioning, browsing, and search for project source trees."""

from __future__ import annotations

import datetime as _dt
import fnmatch
import hashlib
import os
import re
import secrets
import shutil
import stat
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath, PureWindowsPath

from flask import current_app
from sqlalchemy import func
from werkzeug.datastructures import FileStorage

from ..extensions import db
from ..models import Project, ProjectSource
from .lanmatrix import audit
from .lanmatrix.errors import ServiceError
from .run_evidence_service import EvidenceError, _reparse_component, checked_path, validate_segment

_BAD_PART = re.compile(r'[<>:"|?*\x00-\x1f]')
_DEFAULT_VERSION_RE = re.compile(r"^[A-Za-z0-9._\-+]{1,64}$")
_ZIP_STAMP = (2020, 1, 1, 0, 0, 0)

_MAX_MEMBERS = 25_000
_MAX_TREE_ENTRIES = 2_000
_MAX_PREVIEW_BYTES = 512 * 1024
_DEFAULT_READ_LINES = 400
_MAX_READ_LINES = 1_000
_MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024
_MAX_SEARCH_HITS = 200
_CHUNK_BYTES = 1024 * 1024

_BUILD_NAMES = {"makefile", "cmakelists.txt", "gnumakefile"}
_BUILD_EXTS = {".bat", ".cmd", ".ps1", ".sh", ".mk", ".vcxproj", ".sln"}
_SPEC_EXTS = {".docx", ".xlsx", ".xls", ".pdf", ".md"}
_C_EXTS = {".c", ".cpp", ".cc", ".cxx"}
_HEADER_EXTS = {".h", ".hpp", ".hh", ".hxx"}


def _upload_limit() -> int:
    raw = current_app.config.get("MAX_UPLOAD_BYTES") or (512 * 1024 * 1024)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 512 * 1024 * 1024


def _extracted_limit() -> int:
    raw = current_app.config.get("MAX_SOURCE_EXTRACTED_BYTES") or (1024 * 1024 * 1024)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1024 * 1024 * 1024


def _sources_base() -> Path:
    raw = current_app.config.get("SOURCE_DIR")
    if not raw:
        workspace = current_app.config.get("WORKSPACE_DIR")
        if not workspace:
            raise ServiceError("未配置源码存储目录，无法操作项目源码。", code="VALIDATION_ERROR")
        raw = Path(os.path.abspath(workspace)) / "project_sources"
    base = Path(os.path.abspath(raw))
    try:
        checked_path(base, base, exists=False)
    except EvidenceError as exc:
        raise ServiceError("源码存储根目录无效。", code="VALIDATION_ERROR") from exc
    return base


def project_sources_root(project_id: int, *, create: bool = False) -> Path:
    """Return the isolated per-project directory for uploaded source snapshots."""
    base = _sources_base()
    sandbox = base / f"p{int(project_id)}"
    try:
        checked_path(base, sandbox, exists=False)
    except EvidenceError as exc:
        raise ServiceError("项目源码目录无效。", code="VALIDATION_ERROR") from exc
    if create:
        sandbox.mkdir(parents=True, exist_ok=True)
    return sandbox


def _revision_dir(row: ProjectSource, *, exists: bool = True) -> Path:
    root = project_sources_root(row.project_id, create=False)
    try:
        key = validate_segment(row.storage_key)
        return checked_path(root, root / key, exists=exists)
    except EvidenceError as exc:
        raise ServiceError("源码版本目录不可访问。", code="NOT_FOUND") from exc


def validate_kind(kind: str | None) -> str:
    value = (kind or "").strip()
    if value not in ProjectSource.SOURCE_KINDS:
        raise ServiceError(
            "不支持的源码类别，可选值：" + "、".join(ProjectSource.SOURCE_KINDS),
            code="VALIDATION_ERROR",
        )
    return value


def _validate_version(version: str | None) -> str:
    value = (version or "").strip()
    if not value:
        return ""
    pattern = current_app.config.get("LM_MODEL_VERSION_PATTERN") or _DEFAULT_VERSION_RE.pattern
    if not re.fullmatch(pattern, value):
        raise ServiceError(
            "版本号只能包含字母、数字、点、下划线、连字符和加号（最多 64 个字符）。",
            code="VALIDATION_ERROR",
        )
    return value


def _validate_name(name: str | None, fallback: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", (name or "").strip()).strip()
    target = cleaned or fallback
    if not target:
        raise ServiceError("请填写名称。", code="VALIDATION_ERROR")
    if len(target) > 120:
        raise ServiceError("名称长度不能超过 120 个字符。", code="VALIDATION_ERROR")
    return target


def _validate_note(note: str | None) -> str:
    value = (note or "").replace("\x00", "").strip()
    if len(value) > 4000:
        raise ServiceError("说明长度不能超过 4000 个字符。", code="VALIDATION_ERROR")
    return value


def _member_relative(raw: str, *, allow_empty: bool = False) -> Path | None:
    normalized = (raw or "").replace("\\", "/").strip()
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ServiceError(f"路径不能为绝对路径：{raw}", code="VALIDATION_ERROR")
    parts: list[str] = []
    for part in normalized.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ServiceError(f"路径包含非法的上级目录引用：{raw}", code="VALIDATION_ERROR")
        if (
            _BAD_PART.search(part)
            or part.endswith((" ", "."))
            or PureWindowsPath(part).is_reserved()
        ):
            raise ServiceError(f"路径包含不安全字符或保留名称：{raw}", code="VALIDATION_ERROR")
        parts.append(part)
    if not parts:
        if allow_empty:
            return None
        raise ServiceError(f"路径不能为空：{raw}", code="VALIDATION_ERROR")
    return Path(*parts)


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def _stream_zip_to_disk(storage: FileStorage, bundle_path: Path, limit: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    try:
        storage.stream.seek(0)
    except Exception:  # noqa: BLE001
        pass
    with bundle_path.open("wb") as target:
        while True:
            block = storage.stream.read(min(_CHUNK_BYTES, limit - total + 1))
            if not block:
                break
            total += len(block)
            if total > limit:
                raise ServiceError("上传的压缩包超过大小限制。", code="VALIDATION_ERROR")
            digest.update(block)
            target.write(block)
    if total == 0:
        raise ServiceError("请上传非空的压缩包文件。", code="VALIDATION_ERROR")
    return digest.hexdigest(), total


def _unpack_zip_archive(bundle_path: Path, tree_dir: Path, limit: int) -> tuple[int, int]:
    try:
        with zipfile.ZipFile(bundle_path, "r") as archive:
            members = archive.infolist()
            if len(members) > _MAX_MEMBERS:
                raise ServiceError("压缩包内文件或目录数量超过上限。", code="VALIDATION_ERROR")
            count = 0
            written_total = 0
            seen_files: set[str] = set()
            for info in members:
                if _is_zip_symlink(info):
                    raise ServiceError("压缩包不能包含符号链接。", code="VALIDATION_ERROR")
                if info.flag_bits & 0x1:
                    raise ServiceError("暂不支持加密的压缩包。", code="VALIDATION_ERROR")
                relative = _member_relative(info.orig_filename, allow_empty=True)
                if relative is None:
                    continue
                destination = tree_dir / relative
                try:
                    checked_path(tree_dir, destination, exists=False)
                except EvidenceError as exc:
                    raise ServiceError("压缩包包含越界路径。", code="VALIDATION_ERROR") from exc
                if info.filename.endswith(("/", "\\")):
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                key = relative.as_posix().casefold()
                if key in seen_files:
                    raise ServiceError(
                        f"压缩包内存在重复文件路径：{info.filename}",
                        code="VALIDATION_ERROR",
                    )
                seen_files.add(key)
                if info.file_size > limit or written_total + max(0, info.file_size) > limit:
                    raise ServiceError("解压后的文件总大小超过限制。", code="VALIDATION_ERROR")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as source, destination.open("xb") as target:
                    while True:
                        block = source.read(min(_CHUNK_BYTES, limit - written_total + 1))
                        if not block:
                            break
                        written_total += len(block)
                        if written_total > limit:
                            raise ServiceError("解压后的文件总大小超过限制。", code="VALIDATION_ERROR")
                        target.write(block)
                count += 1
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        if isinstance(exc, ServiceError):
            raise
        raise ServiceError("源码压缩包无法读取或格式无效。", code="VALIDATION_ERROR") from exc
    if count == 0:
        raise ServiceError("压缩包内没有有效文件。", code="VALIDATION_ERROR")
    return count, written_total


def _stage_zip(archive: FileStorage, staging_dir: Path, upload_limit: int, extracted_limit: int) -> dict:
    raw_name = PureWindowsPath(archive.filename or "").name
    if not raw_name.lower().endswith(".zip"):
        raise ServiceError("压缩包上传仅支持 .zip 格式。", code="VALIDATION_ERROR")
    bundle_path = staging_dir / "bundle.zip"
    tree_dir = staging_dir / "tree"
    tree_dir.mkdir(parents=True, exist_ok=True)
    archive_sha256, archive_bytes = _stream_zip_to_disk(archive, bundle_path, upload_limit)
    file_count, total_bytes = _unpack_zip_archive(bundle_path, tree_dir, extracted_limit)
    return {
        "upload_mode": "zip",
        "source_filename": raw_name[:255],
        "archive_sha256": archive_sha256,
        "archive_bytes": archive_bytes,
        "file_count": file_count,
        "total_bytes": total_bytes,
        "tree_dir": tree_dir,
    }


def _stage_folder(
    files: list[FileStorage],
    paths: list[str] | None,
    staging_dir: Path,
    upload_limit: int,
    extracted_limit: int,
    folder_name: str,
) -> dict:
    if not files:
        raise ServiceError("请至少选择一个文件上传。", code="VALIDATION_ERROR")
    if len(files) > _MAX_MEMBERS:
        raise ServiceError("上传目录包含的文件数量超过上限。", code="VALIDATION_ERROR")
    rel_inputs = list(paths) if paths else [str(getattr(f, "filename", "") or "") for f in files]
    if len(rel_inputs) != len(files):
        raise ServiceError("上传文件与相对路径数量不匹配。", code="VALIDATION_ERROR")

    tree_dir = staging_dir / "tree"
    tree_dir.mkdir(parents=True, exist_ok=True)
    seen_files: set[str] = set()
    written_total = 0
    stored_paths: list[Path] = []

    for storage, rel_raw in zip(files, rel_inputs):
        relative = _member_relative(rel_raw, allow_empty=False)
        assert relative is not None
        key = relative.as_posix().casefold()
        if key in seen_files:
            raise ServiceError(f"目录中存在重复文件路径：{rel_raw}", code="VALIDATION_ERROR")
        seen_files.add(key)
        destination = tree_dir / relative
        try:
            checked_path(tree_dir, destination, exists=False)
        except EvidenceError as exc:
            raise ServiceError("上传目录包含越界路径。", code="VALIDATION_ERROR") from exc
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            storage.stream.seek(0)
        except Exception:  # noqa: BLE001
            pass
        with destination.open("xb") as target:
            while True:
                block = storage.stream.read(min(_CHUNK_BYTES, extracted_limit - written_total + 1))
                if not block:
                    break
                written_total += len(block)
                if written_total > extracted_limit:
                    raise ServiceError("上传目录的总大小超过限制。", code="VALIDATION_ERROR")
                target.write(block)
        stored_paths.append(relative)

    bundle_path = staging_dir / "bundle.zip"
    with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for rel in sorted(stored_paths, key=lambda p: p.as_posix()):
            info = zipfile.ZipInfo(rel.as_posix(), date_time=_ZIP_STAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, (tree_dir / rel).read_bytes())

    archive_bytes = bundle_path.stat().st_size
    if archive_bytes > upload_limit:
        raise ServiceError("打包后的压缩包超过大小限制。", code="VALIDATION_ERROR")
    digest = hashlib.sha256()
    with bundle_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_BYTES), b""):
            digest.update(chunk)

    fallback_name = PureWindowsPath(folder_name).name if folder_name else stored_paths[0].parts[0]
    return {
        "upload_mode": "folder",
        "source_filename": (fallback_name or "folder")[:255],
        "archive_sha256": digest.hexdigest(),
        "archive_bytes": archive_bytes,
        "file_count": len(stored_paths),
        "total_bytes": written_total,
        "tree_dir": tree_dir,
    }


def _build_manifest(tree_dir: Path) -> dict:
    top_entries: list[dict[str, str]] = []
    with os.scandir(tree_dir) as children:
        for entry in children:
            if _reparse_component(entry.path):
                continue
            if entry.is_dir(follow_symlinks=False):
                top_entries.append({"name": entry.name, "type": "directory"})
            elif entry.is_file(follow_symlinks=False):
                top_entries.append({"name": entry.name, "type": "file"})
    top_entries.sort(key=lambda item: (item["type"] != "directory", item["name"].lower()))

    ext_counts: Counter[str] = Counter()
    sbs_files: list[str] = []
    sil_files: list[str] = []
    build_scripts: list[str] = []
    spec_files: list[str] = []
    c_files = 0
    header_files = 0

    for current_root, dirs, filenames in os.walk(tree_dir, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs if not _reparse_component(os.path.join(current_root, d))
        )
        root_path = Path(current_root)
        for filename in sorted(filenames):
            full_path = root_path / filename
            if _reparse_component(full_path):
                continue
            rel = full_path.relative_to(tree_dir).as_posix()
            lower_name = filename.lower()
            suffix = Path(lower_name).suffix
            ext_counts[suffix or "(none)"] += 1
            if suffix == ".sbs" and len(sbs_files) < 50:
                sbs_files.append(rel)
            elif suffix == ".sil" and len(sil_files) < 20:
                sil_files.append(rel)
            if (lower_name in _BUILD_NAMES or suffix in _BUILD_EXTS) and len(build_scripts) < 50:
                build_scripts.append(rel)
            if suffix in _SPEC_EXTS and len(spec_files) < 50:
                spec_files.append(rel)
            if suffix in _C_EXTS:
                c_files += 1
            elif suffix in _HEADER_EXTS:
                header_files += 1

    return {
        "top_entries": top_entries[:64],
        "extensions": dict(ext_counts.most_common(24)),
        "highlights": {
            "sbs_files": sbs_files,
            "sil_files": sil_files,
            "build_scripts": build_scripts,
            "spec_files": spec_files,
            "c_files": c_files,
            "header_files": header_files,
        },
    }


def _active_by_kind(project_id: int) -> dict[str, dict | None]:
    active_rows = (
        ProjectSource.query.filter_by(project_id=project_id, is_active=True)
        .order_by(ProjectSource.id.desc())
        .all()
    )
    by_kind: dict[str, dict | None] = {kind: None for kind in ProjectSource.SOURCE_KINDS}
    for row in active_rows:
        if row.kind in by_kind and by_kind[row.kind] is None:
            by_kind[row.kind] = row.to_dict()
    return by_kind


def list_sources(
    project_id: int,
    *,
    kind: str | None = None,
    active_only: bool = False,
) -> dict:
    query = ProjectSource.query.filter_by(project_id=project_id)
    if kind:
        query = query.filter_by(kind=validate_kind(kind))
    if active_only:
        query = query.filter_by(is_active=True)
    rows = query.order_by(ProjectSource.created_at.desc(), ProjectSource.id.desc()).all()
    return {
        "sources": [row.to_dict() for row in rows],
        "active_by_kind": _active_by_kind(project_id),
        "kinds": list(ProjectSource.SOURCE_KINDS),
    }


def get_source(project_id: int, source_id: int) -> ProjectSource:
    row = ProjectSource.query.filter_by(id=source_id, project_id=project_id).first()
    if row is None:
        raise ServiceError("未找到指定的源码或测试环境版本。", code="NOT_FOUND")
    return row


def upload_source(
    project_id: int,
    *,
    kind: str,
    user_id: int,
    archive: FileStorage | None = None,
    files: list[FileStorage] | None = None,
    paths: list[str] | None = None,
    name: str = "",
    version: str = "",
    note: str = "",
    activate: bool = True,
    parent_id: int | None = None,
    folder_name: str = "",
    client_ip: str | None = None,
) -> dict:
    """Validate, stage, index, and commit a new project source revision."""
    clean_kind = validate_kind(kind)
    clean_version = _validate_version(version)
    clean_note = _validate_note(note)

    has_archive = archive is not None and bool(getattr(archive, "filename", ""))
    file_list = [f for f in (files or []) if getattr(f, "filename", "")]
    has_files = bool(file_list)
    if has_archive == has_files:
        raise ServiceError(
            "请选择上传 .zip 压缩包或选择一个本地文件夹。",
            code="VALIDATION_ERROR",
        )

    project = db.session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise ServiceError("项目不存在。", code="NOT_FOUND")
    if not project.is_editable:
        raise ServiceError("项目当前不可编辑，无法上传源码或测试环境。", code="PROJECT_LOCKED")

    root = project_sources_root(project_id, create=True)
    storage_key = f"{clean_kind}_{secrets.token_hex(8)}"
    staging_dir = checked_path(root, root / storage_key, exists=False)
    staging_dir.mkdir(parents=True, exist_ok=False)

    try:
        upload_limit = _upload_limit()
        extracted_limit = _extracted_limit()
        if has_archive:
            assert archive is not None
            staged = _stage_zip(archive, staging_dir, upload_limit, extracted_limit)
            default_name = Path(staged["source_filename"]).stem or clean_kind
        else:
            staged = _stage_folder(
                file_list, paths, staging_dir, upload_limit, extracted_limit, folder_name
            )
            default_name = folder_name or staged["source_filename"] or clean_kind

        clean_name = _validate_name(name, default_name)
        manifest = _build_manifest(staged["tree_dir"])

        locked_project = Project.query.filter_by(id=project_id, deleted_at=None).with_for_update().first()
        if locked_project is None:
            raise ServiceError("项目不存在。", code="NOT_FOUND")
        if not locked_project.is_editable:
            raise ServiceError("项目当前不可编辑，无法上传源码或测试环境。", code="PROJECT_LOCKED")

        resolved_parent_id: int | None = None
        if parent_id is not None:
            parent_row = ProjectSource.query.filter_by(
                id=parent_id, project_id=project_id, kind=clean_kind
            ).first()
            if parent_row is None:
                raise ServiceError("指定的父版本不存在或与当前类别不匹配。", code="VALIDATION_ERROR")
            resolved_parent_id = parent_row.id
        else:
            current_active = (
                ProjectSource.query.filter_by(
                    project_id=project_id, kind=clean_kind, is_active=True
                ).first()
            )
            if current_active is not None:
                resolved_parent_id = current_active.id

        max_rev = (
            db.session.query(func.max(ProjectSource.revision))
            .filter_by(project_id=project_id, kind=clean_kind)
            .scalar()
        ) or 0
        next_revision = int(max_rev) + 1

        if activate:
            (
                ProjectSource.query.filter_by(
                    project_id=project_id, kind=clean_kind, is_active=True
                ).update({"is_active": False}, synchronize_session=False)
            )
            db.session.flush()

        row = ProjectSource(
            project_id=project_id,
            kind=clean_kind,
            revision=next_revision,
            name=clean_name,
            version=clean_version,
            note=clean_note,
            source_filename=staged["source_filename"],
            upload_mode=staged["upload_mode"],
            storage_key=storage_key,
            archive_sha256=staged["archive_sha256"],
            archive_bytes=staged["archive_bytes"],
            file_count=staged["file_count"],
            total_bytes=staged["total_bytes"],
            editable=ProjectSource.EDITABLE_BY_KIND[clean_kind],
            is_active=bool(activate),
            parent_id=resolved_parent_id,
            manifest=manifest,
            created_by=user_id,
            created_at=_dt.datetime.now(_dt.timezone.utc),
        )
        db.session.add(row)
        db.session.flush()
        audit.record(
            "source.upload",
            actor_id=user_id,
            object_type="project_source",
            object_id=row.id,
            project_id=project_id,
            new_value={
                "id": row.id,
                "kind": row.kind,
                "revision": row.revision,
                "name": row.name,
                "version": row.version,
                "file_count": row.file_count,
                "archive_sha256": row.archive_sha256,
                "is_active": row.is_active,
            },
            client_ip=client_ip,
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return row.to_dict()


def update_source(
    project_id: int,
    source_id: int,
    *,
    user_id: int,
    name: str | None = None,
    version: str | None = None,
    note: str | None = None,
    client_ip: str | None = None,
) -> dict:
    project = Project.query.filter_by(id=project_id, deleted_at=None).with_for_update().first()
    if project is None:
        raise ServiceError("项目不存在。", code="NOT_FOUND")
    if not project.is_editable:
        raise ServiceError("项目当前不可编辑。", code="PROJECT_LOCKED")
    row = get_source(project_id, source_id)
    before = {"name": row.name, "version": row.version, "note": row.note}
    if name is not None:
        row.name = _validate_name(name, "")
    if version is not None:
        row.version = _validate_version(version)
    if note is not None:
        row.note = _validate_note(note)
    after = {"name": row.name, "version": row.version, "note": row.note}
    audit.record(
        "source.update",
        actor_id=user_id,
        object_type="project_source",
        object_id=row.id,
        project_id=project_id,
        old_value=before,
        new_value=after,
        client_ip=client_ip,
    )
    db.session.commit()
    return row.to_dict()


def activate_source(
    project_id: int,
    source_id: int,
    *,
    user_id: int,
    client_ip: str | None = None,
) -> dict:
    project = Project.query.filter_by(id=project_id, deleted_at=None).with_for_update().first()
    if project is None:
        raise ServiceError("项目不存在。", code="NOT_FOUND")
    if not project.is_editable:
        raise ServiceError("项目当前不可编辑。", code="PROJECT_LOCKED")
    row = get_source(project_id, source_id)
    prev_active = (
        ProjectSource.query.filter_by(
            project_id=project_id, kind=row.kind, is_active=True
        ).first()
    )
    prev_id = prev_active.id if prev_active is not None else None
    if not row.is_active:
        (
            ProjectSource.query.filter_by(
                project_id=project_id, kind=row.kind, is_active=True
            ).update({"is_active": False}, synchronize_session=False)
        )
        db.session.flush()
        row.is_active = True
    audit.record(
        "source.activate",
        actor_id=user_id,
        object_type="project_source",
        object_id=row.id,
        project_id=project_id,
        old_value={"active_source_id": prev_id},
        new_value={"active_source_id": row.id, "kind": row.kind, "revision": row.revision},
        client_ip=client_ip,
    )
    db.session.commit()
    return row.to_dict()


def delete_source(
    project_id: int,
    source_id: int,
    *,
    user_id: int,
    client_ip: str | None = None,
) -> dict:
    project = Project.query.filter_by(id=project_id, deleted_at=None).with_for_update().first()
    if project is None:
        raise ServiceError("项目不存在。", code="NOT_FOUND")
    if not project.is_editable:
        raise ServiceError("项目当前不可编辑。", code="PROJECT_LOCKED")
    row = get_source(project_id, source_id)
    snapshot = row.to_dict(include_manifest=False)
    try:
        storage_dir = _revision_dir(row, exists=False)
    except ServiceError:
        storage_dir = None

    # Clear child parent_id references in Python before deletion so SQLite tests
    # behave identically to PostgreSQL ON DELETE SET NULL.
    ProjectSource.query.filter_by(project_id=project_id, parent_id=row.id).update(
        {"parent_id": None}, synchronize_session=False
    )
    db.session.delete(row)
    audit.record(
        "source.delete",
        actor_id=user_id,
        object_type="project_source",
        object_id=source_id,
        project_id=project_id,
        old_value=snapshot,
        client_ip=client_ip,
    )
    db.session.commit()
    if storage_dir is not None:
        shutil.rmtree(storage_dir, ignore_errors=True)
    return snapshot


def archive_path_for_download(project_id: int, source_id: int) -> tuple[ProjectSource, Path, str]:
    row = get_source(project_id, source_id)
    rev_dir = _revision_dir(row, exists=True)
    try:
        bundle_path = checked_path(rev_dir, rev_dir / "bundle.zip", exists=True)
    except EvidenceError as exc:
        raise ServiceError("压缩包文件不存在或已损坏。", code="NOT_FOUND") from exc
    if not bundle_path.is_file():
        raise ServiceError("压缩包文件不存在。", code="NOT_FOUND")
    safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", row.name).strip(" .") or row.kind
    download_name = f"{safe_base}_{row.kind}_r{row.revision}.zip"
    return row, bundle_path, download_name


def _tree_root(project_id: int, source_id: int) -> Path:
    row = get_source(project_id, source_id)
    rev_dir = _revision_dir(row, exists=True)
    try:
        tree_dir = checked_path(rev_dir, rev_dir / "tree", exists=True)
    except EvidenceError as exc:
        raise ServiceError("源码目录不存在。", code="NOT_FOUND") from exc
    if not tree_dir.is_dir():
        raise ServiceError("源码目录不存在。", code="NOT_FOUND")
    return tree_dir


def browse_tree(project_id: int, source_id: int, rel_path: str = "") -> dict:
    tree_dir = _tree_root(project_id, source_id)
    relative = _member_relative(rel_path, allow_empty=True)
    target = tree_dir if relative is None else (tree_dir / relative)
    try:
        resolved = checked_path(tree_dir, target, exists=True)
    except EvidenceError as exc:
        raise ServiceError("请求的目录不存在或越界。", code="NOT_FOUND") from exc
    if not resolved.is_dir():
        raise ServiceError("请求的路径不是目录。", code="VALIDATION_ERROR")

    entries: list[dict] = []
    with os.scandir(resolved) as items:
        for item in items:
            if _reparse_component(item.path):
                continue
            item_rel = Path(item.path).relative_to(tree_dir).as_posix()
            if item.is_dir(follow_symlinks=False):
                entries.append({"name": item.name, "path": item_rel, "type": "directory", "size_bytes": 0})
            elif item.is_file(follow_symlinks=False):
                try:
                    size = item.stat(follow_symlinks=False).st_size
                except OSError:
                    size = 0
                entries.append({"name": item.name, "path": item_rel, "type": "file", "size_bytes": size})

    entries.sort(key=lambda entry: (entry["type"] != "directory", entry["name"].lower()))
    current_rel = "" if resolved == tree_dir else resolved.relative_to(tree_dir).as_posix()
    parent_rel = "" if not current_rel else (
        "" if "/" not in current_rel else current_rel.rsplit("/", 1)[0]
    )
    return {
        "source_id": source_id,
        "path": current_rel,
        "parent": parent_rel if current_rel else None,
        "entries": entries[:_MAX_TREE_ENTRIES],
        "truncated": len(entries) > _MAX_TREE_ENTRIES,
    }


def _decode_text_bytes(raw: bytes) -> tuple[str, str]:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace"), "utf-8-sig"
    # Trim up to 3 trailing bytes when a bounded preview cuts a multibyte char.
    for candidate_bytes in (raw, raw[:-1], raw[:-2], raw[:-3]):
        if not candidate_bytes and raw:
            continue
        try:
            return candidate_bytes.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            pass
    for candidate_bytes in (raw, raw[:-1]):
        if not candidate_bytes and raw:
            continue
        try:
            return candidate_bytes.decode("cp932"), "cp932"
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", errors="replace"), "utf-8"


def read_file(
    project_id: int,
    source_id: int,
    rel_path: str,
    *,
    start_line: int = 1,
    end_line: int | None = None,
) -> dict:
    tree_dir = _tree_root(project_id, source_id)
    relative = _member_relative(rel_path, allow_empty=False)
    assert relative is not None
    try:
        resolved = checked_path(tree_dir, tree_dir / relative, exists=True)
    except EvidenceError as exc:
        raise ServiceError("请求的文件不存在或越界。", code="NOT_FOUND") from exc
    if not resolved.is_file():
        raise ServiceError("请求的路径不是普通文件。", code="VALIDATION_ERROR")

    if start_line < 1:
        raise ServiceError("start_line 不能小于 1。", code="VALIDATION_ERROR")
    effective_end = start_line + _DEFAULT_READ_LINES - 1 if end_line is None else end_line
    if effective_end < start_line:
        raise ServiceError("end_line 不能小于 start_line。", code="VALIDATION_ERROR")
    effective_end = min(effective_end, start_line + _MAX_READ_LINES - 1)

    size_bytes = resolved.stat().st_size
    with resolved.open("rb") as handle:
        raw = handle.read(_MAX_PREVIEW_BYTES + 1)
    file_truncated = len(raw) > _MAX_PREVIEW_BYTES
    preview_raw = raw[:_MAX_PREVIEW_BYTES]
    posix_path = resolved.relative_to(tree_dir).as_posix()

    if b"\x00" in preview_raw[:8192]:
        return {
            "source_id": source_id,
            "path": posix_path,
            "binary": True,
            "size_bytes": size_bytes,
            "encoding": None,
            "total_lines": 0,
            "start_line": 1,
            "end_line": 0,
            "truncated": False,
            "file_truncated": file_truncated,
            "content": "",
        }

    text_body, encoding = _decode_text_bytes(preview_raw)
    lines = text_body.splitlines()
    total_lines = len(lines)
    if total_lines == 0 or start_line > total_lines:
        sliced: list[str] = []
        actual_start = min(start_line, max(1, total_lines))
        actual_end = 0 if total_lines == 0 or start_line > total_lines else actual_start
    else:
        actual_start = start_line
        actual_end = min(effective_end, total_lines)
        sliced = lines[actual_start - 1 : actual_end]

    return {
        "source_id": source_id,
        "path": posix_path,
        "binary": False,
        "size_bytes": size_bytes,
        "encoding": encoding,
        "total_lines": total_lines,
        "start_line": actual_start,
        "end_line": actual_end,
        "truncated": actual_end < total_lines or file_truncated,
        "file_truncated": file_truncated,
        "content": "\n".join(sliced),
    }


def _glob_matches(rel_posix: str, pattern: str) -> bool:
    if not pattern:
        return True
    pat = pattern.replace("\\", "/").strip().lower()
    if "/" in pat:
        return fnmatch.fnmatchcase(rel_posix.lower(), pat)
    return fnmatch.fnmatchcase(PurePosixPath(rel_posix).name.lower(), pat) or fnmatch.fnmatchcase(
        rel_posix.lower(), pat
    )


def search_source(
    project_id: int,
    source_id: int,
    query: str,
    *,
    mode: str = "content",
    glob: str = "",
    limit: int = 100,
) -> dict:
    needle = (query or "").strip()
    if not needle:
        raise ServiceError("请输入搜索关键词。", code="VALIDATION_ERROR")
    if len(needle) > 200:
        raise ServiceError("搜索关键词长度不能超过 200 个字符。", code="VALIDATION_ERROR")
    if mode not in ("content", "name"):
        raise ServiceError("mode 仅支持 content 或 name。", code="VALIDATION_ERROR")
    if len(glob) > 120:
        raise ServiceError("glob 过滤条件过长。", code="VALIDATION_ERROR")
    capped_limit = max(1, min(int(limit), _MAX_SEARCH_HITS))

    tree_dir = _tree_root(project_id, source_id)
    needle_cf = needle.casefold()
    matches: list[dict] = []
    truncated = False

    for current_root, dirs, filenames in os.walk(tree_dir, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs if not _reparse_component(os.path.join(current_root, d))
        )
        root_path = Path(current_root)
        for filename in sorted(filenames):
            full_path = root_path / filename
            if _reparse_component(full_path):
                continue
            rel = full_path.relative_to(tree_dir).as_posix()
            if not _glob_matches(rel, glob):
                continue
            if mode == "name":
                if needle_cf in rel.casefold():
                    matches.append({"path": rel, "line": None, "text": ""})
                    if len(matches) >= capped_limit:
                        truncated = True
                        break
                continue

            try:
                size = full_path.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            if size == 0 or size > _MAX_SEARCH_FILE_BYTES:
                continue
            try:
                raw = full_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:8192]:
                continue
            decoded, _ = _decode_text_bytes(raw)
            for line_no, line_text in enumerate(decoded.splitlines(), start=1):
                if needle_cf in line_text.casefold():
                    matches.append({"path": rel, "line": line_no, "text": line_text[:300]})
                    if len(matches) >= capped_limit:
                        truncated = True
                        break
            if truncated:
                break
        if truncated:
            break

    return {
        "source_id": source_id,
        "query": needle,
        "mode": mode,
        "glob": glob,
        "matches": matches,
        "truncated": truncated,
    }
