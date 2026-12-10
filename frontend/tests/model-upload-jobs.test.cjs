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
  constructor(tag = "") { super(); this.tag = tag; this.children = []; this.textContent = ""; }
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
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  focus() { this.focused = true; }
}
function ui() {
  const nodes = new Map(), window = new Node(), document = new Node(), timers = new Map();
  const copies = [];
  const navigator = { clipboard: { writeText: async (value) => { copies.push(value); } } };
  const get = (id) => {
    if (!nodes.has(id)) nodes.set(id, new Node());
    return nodes.get(id);
  };
  document.getElementById = get;
  document.createElement = (tag) => new Node(tag);
  const api = { listModelUploadJobs: async () => ({ upload_jobs: [] }) };
  vm.runInNewContext(script("project_model_uploads.js"), {
    window, document, navigator, LMApi: api,
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  });
  let reloads = 0;
  const board = window.LMModelUploads(3, async () => { reloads++; return true; });
  return { get, window, document, api, board, timers, copies, navigator, reloads: () => reloads };
}
const job = { name: "Pump", version: "a", id: 7, status: "queued", stage: "queued", files: ["pump.dll"] };
test("returning manager sees persisted rows; expanded details survive polling, model appears only on success", async () => {
  const { get, api, board, timers, reloads } = ui();
  const list = get("lm-upload-list");
  board.setAccess(true, []);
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
  api.listModelUploadJobs = async () => ({ upload_jobs: [], latest_model_id: 9 });
  await board.refresh();
  assert.equal(list.children.length, 0);
  assert.equal(get("lm-upload-sync").textContent, "", "disappeared is not a terminal status");
  assert.deepEqual([...timers.values()], [30000], "continue low-rate discovery while the page is visible");
  assert.equal(reloads(), 1);
});
test("status fetch failure preserves last known state, retries, and does not reveal raw list logs", async () => {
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

const tick = () => new Promise(setImmediate);
const failed = { ...job, status: "failed", stage: "silver_configure",
  error: { stage: "silver_configure", message: "设置属性时连接中断。", hint: "请核对任务详情。" } };
const diagnostic = {
  stage: "silver_configure", operation: 'set_silver_property("macroStep", "0.001")', truncated: false,
  exception_chain: [
    { type: "ModelBuildError", message: "属性设置失败" },
    { type: "Pyro4.errors.ConnectionClosedError", message: "receiving: not enough data\nsecond line",
      traceback: "call.py:11 (set_property)\npeer.py:9 (receive)" },
  ],
  console: { status: "available", truncated: false, text: "load host32\n<silver-frame>literal text</silver-frame>\n" },
};
function descendants(node, tag) {
  return node.children.flatMap(child => [...(child.tag === tag ? [child] : []), ...descendants(child, tag)]);
}
function toggle(row, open) { row.open = open; row.dispatchEvent(new Event("toggle")); }
async function failedBoard(detail = { ...failed, error_diagnostics: diagnostic }) {
  const u = ui();
  u.board.setAccess(true, [], []);
  u.api.listModelUploadJobs = async () => ({upload_jobs:[failed]});
  const reads = [];
  u.api.getModelUploadJob = async (pid, id) => { reads.push([pid, id]); return { upload_job: detail }; };
  await u.board.refresh();
  return { ...u, reads, row: u.get("lm-upload-list").children[0] };
}

test("failure is fetched once on expansion; multiline causes and console are rendered and copied verbatim", async () => {
  const u = await failedBoard();
  assert.deepEqual(u.reads, [], "polling and rendering a failed list item are not evidence requests");
  assert.equal(descendants(u.row, "pre").length, 0);
  toggle(u.row, true); toggle(u.row, false); toggle(u.row, true);
  await tick();
  const [report] = descendants(u.row, "pre"), [button] = descendants(u.row, "button");
  assert.equal(report.tabIndex, 0);
  assert.equal(report.role, "region");
  assert.match(report.textContent, /任务 #7.*Pump/);
  assert.match(report.textContent, /设置模型属性 \(silver_configure\)/);
  assert.ok(report.textContent.includes(diagnostic.operation));
  for (const cause of diagnostic.exception_chain) {
    assert.ok(report.textContent.includes(cause.type + ": " + cause.message));
    if (cause.traceback) assert.ok(report.textContent.includes(cause.traceback));
  }
  assert.ok(report.textContent.endsWith(diagnostic.console.text));
  assert.equal(report.children.length, 0, "diagnostics are only text, never parsed markup");
  button.dispatchEvent(new Event("click")); await tick();
  assert.deepEqual(u.copies, [report.textContent]);
  assert.match(descendants(u.row, "p").find(n => n.role === "status").textContent, /已复制/);
  await u.board.refresh(); toggle(u.row, false); toggle(u.row, true); await tick();
  assert.deepEqual(u.reads, [[3, 7]]);
  assert.equal(descendants(u.row, "pre")[0], report);
});

test("missing, empty, unreadable and uncaptured logs differ, and omission is never reported as completeness", async () => {
  for (const [status, expected] of [
    ["missing", /未找到控制台日志文件/], ["empty", /控制台日志为空/],
    ["unreadable", /无法读取控制台日志/], ["not_captured", /未采集控制台输出/],
  ]) {
    const u = await failedBoard({ ...failed, error_diagnostics: {
      stage: "silver_configure", exception_chain: [], console: { status },
    } });
    toggle(u.row, true); await tick();
    const [pre] = descendants(u.row, "pre");
    assert.match(pre.textContent, expected);
    assert.match(pre.textContent, /失败操作：未记录/);
    assert.match(pre.textContent, /未记录原始异常/);
  }
  const u = await failedBoard({ ...failed, error_diagnostics: { ...diagnostic, truncated: true,
    console: {...diagnostic.console, truncated: true} } });
  toggle(u.row, true); await tick();
  assert.match(descendants(u.row, "pre")[0].textContent, /部分诊断已截断[\s\S]*Silver 控制台（已截断）：\n仅保留日志末尾片段/);
});

test("HTTP intranet can copy a selection, and a denied clipboard never displays a false success", async () => {
  const u = await failedBoard();
  toggle(u.row, true); await tick();
  const [report] = descendants(u.row, "pre"), [button] = descendants(u.row, "button");
  const live = descendants(u.row, "p").find(n => n.role === "status");
  let selected, commands = 0;
  u.document.createRange = () => ({selectNodeContents(node) { selected = node; }});
  u.window.getSelection = () => ({ removeAllRanges() {}, addRange() {} });
  u.navigator.clipboard = undefined;
  u.document.execCommand = cmd => { commands++; assert.equal(cmd, "copy"); return true; };
  button.dispatchEvent(new Event("click")); await tick();
  assert.equal(selected, report); assert.match(live.textContent, /已复制/);
  u.navigator.clipboard = { writeText: async () => { throw new Error("denied"); } };
  button.dispatchEvent(new Event("click")); await tick();
  assert.equal(report.focused, true);
  assert.match(live.textContent, /未允许自动复制.*已选中/);
  assert.equal(commands, 1, "do not bypass an explicit denial by retrying through a legacy API");
});

test("legacy-only failures and archived receipts do not invent evidence or render unfiltered audit data", async () => {
  const u = await failedBoard({ ...failed, error: { ...failed.error, detail: "secret-old-log" } });
  u.window.location = { hash:"#lm-upload-job-7" };
  u.api.listModelUploadJobs = async () => ({upload_jobs:[], legacy_failure:{
    id:19, name:"Old bundle", stage:"bundle_store", message:"secret-old-message", console:"secret-old-console"}});
  await u.board.refresh();
  assert.equal(u.get("lm-upload-list").children.length, 1);
  assert.equal(u.get("lm-upload-receipt").children[0], u.row);
  toggle(u.row, true); await tick();
  const report = descendants(u.row, "pre")[0].textContent;
  assert.match(report, /没有保存详细诊断/);
  assert.doesNotMatch(report, /secret-old/);
  const legacy = u.get("lm-upload-list").children[0];
  toggle(legacy, true); await tick();
  const text = descendants(legacy, "p").map(p => p.textContent).join(" ");
  assert.match(text, /没有任务回执/);
  assert.doesNotMatch(text, /secret-old/);
  assert.equal(u.reads.length, 1);
});

test("forbidden and stale detail responses never restore evidence after access is lost", async () => {
  const u = await failedBoard();
  let settle;
  u.api.getModelUploadJob = () => new Promise(resolve => { settle = resolve; });
  toggle(u.row, true);
  u.board.setAccess(false, [], []);
  settle({upload_job:{...failed,error_diagnostics:diagnostic}}); await tick();
  assert.equal(descendants(u.row, "pre").length, 0);
  assert.equal(u.get("lm-upload-list").children.length, 0);
  u.board.setAccess(true, [], []); await u.board.refresh();
  u.api.getModelUploadJob = async () => { throw Object.assign(new Error(), {status:403}); };
  toggle(u.get("lm-upload-list").children[0], true); await tick();
  assert.equal(u.get("lm-model-activity").hidden, true);
  assert.equal(u.get("lm-upload-list").children.length, 0);
  assert.equal(u.reloads(), 1);
});

test("an already-open running job loads its failure; a temporary detail error offers retry, not resubmission", async () => {
  const u = ui();
  u.board.setAccess(true, [], []);
  u.api.listModelUploadJobs = async () => ({upload_jobs:[{...job, status:"running"}]});
  await u.board.refresh();
  const row = u.get("lm-upload-list").children[0];
  toggle(row, true);
  u.api.getModelUploadJob = async () => { throw new Error("offline"); };
  u.api.listModelUploadJobs = async () => ({upload_jobs:[failed]});
  await u.board.refresh(); await tick();
  assert.match(descendants(row, "p").find(n => n.role === "status").textContent, /暂时无法读取/);
  assert.equal(descendants(row, "pre").length, 0);
  u.api.getModelUploadJob = async () => ({upload_job:{...failed,error_diagnostics:diagnostic}});
  const [retry] = descendants(row, "button");
  assert.equal(retry.textContent, "重试读取详情");
  retry.dispatchEvent(new Event("click")); await tick();
  assert.match(descendants(row, "pre")[0].textContent, /receiving: not enough data/);
  assert.equal(descendants(row, "button").length, 1);
});

test("a receipt for an older failure opens the precise job beyond the recent list without repolling its log", async () => {
  const u = ui(); const reads = [];
  u.window.location = { hash:"#lm-upload-job-7" };
  u.board.setAccess(true, [], []);
  u.api.getModelUploadJob = async (pid,id) => { reads.push([pid,id]); return {upload_job:{...failed,error_diagnostics:diagnostic}}; };
  await u.board.refresh();
  const row = u.get("lm-upload-receipt").children[0];
  assert.equal(row.id, "lm-upload-job-7");
  assert.equal(u.get("lm-upload-list").children.length, 0, "an archived receipt is not a board row");
  assert.equal(row.open, true);
  assert.equal(row.children[0].focused, true);
  toggle(row, true); await tick(); await u.board.refresh();
  assert.equal(descendants(row, "pre").length, 1);
  assert.deepEqual(reads, [[3,7]]);
  u.window.location.hash = "#lm-model-activity";
  u.window.dispatchEvent(new Event("hashchange")); await tick();
  assert.equal(u.get("lm-upload-receipt").children.length, 0);
  assert.equal(u.get("lm-upload-receipt-panel").hidden, true);
  u.window.dispatchEvent(new Event("pagehide"));
  assert.equal(u.get("lm-upload-list").children.length, 0, "no cached diagnostic DOM on browser back");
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

test("a fast or cross-browser success refreshes cards even before the first observed job", async () => {
  const u = ui();
  const hints = [{id:"transfer1", state:"accepted", jobId:7, label:"已接收"}];
  u.window.LMModelUploadStatus = {forProject: () => hints};
  u.board.setAccess(true, [{id:12}]);
  u.api.listModelUploadJobs = async (pid, query) => {
    assert.equal(pid, 3); assert.equal(query.view, "board");
    return {upload_jobs:[], latest_model_id:13};
  };
  u.window.dispatchEvent(Object.assign(new Event("lm-model-upload-accepted"), {detail:{projectId:3}}));
  await tick();
  assert.equal(u.reloads(), 1);
  u.board.setAccess(true, [{id:12}, {id:13}]);
  await u.board.refresh();
  assert.equal(u.reloads(), 1);
  assert.equal(u.get("lm-upload-list").children.length, 0);
  assert.equal(u.get("lm-upload-transfers").children.length, 0);
  assert.equal(u.get("lm-upload-empty").hidden, false);
  assert.equal(u.get("lm-upload-sync").textContent, "");
});

test("an active loss without a published model is never described as success", async () => {
  const u = ui();
  u.board.setAccess(true, [{id:12}]);
  u.api.listModelUploadJobs = async () => ({upload_jobs:[job],latest_model_id:12});
  await u.board.refresh();
  u.api.listModelUploadJobs = async () => ({upload_jobs:[{...failed,id:8}],latest_model_id:12});
  await u.board.refresh();
  assert.equal(u.reloads(), 0);
  assert.equal(u.get("lm-upload-list").children[0].id, "lm-upload-job-8");
  assert.doesNotMatch(u.get("lm-upload-sync").textContent, /完成|成功/);
});

test("a bookmarked successful receipt is separate and never listed as outstanding", async () => {
  const u = ui();
  u.window.location = {hash:"#lm-upload-job-7"};
  u.board.setAccess(true, [{id:9}]);
  u.api.listModelUploadJobs = async () => ({upload_jobs:[], latest_model_id:9});
  u.api.getModelUploadJob = async () => ({upload_job:{...job,status:"succeeded",model_id:9}});
  await u.board.refresh();
  assert.equal(u.get("lm-upload-list").children.length, 0);
  assert.equal(u.get("lm-upload-empty").hidden, false);
  assert.equal(u.get("lm-upload-receipt-panel").hidden, false);
  assert.equal(u.get("lm-upload-receipt").children[0].open, true);
  assert.equal(u.reloads(), 0);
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
  assert.equal(transfers.children.length, 0, "the global receipt is not a persistent board item");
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
