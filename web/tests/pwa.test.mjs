// Installable app and service worker: what is kept, what is never kept, and how updates stay safe.
// Run with: node --test web/tests/pwa.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { stamp, readPrecache, fileFor } from '../scripts/stamp-sw.mjs';

const web = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (file) => fs.readFileSync(path.join(web, file), 'utf8');
const require = createRequire(import.meta.url);
const sw = require('../sw.js');
const ORIGIN = 'https://lectio.example';
const req = (url, extra = {}) => ({ method: 'GET', url: url.startsWith('http') ? url : ORIGIN + url, mode: 'cors', ...extra, headers: new Headers(extra.headers || {}) });

test('the service worker version matches the files it keeps', () => {
  const result = stamp({ write: false });
  assert.ok(result.upToDate, `sw.js says ${result.current} but the files hash to ${result.version}. Run node web/scripts/stamp-sw.mjs`);
  assert.match(result.version, /^[0-9a-f]{12}$/);
});

test('every kept file exists and none comes from the class service', () => {
  const list = readPrecache(read('sw.js'));
  assert.deepEqual(list, sw.PRECACHE);
  for (const item of list) {
    assert.ok(fs.existsSync(path.join(web, fileFor(item))), `${item} is listed but missing`);
    assert.ok(!item.startsWith('/v1/') && !/token|member|invite/i.test(item), `${item} must not be kept`);
  }
});

test('the page, scripts, styles and fonts it needs are all kept', () => {
  const kept = new Set(sw.PRECACHE);
  const missing = [];
  const need = (item, from) => { if (!kept.has(item)) missing.push(`${item} (from ${from})`); };
  // index.html: local scripts, styles, icons, manifest and preloads. Pictures and videos are fetched live.
  for (const match of read('index.html').matchAll(/(?:src|href)="(\/[^"#]*)"/g)) {
    const item = match[1];
    if (item.startsWith('/videos/') || item.startsWith('/assets/') || item === '/robots.txt' || item === '/privacy' || item === '/terms') continue; // pages the network serves
    need(item, 'index.html');
  }
  // Scripts import each other by relative path.
  const seen = new Set();
  const walk = (file) => {
    if (seen.has(file)) return; seen.add(file);
    need(file, 'a script import');
    for (const match of read(file.slice(1)).matchAll(/from\s+'(\.[^']+)'/g)) walk(path.posix.join(path.posix.dirname(file), match[1]));
  };
  walk('/src/app.js');
  for (const match of read('src/styles.css').matchAll(/url\("?(\/[^")]+)"?\)/g)) {
    if (!match[1].startsWith('/videos/') && !match[1].startsWith('/assets/')) need(match[1], 'styles.css');
  }
  assert.deepEqual(missing, []);
});

test('only the app files are ever handled, everything private goes to the network', () => {
  const r = (url, extra) => sw.route(req(url, extra), ORIGIN);
  // The class service, in every shape.
  assert.equal(r('/v1/lectures/lec_1'), 'network');
  assert.equal(r('/v1/media/ast_1'), 'network');
  assert.equal(r('/v1/lectures/lec_1/export'), 'network');
  assert.equal(r('https://lectio-api.onrender.com/v1/lectures/lec_1'), 'network');
  assert.equal(r('/index.html', { headers: { 'X-Member-Token': 'mem_x' } }), 'network');
  assert.equal(r('/src/app.js', { headers: { 'x-invite-token': 'tok_x' } }), 'network');
  assert.equal(r('/src/app.js', { headers: { Authorization: 'Bearer x' } }), 'network');
  // Anything that is not a plain GET.
  for (const method of ['POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'HEAD']) assert.equal(r('/src/app.js', { method }), 'network');
  // Other sites, ranges, queries, videos, pictures, the service worker itself, bad input.
  assert.equal(r('https://cdn.example/src/app.js'), 'network');
  assert.equal(r('/videos/lectio-hero.mp4', { headers: { Range: 'bytes=0-1' } }), 'network');
  assert.equal(r('/src/app.js?x=1'), 'network');
  assert.equal(r('/videos/lectio-hero.mp4'), 'network');
  assert.equal(r('/assets/unilag-lecture.jpg'), 'network');
  assert.equal(r('/sw.js'), 'network');
  assert.equal(r('/anything-else'), 'network');
  assert.equal(sw.route({ method: 'GET', url: 'not a url', headers: new Headers() }, ORIGIN), 'network');
  assert.equal(sw.route(null, ORIGIN), 'network');
  // The app itself.
  assert.equal(r('/', { mode: 'navigate' }), 'shell');
  assert.equal(r('/index.html', { mode: 'navigate' }), 'shell');
  assert.equal(r('/some/page', { mode: 'navigate' }), 'network');
  assert.equal(r('/src/app.js'), 'asset');
  assert.equal(r('/fonts/AtkinsonHyperlegibleNext-roman-latin.woff2'), 'asset');
  assert.equal(r('/manifest.webmanifest'), 'asset');
});

// A small stand-in for the browser, enough to run the worker's own handlers.
function runWorker({ failOn = null, existing = [] } = {}) {
  const store = new Map(existing.map((name) => [name, new Map([['/old', 'old']])]));
  const handlers = {};
  const calls = { skipWaiting: 0, claim: 0, fetched: [] };
  const caches = {
    async open(name) {
      if (!store.has(name)) store.set(name, new Map());
      const m = store.get(name);
      return { async put(k, v) { m.set(k, v); }, async match(k) { return m.get(k); } };
    },
    async keys() { return [...store.keys()]; },
    async delete(name) { return store.delete(name); },
  };
  const sandbox = {
    self: { location: { origin: ORIGIN }, addEventListener: (type, fn) => { handlers[type] = fn; }, skipWaiting: () => { calls.skipWaiting += 1; }, clients: { claim: async () => { calls.claim += 1; } } },
    caches,
    fetch: async (request) => {
      const url = typeof request === 'string' ? request : request.url;
      calls.fetched.push(url);
      if (failOn && url.endsWith(failOn)) return new Response('no', { status: 500 });
      return new Response('body of ' + url, { status: 200 });
    },
    importScripts: () => {}, Request: function (url, init) { return new Request(new URL(url, ORIGIN).href, init); }, Response, URL, Headers, console,
  };
  vm.runInNewContext(read('sw.js'), sandbox);
  const settle = async (type, event = {}) => {
    let pending = Promise.resolve();
    await handlers[type]({ waitUntil: (p) => { pending = p; }, ...event });
    await pending;
  };
  return { store, handlers, calls, settle, sandbox };
}

test('installing keeps every listed file and nothing else, and does not take over by itself', async () => {
  const worker = runWorker();
  await worker.settle('install');
  const names = [...worker.store.keys()];
  assert.equal(names.length, 1);
  assert.match(names[0], /^lectio-shell-[0-9a-f]{12}$/);
  assert.deepEqual([...worker.store.get(names[0]).keys()].sort(), [...sw.PRECACHE].sort());
  assert.equal(worker.calls.skipWaiting, 0, 'a new version must wait for the person');
  // Code is fetched fresh, so an old browser copy is never baked into the new version.
  const code = worker.calls.fetched.filter((url) => /\.(js|mjs|css|webmanifest)$/.test(url));
  assert.ok(code.length >= 4);
});

test('a failed install leaves no half-filled version behind', async () => {
  const worker = runWorker({ failOn: '/src/styles.css' });
  await assert.rejects(worker.settle('install'));
  assert.deepEqual([...worker.store.keys()], []);
});

test('activating removes older versions of its own cache and leaves other caches alone', async () => {
  const worker = runWorker({ existing: ['lectio-shell-aaaaaaaaaaaa', 'someone-elses-cache'] });
  await worker.settle('install');
  await worker.settle('activate');
  const names = [...worker.store.keys()].sort();
  assert.equal(names.length, 2);
  assert.ok(names.includes('someone-elses-cache'));
  assert.ok(!names.includes('lectio-shell-aaaaaaaaaaaa'));
  assert.equal(worker.calls.claim, 1);
});

test('requests are answered from the kept files, and class data is never answered or stored', async () => {
  const worker = runWorker();
  await worker.settle('install');
  const ask = async (request) => {
    let answered = null;
    worker.handlers.fetch({ request, respondWith: (p) => { answered = p; } });
    return answered ? (await answered).text() : null;
  };
  assert.equal(await ask(req('/', { mode: 'navigate' })), 'body of ' + ORIGIN + '/');
  assert.match(await ask(req('/src/app.js')), /src\/app\.js$/);
  const before = [...worker.store.get([...worker.store.keys()][0]).keys()].sort();
  for (const url of ['/v1/lectures/lec_1', '/v1/media/ast_1', 'https://lectio-api.onrender.com/v1/classes/cls_1']) {
    assert.equal(await ask(req(url, { headers: { 'X-Member-Token': 'mem_secret' } })), null);
    assert.equal(await ask(req(url)), null);
  }
  assert.equal(await ask(req('/v1/classes/join', { method: 'POST' })), null);
  const after = [...worker.store.get([...worker.store.keys()][0]).keys()].sort();
  assert.deepEqual(after, before, 'nothing was added to the cache');
});

test('a waiting version takes over only when the page asks', async () => {
  const worker = runWorker();
  await worker.settle('install');
  assert.equal(worker.calls.skipWaiting, 0);
  const replies = [];
  worker.handlers.message({ data: { type: 'GET_VERSION' }, source: { postMessage: (m) => replies.push(m) } });
  assert.equal(replies[0].type, 'VERSION');
  assert.match(replies[0].version, /^[0-9a-f]{12}$/);
  worker.handlers.message({ data: { type: 'SKIP_WAITING' } });
  assert.equal(worker.calls.skipWaiting, 1);
  worker.handlers.message({ data: { type: 'something else' } });
  assert.equal(worker.calls.skipWaiting, 1);
});

test('the worker source never stores a response outside install', () => {
  const source = read('sw.js');
  assert.equal((source.match(/\.put\(/g) || []).length, 1, 'only the install step may write to the cache');
  const install = source.slice(source.indexOf("addEventListener('install'"), source.indexOf("addEventListener('activate'"));
  assert.ok(install.includes('.put(') && !install.includes('skipWaiting'));
  assert.ok(!/localStorage|indexedDB|sessionStorage/.test(source));
});

test('the web app manifest is complete and its icons are real', () => {
  const manifest = JSON.parse(read('manifest.webmanifest'));
  assert.equal(manifest.name, 'Lectio');
  assert.ok(manifest.short_name && manifest.short_name.length <= 12);
  assert.equal(manifest.display, 'standalone');
  assert.equal(manifest.start_url, '/?source=pwa');
  assert.equal(manifest.scope, '/');
  assert.ok(!/#|token|member|invite/i.test(manifest.start_url), 'the start address must not carry anything private');
  for (const key of ['background_color', 'theme_color']) assert.match(manifest[key], /^#[0-9a-f]{6}$/i);
  const png = (file) => { const b = fs.readFileSync(path.join(web, file.slice(1))); assert.equal(b.toString('latin1', 1, 4), 'PNG'); return [b.readUInt32BE(16), b.readUInt32BE(20)]; };
  const find = (size, purpose) => manifest.icons.find((icon) => icon.sizes === `${size}x${size}` && icon.purpose === purpose);
  for (const [size, purpose] of [[192, 'any'], [512, 'any'], [512, 'maskable']]) {
    const icon = find(size, purpose);
    assert.ok(icon, `${size} ${purpose} icon`);
    assert.deepEqual(png(icon.src), [size, size]);
    assert.ok(sw.PRECACHE.includes(icon.src), `${icon.src} is kept for offline`);
  }
  assert.deepEqual(png('/icons/apple-touch-icon.png'), [180, 180]);
});

test('the page links the manifest, icons and colours', () => {
  const html = read('index.html');
  assert.match(html, /<link rel="manifest" href="\/manifest\.webmanifest"/);
  assert.match(html, /<link rel="apple-touch-icon" href="\/icons\/apple-touch-icon\.png"/);
  assert.match(html, /<meta name="theme-color" content="#[0-9a-f]{6}"/i);
  assert.match(html, /id="update-bar"/);
  assert.match(html, /id="offline-bar"/);
  assert.equal(JSON.parse(read('manifest.webmanifest')).theme_color, html.match(/name="theme-color" content="(#[0-9a-f]{6})"/i)[1]);
});

// ---- Opening as an installed app lands in the app, not on the introduction page.
import { launchedAsApp } from '../src/pwa.js';

test('the manifest opens the app directly and keeps the same app identity', () => {
  const manifest = JSON.parse(read('manifest.webmanifest'));
  assert.equal(manifest.id, '/', 'the id must not change, or installed copies would be treated as a different app');
  assert.equal(manifest.scope, '/');
  assert.equal(manifest.display, 'standalone');
  const start = new URL(manifest.start_url, ORIGIN);
  assert.equal(start.origin, ORIGIN);
  assert.ok(start.pathname.startsWith(manifest.scope), 'start_url must be inside scope');
  assert.equal(start.searchParams.get('source'), 'pwa', 'start_url must mark the launch as an app launch');
  assert.deepEqual(manifest.launch_handler, { client_mode: 'focus-existing' });
  // The service worker serves the page for that address too, so it opens offline.
  assert.equal(sw.route(req(manifest.start_url, { mode: 'navigate' }), ORIGIN), 'shell');
});

test('an app launch is told apart from a browser visit', () => {
  assert.equal(launchedAsApp({ search: '' }, false), false, 'a normal visit keeps the introduction page');
  assert.equal(launchedAsApp({ search: '?utm=1' }, false), false);
  assert.equal(launchedAsApp({ search: '?source=pwa' }, false), true, 'the manifest start address is an app launch');
  assert.equal(launchedAsApp({ search: '' }, true), true, 'display-mode standalone is an app launch, even for an old install');
  assert.equal(launchedAsApp({ search: '?source=web' }, false), false);
});

test('the app shows its own start screen instead of the introduction page, and Try on web goes into the app', () => {
  const app = read('src/app.js');
  assert.match(app, /const HOME_VIEW = APP_LAUNCH \? 'welcome' : 'landing'/);
  assert.match(app, /view: HOME_VIEW/);
  assert.match(app, /action === 'start-open'\) await openApp\(\)/);
  assert.match(app, /state\.view === 'welcome' \? renderWelcome\(\)/);
  // After leaving a class or on home, an installed app never goes back to the introduction page.
  assert.ok(!/setView\('landing'\);\s*\n\s*toast\('This browser has left the class/.test(app));
  // The introduction page stays reachable from the start screen.
  assert.match(app, /action === 'about'/);
});
