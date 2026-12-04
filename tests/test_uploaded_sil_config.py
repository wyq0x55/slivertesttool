"""Uploaded Silver .sil files become the project's runnable configuration."""

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest
from werkzeug.datastructures import FileStorage

from test_model_snapshot import app


XML = """<workspace>
  <modules>
    <gui-module/>
    <module>
      <uuid>host</uuid>
      <sil-line>C:/client/engine.dll -S C:/client/engine.sbs</sil-line>
      <enabled>true</enabled>
    </module>
    <module>
      <uuid>judge</uuid>
      <sil-line>Python.dll ${JUDGEPY}</sil-line>
      <enabled>true</enabled>
    </module>
  </modules>
  <property name="macroStep" value="0.01"/>
</workspace>
"""


@pytest.fixture()
def project(app):
    from app.extensions import db
    from app.models import Project

    row = Project(code="UPLOADSIL", name="Uploaded sil", owner_id=None)
    db.session.add(row)
    db.session.commit()
    return row


def upload(name, content):
    if isinstance(content, str):
        content = content.encode("utf-8")
    return FileStorage(stream=BytesIO(content), filename=name)


def test_uploaded_sil_is_retargeted_and_summarized(app, project):
    from app.services import project_model_service as models

    saved = models.add_bundle_model(
        project.id, "plant", upload("host.dll", b"dll"),
        upload("host.sbs", "variable veh_speed;"),
        app.config_obj, pdb=upload("host.pdb", b"pdb"), version="v1",
        sil=upload("plant.sil", XML))

    sil = Path(saved["path"]).read_text(encoding="utf-8")
    assert "C:/client" not in sil
    assert "host.dll" in sil and "host.sbs" in sil
    assert "Python.dll" in sil
    assert 'value="0.01"' in sil
    assert "speedup" not in sil
    config = saved["test_config"]
    assert config["source"] == "uploaded-sil"
    assert config["properties"]["macroStep"] == "0.01"
    assert config["sbs_variables"] == ["veh_speed"]
    assert config["files"] == {"dll": "host.dll", "sbs": "host.sbs", "pdb": "host.pdb"}
    assert any(line == "host.dll -S host.sbs" for line in config["modules"])
    assert any("Python.dll" in line for line in config["modules"])
    assert models.list_models(project.id)[0]["test_config"]["sbs_variables"] == ["veh_speed"]


def test_uploaded_sil_with_quoted_paths_can_be_pinned_and_composed(app, project, tmp_path):
    from app.runners.silver_runner import compose_run_sil
    from app.services import project_model_service as models, run_evidence_service as evidence

    body = XML.replace(
        "C:/client/engine.dll -S C:/client/engine.sbs",
        '"C:/client build/engine.dll" -S "C:/client build/engine.sbs"',
    ).replace(
        "Python.dll ${JUDGEPY}", '"C:/client install/Python.dll" ${JUDGEPY}',
    ).replace(
        "</workspace>",
        '<working-dir>C:/client build</working-dir><property name="note" value="ignored.dll"/></workspace>',
    )
    saved = models.add_bundle_model(
        project.id, "my plant", upload("host model.dll", b"dll"),
        upload("host signals.sbs", b"variable speed;"), app.config_obj,
        pdb=upload("host model.pdb", b"pdb"), version="v1", sil=upload("plant.sil", body),
    )
    saved_path = Path(saved["path"])
    assert ET.parse(saved_path).findtext("working-dir") == ""
    previous = ET.parse(saved_path)
    previous.find("working-dir").text = "C:/client build"
    previous.write(saved_path, encoding="utf-8")
    workspace = tmp_path / "workspace"
    inputs = workspace / "inputs"
    inputs.mkdir(parents=True)
    task = SimpleNamespace(id=1, task_key="T000001", test_id="TC-1", project_id=project.id,
                           workspace=str(workspace), run_count=1, sil_relpath=str(saved_path),
                           sil_name="my plant", sil_version="v1")
    attempt = evidence.pin_attempt(task, inputs)
    pinned = attempt / "model"
    execution = pinned / saved_path.name
    assert (pinned / "host model.dll").read_bytes() == b"dll"
    assert (pinned / "host model.pdb").read_bytes() == b"pdb"
    assert (pinned / "host signals.sbs").read_bytes() == b"variable speed;"
    run = ET.fromstring(compose_run_sil(
        execution.read_bytes(), ["Python.dll ${RUNNERPY}"], {"RUNNERPY": "runner.py"},
        working_dir=pinned,
    ))
    assert run.findtext("working-dir") == str(pinned)
    modules = {entry.findtext("uuid"): entry for entry in run.findall("./modules/module")}
    assert modules["judge"].findtext("sil-line") == '"Python.dll" ${JUDGEPY}'
    assert modules["judge"].findtext("enabled") == "false"
    assert modules["host"].findtext("sil-line") == (
        f'"{(pinned / "host model.dll").as_posix()}" -S "{(pinned / "host signals.sbs").as_posix()}"')
    assert run.find("property[@name='note']").get("value") == "ignored.dll"
    assert ET.parse(pinned / "approved.sil").findtext("working-dir") == "C:/client build"


def test_uploaded_sil_rejects_a_missing_dependency_without_keeping_a_model(app, project):
    from app.models import ProjectModel
    from app.services import project_model_service as models

    body = XML.replace("Python.dll ${JUDGEPY}", "C:/client/extra.dll")
    with pytest.raises(models.ModelError, match="extra.dll"):
        models.add_bundle_model(
            project.id, "plant", upload("host.dll", b"dll"),
            upload("host.sbs", b"variable speed;"),
            app.config_obj, pdb=upload("host.pdb", b"pdb"), version="v1",
            sil=upload("plant.sil", body))
    assert ProjectModel.query.filter_by(project_id=project.id).count() == 0
