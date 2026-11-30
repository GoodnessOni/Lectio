import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { boardState, boardPanelHtml, boardBadge, BOARD_POLL_LIMIT } from '../src/board.js';

const esc = (v = '') => String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const photo = (extra = {}) => ({ id: 'pho_1', fileName: 'board.jpg', caption: 'Slide 2', boardStatus: null, boardText: null, ...extra });
const panel = (p, o = {}) => boardPanelHtml(p, { esc, canRead: true, aiOn: true, ...o });

test('every state has a plain label', () => {
  assert.equal(boardState(photo(), { aiOn: true }), 'unread');
  assert.equal(boardState(photo({ boardStatus: 'pending' }), { aiOn: true }), 'reading');
  assert.equal(boardState(photo({ boardStatus: 'pending' }), { aiOn: true, stale: true }), 'stale');
  assert.equal(boardState(photo({ boardStatus: 'read' })), 'read');
  assert.equal(boardState(photo({ boardStatus: 'unreadable' })), 'unreadable');
  assert.equal(boardState(photo({ boardStatus: 'failed' })), 'failed');
  assert.match(panel(photo()), /Not read yet/);
  assert.match(panel(photo({ boardStatus: 'pending' })), /Reading the board/);
  assert.match(panel(photo({ boardStatus: 'failed' })), /Could not read this photo/);
  assert.match(panel(photo({ boardStatus: 'unreadable' })), /No writing found/);
  assert.match(panel(photo({ boardStatus: 'pending' }), { stale: true }), /Taking longer than expected/);
});

test('nothing is shown when board reading is off and the photo was never read', () => {
  assert.equal(panel(photo(), { aiOn: false }), '');
  assert.equal(boardBadge(photo(), { aiOn: false }), '');
  // A photo that was read earlier still shows its words.
  assert.match(panel(photo({ boardStatus: 'read', boardText: 'F = m a' }), { aiOn: false }), /F = m a/);
});

test('read words are escaped, shown as text and can be read again', () => {
  const html = panel(photo({ boardStatus: 'read', boardText: '<img src=x onerror=alert(1)> & "quote"' }));
  assert.ok(!html.includes('<img'));
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt; &amp; &quot;quote&quot;/);
  assert.match(html, /aria-label="Words read from this board photo: Slide 2"/);
  assert.ok(!/<section/.test(html), 'not a landmark, so many photos do not repeat one');
  assert.match(html, /data-action="photo-read" data-photo="pho_1"/);
  assert.match(html, /Read it again/);
  assert.match(html, /check it against the photo/);
});

test('the read button needs permission, and is hidden while reading', () => {
  assert.ok(!/data-action="photo-read"/.test(panel(photo(), { canRead: false })));
  assert.ok(!/data-action="photo-read"/.test(panel(photo({ boardStatus: 'pending' }))));
  assert.ok(!/data-action="photo-read"/.test(panel(photo({ boardStatus: 'read', boardText: 'x' }), { busy: true })));
  assert.match(panel(photo(), { busy: true }), /aria-busy="true"/);
});

test('a failure message is announced and the button names its photo for screen readers', () => {
  const html = panel(photo({ boardStatus: 'failed' }), { message: 'Check your connection.' });
  assert.match(html, /role="alert">Check your connection\./);
  assert.match(html, /<span class="sr-only">: Slide 2<\/span>/);
});

test('badge words and the app wiring', () => {
  assert.equal(boardBadge(photo({ boardStatus: 'read', boardText: 'x' }), { aiOn: true }), 'Words read from the board');
  assert.equal(boardBadge(photo({ boardStatus: 'pending' }), { aiOn: true }), 'Reading the words on it');
  assert.ok(BOARD_POLL_LIMIT * 4 >= 120);
  const app = fs.readFileSync(new URL('../src/app.js', import.meta.url), 'utf8');
  assert.match(app, /\/v1\/photos\/\$\{encodeURIComponent\(photoId\)\}\/read/);
  assert.match(app, /\/v1\/ai\/status/);
  assert.match(app, /action === 'photo-read'/);
  assert.ok(!/\u2014/.test(fs.readFileSync(new URL('../src/board.js', import.meta.url), 'utf8')));
});
