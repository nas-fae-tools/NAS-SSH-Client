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
const CODE=Buffer.alloc(80,251).toString('base64'), CODE2=Buffer.alloc(80,252).toString('base64');
const chat=entries=>entries.map((entry,i)=>`${entry.sender||'测试联系人@微信@微信联系人'} 11/29 20:08:${String(i).padStart(2,'0')}\n${entry.body}`).join('\n\n');
const CHAT=chat([{body:CODE},{body:'账号 fixture-chat-user'},{body:'密码FixtureChat1234!'}]);
const copiedChat=(code=CODE,user='ugreen',password='123456')=>
 `测试联系人@微信@微信联系人\u00a012/5\u00a013:34:24\n${code}\n\n工程师(工程师)\u00a012/5\u00a013:34:43\n还需要一个管理员账号\n\n测试联系人@微信@微信联系人\u00a012/5\u00a013:36:50\n${user}\u00a0${password}`;
const MULTI=chat([{sender:'甲',body:CODE+'\n账号 first-user\n密码FirstPass!'},{sender:'乙',body:CODE2+'\n账号 second-user\n密码SecondPass!'}]);
const UNAVAILABLE='当前网络无法连接后台管理系统，请手动解密填入连接串';
(async()=>{
 fs.mkdirSync(output,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});
 setBrowser(browser);let f;
 try{
  f=await fixture();const p=f.page;
  let auth=false,loginState='idle',mode='success',held=[];
  const calls=[];
  await f.context.route('**/api/decoder/**',async route=>{
   const req=route.request(),action=new URL(req.url()).pathname.split('/').pop(),body=req.postDataJSON();
   assert.equal(req.headers()['x-ssh-decoder'],'1');calls.push({action,body});
   const error=(status,message,need_login=false,unavailable=false)=>route.fulfill({status,json:{ok:false,message,need_login,unavailable}});
   if(action==='status')return route.fulfill({json:{ok:true,data:{state:auth?'ready':loginState,authenticated:auth,
    window_open:loginState==='login',message:loginState==='idle'?'认证窗口已关闭，可重新粘贴识别码或按 Enter 重试':'正在认证'}}});
   if(action==='login'){
    if(mode==='login-offline')return error(502,UNAVAILABLE,false,true);
    loginState='login';
    return route.fulfill({json:{ok:true,data:{state:'login',authenticated:auth,window_open:true,message:'正在认证'}}});
   }
   if(!auth)return error(401,'需要钉钉认证',true);
   if(mode==='offline')return error(502,UNAVAILABLE,false,true);
   if(mode==='permission')return error(403,'当前账号没有解密权限');
   if(mode==='held')await new Promise(resolve=>held.push(resolve));
   try{return await route.fulfill({json:{ok:true,data:{host:body.encryptData===CODE2?'second.example.test':'relay.example.test',port:42499}}});}
   catch(_){/* Editing the input intentionally aborts old requests. */}
  });
  const actions=name=>calls.filter(x=>x.action===name);
  const creates=()=>f.evidence.requests.filter(r=>r.path==='/api/sessions'&&r.method==='POST');
  const edits=()=>f.evidence.requests.filter(r=>r.path.endsWith('/edit-info')&&r.method==='POST');
  const field=s=>p.locator(s).inputValue();
  const result=()=>p.locator('#f-parse-result');
  const open=async()=>{if(await p.locator('#conn-modal.show').count())await p.click('#conn-cancel');await p.click('#btn-new');};
  const decoded=async(selector='#f-parse-result')=>p.locator(selector).filter({hasText:'已自动解密'}).waitFor();
  const hold=async(code=CODE,selector='#f-conn')=>{mode='held';await p.fill(selector,code);await p.waitForFunction(()=>document.querySelector('#f-parse-result')?.textContent.includes('正在自动解密')||document.querySelector('#ec-parse')?.textContent.includes('正在自动解密'));while(!held.length)await new Promise(r=>setTimeout(r,10));};
  const release=()=>{for(const fn of held.splice(0))fn();mode='success';};

  await check('removed manual actions and plain JSON parses without backend calls',async()=>{
   await open();assert.equal(await p.locator('#f-decrypt,#f-decoder-login,#decoder-actions').count(),0);
   await p.fill('#f-conn','{"ip":"192.0.2.8","port":2222}');
   assert.equal(await field('#f-host'),'192.0.2.8');assert.equal(await field('#f-port'),'2222');assert.equal(calls.length,0);
   await p.fill('#f-conn','nas.example.test:2223');assert.equal(await field('#f-port'),'2223');assert.equal(calls.length,0);
  });
  await check('account and password with a connection string fill automatically',async()=>{
   await p.fill('#f-conn','账号：root\n密码： a  b:#@ \n{"ip":"nas.example.test","port":2222}');
   assert.equal(await field('#f-user'),'root');assert.equal(await field('#f-pass'),'a  b:#@');assert.equal(await field('#f-host'),'nas.example.test');
  });
  await check('a remote code opens authentication automatically and resumes after login',async()=>{
   await open();await p.fill('#f-user','keep-user');await p.fill('#f-pass','keep-password');
   await p.fill('#f-conn',CODE);
   await p.waitForFunction(()=>document.querySelector('#f-parse-result').textContent.includes('弹出的窗口'));
   while(actions('login').length<1)await new Promise(r=>setTimeout(r,10));
   auth=true;loginState='idle';await decoded();
   assert.equal(actions('login').length,1);assert.equal(await field('#f-host'),'relay.example.test');
   assert.equal(await field('#f-user'),'keep-user');assert.equal(await field('#f-pass'),'keep-password');assert.equal(creates().length,0);
  });
  await check('actual clipboard paste parses automatically with a remembered login',async()=>{
   await open();const before=actions('login').length;
   await f.context.grantPermissions(['clipboard-read','clipboard-write']);
   await p.evaluate(code=>navigator.clipboard.writeText(code),CODE);
   await p.locator('#f-conn').focus();await p.keyboard.press('Control+V');await decoded();
   assert.equal(actions('login').length,before);assert.equal(await field('#f-port'),'42499');
  });
  await check('mixed remote information fills credentials but sends only the code to the backend',async()=>{
   await open();await p.fill('#f-conn','账号:fixture-user\n密码:a  b:#@\n远程识别码:'+CODE);await decoded();
   assert.equal(await field('#f-user'),'fixture-user');assert.equal(await field('#f-pass'),'a  b:#@');
   assert.deepEqual(actions('decrypt').at(-1).body,{encryptData:CODE});
  });
  await check('pasted WeChat export strips headers and Markdown markers before local credential fill',async()=>{
   await open();
   const marked=CHAT.split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\n');
   await p.evaluate(text=>navigator.clipboard.writeText(text),marked);
   await p.locator('#f-conn').focus();await p.keyboard.press('Control+V');await decoded();
   assert.equal(await field('#f-user'),'fixture-chat-user');assert.equal(await field('#f-pass'),'FixtureChat1234!');
   assert.deepEqual(actions('decrypt').at(-1).body,{encryptData:CODE});
   await p.screenshot({path:path.join(output,'wechat-auto-input.png')});
  });
  await check('WeChat direct connection strings and no-colon fields stay fully local',async()=>{
   await open();const before=calls.length;
   await p.fill('#f-conn',chat([{body:'{"ip":"chat-direct.example.test","port":2022}'},{body:'账号 fixture-local'},{body:'密码Local  Pass!\\'}]));
   assert.equal(await field('#f-host'),'chat-direct.example.test');assert.equal(await field('#f-user'),'fixture-local');
   assert.equal(await field('#f-pass'),'Local  Pass!\\');assert.equal(calls.length,before);
  });
  await check('actual WeChat clipboard nonbreaking account/password fills after another sender replies',async()=>{
   const raw=copiedChat();
   const marked=raw.split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\n');
   for(const text of [raw,marked.replace(/\n/g,'\r\n')]){
    await open();const before=actions('login').length,created=creates().length;
    await p.evaluate(text=>navigator.clipboard.writeText(text),text);
    await p.locator('#f-conn').focus();await p.keyboard.press('Control+V');await decoded();
    assert.equal(await field('#f-user'),'ugreen');assert.equal(await field('#f-pass'),'123456');
    assert.equal(await field('#f-host'),'relay.example.test');assert.equal(await field('#f-port'),'42499');
    assert.equal(actions('login').length,before);assert.equal(creates().length,created);
    assert.deepEqual(actions('decrypt').at(-1).body,{encryptData:CODE});
   }
   await p.screenshot({path:path.join(output,'wechat-nonbreaking-credentials.png')});
  });
  await check('pasting conversational credentials fills only the values and decrypts only the code',async()=>{
   const raw=copiedChat().replace(/ugreen\u00a0123456$/, 'ugreen\u00a0123456   试试 &#x20;');
   const marked=raw.split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\r\n');
   for(const text of [marked,raw.replace('ugreen\u00a0123456   试试 &#x20;', '你用这个：ugreen\u00a0123456，试一下')]){
    await open();const before=actions('decrypt').length,created=creates().length;
    await p.evaluate(text=>navigator.clipboard.writeText(text),text);
    await p.locator('#f-conn').focus();await p.keyboard.press('Control+V');await decoded();
    assert.equal(await field('#f-user'),'ugreen');assert.equal(await field('#f-pass'),'123456');
    assert.equal(await field('#f-host'),'relay.example.test');assert.equal(await field('#f-port'),'42499');
    assert.deepEqual(actions('decrypt').slice(before).map(c=>c.body),[{encryptData:CODE}]);
    assert.equal(creates().length,created);
   }
  });
  await check('three distinct WeChat replies fill the two local credentials and decrypt only the third reply',async()=>{
   const raw=chat(['qa314159','Te7XbufG',CODE].map(body=>({sender:'T.@微信@微信联系人',body})));
   const marked=raw.split('\n').map((line,i,lines)=>i===lines.length-1?line:line+'\\').join('\r\n');
   for(const text of [raw,marked+'  这种还没识别']){
    await open();const before=actions('decrypt').length,created=creates().length;
    await p.evaluate(text=>navigator.clipboard.writeText(text),text);
    await p.locator('#f-conn').focus();await p.keyboard.press('Control+V');await decoded();
    assert.equal(await field('#f-user'),'qa314159');assert.equal(await field('#f-pass'),'Te7XbufG');
    assert.equal(await field('#f-host'),'relay.example.test');assert.equal(await field('#f-port'),'42499');
    assert.deepEqual(actions('decrypt').slice(before).map(c=>c.body),[{encryptData:CODE}]);
    assert.equal(creates().length,created);
   }
  });
  await check('multiple chat groups wait for a choice and send only the selected code',async()=>{
   await open();await p.fill('#f-host','keep.example.test');await p.fill('#f-user','keep-user');await p.fill('#f-pass','keep-pass');
   const before=calls.length,created=creates().length;await p.fill('#f-conn',MULTI);
   const select=p.locator('#f-parse-result .connection-choice');await select.waitFor();
   assert.equal(await select.inputValue(),'');await p.waitForTimeout(450);assert.equal(calls.length,before);
   assert.equal(await field('#f-host'),'keep.example.test');assert.equal(await field('#f-user'),'keep-user');assert.equal(await field('#f-pass'),'keep-pass');
   assert(!(await select.textContent()).includes('Pass!'));await p.click('#conn-submit');assert.equal(creates().length,created);
   await p.press('#f-parse-result .connection-choice','Enter');assert.equal(creates().length,created);
   await p.selectOption('#f-parse-result .connection-choice','1');await decoded();
   assert.equal(await field('#f-host'),'second.example.test');assert.equal(await field('#f-user'),'second-user');assert.equal(await field('#f-pass'),'SecondPass!');
   assert.deepEqual(actions('decrypt').slice(-1).map(c=>c.body),[{encryptData:CODE2}]);
  });
  await check('choosing a group with no credentials clears previously entered credentials',async()=>{
   await open();await p.fill('#f-user','previous-user');await p.fill('#f-pass','previous-pass');
   await p.fill('#f-conn',chat([{sender:'甲',body:'{"ip":"first-choice.example.test","port":22}\n账号 first-user\n密码FirstPass!'},{sender:'乙',body:'{"ip":"bare-choice.example.test","port":2022}'}]));
   await p.selectOption('#f-parse-result .connection-choice','1');
   assert.equal(await field('#f-host'),'bare-choice.example.test');assert.equal(await field('#f-user'),'');assert.equal(await field('#f-pass'),'');
  });
  await check('ambiguous chat credentials and different senders never partially fill or decrypt',async()=>{
   await open();await p.fill('#f-user','keep-user');await p.fill('#f-pass','keep-pass');const before=calls.length;
   for(const text of [chat([{sender:'甲',body:CODE},{sender:'乙',body:'账号 other-user\n密码OtherPass!'}]),
      chat([{body:CODE},{body:'账号 first-user'},{body:'账号 other-user'}])]){
    await p.fill('#f-conn',text);await result().filter({hasText:'无法明确配对'}).waitFor();
    assert.equal(await field('#f-user'),'keep-user');assert.equal(await field('#f-pass'),'keep-pass');
   }
   await p.waitForTimeout(450);assert.equal(calls.length,before);
  });
  await check('manual changes cancel an unselected chat group and replacing text discards it',async()=>{
   await open();const before=calls.length;await p.fill('#f-conn',MULTI);
   await p.locator('#f-parse-result .connection-choice').waitFor();
   await p.fill('#f-host','manual-chat.example.test');assert.equal(await p.locator('.connection-choice').count(),0);
   await p.fill('#f-conn','direct-after-chat.example.test:2222');
   assert.equal(await field('#f-host'),'direct-after-chat.example.test');assert.equal(calls.length,before);
  });
  await check('unlabelled three-line information fills automatically',async()=>{
   await p.fill('#f-conn','another-user\n'+CODE+'\n'+CODE2);await decoded();
   assert.equal(await field('#f-host'),'second.example.test');assert.equal(await field('#f-pass'),CODE);
   assert.deepEqual(actions('decrypt').at(-1).body,{encryptData:CODE2});
  });
  await check('Enter on the pasted text never starts an SSH connection',async()=>{
   const before=creates().length;await p.fill('#f-conn',CODE);await p.press('#f-conn','Enter');await decoded();
   assert.equal(creates().length,before);
  });
  await check('incomplete text and credentials alone do not open authentication',async()=>{
   const before=calls.length;
   await p.fill('#f-conn','{"ip":"nas.example.test","port":');await p.waitForTimeout(450);
   await p.fill('#f-conn','账号:root\n密码:'+CODE);await p.waitForTimeout(450);
   assert.equal(calls.length,before);
  });
  await check('pending parsing blocks connecting an old address and replaced input wins',async()=>{
   await open();await p.fill('#f-user','root');await p.fill('#f-host','old.example.test');
   const before=creates().length;await hold();await p.click('#conn-submit');assert.equal(creates().length,before);
   await p.fill('#f-conn','{"ip":"new.example.test","port":2222}');release();await p.waitForTimeout(150);
   assert.equal(await field('#f-host'),'new.example.test');assert.equal(await field('#f-port'),'2222');
  });
  await check('manual address edits cancel a pending decode without overwriting credentials',async()=>{
   await hold(CODE2);await p.fill('#f-host','manual.example.test');await p.fill('#f-port','2022');await p.fill('#f-pass','manually-updated');
   release();await p.waitForTimeout(150);
   assert.equal(await field('#f-host'),'manual.example.test');assert.equal(await field('#f-pass'),'manually-updated');
  });
  await check('closing and reopening a form discards the old result',async()=>{
   await hold();await p.click('#conn-cancel');await p.click('#btn-new');release();await p.waitForTimeout(150);
   assert.equal(await field('#f-host'),'');assert.equal(await field('#f-port'),'22');
  });
  await check('cancelled authentication can be retried with Enter and does not loop',async()=>{
   auth=false;loginState='idle';const before=actions('login').length;
   await p.fill('#f-conn',CODE);
   while(actions('login').length===before)await new Promise(r=>setTimeout(r,10));
   loginState='idle';
   await result().filter({hasText:'认证窗口已关闭'}).waitFor();
   await p.waitForTimeout(1200);assert.equal(actions('login').length,before+1);
   await p.press('#f-conn','Enter');
   while(actions('login').length<before+2)await new Promise(r=>setTimeout(r,10));
   auth=true;loginState='idle';await decoded();
  });
  await check('offline login produces the existing temporary bottom-right toast',async()=>{
   await open();auth=false;mode='login-offline';await p.fill('#f-conn',CODE);
   const toast=p.locator('.toast[data-title="后台管理系统"]');await toast.waitFor();
   assert.equal(await toast.locator('.t-msg').textContent(),UNAVAILABLE);
   assert.equal(await toast.locator('.t-actions').count(),0);
   await p.screenshot({path:path.join(output,'backend-offline-toast.png')});
   await toast.waitFor({state:'detached',timeout:8000});assert.equal(await p.locator('#conn-modal.show').count(),1);
   mode='success';auth=true;
  });
  await check('an authenticated backend outage preserves manual connection-string fallback',async()=>{
   const before=actions('login').length;mode='offline';await p.fill('#f-conn',CODE2);
   await p.locator('.toast[data-title="后台管理系统"]').waitFor();
   assert.equal(actions('login').length,before);
   await p.fill('#f-conn','{"ip":"manual-fallback.example.test","port":2222}');
   assert.equal(await field('#f-host'),'manual-fallback.example.test');mode='success';
  });
  await check('permission denial does not trigger authentication or network-error text',async()=>{
   mode='permission';const before=actions('login').length;
   await p.fill('#f-conn',CODE);await result().filter({hasText:'没有解密权限'}).waitFor();
   assert.equal(actions('login').length,before);mode='success';
  });
  await check('creating and copying a decoded session copies a plaintext JSON connection string',async()=>{
   await open();await p.fill('#f-conn','账号:copy-user\n密码:copy-password\n'+CODE);await decoded();
   await p.click('#conn-submit');await p.locator('#conn-modal.show').waitFor({state:'detached'});
   const created=creates().at(-1).body;assert.equal(created.host,'relay.example.test');assert.equal(created.connStr,undefined);
   assert(!JSON.stringify(created).includes(CODE));
   const session=f.sessions.at(-1);
   await p.evaluate(()=>Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:async text=>{window.__copied=text;}}));
   await p.locator('.session-item[data-sid="'+session.sid+'"]').click({button:'right'});
   await p.locator('.ctx-item[data-act="copyinfo"]').click();
   await p.waitForFunction(()=>window.__copied?.includes('copy-user'));
   const copied=await p.evaluate(()=>window.__copied);
   assert.deepEqual(JSON.parse(copied.split('\n')[0]),{port:42499,ip:'relay.example.test'});
   assert(!copied.includes(CODE));assert(copied.includes('密码：copy-password'));
  });
  await check('temporary-session editing recognizes strings and decrypts remote information',async()=>{
   const savedBefore=JSON.stringify(f.saved);
   await p.locator('.session-item[data-sid="fixture-a"]').click({button:'right'});
   await p.locator('.ctx-item[data-act="editinfo"]').click();
   await p.fill('#ec-conn','{"ip":"direct-edit.example.test","port":2022}');
   assert.equal(await field('#ec-host'),'direct-edit.example.test');
   await p.fill('#ec-conn',copiedChat(CODE2,'edit-user','edit-password'));await decoded('#ec-parse');
   assert.equal(await field('#ec-host'),'second.example.test');assert.equal(await field('#ec-user'),'edit-user');
   assert.equal(await field('#ec-pass'),'edit-password');
   assert.equal(f.sessions.find(s=>s.sid==='fixture-a').host,'192.0.2.22');
   await p.click('#ec-submit');await p.locator('#edit-conn-mask').waitFor({state:'detached'});
   assert.equal(edits().at(-1).body.host,'second.example.test');assert.equal(JSON.stringify(f.saved),savedBefore);
   await p.locator('.session-item[data-sid="fixture-a"]').click({button:'right'});
   await p.locator('.ctx-item[data-act="copyinfo"]').click();
   await p.waitForFunction(()=>window.__copied?.includes('edit-user'));
   assert.deepEqual(JSON.parse((await p.evaluate(()=>window.__copied)).split('\n')[0]),{port:42499,ip:'second.example.test'});
  });
  await check('editing a saved connection decrypts while retaining credentials and saves only the decoded target',async()=>{
   await p.locator('.saved-item').first().hover();await p.locator('.saved-item').first().locator('.edit').click();
   const user=await field('#f-user');await p.fill('#f-conn',CODE);await decoded();
   assert.equal(await field('#f-user'),user);await p.click('#conn-submit');
   await p.locator('#conn-modal.show').waitFor({state:'detached'});
   await p.waitForFunction(()=>document.querySelector('.saved-item .sub')?.textContent.includes('relay.example.test'));
   assert.equal(f.saved[0].host,'relay.example.test');assert(!JSON.stringify(f.saved).includes(CODE));
  });
  await check('saved-connection editing also accepts whole chat records',async()=>{
   await p.locator('.saved-item').first().hover();await p.locator('.saved-item').first().locator('.edit').click();
   await p.fill('#f-conn',copiedChat(CODE,'fixture-chat-user','FixtureChat1234!'));await decoded();assert.equal(await field('#f-user'),'fixture-chat-user');
   assert.equal(await field('#f-pass'),'FixtureChat1234!');assert.deepEqual(actions('decrypt').at(-1).body,{encryptData:CODE});
   await p.click('#conn-cancel');
  });
  await check('closed temporary editors discard late decrypt results',async()=>{
   await p.locator('.session-item[data-sid="fixture-a"]').click({button:'right'});await p.locator('.ctx-item[data-act="editinfo"]').click();
   await hold(CODE,'#ec-conn');await p.click('#ec-cancel');release();
   await p.locator('.session-item[data-sid="fixture-a"]').click({button:'right'});await p.locator('.ctx-item[data-act="editinfo"]').click();
   await p.waitForTimeout(150);assert.equal(await field('#ec-host'),'second.example.test');await p.click('#ec-cancel');
  });
  await check('automatic input fits both themes at the minimum window size',async()=>{
   await open();await p.setViewportSize({width:900,height:600});
   await p.evaluate(()=>new Set([...document.querySelectorAll('#toasts .toast')].map(el=>el.dataset.title)).forEach(title=>window.Status.dismiss(title)));
   await p.waitForFunction(()=>!document.querySelector('#toasts .toast'));
   for(const theme of ['light','dark']){
    await p.selectOption('#theme-select',theme);
    await p.fill('#f-conn','账号:root\n密码:fixture-only\n'+CODE);await decoded();
    const bounds=await p.locator('#f-conn').boundingBox();assert(bounds.x>=0&&bounds.x+bounds.width<=900);
    await p.screenshot({path:path.join(output,'automatic-input-'+theme+'.png')});
   }
  });
  await check('chat group selector fits both themes at the minimum window size',async()=>{
   for(const theme of ['light','dark']){
    await p.selectOption('#theme-select',theme);await p.fill('#f-conn',MULTI);
    const select=p.locator('#f-parse-result .connection-choice');await select.waitFor();
    const bounds=await select.boundingBox();assert(bounds.x>=0&&bounds.x+bounds.width<=900);
    assert((await p.locator('#conn-submit').boundingBox()).y<600);
    await p.screenshot({path:path.join(output,'chat-choice-'+theme+'.png')});
   }
  });
  assert.deepEqual(f.evidence.pageErrors,[]);assert.deepEqual(f.evidence.violations,[]);
  report.passed=true;
 }finally{
  if(f)await f.close();await browser.close();
  fs.writeFileSync(path.join(output,'decoder-ui-report.json'),JSON.stringify(report,null,2));
 }
})().catch(e=>{console.error(e);process.exitCode=1;});

