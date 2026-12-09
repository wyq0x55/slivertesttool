"""Add durable asynchronous project model upload receipts."""
from alembic import op

revision = "0010_model_upload_jobs"
down_revision = "0009_curve_view_books"
branch_labels = None
depends_on = None


def reconcile_model_upload_jobs(bind):
    from app.models import ModelUploadJob

    ModelUploadJob.__table__.create(bind, checkfirst=True)


def upgrade():
    reconcile_model_upload_jobs(op.get_bind())


def downgrade():
    op.drop_table("lm_model_upload_jobs")
