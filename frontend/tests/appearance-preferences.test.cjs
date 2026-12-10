const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(
  path.resolve(__dirname, "../../app/static/js/lanmatrix/appearance.js"), "utf8");

function eventTarget(extra = {}) {
  const listeners = {};
  return Object.assign({
    addEventListener(kind, handler) { (listeners[kind] ||= []).push(handler); },
    fire(kind, event = {}) { for (const handler of listeners[kind] || []) handler(event); },
  }, extra);
}
function boot({ stored = {}, dark = false, denied = false, signedIn = true } = {}) {
  const values = new Map(Object.entries(stored));
  const storage = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  const inputs = [["mode", "system"], ["mode", "light"], ["mode", "dark"],
    ["color", "default"], ["color", "gofun"], ["color", "sakura"]]
    .map(([group, value]) => ({ name: "lm-appearance-" + group, value, checked: false }));
  const panel = eventTarget({ querySelectorAll: () => inputs });
  const root = { dataset: {} }, meta = { content: "light dark" };
  const media = eventTarget({ matches: dark });
  const document = eventTarget({
    currentScript: { dataset: { colors: "default gofun sakura" } },
    documentElement: root, querySelector: () => meta,
    getElementById: id => signedIn && id === "lm-appearance" ? panel : null,
  });
  const window = eventTarget({ matchMedia: () => media });
  Object.defineProperty(window, "localStorage", { get() {
    if (denied) throw new Error("SecurityError");
    return storage;
  } });
  vm.runInNewContext(source, { window, document });
  return {
    root: root.dataset, meta, inputs, values, window, media, storage,
    ready: () => document.fire("DOMContentLoaded"),
    choose(group, value) { panel.fire("change", { target: { name: "lm-appearance-" + group, value } }); },
    current(group) { return inputs.filter(i => i.name === "lm-appearance-" + group && i.checked).map(i => i.value); },
  };
}

test("legacy explicit mode and saved color apply before DOM ready, including on signed-out pages", () => {
  const app = boot({ stored: { "lm-theme": "dark", "lm-color-theme": "sakura" }, signedIn: false });
  assert.deepEqual(app.root, { theme: "dark", colorTheme: "sakura" });
  assert.equal(app.meta.content, "dark");
  app.ready();
  app.media.fire("change");
  assert.equal(app.root.theme, "dark");
});

test("independent preferences, system changes, explicit mode lock and return to defaults", () => {
  const a = boot({ dark: true });
  a.ready();
  assert.deepEqual(a.current("mode"), ["system"]);
  assert.deepEqual(a.current("color"), ["default"]);
  a.choose("color", "gofun");
  assert.equal(a.values.get("lm-color-theme"), "gofun");
  a.media.matches = false;
  a.media.fire("change");
  assert.equal(a.root.theme, "light");
  assert.equal(a.root.colorTheme, "gofun");
  a.choose("mode", "dark");
  a.media.fire("change");
  assert.deepEqual(a.current("mode"), ["dark"]);
  assert.equal(a.meta.content, "dark");
  a.choose("mode", "system");
  assert.equal(a.root.theme, "light");
  assert.deepEqual(a.current("color"), ["gofun"]);
  a.choose("color", "default");
  assert.equal(a.values.size, 0);
});

test("unknown values or unavailable browser storage never inject attributes or block the picker", () => {
  const a = boot({ dark: true, stored: { "lm-theme": "x", "lm-color-theme": "#fff" } });
  a.ready();
  a.choose("color", "not-in-the-catalog");
  a.choose("mode", "illegal");
  assert.deepEqual(a.root, { theme: "dark", colorTheme: "default" });
  const b = boot({ dark: true, denied: true });
  b.ready();
  b.choose("color", "sakura"); b.choose("mode", "light");
  assert.deepEqual(b.root, { theme: "light", colorTheme: "sakura" });
});

test("other tabs, clearing all preferences, and irrelevant session storage", () => {
  const a = boot({ dark: false });
  a.ready();
  a.values.set("lm-theme", "dark");
  a.window.fire("storage", { key: "lm-theme", storageArea: {} });
  assert.equal(a.root.theme, "light");
  a.window.fire("storage", { key: "lm-theme", storageArea: a.storage });
  assert.equal(a.root.theme, "dark");
  a.values.set("lm-color-theme", "sakura");
  a.window.fire("storage", { key: "lm-color-theme", storageArea: a.storage });
  assert.deepEqual(a.current("color"), ["sakura"]);
  a.values.clear();
  a.window.fire("storage", { key: null, storageArea: a.storage });
  assert.deepEqual(a.root, { theme: "light", colorTheme: "default" });
  assert.deepEqual(a.current("mode"), ["system"]);
});
