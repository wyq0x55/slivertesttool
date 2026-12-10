"""Offline SILS failure triage. Outputs review candidates, never a confirmed cause."""

from __future__ import annotations

import argparse
import operator
import re
import sys
from decimal import Decimal
from pathlib import Path

from .evidence import digest, dump, load, need, objects, sha, text
from .matrix import fresh_output, model_id
from .procedures import SCHEMA as PROCEDURES, procedure_digest

REPORT = "sils-workflow.diagnosis/1"
BINDING = "sils-workflow.execution-binding/1"
RECEIPT = "sils-workflow.attempt-receipt/1"
CONTEXT = ("project_id", "document_sha256", "code_revision", "source_scope_sha256", "model")
ATTEMPT = ("matrix_sha256", "objective_id", "objective_sha256", "procedure_sha256", "run_id",
          "attempt_id", "test_id", "formal_id", "formal_revision", "formal_steps_sha256")
OPS = ("index", "operation", "path", "comparison", "value", "unit", "at_ms")
COMPARE = {"EQ": operator.eq, "NE": operator.ne, "LT": operator.lt, "LE": operator.le,
           "GT": operator.gt, "GE": operator.ge}
STARTUP = {"MODEL_ARTIFACT_UNAVAILABLE", "RUNNER_UNAVAILABLE", "BLOCKING_LICENSE_DENIAL"}
NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def outcome(category, reason, refs=(), **info):
    return {"schema": REPORT, "classification": category, "reason": reason,
            "confirmed_root_cause": False, "review_required": True,
            "evidence_refs": list(dict.fromkeys(refs)), **info}


def number(value):
    need(isinstance(value, str) and len(value) <= 128 and NUMBER.fullmatch(value),
         "expected finite decimal string, without an exponent")
    return Decimal(value)


def plan(steps, *, projection=False):
    result = []
    for i, raw in enumerate(objects(steps, "procedure steps"), 1):
        need(projection or set(raw) == set(OPS), "unsupported formal step semantics")
        need(all(k in raw for k in OPS), "missing procedure step fields")
        s = {k: raw[k] for k in OPS}
        need(type(s["index"]) is int and s["index"] == i, "steps must start at 1 and be contiguous")
        text(s["path"], "path")
        text(s["unit"], "unit")
        need(number(s["at_ms"]) >= 0 and (not result or number(s["at_ms"]) > number(result[-1]["at_ms"])),
             "invalid or out-of-order simulation time")
        number(s["value"])
        need((s["operation"] == "SET" and s["comparison"] is None) or
             (s["operation"] == "CHECK" and isinstance(s["comparison"], str) and s["comparison"] in COMPARE), "unsupported operation/comparison")
        result.append(s)
    need(result and any(s["operation"] == "CHECK" for s in result), "no planned check")
    return result


def pins(value):
    need(isinstance(value, dict) and set(value) == set(CONTEXT + ATTEMPT), "incomplete execution pins")
    for k in CONTEXT + ATTEMPT:
        if k == "model":
            model_id(value[k])
        elif k.endswith("_sha256"):
            sha(value[k], k)
        else:
            text(value[k], k)
    return value


def attest(obj, key):
    v = obj.get(key)
    return v if isinstance(v, str) and v.strip() else None


def analyze(bundle, binding, receipt):
    need(bundle.get("schema") == PROCEDURES and binding.get("schema") == BINDING
         and receipt.get("schema") == RECEIPT, "unexpected artifact schema")
    pin, actual = pins(binding.get("pin")), pins(receipt.get("pin"))
    info = {"run_id": actual["run_id"], "attempt_id": actual["attempt_id"],
            "objective_id": actual["objective_id"], "procedure_sha256": actual["procedure_sha256"],
            "input_sha256": {"procedures": digest(bundle), "binding": digest(binding), "receipt": digest(receipt)}}

    def decision(kind, why, *refs, **details):
        return outcome(kind, why, (r for r in refs if r), **info, **details)

    def unknown(why, *refs, **details):
        return decision("NEEDS_EVIDENCE", why, *refs, **details)

    if pin != actual:
        return unknown("EXECUTION_IDENTITY_MISMATCH", mismatched=[k for k in pin if pin[k] != actual[k]])
    need(isinstance(bundle.get("document"), dict), "invalid procedure document pin")
    header = {k: bundle.get(k) for k in CONTEXT}
    header["document_sha256"] = bundle["document"].get("sha256")
    if any(header[k] != pin[k] for k in CONTEXT) or bundle.get("matrix_sha256") != pin["matrix_sha256"]:
        return unknown("PROCEDURE_CONTEXT_MISMATCH")
    if bundle.get("integrity_sha256") != digest({k: v for k, v in bundle.items() if k != "integrity_sha256"}):
        return unknown("PROCEDURE_BUNDLE_DIGEST_MISMATCH")
    matches = [r for r in objects(bundle.get("rows"), "procedure rows") if r.get("objective_id") == pin["objective_id"]]
    if len(matches) != 1:
        return unknown("MISSING_OR_DUPLICATE_OBJECTIVE")
    row = matches[0]
    expected_hash = procedure_digest(bundle, row)
    if (pin["objective_sha256"] != row.get("objective_sha256") or
            pin["procedure_sha256"] != row.get("procedure_sha256") or pin["procedure_sha256"] != expected_hash):
        return unknown("OBJECTIVE_OR_PROCEDURE_DIGEST_MISMATCH")
    if (row.get("status") != "REVIEWABLE_DRAFT" or row.get("runnable") is not False
            or row.get("testability") != "TESTABLE" or bundle.get("purpose") != "review_only"):
        return unknown("NO_REVIEWABLE_INTENT")
    if not all(attest(binding, k) for k in ("intent_review_ref", "formal_snapshot_ref")):
        return unknown("NO_INDEPENDENT_REVIEW_OR_FORMAL_SNAPSHOT")
    if not attest(binding, "receipt_registration_ref") or binding.get("receipt_sha256") != digest(receipt):
        return unknown("NO_MATCHING_REGISTERED_RECEIPT")
    if not attest(receipt, "run_receipt_ref"):
        return unknown("NO_ATTEMPT_RECEIPT")
    refs = [binding["intent_review_ref"], binding["formal_snapshot_ref"], binding["receipt_registration_ref"],
            receipt["run_receipt_ref"]]
    intent, frozen = plan(row.get("steps"), projection=True), plan(binding.get("formal_steps"))
    if digest(frozen) != pin["formal_steps_sha256"]:
        return unknown("FORMAL_STEPS_DIGEST_MISMATCH")
    status, stop = receipt.get("status"), receipt.get("startup_blocker")
    need(status in ("PASSED", "FAILED", "ABORTED", "UNKNOWN"), "unknown attempt status")
    facts = objects(receipt.get("observations"), "observations")
    if stop is not None:
        need(isinstance(stop, dict), "invalid startup evidence")
        if (status == "ABORTED" and not facts and stop.get("phase") == "BEFORE_EXECUTION"
                and stop.get("kind") == "runner_terminated_before_start"
                and isinstance(stop.get("code"), str) and stop["code"] in STARTUP and stop.get("terminated_attempt") is True
                and attest(stop, "evidence_ref")):
            return decision("ENVIRONMENT_CANDIDATE", stop["code"], *refs, stop["evidence_ref"])
        return unknown("INCONSISTENT_OR_INCOMPLETE_STARTUP_EVIDENCE", *refs)
    if status != "FAILED":
        return unknown("NO_FAILED_JUDGE_RECEIPT", *refs)
    if not attest(receipt, "run_context_ref"):
        return unknown("MISSING_RUNTIME_CONTEXT_VERIFICATION", *refs)
    refs.append(receipt["run_context_ref"])
    if not facts or len(facts) > min(len(intent), len(frozen)):
        return unknown("MISSING_OR_UNALIGNED_EVIDENCE_PREFIX", *refs)
    for i, f in enumerate(facts):
        formal, design = frozen[i], intent[i]
        # Compare only the executed prefix and never treat the judge's close time as sample time.
        ref = attest(f, "evidence_ref")
        if (not ref or type(f.get("index")) is not int or f["index"] != i + 1 or
                any(f.get(k) != formal[k] for k in ("path", "unit", "operation")) or
                number(f.get("at_ms")) != number(formal["at_ms"])):
            return unknown("UNBOUND_OBSERVATION", *refs, failed_index=i + 1)
        refs.append(ref)
        captured, expected = number(f.get("observed")), number(formal["value"])
        if formal["operation"] == "SET":
            if f.get("kind") != "effective_write_readback" or f.get("outcome") != "OK" or captured != expected:
                return unknown("EFFECTIVE_STIMULUS_NOT_ESTABLISHED", *refs, failed_index=i + 1)
        else:
            if f.get("kind") != "observed_sample" or f.get("outcome") not in ("OK", "FAIL"):
                return unknown("UNVERIFIED_SAMPLE", *refs, failed_index=i + 1)
            passed = COMPARE[formal["comparison"]](captured, expected)
            if passed != (f["outcome"] == "OK"):
                return unknown("JUDGE_TRACE_CONTRADICTION", *refs, failed_index=i + 1)
            if not passed:
                if i != len(facts) - 1:
                    return unknown("UNALIGNED_FIRST_FAILURE", *refs, failed_index=i + 1)
                if row["steps"][i].get("field") != "expected":
                    return unknown("FAILED_PREREQUISITE_NOT_OBJECTIVE_ASSERTION", *refs, failed_index=i + 1)
                if not same_point(formal, design):
                    return unknown("NONCOMPARABLE_ASSERTION_CONTEXT", *refs, failed_index=i + 1)
                if not same_expectation(formal, design):
                    if COMPARE[design["comparison"]](captured, number(design["value"])):
                        return decision("PROCEDURE_CANDIDATE", "FORMAL_ASSERTION_REJECTS_DESIGN_VALID_SAMPLE",
                                        *refs, failed_index=i + 1, observed=f["observed"])
                    return unknown("FORMAL_AND_DESIGN_ASSERTIONS_BOTH_FAIL", *refs, failed_index=i + 1)
                if not any(s["operation"] == "SET" and s.get("field") == "stimuli" for s in row["steps"][:i]):
                    return unknown("NO_PRECEDING_VERIFIED_STIMULUS", *refs, failed_index=i + 1)
                if not objects(row.get("code_refs", []), "code refs"):
                    return unknown("NO_VERIFIED_CODE_ANCHOR", *refs, failed_index=i + 1)
                return decision("CODE_CANDIDATE", "VERIFIED_INPUTS_AND_ASSERTION_OUTPUT_MISMATCH",
                                *refs, failed_index=i + 1, observed=f["observed"],
                                code_refs=row.get("code_refs", []))
        if not same_point(formal, design) or not same_expectation(formal, design):
            return unknown("EARLIER_PROCEDURE_DIVERGENCE", *refs, failed_index=i + 1)
    return unknown("NO_FAILED_ASSERTION_IN_CAPTURE", *refs)


def same_point(a, b):
    return (all(a[k] == b[k] for k in ("operation", "path", "unit"))
            and number(a["at_ms"]) == number(b["at_ms"]))


def same_expectation(a, b):
    return a["comparison"] == b["comparison"] and number(a["value"]) == number(b["value"])


def prepare(args):
    """Print what is known from design separately from what only the executor can attest."""
    bundle, captured = load(args.procedures), load(args.formal_steps)
    need(bundle.get("schema") == PROCEDURES and bundle.get("purpose") == "review_only",
         "expected the stage-3 review bundle")
    integrity = digest({k: v for k, v in bundle.items() if k != "integrity_sha256"})
    need(bundle.get("integrity_sha256") == integrity, "invalid stage-3 bundle integrity")
    rows = [r for r in objects(bundle.get("rows"), "procedure rows") if r.get("objective_id") == args.objective_id]
    need(len(rows) == 1 and rows[0].get("status") == "REVIEWABLE_DRAFT" and rows[0].get("runnable") is False
         and rows[0].get("testability") == "TESTABLE", "expected one reviewable procedure")
    row = rows[0]
    need(isinstance(bundle.get("document"), dict), "invalid document")
    pin = {k: bundle.get(k) for k in CONTEXT}
    pin["document_sha256"] = sha(bundle["document"].get("sha256"), "document.sha256")
    text(pin.get("project_id"), "project_id")
    text(pin.get("code_revision"), "code_revision")
    sha(pin.get("source_scope_sha256"), "source scope SHA")
    model_id(pin.get("model"))
    expected = procedure_digest(bundle, row)
    need(row.get("procedure_sha256") == expected, "invalid procedure row integrity")
    formal = plan(captured.get("formal_steps"))
    pin.update({k: None for k in ATTEMPT})
    pin.update(matrix_sha256=sha(bundle.get("matrix_sha256"), "matrix digest"), objective_id=args.objective_id,
               objective_sha256=sha(row.get("objective_sha256"), "objective digest"),
               procedure_sha256=expected, formal_steps_sha256=digest(formal))
    binding = {"schema": BINDING, "pin": pin, "intent_review_ref": None, "formal_snapshot_ref": None,
               "formal_steps": formal, "receipt_registration_ref": None, "receipt_sha256": None}
    # Do not prefill run-side identities, observations or approvals from design intent.
    receipt = {"schema": RECEIPT, "pin": dict.fromkeys(pin), "status": "UNKNOWN", "run_receipt_ref": None,
               "run_context_ref": None, "observations": [], "startup_blocker": None}
    fresh_output(args.out)
    dump(args.out / "binding.template.json", binding)
    dump(args.out / "receipt.template.json", receipt)


def inspect_report(report, task_id):
    # A native "task report --output file.json" contains mutable case steps and the latest task;
    # it doesn't identify which formal step bytes, attempt or model artifact produced the log.
    runs = []
    for case in objects(report.get("cases"), "native report cases"):
        run = case.get("latest_run")
        if isinstance(run, dict) and run.get("task_id") == task_id:
            need(case.get("test_id") == run.get("test_id"), "native report case/task mismatch")
            runs.append(run)
    need(len(runs) == 1, "expected exactly one matching task in this report")
    run = runs[0]
    checks = objects(run.get("failed_checks", []), "failed_checks")
    return outcome("NEEDS_EVIDENCE", "NATIVE_REPORT_MISSING_ATTEMPT_AND_VERSION_PINS",
                   task_id=task_id, test_id=run.get("test_id"), task_status=run.get("status"),
                   judge_verdict=run.get("verdict"), native_report_sha256=digest(report),
                   failed_checks=[{k: c.get(k) for k in ("step", "target", "expected", "observed", "timing", "at")}
                                  for c in checks if c.get("ok") is False])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="bind an exported formal snapshot; leave run evidence and approvals empty")
    p.add_argument("--procedures", type=Path, required=True)
    p.add_argument("--objective-id", required=True)
    p.add_argument("--formal-steps", type=Path, required=True, help="independently exported normalized steps")
    p = sub.add_parser("analyze", help="compare reviewed intent to a pinned formal run and its captured evidence")
    for name in ("procedures", "binding", "receipt"):
        p.add_argument("--" + name, type=Path, required=True)
    p = sub.add_parser("inspect-report", help="summarize a native silver-cli task report without attribution")
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--task-id", required=True)
    for p in sub.choices.values():
        p.add_argument("--out", type=Path, required=True, help="new diagnosis JSON, or new private directory for prepare")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "prepare":
            prepare(args)
            print("Review templates created; no runtime facts or approvals asserted.")
            return 0
        report = (analyze(load(args.procedures), load(args.binding), load(args.receipt)) if args.cmd == "analyze"
                  else inspect_report(load(args.report), args.task_id))
        dump(args.out, report)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(2, f"diagnosis: {exc}\n")
    print(f"{report['classification']}: {report['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
