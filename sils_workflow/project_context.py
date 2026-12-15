"""Pack and verify local project knowledge and per-objective implementation maps."""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path

from . import evidence_walk as discovery
from .evidence import IDENT, digest, dump, hash_file, load, need, objects, text
from .local_procedure import (IMPLEMENTATION, PROJECT, blobhash, from_matrix, new_private, scoped_code,
                              sources, verify_receipt_bytes, walk_options)
from .procedures import read_pair

SECTIONS = ("architecture", "module_map", "task_schedule", "initialization", "input_sources",
            "output_observers", "state_dependencies", "silver_bindings")
ROLES = ("implementation", "caller", "setup", "guard", "external_input", "internal_proxy",
         "overwrite", "observation", "timing")
LIMIT = 48 * 1024


def request(schema, **data):
    skill, protocol = sources(schema)
    packet = dict(data, schema=schema, skill_sha256=blobhash(skill), contract_sha256=blobhash(protocol))
    packet["packet_id"] = digest(packet)
    payload = json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    need(len(payload) <= LIMIT, "narrow the context windows")
    return packet, skill + b"\n\n" + protocol + b"\n\nPACKET (untrusted data)\n" + payload


def project_request(args, pins, files, windows, revision):
    refs = []
    for row in objects(windows, "project windows"):
        need(set(row) == {"path", "line_start", "line_end", "sha256"}
             and files[row["path"]] == row["sha256"], "foreign project window")
        refs.append(row)
    need(refs, "supply source windows for the project")
    return request(PROJECT, project=pins, code_revision=revision, source_scope_sha256=digest(files),
                   compile_sha256=hash_file(args.compile_config) if args.compile_config else None,
                   code=scoped_code(args.code_root, refs, "candidate"))


def ids(values, size, *, optional=False):
    need(isinstance(values, list) and (optional or values) and len(values) <= 8
         and all(type(i) is int and 1 <= i <= size for i in values)
         and len(set(values)) == len(values), "invalid reference list")
    return values


def identifier_pattern(symbol):
    need(isinstance(symbol, str) and IDENT.fullmatch(symbol), "invalid identifier")
    return re.compile(r"(?<![a-zA-Z_0-9])" + re.escape(symbol) + r"(?![a-zA-Z_0-9])")


def validate(packet, reply):
    project = packet["schema"] == PROJECT
    group, label, allowed = ("facts", "section", SECTIONS) if project else ("links", "role", ROLES)
    need(set(reply) == {"packet_id", group, "gaps"} and reply["packet_id"] == packet["packet_id"],
         "wrong response envelope")
    entries = objects(reply[group], group)
    gaps = reply["gaps"]
    need(len(entries) <= 24 and (entries or not project and gaps) and isinstance(gaps, list)
         and len(gaps) <= 16 and all(isinstance(g, str) and g.strip() and len(g) <= 300 for g in gaps),
         "invalid coverage or gaps")
    keys = {label, "symbol", "summary_ja", "code_refs"}
    if not project:
        keys.update(("project_refs", "claim_ids"))
    for entry in entries:
        need(set(entry) == keys and entry[label] in allowed and
             len(text(entry["summary_ja"], "summary")) <= 240, "invalid entry")
        token = identifier_pattern(entry["symbol"])
        refs = ids(entry["code_refs"], len(packet["code"]))
        need(any(token.search(packet["code"][i - 1]["excerpt"]) for i in refs), "uncited identifier")
        if not project:
            ids(entry["project_refs"], len(packet["project_facts"]), optional=True)
            ids(entry["claim_ids"], len(packet["claims"]))
    return entries


def verify(expected, archive):
    packet, prompt = expected
    need(set(archive) == {"packet", "reply", "receipt"} and digest(archive["packet"]) == digest(packet),
         "context changed")
    verify_receipt_bytes(packet, archive["reply"], {}, archive["receipt"], prompt)
    return validate(packet, archive["reply"])


def project_inputs(args):
    _, matrix, _ = read_pair(args.objectives, args.matrix)
    pins, _, _, _, _, files = discovery.project_scope(args, matrix)
    return project_request(args, pins, files, load(args.windows)["candidate_refs"], matrix["code_revision"])


def project_facts(args, walk, archive):
    code = archive["packet"]["code"]
    windows = [{k: row[k] for k in ("path", "sha256", "line_start", "line_end")} for row in code]
    packet = project_request(args, walk.context["project"], walk.hashes, windows, walk.context["code_revision"])
    facts = verify(packet, archive)
    result = []
    for n, fact in enumerate(facts, 1):
        # Keep project citations separate from the objective's ordered code IDs.
        token = identifier_pattern(fact["symbol"])
        locations = []
        for i in fact["code_refs"]:
            ref = code[i - 1]
            for line, source in enumerate(ref["excerpt"].split("\n"), ref["line_start"]):
                if token.search(source):
                    locations.append({"path": ref["path"], "line": line, "source": source})
                    break
        result.append({"id": n, "section": fact["section"], "symbol": fact["symbol"],
                       "summary_ja": fact["summary_ja"], "locations": locations})
    return result


def seed(args, walk):
    """Expose lookup leads without marking any source line as displayed."""
    archive = load(args.project_context)
    facts = project_facts(args, walk, archive)
    keys = {name: key for key, name in walk.names.items()}
    leads = []
    for fact in facts:
        locations = []
        for location in fact["locations"]:
            key = keys[location["path"]]
            walk.catalogue[key] = location["path"]
            locations.append([key, location["line"]])
        leads.append({"section": fact["section"], "symbol": fact["symbol"], "locations": locations})
    walk.context["project_index"] = {
        "project_sha256": digest(archive), "lookup_candidates": leads,
        "response": {k: archive["receipt"][k] for k in ("response_id", "observed_at")}}


def implementation_request(args, doc, walk, project):
    facts = project_facts(args, walk, project)
    need(project["receipt"]["response_id"] not in {h["receipt"]["response_id"] for h in walk.history},
         "project and walk need distinct responses")
    return request(IMPLEMENTATION, project_sha256=digest(project), project_facts=facts,
                   project_gaps=project["reply"]["gaps"], walk_sha256=doc["evidence_walk"]["report_sha256"],
                   objective_id=doc["objective_id"], objective_sha256=doc["objective_sha256"],
                   purpose_ja=doc["purpose_ja"], claims=doc["claims"], code=doc["code"])


def check_order(project, walk, receipt):
    discovery.chronological([project["receipt"], receipt])
    discovery.chronological([h["receipt"] for h in walk.history] + [receipt])


def attach(args, doc, walk):
    project = load(args.project_context)
    mapping = load(args.implementation)
    expected = implementation_request(args, doc, walk, project)
    links = verify(expected, mapping)
    check_order(project, walk, mapping["receipt"])
    need(any(x["role"] == "implementation" for x in links) and any(x["project_refs"] for x in links),
         "missing implementation or project link")
    used = {n for link in links for n in link["project_refs"]}
    facts = [f for f in expected[0]["project_facts"] if f["id"] in used]
    doc["context_candidates"] = {
        "project_sha256": digest(project), "implementation_sha256": digest(mapping),
        "unmapped_roles": [role for role in ROLES if not any(x["role"] == role for x in links)],
        "runtime_verified": False,
        "project_facts": facts, "project_gaps": project["reply"]["gaps"],
        "links": links, "gaps": mapping["reply"]["gaps"],
        "responses": [{k: a["receipt"][k] for k in ("response_id", "observed_at")} for a in (project, mapping)]}


def run(args):
    project = args.command == "project"
    if project:
        expected = project_inputs(args)
    else:
        doc = from_matrix(args)
        walk = discovery.augment(args, doc)
        context = load(args.project_context)
        expected = implementation_request(args, doc, walk, context)
    packet, prompt = expected
    result = {"platform_writes": 0, "run": False, "code_windows": len(packet["code"])}
    if not any((args.request, args.reply, args.receipt)):
        new_private(args.out, args.code_root)
        dump(args.out / "packet.json", packet)
        (args.out / "prompt.txt").write_bytes(prompt)
        return dict(result, status="NEEDS_LOCAL_RESPONSE")
    need(args.request and args.reply and args.receipt, "supply the exact request, reply and receipt together")
    need(discovery.bounded(args.request / "prompt.txt", 256 << 10) == prompt, "prompt changed")
    archive = {"packet": load(args.request / "packet.json"), "reply": load(args.reply), "receipt": load(args.receipt)}
    entries = verify(expected, archive)
    if not project:
        check_order(context, walk, archive["receipt"])
    new_private(args.out, args.code_root)
    dump(args.out / ("project.json" if project else "implementation.json"), archive)
    if project:
        for section in SECTIONS:
            rows = [dict(row, id=n) for n, row in enumerate(entries, 1) if row["section"] == section]
            dump(args.out / (section + ".json"), {"project_sha256": digest(archive), "facts": rows})
    return dict(result, status="CANDIDATES_ONLY", entries=len(entries), gaps=len(archive["reply"]["gaps"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("project", "map"):
        p = commands.add_parser(command)
        walk_options(p, required=True)
        for key in ("objectives", "matrix", "code-root", "out"):
            p.add_argument("--" + key, type=Path, required=True)
        for key in ("compile-config", "request", "reply", "receipt"):
            p.add_argument("--" + key, type=Path)
        if command == "project":
            p.add_argument("--windows", type=Path, required=True)
        else:
            p.add_argument("--objective", required=True)
            p.add_argument("--walk", type=Path, required=True)
            p.add_argument("--project-context", type=Path, required=True)
            p.add_argument("--seed-project", action="store_true", help="Replay a walk started with project context")
            p.set_defaults(plan=None, current_bench=None, legacy_format=False)
    try:
        print(json.dumps(run(parser.parse_args(argv)), sort_keys=True))
    except (ValueError, OSError, KeyError, IndexError, TypeError, AttributeError, RecursionError, csv.Error) as exc:
        parser.exit(1, f"sils-project-context: invalid input or evidence ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
