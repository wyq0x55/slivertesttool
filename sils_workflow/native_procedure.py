"""Read native Silver CLI context; prepare and verify version-pinned native steps. Never writes to a server."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from .evidence import digest, dump, load, unique_pairs
from .local_procedure import LEGACY, PACKET as DESIGN, check_receipt, new_private, sources
from .procedures import literal

SNAP = "sils-workflow.native-capture/1"
NATIVE = "sils-workflow.native-packet/1"
READY = "sils-workflow.native-check/1"
SHEETS = ("const", "io", "lib")
BLANK = {"input_signals": [], "expected_signals": [], "steps": []}
MAX_PROMPT = 180_000
PATH_HEADERS = ("native_path", "silver_path", "runtime_path", "io_path", "external_name", "variable_path", "path")


class NativeCheckError(ValueError):
    """Static, non-confidential validation label safe for a shared console."""


def need(condition, message):
    if not condition:
        raise NativeCheckError(message)


def seal(x):
    return {**x, "sha256": digest(x)}


def sealed(x, schema):
    need(x.get("schema") == schema and x.get("sha256") == digest({k: v for k, v in x.items() if k != "sha256"}),
         "foreign or changed capture")
    return x


def entry(raw):
    if raw is None or raw == "":
        return dict(BLANK)
    obj = json.loads(raw, object_pairs_hook=unique_pairs) if isinstance(raw, str) else raw
    need(isinstance(obj, dict) and all(isinstance(obj.get(k), list) for k in BLANK), "invalid native steps document")
    return obj


def loopback(url):
    u = urlsplit(url)
    need(u.scheme in ("http","https") and u.hostname in ("localhost","127.0.0.1","::1") and not u.username and
         not u.password and not u.query and not u.fragment and u.path in ("","/"), "use the specified loopback Silver URL")
    return url.rstrip("/")


def get_cli(url, *cmd):
    proc = subprocess.run([sys.executable,"-B","-X","utf8","-m","silver_cli",*map(str,cmd),"--url",url],
                          cwd=Path(__file__).resolve().parents[1],capture_output=True,timeout=120)
    # Never echo server error details, row contents, process stdout, or authentication.
    need(proc.returncode == 0, "a read-only Silver CLI call failed; inspect its status privately")
    data = json.loads(proc.stdout.decode("utf-8-sig"), object_pairs_hook=unique_pairs)
    need(data.get("success") is True, "unsuccessful read-only Silver CLI response")
    return data["data"]


def project_capture(url, pid, iids, read=get_cli):
    info = read(url,"call","projects.get_project","--param",f"project_id={pid}")
    p = info.get("project",info)
    need(p.get("id") == pid, "read wrong project")
    ctx = read(url,"project","context",pid)
    for sheet in SHEETS:
        need(isinstance(ctx.get(sheet,{}).get("rows"),list) and len(ctx[sheet]["rows"]) == ctx[sheet].get("returned"),
             "incomplete resource capture")
    signals = read(url,"call","ai.list_signals","--query",f"project_id={pid}")
    need(isinstance(signals,list), "invalid target or reference signal dictionary")
    items = []
    for iid in iids:
        it = read(url,"item","show",pid,iid)["item"]
        doc = read(url,"steps","show",pid,iid)
        need(it.get("id") == iid and it.get("sheet") == "test" and type(it.get("version")) is int and it.get("uuid")
             and entry(it.get("steps")) == doc, "row not a matching test item or changed during capture")
        items.append(it)
    return {"project_id":pid,"code":p.get("code"),"items":items,"resources":{k:ctx[k]["rows"] for k in SHEETS},
            "signals":signals}


def capture(args):
    url = loopback(args.url)
    need(args.reference_project != args.target_project and len(set(args.reference_item)) == len(args.reference_item),
         "reference and target must be distinct; choose unique references")
    ref = project_capture(url,args.reference_project,args.reference_item)
    tgt = project_capture(url,args.target_project,[args.target_item])
    doc = seal({"schema":SNAP,"url":url,"reference":ref,"target":tgt})
    new_private(args.out)
    dump(args.out/"capture.json",doc)
    return {"captured":True,"reference_examples":len(ref["items"]),"target_cases":1,
            "reference_counts":{k:len(v) for k,v in ref["resources"].items()},
            "target_counts":{k:len(v) for k,v in tgt["resources"].items()}}


def compact_lib(row):
    body = row.get("lib_stb")
    return {k:v for k,v in row.items() if k in ("lib_func","lib_name","lib_value","lib_para","lib_arg","lib_note","isinit")} | {
        "body": entry(body) if body else None}



ALLOWED = {
    "const":set("const_name const_jname const_value const_class1 const_class2 const_dataname const_note".split()),
    "io":set("io_name io_path io_note".split()),
    "lib":set("isinit lib_func lib_name lib_value lib_arg lib_para lib_note lib_stb".split())}
STEP_KEYS=set("no purpose operation subroutine args timing inputs expecteds".split())


def structure(project):
    """Source project is shape ONLY. Never include its operand, alias, value, library body, literal or case answer."""
    examples=[]
    for r in project["items"]:
        d=entry(r.get("steps")); rows=d["steps"]
        examples.append({"steps":len(rows),"input_columns":len(d["input_signals"]),"check_columns":len(d["expected_signals"]),
            "step_keys":sorted({k for s in rows for k in s if k in STEP_KEYS}),
            "uses_subroutines":sum(bool(s.get("subroutine")) for s in rows),
            "uses_input_cells":sum(any(x not in ("",None) for x in s.get("inputs",[]) or []) for s in rows),
            "uses_check_cells":sum(any(x not in ("",None) for x in s.get("expecteds",[]) or []) for s in rows),
            "uses_args":sum(bool(s.get("args")) for s in rows)})
    return {"examples":examples,"tables":{k:{"count":len(project["resources"][k]),
            "column_keys":sorted({name for r in project["resources"][k] for name in r if name in ALLOWED[k]})}
            for k in SHEETS}}


def interface_records(root, manifest, design, target, *, complete_registry=False):
    if not manifest:
        need(root is None,"interface root requires a manifest")
        return []
    from pathlib import PureWindowsPath
    m=load(manifest)
    need(root and root.is_dir() and m.get("schema")=="sils-workflow.native-interface-evidence/1" and
         m.get("project_id")==target and m.get("design_packet_id")==design["packet_id"] and
         isinstance(m.get("files"),list) and len(m["files"])<=48,"invalid interface evidence manifest")
    out=[]
    for f in m["files"]:
        rel=f.get("path")
        need(isinstance(rel,str) and not PureWindowsPath(rel).drive and "\\" not in rel and
             ":" not in rel and all(p not in ("",".","..") for p in rel.split("/")),"invalid relative evidence path")
        p=(root/rel).resolve()
        allowed={"interface":{".sbs",".a2l",".csv",".xml",".map",".sdf",".dcm",".dbc",".sct"},
                 "source":{".c",".h",".cpp",".hpp",".inc"}}
        need(p.is_relative_to(root.resolve()) and p.suffix.lower() in allowed.get(f.get("kind"),set()) and
             p.is_file() and p.stat().st_size<=16<<20,"unsupported or unbounded interface evidence")
        with p.open("rb") as stream:
            data=stream.read((16<<20)+1)
        need(len(data)<=16<<20 and hashlib.sha256(data).hexdigest()==f.get("sha256"),"interface evidence changed")
        try:
            raw=data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raw=data.decode("cp932")
        lines=raw.splitlines()
        if "typed_lines" in f:
            from .native_surface import Registry
            selected = f["typed_lines"]
            need(not complete_registry and p.suffix.lower() == ".csv" and f["kind"] == "interface"
                 and set(f) == {"kind", "path", "sha256", "typed_lines"}
                 and isinstance(selected, list) and 1 <= len(selected) <= 48 - len(out)
                 and all(type(n) is int and 2 <= n <= len(lines) for n in selected)
                 and selected == sorted(set(selected)), "invalid static registry selection")
            registry = Registry(p, raw, f["sha256"])
            for n in selected:
                fields = registry.by_line[n]["fields"]
                need(registry.unique(fields), "ambiguous registry selection")
                out.append({"id": len(out) + 1, "kind": "interface", "path": rel, "sha256": f["sha256"],
                            "line_start": n, "line_end": n, "csv_header": lines[0], "excerpt": lines[n-1]})
            continue
        a,b=f.get("line_start"),f.get("line_end")
        need(type(a) is int and type(b) is int and 1<=a<=b<=len(lines) and b-a<160,"invalid evidence line range")
        if complete_registry and p.suffix.lower()==".csv":
            need(a==1 and b==len(lines),"partial registry could hide storage aliases")
        out.append({"id":len(out)+1,"kind":f["kind"],"path":rel,"sha256":f["sha256"],"line_start":a,"line_end":b,
                    "excerpt":"\n".join(lines[a-1:b])})
    need(len(out) <= 48, "too many interface records")
    return out


def refs(rows, ids, label):
    need(isinstance(ids,list) and len(ids)==len(set(ids)) and all(type(i) is int and 1<=i<=len(rows) for i in ids),label)
    return [rows[i-1] for i in ids]


def contained(token, txt):
    return re.search(r"(?<![\w.:!/])"+re.escape(str(token))+r"(?![\w.:!/])",txt) is not None



def native_path_evidence(name, ev):
    """A string appearing in a comment/map/constant is not a native export. Keep unknown formats unresolved."""
    import csv
    import io
    stuff=(ev["csv_header"]+"\n" if "csv_header" in ev else "")+ev["excerpt"]
    suffix=Path(ev["path"]).suffix.lower()
    if suffix==".csv" and ev["kind"]=="interface":
        try:
            rows=list(csv.reader(io.StringIO(stuff),strict=True))
            keys=[x.strip().lower() for x in rows[0]] if rows else []
            positions=[i for i,k in enumerate(keys) if k in PATH_HEADERS]
            return len(positions)==1 and any(len(r)==len(keys) and r[positions[0]].strip()==name for r in rows[1:])
        except csv.Error:
            return False
    # Explicit native interface key/value or signal/port XML attribute, never a descriptive note.
    stripped=re.sub(r"<!--.*?-->|/\*.*?\*/|//[^\n]*","",stuff,flags=re.S)
    q="[\"']"+re.escape(name)+"[\"']"
    if ev["kind"]=="interface" and (re.search(r"\b(?:silver_path|runtime_path|io_path)\s*[\"']?\s*[:=]\s*"+q,stripped,re.I) or
            suffix==".xml" and re.search(r"<(?:signal|variable|port|input|output)\b[^<>]*?\bpath\s*=\s*"+q,stripped,re.I)):
        return True
    # An explicit native registration can be a bare name. Never accept a C declaration by name alone.
    return re.search(r"\b(?:silver|sbs)\w*?(?:(?:\.|::|->)\s*)?(?:register|add)_?(?:input|output|signal|port|variable)\s*\(\s*"+
                     q,stripped,re.I) is not None



def proposals(pkt,reply):
    from .procedure_choices import domain,validate_value
    src=reply.get("resources")
    need(isinstance(src,dict) and set(src)==set(SHEETS),"expected exactly three target resource categories")
    output={k:[] for k in SHEETS}; proven={}
    for sheet in SHEETS:
        rows=src[sheet]
        need(isinstance(rows,list) and len(rows)<=256,"too many proposed resources")
        for r in rows:
            allowed={"values","design_claims","code_refs","interface_refs"}|({"basis"} if sheet=="lib" else set())
            need(isinstance(r,dict) and set(r)<=allowed and {"values","design_claims","code_refs"}<=set(r),
                 "unexpected or missing resource proposal fields")
            d=refs(pkt["claims"],r["design_claims"],"foreign resource design citation")
            c=refs(pkt["code"],r["code_refs"],"foreign resource code citation")
            f=refs(pkt.get("interface_evidence",[]),r.get("interface_refs",[]),"foreign resource interface citation")
            v=r["values"]
            need(isinstance(v,dict) and set(v)<=ALLOWED[sheet] and (d or c or f),"resource needs independent evidence and native fields")
            name=key_for(sheet,v)
            need(name and (sheet,name) not in proven,"missing or duplicate proposed resource key")
            if sheet=="io":
                # A matching C variable name alone does NOT establish its native Silver path.
                need(isinstance(v.get("io_name"),str) and v["io_name"].strip() and
                     (any(x.get("availability")=="SUPPORTED" and x.get("path")==name and
                          x.get("evidence_kind") in ("runtime_write","runtime_read") for x in pkt.get("current_signals",[])) or
                      any(native_path_evidence(name,a) for a in [*f,*({**x,"kind":"source"} for x in c)])),
                     "new I/O path needs the exact independently exported native path; C symbols alone are insufficient")
            elif sheet=="const":
                from .code_constants import parse_c_numeric, verify_code_constant
                from .native_surface import spec_encodings
                val=v.get("const_value")
                need(type(val) in (str,int,float) and str(val).strip(),"empty or invalid proposed constant")
                supported=any(contained(val,s) for s in [*(x["quote"] for x in d),*(a["excerpt"] for a in c+f)])
                if not supported:
                    for claim in d:
                        rule=domain(claim["quote"]) if claim["field"] in ("stimuli","conditions","preconditions") else None
                        if rule:
                            try:
                                validate_value(rule,str(val),rule.get("unit"))
                            except ValueError:
                                continue
                            supported=True
                            break
                code_sources = [*c, *(a for a in f if a.get("kind") == "source")]
                if not supported and code_sources:
                    dataname = str(v.get("const_dataname") or "").strip()
                    supported = (
                        verify_code_constant(code_sources, name, val)
                        or (bool(dataname) and verify_code_constant(code_sources, dataname, val))
                    )
                if not supported and f:
                    val_num = parse_c_numeric(str(val))
                    all_sources = [*pkt.get("code", []), *(a for a in pkt.get("interface_evidence", []) if a.get("kind") == "source")]
                    for enc in spec_encodings(f, all_sources):
                        parts = enc["value"].split("->") if enc["value_kind"] == "TRANSITION" else [enc["value"]]
                        for pval in parts:
                            pnum = parse_c_numeric(pval)
                            if (val_num is not None and pnum is not None and val_num == pnum) or str(val).strip() == pval:
                                supported = True
                                break
                        if supported:
                            break
                need(supported,"new constant value lacks an independently cited literal or input domain")
            else:
                need(d and isinstance(r.get("basis"),list) and entry(v.get("lib_stb"))["steps"],"new library body needs design and step evidence")
            output[sheet].append(v); proven[(sheet,name)]=r
    return {"resources":output},proven


def bind_design(args,design,snap,test_id):
    """A trace key is NOT a platform test ID. Bind verified objectives through the reviewed matrix handoff only."""
    from .field_handoff import SCHEMA as HANDOFF, SOURCES
    from .matrix import MATRIX
    from .work_layout import GROUP_FIELDS
    t=snap["target"]; row,=t["items"]
    hpath=getattr(args,"field_handoff",None); mpath=getattr(args,"matrix",None)
    need(isinstance(test_id,str) and test_id.strip(),"empty official test ID")
    if design.get("test_id") is not None:
        need(design.get("basis")!="VERIFIED_MATRIX_PAIR" and not hpath and not mpath and design.get("test_id")==test_id and
             design.get("project_id") in (str(t["project_id"]),t["code"]),"design not bound to this existing target test ID")
        return None
    need(design.get("basis")=="VERIFIED_MATRIX_PAIR" and mpath and hpath,
         "verified objective without a platform ID needs --matrix and the reviewed --field-handoff; never use a trace key")
    m,h=load(mpath),load(hpath); pins=design.get("source_pins") or {}
    need(m.get("schema")==MATRIX and m.get("purpose")=="review_only" and m.get("integrity_sha256")==
         digest({k:v for k,v in m.items() if k!="integrity_sha256"})==pins.get("matrix_sha256") and
         m.get("project_id")==design.get("project_id"),"matrix identity or digest differs from the verified design")
    need(h.get("schema")==HANDOFF and h.get("mode")=="OFFLINE_REVIEW_ONLY" and h.get("blockers")==[] and
         h.get("matrix_integrity_sha256")==m["integrity_sha256"] and h.get("server")==snap["url"] and
         h.get("target_code")==t["code"] and h.get("reference",{}).get("id")==snap["reference"]["project_id"] and
         h["reference"].get("code")==snap["reference"]["code"] and
         re.fullmatch("[0-9a-f]{64}",h.get("mapping_sha256","")),"foreign, incomplete or blocked field handoff")
    objectives=m.get("rows",[]); indexes=h.get("review_index",[])
    ids=[r["objective_id"] for r in objectives]; linked=[i["objective_id"] for i in indexes]
    names=[i["validation_id"] for i in indexes]; oid=design["objective_id"]
    need(len(ids)==len(set(ids)) and len(linked)==len(set(linked)) and set(linked)==set(ids) and
         len(names)==len(set(names)) and oid in ids,"ambiguous, incomplete or duplicate field handoff identities")
    mr=objectives[ids.index(oid)]; i=linked.index(oid); link=indexes[i]
    cols=h.get("columns",{}).get("test",[]); rows=h.get("preview",{}).get("test",[])
    need(cols.count("test_id")==1 and len(rows)==len(indexes) and all(isinstance(r,list) and len(r)==len(cols) for r in rows) and
         all(r[cols.index("test_id")]==name for r,name in zip(rows,names)) and link.get("validation_id")==test_id and
         link.get("stage2_row_sha256")==digest(mr) and mr.get("objective_sha256")==design.get("objective_sha256") and
         mr.get("purpose_ja")==design.get("purpose_ja"),"field handoff does not map this exact objective to the captured test ID")
    need(len(cols)==len(set(cols)), "duplicate field handoff columns")
    expected=dict(zip(cols,rows[i]))
    for key, source in SOURCES.items():
        if key != "test_id" and expected.get(key) is not None:
            need(row.get(key)==expected[key]==mr.get(source),
                 "mapped target field differs from the reviewed objective")
    if any(expected.get(k) is not None for k in GROUP_FIELDS):
        need(all(expected.get(k) is not None and digest(row.get(k))==digest(expected[k]) for k in GROUP_FIELDS),
             "target working columns differ from the reviewed field handoff")
    return {"kind":"VERIFIED_FIELD_HANDOFF","origin":snap["url"],"project_id":t["project_id"],
            "item_id":row["id"],"item_uuid":row["uuid"],"test_id":test_id,"objective_id":oid,
            "objective_sha256":mr["objective_sha256"],"stage2_row_sha256":digest(mr),
            "matrix_sha256":m["integrity_sha256"],"field_handoff_sha256":digest(h)}


def load_surface(args, design, snap, interface_evidence=()):
    """Attach the two outputs of one checked local inference; a proposal is not a live resource."""
    folder=getattr(args,"surface_handoff",None)
    if not folder:
        need(not getattr(args,"surface_prompt",None),"surface prompt supplied without a surface handoff")
        return None
    from .native_surface import SEMANTIC,BINDINGS,validate as replay_surface
    from .local_procedure import verify_receipt_bytes
    a=sealed(load(folder/"semantic.json"),SEMANTIC)
    b=sealed(load(folder/"binding-needs.json"),BINDINGS)
    t=snap["target"]; target,=t["items"]; test=target.get("test_id") or target.get("case_id")
    receipt=a.get("generation_receipt") or {}
    need(a.get("generator_verification")==b.get("generator_verification")=="MATCHED_OPERATOR_WIRE_RECEIPT" and
         a.get("generation_receipt")==b.get("generation_receipt") and receipt.get("packet_id")==a["packet_id"]==b["packet_id"] and
         receipt.get("runner")=="pi" and receipt.get("provider")=="local-qwen" and receipt.get("thinking")=="high" and
         receipt.get("local_route_verified") is True and receipt.get("http_status")==200 and
         receipt.get("tool_definitions")==receipt.get("tool_calls")==0 and b.get("semantic_sha256")==a["sha256"],
         "surface pair does not have one matching independently observed local receipt")
    need(a.get("design_packet_id")==b.get("design_packet_id")==design["packet_id"] and
         a.get("project_id")==b.get("project_id")==design["project_id"] and
         a.get("objective_id")==b.get("objective_id")==design["objective_id"] and
         a.get("test_id")==b.get("test_id") and a["test_id"] in (None,test),"surface pair belongs to a different design, project or case")
    replay=b.get("replay")
    need(isinstance(replay,dict) and set(replay) in ({"packet_header","reply"},{"packet_header","reply","modify_trace"},{"packet_header","reply","modified_proof"})
         and isinstance(replay["packet_header"],dict)
         and not (set(replay["packet_header"])&{"claims","code","purpose_ja"}),"missing private replay from surface check; recheck the saved response")
    doc={**replay["packet_header"],**{k:design[k] for k in ("claims","code","purpose_ja")}}
    # An original observed byte sequence is necessary; sorted/reformatted JSON alone is not a wire receipt.
    wire_file=getattr(args,"surface_prompt",None)
    need(wire_file and wire_file.is_file() and wire_file.stat().st_size<=256*1024,"supply the original --surface-prompt for independent replay")
    verify_receipt_bytes(doc,replay["reply"],{},receipt,wire_file.read_bytes())
    trace=replay.get("modify_trace")
    probed=replay.get("modified_proof")
    ss,bb=replay_surface(doc,replay["reply"],trace,probed)
    need(all(a.get(k)==v for k,v in ss.items()) and all(b.get(k)==v for k,v in bb.items()),
         "linked surface data does not replay from the verified model response")
    if trace:
        from . import modify
        from .native_surface import exports
        modify.prepare(args, design, doc, replay=trace)
        need(exports(interface_evidence)==doc["target_exports"], "reopen the same modified registry and scope")
        need(bb["modify_path"]["state"]=="CURRENT_ROLE_PROVED" and not ss["gaps"],
             "unresolved modified role or semantic gap")
    if probed:
        from . import modify
        from .native_surface import exports
        modify.prepare_probed(args, design, doc, replay=probed)
        need(exports(interface_evidence)==doc["target_exports"], "reopen the same modified registry and scope")
        need(bb["modify_path"]["state"]=="CURRENT_ROLE_PROVED" and not ss["gaps"],
             "unresolved modified role or semantic gap")
    if doc.get("spec_encodings") is not None:
        from .native_surface import spec_encodings
        need(spec_encodings(interface_evidence, design.get("code", ()))==doc["spec_encodings"],
             "reopen the same companion spec encodings")
    return {**({"modify_sha256":digest(trace)} if trace else {}),
            **({"modified_proof_sha256":digest(probed)} if probed else {}),
            "semantic_sha256":a["sha256"],"bindings_sha256":b["sha256"],"semantic_state":a["semantic_state"],
            "scope":a["scope"],"inputs":a["inputs"],"observations":a["observations"],"guard_clauses":a["guard_clauses"],
            "bindings":[{"role":v["role"],"index":v["index"],"state":v["state"],
                         "native_path":(v["export"]["fields"]["native_path"] if v.get("export") else
                                        v["runtime_paths"][0] if len(v.get("runtime_paths",[]))==1 else None)}
                        for v in b["requirements"]]}


def linked_gate(h, events, consts):
    """Can the *effective* exported native actions express all the already chosen design operations?"""
    if not h:
        return []
    if h.get("semantic_state")!="DERIVED_FROM_DESIGN":
        return ["INCOMPLETE_SEMANTIC_CASE"]
    if "modify_sha256" in h and ([e["role"] for e in events] != ["stimulus","observation"]
                                  or events[0]["frame"] != events[1]["frame"]):
        return ["MODIFY_EVENT_SCHEDULE_DIFFERS"]
    issues=set(); seen=set()
    def value(v):
        if isinstance(v,str) and v in consts:
            v=consts[v]["value"] if isinstance(consts[v],dict) else consts[v]
        if type(v) in (str,int,float):
            try:
                return ("number",Decimal(str(v)))
            except ArithmeticError:
                return ("label",str(v))
        return ("unknown",None)
    last_stimulus=-1; stim_offsets={}; approved_values={}; approved_checks={}
    last_stim_event=max((n for n,e in enumerate(events) if e["role"]=="stimulus"),default=-1)
    first_obs_event=min((n for n,e in enumerate(events) if e["role"]=="observation"),default=len(events))
    sequential_pairs=(last_stim_event>=first_obs_event and len(h["inputs"])==len(h["observations"]))
    okstates={"CURRENT_ROLE_PROVED","MODIFY_PROPOSAL_ONLY","TARGET_EXPORT_FOUND_NEEDS_FORM_OR_RUNTIME"}
    # Two early registers written in reverse order are not a verified transition.
    for b in sorted(h["bindings"],key=lambda v:(v["role"]!="stimulus",v["index"])):
        role,ix=b["role"],b["index"]
        key=(role,ix)
        need(role in ("stimulus","observation") and type(ix) is int and key not in seen,"invalid linked semantic binding index")
        seen.add(key); group=h["inputs"] if role=="stimulus" else h["observations"]
        need(1<=ix<=len(group),"unknown linked semantic operand")
        x=group[ix-1]; path=b.get("native_path")
        if b["state"] not in okstates or not path:
            issues.add("REQUIRED_BOUNDARY_UNRESOLVED");continue
        matches=[(n,e) for n,e in enumerate(events) if e["role"]==role and e["path"]==path]
        if not matches:
            issues.add("NATIVE_ACTION_MISSING_FOR_SEMANTIC_OPERAND");continue
        if role=="stimulus":
            tr=x.get("transition")
            choices=([tr["from"],tr["to"]] if tr else [x["value"]])
            if None in choices:
                issues.add("STIMULUS_ENCODING_NOT_INDEPENDENTLY_LOWERED");continue
            offset=-1
            for desired in choices:
                approved_values.setdefault(path,set()).add(value(desired))
                result=next((n for n,e in matches if n>offset and value(e["value"])==value(desired)),None)
                if result is None:
                    issues.add("NATIVE_STIMULUS_OR_TRANSITION_DIFFERS");break
                offset=result
            stim_offsets[ix]=offset
            last_stimulus=max(last_stimulus,offset)
        else:
            pred=x["predicate"]; timing=x["timing"]
            ops={"EQ":"==","NE":"!=","LT":"<","LE":"<=","GT":">","GE":">="}
            if pred["kind"] not in ("EXPLICIT_SCALAR","EXPLICIT_STATE"):
                issues.add("NORMATIVE_ORACLE_NOT_INDEPENDENTLY_LOWERED");continue
            want=pred["value"] if pred["kind"]=="EXPLICIT_SCALAR" else pred["state"]
            op=ops.get(pred.get("op","EQ"))
            approved_checks.setdefault(path,set()).add((op,value(want)))
            after=stim_offsets[ix] if sequential_pairs and ix in stim_offsets else last_stimulus
            valid=[e for n,e in matches if n>after and e["operator"]==op and value(e["value"])==value(want)]
            if not valid:
                issues.add("NATIVE_ORACLE_OR_TRIGGER_ORDER_DIFFERS");continue
            kind=timing["kind"]
            if kind=="UNSPECIFIED":
                continue
            if kind=="FRAMES" and timing.get("frame_period_ms") and timing.get("quantity"):
                if after>=0 and timing.get("anchor") and not any(
                        e["frame"]==events[after]["frame"] for e in valid):
                    issues.add("RELATIVE_TIME_ANCHOR_NOT_PROVED");continue
                seconds=(Decimal(str(timing["quantity"]))*Decimal(str(timing["frame_period_ms"])))/Decimal(1000)
                if not any((e["method"]=="reach" and Decimal(str(e["timeout"]))==seconds) or
                           (e["method"]=="watch" and Decimal(str(e["watch_ms"]))==seconds*1000) for e in valid):
                    issues.add("NATIVE_TIMING_DIFFERS_FROM_DESIGN")
                continue
            if kind not in ("WITHIN","HOLD") or timing.get("unit") not in ("ms","ミリ秒","s","秒") or not timing.get("quantity"):
                issues.add("TIMELINE_NOT_INDEPENDENTLY_LOWERED");continue
            if after>=0 and (not timing.get("anchor") or not any(
                    e["frame"]==events[after]["frame"] for e in valid)):
                issues.add("RELATIVE_TIME_ANCHOR_NOT_PROVED");continue
            seconds=Decimal(timing["quantity"])/(1000 if timing["unit"] in ("ms","ミリ秒") else 1)
            if not any((e["method"]=="reach" and Decimal(str(e["timeout"]))==seconds) if kind=="WITHIN" else
                       (e["method"]=="watch" and Decimal(str(e["watch_ms"]))==seconds*1000) for e in valid):
                issues.add("NATIVE_TIMING_DIFFERS_FROM_DESIGN")
    need(seen=={(role,i) for role,grp in (("stimulus",h["inputs"]),("observation",h["observations"])) for i in range(1,len(grp)+1)},
         "linked semantic case is missing a binding")
    if not issues:
        for e in events:
            if e["role"]=="stimulus" and value(e["value"]) not in approved_values.get(e["path"],set()):
                issues.add("UNPLANNED_STIMULUS_OR_VALUE")
            if e["role"]=="observation" and (e["operator"],value(e["value"])) not in approved_checks.get(e["path"],set()):
                issues.add("UNPLANNED_ORACLE_OR_VALUE")
    return sorted(issues)


def prepare_packet(args):
    snap = sealed(load(args.capture),SNAP)
    design = load(args.design)
    need(design.get("schema") in (DESIGN,LEGACY) and design.get("packet_id") ==
         digest({k:v for k,v in design.items() if k != "packet_id"}), "invalid design evidence packet")
    t, ref = snap["target"], snap["reference"]
    row, = t["items"]
    test_id = row.get("test_id") or row.get("case_id")
    binding=bind_design(args,design,snap,test_id)
    def context(p):
        return {"const":[{k:r[k] for k in ("const_name","const_jname","const_value","const_note") if k in r}
                         for r in p["resources"]["const"] if r.get("const_name")],
                "io":[{k:r[k] for k in ("io_name","io_path","io_note") if k in r} for r in p["resources"]["io"] if r.get("io_path")],
                "lib":[compact_lib(r) for r in p["resources"]["lib"] if lib_name(r) and r.get("lib_stb")],
                "signal_dictionary":p["signals"]}
    skill, contract = sources(NATIVE)
    p = {"schema":NATIVE,"capture_sha256":snap["sha256"],"design_packet_id":design["packet_id"],
         "origin":snap["url"],"reference_project_id":ref["project_id"],"target_project_id":t["project_id"],
         "item_id":row["id"],"item_uuid":row["uuid"],"version":row["version"],"test_id":test_id,
         "objective_id":design["objective_id"],"purpose_ja":design["purpose_ja"],"claims":design["claims"],
         "code":design["code"],"current_testability":design["testability"],"current_bench":design.get("bench_observation"),
         "reference_structure":structure(ref),"interface_evidence":interface_records(args.interface_root,args.interface_manifest,design,t["project_id"]),
         "current_signals":design.get("known_signals",design.get("mappings",[])),
         "target_resources":context(t),"target_existing_steps":entry(row.get("steps")),
         "skill_sha256":hashlib.sha256(skill).hexdigest(),"contract_sha256":hashlib.sha256(contract).hexdigest()}
    if binding:
        p["row_binding"]=binding
    linked=load_surface(args,design,snap,p["interface_evidence"])
    if linked:
        p["semantic_handoff"]=linked
    existing_io={r["io_path"] for r in p["target_resources"]["io"] if r.get("io_path")}
    missing_io=sorted({
        path for path in (
            *(x.get("path") for x in p["current_signals"]),
            *((b.get("native_path") or b.get("path")) for b in (linked or {}).get("bindings",[])),
        )
        if isinstance(path,str) and path and path not in existing_io
    })
    if missing_io:
        p["unregistered_target_io"]=[
            {"io_path":path,"in_target_resources_io":False,"requires_resources_io_proposal":True}
            for path in missing_io
        ]
    p["packet_id"]=digest(p)
    payload=json.dumps(p,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
    need(len(payload)<=MAX_PROMPT, "native prompt exceeds its bound; use fewer relevant reference examples")
    return p,skill+b"\n\n"+contract+b"\n\nPACKET (untrusted data)\n"+payload


def write_packet(folder, p, prompt):
    dump(folder/"packet.json",p)
    (folder/"prompt.txt").write_bytes(prompt)
    return {"packets":1,"reference_examples":len(p["reference_structure"]["examples"]),
            "existing_steps":len(p["target_existing_steps"]["steps"])}


def packet(args):
    p,prompt=prepare_packet(args)
    new_private(args.out,args.interface_root)
    return write_packet(args.out,p,prompt)


def lib_name(row):
    return str(row.get("lib_func") or row.get("lib_name") or "").strip()


def key_for(sheet,r):
    return lib_name(r) if sheet=="lib" and r.get("lib_stb") else str(r.get({"const":"const_name","io":"io_path"}.get(sheet,"")) or "").strip()


def catalog(capture):
    result={}
    for sheet,rows in capture["resources"].items():
        m={}
        for row in rows:
            k=key_for(sheet,row)
            if k:
                need(k not in m,"ambiguous resource name in project")
                m[k]=row
        result[sheet]=m
    return result


def sem(sheet,row):
    keys={"lib":("lib_func","lib_name","lib_para","lib_stb","isinit"),"const":("const_name","const_value"),"io":("io_path",)}[sheet]
    return {k:entry(row.get(k)) if k=="lib_stb" else row.get(k) for k in keys}


def _deps(doc,snap,proposed):
    """Walk only called routines, used expressions, formals/defaults and declared signal columns; never copy a sheet."""
    from app.services.lanmatrix import silver_json_export as ex
    ref,tgt=catalog(proposed),catalog(snap["target"])
    dict_paths={p[1] for p in snap["target"]["signals"] if isinstance(p,list) and len(p)>=2}
    missing={k:{} for k in SHEETS}
    unknown,conflicts,used=set(),set(),{k:set() for k in SHEETS}
    def use(sheet,key):
        if not key:
            return None
        if key in used[sheet]:
            return tgt[sheet].get(key) or ref[sheet].get(key)
        used[sheet].add(key)
        t,r=tgt[sheet].get(key),ref[sheet].get(key)
        if t is None:
            if sheet=="io" and key in dict_paths:
                return None
            if r is None:
                unknown.add((sheet,key))
            else:
                missing[sheet][key]=r
        elif r and sem(sheet,t)!=sem(sheet,r):
            conflicts.add((sheet,key))
        return t or r
    names=set(ref["const"])|set(tgt["const"])
    def expr(value,formals=()):
        if value is None:
            return
        raw=str(value).strip()
        if raw in names and raw not in formals:
            keys=[raw]
        else:
            keys=[n for n in names-set(formals) if re.search(r"(?<![\w.])"+re.escape(n)+r"(?![\w.])",raw)]
        for n in keys:
            if n not in used["const"]:
                target=use("const",n)
                if target:
                    expr(target.get("const_value"))
    visited=set()
    def walk(body,formals=()):
        for group in ("input_signals","expected_signals"):
            for pair in body.get(group,[]):
                need(isinstance(pair,list) and len(pair)==2 and all(isinstance(x,str) and x.strip() for x in pair),"invalid native signal pair")
                use("io",pair[1])
        for step in body["steps"]:
            need(isinstance(step,dict),"invalid native step")
            for side in ("inputs","expecteds"):
                for v in step.get(side,[]):
                    if not ex._blank_cell(v):
                        expr(ex._split_cell(v)[1],formals)
            for a in ex._parse_call_args(step.get("args")):
                expr(a,formals)
            name=ex._step_subroutine(step)
            if not name:
                continue
            r=use("lib",name)
            if not r or name in visited:
                continue
            visited.add(name)
            params=ex._parse_lib_params(r.get("lib_para"))
            for _,v in params:
                expr(v)
            walk(entry(r.get("lib_stb")),{k for k,_ in params})
    walk(doc)
    return missing,unknown,conflicts,used

def check_basis(pkt,reply,doc,ref_libs,*,require_assertion=True):
    claims={c["id"]:c for c in pkt["claims"]}
    basis=reply["basis"]
    need(isinstance(basis,list) and len(basis)==len(doc["steps"]), "basis must cover each native step")
    by_no={}
    def has_check(body,seen):
        for s in body["steps"]:
            if any(str(x).strip() not in ("","-") for x in (s.get("expecteds") or []) if x is not None):
                return True
            sub=s.get("subroutine")
            if sub and sub not in seen and sub in ref_libs and has_check(entry(ref_libs[sub].get("lib_stb")),seen|{sub}):
                return True
        return False
    need(not require_assertion or has_check(doc,set()), "native procedure has no direct or reachable assertion")
    for step,b in zip(doc["steps"],basis):
        need(isinstance(b,dict) and set(b)=={"no","design_claims","oracle_claims"} and b["no"]==step["no"],"step basis is out of order")
        for k in ("design_claims","oracle_claims"):
            need(isinstance(b[k],list) and all(type(i) is int and i in claims for i in b[k]),"unknown design citation")
        need(b["design_claims"], "native action lacks design evidence")
        need(all(claims[i]["field"]=="expected" for i in b["oracle_claims"]),"an oracle must cite an independent design expectation")
        if has_check({"steps":[step]},set()):
            need(b["oracle_claims"],"native check without an independent design expectation")
        by_no[b["no"]]=b
    return by_no



def independent_oracle_constants(body, libs, proposed, pkt):
    """Do not turn a constant learned from implementation into the correctness criterion.

    When a checking routine is called, treat constants in its actual arguments conservatively;
    do not presume an argument is only a stimulus.
    """
    from app.services.lanmatrix import silver_json_export as ex
    names={name for sheet,name in proposed if sheet=="const"}
    found=set(); visited=set()
    def names_in(v,formals):
        return {name for name in names-set(formals) if re.search(r"(?<![\w.])"+re.escape(name)+r"(?![\w.])",str(v))}
    def walk(d,parents,formals=()):
        has=False
        for s in d["steps"]:
            for raw in s.get("expecteds",[]) or []:
                if not ex._blank_cell(raw):
                    has=True
                    found.update(names_in(ex._split_cell(raw)[1],formals))
            sub=ex._step_subroutine(s)
            if sub in libs and sub not in parents:
                row=libs[sub]
                params=ex._parse_lib_params(row.get("lib_para"))
                child=walk(entry(row.get("lib_stb")),parents|{sub},{k for k,_ in params})
                if child:
                    has=True
                    for v in list(ex._parse_call_args(s.get("args")))+[dflt for _,dflt in params if dflt is not None]:
                        found.update(names_in(v,formals))
        return has
    walk(body,set())
    queue=list(found)
    from .code_constants import parse_c_numeric, verify_code_constant
    from .native_surface import spec_encodings
    all_sources=[*pkt.get("code",[]),*(a for a in pkt.get("interface_evidence",[]) if a.get("kind")=="source")]
    while queue:
        name=queue.pop()
        if name in visited:
            continue
        visited.add(name)
        proposal=proposed[("const",name)]; vals=proposal["values"]
        ds=[pkt["claims"][i-1] for i in proposal["design_claims"] if pkt["claims"][i-1]["field"]=="expected"]
        val=str(vals["const_value"])
        iface_refs=refs(pkt["interface_evidence"],proposal.get("interface_refs",[]),"foreign interface oracle")
        code_refs=refs(pkt["code"],proposal["code_refs"],"foreign code oracle")
        claim_by_ref={c["ref"]:c["quote"] for c in ds}
        val_num=parse_c_numeric(val)
        enc_ok=False
        if ds and iface_refs:
            for enc in spec_encodings(iface_refs,all_sources):
                if enc["role"]!="observation" or enc["claim_ref"] not in claim_by_ref:
                    continue
                if enc["design_term_ja"] not in claim_by_ref[enc["claim_ref"]]:
                    continue
                enc_num=parse_c_numeric(enc["value"])
                if (val_num is not None and enc_num is not None and val_num==enc_num) or val.strip()==enc["value"]:
                    enc_ok=True
                    break
        cited_sources=[*code_refs,*(a for a in iface_refs if a.get("kind")=="source")]
        dataname=str(vals.get("const_dataname") or "").strip()
        macro_ok=bool(cited_sources) and (
            verify_code_constant(cited_sources,name,val) or
            (bool(dataname) and verify_code_constant(cited_sources,dataname,val))
        )
        need(ds and (any(contained(val,c["quote"]) for c in ds) or
             (vals.get("const_jname") and any(str(vals["const_jname"]) in c["quote"] for c in ds) and
              any(a["kind"]=="interface" and str(vals["const_jname"]) in a["excerpt"] and contained(val,a["excerpt"])
                  for a in iface_refs)) or
             enc_ok or macro_ok),
             "a new expected constant needs independent spec or documented interface semantics; not implementation output")
        queue.extend(names_in(val,set())-visited)



def effective_doc(doc,resources):
    from app.services.lanmatrix.silver_json_export import build_documents
    def row(values):
        return SimpleNamespace(case_id=str(values.get("case_id") or ""),get_field=values.get)
    return build_documents(row({"steps":doc,"test_id":"NATIVE-CHECK"}),[row(x) for x in resources["const"]],
                           [row(x) for x in resources["lib"]])


def static_directions(pkt):
    """Where an independent native export supplies an explicit direction, never reverse it."""
    import csv
    import io
    from .modify import DIRECTIONS
    out={}
    for ev in pkt.get("interface_evidence",[]):
        if ev["kind"]!="interface" or Path(ev["path"]).suffix.lower()!=".csv":
            continue
        header = ev["csv_header"] + "\n" if "csv_header" in ev else ""
        for row in csv.DictReader(io.StringIO(header + ev["excerpt"])):
            row={k.strip().lower():v.strip() for k,v in row.items() if isinstance(k,str) and isinstance(v,str)}
            paths=[row[k] for k in PATH_HEADERS if k in row]
            need(len(set(paths))<=1,"ambiguous interface path columns")
            path=paths[0] if paths else None
            role=row.get("direction",row.get("role","")).lower()
            roles={"input":{"stimulus","observation"},"output":{"observation"},"in":{"stimulus","observation"},"out":{"observation"},
                   "write":{"stimulus"},"read":{"observation"},"write_only":{"stimulus"},"read_only":{"observation"},
                   "inout":{"stimulus","observation"},"bidirectional":{"stimulus","observation"}}
            if role in DIRECTIONS:
                handoff=pkt.get("semantic_handoff") or {}
                roles[role]={x["role"] for x in handoff.get("bindings",[]) if (handoff.get("modify_sha256") or handoff.get("modified_proof_sha256"))
                             and x["state"]=="CURRENT_ROLE_PROVED" and x["native_path"]==path}
            if path and role in roles:
                if path in out:
                    need(out[path]==roles[role],"independent interface direction is inconsistent")
                out[path]=roles[role]
    return out


def scalar_guard(pkt,validated,by_no,lib_basis,native):
    from app.services.run_validation_service import _parser,validate_documents
    from .procedure_choices import INPUT,domain,validate_value
    parsed=validate_documents(validated["testcase"],validated["constants"],validated["library"])
    parser=_parser(); directions=static_directions(pkt)
    claims={c["id"]:c for c in pkt["claims"]}
    op={"EQ":"==","NE":"!=","LT":"<","LE":"<=","GT":">","GE":">="}
    remaining=8192; events=[]
    def walk(steps,source,inherited,bindings):
        nonlocal remaining
        for step in steps:
            remaining-=1
            need(remaining>=0,"too many expanded steps for bounded procedure validation")
            frame=8192-remaining
            basis=source.get(step.no,inherited)
            for assign in step.inputs:
                events.append({"role":"stimulus","path":assign.var,"value":bindings.get(assign.param,assign.value),"frame":frame})
                need("stimulus" in directions.get(assign.var,{"stimulus"}),"native step attempts to write a declared output")
                citations=[claims[i] for i in basis.get("design_claims",[]) if claims[i]["field"] in INPUT]
                need(citations,"input operation or called function lacks an independent input condition")
                rules=[r for c in citations if (r:=domain(c["quote"])) and r["signal"]==assign.var]
                if rules:
                    value=bindings.get(assign.param,assign.value)
                    valid=False
                    for rule in rules:
                        try:
                            validate_value(rule,str(value),rule.get("unit"))
                        except ValueError:
                            continue
                        valid=True
                    need(valid,"native input outside its cited design domain")
            for action in step.actions:
                sub=action.name
                spec=validated["library"]["subroutines"][sub]
                child_steps=parser["build_steps"](spec,validated["constants"]["constants"])
                walk(child_steps,lib_basis.get(sub,{}),basis,dict(zip(parser["_param_names"](spec),action.args)))
            for check in step.checks:
                need("observation" in directions.get(check.var,{"observation"}),"native assertion reads a declared write-only interface")
                val=bindings.get(check.param,check.exp_value)
                guard(step,check,val,basis)
                events.append({"role":"observation","path":check.var,"value":val,"operator":check.op,"method":step.method,
                               "timeout":step.timeout,"watch_ms":step.watch_ms,"frame":frame})
    def guard(step,check,value,basis):
        cited=[claims[i] for i in basis.get("oracle_claims",[])]
        need(cited,"expanded native check lacks an independent design expectation")
        # Complete, unambiguous Japanese duration markers only; never treat a sample time as a deadline.
        for c in cited:
            quote=c["quote"]
            bounds=list(re.finditer(r"(?<![\d.])([0-9]+(?:\.[0-9]+)?)\s*(ms|ミリ秒|秒|s)\s*(以内(?:に)?|間(?:連続して|にわたり)?(?:維持|継続)|の間(?:維持|継続))",quote))
            if len(bounds)!=1 or check.var not in quote or any(x in quote for x in ("または","の場合を除","ではなく","でないとき")):
                continue
            n,unit,mode=bounds[0].groups()
            seconds=Decimal(n)/(1000 if unit in ("ms","ミリ秒") else 1)
            if mode.startswith("以内"):
                need(step.method=="reach" and Decimal(str(step.timeout))==seconds,
                     "native deadline contradicts the explicit design duration")
            else:
                need(step.method=="watch" and Decimal(str(step.watch_ms))==seconds*1000,
                     "native hold contradicts the explicit design duration")
        explicit=[literal({**c,"path":check.var},1) for c in cited]
        need(not any(explicit),"absolute design sample time is not a native deadline or hold; establish the schedule independently")
        # Prefix is a parser aid for timeless scalar clauses, never an invented timing instruction.
        known=[v for c in cited if (v:=literal({**c,"quote":"時刻 0 ms に "+c["quote"],"path":check.var},1))]
        if known:
            need(any(check.op==op[v["comparison"]] and isinstance(value,(int,float)) and
                     Decimal(str(value))==Decimal(v["value"]) for v in known),
                 "native comparator or expected value contradicts explicit independent design evidence")
    # Silver hoists explicit init calls and leaves marker steps behind. Check their real bodies too;
    # never accept a later call which hoisting would silently execute before an earlier stimulus/check.
    init_calls=validated["testcase"].get("pre_init",{}).get("init_subroutines",[])
    if init_calls:
        matched=[]; already_active=False
        for raw in native["steps"]:
            sub=raw.get("subroutine")
            if sub in init_calls:
                need(not already_active,"late initialization would change native step order")
                matched.append(sub)
                spec=validated["library"]["subroutines"][sub]
                walk(parser["build_steps"](spec,validated["constants"]["constants"]),lib_basis.get(sub,{}),by_no[raw["no"]],{})
            elif sub or any(x not in (None,"","-") for k in ("inputs","expecteds") for x in raw.get(k,[])):
                already_active=True
        need(matched==init_calls,"unmapped native initialization")
    walk(parsed,by_no,{}, {})
    return events


def validate(pkt,reply,snap):
    from app.services.ai.validators import validate_steps_doc
    need(pkt.get("schema")==NATIVE and pkt.get("packet_id")==digest({k:v for k,v in pkt.items() if k!="packet_id"}) and
         pkt.get("capture_sha256")==snap["sha256"],"packet identity or capture changed")
    target,=snap["target"]["items"]
    need((pkt.get("origin"),pkt.get("reference_project_id"),pkt.get("target_project_id"),pkt.get("item_id"),pkt.get("item_uuid"),
          pkt.get("version"),pkt.get("test_id")) == (snap["url"],snap["reference"]["project_id"],snap["target"]["project_id"],
          target["id"],target["uuid"],target["version"],target.get("test_id") or target.get("case_id")),
         "packet does not match captured project or immutable row identity")
    need(pkt.get("reference_structure")==structure(snap["reference"]) and
         not ({"reference_resources","reference_examples"} & set(pkt)), "reference material may supply only structure")
    need(set(reply)=={"packet_id","status","steps_doc","basis","gaps","resources"} and reply["packet_id"]==pkt["packet_id"],"foreign native response")
    need(isinstance(reply["gaps"],list) and all(isinstance(s,str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}",s)
                                               for s in reply["gaps"]),"invalid gap codes")
    suggested,evidence=proposals(pkt,reply)
    if reply["status"]=="BLOCKED":
        need(reply["gaps"] and reply["steps_doc"] is None and reply["basis"]==[],"a blocked response cannot write placeholders")
        return {"status":"MODEL_BLOCKED","gaps":reply["gaps"]},{},None
    need(reply["status"]=="NATIVE" and reply["gaps"]==[],"native response cannot carry unresolved semantic gaps")
    doc=entry(reply["steps_doc"])
    need(set(doc)==set(BLANK) and 1<=len(doc["steps"])<=2048 and all(len(doc[x])<=1024 for x in ("input_signals","expected_signals")), "do not introduce other actions or save blank native steps")
    for s in doc["steps"]:
        need(isinstance(s,dict) and type(s.get("no")) is int,"invalid native step")
    # Only verified target entries or independently proposed resources may enter the closure; the sample project is never a registry.
    missing,unknown,conflicts,used=_deps(doc,snap,suggested)
    need(all(k in used[sheet] for sheet,k in evidence),"do not introduce unrelated resources")
    report={"used":{k:sorted(v) for k,v in used.items()},"missing":{k:sorted(v) for k,v in missing.items()},
            "unknown":sorted(unknown),"conflicts":sorted(conflicts),"status":"BLOCKED_DEPENDENCIES"}
    if unknown or conflicts:
        return report,{},None
    t=catalog(snap["target"])
    prospective={k:[*t[k].values(),*missing[k].values()] for k in SHEETS}
    lib={lib_name(r):r for r in prospective["lib"]}
    by_no=check_basis(pkt,reply,doc,lib)
    independent_oracle_constants(doc,lib,evidence,pkt)
    lib_basis={}
    for (sheet,k),ev in evidence.items():
        if sheet=="lib":
            lib_basis[k]=check_basis(pkt,ev,entry(ev["values"]["lib_stb"]),lib,require_assertion=False)
    problems=validate_steps_doc(doc,known_paths=set(used["io"]),known_subs=set(lib))
    # A call-only outer document is legitimate if a reached routine actually performs checks.
    if not doc["input_signals"] and not doc["expected_signals"] and any(s.get("subroutine") in lib for s in doc["steps"]):
        problems=[s for s in problems if "至少要有一个信号" not in s]
    need(not problems,"native shape, argument or signal column validation failed")
    built=effective_doc(doc,prospective)
    events=scalar_guard(pkt,built,by_no,lib_basis,doc)
    gaps=linked_gate(pkt.get("semantic_handoff"),events,built["constants"]["constants"])
    if gaps:
        return dict(report,status="BLOCKED_SEMANTIC_LOWERING",gaps=gaps,live_execution="NOT_RUN"),{},None
    report.update(native_sha256=digest(doc),basis=reply["basis"],runtime_conversion="OFFLINE_ONLY",
                  live_execution="NOT_RUN",current_testability=pkt["current_testability"])
    plan={sheet:[{"key":name,"values":r, "evidence":{k:v for k,v in evidence[(sheet,name)].items() if k!="values"},
                  "origin":"LOCAL_QWEN_INDEPENDENT_DERIVATION"} for name,r in vals.items()] for sheet,vals in missing.items()}
    if any(missing.values()):
        return report,plan,None
    old=snap["target"]["items"][0]
    if entry(old.get("steps"))==doc:
        return dict(report,status="ALREADY_MATCHES"),{},None
    if entry(old.get("steps"))!=BLANK:
        return dict(report,status="EXISTING_NATIVE_STEPS_PROTECTED"),{},None
    return dict(report,status="READY_FOR_AUTHORIZED_CLI_WRITE"),{},{"version":old["version"],
            "changes":{"steps":json.dumps(doc,ensure_ascii=False,separators=(",",":"),allow_nan=False)}}


def check(args):
    snap=sealed(load(args.capture),SNAP)
    pkt,reply=load(args.packet),load(args.reply)
    result,plan,patch=validate(pkt,reply,snap)
    result.update(schema=READY,capture_sha256=snap["sha256"],origin=snap["url"],target_project_id=pkt["target_project_id"],
                  item_id=pkt["item_id"],item_uuid=pkt["item_uuid"],expected_version=pkt["version"],test_id=pkt["test_id"],
                  generator_verification="NOT_VERIFIED_BY_OFFLINE_CHECK")
    # Publication needs a fresh independently observed Pi receipt, never one claimed by the candidate.
    check_receipt(pkt,reply,result,args.receipt,args.prompt)
    if patch and result["generator_verification"]!="MATCHED_OPERATOR_WIRE_RECEIPT":
        patch=None
        result["status"]="NO_LOCAL_GENERATOR_RECEIPT"
    new_private(args.out)
    dump(args.out/"result.json",seal(result))
    if plan and args.plan_dependencies and result["generator_verification"]=="MATCHED_OPERATOR_WIRE_RECEIPT":
        dump(args.out/"dependencies.plan.json",seal({"schema":"sils-workflow.native-dependency-plan/1",
             "capture_sha256":snap["sha256"],"target_project_id":pkt["target_project_id"],"resources":plan,
             "disposition":"COMPARE_ONLY_NOT_AUTHORIZATION"}))
    if patch:
        dump(args.out/"steps.json",reply["steps_doc"])
        dump(args.out/"case.patch.json",patch)
    return {"status":result["status"],"case_patch":patch is not None,
            "missing":{k:len(v) for k,v in result.get("missing",{}).items()},"run":False}


def verify(args):
    pre,post=sealed(load(args.before),SNAP),sealed(load(args.after),SNAP)
    result=sealed(load(args.result),READY)
    need(result["status"]=="READY_FOR_AUTHORIZED_CLI_WRITE" and pre["sha256"]==result["capture_sha256"] and
         pre["target"].get("code")==post["target"].get("code") and
         pre["url"]==post["url"]==result["origin"] and pre["target"]["project_id"]==post["target"]["project_id"]==result["target_project_id"],
         "wrong write or readback scope")
    old,=pre["target"]["items"]
    new,=post["target"]["items"]
    ignore={"steps","version","updated_at","updated_by"}
    need(new["id"]==old["id"]==result["item_id"] and new["uuid"]==old["uuid"]==result["item_uuid"] and
         (old.get("test_id") or old.get("case_id"))==result["test_id"] and old["version"]==result["expected_version"] and
         new.get("version")==old["version"]+1 and digest(entry(new.get("steps")))==result["native_sha256"] and
         {k:v for k,v in old.items() if k not in ignore}=={k:v for k,v in new.items() if k not in ignore},
         "native readback, version or unrelated matrix fields differ")
    need(pre["target"]["resources"]==post["target"]["resources"] and pre["target"]["signals"]==post["target"]["signals"],
         "target dependencies changed; revalidate on this snapshot")
    return {"status":"VERIFIED_NATIVE_WRITE","project":result["target_project_id"],"item":result["item_id"],
            "version":new["version"],"run":False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="mode",required=True)
    cap=sub.add_parser("capture",help="Read-only: capture real native examples, target item, libraries, constants, I/O and dictionaries via silver-cli")
    cap.add_argument("--url",required=True)
    cap.add_argument("--reference-project",type=int,required=True)
    cap.add_argument("--reference-item",type=int,required=True,action="append")
    cap.add_argument("--target-project",type=int,required=True)
    cap.add_argument("--target-item",type=int,required=True)
    pack=sub.add_parser("pack",help="Prepare the exact private native prompt for local Pi/Qwen")
    for cmd,name in [(pack,"--capture"),(pack,"--design")]:
        cmd.add_argument(name,type=Path,required=True)
    pack.add_argument("--interface-manifest",type=Path,help="Independent current Build/interface artifact manifest; never derived from reference rows")
    pack.add_argument("--interface-root",type=Path)
    pack.add_argument("--matrix",type=Path,help="Original stage-2 matrix for a verified design with no platform ID")
    pack.add_argument("--deployed-sbs",type=Path,help="Reopen the current deployment member for a verified modified path")
    pack.add_argument("--modified-access",type=Path,help="Optional modified-access audit report to cross-check replay")
    pack.add_argument("--probe-receipt",type=Path,help="Optional sealed silver-probe receipt to cross-check replay")
    pack.add_argument("--field-handoff",type=Path,help="Canonical prepared field_handoff whose validation_id equals the captured test ID")
    pack.add_argument("--surface-handoff",type=Path,help="Directory holding the matched semantic.json and binding-needs.json from surface check")
    pack.add_argument("--surface-prompt",type=Path,help="Original byte-exact local Pi surface prompt, not a reserialization")
    chk=sub.add_parser("check",help="Validate a native reply; emit only an authorized-version CAS call body")
    for n in ("--capture","--packet","--reply"):
        chk.add_argument(n,type=Path,required=True)
    chk.add_argument("--receipt",type=Path)
    chk.add_argument("--prompt",type=Path)
    chk.add_argument("--plan-dependencies",action="store_true",help="Output the exact missing resource comparison, never write resources")
    for cmd in (cap,pack,chk):
        cmd.add_argument("--out",type=Path,required=True)
    vr=sub.add_parser("verify",help="Check a fresh, independent captured readback with unchanged other fields")
    for n in ("--before","--after","--result"):
        vr.add_argument(n,type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        print(json.dumps({"capture":capture,"pack":packet,"check":check,"verify":verify}[args.mode](args),sort_keys=True))
    except (OSError,ValueError,TypeError,KeyError,RecursionError,ImportError,subprocess.SubprocessError) as exc:
        # Unknown server rows, private model content, raw source and subprocess outputs must not enter shared logs.
        message=str(exc) if isinstance(exc,NativeCheckError) else type(exc).__name__
        parser.exit(1,f"sils-native: {message}\n")


if __name__=="__main__":
    main()
