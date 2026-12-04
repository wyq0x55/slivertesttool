"""Store unit-test source uploaded by a client.

Distributed clients do not share the execution server's filesystem. A project
therefore keeps its Product/source tree and function index inside
``WORKSPACE_DIR/ut_sources/p<id>`` and points ``product_root`` / ``index_csv``
at that private copy. The rest of the pipeline keeps reading those two paths.
"""

from __future__ import annotations

import codecs
import csv
import json
import os
import re
import shutil
import stat
import zipfile
from collections.abc import Collection, Iterator
from contextlib import ExitStack, contextmanager
from io import TextIOWrapper
from pathlib import Path, PureWindowsPath
from tempfile import SpooledTemporaryFile, TemporaryDirectory, mkdtemp

from flask import current_app
from werkzeug.datastructures import FileStorage

from ...extensions import db
from ...models import Project, UtPipelineConfig
from ..lanmatrix import audit
from ..lanmatrix.errors import ServiceError
from ..run_evidence_service import EvidenceError, checked_path
from .bridge import BridgeError

_MAX_MEMBERS = 10_000
_MAX_INDEX_BYTES = 32 * 1024 * 1024
_BAD_PART = re.compile(r'[<>:"|?*\x00-\x1f]')
_META_NAME = "upload.json"
_REVISION_PREFIX = "upload-"


def _workspace() -> Path:
    raw = current_app.config.get("WORKSPACE_DIR")
    if not raw:
        raise ServiceError("未配置工作区，无法保存上传的源码。", code="VALIDATION_ERROR")
    return Path(os.path.abspath(raw))


def sandbox_for(project_id: int, *, create: bool) -> Path:
    """Per-project directory that holds uploaded source, never a shared drive."""
    root = _workspace()
    sandbox = root / "ut_sources" / f"p{int(project_id)}"
    try:
        checked_path(root, sandbox, exists=False)
    except EvidenceError as exc:
        raise ServiceError("项目源码目录无效。", code="VALIDATION_ERROR") from exc
    if create:
        sandbox.mkdir(parents=True, exist_ok=True)
    return sandbox


def _asset_revision(sandbox: Path, value: str, filename: str) -> Path | None:
    path = Path(value)
    if path.name != filename:
        return None
    parent = path.parent
    if parent == sandbox or (parent.parent == sandbox and parent.name.startswith(_REVISION_PREFIX)):
        return parent
    return None


def _read_meta(sandbox: Path, revision: Path | None) -> dict:
    if revision is None:
        return {}
    try:
        path = checked_path(sandbox, revision / _META_NAME, exists=True)
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def upload_status(config: UtPipelineConfig) -> dict | None:
    """Report metadata for the assets currently bound to the project."""
    try:
        sandbox = sandbox_for(config.project_id, create=False).resolve()
    except (OSError, ServiceError):
        return None
    source = _read_meta(sandbox, _asset_revision(sandbox, config.product_root, "source"))
    index = _read_meta(sandbox, _asset_revision(sandbox, config.index_csv, "index.csv"))
    if not source and not index:
        return None
    source_files = source.get("source_files")
    return {
        "source_name": str(source.get("source_name") or ""),
        "source_files": source_files if isinstance(source_files, int) else 0,
        "index_name": str(index.get("index_name") or ""),
    }


def _rebase_source(path: str, root: Path, row: int) -> str:
    original = PureWindowsPath(path.strip())
    parts = original.parts[1:] if original.anchor else original.parts
    lowered = [part.lower() for part in parts]
    if not parts or ".." in parts or any(_BAD_PART.search(part) for part in parts):
        raise BridgeError(f"索引 CSV 第 {row} 行包含无效的源码路径：{path}")

    product = next((offset for offset in range(len(parts) - 1)
                    if lowered[offset:offset + 2] == ["product", "src"]), None)
    if product is not None:
        native = parts[product + 1:]
        offsets = range(product + 1, product + 3)
    elif "soft" in lowered:
        marker = lowered.index("soft")
        native = parts[marker + 1:]
        offsets = range(marker, marker + 2)
    elif "src" in lowered:
        native = ()
        offsets = range(lowered.index("src") + 2)
    elif not original.anchor:
        native = ()
        offsets = range(1)
    else:
        raise BridgeError(f"索引 CSV 第 {row} 行无法定位上传的源码：{path}")

    if native:
        candidate = root.joinpath(*native).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return path

    matches = set()
    for offset in offsets:
        candidate = root.joinpath(*parts[offset:]).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            matches.add(candidate)
    if len(matches) > 1:
        raise BridgeError(f"索引 CSV 第 {row} 行对应多个已上传的源码文件：{path}")
    if matches:
        return f"Soft/{matches.pop().relative_to(root).as_posix()}"
    raise BridgeError(f"索引 CSV 第 {row} 行找不到对应的已上传源码：{path}")


@contextmanager
def bridge_inputs(project_id: int, index_csv: str, product_root: str,
                  *, functions: Collection[str] | None = None) -> Iterator[tuple[str, str]]:
    """Supply a bridge-compatible index and root for uploaded assets."""
    sandbox = _workspace() / "ut_sources" / f"p{project_id}"
    resolved = sandbox.resolve()
    source_revision = _asset_revision(resolved, product_root, "source")
    index_revision = _asset_revision(resolved, index_csv, "index.csv")
    if index_revision is None and (source_revision is None or not Path(index_csv).is_absolute()):
        yield index_csv, product_root
        return

    with TemporaryDirectory(prefix="ut-index-") as directory:
        temporary = Path(directory) / "index.csv"
        changed = False
        try:
            root = (checked_path(resolved, product_root, exists=True) if source_revision is not None
                    else Path(product_root))
            index = (checked_path(resolved, index_csv, exists=True) if index_revision is not None
                     else Path(index_csv))
            if source_revision is not None and not (root / "src").is_dir():
                wrappers = [child for child in root.iterdir() if child.is_dir()]
                product = root / "Product"
                if (product / "src").is_dir():
                    root = checked_path(root, product, exists=True)
                elif source_revision != resolved and len(wrappers) == 1:
                    wrapper = wrappers[0]
                    if wrapper.name.casefold() == "soft" or (wrapper / "src").is_dir():
                        root = checked_path(root, wrapper, exists=True)
            with (index.open("rb") as stream,
                  temporary.open("w", encoding="cp932", newline="") as target):
                changed = stream.read(len(codecs.BOM_UTF8)) == codecs.BOM_UTF8
                stream.seek(len(codecs.BOM_UTF8) if changed else 0)
                writer = csv.writer(target)
                encoding = "utf-8" if changed else "cp932"
                for row, values in enumerate(csv.reader(TextIOWrapper(stream, encoding=encoding, newline="")),
                                             start=1):
                    if (source_revision is not None and len(values) >= 5
                            and (functions is None or values[2].strip() in functions)):
                        rebased = _rebase_source(values[3], root, row)
                        changed |= rebased != values[3]
                        values[3] = rebased
                    writer.writerow(values)
        except (OSError, ValueError, csv.Error) as exc:
            raise BridgeError(f"无法处理上传的函数索引：{exc}") from exc
        yield str(temporary) if changed else index_csv, str(root)


def _limit() -> int:
    raw = current_app.config.get("MAX_UPLOAD_BYTES") or (512 * 1024 * 1024)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 512 * 1024 * 1024


def _read_limited(storage: FileStorage, limit: int, label: str) -> bytes:
    chunks = []
    total = 0
    while True:
        block = storage.stream.read(min(1024 * 1024, limit - total + 1))
        if not block:
            break
        total += len(block)
        if total > limit:
            raise ServiceError(f"{label}超过大小限制。", code="VALIDATION_ERROR")
        chunks.append(block)
    if total == 0:
        raise ServiceError(f"请上传非空的{label}。", code="VALIDATION_ERROR")
    return b"".join(chunks)


def _member_relative(name: str) -> Path | None:
    raw = (name or "").replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ServiceError("压缩包包含绝对路径。", code="VALIDATION_ERROR")
    parts = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if (_BAD_PART.search(part) or part.endswith((" ", "."))
                or PureWindowsPath(part).is_reserved()):
            raise ServiceError(f"压缩包包含不安全的路径：{name}", code="VALIDATION_ERROR")
        parts.append(part)
    if not parts:
        return None
    return Path(*parts)


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def _extract_zip(storage: FileStorage, staging: Path, limit: int) -> int:
    try:
        with ExitStack() as stack:
            stream = storage.stream
            if isinstance(stream, SpooledTemporaryFile):
                stream = stack.enter_context(os.fdopen(os.dup(stream.fileno()), "rb"))
            stream.seek(0, os.SEEK_END)
            if stream.tell() > limit:
                raise ServiceError("源码压缩包超过大小限制。", code="VALIDATION_ERROR")
            stream.seek(0)
            archive = stack.enter_context(zipfile.ZipFile(stream))
            return _extract_members(archive, staging, limit)
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise ServiceError("源码压缩包无法读取。", code="VALIDATION_ERROR") from exc


def _extract_members(archive: zipfile.ZipFile, staging: Path, limit: int) -> int:
    members = archive.infolist()
    if len(members) > _MAX_MEMBERS:
        raise ServiceError("压缩包内的文件或目录过多。", code="VALIDATION_ERROR")
    count = 0
    written_total = 0
    filenames = set()
    for info in members:
        if _is_symlink(info):
            raise ServiceError("压缩包不能包含符号链接。", code="VALIDATION_ERROR")
        relative = _member_relative(info.orig_filename)
        if relative is None:
            continue
        destination = staging / relative
        try:
            checked_path(staging, destination, exists=False)
        except EvidenceError as exc:
            raise ServiceError("压缩包包含越界路径。", code="VALIDATION_ERROR") from exc
        if info.filename.endswith(("/", "\\")):
            destination.mkdir(parents=True, exist_ok=True)
            continue
        key = relative.as_posix().casefold()
        if key in filenames:
            raise ServiceError(f"压缩包内的文件路径重复：{info.filename}", code="VALIDATION_ERROR")
        filenames.add(key)
        count += 1
        if info.file_size > limit or written_total + max(0, info.file_size) > limit:
            raise ServiceError("解压后的源码超过大小限制。", code="VALIDATION_ERROR")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(info, "r") as source, destination.open("xb") as target:
            while True:
                block = source.read(min(1024 * 1024, limit - written_total + 1))
                if not block:
                    break
                written_total += len(block)
                if written_total > limit:
                    raise ServiceError("解压后的源码超过大小限制。", code="VALIDATION_ERROR")
                target.write(block)
    if count == 0:
        raise ServiceError("压缩包里没有源码文件。", code="VALIDATION_ERROR")
    return count


def _assign(config: UtPipelineConfig, *, product_root: str | None, index_csv: str | None,
            user_id: int) -> None:
    before = {"product_root": config.product_root, "index_csv": config.index_csv}
    if product_root is not None:
        if len(product_root) > 1024:
            raise ServiceError("保存后的源码路径过长。", code="VALIDATION_ERROR")
        config.product_root = product_root
    if index_csv is not None:
        if len(index_csv) > 1024:
            raise ServiceError("保存后的索引路径过长。", code="VALIDATION_ERROR")
        config.index_csv = index_csv
    config.updated_by = user_id
    db.session.add(config)
    audit.record(
        "ut.source.upload",
        actor_id=user_id,
        object_type="ut_config",
        object_id=config.project_id,
        project_id=config.project_id,
        old_value=before,
        new_value={"product_root": config.product_root, "index_csv": config.index_csv},
    )


def store_sources(project_id: int, *, source: FileStorage | None, index: FileStorage | None,
                  user_id: int) -> dict:
    """Stage a new asset revision before publishing its bindings in one commit."""
    has_source = source is not None and bool(getattr(source, "filename", ""))
    has_index = index is not None and bool(getattr(index, "filename", ""))
    if not has_source and not has_index:
        raise ServiceError("请上传源码压缩包或函数索引 CSV。", code="VALIDATION_ERROR")
    if has_source and not str(source.filename).lower().endswith(".zip"):
        raise ServiceError("源码必须是 .zip 压缩包。", code="VALIDATION_ERROR")
    if has_index and not str(index.filename).lower().endswith(".csv"):
        raise ServiceError("函数索引必须是 .csv 文件。", code="VALIDATION_ERROR")

    sandbox = sandbox_for(project_id, create=True)
    limit = _limit()
    product_root = None
    index_csv = None
    meta = {}
    revision = checked_path(sandbox, mkdtemp(prefix=_REVISION_PREFIX, dir=sandbox), exists=True)
    try:
        if has_source:
            tree = revision / "source"
            tree.mkdir()
            meta["source_files"] = _extract_zip(source, tree, limit)
            meta["source_name"] = PureWindowsPath(source.filename).name
            product_root = str(tree)
        if has_index:
            payload = _read_limited(index, min(limit, _MAX_INDEX_BYTES), "函数索引")
            target = revision / "index.csv"
            target.write_bytes(payload)
            index_csv = str(target)
            meta["index_name"] = PureWindowsPath(index.filename).name
        (revision / _META_NAME).write_text(json.dumps(meta, ensure_ascii=False) + "\n", encoding="utf-8")

        Project.query.filter_by(id=project_id).with_for_update().one()
        config = UtPipelineConfig.query.filter_by(project_id=project_id).populate_existing().first()
        if config is None:
            config = UtPipelineConfig(
                project_id=project_id,
                max_repair_rounds=current_app.config.get("UT_REPAIR_MAX_ROUNDS", 5),
            )
        _assign(config, product_root=product_root, index_csv=index_csv, user_id=user_id)
        db.session.flush()
    except Exception:
        db.session.rollback()
        shutil.rmtree(checked_path(sandbox, revision), ignore_errors=True)
        raise
    db.session.commit()
    return {
        "product_root": config.product_root,
        "index_csv": config.index_csv,
        "source_upload": upload_status(config),
    }
