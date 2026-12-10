// Offline browser regression. Serve the shipped CSS, ECharts and controllers
// to real Edge; only project records and the collaborative peer are synthetic.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, "../../..");
const read = p => fs.readFileSync(path.join(root, p), "utf8");
const template = read("app/templates/lanmatrix/project_tasks.html");
const start = template.indexOf('<div class="curve-tabs"');
const panel = template.slice(start, template.indexOf("</section>", template.indexOf('id="lm-curves-content"', start)) + 10);
const ids = ["progress","review","trend","version"];
const palettes = [...new Set([...read("app/static/css/appearance-palettes.css").matchAll(/\[data-color-theme-preview="([^"]+)"\]/g)].map(m => m[1]))];
const css = ["lanmatrix","design-system","appearance-palettes","lanmatrix-review","lanmatrix-curves"];
const styles = css.map(n => '<link rel="stylesheet" href="/static/css/'+n+'.css">').join("");
const script = n => '<script src="/static/js/lanmatrix/'+n+'.js"></script>';

function records() {
  const context = { revision:"fixture", rows:100, domain:[0,10], sample_interval:.1, attempts:[1],
    task:{run:1, current_run:1, test_id:"example"}, limits:{lanes:8},
    columns:[{id:"c1",name:"example",index:1,kind:"analog",changes:2,min:0,max:2,initial:0}],
    dictionary:{source:"procedure", signals:{example:{name:"Example", roles:["check"], labels:{}}}},
    judge:{available:true, verdict:"FAIL", steps:[{step:1,start:0,end:5,result:"PASS",checks:[]},{step:2,start:5,end:10,result:"FAIL",checks:[]}]},
  };
  window.LMApi = {
    projectDashboard:async () => ({
      summary:{total:10,planned:10,passed:3,failed:1,errored:1,untestable:1,not_run:4,executed_pct:60},
      review:{pending:1,approved:1,rejected:1}, trend:{dates:["A","B"],cumulative:[2,6],daily:[1,4]},
      by_version:{versions:["1"],series:{pass:[3],fail:[1],error:[1],untestable:[1],cancelled:[1]}},
    }),
    listProjectTasks:async () => ({tasks:[]}), curveViews:async () => ({views:[]}),
    taskCurvesUrl:() => "#fixture", taskCurves:async (_pid,_task,part) => {
      if (!part) return context;
      if (part === "/series") return {series:[{id:"c1",mode:"exact",points:[[0,0],[5,2],[10,1]]}]};
      if (part === "/values") return {values:{c1:1}};
      if (part === "/events") return {events:[],total:0};
      throw Error("unexpected curve request: " + part);
    },
  };
}

// Measure colors the browser actually resolved (and painted to Canvas), not
// a second copy of the palette. No parsing of hex/color()/color-mix() needed.
function inspect() {
  const issues = [], mins={text:Infinity,mark:Infinity}, counts={text:0,mark:0};
  const g=document.createElement("canvas").getContext("2d",{willReadFrequently:true});
  function sample(color) {
    g.fillStyle="#fff"; g.fillRect(0,0,1,1);
    g.fillStyle=color; g.fillRect(0,0,1,1);
    return [...g.getImageData(0,0,1,1).data].slice(0,3);
  }
  function lum(color) {
    const n=sample(color).map(x=>x/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
    return n[0]*.2126+n[1]*.7152+n[2]*.0722;
  }
  function check(label,fg,bg,kind="text") {
    const a=lum(fg),b=lum(bg), r=(Math.max(a,b)+.05)/(Math.min(a,b)+.05), threshold=kind==="text"?4.5:3;
    mins[kind]=Math.min(mins[kind],r); counts[kind]++;
    if (!fg || !bg || r<threshold) issues.push(label+": "+fg+" / "+bg+" = "+r.toFixed(3));
  }
  function same(label,a,b) { if (sample(a).join()!==sample(b).join()) issues.push(label+": "+a+" != "+b); }
  const el=id=>document.getElementById(id);
  const surf=getComputedStyle(document.documentElement).getPropertyValue("--surface");
  const chart=type=>echarts.getInstanceByDom(el("lm-chart-"+type)).getOption();
  const t=chart("trend"), prog=chart("progress"), rev=chart("review"), v=chart("version");
  const palette=LMCharts.palette();
  same("live chart series",t.series[0].lineStyle.color,palette.brand);
  same("live chart surface",t.tooltip[0].backgroundColor,palette.surface);
  if (t.legend[0].selected["当日实施"]!==false) issues.push("lost hidden legend series");
  check("trend line",t.series[0].lineStyle.color,surf,"mark"); check("trend bar",t.series[1].itemStyle.color,surf,"mark");
  if ((t.series[1].itemStyle.opacity??1)!==1) issues.push("trend bars washed out");
  check("axis label",t.xAxis[0].axisLabel.color,surf); check("legend",t.legend[0].textStyle.color,surf);
  check("ring sublabel",prog.series[0].label.rich.b.color,surf);
  for(const d of prog.series[0].data) check("pie "+d.name,d.itemStyle.color,surf,"mark");
  for(const d of rev.series[0].data) check("review bar",d.itemStyle.color,surf,"mark");
  for(const d of v.series) check("version "+d.name,d.itemStyle.color,surf,"mark");
  const m=window.drawn, c=el("cv-canvas"), th=m.theme, lane=m.lanes[0];
  const sw=getComputedStyle(document.querySelector(".cv-item.on .cv-sw")).backgroundColor;
  same("picker swatch",sw,lane.color);
  const px=c.getContext("2d").getImageData(m.labelW-2,lane.y+10,1,1).data; // context DPR=1
  if (sample(lane.color).some((n,i)=>Math.abs(n-px[i])>1)) issues.push("stale waveform pixels");
  check("waveform",lane.color,lane.selected?th.brandSoft:th.surface,"mark");
  const painter=LMCurveRender.svgPainter(m.width,m.height,g);
  LMCurveRender.render(painter,m);
  const svg=new DOMParser().parseFromString(painter.done(),"image/svg+xml");
  const label=value=>[...svg.querySelectorAll("text")].find(n=>n.textContent===value)?.getAttribute("fill");
  for(const [labelText,bg] of [["S1",th.okSoft],["S2",th.dangerSoft],["A",th.surface2],["B",th.surface2],["Example",lane.selected?th.brandSoft:th.surface]]) {
    check("SVG/canvas "+labelText,label(labelText),bg);
  }
  const outline=getComputedStyle(c);
  if (!c.matches(":focus-visible") || outline.outlineStyle==="none") issues.push("canvas keyboard focus invisible");
  check("canvas focus",outline.outlineColor,th.surface,"mark");
  if (!svg.querySelector('polyline[stroke="'+lane.color+'"]')) issues.push("missing waveform in SVG");
  // The fallback grid is real, including the peer anchor and degradation notice.
  for(const node of document.querySelectorAll(".lm-grid-degrade,.lm-collab-cursor-tag")) {
    const s=getComputedStyle(node); check(node.className,s.color,s.backgroundColor);
  }
  return {issues,mins,counts};
}

test("dashboard, waveform, SVG, keyboard focus and live peer labels survive all 18 appearances", async t=>{
  const browser=await chromium.launch({channel:process.env.APPEARANCE_BROWSER||"msedge"});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:1200,height:900},deviceScaleFactor:1});
  const errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.addInitScript(records);
  await page.route("**/*",route=>{
    const u=new URL(route.request().url());
    if(u.origin!=="http://silver.test") return route.abort();
    if (u.pathname.startsWith("/static/")) return route.fulfill({path:path.join(root,"app",u.pathname)});
    const html='<!doctype html><html lang="zh-CN" data-theme="light" data-color-theme="default"><head>'+styles+
      '<style>.fixture-chart{width:460px;height:230px}.lm-dash{display:grid;grid-template-columns:1fr 1fr}</style></head><body>'+
      '<div class="lm-dash" data-project="1">'+ids.map(n=>'<div class="fixture-chart" id="lm-chart-'+n+'"></div>').join("")+'</div>'+
      panel+'<div id="fallback"></div><script src="/static/vendor/charts/echarts.min.js"></script>'+script("charts_theme")+script("dashboard")+
      script("curve_render")+'<script>const render=LMCurveRender.render; LMCurveRender.render=(p,m)=>{window.drawn=m;return render(p,m)}</script>'+
      script("task_curves")+script("grid")+'</body></html>';
    return route.fulfill({contentType:"text/html; charset=utf-8",body:html});
  });
  await page.goto("http://silver.test/module-fixture");
  await page.evaluate(()=>{
    echarts.getInstanceByDom(document.querySelector("#lm-chart-trend")).dispatchAction({type:"legendUnSelect",name:"当日实施"});
    const grid=LMGrid.create({host:document.querySelector("#fallback"),fields:[{field_key:"code",field_name:"Code",is_visible:true}]});
    grid.setData([{id:1,code:"001",version:1}]);
    grid.setRemoteSelections([{key:"1",name:"Example peer",color:"#f2994a",anchor:{id:1,col:0},rowIds:[1],cols:[0,0]}]);
    document.dispatchEvent(new CustomEvent("lm-task-open",{detail:{projectId:1,taskKey:"fixture"}}));
  });
  await page.locator("#lm-result-tab").focus(); await page.keyboard.press("ArrowRight");
  await page.waitForFunction(()=>window.drawn?.lanes[0]?.series?.points?.length);
  const canvas=page.locator("#cv-canvas");
  const w=await canvas.evaluate(el=>el.clientWidth);
  await canvas.click({position:{x:Math.floor(w*.7),y:75}});
  await canvas.click({position:{x:Math.floor(w*.8),y:75},modifiers:["Shift"]});
  await page.keyboard.press("ArrowRight"); // keyboard focus, not a painted mouse outline
  await page.waitForFunction(()=>window.drawn?.cursors.b!=null && window.drawn?.cursors.a!=null);
  const minima={text:Infinity,mark:Infinity}, counts={text:0,mark:0};
  assert.equal(palettes.length,9);
  for(const mode of ["light","dark"]) for(const color of palettes) {
    await page.evaluate(async ([m,c])=>{
      const r=document.documentElement;
      if(r.dataset.theme!==m) r.dataset.theme=m;
      if(r.dataset.colorTheme!==c) r.dataset.colorTheme=c;
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    },[mode,color]);
    const out=await page.evaluate(inspect);
    assert.deepEqual(out.issues,[],mode+"/"+color+" "+out.issues.join(", "));
    for(const k of ["text","mark"]) {minima[k]=Math.min(minima[k],out.mins[k]);counts[k]+=out.counts[k];}
  }
  assert.deepEqual(errors,[]);
  t.diagnostic("18 actual appearances; "+JSON.stringify(counts)+"; minimum ratios "+JSON.stringify(minima));
});
