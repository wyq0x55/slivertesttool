"""Fictional non-vehicle bus and indicator rig. No production source, Silver, server, or model."""
import copy
from argparse import Namespace
import hashlib
import json

import pytest

from sils_workflow.evidence import digest
from sils_workflow.local_procedure import PACKET as DESIGN
from sils_workflow.native_surface import pack,check,validate,structure_only


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False),encoding="utf8")


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def fixture(tmp_path):
    source=("void CanIf_Rx(int CAN_Request){ /* CAN frame boundary */ }\n"
            "int GPIO_Pin; /* physical hardware input terminal */\n"
            "int LampOut; int cachedInternal; /* computed output to indicator */")
    dh=hashlib.sha256(source.encode()).hexdigest()
    codes=[{"id":1,"basis":"confirmed","path":"fixture/entry.c","sha256":dh,"line_start":1,"line_end":3,"excerpt":source}]
    ds=[("stimuli","CAN_Request を 1 V 以上 5 V 以下の整数から選んで設定する。"),
        ("stimuli","GPIO_Pin を ON、OFF から選んで設定する。"),
        ("expected","CAN_Request の受信後 20 ms 以内に LampOut が 2 V 以上であること。")]
    d={"schema":DESIGN,"project_id":"M","objective_id":"o1","test_id":None,"basis":"VERIFIED_MATRIX_PAIR",
       "purpose_ja":"外部刺激に対する表示を確認する。","claims":[{"id":i,"field":f,"ref":f"R{i}","quote":q} for i,(f,q) in enumerate(ds,1)],
       "code":codes,"known_signals":[],"source_pins":None}
    d["packet_id"]=digest(d);dp=tmp_path/"design.json";write(dp,d)
    args=Namespace(design=dp,native_packet=None,sbs_shape=None,interface_root=None,interface_manifest=None,out=tmp_path/"empty")
    pack(args);p=read(args.out/"packet.json")
    def slot(role,i,symbol):return {"role":role,"index":i,"symbol":symbol,"code_refs":[1],"record":None,"form":None}
    r={"packet_id":p["packet_id"],"scope":"END_TO_END",
       "inputs":[{"claim":i,"kind":kind,"point":point,"level":"EXTERNAL_BOUNDARY","code_refs":[1],"value":v,"unit":u}
                 for i,kind,point,v,u in ((1,"CAN","CAN_Request","5","V"),(2,"HARDWARE","GPIO_Pin","ON",None))],
       "observations":[{"claim":3,"point":"LampOut","code_refs":[1],
                        "timing":{"kind":"WITHIN","claim":3,"fragment":"20 ms 以内","anchor":"CAN_Request の受信後"}}],
       "binding_needs":[slot("stimulus",1,"CAN_Request"),slot("stimulus",2,"GPIO_Pin"),slot("observation",1,"LampOut")],"gaps":[]}
    return d,p,r,args


def with_typed_export(root,d,r,args):
    example=root/"format.sbs";example.write_text('modify module="SAMPLE_SECRET" scope="REF_PRIVATE_NS" source_symbol=SAMPLE_C private="do_not_use";\n'
        'modify module="REFERENCE_PRIVATE" scope="REF_PRIVATE_NS" source_symbol=EXAMPLE_NAME native_path=REF_PATH type=REF_TYPE direction=REF_DIR;\n',
        encoding="utf8")
    target=root/"engineering";target.mkdir()
    f=target/"target.csv";f.write_text("direction,module,scope,source_symbol,native_path,type\n"
        "input,actualRig,control,CAN_Request,actual.frame,u8\n"
        "input,actualRig,board,GPIO_Pin,actual.pin,bool\n"
        "output,actualRig,panel,LampOut,actual.lamp,u16\n",encoding="utf8")
    manifest={"schema":"sils-workflow.native-interface-evidence/1","project_id":"M","design_packet_id":d["packet_id"],
              "files":[{"kind":"interface","path":"target.csv","sha256":hashlib.sha256(f.read_bytes()).hexdigest(),
                        "line_start":1,"line_end":4}]}
    mf=root/"manifest.json";write(mf,manifest)
    args.interface_manifest=mf;args.interface_root=target;args.sbs_shape=example;args.out=root/"mapped"
    pack(args);p=read(args.out/"packet.json");r=copy.deepcopy(r);r["packet_id"]=p["packet_id"]
    for i,b in enumerate(r["binding_needs"],1):
        b.update(record=i,form=1)
    return p,r


def test_empty_sbs_keeps_external_cases_timing_and_required_bindings(tmp_path):
    d,p,r,args=fixture(tmp_path)
    semantic,bindings=validate(p,r)
    assert semantic["semantic_state"]=="DERIVED_FROM_DESIGN"
    assert [x["value"] for x in semantic["inputs"]]==["5","ON"]
    o=semantic["observations"][0]
    assert o["oracle_ja"]==d["claims"][2]["quote"] and o["timing"]["kind"]=="WITHIN" and o["timing"]["anchor_ref"]=="R3"
    assert len(bindings["requirements"])==3 and all(v["state"]=="SOURCE_SYMBOL_ONLY_NEEDS_TARGET_EXPORT" for v in bindings["requirements"])
    assert bindings["capability"]=="NOT_ALL_ROLES_PROVED" and not any(x["modify_proposal"] for x in bindings["requirements"])
    assert semantic["native_persistence"]=="NOT_ATTEMPTED" and bindings["sbs_applied"] is False


def test_grammar_shape_and_independent_target_change_bindings_not_design(tmp_path):
    d,p,r,args=fixture(tmp_path)
    before,b1=validate(p,r);p2,r2=with_typed_export(tmp_path,d,r,args)
    after,b2=validate(p2,r2)
    assert after["inputs"]==before["inputs"] and after["observations"]==before["observations"]
    assert b2["capability"]=="NOT_ALL_ROLES_PROVED" and all(x["state"]=="MODIFY_PROPOSAL_ONLY" for x in b2["requirements"])
    assert b2["requirements"][0]["modify_proposal"]=='modify module="actualRig" scope="control" source_symbol=CAN_Request native_path=actual.frame type=u8 direction=input;'
    wire=(args.out/"prompt.txt").read_text(encoding="utf8")
    assert "REFERENCE_PRIVATE" not in wire and "REF_PATH" not in wire and "SAMPLE_SECRET" not in wire and "REF_PRIVATE_NS" not in wire
    assert b2["requirements"][2]["export"]["source"]["line"]==4
    assert b2["sbs_applied"] is False and b2["execution"]=="NOT_RUN"


def test_missing_or_circular_oracle_and_wrong_time_or_value_refused(tmp_path):
    d,p,r,args=fixture(tmp_path)
    for group,k,val,match in (("observations","claim",1,"independent design"),("inputs","value","9","interval"),
                               ("inputs","point","inventedSignal","not named")):
        bad=copy.deepcopy(r);bad[group][0][k]=val
        with pytest.raises(ValueError,match=match):
            validate(p,bad)
    bad=copy.deepcopy(r);bad["observations"]=[]
    with pytest.raises(ValueError,match="expectation was dropped"):
        validate(p,bad)
    bad=copy.deepcopy(r);bad["observations"][0]["timing"]["kind"]="HOLD"
    with pytest.raises(ValueError,match="timing"):
        validate(p,bad)
    bad=copy.deepcopy(r);bad["observations"][0]["timing"]["fragment"]="2秒以内"
    with pytest.raises(ValueError,match="timing"):
        validate(p,bad)


@pytest.mark.parametrize("deadline,truncated", [
    ("15 ms 以内", "5 ms 以内"), ("15 ms 以内", "ms 以内"), ("15 ms 以内", "以内"),
    ("10.5秒以内", "5秒以内"), ("115ミリ秒以内", "15ミリ秒以内"), ("5.25 ms 以内", "25 ms 以内"),
])
def test_timing_requires_the_complete_clock_in_the_actual_clause(tmp_path, deadline, truncated):
    _, p, reply, _ = fixture(tmp_path)
    p["claims"][2]["quote"] = p["claims"][2]["quote"].replace("20 ms 以内", deadline)
    p["claims"].append({"id": 4, "field": "conditions", "ref": "R4", "quote": "別の処理は 5 ms 以内。"})
    p["packet_id"] = digest({k: v for k, v in p.items() if k != "packet_id"})
    reply["packet_id"] = p["packet_id"]
    timing = reply["observations"][0]["timing"]
    timing["fragment"] = deadline
    assert validate(p, reply)[0]["observations"][0]["timing"]["quantity"] is not None
    timing["fragment"] = truncated
    with pytest.raises(ValueError, match="timing"):
        validate(p, reply)
    timing.update(claim=4, fragment="5 ms 以内")
    with pytest.raises(ValueError, match="timing"):
        validate(p, reply)


def test_unproven_proxy_directions_actions_and_unrecognized_grammar(tmp_path):
    d,p,r,a=fixture(tmp_path)
    p,r=with_typed_export(tmp_path,d,r,a);bad=copy.deepcopy(r)
    bad["inputs"][0]["level"]="INTERNAL_PROXY"
    with pytest.raises(ValueError,match="internal proxy"):
        validate(p,bad)
    bad["binding_needs"][0].update(form=None,record=None)
    sem,bind=validate(p,bad)
    assert sem["inputs"][0]["bypasses_requested_scope"] and bind["requirements"][0]["state"]=="INTERNAL_PROXY_NOT_EQUIVALENT"
    bad=copy.deepcopy(r);bad["binding_needs"][0]["record"]=3
    with pytest.raises(ValueError,match="export symbol or direction"):
        validate(p,bad)
    bad=copy.deepcopy(r);bad["binding_needs"][0]["form"]=999
    with pytest.raises(ValueError,match="grammar"):
        validate(p,bad)
    bad=copy.deepcopy(r);bad["binding_needs"][0]["symbol"]="PDBGuessed"
    with pytest.raises(ValueError,match="pinned source"):
        validate(p,bad)
    f=tmp_path/"unknown.sbs";f.write_text("modify SecretScope:SecretSymbol Something;\n",encoding="utf8")
    shape=structure_only(f)
    assert shape["modify_lines"]==1 and shape["forms"]==[] and "Secret" not in json.dumps(shape)
    bad=copy.deepcopy(r);bad["binding_needs"].pop()
    with pytest.raises(ValueError,match="one binding need"):
        validate(p,bad)


def test_partial_information_is_honest_no_oracle_and_no_source(tmp_path):
    d,p,r,args=fixture(tmp_path)
    q=copy.deepcopy(p);q["claims"]=q["claims"][:1];q["code"]=[]
    q["packet_id"]=digest({k:v for k,v in q.items() if k!="packet_id"})
    r.update(packet_id=q["packet_id"],inputs=r["inputs"][:1],observations=[],binding_needs=r["binding_needs"][:1],gaps=["NO_EXPECTED_CLAIM"])
    r["inputs"][0]["code_refs"]=[];r["binding_needs"][0].update(symbol=None,code_refs=[])
    s,b=validate(q,r)
    assert s["semantic_state"]=="PARTIAL" and s["inputs"][0]["value"]=="5"
    assert b["requirements"][0]["state"]=="BOUNDARY_UNRESOLVED" and s["execution"]=="NOT_RUN"


def test_strong_receipt_binds_exact_local_prompt_and_both_private_results(tmp_path):
    d,p,r,pa=fixture(tmp_path)
    ch=Namespace(packet=pa.out/"packet.json",reply=tmp_path/"answer.json",receipt=tmp_path/"wire.json",
                 prompt=pa.out/"prompt.txt",out=tmp_path/"accepted")
    write(ch.reply,r)
    receipt={"schema":"sils-workflow.local-pi-receipt/1","runner":"pi","provider":"local-qwen",
             "requested_model":"qwen3.8-flash-next-iq3_s","response_model":"qwen3.8-flash-next-iq3_s","thinking":"high",
             "http_status":200,"tool_calls":0,"tool_definitions":0,"local_route_verified":True,"packet_id":p["packet_id"],
             "prompt_sha256":hashlib.sha256(ch.prompt.read_bytes()).hexdigest(),"reply_sha256":digest(r),
             "response_id":"synthetic-only","observed_at":"2025-01-01T01:02:03Z"}
    write(ch.receipt,receipt)
    result=check(ch)
    assert result["platform_writes"]==result["sbs_writes"]==0 and not result["run"]
    assert set(x.name for x in ch.out.iterdir())=={"semantic.json","binding-needs.json"}
    assert all(read(ch.out/n)["generator_verification"]=="MATCHED_OPERATOR_WIRE_RECEIPT" for n in ("semantic.json","binding-needs.json"))
    receipt["tool_calls"]=1;write(ch.receipt,receipt);ch.out=tmp_path/"invalid"
    with pytest.raises(ValueError):
        check(ch)
    assert not ch.out.exists()


def test_japanese_compound_has_two_cited_inputs_and_retains_transition(tmp_path):
    from sils_workflow.native_surface import design_spans
    d,p,r,a=fixture(tmp_path)
    p["claims"][0]["quote"]="外部のCANにコードとして3以上7以下の整数から任意の1値を送信し、物理許可端子をOFFからONにする。"
    p["claims"][1]["field"]="conditions"
    p["packet_id"]=digest({k:v for k,v in p.items() if k!="packet_id"})
    r["packet_id"]=p["packet_id"];a,b=r["inputs"]
    a.update(claim=1,span=1,point="CAN",value="6",unit=None)
    b.update(claim=1,span=2,point="物理許可端子",value="OFF→ON",unit=None)
    sem,bind=validate(p,r)
    assert sem["external_boundary_kinds"]==["CAN","HARDWARE"]
    assert sem["inputs"][0]["value"]=="6" and sem["inputs"][1]["transition"]=={"from":"OFF","to":"ON"}
    assert sem["observations"][0]["predicate"]=={"kind":"EXPLICIT_SCALAR","op":"GE","value":"2","unit":"V","ref":"R3"}
    assert (sem["observations"][0]["timing"]["quantity"],sem["observations"][0]["timing"]["unit"])==("20","ms")
    assert [t["channel"] for t in design_spans(p["claims"][0])]==["CAN","HARDWARE"]
    assert design_spans({"quote":"外部CANの受信と物理端子が必要である。"})[0]["channels"]==["CAN","HARDWARE"]
    assert design_spans({"quote":"Americanaryとcandidateはいずれも用語である。"})[0]["channels"]==[]
    for i,value in ((0,"8"),(1,"OFF"),(1,"LOW→ON")):
        wrong=copy.deepcopy(r);wrong["inputs"][i]["value"]=value
        with pytest.raises(ValueError):
            validate(p,wrong)
    missing=copy.deepcopy(r);missing["inputs"]=missing["inputs"][:1]
    with pytest.raises(ValueError,match="compound"):
        validate(p,missing)
    wrong=copy.deepcopy(r);wrong["inputs"][0]["span"]=2
    with pytest.raises(ValueError,match="role"):
        validate(p,wrong)
    wrong=copy.deepcopy(r);wrong["observations"][0]["timing"]={"kind":"UNSPECIFIED","claim":None,"fragment":None,"anchor":None}
    with pytest.raises(ValueError,match="timing cannot be dropped"):
        validate(p,wrong)
    negative=dict(p["claims"][0],quote=p["claims"][0]["quote"].replace("OFFからONにする。","OFFからONにしない。"))
    assert len(design_spans(negative))==1 and design_spans(negative)[0]["rule"] is None


def test_internal_cache_does_not_become_external_from_nearby_can_word(tmp_path):
    d,p,r,a=fixture(tmp_path)
    r["inputs"][0].update(point="cachedInternal",level="EXTERNAL_BOUNDARY")
    r["binding_needs"][0]["symbol"]="cachedInternal"
    sem,b=validate(p,r)
    assert sem["inputs"][0]["level"]=="UNRESOLVED"
    assert b["requirements"][0]["state"]=="EXTERNAL_BOUNDARY_UNCONFIRMED"
    assert b["capability"]=="NOT_ALL_ROLES_PROVED"


def test_actual_role_is_claim_and_direction_specific_not_a_run(tmp_path):
    d,p,r,a=fixture(tmp_path)
    p1,r1=with_typed_export(tmp_path,d,r,a)
    runtime=[]
    for it,rec,role in zip(r1["inputs"]+r1["observations"],p1["target_exports"],("stimulus","stimulus","observation")):
        c=d["claims"][it["claim"]-1]
        runtime.append({"role":role,"availability":"SUPPORTED","evidence_kind":"runtime_read" if role=="observation" else "runtime_write",
                        "path":rec["fields"]["native_path"],"ref":c["ref"],"quote":c["quote"],"evidence_ref":"synthetic-signature"})
    p1["current_role_evidence"]=runtime
    p1["packet_id"]=digest({k:v for k,v in p1.items() if k!="packet_id"});r1["packet_id"]=p1["packet_id"]
    s,b=validate(p1,r1)
    assert b["capability"]=="ALL_LISTED_ROLES_PROVED" and b["execution"]=="NOT_RUN" and not b["sbs_applied"]
    assert all(x["modify_proposal"] is None for x in b["requirements"])
    p1["current_role_evidence"][2]["evidence_kind"]="runtime_write"
    p1["packet_id"]=digest({k:v for k,v in p1.items() if k!="packet_id"});r1["packet_id"]=p1["packet_id"]
    assert validate(p1,r1)[1]["capability"]=="NOT_ALL_ROLES_PROVED"


def test_verified_semantic_handoff_is_bound_and_controls_effective_native_actions(tmp_path):
    from sils_workflow.native_procedure import linked_gate,load_surface,seal
    from sils_workflow.native_surface import validate as surface_validate
    d,p,r,pa=fixture(tmp_path);p,r=with_typed_export(tmp_path,d,r,pa)
    sem,bind=surface_validate(p,r)
    wire={"schema":"sils-workflow.local-pi-receipt/1","runner":"pi","provider":"local-qwen","requested_model":"qwen3.8-flash-next-iq3_s",
          "response_model":"qwen3.8-flash-next-iq3_s","thinking":"high","local_route_verified":True,"http_status":200,
          "tool_calls":0,"tool_definitions":0,"packet_id":p["packet_id"],"response_id":"synthetic-only",
          "prompt_sha256":hashlib.sha256((pa.out/"prompt.txt").read_bytes()).hexdigest(),"reply_sha256":digest(r),"observed_at":"2025-01-01T01:02:03Z"}
    folder=tmp_path/"bridge";rp=tmp_path/"rr.json";wp=tmp_path/"ww.json";write(rp,r);write(wp,wire)
    check(Namespace(packet=pa.out/"packet.json",reply=rp,receipt=wp,prompt=pa.out/"prompt.txt",out=folder))
    bf=read(folder/"binding-needs.json");args=Namespace(surface_handoff=folder,surface_prompt=pa.out/"prompt.txt")
    h=load_surface(args,d,{"target":{"items":[{"test_id":"TARGET-ID"}]}})
    def assign(path,v,frame=1):return {"role":"stimulus","path":path,"value":v,"frame":frame}
    def observation(v,frame=1):return {"role":"observation","path":"actual.lamp","operator":">=","value":v,
                                       "method":"reach","timeout":.020,"watch_ms":0,"frame":frame}
    ev=[assign("actual.frame",5), assign("actual.pin",1),observation(2)]
    assert linked_gate(h,ev,{"ON":{"value":1}})==[]
    assert "NATIVE_STIMULUS_OR_TRANSITION_DIFFERS" in linked_gate(h,[assign("actual.frame",4),*ev[1:]],{"ON":1})
    assert "NATIVE_ORACLE_OR_TRIGGER_ORDER_DIFFERS" in linked_gate(h,[*ev[:2],observation(7)],{"ON":1})
    assert "RELATIVE_TIME_ANCHOR_NOT_PROVED" in linked_gate(h,[*ev[:2],observation(2,3)],{"ON":1})
    assert "NATIVE_TIMING_DIFFERS_FROM_DESIGN" in linked_gate(h,[*ev[:2],dict(observation(2),method="watch",watch_ms=20)],{"ON":1})
    assert "UNPLANNED_STIMULUS_OR_VALUE" in linked_gate(h,[assign("other",99),*ev],{"ON":1})
    bad=copy.deepcopy(h);bad["inputs"][1]["transition"]={"from":"OFF","to":"ON"}
    assert "NATIVE_STIMULUS_OR_TRANSITION_DIFFERS" in linked_gate(bad,ev,{"ON":1,"OFF":0})
    assert linked_gate(bad,[assign("actual.pin",0),*ev],{"ON":1,"OFF":0})==[]
    bad=copy.deepcopy(h);bad["bindings"][0].update(state="SOURCE_SYMBOL_ONLY_NEEDS_TARGET_EXPORT",native_path=None)
    assert "REQUIRED_BOUNDARY_UNRESOLVED" in linked_gate(bad,ev,{"ON":1})
    tampered=read(folder/"semantic.json");tampered["inputs"][0]["value"]="4"
    tampered=seal({k:v for k,v in tampered.items() if k!="sha256"});write(folder/"semantic.json",tampered)
    write(folder/"binding-needs.json",seal({**{k:v for k,v in bf.items() if k!="sha256"},"semantic_sha256":tampered["sha256"]}))
    with pytest.raises(ValueError,match="replay"):
        load_surface(args,d,{"target":{"items":[{"test_id":"TARGET-ID"}]}})
    write(folder/"binding-needs.json",seal({**{k:v for k,v in bf.items() if k!="sha256"},"semantic_sha256":"8"*64}))
    with pytest.raises(ValueError,match="matching"):
        load_surface(args,d,{"target":{"items":[{"test_id":"TARGET-ID"}]}})


def test_unrelated_debug_point_and_internal_latch_cannot_borrow_correct_runtime_record(tmp_path):
    d,p,r,a=fixture(tmp_path);p,r=with_typed_export(tmp_path,d,r,a)
    good=[]
    for x,rec,direction in zip(r["inputs"]+r["observations"],p["target_exports"],("stimulus","stimulus","observation")):
        c=d["claims"][x["claim"]-1]
        good.append({"role":direction,"availability":"SUPPORTED","evidence_kind":"runtime_write" if direction=="stimulus" else "runtime_read",
                     "path":rec["fields"]["native_path"],"ref":c["ref"],"quote":c["quote"],"evidence_ref":"fixture"})
    p["current_role_evidence"]=good
    p["packet_id"]=digest({k:v for k,v in p.items() if k!="packet_id"});r["packet_id"]=p["packet_id"]
    for ix,group in ((0,"inputs"),(2,"observations")):
        b=copy.deepcopy(r);b[group][0]["point"]="cachedInternal";b["binding_needs"][ix]["form"]=None
        sem,bindings=validate(p,b)
        assert bindings["capability"]=="NOT_ALL_ROLES_PROVED"
        assert bindings["requirements"][ix]["state"] in {"LOGICAL_POINT_UNCONFIRMED","EXTERNAL_BOUNDARY_UNCONFIRMED"}
        assert bindings["requirements"][ix]["runtime_evidence_refs"]==[] and not bindings["requirements"][ix]["modify_proposal"]
