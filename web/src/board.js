// The words an AI read from a board photo. Plain text only: it is never run as code or as an instruction.
// The panel has one of five states: not read yet, reading, read, nothing readable, or it failed.

export const BOARD_POLL_MS = 4000;
export const BOARD_POLL_LIMIT = 45; // about three minutes, then the person is offered a retry

export function boardState(photo, { aiOn = false, stale = false } = {}) {
  const status = photo && photo.boardStatus;
  if (status === 'pending') return stale ? 'stale' : 'reading';
  if (status === 'read') return 'read';
  if (status === 'unreadable') return 'unreadable';
  if (status === 'failed') return 'failed';
  return aiOn ? 'unread' : 'off';
}

const COPY = {
  unread: { title: 'Not read yet', body: 'Lectio has not read the words on this photo yet.', action: 'Read the words on this photo' },
  reading: { title: 'Reading the board', body: 'This takes a few seconds. You can keep using Lectio.', action: '' },
  stale: { title: 'Taking longer than expected', body: 'The reading may have been interrupted. Try again.', action: 'Try again' },
  unreadable: { title: 'No writing found', body: 'Lectio could not make out any writing in this photo.', action: 'Try again' },
  failed: { title: 'Could not read this photo', body: 'Something went wrong while reading it. Your photo is safe. Try again in a moment.', action: 'Try again' },
  read: { title: 'Words on the board', body: '', action: 'Read it again' },
};

export function boardPanelHtml(photo, { esc, canRead = false, aiOn = false, stale = false, busy = false, message = '' }) {
  const state = boardState(photo, { aiOn, stale });
  if (state === 'off') return '';
  const id = esc(photo.id);
  const copy = COPY[state];
  const shownState = busy ? 'reading' : state;
  const title = busy ? COPY.reading.title : copy.title;
  const body = busy ? COPY.reading.body : copy.body;
  const text = state === 'read' && !busy
    ? `<div class="board-words" role="group" aria-label="Words read from this board photo: ${esc(photo.caption || photo.fileName || 'board photo')}" tabindex="0">${esc(photo.boardText || '')}</div><p class="board-note">Read by software, so check it against the photo.</p>`
    : '';
  const button = canRead && copy.action && !busy
    ? `<button class="button button-quiet button-small board-read" type="button" data-action="photo-read" data-photo="${id}">${esc(copy.action)}<span class="sr-only">: ${esc(photo.caption || photo.fileName || 'board photo')}</span></button>`
    : '';
  const problem = message ? `<p class="board-problem" role="alert">${esc(message)}</p>` : '';
  const live = shownState === 'reading' ? ' aria-busy="true"' : '';
  return `<div class="board-panel board-${shownState}" id="board-panel-${id}" role="group" aria-labelledby="board-title-${id}"${live}>
    <h3 class="board-title" id="board-title-${id}">${shownState === 'reading' ? '<span class="board-spinner" aria-hidden="true"></span>' : ''}${esc(title)}</h3>
    ${body ? `<p class="board-state" role="status">${esc(body)}</p>` : ''}
    ${text}${problem}${button}
  </div>`;
}

// One short line for small spaces, such as the photo thumbnails while adding a lesson.
export function boardBadge(photo, { aiOn = false, stale = false } = {}) {
  switch (boardState(photo, { aiOn, stale })) {
    case 'reading': return 'Reading the words on it';
    case 'read': return 'Words read from the board';
    case 'unreadable': return 'No writing found';
    case 'failed': return 'Could not read it';
    case 'stale': return 'Reading is taking long';
    default: return '';
  }
}
