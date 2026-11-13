'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={checks:[],errors:[],passed:false};
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});setBrowser(browser);let f;
 try {
  fs.mkdirSync(output,{recursive:true});f=await fixture();const p=f.page;
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();
  const cases=[
   ['snapshot','**/api/lvm/info?**',{ok:true,vgs:[],snaps:[]},'#snap-size'],
   ['btrfs','**/api/btrfs/scan?**',{volumes:[]},'#btrfs-health'],
   ['volscan','**/api/volume/occupants?**',{mount:'/volume1',mounts:['/volume1'],total:0},'#volscan-mount']
  ];
  for(const [module,pattern,data,loaded] of cases) {
   for(const mode of ['back','other-module','other-session','failure']) {
    if(await p.locator('#tool-back').isVisible())await p.locator('#tool-back').click();
    await p.locator(`[data-module="${module}"]`).click();
    let release,arrived;const gate=new Promise(r=>release=r),seen=new Promise(r=>arrived=r);
    const handler=async r=>{arrived();await gate;await r.fulfill({json:mode==='failure'?{ok:false,message:'delayed probe failure'}:{ok:true,data}});};
    await f.context.route(pattern,handler);
    await p.locator('#tool-detect').click();await seen;
    if(mode==='other-session') {
     await p.locator('.session-item[data-sid="fixture-b"] .name').click();await p.locator('#tab-tool').click();
    } else {
     await p.locator('#tool-back').click();
     if(mode==='other-module') await p.locator(`[data-module="${module==='snapshot'?'volscan':'snapshot'}"]`).click();
    }
    const before=await p.locator('#tool-body').innerHTML();release();
    await p.waitForTimeout(250);
    assert.equal(await p.locator('#tool-body').innerHTML(),before,`${module}/${mode}: late probe overwrote current page`);
    await f.context.unroute(pattern,handler);
    if(mode==='other-session') await p.locator('.session-item[data-sid="fixture-a"] .name').click();
    else {
     if(await p.locator('#tool-back').isVisible())await p.locator('#tool-back').click();
     await p.locator(`[data-module="${module}"]`).click();
    }
    if(mode!=='failure') await p.locator(loaded).first().waitFor();
    else assert(!/正在探测|正在扫描/.test(await p.locator('#tool-body').innerText()),'Inactive failed probe must not leave a permanent loading view');
    report.checks.push(`${module}/${mode}`);
   }
   // A late failure from the first click cannot replace a newer successful probe.
   const pending=[];
   const handler=r=>new Promise(resolve=>pending.push(async json=>{await r.fulfill({json});resolve();}));
   await f.context.route(pattern,handler);
   await p.locator('#tool-detect').click();
   while(pending.length<1)await p.waitForTimeout(10);
   await p.locator('#tool-detect').click();
   while(pending.length<2)await p.waitForTimeout(10);
   await pending[1]({ok:true,data});await p.locator(loaded).first().waitFor();
   await p.waitForFunction(()=>! /正在探测|正在扫描/.test(document.getElementById('tool-body').innerText));
   await p.waitForTimeout(100);
   const before=await p.locator('#tool-body').innerHTML();
   await pending[0]({ok:false,message:'obsolete failure'});await p.waitForTimeout(150);
   assert.equal(await p.locator('#tool-body').innerHTML(),before,`${module}: obsolete failure overwrote newer success`);
   await f.context.unroute(pattern,handler);report.checks.push(`${module}/out-of-order`);
  }
  report.errors=f.evidence.pageErrors;assert.deepEqual(report.errors,[]);report.passed=true;
  console.log(`PASS ${report.checks.length} pending probe navigation cases`);
 } finally {if(f)await f.close();await browser.close();fs.writeFileSync(path.join(output,'tool-probe-navigation-ui.json'),JSON.stringify(report,null,2));}
})().catch(error=>{console.error(error);process.exitCode=1;});
