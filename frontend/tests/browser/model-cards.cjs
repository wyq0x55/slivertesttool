// Optional layout gate: run "node --test frontend/tests/browser/model-cards.cjs"
// with Playwright on NODE_PATH, a Chromium installation, and Python/Jinja2.
// MODEL_CARD_BROWSER selects a browser channel (default: msedge); PYTHON can
// select the project's venv. Everything below is local fixture data.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "../../..");
const url = "http://silver.test/lanmatrix/projects/7/models";
const fixtures = [
  { id: 1, name: "TOYUTA", kind: "path", exists: true, version: "v2026-11-12b",
    path: "C:\\fixture\\instance\\models\\TOYUTA\\TOYUTA__v2026-11-12b__cycle\\scenario.sil",
    version_note: "台架回归版：保留子模块输出，用于核对接口配置与执行结果。" },
  { id: 2, name: "host", kind: "bundle", is_current: true, exists: true,
    path: "C:\\ProgramData\\Silver\\instance\\models\\project_7\\generated\\host\\host.sil" },
  { id: 3, name: "uploaded_" + "sensor_".repeat(10), kind: "bundle", exists: false,
    version: "a".repeat(64), path: "C:\\fixtures\\" + "x".repeat(190) + ".sil",
    version_note: "原始说明 <&> \n".repeat(18),
    test_config: { source: "uploaded-sil", modules: [{}, {}], properties: { macroStep: "0.01" },
      sbs_variables: ["in_speed", "out_speed"] } },
  { id: 4, name: "pending", kind: "path", exists: null, path: "C:\\models\\pending.sil" },
];

function template() {
  // Exercise the real project template (including its shell and styles) without
  // bringing up a database, worker, or Silver installation.
  return execFileSync(process.env.PYTHON || "python", ["-c", [
    "from jinja2 import Environment, FileSystemLoader, select_autoescape",
    "env = Environment(loader=FileSystemLoader('app/templates'), autoescape=select_autoescape())",
    "env.globals.update(static_asset_url=lambda f: '/static/' + f, url_for=lambda endpoint, **kw: '/' + endpoint)",
    "print(env.get_template('lanmatrix/models.html').render(project_id=7, project_capabilities={'view':True},",
    "    config={}, user={'id':1,'username':'fixture'}, project={'project_type':'silver'}))",
  ].join("\n")], { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONIOENCODING: "utf-8" } });
}

test("project model card landmarks, permissions and keyboard controls in Chromium", async (t) => {
  const html = template();
  const browser = await chromium.launch({ channel: process.env.MODEL_CARD_BROWSER || "msedge" });
  t.after(() => browser.close());
  const page = await browser.newPage();
  let manager = true, models = fixtures;
  const writes = [], errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request(), u = new URL(request.url());
    if (u.origin !== new URL(url).origin) return route.abort();
    if (u.pathname === new URL(url).pathname) return route.fulfill({ contentType: "text/html; charset=utf-8", body: html });
    if (u.pathname.startsWith("/static/")) {
      const file = path.join(root, "app", u.pathname);
      return fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404 });
    }
    if (request.method() !== "GET") writes.push(u.pathname);
    const data = u.pathname.endsWith("/models") ? { can_manage: manager, models: models.map(model => {
      if (manager) return model;
      const { path: hiddenPath, ...publicModel } = model;
      return publicModel;
    }) } : u.pathname.endsWith("/upload-jobs") ? { upload_jobs: [] } : { project: { name: "Fixture" }, unread: 0 };
    return route.fulfill({ json: { success: true, data } });
  });

  for (const width of [1474, 390, 320]) {
    for (const theme of ["light", "dark"]) await t.test(width + "px " + theme, async () => {
      await page.setViewportSize({ width, height: 980 });
      await page.emulateMedia({ colorScheme: theme });
      await page.goto(url);
      const cards = page.locator("#lm-model-rows .mcard");
      await cards.nth(3).waitFor();
      await page.evaluate(() => document.fonts.ready);
      assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
      const geometry = await cards.evaluateAll(nodes => nodes.map(card => {
        const box = sel => (sel ? card.querySelector(sel) : card).getBoundingClientRect();
        const r = box();
        return { y: r.top, bottom: r.bottom, left: r.left, right: r.right,
          head: box("header").top, meta: box(".mcard-meta").top, path: box(".mpath").top,
          toolbar: box("footer").top, actions: box("footer button:last-child").bottom,
          overflow: [card, ...card.querySelectorAll("h3,.tag,.mpath,.mnote,footer")]
            .filter(el => el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.className || el.tagName, el.scrollWidth, el.clientWidth]),
          outside: [...card.querySelectorAll("button")].some(el => {
            const b = el.getBoundingClientRect(); return b.left < r.left - 1 || b.right > r.right + 1 || b.bottom > r.bottom + 1;
          }) };
      }));
      for (const card of geometry) {
        assert.ok(card.left >= 0 && card.right <= width && !card.overflow.length && !card.outside, JSON.stringify(card));
      }
      if (width === 1474) {
        for (const key of ["y", "bottom", "head", "meta", "path", "toolbar", "actions"]) {
          for (const card of geometry.slice(1, 3)) assert.ok(Math.abs(geometry[0][key] - card[key]) < 1, key);
        }
        assert.ok(geometry[3].y > geometry[0].bottom, "a second visual row");
      } else {
        assert.equal(new Set(geometry.map(r => r.y)).size, 4, "one card per row at phone widths");
      }
      assert.equal(await cards.nth(2).locator(".mpath").textContent(), fixtures[2].path);
      assert.equal(await cards.nth(2).locator("details p").textContent(), fixtures[2].version_note);
      const summary = cards.nth(2).locator("summary");
      await summary.click();
      assert.ok(await cards.nth(2).locator("details p").isVisible());
      await summary.press("Enter");
      assert.equal(await cards.nth(2).locator("details p").isVisible(), false);
      const version = cards.first().locator(".lm-model-ver");
      await version.focus(); await version.press("Enter");
      assert.equal(await page.locator("#lm-ver-modal").evaluate(el => el.open), true);
      await page.keyboard.press("Escape");
      assert.ok(await version.evaluate(el => document.activeElement === el));
      if (process.env.MODEL_CARD_ARTIFACTS) {
        fs.mkdirSync(process.env.MODEL_CARD_ARTIFACTS, { recursive: true });
        await page.locator("#lm-model-rows").screenshot({ path: path.join(process.env.MODEL_CARD_ARTIFACTS, width + "-" + theme + ".png") });
      }
      t.diagnostic(width + "/" + theme + " footer y: " + geometry.map(x => Math.round(x.toolbar)).join(", "));
    });
  }
  // The reported pair: registered server path with a note vs current,
  // unversioned generated bundle without one. Neither toolbar may float up.
  models = fixtures.slice(0, 2);
  await page.setViewportSize({ width: 1474, height: 900 });
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto(url);
  const pair = page.locator("#lm-model-rows article");
  await pair.nth(1).waitFor();
  await page.evaluate(() => document.fonts.ready);
  const baseline = await pair.evaluateAll(nodes => nodes.map(el => {
    const footer = el.querySelector("footer").getBoundingClientRect(), box = el.getBoundingClientRect();
    return [footer.y, box.height, box.bottom - footer.bottom];
  }));
  assert.deepEqual(baseline[0], baseline[1]);
  t.diagnostic("reported pair [footer y, height, inset]: " + JSON.stringify(baseline));
  if (process.env.MODEL_CARD_ARTIFACTS) {
    await page.mouse.move(0, 0);
    await page.locator("#lm-model-rows").screenshot({ path: path.join(process.env.MODEL_CARD_ARTIFACTS, "reported-pair.png") });
  }
  manager = false; models = fixtures;
  await page.goto(url);
  await page.locator("#lm-model-rows .mcard").nth(3).waitFor();
  assert.equal(await page.locator(".mcard button,.mcard .mpath,.mcard footer").count(), 0);
  assert.equal(await page.locator(".mcard details summary").count(), 1, "readers can still read the note");
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
});
