"""Tests for project source-code & test-environment upload, RBAC, browse/search, and migration."""

from __future__ import annotations

import hashlib
import importlib
import io
import os
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path

import pytest
from werkzeug.datastructures import FileStorage

from app.extensions import db
from app.models import LMUser, Project, ProjectMember, ProjectSource


def _zip_bytes(entries: dict[str, bytes], *, symlinks: set[str] | None = None, encrypted: set[str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2025, 1, 1, 0, 0, 0))
            if symlinks and name in symlinks:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            else:
                info.external_attr = 0o644 << 16
            if encrypted and name in encrypted:
                info.flag_bits |= 0x1
            zf.writestr(info, content)
    return buf.getvalue()


@pytest.fixture()
def isolated_env():
    root = Path(tempfile.mkdtemp(prefix="project_source_test_"))
    keys = (
        "DATABASE_URL",
        "SECRET_KEY",
        "MODEL_DIR",
        "WORKSPACE_DIR",
        "SOURCE_DIR",
        "RUNNER_BACKEND",
        "GLOBAL_LOGIN_REQUIRED",
        "LM_ALLOW_INSECURE_SECRET",
        "MAX_UPLOAD_BYTES",
        "MAX_SOURCE_EXTRACTED_BYTES",
    )
    old = {k: os.environ.get(k) for k in keys}
    os.environ["DATABASE_URL"] = f"sqlite:///{root / 'sources.db'}"
    os.environ["SECRET_KEY"] = "test-secret-key-project-source-upload-0123456789"
    os.environ["MODEL_DIR"] = str(root / "models")
    os.environ["WORKSPACE_DIR"] = str(root / "ws")
    os.environ["SOURCE_DIR"] = str(root / "sources")
    os.environ["RUNNER_BACKEND"] = "mock"
    os.environ["GLOBAL_LOGIN_REQUIRED"] = "1"
    os.environ["LM_ALLOW_INSECURE_SECRET"] = "1"
    os.environ.pop("MAX_UPLOAD_BYTES", None)
    os.environ.pop("MAX_SOURCE_EXTRACTED_BYTES", None)

    import app as app_pkg
    import app.config as config_mod

    importlib.reload(config_mod)
    importlib.reload(app_pkg)
    application = app_pkg.create_app(config_mod.Config)
    from app.bootstrap import bootstrap_app

    bootstrap_app(application)
    try:
        with application.app_context():
            yield application, root
            db.session.remove()
            db.engine.dispose()
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        importlib.reload(config_mod)
        importlib.reload(app_pkg)
        shutil.rmtree(root, ignore_errors=True)


def _seed_project_and_users(project_type: str = "silver"):
    admin = LMUser(username="src_admin", display_name="Admin", status="active", is_system_admin=False)
    admin.set_password("Password123!")
    editor = LMUser(username="src_editor", display_name="Editor", status="active", is_system_admin=False)
    editor.set_password("Password123!")
    reader = LMUser(username="src_reader", display_name="Reader", status="active", is_system_admin=False)
    reader.set_password("Password123!")
    project = Project(code="SRC01", name="Source Project", status="active", project_type=project_type)
    db.session.add_all([admin, editor, reader, project])
    db.session.flush()
    db.session.add_all([
        ProjectMember(project_id=project.id, user_id=admin.id, role="project_admin"),
        ProjectMember(project_id=project.id, user_id=editor.id, role="editor"),
        ProjectMember(project_id=project.id, user_id=reader.id, role="reader"),
    ])
    db.session.commit()
    return project, {"admin": admin, "editor": editor, "reader": reader}


def _login_client(application, username: str, password: str = "Password123!"):
    client = application.test_client()
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    csrf = resp.get_json()["data"]["csrf_token"]
    return client, {"X-CSRF-Token": csrf}


def test_zip_upload_manifest_revision_chain_and_activation(isolated_env):
    application, root = isolated_env
    project, users = _seed_project_and_users()
    editor_client, editor_headers = _login_client(application, "src_editor")

    archive_1 = _zip_bytes({
        "overwrite/sils_hook.c": b"#define FLAG_OK 1\nint SILS_Hook = FLAG_OK;\n",
        "overwrite/sils_hook.h": b"extern int SILS_Hook;\n",
        "model/host.sbs": b"SILS_Hook = output();\n",
        "build.bat": b"@echo off\r\necho build\r\n",
        "spec/design.docx": b"PK-stub-doc",
    })
    resp1 = editor_client.post(
        f"/api/v1/projects/{project.id}/sources/upload",
        headers=editor_headers,
        data={
            "kind": "test_env",
            "name": "ECU Harness",
            "version": "v1.0",
            "note": "Initial harness",
            "archive": (io.BytesIO(archive_1), "harness_v1.zip"),
        },
        content_type="multipart/form-data",
    )
    assert resp1.status_code == 201
    src1 = resp1.get_json()["data"]["source"]
    assert src1["kind"] == "test_env"
    assert src1["revision"] == 1
    assert src1["editable"] is True
    assert src1["is_active"] is True
    assert src1["parent_id"] is None
    assert src1["file_count"] == 5
    assert src1["archive_sha256"] == hashlib.sha256(archive_1).hexdigest()
    highlights = src1["manifest"]["highlights"]
    assert highlights["c_files"] == 1
    assert highlights["header_files"] == 1
    assert highlights["sbs_files"] == ["model/host.sbs"]
    assert highlights["build_scripts"] == ["build.bat"]
    assert highlights["spec_files"] == ["spec/design.docx"]

    # Upload product_src and verify editable defaults to False (read-only baseline).
    prod_zip = _zip_bytes({"src/main.c": b"int main(void) { return 0; }\n"})
    resp_prod = editor_client.post(
        f"/api/v1/projects/{project.id}/sources/upload",
        headers=editor_headers,
        data={
            "kind": "product_src",
            "version": "base-1",
            "archive": (io.BytesIO(prod_zip), "product.zip"),
        },
        content_type="multipart/form-data",
    )
    assert resp_prod.status_code == 201
    prod = resp_prod.get_json()["data"]["source"]
    assert prod["editable"] is False
    assert prod["name"] == "product"

    # Second upload of test_env automatically chains parent_id=src1.id and switches active revision.
    archive_2 = _zip_bytes({"overwrite/sils_hook.c": b"int SILS_Hook = 2;\n"})
    resp2 = editor_client.post(
        f"/api/v1/projects/{project.id}/sources/upload",
        headers=editor_headers,
        data={
            "kind": "test_env",
            "name": "ECU Harness",
            "version": "v1.1",
            "archive": (io.BytesIO(archive_2), "harness_v2.zip"),
        },
        content_type="multipart/form-data",
    )
    assert resp2.status_code == 201
    src2 = resp2.get_json()["data"]["source"]
    assert src2["revision"] == 2
    assert src2["parent_id"] == src1["id"]
    assert src2["is_active"] is True

    listing = editor_client.get(f"/api/v1/projects/{project.id}/sources").get_json()["data"]
    assert listing["active_by_kind"]["test_env"]["id"] == src2["id"]
    assert listing["active_by_kind"]["product_src"]["id"] == prod["id"]

    # Reactivating src1 switches the active flag exclusively back to r1.
    react = editor_client.post(
        f"/api/v1/projects/{project.id}/sources/{src1['id']}/activate",
        headers=editor_headers,
        json={},
    )
    assert react.status_code == 200
    assert react.get_json()["data"]["source"]["is_active"] is True
    assert db.session.get(ProjectSource, src2["id"]).is_active is False

    # Download matches exact uploaded bytes for ZIP upload.
    dl = editor_client.get(f"/api/v1/projects/{project.id}/sources/{src1['id']}/download")
    assert dl.status_code == 200
    assert dl.data == archive_1
    assert (root / "sources" / f"p{project.id}").is_dir()


def test_folder_upload_tree_read_cp932_and_search(isolated_env):
    application, _root = isolated_env
    project, _users = _seed_project_and_users()
    editor_client, editor_headers = _login_client(application, "src_editor")

    cp932_bytes = "// 日本語コメント\nint SILS_TargetFlag = 1;\nint Other = 0;\n".encode("cp932")
    empty_placeholder = b""
    bin_bytes = b"\x7fELF\x00\x01\x02\x03binary"

    # Flask test client sends multiple files + parallel relative paths.
    resp = editor_client.post(
        f"/api/v1/projects/{project.id}/sources/upload",
        headers=editor_headers,
        data={
            "kind": "workspace",
            "folder_name": "DemoWS",
            "version": "ws-r1",
            "files": [
                (io.BytesIO(cp932_bytes), "sils.c"),
                (io.BytesIO(empty_placeholder), "placeholder.h"),
                (io.BytesIO(bin_bytes), "lib.dll"),
            ],
            "paths": [
                "DemoWS/src/sils.c",
                "DemoWS/include/placeholder.h",
                "DemoWS/bin/lib.dll",
            ],
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201
    src = resp.get_json()["data"]["source"]
    assert src["upload_mode"] == "folder"
    assert src["name"] == "DemoWS"
    assert src["file_count"] == 3
    assert src["total_bytes"] == len(cp932_bytes) + len(bin_bytes)

    # Download packed ZIP and verify SHA-256 matches stored metadata.
    dl = editor_client.get(f"/api/v1/projects/{project.id}/sources/{src['id']}/download")
    assert dl.status_code == 200
    assert hashlib.sha256(dl.data).hexdigest() == src["archive_sha256"]
    with zipfile.ZipFile(io.BytesIO(dl.data)) as zf:
        assert set(zf.namelist()) == {
            "DemoWS/src/sils.c",
            "DemoWS/include/placeholder.h",
            "DemoWS/bin/lib.dll",
        }

    # Browse root and subdirectory.
    tree_root = editor_client.get(f"/api/v1/projects/{project.id}/sources/{src['id']}/tree").get_json()["data"]
    assert [e["name"] for e in tree_root["entries"]] == ["DemoWS"]
    tree_sub = editor_client.get(
        f"/api/v1/projects/{project.id}/sources/{src['id']}/tree",
        query_string={"path": "DemoWS/src"},
    ).get_json()["data"]
    assert tree_sub["parent"] == "DemoWS"
    assert [e["name"] for e in tree_sub["entries"]] == ["sils.c"]

    # Read CP932 source lines.
    read_c = editor_client.get(
        f"/api/v1/projects/{project.id}/sources/{src['id']}/file",
        query_string={"path": "DemoWS/src/sils.c", "start_line": 1, "end_line": 2},
    ).get_json()["data"]
    assert read_c["binary"] is False
    assert read_c["encoding"] == "cp932"
    assert read_c["total_lines"] == 3
    assert read_c["end_line"] == 2
    assert "日本語コメント" in read_c["content"]
    assert "SILS_TargetFlag" in read_c["content"]

    # Binary file preview returns binary=True without crashing.
    read_bin = editor_client.get(
        f"/api/v1/projects/{project.id}/sources/{src['id']}/file",
        query_string={"path": "DemoWS/bin/lib.dll"},
    ).get_json()["data"]
    assert read_bin["binary"] is True
    assert read_bin["content"] == ""

    # Search content across CP932 files and search by filename.
    hit_content = editor_client.get(
        f"/api/v1/projects/{project.id}/sources/{src['id']}/search",
        query_string={"q": "SILS_TargetFlag", "mode": "content", "glob": "*.c"},
    ).get_json()["data"]
    assert hit_content["matches"] == [
        {"path": "DemoWS/src/sils.c", "line": 2, "text": "int SILS_TargetFlag = 1;"}
    ]

    hit_name = editor_client.get(
        f"/api/v1/projects/{project.id}/sources/{src['id']}/search",
        query_string={"q": "placeholder", "mode": "name"},
    ).get_json()["data"]
    assert hit_name["matches"] == [
        {"path": "DemoWS/include/placeholder.h", "line": None, "text": ""}
    ]


def test_rbac_metadata_update_locked_project_and_cleanup(isolated_env):
    application, root = isolated_env
    project, _users = _seed_project_and_users()
    admin_client, admin_headers = _login_client(application, "src_admin")
    editor_client, editor_headers = _login_client(application, "src_editor")
    reader_client, reader_headers = _login_client(application, "src_reader")

    raw_zip = _zip_bytes({"a.c": b"int a = 1;\n"})

    # Reader cannot upload.
    r_up = reader_client.post(
        f"/api/v1/projects/{project.id}/sources/upload",
        headers=reader_headers,
        data={"kind": "product_src", "archive": (io.BytesIO(raw_zip), "a.zip")},
        content_type="multipart/form-data",
    )
    assert r_up.status_code == 403

    # Editor can upload and edit metadata.
    e_up = editor_client.post(
        f"/api/v1/projects/{project.id}/sources/upload",
        headers=editor_headers,
        data={"kind": "product_src", "archive": (io.BytesIO(raw_zip), "a.zip")},
        content_type="multipart/form-data",
    )
    assert e_up.status_code == 201
    sid = e_up.get_json()["data"]["source"]["id"]

    # Reader CAN list, browse, search, read, and download.
    assert reader_client.get(f"/api/v1/projects/{project.id}/sources").status_code == 200
    assert reader_client.get(f"/api/v1/projects/{project.id}/sources/{sid}/tree").status_code == 200
    assert reader_client.get(
        f"/api/v1/projects/{project.id}/sources/{sid}/file", query_string={"path": "a.c"}
    ).status_code == 200
    assert reader_client.get(f"/api/v1/projects/{project.id}/sources/{sid}/download").status_code == 200

    # Editor can update metadata; reader cannot.
    assert reader_client.patch(
        f"/api/v1/projects/{project.id}/sources/{sid}", headers=reader_headers, json={"version": "v9"}
    ).status_code == 403
    upd = editor_client.patch(
        f"/api/v1/projects/{project.id}/sources/{sid}",
        headers=editor_headers,
        json={"name": "Renamed", "version": "v2.0", "note": "Updated note"},
    )
    assert upd.status_code == 200
    assert upd.get_json()["data"]["source"]["name"] == "Renamed"
    assert upd.get_json()["data"]["source"]["version"] == "v2.0"

    # Frozen project blocks upload/update/activate/delete with 409 PROJECT_LOCKED.
    proj_row = db.session.get(Project, project.id)
    proj_row.status = "frozen"
    db.session.commit()
    assert admin_client.delete(
        f"/api/v1/projects/{project.id}/sources/{sid}", headers=admin_headers
    ).status_code == 409

    # Unfreeze; editor cannot delete, project_admin can delete and removes files on disk.
    proj_row.status = "active"
    db.session.commit()
    assert editor_client.delete(
        f"/api/v1/projects/{project.id}/sources/{sid}", headers=editor_headers
    ).status_code == 403
    storage_dir = root / "sources" / f"p{project.id}" / db.session.get(ProjectSource, sid).storage_key
    assert storage_dir.is_dir()
    del_resp = admin_client.delete(f"/api/v1/projects/{project.id}/sources/{sid}", headers=admin_headers)
    assert del_resp.status_code == 200
    assert not storage_dir.exists()


@pytest.mark.parametrize(
    "bad_name",
    ["../escape.c", "/etc/passwd", "C:/windows/win.ini", "sub/../../escape.c", "dir/CON.c"],
)
def test_zip_slip_and_unsafe_archive_entries_are_rejected(isolated_env, bad_name):
    from app.services import project_source_service
    from app.services.lanmatrix.errors import ServiceError

    project, users = _seed_project_and_users()
    bad_zip = _zip_bytes({bad_name: b"bad"})
    storage = FileStorage(stream=io.BytesIO(bad_zip), filename="bad.zip")
    with pytest.raises(ServiceError):
        project_source_service.upload_source(
            project.id, kind="test_env", user_id=users["editor"].id, archive=storage
        )
    assert ProjectSource.query.filter_by(project_id=project.id).count() == 0


def test_symlinks_duplicate_paths_and_size_limit_rollback_cleanly(isolated_env, monkeypatch):
    from app.services import project_source_service
    from app.services.lanmatrix.errors import ServiceError

    application, root = isolated_env
    project, users = _seed_project_and_users()

    sym_zip = _zip_bytes({"link.c": b"target"}, symlinks={"link.c"})
    with pytest.raises(ServiceError, match="符号链接"):
        project_source_service.upload_source(
            project.id,
            kind="test_env",
            user_id=users["editor"].id,
            archive=FileStorage(stream=io.BytesIO(sym_zip), filename="sym.zip"),
        )

    dup_zip = _zip_bytes({"Src/Main.c": b"1", "src/main.c": b"2"})
    with pytest.raises(ServiceError, match="重复文件路径"):
        project_source_service.upload_source(
            project.id,
            kind="test_env",
            user_id=users["editor"].id,
            archive=FileStorage(stream=io.BytesIO(dup_zip), filename="dup.zip"),
        )

    application.config["MAX_SOURCE_EXTRACTED_BYTES"] = 10
    big_zip = _zip_bytes({"big.c": b"0123456789abcdef"})
    with pytest.raises(ServiceError, match="总大小超过限制"):
        project_source_service.upload_source(
            project.id,
            kind="test_env",
            user_id=users["editor"].id,
            archive=FileStorage(stream=io.BytesIO(big_zip), filename="big.zip"),
        )

    proj_root = root / "sources" / f"p{project.id}"
    assert not proj_root.exists() or list(proj_root.iterdir()) == []
    assert ProjectSource.query.filter_by(project_id=project.id).count() == 0


def test_tree_traversal_and_project_deletion_cleanup(isolated_env):
    from app.services import project_source_service
    from app.services.lanmatrix import projects_service
    from app.services.lanmatrix.errors import ServiceError

    application, root = isolated_env
    project, users = _seed_project_and_users()
    valid_zip = _zip_bytes({"ok/a.c": b"int a;\n"})
    created = project_source_service.upload_source(
        project.id,
        kind="product_src",
        user_id=users["editor"].id,
        archive=FileStorage(stream=io.BytesIO(valid_zip), filename="ok.zip"),
    )
    with pytest.raises(ServiceError):
        project_source_service.read_file(project.id, created["id"], "../bundle.zip")
    with pytest.raises(ServiceError):
        project_source_service.browse_tree(project.id, created["id"], "../../")

    proj_root = root / "sources" / f"p{project.id}"
    assert proj_root.is_dir()
    projects_service.delete_project(users["admin"], db.session.get(Project, project.id))
    assert not proj_root.exists()
    assert ProjectSource.query.filter_by(project_id=project.id).count() == 0


def test_sources_page_route_silver_and_unit_test_redirect(isolated_env):
    application, _root = isolated_env
    silver_proj, _users = _seed_project_and_users("silver")
    ut_proj = Project(code="UT01", name="UT Project", status="active", project_type="unit_test")
    db.session.add(ut_proj)
    db.session.commit()

    client, _headers = _login_client(application, "src_editor")
    silver_resp = client.get(f"/lanmatrix/projects/{silver_proj.id}/sources")
    assert silver_resp.status_code == 200
    html = silver_resp.get_data(as_text=True)
    assert "源码与环境" in html
    assert 'id="lm-src-upload-panel"' in html

    ut_resp = client.get(f"/lanmatrix/projects/{ut_proj.id}/sources", follow_redirects=False)
    assert ut_resp.status_code in (301, 302)
    assert f"/lanmatrix/projects/{ut_proj.id}/settings/binding" in ut_resp.headers["Location"]


def test_postgres_migration_project_sources_roundtrip(app_ctx):
    """Validate 0011_project_sources migration and partial unique index on PostgreSQL."""
    from alembic import command
    from sqlalchemy import inspect, text

    from app.migrations.runner import HEAD_REVISION, get_alembic_config, run_migrations

    with app_ctx.app_context():
        with db.engine.begin() as conn:
            assert conn.dialect.name == "postgresql"
            command.downgrade(get_alembic_config(conn), "0010_model_upload_jobs")
            assert not inspect(conn).has_table("lm_project_sources")
        assert run_migrations(db.engine) == HEAD_REVISION
        assert run_migrations(db.engine) == HEAD_REVISION
        inspector = inspect(db.engine)
        assert inspector.has_table("lm_project_sources")
        cols = {c["name"] for c in inspector.get_columns("lm_project_sources")}
        assert {"project_id", "kind", "revision", "archive_sha256", "is_active", "manifest"} <= cols
        indexes = {idx["name"] for idx in inspector.get_indexes("lm_project_sources")}
        assert "uq_project_source_active_kind" in indexes
        with db.engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert rev == HEAD_REVISION
