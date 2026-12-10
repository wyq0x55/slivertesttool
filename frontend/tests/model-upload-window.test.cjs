const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const code = fs.readFileSync(path.join(__dirname, "../../app/static/js/lanmatrix/model_upload_window.js"), "utf8");
const tick = () => new Promise(setImmediate);

class Element extends EventTarget {
  removeAttribute(key) { delete this[key]; }
}
function makeUI() {
  const nodes = new Map(), window = new EventTarget(), publications = [], calls = [];
  const byId = (id) => {
    if (!nodes.has(id)) nodes.set(id, new Element());
    return nodes.get(id);
  };
  const form = byId("lm-model-upload-form"), button = byId("lm-bundle-add");
  const file = (name) => ({ name });
  const fields = { dll: {files: [file("one.dll")]}, sbs: {files: [file("one.sbs")]},
    pdb: {files: [file("one.pdb")]}, sil: {files: []},
    extra_dll: {files: [file("sub.dll"), file("other.dll")]}, extra_pdb: {files: []},
    name: {value: " One "}, version: {value: ""} };
  form.dataset = { projectId: "3" };
  form.elements = { namedItem: (key) => fields[key] };
  form.reset = () => { form.didReset = true; };
  form.querySelectorAll = () => [...Object.values(fields), button];
  window.LMReady = Promise.resolve({id: 1});
  window.LMModelUploadStatus = { publish: (s) => publications.push(s) };
  class ApiError extends Error {}
  const api = {ApiError, queueModelUpload: (pid, data, progress) => new Promise((resolve, reject) => {
    calls.push({pid, data, progress, resolve, reject});
  })};
  class Payload {
    constructor() { this.parts = []; }
    append(...p) { this.parts.push(p); }
  }
  vm.runInNewContext(code, { window, document: {getElementById: byId}, LMApi: api,
    crypto: require("node:crypto").webcrypto, performance, FormData: Payload });
  const submit = () => form.dispatchEvent(new Event("submit", {cancelable:true}));
  // Browsers dispatch a specialized BeforeUnloadEvent with writable returnValue;
  // Node 20's generic Event only has a getter. Model both ways the guard signals.
  class BeforeUnload extends Event { returnValue = ""; }
  const canLeave = () => {
    const event = new BeforeUnload("beforeunload", {cancelable:true});
    const allowed = window.dispatchEvent(event);
    assert.equal(Boolean(event.returnValue), event.defaultPrevented);
    return allowed;
  };
  return {window, byId, form, button, publications, calls, submit, canLeave, api, fields};
}
test("child owns transfer, omits absent optional SIL, distinguishes sent from receipt, and releases its guard", async () => {
  const ui = makeUI();
  await tick();
  assert.equal(ui.canLeave(), true);
  // A later native pick in the PDB control must not displace previously chosen DLLs.
  ui.fields.extra_pdb.files = [{ name: "sub.pdb" }, { name: "other.pdb" }];
  ui.submit(); ui.submit();
  assert.equal(ui.calls.length, 1);
  assert.equal(ui.canLeave(), false);
  const {pid, data, progress, resolve} = ui.calls[0];
  assert.equal(pid, 3);
  assert.deepEqual(data.parts.filter(([k]) => k === "extra").map(([,file,name]) => [file.name, name]),
    [["sub.dll", "sub.dll"], ["other.dll", "other.dll"], ["sub.pdb", "sub.pdb"], ["other.pdb", "other.pdb"]]);
  assert.deepEqual(data.parts.map(([k]) => k), ["dll", "sbs", "pdb", "extra", "extra", "extra", "extra", "name"]);
  progress(5242880, 10485760, false);
  assert.match(ui.byId("lm-upload-bytes").textContent, /5.0 MiB.*10.0 MiB.*50%/);
  progress(10485760, 10485760, true);
  assert.match(ui.byId("lm-upload-notice").textContent, /等待服务器回执/);
  assert.equal(ui.canLeave(), false);
  assert.equal(ui.publications.at(-1).state, "awaiting_receipt");
  resolve({upload_job: {id: 7}});
  await tick();
  assert.equal(ui.canLeave(), true);
  assert.equal(ui.form.didReset, true);
  assert.match(ui.byId("lm-upload-notice").textContent, /任务 #7.*可以关闭/);
  assert.equal(ui.byId("lm-upload-result-link").hash, "lm-upload-job-7");
  assert.match(ui.byId("lm-upload-result-link").textContent, /任务 #7.*错误详情/);
  assert.equal(ui.publications.at(-1).jobId, 7);
  assert.equal(ui.publications.at(-1).state, "accepted");
  assert.doesNotMatch(JSON.stringify(ui.publications), /one\.dll|sub\.pdb/);
  ui.submit();
  assert.equal(ui.byId("lm-upload-result-link").hash, "lm-model-activity",
    "a second submission must not direct a user to the previous job's result");
});
test("unconfirmed replies and actual rejections are distinct and never trigger an automatic retry", async () => {
  const ui = makeUI(); await tick(); ui.submit();
  ui.calls[0].reject(new Error("lost response")); await tick();
  assert.equal(ui.publications.at(-1).state, "unconfirmed");
  assert.match(ui.byId("lm-upload-notice").textContent, /确认没有同一任务后再重传/);
  assert.equal(ui.calls.length, 1);
  assert.equal(ui.form.didReset, undefined);
  ui.submit();
  ui.calls[1].reject(Object.assign(new ui.api.ApiError("版本冲突"), {status:409})); await tick();
  assert.equal(ui.publications.at(-1).state, "failed");
  assert.equal(ui.canLeave(), true);
});
test("closing mid-transfer signals interruption, after final bytes it signals unknown acceptance", async () => {
  const ui = makeUI(); await tick(); ui.submit();
  ui.window.dispatchEvent(new Event("pagehide"));
  assert.equal(ui.publications.at(-1).state, "interrupted");
  ui.calls[0].progress(4096, 4096, true);
  ui.window.dispatchEvent(new Event("pagehide"));
  assert.equal(ui.publications.at(-1).state, "unconfirmed");
});

test("optional summary counts both submodule pickers and identifies supplied name or version", async () => {
  const ui = makeUI(); await tick();
  const summary = ui.byId("lm-upload-extra-state");
  ui.fields.extra_pdb.files = [{ name: "pair.pdb" }];
  ui.fields.version.value = "demo-2";
  ui.form.dispatchEvent(new Event("change"));
  assert.match(summary.textContent, /子模块 DLL × 2，子模块 PDB × 1，名称：One，版本：demo-2/);
  ui.fields.extra_dll.files = [];
  ui.fields.name.value = "  ";
  ui.form.dispatchEvent(new Event("input"));
  assert.equal(summary.textContent, " · 子模块 PDB × 1，版本：demo-2");
  ui.submit();
  ui.calls[0].reject(new Error("lost reply")); await tick();
  assert.match(summary.textContent, /子模块 PDB × 1/);
});
