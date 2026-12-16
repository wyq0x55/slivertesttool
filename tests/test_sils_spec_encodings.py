"""Offline tests for typed_lines native_path_evidence, companion spec_encodings, and FRAMES lowering."""

import json
from copy import deepcopy

import pytest

from sils_workflow import code_constants, native_procedure, native_surface
from sils_workflow.evidence import digest, hash_file
from sils_workflow.native_procedure import SNAP, seal
from test_sils_boundary_trace import HEADER
from test_sils_evidence_walk import base, respond
from test_sils_flow import flow, target, transcript
from test_sils_project_context import context
from test_sils_silver_probe import DEPLOYED, probe_cli
from test_sils_workflow_procedures import cli, read, save, stage2


COMPANION_SHA = "a" * 64
SPEC_HEADER = (
    "claim_ref,role,design_term_ja,value_kind,value,op,unit,"
    "timing_kind,timing_qty,timing_unit,source_doc,source_doc_sha256,source_ref,frame_period_ms\n"
)


def _csv_item(path, sha, rows, *, header=None):
    excerpt = "\n".join(rows)
    ev = {"id": 1, "kind": "interface", "path": path, "sha256": sha, "line_start": 1, "line_end": len(rows), "excerpt": excerpt}
    if header is not None:
        ev["csv_header"] = header
        ev["line_start"] = 2
        ev["line_end"] = 2
    return ev


def test_native_path_evidence_accepts_typed_lines_csv_header():
    header = "direction,module,scope,source_symbol,native_path,type"
    row = "output,example.sil,global,Out,demo.Out,int32"
    ev = _csv_item("ports.csv", "b" * 64, [row], header=header)
    assert native_procedure.native_path_evidence("demo.Out", ev) is True
    assert native_procedure.native_path_evidence("demo.Other", ev) is False

    enc_header = SPEC_HEADER.strip()
    enc_row = f"r1,stimulus,切替A,TRANSITION,0->1,,,UNSPECIFIED,,,SpecB,{COMPANION_SHA},S1,5"
    ev_enc = _csv_item("spec-encodings.csv", "c" * 64, [enc_row], header=enc_header)
    assert native_procedure.native_path_evidence("0->1", ev_enc) is False


def test_spec_encodings_parse_and_fail_closed_rejections():
    good_rows = [
        SPEC_HEADER.strip(),
        f"c1,stimulus,入力切替A,TRANSITION,0->1,,,,,,SpecB,{COMPANION_SHA},S1,5",
        f"c2,observation,状態判定,EXPLICIT_STATE,1,EQ,,FRAMES,2,フレーム,SpecB,{COMPANION_SHA},S2,5",
        f"c3,observation,閾値判定,EXPLICIT_SCALAR,-1.5,GE,V,HOLD,20,ms,SpecB,{COMPANION_SHA},S3,5",
    ]
    parsed = native_surface.spec_encodings([_csv_item("spec-encodings.csv", "1" * 64, good_rows)])
    assert len(parsed) == 3
    assert parsed[0]["value_kind"] == "TRANSITION" and parsed[0]["op"] is None
    assert parsed[1]["timing_kind"] == "FRAMES" and parsed[1]["timing_qty"] == "2" and parsed[1]["frame_period_ms"] == "5"
    assert parsed[2]["value"] == "-1.5" and parsed[2]["op"] == "GE" and parsed[2]["unit"] == "V"

    bad_cases = [
        f"c1,stimulus,入力切替A,TRANSITION,1->1,,,,,,SpecB,{COMPANION_SHA},S1,5",
        f"c1,stimulus,入力切替A,EXPLICIT_SCALAR,1,,,,,,SpecB,not_sha,S1,5",
        f"c1,unknown,入力切替A,EXPLICIT_SCALAR,1,,,,,,SpecB,{COMPANION_SHA},S1,5",
        f"c2,observation,状態判定,EXPLICIT_STATE,1,EQ,,FRAMES,2.5,フレーム,SpecB,{COMPANION_SHA},S2,5",
        f"c2,observation,状態判定,EXPLICIT_STATE,1,EQ,,FRAMES,2,フレーム,SpecB,{COMPANION_SHA},S2,0",
        f"c2,observation,状態判定,EXPLICIT_SCALAR,1,NOPE,,UNSPECIFIED,,,SpecB,{COMPANION_SHA},S2,5",
    ]
    for bad in bad_cases:
        with pytest.raises(native_surface.NativeCheckError):
            native_surface.spec_encodings([_csv_item("spec-encodings.csv", "2" * 64, [SPEC_HEADER.strip(), bad])])


def _build_companion_fixture(tmp_path, stage2):
    root = tmp_path
    input_clause = "第1設定切替と第2設定切替を順に切り替える。"
    output_clause = "状態フラグが規定フレーム維持されること。"
    src = """int In = 0;
int Second = 0;
int Out = 0;
void TickImpl(void) {
    Out = Second ? 2 : (In ? 1 : 0);
}
"""
    dep = DEPLOYED.replace("modify(demo.Overwritten)", "modify(demo.Second)")
    checked, matrix0 = stage2(
        input_text=input_clause,
        output_text=output_clause,
        source=src,
        deployment=dep,
        caps=False,
    )
    m0 = read(matrix0)
    cli("local_procedure", "pack", "--objectives", checked, "--matrix", matrix0,
        "--code-root", root / "src", "--objective", "a", "--out", root / "design")
    claims = read(root / "design/packet.json")["claims"]
    stim_ref = next(c["ref"] for c in claims if c["field"] == "stimuli")
    exp_ref = next(c["ref"] for c in claims if c["field"] == "expected")
    eng = root / "engineering"
    eng.mkdir(exist_ok=True)
    spec_csv = eng / "spec-encodings.csv"
    spec_rows = [
        SPEC_HEADER.strip(),
        f"{stim_ref},stimulus,第1設定切替,TRANSITION,0->1,,,,,,SpecB,{COMPANION_SHA},U1,5",
        f"{stim_ref},stimulus,第2設定切替,TRANSITION,0->1,,,,,,SpecB,{COMPANION_SHA},U2,5",
        f"{exp_ref},observation,規定フレーム,EXPLICIT_STATE,1,EQ,,FRAMES,2,フレーム,SpecB,{COMPANION_SHA},U3,5",
        f"{exp_ref},observation,規定フレーム,EXPLICIT_STATE,2,EQ,,FRAMES,3,フレーム,SpecB,{COMPANION_SHA},U4,5",
    ]
    spec_csv.write_text("\n".join(spec_rows) + "\n", encoding="utf-8")

    port = eng / "ports.csv"
    proof0 = root / "ports-manifest.json"
    port.write_text(
        HEADER
        + "modified,example.sil,global,In,demo.In,uint8\n"
        + "modified,example.sil,global,Second,demo.Second,uint8\n"
        + "output,example.sil,global,Out,demo.Out,int32\n",
        encoding="utf-8",
    )
    save(proof0, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m0["model"],
                  "matrix_sha256": m0["integrity_sha256"], "sha256": hash_file(port)})

    save(root / "init-mf.json", {
        "schema": "sils-workflow.native-interface-evidence/1",
        "project_id": "demo",
        "design_packet_id": read(root / "design/packet.json")["packet_id"],
        "files": [
            {"kind": "interface", "path": "ports.csv", "sha256": hash_file(port), "typed_lines": [2, 3, 4]},
            {"kind": "interface", "path": "spec-encodings.csv", "sha256": hash_file(spec_csv),
             "line_start": 1, "line_end": len(spec_rows)},
        ],
    })
    flow("surface", "--design", root / "design/packet.json",
         "--interface-root", eng, "--interface-manifest", root / "init-mf.json",
         "--out", root / "surface0")
    sp0 = read(root / "surface0/packet.json")
    sreply0 = {
        "packet_id": sp0["packet_id"],
        "scope": "APPLICATION",
        "gaps": ["NEEDS_RUNTIME_EVIDENCE"],
        "inputs": [
            {"claim": 1, "span": 1, "kind": "SOFTWARE", "point": "In",
             "level": "EXTERNAL_BOUNDARY", "code_refs": [1], "value": "0->1", "unit": None},
            {"claim": 1, "span": 2, "kind": "SOFTWARE", "point": "Second",
             "level": "EXTERNAL_BOUNDARY", "code_refs": [1], "value": "0->1", "unit": None},
        ],
        "observations": [
            {"claim": 2, "encoding": 3, "point": "Out", "code_refs": [1],
             "timing": {"claim": 2, "kind": "FRAMES", "fragment": "2 フレーム", "anchor": None}},
            {"claim": 2, "encoding": 4, "point": "Out", "code_refs": [1],
             "timing": {"claim": 2, "kind": "FRAMES", "fragment": "3 フレーム", "anchor": None}},
        ],
        "binding_needs": [
            {"role": "stimulus", "index": 1, "symbol": "In", "code_refs": [1], "record": 1, "form": None},
            {"role": "stimulus", "index": 2, "symbol": "Second", "code_refs": [1], "record": 2, "form": None},
            {"role": "observation", "index": 1, "symbol": "Out", "code_refs": [1], "record": 3, "form": None},
            {"role": "observation", "index": 2, "symbol": "Out", "code_refs": [1], "record": 3, "form": None},
        ],
    }
    transcript(root / "surface0", sreply0, "surf-init")

    scope0 = base(root) + ["--registry", port, "--registry-manifest", proof0, "--deployed-sbs", root / "rig.sbs"]
    save(root / "windows.json", {"candidate_refs": [
        {"path": "example.c", "sha256": hash_file(root / "src/example.c"), "line_start": 1, "line_end": 6}
    ]})
    proj_req = root / "shared"
    proj_args = ["project", *scope0[:4], *scope0[6:], "--windows", root / "windows.json"]
    context(proj_args, proj_req)
    context([*proj_args, "--request", proj_req, *transcript(proj_req, {
        "packet_id": read(proj_req / "packet.json")["packet_id"],
        "facts": [{"section": "module_map", "symbol": "TickImpl", "summary_ja": "Reads In and Second.", "code_refs": [1]}],
        "gaps": [],
    }, "proj-1")], root / "project")

    trace_scope = scope0 + [
        "--project-context", root / "project/project.json",
        "--design", root / "design/packet.json",
        "--surface", root / "surface0",
        "--surface-reply", root / "surface0/reply.json",
        "--surface-receipt", root / "surface0/wire.json",
    ]
    t1, t2, trace_done = root / "t1", root / "t2", root / "trace-done"
    cli("boundary_trace", "start", *trace_scope, "--out", t1)
    respond(t1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 6}, rid="bt-q1")
    cli("boundary_trace", "next", *trace_scope, "--previous", t1,
        "--reply", t1 / "reply.json", "--receipt", t1 / "wire.json", "--out", t2)
    transcript(t2, {
        "packet_id": read(t2 / "packet.json")["packet_id"],
        "status": "TRACE",
        "paths": [
            {"id": 1, "origin": "SOFTWARE_HOOK", "chain": [["F1", 5, "In"]], "endpoint": "In",
             "finding_ja": "Reads In.", "gap_ja": "Need probe."},
            {"id": 2, "origin": "SOFTWARE_HOOK", "chain": [["F1", 5, "Second"]], "endpoint": "Second",
             "finding_ja": "Reads Second.", "gap_ja": "Need probe."},
            {"id": 3, "origin": "OBSERVATION", "chain": [["F1", 5, "Out"]], "endpoint": "Out",
             "finding_ja": "Writes Out.", "gap_ja": "Need probe."},
            {"id": 4, "origin": "OBSERVATION", "chain": [["F1", 5, "Out"]], "endpoint": "Out",
             "finding_ja": "Writes Out.", "gap_ja": "Need probe."},
        ],
    }, "bt-finish")
    cli("boundary_trace", "next", *trace_scope, "--previous", t2,
        "--reply", t2 / "reply.json", "--receipt", t2 / "wire.json", "--out", trace_done)

    mod_scope = trace_scope + ["--boundary-trace", trace_done / "trace.json", "--port-line", "2", "--port-line", "3"]
    ma1, ma2, ma_done = root / "ma1", root / "ma2", root / "ma-done"
    cli("modified_access", "start", *mod_scope, "--out", ma1)
    respond(ma1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 6}, rid="ma-q1")
    cli("modified_access", "next", *mod_scope, "--previous", ma1,
        "--reply", ma1 / "reply.json", "--receipt", ma1 / "wire.json", "--out", ma2)
    transcript(ma2, {
        "packet_id": read(ma2 / "packet.json")["packet_id"],
        "status": "ACCESS",
        "ports": [
            {"line": 2, "writes": [], "reads": [["F1", 5]], "relation": "CANDIDATE",
             "finding_ja": "TickImplで読まれる", "gap_ja": "実機書込未確認"},
            {"line": 3, "writes": [], "reads": [["F1", 5]], "relation": "CANDIDATE",
             "finding_ja": "TickImplで読まれる", "gap_ja": "実機書込未確認"},
        ],
    }, "ma-finish")
    cli("modified_access", "next", *mod_scope, "--previous", ma2,
        "--reply", ma2 / "reply.json", "--receipt", ma2 / "wire.json", "--out", ma_done)

    raw_mock = root / "mock-raw.json"
    save(raw_mock, {
        "silver_stepsize": 0.001, "ticks": 50, "elapsed_sim_s": 0.25, "silver_version": "MockSilver 1.0",
        "write_results": {
            "demo.In": {"open_ok": True, "baseline": 0, "after_baseline": 0, "trials": [
                {"written": 1, "write_ok": True, "after_1_tick": 1, "after_step_ms": 1, "held_all_ticks": True, "observed_reads": {"demo.Out": 1}},
                {"written": 2, "write_ok": True, "after_1_tick": 2, "after_step_ms": 2, "held_all_ticks": True, "observed_reads": {"demo.Out": 1}},
            ]},
            "demo.Second": {"open_ok": True, "baseline": 0, "after_baseline": 0, "trials": [
                {"written": 1, "write_ok": True, "after_1_tick": 1, "after_step_ms": 1, "held_all_ticks": True, "observed_reads": {"demo.Out": 2}},
                {"written": 2, "write_ok": True, "after_1_tick": 2, "after_step_ms": 2, "held_all_ticks": True, "observed_reads": {"demo.Out": 2}},
            ]},
        },
        "read_results": {"demo.Out": {"open_ok": True, "baseline": 0, "after_baseline": 0}},
    })
    probe_dir = root / "probe"
    probe_cli("probe", "--matrix", matrix0, "--model-dir", root, "--sil-name", "example.sil",
              "--registry", port, "--registry-manifest", proof0,
              "--modified-access", ma_done / "modified-access.json",
              "--read-line", "4", "--mock-results", raw_mock, "--scope-complete", "--out", probe_dir)

    probe_rec = read(probe_dir / "probe-receipt.json")
    prefix = f"silver-probe:{probe_rec['sha256'][:16]}#"
    ev_doc = read(root / "e.json")
    ev_doc["bindings"][0]["signal_links"] = [
        {"field": "stimuli", "ref": stim_ref, "quote": input_clause, "role": "stimulus",
         "path": "demo.In", "claim_evidence_ref": "c#1"},
        {"field": "stimuli", "ref": stim_ref, "quote": input_clause, "role": "stimulus",
         "path": "demo.Second", "claim_evidence_ref": "c#2"},
        {"field": "expected", "ref": exp_ref, "quote": output_clause, "role": "observation",
         "path": "demo.Out", "claim_evidence_ref": "c#3"},
    ]
    save(root / "e.json", ev_doc)

    matrix1_dir = root / "matrix1"
    cli("matrix", "build", "--objectives", checked, "--evidence", root / "e.json",
        "--capabilities", probe_dir / "capabilities.json", "--code-root", root / "src",
        "--model-file", root / "example.sil", "--model-file", root / "rig.sbs", "--out", matrix1_dir)
    m1 = read(matrix1_dir / "matrix.json")
    assert m1["rows"][0]["testability"] == "TESTABLE"
    assert m1["rows"][0]["signal_refs"][0]["evidence_ref"] == prefix + "demo.In"
    save(root / "matrix/matrix.json", m1)

    bench1 = root / "bench1.json"
    probe_cli("bind-bench", "--matrix", matrix1_dir / "matrix.json", "--capabilities", probe_dir / "capabilities.json",
              "--probe-receipt", probe_dir / "probe-receipt.json", "--out", bench1)

    design1_dir = root / "design1"
    cli("local_procedure", "pack", "--objectives", checked, "--matrix", matrix1_dir / "matrix.json",
        "--code-root", root / "src", "--objective", "a", "--current-bench", bench1, "--out", design1_dir)
    design1 = read(design1_dir / "packet.json")

    for pid, fname in [("demo", "sparse-design.json"), (2, "sparse-target.json")]:
        save(root / fname, {
            "schema": "sils-workflow.native-interface-evidence/1",
            "project_id": pid,
            "design_packet_id": design1["packet_id"],
            "files": [
                {"kind": "interface", "path": "ports.csv", "sha256": hash_file(port), "typed_lines": [2, 3, 4]},
                {"kind": "interface", "path": "spec-encodings.csv", "sha256": hash_file(spec_csv),
                 "line_start": 1, "line_end": len(spec_rows)},
            ],
        })

    capture_flags, snap = target(root, resources=True)
    snap["target"]["resources"]["io"].append({"io_name": "Second", "io_path": "demo.Second"})
    snap_body = {k: v for k, v in snap.items() if k != "sha256"}
    save(root / "before.json", seal(snap_body))
    # Remove any prior surface0 if needed? Keep surf separate.
    surf_dir = root / "surf"
    s_res = flow(
        "surface", "--design", design1_dir / "packet.json",
        "--interface-root", eng, "--interface-manifest", root / "sparse-design.json",
        "--matrix", matrix1_dir / "matrix.json",
        "--modified-access", ma_done / "modified-access.json",
        "--probe-receipt", probe_dir / "probe-receipt.json",
        "--out", surf_dir,
    )
    assert s_res["status"] == "NEEDS_SURFACE_RESPONSE"
    spkt = read(surf_dir / "packet.json")
    assert len(spkt["spec_encodings"]) == 4

    sreply = {
        "packet_id": spkt["packet_id"],
        "scope": "APPLICATION",
        "gaps": [],
        "inputs": [
            {"claim": 1, "span": 1, "kind": "SOFTWARE", "point": "In",
             "level": "EXTERNAL_BOUNDARY", "code_refs": [1], "value": "0->1", "unit": None},
            {"claim": 1, "span": 2, "kind": "SOFTWARE", "point": "Second",
             "level": "EXTERNAL_BOUNDARY", "code_refs": [1], "value": "0->1", "unit": None},
        ],
        "observations": [
            {"claim": 2, "encoding": 3, "point": "Out", "code_refs": [1],
             "timing": {"claim": 2, "kind": "FRAMES", "fragment": "2 フレーム", "anchor": None}},
            {"claim": 2, "encoding": 4, "point": "Out", "code_refs": [1],
             "timing": {"claim": 2, "kind": "FRAMES", "fragment": "3 フレーム", "anchor": None}},
        ],
        "binding_needs": [
            {"role": "stimulus", "index": 1, "symbol": "In", "code_refs": [1], "record": 1, "form": None},
            {"role": "stimulus", "index": 2, "symbol": "Second", "code_refs": [1], "record": 2, "form": None},
            {"role": "observation", "index": 1, "symbol": "Out", "code_refs": [1], "record": 3, "form": None},
            {"role": "observation", "index": 2, "symbol": "Out", "code_refs": [1], "record": 3, "form": None},
        ],
    }
    nat_dir = root / "native"
    n_res = flow(
        "native", "--design", design1_dir / "packet.json", "--surface", surf_dir,
        *transcript(surf_dir, sreply, "spec-a"),
        "--matrix", matrix1_dir / "matrix.json",
        "--interface-root", eng, "--interface-manifest", root / "sparse-target.json",
        *capture_flags,
        "--out", nat_dir,
    )
    assert n_res["status"] == "NEEDS_NATIVE_RESPONSE"
    assert n_res["modify_path"] == "CURRENT_ROLE_PROVED"
    assert n_res["capability"] == "ALL_LISTED_ROLES_PROVED"
    return root, nat_dir


def test_spec_encodings_surface_modified_proof_and_sequential_frames_ready(tmp_path, stage2):
    root, nat_dir = _build_companion_fixture(tmp_path, stage2)
    npkt = read(nat_dir / "packet.json")
    nreply = {
        "packet_id": npkt["packet_id"],
        "status": "NATIVE",
        "gaps": [],
        "basis": [{"no": i, "design_claims": [1, 2], "oracle_claims": [2]} for i in range(1, 5)],
        "resources": {"const": [], "lib": [], "io": []},
        "steps_doc": {
            "input_signals": [["入力A", "demo.In"], ["入力B", "demo.Second"]],
            "expected_signals": [["出力", "demo.Out"]],
            "steps": [
                {"no": 1, "inputs": ["0", "-"], "expecteds": ["-"], "timing": "-"},
                {"no": 2, "inputs": ["1", "-"], "expecteds": ["== 1"], "timing": "10 ms 維持"},
                {"no": 3, "inputs": ["-", "0"], "expecteds": ["-"], "timing": "-"},
                {"no": 4, "inputs": ["-", "1"], "expecteds": ["== 2"], "timing": "15 ms 維持"},
            ],
        },
    }
    chk_dir = root / "checked-ready"
    c_res = flow(
        "check", "--native", nat_dir, "--capture", root / "before.json",
        *transcript(nat_dir, nreply, "spec-b"), "--out", chk_dir,
    )
    assert c_res["status"] == "READY_FOR_AUTHORIZED_CLI_WRITE"
    assert c_res["case_patch"] is True

    # Also verify proposing a new I/O path works when using typed_lines csv_header.
    snap_no_sec = read(root / "before.json")
    snap_no_sec["target"]["resources"]["io"] = [x for x in snap_no_sec["target"]["resources"]["io"] if x["io_path"] != "demo.Second"]
    snap_no_sec.pop("sha256", None)
    save(root / "before-missing-sec.json", seal(snap_no_sec))
    nat_plan = root / "native-plan"
    flow(
        "native", "--design", root / "design1/packet.json", "--surface", root / "surf",
        "--reply", root / "surf/reply.json", "--receipt", root / "surf/wire.json",
        "--matrix", root / "matrix1/matrix.json",
        "--interface-root", root / "engineering", "--interface-manifest", root / "sparse-target.json",
        "--field-handoff", root / "plan.json", "--capture", root / "before-missing-sec.json",
        "--out", nat_plan,
    )
    prop_reply = deepcopy(nreply)
    prop_reply["packet_id"] = read(nat_plan / "packet.json")["packet_id"]
    prop_reply["resources"]["io"] = [
        {"values": {"io_name": "Second", "io_path": "demo.Second"}, "design_claims": [1], "code_refs": [1], "interface_refs": [2]},
    ]
    chk_plan = root / "checked-plan"
    c_plan = flow(
        "check", "--native", nat_plan, "--capture", root / "before-missing-sec.json",
        *transcript(nat_plan, prop_reply, "spec-b-plan"), "--out", chk_plan,
    )
    assert c_plan["status"] == "BLOCKED_DEPENDENCIES"
    assert c_plan["missing"]["io"] == 1


def test_spec_encodings_rejects_mismatched_frames_duration_and_order(tmp_path, stage2):
    root, nat_dir = _build_companion_fixture(tmp_path, stage2)
    npkt = read(nat_dir / "packet.json")

    bad_timing = {
        "packet_id": npkt["packet_id"],
        "status": "NATIVE",
        "gaps": [],
        "basis": [{"no": i, "design_claims": [1, 2], "oracle_claims": [2]} for i in range(1, 5)],
        "resources": {"const": [], "lib": [], "io": []},
        "steps_doc": {
            "input_signals": [["入力A", "demo.In"], ["入力B", "demo.Second"]],
            "expected_signals": [["出力", "demo.Out"]],
            "steps": [
                {"no": 1, "inputs": ["0", "-"], "expecteds": ["-"], "timing": "-"},
                {"no": 2, "inputs": ["1", "-"], "expecteds": ["== 1"], "timing": "20 ms 維持"},
                {"no": 3, "inputs": ["-", "0"], "expecteds": ["-"], "timing": "-"},
                {"no": 4, "inputs": ["-", "1"], "expecteds": ["== 2"], "timing": "15 ms 維持"},
            ],
        },
    }
    bad_dir = root / "checked-bad-time"
    res1 = flow("check", "--native", nat_dir, "--capture", root / "before.json",
                *transcript(nat_dir, bad_timing, "bad-t"), "--out", bad_dir)
    assert res1["status"] == "BLOCKED_SEMANTIC_LOWERING"
    assert "NATIVE_TIMING_DIFFERS_FROM_DESIGN" in read(bad_dir / "result.json")["gaps"]

    bad_order = deepcopy(bad_timing)
    bad_order["steps_doc"]["steps"] = [
        {"no": 1, "inputs": ["0", "-"], "expecteds": ["== 1"], "timing": "10 ms 維持"},
        {"no": 2, "inputs": ["1", "-"], "expecteds": ["-"], "timing": "-"},
        {"no": 3, "inputs": ["-", "0"], "expecteds": ["-"], "timing": "-"},
        {"no": 4, "inputs": ["-", "1"], "expecteds": ["== 2"], "timing": "15 ms 維持"},
    ]
    bad_dir2 = root / "checked-bad-order"
    res2 = flow("check", "--native", nat_dir, "--capture", root / "before.json",
                *transcript(nat_dir, bad_order, "bad-o"), "--out", bad_dir2)
    assert res2["status"] == "BLOCKED_SEMANTIC_LOWERING"
    assert "NATIVE_ORACLE_OR_TRIGGER_ORDER_DIFFERS" in read(bad_dir2 / "result.json")["gaps"]

    bad_val = deepcopy(bad_timing)
    bad_val["steps_doc"]["steps"] = [
        {"no": 1, "inputs": ["0", "-"], "expecteds": ["-"], "timing": "-"},
        {"no": 2, "inputs": ["1", "-"], "expecteds": ["== 9"], "timing": "10 ms 維持"},
        {"no": 3, "inputs": ["-", "0"], "expecteds": ["-"], "timing": "-"},
        {"no": 4, "inputs": ["-", "1"], "expecteds": ["== 2"], "timing": "15 ms 維持"},
    ]
    bad_dir3 = root / "checked-bad-val"
    res3 = flow("check", "--native", nat_dir, "--capture", root / "before.json",
                *transcript(nat_dir, bad_val, "bad-v"), "--out", bad_dir3)
    assert res3["status"] == "BLOCKED_SEMANTIC_LOWERING"
    assert "NATIVE_ORACLE_OR_TRIGGER_ORDER_DIFFERS" in read(bad_dir3 / "result.json")["gaps"]


def test_code_constants_parser_and_fail_closed_verification():
    src = """/* #define COMMENT_ONLY 99 */
// #define LINE_COMMENT 88
#define DEC_CONST 42U
#define HEX_CONST ((uint8)0x0AU)
#define SHIFT_CONST (1U << 3)
#define MULTI_CONST \\
    (-7)
#define OCTAL_AMBIGUOUS 012
#define FN_MACRO(x) ((x) + 1)
#define ALIAS_CONST HEX_CONST
#define DUP_CONST 1
#define DUP_CONST 2
enum ModeState {
    MODE_IDLE = 0,
    MODE_ACTIVE,
    MODE_MASK = SHIFT_CONST
};
void helper(void) {
    int local_var = 77;
    MODE_IDLE;
}
"""
    got = code_constants.extract_code_constants(src)
    assert got["DEC_CONST"][0]["value"] == 42 and got["DEC_CONST"][0]["kind"] == "CODE_MACRO"
    assert got["HEX_CONST"][0]["value"] == 10
    assert got["SHIFT_CONST"][0]["value"] == 8
    assert got["MULTI_CONST"][0]["value"] == -7
    assert got["ALIAS_CONST"][0]["value"] == 10
    assert got["MODE_IDLE"][0]["value"] == 0 and got["MODE_IDLE"][0]["kind"] == "CODE_ENUM"
    assert got["MODE_ACTIVE"][0]["value"] == 1
    assert got["MODE_MASK"][0]["value"] == 8
    for absent in ("COMMENT_ONLY", "LINE_COMMENT", "OCTAL_AMBIGUOUS", "FN_MACRO", "local_var"):
        assert absent not in got

    sha = "d" * 64
    ex = [{"kind": "source", "path": "hdr/defs.h", "sha256": sha, "excerpt": src}]
    assert code_constants.verify_code_constant(ex, "HEX_CONST", "10", kind="CODE_MACRO", source_doc="hdr/defs.h", source_doc_sha256=sha)
    assert code_constants.verify_code_constant(ex, "MODE_ACTIVE", "1", kind="CODE_ENUM", source_doc="hdr/defs.h", source_doc_sha256=sha)
    assert not code_constants.verify_code_constant(ex, "MODE_ACTIVE", "1", kind="CODE_MACRO", source_doc="hdr/defs.h", source_doc_sha256=sha)
    assert not code_constants.verify_code_constant(ex, "DUP_CONST", "1", source_doc="hdr/defs.h", source_doc_sha256=sha)
    assert not code_constants.verify_code_constant(ex, "HEX_CONST", "11", source_doc="hdr/defs.h", source_doc_sha256=sha)
    assert not code_constants.verify_code_constant(ex, "HEX_CONST", "10", source_doc="other.h", source_doc_sha256=sha)
    assert not code_constants.verify_code_constant(ex, "local_var", "77", source_doc="hdr/defs.h", source_doc_sha256=sha)


def test_spec_encodings_code_macro_and_oracle_const_grounding(tmp_path, stage2):
    root = tmp_path
    hdr = root / "src/defs.h"
    hdr_sha_text = (
        "#define STATE_OFF (0U)\n"
        "#define STATE_DETECTED ((uint8)0x02U)\n"
        "enum { EVT_NONE = 0, EVT_TRIGGER = 1 };\n"
    )
    checked, _ = stage2(
        input_text="トリガ設定を切り替える。",
        output_text="規定状態で状態フラグが成立すること。",
        source=(
            '#include "defs.h"\n'
            "int Trigger = 0;\n"
            "int Flag = 0;\n"
            "void step_fn(void) {\n"
            "    int local_magic = 77;\n"
            "    Flag = (Trigger == EVT_TRIGGER) ? STATE_DETECTED : STATE_OFF;\n"
            "}\n"
        ),
        caps=False,
    )
    hdr.write_text(hdr_sha_text, encoding="utf-8")
    hdr_sha = hash_file(hdr)
    src_path = root / "src/example.c"
    cli("matrix", "init", "--objectives", checked, "--code-root", root / "src",
        "--model-file", root / "example.sil", "--project-id", "demo", "--model-id", "test",
        "--model-version", "r1", "--code-revision", "one", "--out", root / "m0-init")
    # Pin both example.c and defs.h into evidence & matrix
    ev_doc = read(root / "m0-init/evidence.json")
    ev_doc["bindings"][0]["reviewed"] = True
    ev_doc["bindings"][0]["code_refs"] = [
        {"path": "example.c", "sha256": hash_file(src_path), "line_start": 1, "line_end": 7, "symbol": "Flag"},
        {"path": "defs.h", "sha256": hdr_sha, "line_start": 1, "line_end": 3, "symbol": "STATE_DETECTED"},
    ]
    save(root / "m0-ev.json", ev_doc)
    cli("matrix", "build", "--objectives", checked, "--evidence", root / "m0-ev.json",
        "--code-root", root / "src", "--model-file", root / "example.sil", "--out", root / "m0-built")
    save(root / "matrix/matrix.json", read(root / "m0-built/matrix.json"))

    # Verify spec_encodings rejects missing source excerpts or wrong value/kind
    enc_hdr = SPEC_HEADER.strip() + ",source_kind,macro_name\n"
    good_csv = "\n".join([
        enc_hdr.strip(),
        f"c1,stimulus,トリガ設定,TRANSITION,0->1,,,,,,defs.h,{hdr_sha},L3,,CODE_ENUM,EVT_NONE->EVT_TRIGGER",
        f"c2,observation,規定状態,EXPLICIT_STATE,2,EQ,,,,,defs.h,{hdr_sha},L2,,CODE_MACRO,STATE_DETECTED",
    ])
    src_ex = [{"kind": "source", "path": "defs.h", "sha256": hdr_sha, "excerpt": hdr_sha_text}]
    parsed = native_surface.spec_encodings([_csv_item("spec-encodings.csv", "e" * 64, good_csv.splitlines())], src_ex)
    assert len(parsed) == 2 and parsed[1]["source_kind"] == "CODE_MACRO" and parsed[1]["macro_name"] == "STATE_DETECTED"
    bad_csv = "\n".join([
        enc_hdr.strip(),
        f"c2,observation,規定状態,EXPLICIT_STATE,9,EQ,,,,,defs.h,{hdr_sha},L2,,CODE_MACRO,STATE_DETECTED",
    ])
    with pytest.raises(native_surface.NativeCheckError):
        native_surface.spec_encodings([_csv_item("spec-encodings.csv", "e" * 64, bad_csv.splitlines())], src_ex)

    # Test independent_oracle_constants in native_procedure with macro const vs assignment constant
    eng = root / "eng"
    eng.mkdir()
    port = eng / "ports.csv"
    port.write_text(HEADER + "input,example.sil,global,Trigger,demo.Trigger,uint8\noutput,example.sil,global,Flag,demo.Flag,int32\n", encoding="utf-8")
    spec_file = eng / "spec-encodings.csv"
    spec_file.write_text(good_csv + "\n", encoding="utf-8")
    _, snap = target(root, resources=True)
    snap["target"]["resources"]["io"] = [
        {"io_name": "Trigger", "io_path": "demo.Trigger"},
        {"io_name": "Flag", "io_path": "demo.Flag"},
    ]
    snap["target"]["resources"]["const"] = []
    cap_file = root / "cap.json"
    save(cap_file, seal({k: v for k, v in snap.items() if k != "sha256"}))
    # Build direct design packet with both example.c and defs.h
    cli("local_procedure", "pack", "--objectives", checked, "--matrix", root / "m0-built/matrix.json",
        "--code-root", root / "src", "--objective", "a", "--out", root / "design-raw")
    design_doc = read(root / "design-raw/packet.json")
    # Inject Bench observation & signal_links manually into design? No, test native_procedure directly
    # Build minimal design packet referencing example.c and defs.h via stage2 + evidence
    claims = design_doc["claims"]
    stim_ref = next(c["ref"] for c in claims if c["field"] == "stimuli")
    exp_ref = next(c["ref"] for c in claims if c["field"] == "expected")
    spec_file.write_text("\n".join([
        enc_hdr.strip(),
        f"{stim_ref},stimulus,トリガ設定,TRANSITION,0->1,,,,,,defs.h,{hdr_sha},L3,,CODE_ENUM,EVT_NONE->EVT_TRIGGER",
        f"{exp_ref},observation,規定状態,EXPLICIT_STATE,2,EQ,,,,,defs.h,{hdr_sha},L2,,CODE_MACRO,STATE_DETECTED",
    ]) + "\n", encoding="utf-8")
    save(root / "native-mf.json", {
        "schema": "sils-workflow.native-interface-evidence/1",
        "project_id": 2,
        "design_packet_id": design_doc["packet_id"],
        "files": [
            {"kind": "interface", "path": "ports.csv", "sha256": hash_file(port), "typed_lines": [2, 3]},
            {"kind": "interface", "path": "spec-encodings.csv", "sha256": hash_file(spec_file), "line_start": 1, "line_end": 3},
        ],
    })
    nat_args = type("A", (), {
        "capture": cap_file, "design": root / "design-raw/packet.json",
        "matrix": root / "matrix/matrix.json", "field_handoff": root / "plan.json",
        "interface_root": eng, "interface_manifest": root / "native-mf.json",
        "out": root / "nat-macro",
    })()
    native_procedure.packet(nat_args)
    npkt = read(root / "nat-macro/packet.json")
    defs_code_id = next(c["id"] for c in npkt["code"] if c["path"] == "defs.h")
    ex_code_id = next(c["id"] for c in npkt["code"] if c["path"] == "example.c")
    exp_claim_id = next(c["id"] for c in npkt["claims"] if c["field"] == "expected")
    stim_claim_id = next(c["id"] for c in npkt["claims"] if c["field"] == "stimuli")

    good_reply = {
        "packet_id": npkt["packet_id"],
        "status": "NATIVE",
        "gaps": [],
        "basis": [
            {"no": 1, "design_claims": [stim_claim_id], "oracle_claims": []},
            {"no": 2, "design_claims": [stim_claim_id, exp_claim_id], "oracle_claims": [exp_claim_id]},
        ],
        "resources": {
            "const": [{
                "values": {"const_name": "STATE_DETECTED", "const_value": "2"},
                "design_claims": [exp_claim_id],
                "code_refs": [defs_code_id],
                "interface_refs": [],
            }],
            "io": [],
            "lib": [],
        },
        "steps_doc": {
            "input_signals": [["Trigger", "demo.Trigger"]],
            "expected_signals": [["Flag", "demo.Flag"]],
            "steps": [
                {"no": 1, "inputs": ["0"], "expecteds": ["-"], "timing": "-"},
                {"no": 2, "inputs": ["1"], "expecteds": ["== STATE_DETECTED"], "timing": "-"},
            ],
        },
    }
    res, plan, _ = native_procedure.validate(npkt, good_reply, read(cap_file))
    assert res["status"] == "BLOCKED_DEPENDENCIES" and res["missing"]["const"] == ["STATE_DETECTED"]
    assert plan["const"][0]["key"] == "STATE_DETECTED"

    # Reject local variable assignment literal masquerading as macro constant
    bad_assign = deepcopy(good_reply)
    bad_assign["resources"]["const"][0] = {
        "values": {"const_name": "local_magic", "const_value": "77"},
        "design_claims": [exp_claim_id],
        "code_refs": [ex_code_id],
        "interface_refs": [],
    }
    bad_assign["steps_doc"]["steps"][1]["expecteds"] = ["== local_magic"]
    with pytest.raises(ValueError, match="independent spec"):
        native_procedure.validate(npkt, bad_assign, read(cap_file))

    # Reject macro constant without an expected design claim
    bad_claim = deepcopy(good_reply)
    bad_claim["resources"]["const"][0]["design_claims"] = [stim_claim_id]
    with pytest.raises(ValueError, match="independent spec"):
        native_procedure.validate(npkt, bad_claim, read(cap_file))

    # Reject macro constant whose const_value contradicts the #define value
    bad_val = deepcopy(good_reply)
    bad_val["resources"]["const"][0]["values"]["const_value"] = "99"
    with pytest.raises(ValueError, match="independently cited literal|independent spec"):
        native_procedure.validate(npkt, bad_val, read(cap_file))


def test_matrix_allows_supported_condition_stimulus_without_duplication(tmp_path, stage2):
    root = tmp_path
    checked_path, _ = stage2(
        input_text="設定切替を切り替える。",
        output_text="規定状態で出力フラグが成立すること。",
        source=(
            "int In = 0;\n"
            "int Out = 0;\n"
            "void step_fn(void) { Out = In ? 1 : 0; }\n"
        ),
        caps=True,
    )
    # Recast the objective as a mode/guard-based requirement: empty stimuli, non-empty conditions.
    chk_doc = read(checked_path)
    row = chk_doc["objectives"][0]
    row["conditions"] = row["stimuli"]
    row["stimuli"] = []
    row["text_findings"] = ["NO_STATED_STIMULUS", "NO_STATED_PRECONDITION"]
    cond_only_checked = root / "checked-cond.json"
    save(cond_only_checked, chk_doc)

    # First, unlinked condition still fails with NO_GROUNDED_STIMULUS.
    ev_doc = read(root / "e.json")
    ev_doc["bindings"][0]["objective_sha256"] = digest(row)
    ev_doc["bindings"][0]["signal_links"] = [
        lnk for lnk in ev_doc["bindings"][0]["signal_links"] if lnk["field"] == "expected"
    ]
    ev_unlinked = root / "ev-unlinked.json"
    save(ev_unlinked, ev_doc)
    cli("matrix", "build", "--objectives", cond_only_checked, "--evidence", ev_unlinked,
        "--code-root", root / "src", "--model-file", root / "example.sil",
        "--capabilities", root / "c.json", "--out", root / "m-unlinked")
    m_unlinked = read(root / "m-unlinked/matrix.json")["rows"][0]
    assert m_unlinked["testability"] == "NEEDS_EVIDENCE"
    assert "NO_GROUNDED_STIMULUS" in m_unlinked["reason_codes"]

    # Second, linking conditions with a SUPPORTED runtime_write stimulus reaches TESTABLE.
    cond_cite = row["conditions"][0]
    ev_doc["bindings"][0]["signal_links"].append({
        "field": "conditions", "ref": cond_cite["ref"], "quote": cond_cite["quote"],
        "role": "stimulus", "path": "demo.In", "claim_evidence_ref": "cond-stim-1",
    })
    ev_linked = root / "ev-linked.json"
    save(ev_linked, ev_doc)
    cli("matrix", "build", "--objectives", cond_only_checked, "--evidence", ev_linked,
        "--code-root", root / "src", "--model-file", root / "example.sil",
        "--capabilities", root / "c.json", "--out", root / "m-linked")
    m_linked = read(root / "m-linked/matrix.json")["rows"][0]
    assert m_linked["testability"] == "TESTABLE"
    assert m_linked["reason_codes"] == []

    # Local procedure pack accepts the grounded condition-stimulus matrix row cleanly.
    cli("local_procedure", "pack", "--objectives", cond_only_checked, "--matrix", root / "m-linked/matrix.json",
        "--code-root", root / "src", "--objective", "a", "--out", root / "design-cond")
    design_cond = read(root / "design-cond/packet.json")
    assert design_cond["stage2_testability"] == "TESTABLE"

    # verified_links still rejects condition links whose role is observation when stimuli is empty.
    from sils_workflow.procedures import verified_links
    obs_only_row = {
        "signal_refs": [
            (
                {**s, "role": "observation", "evidence_kind": "runtime_read"}
                if s["field"] == "conditions"
                else s
            )
            for s in m_linked["signal_refs"]
        ]
    }
    with pytest.raises(ValueError, match="incomplete testable objective"):
        verified_links(obs_only_row, row)
