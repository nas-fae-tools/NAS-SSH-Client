'use strict';
// Execute the shipped migration code against both generations of persisted keys.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const root = path.join(__dirname, '../source/public');
const app = fs.readFileSync(path.join(root, 'js/app.js'), 'utf8');
const terminal = fs.readFileSync(path.join(root, 'js/terminal.js'), 'utf8');
function slice(text, start, end) {
  const a = text.indexOf(start), b = text.indexOf(end, a + start.length);
  assert.ok(a >= 0 && b > a, 'Production migration markers must exist');
  return text.slice(a, b);
}
const storedCode = slice(app, '  function readStored(storage, key, legacy) {', '  const LS_KEY =');
const fontCode = slice(terminal, '    const FONT_SIZE_KEY = "nas-ssh-term-font-size";', '    term.element.addEventListener("wheel"');
function storage(values, denyWrite = false) {
  const map = new Map(Object.entries(values));
  return { map, getItem: key => map.get(key) ?? null,
    setItem(key, value) { if (denyWrite) throw new Error('fixture quota'); map.set(key, value); } };
}

test('legacy ordering and notification keys migrate without overwriting new values or deleting old ones', () => {
  for (const [key, legacy, value] of [
    ['nas-ssh-session-order', 'ugreen-nas-ssh-session-order', '["saved-b","saved-a"]'],
    ['nas-update-notice:boot:2.37', 'ugreen-update-notice:boot:2.37', 'shown'],
  ]) {
    const state = storage({ [legacy]: value });
    const context = vm.createContext({ storage: state, key, legacy });
    vm.runInContext(storedCode, context);
    assert.equal(vm.runInContext('readStored(storage, key, legacy)', context), value);
    assert.equal(state.map.get(key), value);
    assert.equal(state.map.get(legacy), value);
    state.map.set(key, 'newer-value');
    assert.equal(vm.runInContext('readStored(storage, key, legacy)', context), 'newer-value');
  }
});

test('read-only browser storage can still restore the legacy value', () => {
  const state = storage({ old: 'saved-order' }, true);
  const context = vm.createContext({ storage: state });
  vm.runInContext(storedCode, context);
  assert.equal(vm.runInContext('readStored(storage, "new", "old")', context), 'saved-order');
  assert.equal(state.map.get('old'), 'saved-order');
});

test('terminal font survives the rename and existing new preferences take priority', () => {
  for (const [values, expected, denied] of [
    [{ 'ugreen-nas-ssh-term-font-size': '18' }, 18, false],
    [{ 'ugreen-nas-ssh-term-font-size': '18', 'nas-ssh-term-font-size': '22' }, 22, false],
    [{ 'ugreen-nas-ssh-term-font-size': '18' }, 18, true],
    [{ 'ugreen-nas-ssh-term-font-size': '99' }, 13, false],
  ]) {
    const localStorage = storage(values, denied), term = { options: { fontSize: 13 } };
    vm.runInNewContext(fontCode, { localStorage, term });
    assert.equal(term.options.fontSize, expected);
    assert.equal(localStorage.map.get('ugreen-nas-ssh-term-font-size'), values['ugreen-nas-ssh-term-font-size']);
  }
});
