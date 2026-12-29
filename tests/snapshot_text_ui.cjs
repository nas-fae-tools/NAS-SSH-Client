'use strict';
// Real shipped frontend/xterm, isolated NAS and native bridge from the shared UI fixture.
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harnessPath, module); h.filename = harnessPath; h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath, 'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports = { fixture, chromium, output, setBrowser: b => browser=b };'), harnessPath);
const { fixture, chromium, output, setBrowser } = h.exports;
const report = { checks: [], errors: [] };
const pause = ms => new Promise(r => setTimeout(r, ms));
const rows = Array.from({length: 2405}, (_, i) => `line ${i+1} recorded output`);
rows[99] = 'ERROR first ERROR second';
rows[100] = '中文 😀错误 错误';
rows[101] = '<img src=x onload="window.badLog=true"> & literal <script>';
rows[102] = 'wrap '.repeat(150) + 'WRAPPED_HIT';
rows[110] = '[SSH 连接中断 · 2026-11-13 20:10:00 · root@192.0.2.22:22]';
rows[111] = '[SSH 重新连接 · 2026-11-13 20:11:00 · root@192.0.2.22:22 → root@192.0.2.99:2222]';
rows[1400] = 'ERROR across page';
rows[2300] = 'LAST_RESULT';
const bRows = ['record B beta beta', 'other file'];
const aKey = '__snap__audit-12345678/a.snap', bKey = '__snap__audit-12345678/b.snap';

async function main() {
  fs.mkdirSync(output, {recursive: true});
  const browser = await chromium.launch({headless: true, executablePath: process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
  setBrowser(browser); let f;
  const check = async (name, fn) => { await fn(); report.checks.push(name); console.log('PASS ' + name); };
  try {
    f = await fixture(); const p = f.page;
    const requests = [], nppCalls = [];
    let failNpp = false;
    await f.context.route('**/api/termsnap/**', async route => {
      const u = new URL(route.request().url()), name = u.searchParams.get('name');
      const lines = name === 'b.snap' ? bRows : rows;
      requests.push(u.pathname + u.search);
      const reply = data => route.fulfill({json: {ok: true, data}}).catch(() => {});
      if (u.pathname.endsWith('/list')) return reply({hosts: []});
      if (u.pathname.endsWith('/npp-open')) {
        nppCalls.push(route.request().postDataJSON());
        return failNpp ? route.fulfill({json:{ok:false,message:'未找到 Notepad++'}}) : reply({});
      }
      if (u.pathname.endsWith('/lines')) {
        const count = Number(u.searchParams.get('count')) || 1000;
        const last = Math.floor((lines.length-1)/count)*count;
        const start = u.searchParams.get('tail') ? last : Math.min(last, Number(u.searchParams.get('start')) || 0);
        assert.equal(u.searchParams.get('format'), 'text');
        return reply({lines: lines.slice(start, start+count), total_lines: lines.length, start});
      }
      if (u.pathname.endsWith('/search')) {
        const q = u.searchParams.get('q');
        if (q === 'SLOW_QUERY') await pause(650);
        const matches = []; let rx;
        try { rx = new RegExp(u.searchParams.get('regex') ? q : q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gu' + (u.searchParams.get('case') ? '' : 'i')); }
        catch { return route.fulfill({json: {ok:false, message:'正则表达式无效'}}); }
        lines.forEach((text, index) => { for (const m of text.matchAll(rx)) matches.push({line:index+1, start:m.index, end:m.index+m[0].length}); });
        return reply({matches, match_total:matches.length, total_lines:lines.length, limited:false});
      }
      return reply({});
    });
    await p.locator('.session-item[data-sid="fixture-a"] .name').click();
    await p.evaluate(() => { window.liveA = TermMgr.attach('fixture-a'); });
    await p.waitForFunction(() => window.liveA.receivedData);
    await p.evaluate(() => SnapMgr.open('audit-12345678', 'a.snap'));
    await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].loaded);
    const search = async (q, count) => {
      await p.locator('#snap-q').fill(q);
      if (q) await p.waitForFunction(() => { const s=SnapMgr.tabs[SnapMgr.currentKey()]; return s.searched && !s.searching && !s.loading; });
      if (count !== undefined) assert.equal(await p.evaluate(() => SnapMgr.tabs[SnapMgr.currentKey()].matchTotal), count);
    };
    const visibleMark = async () => {
      const m=await p.locator('.snap-replay:visible mark.snap-match-current').boundingBox();
      const box=await p.locator('.snap-replay:visible').boundingBox();
      assert(m && m.y >= box.y && m.y + m.height <= box.y+box.height, JSON.stringify({m,box}));
    };
    await check('opens latest page and focuses readonly view', async () => {
      assert.equal(await p.locator('.snap-replay:visible .snap-text-line').first().getAttribute('data-line'), '2001');
      assert.equal(await p.evaluate(() => document.activeElement.className), 'snap-replay');
      const before=f.evidence.inputs.length; await p.keyboard.type('NO_LIVE_INPUT');
      await pause(80); assert.equal(f.evidence.inputs.length, before);
    });
    await check('literal search highlights individual occurrences and lands on line 100', async () => {
      await search('ERROR', 3); await visibleMark();
      assert.equal(await p.locator('.snap-replay:visible mark').count(), 2);
      assert.equal(await p.locator('.snap-replay:visible mark.snap-match-current').textContent(), 'ERROR');
      assert.match(await p.locator('#snap-count').textContent(), /1 \/ 3.*100/);
    });
    await check('next occurrence on same line then cross-page then wraps', async () => {
      await p.locator('#snap-q').press('Enter');
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].matchIdx === 1);
      assert.equal(await p.locator('mark.snap-match-current').getAttribute('data-match-index'), '1');
      await p.keyboard.press('F3');
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].page === 1);
      await visibleMark();
      await p.locator('#snap-next').click();
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].page === 0);
      await visibleMark();
      await p.locator('#snap-q').press('Shift+Enter');
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].page === 1);
      await visibleMark();
    });
    await check('Chinese/emoji ranges mark exactly the keywords', async () => {
      await search('错误', 2);
      assert.deepEqual(await p.locator('.snap-replay:visible mark').allTextContents(), ['错误', '错误']);
      await visibleMark();
    });
    await check('case and regex toggles plus invalid expression recovery', async () => {
      await search('error',3);
      await p.locator('#snap-case').click();
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].searched && !SnapMgr.tabs[SnapMgr.currentKey()].searching);
      assert.match(await p.locator('#snap-count').textContent(), /无匹配/);
      await p.locator('#snap-case').click();
      await search('^ERROR'); await p.locator('#snap-regex').click();
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].matchTotal === 2);
      await search('('); assert.match(await p.locator('#snap-count').textContent(), /无效/);
      await p.locator('#snap-regex').click(); await search('ERROR',3);
    });
    const clickNpp = async () => {
      await p.locator('.snap-export-actions summary').click();
      await Promise.all([p.waitForResponse('**/api/termsnap/npp-open'),p.locator('#snap-npp').click()]);
    };
    await check('connection boundaries are distinct and searchable', async () => {
      await search('重新连接',1); await visibleMark();
      const event=p.locator('.snap-replay:visible [data-line="112"]');
      assert.match(await event.getAttribute('class'),/snap-connection-event/);
      assert.equal(await event.locator('mark').textContent(),'重新连接');
      assert.equal(await event.evaluate(el=>getComputedStyle(el).borderLeftWidth),'3px');
      await p.screenshot({path:path.join(output,'record-reconnect-marker.png')});
      await search('ERROR',3);
    });
    await check('Notepad++ opens once at the match; search navigation never reopens it', async () => {
      await clickNpp();assert.equal(nppCalls.length,1);
      assert.equal(nppCalls[0].name,'a.snap');assert.equal(nppCalls[0].line,100);
      await p.locator('#snap-next').click();await p.keyboard.press('F3');
      await p.waitForFunction(()=>SnapMgr.tabs[SnapMgr.currentKey()].page===1&&!SnapMgr.tabs[SnapMgr.currentKey()].loading);
      await p.locator('#snap-prev').click();await search('错误',2);await pause(80);
      assert.equal(nppCalls.length,1,'Search and previous/next must not call the external editor');
      assert.equal(await p.locator('#snap-npp').getAttribute('aria-pressed'),null);
      assert(!/\bon\b/.test(await p.locator('#snap-npp').getAttribute('class')));
    });
    await check('Notepad++ repeated explicit clicks and failure recovery remain one-shot', async () => {
      await clickNpp();assert.equal(nppCalls.length,2);assert.equal(nppCalls[1].line,101);
      failNpp=true;await clickNpp();assert.equal(nppCalls.length,3);
      await p.locator('#toasts').getByText('未找到 Notepad++',{exact:true}).waitFor();
      failNpp=false;await search('');await p.locator('#snap-page-next').click();
      await p.waitForFunction(()=>SnapMgr.tabs[SnapMgr.currentKey()].page===1&&!SnapMgr.tabs[SnapMgr.currentKey()].loading);
      await clickNpp();assert.equal(nppCalls.length,4);assert.equal(nppCalls[3].line,1001);
      assert(await p.locator('#snap-npp').isEnabled());
    });
    await check('Notepad++ stays inactive across refresh, modes, records and SSH switches', async () => {
      await p.locator('#snap-refresh').click();await p.waitForFunction(()=>!SnapMgr.tabs[SnapMgr.currentKey()].loading);
      await search('ERROR',3);await p.locator('#snap-case').click();await p.locator('#snap-case').click();
      await p.locator('.session-item[data-sid="fixture-a"] .name').click();
      await p.evaluate(()=>SnapMgr.open('audit-12345678','b.snap'));
      await p.waitForFunction(()=>SnapMgr.tabs[SnapMgr.currentKey()].loaded);await search('beta',2);
      await p.evaluate(k=>SnapMgr.activate(k),aKey);await search('ERROR',3);await pause(100);
      assert.equal(nppCalls.length,4,'Only explicit Notepad++ clicks may open the editor');
      await p.evaluate(k=>SnapMgr.close(k),bKey);
    });
    await check('stale query cannot replace newer result', async () => {
      await p.locator('#snap-q').fill('SLOW_QUERY'); await pause(300);
      await search('LAST_RESULT',1); await pause(700);
      assert.equal(await p.locator('#snap-q').inputValue(), 'LAST_RESULT');
      assert.match(await p.locator('#snap-count').textContent(), /2301/); await visibleMark();
    });
    await check('per-record queries, counts and positions survive tab switching', async () => {
      await p.evaluate(() => SnapMgr.open('audit-12345678','b.snap'));
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].loaded);
      assert.equal(await p.locator('#snap-q').inputValue(), '');
      await search('beta',2); await p.locator('#snap-next').click();
      await p.evaluate(k => SnapMgr.activate(k), aKey);
      assert.equal(await p.locator('#snap-q').inputValue(), 'LAST_RESULT'); await visibleMark();
      await p.evaluate(k => SnapMgr.activate(k), bKey);
      assert.match(await p.locator('#snap-count').textContent(), /2 \/ 2/);
    });
    await check('background result and closed tab cannot contaminate active record', async () => {
      await p.locator('#snap-q').fill('SLOW_QUERY'); await pause(300);
      await p.evaluate(k => SnapMgr.activate(k), aKey); await pause(700);
      assert.equal(await p.locator('#snap-q').inputValue(),'LAST_RESULT');
      await p.evaluate(k => SnapMgr.activate(k), bKey);
      await p.locator('#snap-q').fill('SLOW_QUERY'); await pause(300);
      await p.evaluate(k => SnapMgr.close(k), bKey);
      await p.evaluate(k => SnapMgr.activate(k), aKey); await pause(700);
      assert.equal(await p.locator('#snap-q').inputValue(),'LAST_RESULT');
    });
    await check('wrapped long line stays visible through resize', async () => {
      await search('WRAPPED_HIT',1); await visibleMark();
      for (const height of [650,750,900]) { await p.setViewportSize({width:1100,height}); await visibleMark(); }
      await p.locator('#snap-wrap').uncheck(); await p.keyboard.press('F3'); await visibleMark();
      await p.locator('#snap-wrap').check();
    });
    await check('log HTML is inert and selection copies text without line numbers', async () => {
      await search('onload',1);
      assert.equal(await p.locator('.snap-replay img, .snap-replay script').count(),0);
      const selection = await p.evaluate(() => {
        const line=document.querySelector('.snap-replay[style*="block"] [data-line="102"] .snap-line-content');
        const range=document.createRange(); range.selectNodeContents(line);
        const sel=getSelection(); sel.removeAllRanges(); sel.addRange(range); return sel.toString();
      });
      assert.equal(selection, rows[101]);
    });
    await check('all real SSH layers stay hidden during output and reconnect', async () => {
      for (let i=0;i<12;i++) {
        await p.locator('.session-item[data-sid="fixture-a"] .name').click();
        await p.keyboard.type('echo LIVE_INPUT'); await p.keyboard.press('Enter');
        await p.evaluate(k => SnapMgr.activate(k), aKey);
        f.writeTerminal('fixture-a', '\r\nLIVE-ONLY-OUTPUT\r\n');
        assert.equal(await p.locator('#term-host > div:visible').count(), 1);
      }
      await p.locator('.session-item[data-sid="fixture-a"] .stop').click();
      await p.locator('.session-item[data-sid="fixture-a"] .reconn').click();
      await pause(300);
      assert.equal(await p.locator('#term-host > div:visible').count(),1);
      assert.equal(await p.evaluate(() => getComputedStyle(window.liveA.div).display),'none');
      const beforeInput = f.evidence.inputs.length;
      await p.locator('.snap-replay:visible').focus(); await p.keyboard.type('READING_AFTER_RECONNECT');
      await pause(80); assert.equal(f.evidence.inputs.length, beforeInput);
      await p.locator('.session-item[data-sid="fixture-b"] .name').click();
      await p.evaluate(() => { window.liveB=TermMgr.attach('fixture-b'); });
      await p.waitForFunction(() => window.liveB.receivedData);
      await p.evaluate(k => SnapMgr.activate(k), aKey);
      f.writeTerminal('fixture-b','\r\nLIVE-B-OUTPUT\r\n'); await pause(100);
      assert.equal(await p.locator('#term-host > div:visible').count(),1);
      assert.equal(await p.evaluate(() => getComputedStyle(window.liveB.div).display),'none');
      assert(!await p.locator('.snap-replay:visible').textContent().then(t => t.includes('LIVE-')));
    });
    await check('clear query removes marks and Ctrl+F focuses find', async () => {
      await search(''); assert.equal(await p.locator('.snap-replay:visible mark').count(),0);
      await p.locator('.snap-replay:visible').focus(); await p.keyboard.press('Control+f');
      assert.equal(await p.evaluate(() => document.activeElement.id),'snap-q');
    });
    await check('SSH and recording preserve independent scroll positions across switches', async () => {
      await p.locator('.session-item[data-sid="fixture-a"] .name').click();
      f.writeTerminal('fixture-a', Array.from({length:800},(_,i)=>`\r\nSCROLL_ANCHOR_${i} recorded live output`).join(''));
      await p.waitForFunction(() => { const t=TermMgr.attach('fixture-a').term,b=t.buffer.active; return b.getLine(b.length-1)?.translateToString().includes('SCROLL_ANCHOR_799'); });
      await p.evaluate(() => TermMgr.attach('fixture-a').term.scrollToLine(100));
      const before = await p.evaluate(() => { const b=TermMgr.attach('fixture-a').term.buffer.active;return {y:b.viewportY,text:b.getLine(b.viewportY).translateToString(true)}; });
      await p.evaluate(k => SnapMgr.activate(k),aKey);
      await search('ERROR',3);
      await p.locator('#snap-page-next').click();
      await p.waitForFunction(() => SnapMgr.tabs[SnapMgr.currentKey()].page === 1 && !SnapMgr.tabs[SnapMgr.currentKey()].loading);
      await p.locator('.snap-replay:visible').evaluate(el => el.scrollTop=321);
      const replayBefore=await p.locator('.snap-replay:visible').evaluate(el=>el.scrollTop);
      for(let i=0;i<5;i++) {
        f.writeTerminal('fixture-a',`\r\nBACKGROUND_WHILE_READING_${i}`);
        await p.locator('.session-item[data-sid="fixture-a"] .name').click();
        await pause(150);
        const now=await p.evaluate(() => { const b=TermMgr.attach('fixture-a').term.buffer.active;return {y:b.viewportY,text:b.getLine(b.viewportY).translateToString(true)}; });
        assert.deepEqual(now,before,`SSH viewport moved on switch ${i}`);
        await p.evaluate(k=>SnapMgr.activate(k),aKey); await pause(100);
        assert.equal(await p.locator('.snap-replay:visible').evaluate(el=>el.scrollTop),replayBefore);
        assert.equal(await p.locator('#snap-q').inputValue(),'ERROR');
      }
      // Resizing while reading a record must not fit/reset the hidden SSH to its tail.
      await p.setViewportSize({width:900,height:700}); await pause(100);
      await p.setViewportSize({width:1100,height:900}); await pause(150);
      await p.locator('.session-item[data-sid="fixture-a"] .name').click(); await pause(150);
      assert.equal(await p.evaluate(() => { const b=TermMgr.attach('fixture-a').term.buffer.active;return b.getLine(b.viewportY).translateToString(true); }),before.text);
      await p.evaluate(() => TermMgr.attach('fixture-a').term.scrollToBottom());
      await p.evaluate(k=>SnapMgr.activate(k),aKey);
      f.writeTerminal('fixture-a','\r\nFOLLOW_TAIL_AFTER_SWITCH'); await pause(100);
      await p.locator('.session-item[data-sid="fixture-a"] .name').click(); await pause(150);
      assert(await p.evaluate(() => { const b=TermMgr.attach('fixture-a').term.buffer.active; return b.viewportY===b.baseY; }));
      await p.evaluate(k=>SnapMgr.activate(k),aKey);
      assert.equal(await p.locator('.snap-replay:visible').evaluate(el=>el.scrollTop),replayBefore);
    });
    await search('ERROR',3);
    await p.waitForFunction(() => !document.querySelector('#toasts .toast'),null,{timeout:22000});
    await p.screenshot({path:path.join(output,'record-search-v223.png')});
    await check('five storage modules open and back returns; legacy bcache routes stay unused', async () => {
      await p.locator('.session-item[data-sid="fixture-a"] .name').click();
      await p.locator('#tab-tool').click();
      assert.deepEqual(await p.locator('#tool-body .tool-module-card').evaluateAll(es=>es.map(e=>e.dataset.module)),['snapshot','btrfs','recovery','volscan','btdu','wake']);
      for(const module of ['snapshot','btrfs','recovery','volscan','btdu']) {
        await p.locator(`[data-module="${module}"]`).click();
        assert(await p.locator('#tool-back').isVisible()); await p.locator('#tool-back').click();
        assert.equal(await p.locator('#tool-body .tool-module-card').count(),6);
      }
      assert(!requests.some(s=>/\/api\/bcache\/(?!recovery(?:\?|$))/.test(s)));
    });
    report.errors=f.evidence.pageErrors; assert.deepEqual(report.errors,[]);
    report.sshInputs=f.evidence.inputs.length;
    report.notepadOpenRequests=nppCalls;
    await p.screenshot({path:path.join(output,'tools-v223.png')});
  } finally {
    if(f) await f.close(); await browser.close();
    fs.writeFileSync(path.join(output,'snapshot-text-ui.json'),JSON.stringify(report,null,2));
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});

