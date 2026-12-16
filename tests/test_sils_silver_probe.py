"""Offline tests for silver_probe and end-to-end modified-port native readiness."""

import json
from copy import deepcopy

import pytest

from sils_workflow import modify, native_surface, silver_probe as sp
from sils_workflow.evidence import digest, hash_file
from test_sils_boundary_trace import HEADER, trace
from test_sils_evidence_walk import base, respond
from test_sils_flow import flow, start, target, transcript
from test_sils_project_context import context
from test_sils_workflow_procedures import cli, read, save, stage2


DEPLOYED = """sub_module(sub.dll)
modify(demo.In)
modify(demo.Overwritten)
output(demo.Out)
task_periodic(Tick, 0.005, priority=10, coreNumber=0, delay=0)
replace(Tick, TickImpl)
run_in_modify(1)
"""

SOURCE = """int In = 0;
int Overwritten = 0;
int Out = 0;
void TickImpl(void) {
    Overwritten = 0;
    int level = In;
    Out = level >= 2 ? 8 : 0;
}
"""


def probe_cli(*args, ok=True):
    res = cli("silver_probe", *args, ok=ok)
    assert b"demo." not in res.stdout + res.stderr
    return json.loads(res.stdout) if ok else res


def test_silver_probe_mock_evaluation_capabilities_and_verify(tmp_path, stage2):
    root = tmp_path
    checked, matrix0 = stage2(
        input_text="demo.In を 1 V 以上 5 V 以下の整数から選んで設定する。",
        output_text="demo.In の設定後 10 ms 以内に demo.Out が 2 V 以上であること。",
        source=SOURCE,
        deployment=DEPLOYED,
        caps=False,
    )
    port = root / "ports.csv"
    proof = root / "ports-manifest.json"
    port.write_text(
        HEADER
        + "modified,example.sil,global,In,demo.In,uint8\n"
        + "modified,example.sil,global,Overwritten,demo.Overwritten,uint8\n"
        + "output,example.sil,global,Out,demo.Out,int32\n",
        encoding="utf-8",
    )
    m0 = read(matrix0)
    save(proof, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m0["model"],
                 "matrix_sha256": m0["integrity_sha256"], "sha256": hash_file(port)})

    raw_mock = root / "mock-raw.json"
    save(raw_mock, {
        "silver_stepsize": 0.001,
        "ticks": 50,
        "elapsed_sim_s": 0.25,
        "silver_version": "MockSilver 1.0",
        "write_results": {
            "demo.In": {
                "open_ok": True, "open_error": None, "baseline": 0, "after_baseline": 0,
                "trials": [
                    {"written": 1, "write_ok": True, "after_1_tick": 1, "after_step_ms": 1,
                     "held_all_ticks": True, "observed_reads": {"demo.Out": 0}},
                    {"written": 2, "write_ok": True, "after_1_tick": 2, "after_step_ms": 2,
                     "held_all_ticks": True, "observed_reads": {"demo.Out": 8}},
                ],
            },
            "demo.Overwritten": {
                "open_ok": True, "open_error": None, "baseline": 0, "after_baseline": 0,
                "trials": [
                    {"written": 1, "write_ok": True, "after_1_tick": 0, "after_step_ms": 0,
                     "held_all_ticks": False, "observed_reads": {"demo.Out": 0}},
                    {"written": 2, "write_ok": True, "after_1_tick": 0, "after_step_ms": 0,
                     "held_all_ticks": False, "observed_reads": {"demo.Out": 0}},
                ],
            },
        },
        "read_results": {
            "demo.Out": {"open_ok": True, "open_error": None, "baseline": 0, "after_baseline": 0},
        },
    })

    probe_out = root / "probe"
    summary = probe_cli(
        "probe",
        "--matrix", matrix0,
        "--model-dir", root,
        "--sil-name", "example.sil",
        "--registry", port,
        "--registry-manifest", proof,
        "--write-line", "2", "--write-line", "3",
        "--read-line", "4",
        "--mock-results", raw_mock,
        "--scope-complete",
        "--out", probe_out,
    )
    assert summary["mode"] == "mock"
    assert summary["write_probed"] == 2 and summary["write_effective"] == 1
    assert summary["overwritten_by_dut"] == 1
    assert summary["read_probed"] == 1 and summary["read_effective"] == 1
    assert summary["downstream_delta_count"] == 1
    assert summary["platform_writes"] == 0 and summary["sbs_writes"] == 0

    receipt = read(probe_out / "probe-receipt.json")
    assert receipt["write_ports"][0]["write_effective"] is True
    assert receipt["write_ports"][0]["overwritten_by_dut"] is False
    assert receipt["write_ports"][0]["downstream_deltas"] == ["demo.Out"]
    assert receipt["write_ports"][1]["write_effective"] is False
    assert receipt["write_ports"][1]["overwritten_by_dut"] is True

    caps = read(probe_out / "capabilities.json")
    assert caps["schema"] == "sils-workflow.runtime-capabilities/1" and caps["scope_complete"] is True
    sigs = {(s["path"], s["role"]): s for s in caps["signals"]}
    assert sigs[("demo.In", "stimulus")]["availability"] == "SUPPORTED"
    assert sigs[("demo.In", "stimulus")]["evidence_kind"] == "runtime_write"
    assert sigs[("demo.Overwritten", "stimulus")]["availability"] == "UNSUPPORTED"
    assert sigs[("demo.Overwritten", "stimulus")]["evidence_kind"] == "documented_limitation"
    assert sigs[("demo.Out", "observation")]["availability"] == "SUPPORTED"
    assert sigs[("demo.Out", "observation")]["evidence_kind"] == "runtime_read"

    vr = probe_cli(
        "verify", "--matrix", matrix0, "--registry", port, "--registry-manifest", proof,
        "--report", probe_out / "probe-receipt.json",
    )
    assert vr["verified"] is True and vr["probe_sha256"] == receipt["sha256"]

    # Tamper detection on receipt and registry
    bad_rec = deepcopy(receipt)
    bad_rec["write_ports"][1]["write_effective"] = True
    save(root / "bad-receipt.json", bad_rec)
    probe_cli(
        "verify", "--matrix", matrix0, "--registry", port, "--registry-manifest", proof,
        "--report", root / "bad-receipt.json", ok=False,
    )


def test_end_to_end_probed_modified_port_reaches_ready_for_cli_write(tmp_path, stage2):
    root = tmp_path
    _, reply0 = start(
        root,
        lambda **kw: stage2(source=SOURCE, deployment=DEPLOYED, **kw),
        export=False,
        bench=False,
    )
    transcript(root / "surface", reply0, "original")

    port = root / "engineering/ports.csv"
    port.write_text(
        HEADER
        + "modified,example.sil,global,In,demo.In,uint8\n"
        + "modified,example.sil,global,Overwritten,demo.Overwritten,uint8\n"
        + "output,example.sil,global,Out,demo.Out,int32\n",
        encoding="utf-8",
    )
    m0 = read(root / "matrix/matrix.json")
    proof0 = root / "proof0.json"
    save(proof0, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m0["model"],
                  "matrix_sha256": m0["integrity_sha256"], "sha256": hash_file(port)})

    scope0 = base(root) + ["--registry", port, "--registry-manifest", proof0, "--deployed-sbs", root / "rig.sbs"]
    save(root / "windows.json", {"candidate_refs": [
        {"path": "example.c", "sha256": hash_file(root / "src/example.c"), "line_start": 4, "line_end": 8}
    ]})
    proj_req = root / "shared"
    proj_args = ["project", *scope0[:4], *scope0[6:], "--windows", root / "windows.json"]
    context(proj_args, proj_req)
    context([*proj_args, "--request", proj_req, *transcript(proj_req, {
        "packet_id": read(proj_req / "packet.json")["packet_id"],
        "facts": [{"section": "module_map", "symbol": "TickImpl", "summary_ja": "Reads In.", "code_refs": [1]}],
        "gaps": [],
    }, "proj-1")], root / "project")

    trace_scope = scope0 + [
        "--project-context", root / "project/project.json",
        "--design", root / "design/packet.json",
        "--surface", root / "surface",
        "--surface-reply", root / "surface/reply.json",
        "--surface-receipt", root / "surface/wire.json",
    ]
    t1, t2 = root / "t1", root / "t2"
    cli("boundary_trace", "start", *trace_scope, "--out", t1)
    respond(t1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 8}, rid="bt-q1")
    cli("boundary_trace", "next", *trace_scope, "--previous", t1,
        "--reply", t1 / "reply.json", "--receipt", t1 / "wire.json", "--out", t2)
    transcript(t2, {
        "packet_id": read(t2 / "packet.json")["packet_id"],
        "status": "TRACE",
        "paths": [
            {"id": 1, "origin": "SOFTWARE_HOOK", "chain": [["F1", 6, "In"]], "endpoint": "In",
             "finding_ja": "Reads In.", "gap_ja": "Need probe."},
            {"id": 2, "origin": "OBSERVATION", "chain": [["F1", 7, "Out"]], "endpoint": "Out",
             "finding_ja": "Writes Out.", "gap_ja": "Need probe."},
        ],
    }, "bt-finish")
    trace_done = root / "trace-done"
    cli("boundary_trace", "next", *trace_scope, "--previous", t2,
        "--reply", t2 / "reply.json", "--receipt", t2 / "wire.json", "--out", trace_done)

    # Run modified_access audit on In and Overwritten
    mod_scope = trace_scope + ["--boundary-trace", trace_done / "trace.json", "--port-line", "2", "--port-line", "3"]
    ma1, ma2, ma_done = root / "ma1", root / "ma2", root / "ma-done"
    cli("modified_access", "start", *mod_scope, "--out", ma1)
    respond(ma1, "REQUEST", {"kind": "lines", "file": "F1", "start": 1, "end": 8}, rid="ma-q1")
    cli("modified_access", "next", *mod_scope, "--previous", ma1,
        "--reply", ma1 / "reply.json", "--receipt", ma1 / "wire.json", "--out", ma2)
    transcript(ma2, {
        "packet_id": read(ma2 / "packet.json")["packet_id"],
        "status": "ACCESS",
        "ports": [
            {"line": 2, "writes": [["F1", 1]], "reads": [["F1", 6]], "relation": "CANDIDATE",
             "finding_ja": "TickImplがInを読み出し。", "gap_ja": "実行時プローブ未実施。"},
            {"line": 3, "writes": [["F1", 2], ["F1", 5]], "reads": [], "relation": "UNRESOLVED",
             "finding_ja": "TickImplで毎周期上書き。", "gap_ja": "読出なし。"},
        ],
    }, "ma-finish")
    cli("modified_access", "next", *mod_scope, "--previous", ma2,
        "--reply", ma2 / "reply.json", "--receipt", ma2 / "wire.json", "--out", ma_done)

    # Run silver_probe (mock) -> produces capabilities.json
    raw_mock = root / "mock-raw.json"
    save(raw_mock, {
        "silver_stepsize": 0.001, "ticks": 50, "elapsed_sim_s": 0.25, "silver_version": "MockSilver 1.0",
        "write_results": {
            "demo.In": {
                "open_ok": True, "open_error": None, "baseline": 0, "after_baseline": 0,
                "trials": [
                    {"written": 1, "write_ok": True, "after_1_tick": 1, "after_step_ms": 1,
                     "held_all_ticks": True, "observed_reads": {"demo.Out": 0}},
                    {"written": 2, "write_ok": True, "after_1_tick": 2, "after_step_ms": 2,
                     "held_all_ticks": True, "observed_reads": {"demo.Out": 8}},
                ],
            },
            "demo.Overwritten": {
                "open_ok": True, "open_error": None, "baseline": 0, "after_baseline": 0,
                "trials": [
                    {"written": 1, "write_ok": True, "after_1_tick": 0, "after_step_ms": 0,
                     "held_all_ticks": False, "observed_reads": {"demo.Out": 0}},
                    {"written": 2, "write_ok": True, "after_1_tick": 0, "after_step_ms": 0,
                     "held_all_ticks": False, "observed_reads": {"demo.Out": 0}},
                ],
            },
        },
        "read_results": {
            "demo.Out": {"open_ok": True, "open_error": None, "baseline": 0, "after_baseline": 0},
        },
    })
    probe_dir = root / "probe"
    probe_cli(
        "probe", "--matrix", root / "matrix/matrix.json", "--model-dir", root, "--sil-name", "example.sil",
        "--registry", port, "--registry-manifest", proof0,
        "--write-line", "2", "--write-line", "3", "--read-line", "4",
        "--mock-results", raw_mock, "--scope-complete", "--out", probe_dir,
    )

    # Rebuild matrix with probed capabilities, bind current-bench, repack design
    matrix1_dir = root / "matrix1"
    cli("matrix", "build", "--objectives", root / "checked.json", "--evidence", root / "e.json",
        "--capabilities", probe_dir / "capabilities.json", "--code-root", root / "src",
        "--model-file", root / "example.sil", "--model-file", root / "rig.sbs", "--out", matrix1_dir)
    m1 = read(matrix1_dir / "matrix.json")
    assert m1["rows"][0]["testability"] == "TESTABLE"

    bench1 = root / "bench1.json"
    probe_cli("bind-bench", "--matrix", matrix1_dir / "matrix.json", "--capabilities", probe_dir / "capabilities.json",
              "--probe-receipt", probe_dir / "probe-receipt.json", "--out", bench1)

    design1_dir = root / "design1"
    cli("local_procedure", "pack", "--objectives", root / "checked.json", "--matrix", matrix1_dir / "matrix.json",
        "--code-root", root / "src", "--objective", "a", "--current-bench", bench1, "--out", design1_dir)
    design1 = read(design1_dir / "packet.json")

    # Sparse typed_lines manifests (demo [2] + target [2, 4]) — no complete_registry required
    for pid, fname, lines in [("demo", "sparse-design.json", [2, 4]), (2, "sparse-target.json", [2, 4])]:
        save(root / fname, {
            "schema": "sils-workflow.native-interface-evidence/1",
            "project_id": pid,
            "design_packet_id": design1["packet_id"],
            "files": [{"kind": "interface", "path": "ports.csv", "sha256": hash_file(port), "typed_lines": lines}],
        })

    # Re-create field_handoff + capture against rebuilt matrix1
    save(root / "matrix/matrix.json", m1)  # target() reads root/matrix/matrix.json
    capture_flags, _ = target(root, resources=True)

    surf_dir = root / "surf-probed"
    s_res = flow(
        "surface", "--design", design1_dir / "packet.json",
        "--interface-root", port.parent, "--interface-manifest", root / "sparse-design.json",
        "--matrix", matrix1_dir / "matrix.json",
        "--modified-access", ma_done / "modified-access.json",
        "--probe-receipt", probe_dir / "probe-receipt.json",
        "--out", surf_dir,
    )
    assert s_res["status"] == "NEEDS_SURFACE_RESPONSE"
    spkt = read(surf_dir / "packet.json")
    assert spkt["modify_current_scope"] is True
    assert "modified_proof_sha256" in spkt

    # Fresh surface reply binding In (record 1, modified) and Out (record 2, output)
    sreply = {
        "packet_id": spkt["packet_id"],
        "scope": "APPLICATION",
        "gaps": [],
        "inputs": [{"claim": 1, "kind": "SOFTWARE", "point": "demo.In", "level": "EXTERNAL_BOUNDARY",
                    "code_refs": [1], "value": "3", "unit": "V"}],
        "observations": [{"claim": 2, "point": "demo.Out", "code_refs": [1],
                          "timing": {"claim": 2, "kind": "WITHIN", "fragment": "10 ms 以内",
                                     "anchor": "demo.In の設定後"}}],
        "binding_needs": [
            {"role": "stimulus", "index": 1, "symbol": "In", "code_refs": [1], "record": 1, "form": None},
            {"role": "observation", "index": 1, "symbol": "Out", "code_refs": [1], "record": 2, "form": None},
        ],
    }
    nat_dir = root / "native-probed"
    n_res = flow(
        "native", "--design", design1_dir / "packet.json", "--surface", surf_dir,
        *transcript(surf_dir, sreply, "probed-a"),
        "--matrix", matrix1_dir / "matrix.json",
        "--interface-root", port.parent, "--interface-manifest", root / "sparse-target.json",
        *capture_flags,
        "--out", nat_dir,
    )
    assert n_res["status"] == "NEEDS_NATIVE_RESPONSE"
    assert n_res["modify_path"] == "CURRENT_ROLE_PROVED"
    assert n_res["capability"] == "ALL_LISTED_ROLES_PROVED"

    npkt = read(nat_dir / "packet.json")
    nreply = {
        "packet_id": npkt["packet_id"],
        "status": "NATIVE",
        "gaps": [],
        "basis": [{"no": 1, "design_claims": [1, 2], "oracle_claims": [2]}],
        "resources": {"const": [], "lib": [], "io": []},
        "steps_doc": {
            "input_signals": [["入力", "demo.In"]],
            "expected_signals": [["出力", "demo.Out"]],
            "steps": [{"no": 1, "inputs": ["3"], "expecteds": [">= 2"], "timing": "10 ms 以内"}],
        },
    }
    chk_dir = root / "checked-probed"
    c_res = flow(
        "check", "--native", nat_dir, "--capture", root / "before.json",
        *transcript(nat_dir, nreply, "probed-b"),
        "--out", chk_dir,
    )
    assert c_res["status"] == "READY_FOR_AUTHORIZED_CLI_WRITE" and c_res["case_patch"] is True

    # Fail-closed rejections:
    # 1. Selecting Overwritten (record for line 3, relation=UNRESOLVED and overwritten_by_dut=True) fails adjudication
    save(root / "bad-design.json", {
        "schema": "sils-workflow.native-interface-evidence/1",
        "project_id": "demo",
        "design_packet_id": design1["packet_id"],
        "files": [{"kind": "interface", "path": "ports.csv", "sha256": hash_file(port), "typed_lines": [3, 4]}],
    })
    bad_surf = root / "bad-surf"
    flow(
        "surface", "--design", design1_dir / "packet.json",
        "--interface-root", port.parent, "--interface-manifest", root / "bad-design.json",
        "--matrix", matrix1_dir / "matrix.json",
        "--modified-access", ma_done / "modified-access.json",
        "--probe-receipt", probe_dir / "probe-receipt.json",
        "--out", bad_surf,
    )
    bad_pkt = read(bad_surf / "packet.json")
    bad_reply = deepcopy(sreply)
    bad_reply["packet_id"] = bad_pkt["packet_id"]
    bad_reply["inputs"][0]["point"] = "Overwritten"
    bad_reply["binding_needs"][0]["symbol"] = "Overwritten"
    _, bad_b = native_surface.validate(bad_pkt, bad_reply, probed=read(bad_surf / "modified-proof.json"))
    assert bad_b["modify_path"]["state"] == "TRACE_NOT_MATCHED"
    assert bad_b["capability"] == "NOT_ALL_ROLES_PROVED"

    # 2. Without current bench attestation, adjudicated modify_path stops at MODIFY_PROBED_NEEDS_CURRENT_BENCH
    design_nobench_dir = root / "design-nobench"
    cli("local_procedure", "pack", "--objectives", root / "checked.json", "--matrix", matrix1_dir / "matrix.json",
        "--code-root", root / "src", "--objective", "a", "--out", design_nobench_dir)
    design_nb = read(design_nobench_dir / "packet.json")
    save(root / "nb-design.json", {
        "schema": "sils-workflow.native-interface-evidence/1",
        "project_id": "demo",
        "design_packet_id": design_nb["packet_id"],
        "files": [{"kind": "interface", "path": "ports.csv", "sha256": hash_file(port), "typed_lines": [2, 4]}],
    })
    nb_surf = root / "nb-surf"
    flow(
        "surface", "--design", design_nobench_dir / "packet.json",
        "--interface-root", port.parent, "--interface-manifest", root / "nb-design.json",
        "--matrix", matrix1_dir / "matrix.json",
        "--modified-access", ma_done / "modified-access.json",
        "--probe-receipt", probe_dir / "probe-receipt.json",
        "--out", nb_surf,
    )
    nb_pkt = read(nb_surf / "packet.json")
    assert "modify_current_scope" not in nb_pkt
    nb_reply = deepcopy(sreply)
    nb_reply["packet_id"] = nb_pkt["packet_id"]
    _, nb_b = native_surface.validate(nb_pkt, nb_reply, probed=read(nb_surf / "modified-proof.json"))
    assert nb_b["modify_path"]["state"] == "MODIFY_PROBED_NEEDS_CURRENT_BENCH"
    assert nb_b["capability"] == "NOT_ALL_ROLES_PROVED"

    # 3. Tampered modified-proof.json fails surface check
    mp = read(surf_dir / "modified-proof.json")
    mp["probe_sha256"] = "0" * 64
    save(surf_dir / "modified-proof.json", mp)
    cli("flow", "native", "--design", design1_dir / "packet.json", "--surface", surf_dir,
        "--reply", surf_dir / "reply.json", "--receipt", surf_dir / "wire.json",
        "--matrix", matrix1_dir / "matrix.json", "--out", root / "tampered-out", ok=False)
