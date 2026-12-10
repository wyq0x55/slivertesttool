"""Acceptance boundary: transferring bytes is a browser action, building a model is not.

All data lives in the project's disposable PostgreSQL fixture and temporary file
trees; the mock runner writes a synthetic .sil, never opening Silver or a seat.
"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest

from app.extensions import db
from app.models import LMUser, Project, ProjectMember
from app.services import project_model_service as models


CSRF = {"X-CSRF-Token": "upload-qa"}


def login(client, uid):
    with client.session_transaction() as session:
        session["lm_user_id"] = uid
        session["csrf_token"] = CSRF["X-CSRF-Token"]


@pytest.fixture
def project(app_ctx, client, monkeypatch, tmp_path):
    monkeypatch.setattr(app_ctx.config_obj, "MODEL_DIR", tmp_path / "models")
    with app_ctx.app_context():
        admin = LMUser.query.filter_by(username=app_ctx.config_obj.LM_ADMIN_USER).one()
        row = Project(code="ASYNC-UPLOAD", name="Synthetic project", owner_id=admin.id)
        db.session.add(row)
        db.session.commit()
        pid, uid = row.id, admin.id
    login(client, uid)
    return pid


def root(pid):
    return f"/api/v1/projects/{pid}/models"


def bundle(version="v1", **overrides):
    return {
        "name": "Plant", "version": version, "version_note": "fixture note",
        "dll": (BytesIO(b"test dll"), "plant.dll"),
        "sbs": (BytesIO(b"test sbs"), "plant.sbs"),
        "pdb": (BytesIO(b"test pdb"), "plant.pdb"),
        **overrides,
    }


def submit(client, pid, version="v1", **files):
    return client.post(root(pid) + "/upload-jobs", data=bundle(version, **files), headers=CSRF)


def accepted(client, pid, version="v1", **files):
    reply = submit(client, pid, version, **files)
    assert reply.status_code == 202, reply.get_data(as_text=True)
    return reply.json["data"]["upload_job"]


def get_job(client, pid, jid):
    return client.get(f"{root(pid)}/upload-jobs/{jid}").json["data"]["upload_job"]


def get_jobs(client, pid):
    return client.get(root(pid) + "/upload-jobs").json["data"]["upload_jobs"]


def get_board(client, pid):
    reply = client.get(root(pid) + "/upload-jobs?view=board")
    assert reply.status_code == 200 and reply.headers["Cache-Control"] == "no-store"
    return reply.json["data"]


def get_models(client, pid):
    return client.get(root(pid)).json["data"]["models"]


def run_job(app, jid):
    # A worker (or redelivery) has a fresh app/request-independent DB session.
    from app.services.model_upload_service import process_upload

    with app.app_context():
        return process_upload(jid)


def test_large_pdb_staged_in_bounded_blocks_preserves_bytes(app_ctx, client, project, monkeypatch):
    from werkzeug.datastructures import FileStorage
    from app.models import ModelUploadJob
    from app.services import model_upload_service as uploads

    # Non-uniform bytes spanning multiple blocks plus a short final read.
    symbols = bytes(range(251)) * 10003
    reads = []
    save = FileStorage.save

    def record_reads(part, destination, *args, **kwargs):
        if part.name == "pdb":
            original = part.stream.read

            def read(size=-1):
                # No unbounded read (the default limit is 512 MiB per request).
                assert 0 < size <= 1024 * 1024
                result = original(size)
                reads.append(len(result))
                return result

            monkeypatch.setattr(part.stream, "read", read)
        return save(part, destination, *args, **kwargs)

    monkeypatch.setattr(FileStorage, "save", record_reads)
    job = accepted(client, project, pdb=(BytesIO(symbols), "plant.pdb"))
    assert sum(reads) == len(symbols)
    # Bound disk-copy read calls without making elapsed time a CI assertion.
    assert len(reads) <= 8
    with app_ctx.app_context():
        key = db.session.get(ModelUploadJob, job["id"]).input_key
        assert (uploads._input_dir(app_ctx.config_obj, key) / "plant.pdb").read_bytes() == symbols


def test_receipt_outlives_browser_and_only_worker_publishes_a_model(app_ctx, client, project, monkeypatch):
    generated = []
    real_generate = models._generate_sil

    def generate(*args, **kwargs):
        generated.append(True)
        return real_generate(*args, **kwargs)

    monkeypatch.setattr(models, "_generate_sil", generate)
    job = accepted(client, project, "  1A2B3C4  ",
                   extra=[(BytesIO(b"child bytes"), "child.dll"),
                          (BytesIO(b"child symbols"), "child.pdb")],
                   sbs=(BytesIO(b"sub_module(child.dll)"), "plant.sbs"))
    assert generated == []  # including in the suite's HUEY_IMMEDIATE mode
    assert job["status"] == "queued" and job["model_id"] is None
    assert job["version"] == "1a2b3c4" and job["name"] == "Plant"
    assert set(job["files"]) == {"plant.dll", "plant.sbs", "plant.pdb", "child.dll", "child.pdb"}
    assert get_models(client, project) == []

    # The original request and browser session are gone.
    reopened = app_ctx.test_client()
    with app_ctx.app_context():
        admin = LMUser.query.filter_by(username=app_ctx.config_obj.LM_ADMIN_USER).one()
        login(reopened, admin.id)
    assert [entry["id"] for entry in get_jobs(reopened, project)] == [job["id"]]
    run_job(app_ctx, job["id"])
    run_job(app_ctx, job["id"])  # delivery replay after durable success
    assert generated == [True]
    result = get_job(reopened, project, job["id"])
    assert result["status"] == "succeeded" and result["finished_at"]
    ready, = get_models(reopened, project)
    assert ready["id"] == result["model_id"] and ready["is_current"]
    assert ready["ref"] == "Plant@1a2b3c4" and ready["version_note"] == "fixture note"
    output = Path(ready["path"])
    assert output.is_file()
    assert (output.parent / "child.dll").read_bytes() == b"child bytes"


def test_failed_generation_is_visible_does_not_replace_ready_model_and_can_retry(
        app_ctx, client, project, monkeypatch):
    initial = client.post(root(project) + "/upload", data=bundle("v1"), headers=CSRF)
    assert initial.status_code == 201  # preserve existing synchronous API clients
    old, = get_models(client, project)
    old_bytes = Path(old["path"]).read_bytes()
    new = accepted(client, project, "v2")
    assert submit(client, project, "v2").status_code == 409
    assert get_models(client, project) == [old]

    def fail(*args, **kwargs):
        raise models.ModelBuildError("silver_add_module", "Cannot load synthetic module",
                                     detail="fixture diagnostics", hint="Check fixture dependency")

    with monkeypatch.context() as fake:
        fake.setattr(models, "_generate_sil", fail)
        run_job(app_ctx, new["id"])

    failed = get_job(client, project, new["id"])
    assert failed["status"] == "failed" and failed["model_id"] is None
    assert failed["error"]["stage"] == "silver_add_module"
    assert failed["error"]["message"] and failed["error"]["hint"]
    board = get_board(client, project)
    assert [j["id"] for j in board["upload_jobs"]] == [new["id"]]
    assert "error_diagnostics" not in board["upload_jobs"][0]
    history = client.get(root(project) + "?include_upload_failures=1").json["data"]
    assert [error["upload_job_id"] for error in history["upload_failures"]] == [new["id"]]
    assert get_models(client, project) == [old]

    retry = accepted(client, project, "v2")
    assert retry["id"] != new["id"]
    assert [j["id"] for j in get_board(client, project)["upload_jobs"]] == [retry["id"], new["id"]]
    run_job(app_ctx, retry["id"])
    ready = get_models(client, project)
    assert get_board(client, project) == {
        "upload_jobs": [], "legacy_failure": None, "latest_model_id": ready[-1]["id"]}
    assert [j["id"] for j in get_jobs(client, project)] == [retry["id"], new["id"]]
    assert get_job(client, project, new["id"])["status"] == "failed"
    assert [(m["version"], m["is_current"]) for m in ready] == [("v1", False), ("v2", True)]
    assert Path(old["path"]).read_bytes() == old_bytes
    with app_ctx.app_context():
        assert models.resolve_ref(project, "Plant@v1")[0] == old["id"]


def test_parallel_deliveries_cannot_generate_twice(app_ctx, client, project, monkeypatch):
    entered, release = Event(), Event()
    calls = []
    real_generate = models._generate_sil

    def generate(*args, **kwargs):
        calls.append(True)
        entered.set()
        assert release.wait(20), "test did not release fake Silver"
        return real_generate(*args, **kwargs)

    monkeypatch.setattr(models, "_generate_sil", generate)
    jid = accepted(client, project)["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run_job, app_ctx, jid)
        try:
            assert entered.wait(15)
            repeat = pool.submit(run_job, app_ctx, jid)
            assert get_job(client, project, jid)["status"] == "running"
            assert get_models(client, project) == []
        finally:
            release.set()
        first.result(timeout=15)
        repeat.result(timeout=15)
    assert len(calls) == 1
    assert get_job(client, project, jid)["status"] == "succeeded"
    assert len(get_models(client, project)) == 1


def test_interrupted_claim_can_be_recovered_from_durable_inputs(app_ctx, client, project):
    from app.models import ModelUploadJob
    from app.services.model_upload_service import recover_interrupted

    jid = accepted(client, project)["id"]
    # Emulate the last durable database state left by a terminated worker. The
    # new worker has no old Python objects or file handles from the request.
    with app_ctx.app_context():
        db.session.get(ModelUploadJob, jid).status = "running"
        db.session.commit()
    with app_ctx.app_context():
        recover_interrupted()
    assert get_job(client, project, jid)["status"] == "queued"
    run_job(app_ctx, jid)
    assert get_job(client, project, jid)["status"] == "succeeded"
    with app_ctx.app_context():
        recover_interrupted()
    assert get_job(client, project, jid)["status"] == "succeeded"
    assert len(get_models(client, project)) == 1


def test_project_scope_manage_permission_and_csrf(app_ctx, client, project):
    job = accepted(client, project)
    with app_ctx.app_context():
        other = Project(code="OTHER-QA", name="Other project")
        reader = LMUser(username="qa-reader", display_name="QA Reader")
        reader.set_password("fixture-only")
        db.session.add_all([other, reader])
        db.session.flush()
        db.session.add(ProjectMember(project_id=project, user_id=reader.id, role="reader"))
        db.session.commit()
        other_id, reader_id = other.id, reader.id

    assert get_jobs(client, other_id) == []
    assert get_board(client, other_id) == {"upload_jobs": [], "legacy_failure": None, "latest_model_id": None}
    assert client.get(f"{root(other_id)}/upload-jobs/{job['id']}").status_code == 404
    assert client.post(root(project) + "/upload-jobs", data=bundle("v2")).status_code == 403

    login(client, reader_id)
    assert client.get(root(project)).status_code == 200
    assert client.get(root(project) + "/upload-jobs").status_code == 403
    assert client.get(root(project) + "/upload-jobs?view=board").status_code == 403
    assert client.get(f"{root(project)}/upload-jobs/{job['id']}").status_code == 403
    assert submit(client, project, "v2").status_code == 403


def test_interrupted_multipart_and_oversize_body_never_get_receipts(
        app_ctx, client, project, monkeypatch):
    url = root(project) + "/upload-jobs"
    # Disconnect after only part of the advertised multipart body arrived.
    short = client.post(url, data=bundle(), headers=CSRF,
                        environ_overrides={"CONTENT_LENGTH": str(1024 * 128)})
    assert 400 <= short.status_code < 500
    monkeypatch.setitem(app_ctx.config, "MAX_CONTENT_LENGTH", 1024)
    large = client.post(url, data=bundle(dll=(BytesIO(b"x" * 2048), "plant.dll")), headers=CSRF)
    assert large.status_code == 413
    assert get_jobs(client, project) == [] and get_models(client, project) == []

def test_uploaded_sil_is_preserved_without_invoking_the_generator(app_ctx, client, project, monkeypatch):
    from test_uploaded_sil_config import XML

    def reject(*args, **kwargs):
        pytest.fail("an uploaded .sil must be rebound, not regenerated")

    monkeypatch.setattr(models, "_generate_sil", reject)
    job = accepted(client, project, "", sil=(BytesIO(XML.encode()), "provided.sil"))
    run_job(app_ctx, job["id"])
    assert get_job(client, project, job["id"])["status"] == "succeeded"
    saved, = get_models(client, project)
    assert saved["version"] == "" and saved["ref"] == "Plant"
    assert saved["test_config"]["source"] == "uploaded-sil"
    assert saved["test_config"]["properties"]["macroStep"] == "0.01"
    assert "C:/client" not in Path(saved["path"]).read_text(encoding="utf-8")


def test_dedicated_generator_cannot_steal_a_busy_license_or_race_prewarm(tmp_path):
    from app.runners.silver_pool import SilverInstancePool
    from test_silver_pool import FakeDriver

    driver = FakeDriver()
    sil = tmp_path / "fixture.sil"
    pool = SilverInstancePool(driver, tmp_path / "pool", default_sil_getter=lambda: sil)
    try:
        pool.set_target(1)
        assert pool.prewarm() == 1
        active = pool.acquire(sil, blocking=False)
        assert active is not None
        with pool.dedicated_capacity(1) as allowed:
            assert not allowed
            assert driver.disposed == 0
        pool.release(active)
        with pool.dedicated_capacity(1) as allowed:
            assert allowed
            assert driver.disposed == 1
            assert pool.prewarm() == 0 and pool.acquire(sil, blocking=False) is None
            with pool.dedicated_capacity(1) as duplicate:
                assert not duplicate
        assert pool.prewarm() == 1 and driver.created == 2
    finally:
        pool.shutdown()


def test_migration_preserves_ready_models_and_creates_empty_job_queue(app_ctx, client, project):
    from sqlalchemy import inspect, text

    from app.migrations.runner import run_migrations

    previous = client.post(root(project) + "/upload", data=bundle(), headers=CSRF)
    assert previous.status_code == 201
    ready, = get_models(client, project)
    # Reconstruct the previous revision on the explicitly disposable test DB:
    # this feature's migration is additive; leave the complete project in situ.
    with app_ctx.app_context():
        with db.engine.begin() as conn:
            conn.execute(text("DROP TABLE lm_model_upload_jobs"))
            conn.execute(text("UPDATE alembic_version SET version_num='0009_curve_view_books'"))
        assert run_migrations(db.engine) == "0010_model_upload_jobs"
        assert run_migrations(db.engine) == "0010_model_upload_jobs"
        assert inspect(db.engine).has_table("lm_model_upload_jobs")
    assert get_models(client, project) == [ready] and get_jobs(client, project) == []
    assert accepted(client, project, "v2")["status"] == "queued"


def test_periodic_worker_honors_drain_and_picks_up_an_unnotified_receipt(
        app_ctx, client, project, monkeypatch):
    from app.jobqueue import model_upload_tasks, tasks
    from app.services import license_service, model_upload_service

    # Deliberately lose the post-COMMIT best-effort notification. No component
    # receives a Python callback or the id of the new job from the HTTP request.
    monkeypatch.setattr(model_upload_tasks, "publish_upload", lambda *_: None)
    monkeypatch.setattr(tasks, "_get_app", lambda: app_ctx)
    monkeypatch.setattr(model_upload_service, "MAX_ACTIVE", 1)
    staging = Path(app_ctx.config_obj.UPLOAD_DIR) / "model-upload-staging"
    job = accepted(client, project)
    staged, = staging.iterdir()
    assert (staged / "plant.dll").read_bytes() == b"test dll"
    assert submit(client, project, "v2").status_code == 409
    assert list(staging.iterdir()) == [staged]
    with app_ctx.app_context():
        license_service.begin_drain()
    try:
        model_upload_tasks.recover_model_uploads.call_local()
        assert get_job(client, project, job["id"])["status"] == "queued"
    finally:
        with app_ctx.app_context():
            license_service.end_drain()
    model_upload_tasks.recover_model_uploads.call_local()
    assert get_job(client, project, job["id"])["status"] == "succeeded"
    assert not staged.exists()
    assert accepted(client, project, "v2")["status"] == "queued"


def test_path_import_losing_to_background_publication_removes_only_its_own_copy(
        app_ctx, client, project, monkeypatch, tmp_path):
    # The legacy path copy and the async builder can run concurrently. Let the
    # async publication win after the path was privately copied but before its
    # final project lock, then verify neither source nor winning model is lost.
    source = tmp_path / "source.sil"
    source.write_bytes(b"fixture source")
    copied, release = Event(), Event()
    copied_paths = []
    materialise = models._materialise_saved_model
    with client.session_transaction() as session:
        actor_id = session["lm_user_id"]

    def pause_after_copy(*args, **kwargs):
        result = materialise(*args, **kwargs)
        copied_paths.append(result)
        copied.set()
        assert release.wait(15)
        return result

    def import_path():
        second = app_ctx.test_client()
        login(second, actor_id)
        return second.post(root(project), json={"name": "Plant", "version": "v1",
                                                "path": str(source)}, headers=CSRF)

    monkeypatch.setattr(models, "_materialise_saved_model", pause_after_copy)
    job = accepted(client, project)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(import_path)
        try:
            assert copied.wait(10)
            run_job(app_ctx, job["id"])
            assert get_job(client, project, job["id"])["status"] == "succeeded"
        finally:
            release.set()
        assert attempt.result(timeout=10).status_code == 400
    losing, = copied_paths
    assert not losing.parent.exists()
    assert source.read_bytes() == b"fixture source"
    winner, = get_models(client, project)
    assert winner["is_current"] and winner["kind"] == "bundle" and Path(winner["path"]).is_file()


def test_known_rejection_keeps_validation_history_but_is_not_a_receipt(client, project):
    reply = submit(client, project, dll=(BytesIO(b"fixture"), "note.txt"))
    assert reply.status_code == 400 and get_jobs(client, project) == []
    failure = reply.json["error"]["details"]["upload_failure"]
    assert "upload_job_id" not in failure and failure["stage"] == "bundle_validate"
    history = client.get(root(project) + "?include_upload_failures=1").json["data"]
    assert history["upload_failures"] == [failure]


def test_board_picks_only_latest_unsolved_issue_across_versions_and_validation_sources(
        app_ctx, client, project):
    def fail(version):
        job = accepted(client, project, version, sbs=(BytesIO(b"sub_module(missing.dll)"), "plant.sbs"))
        run_job(app_ctx, job["id"])
        return job["id"]

    def issues():
        data = get_board(client, project)
        return [j["id"] for j in data["upload_jobs"]], data["legacy_failure"]

    first, last = fail("v1"), fail("v1")
    assert issues() == ([last], None)
    response = submit(client, project, "ABCDEF1", dll=(BytesIO(b"wrong"), "invalid.txt"))
    assert response.status_code == 400
    validation = response.json["error"]["details"]["upload_failure"]
    jobs, legacy = issues()
    assert jobs == [] and legacy["id"] == validation["id"]
    assert set(legacy) == {"id", "name", "version", "stage", "created_at"}
    # Same model name, unrelated release: this cannot resolve either failure.
    run_job(app_ctx, accepted(client, project, "v3")["id"])
    assert issues() == (jobs, legacy)
    fixed = accepted(client, project, "abcdef1")
    assert issues() == ([fixed["id"]], legacy)
    run_job(app_ctx, fixed["id"])
    assert issues() == ([last], None), "v1 remains unresolved; prefer its last attempt"
    # The synchronous compatibility endpoint resolves v1 too. Removing its
    # published model later must not reconstruct the failure as outstanding.
    success = client.post(root(project) + "/upload", data=bundle("v1"), headers=CSRF)
    assert success.status_code == 201 and issues() == ([], None)
    removed = client.delete(root(project), json={"model_id": success.json["data"]["model"]["id"]}, headers=CSRF)
    assert removed.status_code == 200 and issues() == ([], None)
    assert get_job(client, project, first)["status"] == "failed"


def test_board_is_not_the_recent_twenty_or_terminal_completion_order(app_ctx, client, project):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from app.models import ModelUploadJob

    start = datetime(2026, 1, 1)
    with app_ctx.app_context():
        def row(n, name, status, finish=None):
            receipt = ModelUploadJob(project_id=project, name=name, version="",
                                     input_key=uuid4().hex, manifest={"extra": []}, status=status,
                                     stage="queued" if status == "queued" else "completed",
                                     created_at=start + timedelta(seconds=n),
                                     finished_at=start + timedelta(seconds=finish or n))
            db.session.add(receipt)
            db.session.flush()
            return receipt.id

        resolved = row(1, "A", "failed", finish=200)  # finishes late, but submitted first
        row(2, "A", "succeeded")
        row(3, "B", "succeeded", finish=201)  # older success cannot clear the newer failure
        unresolved = row(4, "B", "failed")
        for n in range(5, 30):
            row(n, f"Other-{n}", "succeeded")
        pending = row(31, "C", "queued")
        db.session.commit()
    assert unresolved not in [r["id"] for r in get_jobs(client, project)], "outside history page"
    board = get_board(client, project)
    assert [r["id"] for r in board["upload_jobs"]] == [pending, unresolved]
    assert board["legacy_failure"] is None and get_job(client, project, resolved)["status"] == "failed"


def test_worker_persists_original_silver_error_only_in_authorized_job_detail(
        app_ctx, client, project, monkeypatch, tmp_path, caplog):
    """Exercise the real Silver helper process with a synthetic Python API (no license)."""
    import json
    import textwrap

    from app.models import AuditLog, ModelUploadJob

    packages = tmp_path / "fake-packages"
    api = packages / "synopsys" / "silver" / "remotescripting"
    api.mkdir(parents=True)
    for directory in (api, api.parent, api.parent.parent):
        (directory / "__init__.py").touch()
    (packages / "Pyro4.py").write_text(
        "from types import SimpleNamespace\nconfig = SimpleNamespace()\n", encoding="utf-8")
    (api / "remotesilverapi.py").write_text(textwrap.dedent('''
        import os
        from pathlib import Path

        class ConnectionClosedError(Exception):
            pass

        class LocalSilverNative:
            def __init__(self, **options):
                self.process = self
                self.pid = os.getpid()
                self.log = Path(options["args"][0][3:].strip("\\\"'"))
                Path(os.environ["FAKE_BUILD_LOG_PATH"]).write_text(str(self.log), encoding="utf-8")

            def poll(self):
                return None

            def add_module(self, **kwargs):
                return "fixture"

            def set_module_property(self, module, key, value):
                assert key == "remote_cluster" and value == "host32"

            def set_project_property(self, key, value):
                assert key == "macroStep" and value == 0.001
                self.log.write_text("old entry\\n" * 2000
                                    + "Authorization: Bearer secret-console-marker\\n"
                                    + "ERROR child.dll: symbol not found", encoding="utf-8")
                try:
                    raise OSError("receiving: not enough data; password=secret-exception-marker")
                except OSError as exc:
                    raise ConnectionClosedError("Silver disconnected") from exc
    '''), encoding="utf-8")
    monkeypatch.syspath_prepend(str(packages))
    monkeypatch.setenv("SILVER_HOME", str(tmp_path / "fake-only"))
    monkeypatch.setenv("FAKE_BUILD_LOG_PATH", str(tmp_path / "console-path"))
    monkeypatch.setattr(app_ctx.config_obj, "RUNNER_BACKEND", "silver")
    job = accepted(client, project)
    assert "error_diagnostics" not in job
    run_job(app_ctx, job["id"])

    result = get_job(client, project, job["id"])
    assert result["status"] == "failed" and result["model_id"] is None
    assert result["error"]["stage"] == "silver_configure"
    report = result["error_diagnostics"]
    assert report["operation"] == 'set_project_property("macroStep", 0.001)'
    assert report["stage"] == result["stage"]
    assert [(e["type"], e["message"]) for e in report["exception_chain"]][-2:] == [
        ("ConnectionClosedError", "Silver disconnected"),
        ("OSError", "receiving: not enough data; password=[REDACTED]"),
    ]
    assert "set_project_property" in report["exception_chain"][-1]["traceback"]
    assert report["console"]["status"] == "available"
    assert report["console"]["text"].endswith("ERROR child.dll: symbol not found")
    assert report["truncated"] and report["console"]["truncated"]
    assert not Path((tmp_path / "console-path").read_text(encoding="utf-8")).exists()
    assert not list((Path(app_ctx.config_obj.UPLOAD_DIR) / "model-upload-staging").iterdir())
    assert get_models(client, project) == []
    assert "error_diagnostics" not in get_jobs(client, project)[0]
    assert "error_diagnostics" not in result["error"]
    with app_ctx.app_context():
        raw_receipt = db.session.get(ModelUploadJob, job["id"]).error
        audit_entry = AuditLog.query.filter_by(action="model.upload.failed").one().new_value
        reader = LMUser(username="diagnostics-reader", display_name="Reader")
        other = Project(code="DIAG-OTHER", name="Other", owner_id=None)
        db.session.add_all([reader, other])
        db.session.flush()
        db.session.add(ProjectMember(project_id=project, user_id=reader.id, role="reader"))
        db.session.commit()
        reader_id, other_id = reader.id, other.id
    assert "console" not in json.dumps(audit_entry).lower()
    for secret in ("secret-exception-marker", "secret-console-marker"):
        assert secret not in json.dumps(raw_receipt)
        assert secret not in json.dumps(result)
        assert secret not in caplog.text
    assert client.get(f"{root(other_id)}/upload-jobs/{job['id']}").status_code == 404
    login(client, reader_id)
    assert client.get(f"{root(project)}/upload-jobs/{job['id']}").status_code == 403


def test_legacy_failed_job_has_summary_but_no_invented_diagnostics(app_ctx, client, project):
    from app.models import ModelUploadJob

    job = accepted(client, project)
    old_error = {"stage": "silver_save", "message": "old summary", "hint": "old hint"}
    with app_ctx.app_context():
        stored = db.session.get(ModelUploadJob, job["id"])
        stored.status, stored.stage, stored.error = "failed", "silver_save", old_error
        db.session.commit()
    reply = client.get(f"{root(project)}/upload-jobs/{job['id']}")
    assert reply.headers["Cache-Control"] == "no-store"
    result = reply.json["data"]["upload_job"]
    assert result["error"] == old_error and "error_diagnostics" not in result


def test_dependency_failure_shows_specific_missing_file_without_a_silver_log(app_ctx, client, project):
    jid = accepted(client, project, sbs=(BytesIO(b"sub_module(missing.dll)"), "plant.sbs"))["id"]
    run_job(app_ctx, jid)
    report = get_job(client, project, jid)["error_diagnostics"]
    assert report["stage"] == "bundle_dependencies" and not report["operation"]
    assert report["exception_chain"][-1]["type"] == "ModelError"
    assert "missing.dll" in report["exception_chain"][-1]["message"]
    assert report["console"] == {"status": "not_captured", "text": "", "truncated": False}


def test_cleanup_after_windows_style_locked_old_attempt_spares_published_files(
        app_ctx, client, project, monkeypatch):
    import os
    from app.models import ModelUploadJob
    from app.services import model_upload_service as uploads

    jid = accepted(client, project)["id"]
    with app_ctx.app_context():
        job = db.session.get(ModelUploadJob, jid)
        key = job.input_key
        job.status, job.attempts = "running", 1
        db.session.commit()
    # The old worker is gone but Windows can briefly refuse its directory.
    staging = Path(app_ctx.config_obj.UPLOAD_DIR) / "model-upload-staging" / key
    stale = Path(app_ctx.config_obj.MODEL_DIR) / "ASYNC-UPLOAD" / f"upload-{key}-1"
    stale.mkdir(parents=True)
    (stale / "unfinished").write_bytes(b"partial")
    remove = uploads._remove_dir
    with monkeypatch.context() as locked:
        locked.setattr(uploads, "_remove_dir", lambda p: False if p == stale else remove(p))
        with app_ctx.app_context():
            uploads.recover_interrupted()
        run_job(app_ctx, jid)
    assert get_job(client, project, jid)["status"] == "succeeded"
    assert staging.exists() and stale.exists()
    os.utime(staging, (1, 1))  # eligible for the regular stale-file sweep
    with app_ctx.app_context():
        uploads.reap_staged_files()
    assert not staging.exists() and not stale.exists()
    model, = get_models(client, project)
    assert model["is_current"] and Path(model["path"]).is_file()
