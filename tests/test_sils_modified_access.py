"""Synthetic offline receipts for auditing modified Silver ports against source and run records."""

import json
from copy import deepcopy

import pytest

from sils_workflow import evidence_walk as ew
from sils_workflow import modified_access as ma
from sils_workflow.evidence import digest, hash_file
from test_sils_boundary_trace import HEADER, trace
from test_sils_evidence_walk import base, respond
from test_sils_flow import start, transcript
from test_sils_project_context import context
from test_sils_workflow_procedures import cli, read, save, stage2


DEPLOYED = """// Deployed Silver schedule with real-style directives
sub_module(sub.dll)
modify(demo.In, sub::In)
modify(demo.Aux)
modify(demo.Unused)
task_periodic(sub::Tick, 0.005, priority=10, coreNumber=0, delay=0)
replace(Tick, TickImpl)
sub_module_connection(demo.In, sub::In, task="Tick")
run_in_modify(a=1, b=2, c=3)
"""

SOURCE = """extern int In;
typedef int Aux;
/* In = 99; */
int In = 0;
int Aux = 0;
int Unused = 0;
int Out = 0;
int Feed = 0;
void helper(void) {
    const char *label = "In";
    int In2 = 0;
    In = Feed;
    Unused = 1;
}
void TickImpl(void) {
    int level = In;
    Out = level > 1 ? 8 : 0;
}
"""


def audit_cli(scope, dest, previous=None, ok=True):
    cmd = (["next", "--previous", previous, "--reply", previous / "reply.json", "--receipt", previous / "wire.json"]
           if previous else ["start"])
    result = cli("modified_access", *cmd, *scope, "--out", dest, ok=ok)
    assert b"demo." not in result.stdout + result.stderr
    if not ok:
        assert not dest.exists()
        return None
    summary = json.loads(result.stdout)
    assert summary["platform_writes"] == summary["sbs_writes"] == 0
    assert not summary["run"]
    assert not summary["runtime_write_proved"]
    assert not summary["runtime_consumption_proved"]
    assert not summary["runtime_verified"]
    return summary


def run_snapshot(path, *, total=0, tasks=(), truncated=False, success=True, models=None):
    data = {"tasks": list(tasks), "total": total, "returned": len(tasks), "truncated": truncated}
    if models is not None:
        data["models"] = models
    save(path, {"success": success, "data": data})
    return path


@pytest.fixture
def modified_fixture(tmp_path, stage2):
    root = tmp_path
    _, reply = start(root, lambda **kw: stage2(source=SOURCE, deployment=DEPLOYED, **kw), export=False, bench=False)
    transcript(root / "surface", reply, "original")
    port = root / "engineering/ports.csv"
    proof = root / "proof.json"
    port.write_text(
        HEADER
        + "modified,example.sil,global,In,demo.In,uint8\n"
        + "modified,example.sil,global,Aux,demo.Aux,uint16\n"
        + "M,example.sil,global,Unused,demo.Unused,uint8\n"
        + "output,example.sil,global,Out,demo.Out,int32\n"
        + "input,sub.dll,global,Feed,demo.Feed,uint8\n",
        encoding="utf-8",
    )
    m = read(root / "matrix/matrix.json")
    save(proof, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m["model"],
                 "matrix_sha256": m["integrity_sha256"], "sha256": hash_file(port)})

    scope = base(root) + [
        "--registry", port, "--registry-manifest", proof, "--deployed-sbs", root / "rig.sbs"
    ]
    save(root / "windows.json", {"candidate_refs": [
        {"path": "example.c", "sha256": hash_file(root / "src/example.c"), "line_start": 12, "line_end": 18}
    ]})
    request = root / "shared"
    proj_args = ["project", *scope[:4], *scope[6:], "--windows", root / "windows.json"]
    context(proj_args, request)
    proj_reply = {
        "packet_id": read(request / "packet.json")["packet_id"],
        "facts": [{"section": "module_map", "symbol": "TickImpl", "summary_ja": "Reads In.", "code_refs": [1]}],
        "gaps": ["Missing schedule proof."],
    }
    context([*proj_args, "--request", request, *transcript(request, proj_reply, "shared")], root / "project")

    trace_scope = scope + [
        "--project-context", root / "project/project.json",
        "--design", root / "design/packet.json",
        "--surface", root / "surface",
        "--surface-reply", root / "surface/reply.json",
        "--surface-receipt", root / "surface/wire.json",
    ]
    t1, t2 = root / "t1", root / "t2"
    trace(trace_scope, t1)
    respond(t1, "REQUEST", {"kind": "ports", "text": "demo.In"}, {"kind": "lines", "file": "F1", "start": 1, "end": 18})
    trace(trace_scope, t2, t1)
    trace_reply = {
        "packet_id": read(t2 / "packet.json")["packet_id"],
        "status": "TRACE",
        "paths": [
            {"id": 1, "origin": "INTERNAL", "chain": [["F1", 16, "In"]], "endpoint": "In",
             "finding_ja": "Reads In.", "gap_ja": "Need runtime proof."},
            {"id": 2, "origin": "OBSERVATION", "chain": [["F1", 17, "Out"]], "endpoint": "Out",
             "finding_ja": "Writes Out.", "gap_ja": "Need runtime proof."},
        ],
    }
    transcript(t2, trace_reply, "trace-finish")
    trace_done = root / "trace-done"
    trace(trace_scope, trace_done, t2)
    return root, trace_scope, trace_done


def test_modified_access_walk_replay_and_explicit_port_lines(tmp_path, modified_fixture):
    root, trace_scope, trace_done = modified_fixture
    tasks_file = run_snapshot(root / "tasks-empty.json", total=0, tasks=(), truncated=False)
    mod_scope = trace_scope + ["--boundary-trace", trace_done / "trace.json", "--run-records", tasks_file]

    r1 = root / "m1"
    s1 = audit_cli(mod_scope, r1)
    assert s1["status"] == ew.PENDING and s1["ports"] == 3 and s1["run_records_state"] == "NO_PLATFORM_RUNS"
    p1 = read(r1 / "packet.json")
    assert p1["deployment_summary"]["has_run_in_modify"] is True
    assert p1["deployment_summary"]["task_periodic"] == 1
    assert p1["deployment_summary"]["sub_module_connection"] == 1
    assert [p["line"] for p in p1["ports"]] == [2, 3, 4]
    assert p1["ports"][0]["sbs_directives"] == [
        {"line": 3, "kind": "modify"}, {"line": 8, "kind": "sub_module_connection"}
    ]
    assert p1["ports"][0]["sbs_registration_count"] == 1
    assert p1["ports"][0]["source_hit_count"] == 6 and p1["ports"][0]["source_file_count"] == 1
    assert "tasks-empty" not in (r1 / "prompt.txt").read_text("utf-8")

    respond(r1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 18},
            {"kind": "symbol", "text": "Unused"}, rid="mod-q1", gaps=["Check Unused read."])
    r2 = root / "m2"
    audit_cli(mod_scope, r2, r1)
    p2 = read(r2 / "packet.json")
    assert p2["results"][1]["matches"] == [["F1", 6], ["F1", 13], ["D", 5]]

    access = {
        "packet_id": p2["packet_id"],
        "status": "ACCESS",
        "ports": [
            {"line": 2, "writes": [["F1", 4], ["F1", 12]], "reads": [["F1", 16]], "relation": "CANDIDATE",
             "finding_ja": "TickImplがInを読み出しOutへ反映。", "gap_ja": "実行時の書込有効性は未証明。"},
            {"line": 3, "writes": [["F1", 5]], "reads": [], "relation": "UNRESOLVED",
             "finding_ja": "初期化のみ確認。", "gap_ja": "読出し箇所と実行実績なし。"},
            {"line": 4, "writes": [["F1", 6], ["F1", 13]], "reads": [], "relation": "UNRELATED",
             "finding_ja": "helper内で書込のみ。", "gap_ja": "評価分岐での読出しなし。"},
        ],
    }
    transcript(r2, access, "mod-finish")
    done = root / "m-done"
    s2 = audit_cli(mod_scope, done, r2)
    assert s2["status"] == "NEEDS_RUNTIME_EVIDENCE"
    assert s2["relations"] == {"CANDIDATE": 1, "UNRESOLVED": 1, "UNRELATED": 1}
    assert s2["ports_with_reads"] == 1 and s2["ports_with_writes"] == 3

    report = read(done / "modified-access.json")
    assert report["schema"] == ma.REPORT
    assert report["ports"][0]["source_read_cited"] is True
    assert report["ports"][0]["source_write_cited"] is True
    assert report["run_records"]["state"] == "NO_PLATFORM_RUNS"
    replay = cli("modified_access", "replay", *mod_scope, "--report", done / "modified-access.json")
    assert json.loads(replay.stdout) == s2

    # Explicit --port-line without --boundary-trace; all UNRELATED/UNRESOLVED -> NEEDS_BOUNDARY_EVIDENCE
    explicit_scope = trace_scope + ["--port-line", "3", "--port-line", "4"]
    e1 = root / "e1"
    audit_cli(explicit_scope, e1)
    respond(e1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 18}, rid="exp-q1")
    e2 = root / "e2"
    audit_cli(explicit_scope, e2, e1)
    transcript(e2, {
        "packet_id": read(e2 / "packet.json")["packet_id"],
        "status": "ACCESS",
        "ports": [
            {"line": 3, "writes": [["F1", 5]], "reads": [], "relation": "UNRESOLVED",
             "finding_ja": "初期化のみ。", "gap_ja": "読出し未確認。"},
            {"line": 4, "writes": [["F1", 6]], "reads": [], "relation": "UNRELATED",
             "finding_ja": "無関係。", "gap_ja": "実行実績なし。"},
        ],
    }, "exp-finish")
    edone = root / "e-done"
    es = audit_cli(explicit_scope, edone, e2)
    assert es["status"] == "NEEDS_BOUNDARY_EVIDENCE" and es["run_records_state"] == "RUN_RECORDS_NOT_SUPPLIED"

    # Tampering with report or run_records fails replay
    for field in ("runtime_verified", "runtime_consumption_proved", "runtime_write_proved"):
        bad = deepcopy(report)
        bad[field] = True
        save(done / "modified-access.json", bad)
        cli("modified_access", "replay", *mod_scope, "--report", done / "modified-access.json", ok=False)
    save(done / "modified-access.json", report)
    run_snapshot(tasks_file, total=1, tasks=[{"status": "passed", "result": "PASS"}], truncated=False)
    cli("modified_access", "replay", *mod_scope, "--report", done / "modified-access.json", ok=False)


def test_modified_access_rejects_bad_citations_and_repairs_single_port(tmp_path, modified_fixture):
    root, trace_scope, trace_done = modified_fixture
    mod_scope = trace_scope + ["--boundary-trace", trace_done / "trace.json"]
    r1 = root / "r1"
    audit_cli(mod_scope, r1)

    # ACCESS before any REQUEST fails
    transcript(r1, {
        "packet_id": read(r1 / "packet.json")["packet_id"],
        "status": "ACCESS",
        "ports": [{"line": n, "writes": [], "reads": [], "relation": "UNRESOLVED",
                   "finding_ja": "x", "gap_ja": "y"} for n in (2, 3, 4)],
    }, "early-access")
    audit_cli(mod_scope, root / "bad-early", r1, ok=False)

    # Missing --deployed-sbs fails
    no_sbs = [x for x in mod_scope if x != "--deployed-sbs" and x != str(root / "rig.sbs")]
    audit_cli(no_sbs, root / "bad-nosbs", ok=False)

    # Non-modified --port-line (Out on line 5 is output) fails
    audit_cli(trace_scope + ["--port-line", "5"], root / "bad-nonmod", ok=False)

    # Reused response IDs fail
    for rid in ("shared", "trace-finish", "original"):
        respond(r1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 18}, rid=rid)
        audit_cli(mod_scope, root / f"bad-{rid}", r1, ok=False)

    # First fetch line 1 (which was not in code_refs 2..18), so r2 has all lines 1..18
    respond(r1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 18}, rid="q1")
    r2 = root / "r2"
    audit_cli(mod_scope, r2, r1)
    # Repeated lookup without new evidence stops with NO_NEW_EVIDENCE
    respond(r2, "REQUEST", {"kind": "lines", "file": "F1", "start": 12, "end": 18}, rid="q1-repeat")
    stop_dir = root / "r-nonew"
    assert audit_cli(mod_scope, stop_dir, r2)["stop_reason"] == "NO_NEW_EVIDENCE"

    base_access = {
        "packet_id": read(r2 / "packet.json")["packet_id"],
        "status": "ACCESS",
        "ports": [
            {"line": 2, "writes": [["F1", 12]], "reads": [["F1", 16]], "relation": "CANDIDATE",
             "finding_ja": "読出あり。", "gap_ja": "未証明。"},
            {"line": 3, "writes": [["F1", 5]], "reads": [], "relation": "UNRESOLVED",
             "finding_ja": "初期化。", "gap_ja": "未証明。"},
            {"line": 4, "writes": [["F1", 13]], "reads": [], "relation": "UNRELATED",
             "finding_ja": "書込のみ。", "gap_ja": "未証明。"},
        ],
    }

    # Immediate structural rejections (D/R citations, CANDIDATE with empty reads, missing/duplicate CSV line)
    bad_cases = [
        {"ports": [{**base_access["ports"][0], "reads": [["D", 3]]}, *base_access["ports"][1:]]},
        {"ports": [{**base_access["ports"][0], "reads": [["R", 2]]}, *base_access["ports"][1:]]},
        {"ports": [{**base_access["ports"][0], "reads": [["F1", 99]]}, *base_access["ports"][1:]]},
        {"ports": [{**base_access["ports"][0], "reads": []}, *base_access["ports"][1:]]},
        {"ports": base_access["ports"][:2]},
        {"ports": [base_access["ports"][0], base_access["ports"][0], base_access["ports"][1]]},
    ]
    for i, patch in enumerate(bad_cases):
        transcript(r2, {**base_access, **patch}, f"bad-struct-{i}")
        audit_cli(mod_scope, root / f"bad-struct-{i}", r2, ok=False)

    # Multiple ports with inaccurate F citations cannot trigger single-port repair
    multi_bad = deepcopy(base_access)
    multi_bad["ports"][0]["writes"] = [["F1", 1]]  # extern
    multi_bad["ports"][1]["writes"] = [["F1", 2]]  # typedef
    transcript(r2, multi_bad, "multi-bad")
    audit_cli(mod_scope, root / "bad-multi", r2, ok=False)

    # Single inaccurate F citations trigger MODIFIED_ACCESS_REPAIR: comment(3), string(10), substring In2(11), extern(1), typedef(2)
    for bad_line, tag in [(3, "comment"), (10, "string"), (11, "substr"), (1, "extern")]:
        one_bad = deepcopy(base_access)
        one_bad["ports"][0]["writes"] = [["F1", bad_line]]
        transcript(r2, one_bad, f"trigger-{tag}")
        rep_dir = root / f"repair-{tag}"
        res = audit_cli(mod_scope, rep_dir, r2)
        assert res["status"] == ew.PENDING
        rep_pkt = read(rep_dir / "packet.json")
        assert rep_pkt["schema"] == ma.MODIFIED_ACCESS_REPAIR
        assert [p["line"] for p in rep_pkt["ports"]] == [2]

    # Finish repair flow cleanly; reject REQUEST, locked-port edit, or second inaccurate citation during repair
    rep = root / "repair-comment"
    rep_pkt_id = read(rep / "packet.json")["packet_id"]

    respond(rep, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 5}, rid="rep-req")
    audit_cli(mod_scope, root / "rep-bad-req", rep, ok=False)

    transcript(rep, {"packet_id": rep_pkt_id, "status": "ACCESS", "ports": base_access["ports"]}, "rep-all")
    audit_cli(mod_scope, root / "rep-bad-all", rep, ok=False)

    still_bad = {
        "packet_id": rep_pkt_id,
        "status": "ACCESS",
        "ports": [{**base_access["ports"][0], "writes": [["F1", 2]]}],  # typedef line for Aux
    }
    transcript(rep, still_bad, "rep-still-bad")
    audit_cli(mod_scope, root / "rep-bad-cite", rep, ok=False)

    fixed = {
        "packet_id": rep_pkt_id,
        "status": "ACCESS",
        "ports": [{**base_access["ports"][0], "writes": [["F1", 12]]}],
    }
    transcript(rep, fixed, "rep-fixed")
    rep_done = root / "rep-done"
    final_res = audit_cli(mod_scope, rep_done, rep)
    assert final_res["status"] == "NEEDS_RUNTIME_EVIDENCE" and final_res["rounds"] == 3
    replayed = cli("modified_access", "replay", *mod_scope, "--report", rep_done / "modified-access.json")
    assert json.loads(replayed.stdout) == final_res


def test_run_records_validation_states(tmp_path):
    root = tmp_path

    # Run records verification states
    trunc = run_snapshot(root / "trunc.json", total=5, tasks=[{"status": "passed", "result": "PASS"}], truncated=True)
    assert ma.verify_run_records(trunc)["state"] == "RUN_LIST_TRUNCATED"

    passed = run_snapshot(
        root / "passed.json",
        total=1,
        tasks=[{"status": "passed", "result": "PASS"}],
        truncated=False,
        models=[{"id": 16, "name": "host", "version": "", "exists": True, "is_current": True, "path": "/secret/path"}],
    )
    rr = ma.verify_run_records(passed)
    assert rr["state"] == "PLATFORM_RUNS_NEED_ATTEMPT_PROOF"
    assert rr["completed_passed"] == 1
    assert rr["current_model"] == {"id": 16, "name": "host", "version": "", "exists": True}
    assert "path" not in rr["current_model"]
    assert rr["runtime_write_proved"] is False and rr["runtime_consumption_proved"] is False

    bad_fail = run_snapshot(root / "fail.json", total=0, tasks=(), truncated=False, success=False)
    with pytest.raises(ValueError):
        ma.verify_run_records(bad_fail)

    bad_flag = run_snapshot(root / "flag.json", total=2, tasks=(), truncated=False)
    with pytest.raises(ValueError):
        ma.verify_run_records(bad_flag)


def test_modified_access_context_limit_rollover_keeps_earlier_citations(tmp_path, stage2):
    root = tmp_path
    _, reply = start(root, lambda **kw: stage2(source=SOURCE, deployment=DEPLOYED, **kw), export=False, bench=False)
    transcript(root / "surface", reply, "original")
    pad = "/* " + ("p" * 780) + " */\n"
    (root / "src/helper.c").write_text(
        (pad * 2) + "int early_reader(void) { return In; }\n" + (pad * 75), encoding="utf-8"
    )
    # Re-pin evidence and matrix for the added source file
    cli("matrix", "init", "--objectives", root / "checked.json", "--project-id", "demo",
        "--code-root", root / "src", "--code-revision", "rev2", "--model-id", "model",
        "--model-version", "r1", "--model-file", root / "example.sil", "--model-file", root / "rig.sbs",
        "--out", root / "init2")
    e2 = read(root / "init2/evidence.json")
    b0 = e2["bindings"][0]
    b0["reviewed"] = True
    b0["trace_key"] = "demo-1"
    b0["code_refs"] = [{"path": "example.c", "symbol": "Out", "line_start": 2,
                         "line_end": len(SOURCE.splitlines()), "sha256": e2["source_files"]["example.c"]}]
    save(root / "e2.json", e2)
    c2 = read(root / "init2/capabilities.template.json")
    c2["scope_complete"] = True
    save(root / "c2.json", c2)
    cli("matrix", "build", "--objectives", root / "checked.json", "--evidence", root / "e2.json",
        "--capabilities", root / "c2.json", "--code-root", root / "src", "--model-file", root / "example.sil",
        "--model-file", root / "rig.sbs", "--out", root / "matrix2")
    m2 = read(root / "matrix2/matrix.json")
    # Repack design and surface for rev2
    cli("local_procedure", "pack", "--objectives", root / "checked.json", "--matrix", root / "matrix2/matrix.json",
        "--code-root", root / "src", "--objective", "a", "--out", root / "design2")
    cli("flow", "surface", "--design", root / "design2/packet.json", "--out", root / "surface2")
    s2_pkt = read(root / "surface2/packet.json")
    s2_reply = deepcopy(reply)
    s2_reply["packet_id"] = s2_pkt["packet_id"]
    transcript(root / "surface2", s2_reply, "surface-rev2")

    port = root / "engineering/ports.csv"
    proof = root / "proof2.json"
    port.write_text(HEADER + "modified,example.sil,global,In,demo.In,uint8\n", encoding="utf-8")
    save(proof, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m2["model"],
                 "matrix_sha256": m2["integrity_sha256"], "sha256": hash_file(port)})
    save(root / "win2.json", {"candidate_refs": [
        {"path": "example.c", "sha256": hash_file(root / "src/example.c"), "line_start": 12, "line_end": 18}
    ]})
    proj_args = ["project", "--objectives", root / "checked.json", "--matrix", root / "matrix2/matrix.json",
                 "--code-root", root / "src", "--evidence", root / "e2.json",
                 "--registry", port, "--registry-manifest", proof, "--deployed-sbs", root / "rig.sbs",
                 "--windows", root / "win2.json"]
    req = root / "proj-req"
    context(proj_args, req)
    context([*proj_args, "--request", req, *transcript(req, {
        "packet_id": read(req / "packet.json")["packet_id"],
        "facts": [{"section": "module_map", "symbol": "TickImpl", "summary_ja": "Reads In.", "code_refs": [1]}],
        "gaps": [],
    }, "proj-rev2")], root / "proj2")

    scope = [
        "--objectives", root / "checked.json", "--matrix", root / "matrix2/matrix.json",
        "--objective", "a", "--code-root", root / "src", "--evidence", root / "e2.json",
        "--registry", port, "--registry-manifest", proof, "--deployed-sbs", root / "rig.sbs",
        "--project-context", root / "proj2/project.json", "--design", root / "design2/packet.json",
        "--surface", root / "surface2", "--surface-reply", root / "surface2/reply.json",
        "--surface-receipt", root / "surface2/wire.json", "--port-line", "2",
    ]
    a1, a2, a3, done = root / "a1", root / "a2", root / "a3", root / "adone"
    audit_cli(scope, a1)
    # Round 1: read F2 lines 1-40 (contains line 3: early_reader reading In)
    respond(a1, "REQUEST", {"kind": "lines", "file": "F2", "start": 1, "end": 40}, rid="roll-1")
    audit_cli(scope, a2, a1)
    # Round 2: read F2 lines 41-78 -> pushes packet past 48 KiB and rolls over keeping seed_lines + latest page (41-78)
    respond(a2, "REQUEST", {"kind": "lines", "file": "F2", "start": 41, "end": 78}, rid="roll-2")
    audit_cli(scope, a3, a2)
    p3 = read(a3 / "packet.json")
    assert p3["earlier_lines_in_history"] >= 40
    assert 3 not in dict(p3["excerpts"]["F2"])

    # Round 3: still able to cite F2 line 3 from round 1, and replay succeeds
    transcript(a3, {
        "packet_id": p3["packet_id"],
        "status": "ACCESS",
        "ports": [{
            "line": 2,
            "writes": [["F1", 12]],
            "reads": [["F2", 3], ["F1", 16]],
            "relation": "CANDIDATE",
            "finding_ja": "early_readerとTickImplの両方でInを参照。",
            "gap_ja": "実行時書込確認が未完。",
        }],
    }, "roll-finish")
    res = audit_cli(scope, done, a3)
    assert res["status"] == "NEEDS_RUNTIME_EVIDENCE" and res["rounds"] == 3
    replayed = cli("modified_access", "replay", *scope, "--report", done / "modified-access.json")
    assert json.loads(replayed.stdout) == res
