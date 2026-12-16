'use strict';
// Use the shipped panel and session lifecycle. Resolve requests out of order,
// deliberately ignoring AbortSignal to exercise the generation checks as well.
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace("sid: index ? 'fixture-b'", "toolToken:index?'B1':'A1', sid: index ? 'fixture-b'").replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);let f;
 try{
  fs.mkdirSync(output,{recursive:true});f=await fixture();const p=f.page;
  await p.setViewportSize({width:1180,height:660});
  await p.evaluate(()=>{
    const real=window.fetch;window.held=[];window.touched=[];
    const box=document.getElementById('device-info');
    new MutationObserver(changes=>{for(const change of changes)for(const n of change.addedNodes)if(n.textContent?.includes('正在读取设备信息'))touched.push(n.textContent);}).observe(box,{subtree:true,childList:true});
    window.fetch=(url,opts)=>{
      const u=new URL(url,location.href);if(u.pathname!='/api/device/info')return real(url,opts);
      return new Promise(resolve=>held.push({sid:u.searchParams.get('sid'),token:u.searchParams.get('token'),signal:opts.signal,reply:j=>resolve({json:async()=>j})}));
    };
  });
  const select=async id=>p.evaluate(id=>{window.__selectSessionExternal('fixture-'+id);return document.getElementById('device-info').innerText},id);
  const read=()=>p.locator('#device-info').innerText();
  const resolve=async(index,sn,usage=12)=>p.evaluate(async({index,sn,usage})=>{
    held[index].reply(sn===false?{ok:false,message:'temporary'}:{ok:true,data:sn?{sn,model:'device'+sn,cpu_usage:usage,mem_used:1073741824,mem_total:2147483648,disk_storage_mounts:Array.from({length:8},(_,i)=>({mount:'/volume'+i,total:1000,used:400}))}:{}});
    await new Promise(r=>setTimeout(r,0));
  },{index,sn,usage});
  assert.match(await select('a'),/正在读取/);await p.waitForFunction(()=>held.length===1);await resolve(0,'alpha');assert.match(await read(),/alpha/);
  await p.evaluate(()=>{document.getElementById('device-info').scrollTop=130});
  assert.match(await select('b'),/正在读取/);assert.doesNotMatch(await read(),/alpha/);await p.waitForFunction(()=>held.length===2);await resolve(1,'beta');
  assert.match(await read(),/beta/);await p.evaluate(()=>{touched.length=0});
  assert.match(await select('a'),/alpha/);assert.equal(await p.locator('#device-info').evaluate(el=>el.scrollTop),130);
  assert.match(await select('b'),/beta/);assert.match(await select('a'),/alpha/);
  assert.deepEqual(await p.evaluate(()=>held.slice(2).map(x=>[x.token,x.signal.aborted])),[['A1',true],['B1',true],['A1',false]]);
  await resolve(2,'stale-a');await resolve(3,'stale-b');assert.match(await read(),/alpha/);
  await p.evaluate(()=>{window.oldModel=document.querySelector('[data-key=model]');window.oldUPS=document.querySelector('.dev-ups');});
  await resolve(4,'alpha',79);assert.match(await read(),/79 %/);
  assert(await p.evaluate(()=>oldModel===document.querySelector('[data-key=model]')&&oldUPS===document.querySelector('.dev-ups')));
  assert.equal(await p.locator('#device-info').evaluate(el=>el.scrollTop),130);
  assert.match(await select('b'),/beta/);await resolve(5,false);assert.match(await read(),/beta/);
  assert.match(await select('a'),/79 %/);await resolve(6,null);assert.match(await read(),/alpha/);
  assert.match(await select('b'),/beta/);await resolve(7,false);assert.match(await read(),/数据暂未更新/);
  assert.match(await select('a'),/79 %/);assert.doesNotMatch(await read(),/数据暂未更新/);
  assert.deepEqual(await p.evaluate(()=>touched),[]);
  await p.evaluate(()=>window.dispatchEvent(new CustomEvent('devicedata',{detail:{sid:'fixture-a',token:'A1',data:{sn:'pushed'}}})));
  await resolve(8,'older-than-push');assert.match(await read(),/pushed/);
  await p.click('#device-refresh');await p.click('#tab-tool');await resolve(9,'hidden');await p.click('#tab-device');assert.match(await read(),/pushed/);
  await p.evaluate(()=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',toolToken:'A2',status:'connected'}}})));
  assert.equal(await p.evaluate(()=>held.at(-1).token),'A2');await resolve(10,'obsolete-generation');
  await p.evaluate(()=>window.dispatchEvent(new CustomEvent('devicedata',{detail:{sid:'fixture-a',token:'A1',data:{sn:'obsolete-push'}}})));
  assert.doesNotMatch(await read(),/obsolete|pushed|beta/);await resolve(11,'new-connect');assert.match(await read(),/new-connect/);
  await p.click('#device-refresh');await p.locator('.session-item[data-sid="fixture-a"] .close').click();
  await p.locator('.session-item[data-sid="fixture-a"]').waitFor({state:'detached'});await resolve(12,'removed');
  assert.match(await read(),/beta/);assert.doesNotMatch(await read(),/removed|new-connect/);
  await resolve(13,'beta-fresh');assert.match(await read(),/beta-fresh/);assert.doesNotMatch(await read(),/数据暂未更新/);
  assert.deepEqual(f.evidence.pageErrors,[]);
  console.log('PASS: cold open, immediate A-B-A cache, slow/aborted refresh, unchanged nodes, scroll, partial and failed samples, hidden tab, push race, reconnect, deletion and recovery');
 }catch(e){if(f){console.error(await f.page.evaluate(()=>[held.map(x=>[x.sid,x.token,x.signal.aborted]),document.getElementById('device-info').innerText.slice(0,160)]));}throw e;}
 finally{if(f)await f.close();await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1;});
