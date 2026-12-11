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
  f=await fixture();const p=f.page, requests=[], installed=new Set();let release,arrived,infoRelease,infoArrived,failInstall=false,failInfo=false;
  const mounts={'fixture-a':['/volume1',"/volume3's data"],'fixture-b':['/volume2']};
  await p.setViewportSize({width:1800,height:1000});
  const info=s=>({ok:true,architecture:s==='fixture-a'?'x86_64':'aarch64',version:'0.7.2',path:'/root/btdu-static-'+(s==='fixture-a'?'x86_64':'aarch64'),mounts:mounts[s],installed:installed.has(s)});
  await f.context.route('**/api/btdu/**',async r=>{
   const u=new URL(r.request().url()),s=u.searchParams.get('sid');requests.push({path:u.pathname,sid:s,mount:u.searchParams.get('mount')});
   if(u.pathname.endsWith('/install')){
    const already=installed.has(s);if(arrived)arrived();if(release)await release.promise;
    if(failInstall)return r.fulfill({json:{ok:false,message:'sudo denied'}});
    installed.add(s);return r.fulfill({json:{ok:true,data:{...info(s),already_installed:already,msg:already?'已存在工具，无需重复注入':'注入成功'}}});
   }
   const data={...info(s),mounts:[...mounts[s]]},gate=infoRelease,notify=infoArrived;
   infoRelease=infoArrived=null;if(notify)notify();if(gate)await gate;
   if(failInfo)return r.fulfill({json:{ok:false,message:'detector unavailable'}});
   await r.fulfill({json:{ok:true,data}});
  });
  const select=async s=>{await p.locator(`.session-item[data-sid="${s}"] .name`).click();await p.locator('#tab-tool').click();};
  const open=async()=>{await p.locator('#tool-back').click();await p.locator('[data-module="btdu"]').click();await p.locator('#btdu-mount').waitFor();};
  const toast=async title=>p.locator(`#toasts .toast[data-title="${title}"]`).waitFor();
  await select('fixture-a');await p.locator('[data-module="btdu"]').click();await p.locator('#btdu-mount').waitFor();
  assert(await p.locator('#btdu-copy').isDisabled());assert(!(await p.locator('#tool-detect').isVisible()));assert(!(await p.locator('#tool-subtitle').isVisible()));
  assert.equal(requests.filter(r=>r.path.endsWith('/info')).length,1,'Opening automatically detects once');
  assert(!(await p.locator('#tool-body').innerText()).includes('x86_64'));
  assert.equal(await p.locator('#btdu-command').count(),0);assert.equal(await p.locator('#btdu-volume-note').innerText(),'仅显示 Btrfs 卷');
  let ready;const seen=new Promise(r=>ready=r);arrived=ready;let done;release={promise:new Promise(r=>done=r)};
  await p.locator('#btdu-install').click();await seen;assert(await p.locator('#btdu-install').isDisabled());assert(await p.locator('#btdu-copy').isDisabled());
  assert.equal(await p.locator('#tool-task').count(),0,'Injection uses compact status, not verbose task metadata');
  await select('fixture-b');assert.equal(await p.locator('#tool-title').innerText(),'工具列表');assert.equal(await p.locator('#btdu-mount').count(),0);
  await p.locator('[data-module="btdu"]').click();await p.locator('#btdu-mount').waitFor();
  assert.equal(await p.locator('#btdu-mount').inputValue(),'/volume2');
  done();await p.waitForTimeout(180);release=arrived=null;
  assert.equal(await p.locator('#btdu-mount').inputValue(),'/volume2','Late A injection cannot draw into B');
  assert(await p.locator('#btdu-copy').isDisabled());assert.equal(await p.locator('#toasts .toast[data-title="注入成功"]').count(),0,'Background A cannot toast in B');
  await select('fixture-a');await p.locator('#btdu-copy').waitFor();assert(!(await p.locator('#btdu-copy').isDisabled()));
  assert.equal(await p.locator('#btdu-mount').inputValue(),'/volume1');
  await p.evaluate(()=>Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:async text=>window.__btduClipboard=text}));
  await p.locator('#btdu-copy').click();await toast('复制成功');
  assert.equal(await p.evaluate(()=>window.__btduClipboard),'/root/btdu-static-x86_64 /volume1');
  assert.equal(await p.locator('#toasts .toast[data-title="复制成功"] .t-msg').innerText(),'');
  assert.deepEqual(requests.filter(r=>r.path.endsWith('/install')).map(r=>r.sid),['fixture-a']);
  await p.locator('#btdu-mount').selectOption("/volume3's data");await p.locator('#btdu-copy').click();
  assert.equal(await p.evaluate(()=>window.__btduClipboard),"/root/btdu-static-x86_64 '/volume3'\\''s data'");
  await select('fixture-b');assert.equal(await p.locator('#btdu-mount').inputValue(),'/volume2');
  await select('fixture-a');assert.equal(await p.locator('#btdu-mount').inputValue(),"/volume3's data",'Returning to the same session restores only its selection');
  await open();assert.equal(await p.locator('#btdu-mount').inputValue(),"/volume3's data");
  await p.locator('#btdu-install').click();await toast('已存在工具，无需重复注入');
  await p.locator('#toasts .toast[data-title="已存在工具，无需重复注入"]').waitFor({state:'hidden',timeout:5000});
  report.checks.push('Automatic detection, no command preview, clipboard quoting, existing-tool notice and independent per-session selection');

  mounts['fixture-a']=['/home','/volume4'];await open();await p.locator('#btdu-mount').selectOption('/home');
  mounts['fixture-a']=['/volume4'];await open();assert.equal(await p.locator('#btdu-mount').inputValue(),'/volume4','Filtered home selection must fall back to an available volume');
  assert.equal(await p.locator('#btdu-mount option[value="/home"]').count(),0);
  await p.locator('#btdu-copy').click();assert.equal(await p.evaluate(()=>window.__btduClipboard),'/root/btdu-static-x86_64 /volume4');
  await p.evaluate(()=>{window.__originalBtduCopy=Status.copyText;Status.copyText=async()=>false;});
  await p.locator('#btdu-copy').click();await toast('复制失败');await p.evaluate(()=>Status.copyText=window.__originalBtduCopy);
  report.checks.push('Filtered home selection falls back to a storage volume; changed mount validation and clipboard failure');

  await select('fixture-b');mounts['fixture-b']=[];await open();
  assert(await p.locator('#btdu-mount').isDisabled());assert(await p.locator('#btdu-copy').isDisabled());assert(!(await p.locator('#btdu-install').isDisabled()));
  failInstall=true;await p.locator('#btdu-install').click();await toast('注入失败');await p.waitForFunction(()=>!document.querySelector('#btdu-install').disabled);
  assert((await p.locator('#btdu-result').innerText()).includes('sudo denied'));assert(await p.locator('#btdu-copy').isDisabled());
  failInstall=false;await p.locator('#btdu-install').click();await toast('注入成功');await p.waitForFunction(()=>!document.querySelector('#btdu-install').disabled);
  assert(await p.locator('#btdu-copy').isDisabled(),'No Btrfs volume never enables copy');
  report.checks.push('No Btrfs volume, injection success/failure and disabled copy');

  await select('fixture-a');failInfo=true;await p.locator('#tool-back').click();await p.locator('[data-module="btdu"]').click();
  await p.waitForFunction(()=>document.querySelector('#tool-body').textContent.includes('detector unavailable'));
  failInfo=false;await open();
  let infoDone,infoReady;infoRelease=new Promise(r=>infoDone=r);const infoSeen=new Promise(r=>infoReady=r);infoArrived=infoReady;
  await p.locator('#tool-back').click();await p.locator('[data-module="btdu"]').click();await infoSeen;
  await p.locator('#tool-back').click();const before=await p.locator('#tool-body').innerHTML();
  infoDone();await p.waitForTimeout(150);infoRelease=infoArrived=null;
  assert.equal(await p.locator('#tool-body').innerHTML(),before,'Late automatic detection cannot replace tool list');
  await p.locator('[data-module="btdu"]').click();await p.locator('#btdu-mount').waitFor();
  report.checks.push('Failed auto detection can retry by reopening; late probes do not overwrite navigation');
  await p.evaluate(()=>{const original=window.__toolSessionInfo;window.__toolSessionInfo=s=>({...original(s),toolToken:'new-connection'});Tool.onReconnect('fixture-a');});
  await p.locator('#btdu-mount').waitFor();assert.equal(await p.locator('#btdu-result').innerText(),'');report.checks.push('Same-session reconnect detects with current connection token');
  await p.evaluate(()=>document.querySelectorAll('#toasts .toast').forEach(e=>e.remove()));
  for(const theme of ['light','dark','carbonfox','kanagawa','rosepine','edge','obsidian','porcelain','linen','mist','sage']){
   await p.evaluate(t=>document.documentElement.dataset.theme=t,theme);
   for(const width of [264,340]){
    await p.locator('#sftp-pane').evaluate((e,w)=>e.style.cssText=`width:${w}px;max-width:${w}px;min-width:0;flex:0 0 ${w}px`,width);
    assert(await p.locator('.btdu-form').evaluate(e=>e.scrollWidth<=e.clientWidth+1),`${theme}/${width} overflow`);
    assert.equal(await p.locator('#tool-body button').count(),2);
   }
   if(['carbonfox','light'].includes(theme))await p.locator('#sftp-pane').screenshot({path:path.join(output,`btdu-${theme}.png`)});
  }
  await p.evaluate(()=>document.documentElement.dataset.theme='carbonfox');
  await p.locator('#sftp-pane').evaluate(e=>e.style.cssText='width:300px;max-width:300px;min-width:0;flex:0 0 300px');
  await p.locator('#sftp-pane').screenshot({path:path.join(output,'btdu-injected.png')});
  report.checks.push('11 themes at 264/340px, only volume selector and two actions');

  let oldDone,oldReady;infoRelease=new Promise(r=>oldDone=r);const oldSeen=new Promise(r=>oldReady=r);infoArrived=oldReady;
  await p.locator('#tool-back').click();await p.locator('[data-module="btdu"]').click();await oldSeen;
  mounts['fixture-a']=['/volume-new-connection'];
  await p.evaluate(()=>{const original=window.__toolSessionInfo;window.__toolSessionInfo=s=>({...original(s),toolToken:'connection-3'});Tool.onReconnect('fixture-a');});
  await p.waitForFunction(()=>document.querySelector('#btdu-mount')?.value==='/volume-new-connection');
  oldDone();await p.waitForTimeout(150);assert.equal(await p.locator('#btdu-mount').inputValue(),'/volume-new-connection','Old connection response cannot restore a removed mount');
  let removedDone,removedReady;infoRelease=new Promise(r=>removedDone=r);const removedSeen=new Promise(r=>removedReady=r);infoArrived=removedReady;
  await p.locator('#tool-back').click();await p.locator('[data-module="btdu"]').click();await removedSeen;
  await select('fixture-b');const bHtml=await p.locator('#tool-body').innerHTML();await p.evaluate(()=>Tool.drop('fixture-a'));
  removedDone();await p.waitForTimeout(150);assert.equal(await p.locator('#tool-body').innerHTML(),bHtml);
  await select('fixture-a');assert.equal(await p.locator('#tool-title').innerText(),'工具列表','Removed session state cannot be revived by late responses');
  report.checks.push('Old connection response and removed-session response cannot replace or revive state');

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
