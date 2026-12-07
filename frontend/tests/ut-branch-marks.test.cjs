const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(
  path.resolve(__dirname, "../../app/static/js/lanmatrix/ut_testcsv.js"), "utf8");

function lib() {
  const window = {};
  vm.runInContext(source, vm.createContext({ window }));
  return window.LMTestCsv;
}

const CSV = 'mod,"a.c/f","f",6,1\r\n' +
  '#COMMENT,"AMSTB_SrcFile.c/AMSTB_g@CALLCNT_g","cu1_valid","a.c/xs[0].byte",' +
  '"a.c/xs[1].mode","a.c/other","a.c/cu1_valid_old","a.c/f@@"\r\n' +
  ";$L$,if ( ((u1)1) == cu1_valid )\r\n;$L$,TRUE\r\n,0,1,0,0,0,0,1\r\n" +
  ";$L$,FALSE\r\n,0,0,0,0,0,0,0\r\n" +
  ";$L$,組合せ(FALSE(1))\r\n,0,2,0,0,0,0,0\r\n" +
  ";$L$,else if ( (((u1)0) == xs[1].mode) && (other == 2U) )\r\n,0,0,0,1,2,0,1\r\n" +
  ";$L$,T&&T => T\r\n,0,0,0,1,2,0,1\r\n";
const COLUMNS = ["AMSTB_SrcFile.c/AMSTB_g@CALLCNT_g", "cu1_valid", "a.c/xs[0].byte",
  "a.c/xs[1].mode", "a.c/other", "a.c/cu1_valid_old"];

function cellsByStep(marks) {
  const out = {};
  for (const m of marks) (out[m.step] = out[m.step] || []).push(m.index);
  return out;
}

function mapping(rows) {
  return { contract: "ut-agent.branch-input-mapping/1", columns: COLUMNS, rows };
}

test("typed metadata marks only the projected input cells without adding comment rows", () => {
  const T = lib();
  const model = T.parse(CSV);
  const preview = T.branchPreview(model, mapping([
    { status: "PROVEN", condition: "cu1_valid", operands: [
      { name: "local", condition_index: 0, status: "PROVEN", input_columns: [2] }] },
    { status: "PROVEN", condition: "xs[1].mode && other", operands: [
      { name: "xs[1].mode", condition_index: 0, status: "PROVEN", input_columns: [4] },
      { name: "other", condition_index: 1, status: "PROVEN", input_columns: [5] }] },
    null, null, null,
  ]));
  assert.deepEqual(cellsByStep(preview.marks), { 0: [1], 1: [3, 4] });
  assert.ok(preview.marks.every((m) => m.kind === "input" && m.color === "#fff0b3"));
  assert.equal(preview.labels.length, 0);
  const doc = T.toDoc(model, preview.labels);
  assert.equal(doc.steps[0].purpose, "if ( ((u1)1) == cu1_valid )\nTRUE");
  assert.equal(doc.steps[1].purpose, "FALSE");
});

test("partial evidence highlights only proven columns without adding branch-input labels", () => {
  const T = lib();
  const model = T.parse(CSV);
  const preview = T.branchPreview(model, mapping([
    { status: "PARTIAL", condition: "local >= threshold", operands: [
      { name: "local", condition_index: 0, status: "PROVEN", input_columns: [1, 2] },
      { name: "threshold", condition_index: 1, status: "UNKNOWN", input_columns: [] }] },
    null, null, null, null,
  ]));
  assert.deepEqual(cellsByStep(preview.marks), { 0: [0, 1] });
  assert.equal(preview.labels.length, 0);
  assert.equal(T.toDoc(model, preview.labels).steps[1].purpose, "FALSE");
});

test("older, malformed or row-mismatched metadata is suppressed", () => {
  const T = lib();
  const model = T.parse(CSV);
  const rows = [{ status: "UNKNOWN", condition: "x", operands: [] }, null, null, null, null, null];
  const old = { ...mapping(rows), contract: "ut-agent.branch-input-mapping/0" };
  assert.equal(T.branchPreview(model, old).marks.length, 0);
  assert.equal(T.branchPreview(model, mapping(rows.slice(1))).marks.length, 0);
  assert.equal(T.branchPreview(model, { ...mapping(rows), columns: COLUMNS.slice(1) }).marks.length, 0);
  assert.equal(T.branchPreview(model, { ...mapping(rows),
    rows: [{ status: "PROVEN", condition: "x", operands: [
      { name: "x", condition_index: 0, status: "PROVEN", input_columns: [99] }] },
    null, null, null, null, null] }).marks.length, 0);
  assert.equal(T.branchPreview(model, { ...mapping(rows),
    rows: [{ status: "PROVEN", condition: "x", operands: "broken" }, null, null, null, null, null] }).marks.length, 0);
  assert.equal(T.branchPreview(model, { ...mapping(rows),
    rows: [{ status: "MAYBE", condition: "x", operands: [] }, null, null, null, null, null] }).marks.length, 0);
});

test("display metadata never marks expected values", () => {
  const T = lib();
  const preview = T.branchPreview(T.parse(CSV), mapping([
    { status: "PROVEN", condition: "x", operands: [
      { name: "x", condition_index: 0, status: "PROVEN", input_columns: [2] }] },
    null, null, null, null, null,
  ]));
  assert.ok(preview.marks.every((m) => m.kind === "input"));
});
