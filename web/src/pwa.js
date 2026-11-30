// Installing Lectio, working without a connection, and updating safely.
// The service worker (/sw.js) keeps only the app's own files. Nothing from the class service is ever kept
// there. This module registers it, tells the person when a new version is ready, and takes it only when
// they ask, so a recording or an upload in progress is never interrupted.

const listeners = new Set();
let options = { announce() {}, toast() {}, isBusy: () => false };
let installEvent = null;
let registration = null;
let version = '';
let waitingReady = false;
let reloadOffer = false;
let dismissed = false;
let refreshing = false;
let hadController = false;
let started = false;

const $ = (id) => document.getElementById(id);
const changed = () => listeners.forEach((listener) => { try { listener(pwaState()); } catch { /* a listener must never break the app */ } });

export function onPwaChange(listener) { listeners.add(listener); return () => listeners.delete(listener); }

export function isStandalone() {
  return Boolean(window.matchMedia?.('(display-mode: standalone)').matches || window.navigator.standalone === true);
}
// True when Lectio was opened as an app: installed and launched from the home screen, apps list or
// desktop shortcut, or opened through the manifest start address (/?source=pwa). A normal browser
// visit to the site is not an app launch, so the introduction page stays for it.
export function launchedAsApp(loc = window.location, standalone = isStandalone()) {
  if (standalone) return true;
  try { return new URLSearchParams(loc.search || '').get('source') === 'pwa'; } catch { return false; }
}
function isIos() {
  const ua = window.navigator.userAgent || '';
  return /iphone|ipad|ipod/i.test(ua) || (/Macintosh/.test(ua) && (window.navigator.maxTouchPoints || 0) > 1);
}

export function pwaState() {
  return {
    supported: 'serviceWorker' in navigator && window.isSecureContext,
    standalone: isStandalone(),
    canPrompt: Boolean(installEvent),
    ios: isIos(),
    version,
    updateReady: waitingReady || reloadOffer,
    offline: navigator.onLine === false,
  };
}

function showUpdateBar() {
  const bar = $('update-bar');
  if (!bar) return;
  const ready = waitingReady || reloadOffer;
  bar.hidden = !ready || dismissed;
  if (bar.hidden) return;
  $('update-text').textContent = reloadOffer
    ? 'Lectio was updated in another window. Reload to use the new version.'
    : 'A new version of Lectio is ready.';
  $('update-now').textContent = reloadOffer ? 'Reload' : 'Update now';
}

function showOfflineBar() {
  const bar = $('offline-bar');
  if (!bar) return;
  const offline = navigator.onLine === false;
  bar.hidden = !offline;
  if (offline) $('offline-text').textContent = 'You are offline. Lectio opened from this device, but lessons need a connection to load. Study packs you downloaded still open without one.';
}

function markUpdateReady() {
  if (!navigator.serviceWorker.controller) return; // the first install is not an update
  waitingReady = true;
  dismissed = false;
  showUpdateBar();
  options.announce('A new version of Lectio is ready. Choose Update now when you are ready.');
  changed();
}

function watch(reg) {
  if (reg.waiting) markUpdateReady();
  reg.addEventListener('updatefound', () => {
    const worker = reg.installing;
    if (!worker) return;
    worker.addEventListener('statechange', () => { if (worker.state === 'installed') markUpdateReady(); });
  });
}

function askVersion() {
  navigator.serviceWorker.controller?.postMessage({ type: 'GET_VERSION' });
}

export async function checkForUpdate() {
  if (!registration) return { checked: false };
  if (navigator.onLine === false) return { checked: false, offline: true };
  try { await registration.update(); } catch { return { checked: false }; }
  return { checked: true, updateReady: waitingReady };
}

export function applyUpdate() {
  if (reloadOffer) { window.location.reload(); return true; }
  if (options.isBusy()) {
    options.toast('Finish or stop your recording or upload first, then update.');
    return false;
  }
  const waiting = registration?.waiting;
  if (!waiting) { window.location.reload(); return true; }
  refreshing = true;
  options.announce('Updating Lectio.');
  waiting.postMessage({ type: 'SKIP_WAITING' });
  return true;
}

export function dismissUpdate() {
  dismissed = true;
  showUpdateBar();
  $('update-now')?.blur();
  changed();
}

export async function promptInstall() {
  if (!installEvent) return { outcome: 'unavailable' };
  const event = installEvent;
  installEvent = null;
  event.prompt();
  const choice = await event.userChoice.catch(() => ({ outcome: 'dismissed' }));
  changed();
  return choice;
}

export function initPwa(next = {}) {
  options = { ...options, ...next };
  if (started) return;
  started = true;

  window.addEventListener('beforeinstallprompt', (event) => { event.preventDefault(); installEvent = event; changed(); });
  window.addEventListener('appinstalled', () => { installEvent = null; options.announce('Lectio is installed.'); changed(); });
  window.addEventListener('offline', () => { showOfflineBar(); options.announce('You are offline.'); changed(); });
  window.addEventListener('online', () => { showOfflineBar(); options.announce('You are back online.'); changed(); checkForUpdate(); });
  showOfflineBar();

  if (!('serviceWorker' in navigator) || !window.isSecureContext) return;
  hadController = Boolean(navigator.serviceWorker.controller);
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (refreshing) { window.location.reload(); return; }
    if (hadController) { reloadOffer = true; dismissed = false; showUpdateBar(); changed(); }
    hadController = true;
    askVersion();
  });
  navigator.serviceWorker.addEventListener('message', (event) => {
    if (event.data && event.data.type === 'VERSION') { version = String(event.data.version || ''); changed(); }
  });
  navigator.serviceWorker.register('/sw.js', { scope: '/', updateViaCache: 'none' }).then((reg) => {
    registration = reg;
    watch(reg);
    askVersion();
    navigator.serviceWorker.ready.then(askVersion).catch(() => {});
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') checkForUpdate(); });
    setInterval(checkForUpdate, 20 * 60 * 1000);
    changed();
  }).catch(() => { /* the app works without it, just not offline */ });
}
