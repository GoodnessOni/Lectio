import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const read = (p) => fs.readFileSync(new URL(`../${p}`, import.meta.url), 'utf8');

test('privacy and terms exist, are plain, and have the same copy for Render', () => {
  for (const name of ['privacy', 'terms']) {
    const html = read(`${name}.html`);
    assert.equal(read(`${name}/index.html`), html);
    assert.ok(!/\u2014/.test(html), 'no em dashes');
    assert.match(html, /goodnessengine2008@gmail\.com/);
    assert.match(html, /<main id="main-content"/);
    assert.match(html, /href="\/src\/styles\.css"/);
  }
});

test('privacy covers what is stored, where, clean-up, owners, deletion, selling and storage', () => {
  const html = read('privacy.html');
  for (const word of ['Recordings', 'Board photos', 'display names', 'Device tokens', 'Google', 'progress', 'Supabase', 'Frankfurt', 'Render', 'Vercel', 'Groq', '24 hours', 'owner', 'delete', 'do not sell', 'do not show ads', 'local storage']) {
    assert.ok(html.toLowerCase().includes(word.toLowerCase()), `privacy mentions ${word}`);
  }
});

test('terms cover consent, acceptable use, owners, ownership, warranty, changes and contact', () => {
  const html = read('terms.html');
  for (const word of ['consent', 'Acceptable use', 'Class owners', 'Your content', 'No warranty', 'Changes', 'Contact']) {
    assert.ok(html.includes(word), `terms mention ${word}`);
  }
});

test('both pages open on Vercel without .html and the app links to them', () => {
  assert.equal(JSON.parse(read('vercel.json')).cleanUrls, true);
  assert.match(read('.vercelignore'), /^privacy\/$/m);
  const home = read('index.html');
  assert.match(home, /href="\/privacy"/);
  assert.match(home, /href="\/terms"/);
  const app = read('src/app.js');
  assert.match(app, /Privacy and terms/);
});

test('the service worker leaves these pages to the network', () => {
  const sw = read('sw.js');
  assert.ok(!/'\/privacy/.test(sw) && !/'\/terms/.test(sw));
});
