// Optional sign-in helpers. Nothing here talks to the network and nothing here is needed to join a class.
// The page only shows any of this while the class service says sign-in is switched on.

export const KEYS = {
  device: 'lectio.deviceKey',
  account: 'lectio.account',
  promptUntil: 'lectio.savePromptUntil',
  intent: 'lectio.signinIntent',
};

function randomHex(bytes = 16) {
  const data = new Uint8Array(bytes);
  (globalThis.crypto || {}).getRandomValues?.(data);
  if (!data.some(Boolean)) for (let i = 0; i < bytes; i += 1) data[i] = Math.floor(Math.random() * 256);
  return [...data].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// One random name for this phone or browser. The service uses it to count devices.
export function deviceKey(storage) {
  try {
    const saved = storage.getItem(KEYS.device);
    if (saved && saved.length >= 16) return saved;
    const made = `dev-${randomHex(16)}`;
    storage.setItem(KEYS.device, made);
    return made;
  } catch {
    return `dev-${randomHex(16)}`;
  }
}

// A short plain name for this device, like "Chrome on Windows".
export function deviceLabel(ua = '') {
  const agent = String(ua);
  const browser = /Edg\//.test(agent) ? 'Edge' : /OPR\/|Opera/.test(agent) ? 'Opera' : /Firefox\//.test(agent) ? 'Firefox'
    : /Chrome\/|CriOS\//.test(agent) ? 'Chrome' : /Safari\//.test(agent) ? 'Safari' : 'Browser';
  const system = /Windows/.test(agent) ? 'Windows' : /Android/.test(agent) ? 'Android' : /iPhone|iPad|iPod/.test(agent) ? 'iPhone or iPad'
    : /Mac OS X|Macintosh/.test(agent) ? 'Mac' : /CrOS/.test(agent) ? 'Chromebook' : /Linux/.test(agent) ? 'Linux' : 'this device';
  return `${browser} on ${system}`;
}

// The address Supabase sends the person back to. It carries ?signin=1 so the page knows what happened.
export function redirectTarget(loc, asApp = false) {
  const params = new URLSearchParams();
  params.set('signin', '1');
  if (asApp) params.set('source', 'pwa');
  return `${loc.origin}${loc.pathname}?${params.toString()}`;
}

export function authorizeUrl(supabaseUrl, redirectTo) {
  const base = String(supabaseUrl || '').replace(/\/+$/, '');
  return `${base}/auth/v1/authorize?provider=google&redirect_to=${encodeURIComponent(redirectTo)}`;
}

// Supabase returns the short-lived sign-in in the part of the address after the #.
export function parseSignInHash(hash) {
  const text = String(hash || '').replace(/^#/, '');
  if (!text.includes('access_token=') && !text.includes('error=')) return null;
  const params = new URLSearchParams(text);
  const token = params.get('access_token');
  if (token) return { accessToken: token };
  return { error: params.get('error_description') || params.get('error') || 'The sign-in did not finish.' };
}

// The address to show after the sign-in details are removed from it.
export function cleanAddress(loc) {
  const params = new URLSearchParams(loc.search || '');
  params.delete('signin');
  const rest = params.toString();
  return `${loc.pathname}${rest ? `?${rest}` : ''}`;
}

// Progress is only worth a prompt once there is something to lose.
export function worthKeeping({ answered = 0, lessonsStudied = 0 } = {}) {
  return answered >= 1 || lessonsStudied >= 2;
}

export function promptDue(storage, now = Date.now()) {
  try {
    const until = Number(storage.getItem(KEYS.promptUntil) || 0);
    return !(until > now);
  } catch {
    return true;
  }
}

export function dismissPrompt(storage, now = Date.now(), days = 7) {
  try { storage.setItem(KEYS.promptUntil, String(now + days * 86400000)); } catch { /* private mode */ }
}

// Keys are 1 to 80 letters, digits and _ . : -
export function progressKey(lectureId, itemId) {
  const clean = (value) => String(value || '').replace(/[^A-Za-z0-9_.-]/g, '_');
  return `${clean(lectureId)}:${clean(itemId)}`.slice(0, 80);
}

export function loadAccount(storage) {
  try {
    const raw = JSON.parse(storage.getItem(KEYS.account) || 'null');
    return raw && typeof raw === 'object' ? { email: String(raw.email || ''), name: String(raw.name || '') } : null;
  } catch {
    return null;
  }
}

export function saveAccount(storage, account) {
  try {
    if (account) storage.setItem(KEYS.account, JSON.stringify({ email: account.email || '', name: account.name || '' }));
    else storage.removeItem(KEYS.account);
  } catch { /* private mode */ }
}

export function dayWord(count) {
  return `${count} ${count === 1 ? 'day' : 'days'}`;
}

// What an owner or editor should be told about keeping the role.
export function roleNotice(signIn, now = Date.now()) {
  if (!signIn || !signIn.required) return null;
  if (signIn.overdue) {
    return { tone: 'urgent', text: 'Your role is paused for now. You can still read and study everything. Sign in with Google to get your role back.' };
  }
  const due = Date.parse(signIn.dueAt || '');
  if (!Number.isFinite(due)) return { tone: 'soft', text: 'Sign in with Google to keep your role in this class.' };
  const days = Math.max(0, Math.ceil((due - now) / 86400000));
  return { tone: 'soft', text: `To keep your role in this class, sign in with Google within ${dayWord(days)}. Nothing you can read goes away if you wait.` };
}

export function shortDate(iso) {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return '';
  return when.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

// Copy and buttons for the Try on web / welcome start panel. Sign-in is offered only when the class service has it on.
export function entryCopy({ authEnabled = false } = {}) {
  return authEnabled
    ? 'Joining a class does not need an account. Sign in only to get your classes back on this phone.'
    : 'Join with a class invitation, or create a class for your student group. You do not need an account to join.';
}

export function entryActionsHtml({ authEnabled = false, canOpenClasses = false } = {}) {
  const signIn = !authEnabled
    ? ''
    : canOpenClasses
      ? '<button type="button" class="button button-quiet" data-action="view-classes">Your classes</button>'
      : '<button type="button" class="button button-quiet" data-action="account-signin" data-intent="restore">Sign in with Google</button>';
  return `<div class="start-actions"><button type="button" class="button button-gold" data-action="start-join">Join a class <span aria-hidden="true">↗</span></button><button type="button" class="button button-quiet" data-action="start-create">Create a class <span aria-hidden="true">＋</span></button>${signIn}</div><p class="start-note">${entryCopy({ authEnabled })}</p>`;
}

