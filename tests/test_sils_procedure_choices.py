"""Fictional only: local Qwen chooses operands; the checker must never fill in a missing answer."""

from copy import deepcopy

import pytest

from test_sils_local_procedure import bench_file
from test_sils_workflow_procedures import OUT, cli, read, save, stage2
from sils_workflow.local_procedure import LEGACY, blobhash, judge, render, sources
from sils_workflow.procedure_choices import domain, validate_value

RANGE = "時刻 0 ms に demo.In を 1 V 以上 5 V 以下の整数から選んで設定する。"


def current(tmp, pair):
    d = tmp/"v2"
    cli("local_procedure", "pack", "--objectives", pair[0], "--matrix", pair[1], "--objective", "a",
        "--code-root", tmp/"src", "--current-bench", bench_file(tmp,read(pair[1])), "--out", d)
    return read(d/"packet.json")


def choose(p, value, expected=OUT):
    i = next(c["id"] for c in p["claims"] if c["field"] == "stimuli")
    o = next(c["id"] for c in p["claims"] if c["field"] == "expected")
    return {"packet_id":p["packet_id"],"testability":p["testability"],"steps":[],"findings":[],
            "cases":[{"inputs":[{"claim":i,"signal":"demo.In","value":value,"unit":"V"}],
                      "checks":[{"claim":o,"signal":"demo.Out","expect":expected}]}]}


def unknown(tmp, claims):
    row = {"project_id":"fixture","test_id":"0042","objective_id":"one","purpose_ja":"確認する。",
           "claims":claims, "code_refs":[]}
    f, d = tmp/"row.json", tmp/"packet"
    save(f,row)
    cli("local_procedure", "pack", "--unverified-row", f, "--out", d)
    return read(d/"packet.json")


def test_choice_is_made_by_the_model_with_no_single_precomputed_answer(tmp_path,stage2):
    p = current(tmp_path,stage2(input_text=RANGE))
    assert p["schema"].endswith("/2") and p["step_mode"] == "QWEN_SELECTS_OPERANDS"
    assert p["verified_parameters"] is None and p["choice_rules"][0]["value_kind"] == "INTEGER_INTERVAL"
    assert "value" not in p["choice_rules"][0]  # no prescribed test pick
    for v in ("1","3","5"):
        answer = choose(p,v)
        r = judge(p,answer)
        s,c = r["steps"]
        assert s["value"] == v and s["path"] == "demo.In" and s["at_ms"] == "0"
        assert (c["value"],c["unit"],c["comparison"],c["at_ms"]) == ("2","V","GE","10")
        assert s["evidence_ref"] == "fixture:runtime#stimuli" and c["evidence_ref"] == "fixture:runtime#expected"
        assert r["cases"][0]["status"] == "GROUNDED_CASE_DRAFT" and not r["runnable"]
        assert f"{v} V" in render(r)
    a,b = choose(p,"1"),choose(p,"5")
    a["cases"] += b["cases"]
    r = judge(p,a)
    assert r["status"] == "REVIEWABLE_CASE_SET" and not r["steps"] and [c["steps"][0]["value"] for c in r["cases"]] == ["1","5"]
    a["cases"].append(a["cases"][0])
    with pytest.raises(ValueError):
        judge(p,a)


def test_circular_answer_role_swaps_and_manufactured_input_are_rejected(tmp_path,stage2):
    p = current(tmp_path,stage2(input_text=RANGE))
    for v in ("0","6","2.2","nan","1 or 5"):
        with pytest.raises(ValueError):
            judge(p,choose(p,v))
    positive = choose(p,"3")
    for cell, key, val in (("inputs","unit","mV"),("inputs","signal","demo.Out"),("checks","signal","demo.In"),
                           ("checks","expect","実装の出力が3 Vなので3 Vを期待する。"),("checks","expect","2 V"),
                           ("checks","expect","時刻 10 ms に demo.Out が 2 V 以下であること。"),
                           ("checks","claim",1),("inputs","claim",2)):
        bad = deepcopy(positive)
        bad["cases"][0][cell][0][key] = val
        with pytest.raises(ValueError):
            judge(p,bad)
    bad = dict(positive,steps=[{"operation":"SET","value":"999"}])
    with pytest.raises(ValueError):
        judge(p,bad)


def test_realistic_unbound_case_keeps_design_and_separate_unknown_io(tmp_path):
    condition = "点火スイッチを切り替える。"
    expected = "警告灯が消灯すること（監視停止中を除く）。"
    p = unknown(tmp_path,[{"ref":"P1","field":"stimuli","quote":condition},{"ref":"P2","field":"expected","quote":expected}])
    answer = {"packet_id":p["packet_id"],"testability":"NEEDS_EVIDENCE","steps":[],
              "findings":[{"kind":"MISSING_RUNTIME_WRITE","claim":1,"code":None}],
              "cases":[{"inputs":[{"claim":1,"signal":"点火スイッチ","value":condition,"unit":None}],
                        "checks":[{"claim":2,"signal":"警告灯","expect":expected}]}]}
    r = judge(p,answer)
    c, = r["cases"]
    assert r["test_id"] == "0042" and r["status"] == "BLOCKED" and not r["steps"] and not c["steps"]
    assert c["inputs"][0]["value_basis"] == "DESIGN_CLAUSE_ONLY" and c["checks"][0]["expect"] == expected
    assert "INPUT_WRITE_EVIDENCE" in c["gaps"] and "OUTPUT_READ_EVIDENCE" in c["gaps"]
    assert condition in render(r) and expected in render(r) and "実行不可" in render(r)
    for val in ("7","ON","500 ms"):
        bad = deepcopy(answer)
        bad["cases"][0]["inputs"][0]["value"] = val
        with pytest.raises(ValueError):
            judge(p,bad)


def test_missing_oracle_is_explicitly_unknown_not_an_execution_result(tmp_path):
    p = unknown(tmp_path,[{"ref":"P1","field":"stimuli","quote":"入力を与える。"}])
    answer = {"packet_id":p["packet_id"],"testability":"NEEDS_EVIDENCE","steps":[],
              "findings":[{"kind":"MISSING_ORACLE","claim":None,"code":None}],
              "cases":[{"inputs":[{"claim":1,"signal":None,"value":None,"unit":None}],
                        "checks":[{"claim":None,"signal":None,"expect":None}]}]}
    r = judge(p,answer)
    assert "INDEPENDENT_EXPECTATION" in r["cases"][0]["gaps"]
    for v in ("テスト実測は42なので42", "入力を与える。"):
        bad = deepcopy(answer)
        bad["cases"][0]["checks"][0].update(claim=1,expect=v)
        with pytest.raises(ValueError):
            judge(p,bad)


def test_readonly_receipt_never_proves_a_write(tmp_path,stage2):
    p = current(tmp_path,stage2(input_text=RANGE))
    # Stand in for a partial current evidence packet. The design name stays visible but is not writable.
    from sils_workflow.evidence import digest
    for x in p["known_signals"]:
        if x["role"] == "stimulus":
            x.update(role="observation",evidence_kind="runtime_read")
    p["packet_id"] = digest({k:v for k,v in p.items() if k!="packet_id"})
    r = judge(p,choose(p,"3"))
    assert r["cases"][0]["inputs"][0]["runtime_path"] is None and not r["steps"]
    assert r["cases"][0]["checks"][0]["runtime_path"] == "demo.Out"


def test_enum_and_nonliteral_boundaries_and_archived_receipt_protocol():
    rule = domain("mode を OFF、STANDBY または ON から選んで設定する。")
    validate_value(rule,"STANDBY",None)
    with pytest.raises(ValueError):
        validate_value(rule,"RESET",None)
    for unsupported in (RANGE + " ただし停止中を除く。", "禁止：" + RANGE, RANGE.replace("以上", "以上ではない"),
                        RANGE.replace("整数から選んで設定する", "整数から選んで設定しない")):
        assert domain(unsupported) is None
    skill, contract = sources(LEGACY)
    assert blobhash(skill) == "851b0458dbfa2f92bc2fb617f612cf60cf391e632de7af718770faad99c0b23d"
    assert blobhash(contract) == "66978cb64e94f423e25b69f73a3eda3d8aca4c4cdc56524f04c8ccd17b3afd3a"

def test_ordinary_japanese_ranges_units_and_infeasible_intervals():
    r = domain("冷却温度は -5 ～ 5 °C の整数とする。")
    assert r["kind"] == "INTEGER_INTERVAL"
    validate_value(r,"-3","°C")
    assert domain("冷却温度は -5 V ～ 5 °C の整数とする。") is None
    assert domain("demo.In を 1.2 V 以上 1.9 V 以下の整数から選んで設定する。") is None
    validate_value(domain("検出点数 = 7点。"),"7","点")
    for word in ("禁止：", "ただし、"):
        assert domain(word + "demo.In = 3 V。") is None


def test_missing_bench_still_picks_grounded_value_but_not_an_operating_step(tmp_path):
    p = unknown(tmp_path,[{"ref":"I","field":"stimuli","quote":RANGE},{"ref":"E","field":"expected","quote":OUT}])
    answer = choose(p,"4")
    answer["findings"] = [{"kind":"MISSING_MODEL","claim":None,"code":None}]
    r = judge(p,answer)
    c, = r["cases"]
    assert c["inputs"][0]["value"] == "4" and c["checks"][0]["expect"] == OUT and r["steps"] == []
    assert c["inputs"][0]["runtime_path"] is None and c["checks"][0]["runtime_path"] is None
    answer["cases"][0]["inputs"][0].update(value=None,unit=None)
    with pytest.raises(ValueError,match="choose a grounded input"):
        judge(p,answer)

def test_single_auto_case_handoff_keeps_choice_and_rejects_unselected_variants(tmp_path,stage2):
    from sils_workflow.evidence import digest
    pair = stage2(input_text=RANGE)
    p = current(tmp_path,pair)
    reply = choose(p,"4")
    answer, receipt, prompt = tmp_path/"answer.json",tmp_path/"observer.json",tmp_path/"v2/prompt.txt"
    meta = {"schema":"sils-workflow.local-pi-receipt/1","runner":"pi","provider":"local-qwen",
            "requested_model":"qwen3.8-flash-next-iq3_s","response_model":"qwen3.8-flash-next-iq3_s",
            "thinking":"high","http_status":200,"tool_calls":0,"tool_definitions":0,"local_route_verified":True,
            "packet_id":p["packet_id"],"prompt_sha256":blobhash(prompt.read_bytes()),"reply_sha256":digest(reply),
            "response_id":"fictional.unit.test","observed_at":"2025-01-01T12:00:00Z"}
    save(answer,reply)
    save(receipt,meta)
    args = ["check","--packet",tmp_path/"v2/packet.json","--reply",answer,"--prompt",prompt,"--receipt",receipt,
            "--stage3-objectives",pair[0],"--stage3-matrix",pair[1]]
    cli("local_procedure",*args,"--out",tmp_path/"handoff")
    row = read(tmp_path/"handoff/procedures.json")["rows"][0]
    assert row["steps"][0]["value"] == "4" and row["parameter_source"] == "QWEN_DESIGN_CHOICES"
    assert row["steps"][1]["parameter_evidence_ref"] == "P3" and not row["runnable"]
    reply["cases"].extend(choose(p,"5")["cases"])
    save(answer,reply)
    save(receipt,dict(meta,reply_sha256=digest(reply)))
    cli("local_procedure",*args,"--out",tmp_path/"would_drop_a_case",ok=False)
    assert not (tmp_path/"would_drop_a_case").exists()
