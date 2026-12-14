"""Fictional local-model transcripts for the discovery stage; no model, network or Silver."""

import json
from copy import deepcopy

import pytest

from sils_workflow.evidence import digest, hash_file
from test_sils_flow import flow, second, start, target, transcript
from test_sils_workflow_procedures import cli, read, save, stage2


def walk(scope, out, previous=None, *, ok=True):
    cmd = ["next", "--previous", previous, "--reply", previous / "reply.json",
           "--receipt", previous / "wire.json"] if previous else ["start"]
    result = cli("evidence_walk", *cmd, *scope, "--out", out, ok=ok)
    assert b"demo." not in result.stdout + result.stderr and b"dispatch" not in result.stdout + result.stderr
    if not ok:
        assert not out.exists()
        return None
    summary = json.loads(result.stdout)
    assert summary["platform_writes"] == summary["sbs_writes"] == 0 and summary["run"] is False
    return summary


def respond(folder, status, *rows, rid="fixture-walk", **updates):
    reply = {"packet_id": read(folder / "packet.json")["packet_id"], "status": status, "note": "根拠を確認。",
             "requests": [], "anchors": [], "gaps": []}
    reply[{"REQUEST": "requests", "FINISH": "anchors", "UNRESOLVED": "gaps"}[status]] = list(rows)
    reply.update(updates)
    transcript(folder, reply, rid)


def base(tmp):
    return ["--objectives", tmp / "checked.json", "--matrix", tmp / "matrix/matrix.json",
            "--objective", "a", "--code-root", tmp / "src", "--evidence", tmp / "e.json"]


def lines(file="F1", start=1, end=20):
    return {"kind": "lines", "file": file, "start": start, "end": end}


def anchor(file="F1", line=1, quote="int In", **extra):
    return {"file": file, "line": line, "quote": quote, **extra}


def packed(root, scope, final, out="design", *, ok=True):
    cli("local_procedure", "pack", *scope, "--walk", final / "walk.json", "--out", root / out, ok=ok)
    return read(root / out / "packet.json") if ok else None


def deployment(root, stage2):
    checked, _ = stage2(input_text="外部の入力を印加。", output_text="仕様値を満たすこと。")
    src, target_sbs, model = root / "src", root / "current.sbs", root / "example.sil"
    (src / "dispatch.c").write_text(
        "enum Slot { RUN = 1 };\n#define SELECT(t) t[RUN]\n"
        "static void (*const dispatch[2][1])(void) = {{0},{tick}};\n"
        "void loop(void) { SELECT(dispatch)[0](); }\n", "utf-8")
    target_sbs.write_text("replace(current, endpoint);\n", "utf-8")
    flags = ["--objectives", checked, "--code-root", src, "--model-file", model, "--model-file", target_sbs]
    evidence = root / "new/evidence.json"
    cli("matrix", "init", *flags, "--project-id", "demo", "--model-id", "test", "--model-version", "r2",
        "--code-revision", "two", "--out", root / "new")
    cli("matrix", "build", *flags, "--evidence", evidence, "--out", root / "built")
    matrix = root / "built/matrix.json"
    m = read(matrix)
    assert not m["rows"][0]["code_candidates"]
    ref, ports, proof = root / "sample.sbs", root / "ports.csv", root / "ports.json"
    ref.write_text("modify module=private_name, scope=old, source_symbol=old, native_path=old, "
                   "type=uint8, direction=input;", "utf-8")
    ports.write_text("direction,module,scope,source_symbol,native_path,type\n"
                     "modified,ctrl,main,In,demo.port,int\noutput,other,loop,In,demo.port,int\n", "utf-8")
    save(proof, {"schema": "sils-workflow.walk-registry/1", "project_id": "demo", "model": m["model"],
                 "matrix_sha256": m["integrity_sha256"], "sha256": hash_file(ports)})
    return ["--objectives", checked, "--matrix", matrix, "--objective", "a", "--code-root", src,
            "--evidence", evidence, "--registry", ports, "--registry-manifest", proof,
            "--deployed-sbs", target_sbs, "--sbs-shape", ref]


def test_indirect_lookup_is_literal_and_only_selected_c_windows_reach_design(tmp_path, stage2):
    root = tmp_path
    scope = deployment(root, stage2)
    a, b, c, done = (root / name for name in ("a", "b", "c", "done"))
    assert walk(scope, a)["status"] == "NEEDS_WALK_RESPONSE"
    first = read(a / "packet.json")
    assert first["catalogue"] == {"F1": "dispatch.c", "F2": "example.c"}
    assert first["reference_shape"]["forms"] and "private_name" not in (a / "prompt.txt").read_text("utf-8")
    assert set(first["excerpts"]) == {"R"} and "demo.port" not in str(first)
    respond(a, "REQUEST", {"kind": "symbol", "text": "tick"}, {"kind": "ports", "text": "demo.port"}, lines("D"))
    walk(scope, b, a)
    packet = read(b / "packet.json")
    assert packet["results"][0]["matches"] == [["F1", 3], ["F2", 2]]
    assert packet["results"][1]["matches"] == [["R", 2], ["R", 3]]
    assert packet["chain_sha256"] == digest(read(b / "state.json")["history"])
    respond(b, "REQUEST", lines(), {"kind": "symbol", "text": "tic"}, rid="walk-b")
    walk(scope, c, b)
    assert read(c / "packet.json")["results"][1]["matches"] == []
    respond(c, "FINISH", anchor("F1", 2, "#define"), anchor("F1", 4, "SELECT(dispatch)", start=1, end=4),
            anchor("F1", 3, "dispatch"), anchor("F2", 2, "Out = In"), anchor("D", 1, "replace"),
            anchor("R", 2, "modified"), rid="walk-c")
    assert walk(scope, done, c)["candidate_windows"] == 4
    report = read(done / "walk.json")
    design = packed(root, scope, done)
    assert design["evidence_walk"]["report_sha256"] == digest(report)
    assert design["evidence_walk"]["lexical_suggestions_omitted"] == 0
    assert [x["basis"] for x in design["code"]] == ["candidate", "candidate"]
    assert "dispatch[2][1]" in design["code"][0]["excerpt"]
    assert all(s not in str(design) for s in ("private_name", "demo.port", "replace(current", "根拠を確認。"))
    assert not design["known_signals"] and not design["mappings"] and design["testability"] == "NEEDS_EVIDENCE"
    flow("surface", "--design", root / "design/packet.json", "--out", root / "surface")
    surface = read(root / "surface/packet.json")
    assert surface["code"] == design["code"] and not surface["target_exports"] and not surface["current_role_evidence"]
    for file in ("current.sbs", "ports.csv", "sample.sbs", "src/example.c"):
        p = root / file
        data = p.read_bytes()
        p.write_bytes(data + b"\n")
        packed(root, scope, done, "stale", ok=False)
        p.write_bytes(data)
    (root / "src/new.c").write_bytes(b"")
    packed(root, scope, done, "expanded", ok=False)


def test_walk_preserves_confirmed_code_and_requires_separate_surface_and_native_calls(tmp_path, stage2):
    root = tmp_path
    args, reply = start(root, stage2)
    original = read(root / "design/packet.json")
    scope = base(root)
    a, b, done = root / "a", root / "b", root / "done"
    walk(scope, a)
    respond(a, "REQUEST", lines())
    walk(scope, b, a)
    respond(b, "FINISH", anchor(), rid="walk-b")
    walk(scope, done, b)
    augmented = packed(root, [*scope, "--current-bench", root / "observed.json"], done, "expanded")
    assert augmented["code"][0] == original["code"][0] and augmented["code"][1]["basis"] == "candidate"
    for k in ("source_pins", "mappings", "testability", "stage2_testability", "known_signals", "claims"):
        assert augmented[k] == original[k]
    design = root / "expanded/packet.json"
    for name in ("design-ports.json", "target-ports.json"):
        save(root / name, dict(read(root / name), design_packet_id=augmented["packet_id"]))
    first = root / "walk-surface"
    flow("surface", "--design", design, "--interface-root", root / "engineering",
         "--interface-manifest", root / "design-ports.json", "--out", first)
    reply["packet_id"] = read(first / "packet.json")["packet_id"]
    args[2], args[4] = design, first
    capture, _ = target(root)
    cli("flow", *args, *capture, *transcript(first, reply, "walk-b"), "--out", root / "failed", ok=False)
    result = flow(*args, *capture, *transcript(first, reply, "a-current"), "--out", root / "native")
    assert result["status"] == "NEEDS_NATIVE_RESPONSE"
    check, answer = second(root)
    cli("flow", *check, *transcript(root / "native", answer, "fixture-walk"), "--out", root / "reuse", ok=False)
    assert flow(*check, *transcript(root / "native", answer, "b-current"), "--out", root / "checked")["case_patch"]



def test_model_windows_replace_unreviewed_lexical_noise_but_leave_source_matrix_unchanged(tmp_path, stage2):
    root = tmp_path
    checked, _ = stage2()
    scope = base(root)
    # Use the initial unreviewed manifest and produce a fresh matrix, not a resealed edited one.
    scope[scope.index("--evidence") + 1] = root / "intake/evidence.json"
    scope[scope.index("--matrix") + 1] = root / "raw/matrix.json"
    cli("matrix", "build", "--objectives", checked, "--code-root", root / "src",
        "--evidence", root / "intake/evidence.json", "--out", root / "raw")
    matrix = read(root / "raw/matrix.json")
    original = matrix["rows"][0]["code_candidates"]
    assert len(original) > 1
    a, b, done = root / "a", root / "b", root / "done"
    walk(scope, a)
    respond(a, "REQUEST", lines())
    walk(scope, b, a)
    respond(b, "FINISH", anchor(line=2, quote="Out = In"), rid="selection")
    walk(scope, done, b)
    counts = cli("local_procedure", "pack", *scope, "--walk", done / "walk.json", "--out", root / "design")
    assert json.loads(counts.stdout)["lexical_suggestions_omitted"] == len(original)
    design = read(root / "design/packet.json")
    assert len(design["code"]) == 1 and design["code"][0]["line_start"] == 2
    assert design["code"][0]["basis"] == "candidate"
    assert read(root / "raw/matrix.json") == matrix


def test_untrusted_queries_citations_and_past_responses_fail_closed(tmp_path, stage2):
    root = tmp_path
    stage2()
    scope = base(root)
    a, b, done = root / "a", root / "b", root / "done"
    walk(scope, a)
    for query in (lines("../dispatch.c"), lines(end=81), lines(start=True), lines("R"),
                  {"kind": "symbol", "text": "dispatch.*"}, {"kind": "shell", "text": "x"},
                  {"kind": "files", "text": "", "offset": -1}, dict(lines(), path="example.c")):
        respond(a, "REQUEST", query)
        walk(scope, b, a, ok=False)
    respond(a, "REQUEST", lines(end=1))
    walk(scope, b, a)
    for bad in (anchor(quote="wrong"), anchor(line=2, quote="Out = In"), anchor(line=True),
                anchor(file="D"), anchor(start=1, end=2), dict(anchor(), path="../dispatch.c")):
        respond(b, "FINISH", bad, rid="next")
        walk(scope, done, b, ok=False)
    respond(b, "FINISH", anchor())  # reuse an earlier wire identity
    walk(scope, done, b, ok=False)
    respond(b, "FINISH", anchor(), rid="next")
    wire = read(b / "wire.json")
    for change in ({"observed_at": "2025-01-01T00:00:00Z"}, {"provider": "other"}, {"tool_calls": 1},
                   {"local_route_verified": False}, {"thinking": "low"}, {"response_model": "another-model"}):
        save(b / "wire.json", dict(wire, **change))
        walk(scope, done, b, ok=False)
    save(b / "wire.json", wire)
    walk(scope, done, b)
    report = read(done / "walk.json")
    for key in ("past", "selection", "scope"):
        changed = deepcopy(report)
        if key == "past":
            row = changed["history"][0]
            row["reply"]["note"] = "書き換え"
            row["receipt"]["reply_sha256"] = digest(row["reply"])
            changed["chain_sha256"] = digest(changed["history"])
        elif key == "selection":
            changed["candidate_refs"][0]["line_end"] = 2
        else:
            changed["context_sha256"] = "0" * 64
        save(done / "walk.json", changed)
        packed(root, scope, done, "tamper", ok=False)
    save(done / "walk.json", report)
    (b / "prompt.txt").write_bytes((b / "prompt.txt").read_bytes() + b" ")
    walk(scope, root / "drift", b, ok=False)
    other = [x if x != "a" else "b" for x in scope]
    packed(root, other, done, "other", ok=False)


def test_missing_proof_no_progress_and_limits_never_become_selection(tmp_path, stage2):
    root = tmp_path
    stage2()
    scope = base(root)
    a, b = root / "a", root / "b"
    walk(scope, a)
    respond(a, "REQUEST", lines())
    walk(scope, b, a)
    respond(b, "REQUEST", lines(end=2), rid="repeat")
    result = walk(scope, root / "repeat", b)
    assert result["stop_reason"] == "NO_NEW_EVIDENCE"
    respond(b, "UNRESOLVED", "実行周期の根拠が不足", anchors=[anchor()], rid="missing")
    assert walk(scope, root / "missing", b)["stop_reason"] == "MODEL_GAPS"
    prev = a
    for i in range(6):
        respond(prev, "REQUEST", {"kind": "symbol", "text": f"missing_{i}"}, rid=str(i))
        dest = root / str(i)
        summary = walk(scope, dest, prev)
        prev = dest
    assert summary["stop_reason"] == "ROUND_LIMIT"
    for stop in (root / "missing", root / "repeat", prev):
        report = read(stop / "walk.json")
        assert report["status"] == "UNRESOLVED" and not report["candidate_refs"]
        assert not (stop / "prompt.txt").exists() and not (stop / "case.patch.json").exists()
        packed(root, scope, stop, "blocked", ok=False)


def test_deployment_and_reference_are_not_interchangeable(tmp_path, stage2):
    root = tmp_path
    scope = deployment(root, stage2)
    proof = root / "ports.json"
    manifest = read(proof)
    for extra in ({"model": dict(manifest["model"], version="foreign")}, {"project_id": "foreign"},
                  {"matrix_sha256": "f" * 64}):
        save(proof, dict(manifest, **extra))
        walk(scope, root / "foreign", ok=False)
    save(proof, manifest)
    wrong = list(scope)
    wrong[wrong.index("--deployed-sbs") + 1] = root / "sample.sbs"
    walk(wrong, root / "foreign", ok=False)
    wrong = list(scope)
    wrong[wrong.index("--sbs-shape") + 1] = root / "current.sbs"
    walk(wrong, root / "foreign", ok=False)
    # Excess text stops before releasing a partially clipped proof.
    ports = root / "ports.csv"
    ports.write_bytes(ports.read_bytes() + b"in,rig,main,X,large," + b"x" * (50 * 1024))
    save(proof, dict(manifest, sha256=hash_file(ports)))
    walk(scope, root / "a")
    respond(root / "a", "REQUEST", {"kind": "ports", "text": "large"})
    assert walk(scope, root / "limit", root / "a")["stop_reason"] == "CONTEXT_LIMIT"
