/* Arithmetic contract for colors used by native CSS AND the canvas renderers.
 * Templates and dynamically mounted components are checked in the browser;
 * this fast layer also checks every state even if the current project has no
 * failures, points, or notifications to render.
 */
const { readFileSync } = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { test } = require("node:test");

const styles = path.resolve(__dirname, "../../app/static/css");
const stylesheet = name => readFileSync(path.join(styles, name), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const base = stylesheet("design-system.css"), presets = stylesheet("appearance-palettes.css");
const curves = stylesheet("lanmatrix-curves.css");
const paletteIds = [...presets.matchAll(/\[data-color-theme-preview="([a-z]+)"\]/g)].map(x => x[1]);

// These are flat design-token blocks, not a general-purpose CSS parser. Fail
// if a required block (or a concrete canvas value) is no longer present.
function tokens(source, selector) {
  const matches = [...source.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(m => m[1].split(",").some(s => s.trim() === selector));
  assert.ok(matches.length, "missing token selector: " + selector);
  return Object.fromEntries(matches.flatMap(m =>
    [...m[2].matchAll(/--([\w-]+)\s*:\s*([^;\n}]+)\s*;/g)].map(a => [a[1], a[2].trim()])));
}
function computed(id, mode) {
  return Object.assign({}, tokens(base, ":root"), tokens(base, `[data-theme="${mode}"]`),
    id === "default" ? {} : tokens(presets, `html[data-color-theme="${id}"]`),
    id === "default" ? {} : tokens(presets, 'html[data-color-theme]:not([data-color-theme="default"])'),
    id === "default" ? {} : tokens(presets, `html[data-color-theme="${id}"][data-theme="${mode}"]`),
    tokens(curves, "#lm-curves-content"),
    mode === "dark" ? tokens(curves, '[data-theme="dark"] #lm-curves-content') : {});
}
function hex(tokens, name, seen = []) {
  assert.ok(!seen.includes(name), "cyclic color: " + name);
  const raw = tokens[name];
  assert.ok(raw, "missing color: --" + name);
  const alias = raw.match(/^var\(--([\w-]+)\)$/);
  if (alias) return hex(tokens, alias[1], [...seen, name]);
  assert.match(raw, /^#(?:[\da-f]{3}|[\da-f]{6})$/i, "unresolved canvas token: --" + name);
  return raw.length === 4 ? "#" + [...raw.slice(1)].map(c => c+c).join("") : raw;
}
function luminance(color) {
  const rgb = color.slice(1).match(/../g).map(s => parseInt(s, 16)/255)
    .map(x => x <= .04045 ? x / 12.92 : ((x+.055)/1.055)**2.4);
  return .2126*rgb[0] + .7152*rgb[1] + .0722*rgb[2];
}
function ratio(a, b) {
  const [lo, hi] = [luminance(a), luminance(b)].sort((x,y) => x-y);
  return (hi+.05)/(lo+.05);
}

test("eight reference palettes plus the original indigo, each with four source stops", () => {
  assert.deepEqual([...new Set(paletteIds)].sort(),
    ["aotake", "asagi", "ayame", "default", "gofun", "sakura", "tetsusabi", "yunagi", "yuzu"]);
  for (const id of paletteIds) {
    const swatches = tokens(presets, `[data-color-theme-preview="${id}"]`);
    for (let n=1; n<=4; n++) hex(swatches, "swatch-" + n);
  }
});

// This is a design regression test, not a WCAG ratio. Contrast alone rewards
// eight indistinguishable white card faces. Compare the perceptual distance
// between actual pigments in OKLab, independently of the ink tests below.
function lab(hexColor) {
  const [r,g,b] = hexColor.slice(1).match(/../g).map(pair => {
    const v=parseInt(pair,16)/255;
    return v <= .04045 ? v / 12.92 : ((v+.055)/1.055)**2.4;
  });
  const l=Math.cbrt(.4122214708*r + .5363325363*g + .0514459929*b);
  const m=Math.cbrt(.2119034982*r + .6806995451*g + .1073969566*b);
  const s=Math.cbrt(.0883024619*r + .2817188376*g + .6299787005*b);
  return [.2104542553*l + .793617785*m - .0040720468*s,
    1.9779984951*l - 2.428592205*m + .4505937099*s,
    .0259040371*l + .7827717662*m - .808675766*s];
}
function distance(a,b) {
  const target=lab(b);
  return Math.hypot(...lab(a).map((v,i) => v-target[i]));
}
function oklch(color) {
  const [L,a,b]=lab(color);
  return {L,C:Math.hypot(a,b),h:(Math.atan2(b,a)*180/Math.PI+360)%360};
}
const hueDistance=(a,b)=>Math.abs((a-b+540)%360-180);
const hueGaps=hues=>{
  const sorted=[...hues].sort((a,b)=>a-b);
  return sorted.map((h,i)=>(sorted[(i+1)%sorted.length]-h+360)%360).sort((a,b)=>a-b);
};

// Named inks, not the near-neutral paper or a reference swatch seen only in
// the picker, carry the harmony. Allow tuning within a color family.
const harmony={
  gofun:["analogous",135], yuzu:["complementary",101], tetsusabi:["complementary",44],
  sakura:["analogous",355], aotake:["analogous",161], ayame:["analogous",301],
  asagi:["complementary",203], yunagi:["triadic",290],
};
for(const mode of ["light","dark"]) test("harmony belongs to accent roles, not competing panels: "+mode,()=>{
  assert.deepEqual(Object.keys(harmony).sort(),paletteIds.filter(id=>id!=="default").sort());
  for(const [id,[family,brandHue]] of Object.entries(harmony)){
    const c=computed(id,mode), role=name=>oklch(hex(c,name));
    const [action,focus,marker]=["brand","brand-ring","nav-marker"].map(role);
    const accents=[action,focus,family==="triadic"?role("nav-selected"):marker];
    for(const accent of [...accents,marker]) assert.ok(accent.C>=.045,id+" near-neutral pigment is not a hue anchor");
    assert.ok(hueDistance(action.h,brandHue)<=15,id+" primary action lost its reference family");
    const gaps=hueGaps(accents.map(ink=>ink.h));
    if(family==="analogous"){
      // Two neighboring steps on the circle, including red/pink across 360°.
      assert.ok(gaps[0]>=15 && gaps[1]<=40 && gaps[0]+gaps[1]<=70,id+" neighboring hue gaps: "+gaps);
    }else if(family==="complementary"){
      assert.ok(hueDistance(action.h,focus.h)>=165,id+" no opposing pigment");
    }else{
      assert.ok(gaps.every(g=>Math.abs(g-120)<=12),id+" triad gaps: "+gaps);
    }
    if(family!=="analogous") assert.ok(hueDistance(focus.h,marker.h)<=12,id+" rail marker abandoned the companion");
    // Lightness separates the sheet, card, well and input. A quiet surface
    // must not become an unrelated saturated panel just to stay non-white.
    const paper=role("surface");
    for(const name of ["bg","surface","surface-2","surface-field","container-emphasized"]){
      const band=role(name);
      assert.ok(band.C<=.065,id+" too much pigment on --"+name);
      if(Math.min(band.C,paper.C)>=.015)
        assert.ok(hueDistance(band.h,paper.h)<=18,id+" unrelated large-area hue on --"+name);
    }
    assert.ok(paper.L>=role("bg").L+.025,id+" card lost its elevation against the page");
  }
});

for (const mode of ["light", "dark"]) test('reference surfaces stay distinct in '+mode, () => {
  const families=paletteIds.filter(id=>id!=="default");
  for(const role of ["bg","surface","surface-2","surface-field","surface-nav"]) {
    const rendered=families.map(id=>hex(computed(id,mode),role));
    assert.equal(new Set(rendered).size,families.length,"recycled --"+role);
    if(mode==="light") for(const color of rendered)
      assert.ok(distance(color,"#ffffff") >= .035,"paper-white --"+role+": "+color);
  }
  for(const id of families) {
    const c=computed(id,mode), card=hex(c,"surface-card");
    assert.ok(distance(card,hex(c,"bg")) >= .025,id+" card disappears into page");
    assert.ok(distance(card,hex(c,"surface-2")) >= .02,id+" well is painted like card");
    assert.ok(distance(card,hex(c,"surface-field")) >= .015,id+" field is painted like card");
    const stops=[1,2,3,4].map(i=>hex(c,"swatch-"+i));
    assert.ok(stops.includes(hex(c,"nav-selected")),id+" rail lost its source pigment");
  }
});

for (const mode of ["light", "dark"]) for (const id of paletteIds) {
  test(`readable roles and distinguishable controls: ${id}/${mode}`, () => {
    const colors = computed(id, mode);
    const bad = [];
    function meets(inks, grounds, minimum) {
      for (const ink of inks) for (const ground of grounds) {
        const a=hex(colors, ink), b=hex(colors, ground);
        const actual=ratio(a,b);
        if (actual < minimum) bad.push(`--${ink} ${a} / --${ground} ${b}: ${actual.toFixed(2)} < ${minimum}`);
      }
    }
    const surfaces = ["bg","surface","surface-2","surface-field","brand-soft","container-emphasized"];
    // Cards, tabs, sidebar, page subheads, labels, placeholders, table metadata,
    // selected rows, and links across the admin, project, SILS, and UT modules.
    meets(["text","text-2","text-3","brand-text","brand-text-hover"], surfaces, 4.5);
    meets(["text-on-brand"], ["brand","brand-active","brand-hover"], 4.5);
    if (id !== "default") {
      meets(["nav-ink"], ["surface-nav","nav-hover"], 4.5);
      meets(["nav-selected-ink"], ["nav-selected"], 4.5);
      meets(["nav-marker"], ["nav-selected"], 3);
    }
    if (mode === "dark" && id !== "default") meets(["text"], ["palette-depth"], 4.5);
    meets(["text-on-brand"], ["brand-highlight"], 3); // svg logo on the gradient
    meets(["text-on-solid"], ["danger-solid","ok-solid"], 4.5); // toasts / destructive confirms
    meets(["brand-ring","border-strong"], surfaces, 3); // focus / inputs / switches
    // Labels and dots must retain their PASS/FAIL/queued/running meanings
    // independently of the user's choice of accent.
    for (const state of ["ok","warn","danger","run"]) {
      const on = [...surfaces, state+"-soft"];
      meets([state+"-text"], on, 4.5);
      meets([state], [state+"-soft","surface"], 3);
      assert.equal(hex(colors, state+"-text"), hex(computed("default", mode), state+"-text"));
    }
    // ECharts fills / axes; selected and unselected workbench curve lanes.
    const chart = ["surface", "surface-2", "brand-soft"];
    meets(["chart-ok","chart-warn","chart-danger","chart-info","chart-brand","chart-muted","chart-grid",
      "cv-ghost","cv-density","cv-ok-strong", ...Array.from({length:8},(_,i)=>"curve-series-"+(i+1))], chart, 3);
    meets(["chart-axis"], chart, 4.5);
    meets(["text-code","text-code-muted","code-key","code-string","code-number","code-keyword",
      "code-warn","code-error","code-pass","code-fail"], ["surface-code", "surface-code-gutter"], 4.5);
    assert.deepEqual(bad, [], bad.join("\n"));
  });
}
