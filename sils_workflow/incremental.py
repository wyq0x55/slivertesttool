"""Freeze local dependencies and report change impact. No generation, publication or execution."""
from __future__ import annotations

import argparse
import csv
import io
import json
from collections import defaultdict
from pathlib import Path

from . import batch_review, field_handoff, local_procedure as local, modify, native_procedure as native, review
from .evidence import (CITATIONS, MAX_FILES, MAX_SCOPE, MAX_SOURCE, SourceIndex, digest, discover_sources, dump,
                       hash_file, load, model_inputs, need, objects, safe_source, text)
from .matrix import EVIDENCE, by_id
from .native_surface import SAFE, exports
from .procedures import read_pair
from .work_layout import GROUP_FIELDS

INDEX = "sils-workflow.incremental-index/1"
BASE = "sils-workflow.baseline/1"
PLAN = "sils-workflow.impact/1"


def artifact(root, rel):
    """Archive references are data, not arbitrary local paths or commands."""
    text(rel, "archive member")
    need("\\" not in rel and ":" not in rel and all(x not in ("", ".", "..") for x in rel.split("/")),
         "expected a relative archive path")
    path = (root / rel).resolve()
    need(path.is_relative_to(root.resolve()), "archive member outside root")
    return path


def registry(path):
    """Index entire typed rows, including unit/encoding. Never infer direction from visibility."""
    if not path:
        return {}, None
    need(path.suffix.lower() == ".csv" and path.stat().st_size <= 16 << 20, "invalid typed registry")
    data = path.read_bytes()
    try:
        raw = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raw = data.decode("cp932")
    stamp = local.blobhash(data)
    typed = exports([dict(path="registry.csv", kind="interface", line_start=1, sha256=stamp, excerpt=raw)])
    table = csv.DictReader(io.StringIO(raw), strict=True)
    want = [n.strip().lower() for n in (table.fieldnames or [])]
    need(len(want) == len(set(want)) and "native_path" in want, "ambiguous registry columns")
    result = {}
    for row in table:
        need(None not in row and None not in row.values(), "ragged registry row")
        fields = dict(zip(want, row.values()))
        key = fields["native_path"]
        need(key.strip() == key and key not in result, "ambiguous native path")
        result[key] = digest(fields)
    need(result and list(result) == [x["fields"]["native_path"] for x in typed], "invalid typed registry row")
    return result, stamp


def routing(path, members):
    """Only isolate single-line port changes. Unsupported dialects require full rebinding."""
    if not path:
        return None
    need(model_inputs([path])[0] in members, "SBS is not a verified installed member")
    if len(members) != 1 or path.stat().st_size > 1 << 20:
        return None
    raw = path.read_bytes()
    need(local.blobhash(raw) == members[0]["sha256"], "SBS changed while reading")
    try:
        directives = modify._directives(raw)
    except ValueError:
        return None
    fixed, paths, storage = {}, {}, set()
    for line, (kind, args) in directives.items():
        if kind not in ("modify", "input", "output"):
            fixed[str(line)] = [kind, args]
            continue
        if (len(args) not in (2, 4) or not all(SAFE.fullmatch(k) for k in args[:2])
                or args[0] in paths or args[1] in storage):
            return None
        paths[args[0]] = digest([kind, args])
        storage.add(args[1])
    return dict(context=digest([path.name, fixed]), paths=paths)


def fingerprints(a, m, e):
    need(a.document.name == m["document"]["filename"] and hash_file(a.document) == m["document"]["sha256"]
         == e["document_sha256"], "wrong design bytes")
    need(e["schema"] == EVIDENCE and not m["changed_source_files"] and m["model_files_verified"] is True
         and all(e[k] == m[k] for k in ("project_id", "code_revision", "source_scope_sha256", "model", "model_files"))
         and model_inputs(a.model_file) == m["model_files"], "stale matrix evidence or model")
    files = e["source_files"]
    need(e["source_selection"] in ("directory", "explicit") and len(files) <= MAX_FILES
         and len({p.casefold() for p in files}) == len(files) and digest(files) == m["source_scope_sha256"],
         "invalid source manifest")
    if e["source_selection"] == "directory":
        need(set(discover_sources(a.code_root, [])) == set(files), "source scope changed")
    total = 0
    for rel, pin in files.items():
        path = safe_source(a.code_root, rel)
        size = path.stat().st_size
        total += size
        need(size <= MAX_SOURCE and total <= MAX_SCOPE and hash_file(path) == pin, "changed source bytes")
    sbs = [x for x in m["model_files"] if x["name"].lower().endswith(".sbs")]
    routes = routing(a.deployed_sbs, sbs)
    ports, reg_sha = registry(a.registry)
    versions = dict(document=m["document"]["sha256"], source=m["source_scope_sha256"], revision=m["code_revision"],
                    compile_config=hash_file(a.compile_config) if a.compile_config else None,
                    model=m["model"], binaries=digest([x for x in m["model_files"] if x not in sbs]),
                    sbs=digest(sbs) if sbs else None, registry=reg_sha, capabilities=m["capabilities_sha256"])
    return versions, ports, routes


def identities(m, rows, h, index):
    need(set(index) - {"batches"} == {"schema", "project_id", "matrix_sha256", "handoff_sha256", "rows"}
         and index["schema"] == INDEX and index["project_id"] == m["project_id"]
         and index["matrix_sha256"] == m["integrity_sha256"] == h["matrix_integrity_sha256"]
         and index["handoff_sha256"] == digest(h), "foreign index or handoff")
    need(h["schema"] == field_handoff.SCHEMA and h["mode"] == "OFFLINE_REVIEW_ONLY" and h["blockers"] == [],
         "expected a complete field handoff")
    names = h["columns"]["test"]
    links, values = h["review_index"], h["preview"]["test"]
    need("test_id" in names and len(names) == len(set(names)) and len(values) == len(links)
         and set(by_id(links, "objective_id")) == set(rows), "incomplete business identities")
    metadata = by_id(objects(index["rows"], "index rows"), "test_id")
    need(set(by_id(links, "validation_id")) == set(metadata)
         and len({k.casefold() for k in metadata}) == len(metadata), "ambiguous business IDs")
    result = {}
    for link, values_row in zip(links, values):
        tid, oid = link["validation_id"], link["objective_id"]
        fields = dict(zip(names, values_row))
        need(len(values_row) == len(names) and fields["test_id"] == tid == tid.strip()
             and link["stage2_row_sha256"] == digest(rows[oid])
             and all(fields[k] == rows[oid][source] for k, source in field_handoff.SOURCES.items()
                     if k != "test_id" and fields.get(k) is not None), "business ID or source field mismatch")
        if any(fields.get(k) is not None for k in GROUP_FIELDS):
            need(all(fields.get(k) is not None for k in GROUP_FIELDS), "incomplete Japanese grouping")
        meta = metadata[tid]
        need(set(meta) <= {"test_id", "ownership", "source_files", "ports", "review"}
             and meta.get("ownership") in (None, "MANUAL", "REVIEWED"), "unknown ownership or index keys")
        result[oid] = (fields, meta)
    return result


def init(a):
    _, m, rows = read_pair(a.objectives, a.matrix)
    h = load(a.handoff)
    index = dict(schema=INDEX, project_id=m["project_id"], matrix_sha256=m["integrity_sha256"],
                 handoff_sha256=digest(h), rows=[dict(test_id=r["validation_id"]) for r in h["review_index"]])
    identities(m, rows, h, index)
    return index


def individual(root, files):
    need(set(files) == {"packet", "result", "prompt"}, "incomplete review archive")
    p = load(artifact(root, files["packet"]))
    skill, contract = local.sources(local.REVIEW)
    need(p["schema"] == local.REVIEW and p["skill_sha256"] == local.blobhash(skill)
         and p["contract_sha256"] == local.blobhash(contract), "foreign review contract")
    saved = native.sealed(load(artifact(root, files["result"])), review.RESULT)
    prompt = artifact(root, files["prompt"])
    need(prompt.stat().st_size <= 256 << 10, "oversized review prompt")
    route = {}
    local.verify_receipt_bytes(p, saved["candidate"], route, saved["generation_receipt"], prompt.read_bytes())
    summary = review.validate(p, saved["candidate"])
    expected = native.seal(dict(schema=review.RESULT, packet_id=p["packet_id"], candidate=saved["candidate"],
                                project_id=p["project_id"], objective_id=p["objective_id"], test_id=p["test_id"],
                                execution="NOT_RUN", authorized=False, **route, **summary))
    need(expected == saved, "review report drift")
    return p, saved


def batches(root, paths, ids):
    need(isinstance(paths, list), "invalid batch archives")
    results, parents = {}, {}
    for path in paths:
        folder = artifact(root, path)
        packet, index, reviews = batch_review.replay(folder)
        by_oid = by_id(batch_review.expand(packet), "objective_id")
        parent = packet["retry_of"]
        if parent:
            expected = batch_review.retry_packet(*parents[parent["index_sha256"]], list(by_oid))
            need(packet == expected, "retry changed scope or diagnostic evidence")
        else:
            parents[index["sha256"]] = (packet, index, reviews)
        for item in index["rows"]:
            oid = item["objective_id"]
            need(oid in ids and "review" not in ids[oid][1], "foreign or duplicate scene row")
            if parent:
                need(results[oid][-1] == parent["index_sha256"], "row already retried")
            else:
                need(oid not in results, "duplicate scene row")
            results[oid] = (by_oid[oid], reviews.get(oid), text(item["scene_id"], "scene"), item["status"],
                            item["retry_reason"], parent is not None, index["sha256"])
    return results


def context_sources(packet, files):
    paths = {loc["path"] for fact in packet.get("context_candidates", {}).get("project_facts", [])
             for loc in fact["locations"]}
    need(paths <= files.keys(), "project dependency outside the pinned scope")
    return paths


def join_review(a, packet, obj, m, tid, files, ports, registry_sha):
    pins = packet["source_pins"]
    need(packet["objective_id"] == obj["id"] and packet["project_id"] == m["project_id"]
         and packet["purpose_ja"] == obj["purpose_ja"] and packet["test_id"] in (None, tid), "foreign case")
    if packet["basis"] == "VERIFIED_MATRIX_PAIR":
        need(pins["matrix_sha256"] == m["integrity_sha256"] and all(pins[k] == m[k] for k in (
            "document", "code_revision", "source_scope_sha256", "model", "capabilities_sha256")), "stale review pins")
    else:
        need(packet["basis"] == "UNVERIFIED_ROW" and packet["test_id"] == tid and pins is None, "unbound review")
    claims = [(c["field"], c["ref"], c["quote"]) for c in packet["claims"]]
    need(all(type(c["id"]) is int and c["id"] == i for i,c in enumerate(packet["claims"],1))
         and sorted(claims) == sorted((f, c["ref"], c["quote"]) for f in CITATIONS for c in obj[f]),
         "missing or foreign review citation")
    for ref in packet["code"]:
        need(files[ref["path"]] == ref["sha256"] and local.scoped_code(a.code_root, [ref], "candidate")[0]["excerpt"]
             == ref["excerpt"], "review source drift")
    for record in packet["interface_evidence"]:
        need(record["kind"] == "interface" and Path(record["path"]).suffix.lower() == ".csv"
             and registry_sha and record["sha256"] == registry_sha, "foreign typed interface evidence")
        data = csv.DictReader(io.StringIO(record["excerpt"]), strict=True)
        header = [n.strip().lower() for n in data.fieldnames]
        need(len(set(header)) == len(header) and "native_path" in header, "ambiguous review registry")
        for row in data:
            fields = dict(zip(header, row.values()))
            need(None not in row and ports.get(fields["native_path"]) == digest(fields), "stale review port")


def resource_id(sheet, name):
    return sheet + ":" + digest(name)


def dependencies(candidate, installed, doc, ports):
    """Resolve original library and constant references, not name substrings or global sheet versions."""
    proposed = {"resources": {k: [r["values"] for r in candidate["resources"][k]] if candidate else []
                              for k in native.SHEETS}}
    wanted = native.catalog(proposed)
    current = native.catalog(installed)
    used = {k: set(wanted[k]) for k in native.SHEETS}
    missing, conflicts = set(), set()
    if doc != native.BLANK:
        # Uninstalled proposals cannot repair missing dependencies of an existing procedure.
        _, missing, conflicts, linked = native._deps(doc, {"target": installed},
                                                     {"resources": {k: [] for k in native.SHEETS}})
        try:
            # The closure walker intentionally recognises known names only; the offline
            # platform converter additionally rejects unknown names and malformed calls.
            native.effective_doc(doc, installed["resources"])
        except ValueError:
            conflicts.add(("test", "UNRESOLVED_TARGET_DOCUMENT"))
        for k in used:
            used[k].update(linked[k])
    used["io"].update(ports)
    resources = {}
    for sheet, names in used.items():
        for name in sorted(names):
            existing, requested = current[sheet].get(name), wanted[sheet].get(name)
            rid = resource_id(sheet, name)
            resources[rid] = {"installed": digest(existing) if existing else None,
                              "proposed": digest(native.sem(sheet, requested)) if requested else None}
            if existing and requested and native.sem(sheet, existing) != native.sem(sheet, requested):
                conflicts.add((sheet, name))
    return resources, used["io"], bool(missing or conflicts)


def claim_key(field, citation):
    return field + ":" + digest({"ref": citation["ref"], "quote": citation["quote"]})


def ownership(candidate, packet):
    """An ownership edge records model citations. It never makes an operation an assertion."""
    if not candidate or not candidate["steps_doc"]:
        return [], {}
    claims = {c["id"]: claim_key(c["field"], c) for c in packet["claims"]}
    codes = {c["id"]: c["path"] for c in packet["code"]}
    basis_by_resource = {resource_id(k, native.key_for(k, r["values"])): dict(
        design=[claims[i] for i in r["design_claims"]], code=[codes[i] for i in r["code_refs"]])
        for k, proposals in candidate["resources"].items() for r in proposals}
    constants = {v["values"]["const_name"] for v in candidate["resources"]["const"]}
    parts = [("case", candidate["steps_doc"], candidate["basis"])]
    for lib in candidate["resources"]["lib"]:
        v = lib["values"]
        parts.append((resource_id("lib", native.key_for("lib", v)), v["lib_stb"], lib["basis"]))
    edges = []
    for owner, doc, basis in parts:
        cited = {b["no"]: b for b in basis}
        for step in doc["steps"]:
            b = cited[step["no"]]
            used = {}
            for role, cells, cols in (("input", "inputs", "input_signals"), ("observation", "expecteds", "expected_signals")):
                used[role] = [resource_id("io", pair[1]) for pair, value in zip(doc[cols], step[cells])
                              if value is not None]
            # Review grammar allows one scalar or named constant after the comparison.
            operands = {str(v).split()[-1] for v in step["inputs"] + step["expecteds"] if v is not None}
            edges.append(dict(owner=owner, no=step["no"], sha256=digest(step), **used,
                              const=[resource_id("const", name) for name in sorted(constants & operands)],
                              call=resource_id("lib", step["subroutine"]) if step.get("subroutine") else None,
                              clock=digest(step["timing"]) if step.get("timing") else None,
                              design=[claims[i] for i in b["design_claims"]],
                              expected=[claims[i] for i in b["oracle_claims"]]))
    return edges, basis_by_resource


def freeze(a):
    objs, m, rows = read_pair(a.objectives, a.matrix)
    h, e, index = load(a.handoff), load(a.evidence), load(a.index)
    versions, ports, routes = fingerprints(a, m, e)
    ids = identities(m, rows, h, index)
    confirmed = {ref["path"] for row in rows.values() for ref in row["code_refs"]}
    bindings = by_id(e["bindings"], "objective_id")
    need(set(bindings) <= set(rows), "foreign matrix evidence")
    for oid, row in rows.items():
        if row["code_refs"] or row["trace_key"]:
            b = bindings[oid]
            need(b["reviewed"] is True and b["trace_key"] == row["trace_key"]
                 and b["objective_sha256"] == row["objective_sha256"]
                 and all(b[k] == e[k] for k in ("project_id","document_sha256","code_revision","model","source_scope_sha256"))
                 and row["code_refs"] == b["code_refs"], "confirmed matrix evidence drift")
    sources = SourceIndex(a.code_root, confirmed, set(), anchor_files=confirmed)
    need(all(sources.verify_anchor(r) for row in rows.values() for r in row["code_refs"]),
         "stale confirmed source location")
    root = a.index.parent
    grouped = batches(root, index.get("batches", []), ids)
    target = {"resources": {k: [] for k in native.SHEETS}, "signals": [], "items": []}
    if a.capture:
        cap = native.sealed(load(a.capture), native.SNAP)
        target = cap["target"]
        need(cap["url"] == h["server"] and target["code"] == h["target_code"]
             and target["project_id"] != cap["reference"]["project_id"]
             and set(target["resources"]) == set(native.SHEETS), "wrong target capture")
    items = by_id(target["items"], "test_id")
    need(set(items) <= {v[0]["test_id"] for v in ids.values()}
         and len({r["id"] for r in items.values()}) == len({r["uuid"] for r in items.values()}) == len(items),
         "foreign or duplicate captured row")
    result, scenes, variants = {}, defaultdict(list), defaultdict(set)
    for oid, (fields, meta) in ids.items():
        obj, row, tid = objs[oid], rows[oid], fields["test_id"]
        refs = row["code_refs"] or row["code_candidates"]
        need(all(e["source_files"][r["path"]] == r["sha256"] for r in refs), "foreign code evidence")
        files = {r["path"] for r in refs}
        for k in ("source_files", "ports"):
            names = meta.get(k, [])
            need(isinstance(names, list) and len(set(names)) == len(names), "invalid dependencies")
        files.update(meta.get("source_files", []))
        need(files <= e["source_files"].keys() and set(meta.get("ports", [])) <= ports.keys(),
             "unknown source or port dependency")
        packet, saved, scene, state, retry, retried, batch = grouped.get(oid, (None,) * 7)
        if "review" in meta:
            packet, saved = individual(root, meta["review"])
            state = saved["status"]
        if packet:
            join_review(a, packet, obj, m, tid, e["source_files"], ports, versions["registry"])
            files.update(r["path"] for r in packet["code"])
            files.update(context_sources(packet, e["source_files"]))
        candidate = saved["candidate"] if saved else None
        item = items.get(tid)
        current, doc = None, native.BLANK
        if item:
            need(type(item["id"]) is int and type(item["version"]) is int and item["version"] > 0
                 and item.get("sheet", "test") == "test" and item["uuid"],
                 "invalid captured item")
            doc = native.entry(item.get("steps"))
            current = dict(id=item["id"], uuid=item["uuid"], version=item["version"], steps=digest(doc),
                           occupied=doc != native.BLANK,
                           mismatch=any(v is not None and digest(item.get(k)) != digest(v) for k, v in fields.items()))
        channels = set(meta.get("ports", [])) | {r["path"] for r in row["signal_refs"]}
        deps, channels, blocked = dependencies(candidate, target, doc, channels)
        steps, resource_basis = ownership(candidate, packet)
        for rid, pair in deps.items():
            if pair["proposed"]:
                variants[rid].add(pair["proposed"])
        if scene:
            scenes[scene].append(tid)
        result[tid] = dict(objective_id=oid, trace=row["trace_key"], requirement_id=obj["requirement_id"],
                           scene_id=scene, fields=digest(fields), objective=digest({k:v for k,v in obj.items() if k != "id"}),
                           design={f:[claim_key(f,c) for c in obj[f]] for f in CITATIONS},
                           oracle=digest([c["quote"] for c in obj["expected"]]),
                           matrix=digest([row[k] for k in ("testability", "reason_codes", "signal_refs", "exclusion")]),
                           code=sorted(files), locations=digest(refs), ports=sorted(channels),
                           selection=digest([sorted(meta.get(k, [])) for k in ("source_files", "ports")]),
                           resources=deps, resource_conflict=blocked, current=current, ownership=meta.get("ownership"),
                           review_status=state, review_sha256=saved["sha256"] if saved else None,
                           retry_reason=retry, retried=bool(retried), batch_sha256=batch,
                           steps=steps, resource_basis=resource_basis)
    scene_map = {}
    for scene, members in scenes.items():
        shared = defaultdict(list)
        for tid in sorted(members):
            row = result[tid]
            for f in ("conditions", "preconditions", "stimuli"):
                for evidence in sorted(set(row["design"][f])):
                    shared[evidence].append(tid)
            for rid in row["resources"]:
                shared[rid].append(tid)
        scene_map[scene] = dict(members=sorted(members), shared={k:v for k,v in shared.items() if len(v) > 1})
    for row in result.values():
        if any(len(variants[rid]) > 1 for rid in row["resources"]):
            row["resource_conflict"] = True
    scope = dict(project_id=m["project_id"], target_code=text(h["target_code"], "target"),
                 server=field_handoff.server_id(h["server"]))
    return native.seal(dict(schema=BASE, scope=scope, versions=versions, matrix_sha256=m["integrity_sha256"],
                            handoff_sha256=digest(h), index_sha256=digest(index), evidence_sha256=digest(e),
                            target_id=target.get("project_id"), source_files=e["source_files"], registry=ports,
                            resources={resource_id(k, name):digest(value) for k, sheet in native.catalog(target).items()
                                       for name, value in sheet.items()},
                            routes=routes, rows=result, scenes=scene_map, authorized=False, execution="NOT_RUN"))


def changed(a, b):
    return {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}


def affected(x, y, reasons, routes, resources):
    """Follow exact design/transport/resource edges back to existing review steps only."""
    if not x or not y or not reasons:
        return [], []
    quotes = {q for f in CITATIONS for q in set(x["design"][f]) - set(y["design"][f])}
    used = set(x["resources"]) & (resources | {resource_id("io", path) for path in routes})
    used.update(k for k,b in x["resource_basis"].items() if quotes.intersection(b["design"]))
    broad = not (used or quotes) or any(s in reasons for s in (
        "SOURCE_CHANGED", "COMPILE_CHANGED", "MODEL_CHANGED", "SBS_CHANGED", "UNEXPLAINED_BUILD_REVISION"))
    steps = []
    # Ordinary library bodies precede their callers here; nested/init calls are not review candidates.
    for s in sorted(x["steps"], key=lambda r: r["owner"] == "case"):
        linked = used.intersection(s["input"] + s["observation"] + s["const"]) or s["call"] in used
        if broad or linked or quotes.intersection(s["design"] + s["expected"]):
            steps.append([s["owner"], s["no"]])
            if s["owner"] != "case":
                used.add(s["owner"])
    return sorted(used), steps


def impact(old, new):
    """No old procedure is transplanted: the output is a queue for fresh local analysis only."""
    for base in (old, new):
        native.sealed(base, BASE)
        need(base["authorized"] is False and base["execution"] == "NOT_RUN", "invalid baseline authority")
    need(old["scope"] == new["scope"] and (not old["target_id"] or not new["target_id"]
         or old["target_id"] == new["target_id"]), "project scope changed")
    before, after = old["rows"], new["rows"]
    ov, nv = old["versions"], new["versions"]
    files = changed(old["source_files"], new["source_files"])
    ports = changed(old["registry"], new["registry"])
    resources = changed(old["resources"], new["resources"])
    versions = changed(ov, nv)
    common = []
    if "compile_config" in versions:
        common.append("COMPILE_CHANGED")
    if "revision" in versions and not files:
        common.append("UNEXPLAINED_BUILD_REVISION")
    if "binaries" in versions or any(ov["model"][k] != nv["model"][k] for k in ("id", "version")):
        common.append("MODEL_CHANGED")
    rerouted = set()
    if "sbs" in versions:
        previous, current = old["routes"], new["routes"]
        if previous and current and previous["context"] == current["context"]:
            rerouted = changed(previous["paths"], current["paths"])
        if not rerouted:
            common.append("SBS_CHANGED")
    # Reusing an ID for a different objective or moving the same stable trace onto a second ID
    # is an identity dispute, not an automatic append/delete.
    collisions = set()
    for key in ("trace", "objective_id"):
        prev = {r[key]:tid for tid,r in before.items() if r[key]}
        for tid, r in after.items():
            if key == "objective_id" and tid in before and r["trace"] and before[tid]["trace"] == r["trace"]:
                continue
            if r[key] in prev and prev[r[key]] != tid:
                collisions.update((tid, prev[r[key]]))
    results = []
    for tid in sorted(before.keys() | after.keys()):
        x, y = before.get(tid), after.get(tid)
        reasons, holds = [], []
        if tid in collisions:
            holds.append("IDENTITY_COLLISION")
        if not y:
            holds.append("REMOVED_PRESERVE")
        elif not x:
            reasons.append("ADDED")
        else:
            reasons.extend(common)
            if x["trace"] != y["trace"] or x["requirement_id"] != y["requirement_id"] or (
                    x["objective_id"] != y["objective_id"] and not x["trace"]):
                holds.append("IDENTITY_DRIFT")
            for key, msg in (("objective", "DESIGN_CHANGED"), ("oracle", "ORACLE_CHANGED"),
                             ("selection", "DEPENDENCY_SCOPE_CHANGED"),
                             ("fields", "MATRIX_FIELDS_CHANGED"), ("matrix", "BINDING_CHANGED")):
                if x[key] != y[key]:
                    reasons.append(msg)
            if x["scene_id"] and y["scene_id"] and x["scene_id"] != y["scene_id"]:
                reasons.append("SCENE_CHANGED")
            used = set(x["code"] + y["code"])
            if x["locations"] != y["locations"] or files and (not used or used & files):
                reasons.append("SOURCE_CHANGED")
            paths = set(x["ports"] + y["ports"])
            if ports and (not paths or paths & ports):
                reasons.append("REGISTRY_CHANGED")
            if rerouted and (not paths or paths & rerouted):
                reasons.append("SBS_ROUTE_CHANGED")
            if resources.intersection(x["resources"].keys() | y["resources"].keys()):
                reasons.append("RESOURCE_CHANGED")
            if x["current"] != y["current"] or x["ownership"] != y["ownership"]:
                holds.append("TARGET_DRIFT")
        if y and y["retried"] and y["retry_reason"]:
            holds.append("RETRY_EXHAUSTED")
        if y and (y["resource_conflict"] or (y["current"] and y["current"]["mismatch"])):
            holds.append("TARGET_CONFLICT")
        owners = [r["ownership"] for r in (x, y) if r]
        occupied = any(r and r["current"] and r["current"]["occupied"] for r in (x, y))
        if reasons and (any(owners) or occupied):
            holds.append("PRESERVE_EXISTING")
        if holds:
            status = "NEEDS_REVIEW"
        elif reasons:
            status = "PROPOSE_DIFF"
        elif "REVIEWED" in owners:
            status = "ALREADY_REVIEWED"
        elif "MANUAL" in owners or occupied:
            status = "PRESERVE_MANUAL"
        else:
            status = "UNCHANGED"
        rids, steps = affected(x, y, reasons, ports | rerouted, resources)
        results.append(dict(test_id=tid, status=status, reasons=reasons + holds,
                            affected_resources=rids, affected_steps=steps,
                            rederive_oracle=bool(y and (not x or "ORACLE_CHANGED" in reasons))))
    return native.seal(dict(schema=PLAN, scope=old["scope"], before=old["sha256"], after=new["sha256"],
                            versions_changed=sorted(versions), rows=results,
                            regenerate=[r["test_id"] for r in results if r["status"] == "PROPOSE_DIFF"],
                            retryable=[r["test_id"] for r in results if r["status"] == "UNCHANGED"
                                       and after[r["test_id"]]["retry_reason"]],
                            unchanged=[r["test_id"] for r in results if not r["reasons"]],
                            authorized=False, execution="NOT_RUN"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    i, f, d = (commands.add_parser(k) for k in ("init", "freeze", "diff"))
    for cmd in (i, f):
        for arg in ("objectives", "matrix", "handoff"):
            cmd.add_argument("--" + arg, type=Path, required=True)
    for arg in ("document", "evidence", "index", "code-root"):
        f.add_argument("--" + arg, type=Path, required=True)
    f.add_argument("--model-file", action="append", type=Path, required=True)
    for arg in ("deployed-sbs", "registry", "compile-config", "capture"):
        f.add_argument("--" + arg, type=Path)
    for arg in ("before", "after"):
        d.add_argument("--" + arg, type=Path, required=True)
    for cmd in (i, f, d):
        cmd.add_argument("--out", type=Path, required=True)
    a = parser.parse_args(argv)
    try:
        if a.command == "diff":
            result = impact(load(a.before), load(a.after))
        else:
            result = init(a) if a.command == "init" else freeze(a)
        dump(a.out, result)
        print(json.dumps(dict(schema=result["schema"], rows=len(result["rows"]),
                              regenerate=len(result.get("regenerate", [])), platform_writes=0, execution="NOT_RUN")))
    except (ValueError, KeyError, TypeError, OSError, IndexError, csv.Error, AttributeError, ImportError):
        parser.exit(2, "Incremental analysis refused: verify local evidence, identities and fresh output path.\n")


if __name__ == "__main__":
    main()
