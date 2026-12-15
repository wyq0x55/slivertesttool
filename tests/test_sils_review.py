"""Fictional local review envelopes only; no real inference, service or approval."""

import json
from copy import deepcopy

import pytest

from sils_workflow import review
from sils_workflow.evidence import digest, hash_file
from sils_workflow.native_procedure import READY, sealed
from test_sils_flow import transcript
from test_sils_workflow_procedures import cli, read, save


@pytest.fixture
def sample(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    code = src/"rig.c"
    code.write_text("int Drive, Indicator;\nvoid tick(void) { Indicator = Drive == 4 ? 6 : 0; }", encoding="utf-8")
    save(tmp_path/"row.json", {"project_id":"demo", "objective_id":"one", "test_id":"001", "purpose_ja":"表示確認",
        "claims":[{"field":"stimuli","ref":"A","quote":"Drive を 1 V 以上 5 V 以下の整数から選んで設定する。"},
                  {"field":"expected","ref":"B","quote":"入力設定後 15 ms 以内に Indicator が 2 V 以上になること。"}],
        "code_refs":[{"path":"rig.c","line_start":1,"line_end":2,"sha256":hash_file(code)}]})
    cli("local_procedure","pack","--unverified-row",tmp_path/"row.json","--code-root",src,"--out",tmp_path/"design")
    design = tmp_path/"design/packet.json"
    table = src/"ports.csv"
    table.write_text("module,scope,source_symbol,native_path,type,direction,design_name\n"
                     "rig,global,Drive,lab.drive,int32,M,Drive\n"
                     "rig,global,Indicator,lab.indicator,int32,output,Indicator\n",encoding="utf-8")
    save(tmp_path/"interface.json", {"schema":"sils-workflow.native-interface-evidence/1","project_id":"demo",
        "design_packet_id":read(design)["packet_id"],"files":[{"path":"ports.csv","kind":"interface",
        "line_start":1,"line_end":3,"sha256":hash_file(table)}]})
    folder = tmp_path/"prompt"
    cli("review","pack","--design",design,"--interface-root",src,"--interface-manifest",tmp_path/"interface.json",
        "--out",folder)
    p = read(folder/"packet.json")
    r = {"packet_id":p["packet_id"], "assumptions":[], "gaps":["DIRECTION_UNPROVEN"],
         "steps_doc":{"input_signals":[["電圧","lab.drive"]],"expected_signals":[["表示","lab.indicator"]],
                      "steps":[{"no":1,"inputs":["4"],"expecteds":[">= 2"],"timing":"15 ms 以内"}]},
         "basis":[{"no":1,"design_claims":[1,2],"oracle_claims":[2]}],
         "resources":{"const":[],"lib":[],"io":[
             {"values":{"io_name":name,"io_path":"lab."+name},"design_claims":[i],"code_refs":[1],"interface_refs":[1]}
             for i,name in enumerate(("drive","indicator"),1)]}}
    return p,r


def test_cli_receipt_scope_view_and_no_executable_files(tmp_path, sample):
    p, r = sample
    root = tmp_path/"prompt"
    args = ["review","check","--packet",root/"packet.json","--prompt",root/"prompt.txt",
            *transcript(root,r,"fictional-review")]
    result = cli(*args,"--out",tmp_path/"out")
    assert b"lab.drive" not in result.stdout+result.stderr
    report = json.loads(result.stdout)
    assert report["status"]=="REVIEW_ONLY" and report["execution"]=="NOT_RUN" and not report["platform_writes"]
    assert {"UNVERIFIED_ROW","DIRECTION_UNVERIFIED","RUNTIME_NOT_VERIFIED"} <= set(report["flags"])
    assert report["inputs"] == report["expecteds"] == 1
    assert {f.name for f in (tmp_path/"out").iterdir()} == {"review.json","review.txt"}
    record = sealed(read(tmp_path/"out/review.json"),review.RESULT)
    assert record["candidate"] == r and not record["authorized"]
    with pytest.raises(ValueError):
        sealed(record,READY)
    assert "未写入" in (tmp_path/"out/review.txt").read_text("utf-8")
    (root/"prompt.txt").write_bytes((root/"prompt.txt").read_bytes() + b" ")
    cli(*args,"--out",tmp_path/"bad",ok=False)
    assert not (tmp_path/"bad").exists()


def test_explicit_assumption_required_for_tentative_value(sample):
    p,r=sample
    p["claims"][0]["quote"]="Drive を試験状態に切り替える。"
    p["packet_id"]=r["packet_id"]=digest({k:v for k,v in p.items() if k!="packet_id"})
    with pytest.raises(ValueError,match="tentative"):
        review.validate(p,r)
    note={"no":1,"claim":1,"code_refs":[1],"hypothesis":"試験状態の符号を 4 と仮定","verify":"外部端子の符号表を照合"}
    r["assumptions"]=[note]
    assert review.validate(p,r)["tentative_inputs"]==1
    for bad in ({"no":2},{"claim":2},{"verify":""},{"code_refs":[]},{"code_refs":[8]}):
        with pytest.raises(ValueError):
            review.validate(p,dict(r,assumptions=[dict(note,**bad)]))
    r["steps_doc"]["steps"][0]["inputs"]=["9"]
    with pytest.raises(ValueError,match="tentative"):
        review.validate(p,r)


def test_review_skeleton_and_unresolved_case_are_distinct(sample):
    p,r=sample
    r["steps_doc"]["steps"][0].update(inputs=[None],expecteds=[None],timing=None,operation="前状態を維持することを確認")
    info=review.validate(p,r)
    assert info["null_cells"]==2 and info["inputs"]==info["expecteds"]==0
    assert {"NO_NUMERIC_ASSERTION","NO_NUMERIC_STIMULUS","TIMING_UNRESOLVED","TEXT_ONLY_STEP"}<=set(info["flags"])
    r.update(steps_doc=None,basis=[],resources={"const":[],"lib":[],"io":[]})
    assert review.validate(p,r)["status"]=="UNRESOLVED"
    with pytest.raises(ValueError):
        review.validate(p,dict(r,gaps=[]))


def test_reject_fabricated_or_ambiguous_cells_and_references(sample):
    p,r=sample
    for bad in ({"inputs":["6"]},{"inputs":["UNKNOWN"]},{"inputs":[]},{"inputs":["Drive=4"]},
                {"expecteds":[">= 6"]},{"expecteds":["<= 2"]},{"expecteds":["== 15"]},
                {"timing":"5 ms 以内"},{"timing":"15 ms 維持"},{"subroutine":"Unknown"},{"approved":True}):
        x=deepcopy(r)
        x["steps_doc"]["steps"][0].update(bad)
        with pytest.raises(ValueError):
            review.validate(p,x)
    for bad in ({"packet_id":"other"},{"status":"READY"},{"basis":[dict(r["basis"][0],oracle_claims=[1])]},
                {"resources":dict(r["resources"],io=[])},{"steps_doc":dict(r["steps_doc"],input_signals=[["x","lab.indicator"]])}):
        with pytest.raises(ValueError):
            review.validate(p,dict(r,**bad))


def test_only_referenced_ordinary_lib_and_independent_constant(sample):
    p,r=sample
    r["steps_doc"]["steps"][0]["expecteds"]=[">= MIN_V"]
    r["resources"]["const"]=[{"values":{"const_name":"MIN_V","const_value":"2"},"code_refs":[],"design_claims":[2]}]
    routine={"values":{"lib_func":"Check","lib_name":"確認","lib_value":"表示確認","lib_stb":r["steps_doc"],"isinit":False},
             "basis":r["basis"],"code_refs":[1],"design_claims":[1,2]}
    r["resources"]["lib"]=[routine]
    r["steps_doc"]={"input_signals":[],"expected_signals":[],"steps":[{"no":1,"inputs":[],"expecteds":[],"subroutine":"Check"}]}
    assert review.validate(p,r)["proposed"]=={"io":2,"lib":1,"const":1}
    for change in ({"isinit":True},{"lib_para":"p=1"},{"lib_func":"Missing"}):
        bad=deepcopy(r)
        bad["resources"]["lib"][0]["values"].update(change)
        with pytest.raises(ValueError):
            review.validate(p,bad)
    r["resources"]["const"][0].update(values={"const_name":"MIN_V","const_value":"6"},design_claims=[1],code_refs=[1])
    with pytest.raises(ValueError):
        review.validate(p,r)


def test_serial_triage_stops_third_distinct_response_not_duplicate(tmp_path, sample):
    p, r = sample
    r["steps_doc"]["steps"][0]["expecteds"] = [">= 6"]
    folder = tmp_path/"prompt"
    base = ["review", "triage", "--packet", folder/"packet.json", "--prompt", folder/"prompt.txt"]
    previous = []
    for n in range(1, 4):
        wire = transcript(folder, r, f"fictional-serial-{n}")
        out = tmp_path/f"serial-{n}"
        args = [*base, *wire, *previous]
        status = json.loads(cli(*args, "--out", out).stdout)
        assert status["status"] == ("STOP" if n == 3 else "REPAIR")
        assert status["location"] == "steps_doc.steps[1].expecteds[1]"
        assert status["consecutive"] == n and status["execution"] == "NOT_RUN"
        previous = ["--previous", out/"triage.json"]
        cli(*base, *wire, *previous, "--out", tmp_path/f"dup-{n}", ok=False)
        assert not (tmp_path/f"dup-{n}").exists()
    cli(*base, *transcript(folder, r, "fictional-after-stop"), *previous,
        "--out", tmp_path/"restart", ok=False)
    assert not (tmp_path/"restart").exists()


def test_serial_triage_missing_oracle_requests_evidence(sample):
    p, r = sample
    r["steps_doc"]["steps"][0]["expecteds"] = [None]
    assert review.serial_finding(p, r)[:2] == ("INDEPENDENT_EXPECTATION_MISSING", "steps_doc")
