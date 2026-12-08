"""Archive verified WinAMS STUB groups for registered jobs."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path

from flask import current_app
from sqlalchemy.orm import load_only

from ...models import UtAttempt, UtBatch, UtJob, UtTarget
from ..lanmatrix import audit
from ..lanmatrix.errors import ServiceError
from . import pipeline
from .bridge import BridgeError
from .generated_unit import read_receipt

MAX_JOBS = 100
_BRIDGE_ARGUMENT_LIMIT = 24_000
_MANIFEST = "stub-export.json"
_INDEX_CSV = "stub-index.csv"
_STUB = "AMSTB_SrcFile.c"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_STUB_SEPARATOR = "/*--------------------------------- stub function --------------------------------*/"
_STUB_PRELUDE_COMMENT = "/* WinAMS 参考工程的公共类型头；项目头路径由编译命令提供。 */"
_STUB_ALIAS_HEADER = "/* ARM GCC link aliases: original call -> AMSTB symbol */"
_STUB_FOOTER = (
    "#ifdef __cplusplus",
    "}",
    "#endif",
    "#endif /* WINAMS_STUB */",
)
_FULL_PRELUDE_PATTERN = (
    r"#define WINAMS_STUB\n"
    r"#ifdef WINAMS_STUB\n"
    r"#ifdef __cplusplus\n"
    r'extern "C" \{\n'
    r"#endif\n+"
    r"#define CALL_MAX[ \t]+[1-9]\d*\n+"
    rf"(?:{re.escape(_STUB_PRELUDE_COMMENT)}\n+)?"
    r'(?:#include[ \t]+(?:"[^"\n]+"|<[^>\n]+>)\n)*'
    r"\n*"
)
_MINIMAL_PRELUDE_PATTERN = r"#define CALL_MAX[ \t]+[1-9]\d*\n+"
_FULL_PRELUDE = re.compile(rf"\A{_FULL_PRELUDE_PATTERN}")
_MINIMAL_PRELUDE = re.compile(rf"\A{_MINIMAL_PRELUDE_PATTERN}")
_EMPTY_CANONICAL_STUB = re.compile(
    rf"\A(?:{_FULL_PRELUDE_PATTERN}{re.escape(_STUB_SEPARATOR)}\n+"
    r"#ifdef __cplusplus\n"
    r"\}\n"
    r"#endif\n"
    r"#endif /\* WINAMS_STUB \*/\n*"
    rf"|{_MINIMAL_PRELUDE_PATTERN}{re.escape(_STUB_SEPARATOR)}\n*"
    r")\Z"
)
_STUB_MARKER = re.compile(
    r"\A/\* WINAMS_STUB\[[^:\r\n]+:(?P<raw>[^\r\n]+):(?P<symbol>AMSTB_(?P<ident>\w+))"
    r":inout:::counter<CALLCNT_(?P=ident)>\] \*/\Z"
)
_STUB_RETURN_TYPE = re.compile(r"\A[^\s()][^\r\n]*?(?:[ \t]+|\*[ \t]*)\Z")
_STUB_DECL_HEAD = re.compile(r"\A[^\s()][^\r\n]*?(?:[ \t]+|\*[ \t]*)(AMSTB_\w+)\Z")
_STUB_DECL_SUFFIX = re.compile(r"(?:[ \t]+__attribute__\(\(used\)\))?;\Z")
_STUB_ALIAS_SUFFIX = re.compile(
    r'[ \t]+__attribute__\(\(alias\("(?P<symbol>AMSTB_\w+)"\),[ \t]*used\)\);\Z'
)
_STUB_BODY_CALL = re.compile(r"\bAMSTB_\w+[ \t]*\(")
_README = (
    "在 silver-manifest.json 中按 job_id 查找该作业的 stub_path，"
    "只链接该路径对应的一份 AMSTB_SrcFile.c，并使用该作业原有的 TestCsv。\n"
    "多个作业可以共用一组 STUB。不要把不同组的文件或整个导出目录加入同一次链接。\n"
    "拆批导出时，part-NNNN 中的清单保留 ut-agent 原始输出，实际 ZIP 路径以 silver-manifest.json 为准。\n"
    "导出不代表 WinAMS 编译成功或目标机验收通过。\n"
)
_PROJECT_README = (
    "在 stub-index.csv 或 silver-manifest.json 中按函数 / job_id 查找该作业的 stub_path 与 stub_symbols，"
    "只链接该路径对应的一份 AMSTB_SrcFile.c，并使用该作业原有的 TestCsv。\n"
    "多个作业可以共用一组 STUB。不要把不同组的文件或整个导出目录加入同一次链接。\n"
    "若 stub_path 为空（JSON 中为 null），表示经校验的 STUB 组不含任何 stub 定义，ZIP 中已省略该空 C 文件，无需链接 STUB。\n"
    "若 stub_symbols 为空（JSON 中为 []，CSV 中为空白），表示该被测函数自身不使用任何 AMSTB_* 符号；"
    "当它与同组其他函数共用非空冻结组时，仍会保留经校验的共享 stub_path。\n"
    "若 stub_symbols 为 unknown（JSON 中为 null），表示非空历史或非标准 C 文件已保守保留，无法从规范标注确定符号列表。\n"
    "stub-export.json（拆批导出时为 part-NNNN/stub-export.json）保留 ut-agent 原始输出，实际 ZIP 路径以 silver-manifest.json 与 stub-index.csv 为准。\n"
    "导出不代表 WinAMS 编译成功或目标机验收通过。\n"
)


def list_candidates(project_id: int, batch_id: int) -> list[dict]:
    """Return only availability metadata for the entire selected batch."""
    jobs = (UtJob.query.options(load_only(UtJob.generation))
            .filter_by(project_id=project_id, batch_id=batch_id).order_by(UtJob.id))
    return [{"id": job.id, "batch_id": batch_id,
             "generation": {"row": job.generation["row"], "testcsv": True, "stub": True}}
            for job in jobs if job.has_generated_stub]


def project_job_ids(project_id: int) -> list[int]:
    jobs = (UtJob.query.join(UtJob.target)
            .options(load_only(UtJob.target_id, UtJob.generation))
            .filter(UtJob.project_id == project_id, UtTarget.project_id == project_id,
                    UtTarget.in_index.is_(True))
            .order_by(UtJob.id.desc()).yield_per(256))
    latest = {}
    for job in jobs:
        if job.target_id not in latest and job.has_generated_stub:
            latest[job.target_id] = job.id
    return sorted(latest.values())


def _checked_path(root: Path, path: Path, *, directory: bool = False) -> Path:
    if not path.is_relative_to(root) or ".." in path.parts:
        raise ValueError(f"路径越界：{path.name}")
    current = root
    parts = path.relative_to(root).parts
    for index, part in enumerate(parts):
        current /= part
        info = current.lstat()
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"不允许符号链接或重解析点：{current.name}")
        is_directory = directory or index < len(parts) - 1
        if not (stat.S_ISDIR(info.st_mode) if is_directory else stat.S_ISREG(info.st_mode)):
            raise ValueError(f"文件类型不正确：{current.name}")
    return path


def _archive_path(name: str) -> str:
    if ("\\" in name or ":" in name or "\0" in name
            or any(part in ("", ".", "..") for part in name.split("/"))):
        raise ValueError(f"ZIP 路径越界或格式无效：{name!r}")
    return name


def _decode_stub_text(data: bytes) -> str | None:
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def _is_empty_stub_text(text: str) -> bool:
    return not text.strip() or _EMPTY_CANONICAL_STUB.fullmatch(text) is not None


def _is_empty_stub(data: bytes) -> bool:
    text = _decode_stub_text(data)
    return text is not None and _is_empty_stub_text(text)


def _trailing_paren_start(text: str) -> int | None:
    if not text.endswith(")"):
        return None
    depth = 0
    open_paren: int | None = None
    for index, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                open_paren = index
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return None
    return open_paren if depth == 0 and open_paren else None


def _match_signature(prefix: str, expected_name: str | None = None) -> str | None:
    if any(token in prefix for token in ("{", "}", ";", "/*", "*/", "//")):
        return None
    open_paren = _trailing_paren_start(prefix)
    if open_paren is None:
        return None
    head = prefix[:open_paren].rstrip(" \t")
    if expected_name is not None:
        if not head.endswith(expected_name):
            return None
        return expected_name if _STUB_RETURN_TYPE.fullmatch(head[:-len(expected_name)]) else None
    match = _STUB_DECL_HEAD.fullmatch(head)
    return match.group(1) if match else None


def _parse_stub_prelude(lines: list[str]) -> tuple[bool, list[str]] | None:
    if not any(line.strip() for line in lines):
        return False, []
    text = "\n".join(lines) + "\n"
    full_match = _FULL_PRELUDE.match(text)
    if full_match is not None:
        has_guard, remainder = True, text[full_match.end():]
    else:
        minimal_match = _MINIMAL_PRELUDE.match(text)
        if minimal_match is None:
            return None
        has_guard, remainder = False, text[minimal_match.end():]
    declared: list[str] = []
    seen: set[str] = set()
    for line in remainder.split("\n"):
        if not line.strip():
            continue
        suffix = _STUB_DECL_SUFFIX.search(line)
        if suffix is None:
            return None
        symbol = _match_signature(line[:suffix.start()])
        if symbol is None or symbol in seen:
            return None
        seen.add(symbol)
        declared.append(symbol)
    return has_guard, declared


def _consume_stub_body(lines: list[str], start: int) -> int | None:
    if start >= len(lines) or lines[start] != "{":
        return None
    depth = 1
    index = start + 1
    while index < len(lines):
        line = lines[index]
        if line == "}" and depth == 1:
            return index + 1
        if line and line[0] not in (" ", "\t"):
            return None
        if "WINAMS_STUB" in line or _STUB_BODY_CALL.search(line):
            return None
        for ch in line:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth < 1:
                    return None
        index += 1
    return None


def _stub_symbols(data: bytes) -> list[str] | None:
    text = _decode_stub_text(data)
    if text is None:
        return None
    if _is_empty_stub_text(text):
        return []
    lines = text.split("\n")
    separators = [index for index, line in enumerate(lines) if line == _STUB_SEPARATOR]
    if len(separators) != 1:
        return None
    prelude = _parse_stub_prelude(lines[:separators[0]])
    if prelude is None:
        return None
    has_guard, declared = prelude
    rest = lines[separators[0] + 1:]
    index, total = 0, len(rest)
    symbols: list[str] = []
    defined_callees: dict[str, str] = {}
    while index < total:
        while index < total and not rest[index].strip():
            index += 1
        if index >= total:
            break
        marker_line = rest[index]
        marker = _STUB_MARKER.fullmatch(marker_line)
        if marker is None:
            break
        if marker_line.count("/*") != 1 or marker_line.count("*/") != 1:
            return None
        raw_callee, symbol = marker.group("raw"), marker.group("symbol")
        if symbol in defined_callees:
            return None
        index += 1
        if index < total and rest[index] == f"/*    {raw_callee} => Stub */":
            index += 1
        if index >= total or _match_signature(rest[index], expected_name=symbol) is None:
            return None
        next_index = _consume_stub_body(rest, index + 1)
        if next_index is None:
            return None
        symbols.append(symbol)
        defined_callees[symbol] = raw_callee
        index = next_index
    if not symbols or not set(declared).issubset(defined_callees):
        return None
    while index < total and not rest[index].strip():
        index += 1
    if index < total and rest[index] == _STUB_ALIAS_HEADER:
        index += 1
        seen_aliases: set[str] = set()
        while index < total:
            line = rest[index]
            suffix = _STUB_ALIAS_SUFFIX.search(line)
            if suffix is None:
                break
            symbol = suffix.group("symbol")
            raw_callee = defined_callees.get(symbol)
            if (raw_callee is None or symbol in seen_aliases
                    or _match_signature(line[:suffix.start()], expected_name=raw_callee) is None):
                return None
            seen_aliases.add(symbol)
            index += 1
        if not seen_aliases:
            return None
    while index < total and not rest[index].strip():
        index += 1
    while total > index and not rest[total - 1].strip():
        total -= 1
    expected_footer = list(_STUB_FOOTER) if has_guard else []
    if rest[index:total] != expected_footer:
        return None
    return symbols


def _read_unit_stub(root: Path, receipt: dict) -> bytes:
    artifact = receipt["artifacts"]["stub"]
    data = _checked_path(root, Path(artifact["path"])).read_bytes()
    if hashlib.sha256(data).hexdigest() != artifact["sha256"]:
        raise ValueError("生成 STUB SHA-256 与回执不一致")
    return data


def _stub_index_csv(entries: list[dict]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(["function", "source_rel", "job_id", "stub_path", "stub_symbols"])
    for entry in entries:
        symbols = entry["stub_symbols"]
        symbol_cell = "unknown" if symbols is None else ";".join(symbols)
        writer.writerow([
            entry["function"],
            entry["source_rel"],
            entry["job_id"],
            entry["stub_path"] or "",
            symbol_cell,
        ])
    return buffer.getvalue().encode("utf-8-sig")


def _stub_binding(root: Path, receipt: dict) -> tuple[str, str]:
    artifacts = receipt["artifacts"]
    summary = json.loads(Path(artifacts["intent_summary"]["path"]).read_bytes())
    if not isinstance(summary, dict):
        raise TypeError("生成摘要格式无效")
    group = summary.get("stub_group")
    if group is None:
        return "legacy-unit", artifacts["stub"]["sha256"]
    if not isinstance(group, dict):
        raise TypeError("冻结的 STUB 组绑定格式无效")
    group_id, digest, unit_rel = group.get("id"), group.get("sha256"), group.get("unit_rel")
    if (not isinstance(group_id, str) or not _SHA256.fullmatch(group_id)
            or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            or not isinstance(unit_rel, str)
            or root / _archive_path(unit_rel) != Path(receipt["unit"]["output_dir"])):
        raise ValueError("冻结的 STUB 组与生成回执不一致")
    _checked_path(root, root / ".winams-stub-groups" / group_id / _STUB)
    return "generated-group", digest


def _job_receipt(workspace: Path, batch_dir: Path, job: UtJob, batch: UtBatch) -> tuple[Path, dict]:
    generation = job.generation or {}
    if not job.has_generated_stub:
        raise ServiceError(f"作业 #{job.id} 缺少生成行号、TestCsv、Typed IR 或 STUB",
                           code="STUB_NOT_READY")
    row = generation["row"]
    root = batch_dir / "generation"
    path = root / "unit-ready" / f"row-{row}.json"
    try:
        _checked_path(workspace, path)
    except FileNotFoundError as exc:
        raise ServiceError(f"作业 #{job.id} 缺少生成回执 {path.name}", code="STUB_NOT_READY") from exc
    receipt = read_receipt(path, root)
    unit, artifacts = receipt["unit"], receipt["artifacts"]
    provenance = receipt["provenance"]
    if (not job.target or job.target.project_id != job.project_id
            or not isinstance(provenance.get("project_id"), str) or not provenance["project_id"]
            or provenance != batch.provenance
            or type(unit.get("row")) is not int or unit["row"] != row
            or unit.get("source_rel") != job.target.source_rel
            or unit.get("function") != job.target.function
            or unit.get("status") != job.generation_status
            or unit.get("error") is not None
            or any(unit.get(key) != generation.get(key)
                   for key in ("output_dir", "testcsv", "stub", "ir_json"))):
        raise ValueError(f"作业 #{job.id} 的生成回执与作业或批次身份不一致")
    _archive_path(unit["source_rel"])
    if not {"testcsv", "stub", "ir_json", "intent_summary"} <= artifacts.keys():
        raise ValueError(f"作业 #{job.id} 的生成回执缺少 TestCsv、Typed IR 或 STUB 哈希")
    _checked_path(root, Path(unit["output_dir"]), directory=True)
    for artifact in artifacts.values():
        _checked_path(root, Path(artifact["path"]))
    return path, receipt


def _silver_entry(job: UtJob, receipt: dict, attempt: UtAttempt | None,
                  baseline_sha: str | None, binding: tuple[str, str]) -> dict:
    artifact_sha = receipt["artifacts"]["testcsv"]["sha256"]
    if baseline_sha != artifact_sha:
        raise ValueError(f"作业 #{job.id} 的 TestCsv SHA-256 与登记的生成版本不一致")
    if job.current_attempt_id is not None and attempt is None:
        raise ValueError(f"作业 #{job.id} 缺少登记的当前版本")
    machine = ((job.generation.get("review_trace") or {}).get("machine") or {})
    verdict = job.last_verdict or None
    if (attempt and machine.get("attempt_id") == attempt.id
            and machine.get("csv_sha256") == attempt.csv_sha256):
        verdict = machine.get("machine_verdict") or None
    unit = receipt["unit"]
    return {
        "project_id": job.project_id, "batch_id": job.batch_id, "job_id": job.id,
        "function": unit["function"], "source_rel": unit["source_rel"], "row": unit["row"],
        "generation_status": job.generation_status, "job_state": job.state,
        "machine_verdict": verdict, "generator_testcsv_sha256": artifact_sha,
        "current_attempt_id": job.current_attempt_id,
        "current_attempt_origin": attempt.origin if attempt else None,
        "current_attempt_csv_sha256": (attempt.csv_sha256 or None) if attempt else None,
        "group_binding": binding[0],
        "generated_stub_sha256": receipt["artifacts"]["stub"]["sha256"],
        "stub_sha256": binding[1],
    }


def _collect_groups(workspace: Path, out: Path, result: dict, receipts: list[dict],
                    entries: list[dict], archived: dict[str, tuple[dict, bytes]]) -> bytes:
    manifest_path = out / _MANIFEST
    if result.get("output_root") != str(out) or result.get("manifest_path") != str(manifest_path):
        raise ValueError("ut-agent 导出清单路径与指定目录不一致")
    manifest_bytes = _checked_path(workspace, manifest_path).read_bytes()
    manifest = json.loads(manifest_bytes)
    units = result.get("units")
    groups = result.get("groups")
    if (manifest != {key: value for key, value in result.items()
                     if key not in ("output_root", "manifest_path")}
            or not isinstance(units, list) or len(units) != len(receipts)
            or not isinstance(groups, list) or not groups or len(groups) > len(units)):
        raise ValueError("ut-agent 导出清单与返回的 STUB 组或作业不一致")
    indexed = {}
    for group in groups:
        group_id = group.get("group_id") if isinstance(group, dict) else None
        if not isinstance(group_id, str) or not _SHA256.fullmatch(group_id) or group_id in indexed:
            raise ValueError("ut-agent 返回了无效或重复的 STUB 组 ID")
        path = group.get("stub_path")
        expected = _STUB if len(groups) == 1 else f"groups/{group_id}/{_STUB}"
        if not isinstance(path, str) or _archive_path(path) != expected:
            raise ValueError(f"STUB 组 {group_id} 的文件路径无效、重复或越界")
        indexed[group_id] = group
    batch_ids = {}
    for unit, receipt, entry in zip(units, receipts, entries):
        group_id = unit.get("group_id") if isinstance(unit, dict) else None
        group = indexed.get(group_id) if isinstance(group_id, str) else None
        if group is None:
            raise ValueError(f"作业 #{entry['job_id']} 缺少有效的 STUB 组")
        identity = {key: entry[key] for key in (
            "function", "source_rel", "row", "generation_status", "stub_sha256",
            "generated_stub_sha256", "group_binding")}
        identity.update(project_id=receipt["provenance"]["project_id"],
                        provenance=receipt["provenance"],
                        function_ir_sha256=receipt["artifacts"]["ir_json"]["sha256"],
                        testcsv_sha256=entry["generator_testcsv_sha256"],
                        stub_path=group["stub_path"])
        if (type(unit.get("row")) is not int
                or any(unit.get(key) != value for key, value in identity.items())
                or group.get("binding") != entry["group_binding"]
                or group.get("stub_sha256") != entry["stub_sha256"]):
            raise ValueError(f"作业 #{entry['job_id']} 的导出身份、STUB 组绑定或哈希不一致")
        if batch_ids.setdefault(group_id, entry["batch_id"]) != entry["batch_id"]:
            raise ValueError(f"STUB 组 {group_id} 对应多个生成批次")
        entry["group_id"] = group_id
    if batch_ids.keys() != indexed.keys():
        raise ValueError("ut-agent 返回了未绑定作业的 STUB 组")
    for group_id, group in indexed.items():
        data = _checked_path(workspace, out / group["stub_path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != group["stub_sha256"]:
            raise ValueError(f"STUB 组 {group_id} 的导出 STUB SHA-256 不一致")
        metadata = {key: group[key] for key in ("group_id", "binding", "stub_sha256")}
        metadata["batch_id"] = batch_ids[group_id]
        previous = archived.get(group_id)
        if previous is not None and previous[0] != metadata:
            raise ValueError(f"重复的 STUB 组 {group_id} 的批次、绑定或 SHA-256 不一致")
        archived.setdefault(group_id, (metadata, data))
    return manifest_bytes


def _bridge_groups(paths: list[Path], receipts: list[dict]) -> list[slice]:
    groups = []
    start = argument_size = 0
    targets = set()
    for index, (path, receipt) in enumerate(zip(paths, receipts)):
        unit = receipt["unit"]
        target = (receipt["provenance"]["project_id"], Path(unit["source_rel"]), unit["function"])
        argument = subprocess.list2cmdline(["--unit-ready", str(path)]) + " "
        size = len(argument.encode("utf-16-le")) // 2
        if index > start and (index - start >= MAX_JOBS
                              or argument_size + size > _BRIDGE_ARGUMENT_LIMIT or target in targets):
            groups.append(slice(start, index))
            start, argument_size = index, 0
            targets.clear()
        targets.add(target)
        argument_size += size
    groups.append(slice(start, len(paths)))
    return groups


def build_archive(project_id: int, job_ids: list[int], actor_id: int,
                  *, project_scope: bool = False) -> tuple[bytes, str]:
    if not job_ids:
        raise ServiceError("项目中没有可导出的 STUB", code="NOT_FOUND")
    indexed = {job.id: job for job in UtJob.query.filter(
        UtJob.project_id == project_id, UtJob.id.in_(job_ids))}
    for job_id in job_ids:
        if job_id not in indexed:
            raise ServiceError(f"项目中不存在作业 #{job_id}", code="NOT_FOUND")
    jobs = [indexed[job_id] for job_id in job_ids]
    batch_ids = list(dict.fromkeys(job.batch_id for job in jobs))
    batches = {batch.id: batch for batch in UtBatch.query.filter(
        UtBatch.project_id == project_id, UtBatch.id.in_(batch_ids))}
    if len(batches) != len(batch_ids):
        raise ServiceError("作业所属批次与项目不一致", code="INTEGRITY_ERROR")
    attempts, baseline_shas = {}, {}
    current_ids = [job.current_attempt_id for job in jobs if job.current_attempt_id is not None]
    attempt_rows = (UtAttempt.query.options(load_only(
        UtAttempt.job_id, UtAttempt.origin, UtAttempt.csv_path, UtAttempt.csv_sha256))
        .filter(UtAttempt.job_id.in_(job_ids),
                (UtAttempt.id.in_(current_ids)) | (UtAttempt.origin == UtAttempt.ORIGIN_GENERATOR)))
    for attempt in attempt_rows:
        attempts[attempt.job_id, attempt.id] = attempt
        if attempt.origin == UtAttempt.ORIGIN_GENERATOR:
            baseline_shas[attempt.job_id, attempt.csv_path] = attempt.csv_sha256
    workspace = Path(current_app.config["WORKSPACE_DIR"]).resolve()
    paths, receipts, entries = [], [], []
    try:
        for job in jobs:
            batch_dir = workspace / "ut" / f"p{project_id}" / f"b{job.batch_id}"
            try:
                path, receipt = _job_receipt(workspace, batch_dir, job, batches[job.batch_id])
                root = batch_dir / "generation"
                entry = _silver_entry(
                    job, receipt, attempts.get((job.id, job.current_attempt_id)),
                    baseline_shas.get((job.id, job.reference_csv)),
                    _stub_binding(root, receipt))
                if project_scope:
                    entry["stub_symbols"] = _stub_symbols(_read_unit_stub(root, receipt))
                entries.append(entry)
            except (OSError, TypeError, ValueError, RuntimeError) as exc:
                raise ServiceError(f"作业 #{job.id} 的生成回执校验失败：{exc}",
                                   code="INTEGRITY_ERROR") from exc
            paths.append(path)
            receipts.append(receipt)
        chunks = _bridge_groups(paths, receipts)
        bridge = pipeline.get_bridge()
        buffer = io.BytesIO()
        parts, archived_groups = [], {}
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for number, chunk in enumerate(chunks, 1):
                prefix = f"part-{number:04d}/" if len(chunks) > 1 else ""
                with tempfile.TemporaryDirectory(
                        prefix=".stub-export-", dir=paths[chunk.start].parents[2]) as temporary:
                    out = Path(temporary) / "export"
                    result = bridge.export_stubs(paths[chunk], out)
                    manifest_bytes = _collect_groups(
                        workspace, out, result, receipts[chunk], entries[chunk], archived_groups)
                archive.writestr(prefix + _MANIFEST, manifest_bytes)
                if prefix:
                    parts.append({"manifest": prefix + _MANIFEST, "job_ids": job_ids[chunk]})
            selected_groups = (
                {group_id: item for group_id, item in archived_groups.items()
                 if not _is_empty_stub(item[1])}
                if project_scope else archived_groups
            )
            groups = []
            group_paths = {}
            for group_id, (metadata, content) in selected_groups.items():
                name = _STUB if len(selected_groups) == 1 else f"groups/{group_id}/{_STUB}"
                archive.writestr(name, content)
                group_paths[group_id] = name
                groups.append({**metadata, "stub_path": name})
            for entry in entries:
                entry["stub_path"] = (
                    group_paths.get(entry["group_id"]) if project_scope
                    else group_paths[entry["group_id"]]
                )
            manifest = {"units": entries, "groups": groups, **({"parts": parts} if parts else {})}
            if project_scope:
                archive.writestr(_INDEX_CSV, _stub_index_csv(entries))
            archive.writestr("silver-manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            archive.writestr("README.txt", _PROJECT_README if project_scope else _README)
        data = buffer.getvalue()
    except BridgeError as exc:
        raise ServiceError(f"ut-agent 导出 STUB 失败：{exc}", code="STUB_BRIDGE_ERROR") from exc
    except (OSError, TypeError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ServiceError(f"生成 STUB ZIP 失败：{exc}", code="STUB_EXPORT_ERROR") from exc
    batch_id = batch_ids[0] if len(batch_ids) == 1 else None
    audit.record("ut.stubs.export", actor_id=actor_id, project_id=project_id,
                 object_type="ut_project" if project_scope else "ut_batch",
                 object_id=project_id if project_scope else batch_id,
                 batch_id=str(batch_id) if batch_id is not None else None, commit=True,
                 new_value={"project_id": project_id, "batch_id": batch_id, "batch_ids": batch_ids,
                            "job_ids": job_ids, "count": len(entries),
                            "stub_sha256": {str(entry["job_id"]): entry["stub_sha256"]
                                            for entry in entries}})
    batch_suffix = f"-b{batch_id}" if batch_id is not None and not project_scope else ""
    return data, f"ut-stubs-p{project_id}{batch_suffix}.zip"
