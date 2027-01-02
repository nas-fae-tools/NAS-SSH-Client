'use strict';
// Real Chromium pointer events and shipped xterm; native handoff is the only window fixture.
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harnessPath, module); h.filename = harnessPath; h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,waitUntil,setBrowser:b=>browser=b};'), harnessPath);
const { fixture, chromium, output, waitUntil, setBrowser } = h.exports;
const baseline = process.env.RESIZE_BASELINE === '1';
const summary = r => ({baseline:r.baseline, corners:r.corners.map(c=>({dir:c.dir,requests:c.requests.length})),layout:r.layout,passed:r.passed});
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.EDGE_PATH});
  setBrowser(browser);
  let f;
  const report = {baseline, corners:[], layout:null, passed:false};
  try {
    f = await fixture(); const p = f.page;
    await p.locator('.window-resize-edge').first().waitFor({state:'attached'});
    const seen = []; const geometries = [];
    await f.context.route('**/api/window/**', async route => {
      const url = new URL(route.request().url()); const key = url.pathname.split('/').pop();
      seen.push({key, dir:url.searchParams.get('dir')});
      if (key === 'resize') geometries.push(Object.fromEntries(url.searchParams));
      await route.fulfill({json:{ok:true,data:key==='resize_start'?{queued:true}:{x:100,y:100,w:1400,h:816}}});
    });
    // All four corners: 120 pointer moves must require one native handoff per gesture.
    const points = {nw:[3,3,123,123], ne:[1397,3,1277,123], sw:[3,813,123,693], se:[1397,813,1277,693],
      n:[700,3,700,43], s:[700,813,700,773], w:[3,400,43,400], e:[1397,400,1357,400]};
    if (!baseline && !process.env.RESIZE_LAYOUT_ONLY) {
      const cursorAt = (x,y) => p.evaluate(([x,y]) => getComputedStyle(document.elementFromPoint(x,y)).cursor,[x,y]);
      assert.equal(await cursorAt(700,4),'ns-resize');
      assert.notEqual(await cursorAt(700,5),'ns-resize');
      await p.mouse.move(700,8); await p.mouse.down();
      await p.mouse.move(700,28); await p.mouse.up();
      assert.equal(seen.some(r=>r.key==='resize_start'),false);
      await p.evaluate(()=>window.__setMaxIcon(true));
      assert.notEqual(await cursorAt(700,3),'ns-resize');
      await p.evaluate(()=>window.__setMaxIcon(false));
      assert.equal(await cursorAt(700,3),'ns-resize');
    }
    for (const [dir,[x,y,ex,ey]] of (process.env.RESIZE_LAYOUT_ONLY ? [] : Object.entries(points))) {
      const start = seen.length;
      await p.mouse.move(x,y); await p.mouse.down(); await p.waitForTimeout(65);
      await p.mouse.move(ex,ey,{steps:dir.length===2?120:8}); await p.mouse.up();
      await p.waitForLoadState('networkidle');
      const requests = seen.slice(start); report.corners.push({dir,requests});
      if (!baseline) assert.deepEqual(requests,[{key:'resize_start',dir}]);
      assert.equal(await p.locator('body.resizing').count(),0);
    }
    await p.locator('.session-item[data-sid="fixture-a"] .name').click();
    await p.locator('#term-host .xterm:visible').waitFor();
    await p.evaluate(() => {
      window.__fitCalls = {};
      for (const sid of ['fixture-a','fixture-b']) {
        const s = TermMgr.attach(sid), original = s.fit.proposeDimensions.bind(s.fit);
        s.fit.proposeDimensions = () => {
          window.__fitCalls[sid] = (window.__fitCalls[sid]||0)+1;
          try { return original(); } catch(e) { (window.__fitErrors ||= []).push(String(e)); throw e; }
        };
      }
    });
    await p.waitForTimeout(100);
    const before = f.evidence.resizes.length;
    await p.evaluate(() => {
      window.__fitCalls = {};
      for(let i=0;i<240;i++) window.dispatchEvent(new Event('resize'));
    });
    await p.waitForTimeout(150);
    report.layout = {fits:await p.evaluate(()=>window.__fitCalls), messages:f.evidence.resizes.length-before};
    if (baseline) { report.passed=true; console.log(JSON.stringify(summary(report))); return; }
    assert.deepEqual(report.layout,{fits:{'fixture-a':1},messages:0},'One frame, visible terminal only, no unchanged PTY resize');
    await p.setViewportSize({width:1320,height:770}); await p.waitForTimeout(150);
    const dimensions = await p.evaluate(() => {
      const s=TermMgr.attach('fixture-a'); return {actual:{cols:s.term.cols,rows:s.term.rows},expected:s.fit.proposeDimensions()};
    });
    assert.deepEqual(dimensions.actual,dimensions.expected);
    assert.equal(f.evidence.resizes.length-before,1,'Changed size reaches SSH exactly once');
    // WebView2 on Windows can resize to the taskbar icon while document.hidden
    // remains false. A 2x1 fit destroys scrollback and triggers remote redraws.
    const terminalState = () => p.evaluate(() => {
      const s = TermMgr.attach('fixture-a'), t = s.term, b = t.buffer.active;
      const last = s.div.querySelector('.xterm-rows').lastElementChild;
      return {rows:t.rows, cols:t.cols, top:b.viewportY, base:b.baseY,
        first:b.getLine(b.viewportY)?.translateToString(true), last:last.textContent.trim(),
        clipped:last.getBoundingClientRect().bottom > s.div.getBoundingClientRect().bottom + 0.5};
    });
    f.writeTerminal('fixture-a', '\r\n' + Array.from({length:160},(_,i)=>`log ${i}`).join('\r\n') + '\r\nREADY$ ');
    await waitUntil(async()=> (await terminalState()).last==='READY$', 'Prompt visible before minimize');
    const original = await terminalState(), sent = f.evidence.resizes.length, sockets = f.evidence.sockets.length;
    assert.equal(original.top, original.base);
    assert.equal(original.clipped, false);
    const minimize = async () => {
      await p.setViewportSize({width:160,height:28});
      await p.waitForTimeout(180);
    };
    const restore = async () => {
      await p.setViewportSize({width:1320,height:770});
      await p.waitForTimeout(180);
    };
    await minimize();
    const small = await terminalState();
    assert.deepEqual([small.cols,small.rows],[original.cols,original.rows], 'Minimize must preserve the local grid');
    await restore();
    assert.deepEqual(await terminalState(),original,'Idle restore retains the prompt and scrollback');
    await minimize();
    f.writeTerminal('fixture-a','\r\nBACKGROUND\r\nRESTORED$ ');
    await restore();
    await waitUntil(async()=> (await terminalState()).last==='RESTORED$', 'Output received while minimized follows the live bottom');
    f.writeTerminal('fixture-a','\r\nNEXT$ ');
    await waitUntil(async()=> (await terminalState()).last==='NEXT$', 'Next prompt remains visible');
    const live = await terminalState();
    assert.equal(live.top,live.base);
    assert.equal(live.clipped,false);
    await p.evaluate(()=>TermMgr.attach('fixture-a').term.scrollLines(-12));
    await waitUntil(async()=> (await terminalState()).last.startsWith('log '),'Scrolled to earlier output');
    const reading = await terminalState();
    await minimize();
    await restore();
    assert.deepEqual(await terminalState(),reading,'Restore preserves deliberate scrollback');
    assert.equal(f.evidence.resizes.length,sent,'No PTY size change for a minimized window');
    assert.equal(f.evidence.sockets.length,sockets,'No new shell on restore');
    await p.evaluate(()=>TermMgr.attach('fixture-a').term.scrollToBottom());
    // Growing a full page should reveal space below the prompt, without
    // pulling older scrollback above it. Shrinking discards that space first.
    const pageState = () => p.evaluate(() => {
      const t = TermMgr.attach('fixture-a').term, b = t.buffer.active;
      return {x:b.cursorX, y:b.cursorY, top:b.viewportY, base:b.baseY, rows:t.rows, cols:t.cols,
        lines:Array.from({length:t.rows}, (_,i)=>b.getLine(b.viewportY+i)?.translateToString(true))};
    });
    await waitUntil(async()=> (await terminalState()).last==='NEXT$', 'Live view ready to grow');
    const normal = await pageState();
    assert(normal.top>0 && normal.y===normal.rows-1);
    await p.setViewportSize({width:1650,height:980});
    await waitUntil(async()=> (await pageState()).rows>normal.rows,'Expanded terminal has more rows');
    const larger = await pageState();
    assert(larger.cols>normal.cols);
    assert.deepEqual([larger.x,larger.y,larger.top],[normal.x,normal.y,normal.top]);
    assert.deepEqual(larger.lines.slice(0,normal.rows),normal.lines);
    assert(larger.lines.slice(normal.rows).every(line=>line===''));
    await restore();
    assert.deepEqual(await pageState(),normal,'Returning from maximize restores the same page');
    // Continuous edge resizing keeps existing glyphs and output until settling.
    await p.evaluate(()=>{
      window.__fitCalls={};window.__rendererClears=0;
      const renderer=TermMgr.attach('fixture-a').term._core._renderService;
      const clear=renderer.clear.bind(renderer);renderer.clear=()=>{window.__rendererClears++;return clear();};
    });
    for(let i=0;i<12;i++){
      await p.setViewportSize({width:1320-i*3,height:770-i*2});
      await p.waitForTimeout(20);
    }
    assert.equal(await p.evaluate(()=>window.__fitCalls['fixture-a']||0),0,'No terminal reflow during continuous sizing');
    f.writeTerminal('fixture-a','\r\nRESIZE_OUTPUT_PRESERVED');
    await p.waitForTimeout(180);
    assert.equal(await p.evaluate(()=>window.__fitCalls['fixture-a']),1);
    assert.equal(await p.evaluate(()=>window.__rendererClears),0,'DOM renderer must not be blanked');
    assert(await p.evaluate(()=>{const b=TermMgr.attach('fixture-a').term.buffer.active;for(let i=0;i<b.length;i++)if(b.getLine(i)?.translateToString().includes('RESIZE_OUTPUT_PRESERVED'))return true;return false;}));
    const reconnectStart = f.evidence.resizes.length;
    await p.evaluate(()=>TermMgr.reconnect('fixture-a')); await p.waitForTimeout(180);
    assert.equal(f.evidence.resizes.length-reconnectStart,1,'New WebSocket must receive dimensions even when unchanged');
    await p.locator('.session-item[data-sid="fixture-b"] .name').click(); await p.waitForTimeout(100);
    assert.deepEqual(await p.evaluate(()=>{const s=TermMgr.attach('fixture-b');return {cols:s.term.cols,rows:s.term.rows};}),
      await p.evaluate(()=>TermMgr.attach('fixture-b').fit.proposeDimensions()),'Hidden session fits when shown');
    await p.setViewportSize({width:1400,height:816}); await p.waitForTimeout(100);
    // Unsupported native path still handles mouse and touch. Within one frame use the latest position.
    await f.context.route('**/api/window/resize_start?*', r=>r.fulfill({json:{ok:true,data:{queued:false}}}));
    await p.evaluate(()=>document.addEventListener('pointerdown',e=>{
      window.__resizeOrigin={x:e.screenX,y:e.screenY,id:e.pointerId};
    },{once:true,capture:true}));
    const geometryReady = p.waitForResponse(r=>r.url().endsWith('/api/window/geometry'));
    await p.mouse.move(1397,813); await p.mouse.down(); await geometryReady;
    await p.waitForTimeout(20);
    const gstart=geometries.length;
    await p.evaluate(() => {
      const target=document.querySelector('.edge-se');
      const {x,y,id}=window.__resizeOrigin;
      for(const delta of [10,40,80]) target.dispatchEvent(new PointerEvent('pointermove',{
        bubbles:true,pointerId:id,pointerType:'mouse',screenX:x-delta,screenY:y-delta,buttons:1}));
    });
    await p.waitForTimeout(70); await p.mouse.up(); await p.waitForLoadState('networkidle');
    assert(geometries.slice(gstart).some(g=>Number(g.w)===1320 && Number(g.h)===736),'Fallback uses latest sample');
    const touchStart=seen.length;
    assert.equal(await p.evaluate(()=>document.body.style.cursor),'');
    await p.evaluate(()=>document.querySelector('.edge-nw').dispatchEvent(new PointerEvent('pointerdown',{
      bubbles:true,pointerId:77,pointerType:'touch',isPrimary:true,button:0,clientX:3,clientY:3,screenX:100,screenY:100})));
    // The geometry response must be applied before moving the synthetic touch.
    // A fixed delay races slow hosted runners and tests an unfinished gesture.
    await p.waitForFunction(()=>document.body.classList.contains('resizing') && document.body.style.cursor==='nwse-resize');
    await p.evaluate(()=>{
      for (const type of ['pointermove','pointerup']) document.dispatchEvent(new PointerEvent(type,{
        bubbles:true,pointerId:77,pointerType:'touch',screenX:140,screenY:140}));
    });
    await p.waitForLoadState('networkidle');
    assert(!seen.slice(touchStart).some(r=>r.key==='resize_start'));
    assert(geometries.some(g=>g.dir==='nw' && Number(g.x)===140 && Number(g.y)===140));
    // A late unsupported response after release must not restart a cancelled gesture.
    let release;
    await f.context.route('**/api/window/resize_start?*', r=>new Promise(resolve=>{release=async()=>{
      await r.fulfill({json:{ok:true,data:{queued:false}}});resolve();
    };}));
    const lateStart=seen.length;
    await p.mouse.move(1397,813); await p.mouse.down();
    await waitUntil(()=>typeof release==='function','Native handoff request is held before releasing the pointer');
    await p.mouse.up(); await release(); await p.waitForTimeout(80);
    assert(!seen.slice(lateStart).some(r=>r.key==='geometry'||r.key==='resize'));
    assert.equal(await p.locator('body.resizing').count(),0);
    assert.deepEqual(f.evidence.pageErrors,[]);
    assert.deepEqual(f.evidence.violations,[]);
    report.passed=true; console.log(JSON.stringify(summary(report)));
  } finally {
    fs.mkdirSync(output,{recursive:true});fs.writeFileSync(path.join(output,'window-resize.json'),JSON.stringify(report,null,2));
    if(f) await f.close();await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
