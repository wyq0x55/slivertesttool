const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

test("shared audit filters survive late option labels; Back removes absent conditions from the next export", () => {
  class Option {
    constructor(label, value) { this.textContent = label; this.value = value; }
  }
  class Select {
    options = [new Option("全部", "")];
    selected = "";
    get value() { return this.selected; }
    set value(v) { this.selected = this.options.some(o => o.value === v) ? v : ""; }
    add(o) { this.options.push(o); }
  }
  const window = {};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../app/static/js/lanmatrix/audit.js"), "utf8"),
    { window, document: {}, Option });
  const api = window.LMAudit, action = new Select(), actor_id = new Select();
  const fields = { action, actor_id, q: { value: "" }, date_from: { value: "" }, result: { value: "" } };
  const form = { querySelector: s => fields[s.match(/name="([^"]+)"/)[1]] };
  api.restore(form, { action: "new.action", actor_id: "8", q: "fixture" });
  assert.match(api.exportUrl(2, api.collect(form)), /action=new.action.*actor_id=8.*q=fixture/);
  api.fillOptions(actor_id, [{ value: "8", label: "审核员" }]);
  assert.equal(actor_id.value, "8");
  assert.deepEqual(actor_id.options.map(o => o.textContent), ["全部", "审核员"]);
  api.restore(form, { result: "failure" });
  assert.equal(api.exportUrl(2, api.collect(form)), "/api/v1/projects/2/audit-logs.csv?result=failure");
});

test("paging and CSV keep the applied filter while a different draft value is on screen", () => {
  const window = {};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../app/static/js/lanmatrix/audit.js"), "utf8"),
    { window, document: {} });
  const controls = Object.fromEntries(window.LMAudit.FILTER_KEYS.map(k => [k, {value: ""}]));
  const form = { elements: {namedItem: k => controls[k]}, querySelector: s => controls[s.match(/name="([^"]+)"/)[1]], addEventListener() {} };
  const link = {}, root = { querySelector: s => ({"#lm-audit-filters":form, "#lm-audit-export":link})[s] || null };
  const queries = [];
  const api = { listAudit(_pid, query) { queries.push(query); return new Promise(() => {}); } };
  controls.q.value = "applied";
  const audit = window.LMAudit.init({root, api, projectId: 7});
  controls.q.value = "draft";
  audit.load(true);
  assert.equal(queries.at(-1).q, "applied");
  assert.match(link.href, /q=applied$/);
  audit.apply();
  assert.equal(queries.at(-1).q, "draft");
  assert.match(link.href, /q=draft$/);
});
