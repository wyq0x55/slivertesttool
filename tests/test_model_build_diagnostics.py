"""No Silver installation, seat or production data is used in these failure cases."""
import json
from pathlib import Path

import pytest

from app.runners import build_diagnostics as diagnostics
from app.runners import silver_runner as runner


@pytest.mark.parametrize(("kind", "status"), [
    ("missing", "missing"), ("empty", "empty"), ("locked", "unreadable"),
    ("binary", "unreadable"), ("utf16", "available"), ("read-error", "unreadable"),
])
def test_actual_failure_survives_log_and_cleanup_problems(monkeypatch, tmp_path, kind, status):
    original = runner.RunnerError("original add_module failure")
    log_paths = []

    class FakeSession:
        def __init__(self, home, options, deadline, **kwargs):
            path = Path(options["args"][0][3:].strip("\"'"))
            log_paths.append(path)
            if kind == "empty":
                path.touch()
            elif kind == "locked":
                path.mkdir()
            elif kind == "binary":
                path.write_bytes(b"MZ\0\x80synthetic")
            elif kind == "utf16":
                path.write_text("explanation\n" * 1400 + "无法加载依赖模块", encoding="utf-16")

        def add_module(self, **kwargs):
            raise original

    def fail(*_):
        raise RuntimeError("secondary problem")

    monkeypatch.setenv("SILVER_HOME", str(tmp_path))
    monkeypatch.setattr(runner, "_SilverSession", FakeSession)
    monkeypatch.setattr(runner.SilverRunner, "_safe_dispose", staticmethod(fail))
    if kind == "read-error":
        monkeypatch.setattr(diagnostics, "read_console", fail)
    with pytest.raises(runner.SilGenerationError, match="^original add_module failure$") as raised:
        runner.SilverRunner().generate_sil(tmp_path / "fixture.sil", "a.dll", "a.sbs")
    error = raised.value
    assert error.__cause__ is original
    assert error.stage == "silver_add_module" and error.operation == "add_module"
    assert error.console_capture["status"] == status
    assert error.console_capture["truncated"] is (kind == "utf16")
    if kind == "utf16":
        assert error.console.endswith("无法加载依赖模块")
    else:
        assert error.console == ""
    assert not log_paths[0].exists()


def test_diagnostics_are_bounded_and_do_not_serialize_credentials_sql_binary_or_locals(tmp_path):
    marker = "private-test-marker"
    pem_label = "PRIVATE KEY"  # Fixture only; keep literal PEM headers out of repository scans.
    log = tmp_path / "Console.log"
    log.write_text(
        "Authorization: Bearer " + marker * 1700 + "\n"
        + "\n".join(line.replace("MARKER", marker) for line in [
            'Cookie: session=MARKER; another=MARKER', 'api_key="MARKER with spaces"',
            "postgresql://someone:MARKER@localhost/db", "Authorization: Basic MARKER",
            "'access_token': 'MARKER'", "token=MARKER", "PGPASSWORD=MARKER",
            f"-----BEGIN {pem_label}-----\nMARKER\n-----END {pem_label}-----",
            "ERROR: lib-a.dll could not be loaded",
        ]), encoding="utf-8")
    capture = diagnostics.read_console(log)
    assert capture["truncated"] and marker not in capture["text"]
    assert capture["text"].endswith("ERROR: lib-a.dll could not be loaded")

    from sqlalchemy.exc import StatementError

    sql_error = StatementError("query failed", "insert into data values (:token)", {"token": marker}, None)
    try:
        raise sql_error
    except StatementError as exc:
        try:
            raise ValueError(b"private-test-marker") from exc
        except ValueError as thrown:
            report = diagnostics.build_report("bundle_publish", thrown)
    assert report["truncated"] and marker not in json.dumps(report)
    assert "insert into" not in json.dumps(report)
    assert len(report["exception_chain"]) == 2

    error = RuntimeError("detail\n" * 100_000)
    error.__cause__ = error
    bounded = diagnostics.build_report("bundle_generate", error)
    assert bounded["truncated"] and len(bounded["exception_chain"]) == 1
    assert len(bounded["exception_chain"][0]["message"]) <= 2048
