"""Fictional offline transcripts. No inference, API, approval, or Silver execution."""

import json
from copy import deepcopy

from sils_workflow.evidence import digest, hash_file
from sils_workflow.field_handoff import prepare
from sils_workflow.native_procedure import BLANK, SNAP, seal
from test_sils_field_handoff import capture, field
from test_sils_local_procedure import bench_file
from test_sils_workflow_procedures import cli, read, save, stage2


def flow(*args):
    process = cli("flow", *args)
    assert b"demo." not in process.stdout + process.stderr
    result = json.loads(process.stdout)
    assert result["platform_writes"] == result["sbs_writes"] == 0 and not result["run"]
    return result


def transcript(folder, response, response_id):
    reply, wire = folder / "reply.json", folder / "wire.json"
    save(reply, response)
    save(wire, {"schema": "sils-workflow.local-pi-receipt/1", "runner": "pi", "provider": "local-qwen",
                "requested_model": "qwen3.8-flash-next-iq3_s", "response_model": "qwen3.8-flash-next-iq3_s-0212",
                "thinking": "high", "http_status": 200, "local_route_verified": True, "tool_definitions": 0,
                "tool_calls": 0, "packet_id": response["packet_id"], "prompt_sha256": hash_file(folder / "prompt.txt"),
                "reply_sha256": digest(response), "response_id": response_id, "observed_at": "2025-02-01T12:00:00Z"})
    return ["--reply", reply, "--receipt", wire]


def start(tmp, stage2, *, export=True, bench=True):
    checked, matrix = stage2(input_text="demo.In を 1 V 以上 5 V 以下の整数から選んで設定する。",
                             output_text="demo.In の設定後 10 ms 以内に demo.Out が 2 V 以上であること。")
    design, first = tmp / "design/packet.json", tmp / "surface"
    current = ["--current-bench", bench_file(tmp, read(matrix))] if bench else []
    cli("local_procedure", "pack", "--objectives", checked, "--matrix", matrix, "--code-root", tmp / "src",
        "--objective", "a", *current, "--out", design.parent)
    source = tmp / "engineering"
    source.mkdir()
    table = source / "ports.csv"
    table.write_text("direction,module,scope,source_symbol,native_path,type,design_name\n"
                     "input,rig,main,In,demo.In,int,demo.In\noutput,rig,main,Out,demo.Out,int,demo.Out\n", "utf-8")

    def interface(pid, filename):
        mf = tmp / filename
        save(mf, {"schema": "sils-workflow.native-interface-evidence/1", "project_id": pid,
                  "design_packet_id": read(design)["packet_id"], "files": [{
                      "kind": "interface", "path": table.name, "sha256": hash_file(table), "line_start": 1, "line_end": 3}]})
        return ["--interface-root", source, "--interface-manifest", mf] if export else []

    result = flow("surface", "--design", design, *interface("demo", "design-ports.json"), "--out", first)
    assert result["status"] == "NEEDS_SURFACE_RESPONSE"
    packet = read(first / "packet.json")
    assert not packet["structure_only"]["forms"]
    reply = {"packet_id": packet["packet_id"], "scope": "APPLICATION", "gaps": [],
             "inputs": [{"claim": 1, "kind": "SOFTWARE", "point": "demo.In", "level": "EXTERNAL_BOUNDARY",
                         "code_refs": [1], "value": "3", "unit": "V"}],
             "observations": [{"claim": 2, "point": "demo.Out", "code_refs": [1],
                               "timing": {"claim": 2, "kind": "WITHIN", "fragment": "10 ms 以内",
                                          "anchor": "demo.In の設定後"}}],
             "binding_needs": [{"role": role, "index": 1, "symbol": name, "code_refs": [1],
                                "record": n if export else None, "form": None}
                               for n, (role, name) in enumerate([("stimulus", "In"), ("observation", "Out")], 1)]}
    return ["native", "--design", design, "--surface", first, "--matrix", matrix,
            *interface(2, "target-ports.json")], reply


def target(tmp, *, resources=True):
    matrix = read(tmp / "matrix/matrix.json")
    url = "http://localhost:8080"
    columns = ["test_id", "category", "category_name", "viewpoint", "test_no"]
    fields = [field(k, i, data_type="integer" if k in {"category", "test_no"} else "text")
              for i, k in enumerate(columns)]
    reference = dict(capture(1, "REF", fields), server=url)
    mapping = {"matrix_project_id": "demo", "document_sha256": matrix["document"]["sha256"], "reference_id": 1,
               "reference_code": "REF", "target_code": "VAL", "bindings": {"test_id": "validation_id"},
               "case_ids": {"a": "00-X9", "b": "00-X2"}, "work_layout": {
                   "categories": {"3": "判定"}, "classifications": {
                       key: {"category": 3, "viewpoint": "下限"} for key in ("a", "b")}}}
    plan = prepare(reference, matrix, mapping, url)
    save(tmp / "plan.json", plan)
    row = dict(zip(columns, plan["preview"]["test"][0]), id=99, uuid="fixture-id", steps="", version=4)
    empty = {"const": [], "io": [], "lib": []}
    io = [{"io_name": k, "io_path": "demo." + k} for k in ("In", "Out")] if resources else []
    snap = {"schema": SNAP, "url": url, "reference": {"project_id": 1, "code": "REF", "items": [{"steps": BLANK}],
            "resources": empty, "signals": []}, "target": {"project_id": 2, "code": "VAL", "items": [row],
            "resources": dict(empty, io=io), "signals": []}}
    save(tmp / "before.json", seal(snap))
    return ["--field-handoff", tmp / "plan.json", "--capture", tmp / "before.json"], snap


def second(tmp, *, resources=True):
    native = tmp / "native"
    reply = {"packet_id": read(native / "packet.json")["packet_id"], "status": "NATIVE", "gaps": [],
             "basis": [{"no": 1, "design_claims": [1, 2], "oracle_claims": [2]}],
             "resources": {"const": [], "lib": [], "io": []},
             "steps_doc": {"input_signals": [["入力", "demo.In"]], "expected_signals": [["出力", "demo.Out"]],
                           "steps": [{"no": 1, "inputs": ["3"], "expecteds": [">= 2"], "timing": "10 ms 以内"}]}}
    if not resources:
        reply["resources"]["io"] = [{"values": {"io_name": k, "io_path": "demo." + k},
                                     "design_claims": [i], "code_refs": [1], "interface_refs": [1]}
                                    for i, k in enumerate(("In", "Out"), 1)]
    return ["check", "--native", native, "--capture", tmp / "before.json"], reply


def test_missing_boundary_preserves_design_without_native_prompt(tmp_path, stage2):
    args, reply = start(tmp_path, stage2, export=False, bench=False)
    out = tmp_path / "stop"
    summary = flow(*args, *transcript(tmp_path / "surface", reply, "fixture-a"), "--out", out)
    assert summary["status"] == "NEEDS_BOUNDARY_EVIDENCE" and summary["missing_bindings"] == 2
    assert summary["testability"] == "NEEDS_EVIDENCE"
    semantic = read(out / "semantic/semantic.json")
    assert semantic["inputs"][0]["value"] == "3" and semantic["observations"][0]["predicate"]["value"] == "2"
    assert not (out / "prompt.txt").exists() and not (out / "case.patch.json").exists()


def test_typed_export_is_not_runtime_and_missing_io_is_a_plan_only(tmp_path, stage2):
    root = tmp_path
    args, reply = start(root, stage2, bench=False)
    scope, _ = target(root, resources=False)
    reply["gaps"] = ["NO_MODIFY_FORMS_PROVEN"]
    response = transcript(root / "surface", reply, "fixture-a")
    assert flow(*args, *scope, *response, "--out", root / "hold")["status"] == "REVIEW_SEMANTIC_GAPS"
    reply["gaps"] = []
    response = transcript(root / "surface", reply, "fixture-b")
    info = flow(*args, *scope, *response, "--out", root / "native")
    assert info["status"] == "NEEDS_NATIVE_RESPONSE" and info["capability"] == "NOT_ALL_ROLES_PROVED"
    assert read(root / "native/packet.json")["unregistered_target_io"] == [
        {"io_path": "demo.In", "in_target_resources_io": False, "requires_resources_io_proposal": True},
        {"io_path": "demo.Out", "in_target_resources_io": False, "requires_resources_io_proposal": True},
    ]
    check, answer = second(root, resources=False)
    result = flow(*check, *transcript(root / "native", answer, "fixture-c"), "--out", root / "checked")
    assert result["status"] == "BLOCKED_DEPENDENCIES" and result["missing"]["io"] == 2
    assert (root / "checked/dependencies.plan.json").exists() and not (root / "checked/case.patch.json").exists()


def test_replay_current_roles_four_fields_case_patch_and_exact_readback(tmp_path, stage2):
    root = tmp_path
    args, reply = start(root, stage2)
    scope, snap = target(root)
    reply["gaps"] = ["NO_MODIFY_FORMS_PROVEN"]
    response = transcript(root / "surface", reply, "fixture-a")
    wrong = deepcopy(snap)
    wrong["target"]["items"][0]["viewpoint"] = "別の観点"
    save(root / "before.json", seal(wrong))
    cli("flow", *args, *scope, *response, "--out", root / "drift", ok=False)
    assert not (root / "drift/prompt.txt").exists()
    save(root / "before.json", seal(snap))
    info = flow(*args, *scope, *response, "--out", root / "native")
    assert info["status"] == "NEEDS_NATIVE_RESPONSE" and info["capability"] == "ALL_LISTED_ROLES_PROVED"
    assert "unregistered_target_io" not in read(root / "native/packet.json")
    assert read(root / "native/packet.json")["row_binding"]["test_id"] == "00-X9"
    check, answer = second(root)
    cli("flow", *check, *transcript(root / "native", answer, "fixture-a"), "--out", root / "reused", ok=False)
    assert not (root / "reused").exists()
    changed = deepcopy(answer)
    changed["steps_doc"]["steps"][0]["inputs"] = ["5"]  # legal choice, but not the selected one
    blocked = flow(*check, *transcript(root / "native", changed, "fixture-b"), "--out", root / "changed")
    assert blocked["status"] == "BLOCKED_SEMANTIC_LOWERING" and not blocked["case_patch"]
    checked = root / "checked"
    report = flow(*check, *transcript(root / "native", answer, "fixture-c"), "--out", checked)
    assert report["status"] == "READY_FOR_AUTHORIZED_CLI_WRITE" and report["case_patch"]
    patch = read(checked / "case.patch.json")
    assert patch["version"] == 4 and set(patch["changes"]) == {"steps"}
    snap["target"]["items"][0].update(version=5, **patch["changes"])
    save(root / "after.json", seal(snap))
    verify = ["verify", "--before", root / "before.json", "--after", root / "after.json", "--checked", checked]
    assert flow(*verify)["status"] == "VERIFIED_NATIVE_WRITE"
    patch["changes"]["test_id"] = "00-X2"
    save(checked / "case.patch.json", patch)
    cli("flow", *verify, ok=False)
