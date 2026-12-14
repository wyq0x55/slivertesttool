// Isolated real-Flask/Chromium UI gate. See appearance-routes.md for commands and scope.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require('playwright');
const inspect = require('./appearance-route-inspect.cjs');
const textGradientAudit = require('./appearance-text-gradients.cjs');
const {rules,checkSurface,checkPaletteGroup} = require('./appearance-surface-gate.cjs');
const root = path.resolve(__dirname, '../../..');
const delay = ms => new Promise(resolve=>setTimeout(resolve,ms));

function inventory(projects) {
  const pages = [];
  const add = (name, template, route, ready, actions=[]) => pages.push({name,template,route:'/lanmatrix/'+route,ready,actions});
  add('login','login','login','#lm-login-form');
  add('register','register','register','form');
  add('password','password','password','form');
  add('tokens','tokens','tokens','main button');
  add('workspace','home','home','#lm-home-body');
  add('workspace-selected','home','home','.lm-task-batch',['#lm-h-check-all']);
  add('workspace-review','home','home','#lm-pane-reviews',['#lm-tab-reviews']);
  add('workspace-projects','home','home','#lm-pane-projects',['#lm-tab-projects']);
  add('project-list','projects','projects','#lm-project-rows > *');
  add('appearance-picker','projects','projects','#lm-appearance:popover-open',['#lm-appearance-trigger']);
  add('project-create','projects','projects','dialog[open]',['#lm-new-project']);
  for(const tab of ['users','tasks','ai','license'])
    add('admin-'+tab,'admin','admin','[data-pane="'+tab+'"]',['#lm-admin-tab-'+tab]);
  add('database-admin','admin_db','admin/db','#lm-db-tablenav li');
  add('database-table','admin_db','admin/db','#lm-db-grid-head th',['.lm-db-tnav-btn[data-t="lm_projects"]']);
  add('database-sql','admin_db','admin/db','#lm-db-sql',['#lm-db-tab-sql']);
  const project = (kind,name,template,suffix,ready,actions=[])=>add(kind+'-'+name,template,
    'projects/'+projects[kind]+suffix,ready,actions);
  for(const kind of Object.keys(projects)) {
    project(kind,'dashboard','dashboard','/dashboard','#lm-dash-kpi > *');
    project(kind,'members','members','/members','#lm-member-rows .mcard');
    project(kind,'audit','audit','/audit','#lm-audit-rows tr:has(td + td)');
    if(kind==='unit_test') {
      project(kind,'cases','ut_pipeline','/ut','#ut-rows tr:has(input)');
      project(kind,'unrun','ut_pipeline','/ut','#ut-rows tr:has(input)',['#ut-filter [data-filter="none"]']);
      project(kind,'tasks','ut_tasks','/tasks','#ut-rows tr:has(input)');
      const reviewJob = '#ut-rows tr:has(.st-pending) a[data-job]';
      const revision = '#ut-d-revision-forms > summary';
      project(kind,'job','ut_tasks','/tasks','#ut-d-attempts tr[data-attempt]',[reviewJob]);
      project(kind,'stages','ut_tasks','/tasks','#ut-d-progress-steps li',[reviewJob,'#ut-stage-details > summary']);
      project(kind,'revision','ut_tasks','/tasks','#ut-d-revision-note',[reviewJob,revision]);
      project(kind,'csv-preview','ut_tasks','/tasks','#lm-steps-dialog[open] #lm-steps-body canvas',[reviewJob,'#ut-d-preview']);
      project(kind,'csv-editor','ut_tasks','/tasks','#lm-steps-dialog[open] #lm-steps-body canvas',[reviewJob,revision,'#ut-d-edit-sheet']);
      project(kind,'progress','ut_tasks','/tasks','#ut-d-progress-steps [aria-current="step"]',['#ut-rows tr:has(.st-running) a[data-job]']);
      project(kind,'batch','ut_tasks','/tasks?batch=1','#ut-batch-info');
      project(kind,'toolchain','ut_tasks','/tasks','#ut-cfg-dialog[open] #ut-cfg-toolchain-profile:enabled',['#ut-cfg-open']);
      project(kind,'paths','ut_tasks','/tasks','#ut-cfg-host-clang:enabled',['#ut-cfg-open','#ut-cfg-paths > summary']);
      project(kind,'binding','ut_binding','/settings/binding','#ut-draft-state.is-unbound');
      project(kind,'mcdc','ut_binding','/settings/binding','#ut-m-test_policy-combination_group:enabled',['#ut-m-test_policy-mcdc']);
      project(kind,'advanced','ut_binding','/settings/binding','#ut-draft-state.is-unbound',['#ut-settings-advanced > summary']);
      project(kind,'rules','ut_binding','/settings/binding','#ut-rule-catalog dt',['.ut-rules > summary']);
      project(kind,'manifest','ut_binding','/settings/binding','#ut-manifest-json:enabled',['#ut-settings-advanced > summary','#ut-manifest-advanced > summary']);
      continue;
    }
    project(kind,'matrix','editor','','#lm-grid-host canvas');
    project(kind,'imports','editor','','#lm-import-dialog[open]',['@import']);
    project(kind,'tasks','project_tasks','/tasks','.lm-task-steps');
    project(kind,'steps','project_tasks','/tasks','#lm-steps-dialog[open] #lm-steps-body canvas',['.lm-task-steps']);
    project(kind,'models','models','/models','#lm-model-rows .mcard');
    project(kind,'upload','model_upload','/models/upload','input[type=file]');
    project(kind,'fields','fields','/fields','#lm-fields-rows tr');
    project(kind,'execution','exec_config','/exec','#lm-clean-room-toggle');
    project(kind,'ai-drafts','ai_drafts','/ai','#lm-ai-page-title');
    project(kind,'trash','trash','/trash','#lm-trash-page-title');
    if(kind==='silver_books') project(kind,'books','books','/settings/books','#lm-book-rows tr');
  }
  project('silver','curves','project_tasks','/tasks','#cv-canvas',['.lm-task-open','#lm-curves-tab']);
  project('silver','curve-data','project_tasks','/tasks','#cv-raw tbody tr',['.lm-task-open','#lm-curves-tab','#cv-lower-tab-raw']);
  add('notifications','home','home','#lm-notif-pop',['#lm-notif-btn']);
  project('silver','sbs','models','/models','#lm-sbs-editor .cm-content',['.lm-model-sbs']);
  project('silver','model-add','models','/models','#lm-model-add',['#lm-model-toggle']);
  project('silver','upload-options','model_upload','/models/upload','details[open]',['#lm-model-upload-form summary']);
  project('silver','audit-filters','audit','/audit','#lm-audit-extra[open]',['#lm-audit-extra summary']);
  project('silver','policy','members','/members','#lm-rv-policy[open]',['#lm-rv-policy summary']);
  project('silver','generate','ai_drafts','/ai','#lm-ai-gen-panel',['#lm-ai-open-gen']);
  project('silver','selected','project_tasks','/tasks','.lm-task-sel:checked',['.lm-task-sel']);
  project('unit_test','selected','ut_tasks','/tasks','#ut-rows input:checked',['#ut-rows input[data-select-job]:enabled']);
  return pages;
}

async function main(){
  const attach=process.env.APPEARANCE_FIXTURE;
  const dir=attach || fs.mkdtempSync(path.join(os.tmpdir(),'silver-appearance-routes-'));
  const ready=path.join(dir,'ready.json'), logfile=path.join(dir,'flask.log');
  let server, log, browser;
  const failures=[], result=[];
  try{
    if(!attach){
      log=fs.openSync(logfile,'w');
      server=spawn(process.env.PYTHON || 'python',[path.join(__dirname,'appearance_route_fixture.py'),dir],
        {cwd:root,windowsHide:true,stdio:['ignore',log,log],env:{...process.env,PYTHONUTF8:'1'}});
      let why;server.on('error',e=>why=e);
      for(let i=0;i<900&&!fs.existsSync(ready);i++){
        if(why || server.exitCode!==null) throw new Error('Fixture did not start: '+(why || fs.readFileSync(logfile,'utf8').slice(-1200)));
        await delay(100);
      }
    }
    const {origin,projects,username,password}=JSON.parse(fs.readFileSync(ready));
    assert.equal(new URL(origin).hostname,'127.0.0.1','Refuse any non-fixture server');
    const pages=inventory(projects);
    const all=fs.readdirSync(path.join(root,'app/templates/lanmatrix')).filter(x=>x.endsWith('.html')&&!x.startsWith('_')&&x!=='base_lm.html').map(x=>x.replace('.html',''));
    assert.deepEqual([...new Set(pages.map(x=>x.template))].sort(),all.sort(),'Every full-page template needs a scenario');
    browser=await chromium.launch({channel:process.env.APPEARANCE_BROWSER || 'msedge'});
    const gradientLab=await browser.newPage({deviceScaleFactor:1});
    const verifyGradients=textGradientAudit(gradientLab);
    const sanity=await browser.newPage();
    await sanity.setContent(`<body class="univer-dark" style="background:white;color:black">
      <p id=bad style="color:white">Invisible label</p><p id=near style="color:#81737a">Just below 4.5</p>
      <p id=pass style="color:#71796f">Just above 4.5</p>
      <button disabled><span id=exempt style="color:white">Unavailable</span></button>
      <button class=iconbtn id=ghost aria-label="Notifications" style="color:#a39098;background:white">
        <svg width=16 height=16 stroke="currentColor" fill="none"><path d="M2 2h12v12z"/></svg></button>
      <button class=iconbtn id=solid aria-label="Notifications" style="color:#88998f;background:white">
        <svg width=16 height=16 stroke="currentColor" fill="none"><path d="M2 2h12v12z"/></svg></button>
      <input type=text id=outline aria-label="Search" style="background:white;border:2px solid white">
      </body>`);
    const probe=await sanity.evaluate(inspect);
    assert.equal(probe.errors['text #bad'].ratio,1,'The gate must catch 1:1 rendered text');
    assert.ok(probe.errors['text #near'].ratio>4.499 && probe.errors['text #near'].ratio<4.5,'Do not round a 4.4999 text failure up to a pass');
    assert.ok(!probe.errors['text #pass'],'4.5000+ text passes');
    assert.ok(probe.errors['icon #ghost'].ratio>2.999 && probe.errors['icon #ghost'].ratio<3,'A real icon below 3:1 fails even if the label exists');
    assert.ok(!probe.errors['icon #solid'] && probe.iconMarks===2,'3.0000+ icon passes');
    assert.equal(probe.errors['field #outline'].ratio,1,'Vendor dark class on body does not exempt the surrounding app');
    assert.ok(!probe.errors['text #exempt'],'Disabled descendants are not an AA claim');
    // Real regression: white initials used to disappear on bright identity
    // gradients. A black-on-red-to-green ramp also fails *inside*, even though
    // both stops alone would clear 4.5:1. Sample physical Chromium paint.
    await sanity.setContent('<span class="avatar" id="light-ink" style="color:white;background:linear-gradient(135deg,#69d382,#39c6b8)">SA</span> <span class="avatar" id="dark-ink" style="color:#17212a;background:linear-gradient(135deg,#69d382,#39c6b8)">SA</span> <span class="avatar" id="middle" style="color:black;background:linear-gradient(135deg,#f00,#008900)">SA</span>');
    const avatars=await sanity.evaluate(inspect);await verifyGradients(avatars);
    assert.equal(avatars.gradientAvatars,3);
    assert.ok(avatars.errors['text-gradient #light-ink']?.ratio<3,'White-on-bright avatar regression must fail');
    assert.ok(avatars.errors['text-gradient #middle']?.ratio<4.5,'A failing ramp interior must not be rescued by passing stops');
    assert.ok(!avatars.errors['text-gradient #dark-ink'],'Dark ink on the bright ramp passes');
    await sanity.setContent('<aside class="login-aside" style="background:linear-gradient(150deg,#fafafa,#eee)"><div style="color:white"><span id="panel-text">Forgot password</span><span id="own-paint" style="background:#151515">Back</span></div></aside>');
    const panel=await sanity.evaluate(inspect);await verifyGradients(panel);
    assert.equal(panel.gradientAuthText,1,'Measure the signed-out panel through a transparent descendant, but not through an opaque one');
    assert.ok(panel.errors['text-gradient #panel-text']?.ratio<2 && !panel.errors['text #own-paint']);
    // Near-white is not sufficient, nor is tinting every theme the same color.
    await sanity.setContent('<body><div class="tile" style="background:#d0e1c9;padding:16px">Good first card</div><div id="card" class="tile" style="background:#fefcfc;padding:16px">White second card</div></body>');
    const sample=await sanity.evaluate(inspect,{card:'.tile'});
    const single={scene:'panel-fixture',width:1280,mode:'light',palette:'sakura',surfaces:sample.surfaces,surfacePaints:sample.surfacePaints};
    const negative={}; checkSurface(single,negative);
    assert.ok(negative['surface paper card'],'A hardcoded nearly-white background must fail');
    const identical=['gofun','yuzu','tetsusabi','sakura','aotake','ayame','asagi','yunagi'].map(palette=>({...single,palette}));
    assert.ok(checkPaletteGroup(identical)['surface palette diversity card'],'One shared tint across palettes must fail');
    await sanity.close();
    const ctx=await browser.newContext({viewport:{width:1280,height:800},reducedMotion:'reduce'});
    const guest=await browser.newContext({viewport:{width:1280,height:800},reducedMotion:'reduce'});
    // Only loopback responses from our fresh server: no real model host, OTP, or user data.
    for(const c of [ctx,guest]){
      await c.route('**/*',route=>!route.request().url().startsWith(origin+'/')?
        route.abort():route.continue());
    }
    const auth=await ctx.request.post(origin+'/api/v1/auth/login',{data:{username,password}});
    assert.equal(auth.status(),200,'Login to the isolated fixture');
    // Two same-origin tabs generate real storage events; guest tabs must never
    // share authenticated cookies. Only authenticated users are offered a picker.
    const pickers=[];
    for (const [context,route] of [[ctx,'projects'],[guest,'login']]){
      const controller=await context.newPage();
      await controller.goto(origin+'/lanmatrix/'+route);
      if(context===ctx) await controller.locator('#lm-appearance-trigger').click();
      pickers.push(controller);
    }

    const colors=await pickers[0].locator('[name="lm-appearance-color"]').evaluateAll(els=>els.map(x=>x.value));
    assert.equal(colors.length,9);
    const paletteFilter=process.env.APPEARANCE_COLORS?.split(',') || colors;
    const modes=process.env.APPEARANCE_MODES?.split(',') || ['light','dark'];
    const widths=(process.env.APPEARANCE_WIDTHS || '1280,390,320').split(',').map(Number);
    for(const scene of pages.filter(x=>!process.env.APPEARANCE_SCENES || new RegExp(process.env.APPEARANCE_SCENES).test(x.name))){
      const publicPage=['login','register'].includes(scene.name);
      const controller=pickers[publicPage?1:0];
      const page=await (publicPage?guest:ctx).newPage();
      try{
        const response=await page.goto(origin+scene.route);
        assert.equal(response.status(),200);
        assert.equal(new URL(page.url()).pathname,new URL(scene.route,origin).pathname,'Unexpected redirect');
        if(scene.name==='workspace-selected') await page.locator('#lm-h-rows input[type=checkbox]:enabled').first().waitFor();
        for(const action of scene.actions){
          if(action==='@import'){
            await page.locator('#lm-grid-host canvas').first().waitFor({timeout:12000});
            await page.locator('button[title="数据"]').click();
            // The Ribbon also mounts an offscreen measurement copy of commands.
            // Act on the user-hittable button, never the measuring copy or hidden fallback.
            const command='button[data-u-command="lm.menu.import"]';
            const hittable=await page.waitForFunction(sel=>Array.from(document.querySelectorAll(sel)).find(el=>{
              const r=el.getBoundingClientRect(), x=r.left+r.width/2, y=r.top+r.height/2;
              return r.width>0 && el.contains(document.elementFromPoint(x,y));
            }),command,{timeout:10000});
            await hittable.asElement().click();

          }else{ const control=page.locator(action).first(); if(action==='.lm-task-steps') await control.locator('xpath=ancestor::tr').hover(); await control.click({timeout:12000}); }
        }
        await page.locator(scene.ready).first().waitFor({state:'visible',timeout:14000});
        const disclosure = {
          register: ['.optional-fields > summary', '#lm-email'],
          workspace: ['.side-user', '#lm-logout'],
          'database-sql': ['.optional-fields > summary', '#lm-db-tables tr'],
          'unit_test-toolchain': ['#ut-cfg-paths > summary', '#ut-cfg-host-clang'],
          'unit_test-job': ['#ut-d-revision-forms > summary', '#ut-d-revision-note'],
        }[scene.name];
        if(disclosure){
          const summary = page.locator(disclosure[0]);
          const content = page.locator(disclosure[1]).first();
          assert.ok(await content.isHidden());
          await summary.press('Enter');
          await content.waitFor({state:'visible',timeout:12000});
          await summary.press('Space');
          assert.ok(await content.isHidden());
        }
        if(scene.name==='unit_test-advanced') assert.ok(await page.locator('#ut-settings-advanced[open]').isVisible());
        if(scene.name==='unit_test-binding') assert.ok(await page.locator('#ut-m-test_policy-combination_group').isHidden());
        if(scene.name==='unit_test-progress') assert.ok(await page.locator('#ut-evidence-nav').isHidden());
        if(scene.name==='unit_test-job') assert.ok(await page.locator('#ut-d-progress-steps').isHidden());
        if(scene.name==='unit_test-cases'){
          await page.locator('#ut-unbound').waitFor();
          assert.ok(await page.locator('#ut-all').isDisabled());
          assert.ok(await page.locator('#ut-enqueue').isDisabled());
        }
        if (scene.name==='silver-tasks' || scene.name==='silver_books-tasks') {
          // SC 1.4.1 witness: status text must still communicate PASS vs FAIL
          // when the colored dots have gone. Do not accept a title/ARIA only.
          const labels = await page.locator('#lm-task-rows .lm-cell-status .pill').evaluateAll(badges =>
            ['passed','failed'].map(state=>{
              const badge=badges.find(el=>el.classList.contains('st-'+state));
              return badge?.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) && badge.innerText.trim();
            }));
          assert.ok(labels.every(s=>s && /\p{L}/u.test(s)) && labels[0]!==labels[1], 'PASS and FAIL need distinct visible labels, not only colored dots');
        }
        if(scene.template==='dashboard') await page.waitForFunction(()=>/^\d+$/.test(document.querySelector('#lm-dash-kpi [data-v=total]')?.textContent.trim()),null,{timeout:12000});
        if(scene.name==='admin-ai') await page.locator('#lm-ai-config-fields:not(:disabled)').waitFor();
        await page.evaluate(()=>document.fonts.ready); await page.keyboard.press('Tab');
        for(const width of widths){
          await page.setViewportSize({width,height:width>=1920?1080:800});
          if(scene.name==='unit_test-job' && width>=1280){
            const lines=await page.locator('#ut-d-attempts .lm-cell-time code').first().evaluate(node=>
              node.clientHeight / parseFloat(getComputedStyle(node).lineHeight));
            assert.ok(lines<=2.2, 'Version timestamp should fit on at most two lines');
          }
          if(scene.template==='dashboard') await page.waitForFunction(()=>{
            const hosts=Array.from(document.querySelectorAll('[_echarts_instance_]'));
            return hosts.length>0 && hosts.every(el=>!el.clientWidth || Math.abs(window.echarts.getInstanceByDom(el).getWidth()-el.clientWidth)<=1);
          },null,{timeout:10000});
          if(scene.template==='dashboard' && width>=1280){
            const rail=await page.locator('#lm-dash-kpi').boundingBox();
            const [progress,review]=await page.locator('#lm-dash-charts > .lm-chart-card:not(.wide)')
              .evaluateAll(cards=>cards.map(card=>card.getBoundingClientRect().toJSON()));
            assert.ok(progress.top===review.top && Math.abs(progress.width-review.width)<=1 &&
              Math.abs(progress.left-rail.x)<=1 && Math.abs(review.right-rail.x-rail.width)<=1,
              'Progress and review charts must share the entire KPI row width');
            if(scene.name!=='unit_test-dashboard'){
              const bounds=await page.locator('#lm-chart-trend').evaluate(el=>{
                const chart=window.echarts.getInstanceByDom(el);
                const dates=chart.getOption().xAxis[0].data;
                return chart.getZr().storage.getDisplayList(true).filter(mark=>dates.includes(mark.style.text)).map(mark=>{
                  const rect=mark.getBoundingRect().clone();
                  rect.applyTransform(mark.getComputedTransform());
                  return Math.min(rect.x,chart.getWidth()-rect.x-rect.width);
                });
              });
              assert.ok(bounds.length>=2 && bounds.every(x=>x>=0), 'Trend dates clipped at chart edges: '+bounds);
            }
          }
          // Curve details use the same template but intentionally hide the task table.
          if(['workspace','workspace-selected','silver-tasks','silver_books-tasks','silver-selected'].includes(scene.name)){
            const row=page.locator('.lm-tasks-table tbody tr:has(td + td)').first();
            await row.waitFor();
            const offsets=await row.evaluate(tr=>{
              const start=el=>el.getBoundingClientRect().left+parseFloat(getComputedStyle(el).paddingLeft);
              return Array.from(tr.closest('table').tHead.querySelectorAll('.lm-sort-btn'),
                button=>start(button)-start(tr.cells[button.closest('th').cellIndex]));
            });
            assert.ok(offsets.length && offsets.every(x=>Math.abs(x)<=1), 'Task header offsets: '+offsets);
          }
          if(scene.name==='admin-license'){
            const gap=await page.locator('#lm-ring .hole').evaluate(hole=>
              hole.lastElementChild.getBoundingClientRect().top-hole.firstElementChild.getBoundingClientRect().bottom);
            assert.ok(gap>=0 && gap<=4, 'License utilization label must sit just below the percentage');
          }
          for(const mode of modes){
            const modeRecords=[];
            for(const palette of paletteFilter){
              await controller.evaluate(([mode,palette])=>{
                const input=(name,val)=>document.querySelector('input[name="lm-appearance-'+name+'"][value="'+val+'"]');
                if(input('mode',mode)){ input('mode',mode).click(); input('color',palette).click(); }
                else{ localStorage.setItem('lm-theme',mode); localStorage.setItem('lm-color-theme',palette); }
              },[mode,palette]);
              await page.waitForFunction(([mode,color])=>document.documentElement.dataset.theme===mode &&
                document.documentElement.dataset.colorTheme===color && !document.documentElement.classList.contains('lm-appearance-changing'),[mode,palette]);
              if(scene.name==='workspace-selected' && width>=1280){
                const row=page.locator('#lm-h-rows tr:has(input:checked)').first();
                const disabled=page.locator('#lm-h-batch-bar button:disabled').first();
                const paint=locator=>locator.evaluate(async el=>{
                  await Promise.all(el.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished));
                  const style=getComputedStyle(el);
                  return [style.backgroundColor,style.borderColor,style.color,style.opacity];
                });
                const selected=await paint(row);
                await row.hover();
                assert.deepEqual(await paint(row),selected,'Hover must preserve the selected row');
                assert.notEqual(await row.locator('td:first-child').evaluate(el=>getComputedStyle(el).boxShadow),'none');
                const inactive=await paint(disabled);
                await disabled.hover();
                assert.deepEqual(await paint(disabled),inactive,'Disabled controls must ignore hover');
                await page.mouse.move(0,0);
              }
              const audit=await page.evaluate(inspect,rules);
              await verifyGradients(audit);
              assert.ok(audit.text>0,'empty text sample: '+scene.name);
              const record={scene:scene.name,width,mode,palette,...audit};
              checkSurface(record,record.errors); modeRecords.push(record); result.push(record);
              if(Object.keys(record.errors).length) failures.push(record);
              const capture=process.env.APPEARANCE_CAPTURE_ALL==='1' || (width===320 && mode==='dark') || (width===1280 && mode==='light');
              if(process.env.APPEARANCE_ARTIFACTS && capture && (!process.env.APPEARANCE_CAPTURE_SCENES || new RegExp(process.env.APPEARANCE_CAPTURE_SCENES).test(scene.name)) && (process.env.APPEARANCE_CAPTURE_COLORS || 'default').split(',').includes(palette)){
                fs.mkdirSync(process.env.APPEARANCE_ARTIFACTS,{recursive:true});
                // An animation's first transparent frame is not useful visual evidence.
                if(scene.template==='dashboard') await page.waitForFunction(()=>Array.from(document.querySelectorAll('[_echarts_instance_]')).every(el=>window.echarts.getInstanceByDom(el).getZr().animation.isFinished()),null,{timeout:10000});
                if(/-(matrix|steps|csv-editor|csv-preview)$/.test(scene.name)) await page.waitForLoadState('networkidle');
                await page.evaluate(()=>window.scrollTo(0,0));
                await page.screenshot({fullPage:true,animations:'disabled',path:path.join(process.env.APPEARANCE_ARTIFACTS,scene.name+'-'+width+'-'+mode+'-'+palette+'.png')});
              }
            }
            const diversity=checkPaletteGroup(modeRecords);
            if(Object.keys(diversity).length) failures.push({scene:scene.name,width,mode,errors:diversity});
          }
        }
      }catch(e){failures.push({scene:scene.name,setup:e.message});}
      finally{await page.close();}
      const local=failures.filter(r=>r.scene===scene.name);
      console.log(scene.name,local.length?'FAIL '+JSON.stringify(local[0]).slice(0,1000):'OK');
      if(process.env.APPEARANCE_REPORT) fs.writeFileSync(process.env.APPEARANCE_REPORT,JSON.stringify({result,failures},null,1));
    }
    assert.ok(result.length>0);
    console.log(JSON.stringify({scenes:new Set(result.map(x=>x.scene)).size,combinations:result.length,
      text:result.reduce((a,r)=>a+r.text,0),controls:result.reduce((a,r)=>a+r.controls,0),focus:result.reduce((a,r)=>a+r.focus,0),failing:failures.length}));
    if(failures.length) process.exitCode=1;
  } finally{
    if(browser) await browser.close();
    if(server){
      fs.writeFileSync(path.join(dir,'stop'),'');
      for(let i=0;i<100&&server.exitCode===null;i++) await delay(100);
      if(server.exitCode===null) throw new Error('Fixture still stopping: '+dir);
      fs.closeSync(log);
      assert.equal(path.dirname(path.resolve(dir)),path.resolve(os.tmpdir()));
      assert.match(path.basename(dir),/^silver-appearance-routes-[A-Za-z0-9]+$/);
      fs.rmSync(dir,{recursive:true,force:true});
    }
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
