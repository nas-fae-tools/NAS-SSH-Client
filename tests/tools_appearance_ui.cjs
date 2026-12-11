'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={passed:false,views:[],errors:[]};
const darkThemes=new Set(['dark','carbonfox','kanagawa','rosepine','obsidian']);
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
   else if(u.pathname==='/api/btdu/info')data={ok:true,architecture:'x86_64',version:'0.7.2',path:'/root/btdu-static-x86_64',mounts:['/volume2'],installed:true};
   else return r.fallback();
   return r.fulfill({json:{ok:true,data}});
  });
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();
  async function styles(){return p.evaluate(()=>{
   const css=s=>getComputedStyle(document.querySelector(s));
   const pane=css('#sftp-pane'),body=css('#body-tool'),nav=css('.pane-tabs'),title=css('#tool-title');
   return{pane:pane.backgroundColor,body:body.backgroundColor,nav:nav.backgroundColor,title:title.color};
  });}
  async function shot(name){await p.locator(':focus').evaluateAll(els=>els.forEach(e=>e.blur()));await p.mouse.move(0,0);const box=await p.locator('#sftp-pane').boundingBox();await p.screenshot({path:path.join(output,name+'.png'),clip:{x:box.x,y:box.y,width:box.width,height:Math.min(660,box.height)}});}
  for(const theme of ['dark','carbonfox','kanagawa','rosepine','obsidian','light','edge','porcelain','linen','mist','sage']){
   await p.evaluate(t=>document.documentElement.dataset.theme=t,theme);
   const dark=darkThemes.has(theme),expectedSurface=dark?'rgb(27, 30, 29)':'rgb(246, 250, 247)';
   for(const width of [264,340]){
    await p.locator('#sftp-pane').evaluate((el,w)=>el.style.cssText=`width:${w}px;max-width:${w}px;min-width:0;flex:0 0 ${w}px`,width);
    const home=await styles();assert.equal(home.pane,expectedSurface);assert.equal(home.body,home.pane);
    assert(contrast(home.title,home.body)>=4.5,`${theme}: title contrast`);
    if(width===340&&['carbonfox','light'].includes(theme))await shot(`tools-home-${theme}`);
    for(const [module,loaded,automatic] of [['snapshot','#snap-vg',false],['btrfs','#btrfs-health',false],['volscan','#volscan-mount',false],['recovery','.rc-card',true],['btdu','#btdu-mount',true]]){
     await p.locator(`[data-module="${module}"]`).click();if(!automatic)await p.locator('#tool-detect').click();await p.locator(loaded).first().waitFor();
     const current=await styles();assert.deepEqual(current,home,`${theme}/${module}: opening a tool must not change panel style`);
     assert(await p.locator('#tool-body').evaluate(e=>e.scrollWidth<=e.clientWidth+1),`${theme}/${width}/${module}: overflow`);
     if(module==='btdu'){
      const colors=await p.evaluate(()=>{
       const css=s=>getComputedStyle(document.querySelector(s));
       return{card:css('.btdu-volume-card').backgroundColor,button:css('#btdu-copy').backgroundColor,text:css('#btdu-copy').color,label:css('#btdu-copy span').color,note:css('#btdu-volume-note').color};
      });
      assert.equal(colors.card,dark?'rgb(37, 44, 39)':'rgb(237, 244, 239)');
      assert.equal(colors.button,dark?'rgb(97, 211, 150)':'rgb(35, 120, 78)');
      assert.equal(colors.text,dark?'rgb(16, 34, 24)':'rgb(255, 255, 255)');assert.equal(colors.label,colors.text);
      assert(contrast(colors.text,colors.button)>=4.5);assert(contrast(colors.note,colors.card)>=4.5);
      await p.locator('#btdu-install').focus();await p.keyboard.press('Tab');
      assert(await p.locator('#btdu-copy').evaluate(e=>e===document.activeElement));
      await p.waitForFunction(()=>getComputedStyle(document.querySelector('#btdu-copy')).outlineWidth==='2px');
      if(width===340&&['carbonfox','light'].includes(theme))await shot(`tools-btdu-${theme}`);
     }
     report.views.push({theme,width,module});await p.locator('#tool-back').click();
    }
   }
  }
  assert.deepEqual(f.evidence.pageErrors,[]);report.passed=true;console.log(`PASS ${report.views.length} tool appearances, shared panel colors, reference palette, contrast and keyboard focus`);
 }finally{if(f){report.errors=f.evidence.pageErrors;await f.close();}await browser.close();fs.writeFileSync(path.join(output,'tools-appearance-ui.json'),JSON.stringify(report,null,2));}
})().catch(e=>{console.error(e);process.exitCode=1;});
