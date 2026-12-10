const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const global = {};
global.window = global;
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../app/static/js/lanmatrix/task_row.js"), "utf8"), global);
const { resolveStepRow } = global.LMTaskRow;
const first = { uuid: "A", test_id: "same", book_id: 1 };
const next = { uuid: "B", test_id: "", case_id: "same", book_id: 2 };
const items = [first, next];

test("workspace and project procedures resolve the concrete book row, never a namesake", () => {
  assert.equal(resolveStepRow(items, "same", "B", "2"), next);
  assert.equal(resolveStepRow(items, "same", "", 2), next);
  assert.equal(resolveStepRow(items, "same", "missing", 2), undefined);
  assert.equal(resolveStepRow(items, "same", "A", 2), undefined);
  assert.equal(resolveStepRow(items, "same", "", null), undefined);
  assert.equal(resolveStepRow(items, "same", "B", null), next);
  const plain = { test_id: " single " };
  assert.equal(resolveStepRow([plain], "single", "", null), plain);
});
