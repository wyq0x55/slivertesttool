"""WinAMS STUB archives are bound to finalized receipts and explicit jobs."""

import csv
import hashlib
import io
import json
import stat
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_ut_pipeline import _configure, _enqueue, _job
from test_ut_pipeline import env as pipeline_env  # noqa: F401

from app.extensions import db
from app.models import AuditLog, LMUser
from app.services.lanmatrix import projects_service
from app.services.ut_pipeline import pipeline, stub_export
from app.services.ut_pipeline.bridge import BridgeError, BridgeSettings, UtAgentBridge


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def _winams_stub(*callees, source_name="a.c", call_max=5):
    headers = ("aipf_std_def.h", "Platform_Types.h", "Std_Types.h", "Compiler.h")
    lines = [
        "#define WINAMS_STUB",
        "#ifdef WINAMS_STUB",
        "#ifdef __cplusplus",
        'extern "C" {',
        "#endif",
        "",
        f"#define CALL_MAX  {call_max}",
        "",
        "/* WinAMS 参考工程的公共类型头；项目头路径由编译命令提供。 */",
        *(f'#include "{header}"' for header in headers),
        "",
    ]
    declarations, bodies, aliases = [], [], []
    for callee in callees:
        stub_name = f"AMSTB_{callee}"
        declarations.append(f"int {stub_name}(int x) __attribute__((used));")
        bodies.extend([
            f"/* WINAMS_STUB[{source_name}:{callee}:{stub_name}:inout:::counter<CALLCNT_{callee}>] */",
            f"/*    {callee} => Stub */",
            f"int {stub_name}(int x)",
            "{",
            f"    static volatile u1 CALLCNT_{callee};",
            f"    static volatile int ARG00_{callee}[ CALL_MAX ];",
            "    static volatile int AMIN_return[CALL_MAX];",
            "",
            f"    CALLCNT_{callee}++;",
            f"    ARG00_{callee}[CALLCNT_{callee} - 1] = x;",
            "",
            f"    return AMIN_return[CALLCNT_{callee} - 1];",
            "}",
            "",
        ])
        aliases.append(f'int {callee}(int x) __attribute__((alias("{stub_name}"), used));')
    lines.extend(declarations)
    lines.append("/*--------------------------------- stub function --------------------------------*/")
    lines.extend(bodies)
    if aliases:
        lines.append("/* ARM GCC link aliases: original call -> AMSTB symbol */")
        lines.extend(aliases)
    lines.extend([
        "#ifdef __cplusplus",
        "}",
        "#endif",
        "#endif /* WINAMS_STUB */",
    ])
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def _set_functions(env, monkeypatch, specs):
    rows = [
        {"row": index, "callcnt": index, "source_name": Path(source_rel).name,
         "function": name, "source_rel": source_rel, "unit_rel": f"WinAMS/{source_rel}/{name}"}
        for index, (name, source_rel) in enumerate(specs, 1)
    ]
    monkeypatch.setattr(env.bridge, "index", lambda manifest, index_csv, product_root: rows)
    status, body = env.call("post", "/targets/import")
    assert status == 200, body
    _, body = env.call("get", "/targets")
    env.targets = {target["function"]: target["id"] for target in body["data"]}
    return env.targets


def _read_stub_index(archive):
    raw = archive.read("stub-index.csv")
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    assert rows[0] == ["function", "source_rel", "job_id", "stub_path", "stub_symbols"]
    by_job = {}
    for row in rows[1:]:
        assert len(row) == 5
        job_id = int(row[2])
        assert job_id not in by_job
        by_job[job_id] = {
            "function": row[0],
            "source_rel": row[1],
            "job_id": job_id,
            "stub_path": row[3],
            "stub_symbols": row[4],
        }
    return raw, by_job


@pytest.fixture()
def generated(request, app_ctx, monkeypatch):
    env = request.getfixturevalue("pipeline_env")
    generate = env.bridge.generate
    receipt_paths = {}
    env.shared_stub = None
    env.unit_stubs = {}
    env.stub_groups = {}

    def generate_with_receipts(manifest, index_csv, product_root, out, functions, **options):
        document = generate(manifest, index_csv, product_root, out, functions, **options)
        document["provenance"]["project_id"] = "manifest-project"
        ready = out / "unit-ready"
        ready.mkdir()
        rows = {item["function"]: item["row"]
                for item in env.bridge.index(manifest, index_csv, product_root)}
        if env.shared_stub is not None:
            shared_group_id = _sha(b"shared group")
            group_path = out / ".winams-stub-groups" / shared_group_id / "AMSTB_SrcFile.c"
            group_path.parent.mkdir(parents=True, exist_ok=True)
            group_path.write_bytes(env.shared_stub)
        for unit in document["units"]:
            name = unit["function"]
            row = rows[name]
            unit_dir = (out / name).resolve()
            unit_dir.mkdir()
            unit.update(row=row, output_dir=str(unit_dir))
            artifacts = {}
            for key in ("testcsv", "ir_json", "intent_manifest"):
                old = Path(unit[key])
                filename = {"ir_json": "function-ir.json", "intent_manifest": "test-intents.json"}
                path = old.rename(unit_dir / filename.get(key, old.name))
                unit[key] = str(path)
                artifacts[key] = {"path": str(path), "sha256": _sha(path.read_bytes())}
            stub = unit_dir / "AMSTB_SrcFile.c"
            stub.write_bytes(env.unit_stubs.get(
                name, f"/* {name} */\r\nint shared_dependency(void) {{ return {row}; }}\r\n".encode()))
            unit["stub"] = str(stub)
            artifacts["stub"] = {"path": str(stub), "sha256": _sha(stub.read_bytes())}
            summary = unit_dir / "test-intents-summary.json"
            summary_data = {"status": unit["status"], "artifact_identity": {
                "stub": artifacts["stub"]["sha256"], "function_ir": artifacts["ir_json"]["sha256"],
                "testcsv": artifacts["testcsv"]["sha256"],
            }}
            if name in env.stub_groups:
                label, group_bytes = env.stub_groups[name]
                group_id = _sha(f"{out.parent.name}:{label}".encode())
                group_path = out / ".winams-stub-groups" / group_id / "AMSTB_SrcFile.c"
                group_path.parent.mkdir(parents=True, exist_ok=True)
                group_path.write_bytes(group_bytes)
                summary_data["stub_group"] = {
                    "id": group_id, "sha256": _sha(group_bytes), "unit_rel": name,
                }
            elif env.shared_stub is not None:
                summary_data["stub_group"] = {
                    "id": shared_group_id, "sha256": _sha(env.shared_stub), "unit_rel": name,
                }
            _write_json(summary, summary_data)
            artifacts["intent_summary"] = {"path": str(summary), "sha256": _sha(summary.read_bytes())}
            path = ready / f"row-{row}.json"
            _write_json(path, {"contract": "ut-agent.generated-unit/1", "unit": unit,
                               "provenance": document["provenance"], "artifacts": artifacts})
            receipt_paths[out.parent.name, row] = path
        return document

    monkeypatch.setattr(env.bridge, "generate", generate_with_receipts)
    env.targets = _configure(env)
    env.receipts = receipt_paths
    env.bridge_calls = []
    env.workspace = Path(app_ctx.config["WORKSPACE_DIR"])
    env.damage_export = None

    def fake_export(receipts, out):
        assert not out.exists()
        env.bridge_calls.append((receipts, out))
        out.mkdir()
        units, indexed = [], {}
        for path in receipts:
            receipt = json.loads(path.read_bytes())
            artifacts = receipt["artifacts"]
            artifact = artifacts["stub"]
            summary = json.loads(Path(artifacts["intent_summary"]["path"]).read_bytes())
            group = summary.get("stub_group")
            root = path.parents[1]
            if group:
                binding = "generated-group"
                source = root / ".winams-stub-groups" / group["id"] / "AMSTB_SrcFile.c"
                stub_sha = group["sha256"]
            else:
                binding = "legacy-unit"
                source = Path(artifact["path"])
                stub_sha = artifact["sha256"]
            group_id = env.override_group_id or _sha(str(source).encode())
            indexed[group_id] = {"group_id": group_id, "binding": binding,
                                 "stub_sha256": stub_sha, "source": source}
            unit = receipt["unit"]
            units.append({
                "project_id": receipt["provenance"]["project_id"], "provenance": receipt["provenance"],
                "function": unit["function"], "source_rel": unit["source_rel"], "row": unit["row"],
                "generation_status": unit["status"], "stub_sha256": stub_sha,
                "function_ir_sha256": artifacts["ir_json"]["sha256"],
                "generated_stub_sha256": artifact["sha256"], "testcsv_sha256": artifacts["testcsv"]["sha256"],
                "group_id": group_id, "group_binding": binding,
            })
        for group_id, group in indexed.items():
            stub_path = "AMSTB_SrcFile.c" if len(indexed) == 1 else f"groups/{group_id}/AMSTB_SrcFile.c"
            destination = out / stub_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(group.pop("source").read_bytes())
            group["stub_path"] = stub_path
        for unit in units:
            unit["stub_path"] = indexed[unit["group_id"]]["stub_path"]
        groups = list(indexed.values())
        if env.damage_export:
            env.damage_export(out, units, groups)
        manifest = {"contract": "ut-agent.stub-export/2", "format": "winams-c",
                    "link_scope": "stub-group", "units": units, "groups": groups}
        path = out / "stub-export.json"
        _write_json(path, manifest)
        return {**manifest, "output_root": str(out), "manifest_path": str(path)}

    env.override_group_id = None
    monkeypatch.setattr(env.bridge, "export_stubs", fake_export, raising=False)
    return env


def _download(env, *ids, client=None):
    return (client or env.client).get(env.base + "/stubs/export",
                                     query_string={"job_ids": ",".join(map(str, ids))})


def _bulk_download(env, **body):
    return env.client.post(env.base + "/stubs/export", json=body, headers=env.headers)


def _assert_failure(env, response, status, message):
    assert response.status_code == status
    assert response.mimetype == "application/json"
    assert "Content-Disposition" not in response.headers
    assert message in response.get_json()["error"]["message"]
    assert not list(env.workspace.rglob(".stub-export-*"))


def _assert_archive(env, response, job_ids):
    assert response.status_code == 200 and response.mimetype == "application/zip", response.data
    assert "attachment" in response.headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert "同一次链接" in archive.read("README.txt").decode()
        silver = archive.read("silver-manifest.json")
        assert all(field not in silver for field in (b"output_root", b"manifest_path", b"output_dir"))
        assert str(env.workspace).encode() not in silver
        silver = json.loads(silver)
        entries = silver["units"]
        manifest = json.loads(archive.read("stub-export.json"))
        groups = {group["group_id"]: group for group in manifest["groups"]}
        files = [group["stub_path"] for group in groups.values()]
        assert archive.namelist() == ["stub-export.json", *files, "silver-manifest.json", "README.txt"]
        assert manifest["link_scope"] == "stub-group"
        assert [group["stub_path"] for group in silver["groups"]] == files
        assert [entry["job_id"] for entry in entries] == job_ids
        for entry, unit in zip(entries, manifest["units"]):
            job = _job(env, entry["job_id"])
            receipt = json.loads(env.receipts[f"b{job['batch_id']}", entry["row"]].read_bytes())
            stub = receipt["artifacts"]["stub"]
            group = groups[unit["group_id"]]
            path = group["stub_path"]
            expected_bytes = env.shared_stub or Path(stub["path"]).read_bytes()
            assert archive.read(path) == expected_bytes
            assert b"int shared_dependency(void)" in archive.read(path)
            assert _sha(archive.read(path)) == entry["stub_sha256"] == unit["stub_sha256"] == group["stub_sha256"]
            assert unit["generated_stub_sha256"] == stub["sha256"]
            current = next(attempt for attempt in job["attempts"] if attempt["id"] == job["current_attempt_id"])
            assert entry == {
                "project_id": env.pid, "batch_id": job["batch_id"], "job_id": job["id"],
                "function": receipt["unit"]["function"], "source_rel": receipt["unit"]["source_rel"],
                "row": receipt["unit"]["row"], "generation_status": job["generation_status"],
                "job_state": job["state"], "machine_verdict": job["last_verdict"],
                "generator_testcsv_sha256": receipt["artifacts"]["testcsv"]["sha256"],
                "current_attempt_id": current["id"], "current_attempt_origin": current["origin"],
                "current_attempt_csv_sha256": current["csv_sha256"], "stub_sha256": _sha(expected_bytes),
                "generated_stub_sha256": stub["sha256"], "group_id": unit["group_id"],
                "group_binding": "generated-group" if env.shared_stub else "legacy-unit", "stub_path": path,
            }
    assert not list(env.workspace.rglob(".stub-export-*"))
    return entries


def test_single_export_uses_historical_job_and_keeps_state(generated, app_ctx):
    env = generated
    [old_id] = _enqueue(env, env.targets["f"])
    [latest_id] = _enqueue(env, env.targets["f"])
    before = _job(env, old_id)
    assert before["superseded_by"] == latest_id
    [entry] = _assert_archive(env, _download(env, old_id, old_id), [old_id])
    after = _job(env, old_id)
    assert {key: value for key, value in after.items() if key != "timing"} == {
        key: value for key, value in before.items() if key != "timing"
    }
    with app_ctx.app_context():
        audit = AuditLog.query.filter_by(action="ut.stubs.export").one()
        assert audit.project_id == env.pid and audit.batch_id == str(before["batch_id"])
        assert audit.new_value == {
            "project_id": env.pid, "batch_id": before["batch_id"], "batch_ids": [before["batch_id"]],
            "job_ids": [old_id], "count": 1, "stub_sha256": {str(old_id): entry["stub_sha256"]},
        }


def test_batch_export_keeps_legacy_dependencies_in_separate_groups(generated):
    env = generated
    ids = _enqueue(env, env.targets["f"], env.targets["g"])
    batch_id = _job(env, ids[0])["batch_id"]
    status, body = env.call("get", "/jobs", query_string={"batch_id": batch_id, "stub_candidates": 1})
    assert status == 200 and body["data"] == [
        {"id": job_id, "batch_id": batch_id, "generation": {"row": row, "testcsv": True, "stub": True}}
        for row, job_id in enumerate(reversed(ids), 1)
    ]
    entries = _assert_archive(env, _download(env, *ids), ids)
    assert entries[0]["stub_sha256"] != entries[1]["stub_sha256"]
    assert [entry["stub_path"] for entry in entries] == [
        f"groups/{entry['group_id']}/AMSTB_SrcFile.c" for entry in entries
    ]


def test_export_reuses_frozen_stub_for_single_batch_and_split_requests(generated, monkeypatch):
    env = generated
    env.shared_stub = b"int shared_dependency(void) { return 42; }\r\n"
    ids = _enqueue(env, env.targets["f"], env.targets["g"])
    [single] = _assert_archive(env, _download(env, ids[0]), ids[:1])
    batch = _assert_archive(env, _download(env, *ids), ids)
    assert batch[0] == single
    assert batch[0]["group_id"] == batch[1]["group_id"]
    assert batch[0]["stub_path"] == batch[1]["stub_path"] == "AMSTB_SrcFile.c"
    assert batch[0]["generated_stub_sha256"] != batch[1]["generated_stub_sha256"]

    monkeypatch.setattr(stub_export, "MAX_JOBS", 1)
    response = _bulk_download(env, job_ids=ids)
    assert response.status_code == 200, response.get_json()
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        silver = json.loads(archive.read("silver-manifest.json"))
        assert silver["units"] == batch
        assert [name for name in archive.namelist() if name.endswith(".c")] == ["AMSTB_SrcFile.c"]
        assert archive.read("AMSTB_SrcFile.c") == env.shared_stub
        assert len(silver["groups"]) == 1
        assert len(silver["parts"]) == 2
        assert {json.loads(archive.read(part["manifest"]))["groups"][0]["group_id"]
                for part in silver["parts"]} == {single["group_id"]}
    assert not list(env.workspace.rglob(".stub-export-*"))


def test_project_export_picks_latest_generated_job_for_each_indexed_function(generated, app_ctx):
    from app.models import UtJob

    env = generated
    earlier_ids = _enqueue(env, env.targets["f"], env.targets["g"])
    [latest] = _enqueue(env, env.targets["f"])
    [pending] = _enqueue(env, env.targets["f"])
    with app_ctx.app_context():
        db.session.get(UtJob, pending).generation = None
        db.session.commit()
    status, listing = env.call("get", "/jobs")
    assert status == 200
    assert {job["id"]: job["stub_available"] for job in listing["data"]} == {
        **dict.fromkeys(earlier_ids, True), latest: True, pending: False,
    }
    response = _bulk_download(env, scope="project")
    assert response.status_code == 200 and response.mimetype == "application/zip", response.data
    assert f'filename="ut-stubs-p{env.pid}.zip"' in response.headers["Content-Disposition"]
    expected_job_ids = [earlier_ids[0], latest]
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        silver_bytes = archive.read("silver-manifest.json")
        assert all(field not in silver_bytes for field in (b"output_root", b"manifest_path", b"output_dir"))
        assert str(env.workspace).encode() not in silver_bytes
        silver = json.loads(silver_bytes)
        manifest = json.loads(archive.read("stub-export.json"))
        groups = {group["group_id"]: group for group in manifest["groups"]}
        files = [group["stub_path"] for group in groups.values()]
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert set(names) == {"stub-export.json", *files, "silver-manifest.json", "stub-index.csv", "README.txt"}
        assert [group["stub_path"] for group in silver["groups"]] == files
        assert [entry["job_id"] for entry in silver["units"]] == expected_job_ids
        _, index_rows = _read_stub_index(archive)
        assert set(index_rows) == set(expected_job_ids)
        for entry, unit in zip(silver["units"], manifest["units"]):
            job = _job(env, entry["job_id"])
            receipt = json.loads(env.receipts[f"b{job['batch_id']}", entry["row"]].read_bytes())
            stub = receipt["artifacts"]["stub"]
            group = groups[unit["group_id"]]
            path = group["stub_path"]
            expected_bytes = Path(stub["path"]).read_bytes()
            assert archive.read(path) == expected_bytes
            assert _sha(archive.read(path)) == entry["stub_sha256"] == unit["stub_sha256"] == group["stub_sha256"]
            current = next(attempt for attempt in job["attempts"] if attempt["id"] == job["current_attempt_id"])
            assert entry == {
                "project_id": env.pid, "batch_id": job["batch_id"], "job_id": job["id"],
                "function": receipt["unit"]["function"], "source_rel": receipt["unit"]["source_rel"],
                "row": receipt["unit"]["row"], "generation_status": job["generation_status"],
                "job_state": job["state"], "machine_verdict": job["last_verdict"],
                "generator_testcsv_sha256": receipt["artifacts"]["testcsv"]["sha256"],
                "current_attempt_id": current["id"], "current_attempt_origin": current["origin"],
                "current_attempt_csv_sha256": current["csv_sha256"], "stub_sha256": _sha(expected_bytes),
                "generated_stub_sha256": stub["sha256"], "group_id": unit["group_id"],
                "group_binding": "legacy-unit", "stub_path": path, "stub_symbols": None,
            }
            assert index_rows[job["id"]] == {
                "function": receipt["unit"]["function"],
                "source_rel": receipt["unit"]["source_rel"],
                "job_id": job["id"],
                "stub_path": path,
                "stub_symbols": "unknown",
            }
    assert not list(env.workspace.rglob(".stub-export-*"))
    with app_ctx.app_context():
        assert AuditLog.query.filter_by(action="ut.stubs.export").one().object_type == "ut_project"


def test_project_export_mixed_omits_empty_groups_and_indexes_symbols(generated, monkeypatch):
    env = generated
    targets = _set_functions(env, monkeypatch, [
        ("f", "src/a.c"),
        ("g", "src/a.c"),
        ("h", "src/b.c"),
    ])
    f_stub = _winams_stub("zeta_read", "alpha_write", source_name="a.c")
    g_empty = _winams_stub()
    h_empty = b"  \r\n\t\n"
    env.unit_stubs = {"f": f_stub, "g": g_empty, "h": h_empty}
    env.stub_groups = {
        "f": ("grp-f", f_stub),
        "g": ("grp-g", g_empty),
        "h": ("grp-h", h_empty),
    }
    ids = _enqueue(env, targets["f"], targets["g"], targets["h"])
    job_by_func = {_job(env, job_id)["target"]["function"]: job_id for job_id in ids}

    first = _bulk_download(env, scope="project")
    second = _bulk_download(env, scope="project")
    assert first.status_code == 200 and first.mimetype == "application/zip", first.data
    assert second.status_code == 200 and second.mimetype == "application/zip", second.data

    with zipfile.ZipFile(io.BytesIO(first.data)) as archive, zipfile.ZipFile(io.BytesIO(second.data)) as repeat:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert set(names) == {
            "stub-export.json", "AMSTB_SrcFile.c", "silver-manifest.json", "stub-index.csv", "README.txt",
        }
        assert [name for name in names if name.endswith(".c")] == ["AMSTB_SrcFile.c"]
        assert archive.read("AMSTB_SrcFile.c") == f_stub

        raw_manifest = json.loads(archive.read("stub-export.json"))
        assert len(raw_manifest["groups"]) == 3
        assert len(raw_manifest["units"]) == 3
        raw_by_func = {unit["function"]: unit for unit in raw_manifest["units"]}

        silver = json.loads(archive.read("silver-manifest.json"))
        assert len(silver["groups"]) == 1
        assert silver["groups"][0]["group_id"] == raw_by_func["f"]["group_id"]
        assert silver["groups"][0]["binding"] == "generated-group"
        assert silver["groups"][0]["stub_sha256"] == _sha(f_stub)
        assert silver["groups"][0]["stub_path"] == "AMSTB_SrcFile.c"

        units_by_func = {unit["function"]: unit for unit in silver["units"]}
        assert set(units_by_func) == {"f", "g", "h"}
        assert units_by_func["f"]["stub_path"] == "AMSTB_SrcFile.c"
        assert units_by_func["f"]["stub_symbols"] == ["AMSTB_zeta_read", "AMSTB_alpha_write"]
        assert units_by_func["f"]["group_id"] == raw_by_func["f"]["group_id"]
        assert units_by_func["f"]["group_binding"] == "generated-group"
        assert units_by_func["f"]["stub_sha256"] == _sha(f_stub)

        for name, expected_bytes in (("g", g_empty), ("h", h_empty)):
            assert units_by_func[name]["stub_path"] is None
            assert units_by_func[name]["stub_symbols"] == []
            assert units_by_func[name]["group_id"] == raw_by_func[name]["group_id"]
            assert units_by_func[name]["group_binding"] == "generated-group"
            assert units_by_func[name]["stub_sha256"] == _sha(expected_bytes)
            assert units_by_func[name]["generated_stub_sha256"] == _sha(expected_bytes)

        csv_raw, index_rows = _read_stub_index(archive)
        repeat_csv_raw, _ = _read_stub_index(repeat)
        assert csv_raw == repeat_csv_raw
        assert index_rows == {
            job_by_func["f"]: {
                "function": "f", "source_rel": "src/a.c", "job_id": job_by_func["f"],
                "stub_path": "AMSTB_SrcFile.c", "stub_symbols": "AMSTB_zeta_read;AMSTB_alpha_write",
            },
            job_by_func["g"]: {
                "function": "g", "source_rel": "src/a.c", "job_id": job_by_func["g"],
                "stub_path": "", "stub_symbols": "",
            },
            job_by_func["h"]: {
                "function": "h", "source_rel": "src/b.c", "job_id": job_by_func["h"],
                "stub_path": "", "stub_symbols": "",
            },
        }

    monkeypatch.setattr(stub_export, "MAX_JOBS", 1)
    chunked = _bulk_download(env, scope="project")
    assert chunked.status_code == 200 and chunked.mimetype == "application/zip", chunked.data
    with zipfile.ZipFile(io.BytesIO(chunked.data)) as archive:
        chunked_silver = json.loads(archive.read("silver-manifest.json"))
        assert len(chunked_silver["parts"]) == 3
        for part in chunked_silver["parts"]:
            part_manifest = json.loads(archive.read(part["manifest"]))
            assert len(part_manifest["units"]) == 1
            assert len(part_manifest["groups"]) == 1
            assert part_manifest["groups"][0]["stub_path"] == "AMSTB_SrcFile.c"
        assert [name for name in archive.namelist() if name.endswith(".c")] == ["AMSTB_SrcFile.c"]
        assert archive.read("AMSTB_SrcFile.c") == f_stub
        assert chunked_silver["groups"] == silver["groups"]
        assert chunked_silver["units"] == silver["units"]
        chunked_csv_raw, _ = _read_stub_index(archive)
        assert chunked_csv_raw == csv_raw
    assert not list(env.workspace.rglob(".stub-export-*"))


def test_project_export_shared_group_keeps_bytes_and_per_unit_symbols(generated, monkeypatch):
    env = generated
    targets = _set_functions(env, monkeypatch, [
        ("f", "src/a.c"),
        ("g", "src/a.c"),
        ("h", "src/a.c"),
    ])
    env.shared_stub = _winams_stub("gamma_calc", "alpha_io", "beta_log", source_name="a.c")
    env.unit_stubs = {
        "f": _winams_stub("gamma_calc", "alpha_io", source_name="a.c"),
        "g": _winams_stub("beta_log", source_name="a.c"),
        "h": _winams_stub(),
    }
    ids = _enqueue(env, targets["f"], targets["g"], targets["h"])
    job_by_func = {_job(env, job_id)["target"]["function"]: job_id for job_id in ids}

    response = _bulk_download(env, scope="project")
    assert response.status_code == 200 and response.mimetype == "application/zip", response.data
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert [name for name in archive.namelist() if name.endswith(".c")] == ["AMSTB_SrcFile.c"]
        assert archive.read("AMSTB_SrcFile.c") == env.shared_stub
        silver = json.loads(archive.read("silver-manifest.json"))
        assert len(silver["groups"]) == 1
        shared_group = silver["groups"][0]
        assert shared_group["stub_path"] == "AMSTB_SrcFile.c"
        assert shared_group["stub_sha256"] == _sha(env.shared_stub)
        units_by_func = {unit["function"]: unit for unit in silver["units"]}
        for name in ("f", "g", "h"):
            assert units_by_func[name]["group_id"] == shared_group["group_id"]
            assert units_by_func[name]["group_binding"] == "generated-group"
            assert units_by_func[name]["stub_path"] == "AMSTB_SrcFile.c"
            assert units_by_func[name]["stub_sha256"] == _sha(env.shared_stub)
            assert units_by_func[name]["generated_stub_sha256"] == _sha(env.unit_stubs[name])
        assert units_by_func["f"]["stub_symbols"] == ["AMSTB_gamma_calc", "AMSTB_alpha_io"]
        assert units_by_func["g"]["stub_symbols"] == ["AMSTB_beta_log"]
        assert units_by_func["h"]["stub_symbols"] == []

        _, index_rows = _read_stub_index(archive)
        assert index_rows == {
            job_by_func["f"]: {
                "function": "f", "source_rel": "src/a.c", "job_id": job_by_func["f"],
                "stub_path": "AMSTB_SrcFile.c", "stub_symbols": "AMSTB_gamma_calc;AMSTB_alpha_io",
            },
            job_by_func["g"]: {
                "function": "g", "source_rel": "src/a.c", "job_id": job_by_func["g"],
                "stub_path": "AMSTB_SrcFile.c", "stub_symbols": "AMSTB_beta_log",
            },
            job_by_func["h"]: {
                "function": "h", "source_rel": "src/a.c", "job_id": job_by_func["h"],
                "stub_path": "AMSTB_SrcFile.c", "stub_symbols": "",
            },
        }
    assert not list(env.workspace.rglob(".stub-export-*"))


def test_project_export_all_empty_omits_all_c_files_and_keeps_manifests(generated):
    env = generated
    f_empty = _winams_stub()
    g_empty = b" \t\r\n"
    env.unit_stubs = {"f": f_empty, "g": g_empty}
    env.stub_groups = {"f": ("empty-canonical", f_empty)}
    ids = _enqueue(env, env.targets["f"], env.targets["g"])
    job_by_func = {_job(env, job_id)["target"]["function"]: job_id for job_id in ids}

    response = _bulk_download(env, scope="project")
    assert response.status_code == 200 and response.mimetype == "application/zip", response.data
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert set(names) == {"stub-export.json", "silver-manifest.json", "stub-index.csv", "README.txt"}
        assert [name for name in names if name.endswith(".c")] == []

        raw_manifest = json.loads(archive.read("stub-export.json"))
        assert len(raw_manifest["groups"]) == 2
        assert len(raw_manifest["units"]) == 2
        raw_by_func = {unit["function"]: unit for unit in raw_manifest["units"]}

        silver = json.loads(archive.read("silver-manifest.json"))
        assert silver["groups"] == []
        units_by_func = {unit["function"]: unit for unit in silver["units"]}
        assert units_by_func["f"]["group_binding"] == "generated-group"
        assert units_by_func["g"]["group_binding"] == "legacy-unit"
        for name, expected_bytes in (("f", f_empty), ("g", g_empty)):
            assert units_by_func[name]["stub_path"] is None
            assert units_by_func[name]["stub_symbols"] == []
            assert units_by_func[name]["group_id"] == raw_by_func[name]["group_id"]
            assert units_by_func[name]["stub_sha256"] == _sha(expected_bytes)
            assert units_by_func[name]["generated_stub_sha256"] == _sha(expected_bytes)

        _, index_rows = _read_stub_index(archive)
        assert index_rows == {
            job_by_func["f"]: {
                "function": "f", "source_rel": "src/a.c", "job_id": job_by_func["f"],
                "stub_path": "", "stub_symbols": "",
            },
            job_by_func["g"]: {
                "function": "g", "source_rel": "src/a.c", "job_id": job_by_func["g"],
                "stub_path": "", "stub_symbols": "",
            },
        }
    assert not list(env.workspace.rglob(".stub-export-*"))


def test_explicit_job_and_batch_exports_preserve_empty_stubs_and_exclude_index(generated):
    env = generated
    f_empty = _winams_stub()
    g_stub = _winams_stub("dep_one", source_name="a.c")
    env.unit_stubs = {"f": f_empty, "g": g_stub}
    env.stub_groups = {"f": ("grp-empty", f_empty), "g": ("grp-used", g_stub)}
    ids = _enqueue(env, env.targets["f"], env.targets["g"])

    for response in (_download(env, *ids), _bulk_download(env, job_ids=ids)):
        assert response.status_code == 200 and response.mimetype == "application/zip", response.data
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            assert "stub-index.csv" not in archive.namelist()
            c_files = [name for name in archive.namelist() if name.endswith(".c")]
            assert len(c_files) == 2
            silver = json.loads(archive.read("silver-manifest.json"))
            assert len(silver["groups"]) == 2
            assert all("stub_symbols" not in unit for unit in silver["units"])
            by_func = {unit["function"]: unit for unit in silver["units"]}
            assert archive.read(by_func["f"]["stub_path"]) == f_empty
            assert archive.read(by_func["g"]["stub_path"]) == g_stub

    project_response = _bulk_download(env, scope="project")
    assert project_response.status_code == 200 and project_response.mimetype == "application/zip"
    with zipfile.ZipFile(io.BytesIO(project_response.data)) as archive:
        assert "stub-index.csv" in archive.namelist()
        assert [name for name in archive.namelist() if name.endswith(".c")] == ["AMSTB_SrcFile.c"]
        assert archive.read("AMSTB_SrcFile.c") == g_stub
        silver = json.loads(archive.read("silver-manifest.json"))
        by_func = {unit["function"]: unit for unit in silver["units"]}
        assert by_func["f"]["stub_path"] is None and by_func["f"]["stub_symbols"] == []
        assert by_func["g"]["stub_path"] == "AMSTB_SrcFile.c"
        assert by_func["g"]["stub_symbols"] == ["AMSTB_dep_one"]
    assert not list(env.workspace.rglob(".stub-export-*"))


def test_project_export_fails_integrity_before_omitting_empty_stub(generated):
    env = generated
    f_empty = _winams_stub()
    env.unit_stubs = {"f": f_empty}
    env.stub_groups = {"f": ("grp-empty", f_empty)}
    [job_id] = _enqueue(env, env.targets["f"])

    def corrupt_empty_output(out, _units, groups):
        (out / groups[0]["stub_path"]).write_bytes(b"   ")

    env.damage_export = corrupt_empty_output
    _assert_failure(env, _bulk_download(env, scope="project"), 400, "STUB SHA-256 不一致")
    assert len(env.bridge_calls) == 1

    env.damage_export = None
    receipt_path = env.receipts[f"b{_job(env, job_id)['batch_id']}", 1]
    receipt = json.loads(receipt_path.read_bytes())
    Path(receipt["artifacts"]["stub"]["path"]).write_bytes(b"   ")
    _assert_failure(env, _bulk_download(env, scope="project"), 400, "stub SHA-256")
    assert len(env.bridge_calls) == 1


def test_multiselect_preserves_both_historical_versions_of_one_function(generated):
    env = generated
    [first] = _enqueue(env, env.targets["f"])
    [second] = _enqueue(env, env.targets["f"])
    response = _bulk_download(env, job_ids=[second, first, second])
    assert response.status_code == 200, response.get_json()
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        silver = json.loads(archive.read("silver-manifest.json"))
        assert [unit["job_id"] for unit in silver["units"]] == [second, first]
        assert silver["parts"] == [
            {"manifest": f"part-{number:04d}/stub-export.json", "job_ids": [job_id]}
            for number, job_id in enumerate([second, first], 1)
        ]
        for number, entry in enumerate(silver["units"], 1):
            root = f"part-{number:04d}/"
            [unit] = json.loads(archive.read(root + "stub-export.json"))["units"]
            assert unit["stub_path"] == "AMSTB_SrcFile.c"
            assert unit["group_id"] == entry["group_id"]
            assert _sha(archive.read(entry["stub_path"])) == entry["stub_sha256"]


def test_multi_part_failure_never_sends_a_partial_zip(generated, monkeypatch, app_ctx):
    env = generated
    ids = _enqueue(env, env.targets["f"], env.targets["g"])
    monkeypatch.setattr(stub_export, "MAX_JOBS", 1)

    def fail_second(_out, _units, _groups):
        if len(env.bridge_calls) == 2:
            raise BridgeError("second part failed")

    env.damage_export = fail_second
    _assert_failure(env, _bulk_download(env, job_ids=ids), 400, "second part failed")
    assert len(env.bridge_calls) == 2
    with app_ctx.app_context():
        assert AuditLog.query.filter_by(action="ut.stubs.export").count() == 0


def test_split_export_rejects_conflicting_sha_for_the_same_group(generated, monkeypatch):
    env = generated
    ids = _enqueue(env, env.targets["f"], env.targets["g"])
    env.override_group_id = _sha(b"same group id")
    monkeypatch.setattr(stub_export, "MAX_JOBS", 1)
    _assert_failure(env, _bulk_download(env, job_ids=ids), 400, "绑定或 SHA-256 不一致")
    assert len(env.bridge_calls) == 2


def test_bridge_groups_bound_argument_count_and_size(monkeypatch):
    paths = [Path(f"row-{number}.json") for number in range(101)]
    receipts = [{"provenance": {"project_id": "test"},
                 "unit": {"source_rel": "src/a.c", "function": f"f{number}"}}
                for number in range(len(paths))]
    assert [len(paths[group]) for group in stub_export._bridge_groups(paths, receipts)] == [100, 1]
    monkeypatch.setattr(stub_export, "_BRIDGE_ARGUMENT_LIMIT", 30)
    assert [len(paths[group]) for group in stub_export._bridge_groups(paths[:2], receipts[:2])] == [1, 1]


def test_export_requires_login_and_project_view(generated, app_ctx):
    env = generated
    [job_id] = _enqueue(env, env.targets["f"])
    anonymous = app_ctx.test_client()
    _assert_failure(env, _download(env, job_id, client=anonymous), 401, "")
    with app_ctx.app_context():
        viewer = LMUser(username="outside-ut-project", display_name="Outside UT project")
        viewer.set_password("outside-ut-project")
        db.session.add(viewer)
        db.session.commit()
        viewer_id = viewer.id
    with anonymous.session_transaction() as session:
        session["lm_user_id"] = viewer_id
    _assert_failure(env, _download(env, job_id, client=anonymous), 403, "")
    assert not env.bridge_calls


def test_unknown_and_cross_project_job_fail_the_whole_request(generated, app_ctx):
    env = generated
    ids = _enqueue(env, env.targets["f"], env.targets["g"])
    with app_ctx.app_context():
        admin = LMUser.query.filter_by(is_system_admin=True).first()
        project = projects_service.create_project(admin, code="OUT", name="Other UT", project_type="unit_test")
        db.session.commit()
        outside_id = project.id
    response = env.client.get(f"/api/v1/projects/{outside_id}/ut/stubs/export", query_string={"job_ids": ids[0]})
    _assert_failure(env, response, 404, f"#{ids[0]}")
    _assert_failure(env, _download(env, ids[0], max(ids) + 1), 404, "不存在")
    assert not env.bridge_calls


@pytest.mark.parametrize(("damage", "message"), [
    ("missing", "缺少生成回执"),
    ("identity", "身份不一致"),
    ("stub", "stub SHA-256"),
    ("testcsv", "testcsv SHA-256"),
    ("forged_testcsv", "与登记的生成版本不一致"),
    ("outside", "escapes"),
])
def test_damaged_receipt_aborts_batch_before_bridge(generated, damage, message):
    env = generated
    first, second = _enqueue(env, env.targets["f"], env.targets["g"])
    path = env.receipts[f"b{_job(env, second)['batch_id']}", 1]
    receipt = json.loads(path.read_bytes())
    if damage == "missing":
        path.unlink()
    elif damage == "identity":
        receipt["unit"]["row"] += 1
        _write_json(path, receipt)
    elif damage == "outside":
        receipt["unit"]["output_dir"] = str(env.workspace)
        _write_json(path, receipt)
    else:
        key = "testcsv" if damage == "forged_testcsv" else damage
        artifact = receipt["artifacts"][key]
        data = b"changed"
        Path(artifact["path"]).write_bytes(data)
        if damage == "forged_testcsv":
            artifact["sha256"] = _sha(data)
            _write_json(path, receipt)
    _assert_failure(env, _download(env, first, second), 400, message)
    assert not env.bridge_calls


@pytest.mark.parametrize(("damage", "message"), [
    ("failure", "bridge rejected the stub"),
    ("traversal", "ZIP 路径"),
    ("backslash", "ZIP 路径"),
    ("absolute", "ZIP 路径"),
    ("duplicate", "重复"),
    ("missing", "AMSTB_SrcFile.c"),
    ("hash", "STUB SHA-256 不一致"),
    ("testcsv_hash", "哈希不一致"),
    ("generated_stub_hash", "哈希不一致"),
    ("unknown_group", "缺少有效的 STUB 组"),
    ("binding", "STUB 组绑定"),
])
def test_export_output_failure_cleans_temporary_directory(generated, damage, message):
    env = generated
    ids = _enqueue(env, env.targets["f"], env.targets["g"])

    def corrupt(out, units, groups):
        path = out / groups[1]["stub_path"]
        if damage == "failure":
            raise BridgeError("bridge rejected the stub")
        if damage == "missing":
            path.unlink()
        elif damage == "hash":
            path.write_bytes(b"wrong bytes")
        elif damage == "testcsv_hash":
            units[1]["testcsv_sha256"] = _sha(b"wrong TestCsv")
        elif damage == "generated_stub_hash":
            units[1]["generated_stub_sha256"] = _sha(b"wrong generated STUB")
        elif damage == "unknown_group":
            units[1]["group_id"] = _sha(b"unknown group")
        elif damage == "binding":
            groups[1]["binding"] = "generated-group"
        else:
            groups[1]["stub_path"] = {
                "traversal": "../AMSTB_SrcFile.c", "backslash": "groups\\AMSTB_SrcFile.c",
                "absolute": "/AMSTB_SrcFile.c", "duplicate": groups[0]["stub_path"],
            }[damage]

    env.damage_export = corrupt
    _assert_failure(env, _download(env, *ids), 400, message)
    assert len(env.bridge_calls) == 1


def test_zip_write_failure_is_atomic(generated, monkeypatch):
    env = generated
    [job_id] = _enqueue(env, env.targets["f"])
    original = zipfile.ZipFile.writestr

    def fail_on_stub(archive, path, *args, **kwargs):
        if path.endswith(".c"):
            raise OSError("ZIP write fault")
        return original(archive, path, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", fail_on_stub)
    _assert_failure(env, _download(env, job_id), 400, "ZIP write fault")


@pytest.mark.parametrize("linked", ["receipt", "output", "frozen"])
def test_export_rejects_links_even_when_their_contents_match(generated, monkeypatch, linked):
    env = generated
    if linked == "frozen":
        env.shared_stub = b"frozen stub"
    [job_id] = _enqueue(env, env.targets["f"])
    original = Path.lstat

    def linked_stat(path):
        if (linked == "receipt" and path.name == "row-1.json"
                or linked == "output" and path.parent.name == "export" and path.name == "AMSTB_SrcFile.c"
                or linked == "frozen" and path.name == ".winams-stub-groups"):
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return original(path)

    monkeypatch.setattr(Path, "lstat", linked_stat)
    _assert_failure(env, _download(env, job_id), 400, "不允许符号链接")


@pytest.mark.parametrize("commands", [None, ["generate"], ["generate", "export-stubs"]])
def test_old_or_misconfigured_agent_explains_how_to_fix_it(generated, tmp_path, monkeypatch, commands):
    env = generated
    [job_id] = _enqueue(env, env.targets["f"])
    root = tmp_path / "old-agent"
    if commands:
        package = root / "src" / "ut_agent"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "__main__.py").write_text(
            "import argparse, sys\n"
            "parser = argparse.ArgumentParser()\n"
            f"parser.add_argument('command', choices={commands!r})\n"
            "parser.add_argument('--unit-ready', action='append')\n"
            "parser.add_argument('--out')\n"
            "parser.parse_args(sys.argv[2:])\n", encoding="utf-8")
    bridge = UtAgentBridge(BridgeSettings(str(root), sys.executable, "", 10, 10, 10))
    monkeypatch.setattr(pipeline, "get_bridge", lambda: bridge)
    _assert_failure(env, _download(env, job_id), 400, "14b540c" if commands else "UT_AGENT_ROOT")


def test_bridge_contract_and_argument_order(tmp_path, monkeypatch):
    package = tmp_path / "src" / "ut_agent"
    package.mkdir(parents=True)
    (package / "__main__.py").touch()
    bridge = UtAgentBridge(BridgeSettings(str(tmp_path), sys.executable, "", 10, 10, 10))
    first, second, out = [tmp_path / name for name in ("row-1.json", "row-2.json", "out")]
    result = {"contract": "ut-agent.stub-export/2", "format": "winams-c", "link_scope": "stub-group"}
    envelope = {"contract": "ut-agent.bridge/1", "ok": True, "export": result}

    def run(args, *, timeout):
        assert args == ["export-stubs", "--grouped", "--unit-ready", str(first),
                        "--unit-ready", str(second), "--out", str(out)]
        assert timeout == 10
        return envelope

    monkeypatch.setattr(bridge, "_run", run)
    assert bridge.export_stubs([first, second], out) == result
    for document, key, value in (
            (envelope, "ok", 1), (envelope, "contract", "other"),
            (result, "contract", "ut-agent.stub-export/1"), (result, "format", "other"),
            (result, "link_scope", "single-function")):
        with monkeypatch.context() as patch:
            patch.setitem(document, key, value)
            with pytest.raises(BridgeError, match="不兼容"):
                bridge.export_stubs([first, second], out)


def test_rejects_invalid_or_oversized_job_id_lists(generated):
    env = generated
    for ids, message in [([], "正整数"), (["../row-1.json"], "正整数"), ([1] * 101, "最多导出 100")]:
        _assert_failure(env, _download(env, *ids), 400, message)
    for body in ({}, {"scope": "batch"}, {"job_ids": ["../row-1.json"]}):
        _assert_failure(env, _bulk_download(env, **body), 400, "正整数数组")
