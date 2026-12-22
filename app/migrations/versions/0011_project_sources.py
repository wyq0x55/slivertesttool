"""Add versioned project source-code and test-environment storage."""
from alembic import op

revision = "0011_project_sources"
down_revision = "0010_model_upload_jobs"
branch_labels = None
depends_on = None


def reconcile_project_sources(bind):
    from app.models import ProjectSource

    ProjectSource.__table__.create(bind, checkfirst=True)


def upgrade():
    reconcile_project_sources(op.get_bind())


def downgrade():
    op.drop_table("lm_project_sources")
