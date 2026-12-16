"""Generate review-only Japanese SILS procedure drafts. No Silver, network, or database."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

from .evidence import FIELDS, digest, dump, intake, load, need, objects, sha, text
from .matrix import MATRIX, by_id, fresh_output, model_id, unique_trace_keys

SCHEMA = "sils-workflow.procedures/1"
PLAN = "sils-workflow.procedure-parameters/1"
DECIMAL = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?"
# Unsupported or contextual units require a review outside this scalar pilot.
UNITS = frozenset("1 % V mV kV A mA uA µA W kW Hz kHz MHz s ms us µs ns "
                  "m cm mm km m/s km/h m/s2 m/s² rpm rad deg ° °C K Pa kPa MPa Nm N".split())
OPS = {"と等しい": "EQ", "である": "EQ", "と異なる": "NE", "以上である": "GE",
       "以下である": "LE", "より大きい": "GT", "より小さい": "LT", "未満である": "LT"}
ORDER = {f: i for i, f in enumerate(("preconditions", "conditions", "stimuli", "constraints", "expected"))}


def procedure_digest(header, row):
    """Same procedure content and evidence pins => same receipt across different selections."""
    return digest({"project_id": header["project_id"], "document_sha256": header["document"]["sha256"],
                   "code_revision": header["code_revision"], "source_scope_sha256": header["source_scope_sha256"],
                   "model": header["model"], "row": {k: v for k, v in row.items() if k != "procedure_sha256"}})


def read_pair(objectives_path, matrix_path):
    doc, m = intake(objectives_path), load(matrix_path)
    need(m.get("schema") == MATRIX and m.get("purpose") == "review_only", "expected stage-2 review matrix")
    need(m.get("integrity_sha256") == digest({k: v for k, v in m.items() if k != "integrity_sha256"}),
         "matrix integrity mismatch")
    need(m.get("document") == doc["document"], "checked document/matrix identity mismatch")
    text(m.get("project_id"), "project_id")
    text(m.get("code_revision"), "code_revision")
    sha(m.get("source_scope_sha256"), "source_scope_sha256")
    model_id(m.get("model"))
    members = objects(m.get("model_files"), "model_files")
    need(members and digest(members) == m["model"]["sha256"], "invalid matrix model manifest digest")
    obj = by_id(doc["objectives"], "id")
    rows = by_id(objects(m.get("rows"), "matrix rows"), "objective_id")
    unique_trace_keys(rows.values())
    need(obj.keys() == rows.keys(), "objective/matrix row set mismatch")
    for oid, r in rows.items():
        o = obj[oid]
        need(r.get("objective_sha256") == digest(o), f"{oid}: checked objective digest mismatch")
        need(all(r.get(k) == o[k] for k in ("review_state", "purpose_ja", "source_refs", "requirement_id")),
             f"{oid}: mixed objective and matrix content")
        need(r.get("testability") in ("TESTABLE", "NOT_TESTABLE", "NEEDS_EVIDENCE"), "unknown testability")
        need("trace_key" in r and isinstance(r.get("reason_codes"), list) and
             all(isinstance(code, str) and code for code in r["reason_codes"]), "invalid matrix row annotations")
        exclusion = r.get("exclusion")
        if exclusion is not None:
            need(isinstance(exclusion, dict), "invalid objective exclusion")
            text(exclusion.get("reason"), "exclusion.reason")
            text(exclusion.get("evidence_ref"), "exclusion.evidence_ref")
        if r["testability"] == "NOT_TESTABLE":
            need(exclusion is not None, "exclusion evidence missing")
        anchors = objects(r.get("code_refs"), "code_refs")
        for a in anchors:
            text(a.get("path"), "anchor.path")
            text(a.get("symbol"), "anchor.symbol")
            sha(a.get("sha256"), "anchor.sha256")
            need(type(a.get("line_start")) is int and type(a.get("line_end")) is int and
                 1 <= a["line_start"] <= a["line_end"], "invalid code anchor")
        if r["testability"] == "TESTABLE":
            need(m.get("model_files_verified") is True and m.get("changed_source_files") == [] and
                 r.get("exclusion") is None and r.get("reason_codes") == [] and
                 o["review_state"] == "TEXT_CHECKED" and not o["issues"] and
                 not ({"CHECK_ORIGINAL_OBJECT_OR_LAYOUT", "TEXT_INTERPRETATION_UNRESOLVED"} & set(o["text_findings"])),
                 "TESTABLE conflicts with matrix evidence")
            sha(m.get("capabilities_sha256"), "capabilities_sha256")
            need(anchors, "missing confirmed code anchor")
            verified_links(r, o)
    return obj, m, rows


def verified_links(row, obj):
    claims = {(f, c["ref"], c["quote"]) for f in FIELDS for c in obj[f]}
    links = objects(row.get("signal_refs"), "signal_refs")
    seen = set()
    has_grounded_stimulus = bool(obj["stimuli"])
    for s in links:
        field = text(s.get("field"), "field")
        claim = (field, text(s.get("ref"), "ref"), text(s.get("quote"), "quote"))
        role = s.get("role")
        need(claim in claims and role in ("stimulus", "observation") and
             (field != "expected" or role == "observation") and (field != "stimuli" or role == "stimulus"),
             "unbound, foreign or reversed claim")
        seen.add(claim)
        need(s.get("availability") == "SUPPORTED" and s.get("evidence_kind") ==
             ("runtime_write" if role == "stimulus" else "runtime_read"), "unproved runtime operation")
        for k in ("path", "claim_evidence_ref", "evidence_ref"):
            text(s.get(k), k)
        if role == "stimulus" and field in ("conditions", "preconditions"):
            has_grounded_stimulus = True
    need(has_grounded_stimulus and obj["expected"] and seen == claims, "incomplete testable objective")
    # Sorted indexes are only valid for this particular matrix fingerprint.
    return sorted(links, key=lambda s: (ORDER[s["field"]], s["ref"], s["quote"], s["path"], s["role"]))


def number(value):
    return isinstance(value, str) and len(value) <= 48 and re.fullmatch(DECIMAL, value) is not None


def literal(link, index):
    """Recognize only a full, explicit absolute-time Japanese scalar clause."""
    if link["field"] not in ("stimuli", "expected"):
        return None
    path = re.escape(link["path"])
    ws = r"[ \t]*"
    prefix = rf"時刻{ws}(?P<at>{DECIMAL}){ws}ms{ws}に{ws}{path}{ws}"
    unit = r"(?P<unit>[^ \t。]+?)"
    value = rf"(?P<value>{DECIMAL})[ \t]+{unit}{ws}"
    op = r"(?P<op>" + "|".join(OPS) + ")"
    tail = rf"を{ws}{value}に設定する" if link["field"] == "stimuli" else rf"が{ws}{value}{op}(?:こと)?"
    m = re.fullmatch(prefix + tail + "。?", link["quote"].strip())
    if not m or m["unit"] not in UNITS or not number(m["at"]) or not number(m["value"]) or Decimal(m["at"]) < 0:
        return None
    return {"mapping_index": index, "at_ms": m["at"], "value": m["value"], "unit": m["unit"],
            "comparison": OPS[m["op"]] if link["field"] == "expected" else None,
            "parameter_evidence_ref": link["ref"], "timing_evidence_ref": link["ref"]}


def narrative(link, i):
    role = "入力側" if link["role"] == "stimulus" else "観測側"
    return {"mapping_index": i, "instruction_ja": f"{role} {link['path']}：原文の条件・順序・禁止事項を確認する：{link['quote']}",
            **{k: link[k] for k in ("field", "ref", "quote", "path", "role", "claim_evidence_ref", "evidence_ref")}}


def blank(i):
    return {"mapping_index": i, "value": None, "unit": None, "at_ms": None, "comparison": None,
            "parameter_evidence_ref": None, "timing_evidence_ref": None}


def materialize(params, links):
    required = set(blank(0))
    need(isinstance(params, list) and 0 < len(params) <= 2048, "invalid number of parameter records")
    steps = []
    mapped = set()
    previous = None
    has_explicit_stimuli = any(x["field"] == "stimuli" for x in links)
    explicit_stimulus_seen = False
    stimulus_seen = False
    for index, p in enumerate(params, 1):
        need(isinstance(p, dict) and set(p) == required, "unknown or missing parameter keys")
        i = p["mapping_index"]
        need(type(i) is int and 1 <= i <= len(links), "unknown mapping index")
        link = links[i - 1]
        is_set = link["role"] == "stimulus"
        need(number(p["value"]) and isinstance(p["unit"], str) and p["unit"] in UNITS,
             "explicit scalar value and supported unit required")
        need(number(p["at_ms"]) and Decimal(p["at_ms"]) >= 0, "absolute nonnegative time in ms required")
        at = Decimal(p["at_ms"])
        need(previous is None or previous < at, "ordered distinct absolute sample times required")
        previous = at
        comp = p["comparison"]
        need(comp is None if is_set else isinstance(comp, str) and comp in OPS.values(), "invalid comparison")
        text(p["parameter_evidence_ref"], "parameter_evidence_ref")
        text(p["timing_evidence_ref"], "timing_evidence_ref")
        if link["field"] in ("preconditions", "conditions"):
            need(not explicit_stimulus_seen, "precondition or guard must precede the stimulus in this profile")
        if link["field"] == "expected":
            need(stimulus_seen, "expected observation precedes the cited stimulus")
        if link["field"] == "stimuli":
            explicit_stimulus_seen = True
            stimulus_seen = True
        elif not has_explicit_stimuli and is_set and link["field"] in ("conditions", "preconditions"):
            stimulus_seen = True
        mapped.add(i)
        steps.append({"index": index, "operation": "SET" if is_set else "CHECK",
                      **{k: link[k] for k in ("field", "ref", "quote", "path", "claim_evidence_ref", "evidence_ref")},
                      **{k: p[k] for k in required if k != "mapping_index"}})
    need(mapped == set(range(1, len(links) + 1)), "parameters omit a required mapped claim")
    return steps


def from_plan(links, entry):
    steps = entry.get("parameters")
    # Never let a supplemental choice silently contradict the strict literal grammar.
    expected = {i: literal(link, i) for i, link in enumerate(links, 1)}
    result = materialize(steps, links)
    for p in steps:
        x = expected[p["mapping_index"]]
        if x:
            need(Decimal(p["value"]) == Decimal(x["value"]) and p["unit"] == x["unit"] and
                 Decimal(p["at_ms"]) == Decimal(x["at_ms"]) and p["comparison"] == x["comparison"],
                 "parameters contradict an explicit source literal")
    return result


def plans(path, matrix, matrix_rows):
    if not path:
        return {}
    manifest = load(path)
    need(manifest.get("schema") == PLAN and manifest.get("project_id") == matrix["project_id"] and
         manifest.get("matrix_sha256") == matrix["integrity_sha256"], "stale or foreign parameter plan")
    keyed = by_id(objects(manifest.get("rows"), "parameter rows"), "objective_id")
    for oid, entry in keyed.items():
        r = matrix_rows.get(oid)
        need(r is not None and r["testability"] == "TESTABLE" and
             r["objective_sha256"] == entry.get("objective_sha256"), "foreign/non-testable/stale parameter row")
        need(type(entry.get("reviewed")) is bool, "reviewed must be a boolean")
        if entry["reviewed"]:
            text(entry.get("review_evidence_ref"), "review_evidence_ref")
    return keyed


def draft(obj, r, plan):
    row = {"objective_id": r["objective_id"], "objective_sha256": r["objective_sha256"],
           "trace_key": r["trace_key"], "requirement_id": obj["requirement_id"], "review_state": obj["review_state"],
           "purpose_ja": obj["purpose_ja"], "source_refs": obj["source_refs"],
           "code_refs": r["code_refs"], "testability": r["testability"], "exclusion": r.get("exclusion"), "status": "BLOCKED",
           "runnable": False, "reason_codes": list(r["reason_codes"]), "instructions": [], "steps": [],
           "parameter_source": None, "review_evidence_ref": None}
    if r["testability"] != "TESTABLE":
        return row, None
    links = verified_links(r, obj)
    row["instructions"] = [narrative(s, i) for i, s in enumerate(links, 1)]
    picks = [literal(s, i) for i, s in enumerate(links, 1)]
    template = {"objective_id": obj["id"], "objective_sha256": r["objective_sha256"], "reviewed": False,
                "review_evidence_ref": None, "parameters": [pick or blank(i) for i, pick in enumerate(picks, 1)]}
    row["status"] = "NEEDS_PARAMETERS"
    if plan and plan["reviewed"]:
        try:
            row["steps"] = from_plan(links, plan)
        except ValueError as exc:
            raise ValueError(f"{obj['id']}: invalid reviewed parameters: {exc}") from exc
        row.update(status="REVIEWABLE_DRAFT", parameter_source="REVIEWED_PARAMETERS",
                   review_evidence_ref=plan["review_evidence_ref"])
    elif all(picks):
        # Stable times from the source, not order of paragraph numbers or guessed settling delays.
        try:
            steps = materialize(sorted(picks, key=lambda p: Decimal(p["at_ms"])), links)
        except ValueError:
            row["reason_codes"].append("EXPLICIT_SCHEDULE_NEEDS_REVIEW")
        else:
            row.update(status="REVIEWABLE_DRAFT", parameter_source="EXACT_SOURCE_LITERALS", steps=steps)
    else:
        row["reason_codes"].append("PARAMETER_REVIEW_REQUIRED")
    return row, template


def render(rows, path):
    state = {"BLOCKED": "手順作成対象外", "NEEDS_PARAMETERS": "パラメータ要確認", "REVIEWABLE_DRAFT": "手順案・要レビュー"}
    with path.open("x", encoding="utf-8-sig", newline="\n") as f:
        f.write("SILS テスト手順案（レビュー用・実行不可）\n")
        for r in rows:
            f.write(f"\n[{r['objective_id']}] {r['purpose_ja']}\n状態: {state[r['status']]}\n")
            f.write("出典: " + ", ".join(r["source_refs"]) + "\n")
            for ref in r["code_refs"]:
                f.write(f"実装: {ref['path']}:{ref['line_start']}-{ref['line_end']} ({ref['symbol']})\n")
            if r["exclusion"]:
                f.write(f"適用外の根拠: {r['exclusion']['reason']} [{r['exclusion']['evidence_ref']}]\n")
            if r["reason_codes"]:
                f.write("確認事項: " + ", ".join(r["reason_codes"]) + "\n")
            if r["steps"]:
                for s in r["steps"]:
                    verb = "設定" if s["operation"] == "SET" else "確認 " + s["comparison"]
                    f.write(f"{s['index']}. {s['at_ms']} ms : {s['path']} {verb} {s['value']} {s['unit']}"
                            f" [{s['ref']}]\n")
            else:
                for s in r["instructions"]:
                    f.write(f"- {s['instruction_ja']} [{s['ref']}]\n")


def build(args):
    objectives, matrix, rows = read_pair(args.objectives, args.matrix)
    config = plans(args.plan, matrix, rows)
    if args.objective:
        selected = set(args.objective)
        need(len(selected) == len(args.objective) and selected <= rows.keys(), "duplicate or unknown selected ID")
    else:
        selected = rows.keys()
    result = {k: matrix[k] for k in ("project_id", "document", "code_revision", "source_scope_sha256", "model")}
    result.update(schema=SCHEMA, matrix_sha256=matrix["integrity_sha256"], purpose="review_only",
                  selection="selected" if args.objective else "all", rows=[])
    template = {"schema": PLAN, "project_id": result["project_id"],
                "matrix_sha256": result["matrix_sha256"], "rows": []}
    for oid, r in rows.items():
        if oid not in selected:
            continue
        row, params = draft(objectives[oid], r, config.get(oid))
        row["procedure_sha256"] = procedure_digest(result, row)
        result["rows"].append(row)
        if params:
            template["rows"].append(params)
    result["integrity_sha256"] = digest(result)
    fresh_output(args.out)
    dump(args.out / "procedures.json", result)
    dump(args.out / "parameters.template.json", template)
    render(result["rows"], args.out / "procedures-ja.txt")
    return dict(Counter(r["status"] for r in result["rows"]))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True).add_parser("build", help="Generate local review drafts")
    sub.add_argument("--objectives", type=Path, required=True, help="Exact checked stage-1 JSON")
    sub.add_argument("--matrix", type=Path, required=True, help="Stage-2 matrix.json, not a spreadsheet")
    sub.add_argument("--plan", type=Path, help="Optional operator-reviewed exact scalar parameters")
    sub.add_argument("--objective", action="append", help="Select changed current objective IDs; repeat as needed")
    sub.add_argument("--out", type=Path, required=True, help="New, private output directory")
    args = cli.parse_args(argv)
    try:
        print(json.dumps(build(args), sort_keys=True))
    except (OSError, ValueError, RecursionError) as exc:
        cli.exit(1, f"sils-procedures: {exc}\n")


if __name__ == "__main__":
    main()
