const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const template = fs.readFileSync(
  path.join(__dirname, "../../app/templates/lanmatrix/projects.html"), "utf8",
);
const source = fs.readFileSync(
  path.join(__dirname, "../../app/static/js/lanmatrix/projects.js"), "utf8",
);
const settle = () => new Promise((resolve) => setImmediate(resolve));

function attribute(tag, name) {
  const match = tag.match(new RegExp(`(?:^|\\s)${name}="([^"]*)"`));
  return match ? match[1] : null;
}

function segmentedMarkup(id) {
  const start = template.indexOf(`<div class="segmented" id="${id}"`);
  assert.notEqual(start, -1, `${id} must exist`);
  const end = template.indexOf("</div>", start);
  return template.slice(start, end + "</div>".length);
}

function buttonMarkup(id) {
  return [...segmentedMarkup(id).matchAll(/<button\b[^>]*>[^<]*<\/button>/g)]
    .map((match) => match[0]);
}

function element(tagName, initialClasses = []) {
  const classes = new Set(initialClasses);
  return {
    tagName,
    className: initialClasses.join(" "),
    dataset: {},
    attributes: {},
    children: [],
    listeners: {},
    hidden: false,
    value: "",
    textContent: "",
    innerHTML: "",
    files: [],
    classList: {
      add(...names) { names.forEach((name) => classes.add(name)); },
      remove(...names) { names.forEach((name) => classes.delete(name)); },
      contains(name) { return classes.has(name); },
      toggle(name, force) {
        const selected = force === undefined ? !classes.has(name) : !!force;
        if (selected) classes.add(name); else classes.delete(name);
        return selected;
      },
    },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name)
        ? this.attributes[name] : null;
    },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
    addEventListener(type, handler) { this.listeners[type] = handler; },
    querySelectorAll() { return []; },
    closest(selector) {
      if (selector === "button[data-s]" && this.dataset.s !== undefined) return this;
      if (selector === "button[data-t]" && this.dataset.t !== undefined) return this;
      return null;
    },
    click() {},
    showModal() { this.open = true; },
    close() { this.open = false; },
  };
}

const projects = [
  { id: 1, code: "ALPHA", name: "Alpha", status: "active", project_type: "silver" },
  { id: 2, code: "UNIT", name: "Unit", status: "active", project_type: "unit_test" },
  { id: 3, code: "BOOKS", name: "Books", status: "draft", project_type: "silver_books" },
  { id: 4, code: "LEGACY", name: "Legacy", status: "frozen" },
  { id: 5, code: "BETA", name: "Beta", status: "draft", project_type: "unit_test" },
];

function templateButtons(id, attributeName) {
  return buttonMarkup(id).map((segment) => {
    const open = segment.match(/^<button\b[^>]*>/)[0];
    const classes = (attribute(open, "class") || "").split(/\s+/).filter(Boolean);
    const node = element("button", classes);
    const value = attribute(open, `data-${attributeName}`);
    node.dataset[attributeName] = value;
    node.setAttribute(`data-${attributeName}`, value);
    for (const name of ["type", "aria-pressed"]) {
      const attr = attribute(open, name);
      if (attr !== null) node.setAttribute(name, attr);
    }
    node.closest = (selector) => {
      if (selector === `button[data-${attributeName}]`) return node;
      return null;
    };
    return node;
  });
}

function harness() {
  const ids = new Set([...template.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]));
  ids.add("lm-toast");
  const nodes = new Map([...ids].map((id) => [id, element("div")]));
  const statusButtons = templateButtons("lm-proj-seg", "s");
  const typeButtons = templateButtons("lm-proj-type-seg", "t");
  nodes.get("lm-proj-seg").querySelectorAll = (selector) =>
    selector === "button" ? statusButtons : [];
  nodes.get("lm-proj-type-seg").querySelectorAll = (selector) =>
    selector === "button" ? typeButtons : [];

  const context = vm.createContext({
    window: { location: {} },
    document: {
      getElementById: (id) => nodes.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: (tagName) => element(tagName),
      createElementNS: (namespace, tagName) => element(tagName),
      createTextNode: (text) => ({ textContent: String(text), nodeType: 3 }),
      addEventListener() {},
    },
    setTimeout() {},
    clearTimeout() {},
    LMPill: {
      PROJECT_ZH: { draft: "草稿", active: "进行中", frozen: "冻结", archived: "归档" },
    },
    LM: { urls: { login: "/lanmatrix/login" } },
    LMUI: { confirm: async () => false },
    LMApi: {
      async listProjects() { return { projects }; },
      async deleteProject() {},
    },
  });

  vm.runInContext(source, context, { filename: "projects.js" });

  return {
    nodes,
    statusButtons,
    typeButtons,
    click(buttons, index) {
      nodes.get(buttons === typeButtons ? "lm-proj-type-seg" : "lm-proj-seg")
        .listeners.click({ target: buttons[index] });
    },
  };
}

function pressed(buttons) {
  return buttons.filter((button) => button.getAttribute("aria-pressed") === "true");
}

function active(buttons) {
  return buttons.filter((button) => button.classList.contains("on"));
}

test("project type filter has an accessible segmented control", () => {
  const group = segmentedMarkup("lm-proj-type-seg").match(/^<div\b[^>]*>/)[0];
  assert.equal(attribute(group, "role"), "group");
  assert.equal(attribute(group, "aria-label"), "按项目类型筛选");
  assert.deepEqual(
    buttonMarkup("lm-proj-type-seg").map((segment) => segment.match(/>([^<]*)<\/button>/)[1]),
    ["全部", "Silver", "单元测试", "Silver 多式样书"],
  );
  assert.deepEqual(
    buttonMarkup("lm-proj-type-seg").map((segment) => attribute(segment, "data-t")),
    ["all", "silver", "unit_test", "silver_books"],
  );
});

test("project type, status, and search filters combine and preserve selection state", async () => {
  const h = harness();
  await settle();

  assert.deepEqual(active(h.typeButtons).map((button) => button.dataset.t), ["all"]);
  assert.equal(h.nodes.get("lm-project-rows").children.length, projects.length);

  h.click(h.typeButtons, 2);
  assert.deepEqual(active(h.typeButtons).map((button) => button.dataset.t), ["unit_test"]);
  assert.deepEqual(pressed(h.typeButtons).map((button) => button.dataset.t), ["unit_test"]);
  assert.deepEqual(
    h.nodes.get("lm-project-rows").children.map((card) => card.dataset.id),
    ["2", "5"],
  );

  h.click(h.statusButtons, 2);
  assert.deepEqual(active(h.statusButtons).map((button) => button.dataset.s), ["draft"]);
  assert.deepEqual(
    h.nodes.get("lm-project-rows").children.map((card) => card.dataset.id),
    ["5"],
  );

  const search = h.nodes.get("lm-proj-search");
  search.value = "beta";
  search.listeners.input();
  assert.deepEqual(
    h.nodes.get("lm-project-rows").children.map((card) => card.dataset.id),
    ["5"],
  );

  h.click(h.typeButtons, 1);
  assert.deepEqual(active(h.typeButtons).map((button) => button.dataset.t), ["silver"]);
  assert.equal(h.nodes.get("lm-project-rows").children[0].dataset.id, undefined);
  assert.equal(h.nodes.get("lm-project-rows").children[0].children[1].textContent, "没有匹配的项目");

  search.value = "";
  search.listeners.input();
  h.click(h.statusButtons, 0);
  h.click(h.typeButtons, 0);
  assert.equal(h.nodes.get("lm-project-rows").children.length, projects.length);
  assert.deepEqual(active(h.statusButtons).map((button) => button.dataset.s), ["all"]);
  assert.deepEqual(active(h.typeButtons).map((button) => button.dataset.t), ["all"]);
});

test("missing project type is treated as Silver", async () => {
  const h = harness();
  await settle();
  h.click(h.typeButtons, 1);
  const cards = h.nodes.get("lm-project-rows").children;
  assert.deepEqual(cards.map((card) => card.dataset.id), ["1", "4"]);
  assert.equal(
    cards[1].children[0].children[0].children[0].children[1].textContent,
    "Silver",
  );
});
