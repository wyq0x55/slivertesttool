"""Unit tests for silver_cli `source` commands (upload, browse, search, pull)."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

P = "/api/v1/projects/7/sources"


def _envelope(data):
    return {"success": True, "data": data, "error": None, "request_id": "req"}


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def cli_harness(monkeypatch, capsys):
    from silver_cli import runner
    from silver_cli.transport import Client

    monkeypatch.setenv("SILVER_CLI_URL", "http://127.0.0.1:5000")
    for var in ("SILVER_CLI_USERNAME", "SILVER_CLI_PASSWORD"):
        monkeypatch.delenv(var, raising=False)

    state = {"calls": [], "responses": [], "files_written": {}}

    def fake_request(self, method, path, **kwargs):
        state["calls"].append((method, path, kwargs))
        assert state["responses"], f"Unexpected HTTP request: {method} {path}"
        next_item = state["responses"].pop(0)
        if isinstance(next_item, Exception):
            raise next_item
        if callable(next_item):
            return next_item(method, path, kwargs)
        return _envelope(copy.deepcopy(next_item))

    monkeypatch.setattr(Client, "__init__", lambda self, *args, **kwargs: setattr(self, "timeout", 30))
    monkeypatch.setattr(Client, "request", fake_request)

    def run(*arguments, responses=()):
        state["calls"].clear()
        state["responses"] = list(responses)
        code = runner.main(list(arguments))
        out = json.loads(capsys.readouterr().out)
        assert not state["responses"], "Expected HTTP responses were not consumed"
        return code, out, list(state["calls"])

    return run


def test_source_upload_dir_dry_run_and_confirm_excludes_git(cli_harness, tmp_path):
    ws_dir = tmp_path / "env"
    (ws_dir / ".git").mkdir(parents=True)
    (ws_dir / ".git" / "config").write_text("git-internal", encoding="utf-8")
    (ws_dir / "overwrite").mkdir()
    (ws_dir / "overwrite" / "hook.c").write_text("int hook = 1;\n", encoding="utf-8")
    (ws_dir / "notes.tmp").write_text("ignored", encoding="utf-8")

    # Dry-run sends zero HTTP requests.
    code, out, calls = cli_harness(
        "source", "upload", "7", "--kind", "test_env", "--dir", str(ws_dir),
        "--version", "v1.0", "--exclude", "*.tmp", "--dry-run",
    )
    assert code == 0 and out["data"]["dry_run"] is True
    assert calls == []
    assert out["data"]["requests"][0]["path"] == P + "/upload"

    # Without --confirm, exits 2.
    code, out, calls = cli_harness(
        "source", "upload", "7", "--kind", "test_env", "--dir", str(ws_dir),
    )
    assert code == 2 and out["error"]["code"] == "CONFIRM_REQUIRED"
    assert calls == []

    # With --confirm, packs directory excluding .git and *.tmp into archive zip.
    captured_entries = {}

    def verify_upload(method, path, kwargs):
        assert method == "POST" and path == P + "/upload"
        field, archive_path = kwargs["files"][0]
        assert field == "archive"
        with zipfile.ZipFile(archive_path, "r") as zf:
            captured_entries.update({name: zf.read(name) for name in zf.namelist()})
        return _envelope({"source": {"id": 11, "kind": "test_env", "revision": 1}})

    code, out, _ = cli_harness(
        "source", "upload", "7", "--kind", "test_env", "--dir", str(ws_dir),
        "--exclude", "*.tmp", "--version", "v1.0", "--confirm",
        responses=[verify_upload],
    )
    assert code == 0
    assert out["data"]["source"]["id"] == 11
    assert set(captured_entries) == {"overwrite/hook.c"}


def test_source_browse_read_search_update_activate_delete(cli_harness):
    code, out, calls = cli_harness(
        "source", "list", "7", "--kind", "product_src", "--active",
        responses=[{"sources": [], "active_by_kind": {}}],
    )
    assert code == 0 and calls[0][2]["query"] == [("kind", "product_src"), ("active_only", "1")]

    code, _, calls = cli_harness(
        "source", "read", "7", "5", "--path", "src/a.c", "--start-line", "10", "--end-line", "50",
        responses=[{"path": "src/a.c", "content": "x"}],
    )
    assert code == 0 and calls[0][2]["query"] == [("path", "src/a.c"), ("start_line", "10"), ("end_line", "50")]

    code, _, calls = cli_harness(
        "source", "search", "7", "5", "--q", "SILS_", "--mode", "content", "--glob", "*.c", "--limit", "25",
        responses=[{"matches": []}],
    )
    assert code == 0
    assert calls[0][2]["query"] == [("q", "SILS_"), ("mode", "content"), ("limit", "25"), ("glob", "*.c")]

    code, _, calls = cli_harness(
        "source", "update", "7", "5", "--version", "v2", "--note", "fixed", "--confirm",
        responses=[{"source": {"id": 5}}],
    )
    assert code == 0 and calls[0][:2] == ("PATCH", P + "/5")
    assert calls[0][2]["json_body"] == {"version": "v2", "note": "fixed"}

    code, _, calls = cli_harness(
        "source", "activate", "7", "5", "--confirm",
        responses=[{"source": {"id": 5, "is_active": True}}],
    )
    assert code == 0 and calls[0][:2] == ("POST", P + "/5/activate")

    code, _, calls = cli_harness(
        "source", "delete", "7", "5", "--confirm",
        responses=[{"removed": {"id": 5}}],
    )
    assert code == 0 and calls[0][:2] == ("DELETE", P + "/5")


def test_source_pull_verifies_sha256_unpacks_and_writes_workspace_manifest(cli_harness, tmp_path):
    prod_bytes = _make_zip({"src/algo.c": b"int step(void) { return 1; }\n"})
    env_bytes = _make_zip({"overwrite/hook.c": b"int SILS_Flag = 0;\n", "model.sbs": b"SILS_Flag\n"})
    prod_sha = hashlib.sha256(prod_bytes).hexdigest()
    env_sha = hashlib.sha256(env_bytes).hexdigest()

    active_payload = {
        "active_by_kind": {
            "product_src": {
                "id": 10, "project_id": 7, "kind": "product_src", "revision": 1,
                "name": "ecu", "version": "v1", "editable": False, "archive_sha256": prod_sha,
            },
            "test_env": {
                "id": 12, "project_id": 7, "kind": "test_env", "revision": 3,
                "name": "env", "version": "v3", "editable": True, "archive_sha256": env_sha,
            },
            "specifications": None,
            "workspace": None,
        }
    }

    def serve_download(payload, sha):
        def _handler(_method, _path, kwargs):
            out_path = Path(kwargs["output"])
            out_path.write_bytes(payload)
            return _envelope({"path": str(out_path), "bytes": len(payload), "sha256": sha})
        return _handler

    dest = tmp_path / "local_ws"
    code, out, _ = cli_harness(
        "source", "pull", "7", "--dest", str(dest),
        responses=[active_payload, serve_download(prod_bytes, prod_sha), serve_download(env_bytes, env_sha)],
    )
    assert code == 0
    assert (dest / "product_src" / "src" / "algo.c").read_text(encoding="utf-8").startswith("int step")
    assert (dest / "test_env" / "overwrite" / "hook.c").is_file()
    ws_manifest = json.loads((dest / ".silver-workspace.json").read_text(encoding="utf-8"))
    assert ws_manifest["project_id"] == 7
    assert [entry["kind"] for entry in ws_manifest["sources"]] == ["product_src", "test_env"]
    assert ws_manifest["sources"][0]["editable"] is False
    assert ws_manifest["sources"][1]["editable"] is True

    # Pulling again without --force refuses overwriting populated destination.
    code, err_out, _ = cli_harness(
        "source", "pull", "7", "--dest", str(dest),
        responses=[active_payload],
    )
    assert code == 2 and err_out["error"]["code"] == "DEST_NOT_EMPTY"

    # Corrupted SHA-256 checksum fails before touching destination.
    code, err_out, _ = cli_harness(
        "source", "pull", "7", "--dest", str(dest), "--force", "--kind", "product_src",
        responses=[active_payload, serve_download(prod_bytes, "0" * 64)],
    )
    assert code == 7 and err_out["error"]["code"] == "CHECKSUM_MISMATCH"


def test_source_pull_rejects_zip_slip_on_client_unpack(cli_harness, tmp_path):
    evil_zip = _make_zip({"../outside.txt": b"evil"})
    evil_sha = hashlib.sha256(evil_zip).hexdigest()
    listing = {
        "active_by_kind": {
            "product_src": {
                "id": 99, "project_id": 7, "kind": "product_src", "revision": 1,
                "name": "evil", "version": "", "editable": False, "archive_sha256": evil_sha,
            }
        }
    }

    def dl(_m, _p, kwargs):
        Path(kwargs["output"]).write_bytes(evil_zip)
        return _envelope({"path": str(kwargs["output"]), "bytes": len(evil_zip), "sha256": evil_sha})

    dest = tmp_path / "ws"
    code, out, _ = cli_harness(
        "source", "pull", "7", "--dest", str(dest), "--kind", "product_src",
        responses=[listing, dl],
    )
    assert code == 7 and out["error"]["code"] == "UNSAFE_ARCHIVE"
    assert not (tmp_path / "outside.txt").exists()
