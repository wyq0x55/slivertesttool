"""Synthetic field-layout handoffs. No project instance, login or database."""

import copy
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from sils_workflow.evidence import digest
from sils_workflow.field_handoff import capture_metadata, check, main, prepare

SERVER = "http://example.invalid"


def field(key, order, **overrides):
    return dict(dict(id=order + 1, field_key=key, display_order=order, sheet="test", display_name="Label",
                     data_type="text", is_active=True, is_required=False, is_system=False, is_readonly=False,
                     options=[], default_value=None, help_text="", validation_rule={}), **overrides)


def capture(pid, code, fields):
    return {"schema":"sils-workflow.field-capture/1", "server":SERVER,
            "data":{"project":{"id":pid, "code":code, "project_type":"silver"}, "fields":fields}}


class Handoff(unittest.TestCase):
    def setUp(self):
        self.ref = capture(101, "HUM", [
            field("test_id", 2, is_required=True), field("purpose", 0), field("upper_req_id", 1),
            field("result", 3, is_readonly=True, data_type="single_select", options=["Pass", "Fail"]),
            field("steps", 4), field("archived", 5, is_active=False), field("n", 6, sheet="const"),
            field("signal", 7, sheet="io"), field("fn", 8, sheet="lib")])
        self.target = capture(202, "VAL", [{**f, "id": 80+i} for i, f in
                                          enumerate(reversed(self.ref["data"]["fields"]))])
        self.matrix = {"schema": "sils-workflow.matrix/1", "purpose": "review_only", "project_id": "P",
                       "document": {"sha256": "c"*64}, "rows": [
                           {"objective_id": "d1", "purpose_ja": "独立の候補", "requirement_id": "x",
                            "testability": "NEEDS_EVIDENCE"}]}
        self.matrix["integrity_sha256"] = digest(self.matrix)
        self.mapping = {"matrix_project_id": "P", "document_sha256": "c"*64, "reference_id": 101,
                        "reference_code": "HUM", "target_code": "VAL", "case_ids": {"d1": "V01"},
                        "bindings": {"test_id": "validation_id", "purpose": "purpose_ja", "upper_req_id": "requirement_id"}}

    def build(self):
        return prepare(self.ref, self.matrix, self.mapping, SERVER)

    def test_duplicate_labels_and_local_ids_do_not_affect_order(self):
        plan = self.build()
        self.assertEqual(plan["columns"], {"test": ["purpose","upper_req_id","test_id","result","steps"],
                                          "const": ["n"], "io": ["signal"], "lib": ["fn"]})
        self.assertEqual(plan["preview"], {"test": [["独立の候補","x","V01",None,None]], "io": [], "const": [], "lib": []})
        self.assertEqual(plan["review_index"][0]["stage2_row_sha256"], digest(self.matrix["rows"][0]))
        self.assertNotIn("HUMAN-ANSWER-CANARY", json.dumps(plan))
        self.assertTrue(all("id" not in f for f in plan["definitions"]))
        self.assertEqual(check(plan, self.build(), self.target, 202)["status"], "SCHEMA_MATCH_REVIEW_ONLY")

    def test_required_unmapped_does_not_become_mock_default(self):
        self.ref["data"]["fields"][4].update(is_required=True, default_value="not an answer")
        p = self.build()
        self.assertEqual(p["blockers"], [["V01","steps","REQUIRED_WITHOUT_SOURCE"]])
        self.assertIsNone(p["preview"]["test"][0][-1])

    def test_missing_requirement_id_stays_empty(self):
        self.matrix["rows"][0]["requirement_id"] = None
        self.matrix.pop("integrity_sha256")
        self.matrix["integrity_sha256"] = digest(self.matrix)
        self.assertIsNone(self.build()["preview"]["test"][0][1])

    def test_protected_target_or_unknown_semantic_key_is_not_writeable(self):
        for key, source in [("steps","purpose_ja"),("result","purpose_ja"),("log","purpose_ja"),
                            ("purpose","requirement_id"),("invent_layout","purpose_ja")]:
            m=copy.deepcopy(self.mapping); m["bindings"][key]=source
            with self.subTest(key=key), self.assertRaisesRegex(ValueError,"binding"):
                prepare(self.ref,self.matrix,m,SERVER)
        self.ref["data"]["fields"][1]["is_readonly"] = True
        with self.assertRaisesRegex(ValueError,"binding"):self.build()

    def test_no_coercion_or_guess_for_enums_and_rules(self):
        self.ref["data"]["fields"][1].update(data_type="single_select", options=["A", "B"])
        self.assertEqual(self.build()["blockers"], [["V01","purpose","VALUE_NOT_IN_OPTIONS"]])
        self.ref["data"]["fields"][1].update(data_type="text", validation_rule={"min_length":4}, options=[])
        self.assertEqual(self.build()["blockers"], [["V01","purpose","MANUAL_VALIDATION_RULE_REVIEW"]])

    def test_text_enum_is_not_ignored_even_if_the_backend_accepts_free_text(self):
        f = self.ref["data"]["fields"][1]
        for kind in ("text", "multiline", "single_select"):
            for domain, expected in [(["not the value"], "VALUE_NOT_IN_OPTIONS"), ([], "VALUE_NOT_IN_OPTIONS"),
                                     ("独立の候補", "INVALID_ENUM_CONTRACT"), ([{"value":"x"}], "INVALID_ENUM_CONTRACT")]:
                f.update(data_type=kind, validation_rule={"enum":domain}, options=["独立の候補"])
                with self.subTest(kind=kind, domain=domain):
                    self.assertEqual(self.build()["blockers"], [["V01","purpose",expected]])
            f.update(data_type=kind, validation_rule={"enum":["独立の候補"]}, options=["独立の候補"])
            self.assertEqual(self.build()["blockers"], [])

    def test_default_text_validation_rejects_control_characters_without_rewriting(self):
        control = "V" + chr(0) + "A"
        self.mapping["case_ids"]["d1"] = control
        p = self.build()
        self.assertEqual(p["blockers"], [[control, "test_id", "CONTROL_CHARACTER"]])
        self.assertEqual(p["preview"]["test"][0][2], control)

    def test_drift_in_each_semantic_field_attribute_blocks(self):
        p=self.build()
        for patch in ({"display_name":"Changed"},{"display_order":500},{"data_type":"multiline"},{"is_required":True},
                      {"is_active":False},{"options":["X"]},{"help_text":"different"},{"default_value":"X"},
                      {"is_readonly":True},{"is_system":True},{"validation_rule":{"enum":["X"]}},{"sheet":"lib"}):
            t=copy.deepcopy(self.target); f=next(x for x in t["data"]["fields"] if x["field_key"]=="purpose");f.update(patch)
            with self.subTest(patch=patch):
                q=check(p,p,t,202);self.assertEqual(q["status"],"BLOCKED")
                self.assertEqual(q["differences"]["changed"], {"purpose":list(patch)})

    def test_extra_even_inactive_and_missing_are_reported_without_repair(self):
        p=self.build();t=copy.deepcopy(self.target)
        t["data"]["fields"]=[x for x in t["data"]["fields"] if x["field_key"]!="fn"]+[field("leftover",100,is_active=False)]
        snap=copy.deepcopy(t);x=check(p,p,t,202);self.assertEqual(t,snap)
        self.assertEqual(x["differences"], {"extra":["leftover"],"missing":["fn"],"changed":{}})

    def test_empty_target_reports_template_keys_and_type_sensitive_default_diff(self):
        p = self.build()
        t = capture(202, "VAL", [])
        q = check(p, p, t, 202)
        self.assertEqual(q["status"], "BLOCKED")
        self.assertEqual(set(q["differences"]["missing"]), {f["field_key"] for f in p["definitions"]})
        self.ref["data"]["fields"][0]["default_value"] = False
        next(f for f in self.target["data"]["fields"] if f["field_key"] == "test_id")["default_value"] = 0
        p = self.build()
        self.assertEqual(check(p, p, self.target, 202)["differences"]["changed"], {"test_id":["default_value"]})

    def test_metadata_capture_strips_nonfield_data_and_refuses_answer_tables(self):
        info = {"success":True, "data":{"project":{**self.ref["data"]["project"], "description":"HUMAN-ANSWER-CANARY"},
                                       "role":"reader"}}
        fields = {"success":True, "data":{"fields":self.ref["data"]["fields"]}}
        minimal = capture_metadata(info, fields, 101, SERVER)
        self.assertEqual(minimal, self.ref)
        self.assertNotIn("HUMAN-ANSWER-CANARY", json.dumps(minimal))
        with self.assertRaisesRegex(ValueError,"metadata"):
            capture_metadata(info, {"success":True, "data":{"fields":[],"rows":["human answer"]}}, 101, SERVER)
        with self.assertRaisesRegex(ValueError,"metadata"):
            capture_metadata({"success":True,"data":{**info["data"],"dashboard":{}}}, fields, 101, SERVER)
        with self.assertRaisesRegex(ValueError,"wrong project"):
            capture_metadata(info, fields, 100, SERVER)
        with self.assertRaisesRegex(ValueError,"server mismatch"):
            prepare(minimal, self.matrix, self.mapping, "https://other.invalid")
        with self.assertRaisesRegex(ValueError,"server mismatch"):
            check(self.build(), self.build(), {**self.target, "server":"https://other.invalid"}, 202)

    def test_source_drift_and_bogus_plan_abort(self):
        p=self.build();self.ref["data"]["fields"][0]["help_text"]="changed"
        with self.assertRaisesRegex(ValueError,"differs"):check(p,self.build(),self.target,202)
        fresh=self.build();bad=copy.deepcopy(fresh);bad["preview"]["test"][0][0]="copied answer"
        with self.assertRaisesRegex(ValueError,"differs"):check(bad,fresh,self.target,202)

    def test_fail_closed_on_source_identity_scope_and_ambiguity(self):
        for edit in ({"reference_id":999},{"target_code":"HUM"},{"matrix_project_id":"other"},{"document_sha256":"a"*64},
                     {"case_ids":{"unknown":"V01"}}):
            with self.subTest(edit=edit),self.assertRaises(ValueError):
                prepare(self.ref,self.matrix,{**self.mapping,**edit},SERVER)
        for fields in ([],[self.ref["data"]["fields"][0]]*2,[field("test_id",1),field("purpose",1,id=55)],
                       [{**field("test_id",1),"unknown_flag":True}]):
            with self.subTest(fields=fields),self.assertRaises(ValueError):
                prepare(capture(101,"HUM",fields),self.matrix,self.mapping,SERVER)
        before=self.build()
        with self.assertRaisesRegex(ValueError,"target"):check(before,before,self.ref,101)
        with self.assertRaisesRegex(ValueError,"target"):check(before,before,self.target,999)
        self.matrix["rows"][0]["purpose_ja"]="unauthorized substitution"
        with self.assertRaisesRegex(ValueError,"intact"):self.build()

    def test_cli_prepare_then_check_with_immutable_files(self):
        with TemporaryDirectory() as tmp:
            tmp=Path(tmp);paths={}
            for k,v in [("reference",self.ref),("target",self.target),("mapping",self.mapping),("matrix",self.matrix)]:
                paths[k]=tmp/(k+".json");paths[k].write_text(json.dumps(v),"utf8")
            common=["--server",SERVER]+[s for k in ("reference","mapping","matrix") for s in ("--"+k,str(paths[k]))]
            plan=tmp/"plan.json"; args=["check",*common,"--plan",str(plan),"--target",str(paths["target"]),"--target-id","202"]
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["prepare",*common,"--out",str(plan)]),0)
                self.assertEqual(main(args),0)
                self.target["data"]["fields"].pop()
                paths["target"].write_text(json.dumps(self.target),"utf8")
                self.assertEqual(main(args),1)
            self.assertEqual(len(json.loads(plan.read_text("utf8"))["review_index"]),1)


    def grouped(self):
        self.ref["data"]["fields"] = [
            field("test_id", 0, display_name="テストID", is_required=True, validation_rule={"unique": True}),
            field("category", 1, display_name="テスト区分", data_type="integer", validation_rule={"min": 1}),
            field("category_name", 2, display_name="テスト区分名"),
            field("viewpoint", 3, display_name="テスト観点", options=["境界値", "異常復帰", "=x"]),
            field("test_no", 4, display_name="テスト番号", data_type="integer"),
            field("purpose", 5, display_name="テスト目的"),
        ]
        self.matrix["rows"] = [
            {"objective_id": oid, "purpose_ja": "独立した目的"}
            for oid in ("restore", "boundary-a", "boundary-b")
        ]
        self.matrix.pop("integrity_sha256")
        self.matrix["integrity_sha256"] = digest(self.matrix)
        self.mapping.pop("case_ids")
        self.mapping["bindings"].pop("upper_req_id")
        self.mapping["work_layout"] = {
            "id_format": "QA-{category:03d}-{test_no:02d}",
            "categories": {"3": "判定", "7": "遷移"},
            "classifications": {
                "boundary-b": {"category": 3, "viewpoint": "境界値"},
                "restore": {"category": 7, "viewpoint": "異常復帰"},
                "boundary-a": {"category": 3, "viewpoint": "境界値"},
            },
        }
        return self.mapping["work_layout"]

    def test_japanese_working_columns_and_deterministic_numbering(self):
        layout = self.grouped()
        plan = self.build()
        self.assertEqual(plan["columns"]["test"], ["test_id","category","category_name","viewpoint","test_no","purpose"])
        self.assertEqual(plan["preview"]["test"], [
            ["QA-003-01", 3, "判定", "境界値", 1, "独立した目的"],
            ["QA-003-02", 3, "判定", "境界値", 2, "独立した目的"],
            ["QA-007-01", 7, "遷移", "異常復帰", 1, "独立した目的"],
        ])
        self.assertEqual(plan["blockers"], [])
        self.assertEqual([r["objective_id"] for r in plan["review_index"]], ["boundary-a","boundary-b","restore"])
        layout["id_format"] = "{category:03d}{test_no:03d}"
        self.assertEqual(self.build()["preview"]["test"][0][0], "003001")
        layout["first_test_no"] = 9
        self.assertEqual([row[4] for row in self.build()["preview"]["test"]], [9, 10, 9])
        self.ref["data"]["fields"][4]["data_type"] = "text"
        self.assertEqual(self.build()["preview"]["test"][0][4], "9")

    def test_grouped_retains_existing_nonformula_ids_without_reordering_their_owners(self):
        layout = self.grouped()
        ids = {"restore": "007-A", "boundary-a": "00017", "boundary-b": "old-51"}
        self.mapping["case_ids"] = ids
        with self.assertRaisesRegex(ValueError, "either existing"):
            self.build()
        del layout["id_format"]
        plan = self.build()
        self.assertEqual([row[:5] for row in plan["preview"]["test"]], [
            ["00017", 3, "判定", "境界値", 1],
            ["old-51", 3, "判定", "境界値", 2],
            ["007-A", 7, "遷移", "異常復帰", 1],
        ])
        for broken in ({"restore": "007-A"}, {**ids, "restore": "00017"}, {**ids, "restore": 17}, None):
            self.mapping["case_ids"] = broken
            with self.assertRaises(ValueError):
                self.build()
        del self.mapping["case_ids"]
        with self.assertRaisesRegex(ValueError, "either existing"):
            self.build()

    def test_grouped_rejects_model_numbering_unknown_layout_and_collisions(self):
        self.grouped()
        for field_name, replacement in (
            ("id_format", "=SUM({category},{test_no})"),
            ("id_format", "{category.__class__}:{test_no}"),
            ("id_format", "{test_no:099d}{category}"),
            ("id_format", "{category}-{category}-{test_no}"),
            ("classifications", {"boundary-b":{"category":3, "viewpoint":"境界値"}}),
            ("test_numbers", {"boundary-a":1, "boundary-b":1, "restore":9}),
            ("first_test_no", True),
        ):
            with self.subTest(field=field_name, value=replacement), self.assertRaises(ValueError):
                prepare(self.ref, self.matrix, {**self.mapping, "work_layout": {
                    **self.mapping["work_layout"], field_name: replacement}}, SERVER)
        layout = self.mapping["work_layout"]
        layout["classifications"]["restore"]["category"] = None
        with self.assertRaisesRegex(ValueError, "unknown category: restore"):
            self.build()
        layout["categories"]["31"] = "その他"
        layout["classifications"]["restore"]["category"] = 31
        layout["test_numbers"] = {"boundary-a":11, "boundary-b":12, "restore":1}
        layout["id_format"] = "{category}{test_no}"
        with self.assertRaisesRegex(ValueError, "duplicate ID: 311"):
            self.build()

    def test_grouped_revision_numbers_and_reference_field_rules(self):
        layout = self.grouped()
        layout["test_numbers"] = {"boundary-a":4, "boundary-b":3, "restore":7}
        plan = self.build()
        self.assertEqual([row[0] for row in plan["preview"]["test"]], ["QA-003-03", "QA-003-04", "QA-007-07"])
        layout["classifications"]["restore"]["viewpoint"] = "未定義"
        self.ref["data"]["fields"][4]["validation_rule"]["max"] = 6
        self.assertEqual(self.build()["blockers"], [
            ["QA-007-07", "viewpoint", "VALUE_NOT_IN_OPTIONS"],
            ["QA-007-07", "test_no", "INVALID_OR_OUT_OF_RANGE"],
        ])
        self.ref["data"]["fields"][2]["is_readonly"] = True
        with self.assertRaisesRegex(ValueError, "binding: category_name"):
            self.build()

    def test_grouped_cli_japanese_review_csv_only_on_valid_preview(self):
        import csv
        layout = self.grouped()
        layout["classifications"]["restore"]["viewpoint"] = "=x"
        with TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            args = ["prepare", "--server", SERVER]
            for key, payload in (("matrix", self.matrix), ("reference", self.ref), ("mapping", self.mapping)):
                path = tmp / (key + ".json")
                path.write_text(json.dumps(payload), "utf-8")
                args.extend(["--" + key, str(path)])
            with redirect_stdout(StringIO()):
                self.assertEqual(main([*args, "--out", str(tmp / "preview.json"), "--csv", str(tmp / "matrix.csv")]), 0)
            with (tmp / "matrix.csv").open(encoding="utf-8-sig", newline="") as file:
                data = list(csv.reader(file))
            self.assertEqual(data[0][:5], ["テストID","テスト区分","テスト区分名","テスト観点","テスト番号"])
            self.assertEqual(data[-1][3], "'=x")
            self.assertEqual(json.loads((tmp / "preview.json").read_text("utf-8"))["preview"]["test"][-1][3], "=x")
            layout["classifications"]["restore"]["viewpoint"] = "範囲外"
            (tmp / "mapping.json").write_text(json.dumps(self.mapping), "utf-8")
            with redirect_stdout(StringIO()):
                self.assertEqual(main([*args, "--out", str(tmp / "blocked.json"), "--csv", str(tmp / "blocked.csv")]), 1)
            self.assertFalse((tmp / "blocked.csv").exists())


if __name__ == "__main__":unittest.main()
