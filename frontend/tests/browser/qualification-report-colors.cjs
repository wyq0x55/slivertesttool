// Offline render/print regression. External QA tools only: Playwright, a
// Chromium channel, pdfjs-dist, and the project's Python test environment.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");

function audit() {
  const style = getComputedStyle, failures = [], roles = {}, svg = document.querySelector("svg");
  let textMin = Infinity, markMin = Infinity, textNodes = 0;
  const luminance = color => {
    const rgb = color.match(/[\d.]+/g).slice(0, 3).map(n => {
      const v = Number(n) / 255;
      return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
  };
  function check(name, fg, bg, min) {
    const aa = luminance(fg), bb = luminance(bg);
    const ratio = (Math.max(aa, bb) + .05) / (Math.min(aa, bb) + .05);
    if (min === 3) markMin = Math.min(markMin, ratio); else textMin = Math.min(textMin, ratio);
    if (ratio < min) failures.push(name + ": " + fg + " on " + bg + " = " + ratio.toFixed(2));
  }
  const system = document.createElement("div");
  system.style.background = "Canvas"; document.body.append(system);
  const canvas = style(system).backgroundColor; system.remove();
  function surface(el) {
    for (; el; el = el.parentElement) {
      const bg = style(el).backgroundColor;
      if (bg !== "transparent" && bg !== "rgba(0, 0, 0, 0)") return bg;
    }
    return canvas;
  }
  const tree = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node; (node = tree.nextNode());) {
    const el = node.parentElement;
    if (!node.textContent.trim() || el.closest("svg") || !el.getClientRects().length) continue;
    const bg = surface(el), fg = style(el).color;
    textNodes++; check(el.className || el.tagName, fg, bg, 4.5);
    roles[el.className || el.tagName] = [fg, bg];
  }
  if (svg && svg.getClientRects().length) {
    const surfaces = [...svg.querySelectorAll("rect")].map(r => style(r).fill);
    for (const el of svg.querySelectorAll("text, circle, polygon, polyline, line[stroke-dasharray]")) {
      const key = el.tagName === "line" || el.tagName === "polyline" ? "stroke" : "fill";
      for (const bg of surfaces) check("plot " + el.tagName, style(el)[key], bg, el.tagName === "text" ? 4.5 : 3);
    }
  }
  const focus = document.activeElement;
  if (focus.matches(":focus-visible") && focus.matches("a[href], button")) {
    const ring = style(focus);
    if (ring.outlineStyle === "none" || parseFloat(ring.outlineWidth) < 2) failures.push("missing keyboard focus");
    check("focus ring", ring.outlineColor, surface(focus), 3);
  }
  return { failures, roles, textMin, markMin, textNodes };
}

test("offline qualification reports stay legible on screen, in high contrast, and on paper", async t => {
  const browser = await chromium.launch({ channel: process.env.APPEARANCE_BROWSER || "msedge" });
  t.after(() => browser.close());
  const fixture = JSON.parse(execFileSync(process.env.PYTHON || "python",
    [path.join(__dirname, "qualification_report_fixture.py")], { encoding: "utf8", maxBuffer: 4 * 1024 * 1024 }));
  const context = await browser.newContext({ viewport: { width: 1100, height: 880 } });
  await context.addInitScript(() => { localStorage.setItem("lm-theme", "dark"); localStorage.setItem("lm-color-theme", "yunagi"); });
  const unexpected = [];
  await context.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.origin === "http://report.test" && fixture[url.pathname.slice(1)])
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: fixture[url.pathname.slice(1)] });
    unexpected.push(url.href); return route.abort();
  });
  const page = await context.newPage();
  const mins = { text: Infinity, mark: Infinity };
  let measured = 0;
  async function inspect(name) {
    const result = await page.evaluate(audit);
    assert.deepEqual(result.failures, [], name + ": " + result.failures.join("; "));
    assert.ok(result.textNodes > 30, name + " must render real report text");
    measured += result.textNodes;
    mins.text = Math.min(mins.text, result.textMin);
    if (result.markMin) mins.mark = Math.min(mins.mark, result.markMin);
    return result.roles;
  }
  const reference = {};
  for (const scheme of ["light", "dark"]) {
    await page.emulateMedia({ media: "screen", colorScheme: scheme });
    for (const name of Object.keys(fixture)) {
      await page.goto("http://report.test/" + name);
      const toggle = page.locator("#lnk_all");
      if (await toggle.count()) {
        await toggle.hover();
        await inspect(name + " hovered header");
        await toggle.focus(); await page.keyboard.press("Enter");
        assert.equal(await toggle.getAttribute("aria-expanded"), "true");
      }
      const roles = await inspect(name + "/" + scheme);
      if (scheme === "light") reference[name] = roles;
      else assert.deepEqual(roles, reference[name], "offline colors must not depend on the device scheme");
    }
  }
  await page.emulateMedia({ media: "print" });
  for (const name of Object.keys(fixture)) {
    await page.goto("http://report.test/" + name);
    await inspect(name + " print");
  }
  await page.emulateMedia({ media: "screen" });
  await page.goto("http://report.test/Report_Mixed.html");
  await page.keyboard.press("Tab");
  assert.equal(await page.locator("a[href]:focus-visible").count(), 1);
  await inspect("keyboard link");
  await page.locator("#lnk_all").click();
  await page.emulateMedia({ forcedColors: "active" });
  await inspect("Windows forced colors");
  assert.equal(await page.locator(".ReportWaveform circle").count(), 1);
  assert.equal(await page.locator(".ReportWaveform polygon").count(), 1);
  await page.emulateMedia({ forcedColors: "none" });
  await page.setViewportSize({ width: 375, height: 800 });
  assert.ok(await page.locator(".ReportWaveform").evaluate(e =>
    e.clientWidth < e.scrollWidth && e.getBoundingClientRect().right <= innerWidth));
  await page.setViewportSize({ width: 800, height: 1100 });
  await page.locator("#lnk_all").click();
  assert.equal(await page.locator("[data-case-details]:visible").count(), 0);
  await page.emulateMedia({ media: "print" });
  assert.equal(await page.locator("[data-case-details]:visible").count(), 4);
  assert.equal(await page.locator("button:visible").count(), 0);
  assert.ok(await page.locator(".ReportWaveform svg").evaluate(e => e.getBoundingClientRect().right <= innerWidth));
  await inspect("print (mixed results)");
  const pdfjs = await import(pathToFileURL(require.resolve("pdfjs-dist/legacy/build/pdf.mjs")).href);
  let pdfInkMin = Infinity;
  for (const printBackground of [true, false]) {
    const pdf = await page.pdf({ format: "A4", printBackground });
    const doc = await pdfjs.getDocument({ data: new Uint8Array(pdf), useSystemFonts: true }).promise;
    let text = "";
    const inkChecked = new Set(), targets = ["Test Case Details", "Untested", "Step3 FAIL"];
    for (let i = 1; i <= doc.numPages; i++) {
      const sheet = await doc.getPage(i), content = await sheet.getTextContent();
      text += content.items.map(item => item.str).join(" ") + " ";
      const wanted = targets.filter(s => !inkChecked.has(s) && content.items.some(item => item.str === s));
      if (!wanted.length) continue;
      // Extracted PDF strings alone can be white on white. Sample the actual
      // printed glyphs and their immediate paper on three formerly risky bands.
      const scale = 2, viewport = sheet.getViewport({ scale });
      const image = doc.canvasFactory.create(Math.ceil(viewport.width), Math.ceil(viewport.height));
      await sheet.render({ canvasContext: image.context, viewport }).promise;
      for (const label of wanted) {
        const item = content.items.find(x => x.str === label);
        const [x, y] = viewport.convertToViewportPoint(item.transform[4], item.transform[5]);
        const h = item.height * scale;
        const pixels = image.context.getImageData(Math.floor(x), Math.floor(y - .85 * h),
          Math.ceil(item.width * scale), Math.ceil(.9 * h)).data;
        const levels = [];
        for (let n = 0; n < pixels.length; n += 4) {
          const linear = c => (c /= 255) <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4;
          levels.push(.2126 * linear(pixels[n]) + .7152 * linear(pixels[n + 1]) + .0722 * linear(pixels[n + 2]));
        }
        levels.sort((a, b) => a - b);
        const ratio = (levels[Math.floor(.80 * levels.length)] + .05) / (levels[Math.floor(.04 * levels.length)] + .05);
        pdfInkMin = Math.min(pdfInkMin, ratio);
        assert.ok(ratio >= 4.5, "printed ink: " + label + ", backgrounds=" + printBackground + " = " + ratio.toFixed(2));
        inkChecked.add(label);
      }
      doc.canvasFactory.destroy(image);
    }
    await doc.destroy();
    assert.equal(inkChecked.size, targets.length, "all three visible PDF ink samples must be present");
    for (const content of ["Procedure 1", "Procedure 4", "Monitoring target:", "Step3 FAIL", "Failure window"])
      assert.ok(text.includes(content), "PDF backgrounds=" + printBackground + ": missing " + content);
  }
  await page.emulateMedia({ media: "screen" });
  assert.equal(await page.locator("[data-case-details]:visible").count(), 0, "printing must not change disclosure state");
  assert.deepEqual(unexpected, [], "downloads must not fetch platform CSS, services, or assets");
  t.diagnostic("Screen/print/forced-colors: " + measured + " text samples, minimum text " +
    mins.text.toFixed(2) + ":1, plot/focus " + mins.mark.toFixed(2) + ":1; six PDF ink samples with backgrounds on/off: " +
    pdfInkMin.toFixed(2) + ":1 minimum.");
});
