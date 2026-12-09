const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function harness(response) {
  const calls = [];
  const context = vm.createContext({
    URLSearchParams, FormData,
    document: { addEventListener() {}, getElementById() { return null; } },
    async fetch(url, options) {
      calls.push({ url, options });
      if (url.endsWith("/auth/me")) {
        return { status: 200, text: async () => JSON.stringify({
          success: true, data: { user: {}, csrf_token: "initial" },
        }) };
      }
      return response;
    },
  });
  context.window = context;
  vm.runInContext(fs.readFileSync(path.resolve(__dirname,
    "../../app/static/js/lanmatrix/api.js"), "utf8"), context);
  return { api: context.LMApi, calls, ready: context.LMReady };
}

test("non JSON failures retain HTTP status and are distinguishable from an empty response", async () => {
  const { api, ready } = harness({ status: 502, text: async () => "<html>bad gateway</html>" });
  await ready;
  await assert.rejects(api.meOverview(), (error) =>
    error.code === "BAD_RESPONSE" && error.status === 502 && error.message.includes("502"));
});

test("JSON error envelopes preserve server reason and status", async () => {
  const { api, ready } = harness({ status: 409, text: async () => JSON.stringify({
    success: false, error: { code: "CONFLICT", message: "版本冲突", details: { version: 2 } },
  }) });
  await ready;
  await assert.rejects(api.meOverview(), (error) =>
    error.code === "CONFLICT" && error.message === "版本冲突" && error.details.version === 2);
});

test("password change uses the session CSRF and accepts its replacement", async () => {
  const { api, calls, ready } = harness({ status: 200, text: async () => JSON.stringify({
    success: true, data: { user: { must_change_password: false }, csrf_token: "rotated" },
  }) });
  await ready;
  const user = await api.changePassword("old-password", "new-password");
  assert.equal(user.must_change_password, false);
  assert.equal(calls.at(-1).url, "/api/v1/me/password");
  assert.equal(calls.at(-1).options.headers["X-CSRF-Token"], "initial");
  assert.equal(api.getToken(), "rotated");
});

test("STUB export sends explicit project scope or the exact selected job IDs", async () => {
  const zip = { ok: true };
  const { api, calls, ready } = harness(zip);
  await ready;
  assert.equal(await api.utStubExport(4, [22, 15]), zip);
  assert.equal(calls.at(-1).options.method, "GET");
  assert.equal(calls.at(-1).url, "/api/v1/projects/4/ut/stubs/export?job_ids=22%2C15");
  const ids = Array.from({ length: 101 }, (_, index) => index + 1);
  assert.equal(await api.utStubExport(4, ids), zip);
  assert.equal(calls.at(-1).options.method, "POST");
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), { job_ids: ids });
  assert.equal(await api.utProjectStubExport(4), zip);
  assert.equal(calls.at(-1).options.method, "POST");
  assert.equal(calls.at(-1).options.headers["X-CSRF-Token"], "initial");
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), { scope: "project" });
});

test("TestCSV export requests selected jobs as a CSRF-protected ZIP and preserves server errors", async () => {
  const zip = { ok: true };
  const { api, calls, ready } = harness(zip);
  await ready;
  assert.equal(await api.utTestCsvExport(4, [22, 15]), zip);
  const { url, options } = calls.at(-1);
  assert.equal(url, "/api/v1/projects/4/ut/testcsv/export");
  assert.equal(options.method, "POST");
  assert.equal(options.headers["X-CSRF-Token"], "initial");
  assert.deepEqual(JSON.parse(options.body), { job_ids: [22, 15] });
  const denied = harness({ ok: false, status: 403, text: async () => JSON.stringify({
    success: false, error: { code: "FORBIDDEN", message: "没有项目权限" },
  }) });
  await denied.ready;
  await assert.rejects(denied.api.utTestCsvExport(4, [22]), err => err.code === "FORBIDDEN" && err.status === 403);
});
