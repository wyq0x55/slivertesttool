// Real template/assets, isolated fixture and HTTP interception only. Run with
// Playwright on NODE_PATH, PYTHON pointing at a Jinja-capable interpreter, and
// APPEARANCE_BROWSER selecting an installed Chromium channel (default msedge).
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, "../../..");
const origin = "http://silver.test";
const projects = origin + "/lanmatrix/projects", login = origin + "/lanmatrix/login";

function render(name) {
  return execFileSync(process.env.PYTHON || "python", ["-c", [
    "import sys",
    "from jinja2 import Environment, FileSystemLoader, select_autoescape",
    "env=Environment(loader=FileSystemLoader('app/templates'), autoescape=select_autoescape())",
    "env.globals.update(static_asset_url=lambda f: '/static/'+f, url_for=lambda endpoint, **kw: '/'+endpoint)",
    "name=sys.argv[1]",
    "print(env.get_template('lanmatrix/'+name+'.html').render(config={}, user=None if name=='login' else {'id':1, 'username':'fixture'}))",
  ].join("\n"), name], { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONIOENCODING: "utf8" } });
}

// Probe rendered text on its actual background, not the decorative 4-color
// sample (that sample is not a label or a selection/focus indicator).
function inspectPanel(panel) {
  const s = getComputedStyle, box = panel.getBoundingClientRect(), issues = [];
  const ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  function luminance(color) {
    ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
    const rgb = [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3).map(n => {
      const v = n / 255;
      return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
  }
  let textMin = Infinity, markMin = Infinity;
  function check(fg, bg, minimum, name) {
    const a = luminance(fg), b = luminance(bg), ratio = (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
    if (minimum === 4.5) textMin = Math.min(textMin, ratio); else markMin = Math.min(markMin, ratio);
    if (ratio < minimum) issues.push(name + ": " + ratio.toFixed(2) + ":1");
  }
  const surface = s(panel).backgroundColor;
  for (const choice of panel.querySelectorAll("label")) {
    const c = s(choice), input = choice.querySelector("input"), r = choice.getBoundingClientRect();
    const label = choice.querySelector("span:last-child"), t = label.getBoundingClientRect();
    check(s(label).color, c.backgroundColor, 4.5, input.value + " label");
    if (input.checked) check(c.borderTopColor, c.backgroundColor, 3, "selection " + input.value);
    if (!choice.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)) ||
        r.width < 24 || r.height < 44 || t.right > r.right || t.bottom > r.bottom) issues.push("masked/clipped " + input.value);
  }
  for (const el of panel.querySelectorAll("legend, b, p")) check(s(el).color, surface, 4.5, el.textContent);
  for (const el of [document.querySelector("#lm-appearance-trigger"), panel.querySelector("button")]) {
    check(s(el).color, s(el).backgroundColor, 3, "button " + el.title);
  }
  const focused = document.activeElement.matches(":focus-visible") && document.activeElement.closest("label");
  if (focused && panel.contains(focused)) {
    const ring = s(focused);
    if (ring.outlineStyle === "none" || parseFloat(ring.outlineWidth) < 2) issues.push("missing keyboard outline");
    check(ring.outlineColor, surface, 3, "focus on " + focused.textContent.trim());
  }
  if (box.left < 0 || box.right > innerWidth || box.bottom > innerHeight ||
      panel.scrollWidth > panel.clientWidth || panel.scrollHeight > panel.clientHeight) issues.push("panel overflows");
  return { issues, textMin, markMin };
}

test("appearance is keyboard-operable, legible in every palette and persistent across real pages/tabs", async t => {
  const browser = await chromium.launch({ channel: process.env.APPEARANCE_BROWSER || "msedge" });
  t.after(() => browser.close());
  const context = await browser.newContext({ colorScheme: "light", viewport: { width: 1280, height: 800 } });
  const projectHtml = render("projects"), loginHtml = render("login"), writes = [], errors = [];
  const fixtureRoute = route => {
    const req = route.request(), u = new URL(req.url());
    if (u.origin !== origin) return route.abort();
    if (req.url() === projects || req.url() === login) {
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: req.url() === login ? loginHtml : projectHtml });
    }
    if (u.pathname.startsWith("/static/")) {
      const file = path.join(root, "app", u.pathname);
      if (u.pathname.endsWith("/appearance.js")) {
        // Capture actual state at the end of the synchronous bootstrap,
        // before even the first stylesheet element has entered the DOM.
        const probe = ";window.__appearanceFirst = [document.documentElement.dataset.theme, document.documentElement.dataset.colorTheme, document.styleSheets.length]";
        return route.fulfill({ contentType: "application/javascript", body: fs.readFileSync(file, "utf8") + probe });
      }
      return fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404 });
    }
    if (req.method() !== "GET") writes.push(u.pathname);
    return route.fulfill({ json: { success: true, data: { projects: [], unread: 0 } } });
  };
  await context.route("**/*", fixtureRoute);
  const page = await context.newPage();
  page.on("pageerror", e => errors.push(e.message));
  await page.goto(projects);
  assert.deepEqual(await page.evaluate(() => window.__appearanceFirst), ["light", "default", 0]);
  const trigger = page.getByRole("button", { name: "外观设置", exact: true });
  const panel = page.getByRole("region", { name: "外观设置" });
  await trigger.focus(); await page.keyboard.press("Enter"); await panel.waitFor();
  await page.keyboard.press("Tab");
  assert.equal(await page.locator(":focus").inputValue(), "system");
  await page.keyboard.press("ArrowRight");
  assert.equal(await page.locator(":focus").inputValue(), "light");
  await page.keyboard.press("Tab"); await page.keyboard.press("ArrowRight");
  assert.equal(await page.locator(":focus").inputValue(), "gofun");
  assert.deepEqual((await panel.evaluate(inspectPanel)).issues, []);
  await page.keyboard.press("Escape");
  assert.equal(await panel.isVisible(), false);
  assert.ok(await trigger.evaluate(el => el === document.activeElement));

  await trigger.click();
  const colors = await panel.locator('[name="lm-appearance-color"]').evaluateAll(radios => radios.map(r => r.value));
  assert.equal(colors.length, 9);
  let textMin = Infinity, markMin = Infinity;
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 800 });
    for (const mode of ["light", "dark"]) {
      await panel.locator('input[value="' + mode + '"]').check();
      for (const color of colors) {
        const radio = panel.locator('input[value="' + color + '"]');
        await radio.check(); await radio.focus();
        await page.keyboard.press("Shift+Tab"); await page.keyboard.press("Tab");
        assert.ok(await radio.evaluate(el => el === document.activeElement && el.matches(":focus-visible")));
        assert.equal(await page.locator("html").getAttribute("data-color-theme"), color);
        const result = await panel.evaluate(inspectPanel);
        assert.deepEqual(result.issues, [], width + "/" + mode + "/" + color + ": " + result.issues.join("; "));
        textMin = Math.min(textMin, result.textMin); markMin = Math.min(markMin, result.markMin);
        const swatch = panel.locator('[data-color-theme-preview="' + color + '"]');
        assert.notEqual(await swatch.evaluate(el => getComputedStyle(el).backgroundImage), "none", color + " preview");
        if (process.env.APPEARANCE_ARTIFACTS && color === (mode === "light" ? "asagi" : "yunagi")) {
          fs.mkdirSync(process.env.APPEARANCE_ARTIFACTS, { recursive: true });
          await panel.screenshot({ path: path.join(process.env.APPEARANCE_ARTIFACTS, width + "-" + mode + "-" + color + ".png") });
        }
      }
    }
  }
  t.diagnostic("36 viewport/mode/palette combinations: minimum picker text " + textMin.toFixed(2) +
    ":1; selection/focus/button marks " + markMin.toFixed(2) + ":1");
  await page.keyboard.press("Escape"); await page.reload();
  assert.deepEqual(await page.evaluate(() => window.__appearanceFirst), ["dark", "yunagi", 0]);

  const second = await context.newPage(); await second.goto(login);
  assert.deepEqual(await second.evaluate(() => window.__appearanceFirst), ["dark", "yunagi", 0]);
  assert.equal(await second.getByRole("button", { name: "外观设置", exact: true }).count(), 0);
  await trigger.click(); await panel.getByLabel("跟随系统").check(); await panel.getByLabel("桜", { exact: true }).check();
  await second.waitForFunction(() => document.documentElement.dataset.colorTheme === "sakura"
    && document.documentElement.dataset.theme === "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await page.waitForFunction(() => document.documentElement.dataset.theme === "dark");
  await page.keyboard.press("Escape");
  await trigger.focus(); await page.keyboard.press("Enter");
  await page.keyboard.press("Tab"); await page.keyboard.press("Tab"); await page.keyboard.press("Tab");
  assert.equal(await panel.isVisible(), false, "Tab out dismisses before it can cover the next focus target");
  await page.emulateMedia({ forcedColors: "active" });
  await trigger.focus(); await page.keyboard.press("Enter"); await page.keyboard.press("Tab");
  assert.ok(await panel.getByLabel("跟随系统").isChecked(), "system high contrast retains native checked radio");
  await page.keyboard.press("Escape");
  await page.emulateMedia({ forcedColors: "none" });
  await page.setViewportSize({ width: 568, height: 280 });
  await trigger.focus(); await page.keyboard.press("Enter");
  await page.keyboard.press("Tab"); await page.keyboard.press("Tab");
  const last = panel.getByLabel("夕凪", { exact: true });
  for (let i = 0; i < colors.length && !await last.isChecked(); i++) await page.keyboard.press("ArrowRight");
  assert.ok(await last.isChecked());
  const landscape = await last.evaluate(input => {
    const p = input.closest("[popover]"), b = p.getBoundingClientRect(), r = input.getBoundingClientRect();
    return p.scrollHeight > p.clientHeight && b.top >= 0 && b.bottom <= innerHeight && r.top >= b.top && r.bottom <= b.bottom;
  });
  assert.ok(landscape, "in a short window the panel scrolls keyboard focus into view");
  await page.keyboard.press("Escape");
  const touchContext = await browser.newContext({ isMobile: true, hasTouch: true, viewport: { width: 320, height: 640 } });
  await touchContext.route("**/*", fixtureRoute);
  const phone = await touchContext.newPage();
  await phone.goto(projects);
  const touchTrigger = phone.getByRole("button", { name: "外观设置", exact: true });
  const hit = await touchTrigger.boundingBox();
  await phone.touchscreen.tap(hit.x + hit.width + 2, hit.y + hit.height / 2);
  await phone.getByRole("radio", { name: "青竹" }).tap();
  assert.equal(await phone.locator("html").getAttribute("data-color-theme"), "aotake");
  const close = phone.getByRole("button", { name: "关闭外观设置" });
  assert.ok((await close.boundingBox()).width >= 44);
  await close.tap();
  assert.equal(await phone.getByRole("region", { name: "外观设置" }).isVisible(), false);
  assert.deepEqual(writes, []); assert.deepEqual(errors, []);
});
