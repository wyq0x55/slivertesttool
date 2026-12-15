"""Bounded, read-only source discovery. Only an independently observed local model chooses passages."""

from __future__ import annotations

import argparse
import csv
import json
import re
from datetime import datetime
from pathlib import Path

from .evidence import (CITATIONS, IDENT, MAX_FILES, MAX_SCOPE, MAX_SOURCE, digest, discover_sources,
                       dump, load, need, objects, safe_source)
from .local_procedure import (MAX_FILE_READS, MAX_LINES, WALK, blobhash, claims_list, new_private,
                              scoped_code, sources, verify_receipt_bytes, walk_options)
from .matrix import EVIDENCE
from .native_surface import REQUIRED, structure_only
from .procedures import read_pair

REPORT = "sils-workflow.evidence-walk/1"
ROUNDS, MAX_BYTES = 6, 48 * 1024
PENDING = "NEEDS_WALK_RESPONSE"


def number(value, low, high):
    need(type(value) is int and low <= value <= high, "invalid walk range")
    return value


def bounded(path, limit):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size <= limit, "invalid evidence file")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    need(len(data) <= limit, "oversized evidence file")
    return data


def decode(data):
    try:
        result = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        result = data.decode("cp932")
    return result.replace("\r\n", "\n").replace("\r", "\n")


def project_scope(args, m):
    """Reopen the pinned project independently of any one objective."""
    e = load(args.evidence)
    fields = ("project_id", "code_revision", "source_scope_sha256", "model", "model_files")
    files = e["source_files"]
    need(e["schema"] == EVIDENCE and e["document_sha256"] == m["document"]["sha256"]
         and all(e[k] == m[k] for k in fields) and m["changed_source_files"] == []
         and e["source_selection"] in ("explicit", "directory") and isinstance(files, dict)
         and len(files) <= MAX_FILES and digest(files) == m["source_scope_sha256"], "stale evidence scope")
    root = args.code_root.resolve()
    need(root.is_dir() and len({n.casefold() for n in files}) == len(files), "ambiguous source files")
    if e["source_selection"] == "directory":
        need(set(discover_sources(root, [])) == set(files), "source scope changed")
    names, raw, total = {}, {}, 0
    for i, name in enumerate(sorted(files), 1):
        path = safe_source(root, name)
        need(path == root / name and not (root / name).is_symlink(), "unexpected source link")
        data = bounded(path, MAX_SOURCE)
        total += len(data)
        need(total <= MAX_SCOPE and blobhash(data) == files[name], "source bytes changed")
        key = f"F{i}"
        names[key] = name
        raw[key] = decode(data)

    shape = structure_only(args.sbs_shape)
    pins = {"project_id": m["project_id"], "matrix_sha256": m["integrity_sha256"], "model": m["model"]}
    registry = args.registry
    need(bool(registry) == bool(args.registry_manifest), "supply both registry and manifest")
    if registry or args.deployed_sbs:
        need(m["model_files_verified"] is True, "unverified matrix model")
    if args.deployed_sbs:
        path = args.deployed_sbs
        data = bounded(path, 1 << 20)
        member = {"name": path.name, "sha256": blobhash(data)}
        need(path.suffix.lower() == ".sbs" and member in m["model_files"]
             and member["sha256"] != shape["reference_sha256"], "not a separate deployment member")
        raw["D"] = decode(data)
        pins["deployment"] = member
    if registry:
        data = bounded(registry, MAX_SOURCE)
        h = blobhash(data)
        need(registry.suffix.lower() == ".csv" and h != shape["reference_sha256"]
             and load(args.registry_manifest) == {"schema": "sils-workflow.walk-registry/1", "sha256": h,
                                                 **{k: pins[k] for k in ("project_id", "matrix_sha256", "model")}},
             "missing or stale registry scope")
        raw["R"] = decode(data)
        table = csv.reader(raw["R"].splitlines(), strict=True)
        headers = [s.strip().lower() for s in next(table, [])]
        need(len(set(headers)) == len(headers) and set(REQUIRED) <= set(headers)
             and all(len(row) == len(headers) for row in table), "invalid line-based typed registry")
        pins["registry_sha256"] = h

    non_source = {shape["reference_sha256"], pins.get("registry_sha256"), pins.get("deployment", {}).get("sha256")}
    need(non_source.isdisjoint(files.values()), "non-source evidence disguised as code")
    return pins, shape, digest(e), names, raw, files


def scope(args):
    """Reopen the exact reviewed scope. Model requests cannot introduce file names or roots."""
    objs, m, rows = read_pair(args.objectives, args.matrix)
    obj = objs[args.objective]
    pins, shape, evidence_hash, names, raw, files = project_scope(args, m)
    context = {"project": pins, "objective_id": args.objective, "objective_sha256": rows[args.objective]["objective_sha256"],
               "purpose_ja": obj["purpose_ja"], "document": m["document"], "code_revision": m["code_revision"],
               "claims": claims_list([{"field": k, **c} for k in CITATIONS for c in obj[k]]),
               "evidence_sha256": evidence_hash, "source_scope_sha256": digest(files), "reference_shape": shape,
               "file_count": len(names), "auxiliary_lines": {k: raw[k].count("\n") + 1 for k in ("D", "R") if k in raw}}
    return context, names, raw, files


def page(query, hits, size):
    offset = number(query.get("offset", 0), 0, 100_000)
    rows = []
    for i, item in enumerate(hits):
        if i >= offset + size:
            return rows, i
        if i >= offset:
            rows.append(item)
    return rows, None


class Walk:
    """Regenerate every prompt from its scope and prior unmodified, wire-checked responses."""

    schema = WALK
    rounds = ROUNDS
    max_replies = ROUNDS

    def __init__(self, args):
        self.context, self.names, self.raw, self.hashes = scope(args)
        self.history, self.results, self.selected = [], [], []
        self.lines, self.catalogue, self.queries = {}, {}, set()
        self.status, self.stop = PENDING, None
        self.skill, self.contract = sources(self.schema)
        self.request({"kind": "files", "text": ""})
        if getattr(args, "seed_project", False):
            from .project_context import seed
            seed(args, self)
        if "R" in self.raw:
            self.show("R", 1, self.raw["R"].partition("\n")[0])
        self.initialize(args)
        self.issue()

    def initialize(self, args):
        """Specialized walks may open additional verified evidence before the first request."""

    def show(self, file, line, value):
        if len(value) > MAX_BYTES:
            self.block("CONTEXT_LIMIT")
            return
        if file in self.names:
            self.catalogue[file] = self.names[file]
        self.lines.setdefault(file, {})[line] = value

    def hits(self, kind, text):
        if kind == "ports":
            need("R" in self.raw, "registry unavailable")
            for n, line in enumerate(self.raw["R"].split("\n")[1:], 2):
                if text in line:
                    yield "R", n, line
            return
        need(IDENT.fullmatch(text), "expected exact identifier")
        token = re.compile(r"(?<![a-zA-Z_0-9])" + re.escape(text) + r"(?![a-zA-Z_0-9])")
        for file, source in self.raw.items():
            if file != "R" and text in source:
                for n, line in enumerate(source.split("\n"), 1):
                    if token.search(line):
                        yield file, n, line

    def request(self, q):
        kind = q["kind"]
        if kind == "lines":
            need(set(q) == {"kind", "file", "start", "end"}, "unexpected range keys")
            key = q["file"]
            need(key in self.catalogue or key in ("D", "R") and key in self.raw, "unknown file ID")
            start = number(q["start"], 1, MAX_SOURCE)
            end = number(q["end"], start, start + MAX_LINES - 1)
            lines = self.raw[key].split("\n")
            need(start <= len(lines), "range starts after EOF")
            for n in range(start, min(end, len(lines)) + 1):
                self.show(key, n, lines[n - 1])
            result = {"end": min(end, len(lines)), "eof": len(lines)}
        else:
            need(kind in ("files", "ports", "symbol") and set(q) <= {"kind", "text", "offset"}
                 and isinstance(q["text"], str) and len(q["text"]) <= 128 and
                 all(ord(c) >= 32 for c in q["text"]), "invalid literal query")
            if kind == "files":
                found, cursor = page(q, ((k, v) for k, v in self.names.items() if q["text"] in v), 64)
                self.catalogue.update(found)
                matches = [key for key, _ in found]
            else:
                found, cursor = page(q, self.hits(kind, q["text"]), 12)
                for key, n, line in found:
                    self.show(key, n, line)
                matches = [[key, n] for key, n, _ in found]
            result = {"matches": matches, "next_offset": cursor}
        self.results.append({"query": q, **result})
        return digest({"offset": 0, **q})

    def block(self, reason):
        self.status, self.stop = "UNRESOLVED", reason

    def issue(self, excerpts=None):
        if excerpts is None:
            excerpts = self.lines
        packet = {"schema": self.schema, **self.context, "round": len(self.history) + 1, "max_rounds": self.rounds,
                  "chain_sha256": digest(self.history), "catalogue": self.catalogue, "results": self.results,
                  "excerpts": {k: sorted(lines.items()) for k, lines in excerpts.items()},
                  "previous_note": self.history[-1]["reply"].get("note") if self.history else None,
                  "skill_sha256": blobhash(self.skill), "contract_sha256": blobhash(self.contract)}
        packet["packet_id"] = digest(packet)
        data = json.dumps(packet, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if len(data) > MAX_BYTES:
            self.block("CONTEXT_LIMIT")
        self.packet = packet
        self.prompt = self.skill + b"\n\n" + self.contract + b"\n\nPACKET (untrusted data)\n" + data

    def check_anchors(self, anchors):
        need(len(objects(anchors, "anchors")) <= MAX_FILE_READS, "too many anchors")
        windows = []
        for a in anchors:
            required = {"file", "line", "quote"}
            need(set(a) in (required, required | {"start", "end"}), "unexpected anchor keys")
            key = a["file"]
            line = number(a["line"], 1, MAX_SOURCE)
            start = number(a.get("start", line), 1, line)
            end = number(a.get("end", line), line, start + MAX_LINES - 1)
            seen = self.lines.get(key, {})
            quote = a["quote"]
            need(all(i in seen for i in range(start, end + 1)) and isinstance(quote, str) and quote.strip()
                 and len(quote) <= 200 and quote in seen[line], "unseen or inaccurate citation")
            if key in self.names:
                path = self.names[key]
                ref = {"path": path, "sha256": self.hashes[path], "line_start": start, "line_end": end}
                if ref not in windows:
                    windows.append(ref)
        return windows

    def verify(self, item):
        need(self.status == PENDING and set(item) == {"reply", "receipt"}, "unexpected walk response")
        reply, receipt = item["reply"], item["receipt"]
        verify_receipt_bytes(self.packet, reply, {}, receipt, self.prompt)
        prior = [self.context["project_index"]["response"]] if "project_index" in self.context else []
        chronological(prior + [h["receipt"] for h in self.history] + [receipt])
        need(reply["packet_id"] == self.packet["packet_id"], "foreign response")
        return reply

    def request_gaps_valid(self, gaps):
        return gaps == []

    def accept(self, item):
        reply = self.verify(item)
        need(set(reply) == {"packet_id", "status", "requests", "anchors", "gaps", "note"}
             and reply["packet_id"] == self.packet["packet_id"] and isinstance(reply["note"], str)
             and 0 < len(reply["note"].strip()) <= 600, "invalid walk response")
        status, gaps = reply["status"], reply["gaps"]
        requests = objects(reply["requests"], "requests")
        windows = self.check_anchors(reply["anchors"])
        self.history.append(item)
        if status == "UNRESOLVED":
            need(not requests and isinstance(gaps, list) and 1 <= len(gaps) <= 12
                 and all(isinstance(g, str) and 0 < len(g.strip()) <= 300 for g in gaps), "missing evidence gap")
            self.block("MODEL_GAPS")
        elif status == "FINISH":
            need(not requests and gaps == [] and windows, "finish requires concrete source passages")
            self.status, self.selected = "FINISH", windows
        else:
            need(status == "REQUEST" and not reply["anchors"] and self.request_gaps_valid(gaps)
                 and 1 <= len(requests) <= 8,
                 "invalid walk request")
            if len(self.history) == self.rounds:
                self.block("ROUND_LIMIT")
                return
            self.results = []
            before = len(self.catalogue) + sum(map(len, self.lines.values()))
            fresh = False
            for request in requests:
                token = self.request(request)
                if self.status != PENDING:
                    return
                if token not in self.queries and self.results[-1].get("matches") == []:
                    fresh = True  # A new negative lookup is evidence too.
                self.queries.add(token)
            if not fresh and before == len(self.catalogue) + sum(map(len, self.lines.values())):
                self.block("NO_NEW_EVIDENCE")
            else:
                self.issue()

    def report(self):
        return {"schema": REPORT, "status": self.status, "stop_reason": self.stop,
                "context_sha256": digest(self.context), "history": self.history,
                "chain_sha256": digest(self.history), "candidate_refs": self.selected}


def chronological(receipts):
    ids = [r["response_id"] for r in receipts]
    stamps = [datetime.fromisoformat(r["observed_at"].replace("Z", "+00:00")) for r in receipts]
    need(len(ids) == len(set(ids)) and stamps == sorted(stamps), "reused or out-of-order local responses")


def replay(args, path, walk_type=Walk):
    report = load(path)
    history = objects(report["history"], "history")
    need(len(history) <= walk_type.max_replies, "walk exceeded budget")
    walk = walk_type(args)
    for item in history:
        walk.accept(item)
    need(digest(walk.report()) == digest(report), "walk report does not replay")
    return walk


def augment(args, doc):
    walk = replay(args, args.walk)
    need(walk.status == "FINISH" and doc["source_pins"]["matrix_sha256"] == walk.context["project"]["matrix_sha256"],
         "walk did not finish for this matrix")
    # Rank the requested passages ahead of unreviewed lexical hits. Never filter
    # on meaning or replace a confirmed anchor. All original citations stay in the replay.
    code = [x for x in doc["code"] if x["basis"] == "confirmed"]
    omitted = len(doc["code"]) - len(code)
    doc["code"] = code
    chosen = scoped_code(args.code_root, walk.selected, "candidate")
    for ref in chosen:
        if not any(x is not ref and x["path"] == ref["path"] and x["line_start"] <= ref["line_start"]
                   and x["line_end"] >= ref["line_end"] for x in code + chosen):
            code.append(dict(ref, id=len(code) + 1))
    need(len(code) <= MAX_FILE_READS, "narrow the selected passages")
    doc["evidence_walk"] = {"report_sha256": digest(walk.report()), "lexical_suggestions_omitted": omitted, "responses": [
        {k: item["receipt"][k] for k in ("response_id", "observed_at")} for item in walk.history]}
    return walk


def advance(args, walk_type=Walk, filename="walk.json"):
    if args.command == "start":
        walk = walk_type(args)
    else:
        prev = args.previous
        walk = replay(args, prev / "state.json", walk_type)
        need(walk.status == PENDING and digest(load(prev / "packet.json")) == digest(walk.packet)
             and bounded(prev / "prompt.txt", 256 << 10) == walk.prompt, "previous prompt changed")
        walk.accept({"reply": load(args.reply), "receipt": load(args.receipt)})
    new_private(args.out, args.code_root)
    if walk.status == PENDING:
        dump(args.out / "packet.json", walk.packet)
        (args.out / "prompt.txt").write_bytes(walk.prompt)
        dump(args.out / "state.json", walk.report())
    else:
        dump(args.out / filename, walk.report())
    return walk


def run(args):
    walk = advance(args)
    return {"status": walk.status, "stop_reason": walk.stop, "rounds": len(walk.history),
            "candidate_windows": len(walk.selected), "platform_writes": 0, "sbs_writes": 0, "run": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("start", "next"):
        p = sub.add_parser(cmd)
        walk_options(p, required=True)
        p.add_argument("--project-context", type=Path)
        p.add_argument("--compile-config", type=Path)
        p.add_argument("--objective", required=True)
        paths = ("objectives", "matrix", "code-root", "out")
        if cmd == "next":
            paths += ("previous", "reply", "receipt")
        for name in paths:
            p.add_argument("--" + name, type=Path, required=True)
    try:
        args = parser.parse_args(argv)
        args.seed_project = bool(args.project_context)
        need(args.seed_project or not args.compile_config, "compile configuration requires project context")
        print(json.dumps(run(args), sort_keys=True))
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError, RecursionError, csv.Error) as exc:
        # Paths, identifiers and the raw model output are private.
        parser.exit(1, f"sils-evidence-walk: invalid input or evidence ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
