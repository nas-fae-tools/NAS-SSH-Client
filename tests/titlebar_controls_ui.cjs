'use strict';
// Real Chromium default focus/keyboard actions and shipped xterm; only native/NAS APIs are fixtures.
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harnessPath, module);
h.filename = harnessPath; h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,selectSession,waitUntil,setBrowser:b=>browser=b};'), harnessPath);
const { fixture, chromium, output, selectSession, waitUntil, setBrowser } = h.exports;
const report = { scenarios: [], failures: [] };
const calls = p => p.evaluate(() => window.__uiBridgeCalls.filter(c => c.method === 'window_toggle_maximize').length);
let browser;
async function check(name, callback, options = {empty: true}) {
  let f;
  try {
    f = await fixture(options);
    await f.page.locator('#tb-max').waitFor();
    await callback(f);
    assert.deepEqual(f.evidence.pageErrors, []);
    assert.deepEqual(f.evidence.violations, []);
    report.scenarios.push({name, passed: true});
    console.log('PASS', name);
  } catch (e) {
    report.scenarios.push({name, passed: false, error: e.stack});
    report.failures.push(name);
    if (f) await f.page.screenshot({path: path.join(output, name + '-failure.png')}).catch(() => {});
    console.error('FAIL', name, e.message);
  } finally { if (f) await f.close(); }
}
(async () => {
  fs.mkdirSync(output, {recursive: true});
  browser = await chromium.launch({headless: true, executablePath: process.env.EDGE_PATH});
  setBrowser(browser);
  try {
    await check('caption-icons-themes-and-reduced-motion', async ({page:p}) => {
      for(const theme of ['light','dark','carbonfox','kanagawa','rosepine','edge','obsidian','porcelain','linen','mist','sage']) {
        await p.selectOption('#theme-select',theme);
        await p.setViewportSize({width:900,height:600});
        const buttons=await p.locator('.titlebar-actions').boundingBox();
        assert(buttons.x>=0&&buttons.x+buttons.width<=900);
        for(const [state,title] of [[false,'最大化'],[true,'还原']]){
          await p.evaluate(state=>window.__setMaxIcon(state),state);
          assert.equal(await p.locator('#tb-max').getAttribute('aria-label'),title);
          assert.equal(await p.locator('#tb-max').getAttribute('aria-pressed'),String(state));
          const iconSelector=state?'.tb-icon-restore':'.tb-icon-max';
          await p.waitForFunction(selector=>getComputedStyle(document.querySelector(selector)).opacity==='1',iconSelector);
          assert.equal(await p.locator(iconSelector).evaluate(el=>getComputedStyle(el).opacity),'1');
        }
        await p.locator('#tb-close').hover();
        await p.waitForFunction(()=>getComputedStyle(document.getElementById('tb-close')).backgroundColor==='rgb(196, 43, 28)');
        assert.equal(await p.locator('#tb-close').evaluate(el=>getComputedStyle(el).backgroundColor),'rgb(196, 43, 28)');
        if(['light','dark'].includes(theme))await p.locator('.titlebar').screenshot({path:path.join(output,'caption-'+theme+'.png')});
      }
      await p.emulateMedia({reducedMotion:'reduce'});
      assert.equal(await p.locator('#tb-max svg').first().evaluate(el=>getComputedStyle(el).transitionDuration),'0s');
      await p.setViewportSize({width:1400,height:900});await p.selectOption('#theme-select','light');
      await p.mouse.move(600,200);await p.evaluate(()=>window.__setMaxIcon(false));
      await p.screenshot({path:path.join(output,'window-controls-overview.png')});
    });
    await check('mouse-click-does-not-arm-enter', async ({page: p}) => {
      await p.locator('#tb-max').click();
      assert.equal(await calls(p), 1);
      assert.notEqual(await p.evaluate(() => document.activeElement.id), 'tb-max');
      for (let i = 0; i < 5; i++) await p.keyboard.press('Enter');
      assert.equal(await calls(p), 1);
    });
    await check('terminal-keeps-enter-after-maximize', async f => {
      const p = f.page;
      await selectSession(p);
      await p.waitForFunction(() => TermMgr.attach('fixture-a').receivedData);
      await p.locator('#term-host .xterm:visible').click();
      await p.keyboard.type('echo focus');
      const count = f.evidence.inputs.filter(v => v.data === '\r').length;
      await p.locator('#tb-max').click();
      assert.equal(await p.evaluate(() => document.activeElement.classList.contains('xterm-helper-textarea')), true);
      for (let i = 0; i < 5; i++) await p.keyboard.press('Enter');
      await waitUntil(() => f.evidence.inputs.filter(v => v.data === '\r').length === count + 5, 'Enter stays in active terminal');
      assert.equal(await calls(p), 1);
      assert.equal(await p.evaluate(() => window.__currentSid), 'fixture-a');
    }, {});
    await check('form-keeps-focus-and-caret', async ({page: p}) => {
      await p.locator('#btn-new').click();
      await p.locator('#f-name').fill('focus');
      await p.locator('#tb-max').click();
      assert.equal(await p.evaluate(() => document.activeElement.id), 'f-name');
      await p.keyboard.type('-kept');
      assert.equal(await p.locator('#f-name').inputValue(), 'focus-kept');
    });
    await check('button-double-click-is-one-toggle', async ({page: p}) => {
      await p.locator('#tb-max').dblclick();
      assert.equal(await calls(p), 1);
    });
    await check('pending-toggle-is-not-queued', async ({page: p}) => {
      await p.evaluate(() => {
        window.pywebview.api.window_toggle_maximize = () => {
          window.__uiBridgeCalls.push({method: 'window_toggle_maximize'});
          return new Promise(resolve => { window.__releaseMax = resolve; });
        };
      });
      await p.locator('#tb-max').click();
      for (let i = 0; i < 5; i++) await p.locator('#tb-max').click();
      assert.equal(await calls(p), 1);
      await p.evaluate(() => window.__releaseMax(true));
      await p.waitForFunction(() => document.getElementById('tb-max').title === '还原');
      await p.locator('#tb-max').click();
      assert.equal(await calls(p), 2);
      await p.evaluate(() => window.__releaseMax(false));
    });
    await check('keyboard-access-and-held-key', async ({page: p}) => {
      await p.locator('#tb-min').focus();
      await p.keyboard.press('Tab');
      assert.equal(await p.evaluate(() => document.activeElement.id), 'tb-max');
      await p.keyboard.down('Enter');
      await p.keyboard.down('Enter');
      await p.keyboard.down('Enter');
      await p.keyboard.up('Enter');
      assert.equal(await calls(p), 1);
      assert.equal(await p.evaluate(() => document.activeElement.id), 'tb-max');
      await p.keyboard.press('Space');
      assert.equal(await calls(p), 2);
    });
    await check('title-double-click-still-toggles', async ({page: p}) => {
      await p.locator('.titlebar-title').dblclick();
      assert.equal(await calls(p), 1);
    });
    await check('minimize-keeps-form-focus', async ({page: p}) => {
      await p.locator('#btn-new').click();
      await p.locator('#f-name').fill('focus');
      await p.locator('#tb-min').click();
      assert.equal(await p.evaluate(() => document.activeElement.id), 'f-name');
      await p.keyboard.press('Enter');
      assert.equal(await p.evaluate(() => window.__uiBridgeCalls.filter(c => c.method === 'window_minimize').length), 1);
    });
    await check('rejected-toggle-can-be-retried', async ({page: p}) => {
      await p.evaluate(() => {
        let first = true;
        window.pywebview.api.window_toggle_maximize = async () => {
          window.__uiBridgeCalls.push({method: 'window_toggle_maximize'});
          if (first) { first = false; throw new Error('fixture-native-failure'); }
          return true;
        };
      });
      await p.locator('#tb-max').click();
      await p.locator('#tb-max').click();
      assert.equal(await calls(p), 2);
      await p.waitForFunction(() => document.getElementById('tb-max').title === '还原');
    });
  } finally {
    await browser.close();
    fs.writeFileSync(path.join(output, 'titlebar-report.json'), JSON.stringify(report, null, 2));
  }
  assert.deepEqual(report.failures, []);
})().catch(e => {console.error(e); process.exitCode = 1;});
