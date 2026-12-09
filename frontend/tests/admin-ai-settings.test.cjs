const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const app = path.resolve(__dirname, "../../app");
const html = fs.readFileSync(path.join(app, "templates/lanmatrix/admin.html"), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));
const saved = { ai_api_base: "https://example.invalid/v1", ai_api_key: "***set***", ai_model: "old-model", ai_timeout: "60" };

function page(responses) {
  const nodes = new Map(), requests = [];
  for (const [, id] of html.matchAll(/\bid="(lm-ai-[^"]+)"/g)) {
    const el = Object.assign(new EventTarget(), { value: "", textContent: "", disabled: false, options: [], required: false,
      replaceChildren(...children) { this.options = children; },
      setAttribute() {}, setCustomValidity(message) { this.error = message; },
      checkValidity() { return !this.error && (!this.required || !!this.value); },
      reportValidity() {}, focus() { this.focused = true; }, closest() { return null; } });
    nodes.set(id, el);
  }
  const el = suffix => {
    assert.ok(nodes.has("lm-ai-" + suffix));
    return nodes.get("lm-ai-" + suffix);
  };
  el("base").required = true;
  el("config-fields").disabled = true;
  const window = {}, context = vm.createContext({
    document: { getElementById: id => nodes.get(id), addEventListener() {} }, window,
    Option: class { constructor(text, value) { this.text = text; this.value = value; } },
    URLSearchParams, FormData,
    fetch: async (url, opts) => {
      if (url.endsWith("/auth/me")) return { status: 200, text: async () => JSON.stringify(
        { success: true, data: { user: {}, csrf_token: "csrf-fixture" } }) };
      requests.push({ url, ...opts, body: opts.body && JSON.parse(opts.body) });
      assert.ok(responses.length, "unexpected network request: " + url);
      const data = await responses.shift();
      return { status: data.error ? data.status || 502 : 200, text: async () => JSON.stringify(
        data.error ? { success: false, error: data.error } : { success: true, data }) };
    },
  });
  for (const file of ["api.js", "admin_ai_settings.js"]) {
    vm.runInContext(fs.readFileSync(path.join(app, "static/js/lanmatrix", file), "utf8"), context);
    context.LMApi = window.LMApi;
  }
  window.LMApi.setToken("csrf-fixture");
  const emit = (id, type = "click") => el(id).dispatchEvent(new Event(type, { cancelable: true }));
  const set = (id, value, type = "input") => { el(id).value = value; emit(id, type); };
  return { el, emit, set, load: window.LMAdminAI.load, requests };
}

test("saved key stays out of the DOM and is never round-tripped on discovery, test or save", async () => {
  const h = page([saved, { models: ["old-model", "chosen-model"] }, { model: "chosen-model", elapsed_ms: 8 },
    { ...saved, ai_model: "chosen-model" }]);
  await h.load();
  assert.equal(h.el("key").value, "");
  assert.match(h.el("key-hint").textContent, /已保存/);
  assert.equal(h.el("model-list").value, "old-model");
  h.emit("models"); await settle();
  assert.deepEqual([...h.el("model-list").options].map(o => o.value), ["", "old-model", "chosen-model"]);
  h.set("model-list", "chosen-model", "change");
  h.emit("test"); await settle();
  assert.match(h.el("config-status").textContent, /测试通过.*8.*不会保存/);
  h.emit("config", "submit"); await settle();
  assert.deepEqual(h.requests.map(r => [r.method, r.url]), [
    ["GET", "/api/v1/ai/settings"], ["POST", "/api/v1/ai/settings/models"],
    ["POST", "/api/v1/ai/settings/test"], ["PUT", "/api/v1/ai/settings"],
  ]);
  for (const r of h.requests.slice(1)) {
    assert.equal(r.headers["X-CSRF-Token"], "csrf-fixture");
    assert.equal(Object.hasOwn(r.body, "ai_api_key"), false);
    assert.equal(r.body.ai_timeout, 60);
  }
  assert.equal(h.requests[2].body.ai_model, "chosen-model");
  assert.equal(h.requests[3].body.ai_model, "chosen-model");
  assert.match(h.el("config-status").textContent, /已保存/);
});

test("draft model IDs work without discovery, provider lists are text and a new address invalidates old choices", async () => {
  const h = page([saved, { models: ["old-model", "<model-label>"] },
    { error: { code: "AI_PROVIDER_HTTP_ERROR", message: "服务商不支持列出模型" } },
    { model: "manual-model", elapsed_ms: 15 }, { ...saved, ai_model: "manual-model" }]);
  await h.load();
  h.emit("models"); await settle();
  assert.equal(h.el("model-list").options[2].text, "<model-label>");
  h.set("base", "https://second.invalid/v1");
  assert.equal(h.el("model-list").options.length, 1);
  assert.equal(h.el("manual-field").hidden, false);
  h.set("key", "synthetic-test-key");
  h.set("model-id", "manual-model");
  await h.load();
  assert.equal(h.el("model-id").value, "manual-model", "tab reentry preserves typed draft");
  h.emit("models"); await settle();
  assert.match(h.el("config-status").textContent, /列表失败.*手动/);
  assert.equal(h.el("model-id").value, "manual-model");
  h.emit("test"); await settle();
  assert.equal(h.requests.at(-1).body.ai_model, "manual-model");
  assert.equal(h.requests.at(-1).body.ai_api_key, "synthetic-test-key");
  assert.equal(h.requests.filter(r => r.method === "PUT").length, 0);
  h.emit("config", "submit"); await settle();
  assert.equal(h.el("key").value, "", "clear the secret after saving");
});

test("failed initial reads are retryable and block writes; busy tests issue only one request", async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const h = page([{ error: { code: "FORBIDDEN", message: "irrelevant" }, status: 403 }, saved, pending]);
  await h.load();
  assert.equal(h.el("config-fields").disabled, true);
  assert.equal(h.el("config-retry").hidden, false);
  h.emit("config", "submit"); await settle();
  assert.equal(h.requests.length, 1);
  h.emit("config-retry"); await settle();
  assert.equal(h.el("config-fields").disabled, false);
  h.emit("test"); h.emit("test"); h.emit("config", "submit");
  assert.equal(h.el("config-fields").disabled, true);
  assert.equal(h.requests.length, 3);
  finish({ model: "old-model", elapsed_ms: 10 }); await settle();
  assert.equal(h.el("config-fields").disabled, false);
});

test("invalid manual model is not submitted, and an unsaved key is never included in notices", async () => {
  const h = page([{ ...saved, ai_model: "", ai_api_key: "***unset***" },
    { error: { code: "AI_PROVIDER_HTTP_ERROR", message: "拒绝测试 synthetic-test-key" } }]);
  await h.load(); h.set("key", "synthetic-test-key"); h.set("model-id", "  ");
  h.emit("test"); await settle();
  assert.equal(h.requests.length, 1);
  assert.equal(h.el("model-id").focused, true);
  h.set("model-id", "manual-model"); h.emit("test"); await settle();
  assert.equal(h.requests.length, 2);
  assert.match(h.el("config-status").textContent, /测试失败/);
  assert.doesNotMatch(h.el("config-status").textContent, /synthetic-test-key/);
});
