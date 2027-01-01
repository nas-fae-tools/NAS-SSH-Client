'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harness=path.join(__dirname,'focus_workspace_ui.cjs'),h=new Module(harness,module);
h.filename=harness; h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,setBrowser:b=>browser=b};'),harness);
(async()=>{
 const {fixture,chromium,setBrowser}=h.exports;
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || undefined});setBrowser(browser);let f;
 try{
  f=await fixture();const p=f.page,id='a'.repeat(24), pool='ug_1063BC_1787543172_pool4_bcache';let stage='scan', scenario='volumes',resolveScan,failUnmount=true,heldStatus,releaseStatus,delayPoll=false;
  const base={mode:'writeback',pool_name:pool,pool_volumes:2,ready:false};
  const item=(num, state,more)=>({...base,id:`item${num}`,name:`${pool}/volume${num}`,target:`/volume${num}`,status:state,header:`/dev/${pool}/volume${num}_bmeta`,cache:`/dev/${pool}/volume${num}_bdata`,origin:`/dev/${pool}/volume${num}`,...more});
  const items=[item(3,'online',{device:'/dev/bcache0',dirty:'0.0k',clean:true}),item(4,'online',{device:'/dev/bcache1',dirty:'4.9G'}),item(6,'clean',{pool_name:'another_pool6_bcache',pool_volumes:1}),item(7,'abnormal',{pool_name:null,error:'缓存已脱离，无法确认脏数据是否已回写。'}),item(8,'abnormal',{pool_name:null,error:'数据库仍登记缓存数据卷 volume1_bdata，LVM 中已找不到该卷。'}),item(9,'unknown',{pool_name:null,ready:true}),item(11,'eligible',{pool_name:'live_pool8_bcache',pool_volumes:1,id,ready:true,revision:'rev'})];
  const job=(state=stage,num=11)=>({...item(num,'job',{}),id: num===11?id:`job${num}`,stage:state,device:'/dev/bcache2',dirty:'4.0M',progress:20,mount:state==='done'?'/volume'+num:'/mnt/nas-ssh-bcache-check/test',backup:state==='done'?'/etc/nas_storage/storage.backup':'',writeback_verified:['mounted','unmounted','removing','done'].includes(state),can_delete:state==='unmounted',error:state==='blocked'?'设备关联已改变，操作已停止。':''});
  await f.context.route('**/api/bcache/recovery?**',async route=>{
   const x=route.request().postDataJSON();let data;
   if(new URL(route.request().url()).searchParams.get('sid')==='fixture-b')return route.fulfill({json:{ok:true,data:{items:[],jobs:[]}}});
   if (x.action==='status' && delayPoll) {
    delayPoll=false;heldStatus?.();await new Promise(resolve=>{releaseStatus=resolve;});
   }
   if (x.action==='unmount' && failUnmount) {
    failUnmount=false;return route.fulfill({json:{ok:false,message:'验证数据卷正在被占用。请关闭正在查看该卷的文件或窗口，将终端切换到挂载目录以外，再重试卸载。'}});
   }
   if(x.action==='scan'){
    if(scenario==='pending') await new Promise(resolve=>{resolveScan=resolve;});
    if(scenario==='fail')return route.fulfill({json:{ok:false,message:'连接已中断'}});
    if(scenario==='gallery')data={items:items.filter(i=>[3,6,7,11].includes(+i.target.slice(7))),jobs:['starting','flushing','mounted','unmounted','removing','done','blocked'].map((s,i)=>job(s,i+20))};
    else if(scenario==='manual') data={items:[],jobs:[{...job('done'),name:'ug_1063BC_1787543172_pool4/volume1',mode:'writeback',pool_name:pool,pool_volumes:1,private_target:true,device_only:true,manual_mount:true,mount:'',target:''}]};
    else data={items:scenario==='empty'?[]:items,jobs:[]};
   }else if(scenario==='gallery') data=job('starting',20);
   else{assert.equal(x.id,id);if(x.action==='start'){assert.equal(x.revision,'rev');stage='flushing';}if(x.action==='unmount')stage='unmounted';if(x.action==='delete'){assert.equal(x.verified,true);stage='done';}data=job();}
   return route.fulfill({json:{ok:true,data}});
  });
  const body=p.locator('#tool-body'),card=(target)=>body.locator('.rc-card').filter({has:p.getByRole('heading',{name:target,exact:true})});
  const scan=p.locator('#tool-detect');
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();await p.locator('[data-module=recovery]').click();
  await card('/volume4').waitFor();await p.locator('#files-pane').evaluate(el=>{el.style.setProperty('width','340px','important');el.style.setProperty('flex','0 0 340px','important');});
  assert(Math.abs((await p.locator('#files-pane').boundingBox()).width-340)<1);
  assert.equal(await scan.evaluate(el=>el.parentElement.className),'tool-heading');
  assert.equal(await body.getByText('缓存池 pool4',{exact:true}).count(),1);
  for(const [n,device,dirty] of [[3,'/dev/bcache0','0.0 k'],[4,'/dev/bcache1','4.9 G']]){
   const c=card(`/volume${n}`);await c.getByText('正常',{exact:false}).first().waitFor();await c.getByText(device,{exact:true}).waitFor();assert.equal((await c.locator('.rc-metrics strong').innerText()).trim(),dirty);
   assert.equal(await c.locator('button,[role=alert]').count(),0);
  }
  const details=card('/volume3').locator('details');assert.equal(await details.getAttribute('open'),null);await details.locator('summary').click();await details.getByText(items[0].header,{exact:true}).waitFor();assert.equal(await card('/volume4').locator('details[open]').count(),0);
  await scan.click();await card('/volume3').locator('details[open]').waitFor();const control=details.locator('summary');
  const pos=await control.boundingBox();await p.mouse.click(pos.x+pos.width-20,pos.y+pos.height/2);
  assert.equal(await details.getAttribute('open'),null);await scan.click();await card('/volume3').waitFor();assert.equal(await details.getAttribute('open'),null);
  await control.focus();await p.keyboard.press('Enter');assert.notEqual(await details.getAttribute('open'),null);await p.keyboard.press('Space');assert.equal(await details.getAttribute('open'),null);
  await card('/volume8').getByRole('alert').waitFor();assert.match(await card('/volume7').innerText(),/缓存已脱离/);
  assert.equal(await body.locator('[data-bc=start]').count(),1);await card('/volume6').getByText('当前缓存无脏数据，无需回写').waitFor();
  for(const n of [7,8,9])assert.equal(await card(`/volume${n}`).locator('button,.rc-good').count(),0);
  await body.locator('[data-bc=start]').click();
  await body.locator('progress').waitFor();
  assert(await body.locator('[data-bc=delete]').isDisabled());
  stage='mounted';
  const current=card('/volume11'),unmount=current.getByRole('button',{name:'卸载验证数据卷',exact:true});
  await unmount.waitFor();
  assert.equal(await current.locator('.rc-readonly').count(),0);
  await current.getByText('已锁定',{exact:true}).waitFor();
  assert(await current.getByLabel('已核对数据无误').isDisabled());
  assert.match(await current.locator('.rc-locked').innerText(),/先卸载验证数据卷/);
  const handle=await unmount.elementHandle();await unmount.focus();
  const polling=new Promise(resolve=>{heldStatus=resolve;});delayPoll=true;await polling;
  assert(await handle.evaluate(el=>el.isConnected && !el.disabled && el===document.activeElement));
  // A user action must work even while a read-only poll is outstanding.
  await unmount.click();releaseStatus();
  await current.getByRole('alert').filter({hasText:'正在被占用'}).waitFor();
  const nextPolling=new Promise(resolve=>{heldStatus=resolve;});delayPoll=true;await nextPolling;
  releaseStatus();await p.waitForResponse(r=>r.url().includes('/api/bcache/recovery') && r.request().postDataJSON().action==='status');
  await current.getByRole('alert').filter({hasText:'正在被占用'}).waitFor();
  await unmount.click();await p.waitForFunction(()=>!document.querySelector('[data-bc-check]')?.disabled);
  assert.equal(await current.getByRole('alert').count(),0);
  assert(await current.locator('[data-bc=delete]').isDisabled());
  await current.locator('[data-bc-check]').check();await current.locator('[data-bc=delete]').click();
  await current.getByText('✓ 原卷已只读挂载',{exact:true}).waitFor();
  await current.locator('.rc-readonly code').getByText('/volume11',{exact:true}).waitFor();
  await current.getByText('存储已恢复，请检查数据库中是否有缓存残留。').waitFor();
  assert.doesNotMatch(await current.innerText(),/sqlite3|UNION ALL/);
  await p.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.__queryCopy=text;}}}));
  const copy=current.getByRole('button',{name:'复制查询命令'});
  await copy.click();await p.locator('#toasts .toast.ok').filter({hasText:'复制成功'}).waitFor();
  assert.match(await p.evaluate(()=>window.__queryCopy),/^sqlite3 -readonly .*SELECT .*FROM cache_volume UNION ALL SELECT .*FROM cache_pool/);
  await p.evaluate(()=>{navigator.clipboard.writeText=async()=>{throw Error('denied')};document.execCommand=()=>false;});
  await copy.click();await p.locator('#toasts .toast.err').filter({hasText:'复制失败，请重试'}).waitFor();
  scenario='pending';await scan.click();await body.locator('.rc-active').filter({hasText:'扫描中'}).waitFor();scenario='empty';resolveScan();await body.getByText(/无缓存卷/).waitFor();scenario='fail';await scan.click();await body.getByRole('alert').filter({hasText:'连接已中断'}).waitFor();
  scenario='gallery';await scan.click();await card('/volume26').getByRole('alert').waitFor();
  for(const state of ['starting','flushing','mounted','unmounted','removing','done','blocked'])assert.equal(await body.locator(`[data-rc-state=${state}]`).count(),1);
  for(const theme of ['dark','light']){await p.evaluate(t=>document.documentElement.setAttribute('data-theme',t),theme);assert(await body.evaluate(e=>e.scrollWidth<=e.clientWidth+1));}
  if(process.env.BCACHE_CARD_QA){
   await p.addStyleTag({content:'#toasts { visibility:hidden; }'});const dest=process.env.BCACHE_CARD_QA;fs.mkdirSync(dest,{recursive:true});await p.evaluate(()=>document.documentElement.setAttribute('data-theme','carbonfox'));
   for(const state of ['online','clean','abnormal','eligible','starting','flushing','mounted','unmounted','removing','done','blocked'])await body.locator(`[data-rc-state=${state}]`).first().screenshot({path:path.join(dest,state+'.png')});
  }
  scenario='manual'; await scan.click();
  const manual=body.locator('[data-rc-state=manual_mount]'); await manual.waitFor();
  assert.equal(await manual.locator('.rc-badge').innerText().then(t=>t.trim().endsWith('待手动挂载')),true);
  assert.equal(await manual.locator('.rc-manual-mount span').textContent(),'原挂载点未知，请手动选择挂载点。');
  assert.equal(await manual.getByText('✓ 原卷已只读挂载').count(),0);
  if(process.env.MANUAL_MOUNT_PREVIEW){
    await p.evaluate(()=>document.documentElement.setAttribute('data-theme','dark'));
    await p.locator('#files-pane').evaluate(el=>{el.style.setProperty('width','435px','important');el.style.setProperty('flex','0 0 435px','important');});
    await p.evaluate(()=>document.fonts.ready);await p.mouse.move(0,0);
    await p.addStyleTag({content:'#toasts {visibility:hidden;}'});
    const header=await p.locator('#body-tool .tool-heading').boundingBox(), box=await manual.boundingBox();
    const left=Math.max(0,Math.floor(Math.min(box.x,header.x)-8)),top=Math.floor(header.y-8);
    await p.screenshot({path:process.env.MANUAL_MOUNT_PREVIEW,clip:{x:left,y:top,width:Math.min(1400-left,Math.ceil(Math.max(box.x+box.width,header.x+header.width)+8-left)),height:Math.ceil(box.y+box.height+10-top)}});
  }
  await p.locator('#tool-back').click();await p.locator('[data-module=btrfs]').click();assert.equal(await scan.evaluate(el=>el.parentElement.className),'tool-heading');assert.equal(await scan.innerText(),'扫描存储卷');assert.equal(await p.locator('#body-tool.rc-view').count(),0);
  await p.locator('#tool-back').click();scenario='volumes';await p.locator('[data-module=recovery]').click();await card('/volume4').waitFor();
  scenario='pending';await scan.click();await body.locator('.rc-active').filter({hasText:'扫描中'}).waitFor();
  await p.locator('.session-item[data-sid="fixture-b"] .name').click();await p.locator('#tab-tool').click();
  assert.equal(await p.locator('#tool-title').innerText(),'工具列表');assert.equal(await body.locator('.rc-card').count(),0,'Untouched B cannot inherit A recovery cards');
  await p.locator('[data-module=recovery]').click();
  await body.getByText(/无缓存卷/).waitFor();assert.equal(await body.locator('h3,h4').filter({hasText:'/volume4'}).count(),0);
  scenario='volumes';resolveScan();await p.waitForTimeout(180);
  assert.equal(await body.locator('.rc-card').count(),1);assert.match(await body.innerText(),/无缓存卷/);
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();await card('/volume4').waitFor();
  await p.locator('.session-item[data-sid="fixture-b"] .name').click();await p.locator('#tab-tool').click();await body.getByText(/无缓存卷/).waitFor();
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();await card('/volume4').waitFor();
  // A fresh connection must not wait for or accept an older scan.
  let releaseOld,oldSeen;
  const oldGate=new Promise(r=>releaseOld=r),oldArrived=new Promise(r=>oldSeen=r);
  const staleHandler=async route=>{
   if(new URL(route.request().url()).searchParams.get('token')==='recovery-new')return route.fulfill({json:{ok:true,data:{items:[],jobs:[]}}});
   oldSeen();await oldGate;await route.fulfill({json:{ok:true,data:{items,jobs:[]}}});
  };
  await f.context.route('**/api/bcache/recovery?**',staleHandler);await scan.click();await oldArrived;
  await p.evaluate(()=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',status:'connected',toolToken:'recovery-new'}}})));
  await body.getByText(/无缓存卷/).waitFor();releaseOld();await p.waitForTimeout(150);
  assert.equal(await card('/volume4').count(),0,'Old generation cannot replace a fresh recovery scan');
  await f.context.unroute('**/api/bcache/recovery?**',staleHandler);
  // Removed sessions cannot be recreated by a late scan.
  scenario='pending';await scan.click();await body.locator('.rc-active').filter({hasText:'扫描中'}).waitFor();
  await p.locator('.session-item[data-sid="fixture-b"] .name').click();await p.locator('#tab-tool').click();
  const bHtml=await body.innerHTML();await p.evaluate(()=>Tool.drop('fixture-a'));
  scenario='volumes';resolveScan();await p.waitForTimeout(150);assert.equal(await body.innerHTML(),bHtml);
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();
  assert.equal(await p.locator('#tool-title').innerText(),'工具列表');
  scenario='manual';await p.locator('[data-module=recovery]').click();await body.locator('[data-rc-copy]').waitFor();
  await p.evaluate(()=>{document.querySelectorAll('#toasts .toast').forEach(e=>e.remove());Status.copyText=()=>new Promise(resolve=>window.__finishRecoveryCopy=resolve);});
  await body.locator('[data-rc-copy]').click();await p.waitForFunction(()=>typeof window.__finishRecoveryCopy==='function');
  await p.locator('.session-item[data-sid="fixture-b"] .name').click();await p.locator('#tab-tool').click();
  await p.evaluate(()=>window.__finishRecoveryCopy(true));await p.waitForTimeout(100);
  assert.equal(await p.locator('#toasts .toast').count(),0,'A delayed clipboard notification must not appear in B');
  assert.deepEqual(f.evidence.pageErrors,[]);console.log('PASS recovery scan, all card states, two volumes, 340 px layout, progress, polling, deletion gates, navigation and themes');
 }finally{if(f)await f.close();await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
