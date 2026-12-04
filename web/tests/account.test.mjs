import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {
  deviceKey, deviceLabel, authorizeUrl, redirectTarget, parseSignInHash, cleanAddress,
  worthKeeping, promptDue, dismissPrompt, progressKey, roleNotice, dayWord,
  entryCopy, entryActionsHtml,
} from '../src/account.js';

const memory = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };

test('device key is made once and kept', () => {
  const store = memory();
  const first = deviceKey(store);
  assert.ok(first.length >= 16);
  assert.equal(deviceKey(store), first);
});

test('device label is plain', () => {
  assert.equal(deviceLabel('Mozilla/5.0 (Linux; Android 13) AppleWebKit Chrome/120 Mobile Safari/537'), 'Chrome on Android');
  assert.equal(deviceLabel('Mozilla/5.0 (iPhone; CPU iPhone OS 17) Safari/605'), 'Safari on iPhone or iPad');
  assert.equal(deviceLabel(''), 'Browser on this device');
});

test('authorize and redirect addresses', () => {
  const back = redirectTarget({ origin: 'https://lectio-ng.vercel.app', pathname: '/' }, true);
  assert.equal(back, 'https://lectio-ng.vercel.app/?signin=1&source=pwa');
  const url = authorizeUrl('https://x.supabase.co/', back);
  assert.ok(url.startsWith('https://x.supabase.co/auth/v1/authorize?provider=google&redirect_to='));
  assert.ok(url.includes(encodeURIComponent(back)));
});

test('sign-in fragment is read and cleaned', () => {
  assert.deepEqual(parseSignInHash('#access_token=abc&token_type=bearer'), { accessToken: 'abc' });
  assert.match(parseSignInHash('#error=access_denied&error_description=No+thanks').error, /No thanks/);
  assert.equal(parseSignInHash('#section-2'), null);
  assert.equal(cleanAddress({ pathname: '/', search: '?signin=1&source=pwa' }), '/?source=pwa');
  assert.equal(cleanAddress({ pathname: '/', search: '?signin=1' }), '/');
});

test('prompt only after real progress, and stays away after Not now', () => {
  assert.equal(worthKeeping({}), false);
  assert.equal(worthKeeping({ answered: 1 }), true);
  assert.equal(worthKeeping({ lessonsStudied: 1 }), false);
  assert.equal(worthKeeping({ lessonsStudied: 2 }), true);
  const store = memory();
  const now = 1_000_000;
  assert.equal(promptDue(store, now), true);
  dismissPrompt(store, now);
  assert.equal(promptDue(store, now + 6 * 86400000), false);
  assert.equal(promptDue(store, now + 8 * 86400000), true);
});

test('progress keys fit the server rules', () => {
  const key = progressKey('lec_abc', 'q 1/2');
  assert.match(key, /^[A-Za-z0-9_.:-]{1,80}$/);
  assert.ok(progressKey('x'.repeat(100), 'y').length <= 80);
});

test('role notice words', () => {
  assert.equal(roleNotice(null), null);
  assert.equal(roleNotice({ required: false }), null);
  assert.match(roleNotice({ required: true, overdue: true }).text, /paused/);
  const now = Date.parse('2026-11-30T00:00:00Z');
  assert.match(roleNotice({ required: true, dueAt: '2026-12-30T00:00:00Z' }, now).text, /within 30 days/);
  assert.equal(dayWord(1), '1 day');
});

test('app gates every account feature on the server config', () => {
  const app = fs.readFileSync(new URL('../src/app.js', import.meta.url), 'utf8');
  assert.match(app, /function authOn\(/);
  assert.ok((app.match(/authOn\(\)/g) || []).length >= 8);
  for (const text of fs.readFileSync(new URL('../src/account.js', import.meta.url), 'utf8').match(/—/g) || []) assert.fail('em dash');
  assert.ok(!/—/.test(app));
});

test('the start panel offers optional Google sign-in and never requires an account', () => {
  assert.match(entryCopy({ authEnabled: true }), /Joining a class does not need an account/);
  assert.match(entryCopy({ authEnabled: true }), /Sign in only to get your classes back/);
  assert.match(entryCopy({ authEnabled: false }), /You do not need an account to join/);
  const on = entryActionsHtml({ authEnabled: true });
  assert.match(on, /data-action="start-join"/);
  assert.match(on, /data-action="start-create"/);
  assert.match(on, /data-action="account-signin" data-intent="restore">Sign in with Google/);
  assert.ok(!/There is no separate account signup/.test(on));
  const off = entryActionsHtml({ authEnabled: false });
  assert.ok(!/account-signin/.test(off));
  assert.ok(!/view-classes/.test(off));
  const opened = entryActionsHtml({ authEnabled: true, canOpenClasses: true });
  assert.match(opened, /data-action="view-classes">Your classes/);
  assert.ok(!/account-signin/.test(opened));
  const app = fs.readFileSync(new URL('../src/app.js', import.meta.url), 'utf8');
  assert.match(app, /acct\.entryActionsHtml/);
  assert.match(app, /action === 'view-classes'/);
  assert.ok(!/There is no separate account signup/.test(app));
  assert.ok(!/state\.auth\.restored\.length === 1/.test(app));
  assert.match(app, /You are signed in, and this account has no classes yet/);
  assert.ok(!/\u2014/.test(on + entryCopy({ authEnabled: true })));
});
