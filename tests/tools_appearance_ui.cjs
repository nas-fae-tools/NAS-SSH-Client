'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={passed:false,views:[],errors:[]};
const surfaces=new Set();
function luminance(rgb){const c=rgb.match(/[\d.]+/g).slice(0,3).map(Number).map(n=>{n/=255;return n<=.04045?n/12.92:((n+.055)/1.055)**2.4;});return .2126*c[0]+.7152*c[1]+.0722*c[2];}
function contrast(a,b){const x=luminance(a),y=luminance(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);}
(async()=>{
 fs.mkdirSync(output,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);let f;
 try{
  f=await fixture();const p=f.page;
  await p.setViewportSize({width:1800,height:1000});
  await f.context.route('**/api/**',r=>{
   const u=new URL(r.request().url());let data;
   if(u.pathname==='/api/lvm/info')data={ok:true,vgs:[{name:'vg_data',free:'120G',lvs:[{name:'data',size:'8T'}]}],snaps:[],free_loops:['/dev/loop0'],overlay_free:'90G'};
   else if(u.pathname==='/api/btrfs/scan')data={ok:true,volumes:[]};
   else if(u.pathname==='/api/volume/occupants')data={ok:true,mount:'/volume2',mounts:['/volume2'],total:0,services:[],sessions:[],loose:[],complete:true};
   else if(u.pathname==='/api/bcache/recovery')data={ok:true,items:[],jobs:[]};
   else if(u.pathname==='/api/wake/info')data={ok:true,arch:'aarch64',supported:true,installed:true,running:false,total:9000,limit:1073741824,sizes:{plain:9000}};
   else if(u.pathname==='/api/btdu/info')data={ok:true,architecture:'x86_64',version:'0.7.2',path:'/root/btdu-static-x86_64',mounts:['/volume2'],installed:true};
   else return r.fallback();
   return r.fulfill({json:{ok:true,data}});
  });
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();
  async function styles(){return p.evaluate(()=>{
   const css=s=>getComputedStyle(document.querySelector(s));
   const pane=css('#files-pane'),body=css('#body-tool'),nav=css('.pane-tabs'),title=css('#tool-title');
   return{pane:pane.backgroundColor,body:body.backgroundColor,nav:nav.backgroundColor,title:title.color};
  });}
  async function shot(name){await p.locator(':focus').evaluateAll(els=>els.forEach(e=>e.blur()));await p.mouse.move(0,0);const box=await p.locator('#files-pane').boundingBox();await p.screenshot({path:path.join(output,name+'.png'),clip:{x:box.x,y:box.y,width:box.width,height:Math.min(660,box.height)}});}
  for(const theme of ['dark','carbonfox','kanagawa','rosepine','obsidian','light','edge','porcelain','linen','mist','sage']){
   await p.selectOption('#theme-select', theme);
   const palette=await p.evaluate(()=>{
     const css=getComputedStyle(document.body);
     const rgb=key=>{const el=document.createElement('span');el.style.color=css.getPropertyValue('--'+key);document.body.append(el);const value=getComputedStyle(el).color;el.remove();return value;};
     return {surface:rgb('panel'),tab:rgb('sel-bg'),card:rgb('panel-2'),accent:rgb('tools-accent'),ink:rgb('tools-on-accent')};
   });
   surfaces.add(palette.surface);
   for(const id of ['files','device','tool']) {
     await p.locator('#tab-'+id).click();
     assert.equal(await p.locator('#body-'+id).evaluate(el=>getComputedStyle(el).backgroundColor),palette.surface,theme+'/'+id);
   }
   for(const width of [264,340]){
    await p.locator('#files-pane').evaluate((el,w)=>el.style.cssText=`width:${w}px;max-width:${w}px;min-width:0;flex:0 0 ${w}px`,width);
    const home=await styles();assert.equal(home.pane,palette.surface);assert.equal(home.body,home.pane);
    assert(contrast(home.title,home.body)>=4.5,`${theme}: title contrast`);
    if(width===340&&['rosepine','carbonfox','light','linen'].includes(theme))await shot(`tools-home-${theme}`);
    let reference;
    for(const [module,loaded,automatic] of [['snapshot','#snap-vg',false],['btrfs','#btrfs-health',false],['volscan','#volscan-mount',false],['recovery','.rc-card',true],['btdu','#btdu-mount',true],['wake','#wake-start:enabled',true]]){
     await p.locator(`[data-module="${module}"]`).click();if(!automatic)await p.locator('#tool-detect:visible').click();await p.locator(loaded).first().waitFor();
     if(module==='snapshot'||module==='volscan') await p.locator('#tool-log .tool-line.ok').first().waitFor();
     const current=await styles();assert.deepEqual(current,home,`${theme}/${module}: opening a tool must not change panel style`);
     const layout=await p.locator('#body-tool').evaluate(el=>{
       const head=el.querySelector('.tool-heading'), card=el.querySelector('.tool-card,.bf-summary,.wake-box,.rc-card');
       const style=getComputedStyle(card), log=el.querySelector('.tool-log-box .tool-line.ok');
       const field=el.querySelector('select'), create=el.querySelector('#snap-create:disabled');
       return {common:[head.offsetHeight,el.querySelector('#tool-subtitle').innerText,style.backgroundColor,style.borderRadius,style.padding],
         log:log && [getComputedStyle(log).color,getComputedStyle(log.closest('details')).backgroundColor,getComputedStyle(log.parentElement).backgroundColor],
         field:field?.offsetHeight,disabled:create && getComputedStyle(create).backgroundColor};
     });
     reference ??= layout.common;
     assert.deepEqual(layout.common,reference,`${theme}/${width}/${module}: shared header and card geometry`);
     assert(layout.common[1].includes('192.0.2.22'));
     if(layout.field) assert.equal(layout.field,36);
     if(layout.disabled) assert.notEqual(layout.disabled,palette.accent,'Disabled and primary must be distinguishable');
     if(module==='volscan'||module==='snapshot') {
       assert.deepEqual(layout.log,[home.title,palette.card,'rgba(0, 0, 0, 0)'],`${theme} log must follow panel text and card, not terminal colors`);
       assert(contrast(layout.log[0],layout.log[1])>=4.5);
     }
     const back=await p.locator('#tool-back').evaluate(el=>{
       const r=el.getBoundingClientRect(),style=getComputedStyle(el),svg=el.querySelector('svg');
       const title=document.querySelector('#tool-title').getBoundingClientRect();
       return {label:el.textContent,left:r.left-title.left,gap:title.top-r.bottom,width:r.width,height:r.height,
         overflow:el.scrollWidth>el.clientWidth+1,border:style.borderTopStyle,bg:style.backgroundColor,
         text:style.color,icon:getComputedStyle(svg).color,arrow:svg.getBoundingClientRect().width};
     });
     assert.equal(back.label,'返回工具列表');
     assert(back.left===0 && back.gap>=13 && back.height>=33 && back.width<width-32 && !back.overflow,JSON.stringify(back));
     assert.equal(back.border,'solid');assert.equal(back.arrow,17);
     assert.equal(back.bg,palette.tab);
     assert(contrast(back.text,back.bg)>=4.5 && contrast(back.icon,back.bg)>=3);
     assert(await p.locator('#tool-body').evaluate(e=>e.scrollWidth<=e.clientWidth+1),`${theme}/${width}/${module}: overflow`);
     if(module==='wake'){
      const button=p.locator('#wake-info');
      const pos=await button.evaluate(b=>{
       const r=b.getBoundingClientRect(),t=document.querySelector('#tool-title').getBoundingClientRect(),
         h=b.parentElement.getBoundingClientRect(),c=getComputedStyle(b);
       return {gap:r.left-t.right,edge:h.right-r.right,dy:Math.abs((r.top+r.bottom-t.top-t.bottom)/2),
          width:r.width,height:r.height,bg:c.backgroundColor,text:c.color,icon:getComputedStyle(b.querySelector('svg')).color};
      });
      assert(pos.gap>=7 && pos.edge<1 && pos.dy<1 && pos.width>=64 && pos.height>=32, JSON.stringify(pos));
      assert(contrast(pos.text,pos.bg)>=4.5 && contrast(pos.icon,pos.bg)>=3);
      if(width===340 && ['rosepine','carbonfox','light','linen'].includes(theme))await shot(`tools-wake-${theme}`);
     }else assert.equal(await p.locator('#wake-info,.wake-heading').count(),0);
     if(module==='btdu'){
      // A compact home row can leave the pointer on the copy button after navigation.
      await p.mouse.move(0,0);
      await p.locator('#btdu-copy').evaluate(async el=>{
       getComputedStyle(el).backgroundColor;
       await Promise.allSettled(el.getAnimations().map(animation=>animation.finished));
      });
      const colors=await p.evaluate(()=>{
       const css=s=>getComputedStyle(document.querySelector(s));
       return{card:css('.volume-field').backgroundColor,button:css('#btdu-copy').backgroundColor,text:css('#btdu-copy').color,label:css('#btdu-copy span').color,note:css('#btdu-mount-note').color};
      });
      assert.equal(colors.card,palette.card);
      assert.equal(colors.button,palette.accent);
      assert.equal(colors.text,palette.ink);assert.equal(colors.label,colors.text);
      assert(contrast(colors.text,colors.button)>=4.5);assert(contrast(colors.note,colors.card)>=4.5,theme+' note '+JSON.stringify(colors));
      assert(await p.locator('#btdu-install').isDisabled()); await p.locator('#btdu-mount').focus();await p.keyboard.press('Tab');
      assert(await p.locator('#btdu-copy').evaluate(e=>e===document.activeElement));
      await p.waitForFunction(()=>getComputedStyle(document.querySelector('#btdu-copy')).outlineWidth==='2px');
      if(width===340&&['rosepine','carbonfox','light','linen'].includes(theme))await shot(`tools-btdu-${theme}`);
     }
     report.views.push({theme,width,module});await p.locator('#tool-back').click();
     assert.equal(await p.locator('#wake-info,.wake-heading').count(),0);
    }
   }
  }
  assert.equal(surfaces.size,11,'Every theme must have its own panel surface');assert.deepEqual(f.evidence.pageErrors,[]);report.passed=true;console.log(`PASS ${report.views.length} tool appearances, shared panel colors, reference palette, contrast and keyboard focus`);
 }finally{if(f){report.errors=f.evidence.pageErrors;await f.close();}await browser.close();fs.writeFileSync(path.join(output,'tools-appearance-ui.json'),JSON.stringify(report,null,2));}
})().catch(e=>{console.error(e);process.exitCode=1;});
