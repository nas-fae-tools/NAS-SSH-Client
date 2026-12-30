'use strict';
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harness = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harness, module); h.filename = harness; h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,waitUntil,setBrowser:b=>browser=b};'), harness);
const {fixture, chromium, output, waitUntil, setBrowser} = h.exports;

const modules = ['snapshot','snapshot','volscan','volscan','btrfs','btrfs','btdu','wake','recovery',null];
const records = modules.map((_,i) => ({sid:'nas-'+i, name:`NAS-${i+1}`, status:'connected', toolToken:`gen-${i}-1`,
  host:i<2?'relay.example.test':i===3?'192.0.2.102':`192.0.2.${100+i}`, port:i<2?41000+i:22,
  username:i===3?'operator':'root', sftpAvailable:true, sftpAuto:true}));
const report = {sessions:records.length, switches:0, passed:false};
fs.mkdirSync(output,{recursive:true});

// Keep transport replies pending even when the originating view has been aborted.
function mockTools() {
  const original = window.fetch;
  const mock = window.mock = {calls:[], holds:{}, blockAll:true, block:[], cow:[14.25,72.75], errors:[]};
  window.fetch = async (url, opts={}) => {
    const u = new URL(url,location.href), api=u.pathname.slice(5);
    if (!/^(lvm|snapshot|volume|btrfs|bcache|btdu|wake)\//.test(api)) return original(url,opts);
    const q=Object.fromEntries(u.searchParams), {sid,token}=q, i=Number(sid.split('-')[1]);
    const key=`${i}:${api}`, action=opts.body?JSON.parse(opts.body).action:q.action;
    mock.calls.push({api,...q,action,active:window.__currentSid});
    if (!token || token!==window.__toolSessionInfo(sid)?.toolToken) mock.errors.push('wrong generation '+key);
    const snap={vg:'pool1', name:'data-snap',origin:'data',size:'9G',lv_uuid:`uuid-${i}`,binding:`binding-${i}`,origin_mounted:false,data_percent:String(mock.cow[i])};
    const space={overlay_free:'14.65 GiB',overlay_limit_bytes:12*1024**3};
    const vol={device:'/dev/dm-1',num:'1',mount:'/volume1',short:'volume1',health:'ok',data:{pct:40+i},
      unalloc_h:'20G',used:`${40+i}G`,size:'100G',use_pct:`${40+i}%`,balance:{state:'none'}};
    const job={id:'a'.repeat(24),name:'pool4_bcache/volume4',target:'/volume4',pool_name:'pool4_bcache',pool_volumes:1,
      status:'job',mode:'writeback',header:'/dev/pool4_bcache/volume4_bmeta',cache:'/dev/pool4_bcache/volume4_bdata',
      origin:'/dev/pool4_bcache/volume4',stage:'flushing',device:'/dev/bcache2',dirty:'4.0M',progress:62};
    const data={
      'lvm/info':{...space,ok:true,vgs:[{name:'pool1',free:'40G',lvs:[{name:'data',size:'1T',lv_uuid:'origin-id'}]}],snaps:[snap],free_loops:['/dev/loop7']},
      'lvm/space':space, 'lvm/usage':{ok:true,snaps:[snap]},
      'volume/occupants':{ok:true,complete:true,scan_id:'scan-'+sid,scanned_at:Date.now()/1000,mount:q.mount||'/volume1',
        mounts:['/volume1','/volume2'],total:2,device:'253:1',services:[{unit:`media-${i}.service`,count:1},{unit:'ctl_serv.service',count:1}],
        containers:[],loose:[],sessions:[]},'volume/service':{changed:true},
      'btrfs/info':{mount:q.mount,unalloc_h:`${i}.5 GiB`,data:{used_h:'45G',size_h:'90G',pct:50}},
      'btrfs/scan':{volumes:[vol]},'btrfs/overview':{volumes:[vol]},'btrfs/balance/overview':{volumes:[vol]},
      'btdu/info':{architecture:'x86_64',version:'0.7.2',path:'/root/btdu-static-x86_64',mounts:['/volume1','/volume2'],installed:true},
      'wake/info':{arch:'aarch64',supported:true,installed:true,running:false,total:9000,limit:1073741824,sizes:{plain:9000}},
      'bcache/recovery':action==='scan'?{jobs:[job],items:[]}:job,
    }[api];
    if (!data) mock.errors.push('unexpected call '+key);
    if (mock.blockAll || mock.block.includes(key)) {
      if (mock.holds[key]) mock.errors.push('duplicate request '+key);
      const error=await new Promise(resolve=>mock.holds[key]=resolve);
      if (error) return Response.json({ok:false,message:error});
    }
    return Response.json({ok:true,data});
  };
}

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);
  let f;
  try {
    f=await fixture({sessionRecords:records});const p=f.page;
    p.setDefaultTimeout(4500);
    await p.setViewportSize({width:1450,height:1080});await p.evaluate(mockTools);
    const press=sel=>p.locator(sel).evaluate(e=>e.click());
    const select=async i=>{
      await p.evaluate(id=>{
        document.querySelector(`.session-item[data-sid="${id}"] .name`).click();
        if (!document.querySelector('#tool-body').getClientRects().length) document.querySelector('#tab-tool').click();
        if (window.__currentSid!==id) throw Error('failed to switch '+id);
      }, records[i].sid);
      report.switches++;
    };
    const text=()=>p.locator('#tool-body').textContent();
    const waitText=value=>p.waitForFunction(v=>document.getElementById('tool-body').textContent.includes(v),value);
    const block=(...keys)=>p.evaluate(keys=>mock.block=keys,keys);
    const held=key=>p.waitForFunction(k=>!!mock.holds[k],key);
    const release=async(key,error)=>{
      await p.evaluate(([k,err])=>{mock.holds[k](err);delete mock.holds[k];},[key,error]);
      await p.evaluate(()=>new Promise(r=>setTimeout(r,0)));
    };
    const open=i=>press(`[data-module="${modules[i]}"]`);
    for(let i=0;i<records.length;i++) {
      await select(i);
      assert.equal(await p.textContent('#tool-title'),'工具列表');
      if(!modules[i]) continue;
      await open(i);if(i<6) await press('#tool-detect');
    }
    const home=await p.innerHTML('#tool-body');
    const keys=await p.evaluate(()=>{mock.blockAll=false;return Object.keys(mock.holds);});
    assert.deepEqual([...new Set(keys.map(k=>k.split(':')[0]))].sort(),Array.from({length:9},(_,i)=>String(i)));report.inFlight=keys;
    for(const key of keys.reverse()) {
      await release(key);assert.equal(await p.innerHTML('#tool-body'),home,key);
    }
    console.log('PASS concurrent probes in reverse order, untouched tenth session');
    const fields=['snap-size','snap-size','volscan-mount','volscan-mount','btrfs-dusage','btrfs-dusage','btdu-mount'];
    const values=['7G','8G','/volume1','/volume2','36','48','/volume2'];
    for(let i=0;i<9;i++) {
      await select(i);
      if(i===4||i===5) await press('.bf-vol-card');
      if(i<fields.length) {
        const field=p.locator('#'+fields[i]);
        if(fields[i].endsWith('mount')) {
          if(await field.inputValue()!==values[i]) await field.selectOption(values[i]);
          if(i===3) {await press('#tool-detect');await waitText('media-3.service');}
        } else await field.fill(values[i]);
      }
      if(i===8) await waitText('62%');
    }
    await waitUntil(()=>new Set(f.evidence.sockets.map(s=>s.sid)).size===10,'ten distinct sockets');
    for(let k=0;k<4;k++) for(const {sid} of records) f.writeTerminal(sid,`\r\nstream-${sid}-${k}\r\n`);
    const check=async i=>{
      await select(i);
      const state=await p.evaluate(id=>{
        const el=document.querySelector('#tool-body');
        return {module:el.parentElement.dataset.tool,subtitle:document.querySelector('#tool-subtitle').textContent,
          value:document.getElementById(id)?.value,cow:el.querySelector('.snap-cow')?.textContent,
          services:el.textContent.match(/media-\d\.service/g),leaked:el.dataset.snaps,confirm:!!el.querySelector('#volscan-stopall-go,#snap-confirm,[data-armed]')};
      },fields[i]||'');
      assert.equal(state.module,modules[i]||'list',`NAS ${i} module`);
      if(modules[i]) assert.ok(state.subtitle.includes(records[i].name),state.subtitle);
      if(i<2) assert.ok(state.subtitle.includes('root@relay.example.test:'+(41000+i)));
      if(i===3) assert.ok(state.subtitle.includes('operator@192.0.2.102'));
      if(i<fields.length) assert.equal(state.value,values[i],`NAS ${i} form`);
      if(i<2) assert.equal(state.cow,`COW ${[14.25,72.75][i]}%`);
      else assert.equal(state.leaked,undefined,`NAS ${i} stale LVM metadata`);
      if(i===2||i===3) assert.deepEqual([...new Set(state.services)],[`media-${i}.service`]);
      assert.equal(state.confirm,false);
    };
    for(let n=0;n<100;n++) await check(n*7%10);
    const buffers=await p.evaluate(ids=>ids.map(id=>{
      const b=TermMgr.attach(id).term.buffer.active;
      return Array.from({length:b.length},(_,k)=>b.getLine(k).translateToString(true)).join('\n').match(/stream-nas-\d-\d/g);
    }),records.map(r=>r.sid));
    buffers.forEach((buf,i)=>assert.deepEqual(buf,Array.from({length:4},(_,k)=>`stream-nas-${i}-${k}`)));
    console.log('PASS 100 fast switches and interleaved terminal output');
    await select(6);
    await p.evaluate(()=>Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:async t=>window.copied=t}));
    await press('#btdu-copy');await p.locator('#toasts .toast[data-title="复制成功"]').waitFor();
    assert.equal(await p.evaluate(()=>window.copied),'/root/btdu-static-x86_64 /volume2');
    await select(9);assert.equal(await p.locator('#toasts .toast[data-title="复制成功"]').count(),0);
    // Initiate a confirmation, switch away and back: a pending action must never survive.
    for (const [i,trigger,confirm] of [[0,'[data-action="snap-delete"]','#snap-confirm'],[2,'#volscan-stopall','#volscan-stopall-go']]) {
      await select(i);await press(trigger);await p.locator(confirm).waitFor();
      assert.ok((await text()).includes(i===0?'root@relay.example.test:41000':'root@192.0.2.102'));
      await check(i+1);await check(i);
    }
    await block('2:volume/service','3:volume/service');
    for (const i of [2,3]) {
      await select(i);await press('#volscan-stopall');await press('#volscan-stopall-go');await held(`${i}:volume/service`);
    }
    await select(9);await release('3:volume/service','fixture failure');await release('2:volume/service');
    assert.equal(await p.innerHTML('#tool-body'),home);
    const actions=await p.evaluate(()=>mock.calls.filter(x=>x.api==='volume/service'));
    assert.deepEqual(actions.map(x=>[x.sid,x.active,x.token,x.mount,x.unit,x.scan_id,x.action]),[2,3].map(i=>
      [`nas-${i}`,`nas-${i}`,`gen-${i}-1`,values[i],`media-${i}.service`,`scan-nas-${i}`,'stop']));
    await check(2);assert.match(await text(),/成功 1\/1/);assert.doesNotMatch(await text(),/fixture failure|执行中/);
    await check(3);assert.match(await text(),/fixture failure/);assert.doesNotMatch(await text(),/成功 1\/1|执行中/);
    console.log('PASS simultaneous background tasks, protected service exclusion, targets, confirmations and results');

    const reconnect=i=>p.evaluate(r=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:r.sid,
      data:{...r,toolToken:r.toolToken+'-next'}}})),records[i]);
    await block('0:lvm/usage');await select(0);await held('0:lvm/usage');await select(1);
    await p.evaluate(()=>mock.cow[0]=39.17);await block();await reconnect(0);
    await waitText('72.75%');await select(0);await waitText('39.17%');await release('0:lvm/usage');
    assert.match(await text(),/39.17%/);assert.doesNotMatch(await text(),/14.25%/);
    await block('1:lvm/info');await select(1);await press('#tool-detect');await held('1:lvm/info');await select(9);
    await press('.session-item[data-sid="nas-1"] .close');await p.locator('.session-item[data-sid="nas-1"]').waitFor({state:'detached'});
    await release('1:lvm/info');assert.equal(await p.innerHTML('#tool-body'),home);
    assert.equal(await p.evaluate(()=>!!window.__toolSessionInfo('nas-1').sid),false);
    console.log('PASS late responses after background reconnect and closing another connection');
    await select(6);await press('#tool-back');await block('6:btdu/info');await open(6);await held('6:btdu/info');
    await select(9);await release('6:btdu/info','probe timeout');assert.equal(await p.innerHTML('#tool-body'),home);
    await select(6);assert.match(await text(),/probe timeout/);assert.equal(await p.locator('#btdu-copy').count(),0);
    await block();await press('#tool-back');await open(6);await p.locator('#btdu-mount').waitFor();
    assert.equal(await p.inputValue('#btdu-mount'),'/volume2');
    // Same volume path on two hosts. A late read must neither open a closed panel nor draw into B.
    const info='#btrfs-info-btn', panel='#btrfs-volume-info', key='4:btrfs/info';
    const collapsed=async()=>{
      assert.equal(await p.getAttribute(info,'aria-expanded'),'false');
      assert.equal(await p.isHidden(panel),true);
    };
    await select(4);await block(key);await press(info);await held(key);await press(info);await collapsed();
    await release(key);await collapsed();
    await press(info);await held(key);await select(5);await collapsed();await press(info);await waitText('5.5 GiB');
    await release(key);assert.doesNotMatch(await text(),/4\.5 GiB/);
    await select(4);await waitText('4.5 GiB');await press(info);await collapsed();
    await select(5);await waitText('5.5 GiB');await select(4);await collapsed();
    await press(info);await held(key);await reconnect(4);await p.locator('.bf-vol-card').waitFor();await press('.bf-vol-card');
    await release(key);await collapsed();await block();
    await select(5);await press(info);await collapsed();
    assert.equal((await p.evaluate(()=>mock.calls.filter(x=>x.api==='btrfs/info'))).length,4,'closing must not fetch');
    console.log('PASS closing in flight, same mount on two hosts, reconnect and late detail responses');
    // Background failures must be presented only in the originating panel; controls must recover after rescanning.
    for (const [i,api,button] of [[2,'volume/occupants','#volscan-stopall'],[4,'btrfs/scan','#btrfs-start'],[0,'lvm/info',null]]) {
      const key=i+':'+api;
      await select(i);await block(key);await press('#tool-detect');await held(key);
      if(button) assert.equal(await p.isDisabled(button),true);
      await select(9);await release(key,'probe timeout '+i);assert.equal(await p.innerHTML('#tool-body'),home);
      await select(i);await waitText('probe timeout '+i);
      if(button) assert.equal(await p.isDisabled(button),true);
      await block();await press('#tool-detect');await p.waitForFunction(()=>!document.querySelector('#tool-body').textContent.includes('probe timeout'));
      if(button) assert.equal(await p.isDisabled(button),false);
    }
    await select(5);await block('5:btrfs/info');await press(info);await held('5:btrfs/info');await select(4);
    await press('.session-item[data-sid="nas-5"] .close');await p.locator('.session-item[data-sid="nas-5"]').waitFor({state:'detached'});
    await release('5:btrfs/info');await collapsed();assert.doesNotMatch(await text(),/5\.5 GiB/);
    console.log('PASS failed probes, retry, notification ownership, closed session and target labels');
    report.calls=await p.evaluate(()=>mock.calls);assert.deepEqual(await p.evaluate(()=>mock.errors),[]);
    assert.deepEqual(f.evidence.pageErrors,[]);assert.deepEqual(f.evidence.violations,[]);
    report.passed=true;console.log('PASS',report.switches,'switches,',report.calls.length,'requests');
  } finally {
    if(f){if(!report.passed)console.error(await f.page.evaluate(()=>[document.querySelector('#tool-body')?.innerText.slice(0,400),mock.errors,mock.calls.slice(-4)]));await f.close();}
    await browser.close();fs.writeFileSync(path.join(output,'multi-session.json'),JSON.stringify(report,null,2));
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
