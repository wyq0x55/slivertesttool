"""Audit modified Silver registrations against source writes, C value reads, deployed SBS and run records."""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

from . import boundary_trace as bt
from . import evidence_walk as ew
from . import modify
from . import native_surface as surface
from .evidence import NON_CODE, digest, hash_file, load, need, objects, text
from .local_procedure import MODIFIED_ACCESS, MODIFIED_ACCESS_REPAIR, sources, walk_options

REPORT = "sils-workflow.modified-access/1"
RELATIONS = {"CANDIDATE", "UNRELATED", "UNRESOLVED"}
MAX_PORTS = 16
MAX_SITES = 6
MAX_TEXT = 300
MAX_SBS_SCHEDULE = 64
MAX_SBS_REPLACE = 64
SBS_COMMENT = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)", re.DOTALL)
SBS_DIRECTIVE = re.compile(r"^\s*([A-Za-z_][A-Za-z_0-9]*)\s*\((.*)\)\s*;?\s*$")
NON_ACCESS_DECL = re.compile(r"^\s*(?:extern|typedef)\b")
TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:(?:\.|->|::)[A-Za-z_][A-Za-z_0-9]*|\[[0-9]+\])*")


class InaccurateCitation(ValueError):
    """An existing displayed C source line did not support a variable write or read."""


def _token_pattern(symbol):
    return re.compile(r"(?<![A-Za-z_0-9])" + re.escape(symbol) + r"(?![A-Za-z_0-9])")


def scan_sbs(raw_sbs, ports):
    """Tolerant read-only scanner for deployed Silver .sbs files.

    Preserves quoted strings (e.g. task="Tick") while stripping // and /* */ comments.
    Does not prove compile validity, runtime execution, or live write access.
    """
    clean = SBS_COMMENT.sub(lambda m: " " + "\n" * m.group().count("\n"), raw_sbs)
    lines = clean.split("\n")
    kinds = {}
    counts = Counter()
    schedule_lines = []
    replace_lines = []
    run_in_modify_lines = []
    schedule_kinds = {"task_periodic", "sub_module", "sub_module_connection", "run_in_modify"}
    tracked_kinds = schedule_kinds | {"replace", "modify", "input", "output"}

    for n, line in enumerate(lines, 1):
        match = SBS_DIRECTIVE.match(line)
        kind = match[1] if match else None
        kinds[n] = kind
        if kind in tracked_kinds:
            counts[kind] += 1
        if kind in schedule_kinds:
            schedule_lines.append(n)
        if kind == "replace":
            replace_lines.append(n)
        if kind == "run_in_modify":
            run_in_modify_lines.append(n)

    per_port = []
    for port in ports:
        fields = port["fields"]
        patterns = [_token_pattern(tok) for tok in dict.fromkeys((fields["source_symbol"], fields["native_path"])) if tok]
        sbs_lines = []
        sbs_directives = []
        reg_count = 0
        for n, line in enumerate(lines, 1):
            if any(p.search(line) for p in patterns):
                kind = kinds[n]
                sbs_lines.append(n)
                sbs_directives.append({"line": n, "kind": kind or "other"})
                if kind in {"modify", "input", "output"}:
                    reg_count += 1
        per_port.append({
            "sbs_lines": sbs_lines,
            "sbs_directives": sbs_directives,
            "sbs_registration_count": reg_count,
        })

    summary = {
        "task_periodic": counts["task_periodic"],
        "replace": counts["replace"],
        "sub_module": counts["sub_module"],
        "sub_module_connection": counts["sub_module_connection"],
        "modify": counts["modify"],
        "input": counts["input"],
        "output": counts["output"],
        "run_in_modify": counts["run_in_modify"],
        "has_run_in_modify": bool(run_in_modify_lines),
        "run_in_modify_lines": run_in_modify_lines,
    }
    return {
        "summary": summary,
        "schedule_lines": schedule_lines,
        "replace_lines": replace_lines,
        "ports": per_port,
    }


def verify_run_records(path):
    """Fail-closed inspection of a read-only silver-cli task list JSON snapshot."""
    if path is None:
        return {
            "state": "RUN_RECORDS_NOT_SUPPLIED",
            "sha256": None,
            "total": None,
            "returned": None,
            "truncated": None,
            "completed_passed": 0,
            "runtime_write_proved": False,
            "runtime_consumption_proved": False,
        }
    need(path.is_file() and not path.is_symlink(), "invalid run records file")
    doc = load(path)
    file_sha = hash_file(path)
    need(doc.get("success") is True and isinstance(doc.get("data"), dict), "unsuccessful run records snapshot")
    data = doc["data"]
    tasks = objects(data.get("tasks"), "tasks")
    total = data.get("total")
    returned = data.get("returned", len(tasks))
    truncated = data.get("truncated")
    need(type(total) is int and total >= 0, "invalid task total")
    need(type(returned) is int and returned == len(tasks) and total >= returned, "inconsistent task count")
    need(type(truncated) is bool and truncated == (total > returned), "inconsistent truncation flag")

    current_model = None
    if "models" in data:
        models = objects(data["models"], "models")
        currents = [m for m in models if m.get("is_current")]
        need(len(currents) <= 1, "ambiguous current model in run records")
        if currents:
            m = currents[0]
            current_model = {k: m.get(k) for k in ("id", "name", "version", "exists")}

    completed_passed = sum(
        t.get("status") == "passed" and str(t.get("result") or "").upper() == "PASS"
        for t in tasks
    )
    if truncated:
        state = "RUN_LIST_TRUNCATED"
    elif total == 0:
        state = "NO_PLATFORM_RUNS"
    else:
        state = "PLATFORM_RUNS_NEED_ATTEMPT_PROOF"

    result = {
        "state": state,
        "sha256": file_sha,
        "total": total,
        "returned": returned,
        "truncated": truncated,
        "completed_passed": completed_passed,
        "runtime_write_proved": False,
        "runtime_consumption_proved": False,
    }
    if current_model is not None:
        result["current_model"] = current_model
    return result


class ModifiedAccessWalk(ew.Walk):
    schema = MODIFIED_ACCESS
    rounds = 6
    max_replies = rounds + 1

    def request_gaps_valid(self, gaps):
        return isinstance(gaps, list) and len(gaps) <= 12 and all(
            isinstance(g, str) and 0 < len(g.strip()) <= 300 for g in gaps
        )

    def _source_hits(self, symbol):
        token = _token_pattern(symbol)
        files = set()
        count = 0
        for key in self.names:
            src = self.raw[key]
            if symbol not in src:
                continue
            for line in src.split("\n"):
                if token.search(line):
                    files.add(key)
                    count += 1
        return count, len(files)

    def _discover_ports(self, trace_walk):
        symbols = [target["symbol"] for target in trace_walk.context["targets"] if target.get("symbol")]
        for line_num in sorted(trace_walk.lines.get("R", {})):
            if line_num in self.registry.by_line:
                symbols.append(self.registry.by_line[line_num]["fields"]["source_symbol"])
        for key in sorted(trace_walk.names):
            for line_num in sorted(trace_walk.lines.get(key, {})):
                symbols.extend(TOKEN_RE.findall(trace_walk.lines[key][line_num]))
        rows = []
        seen_lines = set()
        for name in dict.fromkeys(symbols):
            for row in self.registry.symbols.get(name, []):
                line_num = row["source"]["line"]
                if modify.modified(row["fields"]) and line_num not in seen_lines:
                    seen_lines.add(line_num)
                    rows.append(row)
        return rows

    def initialize(self, args):
        need("R" in self.raw and "D" in self.raw and "project_index" in self.context,
             "registry, deployed SBS and project index required")
        design, packet, receipt, semantic, bindings = bt.checked_surface(args, self.context, self.hashes)
        self.discovery = design.get("evidence_walk", {}).get("responses", [])
        self.mapping = design.get("context_candidates", {}).get("responses", [self.context["project_index"]["response"]])
        self.surface_receipt = receipt
        self.trace_receipts = []
        self.source_lines = {}
        self.audited = []
        self.run_records = verify_run_records(getattr(args, "run_records", None))
        self.registry = surface.Registry(args.registry, self.raw["R"], self.context["project"]["registry_sha256"])

        boundary_trace = getattr(args, "boundary_trace", None)
        port_lines = list(getattr(args, "port_line", None) or [])
        need(boundary_trace is not None or port_lines, "supply --boundary-trace or --port-line")

        trace_walk = None
        if boundary_trace is not None:
            trace_walk = ew.replay(args, boundary_trace, bt.BoundaryWalk)
            need(trace_walk.status == "NEEDS_BOUNDARY_EVIDENCE",
                 "boundary trace must finish before modified access audit")
            self.trace_receipts = [h["receipt"] for h in trace_walk.history]
            self.context["boundary_trace_sha256"] = digest(trace_walk.report())
        self.check_order([])

        if port_lines:
            need(all(type(n) is int and n >= 2 for n in port_lines)
                 and len(set(port_lines)) == len(port_lines)
                 and 1 <= len(port_lines) <= MAX_PORTS,
                 "invalid explicit port line list")
            selected_rows = []
            for n in port_lines:
                need(n in self.registry.by_line, "unknown port CSV line")
                row = self.registry.by_line[n]
                need(modify.modified(row["fields"]), "selected CSV line is not a modified port")
                selected_rows.append(row)
        else:
            selected_rows = self._discover_ports(trace_walk)

        need(1 <= len(selected_rows) <= MAX_PORTS, "select 1-16 modified ports to audit")

        sbs_info = scan_sbs(self.raw["D"], selected_rows)
        keys = {name: key for key, name in self.names.items()}
        targets = []
        for n, req in enumerate(bindings["requirements"], 1):
            role, ix, symbol = req["role"], req["index"], req["source_symbol"]
            operand = semantic["inputs" if role == "stimulus" else "observations"][ix - 1]
            state, _ = self.registry.match(symbol, role)
            targets.append({
                "id": n,
                "role": role,
                "index": ix,
                "claim": operand["claim"],
                "symbol": symbol,
                "level": operand.get("level"),
                "direct_match": state,
            })
            for i in dict.fromkeys(req["code_refs"] + operand["code_refs"]):
                ref = packet["code"][i - 1]
                key = keys[ref["path"]]
                for line, value in enumerate(ref["excerpt"].split("\n"), ref["line_start"]):
                    self.show(key, line, value)

        ports = []
        r_lines = self.raw["R"].split("\n")
        for row, sbs_port in zip(selected_rows, sbs_info["ports"]):
            f = row["fields"]
            line_num = row["source"]["line"]
            hit_count, file_count = self._source_hits(f["source_symbol"])
            ports.append({
                "line": line_num,
                "module": f["module"],
                "scope": f["scope"],
                "source_symbol": f["source_symbol"],
                "native_path": f["native_path"],
                "type": f["type"],
                "direction": f["direction"],
                "registry_unique": self.registry.unique(f),
                "sbs_lines": sbs_port["sbs_lines"],
                "sbs_directives": sbs_port["sbs_directives"],
                "sbs_registration_count": sbs_port["sbs_registration_count"],
                "source_hit_count": hit_count,
                "source_file_count": file_count,
            })
            self.show("R", line_num, r_lines[line_num - 1])

        d_lines = self.raw["D"].split("\n")
        show_d = set(sbs_info["schedule_lines"][:MAX_SBS_SCHEDULE]) | set(sbs_info["replace_lines"][:MAX_SBS_REPLACE])
        for port in ports:
            show_d.update(port["sbs_lines"])
        for n in sorted(show_d):
            self.show("D", n, d_lines[n - 1])

        self.ports = list(ports)
        self.context["surface"] = {
            "packet_id": packet["packet_id"],
            "scope": semantic["scope"],
            "response": {k: receipt[k] for k in ("response_id", "observed_at")},
        }
        self.context["claims"] = packet["claims"]
        self.context["targets"] = targets
        self.context["deployment_summary"] = sbs_info["summary"]
        self.context["ports"] = ports
        self.seed_lines = {key: dict(lines) for key, lines in self.lines.items()}

    def issue(self):
        super().issue()
        if self.history and self.stop == "CONTEXT_LIMIT":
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
            ew.chronological([*responses, self.surface_receipt, *self.trace_receipts, *tail])

    def verify(self, item):
        reply = super().verify(item)
        self.check_order([h["receipt"] for h in self.history] + [item["receipt"]])
        return reply

    def checked_sites(self, symbol, items, label):
        need(isinstance(items, list) and len(items) <= MAX_SITES, f"too many or invalid {label} sites")
        refs = []
        seen = set()
        token = _token_pattern(symbol)
        inaccurate = False
        for site in items:
            need(isinstance(site, list) and len(site) == 2, f"invalid {label} citation")
            key, line = site
            need(key in self.names and type(line) is int and line in self.lines.get(key, {}),
                 f"unseen or non-source {label} citation")
            need((key, line) not in seen, f"duplicate {label} citation")
            seen.add((key, line))
            if key not in self.source_lines:
                clean = NON_CODE.sub(lambda m: " " + "\n" * m.group().count("\n"), self.raw[key])
                self.source_lines[key] = clean.split("\n")
            source = self.source_lines[key][line - 1]
            if not token.search(source) or NON_ACCESS_DECL.match(source):
                inaccurate = True
            name = self.names[key]
            refs.append({"path": name, "sha256": self.hashes[name], "line": line})
        return refs, inaccurate

    def checked_port(self, port, entry):
        need(set(entry) == {"line", "writes", "reads", "relation", "finding_ja", "gap_ja"},
             "invalid port audit fields")
        need(type(entry["line"]) is int and entry["line"] == port["line"], "port line mismatch")
        need(entry["relation"] in RELATIONS, "invalid port relation")
        need(all(len(text(entry[k], k)) <= MAX_TEXT for k in ("finding_ja", "gap_ja")), "invalid port text")
        writes, bad_writes = self.checked_sites(port["source_symbol"], entry["writes"], "writes")
        reads, bad_reads = self.checked_sites(port["source_symbol"], entry["reads"], "reads")
        if bad_writes or bad_reads:
            raise InaccurateCitation("inaccurate C access citation")
        need(entry["relation"] != "CANDIDATE" or bool(reads), "CANDIDATE requires a cited C read")
        return {
            **port,
            "writes": writes,
            "reads": reads,
            "relation": entry["relation"],
            "finding_ja": entry["finding_ja"],
            "gap_ja": entry["gap_ja"],
            "source_write_cited": bool(writes),
            "source_read_cited": bool(reads),
            "runtime_write_proved": False,
            "runtime_consumption_proved": False,
            "runtime_verified": False,
        }

    def repair(self, port, rejected):
        self.schema = MODIFIED_ACCESS_REPAIR
        self.skill, self.contract = sources(self.schema)
        self.rounds = len(self.history) + 1
        page = {key: dict(lines) for key, lines in self.seed_lines.items()}
        cited = []
        for site in (rejected.get("writes") or []) + (rejected.get("reads") or []):
            need(isinstance(site, list) and len(site) == 2, "invalid repair citation")
            key, n = site
            need(key in self.names and type(n) is int and n in self.lines.get(key, {}),
                 "invalid repair citation")
            cited.append((key, n))
            for j in range(n - 1, n + 2):
                if j in self.lines[key]:
                    page.setdefault(key, {})[j] = self.lines[key][j]
        token = _token_pattern(port["source_symbol"])
        matches = [
            (key, i)
            for key in sorted(self.names)
            for i in sorted(self.lines.get(key, {}))
            if token.search(self.lines[key][i])
        ]
        if cited:
            matches.sort(key=lambda item: (min((0 if item[0] == k else 1, abs(item[1] - n)) for k, n in cited), item[0], item[1]))
        for key, i in matches[:12]:
            for j in range(i - 1, i + 2):
                if j in self.lines[key]:
                    page.setdefault(key, {})[j] = self.lines[key][j]
        self.results = []
        self.context["ports"] = [port]
        self.context["rejected_port"] = rejected
        self.context.pop("earlier_lines_in_history", None)
        super().issue(page)

    def accept(self, item):
        repairing = self.schema == MODIFIED_ACCESS_REPAIR
        if isinstance(item, dict) and isinstance(item.get("reply"), dict) and item["reply"].get("status") == "REQUEST":
            need(not repairing, "repair cannot request another page")
            return super().accept(item)
        reply = self.verify(item)
        need(self.history and set(reply) == {"packet_id", "status", "ports"} and reply["status"] == "ACCESS",
             "modified access audit requires a prior lookup")
        targets = self.context["ports"]
        entries = objects(reply["ports"], "ports")
        expected = {p["line"] for p in targets}
        indexed = {}
        for entry in entries:
            line = entry.get("line")
            need(type(line) is int and line in expected and line not in indexed,
                 "missing, unknown or duplicate audited port")
            indexed[line] = entry
        need(set(indexed) == expected, "missing audited port")
        if repairing:
            targets = self.ports
            indexed = {**{p["line"]: p for p in self.history[-1]["reply"]["ports"]}, **indexed}
        checked, failed = [], []
        for port in targets:
            try:
                checked.append(self.checked_port(port, indexed[port["line"]]))
            except InaccurateCitation:
                if repairing:
                    raise
                failed.append(port)
        need(len(failed) <= 1, "multiple inaccurate ports")
        self.history.append(item)
        if failed:
            return self.repair(failed[0], indexed[failed[0]["line"]])
        self.audited = checked
        self.status = ("NEEDS_RUNTIME_EVIDENCE" if any(p["relation"] == "CANDIDATE" for p in checked)
                       else "NEEDS_BOUNDARY_EVIDENCE")

    def report(self):
        base = super().report()
        if self.status == ew.PENDING:
            return {**base, "run_records": self.run_records}
        return {
            **base,
            "schema": REPORT,
            "project": self.context["project"],
            "surface": self.context["surface"],
            "objective_id": self.context["objective_id"],
            "deployment_summary": self.context["deployment_summary"],
            "ports": self.audited,
            "run_records": self.run_records,
            "runtime_write_proved": False,
            "runtime_consumption_proved": False,
            "runtime_verified": False,
            "platform_writes": 0,
            "sbs_writes": 0,
            "run": False,
        }


def run(args):
    args.seed_project = True
    if args.command == "replay":
        walk = ew.replay(args, args.report, ModifiedAccessWalk)
        need(walk.status != ew.PENDING, "modified access audit is still pending")
    else:
        walk = ew.advance(args, ModifiedAccessWalk, "modified-access.json")
    return {
        "status": walk.status,
        "stop_reason": walk.stop,
        "rounds": len(walk.history),
        "ports": len(walk.ports),
        "relations": dict(Counter(p["relation"] for p in walk.audited)),
        "ports_with_reads": sum(bool(p["reads"]) for p in walk.audited),
        "ports_with_writes": sum(bool(p["writes"]) for p in walk.audited),
        "run_records_state": walk.run_records["state"],
        "runtime_write_proved": False,
        "runtime_consumption_proved": False,
        "runtime_verified": False,
        "platform_writes": 0,
        "sbs_writes": 0,
        "run": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("start", "next", "replay"):
        p = sub.add_parser(cmd)
        walk_options(p, required=True)
        p.add_argument("--compile-config", type=Path)
        p.add_argument("--objective", required=True)
        p.add_argument("--boundary-trace", type=Path)
        p.add_argument("--port-line", type=int, action="append", default=[])
        p.add_argument("--run-records", type=Path)
        paths = ["objectives", "matrix", "code-root", "project-context", "design",
                 "surface", "surface-reply", "surface-receipt", "report" if cmd == "replay" else "out"]
        if cmd == "next":
            paths.extend(["previous", "reply", "receipt"])
        for name in paths:
            p.add_argument("--" + name, type=Path, required=True)
    try:
        print(json.dumps(run(parser.parse_args(argv)), sort_keys=True))
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError, RecursionError, csv.Error) as exc:
        parser.exit(1, f"sils-modified-access: invalid input or evidence ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
