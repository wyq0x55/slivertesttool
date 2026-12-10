"""Exercise model generation across its real IPC boundary, using no Silver license."""
import xml.etree.ElementTree as ET
from textwrap import dedent

import pytest

from app.runners.silver_runner import SilGenerationError, SilverRunner


@pytest.fixture
def project_api(tmp_path, monkeypatch):
    packages = tmp_path / "packages"
    api = packages / "synopsys" / "silver" / "remotescripting"
    api.mkdir(parents=True)
    for directory in (api, api.parent, api.parent.parent):
        (directory / "__init__.py").touch()
    (packages / "Pyro4.py").write_text(
        "from types import SimpleNamespace\nconfig = SimpleNamespace()\n", encoding="utf-8")
    (api / "remotesilverapi.py").write_text(dedent("""\
        import os
        import xml.etree.ElementTree as ET

        class LocalSilverNative:
            def __init__(self, **options):
                self.process = self
                self.pid = os.getpid()
                self.project = ET.Element("config")

            def poll(self):
                return None

            def add_module(self, *, index, sil_line):
                return "module-id"

            def set_module_property(self, module, key, value):
                assert (module, key, value) == ("module-id", "remote_cluster", "host32")

            def set_project_property(self, key, value):
                # The vendor API expects a double, not a serialized XML string.
                assert type(value) is float
                if key == os.environ.get("FAKE_REJECT_PROPERTY"):
                    raise ValueError("fixture rejected " + key)
                ET.SubElement(self.project, "property", name=key, value=str(value))

            def save(self, path):
                ET.ElementTree(self.project).write(path, encoding="utf-8")

            def exit(self, *, force):
                pass
        """), encoding="utf-8")
    monkeypatch.syspath_prepend(str(packages))
    monkeypatch.setenv("SILVER_HOME", str(tmp_path / "fake-only"))
    monkeypatch.delenv("FAKE_REJECT_PROPERTY", raising=False)
    return tmp_path / "output.sil"


def test_generate_sil_saves_numeric_project_properties(project_api):
    saved = SilverRunner().generate_sil(project_api, "host.dll", "host.sbs")
    properties = ET.parse(saved).getroot().findall("property")
    assert [(p.get("name"), p.get("value")) for p in properties] == [
        ("macroStep", "0.001"), ("speedup", "0.0"),
    ]


def test_generate_sil_reports_second_property_failure(project_api, monkeypatch):
    monkeypatch.setenv("FAKE_REJECT_PROPERTY", "speedup")
    with pytest.raises(SilGenerationError, match="fixture rejected speedup") as caught:
        SilverRunner().generate_sil(project_api, "host.dll", "host.sbs")
    assert caught.value.stage == "silver_configure"
    assert caught.value.operation == 'set_project_property("speedup", 0.0)'
    assert not project_api.exists()
