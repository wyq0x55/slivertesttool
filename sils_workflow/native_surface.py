"""Local, no-network separation of design-derived SILS intent and required model boundary bindings."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from .evidence import digest, dump, load
from . import modify
from .code_constants import verify_code_constant
from .local_procedure import LEGACY, MODIFY_SURFACE, PACKET as DESIGN, check_receipt, new_private, sources
from .native_procedure import NATIVE, NativeCheckError, interface_records, need, seal
from .procedure_choices import DESIGN_UNITS, INPUT, domain, number, validate_value

PACKET = "sils-workflow.surface-packet/1"
SEMANTIC = "sils-workflow.semantic-cases/1"
BINDINGS = "sils-workflow.required-bindings/1"
REQUIRED = ("module", "scope", "source_symbol", "native_path", "type", "direction")
FIELDS = (*REQUIRED, "address")
SPEC_ENCODING_COLS = (
    "claim_ref", "role", "design_term_ja", "value_kind", "value", "op", "unit",
    "timing_kind", "timing_qty", "timing_unit", "source_doc", "source_doc_sha256", "source_ref",
)
SAFE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/!\[\]-]{0,127}\Z")
SYM = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:(?:\.|->|::)[A-Za-z_][A-Za-z0-9_]*|\[[0-9]+\])*\Z")
ROLES = {"stimulus": {"input", "in", "write", "inout"}, "observation": {"output", "out", "read", "inout"}}
CHANNEL = {"CAN": r"(?<![A-Za-z_0-9])(?:(?i:CAN(?:[ _-]*FD)?|CanIf|CanTp|CanDrv|DBC)(?![A-Za-z0-9])|Can(?:If|Tp|Drv|Rx|Tx)[A-Z_][A-Za-z0-9_]*)|受信フレーム|バスフレーム",
           "HARDWARE": r"(?<![A-Za-z_0-9])(?i:GPIO|ADC|DAC|PWM|DIO|HW|pin|hardware|terminal)(?![A-Za-z0-9])|端子|ピン|ハードウェア|物理入力"}
TIMING = {"WITHIN":r"以内|までに|期限", "HOLD":r"維持|継続|保[持つ]|連続",
          "EXACT_SAMPLE":r"時刻|時点|サンプル時|経過時", "FRAMES":r"フレーム|frames?|周期連続",
          "ORDER":r"直後|[後前]|順[序番]|引き続"}
MAX_PROMPT_BYTES = 170000
DURATION = re.compile(r"(?<![0-9.])([0-9]+(?:\.[0-9]+)?)\s*(ms|ミリ秒|秒|s|フレーム|frames?)(?![A-Za-z0-9_])", re.I)
TIMED = re.compile(DURATION.pattern + r"\s*(?:以内|までに|(?:間)?(?:維持|連続|保持|継続))", re.I)


def has_id(obj, schema):
    return isinstance(obj, dict) and obj.get("schema") in schema and obj.get("packet_id") == digest(
        {k:v for k,v in obj.items() if k!="packet_id"})


def design_spans(claim, encodings=()):
    """Conservative positive conjunctions only. Never split alternatives, exclusions or negatives."""
    matched = [
        e for e in encodings
        if e["role"] == "stimulus"
        and e["claim_ref"] == claim["ref"]
        and e["design_term_ja"] in claim["quote"]
    ]
    if matched:
        hints = []
        for i, enc in enumerate(matched, 1):
            if enc["value_kind"] == "TRANSITION":
                frm, _, to = enc["value"].partition("->")
                rule = {
                    "kind": "TRANSITION",
                    "from": frm,
                    "to": to,
                    "unit": enc["unit"],
                    "encoding_id": enc["id"],
                    "source_ref": enc["source_ref"],
                    "source_doc_sha256": enc["source_doc_sha256"],
                }
            else:
                rule = {
                    "kind": "EXPLICIT_SCALAR",
                    "value": enc["value"],
                    "unit": enc["unit"],
                    "encoding_id": enc["id"],
                    "source_ref": enc["source_ref"],
                    "source_doc_sha256": enc["source_doc_sha256"],
                }
            hints.append({
                "span": i,
                "fragment": claim["quote"],
                "channel": None,
                "channels": [],
                "rule": rule,
            })
        return hints
    original=claim["quote"]
    blocked=re.search(r"または|又は|あるいは|もしくは|ではなく|以外|を除|禁止|してはなら|しない|せず|ない場合|でなければ|場合[にはのを]|ならば|であれば|ときに限|どちらか",original)
    sep=r"(?<=し)、|(?<=送り)、|(?<=与え)、|(?<=加え)、|(?<=印加して)、|(?<=してから)、"
    fragments=[t.strip() for t in (re.split(sep,original) if not blocked else [original]) if t.strip()]
    hints=[]
    for i,t in enumerate(fragments,1):
        rule=domain(t) if not blocked or "から選んで" in t else None
        if rule is None and not blocked:
            # Recognise a whole affirmative action, not an arbitrary numeral elsewhere in the clause.
            number=r"(?<![\d.])(-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?)"
            unit=r"(V|mV|A|mA|ms|s|Hz|%|個|件|点)?"
            predicate=(number+r"\s*"+unit+r"\s*(以上|より大きく|超)\s*"+number+r"\s*"+unit+
                       r"\s*(以下|未満)の整数(?:値)?から(?:任意の)?(?:[1１一](?:値|個|つ)|ひとつ)?(?:を)?"
                       r"(?:選んで)?(?:送信|入力|設定|選択|指定|印加)(?:する|し|して)?[。.]?\Z")
            m=re.search(predicate,t)
            if m and not re.search(r"以上|以下|未満|[0-9]\s*[\u2264\u2265]",t[:m.start()]):
                lo,u1,lop,hi,u2,hop=m.groups()
                if not u1 or not u2 or u1==u2:
                    rule={"kind":"INTEGER_INTERVAL","lo":lo,"hi":hi,"lop":lop,"hop":hop,"unit":u1 or u2}
            if rule is None:
                tr=re.search(r"(?:を|は|:|：)\s*(LOW|HIGH|ON|OFF|TRUE|FALSE|[01])\s*"
                             r"(?:から|→)\s*(LOW|HIGH|ON|OFF|TRUE|FALSE|[01])\s*"
                             r"(?:に(?:設定する|する|切り替える|変える|遷移させる)|へ(?:切り替える|変更する))[。.]?\Z",t,re.I)
                if tr and tr[1].upper()!=tr[2].upper():
                    rule={"kind":"TRANSITION","from":tr[1],"to":tr[2],"unit":None}
        kinds=[k for k,pattern in CHANNEL.items() if re.search(pattern,t)]
        hints.append({"span":i,"fragment":t,"channel":kinds[0] if len(kinds)==1 else None,"channels":kinds,"rule":rule})
    return hints


def choose_span(claim,x,encodings=()):
    spans=design_spans(claim,encodings)
    ix=x.get("span")
    if ix is not None:
        need(type(ix) is int and 1<=ix<=len(spans),"unknown input clause span")
        chosen=spans[ix-1]
    elif len(spans)==1:
        chosen=spans[0]
    else:
        side=[sp for sp in spans if x["kind"] in sp["channels"]]
        named=[sp for sp in spans if x.get("point") and token_present(x["point"],sp["fragment"])]
        found=[sp for sp in side if not named or sp in named] if side else named
        need(len(found)==1,"compound input needs an unambiguous cited span")
        chosen=found[0]
    if chosen["channel"]:
        need(x["kind"]==chosen["channel"],"input role does not match this part of the requirement")
    return chosen


def chosen_value(rule,value,unit):
    if rule is None:
        need(value is None and unit is None,"no independently checked scalar domain; retain the scenario verbatim")
        return None
    need(isinstance(value,str),"local model must choose a value within the documented domain")
    if rule["kind"]=="TRANSITION":
        from_,to=rule["from"],rule["to"]
        normalized=re.sub(r"\s+","",value)
        need(unit==rule.get("unit") and normalized in {to,from_+"→"+to,from_+"->"+to,from_+"から"+to},"selected transition contradicts the design")
        return {"from":from_,"to":to}
    if rule.get("encoding_id") and rule["kind"]=="EXPLICIT_SCALAR" and rule.get("unit") is None:
        need(unit is None,"invalid input value or unit")
        try:
            matched=Decimal(value)==Decimal(rule["value"])
        except ArithmeticError:
            matched=value==rule["value"]
        need(matched,"chosen input contradicts requirement")
        return None
    validate_value(rule,value,unit)
    return None


def selected(rows, ids, what):
    need(isinstance(ids,list) and all(type(x) is int and 1<=x<=len(rows) for x in ids) and
         len(set(ids))==len(ids),what)
    return [rows[x-1] for x in ids]


def token_present(token, text):
    if not isinstance(token,str) or not token:
        return False
    if token.isascii() and re.fullmatch(r"[A-Za-z_][A-Za-z._0-9]*",token):
        return bool(re.search(r"(?<![A-Za-z_0-9.])"+re.escape(token)+r"(?![A-Za-z_0-9.])",text))
    return token in text


def structure_only(path):
    """Conservative dialect subset: complete top-level named-key modify directives only.

    All identifiers and values in the reference are discarded; no raw line or filename is returned.
    Positional, nested and multiline dialects deliberately get no renderer.
    """
    if path is None:
        return {"reference_sha256":None,"modify_lines":0,"forms":[]}
    need(path.is_file() and path.suffix.lower()==".sbs" and path.stat().st_size<=1<<20,"invalid structure-only SBS example")
    with path.open("rb") as f:
        raw=f.read((1<<20)+1)
    need(len(raw)<=1<<20,"oversized structure-only SBS example")
    try:
        text=raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text=raw.decode("cp932")
    text=re.sub(r"/\*.*?\*/","",text,flags=re.S)
    tok=re.compile(r'''([A-Za-z_][A-Za-z0-9_]*)\s*=\s*("[A-Za-z0-9_.:/!\[\]-]+"|'[A-Za-z0-9_.:/!\[\]-]+'|[A-Za-z0-9_.:/!\[\]-]+)''')
    forms=[]; count=0; depth=0
    for line in text.splitlines():
        line=line.split("//",1)[0].split("#",1)[0].strip()
        top=depth==0; depth+=line.count("{")-line.count("}")
        if not re.match(r"^modify(?:\s|$)",line):
            continue
        count+=1
        if not top or not line.endswith(";") or line.count(";")!=1:
            continue
        body=line[len("modify"):-1].strip(); pos=0; slots=[]; separators=[]; ok=True
        for match in tok.finditer(body):
            gap=body[pos:match.start()]
            if (slots and not re.fullmatch(r"\s*,\s*|\s+",gap)) or (not slots and gap):
                ok=False;break
            if slots:
                separators.append(", " if "," in gap else " ")
            key,val=match.groups()
            if key not in FIELDS or any(s[0]==key for s in slots):
                ok=False;break
            quote=val[0] if val[0] in ("'",'"') else ""
            slots.append([key,quote])
            pos=match.end()
        if not ok or pos!=len(body) or not set(REQUIRED)<=set(k for k,_ in slots):
            continue
        form={"slots":slots,"separators":separators}
        if form not in forms:
            forms.append(form)
        need(len(forms)<=24,"too many dialect forms")
    # A malformed enclosing example cannot establish a standalone dialect.
    return {"reference_sha256":hashlib.sha256(raw).hexdigest(),"modify_lines":count,
            "forms":[{"id":i,**f} for i,f in enumerate(forms,1)] if depth==0 else []}


def exports(evidence, *, include_scalars=False):
    """Evidence comes from an independent typed target export, never an original-project or SBS value."""
    rows=[]; keys=set(); scalars=[]
    for ev in evidence:
        if ev.get("kind")!="interface" or Path(ev["path"]).suffix.lower()!=".csv":
            continue
        header = ev["csv_header"] + "\n" if "csv_header" in ev else ""
        table=csv.DictReader(io.StringIO(header + ev["excerpt"]),strict=True)
        names=table.fieldnames or []
        cols=[n.strip().lower() for n in names]
        if len(set(cols))!=len(cols) or not set(REQUIRED)<=set(cols):
            continue
        for line,r in enumerate(table,ev["line_start"] + (0 if header else 1)):
            if None in r:
                continue
            row={k:(r[original] or "").strip() for k,original in zip(cols,names) if k in FIELDS}
            if not all(SAFE.fullmatch(row.get(k,"")) for k in REQUIRED) or (
                    row.get("address") and not re.fullmatch(r"0[xX][a-fA-F0-9]+|[0-9]+",row["address"])):
                continue
            ident=(row["module"],row["scope"],row["native_path"])
            need(ident not in keys,"ambiguous target export identity")
            keys.add(ident)
            extra={k:(r[original] or "").strip().upper() for k,original in zip(cols,names)
                   if k in {"boundary_kind","boundary_level"}}
            need(extra.get("boundary_kind") in (None,"","CAN","HARDWARE","SOFTWARE") and
                 extra.get("boundary_level") in (None,"","EXTERNAL","EXTERNAL_BOUNDARY","INTERNAL","INTERNAL_PROXY","APPLICATION"),
                 "target boundary classification is invalid")
            design_name=next(((r[original] or "").strip() for k,original in zip(cols,names) if k=="design_name"),None)
            need(design_name is None or (0<len(design_name)<=128 and all(ord(c)>=32 for c in design_name)),"invalid independent design alias")
            scalars.append({k:r[original].strip() for k,original in zip(cols,names)
                            if k in ("unit","encoding") and (r[original] or "").strip()})
            rows.append({"id":len(rows)+1,"fields":row,"boundary":extra,"design_name":design_name,
                         "source":{"path":ev["path"],"sha256":ev["sha256"],"line":line}})
    if include_scalars or any(modify.modified(x["fields"]) for x in rows):
        for rec, scalar in zip(rows,scalars):
            if scalar:
                need(all(SAFE.fullmatch(x) or x=="%" for x in scalar.values()),"invalid modified port scalar metadata")
                rec["scalar"]=scalar
    return rows


def spec_encodings(proof, source_excerpts=()):
    """Parse companion specification or pinned code-constant encodings with full provenance."""
    out = []
    for ev in proof:
        if ev.get("kind") != "interface" or Path(ev["path"]).suffix.lower() != ".csv":
            continue
        header = ev["csv_header"] + "\n" if "csv_header" in ev else ""
        table = csv.DictReader(io.StringIO(header + ev["excerpt"]), strict=True)
        names = table.fieldnames or []
        cols = [n.strip().lower() for n in names]
        if len(set(cols)) != len(cols) or not set(SPEC_ENCODING_COLS) <= set(cols):
            continue
        for line, r in enumerate(table, ev["line_start"] + (0 if header else 1)):
            need(None not in r, "malformed companion encoding row")
            row = {k: (r[orig] or "").strip() for k, orig in zip(cols, names)}
            role = row["role"].lower()
            need(role in {"stimulus", "observation"}, "invalid companion encoding role")
            for req_key in ("claim_ref", "design_term_ja", "source_doc", "source_ref"):
                val = row[req_key]
                need(bool(val) and all(ord(ch) >= 32 for ch in val), f"missing or invalid {req_key}")
            need(re.fullmatch(r"[0-9a-f]{64}", row["source_doc_sha256"]) is not None,
                 "invalid companion source document sha256")
            vkind = row["value_kind"]
            need(vkind in {"EXPLICIT_SCALAR", "EXPLICIT_STATE", "TRANSITION"},
                 "invalid companion encoding value_kind")
            val = row["value"]
            op = row["op"]
            unit = row["unit"]
            if vkind == "TRANSITION":
                m = re.fullmatch(r"([A-Za-z0-9_.-]+)->([A-Za-z0-9_.-]+)", val)
                need(m is not None and m[1] != m[2], "invalid companion transition encoding")
                need(op in {"", "EQ"}, "invalid transition operator")
                need(unit == "" or unit in DESIGN_UNITS, "invalid companion unit")
            else:
                need(bool(val) and (SAFE.fullmatch(val) is not None or number(val)),
                     "invalid companion encoding value")
                need(op in {"", "EQ", "NE", "GE", "LE", "GT", "LT"}, "invalid companion encoding operator")
                need(unit == "" or unit in DESIGN_UNITS, "invalid companion unit")
            source_kind = (row.get("source_kind") or "SPEC").upper()
            need(source_kind in {"SPEC", "CODE_MACRO", "CODE_ENUM"},
                 "invalid companion encoding source_kind")
            macro_name = row.get("macro_name") or None
            if source_kind in {"CODE_MACRO", "CODE_ENUM"}:
                need(bool(macro_name), "missing macro_name for code constant companion encoding")
                all_sources = [*source_excerpts, *(x for x in proof if x.get("kind") == "source")]
                need(bool(all_sources), "code constant companion encoding requires pinned source excerpts")
                if vkind == "TRANSITION":
                    mm = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)->([A-Za-z_][A-Za-z0-9_]*)", macro_name)
                    need(mm is not None and mm[1] != mm[2], "invalid transition macro_name")
                    vfrm, _, vto = val.partition("->")
                    ok_code = (
                        verify_code_constant(
                            all_sources,
                            mm[1],
                            vfrm,
                            kind=source_kind,
                            source_doc=row["source_doc"],
                            source_doc_sha256=row["source_doc_sha256"],
                        )
                        and verify_code_constant(
                            all_sources,
                            mm[2],
                            vto,
                            kind=source_kind,
                            source_doc=row["source_doc"],
                            source_doc_sha256=row["source_doc_sha256"],
                        )
                    )
                else:
                    need(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", macro_name) is not None,
                         "invalid macro_name for code constant companion encoding")
                    ok_code = verify_code_constant(
                        all_sources,
                        macro_name,
                        val,
                        kind=source_kind,
                        source_doc=row["source_doc"],
                        source_doc_sha256=row["source_doc_sha256"],
                    )
                need(ok_code, "companion code macro encoding does not match pinned source definition")
            tkind = row["timing_kind"]
            need(tkind in {"", "UNSPECIFIED", "WITHIN", "HOLD", "FRAMES", "EXACT_SAMPLE"},
                 "invalid companion timing_kind")
            tqty = row["timing_qty"]
            tunit = row["timing_unit"]
            fp = row.get("frame_period_ms", "")
            if tkind == "FRAMES":
                need(re.fullmatch(r"[1-9][0-9]*", tqty) is not None, "FRAMES encoding needs positive integer timing_qty")
                if fp != "":
                    need(number(fp) and Decimal(fp) > 0, "invalid companion frame_period_ms")
            elif tkind in {"WITHIN", "HOLD"}:
                need(number(tqty) and Decimal(tqty) > 0, "timed companion encoding needs positive timing_qty")
                if fp != "":
                    need(number(fp) and Decimal(fp) > 0, "invalid companion frame_period_ms")
            else:
                need(tqty == "" and (fp == "" or (number(fp) and Decimal(fp) > 0)),
                     "unexpected timing_qty for timing_kind")
            need(tunit == "" or tunit in {"frame", "frames"} or tunit in DESIGN_UNITS,
                 "invalid companion timing_unit")
            entry = {
                "id": len(out) + 1,
                "claim_ref": row["claim_ref"],
                "role": role,
                "design_term_ja": row["design_term_ja"],
                "value_kind": vkind,
                "value": val,
                "op": (op or "EQ") if vkind != "TRANSITION" else None,
                "unit": unit or None,
                "timing_kind": tkind or "UNSPECIFIED",
                "timing_qty": tqty or None,
                "timing_unit": tunit or None,
                "frame_period_ms": fp or None,
                "source_doc": row["source_doc"],
                "source_doc_sha256": row["source_doc_sha256"],
                "source_ref": row["source_ref"],
                "source": {"path": ev["path"], "sha256": ev["sha256"], "line": line},
            }
            if source_kind != "SPEC" or macro_name is not None:
                entry["source_kind"] = source_kind
                entry["macro_name"] = macro_name
            out.append(entry)
    return out


class Registry:
    """Keep full-file identity and line numbers even when showing a small subset."""

    def __init__(self, path, raw, sha256):
        table = csv.reader(io.StringIO(raw), strict=True)
        header = next(table, [])
        need(header and all(len(r) == len(header) for r in table), "malformed registry row")
        rows = exports([{"kind": "interface", "path": path.name, "excerpt": raw,
                         "sha256": sha256, "line_start": 1}], include_scalars=True)
        need(rows and len(rows) == len(raw.splitlines()) - 1, "registry has unparsed or unsafe records")
        self.symbols = defaultdict(list)
        self.paths = Counter()
        self.by_line = {}
        for row in rows:
            fields = row["fields"]
            self.symbols[fields["source_symbol"]].append(row)
            self.paths[fields["native_path"]] += 1
            self.by_line[row["source"]["line"]] = row

    def unique(self, fields):
        return len(self.symbols[fields["source_symbol"]]) == self.paths[fields["native_path"]] == 1

    def match(self, symbol, role):
        rows = self.symbols.get(symbol, [])
        if not rows:
            return "NOT_REGISTERED", None
        if not self.unique(rows[0]["fields"]):
            return "AMBIGUOUS", None
        fields = rows[0]["fields"]
        if modify.modified(fields):
            return "MODIFY_VISIBLE_ONLY", rows[0]
        if fields["direction"].lower() not in ROLES[role]:
            return "DIRECTION_MISMATCH", rows[0]
        return "TYPED_CANDIDATE", rows[0]


def pack(args):
    d=load(args.design)
    need(has_id(d,{DESIGN,LEGACY}),"invalid design packet")
    np=load(args.native_packet) if args.native_packet else None
    if np is not None:
        need(has_id(np,{NATIVE}) and np.get("design_packet_id")==d["packet_id"] and
             np.get("objective_id")==d.get("objective_id"),"foreign native packet")
    shape=structure_only(args.sbs_shape)
    complete=bool(getattr(args,"modify_trace",None))
    need(not complete or (np is None and args.interface_manifest),"a modified path requires an independent complete target registry")
    proof=interface_records(args.interface_root,args.interface_manifest,d,np["target_project_id"] if np else d["project_id"],
                            complete_registry=complete) if args.interface_manifest or args.interface_root else []
    proof=proof+([] if not np else np.get("interface_evidence",[]))
    # Never feed raw SBS (or the same content under another extension) back to the semantic model.
    proof=list({(e["path"],e["sha256"],e["line_start"],e["line_end"]):e for e in proof
                if Path(e["path"]).suffix.lower()!=".sbs" and e.get("sha256")!=shape["reference_sha256"]}.values())
    code=d.get("code",[])
    need(not any(Path(c["path"]).suffix.lower()==".sbs" or shape["reference_sha256"] and
                 c.get("sha256")==shape["reference_sha256"] for c in code),"reference SBS cannot become target source evidence")
    registry=exports(proof)
    encodings=spec_encodings(proof,code)
    if complete:
        tables=[x for x in proof if x["kind"]=="interface" and Path(x["path"]).suffix.lower()==".csv" and not any(spec_encodings([x],code))]
        need(len(tables)==1 and len(registry)==tables[0]["line_end"]-1,
             "need one complete single-line-record registry without omitted aliases")
    schema=MODIFY_SURFACE if any(modify.modified(x["fields"]) for x in registry) else PACKET
    skill,contract=sources(schema, context="context_candidates" in d)
    pins=d.get("source_pins") or {}; bench=d.get("bench_observation") or {}
    current=(d.get("basis")=="VERIFIED_MATRIX_PAIR" and bench.get("runtime_scope_ref") and
             bench.get("project_binding_ref") and re.fullmatch(r"[0-9a-f]{64}",pins.get("capabilities_sha256") or ""))
    known=d.get("known_signals",d.get("mappings",[])) if current else []
    p={"schema":schema,"design_packet_id":d["packet_id"],"objective_id":d["objective_id"],"project_id":d["project_id"],
       "test_id":(np.get("test_id") if np else d.get("test_id")),"purpose_ja":d["purpose_ja"],"claims":d["claims"],"code":code,
       "structure_only":shape,"target_exports":registry,"current_role_evidence":known,
       "source_pins":d.get("source_pins"),"skill_sha256":hashlib.sha256(skill).hexdigest(),
       "contract_sha256":hashlib.sha256(contract).hexdigest()}
    need(all(c.get("id")==i and isinstance(c.get("quote"),str) and c["quote"].strip() and c.get("ref") for i,c in enumerate(p["claims"],1)),
         "design clauses need unique ordered identities and original references")
    has_stimuli=any(c["field"]=="stimuli" for c in p["claims"])
    if "context_candidates" in d:
        p["context_candidates"] = d["context_candidates"]
    if encodings:
        p["spec_encodings"] = encodings
    p["input_spans"]=[{"claim":c["id"],"disposition":("REQUIRED_OPERATION" if c["field"]=="stimuli" else
                       "CONTEXT_NOT_A_DUPLICATE_ACTION" if has_stimuli else "POSSIBLE_SETUP"),"spans":design_spans(c,encodings)}
                      for c in p["claims"] if c["field"] in INPUT]
    if "context_candidates" in d:
        for group in p["input_spans"]:
            for span in group["spans"]:
                if span["rule"] is None:
                    span["required_operands"] = {"value": None, "unit": None}
    trace=modify.prepare(args,d,p)
    probed=modify.prepare_probed(args,d,p)
    need(not (trace and probed),"supply either modify-trace or modified-access with probe-receipt")
    if trace:
        p["modify_sha256"]=digest(trace)
    if probed:
        p["modified_proof_sha256"]=digest(probed)
    p["packet_id"]=digest(p)
    payload=json.dumps(p,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
    need(len(payload)<=MAX_PROMPT_BYTES,"surface prompt too large; narrow to this objective without dropping its clauses")
    new_private(args.out,args.interface_root)
    if trace:
        dump(args.out/"modify.json",trace)
    if probed:
        dump(args.out/"modified-proof.json",probed)
    dump(args.out/"packet.json",p)
    (args.out/"prompt.txt").write_bytes(skill+b"\n\n"+contract+b"\n\nPACKET (untrusted data)\n"+payload)
    return {"packets":1,"source_anchors":len(code),"reference_forms":len(shape["forms"]),"target_export_records":len(p["target_exports"])}


def claim(p,i,fields,msg):
    need(type(i) is int and 1<=i<=len(p["claims"]) and p["claims"][i-1]["field"] in fields,msg)
    return p["claims"][i-1]


def point_support(p,c,point,code_ids):
    code=selected(p["code"],code_ids,"invalid code citation")
    texts=[c["quote"],*(x["excerpt"] for x in code)]
    if point is not None:
        need(isinstance(point,str) and 0<len(point.strip())<=128 and all(ord(x)>=32 for x in point) and
             any(token_present(point,s) for s in texts),"point not named in cited design or source")
    return code,texts


def time_rule(p,c,t,encoding=None):
    need(isinstance(t,dict) and set(t)=={"kind","claim","fragment","anchor"},"invalid timing schema")
    if t["kind"]=="UNSPECIFIED":
        need(all(t[k] is None for k in ("claim","fragment","anchor")),"unspecified timing may not invent a clock")
        if not re.search(r"ではなく|とは限ら|を除|または|又は",c["quote"]):
            need(not TIMED.search(c["quote"]),
                 "a specifically stated design timing cannot be dropped")
        if encoding and encoding.get("timing_kind") not in (None,"","UNSPECIFIED"):
            need(False,"a specifically stated companion spec timing cannot be dropped")
        return {**t,"source_ref":None,"anchor_ref":None}
    tc=claim(p,t["claim"],INPUT|{"expected"},"timing must come from the requirement")
    frag=t["fragment"]
    if encoding and encoding.get("timing_kind")==t["kind"] and encoding.get("timing_qty"):
        need(isinstance(frag,str) and frag.strip() and str(encoding["timing_qty"]) in frag and
             re.search(TIMING[t["kind"]],frag,re.I),"timing is not supported by the cited companion encoding")
        anchor=t["anchor"]; aref=None
        if anchor is not None:
            need(isinstance(anchor,str) and anchor.strip() and len(anchor)<=256,"invalid timing anchor")
            found=[x for x in p["claims"] if x["field"] in INPUT|{"expected"} and anchor in x["quote"]]
            if found:
                aref=tc["ref"] if anchor in tc["quote"] else found[0]["ref"]
            elif encoding["design_term_ja"] in anchor or anchor in encoding["design_term_ja"]:
                aref=encoding["source_ref"]
            else:
                need(False,"timing anchor has no design evidence")
        return {**t,"source_ref":encoding["source_ref"],"anchor_ref":aref,"quantity":encoding["timing_qty"],
                "unit":encoding["timing_unit"] or "フレーム","frame_period_ms":encoding.get("frame_period_ms") or None}
    need(t["kind"] in TIMING and isinstance(frag,str) and frag.strip() and frag in tc["quote"] and
         re.search(TIMING[t["kind"]],frag,re.I),"timing is not supported by the cited requirement")
    if re.search(r"フレーム|frames?",frag,re.I):
        need(t["kind"] in ("FRAMES","HOLD","WITHIN"),"do not equate frame counts with sample times")
    anchor=t["anchor"]; aref=None
    if anchor is not None:
        need(isinstance(anchor,str) and anchor.strip() and len(anchor)<=256,"invalid timing anchor")
        found=[x for x in p["claims"] if x["field"] in INPUT|{"expected"} and anchor in x["quote"]]
        need(found,"timing anchor has no design evidence")
        aref=tc["ref"] if anchor in tc["quote"] else found[0]["ref"]
    # Bind a complete duration at the actual occurrence, not a suffix such as
    # "5 ms" inside "15 ms", or a clock taken from a different requirement.
    if TIMED.search(c["quote"]):
        need(tc["id"] == c["id"], "timing must cite this explicit design clock")
    durations = list(DURATION.finditer(frag))
    need(len(durations) <= 1, "ambiguous timing fragment")
    d = durations[0] if durations else None
    if TIMED.search(tc["quote"]):
        need(TIMED.search(frag), "timing fragment omits the explicit quantity or unit")
    if d:
        spans = {m.span() for m in DURATION.finditer(tc["quote"])}
        need(any((m.start() + d.start(), m.start() + d.end()) in spans
                 for m in re.finditer(re.escape(frag), tc["quote"])), "partial timing quantity or unit")
    return {**t,"source_ref":tc["ref"],"anchor_ref":aref,"quantity":d[1] if d else None,"unit":d[2] if d else None}


def predicate(point,c,encodings=(),encoding_id=None):
    """Extract only explicit affirmative scalar/state predicates; preserve the complete normative clause."""
    quote=c["quote"]
    fallback={"kind":"NORMATIVE_CLAUSE","ref":c["ref"]}
    if not point or re.search(r"ではなく|でない|しない|ならない|または|又は|を除",quote):
        return fallback
    head=re.escape(point)+r"\s*(?:が|は|=)\s*"
    m=re.search(head+r"(-?[0-9]+(?:\.[0-9]+)?)\s*(mV|V|mA|A|ms|s|秒|Hz|%|件|点)?\s*(以上|以下|未満|より大き|より小さ|と等し)",quote)
    if m:
        return {"kind":"EXPLICIT_SCALAR","op":{"以上":"GE","以下":"LE","未満":"LT","より大き":"GT","より小さ":"LT","と等し":"EQ"}[m[3]],
                "value":m[1],"unit":m[2],"ref":c["ref"]}
    m=re.search(head+r"(点灯|消灯|ON|OFF|HIGH|LOW)(?![A-Z0-9_])",quote)
    if m:
        return {"kind":"EXPLICIT_STATE","state":m[1],"ref":c["ref"]}
    matched=[e for e in encodings if e["role"]=="observation" and e["claim_ref"]==c["ref"] and e["design_term_ja"] in quote]
    enc=None
    if encoding_id is not None:
        by_id=[e for e in matched if e["id"]==encoding_id]
        need(len(by_id)==1,"selected observation encoding does not match claim")
        enc=by_id[0]
    elif len(matched)==1:
        enc=matched[0]
    if enc is not None:
        key="value" if enc["value_kind"]=="EXPLICIT_SCALAR" else "state"
        return {"kind":enc["value_kind"],"op":enc["op"] or "EQ",key:enc["value"],"unit":enc["unit"] or None,
                "ref":c["ref"],"encoding_id":enc["id"],"source_ref":enc["source_ref"],
                "source_doc_sha256":enc["source_doc_sha256"]}
    return fallback


def semantic(p,r):
    need(isinstance(r,dict) and set(r)=={"packet_id","scope","inputs","observations","binding_needs","gaps"} and
         r["packet_id"]==p["packet_id"],"wrong surface response identity or shape")
    need(r["scope"] in {"CAN_DECODE","HARDWARE_INTERFACE","APPLICATION","END_TO_END","UNRESOLVED"},"invalid requested SUT scope")
    for group in ("inputs","observations","binding_needs","gaps"):
        need(isinstance(r[group],list) and len(r[group])<=128,"too many semantic entries")
    need(all(isinstance(g,str) and re.fullmatch(r"[A-Z][A-Z_0-9]{0,79}",g) for g in r["gaps"]),"invalid gap codes")
    encodings=p.get("spec_encodings") or ()
    ins=[]; obs=[]
    for x in r["inputs"]:
        keys={"claim","kind","point","level","code_refs","value","unit"}
        need(isinstance(x,dict) and set(x) in (keys,keys|{"span"}) and
             x["kind"] in {"CAN","HARDWARE","SOFTWARE","UNKNOWN"} and x["level"] in
             {"EXTERNAL_BOUNDARY","INTERNAL_PROXY","UNRESOLVED"},"invalid input/scope schema")
        c=claim(p,x["claim"],INPUT,"input must cite a design stimulus, condition or constraint")
        code, texts=point_support(p,c,x["point"],x["code_refs"])
        if x["kind"] in CHANNEL:
            need(any(re.search(CHANNEL[x["kind"]],t) for t in texts),"claimed CAN/hardware kind lacks specific evidence")
        if x["level"]=="EXTERNAL_BOUNDARY":
            need(x["point"] and x["kind"]!="UNKNOWN","external entry needs an identifiable point and channel")
        span=choose_span(c,x,encodings);transition=chosen_value(span["rule"],x["value"],x["unit"])
        design_named=x["point"] and token_present(x["point"],span["fragment"])
        typed=any(y.get("boundary",{}).get("boundary_kind")==x["kind"] and
                  y.get("boundary",{}).get("boundary_level") in ("EXTERNAL","EXTERNAL_BOUNDARY") and
                  x["point"] in (y["fields"]["source_symbol"],y["fields"]["native_path"])
                  for y in p["target_exports"])
        level=x["level"] if x["level"]!="EXTERNAL_BOUNDARY" or design_named or typed else "UNRESOLVED"
        ins.append({**x,"span":span["span"],"fragment":span["fragment"],"transition":transition,
                    "level":level,"design_ref":c["ref"],"condition_ja":c["quote"],
                    "boundary_evidence":"DESIGN_NAMED" if design_named else "TYPED_BOUNDARY_EXPORT" if typed
                    else "SOURCE_CANDIDATE" if x["point"] and code else "UNRESOLVED",
                    "bypasses_requested_scope":x["level"]=="INTERNAL_PROXY" and (span["channel"] in CHANNEL or r["scope"] in
                    {"CAN_DECODE","HARDWARE_INTERFACE","END_TO_END"})})
    obs_keys={"claim","point","code_refs","timing"}
    for x in r["observations"]:
        need(isinstance(x,dict) and set(x) in (obs_keys,obs_keys|{"encoding"}),"invalid observation schema")
        c=claim(p,x["claim"],{"expected"},"expected result must cite independent design, not implementation")
        point_support(p,c,x["point"],x["code_refs"])
        enc_id=x.get("encoding")
        if enc_id is not None:
            need(type(enc_id) is int,"invalid observation encoding id")
        enc_matches=[e for e in encodings if e["role"]=="observation" and e["claim_ref"]==c["ref"] and e["design_term_ja"] in c["quote"]]
        if enc_id is not None:
            matched=[e for e in enc_matches if e["id"]==enc_id]
            need(len(matched)==1,"unknown or mismatched observation encoding")
            obs_enc=matched[0]
        else:
            obs_enc=enc_matches[0] if len(enc_matches)==1 else None
            enc_id=obs_enc["id"] if obs_enc else None
        obs.append({**x,"design_ref":c["ref"],"oracle_ja":c["quote"],"predicate":predicate(x["point"],c,encodings,enc_id),
                    "timing":time_rule(p,c,x["timing"],obs_enc)})
    need({c["id"] for c in p["claims"] if c["field"]=="expected"}<=set(x["claim"] for x in obs),
         "a documented independent expectation was dropped")
    need({c["id"] for c in p["claims"] if c["field"]=="stimuli"}<=set(x["claim"] for x in ins),
         "an explicit design stimulus was dropped")
    required={(c["id"],sp["span"]) for c in p["claims"] if c["field"]=="stimuli" for sp in design_spans(c,encodings)}
    need(required<={(x["claim"],x["span"]) for x in ins},"a required operation in a compound stimulus was dropped")
    concrete={(x["kind"],x["point"]) for x in ins if p["claims"][x["claim"]-1]["field"]=="stimuli" and x["point"]}
    need(not any(p["claims"][x["claim"]-1]["field"]!="stimuli" and (x["kind"],x["point"]) in concrete and
                 x["value"] is None for x in ins),"do not duplicate a documented operation merely to repeat its guard")
    state=("DERIVED_FROM_DESIGN" if ins and obs else "PARTIAL" if ins or obs else "NO_INDEPENDENT_CASE_EVIDENCE")
    return {"schema":SEMANTIC,"packet_id":p["packet_id"],"design_packet_id":p["design_packet_id"],"project_id":p["project_id"],
            "test_id":p["test_id"],"objective_id":p["objective_id"],"scope":r["scope"],
            "semantic_state":state,"external_boundary_kinds":sorted({x["kind"] for x in ins if x["kind"] in CHANNEL}),
            "inputs":ins,"observations":obs,"guard_clauses":[c for c in p["claims"] if c["field"] in INPUT-{"stimuli"}],
            "gaps":r["gaps"],
            "native_persistence":"NOT_ATTEMPTED","execution":"NOT_RUN"}


def exact_text(form,values):
    parts=[]
    for i,(k,q) in enumerate(form["slots"]):
        value=values.get(k)
        need(isinstance(value,str) and SAFE.fullmatch(value),"target export lacks a safe value for a grammar slot")
        if i:
            parts.append(form["separators"][i-1])
        parts.append(f"{k}={q}{value}{q}")
    return "modify "+"".join(parts)+";"


def records(p,r,s):
    needs={("stimulus",i):x for i,x in enumerate(s["inputs"],1)}
    needs.update({("observation",i):x for i,x in enumerate(s["observations"],1)})
    seen=set(); out=[]
    modified_paths={v["fields"]["native_path"] for v in p["target_exports"]
                    if p["schema"]==MODIFY_SURFACE and modify.modified(v["fields"])}
    for x in r["binding_needs"]:
        need(isinstance(x,dict) and set(x)=={"role","index","symbol","code_refs","record","form"} and
             x["role"] in ROLES and type(x["index"]) is int,"invalid required binding")
        key=(x["role"],x["index"]); need(key in needs and key not in seen,"duplicate or unrelated binding")
        seen.add(key); operand=needs[key]; role,ix=key
        code=selected(p["code"],x["code_refs"],"unknown binding source citation"); symbol=x["symbol"]
        if symbol is not None:
            need(isinstance(symbol,str) and SYM.fullmatch(symbol) and code and
                 any(token_present(symbol,c["excerpt"]) for c in code),"binding symbol is not independently present in pinned source")
        rec=None
        is_modify=False
        if x["record"] is not None:
            rec,=selected(p["target_exports"],[x["record"]],"unknown independent target export")
            v=rec["fields"]
            is_modify=p["schema"]==MODIFY_SURFACE and modify.modified(v)
            need(symbol is not None and v["source_symbol"]==symbol and (is_modify or v["direction"].lower() in ROLES[role]),
                 "target export symbol or direction does not match this requirement")
            need(not is_modify or x["form"] is None,"visible modified ports cannot generate a direction proposal")
        form=None
        if x["form"] is not None:
            form,=selected(p["structure_only"]["forms"],[x["form"]],"unknown or unaudited SBS grammar")
            need(rec is not None and any(re.fullmatch(r"[0-9a-f]{64}",c.get("sha256","")) and
                 type(c.get("line_start")) is int and type(c.get("line_end")) is int and
                 1<=c["line_start"]<=c["line_end"] and token_present(symbol,c["excerpt"]) for c in code),
                 "exact modify needs one bound current source anchor and an independent target export")
        candidates=({rec["fields"]["native_path"]} if rec else {operand["point"],symbol})-{None}
        runtime=[v for v in p["current_role_evidence"] if v.get("role")==role and v.get("availability")=="SUPPORTED" and
                 v.get("evidence_kind")==("runtime_write" if role=="stimulus" else "runtime_read") and
                 v.get("path") in candidates and v.get("ref")==operand["design_ref"] and
                 v.get("quote")==p["claims"][operand["claim"]-1]["quote"] and v.get("evidence_ref")]
        # Omitting the record cannot make an M registration a normal directional role.
        if modified_paths:
            runtime=[v for v in runtime if v["path"] not in modified_paths]
        physical=role=="stimulus" and operand["kind"] in CHANNEL
        classification=rec.get("boundary",{}) if rec else {}
        if physical and classification.get("boundary_kind"):
            need(classification["boundary_kind"]==operand["kind"],"binding uses the wrong external channel")
        bypass=operand.get("bypasses_requested_scope",False) or (physical and classification.get("boundary_level") in
               {"INTERNAL","INTERNAL_PROXY","APPLICATION"})
        typed=physical and classification.get("boundary_kind")==operand["kind"] and classification.get("boundary_level") in {"EXTERNAL","EXTERNAL_BOUNDARY"}
        point=operand["point"]
        phrase=operand["fragment"] if role=="stimulus" else operand["oracle_ja"]
        named=bool(point and token_present(point,phrase))
        same_source=bool(point and point==symbol and (not rec or rec["fields"]["source_symbol"]==symbol))
        named_export=bool(rec and point and rec.get("design_name")==point)
        siblings=[other for k,other in needs.items() if k!=key and k[0]==role and other["claim"]==operand["claim"]]
        distinct_kind=bool(physical and typed and all(other.get("kind")!=operand["kind"] for other in siblings))
        identity=bool(point and (same_source or named_export or (named and rec and
                      (not siblings or distinct_kind))) and (not physical or operand["level"]!="UNRESOLVED"))
        if modified_paths and rec:
            path=rec["fields"]["native_path"]
            if ((rec.get("design_name") and not named_export)
                    or classification.get("boundary_level") in ("INTERNAL","INTERNAL_PROXY")
                    or sum(v["fields"]["native_path"]==path for v in p["target_exports"])!=1):
                identity=False
        if not identity or bypass or is_modify:
            runtime=[]
        unmatched=not identity
        need(not (bypass and form),"an internal proxy cannot produce a modify covering the external scope")
        need(not (unmatched and form),"binding does not establish the requested logical point")
        statuses=("INTERNAL_PROXY_NOT_EQUIVALENT" if bypass else
                  ("EXTERNAL_BOUNDARY_UNCONFIRMED" if physical else "LOGICAL_POINT_UNCONFIRMED") if unmatched and (rec or not named and point) else
                  "MODIFY_VISIBLE_ONLY" if is_modify else "CURRENT_ROLE_PROVED" if runtime else
                  "MODIFY_PROPOSAL_ONLY" if form else "TARGET_EXPORT_FOUND_NEEDS_FORM_OR_RUNTIME" if rec else
                  "SOURCE_SYMBOL_ONLY_NEEDS_TARGET_EXPORT" if symbol else "BOUNDARY_UNRESOLVED")
        out.append({"role":role,"index":ix,"design_ref":operand["design_ref"],"need":("INJECT_AT_TEST_BOUNDARY" if role=="stimulus"
                    else "OBSERVE_DESIGN_EFFECT"),"reason_ja":operand["condition_ja"] if role=="stimulus" else operand["oracle_ja"],
                    "point":operand["point"],"source_symbol":symbol,"code_refs":x["code_refs"],"state":statuses,
                    "export":rec,"grammar_id":form["id"] if form else None,
                    "modify_proposal":exact_text(form,rec["fields"]) if form and not runtime else None,
                    "runtime_paths":sorted({v["path"] for v in runtime}),"runtime_evidence_refs":[v["evidence_ref"] for v in runtime]})
    need(seen==set(needs),"one binding need is required per stimulus and observation, even when SBS is empty")
    return {"schema":BINDINGS,"packet_id":p["packet_id"],"design_packet_id":p["design_packet_id"],"project_id":p["project_id"],
            "test_id":p["test_id"],"objective_id":p["objective_id"],"requirements":out,
            "reference_shape_sha256":p["structure_only"]["reference_sha256"],"sbs_applied":False,"sbs_compile_verified":False,
            "capability":"ALL_LISTED_ROLES_PROVED" if out and all(v["state"]=="CURRENT_ROLE_PROVED" for v in out)
                         else "NOT_ALL_ROLES_PROVED","native_persistence":"NOT_ATTEMPTED","execution":"NOT_RUN"}


def validate(p,r,trace=None,probed=None):
    need(has_id(p,{PACKET,MODIFY_SURFACE}),"invalid surface packet digest")
    s=semantic(p,r)
    b=records(p,r,s)
    if "modify_sha256" in p or trace is not None:
        need(p["schema"]==MODIFY_SURFACE and trace and p.get("modify_sha256")==digest(trace),"missing or stale modify proof")
        modify.adjudicate(p,trace,s,b)
    if "modified_proof_sha256" in p or probed is not None:
        need(p["schema"]==MODIFY_SURFACE and probed and p.get("modified_proof_sha256")==digest(probed),"missing or stale modified probe proof")
        modify.adjudicate_probed(p,probed,s,b)
    return s,b


def check(args):
    p,r=load(args.packet),load(args.reply)
    trace=load(args.packet.with_name("modify.json")) if "modify_sha256" in p else None
    probed=load(args.packet.with_name("modified-proof.json")) if "modified_proof_sha256" in p else None
    s,b=validate(p,r,trace,probed)
    route={"generator_verification":"NOT_VERIFIED_BY_OFFLINE_CHECK"}
    check_receipt(p,r,route,args.receipt,args.prompt)
    need(route["generator_verification"]=="MATCHED_OPERATOR_WIRE_RECEIPT","a captured local Pi/Qwen receipt is required")
    new_private(args.out)
    semantic_file=seal({**s,**route})
    dump(args.out/"semantic.json",semantic_file)
    # Replay shares source/design bytes by digest from the upstream packet; do not duplicate raw code or the prompt.
    replay={"packet_header":{k:v for k,v in p.items() if k not in ("claims","code","purpose_ja")},"reply":r}
    if trace:
        replay["modify_trace"]=trace
    if probed:
        replay["modified_proof"]=probed
    dump(args.out/"binding-needs.json",seal({**b,**route,"semantic_sha256":semantic_file["sha256"],"replay":replay}))
    return {"semantic":s["semantic_state"],"inputs":len(s["inputs"]),"observations":len(s["observations"]),
            "bindings":len(b["requirements"]),"modify_proposals":sum(x["modify_proposal"] is not None for x in b["requirements"]),
            "capability":b["capability"],"platform_writes":0,"sbs_writes":0,"run":False}


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__); sub=ap.add_subparsers(dest="mode",required=True)
    pa=sub.add_parser("pack",help="Make one private local-Qwen input; SBS, project and runtime are optional")
    modify.options(pa)
    pa.add_argument("--design",type=Path,required=True);pa.add_argument("--native-packet",type=Path)
    pa.add_argument("--sbs-shape",type=Path,help="Version-appropriate structure-only SBS example; values never enter the prompt")
    pa.add_argument("--interface-root",type=Path);pa.add_argument("--interface-manifest",type=Path)
    ch=sub.add_parser("check",help="Write separate evidence-grounded semantic and required-binding records locally")
    for name in ("packet","reply","receipt","prompt"):
        ch.add_argument("--"+name,type=Path,required=True)
    for cmd in (pa,ch):
        cmd.add_argument("--out",type=Path,required=True)
    args=ap.parse_args(argv)
    try:
        print(json.dumps({"pack":pack,"check":check}[args.mode](args),sort_keys=True))
    except (OSError,ValueError,TypeError,KeyError,IndexError,RecursionError,csv.Error) as e:
        ap.exit(1,"sils-surface: "+(str(e) if isinstance(e,NativeCheckError) else type(e).__name__)+"\n")


if __name__=="__main__":
    main()
