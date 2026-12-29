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
  '  for (const ctrl of settingsModal.querySelectorAll(\'.pct-control\')) {');
const updateCode = extract(source,
  '  // v2.12：签名在线更新（局域网源优先、匿名分享回落）；设置面板文案同步改为在线更新。',
  '  async function init() {');
const initCode = extract(source, '  async function init() {', '  init();\n})();');
const dotCode = extract(source, '  function dotClass(status) {', '  // 终端状态实时同步到左侧会话列表 / 标签页');
const statusTextCode = extract(source, '  function statusText(s) {', '  // ---------- 弹窗 ----------');
const workspaceCode = extract(source,
  '  // 只展示已有会话状态；终端、文件和工具仍由原来的会话管理器驱动。',
  '  // ---------- 拖拽重排 ----------');
const scrollbackCode = extract(source,
  '  // ---------- 终端滚动缓冲（scrollback）滑动条 ----------',
  '  function initSidebarResizer() {');
const storageCode = extract(source, '  function readStored(storage, key, legacy) {', '  const LS_KEY =');
const settle = () => new Promise(resolve => setImmediate(resolve));
const key = (token = 'boot-A', version = '2.10') => `nas-update-notice:${token}:${version}`;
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

function harness({ storage = new Map(), settings = {}, storageError = false, confirmUpdate = false } = {}) {
  const elements = new Map();
  const allElements = [];
  const writes = [];
  const documentListeners = new Map();
  const calls = [];
  const toasts = [];
  const confirms = [];
  const responses = [];
  const timers = [];
  const uiCalls = [];
  let now = 0;
  let lastResponse = { ok: true, data: idle() };
  const document = {
    activeElement: null,
    getElementById(id) {
      assert.ok(elements.has(id), `真实 index.html 缺少 DOM：${id}`);
      return elements.get(id);
    },
    querySelector(selector) {
      if (selector === '.modal-mask.show') {
        return [...elements.values()].find(el => el.classList.contains('modal-mask') &&
          el.classList.contains('show')) || null;
      }
      assert.equal(selector, '#workspace-state .dot', `非预期 selector：${selector}`);
      const matches = allElements.filter(el => el.parentElement === elements.get('workspace-state') &&
        el.classList.contains('dot'));
      assert.equal(matches.length, 1, '真实 HTML 必须有唯一工作台状态圆点');
      return matches[0];
    },
    querySelectorAll(selector) {
      if (selector === '[data-workspace-action]') {
        const matches = allElements.filter(el => Object.hasOwn(el.dataset, 'workspaceAction'));
        return matches;
      }
      assert.equal(selector, '.saved-item', `非预期 selector：${selector}`);
      return allElements.filter(el => el.classList.contains('saved-item'));
    },
    addEventListener(name, handler) {
      if (!documentListeners.has(name)) documentListeners.set(name, []);
      documentListeners.get(name).push(handler);
    },
  };
  // 只建立真实 HTML 已有的元素，包含无 id 的动作按钮和状态圆点。
  // 保留父节点关系，避免凭空伪造工作台节点或宽松 mock 掩盖 selector 错误。
  const parents = [];
  const voidTags = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);
  for (const match of html.replace(/<!--[\s\S]*?-->/g, '').matchAll(/<(\/?)([a-z][\w-]*)\b([^<>]*)>/gi)) {
    const [, closing, rawTag, rawAttrs] = match;
    const tag = rawTag.toLowerCase();
    if (closing) {
      assert.equal(parents.at(-1)?.tagName, tag.toUpperCase(), `真实 HTML 结束标签不匹配：${tag}`);
      parents.pop();
      continue;
    }
    const attributes = new Map();
    for (const attr of rawAttrs.matchAll(/([^\s=/'">]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
      attributes.set(attr[1], attr[2] ?? attr[3] ?? attr[4] ?? '');
    }
    const id = attributes.get('id') || '';
    if (id) assert.ok(!elements.has(id), `重复 DOM id：${id}`);
    const classes = new Set((attributes.get('class') || '').split(/\s+/).filter(Boolean));
    const dataset = Object.fromEntries([...attributes].filter(([name]) => name.startsWith('data-'))
      .map(([name, value]) => [name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase()), value]));
    const listeners = new Map();
    let text = '';
    const el = {
      id, tagName: tag.toUpperCase(), isConnected: true, dataset,
      parentElement: parents.at(-1) || null, style: {},
      querySelectorAll(selector) {
        return allElements.filter(item => {
          let parent = item.parentElement;
          while (parent && parent !== el) parent = parent.parentElement;
          if (!parent) return false;
          if (selector === '[data-section]') return !!item.dataset.section;
          return selector.startsWith('.') ? item.classList.contains(selector.slice(1)) : item.tagName === selector.toUpperCase();
        });
      },
      querySelector(selector) {return el.querySelectorAll(selector)[0];},
      hidden: attributes.has('hidden'), disabled: attributes.has('disabled'),
      showCount: 0, focusCount: 0, clickCount: 0, scrolls: [],
      get className() { return [...classes].join(' '); },
      set className(value) {
        classes.clear();
        String(value).split(/\s+/).filter(Boolean).forEach(name => classes.add(name));
      },
      classList: {
        contains: value => classes.has(value),
        add(...values) {
          for (const value of values) {
            if (value === 'show' && !classes.has(value)) el.showCount++;
            classes.add(value);
          }
        },
        remove: (...values) => values.forEach(value => classes.delete(value)),
        toggle(value, force) {
          const enabled = force === undefined ? !classes.has(value) : Boolean(force);
          if (enabled) classes.add(value); else classes.delete(value);
          return enabled;
        },
      },
      getAttribute(name) { return name === 'class' ? el.className : attributes.get(name) ?? null; },
      setAttribute(name, value) {
        attributes.set(name, String(value));
        if (name === 'class') el.className = value;
      },
      addEventListener(name, handler) {
        if (!listeners.has(name)) listeners.set(name, []);
        listeners.get(name).push(handler);
      },
      async click() {
        el.clickCount++;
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
    allElements.push(el);
    if (id) elements.set(id, el);
    if (!voidTags.has(tag) && !/\/\s*$/.test(rawAttrs)) parents.push(el);
  }
  assert.equal(parents.length, 0, '真实 HTML 必须闭合');
  document.body = allElements.find(el => el.tagName === 'BODY');
  assert.ok(document.body, '真实 index.html 缺少 body');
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
      if (['/api/update/check', '/api/update/apply'].includes(url) && options.method === 'POST') {
        return { json: async () => ({ ok: true }) };
      }
      if (url === '/api/sessions') return { json: async () => ({ ok: true, data: [] }) };
      throw new Error(`非预期请求：${url}`);
    },
    sessionStorage: {
      getItem(name) { if (storageError) throw new Error('存储不可用'); return storage.get(name) ?? null; },
      setItem(name, value) { if (storageError) throw new Error('存储不可用'); storage.set(name, String(value)); },
    },
    window: { confirm: text => { confirms.push(text); return confirmUpdate; } },
    Status: { toast: (...args) => toasts.push(args) },
    readAppSettings: () => settings,
    readUiSettings: () => ({ sidebar: 20, sftp: 30, font: 100 }),
    uiPctTemp: {}, confirmDelete: true, sftpAutoConnect: true,
    sessions: {}, order: [], savedConns: [], current: null,
    requestAnimationFrame(fn) { uiCalls.push('animation-frame'); fn(); return uiCalls.length; },
    TermMgr: { refitAll() { uiCalls.push('refit-all'); } },
    checkHealth: async () => {}, initVersionBadge: () => {}, loadSaved: async () => [],
    loadOrder: () => {}, persistOrder: () => {}, render: () => {}, renderSaved: () => {},
    applyUiSettings: () => {}, initTheme: () => {}, initTitlebar: () => {},
    initWindowResizer: () => {}, initModalDrag: () => {}, initDelModal: () => {},
    initSidebarResizer: () => {},
  });
  for (const code of [storageCode, settingsCode, updateCode, dotCode, statusTextCode, workspaceCode, scrollbackCode, initCode]) {
    new vm.Script(code, { filename: appPath }).runInContext(context, { timeout: 1000 });
  }
  const run = code => new vm.Script(code).runInContext(context, { timeout: 1000 });
  return {
    get, calls, writes, toasts, confirms, storage, timers, run, uiCalls,
    body: document.body,
    elements: allElements,
    workspaceActions: () => document.querySelectorAll('[data-workspace-action]'),
    workspaceDot: () => document.querySelector('#workspace-state .dot'),
    notice: () => get('update-notice-modal').classList.contains('show'),
    statusCalls: () => calls.filter(call => call.url === '/api/update/status'),
    queue(...values) { responses.push(...values.map(value => value instanceof Error ||
      typeof value === 'function' || Object.hasOwn(value, 'ok') ? value : { ok: true, data: value })); },
    async start() { await run('init()'); await settle(); },
    async refresh() { await run('refreshUpdateStatus()'); await settle(); },
    sleep(ms) {
      now += ms;
      for (const timer of timers) timer.next = now + timer.delay;
    },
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
  assert.match(initCode, /shouldFollowUpdateStatus\(\)/);
  assert.match(updateCode, /d\.busy/);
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

test('真实 init 初始化工作台空状态，保留启动只读边界', async () => {
  const h = harness();
  await h.start();
  assert.equal(h.get('workspace-name').textContent, '专注工作台');
  assert.equal(h.get('workspace-host').textContent, '选择设备，开始 SSH 会话');
  assert.equal(h.get('workspace-status').textContent, '未选择会话');
  assert.equal(h.workspaceDot().className, 'dot dot-gray');
  assert.equal(h.get('terminal-welcome').hidden, false);
  assert.equal(h.body.classList.contains('focus-workspace'), true);
  assert.equal(h.get('scrollback-range').value, '5000');
  assert.equal(h.statusCalls().length, 1);
  h.assertPassive();
});

test('真实工作台上下文同步当前会话，并在清除会话后恢复欢迎页', async () => {
  const h = harness();
  await h.start();
  h.run(`sessions['fixture-session'] = {
    name: '本地测试设备', username: 'fixture', host: '127.0.0.1', port: 2222, status: 'connected'
  }; current = 'fixture-session'; renderWorkspaceContext();`);
  assert.equal(h.get('workspace-name').textContent, '本地测试设备');
  assert.equal(h.get('workspace-host').textContent, 'fixture@127.0.0.1:2222');
  assert.equal(h.get('terminal-welcome').hidden, true);
  for (const [status, text, dot] of [
    ['connected', '已连接', 'dot-green'], ['connecting', '连接中…', 'dot-amber'],
    ['error', '连接失败', 'dot-red'], ['closed', '已停止', 'dot-gray'],
  ]) {
    h.run(`sessions['fixture-session'].status = ${JSON.stringify(status)}; renderWorkspaceContext();`);
    assert.equal(h.get('workspace-status').textContent, text);
    assert.equal(h.workspaceDot().className, `dot ${dot}`);
    assert.equal(h.workspaceDot().classList.contains(dot), true);
  }
  h.run('current = null; renderWorkspaceContext();');
  assert.equal(h.get('workspace-name').textContent, '专注工作台');
  assert.equal(h.get('workspace-status').textContent, '未选择会话');
  assert.equal(h.workspaceDot().className, 'dot dot-gray');
  assert.equal(h.get('terminal-welcome').hidden, false);
  assert.equal(h.statusCalls().length, 1);
  h.assertPassive();
});

test('顶部操作保持唯一入口，设置正常打开，面板折叠同步可访问属性并重排终端', async () => {
  const h = harness();
  await h.start();
  const ancestorHasClass = (element, className) => {
    for (let node = element.parentElement; node; node = node.parentElement) {
      if (node.classList.contains(className)) return true;
    }
    return false;
  };
  assert.equal(h.workspaceActions().length, 0, '取消所有重复新建和设置代理入口');
  for (const id of ['btn-new', 'btn-settings', 'btn-services', 'btn-smart']) {
    assert.equal(h.elements.filter(element => element.id === id).length, 1, `${id} 必须只有一个入口`);
    assert.equal(ancestorHasClass(h.get(id), 'topbar'), true, `${id} 必须位于全局顶部栏`);
    assert.equal(ancestorHasClass(h.get(id), 'sidebar'), false, `${id} 不得随侧栏隐藏`);
    assert.equal(ancestorHasClass(h.get(id), 'pane-tab-body'), false, `${id} 不得依赖工具标签页`);
  }
  assert.equal(h.get('btn-settings').classList.contains('btn-icon'), true, '设置只保留图标按钮');
  assert.equal(h.get('terminal-font-label').tagName, 'SPAN', '字号标签只读，不能再打开设置');
  await h.get('btn-settings').click();
  assert.equal(h.get('settings-modal').classList.contains('show'), true);
  await h.get('settings-cancel').click();
  assert.equal(h.get('settings-modal').classList.contains('show'), false);
  const refitBeforeCollapse = h.uiCalls.length;
  for (const [id, className] of [
    ['btn-toggle-sidebar', 'sidebar-collapsed'], ['btn-toggle-details', 'details-collapsed'],
  ]) {
    const button = h.get(id);
    assert.equal(h.body.classList.contains(className), false);
    assert.equal(button.getAttribute('aria-expanded'), 'true');
    await button.click();
    assert.equal(h.body.classList.contains(className), true);
    assert.equal(button.getAttribute('aria-expanded'), 'false');
    await button.click();
    assert.equal(h.body.classList.contains(className), false);
    assert.equal(button.getAttribute('aria-expanded'), 'true');
  }
  assert.deepEqual(h.uiCalls.slice(refitBeforeCollapse), Array.from({ length: 4 }, () => ['animation-frame', 'refit-all']).flat());
  assert.equal(h.statusCalls().length, 2, '初始化和打开设置各只进行一次只读更新查询');
  h.assertPassive();
});

test('首读直接有新版提示，无启动任务可跟随；提示后空闲零请求', async () => {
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

test('旧后端无 startup_check 且空闲时零请求，不猜测启动窗口或自动 POST', async () => {
  const h = harness();
  h.queue(idle());
  await h.start();
  assert.equal(h.statusCalls().length, 1);
  await h.advance(89000);
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
});

test('启动 pending idle 跟随后端延迟 3 秒 checking，done available 仅提示一次，随后 120 秒零请求', async () => {
  const h = harness();
  h.queue(idle({ startup_check: 'pending' }));
  await h.start();
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
  await h.advance(2000);
  assert.equal(h.statusCalls().length, 3);
  h.queue(idle({ startup_check: 'checking', state: 'checking', busy: true }));
  await h.advance(1000);
  assert.equal(h.run('updateSnapshot.startup_check'), 'checking');
  assertNotice(h, false);
  h.queue(available({ startup_check: 'done' }));
  await h.advance(1000);
  assert.equal(h.statusCalls().length, 5);
  assertNotice(h);
  await h.advance(120000);
  assert.equal(h.statusCalls().length, 5, '任务完成后零请求');
  assert.equal(h.get('update-notice-modal').showCount, 1);
  for (const call of h.statusCalls()) assert.equal(call.options.cache, 'no-store');
  h.assertPassive();
});

test('新版首读已完成 available 仍直接提示，之后空闲零请求', async () => {
  const h = harness();
  h.queue(available({ startup_check: 'done' }));
  await h.start();
  assertNotice(h);
  await h.advance(120000);
  assert.equal(h.statusCalls().length, 1);
});

test('pending 后服务端关闭开关即停止，即使仍 pending/busy/available 且未 seen', async () => {
  const h = harness();
  h.queue(idle({ startup_check: 'pending' }));
  await h.start();
  h.queue(available({ startup_check: 'pending', auto_check_enabled: false, busy: true }));
  await h.advance(1000);
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  await h.advance(240000);
  assert.equal(h.statusCalls().length, 2);
});

test('服务端未返回开关时，pending 后本地关闭开关立即停止跟随', async () => {
  const settings = { auto_update_check: true };
  const h = harness({ settings });
  h.queue(idle({ startup_check: 'pending', auto_check_enabled: undefined }));
  await h.start();
  settings.auto_update_check = false;
  await h.advance(240000);
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
});

test('启动 done 后独立的 busy 下载仍按原逻辑跟随，完成空闲即停', async () => {
  const h = harness();
  h.queue(idle({ startup_check: 'done', state: 'downloading', busy: true }));
  await h.start();
  await h.advance(2000);
  assert.equal(h.statusCalls().length, 3);
  h.queue(idle({ startup_check: 'done', state: 'downloaded' }));
  await h.advance(1000);
  await h.advance(120000);
  assert.equal(h.statusCalls().length, 4);
  assertNotice(h, false);
});

test('done/error/skipped 终结无 busy 的启动任务，之后不继续请求', async () => {
  for (const startup_check of ['done', 'error', 'skipped']) {
    const h = harness();
    h.queue(idle({ startup_check: 'pending' }));
    await h.start();
    h.queue(idle({ startup_check, state: startup_check === 'error' ? 'error' : 'idle' }));
    await h.advance(1000);
    await h.advance(240000);
    assert.equal(h.statusCalls().length, 2, startup_check);
    assertNotice(h, false);
  }
});

test('pending/checking 即使始终 idle busy=false 也只跟随本次 120 秒绝对截止，不滑动续期', async () => {
  for (const startup_check of ['pending', 'checking']) {
    const h = harness();
    h.queue(idle({ startup_check }));
    await h.start();
    await h.advance(119000);
    assert.equal(h.statusCalls().length, 120, startup_check);
    await h.advance(121000);
    assert.equal(h.statusCalls().length, 120, '120 秒边界及之后不再 GET');
    assertNotice(h, false);
  }
});

test('pending 请求无响应时保持 single-flight，截止后不再 GET，迟到 available 不提示', async () => {
  for (const stage of ['fetch', 'json']) {
    const pending = deferred();
    const h = harness();
    h.queue(idle({ startup_check: 'pending' }));
    await h.start();
    h.queue(() => stage === 'fetch' ? pending.promise : { json: () => pending.promise });
    await h.advance(1000);
    await h.advance(239000);
    assert.equal(h.statusCalls().length, 2, stage);
    assert.equal(h.run('updateStatusPending'), true);
    const result = { ok: true, data: available({ startup_check: 'done' }) };
    pending.resolve(stage === 'fetch' ? { json: async () => result } : result);
    await settle();
    assert.equal(h.run('updateStatusPending'), false);
    await h.advance(120000);
    assert.equal(h.statusCalls().length, 2);
    assertNotice(h, false);
  }
});

test('首 GET 无响应跨截止后返回 available 不在另一天弹窗或恢复跟随', async () => {
  const pending = deferred();
  const h = harness();
  h.queue(() => pending.promise);
  await h.start();
  h.sleep(86400000);
  pending.resolve({ json: async () => ({ ok: true, data: available({ startup_check: 'done' }) }) });
  await settle();
  await h.advance(120000);
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
});

test('pending 后睡眠越过 deadline 即停止，不恢复无条件启动窗口', async () => {
  const h = harness();
  h.queue(idle({ startup_check: 'pending' }));
  await h.start();
  h.sleep(120000);
  await h.advance(120000);
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
});

test('首 GET 拒绝后无永久轮询，手动 GET 可恢复且不自动 POST', async () => {
  const h = harness();
  h.queue(new Error('网络断开'));
  await h.start();
  await h.advance(240000);
  assert.equal(h.statusCalls().length, 1);
  assertNotice(h, false);
  h.queue(available({ startup_check: 'done' }));
  await h.refresh();
  assertNotice(h);
  await h.advance(120000);
  assert.equal(h.statusCalls().length, 2);
});

test('任务跟随 GET 的网络/JSON/业务失败均停止，不凭陈旧 pending 永久请求', async () => {
  for (const failure of [new Error('网络断开'),
    () => ({ json: async () => { throw new SyntaxError('JSON 损坏'); } }), { ok: false }]) {
    const h = harness();
    h.queue(idle({ startup_check: 'pending' }));
    await h.start();
    h.queue(failure);
    await h.advance(1000);
    await h.advance(240000);
    assert.equal(h.statusCalls().length, 2);
    assert.equal(h.run('updateStatusPending'), false);
    assertNotice(h, false);
  }
});

test('截止或终结后手动读到 pending 不重启当前启动任务的 deadline', async () => {
  for (const finished of [false, true]) {
    const h = harness();
    h.queue(idle({ startup_check: finished ? 'done' : 'pending' }));
    await h.start();
    await h.advance(120000);
    const count = h.statusCalls().length;
    h.queue(idle({ startup_check: 'pending' }));
    await h.refresh();
    await h.advance(120000);
    assert.equal(h.statusCalls().length, count + 1);
    assertNotice(h, false);
  }
});

test('非更新页发现新版时不记为已读，空闲不轮询，关闭后只提醒一次', async () => {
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
  assert.equal(h.storage.has(key()), false);
  assertNotice(h, false);
  await h.advance(5000);
  assert.equal(h.statusCalls().length, 2);
  h.run('closeSettingsModal()');
  await h.advance(2000);
  assertNotice(h);
  assert.equal(h.statusCalls().length, 3);
  assert.equal(h.get('update-notice-modal').showCount, 1);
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
  assert.equal(h.get('update-download').scrolls.length, 1);
  assert.equal(h.get('update-download').scrolls[0].block, 'center');
  assert.equal(h.get('update-download').focusCount, 1);
  assert.equal(h.statusCalls().length, 2, '打开设置应刷新状态');
});

test('服务端 auto_check_enabled=false 不弹，即使本地开关为真', async () => {
  const h = harness({ settings: { auto_update_check: true } });
  h.queue(available({ auto_check_enabled: false }));
  await h.start();
  await h.advance(120000);
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  assert.equal(h.statusCalls().length, 1, '自动检查关闭且 available 未 seen 也不能永久轮询');
});

test('服务端未提供开关时，本地 auto_update_check=false 不弹', async () => {
  const h = harness({ settings: { auto_update_check: false } });
  h.queue(available({ auto_check_enabled: undefined }));
  await h.start();
  await h.advance(120000);
  assertNotice(h, false);
  assert.equal(h.storage.size, 0);
  assert.equal(h.statusCalls().length, 1);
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
  h.queue(available({ startup_check: 'done' }));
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

test('已下载的更新跳到可见的安装按钮，不触发确认或重启', async () => {
  const h = harness();
  h.queue(available({state:'downloaded'}));
  await h.start();
  await h.get('update-notice-go').click();
  assert.equal(h.get('settings-updates').hidden, false);
  assert.equal(h.get('update-download').focusCount, 0);
  assert.equal(h.get('update-apply').focusCount, 1);
  h.assertPassive();
});

test('非更新页发现新版后切到更新页，关闭后同版本不重复提示', async () => {
  const h = harness();
  h.queue(idle(), available());
  await h.start();
  h.run('openSettingsModal()');
  await settle();
  assert.equal(h.storage.has(key()), false);
  h.run("settingsSection('updates')");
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
  assert.equal(reload.statusCalls().length, 1, 'sessionStorage 已读版本不应继续轮询');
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

test('fetch Promise 未完成时初始化、每秒任务跟随及手动刷新不重入', async () => {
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

test('只有手动检查才 POST，保持真实 CSRF token 与请求体', async () => {
  const h = harness();
  h.queue(idle({ startup_check: 'skipped', token: 'csrf-test-token' }));
  await h.start();
  h.assertPassive();
  await h.get('update-check').click();
  const posts = h.calls.filter(call => call.method === 'POST');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, '/api/update/check');
  assert.equal(posts[0].options.headers['X-Update-Token'], 'csrf-test-token');
  assert.equal(posts[0].options.headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(posts[0].options.body), {});
  assert.equal(h.confirms.length, 0);
});

test('真实 apply 仍先确认断开会话，取消不 POST，确认后携带 CSRF 和显式确认体', async () => {
  for (const confirmed of [false, true]) {
    const h = harness({ confirmUpdate: confirmed });
    h.queue(available({ startup_check: 'done', state: 'downloaded', token: 'csrf-apply-token' }));
    await h.start();
    h.assertPassive();
    await h.get('update-apply').click();
    assert.equal(h.confirms.length, 1);
    assert.match(h.confirms[0], /断开所有 SSH 会话并重启客户端/);
    const posts = h.calls.filter(call => call.method === 'POST');
    assert.equal(posts.length, confirmed ? 1 : 0);
    if (confirmed) {
      assert.equal(posts[0].url, '/api/update/apply');
      assert.equal(posts[0].options.headers['X-Update-Token'], 'csrf-apply-token');
      assert.deepEqual(JSON.parse(posts[0].options.body), { confirm_disconnect: true });
    }
  }
});

test('安装复核共用未完成的状态读取，重复点击只确认和提交一次', async () => {
  const h = harness({confirmUpdate:true}), pending = deferred();
  const ready = available({state:'downloaded'});
  h.queue(ready, () => pending.promise);
  await h.start();
  const read = h.refresh();
  const first = h.get('update-apply').click(), second = h.get('update-apply').click();
  await settle();
  assert.equal(h.confirms.length,0);
  pending.resolve({json: async () => ({ok:true,data:ready})});
  await Promise.all([first,second,read]);
  assert.equal(h.confirms.length,1);
  assert.equal(h.calls.filter(c=>c.method==='POST').length,1);
});

test('安装前状态变更或读取失败不会使用旧结果确认或重启', async () => {
  for (const changed of [idle(),available({state:'downloaded',version:'2.11'}),
    available({state:'downloaded',token:'boot-B'}),new Error('读取失败')]) {
    const h = harness({confirmUpdate:true});
    h.queue(available({state:'downloaded'}),changed);
    await h.start();
    await h.get('update-apply').click();
    h.assertPassive();
    assert.equal(h.toasts.length,1);
  }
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
for invalid in ['65536.0', '2.65536', '2.10.1.1']:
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
