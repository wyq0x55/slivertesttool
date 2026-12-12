"""Fictional local Pi packet fixtures, no network, database, Silver or source project."""
import copy
import hashlib
import json
from argparse import Namespace

import pytest

from sils_workflow import native_procedure as native
from sils_workflow.evidence import digest, dump, load
from sils_workflow.local_procedure import PACKET
from sils_workflow.shared_lib import _proof, factor, main


def document(start, extra=False):
    headers = [["Command", "desk.Cmd"]]
    if extra:
        headers.insert(0, ["Idle", "desk.Idle"])
    return {"input_signals": headers, "expected_signals": [["Indicator", "desk.Indicator"]],
            "steps": [{"no": start, "purpose": "Prepare", "inputs": ([None] if extra else []) + [0]},
                      {"no": start + 2, "inputs": (["-"] if extra else []) + ["ON"],
                       "expecteds": [">= 2"], "timing": "10 ms 以内"},
                      {"no": start + 3, "expecteds": ["== 2"], "timing": "5 ms 維持" if extra else "即時"}]}


def resources():
    return {"lib": [], "const": [{"item_id": 40, "const_name": "ON", "const_value": "1"}],
            "io": [{"item_id": i, "io_name": p, "io_path": p} for i, p in
                   enumerate(["desk.Cmd", "desk.Idle", "desk.Indicator"], 41)]}


def bundle(root, iid, *, project=2, existing=None, libraries=None):
    path = root / str(iid)
    path.mkdir()
    test = f"{iid:05}"
    item = {"id": iid, "uuid": f"row-{iid}", "sheet": "test", "test_id": test, "version": iid + 2,
            "steps": existing, "title": "keep"}
    target = {"project_id": project, "code": "SYN", "resources": resources(), "items": [item], "signals": []}
    if libraries:
        target["resources"]["lib"] = libraries
    reference = {"project_id": 1, "items": [{"steps": document(77)}], "resources": resources()}
    snap = native.seal({"schema": native.SNAP, "url": "http://localhost:8080",
                        "target": target, "reference": reference})
    design = {"schema": PACKET, "project_id": "SYN", "objective_id": f"OBJ-{iid}", "test_id": test,
              "purpose_ja": "表示を確認する。", "testability": "NEEDS_EVIDENCE", "code": [],
              "claims": [{"id": 1, "field": "stimuli", "ref": "P1", "quote": "指令を切り替える。"},
                         {"id": 2, "field": "expected", "ref": "P2", "quote": "表示が変わること。"}]}
    design["packet_id"] = digest(design)
    dump(path / "capture.json", snap)
    dump(path / "design.json", design)
    native.packet(Namespace(capture=path / "capture.json", design=path / "design.json",
                            interface_root=None, interface_manifest=None, out=path / "p"))
    packet = load(path / "p/packet.json")
    doc = document(iid, extra=iid % 2 == 0)
    reply = {"packet_id": packet["packet_id"], "status": "NATIVE", "gaps": [],
             "resources": {k: [] for k in native.SHEETS}, "steps_doc": doc,
             "basis": [{"no": s["no"], "design_claims": [1, 2], "oracle_claims": [2] if "expecteds" in s else []}
                       for s in doc["steps"]]}
    dump(path / "reply.json", reply)
    prompt = path / "p/prompt.txt"
    wire = {"schema": "sils-workflow.local-pi-receipt/1", "runner": "pi", "provider": "local-qwen",
            "requested_model": "qwen3.8-flash-next-iq3_s", "response_model": "qwen3.8-flash-next-iq3_s",
            "thinking": "high", "http_status": 200, "tool_calls": 0, "tool_definitions": 0,
            "local_route_verified": True, "packet_id": packet["packet_id"],
            "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(), "reply_sha256": digest(reply),
            "response_id": f"synthetic-{iid}", "observed_at": "2025-01-01T01:02:03Z"}
    dump(path / "wire.json", wire)
    return ["--case", *map(str, [path / "capture.json", path / "p/packet.json", path / "reply.json",
                                path / "wire.json", prompt])]


def fresh(root, iid, values, *, suffix="fresh", mutator=None):
    snap = load(root / str(iid) / "capture.json")
    snap.pop("sha256")
    snap["target"]["resources"]["lib"].append({"item_id": 91, **values})
    if mutator:
        mutator(snap["target"])
    out = root / str(iid) / f"{suffix}.json"
    dump(out, native.seal(snap))
    return out


def test_batch_replay_exact_lib_readback_and_native_cas(tmp_path):
    cases = bundle(tmp_path, 11) + bundle(tmp_path, 12)
    first, final = tmp_path / "plan", tmp_path / "final"
    main([*cases, "--out", str(first)])
    plan = load(first / "plan.json")
    assert plan["status"] == "NEEDS_LIBRARY_READBACK" and plan["calls"] == 2
    assert len(plan["generated"]) == 1 and not list(first.rglob("*.patch.json"))
    create = load(first / "lib-1.create.json")
    values = create["values"]
    assert create["sheet"] == "lib" and values["isinit"] is False
    body = json.loads(values["lib_stb"])
    assert body["input_signals"] == [["Command", "desk.Cmd"]]
    assert [x["inputs"] for x in body["steps"]] == [[0], ["ON"]]
    assert body["steps"][1]["timing"] == "10 ms 以内"
    assert body["steps"][1]["expecteds"] == [">= 2"]
    paths = [fresh(tmp_path, i, values) for i in (11, 12)]
    main([*cases, "--after", str(paths[1]), "--after", str(paths[0]), "--out", str(final)])
    assert not list(final.glob("*.create.json"))
    for i, before in zip((11, 12), paths):
        patch = load(final / f"case-{i}/case.patch.json")
        assert patch["version"] == i + 2 and set(patch["changes"]) == {"steps"}
        updated = json.loads(patch["changes"]["steps"])
        assert updated["steps"][0]["subroutine"] == values["lib_func"]
        assert updated["steps"][1] == document(i, i == 12)["steps"][-1]
        result = final / f"case-{i}/result.json"
        report = native.sealed(load(result), native.READY)
        assert report["calls"] == [{"name": values["lib_func"], "no": i,
                                    "original": [i, i + 2], "library_steps": [1, 2]}]
        assert report["source"]["receipt"]["response_id"] == f"synthetic-{i}"
        assert report["source"]["basis"][1]["oracle_claims"] == [2]
        post = load(before)
        post.pop("sha256")
        post["target"]["items"][0].update(version=i + 3, **patch["changes"])
        after = before.with_name("simulated-after.json")
        dump(after, native.seal(post))
        assert native.verify(Namespace(before=before, after=after, result=result))["status"] == "VERIFIED_NATIVE_WRITE"


@pytest.mark.parametrize("change", ["version", "uuid", "library", "const", "init", "signal", "extra"])
def test_changed_readback_cannot_issue_any_case_patch(tmp_path, change):
    cases = bundle(tmp_path, 11) + bundle(tmp_path, 12)
    main([*cases, "--out", str(tmp_path / "plan")])
    values = load(tmp_path / "plan/lib-1.create.json")["values"]

    def mutate(t):
        actions = {"version": lambda: t["items"][0].update(version=19),
                   "uuid": lambda: t["items"][0].update(uuid="changed"),
                   "library": lambda: t["resources"]["lib"][0].update(lib_stb=document(9)),
                   "const": lambda: t["resources"]["const"][0].update(const_value="8"),
                   "init": lambda: t["resources"]["lib"][0].update(isinit=True),
                   "signal": lambda: t["signals"].append(["x", "y"]),
                   "extra": lambda: t["resources"]["lib"].append({"item_id": 191})}
        actions[change]()

    a, b = fresh(tmp_path, 11, values), fresh(tmp_path, 12, values, mutator=mutate)
    with pytest.raises(SystemExit):
        main([*cases, "--after", str(a), "--after", str(b), "--out", str(tmp_path / "bad")])
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("change", ["context", "existing", "duplicate", "wire", "prompt"])
def test_reject_bad_batch_sources(tmp_path, change):
    a = bundle(tmp_path, 11)
    b = bundle(tmp_path, 12, project=3 if change == "context" else 2,
               existing=document(80) if change == "existing" else None)
    if change == "duplicate":
        b = a
    if change == "wire":
        b[4] = a[4]
    if change == "prompt":
        b[5] = a[5]
    with pytest.raises(SystemExit):
        main([*a, *b, "--out", str(tmp_path / "bad")])
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("change", ["path", "value", "operator", "timing", "alias", "args", "sub", "order", "comment"])
def test_near_matches_do_not_collapse(change):
    a, b = document(1), document(2, True)
    first, second, _ = b["steps"]
    mutations = {"path": lambda: b["input_signals"][1].__setitem__(1, "other.Cmd"),
                 "value": lambda: second.update(inputs=[None, 1]),
                 "operator": lambda: second.update(expecteds=["> 2"]),
                 "timing": lambda: second.update(timing="10 ms 維持"),
                 "alias": lambda: b["expected_signals"][0].__setitem__(0, "Other"),
                 "args": lambda: first.update(args=["1"]),
                 "sub": lambda: second.update(subroutine="Old"),
                 "order": lambda: b["steps"].reverse(),
                 "comment": lambda: first.update(purpose="Different")}
    mutations[change]()
    assert not factor({1: a, 2: b}, [])[0]


def test_process_reuse_determinism_idempotence_and_collisions():
    cases = {1: document(1), 2: document(2, True)}
    untouched = copy.deepcopy(cases)
    new, docs, traces = factor(cases, [])
    row, = new.values()
    assert cases == untouched and factor(dict(reversed(list(cases.items()))), []) == (new, docs, traces)
    assert factor(cases, [row]) == ({}, docs, traces)
    assert factor(docs, [row]) == ({}, docs, {1: [], 2: []})
    with pytest.raises(ValueError, match="collision"):
        factor(cases, [dict(row, isinit=True)])
    with pytest.raises(ValueError, match="collision"):
        factor(cases, [dict(row, lib_para="X=4")])
    with pytest.raises(ValueError, match="collision"):
        factor(cases, [{"lib_func": row["lib_func"].lower()}])
    assert factor(cases, [dict(row, lib_func="Library", lib_name="Process")])[1][1]["steps"][0]["subroutine"] == "Library"


def test_boundaries_and_repeated_disjoint_occurrences():
    def pattern(offset):
        seq = document(offset)
        seq["steps"] = [{"no": offset - 1, "subroutine": "Init"}, *seq["steps"][:2],
                        {"no": offset + 4, "operation": "do not move"},
                        *document(offset + 5)["steps"][:2]]
        return seq
    a, b = pattern(5), pattern(10)
    new, docs, traces = factor({1: a, 2: b}, [])
    assert len(new) == 1 and len(traces[1]) == 2
    assert docs[1]["steps"][0] == a["steps"][0] and docs[1]["steps"][2] == a["steps"][3]
    assert [t["original"] for t in traces[1]] == [[5, 7], [10, 12]]
    other = document(2)
    other["steps"] = other["steps"][:1]
    assert not factor({1: a, 2: other}, [])[0]
    assert len(factor({1: a, 2: other}, [], 1)[0]) == 1


def test_export_proof_rejects_changed_body_even_with_correct_call_name():
    cases = {1: document(1), 2: document(2, True)}
    new, docs, traces = factor(cases, [])
    before = {"resources": resources(), "signals": []}
    after = copy.deepcopy(before)
    after["resources"]["lib"] = list(new.values())
    after["resources"]["lib"][0]["lib_stb"]["steps"][1]["timing"] = "10 ms 維持"
    with pytest.raises(ValueError, match="behavior changed"):
        _proof(cases[1], docs[1], traces[1], before, after)


def test_reused_lib_cannot_change_csv_recorder_via_unused_header():
    cases = {1: document(1), 2: document(2, True)}
    new, _, _ = factor(cases, [])
    lib, = new.values()
    lib["lib_stb"]["input_signals"].append(["Idle", "desk.Idle"])
    before = {"resources": resources(), "signals": []}
    before["resources"]["lib"] = [lib]
    _, docs, traces = factor(cases, [lib])
    with pytest.raises(ValueError, match="recorded signal"):
        _proof(cases[1], docs[1], traces[1], before, before)


def test_reuse_setup_already_present_does_not_need_new_additions(tmp_path):
    libs, _, _ = factor({1: document(1), 2: document(2, True)}, [])
    existing = [dict(row, item_id=99, lib_func="Shared", lib_name="Shared") for row in libs.values()]
    cases = bundle(tmp_path, 11, libraries=existing) + bundle(tmp_path, 12, libraries=existing)
    out = tmp_path / "ready"
    main([*cases, "--out", str(out)])
    result = load(out / "plan.json")
    assert result["new_libraries"] == 0 and result["case_patches"] == 2 and not result["generated"]
    assert not list(out.glob("*.create.json"))
    assert all(x["calls"][0]["name"] == "Shared" for x in result["results"])
