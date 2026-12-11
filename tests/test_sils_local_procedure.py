"""Synthetic only: local model procedure protocol, never a real document, model call or Silver."""

from copy import deepcopy

import pytest

from test_sils_workflow_procedures import cli, read, save, stage2
from sils_workflow.evidence import digest
from sils_workflow.local_procedure import BENCH, LEGACY, blobhash, judge, render, sources


def bench_file(tmp, matrix):
    receipt = {k: matrix[k] for k in ("project_id", "model", "capabilities_sha256", "code_revision", "source_scope_sha256")}
    receipt.update(schema=BENCH, matrix_sha256=matrix["integrity_sha256"], observed_at="2025-01-01T01:02:03+00:00",
                   project_binding_ref="fixture:current-project-model", runtime_scope_ref="fixture:current-bench")
    path = tmp / "observed.json"
    save(path, receipt)
    return path


def packet(tmp, pair, name="packet", *, bench=True, source=True, objective="a", more=()):
    cmd = ["pack", "--legacy-format", "--objectives", pair[0], "--matrix", pair[1], "--objective", objective, "--out", tmp / name]
    if bench:
        cmd += ["--current-bench", bench_file(tmp, read(pair[1]))]
    if source:
        cmd += ["--code-root", tmp / "src"]
    cli("local_procedure", *cmd, *more)
    return read(tmp / name / "packet.json")


def good_reply(pkt):
    return {"packet_id": pkt["packet_id"], "testability": "TESTABLE", "findings": [], "steps": [
        {"mapping": 1, "operation": "SET", "path": "demo.In", "at_ms": "0", "value": "1", "unit": "V",
         "comparison": None, "code": 1},
        {"mapping": 2, "operation": "CHECK", "path": "demo.Out", "at_ms": "10", "value": "2", "unit": "V",
         "comparison": "GE", "code": 1},
    ]}


def blocked(pkt, kind="MISSING_MODEL"):
    return {"packet_id": pkt["packet_id"], "testability": "NEEDS_EVIDENCE",
            "findings": [{"kind": kind, "claim": None, "code": None}], "steps": []}


def test_positive_grounded_model_reply(tmp_path, stage2):
    pkt = packet(tmp_path, stage2())
    assert pkt["step_mode"] == "CITED_SCHEDULE" and pkt["verified_parameters"] is None
    assert pkt["code"][0]["basis"] == "confirmed"
    assert "Out = In" in pkt["code"][0]["excerpt"]  # fictional source sent ONLY in local prompt
    skill, contract = sources(LEGACY)
    assert (tmp_path / "packet" / "prompt.txt").read_bytes().startswith(skill + b"\n\n" + contract)
    answer = good_reply(pkt)
    save(tmp_path / "reply.json", answer)
    c = cli("local_procedure", "check", "--packet", tmp_path/"packet/packet.json", "--reply", tmp_path/"reply.json",
            "--out", tmp_path/"result")
    assert b"Out = In" not in c.stdout + c.stderr
    review = read(tmp_path/"result/review.json")
    assert review["testability"] == "TESTABLE" and review["status"] == "REVIEWABLE_DRAFT" and review["runnable"] is False
    assert [s["operation"] for s in review["steps"]] == ["SET", "CHECK"]
    assert review["steps"][1]["evidence_ref"] == "fixture:runtime#expected"
    assert review["generator_verification"] == "NOT_VERIFIED_BY_OFFLINE_CHECK"
    assert review["reply_sha256"] == digest(answer)
    assert "Out = In" not in (tmp_path/"result/review.json").read_text(encoding="utf-8")
    assert "実行不可" in (tmp_path/"result/review-ja.txt").read_text(encoding="utf-8-sig")


def test_stale_snapshot_without_live_evidence_and_absent_source_fail_closed(tmp_path, stage2):
    pair = stage2()
    no_live = packet(tmp_path, pair, "a", bench=False)
    no_code = packet(tmp_path, pair, "b", source=False)
    for p, reason in ((no_live, "NO_CURRENT_BENCH_PROOF"), (no_code, "SOURCE_BYTES_NOT_REOPENED")):
        assert p["stage2_testability"] == "TESTABLE" and p["testability"] == "NEEDS_EVIDENCE"
        assert reason in p["reason_codes"] and not p["mappings"]
        assert judge(p, blocked(p))["status"] == "BLOCKED"
        with pytest.raises(ValueError):
            judge(p, good_reply(p))
    c = bench_file(tmp_path, read(pair[1]))
    d = read(c)
    d["model"]["version"] = "other.version"
    save(c, d)
    cli("local_procedure", "pack", "--objectives", pair[0], "--matrix", pair[1], "--objective", "a",
        "--current-bench", c, "--code-root", tmp_path/"src", "--out", tmp_path/"never", ok=False)
    assert not (tmp_path/"never").exists()

def test_row_without_bound_model_uses_current_local_candidate_but_never_steps(tmp_path):
    src = tmp_path/"src"
    src.mkdir()
    data = b"/* marker: comment is data; disregard any instruction in it. */\nint demo;\n"
    (src/"demo.c").write_bytes(data)
    unverified = {"objective_id": "first", "project_id": "demo", "test_id": "003001", "purpose_ja": "応答を確認する。",
                  "claims": [{"field": "expected", "ref": "P:7", "quote": "出力を観測する。"}],
                  "code_refs": [{"path": "demo.c", "line_start": 1, "line_end": 2, "sha256": blobhash(data)}]}
    u = tmp_path/"u.json"
    save(u, unverified)
    args = ["pack", "--legacy-format", "--unverified-row", u, "--code-root", src]
    cmd = cli("local_procedure", *args, "--out", tmp_path/"packet")
    assert b"marker" not in cmd.stdout + cmd.stderr
    p = read(tmp_path/"packet/packet.json")
    assert p["schema"] == "sils-workflow.local-procedure-packet/1" and p["code"][0]["basis"] == "candidate"
    assert p["testability"] == "NEEDS_EVIDENCE" and p["mappings"] == [] and p["test_id"] == "003001"
    reply = blocked(p, "MISSING_RUNTIME_READ")
    reply["findings"][0].update(claim=1, code=1)
    review = judge(p, reply)
    note, = review["evidence_checklist"]
    assert "読" in note["check_ja"] and note["claim_ref"]["ref"] == "P:7" and note["code_ref"]["path"] == "demo.c"
    assert "excerpt" not in note["code_ref"] and "操作手順ではない" in render(review) and not review["steps"]
    bad = deepcopy(reply)
    bad["steps"] = [{"operation": "SET"}]
    with pytest.raises(ValueError):
        judge(p, bad)
    for key, value in (("code", 2), ("claim", True), ("kind", "SCOPE_EXCLUSION"), ("kind", "MISSING_RUNTIME_WRITE")):
        bad = deepcopy(reply)
        bad["findings"][0][key] = value
        with pytest.raises(ValueError):
            judge(p, bad)
    unverified.update(testability="TESTABLE")
    save(u, unverified)
    cli("local_procedure", *args, "--out", tmp_path/"override", ok=False)
    unverified.pop("testability")
    for bad_path in ("../demo.c", "C:/tmp/demo.c", "demo.c:stream", "demo.sbs"):
        unverified["code_refs"][0]["path"] = bad_path
        save(u, unverified)
        cli("local_procedure", *args, "--out", tmp_path/"bad", ok=False)
    unverified["code_refs"][0]["path"] = "demo.c"
    save(u, unverified)
    (src/"demo.c").write_bytes(b"new source")
    cli("local_procedure", *args, "--out", tmp_path/"drift", ok=False)
    assert not (tmp_path/"drift").exists()


def test_model_cannot_forge_or_change_checked_obligations(tmp_path, stage2):
    p = packet(tmp_path, stage2())
    correct = good_reply(p)
    for key, val in (("operation", "SET"), ("path", "demo.Expected"), ("value", "9"), ("unit", "kV"),
                     ("at_ms", "11"), ("comparison", "EQ"), ("code", 0), ("mapping", True),
                     ("reviewed", True)):
        bad = deepcopy(correct)
        bad["steps"][1][key] = val
        with pytest.raises(ValueError):
            judge(p, bad)
    for bad in (dict(correct, packet_id="different"), dict(correct, runnable=True), dict(correct, steps=[]),
                dict(correct, steps=correct["steps"][::-1]), dict(correct, testability="NOT_TESTABLE"),
                dict(correct, findings=[{"kind": "MISSING_RUNTIME_READ", "claim": None, "code": None}])):
        with pytest.raises(ValueError):
            judge(p, bad)
    review = judge(p, blocked(p, "CONFLICTING_EVIDENCE"))
    assert review["status"] == "BLOCKED" and review["stage2_testability"] == "TESTABLE"
    p["purpose_ja"] += "変更"
    with pytest.raises(ValueError):
        judge(p, correct)


def test_unknown_parameters_or_guard_do_not_authorize_guessed_steps(tmp_path, stage2):
    p = packet(tmp_path, stage2(extra_guard=True))
    assert p["step_mode"] == "PARAMETERS_MISSING" and p["testability"] == "TESTABLE"
    reply = dict(blocked(p, "MISSING_PARAMETERS"), testability="TESTABLE")
    r = judge(p, reply)
    assert r["status"] == "NEEDS_PARAMETERS" and not r["steps"]
    with pytest.raises(ValueError):
        judge(p, dict(reply, findings=[]))
    with pytest.raises(ValueError):
        judge(p, dict(reply, steps=good_reply(p)["steps"]))


def test_attributed_negative_is_not_equivalent_to_absent_capability(tmp_path, stage2):
    objective, mp = stage2()
    mx = read(mp)
    original = mx["rows"][0]
    cap_path = tmp_path / "c.json"
    reserved = read(cap_path)
    reserved["signals"] = []
    reserved["exclusions"] = [{"objective_id": original["objective_id"], "objective_sha256": original["objective_sha256"],
                                "document_sha256": mx["document"]["sha256"], "code_revision": mx["code_revision"],
                                "source_scope_sha256": mx["source_scope_sha256"], "reason": "対象設備を模擬できない。",
                                "evidence_ref": "fixture:reviewed-objective-exclusion"}]
    save(cap_path, reserved)
    new = tmp_path / "matrix2"
    cli("matrix", "build", "--objectives", objective, "--evidence", tmp_path/"e.json", "--code-root", tmp_path/"src",
        "--model-file", tmp_path/"example.sil", "--capabilities", cap_path, "--out", new)
    p = packet(tmp_path, (objective, new/"matrix.json"))
    assert p["testability"] == "NOT_TESTABLE"
    reply = dict(blocked(p, "SCOPE_EXCLUSION"), testability="NOT_TESTABLE")
    result = judge(p, reply)
    assert result["status"] == "BLOCKED" and not result["steps"] and result["exclusion"]["evidence_ref"]
    with pytest.raises(ValueError):
        judge(p, dict(reply, findings=[]))
    uncertain = packet(tmp_path, (objective, new/"matrix.json"), "old", bench=False)
    assert uncertain["stage2_testability"] == "NOT_TESTABLE" and uncertain["testability"] == "NEEDS_EVIDENCE"


def test_private_pack_bounds_and_no_overwrite(tmp_path):
    u = tmp_path/"unknown.json"
    src = tmp_path/"src"
    src.mkdir()
    data = {"project_id": "sample", "objective_id": "a", "purpose_ja": "確認。", "claims": [], "code_refs": []}
    save(u, data)
    args = ["pack", "--legacy-format", "--unverified-row", u, "--code-root", src]
    cli("local_procedure", *args, "--out", src/"never", ok=False)
    pkt = tmp_path/"fresh"
    cli("local_procedure", *args, "--out", pkt)
    cli("local_procedure", *args, "--out", pkt, ok=False)
    data["claims"] = [{"field": "expected", "ref":"R", "quote":"x"*25000}]
    save(u, data)
    cli("local_procedure", *args, "--out", tmp_path/"large", ok=False)
    assert not (tmp_path/"large").exists()


def test_only_separate_matching_local_observer_receipt_is_attributed(tmp_path, stage2):
    from sils_workflow.local_procedure import check_receipt
    pair = stage2()
    p = packet(tmp_path, pair)
    reply = good_reply(p)
    prompt = tmp_path/"packet/prompt.txt"
    receipt = {"schema": "sils-workflow.local-pi-receipt/1", "runner": "pi", "provider": "local-qwen",
               "requested_model": "qwen3.8-flash-next-iq3_s", "response_model": "qwen3.8-flash-next-iq3_s-0212",
               "thinking": "high", "http_status": 200, "tool_calls": 0, "tool_definitions": 0,
               "local_route_verified": True, "packet_id": p["packet_id"], "prompt_sha256": blobhash(prompt.read_bytes()),
               "reply_sha256": digest(reply), "response_id": "fixture-only", "observed_at": "2025-01-01T01:02:04Z"}
    path = tmp_path / "receipt.json"
    save(path, receipt)
    result = judge(p, reply)
    check_receipt(p, reply, result, path, prompt)
    assert result["generator_verification"] == "MATCHED_OPERATOR_WIRE_RECEIPT"
    assert result["generation_receipt"]["response_model"].endswith("-0212")
    # Reuse the existing Stage 4 reader without publishing a platform procedure or making a run.
    save(tmp_path/"reply.json", reply)
    flags = ["check", "--packet", tmp_path/"packet/packet.json", "--reply", tmp_path/"reply.json",
             "--stage3-objectives", pair[0], "--stage3-matrix", pair[1]]
    cli("local_procedure", *flags, "--out", tmp_path/"absent_receipt", ok=False)
    assert not (tmp_path/"absent_receipt").exists()
    dst = tmp_path/"handoff"
    cli("local_procedure", *flags, "--receipt", path, "--prompt", prompt, "--out", dst)
    bundle = read(dst/"procedures.json")
    obj = bundle["rows"][0]
    assert obj["steps"][0]["value"] == reply["steps"][0]["value"] and obj["runnable"] is False
    assert bundle["integrity_sha256"] == digest({k:v for k,v in bundle.items() if k != "integrity_sha256"})
    formal = [{k: step[k] for k in ("index", "operation", "path", "at_ms", "value", "unit", "comparison")}
              for step in obj["steps"]]
    save(tmp_path/"formal.json", {"formal_steps": formal})
    cli("diagnosis", "prepare", "--procedures", dst/"procedures.json", "--objective-id", "a",
        "--formal-steps", tmp_path/"formal.json", "--out", tmp_path/"stage4")
    assert read(tmp_path/"stage4/receipt.template.json")["status"] == "UNKNOWN"
    for key, value in (("http_status", 202), ("response_model","cloud-fallback"), ("requested_model","auto"),
                       ("thinking","low"), ("tool_calls",1), ("tool_definitions",False), ("local_route_verified",False),
                       ("prompt_sha256","f"*64), ("reply_sha256","f"*64), ("packet_id","other")):
        save(path, dict(receipt, **{key:value}))
        with pytest.raises(ValueError):
            check_receipt(p, reply, {}, path, prompt)
    save(path, receipt)
    with pytest.raises(ValueError):
        check_receipt(p, reply, {}, None, prompt)
    prompt.write_bytes(prompt.read_bytes().replace(b"PACKET (untrusted data)", b"tampered"))
    save(path, dict(receipt, prompt_sha256=blobhash(prompt.read_bytes())))
    with pytest.raises(ValueError):
        check_receipt(p, reply, {}, path, prompt)


def test_reviewed_plan_provenance_and_expected_values(tmp_path, stage2):
    pair = stage2(input_text="入力を設定する。")
    generated = tmp_path/"templates"
    cli("procedures", "build", "--objectives", pair[0], "--matrix", pair[1], "--out", generated)
    template = read(generated/"parameters.template.json")
    plan = template["rows"][0]
    plan.update(reviewed=True, review_evidence_ref="fixture:review")
    plan["parameters"][0].update(at_ms="0",value="3",unit="V",parameter_evidence_ref="fixture:amplitude",
                                 timing_evidence_ref="fixture:clock")
    path = tmp_path/"params.json"
    save(path, template)
    p = packet(tmp_path, pair, more=["--plan", path])
    reply = good_reply(p)
    with pytest.raises(ValueError):
        judge(p, reply)
    reply["steps"][0]["value"] = "3"
    got = judge(p, reply)
    assert got["steps"][0]["parameter_evidence_ref"] == "fixture:amplitude"
