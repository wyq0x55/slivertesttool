"""Conservative role evidence for modified ports. No device or project I/O."""

from __future__ import annotations

import re
import struct
from decimal import Decimal
from pathlib import Path

from .evidence import IDENT, NON_CODE, digest, load, objects
from .local_procedure import MODIFY_SURFACE, blobhash
from .matrix import MATRIX
from .native_procedure import need

SCHEMA = "sils-workflow.modify-trace/1"
PROBED_SCHEMA = "sils-workflow.modified-proof/1"
DIRECTIONS = {"m", "modify", "modified"}
TYPES = {f"{prefix}{bits}": bits for prefix in ("int", "uint") for bits in (8, 16, 32)}
TYPES.update(float32=32, float64=64)


def modified(fields):
    return fields["direction"].lower() in DIRECTIONS


def options(parser):
    for key in ("matrix", "deployed-sbs", "modify-trace", "modified-access", "probe-receipt"):
        parser.add_argument("--" + key, type=Path)


def _record(rows, i):
    need(type(i) is int and 1 <= i <= len(rows), "unknown modify evidence ID")
    return rows[i - 1]


def _span(f):
    need(f["type"] in TYPES and re.fullmatch(r"0x[0-9a-fA-F]{1,16}", f.get("address", "")),
         "missing alias type or byte address")
    start = int(f["address"], 16)
    end = start + TYPES[f["type"]] // 8
    need(0 < start < end <= 2**64, "invalid storage interval")
    return start, end


def _endpoint(records, trace, spec):
    need(set(spec) == {"record", "line"} and type(spec["line"]) is int, "invalid modified endpoint")
    rec = _record(records, spec["record"])
    f = rec["fields"]
    meta = rec.get("scalar", {})
    need(rec["source"]["sha256"] == trace["registry_sha256"] and f["scope"] == "global"
         and IDENT.fullmatch(f["source_symbol"]) and meta.get("unit") and meta.get("encoding") == "IDENTITY",
         "need a pinned typed scalar, unit, encoding and canonical storage")
    start, end = _span(f)
    for other in records:
        if other is rec:
            continue
        g = other["fields"]
        need(g["native_path"] != f["native_path"] and g["source_symbol"] != f["source_symbol"],
             "ambiguous modified path or unqualified source")
        if g["module"] == f["module"]:
            a, b = _span(g)
            need(end <= a or b <= start, "overlapping alias in the exported module")
    return rec


def _directives(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp932")
    # A deliberately small positional dialect; do not run the preprocessor.
    out = {}
    for i, line in enumerate(text.splitlines(), 1):
        line = line.partition("//")[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"(\w+)\s*\(([^()]+)\)\s*;?", line)
        need(m and m[1] in {"modify", "input", "output", "task_periodic", "replace", "sub_module_connection",
                           "run_in_modify", "sub_module"}, "unsupported or incomplete deployment schedule")
        out[i] = m[1], [x.strip() for x in m[2].split(",")]
    return out


def _port(sbs, spec, rec, kinds):
    f = rec["fields"]
    name = f["source_symbol"]
    if ("sub_module", [f["module"]]) in sbs.values():
        name = Path(f["module"]).stem + "::" + name
    kind, args = sbs[spec["line"]]
    # A second deployed alias can be missing from an otherwise complete-looking
    # export. Both the registered path and the backing name must be unique.
    for line, (other, fields) in sbs.items():
        if line == spec["line"] or other not in {"modify", "input", "output"}:
            continue
        path = fields[0].strip("\"'")
        backing = fields[1].strip("\"'") if len(fields)>1 and fields[1] else path
        need(path != f["native_path"] and backing.rsplit("::", 1)[-1] != f["source_symbol"],
             "ambiguous deployed alias or storage")
    need(kind in kinds and len(args) in (2, 4) and args[0] == f["native_path"]
         and args[1] == name and args[2:] in ([], ["1", "0"]),
         "modified alias, storage, deployment direction or scaling mismatch")
    return args[1]


def _access(code, read, publish, task, consumer, effect):
    """Check literal anchors, not reachability. The independent schedule review owns alias completeness."""
    source = _record(code, read["code"])
    other = _record(code, publish["code"])
    a, b = read["line"], publish["line"]
    need(all(type(i) is int for i in (a, b)) and source["path"] == other["path"]
         and source["line_start"] <= a <= source["line_end"] and other["line_start"] <= b <= other["line_end"]
         and a < b, "missing or out-of-order consumer and publication")
    lines = {}
    for item in code:
        if item["path"] == source["path"]:
            need(item["sha256"] == source["sha256"], "mixed code revisions")
            for i, text in enumerate(item["excerpt"].split("\n"), item["line_start"]):
                need(lines.setdefault(i, text) == text, "conflicting code windows")
    start = a
    while start - 1 in lines:
        start -= 1
    need(all(i in lines for i in range(a, b+1)), "missing lines between consume and publish")
    body = NON_CODE.sub(lambda m: "\n" * m[0].count("\n"), "\n".join(lines[i] for i in range(start, b+1)))
    signature = list(re.finditer(r"\b" + re.escape(task) + r"\s*\(\s*(?:void)?\s*\)\s*\{", body))
    need(len(signature) == 1 and body.count("\n", 0, signature[0].end()) <= a - start,
         "consumer must run inside the declared task or replacement")
    # Deliberately small straight-line witness. Merely naming a storage in the
    # task (or writing an unrelated value on a later line) is not data flow.
    chunk = body.split("\n")
    local = re.fullmatch(r"\s*(?:[a-zA-Z_]\w*\s+)+([a-zA-Z_]\w*)\s*=\s*" + re.escape(consumer)
                         + r"\s*;\s*", chunk[a-start])
    assignment = re.fullmatch(r"\s*" + re.escape(effect) + r"\s*=\s*([^;{}#]+);\s*", chunk[b-start])
    routine = body[signature[0].end():].strip()
    need(local and assignment and local[1] not in (consumer, effect)
         and re.search(r"\b" + re.escape(local[1]) + r"\b", assignment[1])
         and not re.search(r"(?:^|[^!<>=])=(?!=)|\+\+|--|[a-zA-Z_]\w*\s*\(", assignment[1])
         and routine == "\n".join(chunk[a-start:b-start+1]).strip() and not any(
             x.strip() for x in chunk[a-start+1:b-start]), "missing consume/publication or possible overwrite")


def prepare(args, design, packet, *, replay=None):
    """Verify separately supplied static evidence. Only its digest enters the blind prompt."""
    matrix, path, file = (getattr(args, k, None) for k in ("matrix", "deployed_sbs", "modify_trace"))
    if not (matrix or path or file or replay):
        return None
    if not (path or file or replay) and (getattr(args, "modified_access", None) or getattr(args, "probe_receipt", None)):
        return None
    need(matrix and path and (file or replay) and packet["schema"] == MODIFY_SURFACE
         and design.get("basis") == "VERIFIED_MATRIX_PAIR",
         "modified trace needs matrix, deployed SBS, and modified registry")
    need((replay or file.stat().st_size <= 16384) and path.is_file() and not path.is_symlink()
         and path.suffix.lower() == ".sbs" and path.stat().st_size <= 1 << 20, "invalid trace or deployment file")
    m, t = load(matrix), replay or load(file)
    model = m["model"]
    need(m.get("schema") == MATRIX and m["integrity_sha256"] == packet["source_pins"]["matrix_sha256"]
         == digest({k: v for k, v in m.items() if k != "integrity_sha256"})
         and m["model_files_verified"] is True and m["changed_source_files"] == []
         and digest(m["model_files"]) == model["sha256"] and model == packet["source_pins"]["model"],
         "stale or unverified modify trace matrix")
    data = path.read_bytes()
    member = {"name": path.name, "sha256": blobhash(data)}
    need(set(t) == {"schema", "project_id", "design_packet_id", "model", "deployment", "registry_sha256",
                    "review_ref", "schedule_ref", "coverage", "stimulus", "observation", "events"}
         and t["schema"] == SCHEMA and t["model"] == model
         and t["project_id"] == packet["project_id"] == m["project_id"]
         and t["design_packet_id"] == design["packet_id"] and t["deployment"] == member
         and member in m["model_files"] and member["sha256"] != packet["structure_only"]["reference_sha256"],
         "modified deployment or design scope mismatch")
    need(t["coverage"] == "ALL_WRITES_AND_ALIASES"
         and all(isinstance(t[k], str) and 0 < len(t[k].strip()) <= 256 for k in ("review_ref", "schedule_ref")),
         "independent complete alias and event coverage is required")
    records = packet["target_exports"]
    src, dst = [_endpoint(records, t, t[k]) for k in ("stimulus", "observation")]
    a, b = src["fields"], dst["fields"]
    need(src is not dst and (modified(a) or modified(b)) and (modified(a) or a["direction"].lower() in {"input", "in"})
         and (modified(b) or b["direction"].lower() in {"output", "out"}), "incompatible modified role")
    sbs = _directives(data)
    inbound = _port(sbs, t["stimulus"], src, {"modify", "input"} if modified(a) else {"input"})
    _port(sbs, t["observation"], dst, {"modify", "output"} if modified(b) else {"output"})
    events = t["events"]
    need(isinstance(events, list) and [e["op"] for e in events] in (
        ["INJECT", "READ", "PUBLISH", "OBSERVE"], ["INJECT", "BRIDGE", "READ", "PUBLISH", "OBSERVE"]),
        "missing event, overwrite or ambiguous event order")
    inject = events[0]
    read, publish, observe = events[-3:]
    need(inject == {"op": "INJECT", "task": "runner", "storage": a["address"]}
         and observe == {"op": "OBSERVE", "task": "runner", "storage": b["address"]},
         "runner events do not use the deployed storage")
    task = read["task"]
    for event in (read, publish):
        need(set(event) == {"op", "task", "storage", "code", "line", "task_line"}
             and type(event["task_line"]) is int and event["task_line"] == read["task_line"]
             and event["task"] == task and IDENT.fullmatch(task), "missing exact task order")
    kind, task_args = sbs[read["task_line"]]
    need(kind == "task_periodic" and task_args[0] == task and 2 <= len(task_args) <= 5
         and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", task_args[1]) and Decimal(task_args[1]) > 0
         and all(re.fullmatch(r"(?:" + name + r"=)?[0-9]+", arg) for name, arg in
                 zip(("priority", "coreNumber", "delay"), task_args[2:]))
         and sum(k == kind and v[0] == task for k, v in sbs.values()) == 1, "missing periodic task")
    links = [v for k, v in sbs.values() if k == "sub_module_connection"]
    modules = [v for k, v in sbs.values() if k == "sub_module"]
    need(not modules or modules == [[a["module"]]] and a["module"] != b["module"],
         "only one explicitly loaded producer submodule is supported")
    consumer = a
    if len(events) == 5:
        bridge = events[1]
        need(set(bridge) == {"op", "task", "storage", "record", "line", "connection_line"}
             and type(bridge["connection_line"]) is int and bridge["task"] == task, "invalid bridge schedule")
        spec = {k: bridge[k] for k in ("record", "line")}
        target = _endpoint(records, t, spec)
        consumer = target["fields"]
        name = _port(sbs, spec, target, {"modify", "input"})
        need(modules and target is not dst and links == [[name, inbound, task]]
             and sbs[bridge["connection_line"]] == ("sub_module_connection", links[0])
             and (modified(consumer) or consumer["direction"].lower() in {"input", "in"})
             and consumer["type"] == a["type"] and target["scalar"] == src["scalar"]
             and bridge["storage"] == consumer["address"], "unverified destination-before-task bridge")
    else:
        need(not links, "bridge requires an ordered connection event")
    need(consumer["module"] == b["module"] and read["storage"] == consumer["address"]
         and publish["storage"] == b["address"], "read or publish storage mismatch")
    members = {f["name"] for f in m["model_files"] if Path(f["name"]).suffix.lower() in {".dll", ".sil", ".so"}}
    need({a["module"], b["module"]} <= members, "modified storage belongs to a different model member")
    replacements = [v for k, v in sbs.values() if k == "replace"]
    if replacements:
        need(len(replacements) == 1 and len(replacements[0]) == 2 and replacements[0][0] == task
             and IDENT.fullmatch(replacements[0][1]) and replacements[0][1] != task, "ambiguous task replacement")
        task = replacements[0][1]
    _access(packet["code"], read, publish, task, consumer["source_symbol"], b["source_symbol"])
    row, = [r for r in m["rows"] if r["objective_id"] == design["objective_id"]]
    need(row["objective_sha256"] == design["objective_sha256"] and all(
         r in row["signal_refs"] for r in packet["current_role_evidence"]), "foreign objective or role evidence")
    current = (row["testability"] == design["testability"] == "TESTABLE" and row["review_state"] == "TEXT_CHECKED"
               and not row["reason_codes"] and bool(design.get("bench_observation")))
    if replay:
        need(current and packet.get("modify_current_scope") is True, "modified role requires a reviewed current bench")
    elif current:
        packet["modify_current_scope"] = True
    return t


def _fits(value, typ):
    if value is None or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value):
        return False
    n, bits = Decimal(value), TYPES[typ]
    if typ.startswith("float"):
        fmt = "f" if bits == 32 else "d"
        try:
            return Decimal(struct.unpack(fmt, struct.pack(fmt, float(n)))[0]) == n
        except OverflowError:
            return False
    low = 0 if typ.startswith("u") else -(2 ** (bits-1))
    return n == n.to_integral_value() and low <= n < low + 2**bits


def adjudicate(p, trace, semantic, bindings):
    """Join after blind generation. A checked static path is never itself a live capability."""
    from .native_surface import token_present
    audit = bindings["modify_path"] = {"sha256": digest(trace), "state": "TRACE_NOT_MATCHED"}
    bindings["capability"] = "NOT_ALL_ROLES_PROVED"
    reqs = {x["role"]: x for x in bindings["requirements"]}
    if (len(semantic["inputs"]) != 1 or len(semantic["observations"]) != 1
            or semantic["scope"] == "UNRESOLVED" or semantic["guard_clauses"]):
        return
    inp, out = semantic["inputs"][0], semantic["observations"][0]
    if inp["level"] != "EXTERNAL_BOUNDARY" or inp.get("transition") or inp["bypasses_requested_scope"]:
        return
    live = []
    for role, operand, event, value, kind in (
            ("stimulus", inp, trace["events"][-3], inp, "runtime_write"),
            ("observation", out, trace["events"][-2], out["predicate"], "runtime_read")):
        req = reqs[role]
        rec = req["export"]
        claim = p["claims"][operand["claim"]-1]
        if (not rec or rec["id"] != trace[role]["record"] or event["code"] not in req["code_refs"]
                or req["state"] not in {"MODIFY_VISIBLE_ONLY", "TARGET_EXPORT_FOUND_NEEDS_FORM_OR_RUNTIME",
                                       "CURRENT_ROLE_PROVED"}):
            return
        boundary = rec["boundary"]
        if (operand["point"] != rec.get("design_name") or not operand["point"]
                or not token_present(operand["point"], claim["quote"]) or rec["scalar"]["unit"] != value.get("unit")
                or not _fits(value.get("value"), rec["fields"]["type"])
                or boundary.get("boundary_level") not in ("EXTERNAL", "EXTERNAL_BOUNDARY")
                or not boundary.get("boundary_kind") or role == "stimulus" and boundary["boundary_kind"] != inp["kind"]):
            return
        live.append([x for x in p["current_role_evidence"]
                     if x.get("role") == role and x.get("evidence_kind") == kind and x.get("availability") == "SUPPORTED"
                     and x.get("path") == rec["fields"]["native_path"] and x.get("evidence_ref")
                     and x.get("claim_evidence_ref") and all(x.get(k) == claim[k] for k in ("field", "ref", "quote"))])
    ready = p.get("modify_current_scope") is True and all(len(v) == 1 for v in live)
    audit["state"] = "CURRENT_ROLE_PROVED" if ready else "MODIFY_STATIC_PATH"
    for role, evidence in zip(("stimulus", "observation"), live):
        reqs[role].update(state=audit["state"], runtime_paths=[evidence[0]["path"]] if ready else [],
                          runtime_evidence_refs=[evidence[0]["evidence_ref"]] if ready else [])
    bindings["capability"] = "ALL_LISTED_ROLES_PROVED" if ready else "NOT_ALL_ROLES_PROVED"


def prepare_probed(args, design, packet, *, replay=None):
    """Verify modified-access audit + sealed live Silver probe proof."""
    from .silver_probe import MODIFIED_ACCESS_REPORT, verify_probe_receipt

    matrix = getattr(args, "matrix", None)
    access_path = getattr(args, "modified_access", None)
    probe_path = getattr(args, "probe_receipt", None)
    if not (access_path or probe_path or replay):
        return None
    need(not getattr(args, "modify_trace", None), "supply either modify-trace or modified-access with probe-receipt")
    need(matrix and ((access_path and probe_path) or replay)
         and packet["schema"] == MODIFY_SURFACE and design.get("basis") == "VERIFIED_MATRIX_PAIR",
         "probed modified proof needs matrix, modified-access and probe-receipt")

    m = load(matrix)
    model = m["model"]
    need(m.get("schema") == MATRIX
         and m["integrity_sha256"] == packet["source_pins"]["matrix_sha256"]
         == digest({k: v for k, v in m.items() if k != "integrity_sha256"})
         and m["model_files_verified"] is True and m["changed_source_files"] == []
         and digest(m["model_files"]) == model["sha256"] and model == packet["source_pins"]["model"],
         "stale or unverified matrix for modified probe proof")

    if replay is not None:
        need(isinstance(replay, dict) and replay.get("schema") == PROBED_SCHEMA
             and set(replay) == {"schema", "project_id", "design_packet_id", "matrix_sha256", "model",
                                 "registry_sha256", "access_sha256", "probe_sha256", "probe_mode",
                                 "access_ports", "probe_write_ports", "probe_read_ports"},
             "invalid modified probe proof replay")
        need(replay["project_id"] == packet["project_id"] == m["project_id"]
             and replay["design_packet_id"] == design["packet_id"]
             and replay["matrix_sha256"] == m["integrity_sha256"]
             and replay["model"] == model
             and replay["probe_mode"] in {"real_silver", "mock"},
             "modified probe proof scope mismatch")
        if access_path is not None:
            need(digest(load(access_path)) == replay["access_sha256"], "modified-access changed since surface check")
        if probe_path is not None:
            probe = verify_probe_receipt(probe_path, m, replay["registry_sha256"], allow_capability_upgrade=True)
            need(probe["sha256"] == replay["probe_sha256"], "probe-receipt changed since surface check")
        bundle = replay
    else:
        access = load(access_path)
        need(access.get("schema") == MODIFIED_ACCESS_REPORT
             and access.get("status") in {"NEEDS_RUNTIME_EVIDENCE", "NEEDS_BOUNDARY_EVIDENCE"}
             and access.get("chain_sha256") == digest(access.get("history")),
             "invalid modified-access report")
        proj = access.get("project") or {}
        need(proj.get("project_id") == packet["project_id"] == m["project_id"]
             and access.get("objective_id") == design["objective_id"]
             and proj.get("model") == model,
             "modified-access project or model mismatch")
        reg_sha = proj.get("registry_sha256")
        probe = verify_probe_receipt(probe_path, m, reg_sha, allow_capability_upgrade=True)
        need(proj.get("matrix_sha256") in {m["integrity_sha256"], probe["matrix_sha256"]},
             "modified-access matrix differs from probe and current matrix")
        if probe["matrix_sha256"] != m["integrity_sha256"]:
            row_check, = [r for r in m["rows"] if r["objective_id"] == design["objective_id"]]
            prefix = f"silver-probe:{probe['sha256'][:16]}#"
            need(any(s.get("evidence_ref", "").startswith(prefix) for s in row_check["signal_refs"]),
                 "rebuilt matrix does not cite this probe receipt")
        need(all(row["source"]["sha256"] == reg_sha for row in packet["target_exports"]),
             "surface and modified probe use different registries")
        bundle = {
            "schema": PROBED_SCHEMA,
            "project_id": m["project_id"],
            "design_packet_id": design["packet_id"],
            "matrix_sha256": m["integrity_sha256"],
            "model": model,
            "registry_sha256": reg_sha,
            "access_sha256": digest(access),
            "probe_sha256": probe["sha256"],
            "probe_mode": probe["mode"],
            "access_ports": objects(access.get("ports"), "access ports"),
            "probe_write_ports": probe["write_ports"],
            "probe_read_ports": probe["read_ports"],
        }

    need(all(row["source"]["sha256"] == bundle["registry_sha256"] for row in packet["target_exports"]),
         "target exports registry differs from modified probe proof")
    row, = [r for r in m["rows"] if r["objective_id"] == design["objective_id"]]
    need(row["objective_sha256"] == design["objective_sha256"]
         and all(r in row["signal_refs"] for r in packet["current_role_evidence"]),
         "foreign objective or role evidence")
    current = (row["testability"] == design["testability"] == "TESTABLE"
               and row["review_state"] == "TEXT_CHECKED"
               and not row["reason_codes"]
               and bool(design.get("bench_observation")))
    if replay is not None:
        need(current and packet.get("modify_current_scope") is True,
             "modified role requires a reviewed current bench")
    elif current:
        packet["modify_current_scope"] = True
    return bundle


def adjudicate_probed(p, bundle, semantic, bindings):
    """Adjudicate modified registrations using static access audit + live Silver probe + current role evidence."""
    audit = bindings["modify_path"] = {
        "sha256": digest(bundle),
        "mode": "MODIFIED_ACCESS_AND_PROBE",
        "probe_mode": bundle["probe_mode"],
        "state": "TRACE_NOT_MATCHED",
    }
    by_access = {
        (x["source_symbol"], x["native_path"], x["line"]): x
        for x in bundle["access_ports"]
    }
    by_write = {x["native_path"]: x for x in bundle["probe_write_ports"]}
    by_read = {x["native_path"]: x for x in bundle["probe_read_ports"]}
    expected_ref_prefix = f"silver-probe:{bundle['probe_sha256'][:16]}#"

    probed_modified = 0
    static_probe_ok = 0
    proved_modified = 0

    for req in bindings["requirements"]:
        rec = req.get("export")
        if not rec or not modified(rec["fields"]):
            continue
        probed_modified += 1
        if req["state"] not in {"MODIFY_VISIBLE_ONLY", "TARGET_EXPORT_FOUND_NEEDS_FORM_OR_RUNTIME", "CURRENT_ROLE_PROVED"}:
            continue
        role = req["role"]
        operand = semantic["inputs" if role == "stimulus" else "observations"][req["index"] - 1]
        claim = p["claims"][operand["claim"] - 1]
        fields = rec["fields"]
        path = fields["native_path"]
        key = (fields["source_symbol"], path, rec["source"]["line"])

        if role == "stimulus":
            acc = by_access.get(key)
            wp = by_write.get(path)
            if not (acc and acc.get("relation") == "CANDIDATE" and acc.get("source_read_cited") is True):
                continue
            if not (wp and wp.get("write_effective") is True and wp.get("overwritten_by_dut") is False):
                continue
            kind = "runtime_write"
        else:
            rp = by_read.get(path)
            if not (rp and rp.get("read_effective") is True):
                continue
            kind = "runtime_read"

        static_probe_ok += 1
        expected_ref = expected_ref_prefix + path
        live = [
            x for x in p["current_role_evidence"]
            if x.get("role") == role
            and x.get("evidence_kind") == kind
            and x.get("availability") == "SUPPORTED"
            and x.get("path") == path
            and x.get("evidence_ref") == expected_ref
            and x.get("claim_evidence_ref")
            and all(x.get(k) == claim[k] for k in ("field", "ref", "quote"))
        ]
        if p.get("modify_current_scope") is True and len(live) == 1:
            proved_modified += 1
            req.update(
                state="CURRENT_ROLE_PROVED",
                runtime_paths=[path],
                runtime_evidence_refs=[live[0]["evidence_ref"]],
            )
        else:
            req.update(state="MODIFY_VISIBLE_ONLY", runtime_paths=[], runtime_evidence_refs=[])

    if probed_modified > 0 and proved_modified == probed_modified:
        audit["state"] = "CURRENT_ROLE_PROVED"
    elif probed_modified > 0 and static_probe_ok == probed_modified:
        audit["state"] = "MODIFY_PROBED_NEEDS_CURRENT_BENCH"
    else:
        audit["state"] = "TRACE_NOT_MATCHED"

    reqs = bindings["requirements"]
    bindings["capability"] = (
        "ALL_LISTED_ROLES_PROVED"
        if reqs and all(v["state"] == "CURRENT_ROLE_PROVED" for v in reqs)
        else "NOT_ALL_ROLES_PROVED"
    )
