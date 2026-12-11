// Offline browser regression. Serve the shipped CSS, ECharts and controllers
// to real Edge; only project records and the collaborative peer are synthetic.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, "../../..");
const read = p => fs.readFileSync(path.join(root, p), "utf8");
const template = read("app/templates/lanmatrix/project_tasks.html");
const start = template.indexOf('<div class="curve-tabs"');
const panel = template.slice(start, template.indexOf("</section>", template.indexOf('id="lm-curves-content"', start)) + 10);
const ids = ["progress","review","trend","version"];
const palettes = [...new Set([...read("app/static/css/appearance-palettes.css").matchAll(/\[data-color-theme-preview="([^"]+)"\]/g)].map(m => m[1]))];
const css = ["lanmatrix","design-system","appearance-palettes","renderer-surfaces","lanmatrix-review","lanmatrix-curves"];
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
  check("hidden series legend",t.legend[0].inactiveColor,surf);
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

function editorTemplate(native) {
  return execFileSync(process.env.PYTHON || "python",["-c",[
    "import sys",
    "from jinja2 import Environment, FileSystemLoader, select_autoescape",
    "env=Environment(loader=FileSystemLoader('app/templates'),autoescape=select_autoescape())",
    "env.globals.update(static_asset_url=lambda f: '/static/'+f,url_for=lambda e,**kw:'/'+e)",
    "print(env.get_template('lanmatrix/editor.html').render(config={}, user={'id':1,'username':'fixture'}, project={'id':1,'code':'fixture','project_type':'silver'}, project_id=1, collab_available=True, univer_available=sys.argv[1]=='1', univer_esm_available=False))",
  ].join("\n"), native?"1":"0"],{cwd:root,encoding:"utf8",env:{...process.env,PYTHONIOENCODING:"utf8"}});
}

function editorRecords() {
  const priorities=["高","中","低",""], outcomes=["PASS","FAIL","ERROR","CANCELLED"];
  const rows=priorities.map((priority,i)=>({id:i+1,uuid:"fixture-"+i,version:1,test_id:"T"+i,priority,result:outcomes[i],category:"fixture"}));
  rows[0].test_id="Fixture identifier long enough to be clipped by the adjacent priority field";
  const fields=["test_id","priority","result"].map(field_key=>({field_key,display_name:field_key,is_active:true,data_type:"text"}));
  window.LMApi={getConfig:async()=>({}),getProject:async()=>({project:{code:"fixture",name:"Fixture",status:"active"}}),
    listFields:async()=>({fields}),listItems:async()=>({items:rows,total:rows.length}),listProjectTasks:async()=>({tasks:[]})};
  window.LMCollab={};
  // No production socket. The same callbacks the editor gives to Yjs drive the
  // real roster; rows continue through the REST fixture.
  window.LMCollabController={create:()=>({async start(cb){window.fixturePeerEvent=cb;return false;}})};
}

async function selectAppearance(page,mode,palette) {
  await page.evaluate(([mode,palette])=>{
    document.querySelector('input[name="lm-appearance-mode"][value="'+mode+'"]').click();
    document.querySelector('input[name="lm-appearance-color"][value="'+palette+'"]').click();
  },[mode,palette]);
  await page.waitForFunction(([m,p])=>document.documentElement.dataset.theme===m &&
    document.documentElement.dataset.colorTheme===p && !document.documentElement.classList.contains("lm-appearance-changing"),[mode,palette]);
}

// Page screenshots include the actual transparent canvas plus its CSS backing;
// sampling canvas.getImageData alone returns [0,0,0,0] for unformatted cells.
async function nativeSurfacePixels(page) {
  const points=await page.evaluate(()=>{
    const host=fixtureGrid.host.getBoundingClientRect();
    const canvas=fixtureGrid.host.querySelector('canvas[id^="univer-sheet-main-canvas"]').getBoundingClientRect();
    const cell=(row,col)=>{
      const r=fixtureGrid.cellTooltip.cellHostRect(row,col);
      if(!r) throw Error("missing checkbox-free native fixture cell: "+row+","+col);
      return [host.x+r.left+r.width-9,host.y+r.top+r.height/2];
    };
    const paper=cell(8,2), token=getComputedStyle(document.documentElement);
    return {points:[paper,cell(9,2),cell(10,2),[canvas.x+8,paper[1]],[paper[0],canvas.y+7]],
      field:token.getPropertyValue("--surface-field").trim()||token.getPropertyValue("--surface").trim(),
      chrome:getComputedStyle(fixtureGrid.host.querySelector('[data-u-comp="workbench-layout"]')).backgroundColor};
  });
  const png=await page.screenshot({animations:"disabled"});
  return page.evaluate(async([data,src])=>{
    const img=new Image(); img.src="data:image/png;base64,"+src; await img.decode();
    const g=document.createElement("canvas"); g.width=img.width; g.height=img.height;
    const ctx=g.getContext("2d",{willReadFrequently:true});ctx.drawImage(img,0,0);
    const at=(x,y)=>[...ctx.getImageData(Math.floor(x),Math.floor(y),1,1).data].slice(0,3).join(",");
    const [paper,ink,explicitWhite,indexBand,columnBand]=data.points.map(([x,y])=>at(x,y));
    const rgb=color=>{ctx.fillStyle=color;ctx.fillRect(0,0,1,1);return at(0,0);};
    return {paper,ink,explicitWhite,indexBand,columnBand,field:rgb(data.field),chrome:rgb(data.chrome)};
  },[points,png.toString("base64")]);
}

for(const native of [false,true]) {
  test((native?"Univer":"fallback")+" editor: live peer colors, authored data and readable priority/row labels", async t=>{
    const browser=await chromium.launch({channel:process.env.APPEARANCE_BROWSER||"msedge"});
    t.after(()=>browser.close());
    const page=await browser.newPage({viewport:{width:1120,height:780}});
    const errors=[];
    page.on("pageerror",e=>errors.push(e.message));
    await page.addInitScript(editorRecords);
    const raw=editorTemplate(native);
    const html=raw.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi,"")
      .replace("</head>",'<script src="/static/js/lanmatrix/appearance.js" data-colors="'+palettes.join(" ")+'"></script></head>')
      .replace("</body>",(native?'<script src="/static/vendor/univer/univer.full.umd.js"></script>':"")+
        script("pill")+script("univer_appearance")+script("grid")+'<script>const build=LMGrid.create;LMGrid.create=(opts)=>window.fixtureGrid=build.call(LMGrid,opts)</script>'+
        script("editor")+"</body>");
    await page.route("**/*",route=>{
      const u=new URL(route.request().url());
      if(u.origin!=="http://silver.test") return route.abort();
      if(u.pathname==="/editor") return route.fulfill({contentType:"text/html; charset=utf-8",body:html});
      if(!u.pathname.startsWith("/static/")) return route.fulfill({status:404});
      const asset=path.join(root,"app",u.pathname);
      return fs.existsSync(asset)?route.fulfill({path:asset}):route.fulfill({status:404});
    });
    await page.goto("http://silver.test/editor");
    await page.waitForFunction(()=>window.fixturePeerEvent && (window.fixtureGrid?.items?.length || window.fixtureGrid?.active?.items?.length));
    assert.equal(await page.evaluate(()=>fixtureGrid.engine),native?"univer":"builtin");
    const hues=["#2f80ed","#eb5757","#27ae60","#f2994a","#9b51e0","#00b8d9","#e91e63","#795548"];
    await page.evaluate(colors=>{
      fixturePeerEvent.onStatus("connected");
      fixturePeerEvent.onPresence(colors.map((color,i)=>({name:"User "+i,color,self:i===0,conns:i===0?2:1})));
      fixtureGrid.setRemoteSelections([{key:"2",name:"Cursor",color:"#f2994a",anchor:{id:1,col:0},rowIds:[1],cols:[0,0]}]);
    },hues);
    const cursor=native?".lm-univer-peer-label":".lm-collab-cursor-tag";
    try { await page.locator(cursor).waitFor({timeout:6500}); }
    catch(e) { throw Error(e.message+"; editor errors "+errors.join(";")+"; "+JSON.stringify(await page.evaluate(()=>({
      grid:fixtureGrid.engine, size:document.querySelector("#lm-grid-host").getBoundingClientRect().toJSON(),
      activeRows:fixtureGrid.active?.items.length, peers:fixtureGrid.overlay?.selections?.length,
      projection:!!fixtureGrid.overlay?.getProjector?.(), overlay:fixtureGrid.overlay?.layer?.childElementCount,
      layerConnected:fixtureGrid.overlay?.layer?.isConnected,
      children:[...(fixtureGrid.overlay?.layer?.children || [])].map(e=>[e.className,e.textContent,e.getBoundingClientRect().toJSON()])
    })))); }
    if(native) {
      await page.evaluate(()=>{
        const wb=fixtureGrid.univerAPI.getActiveWorkbook(), cell=wb.getActiveSheet().getRange(28,3);
        // Off-selection sample cells inside the visible viewport. An explicit
        // white must not be treated as an unformatted/transparent cell.
        wb.getActiveSheet().getRange(9,2).setBackgroundColor("#678942");
        wb.getActiveSheet().getRange(10,2).setBackgroundColor("#ffffff");
        cell.setNumberFormat("@");cell.setValue({v:"001",t:4});cell.setFontColor("#163b57");cell.setBackgroundColor("#f1dcba");
        // Comparing the *cell*, not UI state (native light vs dark is expected).
        window.evidence=()=>{const s=wb.save();
          return JSON.stringify({styles:s.styles,sheets:s.sheetOrder.map(key=>s.sheets[key].cellData)});};
      });
      await page.waitForFunction(()=>!!window.fixtureGrid?.cellTooltip,undefined,{timeout:6000});
      const point=await page.evaluate(()=>{
        const pos=fixtureGrid.cellTooltip.cellHostRect(1,0), host=fixtureGrid.host.getBoundingClientRect();
        return {x:host.x+pos.left+pos.width/2,y:host.y+pos.top+pos.height/2};
      });
      await page.mouse.move(point.x,point.y);
      await page.locator(".lm-cell-tooltip").waitFor({timeout:5000});
      assert.match(await page.locator(".lm-cell-tooltip").innerText(),/Fixture identifier/);
    } else {
      await page.locator("#lm-run-selected").click();
      await page.locator("#lm-queue-priority").selectOption("all");
      assert.equal(await page.locator(".lm-queue-prio").count(),4);
      // Close through the keyboard (do not submit an enqueue action).
      await page.keyboard.press("Escape");
    }
    const before=native?await page.evaluate(()=>evidence()):null;
    if(native) {assert.match(before,/001/);assert.match(before,/163b57/i);assert.match(before,/f1dcba/i);}
    let worst=Infinity, n=0;
    const byMode=new Map(), papers=new Map(), bands=new Map();
    if(native) for(const mode of ["light","dark"]) {
      await selectAppearance(page,mode,"default"); byMode.set(mode,await nativeSurfacePixels(page));
    }
    if(native) {
      // Catch the native React class lag, not just the eventual settled state:
      // the font-size input has independently transitioning ink and paper.
      await selectAppearance(page,"dark","yunagi");
      const frames=await page.evaluate(async()=>{
        document.querySelector('input[name="lm-appearance-mode"][value="light"]').click();
        document.querySelector('input[name="lm-appearance-color"][value="default"]').click();
        await Promise.resolve(); // app's appearance MutationObserver
        const work=fixtureGrid.host.querySelector('[data-u-comp="workbench-layout"]');
        const roles=['[data-u-comp="headerbar"] input.univer-w-full','[data-u-comp="slide-tab-item"] span.univer-truncate'];
        const canvas=document.createElement("canvas"), ctx=canvas.getContext("2d",{willReadFrequently:true});
        const lum=()=>[...ctx.getImageData(0,0,1,1).data].slice(0,3)
          .map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
        const out=[];
        for(let n=0;n<8;n++){
          if(n) await new Promise(requestAnimationFrame);
          const dark=[document.documentElement,work].map(el=>el.classList.contains("univer-dark"));
          for(const role of roles){
            // Radix can mount an opacity:0 duplicate to measure toolbar width.
            // A hidden copy says nothing about the ink the user actually sees.
            const el=[...work.querySelectorAll(role)].find(node=>{
              const box=node.getBoundingClientRect();
              if(!box.width||!box.height||box.right<=0||box.bottom<=0||box.left>=innerWidth||box.top>=innerHeight) return false;
              for(let e=node;e;e=e.parentElement){
                const style=getComputedStyle(e);
                if(style.visibility!=="visible"||Number(style.opacity)===0) return false;
              }
              return true;
            }), stack=[];
            if(!el) throw Error("missing visible native control "+role);
            for(let e=el;e;e=e.parentElement) stack.push(e);
            ctx.fillStyle="#fff";ctx.fillRect(0,0,1,1);
            for(const e of stack.reverse()){ctx.fillStyle=getComputedStyle(e).backgroundColor;ctx.fillRect(0,0,1,1);}
            const bg=lum();ctx.fillStyle=getComputedStyle(el).color;ctx.fillRect(0,0,1,1);const fg=lum();
            out.push({dark,role,n,ratio:(Math.max(bg,fg)+.05)/(Math.min(bg,fg)+.05)});
          }
        }
        return out;
      });
      for(const f of frames){assert.deepEqual(f.dark,[false,false],"native dark class outlived light-mode turn");assert.ok(f.ratio>=4.5,f.role+" frame "+f.n+": "+f.ratio);}
    }
    for(const mode of ["light","dark"]) for(const palette of palettes) {
      const samples=await page.evaluate(async ([mode,palette,cursor,native])=>{
        document.querySelector('input[name="lm-appearance-mode"][value="'+mode+'"]').click();
        document.querySelector('input[name="lm-appearance-color"][value="'+palette+'"]').click();
        const r=document.documentElement;
        if (r.dataset.theme!==mode || r.dataset.colorTheme!==palette) throw Error("appearance did not change");
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        const g=document.createElement("canvas").getContext("2d",{willReadFrequently:true});
        function lum(c){g.fillStyle=c;g.fillRect(0,0,1,1);const v=[...g.getImageData(0,0,1,1).data].slice(0,3)
          .map(c=>c/255).map(c=>c<=.04045?c/12.92:((c+.055)/1.055)**2.4);return .2126*v[0]+.7152*v[1]+.0722*v[2];}
        const ratio=(a,b)=>(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
        const pairs=[...document.querySelectorAll(".lm-collab-avatar,.lm-collab-avatar-badge,"+cursor+",.lm-queue-prio,.lm-cell-tooltip")].map(el=>{
          const s=getComputedStyle(el);return [el.className,ratio(lum(s.color),lum(s.backgroundColor))];
        });
        if(!native) for(const row of document.querySelectorAll("#lm-grid-host tbody tr[data-id]")) {
          const cell=row.querySelector(".lm-cell"); if(cell) {
            const bg=getComputedStyle(row).backgroundColor, fg=getComputedStyle(cell).color;
            pairs.push(["result row "+fg+" on "+bg,ratio(lum(fg),lum(bg))]);
          }
        }
        return pairs;
      },[mode,palette,cursor,native]);
      assert.ok(samples.length>=(native?11:14));
      for(const [role,ratio] of samples) {assert.ok(ratio>=4.5,mode+"/"+palette+" "+role+" "+ratio);n++;worst=Math.min(worst,ratio);}
      if(native) {
        assert.equal(await page.evaluate(()=>evidence()),before,"no serialized workbook styling changes");
        const px=await nativeSurfacePixels(page);
        if(palette==="default") {
          assert.deepEqual(px,byMode.get(mode),mode+" original Indigo restored");
          papers.set(mode,new Set()); bands.set(mode,new Set());
          if(mode==="light") {
            assert.equal(px.paper,"255,255,255");
            assert.equal(px.ink,"103,137,66");
            assert.equal(px.explicitWhite,"255,255,255");
          }
        } else {
          assert.equal(px.paper,px.field,mode+"/"+palette+" actual unformatted worksheet pixels");
          papers.get(mode).add(px.paper);bands.get(mode).add(px.indexBand);
          assert.notEqual(px.chrome,byMode.get(mode).chrome,mode+"/"+palette+" workbench chrome");
          for(const key of ["ink","explicitWhite"]) assert.equal(px[key],byMode.get(mode)[key],mode+"/"+palette+" authored "+key);
        }
      }
    }
    assert.deepEqual(errors,[]);
    if(native) for(const m of ["light","dark"]) {
      await selectAppearance(page,m,"sakura"); await nativeSurfacePixels(page);
      await selectAppearance(page,m,"default");
      assert.deepEqual(await nativeSurfacePixels(page),byMode.get(m),m+" returning to Indigo must restore native row AND column headers");
      assert.equal(await page.evaluate(()=>evidence()),before,"palette round trip leaves every cell and style unchanged");
      assert.equal(papers.get(m).size,8,m+" named palettes actually paint eight distinct sheet backgrounds");
      assert.equal(bands.get(m).size,8,m+" native row-index bands also track the palette");
    }
    if(native) {
      for(const media of [{forcedColors:"active",media:"screen"},{forcedColors:"none",media:"print"}]) {
        await page.emulateMedia(media); let first;
        for(const p of ["sakura","yuzu"]) {
          await selectAppearance(page,"light",p);
          const color=await page.locator('[data-u-comp="workbench-layout"] [data-range-selector]').first()
            .evaluate(el=>getComputedStyle(el).backgroundColor);
          if(first===undefined) first=color; else assert.equal(color,first,"print/forced canvas paper is palette-independent");
        }
        assert.equal(await page.evaluate(()=>evidence()),before,"print/forced colors leave workbook untouched");
      }
    }
    t.diagnostic(n+" measured text/background pairs, minimum "+worst.toFixed(3)+":1");
  });
}

test("shipped SBS TextMate editor keeps syntax, active line and gutter readable without editing its contents", async t=>{
  const browser=await chromium.launch({channel:process.env.APPEARANCE_BROWSER||"msedge"});
  t.after(()=>browser.close());
  const page=await browser.newPage({reducedMotion:"reduce"});
  const html=editorTemplate(false).replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi,"")
    .replace("</head>",'<script src="/static/js/lanmatrix/appearance.js" data-colors="'+palettes.join(" ")+'"></script></head>')
    .replace(/(<main\b[^>]*>)[\s\S]*?(<\/main>)/,'$1<div id="source" class="lm-sbs-editor" style="height:360px"></div>$2')
    .replace("</body>",'<script src="/static/vendor/sbs/sbs-editor.umd.js"></script></body>');
  await page.route("**/*",route=>{
    const u=new URL(route.request().url()); if(u.origin!=="http://silver.test") return route.abort();
    if(u.pathname.startsWith("/static/")) return route.fulfill({path:path.join(root,"app",u.pathname)});
    return route.fulfill({contentType:"text/html; charset=utf-8",body:html});
  });
  await page.goto("http://silver.test/source-fixture");
  const source='// fixture\n#define LIMIT 20\nif (g_input != NULL) {\n  return "example";\n}\n';
  await page.evaluate(async doc=>{
    window.sbs=await LMSbsEditor.mount({container:document.querySelector("#source"),doc,
      wasmUrl:"/static/vendor/sbs/onig.wasm",grammarUrl:"/static/vendor/sbs/sbsV202403.tmLanguage.json"});
    sbs.focus();
  },source);
  await page.locator(".cm-activeLine .tm-comment").first().waitFor();
  await page.keyboard.press("Control+f");
  await page.locator(".cm-search input.cm-textfield").first().waitFor();
  let total=0,worst=Infinity;
  for(const mode of ["light","dark"]) for(const palette of palettes){
    await selectAppearance(page,mode,palette);
    const records=await page.evaluate(async ([mode,palette])=>{
      const doc=document.documentElement;
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      const g=document.createElement("canvas").getContext("2d",{willReadFrequently:true});
      function lum(rgb){const x=rgb.map(c=>c/255).map(c=>c<=.04045?c/12.92:((c+.055)/1.055)**2.4);
        return x[0]*.2126+x[1]*.7152+x[2]*.0722;}
      const ratio=(a,b)=>(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
      function pixel(){return [...g.getImageData(0,0,1,1).data].slice(0,3);}
      const editor=document.querySelector(".cm-editor"), styles=getComputedStyle(doc);
      function cssRGB(c){g.fillStyle=c;g.fillRect(0,0,1,1);return pixel().join(",");}
      if(palette!=="default") for(const [selector,token,fallback] of [
        [".cm-panels","--surface-2"],[".cm-panel .cm-textfield","--surface-field","--surface"],[".cm-panel .cm-button","--surface"]
      ]) {
        const actual=editor.querySelector(selector);if(!actual) throw Error("missing visible SBS Find UI: "+selector);
        const swatch=styles.getPropertyValue(token).trim() || styles.getPropertyValue(fallback).trim();
        if (cssRGB(getComputedStyle(actual).backgroundColor)!==cssRGB(swatch)) throw Error(mode+"/"+palette+" "+selector+" "+getComputedStyle(actual).backgroundColor+" != "+swatch);
      }
      return [...document.querySelectorAll('.cm-content [class^="tm-"],.cm-lineNumbers .cm-gutterElement,.cm-panel input.cm-textfield,.cm-panel button.cm-button')].filter(el=>el.innerText.trim()).map(el=>{
        const ancestors=[];for(let e=el;e;e=e.parentElement)ancestors.push(e);
        g.fillStyle="#fff";g.fillRect(0,0,1,1);
        for(const e of ancestors.reverse()){g.fillStyle=getComputedStyle(e).backgroundColor;g.fillRect(0,0,1,1);}
        const bg=lum(pixel());g.fillStyle=getComputedStyle(el).color;g.fillRect(0,0,1,1);
        return [el.className,ratio(lum(pixel()),bg)];
      });
    },[mode,palette]);
    assert.ok(records.length>=8 && new Set(records.map(x=>x[0])).size>=5,"real grammar tokens and gutter required");
    for(const [role,r] of records){assert.ok(r>=4.5,mode+"/"+palette+" "+role+" "+r);worst=Math.min(worst,r);total++;}
    assert.equal(await page.evaluate(()=>sbs.getValue()),source);
  }
  t.diagnostic(total+" rendered token/gutter pairs; minimum "+worst.toFixed(3)+":1");
});
