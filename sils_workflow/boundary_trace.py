"""Replay a checked semantic case and trace its sources against one pinned Silver export."""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

from . import evidence_walk as ew
from . import native_surface as surface
from .evidence import NON_CODE, dump, load, need, objects, text
from .local_procedure import (BOUNDARY, BOUNDARY_REPAIR, PACKET, scoped_code, sources,
                              verify_receipt_bytes, walk_options)

REPORT = "sils-workflow.boundary-trace/1"
ORIGINS = {"EXTERNAL", "SOFTWARE_HOOK", "INTERNAL", "PARAMETER", "UNKNOWN"}
MAX_EXPORTS = 48
# Source chains may contain a symbolic array index. Keep the original spelling
# and whitespace. Never evaluate it or convert it to a numeric Silver element.
SOURCE_EXPR = re.compile(
    r"[A-Za-z_][A-Za-z_0-9]*(?:(?:\.|->|::)[A-Za-z_][A-Za-z_0-9]*"
    r"|\[[ \t]*(?:[0-9]+|[A-Za-z_][A-Za-z_0-9]*)[ \t]*\])*")


class InaccurateCitation(ValueError):
    """An existing displayed line did not support the proposed token."""


def checked_surface(args, context, files):
    folder = args.surface
    packet = load(folder / "packet.json")
    design = load(args.design)
    reply, receipt = load(args.surface_reply), load(args.surface_receipt)
    verify_receipt_bytes(packet, reply, {}, receipt, ew.bounded(folder / "prompt.txt", 256 << 10))
    need(surface.has_id(design, {PACKET}) and design["basis"] == "VERIFIED_MATRIX_PAIR"
         and design["objective_sha256"] == context["objective_sha256"]
         and design["packet_id"] == packet["design_packet_id"]
         and all(design.get(k) == packet.get(k) for k in (
             "project_id", "objective_id", "purpose_ja", "code", "claims", "source_pins", "context_candidates")),
         "foreign design packet")
    pins = context["project"]
    source = packet["source_pins"]
    need(all(row["source"]["sha256"] == pins["registry_sha256"] for row in packet["target_exports"]),
         "surface and trace use different registries")
    need(packet["objective_id"] == context["objective_id"] and packet["project_id"] == pins["project_id"]
         and packet["purpose_ja"] == context["purpose_ja"] and source["matrix_sha256"] == pins["matrix_sha256"]
         and source["source_scope_sha256"] == context["source_scope_sha256"] and source["model"] == pins["model"],
         "foreign surface scope")
    need(source["code_revision"] == context["code_revision"] and source["document"] == context["document"],
         "foreign revision")

    def clauses(doc):
        return sorted((c["field"], c["ref"], c["quote"]) for c in doc["claims"])

    need(clauses(packet) == clauses(context), "design claims changed")
    if "context_candidates" in packet:
        need(packet["context_candidates"]["project_sha256"] == context["project_index"]["project_sha256"],
             "foreign project context")
    for n, ref in enumerate(packet["code"], 1):
        need(ref["id"] == n and files[ref["path"]] == ref["sha256"] and
             scoped_code(args.code_root, [ref], ref["basis"])[0]["excerpt"] == ref["excerpt"],
             "source evidence changed")
    semantic, bindings = surface.validate(packet, reply)
    need(bindings["requirements"] and bindings["capability"] != "ALL_LISTED_ROLES_PROVED",
         "trace needs open role evidence")
    return design, packet, receipt, semantic, bindings


class BoundaryWalk(ew.Walk):
    schema = BOUNDARY
    rounds = 6
    max_replies = rounds + 1

    def request_gaps_valid(self, gaps):
        # A lookup may carry open questions. They stay in the checked history only.
        return isinstance(gaps, list) and len(gaps) <= 12 and all(
            isinstance(g, str) and 0 < len(g.strip()) <= 300 for g in gaps)

    def initialize(self, args):
        need("R" in self.raw and "project_index" in self.context, "registry and project index required")
        design, packet, receipt, semantic, bindings = checked_surface(args, self.context, self.hashes)
        self.discovery = design.get("evidence_walk", {}).get("responses", [])
        self.mapping = design.get("context_candidates", {}).get("responses", [self.context["project_index"]["response"]])
        self.surface_receipt = receipt
        self.design_id = design["packet_id"]
        self.source_lines = {}
        self.check_order([])
        self.registry = surface.Registry(args.registry, self.raw["R"], self.context["project"]["registry_sha256"])
        self.context["surface"] = {"packet_id": packet["packet_id"], "scope": semantic["scope"],
                                   "response": {k: receipt[k] for k in ("response_id", "observed_at")}}
        self.context["claims"] = packet["claims"]
        self.targets = []
        self.context["targets"] = self.targets
        self.paths = []
        keys = {name: key for key, name in self.names.items()}
        for n, req in enumerate(bindings["requirements"], 1):
            role, ix, symbol = req["role"], req["index"], req["source_symbol"]
            operand = semantic["inputs" if role == "stimulus" else "observations"][ix - 1]
            state, _ = self.registry.match(symbol, role)
            target = {"id": n, "role": role, "index": ix, "claim": operand["claim"],
                      "symbol": symbol, "level": operand.get("level"), "direct_match": state, "windows": []}
            self.targets.append(target)
            for i in dict.fromkeys(req["code_refs"] + operand["code_refs"]):
                ref = packet["code"][i - 1]
                key = keys[ref["path"]]
                target["windows"].append([key, ref["line_start"], ref["line_end"]])
                for line, value in enumerate(ref["excerpt"].split("\n"), ref["line_start"]):
                    self.show(key, line, value)
        for fact in self.context["project_index"]["lookup_candidates"]:
            if fact["section"] in ("input_sources", "output_observers", "silver_bindings"):
                for key, line in fact["locations"]:
                    self.show(key, line, self.raw[key].split("\n")[line - 1])
        if "D" in self.raw:
            from .modified_access import MAX_SBS_REPLACE, MAX_SBS_SCHEDULE, scan_sbs

            sbs_info = scan_sbs(self.raw["D"], [])
            self.context["deployment_summary"] = sbs_info["summary"]
            d_lines = self.raw["D"].split("\n")
            show_d = set(sbs_info["schedule_lines"][:MAX_SBS_SCHEDULE]) | set(
                sbs_info["replace_lines"][:MAX_SBS_REPLACE]
            )
            for n in sorted(show_d):
                self.show("D", n, d_lines[n - 1])
        self.seed_lines = {key: dict(lines) for key, lines in self.lines.items()}

    def issue(self):
        # A literal registry query can reveal an alias. Only a code citation can support selecting it.
        symbols_0 = [target["symbol"] for target in self.context["targets"] if target.get("symbol")]
        symbols_0.extend(self.registry.by_line[n]["fields"]["source_symbol"]
                         for n in self.lines.get("R", {}) if n in self.registry.by_line)
        expr_re = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:(?:\.|->|::)[A-Za-z_][A-Za-z_0-9]*|\[[0-9]+\])*")
        code_symbols = []
        for key, lines in self.lines.items():
            if key in self.names:
                for line in lines.values():
                    code_symbols.extend(expr_re.findall(line))
        tier0 = [row for name in dict.fromkeys(symbols_0) for row in self.registry.symbols.get(name, [])]
        tier1 = []
        tier2 = []
        prioritized_dirs = {"m", "modify", "modified", "input", "in", "write", "inout"}
        for name in dict.fromkeys(code_symbols):
            for row in self.registry.symbols.get(name, []):
                if row["fields"]["direction"].lower() in prioritized_dirs:
                    tier1.append(row)
                else:
                    tier2.append(row)
        found = []
        seen_rows = set()
        for row in (*tier0, *tier1, *tier2):
            key = (row["source"]["path"], row["source"]["line"])
            if key not in seen_rows:
                seen_rows.add(key)
                found.append(row)
        self.context["typed_candidates"] = [dict(row["fields"], line=row["source"]["line"])
                                            for row in found[:MAX_EXPORTS]]
        self.context["omitted_records"] = max(0, len(found) - MAX_EXPORTS)
        super().issue()
        if self.history and self.stop == "CONTEXT_LIMIT":
            # Retain the original windows and the *entire* latest lookup page. Earlier
            # pages remain in the replay and can still be cited by their original IDs.
            page = {key: dict(lines) for key, lines in self.seed_lines.items()}
            for result in self.results:
                q = result["query"]
                if q["kind"] == "files":
                    continue
                hits = result.get("matches")
                if q["kind"] == "lines":
                    hits = ((q["file"], n) for n in range(q["start"], result["end"] + 1))
                for key, n in hits:
                    page.setdefault(key, {})[n] = self.lines[key][n]
            self.context["earlier_lines_in_history"] = sum(map(len, self.lines.values())) - sum(map(len, page.values()))
            self.status, self.stop = ew.PENDING, None
            super().issue(page)

    def check_order(self, tail):
        for responses in (self.discovery, self.mapping):
            ew.chronological([*responses, self.surface_receipt, *tail])

    def verify(self, item):
        reply = super().verify(item)
        self.check_order([h["receipt"] for h in self.history] + [item["receipt"]])
        return reply

    def checked_path(self, target, path):
        need(set(path) == {"id", "origin", "chain", "endpoint", "finding_ja", "gap_ja"}
             and all(len(text(path[k], k)) <= 240 for k in ("finding_ja", "gap_ja")), "invalid trace fields")
        role, symbol = target["role"], target["symbol"]
        origin, chain, endpoint = path["origin"], path["chain"], path["endpoint"]
        allowed = ORIGINS if role == "stimulus" else {"OBSERVATION", "UNKNOWN"}
        need(origin in allowed and isinstance(chain, list) and len(chain) <= 8
             and (chain or origin == "UNKNOWN"), "invalid source classification")
        refs = []
        for citation in chain:
            need(isinstance(citation, list) and len(citation) == 3, "invalid trace citation")
            key, line, token = citation
            need(key in self.names and type(line) is int and line in self.lines.get(key, {})
                 and isinstance(token, str) and len(token) <= 256 and SOURCE_EXPR.fullmatch(token),
                 "unseen source or invalid symbol")
            if key not in self.source_lines:
                clean = NON_CODE.sub(lambda m: " " + "\n" * m.group().count("\n"), self.raw[key])
                self.source_lines[key] = clean.split("\n")
            source = self.source_lines[key][line - 1]
            if not re.search(r"(?<![A-Za-z_0-9.])" + re.escape(token) + r"(?![A-Za-z_0-9.])", source):
                raise InaccurateCitation("inaccurate source symbol")
            name = self.names[key]
            refs.append({"path": name, "sha256": self.hashes[name], "line": line, "symbol": token})
        tokens = {ref["symbol"] for ref in refs}
        need(not chain or not symbol or any(
            token == symbol and any(key == file and start <= line <= end for file, start, end in target["windows"])
            for key, line, token in chain), "missing original symbol in the checked window")
        state, record = "NO_ENDPOINT", None
        if endpoint is not None:
            need(origin != "UNKNOWN" and symbol and endpoint in tokens and surface.SYM.fullmatch(endpoint),
                 "missing endpoint evidence")
            state, record = self.registry.match(endpoint, role)
            need(state in {"MODIFY_VISIBLE_ONLY", "TYPED_CANDIDATE"}
                 and any(r["line"] == record["source"]["line"] for r in self.packet["typed_candidates"]),
                 "missing, ambiguous, hidden or wrong-direction endpoint")
        _, direct = self.registry.match(symbol, role)
        return {**target, "direct_export": direct, "origin_candidate": origin, "source_chain": refs,
                "endpoint_state": state, "endpoint_export": record, "finding_ja": path["finding_ja"],
                "gap_ja": path["gap_ja"], "runtime_verified": False}

    def repair(self, target, rejected):
        self.schema = BOUNDARY_REPAIR
        self.skill, self.contract = sources(self.schema)
        self.rounds = len(self.history) + 1
        page = {key: dict(lines) for key, lines in self.seed_lines.items()}
        for key, n, token in rejected["chain"]:
            need(key in self.names and type(n) is int and n in self.lines.get(key, {})
                 and isinstance(token, str) and len(token) <= 256 and SOURCE_EXPR.fullmatch(token),
                 "invalid repair citation")
            matches = [i for i, line in self.lines[key].items() if token in line]
            literal = re.compile(r"(?<![A-Za-z_0-9])" + re.escape(token) + r"(?![A-Za-z_0-9])")
            need(any(literal.search(self.lines[key][i]) for i in matches), "no source evidence for repair")
            for i in sorted(matches, key=lambda i: (abs(i - n), i))[:8] + [n]:
                for j in range(i-1, i+2):
                    if j in self.lines[key]:
                        page.setdefault(key, {})[j] = self.lines[key][j]
        self.results = []
        self.context["targets"] = [target]
        self.context["rejected_path"] = rejected
        self.context.pop("earlier_lines_in_history", None)
        super().issue(page)

    def accept(self, item):
        repairing = self.schema == BOUNDARY_REPAIR
        if item["reply"]["status"] == "REQUEST":
            need(not repairing, "repair cannot request another page")
            return super().accept(item)
        reply = self.verify(item)
        need(self.history and set(reply) == {"packet_id", "status", "paths"} and reply["status"] == "TRACE",
             "trace requires a prior lookup")
        targets = self.context["targets"]
        paths = objects(reply["paths"], "paths")
        indexed = {ew.number(p["id"], 1, len(self.targets)): p for p in paths}
        need(len(indexed) == len(paths) and set(indexed) == {t["id"] for t in targets}, "missing or duplicate targets")
        if repairing:
            targets = self.targets
            indexed = {**{p["id"]: p for p in self.history[-1]["reply"]["paths"]}, **indexed}
        checked, failed = [], []
        for target in targets:
            try:
                checked.append(self.checked_path(target, indexed[target["id"]]))
            except InaccurateCitation:
                if repairing:
                    raise
                failed.append(target)
        need(len(failed) <= 1, "multiple inaccurate paths")
        self.history.append(item)
        if failed:
            return self.repair(failed[0], indexed[failed[0]["id"]])
        self.paths = checked
        self.status = "NEEDS_BOUNDARY_EVIDENCE"

    def manifest(self):
        rows = [p["endpoint_export"]["source"] for p in self.paths if p["endpoint_export"]]
        if not rows:
            return None
        return {"schema": "sils-workflow.native-interface-evidence/1", "project_id": self.context["project"]["project_id"],
                "design_packet_id": self.design_id, "files": [{"kind": "interface", "path": rows[0]["path"],
                    "sha256": rows[0]["sha256"], "typed_lines": sorted({r["line"] for r in rows})}]}

    def report(self):
        base = super().report()
        if self.status == ew.PENDING:
            return base
        return {**base, "schema": REPORT, "project": self.context["project"], "surface": self.context["surface"],
                "objective_id": self.context["objective_id"], "paths": self.paths, "interface_manifest": self.manifest(),
                "runtime_verified": False,
                "platform_writes": 0, "sbs_writes": 0, "run": False}


def run(args):
    args.seed_project = True
    if args.command == "replay":
        walk = ew.replay(args, args.report, BoundaryWalk)
        need(walk.status != ew.PENDING, "trace is still pending")
    else:
        walk = ew.advance(args, BoundaryWalk, "trace.json")
        manifest = walk.manifest()
        if manifest:
            dump(args.out / "interface-manifest.json", manifest)
    return {"status": walk.status, "stop_reason": walk.stop, "rounds": len(walk.history),
            "targets": len(walk.targets), "paths": len(walk.paths),
            "endpoint_states": dict(Counter(p["endpoint_state"] for p in walk.paths)),
            "runtime_verified": False, "platform_writes": 0, "sbs_writes": 0, "run": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("start", "next", "replay"):
        p = sub.add_parser(cmd)
        walk_options(p, required=True)
        p.add_argument("--compile-config", type=Path)
        p.add_argument("--objective", required=True)
        paths = ["objectives", "matrix", "code-root", "project-context", "design",
                 "surface", "surface-reply", "surface-receipt", "report" if cmd == "replay" else "out"]
        if cmd == "next":
            paths.extend(["previous", "reply", "receipt"])
        for name in paths:
            p.add_argument("--" + name, type=Path, required=True)
    try:
        print(json.dumps(run(parser.parse_args(argv)), sort_keys=True))
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError, RecursionError, csv.Error) as exc:
        parser.exit(1, f"sils-boundary-trace: invalid input or evidence ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
