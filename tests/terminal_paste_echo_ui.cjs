'use strict';
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harness = path.join(__dirname, 'focus_workspace_ui.cjs'), h = new Module(harness,module);
h.filename=harness; h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,setBrowser:b=>browser=b};'),harness);
(async()=>{
 const {chromium,fixture,setBrowser}=h.exports;
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || undefined}); setBrowser(browser);
 try {
   const trace=JSON.parse(fs.readFileSync(path.join(__dirname,'paste-readline-trace.json'),'utf8'));
   const inputs=[];let alt=false;
   const f=await fixture({terminalEcho(socket,data){inputs.push(data);if(data===trace.wire){const echo=Buffer.from(trace.echo);socket.send(echo.subarray(0,2));socket.send(echo.subarray(2));}else if(data==='\r'){socket.send(Buffer.from(trace.after));}else if(alt){socket.send(Buffer.from('\x1b[7mMENU\x1b[27m'));}}}), p=f.page, sid='fixture-a';
   let clipboard=trace.text;
   await f.context.route('**/api/clipboard/read',route=>route.fulfill({json:{ok:true,data:{text:clipboard}}}));
   await p.locator('.session-item[data-sid="fixture-a"] .name').click();
   const terminal=p.locator('#term-host .xterm:visible');await terminal.waitFor();
   await p.waitForFunction(()=>TermMgr.attach('fixture-a').term.buffer.active.getLine(1)?.translateToString().includes('root@'));
   f.writeTerminal(sid,'\r\n\x1b[7mEarlier menu\x1b[27m\r\n'+trace.prompt);
   await p.waitForFunction(()=>TermMgr.attach('fixture-a').term.modes.bracketedPasteMode);
   await p.keyboard.press('Control+v');
   await p.waitForFunction(()=>document.querySelector('#term-host .term-paste-echo'));
   const verified=await terminal.locator('.xterm-rows').evaluate(rows=>({marked:[...rows.querySelectorAll('.term-paste-echo')].map(n=>n.textContent).join(''),unmasked:[...rows.querySelectorAll('.xterm-bg-257:not(.term-paste-echo)')].map(n=>n.textContent).join(''),colors:[...rows.querySelectorAll('.term-paste-echo')].every(n=>getComputedStyle(n).backgroundColor==='rgba(0, 0, 0, 0)'&&getComputedStyle(n).color===getComputedStyle(rows).color)}));
   assert.equal(verified.marked,trace.text.replaceAll('\n',''));assert.equal(verified.unmasked,'Earlier menu');assert(verified.colors);assert.deepEqual(inputs,[trace.wire]);
   await p.keyboard.press('Enter');await p.waitForFunction(()=>!document.querySelector('#term-host .term-paste-echo'));
   assert.deepEqual(inputs,[trace.wire,'\r']);
   alt=true;clipboard='MENU';f.writeTerminal(sid,'\x1b[?1049h\x1b[?2004h');await p.waitForFunction(()=>TermMgr.attach('fixture-a').term.buffer.active.type==='alternate');
   await terminal.locator('.xterm-screen').click({button:'right',position:{x:12,y:12}});
   await terminal.locator('.xterm-bg-257').filter({hasText:'MENU'}).first().waitFor();assert.equal(await terminal.locator('.term-paste-echo').count(),0);
   assert.deepEqual(f.evidence.pageErrors,[]);console.log('PASS Bash trace: two lines plain foreground, no reverse background, no extra input, Enter submits, menu/alternate screen highlight preserved');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
