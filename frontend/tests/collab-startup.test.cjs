const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const editorSource = fs.readFileSync(path.resolve(__dirname,
  "../../app/static/js/lanmatrix/editor.js"), "utf8");

for (const mode of ["missing-bundle", "rejected", "exception"]) {
  test(`collaboration startup ${mode} exposes ordinary editing mode`, async () => {
    const start = editorSource.indexOf("  async function tryStartCollab()");
    const end = editorSource.indexOf("\n  // NOTE:", start);
    let status = "";
    const window = mode === "missing-bundle" ? {} : {
      LMCollab: {},
      LMCollabController: {
        create() {
          if (mode === "exception") throw new Error("unavailable");
          return { async start() { return false; } };
        },
      },
    };
    const context = vm.createContext({
      collabAvailable: true, window, pid: 1, LMApi: {}, SHEET_KEYS: [], ROW_ARRAY_PREFIX: "rows",
      setCollabStatus(value) { status = value; },
    });
    vm.runInContext(editorSource.slice(start, end), context);
    await context.tryStartCollab();
    assert.match(status, /普通编辑/);
  });
}

test("sheet loading overlaps fields with collaboration startup and ignores late tabs", async () => {
  const start = editorSource.indexOf("  async function applySheetContext(sheet)");
  const end = editorSource.indexOf("\n  // ----", start);
  const calls = [];
  const paints = [];
  let finishCollab;
  let finishTest;
  const context = vm.createContext({
    pid: 1,
    currentSheet: "test",
    sheetFields: {},
    sheetItems: {},
    sheetLoad: null,
    collabReady: new Promise((resolve) => { finishCollab = resolve; }),
    _tornDown: false,
    LMApi: {
      async listFields(_pid, { sheet }) {
        calls.push(`fields:${sheet}`);
        return { fields: [sheet] };
      },
    },
    async fetchAllItems(sheet) {
      calls.push(`items:${sheet}`);
      if (sheet === "test") return new Promise((resolve) => { finishTest = resolve; });
      return [{ id: 2, version: 1 }];
    },
    dataSignature: (items) => items[0].id,
    syncFallbackTabs() {},
    syncRunButton() {},
    renderView() { paints.push(context.currentSheet); },
  });
  vm.runInContext(editorSource.slice(start, end), context);

  const initial = context.applySheetContext("test");
  assert.deepEqual(calls, ["fields:test"]);
  finishCollab();
  await Promise.resolve();
  assert.deepEqual(calls, ["fields:test", "items:test"]);

  await context.applySheetContext("const");
  assert.deepEqual(calls, ["fields:test", "items:test", "fields:const", "items:const"]);
  finishTest([{ id: 1, version: 1 }]);
  await initial;
  assert.deepEqual(paints, ["const"]);
  assert.equal(context.lastSig, 2);
});
