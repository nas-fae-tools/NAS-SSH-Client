'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const text = fs.readFileSync(path.join(__dirname, '../source/public/js/app.js'), 'utf8');
const start = text.indexOf('  async function reconnectSession(sid)');
const end = text.indexOf('  async function removeSession(sid)', start);
assert.ok(start >= 0 && end > start);
const source = text.slice(start, end);

for (const result of ['success', 'server-error', 'network-error']) {
  test(`主动停止后忽略迟到的重连结果：${result}`, async () => {
    let resolve, reject;
    const request = new Promise((ok, fail) => { resolve = ok; reject = fail; });
    const session = { status: 'closed' }, sessions = { one: session }, effects = [];
    const context = vm.createContext({ sessions, current: 'one', fetch: () => request,
      render: () => effects.push('render'), Status: { toast: () => effects.push('toast') },
      TermMgr: { reconnect: () => effects.push('terminal') },
      RemoteFiles: { open: () => effects.push('files') }, friendlyConnError: value => value });
    vm.runInContext(source, context);
    const pending = context.reconnectSession('one');
    session.stopRequested = true;
    session.actionVersion++;
    session.status = 'closed';
    if (result === 'network-error') reject(new Error('offline'));
    else resolve({ json: async () => result === 'success' ? { ok: true, data: { status: 'connected' } } : { ok: false, message: 'denied' } });
    await pending;
    assert.equal(session.status, 'closed');
    assert.deepEqual(effects, ['render']);
  });

  test(`移除会话后忽略迟到的重连结果：${result}`, async () => {
    let resolve, reject;
    const request = new Promise((ok, fail) => { resolve = ok; reject = fail; });
    const session = { status: 'closed' }, sessions = { one: session };
    const effects = [];
    const context = vm.createContext({ sessions, current: null, fetch: () => request,
      render: () => effects.push('render'), Status: { toast: () => effects.push('toast') },
      TermMgr: { reconnect: () => effects.push('terminal') },
      RemoteFiles: { open: () => effects.push('files') }, friendlyConnError: value => value });
    vm.runInContext(source, context);
    const pending = context.reconnectSession('one');
    assert.equal(session.status, 'connecting');
    delete sessions.one;
    if (result === 'network-error') reject(new Error('offline'));
    else resolve({ json: async () => result === 'success' ? { ok: true, data: { status: 'connected' } } : { ok: false, message: 'denied' } });
    await pending;
    assert.equal(sessions.one, undefined);
    assert.deepEqual(effects, ['render']);
  });
}

const html = fs.readFileSync(path.join(__dirname, '../source/public/index.html'), 'utf8');
const guard = html.match(/<script id="runtime-compat-check">([\s\S]*?)<\/script>/)[1];
for (const legacy of [false, true]) {
  test(`启动检测在${legacy ? '旧' : '现代'}内核下显示正确内容`, () => {
    const document = { documentMode: legacy ? 11 : undefined, documentElement: { className: '' } };
    const CSS = { supports: () => true };
    vm.runInNewContext(guard, { document, CSS, window: { fetch() {}, Promise, CSS } });
    assert.equal(document.documentElement.className.includes('runtime-incompatible'), legacy);
  });
}
