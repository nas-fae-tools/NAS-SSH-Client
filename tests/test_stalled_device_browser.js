'use strict';
// Real HTTP/1.1 sockets and the shipped DeviceInfo module; no fetch/route mocks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { test } = require('node:test');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const publicRoot = process.env.STALLED_TEST_PUBLIC_ROOT || path.join(__dirname, '../source/public');

test('stalled device requests cannot exhaust browser connections or block session controls', async t => {
  const pending = new Set(), sockets = new Set(), requests = [], errors = [];
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    requests.push({ path: url.pathname, sid: url.searchParams.get('sid') });
    res.setHeader('Content-Type', 'application/json; charset=utf-8');
    if (url.pathname === '/') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      return res.end('<!doctype html><body><div id="body-device"><div id="device-info"></div>' +
        '<button id="device-refresh">刷新</button></div><script src="/device.js"></script>');
    }
    if (url.pathname === '/device.js') {
      res.setHeader('Content-Type', 'text/javascript; charset=utf-8');
      return res.end(fs.readFileSync(path.join(publicRoot, 'js/device.js')));
    }
    if (url.pathname === '/api/device/info') {
      const sid = url.searchParams.get('sid');
      if (sid === 'stalled') {
        pending.add(res);
        res.on('close', () => pending.delete(res));
        return;
      }
      return res.end(JSON.stringify({ ok: true, data: sid === 'light' ? { lightMode: true } : { model: 'responsive-device' } }));
    }
    return res.end(JSON.stringify({ ok: true }));
  });
  server.on('connection', socket => { sockets.add(socket); socket.on('close', () => sockets.delete(socket)); });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({ headless: true,
    ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH } : {}),
    args: ['--no-proxy-server', '--disable-background-networking', '--disable-component-update', '--disable-quic'] });
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const page = await context.newPage();
  page.on('pageerror', error => errors.push(error.message));
  const origin = `http://127.0.0.1:${server.address().port}`;
  await context.route('**/*', route => new URL(route.request().url()).origin === origin
    ? route.continue() : route.abort('blockedbyclient'));
  // Routing disables browser cache but these requests continue over real sockets.
  const waitUntil = async predicate => {
    const end = Date.now() + 3000;
    while (!predicate()) {
      assert.ok(Date.now() < end, 'Timed out waiting for actual HTTP state');
      await new Promise(resolve => setTimeout(resolve, 10));
    }
  };
  const release = () => { for (const res of pending) res.end(JSON.stringify({ ok: true, data: { model: 'late-old-device' } })); };
  try {
    await page.goto(origin);
    await t.test('six held HTTP requests reproduce queued stop/close controls', async () => {
      await page.evaluate(() => { window.rawRequests = Array.from({ length: 6 }, () => fetch('/api/device/info?sid=stalled')); });
      await waitUntil(() => pending.size === 6);
      await page.evaluate(() => { window.controlDone = false; window.control = fetch('/api/sessions/test/stop', { method: 'POST' }).then(() => { window.controlDone = true; }); });
      await new Promise(resolve => setTimeout(resolve, 180));
      assert.equal(requests.some(r => r.path.endsWith('/stop')), false, 'Control remains queued behind six stalled requests');
      assert.equal(await page.evaluate(() => window.controlDone), false);
      release();
      await page.evaluate(() => Promise.all([...window.rawRequests, window.control]));
      await waitUntil(() => pending.size === 0);
    });
    await t.test('twenty refresh clicks retain one socket and leave controls responsive', async () => {
      const before = requests.filter(r => r.path === '/api/device/info').length;
      await page.evaluate(() => {
        DeviceInfo.setSid('stalled', 'connected');
        for (let index = 0; index < 20; index++) DeviceInfo.refresh();
      });
      await waitUntil(() => pending.size === 1);
      assert.equal(requests.filter(r => r.path === '/api/device/info').length - before, 1);
      await page.evaluate(async () => {
        const response = await fetch('/api/sessions/fixed/stop', { method: 'POST' });
        if (!response.ok) throw new Error('Stop request failed');
        // As in app.js, a status event belongs to a specific SSH session.
        DeviceInfo.setSessionStatus('closed', 'other-device');
      });
      assert.equal(pending.size, 1);
      await page.evaluate(() => DeviceInfo.setSessionStatus('closed', 'stalled'));
      await waitUntil(() => pending.size === 0);
      assert.ok(requests.some(r => r.path === '/api/sessions/fixed/stop'));
    });
    await t.test('switching sessions aborts the old socket and refreshes the selected device', async () => {
      await page.evaluate(() => DeviceInfo.setSid('stalled', 'connected'));
      await waitUntil(() => pending.size === 1);
      await page.evaluate(() => DeviceInfo.setSid('responsive', 'connected'));
      await page.waitForFunction(() => document.getElementById('device-info').textContent.includes('responsive-device'));
      await waitUntil(() => pending.size === 0);
    });
    await t.test('whole-request timeout frees the socket and manual refresh recovers', async () => {
      await page.clock.install();
      await page.evaluate(() => DeviceInfo.setSid('stalled', 'connected'));
      await waitUntil(() => pending.size === 1);
      await page.evaluate(() => DeviceInfo.stopAutoRefresh());
      await page.clock.fastForward(40001);
      await page.waitForFunction(() => document.getElementById('device-info').textContent.includes('刷新失败'));
      await waitUntil(() => pending.size === 0);
      await page.evaluate(() => DeviceInfo.setSid('light', 'connected'));
      await page.waitForFunction(() => document.getElementById('device-info').textContent.includes('轻量连接仅提供终端'));
      await page.clock.fastForward(60000);
      assert.equal(requests.filter(r => r.sid === 'light').length, 1, 'Light connections stop auto sampling');
    });
    assert.deepEqual(errors, []);
  } finally {
    release();
    await context.close();
    await browser.close();
    for (const socket of sockets) socket.destroy();
    await new Promise(resolve => server.close(resolve));
  }
});
