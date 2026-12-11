'use strict';
// Shipped UI, offline SSH API fixtures. Includes compact recording navigation.
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={checks:[]};
(async()=>{
 fs.mkdirSync(output,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});setBrowser(browser);let f;
 try {
  f=await fixture();const p=f.page, requests=[], installed=new Set();let release,arrived;
  await p.setViewportSize({width:1800,height:1000});
  const info=s=>({ok:true,architecture:s==='fixture-a'?'x86_64':'aarch64',version:'0.7.2',path:'/root/btdu-static-'+(s==='fixture-a'?'x86_64':'aarch64'),mounts:[s==='fixture-a'?'/volume1':'/volume2'],installed:installed.has(s)});
  await f.context.route('**/api/btdu/**',async r=>{
   const u=new URL(r.request().url()),s=u.searchParams.get('sid');requests.push({path:u.pathname,sid:s,mount:u.searchParams.get('mount')});
   if(u.pathname.endsWith('/install')){if(arrived)arrived();if(release)await release.promise;installed.add(s);}
   await r.fulfill({json:{ok:true,data:{...info(s),msg:'btdu 已注入 /root 并校验通过'}}});
  });
  const select=async s=>{await p.locator(`.session-item[data-sid="${s}"] .name`).click();await p.locator('#tab-tool').click();};
  await select('fixture-a');await p.locator('[data-module="btdu"]').click();await p.locator('#tool-detect').click();await p.locator('#btdu-mount').waitFor();
  assert(await p.locator('#btdu-copy').isDisabled());assert((await p.locator('#tool-body').innerText()).includes('x86_64'));
  let ready;const seen=new Promise(r=>ready=r);arrived=ready;let done;release={promise:new Promise(r=>done=r)};
  await p.locator('#btdu-install').click();await seen;assert(await p.locator('#btdu-install').isDisabled());
  await select('fixture-b');await p.locator('[data-module="btdu"]').click();assert.equal(await p.locator('#btdu-mount').count(),0);
  done();await p.waitForTimeout(180);assert.equal(await p.locator('#btdu-mount').count(),0,'Late A injection cannot draw into B');
  await p.locator('#tool-detect').click();await p.locator('#btdu-mount').waitFor();assert((await p.locator('#tool-body').innerText()).includes('aarch64'));assert(await p.locator('#btdu-copy').isDisabled());
  await select('fixture-a');await p.locator('#btdu-copy').waitFor();assert(!(await p.locator('#btdu-copy').isDisabled()));
  assert.equal(await p.locator('#btdu-command').innerText(),'/root/btdu-static-x86_64 /volume1');
  await p.evaluate(()=>Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:async text=>window.__btduClipboard=text}));
  await p.locator('#btdu-copy').click();await p.waitForFunction(()=>document.querySelector('#toasts')?.textContent.includes('已复制'));
  assert.equal(await p.evaluate(()=>window.__btduClipboard),'/root/btdu-static-x86_64 /volume1');
  assert.deepEqual(requests.filter(r=>r.path.endsWith('/install')).map(r=>r.sid),['fixture-a']);
  await p.evaluate(()=>{Status.dismiss('目录视图不一致？');Status.dismiss('已复制');});
  await p.waitForFunction(()=>!document.querySelector('#toasts .toast'));
  await p.locator('#sftp-pane').screenshot({path:path.join(output,'btdu-injected.png')});report.checks.push('Architecture, injection, clipboard and session isolation');
  await p.evaluate(()=>{const original=window.__toolSessionInfo;window.__toolSessionInfo=s=>({...original(s),toolToken:'new-connection'});Tool.onReconnect('fixture-a');});
  await p.waitForTimeout(200);assert.equal(await p.locator('#btdu-result').innerText(),'');report.checks.push('Reconnect discards previous injection result');

  const lines=['root@nas:~# dmesg',...Array.from({length:300},(_,i)=>'kernel-'+i),'root@nas:~# echo done','done'];
  await f.context.route('**/api/termsnap/**',async r=>{
   const u=new URL(r.request().url());const reply=data=>r.fulfill({json:{ok:true,data}});
   if(u.pathname.endsWith('/lines')){
    const compact=u.searchParams.get('compact')==='1';
    return reply(compact?{lines:[lines[0],'',...lines.slice(201)],line_numbers:[1,2,...lines.slice(201).map((_,i)=>202+i)],folds:{1:{first:2,last:201,count:200}},source_total_lines:lines.length,total_lines:104,start:0}:{lines,total_lines:lines.length,start:0});
   }
   if(u.pathname.endsWith('/search'))return reply({matches:[{line:2,start:0,end:8}],match_total:1,total_lines:lines.length});
   return reply({hosts:[]});
  });
  await p.evaluate(()=>SnapMgr.open('fixture-record','long.snap'));await p.locator('.snap-output-fold').waitFor();
  assert.equal(await p.locator('.snap-text-line[data-line="2"]').count(),0);
  assert.equal(await p.locator('.snap-text-line[data-line="202"]').innerText(),'kernel-200');
  assert((await p.locator('.snap-replay:visible').innerText()).includes('echo done'));
  await p.locator('.snap-output-fold').click();await p.locator('.snap-text-line[data-line="2"]').waitFor();assert(await p.locator('#snap-full').isChecked());
  await p.locator('#snap-full').uncheck();await p.locator('.snap-output-fold').waitFor();
  await p.locator('#snap-q').fill('kernel-0');await p.waitForFunction(()=>document.querySelector('mark.snap-match-current')?.textContent==='kernel-0');
  assert.equal(await p.locator('mark.snap-match-current').evaluate(e=>e.closest('.snap-text-line').dataset.line),'2');
  await p.locator('#snap-q').fill('');await p.locator('.snap-output-fold').waitFor();
  await p.screenshot({path:path.join(output,'record-compact.png')});report.checks.push('Default 100-line tail, full expansion, original line numbers and searching folded output');
  assert.deepEqual(f.evidence.pageErrors,[]);report.passed=true;console.log(JSON.stringify(report));
 }finally{if(f)await f.close();await browser.close();fs.writeFileSync(path.join(output,'btdu-ui.json'),JSON.stringify(report,null,2));}
})().catch(e=>{console.error(e);process.exitCode=1;});
