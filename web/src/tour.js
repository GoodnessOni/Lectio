// A short first-run tour. It lives only on this device: nothing here talks to the class service.

export const KEYS = { done: 'lectio.tourDone' };

export const STEPS = [
  {
    title: 'Join or create a class',
    body: 'If a classmate already set Lectio up, open the invitation they sent you. If you are starting the class record, create a class and share the invitation. If you already have classes on another phone, sign in with Google to get them back. You do not need an invitation to sign in.',
  },
  {
    title: 'Record a lecture',
    body: 'On the Recordings page, record the lecture on your phone, or upload a recording you already have. Anyone in the class can add a recording. Lectio keeps the clearest few and turns one into shared notes.',
  },
  {
    title: 'Add photos of the board',
    body: 'On the same page, add photos of the board. Lectio places them on the lesson timeline and reads the words on them, so you can search and study the writing as text. Always check the reading against the photo.',
  },
  {
    title: 'Read the notes and practice questions',
    body: 'Once a lesson is ready, open Lesson notes to read what was said, with links back to moments in the recording. Open Practice to try the questions, then check the answers and a short explanation.',
  },
  {
    title: 'Save your progress, if you want',
    body: 'You can use Lectio without signing in. To get your classes and answers back on a new phone, choose Sign in with Google on the start screen. This step is optional.',
  },
];

export function shouldShow(storage) {
  try {
    return storage.getItem(KEYS.done) !== '1';
  } catch {
    return true;
  }
}

export function markDone(storage) {
  try { storage.setItem(KEYS.done, '1'); } catch { /* private mode */ }
}

export function clearDone(storage) {
  try { storage.removeItem(KEYS.done); } catch { /* private mode */ }
}

export function clampStep(index) {
  const last = STEPS.length - 1;
  const value = Number(index);
  if (!Number.isFinite(value)) return 0;
  return Math.min(last, Math.max(0, Math.trunc(value)));
}

export function isLastStep(index) {
  return clampStep(index) === STEPS.length - 1;
}

const defaultEsc = (value = '') => String(value)
  .replace(/&/g, '&amp;')
  .replace(/</g, '&lt;')
  .replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;')
  .replace(/'/g, '&#39;');

export function tourHtml(stepIndex, { esc = defaultEsc } = {}) {
  const index = clampStep(stepIndex);
  const step = STEPS[index];
  const total = STEPS.length;
  const number = index + 1;
  const last = isLastStep(index);
  const back = index === 0
    ? '<button class="button button-quiet" type="button" data-action="tour-back" disabled>Back</button>'
    : '<button class="button button-quiet" type="button" data-action="tour-back">Back</button>';
  const forward = last
    ? '<button class="button button-gold" type="button" data-action="tour-done">Done</button>'
    : '<button class="button button-gold" type="button" data-action="tour-next">Next</button>';
  return `<section class="tour-dialog" role="dialog" aria-modal="true" aria-labelledby="tour-title" aria-describedby="tour-body">
    <button class="tour-close" type="button" data-action="tour-skip" aria-label="Skip the tour and close">×</button>
    <p class="tour-eyebrow" id="tour-progress">Step ${number} of ${total}</p>
    <h2 id="tour-title" tabindex="-1">${esc(step.title)}</h2>
    <p class="tour-body" id="tour-body">${esc(step.body)}</p>
    <div class="tour-actions">
      <button class="button button-quiet" type="button" data-action="tour-skip">Skip</button>
      <div class="tour-nav">${back}${forward}</div>
    </div>
  </section>`;
}

export function focusableNodes(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return [];
  return [...root.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])')]
    .filter((node) => !node.hidden && (typeof node.closest !== 'function' || !node.closest('[hidden]')));
}

// Escape closes the tour. Tab stays inside the dialog.
export function handleKeys(event, root, { onEscape } = {}) {
  if (!event || !root) return false;
  if (event.key === 'Escape') {
    event.preventDefault();
    onEscape?.();
    return true;
  }
  if (event.key !== 'Tab') return false;
  const focusable = focusableNodes(root);
  if (!focusable.length) return false;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  const active = event.target && root.contains(event.target) ? event.target : null;
  if (event.shiftKey && (active === first || !active)) {
    event.preventDefault();
    last.focus();
    return true;
  }
  if (!event.shiftKey && (active === last || !active)) {
    event.preventDefault();
    first.focus();
    return true;
  }
  return false;
}
