// DOM computed styles cannot report an interpolated background pixel. Render
// each distinct identity/auth-panel paint in Edge, then compare its actual pixels
// to the undiluted text ink (WCAG doesn't measure anti-aliased glyph edges).
// The entire square, even gradient ends outside an avatar's circle, is tested.
const size=128, cols=4;
module.exports = function textGradientAudit(lab) {
  const cache=new Map();
  return async function measure(result) {
    const samples=result.gradientSamples;
    const key=s=>JSON.stringify([s.image,s.under,s.fg]);
    const fresh=[...new Map(samples.filter(s=>!cache.has(key(s))).map(s=>[key(s),s])).values()];
    for(let i=0;i<fresh.length;i+=16) {
      const paints=fresh.slice(i,i+16);
      await lab.setViewportSize({width:cols*size,height:Math.ceil(paints.length/cols)*size});
      await lab.evaluate(({paints,size,cols})=>{
        document.documentElement.style.cssText='padding:0;margin:0;overflow:hidden;color-scheme:light;';
        document.body.style.cssText='padding:0;margin:0;display:grid;grid-template-columns:repeat('+cols+','+size+'px);';
        document.body.replaceChildren(...paints.map(p=>{
          const a=document.createElement('div');
          Object.assign(a.style,{width:size+'px',height:size+'px',backgroundColor:p.under,backgroundImage:p.image});
          return a;
        }));
      },{paints,size,cols});
      const png=(await lab.screenshot({type:'png',animations:'disabled'})).toString('base64');
      const measures=await lab.evaluate(async({png,paints,size,cols})=>{
        const bytes=Uint8Array.from(atob(png),c=>c.charCodeAt(0));
        const image=await createImageBitmap(new Blob([bytes],{type:'image/png'}));
        const ctx=document.createElement('canvas').getContext('2d',{willReadFrequently:true});
        ctx.canvas.width=image.width; ctx.canvas.height=image.height; ctx.drawImage(image,0,0);image.close();
        const rgb=ctx.getImageData(0,0,ctx.canvas.width,ctx.canvas.height).data;
        const lum=(r,g,b)=>[r,g,b].reduce((sum,v,i)=>{
          v/=255; return sum+[.2126,.7152,.0722][i]*(v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
        },0);
        return paints.map((paint,n)=>{
          ctx.clearRect(0,0,1,1);ctx.fillStyle=paint.fg;ctx.fillRect(0,0,1,1);
          const f=ctx.getImageData(0,0,1,1).data, alpha=f[3]/255;
          const seen=new Set();let min=Infinity,bg;
          for(let y=0;y<size;y++)for(let x=0;x<size;x++){
            const off=4*((Math.floor(n/cols)*size+y)*ctx.canvas.width+(n%cols)*size+x);
            const [r,g,b]=[rgb[off],rgb[off+1],rgb[off+2]], k=(r<<16)|(g<<8)|b;
            if(seen.has(k)) continue;seen.add(k);
            const a=lum(r,g,b),v=lum(f[0]*alpha+r*(1-alpha),f[1]*alpha+g*(1-alpha),f[2]*alpha+b*(1-alpha));
            const ratio=(Math.max(a,v)+.05)/(Math.min(a,v)+.05);
            if(ratio<min){min=ratio;bg=[r,g,b].join(',');}
          }
          return {min,bg};
        });
      },{paints,png,size,cols});
      paints.forEach((p,n)=>cache.set(key(p),measures[n]));
    }
    result.gradientAvatars=0;result.gradientAvatarMin=null;result.gradientAuthText=0;result.gradientAuthMin=null;
    for(const s of samples) {
      const {min,bg}=cache.get(key(s));
      if(!Number.isFinite(min)) throw new Error('Gradient screenshot had no backed pixels');
      const [count,slotMin]=s.family==='auth'?['gradientAuthText','gradientAuthMin']:['gradientAvatars','gradientAvatarMin'];
      result[count]++;result[slotMin]=Math.min(result[slotMin]??Infinity,min);
      result.text++;result.textMin=Math.min(result.textMin,min);
      const slot=s.limit===3?'largeMin':'normalMin';
      result[slot]=Math.min(result[slot],min);
      if(min<s.limit) {
        const id='text-gradient '+s.label,prev=result.errors[id];
        if(!prev || prev.ratio>min) result.errors[id]={ratio:min,min:s.limit,fg:s.fg,bg,gradient:s.image};
      }
    }
    delete result.gradientSamples;
  };
};
