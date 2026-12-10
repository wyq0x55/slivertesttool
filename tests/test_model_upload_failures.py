from io import BytesIO
from pathlib import Path

from app.extensions import db
from app.models import LMUser, Project, ProjectMember
from app.runners import silver_runner
from app.services import project_model_service


def test_silver_upload_failure_is_visible_after_navigation(app_ctx, client, monkeypatch, tmp_path):
    monkeypatch.setattr(app_ctx.config_obj, "MODEL_DIR", tmp_path / "models")
    with app_ctx.app_context():
        admin = LMUser.query.filter_by(username=app_ctx.config_obj.LM_ADMIN_USER).one()
        reader = LMUser(username="upload-reader", display_name="Reader")
        reader.set_password("test-reader-password")
        project = Project(code="UPLOAD-FAILURE", name="Upload failure", owner_id=admin.id)
        other_project = Project(code="OTHER-UPLOAD", name="Other project", owner_id=admin.id)
        db.session.add_all([reader, project, other_project])
        db.session.flush()
        db.session.add(ProjectMember(project_id=project.id, user_id=reader.id, role="reader"))
        db.session.commit()
        admin_id, reader_id = admin.id, reader.id
        project_id, other_project_id = project.id, other_project.id
        model_root = project_model_service.project_models_root(app_ctx.config_obj, project)

    def set_user(user_id):
        with client.session_transaction() as session:
            session["lm_user_id"] = user_id
            session["csrf_token"] = "upload-test"

    endpoint = f"/api/v1/projects/{project_id}/models"
    history_url = f"{endpoint}?include_upload_failures=1"

    def upload(version):
        return client.post(f"{endpoint}/upload", data={
            "name": "Plant",
            "version": version,
            "dll": (BytesIO(b"dll"), "plant.dll"),
            "sbs": (BytesIO(b"sbs"), "plant.sbs"),
            "pdb": (BytesIO(b"pdb"), "plant.pdb"),
        }, headers={"X-CSRF-Token": "upload-test"})

    set_user(admin_id)
    initial = upload("v1")
    assert initial.status_code == 201
    initial_models = initial.json["data"]["models"]

    class FailedSilverSession:
        def __init__(self, silver_home, options, deadline, **kwargs):
            log_arg, = options["args"]
            assert log_arg.startswith("-l ")
            self.log = Path(log_arg.removeprefix("-l ").strip("\"'"))

        def add_module(self, **kwargs):
            self.log.write_text("preamble\n" * 1000 + "Missing dependency: child.dll\n", encoding="utf-8")
            raise silver_runner.RunnerError("Execution error: ConnectionClosedError: receiving: not enough data")

    with monkeypatch.context() as fake:
        fake.setenv("SILVER_HOME", str(model_root))
        fake.setattr(app_ctx.config_obj, "RUNNER_BACKEND", "silver")
        fake.setattr(silver_runner, "_SilverSession", FailedSilverSession)
        fake.setattr(silver_runner.SilverRunner, "_safe_dispose", staticmethod(lambda handle: None))
        response = upload("v2")

    assert response.status_code == 400
    failure = response.json["error"]["details"]["upload_failure"]
    assert failure["stage"] == "silver_add_module"
    assert failure["name"] == "Plant" and failure["version"] == "v2"
    assert failure["files"] == ["plant.dll", "plant.sbs", "plant.pdb"]
    assert "ConnectionClosedError" in failure["detail"]
    assert failure["console"].endswith("Missing dependency: child.dll")
    assert len(failure["console"]) <= 8192
    assert len(list(model_root.iterdir())) == 1

    refreshed = client.get(history_url).json["data"]
    assert refreshed["upload_failures"] == [failure]
    assert refreshed["models"] == initial_models
    assert refreshed["models"][0]["is_current"]
    assert "upload_failures" not in client.get(endpoint).json["data"]
    other_history = client.get(
        f"/api/v1/projects/{other_project_id}/models?include_upload_failures=1")
    assert other_history.json["data"]["upload_failures"] == []

    set_user(reader_id)
    assert "upload_failures" not in client.get(history_url).json["data"]
    set_user(admin_id)
    assert upload("v2").status_code == 201
