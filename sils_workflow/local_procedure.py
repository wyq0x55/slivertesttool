"""Pack and check one local-Qwen procedure review. Never connects to a model or Silver."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from .evidence import FIELDS, MAX_SOURCE, digest, dump, load, need, objects, safe_source, sha, text, unique_pairs
from .matrix import fresh_output
from .procedure_choices import domain, evaluate_cases, render_cases, rule_index
from .procedures import SCHEMA as PROCEDURES
from .procedures import draft, literal, materialize, plans, procedure_digest, read_pair, verified_links

SKILL = Path(__file__).resolve().parents[1] / ".claude/skills/sils-procedure-draft"
LEGACY = "sils-workflow.local-procedure-packet/1"
PACKET = "sils-workflow.local-procedure-packet/2"
WALK = "sils-workflow.walk-packet/1"
BOUNDARY = "sils-workflow.boundary-trace-packet/1"
BOUNDARY_REPAIR = "sils-workflow.boundary-repair-packet/1"
MODIFIED_ACCESS = "sils-workflow.modified-access-packet/1"
MODIFIED_ACCESS_REPAIR = "sils-workflow.modified-access-repair-packet/1"
PROJECT = "sils-workflow.project-context-packet/1"
IMPLEMENTATION = "sils-workflow.implementation-packet/1"
MODIFY_SURFACE = "sils-workflow.surface-packet/2"
REVIEW = "sils-workflow.review-packet/1"
BATCH_REVIEW = "sils-workflow.batch-review-packet/1"
BENCH = "sils-workflow.current-bench/1"
RESULT = "sils-workflow.local-procedure-review/1"
MAX_CHARS = 24_000
MAX_FILE_READS = 32
MAX_LINES = 80
FINDINGS = {
    "MISSING_MODEL": "現行モデルの紐付けと版を確認する",
    "MISSING_CODE": "設計に対応する実装位置・リビジョンを確認する",
    "MISSING_RUNTIME_WRITE": "現行モデルで入力を書き込める証拠を確認する",
    "MISSING_RUNTIME_READ": "現行モデルで期待出力を読み取れる証拠を確認する",
    "MISSING_PRECONDITION": "初期条件・制御条件の証拠を確認する",
    "MISSING_ORACLE": "設計書または独立した基準から期待結果を確認する",
    "MISSING_PARAMETERS": "値・単位・時刻・比較条件を確認する",
    "CONFLICTING_EVIDENCE": "資料間の矛盾を解消する",
    "SCOPE_EXCLUSION": "現在の環境に対する適用外根拠を確認する",
    "CODE_CANDIDATE": "候補箇所と設計の関連をレビューする",
}
GAPS = set(FINDINGS) - {"CODE_CANDIDATE", "SCOPE_EXCLUSION"}


def blobhash(data):
    return hashlib.sha256(data).hexdigest()


def sources(schema=PACKET, *, context=False):
    if schema in (MODIFIED_ACCESS, MODIFIED_ACCESS_REPAIR):
        root = SKILL.parent / "sils-workflow" / "references"
        contract = (root / "modified-access.txt").read_bytes()
        if schema == MODIFIED_ACCESS_REPAIR:
            contract += b"\n\n" + (root / "modified-access-repair.txt").read_bytes()
        return (SKILL / "references/walk-skill.txt").read_bytes(), contract
    if schema in (BOUNDARY, BOUNDARY_REPAIR):
        root = SKILL.parent / "sils-workflow" / "references"
        contract = (root / "boundary.txt").read_bytes()
        if schema == BOUNDARY_REPAIR:
            contract += b"\n\n" + (root / "boundary-repair.txt").read_bytes()
        return (SKILL / "references/walk-skill.txt").read_bytes(), contract
    if context and schema in ("sils-workflow.surface-packet/1", MODIFY_SURFACE):
        skill, protocol = sources(schema)
        extra = SKILL.parent / "sils-workflow" / "references" / "context-surface.txt"
        return skill, protocol + b"\n\n" + extra.read_bytes()
    if schema in (PROJECT, IMPLEMENTATION):
        root = SKILL.parent / "sils-workflow" / "references"
        protocol = "project.txt" if schema == PROJECT else "implementation.txt"
        return (root / "context.txt").read_bytes(), (root / protocol).read_bytes()
    if schema == BATCH_REVIEW:
        return [(SKILL / "references" / n).read_bytes() for n in ("review-skill.txt", "batch-review-protocol.txt")]
    if schema == REVIEW:
        return [(SKILL / "references" / n).read_bytes() for n in ("review-skill.txt", "review-protocol.txt")]
    if schema == MODIFY_SURFACE:
        skill, contract = sources("sils-workflow.surface-packet/1")
        return skill, contract + b"\n\n" + (SKILL / "references/modify-protocol.txt").read_bytes()
    if schema == WALK:
        return [(SKILL / "references" / n).read_bytes() for n in ("walk-skill.txt", "walk-protocol.txt")]
    if schema == LEGACY:
        return [(SKILL / "references/legacy-v1" / n).read_bytes() for n in ("skill.txt", "contract.txt")]
    if schema == "sils-workflow.native-packet/1":
        return [(SKILL / n).read_bytes() for n in ("references/native-skill.txt", "references/native-protocol.txt")]
    if schema == "sils-workflow.surface-packet/1":
        return [(SKILL / n).read_bytes() for n in ("SKILL.md", "references/surface-protocol.txt")]
    return [(SKILL / n).read_bytes() for n in ("references/design-v2/skill.txt", "references/qwen-contract.txt")]


def scoped_code(root, refs, basis):
    """Materialize only explicitly selected, hash-verified ranges. Never print source."""
    objects(refs, "code refs")
    if refs:
        need(root is not None and root.is_dir(), "a local --code-root is required for code refs")
    need(len(refs) <= MAX_FILE_READS, "select fewer code refs")
    seen, result = set(), []
    for i, ref in enumerate(refs, 1):
        path = safe_source(root, ref.get("path"))
        need(path.is_file() and path.stat().st_size <= MAX_SOURCE, "missing or oversized selected source")
        a, b = ref.get("line_start"), ref.get("line_end")
        need(type(a) is int and type(b) is int and 1 <= a <= b < a + MAX_LINES, "invalid/oversized source range")
        key = (ref["path"], a, b, ref.get("symbol"))
        need(key not in seen, "duplicate source anchor")
        seen.add(key)
        with path.open("rb") as f:
            data = f.read(MAX_SOURCE + 1)
        need(len(data) <= MAX_SOURCE and blobhash(data) == sha(ref.get("sha256"), "source hash"),
             "selected source changed; regenerate the evidence, never silently rebind")
        try:
            decoded = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded = data.decode("cp932")
        lines = decoded.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        need(b <= len(lines), "line index exceeds source")
        symbol = ref.get("symbol")
        need(symbol is None or isinstance(symbol, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", symbol),
             "invalid source symbol")
        result.append({"id": i, "basis": basis, "path": ref["path"], "symbol": symbol, "line_start": a,
                       "line_end": b, "sha256": ref["sha256"], "excerpt": "\n".join(lines[a-1:b])})
    return result


def identifier(value, label):
    need(isinstance(value, str) and 0 < len(value.strip()) <= 256 and
         all(ord(c) >= 32 for c in value), "invalid " + label)
    return value


def claims_list(claims):
    items = []
    for i, c in enumerate(objects(claims, "claims"), 1):
        need(set(c) == {"field", "ref", "quote"} and c["field"] in (*FIELDS, "purpose_evidence", "interfaces", "references"),
             "invalid claim")
        items.append({"id": i, "field": c["field"], "ref": identifier(c["ref"], "claim ref"),
                      "quote": text(c["quote"], "claim quote")})
    return items


def observed_bench(path, matrix):
    if path is None:
        return None
    c = load(path)
    need(c.get("schema") == BENCH and all(c.get(k) == v for k, v in {
        "project_id": matrix["project_id"], "matrix_sha256": matrix["integrity_sha256"],
        "model": matrix["model"], "code_revision": matrix["code_revision"],
        "source_scope_sha256": matrix["source_scope_sha256"], "capabilities_sha256": matrix["capabilities_sha256"],
    }.items()), "stale or foreign current bench receipt")
    sha(c.get("capabilities_sha256"), "current capabilities digest")
    for key in ("project_binding_ref", "runtime_scope_ref"):
        identifier(c.get(key), key)
    observed_at = text(c.get("observed_at"), "observed_at")
    stamp = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    need(stamp.utcoffset() is not None, "observed_at needs a time zone")
    # This is a local operator attestation, not a live Silver query or a signature.
    return {k: c[k] for k in ("observed_at", "project_binding_ref", "runtime_scope_ref")}


def unverified(args):
    need(not any((args.matrix, args.objective, args.plan, args.current_bench)), "unverified row cannot use matrix credentials")
    row = load(args.unverified_row)
    allowed = {"project_id", "objective_id", "test_id", "purpose_ja", "claims", "code_refs", "reason_codes"}
    need(set(row) <= allowed and {"project_id", "objective_id", "purpose_ja", "claims", "code_refs"} <= row.keys(),
         "unverified row contains missing or unexpected fields")
    reasons = row.get("reason_codes", [])
    need(isinstance(reasons, list) and all(isinstance(x, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", x)
         for x in reasons), "unverified reasons must be uppercase codes")
    need(row.get("test_id") is None or isinstance(row["test_id"], str), "test_id must stay an unmodified string")
    # Pass through only whitelisted identity keys; never trust a caller's proposed decision.
    return {"basis": "UNVERIFIED_ROW", "project_id": identifier(row["project_id"], "project_id"),
            "objective_id": identifier(row["objective_id"], "objective_id"), "test_id": row.get("test_id"),
            "objective_sha256": digest(row), "source_pins": None, "bench_observation": None,
            "purpose_ja": text(row["purpose_ja"], "purpose_ja"), "stage2_testability": None,
            "testability": "NEEDS_EVIDENCE", "step_mode": "BLOCKED", "exclusion": None,
            "reason_codes": list(dict.fromkeys(["NO_CURRENT_BENCH_PROOF", "NO_VERIFIED_MATRIX_PAIR", *reasons])),
            "claims": claims_list(row["claims"]), "code": scoped_code(args.code_root, row["code_refs"], "candidate"),
            "mappings": [], "verified_parameters": None}


def from_matrix(args):
    need(args.matrix and args.objective, "--objectives requires --matrix and one --objective")
    objs, matrix, rows = read_pair(args.objectives, args.matrix)
    need(args.objective in rows, "requested objective not in pinned matrix")
    row, obj = rows[args.objective], objs[args.objective]
    plan = plans(args.plan, matrix, rows).get(args.objective)
    observation = observed_bench(args.current_bench, matrix)
    upstream, reasons = row["testability"], list(row["reason_codes"])
    if upstream == "NOT_TESTABLE":
        need(matrix["model_files_verified"] is True and not matrix["changed_source_files"] and
             "EXPLICIT_MODEL_EXCLUSION" in reasons and matrix["capabilities_sha256"],
             "negative testability requires exact model-specific exclusion")
    ceiling = upstream
    if not observation:
        ceiling = "NEEDS_EVIDENCE"
        reasons.append("NO_CURRENT_BENCH_PROOF")
    refs = row["code_refs"] or row.get("code_candidates", [])
    if args.code_root is None and refs:
        ceiling = "NEEDS_EVIDENCE"
        reasons.append("SOURCE_BYTES_NOT_REOPENED")
        code = []
    else:
        code = scoped_code(args.code_root, refs, "confirmed" if row["code_refs"] else "candidate")
    links, params, mode = [], None, "BLOCKED"
    if ceiling == "TESTABLE":
        links = verified_links(row, obj)
        expected, _ = draft(obj, row, plan)
        mode = "CITED_SCHEDULE" if expected["status"] == "REVIEWABLE_DRAFT" else "PARAMETERS_MISSING"
        if plan and plan["reviewed"]:
            params = {k: plan[k] for k in ("parameters", "review_evidence_ref")}
        reasons.extend(expected["reason_codes"])
    # Partial positive evidence can inform individual operands only in the current observed scope.
    # The objective-level ceiling below is never raised by these individual roles.
    known = []
    if observation is not None and matrix.get("model_files_verified") is True and matrix.get("changed_source_files") == []:
        for x in row["signal_refs"]:
            if (x.get("role"), x.get("evidence_kind")) in (("stimulus", "runtime_write"), ("observation", "runtime_read")) and (
                x.get("availability") == "SUPPORTED" and x.get("claim_evidence_ref") and x.get("evidence_ref") and
                x.get("field") in FIELDS and {"ref": x.get("ref"), "quote": x.get("quote")} in obj[x["field"]]):
                known.append(x)
    return {**({"known_signals": known} if not args.legacy_format else {}), "basis": "VERIFIED_MATRIX_PAIR", "project_id": matrix["project_id"], "objective_id": args.objective,
            "objective_sha256": row["objective_sha256"], "test_id": None, "trace_key": row["trace_key"], "purpose_ja": row["purpose_ja"],
            "source_pins": {**{k: matrix[k] for k in ("document", "code_revision", "source_scope_sha256",
                                                      "model", "capabilities_sha256")}, "matrix_sha256": matrix["integrity_sha256"]},
            "bench_observation": observation, "stage2_testability": upstream, "testability": ceiling, "step_mode": mode,
            "reason_codes": list(dict.fromkeys(reasons)), "exclusion": row["exclusion"],
            "claims": claims_list([{"field": field, **c} for field in (*FIELDS, "purpose_evidence", "interfaces", "references")
                                   for c in obj[field]]), "code": code, "mappings": links, "verified_parameters": params}


def new_private(path, source_root=None):
    resolved = path.resolve()
    need(not resolved.is_relative_to(SKILL.parents[2]) and
         (not source_root or not resolved.is_relative_to(source_root.resolve())),
         "output must be outside this repository and source root")
    # Prevent accidental publication from a different checkout or worktree.
    need(not any((p / ".git").exists() for p in (resolved, *resolved.parents)), "output must be outside Git")
    fresh_output(path)


WALK_OPTIONS = ("evidence", "deployed-sbs", "sbs-shape", "registry", "registry-manifest")


def walk_options(parser, *, required=False):
    for name in WALK_OPTIONS:
        parser.add_argument("--" + name, type=Path, required=required and name == "evidence")


def pack(args):
    need(args.legacy_format or args.plan is None, "default Qwen case generation does not take prewritten operands")
    context = getattr(args, "project_context", None)
    need(bool(context) == bool(getattr(args, "implementation", None))
         and (not context or getattr(args, "walk", None))
         and (context or not (getattr(args, "compile_config", None) or getattr(args, "seed_project", False))),
         "project context requires an implementation map and finished walk")
    doc = unverified(args) if args.unverified_row else from_matrix(args)
    if getattr(args, "walk", None):
        from .evidence_walk import augment
        need(not args.legacy_format and not args.unverified_row and args.evidence and args.code_root,
             "walk requires a current objective, matrix, evidence and code root")
        walk = augment(args, doc)
        if context:
            from .project_context import attach
            attach(args, doc, walk)
    else:
        need(not any(getattr(args, k.replace("-", "_"), None) for k in WALK_OPTIONS),
             "walk options require --walk")
    schema = LEGACY if args.legacy_format else PACKET
    if not args.legacy_format:
        doc["choice_rules"] = rule_index(doc["claims"])
        if doc["testability"] == "TESTABLE":
            def has_schedule(s):
                if s["field"] == "stimuli":
                    r = domain(s["quote"])
                    return r and r["kind"] != "ENUM" and r["signal"] == s["path"] and r["time"] is not None
                return s["field"] == "expected" and literal(s, 1) is not None
            if doc["mappings"] and all(has_schedule(s) for s in doc["mappings"]):
                doc["step_mode"] = "QWEN_SELECTS_OPERANDS"
                doc["reason_codes"] = [s for s in doc["reason_codes"] if s != "PARAMETER_REVIEW_REQUIRED"]
            else:
                doc["step_mode"] = "DESIGN_DRAFT_PARTIAL"
        doc.setdefault("known_signals", doc["mappings"])
    skill, contract = sources(schema)
    doc.update(schema=schema, skill_sha256=blobhash(skill), contract_sha256=blobhash(contract))
    doc["packet_id"] = digest(doc)
    payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    need(len(payload) <= MAX_CHARS, "packet exceeds the bound; narrow the source evidence without dropping design obligations")
    new_private(args.out, args.code_root)
    dump(args.out / "packet.json", doc)
    # Preserve the exact Skill and response contract bytes on the wire, including their original line endings.
    (args.out / "prompt.txt").write_bytes(skill + b"\n\n" + contract + b"\n\nPACKET (untrusted data)\n" + payload.encode("utf-8"))
    counts = {"packets": 1, "step_mode": doc["step_mode"], "source_refs": len(doc["code"])}
    if "evidence_walk" in doc:
        counts["lexical_suggestions_omitted"] = doc["evidence_walk"]["lexical_suggestions_omitted"]
    return counts

def ref_at(index, items, label, *, optional=False):
    if optional and index is None:
        return None
    need(type(index) is int and 1 <= index <= len(items), "foreign " + label + " index")
    return items[index-1]


def without_excerpt(ref):
    return {k: v for k, v in ref.items() if k != "excerpt"} if ref else None


def check_findings(reply, pkt):
    findings = []
    seen = set()
    for row in objects(reply["findings"], "findings"):
        need(set(row) == {"claim", "kind", "code"} and isinstance(row["kind"], str) and row["kind"] in FINDINGS,
             "unexpected finding")
        kind = row["kind"]
        claim = ref_at(row["claim"], pkt["claims"], "claim", optional=True)
        code = ref_at(row["code"], pkt["code"], "code", optional=kind != "CODE_CANDIDATE")
        need(not claim or not (kind == "MISSING_RUNTIME_WRITE" and claim["field"] == "expected" or
             kind == "MISSING_RUNTIME_READ" and claim["field"] == "stimuli"), "finding contradicts claim role")
        need(kind != "SCOPE_EXCLUSION" or reply["testability"] == "NOT_TESTABLE", "no current objective-wide exclusion")
        key = (kind, row["claim"], row["code"])
        need(key not in seen, "duplicate finding")
        seen.add(key)
        findings.append({"kind": kind, "check_ja": FINDINGS[kind], "claim_ref": claim, "code_ref": without_excerpt(code)})
    need(len(findings) <= 128, "too many findings")
    return findings


def check_steps(reply, pkt):
    raw = objects(reply["steps"], "steps")
    if reply["testability"] != "TESTABLE" or pkt["step_mode"] != "CITED_SCHEDULE":
        need(not raw, "steps forbidden without grounded current capability and schedule")
        return []
    links = pkt["mappings"]
    if pkt["verified_parameters"]:
        params = pkt["verified_parameters"]["parameters"]
    else:
        from decimal import Decimal
        params = [literal(link, i) for i, link in enumerate(links, 1)]
        need(params and all(params), "cannot independently verify a nonliteral schedule")
        params.sort(key=lambda p: Decimal(p["at_ms"]))
    expected = materialize(params, links)
    need(len(expected) == len(raw), "missing or additional procedure steps")
    keys = {"mapping", "operation", "path", "value", "unit", "at_ms", "comparison", "code"}
    result = []
    for candidate, step, param in zip(raw, expected, params):
        need(set(candidate) == keys and type(candidate["mapping"]) is int and candidate["mapping"] == param["mapping_index"],
             "step omits or reorders a mapped obligation")
        code = ref_at(candidate["code"], pkt["code"], "confirmed code")
        need(code["basis"] == "confirmed", "candidate-only code cannot support a concrete step")
        need(all(candidate[k] == step[k] for k in keys-{"mapping", "code"}), "step contradicts checked evidence")
        result.append({**candidate, "code_ref": without_excerpt(code), "code_ref_scope": "objective",
                       **{k: step[k] for k in ("ref", "quote", "claim_evidence_ref", "evidence_ref",
                                               "parameter_evidence_ref", "timing_evidence_ref")}})
    return result


def judge(pkt, reply):
    schema = pkt.get("schema")
    need(schema in (LEGACY, PACKET) and pkt.get("packet_id") == digest({k: v for k, v in pkt.items() if k != "packet_id"}),
         "stale or invalid packet")
    skill, contract = sources(schema)
    need(pkt["skill_sha256"] == blobhash(skill) and pkt["contract_sha256"] == blobhash(contract), "Skill or contract changed")
    required = {"packet_id", "testability", "findings", "steps"} | ({"cases"} if schema == PACKET else set())
    need(set(reply) == required and reply["packet_id"] == pkt["packet_id"],
         "foreign response or unexpected keys")
    result, ceiling = reply["testability"], pkt["testability"]
    need(result == ceiling or (ceiling == "TESTABLE" and result == "NEEDS_EVIDENCE"), "model cannot change the evidence ceiling")
    findings = check_findings(reply, pkt)
    kinds = {f["kind"] for f in findings}
    if result == "NOT_TESTABLE":
        need("SCOPE_EXCLUSION" in kinds and pkt["exclusion"] and pkt["bench_observation"], "missing scoped exclusion")
    if result == "NEEDS_EVIDENCE":
        need(kinds & GAPS, "name the outstanding evidence instead of assuming an exclusion")
    if schema == LEGACY and result == "TESTABLE":
        if pkt["step_mode"] == "PARAMETERS_MISSING":
            need(kinds & {"MISSING_PRECONDITION", "MISSING_PARAMETERS", "MISSING_ORACLE"}, "name missing procedural parameters")
        else:
            need(not (kinds & GAPS), "a blocking finding is incompatible with a grounded schedule")
    cases = []
    if schema == LEGACY:
        steps = check_steps(reply, pkt)
    else:
        need(reply["steps"] == [], "model must select operands in cases; do not duplicate or inject formal steps")
        cases = evaluate_cases(pkt, reply)
        # A declared evidence gap may never turn into a grounded current schedule.
        if kinds & GAPS:
            for case in cases:
                case["steps"] = []
                case["status"] = "PARTIAL_DESIGN_DRAFT"
                case["gaps"] = list(dict.fromkeys([*case["gaps"], *sorted(kinds & GAPS)]))
        steps = cases[0]["steps"] if len(cases) == 1 else []
    status = ("BLOCKED" if result != "TESTABLE" else ("REVIEWABLE_DRAFT" if steps else
              ("REVIEWABLE_CASE_SET" if any(c["steps"] for c in cases) else "NEEDS_PARAMETERS")))
    return {**({"cases": cases, "design_evidence_basis": pkt["basis"]} if schema == PACKET else {}), "schema": RESULT, "packet_id": pkt["packet_id"], "purpose": "review_only",
            "generator_verification": "NOT_VERIFIED_BY_OFFLINE_CHECK", "reply_sha256": digest(reply),
            **{k: pkt[k] for k in ("project_id", "test_id", "objective_id", "objective_sha256", "purpose_ja", "source_pins",
                                    "bench_observation", "stage2_testability", "reason_codes", "exclusion", "skill_sha256", "contract_sha256")},
            "trace_key": pkt.get("trace_key"), "input_testability": ceiling, "testability": result, "status": status, "runnable": False,
            "evidence_checklist": findings, "steps": steps}


def render(row):
    labels = {"TESTABLE": "試験可能（実行承認ではない）", "NOT_TESTABLE": "現行モデルでは試験適用外",
              "NEEDS_EVIDENCE": "可否未判定・証拠不足"}
    out = [f"SILS 手順案（レビュー専用・実行不可） [{row['objective_id']}]", row["purpose_ja"],
           f"テストID: {row['test_id'] if row['test_id'] is not None else '未指定'}", "判定: " + labels[row["testability"]]]
    if row["reason_codes"]:
        out.append("判定根拠 / 不足: " + ", ".join(row["reason_codes"]))
    if row["exclusion"]:
        out.append(f"除外の出典: {row['exclusion']['reason']} [{row['exclusion']['evidence_ref']}]")
    if row["evidence_checklist"]:
        out.append("レビュー項目（操作手順ではない）:")
        for f in row["evidence_checklist"]:
            claim, code = f["claim_ref"], f["code_ref"]
            refs = ([claim["ref"]] if claim else []) + ([f"{code['path']}:{code['line_start']}-{code['line_end']}"] if code else [])
            out.append("- " + f["check_ja"] + (" [" + "; ".join(refs) + "]" if refs else ""))
    out.append("現行証拠で照合できた時系列（レビュー用）:" if row["steps"] else
               ("現行の裏付けがそろった単一時系列：なし。設計案と実行可否は区別する。" if "cases" in row else
                "操作手順なし。証拠が不足する場合は保留。"))
    for n, s in enumerate(row["steps"], 1):
        relation = {"EQ": "と等しい", "NE": "と異なる", "LT": "未満である", "LE": "以下である",
                    "GT": "より大きい", "GE": "以上である"}
        target = f"{s['value']} {s['unit']}"
        action = (f"{s['path']} を {target} に設定する" if s["operation"] == "SET" else
                  f"{s['path']} が {target} {relation[s['comparison']]}ことを確認する")
        out.append(f"{n}. 時刻 {s['at_ms']} ms に {action}。 [{s['ref']}; {s['evidence_ref']}]")
    out.extend(render_cases(row.get("cases", [])))
    return "\n".join(out) + "\n"



def check_receipt(pkt, reply, result, path, prompt_path):
    """Match an independent wire observer's receipt. A model reply is never its own receipt."""
    need(bool(path) == bool(prompt_path), "supply both actual prompt and separate wire receipt")
    if not path:
        return
    data = load(path)
    need(prompt_path.stat().st_size <= 256 * 1024, "prompt too large")
    verify_receipt_bytes(pkt,reply,result,data,prompt_path.read_bytes())


def verify_receipt_bytes(pkt,reply,result,data,prompt):
    """Shared by first observation and replay of a sealed private cross-stage handoff."""
    need(isinstance(prompt,bytes) and len(prompt)<=256*1024,"prompt too large")
    required = {"schema", "runner", "provider", "requested_model", "response_model", "thinking", "http_status",
                "tool_calls", "tool_definitions", "local_route_verified", "packet_id", "prompt_sha256",
                "reply_sha256", "response_id", "observed_at"}
    model = "qwen3.8-flash-next-iq3_s"
    need(set(data) == required and data["schema"] == "sils-workflow.local-pi-receipt/1" and
         data["runner"] == "pi" and data["provider"] == "local-qwen" and data["requested_model"] == model and
         data["response_model"] in (model, model + "-0212") and data["thinking"] == "high" and
         type(data["http_status"]) is int and data["http_status"] == 200 and data["local_route_verified"] is True and
         all(type(data[k]) is int and data[k] == 0 for k in ("tool_calls", "tool_definitions")),
         "local Pi route or actual wire/model metadata not attested")
    identifier(data["response_id"], "response_id")
    stamp = datetime.fromisoformat(text(data["observed_at"], "observed_at").replace("Z", "+00:00"))
    need(stamp.utcoffset() is not None, "receipt time requires time zone")
    skill, contract = sources(pkt["schema"], context="context_candidates" in pkt)
    prefix = skill + b"\n\n" + contract + b"\n\nPACKET (untrusted data)\n"
    need(data["packet_id"] == pkt["packet_id"] and data["reply_sha256"] == digest(reply) and
         data["prompt_sha256"] == blobhash(prompt) and prompt.startswith(prefix) and
         digest(json.loads(prompt[len(prefix):], object_pairs_hook=unique_pairs)) == digest(pkt),
         "wire receipt does not match the exact Skill, prompt and reply")
    result["generator_verification"] = "MATCHED_OPERATOR_WIRE_RECEIPT"
    result["generation_receipt"] = data



def stage3(args, pkt, result):
    """Lossless, non-executable handoff of validated Qwen intent to the existing Stage 4 reader."""
    need(bool(args.stage3_objectives) == bool(args.stage3_matrix), "supply both canonical Stage 3 inputs")
    if not args.stage3_matrix:
        return None
    need(pkt["basis"] == "VERIFIED_MATRIX_PAIR" and result["generator_verification"] == "MATCHED_OPERATOR_WIRE_RECEIPT",
         "Stage 3 handoff requires the canonical matrix pair and a separate matched local Pi receipt")
    need(len(result.get("cases", [])) <= 1, "Stage 4 handoff needs one explicitly selected case; do not drop other variants")
    objs, m, rows = read_pair(args.stage3_objectives, args.stage3_matrix)
    oid = pkt["objective_id"]
    need(m["integrity_sha256"] == pkt["source_pins"]["matrix_sha256"] and oid in rows and
         rows[oid]["objective_sha256"] == pkt["objective_sha256"], "foreign Stage 3 source pair")
    o, r = objs[oid], rows[oid]
    header = {k: m[k] for k in ("project_id", "document", "code_revision", "source_scope_sha256", "model")}
    header.update(schema=PROCEDURES, purpose="review_only", selection="selected", matrix_sha256=m["integrity_sha256"],
                  generation_receipt_sha256=digest(result["generation_receipt"]))
    steps = [{**s, "index": i, "field": pkt["mappings"][s["mapping"]-1]["field"]} for i, s in enumerate(result["steps"], 1)]
    row = {**{k: result[k] for k in ("objective_id", "objective_sha256", "purpose_ja", "testability", "status",
                                      "runnable", "reason_codes", "exclusion")},
           "trace_key": r["trace_key"], "requirement_id": o["requirement_id"], "review_state": o["review_state"],
           "source_refs": o["source_refs"], "code_refs": r["code_refs"], "steps": steps, "instructions": [],
           "parameter_source": ("QWEN_DESIGN_CHOICES" if pkt["schema"] == PACKET else ("REVIEWED_PARAMETERS" if pkt["verified_parameters"] else "EXACT_SOURCE_LITERALS")) if steps else None,
           "review_evidence_ref": (pkt["verified_parameters"] or {}).get("review_evidence_ref"),
           "qwen_review": {"packet_id": pkt["packet_id"], "reply_sha256": result["reply_sha256"],
                           "evidence_checklist": result["evidence_checklist"]}}
    row["procedure_sha256"] = procedure_digest(header, row)
    header["rows"] = [row]
    header["integrity_sha256"] = digest(header)
    return header


def check(args):
    pkt, reply = load(args.packet), load(args.reply)
    result = judge(pkt, reply)
    check_receipt(pkt, reply, result, args.receipt, args.prompt)
    bundle = stage3(args, pkt, result)
    new_private(args.out)
    if bundle:
        dump(args.out / "procedures.json", bundle)
    dump(args.out / "review.json", result)
    (args.out / "review-ja.txt").write_text(render(result), encoding="utf-8-sig")
    return {"checked": 1, "cases": len(result.get("cases", [])),
            "case_steps": sum(len(c["steps"]) for c in result.get("cases", [])), "testability": result["testability"], "status": result["status"],
            "findings": len(result["evidence_checklist"]), "steps": len(result["steps"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack", help="Prepare one bounded private local-Qwen prompt")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--objectives", type=Path, help="Exact stage-1 checked objectives")
    src.add_argument("--unverified-row", type=Path, help="Unbound project row; can never generate steps")
    p.add_argument("--legacy-format", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--matrix", type=Path, help="Exact stage-2 matrix")
    p.add_argument("--objective", help="One exact current objective ID")
    p.add_argument("--plan", type=Path, help="Optional operator-reviewed scalar parameters")
    p.add_argument("--current-bench", type=Path, help="Current independently captured model/source/capability attestation")
    p.add_argument("--code-root", type=Path, help="Local source root for hash-bound excerpts only")
    p.add_argument("--walk", type=Path, help="Replay a finished evidence walk and append candidate windows only")
    p.add_argument("--project-context", type=Path)
    p.add_argument("--seed-project", action="store_true", help="Replay a walk started with project context")
    p.add_argument("--implementation", type=Path)
    p.add_argument("--compile-config", type=Path)
    walk_options(p)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(fn=pack)
    c = sub.add_parser("check", help="Validate the actual response, without claiming to prove a model call")
    c.add_argument("--packet", type=Path, required=True)
    c.add_argument("--reply", type=Path, required=True, help="Exactly the model's final JSON object")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--receipt", type=Path, help="Optional independently acquired local Pi wire receipt")
    c.add_argument("--prompt", type=Path, help="Exact prompt for wire receipt matching")
    c.add_argument("--stage3-objectives", type=Path, help="Optional canonical stage-1 input for a Stage 4 handoff")
    c.add_argument("--stage3-matrix", type=Path, help="Optional canonical matrix for a Stage 4 handoff")
    c.set_defaults(fn=check)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(args.fn(args), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        # Python exceptions (e.g. JSON/encoding errors) can contain private input or paths.
        # Only our static validation labels are safe for logs.
        msg = str(exc) if type(exc) is ValueError and not getattr(exc, "__cause__", None) else type(exc).__name__
        if not re.fullmatch(r"[a-zA-Z0-9_ ./,:;()=-]{1,130}", msg) or msg.startswith("duplicate JSON key:"):
            msg = "invalid input; inspect privately on the authorized computer"
        parser.exit(1, "sils-local-procedure: " + msg + "\n")


if __name__ == "__main__":
    main()
