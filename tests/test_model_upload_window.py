"""HTML access and tab ownership; no model generation or database-specific behavior."""
import pytest

from app import create_app
from app.config import Config
from app.extensions import db
from app.models import LMUser, Project, ProjectMember


@pytest.fixture
def pages(tmp_path):
    class TestConfig(Config):
        TESTING = True
        SECRET_KEY = "fixture-only-model-upload-session"
        INSTANCE_DIR = tmp_path
        SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
        SQLALCHEMY_ENGINE_OPTIONS = {}

    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        manager = LMUser(username="manager", password_hash="x")
        reader = LMUser(username="reader", password_hash="x")
        project = Project(code="WINDOW", name="Sample")
        db.session.add_all([manager, reader, project])
        db.session.flush()
        db.session.add_all([ProjectMember(project_id=project.id, user_id=u.id, role=r)
                            for u, r in [(manager, "project_admin"), (reader, "reader")]])
        db.session.commit()
        ids = project.id, manager.id, reader.id
    return app.test_client(), *ids


def test_upload_form_belongs_only_to_separate_authorized_page(pages):
    client, pid, mid, rid = pages
    main = f"/lanmatrix/projects/{pid}/models"
    upload = main + "/upload"
    assert client.get(upload).location.endswith("/login")
    with client.session_transaction() as s:
        s["lm_user_id"] = rid
    assert client.get(upload).location == main
    with client.session_transaction() as s:
        s["lm_user_id"] = mid
    management = client.get(main).get_data(as_text=True)
    assert f'href="{upload}"' in management
    assert 'id="lm-bundle-dll"' not in management
    assert 'id="lm-model-add-btn"' in management  # existing server-path action
    page = client.get(upload)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'id="lm-bundle-dll"' in html and 'id="lm-model-upload-form"' in html
    assert 'name="extra_dll" id="lm-bundle-extra-dll" type="file" accept=".dll" multiple' in html
    assert 'name="extra_pdb" id="lm-bundle-extra-pdb" type="file" accept=".pdb" multiple' in html
    assert "model_upload_window.js" in html and "project_models.js" not in html
