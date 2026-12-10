"""Per-project ``.sil`` plant models.

Model management lives inside a project: every project owns its own list of
Silver plant models. A model is registered in one of two ways:

* **Path** -- an administrator/editor registers an absolute server-side
  ``.sil`` path (``add_path_model``). The file is copied into the project and
  its module paths are rewritten to that copy.
* **Bundle** -- the user uploads ``dll`` + ``sbs`` + ``pdb``. With an uploaded
  ``.sil``, that file's modules, properties and SBS variables become the
  runnable configuration and its paths are retargeted at the uploaded files.
  Without a ``.sil``, the service generates a fresh one through the real
  Silver API: an empty configuration is created in memory
  (``LocalSilverNative(sil=None)``), the module line ``<dll> -S <sbs>`` is
  injected with ``add_module`` and the result is written with ``save()`` (see
  :meth:`app.runners.silver_runner.SilverRunner.generate_sil`). The module line
  references the dll/sbs by their path relative to the Silver working directory
  (e.g. ``instance/model/project_1/host/host.dll``); the dll, sbs and pdb sit
  in that same directory so Silver can load the module and its debug symbols.
  When the mock runner is active (no license) a minimal text ``.sil`` is
  written instead.

Models are stored only in the ``lm_project_models`` table (see
:class:`app.models.lanmatrix.ProjectModel`). Project model ownership is strict:
a project with no registered model cannot silently inherit another/global model.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
import xml.parsers.expat as expat
from html import escape
from pathlib import Path, PureWindowsPath
from typing import List, Optional

from flask import current_app
from werkzeug.datastructures import FileStorage

from ..config import BASE_DIR
from ..extensions import db
from ..models import AuditLog, Project, ProjectModel, TestBook
from ..runners import build_diagnostics


class ModelError(Exception):
    """Raised for invalid model registrations."""


class ModelBuildError(ModelError):
    def __init__(self, stage: str, message: str, *, detail: str = "",
                 console: str = "", hint: str = "", operation: str = "",
                 console_capture: dict | None = None) -> None:
        super().__init__(message)
        self.stage = stage
        self.detail = detail
        self.console = console
        self.hint = hint
        self.operation = operation
        self.console_capture = console_capture


_UPLOAD_FAILURE = "model.upload.failed"
_SYNC_SUCCESS = "model.upload.sync_succeeded"


def record_bundle_failure(project_id: int, actor_id: int, name: str, version: str,
                          filenames: list[str], error: ModelError, *, submitted_at=None) -> dict:
    from .lanmatrix import audit

    files = [_safe_filename(filename, "")[:255] for filename in filenames if filename]
    model_name = name.strip() or (Path(files[0]).stem if files else "model")
    outcome = {
        **({"submitted_at": submitted_at.isoformat()} if submitted_at else {}),
        "name": model_name.replace("\x00", "")[:120],
        "version": version.strip().replace("\x00", "")[:64],
        "files": files[:20],
        "stage": getattr(error, "stage", "bundle_validate"),
        "message": str(error).replace("\x00", "")[:1000],
        "detail": build_diagnostics.safe_text(getattr(error, "detail", ""), 2000)[0],
        "hint": getattr(error, "hint", ""),
        "console": build_diagnostics.safe_text(getattr(error, "console", ""), 8192)[0],
    }
    entry = audit.record(
        _UPLOAD_FAILURE, actor_id=actor_id, project_id=project_id,
        object_type="project_model", result="failure",
        new_value=outcome, error_summary=outcome["message"], commit=True)
    return _upload_failure(entry)


def _upload_failure(entry: AuditLog) -> dict:
    data = entry.to_dict()
    return {**data["new_value"], "id": data["id"], "created_at": data["created_at"]}


def recent_bundle_failures(project_id: int) -> list[dict]:
    entries = (AuditLog.query.filter_by(project_id=project_id, action=_UPLOAD_FAILURE)
               .order_by(AuditLog.id.desc()).limit(20).all())
    return [_upload_failure(entry) for entry in entries]


# Characters unsafe as a single path segment / filename (mirrors run_layout).
_BAD_SEGMENT = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _safe_segment(name: str, fallback: str) -> str:
    token = _BAD_SEGMENT.sub("_", (name or "").strip()).strip(" .")
    return token or fallback


def _safe_filename(name: str, fallback: str) -> str:
    """A safe base filename that preserves the extension."""
    base = Path((name or "").replace("\\", "/")).name
    token = _BAD_SEGMENT.sub("_", base).strip(" .")
    return token or fallback


# Global (silver-level) properties injected into every ``.sil`` generated from
# an uploaded dll/sbs bundle. macroStep is the macro time step; speedup fixes the
# real-time factor. Ordered ``(name, value)``; the value is the exact string
# written to the top-level ``<property .../>`` element.
_SIL_GLOBAL_PROPERTIES: list[tuple[str, str]] = [
    ("macroStep", "0.001"),
    ("speedup", "0.0"),
]


# --------------------------------------------------------------------------- #
# Low-level helpers
# --------------------------------------------------------------------------- #
def _query(project_id: int):
    return ProjectModel.query.filter_by(project_id=project_id)


def _legacy_segment(project_id: int) -> str:
    """The old id-based directory segment (``project_{id}``)."""
    return f"project_{project_id}"


def project_models_root(config, project) -> Path:
    """Code-keyed root owned by one project's uploaded model bundles."""
    seg = _safe_segment(
        getattr(project, "code", "") or "",
        _legacy_segment(getattr(project, "id", 0)),
    )
    return Path(config.MODEL_DIR) / seg


def _models_root(config, project_id: int) -> Path:
    """Server directory that holds a project's uploaded model bundles."""
    project = db.session.get(Project, project_id)
    if project is not None:
        return project_models_root(config, project)
    return Path(config.MODEL_DIR) / _legacy_segment(project_id)


def _module_ref(file_path: Path) -> str:
    """The reference string written into the module line for *file_path*.

    Silver resolves module paths against its working directory (the app root),
    not against the ``.sil`` file, so the module line must carry the dll/sbs
    path relative to :data:`BASE_DIR` (e.g.
    ``instance/model/project_1/host/host.dll``). If the file lives outside the
    app root (a custom absolute ``MODEL_DIR``) the absolute path is used.
    """
    file_path = Path(file_path).resolve()
    try:
        return file_path.relative_to(Path(BASE_DIR).resolve()).as_posix()
    except ValueError:
        return file_path.as_posix()


def _write_text_sil(sil_path: Path, dll_ref: str, sbs_ref: str) -> None:
    """Mock-backend fallback: write a minimal text ``.sil`` (no license).

    Used only when the real Silver backend is unavailable (``mock`` runner /
    machines without a license). The file is never loaded by a real Silver
    instance in that mode, so a plain single-module line is sufficient.
    """
    stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    props = "".join(
        f'<property name="{name}" value="{value}"/>\n'
        for name, value in _SIL_GLOBAL_PROPERTIES)
    content = (
        "# Auto-generated by Test Platform (mock backend)\n"
        f"# {stamp}\n"
        f"{dll_ref} -S {sbs_ref}\n"
        f"{props}"
    )
    sil_path.write_text(content, encoding="utf-8")


def _generate_sil(config, sil_path: Path, dll_ref: str, sbs_ref: str) -> None:
    """Generate the bundle's ``.sil``.

    ``dll_ref`` / ``sbs_ref`` are the module-line paths (relative to the Silver
    working directory). With the real Silver backend the file is produced
    through the Silver API (create an empty config, ``add_module``, ``save()``)
    so it is a genuine, loadable Silver model. With the mock backend a minimal
    text ``.sil`` is written instead so model creation still works without a
    license.
    """
    backend = getattr(config, "RUNNER_BACKEND", "mock")
    if backend == "silver":
        from ..runners.silver_runner import SilGenerationError, SilverRunner
        try:
            SilverRunner().generate_sil(
                sil_path, _module_argument(dll_ref), _module_argument(sbs_ref), index=3)
        except SilGenerationError as exc:
            detail = str(exc)
            message = "Silver 无法完成 .sil 构建。"
            hint = ""
            if "ConnectionClosedError" in detail or detail == "Silver API process exited":
                message = "Silver 连接中断，构建未完成。"
                if exc.stage == "silver_launch":
                    hint = "请查看 Silver 日志，并请管理员检查 Silver 安装、许可证和服务进程。"
                elif exc.stage == "silver_add_module":
                    hint = "请查看 Silver 日志，并核对 DLL、PDB、SBS 是否来自同一次构建，以及依赖 DLL 是否齐全。"
            elif detail == "timeout":
                message = "Silver 在当前阶段处理超时。"
                hint = "请查看 Silver 日志，确认该阶段是否卡住。"
            elif "SILVER_HOME" in detail:
                message = "服务器未配置 Silver 安装路径。"
                hint = "请管理员设置 SILVER_HOME 并重启平台服务。"
            raise ModelBuildError(exc.stage, message, detail=detail,
                                  console=exc.console, hint=hint, operation=exc.operation,
                                  console_capture=exc.console_capture) from exc
    else:
        _write_text_sil(sil_path, _module_argument(dll_ref), _module_argument(sbs_ref))


# --------------------------------------------------------------------------- #
# Per-project reads
# --------------------------------------------------------------------------- #
def list_models(project_id: int, include_path: bool = False) -> List[dict]:
    rows = _query(project_id).order_by(ProjectModel.id.asc()).all()
    return [_with_test_config(row.to_dict(include_path=include_path), row) for row in rows]


def has_models(project_id: int) -> bool:
    return db.session.query(ProjectModel.id).filter_by(
        project_id=project_id).first() is not None


def default_model(project_id: int) -> Optional[dict]:
    """The model a project runs tests with by default.

    The user-selected *current* model wins; if none is flagged (older data), the
    newest non-deprecated model wins, or the newest model if all are deprecated.
    """
    row = (_query(project_id).filter_by(is_current=True)
           .order_by(ProjectModel.id.desc()).first())
    if row is None:
        row = (_query(project_id).filter_by(deprecated_at=None)
               .order_by(ProjectModel.id.desc()).first())
    if row is None:
        row = _query(project_id).order_by(ProjectModel.id.desc()).first()
    if row is None:
        return None
    return {
        "id": row.id,
        "name": row.name,
        "version": row.version or "",
        "ref": format_ref(row.name, row.version),
    }


def set_current(project_id: int, name: str,
                model_id: Optional[int] = None) -> List[dict]:
    """Mark *name* as the project's current model (clearing any previous one).

    Exactly one row per project ends up current. Raises :class:`ModelError` if no
    model with that name exists in the project.
    """
    lock_project(project_id)
    name = (name or "").strip()
    target = (_select_model(project_id, name, model_id=model_id)
              if name or model_id is not None else None)
    if target is None:
        raise ModelError("未找到该模型，请刷新后重试。")
    for row in _query(project_id).all():
        row.is_current = (row.id == target.id)
    db.session.commit()
    return list_models(project_id, include_path=True)


# --------------------------------------------------------------------------- #
# Writes
# --------------------------------------------------------------------------- #

_MODULE_PATH_RE = re.compile(
    r"""(?P<quote>["'])?(?P<path>(?(quote)(?:(?!(?P=quote))[^\r\n])+?|[^\s"'<>]+)"""
    r"""\.(?:dll|sbs|pdb))(?(quote)(?P=quote))(?=\s|$)""",
    re.IGNORECASE,
)
_SUBMODULE_RE = re.compile(
    r"\bsub_module\(\s*(?:\"([^\"]+\.dll)\"|'([^']+\.dll)'|([^\s()]+\.dll))\s*\)",
    re.IGNORECASE,
)


def submodule_refs(sbs_path: Path):
    """Read child DLL references, ignoring whole-line SBS comments."""
    for line in sbs_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lstrip().startswith(("//", "#", "*")):
            continue
        for match in _SUBMODULE_RE.finditer(line):
            yield next(group for group in match.groups() if group is not None)


def _rebase_uploaded_submodules(sbs_path: Path, uploaded: dict[str, str]) -> None:
    original = sbs_path.read_bytes().decode("utf-8", errors="surrogateescape")

    def replace(match):
        raw = next(group for group in match.groups() if group is not None)
        path = PureWindowsPath(raw)
        name = uploaded.get(path.name.lower()) if path.root else None
        return match.group().replace(raw, name, 1) if name is not None else match.group()

    rewritten = "".join(
        line if line.lstrip().startswith(("//", "#", "*")) else _SUBMODULE_RE.sub(replace, line)
        for line in original.splitlines(keepends=True)
    )
    if rewritten != original:
        sbs_path.write_bytes(rewritten.encode("utf-8", errors="surrogateescape"))


def _submodule_path(root: Path, raw: str) -> Path:
    """Resolve a child dependency strictly within its model directory."""
    ref = Path(raw.replace("\\", "/"))
    candidate = (root / ref).resolve()
    try:
        candidate.relative_to(root.resolve())
        if ref.is_absolute() or ref.drive:
            raise ValueError(raw)
    except ValueError as exc:
        raise ModelError(f"子模块文件路径不能超出模型目录：{raw}") from exc
    return candidate


def _copy_submodules(source_root: Path, dest_root: Path) -> None:
    for sbs in sorted(dest_root.glob("*.sbs")):
        for raw in submodule_refs(sbs):
            source = _submodule_path(source_root, raw)
            if not source.is_file():
                raise ModelError(f"找不到子模块文件：{raw}")
            target = _submodule_path(dest_root, raw)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            symbols = source.with_suffix(".pdb")
            if symbols.is_file():
                _submodule_path(source_root, str(symbols.relative_to(source_root.resolve())))
                shutil.copy2(symbols, target.with_suffix(".pdb"))


def _module_argument(path: str, quote: str | None = None) -> str:
    if quote is None and any(char.isspace() for char in path):
        quote = '"'
    return f"{quote}{path}{quote}" if quote else path


def _rewrite_module_line(line: str, replace) -> str:
    return _MODULE_PATH_RE.sub(
        lambda match: _module_argument(replace(match), match.group("quote")), line,
    )


def rewrite_model_module_paths(original: str, replace) -> str:
    if not original.lstrip("\ufeff \t\r\n").startswith("<"):
        return "".join(
            line if line.lstrip().startswith("#") else _rewrite_module_line(line, replace)
            for line in original.splitlines(keepends=True)
        )
    content = original.encode("utf-8")
    parser = expat.ParserCreate()
    elements = []
    module_start = 0
    module_text = []
    modules = []

    def start_element(name, attributes):
        nonlocal module_start
        if elements and elements[-1] == "sil-line":
            raise ModelError("Saved model XML module line contains nested elements")
        elements.append(name)
        if name == "sil-line":
            module_start = parser.CurrentByteIndex
            module_text.clear()

    def character_data(value):
        if elements and elements[-1] == "sil-line":
            module_text.append(value)

    def end_element(name):
        if name == "sil-line":
            end = parser.CurrentByteIndex
            raw = content[module_start:end]
            if not raw.endswith(b"/>"):
                opening = re.match(rb"<sil-line(?:[^>\"']|\"[^\"]*\"|'[^']*')*>", raw)
                modules.append((module_start + opening.end(), end, "".join(module_text)))
        elements.pop()

    parser.StartElementHandler = start_element
    parser.CharacterDataHandler = character_data
    parser.EndElementHandler = end_element
    try:
        parser.Parse(content, True)
    except expat.ExpatError as exc:
        raise ModelError("Saved model XML is malformed") from exc
    for start, end, text in reversed(modules):
        rewritten = _rewrite_module_line(text, replace)
        if rewritten != text:
            content = content[:start] + escape(rewritten, quote=False).encode("utf-8") + content[end:]
    return content.decode("utf-8")


def _version_dir_name(name: str, version: str) -> str:
    """Directory segment for one saved name@version copy."""
    base = _safe_segment(name, "model")
    token = _safe_segment(version or "unversioned", "unversioned")
    return f"{base}__{token}"


def _new_model_dir(config, project_id: int, name: str, version: str) -> Path:
    root = _models_root(config, project_id)
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(
        prefix=f"{_version_dir_name(name, version)}__", dir=root,
    ))


def _select_model(project_id: int, name: str, version: Optional[str] = None,
                  model_id: Optional[int] = None, *, lock: bool = False):
    """Pick one saved version of ``name``.

    A pinned version must match exactly. With no pin, the current row wins,
    otherwise the newest row.
    """
    query = _query(project_id)
    if lock:
        query = query.populate_existing().with_for_update()
    if model_id is not None:
        try:
            model_id = int(model_id)
        except (TypeError, ValueError):
            return None
        return query.filter_by(id=model_id).first()

    wanted = (version if version is not None else "").strip().lower()
    rows = query.filter_by(name=(name or "").strip()).all()
    if version is not None and version != "":
        return next((row for row in rows
                     if (row.version or "").lower() == wanted), None)
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    current = [row for row in rows if row.is_current]
    if current:
        return current[0]
    return max(rows, key=lambda row: row.id)


def _validate_identity(project_id: int, name: str, version: str) -> None:
    """Reject only the same name and version. Another version is a new copy."""
    rows = _query(project_id).filter_by(name=name).all()
    for row in rows:
        if (row.version or "") == (version or ""):
            label = version or "未标注"
            raise ModelError(f"该项目已存在模型 '{name}' 版本 '{label}'。")


def _materialise_saved_model(config, project_id: int, name: str, version: str,
                             source_sil: Path) -> Path:
    """Copy a remote or external model into this version's local directory."""
    try:
        original = source_sil.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        original = None
    if original and original.lstrip("\ufeff \t\r\n").startswith("<"):
        rewrite_model_module_paths(original, lambda match: match.group("path"))
    dest_root = _new_model_dir(config, project_id, name, version)

    def _existing(raw: str) -> Optional[Path]:
        candidate = Path(raw)
        if candidate.is_file():
            return candidate
        for base in (source_sil.parent, Path.cwd()):
            joined = (base / raw)
            if joined.is_file():
                return joined
        return None

    if original and (" -S " in original or original.lstrip("\ufeff \t\r\n").startswith("<")):
        def _replace(match):
            raw = match.group("path")
            src = _existing(raw)
            if src is None:
                return raw
            target = dest_root / src.name
            if src.resolve() != target.resolve():
                shutil.copy2(src, target)
            if src.suffix.lower() == ".dll":
                pdb = src.with_suffix(".pdb")
                if pdb.is_file():
                    shutil.copy2(pdb, dest_root / pdb.name)
            return _module_ref(target)

        sil_dest = dest_root / source_sil.name
        sil_dest.write_bytes(rewrite_model_module_paths(original, _replace).encode("utf-8"))
        try:
            _copy_submodules(source_sil.parent, dest_root)
        except Exception:
            shutil.rmtree(dest_root, ignore_errors=True)
            raise
        return sil_dest

    sil_dest = dest_root / source_sil.name
    shutil.copy2(source_sil, sil_dest)
    for ext in (".dll", ".sbs", ".pdb"):
        companion = source_sil.with_name(source_sil.stem + ext)
        if companion.is_file():
            shutil.copy2(companion, dest_root / companion.name)
    try:
        _copy_submodules(source_sil.parent, dest_root)
    except Exception:
        shutil.rmtree(dest_root, ignore_errors=True)
        raise
    return sil_dest


# --------------------------------------------------------------------------- #
# Model identity: ``name@version``
#
# A model is identified by its *name* plus the exact build it was cut from. The
# build is a git commit sha, because that is the only identifier that cannot be
# reused: a human label ("v1.2") gets re-cut, re-uploaded and quietly reassigned
# to different bytes, at which point every test row stamped with it is evidence
# for nothing in particular.
#
# Full 40-char shas are stored (uniqueness), 7 chars are displayed (readability),
# and ``name@version`` is the single string used in the UI, in run submissions
# and in evidence.
# --------------------------------------------------------------------------- #
#: Displayed prefix length of a git sha.
GIT_SHORT_LEN = 7

_GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

#: Separator between a model name and its version in a reference string.
REF_SEP = "@"


def is_git_sha(version: Optional[str]) -> bool:
    """Whether ``version`` looks like a git commit sha (7-40 hex chars)."""
    token = (version or "").strip()
    return bool(token) and _GIT_SHA_RE.match(token) is not None


def short_version(version: Optional[str]) -> str:
    """The display form of a version: shas are truncated, labels are not."""
    token = (version or "").strip()
    if is_git_sha(token):
        return token[:GIT_SHORT_LEN]
    return token


def format_ref(name: str, version: Optional[str] = None, *,
               short: bool = False) -> str:
    """Build the ``name@version`` reference string.

    An unversioned model degrades to a bare ``name`` rather than a dangling
    ``name@``: pre-existing models must keep resolving.
    """
    base = (name or "").strip()
    token = (version or "").strip()
    if not token:
        return base
    return f"{base}{REF_SEP}{short_version(token) if short else token}"


def parse_ref(ref: str) -> tuple[str, str]:
    """Split ``name@version`` into ``(name, version)``.

    Splits on the LAST separator so a model whose name contains ``@`` still
    resolves. A reference with no separator is a bare name with no pinned
    version, which is legal and means "whatever version is registered".
    """
    token = (ref or "").strip()
    if REF_SEP not in token:
        return token, ""
    name, _, version = token.rpartition(REF_SEP)
    return name.strip(), version.strip()


class ModelVersionMismatch(ModelError):
    """Raised when a pinned version does not match the registered one.

    Its own class because the caller must answer it with 409, not 400: the
    request was well-formed, the *world* moved. Falling back to the current
    build instead would attach the wrong commit to the run's evidence, which is
    the one failure mode this whole feature exists to prevent.
    """

    def __init__(self, name: str, wanted: str, actual: str):
        self.model_name = name
        self.wanted = wanted
        self.actual = actual
        super().__init__(
            f"模型 '{name}' 的注册版本为 "
            f"{short_version(actual) or '（未设置版本）'}，"
            f"与提交指定的 {short_version(wanted)} 不一致。"
            "请刷新页面后重新选择模型。")


def resolve_ref(project_id: int, ref: str) -> tuple[int, str, str, Path]:
    """Resolve a ``name@version`` reference to ``(id, name, version, sil_path)``.

    A pinned version selects that saved copy. It is not rewritten to a newer
    registration of the same name.
    """
    name, wanted = parse_ref(ref)
    default_id = None
    if not name:
        default = default_model(project_id)
        if not default:
            raise ModelError("该项目尚未添加 .sil 模型。")
        name = default["name"]
        default_id = default["id"]

    row = _select_model(project_id, name, wanted or None,
                        model_id=default_id)
    if row is None:
        if wanted:
            actual = ""
            existing = _query(project_id).filter_by(name=name).first()
            if existing is not None:
                actual = existing.version or ""
            raise ModelVersionMismatch(name, wanted, actual)
        raise ModelError("未知模型，请选择该项目已添加的 .sil 模型。")
    if not row.sil_path:
        raise ModelError("未知模型，请选择该项目已添加的 .sil 模型。")
    return row.id, row.name, (row.version or ""), Path(row.sil_path)


def resolve_id(project_id: int, model_id: int) -> tuple[int, str, str, Path]:
    """Resolve a pinned model id to ``(id, name, version, sil_path)``."""
    row = _select_model(project_id, "", model_id=model_id)
    if row is None or not row.sil_path:
        raise ModelError("该式样书绑定的模型不存在。")
    return row.id, row.name, (row.version or ""), Path(row.sil_path)


def normalise_version(version: Optional[str]) -> str:
    """Validate a model version label and return the cleaned token.

    The label is not cosmetic: it is stamped onto every test row this model
    produces a verdict for, and it is the grouping key of the dashboard's
    per-version comparisons. Free text would quietly split one release into
    several ("v1.0" vs "v1.0 " vs "V1.0 rc"), so it must match
    ``LM_MODEL_VERSION_PATTERN``. An empty value is allowed and means
    "unversioned", because pre-existing models have to keep working.

    A git sha is accepted unconditionally and lower-cased. It is the *preferred*
    version format, so an operator who tightened ``LM_MODEL_VERSION_PATTERN``
    for their own labelling scheme must not end up locked out of the one
    identifier the product recommends. Lower-casing keeps ``ABC123`` and
    ``abc123`` -- the same commit -- from registering as two versions.
    """
    token = (version or "").strip()
    if not token:
        return ""
    if is_git_sha(token):
        return token.lower()
    pattern = current_app.config.get(
        "LM_MODEL_VERSION_PATTERN", r"^[A-Za-z0-9._\-+]{1,64}$")
    try:
        matched = re.fullmatch(pattern, token) is not None
    except re.error:
        # A broken operator-supplied pattern must not block model management.
        matched = len(token) <= 64
    if not matched:
        raise ModelError(
            "版本号只能包含字母、数字、点、下划线、连字符和加号，且不超过 64 个字符。")
    return token


def update_version(project_id: int, name: str, version: Optional[str],
                   note: Optional[str] = None,
                   updated_by: Optional[int] = None,
                   model_id: Optional[int] = None) -> dict:
    """Change a registered model's version label / release note.

    Editing an existing label rewrites the meaning of test evidence that was
    already produced under the old one, so the change is deliberately audited
    (``model.version.update``) rather than applied silently. Historical rows and
    run records keep the value they were stamped with -- only future runs use
    the new label.
    """
    lock_project(project_id)
    target = _select_model(project_id, name, model_id=model_id, lock=True)
    if target is None:
        raise ModelError("未找到该模型，请刷新后重试。")

    new_version = normalise_version(version)
    old_version = target.version or ""
    if new_version != old_version:
        bound = TestBook.query.filter_by(project_id=project_id, model_id=target.id).first()
        if bound is not None:
            raise ModelError(
                f"模型「{target.name}」已绑定式样书「{bound.name}」，请另行登记新版本。"
            )
    clash = _select_model(project_id, target.name, new_version or None)
    if clash is not None and clash.id != target.id and (clash.version or "") == new_version:
        raise ModelError("该版本已存在，不能把另一个副本改成同一版本。")
    target.version = new_version or None
    if note is not None:
        target.version_note = str(note).strip()

    if new_version != old_version:
        _audit_version_change(project_id, target, old_version, new_version,
                              updated_by)
    db.session.commit()
    return target.to_dict(include_path=True)


def set_deprecated(project_id: int, name: str, deprecated: bool,
                   model_id: Optional[int] = None) -> dict:
    """Hide (or restore) a model without deleting the history that cites it.

    Deleting a retired model would orphan every run record and every row that
    names it, so a superseded model is flagged instead: it disappears from the
    pickers but stays fully resolvable for existing evidence.
    """
    lock_project(project_id)
    target = _select_model(project_id, name, model_id=model_id)
    if target is None:
        raise ModelError("未找到该模型，请刷新后重试。")
    target.deprecated_at = _dt.datetime.utcnow() if deprecated else None
    if deprecated and target.is_current:
        # A deprecated model must not stay the default anyone runs against.
        target.is_current = False
        replacement = (_query(project_id).filter(
            ProjectModel.id != target.id, ProjectModel.deprecated_at.is_(None))
            .order_by(ProjectModel.id.desc()).first())
        for row in _query(project_id).all():
            row.is_current = replacement is not None and row.id == replacement.id
    db.session.commit()
    return target.to_dict(include_path=True)


def _audit_version_change(project_id: int, model: ProjectModel,
                          old: str, new: str,
                          user_id: Optional[int]) -> None:
    """Record a version relabel in the audit log (best effort)."""
    try:
        from ..models import AuditLog
        db.session.add(AuditLog(
            project_id=project_id,
            actor_id=user_id,
            action="model.version.update",
            object_type="project_model",
            object_id=str(model.id),
            old_value={"model": model.name, "version": old},
            new_value={"model": model.name, "version": new},
        ))
    except Exception:  # noqa: BLE001 - auditing must not block the change
        import logging
        logging.getLogger(__name__).warning(
            "could not audit model version change for %s", model.name)


def add_path_model(project_id: int, name: str, path: str,
                   created_by: Optional[int] = None,
                   version: Optional[str] = None,
                   version_note: Optional[str] = None) -> dict:
    """Register a server-side ``.sil`` path for a project."""
    name = (name or "").strip()
    version = normalise_version(version)
    path = (path or "").strip().strip('"')
    if not path:
        raise ModelError("请填写 .sil 文件的服务器绝对路径。")
    if not path.lower().endswith(".sil"):
        raise ModelError("路径必须指向 Silver 模型文件 (*.sil)。")
    if not name:
        name = Path(path).stem or Path(path).name
    _validate_identity(project_id, name, version)
    source = Path(path)
    if not source.is_file():
        raise ModelError("找不到 .sil 文件。")
    from flask import current_app
    saved = _materialise_saved_model(
        current_app.config_obj, project_id, name, version, source)
    try:
        lock_project(project_id)
        _validate_identity(project_id, name, version)
    except Exception:
        # This is only the fresh local copy, never the source supplied by the user.
        shutil.rmtree(saved.parent, ignore_errors=True)
        raise
    for previous in _query(project_id).all():
        previous.is_current = False
    row = ProjectModel(project_id=project_id, name=name, kind="path",
                       sil_path=str(saved), created_by=created_by,
                       is_current=True, version=version or None,
                       version_note=(version_note or "").strip())
    db.session.add(row)
    db.session.flush()
    _query(project_id).filter(ProjectModel.id != row.id).update(
        {ProjectModel.is_current: False}, synchronize_session="fetch")
    db.session.commit()
    return row.to_dict(include_path=True)



_SILVER_BUILTINS = {"python.dll", "csvwriter.dll", "silver.dll"}
_TEST_CONFIG_NAME = "test_config.json"


def is_runtime_module(path: str) -> bool:
    return path.lower() in _SILVER_BUILTINS


def relocate_uploaded_sil(text: str, model_dir: Path) -> str:
    """Clear a saved client working directory before composing a pinned run."""
    if not (model_dir / _TEST_CONFIG_NAME).is_file() or not text.lstrip("\ufeff \t\r\n").startswith("<"):
        return text
    root = ET.fromstring(text)
    workdir = root.find("working-dir")
    if workdir is None or not (workdir.text or "").strip():
        return text
    workdir.text = None
    return ET.tostring(root, encoding="unicode")


def _plant_pairs(line: str):
    paths = list(_MODULE_PATH_RE.finditer(line))
    for dll, sbs in zip(paths, paths[1:]):
        if (dll.group("path").lower().endswith(".dll") and sbs.group("path").lower().endswith(".sbs")
                and re.fullmatch(r"\s+-S\s+", line[dll.end():sbs.start()], re.I)):
            yield dll.group("path"), sbs.group("path")


def _read_test_config(row) -> Optional[dict]:
    bundle = getattr(row, "bundle_dir", None)
    if not bundle:
        return None
    path = Path(bundle) / _TEST_CONFIG_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _with_test_config(entry: dict, row) -> dict:
    summary = _read_test_config(row)
    if summary:
        entry["test_config"] = summary
    return entry


def _local_binaries(model_dir: Path) -> dict:
    """Map each uploaded dll/sbs/pdb basename to the one saved file."""
    found = {}
    for path in model_dir.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".dll", ".sbs", ".pdb"}:
            continue
        key = path.name.lower()
        previous = found.get(key)
        if previous is not None and previous.resolve() != path.resolve():
            raise ModelError(f"上传文件名重复：{path.name}")
        found[key] = path
    return found


def _public_module_line(line: str) -> str:
    """Show a module line with file names only, never server paths."""
    return _rewrite_module_line(
        line,
        lambda match: Path(match.group("path").replace("\\", "/")).name,
    )


def _summarize_configuration(root: ET.Element, sbs_text: str, dll_name: str,
                             sbs_name: str, pdb_name: str) -> dict:
    properties = {
        prop.get("name"): prop.get("value", "")
        for prop in root.iter("property") if prop.get("name")
    }
    modules = [_public_module_line(line.text.strip())
               for line in root.findall("./modules/module/sil-line") if line.text]
    variables = []
    for match in re.finditer(r"\bvariable\s+([A-Za-z_][\w]*)", sbs_text):
        name = match.group(1)
        if name not in variables:
            variables.append(name)
    return {
        "source": "uploaded-sil",
        "modules": modules,
        "properties": properties,
        "sbs_variables": variables,
        "files": {"dll": dll_name, "sbs": sbs_name, "pdb": pdb_name},
    }


def _bind_uploaded_sil(sil_path: Path, model_dir: Path, dll_ref: str, sbs_ref: str,
                       dll_name: str, sbs_name: str, pdb_name: str) -> None:
    """Retarget an uploaded ``.sil`` at the saved dll/sbs and record its config."""
    try:
        root = ET.fromstring(sil_path.read_bytes(), parser=ET.XMLParser(
            target=ET.TreeBuilder(insert_comments=True, insert_pis=True)))
    except ET.ParseError as exc:
        raise ModelError(".sil 必须是有效的 Silver XML 配置。") from exc
    modules = root.find("modules")
    if modules is None:
        raise ModelError(".sil 没有 <modules>，无法形成可测试配置。")
    lines = modules.findall("./module/sil-line")
    if any(len(line) for line in lines):
        raise ModelError("Saved model XML module line contains nested elements")
    by_basename = {
        name: _module_ref(path) for name, path in _local_binaries(model_dir).items()
    }
    pairs = [pair for line in lines for pair in _plant_pairs(line.text or "")]
    forced = dict(zip(pairs[0], (dll_ref, sbs_ref))) if len(pairs) == 1 else {}
    missing = {}

    def replace(match):
        raw = match.group("path")
        if raw in forced:
            return forced[raw]
        name = Path(raw.replace("\\", "/")).name
        saved = by_basename.get(name.lower())
        if saved is not None:
            return saved
        if is_runtime_module(name):
            return name
        missing[name] = None
        return raw

    for line in lines:
        line.text = _rewrite_module_line(line.text or "", replace)
    if missing:
        raise ModelError("配置引用了未上传的文件：" + "、".join(missing))
    if not any((dll_ref, sbs_ref) in _plant_pairs(line.text or "") for line in lines):
        module = ET.SubElement(modules, "module")
        ET.SubElement(module, "uuid").text = "uploaded-plant"
        ET.SubElement(module, "sil-line").text = f"{_module_argument(dll_ref)} -S {_module_argument(sbs_ref)}"
        ET.SubElement(module, "enabled").text = "true"
    workdir = root.find("working-dir")
    if workdir is not None:
        workdir.text = None
    sil_path.write_bytes(ET.tostring(root, encoding="utf-8"))
    sbs_text = (model_dir / sbs_name).read_text(encoding="utf-8", errors="replace")
    summary = _summarize_configuration(
        root, sbs_text, dll_name, sbs_name, pdb_name)
    (model_dir / _TEST_CONFIG_NAME).write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def bundle_inputs(name, dll, sbs, pdb, extra=None, sil=None):
    """Validate manifest metadata without reading or moving any bytes."""
    name = (name or "").strip()
    if dll is None or not dll.filename:
        raise ModelError("请上传 dll 文件。")
    if sbs is None or not sbs.filename:
        raise ModelError("请上传 sbs 文件。")
    if pdb is None or not pdb.filename:
        raise ModelError("请上传 pdb 文件（否则 Silver 找不到调试符号）。")

    dll_name = _safe_filename(dll.filename, "host.dll")
    sbs_name = _safe_filename(sbs.filename, "host.sbs")
    pdb_name = _safe_filename(pdb.filename, "host.pdb")
    if not dll_name.lower().endswith(".dll"):
        raise ModelError("第一个文件必须是 .dll。")
    if not sbs_name.lower().endswith(".sbs"):
        raise ModelError("第二个文件必须是 .sbs。")
    if not pdb_name.lower().endswith(".pdb"):
        raise ModelError("第三个文件必须是 .pdb。")
    if not name:
        name = Path(dll_name).stem or "model"

    extra_files = []
    filenames = {dll_name.lower(), sbs_name.lower(), pdb_name.lower()}
    for upload in extra or []:
        filename = _safe_filename(upload.filename, "extra")
        if Path(filename).suffix.lower() not in (".dll", ".pdb"):
            raise ModelError(f"子模块附件必须是 .dll 或 .pdb：{filename}")
        if filename.lower() in filenames:
            raise ModelError(f"上传文件名重复：{filename}")
        filenames.add(filename.lower())
        extra_files.append((upload, filename))

    sil_name = None
    if sil is not None and getattr(sil, "filename", None):
        sil_name = _safe_filename(sil.filename, "model.sil")
        if not sil_name.lower().endswith(".sil"):
            raise ModelError("配置文件必须是 .sil。")
        if sil_name.lower() in filenames:
            raise ModelError(f"上传文件名重复：{sil_name}")

    if len(name) > 120 or any(ord(char) < 32 for char in name):
        raise ModelError("模型名称不能超过 120 个字符或包含控制字符。")
    spec = {"dll": dll_name, "sbs": sbs_name, "pdb": pdb_name,
            "extra": [fn for _, fn in extra_files], "sil": sil_name}
    parts = [(dll, dll_name), (sbs, sbs_name), (pdb, pdb_name), *extra_files]
    if sil_name:
        parts.append((sil, sil_name))
    if any(PureWindowsPath(fn).is_reserved() or len(fn) > 255 for _, fn in parts):
        raise ModelError("文件名过长或为系统保留名称。")
    return name, spec, parts


def build_saved_bundle(model_dir: Path, config, name: str, version: str,
                       spec: dict, on_stage=None) -> Path:
    """Transform an isolated set of saved inputs. Does not register a model."""
    dll_name, sbs_name, pdb_name = (spec[k] for k in ("dll", "sbs", "pdb"))
    sil_name = spec["sil"]
    seg = _version_dir_name(name, version)
    stage = "bundle_dependencies"
    try:
        if on_stage:
            on_stage(stage)
        uploaded_dlls = {filename.lower(): filename for filename in spec["extra"]
                         if Path(filename).suffix.lower() == ".dll"}
        _rebase_uploaded_submodules(model_dir / sbs_name, uploaded_dlls)
        destinations = {}
        for raw in submodule_refs(model_dir / sbs_name):
            destination = _submodule_path(model_dir, raw)
            key = destination.name.lower()
            if key in destinations and destinations[key] != destination:
                raise ModelError(f"子模块文件名不能用于多个目录：{raw}")
            destinations[key] = destination
        for key, destination in destinations.items():
            if destination.is_file():
                continue
            filename = uploaded_dlls.get(key)
            if filename is None or not (model_dir / filename).is_file():
                raw = destination.relative_to(model_dir.resolve()).as_posix()
                raise ModelError(f"缺少子模块文件 {raw}，请上传该 dll 及其 pdb 文件。")
            child = model_dir / filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            child.rename(destination)
            for filename in spec["extra"]:
                if filename.lower() == child.with_suffix(".pdb").name.lower():
                    symbols_destination = _submodule_path(
                        model_dir, str(destination.with_suffix(".pdb").relative_to(model_dir.resolve())))
                    (model_dir / filename).rename(symbols_destination)
        dll_ref = _module_ref(model_dir / dll_name)
        sbs_ref = _module_ref(model_dir / sbs_name)
        alongside = (model_dir / dll_name).with_suffix(".pdb")
        if alongside.name.lower() != pdb_name.lower():
            if alongside.exists():
                raise ModelError(f"主模块调试符号文件名冲突：{alongside.name}")
            shutil.copy2(model_dir / pdb_name, alongside)
        if sil_name:
            stage = "bundle_bind"
            if on_stage:
                on_stage(stage)
            sil_path = model_dir / sil_name
            _bind_uploaded_sil(
                sil_path, model_dir, dll_ref, sbs_ref, dll_name, sbs_name, pdb_name)
        else:
            stage = "bundle_generate"
            if on_stage:
                on_stage(stage)
            sil_path = model_dir / f"{seg}.sil"
            _generate_sil(config, sil_path, dll_ref, sbs_ref)
        if not sil_path.is_file() or not sil_path.stat().st_size:
            raise ModelError("未生成可用的 .sil 文件。")
        return sil_path
    except Exception as exc:
        if isinstance(exc, ModelBuildError):
            raise
        if isinstance(exc, ModelError):
            raise ModelBuildError(stage, str(exc)) from exc
        if isinstance(exc, OSError):
            raise ModelBuildError(stage, "服务器读写模型文件失败。",
                                  detail=f"{type(exc).__name__}: {exc}") from exc
        raise

def lock_project(project_id: int) -> None:
    """Serialize short current-model changes, including the first empty project."""
    db.session.query(Project.id).filter_by(id=project_id).with_for_update().one()


def register_bundle(project_id, name, version, version_note, created_by, model_dir, sil_path):
    """Publish a ready model in the caller's transaction, never a placeholder."""
    lock_project(project_id)
    _validate_identity(project_id, name, version)
    _query(project_id).filter_by(is_current=True).update(
        {ProjectModel.is_current: False}, synchronize_session="fetch")
    row = ProjectModel(project_id=project_id, name=name, kind="bundle",
                       sil_path=str(sil_path), bundle_dir=str(model_dir),
                       created_by=created_by, is_current=True,
                       version=version or None, version_note=(version_note or "").strip())
    db.session.add(row)
    db.session.flush()
    return row


def add_bundle_model(project_id: int, name: str, dll: FileStorage,
                     sbs: FileStorage, config,
                     pdb: Optional[FileStorage] = None,
                     created_by: Optional[int] = None,
                     version: Optional[str] = None,
                     version_note: Optional[str] = None,
                     extra: Optional[List[FileStorage]] = None,
                     sil: Optional[FileStorage] = None, submitted_at=None) -> dict:
    """Synchronous registered-model import for existing API and local callers."""
    from .lanmatrix import audit

    submitted_at = submitted_at or _dt.datetime.now(_dt.timezone.utc)
    version = normalise_version(version)
    name, spec, parts = bundle_inputs(name, dll, sbs, pdb, extra, sil)
    _validate_identity(project_id, name, version)
    model_dir = _new_model_dir(config, project_id, name, version)
    try:
        for upload, filename in parts:
            upload.save(str(model_dir / filename))
        sil_path = build_saved_bundle(model_dir, config, name, version, spec)
        row = register_bundle(project_id, name, version, version_note, created_by, model_dir, sil_path)
        # The receipt must still resolve an earlier failure after a manager
        # relabels or deletes the registered model.
        audit.record(_SYNC_SUCCESS, object_type="project_model", object_id=row.id,
                     project_id=project_id, actor_id=created_by,
                     new_value={"name": name, "version": version, "submitted_at": submitted_at.isoformat()})
    except Exception as exc:
        db.session.rollback()
        shutil.rmtree(model_dir, ignore_errors=True)
        if isinstance(exc, OSError):
            raise ModelBuildError("bundle_store", "服务器读写模型文件失败。",
                                  detail=f"{type(exc).__name__}: {exc}") from exc
        raise
    db.session.commit()
    return _with_test_config(row.to_dict(include_path=True), row)


def remove_model(project_id: int, name: str,
                 model_id: Optional[int] = None) -> bool:
    """Remove a project model. Bundle files on disk are deleted too."""
    lock_project(project_id)
    row = _select_model(project_id, name, model_id=model_id, lock=True)
    if row is None:
        return False
    bound = TestBook.query.filter_by(project_id=project_id, model_id=row.id).first()
    if bound is not None:
        raise ModelError(f"模型「{row.name}」已绑定式样书「{bound.name}」，请先删除式样书。")
    was_current = bool(row.is_current)
    if row.kind == "bundle" and row.bundle_dir:
        shutil.rmtree(row.bundle_dir, ignore_errors=True)
    db.session.delete(row)
    db.session.flush()
    # Deleting the current model promotes the newest active survivor so the project
    # keeps a well-defined model to run tests with.
    if was_current:
        nxt = (_query(project_id).filter_by(deprecated_at=None)
               .order_by(ProjectModel.id.desc()).first())
        for survivor in _query(project_id).all():
            survivor.is_current = nxt is not None and survivor.id == nxt.id
    db.session.commit()
    return True

# --------------------------------------------------------------------------- #
# One-time migration: legacy ``project_{id}`` dirs -> code-based dirs
# --------------------------------------------------------------------------- #
def _remap_segment(path_str, old_seg, new_seg):
    """Replace the ``old_seg`` path component of *path_str* with *new_seg*."""
    if not path_str:
        return path_str
    parts = list(Path(path_str).parts)
    changed = False
    for i, part in enumerate(parts):
        if part == old_seg:
            parts[i] = new_seg
            changed = True
    return str(Path(*parts)) if changed else path_str


def _rewrite_sil_ref(sil_path, old_seg, new_seg):
    """Rewrite legacy model-directory references inside a generated .sil."""
    sp = Path(sil_path)
    if not sp.is_file():
        raise ModelError(f"模型配置文件不存在：{sp}")
    txt = sp.read_text(encoding="utf-8")
    new = txt.replace("/" + old_seg + "/", "/" + new_seg + "/")
    if new != txt:
        sp.write_text(new, encoding="utf-8")


def migrate_model_dirs(config) -> int:
    """Rename legacy project_<id> model directories to code-based names.

    This is required bootstrap reconciliation. Filesystem, .sil rewrite, or DB
    persistence errors propagate so startup cannot continue with split model
    identity.
    """
    moved = 0
    root = Path(config.MODEL_DIR)
    projects = Project.query.all()
    for proj in projects:
        old_seg = _legacy_segment(proj.id)
        new_seg = _safe_segment(getattr(proj, "code", "") or "", old_seg)
        if new_seg == old_seg:
            continue
        old_root = root / old_seg
        new_root = root / new_seg

        if old_root.exists() and old_root.resolve() != new_root.resolve():
            if new_root.exists():
                if any(old_root.iterdir()):
                    raise ModelError(
                        f"模型目录同时存在旧/新路径：{old_root} / {new_root}")
                old_root.rmdir()
            else:
                new_root.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(old_root), str(new_root))
                moved += 1

        for m in ProjectModel.query.filter_by(
                project_id=proj.id, kind="bundle").all():
            new_bundle = _remap_segment(m.bundle_dir, old_seg, new_seg)
            new_sil = _remap_segment(m.sil_path, old_seg, new_seg)
            if new_bundle and not Path(new_bundle).is_dir():
                raise ModelError(f"模型 bundle 目录不存在：{new_bundle}")
            if new_sil:
                _rewrite_sil_ref(new_sil, old_seg, new_seg)
            m.bundle_dir = new_bundle
            m.sil_path = new_sil

    db.session.commit()
    return moved
