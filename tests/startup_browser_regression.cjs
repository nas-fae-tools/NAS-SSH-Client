'use strict';
// 从既有隔离脚本移植：执行完整真实前端，仅替换 API/原生桥接，不改业务函数或计时器。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');
const { performance } = require('node:perf_hooks');
const { parseArgs } = require('node:util');
const { values: args } = parseArgs({ options: {
  'output-dir': { type: 'string' }, url: { type: 'string' },
  'legacy-exe': { type: 'string' }, 'playwright-module': { type: 'string' },
  'browser-executable': { type: 'string' }, probe: { type: 'boolean' },
} });
const repo = path.resolve(__dirname, '..');
const output = path.resolve(args['output-dir'] || process.env.REGRESSION_OUTPUT_DIR ||
  fs.mkdtempSync(path.join(os.tmpdir(), 'ssh-startup-browser-')));
const hash = data => crypto.createHash('sha256').update(data).digest('hex');
function discoverPlaywright() {
  const explicit = args['playwright-module'] || process.env.PLAYWRIGHT_MODULE;
  if (explicit) return { module: explicit, ...require(explicit) };
  const candidates = ['playwright'];
  // 只探测当前 Node 安装旁已有 workspace；不安装、不遍历用户目录。
  candidates.push(path.resolve(path.dirname(process.execPath), '../../workspace/node_modules/playwright'));
  for (const candidate of candidates) {
    try { return { module: require.resolve(candidate), ...require(candidate) }; }
    catch (error) { if (error.code !== 'MODULE_NOT_FOUND') throw error; }
  }
  throw new Error('缺少 Playwright；请设置 NODE_PATH 或 PLAYWRIGHT_MODULE 指向已有本地安装');
}
function browserOptions(chromium) {
  const executablePath = args['browser-executable'] || process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  const channel = !executablePath && !fs.existsSync(chromium.executablePath()) && process.platform === 'win32'
    ? 'msedge' : undefined;
  return { headless: true, ...(executablePath ? { executablePath } : channel ? { channel } : {}),
    ...(args.url ? {} : { proxy: { server: 'http://127.0.0.1:9', bypass: '<-loopback>' } }),
    args: [...(args.url ? ['--no-proxy-server'] : []), '--disable-background-networking', '--disable-component-update', '--disable-sync',
      '--no-first-run', '--disable-quic', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      '--disable-features=MediaRouter,OptimizationHints,AutofillServerCommunication'] };
}
const report = { startedAt: new Date().toISOString(), node: process.version,
  scope: args.url ? '真实 aiohttp UpdateRuntime/UpdateClient 与完整前端；临时测试签名源' : '完整前端与隔离 mock API',
  timing: '真实墙钟：3 秒 pending 延迟、1.5 秒 checking；不替换 fetch、计时器或业务函数',
  scenarios: [], skipped: [], failures: [] };
let browser;
async function scenario(mode, root) {
  const integrated = mode === 'integration';
  const old = mode === 'compatible' || mode === 'legacy';
  const current = mode === 'legacy' ? '2.14' : '2.15.1';
  const origin = integrated ? new URL(args.url).origin : 'http://127.0.0.1:18765';
  assert.equal(new URL(origin).hostname, '127.0.0.1', '只允许 loopback fixture');
  const s = { mode, statusGets: [], transitions: [], requests: [], staticFiles: [], pageErrors: [],
    consoleErrors: [], violations: [], downloads: 0, bridges: [], domEvents: [], passed: false };
  report.scenarios.push(s);
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 }, locale: 'zh-CN',
    serviceWorkers: 'block', acceptDownloads: false, offline: !integrated });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  const start = performance.now();
  const elapsed = () => Math.round(performance.now() - start);
  let firstAt;
  let state = { state: 'idle', busy: false, available: false, current, version: '', token: 'fixture-only',
    auto_check_enabled: true, source: 'loopback fixture', notes: '', message: '尚未检查更新',
    blockers: [], progress: 0, ...(old ? {} : { startup_check: 'pending' }) };
  const timers = [];
  const transition = value => {
    state = { ...state, ...value };
    s.transitions.push({ atMs: elapsed(), state: { ...state } });
  };
  const done = () => transition({ state: 'available', busy: false, available: true, version: '2.16',
    notes: '隔离测试更新说明；不下载安装', ...(old ? {} : { startup_check: 'done' }) });
  page.on('pageerror', e => s.pageErrors.push(e.stack || e.message));
  page.on('console', msg => { if (msg.type() === 'error') s.consoleErrors.push(msg.text()); });
  page.on('download', async download => { s.downloads++; await download.cancel(); });
  await context.routeWebSocket('**/*', socket => { s.violations.push('禁止 WebSocket: ' + socket.url()); socket.close(); });
  await context.addInitScript(() => {
    window.__startupEvidence = { shows: 0, events: [], bridges: [] };
    const record = (method, value) => { window.__startupEvidence.bridges.push({ method, value }); return true; };
    window.pywebview = { api: {
      set_theme: async value => record('set_theme', value),
      save_ui_state: async value => record('save_ui_state', value),
      confirm_update: async () => { record('confirm_update'); return false; },
    } };
    document.addEventListener('DOMContentLoaded', () => {
      const modal = document.getElementById('update-notice-modal');
      let visible = modal.classList.contains('show');
      new MutationObserver(() => {
        const next = modal.classList.contains('show');
        if (next && !visible) window.__startupEvidence.shows++;
        visible = next;
        window.__startupEvidence.events.push({ atMs: performance.now(), visible });
      }).observe(modal, { attributes: true, attributeFilter: ['class'] });
    });
  });
  await context.route('**/*', async route => {
    const req = route.request();
    const url = new URL(req.url());
    s.requests.push({ atMs: elapsed(), method: req.method(), url: url.href });
    if (url.origin !== origin || req.method() !== 'GET' ||
        /\/api\/update\/(download|apply)|\.(exe|msi|zip)(?:\?|$)/i.test(url.href)) {
      s.violations.push(req.method() + ' ' + url.href);
      return route.abort('blockedbyclient');
    }
    if (integrated) {
      const allowed = ['/', '/favicon.ico', '/api/health', '/api/version', '/api/saved', '/api/sessions', '/api/update/status', '/api/termsnap/list'];
      if (!allowed.includes(url.pathname) && !url.pathname.startsWith('/static/')) {
        s.violations.push('未知路由: ' + url.pathname); return route.abort('blockedbyclient');
      }
      return route.continue();
    }
    if (url.pathname.startsWith('/api/')) {
      let data;
      switch (url.pathname) {
        case '/api/health': data = { status: 'ok' }; break;
        case '/api/version': data = { short: current, full: current }; break;
        case '/api/sessions': case '/api/saved': data = []; break;
        case '/api/termsnap/list': data = {hosts:[]}; break;
        case '/api/update/status':
          if (firstAt === undefined) {
            firstAt = performance.now();
            s.transitions.push({ atMs: elapsed(), state: { ...state } });
            timers.push(setTimeout(() => {
              if (mode === 'checking') {
                transition({ startup_check: 'checking', state: 'checking', busy: true });
                timers.push(setTimeout(done, 1500));
              } else done();
            }, 3000));
          }
          data = { ...state }; break;
        default: s.violations.push('未知 API: ' + url.pathname); return route.abort('blockedbyclient');
      }
      return route.fulfill({ json: { ok: true, data } });
    }
    if (url.pathname === '/favicon.ico') return route.fulfill({ status: 204, body: '' });
    const rel = url.pathname === '/' ? 'index.html' : decodeURIComponent(url.pathname.replace(/^\/static\//, ''));
    const filename = path.resolve(root, rel);
    if (!filename.startsWith(root + path.sep) || !fs.existsSync(filename) || !fs.statSync(filename).isFile()) {
      s.violations.push('缺少资源: ' + rel); return route.abort('blockedbyclient');
    }
    let body = fs.readFileSync(filename);
    s.staticFiles.push({ path: rel, sha256: hash(body) });
    if (rel === 'index.html') body = Buffer.from(body.toString('utf8').replace('__THEME__', 'dark').replace('__SETTINGS__', '{}'));
    return route.fulfill({ body, contentType: { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
      '.css': 'text/css; charset=utf-8' }[path.extname(filename)] || 'application/octet-stream' });
  });
  // 只观察真实响应，不替换浏览器 fetch 或集成后端 status。
  const responseJobs = [];
  page.on('response', response => {
    const url = new URL(response.url());
    if (url.pathname === '/api/update/status') {
      const atMs = elapsed();
      responseJobs.push(response.json().then(body => {
        assert.equal(body.ok, true);
        s.statusGets.push({ atMs, response: body.data });
      }).catch(error => s.pageErrors.push('状态响应读取失败: ' + error.message)));
    } else if (integrated && (url.pathname === '/' || url.pathname.startsWith('/static/'))) {
      responseJobs.push(response.body().then(body => s.staticFiles.push({
        path: url.pathname === '/' ? 'index.html' : url.pathname.slice('/static/'.length), sha256: hash(body) }))
        .catch(error => s.pageErrors.push('资源响应读取失败: ' + error.message)));
    }
  });
  try {
    await page.goto(origin + '/', { waitUntil: 'load' });
    await page.waitForFunction(() => document.getElementById('theme-select')?.dataset.bound === '1');
    const deadline = performance.now() + 8000;
    while (!s.statusGets.length && performance.now() < deadline) await page.waitForTimeout(50);
    assert.ok(s.statusGets.length, '必须收到首次状态 GET');
    assert.equal(s.statusGets[0].response.state, 'idle');
    assert.equal(await page.locator('#update-notice-modal').isVisible(), false);
    if (old) {
      assert.equal('startup_check' in s.statusGets[0].response, false);
      await page.waitForTimeout(Math.max(0, firstAt + 5200 - performance.now()));
      assert.equal(state.available, true);
      assert.equal(s.statusGets.length, 1, '旧协议 idle 后不猜测启动任务');
      assert.equal(await page.locator('#update-notice-modal').isVisible(), false);
      await page.screenshot({ path: path.join(output, mode + '-no-popup.png'), fullPage: true });
      await page.click('#btn-settings');
      // 当前前端默认打开布局页；归档的旧版前端仍在单页中显示更新按钮。
      if (mode === 'compatible') {
        assert.equal(await page.locator('#settings-layout').isVisible(), true);
        assert.equal(await page.locator('#update-download').isVisible(), false);
        await page.click('#settings-modal [data-section="updates"]');
        assert.equal(await page.locator('#settings-updates').isVisible(), true);
      }
      await page.waitForFunction(() => document.getElementById('update-status').textContent.includes('v2.16'));
      await Promise.all(responseJobs);
      assert.equal(s.statusGets.length, 2);
      assert.equal(s.statusGets[1].response.available, true);
      assert.equal(await page.locator('#update-download').isVisible(), true);
      await page.screenshot({ path: path.join(output, mode + '-settings-available.png'), fullPage: true });
    } else {
      assert.equal(s.statusGets[0].response.startup_check, 'pending');
      await page.locator('#update-notice-modal.show').waitFor({ state: 'visible' });
      await Promise.all(responseJobs);
      assert.equal(await page.locator('#update-notice-current').textContent(), 'v2.15.1');
      assert.equal(await page.locator('#update-notice-version').textContent(), 'v2.16');
      assert.equal(s.statusGets.at(-1).response.startup_check, 'done');
      assert.equal(s.statusGets.at(-1).response.busy, false);
      assert.equal(s.statusGets.at(-1).response.available, true);
      if (mode !== 'direct') assert.ok(s.statusGets.some(x => x.response.startup_check === 'checking' && x.response.busy));
      assert.ok(s.statusGets.find(x => x.response.startup_check !== 'pending').atMs - s.statusGets[0].atMs >= 2800,
        '必须经过真实约 3 秒启动延迟');
      const count = s.statusGets.length;
      await page.screenshot({ path: path.join(output, mode + '-popup.png'), fullPage: true });
      await page.click('#update-notice-later');
      await page.waitForTimeout(3500);
      await Promise.all(responseJobs);
      s.terminalQuiet = { before: count, after: s.statusGets.length, waitMs: 3500 };
      assert.equal(s.statusGets.length, count, 'done 后必须停止状态 GET');
      assert.equal(await page.locator('#update-notice-modal').isVisible(), false);
    }
    const evidence = await page.evaluate(() => window.__startupEvidence);
    s.domEvents = evidence.events; s.bridges = evidence.bridges; s.shows = evidence.shows;
    assert.equal(s.shows, old ? 0 : 1, '同会话只弹一次');
    assert.equal(s.bridges.some(x => x.method === 'confirm_update'), false);
    assert.equal(s.downloads, 0);
    assert.deepEqual(s.violations, []);
    assert.deepEqual(s.pageErrors, []);
    assert.deepEqual(s.consoleErrors, []);
    const files = s.staticFiles.map(x => x.path);
    for (const file of ['index.html', 'js/app.js', 'js/terminal.js', 'js/device.js', mode === 'legacy' ? 'js/sftp.js' : 'js/files.js', 'js/tool.js',
      'js/status.js', 'vendor/xterm/xterm.js', 'vendor/xterm/xterm-addon-fit.js', 'vendor/xterm/xterm.css', 'css/style.css']) {
      assert.ok(files.includes(file), '必须加载完整前端: ' + file);
      if (integrated && file !== 'index.html') {
        assert.equal(s.staticFiles.find(x => x.path === file).sha256, hash(fs.readFileSync(path.join(root, file))));
      }
    }
    s.passed = true;
  } catch (error) {
    s.error = error.stack || String(error);
    await page.screenshot({ path: path.join(output, mode + '-failure.png'), fullPage: true }).catch(() => {});
    throw error;
  } finally {
    timers.forEach(clearTimeout);
    await Promise.allSettled(responseJobs);
    await context.close();
  }
}
(async () => {
  fs.mkdirSync(output, { recursive: true });
  const watchdog = setTimeout(() => {
    report.failures.push('浏览器回归超时');
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(report, null, 2));
    (browser ? browser.close() : Promise.resolve()).finally(() => process.exit(1));
  }, 90000);
  try {
    const pw = discoverPlaywright();
    report.playwrightModule = pw.module;
    browser = await pw.chromium.launch(browserOptions(pw.chromium));
    report.browserVersion = browser.version();
    if (!args.probe) {
      const root = path.join(repo, 'source/public');
      if (args.url) await scenario('integration', root);
      else {
        for (const mode of ['checking', 'direct', 'compatible']) await scenario(mode, root);
        if (args['legacy-exe']) {
          const legacyRoot = path.join(output, 'legacy-static');
          execFileSync(process.env.PYTHON || 'python', ['-B', path.join(__dirname, 'test_startup_frontend_integration.py'),
            '--extract-legacy-exe', args['legacy-exe'], '--output-dir', legacyRoot], { stdio: 'pipe', timeout: 30000 });
          await scenario('legacy', legacyRoot);
        } else report.skipped.push({ name: '真实 2.14 归档前端', reason: '未传 --legacy-exe；compatible 仅验证当前前端的旧协议兼容行为' });
      }
    }
    report.passed = true;
  } catch (error) {
    report.passed = false; report.failures.push(error.stack || String(error)); process.exitCode = 1;
  } finally {
    try { if (browser) await browser.close(); }
    finally {
      clearTimeout(watchdog);
      report.finishedAt = new Date().toISOString();
      fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(report, null, 2));
      console.log(JSON.stringify({ passed: report.passed, scenarios: report.scenarios.map(s => ({ mode: s.mode, passed: s.passed })),
        skipped: report.skipped, failures: report.failures, output }, null, 2));
    }
  }
})();
