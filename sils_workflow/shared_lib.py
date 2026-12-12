"""Factor repeated inline steps of independently checked native cases. Offline only."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

from . import native_procedure as native
from .evidence import digest, dump, load
from .local_procedure import check_receipt, new_private
from .native_procedure import entry, lib_name, need

MAX_BLOCK = 64
SIDES = (("inputs", "input_signals"), ("expecteds", "expected_signals"))


def _tokens(doc):
    """An inactive column is irrelevant. Active column identity AND order are not."""
    from app.services.lanmatrix.silver_json_export import _blank_cell

    for step in doc["steps"]:
        if step.get("subroutine") or step.get("args"):
            yield None
            continue
        active = {cells: [[doc[header][i], value] for i, value in enumerate(step.get(cells, []))
                          if not _blank_cell(value)] for cells, header in SIDES}
        if not any(active.values()):
            yield None
            continue
        detail = {k: step.get(k) for k in ("purpose", "operation", "timing")}
        yield digest([detail, active])


def _body(doc, start, size):
    """Only actual signal columns; never sort them or transpose assignment order."""
    from app.services.lanmatrix.silver_json_export import _blank_cell

    source = doc["steps"][start:start + size]
    steps = [{k: step[k] for k in ("purpose", "operation", "timing") if step.get(k) is not None}
             for step in source]
    body = {"steps": steps}
    for cells, header in SIDES:
        columns = sorted({i for step in source for i, v in enumerate(step.get(cells, [])) if not _blank_cell(v)})
        body[header] = [doc[header][i] for i in columns]
        for no, (step, old) in enumerate(zip(steps, source), 1):
            values = old.get(cells, [])
            step["no"] = no
            step[cells] = [values[i] if i < len(values) and not _blank_cell(values[i]) else None
                           for i in columns]
    return body


def _library_index(libraries):
    from app.services.lanmatrix.silver_json_export import _as_bool
    from app.services.ai.validators import validate_steps_doc

    by_body = defaultdict(list)
    reserved = set()
    for row in libraries:
        name = lib_name(row)
        reserved.update(str(row.get(k) or "").strip().casefold() for k in ("lib_func", "lib_name", "case_id"))
        if not name or _as_bool(row.get("isinit")) or row.get("lib_para") or row.get("lib_arg"):
            continue
        doc = entry(row.get("lib_stb"))
        if set(doc) != set(native.BLANK) or validate_steps_doc(doc):
            continue
        tokens = tuple(_tokens(doc))
        if tokens and None not in tokens:
            by_body[tokens].append(name)
    return by_body, reserved


def factor(cases, libraries, min_steps=2):
    """Return process definitions, rewritten documents and lossless step-number maps.

    Longest first, then most distinct callers and lexical token order. An interval
    may be consumed only once. Bound work without materializing every possible
    substring at once; longer common runs can be represented by several calls.
    """
    from app.services.ai.validators import validate_steps_doc

    need(1 <= min_steps <= MAX_BLOCK and 2 <= len(cases) <= 256, "invalid batch or minimum length")
    need(sum(len(d["steps"]) for d in cases.values()) <= 8192, "split the batch at 8192 input steps")
    existing, reserved = _library_index(libraries)
    sequences = {}
    for iid, doc in sorted(cases.items()):
        need(set(doc) == set(native.BLANK) and not validate_steps_doc(doc), "invalid native input for extraction")
        sequences[iid] = list(_tokens(doc))
    generated = {}
    selected = {iid: {} for iid in cases}
    longest = min(MAX_BLOCK, max(map(len, sequences.values())))
    for size in range(longest, min_steps - 1, -1):
        groups = defaultdict(list)
        for iid, tokens in sequences.items():
            for start in range(len(tokens) - size + 1):
                key = tuple(tokens[start:start + size])
                if None not in key:
                    groups[key].append((iid, start))
        ranked = [(len({i for i, _ in hits}), key) for key, hits in groups.items() if len(hits) >= 2]
        for count, key in sorted(ranked, key=lambda item: (-item[0], item[1])):
            if count < 2:
                break
            hits, ends = [], {}
            for iid, start in groups[key]:
                if start >= ends.get(iid, 0) and None not in sequences[iid][start:start + size]:
                    hits.append((iid, start))
                    ends[iid] = start + size
            if len(ends) < 2:
                continue
            candidates = existing.get(key, [])
            need(len(candidates) <= 1, "ambiguous equivalent target procedures")
            if candidates:
                name, = candidates
            else:
                name = "SILS_Common_" + digest(key)[:16]
                need(name.casefold() not in reserved, "library name collision; never overwrite an existing definition")
                reserved.add(name.casefold())
                first, offset = hits[0]
                body = _body(cases[first], offset, size)
                generated[name] = {"lib_func": name, "lib_name": name, "isinit": False, "lib_stb": body,
                                   "lib_value": body["steps"][0].get("purpose") or name}
            for iid, start in hits:
                sequences[iid][start:start + size] = [None] * size
                selected[iid][start] = (name, size)

    rewritten, mappings = {}, {}
    for iid, doc in cases.items():
        steps, trace = [], []
        index = 0
        while index < len(doc["steps"]):
            step = doc["steps"][index]
            if index not in selected[iid]:
                steps.append(step)
                index += 1
                continue
            name, size = selected[iid][index]
            steps.append({"no": step["no"], "subroutine": name,
                          "inputs": [None] * len(doc["input_signals"]),
                          "expecteds": [None] * len(doc["expected_signals"])})
            trace.append({"name": name, "no": step["no"],
                          "original": [s["no"] for s in doc["steps"][index:index + size]]})
            index += size
        rewritten[iid] = {**doc, "steps": steps}
        mappings[iid] = trace
    return generated, rewritten, mappings


def _recordings(doc, resources, built):
    # The production CSV recorder also includes *unused* headers of reached libraries.
    from app.services.lanmatrix.silver_json_export import build_signal_list

    used = built["library"]["subroutines"]
    return build_signal_list(
        SimpleNamespace(get_field={"steps": doc}.get),
        [SimpleNamespace(get_field=row.get) for row in resources["lib"] if lib_name(row) in used],
    )


def _proof(original, rewritten, trace, before, after):
    """Compare the actual exporter + parser output, expanding only our new wrappers."""
    from app.services.ai.validators import validate_steps_doc

    need(not validate_steps_doc(rewritten), "invalid rewritten case")
    missing, unknown, conflicts, used = native._deps(
        rewritten, {"target": after}, {"resources": {s: [] for s in native.SHEETS}})
    need(not (any(missing.values()) or unknown or conflicts), "unresolved refactored dependencies")
    previous = native.effective_doc(original, before["resources"])
    current = native.effective_doc(rewritten, after["resources"])
    need(_recordings(original, before["resources"], previous) == _recordings(rewritten, after["resources"], current),
         "recorded signal list or order changed")
    subs = current["library"]["subroutines"]
    calls = {m["no"]: m for m in trace}
    expanded = []
    for step in current["testcase"]["steps"]:
        change = calls.get(step["no"])
        if not change:
            expanded.append(step)
            continue
        name = change["name"]
        routine = subs[name]
        need(step == {"no": step["no"], "actions": [{"subroutine": name}]} and
             routine["kind"] == "process" and not routine.get("params") and
             routine.get("default_timeout", 5) == previous["testcase"]["default_timeout"] and
             len(routine["steps"]) == len(change["original"]), "non-transparent process call")
        change["library_steps"] = [s["no"] for s in routine["steps"]]
        expanded.extend({**s, "no": no} for s, no in zip(routine["steps"], change["original"]))
    need(digest({**current["testcase"], "steps": expanded}) == digest(previous["testcase"]) and
         digest(previous["constants"]) == digest(current["constants"]) and
         all(subs.get(k) == v for k, v in previous["library"]["subroutines"].items()),
         "expanded runner behavior changed")
    return {sheet: sorted(keys) for sheet, keys in used.items()}


def _source(paths):
    capture, packet, response, receipt, prompt = paths
    snap = native.sealed(load(capture), native.SNAP)
    native.loopback(snap["url"])
    pkt, reply = load(packet), load(response)
    report, _, patch = native.validate(pkt, reply, snap)
    need(report["status"] == "READY_FOR_AUTHORIZED_CLI_WRITE" and patch,
         "resolve dependencies and protect existing cases before factoring")
    check_receipt(pkt, reply, report, receipt, prompt)
    need(report.get("generator_verification") == "MATCHED_OPERATOR_WIRE_RECEIPT",
         "require original Pi/Qwen receipt for every source")
    row, = snap["target"]["items"]
    need(snap["target"]["project_id"] != snap["reference"]["project_id"] and
         row.get("sheet") == "test" and type(row["id"]) is int and row["id"] > 0 and row["uuid"] and
         type(row["version"]) is int and row["version"] >= 0 and pkt["test_id"], "invalid target identity")
    need(row.get("book_id") is None, "project-level capture cannot establish book-scoped I/O")
    return snap, entry(reply["steps_doc"]), {
        "receipt": report["generation_receipt"], "basis": report["basis"],
        "native_sha256": report["native_sha256"], "capture_sha256": snap["sha256"],
    }


def _context(snap):
    return digest([snap["url"], {k: v for k, v in snap["target"].items() if k != "items"}])


def _confirm_additions(previous, current, generated):
    """Fresh readback may contain exactly the requested lib additions, never a new baseline."""
    need(previous["url"] == current["url"], "readback on wrong server")
    old, new = previous["target"], current["target"]
    remaining = []
    found = set()
    identifiers = {r.get("item_id") for r in old["resources"]["lib"]}
    for row in new["resources"]["lib"]:
        name = lib_name(row)
        if name not in generated:
            remaining.append(row)
            continue
        iid = row.get("item_id")
        need(type(iid) is int and iid > 0 and iid not in identifiers and name not in found and
             not row.get("lib_arg") and not row.get("lib_para") and
             digest({k: entry(row[k]) if k == "lib_stb" else row.get(k) for k in generated[name]})
             == digest(generated[name]), "missing, duplicate or changed library readback")
        identifiers.add(iid)
        found.add(name)
    restored = {**new, "resources": {**new["resources"], "lib": remaining}}
    need(found == generated.keys() and digest(restored) == digest(old),
         "row, version or dependency context changed; stop and recapture")


def plan(args):
    need(2 <= len(args.case) <= 256, "supply 2 to 256 independent target cases")
    originals, sources, snapshots = {}, {}, {}
    scope = None
    uuids, tests = set(), set()
    for paths in args.case:
        capture, document, source = _source(paths)
        target = capture["target"]
        scope = scope or _context(capture)
        row, = target["items"]
        iid = row["id"]
        test = row.get("test_id") or row["case_id"]
        need(_context(capture) == scope and iid not in originals and row["uuid"] not in uuids and test not in tests,
             "mixed target contexts or repeated case identity")
        uuids.add(row["uuid"])
        tests.add(test)
        originals[iid], sources[iid], snapshots[iid] = document, source, capture

    additions, changed, trace = factor(originals, target["resources"]["lib"], args.min_steps)
    ready = not additions or bool(args.after)
    checked = snapshots
    if args.after:
        checked = {}
        for path in args.after:
            fresh = native.sealed(load(path), native.SNAP)
            row, = fresh["target"]["items"]
            iid = row["id"]
            need(iid in snapshots and iid not in checked, "unrelated or duplicate readback")
            _confirm_additions(snapshots[iid], fresh, additions)
            checked[iid] = fresh
        need(checked.keys() == snapshots.keys() and len({_context(x) for x in checked.values()}) == 1,
             "incomplete or inconsistent new captures")

    results = {}
    for iid in sorted(originals):
        if not trace[iid]:
            continue
        snap = checked[iid]
        now = snap["target"]
        if not ready:
            resources = now["resources"]
            now = {**now, "resources": {**resources, "lib": [*resources["lib"], *additions.values()]}}
        deps = _proof(originals[iid], changed[iid], trace[iid], snapshots[iid]["target"], now)
        row, = now["items"]
        results[iid] = {
            "schema": native.READY, "origin": snap["url"], "target_project_id": now["project_id"],
            "item_id": iid, "item_uuid": row["uuid"], "expected_version": row["version"],
            "test_id": row.get("test_id") or row["case_id"], "capture_sha256": snap["sha256"],
            "native_sha256": digest(changed[iid]), "source": sources[iid], "calls": trace[iid],
            "generator_verification": "DETERMINISTIC_EXTRACTION_FROM_MATCHED_LOCAL_QWEN",
            "used": deps, "runtime_conversion": "OFFLINE_ONLY", "live_execution": "NOT_RUN",
            "status": "READY_FOR_AUTHORIZED_CLI_WRITE" if ready else "NEEDS_LIBRARY_READBACK",
        }

    new_private(args.out)
    status = ("NO_COMMON_BLOCK" if not results else next(iter(results.values()))["status"])
    summary = {"status": status, "cases": len(results), "new_libraries": 0 if ready else len(additions),
               "calls": sum(map(len, trace.values())), "case_patches": len(results) if ready else 0, "run": False}
    dump(args.out / "plan.json", native.seal({
        "schema": "sils-workflow.shared-lib/1", **summary, "target_project_id": target["project_id"],
        "origin": capture["url"], "results": list(results.values()), "generated": additions,
    }))
    if not ready:
        for i, row in enumerate(additions.values(), 1):
            values = {**row, "lib_stb": json.dumps(row["lib_stb"], ensure_ascii=False, allow_nan=False)}
            dump(args.out / f"lib-{i}.create.json", {"sheet": "lib", "values": values})
    else:
        for iid, report in results.items():
            folder = args.out / f"case-{iid}"
            folder.mkdir()
            dump(folder / "result.json", native.seal(report))
            dump(folder / "case.patch.json", {"version": report["expected_version"], "changes": {
                "steps": json.dumps(changed[iid], ensure_ascii=False, separators=(",", ":"), allow_nan=False)}})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", nargs=5, type=Path, required=True,
                        metavar=("CAPTURE", "PACKET", "REPLY", "RECEIPT", "PROMPT"))
    parser.add_argument("--after", action="append", type=Path,
                        help="Fresh capture for each original case after authorized creation of all planned libraries")
    parser.add_argument("--min-steps", type=int, default=2, help="Length of a shared block, 1 to 64 (default: 2)")
    parser.add_argument("--out", type=Path, required=True)
    try:
        print(json.dumps(plan(parser.parse_args(argv)), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, ImportError) as exc:
        message = str(exc) if isinstance(exc, native.NativeCheckError) else type(exc).__name__
        parser.exit(1, f"sils-shared-lib: {message}\n")


if __name__ == "__main__":
    main()
