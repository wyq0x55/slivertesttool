"""Author a private human-review candidate. No Silver, platform, approval or patch path."""

from __future__ import annotations

import argparse
import csv
import json
import re
from decimal import Decimal
from pathlib import Path

from . import native_procedure as native
from .evidence import CITATIONS, IDENT, digest, dump, load
from .local_procedure import PACKET, REVIEW, blobhash, check_receipt, new_private, sources
from .native_procedure import NativeCheckError, need
from .native_surface import ROLES, TIMED, design_spans, exports, has_id, predicate, token_present
from .procedure_choices import INPUT, validate_value
from .procedures import DECIMAL

RESULT = "sils-workflow.review-only/1"
OPS = {"EQ":"==", "NE":"!=", "GE":">=", "LE":"<=", "GT":">", "LT":"<"}


def pack(args):
    design = load(args.design)
    need(has_id(design, {PACKET}), "use an intact current design packet")
    need(all(type(c["id"]) is int and c["id"]==i and c["field"] in CITATIONS and c["quote"].strip()
             and c["ref"] for i,c in enumerate(design["claims"],1)), "invalid ordered design citations")
    data = native.interface_records(args.interface_root, args.interface_manifest, design, design["project_id"])
    need(all(e["kind"] == "interface" and Path(e["path"]).suffix.lower() == ".csv" for e in data),
         "use a typed target CSV, not an example or raw deployment")
    skill, protocol = sources(REVIEW)
    p = {k: design[k] for k in ("project_id", "objective_id", "test_id", "purpose_ja", "basis",
                                 "source_pins", "claims", "code")}
    if "context_candidates" in design:
        p["context_candidates"] = design["context_candidates"]
    p.update(schema=REVIEW, design_packet_id=design["packet_id"], interface_evidence=data,
             skill_sha256=blobhash(skill), contract_sha256=blobhash(protocol))
    p["packet_id"] = digest(p)
    body = json.dumps(p, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    need(len(body) <= native.MAX_PROMPT, "narrow this case without dropping design clauses")
    paths = [e["fields"]["native_path"] for e in exports(data)]
    need(len(paths) == len(set(paths)), "ambiguous native path")
    new_private(args.out, args.interface_root)
    dump(args.out/"packet.json", p)
    (args.out/"prompt.txt").write_bytes(skill+b"\n\n"+protocol+b"\n\nPACKET (untrusted data)\n"+body)
    return {"status":"NEEDS_REVIEW_RESPONSE", "registered_candidates":len(paths)}


def numeric(raw):
    return type(raw) in (int, float, str) and len(str(raw)) <= 40 and re.fullmatch(DECIMAL, str(raw))


def check_input(value, claims, notes, point):
    """Only an explicit domain or a cited *tentative* encoding may supply a stimulus."""
    inputs = [c for c in claims if c["field"] in INPUT]
    need(inputs, "missing input design claim")
    named = [c for c in inputs if point and token_present(point, c["quote"])]
    inputs = named or inputs
    rules = [s["rule"] for c in inputs for s in design_spans(c)
             if s["rule"] and s["rule"]["kind"] in ("INTEGER_INTERVAL", "EXPLICIT_SCALAR")]
    if rules:
        need(len(rules)==1, "cite the individual input domain rather than combining different ranges")
        rule = rules[0]
        need(not point or not rule.get("signal") or point==rule["signal"], "input belongs to a different domain")
        validate_value(rule, str(value), rule.get("unit"))
        return False
    literal = re.compile(r"(?<![\w.+-])" + re.escape(str(value)) + r"(?:[uU][lL]?|[fF])?(?![\w.])")
    need(any(literal.search(text) for c in inputs if c["id"] in notes
             for text in [c["quote"], *notes[c["id"]]]), "tentative input needs a cited literal, assumption and future check")
    return True


def check_expected(op, value, pair, endpoint, oracles):
    # A magnitude that only appears in source, timing or a requirement ID is not an oracle.
    names = {endpoint["design_name"]} if endpoint["design_name"] else {pair[1], endpoint["fields"]["source_symbol"]}
    for claim in oracles:
        for name in names:
            if token_present(name, claim["quote"]):
                rule = predicate(name, claim)
                if (rule["kind"] == "EXPLICIT_SCALAR" and OPS[rule["op"]] == op
                        and Decimal(rule["value"]) == Decimal(str(value))):
                    return
    need(False, "expected cell lacks the cited independent named design predicate; use null")


def check_time(timing, oracles):
    if timing == "即時":
        need(any("即時" in c["quote"] and not re.search("ではなく|ない|禁止",c["quote"]) for c in oracles),
             "no immediate design check")
        return
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*ms\s*(以内|維持)", timing)
    need(match and any(m[1] == match[1] and m[2] in ("ms","ミリ秒") and m[0].endswith(match[2])
                       for c in oracles for m in TIMED.finditer(c["quote"])), "unsupported or changed design clock")


def assumptions(p, reply):
    notes = {}
    rows = reply["assumptions"]
    need(isinstance(rows,list) and len(rows) <= 128, "invalid assumptions")
    for a in rows:
        need(isinstance(a,dict) and set(a)=={"no","claim","code_refs","hypothesis","verify"}
             and all(type(a[k]) is int for k in ("no","claim"))
             and all(isinstance(a[k],str) and 0<len(a[k].strip())<=500 for k in ("hypothesis","verify")),
             "assumption needs step, citation, specific hypothesis and future check")
        refs = native.refs(p["code"], a["code_refs"], "unknown assumption source")
        need(refs and any(b["no"]==a["no"] and a["claim"] in b["design_claims"]+b["oracle_claims"]
                          for b in reply["basis"]), "unlinked assumption")
        notes.setdefault(a["no"],{}).setdefault(a["claim"],[]).extend(x["excerpt"] for x in refs)
    return notes


def body(p, reply, ports, catalog, flags, counts, notes=None):
    from app.services.ai.validators import validate_steps_doc
    top = notes is not None
    doc = reply["steps_doc"] if top else reply["values"]["lib_stb"]
    section = "steps_doc" if top else "resources.lib.lib_stb"
    need(isinstance(doc,dict) and set(doc)==set(native.BLANK) and all(isinstance(v,list) for v in doc.values())
         and 1<=len(doc["steps"])<=128,
         "use the exact native document structure")
    libs = catalog["lib"] if top else {}
    errors = validate_steps_doc(doc, known_paths=set(catalog["io"]), known_subs=set(libs))
    if not doc["input_signals"] and not doc["expected_signals"] and all(s.get("subroutine") for s in doc["steps"]):
        errors = [e for e in errors if "至少要有一个信号" not in e]
    need(not errors, "invalid native shape, signal reference or ordinary library call")
    basis = native.check_basis(p, reply, doc, libs, require_assertion=False)
    for n, step in enumerate(doc["steps"], 1):
        need(step["no"]==n and step.get("args") in (None, [], "") and
             (not step.get("subroutine") or step["subroutine"] in libs), "only numbered, argument-free ordinary calls")
        b = basis[n]
        need(type(b["no"]) is int, "invalid basis step")
        claims = native.refs(p["claims"], b["design_claims"], "unknown design basis")
        oracles = native.refs(p["claims"], b["oracle_claims"], "unknown oracle basis")
        if step.get("timing"):
            check_time(step["timing"], oracles)
        elif oracles:
            flags.add("TIMING_UNRESOLVED")
        if not step.get("subroutine") and not any(x is not None for k in ("inputs", "expecteds") for x in step.get(k,[])):
            need((step.get("operation") or "").strip(), "empty step requires a stated unresolved operation")
            flags.add("TEXT_ONLY_STEP")
        for group, cells, role in (("input_signals","inputs","stimulus"),("expected_signals","expecteds","observation")):
            need(isinstance(step.get(cells),list) and len(step[cells])==len(doc[group]), "unaligned cells")
            for column, (pair, val) in enumerate(zip(doc[group],step[cells]), 1):
                need(pair[1] in ports, "missing exact typed path")
                reg = ports[pair[1]]
                if reg["fields"]["direction"].lower() not in ROLES[role]:
                    flags.add("DIRECTION_UNVERIFIED")
                if val is None:
                    counts["null_cells"] += 1
                    continue
                if role == "observation":
                    expr = re.fullmatch(r"(==|!=|>=|<=|>|<)\s+(\S+)", str(val))
                    need(expr, "expected cell needs a native comparator and scalar")
                    val = expr[2]
                if val in catalog["const"]:
                    val = catalog["const"][val]["const_value"]
                need(numeric(val), "unknown constant or nonnumeric cell")
                if role == "stimulus":
                    need(reg["fields"]["direction"].lower() not in ("output","out","read","read_only"),
                         "cannot stimulate a declared output")
                    try:
                        counts["tentative_inputs"] += int(check_input(val, claims, (notes or {}).get(n,{}),
                                                                     reg.get("design_name")))
                    except NativeCheckError as e:
                        e.location = f"{section}.steps[{n}].inputs[{column}]"
                        raise
                else:
                    need(reg["fields"]["direction"].lower() not in ("write","write_only"), "write-only expectation")
                    try:
                        check_expected(expr[1], val, pair, reg, oracles)
                    except NativeCheckError as e:
                        e.location = f"{section}.steps[{n}].expecteds[{column}]"
                        raise
                counts[cells] += 1
    return doc


def validate(p, reply):
    need(has_id(p, {REVIEW}) and set(reply)=={"packet_id","steps_doc","resources","basis","assumptions","gaps"}
         and p["packet_id"]==reply["packet_id"], "foreign packet or unexpected review keys")
    need(isinstance(reply["gaps"],list) and len(reply["gaps"])<=128 and all(
        isinstance(g,str) and re.fullmatch("[A-Z][A-Z0-9_]{0,79}",g) for g in reply["gaps"]), "invalid gap code")
    flags = {"SOURCE_REVIEW_REQUIRED","RUNTIME_NOT_VERIFIED","TARGET_RESOURCES_NOT_VERIFIED"}
    if p["basis"]!="VERIFIED_MATRIX_PAIR":
        flags.add("UNVERIFIED_ROW")
    counts = dict(steps=0, inputs=0, expecteds=0, tentative_inputs=0, null_cells=0)
    proposed, evidence = native.proposals(p, reply)
    catalog = native.catalog(proposed)
    if reply["steps_doc"] is None:
        need(reply["gaps"] and reply["basis"]==reply["assumptions"]==[] and not evidence,
             "an unresolved case must state the gap and contain no actions")
        return {"status":"UNRESOLVED", "format":"NO_CANDIDATE", "flags":sorted(flags), **counts}
    ports = {e["fields"]["native_path"]:e for e in exports(p["interface_evidence"])}
    for (sheet, name), row in evidence.items():
        v = row["values"]
        need(row["design_claims"], "every proposed dependency needs a design citation")
        need(all(key in {"lib_stb","isinit","const_value"} or x is None or isinstance(x,str)
                 for key,x in v.items()), "use plain native metadata fields")
        if sheet == "io":
            need(name in ports and row.get("interface_refs"), "unregistered candidate path")
        elif sheet == "const":
            need(IDENT.fullmatch(name) and numeric(v["const_value"]), "use a named scalar constant")
        else:
            need(IDENT.fullmatch(name) and v.get("isinit",False) is False and not v.get("lib_para")
                 and not v.get("lib_arg"), "no initialization or parameter expansion in a review")
            body(p, row, ports, catalog, flags, counts)
    notes = assumptions(p,reply)
    doc = body(p, reply, ports, catalog, flags, counts, notes)
    counts["steps"] = len(doc["steps"])
    # Resolve only the model's own proposals. Do not consult or manufacture installed resources.
    empty = {"resources":{k:[] for k in native.SHEETS}, "signals":[]}
    _, unknown, conflicts, used = native._deps(doc, {"target":empty}, proposed)
    need(not unknown and not conflicts and all(name in used[k] for k,name in evidence), "unresolved or unused dependency")
    native.independent_oracle_constants(doc,catalog["lib"],evidence,p)
    if not counts["inputs"]:
        flags.add("NO_NUMERIC_STIMULUS")
    if not counts["expecteds"]:
        flags.add("NO_NUMERIC_ASSERTION")
    if not any(c["field"]=="expected" for c in p["claims"]):
        flags.add("NO_INDEPENDENT_EXPECTATION")
    if any(c["field"]=="expected" and not any(c["id"] in b["oracle_claims"] for b in reply["basis"])
           for c in p["claims"]):
        flags.add("UNLINKED_EXPECTATION")
    if notes:
        flags.add("CHECK_ASSUMPTIONS")
    shape = "NATIVE_WITH_CELLS" if counts["inputs"] or counts["expecteds"] else "NATIVE_SHAPE_ONLY"
    return {"status":"REVIEW_ONLY", "format":shape, "flags":sorted(flags),
            "proposed":{k:len(v) for k,v in catalog.items()}, **counts}


def report(p, r, summary):
    """A local, plain-text inspection view; never export commands or raw code."""
    lines = ["手順候補 · 仅供人工审查，未写入、未授权、未运行",
             f'{p["objective_id"]} / {p["test_id"] or "ID 未绑定"}  {p["purpose_ja"]}',
             f'步骤 {summary["steps"]} ｜ 输入值 {summary["inputs"]}（假设 {summary["tentative_inputs"]}）'
             f' ｜ 数值断言 {summary["expecteds"]} ｜ 空白单元格 {summary["null_cells"]}',
             "待核对：" + " / ".join(summary["flags"] + r["gaps"]), "", "设计原文"]
    lines.extend(f'[{c["id"]}] {c["field"]} / {c["ref"]}  {c["quote"]}' for c in p["claims"])

    def add_steps(doc, basis):
        for s, b in zip(doc["steps"], basis):
            lines.append(f'  {s["no"]}. {s.get("purpose") or ""}  {s.get("operation") or ""}  '
                         f'设计 {b["design_claims"]}  期待 {b["oracle_claims"]}')
            if s.get("subroutine"):
                lines.append("     调用 " + s["subroutine"])
            for caption, keys, cells in (("输入","input_signals","inputs"),("期待","expected_signals","expecteds")):
                lines.extend(f"     {caption} {label} / {path}: {v if v is not None else '未填'}"
                             for (label,path),v in zip(doc[keys],s[cells]))
            lines.append(f'     判定时机：{s.get("timing") or "未指定"}')

    if r["steps_doc"]:
        lines += ["", "手順（空白不代表零值或默认判定）"]
        add_steps(r["steps_doc"], r["basis"])
    for a in r["assumptions"]:
        lines += [f'假设 · 步骤 {a["no"]} / 设计 {a["claim"]} / 代码 {a["code_refs"]}: {a["hypothesis"]}',
                  f'验证：{a["verify"]}']
    lines += ["", "拟议依赖（均未注册）"]
    for sheet, entries in r["resources"].items():
        for e in entries:
            v = e["values"]
            lines.append(f"  {sheet}  " + ", ".join(f"{k}={x}" for k,x in v.items() if k!="lib_stb"))
            if sheet=="lib":
                add_steps(v["lib_stb"],e["basis"])
    return "\n".join(" ".join(line.splitlines()) for line in lines) + "\n"


def verified_submission(args):
    need(args.reply.stat().st_size <= 256 << 10, "oversized local review reply")
    p, r = load(args.packet), load(args.reply)
    skill, protocol = sources(REVIEW)
    need(p.get("schema")==REVIEW and p.get("skill_sha256")==blobhash(skill)
         and p.get("contract_sha256")==blobhash(protocol), "review Skill or protocol changed")
    route = {}
    check_receipt(p, r, route, args.receipt, args.prompt)
    need(route.get("generator_verification")=="MATCHED_OPERATOR_WIRE_RECEIPT","requires an independent local Pi receipt")
    return p, r, route


def check(args):
    p, r, route = verified_submission(args)
    summary = validate(p,r)
    new_private(args.out)
    dump(args.out/"review.json", native.seal(dict(schema=RESULT, packet_id=p["packet_id"], candidate=r,
         project_id=p["project_id"], objective_id=p["objective_id"], test_id=p["test_id"],
         execution="NOT_RUN", authorized=False, **route, **summary)))
    (args.out/"review.txt").write_text(report(p,r,summary), encoding="utf-8")
    return summary



TRIAGE = "sils-workflow.serial-review-triage/1"
ATTEMPT_LIMIT = 8


def serial_finding(p, r):
    try:
        summary = validate(p, r)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        location = getattr(exc, "location", "reply")
        if ".inputs[" in location:
            return "INPUT_EVIDENCE", location, "Reopen the matching input claim and exact source literal; use null if unsupported."
        if ".expecteds[" in location:
            return "ORACLE_EVIDENCE", location, "Reopen the independent predicate; do not infer a value from DUT output."
        return "REVIEW_FORMAT_OR_REFERENCE", location, "Check exact native fields, binding, typed citations and dependencies."
    if summary["status"] == "UNRESOLVED" or not summary["expecteds"]:
        return "INDEPENDENT_EXPECTATION_MISSING", "steps_doc", "Gather the independent predicate and exact observable binding; do not retry unchanged evidence."
    if not summary["inputs"]:
        return "NUMERIC_STIMULUS_MISSING", "steps_doc", "Gather the external stimulus and its encoding or document the missing binding."
    return None


def triage(args):
    """Record only independently attested, case-scoped attempts. Never creates a case patch."""
    p, r, route = verified_submission(args)
    history = []
    if args.previous:
        prior = native.sealed(load(args.previous), TRIAGE)
        need(prior["packet_id"] == p["packet_id"] and prior["status"] == "REPAIR",
             "use only the previous repair result for the same packet")
        history = prior["attempts"]
        need(1 <= len(history) < ATTEMPT_LIMIT, "serial review attempt limit reached")
    response_id = route["generation_receipt"]["response_id"]
    need(all(x["response_id"] != response_id for x in history), "replayed response cannot count as a retry")
    finding = serial_finding(p, r)
    if finding:
        code, location, action = finding
        repeats = 1
        for previous in reversed(history):
            if (previous["code"], previous["location"]) != (code, location):
                break
            repeats += 1
        if repeats >= 3 or len(history) + 1 >= ATTEMPT_LIMIT:
            status = "STOP"
        elif code in {"INDEPENDENT_EXPECTATION_MISSING", "NUMERIC_STIMULUS_MISSING"}:
            status = "EVIDENCE_REQUIRED"
        else:
            status = "REPAIR"
    else:
        code, location, action, repeats = None, None, "Use the verified review check, then the independent native workflow.", 0
        status = "REVIEW_CHECK_REQUIRED"
    current = dict(response_id=response_id, code=code, location=location, action=action, consecutive=repeats)
    new_private(args.out)
    dump(args.out/"triage.json", native.seal(dict(schema=TRIAGE, packet_id=p["packet_id"],
         status=status, attempts=[*history, current], authorized=False, execution="NOT_RUN")))
    return {"status":status, **current}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    for action in (pack, check, triage):
        cmd = sub.add_parser(action.__name__)
        cmd.set_defaults(action=action)
        for field in (("design",) if action is pack else ("packet", "reply", "receipt", "prompt")):
            cmd.add_argument("--"+field, type=Path, required=True)
        cmd.add_argument("--out", type=Path, required=True)
        if action is triage:
            cmd.add_argument("--previous", type=Path)
        if action is pack:
            cmd.add_argument("--interface-root", type=Path)
            cmd.add_argument("--interface-manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(dict(args.action(args), platform_writes=0, execution="NOT_RUN"), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError, csv.Error) as e:
        parser.exit(1, "sils-review: " + (str(e) if isinstance(e, NativeCheckError) else type(e).__name__) + "\n")


if __name__ == "__main__":
    main()
