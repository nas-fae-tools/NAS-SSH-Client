'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harness=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harness,module);h.filename=harness;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harness);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={checks:[],errors:[]};
async function main(){
 fs.mkdirSync(output,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);
 const check=async(name,fn)=>{await fn();report.checks.push(name);console.log('PASS '+name);};
 try{
  const f=await fixture(),p=f.page,requests=[];let fail=false,live=false,offline=false;
  let cfg={host:'archive.example',port:22,username:'tester',path:'/records',enabled:true,password_saved:true,fingerprint:'SHA256:fixture'};
  await f.context.route('**/api/termsnap/archive**',async route=>{
   const u=new URL(route.request().url()),body=route.request().method()==='POST'?route.request().postDataJSON():null;
   requests.push({path:u.pathname,body});
   const ok=data=>route.fulfill({json:{ok:true,data}});
   if(u.pathname.endsWith('/configure')){
    await new Promise(r=>setTimeout(r,100));
    if(fail)return route.fulfill({json:{ok:false,message:'目标目录没有写入权限'}});
    cfg={...cfg,...body,password:undefined};return ok(cfg);
   }
   if(u.pathname.endsWith('/disable')){cfg.enabled=false;return ok(cfg);}
   if(u.pathname.endsWith('/upload'))return live?route.fulfill({json:{ok:false,message:'该会话正在记录，请断开连接后上传'}}):ok({queued:2});
   if(u.pathname.endsWith('/identity'))return ok({export_name:'20261116-141234_NAS_0123456789abcdef01234567.txt'});
   return ok({config:cfg,backed_up:1,offline:offline?'NAS 连接暂时不可用，记录已保存在本地，恢复连接后自动补传。':'',records:[{name:'<img src=x onerror="window.archiveXss=true">',record_id:'abcdef',waiting_network:offline,state:'截至本次断开的完整备份',path:'/records/2026/11/fixture.zip'}]});
  });
  await p.locator('#side-tab-snap').click();await p.locator('#archive-open').click();
  await check('loads saved target without password and without automatic writes',async()=>{
   await p.waitForFunction(()=>document.querySelector('#archive-host').value==='archive.example');
   assert.equal(await p.locator('#archive-password').inputValue(),'');assert(requests.every(r=>!r.body));
  });
  await check('remote names rendered as text',async()=>{
   assert.equal(await p.locator('#archive-recent img').count(),0);assert.equal(await p.evaluate(()=>window.archiveXss),undefined);
  });
  await check('offline status distinguishes local retention from backup success',async()=>{
   offline=true;
   await p.waitForFunction(()=>document.querySelector('#archive-status').textContent.includes('恢复连接后自动补传'));
   assert.match(await p.locator('#archive-recent').textContent(),/等待 NAS 恢复连接/);
   assert.equal(await p.locator('#archive-status').evaluate(e=>e.classList.contains('archive-error')),false);
   assert.equal(await p.locator('#archive-password').inputValue(),'');
   offline=false;
   await p.waitForFunction(()=>document.querySelector('#archive-status').textContent.includes('自动备份已开启'));
  });
  await check('polling keeps unsaved form edits',async()=>{
   await p.locator('#archive-host').fill('edited.example');await p.waitForTimeout(2700);
   assert.equal(await p.locator('#archive-host').inputValue(),'edited.example');
  });
  await check('business failure stays visible and preserves input',async()=>{
   fail=true;await p.locator('#archive-password').fill('fixture-input');await p.locator('#archive-save').click();
   await p.waitForFunction(()=>document.querySelector('#archive-status').textContent.includes('没有写入权限'));
   assert.equal(await p.locator('#archive-password').inputValue(),'fixture-input');
  });
  await check('save single flight and password cleared after success',async()=>{
   fail=false;const before=requests.filter(r=>r.path.endsWith('/configure')).length;
   await p.evaluate(()=>{document.querySelector('#archive-save').click();document.querySelector('#archive-save').click();});
   await p.waitForFunction(()=>document.querySelector('#archive-status').textContent.includes('配置已保存'));
   assert.equal(requests.filter(r=>r.path.endsWith('/configure')).length,before+1);
   assert.equal(await p.locator('#archive-password').inputValue(),'');
  });
  await check('year month and complete boundary explained in UI',async()=>{
   const text=await p.locator('#archive-modal').textContent();assert.match(text,/年 \/ 月/);assert.match(text,/断开后/);assert.match(text,/未成功备份/);
  });
  await p.locator('#archive-modal .modal').screenshot({path:path.join(output,'archive-light.png')});
  await check('narrow viewport dialog stays visible',async()=>{
   await p.setViewportSize({width:720,height:600});await p.evaluate(()=>document.documentElement.setAttribute('data-theme','dark'));
   const box=await p.locator('#archive-modal .modal').boundingBox();assert(box.x>=0&&box.x+box.width<=720);
   await p.locator('#archive-modal .modal').screenshot({path:path.join(output,'archive-dark-narrow.png')});
  });
  await check('manual queue and pause expose true status',async()=>{
   await p.locator('#archive-upload-all').click();await p.waitForFunction(()=>document.querySelector('#archive-status').textContent.includes('2 条'));
   await p.locator('#archive-disable').click();await p.waitForFunction(()=>document.querySelector('#archive-status').textContent.includes('已暂停'));
   assert.equal(await p.locator('#archive-enabled').isChecked(),false);
  });
  await check('closing clears password and polling',async()=>{
   await p.locator('#archive-password').fill('temporary');await p.locator('#archive-close').click();
   const before=requests.length;await p.waitForTimeout(2700);
   assert.equal(requests.length,before);assert.equal(await p.locator('#archive-password').inputValue(),'');
  });
  await check('active record upload refused with clear toast',async()=>{
   live=true;await p.evaluate(()=>RecordArchive.upload('nas-12345678','20261116-141234.snap'));
   assert.match(await p.locator('#toasts').textContent(),/断开连接/);
  });
  await check('TXT export filename includes start time and stable record ID',async()=>{
   await p.evaluate(()=>SnapMgr.open('nas-12345678','20261116-141234.snap'));
   await p.evaluate(()=>{window.pywebview.api.pick_save_path=async name=>{window.archiveExportName=name;return null;};});
   await p.locator('.snap-export-actions summary').click();
      await p.locator('#snap-export').click();
   await p.waitForFunction(()=>!!window.archiveExportName);
   assert.equal(await p.evaluate(()=>window.archiveExportName),'20261116-141234_NAS_0123456789abcdef01234567.txt');
  });
  report.passed=true;
 }catch(e){report.errors.push(String(e.stack||e));throw e;}
 finally{await browser.close();fs.writeFileSync(path.join(output,'browser-results.json'),JSON.stringify(report,null,2));}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
