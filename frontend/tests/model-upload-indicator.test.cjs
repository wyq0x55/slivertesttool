const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const source = fs.readFileSync(path.resolve(__dirname, "../../app/static/js/lanmatrix/model_upload_status.js"), "utf8");
const scopeA = "a".repeat(32), scopeB = "b".repeat(32);
const payload = {id:"one", projectId:7, state:"sending", total:100, loaded:43};
class Element extends EventTarget {
  constructor() { super(); this.hidden = true; this.children = []; this.dataset = {}; }
  setAttribute(k,v) { this[k] = v; }
  removeAttribute(k) { delete this[k]; }
  append(...items) { this.children.push(...items); items.forEach((x) => { x.parent = this; }); }
  remove() { this.parent.children = this.parent.children.filter((n) => n !== this); }
}
function storage(seed = {}) {
  return Object.assign(Object.create({
    getItem(k) {return this[k] ?? null;}, setItem(k,v) {this[k] = v;}, removeItem(k) {delete this[k];},
  }), seed);
}
function page(store, scope=scopeA, pid=7) {
  const ids = new Map(), get = (id) => {
    if (!ids.has(id)) ids.set(id, new Element()); return ids.get(id);
  };
  const box = get("lm-upload-indicator"); box.dataset.scope = scope;
  const document = Object.assign(new EventTarget(), {getElementById:get, createElement:() => new Element()});
  const window = Object.assign(new EventTarget(), {LM:{projectId:pid}});
  let now = Date.now(), timer;
  class Clock extends Date {static now() {return now;}}
  vm.runInNewContext(source, {window, document, Date:Clock, localStorage:store, CustomEvent,
    setTimeout(fn) {timer = fn; return 1;}}, {filename:"model_upload_status.js"});
  return {window, box, info: () => get("lm-upload-indicator-list").children[0]?.children,
    head: () => get("lm-upload-indicator-text").textContent,
    publish: (r) => window.LMModelUploadStatus.publish(r),
    send: (key, newValue) => window.dispatchEvent(Object.assign(new Event("storage"),{key,newValue})),
    advance(ms) {now += ms; const t = timer; timer = null; t?.();},
    clear: () => get("lm-upload-clear").dispatchEvent(new Event("click")),
  };
}
test("navigation to a different project restores a labelled receipt hint, not files or credentials", () => {
  const db = storage(), child = page(db);
  child.publish({...payload,name:"private-name",path:"private-path",csrf_token:"secret",response:"secret"});
  const key = Object.keys(db)[0];
  assert.deepEqual(Object.keys(JSON.parse(db[key])).sort(), ["id","jobId","loaded","projectId","state","total","updatedAt"].sort());
  assert.doesNotMatch(db[key], /private|secret/);
  const main = page(db,scopeA,8);
  assert.equal(main.head(), "上传中 43%");
  assert.equal(main.info()[3].href, "/lanmatrix/projects/7/models#lm-model-activity");
  assert.equal(page(db,scopeB).box.hidden, true, "a new login cannot see previous login activity");
  main.publish({...payload,state:"failed"}); // cannot publish on behalf of project 7 from project 8
  assert.equal(JSON.parse(db[key]).state,"sending");
  let receipts = 0;
  main.window.addEventListener("lm-model-upload-accepted", (e) => {assert.equal(e.detail.projectId,7); receipts++;});
  child.publish({...payload,state:"awaiting_receipt",loaded:100}); main.send(key, db[key]);
  assert.match(main.head(),/等待服务器确认/); assert.equal(receipts,0);
  child.publish({...payload,state:"accepted",jobId:10}); main.send(key, db[key]); main.send(key, db[key]);
  assert.equal(main.head(), "已接收"); assert.equal(receipts,1);
  assert.match(main.info()[2].textContent,/任务 #10 已接收，可关闭上传窗口/);
  main.clear(); assert.equal(main.box.hidden,true); assert.equal(Object.keys(db).length,0);
});
test("expired, malformed, stale and out-of-namespace messages never become trusted completion", () => {
  const db = storage(), child = page(db);
  const base = "lm:upload:v1:" + scopeA + ":7:";
  db[base + "broken"] = "{broken";
  db[base + "expired"] = JSON.stringify({...payload,id:"expired",updatedAt:Date.now()-86400001});
  child.publish(payload);
  const main = page(db);
  assert.ok(!db[base+"broken"] && !db[base+"expired"]); assert.match(main.head(),/上传中/);
  const original = db[base+"one"];
  for (const [key, bad] of [
    [base+"one", {id:"../foreign",projectId:7,state:"accepted",jobId:8}],
    [base+"one", {id:"one",projectId:8,state:"accepted",jobId:8}],
    [base+"one", {id:"one",projectId:7,state:"accepted",jobId:"x"}],
    [base+"one", {id:"one",projectId:7,state:"<b>done</b>",jobId:8}],
    [base.replace(scopeA,scopeB)+"one", {id:"one",projectId:7,state:"accepted",jobId:8}],
  ]) main.send(key, JSON.stringify({...bad,updatedAt:Date.now()+50}));
  assert.equal(main.head(),"上传中 43%");
  main.advance(151000); assert.equal(main.head(),"进度待核对");
  child.publish({...payload,state:"interrupted"}); main.send(base+"one", db[base+"one"]);
  assert.equal(main.head(),"传输中断"); main.send(base+"one",original); assert.equal(main.head(),"传输中断");
  assert.doesNotMatch(main.info()[2].textContent,/已接收，可关闭/);
});
test("separate per-transfer keys survive concurrent starts and a missing receipt stays uncertain", () => {
  const db = storage(), one = page(db), two = page(db);
  one.publish(payload); two.publish({...payload,id:"two",state:"unconfirmed"});
  const main = page(db); assert.equal(main.head(),"上传动态 · 2");
  main.clear(); assert.equal(main.head(),"上传中 43%"); assert.equal(Object.keys(db).length,1);
});

test("management subscriptions read only same-project sanitized hints, including restored or interrupted transfers", () => {
  const db = storage(), child = page(db);
  child.publish({...payload, name:"do-not-share"});
  const manager = page(db,scopeA);
  const snapshot = () => manager.window.LMModelUploadStatus.forProject(7);
  assert.equal(snapshot()[0].label, "上传中 43%");
  assert.deepEqual(Object.keys(snapshot()[0]).sort(), ["description","id","jobId","label","state"].sort());
  assert.doesNotMatch(JSON.stringify(snapshot()), /do-not-share/);
  assert.equal(manager.window.LMModelUploadStatus.forProject(8).length, 0);
  assert.equal(page(db,scopeB).window.LMModelUploadStatus.forProject(7).length, 0);
  let notifications = 0;
  manager.window.addEventListener("lm-model-upload-change", () => notifications++);
  child.publish({...payload, state:"interrupted"});
  const key = Object.keys(db)[0];
  manager.send(key, db[key]);
  assert.equal(snapshot()[0].label, "传输中断");
  assert.ok(notifications > 0);
  manager.clear();
  assert.equal(snapshot().length, 0);
});
