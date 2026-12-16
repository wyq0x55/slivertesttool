"""Build a local, review-only SILS testability matrix. Never starts Silver or calls an API."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

from .evidence import (FIELDS, SourceIndex, digest, discover_sources, dump, identifiers, intake,
                       load, model_inputs, need, objects, safe_source, sha, text)

MATRIX = "sils-workflow.matrix/1"
EVIDENCE = "sils-workflow.evidence/1"
CAPS = "sils-workflow.runtime-capabilities/1"


def model_id(value):
    need(isinstance(value, dict) and set(value) == {"id", "version", "sha256"}, "invalid model identity")
    text(value["id"], "model.id")
    text(value["version"], "model.version")
    sha(value["sha256"], "model.sha256")
    return value


def by_id(rows, key):
    result = {}
    for r in rows:
        k = text(r.get(key), key)
        need(k not in result, f"duplicate {key}: {k}")
        result[k] = r
    return result


def unique_trace_keys(rows):
    keys = [r["trace_key"] for r in rows if r.get("trace_key") is not None]
    for key in keys:
        text(key, "trace_key")
    need(len(set(keys)) == len(keys), "duplicate project trace_key")


def make_index(root, paths, rows, *, allow_missing=False, anchor_files=()):
    wanted = {w for row in rows for w in identifiers(row)}
    return SourceIndex(root, paths, wanted, allow_missing=allow_missing, anchor_files=anchor_files)


def fresh_output(path):
    need(not path.exists() and not path.is_symlink(), "choose a new output directory")
    path.mkdir(parents=True)


def signal_dictionary(path, project):
    if path is None:
        return []
    exported = load(path)
    need(exported.get("project_id") == project and isinstance(exported.get("entries"), list),
         "expected project-scoped Silver signal dictionary entries")
    entries = []
    for item in exported["entries"]:
        need(isinstance(item, list) and len(item) in (2, 3), "expected [display, path, optional type]")
        display, name = text(item[0], "signal display"), text(item[1], "signal path")
        entries.append((display, name))
    return sorted(set(entries))


def signal_suggestions(row, entries):
    result = []
    count = 0
    for field in FIELDS:
        for cite in row[field]:
            for display, path in entries:
                if display not in cite["quote"] and path not in cite["quote"]:
                    continue
                count += 1
                if len(result) < 24:
                    result.append({"field": field, **cite, "display": display, "path": path})
    return result, count


def init(args):
    report = intake(args.objectives)
    members = model_inputs(args.model_file)
    model = {"id": text(args.model_id, "model id"), "version": text(args.model_version, "model version"),
             "sha256": digest(members)}
    project = text(args.project_id, "project id")
    revision = text(args.code_revision, "code revision")
    rows = report["objectives"]
    index = make_index(args.code_root, discover_sources(args.code_root, args.code_file), rows)
    aliases = signal_dictionary(args.signal_dictionary, project)
    scope_sha = digest(index.fingerprints)
    evidence = {"schema": EVIDENCE, "project_id": project, "document_sha256": report["document"]["sha256"],
                "code_revision": revision, "model": model, "model_files": members,
                "source_selection": "explicit" if args.code_file else "directory",
                "source_files": index.fingerprints, "source_scope_sha256": scope_sha, "bindings": []}
    for row in rows:
        candidates, count = index.candidates(row)
        signal_hints, hint_count = signal_suggestions(row, aliases)
        evidence["bindings"].append({
            "objective_id": row["id"], "objective_sha256": digest(row), "trace_key": None,
            "project_id": project, "document_sha256": report["document"]["sha256"],
            "code_revision": revision, "source_scope_sha256": scope_sha,
            "model": model, "reviewed": False,
            "code_candidates": candidates, "code_candidate_count": count,
            "signal_candidates": signal_hints, "signal_candidate_count": hint_count,
            "code_refs": [], "signal_links": [],
        })
    caps = {"schema": CAPS, "project_id": project, "model": model, "scope_complete": False,
            "signals": [], "exclusions": []}
    fresh_output(args.out)
    dump(args.out / "evidence.json", evidence)
    dump(args.out / "capabilities.template.json", caps)
    return {"objectives": len(rows), "source_files": len(index.fingerprints),
            "rows_with_code_candidates": sum(bool(b["code_candidates"]) for b in evidence["bindings"])}


def runtime_proof(path, project, model, doc_sha, revision, scope_sha):
    if path is None:
        return {}, {}, ["NO_RUNTIME_CAPABILITIES"], None
    caps = load(path)
    need(caps.get("schema") == CAPS and type(caps.get("scope_complete")) is bool, "invalid capabilities file")
    need(caps.get("project_id") == project and model_id(caps.get("model")) == model,
         "runtime capability project/model identity mismatch")
    signals, exclusions = {}, {}
    for s in objects(caps.get("signals"), "signals"):
        key = (text(s.get("path"), "signal.path"), s.get("role"))
        need(key[1] in ("stimulus", "observation") and key not in signals, "duplicate or invalid signal role")
        state = s.get("availability")
        need(state in ("SUPPORTED", "UNSUPPORTED"), "unknown signal availability")
        kind = text(s.get("evidence_kind"), "evidence_kind")
        expected = "runtime_write" if key[1] == "stimulus" else "runtime_read"
        need(kind == expected if state == "SUPPORTED" else kind == "documented_limitation",
             "a positive capability requires role-specific runtime evidence; visibility alone is insufficient")
        signals[key] = {"evidence_ref": text(s.get("evidence_ref"), "signal.evidence_ref"),
                        "availability": state, "evidence_kind": kind}

    for x in objects(caps.get("exclusions"), "exclusions"):
        key = (text(x.get("objective_id"), "exclusion.objective_id"),
               sha(x.get("objective_sha256"), "exclusion.objective_sha256"))
        target = sha(x.get("document_sha256"), "exclusion.document_sha256")
        rev = text(x.get("code_revision"), "exclusion.code_revision")
        code_scope = sha(x.get("source_scope_sha256"), "exclusion.source_scope_sha256")
        why = text(x.get("reason"), "exclusion.reason")
        ref = text(x.get("evidence_ref"), "exclusion.evidence_ref")
        # An exclusion is an explicit, objective-wide impossibility on these inputs, not a failed
        # signal lookup. Different objectives/revisions can coexist in the same operator snapshot.
        if target == doc_sha and rev == revision and code_scope == scope_sha:
            need(key not in exclusions, "duplicate objective exclusion")
            exclusions[key] = {"reason": why, "evidence_ref": ref}
    return signals, exclusions, ([] if caps["scope_complete"] else ["MODEL_SCOPE_NOT_ATTESTED"]), digest(caps)


def join_row(obj, binding, index, evidence, signals, exclusions, global_blocks, scope_sha):
    oid, obj_sha = obj["id"], digest(obj)
    state = obj["review_state"]
    candidates, candidate_count = index.candidates(obj)
    review = []
    if state != "TEXT_CHECKED":
        review.append("TEXT_NOT_CHECKED" if state == "DRAFT" else "TEXT_AMBIGUOUS")
    if obj["issues"] or {"CHECK_ORIGINAL_OBJECT_OR_LAYOUT", "TEXT_INTERPRETATION_UNRESOLVED"} & set(obj["text_findings"]):
        review.append("UNRESOLVED_TEXT_FINDINGS")
    reasons = [*global_blocks, *review]
    trace, anchors, links = None, [], []
    if binding is None:
        reasons.append("NO_REVIEWED_BINDING")
    else:
        need(type(binding.get("reviewed")) is bool, "binding.reviewed: expected true or false")
        trace = binding.get("trace_key")
        pinned = (sha(binding.get("objective_sha256"), "binding.objective_sha256") == obj_sha
                  and binding.get("project_id") == evidence["project_id"]
                  and binding.get("document_sha256") == evidence["document_sha256"]
                  and binding.get("code_revision") == evidence["code_revision"]
                  and binding.get("source_scope_sha256") == scope_sha
                  and binding.get("model") == evidence["model"])
        if not pinned:
            reasons.append("STALE_BINDING")
            trace = None  # A revised interpretation must not inherit a curated cross-revision identity.
        elif binding.get("reviewed") is not True:
            trace = None
            reasons.append("NO_REVIEWED_BINDING")
        else:
            for a in objects(binding.get("code_refs"), "code_refs"):
                actual = index.verify_anchor(a)
                if actual:
                    anchors.append(actual)
                else:
                    reasons.append("STALE_OR_UNVERIFIED_CODE_LOCATION")
            links = objects(binding.get("signal_links"), "signal_links")
    if not anchors:
        reasons.append("NO_VERIFIED_CODE_LOCATION")

    claims = {(field, c["ref"], c["quote"]) for field in FIELDS for c in obj[field]}
    proven = set()
    signal_refs = []
    for link in links:
        field = text(link.get("field"), "link.field")
        claim = (field, text(link.get("ref"), "link.ref"), text(link.get("quote"), "link.quote"))
        need(claim in claims, "signal link does not match an exact checked objective citation")
        role = link.get("role")
        need(role in ("stimulus", "observation") and (field != "stimuli" or role == "stimulus") and
             (field != "expected" or role == "observation"), "signal role contradicts the objective field")
        name = text(link.get("path"), "link.path")
        proof = signals.get((name, role))
        if proof is None:
            reasons.append("NO_RUNTIME_SIGNAL_EVIDENCE")
            continue
        link_ref = link.get("claim_evidence_ref")
        if not isinstance(link_ref, str) or not link_ref.strip():
            reasons.append("NO_CLAIM_MAPPING_EVIDENCE")
            continue
        signal_refs.append({"field": field, "ref": claim[1], "quote": claim[2],
                            "role": role, "path": name, "claim_evidence_ref": link_ref, **proof})
        if proof["availability"] == "SUPPORTED":
            proven.add(claim)
        else:
            reasons.append("MAPPED_SIGNAL_UNSUPPORTED")
    has_grounded_stimulus = bool(obj["stimuli"]) or any(
        s["role"] == "stimulus" and s["availability"] == "SUPPORTED" and s["field"] in ("conditions", "preconditions")
        for s in signal_refs
    )
    if not has_grounded_stimulus:
        reasons.append("NO_GROUNDED_STIMULUS")
    if not obj["expected"]:
        reasons.append("NO_GROUNDED_EXPECTATION")
    if claims - proven:
        reasons.append("INCOMPLETE_CLAIM_COVERAGE")
    exclusion = exclusions.get((oid, obj_sha))
    result = "NEEDS_EVIDENCE"
    if not reasons and not exclusion:
        result = "TESTABLE"
    elif exclusion:
        if not global_blocks and not review:
            # An apparent positive route and an objective-wide impossibility need human reconciliation
            # even when the code anchor has not yet been reviewed.
            if has_grounded_stimulus and obj["expected"] and claims <= proven:
                reasons.append("CONFLICTING_CAPABILITY_EVIDENCE")
            else:
                result = "NOT_TESTABLE"
        reasons.append("EXPLICIT_MODEL_EXCLUSION")
    return {"objective_id": oid, "trace_key": trace, "objective_sha256": obj_sha,
            "requirement_id": obj["requirement_id"], "purpose_ja": obj["purpose_ja"],
            "source_refs": obj["source_refs"], "review_state": state, "code_refs": anchors,
            "code_candidates": candidates, "code_candidate_count": candidate_count,
            "signal_refs": signal_refs, "testability": result, "reason_codes": list(dict.fromkeys(reasons)),
            "exclusion": exclusion}


def build(args):
    report, evidence = intake(args.objectives), load(args.evidence)
    doc = report["document"]
    need(evidence.get("schema") == EVIDENCE and evidence.get("document_sha256") == doc["sha256"],
         "evidence schema or source document SHA-256 mismatch")
    project = text(evidence.get("project_id"), "project_id")
    revision = text(evidence.get("code_revision"), "code_revision")
    model = model_id(evidence.get("model"))
    members = objects(evidence.get("model_files"), "model_files")
    need(members and digest(members) == model["sha256"], "model member manifest digest mismatch")
    model_verified = bool(args.model_file)
    if model_verified:
        need(model_inputs(args.model_file) == members, "supplied model files do not match the model fingerprint")
    files = evidence.get("source_files")
    need(isinstance(files, dict) and all(sha(v, "source digest") for v in files.values()), "invalid source_files")
    selection = evidence.get("source_selection")
    need(selection in ("explicit", "directory"), "invalid source_selection")
    # Validate every manifest path, even if a stale, removed, or newly added file is not selected below.
    for name in files:
        safe_source(args.code_root, name)
    need(args.code_root.is_dir(), "code root must be a directory")
    scope_paths = list(files) if selection == "explicit" else discover_sources(args.code_root, [])
    binds = by_id(objects(evidence.get("bindings"), "bindings"), "objective_id")
    anchor_files = {text(ref.get("path"), "code_ref.path") for b in binds.values()
                    for ref in objects(b.get("code_refs"), "code_refs")}
    index = make_index(args.code_root, scope_paths, report["objectives"], allow_missing=True,
                       anchor_files=anchor_files)
    drift = [p for p in set(files) | set(index.fingerprints) if files.get(p) != index.fingerprints.get(p)]
    scope_sha = digest(files)
    need(evidence.get("source_scope_sha256") == scope_sha, "source manifest digest mismatch")
    signals, exclusions, blocks, cap_sha = runtime_proof(args.capabilities, project, model,
                                                          doc["sha256"], revision, scope_sha)
    if not model_verified:
        blocks.append("MODEL_BYTES_NOT_VERIFIED")
    if drift:
        blocks.append("CODE_SCOPE_CHANGED")
    need(not (set(binds) - {o["id"] for o in report["objectives"]}), "unknown bound objective id")
    unique_trace_keys(binds.values())
    rows = [join_row(obj, binds.get(obj["id"]), index, evidence, signals, exclusions, blocks, scope_sha)
            for obj in report["objectives"]]
    matrix = {"schema": MATRIX, "project_id": project, "document": doc, "code_revision": revision,
              "model": model, "model_files_verified": model_verified, "model_files": members,
              "capabilities_sha256": cap_sha, "source_scope_sha256": digest(index.fingerprints),
              "changed_source_files": sorted(drift), "purpose": "review_only", "rows": rows}
    matrix["integrity_sha256"] = digest(matrix)
    changes = compare(load(args.previous), matrix) if args.previous else None
    fresh_output(args.out)
    dump(args.out / "matrix.json", matrix)
    spreadsheet(args.out / "matrix.csv", matrix)
    if changes is not None:
        dump(args.out / "changes.json", changes)
    return {"objectives": len(rows), "testability": dict(Counter(r["testability"] for r in rows)),
            "rows_with_code_candidates": sum(bool(row["code_candidates"]) for row in rows)}


def compare(old, new):
    need(old.get("schema") == MATRIX and old.get("project_id") == new["project_id"],
         "previous matrix is not from this project/schema")
    need(digest({k: v for k, v in old.items() if k != "integrity_sha256"}) == old.get("integrity_sha256"),
         "previous matrix integrity mismatch")

    def row_maps(matrix):
        rows = objects(matrix.get("rows"), "matrix rows")
        unique_trace_keys(rows)
        ids = by_id(rows, "objective_id")
        return ids, {r["trace_key"]: r["objective_id"] for r in rows if r["trace_key"] is not None}

    before, old_keys = row_maps(old)
    after, new_keys = row_maps(new)
    pairs = []
    for trace in sorted(old_keys.keys() & new_keys.keys()):
        pairs.append((["trace", trace], before.pop(old_keys[trace]), after.pop(new_keys[trace])))
    # A source-local ID is safe *only* within the exact same document. This also explains the loss
    # of an outdated reviewed trace as a changed row rather than an unrelated deletion and addition.
    if old["document"]["sha256"] == new["document"]["sha256"]:
        for oid in sorted(before.keys() & after.keys()):
            pairs.append((["document", old["document"]["sha256"], oid], before.pop(oid), after.pop(oid)))
    for batch, side, matrix in ((before, 0, old), (after, 1, new)):
        for oid, row in sorted(batch.items()):
            key = (["trace", row["trace_key"]] if row["trace_key"] is not None
                   else ["document", matrix["document"]["sha256"], oid])
            pairs.append((key, row if not side else None, row if side else None))
    diff = {"schema": "sils-workflow.changes/1", "project_id": new["project_id"],
            "from": old["integrity_sha256"], "to": new["integrity_sha256"],
            "added": [], "removed": [], "changed": [], "unchanged": []}
    for key, a, b in pairs:
        entry = {"identity": key, "old_id": a["objective_id"] if a else None,
                 "new_id": b["objective_id"] if b else None}
        if a is None or b is None:
            diff["added" if a is None else "removed"].append(entry)
            continue
        reasons = []
        groups = {"TRACE_KEY_CHANGED": ["trace_key"], "OBJECTIVE_CHANGED": ["objective_sha256"], "CODE_EVIDENCE_CHANGED": [
                  "code_refs", "code_candidates", "code_candidate_count"],
                  "RUNTIME_EVIDENCE_CHANGED": ["signal_refs", "exclusion"],
                  "DECISION_CHANGED": ["testability", "reason_codes"]}
        for reason, fields in groups.items():
            if any(a.get(k) != b.get(k) for k in fields):
                reasons.append(reason)
        if old["model"] != new["model"]:
            reasons.append("MODEL_CHANGED")
        if old["code_revision"] != new["code_revision"] or old["source_scope_sha256"] != new["source_scope_sha256"]:
            if not (a["code_refs"] and b["code_refs"] and b["testability"] == "TESTABLE"):
                reasons.append("RECHECK_CODE_SCOPE")
        # The explicit stable identity may legitimately move to a different document / local id.
        if old["document"]["sha256"] != new["document"]["sha256"] and a["objective_sha256"] != b["objective_sha256"]:
            reasons.append("SOURCE_DOCUMENT_CHANGED")
        entry["reasons"] = reasons
        diff["changed" if reasons else "unchanged"].append(entry)
    return diff


def spreadsheet(path, matrix):
    def cell(value):
        s = str(value or "")
        # CSV is a display projection. JSON retains exact text even when a spreadsheet formula-looking
        # value must be displayed as text in the workbook.
        return "'" + s if s.lstrip().startswith(("=", "+", "-", "@")) or s.startswith(("\t", "\r", "\n")) else s
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["objective_id", "trace_key", "requirement_id", "purpose_ja", "source_refs",
                         "testability", "reason_codes", "verified_code", "code_candidates",
                         "runtime_signals", "exclusion", "testability_zh", "project_id", "source_document",
                         "document_sha256", "model_id", "model_version", "model_sha256", "code_revision",
                         "objective_sha256"])
        labels = {"TESTABLE": "\u53ef\u6d4b\uff08\u5019\u9009\uff09", "NOT_TESTABLE": "\u5f53\u524d\u73af\u5883\u4e0d\u53ef\u6d4b", "NEEDS_EVIDENCE": "\u5f85\u8865\u8bc1\u636e"}
        for r in matrix["rows"]:
            loc = lambda a: f'{a["path"]}:{a["line_start"]}-{a["line_end"]} ({a["symbol"]})'
            why = r["exclusion"]
            writer.writerow([cell(v) for v in [r["objective_id"], r["trace_key"], r["requirement_id"],
                r["purpose_ja"], "; ".join(r["source_refs"]), r["testability"], "; ".join(r["reason_codes"]),
                "; ".join(map(loc, r["code_refs"])), "; ".join(map(loc, r["code_candidates"])),
                "; ".join(f'{s["role"]}: {s["path"]} [{s["availability"]}]' for s in r["signal_refs"]),
                f'{why["reason"]} [{why["evidence_ref"]}]' if why else "", labels[r["testability"]],
                matrix["project_id"], matrix["document"]["filename"], matrix["document"]["sha256"],
                matrix["model"]["id"], matrix["model"]["version"], matrix["model"]["sha256"],
                matrix["code_revision"], r["objective_sha256"]]])


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cmds = cli.add_subparsers(dest="cmd", required=True)
    seed = cmds.add_parser("init", help="Hash local artifacts and prepare empty evidence templates")
    make = cmds.add_parser("build", help="Build a review-only matrix, with optional revision comparison")
    for sub in (seed, make):
        sub.add_argument("--objectives", type=Path, required=True, help="JSON from stage-1 check, not prepare")
        sub.add_argument("--code-root", type=Path, required=True)
        sub.add_argument("--model-file", type=Path, action="append", default=[], required=sub is seed,
                         help="Repeat for every file in the selected model/configuration")
        sub.add_argument("--out", type=Path, required=True, help="New output directory; never overwritten")
    seed.add_argument("--project-id", required=True)
    seed.add_argument("--model-id", required=True)
    seed.add_argument("--model-version", required=True)
    seed.add_argument("--code-revision", required=True, help="Operator's source revision or ZIP release label")
    seed.add_argument("--code-file", action="append", default=[], help="Root-relative file, repeat to limit scope")
    seed.add_argument("--signal-dictionary", type=Path,
                      help="Optional project_id + entries (display/path/type) export for suggestions only")
    make.add_argument("--evidence", type=Path, required=True)
    make.add_argument("--capabilities", type=Path, help="Independently reviewed, model-specific runtime evidence")
    make.add_argument("--previous", type=Path, help="Previous matrix.json from the same project")
    args = cli.parse_args(argv)
    try:
        print(json.dumps((init if args.cmd == "init" else build)(args), sort_keys=True))
    except (OSError, ValueError, RecursionError) as exc:
        cli.exit(1, f"sils-matrix: {exc}\n")


if __name__ == "__main__":
    main()
