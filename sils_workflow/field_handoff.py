"""Plan a review-only validation matrix from field metadata. No network, DB or publisher."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from .evidence import digest, dump, load, need, objects, sha, text
from .matrix import MATRIX, by_id

SCHEMA = "sils-workflow.field-handoff/1"
SHEETS = ("test", "const", "lib", "io")
FIELD_KEYS = frozenset("id field_key sheet display_name display_order data_type is_active is_required "
                       "is_readonly is_system options default_value validation_rule help_text".split())
# These platform slots have defined identities, irrespective of their translated labels.
# Other keys (including custom fields) keep their definition and stay empty in this pilot.
SOURCES = {"test_id": "validation_id", "purpose": "purpose_ja", "upper_req_id": "requirement_id"}


def server_id(server):
    parsed = urlsplit(server)
    need(parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None
         and parsed.password is None and not parsed.query and not parsed.fragment,
         "expected an explicit server URL with no credentials, query or fragment")
    return server.rstrip("/")


def capture_metadata(project_reply, fields_reply, expected_id, server):
    """Pack exactly two read-only CLI receipts; do not read dashboards, models or human rows."""
    info, listing = project_reply.get("data"), fields_reply.get("data")
    need(project_reply.get("success") is True and isinstance(info, dict)
         and set(info) <= {"project", "role"} and isinstance(info.get("project"), dict),
         "expected projects.get_project metadata (not project show, cases or dashboard)")
    need(fields_reply.get("success") is True and isinstance(listing, dict) and set(listing) == {"fields"},
         "expected unfiltered fields.list_fields metadata only")
    project = {k: info["project"].get(k) for k in ("id", "code", "project_type")}
    need(project["id"] == expected_id, "wrong project metadata")
    result = {"schema": "sils-workflow.field-capture/1", "server": server_id(server),
              "data": {"project": project, "fields": listing["fields"]}}
    snapshot(result, allow_empty=True)
    return result


def snapshot(response, *, allow_empty=False):
    """Validate a metadata-only capture and discard project-local database field IDs."""
    need(response.get("schema") == "sils-workflow.field-capture/1" and isinstance(response.get("data"), dict)
         and set(response["data"]) == {"project", "fields"}, "expected metadata-only capture")
    data = response["data"]
    project = data.get("project")
    need(isinstance(project, dict) and type(project.get("id")) is int and project["id"] > 0
         and project.get("project_type") == "silver", "a plain Silver project identity is required")
    ident = {"id": project["id"], "code": text(project.get("code"), "project.code"), "type": project["project_type"]}
    fields = objects(data.get("fields"), "fields")
    need(fields or allow_empty, "empty template/schema")
    keys, ids, places = set(), set(), set()
    for f in fields:
        need(set(f) == FIELD_KEYS, "unknown or missing field metadata; review the schema adapter")
        key, local_id = text(f["field_key"], "field_key"), f["id"]
        need(key not in keys and type(local_id) is int and local_id > 0 and local_id not in ids,
             "duplicate field_key or invalid local field id")
        keys.add(key)
        ids.add(local_id)
        sheet, order = f["sheet"], f["display_order"]
        need(sheet in SHEETS and type(order) is int and (sheet, order) not in places, "invalid/ambiguous field order")
        places.add((sheet, order))
        text(f["display_name"], "display_name")
        text(f["data_type"], "data_type")
        need(all(type(f[k]) is bool for k in ("is_active", "is_required", "is_readonly", "is_system"))
             and isinstance(f["options"], list) and isinstance(f["validation_rule"], dict)
             and isinstance(f["help_text"], str), "invalid field definition")
    ordered = sorted(fields, key=lambda f: (SHEETS.index(f["sheet"]), f["display_order"]))
    return ident, [{k: v for k, v in f.items() if k != "id"} for f in ordered]


def mapping_spec(mapping, reference, matrix, schema):
    need(set(mapping) == {"reference_id", "reference_code", "target_code", "matrix_project_id", "document_sha256",
                          "bindings", "case_ids"}, "incomplete or unknown mapping key")
    need(type(mapping["reference_id"]) is int and mapping["reference_id"] == reference["id"]
         and mapping["reference_code"] == reference["code"], "wrong human reference project")
    need(text(mapping["target_code"], "target_code") != reference["code"], "target must not be the reference")
    need(mapping["matrix_project_id"] == text(matrix.get("project_id"), "matrix project")
         and isinstance(matrix.get("document"), dict)
         and mapping["document_sha256"] == sha(matrix["document"].get("sha256"), "document.sha256"),
         "mapping belongs to another matrix project/document")
    bindings = mapping["bindings"]
    need(isinstance(bindings, dict) and bindings.get("test_id") == "validation_id", "explicit validation ID binding required")
    lookup = {f["field_key"]: f for f in schema}
    for k, source in bindings.items():
        f = lookup.get(k)
        need(k in SOURCES and source == SOURCES[k] and f and f["sheet"] == "test" and f["is_active"]
             and not f["is_readonly"] and f["data_type"] in {"text", "multiline", "single_select"},
             f"unsupported, inactive, read-only or absent binding: {k}")
    rows = by_id(objects(matrix.get("rows"), "matrix.rows"), "objective_id")
    ids = mapping["case_ids"]
    need(rows and isinstance(ids, dict) and set(ids) == set(rows), "provide a validation case ID for exactly each objective")
    names = [text(v, "validation case ID") for v in ids.values()]
    need(all(v.strip() == v for v in names) and len(set(names)) == len(names), "duplicate/invalid validation case ID")
    return rows


def prepare(reference, matrix, mapping, server):
    identity, schema = snapshot(reference)
    need(reference.get("server") == server_id(server), "reference capture server mismatch")
    need(matrix.get("schema") == MATRIX and matrix.get("purpose") == "review_only"
         and matrix.get("integrity_sha256") == digest({k: v for k, v in matrix.items() if k != "integrity_sha256"}),
         "expected intact stage-2 review matrix")
    rows = mapping_spec(mapping, identity, matrix, schema)
    # Arrays follow visible field order even if the human template has duplicate display labels.
    columns = {s: [f for f in schema if f["sheet"] == s and f["is_active"]] for s in SHEETS}
    preview, index, blockers = {s: [] for s in SHEETS}, [], []
    for oid, row in rows.items():
        case = mapping["case_ids"][oid]
        values = []
        for f in columns["test"]:
            key, rule = f["field_key"], f["validation_rule"]
            bind = mapping["bindings"].get(key)
            value = case if bind == "validation_id" else row.get(bind) if bind else None
            need(value is None or isinstance(value, str), f"non-text stage-2 value: {oid}/{key}")
            if value is not None and not value.strip():
                value = None
            if value is None and (f["is_required"] or rule.get("required")):
                blockers.append([case, key, "REQUIRED_WITHOUT_SOURCE"])
            elif value is not None:
                if set(rule) - {"required", "enum", "no_control_chars"} or any(
                    k in rule and type(rule[k]) is not bool for k in ("required", "no_control_chars")
                ):
                    blockers.append([case, key, "MANUAL_VALIDATION_RULE_REVIEW"])
                if rule.get("no_control_chars", True) and any(ord(c) < 32 and ord(c) not in (9, 10, 13) for c in value):
                    blockers.append([case, key, "CONTROL_CHARACTER"])
                # The service enforces enum membership on selects. A stale enum on a human
                # text field is still a declared contract: do not silently bypass it.
                domains = ([f["options"]] if f["options"] else []) + ([rule["enum"]] if "enum" in rule else [])
                if any(not isinstance(domain, list) or not all(isinstance(x, str) for x in domain)
                       for domain in domains):
                    blockers.append([case, key, "INVALID_ENUM_CONTRACT"])
                elif (f["data_type"] == "single_select" and not domains) or any(value not in d for d in domains):
                    blockers.append([case, key, "VALUE_NOT_IN_OPTIONS"])
            values.append(value)
        preview["test"].append(values)
        index.append({"validation_id": case, "objective_id": oid, "stage2_row_sha256": digest(row)})
    return {"schema": SCHEMA, "mode": "OFFLINE_REVIEW_ONLY", "server": server_id(server),
            "reference": identity, "target_code": mapping["target_code"], "definitions": schema,
            "columns": {s: [f["field_key"] for f in fs] for s, fs in columns.items()},
            "preview": preview, "blockers": blockers, "review_index": index,
            "matrix_integrity_sha256": matrix["integrity_sha256"], "mapping_sha256": digest(mapping)}


def delta(expected, actual):
    a, b = ({f["field_key"]: f for f in group} for group in (expected, actual))
    return {"missing": sorted(a.keys() - b.keys()), "extra": sorted(b.keys() - a.keys()),
            "changed": {k: sorted(n for n in a[k] if digest(a[k][n]) != digest(b[k][n]))
                        for k in sorted(a.keys() & b.keys()) if digest(a[k]) != digest(b[k])}}


def check(saved, rebuilt, target, target_id):
    need(digest(saved) == digest(rebuilt), "prepared handoff differs from fresh human template, matrix or mapping; regenerate/review")
    target_project, actual = snapshot(target, allow_empty=True)
    need(target.get("server") == saved["server"], "target capture server mismatch")
    need(target_project["code"] == saved["target_code"] and target_project["id"] == target_id
         and target_id != saved["reference"]["id"], "wrong validation target")
    differences = delta(saved["definitions"], actual)
    ok = not any(differences.values()) and not saved["blockers"]
    return {"status": "SCHEMA_MATCH_REVIEW_ONLY" if ok else "BLOCKED", "target": target_project,
            "differences": differences, "row_blockers": saved["blockers"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    capture = commands.add_parser("capture", help="Pack two existing read-only CLI metadata receipts locally")
    for name in ("identity", "fields", "out"):
        capture.add_argument("--" + name, required=True, type=Path)
    capture.add_argument("--project-id", required=True, type=int)
    capture.add_argument("--server", required=True)
    draft = commands.add_parser("prepare", help="Create an offline preview; never write to the platform")
    check_cmd = commands.add_parser("check", help="Compare new read-only source and target captures before handoff")
    for sub in (draft, check_cmd):
        for name in ("reference", "matrix", "mapping"):
            sub.add_argument("--" + name, required=True, type=Path)
        sub.add_argument("--server", required=True, help="Same explicitly selected CLI server for both readbacks")
    draft.add_argument("--out", required=True, type=Path, help="New JSON file; refuses overwrite")
    check_cmd.add_argument("--plan", required=True, type=Path)
    check_cmd.add_argument("--target", required=True, type=Path, help="Fresh validation field capture")
    check_cmd.add_argument("--target-id", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "capture":
            dump(args.out, capture_metadata(load(args.identity), load(args.fields), args.project_id, args.server))
            return 0
        rebuilt = prepare(load(args.reference), load(args.matrix), load(args.mapping), args.server)
        if args.cmd == "prepare":
            dump(args.out, rebuilt)
            result = {"status": "BLOCKED" if rebuilt["blockers"] else "PREVIEW_ONLY", "blockers": rebuilt["blockers"]}
        else:
            result = check(load(args.plan), rebuilt, load(args.target), args.target_id)
        print(json.dumps(result, ensure_ascii=True))
        return int(result["status"] == "BLOCKED")
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(1, f"sils-field-handoff: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
