"""Fictional test projects only. No platform, credentials, model, or Silver process is invoked."""

import copy
import hashlib
import json
from argparse import Namespace

import pytest

from sils_workflow.evidence import digest
from sils_workflow.local_procedure import PACKET as DESIGN
from sils_workflow.native_procedure import BLANK, SNAP, NATIVE, check, packet, seal, validate, verify

def save(path,x):
    path.write_text(json.dumps(x,ensure_ascii=False),encoding="utf8")

def load(path):
    return json.loads(path.read_text(encoding="utf8"))

def step(no,**fields):
    return {"no":no,**fields}

def doc(i,o,ss):
    return {"input_signals":[[p,p] for p in i],"expected_signals":[[p,p] for p in o],"steps":ss}

def base(tmp_path):
    ref_examples=doc(["DO_NOT_COPY_PORT"],["FORBIDDEN_OUT"],[step(1,purpose="SECRET_ORIGINAL_PURPOSE",operation="DO_NOT_COPY_ANSWER",inputs=["DO_NOT_COPY_CONST"],expecteds=["==42"],subroutine="DO_NOT_COPY_SUB")])
    def row(i,test,d,ver):
        return {"id":i,"uuid":f"row-{i}","sheet":"test","test_id":test,"case_id":test,"version":ver,
                "row_order":1,"title":"base","steps":json.dumps(d)}
    res={"const":[{"item_id":1,"const_name":"DO_NOT_COPY_CONST","const_value":"42"}],
         "io":[{"item_id":2,"io_name":"SOURCE_LABEL","io_path":"DO_NOT_COPY_PORT"}],
         "lib":[{"item_id":3,"lib_func":"DO_NOT_COPY_SUB","lib_stb":doc([],[],[step(1,operation="SECRET_NESTED")])}]}
    ref={"project_id":1,"code":"source","items":[row(3,"SOURCE_ID",ref_examples,1)],"resources":res,
         "signals":[["SOURCE_SIGNAL_DICTIONARY","NO_PASS_THROUGH","U8"]]}
    target={"project_id":2,"code":"target","items":[row(14,"00017",BLANK,2)],
            "resources":{"const":[],"io":[],"lib":[]},"signals":[]}
    s=seal({"schema":SNAP,"url":"http://localhost:8080","reference":ref,"target":target})
    design={"schema":DESIGN,"project_id":"target","test_id":"00017","objective_id":"A","purpose_ja":"出力を確認する。",
            "claims":[{"id":1,"field":"stimuli","ref":"P1","quote":"toy.In を 1 V に設定する。"},
                      {"id":2,"field":"expected","ref":"P2","quote":"toy.Out が 2 V 以上であること。"}],
            "code":[{"id":1,"path":"fake.c","excerpt":"int unrelated = 999;"}],"testability":"NEEDS_EVIDENCE",
            "bench_observation":None,"known_signals":[]}
    design["packet_id"]=digest(design)
    source=tmp_path/"interfaces";source.mkdir()
    f=source/"interface.csv"
    f.write_text("external_name,role\ntoy.In,input\ntoy.Out,output\n",encoding="utf8")
    m={"schema":"sils-workflow.native-interface-evidence/1","project_id":2,"design_packet_id":design["packet_id"],
       "files":[{"path":"interface.csv","sha256":hashlib.sha256(f.read_bytes()).hexdigest(),"line_start":1,"line_end":3,"kind":"interface"}]}
    for path,x in [("s.json",s),("d.json",design),("i.json",m)]:
        save(tmp_path/path,x)
    args=Namespace(capture=tmp_path/"s.json",design=tmp_path/"d.json",interface_root=source,interface_manifest=tmp_path/"i.json",out=tmp_path/"p")
    packet(args)
    pkt=load(args.out/"packet.json")
    expect=doc([],["toy.Out"],[step(1,subroutine="Prepare"),step(2,expecteds=[">= Minimum"],timing="任意")])
    def basis(n,design,oracle=()):
        return {"no":n,"design_claims":design,"oracle_claims":list(oracle)}
    def proposed(v,ds,cs=(),iface=()):
        return {"values":v,"design_claims":ds,"code_refs":list(cs),"interface_refs":list(iface)}
    lib1=proposed({"lib_func":"Prepare","lib_stb":doc([],[],[step(1,subroutine="SetInput")])},[1])
    lib1["basis"]=[basis(1,[1])]
    lib2=proposed({"lib_func":"SetInput","lib_stb":doc(["toy.In"],[],[step(1,inputs=["InputOne"])])},[1])
    lib2["basis"]=[basis(1,[1])]
    proposals={"const":[proposed({"const_name":"Minimum","const_value":"2"},[2]),
                        proposed({"const_name":"InputOne","const_value":"1"},[1])],
               "io":[proposed({"io_name":"試験入力","io_path":"toy.In"},[1],iface=[1]),
                     proposed({"io_name":"観測出力","io_path":"toy.Out"},[2],iface=[1])],
               "lib":[lib1,lib2]}
    reply={"packet_id":pkt["packet_id"],"status":"NATIVE","steps_doc":expect,
           "basis":[basis(1,[1]),basis(2,[2],[2])],"resources":proposals,"gaps":[]}
    return s,pkt,reply,args


def test_reference_is_shape_only_and_minimal_new_resources_come_from_model(tmp_path):
    s,p,r,a=base(tmp_path)
    prompt=(a.out/"prompt.txt").read_text(encoding="utf8")
    for secret in ("DO_NOT_COPY_PORT","FORBIDDEN_OUT","SECRET_ORIGINAL_PURPOSE","DO_NOT_COPY_CONST","DO_NOT_COPY_SUB",
                   "SECRET_NESTED","DO_NOT_COPY_ANSWER","SOURCE_SIGNAL_DICTIONARY","SOURCE_ID","SOURCE_LABEL","==42"):
        assert secret not in prompt
    assert p["reference_structure"]["tables"]["io"]["count"]==1
    report,plan,patch=validate(p,r,s)
    assert patch is None and report["status"]=="BLOCKED_DEPENDENCIES"
    assert report["missing"]=={"const":["InputOne","Minimum"],"io":["toy.In","toy.Out"],"lib":["Prepare","SetInput"]}
    assert all(row["origin"]=="LOCAL_QWEN_INDEPENDENT_DERIVATION" for rs in plan.values() for row in rs)
    assert sorted(r["key"] for r in plan["lib"])==["Prepare","SetInput"]
    bad=copy.deepcopy(r)
    bad["steps_doc"]["steps"][0]["subroutine"]="DO_NOT_COPY_SUB"
    bad["resources"]["lib"]=[];bad["resources"]["const"]=bad["resources"]["const"][:1];bad["resources"]["io"]=bad["resources"]["io"][1:]
    got,plan,patch=validate(p,bad,s)
    assert ["lib","DO_NOT_COPY_SUB"] in [list(x) for x in got["unknown"]] and not patch


def with_targets(tmp_path,s,p,r,args):
    for k,group in r["resources"].items():
        s["target"]["resources"][k]=[dict(x["values"],item_id=i+50) for i,x in enumerate(group)]
    s=seal({k:v for k,v in s.items() if k!="sha256"})
    save(args.capture,s)
    args.out=tmp_path/"p2";packet(args)
    p=load(args.out/"packet.json")
    r=copy.deepcopy(r)
    r["resources"]={"const":[],"io":[],"lib":[]};r["packet_id"]=p["packet_id"]
    return s,p,r


def test_native_frozen_version_readback_without_binding_or_execution(tmp_path):
    s,p,r,a=base(tmp_path)
    s,p,r=with_targets(tmp_path,s,p,r,a)
    result,plan,patch=validate(p,r,s)
    assert result["status"]=="READY_FOR_AUTHORIZED_CLI_WRITE" and patch["version"]==2
    assert set(patch["changes"])=={"steps"} and json.loads(patch["changes"]["steps"])==r["steps_doc"]
    assert result["current_testability"]=="NEEDS_EVIDENCE" and result["live_execution"]=="NOT_RUN"
    c=Namespace(capture=a.capture,packet=a.out/"packet.json",reply=tmp_path/"r.json",prompt=None,receipt=None,
                plan_dependencies=True,out=tmp_path/"no-receipt")
    save(c.reply,r);check(c)
    assert not (c.out/"case.patch.json").exists()
    c.prompt=a.out/"prompt.txt";c.receipt=tmp_path/"wire.json";c.out=tmp_path/"ready"
    wire={"schema":"sils-workflow.local-pi-receipt/1","runner":"pi","provider":"local-qwen",
          "requested_model":"qwen3.8-flash-next-iq3_s","response_model":"qwen3.8-flash-next-iq3_s","thinking":"high",
          "http_status":200,"tool_calls":0,"tool_definitions":0,"local_route_verified":True,"packet_id":p["packet_id"],
          "prompt_sha256":hashlib.sha256(c.prompt.read_bytes()).hexdigest(),"reply_sha256":digest(r),
          "response_id":"synthetic-only","observed_at":"2025-01-01T01:02:03Z"}
    save(c.receipt,wire);check(c)
    assert load(c.out/"case.patch.json")==patch
    after=copy.deepcopy(s)
    after["target"]["items"][0].update(version=3,steps=patch["changes"]["steps"])
    post=tmp_path/"after.json";save(post,seal({k:v for k,v in after.items() if k!="sha256"}))
    vr=Namespace(before=a.capture,after=post,result=c.out/"result.json")
    assert verify(vr)["status"]=="VERIFIED_NATIVE_WRITE"
    after["target"]["items"][0]["title"]="different"
    save(post,seal({k:v for k,v in after.items() if k!="sha256"}))
    with pytest.raises(ValueError,match="unrelated"):
        verify(vr)


def test_no_c_symbol_guess_fabricated_resources_or_comment_only_native(tmp_path):
    s,p,r,_=base(tmp_path)
    for group,index,key,val in (("io",0,"io_path","some.guess"),("const",0,"const_value","999")):
        bad=copy.deepcopy(r)
        bad["resources"][group][index]["values"][key]=val
        with pytest.raises(ValueError):
            validate(p,bad,s)
    bad=copy.deepcopy(r);bad["resources"]["io"][0]["interface_refs"]=[];bad["resources"]["io"][0]["code_refs"]=[1]
    with pytest.raises(ValueError,match="C symbols"):
        validate(p,bad,s)
    bad=copy.deepcopy(r);bad["steps_doc"]=doc([],[],[step(1,operation="PASS")]);bad["resources"]={k:[] for k in r["resources"]}
    bad["basis"]=bad["basis"][:1]
    with pytest.raises(ValueError,match="assertion"):
        validate(p,bad,s)
    bad=copy.deepcopy(r);bad["basis"][-1]["oracle_claims"]=[1]
    with pytest.raises(ValueError,match="independent"):
        validate(p,bad,s)

def test_native_export_rejects_wrong_oracle_scope_conflicts_and_time_reinterpretation(tmp_path):
    s,p,r,a=base(tmp_path)
    s,p,r=with_targets(tmp_path,s,p,r,a)
    bad=copy.deepcopy(r);bad["steps_doc"]["steps"][1]["expecteds"]=[">= InputOne"]
    with pytest.raises(ValueError,match="contradicts"):
        validate(p,bad,s)
    changed=copy.deepcopy(p);changed["target_project_id"]=88
    changed["packet_id"]=digest({k:v for k,v in changed.items() if k!="packet_id"})
    with pytest.raises(ValueError,match="identity"):
        validate(changed,dict(r,packet_id=changed["packet_id"]),s)
    once=copy.deepcopy(p);once["claims"][1]["quote"]="時刻 10 ms に toy.Out が 2 V 以上であること。"
    once["packet_id"]=digest({k:v for k,v in once.items() if k!="packet_id"})
    with pytest.raises(ValueError,match="absolute"):
        validate(once,dict(r,packet_id=once["packet_id"]),s)
    deadline=copy.deepcopy(p);deadline["claims"][1]["quote"]="入力後 10 ms 以内に toy.Out が 2 V 以上であること。"
    deadline["packet_id"]=digest({k:v for k,v in deadline.items() if k!="packet_id"})
    response=copy.deepcopy(r);response["packet_id"]=deadline["packet_id"]
    response["steps_doc"]["steps"][1]["timing"]="10 ms 維持"
    with pytest.raises(ValueError,match="deadline"):
        validate(deadline,response,s)
    response["steps_doc"]["steps"][1]["timing"]="10 ms 以内"
    assert validate(deadline,response,s)[0]["status"]=="READY_FOR_AUTHORIZED_CLI_WRITE"
    existing=copy.deepcopy(s);existing["target"]["items"][0]["steps"]=json.dumps(doc(["keep.In"],[],[step(1,inputs=["1"])]))
    existing=seal({k:v for k,v in existing.items() if k!="sha256"});save(a.capture,existing)
    a.out=tmp_path/"protected";packet(a)
    q=load(a.out/"packet.json");rr=dict(r,packet_id=q["packet_id"])
    result,plan,patch=validate(q,rr,existing)
    assert result["status"]=="EXISTING_NATIVE_STEPS_PROTECTED" and patch is None


def test_comments_debug_symbols_and_prior_answers_are_not_interface_proof(tmp_path):
    from sils_workflow.native_procedure import native_path_evidence
    s,p,r,_=base(tmp_path)
    def probe(path,content):
        return native_path_evidence("BareSignal",{"path":path,"kind":"interface","excerpt":content})
    assert probe("a.csv","external_name,role\nBareSignal,output")
    assert probe("a.csv","direction,native_path\noutput,BareSignal")
    assert not probe("a.csv","native_path,external_name\nBareSignal,Other")
    assert probe("a.xml",'<signal path="BareSignal"/>')
    assert not probe("a.map","0000100 BareSignal symbol-only")
    assert not probe("a.csv","external_name,note\nOther,BareSignal")
    assert not probe("a.xml",'<!-- <signal path="BareSignal"/> -->')
    assert native_path_evidence("BareSignal",{"path":"entry.c","kind":"source","excerpt":'SilverRegisterInput("BareSignal", &backing);'})
    assert not native_path_evidence("BareSignal",{"path":"entry.c","kind":"source","excerpt":'int BareSignal; /* SilverRegisterInput("BareSignal", &probe); */'})
    bad=copy.deepcopy(r)
    const=bad["resources"]["const"][0]
    const.update(design_claims=[1],code_refs=[1])
    const["values"]["const_value"]="999"
    with pytest.raises(ValueError,match="independent spec"):
        validate(p,bad,s)


def test_declared_interfaces_and_nested_function_inputs_cannot_contradict_design(tmp_path):
    s,p,r,a=base(tmp_path)
    bad=copy.deepcopy(r)
    nested=bad["resources"]["lib"][1]["values"]["lib_stb"]
    nested["steps"][0]["inputs"]=["999"]
    bad["resources"]["const"]=bad["resources"]["const"][:1]
    with pytest.raises(ValueError,match="cited design domain"):
        validate(p,bad,s)
    bad=copy.deepcopy(r)
    nested=bad["resources"]["lib"][1]["values"]["lib_stb"]
    nested["input_signals"][0]=["toy.Out","toy.Out"]
    bad["resources"]["io"]=bad["resources"]["io"][1:]
    with pytest.raises(ValueError,match="declared output"):
        validate(p,bad,s)
    typed = copy.deepcopy(p)
    typed["interface_evidence"][0]["excerpt"] = "native_path,direction\ntoy.In,write\ntoy.Out,read"
    typed["packet_id"] = digest({k: v for k, v in typed.items() if k != "packet_id"})
    with pytest.raises(ValueError, match="declared output"):
        validate(typed, dict(bad, packet_id=typed["packet_id"]), s)
    bad=copy.deepcopy(r)
    bad["resources"]["lib"][0]["values"]["isinit"]=True
    nested=bad["resources"]["lib"][1]["values"]["lib_stb"]
    nested["steps"][0]["inputs"]=["999"]
    bad["resources"]["const"]=bad["resources"]["const"][:1]
    with pytest.raises(ValueError,match="cited design domain"):
        validate(p,bad,s)
    bad=copy.deepcopy(r);bad["resources"]["lib"][0]["values"]["isinit"]=True
    assert validate(p,bad,s)[0]["status"]=="BLOCKED_DEPENDENCIES"
    bad["steps_doc"]["steps"].reverse();bad["basis"].reverse()
    with pytest.raises(ValueError,match="late initialization"):
        validate(p,bad,s)


def test_project_capture_invokes_only_cli_reads_and_requires_exact_item():
    from sils_workflow.native_procedure import loopback, project_capture
    seen=[]
    def read(url,*cmd):
        seen.append(cmd)
        if cmd[:2]==("call","projects.get_project"):
            return {"project":{"id":2,"code":"fixture"}}
        if cmd[:2]==("project","context"):
            return {k:{"rows":[],"returned":0} for k in ("const","io","lib")}
        if cmd[:2]==("call","ai.list_signals"):
            return []
        if cmd[:2]==("item","show"):
            return {"item":{"id":77,"uuid":"x","sheet":"test","version":4,"steps":None}}
        if cmd[:2]==("steps","show"):
            return BLANK
        pytest.fail("unexpected operation")
    got=project_capture(loopback("http://localhost:8080"),2,[77],read)
    assert len(seen)==5 and got["items"][0]["version"]==4 and got["resources"]["io"]==[]
    with pytest.raises(ValueError,match="changed"):
        project_capture("http://localhost:8080",2,[78],read)
    with pytest.raises(ValueError,match="loopback"):
        loopback("http://localhost:8080@wrong.example")


def test_verified_matrix_uses_actual_field_handoff_not_trace_key(tmp_path):
    from sils_workflow.field_handoff import prepare
    from sils_workflow.native_procedure import bind_design
    s,p,r,a=base(tmp_path)
    d=load(a.design); value="5"*64; test="00017"
    d.update(test_id=None,basis="VERIFIED_MATRIX_PAIR",project_id="separate-matrix",objective_sha256=value,trace_key="NOT-PLATFORM-ID")
    stage2={"schema":"sils-workflow.matrix/1","purpose":"review_only","project_id":d["project_id"],
            "document":{"sha256":"a"*64},"rows":[{"objective_id":"A","objective_sha256":value,"purpose_ja":d["purpose_ja"]}]}
    stage2["integrity_sha256"]=digest(stage2);d["source_pins"]={"matrix_sha256":stage2["integrity_sha256"]}
    a.matrix=tmp_path/"matrix.json";a.field_handoff=tmp_path/"handoff.json";save(a.matrix,stage2)
    ref={"schema":"sils-workflow.field-capture/1","server":s["url"],"data":{"project":
         {"id":1,"code":"source","project_type":"silver"},"fields":[{"id":1,"field_key":"test_id","sheet":"test",
         "display_name":"テストID","display_order":0,"data_type":"text","is_active":True,"is_required":True,
         "is_readonly":False,"is_system":False,"options":[],"default_value":None,"validation_rule":{},"help_text":""}]}}
    mapping={"matrix_project_id":d["project_id"],"document_sha256":"a"*64,"reference_id":1,"reference_code":"source",
             "target_code":"target","bindings":{"test_id":"validation_id"},"case_ids":{"A":test}}
    h=prepare(ref,stage2,mapping,s["url"]);save(a.field_handoff,h)
    out=bind_design(a,d,s,test)
    assert out["item_uuid"]==s["target"]["items"][0]["uuid"] and out["test_id"]==test and out["objective_sha256"]==value
    assert out["field_handoff_sha256"]==digest(h) and out["matrix_sha256"]==stage2["integrity_sha256"]
    # Keep the test ID while changing mapped text on both the prepared and captured rows.
    # They still cannot override the independent stage-2 objective.
    for key in ("purpose", "upper_req_id"):
        altered = copy.deepcopy(h)
        altered["columns"]["test"].append(key)
        altered["preview"]["test"][0].append("different")
        save(a.field_handoff, altered)
        target = copy.deepcopy(s)
        target["target"]["items"][0][key] = "different"
        with pytest.raises(ValueError, match="mapped target field"):
            bind_design(a, d, target, test)
    save(a.field_handoff, h)
    d["packet_id"]=digest({k:v for k,v in d.items() if k!="packet_id"});save(a.design,d)
    a.interface_root=a.interface_manifest=None;a.out=tmp_path/"verified-native"
    packet(a)
    assert load(a.out/"packet.json")["row_binding"]==out
    for bad,word in ((dict(h,target_code="other"),"foreign"),(dict(h,blockers=["STOP"]),"foreign"),
                     (dict(h,review_index=[dict(h["review_index"][0],stage2_row_sha256="0"*64)]),"exact objective")):
        save(a.field_handoff,bad)
        with pytest.raises(ValueError,match=word):
            bind_design(a,d,s,test)
    save(a.field_handoff,h)
    with pytest.raises(ValueError,match="exact objective"):
        bind_design(a,d,s,"NOT-PLATFORM-ID")
    with pytest.raises(ValueError,match="not bound"):
        bind_design(a,dict(d,test_id=test),s,test)
