/* Product guard, not a WCAG formula: large application surfaces have to change
 * perceptibly as well as maintaining foreground contrast. Input is real browser
 * paint (CSS colors composited through ancestors), not the preset/token table. */
const rules = {
  page: '.login-main, #lm-app > .main',
  nav: '.side',
  panel: '.tablecard, .panel, .ctrl-card, .lm-chart-card, .mcard, .login-card, #lm-project-rows > *, .lm-card, .addbar, .kpi-tile, .kpi',
  card: '#lm-project-rows > *, #lm-model-rows .mcard, #lm-member-rows .mcard, .lm-chart-card, .kpi-tile',
  field: '.search input, input:not([type]), input:is([type=text],[type=password],[type=search],[type=email],[type=url],[type=number]), select, textarea',
  'table-head': 'table.dt thead th',
  'table-body': 'table.dt tbody td',
  selection: '#lm-h-rows tr:has(input:checked) td:first-child, .ut-policy-list .ut-check-option:has(input:checked), #ut-d-attempts tr.is-shown td:first-child, #lm-appearance:popover-open .lm-appearance-palette:has(input:checked)',
  popup: 'dialog[open] .dialog-form, dialog[open] .lm-modal-panel, dialog[open] .lm-steps-drawer-card, dialog[open] .lm-card, .lm-notif-pop, dialog[open], #lm-appearance:popover-open',
  editor: '.lm-grid-host, .lm-sbs-editor .cm-editor',
};
function requiredRoles(scene, width) {
  const modal = /(?:-create|-imports|-steps|-sbs|-toolchain|-csv-editor|-csv-preview|-paths)$/.test(scene);
  const roles = modal || scene==='appearance-picker' ? ['popup'] : ['page'];
  if (['login','register','password','project-create','unit_test-paths'].includes(scene)) roles.push('field');
  if (scene==='project-list') roles.push('card','field');
  if (width>=1280 && ['workspace-selected','unit_test-mcdc','unit_test-job','appearance-picker'].includes(scene)) roles.push('selection');
  if (scene==='notifications') roles.push('popup');
  if (scene.endsWith('-dashboard') || scene.endsWith('-members') || scene.endsWith('-models')) roles.push('card');
  if (scene.endsWith('-tasks') || scene.endsWith('-audit') || scene.endsWith('-cases')) roles.push('table-head','table-body');
  if (scene.endsWith('-matrix') || scene.endsWith('-sbs')) roles.push('editor');
  if (scene==='project-list' && width>=1024) roles.push('nav');
  return roles;
}
// Conversion from sRGB to OKLab. Euclidean distance intentionally uses the
// 0..1 scale, and should not be mistaken for a universal perception standard.
function lab(rgb) {
  const [r,g,b]=rgb.split(',').map(n=>Number(n)/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);
  const l=Math.cbrt(.4122214708*r+.5363325363*g+.0514459929*b);
  const m=Math.cbrt(.2119034982*r+.6806995451*g+.1073969566*b);
  const s=Math.cbrt(.0883024619*r+.2817188376*g+.6299787005*b);
  return [.2104542553*l+.793617785*m-.0040720468*s,
    1.9779984951*l-2.428592205*m+.4505937099*s,
    .0259040371*l+.7827717662*m-.808675766*s];
}
function distance(a,b) {
  const x=lab(a),y=lab(b);return Math.hypot(...x.map((v,i)=>v-y[i]));
}
// Four supplied pigments per reference, independent of the theme implementation.
// Light reference pages may blend pigments but navigation and material surfaces
// must not collapse to the same swatch (or a generic tint unrelated to the art).
const reference={
  gofun:['f4efe1','d8d6c8','aab3af','d8dcd7'], yuzu:['505638','b5b953','f0dd70','f3edc4'],
  tetsusabi:['323b42','6c8285','b37f6a','e4c5aa'], sakura:['f5ebe2','ecc3c1','d796a5','b6a6bc'],
  aotake:['285850','529a76','a6c99a','e4e2b7'], ayame:['e3dcec','b3a4d7','8062aa','432e61'],
  asagi:['e3eee4','97d2ce','4f959e','284a5c'], yunagi:['c7bed0','f5ac83','785b7b','212742'],
};
const toRGB=h=>h.match(/../g).map(x=>parseInt(x,16)).join(',');
function checkSurface({scene,width,mode,palette,surfaces,surfacePaints},errors) {
  for(const role of requiredRoles(scene,width)) if(!surfaces[role])
    errors['surface missing '+role]={role,scene};
  if(scene==='workspace-selected' && surfaces.selection && surfaces['table-head'] && surfaces.panel){
    const row=surfaces.selection.rgb;
    if(distance(row,surfaces['table-head'].rgb)<.02 || distance(row,surfaces.panel.rgb)<.04)
      errors['indistinct selected row']={row,head:surfaces['table-head'].rgb,panel:surfaces.panel.rgb};
  }
  if(palette==='default') return; // Preserve the default Indigo design.
  if(scene==='project-list' && mode==='light' && width>=1024 && surfaces.card && surfaces.nav){
    const anchors=reference[palette].map(toRGB);
    const closest=rgb=>anchors.map((a,i)=>({i,d:distance(rgb,a)})).sort((a,b)=>a.d-b.d)[0];
    const card=closest(surfaces.card.rgb),nav=closest(surfaces.nav.rgb);
    if(card.i===nav.i || card.d>.17 || nav.d>.12 || distance(surfaces.card.rgb,surfaces.nav.rgb)<.065)
      errors['surface reference roles']={card,nav,surfaces};
  }
  if(scene==='project-list' && surfaces.card && surfaces.page && distance(surfaces.card.rgb,surfaces.page.rgb)<.012)
    errors['surface flat hierarchy']={page:surfaces.page,card:surfaces.card};
  // Inspect every visible matching component, not only the first card in a list.
  for (const [role,paints] of Object.entries(surfacePaints || {})) for (const sample of paints) {
    if(mode==='light' && distance(sample.rgb,'255,255,255')<.035)
      errors['surface paper '+role]={...sample,deltaToWhite:+distance(sample.rgb,'255,255,255').toFixed(4),min:.035};
    if(mode==='dark' && lab(sample.rgb)[0]>.74)
      errors['surface light leak '+role]=sample;
  }
}
// A globally tinted stylesheet (same green everywhere) must not pass. Per role,
// compare the same real element in the same scene, mode and viewport. Distinct
// hues may intentionally share a layer, so require diversity rather than
// requiring every single pair of cards to be far apart.
function checkPaletteGroup(records) {
  const named=records.filter(r=>r.palette!=='default'),issues={};
  if(named.length!==8) return issues; // A filtered smoke run cannot claim full palette diversity.
  const roles=new Set(named.flatMap(r=>Object.keys(r.surfaces)));
  for(const role of roles) {
    const rows=named.map(r=>[r.palette,r.surfaces[role]?.rgb]).filter(([,rgb])=>rgb);
    if(rows.length!==8) {issues['surface missing across themes '+role]={rows};continue;}
    const distinct=new Set(rows.map(([,rgb])=>rgb));
    const spread=Math.max(...rows.flatMap(([,a])=>rows.map(([,b])=>distance(a,b))));
    if(distinct.size<6 || spread<.065)
      issues['surface palette diversity '+role]={colors:Object.fromEntries(rows),spread:+spread.toFixed(4),unique:distinct.size};
  }
  return issues;
}
module.exports={rules,checkSurface,checkPaletteGroup,distance};
