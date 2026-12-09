"""Package the selected jobs' current candidate CSVs, without implying approval."""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from collections import Counter
from pathlib import PureWindowsPath

from sqlalchemy.orm import load_only

from ...extensions import db
from ...models import UtAttempt, UtJob, UtTarget
from ..lanmatrix.errors import ServiceError
from . import pipeline

MAX_JOBS = 100
MAX_TOTAL_BYTES = 64 * 1024 * 1024
_UNSAFE = re.compile(r'[\x00-\x1f<>:"|?*/\\]')


def _component_ok(part: object) -> bool:
    return bool(isinstance(part, str) and part and part not in (".", "..") and not part.endswith((" ", "."))
                and not _UNSAFE.search(part) and not PureWindowsPath(part).is_reserved())


def _member_path(source: str, function: str) -> str:
    # Validate stored metadata too. Never strip a drive or ".." and pretend
    # we know the correct relative source hierarchy.
    parts = source.replace("\\", "/").split("/") if isinstance(source, str) else []
    while parts and parts[0] == ".":
        parts.pop(0)
    if not parts or not all(map(_component_ok, parts)) or not _component_ok(function):
        raise ServiceError("无有效的相对源文件路径或函数目录", code="INTEGRITY_ERROR")
    name = pipeline.candidate_csv_name(function)
    return "/".join([*parts, function, "TestCsv", name])


def _path_key(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


def build_archive(project_id: int, job_ids: list[int]) -> tuple[bytes, str]:
    if (not isinstance(job_ids, list) or not 1 <= len(job_ids) <= MAX_JOBS
            or any(type(i) is not int or not 1 <= i <= 2_147_483_647 for i in job_ids)
            or len(set(job_ids)) != len(job_ids)):
        raise ServiceError(f"请提供 1 至 {MAX_JOBS} 个不重复的作业正整数 ID", code="BAD_REQUEST")

    # One snapshot pins the source, function and immutable attempt for every
    # selected job. Refuse a dangling candidate or one belonging to another job.
    rows = (db.session.query(UtJob.id, UtTarget.source_rel, UtTarget.function, UtAttempt)
            .select_from(UtJob)
            .join(UtTarget, (UtTarget.id == UtJob.target_id) & (UtTarget.project_id == project_id))
            .outerjoin(UtAttempt, (UtAttempt.id == UtJob.current_attempt_id) & (UtAttempt.job_id == UtJob.id))
            .options(load_only(UtAttempt.csv_path, UtAttempt.csv_sha256))
            .filter(UtJob.project_id == project_id, UtJob.id.in_(job_ids))
            .order_by(UtJob.id).all())
    if len(rows) != len(job_ids):
        raise ServiceError("一个或多个作业不存在或不属于当前项目", code="NOT_FOUND")

    entries = []
    for job_id, source, function, attempt in rows:
        if attempt is None or not attempt.csv_path:
            raise ServiceError(f"作业 #{job_id} 当前版本没有 TestCSV", code="NOT_FOUND")
        try:
            path = _member_path(source, function)
        except ServiceError as exc:
            raise ServiceError(f"作业 #{job_id}: {exc}", code=exc.code) from exc
        entries.append((job_id, attempt, path))
    counts = Counter(_path_key(path) for _, _, path in entries)
    buffer = io.BytesIO()
    remaining = MAX_TOTAL_BYTES
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for job_id, attempt, path in entries:
            if counts[_path_key(path)] > 1:
                path = f"{path[:-4]}--job-{job_id}-attempt-{attempt.id}.csv"
            try:
                data = pipeline.read_candidate_csv(attempt, max_bytes=remaining)
            except ServiceError as exc:
                raise ServiceError(f"作业 #{job_id}: {exc}", code=exc.code) from exc
            archive.writestr(path, data)
            remaining -= len(data)
    return buffer.getvalue(), f"testcsv-P{project_id}.zip"
