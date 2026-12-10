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
  const api = window.LMApi, fd = new FormData(), progress = [];
  const queued = api.queueModelUpload(3, fd, (...p) => progress.push(p));
  assert.equal(xhr.method, "POST");
  assert.equal(xhr.url, "/api/v1/projects/3/models/upload-jobs");
  assert.deepEqual(xhr.headers, { "X-CSRF-Token": "fixture" });
  assert.equal(xhr.body, fd);
  xhr.upload.onprogress({ lengthComputable: true, loaded: 5, total: 10 });
  xhr.upload.onload({ loaded: 10, total: 10, lengthComputable: true });
  assert.deepEqual(progress, [[5, 10, false], [10, 10, true]]);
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
  assert.deepEqual([...timers.values()], [30000], "continue low-rate discovery while the page is visible");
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

test("a receipt from another tab refreshes only its own project, including an initially empty board", async () => {
  const { api, board, get, window } = ui();
  board.setAccess(true, [], []);
  let count = 0;
  api.listModelUploadJobs = async () => { ++count; return { upload_jobs: [job] }; };
  const dispatch = (projectId) => window.dispatchEvent(Object.assign(new Event("lm-model-upload-accepted"), {
    detail: { projectId },
  }));
  dispatch(4);
  assert.equal(count, 0);
  dispatch(3);
  await new Promise(setImmediate);
  assert.equal(count, 1);
  assert.equal(get("lm-upload-list").children.length, 1);
});

test("the project board shows the browser transfer before the server can list it, hands off by receipt id", async () => {
  const { api, board, get, window } = ui();
  let calls = 0;
  api.listModelUploadJobs = async () => { calls++; return { upload_jobs: [] }; };
  let hints = [{ id:"transfer1", state:"sending", label:"上传中 43%", description:"请保留独立上传窗口。", jobId:null }];
  window.LMModelUploadStatus = {forProject: (p) => { assert.equal(p, 3); return hints; }};
  const changed = () => window.dispatchEvent(new Event("lm-model-upload-change"));
  board.setAccess(true, [], []);
  await board.refresh();
  const transfers = get("lm-upload-transfers"), server = get("lm-upload-list"), empty = get("lm-upload-empty");
  assert.equal(server.children.length, 0);
  assert.equal(transfers.children.length, 1);
  assert.match(transfers.children[0].textContent, /43%/);
  assert.equal(empty.hidden, true);
  hints = [{...hints[0], state:"awaiting_receipt", label:"等待服务器确认"}]; changed();
  assert.match(transfers.children[0].textContent, /等待服务器确认/);
  assert.equal(calls, 1, "byte updates never trigger server queries");
  hints = [{...hints[0], state:"accepted", label:"已接收", jobId:7}]; changed();
  assert.equal(transfers.children.length, 1, "keep receipt visible until server lists the job");
  api.listModelUploadJobs = async () => ({upload_jobs:[job]});
  await board.refresh();
  assert.equal(transfers.children.length, 0);
  assert.equal(server.children.length, 1);
  board.setAccess(false, [], []);
  changed();
  assert.equal(transfers.children.length, 0, "local hints do not grant manager access");
  assert.equal(server.children.length, 0);
});

test("idle discovery finds an upload whose receipt event was missed, then stops fetching when hidden", async () => {
  const { api, board, get, timers, document, window } = ui();
  board.setAccess(true, [], []);
  await board.refresh();
  assert.equal(get("lm-upload-empty").hidden, false);
  const idle = [...timers.entries()][0];
  assert.equal(idle?.[1], 30000);
  api.listModelUploadJobs = async () => ({upload_jobs:[job]});
  await idle[0]();
  assert.equal(get("lm-upload-list").children.length, 1);
  assert.deepEqual([...timers.values()], [3000]);
  document.hidden = true; document.dispatchEvent(new Event("visibilitychange"));
  assert.equal(timers.size, 0);
  window.dispatchEvent(new Event("pagehide"));
  document.hidden = false; document.dispatchEvent(new Event("visibilitychange"));
  assert.equal(timers.size, 0);
});
