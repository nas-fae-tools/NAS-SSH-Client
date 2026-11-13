'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const result={checks:[],maxError:0};
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});setBrowser(browser);
 let f;
 try {
  f=await fixture();const p=f.page;
  for(const size of [{width:1400,height:900},{width:950,height:650}]) {
   await p.setViewportSize(size);
   for(const view of ['saved','snap']) {
    await p.locator('#side-tab-'+view).click();
    const handle=p.locator('#saved-list-resizer');
    const start=await handle.boundingBox();
    const x=start.x+start.width/2,y=start.y+start.height/2;
    await p.mouse.move(x,y);await p.mouse.down();
    for(const delta of [1,20,40,-25,-50,0]) {
     await p.mouse.move(x,y+delta,{steps:3});
     const now=await handle.boundingBox();
     const error=Math.abs(now.y+now.height/2-(y+delta));
     result.maxError=Math.max(error,result.maxError);
     assert(error<2,`${view} ${size.height} delta ${delta}: mouse/line gap ${error}px; `+JSON.stringify(await p.evaluate(()=>['sidebar','saved-list','snap-list','session-list','snap-toolbar'].map(id=>{const e=document.getElementById(id);return {id,h:e.getBoundingClientRect().height,client:e.clientHeight,basis:e.style.flexBasis};}))));
    }
    await p.mouse.up();
    assert.equal(await handle.evaluate(el=>el.classList.contains('dragging')),false);
    assert.equal(await p.evaluate(()=>document.body.style.userSelect),'');
    result.checks.push({view,...size});
   }
  }
  // Pointer capture continues outside the sidebar and releases reliably.
  const box=await p.locator('#saved-list-resizer').boundingBox();
  const x=box.x+20,y=box.y+2;
  await p.mouse.move(x,y);await p.mouse.down();await p.mouse.move(x+500,y+40);
  assert(Math.abs((await p.locator('#saved-list-resizer').boundingBox()).y-box.y-40)<2);
  await p.mouse.up();
  assert.equal(await p.locator('.saved-list-resizer.dragging').count(),0);
  const saves=(await f.bridges()).filter(x=>x.method==='save_ui_state'&&Number.isFinite(x.value.saved_ratio));
  assert(saves.length>=5);
  assert.deepEqual(f.evidence.pageErrors,[]);
  result.deviceScaleFactor=await p.evaluate(()=>devicePixelRatio);
  result.persistedRatio=saves.at(-1).value.saved_ratio;
  fs.mkdirSync(output,{recursive:true});fs.writeFileSync(path.join(output,'sidebar-resizer-ui.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result,null,2));
 } finally {if(f)await f.close();await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
