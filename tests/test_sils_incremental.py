"""Fictional operator inputs. No target connection, actual model response, or test execution."""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from sils_workflow import incremental as inc
from sils_workflow.evidence import digest, hash_file
from sils_workflow.native_procedure import seal
from test_sils_flow import start, target, transcript
from test_sils_workflow_procedures import cli, read, save, stage2


def update(root, **metadata):
    m, h = read(root/"matrix/matrix.json"), read(root/"plan.json")
    index = dict(schema=inc.INDEX, project_id=m["project_id"], matrix_sha256=m["integrity_sha256"],
                 handoff_sha256=digest(h), rows=[dict(test_id=x["validation_id"], **metadata.get(x["objective_id"], {}))
                                               for x in h["review_index"]])
    save(root/"index.json", index)


@pytest.fixture
def fixture(tmp_path, stage2):
    start(tmp_path, stage2)
    target(tmp_path)
    (tmp_path/"example.docx").write_bytes(b"demo doc")
    update(tmp_path)
    return SimpleNamespace(document=tmp_path/"example.docx", objectives=tmp_path/"checked.json",
        matrix=tmp_path/"matrix/matrix.json", evidence=tmp_path/"e.json", handoff=tmp_path/"plan.json",
        index=tmp_path/"index.json", code_root=tmp_path/"src", model_file=[tmp_path/"example.sil"],
        capture=tmp_path/"before.json", registry=tmp_path/"engineering/ports.csv", compile_config=None,
        deployed_sbs=None)


def resave(base, **kw):
    return seal({**{k:v for k,v in base.items() if k != "sha256"}, **kw})


def test_cli_replay_and_per_step_dependency_graph(tmp_path, fixture):
    d = tmp_path/"review"
    cli("review", "pack", "--design", tmp_path/"design/packet.json", "--interface-root", tmp_path/"engineering",
        "--interface-manifest", tmp_path/"design-ports.json", "--out", d)
    p = read(d/"packet.json")
    r = dict(packet_id=p["packet_id"], gaps=[], assumptions=[],
        steps_doc=dict(input_signals=[["入力","demo.In"]], expected_signals=[["出力","demo.Out"]],
                       steps=[dict(no=1, inputs=["3"], expecteds=[">= 2"], timing="10 ms 以内")]),
        basis=[dict(no=1, design_claims=[1,2], oracle_claims=[2])],
        resources=dict(const=[], lib=[], io=[
            dict(values={"io_name":k, "io_path":"demo."+k}, design_claims=[i], code_refs=[1], interface_refs=[1])
            for i,k in enumerate(("In", "Out"), 1)]))
    cli("review", "check", "--packet", d/"packet.json", "--prompt", d/"prompt.txt",
        *transcript(d,r,"fixture-review"), "--out", tmp_path/"checked")
    update(tmp_path, a=dict(review=dict(packet="review/packet.json", prompt="review/prompt.txt",
                                         result="checked/review.json")))
    args = ["incremental", "freeze"]
    for key, path in vars(fixture).items():
        if path:
            args.extend(["--"+key.replace("_","-"), path[0] if isinstance(path,list) else path])
    path = tmp_path/"base.json"
    result = cli(*args, "--out", path)
    assert json.loads(result.stdout)["platform_writes"] == 0 and b"demo.In" not in result.stdout
    assert inc.freeze(fixture) == read(path)
    row = read(path)["rows"]["00-X9"]
    assert row["review_status"] == "REVIEW_ONLY" and len(row["steps"]) == 1
    assert row["steps"][0]["input"][0] in row["resources"] and row["steps"][0]["expected"]
    assert row["steps"][0]["observation"][0] in row["resources"] and row["steps"][0]["clock"]
    cli(*args, "--out", path, ok=False)
    output = tmp_path/"plan2.json"
    cli("incremental", "diff", "--before", path, "--after", path, "--out", output)
    assert read(output)["regenerate"] == [] and read(output)["unchanged"] == ["00-X2","00-X9"]
    table = fixture.registry.read_bytes()
    fixture.registry.write_bytes(table + b"\n")
    with pytest.raises(ValueError, match="foreign typed"):
        inc.freeze(fixture)
    fixture.registry.write_bytes(table)
    (d/"prompt.txt").write_bytes((d/"prompt.txt").read_bytes()+b" ")
    with pytest.raises(ValueError):
        inc.freeze(fixture)


def test_design_threshold_changes_only_dependent_row(tmp_path, fixture):
    old = inc.freeze(fixture)
    # Rebuild the matrix and handoff rather than patching the stage-2 decision.
    o, e = read(fixture.objectives), read(fixture.evidence)
    fixture.document.write_bytes(b"new demo doc")
    o["document"]["sha256"] = e["document_sha256"] = hash_file(fixture.document)
    claim = o["objectives"][0]["expected"][0]
    claim["quote"] = claim["quote"].replace("10 ms","12 ms")
    for obj, b in zip(o["objectives"], e["bindings"]):
        b.update(objective_sha256=digest(obj), document_sha256=e["document_sha256"])
    e["bindings"][0]["signal_links"][1]["quote"] = claim["quote"]
    save(fixture.objectives,o)
    save(fixture.evidence,e)
    cli("matrix","build","--objectives",fixture.objectives,"--evidence",fixture.evidence,
        "--code-root",fixture.code_root,"--capabilities",tmp_path/"c.json","--model-file",fixture.model_file[0],
        "--out",tmp_path/"new")
    fixture.matrix.write_bytes((tmp_path/"new/matrix.json").read_bytes())
    target(tmp_path)
    update(tmp_path)
    plan = inc.impact(old,inc.freeze(fixture))
    assert plan["regenerate"] == ["00-X9"] and plan["unchanged"] == ["00-X2"]
    assert plan["rows"][1]["rederive_oracle"] and "ORACLE_CHANGED" in plan["rows"][1]["reasons"]
    update(tmp_path, a={"ownership":"REVIEWED"})
    collision = inc.impact(old, inc.freeze(fixture))
    assert collision["regenerate"] == [] and collision["rows"][1]["status"] == "NEEDS_REVIEW"


def test_clock_transport_compile_and_manual_edits_are_not_oracles(tmp_path, fixture):
    update(tmp_path, b={"ownership":"REVIEWED"})
    old = inc.freeze(fixture)
    check = inc.impact(old, old)
    assert check["rows"][0]["status"] == "ALREADY_REVIEWED"
    sbs = inc.impact(old, resave(old, versions=dict(old["versions"], sbs=digest("rerouted"))))
    assert sbs["regenerate"] == ["00-X9"] and not any(r["rederive_oracle"] for r in sbs["rows"])
    fixture.compile_config = tmp_path/"compiler.txt"
    fixture.compile_config.write_text("example flags")
    flags = inc.impact(old, inc.freeze(fixture))
    assert flags["rows"][1]["reasons"] == ["COMPILE_CHANGED"]
    captured = read(fixture.capture)
    captured["target"]["items"][0].update(version=5,steps={"input_signals":[],"expected_signals":[],
        "steps":[{"no":1,"operation":"人工確認"}]})
    save(fixture.capture,resave(captured))
    edited = inc.impact(old, inc.freeze(fixture))
    assert edited["regenerate"] == [] and "TARGET_DRIFT" in edited["rows"][1]["reasons"]
    assert "PRESERVE_EXISTING" in edited["rows"][1]["reasons"]


def test_append_remove_id_drift_and_narrow_dependencies(fixture):
    old = inc.freeze(fixture)
    a, b = old["rows"]["00-X9"], old["rows"]["00-X2"]
    only = resave(old, rows={"00-X9":a})
    assert inc.impact(only, old)["regenerate"] == ["00-X2"]
    deletion = inc.impact(old, only)
    assert not deletion["regenerate"] and "REMOVED_PRESERVE" in deletion["rows"][0]["reasons"]
    renamed = resave(old, rows={"00-X2":b, "new":a})
    plan = inc.impact(old, renamed)
    assert not plan["regenerate"] and "IDENTITY_COLLISION" in plan["rows"][-1]["reasons"]
    other = dict(b,code=["other.h"],ports=["other.volt"])
    split = resave(old, rows={"00-X9":a,"00-X2":other})
    for key in ("source_files", "registry"):
        changed = resave(split, **{key:{k:digest("change") for k in split[key]}})
        plan = inc.impact(split,changed)
        assert plan["regenerate"] == ["00-X9"] and not plan["rows"][1]["rederive_oracle"]
    corrupt = deepcopy(old)
    corrupt["rows"]["00-X2"]["oracle"] = "stale"
    with pytest.raises(ValueError):
        inc.impact(old,corrupt)


def test_direct_artifact_guards_and_bad_references(tmp_path, fixture):
    for path in (fixture.document, fixture.model_file[0], fixture.code_root/"example.c", fixture.handoff):
        original = path.read_bytes()
        path.write_bytes(b"{}")
        with pytest.raises((ValueError,KeyError)):
            inc.freeze(fixture)
        path.write_bytes(original)
    for bad in ({"ports":["ghost"]},{"source_files":["../src/example.c"]},{"ownership":"APPROVED"},
                {"review":dict(packet="../escape",result="other",prompt="sample")}):
        update(tmp_path, a=bad)
        with pytest.raises(ValueError):
            inc.freeze(fixture)
    update(tmp_path)
    fixture.deployed_sbs = tmp_path/"foreign.sbs"
    fixture.deployed_sbs.write_bytes(b"")
    with pytest.raises(ValueError):
        inc.freeze(fixture)


def test_used_installed_constants_and_unresolved_references_are_protected(fixture):
    snap = read(fixture.capture)
    target = snap["target"]
    target["resources"]["const"] = [dict(const_name="Floor", const_value="2"),
                                    dict(const_name="NotUsed", const_value="7")]
    target["items"][0]["steps"] = dict(input_signals=[["入力","demo.In"]],expected_signals=[["出力","demo.Out"]],
        steps=[dict(no=1,inputs=["1"],expecteds=[">= Floor"],timing="10 ms 以内")])

    def freeze():
        save(fixture.capture,resave(snap))
        return inc.freeze(fixture)

    old = freeze()
    target["resources"]["const"][1]["const_value"] = "8"
    assert inc.impact(old,freeze())["rows"][1]["status"] == "PRESERVE_MANUAL"
    target["resources"]["const"][0]["const_value"] = "3"
    change = inc.impact(old,freeze())["rows"][1]
    assert change["status"] == "NEEDS_REVIEW" and not change["rederive_oracle"]
    assert change["affected_resources"] == [inc.resource_id("const","Floor")]
    target["resources"]["const"].clear()
    bad = freeze()
    assert bad["rows"]["00-X9"]["resource_conflict"]
    assert inc.impact(bad,bad)["rows"][1]["status"] == "NEEDS_REVIEW"


def test_direct_sbs_route_and_schedule_scope(tmp_path, fixture):
    def routes(backing="In", clock="0.005"):
        sbs = tmp_path/"demo.sbs"
        sbs.write_text(f"modify(demo.In,{backing},1,0)\noutput(Aux.Out,Other,1,0)\n"
                       f"task_periodic(Tick,{clock})\n", "utf-8")
        files = inc.model_inputs([sbs])
        return inc.routing(sbs,files), digest(files)

    update(tmp_path)
    old = inc.freeze(fixture)
    old["rows"]["00-X2"]["ports"] = ["Aux.Out"]

    def simulated_revision(*args):
        deployment, fingerprint = routes(*args)
        return resave(old, routes=deployment, versions=dict(old["versions"], sbs=fingerprint))

    before = simulated_revision()
    diff = inc.impact(before,simulated_revision("Incoming"))
    assert diff["regenerate"] == ["00-X9"] and diff["unchanged"] == ["00-X2"]
    assert diff["rows"][1]["reasons"] == ["SBS_ROUTE_CHANGED"]
    assert not diff["rows"][1]["rederive_oracle"]
    for ambiguous in (simulated_revision("Other"), simulated_revision("Incoming","0.01")):
        assert inc.impact(before,ambiguous)["regenerate"] == ["00-X2","00-X9"]


def test_scene_partial_retry_to_sealed_impact_plan(tmp_path, fixture):
    from test_sils_batch_review import check, request, shared
    index = tmp_path/"scene-index.json"
    cli("incremental","init","--objectives",fixture.objectives,"--matrix",fixture.matrix,
        "--handoff",fixture.handoff,"--out",index)
    fixture.index = index
    packets, replies = [], []
    for oid in ("a", "b"):
        design = tmp_path/("design-"+oid)
        cli("local_procedure","pack","--objectives",fixture.objectives,"--matrix",fixture.matrix,
            "--code-root",fixture.code_root,"--objective",oid,"--out",design)
        manifest = read(tmp_path/"design-ports.json")
        manifest["design_packet_id"] = read(design/"packet.json")["packet_id"]
        save(tmp_path/"manifest.json",manifest)
        folder = tmp_path/("single-"+oid)
        cli("review","pack","--design",design/"packet.json","--interface-root",fixture.registry.parent,
            "--interface-manifest",tmp_path/"manifest.json","--out",folder)
        packet = read(folder/"packet.json")
        assert packet["test_id"] is None
        packets.append(packet)
        replies.append(dict(packet_id=packet["packet_id"], gaps=[], assumptions=[],
            steps_doc=dict(input_signals=[["入力","demo.In"]],expected_signals=[["出力","demo.Out"]],
                           steps=[dict(no=1,inputs=["3"],expecteds=[">= 2"],timing="10 ms 以内")]),
            basis=[dict(no=1,design_claims=[1,2],oracle_claims=[2])],
            resources=dict(const=[],lib=[],io=[
                dict(values={"io_name":k,"io_path":"demo."+k},design_claims=[i],code_refs=[1],interface_refs=[1])
                for i,k in enumerate(("In","Out"),1)])))
        shared(replies[-1])
    batch = request(tmp_path,packets)
    archive = tmp_path/"archive"
    check(batch,replies[:1],archive)
    save(index,dict(read(index),batches=["archive"]))
    before = inc.freeze(fixture)
    assert inc.impact(before,before)["retryable"] == ["00-X2"]
    retry = tmp_path/"retry"
    cli("batch_review","retry","--checked",archive,"--out",retry)
    check(retry,replies[1:],tmp_path/"second")
    save(index,dict(read(index),batches=["archive","second"]))
    after = inc.freeze(fixture)
    assert after["rows"]["00-X9"] == before["rows"]["00-X9"]
    assert after["rows"]["00-X2"]["retried"] and not inc.impact(before,after)["retryable"]
    assert after["scenes"]["voltage"]["shared"][inc.resource_id("lib","Check")] == ["00-X2","00-X9"]
    assert after["rows"]["00-X2"]["steps"][1]["const"] == [inc.resource_id("const","LIMIT")]
    for bad in (["second"],["archive","archive"],["archive","second","second"]):
        save(index,dict(read(index),batches=bad))
        with pytest.raises((KeyError,ValueError)):
            inc.freeze(fixture)
