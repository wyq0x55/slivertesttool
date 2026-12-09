const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const script = (name) => fs.readFileSync(path.join(__dirname, "../../app/static/js/lanmatrix", name), "utf8");

test("upload uses the session CSRF token, reports bytes separately and requires a 202 receipt", async () => {
  let xhr;
  class Request {
    constructor() { xhr = this; this.upload = {}; this.headers = {}; }
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader(name, val) { this.headers[name] = val; }
    send(body) { this.body = body; }
  }
  const window = {};
  vm.runInNewContext(script("api.js"), {
    window, document: new EventTarget(), XMLHttpRequest: Request, FormData,
    fetch: async () => ({ status: 200, text: async () => JSON.stringify({
      success: true, data: { csrf_token: "fixture" },
    }) }),
  });
  await window.LMReady;
  const api = window.LMApi, fd = new FormData(), percentages = [];
  const queued = api.queueModelUpload(3, fd, (n) => percentages.push(n));
  assert.equal(xhr.method, "POST");
  assert.equal(xhr.url, "/api/v1/projects/3/models/upload-jobs");
  assert.deepEqual(xhr.headers, { "X-CSRF-Token": "fixture" });
  assert.equal(xhr.body, fd);
  xhr.upload.onprogress({ lengthComputable: true, loaded: 5, total: 10 });
  xhr.upload.onload();
  assert.deepEqual(percentages, [50, 100]);
  const response = (status, data) => { xhr.status = status; xhr.responseText = JSON.stringify(data); xhr.onload(); };
  response(202, { success: true, data: { upload_job: { id: 7 } } });
  assert.equal((await queued).upload_job.id, 7);
  for (const [status, payload, code] of [
    [201, { success: true, data: { models: [] } }, "BAD_RESPONSE"],
    [202, { success: true, data: {} }, "BAD_RESPONSE"],
    [409, { success: false, error: { code: "CONFLICT", message: "duplicate" } }, "CONFLICT"],
  ]) {
    const result = api.queueModelUpload(3, fd, () => {});
    response(status, payload);
    await assert.rejects(result, (e) => e.code === code);
  }
});

class Node extends EventTarget {
  constructor() { super(); this.children = []; this.textContent = ""; }
  set textContent(value) { this.replaceChildren(); this.text = value; }
  get textContent() { return this.text; }
  append(...nodes) { nodes.forEach((node) => this.insertBefore(node, null)); }
  insertBefore(node, before) {
    node.remove();
    this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, node);
    node.parent = this;
  }
  remove() {
    if (this.parent) { this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  }
  replaceChildren() { for (const node of this.children.slice()) node.remove(); }
  removeAttribute(name) { delete this[name]; }
}
function ui() {
  const nodes = new Map(), window = new Node(), document = new Node(), timers = new Map();
  const get = (id) => {
    if (!nodes.has(id)) nodes.set(id, new Node());
    return nodes.get(id);
  };
  document.getElementById = get;
  document.createElement = () => new Node();
  const api = { listModelUploadJobs: async () => ({ upload_jobs: [] }) };
  vm.runInNewContext(script("project_model_uploads.js"), {
    window, document, LMApi: api,
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  });
  let reloads = 0;
  const board = window.LMModelUploads(3, async () => { reloads++; return true; });
  return { get, window, document, api, board, timers, reloads: () => reloads };
}
const job = { name: "Pump", version: "a", id: 7, status: "queued", stage: "queued", files: ["pump.dll"] };
test("returning manager sees persisted rows; expanded details survive polling, model appears only on success", async () => {
  const { get, api, board, timers, reloads } = ui();
  const list = get("lm-upload-list");
  board.setAccess(true, [{ id: 19, upload_job_id: 7 }], []);
  api.listModelUploadJobs = async () => ({ upload_jobs: [job] });
  await board.refresh();
  assert.equal(list.children.length, 1, "do not duplicate a job as a legacy failure");
  const row = list.children[0];
  assert.ok(!row.open);
  const status = () => row.children[0].children[0].textContent;
  assert.equal(status(), "已排队");
  row.open = true;
  api.listModelUploadJobs = async () => ({ upload_jobs: [{ ...job, status: "running", stage: "bundle_generate" }] });
  await board.refresh();
  assert.equal(list.children[0], row);
  assert.equal(status(), "处理中");
  assert.equal(row.open, true);
  assert.equal(timers.size, 1);
  assert.equal(reloads(), 0);
  api.listModelUploadJobs = async () => ({ upload_jobs: [{ ...job, status: "succeeded", model_id: 9, stage: "completed" }] });
  await board.refresh();
  assert.equal(status(), "已完成");
  assert.equal(timers.size, 0);
  assert.equal(reloads(), 1);
});
test("status fetch failure preserves last known state, retries, and never submits or reveals logs", async () => {
  const { board, api, get, timers } = ui();
  board.setAccess(true, [], []);
  api.listModelUploadJobs = async () => ({ upload_jobs: [{
    ...job, status: "failed", error: { stage: "bundle_dependencies", message: "缺少依赖", hint: "请补充库。",
      detail: "private trace", console: "private console" },
  }] });
  await board.refresh();
  const row = get("lm-upload-list").children[0];
  assert.equal(row.children[0].children[0].textContent, "失败");
  assert.match(row.children[1].children.map((p) => p.textContent).join(" "), /缺少依赖.*请补充库/);
  assert.doesNotMatch(row.children[1].children.map((p) => p.textContent).join(" "), /private/);
  api.listModelUploadJobs = async () => { throw new Error("unreachable"); };
  await board.refresh();
  assert.equal(get("lm-upload-list").children[0], row);
  assert.match(get("lm-upload-sync").textContent, /自动重试/);
  assert.equal(timers.size, 1);
  api.listModelUploadJobs = async () => { throw Object.assign(new Error(), { status: 403 }); };
  await board.refresh();
  assert.equal(get("lm-model-activity").hidden, true);
  assert.equal(get("lm-upload-list").children.length, 0);
  assert.equal(timers.size, 0);
});

test("100% transmitted is not acceptance; an older empty list cannot erase a new receipt", async () => {
  const { api, board, get } = ui();
  board.setAccess(true, [], []);
  board.begin("Pump");
  board.progress(100);
  assert.match(get("lm-upload-notice").textContent, /等待服务器回执/);
  assert.equal(get("lm-upload-list").children.length, 0);
  let release;
  api.listModelUploadJobs = () => new Promise((resolve) => { release = resolve; });
  const oldRead = board.refresh();
  api.listModelUploadJobs = async () => ({ upload_jobs: [job] });
  board.accepted(job); board.end();
  release({ upload_jobs: [] });
  await oldRead;
  assert.equal(get("lm-upload-list").children.length, 1);
  assert.equal(get("lm-upload-transfer").hidden, true);
  assert.match(get("lm-upload-notice").textContent, /可以离开/);
  board.notAccepted(true);
  assert.match(get("lm-upload-notice").textContent, /确认没有同一任务后再重传/);
});
