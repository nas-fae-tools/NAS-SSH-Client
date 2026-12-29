'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace(
 'main().catch(error => { console.error(error); process.exitCode = 1; });',
 'module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={passed:false,checks:[]};
const check=async(name,fn)=>{await fn();report.checks.push(name);console.log('PASS '+name);};
const ID='a'.repeat(32);
const job=(id=ID)=>({id,name:'测试后台任务',command:'printf "fixture-only\\n"; sleep 30',cwd:'/root',log_path:'/tmp/nas-ssh-task-'+id+'.log',created:1796176800,state:'running',pid:9876,can_stop:true,can_clear:false,exit_code:null});
(async()=>{
 fs.mkdirSync(output,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);let f;
 try{
  f=await fixture();const p=f.page,calls=[],jobs=new Map(),created=[];let held=[],holdList=false,startError=false,holdStart=false,holdClear=false;
  const aliases=new Map(),tokens={'fixture-a':'fixture-token','fixture-b':'fixture-token'};
  const key=(sid,root)=>sid+':'+root;
  jobs.set(key('fixture-a',true),[job()]);jobs.set(key('fixture-b',true),[job('b'.repeat(32))]);
  await p.evaluate(()=>{window.taskCopied=[];window.Status.copyText=async text=>{window.taskCopied.push(text);return true;};});
  for(const s of f.sessions)s.toolToken='fixture-token';
  await p.evaluate(()=>{window.__toolSessionInfo('fixture-a').toolToken='fixture-token';window.__toolSessionInfo('fixture-b').toolToken='fixture-token';});
  await f.context.route('**/api/background-tasks**',async route=>{
   const req=route.request(),url=new URL(req.url());
   const body=req.method()==='GET'?Object.fromEntries(url.searchParams):req.postDataJSON();
   const root=true;
   const storageKey=key(aliases.get(body.sid)||body.sid,root),list=jobs.get(storageKey)||[];
   const call={method:req.method(),path:url.pathname,body,headers:req.headers()};calls.push(call);
   assert.equal(req.headers()['x-ssh-tasks'],'1');
   assert.equal(req.headers()['x-tool-token'],tokens[body.sid]);
   const fulfill=data=>route.fulfill({json:{ok:true,data}});
   if(url.pathname.endsWith('/log'))throw new Error('The compact panel must not read log contents');
   if(url.pathname.endsWith('/clear')){
    if(holdClear)await new Promise(resolve=>held.push(resolve));
    const selected=list.filter(task=>task.can_clear&&(body.completed||task.id===body.id));
    jobs.set(storageKey,list.filter(task=>!selected.includes(task)));
    return fulfill({removed:selected.length,logs_removed:selected.filter(task=>task.log_path==='/tmp/nas-ssh-task-'+task.id+'.log').length,logs_kept:selected.filter(task=>task.log_path!=='/tmp/nas-ssh-task-'+task.id+'.log').length,skipped:0});
   }
   if(url.pathname.endsWith('/stop')){
    const task=list.find(j=>j.id===body.id);assert(task);task.state=body.force?'stopped':'stopping';task.can_stop=!body.force;task.can_clear=body.force;
    return fulfill(task);
   }
   if(req.method()==='POST'){
    const raw='rm -rf /volume1/Online Document/李钊&苏格子';
    if(body.command===raw){const normalized="rm -rf '/volume1/Online Document/李钊&苏格子'";return route.fulfill({status:409,json:{ok:false,code:'confirmation_required',message:'已核实完整路径并补充引号，请核对实际命令',normalized_command:normalized,confirmation:JSON.stringify([body.sid,body.id,body.name,body.cwd,normalized,body.log_path])}});}
    const proof=JSON.stringify([body.sid,body.id,body.name,body.cwd,body.command,body.log_path]);
    if(/\brm\b|\brmdir\b|-delete\b/.test(body.command)&&body.confirmation!==proof)
     return route.fulfill({status:409,json:{ok:false,code:'confirmation_required',message:'检测到删除文件或目录，将以 root 执行，请核对命令后再次确认',confirmation:proof}});
    if(holdStart)await new Promise(resolve=>held.push(resolve));
    if(startError)return route.fulfill({status:504,json:{ok:false,message:'操作超时，任务可能已启动。请先刷新列表核对'}});
    let task=list.find(j=>j.id===body.id);
    if(!task){task={...job(body.id),command:body.command,name:body.name||'untitled',cwd:body.cwd||'/root',log_path:body.log_path};list.unshift(task);created.push(task);jobs.set(storageKey,list);}
    return fulfill(task);
   }
   if(holdList)await new Promise(resolve=>held.push(resolve));
   try{return await fulfill({jobs:structuredClone(list),processes:[{pid:3456,pgid:3456,state:'S',command:'existing nohup fixture-task'}],directory:'/home/fixture/.local/state/ugreen-nas-ssh/jobs',user:root?'root':'fixture',jobs_truncated:false,processes_truncated:false});}catch(_){}
  });
  const starts=()=>calls.filter(c=>c.method==='POST'&&c.path==='/api/background-tasks');
  const stops=()=>calls.filter(c=>c.path.endsWith('/stop'));
  const clears=()=>calls.filter(c=>c.path.endsWith('/clear'));
  const waitList=async()=>p.locator('#bt-rows tr[data-job]').first().waitFor();
  const release=()=>{held.splice(0).forEach(fn=>fn());holdList=false;holdStart=false;holdClear=false;};
  const close=async()=>{if(await p.locator('#background-tasks-modal.show').count())await p.click('#bt-close');};
  const open=async()=>{await close();await p.click('#btn-background-tasks');await waitList();assert(await p.isHidden('#bt-command'));await p.click('#bt-editor summary');};
  await check('toolbar entry follows disk health and opening without a session does not request tasks',async()=>{
   const smart=await p.locator('#btn-smart').boundingBox(),button=await p.locator('#btn-background-tasks').boundingBox();
   assert(button.x>smart.x);await p.click('#btn-background-tasks');assert.equal(calls.length,0);assert.equal(await p.locator('#background-tasks-modal.show').count(),0);
  });
  await p.locator('.session-item[data-sid="fixture-a"]').click();
  await check('opening only lists root jobs without log contents or an optional root toggle',async()=>{
   await open();
   assert.equal(starts().length,0);assert.equal(await p.evaluate(()=>window.taskInjection),undefined);
   assert((await p.locator('#bt-device').textContent()).includes('工作 NAS'));
   assert.equal(await p.locator('#bt-root, #bt-log, #bt-log-area, #bt-cwd').count(),0);
   assert((await p.locator('.bt-help').textContent()).includes('/root'));
   assert((await p.locator('.bt-root-badge').textContent()).includes('root'));
   assert.equal(calls.some(c=>c.path.endsWith('/log')),false);
  });
  await check('multiline command and name submit once without a working directory option',async()=>{
   await p.fill('#bt-name','合成测试命令');
   const command='printf "%s\\n" \'a; $(fixture)\'\necho done';
   await p.fill('#bt-command',command);holdStart=true;await p.click('#bt-start');
   await p.waitForFunction(()=>document.querySelector('#bt-start').disabled);
   const before=starts().length;await p.evaluate(()=>document.querySelector('#bt-start').click());assert.equal(starts().length,before);
   release();await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   assert.equal(starts().at(-1).body.command,command);assert.equal(starts().at(-1).body.cwd,undefined);
   assert.equal(starts().at(-1).body.sid,'fixture-a');assert.equal(starts().at(-1).body.as_root,undefined);
   assert.match(starts().at(-1).body.id,/^[0-9a-f]{32}$/);
   assert.equal(starts().at(-1).body.log_path,'/tmp/nas-ssh-task-'+starts().at(-1).body.id+'.log');
  });
  await check('custom log path is submitted literally and copy uses the exact returned path',async()=>{
   const log='/tmp/日志 with $(literal).log';await p.fill('#bt-log-path',log);await p.fill('#bt-command','echo custom log fixture');
   await p.click('#bt-start');await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   const last=starts().at(-1);assert.equal(last.body.log_path,log);
   await p.locator('[data-copy-log="'+last.body.id+'"]').click();
   assert.equal(await p.evaluate(()=>window.taskCopied.at(-1)),log);
   await p.fill('#bt-command','echo invalid log fixture');await p.fill('#bt-log-path','relative.log');const before=starts().length;await p.click('#bt-start');assert.equal(starts().length,before);
   await p.fill('#bt-log-path','');
  });
  await check('confirmed submission clears all editor fields and reopening cannot rerun it',async()=>{
   await p.fill('#bt-name','只执行一次');await p.fill('#bt-command','echo consumed fixture');await p.fill('#bt-log-path','/tmp/consumed-fixture.log');
   await p.click('#bt-start');await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   const sent=starts().at(-1),before=starts().length;
   for(const field of ['name','command','log-path'])assert.equal(await p.locator('#bt-'+field).inputValue(),'');
   await close();await open();await p.locator('[data-job="'+sent.body.id+'"]').waitFor();
   for(const field of ['name','command','log-path'])assert.equal(await p.locator('#bt-'+field).inputValue(),'');
   await p.click('#bt-start');assert.equal(starts().length,before);
  });
  await check('success arriving while the panel is closed consumes the submitted draft',async()=>{
   await p.fill('#bt-command','echo delayed closed fixture');holdStart=true;await p.click('#bt-start');
   await p.waitForFunction(()=>document.querySelector('#bt-start').disabled);const sent=starts().at(-1);
   await close();const reply=p.waitForResponse(r=>r.url().endsWith('/api/background-tasks')&&r.request().method()==='POST');release();await reply;
   await p.waitForFunction(()=>document.querySelector('#bt-command').value==='');
   await open();assert.equal(await p.locator('#bt-command').inputValue(),'');await p.locator('[data-job="'+sent.body.id+'"]').waitFor();
  });
  await check('a late submission reply preserves a newer draft on the same device',async()=>{
   await p.fill('#bt-command','echo old delayed fixture');holdStart=true;await p.click('#bt-start');
   await p.waitForFunction(()=>document.querySelector('#bt-start').disabled);await close();await open();
   await p.fill('#bt-command','echo new draft fixture');
   const reply=p.waitForResponse(r=>r.url().endsWith('/api/background-tasks')&&r.request().method()==='POST');release();await reply;
   await p.waitForTimeout(100);assert.equal(await p.locator('#bt-command').inputValue(),'echo new draft fixture');
   await close();await open();assert.equal(await p.locator('#bt-command').inputValue(),'echo new draft fixture');
  });
  await check('empty command is rejected locally and Enter in the command box does not start work',async()=>{
   const before=starts().length;await p.fill('#bt-command','');await p.click('#bt-start');
   assert.equal(starts().length,before);await p.fill('#bt-command','echo fixture');await p.press('#bt-command','Enter');assert.equal(starts().length,before);
  });
  await check('stop requires an explicit confirmation and force stop is separate',async()=>{
   await p.uncheck('#bt-auto');
   const row=p.locator('#bt-rows tr[data-job="'+ID+'"]');await row.locator('[data-task-stop]').click();
   assert.equal(stops().length,0);await p.waitForTimeout(3200);
   await p.locator('#bt-stop-confirm button').filter({hasText:'确认停止',exact:true}).click();
   await row.locator('[data-task-stop]').filter({hasText:'强制停止'}).waitFor();assert.equal(stops().at(-1).body.force,false);
   await row.locator('[data-task-stop]').click();await p.locator('#bt-stop-confirm button').filter({hasText:'确认强制停止',exact:true}).click();
   await p.waitForFunction(id=>!document.querySelector('[data-job="'+id+'"] [data-task-stop]'),ID);
   assert.equal(stops().at(-1).body.force,true);assert.equal(stops().at(-1).body.pid,undefined);
  });
  await check('existing background processes are read only and contain no stop actions',async()=>{
   await p.click('#bt-processes-tab');await p.locator('#bt-rows').filter({hasText:'existing nohup fixture-task'}).waitFor();
   assert.equal(await p.locator('#bt-rows button').count(),0);
   await p.click('#bt-jobs-tab');
  });
  await check('deletion cancellation and editing invalidate the pending confirmation',async()=>{
   const count=created.length;await p.fill('#bt-command','rm -rf /tmp/synthetic-never-executed');await p.click('#bt-start');
   await p.locator('#bt-start-confirm').waitFor({state:'visible'});assert.equal(created.length,count);
   await p.locator('#bt-start-confirm button').filter({hasText:'取消',exact:true}).click();assert.equal(created.length,count);
   await p.click('#bt-start');await p.locator('#bt-start-confirm').waitFor({state:'visible'});
   await p.fill('#bt-log-path','/tmp/changed-after-confirm.log');assert.equal(await p.locator('#bt-start-confirm').isVisible(),false);
   await p.click('#bt-start');await p.locator('#bt-start-confirm').waitFor({state:'visible'});assert.equal(created.length,count);
   await p.fill('#bt-command','echo no deletion');assert.equal(await p.locator('#bt-start-confirm').isVisible(),false);
   assert.equal(created.length,count);await p.fill('#bt-log-path','');
  });
  await check('confirmed deletion starts once with the reviewed command and log path',async()=>{
   const count=created.length;const command='rm -rf /tmp/synthetic-never-executed';
   await p.fill('#bt-command',command);await p.click('#bt-start');await p.locator('#bt-start-confirm').waitFor({state:'visible'});
   assert.equal(await p.locator('#bt-start-confirm pre').textContent(),command);assert.equal(created.length,count);
   await p.screenshot({path:path.join(output,'background-tasks-delete-confirm.png')});
   holdStart=true;await p.click('#bt-confirm-start');await p.waitForFunction(()=>document.querySelector('#bt-start').disabled);
   await p.evaluate(()=>document.querySelector('#bt-confirm-start').click());release();await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   assert.equal(created.length,count+1);assert(starts().at(-1).body.confirmation);assert.equal(starts().at(-1).body.command,command);
  });
  await check('closing or changing sessions discards deletion confirmation',async()=>{
   const count=created.length;await p.fill('#bt-command','rm -rf /tmp/synthetic-cancelled');await p.click('#bt-start');
   await p.locator('#bt-start-confirm').waitFor({state:'visible'});await close();await open();
   assert.equal(await p.locator('#bt-start-confirm').isVisible(),false);
   await p.click('#bt-start');await p.locator('#bt-start-confirm').waitFor({state:'visible'});
   await close();await p.locator('.session-item[data-sid="fixture-b"]').click();await open();
   assert.equal(await p.locator('#bt-start-confirm').isVisible(),false);assert.equal(created.length,count);
   await close();await p.locator('.session-item[data-sid="fixture-a"]').click();await open();
  });
  await check('a timed out launch preserves its idempotency key for an unchanged retry',async()=>{
   startError=true;await p.fill('#bt-command','echo retry fixture');await p.click('#bt-start');
   await p.locator('.toast[data-title="后台任务提交失败"]').waitFor();await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   const identifier=starts().at(-1).body.id;startError=false;await p.click('#bt-start');await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   assert.equal(starts().at(-1).body.id,identifier);
  });
  await check('readback consumes a timed-out submission only when the remote job is confirmed',async()=>{
   startError=true;await p.fill('#bt-command','echo uncertain fixture');await p.click('#bt-start');
   await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);const sent=starts().at(-1),before=starts().length;
   assert.equal(await p.locator('#bt-command').inputValue(),sent.body.command);
   await close();await open();assert.equal(await p.locator('#bt-command').inputValue(),sent.body.command);
   jobs.get(key('fixture-a',true)).unshift({...job(sent.body.id),command:sent.body.command});startError=false;
   await p.click('#bt-refresh');await p.waitForFunction(()=>document.querySelector('#bt-command').value==='');
   await close();await open();assert.equal(await p.locator('#bt-command').inputValue(),'');assert.equal(starts().length,before);
  });
  await check('reconnection readback clears the unchanged submitted draft even after its retry ID resets',async()=>{
   startError=true;await p.fill('#bt-command','echo reconnect uncertain fixture');await p.click('#bt-start');
   await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);const sent=starts().at(-1),before=starts().length;
   await close();jobs.get(key('fixture-a',true)).unshift({...job(sent.body.id),command:sent.body.command});startError=false;
   tokens['fixture-a']='fixture-draft-reconnected';
   await p.evaluate(()=>window.__toolSessionInfo('fixture-a').toolToken='fixture-draft-reconnected');
   await open();await p.waitForFunction(()=>document.querySelector('#bt-command').value==='');
   await close();await open();assert.equal(await p.locator('#bt-command').inputValue(),'');assert.equal(starts().length,before);
  });
  await check('switching sessions discards old replies and keeps command drafts separate',async()=>{
   await p.fill('#bt-command','device a draft');holdList=true;await p.click('#bt-refresh');await close();
   await p.locator('.session-item[data-sid="fixture-b"]').click();await p.click('#btn-background-tasks');
   release();await p.waitForFunction(()=>document.querySelector('#bt-device').textContent.includes('备份 NAS'));await waitList();
   assert.equal(await p.locator('#bt-command').inputValue(),'');assert.equal(await p.locator('[data-job="'+ID+'"]').count(),0);
   await p.click('#bt-editor summary');await p.fill('#bt-command','device b draft');await close();await p.locator('.session-item[data-sid="fixture-a"]').click();await open();
   assert.equal(await p.locator('#bt-command').inputValue(),'device a draft');
  });
  await check('switching devices clears rows and invalidates stop confirmation even with identical job IDs',async()=>{
   const collision='d'.repeat(32),originalB=jobs.get(key('fixture-b',true));
   const a={...job(collision),name:'仅设备 A 的任务'},b={...job(collision),name:'仅设备 B 的任务'};
   jobs.get(key('fixture-a',true)).unshift(a);jobs.set(key('fixture-b',true),[b]);
   await p.click('#bt-refresh');await p.locator('[data-task-stop="'+collision+'"]').waitFor();
   await p.locator('[data-task-stop="'+collision+'"]').click();
   const stale=await p.locator('#bt-stop-confirm button').filter({hasText:'确认停止',exact:true}).elementHandle(),before=stops().length;
   holdList=true;await p.locator('.session-item[data-sid="fixture-b"]').evaluate(el=>el.click());
   assert.equal(await p.locator('#bt-rows [data-job]').count(),0);
   await stale.evaluate(el=>el.click());assert.equal(stops().length,before);
   release();await p.locator('#bt-rows').filter({hasText:'仅设备 B 的任务'}).waitFor();
   assert.equal(await p.locator('#bt-rows').filter({hasText:'仅设备 A 的任务'}).count(),0);
   await p.locator('[data-task-stop="'+collision+'"]').click();
   await p.locator('#bt-stop-confirm button').filter({hasText:'确认停止',exact:true}).click();
   await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   assert.equal(stops().at(-1).body.sid,'fixture-b');assert.equal(a.state,'running');assert.equal(b.state,'stopping');
   jobs.set(key('fixture-b',true),originalB);await p.locator('.session-item[data-sid="fixture-a"]').evaluate(el=>el.click());await waitList();
  });
  await check('sessions for the same device query the shared remote jobs through their own connection',async()=>{
   const hosts=await p.evaluate(()=>[window.__toolSessionInfo('fixture-a').host,window.__toolSessionInfo('fixture-b').host]);
   aliases.set('fixture-b','fixture-a');await p.evaluate(host=>window.__toolSessionInfo('fixture-b').host=host,hosts[0]);
   await p.locator('.session-item[data-sid="fixture-b"]').evaluate(el=>el.click());
   await p.locator('#bt-rows').filter({hasText:'仅设备 A 的任务'}).waitFor();
   assert.equal(calls.at(-1).body.sid,'fixture-b');
   await p.locator('.session-item[data-sid="fixture-a"]').evaluate(el=>el.click());await waitList();
   aliases.delete('fixture-b');await p.evaluate(host=>window.__toolSessionInfo('fixture-b').host=host,hosts[1]);
  });
  await check('reconnect blocks stale row actions and discards pending deletion confirmation',async()=>{
   const before=stops().length;tokens['fixture-a']='fixture-reconnected';
   await p.evaluate(()=>window.__toolSessionInfo('fixture-a').toolToken='fixture-reconnected');
   await p.locator('[data-task-stop]').first().click();assert.equal(stops().length,before);
   assert.equal(await p.locator('#bt-rows [data-job]').count(),0);
   await p.click('#bt-refresh');await waitList();
   await p.click('#bt-editor summary');await p.fill('#bt-command','rm -rf /tmp/synthetic-reconnect-cancel');await p.click('#bt-start');
   await p.locator('#bt-start-confirm').waitFor({state:'visible'});const count=created.length;
   tokens['fixture-a']='fixture-again';
   await p.evaluate(()=>{const s=window.__toolSessionInfo('fixture-a');window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{...s,toolToken:'fixture-again',status:'connected'}}}));});
   await waitList();assert.equal(await p.locator('#bt-start-confirm').isVisible(),false);assert.equal(created.length,count);
   await p.click('#bt-editor summary');await p.fill('#bt-command','device a draft');
  });
  await check('a delayed launch reply never fills or enables actions for a different device',async()=>{
   await p.fill('#bt-command','echo delayed original device');holdStart=true;await p.click('#bt-start');
   await p.waitForFunction(()=>document.querySelector('#bt-start').disabled);const sent=starts().at(-1);
   await p.locator('.session-item[data-sid="fixture-b"]').evaluate(el=>el.click());await waitList();
   release();await p.waitForTimeout(100);
   assert.equal(sent.body.sid,'fixture-a');assert.equal(await p.locator('[data-job="'+sent.body.id+'"]').count(),0);
   assert((await p.locator('#bt-device').textContent()).includes('备份 NAS'));
   await p.locator('.session-item[data-sid="fixture-a"]').evaluate(el=>el.click());await waitList();
   assert.equal(await p.locator('#bt-command').inputValue(),'');
  });
  await check('normalized literal path fills the editor and confirmation submits the exact preview',async()=>{
   const raw='rm -rf /volume1/Online Document/李钊&苏格子',final="rm -rf '/volume1/Online Document/李钊&苏格子'",before=created.length;
   if (await p.isHidden('#bt-command')) await p.click('#bt-editor summary');
   await p.fill('#bt-command',raw);await p.click('#bt-start');await p.locator('#bt-start-confirm').waitFor({state:'visible'});
   assert.equal(await p.locator('#bt-command').inputValue(),final);assert.equal(await p.locator('#bt-start-confirm pre').textContent(),final);
   assert.equal(created.length,before);await p.click('#bt-confirm-start');await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   assert.equal(starts().at(-1).body.command,final);assert.equal(created.length,before+1);
  });
  await check('running tasks show a disabled cleanup icon',async()=>{
   const task=jobs.get(key('fixture-a',true)).find(task=>task.state==='running');assert(task);
   assert.equal(await p.locator('[data-task-clear="'+task.id+'"]').isDisabled(),true);
   assert.match(await p.locator('[data-task-clear="'+task.id+'"]').getAttribute('title'),/结束后/);
  });
  await check('single finished task cleanup runs immediately without confirmation or duplicate submissions',async()=>{
   const task={...job('e'.repeat(32)),state:'completed',can_stop:false,can_clear:true,exit_code:0};jobs.get(key('fixture-a',true)).unshift(task);
   await p.click('#bt-refresh');await p.locator('[data-task-clear="'+task.id+'"]').waitFor();const before=clears().length;
   const hiddenButton=await p.locator('[data-task-clear="'+task.id+'"]').elementHandle();await close();
   await hiddenButton.evaluate(el=>el.click());assert.equal(clears().length,before);await open();
   holdClear=true;await p.locator('[data-task-clear="'+task.id+'"]').click();
   await p.waitForFunction(()=>document.querySelector('#bt-start').disabled);
   assert.equal(await p.locator('#bt-stop-confirm').isVisible(),false);assert.equal(clears().length,before+1);
   await p.locator('[data-task-clear="'+task.id+'"]').evaluate(el=>el.click());assert.equal(clears().length,before+1);
   release();await p.waitForFunction(id=>!document.querySelector('[data-job="'+id+'"]'),task.id);
   assert.equal(clears().at(-1).body.id,task.id);assert.equal(clears().at(-1).body.log_path,undefined);
  });
  await check('bulk cleanup covers finished failed and stopped jobs and retains active jobs',async()=>{
   const states=['completed','failed','stopped'];const fixtureRows=states.map((state,index)=>({...job(String(index+1).repeat(32)),state,can_stop:false,can_clear:true,log_path:index===1?'/volume1/custom-keep.log':'/tmp/nas-ssh-task-'+String(index+1).repeat(32)+'.log'}));
   jobs.get(key('fixture-a',true)).push(...fixtureRows);await p.click('#bt-refresh');await p.locator('[data-task-clear="'+fixtureRows[0].id+'"]').waitFor();
   const before=clears().length;await p.click('#bt-clear-finished');assert.equal(clears().length,before);
   assert.match(await p.locator('#bt-stop-confirm').textContent(),/运行中任务会跳过/);
   assert.match(await p.locator('#bt-stop-confirm').textContent(),/自定义路径日志保留/);
   await p.evaluate(()=>new Set([...document.querySelectorAll('#toasts .toast')].map(el=>el.dataset.title)).forEach(title=>window.Status.dismiss(title)));
   await p.waitForFunction(()=>!document.querySelector('#toasts .toast'));
   await p.locator('#bt-stop-confirm button').filter({hasText:'取消',exact:true}).click();
   const style=selector=>p.locator(selector).evaluate(el=>{
    const s=getComputedStyle(el);
    return {background:s.backgroundColor,border:s.borderTopColor,shadow:s.boxShadow,outline:s.outlineStyle,width:s.outlineWidth};
   });
   const themes=await p.locator('#theme-select option').evaluateAll(options=>options.map(option=>option.value));
   for(const theme of themes){
    await p.selectOption('#theme-select',theme);
    await p.click('#bt-device');await p.waitForTimeout(180);
    const idle=await style('#bt-clear-finished');
    await p.hover('#bt-clear-finished');await p.waitForTimeout(180);
    const hover=await style('#bt-clear-finished');
    assert.notEqual(hover.border,idle.border,theme+' cleanup hover border');
    assert.notEqual(hover.background,idle.background,theme+' cleanup hover fill');
    await p.mouse.down();await p.waitForTimeout(180);
    assert.notEqual((await style('#bt-clear-finished')).shadow,hover.shadow,theme+' cleanup pressed feedback');
    await p.mouse.up();await p.mouse.move(0,0);await p.waitForTimeout(180);
    assert.equal(await p.locator('#bt-confirm-clear').evaluate(el=>el===document.activeElement),true);
    const selected=await style('#bt-clear-finished'),focused=await style('#bt-confirm-clear');
    assert.notEqual(selected.background,idle.background,theme+' selection stays after pointer leaves');
    assert.equal(focused.outline,'solid');assert.equal(focused.width,'2px',theme+' mouse-opened confirmation focus');
    const colors=await p.locator('#bt-stop-confirm').evaluate(el=>{
     const yes=el.querySelector('#bt-confirm-clear'),no=[...el.querySelectorAll('button')].find(button=>button.textContent==='取消');
     return {highlighted:yes.classList.contains('btn-primary'),yes:getComputedStyle(yes).backgroundColor,no:getComputedStyle(no).backgroundColor};
    });
    assert(colors.highlighted);assert.notEqual(colors.yes,colors.no);
    if(['light','dark','carbonfox'].includes(theme))await p.locator('.bt-modal').screenshot({path:path.join(output,'background-tasks-cleanup-confirm-'+theme+'.png')});
    await p.keyboard.press('Tab');await p.keyboard.press('Shift+Tab');
    assert.equal(await p.locator('#bt-confirm-clear').evaluate(el=>el===document.activeElement),true);
    // Focus moves immediately; the shared button transition can still be
    // interpolating its outline width on a slower browser/CI runner.
    await p.waitForFunction(()=>getComputedStyle(document.querySelector('#bt-confirm-clear')).outlineWidth==='2px');
    assert.equal((await style('#bt-confirm-clear')).width,'2px');
    await p.hover('#bt-confirm-clear');await p.waitForTimeout(180);
    const confirmHover=await style('#bt-confirm-clear');assert.notEqual(confirmHover.shadow,focused.shadow,theme+' confirm hover');
    await p.mouse.down();await p.waitForTimeout(180);
    assert.notEqual((await style('#bt-confirm-clear')).background,confirmHover.background,theme+' confirm pressed feedback');
    // Release away from the button: checking its pressed style must not clear jobs.
    await p.mouse.move(0,0);await p.mouse.up();assert.equal(clears().length,before);
    await p.locator('#bt-stop-confirm button').filter({hasText:'取消',exact:true}).click();
    await p.click('#bt-device');await p.waitForTimeout(180);
    assert.deepEqual(await style('#bt-clear-finished'),idle,theme+' cancel resets selection');
   }
   assert.equal(clears().length,before);
   await p.click('#bt-clear-finished');await p.click('#bt-confirm-clear');
   await p.waitForFunction(()=>!document.querySelector('#bt-start').disabled);
   assert.equal(clears().at(-1).body.completed,true);assert.equal(clears().at(-1).body.id,undefined);
   for(const task of fixtureRows)assert.equal(await p.locator('[data-job="'+task.id+'"]').count(),0);
   assert(jobs.get(key('fixture-a',true)).some(task=>task.state==='running'));
  });
  await check('session switching invalidates cleanup confirmation and stale confirmation buttons',async()=>{
   const task={...job('e'.repeat(32)),state:'completed',can_stop:false,can_clear:true};jobs.get(key('fixture-a',true)).unshift(task);
   await p.click('#bt-refresh');await p.locator('[data-task-clear="'+task.id+'"]').waitFor();
   const staleRow=await p.locator('[data-task-clear="'+task.id+'"]').elementHandle();
   const before=clears().length;await p.click('#bt-clear-finished');const stale=await p.locator('#bt-confirm-clear').elementHandle();
   await p.locator('.session-item[data-sid="fixture-b"]').evaluate(el=>el.click());await waitList();
   await stale.evaluate(el=>el.click());await staleRow.evaluate(el=>el.click());assert.equal(clears().length,before);assert.equal(await p.locator('#bt-stop-confirm').isVisible(),false);
   await p.click('#bt-device');await p.waitForTimeout(180);
   assert.equal(await p.locator('#bt-clear-finished').evaluate(el=>getComputedStyle(el).boxShadow),'none');
   await p.locator('.session-item[data-sid="fixture-a"]').evaluate(el=>el.click());await waitList();
  });
  await check('closing the panel stops polling without issuing remote stop requests',async()=>{
   await p.check('#bt-auto');await p.waitForTimeout(200);await close();const before=calls.length,stopped=stops().length;
   await p.waitForTimeout(3300);assert.equal(calls.length,before);assert.equal(stops().length,stopped);
   await open();
  });
  await check('task panel and toolbar fit light and dark themes at minimum window size',async()=>{
   await p.evaluate(()=>new Set([...document.querySelectorAll('#toasts .toast')].map(el=>el.dataset.title)).forEach(title=>window.Status.dismiss(title)));
   await p.waitForFunction(()=>!document.querySelector('#toasts .toast'));
   await p.setViewportSize({width:900,height:600});
   for(const theme of ['light','dark']){
    await p.selectOption('#theme-select',theme);
    if(await p.isVisible('#bt-command'))await p.click('#bt-editor summary');
    const modal=await p.locator('.bt-modal').boundingBox();assert(modal.width<=820);assert(modal.x>=0&&modal.x+modal.width<=900);assert(modal.y>=0&&modal.y+modal.height<=600);
    assert.equal(await p.locator('.bt-table-wrap').evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
    const table=await p.locator('.bt-table-wrap').boundingBox(),foot=await p.locator('.bt-modal .modal-foot').boundingBox();
    assert(table.y+Math.min(table.height,65)<=foot.y,'a job row must be visible above the footer');
    assert(table.height>=180,'List view should fit multiple tasks');await p.screenshot({path:path.join(output,'background-tasks-'+theme+'.png')});
    await close();const bounds=await p.locator('#btn-background-tasks').boundingBox();assert(bounds.x>=0&&bounds.x+bounds.width<=900);
    await open();
   }
  });
  await check('reopening finds saved remote jobs without automatically starting commands',async()=>{
   const before=starts().length;await close();await open();await waitList();assert.equal(starts().length,before);
   jobs.set(key('fixture-a',true),[{...job(),name:'系统日志采集',command:'tail -f /var/log/syslog'},
    {...job('b'.repeat(32)),name:'日志打包',command:'tar -czf /tmp/nas-logs.tar.gz /var/log',state:'completed',pid:9877,can_stop:false,can_clear:true,exit_code:0}]);
   await p.fill('#bt-command','tail -f /var/log/syslog');await p.fill('#bt-name','系统日志采集');await p.click('#bt-refresh');
   await p.locator('#bt-rows').filter({hasText:'日志打包'}).waitFor();
   await p.setViewportSize({width:1400,height:980});await p.locator('#bt-device').scrollIntoViewIfNeeded();
   await p.screenshot({path:path.join(output,'background-tasks-overview.png')});
   await close();await p.screenshot({path:path.join(output,'background-tasks-toolbar.png')});
  });
  assert.deepEqual(f.evidence.pageErrors,[]);assert.deepEqual(f.evidence.violations,[]);
  report.passed=true;
 }finally{
  if(f)await f.close();await browser.close();
  fs.writeFileSync(path.join(output,'background-tasks-ui-report.json'),JSON.stringify(report,null,2));
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
