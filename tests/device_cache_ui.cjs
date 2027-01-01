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
  await resolve(4,'alpha',79);assert.match(await read(),/79%/);
  assert(await p.evaluate(()=>oldModel===document.querySelector('[data-key=model]')&&oldUPS===document.querySelector('.dev-ups')));
  assert.equal(await p.locator('#device-info').evaluate(el=>el.scrollTop),130);
  assert.match(await select('b'),/beta/);await resolve(5,false);assert.match(await read(),/beta/);
  assert.match(await select('a'),/79%/);await resolve(6,null);assert.match(await read(),/alpha/);
  assert.match(await select('b'),/beta/);await resolve(7,false);assert.match(await read(),/数据暂未更新/);
  assert.match(await select('a'),/79%/);assert.doesNotMatch(await read(),/数据暂未更新/);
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
  const push=data=>p.evaluate(data=>window.dispatchEvent(new CustomEvent('devicedata',{
    detail:{sid:'fixture-b',token:'B1',data:{sn:'usage',...data}}
  })),data);
  const ups={ups_available:true,ups_connected:true,ups_source:'nut',ups_brand:'fixture-brand',ups_model:'US7000',ups_runtime_min:51};
  for(const [reading,expected] of [[100,null],['9.9 %','9.9%'],['10%',null],[0,'0%'],[null,null],['0％','0%'],['',null],['unknown',null],[-1,null],['9','9%'],[10,null]]){
    await push({...ups,ups_battery:reading});
    assert.deepEqual(await p.locator('.dev-ups .dev-row').allTextContents(),
      ['连接状态已连接','型号US7000',...(expected ? ['电池电量'+expected] : [])],String(reading));
  }
  const fw={...ups,ups_brand:'UGREEN',ups_firmware:{version:'V3.44',confidence:'estimated',raw:'3440',transport:'upsc'}};
  await push({...fw,ups_battery:100});
  assert.deepEqual(await p.locator('.dev-ups .dev-row').allTextContents(),['连接状态已连接','型号US7000','固件版本V3.44（推测）']);
  assert.match(await p.locator('[data-key=ups-fw]').getAttribute('title'),/3440/);
  await push({...fw,ups_model:'US3000',ups_firmware:{version:'V3.3',confidence:'estimated',raw:'33',transport:'nut_socket'}});
  assert.deepEqual(await p.locator('.dev-ups .dev-row').allTextContents(),['连接状态已连接','型号US3000','固件版本V3.3（推测）']);
  assert.match(await p.locator('[data-key=ups-fw]').getAttribute('title'),/NUT 驱动直读.*outlet.id = 33/);
  await push({...fw,ups_battery:3,ups_firmware:{version:'V3.4400',confidence:'reported',field:'ups.firmware'}});
  assert.equal(await p.locator('[data-key=ups-fw]').getAttribute('title'),'ups.firmware');
  assert.deepEqual(await p.locator('.dev-ups .dev-row').allTextContents(),['连接状态已连接','型号US7000','固件版本V3.4400','电池电量3%']);
  await push({...fw,ups_firmware:{version:null,confidence:'unknown',reason:'未上报'}});
  assert.equal(await p.innerText('[data-key=ups-fw]'),'未知');
  await push({...fw,ups_brand:'Other'});assert.equal(await p.locator('[data-key=ups-fw]').count(),0);
  await push({...fw,ups_connected:false});assert.equal(await p.locator('[data-key=ups-fw]').count(),0);
  await push({...ups,ups_connected:false,ups_battery:'2',cpu_usage:'',mem_total:0});
  assert.deepEqual(await p.locator('.dev-ups .dev-row').allTextContents(),['连接状态未连接']);
  assert.deepEqual(await p.locator('.dev-resources .dev-pct').allTextContents(),['—','—']);
  assert.equal(await p.locator('.dev-cpu-spec').count(),0);
  assert.equal(await p.locator('.dev-memory-sizes').textContent(),'— / —');
  await push({cpu_usage:0,mem_total:1024,mem_used:0});
  assert.deepEqual(await p.locator('.dev-resources .dev-pct').allTextContents(),['0%','0%']);
  assert.equal(await p.locator('.dev-resources .dev-arc').count(),0);assert.match(await read(),/0 B/);
  await push({cpu_usage:4.9,mem_total:100,mem_used:77});
  assert.deepEqual(await p.locator('.dev-resources .dev-pct').allTextContents(),['4.9%','77%']);
  assert.equal(await p.locator('[data-key="mem-usage"].warn').count(),1);
  const processor={cpu_model:'Intel(R) Core(TM) Ultra 7 255H',cpu_cores:16,cpu_threads:16};
  await push({...processor,cpu_usage:3.6,mem_used:48.20*1024**3,mem_total:62.34*1024**3});
  assert.equal(await p.locator('[data-key="cpu"]').textContent(),'Intel Core Ultra 7 255H');
  assert.equal(await p.locator('.dev-cpu-spec').textContent(),'16 核');
  // Display names are compact, but the existing double-click still copies the full values.
  await p.evaluate(()=>{window.copied=[];Object.defineProperty(navigator.clipboard,'writeText',{value:async text=>copied.push(text)});});
  await p.locator('[data-key="cpu"]').dblclick();await p.locator('.dev-memory-sizes strong').dblclick();
  assert.deepEqual(await p.evaluate(()=>copied),[processor.cpu_model+' 16 核','48.20 GB / 62.34 GB']);
  await push({...ups,...processor,ups_battery:9,cpu_usage:99.9,mem_total:1024,mem_used:1024,disk_storage_mounts:[
      ...[0,1,9,750,1000].map((used,i)=>({mount:'/volume'+i,total:1000,used})),
      {mount:'/mnt/@ugvault',used:501,total:1000},{mount:'/mnt/@ugvault/private',used:501,total:1000}
    ],disk_system_mounts:[{mount:'/tmp',fstype:'tmpfs',used:57.2*1024**2,total:31.17*1024**3}]});
  assert.deepEqual(await p.locator('.dev-pct').allTextContents(),['99.9%','100%','0%','<1%','<1%','75%','100%','<1%']);
  await p.locator('.dev-mount .ms strong').last().dblclick();
  assert.equal(await p.evaluate(()=>copied.at(-1)),'57.2 MB / 31.17 GB');
  assert.equal(await p.locator('.dev-resources .dev-ring.crit').count(),2);
  for(const theme of ['dark','carbonfox','kanagawa','rosepine','obsidian','light','edge','porcelain','linen','mist','sage']){
    await p.selectOption('#theme-select',theme);
    for(const width of [264,340]){
      const stats=await p.evaluate(width=>{
        document.getElementById('files-pane').style.cssText=`width:${width}px;max-width:${width}px;min-width:0;flex:0 0 ${width}px`;
        const box=document.getElementById('device-info');
        const rings=[...box.querySelectorAll('.dev-ring')];
        const rail=el=>getComputedStyle(el.querySelector('circle')).stroke;
        const [cpu,mem]=rings.map(el=>el.getBoundingClientRect());
        const model=box.querySelector('[data-key="cpu"]').getBoundingClientRect();
        const sizes=box.querySelector('.dev-memory-sizes').getBoundingClientRect();
        const aligned=rings.every(r=>{
          const rect=r.getBoundingClientRect(),row=r.parentElement;
          return rect.right===cpu.right && rect.right===row.getBoundingClientRect().right &&
            row.firstElementChild.getBoundingClientRect().right<=rect.left;
        });
        return {fits:box.scrollWidth<=box.clientWidth+1 && rings.every(r=>r.offsetWidth===r.offsetHeight && r.offsetWidth===36 &&
            r.querySelector('.dev-pct').offsetWidth<=r.offsetWidth-7),
          stacked:aligned && cpu.bottom<mem.top && model.right<=cpu.left && model.bottom<mem.top && sizes.right<=mem.left,
          distinct:rings.every(r=>rail(r)!==getComputedStyle(r.closest('.dev-card')).backgroundColor),
          hiddenVault:!box.textContent.includes('@ugvault'),
          arcs:rings.slice(2).map(r=>r.querySelector('.dev-arc')?.getAttribute('stroke-dasharray')??(r.querySelector('.dev-arc')?'full':'empty'))};
      },width);
      assert(stats.fits && stats.stacked && stats.distinct && stats.hiddenVault,theme+' '+width+' '+JSON.stringify(stats));
      assert.equal(stats.arcs[0],'empty');assert.equal(stats.arcs[4],'full');
      assert.deepEqual(stats.arcs.slice(1,4).map(s=>Math.round(parseFloat(s)*10)),[1,9,750]);
    }
  }
  await push({cpu_model:'Processor'.repeat(12),cpu_cores:64,cpu_threads:128,mem_total:1024**4,mem_used:999*1024**3,
    disk_storage_mounts:[{mount:'/volume123456',fstype:'btrfs',used:12345.67*1024**3,total:42123.45*1024**3}]});
  assert(await p.evaluate(()=>{
    const box=document.getElementById('device-info');
    document.getElementById('files-pane').style.cssText='width:264px;min-width:0;flex:0 0 264px';
    const model=box.querySelector('[data-key="cpu"]').getBoundingClientRect();
    const cpu=box.querySelector('[data-key="cpu-usage"]').getBoundingClientRect();
    const disk=box.querySelector('.dev-mount .dev-ring').getBoundingClientRect();
    return box.scrollWidth<=box.clientWidth+1 && model.height>18 && model.right<=cpu.left && cpu.left===disk.left &&
      [...box.querySelectorAll('.dev-capacity > *')].every(el=>el.getBoundingClientRect().right<=cpu.left);
  }));
  assert.deepEqual(f.evidence.pageErrors,[]);
  console.log('PASS: compact CPU/memory and storage rings, UPS threshold, cold open, immediate A-B-A cache, slow/aborted refresh, unchanged nodes, scroll, partial and failed samples, hidden tab, push race, reconnect, deletion and recovery');
 }catch(e){if(f){console.error(await f.page.evaluate(()=>[held.map(x=>[x.sid,x.token,x.signal.aborted]),document.getElementById('device-info').innerText.slice(0,160)]));}throw e;}
 finally{if(f)await f.close();await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1;});
