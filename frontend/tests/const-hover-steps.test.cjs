const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");

function loadConstDisplay() {
  const window = {};
  vm.runInNewContext(read("app/static/js/lanmatrix/const_display.js"), { window });
  assert.equal(typeof window.LMConstDisplay?.createConstResolver, "function");
  return window.LMConstDisplay;
}

const constDisplay = loadConstDisplay();
const CONST_ROWS = [
  { const_name: "BASE", const_value: "0x10", const_jname: "ベース", const_note: "基本値" },
  { const_name: "SIX", const_value: "0x6", const_jname: "六", const_note: "六値" },
  { const_name: "LIMIT", const_value: "BASE + SIX * 2", const_jname: "上限", const_note: "最大値" },
  { const_name: "PLAIN", const_value: "42", const_jname: "素", const_note: "" },
  { const_name: "ONLY", const_value: "0x10", const_jname: "", const_note: "" },
];

function docFor(steps) {
  return {
    input_signals: [["IN", "path.in"]],
    expected_signals: [["OUT", "path.out"]],
    steps: steps || [{
      no: 1,
      purpose: "",
      operation: "",
      subroutine: "",
      args: "BASE, param_name",
      inputs: ["BASE + 2"],
      expecteds: ["0x10"],
      timing: "",
    }],
  };
}

class FakeEvent {
  constructor(type) {
    this.type = type;
    this.defaultPrevented = false;
    this.target = null;
  }
  preventDefault() { this.defaultPrevented = true; }
  stopImmediatePropagation() {}
}

class FakeClassList {
  constructor() { this._set = new Set(); }
  add(...names) { names.forEach((name) => this._set.add(name)); }
  remove(...names) { names.forEach((name) => this._set.delete(name)); }
  toggle(name, force) {
    if (force === undefined) {
      if (this._set.has(name)) { this._set.delete(name); return false; }
      this._set.add(name);
      return true;
    }
    if (force) this._set.add(name); else this._set.delete(name);
    return !!force;
  }
  contains(name) { return this._set.has(name); }
}

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag || "div").toUpperCase();
    this.className = "";
    this.children = [];
    this.parentElement = null;
    this.attributes = new Map();
    this.dataset = {};
    this.style = {};
    this.classList = new FakeClassList();
    this._listeners = new Map();
    this._innerHTML = "";
    this.htmlWrites = 0;
    this.hidden = false;
    this.disabled = false;
    this.isConnected = false;
    this.title = "";
    this.value = "";
    this.textContent = "";
    this.tabIndex = -1;
  }
  get innerHTML() { return this._innerHTML; }
  set innerHTML(value) { this._innerHTML = String(value); this.htmlWrites += 1; }
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  removeEventListener(type, fn) {
    const list = this._listeners.get(type) || [];
    const index = list.indexOf(fn);
    if (index >= 0) list.splice(index, 1);
  }
  dispatchEvent(event) {
    if (!event.target) event.target = this;
    const list = (this._listeners.get(event.type) || []).slice();
    for (const fn of list) fn.call(this, event);
    return !event.defaultPrevented;
  }
  appendChild(child) {
    if (child.parentElement) child.remove();
    child.parentElement = this;
    child.isConnected = true;
    this.children.push(child);
    return child;
  }
  append(...nodes) { nodes.forEach((node) => this.appendChild(node)); }
  replaceChildren(...nodes) {
    this.children.forEach((child) => {
      child.parentElement = null;
      child.isConnected = false;
    });
    this.children = [];
    this.append(...nodes);
  }
  remove() {
    if (!this.parentElement) return;
    const index = this.parentElement.children.indexOf(this);
    if (index >= 0) this.parentElement.children.splice(index, 1);
    this.parentElement = null;
    this.isConnected = false;
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === "id") this.id = String(value);
  }
  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }
  matches(selector) {
    if (selector.startsWith(".")) {
      return (" " + this.className + " ").includes(" " + selector.slice(1) + " ");
    }
    if (selector.startsWith("#")) return this.id === selector.slice(1);
    const attr = selector.match(/^([a-z0-9]+)?\[([a-z0-9_-]+)(?:="([^"]*)")?\]$/i);
    if (attr) {
      if (attr[1] && this.tagName !== attr[1].toUpperCase()) return false;
      const key = attr[2];
      const dataKey = key.startsWith("data-") ? key.slice(5) : null;
      if (dataKey === null || !Object.prototype.hasOwnProperty.call(this.dataset, dataKey)) return false;
      return attr[3] === undefined || String(this.dataset[dataKey]) === attr[3];
    }
    return this.tagName === selector.toUpperCase();
  }
  closest(selector) {
    let node = this;
    while (node) {
      if (node.matches && node.matches(selector)) return node;
      node = node.parentElement;
    }
    return null;
  }
  querySelectorAll(selector) {
    const out = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (child.matches && child.matches(selector)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  contains(node) {
    if (node === this) return true;
    return this.children.some((child) => child.contains(node));
  }
  focus() {}
  select() {}
  blur() {}
  getBoundingClientRect() { return { width: 300, height: 200 }; }
}

class FakeHost extends FakeElement {
  constructor() {
    super("div");
    this.customQueries = new Map();
  }
  querySelectorAll(selector) {
    if (this.customQueries.has(selector)) return this.customQueries.get(selector).slice();
    return super.querySelectorAll(selector);
  }
}

class FakeDialog extends FakeElement {
  constructor() {
    super("dialog");
    this.bySelector = new Map();
    this.open = false;
  }
  querySelector(selector) {
    if (this.bySelector.has(selector)) return this.bySelector.get(selector);
    return super.querySelector(selector);
  }
  show() { this.open = true; }
  close() { this.open = false; this.dispatchEvent(new FakeEvent("close")); }
}

class FakeDocument extends FakeElement {
  constructor() {
    super("#document");
    this.byId = new Map();
    this.activeElement = null;
    this.body = new FakeElement("body");
    this.body.isConnected = true;
    this.body.parentElement = this;
    this.children.push(this.body);
  }
  createElement(tag) { return new FakeElement(tag); }
  getElementById(id) { return this.byId.get(id) || null; }
}

function makeCell(dataset, value) {
  const cell = new FakeElement("input");
  cell.dataset = Object.assign({}, dataset);
  cell.value = value;
  return cell;
}

function makeEditorHarness(cells) {
  const document = new FakeDocument();
  const host = new FakeHost();
  if (cells) host.customQueries.set(".lm-st-cell", cells);
  const dialog = new FakeDialog();
  dialog.bySelector.set("#lm-steps-body", host);
  dialog.bySelector.set("#lm-steps-heading", new FakeElement("div"));
  dialog.bySelector.set("#lm-steps-title", new FakeElement("span"));
  dialog.bySelector.set("#lm-steps-save", new FakeElement("button"));
  dialog.bySelector.set("#lm-steps-error", new FakeElement("div"));
  document.byId.set("lm-steps-dialog", dialog);
  const window = {
    document,
    LMConstDisplay: constDisplay,
    navigator: {},
    isSecureContext: false,
    addEventListener() {},
    removeEventListener() {},
  };
  window.window = window;
  const context = {
    window,
    document,
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    requestAnimationFrame: (cb) => { cb(); return 1; },
    localStorage: { getItem: () => null, setItem: () => {} },
    navigator: {},
    Event: FakeEvent,
    Promise,
  };
  vm.runInNewContext(read("app/static/js/lanmatrix/steps_editor.js"), context);
  return { window, document, dialog, host };
}

function inputTag(html, marker) {
  const match = html.match(new RegExp("<input\\b[^>]*" + marker + "[^>]*>"));
  assert.ok(match, "expected an input with " + marker);
  return match[0];
}

function attr(tag, name) {
  const match = tag.match(new RegExp("\\b" + name + '="([^"]*)"'));
  return match ? match[1] : null;
}

test("built-in steps HTML renders constant tooltips for inputs, expecteds, and args", () => {
  const harness = makeEditorHarness();
  harness.window.LMStepsEditor.open({ id: 1, title: "T", steps: docFor() }, { references: false });
  const editor = harness.window.LMStepsEditor._instance;
  editor._constResolver = constDisplay.createConstResolver(CONST_ROWS);
  const html = editor._stepsTable({
    left: [["no", "No"], ["args", "引数"]],
    right: [],
  }, false);

  const argsTag = inputTag(html, 'data-f="args"');
  assert.match(attr(argsTag, "title") || "", /真实值: 16, param_name/,
    "args must be resolved in asArgs mode");
  const inputTagEl = inputTag(html, 'data-arr="inputs"');
  assert.match(attr(inputTagEl, "title") || "", /真实值: 18/);
  const expectedTagEl = inputTag(html, 'data-arr="expecteds"');
  assert.match(attr(expectedTagEl, "title") || "", /真实值: 16/);
});

test("_loadRefData updates built-in titles in place and input edits refresh them live", async () => {
  const inputCell = makeCell({ i: "0", arr: "inputs", j: "0" }, "BASE + 2");
  const expectedCell = makeCell({ i: "0", arr: "expecteds", j: "0" }, "0x10");
  const argsCell = makeCell({ i: "0", f: "args" }, "BASE, param_name");
  const purposeCell = makeCell({ i: "0", f: "purpose" }, "BASE");
  const cells = [inputCell, expectedCell, argsCell, purposeCell];
  const harness = makeEditorHarness(cells);
  harness.window.LMStepsEditor.open({ id: 2, title: "T2", steps: docFor() }, { references: false });
  const editor = harness.window.LMStepsEditor._instance;
  const writesBefore = harness.host.htmlWrites;

  editor.loadRef = () => Promise.resolve({ lib: [], const: CONST_ROWS, io: [] });
  editor._refLoaded = false;
  editor._loadRefData();
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(harness.host.htmlWrites, writesBefore, "ref resolution must not re-render the DOM");
  assert.match(inputCell.title, /真实值: 18/);
  assert.match(expectedCell.title, /真实值: 16/);
  assert.match(argsCell.title, /真实值: 16, param_name/);
  assert.equal(purposeCell.title, "", "non-signal fields do not receive constant tooltips");

  inputCell.value = "LIMIT";
  inputCell.dispatchEvent(new FakeEvent("input"));
  assert.match(inputCell.title, /真实值: 28/);

  argsCell.value = "LIMIT, 0x10";
  argsCell.dispatchEvent(new FakeEvent("input"));
  assert.match(argsCell.title, /真实值: 28, 16/);

  expectedCell.value = "BASE + 1";
  expectedCell.dispatchEvent(new FakeEvent("input"));
  assert.match(expectedCell.title, /真实值: 17/);

  expectedCell.value = "10";
  expectedCell.dispatchEvent(new FakeEvent("input"));
  assert.equal(expectedCell.title, "", "plain literals clear stale tooltips");
});

test("opening without loadRef clears a reused view's reference data and resolver", () => {
  const harness = makeEditorHarness();
  harness.window.LMStepsEditor.open({ id: 3, title: "T3", steps: docFor() }, { references: false });
  const editor = harness.window.LMStepsEditor._instance;
  const calls = [];
  editor.view = {
    setRefData(data) { calls.push(data); },
    setDoc() {},
    resize() {},
  };
  editor._viewTextCells = false;
  editor._constResolver = constDisplay.createConstResolver(CONST_ROWS);

  harness.window.LMStepsEditor.open({ id: 4, title: "T4", steps: docFor() }, { references: false });

  assert.deepEqual(calls, [null], "reused Univer view must drop the previous project's constants");
  assert.equal(editor._constResolver, null);
});

test("reference panel shows resolved values, searches them, and keeps copy tokens strict", () => {
  const document = new FakeDocument();
  const window = { document, LMConstDisplay: constDisplay, navigator: {} };
  window.window = window;
  vm.runInNewContext(read("app/static/js/lanmatrix/steps_ref_panel.js"), {
    window,
    document,
    navigator: {},
  });
  const panel = new window.LMStepsRefPanel(new FakeElement("div"));
  panel.setData({ lib: [], const: CONST_ROWS, io: [] });
  panel._setTab("const");

  const byCopy = new Map(panel.data.const.map((entry) => [entry.copy, entry]));
  const limit = byCopy.get("上限(LIMIT)");
  const base = byCopy.get("ベース(BASE)");
  const plain = byCopy.get("素(PLAIN)");
  const only = byCopy.get("ONLY");
  assert.ok(limit && base && plain && only, "all const entries are present");

  assert.equal(limit.copy, "上限(LIMIT)");
  assert.equal(base.copy, "ベース(BASE)");
  assert.equal(only.copy, "ONLY");
  assert.doesNotMatch(limit.copy, /28|=/, "copy token must stay const_jname(const_name)");
  assert.equal(limit.sub, "LIMIT · BASE + SIX * 2 = 28");
  assert.equal(base.sub, "BASE · 0x10 = 16");
  assert.equal(plain.sub, "PLAIN = 42");
  assert.equal(only.sub, "0x10 = 16");
  assert.equal(limit.resolvedValue, "28");
  assert.equal(base.resolvedValue, "16");
  assert.match(limit.hay, /28/, "resolved value is searchable");
  assert.match(base.hay, /16/, "resolved hex value is searchable");
  assert.match(only.hay, /16/, "resolved value is searchable when const_jname is absent");

  panel.query = "28";
  panel._renderList();
  assert.deepEqual(panel._visible.map((entry) => entry.copy), ["上限(LIMIT)"]);

  panel.query = "";
  panel._renderList();
  const limitIndex = panel.data.const.findIndex((entry) => entry.copy === "上限(LIMIT)");
  const baseIndex = panel.data.const.findIndex((entry) => entry.copy === "ベース(BASE)");
  const limitEl = panel.listEl.children[limitIndex];
  const baseEl = panel.listEl.children[baseIndex];
  assert.equal(limitEl.title, "点击复制：上限(LIMIT)\n真实值: 28");
  assert.equal(baseEl.title, "点击复制：ベース(BASE)\n真实值: 16");
});

test("project task and home pages load const_display before the steps scripts", () => {
  for (const file of ["app/templates/lanmatrix/project_tasks.html", "app/templates/lanmatrix/home.html"]) {
    const html = read(file);
    const scripts = [...html.matchAll(/<script[^>]+src="\{\{\s*static_asset_url\('([^']+)'\)\s*\}\}"/g)]
      .map((match) => match[1]);
    const constIndex = scripts.indexOf("js/lanmatrix/const_display.js");
    assert.ok(constIndex >= 0, file + " must load const_display.js");
    assert.equal(scripts[constIndex + 1], "js/lanmatrix/steps_ref_panel.js",
      file + " must load const_display.js directly before steps_ref_panel.js");
    assert.ok(constIndex < scripts.indexOf("js/lanmatrix/steps_editor.js"),
      file + " must load const_display.js before steps_editor.js");
  }
});
