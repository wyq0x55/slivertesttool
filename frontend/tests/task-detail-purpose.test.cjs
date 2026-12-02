// The Silver task detail must show the matrix row's 目的 (purpose), otherwise a
// run identifies only its test id and the reader cannot tell what it verifies.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../..");
const scripts = path.join(root, "app/static/js/lanmatrix");
const template = fs.readFileSync(
  path.join(root, "app/templates/lanmatrix/project_tasks.html"), "utf8");
const designCss = fs.readFileSync(
  path.join(root, "app/static/css/design-system.css"), "utf8");

function makeNode(id) {
  return {
    id,
    value: "",
    checked: false,
    hidden: true,
    innerHTML: "",
    textContent: "",
    href: "",
    style: {},
    dataset: {},
    attributes: {},
    listeners: {},
    classList: {
      toggle() {},
      add() {},
      remove() {},
      contains() { return false; },
    },
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(event, handler) { this.listeners[event] = handler; },
    replaceChildren() { this.innerHTML = ""; },
    appendChild() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
}

function harness(task) {
  const ids = new Set(Array.from(template.matchAll(/\bid="([^"]+)"/g), (m) => m[1]));
  ids.add("lm-toast");
  const nodes = new Map(Array.from(ids, (id) => [id, makeNode(id)]));
  const context = vm.createContext({
    URLSearchParams,
    location: { search: "" },
    CustomEvent: class {
      constructor(type, options) { this.type = type; this.detail = options.detail; }
    },
    document: {
      hidden: false,
      getElementById: (id) => nodes.get(id) || null,
      querySelector: (selector) => (
        selector === ".lm-tasks"
          ? { dataset: { project: "9" }, hidden: false }
          : null
      ),
      querySelectorAll: () => [],
      addEventListener() {},
      dispatchEvent() { return true; },
      createElement: () => makeNode(""),
      createDocumentFragment: () => ({ appendChild() {} }),
    },
    addEventListener() {},
    setTimeout() {},
    clearTimeout() {},
    setInterval() { return 1; },
    clearInterval() {},
    scrollTo() {},
    LMUrl: {
      all: () => ({ task: "T1" }),
      get: (key) => (key === "task" ? "T1" : ""),
      onPop() {},
      replace() {},
      set() {},
    },
    LM: { urls: { login: "/login" }, urls2: {} },
    LMApi: {
      async listProjectTasks() {
        return { tasks: [task], total: 1, models: [] };
      },
      async projectTaskDetail() {
        return { task };
      },
      projectTaskDownloadUrl: () => "/download",
      projectQualificationReportUrl: () => "/report",
      async projectTaskJdgrslt() {
        return { available: false, content: "", verdict: "PASS" };
      },
    },
  });
  context.window = context;
  for (const file of ["pill.js", "task_actions.js", "task_row.js", "project_tasks.js"]) {
    vm.runInContext(fs.readFileSync(path.join(scripts, file), "utf8"), context,
      { filename: file });
  }
  return nodes;
}

const settle = async (rounds = 16) => {
  for (let i = 0; i < rounds; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
};

test("task detail renders the matrix purpose and preserves line breaks", async () => {
  const purpose = "verify over-speed cutoff\nat the configured limit";
  const nodes = harness({
    task_id: "T1", test_id: "QTS-001", status: "passed", result: "PASS",
    progress: 100, purpose,
  });
  await settle();
  assert.equal(nodes.get("lm-d-purpose").textContent, purpose);
  assert.equal(nodes.get("lm-task-detail").hidden, false);
});

test("the purpose cell wraps multiline text instead of right-aligning it", () => {
  assert.match(template,
    /<section class="panel task-purpose"[^>]*>[\s\S]*?<p id="lm-d-purpose" class="task-purpose-text">/);
  assert.match(designCss,
    /\.task-purpose-text\{[^}]*white-space:pre-wrap;[^}]*overflow-wrap:break-word;[^}]*text-wrap:pretty;/);
  assert.doesNotMatch(designCss, /\.task-purpose-text\{[^}]*max-width:/);
});
