"""Fictional scene batches; synthesized local receipt fixtures, never model calls."""

import json
from copy import deepcopy

import pytest

from sils_workflow import batch_review as batch
from sils_workflow import native_procedure as native
from sils_workflow.evidence import digest
from test_sils_flow import transcript
from test_sils_review import sample
from test_sils_workflow_procedures import cli, read, save


def identify(packet):
    packet["packet_id"] = digest({k: v for k, v in packet.items() if k != "packet_id"})
    return packet


def group(sample, count=2):
    p, r = sample
    cases = [identify(dict(deepcopy(p), objective_id=f"case-{n}", design_packet_id=digest({"id": n}),
                           test_id=f"TC-{n:03d}")) for n in range(count)]
    return cases, [dict(deepcopy(r), packet_id=c["packet_id"]) for c in cases]


def test_context_maps_remain_case_local(sample):
    cases, _ = group(sample)
    for n, case in enumerate(cases):
        case["context_candidates"] = {"project_sha256": "a" * 64, "implementation_sha256": digest(n)}
        identify(case)
    assert batch.expand(batch.assemble(cases, "shared")) == cases
    cases[1]["context_candidates"]["project_sha256"] = "b" * 64
    identify(cases[1])
    with pytest.raises(native.NativeCheckError, match="different project contexts"):
        batch.assemble(cases, "shared")


def request(tmp_path, cases):
    args = []
    for i, c in enumerate(cases):
        file = tmp_path / f"case-{i}.json"
        save(file, c)
        args.extend(["--case", file])
    root = tmp_path / "request"
    cli("batch_review", "pack", *args, "--scene-id", "voltage", "--out", root)
    return root


def check(root, rows, out, *, ok=True):
    receipt = transcript(root, {"packet_id": read(root / "packet.json")["packet_id"], "rows": rows}, "mock-group")
    return cli("batch_review", "check", "--packet", root / "packet.json", "--prompt", root / "prompt.txt",
               *receipt, "--out", out, ok=ok)


def shared(row):
    row["steps_doc"]["steps"][0]["expecteds"] = [">= LIMIT"]
    row["resources"]["const"] = [{"values": {"const_name": "LIMIT", "const_value": "2"},
                                  "design_claims": [2], "code_refs": []}]
    row["resources"]["lib"] = [{"values": {"lib_func": "Check", "lib_name": "確認", "lib_value": "表示確認",
                                            "lib_stb": row["steps_doc"], "isinit": False},
                                "basis": row["basis"], "code_refs": [1], "design_claims": [1, 2]}]
    row["steps_doc"] = {"input_signals": [], "expected_signals": [],
                        "steps": [{"no": 1, "inputs": [], "expecteds": [], "subroutine": "Check"}]}


def test_batch_one_wire_receipt_shared_dependency_closure_and_private_replay(tmp_path, sample):
    cases, rows = group(sample)
    root, out = request(tmp_path, cases), tmp_path / "archive"
    packet = read(root / "packet.json")
    assert len(packet["code"]) == len(packet["interface_evidence"]) == 1
    assert batch.expand(packet) == cases
    assert (root / "prompt.txt").stat().st_size < 2 * (tmp_path / "prompt/prompt.txt").stat().st_size
    for row in rows:
        shared(row)
    for sheet, entries in rows[1]["resources"].items():
        for entry in entries:
            entry["reuse"] = native.key_for(sheet, entry.pop("values"))
    result = check(root, rows, out)
    info = json.loads(result.stdout)
    assert b"lab.drive" not in result.stdout + result.stderr
    assert info["candidates"] == 2 and info["status"] == "REVIEW_ONLY"
    assert info["resources"] == {"const": 1, "lib": 1, "io": 2}
    assert info["platform_writes"] == 0 and info["execution"] == "NOT_RUN"
    assert not list(out.rglob("*patch*"))
    replayed, index, reviews = batch.replay(out)
    assert packet == replayed
    assert index["resources"]["lib"]["Check"]["objective_ids"] == ["case-0", "case-1"]
    assert reviews["case-1"]["generation_receipt"] == read(root / "wire.json")
    assert reviews["case-1"]["raw_row_sha256"] == digest(rows[1])
    assert reviews["case-1"]["candidate"]["resources"] == rows[0]["resources"]
    assert not reviews["case-1"]["authorized"]
    with pytest.raises(ValueError):
        native.sealed(reviews["case-1"], native.READY)
    cli("batch_review", "retry", "--checked", out, "--out", tmp_path / "forbidden", ok=False)
    with pytest.raises(ValueError):
        batch.evaluate(packet, read(root / "reply.json"), read(root / "wire.json"), batch.prompt_for(packet) + b" ")
    wire = read(root / "wire.json")
    for changed in ({"thinking": "low"}, {"tool_calls": 1}, {"response_model": "other"}, {"reply_sha256": "0"*64}):
        with pytest.raises(ValueError):
            batch.evaluate(packet, read(root / "reply.json"), dict(wire, **changed), batch.prompt_for(packet))
    # A valid caller still cannot reuse a constant/library with foreign citations.
    rows[1]["resources"]["const"][0]["design_claims"] = [1]
    checked = tmp_path / "second"
    assert json.loads(check(root, rows, checked).stdout)["candidates"] == 1
    assert read(checked / "index.json")["rows"][1]["status"] == "INVALID"


def test_incomplete_duplicate_missing_and_invalid_do_not_discard_good_case(tmp_path, sample):
    cases, rows = group(sample, 6)
    root, out = request(tmp_path, cases), tmp_path / "out"
    rows[1]["steps_doc"]["steps"][0]["inputs"] = ["7"]
    rows[2]["steps_doc"]["steps"][0]["expecteds"] = [None]
    rows[3].update(steps_doc=None, basis=[], resources={k: [] for k in native.SHEETS}, gaps=["NO_PORT"])
    report = json.loads(check(root, [*rows[:5], rows[4]], out).stdout)
    assert report["retryable"] == 5 and report["candidates"] == 2 and report["status"] == "PARTIAL"
    packet, index, reviews = batch.replay(out)
    assert [r["retry_reason"] for r in index["rows"]] == [
        None, "INVALID", "INCOMPLETE", "UNRESOLVED", "DUPLICATE", "MISSING"]
    assert set(reviews) == {"case-0", "case-2", "case-3"}
    target = out / cases[0]["packet_id"] / "review.json"
    original = target.read_bytes()
    retry = tmp_path / "retry"
    cli("batch_review", "retry", "--checked", out, "--objective", "case-0", "--out", retry, ok=False)
    cli("batch_review", "retry", "--checked", out, "--objective", "case-1", "--out", retry)
    followup = read(retry / "packet.json")
    assert batch.expand(followup) == [cases[1]]
    assert followup["retry_of"]["index_sha256"] == index["sha256"]
    assert followup["retry_of"]["issues"] == {"case-1": "INVALID"}
    assert set(followup["retry_of"]["checks"]) == {"case-1"}
    second = tmp_path / "second"
    check(retry, [rows[1]], second)
    cli("batch_review", "retry", "--checked", second, "--out", tmp_path / "third", ok=False)
    assert target.read_bytes() == original
    check(root, [rows[0]], out, ok=False)  # no overwrite
    target.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        batch.replay(out)
    cli("batch_review", "retry", "--checked", out, "--out", tmp_path / "edited", ok=False)
    assert target.read_text("utf-8") == "{}"


def test_batch_bounds_and_snapshot_guards(sample):
    cases, _ = group(sample, 9)
    for invalid in (cases, cases[:1], [cases[0]] * 2):
        with pytest.raises(ValueError):
            batch.assemble(invalid, "scene")
    for wrong in ({"project_id": "other"}, {"test_id": cases[0]["test_id"]},
                  {"source_pins": {}}, {"contract_sha256": "a" * 64}):
        with pytest.raises(ValueError):
            batch.assemble([cases[0], identify(dict(cases[1], **wrong))], "scene")
    first = batch.assemble(cases[:8], "scene")
    first["code"][0]["excerpt"] += "!"
    with pytest.raises(ValueError):
        batch.expand(identify(first))
    cases[1]["code"][0]["sha256"] = "b" * 64
    with pytest.raises(ValueError):
        batch.assemble([cases[0], identify(cases[1])], "scene")


def test_independent_units_enum_ordinal_limits_and_wrong_implementation_oracle(sample):
    cases, rows = group(sample)
    p, row = cases[0], rows[0]
    empty = {k: {} for k in native.SHEETS}
    path = "lab.drive"
    record = {"native_path": path, "role": "stimulus", "method": "calibrated external input",
              "interface_sha256": p["interface_evidence"][0]["sha256"], "enum": {}, "unit": "V",
              "review_ref": "physical-input-review"}
    baseline = dict(schema=batch.BASELINE, project_id=p["project_id"], source_pins_sha256=digest(None), roles=[record])
    assert batch.expand(batch.assemble(cases, "voltage", baseline)) == cases
    with pytest.raises(ValueError):
        batch.assemble(cases, "voltage", dict(baseline, roles=[dict(record, interface_sha256="c"*64)]))
    batch.validate_row(p, row, empty, {path: record})
    for change in ({"unit": "mV"}, {"role": "observation"}):
        with pytest.raises(ValueError):
            batch.validate_row(p, row, empty, {path: dict(record, **change)})
    wrong = deepcopy(row)
    wrong["steps_doc"]["steps"][0]["expecteds"] = [">= 6"]  # code is not the specification
    with pytest.raises(ValueError):
        batch.validate_row(p, wrong, empty, {})
    p["claims"][0]["quote"] = "Drive を ON に設定する。"
    row["packet_id"] = identify(p)["packet_id"]
    row["assumptions"] = [{"no": 1, "claim": 1, "code_refs": [1], "hypothesis": "ON の仮符号",
                           "verify": "端子の符号を照合"}]
    correct = dict(record, unit=None, enum={"ON": 4, "OFF": 0})
    assert batch.validate_row(p, row, empty, {path: correct})[1]["tentative_inputs"] == 1
    for invalid in ({}, {path: dict(correct, enum={"OFF": 4, "ON": 0})}):
        with pytest.raises(ValueError):
            batch.validate_row(p, row, empty, invalid)
    p["interface_evidence"][0]["excerpt"] = p["interface_evidence"][0]["excerpt"].replace(",int32,M", ",bool,M")
    row["packet_id"] = identify(p)["packet_id"]
    with pytest.raises(ValueError):
        batch.validate_row(p, row, empty, {path: correct})


def test_cross_case_permutation_and_retry_keep_local_scope(tmp_path, sample):
    cases, rows = group(sample, 3)
    cases[1]["code"].insert(0, dict(cases[0]["code"][0], path="other.c", excerpt="fixture_only"))
    cases[1]["code"][1]["id"] = 2
    rows[1]["packet_id"] = identify(cases[1])["packet_id"]
    root, out = request(tmp_path, cases), tmp_path / "archive"
    # A foreign response never fills a missing row, even in the right position.
    check(root, [rows[2], dict(rows[1], packet_id="b" * 64), rows[0]], out)
    packet, index, reviews = batch.replay(out)
    assert batch.expand(packet) == cases
    assert list(reviews) == ["case-0", "case-2"]
    assert index["unmatched"] == 1 and index["rows"][1]["status"] == "MISSING"
    retry = tmp_path / "retry"
    cli("batch_review", "retry", "--checked", out, "--out", retry)
    assert batch.expand(read(retry / "packet.json")) == [cases[1]]
    rows[1]["resources"]["io"][0]["code_refs"] = [2]
    check(retry, [rows[1]], tmp_path / "repaired")
    assert batch.replay(tmp_path / "repaired")[1]["rows"][0]["retry_reason"] is None


def test_csv_units_checked_even_without_modify_or_manual_profile(sample):
    cases, rows = group(sample)
    case = cases[0]
    table = case["interface_evidence"][0]
    table["excerpt"] = table["excerpt"].replace(",M,", ",input,").replace("design_name", "design_name,unit")
    table["excerpt"] = table["excerpt"].replace(",Drive\n", ",Drive,V\n")
    table["excerpt"] += ",mV"
    rows[0]["packet_id"] = identify(case)["packet_id"]
    with pytest.raises(ValueError, match="unit mismatch"):
        batch.validate_row(case, rows[0], {k: {} for k in native.SHEETS}, {})
