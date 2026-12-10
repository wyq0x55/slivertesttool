"""Manager worklist, not the upload history. Only read bounded public summaries."""
from __future__ import annotations

from sqlalchemy import DateTime, String, case, cast, func, literal, select, true, union_all

from ..extensions import db
from ..models import AuditLog, ModelUploadJob, ProjectModel
from ..models.lanmatrix import _iso
from . import model_upload_service as uploads, project_model_service as models


def _latest_issue(project_id):
    """Choose the newest unresolved submission, not the last worker to finish."""
    job, audit, model = ModelUploadJob, AuditLog, ProjectModel
    value = audit.new_value
    raw_version = func.coalesce(value["version"].as_string(), "")
    # Older rejected requests stored the raw SHA instead of its canonical token.
    version = case((raw_version.regexp_match(models._GIT_SHA_RE.pattern), func.lower(raw_version)),
                   else_=raw_version)
    submitted = func.coalesce(cast(value["submitted_at"].as_string(), DateTime(timezone=True)),
                              audit.created_at)

    def receipts(status):
        return select(literal("job").label("source"), job.id.label("id"), job.name.label("name"),
                      job.version.label("version"), job.created_at.label("submitted")).where(
            job.project_id == project_id, job.status == status)

    def audits(action):
        return select(literal("audit"), audit.id, value["name"].as_string(), version, submitted).where(
            audit.project_id == project_id, audit.object_type == "project_model", audit.action == action)

    failed = union_all(receipts("failed"), audits(models._UPLOAD_FAILURE)).subquery()
    # Before synchronous uploads had an immutable success event, the only
    # evidence of a successful synchronous bundle was its registered model.
    # Never reinterpret the completion time or edited version of a tracked upload.
    original_sync = select(literal("registered"), model.id, model.name,
                           func.coalesce(model.version, ""), model.created_at).where(
        model.project_id == project_id, model.kind == "bundle",
        ~select(job.id).where(job.project_id == project_id, job.model_id == model.id).exists(),
        ~select(audit.id).where(audit.project_id == project_id, audit.action == models._SYNC_SUCCESS,
                                audit.object_id == cast(model.id, String)).exists())
    succeeded = union_all(receipts("succeeded"), audits(models._SYNC_SUCCESS), original_sync).subquery()
    f, s = failed.c, succeeded.c
    # Job IDs are allocated on admission. Audit IDs are allocated on
    # completion, so compare the original request times for those instead.
    both_jobs = (s.source == "job") & (f.source == "job")
    newer = (both_jobs & (s.id > f.id)) | (~both_jobs & (s.submitted > f.submitted))
    resolved = select(s.id).where(s.name == f.name, s.version == f.version, newer).exists()
    return (select(f.source, f.id).where(~resolved)
            .order_by(f.submitted.desc(), f.id.desc(), f.source).limit(1).subquery("latest_issue"))


def snapshot(project_id):
    job, audit = ModelUploadJob, AuditLog
    active = select(literal("job").label("source"), job.id.label("id"), literal(0).label("priority")).where(
        job.project_id == project_id, job.status.in_(uploads.ACTIVE))
    issue = _latest_issue(project_id).c
    visible = union_all(active, select(issue.source, issue.id, literal(1))).subquery("visible_uploads")
    # Publication is serialized under the project lock. This changes even when
    # a fast job was never polled or concurrent jobs finish out of submission order.
    published = select(func.max(ProjectModel.id).label("latest")).where(
        ProjectModel.project_id == project_id).subquery("published")
    # One PostgreSQL statement/snapshot: a fast transition can't be both an
    # active and a failed row, or fall in between two independent reads.
    v = visible.c
    statement = (select(published.c.latest, job, audit.id.label("audit_id"), audit.created_at,
                        *(audit.new_value[k].as_string().label(k) for k in ("name", "version", "stage")))
                 .select_from(published).outerjoin(visible, true())
                 .outerjoin(job, (v.source == "job") & (job.id == v.id))
                 .outerjoin(audit, (v.source == "audit") & (audit.id == v.id))
                 .order_by(v.priority, v.id.desc()))
    jobs, legacy, latest_model = [], None, None
    for row in db.session.execute(statement):
        latest_model = row.latest
        if row.ModelUploadJob is not None:
            item = row.ModelUploadJob.public()
            if item["error"]:
                item["error"] = {k: item["error"].get(k) for k in ("stage", "message", "hint")}
            jobs.append(item)
        elif row.audit_id is not None:
            # Never include console, exception, local paths or raw audit messages in polling.
            legacy = dict(id=row.audit_id, name=row.name, version=row.version, stage=row.stage,
                          created_at=_iso(row.created_at))
    return {"upload_jobs": jobs, "legacy_failure": legacy, "latest_model_id": latest_model}
