"""Stage-4 CLI tests. All names, sources, runtime observations and receipts are fictional."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sils_workflow.evidence import digest

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    doc = {"filename": "sample.docx", "sha256": digest("doc"), "part": "word/document.xml"}
    model = {"id": "demo", "version": "2", "sha256": digest("model")}
    ctx = {"project_id": "demo", "code_revision": "rev-a", "source_scope_sha256": digest("src"), "model": model}
    head = {**ctx, "document_sha256": doc["sha256"]}
    ops = [
        {"index": 1, "operation": "SET", "path": "demo.input", "comparison": None,
         "value": "7", "unit": "1", "at_ms": "0"},
        {"index": 2, "operation": "CHECK", "path": "demo.output", "comparison": "EQ",
         "value": "7", "unit": "1", "at_ms": "10"}]
    row = {"objective_id": "obj:P1", "objective_sha256": digest("objective"), "trace_key": "demo-1",
           "status": "REVIEWABLE_DRAFT", "testability": "TESTABLE", "runnable": False, "purpose_ja": "出力を確認する。",
           "reason_codes": [], "source_refs": ["P1"],
           "code_refs": [{"path": "sample.c", "symbol": "tick", "line_start": 1,
                          "line_end": 3, "sha256": digest("code")}],
           "steps": [{**op, "field": "stimuli" if i == 0 else "expected", "ref": "P1",
                      "quote": "原文", "claim_evidence_ref": "bind", "evidence_ref": "cap",
                      "parameter_evidence_ref": "design", "timing_evidence_ref": "timing"}
                     for i, op in enumerate(ops)]}
    row["procedure_sha256"] = digest({**head, "row": row})
    bundle = {"schema": "sils-workflow.procedures/1", **ctx, "document": doc, "purpose": "review_only",
              "matrix_sha256": digest("matrix"), "rows": [row]}
    bundle["integrity_sha256"] = digest(bundle)
    pin = {**head, "matrix_sha256": bundle["matrix_sha256"], "objective_id": row["objective_id"],
           "objective_sha256": row["objective_sha256"], "procedure_sha256": row["procedure_sha256"],
           "run_id": "task-5", "attempt_id": "attempt-1", "test_id": "TC1", "formal_id": "case-1",
           "formal_revision": "review-2", "formal_steps_sha256": digest(ops)}
    binding = {"schema": "sils-workflow.execution-binding/1", "pin": copy.deepcopy(pin),
               "intent_review_ref": "design-review/8", "formal_snapshot_ref": "frozen-task/5#case",
               "formal_steps": ops}
    rcpt = {"schema": "sils-workflow.attempt-receipt/1", "pin": copy.deepcopy(pin),
            "run_receipt_ref": "attempt/1", "run_context_ref": "attempt/1#runtime-and-initial-state",
            "status": "FAILED", "observations": [
                {"index": 1, "operation": "SET", "path": "demo.input", "at_ms": "0", "unit": "1",
                 "observed": "7", "kind": "effective_write_readback", "outcome": "OK", "evidence_ref": "trace#1"},
                {"index": 2, "operation": "CHECK", "path": "demo.output", "at_ms": "10", "unit": "1",
                 "observed": "3", "kind": "observed_sample", "outcome": "FAIL", "evidence_ref": "trace#2"}]}
    binding.update(receipt_sha256=digest(rcpt), receipt_registration_ref="audit#registered-attempt")
    return bundle, binding, rcpt


class TriageCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.bundle, self.binding, self.rcpt = fixture()
        self.counter = 0

    def write(self, name, value):
        p = self.base / name
        p.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return p

    def call(self, *args, ok=True, out=None):
        self.counter += 1
        path = out or self.base / f"result-{self.counter}.json"
        res = subprocess.run([sys.executable, "-B", "-m", "sils_workflow.diagnosis", *map(str, args),
                              "--out", str(path)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        if not ok:
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertNotIn("Traceback", res.stderr)
            self.assertFalse(path.exists() and out is None)
            return
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(out["review_required"], True)
        self.assertIs(out["confirmed_root_cause"], False)
        return out

    def analyze(self, register=True, **kwargs):
        if register:
            self.binding["receipt_sha256"] = digest(self.rcpt)  # fixtures are separate, registered captures
        return self.call("analyze", "--procedures", self.write("p.json", self.bundle),
                         "--binding", self.write("b.json", self.binding),
                         "--receipt", self.write("r.json", self.rcpt), **kwargs)

    def update_formal(self):
        h = digest(self.binding["formal_steps"])
        self.rcpt["pin"]["formal_steps_sha256"] = self.binding["pin"]["formal_steps_sha256"] = h

    def reseal_row(self):
        row = self.bundle["rows"][0]
        ctx = {k: self.bundle[k] for k in ("project_id", "code_revision", "source_scope_sha256", "model")}
        row.pop("procedure_sha256")
        h = digest({**ctx, "document_sha256": self.bundle["document"]["sha256"], "row": row})
        row["procedure_sha256"] = self.binding["pin"]["procedure_sha256"] = self.rcpt["pin"]["procedure_sha256"] = h
        self.bundle.pop("integrity_sha256")
        self.bundle["integrity_sha256"] = digest(self.bundle)

    def test_code_candidate_with_effective_write_and_matching_formal_assertion(self):
        out = self.analyze()
        self.assertEqual(out["classification"], "CODE_CANDIDATE")
        self.assertEqual(out["failed_index"], 2)
        self.assertIn("trace#1", out["evidence_refs"])
        self.assertEqual(out["observed"], "3")
        self.assertEqual(out["code_refs"][0]["symbol"], "tick")
        self.assertEqual(out["input_sha256"]["receipt"], digest(self.rcpt))

    def test_procedure_candidate_only_if_observation_satisfies_reviewed_design(self):
        self.binding["formal_steps"][1].update(value="100")
        self.update_formal()
        self.rcpt["observations"][1]["observed"] = "7.0"
        self.assertEqual(self.analyze()["classification"], "PROCEDURE_CANDIDATE")
        self.rcpt["observations"][1]["observed"] = "0"
        self.assertEqual(self.analyze()["reason"], "FORMAL_AND_DESIGN_ASSERTIONS_BOTH_FAIL")

    def test_comparator_and_high_precision(self):
        self.bundle["rows"][0]["steps"][1].update(comparison="GT", value="0.0999999999999999999999999")
        self.reseal_row()
        self.binding["formal_steps"][1].update(comparison="GE", value="0.1000000000000000000000001")
        self.update_formal()
        self.rcpt["observations"][1]["observed"] = "0.1000000000000000000000000"
        self.assertEqual(self.analyze()["classification"], "PROCEDURE_CANDIDATE")

    def test_two_attempts_cannot_be_joined(self):
        for key in ("attempt_id", "run_id", "test_id", "formal_revision", "project_id", "matrix_sha256",
                    "objective_id", "document_sha256", "code_revision", "source_scope_sha256", "procedure_sha256"):
            with self.subTest(key=key):
                saved = self.rcpt["pin"][key]
                self.rcpt["pin"][key] = digest(key) if key.endswith("_sha256") else "other"
                self.assertEqual(self.analyze()["reason"], "EXECUTION_IDENTITY_MISMATCH")
                self.rcpt["pin"][key] = saved

    def test_mutually_agreeing_receipt_pins_still_checked_against_bundle(self):
        for key in ("document_sha256", "matrix_sha256", "procedure_sha256", "objective_sha256"):
            with self.subTest(key=key):
                self.bundle, self.binding, self.rcpt = fixture()
                self.binding["pin"][key] = self.rcpt["pin"][key] = digest("different")
                self.assertEqual(self.analyze()["classification"], "NEEDS_EVIDENCE")
        self.bundle, self.binding, self.rcpt = fixture()
        for a in (self.binding, self.rcpt):
            a["pin"]["model"]["sha256"] = digest("different model artifacts")
        self.assertEqual(self.analyze()["reason"], "PROCEDURE_CONTEXT_MISMATCH")

    def test_bound_row_and_formal_steps_have_independent_integrity_checks(self):
        self.bundle["rows"][0]["steps"][0]["value"] = "9"
        self.assertEqual(self.analyze()["reason"], "PROCEDURE_BUNDLE_DIGEST_MISMATCH")
        self.bundle.pop("integrity_sha256")
        self.bundle["integrity_sha256"] = digest(self.bundle)
        self.assertEqual(self.analyze()["reason"], "OBJECTIVE_OR_PROCEDURE_DIGEST_MISMATCH")
        self.bundle, self.binding, self.rcpt = fixture()
        self.binding["formal_steps"][0]["unit"] = "ms"
        self.assertEqual(self.analyze()["reason"], "FORMAL_STEPS_DIGEST_MISMATCH")

    def test_blocked_draft_cannot_produce_a_diagnosis(self):
        self.bundle["rows"][0]["status"] = "BLOCKED"
        self.reseal_row()
        self.assertEqual(self.analyze()["reason"], "NO_REVIEWABLE_INTENT")

    def test_write_request_is_not_effective_write_proof(self):
        self.rcpt["observations"][0].update(kind="write_requested")
        self.assertEqual(self.analyze()["reason"], "EFFECTIVE_STIMULUS_NOT_ESTABLISHED")
        self.rcpt["observations"].pop(0)
        self.assertEqual(self.analyze()["classification"], "NEEDS_EVIDENCE")

    def test_earlier_procedure_divergence_is_not_a_proven_cause(self):
        self.binding["formal_steps"][0]["value"] = self.rcpt["observations"][0]["observed"] = "13"
        self.update_formal()
        self.assertEqual(self.analyze()["reason"], "EARLIER_PROCEDURE_DIVERGENCE")

    def test_wrong_unit_sample_time_or_signal_is_not_comparable(self):
        for key, value in (("at_ms", "11"), ("unit", "V"), ("path", "other.out")):
            with self.subTest(key=key):
                self.bundle, self.binding, self.rcpt = fixture()
                self.rcpt["observations"][1][key] = value
                self.assertEqual(self.analyze()["reason"], "UNBOUND_OBSERVATION")

    def test_unreviewed_draft_or_context_is_not_code_evidence(self):
        for obj, field in ((self.rcpt, "run_context_ref"), (self.binding, "intent_review_ref"),
                           (self.binding, "formal_snapshot_ref"), (self.rcpt, "run_receipt_ref")):
            with self.subTest(field=field):
                prior = obj.pop(field)
                self.assertEqual(self.analyze()["classification"], "NEEDS_EVIDENCE")
                obj[field] = prior
        self.bundle["rows"][0]["code_refs"] = []
        self.reseal_row()
        self.assertEqual(self.analyze()["reason"], "NO_VERIFIED_CODE_ANCHOR")

    def test_aborted_before_execution_requires_attested_fatal_reason(self):
        self.rcpt.update(status="ABORTED", observations=[], startup_blocker={
            "kind": "runner_terminated_before_start", "phase": "BEFORE_EXECUTION", "code": "BLOCKING_LICENSE_DENIAL", "terminated_attempt": True,
            "evidence_ref": "event#fatal-before-start"})
        self.assertEqual(self.analyze()["classification"], "ENVIRONMENT_CANDIDATE")
        stop = self.rcpt["startup_blocker"]
        for key, value in (("phase", "AFTER_LOAD"), ("terminated_attempt", False), ("code", "INFO_LICENSE")):
            prior = stop[key]
            stop[key] = value
            self.assertEqual(self.analyze()["classification"], "NEEDS_EVIDENCE")
            stop[key] = prior
        self.rcpt["observations"].append({"log": "trace"})
        self.assertEqual(self.analyze()["classification"], "NEEDS_EVIDENCE")

    def test_modified_unregistered_or_merely_labelled_evidence_cannot_assign_blame(self):
        self.rcpt["observations"][0]["evidence_ref"] = "different"
        self.assertEqual(self.analyze(register=False)["reason"], "NO_MATCHING_REGISTERED_RECEIPT")
        self.binding["receipt_registration_ref"] = None
        self.assertEqual(self.analyze()["reason"], "NO_MATCHING_REGISTERED_RECEIPT")
        self.bundle, self.binding, self.rcpt = fixture()
        self.rcpt.update(observations=[], reported_cause="code", status="FAILED")
        self.assertEqual(self.analyze()["classification"], "NEEDS_EVIDENCE")

    def test_failed_guard_check_or_no_cited_stimulus_does_not_blame_code(self):
        self.bundle["rows"][0]["steps"][1]["field"] = "preconditions"
        self.reseal_row()
        self.assertEqual(self.analyze()["reason"], "FAILED_PREREQUISITE_NOT_OBJECTIVE_ASSERTION")
        self.bundle["rows"][0]["steps"][1]["field"] = "expected"
        self.bundle["rows"][0]["steps"][0]["field"] = "preconditions"
        self.reseal_row()
        self.assertEqual(self.analyze()["reason"], "NO_PRECEDING_VERIFIED_STIMULUS")

    def test_stderr_only_or_passing_run_never_triggers_diagnosis(self):
        self.rcpt.update(status="ABORTED", stderr="No such feature exists (optional).", observations=[])
        self.assertEqual(self.analyze()["reason"], "NO_FAILED_JUDGE_RECEIPT")
        self.rcpt["status"] = "PASSED"
        self.assertEqual(self.analyze()["classification"], "NEEDS_EVIDENCE")

    def test_contradictory_judge_never_blames_code(self):
        self.rcpt["observations"][1]["observed"] = "7"
        self.assertEqual(self.analyze()["reason"], "JUDGE_TRACE_CONTRADICTION")

    def test_bad_or_unsupported_inputs_fail_closed_without_overwriting(self):
        self.rcpt["observations"][1]["observed"] = "NaN"
        self.analyze(ok=False)
        self.bundle, self.binding, self.rcpt = fixture()
        self.binding["formal_steps"][1]["tolerance"] = "0.01"
        self.analyze(ok=False)
        self.bundle, self.binding, self.rcpt = fixture()
        out = self.base / "keep"
        out.write_text("keep")
        self.analyze(ok=False, out=out)
        self.assertEqual(out.read_text(), "keep")

    def test_native_task_report_exposes_checks_but_not_an_attribution(self):
        case = {"test_id": "tc", "steps": {"steps": [{"edited_after_run": True}]}, "latest_run": {
            "task_id": "T001", "test_id": "tc", "model": "model@v1", "status": "failed", "verdict": "FAIL",
            "error_events": [{"message": "optional license probe failed"}],
            "failed_checks": [{"step": 1, "target": "Out", "expected": "5", "observed": "7", "ok": False}],
            "jdgrslt": "private log contents"}}
        out = self.call("inspect-report", "--report", self.write("report.json", {"cases": [case]}), "--task-id", "T001")
        self.assertEqual(out["classification"], "NEEDS_EVIDENCE")
        self.assertEqual(out["failed_checks"][0]["observed"], "7")
        self.assertNotIn("private log contents", json.dumps(out))
        self.call("inspect-report", "--report", self.write("report.json", {"cases": [case, case]}),
                  "--task-id", "T001", ok=False)
