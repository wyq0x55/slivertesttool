"""Fictional event ledgers only. An M registration and an execution proof are distinct."""

from argparse import Namespace
from copy import deepcopy

import pytest

from sils_workflow import modify, native_surface
from sils_workflow.evidence import digest, hash_file
from sils_workflow.local_procedure import MODIFY_SURFACE
from sils_workflow.native_procedure import linked_gate, static_directions
from test_sils_flow import flow, second, start, target, transcript
from test_sils_workflow_procedures import cli, read, save, stage2

DEPLOYED = """modify(demo.In,In,1,0)
output(demo.Out,Out,1,0)
task_periodic(Dispatch,0.005,priority=10,coreNumber=0,delay=0)
replace(Dispatch,Tick)
run_in_modify(1)
"""
SOURCE = """int In, Out;
void Tick(void) {
    int level = In;
    Out = level > 1 ? 8 : 0;
}
"""


def rig(tmp, stage2, *, current=False):
    def matrix(**kwargs):
        return stage2(**kwargs, source=SOURCE, deployment=DEPLOYED)
    cmd, reply = start(tmp, matrix, bench=current)
    # This fixture starts as a legacy directional packet; only the new table selects /2.
    assert read(tmp / "surface/packet.json")["schema"] == native_surface.PACKET
    design = read(tmp / "design/packet.json")
    table = tmp / "engineering/ports.csv"
    table.write_text("direction,module,scope,source_symbol,native_path,type,address,unit,encoding,design_name,boundary_kind,boundary_level\n"
                     "modified,example.sil,global,In,demo.In,int32,0x1000,V,IDENTITY,demo.In,SOFTWARE,EXTERNAL\n"
                     "M,example.sil,global,Out,demo.Out,int32,0x1004,V,IDENTITY,demo.Out,SOFTWARE,EXTERNAL\n", "utf-8")
    for path in tmp.glob("*-ports.json"):
        mf = read(path)
        mf["files"][0]["sha256"] = hash_file(table)
        save(path, mf)
    ledger = {"schema": modify.SCHEMA, "project_id": "demo", "design_packet_id": design["packet_id"],
              "model": design["source_pins"]["model"], "registry_sha256": hash_file(table),
              "deployment": {"name": "rig.sbs", "sha256": hash_file(tmp/"rig.sbs")},
              "review_ref": "private:alias-review", "schedule_ref": "private:complete-order",
              "coverage": "ALL_WRITES_AND_ALIASES", "stimulus": {"record": 1, "line": 1},
              "observation": {"record": 2, "line": 2}, "events": [
                  {"op": "INJECT", "task": "runner", "storage": "0x1000"},
                  {"op": "READ", "task": "Dispatch", "storage": "0x1000", "code": 1, "line": 3, "task_line": 3},
                  {"op": "PUBLISH", "task": "Dispatch", "storage": "0x1004", "code": 1, "line": 4, "task_line": 3},
                  {"op": "OBSERVE", "task": "runner", "storage": "0x1004"}]}
    save(tmp/"trace.json", ledger)
    first = ["surface", "--design", tmp/"design/packet.json", "--interface-root", table.parent,
             "--interface-manifest", tmp/"design-ports.json"]
    proof = ["--matrix", tmp/"matrix/matrix.json", "--deployed-sbs", tmp/"rig.sbs", "--modify-trace", tmp/"trace.json"]
    folder = tmp / "modified"
    flow(*first, *proof, "--out", folder)
    packet = read(folder/"packet.json")
    assert packet["schema"] == MODIFY_SURFACE and packet["modify_sha256"] == digest(ledger)
    prompt = (folder/"prompt.txt").read_bytes()
    assert b"private:alias-review" not in prompt and b"replace(Dispatch" not in prompt
    reply["packet_id"] = packet["packet_id"]
    cmd[cmd.index("--surface")+1] = folder
    return packet, reply, ledger, first, cmd


def test_visible_only_static_and_unlinked_m_directions_fail_closed(tmp_path, stage2):
    packet, reply, trace, first, cmd = rig(tmp_path, stage2)
    folder = tmp_path/"visible"
    flow(*first, "--out", folder)
    p = read(folder/"packet.json")
    _, b = native_surface.validate(p, dict(reply, packet_id=p["packet_id"]))
    assert [x["state"] for x in b["requirements"]] == ["MODIFY_VISIBLE_ONLY"] * 2
    assert all(not x["modify_proposal"] and not x["runtime_paths"] for x in b["requirements"])
    table = (tmp_path/"engineering/ports.csv").read_text("utf-8")
    assert static_directions({"interface_evidence": [{"kind":"interface", "path":"ports.csv", "excerpt":table}]}) == {
        "demo.In": set(), "demo.Out": set()}
    with pytest.raises(ValueError, match="stale"):
        native_surface.validate(packet, reply, dict(trace, schedule_ref="other"))
    assert native_surface.validate(packet, reply, trace)[1]["modify_path"]["state"] == "MODIFY_STATIC_PATH"
    out = tmp_path/"halt"
    report = flow(*cmd, *transcript(tmp_path/"modified", reply, "fixture-a"), "--out", out)
    assert report["status"] == "NEEDS_BOUNDARY_EVIDENCE" and report["capability"] == "NOT_ALL_ROLES_PROVED"
    assert report["modify_path"] == "MODIFY_STATIC_PATH" and not (out/"prompt.txt").exists()
    assert not (out/"case.patch.json").exists()
    with (tmp_path/"engineering/ports.csv").open("a", encoding="utf-8") as f:
        f.write("M,example.sil,global,Hidden,demo.Hidden,int32,0x1001,V,IDENTITY,Hidden,SOFTWARE,INTERNAL\n")
    mf = read(tmp_path/"design-ports.json")
    trace["registry_sha256"] = mf["files"][0]["sha256"] = hash_file(tmp_path/"engineering/ports.csv")
    save(tmp_path/"design-ports.json",mf)
    save(tmp_path/"trace.json",trace)
    error = cli("flow", *first, "--matrix", tmp_path/"matrix/matrix.json", "--deployed-sbs", tmp_path/"rig.sbs",
                "--modify-trace", tmp_path/"trace.json", "--out", tmp_path/"clipped", ok=False)
    assert b"partial registry" in error.stderr


def test_reviewed_live_directional_evidence_and_same_deployment_required(tmp_path, stage2):
    packet, reply, trace, _, cmd = rig(tmp_path, stage2, current=True)
    _, bindings = native_surface.validate(packet, reply, trace)
    assert bindings["capability"] == "ALL_LISTED_ROLES_PROVED" and bindings["execution"] == "NOT_RUN"
    assert [r["runtime_paths"] for r in bindings["requirements"]] == [["demo.In"], ["demo.Out"]]
    scope, _ = target(tmp_path)
    response = transcript(tmp_path/"modified", reply, "fixture-a")
    cli("flow", *cmd, *scope, *response, "--out", tmp_path/"no-deployment", ok=False)
    proof = ["--deployed-sbs", tmp_path/"rig.sbs"]
    assert flow(*cmd, *scope, *response, *proof, "--out", tmp_path/"native")["status"] == "NEEDS_NATIVE_RESPONSE"
    check, answer = second(tmp_path)
    result = flow(*check, *transcript(tmp_path/"native", answer, "fixture-b"), "--out", tmp_path/"checked")
    assert result["status"] == "READY_FOR_AUTHORIZED_CLI_WRITE" and result["case_patch"]
    (tmp_path/"rig.sbs").write_bytes(b"modify(another,In)")
    cli("flow", *cmd, *scope, *response, *proof, "--out", tmp_path/"stale", ok=False)
    for role in (0, 1):
        lost = deepcopy(packet)
        lost["current_role_evidence"][role]["evidence_kind"] = "visible"
        lost["packet_id"] = digest({k:v for k,v in lost.items() if k!="packet_id"})
        _, b = native_surface.validate(lost, dict(reply, packet_id=lost["packet_id"]), trace)
        assert b["modify_path"]["state"] == "MODIFY_STATIC_PATH"
    linked = read(tmp_path/"native/packet.json")["semantic_handoff"]
    assert linked_gate(linked, [{"role":"stimulus", "frame":1}] * 2, {}) == ["MODIFY_EVENT_SCHEDULE_DIFFERS"]


def test_order_storage_alias_clock_and_overwrite_controls(tmp_path, stage2):
    p, reply, t, *_ = rig(tmp_path, stage2)
    design = read(tmp_path/"design/packet.json")
    args = Namespace(matrix=tmp_path/"matrix/matrix.json", deployed_sbs=tmp_path/"rig.sbs",
                     modify_trace=tmp_path/"trace.json")
    events = t["events"]
    for update in ({"review_ref": ""}, {"coverage":"PARTIAL"}, {"project_id":"other"},
                   {"registry_sha256":"a"*64}, {"model":dict(t["model"], version="new")},
                   {"stimulus":{"record":1,"line":2}}, {"events":events[::-1]},
                   {"events":[events[0], {"op":"WRITE"}, *events[1:]]},
                   *({"events":[events[0], dict(events[1], **u), *events[2:]]}
                     for u in ({"line":4},{"storage":"0x1001"},{"task":"other"},{"task_line":4}))):
        save(args.modify_trace, dict(t, **update))
        with pytest.raises(ValueError):
            modify.prepare(args, design, p)
    save(args.modify_trace, t)
    for bad in ({"address":"0x1002"},{"source_symbol":"In"},{"native_path":"demo.In"},
                {"scope":"local"},{"module":"other.dll"},{"type":"opaque"}):
        altered = deepcopy(p)
        altered["target_exports"][1]["fields"].update(bad)
        with pytest.raises(ValueError):
            modify.prepare(args, design, altered)
    altered = deepcopy(p)
    duplicate = deepcopy(altered["target_exports"][0])
    duplicate["fields"].update(address="0x0fff", source_symbol="alias", native_path="demo.alias")
    altered["target_exports"].append(duplicate)
    with pytest.raises(ValueError, match="overlapping"):
        modify.prepare(args, design, altered)
    for change in ({"unit":"mV"},{"encoding":"ACTIVE_LOW"}):
        altered = deepcopy(p)
        altered["target_exports"][0]["scalar"].update(change)
        if "encoding" in change:
            with pytest.raises(ValueError):
                modify.prepare(args, design, altered)
        else:
            modify.prepare(args, design, altered)
            altered["packet_id"] = digest({k:v for k,v in altered.items() if k!="packet_id"})
            _, b = native_surface.validate(altered,dict(reply,packet_id=altered["packet_id"]),t)
            assert b["modify_path"]["state"] == "TRACE_NOT_MATCHED"
    for source in ("In = 0; int level = In;", "int level = In2;", "/* int level = In; */", "int level = 0;"):
        altered = deepcopy(p)
        altered["code"][0]["excerpt"] = altered["code"][0]["excerpt"].replace("int level = In;", source)
        with pytest.raises(ValueError):
            modify.prepare(args, design, altered)


def test_storage_type_bounds_and_no_implicit_numeric_encoding():
    assert modify._fits("255","uint8") and not modify._fits("256","uint8")
    assert not modify._fits("-1","uint8") and not modify._fits("1.5","int32")
    assert not modify._fits("ON","uint8") and not modify._fits("0.1","float32")


@pytest.mark.parametrize("hidden", ["modify(extra,In)", "input(In)", 'output(other,"In",1,0)',
                                     "modify(other,unit::In,1,0)", "modify(demo.In,Other)"])
def test_unregistered_second_deployment_alias_is_ambiguous(hidden):
    sbs = modify._directives((DEPLOYED+hidden+"\n").encode())
    rec = {"fields":{"native_path":"demo.In","source_symbol":"In","module":"example.sil"}}
    with pytest.raises(ValueError, match="ambiguous deployed alias"):
        modify._port(sbs, {"line":1}, rec, {"modify"})


def test_only_the_deployed_destination_before_read_bridge_is_supported(tmp_path, stage2):
    packet, _, trace, *_ = rig(tmp_path, stage2)
    args = Namespace(matrix=tmp_path/"matrix/matrix.json", deployed_sbs=tmp_path/"rig.sbs",
                     modify_trace=tmp_path/"trace.json")
    # Fictional second binary; modify framing is checked against the same ordered member digest.
    m = read(args.matrix)
    deployment = (DEPLOYED.replace("demo.In,In", "demo.In,sensor::Sender")
                  + "sub_module(sensor.dll)\nmodify(demo.Channel,In,1,0)\n"
                  + "sub_module_connection(In,sensor::Sender,Dispatch)\n")
    args.deployed_sbs.write_text(deployment, encoding="utf-8")
    member = trace["deployment"] = {"name":"rig.sbs", "sha256":hash_file(args.deployed_sbs)}
    m["model_files"] = [x for x in m["model_files"] if x["name"] != "rig.sbs"] + [
        member, {"name":"sensor.dll", "sha256":"1"*64}]
    m["model"]["sha256"] = digest(m["model_files"])
    trace["model"] = packet["source_pins"]["model"] = m["model"]
    m["integrity_sha256"] = digest({k:v for k,v in m.items() if k!="integrity_sha256"})
    packet["source_pins"]["matrix_sha256"] = m["integrity_sha256"]
    save(args.matrix,m)
    records = packet["target_exports"]
    target = deepcopy(records[0])
    target["id"] = 3
    target["fields"]["native_path"] = "demo.Channel"
    records.append(target)
    records[0]["fields"].update(source_symbol="Sender",module="sensor.dll")
    trace["events"].insert(1, {"op":"BRIDGE","task":"Dispatch","storage":"0x1000",
                               "line":7,"record":3,"connection_line":8})
    save(args.modify_trace,trace)
    design = read(tmp_path/"design/packet.json")
    assert modify.prepare(args,design,packet) == trace
    trace["events"][1]["task"] = "Tick"
    save(args.modify_trace,trace)
    with pytest.raises(ValueError, match="bridge"):
        modify.prepare(args,design,packet)
    trace["events"].pop(1)
    save(args.modify_trace,trace)
    with pytest.raises(ValueError, match="bridge"):
        modify.prepare(args,design,packet)
