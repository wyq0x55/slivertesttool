// Canvas and ECharts read design tokens through getComputedStyle(). Custom
// properties defined with light-dark() stay unresolved there, and the canvas
// rejects the resulting string (keeping its previous fill, black). Both theme
// blocks must therefore publish concrete values for every such token.
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { test } = require("node:test");

const root = path.resolve(__dirname, "../..");
const css = fs.readFileSync(
  path.join(root, "app/static/css/design-system.css"), "utf8");

function blocks(selector) {
  const marker = selector + "{";
  const found = [];
  let from = 0;
  let start = css.indexOf(marker, from);
  while (start >= 0) {
    const end = css.indexOf("}", start);
    found.push(css.slice(start + marker.length, end));
    from = end + 1;
    start = css.indexOf(marker, from);
  }
  return found;
}

function themeBlock(selector) {
  const block = blocks(selector).find((body) => body.includes("--bg:"));
  assert.ok(block, `missing token block for ${selector}`);
  return block;
}

test("both themes publish concrete values for light-dark tokens", () => {
  const rootStart = css.indexOf(":root{");
  assert.ok(rootStart >= 0, "missing :root token block");
  const rootBlock = css.slice(rootStart, css.indexOf("}", rootStart));
  const names = [...rootBlock.matchAll(/--([\w-]+)\s*:\s*light-dark\(/g)]
    .map((match) => match[1]);
  assert.ok(names.length > 0, "expected light-dark token definitions");

  const light = themeBlock('[data-theme="light"]');
  const dark = themeBlock('[data-theme="dark"]');
  for (const name of names) {
    for (const [theme, block] of [["light", light], ["dark", dark]]) {
      assert.match(
        block,
        new RegExp(`--${name}\\s*:\\s*[^;\\n]+;`),
        `${name} must have a concrete ${theme}-theme value`);
      assert.doesNotMatch(
        block,
        new RegExp(`--${name}\\s*:\\s*light-dark\\(`),
        `${name} must not leave light-dark() unresolved in the ${theme} theme`);
    }
  }
});

function luminance(hex) {
  const channels = hex.match(/[0-9a-f]{2}/gi).map((pair) => {
    const channel = Number.parseInt(pair, 16) / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  const [red, green, blue] = channels;
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

test("accent and status text meet minimum contrast on their dark backgrounds", () => {
  const dark = themeBlock('[data-theme="dark"]');
  function darkLuminance(name) {
    const match = dark.match(new RegExp(`--${name}\\s*:\\s*(#[0-9a-f]{6})\\s*;`, "i"));
    assert.ok(match, `missing dark color for --${name}`);
    return luminance(match[1]);
  }

  const pairs = [
    ["brand-text", "surface"],
    ["brand-text", "brand-soft"],
    ["brand-text-hover", "surface-2"],
    ["danger-text", "danger-soft"],
    ["run-text", "run-soft"],
  ];
  for (const [foreground, background] of pairs) {
    const foregroundLuminance = darkLuminance(foreground);
    const backgroundLuminance = darkLuminance(background);
    const ratio = (Math.max(foregroundLuminance, backgroundLuminance) + 0.05) /
      (Math.min(foregroundLuminance, backgroundLuminance) + 0.05);
    assert.ok(ratio >= 4.5, `--${foreground} on --${background}: ${ratio.toFixed(2)}:1`);
  }
});
