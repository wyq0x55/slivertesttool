/*
 * Hover-tooltip integration tests (Subtask B).
 *
 * Loads the REAL frontend/src/const_resolver.ts through typescript so every
 * tooltip string asserted here is the resolver's actual output (valueText,
 * nested-parenthesis intervals, NFKC jname dedupe). The two adapters are loaded
 * the same way the other univer tests load them.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const typescript = require("typescript");

const root = path.resolve(__dirname, "../..");

function transpileTs(relPath) {
  const filename = path.join(root, relPath);
  const source = fs.readFileSync(filename, "utf8");
  return {
    filename,
    output: typescript.transpileModule(source, {
      compilerOptions: {
        module: typescript.ModuleKind.CommonJS,
        target: typescript.ScriptTarget.ES2020,
      },
    }).outputText,
  };
}

function loadConstResolverModule() {
  const { filename, output } = transpileTs("frontend/src/const_resolver.ts");
  const exports_ = {};
  const moduleObj = { exports: exports_ };
  vm.runInNewContext(output, { exports: exports_, module: moduleObj, console }, { filename });
  assert.equal(typeof moduleObj.exports.createConstResolver, "function");
  return moduleObj.exports;
}

const constResolverModule = loadConstResolverModule();
const createConstResolver = constResolverModule.createConstResolver;

function makeRows() {
  return [
    { const_name: "ZERO", const_value: "0", const_jname: "ゼロ", const_note: "零" },
    { const_name: "BASE", const_value: "0x10", const_jname: "ベース", const_note: "基本値" },
    { const_name: "SIX", const_value: "0x6", const_jname: "六", const_note: "六値" },
    { const_name: "LIMIT", const_value: "BASE + SIX * 2", const_jname: "上限", const_note: "最大値" },
    { const_name: "NESTED", const_value: "(LIMIT - BASE) / 2", const_jname: "入れ子", const_note: "" },
    { const_name: "NUMBER_ROW", const_value: 42, const_jname: "数値", const_note: "" },
    { const_name: "HEX_ROW", const_value: "0x2A", const_jname: "十六進", const_note: "" },
    { const_name: "FLOAT_ROW", const_value: "10 / 4", const_jname: "小数", const_note: "" },
    { const_name: "U1G_DAT_ZERO", const_value: "0", const_jname: "データゼロ", const_note: "" },
    { const_name: "U1G_DATA_ZERO", const_value: "0", const_jname: "データゼロ2", const_note: "" },
    { const_name: "U2G_DAT_MAX", const_value: "65535", const_jname: "データ最大", const_note: "最大値" },
    { const_name: "SILS_CABIN_X_MAX", const_value: "800", const_jname: "座席最大", const_note: "" },
  ];
}

// ---------------------------------------------------------------------------
// CellTooltip.invalidate()
// ---------------------------------------------------------------------------

function makeTimerStub() {
  let nextId = 1;
  const pending = new Map();
  const cleared = [];
  return {
    pending,
    cleared,
    setTimeout(fn) {
      const id = nextId++;
      pending.set(id, fn);
      return id;
    },
    clearTimeout(id) {
      cleared.push(id);
      pending.delete(id);
    },
    runAll() {
      for (const [id, fn] of [...pending.entries()]) {
        pending.delete(id);
        fn();
      }
    },
  };
}

function makeFakeElement() {
  const el = {
    style: {},
    className: "",
    textContent: "",
    children: [],
    parentNode: null,
    offsetWidth: 120,
    offsetHeight: 24,
    clientWidth: 800,
    clientHeight: 600,
    appendChild(child) {
      child.parentNode = el;
      el.children.push(child);
      return child;
    },
    remove() { el.parentNode = null; },
    addEventListener() {},
    removeEventListener() {},
  };
  return el;
}

function loadCellTooltipModule() {
  const { filename, output } = transpileTs("frontend/src/cell_tooltip.ts");
  const exports_ = {};
  const moduleObj = { exports: exports_ };
  const timers = makeTimerStub();
  const documentStub = {
    createElement(tag) {
      if (tag === "canvas") {
        return { getContext: () => ({ font: "", measureText: () => ({ width: 0 }) }) };
      }
      return makeFakeElement();
    },
  };
  const sandbox = {
    exports: exports_,
    module: moduleObj,
    console,
    require: (id) => (id === "./collab_overlay" ? { projectCell: () => null } : {}),
    window: { setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout },
    document: documentStub,
    getComputedStyle: () => ({ position: "static" }),
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(output, sandbox, { filename });
  return { CellTooltip: moduleObj.exports.CellTooltip, timers };
}

test("CellTooltip.invalidate resets curKey, hides the bubble and re-reads the same cell", () => {
  const { CellTooltip, timers } = loadCellTooltipModule();
  let text = "first tooltip";
  let lookups = 0;
  const tip = new CellTooltip(makeFakeElement(), {
    getUniver: () => null,
    getUnitId: () => null,
    getFSheet: () => null,
    lookupRef: () => { lookups++; return text; },
  });
  const shown = [];
  tip.show = (row, col, value) => {
    shown.push(value);
    tip.bubble.textContent = value;
    tip.bubble.style.display = "block";
  };

  tip.onHover({ location: { row: 1, col: 0 } });
  assert.equal(tip.curKey, "1:0");
  assert.equal(lookups, 1);
  assert.equal(timers.pending.size, 1);
  timers.runAll();
  assert.deepEqual(shown, ["first tooltip"]);

  // Same visible cell is memoized: no new lookup.
  tip.onHover({ location: { row: 1, col: 0 } });
  assert.equal(lookups, 1);

  text = "second tooltip";
  tip.invalidate();
  assert.equal(tip.curKey, null);
  assert.equal(tip.showTimer, 0);
  assert.equal(tip.bubble.style.display, "none");

  tip.onHover({ location: { row: 1, col: 0 } });
  assert.equal(lookups, 2, "invalidate must let the same cell be looked up again");
  timers.runAll();
  assert.deepEqual(shown, ["first tooltip", "second tooltip"]);
});

test("CellTooltip.invalidate cancels a pending show timer", () => {
  const { CellTooltip, timers } = loadCellTooltipModule();
  const shown = [];
  const tip = new CellTooltip(makeFakeElement(), {
    getUniver: () => null,
    getUnitId: () => null,
    getFSheet: () => null,
    lookupRef: () => "pending text",
  });
  tip.show = (row, col, value) => shown.push(value);

  tip.onHover({ location: { row: 2, col: 1 } });
  const id = tip.showTimer;
  assert.ok(id);
  assert.equal(timers.pending.size, 1);

  tip.invalidate();
  assert.equal(tip.showTimer, 0);
  assert.equal(tip.curKey, null);
  assert.deepEqual(timers.cleared, [id]);
  assert.equal(timers.pending.size, 0);

  timers.runAll();
  assert.deepEqual(shown, []);
});

// ---------------------------------------------------------------------------
// UniverStepsView hover lookup
// ---------------------------------------------------------------------------

function loadStepsModule() {
  const { filename, output } = transpileTs("frontend/src/steps_adapter.ts");
  const exports_ = {};
  const moduleObj = { exports: exports_ };
  const sandbox = {
    exports: exports_,
    module: moduleObj,
    console,
    Promise,
    setTimeout,
    clearTimeout,
    require: (id) => {
      if (id === "./adapter") return { toCellData: (v) => v, cellReadToText: (v) => v };
      if (id === "./cell_tooltip") {
        return { CellTooltip: class { constructor() {} init() {} dispose() {} } };
      }
      if (id === "./const_resolver") return constResolverModule;
      return {};
    },
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(output, sandbox, { filename });
  return moduleObj.exports;
}

const stepsModule = loadStepsModule();

const LIB_ROWS = [
  { lib_func: "SetSignal", lib_name: "セット信号", lib_arg: "name, value", lib_note: "信号を設定" },
];

function makeStepSheet(name, data) {
  return {
    getSheetName: () => name,
    getRange(row, col) {
      const value = (data[row] || [])[col];
      return { getValue: () => value };
    },
  };
}

function makeStepsView(data, opts = {}) {
  const sheetName = opts.sheetName || "手順";
  const view = new stepsModule.UniverStepsView({}, {});
  view.ni = opts.ni != null ? opts.ni : 1;
  view.ne = opts.ne != null ? opts.ne : 1;
  view.fWorkbook = { getActiveSheet: () => makeStepSheet(sheetName, data) };
  if (opts.commentRows) view.commentRows = opts.commentRows;
  if (opts.refData !== null) {
    view.setRefData(opts.refData || { const: makeRows(), lib: LIB_ROWS });
  }
  return view;
}

test("UniverStepsView hover lookup: subroutine Lib tooltip still works", () => {
  const data = [];
  data[1] = [];
  data[1][3] = "SetSignal(name, value)";
  const view = makeStepsView(data);

  const out = view._lookupRef(1, 3);
  assert.ok(out && out.includes("SetSignal"));
  assert.ok(out.includes("名称: セット信号"));
  assert.ok(out.includes("引数: name, value"));
  assert.ok(out.includes("信号を設定"));
});

test("UniverStepsView hover lookup: args resolve comma-separated and rich-text multi-line args", () => {
  const data = [];
  data[1] = [];
  data[1][4] = "BASE, LIMIT + 1";
  data[2] = [];
  data[2][4] = { toPlainText: () => "BASE,\nLIMIT" };
  const view = makeStepsView(data);
  const resolver = view._constResolver;
  const originalFormat = resolver.formatTooltip;
  const seenOpts = [];
  resolver.formatTooltip = function (raw, opts) {
    seenOpts.push(opts);
    return originalFormat.call(this, raw, opts);
  };

  const comma = view._lookupRef(1, 4);
  assert.ok(comma.includes("真实值: 16, 29"), comma);
  const rich = view._lookupRef(2, 4);
  assert.ok(rich.includes("真实值: 16, 28"), rich);
  assert.equal(seenOpts.length, 2);
  assert.ok(seenOpts.every((opts) => opts && opts.asArgs === true));
});

test("UniverStepsView hover lookup: input and expected signal columns resolve const expressions", () => {
  const data = [];
  data[1] = [];
  data[1][5] = "定数ゼロ(U1G_DAT_ZERO)";
  data[2] = [];
  data[2][5] = "右侧座席域X-150mm((SILS_CABIN_X_MAX - 600)*10)";
  data[3] = [];
  data[3][6] = "カウント開始[U1G_DATA_ZERO,U2G_DAT_MAX)";
  data[4] = [];
  data[4][6] = "≧ 上限(LIMIT)";
  data[5] = [];
  data[5][5] = "10";
  const view = makeStepsView(data);

  assert.ok(view._lookupRef(1, 5).includes("真实值: 0"));
  assert.ok(view._lookupRef(2, 5).includes("真实值: 2000"));
  assert.ok(view._lookupRef(3, 6).includes("真实值: [0, 65535)"));
  assert.ok(view._lookupRef(4, 6).includes("真实值: >= 28"));
  assert.equal(view._lookupRef(5, 5), null);
});

test("UniverStepsView hover lookup: null for non-signal columns, header row, comment rows and other sheets", () => {
  const data = [];
  data[1] = ["1", "BASE", "BASE", "SetSignal", "BASE", "BASE", "BASE", "BASE"];
  data[2] = ["2", "BASE", "BASE", "SetSignal", "BASE", "BASE", "BASE", "BASE"];
  const view = makeStepsView(data, { commentRows: [2] });

  assert.equal(view._lookupRef(1, 1), null, "purpose");
  assert.equal(view._lookupRef(1, 2), null, "operation");
  assert.equal(view._lookupRef(1, 7), null, "timing");
  assert.equal(view._lookupRef(0, 5), null, "header row");
  assert.equal(view._lookupRef(2, 5), null, "comment row");

  const inputSheetView = makeStepsView(data, { sheetName: "入力値" });
  assert.equal(inputSheetView._lookupRef(1, 5), null);
  const expectedSheetView = makeStepsView(data, { sheetName: "期待値" });
  assert.equal(expectedSheetView._lookupRef(1, 5), null);
});

test("UniverStepsView hover lookup: UT mode has no const resolver before setRefData (and after setRefData(null))", () => {
  const data = [];
  data[1] = [];
  data[1][5] = "1 + 2";
  const view = makeStepsView(data, { refData: null });

  assert.equal(view._lookupRef(1, 5), null);
  view.setRefData({ const: makeRows(), lib: [] });
  assert.ok(view._lookupRef(1, 5).includes("真实值: 3"));
  view.setRefData(null);
  assert.equal(view._lookupRef(1, 5), null);
});

test("UniverStepsView setRefData invalidates cellTooltip and reflects updated constants", () => {
  const data = [];
  data[1] = [];
  data[1][5] = "BASE";
  const view = makeStepsView(data, { refData: null });
  let invalidations = 0;
  view.cellTooltip = { invalidate: () => { invalidations++; } };

  view.setRefData({ const: makeRows(), lib: [] });
  assert.equal(invalidations, 1);
  assert.ok(view._lookupRef(1, 5).includes("真实值: 16"));

  const updated = makeRows().map((row) =>
    row.const_name === "BASE" ? { ...row, const_value: "32" } : row);
  view.setRefData({ const: updated, lib: [] });
  assert.equal(invalidations, 2);
  assert.ok(view._lookupRef(1, 5).includes("真实值: 32"));
});

test("UniverStepsView setDoc invalidates cellTooltip", () => {
  const view = new stepsModule.UniverStepsView({}, {});
  let invalidations = 0;
  view.cellTooltip = { invalidate: () => { invalidations++; } };
  view._setEditable = () => {};
  view._setDoc = () => {};
  view._bindStructureGuard = () => {};

  view.setDoc({ input_signals: [], expected_signals: [], steps: [] });
  assert.equal(invalidations, 1);
  assert.equal(view.projecting, false);
});

// ---------------------------------------------------------------------------
// UniverGridAdapter hover lookup
// ---------------------------------------------------------------------------

function loadAdapterModule() {
  const { filename, output } = transpileTs("frontend/src/adapter.ts");
  const exports_ = {};
  const moduleObj = { exports: exports_ };
  const sandbox = {
    exports: exports_,
    module: moduleObj,
    console,
    Promise,
    setTimeout,
    clearTimeout,
    window: { setTimeout, clearTimeout, LMToast: null },
    require: (id) => {
      if (id === "react") return { createElement: () => ({}) };
      if (id === "@univerjs/core") return { covertCellValue: (v) => v };
      if (id === "@univerjs/sheets") return { SetRangeValuesMutation: { id: "SetRangeValuesMutation" } };
      if (id === "./collab_overlay") {
        return { CollabOverlay: class { setSelections() {} refresh() {} dispose() {} } };
      }
      if (id === "./cell_tooltip") {
        return { CellTooltip: class { constructor() {} init() {} dispose() {} invalidate() {} } };
      }
      if (id === "./const_resolver") return constResolverModule;
      return {};
    },
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(output, sandbox, { filename });
  return moduleObj.exports;
}

const adapterModule = loadAdapterModule();
const Adapter = adapterModule.UniverGridAdapter;

const CONST_FIELDS = [
  { field_key: "const_name", display_name: "名称", data_type: "text" },
  { field_key: "const_value", display_name: "値", data_type: "text" },
  { field_key: "const_jname", display_name: "和名", data_type: "text" },
  { field_key: "const_note", display_name: "備考", data_type: "text" },
];

function makeAdapterStub() {
  const adapter = new Adapter({}, { host: {} });
  adapter.cellTooltip = { invalidations: 0, invalidate() { this.invalidations++; } };
  return adapter;
}

function makeConstCtx(items) {
  return {
    key: "const",
    name: "定数",
    fSheet: {},
    fields: CONST_FIELDS,
    items,
    selected: new Set(),
  };
}

test("UniverGridAdapter _displayValue keeps raw authored text (never the resolved number)", () => {
  const adapter = makeAdapterStub();
  // The reverted pre-screenshot approach consulted opts.displayValue; it must be ignored.
  adapter.opts = { host: {}, displayValue: () => "SHOULD NOT BE USED" };
  const field = CONST_FIELDS[1]; // const_value

  assert.equal(adapter._displayValue("BASE + 2", field), "BASE + 2");
  assert.equal(adapter._displayValue("0x10", field), "0x10");
});

test("UniverGridAdapter hover lookup: const sheet const_value and const_name resolution", () => {
  const items = [
    { id: 1, version: 1, const_name: "BASE", const_value: "BASE + 2" },
    { id: 2, version: 1, const_name: "X", const_value: "0x10" },
    { id: 3, version: 1, const_name: "Y", const_value: "1 + 2" },
    { id: 4, version: 1, const_name: "Z", const_value: "10" },
    { id: 5, version: 1, const_name: "LIMIT", const_value: "0" },
  ];
  const adapter = makeAdapterStub();
  adapter.constResolver = createConstResolver(makeRows());
  adapter.active = makeConstCtx(items);

  assert.ok(adapter._lookupConstTooltip(1, 1).includes("真实值: 18")); // BASE + 2
  assert.ok(adapter._lookupConstTooltip(2, 1).includes("真实值: 16")); // 0x10
  assert.ok(adapter._lookupConstTooltip(3, 1).includes("真实值: 3")); // 1 + 2
  assert.equal(adapter._lookupConstTooltip(4, 1), null); // plain 10
  assert.ok(adapter._lookupConstTooltip(1, 0).includes("真实值: 16")); // const_name BASE
  assert.ok(adapter._lookupConstTooltip(5, 0).includes("真实值: 28")); // const_name LIMIT
  assert.equal(adapter._lookupConstTooltip(2, 0), null); // const_name X
});

test("UniverGridAdapter hover lookup: test sheet requires a real constant; ignores dates, hyphen ids, math and steps", () => {
  const fields = [
    { field_key: "title", display_name: "Title", data_type: "text" },
    { field_key: "value", display_name: "Value", data_type: "text" },
    { field_key: "steps", display_name: "Steps", data_type: "steps" },
  ];
  const items = [
    { id: 1, version: 1, title: "BASE + 2", value: "2026-12-23", steps: "BASE" },
    { id: 2, version: 1, title: "10-20", value: "1 + 2", steps: "BASE" },
    { id: 3, version: 1, title: "BASE", value: "BASE", steps: "BASE" },
  ];
  const adapter = makeAdapterStub();
  adapter.constResolver = createConstResolver(makeRows());
  adapter.active = { key: "test", name: "テスト", fSheet: {}, fields, items, selected: new Set() };

  assert.ok(adapter._lookupConstTooltip(1, 0).includes("真实值: 18")); // BASE + 2
  assert.equal(adapter._lookupConstTooltip(1, 1), null); // 2026-12-23
  assert.equal(adapter._lookupConstTooltip(2, 0), null); // 10-20
  assert.equal(adapter._lookupConstTooltip(2, 1), null); // 1 + 2
  assert.equal(adapter._lookupConstTooltip(1, 2), null); // steps field
  assert.equal(adapter._lookupConstTooltip(2, 2), null); // steps field
  assert.ok(adapter._lookupConstTooltip(3, 0).includes("真实值: 16")); // BASE
  assert.equal(adapter._lookupConstTooltip(0, 0), null); // header row
});

test("UniverGridAdapter setConstRows refreshes constResolver and invalidates cellTooltip", () => {
  const adapter = makeAdapterStub();
  assert.equal(adapter.constResolver, null);

  adapter.setConstRows(makeRows());
  assert.equal(adapter.cellTooltip.invalidations, 1);
  assert.equal(adapter.constResolver.resolveConstantValue("LIMIT"), 28);
});

test("UniverGridAdapter setSheetData('const') refreshes constResolver and invalidates cellTooltip", () => {
  const adapter = makeAdapterStub();
  const ctx = makeConstCtx([]);
  ctx.fSheet = {};
  adapter.ctxs = [ctx];
  adapter.active = ctx;
  adapter._endStructural = () => {};
  adapter._renderRows = () => {};
  adapter._applyFreeze = () => {};
  adapter._emitSelection = () => {};

  adapter.setSheetData("const", [
    { id: 1, version: 1, const_name: "BASE", const_value: "0x20" },
  ]);
  assert.equal(adapter.cellTooltip.invalidations, 1);
  assert.equal(adapter.constResolver.resolveConstantValue("BASE"), 32);
});

test("UniverGridAdapter patchSheetData('const') refreshes constResolver and invalidates cellTooltip", () => {
  const adapter = makeAdapterStub();
  const ctx = makeConstCtx([{ id: 1, version: 1, const_name: "BASE", const_value: "0x10" }]);
  ctx.fSheet = {};
  adapter.ctxs = [ctx];
  adapter.active = ctx;
  adapter._endStructural = () => {};
  adapter._renderRows = () => {};
  adapter._applyFreeze = () => {};
  adapter._emitSelection = () => {};
  adapter._writeCells = () => true;

  adapter.setSheetData("const", ctx.items);
  ctx.visSig = CONST_FIELDS.map((f) => f.field_key).join("\u0001");
  adapter.cellTooltip.invalidations = 0;

  adapter.patchSheetData("const", [{ id: 1, version: 1, const_name: "BASE", const_value: "0x20" }]);
  assert.equal(adapter.cellTooltip.invalidations, 1);
  assert.equal(adapter.constResolver.resolveConstantValue("BASE"), 32);
});

test("UniverGridAdapter _flushSync refreshes constResolver for a saved const edit", async () => {
  const adapter = makeAdapterStub();
  const ctx = makeConstCtx([{
    id: 1, version: 1, const_name: "A", const_value: "1", const_jname: "", const_note: "",
  }]);
  ctx.fSheet = {
    getRange() {
      return {
        getValueAndRichTextValues: () => [["A", "2", "", ""]],
        getValues: () => [["A", "2", "", ""]],
        setValue: () => {},
      };
    },
  };
  adapter.ctxs = [ctx];
  adapter.active = ctx;
  const saves = [];
  adapter.opts.onSave = async (ref, changes) => {
    saves.push({ ref, changes });
    return { ...ctx.items[0], ...changes, version: ref.version + 1 };
  };
  adapter._reportSync = () => {};

  await adapter._flushSync();
  assert.equal(saves.length, 1);
  assert.equal(saves[0].ref.id, 1);
  assert.equal(saves[0].changes.const_value, "2");
  assert.equal(Object.keys(saves[0].changes).length, 1);
  assert.equal(ctx.items[0].const_value, "2");
  assert.equal(adapter.cellTooltip.invalidations, 1);
  assert.equal(adapter.constResolver.resolveConstantValue("A"), 2);
});

test("UniverGridAdapter setActiveSheetKey invalidates cellTooltip when switching sheets", () => {
  const adapter = makeAdapterStub();
  const a = { key: "test", name: "テスト", fields: [], items: [], selected: new Set() };
  const b = { key: "const", name: "定数", fields: [], items: [], selected: new Set() };
  adapter.ctxs = [a, b];
  adapter.active = a;
  adapter._activateFSheet = () => {};
  adapter._applyFreeze = () => {};
  adapter._emitSelection = () => {};

  adapter.setActiveSheetKey("const");
  assert.equal(adapter.cellTooltip.invalidations, 1);
  assert.equal(adapter.active, b);

  adapter.setActiveSheetKey("const"); // already active -> no switch, no invalidation
  assert.equal(adapter.cellTooltip.invalidations, 1);
});
