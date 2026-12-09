"""Worker-only Silver queue consumers for the durable model upload outbox."""
import logging

from huey import crontab

from .huey_app import huey

log = logging.getLogger(__name__)


def publish_upload(job_id):
    """Best-effort wake after commit. Never run a builder in the web process."""
    if not huey.immediate:
        try:
            run_model_upload(job_id)
        except Exception:
            # The persisted queued receipt is the source of truth. A worker
            # tick recovers it even if the web process died before this call.
            log.exception("Model upload %s wake failed; worker will recover", job_id)


@huey.task()
def run_model_upload(job_id):
    from ..services.model_upload_service import process_upload
    from .tasks import _get_app

    with _get_app().app_context():
        process_upload(job_id)


@huey.periodic_task(crontab(minute="*"))
def recover_model_uploads():
    from ..extensions import db
    from ..models import ModelUploadJob
    from ..services.model_upload_service import process_upload, recover_interrupted
    from .tasks import _get_app

    with _get_app().app_context():
        recover_interrupted()
        # Execute from the durable backlog rather than publishing a new copy of
        # every waiting job every minute. Claims plus per-epoch workspaces make
        # lost or duplicate Huey deliveries harmless.
        pending = [pk for pk, in db.session.query(ModelUploadJob.id).filter_by(status="queued")
                   .order_by(ModelUploadJob.id).limit(16)]
        db.session.rollback()
        for pk in pending:
            process_upload(pk)


@huey.periodic_task(crontab(hour="3", minute="17"))
def clean_model_uploads():
    from ..services.model_upload_service import reap_staged_files
    from .tasks import _get_app

    with _get_app().app_context():
        reap_staged_files()
