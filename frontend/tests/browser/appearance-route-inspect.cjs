/* Runs inside the actual browser document, not a CSS-variable simulator.
 * Gradients/images, native control internals and author-controlled canvas content
 * are deliberately not treated as solid backgrounds. See the verification notes. */
module.exports = async function inspect(surfaceRules = {}) {
  const surface = document.querySelector('dialog[open], #lm-appearance:popover-open') || document.body;
  const css = e => getComputedStyle(e);
  const canvas = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
  const cache = new Map();
  function color(raw) {
    if (!cache.has(raw)) {
      canvas.clearRect(0,0,1,1); canvas.fillStyle = raw; canvas.fillRect(0,0,1,1);
      const [r,g,b,a] = canvas.getImageData(0,0,1,1).data;
      cache.set(raw, [r/255,g/255,b/255,a/255]);
    }
    return [...cache.get(raw)];
  }
  const rgb = c => c.slice(0,3).map(x=>Math.round(255*x)).join(',');
  function over(top, under) {
    const a = top[3] + under[3]*(1-top[3]);
    return a ? [...[0,1,2].map(i=>(top[i]*top[3]+under[i]*under[3]*(1-top[3]))/a),a] : [0,0,0,0];
  }
  function ratio(a,b) {
    const lum = v => v.slice(0,3).reduce((sum,n,i) => sum + [0.2126,0.7152,0.0722][i] *
      (n <= 0.04045 ? n/12.92 : ((n+.055)/1.055)**2.4), 0);
    const x=lum(a), y=lum(b); return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);
  }
  const ua = color(getComputedStyle(document.documentElement).colorScheme === 'dark' ? '#121212' : '#fff');
  const failures = new Map(), skipped = new Set(), gradientSamples=[];
  let text = 0, controls = 0, focus = 0, iconMarks = 0, textMin = Infinity, normalMin = Infinity, largeMin = Infinity, markMin = Infinity;
  const label = e => (e.id ? '#'+e.id : e.localName+([...e.classList].slice(0,3).map(x=>'.'+x).join('')));
  function fail(key, name, value) {
    const id = key+' '+name;
    if (!failures.has(id)) failures.set(id, value);
  }
  function pixel(el, ink) {
    let fg=ink || [0,0,0,0], bg=[0,0,0,0];
    for (let p=el;p;p=p.parentElement) {
      const s=css(p), back=color(s.backgroundColor);
      if (s.backgroundImage!=='none' && (bg[3]<.999 || fg[3]<.999)) return null;
      fg=over(fg,back); bg=over(bg,back);
      const opacity=Number(s.opacity); fg[3]*=opacity; bg[3]*=opacity;
    }
    return [over(fg,ua),over(bg,ua)];
  }
  function visible(el) {
    if (!el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) return false;
    const rect=el.getBoundingClientRect();
    return rect.width>1 && rect.height>1 && rect.right>0 && rect.bottom>0 && !el.closest('[hidden],[inert],[aria-hidden="true"],.lm-sr-only,.sr-only') &&
      !el.closest(':disabled') && !el.closest('[aria-disabled="true"]') &&
      // Ignore the off-canvas sidebar and measurements of collapsed details.
      !(el.closest('.sidebar') && rect.right <= 0);
  }
  function contrast(el, raw, limit, kind, content, alpha=1) {
    const ink=color(raw); ink[3]*=alpha;
    const c=pixel(el,ink);
    if (!c){
      const owner=el.matches('.avatar')?el:el.closest('.login-aside');
      const s=owner&&css(owner);
      // The matched avatar/desktop sign-in panel actually paints its gradient
      // under the glyphs. Only reuse it through transparent normal layers.
      if (kind==='text' && owner && /^linear-gradient\(/.test(s.backgroundImage) &&
          !/url\(|\),\s*linear-gradient\(/i.test(s.backgroundImage) && s.backgroundBlendMode==='normal') {
        const outside=pixel(owner.parentElement);
        let opaqueLayer=true;
        for(let p=el;p!==owner;p=p.parentElement){
          const ps=css(p);
          if(ps.backgroundImage!=='none'||color(ps.backgroundColor)[3]!==0){opaqueLayer=false;break;}
        }
        for(let p=el;p;p=p.parentElement) {
          const ps=css(p);
          if(Number(ps.opacity)!==1 || ps.filter!=='none' || ps.mixBlendMode!=='normal'){opaqueLayer=false;break;}
        }
        if (outside && opaqueLayer) {
          const under=over(color(s.backgroundColor),outside[1]);
          gradientSamples.push({family:owner.matches('.avatar')?'avatar':'auth',label:label(el),image:s.backgroundImage,under:'rgb('+rgb(under)+')',fg:raw,limit});
          return;
        }
      }
      skipped.add(label(el));return;
    }
    const value=ratio(c[0],c[1]);
    if (kind==='text' || kind==='placeholder'){text++;textMin=Math.min(textMin,value);if(limit===3) largeMin=Math.min(largeMin,value);else normalMin=Math.min(normalMin,value);}
    else{controls++;markMin=Math.min(markMin,value);}
    if(value<limit) fail(kind,label(el),{ratio:value,min:limit,fg:rgb(c[0]),bg:rgb(c[1]),sample:content.slice(0,42)});
  }
  // Neutral, UI-owned surfaces only: do not treat authored workbook cells,
  // status badges, chart marks, or native picker internals as theme chrome.
  const surfaces = {}, surfacePaints={};
  for (const [role, selectors] of Object.entries(surfaceRules)) {
    // In a dialog do not measure the dimmed page behind its top-layer backdrop.
    const seen=new Set(), paints=new Map();
    for (const selector of selectors.split(', ')) {
      const candidates = [...(surface.matches(selector)?[surface]:[]), ...surface.querySelectorAll(selector)];
      for (const el of candidates) {
        if (seen.has(el)) continue; seen.add(el);
        const r=el.getBoundingClientRect();
        if (!el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) ||
            r.width<8 || r.height<8 || r.right<=1 || r.left>=innerWidth-1 ||
            el.closest('[hidden],[aria-hidden="true"],.lm-sr-only,.sr-only') ||
            (role==='field' && el.closest('#lm-grid-host,#lm-steps-body'))) continue;
        const c=pixel(el);
        if (!c) continue; // An opaque gradient/image is not a computed solid paint.
        const value=rgb(c[1]);
        if (!surfaces[role]) surfaces[role]={rgb:value,element:label(el)};
        if (!paints.has(value)) paints.set(value,{rgb:value,element:label(el),count:0});
        paints.get(value).count++;
      }
    }
    if(paints.size) surfacePaints[role]=[...paints.values()];
  }
  const els = [...surface.querySelectorAll('*')].filter(el=>el instanceof HTMLElement && visible(el));
  for (const el of els) {
    const s=css(el), tag=el.localName;
    // Icon-only buttons are identified by their drawing, not their ARIA label:
    // a meaningfully colored stroke must contrast with the face it is drawn on.
    if (el.matches('button.iconbtn') && !el.innerText.trim()) {
      const path=el.querySelector(':scope > svg[stroke="currentColor"] :is(path,line,circle,polyline,rect)');
      if (path && path.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) && css(path).stroke!=='none') {
        const ink=color(css(path).stroke); ink[3]*=Number(css(path).strokeOpacity);
        const c=pixel(path,ink);
        if(!c) skipped.add(label(el)+' icon');
        else {
          const value=ratio(...c); controls++; iconMarks++; markMin=Math.min(markMin,value);
          if(value<3) fail('icon',label(el),{ratio:value,min:3,fg:rgb(c[0]),bg:rgb(c[1])});
        }
      }
    }
    // HTML option nodes report bounds in open native pickers only; the select
    // itself supplies its selected text in the collapsed state.
    if (['svg','option','script','style','canvas','noscript'].includes(tag)) continue;
    let txt=Array.from(el.childNodes).filter(n=>n.nodeType===3).map(n=>n.textContent.trim()).join('').trim();
    let raw=s.color, alpha=1, kind='text';
    if(el.matches('input:checked:is([type=checkbox],[type=radio])') && s.accentColor!=='auto'){
      // For a standard native checked input, the accent supplies the visible
      // selected fill. The OS-owned internal glyph is not separately inspectable.
      const outside=pixel(el.parentElement);
      if(outside){
        const mark=over(color(s.accentColor),outside[1]), value=ratio(mark,outside[1]);
        controls++;markMin=Math.min(markMin,value);
        if(value<3) fail('selection',label(el),{ratio:value,min:3,fg:rgb(mark),bg:rgb(outside[1])});
      }
    }

    if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
      if (el instanceof HTMLInputElement && !['text','url','search','number','email','password','button','submit'].includes(el.type)) continue;
      txt=el.value;
      if(!txt && el.placeholder) {
        txt=el.placeholder; const ps=getComputedStyle(el,'::placeholder');raw=ps.color;alpha=Number(ps.opacity);kind='placeholder';
      }
    } else if(el instanceof HTMLSelectElement) txt=el.selectedOptions[0]?.textContent?.trim();
    if (txt) {
      const font=parseFloat(s.fontSize), large=font>=24 || (font>=18.6667 && Number(s.fontWeight)>=700);
      contrast(el,raw,large?3:4.5,kind,txt,alpha);
    }
    // A control label can identify a button without requiring a contrasting
    // perimeter. Check text-entry controls that rely on a field outline.
    if (el.matches('textarea,select,input:not([type]),input:is([type=text],[type=search],[type=url],[type=number],[type=password],[type=email])')
      && !el.closest('[data-u-comp="workbench-layout"],#univer-popup-portal')) {
      const field=pixel(el), outside=pixel(el.parentElement);
      if (field && outside && parseFloat(s.borderTopWidth)>0 && s.borderTopStyle!=='none') {
        const border=over(color(s.borderTopColor),field[1]);
        const value=Math.max(ratio(border,field[1]),ratio(border,outside[1]),ratio(field[1],outside[1]));
        controls++; markMin=Math.min(markMin,value);
        if(value<3) fail('field',label(el),{ratio:value,min:3,fg:rgb(border),bg:rgb(outside[1]),sample:el.name});
      }
    }
  }
  // Probe one *representative* page action and one form input, arbitrating
  // adjacent colors in the layer that will actually show the ring. Browser
  // keyboard modality is set before evaluation; focus() does not submit data.
  const zone=surface===document.body?(document.querySelector('main') || surface):surface;
  for (const selector of ['button:not([tabindex="-1"]),a[href]', 'input:not([type=hidden]),select,textarea']) {
    const el=[...zone.querySelectorAll(selector)].find(e=>{
      if (!visible(e) || e.closest('[data-u-comp="workbench-layout"],#univer-popup-portal') || e.disabled) return false;
      const r=e.getBoundingClientRect();
      return r.width>=12 && r.height>=12 && r.left>=0 && r.right<=innerWidth+1 && !e.matches('[type=file],[type=checkbox],[type=radio]');
    });
    if (!el) continue;
    const old=css(el), oldBorder=old.borderColor;
    el.focus({preventScroll:true});
    if(document.activeElement!==el||!el.matches(':focus-visible')) continue;
    // Wait for the actual focus ring transition rather than sampling its transparent first frame.
    await Promise.all(el.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished.catch(()=>{})));
    const s=css(el), vals=[];
    const c=pixel(el.parentElement), own=pixel(el);
    if(!c || !own){skipped.add(label(el)+' focus');continue;}
    if(s.outlineStyle!=='none' && parseFloat(s.outlineWidth)>=1){
      const adjacent=parseFloat(s.outlineOffset)<0?own[1]:c[1];
      vals.push(ratio(over(color(s.outlineColor),adjacent),adjacent));
    }
    // Flat outer ring; a diffuse drop shadow is not a focus indicator.
    const shadow=s.boxShadow.match(/(rgba?\([^)]*\)|color\([^)]*\))\s+0px 0px 0px ([\d.]+)px/);
    if(shadow && Number(shadow[2])>=1) vals.push(ratio(over(color(shadow[1]),c[1]),c[1]));
    if(s.borderColor!==oldBorder && parseFloat(s.borderWidth)>=1)
      vals.push(ratio(over(color(s.borderTopColor),own[1]),c[1]));
    const value=Math.max(0,...vals); focus++;markMin=Math.min(markMin,value);
    if (value<3) fail('focus',label(el),{ratio:value,min:3,ring:s.outlineColor,shadow:s.boxShadow});
    el.blur();
  }

  // Dashboard counters are disabled buttons but still need to line up as
  // distinct cards. Allow 4px (focus ring + offset) on either side of
  // every gutter, including those between wrapped rows.
  for(const group of surface.querySelectorAll('.lm-kpi')) {
    if(!visible(group)) continue;
    let prev;
    for(const tile of group.querySelectorAll(':scope > .kpi-tile')) {
      const box=tile.getBoundingClientRect(), value=tile.querySelector('.v').getBoundingClientRect().top;
      if(prev) {
        const sameRow=Math.abs(box.top-prev.box.top)<1;
        const gap=sameRow ? box.left-prev.box.right : box.top-prev.box.bottom;
        if(gap<8 || (sameRow && Math.abs(value-prev.value)>1))
          fail('layout',label(group),{card:tile.querySelector('.k').textContent,gap,valueTop:value,previousTop:prev.value});
      }
      prev={box,value};
    }
  }
  const doc=document.documentElement, rect=surface.getBoundingClientRect();
  if(doc.scrollWidth>innerWidth+1) fail('layout','document',{width:doc.scrollWidth,viewport:innerWidth});
  if(surface.localName==='dialog' && (rect.left<-.5 || rect.right>innerWidth+.5 || rect.top<-.5 || rect.bottom>innerHeight+.5))
    fail('layout',label(surface),{width:Math.round(rect.width),height:Math.round(rect.height),viewport:innerWidth});
  return {surfaceRoot:label(surface),surfaces,surfacePaints,text,controls,iconMarks,focus,textMin,normalMin,largeMin,markMin,gradientSamples,unknown:skipped.size,errors:Object.fromEntries(failures)};
};
