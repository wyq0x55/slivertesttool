"""Versioned project source-code and test-environment archives."""
from __future__ import annotations

from ..extensions import db
from .lanmatrix import JSONType, _iso, _utcnow


class ProjectSource(db.Model):
    """Per-project stored snapshot of source code, test harness, specs, or workspace."""

    __tablename__ = "lm_project_sources"

    SOURCE_KINDS = ("product_src", "test_env", "specifications", "workspace")
    EDITABLE_BY_KIND = {
        "product_src": False,
        "test_env": True,
        "specifications": False,
        "workspace": True,
    }
    UPLOAD_MODES = ("zip", "folder")

    __table_args__ = (
        db.CheckConstraint(
            "kind IN ('product_src', 'test_env', 'specifications', 'workspace')",
            name="ck_project_source_kind",
        ),
        db.CheckConstraint(
            "upload_mode IN ('zip', 'folder')",
            name="ck_project_source_upload_mode",
        ),
        db.UniqueConstraint(
            "project_id",
            "kind",
            "revision",
            name="uq_project_source_project_kind_rev",
        ),
        db.Index(
            "uq_project_source_active_kind",
            "project_id",
            "kind",
            unique=True,
            postgresql_where=db.text("is_active IS TRUE"),
            sqlite_where=db.text("is_active = 1"),
        ),
        db.Index("ix_project_source_project_kind", "project_id", "kind", "id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("lm_projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind = db.Column(db.String(24), nullable=False)
    revision = db.Column(db.Integer, nullable=False, default=1)
    name = db.Column(db.String(120), nullable=False)
    version = db.Column(db.String(64), nullable=False, default="")
    note = db.Column(db.Text, nullable=False, default="")
    source_filename = db.Column(db.String(255), nullable=False, default="")
    upload_mode = db.Column(db.String(16), nullable=False, default="zip")
    storage_key = db.Column(db.String(64), nullable=False, unique=True)
    archive_sha256 = db.Column(db.String(64), nullable=False)
    archive_bytes = db.Column(db.BigInteger, nullable=False, default=0)
    file_count = db.Column(db.Integer, nullable=False, default=0)
    total_bytes = db.Column(db.BigInteger, nullable=False, default=0)
    editable = db.Column(db.Boolean, nullable=False, default=False)
    is_active = db.Column(db.Boolean, nullable=False, default=False)
    parent_id = db.Column(
        db.Integer,
        db.ForeignKey("lm_project_sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    manifest = db.Column(JSONType, nullable=False, default=dict)
    created_by = db.Column(
        db.Integer,
        db.ForeignKey("lm_users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, nullable=False, default=_utcnow)

    creator = db.relationship("LMUser", foreign_keys=[created_by])

    def to_dict(self, *, include_manifest: bool = True) -> dict:
        """Return public API metadata without exposing internal filesystem paths."""
        creator_name = ""
        if self.creator is not None:
            creator_name = self.creator.display_name or self.creator.username or ""
        payload = {
            "id": self.id,
            "project_id": self.project_id,
            "kind": self.kind,
            "revision": self.revision,
            "name": self.name,
            "version": self.version,
            "note": self.note,
            "source_filename": self.source_filename,
            "upload_mode": self.upload_mode,
            "archive_sha256": self.archive_sha256,
            "archive_bytes": self.archive_bytes,
            "file_count": self.file_count,
            "total_bytes": self.total_bytes,
            "editable": bool(self.editable),
            "is_active": bool(self.is_active),
            "parent_id": self.parent_id,
            "created_by": self.created_by,
            "created_by_name": creator_name,
            "created_at": _iso(self.created_at),
        }
        if include_manifest:
            payload["manifest"] = self.manifest if isinstance(self.manifest, dict) else {}
        return payload
