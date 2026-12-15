"""Batch privately authored SILS review candidates. Never writes to Silver or calls a model."""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from . import native_procedure as native
from . import review
from .evidence import digest, dump, load, sha
from .local_procedure import (
    BATCH_REVIEW, REVIEW, blobhash, identifier, new_private, sources, verify_receipt_bytes,
)
from .native_procedure import NativeCheckError, need
from .native_surface import exports, has_id, predicate
from .procedure_choices import INPUT, domain, validate_value

INDEX = "sils-workflow.batch-review-index/1"
BASELINE = "sils-workflow.review-roles/1"
COMMON = ("project_id", "basis", "source_pins")
POOLS = ("code", "interface_evidence")
LOCAL = ("packet_id", "design_packet_id", "objective_id", "test_id", "purpose_ja", "claims")
INCOMPLETE = {"NO_NUMERIC_ASSERTION", "NO_NUMERIC_STIMULUS", "UNLINKED_EXPECTATION", "TEXT_ONLY_STEP"}
ERRORS = (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError, ArithmeticError, csv.Error)


def roles_for(baseline, project, pins, ports):
    """Optional reviewed project hints. A visible path is not a runtime role."""
    if baseline is None:
        return {}
    need(set(baseline) == {"schema", "project_id", "source_pins_sha256", "roles"}
         and baseline["schema"] == BASELINE and baseline["project_id"] == project
         and baseline["source_pins_sha256"] == digest(pins)
         and isinstance(baseline["roles"], list) and len(baseline["roles"]) <= 256,
         "stale or invalid reviewed role baseline")
    result = {}
    for row in baseline["roles"]:
        path = row["native_path"]
        need(set(row) == {"native_path", "interface_sha256", "role", "unit", "enum", "method", "review_ref"}
             and path in ports and row["interface_sha256"] == ports[path]["source"]["sha256"]
             and path not in result and row["role"] in ("stimulus", "observation", "both"),
             "duplicate, stale or foreign reviewed role")
        for key in ("review_ref", "method"):
            identifier(row[key], key)
        if row["unit"] is not None:
            identifier(row["unit"], "role unit")
        values = row["enum"]
        need(isinstance(values, dict) and len(values) <= 64
             and all(identifier(k, "enum label") and review.numeric(v) for k, v in values.items())
             and len({Decimal(str(v)) for v in values.values()}) == len(values)
             and not (values and row["unit"]), "invalid or ambiguous enum encoding")
        result[path] = row
    return result


def review_version():
    skill, protocol = sources(REVIEW)
    return dict(schema=REVIEW, skill_sha256=blobhash(skill), contract_sha256=blobhash(protocol))


def assemble(cases, scene_id, baseline=None, retry_of=None):
    """Store identical evidence once without renumbering the case's own citations."""
    need((1 if retry_of else 2) <= len(cases) <= 8, "group 2 to 8 cases; singleton only for partial retry")
    identifier(scene_id, "scene id")
    if retry_of is not None:
        need(set(retry_of) == {"index_sha256", "issues", "checks"} and sha(retry_of["index_sha256"], "parent index")
             and set(retry_of["checks"]) == set(retry_of["issues"]) == {case["objective_id"] for case in cases}
             and set(retry_of["issues"].values()) <= {"INCOMPLETE", "UNRESOLVED", "INVALID", "DUPLICATE", "MISSING"},
             "invalid partial retry scope")
    first = cases[0]
    common = {k: first[k] for k in COMMON}
    identifier(common["project_id"], "project id")
    if common["basis"] == "VERIFIED_MATRIX_PAIR":
        sha(common["source_pins"]["matrix_sha256"], "matrix")
    else:
        need(common["basis"] == "UNVERIFIED_ROW" and common["source_pins"] is None, "unknown source scope")
    skill, protocol = sources(BATCH_REVIEW)
    packet = dict(schema=BATCH_REVIEW, scene_id=scene_id, **common, baseline=baseline, retry_of=retry_of,
                  skill_sha256=blobhash(skill), contract_sha256=blobhash(protocol),
                  cases=[], code=[], interface_evidence=[])
    version = review_version()
    identities, designs, tests, pins, ports = set(), set(), set(), {}, {}
    seen = {k: {} for k in POOLS}
    local_keys = (*LOCAL, "context_candidates") if "context_candidates" in first else LOCAL
    for case in cases:
        need(has_id(case, {REVIEW}) and set(case) == {*COMMON, *local_keys, *POOLS, *version}
             and all(case[k] == v for k, v in {**common, **version}.items()),
             "foreign project, snapshot, Skill or changed case")
        if "context_candidates" in first:
            need(case["context_candidates"]["project_sha256"] == first["context_candidates"]["project_sha256"],
                 "different project contexts")
        row = {k: case[k] for k in local_keys}
        oid = identifier(row["objective_id"], "objective id")
        sha(row["design_packet_id"], "design packet")
        need(oid not in identities and row["design_packet_id"] not in designs, "duplicate objective or design")
        designs.add(row["design_packet_id"])
        identities.add(oid)
        if row["test_id"] is not None:
            tid = identifier(row["test_id"], "test id")
            need(tid not in tests and common["basis"] == "UNVERIFIED_ROW", "duplicate or fabricated test id")
            tests.add(tid)
        for field in POOLS:
            row[field] = []
            for n, ev in enumerate(case[field], 1):
                need(type(ev["id"]) is int and ev["id"] == n, "invalid local evidence order")
                key = (field, ev["path"].casefold())
                need(pins.setdefault(key, sha(ev["sha256"], "evidence")) == ev["sha256"],
                     "inconsistent evidence versions")
                data = {k: v for k, v in ev.items() if k != "id"}
                fingerprint = digest(data)
                if fingerprint not in seen[field]:
                    packet[field].append(data)
                    seen[field][fingerprint] = len(packet[field])
                row[field].append(seen[field][fingerprint])
        paths = set()
        for port in exports(case["interface_evidence"], include_scalars=True):
            path = port["fields"]["native_path"]
            descriptor = {k: v for k, v in port.items() if k != "id"}
            need(path not in paths and ports.setdefault(path, descriptor) == descriptor,
                 "ambiguous typed path across group")
            paths.add(path)
        packet["cases"].append(row)
    roles_for(baseline, common["project_id"], common["source_pins"], ports)
    packet["packet_id"] = digest(packet)
    return packet


def expand(packet):
    """Restore and re-verify the original review-packet/1 documents."""
    need(has_id(packet, {BATCH_REVIEW}) and 1 <= len(packet["cases"]) <= 8, "invalid batch")
    shared = {**review_version(), **{k: packet[k] for k in COMMON}}
    cases = []
    for row in packet["cases"]:
        case = {**shared, **{k: row[k] for k in LOCAL}}
        if "context_candidates" in row:
            case["context_candidates"] = row["context_candidates"]
        for key in POOLS:
            records = native.refs(packet[key], row[key], "bad pooled evidence reference")
            case[key] = [dict(record, id=i) for i, record in enumerate(records, 1)]
        cases.append(case)
    expected = assemble(cases, packet["scene_id"], packet["baseline"], packet["retry_of"])
    need(expected["packet_id"] == packet["packet_id"], "unexpected batch metadata or changed case")
    return cases


def prompt_for(packet):
    prefix = b"\n\n".join(sources(BATCH_REVIEW)) + b"\n\nPACKET (untrusted data)\n"
    data = json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    need(len(prefix + data) <= native.MAX_PROMPT, "split the scene; never truncate independent obligations")
    return prefix + data


def write_request(out, packet):
    prompt = prompt_for(packet)
    new_private(out)
    dump(out / "packet.json", packet)
    (out / "prompt.txt").write_bytes(prompt)
    return dict(status="NEEDS_BATCH_RESPONSE", cases=len(packet["cases"]), prompt_bytes=len(prompt),
                code_windows=len(packet["code"]), interface_windows=len(packet["interface_evidence"]))


def pack(args):
    need(2 <= len(args.case) <= 8, "group 2 to 8 cases")
    baseline = load(args.baseline) if args.baseline else None
    return write_request(args.out, assemble([load(path) for path in args.case], args.scene_id, baseline))


def check_cells(case, candidate, roles, summary):
    """Narrow scalar checks further when a type, physical unit or enum is known."""
    from . import modify

    if not candidate["steps_doc"]:
        return
    ports = {x["fields"]["native_path"]: x for x in exports(case["interface_evidence"], include_scalars=True)}
    constants = {r["values"]["const_name"]: r["values"]["const_value"] for r in candidate["resources"]["const"]}
    flags = set(summary["flags"])

    def inspect(port, side, number, cites):
        path = port["fields"]["native_path"]
        name = port["design_name"] or port["fields"]["source_symbol"]
        method = roles.get(path, {})
        need(method.get("role", "both") in (side, "both"), "wrong reviewed role")
        typ = port["fields"]["type"].lower().removesuffix("_t")
        if typ in modify.TYPES:
            need(modify._fits(str(number), typ), "value outside target type")
        elif typ in ("bool", "boolean"):
            need(Decimal(str(number)) in (0, 1), "invalid Boolean")
        else:
            flags.add("TARGET_TYPE_UNCHECKED")
        units = {port.get("scalar", {}).get("unit"), method.get("unit")} - {None}
        need(len(units) <= 1, "conflicting registered and reviewed units")
        if side == "stimulus":
            rules = [r for c in cites if c["field"] in INPUT and (r := domain(c["quote"]))]
            selectors = [r for r in rules if r["signal"] in (name, path)]
            need(not rules or selectors, "input value refers to a different signal")
            enums = [r for r in selectors if r["kind"] == "ENUM"]
            if enums:
                choices = [k for k, v in method.get("enum", {}).items()
                           if Decimal(str(v)) == Decimal(str(number))]
                need(len(enums) == len(selectors) == 1 and len(choices) == 1 and not units,
                     "unverified or ambiguous enum encoding")
                validate_value(enums[0], choices[0], None)
                return
            rules = selectors
        else:
            rules = [r for c in cites for label in (name, path)
                     if (r := predicate(label, c))["kind"] == "EXPLICIT_SCALAR"
                     and Decimal(r["value"]) == Decimal(str(number))]
        need(not method.get("enum"), "numeric clause cannot infer an enum")
        design_units = {r.get("unit") for r in rules} - {None}
        need(len(design_units | units) <= 1, "unit mismatch")
        if not design_units or not units:
            flags.add("UNIT_UNVERIFIED")

    docs = [(candidate["steps_doc"], candidate["basis"])]
    docs.extend((r["values"]["lib_stb"], r["basis"]) for r in candidate["resources"]["lib"])
    for doc, basis in docs:
        for step, source in zip(doc["steps"], basis):
            for side, signals, cells, key in (
                ("stimulus", "input_signals", "inputs", "design_claims"),
                ("observation", "expected_signals", "expecteds", "oracle_claims"),
            ):
                for (_, path), cell in zip(doc[signals], step[cells]):
                    if cell is not None:
                        raw = str(cell).split()[-1]
                        inspect(ports[path], side, constants.get(raw, raw),
                                [case["claims"][i-1] for i in source[key]])
    summary["flags"] = sorted(flags)


def resolve(row, registry):
    """Share only earlier values, never earlier evidence, assumptions or case answers."""
    resources = {}
    for sheet, items in row["resources"].items():
        need(sheet in native.SHEETS and isinstance(items, list) and len(items) <= 256, "invalid resource sheet")
        expanded = []
        for item in items:
            if "reuse" in item:
                need("values" not in item and item["reuse"] in registry[sheet], "missing or ambiguous shared resource")
                item = {**item, "values": registry[sheet][item["reuse"]]["values"]}
                del item["reuse"]
            expanded.append(item)
        resources[sheet] = expanded
    return dict(row, resources=resources)


def validate_row(case, row, registry, roles):
    candidate = resolve(row, registry)
    summary = review.validate(case, candidate)
    check_cells(case, candidate, roles, summary)
    resources = {k: {} for k in native.SHEETS}
    for sheet, entries in candidate["resources"].items():
        for entry in entries:
            values = entry["values"]
            key = native.key_for(sheet, values)
            previous = registry[sheet].get(key)
            need(not previous or native.sem(sheet, previous["values"]) == native.sem(sheet, values),
                 "conflicting proposed resource")
            resources[sheet][key] = values
    return candidate, summary, resources


def evaluate(packet, response, receipt, prompt):
    """Replayable adjudication. No synthetic row receipts; one matched batch receipt."""
    cases = expand(packet)
    need(prompt == prompt_for(packet), "batch prompt changed")
    route = {}
    verify_receipt_bytes(packet, response, route, receipt, prompt)
    need(set(response) == {"packet_id", "rows"} and response["packet_id"] == packet["packet_id"]
         and isinstance(response["rows"], list) and len(response["rows"]) <= 8, "foreign or oversized batch reply")
    groups = defaultdict(list)
    for row in response["rows"]:
        if isinstance(row, dict) and isinstance(row.get("packet_id"), str):
            groups[row["packet_id"]].append(row)
    roles = {x["native_path"]: x for x in (packet["baseline"] or {}).get("roles", [])}
    records, reviews = [], {}
    registry = {k: {} for k in native.SHEETS}
    for case in cases:
        cid, oid = case["packet_id"], case["objective_id"]
        record = dict(packet_id=cid, objective_id=oid, test_id=case["test_id"], scene_id=packet["scene_id"],
                      review_sha256=None, resources={k: [] for k in native.SHEETS})
        records.append(record)
        replies = groups.get(cid, [])
        if len(replies) != 1:
            reason = "DUPLICATE" if replies else "MISSING"
            record.update(status=reason, retry_reason=reason)
            continue
        try:
            candidate, summary, resources = validate_row(case, replies[0], registry, roles)
        except ERRORS as exc:
            record.update(status="INVALID", retry_reason="INVALID",
                          error=str(exc) if isinstance(exc, NativeCheckError) else "invalid case value or structure")
            continue
        for sheet, entries in resources.items():
            for key, values in entries.items():
                entry = registry[sheet].setdefault(key, dict(values=values, sha256=digest(native.sem(sheet, values)),
                                                            objective_ids=[]))
                entry["objective_ids"].append(oid)
                record["resources"][sheet].append(key)
        review_row = native.seal(dict(schema=review.RESULT, packet_id=cid, objective_id=oid, test_id=case["test_id"],
                                      batch_packet_id=packet["packet_id"], raw_row_sha256=digest(replies[0]),
                                      project_id=case["project_id"], candidate=candidate,
                                      execution="NOT_RUN", authorized=False, **route, **summary))
        reviews[oid] = review_row
        retry_reason = None
        if summary["status"] == "UNRESOLVED":
            retry_reason = "UNRESOLVED"
        elif INCOMPLETE.intersection(summary["flags"]):
            retry_reason = "INCOMPLETE"
        record.update(status=summary["status"], review_sha256=review_row["sha256"], retry_reason=retry_reason)
    unmatched = len(response["rows"]) - sum(len(groups.get(c["packet_id"], [])) for c in cases)
    index = native.seal(dict(schema=INDEX, project_id=packet["project_id"], scene_id=packet["scene_id"],
                             packet_id=packet["packet_id"], receipt_sha256=digest(receipt), unmatched=unmatched,
                             source_pins_sha256=digest(packet["source_pins"]), retry_of=packet["retry_of"],
                             rows=records, resources=registry, execution="NOT_RUN", authorized=False))
    return index, reviews


def render(case, row):
    # JSON archives use sorted keys. Ensure that dictionary order cannot change the inspection view.
    candidate = json.loads(json.dumps(row["candidate"], ensure_ascii=False, sort_keys=True))
    return review.report(case, candidate, row)


def review_folder(folder, case):
    # Never turn a model-provided or project-specific identifier into a path.
    return folder / case["packet_id"]


def check(args):
    need(args.prompt.stat().st_size <= native.MAX_PROMPT and args.reply.stat().st_size <= 512 << 10,
         "oversized prompt or reply")
    packet, response, receipt = load(args.packet), load(args.reply), load(args.receipt)
    prompt = args.prompt.read_bytes()
    index, reviews = evaluate(packet, response, receipt, prompt)
    new_private(args.out)
    for name, data in (("packet", packet), ("reply", response), ("receipt", receipt)):
        dump(args.out / (name + ".json"), data)
    (args.out / "prompt.txt").write_bytes(prompt)
    for case in expand(packet):
        if row := reviews.get(case["objective_id"]):
            folder = review_folder(args.out, case)
            folder.mkdir()
            dump(folder / "review.json", row)
            (folder / "review.txt").write_text(render(case, row), encoding="utf-8")
    dump(args.out / "index.json", index)
    pending = sum(r["retry_reason"] is not None for r in index["rows"])
    return dict(status="PARTIAL" if pending or index["unmatched"] else "REVIEW_ONLY",
                candidates=sum(x["status"] == "REVIEW_ONLY" for x in index["rows"]),
                unmatched=index["unmatched"], retryable=pending, cases=len(index["rows"]),
                resources={k: len(v) for k, v in index["resources"].items()})


def replay(folder):
    """Verify an immutable checked archive. Never trust a cached index or a resaved candidate."""
    packet, response, receipt = [load(folder / (key + ".json")) for key in ("packet", "reply", "receipt")]
    need((folder / "prompt.txt").stat().st_size <= native.MAX_PROMPT, "oversized archived prompt")
    index, reviews = evaluate(packet, response, receipt, (folder / "prompt.txt").read_bytes())
    need(digest(load(folder / "index.json")) == digest(index), "changed batch index")
    for case in expand(packet):
        child = review_folder(folder, case)
        row = reviews.get(case["objective_id"])
        if row:
            need(digest(load(child / "review.json")) == digest(row)
                 and (child / "review.txt").read_text("utf-8") == render(case, row),
                 "changed local review; preserve edits separately")
        else:
            need(not child.exists(), "unexpected review for invalid case")
    return packet, index, reviews


def retry_packet(packet, index, reviews, objectives):
    """Derive the complete child, including diagnostics, from a replayed parent archive."""
    need(packet["retry_of"] is None, "retry exhausted; inspect remaining cases manually")
    failures = {r["objective_id"]: r["retry_reason"] for r in index["rows"] if r["retry_reason"]}
    ids = objectives if objectives is not None else list(failures)
    need(ids and len(ids) == len(set(ids)) and set(ids) <= failures.keys(), "select only incomplete cases")
    selected = [c for c in expand(packet) if c["objective_id"] in ids]
    baseline = packet["baseline"]
    if baseline:
        paths = {x["fields"]["native_path"] for c in selected for x in exports(c["interface_evidence"])}
        baseline = dict(baseline, roles=[r for r in baseline["roles"] if r["native_path"] in paths])
    checks = {}
    for record in index["rows"]:
        oid = record["objective_id"]
        if oid in ids:
            flags = reviews.get(oid, {}).get("flags", [])
            checks[oid] = sorted(INCOMPLETE.intersection(flags)) or [record.get("error", failures[oid])]
    origin = dict(index_sha256=index["sha256"], issues={k: failures[k] for k in ids}, checks=checks)
    return assemble(selected, packet["scene_id"], baseline, origin)


def retry(args):
    return write_request(args.out, retry_packet(*replay(args.checked), args.objective))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("pack", help="One scene, 2 to 8 original review-packet/1 files")
    p.add_argument("--case", type=Path, action="append", required=True)
    p.add_argument("--scene-id", required=True)
    p.add_argument("--baseline", type=Path, help="Optional project-scoped, independently reviewed roles")
    c = sub.add_parser("check", help="Validate the batch receipt and each row independently")
    for name in ("packet", "prompt", "reply", "receipt"):
        c.add_argument("--" + name, type=Path, required=True)
    r = sub.add_parser("retry", help="Prepare only failed or incomplete cases in a new folder")
    r.add_argument("--checked", type=Path, required=True)
    r.add_argument("--objective", action="append", help="Restrict retry to selected incomplete IDs")
    for cmd in (p, c, r):
        cmd.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "pack":
            result = pack(args)
        elif args.action == "check":
            result = check(args)
        else:
            result = retry(args)
        print(json.dumps(dict(result, platform_writes=0, execution="NOT_RUN"), sort_keys=True))
    except (OSError, *ERRORS) as exc:
        label = str(exc) if isinstance(exc, NativeCheckError) else type(exc).__name__
        parser.exit(1, "sils-batch-review: " + label + "\n")


if __name__ == "__main__":
    main()
