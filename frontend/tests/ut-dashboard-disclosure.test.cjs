const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

test("a broken UT index or unavailable charts do not hide textual repair evidence; errors are not an empty model list", async () => {
  const status = {}, details = {}, rows = {}, indexError = {};
  const document = {
    addEventListener() {},
    querySelector: s => s === ".lm-dash" ? { dataset: {project: "4", projectType: "unit_test"} } : null,
    getElementById: id => ({"ut-repair-sum":status, "ut-repair-detail":details, "ut-repair-rows":rows, "lm-dash-err":indexError})[id],
  };
  const window = {};
  const api = {
    utTargets: async () => { throw new Error("index unavailable"); },
    utRepairStats: async () => ({models:[{model:"fixture", jobs:1, rounds:2, useful:1, stalled:1,
      rejected:0, refused:0, unusable:0, passed:1, avg_input_tokens:8}]}),
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../app/static/js/lanmatrix/dashboard.js"), "utf8"),
    {window, document, LMApi:api, LMUt:{}});
  await window.LMDashboard.reload();
  assert.match(indexError.innerHTML, /index unavailable/);
  assert.match(status.textContent, /共 2 轮/);
  assert.equal(details.hidden, false);
  assert.match(rows.innerHTML, /fixture/);
  api.utRepairStats = async () => ({models:[]});
  await window.LMDashboard.reload();
  assert.match(status.textContent, /没有模型修订记录/);
  assert.equal(details.hidden, true);
  api.utRepairStats = async () => { throw new Error("statistics unavailable"); };
  await window.LMDashboard.reload();
  assert.match(status.textContent, /加载失败.*statistics unavailable/);
  assert.equal(details.hidden, true);
});
