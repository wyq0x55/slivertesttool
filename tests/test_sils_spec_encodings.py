"""Offline tests for typed_lines native_path_evidence, companion spec_encodings, and FRAMES lowering."""

import json
from copy import deepcopy

import pytest

from sils_workflow import native_procedure, native_surface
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
