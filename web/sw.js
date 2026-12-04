/*
 * Lectio service worker.
 *
 * What it does: keeps the app's own files (the page, scripts, styles, fonts and icons) so the app opens
 * without a connection and opens quickly with a poor one.
 *
 * What it never does: it never stores, answers or changes anything from the class service. Lectures,
 * recordings, photos, graphs, members, invitations and study packs all go straight to the network every
 * time, so a classmate's change or a removed access is never hidden by an old copy. Requests that carry a
 * member token or invitation token, requests that are not plain GETs and requests to other sites are
 * left alone as well. Only the files listed in PRECACHE are ever stored.
 *
 * Updates: a new version is fetched in the background into its own cache and waits. The page offers it,
 * and it takes over only when the person agrees. Until then, the old version keeps serving all of its own
 * files, so a page never mixes old and new files. Run `node web/scripts/stamp-sw.mjs` after changing any
 * listed file. It writes VERSION, which is what tells browsers that something changed. A test fails when
 * VERSION is out of date.
 */
'use strict';

// PRECACHE-BEGIN
const PRECACHE = [
  '/',
  '/manifest.webmanifest',
  '/lectio-config.js',
  '/favicon.svg',
  '/src/app.js',
  '/src/share.js',
  '/src/account.js',
  '/src/board.js',
  '/src/tour.js',
  '/src/pwa.js',
  '/src/styles.css',
  '/src/vendor/qrcode.mjs',
  '/fonts/AtkinsonHyperlegibleNext-roman-latin.woff2',
  '/fonts/AtkinsonHyperlegibleNext-roman-latin-ext.woff2',
  '/fonts/AtkinsonHyperlegibleNext-italic-latin.woff2',
  '/fonts/AtkinsonHyperlegibleNext-italic-latin-ext.woff2',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-512.png',
  '/icons/apple-touch-icon.png',
];
// PRECACHE-END

const VERSION = '026ddad62f5d';
const CACHE_PREFIX = 'lectio-shell-';
const CACHE_NAME = CACHE_PREFIX + VERSION;
const SHELL = '/'; // the page. The file behind it is index.html.
const CREDENTIAL_HEADERS = ['x-member-token', 'x-invite-token', 'authorization'];
const PRECACHE_SET = new Set(PRECACHE);

/**
 * Decides what to do with a request: 'shell' (the app page), 'asset' (one listed file) or 'network'
 * (do not touch it). Everything that is not clearly part of the app's own files is 'network'.
 */
function route(request, origin) {
  if (!request || request.method !== 'GET') return 'network';
  let url;
  try { url = new URL(request.url); } catch (error) { return 'network'; }
  if (url.origin !== origin) return 'network';
  if (url.pathname.startsWith('/v1/')) return 'network';
  const header = (name) => (request.headers && typeof request.headers.get === 'function' ? request.headers.get(name) : null);
  if (CREDENTIAL_HEADERS.some((name) => header(name))) return 'network';
  if (header('range')) return 'network';
  if (request.mode === 'navigate') {
    return url.pathname === '/' || url.pathname === '/index.html' ? 'shell' : 'network';
  }
  if (url.search) return 'network';
  return url.pathname !== SHELL && PRECACHE_SET.has(url.pathname) ? 'asset' : 'network';
}

// Code is always fetched fresh when a new version is stored, so a stale browser copy is never baked in.
function precacheRequest(path) {
  return new Request(path, { cache: path === '/' || /\.(?:js|mjs|css|webmanifest)$/.test(path) ? 'reload' : 'default' });
}

if (typeof importScripts === 'function') {
  self.addEventListener('install', (event) => {
    // Nothing is skipped here. If any file fails, the install fails and the old version stays in charge.
    event.waitUntil((async () => {
      const cache = await caches.open(CACHE_NAME);
      try {
        await Promise.all(PRECACHE.map(async (path) => {
          const response = await fetch(precacheRequest(path));
          if (!response.ok) throw new Error(path + ' answered ' + response.status);
          // A page that was redirected cannot be used to answer a navigation, so keep a plain copy.
          const plain = response.redirected ? new Response(await response.blob(), { status: 200, headers: response.headers }) : response;
          await cache.put(path, plain);
        }));
      } catch (error) {
        await caches.delete(CACHE_NAME); // never keep a half-filled version
        throw error;
      }
    })());
  });

  self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
      const names = await caches.keys();
      await Promise.all(names.filter((name) => name.startsWith(CACHE_PREFIX) && name !== CACHE_NAME).map((name) => caches.delete(name)));
      await self.clients.claim();
    })());
  });

  self.addEventListener('message', (event) => {
    const type = event.data && event.data.type;
    if (type === 'SKIP_WAITING') self.skipWaiting();
    else if (type === 'GET_VERSION' && event.source) event.source.postMessage({ type: 'VERSION', version: VERSION });
  });

  self.addEventListener('fetch', (event) => {
    const kind = route(event.request, self.location.origin);
    if (kind === 'network') return;
    const path = kind === 'shell' ? SHELL : new URL(event.request.url).pathname;
    event.respondWith((async () => {
      const cache = await caches.open(CACHE_NAME);
      const hit = await cache.match(path);
      return hit || fetch(event.request);
    })());
  });
}

if (typeof module !== 'undefined' && module.exports) module.exports = { route, PRECACHE, VERSION, CACHE_PREFIX };
