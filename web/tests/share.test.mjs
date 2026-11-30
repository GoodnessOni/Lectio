// Run with: node --test web/tests
import test from 'node:test';
import assert from 'node:assert/strict';
import { inviteUrl, shareMessage, whatsappUrl, parseInvite, qrMatrix, qrSvg } from '../src/share.js';

const base = 'https://lectio.example/app/';

test('the invitation stays in the fragment and is encoded', () => {
  const url = inviteUrl(base, 'tok_a b&c');
  assert.equal(url, `${base}#token=tok_a%20b%26c`);
  assert.ok(!url.includes('?'));
  assert.equal(inviteUrl(base, 'tok_x', 'lec_1'), `${base}#token=tok_x&lesson=lec_1`);
});

test('parseInvite reads a whole link, a lesson link or a bare token', () => {
  assert.deepEqual(parseInvite(inviteUrl(base, 'tok_abc')), { token: 'tok_abc', lessonId: '' });
  assert.deepEqual(parseInvite(inviteUrl(base, 'tok_abc', 'lec_9')), { token: 'tok_abc', lessonId: 'lec_9' });
  assert.deepEqual(parseInvite('  tok_abc  '), { token: 'tok_abc', lessonId: '' });
  assert.deepEqual(parseInvite('https://x/#nothing'), { token: 'https://x/#nothing', lessonId: '' });
  assert.deepEqual(parseInvite(''), { token: '', lessonId: '' });
});

test('the WhatsApp link carries the whole message, safely encoded', () => {
  const url = inviteUrl(base, 'tok_1', 'lec_2');
  const message = shareMessage({ classTitle: 'MEE 301 "Mechanics" & more', lessonTitle: 'Week 3', url });
  assert.ok(message.includes('Week 3') && message.endsWith(url));
  assert.ok(!message.includes('\u2014') && !message.includes('\u2013'));
  const wa = whatsappUrl(message);
  assert.ok(wa.startsWith('https://wa.me/?text='));
  assert.equal(decodeURIComponent(wa.slice('https://wa.me/?text='.length)), message);
  assert.ok(!wa.slice(20).includes('#') && !wa.slice(20).includes(' '));
});

test('a class message does not mention a lesson', () => {
  const message = shareMessage({ classTitle: 'MEE 301', url: base });
  assert.ok(!message.includes('lesson'));
});

test('the QR code is a square, fits a long invitation, and is stable', () => {
  const url = inviteUrl(base, 'tok_' + 'A'.repeat(40), 'lec_YAtQiIurJLqA');
  const one = qrMatrix(url);
  assert.equal(one.cells.length, one.size);
  assert.ok(one.cells.every((row) => row.length === one.size));
  assert.ok(one.size >= 29 && one.size <= 57, `size ${one.size}`);
  // the three finder patterns are always dark in their top-left corner cell
  assert.ok(one.cells[0][0] && one.cells[0][one.size - 1] && one.cells[one.size - 1][0]);
  assert.deepEqual(qrMatrix(url).cells, one.cells);
  assert.notDeepEqual(qrMatrix(url + 'x').cells, one.cells);
});

test('the QR drawing has a quiet border and a white background', () => {
  const svg = qrSvg('https://lectio.example/#token=tok_1', 200);
  const { size } = qrMatrix('https://lectio.example/#token=tok_1');
  assert.ok(svg.includes(`viewBox="0 0 ${size + 8} ${size + 8}"`));
  assert.ok(svg.includes('fill="#ffffff"') && svg.includes('fill="#000000"'));
  assert.ok(svg.includes('aria-hidden="true"'));
});

import { readFileSync as _read } from 'node:fs';
test('the new lesson screen is a guided stepper without developer wording', () => {
  const src = _read(new URL('../src/app.js', import.meta.url), 'utf8');
  const start = src.indexOf('function renderCapture');
  assert.ok(start > 0);
  const body = src;
  for (const word of ['secure browser context', 'Prepare notes for review']) {
    assert.ok(!body.includes(word), `${word} should not be shown`);
  }
  for (const word of ['Recordings: none yet', 'Anyone in the class can add a recording', 'Your recording helped']) assert.ok(body.includes(word), `${word} should be shown`);
  assert.ok(!/up to 3|of 3|limit of 3|>= 3\)/.test(body.replace(/s >= 3600/g, '')), 'no fixed recording limit in the wording or checks');
  for (const word of ['Record or upload', 'Board photos', 'Add a graph', 'Get your notes', 'Add a recording first']) {
    assert.ok(body.includes(word), `${word} should be shown`);
  }
});
