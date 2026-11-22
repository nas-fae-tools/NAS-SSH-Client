'use strict';
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harness = path.join(__dirname,'focus_workspace_ui.cjs'), h = new Module(harness,module);
h.filename=harness; h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,setBrowser:b=>browser=b};'),harness);
(async()=>{
  const {chromium,fixture,setBrowser}=h.exports;
  const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || undefined}); setBrowser(browser);
  try {
    const f=await fixture(), p=f.page, sid='fixture-a'; let clipboard='outside', fail=false, releaseWrite, held, delay=false;
    const writes=[], reads=[];
    await f.context.route('**/api/clipboard/write',async route=>{
      const {text}=route.request().postDataJSON(); writes.push(text);
      if(delay){delay=false;held?.(); await new Promise(resolve=>{releaseWrite=resolve;});}
      if (!fail) clipboard=text;
      await route.fulfill({json:{ok:!fail}});
    });
    await f.context.route('**/api/clipboard/read',async route=>{reads.push(clipboard); await route.fulfill({json:{ok:true,data:{text:clipboard}}});});
    await p.locator('.session-item[data-sid="fixture-a"] .name').click();
    const screen=p.locator('#term-host .xterm-screen:visible');await screen.waitFor();
    await p.waitForFunction(()=>TermMgr.attach('fixture-a').term.buffer.active.getLine(1)?.translateToString().includes('root@'));
    const select=()=>p.evaluate(()=>{const t=TermMgr.attach('fixture-a').term;t.select(0,1,4);return t.getSelection();});
    const right=()=>screen.click({button:'right',position:{x:12,y:12}});
    const data=()=>f.evidence.inputs.filter(x=>x.sid===sid).map(x=>x.data);
    const waitData=async val=>{for(let i=0;i<100&&!data().includes(val);i++) await new Promise(r=>setTimeout(r,20));assert(data().includes(val),JSON.stringify(data()));};
    assert.equal(await select(),'root');delay=true;const sent=new Promise(resolve=>{held=resolve;});
    await right(); await sent; assert.deepEqual(reads,[]); assert(!data().length);
    await right(); releaseWrite(); await waitData('root');assert.deepEqual(writes,['root']);assert.deepEqual(reads,['root']);
    await p.waitForFunction(()=>!TermMgr.attach('fixture-a').term.hasSelection());
    const toast=p.locator('.toast[data-title="复制成功"]'); await toast.waitFor(); await toast.waitFor({state:'detached',timeout:3000});
    clipboard='新剪贴板内容';await right();await waitData(clipboard);
    await select();await p.keyboard.down('Control');await p.keyboard.down('c'); await p.waitForFunction(()=>!TermMgr.attach('fixture-a').term.hasSelection());
    await p.keyboard.down('c');await p.keyboard.up('c');await p.keyboard.up('Control');assert(!data().includes('\x03'));
    await p.keyboard.press('Control+c');await waitData('\x03');assert.deepEqual(writes,['root','root']);
    fail=true;await select();await right();await p.locator('.toast[data-title="复制失败，请重试"]').waitFor();
    assert.equal(await p.evaluate(()=>TermMgr.attach('fixture-a').term.getSelection()),'root');assert.equal(reads.length,2);
    assert.deepEqual(f.evidence.pageErrors,[]);console.log('PASS real xterm right-copy, queued right-paste, current clipboard, 2s toast, Ctrl+C copy/hold/interrupt, failed copy retains selection');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
