'use strict';
// Actual source or packaged frontend. All NAS requests are intercepted offline.
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const repo=path.resolve(__dirname,'..');
const harnessPath=path.join(repo,'tests/focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(path.dirname(harnessPath));
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={scope:'Production frontend regression; all NAS/native requests intercepted offline',cases:[]};
const lvm=(vg='vg_a')=>({ok:true,vgs:[{name:vg,free:'100G',lvs:[{name:'data',size:'1T',lv_uuid:'origin-id'}]}],snaps:[{vg,name:'older-snap',lv_uuid:'original',binding:'binding-A',image:'/volume2/snap-1.img',data_percent:'0.00',origin:'other',size:'9G',origin_mounted:false}],free_loops:['/dev/loop9'],overlay_free:'100 GiB',overlay_limit_bytes:98*1024**3});
const volumes=[{device:'/dev/dm-1',num:'1',mount:'/volume1',short:'volume1',health:'ok',data:{pct:40},unalloc_h:'20G',used:'40G',size:'100G',use_pct:'40%',balance:{state:'none'}}];
const vol=(services=['alpha.service','beta.service'])=>({ok:true,complete:true,scan_id:'scan-a',scanned_at:Date.now()/1000,mount:'/volume1',mounts:['/volume1','/volume2'],total:services.length,services:services.map(unit=>({unit,count:1})),sessions:[],loose:[],containers:[],nfs:{exports:[],active:false}});
const json=(route,data)=>route.fulfill({json:{ok:true,data}});
async function setup(){
 const f=await fixture();f.calls=[];f.handlers={};
 const recovery = new Map();
 await f.context.route('**/api/**',async r=>{
  const u=new URL(r.request().url()),p=u.pathname;
  if(!/^\/api\/(lvm|snapshot|btrfs|volume)\//.test(p))return r.fallback();
  const entry={method:r.request().method(),path:p,query:Object.fromEntries(u.searchParams)};f.calls.push(entry);
  if(f.handlers[p])return f.handlers[p](r,u,entry);
  if(p==='/api/lvm/space')return json(r,{ok:true,overlay_free:'100 GiB',overlay_limit_bytes:98*1024**3});
  if(p==='/api/lvm/usage')return json(r,{snaps:lvm(u.searchParams.get('sid')==='fixture-b'?'vg_b':'vg_a').snaps});
  if(p==='/api/lvm/info')return json(r,lvm(u.searchParams.get('sid')==='fixture-b'?'vg_b':'vg_a'));
  const {sid,unit,action}=entry.query;
  if(p==='/api/volume/occupants')return json(r,{...vol(),device:'253:1',recovery:[...(recovery.get(sid)||[])]});
  if(p==='/api/volume/service'){
   const rows=(recovery.get(sid)||[]).filter(x=>x.unit!==unit);
   if(action==='stop')rows.push({unit,mount:'/volume1',device:'253:1',status:'stopped'});
   recovery.set(sid,rows);return json(r,{ok:true,msg:'fixture action succeeded'});
  }
  if(['/api/btrfs/scan','/api/btrfs/overview','/api/btrfs/balance/overview'].includes(p))return json(r,{ok:true,volumes});
  if(p==='/api/btrfs/balance/status')return json(r,{ok:true,task_id:'test-job',state:'running',progress:{pct:20,done:2,total:10},text:'Balance is running'});
  if(p==='/api/snapshot/restore/progress')return json(r,{status:'none'});
  if(p.startsWith('/api/snapshot/'))return json(r,{ok:true,msg:'fixture operation succeeded'});
  if(p==='/api/btrfs/balance/start')return json(r,{ok:true,task_id:'test-job',msg:'fixture started',log:'/tmp/fixture.log'});
  if(p==='/api/btrfs/info')return json(r,{ok:true,mount:'/volume1',data:{size_h:'90G',used_h:'45G',pct:50},warnings:[]});
  return json(r,{ok:true,msg:'fixture'});
 });
 await selectSession(f,'fixture-a');return f;
}
async function selectSession(f,s){await f.page.locator(`.session-item[data-sid="${s}"] .name`).click();await f.page.locator('#tab-tool').click();}
async function enter(f,m){const p=f.page;if(await p.locator('#tool-back').isVisible())await p.locator('#tool-back').click();await p.locator(`[data-module="${m}"]`).click();await p.locator('#tool-detect:visible').click();await p.locator(m==='snapshot'?'#snap-size':m==='volscan'?'#volscan-mount':'#btrfs-health').waitFor();if(m==='btrfs'){await p.locator('.bf-vol-card').first().click();await p.locator('#btrfs-dusage').waitFor();}}
async function prepareCreate(f){await enter(f,'snapshot');await f.page.selectOption('#snap-vg','vg_a');await f.page.selectOption('#snap-lv','data');}
async function stopAll(f){await f.page.locator('#volscan-stopall').click();await f.page.locator('#volscan-stopall-go').click();}
function deferred(){let resolve;const promise=new Promise(r=>resolve=r);return{promise,resolve};}
async function screenshot(f,name){await f.page.locator('#sftp-pane').screenshot({path:path.join(output,name+'.png')});}
async function test(name,fn){let f;try{f=await setup();const evidence=await fn(f);assert.deepEqual(f.evidence.pageErrors,[]);assert.deepEqual(f.evidence.violations,[]);report.cases.push({name,status:'PASS',evidence,calls:f.calls});console.log('PASS',name);}catch(e){report.cases.push({name,status:'TEST_ERROR',error:e.stack,calls:f?.calls});console.error('TEST_ERROR',name,e.message);if(f)await screenshot(f,'error-'+report.cases.length).catch(()=>{});}finally{if(f)await f.close();}}

(async()=>{
 fs.mkdirSync(output,{recursive:true});const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});setBrowser(browser);
 try{
  await test('Long service lists keep review and confirmation within reach',async f=>{
   const p=f.page;
   await p.setViewportSize({width:1280,height:760});
   const services=Array.from({length:20},(_,i)=>`media_index_worker_${i+1}.service`);
   f.handlers['/api/volume/occupants']=r=>json(r,{...vol([...services,'ctl_serv.service']),nfs:{active:true,exports:['/volume1/nfs']}});
   await enter(f,'volscan');await p.mouse.move(5,5);
   const inView=sel=>p.locator(sel).evaluate(el=>{
    const box=el.getBoundingClientRect(),area=document.getElementById('tool-body').getBoundingClientRect();
    return box.height>0 && box.top>=area.top && box.bottom<=area.bottom && box.right<=area.right;
   });
   const pane=p.locator('#sftp-pane'),review='#volscan-stopall',confirm='#volscan-stopall-go';
   for(const width of [320,232]){
    await pane.evaluate((el,w)=>el.style.cssText=`width:${w}px;max-width:${w}px;min-width:0;flex:0 0 ${w}px`,width);
    assert(await inView(review));assert.match(await p.innerText(review),/21 项/);
    assert.equal(await p.isVisible('.vol-candidates .vol-items'),false);
    if(width===320)await screenshot(f,'volume-compact');
    await p.click('.vol-candidates summary');assert(await inView(review));
    assert(await p.locator('.vol-candidates .vol-items').evaluate(el=>el.scrollHeight>el.clientHeight));
    await p.click(review);assert(await inView(confirm));assert(await inView('#volscan-stopall-cancel'));
    const list=p.locator('#volscan-stopall-banner ul');assert.equal(await list.locator('li').count(),21);
    assert.doesNotMatch(await list.innerText(),/ctl_serv/);assert.match(await list.innerText(),/NFS/);
    assert(await list.evaluate(el=>el.scrollHeight>el.clientHeight));assert(await p.isHidden(review));
    if(width===320)await screenshot(f,'volume-review');
    await list.evaluate(el=>el.scrollTop=el.scrollHeight);assert(await inView(confirm));
    await p.click('#volscan-stopall-cancel');await p.locator(review+':enabled').waitFor();
    assert.equal(await p.locator(confirm).count(),0);
   }
   assert(!f.calls.some(x=>x.path==='/api/volume/service'));
   return {actions:21, widths:[320,232]};
  });
  await test('Usage details toggle, refresh when reopened, and follow the selected volume',async f=>{
   const p=f.page, button=p.locator('#btrfs-info-btn'),panel=p.locator('#btrfs-volume-info');
   const warning='未分配空间较少；这不等于文件空间已满。';
   const vols=[{...volumes[0],health:'advise',health_msg:warning},{...volumes[0],device:'/dev/dm-2',mount:'/volume2',num:'2'}];
   f.handlers['/api/btrfs/overview']=r=>json(r,{ok:true,volumes:vols});
   let reads=0;
   f.handlers['/api/btrfs/info']=(r,u)=>json(r,{mount:u.searchParams.get('mount'),unalloc_h:`${++reads} MiB`,
    data:{used_h:'293.61 GiB',size_h:'293.98 GiB',pct:99.9},metadata:{used_h:'2.40 GiB',size_h:'3 GiB',pct:80},warnings:[warning]});
   await p.setViewportSize({width:1350,height:978});await enter(f,'btrfs');await p.fill('#btrfs-dusage','24');
   const top=(await button.boundingBox()).y;
   await button.click();await panel.getByText('1 MiB').waitFor();assert.equal(await button.getAttribute('aria-expanded'),'true');
   assert.match(await button.innerText(),/收起详情/);assert.equal((await button.boundingBox()).y,top);
   assert(!(await panel.innerText()).includes(warning));
   await p.mouse.move(5,5);await screenshot(f,'usage-expanded');
   await button.click();assert(await panel.isHidden());assert.equal(reads,1);assert.equal(await p.inputValue('#btrfs-dusage'),'24');
   await p.mouse.move(5,5);await screenshot(f,'usage-collapsed');
   await button.click();await panel.getByText('2 MiB').waitFor();await p.locator('.bf-vol-card').nth(1).click();
   assert(await panel.isHidden());await button.click();await panel.getByText('3 MiB').waitFor();
   assert.match(await panel.innerText(),/volume2/);assert.doesNotMatch(await panel.innerText(),/volume1/);
   assert((await panel.innerText()).includes(warning));
   return {reads};
  });
  const low = {ok:true,overlay_free:'8.90 GiB',overlay_limit_bytes:Math.floor(6.9*1024**3)};
  await test('Snapshot entry warns early without reducing the default',async f=>{
   const p=f.page;
   f.handlers['/api/lvm/space']=r=>json(r,low);
   f.handlers['/api/lvm/info']=r=>json(r,{...lvm(),...low});
   await p.locator('[data-module=snapshot]').click();await p.locator('#snap-entry-space').waitFor();
   assert.match(await p.innerText('#snap-entry-space'),/系统盘空间不足.*10G.*其他独立存储空间/);
   await p.click('#tool-detect');await p.selectOption('#snap-vg','vg_a');await p.selectOption('#snap-lv','data');
   assert.equal(await p.inputValue('#snap-size'),'10G');assert(await p.isDisabled('#snap-create'));
   await screenshot(f,'low-overlay');
   await p.fill('#snap-size','7G');assert(await p.isDisabled('#snap-create'));
   await p.fill('#snap-img','/volume2/snap.img');assert(await p.isEnabled('#snap-create'));
   assert.equal(await p.inputValue('#snap-size'),'7G');assert(await p.isHidden('#snap-space-hint'));
   await p.fill('#snap-img','/overlay/snap.img');assert(await p.isDisabled('#snap-create'));
   await selectSession(f,'fixture-b');assert.equal(await p.locator('#snap-space-hint').count(),0);
   await selectSession(f,'fixture-a');assert(await p.isDisabled('#snap-create'));
   assert.equal(await p.inputValue('#snap-size'),'7G');await p.fill('#snap-size','6G');assert(await p.isEnabled('#snap-create'));
  });
  await test('A full overlay cannot create a snapshot but an alternate path is allowed',async f=>{
   f.handlers['/api/lvm/info']=r=>json(r,{...lvm(),overlay_free:'0 GiB',overlay_limit_bytes:0});
   await prepareCreate(f);const p=f.page;
   assert.equal(await p.inputValue('#snap-size'),'10G');assert(await p.isDisabled('#snap-create'));
   await p.fill('#snap-img','/volume2/snap.img');assert.equal(await p.inputValue('#snap-size'),'10G');assert(await p.isEnabled('#snap-create'));
   await p.fill('#snap-img','/overlay/snap.img');assert(await p.isDisabled('#snap-create'));
   assert(!f.calls.some(x=>x.path==='/api/snapshot/create'));
  });
  await test('Late opening space reply cannot overwrite a newer probe',async f=>{
   const gate=deferred(),seen=deferred();
   f.handlers['/api/lvm/space']=async r=>{seen.resolve();await gate.promise;return json(r,low);};
   await prepareCreate(f);await seen.promise;await f.page.fill('#snap-size','17G');
   gate.resolve();await f.page.waitForTimeout(150);
   assert.equal(await f.page.inputValue('#snap-size'),'17G');assert(await f.page.isHidden('#snap-space-hint'));
  });
  await test('Space check follows the visible session and does not overwrite size',async f=>{
   const p=f.page,seen=deferred(),gate=deferred();let count=0;
   f.handlers['/api/lvm/space']=async(r,u)=>{
    if(u.searchParams.get('sid')==='fixture-b') return json(r,{ok:false,msg:'missing overlay'});
    if(++count===1){seen.resolve();await gate.promise;}
    return json(r,low);
   };
   await p.locator('[data-module=snapshot]').click();await seen.promise;
   await selectSession(f,'fixture-b');await p.locator('[data-module=snapshot]').click();
   await p.getByText(/无法读取 \/overlay/).waitFor();gate.resolve();await p.waitForTimeout(100);
   assert.doesNotMatch(await p.innerText('#tool-body'),/8.90 GiB/);
   await selectSession(f,'fixture-a');await p.getByText(/8.90 GiB/).waitFor();
   await p.click('#tool-detect');await p.selectOption('#snap-vg','vg_a');await p.selectOption('#snap-lv','data');
   assert.equal(await p.inputValue('#snap-size'),'10G');
   await p.click('#tool-back');await p.locator('[data-module=snapshot]').click();
   await p.waitForFunction(()=>document.querySelector('#snap-free')?.textContent==='8.90 GiB');
   assert.equal(await p.inputValue('#snap-size'),'10G');assert(await p.isDisabled('#snap-create'));assert.equal(await p.innerText('#snap-free'),'8.90 GiB');assert.equal(await p.inputValue('#snap-lv'),'data');
   await p.fill('#snap-size','4G');await p.click('#tool-back');await p.locator('[data-module=snapshot]').click();
   await p.waitForTimeout(100);assert.equal(await p.inputValue('#snap-size'),'4G');
  });
  await test('Unreadable space blocks the default path; sub-GiB limits never change the default',async f=>{
   const p=f.page;
   f.handlers['/api/lvm/info']=r=>json(r,{...lvm(),overlay_free:'未知',overlay_limit_bytes:null});
   await prepareCreate(f);await p.fill('#snap-size','1G');assert(await p.isDisabled('#snap-create'));
   await p.fill('#snap-img','/other/snap.img');assert(await p.isEnabled('#snap-create'));
   const gate=deferred(),seen=deferred();
   f.handlers['/api/lvm/info']=async r=>{seen.resolve();await gate.promise;return json(r,{...lvm(),overlay_free:'2.89 GiB',overlay_limit_bytes:Math.floor(.89*1024**3)});};
   await p.click('#tool-detect');await seen.promise;
   assert(await p.isDisabled('#snap-create'));assert(await p.isDisabled('#snap-vg'));gate.resolve();
   await p.selectOption('#snap-vg','vg_a');await p.selectOption('#snap-lv','data');
   assert.equal(await p.inputValue('#snap-size'),'10G');assert(await p.isDisabled('#snap-create'));
   await p.fill('#snap-size','0.8G');assert(await p.isEnabled('#snap-create'));
   await p.fill('#snap-size','0.9G');assert(await p.isDisabled('#snap-create'));
  });
  await test('P0: directory creates 10G; sibling actions bind the confirmed snapshot, never the editor',async f=>{
   const p=f.page;
   f.handlers['/api/lvm/info']=r=>{const d=lvm();d.snaps.push({...d.snaps[0],name:'second-snap',origin:'two',lv_uuid:'second',binding:'binding-B',image:'/volume2/snap-2.img'});return json(r,d);};
   await prepareCreate(f);await p.fill('#snap-img','/volume2');await p.click('#snap-create');
   await p.waitForFunction(()=>!document.querySelector('#snap-img')?.disabled && document.querySelector('#snap-img')?.value==='/overlay/snap.img');
   const query=f.calls.find(x=>x.path==='/api/snapshot/create').query;
   assert.equal(query.img,'/volume2');assert.equal(query.lv_uuid,'origin-id');assert.equal(query.size,'10G');
   for (const [kind,i,binding] of [['delete',1,'binding-B'],['restore',0,'binding-A']]) {
    await p.fill('#snap-img','/wrong/folder.img');
    await p.locator(`[data-action=snap-${kind}]`).nth(i).click();
    const confirm=await p.innerText('#snap-result');assert(confirm.includes(`/volume2/snap-${i+1}.img`));assert(!confirm.includes('/wrong/'));
    await p.click('#snap-confirm');await p.locator('#snap-confirm').waitFor({state:'detached'});
    await p.waitForFunction(()=>!document.querySelector('#snap-img')?.disabled && document.querySelector('#snap-img')?.value==='/overlay/snap.img');
    const q=f.calls.find(x=>x.path==='/api/snapshot/'+kind).query;
    assert.equal(q.binding,binding);assert.equal(q.snap,i?'second-snap':'older-snap');assert(!('img' in q));
   }
  });
  await test('P0: missing ownership proof disables both actions even on refresh',async f=>{
   const d=lvm();d.snaps[0].binding='';f.handlers['/api/lvm/info']=r=>json(r,d);
   await enter(f,'snapshot');await f.page.click('#snap-usage-refresh');
   for(const kind of ['delete','restore'])assert(await f.page.isDisabled(`[data-action=snap-${kind}]`));
  });
  await test('COW tracks live lvs data, preserves the editor and invalidates full or replaced snapshots',async f=>{
   const p=f.page, row=lvm().snaps[0], path='/api/lvm/usage';
   let value='12.34',uuid='original';
   f.handlers[path]=r=>json(r,{snaps:[{...row,lv_uuid:uuid,data_percent:value}]});
   await prepareCreate(f);await p.fill('#snap-size','7G');
   assert.equal(await p.innerText('.snap-cow'),'COW 0.00%');
   await p.locator('.snap-cow',{hasText:'12.34%'}).waitFor({timeout:8500});
   assert.equal(await p.inputValue('#snap-size'),'7G');assert.equal(await p.inputValue('#snap-vg'),'vg_a');
   assert.equal(f.calls.filter(c=>c.path==='/api/lvm/info').length,1);
   assert.equal(f.calls.filter(c=>c.path===path).length,1);
   await p.locator('.tool-snaps').scrollIntoViewIfNeeded();await screenshot(f,'cow-live');
   const read=async()=>{await p.click('#snap-usage-refresh');await p.locator('#snap-usage-refresh:enabled').waitFor();};
   const normal=f.handlers[path];f.handlers[path]=r=>json(r,{ok:false,msg:'lvs unavailable'});await read();
   assert.match(await p.innerText('#snap-usage-status'),/刷新失败/);assert.equal(await p.innerText('.snap-cow'),'COW 12.34%');
   f.handlers[path]=normal;value=null;await read();assert.equal(await p.innerText('.snap-cow'),'COW —');
   value='78.62';await read();await p.click('[data-action=snap-restore]');await p.locator('#snap-confirm').waitFor();
   value='100.00';await read();assert(await p.isDisabled('[data-action=snap-restore]'));assert.equal(await p.locator('#snap-confirm').count(),0);
   assert.match(await p.innerText('.tool-snap-table'),/COW 已满/);assert.doesNotMatch(await p.innerText('.tool-snap-table'),/已挂载/);
   uuid='different';value='0.00';await read();assert(await p.isDisabled('[data-action=snap-delete]'));assert.match(await p.innerText('#snap-usage-status'),/重新探测/);
  });
  for(const mode of ['switch','reconnect','remove','tab','collapse'])await test(`Late COW read: ${mode}`,async f=>{
   const p=f.page,gate=deferred(),seen=deferred(),path='/api/lvm/usage';await enter(f,'snapshot');
   f.handlers[path]=async r=>{seen.resolve();await gate.promise;return json(r,{snaps:[{...lvm().snaps[0],data_percent:'91.37'}]});};
   const response=p.waitForResponse(r=>r.url().includes(path+'?'));await p.click('#snap-usage-refresh');await seen.promise;
   f.handlers[path]=r=>json(r,{snaps:[{...lvm().snaps[0],data_percent:'22.66'}]});
   if(mode==='reconnect'){
    await p.evaluate(()=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',status:'connected',toolToken:'cow-new'}}})));
    await p.locator('.snap-cow').waitFor();
   }else if(mode==='tab'){await p.click('#tab-device');}
   else if(mode==='collapse'){await p.click('#btn-toggle-details');}
   else {await selectSession(f,'fixture-b');assert.equal(await p.locator('.snap-cow').count(),0);await enter(f,'snapshot');if(mode==='remove')await p.evaluate(()=>Tool.drop('fixture-a'));}
   gate.resolve();await (await response).finished();await p.waitForTimeout(100);
   assert.doesNotMatch(await p.textContent('#tool-body'),/91.37/);
   if(mode==='collapse'){assert.equal(f.calls.filter(x=>x.path===path).length,1);await p.click('#btn-toggle-details');await p.locator('.snap-cow',{hasText:'22.66'}).waitFor();}
   if(mode==='tab'){await p.click('#tab-tool');await p.locator('.snap-cow',{hasText:'22.66'}).waitFor();}
   if(mode==='switch'||mode==='remove'){
    await selectSession(f,'fixture-a');if(mode==='switch')await p.locator('.snap-cow',{hasText:'22.66'}).waitFor();
    else assert.equal(await p.innerText('#tool-title'),'工具列表');
   }
  });
  await test('Delayed overview cannot rewind a newer balance status or lose other volumes',async f=>{
   const p=f.page,gate=deferred(),seen=deferred();await enter(f,'btrfs');
   f.handlers['/api/btrfs/overview']=async r=>{seen.resolve();await gate.promise;return json(r,{ok:true,volumes:[volumes[0],{...volumes[0],mount:'/volume2',num:'2'}]});};
   await p.click('#tool-detect');await seen.promise;
   await p.click('#btrfs-status-btn');await p.locator('.bf-prog-txt').filter({hasText:'20%'}).waitFor();
   gate.resolve();await p.locator('.bf-vol-card[data-mount="/volume2"]').waitFor();
   assert.match(await p.innerText('#btrfs-progress'),/平衡中 20%/);
   assert.equal(await p.locator('.bf-prog-row').count(),2);
   f.handlers['/api/btrfs/overview']=r=>json(r,{ok:true,volumes:[{...volumes[0],mount:'/volume2',num:'2'}]});
   await p.click('#tool-detect');await p.locator('.bf-vol-card[data-mount="/volume1"]').waitFor({state:'detached'});
   assert.equal(await p.locator('#btrfs-start').count(),0,'A disappeared mount cannot stay selected');
   await p.click('.bf-vol-card[data-mount="/volume2"]');await p.locator('#btrfs-start').waitFor();
   return {freshStatus:true,otherVolume:true,retiredTarget:true};
  });
  for(const mode of ['switch','reconnect','remove'])await test(`Balance completion in flight: ${mode}`,async f=>{
   const p=f.page,gate=deferred(),seen=deferred();await enter(f,'btrfs');
   f.handlers['/api/btrfs/balance/status']=async r=>{seen.resolve();await gate.promise;return json(r,{ok:true,task_id:'test-job',state:'done',relocated:37,chunks:49});};
   const response=p.waitForResponse(r=>r.url().includes('/api/btrfs/balance/status?'));
   await p.click('#btrfs-status-btn');await seen.promise;
   if(mode==='reconnect'){
    await p.evaluate(()=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',status:'connected',toolToken:'fresh-balance'}}})));
    await p.locator('.bf-prog-txt').filter({hasText:'无任务'}).waitFor();
   }else{
    await selectSession(f,'fixture-b');await enter(f,'btrfs');
    if(mode==='remove')await p.evaluate(()=>Tool.drop('fixture-a'));
   }
   gate.resolve();await (await response).finished();await p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
   assert.doesNotMatch(await p.innerText('#tool-body'),/已完成|37 \/ 49/);
   if(mode!=='reconnect'){
    await selectSession(f,'fixture-a');
    if(mode==='switch')assert.match(await p.innerText('#btrfs-progress'),/已完成.*37 \/ 49/);
    else assert.equal(await p.innerText('#tool-title'),'工具列表');
   }
   return {mode};
  });
  await test('Progressive balance at zero remains active until completion is confirmed',async f=>{
   const p=f.page, running={ok:true,task_id:'test-job',state:'running',progress:{done:0,total:861,pct:0},text:"Balance on '/volume1' is running\n0 out of about 861 chunks balanced (4597 considered), 100% left"};
   f.handlers['/api/btrfs/overview']=r=>json(r,{ok:true,volumes:[{...volumes[0],balance:f.calls.some(x=>x.path.endsWith('/start'))?running:volumes[0].balance}]});
   f.handlers['/api/btrfs/balance/status']=r=>json(r,running);
   await enter(f,'btrfs');await p.click('#btrfs-prog');await p.click('#btrfs-prog-go');
   await p.waitForFunction(()=>document.querySelector('#tool-log').textContent.includes('balance 已启动'));
   const status=p.waitForResponse(r=>r.url().includes('/api/btrfs/balance/status?'));
   await p.click('#btrfs-status-btn');await (await status).finished();
   await p.locator('.bf-prog-txt').filter({hasText:'861'}).waitFor();
   assert(await p.isHidden('#btrfs-result'));assert(await p.isHidden('#btrfs-volume-info'));
   assert.doesNotMatch(await p.innerText('#tool-body'),/Balance on|chunks balanced|balance 运行中|fixture started|fixture.log/);
   assert.match(await p.innerText('#btrfs-progress'),/平衡中 0%.*861/);
   assert.equal(f.calls.filter(x=>x.path==='/api/btrfs/balance/start').length,1);
   await screenshot(f,'balance-active');
   f.handlers['/api/btrfs/balance/status']=r=>json(r,{...running,progress:{done:130,total:861,pct:15}});
   await p.click('#btrfs-status-btn');await p.locator('.bf-prog-txt').filter({hasText:'15%'}).waitFor();
   await selectSession(f,'fixture-b');assert.equal(await p.locator('#btrfs-progress').count(),0);
   await selectSession(f,'fixture-a');assert.match(await p.innerText('#btrfs-progress'),/平衡中 15%/);
   assert(await p.isHidden('#btrfs-result'));
   assert.doesNotMatch(await p.innerText('#tool-body'),/Balance on|chunks balanced/);
  });
  await test('UI-01 failed service remains failed',async f=>{
   f.handlers['/api/volume/occupants']=r=>json(r,vol(['alpha.service']));
   f.handlers['/api/volume/service']=r=>json(r,{ok:false,msg:'fixture: Permission denied'});
   await enter(f,'volscan');await stopAll(f);await f.page.waitForTimeout(250);
   const text=await f.page.locator('#tool-log').innerText();assert(text.includes('Permission denied'));assert.equal(await f.page.locator('#volscan-startlast').count(),0);await screenshot(f,'service-failed-but-recorded');return {actual:text,expected:'Failure shown; no successful stopped entry'};
  });
  await test('UI-02 batch stop remains on original NAS',async f=>{
   const gate=deferred(),seen=deferred();let n=0;
   f.handlers['/api/volume/service']=async r=>{if(++n===1){seen.resolve();await gate.promise;}return json(r,{ok:true,msg:'stopped'});};
   await enter(f,'volscan');await stopAll(f);await seen.promise;await selectSession(f,'fixture-b');await enter(f,'volscan');gate.resolve();
   await f.page.waitForTimeout(300);const stops=f.calls.filter(x=>x.path==='/api/volume/service');assert.equal(stops.length,2);assert.deepEqual(stops.map(x=>x.query.sid),['fixture-a','fixture-a']);
   return {actual:stops,expected:'Both alpha and beta stop requests must remain on fixture-a'};
  });
  await test('UI-03 batch recovery remains on original NAS',async f=>{
   await enter(f,'volscan');await stopAll(f);await f.page.locator('#volscan-startlast').waitFor();
   const gate=deferred(),seen=deferred();let n=0;
   f.handlers['/api/volume/service']=async r=>{if(++n===1){seen.resolve();await gate.promise;}return json(r,{ok:true,msg:'started'});};
   await f.page.locator('#volscan-startlast').click();await seen.promise;await selectSession(f,'fixture-b');await enter(f,'volscan');gate.resolve();await f.page.waitForTimeout(300);
   const starts=f.calls.filter(x=>x.path==='/api/volume/service'&&x.query.action==='start');assert.deepEqual(starts.map(x=>x.query.sid),['fixture-a','fixture-a']);return {actual:starts,expected:'Both restart requests must stay on fixture-a'};
  });
  await test('Balance drafts are scoped to the volume and confirmation never survives navigation',async f=>{
   const p=f.page, list=[{...volumes[0],device:'/dev/dm-1'},{...volumes[0],device:'/dev/dm-2',num:'2',mount:'/volume2'}];
   f.handlers['/api/btrfs/overview']=r=>json(r,{ok:true,volumes:list});
   await enter(f,'btrfs');await p.fill('#btrfs-dusage','32');await p.check('#btrfs-musage');
   await p.click('#btrfs-prog');await p.fill('#btrfs-prog-start','13');await p.click('.bf-vol-card.sel');
   assert.equal(await p.inputValue('#btrfs-prog-start'),'13');
   await p.click('[data-mount="/volume2"]');assert.equal(await p.inputValue('#btrfs-dusage'),'10');
   await p.click('[data-mount="/volume1"]');assert.equal(await p.inputValue('#btrfs-prog-start'),'13');
   await p.click('#btrfs-single');assert(await p.isChecked('#btrfs-musage'));assert.equal(await p.inputValue('#btrfs-dusage'),'32');
   const arm=async()=>{await p.click('#btrfs-ops summary');await p.click('#btrfs-full');assert.equal(await p.locator('#btrfs-full[data-armed]').count(),1)};
   await arm();await selectSession(f,'fixture-b');await selectSession(f,'fixture-a');await arm();
   await p.click('#tab-device');await p.click('#tab-tool');assert.equal(await p.locator('#btrfs-full[data-armed]').count(),0);
   await p.click('#btrfs-full');await p.click('#tool-back');await p.click('[data-module=btrfs]');await arm();
   assert.equal(f.calls.filter(x=>x.path.endsWith('/start')).length,0);
   await p.click('#btrfs-full');await p.waitForFunction(()=>document.querySelector('#tool-log').textContent.includes('balance 已启动'));
   const starts=f.calls.filter(x=>x.path.endsWith('/start'));assert.equal(starts.length,1);assert.equal(starts[0].query.device,'/dev/dm-1');
   return {confirmedOnce:true};
  });
  await test('Reject empty and fractional parameters, explicit zero is valid',async f=>{
   const p=f.page;await enter(f,'btrfs');for(const value of ['','1.2','101','-1']){await p.fill('#btrfs-dusage',value);await p.click('#btrfs-start');assert(await p.innerText('#bf-invalid'));}
   await p.click('#btrfs-prog');for(const [key,value] of [['start','3.9'],['end','15.1'],['step','1.9'],['step','0'],['step','101']]){
     const selector='#btrfs-prog-'+key, before=await p.inputValue(selector);await p.fill(selector,value);await p.click('#btrfs-prog-go');assert(await p.innerText('#bf-invalid'));await p.fill(selector,before);
   }
   assert(!f.calls.some(x=>x.path.endsWith('/start')));await p.click('#btrfs-single');await p.fill('#btrfs-dusage','0');await p.click('#btrfs-start');
   await p.waitForFunction(()=>document.querySelector('#tool-log').textContent.includes('balance 已启动'));assert.equal(f.calls.find(x=>x.path.endsWith('/start')).query.dusage,'0');return {zero:true};
  });
  await test('Early cancellation stays tracked and a replaced task cannot continue or be cancelled',async f=>{
   const p=f.page;await enter(f,'btrfs');await p.click('#btrfs-prog');await p.click('#btrfs-prog-go');
   await p.locator('#btrfs-cancel:enabled').waitFor();
   f.handlers['/api/btrfs/balance/cancel']=r=>json(r,{ok:false,state:'starting',task_id:'test-job',msg:'任务尚在启动，未取消'});
   await p.click('#btrfs-cancel');await p.click('#btrfs-cancel');await p.locator('#btrfs-result',{hasText:'未取消'}).waitFor();
   assert.equal(f.calls.find(c=>c.path.endsWith('/cancel')).query.task_id,'test-job');
   assert(await p.isDisabled('#btrfs-prog-go'));assert.equal(await p.locator('#btrfs-prog-stop').count(),0);
   await p.click('#btrfs-status-btn');await p.locator('.bf-prog-txt',{hasText:'20%'}).waitFor();assert(await p.isEnabled('#btrfs-cancel'));
   f.handlers['/api/btrfs/balance/status']=r=>json(r,{ok:true,state:'running',task_id:'new-job'});
   await p.click('#btrfs-status-btn');await p.locator('#btrfs-result',{hasText:'任务身份改变'}).waitFor();
   assert(await p.isDisabled('#btrfs-cancel'));assert(await p.isEnabled('#btrfs-status-btn'));assert.equal(f.calls.filter(c=>c.path.endsWith('/start')).length,1);
  });
  await test('UI-04 balance rejection stays failed',async f=>{
   f.handlers['/api/btrfs/balance/start']=r=>json(r,{ok:false,msg:'fixture: already running, start rejected'});
   await enter(f,'btrfs');await f.page.locator('#btrfs-start').click();await f.page.waitForTimeout(150);
   const result=await f.page.locator('#btrfs-result').innerText(),cls=await f.page.locator('#btrfs-result .result-msg').getAttribute('class'),log=await f.page.locator('#tool-log').innerText();
   assert(cls.includes('err')&&!log.includes('balance 已启动'));await screenshot(f,'balance-rejected-shown-success');return {result,cls,log,expected:'Rejected start stays failed and does not start a polling job'};
  });
  await test('UI-05 create failure has no success log',async f=>{
   f.handlers['/api/snapshot/create']=r=>json(r,{ok:false,msg:'fixture: lvcreate failed'});
   await prepareCreate(f);await f.page.locator('#snap-create').click();await f.page.waitForFunction(()=>document.getElementById('snap-result')?.textContent.includes('lvcreate failed'));assert(!(await f.page.locator('#tool-log').innerText()).includes('快照创建成功'));
   const text=await f.page.locator('#tool-log').innerText();await screenshot(f,'snapshot-create-false-success');return {actual:text,expected:'Retain lvcreate error; never append creation success'};
  });
  await test('UI-06 delete failure has no success log',async f=>{
   f.handlers['/api/snapshot/delete']=r=>json(r,{ok:false,msg:'fixture: lvremove failed'});
   await enter(f,'snapshot');await f.page.locator('[data-action="snap-delete"]').click();await f.page.locator('#snap-confirm').click();await f.page.waitForFunction(()=>document.getElementById('snap-result')?.textContent.includes('lvremove failed'));assert(!(await f.page.locator('#tool-log').innerText()).includes('快照已删除'));
   return {actual:await f.page.locator('#tool-log').innerText(),expected:'Deletion failure retained; no deletion success message'};
  });
  await test('UI-07 duplicate create is single flight',async f=>{
   const gate=deferred();f.handlers['/api/snapshot/create']=async r=>{await gate.promise;return json(r,{ok:false,msg:'fixture release'});};
   await prepareCreate(f);await f.page.locator('#snap-create').click();await f.page.locator('#snap-create').evaluate(el=>el.click());await f.page.waitForTimeout(100);
   const calls=f.calls.filter(x=>x.path==='/api/snapshot/create');assert.equal(calls.length,1);gate.resolve();await f.page.waitForTimeout(100);return {actual:calls,expected:'One in-flight snapshot mutation for the same target'};
  });
  await test('UI-08 session inputs and topology restored',async f=>{
   await prepareCreate(f);await f.page.fill('#snap-size','17G');await f.page.fill('#snap-img','/overlay/a-only.img');
   await selectSession(f,'fixture-b');await enter(f,'snapshot');await selectSession(f,'fixture-a');
   const before={vg:await f.page.inputValue('#snap-vg'),size:await f.page.inputValue('#snap-size'),img:await f.page.inputValue('#snap-img'),lv:await f.page.inputValue('#snap-lv'),groups:await f.page.locator('#snap-vg option').allTextContents()};
   await f.page.selectOption('#snap-vg','vg_a');const options=await f.page.locator('#snap-lv option').allTextContents();
   assert.equal(before.size,'17G');assert.equal(before.img,'/overlay/a-only.img');assert.equal(before.vg,'vg_a');assert.equal(before.lv,'data');assert(before.groups.some(x=>x.includes('vg_a')));assert(!before.groups.some(x=>x.includes('vg_b')));assert(options.some(x=>x.includes('data')));await screenshot(f,'snapshot-session-form-corrupted');return {actual:before,lvOptions:options,expected:'Restore 17G, a-only.img and vg_a/data metadata'};
  });
  await test('UI-09 create completion refreshes original NAS',async f=>{
   const gate=deferred(),seen=deferred();f.handlers['/api/snapshot/create']=async r=>{seen.resolve();await gate.promise;return json(r,{ok:true,msg:'created on A',img_path:'/overlay/a.img'});};
   await prepareCreate(f);await f.page.locator('#snap-create').click();await seen.promise;await selectSession(f,'fixture-b');await enter(f,'snapshot');const start=f.calls.length;gate.resolve();await f.page.waitForTimeout(250);
   const refresh=f.calls.slice(start).filter(x=>x.path==='/api/lvm/info');assert(refresh.some(x=>x.query.sid==='fixture-a'));assert(!refresh.some(x=>x.query.sid==='fixture-b'));assert(!(await f.page.locator('#tool-log').innerText()).includes('快照创建成功'));
   return {actual:refresh,expected:'A completion updates only A state, not B log or refresh'};
  });
  await test('UI-10 restore polling remains on original NAS',async f=>{
   f.handlers['/api/snapshot/restore']=r=>json(r,{ok:true,merging:true,msg:'fixture merging'});
   await enter(f,'snapshot');await f.page.locator('[data-action="snap-restore"]').click();await f.page.locator('#snap-confirm').click();await f.page.waitForFunction(()=>document.getElementById('tool-log')?.textContent.includes('正在监视进度'));
   await selectSession(f,'fixture-b');await enter(f,'snapshot');await f.page.waitForTimeout(2200);
   const calls=f.calls.filter(x=>x.path==='/api/snapshot/restore/progress');assert(calls.length&&calls[0].query.sid==='fixture-a');return {actual:calls,expected:'Restore progress polling stays on A'};
  });
  await test('UI-11 progressive buttons survive navigation',async f=>{
   await enter(f,'btrfs');await f.page.locator('#btrfs-prog').click();await f.page.locator('#btrfs-prog-go').waitFor();
   await f.page.locator('#tool-back').click();await f.page.locator('[data-module="btrfs"]').click();await f.page.locator('#btrfs-prog-go').click();await f.page.waitForTimeout(200);
   const starts=f.calls.filter(x=>x.path==='/api/btrfs/balance/start');assert.equal(starts.length,1);return {startRequests:0,buttonStillPresent:await f.page.locator('#btrfs-prog-go').count(),expected:'Restored progressive configuration retains working listeners'};
  });
  await test('UI-12 mount change invalidates scan',async f=>{
   f.handlers['/api/volume/occupants']=r=>json(r,vol(['volume1-only.service']));await enter(f,'volscan');await f.page.selectOption('#volscan-mount','/volume2');assert(await f.page.locator('#volscan-stopall').isDisabled());await f.page.locator('#volscan-stopall').evaluate(el=>el.click());await f.page.waitForTimeout(150);
   const stops=f.calls.filter(x=>x.path==='/api/volume/service');assert.equal(stops.length,0);
   return {selectedMountBeforeStop:'/volume2',actual:stops,expected:'Require a fresh scan or visibly bind operation to old /volume1 before stopping'};
  });
  await test('UI-13 NFS never accompanied by safe unmount promise',async f=>{
   f.handlers['/api/volume/occupants']=r=>json(r,{...vol([]),nfs:{exports:['/volume1/share'],active:true}});await enter(f,'volscan');
   const text=await f.page.locator('#volscan-result').innerText();assert(text.includes('NFS 导出占用')&&!text.includes('可直接 umount'));await screenshot(f,'nfs-contradictory-unmount');return {actual:text,expected:'No safe-unmount claim while NFS export involvement remains'};
  });
  await test('UI-14 delayed balance poll remains on original NAS',async f=>{
   await enter(f,'btrfs');await f.page.locator('#btrfs-start').click();await f.page.waitForFunction(()=>document.getElementById('tool-log')?.textContent.includes('balance 已启动'));
   await selectSession(f,'fixture-b');await enter(f,'btrfs');await f.page.waitForTimeout(3200);const polls=f.calls.filter(x=>x.path==='/api/btrfs/balance/status');assert(polls.some(x=>x.query.sid==='fixture-a'));assert(!polls.some(x=>x.query.sid==='fixture-b'));return {actual:polls,expected:'The delayed poll must retain A sid'};
  });
  await test('UI-15 reconnect generation stops remaining batch actions',async f=>{
   await f.page.evaluate(()=>{const original=window.__toolSessionInfo;window.__fixtureToken='generation-1';window.__toolSessionInfo=s=>({...original(s),toolToken:window.__fixtureToken});Tool.show('fixture-a');});
   const gate=deferred(),seen=deferred();f.handlers['/api/volume/service']=async r=>{seen.resolve();await gate.promise;return json(r,{ok:true,msg:'stopped'});};
   await enter(f,'volscan');await stopAll(f);await seen.promise;
   await f.page.evaluate(()=>{window.__fixtureToken='generation-2';Tool.show('fixture-a');});gate.resolve();await f.page.waitForTimeout(250);
   const requests=f.calls.filter(x=>x.path==='/api/volume/service');assert.equal(requests.length,1);assert.equal(requests[0].query.token,'generation-1');return {requests};
  });
  await test('UI-16 failed recovery remains available',async f=>{
   await enter(f,'volscan');await stopAll(f);await f.page.locator('#volscan-startlast').waitFor();
   f.handlers['/api/volume/service']=r=>json(r,{ok:false,msg:'fixture recovery failure'});
   await f.page.locator('#volscan-startlast').click();await f.page.waitForTimeout(250);
   assert((await f.page.locator('#volscan-startlast').innerText()).includes('2'));assert((await f.page.locator('#tool-log').innerText()).includes('fixture recovery failure'));return {retained:2};
  });
  await test('UI-17 incomplete scan blocks stop',async f=>{
   f.handlers['/api/volume/occupants']=r=>json(r,{...vol(),complete:false,issues:['fuser incomplete']});
   await enter(f,'volscan');assert(await f.page.locator('#volscan-stopall').isDisabled());assert((await f.page.locator('#volscan-result').innerText()).includes('扫描不完整'));return {blocked:true};
  });
  await test('UI-18 snapshot deletion requires explicit target confirmation',async f=>{
   await enter(f,'snapshot');await f.page.locator('[data-action="snap-delete"]').click();
   assert.equal(f.calls.filter(x=>x.path==='/api/snapshot/delete').length,0);
   const text=await f.page.locator('#snap-result').innerText();assert(text.includes('vg_a/older-snap')&&text.includes('other'));
   await f.page.locator('#snap-confirm-cancel').click();assert.equal(f.calls.filter(x=>x.path==='/api/snapshot/delete').length,0);return {cancelled:true};
  });
  await test('UI-19 failed progressive status stops automatic continuation',async f=>{
   await enter(f,'btrfs');await f.page.locator('#btrfs-prog').click();await f.page.locator('#btrfs-prog-go').click();
   await f.page.waitForTimeout(150);f.handlers['/api/btrfs/balance/status']=r=>json(r,{ok:false,msg:'fixture disconnected'});
   await f.page.locator('#btrfs-status-btn').click();await f.page.waitForTimeout(150);
   assert((await f.page.locator('#btrfs-result').innerText()).includes('状态查询失败'));assert.equal(f.calls.filter(x=>x.path==='/api/btrfs/balance/start').length,1);return {continuationStopped:true};
  });
  for(const automatic of [false,true])await test(`UI-${automatic?21:20} ${automatic?'automatic':'manual'} reconnect refreshes snapshot generation and topology`,async f=>{
   await prepareCreate(f);
   await f.context.route('**/api/sessions/fixture-a/reconnect',r=>json(r,{sid:'fixture-a',name:'工作 NAS',host:'192.0.2.22',port:22,username:'root',status:'connected',toolToken:'generation-new',sftpAvailable:true}));
   f.handlers['/api/lvm/info']=(r,u)=>json(r,lvm(u.searchParams.get('token')==='generation-new'?'vg_new':'vg_old'));
   if(automatic){
    await f.page.evaluate(()=>{const s=TermMgr.attach('fixture-a');s.ws.onmessage({data:JSON.stringify({type:'session_gone',reason:'fixture reconnect'})});});
   }else{
    await f.page.evaluate(()=>window.dispatchEvent(new CustomEvent('termstatus',{detail:{sid:'fixture-a',status:'error'}})));
    await f.page.locator('.session-item[data-sid="fixture-a"] .reconn').click();
   }
   await f.page.waitForFunction(()=>!!document.querySelector('#snap-vg option[value="vg_new"]'));
   await f.page.selectOption('#snap-vg','vg_new');await f.page.selectOption('#snap-lv','data');
   assert.equal(await f.page.evaluate(()=>window.__toolSessionInfo('fixture-a').toolToken),'generation-new');
   await f.page.locator('#snap-create').click();await f.page.waitForTimeout(180);
   const creates=f.calls.filter(x=>x.path==='/api/snapshot/create');
   assert.equal(creates.length,1);assert.equal(creates[0].query.token,'generation-new');assert.equal(creates[0].query.vg,'vg_new');
   return {creates};
  });
  await test('UI-22 stale probe cannot poison a new connection or block its fresh probe',async f=>{
   await prepareCreate(f);const gate=deferred(),seen=deferred();
   f.handlers['/api/lvm/info']=async(r,u)=>{
    if(u.searchParams.get('token')==='generation-new')return json(r,lvm('vg_new'));
    seen.resolve();await gate.promise;return json(r,lvm('vg_stale'));
   };
   await f.page.locator('#tool-detect').click();await seen.promise;
   await f.page.evaluate(()=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',status:'connected',toolToken:'generation-new'}}})));
   await f.page.waitForFunction(()=>!!document.querySelector('#snap-vg option[value="vg_new"]'));
   await f.page.selectOption('#snap-vg','vg_new');
   gate.resolve();await f.page.waitForTimeout(150);
   assert.equal(await f.page.inputValue('#snap-vg'),'vg_new');return {freshProbeAccepted:true};
  });
  await test('UI-23 critical services remain visible and never enter batch stop requests',async f=>{
   const protectedUnits=['ssh.service','sshd.service','nginx.service','gateway_serv.service','entry_serv.service','nasagent_serv.service','net_serv.service','ctl_serv.service','ugos_serv.service','ugbus.service','redis-server.service','redis.service','storage_serv.service','systemd-networkd.service','redis-server@cache.service'];
   f.handlers['/api/volume/occupants']=r=>json(r,vol([...protectedUnits,'alpha.service']));
   await enter(f,'volscan');
   const rows=f.page.locator('#volscan-result .volscan-list-box');await rows.locator('summary').click();
   assert.equal(await rows.locator('.muted').count(),protectedUnits.length);
   for(const unit of protectedUnits)assert((await rows.innerText()).includes(unit));
   await f.page.locator('#volscan-stopall').click();
   assert((await f.page.locator('#volscan-stopall-go').innerText()).includes('1 项'));
   await f.page.locator('#volscan-stopall-go').click();
   await f.page.waitForFunction(()=>document.getElementById('tool-log')?.textContent.includes('成功 1/1'));
   const stops=f.calls.filter(x=>x.path==='/api/volume/service'&&x.query.action==='stop');
   assert.deepEqual(stops.map(x=>x.query.unit),['alpha.service']);
   await screenshot(f,'protected-critical-services');
   return {protectedUnits,stops};
  });
  await test('UI-24 backend-marked critical units leave no stop confirmation',async f=>{
   f.handlers['/api/volume/occupants']=r=>json(r,{...vol([]),services:[{unit:'future-core.service',count:1,protected:true,protection_reason:'管理入口依赖'}]});
   await enter(f,'volscan');
   await f.page.locator('.volscan-list-box summary').click();
   assert((await f.page.locator('#volscan-result').innerText()).includes('已保护 · 管理入口依赖'));
   await f.page.locator('#volscan-stopall').click();
   assert.equal(await f.page.locator('#volscan-stopall-go').count(),0);
   assert((await f.page.locator('#volscan-result').innerText()).includes('当前没有可停用的应用'));
   assert.equal(f.calls.filter(x=>x.path==='/api/volume/service').length,0);
   return {stopRequests:0};
  });
  await test('UI-25 old ctl service recovery stays available as start only',async f=>{
   let restored=false;
   f.handlers['/api/volume/occupants']=r=>json(r,{...vol(['ctl_serv.service']),device:'253:1',recovery:restored?[]:[{unit:'ctl_serv.service',mount:'/volume1',device:'253:1',kind:'服务',status:'stopped'}]});
   f.handlers['/api/volume/service']=(r,u)=>{assert.equal(u.searchParams.get('unit'),'ctl_serv.service');assert.equal(u.searchParams.get('action'),'start');restored=true;return json(r,{ok:true,msg:'restored'});};
   await enter(f,'volscan');await f.page.locator('#volscan-startlast').click();
   await f.page.locator('#volscan-startlast').waitFor({state:'detached'});
   const actions=f.calls.filter(x=>x.path==='/api/volume/service');assert.equal(actions.length,1);
   return {actions};
  });
  await test('UI-27 only matching volume recovery; login scopes are display only',async f=>{
   f.handlers['/api/volume/occupants']=r=>json(r,{...vol(['demo.service']),device:'253:1',
    sessions:[{unit:'session-42.scope',comm:['sshd','bash']}],recovery:[
     {unit:'ok.service',mount:'/volume1',device:'253:1'},{unit:'other.service',mount:'/volume2',device:'253:2'},
     {unit:'replaced.service',mount:'/volume1',device:'253:9'},{unit:'unknown.service'}]});
   await enter(f,'volscan');
   assert.equal(f.calls.find(c=>c.path==='/api/volume/occupants').query.mount,'');
   await f.page.locator('#volscan-result summary').filter({hasText:'仅展示'}).click();
   assert.match(await f.page.locator('#volscan-result').innerText(),/session-42.scope/);
   await f.page.click('#volscan-startlast');
   await f.page.waitForFunction(()=>document.querySelector('#tool-log')?.textContent.includes('恢复完成'));
   await stopAll(f);
   await f.page.waitForFunction(()=>document.querySelector('#tool-log')?.textContent.includes('停用完成'));
   const actions=f.calls.filter(c=>c.path==='/api/volume/service').map(c=>[c.query.action,c.query.unit]);
   assert.deepEqual(actions,[['start','ok.service'],['stop','demo.service']]);return {actions};
  });
  for (const [module,loaded] of [['volscan','#volscan-mount'],['snapshot','#snap-size'],['btrfs','#btrfs-health']]) {
   await test(`UI-26 ${module} new session starts empty and restores its own state`,async f=>{
    await enter(f,module);assert.equal(await f.page.locator(loaded).count(),1);
    const field=module==='snapshot'?'#snap-size':module==='btrfs'?'#btrfs-dusage':'#volscan-mount';
    const aValue=await f.page.locator(field).inputValue();
    await selectSession(f,'fixture-b');
    assert.equal(await f.page.locator('#tool-title').innerText(),'工具列表','Untouched B must open the tool homepage');
    assert.equal(await f.page.locator('.tool-module-card').count(),6);
    assert.equal(await f.page.locator(loaded).count(),0,'A result must not appear on B homepage');
    await f.page.locator(`[data-module="${module}"]`).click();
    assert.equal(await f.page.locator(loaded).count(),0,'New session must not inherit the previous session DOM');
    await selectSession(f,'fixture-a');
    assert.equal(await f.page.locator(loaded).count(),1,'Original session keeps its own tool result');
    await selectSession(f,'fixture-b');
    assert.equal(await f.page.locator(loaded).count(),0,'Switching twice cannot leak the old result');
    await enter(f,module);
    const bValue=module==='snapshot'?'22G':module==='btrfs'?'42':'/volume2';
    if(module==='volscan')await f.page.locator(field).selectOption(bValue);else await f.page.locator(field).fill(bValue);
    await selectSession(f,'fixture-a');
    assert.equal(await f.page.locator(field).inputValue(),aValue,'A must retain its own form after B uses the tool');
    await selectSession(f,'fixture-b');
    assert.equal(await f.page.locator(field).inputValue(),bValue,'B must retain only its own form');
    if(module==='snapshot')assert.equal(await f.page.locator('#snap-vg option[value="vg_a"]').count(),0,'B topology cannot contain A volume group');
    return {isolated:true};
   });
  }
 }finally{await browser.close();fs.writeFileSync(path.join(output,'browser-results.json'),JSON.stringify(report,null,2));}
 if(report.cases.some(x=>x.status==='TEST_ERROR'))process.exitCode=1;
})().catch(e=>{console.error(e);process.exitCode=1;});
