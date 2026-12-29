'use strict';
const fs=require('node:fs'), path=require('node:path'), Module=require('node:module'), assert=require('node:assert/strict');
const harness=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harness,module); h.filename=harness; h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harness);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={checks:[],errors:[]};
async function main(){
  fs.mkdirSync(output,{recursive:true});
  const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH}); setBrowser(browser);
  const check=async(name,fn)=>{await fn();report.checks.push(name);console.log('PASS '+name);};
  let f;
  try{
    f=await fixture(); const p=f.page;
    const name='20261116-093946-123abcd.snap', host='小达-12345678', sn='E60112J618107624';
    const segment={name,start:name.slice(0,-5),size:123,mtime:1794800000,active:true,device_sns:[]};
    const hosts=[{dir:host,segs:[segment,{...segment,name:'legacy.snap',start:'legacy',device_sns:[]}]}];
    await f.context.route('**/api/termsnap/**',async route=>{
      const u=new URL(route.request().url());
      const ok=data=>route.fulfill({json:{ok:true,data}});
      if(u.pathname.endsWith('/list'))return ok({hosts});
      if(u.pathname.endsWith('/lines'))return ok({lines:['original transcript'],total_lines:1,start:0});
      if(u.pathname.endsWith('/identity'))return ok({export_name:`20261116-093946_小达_${sn}.txt`});
      return ok({});
    });
    await p.locator('#side-tab-snap').click();
    await p.evaluate(()=>SnapMgr.refreshList());
    await p.evaluate(({host,name})=>SnapMgr.open(host,name),{host,name});
    await p.waitForFunction(()=>SnapMgr.tabs[SnapMgr.currentKey()]?.loaded);
    await check('late device SN updates existing record name and open tab without losing view',async()=>{
      segment.device_sns=[sn];
      await p.evaluate(()=>SnapMgr.refreshList());
      assert.match(await p.locator('#snap-list .snap-seg-card').first().getAttribute('title'),new RegExp(sn));
      assert.match(await p.locator('#term-title').textContent(),new RegExp(sn));
      assert.match(await p.locator('.snap-tab.active').getAttribute('title'),new RegExp(sn));
      assert.match((await p.evaluate(()=>SnapMgr.openedInfos()))[0].label,new RegExp(sn));
      assert.equal(await p.locator('.snap-replay:visible').textContent(),'original transcript');
    });
    await check('SN filter identifies the right segment without including legacy siblings',async()=>{
      await p.locator('#snap-filter').fill(sn.toLowerCase());
      assert.equal(await p.locator('#snap-list .snap-seg-card').count(),1);
      assert.equal(await p.locator('#snap-list .snap-seg-card').getAttribute('data-name'),name);
      await p.locator('#snap-filter').fill('');
      assert.equal(await p.locator('#snap-list .snap-seg-card').count(),2);
    });
    await check('legacy record keeps original name',async()=>{
      assert.doesNotMatch(await p.locator('#snap-list [data-name="legacy.snap"]').getAttribute('title'),new RegExp(sn));
    });
    await check('TXT export replaces random suffix with SN',async()=>{
      await p.evaluate(()=>{window.pywebview.api.pick_save_path=async name=>{window.snExportName=name;return null;};});
      await p.locator('.snap-export-actions summary').click();
      await p.locator('#snap-export').click();
      await p.waitForFunction(()=>!!window.snExportName);
      assert.equal(await p.evaluate(()=>window.snExportName),`20261116-093946_小达_${sn}.txt`);
    });
    await check('blank record label displays time and SN without host fallback',async()=>{
      segment.label='';
      await p.evaluate(()=>SnapMgr.refreshList());
      const title=await p.locator('#snap-list .snap-seg-card').first().getAttribute('title');
      assert.match(title,new RegExp(`20261116-093946_${sn}`));
      assert.doesNotMatch(title,/小达|12345678|未知主机/);
      assert.match(await p.locator('.snap-tab.active').getAttribute('title'),new RegExp(`20261116-093946_${sn}`));
      delete segment.label;
      await p.evaluate(()=>SnapMgr.refreshList());
    });
    await check('record names escape untrusted device text',async()=>{
      segment.device_sns=['<img src=x onerror="window.snXss=true">'];
      await p.evaluate(()=>SnapMgr.refreshList());
      assert.equal(await p.locator('#snap-list img,.snap-tab img').count(),0);
      assert.equal(await p.evaluate(()=>window.snXss),undefined);
    });
    segment.device_sns=[sn]; await p.evaluate(()=>SnapMgr.refreshList());
    await check('long SN stays inside narrow sidebar and is available in tooltip',async()=>{
      await p.setViewportSize({width:1100,height:760});
      const geometry=await p.locator('#snap-list').evaluate(e=>({client:e.clientWidth,scroll:e.scrollWidth}));
      assert(geometry.scroll<=geometry.client+1,JSON.stringify(geometry));
      assert.match(await p.locator('#snap-list .snap-seg-card').first().getAttribute('title'),new RegExp(sn));
      await p.screenshot({path:path.join(output,'recording-sn.png')});
    });
    report.passed=true;
  }catch(e){report.errors.push(String(e.stack||e));throw e;}
  finally{await browser.close();fs.writeFileSync(path.join(output,'browser-results.json'),JSON.stringify(report,null,2));}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
