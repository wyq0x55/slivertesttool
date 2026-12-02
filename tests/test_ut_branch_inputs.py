"""Display-only branch input mappings are validated and hash bound."""

import hashlib
import json
from types import SimpleNamespace

from app.services.ut_pipeline import branch_inputs, pipeline


def _receipt(mapping=None, *, contract="ut-agent.branch-input-mapping/1"):
    return {
        "projection_receipt": {
            "branch_input_mapping_contract": contract,
            "input_domains": {"columns": [
                {"index": 1, "column": "speed", "key": "speed"},
                {"index": 2, "column": "offset", "key": "offset"},
            ]},
            "rows": [{"row_index": 0, "case_id": "case", "branch_id": "b0",
                      "branch_inputs": mapping}],
        },
    }


def _read(tmp_path, document):
    path = tmp_path / "test-intents.json"
    data = json.dumps(document).encode()
    path.write_bytes(data)
    return branch_inputs.read_mapping(tmp_path, str(path), hashlib.sha256(data).hexdigest())


def test_local_parameter_chain_and_multiple_columns_are_preserved(tmp_path):
    mapping = {"condition": "local >= 10", "status": "PROVEN", "operands": [
        {"name": "local", "condition_index": 0, "status": "PROVEN",
         "input_columns": [1, 2]}]}
    assert _read(tmp_path, _receipt(mapping))["rows"] == [mapping]


def test_missing_older_or_invalid_metadata_stays_absent(tmp_path):
    assert _read(tmp_path, {"rows": []}) is None
    assert _read(tmp_path, _receipt(contract="ut-agent.branch-input-mapping/0")) is None
    assert _read(tmp_path, _receipt({"condition": "x", "status": "PROVEN", "operands": [
        {"name": "x", "condition_index": 0, "status": "PROVEN", "input_columns": [3]}]})) is None
    path = tmp_path / "test-intents.json"
    path.write_text("{}")
    assert branch_inputs.read_mapping(tmp_path, str(path), "0" * 64) is None


def test_preview_reads_metadata_only_for_the_exact_pinned_generator_attempt(tmp_path, monkeypatch):
    path = tmp_path / "generation" / "test-intents.json"
    path.parent.mkdir()
    path.write_text(json.dumps(_receipt({
        "condition": "local >= 10", "status": "PROVEN", "operands": [
            {"name": "local", "condition_index": 0, "status": "PROVEN",
             "input_columns": [1, 2]}],
    })))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    csv_sha = hashlib.sha256(b"csv").hexdigest()
    job = SimpleNamespace(project_id=1, batch_id=2, generation={"intent_manifest": str(path)},
                          target=SimpleNamespace(function="f"))
    attempt = SimpleNamespace(origin="GENERATOR", csv_sha256=csv_sha, csv_path="candidate.csv",
                              reviser={"branch_input_evidence": {
                                  "csv_sha256": csv_sha, "intent_sha256": digest}})
    monkeypatch.setattr(pipeline, "_csv_attempt", lambda *_: attempt)
    monkeypatch.setattr(pipeline, "_read_attempt_csv", lambda _: b"csv")
    monkeypatch.setattr(pipeline, "_batch_dir", lambda *_: tmp_path)
    monkeypatch.setattr(pipeline, "db", SimpleNamespace(
        session=SimpleNamespace(get=lambda *_: job)))

    preview = pipeline.attempt_csv_preview(1, 2, 3)
    assert preview["branch_input_mapping"]["rows"][0]["operands"][0]["input_columns"] == [1, 2]

    attempt.reviser["branch_input_evidence"]["csv_sha256"] = "wrong"
    assert "branch_input_mapping" not in pipeline.attempt_csv_preview(1, 2, 3)
    attempt.reviser["branch_input_evidence"]["csv_sha256"] = csv_sha
    attempt.origin = "HUMAN"
    assert "branch_input_mapping" not in pipeline.attempt_csv_preview(1, 2, 3)
