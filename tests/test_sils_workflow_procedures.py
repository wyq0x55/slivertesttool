"""Run the stages 2 and 3 command-line entry points on fictional Japanese evidence."""

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from sils_workflow.evidence import digest
from sils_workflow.procedures import literal, procedure_digest

ROOT = Path(__file__).resolve().parents[1]
IN = "時刻 0 ms に demo.In を 1 V に設定する。"
OUT = "時刻 10 ms に demo.Out が 2 V 以上であること。"


def save(p, x):
    p.write_text(json.dumps(x, ensure_ascii=False), encoding="utf-8")


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def cli(module, *args, ok=True):
    p = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "sils_workflow." + module, *map(str, args)],
                       cwd=ROOT, capture_output=True, timeout=30)
    assert (p.returncode == 0) is ok, p.stderr.decode("utf-8", errors="replace")
    return p


@pytest.fixture
def stage2(tmp_path):
    def make(input_text=IN, output_text=OUT, *, extra_guard=False, caps=True, source=None, deployment=None):
        src = tmp_path / "src"
        src.mkdir()
        (src / "example.c").write_text(source or "int In, Out;\nvoid tick(void) { Out = In; }\n", encoding="utf-8")
        model = tmp_path / "example.sil"
        model.write_bytes(b"demo model")
        more = []
        if deployment is not None:
            sbs = tmp_path / "rig.sbs"
            sbs.write_text(deployment, encoding="utf-8")
            more = ["--model-file", sbs]
        checked = tmp_path / "checked.json"
        item = {"id": "a", "requirement_id": None, "purpose_ja": "出力を確認する。",
                "purpose_evidence": [{"ref": "P1", "quote": "出力を確認する。"}],
                "source_refs": ["P1", "P2", "P3"], "conditions": [], "preconditions": [], "constraints": [],
                "stimuli": [{"ref": "P2", "quote": input_text}], "expected": [{"ref": "P3", "quote": output_text}],
                "interfaces": [], "references": [], "review_state": "TEXT_CHECKED", "issues": [], "text_findings": []}
        if extra_guard:
            item["conditions"] = [{"ref": "P1", "quote": "ガード成立時のみ"}]
        second = {**copy.deepcopy(item), "id": "b", "review_state": "DRAFT"}
        report = {"schema": "word-test-spec.ja-objectives/1", "language": "ja",
                  "document": {"filename": "example.docx", "sha256": hashlib.sha256(b"demo doc").hexdigest(),
                               "part": "word/document.xml"}, "coverage": {"source_gaps": []},
                  "objectives": [item, second], "dispositions": []}
        save(checked, report)
        init = tmp_path / "intake"
        cli("matrix", "init", "--objectives", checked, "--project-id", "demo", "--code-root", src,
            "--code-revision", "rev1", "--model-id", "model", "--model-version", "r1", "--model-file", model,
            *more, "--out", init)
        e, c = read(init / "evidence.json"), read(init / "capabilities.template.json")
        b = e["bindings"][0]
        b.update(reviewed=True, trace_key="demo-1")
        b["code_refs"] = [{"path": "example.c", "symbol": "Out", "line_start": 2,
                           "line_end": len(source.splitlines()) if source else 2,
                           "sha256": e["source_files"]["example.c"]}]
        for field, path, role, kind in [("stimuli", "demo.In", "stimulus", "runtime_write"),
                                        ("expected", "demo.Out", "observation", "runtime_read"),
                                        ("conditions", "demo.Guard", "observation", "runtime_read")]:
            for claim in item[field]:
                b["signal_links"].append({**claim, "field": field, "path": path, "role": role,
                                         "claim_evidence_ref": "fixture:mapping#" + field})
                c["signals"].append({"path": path, "role": role, "availability": "SUPPORTED", "evidence_kind": kind,
                                     "evidence_ref": "fixture:runtime#" + field})
        c["scope_complete"] = caps
        ep, cp = tmp_path / "e.json", tmp_path / "c.json"
        save(ep, e)
        save(cp, c)
        out = tmp_path / "matrix"
        cli("matrix", "build", "--objectives", checked, "--evidence", ep, "--capabilities", cp, "--code-root", src,
            "--model-file", model, *more, "--out", out)
        return checked, out / "matrix.json"
    return make


def build(base, pair, name="results", *flags, ok=True):
    destination = base / name
    cli("procedures", "build", "--objectives", pair[0], "--matrix", pair[1], "--out", destination,
        *flags, ok=ok)
    if not ok:
        assert not destination.exists()
        return None
    return read(destination / "procedures.json")


def test_real_cli_renders_japanese_steps_with_trace_and_no_execution(tmp_path, stage2):
    pair = stage2()
    m = read(pair[1])
    p = build(tmp_path, pair)
    a, b = p["rows"]
    assert p["schema"] == "sils-workflow.procedures/1"
    assert p["matrix_sha256"] == m["integrity_sha256"]
    assert p["integrity_sha256"] == digest({k: v for k, v in p.items() if k != "integrity_sha256"})
    assert a["procedure_sha256"] == procedure_digest(p, a)
    assert a["status"] == "REVIEWABLE_DRAFT" and a["runnable"] is False
    assert a["parameter_source"] == "EXACT_SOURCE_LITERALS"
    assert [s["operation"] for s in a["steps"]] == ["SET", "CHECK"]
    set_, check = a["steps"]
    assert (set_["path"], set_["value"], set_["unit"], set_["at_ms"], set_["comparison"]) == ("demo.In", "1", "V", "0", None)
    assert (check["path"], check["value"], check["unit"], check["at_ms"], check["comparison"]) == ("demo.Out", "2", "V", "10", "GE")
    assert check["quote"] == OUT and check["timing_evidence_ref"] == "P3"
    assert check["evidence_ref"] == "fixture:runtime#expected" and a["code_refs"][0]["line_start"] == 2
    assert b["status"] == "BLOCKED" and not b["steps"] and not b["instructions"]
    template = read(tmp_path / "results/parameters.template.json")
    assert len(template["rows"]) == 1 and not template["rows"][0]["reviewed"]
    rendered = (tmp_path / "results/procedures-ja.txt").read_text(encoding="utf-8-sig")
    assert "手順案・要レビュー" in rendered and "example.c:2-2" in rendered
    subset = build(tmp_path, pair, "partial", "--objective", "a")
    assert subset["selection"] == "selected" and subset["rows"] == [a]
    assert subset["integrity_sha256"] != p["integrity_sha256"]


@pytest.mark.parametrize("quote", [IN.replace("する。", "しない。"), "条件Xに限り、" + IN, IN + "その後戻す。",
                                  IN.replace(" 0 ms", "から 0 ms"), IN.replace(" 1 V", " 1～5 V"),
                                  IN.replace(" V ", " "), IN.replace(" 1 V", " 1 TBD"), IN.replace("demo.In", "demo.Other"),
                                  "x\n" + IN, IN.replace(" に設定する。", " に設定するとは限らない。")])
def test_exact_grammar_rejects_nonliteral_or_ambiguous_quotes(quote):
    assert literal({"field": "stimuli", "role": "stimulus", "path": "demo.In", "quote": quote, "ref": "P2"}, 1) is None


def test_unresolved_parameters_keep_cited_narrative_and_no_concrete_steps(tmp_path, stage2):
    pair = stage2(input_text="入力信号を設定する。")
    p = build(tmp_path, pair)
    a = p["rows"][0]
    assert a["status"] == "NEEDS_PARAMETERS" and not a["runnable"] and a["steps"] == []
    assert a["instructions"][0]["instruction_ja"].endswith("入力信号を設定する。")
    assert a["instructions"][0]["claim_evidence_ref"] and a["instructions"][0]["evidence_ref"]
    template = read(tmp_path / "results/parameters.template.json")
    r = template["rows"][0]
    r.update(reviewed=True, review_evidence_ref="fixture:human-review")
    r["parameters"][0].update(value="3", unit="V", at_ms="0", parameter_evidence_ref="fixture:input#amplitude",
                              timing_evidence_ref="fixture:clock#origin")
    plan = tmp_path / "plan.json"
    save(plan, template)
    x = build(tmp_path, pair, "second", "--plan", plan)["rows"][0]
    assert x["status"] == "REVIEWABLE_DRAFT" and not x["runnable"]
    assert x["parameter_source"] == "REVIEWED_PARAMETERS" and x["steps"][0]["value"] == "3"
    assert x["review_evidence_ref"] == r["review_evidence_ref"]
    r["parameters"][0]["unit"] = None
    save(plan, template)
    build(tmp_path, pair, "missing-unit", "--plan", plan, ok=False)
    r["parameters"][0]["unit"] = "V"
    r["parameters"][1]["value"] = "999"  # A human-provided scalar still cannot override an explicit source literal.
    save(plan, template)
    build(tmp_path, pair, "wrong-oracle", "--plan", plan, ok=False)


def test_guard_never_disappears_before_materialization(tmp_path, stage2):
    pair = stage2(extra_guard=True)
    p = build(tmp_path, pair)
    a = p["rows"][0]
    assert a["status"] == "NEEDS_PARAMETERS" and a["steps"] == []
    assert [s["field"] for s in a["instructions"]] == ["conditions", "stimuli", "expected"]
    plan = read(tmp_path / "results/parameters.template.json")
    r = plan["rows"][0]
    r.update(reviewed=True, review_evidence_ref="fixture:review")
    r["parameters"].pop(0)
    pp = tmp_path / "params.json"
    save(pp, plan)
    build(tmp_path, pair, "missing-guard", "--plan", pp, ok=False)
    r["reviewed"] = False
    save(pp, plan)
    assert build(tmp_path, pair, "unreviewed-guard", "--plan", pp)["rows"][0]["steps"] == []


@pytest.mark.parametrize("output_text", [OUT.replace("10 ms", "0 ms"), OUT.replace("10 ms", "-1 ms")])
def test_implicit_order_not_assumed(tmp_path, stage2, output_text):
    a = build(tmp_path, stage2(output_text=output_text))["rows"][0]
    assert a["status"] == "NEEDS_PARAMETERS" and not a["steps"]


def test_wrong_identity_or_recomputed_mixed_matrix_rejected(tmp_path, stage2):
    pair = stage2()
    obj = read(pair[0])
    good = read(pair[1])
    for idx, mutate in enumerate([
        lambda m: m.update(project_id="another"),  # no rehash
        lambda m: m["document"].update(sha256="f"*64),
        lambda m: m["rows"][0].update(objective_sha256="f"*64),
        lambda m: m["model"].update(sha256="e"*64),
        lambda m: m["rows"][0]["signal_refs"][1].update(evidence_kind="symbol_only"),
        lambda m: m["rows"][0]["signal_refs"][0].update(quote="not a cited claim"),
        lambda m: m["rows"][0].update(code_refs=[]),
        lambda m: m["rows"].pop(),
    ]):
        mixed = copy.deepcopy(good)
        mutate(mixed)
        if idx:
            mixed["integrity_sha256"] = digest({k: v for k, v in mixed.items() if k != "integrity_sha256"})
        save(pair[1], mixed)
        build(tmp_path, pair, "mixed-" + str(idx), ok=False)
    save(pair[1], good)
    obj["objectives"][0]["expected"][0]["quote"] = "changed"
    save(pair[0], obj)
    build(tmp_path, pair, "stale-document-row", ok=False)


def test_missing_capability_no_procedure_and_no_plan_override(tmp_path, stage2):
    pair = stage2(caps=False)
    p = build(tmp_path, pair)
    assert all(r["status"] == "BLOCKED" and not r["steps"] and not r["runnable"] for r in p["rows"])
    plan = read(tmp_path / "results/parameters.template.json")
    assert plan["rows"] == []
    m = read(pair[1])
    plan["rows"].append({"objective_id": "a", "objective_sha256": m["rows"][0]["objective_sha256"], "reviewed": True})
    pp = tmp_path / "params.json"
    save(pp, plan)
    build(tmp_path, pair, "blocked", "--plan", pp, ok=False)


def test_fresh_outputs_and_selected_ids_and_plan_pins(tmp_path, stage2):
    pair = stage2()
    out = build(tmp_path, pair)
    before = (tmp_path / "results/procedures.json").read_bytes()
    cli("procedures", "build", "--objectives", pair[0], "--matrix", pair[1], "--out", tmp_path / "results", ok=False)
    assert before == (tmp_path / "results/procedures.json").read_bytes()
    build(tmp_path, pair, "unknown", "--objective", "deleted-id", ok=False)
    plan = read(tmp_path / "results/parameters.template.json")
    pp = tmp_path / "p.json"
    plan["matrix_sha256"] = "0"*64
    save(pp, plan)
    build(tmp_path, pair, "old-plan", "--plan", pp, ok=False)
    plan["matrix_sha256"] = out["matrix_sha256"]
    plan["rows"][0]["objective_sha256"] = "1"*64
    save(pp, plan)
    build(tmp_path, pair, "old-row", "--plan", pp, ok=False)


def test_not_testable_keeps_documented_scope_and_no_steps(tmp_path, stage2):
    checked, _ = stage2()
    e, c = read(tmp_path / "e.json"), read(tmp_path / "c.json")
    c["signals"][0].update(availability="UNSUPPORTED", evidence_kind="documented_limitation")
    c["exclusions"] = [{"document_sha256": e["document_sha256"], "objective_id": "a",
                        "objective_sha256": e["bindings"][0]["objective_sha256"], "code_revision": e["code_revision"],
                        "source_scope_sha256": e["source_scope_sha256"], "reason": "Requires physical sensor",
                        "evidence_ref": "fixture:model-scope#sensor"}]
    save(tmp_path / "c.json", c)
    out = tmp_path / "explicit-exclusion"
    cli("matrix", "build", "--objectives", checked, "--evidence", tmp_path / "e.json",
        "--capabilities", tmp_path / "c.json", "--code-root", tmp_path / "src",
        "--model-file", tmp_path / "example.sil", "--out", out)
    a = build(tmp_path, (checked, out / "matrix.json"))["rows"][0]
    assert a["status"] == "BLOCKED" and a["testability"] == "NOT_TESTABLE"
    assert not a["steps"] and a["exclusion"]["evidence_ref"] == "fixture:model-scope#sensor"
    assert "Requires physical sensor" in (tmp_path / "results/procedures-ja.txt").read_text(encoding="utf-8-sig")


def test_parameter_values_bounds_and_proofs_are_required(tmp_path, stage2):
    pair = stage2(input_text="入力を設定する。")
    build(tmp_path, pair)
    base = read(tmp_path / "results/parameters.template.json")
    base["rows"][0].update(reviewed=True, review_evidence_ref="r#scope")
    base["rows"][0]["parameters"][0].update(value="1", unit="V", at_ms="0",
                                           parameter_evidence_ref="r#value", timing_evidence_ref="r#timing")
    pp = tmp_path / "plan.json"
    for i, edit in enumerate([{"value": "NaN"}, {"value": True}, {"value": "1 or 2"}, {"unit": "TBD"},
                              {"at_ms": None}, {"at_ms": "-1"}, {"timing_evidence_ref": ""},
                              {"comparison": "EQ"}, {"mapping_index": 0}, {"operation": "RUN"}]):
        plan = copy.deepcopy(base)
        plan["rows"][0]["parameters"][0].update(edit)
        save(pp, plan)
        build(tmp_path, pair, "bad-" + str(i), "--plan", pp, ok=False)


def test_review_candidate_digest_binds_header_and_exact_row_for_receipts(tmp_path, stage2):
    p = build(tmp_path, stage2())
    row = p["rows"][0].copy()
    actual = row.pop("procedure_sha256")
    payload = {"project_id": p["project_id"], "document_sha256": p["document"]["sha256"],
               "code_revision": p["code_revision"], "source_scope_sha256": p["source_scope_sha256"],
               "model": p["model"], "row": row}
    assert actual == hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                              separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    row["steps"][1]["at_ms"] = "11"
    assert digest(payload) != actual
    assert procedure_digest({**p, "model": {**p["model"], "version": "changed"}}, p["rows"][0]) != actual
