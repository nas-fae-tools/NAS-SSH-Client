'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={layouts:[],requests:[],errors:[]};
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});setBrowser(browser);let f;
 try {
  fs.mkdirSync(output,{recursive:true}); f=await fixture();const p=f.page;
  const volume={num:'1',mount:'/volume1',short:'volume1',health:'ok',data:{pct:48},unalloc_h:'1.8 TB',used:'4.2 TB',size:'8 TB',use_pct:'52%',balance:{state:'running',progress:{pct:28,done:28,total:100}}};
  const lvm={ok:true,vgs:[{name:'vg_data_long_name',free:'120G',lvs:[{name:'lv_data',size:'8T'}]}],snaps:[{vg:'vg_data_long_name',name:'snapshot_20261113',origin:'lv_data',size:'9G',origin_mounted:false}],free_loops:['/dev/loop0'],overlay_free:'90G'};
  await f.context.route('**/api/lvm/info?**',r=>{report.requests.push(r.request().url());return r.fulfill({json:{ok:true,data:lvm}});});
  await f.context.route('**/api/btrfs/**',r=>{report.requests.push(r.request().url());return r.fulfill({json:{ok:true,data:{volumes:[volume]}}});});
  await f.context.route('**/api/volume/occupants?**',r=>{report.requests.push(r.request().url());return r.fulfill({json:{ok:true,data:{mount:'/volume1',mounts:['/volume1','/volume2'],total:2,services:[{unit:'docker.service',count:1},{unit:'smbd.service',count:1}],sessions:[],loose:[]}}});});
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();
  const modules=[['snapshot','LVM 快照','#snap-vg'],['btrfs','BTRFS 平衡','.bf-vol-card'],['volscan','卷占用扫描','#volscan-mount']];
  for(const theme of ['dark','carbonfox','kanagawa','rosepine','obsidian','light','edge','porcelain','linen','mist','sage']) {
   await p.selectOption('#theme-select',theme);
   for(const width of [220,300,420]) {
    await p.locator('#files-pane').evaluate((el,w)=>el.style.width=w+'px',width);
    for(const [module,title,loaded] of modules) {
     await p.locator(`[data-module="${module}"]`).focus();await p.keyboard.press('Enter');
     assert.equal(await p.locator('#tool-title').textContent(),title);
     assert.equal(await p.locator('#tool-back').textContent(),'返回工具列表');
     await p.locator('#tool-detect:visible').click();await p.locator(loaded).first().waitFor();
     if(module==='btrfs') {await p.locator('.bf-vol-card').click();await p.locator('#btrfs-dusage').waitFor();}
     const layout=await p.locator('#body-tool').evaluate(root=>{
      const rect=id=>{const e=document.getElementById(id),r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,bottom:r.bottom,right:r.right,overflow:e.scrollWidth>e.clientWidth+1};};
      const pane=document.getElementById('files-pane').getBoundingClientRect();
      const controls=[...root.querySelectorAll('input,select,button')].filter(e=>e.offsetWidth).map(e=>{const r=e.getBoundingClientRect();return {id:e.id,left:r.left,right:r.right};});
      return {back:rect('tool-back'),title:rect('tool-title'),probe:rect('tool-detect'),body:rect('tool-body'),pane:{x:pane.x,right:pane.right},controls};
     });
     assert(layout.back.bottom<=layout.title.y && layout.title.right<=layout.probe.x && layout.probe.bottom<=layout.body.y,JSON.stringify(layout));
     assert(!layout.body.overflow,`${theme}/${width}/${module}: body overflows`);
     assert(!layout.back.overflow && !layout.probe.overflow);
     assert(layout.controls.every(c=>c.left>=layout.pane.x-1&&c.right<=layout.pane.right+1),JSON.stringify(layout.controls));
     assert(layout.back.w>=90 && layout.back.h>=27 && layout.probe.w>=40);
     const before=await p.locator('#tool-back').boundingBox();
     await p.locator('#tool-body').evaluate(el=>el.scrollTop=el.scrollHeight);
     assert.deepEqual(await p.locator('#tool-back').boundingBox(),before,'Back remains reachable while body scrolls');
     await p.locator('#tool-body').evaluate(el=>el.scrollTop=0);
     if(width===300&&['dark','light'].includes(theme)) {
      await p.waitForFunction(()=>!document.querySelector('#toasts .toast'),null,{timeout:22000});
      await p.locator('#files-pane').screenshot({path:path.join(output,`tools-${module}-${theme}.png`)});
     }
     await p.locator('#tool-back').click();
     assert.equal(await p.locator('.tool-module-card').count(),6);
     assert(!await p.locator('#tool-back').isVisible());assert(!await p.locator('#tool-detect').isVisible());
     report.layouts.push({theme,width,module});
    }
   }
  }
  assert(report.requests.every(url=>new URL(url).searchParams.get('sid')==='fixture-a'));
  // Switching SSH sessions restores each module's own header and return navigation.
  await p.locator('[data-module="snapshot"]').click();
  await p.locator('.session-item[data-sid="fixture-b"] .name').click();
  await p.locator('#tab-tool').click();assert.equal(await p.locator('#tool-title').textContent(),'工具列表');
  await p.locator('[data-module="volscan"]').click();
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();
  assert.equal(await p.locator('#tool-title').textContent(),'LVM 快照');
  report.errors=f.evidence.pageErrors;assert.deepEqual(report.errors,[]);
  assert(!f.evidence.requests.some(r=>r.method==='POST' && /lvm|btrfs|volume/.test(r.path)),'No mutating NAS operation in UI validation');
  console.log(`PASS ${report.layouts.length} layouts, probe routing, keyboard, fixed back and session restoration`);
 } catch(error) { if(f) await f.page.screenshot({path:path.join(output,'failure.png')});throw error; }
 finally {if(f)await f.close();await browser.close();fs.writeFileSync(path.join(output,'tool-navigation-ui.json'),JSON.stringify(report,null,2));}
})().catch(error=>{console.error(error);process.exitCode=1;});
