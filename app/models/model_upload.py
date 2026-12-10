"""Durable work receipts. Only a completed upload creates a ProjectModel."""
from __future__ import annotations

from ..extensions import db
from .lanmatrix import JSONType, _iso, _utcnow

_ACTIVE = db.text("status IN ('queued', 'running')")


class ModelUploadJob(db.Model):
    __tablename__ = "lm_model_upload_jobs"
    __table_args__ = (
        db.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')",
                           name="ck_model_upload_status"),
        db.Index("uq_model_upload_active_identity", "project_id", "name", "version",
                 unique=True, postgresql_where=_ACTIVE, sqlite_where=_ACTIVE),
        db.Index("ix_model_upload_project_id", "project_id", "id"),
        db.Index("ix_model_upload_dispatch", "status", "id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("lm_projects.id", ondelete="CASCADE"),
                           nullable=False)
    created_by = db.Column(db.Integer, db.ForeignKey("lm_users.id", ondelete="SET NULL"))
    name = db.Column(db.String(120), nullable=False)
    version = db.Column(db.String(64), nullable=False, default="")
    version_note = db.Column(db.Text, nullable=False, default="")
    input_key = db.Column(db.String(32), nullable=False, unique=True)
    manifest = db.Column(JSONType, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="queued")
    stage = db.Column(db.String(32), nullable=False, default="queued")
    attempts = db.Column(db.Integer, nullable=False, default=0)
    error = db.Column(JSONType)
    model_id = db.Column(db.Integer, db.ForeignKey("lm_project_models.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, nullable=False, default=_utcnow)
    started_at = db.Column(db.DateTime)
    finished_at = db.Column(db.DateTime)

    def public(self, *, include_diagnostics=False):
        # Older receipts contain only the summary, without native evidence.
        error = self.error.copy() if self.error is not None else None
        diagnostics = error.pop("error_diagnostics", None) if error else None
        parts = self.manifest
        files = [parts[k] for k in ("dll", "sbs", "pdb", "sil") if parts.get(k)]
        return {
            "id": self.id, "name": self.name, "version": self.version,
            "status": self.status, "stage": self.stage, "files": files + parts["extra"],
            "model_id": self.model_id, "error": error,
            **({"error_diagnostics": diagnostics} if include_diagnostics and diagnostics else {}),
            "created_at": _iso(self.created_at), "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
        }
