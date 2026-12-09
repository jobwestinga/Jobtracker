import test from 'node:test';
import assert from 'node:assert/strict';
import { importWebModule } from './support/import-web.mjs';

const { createUndo } = await importWebModule('shared/undo.js');

class Node {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.textContent = ''; this.isConnected = false;
    const classes = new Set(); this.classList = { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c) };
    Object.defineProperty(this, 'className', { set: (v) => { classes.clear(); v.split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); } }); }
  setAttribute(k, v) { this.attrs[k] = v; }
  append(...nodes) { for (const n of nodes) { n.isConnected = true; this.children.push(n); } }
  querySelector(selector) { return this.children.find((n) => n.classList.contains(selector.slice(1))); }
}
function harness() {
  const listeners = {};
  const on = (type, cb) => { (listeners[type] ||= []).push(cb); };
  const timers = new Map(); let next = 0;
  const doc = { hidden: false, body: new Node('body'), createElement: (t) => new Node(t), addEventListener: on };
  doc.body.isConnected = true;
  const win = { addEventListener: on, setTimeout: (cb) => { timers.set(++next, cb); return next; }, clearTimeout: (id) => timers.delete(id) };
  const announced = [];
  const undo = createUndo({ doc, win, announce: (m) => announced.push(m) });
  const fire = () => { const all = [...timers.values()]; timers.clear(); all.forEach((cb) => cb()); };
  const toast = () => doc.body.children[0];
  return { undo, doc, listeners, fire, toast, announced, timers };
}
function entry(log, name) {
  return { label: `${name} deleted`, apply: () => log.push(`apply ${name}`), revert: () => log.push(`revert ${name}`), commit: () => log.push(`commit ${name}`) };
}

test('creating an Undo instance has no side effects', () => {
  const h = harness();
  assert.deepEqual(Object.keys(h.listeners), []);
  assert.equal(h.doc.body.children.length, 0);
});

test('a held deletion is applied at once and sent only when the time runs out', () => {
  const h = harness(); const log = [];
  h.undo.hold(entry(log, 'a'));
  assert.deepEqual(log, ['apply a']);
  assert.equal(h.toast().classList.contains('hidden'), false);
  assert.equal(h.toast().querySelector('.undo-text').textContent, 'a deleted');
  h.fire();
  assert.deepEqual(log, ['apply a', 'commit a']);
  assert.equal(h.toast().classList.contains('hidden'), true);
  assert.equal(h.undo.pending(), false);
});

test('Undo reverts and nothing is ever sent', () => {
  const h = harness(); const log = [];
  h.undo.hold(entry(log, 'a'));
  h.toast().querySelector('.undo-btn').onclick();
  h.fire();
  assert.deepEqual(log, ['apply a', 'revert a']);
  assert.equal(h.timers.size, 0);
  assert.equal(h.announced.at(-1), 'Restored');
  assert.equal(h.undo.undo(), false, 'a second Undo does nothing');
});

test('a second deletion sends the first, so only the latest can be undone', () => {
  const h = harness(); const log = [];
  h.undo.hold(entry(log, 'a'));
  h.undo.hold(entry(log, 'b'));
  h.undo.undo();
  assert.deepEqual(log, ['apply a', 'commit a', 'apply b', 'revert b']);
});

test('hiding the app or leaving the page sends a held deletion immediately', () => {
  for (const event of ['visibilitychange', 'pagehide']) {
    const h = harness(); const log = [];
    h.undo.hold(entry(log, 'a'));
    h.doc.hidden = event === 'visibilitychange';
    h.listeners[event].forEach((cb) => cb());
    assert.deepEqual(log, ['apply a', 'commit a'], event);
    h.fire();
    assert.deepEqual(log, ['apply a', 'commit a'], `${event}: sent once`);
  }
});

test('a returning visible page does not send early', () => {
  const h = harness(); const log = [];
  h.undo.hold(entry(log, 'a'));
  h.doc.hidden = false;
  h.listeners.visibilitychange.forEach((cb) => cb());
  assert.deepEqual(log, ['apply a']);
});
