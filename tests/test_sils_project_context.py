"""Offline project reuse and case isolation with fictional local-model receipts."""

import json
from copy import deepcopy

import pytest

from sils_workflow.evidence import hash_file
from sils_workflow.incremental import context_sources
from test_sils_evidence_walk import anchor, base, lines, respond, walk
from test_sils_flow import transcript
from test_sils_workflow_procedures import cli, read, save, stage2


def context(args, out, ok=True):
    result = cli("project_context", *args, "--out", out, ok=ok)
    assert b"example.c" not in result.stdout + result.stderr
    if ok:
        summary = json.loads(result.stdout)
        assert summary["platform_writes"] == 0 and summary["run"] is False
    else:
        assert not out.exists()


@pytest.fixture
def project(tmp_path, stage2):
    root = tmp_path
    stage2(input_text="demo.In を設定する。", output_text="demo.Out を確認する。")
    src = root / "src/example.c"
    save(root / "windows.json", {"candidate_refs": [{"path": src.name, "sha256": hash_file(src),
                                                     "line_start": 1, "line_end": 2}]})
    (root / "flags").write_text("v1")
    scope = base(root)
    scope.remove("--objective")
    scope.remove("a")
    scope.extend(["--compile-config", root / "flags"])
    args = ["project", *scope, "--windows", root / "windows.json"]
    request = root / "project-request"
    context(args, request)
    p = read(request / "packet.json")
    assert "claims" not in p and "objective_id" not in p and "purpose_ja" not in p
    reply = {"packet_id": p["packet_id"], "facts": [
        {"section": "module_map", "symbol": "tick", "summary_ja": "Output assignment.", "code_refs": [1]}],
        "gaps": ["Clock unknown."]}
    context([*args, "--request", request, *transcript(request, reply, "project")], root / "project")
    assert read(root / "project/module_map.json")["facts"][0]["id"] == 1
    assert read(root / "project/task_schedule.json")["facts"] == []
    return scope


def case(root, scope, name, *, seed=False):
    a, b, c = [root / (name + suffix) for suffix in ("1", "2", "3")]
    args = [*scope, "--objective", name]
    project_args = ["--project-context", root / "project/project.json"]
    walk_scope = args + project_args if seed else base(root)
    walk_scope[walk_scope.index("--objective") + 1] = name
    walk(walk_scope, a)
    if seed:
        packet = read(a / "packet.json")
        assert packet["project_index"]["lookup_candidates"][0]["locations"] == [["F1", 2]]
        assert not packet["excerpts"]
        respond(a, "FINISH", anchor(line=2, quote="tick"))
        walk(walk_scope, root / "unseen", a, ok=False)
    respond(a, "REQUEST", lines(), rid=name + "-read")
    walk(walk_scope, b, a)
    respond(b, "FINISH", anchor(line=2, quote="tick", start=1, end=2), rid=name + "-finish")
    walk(walk_scope, c, b)
    return [*args, "--walk", c / "walk.json", *project_args, *(["--seed-project"] if seed else [])]


def mapping(root, args):
    folder = root / "map-request"
    context(["map", *args], folder)
    p = read(folder / "packet.json")
    assert p["project_facts"][0]["locations"][0]["line"] == 2
    reply = {"packet_id": p["packet_id"], "links": [
        {"role": "implementation", "symbol": "tick", "code_refs": [1], "project_refs": [1],
         "claim_ids": [1], "summary_ja": "Assignment in tick."}], "gaps": ["Missing external input."]}
    return folder, reply


def test_reuse_project_but_never_another_objectives_map(tmp_path, project):
    root = tmp_path
    args = case(root, project, "a")
    folder, reply = mapping(root, args)
    context(["map", *args, "--request", folder, *transcript(folder, reply, "mapping")], root / "mapped")
    link = ["--implementation", root / "mapped/implementation.json"]
    cli("local_procedure", "pack", *args, *link, "--out", root / "design")
    d = read(root / "design/packet.json")
    assert d["context_candidates"]["links"] == reply["links"]
    assert d["context_candidates"]["project_gaps"] == ["Clock unknown."]
    assert context_sources(d, read(root / "e.json")["source_files"]) == {"example.c"}
    with pytest.raises(ValueError, match="outside the pinned scope"):
        context_sources(d, {})
    assert d["testability"] == "NEEDS_EVIDENCE" and d["step_mode"] == "BLOCKED"
    cli("flow", "surface", "--design", root / "design/packet.json", "--out", root / "surface")
    surface = read(root / "surface/packet.json")
    assert surface["context_candidates"] == d["context_candidates"]
    assert surface["input_spans"][0]["spans"][0]["required_operands"] == {"value": None, "unit": None}
    response = {"packet_id": surface["packet_id"], "scope": "APPLICATION", "gaps": ["UNKNOWN_TIMING"],
                "inputs": [{"claim": 1, "kind": "SOFTWARE", "point": "In", "level": "INTERNAL_PROXY",
                            "code_refs": [1], "value": None, "unit": None}],
                "observations": [{"claim": 2, "point": "Out", "code_refs": [1],
                                  "timing": {"kind": "UNSPECIFIED", "claim": None, "fragment": None, "anchor": None}}],
                "binding_needs": [{"role": role, "index": 1, "code_refs": [1], "symbol": symbol,
                                   "record": None, "form": None}
                                  for role, symbol in [("stimulus", "In"), ("observation", "Out")]]}
    native = ["native", "--design", root / "design/packet.json", "--surface", root / "surface"]
    cli("flow", *native, *transcript(root / "surface", response, "mapping"), "--out", root / "duplicate", ok=False)
    audit = cli("flow", *native, *transcript(root / "surface", response, "surface"), "--out", root / "checked")
    assert json.loads(audit.stdout)["status"] == "NEEDS_BOUNDARY_EVIDENCE"
    assert not (root / "checked/packet.json").exists()
    assert "external_input" in d["context_candidates"]["unmapped_roles"]
    other = case(root, project, "b", seed=True)
    context(["map", *other], root / "other")
    assert read(root / "other/packet.json")["project_sha256"] == read(folder / "packet.json")["project_sha256"]
    cli("local_procedure", "pack", *other, *link, "--out", root / "foreign", ok=False)
    cli("local_procedure", "pack", *args, "--out", root / "missing", ok=False)
    (root / "flags").write_text("v2")
    cli("local_procedure", "pack", *args, *link, "--out", root / "stale", ok=False)


def test_reject_invalid_links_stale_context_and_receipts(tmp_path, project):
    root = tmp_path
    args = case(root, project, "a")
    folder, reply = mapping(root, args)
    for key, value in [("symbol", "tic"), ("claim_ids", [0]), ("project_refs", [2]),
                       ("code_refs", [True]), ("role", "runtime_verified")]:
        bad = deepcopy(reply)
        bad["links"][0][key] = value
        context(["map", *args, "--request", folder, *transcript(folder, bad, "map")], root / key, False)
    for rid in ("project", "a-finish"):
        context(["map", *args, "--request", folder, *transcript(folder, reply, rid)], root / "reuse", False)
    path = root / "project/project.json"
    archive = read(path)
    archive["reply"]["facts"][0]["summary_ja"] = "Changed"
    save(path, archive)
    context(["map", *args], root / "tamper", False)
