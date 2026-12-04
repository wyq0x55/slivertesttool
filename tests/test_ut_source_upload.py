"""Client uploads replace server-path source bindings for unit-test projects."""

from io import BytesIO
from pathlib import Path
import zipfile

import pytest
from werkzeug.datastructures import FileStorage

from test_model_snapshot import app


@pytest.fixture()
def project(app):
    from app.extensions import db
    from app.models import Project

    row = Project(code="UTUP", name="UT upload", owner_id=None, project_type="unit_test")
    db.session.add(row)
    db.session.commit()
    return row


def _file(name, payload):
    return FileStorage(stream=BytesIO(payload), filename=name)


def _zip(entries):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def test_source_zip_and_index_are_stored_for_the_project(app, project):
    from app.services.ut_pipeline import pipeline, source_upload

    saved = source_upload.store_sources(
        project.id,
        source=_file("Soft.zip", _zip({"Soft/a.c": b"int a;", "Soft/excluded/": b"", "readme.txt": b"hi"})),
        index=_file("funcs.csv", b"function,file\nfoo,Soft/a.c\n"),
        user_id=1,
    )
    root = Path(saved["product_root"])
    index = Path(saved["index_csv"])
    assert (root / "Soft" / "a.c").read_bytes() == b"int a;"
    assert (root / "Soft" / "excluded").is_dir()
    assert index.read_bytes().startswith(b"function,file")
    assert saved["source_upload"]["source_name"] == "Soft.zip"
    assert saved["source_upload"]["source_files"] == 2
    assert saved["source_upload"]["index_name"] == "funcs.csv"
    config = pipeline.get_config(project.id)
    assert config.product_root == saved["product_root"]
    assert config.index_csv == saved["index_csv"]
    assert pipeline.config_document(config)["source_upload"]["source_name"] == "Soft.zip"

    replaced = source_upload.store_sources(
        project.id, source=None,
        index=_file("next.csv", b"function,file\nbar,Soft/a.c\n"),
        user_id=1,
    )
    assert replaced["product_root"] == saved["product_root"]
    assert replaced["index_csv"] != saved["index_csv"]
    assert Path(replaced["index_csv"]).read_bytes().startswith(b"function,file\nbar")
    assert index.read_bytes() == b"function,file\nfoo,Soft/a.c\n"
    assert (root / "Soft" / "a.c").is_file()
    assert replaced["source_upload"]["source_name"] == "Soft.zip"
    assert replaced["source_upload"]["index_name"] == "next.csv"


def test_failed_combined_upload_preserves_both_existing_bindings(app, project):
    from app.services.lanmatrix.errors import ServiceError
    from app.services.ut_pipeline import pipeline, source_upload

    saved = source_upload.store_sources(
        project.id, source=_file("before.zip", _zip({"src/a.c": b"before"})),
        index=_file("before.csv", b"before"), user_id=1,
    )
    sandbox = Path(saved["product_root"]).parent.parent
    entries = set(sandbox.iterdir())
    with pytest.raises(ServiceError, match="函数索引"):
        source_upload.store_sources(
            project.id, source=_file("after.zip", _zip({"src/a.c": b"after"})),
            index=_file("empty.csv", b""), user_id=1,
        )
    config = pipeline.get_config(project.id)
    assert config.product_root == saved["product_root"]
    assert config.index_csv == saved["index_csv"]
    assert (Path(config.product_root) / "src/a.c").read_bytes() == b"before"
    assert Path(config.index_csv).read_bytes() == b"before"
    assert set(sandbox.iterdir()) == entries
    assert source_upload.upload_status(config) == saved["source_upload"]


def test_duplicate_archive_paths_are_rejected(app, project):
    from app.services.lanmatrix.errors import ServiceError
    from app.services.ut_pipeline import source_upload

    with pytest.raises(ServiceError, match="文件路径重复"):
        source_upload.store_sources(
            project.id, source=_file("duplicates.zip", _zip({"Src/A.c": b"first", "src/a.c": b"last"})),
            index=None, user_id=1,
        )


@pytest.mark.parametrize("name", ["../secret.txt", "/etc/passwd", "C:/secret.txt", "nested/../../outside.c",
                                  "src/NUL.c"])
def test_zip_slip_is_rejected_without_a_binding(app, project, name):
    from app.models import UtPipelineConfig
    from app.services.lanmatrix.errors import ServiceError
    from app.services.ut_pipeline import source_upload

    with pytest.raises(ServiceError):
        source_upload.store_sources(
            project.id,
            source=_file("bad.zip", _zip({name: b"nope"})),
            index=None,
            user_id=1,
        )
    assert UtPipelineConfig.query.filter_by(project_id=project.id).first() is None
