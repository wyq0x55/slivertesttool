const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../..");
const read = (rel) => fs.readFileSync(path.join(root, rel), "utf8");

test("sources.html keeps accessible table, live regions and CLI helper contracts", () => {
  const html = read("app/templates/lanmatrix/sources.html");
  assert.match(html, /<caption class="lm-sr-only">源码与测试环境版本列表<\/caption>/);
  assert.doesNotMatch(html, /<table\b[^>]*aria-label=/);
  assert.match(html, /<div class="table-scroll" tabindex="0" role="region" aria-labelledby="lm-src-history-title">/);
  for (const id of ["lm-src-error", "lm-src-upload-err", "lm-src-edit-err"]) {
    assert.match(html, new RegExp(`id="${id}"[^>]*role="alert"`), `${id} must declare role="alert"`);
  }
  assert.match(html, /id="lm-src-status"[^>]*role="status"/);
  assert.match(html, /silver-cli source pull/);

  const tabsHtml = read("app/templates/lanmatrix/_settings_tabs.html");
  assert.match(tabsHtml, /\("sources",\s*"源码与环境",\s*"\/lanmatrix\/projects\/%d\/sources"/);

  const css = read("app/static/css/lanmatrix-sources.css");
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/, "stylesheet must use design-system tokens only");
});

test("project_sources.js renders cards, filters versions, switches upload mode and browses files", async () => {
  const listeners = new Map();
  const nodes = new Map();
  function makeNode(id, extra = {}) {
    const attrs = new Map();
    const ev = new Map();
    const node = Object.assign({
      id,
      hidden: false,
      disabled: false,
      checked: false,
      value: "",
      textContent: "",
      innerHTML: "",
      href: "",
      dataset: {
        projectId: "9",
        canUpload: "1",
        canDelete: "1",
        editable: "1",
      },
      className: "",
      open: false,
      files: [],
      getAttribute: (name) => attrs.get(name) ?? null,
      setAttribute: (name, val) => attrs.set(name, String(val)),
      addEventListener(type, fn) {
        if (!ev.has(type)) ev.set(type, []);
        ev.get(type).push(fn);
      },
      dispatch(type, props = {}) {
        return Promise.all((ev.get(type) || []).map((fn) => fn({
          target: node,
          preventDefault() {},
          stopPropagation() {},
          button: 0,
          pointerId: 1,
          ...props,
        })));
      },
      querySelectorAll: () => [],
      scrollIntoView() {},
      focus() {},
      reset() {},
      showModal() { node.open = true; },
      close() { node.open = false; },
    }, extra);
    nodes.set(id, node);
    return node;
  }

  for (const id of [
    "lm-src-upload-toggle", "lm-src-upload-panel", "lm-src-upload-form", "lm-src-upload-cancel",
    "lm-src-kind", "lm-src-name", "lm-src-version", "lm-src-note", "lm-src-activate",
    "lm-src-mode-zip", "lm-src-mode-folder", "lm-src-archive-wrap", "lm-src-folder-wrap",
    "lm-src-archive", "lm-src-folder", "lm-src-folder-info", "lm-src-submit",
    "lm-src-progress-wrap", "lm-src-progress", "lm-src-progress-text", "lm-src-upload-err",
    "lm-src-cards", "lm-src-rows", "lm-src-status", "lm-src-error", "lm-toast",
    "lm-src-browser", "lm-src-browse-label", "lm-src-browse-dl", "lm-src-browse-close",
    "lm-src-search-q", "lm-src-search-mode", "lm-src-search-glob", "lm-src-search-btn",
    "lm-src-search-hits", "lm-src-tree-crumb", "lm-src-tree-up", "lm-src-tree-list",
    "lm-src-file-meta", "lm-src-file-code", "lm-src-line-prev", "lm-src-line-next",
    "lm-src-cli-cmd", "lm-src-cli-copy",
    "lm-src-edit-modal", "lm-src-edit-name", "lm-src-edit-ver", "lm-src-edit-note",
    "lm-src-edit-err", "lm-src-edit-save",
  ]) {
    makeNode(id);
  }
  nodes.get("lm-src-mode-zip").checked = true;
  nodes.get("lm-src-activate").checked = true;
  nodes.get("lm-src-upload-panel").hidden = true;
  nodes.get("lm-src-folder-wrap").hidden = true;

  const pillAll = makeNode("pill-all", { dataset: { kind: "" } });
  const pillEnv = makeNode("pill-env", { dataset: { kind: "test_env" } });

  const rootEl = nodes.get("lm-src-cards");
  const document = {
    querySelector: (sel) => (sel === ".lm-sources" ? rootEl : null),
    querySelectorAll: (sel) => (sel === ".lm-src-pill-btn" ? [pillAll, pillEnv] : []),
    getElementById: (id) => nodes.get(id) || makeNode(id),
  };

  const apiCalls = [];
  const sampleSources = [
    {
      id: 1, project_id: 9, kind: "product_src", revision: 1, name: "ecu",
      version: "v1", note: "baseline", file_count: 10, total_bytes: 2048,
      editable: false, is_active: true, archive_sha256: "abcdef1234567890",
      manifest: { highlights: { c_files: 6, header_files: 4 } },
      created_by_name: "admin", created_at: "2026-12-16T00:00:00Z",
    },
    {
      id: 2, project_id: 9, kind: "test_env", revision: 1, name: "env",
      version: "v1", note: "", file_count: 3, total_bytes: 512,
      editable: true, is_active: true, archive_sha256: "123456abcdef7890",
      manifest: { highlights: { sbs_files: ["model.sbs"], build_scripts: ["build.bat"] } },
      created_by_name: "editor", created_at: "2026-12-16T00:00:00Z",
    },
  ];

  const window = {
    document,
    FormData: class {
      constructor() { this.fields = []; }
      append(k, v) { this.fields.push([k, v]); }
    },
    setTimeout,
    clearTimeout,
    navigator: {},
    LMApi: {
      listProjectSources: async () => ({
        sources: sampleSources,
        active_by_kind: { product_src: sampleSources[0], test_env: sampleSources[1] },
        can_upload: true,
        can_delete: false,
        project_editable: true,
      }),
      projectSourceDownloadUrl: (pid, sid) => `/api/v1/projects/${pid}/sources/${sid}/download`,
      browseProjectSourceTree: async (_pid, _sid, rel) => {
        apiCalls.push(["tree", rel]);
        return { path: rel, parent: null, entries: [{ name: "main.c", path: "main.c", type: "file", size_bytes: 20 }] };
      },
      readProjectSourceFile: async (_pid, _sid, query) => {
        apiCalls.push(["file", query]);
        return { path: query.path, binary: false, encoding: "utf-8", total_lines: 1, start_line: 1, end_line: 1, content: "int x = 1;" };
      },
      searchProjectSource: async (_pid, _sid, query) => {
        apiCalls.push(["search", query]);
        return { matches: [{ path: "main.c", line: 1, text: "int x = 1;" }] };
      },
    },
  };
  Object.assign(window, { window });

  const script = read("app/static/js/lanmatrix/project_sources.js");
  vm.runInNewContext(script, window, { filename: "project_sources.js" });
  await new Promise((resolve) => setImmediate(resolve));

  assert.match(nodes.get("lm-src-cards").innerHTML, /产品源代码/);
  assert.match(nodes.get("lm-src-cards").innerHTML, /6 C\/C\+\+ · 4 头文件/);
  assert.match(nodes.get("lm-src-rows").innerHTML, /ecu/);
  assert.match(nodes.get("lm-src-rows").innerHTML, /env/);
  assert.doesNotMatch(nodes.get("lm-src-rows").innerHTML, /lm-src-row-delete/, "editor without delete cap gets no delete button");
  assert.equal(nodes.get("lm-src-status").textContent, "共 2 个版本");

  // Switching category pill filters rows.
  await pillEnv.dispatch("click");
  assert.equal(pillEnv.getAttribute("aria-pressed"), "true");
  assert.doesNotMatch(nodes.get("lm-src-rows").innerHTML, /ecu/);
  assert.match(nodes.get("lm-src-rows").innerHTML, /env/);

  // Switching upload mode toggles archive vs folder inputs.
  nodes.get("lm-src-mode-folder").checked = true;
  await nodes.get("lm-src-mode-folder").dispatch("change");
  assert.equal(nodes.get("lm-src-archive-wrap").hidden, true);
  assert.equal(nodes.get("lm-src-folder-wrap").hidden, false);

  // Triggering folder selection ignores .git internals in the staged count.
  nodes.get("lm-src-folder").files = [
    { name: "config", webkitRelativePath: "Env/.git/config", size: 100 },
    { name: "hook.c", webkitRelativePath: "Env/overwrite/hook.c", size: 256 },
  ];
  await nodes.get("lm-src-folder").dispatch("change");
  assert.match(nodes.get("lm-src-folder-info").textContent, /已选 1 个文件/);
  assert.match(nodes.get("lm-src-folder-info").textContent, /已自动忽略 1 个 \.git 文件/);
});
