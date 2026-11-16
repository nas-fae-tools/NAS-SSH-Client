'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harness=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harness,module);h.filename=harness;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harness);
const {fixture,chromium,output,setBrowser}=h.exports, report={checks:[],errors:[]};
async function main(){
 fs.mkdirSync(output,{recursive:true});
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);
 const check=async(name,fn)=>{await fn();report.checks.push(name);console.log('PASS '+name);};
 try{
  const f=await fixture(),p=f.page,actions=[];
  let state={token:'shutdown-token',phase:'disconnecting',message:'保存最后输出',drained:false,total:0,completed:0};
  await f.context.route('**/api/close/**',r=>{
   const u=new URL(r.request().url());
   if(r.request().method()==='POST'){
    const action=u.pathname.split('/').pop();actions.push({action,...r.request().postDataJSON()});
    if(action==='stay')state={...state,phase:'idle',token:''};
    else state={...state,phase:action==='retry'?'uploading':'ready',message:'处理请求'};
   }
   return r.fulfill({json:{ok:true,data:state}});
  });
  await p.evaluate(()=>{window.__closeConfirmationResponse={ok:true,archiving:true};AppCloseConfirmation.show({token:'shutdown-token',count:2});});
  await p.locator('#exit-confirm').click();
  await check('close confirmation keeps progress modal open until backend finishes',async()=>{
   await p.waitForFunction(()=>document.getElementById('exit-progress').textContent.includes('保存最后输出'));
   assert(await p.locator('#exit-modal').isVisible());assert.equal(await p.locator('#exit-confirm').isVisible(),false);
   assert.equal(await p.locator('#exit-local').isVisible(),false);
  });
  await check('upload progress shows verified completed count',async()=>{
   state={...state,phase:'uploading',message:'归档到 NAS',drained:true,total:3,completed:1,busy:{phase:'读回校验'}};
   await p.waitForFunction(()=>document.getElementById('exit-progress').textContent.includes('1 / 3'));
   assert.match(await p.locator('#exit-progress').textContent(),/读回校验/);
  });
  await check('failure offers retry and explicit local-only exit',async()=>{
   state={...state,phase:'failed',message:'NAS 不可达',busy:null};
   await p.locator('#exit-local').waitFor();
   assert.equal(await p.locator('#exit-local').isEnabled(),true);
   assert.match(await p.locator('#exit-error').textContent(),/下次启动继续补传/);
   await p.locator('#exit-confirm').click();
   assert.deepEqual(actions[0],{action:'retry',token:'shutdown-token'});
   await p.waitForFunction(()=>document.getElementById('exit-confirm').hidden);
  });
  await check('cannot exit locally before writer is drained',async()=>{
   state={...state,phase:'failed',message:'末尾仍在保存',drained:false};
   await p.locator('#exit-local').waitFor();
   await p.waitForFunction(()=>document.getElementById('exit-local').disabled);
  });
  await check('stay in app closes only the exit dialog',async()=>{
   await p.locator('#exit-cancel').click();
   await p.waitForFunction(()=>!document.getElementById('exit-modal').classList.contains('show'));
   assert.equal(actions.at(-1).action,'stay');
  });
  await check('zero-connection automatic exit still displays archive failure safely',async()=>{
   state={token:'second-token',phase:'failed',message:'磁盘已满',drained:true,total:1,completed:0};
   await p.evaluate(()=>AppCloseConfirmation.archive('second-token'));
   await p.locator('#exit-local').waitFor();
   await p.setViewportSize({width:950,height:650});
   await p.locator('#exit-modal .modal').screenshot({path:path.join(output,'archive-exit-failed.png')});
   await p.locator('#exit-local').click();
   assert.deepEqual(actions.at(-1),{action:'leave-local',token:'second-token'});
  });
  assert.deepEqual(f.evidence.pageErrors,[]);report.passed=true;
 }catch(e){report.errors.push(String(e.stack||e));throw e;}
 finally{await browser.close();fs.writeFileSync(path.join(output,'browser-results.json'),JSON.stringify(report,null,2));}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
