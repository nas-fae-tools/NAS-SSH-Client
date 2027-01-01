'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={passed:false,checks:[]};
const check=async(name,fn)=>{await fn();report.checks.push(name);console.log('PASS '+name);};
(async()=>{
 fs.mkdirSync(output,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);let f;
 try{
  f=await fixture();const p=f.page;
  // Keep HTTP refreshes consistent with pushed fixture data. A pending response
  // for the previous model must not overwrite a rendering assertion mid-check.
  const renderDevice=async data=>{
   f.setDevice(data);
   await p.evaluate(data=>{DeviceInfo.cancelRefresh();DeviceInfo.renderData('fixture-a',data);},data);
  };
  await check('first connection defaults to Device and each session remembers explicit selection',async()=>{
   await p.locator('.session-item[data-sid="fixture-a"] .name').click();
   assert.equal(await p.locator('#tab-device').getAttribute('aria-pressed'),'true');
   assert.equal(await p.locator('#body-device').isVisible(),true);
   await p.click('#tab-tool');
   await p.locator('.session-item[data-sid="fixture-b"] .name').click();
   assert.equal(await p.locator('#tab-device').getAttribute('aria-pressed'),'true');
   await p.locator('.session-item[data-sid="fixture-a"] .name').click();
   assert.equal(await p.locator('#tab-tool').getAttribute('aria-pressed'),'true');
   await p.click('#tab-device');
  });
  await check('MCU follows firmware with green v15, red v13, neutral unknown, hidden on other models',async()=>{
   for(const theme of ['dark','carbonfox','light','linen','sage']){
    await p.selectOption('#theme-select',theme);
    for(const version of [15,13,17,null]){
     await renderDevice({model:'DH4300 Plus',fw_version:'1.22.1.0022',mcu_version:version,mcu_source:'dmesg',mcu_observed_at:'2026-12-06T10:03:11+08:00'});
     const value=await p.locator('[data-key=mcu]').evaluate(el=>({text:el.textContent,color:el.style.color,previous:el.closest('.dev-row').previousElementSibling.querySelector('.k').textContent}));
     assert.equal(await p.locator('.mcu-upgrade-card').count(),version===13?1:0);
     assert.equal(value.previous,'固件版本');
     assert.equal(value.text,version===null?'未获取到本次启动的版本':'v'+version);
     assert.equal(value.color,version===15?'var(--ok)':version===13?'var(--danger)':'var(--muted)');
    }
    await renderDevice({model:'DXP8800 Plus',mcu_version:13});
    assert.equal(await p.locator('[data-key=mcu], .mcu-upgrade-card').count(),0);
   }
   await p.selectOption('#theme-select','dark');
   await p.waitForFunction(()=>!document.querySelector('#toasts .toast'));
   await renderDevice({model:'DH4300 Plus',fw_version:'1.22.1.0022',mcu_version:15,mcu_source:'dmesg',mcu_observed_at:'2026-12-06T10:03:11+08:00'});
   await p.locator('#files-pane').screenshot({path:path.join(output,'mcu-v15.png')});
  });
  await check('v13 offers independent card C, copies the pinned command, reports clipboard failures and clears on v15 refresh',async()=>{
   const expected=String.raw`cd /root/ && wget -c https\://gitee.com/wqt-nas/nas-fae-tools/raw/dd329b3cef8f89a0e7e90efb609aeeae30ca0f69/MCU_FW_VERSION_15.zip && unzip MCU_FW_VERSION_15.zip && cd MCU_upgrade_tool/ && sh mcu_upgrade.sh`;
   const success='已复制，请确认硬盘已拔出后粘贴到终端窗口执行';
   const device={model:'DH4300 Plus',name:'DH4300 Plus',uname:'Linux 6.1.84',fw_version:'1.22.1.0022',mcu_version:13};
   f.setDevice(device);
   await p.selectOption('#theme-select','carbonfox');
   await p.click('#device-refresh');
   const version=p.locator('[data-key=mcu]'), card=p.locator('.mcu-upgrade-card');
   const target=card.locator('.mcu-upgrade-target');
   const button=p.getByRole('button',{name:'复制命令',exact:true});
   await button.waitFor();
   const [v,c,b]=await Promise.all([version,card,button].map(el=>el.boundingBox()));
   assert.ok(c.y>=v.y+v.height && b.y>=c.y && b.x>=c.x && b.x+b.width<=c.x+c.width);
   assert.equal(await target.textContent(),'v15');
   assert.equal(await card.getByText('执行前请拔出硬盘',{exact:true}).count(),1);
   await p.locator('#files-pane').screenshot({path:path.join(output,'mcu-v13-c.png')});
   const beforeInputs=f.evidence.inputs.length;
   await p.evaluate(()=>{
    window.mcuTestClipboard=[];
    Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:async text=>window.mcuTestClipboard.push(text)});
   });
   await button.click();
   const toast=p.locator('#toasts .toast.ok').filter({hasText:success});
   await toast.waitFor();
   assert.deepEqual(await p.evaluate(()=>window.mcuTestClipboard),[expected]);
   const placement=await p.locator('#toasts').evaluate(el=>{const s=getComputedStyle(el); return [s.position,s.bottom,s.right];});
   assert.deepEqual(placement,['fixed','18px','18px']);
   await p.evaluate(()=>{
    Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:async()=>{throw Error('denied');}});
    document.execCommand=()=>false;
   });
   await button.press('Enter');
   await p.locator('#toasts .toast.err').filter({hasText:'复制失败，请重试'}).waitFor();
   await toast.waitFor({state:'detached'});
   assert.equal(f.evidence.inputs.length,beforeInputs);
   f.setDevice({...device,mcu_version:15});
   await p.click('#device-refresh');await version.filter({hasText:'v15'}).waitFor();
   assert.equal(await button.count(),0);assert.equal(await card.count(),0);
   await p.evaluate(()=>{delete navigator.clipboard.writeText;delete document.execCommand;});
  });
  await check('expired authentication opens a manual popup and resumes only after user authentication',async()=>{
   let authenticated=false,phase='idle';const calls=[];
   await f.context.route('**/api/decoder/**',async route=>{
    const action=new URL(route.request().url()).pathname.split('/').pop();calls.push(action);
    if(action==='decrypt')return route.fulfill({status:authenticated?200:401,json:authenticated?{ok:true,data:{host:'relay.example.test',port:42499}}:{ok:false,need_login:true,message:'expired'}});
    if(action==='login')phase='login';
    return route.fulfill({json:{ok:true,data:{state:authenticated?'ready':phase,authenticated,window_open:phase==='login',message:'请在新窗口中完成钉钉登录'}}});
   });
   await p.click('#btn-new');
   await p.fill('#f-conn','用户名 fixture 密码 FixturePass! ssh识别码：'+Buffer.alloc(80,251).toString('base64'));
   await p.locator('#f-parse-result').filter({hasText:'请在弹出的窗口中完成钉钉认证'}).waitFor();
   await p.waitForTimeout(1200);
   assert.equal(calls.filter(x=>x==='login').length,1);
   assert.equal(calls.filter(x=>x==='decrypt').length,1);
   assert.equal(await p.locator('#f-host').inputValue(),'');
   assert.equal(await p.locator('#toasts .toast').filter({hasText:'自动认证'}).count(),0);
   authenticated=true;phase='ready';
   await p.locator('#f-parse-result').filter({hasText:'已自动解密'}).waitFor();
   assert.equal(await p.locator('#f-user').inputValue(),'fixture');assert.equal(await p.locator('#f-pass').inputValue(),'FixturePass!');
   assert.equal(await p.locator('#f-host').inputValue(),'relay.example.test');
   assert.equal(calls.filter(x=>x==='decrypt').length,2);
   await p.click('#conn-cancel');await f.context.unroute('**/api/decoder/**');
  });
  await check('startup does not check or open authentication, even with an expired saved token',async()=>{
   const calls=[];
   await f.context.route('**/api/decoder/**',route=>{
    calls.push(new URL(route.request().url()).pathname.split('/').pop());
    return route.fulfill({json:{ok:true,data:{state:'idle',expired:true,authenticated:false,window_open:false,message:'认证已过期'}}});
   });
   await p.reload();await p.waitForLoadState('networkidle');await p.waitForTimeout(1200);
   assert.deepEqual(calls,[]);
   assert.equal(await p.locator('#toasts .toast').filter({hasText:'认证'}).count(),0);
   await f.context.unroute('**/api/decoder/**');
  });
  assert.deepEqual(f.evidence.pageErrors,[]);report.passed=true;
 }finally{if(f)await f.context.close();await browser.close();fs.writeFileSync(path.join(output,'feedback-235-qa.json'),JSON.stringify(report,null,2));}
})().catch(error=>{console.error(error);process.exitCode=1;});
