"""One fictional DOCX through all four real CLI entry points, with distinct simulated evidence sources."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from sils_workflow.evidence import digest


def test_document_to_failure_diagnosis(tmp_path):
    root = Path(__file__).resolve().parents[1]
    w = tmp_path
    checked, doc = w / "checked.json", w / "fiction.docx"

    def call(*args):
        r = subprocess.run([sys.executable, "-B", "-X", "utf8", *map(str, args)], cwd=root,
                           capture_output=True, timeout=30, encoding="utf-8")
        assert r.returncode == 0, r.stderr

    def read(path):
        return json.loads((w / path).read_text(encoding="utf-8"))

    def put(path, value):
        (w / path).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return w / path

    def cell(v):
        return "<w:tc><w:p><w:r><w:t>" + v + "</w:t></w:r></w:p></w:tc>"

    rows = (("要求ID", "F-1"), ("試験目的", "出力を確認する。"),
            ("トリガー", "時刻 0 ms に demo.In を 1 V に設定する。"),
            ("期待結果", "時刻 10 ms に demo.Out が 2 V 以上であること。"))
    with ZipFile(doc, "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                   'wordprocessingml/2006/main"><w:body><w:tbl>' +
                   "".join("<w:tr>" + cell(k) + cell(v) + "</w:tr>" for k, v in rows)
                   + "</w:tbl></w:body></w:document>")
    stage1 = root / ".claude/skills/word-test-spec/scripts/ja_objectives.py"
    call("-I", stage1, "prepare", doc, "--out", w / "parsed")
    draft = read("parsed/draft.json")
    row, = draft["objectives"]
    assert row["review_state"] == "DRAFT"
    row["review_state"] = "TEXT_CHECKED"  # simulated explicit human review of this known fixture
    call("-I", stage1, "check", doc, "--draft", put("review.json", draft), "--out", checked)

    src, model = w / "src", w / "demo.sil"
    src.mkdir()
    (src / "example.c").write_text("int In, Out;\nvoid tick(void) { Out = In; }\n", encoding="ascii")
    model.write_bytes(b"synthetic model")
    matrix = ("-m", "sils_workflow.matrix")
    call(*matrix, "init", "--objectives", checked, "--project-id", "demo", "--code-root", src,
         "--code-revision", "rev-1", "--model-id", "m", "--model-version", "v1", "--model-file", model,
         "--out", w / "seed")
    evidence, caps = read("seed/evidence.json"), read("seed/capabilities.template.json")
    b, = evidence["bindings"]
    b.update(reviewed=True, trace_key="sample", code_refs=[
        {"path": "example.c", "symbol": "Out", "line_start": 2, "line_end": 2,
         "sha256": evidence["source_files"]["example.c"]}])
    for field, path, role, kind in [("stimuli", "demo.In", "stimulus", "runtime_write"),
                                     ("expected", "demo.Out", "observation", "runtime_read")]:
        b["signal_links"].append({**row[field][0], "field": field, "path": path, "role": role,
                                  "claim_evidence_ref": "synthetic:interface#" + field})
        caps["signals"].append({"path": path, "role": role, "availability": "SUPPORTED",
                                "evidence_kind": kind, "evidence_ref": "synthetic:bench#" + field})
    caps["scope_complete"] = True
    call(*matrix, "build", "--objectives", checked, "--evidence", put("e.json", evidence),
         "--capabilities", put("caps.json", caps), "--model-file", model, "--code-root", src, "--out", w / "matrix")
    # The same real stage-2 product must fit a separate synthetic human field layout.
    fd = {"id": 1, "field_key": "test_id", "sheet": "test", "display_name": "テストID", "display_order": 0,
          "data_type": "text", "is_active": True, "is_required": True, "is_readonly": False,
          "is_system": False, "options": [], "default_value": None, "validation_rule": {}, "help_text": ""}
    def capture_layout(pid, code):
        identity = put(code + "-identity.json", {"success": True, "data": {
            "project": {"id": pid, "code": code, "project_type": "silver"}, "role": "reader"}})
        fields = put(code + "-fields.json", {"success": True, "data": {"fields": [{**fd, "id": pid + 1}]}})
        output = w / (code + "-capture.json")
        call("-m", "sils_workflow.field_handoff", "capture", "--identity", identity, "--fields", fields,
             "--project-id", pid, "--server", "http://example.invalid", "--out", output)
        return output

    layout, target = capture_layout(101, "SOURCE"), capture_layout(202, "VAL")
    mapped = put("mapped.json", {"reference_id": 101, "reference_code": "SOURCE", "target_code": "VAL",
                                 "matrix_project_id": "demo", "document_sha256": read("checked.json")["document"]["sha256"],
                                 "bindings": {"test_id": "validation_id"}, "case_ids": {row["id"]: "V-001"}})
    opts = ("--server", "http://example.invalid", "--reference", layout, "--matrix", w / "matrix/matrix.json",
            "--mapping", mapped)
    call("-m", "sils_workflow.field_handoff", "prepare", *opts, "--out", w / "preview.json")
    call("-m", "sils_workflow.field_handoff", "check", *opts, "--plan", w / "preview.json",
         "--target", target, "--target-id", "202")
    assert read("preview.json")["preview"]["test"] == [["V-001"]]
    call("-m", "sils_workflow.procedures", "build", "--objectives", checked, "--matrix", w / "matrix/matrix.json",
         "--out", w / "procedures")
    bundle = read("procedures/procedures.json")
    proposed, = bundle["rows"]
    assert proposed["status"] == "REVIEWABLE_DRAFT" and not proposed["runnable"]

    # Fictional retained approved execution snapshot has a different output limit than the Word source.
    formal = [{"index": 1, "operation": "SET", "path": "demo.In", "comparison": None, "value": "1",
               "unit": "V", "at_ms": "0"},
              {"index": 2, "operation": "CHECK", "path": "demo.Out", "comparison": "GE", "value": "20",
               "unit": "V", "at_ms": "10"}]
    stage4 = ("-m", "sils_workflow.diagnosis")
    call(*stage4, "prepare", "--procedures", w / "procedures/procedures.json", "--objective-id", row["id"],
         "--formal-steps", put("official.json", {"formal_steps": formal}), "--out", w / "stage4")
    bind, captured = read("stage4/binding.template.json"), read("stage4/receipt.template.json")
    assert all(v is None for v in captured["pin"].values()) and not captured["observations"]
    bind["pin"].update(run_id="t1", attempt_id="a1", test_id="case", formal_id="f1", formal_revision="v3")
    bind.update(intent_review_ref="fixture:review#source", formal_snapshot_ref="fixture:case#v3")
    # Construct the synthetic runner's pins from its registered artifacts, not from the expected binding.
    captured_pin = {"project_id": "demo", "document_sha256": hashlib.sha256(doc.read_bytes()).hexdigest(),
                    "code_revision": "rev-1", "source_scope_sha256": digest({
                        "example.c": hashlib.sha256((src / "example.c").read_bytes()).hexdigest()}),
                    "model": {"id": "m", "version": "v1", "sha256": digest([{
                        "name": "demo.sil", "sha256": hashlib.sha256(model.read_bytes()).hexdigest()}])},
                    "matrix_sha256": read("matrix/matrix.json")["integrity_sha256"],
                    "objective_id": row["id"], "objective_sha256": digest(read("checked.json")["objectives"][0]),
                    "procedure_sha256": proposed["procedure_sha256"], "formal_steps_sha256": digest(formal),
                    "run_id": "t1", "attempt_id": "a1", "test_id": "case", "formal_id": "f1", "formal_revision": "v3"}
    captured.update(pin=captured_pin, status="FAILED",
                    run_receipt_ref="fixture:receipt#t1-a1", run_context_ref="fixture:context#verified",
                    stderr="INFO: Optional feature unavailable.", observations=[
        {"index": 1, "operation": "SET", "path": "demo.In", "unit": "V", "at_ms": "0",
         "observed": "1", "kind": "effective_write_readback", "outcome": "OK", "evidence_ref": "fixture:sample#1"},
        {"index": 2, "operation": "CHECK", "path": "demo.Out", "unit": "V", "at_ms": "10",
         "observed": "3", "kind": "observed_sample", "outcome": "FAIL", "evidence_ref": "fixture:sample#2"}])
    bind.update(receipt_sha256=digest(captured), receipt_registration_ref="fixture:audit#registered-attempt")

    def diagnose(name):
        call(*stage4, "analyze", "--procedures", w / "procedures/procedures.json", "--binding", put("bind.json", bind),
             "--receipt", put("receipt.json", captured), "--out", w / name)
        return read(name)

    assert diagnose("one.json")["classification"] == "PROCEDURE_CANDIDATE"
    captured["pin"]["attempt_id"] = "second-attempt"
    assert diagnose("two.json")["reason"] == "EXECUTION_IDENTITY_MISMATCH"
