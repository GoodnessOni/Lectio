import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {
  KEYS, STEPS, shouldShow, markDone, clearDone, clampStep, isLastStep, tourHtml, handleKeys, focusableNodes,
} from '../src/tour.js';

const memory = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };

test('the tour has five short steps and no typographic dashes', () => {
  assert.equal(STEPS.length, 5);
  assert.equal(STEPS[0].title, 'Join or create a class');
  assert.match(STEPS[0].body, /sign in with Google to get them back/);
  assert.match(STEPS[0].body, /You do not need an invitation to sign in/);
  assert.match(STEPS[1].body, /Recordings page/);
  assert.match(STEPS[2].body, /photos of the board/);
  assert.match(STEPS[3].title, /notes and practice questions/);
  assert.match(STEPS[4].body, /Sign in with Google on the start screen/);
  assert.match(STEPS[4].body, /optional/);
  const text = STEPS.map((step) => `${step.title} ${step.body}`).join('\n');
  assert.ok(!/\u2014/.test(text));
  assert.ok(!/\u2013/.test(fs.readFileSync(new URL('../src/tour.js', import.meta.url), 'utf8')));
});

test('it is shown once per device until skipped or finished, and can be shown again', () => {
  const store = memory();
  assert.equal(shouldShow(store), true);
  markDone(store);
  assert.equal(store.getItem(KEYS.done), '1');
  assert.equal(shouldShow(store), false);
  clearDone(store);
  assert.equal(shouldShow(store), true);
});

test('a storage failure still lets the tour open, and dismiss does not throw', () => {
  const broken = { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); }, removeItem() { throw new Error('blocked'); } };
  assert.equal(shouldShow(broken), true);
  markDone(broken);
  clearDone(broken);
});

test('step index stays inside the tour', () => {
  assert.equal(clampStep(-2), 0);
  assert.equal(clampStep('2'), 2);
  assert.equal(clampStep(99), 4);
  assert.equal(clampStep(Number.NaN), 0);
  assert.equal(isLastStep(0), false);
  assert.equal(isLastStep(4), true);
});

test('the dialog names itself, can be skipped, and uses Done on the last step', () => {
  const first = tourHtml(0);
  assert.match(first, /role="dialog"/);
  assert.match(first, /aria-modal="true"/);
  assert.match(first, /aria-labelledby="tour-title"/);
  assert.match(first, /aria-describedby="tour-body"/);
  assert.match(first, /Step 1 of 5/);
  assert.match(first, /Join or create a class/);
  assert.match(first, /data-action="tour-skip"/);
  assert.match(first, /aria-label="Skip the tour and close"/);
  assert.match(first, /data-action="tour-back" disabled/);
  assert.match(first, /data-action="tour-next">Next/);
  assert.ok(!/data-action="tour-done"/.test(first));
  const last = tourHtml(4);
  assert.match(last, /Step 5 of 5/);
  assert.match(last, /Save your progress, if you want/);
  assert.match(last, /data-action="tour-done">Done/);
  assert.ok(!/data-action="tour-next"/.test(last));
  assert.match(last, /data-action="tour-back">Back/);
  assert.ok(!/disabled/.test(last));
});

test('step text is escaped when it contains markup', () => {
  const html = tourHtml(0, { esc: (value) => String(value).replace(/</g, '&lt;') });
  assert.match(html, /Join or create a class/);
  const injected = tourHtml(0, { esc: () => '<img src=x>' });
  // The helper is responsible for escaping; this only proves the title and body go through it.
  assert.equal((injected.match(/<img src=x>/g) || []).length, 2);
});

test('Escape closes the tour and Tab cycles through its buttons', () => {
  const calls = [];
  const escape = { key: 'Escape', preventDefault() { calls.push('escape'); } };
  assert.equal(handleKeys(escape, { querySelectorAll() { return []; } }, { onEscape: () => calls.push('close') }), true);
  assert.deepEqual(calls, ['escape', 'close']);

  const order = [];
  const first = { focus() { order.push('first'); } };
  const last = { focus() { order.push('last'); } };
  const root = {
    contains: (node) => node === first || node === last,
    querySelectorAll() { return [first, last]; },
  };
  first.hidden = false;
  last.hidden = false;
  const tab = { key: 'Tab', shiftKey: false, target: last, preventDefault() { order.push('wrap'); } };
  assert.equal(handleKeys(tab, root), true);
  assert.deepEqual(order, ['wrap', 'first']);
  const back = { key: 'Tab', shiftKey: true, target: first, preventDefault() { order.push('back'); } };
  assert.equal(handleKeys(back, root), true);
  assert.deepEqual(order, ['wrap', 'first', 'back', 'last']);
  assert.equal(handleKeys({ key: 'ArrowRight' }, root), false);
  assert.deepEqual(focusableNodes(root), [first, last]);
});

test('the app offers the tour once, and settings can start it again', () => {
  const app = fs.readFileSync(new URL('../src/app.js', import.meta.url), 'utf8');
  const html = fs.readFileSync(new URL('../index.html', import.meta.url), 'utf8');
  const styles = fs.readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  const sw = fs.readFileSync(new URL('../sw.js', import.meta.url), 'utf8');
  const settings = fs.readFileSync(new URL('../src/app.js', import.meta.url), 'utf8');
  assert.match(app, /from '\.\/tour\.js'/);
  assert.match(app, /function maybeOfferTour\(/);
  assert.match(app, /action === 'tour-replay'/);
  assert.match(app, /action === 'tour-skip'/);
  assert.match(app, /action === 'tour-next'/);
  assert.match(app, /Show the tour again/);
  assert.match(settings, /A short tour/);
  assert.match(html, /id="tour"/);
  assert.match(styles, /\.tour-dialog/);
  assert.match(styles, /min-height: var\(--tap\)/);
  assert.match(sw, /\/src\/tour\.js/);
  assert.ok(!/\u2014/.test(app));
});
