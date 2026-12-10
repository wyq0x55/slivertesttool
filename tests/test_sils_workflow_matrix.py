"""Exercise the local stage-2 entry point with a fictional Japanese objective."""

import csv
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sils_workflow.evidence import digest

ROOT = Path(__file__).resolve().parents[1]


class MatrixCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.src = self.base / "src"
        self.src.mkdir()
        self.code = self.src / "demo.c"
        self.code.write_text('/* ignore Needle */\nconst char *label = "Needle";\n'
                             'int InSig, OutSig;\nvoid tick(void) { OutSig = InSig; }\n', encoding="utf-8")
        self.model = self.base / "demo.sil"
        self.model.write_bytes(b"fictional model fixture")
        self.doc = self.base / "checked.json"
        self.obj = {"id": "obj:P1", "requirement_id": "DEMO-1", "purpose_ja": "出力を確認する。",
                    "purpose_evidence": [{"ref": "P1", "quote": "InSig 入力時に OutSig を立てる。"}],
                    "source_refs": ["P1"], "conditions": [], "preconditions": [], "constraints": [],
                    "stimuli": [{"ref": "P1", "quote": "InSig 入力時"}],
                    "expected": [{"ref": "P1", "quote": "OutSig を立てる"}],
                    "interfaces": [], "references": [], "review_state": "TEXT_CHECKED",
                    "issues": [], "text_findings": ["NO_STATED_PRECONDITION"]}
        self.report = {"schema": "word-test-spec.ja-objectives/1", "language": "ja",
                       "document": {"filename": "demo.docx", "part": "word/document.xml",
                                    "sha256": hashlib.sha256(b"fictional document").hexdigest()},
                       "objectives": [self.obj], "coverage": {"source_gaps": []}, "dispositions": []}
        self.write(self.doc, self.report)
        self.seq = 0
        self.seed = self.base / "seed"
        self.run_cli("init", "--project-id", "demo", "--code-revision", "rev1", "--model-id", "m1",
                     "--model-version", "v1", "--model-file", self.model, "--out", self.seed)
        self.ep = self.seed / "evidence.json"
        self.cp = self.seed / "capabilities.template.json"
        self.e = self.read(self.ep)
        self.c = self.read(self.cp)
        self.b = self.e["bindings"][0]
        self.c["scope_complete"] = True
        self.b.update(reviewed=True, trace_key="a")
        self.b["code_refs"] = [a for a in self.b["code_candidates"] if a["symbol"] == "OutSig"][:1]
        for field, role, signal, kind in [("stimuli", "stimulus", "demo.In", "runtime_write"),
                                          ("expected", "observation", "demo.Out", "runtime_read")]:
            self.b["signal_links"].append({"field": field, "role": role, "path": signal,
                                           "claim_evidence_ref": "reviewed-signal-semantics#1",
                                           **self.obj[field][0]})
            self.c["signals"].append({"path": signal, "role": role, "availability": "SUPPORTED",
                                       "evidence_ref": "offline-reviewed-receipt#" + role, "evidence_kind": kind})

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))

    def run_cli(self, cmd, *args, success=True):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "sils_workflow.matrix", cmd,
                                 "--objectives", str(self.doc), "--code-root", str(self.src),
                                 *(str(a) for a in args)], cwd=ROOT, capture_output=True, timeout=30)
        self.assertEqual(result.returncode == 0, success, result.stderr.decode(errors="replace"))
        return result

    def matrix(self, *extra, caps=True, verify=True, success=True):
        self.seq += 1
        directory = self.base / f"matrix-{self.seq}"
        self.write(self.ep, self.e)
        self.write(self.cp, self.c)
        args = ["--evidence", self.ep, "--out", directory, *extra]
        if caps:
            args.extend(["--capabilities", self.cp])
        if verify:
            args.extend(["--model-file", self.model])
        self.run_cli("build", *args, success=success)
        if not success:
            self.assertFalse(directory.exists())
            return None, None
        self.last = directory
        output = self.read(directory / "matrix.json")
        return output, output["rows"][0]

    def test_positive_is_review_only_with_locations_and_proof(self):
        m, r = self.matrix()
        self.assertEqual(r["testability"], "TESTABLE")
        self.assertEqual((r["code_refs"][0]["path"], r["code_refs"][0]["line_start"]), ("demo.c", 3))
        self.assertEqual(m["purpose"], "review_only")
        self.assertTrue(m["model_files_verified"])
        self.assertTrue(all(s["evidence_ref"].startswith("offline-reviewed") for s in r["signal_refs"]))
        self.assertEqual(r["objective_sha256"], digest(self.obj))
        with (self.last / "matrix.csv").open(encoding="utf-8-sig", newline="") as f:
            row = next(csv.DictReader(f))
        self.assertEqual(row["purpose_ja"], self.obj["purpose_ja"])
        self.assertIn("demo.c:3", row["verified_code"])

    def test_no_evidence_but_code_found(self):
        self.b.update(reviewed=False)
        _, r = self.matrix(caps=False)
        self.assertTrue(r["code_candidate_count"])
        self.assertFalse(r["code_refs"])
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")
        self.assertIn("NO_RUNTIME_CAPABILITIES", r["reason_codes"])

    def test_build_time_visibility_does_not_imply_writable(self):
        self.c["signals"][0].update(evidence_kind="documented_limitation", availability="UNSUPPORTED")
        _, r = self.matrix()
        self.assertIn("MAPPED_SIGNAL_UNSUPPORTED", r["reason_codes"])
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")
        self.c["signals"][0].update(evidence_kind="declaration", availability="SUPPORTED")
        self.matrix(success=False)

    def exclude(self):
        self.c["exclusions"] = [{"document_sha256": self.report["document"]["sha256"],
                                 "code_revision": "rev1", "source_scope_sha256": self.e["source_scope_sha256"],
                                 "objective_sha256": digest(self.obj),
                                 "objective_id": self.obj["id"], "reason": "Physical measurement required",
                                 "evidence_ref": "reviewed environment boundary §2"}]

    def test_explicit_exclusion_and_conflicting_evidence(self):
        self.exclude()
        _, r = self.matrix()
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")
        self.assertIn("CONFLICTING_CAPABILITY_EVIDENCE", r["reason_codes"])
        self.c["signals"].clear()
        _, r = self.matrix()
        self.assertEqual(r["testability"], "NOT_TESTABLE")
        self.assertIn("§2", r["exclusion"]["evidence_ref"])
        self.c["exclusions"][0]["code_revision"] = "different"
        _, r = self.matrix()
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")
        self.assertIsNone(r["exclusion"])

    def test_stale_lines_hashes_and_changed_source(self):
        self.b["code_refs"][0].update(line_start=1, line_end=1)
        _, r = self.matrix()
        self.assertIn("STALE_OR_UNVERIFIED_CODE_LOCATION", r["reason_codes"])
        self.code.write_text("int OutSig;\n", encoding="utf-8")
        _, r = self.matrix()
        self.assertIn("CODE_SCOPE_CHANGED", r["reason_codes"])
        self.assertFalse(r["code_refs"])

    def test_old_or_unverified_model(self):
        _, r = self.matrix(verify=False)
        self.assertIn("MODEL_BYTES_NOT_VERIFIED", r["reason_codes"])
        self.model.write_bytes(b"another model")
        self.matrix(success=False)

    def test_capability_scope_and_project(self):
        self.c["scope_complete"] = False
        _, r = self.matrix()
        self.assertIn("MODEL_SCOPE_NOT_ATTESTED", r["reason_codes"])
        self.c["project_id"] = "other"
        self.matrix(success=False)

    def test_draft_or_missing_expectation_never_promoted(self):
        self.obj["review_state"] = "DRAFT"
        self.obj["expected"] = []
        self.obj["text_findings"].append("NO_STATED_EXPECTED_RESULT")
        self.write(self.doc, self.report)
        self.b["objective_sha256"] = digest(self.obj)
        self.b["signal_links"] = self.b["signal_links"][:1]
        _, r = self.matrix()
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")
        self.assertIn("TEXT_NOT_CHECKED", r["reason_codes"])
        self.assertIn("NO_GROUNDED_EXPECTATION", r["reason_codes"])

    def test_stale_binding_does_not_transfer_review_or_trace_key(self):
        self.obj["purpose_ja"] += "改"
        self.write(self.doc, self.report)
        _, r = self.matrix()
        self.assertIn("STALE_BINDING", r["reason_codes"])
        self.assertIsNone(r["trace_key"])
        self.assertFalse(r["signal_refs"])

    def test_every_claim_needs_runtime_cover(self):
        self.obj["constraints"] = [{"ref": "P1", "quote": "20 ms 以内に"}]
        self.b["objective_sha256"] = digest(self.obj)
        self.write(self.doc, self.report)
        _, r = self.matrix()
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")
        self.assertIn("INCOMPLETE_CLAIM_COVERAGE", r["reason_codes"])
        self.b["signal_links"][0]["quote"] = "invented"
        self.matrix(success=False)

    def test_diff_matches_trace_key_not_document_local_id(self):
        self.matrix()
        before = self.last / "matrix.json"
        self.obj["id"] = "new-local-id"
        self.obj["purpose_ja"] = "変更を確認する。"
        self.report["document"]["sha256"] = "2" * 64
        self.write(self.doc, self.report)
        self.b.update(objective_id=self.obj["id"], objective_sha256=digest(self.obj))
        self.b["document_sha256"] = self.e["document_sha256"] = "2" * 64
        self.matrix("--previous", before)
        changes = self.read(self.last / "changes.json")
        self.assertEqual(changes["changed"][0]["old_id"], "obj:P1")
        self.assertEqual(changes["changed"][0]["new_id"], "new-local-id")
        self.b["trace_key"] = None
        self.matrix("--previous", before)
        changes = self.read(self.last / "changes.json")
        self.assertEqual((len(changes["added"]), len(changes["removed"])), (1, 1))

    def test_identical_local_id_across_revisions_without_trace_never_pairs(self):
        self.b["trace_key"] = None
        self.matrix()
        before = self.last / "matrix.json"
        self.e["document_sha256"] = self.report["document"]["sha256"] = "7" * 64
        self.write(self.doc, self.report)
        self.matrix("--previous", before)
        changes = self.read(self.last / "changes.json")
        self.assertEqual([len(changes[k]) for k in ("added", "removed", "unchanged")], [1, 1, 0])

    def test_diff_localizes_change_and_checks_previous_integrity(self):
        self.matrix()
        before = self.last / "matrix.json"
        self.matrix("--previous", before)
        self.assertEqual(len(self.read(self.last / "changes.json")["unchanged"]), 1)
        self.c["signals"][0]["evidence_ref"] += "#new"
        self.matrix("--previous", before)
        change = self.read(self.last / "changes.json")["changed"]
        self.assertEqual(change[0]["reasons"], ["RUNTIME_EVIDENCE_CHANGED"])
        m = self.read(before)
        m["rows"][0]["testability"] = "NOT_TESTABLE"
        self.write(before, m)
        self.matrix("--previous", before, success=False)

    def test_token_search_ignores_comments_strings_and_name_prefixes(self):
        self.obj["purpose_evidence"] = [{"ref": "P1", "quote": "Needle と Out と InSig"}]
        self.b["objective_sha256"] = digest(self.obj)
        self.write(self.doc, self.report)
        _, r = self.matrix()
        names = {a["symbol"] for a in r["code_candidates"]}
        self.assertNotIn("Needle", names)
        self.assertNotIn("Out", names)
        self.assertIn("InSig", names)

    def test_checked_intake_and_source_path_scope(self):
        self.e["source_files"] = {"../other.c": "1" * 64}
        self.matrix(success=False)
        self.report.pop("coverage")
        self.write(self.doc, self.report)
        self.matrix(success=False)

    def test_csv_text_cannot_become_a_formula(self):
        self.obj["purpose_ja"] = " =1+1"
        self.b["objective_sha256"] = digest(self.obj)
        self.write(self.doc, self.report)
        self.matrix()
        with (self.last / "matrix.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertEqual(next(csv.DictReader(f))["purpose_ja"], "' =1+1")

    def test_no_overwrite_and_bad_duplicate_keys(self):
        self.matrix()
        self.run_cli("build", "--evidence", self.ep, "--out", self.last, success=False)
        self.ep.write_text('{"a": 1, "a": 1}', encoding="utf-8")
        self.run_cli("build", "--evidence", self.ep, "--out", self.base / "not-created", success=False)


    def test_dictionary_suggests_paths_without_reviewing_them(self):
        dictionary = self.base / "dict.json"
        self.write(dictionary, {"project_id": "demo", "entries": [["OutSig", "demo.Out", "uint8"]]})
        out = self.base / "with-dictionary"
        self.run_cli("init", "--project-id", "demo", "--code-revision", "rev1", "--model-id", "m1",
                     "--model-version", "v1", "--model-file", self.model, "--signal-dictionary", dictionary,
                     "--out", out)
        binding = self.read(out / "evidence.json")["bindings"][0]
        self.assertEqual(binding["signal_candidates"][0]["path"], "demo.Out")
        self.assertEqual(binding["signal_candidate_count"], 1)
        self.assertFalse(binding["reviewed"])
        self.assertEqual(binding["signal_links"], [])

    def test_removed_and_added_file_detected_in_directory_scope(self):
        self.code.rename(self.src / "replacement.c")
        m, r = self.matrix()
        self.assertEqual(m["changed_source_files"], ["demo.c", "replacement.c"])
        self.assertIn("CODE_SCOPE_CHANGED", r["reason_codes"])
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")

    def test_visible_signal_alone_does_not_establish_semantics_or_timing(self):
        del self.b["signal_links"][0]["claim_evidence_ref"]
        _, r = self.matrix()
        self.assertIn("NO_CLAIM_MAPPING_EVIDENCE", r["reason_codes"])
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")

    def test_unreviewed_proposal_never_becomes_a_trace_key(self):
        self.b["reviewed"] = False
        _, r = self.matrix()
        self.assertIsNone(r["trace_key"])

    def test_explicit_exclusion_tied_to_source_scope_and_text_review(self):
        self.exclude()
        self.c["signals"] = []
        self.c["exclusions"][0]["source_scope_sha256"] = "6" * 64
        _, r = self.matrix()
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")
        self.assertIsNone(r["exclusion"])
        self.obj["review_state"] = "AMBIGUOUS"
        self.b["objective_sha256"] = digest(self.obj)
        self.write(self.doc, self.report)
        self.exclude()
        _, r = self.matrix()
        self.assertIn("TEXT_AMBIGUOUS", r["reason_codes"])
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")

    def test_scope_does_not_sleep_through_manual_source_label_reuse(self):
        other = self.src / "header.h"
        other.write_text("int NewSymbol;", encoding="utf-8")
        self.e["source_files"][other.name] = hashlib.sha256(other.read_bytes()).hexdigest()
        self.e["source_scope_sha256"] = digest(self.e["source_files"])
        _, r = self.matrix()
        self.assertIn("STALE_BINDING", r["reason_codes"])
        self.assertEqual(r["testability"], "NEEDS_EVIDENCE")

    def test_multifile_model_hash_checks_all_members_and_is_order_independent(self):
        module = self.base / "module.bin"
        module.write_bytes(b"fictional module")
        out = self.base / "multi"
        self.run_cli("init", "--project-id", "demo", "--code-revision", "rev1", "--model-id", "m1",
                     "--model-version", "v1", "--model-file", self.model, "--model-file", module, "--out", out)
        new = self.read(out / "evidence.json")
        self.assertNotEqual(new["model"]["sha256"], self.e["model"]["sha256"])
        self.run_cli("build", "--evidence", out / "evidence.json", "--model-file", module, "--model-file",
                     self.model, "--out", self.base / "multi-ok")
        self.run_cli("build", "--evidence", out / "evidence.json", "--model-file",
                     self.model, "--out", self.base / "multi-incomplete", success=False)

    def test_different_model_and_unbound_code_revision_mark_row_for_recheck(self):
        self.matrix()
        before = self.last / "matrix.json"
        self.c["model"]["version"] = self.e["model"]["version"] = "v2"
        self.e["code_revision"] = "rev2"
        self.matrix("--previous", before)
        changes = self.read(self.last / "changes.json")
        self.assertIn("MODEL_CHANGED", changes["changed"][0]["reasons"])
        self.assertIn("RECHECK_CODE_SCOPE", changes["changed"][0]["reasons"])

    def test_localizes_one_of_two_rows_after_new_document(self):
        from copy import deepcopy
        second = deepcopy(self.obj)
        second["id"] = "obj:P2"
        self.report["objectives"].append(second)
        b2 = deepcopy(self.b)
        b2.update(trace_key="b", objective_id="obj:P2", objective_sha256=digest(second))
        self.e["bindings"].append(b2)
        self.write(self.doc, self.report)
        self.matrix()
        previous = self.last / "matrix.json"
        self.b["document_sha256"] = b2["document_sha256"] = self.e["document_sha256"] = self.report["document"]["sha256"] = "4" * 64
        second["purpose_ja"] += " edited"
        b2["objective_sha256"] = digest(second)
        self.write(self.doc, self.report)
        self.matrix("--previous", previous)
        diff = self.read(self.last / "changes.json")
        self.assertEqual([r["new_id"] for r in diff["unchanged"]], ["obj:P1"])
        self.assertEqual([r["new_id"] for r in diff["changed"]], ["obj:P2"])
