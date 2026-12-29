'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace("sid: index ? 'fixture-b'", "toolToken:index?'B1':'A1', sid: index ? 'fixture-b'").replace('sftpAvailable: true, sftpAuto: true','sftpAvailable: false, sftpAuto: false').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});setBrowser(browser);let f;
 try {
  fs.mkdirSync(output,{recursive:true});f=await fixture();const p=f.page;p.setDefaultTimeout(5500);
  let firstAwake=true, tick=0,idleVersion='',noDrives=false,customPower=null;const standbyOps=[];
  await p.evaluate(()=>{
    const original=window.setTimeout,cancel=window.clearTimeout;
    const timers=new Map();
    window.wakeDelays=()=>[...timers.values()].map(x=>x.delay);
    window.fireWake=()=>{
      if(timers.size!==1)throw Error(`Expected one wake timer, got ${timers.size}`);
      const [id,{fn}]=timers.entries().next().value;
      window.clearTimeout(id);return fn();
    };
    window.clearTimeout=id=>{timers.delete(id);return cancel(id);};
    window.setTimeout=function(fn,delay,...args){
      if (String(fn).includes('wakeVisible') && String(fn).includes('/api/wake/info?')) {
        const id=original(()=>{},600000);timers.set(id,{fn,delay});return id;
      }
      return original(fn,delay,...args);
    };
  });
  let manual=false,replaced=false;const manualOps=[],pageRequests=[];
  const actionLog=[];let pending=null, installed=false, running=false, version='missing';const proof='a'.repeat(64), upgrades=[];
  const select=async id=>{await p.locator(`.session-item[data-sid="fixture-${id}"] .name`).click();await p.locator('#tab-tool').click();};
  const wait=async text=>p.locator('#tool-body').getByText(text,{exact:true}).first().waitFor();
  const click=sel=>p.locator(sel).click();
  const reconnect=async token=>p.evaluate(toolToken=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',status:'connected',toolToken}}})),token);
  function hold(action){let arrive, release;const seen=new Promise(r=>arrive=r),gate=new Promise(r=>release=r);pending={action,arrive,gate};return {seen,release};}
  await f.context.route('**/api/wake/**',async r=>{
    const u=new URL(r.request().url()),a=u.pathname.split('/').at(-1),q=u.searchParams,s=q.get('sid'),token=q.get('token'),b=s==='fixture-b';
    actionLog.push([s,token,a,r.request().method(),q.get('run')]);
    if(pending?.action===a){const g=pending;pending=null;g.arrive();const reply=await g.gate;return r.fulfill({json:reply||{ok:false,message:'stale-notice'}});}
    if(a==='migrate'||a==='stop_manual'){
     manualOps.push([a,q.get('expected'),q.get('expected_disk'),q.get('resume'),q.get('run'),token]);
     manual=false;running=a==='migrate';installed=running;version=running?'current':'missing';
    }
    if(a==='install'){installed=true;version='current';}
    if(a==='upgrade'){upgrades.push([q.get('expected'),q.get('arch'),q.get('run'),token]);version='current';installed=true;}
    if(a==='start')running=true;if(a==='stop')running=false;
    const data={arch:b?'aarch64':'x86_64',run:!b&&running?'12-123':'',running:!b&&running,owned:!b&&running,supported:true,installed:!b&&installed,sizes:{evidence:b?0:20000,plain:5000},total:b?5000:25000,limit:1073741824};
    const state=b?'missing':version;
    if(!b&&!installed&&state==='missing')data.total=0;
    const build=state==='missing'?'':state==='older'?'2026.12.16.1':state==='current'?'2026.12.16.5':'2027.1.1.1';
    Object.assign(data,{can_review:!b,state,build,bundled:'2026.12.16.5',active_build:data.running?build:'',elapsed:43927,
      can_upgrade:state==='older',installed:state==='current',conflict:state==='newer_hint'||state==='unknown',digest:proof,resumed:a==='upgrade'&&data.running});
    if(!b&&manual)Object.assign(data,{standalone:'wake_io.x86',state:'missing',owned:false,build:'',installed:false,total:269824,
      manual_files:[{name:'wake_io.x86',state:replaced?'current':'older',build:replaced?'2026.12.16.5':'2026.12.15.1'}],
      standalone_sha:proof,disk_sha:replaced?'b'.repeat(64):proof,replaced,active_build:'2026.12.15.1',can_migrate:true,migrate_resume:true,elapsed:60420});
    if(a==='migrate')data.resumed=true;
    if(!b && idleVersion)Object.assign(data,{state:'missing',installed:false,running:false,owned:false,standalone:'',run:'',
      manual_files:[{name:'wake_io.x86',state:idleVersion,build:'2026.12.16.3'}],idle_file:idleVersion==='unknown'?{}:{name:'wake_io.x86',state:idleVersion,sha:proof,build:'2026.12.16.3'}});
    if(a==='standby'){
      standbyOps.push([s,token,q.get('targets'),r.request().method()]);
      firstAwake=false; data.power_result='sda 已确认休眠';
    }
    const base=Date.UTC(2026,11,16,6,0,0),sample_ms=base+10000*tick;
    if (!b) data.power=[{name:'sda',key:'a'.repeat(64),state:firstAwake?'awake':'sleep',can_sleep:firstAwake,sample_ms},
      {name:'sdb',key:'b'.repeat(64),state:'sleep',can_sleep:false,sample_ms,sleep_ms:base-4496000,sleep_at:'2026-12-16 12:45:04'},
      {name:'sdc',key:'c'.repeat(64),state:tick?'sleep':'awake',can_sleep:!tick,sample_ms}];
    if(!b && customPower){
      data.power=customPower;
      if(a==='standby')data.power_result='sda 已发送休眠指令，未能确认休眠';
    }
    if(noDrives)data.power=[];
    if(tick && !b){data.elapsed+=tick*60;data.total+=tick*1024;}
    if(a==='report'){
     pageRequests.push([q.get('mode'),q.get('cursor'),q.get('identity')]);
     const older=q.get('cursor')==='50';const rows=older?[{kind:'sleep',time:'2026-12-15 17:00:01.000',disk:'sdb',text:'进入待机'}]:[
      {kind:'wake',time:'2026-12-16 08:10:10.555',disk:'sdb',text:'文件管理（filemgr_serv.service） · 读取数据卷缩略图',user:b?'UID 1115（李明，当前映射）':'UID 1033（张三）',detail:[{unit:'filemgr_serv.service',first:'08:10:01',read:524288,write:0,processes:['filemgr_serv (PID 3798)']}]},
      {kind:'wake',time:'2026-12-16 08:10:09.246',disk:'sda',text:'文件管理（filemgr_serv.service） · 读取数据卷缩略图',user:b?'':'UID 1033（张三）'},
      {kind:'sleep',time:'2026-12-16 07:44:01.000',disk:'sda',text:'进入待机'},
      {kind:'sleep',time:'2026-12-16 07:44:00.000',disk:'sdb',text:'进入待机'},
      {kind:'wake',time:'2026-12-16 07:31:45.512',disk:'sdb',text:'音乐（music_serv.service） · 后台任务，扫描或索引'},
      {kind:'run',time:'2026-12-16 06:00:00.000',disk:'',text:'监控已启动'}];
     if(!b&&!older)rows.push({kind:'app',time:'2026-12-16 07:31:13.256',text:'已停用 · 网盘工具 · 操作日志'},
        {kind:'service',time:'2026-12-16 07:31:13.238',text:'systemctl stop cloud_serv.service · 命令记录，结果以系统状态为准'},
        {kind:'service',time:'2026-12-16 07:30:13.238',text:'systemctl start iscsi_serv.service · 命令记录，结果以系统状态为准'},
        {kind:'app',time:'2026-12-16 07:29:13.256',text:'已启用 · Photos · 操作日志'});
     if(q.get('source')==='plain')rows.push({kind:'clue',text:'<img src=x onerror=alert(1)>',user:'',disk:'',time:'2026-12-16 06:00:00.001'});
     const last=q.get('cursor')==='10';
     const plain=q.get('source')==='plain';
     if(q.get('review')==='1'){
      assert(!plain&&!b&&q.get('mode')==='page'&&q.get('identity')==='ab-12');
      rows.unshift(...['sdc','sdb','sda'].map((disk,i)=>({kind:'wake',disk,burst:'test-run@09:39:39.117',event:`test-run-001${3-i}`,time:'2026-12-16 09:40:02.061',first:'09:39:39.117',reviewed:true,
        text:'存储层线索 · Btrfs 事务线程同期写入，btrfs-transaction（PID 1169733）。上游发起方未确定',nearby:['09:39:07.557 · 首笔前 31.6 秒 · [应用中心] 已停用 · 网盘工具 · 操作日志','09:39:07.539 · 首笔前 31.6 秒 · [服务启停] systemctl stop cloud_serv.service · 命令记录，结果以系统状态为准'],storage:['首轮实盘读 0 B，写 4096 B，刷新或丢弃 1 次','首轮 btrfs-transaction（PID 1169733） 写 245760 B（进程全设备计数）']})));
      rows.unshift(...['sdc','sdb','sda'].map((disk,i)=>({kind:'wake',disk,burst:'test-run@09:05:33.396',event:`test-run-000${3-i}`,time:`2026-12-16 09:06:02.06${7-3*i}`,first:'09:05:33.396',reviewed:true,
        text:'控制面板 · 禁用用户',user:'操作人 UID 1100（管理员甲）',target:'目标 UID 1101（测试用户乙）',control:'ctl_serv.service (PID 2481)',timeline:['请求 09:05:31.949','ModifyUser 广播 09:05:32.508','操作成功 09:05:44.127'],
        detail:[{role:'首轮',exact:true,first:'09:05:33.396',unit:'vault_serv.service',read:1044480,write:0,processes:['vault_serv (PID 1172098)']},{role:'首轮',exact:true,first:'09:05:33.396',unit:'xunlei_serv.service',read:249856,write:0,processes:['xunlei_serv (PID 1172742)']},{role:'后续',exact:true,first:'09:05:45.396',unit:'photo_serv.service',read:176128,write:0,processes:['photo_serv (PID 1171929)']}]})));
     }
     if(last)rows.length=0;
     if(!plain)while(rows.length<(last?30:100))rows.push({kind:'sleep',time:'2026-12-15 17:00:01.000',disk:'sdb',text:'进入待机'});
     return r.fulfill({json:{ok:true,data:{rows,offsets:plain?[90]:[90,50,10],total:plain?rows.length:230,more:0,identity:'ab-12',skipped:0}}});
    }
    await r.fulfill({json:{ok:true,data}});
  });
  await p.evaluate(()=>document.documentElement.dataset.theme='light');await select('a');await click('[data-module="wake"]');await wait('待注入');await click('#wake-install');await wait('已停止');await click('#wake-start');await wait('监测中');
  const refresh=p.locator('.tool-heading > #wake-info');
  assert.equal(await refresh.innerText(),'刷新');assert.equal(await refresh.locator('svg').count(),1);
  assert.equal(await p.locator('#tool-body #wake-info, .wake-panel [data-wake=info]').count(),0);
  assert.equal(await refresh.getAttribute('aria-label'),'刷新状态');
  await p.locator('#tool-back').focus();await p.keyboard.press('Tab');assert(await refresh.evaluate(b=>b===document.activeElement));
  const hits=actionLog.length;await p.keyboard.press('Enter');await p.locator('#wake-info:enabled').waitFor();
  assert.deepEqual(actionLog.slice(hits),[['fixture-a','A1','info','GET',null]]);
  await p.locator('#sftp-pane').screenshot({path:path.join(output,'panel.png')});
  assert.equal(await p.locator('[data-drive]').count(),3);
  assert.equal(await p.locator('[data-drive=sdb] .wake-power').innerText(),'休眠');
  const times=()=>p.locator('.wake-drive .wake-duration').allTextContents();
  const dots=()=>p.locator('.wake-power').evaluateAll(es=>es.map(el=>getComputedStyle(el,'::before').backgroundColor));
  assert.deepEqual(await dots(),['rgb(195, 92, 11)','rgb(19, 136, 74)','rgb(195, 92, 11)']);
  assert.deepEqual(await times(),['—','01:14:56','—']);
  assert.match(await p.locator('[data-drive=sdb] .wake-duration').getAttribute('title'),/2026-12-16 12:45:04/);
  assert(await p.locator('#wake-sleep-sdb').isDisabled());
  assert.doesNotMatch(await p.locator('#tool-body').innerText(),/磁盘文件|已安装版本|客户端管理版|内置版本|已注入/);
  await click('#wake-sleep-all');assert.equal(await p.locator('.wake-targets').innerText(),'sda、sdc');
  assert(await refresh.isDisabled());
  await click('#wake-cancel');await p.locator('#wake-sleep-sda:enabled').waitFor();assert.equal(standbyOps.length,0);
  assert(await refresh.isEnabled());await p.evaluate(()=>window.initialRefresh=document.querySelector('#wake-info'));
  await p.evaluate(()=>{window.oldStop=document.querySelector('#wake-stop');oldStop.focus();window.oldTop=document.querySelector('#tool-body').scrollTop;});
  tick=1;await p.evaluate(()=>window.fireWake());
  assert(await refresh.evaluate(b=>b===window.initialRefresh && !b.disabled));
  assert(await p.evaluate(()=>oldStop===document.querySelector('#wake-stop') && document.activeElement===oldStop && !oldStop.disabled && oldTop===document.querySelector('#tool-body').scrollTop));
  assert.equal(await p.locator('[data-drive=sdc] .wake-power').innerText(),'休眠');
  assert.deepEqual(await times(),['—','01:15:06','≈00:00:00']);
  assert.deepEqual(await dots(),['rgb(195, 92, 11)','rgb(19, 136, 74)','rgb(19, 136, 74)']);
  assert.equal(await p.locator('[data-meter=size]').innerText(),'25.4 KiB / 1 GiB');
  await click('#wake-sleep-sda');await select('b');assert.equal(await p.locator('#wake-confirm').count(),0);await select('a');await p.locator('#wake-sleep-sda:enabled').waitFor();
  await click('#wake-sleep-sda');await reconnect('A1');await p.locator('#wake-sleep-sda:enabled').waitFor();assert.equal(await p.locator('#wake-confirm').count(),0);
  const probe=hold('info');const pass=p.evaluate(()=>window.fireWake());await probe.seen;
  assert(await p.locator('#wake-stop').isEnabled());await click('#wake-sleep-sda');
  assert.equal(await p.locator('.wake-targets').innerText(),'sda');probe.release();await pass;
  await click('#wake-confirm');await wait('sda 已确认休眠');
  assert.deepEqual(standbyOps,[['fixture-a','A1','sda:'+proof,'POST']]);assert(await p.locator('#wake-sleep-sda').isDisabled());
  assert.doesNotMatch(await p.locator('#tool-body').innerText(),/stale-notice/);

  // The timer is sampled with power. Check a newly slept disk, stale log after
  // wake, clock changes, replacement under the same name and late log arrival.
  const now=Date.UTC(2026,11,16,6,0,10);
  const asleep=(c,ms,extra={})=>({name:'sd'+c,key:c.repeat(64),state:'sleep',can_sleep:false,sample_ms:now+ms,...extra});
  const pollWith=async disks=>{customPower=disks;await p.evaluate(()=>window.fireWake());};
  await pollWith([asleep('a',10000),asleep('b',10000,{sleep_ms:now-4506000,sleep_at:'2026-12-16 12:45:04'}),asleep('c',10000)]);
  assert.deepEqual(await times(),['≈00:00:10','01:15:16','≈00:00:10']);
  assert.match(await p.locator('[data-drive=sda] .wake-duration').getAttribute('title'),/估算/);
  await pollWith([asleep('a',20000,{state:'awake'}),asleep('b',20000,{state:'unknown'}),asleep('c',20000,{key:'e'.repeat(64)})]);
  assert.deepEqual(await times(),['—','—','≈00:00:00']);
  assert.equal(await p.locator('[data-drive=sda] .wake-duration').getAttribute('title'),'');
  await pollWith([asleep('a',30000,{sleep_ms:now}),asleep('b',30000,{sleep_ms:now+40000}),asleep('c',30000,{key:'e'.repeat(64),last_wake_ms:now+25000})]);
  assert.deepEqual(await times(),['≈00:00:00','≈00:00:00','≈00:00:00']);
  await pollWith([asleep('a',40000,{sleep_ms:now+21000,sleep_at:'2026-12-16 14:00:31'}),asleep('b',40000),asleep('c',-1000)]);
  assert.deepEqual(await times(),['00:00:19','≈00:00:10','≈00:00:00']);
  const standbySample=[asleep('a',50000,{sleep_ms:now+21000,sleep_at:'2026-12-16 14:00:31'}),
    asleep('b',50000,{sleep_ms:now-4506000,sleep_at:'2026-12-16 12:45:04'}),
    asleep('c',50000,{sleep_ms:now-97523000,sleep_at:'2026-12-15 10:54:47'})];
  await pollWith(standbySample);
  assert.deepEqual(await times(),['00:00:29','01:15:56','27:06:13']);
  const pane=p.locator('#sftp-pane'),prior=await pane.evaluate(el=>el.style.cssText);
  await p.mouse.move(1,1);
  for (const [width,theme] of [[340,'light'],[264,'dark'],[240,'dark'],[300,'carbonfox']]) {
    await pane.evaluate((el,[w,theme])=>{document.documentElement.dataset.theme=theme;el.style.cssText=`width:${w}px;max-width:${w}px;min-width:0;flex:0 0 ${w}px`;},[width,theme]);
    await p.waitForTimeout(260);
    const layout=await p.locator('.wake-drives').evaluate(box=>{
      const rows=[...box.children],rects=rows.map(row=>[...row.children].slice(0,4).map(el=>el.getBoundingClientRect()));
      return {overflow:box.scrollWidth>box.clientWidth+1 || rows.some(row=>[...row.children].some(el=>el.scrollWidth>el.clientWidth+1)),
        aligned:rects.every(r=>r[2].x===rects[0][2].x&&r[3].x===rects[0][3].x&&r[3].width===rects[0][3].width),
        compact:rects[0][1].width===0};
    });
    assert(layout.aligned&&!layout.overflow,JSON.stringify({width,layout}));
    if(width>=264)assert(!layout.compact);
    await p.locator('.wake-drives').screenshot({path:path.join(output,`durations-${width}.png`)});
    if(width===264)await pane.screenshot({path:path.join(output,'durations-panel.png')});
  }
  await pane.evaluate((el,css)=>el.style.cssText=css,prior);
  await pollWith([asleep('a',60000,{sleep_ms:now+21000,sleep_at:'2026-12-16 14:00:31'}),asleep('b',60000,{state:'awake',can_sleep:true}),asleep('c',60000,{state:'unknown',can_sleep:true})]);
  assert.deepEqual(await dots(),['rgb(81, 229, 137)','rgb(255, 171, 82)','rgb(255, 171, 82)']);
  await p.locator('.wake-drives').screenshot({path:path.join(output,'sleep-dots.png'),animations:'disabled'});
  await pollWith([asleep('a',60000),asleep('b',60000),asleep('c',60000)]);
  const lateClock=hold('info'),inFlight=p.evaluate(()=>window.fireWake());await lateClock.seen;
  await select('b');assert.equal(await p.locator('.wake-duration').count(),0);
  lateClock.release({ok:true,data:{power:standbySample}});await inFlight;
  assert.deepEqual(await times(),[]);
  await select('a');await p.locator('#wake-info:enabled').waitFor();
  await reconnect('A1');await p.locator('#wake-info:enabled').waitFor();
  assert.deepEqual(await times(),Array(3).fill('≈00:00:00'));

  // Reproduce the three explicit unknown states and exercise the incremental poll path.
  const unknownDisks=['a','b','c'].map(c=>({name:'sd'+c,key:c.repeat(64),state:'unknown',can_sleep:true,reason:''}));
  const unknownTarget=x=>`${x.name}:${x.key}:unknown`;
  customPower=unknownDisks;await p.evaluate(()=>window.fireWake());
  await p.evaluate(()=>document.documentElement.dataset.theme='dark');await p.mouse.move(1,1);
  assert.equal(await p.locator('[data-power="unknown"]').count(),3);
  assert.equal(await p.locator('.wake-drive button:enabled').count(),3);
  assert.deepEqual(await p.locator('.wake-drive button').allTextContents(),Array(3).fill('尝试休眠'));
  assert(await p.locator('#wake-sleep-all').isEnabled());
  await p.waitForTimeout(280);await p.locator('#sftp-pane').screenshot({path:path.join(output,'unknown.png')});
  await click('#wake-sleep-sda');assert.equal(await p.locator('.wake-targets').innerText(),'sda');
  assert.match(await p.locator('.wake-uncertain').innerText(),/sda .*未知.*无法确认/);
  assert.equal(standbyOps.length,1);await click('#wake-confirm');await wait('sda 已发送休眠指令，未能确认休眠');
  assert.deepEqual(standbyOps.at(-1),['fixture-a','A1',unknownTarget(unknownDisks[0]),'POST']);
  assert.equal(await p.locator('[data-drive=sda] .wake-power').innerText(),'未知');
  await click('#wake-sleep-all');assert.equal(await p.locator('.wake-targets').innerText(),'sda、sdb、sdc');
  assert.match(await p.locator('.wake-uncertain').innerText(),/sda、sdb、sdc/);
  await p.locator('#sftp-pane').screenshot({path:path.join(output,'unknown-confirm.png')});
  await click('#wake-confirm');await wait('sda 已发送休眠指令，未能确认休眠');
  assert.deepEqual(standbyOps.at(-1),['fixture-a','A1',unknownDisks.map(unknownTarget).join(','),'POST']);
  customPower=[{...unknownDisks[0],state:'awake'},unknownDisks[1],{...unknownDisks[2],reason:'阵列维护中或已降级',can_sleep:false}];
  await p.evaluate(()=>window.fireWake());assert.equal(await p.locator('#wake-sleep-sda').innerText(),'休眠');
  assert(await p.locator('#wake-sleep-sdc').isDisabled());
  await click('#wake-sleep-all');assert.equal(await p.locator('.wake-targets').innerText(),'sda、sdb');
  assert.doesNotMatch(await p.locator('.wake-uncertain').innerText(),/sda|sdc/);
  assert.match(await p.locator('.wake-uncertain').innerText(),/sdb/);
  await click('#wake-confirm');await wait('sda 已发送休眠指令，未能确认休眠');
  assert.deepEqual(standbyOps.at(-1),['fixture-a','A1',`sda:${proof},${unknownTarget(unknownDisks[1])}`,'POST']);
  await click('#wake-sleep-sdb');await select('b');await select('a');await p.locator('#wake-info:enabled').waitFor();
  assert.equal(await p.locator('#wake-confirm').count(),0);assert.equal(standbyOps.length,4);
  await click('#wake-sleep-sdb');await reconnect('A1');await p.locator('#wake-sleep-sdb:enabled').waitFor();
  assert.equal(await p.locator('#wake-confirm').count(),0);assert.equal(standbyOps.length,4);
  customPower=[{...unknownDisks[0],state:'sleep',can_sleep:false},{...unknownDisks[1],key:''},{...unknownDisks[2],reason:'状态查询超时',can_sleep:false}];
  await p.evaluate(()=>window.fireWake());assert(await p.locator('#wake-sleep-all').isDisabled());
  assert.equal(await p.locator('.wake-drive button:enabled').count(),0);
  customPower=null;await p.evaluate(()=>document.documentElement.dataset.theme='light');
  const delays=()=>p.evaluate(()=>window.wakeDelays());
  for(const [empty,ms] of [[false,10000],[true,30000],[false,10000]]){
    noDrives=empty;await click('#wake-info');await p.locator('#wake-view-report:enabled').waitFor();
    assert.deepEqual(await delays(),[ms]);
    await click('#wake-view-report');await p.locator('.wake-user').first().waitFor({state:'attached'});
    assert.deepEqual(await delays(),[]);
    if(empty)await p.keyboard.press('Escape');else await click('#wake-close');
    await p.waitForFunction(()=>window.wakeDelays().length===1);
    assert.deepEqual(await delays(),[ms]);
    tick++;await p.evaluate(()=>window.fireWake());
    assert.equal(await p.locator('[data-meter=size]').innerText(),`${(25000/1024+tick).toFixed(1)} KiB / 1 GiB`);
    assert.equal(await p.locator('[data-meter=elapsed]').innerText(),`12 小时 ${12+tick} 分钟`);
    assert.deepEqual(await delays(),[ms]);
  }
  // Keep a pre-report response in flight until the next status snapshot has rendered.
  const beforeReport=hold('info'), oldProbe=p.evaluate(()=>window.fireWake());
  await beforeReport.seen;await click('#wake-view-report');await p.locator('.wake-user').first().waitFor({state:'attached'});
  assert.deepEqual(await delays(),[]);await click('#wake-close');
  await p.waitForFunction(()=>window.wakeDelays().length===1);
  tick++;
  try {
    await p.evaluate(()=>{window.latestProbe=window.fireWake();});
    await p.waitForFunction(()=>window.wakeDelays().length===1,null,{timeout:5000});
    await p.evaluate(()=>window.latestProbe);
    assert.equal(await p.locator('[data-meter=elapsed]').innerText(),`12 小时 ${12+tick} 分钟`);
  } finally {
    beforeReport.release({ok:true,data:{running:false,owned:false,arch:'x86_64',installed:true,supported:true,state:'current',power:[],total:1,limit:1073741824}});
    await oldProbe;
  }
  assert(await p.locator('#wake-stop').isEnabled());
  assert.equal(await p.locator('.wake-poll-error').count(),0);
  assert.equal(await p.locator('[data-meter=size]').innerText(),`${(25000/1024+tick).toFixed(1)} KiB / 1 GiB`);
  assert.deepEqual(await delays(),[10000]);
  pageRequests.length=0;
  await click('#wake-view-report');await p.locator('.wake-user').first().waitFor({state:'attached'});await p.locator('.wake-evidence summary').first().click();
  assert.match(await p.locator('#wake-report').innerText(),/UID 1033（张三）/);assert.equal(await p.locator('#wake-report').count(),1);
  await p.locator('#wake-report').screenshot({path:path.join(output,'report.png')});
  await p.selectOption('#wake-filter','app');assert.equal(await p.locator('.wake-row').count(),2);assert.match(await p.locator('.wake-list').innerText(),/网盘工具/);
  await p.selectOption('#wake-filter','service');assert.equal(await p.locator('.wake-row').count(),2);assert.match(await p.locator('.wake-list').innerText(),/systemctl start/);
  assert.match(await p.locator('#wake-filter option:checked').innerText(),/服务启停命令/);
  await p.selectOption('#wake-filter','run');assert.equal(await p.locator('.wake-row').count(),1);await p.selectOption('#wake-filter','');
  await p.locator('#wake-search').fill('张三');assert.equal(await p.locator('.wake-row').count(),2);await p.locator('#wake-search').fill('');
  const at=async n=>p.locator('#wake-position').getByText(`第 ${n} / 3 页`,{exact:true}).waitFor();
  assert.match(await p.locator('#wake-count').innerText(),/共 230 条/);await at(1);
  await click('#wake-older');await at(2);assert.equal(await p.locator('.wake-row').count(),100);
  await click('#wake-newer');await at(1);await p.locator('.wake-user').first().waitFor({state:'attached'});
  await click('#wake-last');await at(3);assert.equal(await p.locator('.wake-row').count(),30);
  assert(await p.locator('#wake-older').isDisabled());await click('#wake-first');await at(1);
  await p.locator('#wake-page').fill('3');await click('#wake-jump button');await at(3);
  await p.locator('#wake-page').fill('1');await p.locator('#wake-page').press('Enter');await at(1);
  assert.deepEqual(pageRequests.slice(1),['50','90','10','90','10','90'].map(c=>['page',c,'ab-12']));
  await p.evaluate(()=>document.documentElement.dataset.theme='dark');await p.setViewportSize({width:900,height:600});
  await p.locator('#wake-report').screenshot({path:path.join(output,'dark.png')});
  await p.setViewportSize({width:1350,height:920});await click('#wake-review');await p.getByText('控制面板 · 禁用用户',{exact:true}).waitFor();
  await p.locator('.wake-row').first().locator('.wake-evidence > summary').click();
  assert.match(await p.locator('.wake-row').first().innerText(),/首轮读写量最大.*vault_serv/);assert.equal(await p.locator('.wake-row').count(),96);assert.match(await p.locator('.wake-row').first().innerText(),/管理员甲.*测试用户乙/);
  await p.locator('.wake-row').first().locator('.wake-desc > details:not(.wake-evidence) > summary').click();await p.locator('#wake-report').screenshot({path:path.join(output,'review.png')});
  await p.locator('#wake-search').fill('245760');assert.equal(await p.locator('.wake-row').count(),1);
  await p.locator('.wake-evidence > summary').click();await p.locator('.wake-nearby summary').click();assert.match(await p.locator('.wake-row').innerText(),/31.6 秒.*cloud_serv/);
  assert.match(await p.locator('.wake-nearby').innerText(),/首笔前 60 秒内的启停操作（2）/);
  await p.locator('.wake-row summary').last().click();assert.match(await p.locator('.wake-row').innerText(),/存储层证据/);
  await p.locator('#wake-report').screenshot({path:path.join(output,'storage.png')});
  await p.locator('#wake-search').fill('1172742');assert.equal(await p.locator('.wake-row').count(),1);
  await p.selectOption('#wake-group','disk');assert.equal(await p.locator('.wake-row').count(),3);
  await p.locator('#wake-search').fill('');await p.selectOption('#wake-group','group');
  const delayedPage=hold('report');await click('#wake-review');await delayedPage.seen;
  await p.selectOption('#wake-source','plain');delayedPage.release();await p.getByText('<img src=x onerror=alert(1)>',{exact:true}).waitFor();assert.equal(await p.locator('#wake-report img').count(),0);
  await p.selectOption('#wake-filter','app');assert.equal(await p.locator('.wake-row').count(),2);await p.selectOption('#wake-filter','');
  assert(await p.locator('.wake-pages').isHidden());assert.doesNotMatch(await p.locator('#wake-count').innerText(),/stale-notice/);
  await click('#wake-close');await p.setViewportSize({width:1400,height:816});await click('#wake-stop');await wait('已停止');
  idleVersion='current';await click('#wake-info');await p.locator('#wake-start_manual:enabled').waitFor();assert.equal(await p.locator('#wake-install,#wake-update_manual').count(),0);
  idleVersion='older';await click('#wake-info');await p.locator('#wake-update_manual:enabled').waitFor();assert.equal(await p.locator('#wake-install').count(),0);
  await click('#wake-update_manual');await wait('确认升级工具？');await click('#wake-cancel');await p.locator('#wake-update_manual:enabled').waitFor();
  idleVersion='unknown';await click('#wake-info');await wait('独立文件的权限或校验值异常，已禁止执行该文件。');assert.equal(await p.locator('#wake-install,#wake-update_manual,#wake-start_manual').count(),0);
  idleVersion='';version='older';running=true;await click('#wake-info');await wait('更新');
  assert.equal(await p.locator('#wake-install').count(),0);assert.equal(await p.locator('#wake-upgrade').innerText(),'更新');
  await p.locator('#sftp-pane').screenshot({path:path.join(output,'upgrade.png')});
  await click('#wake-upgrade');await p.locator('#wake-confirm').waitFor();assert.equal(upgrades.length,0);
  await click('#wake-cancel');await p.locator('#wake-upgrade:enabled').waitFor();assert.equal(upgrades.length,0);
  await click('#wake-upgrade');await select('b');assert.equal(await p.locator('#wake-confirm').count(),0);
  await select('a');await p.locator('#wake-upgrade:enabled').waitFor();assert.equal(await p.locator('#wake-confirm').count(),0);
  await click('#wake-upgrade');await reconnect('A1b');await p.locator('#wake-upgrade:enabled').waitFor();assert.equal(await p.locator('#wake-confirm').count(),0);
  await click('#wake-upgrade');await click('#wake-confirm');await wait('升级完成，已按原剩余时长继续监测。');assert.deepEqual(upgrades,[[proof,'x86_64','12-123','A1b']]);
  running=false;version='older';await click('#wake-info');await wait('更新');await click('#wake-upgrade');await click('#wake-confirm');await wait('升级完成，已保留历史日志。');
  assert.deepEqual(upgrades[1],[proof,'x86_64','','A1b']);
  version='newer_hint';await click('#wake-info');await wait('可能是更高版本');assert.equal(await p.locator('#wake-upgrade,#wake-start,#wake-install').count(),0);
  assert(await p.locator('#wake-view-report').isEnabled());
  version='older';await click('#wake-info');await wait('更新');const late=hold('upgrade');await click('#wake-upgrade');await click('#wake-confirm');await late.seen;
  version='current';await reconnect('A1c');await wait('已停止');late.release();await p.waitForTimeout(130);assert.doesNotMatch(await p.locator('#tool-body').innerText(),/stale-notice/);
  manual=true;running=true;await click('#wake-info');await wait('独立版监测中');await wait('运行版本');
  assert(await p.locator('#wake-stop_manual').isEnabled());assert(await p.locator('#wake-migrate').isEnabled());
  await click('#wake-stop_manual');await click('#wake-cancel');await wait('独立版监测中');assert.equal(manualOps.length,0);
  replaced=true;await click('#wake-info');await wait('独立文件已替换，原进程仍在运行。');
  assert.match(await p.locator('.wake-versions').innerText(),/运行版本\s+2026.12.15.1/);
  assert.doesNotMatch(await p.locator('#tool-body').innerText(),/未注入/);
  await p.locator('#sftp-pane').screenshot({path:path.join(output,'replaced.png')});
  await click('#wake-migrate');await select('b');await select('a');await p.locator('#wake-migrate:enabled').waitFor();assert.equal(await p.locator('#wake-confirm').count(),0);
  await click('#wake-stop_manual');await reconnect('A1d');await p.locator('#wake-stop_manual:enabled').waitFor();assert.equal(await p.locator('#wake-confirm').count(),0);
  await click('#wake-stop_manual');await click('#wake-confirm');await wait('独立版已停止，原程序和历史日志已保留。');
  manual=true;running=true;await click('#wake-info');await wait('独立版监测中');await click('#wake-migrate');await click('#wake-confirm');await wait('已切换到客户端管理，继续按剩余时长监测。');
  assert.deepEqual(manualOps,[['stop_manual',proof,'b'.repeat(64),null,'12-123','A1d'],['migrate',proof,'b'.repeat(64),'1','12-123','A1d']]);
  const g=hold('info');await click('#wake-info');await g.seen;assert(await refresh.isDisabled());
  await select('b');assert.equal(await p.locator('#tool-title').innerText(),'工具列表');
  assert.equal(await p.locator('#wake-info,.wake-heading').count(),0);assert.deepEqual(await delays(),[]);
  await click('[data-module="wake"]');await wait('aarch64');g.release();await p.waitForTimeout(120);
  assert.doesNotMatch(await p.locator('#tool-body').innerText(),/stale-notice|x86_64/);
  await click('#wake-info');await p.locator('#wake-info:enabled').waitFor();
  assert.deepEqual(actionLog.at(-1),['fixture-b','B1','info','GET',null]);
  await click('#wake-view-report');await p.locator('.wake-user').first().waitFor({state:'attached'});await p.locator('.wake-evidence > summary').first().click();assert.match(await p.locator('#wake-report').innerText(),/李明/);assert.doesNotMatch(await p.locator('#wake-report').innerText(),/张三/);await click('#wake-close');
  await select('a');await wait('x86_64');await click('#wake-view-report');await p.locator('#wake-review:enabled').waitFor();
  const reviewing=hold('report');await click('#wake-review');await reviewing.seen;await click('#wake-close');await select('b');await wait('aarch64');reviewing.release();await p.waitForTimeout(120);
  assert.equal(await p.locator('#wake-report').count(),0);assert.doesNotMatch(await p.locator('#tool-body').innerText(),/stale-notice|管理员甲/);
  await select('a');await wait('x86_64');const reportGate=hold('report');await click('#wake-view-report');await reportGate.seen;await reconnect('A2');await wait('x86_64');reportGate.release();await p.waitForTimeout(140);assert.equal(await p.locator('#wake-report').count(),0);
  const old=hold('info');await click('#wake-info');await old.seen;await reconnect('A3');await wait('x86_64');old.release();await p.waitForTimeout(140);assert.doesNotMatch(await p.locator('#tool-body').innerText(),/stale-notice/);
  // Reopening the tool with a slow manual read must not revive the old button or its response.
  const leaving=hold('info');await click('#wake-info');await leaving.seen;
  await click('#tool-back');assert.equal(await p.locator('#wake-info,.wake-heading').count(),0);
  await click('[data-module="wake"]');await p.locator('#wake-info:enabled').waitFor();
  await wait('x86_64');leaving.release();await p.waitForTimeout(100);
  assert.doesNotMatch(await p.locator('#tool-body').innerText(),/stale-notice/);
  assert(await refresh.isEnabled());assert.deepEqual(await delays(),[10000]);
  const gone=hold('info');await click('#wake-info');await gone.seen;await select('b');await wait('aarch64');await p.evaluate(()=>Tool.drop('fixture-a'));gone.release();await p.waitForTimeout(140);await select('a');assert.equal(await p.locator('#tool-title').innerText(),'工具列表');
  assert.equal(await p.locator('#wake-info,.wake-heading').count(),0);assert.deepEqual(await delays(),[]);
  assert.deepEqual(actionLog.filter(r=>r[3]==='POST'&&!['standby','upgrade','migrate','stop_manual'].includes(r[2])),['install','start','stop'].map(a=>['fixture-a','A1',a,'POST',a==='stop'?'12-123':'']));assert(actionLog.every(([s,t])=>t&&(s==='fixture-b'?t==='B1':t.startsWith('A'))));
  assert.equal(actionLog.filter(r=>r[2]==='upgrade').length,3);
  assert.deepEqual(f.evidence.pageErrors,[]);console.log('PASS: unknown-disk single/bulk confirmation, guarded mixed targets, header refresh placement, keyboard, confirmation lock, stale manual refresh, 10s/30s polling resumes after report close and Escape, standalone stop, manual replacement, migration, 230-row page jumps, stale pages, stopped and live upgrade, cancel, session isolation, newer builds, actions, history, paging, username, escaping, themes, switching, late replies, reconnect and removal');
 }catch(e){if(f)console.error(await f.page.locator('#tool-body').innerText(),f.evidence.pageErrors);throw e;}finally{if(f)await f.close();await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
