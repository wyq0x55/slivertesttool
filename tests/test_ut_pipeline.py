"""Unit-test pipeline (実施一覧 → generate → Clang/LLVM → check → LLM repair → review).

ut-agent is replaced by a scripted bridge so the platform-side state machine
is exercised end to end over HTTP; the real bridge contract is tested in the
ut-agent repository.  Huey runs in immediate mode, so each request drives the
affected job to its next human gate before returning.
"""

from __future__ import annotations

import json
import hashlib
import sys
import zipfile
from io import BytesIO
from types import SimpleNamespace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.ai import provider  # noqa: E402
from app.services.ut_pipeline import pipeline  # noqa: E402
from app.services.ut_pipeline.bridge import BridgeError, BridgeSettings, UtAgentBridge  # noqa: E402

GOOD = b'mod,"a.c/f","f",1,1\r\n#COMMENT,x,ret\r\n,0,1\r\n'
BAD = b'mod,"a.c/f","f",1,1\r\n#COMMENT,x,ret\r\n,0,BAD\r\n'


def test_llvm_execute_uses_typed_inputs_and_not_winams(monkeypatch, tmp_path):
    bridge = UtAgentBridge(BridgeSettings.from_config({}))
    calls = []

    def invoke(args, *, timeout):
        calls.append((args, timeout))
        return {"execution": {"status": "HOST_PASS"}, "check": {"verdict": "PASS"}}

    monkeypatch.setattr(bridge, "_run", invoke)
    bridge.execute(ir_json=tmp_path / "ir.json", intents=tmp_path / "intents.json",
                   reference=tmp_path / "ref.csv", candidate=tmp_path / "c.csv",
                   out=tmp_path / "out", config={"host_clang": "clang",
                                                 "manifest_path": str(tmp_path / "manifest.json")})
    args, timeout = calls[0]
    assert args[0] == "execute"
    assert "--winams" not in args and "--omf-converter" not in args and "--stub-build" not in args
    assert args[args.index("--ir-json") + 1] == str(tmp_path / "ir.json")
    assert args[args.index("--manifest") + 1] == str(tmp_path / "manifest.json")
    assert timeout == 3 * bridge.settings.execute_timeout + 120


class FakeBridge:
    """Scripted ut-agent: a CSV containing BAD fails execution, others pass."""

    def __init__(self, tmp: Path, *, generated=GOOD, execution_status="EXECUTED",
                 generate_error=None):
        self.tmp = tmp
        self.generated = generated
        self.execution_status = execution_status
        self.generate_error = generate_error
        self.executions = 0
        self.source_rel = None
        # Additional error codes reported next to ORACLE_MISMATCH for BAD candidates.
        self.extra_codes = ()
        # Data rows C1 coverage needs; fewer rows fail with a coverage gap.
        self.coverage_rows = 0
        # Completeness gaps reported with every executed check.
        self.gaps = []
        self.checked_intents = []
        self.blocked_reason = {"code": "ASSET_MISSING", "path": "AMS_Setting"}
        # index-generation-report.json content, when a test exercises witness handoff.
        self.report = None
        # Witness documents the fake tool returns; a tuple raises instead.
        self.triage_result = None
        self.propose_result = None
        # Confirmation summary the fake tool returns; a list sets the entries.
        self.confirm_result = None

    def index(self, manifest, index_csv, product_root):
        return [
            {"row": 1, "callcnt": 1, "source_name": "a.c", "function": "f",
             "source_rel": "src/a.c", "unit_rel": "WinAMS/src/a.c/f"},
            {"row": 2, "callcnt": 2, "source_name": "a.c", "function": "g",
             "source_rel": "src/a.c", "unit_rel": "WinAMS/src/a.c/g"},
        ]

    def constraints(self, manifest):
        return {"rules": [{"rule_id": "psd.4.compare", "meaning": "境界值"}],
                "revision_rules": ["列不得改动"], "coverage_policy": {"c1": True}, "effective_test_policy": {"version": "1", "c1": True, "mcdc": False}, "test_policy_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "test_rules_ref": "universal-test-rules@1", "test_rules": {"version": "1"}}

    def generate(self, manifest, index_csv, product_root, out, functions, *, progress_dir,
                 on_unit=None, on_forecast=None, history_dir=None, function_step_limit=None,
                 budget_stop_observations=None, stop_file=None):
        self.progress_dir = progress_dir
        self.history_dir = history_dir
        self.step_limit = function_step_limit
        self.budget_stop_observations = budget_stop_observations
        self.stop_file = stop_file
        if self.generate_error:
            raise BridgeError(self.generate_error)
        if on_forecast is not None and functions:
            # One mid-run observation, shaped exactly like ut-agent's report.
            on_forecast({"schema": "ut-agent.progress-forecast/1", "intervene": True,
                         "intervening": [functions[0]],
                         "functions": {functions[0]: {"intervene": True, "signals": ["history"],
                                                      "reason": "history", "steps_used": 1,
                                                      "step_limit": 2, "projected_steps": None,
                                                      "snapshot": "/server/only/f.json"}}})
        out.mkdir(parents=True, exist_ok=True)
        units = []
        sources = {row["function"]: row["source_rel"] for row in self.index(manifest, index_csv, product_root)}
        for name in functions:
            unit = {"function": name, "source_rel": sources[name] if self.source_rel is None else self.source_rel,
                    "status": "VALIDATED", "testcsv": None, "error": None}
            if self.generated is not None:
                path = out / f"{name}.csv"
                path.write_bytes(self.generated)
                ir = out / f"{name}-ir.json"
                intents = out / f"{name}-intents.json"
                ir.write_text("{}", encoding="utf-8")
                intents.write_text("{}", encoding="utf-8")
                unit.update(testcsv=str(path), ir_json=str(ir), intent_manifest=str(intents))
            else:
                unit.update(status="UNSUPPORTED", error="loop construct")
            units.append(unit)
        if self.report is not None:
            (out / "index-generation-report.json").write_text(
                json.dumps(self.report), encoding="utf-8")
        return {"ok": True, "provenance": {"test_rules_ref": "universal-test-rules@1"}, "units": units}

    def triage(self, *, manifest, ir, suite, out, batch_size=8, timeout=None):
        self.triage_arguments = {"manifest": manifest, "ir": ir, "suite": suite, "out": Path(out)}
        if isinstance(self.triage_result, Exception):
            raise self.triage_result
        out = Path(out)
        out.mkdir(parents=True, exist_ok=False)
        result = self.triage_result or {"status": "PROPOSABLE", "proposable": 2,
                                        "excluded": 1, "excluded_by_cause": {"STALE": 1}}
        (out / "triage.json").write_text(json.dumps(result), encoding="utf-8")
        return result

    def propose(self, *, manifest, ir, suite, out, base_url, model, batch_size=8,
                max_tokens=None, api_key=None, timeout=None):
        self.propose_arguments = {"base_url": base_url, "model": model, "out": Path(out)}
        if isinstance(self.propose_result, Exception):
            raise self.propose_result
        out = Path(out)
        out.mkdir(parents=True, exist_ok=False)
        result = self.propose_result or {"status": "UNCONFIRMED_CANDIDATES", "proposable": 2,
                                        "batches": 1}
        (out / "candidates.json").write_text(json.dumps({"batches": []}), encoding="utf-8")
        return result

    def confirm(self, *, manifest, ir, candidates, out, clang, llvm_cov, llvm_profdata,
                profile_runtime="", write=False, timeout=None):
        self.confirm_arguments = {"manifest": manifest, "ir": ir, "candidates": candidates,
                                  "out": Path(out), "clang": clang, "llvm_cov": llvm_cov,
                                  "llvm_profdata": llvm_profdata,
                                  "profile_runtime": profile_runtime, "write": write,
                                  "timeout": timeout}
        if isinstance(self.confirm_result, Exception):
            raise self.confirm_result
        out = Path(out)
        out.mkdir(parents=True, exist_ok=False)
        entries = self.confirm_result if isinstance(self.confirm_result, list) else [
            {"obligation_id": "a", "coverage": "observed"}]
        report = out / "confirm-report.json"
        report.write_text(json.dumps({"entries": entries}), encoding="utf-8")
        summary = {"confirm_report": str(report), "confirmed": len(entries)}
        if write and entries:
            ledger = Path(manifest).parent / "witness-ledger.json"
            ledger.write_text(json.dumps({"entries": entries}), encoding="utf-8")
            summary["ledger"] = str(ledger)
        return summary

    def execute(self, *args, **kwargs):
        """Primary LLVM entry. The old positional WinAMS runner is not a workflow step."""
        if args and "candidate" not in kwargs:
            raise AssertionError("WinAMS execute is outside the primary workflow")
        return self.host_execute(**kwargs)

    def host_execute(self, *, out, candidate, reference=None, **kwargs):
        self.executions += 1
        self.last_execute = kwargs
        out.mkdir(parents=True, exist_ok=True)
        data = Path(candidate).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        blocked = self.execution_status == "BLOCKED"
        evidence = {"status": "HOST_UNSUPPORTED" if blocked else "HOST_PASS",
                    "evidence_source": "HOST_EXECUTION", "counts_as_target_evidence": False,
                    "delivery_validated": False,
                    "input_binding": {"candidate": {"sha256": digest}}}
        if blocked:
            evidence["blocked_reasons"] = [self.blocked_reason]
            evidence["reason"] = "environment"
            evidence["status_detail"] = "BLOCKED"
        recorded = {**evidence, "status": "BLOCKED" if blocked else "HOST_PASS"}
        (out / "execution.json").write_text(json.dumps(recorded), encoding="utf-8")
        check = self.check(candidate, manifest="fixture", execution=out / "execution.json")
        rows = [line for line in data.split(b"\r\n") if line.startswith(b",")]
        if rows and rows[0].count(b",") >= 1:
            check["input_ranges"] = {"contract": {
                "contract": "ut-agent.input-domains/1",
                "columns": [{"index": 1, "column": "x", "status": "PROVEN", "min": 0, "max": 255}]}}
        return {"execution": evidence, "check": check}

    def check(self, candidate, *, manifest, reference=None, previous=None, execution=None,
              intents=None, ir_json=None):
        self.checked_intents.append(intents)
        data = Path(candidate).read_bytes()
        rows = [line for line in data.split(b"\r\n") if line.startswith(b",")]
        completeness = {"unresolved_count": len(self.gaps), "unresolved": self.gaps}
        digest = hashlib.sha256(data).hexdigest()
        proved = ["b1:T"] if b",5," in data and b"LLM add b1:T" in data else []
        results = [{"row": len(rows) - 1, "obligation_id": "b1:T",
                    "status": "WITNESSED" if proved else "REJECTED", "new": True,
                    "observed": bool(proved), "reason": "x must equal 5"}] if (
                        self.gaps and b"LLM add b1:T" in data) else []
        base = {"completeness": completeness, "candidate_sha256": digest,
                "candidate_witnesses": {"contract": "ut-agent.candidate-witness/1",
                    "evidence": {"identified": True}, "candidate_sha256": digest,
                    "input_mapping_identified": True,
                    "input_repair_readiness": {
                        "ready": True, "code": "READY", "reason": "", "blocked_columns": []},
                    "witnessed_obligation_ids": proved, "results": results}}
        if execution is None:
            if results and not proved:
                return {**base, "verdict": "FAIL", "issues": [{
                    "code": "INPUT_WITNESS_REJECTED", "severity": "error", "repairable": True,
                    "message": "x must equal 5", "detail": results}]}
            return {**base, "verdict": "FORMAT_OK", "issues": []}
        evidence = json.loads(Path(execution).read_text(encoding="utf-8"))
        if evidence["status"] == "BLOCKED":
            return {"verdict": "BLOCKED", "issues": [{
                "code": "EXECUTION_BLOCKED", "severity": "error", "repairable": False,
                "message": "env", "detail": evidence["blocked_reasons"]}]}
        if b"BAD" in data:
            return {**base, "verdict": "FAIL", "issues": [{
                "code": "ORACLE_MISMATCH", "severity": "error", "repairable": True,
                "message": "1 mismatch", "detail": [{"row": 0, "column": "ret"}]}] + [
                {"code": code, "severity": "error", "repairable": True, "message": code}
                for code in self.extra_codes]}
        issues = []
        if len(rows) < self.coverage_rows:
            issues.append({"code": "COVERAGE_C1_INCOMPLETE", "severity": "error",
                           "repairable": True, "message": "C1 < 100%"})
        if any(row.endswith(b",") for row in rows):
            issues.append({"code": "EXPECTED_VALUE_PENDING", "severity": "error",
                           "repairable": True, "message": "blank expected"})
        return {**base, "verdict": "FAIL" if issues else "PASS",
                "issues": issues}


def _llm_reply(*rows, declined=()):
    return json.dumps({"rows": list(rows), "rationale": "fix",
                       "declined": [{"obligation": oid, "reason": "no column"} for oid in declined]})


def _row(obligation, value="5"):
    return {"obligation": obligation, "base_row": 1, "inputs": {"I1": value}, "reason": "x"}


GAP = {"obligation_id": "b1:T", "kind": "branch", "gap_class": "MISSING_CASE",
       "solve_status": "SAT", "decision": "x == 5"}


@pytest.fixture()
def env(app_ctx, monkeypatch, tmp_path):
    from app.jobqueue import tasks

    monkeypatch.setattr(tasks, "_worker_app", app_ctx)
    with app_ctx.app_context():
        from app.extensions import db
        from app.models import LMUser
        from app.services.ai import config as ai_config
        from app.services.lanmatrix import projects_service

        admin = LMUser.query.filter_by(is_system_admin=True).first()
        project = projects_service.create_project(
            admin, code="UTP", name="UT 流水线", project_type="unit_test")
        db.session.commit()
        ai_config.update_ai_config({"ai_api_base": "http://127.0.0.1:9/v1",
                                    "ai_api_key": "local", "ai_model": "qwen3.8-27b-gsq"})
        pid, uid = project.id, admin.id
    client = app_ctx.test_client()
    with client.session_transaction() as sess:
        sess["lm_user_id"] = uid
        sess["csrf_token"] = "t"
    bridge = FakeBridge(tmp_path)
    monkeypatch.setattr(pipeline, "get_bridge", lambda: bridge)

    class Env:
        pass

    e = Env()
    e.client, e.pid, e.bridge, e.headers = client, pid, bridge, {"X-CSRF-Token": "t"}
    e.base = f"/api/v1/projects/{pid}/ut"

    def call(method, path, **kwargs):
        resp = getattr(client, method)(e.base + path, headers=e.headers, **kwargs)
        return resp.status_code, resp.get_json()

    e.call = call
    return e


def _configure(env, rounds=5):
    status, body = env.call("put", "/config", json={
        "manifest_path": "m.json", "index_csv": "i.csv", "product_root": "P",
        "max_repair_rounds": rounds, "repair_model": "qwen3.8-27b-gsq"})
    assert status == 200, body
    status, body = env.call("post", "/targets/import")
    assert status == 200 and body["data"] == {"total": 2, "added": 2, "removed": 0}
    _, body = env.call("get", "/targets")
    return {t["function"]: t["id"] for t in body["data"]}


def _enqueue(env, *target_ids):
    status, body = env.call("post", "/batches", json={"target_ids": list(target_ids)})
    assert status == 202, body
    _, jobs = env.call("get", "/jobs", query_string={"batch_id": body["data"]["id"]})
    return [job["id"] for job in jobs["data"]]


def _job(env, job_id):
    status, body = env.call("get", f"/jobs/{job_id}")
    assert status == 200, body
    return body["data"]


def test_queue_requires_binding(env):
    status, body = env.call("post", "/batches", json={"target_ids": [1]})
    assert status == 400 and body["error"]["code"] == "UT_NOT_CONFIGURED"


def test_page_shell_renders(env):
    resp = env.client.get(f"/lanmatrix/projects/{env.pid}/ut")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "实施一览" in html and "js/lanmatrix/ut_pipeline.js" in html


def test_project_navigation_and_settings_keep_their_type(env, app_ctx):
    from app.extensions import db
    from app.models import LMUser
    from app.services.lanmatrix import projects_service

    with app_ctx.app_context():
        admin = LMUser.query.filter_by(is_system_admin=True).first()
        silver = projects_service.create_project(admin, code="SIL", name="Silver")
        db.session.commit()
        silver_id = silver.id

    ut = f"/lanmatrix/projects/{env.pid}"
    silver = f"/lanmatrix/projects/{silver_id}"
    for suffix in ("/members", "/audit", "/settings/binding", "/tasks"):
        response = env.client.get(ut + suffix)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert f'href="{ut}/tasks"' in html
        assert f'href="{ut}/ut"' in html
        assert ">测试矩阵</span>" not in html
        if suffix not in ("/tasks",):
            assert ">项目绑定</a>" in html
            assert ">模型管理</a>" not in html
            assert ">执行配置</a>" not in html
            assert ">回收站</a>" not in html

    for suffix in ("/settings", "/fields", "/models", "/exec", "/trash"):
        response = env.client.get(ut + suffix)
        assert response.status_code == 302
        assert response.headers["Location"] == ut + "/settings/binding"

    for suffix in ("/members", "/fields", "/models", "/exec", "/tasks", "/dashboard"):
        response = env.client.get(silver + suffix)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert ">测试矩阵</span>" in html
        assert ">实施一览</span>" not in html
    assert env.client.get(silver + "/ut").headers["Location"] == silver
    assert env.client.get(silver + "/settings").headers["Location"] == silver + "/fields"
    response = env.client.get(ut + "/dashboard")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "机器通过" in html and "审核通过" in html
    assert 'id="lm-version-compare"' not in html
    assert "js/lanmatrix/dashboard.js" in html


def test_project_shell_does_not_offer_an_outsider_ut_actions(env, app_ctx):
    from app.extensions import db
    from app.models import LMUser

    with app_ctx.app_context():
        outsider = LMUser(username="outsider", display_name="Outsider", password_hash="x")
        db.session.add(outsider)
        db.session.commit()
        outsider_id = outsider.id
    with env.client.session_transaction() as session:
        session["lm_user_id"] = outsider_id
    response = env.client.get(f"/lanmatrix/projects/{env.pid}/ut")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "无法访问项目" in html
    assert 'id="ut-enqueue"' not in html


def test_review_rejects_a_candidate_replaced_since_the_page_loaded(env):
    targets = _configure(env)
    [job_id] = _enqueue(env, targets["f"])
    original = _job(env, job_id)["current_attempt_id"]
    status, body = env.call("post", f"/jobs/{job_id}/revision",
                           json={"csv": GOOD.decode(), "note": "new candidate"})
    assert status == 202, body
    current = _job(env, job_id)["current_attempt_id"]
    assert current != original

    status, body = env.call("post", f"/jobs/{job_id}/review", json={
        "decision": "approve", "expected_attempt_id": None,
    })
    assert status == 409, body
    assert _job(env, job_id)["state"] == "awaiting_review"

    status, body = env.call("post", f"/jobs/{job_id}/review", json={
        "decision": "approve", "expected_attempt_id": original,
    })
    assert status == 409, body
    assert body["error"]["code"] == "VERSION_CONFLICT"
    assert _job(env, job_id)["state"] == "awaiting_review"

    status, body = env.call("post", f"/jobs/{job_id}/review", json={
        "decision": "approve", "expected_attempt_id": current,
    })
    assert status == 200, body
    assert _job(env, job_id)["state"] == "approved"


@pytest.mark.parametrize("role,expected", [
    ("reader", (False, False, False)),
    ("editor", (True, False, False)),
    ("reviewer", (False, True, False)),
    ("project_admin", (True, True, True)),
])
def test_project_shell_exposes_authoritative_action_capabilities(env, app_ctx, role, expected):
    import re

    from app.extensions import db
    from app.models import LMUser, ProjectMember

    with app_ctx.app_context():
        member = LMUser(username=role, display_name=role, password_hash="x")
        db.session.add(member)
        db.session.flush()
        db.session.add(ProjectMember(project_id=env.pid, user_id=member.id, role=role))
        db.session.commit()
        member_id = member.id
    with env.client.session_transaction() as session:
        session["lm_user_id"] = member_id
    response = env.client.get(f"/lanmatrix/projects/{env.pid}/ut")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    capabilities = json.loads(re.search(r"projectCapabilities: (\{[^\n]+\})", html).group(1))
    assert capabilities["view"] is True
    assert tuple(capabilities[key] for key in ("edit", "review", "configure")) == expected


def test_passing_generation_waits_for_review_then_approves(env):
    targets = _configure(env)
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "awaiting_review"
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [("GENERATOR", "PASS")]
    assert job["batch"]["status"] == "done"
    assert job["batch"]["provenance"] == {"test_rules_ref": "universal-test-rules@1"}

    _, targets_after = env.call("get", "/targets")
    latest = {t["function"]: t["latest_job"] for t in targets_after["data"]}
    assert latest["f"]["state"] == "awaiting_review" and latest["g"] is None

    status, body = env.call("post", f"/jobs/{job_id}/review", json={"decision": "approve"})
    assert status == 200 and body["data"]["state"] == "approved"
    status, body = env.call("post", f"/jobs/{job_id}/review", json={"decision": "reject",
                                                                     "note": "late"})
    assert status == 400 and body["error"]["code"] == "INVALID_STATE"


@pytest.mark.parametrize("archive_path,source_rel", [
    ("src/apl/a.c", "src/apl/a.c"),
    ("apl/a.c", "apl/a.c"),
    ("fst_19pfv3_Ver000008/src/apl/a.c", "src/apl/a.c"),
    ("Soft/apl/a.c", "apl/a.c"),
])
def test_uploaded_index_rebases_client_source_for_import_and_generation(env, monkeypatch, archive_path, source_rel):
    status, body = env.call("put", "/config", json={"manifest_path": "m.json"})
    assert status == 200, body
    data = (r"1,a.c,f,C:\AMS_work\N-O2611-PRS-131\work\fst_19pfv3_Ver000008\src\apl\a.c,"
            r"C:\work\WinAMS\src\apl\a.c\f" "\r\n").encode("cp932")
    zip_data = BytesIO()
    with zipfile.ZipFile(zip_data, "w") as archive:
        archive.writestr(archive_path, "int f(void) { return 1; }\n")
    status, body = env.call("post", "/sources", data={
        "source": (BytesIO(zip_data.getvalue()), "source.zip"),
        "index": (BytesIO(data), "index.csv"),
    })
    assert status == 200, body
    uploaded_index = Path(body["data"]["index_csv"])
    bridge_indices = []

    def index(manifest, index_csv, product_root):
        path = Path(index_csv)
        assert f",Soft/{source_rel}," in path.read_text(encoding="cp932")
        assert (Path(product_root) / source_rel).is_file()
        bridge_indices.append(path)
        return [{"row": 1, "callcnt": 1, "source_name": "a.c", "function": "f",
                 "source_rel": source_rel, "unit_rel": "WinAMS/src/apl/a.c/f"}]

    monkeypatch.setattr(env.bridge, "index", index)
    status, body = env.call("post", "/targets/import")
    assert status == 200 and body["data"] == {"total": 1, "added": 1, "removed": 0}
    _, targets = env.call("get", "/targets")
    [job_id] = _enqueue(env, targets["data"][0]["id"])
    assert _job(env, job_id)["state"] == "awaiting_review"
    assert len(bridge_indices) == 2
    assert all(not path.exists() for path in bridge_indices)
    assert uploaded_index.read_bytes() == data


def test_queued_batch_keeps_uploaded_source_and_index_after_replacement(env, app_ctx, monkeypatch):
    from app.models import LMUser

    def upload(return_value, count):
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w") as writer:
            writer.writestr("Product/src/apl/a.c", f"int f(void) {{ return {return_value}; }}\n")
        index = (f"{count},a.c,f," r"C:\work\Product\src\apl\a.c,C:\work\WinAMS\src\apl\a.c\f" "\n")
        status, body = env.call("post", "/sources", data={
            "source": (BytesIO(archive.getvalue()), "Product.zip"),
            "index": (BytesIO(index.encode("utf-8-sig")), "funcs.csv"),
        })
        assert status == 200, body
        return body["data"]

    status, body = env.call("put", "/config", json={"manifest_path": "m.json"})
    assert status == 200, body
    original = upload(1, 1)
    reads = []

    def index(manifest, index_csv, product_root):
        source_rel = "src/apl/a.c"
        row = Path(index_csv).read_text(encoding="cp932")
        reads.append(((Path(product_root) / source_rel).read_text(), row))
        return [{"row": 1, "callcnt": 1, "source_name": "a.c", "function": "f",
                 "source_rel": source_rel, "unit_rel": "WinAMS/src/apl/a.c/f"}]

    monkeypatch.setattr(env.bridge, "index", index)
    assert env.call("post", "/targets/import")[0] == 200
    _, targets = env.call("get", "/targets")
    with app_ctx.app_context():
        admin = LMUser.query.filter_by(is_system_admin=True).first()
        batch = pipeline.create_batch(env.pid, [targets["data"][0]["id"]], admin.id)
        batch_id = batch.id

    replacement = upload(2, 9)
    assert original["product_root"] != replacement["product_root"]
    assert original["index_csv"] != replacement["index_csv"]
    with app_ctx.app_context():
        assert len(pipeline.run_generation(batch_id)) == 1
    assert env.call("post", "/targets/import")[0] == 200
    assert reads[0] == reads[1]
    assert "return 1" in reads[1][0] and reads[1][1].startswith("1,a.c,f,")
    assert "return 2" in reads[2][0] and reads[2][1].startswith("9,a.c,f,")


def test_generating_job_exposes_ut_agent_live_progress(env, app_ctx):
    targets = _configure(env)
    [job_id] = _enqueue(env, targets["f"])
    assert "generation_progress" not in _job(env, job_id)
    with app_ctx.app_context():
        from app.extensions import db
        from app.models import UtJob

        job = db.session.get(UtJob, job_id)
        root = pipeline._generation_progress_dir(job.project_id, job.batch_id)
        job.state = UtJob.GENERATING
        db.session.commit()
    assert env.bridge.progress_dir == root

    progress = _job(env, job_id)["generation_progress"]
    assert progress["project"] is None and progress["function"] is None

    snapshot = {"schema": "ut-agent.generation-progress/1", "target": "f",
                "phase": "solving", "obligations_done": 3, "obligations_total": 8,
                "steps_used": 2_000_000, "step_limit": 250_000_000,
                "updated_at": "2026-10-23T04:00:00+00:00"}
    root.mkdir(parents=True, exist_ok=True)
    (root / "f.json").write_text(json.dumps(snapshot), encoding="utf-8")
    (root / "__project__.json").write_text("{\"schema\": \"other/1\"}", encoding="utf-8")
    progress = _job(env, job_id)["generation_progress"]
    assert progress["function"] == snapshot
    assert progress["project"] is None
    assert progress["observed_at"].endswith("Z")


def test_the_budget_forecast_is_recorded_and_never_gates_the_job(env, app_ctx):
    targets = _configure(env)
    [job_id] = _enqueue(env, targets["f"])
    with app_ctx.app_context():
        from app.extensions import db
        from app.models import UtJob

        job = db.session.get(UtJob, job_id)
        root = pipeline._generation_progress_dir(job.project_id, job.batch_id)
        history = pipeline._forecast_history_dir(job.project_id, job.batch_id)

        # History comes from earlier jobs only, and only a budget exhaustion counts.
        assert env.bridge.history_dir == history
        assert json.loads((history / "f.json").read_text(encoding="utf-8")) == {}

        observed = json.loads((root / "forecast.json").read_text(encoding="utf-8"))
        assert observed["intervene"] is True and observed["intervening"] == ["f"]
        assert observed["schema"] == "ut-agent.progress-forecast/1"
        # Server paths stay server-side: only the verdict is kept.
        assert "snapshot" not in observed["functions"]["f"]
        # Advisory only: the job reached its normal human gate.
        assert job.state == UtJob.AWAITING_REVIEW

    assert _job(env, job_id)["timing"]["generation_forecast"]["intervening"] == ["f"]


def test_forecast_history_remembers_only_a_previous_budget_exhaustion(env, app_ctx):
    targets = _configure(env)
    [first] = _enqueue(env, targets["f"])
    with app_ctx.app_context():
        from app.extensions import db
        from app.models import UtJob

        previous = db.session.get(UtJob, first)
        assert pipeline._forecast_history(previous) == {}
        previous.reason = ("生成失败：GENERATION_BUDGET_EXHAUSTED: f: semantic evaluation "
                           "exceeded 250000000 steps")
        db.session.commit()
        # A later job for the same target only needs identity, not a row.
        newer = SimpleNamespace(id=previous.id + 1, project_id=previous.project_id,
                                target_id=previous.target_id)

        history = pipeline._forecast_history(newer)
        assert history == {"budget_exhausted": True, "source_job": previous.id}

        previous.reason = "生成器未产出 TestCsv（NEEDS_REVIEW）：ValueError: CSV projection error"
        previous.witness = {"handoff": {"budget": {"budget_exhausted": True}}}
        db.session.commit()
        assert pipeline._forecast_history(newer) == {
            "budget_exhausted": True, "source_job": previous.id
        }

        previous.witness = {"handoff": {"budget": {"budget_exhausted": True, "operator_stop": True}}}
        db.session.commit()
        assert pipeline._forecast_history(newer) == {}


def test_coverage_gap_without_a_missing_case_does_not_call_the_model(env, monkeypatch):
    targets = _configure(env)
    env.bridge.coverage_rows = 2
    monkeypatch.setattr(provider, "chat", lambda *args, **kwargs: pytest.fail("coverage is not a missing-case repair"))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "needs_human" and job["repair_rounds"] == 0
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [("GENERATOR", "FAIL")]
    assert "C1 < 100%" in job["reason"]
    assert env.bridge.executions == 1


def test_missing_cases_on_a_pass_go_to_the_model_until_claimed_or_declined(env, monkeypatch):
    targets = _configure(env)
    env.bridge.gaps = [GAP, dict(GAP, obligation_id="b2:T"),
                       dict(GAP, obligation_id="b3:T", gap_class="SEMANTIC_EVIDENCE")]
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(messages[1]["content"])
        return _llm_reply(_row("b1:T"), declined=["b2:T"])

    monkeypatch.setattr(provider, "chat", fake_chat)
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    # One round claims b1:T and declines b2:T; the evidence gap is never offered.
    assert len(calls) == 1 and "b3:T" not in calls[0].split("## 现有数据行")[0].split("## 待补缺口")[1]
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [
        ("GENERATOR", "PASS"), ("LLM", "FAIL")]
    assert job["state"] == "needs_human" and job["repair_rounds"] == 1
    assert "EXPECTED_VALUE_PENDING" in job["reason"] or "blank expected" in job["reason"]


def test_budget_exhaustion_with_no_reference_rows_calls_local_model_before_host(env, monkeypatch):
    targets = _configure(env)
    env.bridge.generated = b"".join(GOOD.splitlines(keepends=True)[:2])
    env.bridge.gaps = [dict(GAP, budget_handoff=True)]
    generate = env.bridge.generate
    check = env.bridge.check

    def generate_budget_exhausted(*args, **kwargs):
        result = generate(*args, **kwargs)
        result["units"][0].update(status="NEEDS_REVIEW", budget_exhausted=True)
        return result

    def check_seed(candidate, **kwargs):
        result = check(candidate, **kwargs)
        if Path(candidate).read_bytes() == env.bridge.generated:
            result.update(verdict="FAIL", rows=0, input_repair_seed=True,
                          issues=[{"code": "FORMAT_NO_DATA_ROWS", "severity": "error", "repairable": True}],
                          input_ranges={"contract": {"contract": "ut-agent.input-domains/1", "columns": [
                              {"index": 1, "column": "x", "status": "PROVEN", "min": 0, "max": 255}]}})
        return result

    reply = _llm_reply(dict(_row("b1:T"), base_row=0))
    calls = []

    def fake_chat(messages, **kwargs):
        assert kwargs["local_only"] and env.bridge.executions == 0
        assert "base_row 0" in messages[1]["content"]
        calls.append(messages)
        return f"```json\n{reply}\n```" if len(calls) == 1 else reply

    monkeypatch.setattr(env.bridge, "generate", generate_budget_exhausted)
    monkeypatch.setattr(env.bridge, "check", check_seed)
    monkeypatch.setattr(provider, "chat", fake_chat)
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert len(calls) == 2 and env.bridge.executions == 1
    assert job["repair_rounds"] == 2
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [
        ("GENERATOR", "FAIL"), ("LLM", "INVALID"), ("LLM", "FAIL")]


def test_rejected_witness_stays_out_of_current_candidate_and_winams(env, monkeypatch):
    targets = _configure(env)
    env.bridge.gaps = [GAP]
    replies = [_llm_reply(_row("b1:T", "2")), _llm_reply(_row("b1:T", "5"))]
    seen = []

    def chat(messages, **kwargs):
        seen.append(messages[1]["content"])
        return replies.pop(0)

    monkeypatch.setattr(provider, "chat", chat)
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "needs_human" and job["repair_rounds"] == 2
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [
        ("GENERATOR", "PASS"), ("LLM", "FAIL"), ("LLM", "FAIL")]
    assert env.bridge.executions == 2
    generator, rejected, accepted = job["attempts"]
    assert rejected["has_csv"] and "INPUT_WITNESS_REJECTED" in [
        issue["code"] for issue in rejected["check"]["issues"]]
    assert accepted["reviser"]["parent_attempt_id"] == generator["id"]
    assert rejected["reviser"]["parent_attempt_id"] == generator["id"]
    assert "x must equal 5" in seen[1] and '"observed": false' in seen[1]
    assert '"I1": "2"' in seen[1]
    status, body = env.call("get", f"/jobs/{job_id}/attempts/{accepted['id']}/csv",
                            query_string={"format": "text"})
    assert status == 200 and ",2," not in body["data"]["text"] and ",5," in body["data"]["text"]


def test_a_claim_without_current_checker_evidence_goes_to_a_human(env, monkeypatch):
    targets = _configure(env)
    env.bridge.gaps = [GAP]
    original_check = env.bridge.check

    def no_proof(*args, **kwargs):
        result = original_check(*args, **kwargs)
        result.pop("candidate_witnesses", None)
        return result

    env.bridge.check = no_proof
    monkeypatch.setattr(provider, "chat", lambda *a, **k: _llm_reply(_row("b1:T")))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "needs_human" and env.bridge.executions == 1
    assert [attempt["origin"] for attempt in job["attempts"]] == ["GENERATOR"]
    assert "未处理 1" in job["reason"]


def test_declines_of_a_rejected_proposal_do_not_close_gaps(env, monkeypatch):
    targets = _configure(env)
    env.bridge.gaps = [GAP, dict(GAP, obligation_id="b2:T")]
    replies = [_llm_reply(_row("b1:T", "2"), declined=["b2:T"]),
               _llm_reply(_row("b1:T", "5")),
               _llm_reply(declined=["b2:T"])]
    monkeypatch.setattr(provider, "chat", lambda *a, **k: replies.pop(0))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    # The rejected round's decline is discarded with its rows, so b2:T is
    # offered again until a round on the accepted lineage declines it.
    assert job["state"] == "needs_human" and job["repair_rounds"] == 2
    assert len(replies) == 1
    assert "未处理 1" in job["reason"]


def test_a_stored_witness_only_counts_for_its_own_csv():
    check = {"completeness": {"unresolved": [GAP]}, "candidate_sha256": "a",
             "candidate_witnesses": {"contract": "ut-agent.candidate-witness/1",
                                     "evidence": {"identified": True}, "candidate_sha256": "a",
                                     "witnessed_obligation_ids": ["b1:T"]}}
    assert pipeline.gap_status(check, [], "a")["open"] == []
    assert pipeline.gap_status(check, [], "b")["open"] == [GAP]


def test_prompt_budget_failure_stops_without_a_model_round(env, monkeypatch):
    targets = _configure(env)
    env.bridge.gaps = [GAP]
    monkeypatch.setattr(pipeline.repair, "_MAX_PROMPT_CHARS", 1)
    monkeypatch.setattr(provider, "chat", lambda *a, **k: pytest.fail("model must not run"))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "needs_human" and job["repair_rounds"] == 0
    last = job["attempts"][-1]
    assert last["reviser"]["code"] == "PROMPT_BUDGET_EXCEEDED"
    assert last["reviser"]["model_contacted"] is False and last["verdict"] == "BLOCKED"
    assert env.bridge.executions == 1


def test_oracle_mismatch_is_not_rewritten_or_sent_to_the_model(env, monkeypatch):
    targets = _configure(env)
    env.bridge.generated = BAD
    monkeypatch.setattr(provider, "chat", lambda *a, **k: pytest.fail("LLM must not run"))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "needs_human" and job["repair_rounds"] == 0
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [("GENERATOR", "FAIL")]
    assert env.bridge.executions == 1
    assert "ORACLE_MISMATCH" in {issue["code"] for issue in job["attempts"][0]["check"]["issues"]}


def test_a_generated_oracle_mismatch_goes_to_a_human_not_the_model(env, monkeypatch):
    targets = _configure(env)
    env.bridge.generated = BAD
    monkeypatch.setattr(provider, "chat", lambda *a, **k: pytest.fail("LLM must not run"))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [("GENERATOR", "FAIL")]
    assert job["state"] == "needs_human" and job["repair_rounds"] == 0
    assert "mismatch" in job["reason"]


@pytest.mark.parametrize("code", ["COVERAGE_C0_INCOMPLETE", "EXECUTION_PATH_DIVERGED"])
def test_mismatches_beside_input_evidence_are_not_overwritten(env, monkeypatch, code):
    targets = _configure(env, rounds=1)
    env.bridge.generated = BAD
    env.bridge.extra_codes = (code,)
    monkeypatch.setattr(provider, "chat", lambda *a, **k: pytest.fail("oracle mismatch is not row repair"))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert [(a["origin"], a["verdict"]) for a in job["attempts"]] == [("GENERATOR", "FAIL")]
    assert job["state"] == "needs_human"
    assert job["attempts"][0]["csv_sha256"]


def test_human_expected_values_are_never_overwritten(env, monkeypatch):
    targets = _configure(env, rounds=1)
    env.bridge.generated = BAD
    monkeypatch.setattr(provider, "chat", lambda *a, **k: pytest.fail("LLM must not run"))
    [job_id] = _enqueue(env, targets["f"])
    assert _job(env, job_id)["state"] == "needs_human"
    status, _ = env.call("post", f"/jobs/{job_id}/revision", json={"csv": BAD.decode("cp932")})
    assert status == 202
    job = _job(env, job_id)
    assert job["state"] == "needs_human"
    assert [a["origin"] for a in job["attempts"]] == ["GENERATOR", "HUMAN"]


def test_the_generator_intent_manifest_feeds_the_completeness_check(env, tmp_path):
    targets = _configure(env)
    manifest = tmp_path / "test-intents.json"
    manifest.write_text("{}", encoding="utf-8")
    generate = env.bridge.generate

    def generate_with_intents(*args, **kwargs):
        document = generate(*args, **kwargs)
        for unit in document["units"]:
            unit["intent_manifest"] = str(manifest)
        return document

    env.bridge.generate = generate_with_intents
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "awaiting_review"
    assert env.bridge.last_execute["intents"] == manifest


def test_exhausted_rounds_hand_over_to_a_human(env, monkeypatch):
    targets = _configure(env, rounds=2)
    env.bridge.gaps = [GAP, dict(GAP, obligation_id="b2:T")]
    replies = [_llm_reply(_row("b1:T", "2")), _llm_reply(_row("b1:T", "2"))]
    monkeypatch.setattr(provider, "chat", lambda *a, **k: replies.pop(0))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "needs_human" and job["repair_rounds"] == 2
    assert "INPUT_WITNESS_REJECTED" in job["reason"]
    assert job["attempts"][0]["origin"] == "GENERATOR"

    status, body = env.call("post", f"/jobs/{job_id}/review", json={"decision": "approve"})
    assert status == 400 and body["error"]["code"] == "VALIDATION_ERROR"

    # A failing human revision returns to the human instead of the model.
    status, _ = env.call("post", f"/jobs/{job_id}/revision",
                         json={"csv": BAD.decode("cp932"), "note": "try"})
    assert status == 202
    assert _job(env, job_id)["state"] == "needs_human"
    env.bridge.coverage_rows = 0
    status, _ = env.call("post", f"/jobs/{job_id}/revision",
                         json={"csv": GOOD.decode("cp932").replace("\r\n", "\n")})
    job = _job(env, job_id)
    # A successful replay does not close the still-unproven input obligations.
    assert status == 202 and job["state"] == "needs_human"
    assert job["last_verdict"] == "PASS" and job["repair_rounds"] == 2
    assert job["attempts"][-1]["check"]["completeness"]["unresolved_count"] == 2
    assert job["attempts"][-1]["origin"] == "HUMAN"
    status, body = env.call("post", f"/jobs/{job_id}/review", json={"decision": "reject"})
    assert status == 400
    status, body = env.call("post", f"/jobs/{job_id}/review",
                            json={"decision": "reject", "note": "期望值来源不明"})
    assert body["data"]["state"] == "rejected"


def test_blocked_environment_does_not_consume_rounds(env, monkeypatch):
    targets = _configure(env)
    env.bridge.execution_status = "BLOCKED"
    monkeypatch.setattr(provider, "chat", lambda *a, **k: pytest.fail("LLM must not run"))
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "blocked" and job["repair_rounds"] == 0
    assert "ASSET_MISSING" in job["reason"]

    env.bridge.execution_status = "EXECUTED"
    status, _ = env.call("post", f"/jobs/{job_id}/retry")
    assert status == 202
    assert _job(env, job_id)["state"] == "awaiting_review"
    assert env.bridge.executions == 2


def test_unreachable_model_is_an_error_and_retry_resumes_repair(env, monkeypatch):
    targets = _configure(env)
    env.bridge.gaps = [GAP]

    def down(*args, **kwargs):
        raise provider.ProviderError("connection refused")

    monkeypatch.setattr(provider, "chat", down)
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "error" and job["repair_rounds"] == 0

    monkeypatch.setattr(provider, "chat", lambda *a, **k: _llm_reply(_row("b1:T")))
    status, _ = env.call("post", f"/jobs/{job_id}/retry")
    assert status == 202
    job = _job(env, job_id)
    assert job["repair_rounds"] == 1
    assert job["state"] in {"awaiting_review", "needs_human"}
    assert any(attempt["origin"] == "LLM" for attempt in job["attempts"])


def test_generation_outcomes_reach_a_human(env):
    targets = _configure(env)
    env.bridge.generated = None
    [job_id] = _enqueue(env, targets["g"])
    job = _job(env, job_id)
    assert job["state"] == "needs_human" and job["generation_status"] == "UNSUPPORTED"
    assert "loop construct" in job["reason"]

    env.bridge.generate_error = "extractor crashed"
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "error" and job["batch"]["status"] == "failed"
    status, body = env.call("post", f"/jobs/{job_id}/retry")
    assert status == 400 and body["error"]["code"] == "INVALID_STATE"


@pytest.mark.parametrize("returned", ["src/b.c", ""])
def test_generated_unit_from_another_source_is_rejected(env, returned):
    targets = _configure(env)
    # The live index now maps the queued function name to a different (or no) source.
    env.bridge.source_rel = returned
    [job_id] = _enqueue(env, targets["f"])
    job = _job(env, job_id)
    assert job["state"] == "error" and job["batch"]["status"] == "failed"
    assert "重新导入索引" in job["batch"]["error"]
    assert job["attempts"] == [] and env.bridge.executions == 0


def _queue_down(*args, **kwargs):
    raise ConnectionError("queue unavailable")


def test_failed_batch_enqueue_leaves_no_active_job(env, monkeypatch):
    from app.jobqueue import ut_tasks

    targets = _configure(env)
    with monkeypatch.context() as patch:
        patch.setattr(ut_tasks, "ut_generate_batch", _queue_down)
        status, body = env.call("post", "/batches", json={"target_ids": [targets["f"]]})
    assert status == 503 and body["error"]["code"] == "DISPATCH_FAILED"
    _, jobs = env.call("get", "/jobs")
    [listed] = jobs["data"]
    job = _job(env, listed["id"])
    assert job["state"] == "error" and "投递后台任务失败" in job["reason"]
    assert job["batch"]["status"] == "failed"
    # Nothing is left active, so the function can be queued again at once.
    [job_id] = _enqueue(env, targets["f"])
    assert _job(env, job_id)["state"] == "awaiting_review"


@pytest.mark.parametrize("action", ["revision", "retry"])
def test_failed_job_enqueue_gates_the_job_for_retry(env, monkeypatch, action):
    from app.jobqueue import ut_tasks

    targets = _configure(env)
    if action == "retry":
        env.bridge.execution_status = "BLOCKED"
    [job_id] = _enqueue(env, targets["f"])
    env.bridge.execution_status = "EXECUTED"
    request = ({"json": {"csv": GOOD.decode(), "note": "edit"}} if action == "revision" else {})
    with monkeypatch.context() as patch:
        patch.setattr(ut_tasks, "ut_advance_job", _queue_down)
        status, body = env.call("post", f"/jobs/{job_id}/{action}", **request)
    assert status == 503 and body["error"]["code"] == "DISPATCH_FAILED"
    job = _job(env, job_id)
    assert job["state"] == "error" and "投递后台任务失败" in job["reason"]
    # The candidate survives, so an ordinary retry resumes once the queue is back.
    status, body = env.call("post", f"/jobs/{job_id}/retry")
    assert status == 202, body
    assert _job(env, job_id)["state"] == "awaiting_review"


def test_next_state_is_pure_and_total():
    complete = {"unresolved_count": 0, "unresolved": [], "output_pending_count": 0,
                "output_pending": [], "details_complete": True}
    fail = {"verdict": "FAIL", "completeness": complete, "issues": [
        {"code": "COVERAGE_C1_INCOMPLETE", "severity": "error", "repairable": True}]}
    assert pipeline.next_state(fail, "LLM", 0, 5)[0] == "repairing"
    assert pipeline.next_state(fail, "GENERATOR", 0, 0)[0] == "needs_human"
    assert pipeline.next_state(fail, "HUMAN", 0, 5)[0] == "needs_human"
    # Rows cannot fix expected values or the file format.
    empty = {"verdict": "FAIL", "completeness": complete, "issues": [
        {"code": "FORMAT_NO_DATA_ROWS", "severity": "error", "repairable": True}]}
    assert pipeline.next_state(empty, "GENERATOR", 0, 5)[0] == "repairing"
    for code in ("ORACLE_MISMATCH", "FORMAT_ENCODING", "FORMAT_INVALID"):
        other = {"verdict": "FAIL", "completeness": complete,
                 "issues": [{"code": code, "severity": "error", "repairable": True}]}
        assert pipeline.next_state(other, "LLM", 0, 5)[0] == "needs_human"
    passed = {"verdict": "PASS", "completeness": complete, "issues": []}
    gaps = {"missing": 1, "claimed": 0, "declined": 0, "open": [GAP]}
    assert pipeline.next_state(passed, "GENERATOR", 0, 5, gaps)[0] == "repairing"
    assert pipeline.next_state(passed, "LLM", 5, 5, gaps)[0] == "needs_human"
    assert pipeline.next_state(passed, "HUMAN", 0, 5, gaps)[0] == "needs_human"
    assert pipeline.next_state(passed, "GENERATOR", 0, 5)[0] == "awaiting_review"


def test_gap_status_counts_only_explicit_missing_cases():
    check = {"completeness": {"unresolved": [
        GAP, dict(GAP, obligation_id="b2:T"), dict(GAP, obligation_id="b3:T"),
        dict(GAP, obligation_id="b4:T", gap_class="SEMANTIC_EVIDENCE"),
        {"obligation_id": "b5:T"}]}}
    status = pipeline.gap_status(check, [{"claimed": ["b1:T"], "declined": ["b2:T", "b1:T"]}, None])
    assert (status["missing"], status["claimed"], status["declined"]) == (3, 1, 2)
    assert [item["obligation_id"] for item in status["open"]] == ["b3:T"]
    blocked = {"verdict": "BLOCKED", "issues": [
        {"code": "COVERAGE_MCDC_UNAVAILABLE", "severity": "error", "repairable": False}]}
    assert pipeline.next_state(blocked, "LLM", 0, 5)[0] == "needs_human"
    assert pipeline.next_state(blocked, "GENERATOR", 0, 5)[0] == "needs_human"


def test_historical_claims_cannot_close_a_gap_or_survive_csv_replacement():
    check = {"completeness": {"unresolved": [GAP]}}
    history = [{"claimed": ["b1:T"]}]
    assert pipeline.gap_status(check, history)["open"] == [GAP]
    check.update(candidate_sha256="current", candidate_witnesses={
        "contract": "ut-agent.candidate-witness/1", "evidence": {"identified": True},
        "candidate_sha256": "current", "witnessed_obligation_ids": ["b1:T"]})
    assert pipeline.gap_status(check, history)["witnessed"] == 1
    assert pipeline.gap_status(check, history)["open"] == []
    check["candidate_sha256"] = "replacement"
    assert pipeline.gap_status(check, history)["open"] == [GAP]


def _member(app_ctx, pid, role):
    from app.extensions import db
    from app.models import LMUser, ProjectMember

    with app_ctx.app_context():
        user = LMUser(username=f"ws-{role}", display_name=role, password_hash="x")
        db.session.add(user)
        db.session.flush()
        db.session.add(ProjectMember(project_id=pid, user_id=user.id, role=role))
        db.session.commit()
        return user.id


def _as(env, user_id):
    with env.client.session_transaction() as session:
        session["lm_user_id"] = user_id


def _ut_reviews(env, **query):
    resp = env.client.get("/api/v1/me/reviews", query_string=query, headers=env.headers)
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    return [r for r in data["reviews"] if r["kind"] == "ut_job"], data["queue_counts"]


def test_workspace_review_queue_routes_gated_jobs_to_members_who_can_act(env, app_ctx):
    from app.models import LMUser, Notification

    targets = _configure(env)
    [job_id] = _enqueue(env, targets["f"])
    with app_ctx.app_context():
        admin_id = LMUser.query.filter_by(is_system_admin=True).first().id
    reviewer = _member(app_ctx, env.pid, "reviewer")
    editor = _member(app_ctx, env.pid, "editor")
    reader = _member(app_ctx, env.pid, "reader")

    _as(env, reviewer)
    rows, counts = _ut_reviews(env)
    assert [r["id"] for r in rows] == [job_id] and counts["pending"] == 1
    row = rows[0]
    assert row["test_id"] == "f" and row["review_status"] == "pending"
    assert row["bulk_approvable"] is False and row["review_verdict"] == "PASS"
    assert row["link"] == f"/lanmatrix/projects/{env.pid}/tasks?job={job_id}"
    for user in (editor, reader):  # awaiting_review needs the review capability
        _as(env, user)
        assert _ut_reviews(env)[0] == []

    _as(env, reviewer)
    status, body = env.call("post", f"/jobs/{job_id}/review",
                            json={"decision": "reject", "note": "期望值不对"})
    assert status == 200, body
    assert _ut_reviews(env)[0] == []
    decided, counts = _ut_reviews(env, status="decided")
    assert [r["review_status"] for r in decided] == ["rejected"] and counts["decided"] == 1

    _as(env, admin_id)
    rejected, counts = _ut_reviews(env, role="requester", status="rejected")
    assert [r["review_note"] for r in rejected] == ["期望值不对"] and counts["rejected"] == 1
    with app_ctx.app_context():
        notes = (Notification.query.filter_by(user_id=admin_id, ref_type="ut_job")
                 .order_by(Notification.id).all())
        assert [n.type for n in notes] == ["task.finished", "review.rejected"]
        assert notes[0].link_url.endswith(f"/tasks?job={job_id}")

    from app.models import AuditLog
    with app_ctx.app_context():
        trail = [(a.action, a.actor_id) for a in
                 AuditLog.query.filter_by(project_id=env.pid).order_by(AuditLog.id)
                 if a.action.startswith("ut.")]
    assert trail == [("ut.config.update", admin_id), ("ut.targets.import", admin_id),
                     ("ut.batch.create", admin_id), ("ut.job.reject", reviewer)]

    resp = env.client.get("/api/v1/me/overview", headers=env.headers)
    card = next(p for p in resp.get_json()["data"]["projects"] if p["id"] == env.pid)
    assert (card["ut_targets"], card["ut_gates"], card["ut_approved"]) == (2, 0, 0)

    # An unknown status is the pending inbox for every source, never "all decided".
    assert _ut_reviews(env, role="requester", status="bogus")[0] == []


def test_gate_notifications_stop_after_membership_is_revoked(env, app_ctx):
    from app.extensions import db
    from app.models import LMUser, Notification, ProjectMember

    targets = _configure(env)
    editor = _member(app_ctx, env.pid, "editor")
    _as(env, editor)
    [job_id] = _enqueue(env, targets["f"])
    with app_ctx.app_context():
        assert Notification.query.filter_by(user_id=editor, ref_type="ut_job").count() == 1
        ProjectMember.query.filter_by(project_id=env.pid, user_id=editor).delete()
        db.session.commit()
        admin_id = LMUser.query.filter_by(is_system_admin=True).first().id
    _as(env, admin_id)
    status, body = env.call("post", f"/jobs/{job_id}/review",
                            json={"decision": "reject", "note": "retired"})
    assert status == 200, body
    with app_ctx.app_context():
        assert Notification.query.filter_by(user_id=editor, ref_type="ut_job").count() == 1


def test_editor_sees_jobs_that_need_a_revision(env, app_ctx, monkeypatch):
    targets = _configure(env, rounds=0)
    env.bridge.generated = BAD
    [job_id] = _enqueue(env, targets["f"])
    assert _job(env, job_id)["state"] == "needs_human"
    _as(env, _member(app_ctx, env.pid, "editor"))
    rows, _ = _ut_reviews(env)
    assert [(r["id"], r["needs_note"]) for r in rows] == [(job_id, True)]


def test_workspace_task_list_and_kpis_map_jobs_onto_run_statuses(env, app_ctx):
    targets = _configure(env, rounds=0)
    [passing] = _enqueue(env, targets["g"])           # awaiting_review
    env.bridge.generated = BAD
    [failing] = _enqueue(env, targets["f"])           # needs_human

    def tasks(**query):
        resp = env.client.get("/api/v1/me/tasks", query_string=query, headers=env.headers)
        assert resp.status_code == 200, resp.get_json()
        return [job["id"] for job in resp.get_json()["data"]["ut_jobs"]]

    assert sorted(tasks()) == sorted([passing, failing])
    assert tasks(status="failed") == [failing]
    assert tasks(status="passed") == [passing] and tasks(status="running") == []
    assert tasks(q="g") == [passing] and tasks(project_id=env.pid, mine="1") != []

    kpi = env.client.get("/api/v1/me/overview",
                         headers=env.headers).get_json()["data"]["kpi"]
    # A machine PASS may still be waiting for human review.
    assert (kpi["failed"], kpi["passed"], kpi["running"], kpi["total"]) == (1, 1, 0, 2)

    env.call("post", f"/jobs/{passing}/review", json={"decision": "approve"})
    assert tasks(status="passed") == [passing]
    env.call("post", f"/jobs/{failing}/review", json={"decision": "approve", "note": "override"})
    assert tasks(status="failed") == [failing]
    assert tasks(status="passed") == [passing]
    response = env.client.get("/api/v1/me/tasks?limit=1", headers=env.headers).get_json()["data"]
    assert len(response["tasks"]) + len(response["ut_jobs"]) == 1
    assert response["truncated"] is True
    _enqueue(env, targets["f"])
    card = next(p for p in env.client.get("/api/v1/projects").get_json()["data"]["projects"]
                if p["id"] == env.pid)
    home = next(p for p in env.client.get("/api/v1/me/overview").get_json()["data"]["projects"]
                if p["id"] == env.pid)
    assert card["ut_jobs_approved"] == home["ut_approved"] == 1
    assert card["ut_jobs_needs_human"] == 1


def test_recent_entry_limit_applies_across_both_execution_types():
    from app.services.ut_pipeline.workspace import recent_entries

    silver = [{"task_id": "T000001", "created_at": "2026-10-18T10:00:00Z"}]
    unit = [{"id": 1, "created_at": "2026-10-19T10:00:00Z"}]
    tasks, jobs, truncated = recent_entries(silver, unit, 1)
    assert tasks == [] and jobs == unit and truncated is True


@pytest.mark.parametrize("failure,status", [("environment", "error"), ("model", "failed")])
@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_review_does_not_reclassify_machine_evidence(env, monkeypatch, failure, status, decision):
    targets = _configure(env)
    if failure == "environment":
        env.bridge.execution_status = "BLOCKED"
    else:
        env.bridge.generated = BAD

        def down(*args, **kwargs):
            raise provider.ProviderError("offline")

        monkeypatch.setattr(provider, "chat", down)
    [job_id] = _enqueue(env, targets["f"])

    def snapshot():
        payload = env.client.get("/api/v1/me/tasks", query_string={"status": status}).get_json()["data"]
        counts = env.client.get("/api/v1/me/overview").get_json()["data"]["kpi"]
        return [j["id"] for j in payload["ut_jobs"]], counts[status]

    assert snapshot() == ([job_id], 1)
    response, body = env.call("post", f"/jobs/{job_id}/review",
                             json={"decision": decision, "note": "human assessment"})
    assert response == 200, body
    assert snapshot() == ([job_id], 1)

