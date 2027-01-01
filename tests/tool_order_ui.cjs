'use strict';
// Run the shipped tool list, native-preference bridge fixture and two isolated SSH sessions.
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harnessPath, module);
h.filename = harnessPath;
h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'), harnessPath);
const {fixture, chromium, output, setBrowser} = h.exports;
const report = {checks: [], layouts: [], errors: [], passed: false};
const defaults = ['snapshot','btrfs','recovery','volscan','btdu','wake'];
const wakeFirst = ['wake', ...defaults.slice(0, -1)];
const success = name => { report.checks.push(name); console.log('PASS', name); };
(async () => {
  fs.mkdirSync(output, {recursive: true});
  const browser = await chromium.launch({headless: true, executablePath: process.env.EDGE_PATH});
  setBrowser(browser);
  let f, p;
  const select = async id => {
    await p.locator(`.session-item[data-sid="fixture-${id}"] .name`).click();
    await p.locator('#tab-tool').click();
  };
  const open = async toolOrder => {
    if (f) { assert.deepEqual(f.evidence.pageErrors, []); await f.close(); }
    f = await fixture({toolOrder}); p = f.page; await select('a');
  };
  const order = () => p.locator('.tool-module-card').evaluateAll(els => els.map(el => el.dataset.module));
  const writes = async () => (await f.bridges()).filter(call => call.method === 'save_ui_state' && 'tool_order' in call.value).map(call => call.value);
  const grip = name => p.locator(`.tool-module-row:has([data-module="${name}"]) .tm-grip`);
  const drag = async (from, to, hold = false) => {
    const a = await grip(from).boundingBox(), b = await grip(to).boundingBox();
    await p.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
    await p.mouse.down();
    await p.mouse.move(b.x + b.width / 2, b.y + b.height / 2, {steps: 8});
    if (!hold) await p.mouse.up();
  };
  const width = w => p.locator('#files-pane').evaluate((el, w) => {
    el.style.cssText = `width:${w}px;max-width:${w}px;min-width:0;flex:0 0 ${w}px`;
  }, w);
  const shot = async theme => {
    await p.mouse.move(10,10);
    await p.evaluate(t => {document.documentElement.dataset.theme = t; document.activeElement.blur();}, theme);
    const pane = await p.locator('#files-pane').boundingBox(), list = await p.locator('.tool-modules').boundingBox();
    await p.screenshot({path: path.join(output,`tools-order-${theme}.png`), animations: 'disabled',
      clip: {...pane, height: list.y + list.height - pane.y + 18}});
  };
  try {
    await open();
    assert.deepEqual(await order(), defaults);
    for (const w of [220, 248, 264, 285, 340, 500]) {
      await width(w);
      const layout = await p.locator('#tool-body').evaluate(el => ({
        width: el.clientWidth, overflow: el.scrollWidth - el.clientWidth,
        heights: [...el.querySelectorAll('.tool-module-card')].map(n => n.getBoundingClientRect().height),
        clipped: [...el.querySelectorAll('.tm-name,.tm-desc')].filter(n=> n.scrollWidth>n.clientWidth+1).map(n => n.textContent),
      }));
      report.layouts.push({w, ...layout});
      assert.equal(layout.overflow, 0); assert(layout.heights.every(v => v <= 60));
      if (w>=285) assert.deepEqual(layout.clipped, []);
    }
    success('compact rows, no horizontal overflow at 220–500 px');
    await width(285);
    await grip('wake').click(); assert.deepEqual(await order(), defaults);
    await drag('wake','snapshot',true);
    await p.waitForFunction(() => document.querySelector('.tool-module-card').dataset.module === 'wake');
    await p.keyboard.press('Escape'); await p.mouse.up();
    assert.deepEqual(await order(), defaults); assert.deepEqual(await writes(), []);
    success('handle click and Escape never launch a tool or persist a move');
    await drag('wake','snapshot');
    assert.deepEqual(await order(), wakeFirst); assert.deepEqual(await writes(), [{tool_order: wakeFirst}]);
    await shot('carbonfox'); await shot('light');
    await drag('wake','btdu'); assert.deepEqual(await order(), defaults);
    await grip('snapshot').focus(); await p.keyboard.press('ArrowDown');
    assert.deepEqual(await order(), ['btrfs','snapshot',...defaults.slice(2)]);
    await p.keyboard.press('ArrowUp'); await p.keyboard.press('ArrowUp');
    assert.deepEqual(await order(), defaults); assert.equal((await writes()).length,4);
    success('real pointer drag in both directions and keyboard reordering, one ID-only patch per move');

    let probes = 0, release, arrived;
    const seen = new Promise(r => arrived = r), gate = new Promise(r => release = r);
    await f.context.route('**/api/lvm/info?**', async route => {
      probes++;
      if (probes === 2) { arrived(); await gate; }
      await route.fulfill({json: {ok:true, data:{ok:true, vgs:[{name:'vg_a',free:'100G',lvs:[{name:'data',size:'1T',lv_uuid:'origin-id'}]}],
        snaps:[], free_loops:['/dev/loop9'], overlay_free:'100G'}}});
    });
    await p.locator('[data-module=snapshot]').click(); await p.locator('#tool-detect').click();
    await p.selectOption('#snap-vg','vg_a'); await p.selectOption('#snap-lv','data'); await p.fill('#snap-size','17G');
    await select('b'); await drag('wake','snapshot');
    await select('a');
    assert.equal(await p.inputValue('#snap-vg'),'vg_a'); assert.equal(await p.inputValue('#snap-lv'),'data');
    assert.equal(await p.inputValue('#snap-size'),'17G'); assert.equal(probes,1);
    await p.locator('#tool-back').click(); assert.deepEqual(await order(),wakeFirst);
    success('sorting in B leaves A on LVM with its selected volume and edited size, no re-probe');
    await p.locator('[data-module=snapshot]').click(); await p.locator('#tool-detect').click(); await seen;
    await select('b'); await drag('snapshot','btdu');
    const next = ['wake','btrfs','recovery','volscan','btdu','snapshot'];
    assert.deepEqual(await order(),next); release(); await p.waitForTimeout(180);
    assert.deepEqual(await order(),next); assert.equal(await p.locator('#snap-size').count(),0);
    await select('a'); await p.locator('#snap-size').waitFor(); assert.equal(probes,2);
    await p.locator('#tool-back').click(); assert.deepEqual(await order(),next);
    success('late A probe is cached for A only while B sorts the home list');

    // Hold a simulated operation on A across two changes of the common order on B.
    let started, complete;
    const creates = [], pending = new Promise(r => started = r), done = new Promise(r => complete = r);
    await f.context.route('**/api/snapshot/create?**', async route => {
      creates.push(new URL(route.request().url()).searchParams.get('sid'));
      started(); await done;
      await route.fulfill({json:{ok:true,data:{ok:true,msg:'only-A-completed'}}});
    });
    await p.locator('[data-module=snapshot]').click();
    await p.selectOption('#snap-vg','vg_a'); await p.selectOption('#snap-lv','data'); await p.fill('#snap-size','17G');
    await p.locator('#snap-create').click(); await pending;
    await select('b'); await drag('snapshot','wake'); await select('a');
    assert(await p.locator('#snap-create').isDisabled());
    await select('b'); await drag('snapshot','btdu');
    const refreshed = p.waitForResponse(r => r.url().includes('/api/lvm/info?'));
    complete(); const response = await refreshed; await response.finished();
    assert.equal(new URL(response.url()).searchParams.get('sid'),'fixture-a');
    assert.deepEqual(creates, ['fixture-a']); assert.deepEqual(await order(),next);
    assert(!(await p.locator('#tool-body').innerText()).includes('only-A-completed'));
    await select('a'); await p.locator('#snap-result').getByText(/only-A-completed/).first().waitFor();
    await p.locator('#tool-back').click(); assert.deepEqual(await order(),next);
    success('an in-flight task stays busy, completes once, and refreshes only its initiating session');

    const count = (await writes()).length;
    for (const action of ['switch','reconnect','drop','blur','pointercancel']) {
      await drag('wake','snapshot',true);
      await p.waitForFunction(() => !!document.querySelector('.tm-moving'));
      await p.evaluate(action => {
        window.oldCard = document.querySelector('[data-module=snapshot]');
        if (action === 'switch') document.querySelector('.session-item[data-sid="fixture-b"] .name').click();
        if (action === 'reconnect') window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',status:'connected',toolToken:'new-generation'}}}));
        if (action === 'drop') Tool.drop('fixture-a');
        if (action === 'blur') window.dispatchEvent(new Event('blur'));
        if (action === 'pointercancel') document.querySelector('.tool-modules').dispatchEvent(new PointerEvent('pointercancel',{pointerId:1}));
      },action);
      await p.mouse.up();
      if (['switch','reconnect','drop'].includes(action)) await p.evaluate(() => window.oldCard.click());
      if (action === 'drop') { assert.equal(await p.locator('#tool-body > *').count(),0); await select('b'); }
      assert.deepEqual(await order(),next,action); assert.equal((await writes()).length,count);
      if (action === 'switch' || action === 'drop') await select('a');
      success(`unfinished drag cancelled on ${action}, no stale action`);
    }
    const saved = (await writes()).at(-1).tool_order;
    assert.deepEqual(saved, next);
    await open(saved); assert.deepEqual(await order(), next); await select('b'); assert.deepEqual(await order(), next);
    success('fresh client loads the same order into both sessions');
    await open(['wake','wake','future','__proto__',null,{},'snapshot']); assert.deepEqual(await order(),wakeFirst);
    await open('wake'); assert.deepEqual(await order(),defaults);
    success('duplicate, unknown and malformed IDs ignored, missing tools appended');
    await p.locator('#tool-body').evaluate(el => el.style.cssText='flex:0 0 165px;max-height:165px');
    const a = await grip('snapshot').boundingBox(), pane = await p.locator('#tool-body').boundingBox();
    await p.mouse.move(a.x+a.width/2,a.y+a.height/2); await p.mouse.down();
    await p.mouse.move(a.x+a.width/2,pane.y+pane.height-2,{steps:5});
    await p.waitForFunction(() => document.querySelector('.tool-module-card:last-child') &&
      document.querySelector('.tool-modules').lastElementChild.querySelector('[data-module=snapshot]'));
    await p.mouse.up(); assert.deepEqual(await order(), [...defaults.slice(1),'snapshot']);
    success('edge auto-scroll reaches the last row in a short viewport');
    assert.deepEqual(f.evidence.pageErrors, []); report.passed = true;
  } finally {
    if (f) { report.errors.push(...f.evidence.pageErrors); await f.close(); }
    await browser.close();
    fs.writeFileSync(path.join(output,'tool-order-ui.json'),JSON.stringify(report,null,2));
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
