'use strict';
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harnessPath, module); h.filename = harnessPath; h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'), harnessPath);
const { fixture, chromium, output, setBrowser } = h.exports;
(async () => {
  const browser = await chromium.launch({headless: true, executablePath: process.env.EDGE_PATH});
  setBrowser(browser);
  let f;
  try {
    f = await fixture();
    const p = f.page;
    await p.locator('.window-resize-edge,.saved-item').first().waitFor({state:'attached'});
    const seen = { title_drag:0, geometry:0, drag_prepare:0, resize:0 };
    await f.context.route('**/api/window/**', async route => {
      const key = new URL(route.request().url()).pathname.split('/').pop();
      if (key in seen) seen[key]++;
      const data = key === 'title_drag' ? {queued:true} : {x:100,y:100,w:1400,h:816};
      await route.fulfill({json:{ok:true,data}});
    });
    const title = p.locator('.titlebar-title');
    const box = await title.boundingBox();
    const x=box.x+box.width/2, y=box.y+box.height/2;
    await p.mouse.move(x,y); await p.mouse.down();
    await p.waitForTimeout(60);
    // Same 240 actual browser mouse events on all three packaged frontends.
    await p.mouse.move(x+240,y,{steps:240});
    await p.mouse.up(); await p.waitForLoadState('networkidle');
    console.log('240 mouse moves',JSON.stringify(seen));
    if (process.env.DRAG_COMPARE_LEGACY === '1') { assert(seen.resize > 1); return; }
    assert.deepEqual(seen,{title_drag:1,geometry:0,drag_prepare:0,resize:0});
    await title.click(); await title.dblclick();
    await p.waitForLoadState('networkidle');
    assert.equal(await p.evaluate(() => window.__uiBridgeCalls.filter(c=>c.method==='window_toggle_maximize').length),1);
    assert.equal(seen.title_drag,1);
    // A cancelled gesture below threshold must not start a native move later.
    await p.mouse.move(x,y); await p.mouse.down(); await p.mouse.move(x+2,y);
    await p.evaluate(()=>window.dispatchEvent(new Event('blur')));
    await p.mouse.move(x+60,y); await p.mouse.up();
    await p.waitForLoadState('networkidle'); assert.equal(seen.title_drag,1);
    // When native handoff is unavailable the existing window geometry route remains usable.
    await f.context.route('**/api/window/title_drag', r=>r.fulfill({json:{ok:true,data:{queued:false}}}));
    const prepared = p.waitForResponse(r=>r.url().endsWith('/api/window/drag_prepare'));
    await p.mouse.move(x,y); await p.mouse.down(); await p.mouse.move(x+12,y);
    await prepared;
    await p.mouse.move(x+90,y,{steps:10}); await p.mouse.up(); await p.waitForLoadState('networkidle');
    assert(seen.resize>0); assert.deepEqual(f.evidence.pageErrors,[]);
    console.log('PASS click, double-click, cancellation and geometry fallback');
  } finally { if(f) await f.close(); await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
