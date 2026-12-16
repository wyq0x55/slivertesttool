"""Synthetic local receipts for source discovery and static Silver export selection."""

import json
from copy import deepcopy

import pytest

from sils_workflow.evidence import hash_file
from sils_workflow.native_procedure import interface_records, static_directions
from sils_workflow.native_surface import Registry, exports
from test_sils_evidence_walk import base, respond
from test_sils_flow import flow, start, transcript
from test_sils_project_context import context
from test_sils_workflow_procedures import cli, read, save, stage2


def trace(scope, dest, previous=None, ok=True):
    cmd = ["next", "--previous", previous, "--reply", previous / "reply.json",
           "--receipt", previous / "wire.json"] if previous else ["start"]
    result = cli("boundary_trace", *cmd, *scope, "--out", dest, ok=ok)
    assert b"demo." not in result.stdout + result.stderr
    if not ok:
        assert not dest.exists()
        return
    summary = json.loads(result.stdout)
    assert summary["platform_writes"] == summary["sbs_writes"] == 0
    assert not summary["run"] and not summary["runtime_verified"]
    return summary


HEADER = "direction,module,scope,source_symbol,native_path,type\n"


@pytest.fixture
def boundary(tmp_path, stage2):
    root = tmp_path
    source = ("int In, Out, Feed, ix; struct Sample { int value; } samples[2];\n"
              "void tick(void) { samples[ ix ].value = Feed; In = samples[ ix ].value; Out = In; }\n")
    _, reply = start(root, lambda **kw: stage2(source=source, **kw), export=False, bench=False)
    transcript(root / "surface", reply, "original")
    port, proof = root / "engineering/ports.csv", root / "proof.json"
    port.write_text(HEADER + "output,app,main,In,demo.In,int\n" +
                    "".join(f"output,app,main,X{i},demo.X{i},int\n" for i in range(200)) +
                    "output,app,main,Out,demo.Out,int\ninput,rig,main,Feed,demo.Feed,int\n", encoding="utf8")
    m = read(root / "matrix/matrix.json")
    save(proof, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m["model"],
                 "matrix_sha256": m["integrity_sha256"], "sha256": hash_file(port)})
    scope = base(root) + ["--registry", port, "--registry-manifest", proof]
    save(root / "windows.json", {"candidate_refs": [{"path": "example.c", "sha256": hash_file(root / "src/example.c"),
                                                     "line_start": 1, "line_end": 2}]})
    request = root / "shared"
    args = ["project", *scope[:4], *scope[6:], "--windows", root / "windows.json"]
    context(args, request)
    response = {"packet_id": read(request / "packet.json")["packet_id"], "facts": [
        {"section": "module_map", "symbol": "tick", "summary_ja": "Assignment.", "code_refs": [1]}],
        "gaps": ["Missing timing."]}
    context([*args, "--request", request, *transcript(request, response, "shared")], root / "project")
    scope += ["--project-context", root / "project/project.json", "--design", root / "design/packet.json",
              "--surface", root / "surface", "--surface-reply", root / "surface/reply.json",
              "--surface-receipt", root / "surface/wire.json"]
    first, second = root / "first", root / "second"
    trace(scope, first)
    assert [p["direct_match"] for p in read(first / "packet.json")["targets"]] == [
        "DIRECTION_MISMATCH", "TYPED_CANDIDATE"]
    respond(first, "REQUEST", {"kind": "ports", "text": "demo.Out"}, gaps=["Missing producer."])
    trace(scope, second, first)
    result = {"packet_id": read(second / "packet.json")["packet_id"], "status": "TRACE", "paths": [
        {"id": 1, "origin": "INTERNAL", "chain": [["F1", 2, "In"]], "endpoint": None,
         "finding_ja": "Proxy.", "gap_ja": "No producer."},
        {"id": 2, "origin": "OBSERVATION", "chain": [["F1", 2, "Out"]], "endpoint": "Out",
         "finding_ja": "Output.", "gap_ja": "No runtime."}]}
    return scope, second, result


def test_trace_reopens_full_table_and_preserves_original_lines(tmp_path, boundary):
    scope, second, result = boundary
    root, done = tmp_path, tmp_path / "done"
    transcript(second, result, "finish")
    summary = trace(scope, done, second)
    assert summary["status"] == "NEEDS_BOUNDARY_EVIDENCE" and summary["rounds"] == 2
    report = read(done / "trace.json")
    a, b = report["paths"]
    assert a["direct_export"]["source"]["line"] == 2 and a["endpoint_export"] is None
    assert b["endpoint_export"]["source"]["line"] == 203
    assert b["source_chain"][0]["path"] == "example.c"
    replay = ["replay", *scope, "--report", done / "trace.json"]
    assert json.loads(cli("boundary_trace", *replay).stdout) == summary
    mf = done / "interface-manifest.json"
    assert read(mf) == report["interface_manifest"]
    engineering = root / "engineering"
    flow("surface", "--design", root / "design/packet.json", "--interface-root", engineering,
         "--interface-manifest", mf, "--out", root / "new")
    rec, = read(root / "new/packet.json")["target_exports"]
    assert rec["source"] == b["endpoint_export"]["source"]
    design = read(root / "design/packet.json")
    proof = interface_records(engineering, mf, design, "demo")
    assert static_directions({"interface_evidence": proof}) == {"demo.Out": {"observation"}}
    with pytest.raises(ValueError):
        interface_records(engineering, mf, design, "demo", complete_registry=True)
    report["paths"][1]["runtime_verified"] = True
    save(done / "trace.json", report)
    cli("boundary_trace", *replay, ok=False)
    (engineering / "ports.csv").write_text(HEADER)
    trace(scope, root / "stale", second, ok=False)
    with pytest.raises(ValueError):
        interface_records(engineering, mf, design, "demo")


def test_upstream_input_and_symbolic_index_do_not_promote_the_proxy(tmp_path, boundary):
    scope, second, result = boundary
    result["paths"][0].update(origin="EXTERNAL", endpoint="Feed",
        chain=[["F1", 2, token] for token in ("Feed", "samples[ ix ].value", "In")])
    result["paths"][1].update(origin="UNKNOWN", endpoint=None, chain=[])
    transcript(second, result, "upstream")
    out = tmp_path / "bound"
    assert trace(scope, out, second)["status"] == "NEEDS_BOUNDARY_EVIDENCE"
    report = read(out / "trace.json")
    path = report["paths"][0]
    assert path["direct_match"] == "DIRECTION_MISMATCH"
    assert path["endpoint_export"]["fields"]["source_symbol"] == "Feed"
    assert path["source_chain"][1]["symbol"] == "samples[ ix ].value"
    assert not path["runtime_verified"]
    assert report["interface_manifest"]["files"][0]["typed_lines"] == [204]


def test_trace_rejects_unseen_lines_direction_errors_and_reuse(tmp_path, boundary):
    scope, second, result = boundary
    for change in ({"id": 2}, {"id": True}, {"endpoint": "In"}, {"chain": [["R", 2, "In"]]},
                   {"chain": [["F1", 1, "In"]]}, {"chain": [["F1", 2, "I"]]}, {"origin": "OBSERVATION"},
                   {"gap_ja": ""}, {"chain": []}, {"endpoint": "Out"}):
        bad = deepcopy(result)
        bad["paths"][0].update(change)
        transcript(second, bad, "finish")
        trace(scope, tmp_path / "bad", second, ok=False)
    for rid in ("fixture-walk", "original", "shared"):
        transcript(second, result, rid)
        trace(scope, tmp_path / "bad", second, ok=False)
    respond(second, "REQUEST", {"kind": "ports", "text": "demo.Out"}, rid="repeated")
    assert trace(scope, tmp_path / "stop", second)["stop_reason"] == "NO_NEW_EVIDENCE"


def test_registry_disambiguates_before_selection(tmp_path):
    port = tmp_path / "ports.csv"
    data = HEADER + ("modified,rig,a,Hook,demo.H,int\ninput,rig,a,In,demo.I,int\n"
                     "input,rig,b,In,demo.I2,int\noutput,rig,b,Alias,demo.I,int\n")
    port.write_text(data)
    registry = Registry(port, data, hash_file(port))
    assert [registry.match(s, "stimulus")[0] for s in ("Hook", "In", "Alias", "Absent")] == [
        "MODIFY_VISIBLE_ONLY", "AMBIGUOUS", "AMBIGUOUS", "NOT_REGISTERED"]
    manifest = tmp_path / "manifest.json"
    for lines in ([2], [2, 2], [3], [5], [1], [True]):
        save(manifest, {"schema": "sils-workflow.native-interface-evidence/1", "project_id": "demo",
                        "design_packet_id": "p", "files": [{"kind": "interface", "path": port.name,
                            "sha256": hash_file(port), "typed_lines": lines}]})
        args = (tmp_path, manifest, {"packet_id": "p"}, "demo")
        if lines == [2]:
            rows = interface_records(*args)
            assert exports(rows)[0]["fields"]["direction"] == "modified"
            assert static_directions({"interface_evidence": rows}) == {"demo.H": set()}
        else:
            with pytest.raises(ValueError):
                interface_records(*args)


def test_one_local_citation_repair_locks_other_paths(tmp_path, boundary):
    scope, second, result = boundary
    broken = deepcopy(result)
    broken["paths"][1]["chain"].append(["F1", 2, "demo.Out"])
    transcript(second, broken, "unsupported")
    trace(scope, tmp_path / "unknown", second, ok=False)
    # The lookup exposes the declaration. The function is only present on line two.
    respond(second, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 2}, rid="decl")
    third = tmp_path / "third"
    trace(scope, third, second)
    broken["packet_id"] = read(third / "packet.json")["packet_id"]
    broken["paths"][1]["chain"][-1] = ["F1", 1, "tick"]
    transcript(third, broken, "first-trace")
    repair = tmp_path / "repair"
    assert trace(scope, repair, third)["status"] == "NEEDS_WALK_RESPONSE"
    packet = read(repair / "packet.json")
    assert [t["id"] for t in packet["targets"]] == [2]
    result["packet_id"] = packet["packet_id"]
    transcript(repair, result, "replacing-all")
    trace(scope, tmp_path / "bad", repair, ok=False)
    transcript(repair, dict(result, paths=broken["paths"][1:]), "still-wrong")
    trace(scope, tmp_path / "bad", repair, ok=False)
    transcript(repair, dict(result, paths=result["paths"][1:]), "fixed")
    done = tmp_path / "done"
    assert trace(scope, done, repair)["paths"] == 2
    report = read(done / "trace.json")
    assert report["history"][-2]["reply"] == broken
    cli("boundary_trace", "replay", *scope, "--report", done / "trace.json")


def test_boundary_walk_seeds_deployed_sbs_allows_six_rounds_and_prioritizes_modified(tmp_path, stage2):
    root = tmp_path
    many_outs = "\n".join(f"int Out{i} = 0;" for i in range(60))
    source = (
        f"{many_outs}\n"
        "int Out = 0;\n"
        "int SILS_Hook = 0;\n"
        "int orig_read(void) { return 0; }\n"
        "int sils_stub(void) { return SILS_Hook; }\n"
        "void Tick(void) {\n"
        "    int v = orig_read();\n"
        f"    Out = v + {' + '.join(f'Out{i}' for i in range(60))};\n"
        "}\n"
    )
    checked, _ = stage2(
        input_text="外部入力を印加。",
        output_text="demo.Out が 1 以上であること。",
        source=source,
        caps=False,
    )
    sbs = root / "rig.sbs"
    sbs.write_text(
        "modify(demo.SILS_Hook)\n"
        "output(demo.Out)\n"
        "task_periodic(Tick, 0.005)\n"
        "replace(orig_read, sils_stub)\n",
        encoding="utf-8",
    )
    src = root / "src"
    cli("matrix", "init", "--objectives", checked, "--code-root", src, "--model-file", root / "example.sil",
        "--model-file", sbs, "--project-id", "demo", "--model-id", "test", "--model-version", "r1",
        "--code-revision", "one", "--out", root / "new")
    cli("matrix", "build", "--objectives", checked, "--evidence", root / "new/evidence.json",
        "--code-root", src, "--model-file", root / "example.sil", "--model-file", sbs, "--out", root / "matrix-sbs")
    matrix = root / "matrix-sbs/matrix.json"
    m = read(matrix)
    port = root / "engineering/ports.csv"
    port.parent.mkdir(exist_ok=True)
    port.write_text(
        HEADER
        + "".join(f"output,app,main,Out{i},demo.Out{i},int32\n" for i in range(60))
        + "output,app,main,Out,demo.Out,int32\n"
        + "modified,rig,main,SILS_Hook,demo.SILS_Hook,int32\n",
        encoding="utf-8",
    )
    proof = root / "proof.json"
    save(proof, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m["model"],
                 "matrix_sha256": m["integrity_sha256"], "sha256": hash_file(port)})

    # Build a minimal project context & surface packet pointing to Out/orig_read
    cli("evidence_walk", "start", "--objectives", checked, "--matrix", matrix, "--objective", "a",
        "--code-root", src, "--evidence", root / "new/evidence.json", "--out", root / "ew1")
    respond(root / "ew1", "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 75}, rid="ew-req")
    cli("evidence_walk", "next", "--objectives", checked, "--matrix", matrix, "--objective", "a",
        "--code-root", src, "--evidence", root / "new/evidence.json", "--previous", root / "ew1",
        "--reply", root / "ew1/reply.json", "--receipt", root / "ew1/wire.json", "--out", root / "ew2")
    respond(root / "ew2", "FINISH", {"file": "F1", "line": 65, "start": 65, "end": 68, "quote": "void Tick(void) {"}, rid="ew-fin")
    cli("evidence_walk", "next", "--objectives", checked, "--matrix", matrix, "--objective", "a",
        "--code-root", src, "--evidence", root / "new/evidence.json", "--previous", root / "ew2",
        "--reply", root / "ew2/reply.json", "--receipt", root / "ew2/wire.json", "--out", root / "ew-done")
    scope = ["--objectives", checked, "--matrix", matrix, "--objective", "a", "--code-root", src,
             "--evidence", root / "new/evidence.json", "--registry", port, "--registry-manifest", proof,
             "--deployed-sbs", sbs]
    save(root / "windows.json", {"candidate_refs": [{"path": "example.c", "sha256": hash_file(src / "example.c"),
                                                     "line_start": 65, "line_end": 68}]})
    req_dir = root / "shared"
    proj_args = ["project", *scope[:4], *scope[6:], "--windows", root / "windows.json"]
    context(proj_args, req_dir)
    context([*proj_args, "--request", req_dir, *transcript(req_dir, {
        "packet_id": read(req_dir / "packet.json")["packet_id"],
        "facts": [{"section": "module_map", "symbol": "Tick", "summary_ja": "Calls orig_read.", "code_refs": [1]}],
        "gaps": [],
    }, "proj-1")], root / "project")
    cli("local_procedure", "pack", "--objectives", checked, "--matrix", matrix, "--evidence", root / "new/evidence.json",
        "--code-root", src, "--objective", "a", "--walk", root / "ew-done/walk.json", "--out", root / "design")
    flow("surface", "--design", root / "design/packet.json", "--out", root / "surf")
    spkt = read(root / "surf/packet.json")
    transcript(root / "surf", {
        "packet_id": spkt["packet_id"],
        "scope": "APPLICATION",
        "gaps": [],
        "inputs": [{"claim": 1, "kind": "SOFTWARE", "point": "orig_read", "level": "INTERNAL_PROXY", "code_refs": [1], "value": None, "unit": None}],
        "observations": [{"claim": 2, "point": "Out", "code_refs": [1], "timing": {"kind": "UNSPECIFIED", "claim": None, "fragment": None, "anchor": None}}],
        "binding_needs": [
            {"role": "stimulus", "index": 1, "symbol": "orig_read", "code_refs": [1], "record": None, "form": None},
            {"role": "observation", "index": 1, "symbol": "Out", "code_refs": [1], "record": None, "form": None},
        ],
    }, "surf-1")

    bt_scope = [*scope, "--project-context", root / "project/project.json", "--design", root / "design/packet.json",
                "--surface", root / "surf", "--surface-reply", root / "surf/reply.json", "--surface-receipt", root / "surf/wire.json"]
    cur = root / "r1"
    trace(bt_scope, cur)
    p1 = read(cur / "packet.json")
    assert p1["max_rounds"] == 6
    assert p1["deployment_summary"]["replace"] == 1 and p1["deployment_summary"]["task_periodic"] == 1
    d_excerpt_text = "\n".join(line for _, line in p1["excerpts"].get("D", []))
    assert "replace(orig_read, sils_stub)" in d_excerpt_text
    assert "task_periodic(Tick, 0.005)" in d_excerpt_text

    # Perform 5 REQUEST rounds (following sils_stub -> SILS_Hook), then TRACE on round 6
    queries = [
        {"kind": "symbol", "text": "sils_stub"},
        {"kind": "symbol", "text": "SILS_Hook"},
        {"kind": "lines", "file": "F1", "start": 1, "end": 60},
        {"kind": "ports", "text": "demo.SILS_Hook"},
        {"kind": "ports", "text": "demo.Out"},
    ]
    for i, q in enumerate(queries, 1):
        respond(cur, "REQUEST", q, rid=f"bt-req-{i}")
        nxt = root / f"r{i + 1}"
        trace(bt_scope, nxt, cur)
        cur = nxt

    p6 = read(cur / "packet.json")
    assert p6["round"] == 6
    # Despite >60 output rows in F1, modified SILS_Hook is prioritized inside typed_candidates
    assert any(c["source_symbol"] == "SILS_Hook" for c in p6["typed_candidates"])
    transcript(cur, {
        "packet_id": p6["packet_id"],
        "status": "TRACE",
        "paths": [
            {"id": 1, "origin": "SOFTWARE_HOOK",
             "chain": [["F1", 66, "orig_read"], ["F1", 64, "sils_stub"], ["F1", 64, "SILS_Hook"]],
             "endpoint": "SILS_Hook",
             "finding_ja": "Tick calls orig_read replaced by sils_stub reading SILS_Hook.", "gap_ja": "Need access and probe proof."},
            {"id": 2, "origin": "OBSERVATION", "chain": [["F1", 67, "Out"]], "endpoint": "Out",
             "finding_ja": "Tick writes Out.", "gap_ja": "Need probe proof."},
        ],
    }, "bt-final")
    done = root / "bt-done"
    summary = trace(bt_scope, done, cur)
    assert summary["status"] == "NEEDS_BOUNDARY_EVIDENCE" and summary["rounds"] == 6
    rep = read(done / "trace.json")
    assert rep["paths"][0]["endpoint_export"]["fields"]["source_symbol"] == "SILS_Hook"
    cli("boundary_trace", "replay", *bt_scope, "--report", done / "trace.json")
