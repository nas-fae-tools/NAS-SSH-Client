'use strict';
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harnessPath, module); h.filename = harnessPath; h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'), harnessPath);
const { fixture, chromium, output, setBrowser } = h.exports;
const report = { passed: false, checks: [] };
const records = Array.from({length: 40}, (_, i) => ({name: `NAS ${String(i + 1).padStart(2, '0')}`,
  host: `192.0.2.${i + 1}`, port: 22, username: 'root', password: 'fixture-only', autoSudo: false}));
const check = async (name, fn) => { await fn(); report.checks.push(name); console.log('PASS ' + name); };
(async () => {
  fs.mkdirSync(output, {recursive: true});
  const browser = await chromium.launch({headless: true, executablePath: process.env.EDGE_PATH});
  setBrowser(browser); let f;
  try {
    f = await fixture({savedRecords: records}); const p = f.page;
    const list = p.locator('#saved-list');
    const names = () => p.locator('.saved-item .name').allTextContents();
    const creates = () => f.evidence.requests.filter(r => r.path === '/api/sessions' && r.method === 'POST');
    const puts = () => f.evidence.requests.filter(r => r.path === '/api/saved' && r.method === 'PUT');
    const startDrag = async (index, handle = '.drag-grip') => {
      const row = p.locator('#saved-list .saved-item').nth(index);
      const grip = row.locator(handle);
      await grip.scrollIntoViewIfNeeded(); const box = await grip.boundingBox();
      const original = await row.boundingBox();
      await p.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await p.mouse.down(); await p.mouse.move(box.x + box.width / 2 + 8, box.y + box.height / 2 + 8, {steps: 3});
      await p.waitForFunction(() => document.body.classList.contains('saved-reordering'));
      return {original, x:box.x + box.width / 2 + 8, y:box.y + box.height / 2 + 8};
    };
    const preview = p.locator('.saved-drag-preview');
    const indicator = p.locator('.saved-drop-indicator');
    const near = (actual, expected) => assert(Math.abs(actual - expected) < 1, `${actual} != ${expected}`);
    await check('edit keeps order and survives page reload', async () => {
      await p.locator('.saved-item').nth(1).hover();
      await p.locator('.saved-item').nth(1).locator('.edit').click();
      await p.fill('#f-name', 'Edited NAS 02'); await p.fill('#f-host', '198.51.100.2');
      await p.fill('#f-port', '2222'); await p.click('#conn-submit');
      await p.waitForFunction(() => document.querySelectorAll('.saved-item .name')[1]?.textContent === 'Edited NAS 02');
      assert.equal(f.saved[1].host, '198.51.100.2');
      await p.reload(); await p.locator('.saved-item').nth(39).waitFor({state:'attached'});
      assert.equal((await names())[1], 'Edited NAS 02');
    });
    await check('dragged card follows the grab point across themes without intercepting input', async () => {
      const originalTheme = await p.locator('#theme-select').inputValue();
      const prior = await names(), beforeCreates = creates().length;
      for (const theme of new Set([originalTheme, 'light', 'carbonfox'])) {
        await p.selectOption('#theme-select', theme);
        const start = await startDrag(0, theme === originalTheme ? '.drag-grip' : '.name');
        assert.equal(await preview.count(), 1, 'active drag must display a moving card');
        const initial = await preview.boundingBox();
        near(initial.x, start.original.x + 8); near(initial.y, start.original.y + 8);
        near(initial.width, start.original.width); near(initial.height, start.original.height);
        assert.equal(await preview.evaluate(el => el.inert && el.getAttribute('aria-hidden') === 'true' &&
          getComputedStyle(el).pointerEvents === 'none'), true);
        assert.equal(await p.locator('.saved-item').count(), 40, 'preview is not another saved connection');
        await p.mouse.move(start.x + 45, start.y + 68, {steps:4});
        const moved = await preview.boundingBox();
        near(moved.x - initial.x, 45); near(moved.y - initial.y, 68);
        assert.equal(await p.evaluate(({x,y}) => !!document.elementFromPoint(x,y)?.closest('.saved-drag-preview'),
          {x:start.x + 45,y:start.y + 68}), false);
        await p.screenshot({path:path.join(output,`drag-preview-${theme}.png`)});
        await p.keyboard.press('Escape'); await p.mouse.up();
        assert.equal(await preview.count(), 0);
        assert.equal(await indicator.count(), 0);
      }
      await p.selectOption('#theme-select', originalTheme);
      assert.deepEqual(await names(), prior); assert.equal(creates().length, beforeCreates);
    });
    await check('drag supports wheel down and up without opening connection', async () => {
      const beforeCreates = creates().length;
      await startDrag(0);
      const bounds = await list.boundingBox();
      await p.mouse.move(bounds.x + 90, bounds.y + bounds.height / 2);
      const floating = await preview.boundingBox();
      const before = await list.evaluate(el => el.scrollTop);
      await p.mouse.wheel(0, 900);
      await p.waitForFunction(value => document.getElementById('saved-list').scrollTop > value + 300, before);
      const down = await list.evaluate(el => el.scrollTop);
      await p.mouse.wheel(0, -200);
      await p.waitForFunction(value => document.getElementById('saved-list').scrollTop < value - 50, down);
      const afterWheel = await preview.boundingBox();
      near(afterWheel.x, floating.x); near(afterWheel.y, floating.y);
      await p.screenshot({path:path.join(output,'drag-preview-wheel.png')});
      const marker = p.locator('#saved-list .drop-before,#saved-list .drop-after');
      await marker.waitFor();
      const target = await marker.evaluate(el => ({name:el.querySelector('.name').textContent, before:el.classList.contains('drop-before')}));
      assert.equal(await indicator.locator('.saved-drop-name').textContent(), target.name);
      assert.equal(await indicator.locator('.saved-drop-side').textContent(), target.before ? '上方' : '下方');
      const targetIndex = f.saved.findIndex(c => c.name === target.name);
      await p.mouse.up();
      await p.waitForFunction(() => !document.body.classList.contains('saved-reordering'));
      assert.equal(await preview.count(), 0);
      assert.equal(await indicator.count(), 0);
      await p.waitForTimeout(500);
      const result = await names();
      assert.equal(result[targetIndex - 1 + (target.before ? 0 : 1)], 'NAS 01');
      assert.equal(creates().length, beforeCreates);
      assert(puts().length >= 1, JSON.stringify({errors:f.evidence.pageErrors,requests:f.evidence.requests.slice(-5),result}));
      await p.reload(); await p.locator('.saved-item').nth(39).waitFor({state:'attached'});
      assert.deepEqual(await names(), result);
    });
    await check('edge auto-scroll and Escape cancel restore interaction', async () => {
      const prior = await names(), priorPuts = puts().length;
      await startDrag(0);
      const bounds = await list.boundingBox();
      await p.mouse.move(bounds.x + 80, bounds.y + bounds.height - 5);
      const before = await list.evaluate(el => el.scrollTop);
      await p.waitForFunction(n => document.getElementById('saved-list').scrollTop > n + 30, before);
      await p.keyboard.press('Escape'); await p.mouse.up();
      assert.equal(await p.locator('body.saved-reordering').count(), 0);
      assert.equal(await preview.count(), 0);
      assert.equal(await indicator.count(), 0);
      assert.deepEqual(await names(), prior); assert.equal(puts().length, priorPuts);
    });
    await check('interrupted drag removes its moving card and never persists a drop', async () => {
      const prior = await names(), priorPuts = puts().length, beforeCreates = creates().length;
      for (const reason of ['blur', 'pointercancel', 'lostcapture', 'render']) {
        await startDrag(0);
        assert.equal(await preview.count(), 1);
        await p.evaluate(reason => {
          if (reason === 'blur') window.dispatchEvent(new Event('blur'));
          else if (reason === 'pointercancel') document.dispatchEvent(new PointerEvent('pointercancel'));
          else if (reason === 'lostcapture') {
            const list = document.getElementById('saved-list');
            list.releasePointerCapture(1);
          } else document.getElementById('saved-filter').dispatchEvent(new Event('input'));
        }, reason);
        await p.mouse.move(250, 380);
        await preview.waitFor({state:'detached'});
        assert.equal(await indicator.count(), 0);
        await p.mouse.up();
        assert.equal(await p.locator('body.saved-reordering').count(), 0);
        assert.equal(await p.locator('#saved-list .dragging,#saved-list .drop-before,#saved-list .drop-after').count(), 0);
      }
      assert.deepEqual(await names(), prior); assert.equal(puts().length, priorPuts);
      assert.equal(creates().length, beforeCreates);
    });
    await check('filter reorder preserves hidden connections', async () => {
      await p.fill('#saved-filter', 'NAS 1');
      await startDrag(0);
      const box = await p.locator('.saved-item').nth(2).boundingBox();
      await p.mouse.move(box.x + 70, box.y + box.height - 5);
      await p.mouse.up(); await p.waitForTimeout(120);
      assert.equal(f.saved.length, 40); assert.equal(new Set(f.saved.map(c => c.host)).size, 40);
      await p.fill('#saved-filter', '');
    });
    await check('upper and lower drop hints match the actual persisted insertion position', async () => {
      for (const side of ['before', 'after']) {
        const original = await names(), sourceName = original[0], targetName = original[2];
        await startDrag(0);
        const box = await p.locator('#saved-list .saved-item').nth(2).boundingBox();
        await p.mouse.move(box.x + 90, box.y + box.height * (side === 'before' ? .25 : .75));
        await indicator.waitFor({state:'visible'});
        assert.equal(await indicator.getAttribute('data-side'), side);
        assert.equal(await indicator.locator('.saved-drop-name').textContent(), targetName);
        assert.equal(await indicator.locator('.saved-drop-side').textContent(), side === 'before' ? '上方' : '下方');
        const line = await indicator.boundingBox(), label = await indicator.locator('.saved-drop-label').boundingBox();
        assert(side === 'before' ? line.y < box.y : line.y > box.y + box.height,
          'insertion line must sit on the indicated edge of the target');
        assert(label.x > box.x + box.width, 'hint must not cover the target connection');
        await p.screenshot({path:path.join(output,`drop-${side}.png`)});
        // Moving outside the list hides the pending drop, then returning restores it.
        await p.mouse.move(box.x + box.width + 40, box.y + box.height / 2);
        await indicator.waitFor({state:'hidden'});
        await p.mouse.move(box.x + 90, box.y + box.height * (side === 'before' ? .25 : .75));
        await indicator.waitFor({state:'visible'});
        const save = p.waitForResponse(r => r.url().endsWith('/api/saved') && r.request().method() === 'PUT');
        await p.mouse.up(); await save;
        assert.equal(await indicator.count(), 0);
        const result = await names(), targetIndex = result.indexOf(targetName);
        assert.equal(result[targetIndex + (side === 'before' ? -1 : 1)], sourceName);
        assert.deepEqual(f.saved.map(c => c.name), result);
      }
    });
    await check('copy closes advice; failed copy keeps text; failure contains error only', async () => {
      await p.evaluate(() => {
        window.__copied = '';
        Object.defineProperty(navigator.clipboard, 'writeText', {configurable:true, value:async text => {window.__copied=text;}});
      });
      f.failNextConnect('Connection closed');
      await p.locator('.saved-item .name').first().click();
      const hint = p.locator('.toast.copyable'); await hint.waitFor();
      assert.match(await hint.innerText(), /SSH 无法连接[\s\S]*若非 22 端口请改为 22[\s\S]*取消勾选后点击应用/);
      assert.equal(await p.locator('.toast[data-title="连接失败"] .t-msg').last().innerText(), 'Connection closed');
      assert.equal(await p.locator('.toast[data-title="请检查并修改"]').count(), 0);
      await hint.getByRole('button', {name:'复制给客户'}).click();
      await hint.waitFor({state:'detached'});
      assert.match(await p.evaluate(() => window.__copied), /您好，SSH 无法连接/);
      await p.evaluate(() => {
        Object.defineProperty(navigator.clipboard, 'writeText', {configurable:true, value:async () => {throw Error('fixture-denied');}});
        document.execCommand = () => false;
        Status.sshAccessHint();
      });
      await hint.getByRole('button', {name:'复制给客户'}).click();
      await p.waitForFunction(() => document.querySelector('.t-feedback')?.textContent.includes('复制失败'));
      await p.screenshot({path:path.join(output,'support-advice.png')});
      await hint.getByRole('button', {name:'关闭排查建议'}).click();
      await p.click('#conn-cancel');
    });
    await check('edge resizing does not scroll and inner scrollbar remains usable', async () => {
      // This scenario specifically verifies the compatibility geometry path.
      await f.context.route('**/api/window/resize_start?*', r => r.fulfill({json:{ok:true,data:{queued:false}}}));
      await f.context.route('**/api/window/geometry', r => r.fulfill({json:{ok:true,data:{x:100,y:100,w:1400,h:816}}}));
      const resizes = [];
      await f.context.route('**/api/window/resize?*', r => {resizes.push(new URL(r.request().url()).searchParams); return r.fulfill({json:{ok:true}});});
      await p.click('#tab-tool');
      // A long tool panel with the real app CSS puts a native scrollbar beside the outer edge.
      await p.evaluate(() => {
        const panel = document.querySelector('#body-tool .tool-body');
        panel.innerHTML = '<div style="height:2600px">Scroll / resize fixture</div>'; panel.scrollTop = 180;
      });
      const panel = p.locator('#body-tool .tool-body');
      const box = await panel.boundingBox();
      assert(box.x + box.width <= 1400 - 8);
      const before = await panel.evaluate(el => el.scrollTop);
      const geometryResponse = p.waitForResponse(r => r.url().endsWith('/api/window/geometry'));
      await p.mouse.move(1397, 430); await p.mouse.down();
      await p.waitForFunction(() => document.body.classList.contains('resizing'));
      await geometryResponse;
      await p.evaluate(() => new Promise(requestAnimationFrame));
      await p.mouse.move(1360, 450, {steps:5}); await p.mouse.wheel(0, 500);
      await p.mouse.up();
      for (let n=0; n<100 && !resizes.length; n++) await p.waitForTimeout(20);
      assert(resizes.some(q => q.get('dir') === 'e' && Number(q.get('w')) < 1400));
      assert.equal(await panel.evaluate(el => el.scrollTop), before);
      await p.waitForLoadState('networkidle');
      const count = resizes.length;
      await p.mouse.move(box.x + box.width - 4, box.y + 40);
      await p.mouse.down(); await p.mouse.move(box.x + box.width - 4, box.y + 95, {steps:5}); await p.mouse.up();
      await p.waitForLoadState('networkidle');
      assert.equal(resizes.length, count, 'scrollbar must not start window resize');
      await p.mouse.move(box.x + 50, box.y + 140); await p.mouse.wheel(0, 350);
      await p.waitForFunction(n => document.querySelector('#body-tool .tool-body').scrollTop > n, before);
      assert.equal(await p.locator('body.resizing').count(), 0);
    });
    await check('release before geometry response cannot resize later', async () => {
      let release;
      await f.context.route('**/api/window/geometry', r => new Promise(resolve => {release = async () => {
        await r.fulfill({json:{ok:true,data:{x:100,y:100,w:1400,h:816}}}); resolve();
      };}));
      let count = 0;
      await f.context.route('**/api/window/resize?*', r => {count++;return r.fulfill({json:{ok:true}});});
      await p.mouse.move(1397, 420); await p.mouse.down();
      for (let n=0; n<100 && !release; n++) await p.waitForTimeout(20);
      assert.equal(typeof release, 'function');
      await p.mouse.up();
      await release(); await p.waitForTimeout(80);
      assert.equal(count, 0); assert.equal(await p.locator('body.resizing').count(), 0);
    });
    assert.deepEqual(f.evidence.pageErrors, []);
    report.passed = true;
  } finally {
    fs.writeFileSync(path.join(output,'connection-interactions.json'),JSON.stringify(report,null,2));
    if (f) { if (!report.passed) await f.page.screenshot({path:path.join(output,'failure.png')}); await f.close(); } await browser.close();
  }
})().catch(error => {console.error(error);process.exitCode=1;});
