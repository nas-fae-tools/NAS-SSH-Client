'use strict';

// 仅用内置模块；所有更新与轮询逻辑来自真实 app.js，不连接网络或启动 GUI。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const { test } = require('node:test');

const root = path.resolve(__dirname, '..');
const appPath = path.join(root, 'source/public/js/app.js');
const source = fs.readFileSync(appPath, 'utf8').replace(/\r\n/g, '\n');
const html = fs.readFileSync(path.join(root, 'source/public/index.html'), 'utf8');

function extract(text, begin, end) {
  const start = text.indexOf(begin);
  assert.ok(start >= 0, `缺少起始 marker：${begin}`);
  assert.equal(text.indexOf(begin, start + begin.length), -1, `起始 marker 不唯一：${begin}`);
  const stop = text.indexOf(end, start + begin.length);
  assert.ok(stop > start, `缺少结束 marker：${end}`);
  assert.equal(text.indexOf(end, stop + end.length), -1, `结束 marker 不唯一：${end}`);
  // 保留真实代码行号；marker 改动时直接失败，禁止回退到手写业务逻辑。
  return '\n'.repeat(text.slice(0, start).split('\n').length - 1) + text.slice(start, stop);
}

const settingsCode = extract(source,
  '  const settingsModal = document.getElementById("settings-modal");',
  '  document.getElementById("btn-settings").addEventListener("click", openSettingsModal);');
const updateCode = extract(source,
  '  // v2.12：签名在线更新（局域网源优先、匿名分享回落）；设置面板文案同步改为在线更新。',
  '  async function init() {');
const initCode = extract(source, '  async function init() {', '  init();\n})();');
const settle = () => new Promise(resolve => setImmediate(resolve));
const key = (token = 'boot-A', version = '2.10') => `ugreen-update-notice:${token}:${version}`;
const idle = overrides => ({
  token: 'boot-A', current: '2.09', version: '', state: 'idle',
  busy: false, available: false, auto_check_enabled: true,
  source: '局域网测试源', notes: '', ...overrides,
});
const available = overrides => idle({
  state: 'available', available: true, version: '2.10', notes: '测试更新说明', ...overrides,
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function harness({ storage = new Map(), settings = {}, storageError = false } = {}) {
  const elements = new Map();
  const writes = [];
  const documentListeners = new Map();
  const calls = [];
  const toasts = [];
  const confirms = [];
  const responses = [];
  const timers = [];
  let now = 0;
  let lastResponse = { ok: true, data: idle() };
  const document = {
    activeElement: null,
    getElementById(id) {
      assert.ok(elements.has(id), `真实 index.html 缺少 DOM：${id}`);
      return elements.get(id);
    },
    querySelector(selector) {
      assert.equal(selector, '.modal-mask.show');
      return [...elements.values()].find(el => el.classList.contains('modal-mask') &&
        el.classList.contains('show')) || null;
    },
    addEventListener(name, handler) {
      if (!documentListeners.has(name)) documentListeners.set(name, []);
      documentListeners.get(name).push(handler);
    },
  };
  // 只建立真实 HTML 已有的元素，避免宽松 mock 掩盖 ID 拼写或 modal class 错误。
  for (const match of html.matchAll(/<([a-z][\w-]*)\b([^<>]*\bid="([^"]+)"[^<>]*)>/gi)) {
    const [, tag, attrs, id] = match;
    assert.ok(!elements.has(id), `重复 DOM id：${id}`);
    const classes = new Set((/\bclass="([^"]*)"/.exec(attrs)?.[1] || '').split(/\s+/).filter(Boolean));
    const listeners = new Map();
    let text = '';
    const el = {
      id, tagName: tag.toUpperCase(), isConnected: true,
      hidden: /\s hidden(?:\s|$)/.test(attrs), disabled: false,
      showCount: 0, focusCount: 0, scrolls: [],
      classList: {
        contains: value => classes.has(value),
        add(...values) {
          for (const value of values) {
            if (value === 'show' && !classes.has(value)) el.showCount++;
            classes.add(value);
          }
        },
        remove: (...values) => values.forEach(value => classes.delete(value)),
      },
      addEventListener(name, handler) {
        if (!listeners.has(name)) listeners.set(name, []);
        listeners.get(name).push(handler);
      },
      async click() {
        for (const handler of listeners.get('click') || []) await handler({ target: el });
        await settle();
      },
      focus() { document.activeElement = el; el.focusCount++; },
      scrollIntoView(options) { el.scrolls.push(options); },
      get textContent() { return text; },
      set textContent(value) { text = String(value); writes.push({ id, kind: 'textContent', value: text }); },
      set innerHTML(value) {
        writes.push({ id, kind: 'innerHTML', value });
        throw new Error(`禁止 innerHTML：${id}`);
      },
    };
    elements.set(id, el);
  }
  const get = id => document.getElementById(id);
  get('btn-settings').focus();
  const context = vm.createContext({
    document,
    Date: class extends Date { static now() { return now; } },
    setInterval(fn, delay) {
      assert.ok(Number.isInteger(delay) && delay > 0);
      timers.push({ fn, delay, next: now + delay });
      return timers.length;
    },
    fetch: async (url, options = {}) => {
      calls.push({ url, method: options.method || 'GET', options });
      if (url === '/api/update/status') {
        const response = responses.length ? responses.shift() : lastResponse;
        if (typeof response === 'function') return response();
        if (response instanceof Error) throw response;
        lastResponse = response;
        return { json: async () => response };
      }
      if (url === '/api/sessions') return { json: async () => ({ ok: true, data: [] }) };
      throw new Error(`非预期请求：${url}`);
    },
    sessionStorage: {
      getItem(name) { if (storageError) throw new Error('存储不可用'); return storage.get(name) ?? null; },
      setItem(name, value) { if (storageError) throw new Error('存储不可用'); storage.set(name, String(value)); },
    },
    window: { confirm: text => { confirms.push(text); return false; } },
    Status: { toast: (...args) => toasts.push(args) },
    readAppSettings: () => settings,
    readUiSettings: () => ({ sidebar: 20, sftp: 30, font: 100 }),
    uiPctTemp: {}, confirmDelete: true, sftpAutoConnect: true,
    sessions: {}, order: [], savedConns: [],
    checkHealth: async () => {}, initVersionBadge: () => {}, loadSaved: async () => [],
    loadOrder: () => {}, persistOrder: () => {}, render: () => {}, renderSaved: () => {},
    applyUiSettings: () => {}, initTheme: () => {}, initTitlebar: () => {},
    initWindowResizer: () => {}, initModalDrag: () => {}, initDelModal: () => {},
    initScrollback: () => {}, initSidebarResizer: () => {},
  });
  for (const code of [settingsCode, updateCode, initCode]) {
    new vm.Script(code, { filename: appPath }).runInContext(context, { timeout: 1000 });
  }
  const run = code => new vm.Script(code).runInContext(context, { timeout: 1000 });
  return {
    get, calls, writes, toasts, confirms, storage, timers, run,
    notice: () => get('update-notice-modal').classList.contains('show'),
    statusCalls: () => calls.filter(call => call.url === '/api/update/status'),
    queue(...values) { responses.push(...values.map(value => value instanceof Error ||
      typeof value === 'function' || Object.hasOwn(value, 'ok') ? value : { ok: true, data: value })); },
    async start() { await run('init()'); await settle(); },
    async refresh() { await run('refreshUpdateStatus()'); await settle(); },
    async advance(ms) {
      const target = now + ms;
      while (true) {
        const next = Math.min(...timers.map(timer => timer.next));
        if (next > target) break;
        now = next;
        for (const timer of timers.filter(item => item.next === next)) {
          timer.next += timer.delay;
          timer.fn();
        }
        await settle();
      }
      now = target;
      await settle();
    },
    async keyboard(keyName, shiftKey = false) {
      let prevented = false;
      for (const handler of documentListeners.get('keydown') || []) {
        handler({ key: keyName, shiftKey, preventDefault() { prevented = true; } });
      }
      await settle();
      return prevented;
    },
    assertPassive() {
      assert.deepEqual(calls.filter(call => call.method !== 'GET'), [], '启动/提示不得发起 POST');
      assert.deepEqual(calls.filter(call => /\/api\/update\/(download|apply)$/.test(call.url)), []);
      assert.deepEqual(confirms, [], '提示不得触发重启确认');
      assert.deepEqual(writes.filter(write => write.kind === 'innerHTML'), []);
    },
  };
}

function assertNotice(h, expected = true) {
  assert.equal(h.notice(), expected);
  if (expected) {
    assert.equal(h.get('update-notice-current').textContent, 'v2.09');
    assert.equal(h.get('update-notice-version').textContent, 'v2.10');
  }
  h.assertPassive();
}

test('严格提取真实 marker、完整 init 和 HTML modal', () => {
  assert.match(initCode, /setInterval\(\(\) => \{/);
  assert.match(initCode, /updateSnapshot\.busy/);
  assert.doesNotMatch(initCode, /setInterval\(refreshUpdateStatus, 30000\)/, '30 秒无条件兜底轮询必须移除');
  assert.doesNotMatch(source, /updateStartupPollingUntil/, '启动 60 秒轮询窗口必须移除');
  assert.match(initCode, /setInterval\(checkHealth, 15000\)/);
  assert.throws(() => extract('a a z', 'a', 'z'), /不唯一/);
  assert.throws(() => extract('a', 'a', 'z'), /缺少结束/);
  const tag = /<div\b[^>]*\bid="update-notice-modal"[^>]*>/.exec(html)?.[0];
  assert.ok(tag);
  assert.match(tag, /role="dialog"/);
  assert.match(tag, /aria-modal="true"/);
  assert.match(tag, /aria-labelledby="update-notice-title"/);
  assert.ok(harness());
});

test('启动仅请求一次，有新版直接提示；提示后空闲零请求', async () => {
  const h = harness();
  h.queue(available());
  await h.start();
  assert.equal(h.get('settings-modal').classList.contains('show'), false);
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h);
  assert.equal(h.get('update-notice-notes').textContent, '测试更新说明');
  assert.equal(h.get('update-notice-go').focusCount, 1);
  assert.equal(h.storage.get(key()), 'shown');
  await h.advance(60000);
  assert.equal(h.statusCalls().length, 1, '提示展示后空闲零轮询');
  h.assertPassive();
});

test('启动后空闲零请求（60 秒窗口与 30 秒兜底轮询已移除）', async () => {
  const h = harness();
  h.queue(idle());
  await h.start();
  assert.equal(h.statusCalls().length, 1);
  await h.advance(89000);
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
});

test('打开设置面板触发一次请求，刷新到 available 后提示被设置面板抑制', async () => {
  const h = harness();
  h.queue(idle(), available());
  await h.start();
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
  await h.advance(60000);
  assert.equal(h.statusCalls().length, 1, '空闲时零轮询');
  h.run('openSettingsModal()');
  await settle();
  assert.equal(h.statusCalls().length, 2, '打开设置应请求一次');
  assert.equal(h.storage.get(key()), 'shown');
  await h.advance(5000);
  assert.equal(h.statusCalls().length, 2, '设置关闭后同版本不再轮询');
});

test('busy 期间每秒跟随进度，available 提示后即停', async () => {
  const h = harness();
  h.queue(idle({ busy: true, state: 'checking' }));
  await h.start();
  assert.equal(h.statusCalls().length, 1);
  await h.advance(5000);
  assert.equal(h.statusCalls().length, 6);
  h.queue(available());
  await h.advance(1000);
  assert.equal(h.statusCalls().length, 7);
  assertNotice(h);
  await h.advance(3000);
  assert.equal(h.statusCalls().length, 7, '提示后不再轮询');
});

test('点击稍后关闭并恢复焦点，同版本持续刷新不重复', async () => {
  const h = harness();
  h.queue(available());
  await h.start();
  await h.get('update-notice-later').click();
  assertNotice(h, false);
  assert.equal(h.get('btn-settings').focusCount, 2);
  await h.advance(65000);
  assert.equal(h.get('update-notice-modal').showCount, 1);
  assertNotice(h, false);
});

test('前往更新执行真实设置入口、滚动与焦点，但不下载/应用', async () => {
  const h = harness();
  h.queue(available());
  await h.start();
  await h.get('update-notice-go').click();
  assertNotice(h, false);
  assert.equal(h.get('settings-modal').classList.contains('show'), true);
  assert.equal(h.get('setting-sidebar-pct').textContent, '20%');
  assert.equal(h.get('set-update-auto').checked, true);
  assert.equal(h.get('update-check').scrolls.length, 1);
  assert.equal(h.get('update-check').scrolls[0].block, 'center');
  assert.equal(h.get('update-download').focusCount, 1);
  assert.equal(h.statusCalls().length, 2, '打开设置应刷新状态');
});

test('服务端 auto_check_enabled=false 不弹，即使本地开关为真', async () => {
  const h = harness({ settings: { auto_update_check: true } });
  h.queue(available({ auto_check_enabled: false }));
  await h.start();
  await h.advance(2000);
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
});

test('服务端未提供开关时，本地 auto_update_check=false 不弹', async () => {
  const h = harness({ settings: { auto_update_check: false } });
  h.queue(available({ auto_check_enabled: undefined }));
  await h.start();
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
});

test('服务端 auto_check_enabled=true 覆盖本地陈旧的 false', async () => {
  const h = harness({ settings: { auto_update_check: false } });
  h.queue(available());
  await h.start();
  assertNotice(h);
});

test('网络拒绝、JSON 错误及 ok=false 均静默，并可重试恢复', async () => {
  const h = harness();
  h.queue(new Error('LAN 不可达'), () => ({ json: async () => { throw new SyntaxError('无效 JSON'); } }),
    { ok: false, message: '检查失败' }, idle({ state: 'error', message: '检查失败' }), available());
  await h.start();
  for (let i = 0; i < 3; i++) {
    assertNotice(h, false);
    assert.equal(h.run('updateStatusPending'), false);
    await h.refresh();
  }
  assertNotice(h, false);
  await h.refresh();
  assertNotice(h);
  assert.deepEqual(h.toasts, []);
});

test('其它 modal 占用时延迟展示，跟随轮询直到可提示', async () => {
  const h = harness();
  h.get('del-modal').classList.add('show');
  h.queue(available());
  await h.start();
  await h.advance(60000);
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  assert.equal(h.run('updateNoticeVersion'), '');
  assert.ok(h.statusCalls().length > 10, '提示被挡住期间保持跟随轮询');
  h.get('del-modal').classList.remove('show');
  await h.advance(1000);
  assertNotice(h);
});

test('设置已打开时不叠加提醒，关闭后同版本也不重复提示', async () => {
  const h = harness();
  h.get('settings-modal').classList.add('show');
  h.queue(available());
  await h.start();
  assertNotice(h, false);
  assert.equal(h.storage.get(key()), 'shown');
  h.run('closeSettingsModal()');
  await h.advance(2000);
  assertNotice(h, false);
});

test('版本、说明、状态与 blockers 仅用 textContent，恶意 HTML 不解释', async () => {
  const payload = '<img src=x onerror="globalThis.compromised=true">';
  const h = harness();
  h.queue(available({ current: payload, version: payload, notes: payload, message: payload, blockers: [payload] }));
  await h.start();
  assert.equal(h.notice(), true);
  for (const id of ['update-notice-current', 'update-notice-version']) {
    assert.equal(h.get(id).textContent, 'v' + payload);
  }
  assert.equal(h.get('update-notice-notes').textContent, payload);
  assert.equal(h.get('update-notes').textContent, payload);
  assert.ok(h.get('update-status').textContent.includes(payload));
  assert.equal(h.run('typeof compromised'), 'undefined');
  for (const id of ['update-notice-current', 'update-notice-version', 'update-notice-notes', 'update-status', 'update-notes']) {
    assert.ok(h.writes.some(write => write.id === id && write.kind === 'textContent'));
  }
  h.assertPassive();
});

test('空说明使用安全默认文案', async () => {
  const h = harness();
  h.queue(available({ notes: '' }));
  await h.start();
  assertNotice(h);
  assert.equal(h.get('update-notice-notes').textContent, '发布者未填写更新说明。');
});

test('同一 token 重载共享 sessionStorage 不重复，新 token 重载重新提示', async () => {
  const storage = new Map();
  const first = harness({ storage });
  first.queue(available());
  await first.start();
  assertNotice(first);
  await first.get('update-notice-later').click();
  const reload = harness({ storage });
  reload.queue(available());
  await reload.start();
  await reload.advance(2000);
  assertNotice(reload, false);
  assert.equal(reload.get('update-notice-modal').showCount, 0);
  const restart = harness({ storage });
  restart.queue(available({ token: 'boot-B' }));
  await restart.start();
  assertNotice(restart);
  assert.equal(storage.get(key('boot-A')), 'shown');
  assert.equal(storage.get(key('boot-B')), 'shown');
});

test('sessionStorage 不可用不打断启动，同页仍去重', async () => {
  const h = harness({ storageError: true });
  h.queue(available());
  await h.start();
  assertNotice(h);
  await h.get('update-notice-later').click();
  await h.advance(2000);
  assertNotice(h, false);
  assert.equal(h.get('update-notice-modal').showCount, 1);
  assert.deepEqual(h.toasts, []);
});

test('fetch Promise 未完成时初始化、每秒及兜底轮询不重入', async () => {
  const pending = deferred();
  const h = harness();
  h.queue(() => pending.promise);
  await h.start();
  await h.advance(30000);
  await h.refresh();
  assert.equal(h.statusCalls().length, 1);
  assert.equal(h.run('updateStatusPending'), true);
  pending.resolve({ json: async () => ({ ok: true, data: available() }) });
  await settle();
  assert.equal(h.run('updateStatusPending'), false);
  assertNotice(h);
  await h.advance(1000);
  assert.equal(h.statusCalls().length, 1, '提示后空闲零请求');
});

test('json Promise 未完成时也不重入，完成后释放锁', async () => {
  const pending = deferred();
  const h = harness();
  h.queue(() => ({ json: () => pending.promise }));
  await h.start();
  await h.advance(2000);
  await h.refresh();
  assert.equal(h.statusCalls().length, 1);
  pending.resolve({ ok: true, data: available() });
  await settle();
  assert.equal(h.run('updateStatusPending'), false);
  assertNotice(h);
  await h.advance(1000);
  assert.equal(h.statusCalls().length, 1, '提示后空闲零请求');
});

test('挂起请求拒绝后释放锁，手动重试恢复正常', async () => {
  const pending = deferred();
  const h = harness();
  h.queue(() => pending.promise);
  await h.start();
  await h.advance(2000);
  pending.reject(new Error('连接中断'));
  await settle();
  assert.equal(h.run('updateStatusPending'), false);
  assertNotice(h, false);
  h.queue(available());
  await h.refresh();
  assert.equal(h.statusCalls().length, 2);
  assertNotice(h);
  assert.deepEqual(h.toasts, []);
});

test('更新操作进行中不弹，完成后再提示', async () => {
  const h = harness();
  h.run('updateRequestPending = true');
  h.queue(available());
  await h.start();
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  h.run('updateRequestPending = false');
  await h.advance(1000);
  assertNotice(h);
});

test('busy 或无新版/空版本时不弹且不标已读', async () => {
  const h = harness();
  h.queue(available({ busy: true }));
  await h.start();
  await h.advance(1000);
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  h.queue(available({ available: false }));
  await h.refresh();
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  h.queue(available({ version: '' }));
  await h.refresh();
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  h.queue(available());
  await h.refresh();
  assertNotice(h);
});

test('关闭按钮与 Escape 恢复焦点，Tab 在三个控件内循环', async () => {
  const h = harness();
  h.queue(available());
  await h.start();
  assert.equal(await h.keyboard('Tab'), true);
  assert.equal(h.get('update-notice-close').focusCount, 1);
  await h.keyboard('Tab');
  assert.equal(h.get('update-notice-later').focusCount, 1);
  await h.keyboard('Tab', true);
  assert.equal(h.get('update-notice-close').focusCount, 2);
  await h.keyboard('Tab', true);
  assert.equal(h.get('update-notice-go').focusCount, 2);
  assert.equal(await h.keyboard('Escape'), true);
  assertNotice(h, false);
  assert.equal(h.get('btn-settings').focusCount, 2);
  assert.equal(await h.keyboard('Tab'), false);
  const close = harness();
  close.queue(available());
  await close.start();
  await close.get('update-notice-close').click();
  assertNotice(close, false);
  assert.equal(close.get('btn-settings').focusCount, 2);
});

test('Python 标准库执行真实 parse_version：跨次版本/主版本/PE 边界（10 项）', async () => {
  // AST 仅抽取真实定义，不导入 updater 其它依赖，不生成 pyc，不复刻解析逻辑。
  const code = String.raw`
import ast, pathlib, re, sys
p = pathlib.Path(sys.argv[1])
tree = ast.parse(p.read_text(encoding='utf-8'), filename=str(p))
def wanted(node):
    return ((isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_VERSION' for t in node.targets))
            or (isinstance(node, ast.ClassDef) and node.name == 'UpdateError')
            or (isinstance(node, ast.FunctionDef) and node.name == 'parse_version'))
nodes = [n for n in tree.body if wanted(n)]
assert len(nodes) == 3, '真实 parse_version 定义不完整或不唯一'
namespace = {'re': re}
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(p), 'exec'), namespace)
parse = namespace['parse_version']
cases = [
    ('2.09', '2.10', True), ('2.99', '2.100', True),
    ('2.99', '3.00', True), ('2.09', '2.9', False),
    ('2.10', '2.09', False), ('3.00', '2.99', False),
]
for old, new, expected in cases:
    assert (parse(new) > parse(old)) is expected, (old, new)
assert parse('65535.65535') == (65535, 65535)
for invalid in ['65536.0', '2.65536', '2.10.1']:
    try:
        parse(invalid)
    except namespace['UpdateError']:
        pass
    else:
        raise AssertionError(invalid)
print('parse_version: 10 passed')
`;
  const result = await promisify(execFile)(process.env.PYTHON || 'python', ['-B', '-c', code,
    path.join(root, 'source/updater.py')], { encoding: 'utf8', timeout: 10000, windowsHide: true });
  assert.equal(result.stderr, '');
  assert.equal(result.stdout.trim(), 'parse_version: 10 passed');
});
