import { initPwa, pwaState, onPwaChange, promptInstall, applyUpdate, dismissUpdate, checkForUpdate, launchedAsApp } from './pwa.js';
import * as acct from './account.js';
import * as board from './board.js';
import { inviteUrl, shareMessage, whatsappUrl, parseInvite, qrSvg, qrPngBlob } from './share.js';
import * as tour from './tour.js';
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const STORE = {
  api: 'lectio.apiBaseUrl',
  token: 'lectio.inviteToken',
  classId: 'lectio.classId',
  name: 'lectio.displayName',
  memberToken: 'lectio.memberToken',
};
function consentGiven() { try { return sessionStorage.getItem('lectio.consent') === '1'; } catch { return false; } }
function setConsent(on) { try { if (on) sessionStorage.setItem('lectio.consent', '1'); else sessionStorage.removeItem('lectio.consent'); } catch { /* private mode */ } }
const APP_LAUNCH = launchedAsApp();
// Where "home" goes: an installed app never shows the introduction page, it shows the app's own start screen.
const HOME_VIEW = APP_LAUNCH ? 'welcome' : 'landing';
const state = {
  view: HOME_VIEW,
  opening: false,
  consentNeeded: false,
  lecture: null,
  classInfo: null,
  memberName: localStorage.getItem(STORE.name) || '',
  token: localStorage.getItem(STORE.token) || '',
  memberToken: localStorage.getItem(STORE.memberToken) || '',
  me: null,
  ai: { boardReading: false },
  boardBusy: new Set(),
  boardMessage: new Map(),
  boardStale: new Set(),
  boardPoll: null,
  auth: { config: null, account: acct.loadAccount(localStorage), token: '', busy: '', error: '', notice: '', restored: null, devices: null, limit: null, maxDevices: 3, confirmRemove: '' },
  progress: new Map(),
  progressLoaded: '',
  role: 'member',
  courses: [],
  courseEdit: null,
  members: [],
  lessonCourseId: '',
  review: null,
  flags: [],
  photoTried: new Set(),
  graphEdit: null,
  graphAudio: null,
  shareScope: 'class',
  shareConfirm: null,
  pendingLessonId: '',
  startedAtByFile: new WeakMap(),
  flagTarget: null,
  newerRevision: 0,
  versionTimer: null,
  reviewLoading: false,
  reviewShown: 120,
  confirmDiscard: false,
  focusSelector: '',
  apiBaseUrl: localStorage.getItem(STORE.api) || window.LECTIO_CONFIG?.apiBaseUrl || '',
  extraRecordings: [],
  extraPhotos: [],
  selectedRecordingId: null,
  activeSegmentId: null,
  activePhotoId: null,
  answers: {},
  currentModal: null,
  tour: { open: false, step: 0, opener: null, skipAuto: false },
  recording: null,
  recordTimer: null,
  recordElapsedTimer: null,
  recordBytes: 0,
  wakeLock: null,
  uploading: false,
  uploadStatus: '',
  recordStartedAt: null,
  audioObjectUrl: null,
  audioVariant: 'original',
  audioElement: null,
  mediaUrls: new Map(),
  message: '',
  localLectures: [],
  remoteLectures: [],
  lastJobPoll: null
};

function esc(value = '') {
  return String(value).replace(/[&<>"']/g, (ch) => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[ch]));
}
function toast(message) {
  const node = $('#toast');
  node.textContent = message;
  node.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => node.classList.remove('show'), 3200);
}
function apiBase() { return (state.apiBaseUrl || '').trim().replace(/\/$/, ''); }
function isApiMode() { return Boolean(apiBase()); }
function apiHeaders(extra = {}) {
  const headers = { ...extra };
  // A personal member token carries the role. The class invitation is only used until one exists.
  if (state.memberToken) headers['X-Member-Token'] = state.memberToken;
  else if (state.token) headers['X-Invite-Token'] = state.token;
  return headers;
}
async function apiRequest(path, options = {}) {
  if (!isApiMode()) throw new Error('Lectio is not connected to the class service. Ask the person maintaining this installation to check the connection settings.');
  const { noInviteToken = false, ...fetchOptions } = options;
  const url = `${apiBase()}${path}`;
  const headers = noInviteToken ? { ...(fetchOptions.headers || {}) } : apiHeaders(fetchOptions.headers || {});
  let response;
  try {
    response = await fetch(url, { ...fetchOptions, headers });
  } catch {
    const error = new Error('Lectio could not reach the class service. Check that the service address is correct, the server is running, and this website is allowed by the server CORS settings.');
    error.code = 'connection_lost';
    throw error;
  }
  if (!response.ok) {
    let message = `Lectio could not complete that request. Check your connection and try again.`;
    let code = 'request_failed';
    let details = null;
    try {
      const body = await response.json();
      details = body?.error?.details || null;
      message = body?.error?.message || message;
      code = body?.error?.code || code;
    } catch { /* response did not contain JSON */ }
    const err = new Error(message);
    err.code = code;
    err.status = response.status;
    err.details = details;
    throw err;
  }
  if (response.status === 204) return null;
  const contentType = response.headers.get('content-type') || '';
  return contentType.includes('application/zip') ? response.blob() : response.json();
}
async function apiMedia(assetId) {
  if (!isApiMode()) throw new Error('Connect to your class to access its source recording.');
  let response;
  try {
    response = await fetch(`${apiBase()}/v1/media/${encodeURIComponent(assetId)}`, { headers: apiHeaders() });
  } catch {
    throw new Error('The source file could not be reached. Check the class connection and try again.');
  }
  if (!response.ok) throw new Error('The source file could not be loaded. Check that you still have access to this class.');
  return URL.createObjectURL(await response.blob());
}
// Upload limits. The service is the authority; these checks only save a doomed upload.
const MAX_AUDIO_BYTES = 150 * 1024 * 1024;
const MAX_PHOTO_BYTES = 20 * 1024 * 1024;
const CHUNKED_UPLOAD_FROM_BYTES = 8 * 1024 * 1024;
// 32 kbps Opus or AAC is clear for speech and keeps a full lecture near 14 MB per hour.
const RECORDING_BITS_PER_SECOND = 32000;
function formatTime(seconds = 0) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2,'0');
  const ss = String(s % 60).padStart(2,'0');
  return s >= 3600 ? `${Math.floor(s / 3600)}:${mm}:${ss}` : `${String(Math.floor(s / 60)).padStart(2,'0')}:${ss}`;
}
function formatBytes(bytes) {
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(bytes >= 100 * 1024 * 1024 ? 0 : 1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}
function formatDate(dateString) {
  if (!dateString) return 'Date not set';
  return new Intl.DateTimeFormat('en-GB', { day:'numeric', month:'short', year:'numeric' }).format(new Date(`${dateString}T00:00:00`));
}
const ROLE_LABELS = { owner:'Owner', editor:'Editor', member:'Member' };
const ROLE_HELP = {
  owner: 'You can record and study, publish notes, add courses, invite classmates, and give classmates the editor role.',
  editor: 'You can record and study, publish notes, add courses and invite classmates.',
  member: 'You can record, upload and study every lesson. Editors publish the shared notes.'
};
const DAY_NAMES = { mon:'Monday', tue:'Tuesday', wed:'Wednesday', thu:'Thursday', fri:'Friday', sat:'Saturday', sun:'Sunday' };
const DAY_ORDER = Object.keys(DAY_NAMES);
function formatSlot(slot) {
  const when = `${DAY_NAMES[slot.day] || slot.day} ${slot.start} to ${slot.end}`;
  return slot.venue ? `${when}, ${slot.venue}` : when;
}
function classSubline(info) {
  return [info?.level, info?.department, info?.session].filter(Boolean).join('. ');
}
function canPublish() { return state.role === 'editor' || state.role === 'owner'; }
function isOwner() { return state.role === 'owner'; }
// Take the class, courses, lessons and the caller's role from a GET /v1/classes/{id} reply.
function applyClassData(data) {
  state.classInfo = data.class || state.classInfo;
  state.courses = data.courses || data.subjects || [];
  state.remoteLectures = data.lectures || [];
  state.role = data.me?.role || 'member';
  state.me = data.me || null;
  if (state.classInfo?.inviteToken) state.token = state.classInfo.inviteToken;
}
function saveMember(member) {
  if (!member) return;
  state.role = member.role || state.role;
  if (member.memberToken) {
    state.memberToken = member.memberToken;
    localStorage.setItem(STORE.memberToken, member.memberToken);
  }
}
function setView(view) {
  if (state.recording && view !== 'capture') stopRecording();
  if (!['notes','capture','quiz','offline','review'].includes(view)) $('#lecture-audio')?.pause();
  if ((view === 'people' || view === 'review') && !canPublish()) view = 'workspace';
  if (view === 'account' && !authOn()) view = state.classInfo ? 'workspace' : 'welcome';
  if ((view === 'review') !== (state.view === 'review') && state.audioObjectUrl) {
    // The review plays the draft's recording, which can differ from the published one.
    URL.revokeObjectURL(state.audioObjectUrl);
    state.audioObjectUrl = null;
  }
  if (view !== 'review') state.confirmDiscard = false;
  state.view = view;
  render();
  window.scrollTo({ top: 0, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  announceView();
}
// After a view change, put keyboard and screen reader focus on the new page heading.
function announceView() {
  const heading = state.view === 'landing' ? $('#landing-view h1') : $('#workspace-view h1');
  document.title = state.view === 'landing'
    ? 'Lectio | Keep the whole lesson'
    : `${heading?.textContent?.trim() || 'Workspace'} | Lectio`;
  if (!heading) return;
  heading.setAttribute('tabindex', '-1');
  heading.focus({ preventScroll: true });
}
function releaseMediaUrls() {
  stopGraphSound();
  state.audioElement?.pause();
  if (state.audioObjectUrl) URL.revokeObjectURL(state.audioObjectUrl);
  state.audioObjectUrl = null;
  state.audioVariant = 'original';
  state.activeSegmentId = null;
  state.activePhotoId = null;
  for (const url of state.mediaUrls.values()) URL.revokeObjectURL(url);
  state.mediaUrls.clear(); state.photoTried.clear();
  state.audioElement = null;
}
function allRecordings() {
  const base = state.lecture?.recordings || [];
  return [...base, ...state.extraRecordings];
}
function allPhotos() {
  return [...(state.lecture?.photos || []), ...state.extraPhotos];
}
function currentPublishedRecording() {
  const id = state.view === 'review' && state.review ? state.review.recordingId : state.lecture.selection?.recordingId;
  return allRecordings().find((recording) => recording.id === id) || null;
}
function selectedRecording() {
  return allRecordings().find((recording) => recording.id === state.selectedRecordingId) || null;
}
function getSegment(id) {
  const segments = state.view === 'review' && state.review ? state.review.transcript.segments : (state.lecture.transcript?.segments || []);
  return segments.find((segment) => segment.id === id) || null;
}
function lectureStatusLabel(status) {
  return ({ ready:'Ready to study', draft:'Needs a recording', processing:'Preparing lecture', failed:'Needs attention' })[status] || 'Not started';
}
function statusClass(status) {
  if (status === 'ready' || status === 'succeeded') return '';
  if (status === 'failed') return 'error';
  return 'warn';
}
function statusText() {
  const job = state.lecture.job;
  if (job?.status === 'running' || job?.status === 'queued') {
    const stages = { queued:'Waiting to process', ranking:'Comparing recordings', selecting:'Choosing a source', cleaning:'Reducing background noise', transcribing:'Preparing transcript', generating:'Creating notes and questions', review:'Waiting for editor review', done:'Ready to study' };
    return stages[job.stage] || 'Preparing lecture';
  }
  if (job?.status === 'failed' && state.lecture.status !== 'ready') return 'Needs attention';
  if (canPublish() && state.lecture.review?.available) return 'Draft waiting for review';
  const labels = { ready:'Ready to study', draft:'Needs a recording', processing:'Preparing lecture', failed:'Needs attention' };
  return labels[state.lecture.status] || 'Not started';
}
function updateLandingAccessNote() {
  const note = $('#class-access-note');
  if (!note) return;
  note.textContent = isApiMode()
    ? 'No separate account is needed. Join with the invitation shared by your class.'
    : 'No separate account is needed. Class invitations work once this website is connected to the shared Lectio service.';
}
function render() {
  const previousPlayer = $('#lecture-audio');
  const previousPlayback = previousPlayer ? {
    currentTime: previousPlayer.currentTime,
    paused: previousPlayer.paused,
    volume: previousPlayer.volume,
    playbackRate: previousPlayer.playbackRate,
    muted: previousPlayer.muted
  } : null;

  updateLandingAccessNote();
  const landing = $('#landing-view');
  const workspace = $('#workspace-view');
  landing.hidden = state.view !== 'landing';
  workspace.hidden = state.view === 'landing';
  const footer = $('#landing-footer'); if (footer) footer.hidden = state.view !== 'landing';
  document.body.classList.toggle('workspace-active', state.view !== 'landing');
  workspace.classList.toggle('workspace-welcome', state.view === 'welcome');
  if (state.view === 'landing') return;

  workspace.innerHTML = state.view === 'welcome' ? renderWelcome() : renderWorkspaceShell(renderViewContent());
  state.audioElement = $('#lecture-audio');
  if (state.view === 'notes' || state.view === 'capture') ensurePhotoImages();

  const nextPlayer = state.audioElement;
  if (nextPlayer && previousPlayback) {
    const restore = () => {
      if (!nextPlayer.isConnected) return;
      try {
        nextPlayer.volume = previousPlayback.volume;
        nextPlayer.playbackRate = previousPlayback.playbackRate;
        nextPlayer.muted = previousPlayback.muted;
        if (Number.isFinite(previousPlayback.currentTime) && previousPlayback.currentTime >= 0) {
          const maxTime = Number.isFinite(nextPlayer.duration) ? nextPlayer.duration : previousPlayback.currentTime;
          nextPlayer.currentTime = Math.min(previousPlayback.currentTime, maxTime);
        }
        if (!previousPlayback.paused) nextPlayer.play().catch(() => {});
      } catch { /* Metadata may not be ready yet; the loadedmetadata handler retries. */ }
    };
    if (nextPlayer.readyState >= 1) restore();
    else nextPlayer.addEventListener('loadedmetadata', restore, { once:true });
  }
  wireDynamicInputs();
  if (state.focusSelector) {
    const target = $(state.focusSelector);
    state.focusSelector = '';
    if (target) { target.setAttribute('tabindex', target.getAttribute('tabindex') ?? '-1'); target.focus({ preventScroll: true }); }
  }
  watchBoardReads();
}
function hasSavedClass() {
  return isApiMode() && Boolean(localStorage.getItem(STORE.classId) || state.memberToken || state.token);
}
// The app's own start screen. It shows while a saved class is reopening, and when there is no class yet
// it offers the two ways in. The introduction page is only for people visiting in a browser.
function renderWelcome() {
  const opening = state.opening;
  const body = opening
    ? `<p class="welcome-note" role="status">Opening your class...</p>`
    : (isApiMode()
      ? `<div class="welcome-actions"><button type="button" class="button button-gold" data-action="start-join">Join a class <span>↗</span></button><button type="button" class="button button-quiet" data-action="start-create">Create a class <span>＋</span></button></div>${authOn() && !state.auth.account ? '<button type="button" class="inline-link welcome-restore" data-action="account-signin" data-intent="restore">New phone? Restore my classes</button>' : ''}<p class="welcome-note">Use your class invitation, or create a class for your student group. There is no separate account signup.</p>`
      : `<p class="welcome-note">The shared class service is not connected at this address yet.</p><div class="welcome-actions"><button type="button" class="button button-quiet" data-action="modal-settings">Connection details</button></div>`);
  return `<section class="workspace-main welcome-main"><div class="welcome-card"><p class="eyebrow">LECTIO</p><h1>${opening ? 'Welcome back' : 'Open your class'}</h1>${body}<button type="button" class="inline-link welcome-about" data-action="about">About Lectio</button></div></section>`;
}
function renderWorkspaceShell(content) {
  const nav = [
    ['workspace','Class home'], ['notes','Lesson notes'], ['capture','Recordings'], ['quiz','Practice'], ['offline','Offline study']
  ];
  if (canPublish() && (state.lecture?.review?.available || state.view === 'review')) nav.splice(3, 0, ['review', 'Review draft']);
  if (canPublish()) nav.push(['people','People and roles']);
  if (authOn()) nav.push(['account','Account']);
  const courseLabel = state.classInfo?.name || state.classInfo?.title || 'Your class';
  return `
    <div class="workspace-rail">
      <div class="rail-course"><strong>${esc(courseLabel)}</strong><span class="role-pill" data-role="${esc(state.role)}">Your role: ${esc(ROLE_LABELS[state.role] || 'Member')}</span></div>
      <nav class="rail-nav" aria-label="Course navigation">
        ${nav.map(([view,label]) => `<button class="${state.view === view ? 'active' : ''}" data-action="view" data-view="${view}" ${state.view === view ? 'aria-current="page"' : ''}>${label}</button>`).join('')}
      </nav>
      ${canPublish() && isApiMode() ? '<button class="rail-share" type="button" data-action="share-open">Share with classmates</button>' : ''}
      <div class="rail-bottom"><div class="rail-access"><b>${isApiMode() ? 'Class connected' : 'Connection unavailable'}</b>${isApiMode() ? 'Your access to this class is saved on this device.' : 'Reconnect the shared Lectio service before recording or uploading.'}</div><button class="rail-setup-link" data-action="view" data-view="settings">Advanced</button></div>
    </div>
    <section class="workspace-main">${renderUpdateBanner()}${content}</section>
    ${renderAudioDock()}
  `;
}
function renderViewContent() {
  if (state.view === 'workspace') return renderOverview();
  if (state.view === 'capture') return state.lecture ? renderCapture() : renderNoLecture('Capture a lecture');
  if (state.view === 'notes') return state.lecture ? renderNotes() : renderNoLecture('Verified notes');
  if (state.view === 'quiz') return state.lecture ? renderQuiz() : renderNoLecture('Practice questions');
  if (state.view === 'offline') return state.lecture ? renderOffline() : renderNoLecture('Offline study pack');
  if (state.view === 'settings') return renderSettings();
  if (state.view === 'account') return renderAccount();
  if (state.view === 'people') return renderPeople();
  if (state.view === 'review') return state.lecture ? renderReview() : renderNoLecture('Review before publishing');
  return renderOverview();
}
function renderWorkspaceHeader(title, sub, actions = '') {
  const inLesson = ['notes','capture','quiz','offline','review'].includes(state.view) && state.lecture;
  const context = inLesson
    ? [state.lecture.courseCode || state.lecture.subjectCode, state.classInfo?.name || state.classInfo?.title].filter(Boolean).join('. ')
    : (state.classInfo?.name || state.classInfo?.title || '');
  return `<div class="workspace-head"><div>${context ? `<p class="workspace-context">${esc(context)}</p>` : ''}<h1>${title}</h1><p>${sub}</p></div><div class="head-actions">${actions}</div></div>`;
}
function renderAudioDock() {
  const lectureViews = ['notes','capture','quiz','offline','review'];
  if (!state.lecture || !lectureViews.includes(state.view)) return '';
  const originalAvailable = Boolean(audioAssetId('original'));
  const cleanedAvailable = Boolean(audioAssetId('cleaned'));
  if (!originalAvailable && !cleanedAvailable && !state.audioObjectUrl) return '';
  const recording = currentPublishedRecording();
  const title = recording?.fileName || 'Lecture recording';
  const audioControls = state.audioObjectUrl
    ? `<audio id="lecture-audio" controls preload="metadata" src="${esc(state.audioObjectUrl)}" aria-label="Lecture audio playback"></audio>`
    : `<button class="audio-dock-load" type="button" data-action="audio-load">Load recording</button>`;
  return `<aside class="lecture-audio-dock" aria-label="Persistent lecture audio player">
    <div class="audio-dock-source"><strong title="${esc(title)}">${esc(title)}</strong></div>
    <div class="audio-dock-controls">
      <div class="audio-dock-variants" role="group" aria-label="Audio version">
        ${originalAvailable ? `<button type="button" class="${state.audioVariant === 'original' ? 'active' : ''}" data-action="audio-variant" data-variant="original" aria-pressed="${state.audioVariant === 'original'}">Original</button>` : ''}
        ${cleanedAvailable ? `<button type="button" class="${state.audioVariant === 'cleaned' ? 'active' : ''}" data-action="audio-variant" data-variant="cleaned" aria-pressed="${state.audioVariant === 'cleaned'}">Noise-reduced</button>` : ''}
      </div>
      ${audioControls}
    </div>
  </aside>`;
}

function renderNoLecture(title) {
  return `${renderWorkspaceHeader(title, 'Choose a lesson from this class or create one to begin.', '')}
    <div class="empty-state no-lecture"><h2>No lesson selected.</h2><p>Choose a lesson from the class home, or create the first lesson for this class. Recording, notes and practice become available when a lesson exists.</p>${isApiMode() ? '<button class="button button-gold button-small" data-action="lecture-create">Create lesson</button>' : '<button class="button button-gold button-small" data-action="view" data-view="settings">Connection details</button>'}<button class="inline-link" data-action="view" data-view="workspace">Back to class home</button></div>`;
}
function lessonRows() {
  const rows = [];
  const known = new Set();
  for (const row of state.remoteLectures) {
    rows.push(state.lecture?.id === row.id ? { ...row, ...state.lecture } : row);
    known.add(row.id);
  }
  if (state.lecture?.id && !known.has(state.lecture.id)) rows.push(state.lecture);
  return rows;
}
function renderLessonRow(lecture) {
  const count = lecture.recordings?.length;
  const detail = count == null ? formatDate(lecture.lectureDate) : `${formatDate(lecture.lectureDate)}. ${count} ${count === 1 ? 'recording' : 'recordings'}`;
  return `<div class="lecture-row"><button class="lecture-open" data-action="open-lecture" data-id="${esc(lecture.id)}"><h3>${esc(lecture.title)}</h3><p>${detail}</p></button><div class="row-status">${esc(lectureStatusLabel(lecture.status))}</div></div>`;
}
function renderCourseMeta(course) {
  const bits = [];
  if (course.lecturer) bits.push(`Lecturer: ${esc(course.lecturer)}`);
  if (course.units != null) bits.push(`${esc(course.units)} ${Number(course.units) === 1 ? 'unit' : 'units'}`);
  const times = (course.schedule || []).map((slot) => `<li>${esc(formatSlot(slot))}</li>`).join('');
  return `${bits.length ? `<p class="course-meta">${bits.join('. ')}</p>` : ''}${times ? `<ul class="course-times" aria-label="Weekly times for ${esc(course.code)}">${times}</ul>` : ''}`;
}
function renderTimetable() {
  const entries = [];
  for (const course of state.courses) for (const slot of course.schedule || []) entries.push({ course, slot });
  if (!entries.length) return '';
  entries.sort((a, b) => DAY_ORDER.indexOf(a.slot.day) - DAY_ORDER.indexOf(b.slot.day) || a.slot.start.localeCompare(b.slot.start));
  const days = DAY_ORDER.filter((day) => entries.some((entry) => entry.slot.day === day));
  const body = days.map((day) => `<div class="timetable-day"><h3>${esc(DAY_NAMES[day])}</h3><ul>${entries.filter((entry) => entry.slot.day === day).map(({ course, slot }) => `<li><span class="timetable-time">${esc(slot.start)} to ${esc(slot.end)}</span> <b>${esc(course.code)}</b>${slot.venue ? ` <span class="timetable-venue">${esc(slot.venue)}</span>` : ''}</li>`).join('')}</ul></div>`).join('');
  return `<aside class="side-note timetable" aria-labelledby="timetable-heading"><span class="note-heading" id="timetable-heading">Weekly timetable</span>${body}</aside>`;
}
function renderOverview() {
  const rows = lessonRows();
  const courses = state.courses;
  const firstId = courses[0]?.id || '';
  const actions = `${canPublish() ? '<button class="button button-quiet button-small" data-action="course-create">Add a course</button>' : ''}${courses.length ? '<button class="button button-gold button-small" data-action="lecture-create">Add a lesson <span aria-hidden="true">＋</span></button>' : ''}`;
  const subline = classSubline(state.classInfo);
  const sub = `${subline ? `${esc(subline)}. ` : ''}Signed in as ${esc(state.memberName || 'a class member')}. ${esc(ROLE_LABELS[state.role] || 'Member')}.`;
  const groups = courses.map((course) => {
    const own = rows.filter((row) => (row.courseId || row.subjectId || firstId) === course.id);
    const heading = `${esc(course.code)}${course.title && course.title !== course.code ? ` <span class="subject-title">${esc(course.title)}</span>` : ''}`;
    return `<section class="subject-group" aria-labelledby="course-${esc(course.id)}">
      <div class="section-title"><div><h2 id="course-${esc(course.id)}">${heading}</h2>${renderCourseMeta(course)}<p>${own.length} ${own.length === 1 ? 'lesson' : 'lessons'}. One published record for everyone in this class.</p></div><div class="row-actions"><button class="button button-quiet button-small" data-action="lecture-create" data-course-id="${esc(course.id)}">Add a lesson here</button>${canPublish() ? `<button class="button button-quiet button-small" data-action="course-edit" data-course-id="${esc(course.id)}">Edit course<span class="sr-only"> ${esc(course.code)}</span></button>` : ''}</div></div>
      <div class="lecture-list">${own.length ? own.map(renderLessonRow).join('') : `<div class="empty-state"><h3>No lessons in this course yet.</h3><p>Create the first lesson, then invite classmates to contribute recordings.</p></div>`}</div>
    </section>`;
  }).join('') || `<section class="subject-group"><div class="empty-state"><h2>No courses yet.</h2><p>${canPublish() ? 'Add the courses your class takes this semester, each with its weekly times. Lessons are recorded inside a course.' : 'An editor or the owner adds the courses. Lessons are recorded inside a course.'}</p>${canPublish() ? '<button class="button button-gold button-small" type="button" data-action="course-create">Add the first course</button>' : ''}</div></section>`;
  const invite = canPublish()
    ? `<span class="note-heading">Class invitation</span><p>Send the invitation by WhatsApp, copy the link, or show a QR code. They join as members and can record and study straight away. You can give a classmate the editor role later.</p><button class="button button-gold button-small" type="button" data-action="share-open">Share with classmates</button>`
    : `<span class="note-heading">Bringing in classmates</span><p>Ask an editor or the owner for the class invitation.</p>`;
  return `${renderWorkspaceHeader(esc(state.classInfo?.name || state.classInfo?.title || 'Class home'), sub, actions)}
    ${renderSavePrompt('home')}
    <div class="overview-grid">
      <div class="subject-list">${groups}</div>
      <div class="side-stack">
        <aside class="side-note" aria-labelledby="role-heading"><span class="note-heading" id="role-heading">Your role: ${esc(ROLE_LABELS[state.role] || 'Member')}</span><p>${esc(ROLE_HELP[state.role] || ROLE_HELP.member)}</p></aside>
        ${renderTimetable()}
        <aside class="side-note">${invite}</aside>
      </div>
    </div>`;
}
async function loadMembers() {
  if (!isApiMode() || !state.classInfo || !canPublish()) return;
  try {
    const data = await apiRequest(`/v1/classes/${encodeURIComponent(state.classInfo.id)}/members`);
    state.members = data.members || [];
  } catch (error) { toast(error.message); }
  if (state.view === 'people') render();
}
function renderPeople() {
  const owner = isOwner();
  const rows = state.members.map((member) => {
    const control = owner && member.role !== 'owner'
      ? `<label class="role-select"><span class="sr-only">Role for ${esc(member.displayName)}</span><select class="input" data-role-for="${esc(member.displayName)}"><option value="member" ${member.role === 'member' ? 'selected' : ''}>Member</option><option value="editor" ${member.role === 'editor' ? 'selected' : ''}>Editor</option></select></label>`
      : `<span class="role-pill" data-role="${esc(member.role)}">${esc(ROLE_LABELS[member.role] || member.role)}</span>`;
    return `<li class="people-row"><div><strong>${esc(member.displayName)}</strong><small>Joined ${formatDate(String(member.joinedAt || '').slice(0, 10))}</small></div>${control}</li>`;
  }).join('');
  return `${renderWorkspaceHeader('People and roles', owner ? 'Choose who can publish notes for this class.' : 'Everyone in this class and what they can do.', '')}
    <div class="people-layout">
      <div>
        <ul class="people-list" aria-label="Class members">${rows || '<li class="people-row"><div><strong>Loading members.</strong></div></li>'}</ul>
        <p class="microcopy people-status" id="people-status" role="status"></p>
      </div>
      <aside class="side-note"><span class="note-heading">What each role can do</span>
        <dl class="role-defs"><dt>Member</dt><dd>${esc(ROLE_HELP.member)}</dd><dt>Editor</dt><dd>${esc(ROLE_HELP.editor)}</dd><dt>Owner</dt><dd>${esc(ROLE_HELP.owner)}</dd></dl>
        <p class="microcopy">${owner ? 'Only the owner changes roles. The owner role cannot be changed.' : 'Only the owner changes roles.'}</p>
      </aside>
    </div>`;
}
async function changeRole(name, role, select) {
  const status = $('#people-status');
  try {
    await apiRequest(`/v1/classes/${encodeURIComponent(state.classInfo.id)}/members`, { method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ displayName:name, role }) });
    state.members = state.members.map((member) => member.displayName === name ? { ...member, role } : member);
    if (status) status.textContent = `${name} is now ${ROLE_LABELS[role].toLowerCase() === 'editor' ? 'an editor' : 'a member'}.`;
  } catch (error) {
    if (status) status.textContent = error.message;
    const previous = state.members.find((member) => member.displayName === name)?.role;
    if (select && previous) select.value = previous;
  }
}
const FLAG_REASONS = { wrong:'The note is wrong', unclear:'The note is unclear', missing_source:'The source does not support it', other:'Something else' };
const FLAG_OUTCOMES = { kept:'Kept as it is', will_reprocess:'To be fixed in a new version', replaced:'Replaced by a newer version' };
function myFlagFor(noteId) {
  return (state.lecture?.flags?.mine || []).filter((flag) => flag.noteId === noteId).sort((a, b) => (a.status === 'open' ? -1 : 1) - (b.status === 'open' ? -1 : 1))[0] || null;
}
function renderNoteFlag(note) {
  if (!state.lecture?.revision || !isApiMode()) return '';
  const mine = myFlagFor(note.id);
  const openCount = canPublish() ? (state.lecture.flags?.byNote?.[note.id] || 0) : 0;
  const badge = openCount ? `<span class="flag-count">${openCount} open ${openCount === 1 ? 'flag' : 'flags'}</span>` : '';
  let status = '';
  if (mine?.status === 'open') status = `<span class="flag-status">You flagged this note. An editor has not replied yet.</span>`;
  else if (mine?.status === 'resolved') status = `<span class="flag-status">Your flag was closed: ${esc((FLAG_OUTCOMES[mine.outcome] || 'closed').toLowerCase())}.</span>`;
  const action = mine?.status === 'open' ? '' : `<button class="inline-link flag-button" type="button" data-action="flag-open" data-note="${esc(note.id)}">Flag this note<span class="sr-only">: ${esc(note.heading)}</span></button>`;
  return `<div class="note-flag">${action}${badge}${status}</div>`;
}
async function loadFlags() {
  if (!isApiMode() || !state.lecture || !canPublish() || !state.lecture.revision) { state.flags = []; return; }
  try {
    const data = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/flags?status=open`);
    state.flags = data.flags || [];
    if (state.view === 'notes') render();
  } catch (error) { toast(error.message); }
}
function renderFlagPanel() {
  if (!canPublish() || !state.lecture?.revision) return '';
  const rows = state.flags.map((flag) => `<li class="flag-item">
      <div class="flag-head"><strong>${esc(flag.noteHeading || 'A note')}</strong><span class="marker-tag">${esc(FLAG_REASONS[flag.reason] || flag.reason)}</span></div>
      <p class="flag-meta">${esc(flag.createdBy)} flagged this on ${formatDate(String(flag.createdAt || '').slice(0, 10))}, on revision ${esc(flag.revision)}.</p>
      ${flag.comment ? `<p class="flag-comment">${esc(flag.comment)}</p>` : '<p class="flag-meta">No comment was added.</p>'}
      <label class="marker-field"><span class="field-label">Reply (optional)</span><input class="input" id="flag-note-${esc(flag.id)}" maxlength="280" placeholder="For example: checked against the recording at 12:40" /></label>
      <div class="record-row">
        <button class="button button-quiet button-small" type="button" data-action="flag-resolve" data-flag-id="${esc(flag.id)}" data-outcome="kept">Close: the note is correct<span class="sr-only"> (${esc(flag.noteHeading || 'note')})</span></button>
        <button class="button button-quiet button-small" type="button" data-action="flag-resolve" data-flag-id="${esc(flag.id)}" data-outcome="will_reprocess">Close: I will process this lesson again<span class="sr-only"> (${esc(flag.noteHeading || 'note')})</span></button>
      </div>
    </li>`).join('');
  const open = state.flags.length;
  return `<section class="flag-panel" aria-labelledby="flag-panel-heading">
    <h2 id="flag-panel-heading" tabindex="-1">Flags from the class (${open} open)</h2>
    ${open ? `<ul class="flag-list">${rows}</ul>` : '<p class="microcopy">Nobody has flagged a note in this version. Classmates can flag a note that looks wrong or unclear, and it appears here.</p>'}
    <p class="microcopy" id="flag-status" role="status" aria-live="polite"></p>
  </section>`;
}
async function createFlag() {
  const target = state.flagTarget;
  if (!target) return;
  const reason = $('#flag-reason').value;
  const comment = $('#flag-comment').value.trim();
  try {
    const data = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/flags`, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ noteId:target.id, reason, comment }) });
    const mine = state.lecture.flags?.mine || [];
    state.lecture.flags = { ...(state.lecture.flags || { open:null, byNote:{} }), mine:[{ id:data.flag.id, noteId:data.flag.noteId, status:'open', reason:data.flag.reason, outcome:null }, ...mine] };
    if (canPublish()) { await loadFlags(); const by = { ...(state.lecture.flags.byNote || {}) }; by[target.id] = (by[target.id] || 0) + 1; state.lecture.flags.byNote = by; state.lecture.flags.open = (state.lecture.flags.open || 0) + 1; }
    state.flagTarget = null;
    closeModal();
    render();
    toast('Thank you. An editor will see your flag.');
  } catch (error) { showInlineError(error.message); }
}
async function resolveFlag(flagId, outcome) {
  const note = $(`#flag-note-${flagId}`)?.value.trim() || '';
  try {
    await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/flags/${encodeURIComponent(flagId)}/resolve`, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ outcome, note }) });
    const closed = state.flags.find((flag) => flag.id === flagId);
    state.flags = state.flags.filter((flag) => flag.id !== flagId);
    if (closed && state.lecture.flags) {
      const by = { ...(state.lecture.flags.byNote || {}) };
      by[closed.noteId] = Math.max(0, (by[closed.noteId] || 1) - 1);
      if (!by[closed.noteId]) delete by[closed.noteId];
      state.lecture.flags = { ...state.lecture.flags, byNote:by, open:Math.max(0, (state.lecture.flags.open || 1) - 1) };
    }
    state.focusSelector = '#flag-panel-heading';
    render();
    const status = $('#flag-status'); if (status) status.textContent = 'Flag closed.';
  } catch (error) {
    const status = $('#flag-status'); if (status) status.textContent = error.message;
  }
}
// A reader who keeps a lesson open is told when an editor publishes a newer version.
async function checkForNewerVersion() {
  if (!isApiMode() || !state.lecture?.id || document.hidden || state.view === 'landing') return;
  try {
    const response = await fetch(`${apiBase()}/v1/lectures/${encodeURIComponent(state.lecture.id)}/version`, { cache:'no-store' });
    if (!response.ok) return;
    const latest = await response.json();
    const newer = Number(latest.revision) > Number(state.lecture.revision || 0) ? Number(latest.revision) : 0;
    if (newer !== state.newerRevision) {
      state.newerRevision = newer;
      render();
      const live = $('#version-live');
      if (live) live.textContent = newer ? `A newer version of these notes is available, revision ${newer}.` : '';
    }
  } catch { /* Offline or unreachable: say nothing, the notes on screen are still valid. */ }
}
async function loadNewerVersion() {
  const fresh = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}`);
  releaseMediaUrls();
  state.lecture = fresh.lecture;
  state.newerRevision = 0;
  state.audioObjectUrl = null;
  state.focusSelector = '#workspace-view h1';
  await loadFlags();
  render();
  toast(`You are now reading revision ${state.lecture.revision}.`);
  const live = $('#version-live'); if (live) live.textContent = '';
}
function startVersionWatch() {
  if (state.versionTimer) return;
  state.versionTimer = setInterval(checkForNewerVersion, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) checkForNewerVersion(); });
  window.addEventListener('online', checkForNewerVersion);
}
function renderUpdateBanner() {
  const lessonViews = ['notes', 'capture', 'quiz', 'offline'];
  if (!state.newerRevision || !lessonViews.includes(state.view)) return '';
  return `<div class="update-banner"><div><strong>A newer version of these notes is available.</strong> You are reading revision ${esc(state.lecture.revision || 0)}. Revision ${esc(state.newerRevision)} has been published.</div><button class="button button-gold button-small" type="button" data-action="load-newer">Load the new version</button></div>`;
}

const MARKER_REASONS = {
  low_confidence: 'The transcription was not confident about this passage.',
  no_speech: 'This passage may not contain clear speech.',
  inaudible_text: 'The transcript says this passage was unclear.',
  manual: 'An editor flagged this passage.'
};
async function loadReview() {
  if (!isApiMode() || !state.lecture || !canPublish()) return;
  state.reviewLoading = true;
  try {
    const data = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/review`);
    state.review = data.review;
    state.reviewShown = 120;
  } catch (error) {
    if (error.code === 'no_review') state.review = null;
    else toast(error.message);
  }
  state.reviewLoading = false;
  if (state.view === 'review') render();
}
function setReviewStatus(message) {
  const node = $('#review-status');
  if (node) node.textContent = message;
}
async function saveMarkers(markers, { message = 'Markers saved.', focus = '' } = {}) {
  try {
    const data = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/review/markers`, {
      method:'PUT', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ markers: markers.map((m) => ({ id:m.id, segmentId:m.segmentId, note:m.note || '' })) })
    });
    state.review = data.review;
    state.lecture.review = { ...(state.lecture.review || {}), markerCount: data.review.markers.length };
    state.focusSelector = focus;
    render();
    setReviewStatus(message);
  } catch (error) { setReviewStatus(error.message); }
}
function addMarker(segmentId) {
  const existing = state.review.markers;
  if (existing.some((m) => m.segmentId === segmentId)) return;
  saveMarkers([...existing, { segmentId, note:'' }], { message: 'Marked as unclear.', focus:'#review-markers-heading' });
}
function removeMarker(markerId) {
  saveMarkers(state.review.markers.filter((m) => m.id !== markerId), { message: 'Marker removed. That passage now counts as clear.', focus:'#review-markers-heading' });
}
function saveMarkerNote(markerId, note) {
  const markers = state.review.markers.map((m) => m.id === markerId ? { ...m, note } : m);
  return saveMarkers(markers, { message: 'Note saved.' });
}
async function publishReview() {
  const count = state.review.markers.length;
  try {
    const data = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/review/publish`, {
      method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ anyway: count > 0 })
    });
    state.lecture = data.lecture;
    state.review = null;
    state.remoteLectures = state.remoteLectures.map((row) => row.id === state.lecture.id ? { ...row, status:state.lecture.status, revision:state.lecture.revision } : row);
    toast(count ? `Published with ${count} unclear ${count === 1 ? 'passage' : 'passages'} marked for the class.` : 'Published. The class can read the new notes now.');
    setView('notes');
  } catch (error) { setReviewStatus(error.message); }
}
async function discardReview() {
  if (!state.confirmDiscard) {
    state.confirmDiscard = true;
    state.focusSelector = '#review-discard';
    render();
    return;
  }
  try {
    await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/review`, { method:'DELETE' });
    state.review = null;
    state.confirmDiscard = false;
    const fresh = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}`);
    state.lecture = fresh.lecture;
    toast('Draft discarded. The published notes are unchanged.');
    setView('capture');
  } catch (error) { setReviewStatus(error.message); }
}
function renderReview() {
  const review = state.review;
  if (!review) {
    return `${renderWorkspaceHeader('Review before publishing', esc(state.lecture.title), '')}
      <div class="empty-state"><h2>${state.reviewLoading ? 'Loading the draft.' : 'Nothing is waiting for review.'}</h2><p>${state.reviewLoading ? 'This takes a moment.' : 'Prepare notes from the recordings and the draft appears here before anything is published.'}</p><button class="button button-gold button-small" data-action="view" data-view="capture">Go to recordings</button></div>`;
  }
  const markers = review.markers;
  const byId = new Map(markers.map((m) => [m.segmentId, m]));
  const segments = review.transcript.segments;
  const recording = allRecordings().find((r) => r.id === review.recordingId);
  const published = review.publishedRevision ? `The class currently reads revision ${review.publishedRevision}.` : 'Nothing is published for this lesson yet.';
  const marked = (m) => {
    const segment = getSegment(m.segmentId);
    return `<li class="marker-item">
      <div class="marker-head"><button class="source-button" type="button" data-action="source" data-segment="${esc(m.segmentId)}">Play at ${formatTime(m.startSec)}<span class="sr-only"> to check this passage</span></button><span class="marker-tag">${m.source === 'editor' ? 'Flagged by an editor' : 'Flagged automatically'}</span></div>
      <p class="marker-quote">${esc(segment?.text || '')}</p>
      <p class="marker-reason">${esc(MARKER_REASONS[m.reason] || MARKER_REASONS.manual)}</p>
      <label class="marker-field"><span class="field-label">Note for readers (optional)</span><textarea class="input" rows="2" maxlength="280" data-marker-note="${esc(m.id)}" placeholder="For example: the value is on the board photo">${esc(m.note || '')}</textarea></label>
      <button class="button button-quiet button-small" type="button" data-action="marker-remove" data-marker-id="${esc(m.id)}">This passage is clear, remove marker<span class="sr-only"> at ${formatTime(m.startSec)}</span></button>
    </li>`;
  };
  const shown = segments.slice(0, state.reviewShown);
  const transcript = shown.map((segment) => {
    const marker = byId.get(segment.id);
    return `<li class="review-segment ${marker ? 'has-marker' : ''}"><button class="review-time" type="button" data-action="source" data-segment="${esc(segment.id)}" aria-label="Play from ${formatTime(segment.startSec)}">${formatTime(segment.startSec)}</button><span class="review-text">${esc(segment.text)}</span>${marker ? '<span class="marker-tag">Unclear</span>' : `<button class="inline-link" type="button" data-action="marker-add" data-segment="${esc(segment.id)}">Mark as unclear<span class="sr-only"> at ${formatTime(segment.startSec)}</span></button>`}</li>`;
  }).join('');
  const more = segments.length > shown.length ? `<button class="button button-quiet button-small" type="button" data-action="review-more">Show ${Math.min(120, segments.length - shown.length)} more of ${segments.length - shown.length} remaining lines</button>` : '';
  const notes = review.notes.sections.map((note) => {
    const sources = (note.sourceSegmentIds || []).map((id) => { const seg = getSegment(id); return seg ? `<button class="source-button" type="button" data-action="source" data-segment="${esc(id)}">Listen at ${formatTime(seg.startSec)}<span class="sr-only"> to the source for ${esc(note.heading)}</span></button>` : ''; }).join('');
    const unclearSources = (note.sourceSegmentIds || []).filter((id) => byId.has(id)).length;
    return `<article class="review-note"><h3>${esc(note.heading)}</h3><p>${esc(note.body)}</p>${Array.isArray(note.steps) && note.steps.length ? `<ol>${note.steps.map((step) => `<li>${esc(step)}</li>`).join('')}</ol>` : ''}${unclearSources ? `<p class="marker-reason">${unclearSources} of its sources ${unclearSources === 1 ? 'is' : 'are'} marked unclear.</p>` : ''}<div class="timeline-note-sources">${sources}</div></article>`;
  }).join('');
  const unsupported = (review.notes.unsupportedClaims || []).length ? `<div class="warning-line">Some claims could not be supported by the recording and were left out: ${review.notes.unsupportedClaims.map(esc).join('; ')}</div>` : '';
  const count = markers.length;
  const publishLabel = count ? `Publish anyway with ${count} unclear ${count === 1 ? 'passage' : 'passages'}` : 'Publish notes';
  const decisionText = count
    ? `${count} ${count === 1 ? 'passage is' : 'passages are'} still marked as unclear. Publishing anyway shows the notes to the whole class, with those passages labelled "Unclear audio" so readers know to check the recording. You can also remove markers above once you have listened.`
    : 'No passages are marked as unclear. Publishing shows these notes to the whole class and replaces the earlier version.';
  return `${renderWorkspaceHeader('Review before publishing', `${esc(state.lecture.title)}. Nothing here is visible to the class until you publish.`, `<span class="status-label warn">Draft</span>`)}
    <p class="microcopy review-published">${esc(published)}</p>
    <dl class="review-stats">
      <div><dt>Unclear passages</dt><dd>${count}</dd></div>
      <div><dt>Note sections</dt><dd>${review.notes.sections.length}</dd></div>
      <div><dt>Practice questions</dt><dd>${review.questions.length}</dd></div>
      <div><dt>Source recording</dt><dd class="review-stat-text">${esc(recording?.fileName || 'Selected recording')}</dd></div>
    </dl>
    <p class="microcopy" id="review-status" role="status" aria-live="polite"></p>
    <section class="review-block" aria-labelledby="review-markers-heading">
      <div class="section-title"><div><h2 id="review-markers-heading" tabindex="-1">Unclear passages (${count})</h2><p>Play each passage and decide. A marker tells readers the audio was hard to hear. It never changes the transcript.</p></div></div>
      ${count ? `<ul class="marker-list">${markers.map(marked).join('')}</ul>` : '<p class="microcopy">No passages were marked. You can mark any line from the transcript below.</p>'}
    </section>
    <section class="review-block" aria-labelledby="review-notes-heading">
      <div class="section-title"><div><h2 id="review-notes-heading">Draft notes (${review.notes.sections.length})</h2><p>Each note points at lines in the transcript. Use the Listen buttons to check them.</p></div></div>
      ${notes}${unsupported}
    </section>
    <section class="review-block" aria-labelledby="review-questions-heading">
      <div class="section-title"><div><h2 id="review-questions-heading">Practice questions (${review.questions.length})</h2></div></div>
      <ol class="review-questions">${review.questions.map((q) => `<li>${esc(q.prompt)}</li>`).join('')}</ol>
    </section>
    <section class="review-block" aria-labelledby="review-transcript-heading">
      <div class="section-title"><div><h2 id="review-transcript-heading">Transcript (${segments.length} lines)</h2><p>Mark any line that sounds unclear.</p></div></div>
      <ul class="review-transcript">${transcript}</ul>${more}
    </section>
    <section class="review-decision" aria-labelledby="review-decision-heading">
      <h2 id="review-decision-heading">Decide</h2>
      <p id="review-decision-text">${esc(decisionText)}</p>
      <div class="record-row">
        <button class="button button-gold" type="button" data-action="review-publish" aria-describedby="review-decision-text">${esc(publishLabel)}</button>
        <button class="button button-quiet" type="button" id="review-discard" data-action="review-discard">${state.confirmDiscard ? 'Confirm: discard this draft' : 'Discard this draft'}</button>
      </div>
      <p class="microcopy">${state.confirmDiscard ? 'Discarding removes only this draft. The notes the class can read stay as they are.' : 'Discarding removes only this draft. The notes the class can read stay as they are.'}</p>
    </section>`;
}
function supportedMime() {
  if (!window.MediaRecorder?.isTypeSupported) return '';
  return ['audio/mp4','audio/webm;codecs=opus','audio/webm','audio/ogg;codecs=opus','audio/ogg'].find((mime) => MediaRecorder.isTypeSupported(mime)) || '';
}
function canRecord() {
  return Boolean(window.isSecureContext && navigator.mediaDevices?.getUserMedia && window.MediaRecorder && supportedMime());
}
function renderRecordingItem(recording) {
  const q = recording.quality;
  const score = q?.score == null ? null : Math.round(q.score * 100);
  const flagNames = { noisy:'background noise', possibly_incomplete:'possibly incomplete', clipping:'clipped audio', low_speech:'low speech level', suspect:'unusual recording' };
  const flags = q?.flags?.length ? q.flags.map((flag) => flagNames[flag] || flag).join(', ') : '';
  const isPublished = state.lecture.selection?.recordingId === recording.id;
  const pending = state.lecture.selection?.pendingRecordingId === recording.id;
  const previewKey = `recording:${recording.id}`;
  const previewUrl = state.mediaUrls?.get(previewKey);
  const preview = recording.audioAssetId
    ? (previewUrl
      ? `<audio class="recording-audio-preview" controls preload="metadata" src="${esc(previewUrl)}" aria-label="Listen to ${esc(recording.fileName)}"></audio>`
      : `<button class="recording-preview-action" type="button" data-action="recording-listen" data-recording-id="${esc(recording.id)}">Listen to original recording</button>`)
    : '<small>Original audio is not available.</small>';
  return `<div class="recording-item"><div><strong>${esc(recording.fileName)}</strong><small>Uploaded by ${esc(recording.uploadedBy || 'Classmate')}. Duration ${formatTime(recording.durationSec)}. Size ${(recording.sizeBytes / 1024 / 1024).toFixed(1)} MB.</small>${score !== null ? `<div class="quality-meter"><i style="width:${score}%"></i></div><small>Comparison signal ${score}/100 (heuristic)${flags ? `. Listen for: ${esc(flags)}` : ''}</small>` : `<small>Waiting for audio comparison</small>`}${contributionNote(recording)}<div class="recording-preview" data-recording-preview="${esc(recording.id)}">${preview}</div></div><div class="recording-side">${isPublished ? '<b>Selected recording</b>' : pending ? '<b>Pending selection</b>' : !canPublish() ? '' : `<label><input type="radio" name="recording-choice" value="${esc(recording.id)}" aria-label="Select ${esc(recording.fileName)}" ${state.selectedRecordingId === recording.id ? 'checked' : ''} /> <span aria-hidden="true">Select</span></label>`}</div></div>`;
}

async function loadRecordingPreview(recordingId) {
  const recording = allRecordings().find((item) => item.id === recordingId);
  if (!recording?.audioAssetId) throw new Error('The original recording is not available for playback.');
  const holder = Array.from(document.querySelectorAll('[data-recording-preview]'))
    .find((node) => node.dataset.recordingPreview === recordingId);
  if (!holder) throw new Error('The recording preview could not be opened. Reopen the recordings list and try again.');

  const previewKey = `recording:${recording.id}`;
  let objectUrl = state.mediaUrls.get(previewKey);
  if (!objectUrl) {
    objectUrl = await apiMedia(recording.audioAssetId);
    state.mediaUrls.set(previewKey, objectUrl);
  }

  const player = document.createElement('audio');
  player.className = 'recording-audio-preview';
  player.controls = true;
  player.preload = 'metadata';
  player.setAttribute('aria-label', `Listen to ${recording.fileName}`);
  player.src = objectUrl;
  holder.replaceChildren(player);
}
// The add-to-lesson screen is a short guided path: record or upload, add board photos, add a graph,
// then get the notes. Each step has one line of help; the detail sits behind "Learn more".
function stepHead(number, title, done, doneText, pendingText = '') {
  return `<div class="step-head"><span class="step-num ${done ? 'done' : ''}" aria-hidden="true">${done ? '✓' : number}</span><div><h2 class="step-title" id="step-${number}-title"><span class="sr-only">Step ${number}. </span>${title}</h2>${done ? `<p class="step-done">${esc(doneText)}</p>` : (pendingText ? `<p class="step-pending">${esc(pendingText)}</p>` : '')}</div></div>`;
}
function learnMore(text) {
  return `<details class="learn-more"><summary>Learn more</summary><p>${text}</p></details>`;
}
function formatClock(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}
function contributionNote(recording) {
  if (!state.memberName || recording.uploadedBy !== state.memberName) return '';
  if (recording.contribution === 'used') return '<small class="contribution contribution-used">Your recording helped: Lectio used it for the notes.</small>';
  if (recording.contribution === 'compared') return '<small class="contribution">Your recording was compared with the others.</small>';
  return '<small class="contribution">Your recording is waiting to be compared.</small>';
}
function retiredNotes() {
  const mine = (state.lecture?.retiredRecordings || []).filter((r) => state.memberName && r.uploadedBy === state.memberName);
  if (!mine.length) return '';
  return `<ul class="recording-simple-list">${mine.map((r) => `<li class="recording-simple"><div><strong>${esc(r.fileName)}</strong><small class="contribution">Your recording helped: it was compared, and Lectio kept the clearest ones. The file has been removed to save space.</small></div></li>`).join('')}</ul>`;
}
function renderRecordingSimple(recording) {
  const length = recording.durationSec ? `Length ${formatClock(recording.durationSec)}. ` : '';
  const previewUrl = state.mediaUrls?.get(`recording:${recording.id}`);
  const preview = recording.audioAssetId
    ? (previewUrl
      ? `<audio class="recording-audio-preview" controls preload="metadata" src="${esc(previewUrl)}" aria-label="Listen to ${esc(recording.fileName)}"></audio>`
      : `<button class="button button-quiet button-small" type="button" data-action="recording-listen" data-recording-id="${esc(recording.id)}">Listen</button>`)
    : '';
  return `<li class="recording-simple"><div><strong>${esc(recording.fileName)}</strong><small>${length}Added by ${esc(recording.uploadedBy || 'a classmate')}</small>${contributionNote(recording)}</div><div class="recording-preview" data-recording-preview="${esc(recording.id)}">${preview}</div></li>`;
}
function captureBlocker({ recordings, busy, canContribute }) {
  if (!canContribute) return 'Lectio cannot reach your class right now';
  if (state.recording) return 'Stop the recording first';
  if (busy) return 'Lectio is working on it';
  if (!recordings.length) return 'Add a recording first';
  return '';
}
function renderCapture() {
  const recordings = allRecordings();
  const photos = allPhotos();
  const graphs = state.lecture.graphs || [];
  const busy = ['queued','running'].includes(state.lecture.job?.status);
  const recordAvailable = canRecord();
  const canContribute = isApiMode();
  const full = false;
  const currentError = state.lecture.error || state.lecture.job?.error || null;
  const errorHtml = currentError ? (currentError.code === 'backend_not_configured' ? `<div class="service-notice" role="alert"><strong>Your notes cannot be prepared yet.</strong><p>Lectio is not set up to do this at the moment. Please tell the person who looks after your Lectio site.</p></div>` : currentError.code === 'connection_lost' ? `<div class="warning-line" role="alert"><strong>The connection was interrupted.</strong><p>Your published notes have not changed. Check your internet, then see how it is going.</p><button class="inline-link" data-action="refresh-lecture">Check progress</button></div>` : `<div class="error-line" role="alert"><strong>That did not work.</strong><p>${esc(currentError.message || 'Check your internet connection and try again.')}</p>${currentError.retryable ? ' <button class="inline-link" data-action="process">Try again</button>' : ''}</div>`) : '';
  const notConnected = !canContribute ? `<div class="service-notice access-notice" role="status"><strong>Lectio cannot reach your class right now.</strong><p>Check your internet connection. Recordings and photos cannot be added until it is back.</p></div>` : '';
  const consentMissing = state.consentNeeded && !consentGiven();
  const consent = `<div class="capture-consent ${consentMissing ? 'needs' : ''}"><label class="consent-check"><input id="consent-check" type="checkbox" ${consentGiven() ? 'checked' : ''} ${canContribute ? '' : 'disabled'} aria-describedby="consent-help" /><span>I have permission to share what I add with my class.</span></label>${consentMissing ? '<p class="consent-needed" role="alert">Tick this box first, then try again.</p>' : ''}<div id="consent-help">${learnMore('That covers recordings, and any people who can be recognised in a recording or a photo. This reminder does not replace legal clearance. Follow your institution’s recording, privacy and consent rules.')}</div></div>`;

  // Step 1: record or upload
  const recordControl = state.recording
    ? `<button class="button button-big record-live" id="record-stop" type="button" data-action="record-stop"><span class="record-dot" aria-hidden="true"></span><span>Stop</span><span class="record-timer" id="record-timer">${formatClock((Date.now() - state.recordStartedAt) / 1000)}</span></button>`
    : (recordAvailable
      ? `<button class="button button-gold button-big" id="record-start" type="button" data-action="record-start" ${(!canContribute || busy || full) ? 'disabled' : ''}><span class="record-dot" aria-hidden="true"></span><span>Record</span></button>`
      : '');
  const uploadControl = state.recording ? '' : `<button class="button button-quiet button-big" id="audio-pick" type="button" data-action="pick-audio" ${(!canContribute || busy || full) ? 'disabled' : ''}>Upload a recording</button><input id="audio-upload" class="visually-hidden-input" type="file" tabindex="-1" aria-hidden="true" accept=".m4a,.mp4,.mp3,.wav,.webm,.ogg,.oga,audio/mp4,audio/mpeg,audio/wav,audio/webm,audio/ogg" />`;
  const step1Help = state.recording
    ? 'Recording. Keep this page open and your screen on until you press Stop.'
    : (recordAvailable ? 'Record the lecture here, or upload a recording you already have.' : 'Recording is not available in this browser. Upload a recording you already have.');
  const recordingList = recordings.length > 1
    ? `<div class="recording-compare"><p class="step-sub">Your recordings</p>${learnMore('Lectio compares the recordings and suggests the clearest one for your notes. The comparison is a guide, not a guarantee. Listen, and choose another if it sounds better.')}<div class="recording-list">${recordings.map(renderRecordingItem).join('')}</div>${state.lecture.selection ? `<div class="warning-line">${esc(state.lecture.selection.explanation || 'Lectio suggested a recording. Listen and choose another if needed.')}</div>` : ''}</div>`
    : (recordings.length ? `<ul class="recording-simple-list">${recordings.map(renderRecordingSimple).join('')}</ul>` : '');
  const step1 = `<section class="step" aria-labelledby="step-1-title">${stepHead(1, 'Record or upload', recordings.length > 0, `Recordings: ${recordings.length} added`, 'Recordings: none yet')}
    <p class="step-help" ${state.recording ? 'role="status"' : ''}>${step1Help}</p>
    <div class="step-actions">${recordControl}${uploadControl}</div>
    ${(!full && !state.recording) ? '<p class="step-note">Anyone in the class can add a recording. Lectio compares them and keeps the clearest.</p>' : ''}
    <p class="step-note upload-status" id="upload-status" role="status">${esc(state.uploadStatus || '')}</p>
    ${learnMore('Each recording can be up to 150 MB, which holds a full lecture of several hours. Long files upload in parts and carry on if your connection drops. When the notes are published, Lectio keeps the clearest few recordings and removes the rest to save space. You can still choose another recording for a day after that.')}
    ${recordingList}
    ${retiredNotes()}
  </section>`;

  // Step 2: board photos
  const thumbs = photos.map((photo) => {
    const url = state.mediaUrls.get(photo.id) || photo.blobUrl || '';
    const unplaced = photo.placement === 'unplaced' && photo.timestampSec == null;
    const placed = photo.timestampSec != null ? `At ${formatClock(photo.timestampSec)}` : '';
    const form = unplaced && canManagePhoto(photo) && isApiMode()
      ? `<form class="photo-edit-form photo-when" data-photo="${esc(photo.id)}"><label><span class="field-label">How far into the lecture was this?</span><input class="input" id="photo-moment-${esc(photo.id)}" inputmode="numeric" autocomplete="off" placeholder="For example 12:40" aria-describedby="photo-when-help-${esc(photo.id)}" /></label><input type="hidden" id="photo-recaption-${esc(photo.id)}" value="${esc(photo.caption || '')}" /><p class="step-note" id="photo-when-help-${esc(photo.id)}">Minutes and seconds from the start of the recording.</p><button class="button button-gold button-small" type="submit">Save</button><p class="microcopy" id="photo-edit-status-${esc(photo.id)}" role="status" aria-live="polite"></p></form>`
      : '';
    return `<li class="capture-photo" id="timeline-photo-${esc(photo.id)}"><span class="photo-frame">${url ? `<img src="${esc(url)}" alt="${esc(photo.caption || photo.fileName)}" loading="lazy" />` : '<span class="timeline-photo-placeholder" aria-hidden="true"></span>'}</span><span class="photo-status ${unplaced ? 'needs' : ''}">${unplaced ? 'Needs a time' : esc(placed || 'Added')}</span>${(() => { const line = photo.blob || !isApiMode() ? '' : board.boardBadge(photo, { aiOn: state.ai.boardReading, stale: state.boardStale.has(photo.id) }); return line ? `<span class="photo-board-line">${esc(line)}</span>` : ''; })()}${form}</li>`;
  }).join('');
  const step2 = `<section class="step" aria-labelledby="step-2-title">${stepHead(2, 'Board photos <span class="optional-tag">optional</span>', photos.length > 0, `${photos.length} ${photos.length === 1 ? 'photo' : 'photos'} added`)}
    <p class="step-help">Add photos of the board. Lectio puts each one at the right moment in the lecture.</p>
    <div class="step-actions"><button class="button button-quiet button-big" id="photo-pick" type="button" data-action="pick-photos" ${canContribute ? '' : 'disabled'}>Add photos</button><input id="photo-upload" class="visually-hidden-input" type="file" multiple tabindex="-1" aria-hidden="true" accept="image/jpeg,image/png,image/webp" /></div>
    ${learnMore('JPEG, PNG or WebP, up to 20 MB each. Lectio uses the time a photo was taken, together with a recording made on a phone or in this app. If it cannot tell, it asks you instead of guessing. A photo sent through a messaging app often loses its time, so you may be asked for it.')}
    ${thumbs ? `<ul class="capture-photos">${thumbs}</ul>` : ''}
  </section>`;

  // Step 3: graph, collapsed
  const step3 = `<section class="step step-collapsible" aria-labelledby="step-3-title"><details ${graphs.length ? 'open' : ''}><summary><span class="step-num ${graphs.length ? 'done' : ''}" aria-hidden="true">${graphs.length ? '✓' : 3}</span><span id="step-3-title"><span class="sr-only">Step 3. </span>Add a graph <span class="optional-tag">optional</span></span></summary>
    <div class="step-body"><p class="step-help">Type in the numbers of a graph from the board. Lectio describes its shape and plays it as a sound.</p>
    <div class="step-actions"><button class="button button-quiet button-big graph-button" type="button" data-action="graph-add" ${canContribute ? '' : 'disabled'}>Add a graph</button></div>
    ${graphs.length ? `<p class="step-done">${graphs.length} ${graphs.length === 1 ? 'graph' : 'graphs'} added</p>` : ''}
    ${learnMore('A higher sound means a higher value. Reading a graph straight from a photo is planned.')}</div></details></section>`;

  // Step 4: get the notes
  const blocker = captureBlocker({ recordings, busy, canContribute });
  const label = state.lecture.revision > 0 ? 'Make new notes' : 'Get my notes';
  const step4 = canPublish()
    ? `<section class="step" aria-labelledby="step-4-title">${stepHead(4, 'Get your notes', false, '')}
      <p class="step-help">Lectio turns the recording into notes. You check them before your class sees them.</p>
      <div class="step-actions"><button class="button button-gold button-big" type="button" data-action="process" aria-describedby="process-reason" ${blocker ? 'disabled' : ''}>${label}</button></div>
      <p class="step-reason ${blocker ? '' : 'ready'}" id="process-reason" role="status">${blocker ? esc(blocker) : 'Ready when you are.'}</p>
      ${learnMore('Lectio compares your recordings and writes the notes from the clearest one. Nothing reaches the class until you review and publish it.')}
      ${state.lecture.review?.available ? `<div class="role-note" role="note"><strong>Notes are waiting for your check.</strong><p>${state.lecture.review.markerCount} unclear ${state.lecture.review.markerCount === 1 ? 'passage' : 'passages'}. Your class still sees the last published notes.</p><button class="button button-gold button-small" data-action="view" data-view="review">Check the notes</button></div>` : ''}
    </section>`
    : `<section class="step" aria-labelledby="step-4-title">${stepHead(4, 'Your notes', false, '')}<p class="step-help">Thank you for adding to this lesson. An editor or the class owner makes the notes and shares them with everyone.${state.lecture.reviewPending ? ' They are checking a new version now.' : ''}</p></section>`;

  return `${renderWorkspaceHeader('Add to this lesson', `${esc(state.lecture.title)}. ${formatDate(state.lecture.lectureDate)}`, `<span class="status-label ${statusClass(state.lecture.status)}">${esc(statusText())}</span>`)}
    <div class="capture-steps">
      ${notConnected}${consent}
      <div id="capture-message">${errorHtml}</div>
      <ol class="steps">${[step1, step2, step3, step4].map((item) => `<li>${item}</li>`).join('')}</ol>
    </div>`;
}
function markerFor(segmentId) {
  return (state.lecture?.markers || []).find((marker) => marker.segmentId === segmentId) || null;
}
function renderEvidenceTimeline() {
  const segments = state.lecture.transcript?.segments || [];
  const notes = state.lecture.notes?.sections || [];
  const photos = allPhotos();
  const moments = new Map();
  const notesWithoutSource = [];

  const ensureMoment = (seconds) => {
    const at = Math.max(0, Math.round(Number(seconds) || 0));
    if (!moments.has(at)) moments.set(at, { at, segments:[], notes:[], photos:[], graphs:[] });
    return moments.get(at);
  };

  for (const segment of segments) ensureMoment(segment.startSec).segments.push(segment);
  const unplacedPhotos = photos.filter((photo) => photo.timestampSec == null);
  for (const photo of photos) if (photo.timestampSec != null) ensureMoment(photo.timestampSec).photos.push(photo);
  const graphs = state.lecture.graphs || [];
  const unplacedGraphs = graphs.filter((graph) => graph.timestampSec == null);
  for (const graph of graphs) if (graph.timestampSec != null) ensureMoment(graph.timestampSec).graphs.push(graph);

  for (const note of notes) {
    const sourceIds = Array.isArray(note.sourceSegmentIds) ? note.sourceSegmentIds : [];
    const sourceSegments = sourceIds.map((id) => getSegment(id)).filter(Boolean).sort((a,b) => a.startSec - b.startSec);
    if (sourceSegments.length) ensureMoment(sourceSegments[0].startSec).notes.push(note);
    else notesWithoutSource.push(note);
  }

  if (!moments.size && !notesWithoutSource.length && !unplacedPhotos.length && !unplacedGraphs.length) {
    return `${renderGraphToolbar()}<div class="empty-state"><h2>The lecture timeline is not ready yet.</h2><p>After this lecture is processed, its transcript, source-linked notes and board photos will appear here in chronological order.</p></div>`;
  }

  const ordered = [...moments.values()].sort((a,b) => a.at - b.at);
  const timeline = ordered.map((moment) => {
    const segmentHtml = moment.segments.map((segment) => {
      const marker = markerFor(segment.id);
      return `
      <button class="timeline-transcript ${state.activeSegmentId === segment.id ? 'active' : ''} ${marker ? 'has-marker' : ''}" id="timeline-segment-${esc(segment.id)}" type="button" data-action="source" data-segment="${esc(segment.id)}" >
        <span class="sr-only">Play lecture from ${formatTime(segment.startSec)}. </span>${marker ? `<span class="marker-tag">Unclear audio</span>` : ''}<span class="timeline-transcript-copy">${esc(segment.text)}</span>${marker?.note ? `<span class="marker-note">Editor note: ${esc(marker.note)}</span>` : ''}
      </button>`;
    }).join('');

    const noteHtml = moment.notes.map((note) => {
      const sourceIds = Array.isArray(note.sourceSegmentIds) ? note.sourceSegmentIds : [];
      const sourceButtons = sourceIds.map((id) => {
        const source = getSegment(id);
        return source ? `<button class="source-button" type="button" data-action="source" data-segment="${esc(id)}" >Listen at ${formatTime(source.startSec)}<span class="sr-only"> to the supporting source for this note</span></button>` : '';
      }).join('');
      const steps = Array.isArray(note.steps) && note.steps.length ? `<ol>${note.steps.map((step) => `<li>${esc(step)}</li>`).join('')}</ol>` : '';
      return `<section class="timeline-note"><h2>${esc(note.heading)}</h2><p>${esc(note.body)}</p>${steps}<div class="timeline-note-sources">${sourceButtons}</div>${renderNoteFlag(note)}</section>`;
    }).join('');

    const photoHtml = moment.photos.map(renderTimelinePhoto).join('');
    const graphHtml = moment.graphs.map(renderTimelineGraph).join('');

    return `<article class="lecture-moment">
      <time class="lecture-moment-time">${formatTime(moment.at)}</time>
      <div class="lecture-moment-content">${segmentHtml}${noteHtml}${photoHtml}${graphHtml}</div>
    </article>`;
  }).join('');

  const unlinked = notesWithoutSource.length ? `<section class="timeline-unlinked"><h2>Additional notes</h2>${notesWithoutSource.map((note) => `<article class="timeline-note"><h2>${esc(note.heading)}</h2><p>${esc(note.body)}</p>${Array.isArray(note.steps) && note.steps.length ? `<ol>${note.steps.map((step) => `<li>${esc(step)}</li>`).join('')}</ol>` : ''}</article>`).join('')}</section>` : '';
  const unplaced = unplacedPhotos.length ? `<section class="timeline-unplaced" aria-labelledby="unplaced-heading"><h2 id="unplaced-heading">Photos not placed yet (${unplacedPhotos.length})</h2><p class="microcopy">Lectio could not tell when these were taken, so it has not guessed. ${unplacedPhotos.some(canManagePhoto) ? 'Set the moment for each one.' : 'The person who added them, or an editor, can set the moment.'}</p>${unplacedPhotos.map(renderTimelinePhoto).join('')}</section>` : '';
  const unplacedGraphHtml = unplacedGraphs.length ? `<section class="timeline-unplaced" aria-labelledby="unplaced-graphs-heading"><h2 id="unplaced-graphs-heading">Graphs not tied to a moment (${unplacedGraphs.length})</h2><p class="microcopy">These graphs were added without a moment and without a placed photo. They still have a description and a sound.</p>${unplacedGraphs.map(renderTimelineGraph).join('')}</section>` : '';
  return `${renderGraphToolbar()}<div class="lecture-timeline">${timeline}${unplacedGraphHtml}${unplaced}${unlinked}</div>`;
}
function renderNotes() {
  const status = `<span class="status-label ${statusClass(state.lecture.status)}">${esc(statusText())}</span>`;
  const revision = state.lecture.revision ? `Revision ${state.lecture.revision} published` : 'Published lecture materials';
  const processingNotice = state.lecture.job?.status === 'running'
    ? `<div class="warning-line" role="status">A new revision is processing. The last published lecture materials remain available.</div>`
    : state.lecture.job?.status === 'failed'
      ? `<div class="warning-line" role="status">The latest processing attempt did not finish. The previous published revision remains available.</div>`
      : '';

  const markerCount = (state.lecture.markers || []).length;
  const markerNotice = markerCount
    ? `<div class="warning-line" role="status"><strong>${markerCount} ${markerCount === 1 ? 'passage is' : 'passages are'} marked as unclear.</strong> The audio was hard to hear there. Listen to the recording before you rely on those lines.</div>`
    : '';
  const pendingNotice = state.lecture.reviewPending && !canPublish()
    ? `<div class="warning-line" role="status">An editor is reviewing a newer version. You are reading the last published notes.</div>`
    : '';
  return `${renderWorkspaceHeader(esc(state.lecture.title), `${revision}${state.lecture.publishedBy ? `, by ${esc(state.lecture.publishedBy)}` : ''}.`, status)}
    ${processingNotice}${pendingNotice}${markerNotice}
    ${renderFlagPanel()}
    ${renderEvidenceTimeline()}
    ${(state.lecture.notes?.unsupportedClaims || []).length ? `<div class="warning-line" style="margin-top:22px">Some claims could not be supported by the source: ${state.lecture.notes.unsupportedClaims.map(esc).join('; ')}</div>` : ''}`;
}
function renderQuiz() {
  const questions = state.lecture.questions || [];
  return `${renderWorkspaceHeader('Practice what stayed with you', `${esc(state.lecture.title)}. Questions from the published revision`, '')}
    <div class="section-title"><div><h2>Practice questions</h2><p>Choose an answer, read the explanation and return to the transcript when you want to check the source.</p></div></div>
    ${questions.length ? `<div class="quiz-list">${questions.map((q,index) => {
      const selected = chosenAnswer(q.id);
      const answered = selected != null;
      const correct = selected === q.answerId;
      return `<article class="quiz-question"><span class="note-kind">QUESTION ${String(index + 1).padStart(2,'0')}</span><h3>${esc(q.prompt)}</h3><div class="choice-list">${q.choices.map((choice,i) => `<button type="button" aria-pressed="${selected === choice.id}" class="choice ${selected === choice.id ? 'selected' : ''} ${answered && choice.id === q.answerId ? 'correct' : ''} ${answered && selected === choice.id && !correct ? 'incorrect' : ''}" data-action="answer" data-question="${esc(q.id)}" data-choice="${esc(choice.id)}"><span class="choice-key">${String.fromCharCode(65+i)}</span><span>${esc(choice.text)}</span></button>`).join('')}</div>${answered ? `<div class="quiz-feedback" role="status"><strong class="${correct ? '' : 'wrong'}">${correct ? 'Correct.' : 'Not quite.'}</strong> ${esc(q.explanation)}<br/><button class="source-button" style="margin-top:10px" data-action="source" data-segment="${esc(q.sourceSegmentIds[0])}">Go to lecture source at ${formatTime(getSegment(q.sourceSegmentIds[0])?.startSec || 0)}</button></div>` : ''}</article>`;
    }).join('')}</div>` : `<div class="empty-state"><h2>Practice questions are not ready yet.</h2><p>Questions will appear here after the class service has processed this lecture.</p></div>`}${renderSavePrompt('quiz')}`;
}
function renderOffline() {
  const canExport = Boolean(state.lecture.export?.available);
  const audioPresent = Boolean(state.extraRecordings.some((item) => item.id === state.lecture.selection?.recordingId && item.blob) || state.localAudioBlob);
  const lessonDescription = 'The study pack keeps the published notes, transcript and practice questions together. Available source audio and board photos are included.';
  return `${renderWorkspaceHeader('Take the lesson with you', 'An extracted study pack can open in a desktop browser without a network connection.', '')}
    
    <div class="offline-layout">
      <div class="offline-preview"><span class="note-kind">OFFLINE STUDY PACK</span><h2>${esc(state.lecture.title)}</h2><p>${lessonDescription}</p>
        <div class="offline-list"><div><span>Notes and worked steps</span><span>Included</span></div><div><span>Transcript and source timestamps</span><span>Included</span></div><div><span>Practice questions and answer feedback</span><span>Included</span></div><div><span>Original and cleaned audio</span><span>${audioPresent ? 'Local file available' : 'Not supplied'}</span></div><div><span>Board photos</span><span>${state.extraPhotos.length ? 'Local photo available' : 'Not supplied'}</span></div></div>
        <button class="button button-gold" data-action="download-pack" ${canExport ? '' : 'disabled'}>Download study pack</button>
      </div>
      <aside class="offline-warning"><b class="offline-warning-title">Staying up to date</b>The pack you download is revision ${esc(state.lecture.revision || 0)}${state.lecture.publishedAt ? `, published ${formatDate(String(state.lecture.publishedAt).slice(0, 10))}` : ''}. When you open it with an internet connection it checks whether a newer version exists and tells you. Without a connection it still opens, and says it could not check.<br><br><b class="offline-warning-title">How to open it</b>Download the ZIP, extract it, then open <code>index.html</code> in a laptop browser. The reader embeds its manifest and does not fetch it from <code>file://</code>. The contract does not guarantee that opening an extracted ZIP directly on a phone will work in every browser.<br/><br/>You can inspect these notes, transcript and practice questions without a network connection. A class export will also include its available source audio and board photos.</aside>
    </div>`;
}

function setTourPageInert(on) {
  for (const node of document.querySelectorAll('#app > :not(#tour)')) {
    if (on) { node.setAttribute('inert', ''); node.setAttribute('aria-hidden', 'true'); }
    else { node.removeAttribute('inert'); node.removeAttribute('aria-hidden'); }
  }
}
function renderTour() {
  const root = $('#tour');
  if (!root) return;
  if (!state.tour.open) {
    root.hidden = true;
    root.innerHTML = '';
    setTourPageInert(false);
    return;
  }
  root.hidden = false;
  root.innerHTML = tour.tourHtml(state.tour.step, { esc });
  setTourPageInert(true);
  const title = $('#tour-title', root);
  if (title) title.focus({ preventScroll: true });
}
function openTour(step = 0) {
  if (!state.tour.open) {
    const active = document.activeElement;
    state.tour.opener = active && active !== document.body ? active : null;
  }
  if (state.currentModal) closeModal();
  state.tour.open = true;
  state.tour.step = tour.clampStep(step);
  renderTour();
}
function closeTour() {
  if (!state.tour.open) return;
  tour.markDone(localStorage);
  state.tour.open = false;
  state.tour.step = 0;
  renderTour();
  const opener = state.tour.opener;
  state.tour.opener = null;
  if (opener && opener.isConnected && typeof opener.focus === 'function') opener.focus({ preventScroll: true });
}
function moveTour(delta) {
  if (!state.tour.open) return;
  state.tour.step = tour.clampStep(state.tour.step + delta);
  renderTour();
}
// First visit only, once this device has entered the app, and never on top of a join or sign-in step.
function maybeOfferTour() {
  if (state.tour.open || state.view === 'landing' || state.opening || state.tour.skipAuto) return false;
  if (state.currentModal && state.currentModal !== 'start') return false;
  if (state.auth.busy) return false;
  if (!tour.shouldShow(localStorage)) return false;
  openTour(0);
  return true;
}

function renderSettings() {
  const initialConnectionStatus = isApiMode()
    ? 'Address saved. Test the connection to confirm the service is reachable.'
    : 'No service address has been saved in this browser.';
  return `${renderWorkspaceHeader('Connection details', 'For the person maintaining this Lectio site. Students only need their class invitation.', '')}
    ${authOn() ? `<div class="settings-account">${renderAccountPanel()}</div>` : ''}
    <div class="connection-settings">
      <section class="connection-row" aria-labelledby="connection-service-title">
        <div class="connection-copy">
          <h2 id="connection-service-title">Class service</h2>
          <p>Connect this website to the shared Lectio service. This address is for the site maintainer, not students.</p>
        </div>
        <div class="connection-detail">
          <label class="field-label" for="api-base">Service address</label>
          <div class="connection-entry">
            <input class="input" id="api-base" type="url" value="${esc(state.apiBaseUrl)}" placeholder="http://localhost:8000" autocomplete="url" spellcheck="false" />
            <button class="button button-gold button-small" type="button" data-action="test-api">Test and save address</button>
          </div>
          <p id="service-connection-status" class="connection-result" data-state="idle" role="status" aria-live="polite">${initialConnectionStatus}</p>
          <p class="connection-help">The test checks the service health endpoint and saves the address only after a successful response. The backend must allow this website's exact origin in its CORS settings.</p>
        </div>
      </section>
      <section class="connection-row" aria-labelledby="connection-app-title">
        <div class="connection-copy">
          <h2 id="connection-app-title">This app</h2>
          <p>Lectio keeps its own files on this device so it opens without a connection. It never keeps your class's lessons, recordings, photos, graphs or invitation there.</p>
        </div>
        <div class="connection-detail">
          <p>${pwaState().standalone ? 'Installed on this device.' : 'Not installed.'} App version ${esc(pwaState().version || 'unknown')}.</p>
          <div class="record-row"><button class="button button-quiet button-small" type="button" data-action="pwa-check">Check for a new version</button><button class="inline-link" type="button" data-action="app-status">How to install</button></div>
          <p class="microcopy" id="pwa-check-status" role="status" aria-live="polite"></p>
        </div>
      </section>
      <section class="connection-row" aria-labelledby="connection-tour-title">
        <div class="connection-copy">
          <h2 id="connection-tour-title">A short tour</h2>
          <p>See how to join a class, record a lesson, add board photos, and study the notes and practice questions.</p>
        </div>
        <div class="connection-detail">
          <button class="button button-quiet" type="button" data-action="tour-replay">Show the tour again</button>
        </div>
      </section>
      <section class="connection-row" aria-labelledby="connection-legal-title">
        <div class="connection-copy">
          <h2 id="connection-legal-title">Privacy and terms</h2>
          <p>What Lectio keeps, where it is kept, and the simple rules for using it.</p>
        </div>
        <div class="connection-detail">
          <p><a class="legal-link" href="/privacy">Read the privacy page</a> <span aria-hidden="true">&middot;</span> <a class="legal-link" href="/terms">Read the terms of use</a></p>
        </div>
      </section>
      <section class="connection-row" aria-labelledby="connection-student-title">
        <div class="connection-copy">
          <h2 id="connection-student-title">Student access</h2>
          <p>Students join with an invitation from their class. They do not need the service address or a separate account.</p>
        </div>
        <div class="connection-detail">
          <p>Open an invitation to join a class or verify an invitation already shared with you.</p>
          <button class="inline-link connection-invite-link" type="button" data-action="join-open">Open class invitation</button>
        </div>
      </section>
      ${state.classInfo ? `<section class="connection-row" aria-labelledby="connection-current-class-title"><div class="connection-copy"><h2 id="connection-current-class-title">Current class</h2><p>Leave this class on this browser. This clears its saved invitation from this device; it does not delete the shared class or recordings.</p></div><div class="connection-detail"><button class="inline-link" type="button" data-action="leave-class">Leave this class</button></div></section>` : ''}
    </div>`;
}
function renderAppStatus() {
  const pwa = pwaState();
  const common = `<p>It is the same Lectio website, saved on your device so it opens from your home screen or your apps list, with no address to type. Lessons, recordings and photos still need a connection, and nothing about your class is stored for offline use. Study packs you download open without one. A phone store app is planned.</p>`;
  if (pwa.standalone) return `<div class="app-status-content"><p><strong>Lectio is installed on this device.</strong> You are using it as an app.</p>${common}<p class="microcopy">App version ${esc(pwa.version || 'unknown')}.</p></div>`;
  if (!pwa.supported) return `<div class="app-status-content"><p>This browser or address cannot install Lectio. Installing needs a secure address (https) and a browser that supports it, such as Chrome, Edge or Safari.</p>${common}<button type="button" class="button button-gold" data-action="start-open">Try on web</button></div>`;
  const how = pwa.canPrompt
    ? `<button type="button" class="button button-gold" data-action="pwa-install">Install Lectio <span aria-hidden="true">↓</span></button>`
    : pwa.ios
      ? `<p><strong>On iPhone or iPad:</strong> open Lectio in Safari, tap the Share button, then choose Add to Home Screen.</p>`
      : `<p><strong>On Android or a computer:</strong> open your browser menu and choose Install app, or Add to Home screen. If you do not see it, this browser may not offer installing.</p>`;
  return `<div class="app-status-content">${how}${common}<p class="microcopy">App version ${esc(pwa.version || 'loading')}.</p></div>`;
}
let modalOpener = null;
function showModal(kind) {
  if (!state.currentModal) modalOpener = document.activeElement;
  state.currentModal = kind;
  const modal = $('#modal');
  const title = $('#modal-title');
  const eyebrow = $('#modal-eyebrow');
  const body = $('#modal-body');
  if (kind === 'start') {
    title.textContent = 'Try Lectio';
    eyebrow.textContent = 'GET STARTED';
    if (!isApiMode()) {
      body.innerHTML = `<div class="service-notice" role="status"><p class="service-state-kicker">CLASS CONNECTION</p><strong>Connect Lectio to your class.</strong><p>The shared class service is not available at this address yet. Once it is connected, you can join with your class invitation or create a class. You will not need a separate account.</p><button type="button" class="service-text-link" data-action="modal-settings">Connection details <span aria-hidden="true">↗</span></button></div>`;
    } else {
      body.innerHTML = `<div class="start-options"><button type="button" class="button button-gold" data-action="start-join">Join a class <span>↗</span></button><button type="button" class="button button-quiet" data-action="start-create">Create a class <span>＋</span></button><p class="modal-foot">Use your class invitation or create a class for your student group. There is no separate account signup.</p></div>`;
    }
  } else if (kind === 'app-status') {
    title.textContent = 'Install Lectio';
    eyebrow.textContent = 'THE APP';
    body.innerHTML = renderAppStatus();
  } else if (kind === 'join') {
    title.textContent = 'Join a class';
    eyebrow.textContent = 'CLASS INVITATION';
    const fromHash = new URLSearchParams(location.hash.slice(1)).get('token') || '';
    if (!isApiMode()) {
      body.innerHTML = `<div class="service-notice" role="status"><strong>Class invitations cannot be checked at this address yet.</strong><p>The shared Lectio service has not been connected. Ask the person maintaining this site to complete the connection. You do not need to create an account.</p><button type="button" class="service-text-link" data-action="modal-settings">Connection details <span aria-hidden="true">↗</span></button></div><p class="modal-foot">Your class invitation will work here once the shared service is connected.</p>`;
    } else {
      body.innerHTML = `<form class="modal-form" id="join-form"><label><span class="field-label">Class invitation</span><input class="input" id="join-token" required value="${esc(fromHash)}" placeholder="Paste the invitation shared by your class" autocomplete="off"/></label><label><span class="field-label">Your name</span><input class="input" id="join-name" required value="${esc(state.memberName)}" placeholder="Your name as classmates will see it"/></label><button class="button button-gold" type="submit">Join class <span>↗</span></button></form><p class="modal-foot">Your class invitation provides access. There is no separate account to create.</p>`;
    }
  } else if (kind === 'create') {
    title.textContent = 'Create a class';
    eyebrow.textContent = 'START A CLASS';
    if (!isApiMode()) {
      body.innerHTML = `<div class="service-notice" role="status"><strong>This site cannot create a shared class yet.</strong><p>The class service has not been connected, so a class created here would not be visible to students. Ask the person maintaining Lectio to complete the connection.</p><button type="button" class="service-text-link" data-action="modal-settings">Connection details <span aria-hidden="true">↗</span></button></div><p class="modal-foot">Once connected, a class representative can create the class and share its invitation. Students do not need separate accounts.</p>`;
    } else {
      body.innerHTML = `<form class="modal-form" id="create-form"><label><span class="field-label">Class name</span><input class="input" id="create-name-of-class" required placeholder="For example 300L Systems Engineering, Class of 2029" maxlength="120"/></label><div class="form-pair"><label><span class="field-label">Level (optional)</span><input class="input" id="create-level" placeholder="300L" maxlength="40"/></label><label><span class="field-label">Session (optional)</span><input class="input" id="create-session" placeholder="2025/2026" maxlength="40"/></label></div><label><span class="field-label">Department (optional)</span><input class="input" id="create-department" placeholder="Systems Engineering" maxlength="120"/></label><label><span class="field-label">Your display name</span><input class="input" id="create-name" required value="${esc(state.memberName)}" maxlength="60"/></label><button class="button button-gold" type="submit">Create class <span>↗</span></button></form><p class="modal-foot">Next you add the courses your class takes, each with its weekly times. You become the class owner. Classmates join with an invitation as members, and you can give them the editor role later. Share the invitation only with students who should have access.</p>`;
    }
  } else if (kind === 'lecture') {
    title.textContent = 'Add a lesson';
    eyebrow.textContent = 'NEW LESSON';
    const wanted = state.lessonCourseId || state.courses[0]?.id || '';
    const picker = state.courses.length > 1
      ? `<label><span class="field-label">Course</span><select class="input" id="lecture-course">${state.courses.map((course) => `<option value="${esc(course.id)}" ${course.id === wanted ? 'selected' : ''}>${esc(course.code)}${course.title ? ` ${esc(course.title)}` : ''}</option>`).join('')}</select></label>`
      : '';
    body.innerHTML = `<form class="modal-form" id="lecture-form"><label><span class="field-label">Lesson title</span><input class="input" id="lecture-title" required placeholder="For example Week 3: Fluid pressure" maxlength="120"/></label>${picker}<label><span class="field-label">Lecture date</span><input class="input" id="lecture-date" type="date" required value="${new Date().toISOString().slice(0,10)}"/></label><button class="button button-gold" type="submit">Create lesson <span>↗</span></button></form><p class="modal-foot">Anyone in the class can add a lesson.</p>`;
  } else if (kind === 'share') {
    title.textContent = 'Share with classmates';
    eyebrow.textContent = 'INVITE';
    body.innerHTML = renderShareBody();
  } else if (kind === 'flag') {
    title.textContent = 'Flag this note';
    eyebrow.textContent = 'TELL AN EDITOR';
    const target = state.flagTarget;
    body.innerHTML = `<form class="modal-form" id="flag-form"><p class="flag-target">${esc(target?.heading || '')}</p><label><span class="field-label">What is the problem?</span><select class="input" id="flag-reason">${Object.entries(FLAG_REASONS).map(([value, label]) => `<option value="${value}">${esc(label)}</option>`).join('')}</select></label><label><span class="field-label">Details (optional)</span><textarea class="input" id="flag-comment" rows="3" maxlength="500" placeholder="For example: the value at 12:40 sounds like 300, not 30"></textarea></label><button class="button button-gold" type="submit">Send flag <span>↗</span></button></form><p class="modal-foot">Editors and the owner see your flag, with your name. The note stays as it is until an editor publishes a new version.</p>`;
  } else if (kind === 'graph') {
    const edit = state.graphEdit;
    title.textContent = edit ? 'Change this graph' : 'Add a graph';
    eyebrow.textContent = 'GRAPH';
    body.innerHTML = renderGraphForm(edit);
  } else if (kind === 'course') {
    const edit = state.courseEdit;
    const first = !edit && !state.courses.length;
    title.textContent = edit ? 'Change this course' : (first ? 'Add your first course' : 'Add a course');
    eyebrow.textContent = edit ? 'COURSE' : 'NEW COURSE';
    body.innerHTML = renderCourseForm(edit);
  }
  modal.hidden = false;
  setTimeout(() => $('#modal input')?.focus(), 30);
}
function closeModal() {
  $('#modal').hidden = true;
  state.currentModal = null;
  if (modalOpener && modalOpener.isConnected) modalOpener.focus();
  modalOpener = null;
}
// Escape closes the dialog and Tab stays inside it while it is open.
document.addEventListener('keydown', (event) => {
  const tourRoot = $('#tour');
  if (tourRoot && !tourRoot.hidden) {
    tour.handleKeys(event, tourRoot, { onEscape: closeTour });
    return;
  }
  const modal = $('#modal');
  if (!modal || modal.hidden) return;
  if (event.key === 'Escape') { event.preventDefault(); closeModal(); return; }
  if (event.key !== 'Tab') return;
  const focusable = $$('button:not([disabled]), input:not([disabled]), select, textarea, a[href]', modal).filter((node) => node.offsetParent !== null);
  if (!focusable.length) return;
  const first = focusable[0], last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  else if (!modal.contains(document.activeElement)) { event.preventDefault(); first.focus(); }
});
async function createClass(form) {
  const name = $('#create-name-of-class')?.value.trim() || '';
  const level = $('#create-level')?.value.trim() || '';
  const department = $('#create-department')?.value.trim() || '';
  const session = $('#create-session')?.value.trim() || '';
  const displayName = $('#create-name')?.value.trim() || '';
  if (!name || !displayName) return;
  if (!isApiMode()) {
    showInlineError('Lectio cannot create a shared class on this installation yet. Ask the person maintaining Lectio to connect the class service, then try again.');
    return;
  }
  state.memberName = displayName;
  localStorage.setItem(STORE.name, displayName);
  try {
    const result = await apiRequest('/v1/classes', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ name, level: level || null, department: department || null, session: session || null, createdByDisplayName: displayName }), noInviteToken:true });
    state.classInfo = result.class;
    state.token = result.class.inviteToken;
    state.courses = result.courses || [];
    state.members = [];
    saveMember(result.member);
    localStorage.setItem(STORE.classId, state.classInfo.id);
    state.lecture = null;
    localStorage.setItem(STORE.token, state.token);
    state.localLectures = [];
    state.remoteLectures = [];
    state.extraRecordings = [];
    state.extraPhotos = [];
    closeModal();
    setView('workspace');
    toast('Your class is ready. Add its courses next.');
    state.courseEdit = null;
    showModal('course');
  } catch (error) { showInlineError(error.message); }
}
async function joinClass() {
  const pasted = parseInvite($('#join-token').value);
  const token = pasted.token;
  if (pasted.lessonId) state.pendingLessonId = pasted.lessonId;
  const displayName = $('#join-name').value.trim();
  if (!token || !displayName) return;
  state.memberName = displayName;
  localStorage.setItem(STORE.name, displayName);
  try {
    if (isApiMode()) {
      const result = await apiRequest('/v1/classes/join', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ inviteToken: token, displayName }), noInviteToken:true });
      state.classInfo = result.class;
      state.token = token;
      saveMember(result.member);
      localStorage.setItem(STORE.classId, state.classInfo.id);
      const data = await apiRequest(`/v1/classes/${encodeURIComponent(state.classInfo.id)}`);
      applyClassData(data);
      state.localLectures = [];
      state.extraRecordings = [];
      state.extraPhotos = [];
      const first = data.lectures?.[0];
      if (first) {
        const full = await apiRequest(`/v1/lectures/${encodeURIComponent(first.id)}`);
        state.lecture = full.lecture;
      } else state.lecture = null;
      state.selectedRecordingId = state.lecture?.selection?.recordingId || null;
    } else {
      throw new Error('Class invitations cannot be checked because the shared Lectio service is not connected. Ask the person maintaining this Lectio installation to complete the connection.');
    }
    localStorage.setItem(STORE.token, token);
    closeModal();
    history.replaceState(null, '', location.pathname + location.search);
    setView('workspace');
    await openPendingLesson();
    toast(state.role === 'member' ? 'Your class is open. You joined as a member.' : `Your class is open. You are the ${ROLE_LABELS[state.role].toLowerCase()}.`);
  } catch (error) { showInlineError(error.message); }
}
// A lesson link opens that lesson once the person is in the class. An unknown lesson is ignored.
// ---- Optional sign-in: save progress, restore classes, manage phones ----
// Everything here stays hidden until the class service says sign-in is switched on.
function authOn() { return state.auth.config?.enabled === true && Boolean(state.auth.config?.supabaseUrl); }
async function loadAuthConfig() {
  if (!isApiMode()) return;
  try {
    const config = await apiRequest('/v1/auth/config', { noInviteToken: true });
    state.auth.config = config;
    state.auth.maxDevices = config?.maxDevices || 3;
  } catch { state.auth.config = null; }
  if (!authOn() && state.auth.account) { state.auth.account = null; }
  if (state.view !== 'landing') render();
}
function chosenAnswer(questionId) {
  if (state.answers[questionId] != null) return state.answers[questionId];
  if (!authOn()) return null;
  const saved = state.progress.get(`quiz:${acct.progressKey(state.lecture?.id, questionId)}`);
  return saved?.choiceId ?? null;
}
async function loadProgress() {
  if (!authOn() || !state.memberToken) return;
  const classId = state.classInfo?.id || '';
  if (state.progressLoaded === classId + state.memberToken) return;
  try {
    const data = await apiRequest('/v1/me/progress');
    state.progress = new Map((data.progress || []).map((entry) => [`${entry.kind}:${entry.key}`, entry.value || {}]));
    state.progressLoaded = classId + state.memberToken;
    render();
  } catch { /* progress is a bonus; the page works without it */ }
}
function saveProgress(kind, key, value) {
  if (!authOn() || !state.memberToken) return;
  const id = `${kind}:${key}`;
  if (state.progress.has(id) && kind === 'study') return;
  state.progress.set(id, value);
  apiRequest(`/v1/me/progress/${kind}/${encodeURIComponent(key)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value }) })
    .catch(() => { state.progress.delete(id); });
}
function progressSummary() {
  let answered = 0; let lessonsStudied = 0;
  for (const id of state.progress.keys()) { if (id.startsWith('quiz:')) answered += 1; else if (id.startsWith('study:')) lessonsStudied += 1; }
  for (const questionId of Object.keys(state.answers)) { if (!state.progress.has(`quiz:${acct.progressKey(state.lecture?.id, questionId)}`)) answered += 1; }
  return { answered, lessonsStudied };
}
function accountLinked() { return Boolean(state.me?.linked); }

// A gentle card. It never blocks anything and goes away for a week when dismissed.
function renderSavePrompt(where) {
  if (!authOn() || !state.memberToken || accountLinked() || state.auth.account) return '';
  const notice = acct.roleNotice(state.me?.signIn);
  if (notice && where === 'home') {
    return `<aside class="prompt-card prompt-${notice.tone}" aria-labelledby="prompt-title"><div><h2 id="prompt-title">Keep your role</h2><p>${esc(notice.text)}</p></div><div class="prompt-actions"><button class="button button-gold" type="button" data-action="account-signin" data-intent="link">Sign in with Google</button></div></aside>`;
  }
  if (!acct.worthKeeping(progressSummary()) || !acct.promptDue(localStorage)) return '';
  return `<aside class="prompt-card" aria-labelledby="prompt-title"><div><h2 id="prompt-title">Save your progress</h2><p>You have started practising. Sign in with Google to keep your answers and your place, and to get your classes back if you change phone. You can keep using Lectio without it.</p></div><div class="prompt-actions"><button class="button button-gold" type="button" data-action="account-signin" data-intent="link">Sign in with Google</button><button class="button button-quiet" type="button" data-action="prompt-dismiss">Not now</button></div></aside>`;
}

function renderRoleNote() {
  const notice = acct.roleNotice(state.me?.signIn);
  return notice ? `<div class="account-notice account-notice-${notice.tone}" role="status">${esc(notice.text)}</div>` : '';
}
function renderDeviceRows() {
  const devices = state.auth.devices;
  if (!devices) return '';
  if (!devices.length) return '<p class="step-note">No phones are listed yet.</p>';
  return `<ul class="device-list">${devices.map((device) => {
    const asking = state.auth.confirmRemove === device.id;
    return `<li class="device-row"><div><strong>${esc(device.label)}</strong>${device.current ? '<span class="device-tag">This phone</span>' : ''}<small>Added ${esc(acct.shortDate(device.addedAt))}. Last used ${esc(acct.shortDate(device.lastSeenAt))}.</small></div>${asking
      ? `<div class="device-confirm" role="group" aria-label="Remove ${esc(device.label)}"><p>${device.current ? 'Remove this phone? It will lose access to your classes until you sign in again.' : 'Remove this phone? It will lose access to your classes.'}</p><button class="button button-gold button-small" type="button" data-action="device-remove-yes" data-device="${esc(device.id)}">Yes, remove it</button><button class="button button-quiet button-small" type="button" data-action="device-remove-cancel">Keep it</button></div>`
      : `<button class="button button-quiet button-small" type="button" data-action="device-remove-ask" data-device="${esc(device.id)}" aria-label="Remove ${esc(device.label)}">Remove</button>`}</li>`;
  }).join('')}</ul>`;
}
function renderRestoredClasses() {
  const list = state.auth.restored;
  if (!list) return '';
  if (!list.length) return '<section class="step account-step" aria-labelledby="acct-classes"><div class="step-head"><div><h2 class="step-title" id="acct-classes">Your classes</h2></div></div><p class="step-help">This account has no classes yet. Open a class invitation to join one, or create your own.</p></section>';
  return `<section class="step account-step" aria-labelledby="acct-classes"><div class="step-head"><div><h2 class="step-title" id="acct-classes">Your classes</h2></div></div><p class="step-help">${list.length === 1 ? 'We found your class.' : `We found ${list.length} classes.`} Tap one to open it on this phone.</p><ul class="class-list">${list.map((item, index) => `<li class="class-row"><div><strong>${esc(item.class.name || 'A class')}</strong><small>You are ${esc(ROLE_LABELS[item.member.role] || 'a member')} as ${esc(item.member.displayName)}.</small></div><button class="button button-gold button-small" type="button" data-action="restore-open" data-index="${index}">${state.classInfo?.id === item.class.id ? 'Open again' : 'Open'}</button></li>`).join('')}</ul></section>`;
}
function renderAccountPanel() {
  const auth = state.auth;
  const busy = auth.busy ? `<p class="step-note" role="status">${auth.busy === 'restore' ? 'Signing you in and finding your classes...' : auth.busy === 'devices' ? 'Loading your phones...' : 'Working on it...'}</p>` : '';
  const problem = auth.error ? `<div class="error-line account-error" role="alert">${esc(auth.error)}</div>` : '';
  const notice = auth.notice ? `<div class="account-notice account-notice-ok" role="status">${esc(auth.notice)}</div>` : '';
  if (!auth.account) {
    return `${notice}${problem}${busy}<section class="step account-step" aria-labelledby="acct-title">
      <div class="step-head"><div><h2 class="step-title" id="acct-title">Keep your classes and progress safe</h2></div></div>
      <p class="step-help">Lectio works without an account. Sign in with Google only if you want to:</p>
      <ul class="account-list"><li>Get your classes back on a new phone</li><li>Keep your practice answers and your place</li><li>Be a class owner or editor</li></ul>
      <div class="step-actions"><button class="button button-gold button-big" type="button" data-action="account-signin" data-intent="link" ${auth.busy ? 'disabled' : ''}>Sign in with Google</button><button class="button button-quiet button-big" type="button" data-action="account-signin" data-intent="restore" ${auth.busy ? 'disabled' : ''}>New phone? Restore my classes</button></div>
      <p class="step-note">Joining a class never needs an account. <a class="legal-link" href="/privacy">Privacy</a> <span aria-hidden="true">&middot;</span> <a class="legal-link" href="/terms">Terms</a></p>
      ${learnMore('Lectio asks Google who you are once, then forgets the sign-in. It keeps your email and name so you can see which account this is, and it counts how many phones you use. It never sees your Google password. Phone number sign-in is planned.')}
    </section>`;
  }
  const who = [auth.account.name, auth.account.email].filter(Boolean).join(', ');
  const hasClass = Boolean(state.memberToken && state.classInfo);
  const linkLine = !hasClass ? '' : (accountLinked()
    ? '<p class="account-ok">This class is saved to your account on this phone.</p>'
    : '<p class="step-help">This class is not saved to your account yet.</p><div class="step-actions"><button class="button button-gold button-big" type="button" data-action="account-signin" data-intent="link">Save this class to my account</button></div>');
  const phones = auth.devices
    ? `<h3 class="account-sub">Your phones</h3><p class="step-help">You can use up to ${esc(auth.maxDevices)} phones or browsers with one account. Remove one you no longer use or have lost.</p>${renderDeviceRows()}`
    : `<h3 class="account-sub">Your phones</h3><p class="step-help">See where you are signed in, and remove a lost phone.</p><div class="step-actions"><button class="button button-quiet button-big" type="button" data-action="devices-show" ${auth.busy ? 'disabled' : ''}>${auth.token ? 'Show my phones' : 'Sign in to see my phones'}</button></div>`;
  const limit = auth.limit ? `<div class="account-notice account-notice-urgent" role="alert"><strong>This account is already on ${esc(auth.limit.limit)} phones.</strong> Remove one below, then try again.</div>` : '';
  return `${notice}${problem}${busy}${limit}<section class="step account-step" aria-labelledby="acct-title">
      <div class="step-head"><span class="step-num done" aria-hidden="true">✓</span><div><h2 class="step-title" id="acct-title">You are signed in</h2><p class="step-done">${esc(who || 'Google account')}</p></div></div>
      ${renderRoleNote()}${linkLine}${phones}
      ${auth.limit ? '<div class="step-actions"><button class="button button-gold button-big" type="button" data-action="account-retry">Try again</button></div>' : ''}
      <div class="account-signout"><button class="button button-quiet" type="button" data-action="account-signout">Sign out</button><p class="step-note">Signing out keeps your classes on this phone. It only removes your account details from this screen.</p></div>
    </section>`;
}
function renderAccount() {
  return `${renderWorkspaceHeader('Your account', 'Optional. Lectio works the same without one.', '')}<div class="account-page">${renderAccountPanel()}${renderRestoredClasses()}</div>`;
}

function startSignIn(intent) {
  if (!authOn()) return;
  try { sessionStorage.setItem(acct.KEYS.intent, intent || 'link'); } catch { /* private mode */ }
  location.assign(acct.authorizeUrl(state.auth.config.supabaseUrl, acct.redirectTarget(location, APP_LAUNCH)));
}
function authHeaders(extra = {}) { return { ...extra, Authorization: `Bearer ${state.auth.token}` }; }
function signInProblem(error) {
  if (error.status === 401 && (error.code === 'sign_in_invalid' || error.code === 'sign_in_required')) { state.auth.token = ''; return 'Your sign-in ran out. Tap Sign in with Google to continue.'; }
  if (error.code === 'rate_limited') return 'That was a lot of tries in a short time. Wait a few minutes and try again.';
  return error.message || 'Something went wrong. Try again.';
}
async function completeSignIn(token) {
  state.auth.token = token; state.auth.busy = 'restore'; state.auth.error = ''; state.auth.limit = null; state.auth.notice = '';
  setView('account');
  try {
    const result = await apiRequest('/v1/account/restore', {
      method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ deviceKey: acct.deviceKey(localStorage), deviceLabel: acct.deviceLabel(navigator.userAgent) }),
    });
    state.auth.account = { email: result.account?.email || '', name: result.account?.name || '' };
    acct.saveAccount(localStorage, state.auth.account);
    state.auth.restored = result.memberships || [];
    state.auth.busy = '';
    state.auth.notice = state.auth.restored.length ? 'You are signed in.' : 'You are signed in. This account has no classes yet.';
    if (state.classInfo && state.memberToken) {
      try { applyClassData(await apiRequest(`/v1/classes/${encodeURIComponent(state.classInfo.id)}`)); } catch { /* keep what is open */ }
    }
    render();
    await loadDevices(true);
    if (!state.classInfo && state.auth.restored.length === 1) await openRestoredClass(0);
  } catch (error) {
    state.auth.busy = '';
    if (error.code === 'device_limit' && error.details) {
      state.auth.account = state.auth.account || { email: '', name: '' };
      state.auth.limit = { limit: error.details.limit, devices: error.details.devices || [] };
      state.auth.devices = state.auth.limit.devices;
      state.auth.maxDevices = error.details.limit;
    } else {
      state.auth.error = signInProblem(error);
    }
    render();
  }
}
async function loadDevices(quiet = false) {
  if (!state.auth.token) { startSignIn('devices'); return; }
  if (!quiet) { state.auth.busy = 'devices'; render(); }
  try {
    const data = await apiRequest('/v1/account/devices/list', { method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify({ deviceKey: acct.deviceKey(localStorage) }) });
    state.auth.devices = data.devices || [];
    state.auth.maxDevices = data.limit || state.auth.maxDevices;
    state.auth.error = '';
  } catch (error) { state.auth.error = signInProblem(error); }
  state.auth.busy = '';
  render();
}
async function removeDevice(deviceId) {
  const wasCurrent = (state.auth.devices || []).find((d) => d.id === deviceId)?.current;
  state.auth.confirmRemove = '';
  try {
    await apiRequest(`/v1/account/devices/${encodeURIComponent(deviceId)}`, { method: 'DELETE', headers: authHeaders() });
  } catch (error) { state.auth.error = signInProblem(error); render(); return; }
  state.auth.notice = wasCurrent ? 'This phone was removed. Sign in again to get your classes back here.' : 'That phone was removed.';
  if (wasCurrent) {
    for (const key of [STORE.token, STORE.memberToken, STORE.classId]) localStorage.removeItem(key);
    state.token = ''; state.memberToken = ''; state.classInfo = null; state.lecture = null; state.me = null; state.progress = new Map(); state.progressLoaded = '';
    state.auth.devices = null; state.auth.restored = null;
    render();
    return;
  }
  if (state.auth.limit) state.auth.limit.devices = state.auth.limit.devices.filter((d) => d.id !== deviceId);
  await loadDevices(true);
}
function signOut() {
  state.auth.account = null; state.auth.token = ''; state.auth.devices = null; state.auth.restored = null; state.auth.limit = null; state.auth.error = '';
  state.auth.notice = 'You are signed out. Your classes are still on this phone.';
  acct.saveAccount(localStorage, null);
  render();
}
async function openRestoredClass(index) {
  const item = (state.auth.restored || [])[index];
  if (!item) return;
  localStorage.setItem(STORE.classId, item.class.id);
  localStorage.setItem(STORE.memberToken, item.member.memberToken);
  localStorage.setItem(STORE.name, item.member.displayName);
  localStorage.removeItem(STORE.token);
  state.token = ''; state.memberToken = item.member.memberToken; state.memberName = item.member.displayName;
  state.progress = new Map(); state.progressLoaded = '';
  state.auth.notice = '';
  await restoreSavedClass();
  toast(`${item.class.name || 'Your class'} is open.`);
}

async function openPendingLesson() {
  const id = state.pendingLessonId; state.pendingLessonId = '';
  if (!id || !(state.remoteLectures || []).some((item) => item.id === id)) return;
  try { await openLessonById(id); } catch { /* stay on the class home */ }
  history.replaceState(null, '', location.pathname + location.search);
}
// "Try on web" and every other way into the app: reopen the saved class when this device has one,
// otherwise show the app's start screen with the choice to join or create.
async function openApp() {
  if (state.classInfo) { setView('workspace'); maybeOfferTour(); return; }
  if (hasSavedClass()) {
    state.opening = true;
    setView('welcome');
    await restoreSavedClass();
    state.opening = false;
    if (state.view === 'welcome') { render(); if (!maybeOfferTour()) showModal('start'); }
    return;
  }
  setView('welcome');
  if (!maybeOfferTour()) showModal('start');
}
async function restoreSavedClass() {
  if (!isApiMode() || (initialToken && !alreadyInClass) || (!state.token && !state.memberToken)) return;
  try {
    let classId = localStorage.getItem(STORE.classId) || '';
    if (!state.memberToken && state.token && state.memberName) {
      // A session saved before roles existed has only the invitation. Join again with the saved
      // name once, to receive a personal token. If the name is taken the session stays read and record only.
      try {
        const joined = await apiRequest('/v1/classes/join', {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({ inviteToken:state.token, displayName:state.memberName }),
          noInviteToken:true
        });
        saveMember(joined.member);
        classId = joined.class.id;
        localStorage.setItem(STORE.classId, classId);
      } catch (error) {
        if (error.code !== 'name_taken') throw error;
        toast('That name already belongs to someone else in this class, so you have member access only. Join again with a different name to get your own access.');
      }
    }
    if (!classId) return;
    applyClassData(await apiRequest(`/v1/classes/${encodeURIComponent(classId)}`));
    localStorage.setItem(STORE.classId, classId);
    state.localLectures = [];
    state.extraRecordings = [];
    state.extraPhotos = [];
    state.lecture = null;
    if (state.remoteLectures.length) {
      const first = await apiRequest(`/v1/lectures/${encodeURIComponent(state.remoteLectures[0].id)}`);
      state.lecture = first.lecture;
    }
    state.selectedRecordingId = state.lecture?.selection?.recordingId || null;
    state.view = 'workspace';
    render();
    loadProgress();
    await openPendingLesson();
  } catch (error) {
    if (error.status === 401) {
      state.token = '';
      state.memberToken = '';
      localStorage.removeItem(STORE.token);
      localStorage.removeItem(STORE.memberToken);
      localStorage.removeItem(STORE.classId);
      toast('Your saved class access is no longer valid. Join again with a current invitation.');
    } else {
      toast(navigator.onLine === false ? 'You are offline, so your class cannot open yet. Lessons need a connection. Study packs you downloaded still open without one.' : 'Your saved class could not be reopened. Check the connection and try again.');
    }
  }
}

const COURSE_MAX_TIMES = 14;
function scheduleRowHtml(slot = {}) {
  const day = slot.day || 'mon';
  return `<div class="schedule-row" data-schedule-row><label><span class="field-label">Day</span><select class="input" data-slot="day">${DAY_ORDER.map((d) => `<option value="${d}" ${d === day ? 'selected' : ''}>${DAY_NAMES[d]}</option>`).join('')}</select></label><label><span class="field-label">Starts</span><input class="input" type="time" data-slot="start" required value="${esc(slot.start || '08:00')}"/></label><label><span class="field-label">Ends</span><input class="input" type="time" data-slot="end" required value="${esc(slot.end || '10:00')}"/></label><label><span class="field-label">Venue (optional)</span><input class="input" data-slot="venue" maxlength="120" placeholder="Room or hall" value="${esc(slot.venue || '')}"/></label><button class="button button-quiet button-small" type="button" data-action="course-remove-time">Remove<span class="sr-only"> this time</span></button></div>`;
}
function renderCourseForm(edit) {
  const slots = edit ? (edit.schedule || []) : [];
  const first = !edit && !state.courses.length;
  return `<form class="modal-form" id="course-form">
    ${first ? '<p class="modal-lead">Your class is ready. Add the courses it takes this semester. You can add more at any time.</p>' : ''}
    <div class="form-pair"><label><span class="field-label">Course code</span><input class="input" id="course-code" required placeholder="For example GET 305" maxlength="40" value="${esc(edit?.code || '')}"/></label><label><span class="field-label">Units (optional)</span><input class="input" id="course-units" type="number" min="0" max="30" step="1" inputmode="numeric" placeholder="3" value="${edit?.units ?? ''}"/></label></div>
    <label><span class="field-label">Course title</span><input class="input" id="course-title" required placeholder="For example Engineering Statistics and Data Analytics" maxlength="200" value="${esc(edit?.title || '')}"/></label>
    <label><span class="field-label">Lecturer (optional)</span><input class="input" id="course-lecturer" placeholder="Name of the lecturer" maxlength="120" value="${esc(edit?.lecturer || '')}"/></label>
    <fieldset class="schedule-fieldset"><legend class="field-label">Weekly times</legend><div id="schedule-rows">${slots.map(scheduleRowHtml).join('')}</div><button class="button button-quiet button-small" type="button" data-action="course-add-time">Add a weekly time</button></fieldset>
    <div class="form-actions"><button class="button button-gold" type="submit" data-submit="done">${edit ? 'Save course' : 'Add course'} <span>↗</span></button>${edit ? '' : '<button class="button button-quiet" type="submit" data-submit="more">Add and enter another</button>'}${edit && state.role !== 'member' ? '<button class="button button-quiet button-danger" type="button" data-action="course-delete">Remove course</button>' : ''}</div>
  </form><p class="modal-foot">Editors and the owner add courses. Lessons are recorded inside a course, and the weekly times appear on the class home.</p>`;
}
function readCourseForm() {
  const rows = $$('[data-schedule-row]').map((row) => ({
    day: row.querySelector('[data-slot="day"]').value,
    start: row.querySelector('[data-slot="start"]').value,
    end: row.querySelector('[data-slot="end"]').value,
    venue: row.querySelector('[data-slot="venue"]').value.trim() || null
  }));
  const units = $('#course-units').value.trim();
  return {
    code: $('#course-code').value.trim(),
    title: $('#course-title').value.trim(),
    units: units === '' ? null : Number(units),
    lecturer: $('#course-lecturer').value.trim() || null,
    schedule: rows
  };
}
async function saveCourse(more) {
  const body = readCourseForm();
  if (!body.code || !body.title) return;
  for (const slot of body.schedule) {
    if (!slot.start || !slot.end || slot.end <= slot.start) { showInlineError('Each weekly time must end after it starts.'); return; }
  }
  const edit = state.courseEdit;
  const base = `/v1/classes/${encodeURIComponent(state.classInfo.id)}/courses`;
  try {
    const result = edit
      ? await apiRequest(`/v1/courses/${encodeURIComponent(edit.id)}`, { method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) })
      : await apiRequest(base, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
    state.courses = edit ? state.courses.map((course) => course.id === edit.id ? result.course : course) : [...state.courses, result.course];
    render();
    if (more && !edit) {
      state.courseEdit = null;
      showModal('course');
      toast(`${result.course.code} added. Enter the next course.`);
    } else {
      closeModal();
      toast(edit ? `${result.course.code} saved.` : `${result.course.code} added to this class.`);
    }
  } catch (error) { showInlineError(error.message); }
}
async function deleteCourse() {
  const edit = state.courseEdit;
  if (!edit) return;
  try {
    await apiRequest(`/v1/courses/${encodeURIComponent(edit.id)}`, { method:'DELETE' });
    state.courses = state.courses.filter((course) => course.id !== edit.id);
    closeModal();
    render();
    toast(`${edit.code} removed from this class.`);
  } catch (error) { showInlineError(error.message); }
}
async function createLecture() {
  if (!isApiMode()) {
    showInlineError('Join your class through the shared Lectio service before creating a lesson.');
    return;
  }
  const title = $('#lecture-title').value.trim();
  const lectureDate = $('#lecture-date').value;
  if (!title || !lectureDate) return;
  try {
    let lecture;
    if (isApiMode()) {
      const result = await apiRequest(`/v1/classes/${encodeURIComponent(state.classInfo.id)}/lectures`, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ title, lectureDate, ...($('#lecture-course')?.value || state.lessonCourseId || state.courses[0]?.id ? { courseId:$('#lecture-course')?.value || state.lessonCourseId || state.courses[0]?.id } : {}) }) });
      lecture = result.lecture;
    }
    releaseMediaUrls();
    state.lecture = lecture;
    const summary = { id:lecture.id, title:lecture.title, lectureDate:lecture.lectureDate, status:lecture.status, revision:lecture.revision, courseId:lecture.courseId, subjectId:lecture.subjectId, recordings:lecture.recordings || [] };
    if (isApiMode()) {
      state.remoteLectures = [summary, ...state.remoteLectures.filter((row) => row.id !== lecture.id)];
    }
    state.extraRecordings = [];
    state.extraPhotos = [];
    state.selectedRecordingId = null;
    closeModal();
    setView('capture');
    toast('Lesson created. Add a consented recording to continue.');
  } catch (error) { showInlineError(error.message); }
}
function showInlineError(message) {
  const modal = $('#modal');
  const target = modal && !modal.hidden
    ? $('#modal-body')
    : $('#capture-message') || $('#workspace-view');
  if (!target || target.hidden) return toast(message);
  target.querySelectorAll('[data-inline-error]').forEach((node) => node.remove());
  const node = document.createElement('div');
  node.className = 'error-line';
  node.dataset.inlineError = 'true';
  node.setAttribute('role', 'alert');
  node.textContent = message;
  target.prepend(node);
  node.scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
}
async function validateAudioFile(file) {
  const allowed = ['audio/mp4','audio/mpeg','audio/wav','audio/x-wav','audio/webm','audio/ogg','video/mp4'];
  const ext = file.name.split('.').pop().toLowerCase();
  const extAllowed = ['m4a','mp4','mp3','wav','webm','ogg','oga'].includes(ext);
  if (!allowed.includes(file.type) && !extAllowed) throw new Error('Unsupported audio type. Use M4A, MP4, MP3, WAV, WebM or OGG.');
  if (file.size > MAX_AUDIO_BYTES) throw new Error(`This file is ${formatBytes(file.size)}. The limit is ${formatBytes(MAX_AUDIO_BYTES)} per recording.`);
  const objectUrl = URL.createObjectURL(file);
  try {
    const duration = await new Promise((resolve, reject) => {
      const audio = new Audio();
      audio.preload = 'metadata';
      audio.onloadedmetadata = () => {
        // Browser-made WebM has no duration in its header. The service measures it, so do not block here.
        resolve(Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : null);
      };
      audio.onerror = () => reject(new Error('The browser could not read this audio file.'));
      audio.src = objectUrl;
    });
    return duration;
  } finally { URL.revokeObjectURL(objectUrl); }
}
function uploadKey(file) {
  return `lectio.upload.${state.lecture.id}.${file.name}.${file.size}.${file.lastModified || 0}`;
}
function setUploadStatus(message) {
  state.uploadStatus = message;
  const node = $('#upload-status');
  if (node) node.textContent = message;
}
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
// Sends a large file in parts. A dropped connection resumes from the last byte the service has,
// and choosing the same file again later picks the upload up where it stopped.
async function uploadAudioChunked(file) {
  const lectureId = encodeURIComponent(state.lecture.id);
  const key = uploadKey(file);
  let session = null;
  const savedId = localStorage.getItem(key);
  if (savedId) {
    try {
      const existing = (await apiRequest(`/v1/uploads/${encodeURIComponent(savedId)}`)).upload;
      if (existing.sizeBytes === file.size) session = existing;
    } catch { /* expired or gone: start a new one */ }
    if (!session) localStorage.removeItem(key);
  }
  if (!session) {
    session = (await apiRequest(`/v1/lectures/${lectureId}/uploads`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ uploadedBy: state.memberName, fileName: file.name, sizeBytes: file.size })
    })).upload;
    localStorage.setItem(key, session.id);
  }
  const uploadPath = `/v1/uploads/${encodeURIComponent(session.id)}`;
  const chunk = session.chunkBytes || CHUNKED_UPLOAD_FROM_BYTES;
  let offset = session.receivedBytes || 0;
  let failures = 0;
  while (offset < file.size) {
    setUploadStatus(`Uploading ${file.name}: ${Math.floor((offset / file.size) * 100)}% (${formatBytes(offset)} of ${formatBytes(file.size)}). Keep this page open.`);
    const end = Math.min(file.size, offset + chunk);
    try {
      const response = await apiRequest(`${uploadPath}?offset=${offset}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: file.slice(offset, end)
      });
      offset = response.upload.receivedBytes;
      failures = 0;
    } catch (error) {
      const transient = error.code === 'connection_lost' || error.status >= 500 || error.code === 'upload_offset_mismatch';
      if (!transient || ++failures > 6) {
        if (error.status === 404) localStorage.removeItem(key);
        throw error;
      }
      setUploadStatus(`Connection problem. Retrying (${failures} of 6)...`);
      await wait(Math.min(1500 * 2 ** failures, 20000));
      try { offset = (await apiRequest(uploadPath)).upload.receivedBytes; } catch { /* retry the same offset */ }
    }
  }
  setUploadStatus('Upload received. Checking the audio...');
  try {
    const startedIso = state.startedAtByFile.get(file);
    const done = await apiRequest(`${uploadPath}/complete`, { method: 'POST', ...(startedIso ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ startedAt: startedIso }) } : {}) });
    return done.recording;
  } finally {
    localStorage.removeItem(key);
  }
}
async function addAudioFile(file, duration) {
  if (!isApiMode()) throw new Error('Join your connected class before adding a recording. The class service is not connected, so uploads cannot be shared yet.');
  if (state.uploading) throw new Error('An upload is already in progress.');
  state.uploading = true;
  try {
    let recording;
    if (file.size > CHUNKED_UPLOAD_FROM_BYTES) {
      recording = await uploadAudioChunked(file);
    } else {
      setUploadStatus(`Uploading ${file.name}...`);
      const form = new FormData();
      form.append('file', file, file.name);
      form.append('uploadedBy', state.memberName);
      const startedIso = state.startedAtByFile.get(file); if (startedIso) form.append('startedAt', startedIso);
      recording = (await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/recordings`, { method:'POST', body:form })).recording;
    }
    state.lecture.recordings = [...state.lecture.recordings, recording];
    setUploadStatus('');
    state.uploading = false;
    render();
    toast('Recording added to the class.');
  } catch (error) {
    state.uploading = false;
    setUploadStatus('');
    throw error;
  }
}
function parseMoment(value) {
  const text = String(value || '').trim();
  let seconds;
  if (/^\d+(\.\d+)?$/.test(text)) seconds = Number(text);
  else if (/^\d+:\d{2}:\d{2}$/.test(text)) { const [h,m,sec] = text.split(':').map(Number); if (m >= 60 || sec >= 60) throw new Error('In h:mm:ss format, minutes and seconds must be below 60.'); seconds = h * 3600 + m * 60 + sec; }
  else if (/^\d+:\d{2}$/.test(text)) { const [m,s2] = text.split(':').map(Number); if (s2 >= 60) throw new Error('In mm:ss format, seconds must be below 60.'); seconds = m * 60 + s2; }
  else throw new Error('Moment must be seconds, mm:ss or h:mm:ss.');
  if (!Number.isFinite(seconds) || seconds < 0) throw new Error('The moment must be 0 or more.');
  return seconds;
}
async function addPhotoFile(file, momentText) {
  if (!file) return null;
  if (!isApiMode()) throw new Error('Join a connected class before adding board photos. This class is not connected.');
  if (!consentGiven() && !$('#consent-check')?.checked) throw new Error('Tick the permission box first.');
  if (!['image/jpeg','image/png','image/webp'].includes(file.type)) throw new Error(`${file.name} is not a JPEG, PNG or WebP photo.`);
  if (file.size > MAX_PHOTO_BYTES) throw new Error(`${file.name} is ${formatBytes(file.size)}. The limit is ${formatBytes(MAX_PHOTO_BYTES)}.`);
  const form = new FormData();
  form.append('file', file, file.name);
  if (momentText) form.append('timestampSec', String(parseMoment(momentText)));
  if (file.lastModified) form.append('capturedAt', new Date(file.lastModified).toISOString());
  form.append('tzOffsetMinutes', String(-new Date().getTimezoneOffset()));
  form.append('caption', $('#photo-caption')?.value.trim() || '');
  const response = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/photos`, { method:'POST', body:form });
  state.lecture.photos = sortPhotos([...(state.lecture.photos || []), response.photo]);
  return response.photo;
}
async function addPhotoFiles(files) {
  const list = [...files];
  const momentText = $('#photo-time')?.value.trim() || '';
  if (list.length > 1 && momentText) throw new Error('Leave the moment empty when you choose several photos. Lectio places each one from when it was taken.');
  if (momentText) parseMoment(momentText);
  const added = [];
  const failed = [];
  for (const file of list) {
    try { added.push(await addPhotoFile(file, momentText)); }
    catch (error) { failed.push(`${file.name}: ${error.message}`); }
  }
  render();
  const unplaced = added.filter((photo) => photo.placement === 'unplaced').length;
  const parts = [];
  if (added.length) parts.push(`${added.length === 1 ? 'Board photo' : `${added.length} board photos`} added.`);
  if (unplaced) parts.push(`${unplaced === 1 ? 'One photo needs' : `${unplaced} photos need`} a time. Add it under the photo.`);
  if (failed.length) parts.push(failed[0] + (failed.length > 1 ? ` (and ${failed.length - 1} more)` : ''));
  toast(parts.join(' '));
}
function sortPhotos(list) {
  return [...list].sort((a, b) => (a.timestampSec == null) - (b.timestampSec == null) || (a.timestampSec || 0) - (b.timestampSec || 0));
}
const PHOTO_REASONS = {
  no_time: 'Lectio does not know when this photo was taken.',
  no_recording_start: 'No recording of this lecture has a start time yet.',
  outside_recording: 'This photo was taken outside the time of the recording.'
};
function photoPlacementText(photo) {
  if (photo.placement === 'manual') return 'The moment was set by hand.';
  if (photo.placement === 'matched') return photo.placedBy === 'exif' ? 'Placed from the time stored in the photo.' : 'Placed from when the file was made.';
  return PHOTO_REASONS[photo.unplacedReason] || 'This photo is not placed yet.';
}
function canManagePhoto(photo) {
  return canPublish() || (Boolean(photo.uploadedBy) && photo.uploadedBy === state.memberName);
}
function renderPhotoManage(photo) {
  if (!isApiMode() || photo.blob || !canManagePhoto(photo)) return '';
  const id = esc(photo.id);
  const unplaced = photo.placement === 'unplaced';
  return `<details class="photo-edit" ${unplaced ? 'open' : ''}>
    <summary>${unplaced ? 'Set the moment' : 'Change this photo'}<span class="sr-only">: ${esc(photo.caption || photo.fileName)}</span></summary>
    <form class="photo-edit-form" data-photo="${id}">
      <label><span class="field-label">Moment (mm:ss or h:mm:ss)</span><input class="input" id="photo-moment-${id}" inputmode="numeric" autocomplete="off" value="${photo.timestampSec == null ? '' : esc(formatTime(photo.timestampSec))}" placeholder="12:40" /></label>
      <label><span class="field-label">Caption</span><input class="input" id="photo-recaption-${id}" maxlength="300" value="${esc(photo.caption || '')}" /></label>
      <div class="record-row">
        <button class="button button-gold button-small" type="submit">Save</button>
        ${photo.placement === 'manual' && photo.capturedAt ? `<button class="button button-quiet button-small" type="button" data-action="photo-auto" data-photo="${id}">Use the time it was taken</button>` : ''}
        <button class="button button-quiet button-small" type="button" data-action="photo-remove" data-photo="${id}">Remove photo</button>
      </div>
      <p class="microcopy" id="photo-edit-status-${id}" role="status" aria-live="polite"></p>
    </form>
  </details>`;
}
// ---- Board photo text: the words read from a photo, with a way to read or re-read it ----
function boardPanel(photo) {
  if (photo.blob || !isApiMode()) return '';
  return board.boardPanelHtml(photo, {
    esc, aiOn: state.ai.boardReading, canRead: state.ai.boardReading && canManagePhoto(photo),
    stale: state.boardStale.has(photo.id), busy: state.boardBusy.has(photo.id), message: state.boardMessage.get(photo.id) || '',
  });
}
// Redraw only the board panels, so reading never moves the page or loses the place.
function refreshBoardPanels() {
  for (const photo of state.lecture?.photos || []) {
    for (const node of $$(`[id="board-panel-${CSS.escape(photo.id)}"]`)) {
      const focused = node.contains(document.activeElement) ? document.activeElement.dataset?.action : null;
      node.outerHTML = boardPanel(photo);
      if (focused) document.querySelector(`[id="board-panel-${CSS.escape(photo.id)}"] [data-action="${focused}"]`)?.focus();
    }
  }
}
async function readBoardPhoto(photoId) {
  if (state.boardBusy.has(photoId)) return;
  state.boardBusy.add(photoId); state.boardMessage.delete(photoId); state.boardStale.delete(photoId);
  refreshBoardPanels();
  try {
    const data = await apiRequest(`/v1/photos/${encodeURIComponent(photoId)}/read`, { method: 'POST' });
    replacePhoto(data.photo);
  } catch (error) {
    state.boardMessage.set(photoId, error.code === 'provider_not_configured'
      ? 'Reading board photos is not switched on yet.'
      : error.status === 403 ? 'Only the person who added the photo, or an editor, can read it.' : 'Could not reach Lectio to read this photo. Check your connection and try again.');
  } finally {
    state.boardBusy.delete(photoId);
    refreshBoardPanels();
  }
}
// A new photo is read in the background, so ask again every few seconds until it is done.
function watchBoardReads() {
  if (state.boardPoll) return; // already watching
  const waiting = (state.lecture?.photos || []).filter((p) => p.boardStatus === 'pending' && !p.blob && !state.boardStale.has(p.id));
  if (!state.ai.boardReading || !isApiMode() || !waiting.length) return;
  let tries = 0;
  const tick = async () => {
    tries += 1;
    try {
      const fresh = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}`);
      if (fresh.lecture.id === state.lecture?.id) {
        for (const photo of fresh.lecture.photos || []) if (state.lecture.photos.some((p) => p.id === photo.id)) replacePhoto(photo);
      }
    } catch { /* try again on the next tick */ }
    const still = (state.lecture?.photos || []).filter((p) => p.boardStatus === 'pending' && !state.boardStale.has(p.id));
    if (tries >= board.BOARD_POLL_LIMIT) still.forEach((p) => state.boardStale.add(p.id));
    refreshBoardPanels();
    if (still.length && tries < board.BOARD_POLL_LIMIT) state.boardPoll = setTimeout(tick, board.BOARD_POLL_MS);
    else state.boardPoll = null;
  };
  state.boardPoll = setTimeout(tick, board.BOARD_POLL_MS);
}
async function loadAiStatus() {
  if (!isApiMode()) return;
  try {
    const status = await apiRequest('/v1/ai/status', { noInviteToken: true });
    state.ai = { boardReading: status?.boardReading === true };
  } catch { state.ai = { boardReading: false }; }
  if (state.view !== 'landing') render();
}
function renderTimelinePhoto(photo) {
  const url = state.mediaUrls.get(photo.id);
  const active = state.activePhotoId === photo.id;
  const where = photo.timestampSec == null ? 'Not placed yet' : `${formatTime(photo.timestampSec)} · Board photo`;
  const related = photo.relatedNoteHeading ? `<small class="photo-related">Related note: ${esc(photo.relatedNoteHeading)}</small>` : '';
  const how = `<small class="photo-how">${esc(photoPlacementText(photo))}</small>`;
  const openLabel = photo.timestampSec == null ? 'Open board photo.' : `Open board photo and play lecture from ${formatTime(photo.timestampSec)}.`;
  return `<figure class="timeline-photo ${active ? 'active' : ''}" id="timeline-photo-${esc(photo.id)}">
    <button class="timeline-photo-open" type="button" data-action="photo-source" data-photo="${esc(photo.id)}"><span class="sr-only">${openLabel} </span>
      ${url ? `<img src="${url}" alt="${esc(photo.caption || photo.fileName)}" loading="lazy"/>` : `<span class="timeline-photo-placeholder">Open board photo</span>`}
      <span class="timeline-photo-caption"><strong>${esc(photo.caption || photo.fileName)}</strong><small>${where}</small>${how}${related}</span>
    </button>
    ${boardPanel(photo)}
    ${renderPhotoManage(photo)}
  </figure>`;
}
// Photos load their picture quietly as the timeline opens, without redrawing the page.
async function ensurePhotoImages() {
  if (!isApiMode() || !state.lecture) return;
  const todo = (state.lecture.photos || []).filter((photo) => !photo.blob && !state.mediaUrls.has(photo.id) && !state.photoTried.has(photo.id)).slice(0, 24);
  for (const photo of todo) {
    state.photoTried.add(photo.id);
    try {
      const url = await apiMedia(photo.imageAssetId);
      state.mediaUrls.set(photo.id, url);
      const holder = document.querySelector(`#timeline-photo-${CSS.escape(photo.id)} .timeline-photo-placeholder`);
      if (holder) {
        const img = document.createElement('img');
        img.src = url; img.alt = photo.caption || photo.fileName; img.loading = 'lazy';
        holder.replaceWith(img);
      }
    } catch { /* the placeholder stays and can still be opened */ }
  }
}
async function savePhotoEdit(photoId) {
  const status = document.getElementById(`photo-edit-status-${photoId}`);
  const say = (message) => { if (status) status.textContent = message; };
  try {
    const moment = document.getElementById(`photo-moment-${photoId}`).value.trim();
    const caption = document.getElementById(`photo-recaption-${photoId}`).value.trim();
    const photo = (state.lecture.photos || []).find((item) => item.id === photoId);
    const body = { caption };
    if (moment) body.timestampSec = parseMoment(moment);
    else if (photo.placement === 'manual') throw new Error('Type a moment, or use the time it was taken.');
    const data = await apiRequest(`/v1/photos/${encodeURIComponent(photoId)}`, { method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
    replacePhoto(data.photo);
    state.focusSelector = `#timeline-photo-${CSS.escape(photoId)} .timeline-photo-open`;
    render(); toast('Photo updated.');
  } catch (error) { say(error.message); }
}
async function photoAuto(photoId) {
  try {
    const data = await apiRequest(`/v1/photos/${encodeURIComponent(photoId)}`, { method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ timestampSec: null }) });
    replacePhoto(data.photo);
    render();
    toast(data.photo.placement === 'matched' ? 'Photo placed from when it was taken.' : 'Photo returned to automatic placement, but it could not be matched.');
  } catch (error) { toast(error.message); }
}
async function removePhoto(photoId) {
  if (!window.confirm('Remove this photo from the lesson for everyone?')) return;
  try {
    await apiRequest(`/v1/photos/${encodeURIComponent(photoId)}`, { method:'DELETE' });
    const url = state.mediaUrls.get(photoId); if (url) { URL.revokeObjectURL(url); state.mediaUrls.delete(photoId); }
    state.lecture.photos = (state.lecture.photos || []).filter((item) => item.id !== photoId);
    state.focusSelector = '#workspace-view h1';
    render(); toast('Photo removed.');
  } catch (error) { toast(error.message); }
}
function replacePhoto(photo) {
  state.lecture.photos = sortPhotos((state.lecture.photos || []).map((item) => item.id === photo.id ? photo : item));
}
// ---- Graphs: typed numbers become a description and a sound ----
function canManageGraph(graph) {
  return canPublish() || (Boolean(graph.createdBy) && graph.createdBy === state.memberName);
}
function parseGraphPoints(text) {
  const points = [];
  const lines = String(text || '').split(/\r?\n/);
  lines.forEach((raw, index) => {
    const line = raw.trim();
    if (!line) return;
    const parts = line.split(/[\s,;]+/).filter(Boolean);
    const numbers = parts.map(Number);
    if (parts.length !== 2 || numbers.some((n) => !Number.isFinite(n))) throw new Error(`Line ${index + 1}: write two numbers, for example 2, 4.5.`);
    if (numbers.some((n) => Math.abs(n) > 1e9)) throw new Error(`Line ${index + 1}: the numbers must be smaller than one billion.`);
    points.push({ x: numbers[0], y: numbers[1] });
  });
  if (points.length < 2) throw new Error('Add at least 2 lines, one point each.');
  if (points.length > 200) throw new Error('A graph can have at most 200 points.');
  const seen = new Set();
  for (const point of points) {
    if (seen.has(point.x)) throw new Error(`The value ${point.x} appears twice as an x. Each x can appear once.`);
    seen.add(point.x);
  }
  return points;
}
function graphPointsText(graph) {
  return (graph?.points || []).map((point) => `${point.x}, ${point.y}`).join('\n');
}
function renderGraphForm(graph) {
  const photos = (state.lecture?.photos || []).filter((photo) => !photo.blob);
  const options = [`<option value="">No photo</option>`, ...photos.map((photo) => `<option value="${esc(photo.id)}" ${graph?.photoId === photo.id ? 'selected' : ''}>${esc(photo.caption || photo.fileName)}${photo.timestampSec == null ? '' : ` (${formatTime(photo.timestampSec)})`}</option>`)].join('');
  return `<form class="modal-form graph-form" id="graph-form" novalidate>
    <label><span class="field-label">Title</span><input class="input" id="graph-title" required maxlength="120" value="${esc(graph?.title || '')}" placeholder="For example Velocity against time"/></label>
    <div class="form-row">
      <label><span class="field-label">Horizontal axis (optional)</span><input class="input" id="graph-xlabel" maxlength="60" value="${esc(graph?.xLabel || '')}" placeholder="time (s)"/></label>
      <label><span class="field-label">Vertical axis (optional)</span><input class="input" id="graph-ylabel" maxlength="60" value="${esc(graph?.yLabel || '')}" placeholder="velocity (m/s)"/></label>
    </div>
    <label><span class="field-label">Points, one per line as x, y</span><textarea class="input graph-points" id="graph-points" rows="7" spellcheck="false" aria-describedby="graph-points-help" placeholder="0, 0&#10;1, 1&#10;2, 4&#10;3, 9">${esc(graphPointsText(graph))}</textarea></label>
    <p class="microcopy" id="graph-points-help">Type the values you read off the board, or paste two columns from a spreadsheet. Between 2 and 200 points. Lectio joins them with straight lines.</p>
    <div class="form-row">
      <label><span class="field-label">Moment in the lecture (optional)</span><input class="input" id="graph-moment" inputmode="numeric" autocomplete="off" value="${graph?.placement === 'manual' ? esc(formatTime(graph.timestampSec)) : ''}" placeholder="12:40"/></label>
      <label><span class="field-label">Board photo (optional)</span><select class="input" id="graph-photo">${options}</select></label>
    </div>
    <label><span class="field-label">Note (optional)</span><input class="input" id="graph-note" maxlength="500" value="${esc(graph?.note || '')}" placeholder="For example, from the board at the end of the lecture"/></label>
    <p class="form-error" id="graph-error" role="alert"></p>
    <button class="button button-gold" type="submit" id="graph-submit">${graph ? 'Save changes' : 'Add graph'} <span>↗</span></button>
  </form>
  <p class="modal-foot">Without a moment, a graph sits next to its photo. With neither, it is listed under graphs not tied to a moment.</p>`;
}
function replaceGraph(graph) {
  const list = (state.lecture.graphs || []).filter((item) => item.id !== graph.id);
  list.push(graph);
  list.sort((a, b) => (a.timestampSec == null) - (b.timestampSec == null) || (a.timestampSec || 0) - (b.timestampSec || 0));
  state.lecture.graphs = list;
}
async function saveGraph() {
  const error = $('#graph-error');
  const fail = (message) => { if (error) error.textContent = message; $('#graph-submit')?.removeAttribute('disabled'); };
  const edit = state.graphEdit;
  try {
    if (error) error.textContent = '';
    const title = $('#graph-title').value.trim();
    if (!title) throw new Error('Give the graph a title.');
    const body = { title, xLabel: $('#graph-xlabel').value.trim(), yLabel: $('#graph-ylabel').value.trim(), note: $('#graph-note').value.trim(), points: parseGraphPoints($('#graph-points').value) };
    const moment = $('#graph-moment').value.trim();
    body.timestampSec = moment ? parseMoment(moment) : null;
    body.photoId = $('#graph-photo').value || null;
    $('#graph-submit').setAttribute('disabled', '');
    const path = edit ? `/v1/graphs/${encodeURIComponent(edit.id)}` : `/v1/lectures/${encodeURIComponent(state.lecture.id)}/graphs`;
    const data = await apiRequest(path, { method: edit ? 'PATCH' : 'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
    const old = edit ? state.mediaUrls.get(`graph:${edit.soundAssetId}`) : null;
    if (old && edit.soundAssetId !== data.graph.soundAssetId) { URL.revokeObjectURL(old); state.mediaUrls.delete(`graph:${edit.soundAssetId}`); }
    if (state.graphAudio?.id === data.graph.id) stopGraphSound();
    replaceGraph(data.graph);
    closeModal();
    state.focusSelector = `#timeline-graph-${CSS.escape(data.graph.id)} h2`;
    render();
    toast(edit ? 'Graph updated.' : 'Graph added. It is on the lecture timeline.');
  } catch (err) { fail(err.message); }
}
async function removeGraph(graphId) {
  if (!window.confirm('Remove this graph from the lesson for everyone?')) return;
  try {
    await apiRequest(`/v1/graphs/${encodeURIComponent(graphId)}`, { method:'DELETE' });
    const graph = (state.lecture.graphs || []).find((item) => item.id === graphId);
    if (state.graphAudio?.id === graphId) stopGraphSound();
    const key = graph ? `graph:${graph.soundAssetId}` : '';
    const url = state.mediaUrls.get(key); if (url) { URL.revokeObjectURL(url); state.mediaUrls.delete(key); }
    state.lecture.graphs = (state.lecture.graphs || []).filter((item) => item.id !== graphId);
    state.focusSelector = '#workspace-view h1';
    render(); toast('Graph removed.');
  } catch (err) { toast(err.message); }
}
function graphWhere(graph) {
  if (graph.timestampSec == null) return 'Not tied to a moment';
  return `${formatTime(graph.timestampSec)} · Graph${graph.placement === 'photo' ? ', next to its board photo' : ''}`;
}
function renderGraphToolbar() {
  if (!isApiMode() || !state.lecture?.id) return '';
  return `<div class="graph-toolbar"><button class="button button-quiet button-small graph-button" type="button" data-action="graph-add">Add a graph</button><p class="microcopy">Type the numbers of a graph from the board. Lectio describes it in words and plays it as a sound.</p></div>`;
}
function renderTimelineGraph(graph) {
  const id = esc(graph.id);
  const rows = (graph.points || []).map((point) => `<tr><td>${esc(point.x)}</td><td>${esc(point.y)}</td></tr>`).join('');
  const speak = typeof window.speechSynthesis !== 'undefined' && typeof window.SpeechSynthesisUtterance === 'function'
    ? `<button class="button button-quiet button-small graph-button" type="button" data-action="graph-speak" data-graph="${id}">Read the description aloud</button>` : '';
  const manage = canManageGraph(graph)
    ? `<button class="button button-quiet button-small graph-button" type="button" data-action="graph-edit" data-graph="${id}">Change<span class="sr-only"> graph: ${esc(graph.title)}</span></button><button class="button button-quiet button-small graph-button" type="button" data-action="graph-remove" data-graph="${id}">Remove<span class="sr-only"> graph: ${esc(graph.title)}</span></button>` : '';
  return `<article class="timeline-graph" id="timeline-graph-${id}" aria-labelledby="tgh-${id}">
    <h2 id="tgh-${id}" tabindex="-1"><span class="sr-only">Graph: </span>${esc(graph.title)}</h2>
    <p class="graph-meta">${esc(graphWhere(graph))}${graph.createdBy ? ` · Added by ${esc(graph.createdBy)}` : ''}${graph.relatedNoteHeading ? ` · Related note: ${esc(graph.relatedNoteHeading)}` : ''}</p>
    <p class="graph-summary" id="tgs-${id}">${esc(graph.summary)}</p>
    ${graph.note ? `<p class="graph-meta">Note: ${esc(graph.note)}</p>` : ''}
    <div class="record-row">
      <button class="button button-gold button-small graph-button" type="button" data-action="graph-play" data-graph="${id}" aria-describedby="tgs-${id}">Play graph sound</button>
      ${speak}${manage}
    </div>
    <p class="microcopy graph-status" id="graph-status-${id}" role="status" aria-live="polite"></p>
    <details class="graph-values"><summary>Show the values (${(graph.points || []).length} points)</summary>
      <table><caption>Values for ${esc(graph.title)}</caption><thead><tr><th scope="col">${esc(graph.xLabel || 'x')}</th><th scope="col">${esc(graph.yLabel || 'y')}</th></tr></thead><tbody>${rows}</tbody></table>
    </details>
  </article>`;
}
function graphStatus(id, message) {
  const node = document.getElementById(`graph-status-${id}`);
  if (node) node.textContent = message;
}
function setGraphButton(id, playing) {
  const button = document.querySelector(`[data-action="graph-play"][data-graph="${CSS.escape(id)}"]`);
  if (button) button.textContent = playing ? 'Stop graph sound' : 'Play graph sound';
}
function stopGraphSound() {
  if (typeof window.speechSynthesis !== 'undefined') window.speechSynthesis.cancel();
  const current = state.graphAudio;
  state.graphAudio = null;
  if (!current) return;
  current.audio.pause();
  current.audio.removeAttribute('src');
  setGraphButton(current.id, false);
}
async function toggleGraphSound(graphId) {
  const graph = (state.lecture.graphs || []).find((item) => item.id === graphId);
  if (!graph) return;
  if (state.graphAudio?.id === graphId) { stopGraphSound(); graphStatus(graphId, 'Graph sound stopped.'); return; }
  stopGraphSound();
  state.audioElement?.pause();
  graphStatus(graphId, 'Loading the graph sound.');
  const key = `graph:${graph.soundAssetId}`;
  let url = state.mediaUrls.get(key);
  if (!url) { url = await apiMedia(graph.soundAssetId); state.mediaUrls.set(key, url); }
  const audio = new Audio(url);
  state.graphAudio = { id: graphId, audio };
  audio.addEventListener('ended', () => { if (state.graphAudio?.audio === audio) { state.graphAudio = null; setGraphButton(graphId, false); graphStatus(graphId, 'Graph sound finished.'); } });
  setGraphButton(graphId, true);
  graphStatus(graphId, `Playing. It lasts about ${Math.round(graph.soundDurationSec || 0)} seconds.`);
  try { await audio.play(); }
  catch { stopGraphSound(); graphStatus(graphId, 'The graph sound could not be played here. Read the description instead.'); }
}
function toggleGraphSpeech(graphId) {
  const graph = (state.lecture.graphs || []).find((item) => item.id === graphId);
  if (!graph || typeof window.speechSynthesis === 'undefined') return;
  const button = document.querySelector(`[data-action="graph-speak"][data-graph="${CSS.escape(graphId)}"]`);
  if (window.speechSynthesis.speaking && button?.dataset.speaking === 'yes') { window.speechSynthesis.cancel(); return; }
  stopGraphSound();
  state.audioElement?.pause();
  const utterance = new window.SpeechSynthesisUtterance(`${graph.title}. ${graph.summary}`);
  const reset = () => { if (button) { button.dataset.speaking = ''; button.textContent = 'Read the description aloud'; } graphStatus(graphId, ''); };
  utterance.onend = utterance.onerror = reset;
  if (button) { button.dataset.speaking = 'yes'; button.textContent = 'Stop reading'; }
  graphStatus(graphId, 'Reading the description aloud with the voice on this device.');
  window.speechSynthesis.speak(utterance);
}
async function runUpdateCheck() {
  const status = $('#pwa-check-status');
  const say = (message) => { if (status) status.textContent = message; };
  say('Checking.');
  const result = await checkForUpdate();
  if (result.offline) say('You are offline, so Lectio cannot check for a new version.');
  else if (!result.checked) say('Lectio could not check for a new version. Try again in a moment.');
  else if (result.updateReady) say('A new version is ready. Use Update now at the bottom of the page.');
  else say('You have the latest version.');
}
function startRecording() {
  if (!isApiMode()) return toast('Join a connected class before recording. This class is not connected.');
  if (needConsent()) return;
  if (!canRecord()) return toast('Recording is unavailable. Use Upload instead.');
  navigator.mediaDevices.getUserMedia({ audio: { echoCancellation:true, noiseSuppression:true, autoGainControl:true } }).then((stream) => {
    const mimeType = supportedMime();
    const recorder = new MediaRecorder(stream, { ...(mimeType ? { mimeType } : {}), audioBitsPerSecond: RECORDING_BITS_PER_SECOND });
    const chunks = [];
    state.recordBytes = 0;
    recorder.ondataavailable = (event) => {
      if (!event.data.size) return;
      chunks.push(event.data);
      state.recordBytes += event.data.size;
      if (state.recordBytes > MAX_AUDIO_BYTES * 0.95 && recorder.state !== 'inactive') {
        toast('This recording reached the size limit, so Lectio stopped it. Your recording so far will be added.');
        recorder.stop();
      }
    };
    recorder.onerror = () => toast('The browser could not continue recording.');
    recorder.onstop = async () => {
      stream.getTracks().forEach((track) => track.stop());
      clearInterval(state.recordElapsedTimer);
      state.recordElapsedTimer = null;
      releaseWakeLock();
      const duration = (Date.now() - state.recordStartedAt) / 1000;
      const startedIso = new Date(state.recordStartedAt).toISOString();
      const blob = new Blob(chunks, { type: recorder.mimeType || mimeType });
      state.recording = null;
      if (blob.size > MAX_AUDIO_BYTES) { render(); return toast(`The recording is ${formatBytes(blob.size)}, over the ${formatBytes(MAX_AUDIO_BYTES)} limit.`); }
      const ext = (blob.type.includes('mp4') ? 'm4a' : blob.type.includes('ogg') ? 'ogg' : 'webm');
      const file = new File([blob], `lectio-recording-${new Date().toISOString().replace(/[:.]/g,'-')}.${ext}`, { type:blob.type });
      state.startedAtByFile.set(file, startedIso);
      try { await addAudioFile(file, duration); } catch (error) { toast(error.message); }
    };
    state.recording = recorder;
    state.recordStartedAt = Date.now();
    recorder.start(1000);
    render();
    requestWakeLock();
    state.recordElapsedTimer = setInterval(() => {
      const label = $('#record-timer');
      if (label) label.textContent = formatClock((Date.now() - state.recordStartedAt) / 1000);
    }, 1000);
    toast('Recording started. Keep this page open and your screen on until you press Stop.');
  }).catch((error) => toast(error.name === 'NotAllowedError' ? 'Microphone permission was not granted. Use Upload instead.' : `Microphone unavailable: ${error.message}`));
}
async function requestWakeLock() {
  try { state.wakeLock = await navigator.wakeLock?.request('screen'); } catch { state.wakeLock = null; }
}
function releaseWakeLock() {
  try { state.wakeLock?.release(); } catch { /* already released */ }
  state.wakeLock = null;
}
window.addEventListener('beforeunload', (event) => {
  if (state.recording || state.uploading) { event.preventDefault(); event.returnValue = ''; }
});
function stopRecording() {
  if (state.recording && state.recording.state !== 'inactive') state.recording.stop();
}
async function processLecture(reprocess = false) {
  if (!isApiMode()) {
    const message = 'Lectio is not connected to its class service. Connect the service before processing recordings.';
    state.lecture.error = { code:'backend_not_configured', message, retryable:false };
    setView('capture');
    toast('Connect the class service before processing this recording.');
    return;
  }
  const hasAny = allRecordings().length > 0;
  if (!hasAny) return toast('Add at least one recording first.');
  const recordingId = state.selectedRecordingId || undefined;
  state.lecture.error = null;
  try {
    const body = JSON.stringify(recordingId ? { recordingId, review:true } : { review:true });
    const result = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}/${reprocess ? 'reprocess' : 'process'}`, { method:'POST', headers:{'Content-Type':'application/json'}, body });
    state.lecture.job = result.job;
    state.lecture.status = 'processing';
    render();
    await pollJob();
  } catch (error) {
    state.lecture.error = { code:error.code || 'request_failed', message:error.message, retryable:error.status >= 500 };
    render();
    toast(error.message);
  }
}
async function refreshLectureStatus() {
  if (!isApiMode()) return toast('Open a connected class before refreshing its lecture status.');
  try {
    const fresh = await apiRequest(`/v1/lectures/${encodeURIComponent(state.lecture.id)}`);
    state.lecture = fresh.lecture;
    render();
    toast(state.lecture.job?.status === 'running' ? 'The class service is still preparing this lecture.' : state.lecture.job?.status === 'failed' ? (state.lecture.job.error?.message || 'The last processing attempt failed.') : 'Lecture status refreshed.');
  } catch (error) {
    toast(error.message);
  }
}
async function pollJob() {
  const id = state.lecture.id;
  let failures = 0;
  while (true) {
    let data;
    try {
      data = await apiRequest(`/v1/lectures/${encodeURIComponent(id)}/job`);
      failures = 0;
    } catch (error) {
      // A long lecture can take many minutes. Ride out short network drops and server restarts.
      if ((error.code === 'connection_lost' || error.status >= 500) && ++failures <= 30) {
        await new Promise((resolve) => setTimeout(resolve, 4000));
        continue;
      }
      throw error;
    }
    state.lecture.job = data.job;
    state.lastJobPoll = new Date().toISOString();
    render();
    if (data.job.status === 'succeeded' || data.job.status === 'failed') break;
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  const fresh = await apiRequest(`/v1/lectures/${encodeURIComponent(id)}`);
  state.lecture = fresh.lecture;
  if (state.lecture.job?.status === 'failed') {
    toast(state.lecture.job.error?.message || 'Processing failed. The last published notes are unchanged.');
    render();
    return;
  }
  if (state.lecture.review?.available) {
    toast('The notes are ready for your review. Nothing is published yet.');
    await loadReview();
    setView('review');
    return;
  }
  toast(`Revision ${state.lecture.revision} is now published.`);
  render();
}
function audioAssetId(variant = state.audioVariant) {
  const cleanup = (state.view === 'review' && state.review?.cleanup) || state.lecture?.cleanup || {};
  if (variant === 'cleaned') return cleanup.cleanedAudioAssetId || null;
  return cleanup.originalAudioAssetId || currentPublishedRecording()?.audioAssetId || null;
}
async function loadLectureAudio({ variant = state.audioVariant, seekTo = null, play = false } = {}) {
  if (!isApiMode()) throw new Error('Connect to the shared class service before listening to this recording.');
  const assetId = audioAssetId(variant);
  if (!assetId) throw new Error(variant === 'cleaned' ? 'A noise-reduced recording is not available for this lecture.' : 'The published audio source is not available yet.');
  if (!state.audioObjectUrl || state.audioVariant !== variant) {
    if (state.audioObjectUrl) URL.revokeObjectURL(state.audioObjectUrl);
    state.audioObjectUrl = await apiMedia(assetId);
    state.audioVariant = variant;
    render();
  }
  const player = $('#lecture-audio');
  state.audioElement = player;
  if (!player) throw new Error('The audio player could not be opened. Reopen the notes and try again.');
  if (seekTo !== null && Number.isFinite(Number(seekTo))) {
    if (player.readyState < 1) {
      await new Promise((resolve, reject) => {
        const done = () => { cleanup(); resolve(); };
        const fail = () => { cleanup(); reject(new Error('The recording metadata could not be loaded.')); };
        const cleanup = () => { player.removeEventListener('loadedmetadata', done); player.removeEventListener('error', fail); };
        player.addEventListener('loadedmetadata', done, { once:true });
        player.addEventListener('error', fail, { once:true });
      });
    }
    player.currentTime = Math.max(0, Number(seekTo));
  }
  if (play) await player.play();
}
async function activateSource(segmentId) {
  const segment = getSegment(segmentId);
  if (!segment) return;
  state.activeSegmentId = segmentId;
  render();
  try { await loadLectureAudio({ seekTo: segment.startSec, play:true }); }
  catch (error) { toast(error.message || 'The source recording could not be played.'); }
  setTimeout(() => document.getElementById(`timeline-segment-${segmentId}`)?.scrollIntoView({ behavior:'smooth', block:'center' }), 40);
}
async function activatePhoto(photoId) {
  const photo = allPhotos().find((item) => item.id === photoId);
  if (!photo) return;
  state.activePhotoId = photoId;
  if (photo.blob && !state.mediaUrls.has(photo.id)) state.mediaUrls.set(photo.id, URL.createObjectURL(photo.blob));
  if (isApiMode() && !photo.blob && !state.mediaUrls.has(photo.id)) {
    try {
      const url = await apiMedia(photo.imageAssetId);
      state.mediaUrls.set(photo.id, url);
    } catch (error) { render(); return toast(error.message); }
  }
  render();
  if (photo.timestampSec == null) { setTimeout(() => document.getElementById(`timeline-photo-${CSS.escape(photoId)}`)?.scrollIntoView({ behavior:'smooth', block:'center' }), 40); return; }
  try { await loadLectureAudio({ seekTo: photo.timestampSec, play:true }); }
  catch (error) { if (photo.timestampSec != null) toast(`Photo opened. ${error.message}`); }
  setTimeout(() => document.getElementById(`timeline-photo-${photoId}`)?.scrollIntoView({ behavior:'smooth', block:'center' }), 40);
}
function answerQuestion(questionId, choiceId) {
  if (chosenAnswer(questionId) != null) return;
  state.answers[questionId] = choiceId;
  saveProgress('quiz', acct.progressKey(state.lecture?.id, questionId), { choiceId, lectureId: state.lecture?.id });
  render();
}
async function copyInvite() {
  if (!isApiMode()) return toast('Open your connected class before sharing an invitation. This class has no class invitation.');
  const token = state.classInfo?.inviteToken || (canPublish() ? state.token : '');
  if (!token) return toast('Ask an editor or the owner of this class for the invitation.');
  const url = `${location.origin}${location.pathname}#token=${encodeURIComponent(token)}`;
  try {
    if (!navigator.clipboard?.writeText) throw new Error('Clipboard permission is unavailable.');
    await navigator.clipboard.writeText(url);
    toast('Invite link copied.');
  } catch {
    const copied = window.prompt('Copy this class invite link:', url);
    if (!copied) toast('Invite link is ready to copy from the prompt.');
  }
}
// ---- Sharing: link, WhatsApp and QR code ----
function shareTarget() {
  const inLesson = ['notes','capture','quiz','offline','review'].includes(state.view) && state.lecture;
  return { lesson: inLesson ? state.lecture : null };
}
function shareToken() {
  return state.classInfo?.inviteToken || (canPublish() ? state.token : '');
}
function currentShare() {
  const { lesson } = shareTarget();
  const useLesson = lesson && state.shareScope === 'lesson';
  const url = inviteUrl(`${location.origin}${location.pathname}`, shareToken(), useLesson ? lesson.id : '');
  const message = shareMessage({ classTitle: state.classInfo?.title || 'my class', lessonTitle: useLesson ? lesson.title : '', url });
  return { url, message, lesson, useLesson };
}
function renderInviteSafety() {
  const info = state.classInfo || {};
  const changed = info.inviteChangedAt ? `<p class="microcopy">The link was last ${info.inviteActive === false ? 'cancelled' : 'replaced'} by ${esc(info.inviteChangedBy || 'an editor')} on ${esc(formatDate(String(info.inviteChangedAt).slice(0, 10)))}.</p>` : '';
  if (state.shareConfirm) {
    const replacing = state.shareConfirm === 'rotate';
    return `<section class="share-confirm" role="alertdialog" aria-labelledby="share-confirm-heading" aria-describedby="share-confirm-text">
      <h3 id="share-confirm-heading" tabindex="-1">${replacing ? 'Replace this link?' : 'Cancel this link?'}</h3>
      <p id="share-confirm-text">${replacing ? 'The current link and its QR code stop working straight away. Anyone who only has the old link cannot join. You will get a new link to share.' : 'The current link and its QR code stop working straight away, and nobody can join until you create a new link.'} People who are already in ${esc(info.title || 'the class')} stay in.</p>
      <div class="record-row"><button class="button button-gold button-small" type="button" data-action="share-confirm-yes">${replacing ? 'Yes, replace the link' : 'Yes, cancel the link'}</button><button class="button button-quiet button-small" type="button" data-action="share-confirm-no">Keep the current link</button></div>
    </section>`;
  }
  return `<section class="share-safety" aria-labelledby="share-safety-heading">
    <h3 id="share-safety-heading">If the link got out</h3>
    <p>Replace it, and the old link and QR code stop working. People who are already in the class stay in.</p>
    <div class="record-row"><button class="button button-quiet button-small" type="button" data-action="share-rotate">Replace this link</button><button class="button button-quiet button-small" type="button" data-action="share-cancel">Cancel the link</button></div>
    ${changed}
  </section>`;
}
function renderShareOff() {
  const info = state.classInfo || {};
  return `<div class="share-modal">
    <p class="share-warning" role="status"><strong>Invitations are off for ${esc(info.title || 'this class')}.</strong> Nobody can join with an old link or QR code. People who are already in the class are not affected.</p>
    ${info.inviteChangedAt ? `<p class="microcopy">The link was cancelled by ${esc(info.inviteChangedBy || 'an editor')} on ${esc(formatDate(String(info.inviteChangedAt).slice(0, 10)))}.</p>` : ''}
    <div class="share-actions"><button class="button button-gold" type="button" data-action="share-rotate-now">Create a new link</button></div>
    <p class="microcopy" id="share-status" role="status" aria-live="polite"></p>
  </div>`;
}
function renderShareBody() {
  if (state.classInfo?.inviteActive === false) return renderShareOff();
  const { url, message, lesson, useLesson } = currentShare();
  const scope = lesson ? `<fieldset class="share-scope"><legend class="field-label">What should the link open?</legend>
      <label class="share-radio"><input type="radio" name="share-scope" value="class" ${useLesson ? '' : 'checked'} /><span>The class home</span></label>
      <label class="share-radio"><input type="radio" name="share-scope" value="lesson" ${useLesson ? 'checked' : ''} /><span>This lesson: ${esc(lesson.title)}</span></label></fieldset>` : '';
  return `<div class="share-modal">
    <p class="share-warning" role="note"><strong>Anyone who opens this link can join ${esc(state.classInfo?.title || 'the class')} as a member.</strong> Share it only with your class.</p>
    ${scope}
    <label><span class="field-label">Invitation link</span><input class="input" id="share-link" readonly value="${esc(url)}" /></label>
    <div class="share-actions">
      <a class="button button-gold" id="share-whatsapp" href="${esc(whatsappUrl(message))}" target="_blank" rel="noopener noreferrer">Share on WhatsApp<span class="sr-only"> (opens WhatsApp in a new tab)</span></a>
      ${navigator.share ? '<button class="button button-quiet" type="button" data-action="share-native">Share another way</button>' : ''}
      <button class="button button-quiet" type="button" data-action="share-copy">Copy link</button>
    </div>
    <div class="share-qr">
      <div class="share-qr-code" role="img" aria-label="QR code for the invitation link. Point a phone camera at it to open the invitation.">${qrSvg(url, 220)}</div>
      <div class="share-qr-copy">
        <p><strong>Scan to join.</strong> Show this code on a screen or print it. Classmates point their phone camera at it and tap the link that appears.</p>
        <button class="button button-quiet button-small" type="button" data-action="share-qr-download">Download the QR code (PNG)</button>
      </div>
    </div>
    ${renderInviteSafety()}
    <p class="modal-foot">The invitation sits after the # in the address, and a browser does not send that part to the website.</p>
    <p class="microcopy" id="share-status" role="status" aria-live="polite"></p>
  </div>`;
}
function openShare() {
  if (!isApiMode()) return toast('Open your connected class before sharing an invitation.');
  if (!shareToken() && !(canPublish() && state.classInfo?.inviteActive === false)) return toast('Ask an editor or the owner of this class for the invitation.');
  state.shareConfirm = null;
  state.shareScope = shareTarget().lesson ? 'lesson' : 'class';
  showModal('share');
}
function setShareStatus(message) { const node = $('#share-status'); if (node) node.textContent = message; }
async function shareCopy() {
  const { url } = currentShare();
  try {
    if (!navigator.clipboard?.writeText) throw new Error('unavailable');
    await navigator.clipboard.writeText(url);
    setShareStatus('Link copied.');
  } catch {
    const field = $('#share-link'); field?.focus(); field?.select();
    setShareStatus('Press Ctrl+C or long-press to copy the selected link.');
  }
}
async function shareNative() {
  const { message, url } = currentShare();
  try { await navigator.share({ title: 'Join my class on Lectio', text: message.replace(url, '').trim(), url }); }
  catch (error) { if (error?.name !== 'AbortError') setShareStatus('Sharing was not possible here. Use Copy link instead.'); }
}
async function shareQrDownload() {
  try {
    const { url } = currentShare();
    const blob = await qrPngBlob(url, 1024);
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = 'lectio-invitation-qr.png';
    document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 4000);
    setShareStatus('QR code saved as lectio-invitation-qr.png.');
  } catch (error) { setShareStatus(error.message); }
}
async function changeInvite(action) {
  const classId = encodeURIComponent(state.classInfo.id);
  const path = action === 'cancel' ? `/v1/classes/${classId}/invite` : `/v1/classes/${classId}/invite/rotate`;
  try {
    const data = await apiRequest(path, { method: action === 'cancel' ? 'DELETE' : 'POST' });
    state.classInfo = { ...state.classInfo, ...data.class };
    if (data.class.inviteToken) { state.token = data.class.inviteToken; localStorage.setItem(STORE.token, state.token); }
    state.shareConfirm = null;
    $('#modal-body').innerHTML = renderShareBody();
    setShareStatus(action === 'cancel' ? 'The link was cancelled. The old link and QR code no longer work.' : 'The link was replaced. The old link and QR code no longer work. Share the new one.');
    ($('#share-link') || $('[data-action="share-rotate-now"]'))?.focus();
  } catch (error) {
    state.shareConfirm = null;
    $('#modal-body').innerHTML = renderShareBody();
    setShareStatus(error.message);
  }
}
function setShareConfirm(kind) {
  const previous = state.shareConfirm;
  state.shareConfirm = kind;
  $('#modal-body').innerHTML = renderShareBody();
  ($('#share-confirm-heading') || $(previous === 'cancel' ? '[data-action="share-cancel"]' : '[data-action="share-rotate"]'))?.focus();
}
async function openLessonById(id) {
  const fresh = await apiRequest(`/v1/lectures/${encodeURIComponent(id)}`);
  if (state.lecture?.id !== fresh.lecture.id) releaseMediaUrls();
  state.lecture = fresh.lecture;
  state.selectedRecordingId = state.lecture.selection?.recordingId || null;
  state.answers = {};
  state.newerRevision = 0;
  await loadFlags();
  if (state.lecture.status === 'ready') saveProgress('study', acct.progressKey(state.lecture.id, 'opened'), { lectureId: state.lecture.id });
  setView(state.lecture.status === 'ready' ? 'notes' : 'capture');
}
function leaveClass() {
  releaseMediaUrls();
  state.token = '';
  state.memberToken = '';
  state.role = 'member';
  state.courses = [];
  state.members = [];
  state.classInfo = null;
  state.lecture = null;
  state.remoteLectures = [];
  state.localLectures = [];
  state.extraRecordings = [];
  state.extraPhotos = [];
  state.selectedRecordingId = null;
  localStorage.removeItem(STORE.token);
  localStorage.removeItem(STORE.memberToken);
  localStorage.removeItem(STORE.classId);
  setView(HOME_VIEW);
  toast('This browser has left the class. The shared class and its recordings have not been deleted.');
}

async function testApiService() {
  const input = $('#api-base');
  const status = $('#service-connection-status');
  const button = $('[data-action="test-api"]');
  const candidate = (input?.value || '').trim().replace(/\/+$/, '');
  if (!status || !button) return;

  if (!candidate) {
    status.dataset.state = 'error';
    status.textContent = 'Enter the class service address before testing the connection.';
    input?.focus();
    return;
  }

  let parsed;
  try {
    parsed = new URL(candidate);
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
      throw new Error('Enter a valid service address using HTTP or HTTPS, without credentials or URL parameters.');
    }
  } catch (error) {
    status.dataset.state = 'error';
    status.textContent = error.message || 'Enter a valid service address, for example http://localhost:8000.';
    return;
  }

  status.dataset.state = 'checking';
  status.textContent = 'Checking the Lectio service…';
  button.disabled = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch(`${candidate}/health`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
      signal: controller.signal
    });
    if (!response.ok) throw new Error(`The service responded with HTTP ${response.status}.`);
    let health;
    try { health = await response.json(); }
    catch { throw new Error('The address responded, but did not return a valid Lectio health response.'); }
    if (health?.ok !== true) throw new Error('The address responded, but it is not reporting a healthy Lectio service.');

    state.apiBaseUrl = candidate;
    localStorage.setItem(STORE.api, candidate);
    render();
    const result = $('#service-connection-status');
    if (result) {
      result.dataset.state = 'success';
      result.textContent = 'Connected. The Lectio class service passed its health check.';
    }
    toast('Lectio service connected and address saved.');
  } catch (error) {
    status.dataset.state = 'error';
    status.textContent = error.name === 'AbortError'
      ? 'The service check timed out. Confirm that the backend is running and try again.'
      : error instanceof TypeError
        ? 'The browser could not reach the service. Check the address, confirm the backend is running, and allow this website origin in CORS_ORIGINS.'
        : error.message || 'The service check failed. Confirm the address and try again.';
  } finally {
    clearTimeout(timeout);
    const currentButton = $('[data-action="test-api"]');
    if (currentButton) currentButton.disabled = false;
  }
}

function saveSettings() {
  const api = $('#api-base')?.value.trim() || '';
  state.apiBaseUrl = api.replace(/\/$/, '');
  localStorage.setItem(STORE.api, state.apiBaseUrl);
  toast(state.apiBaseUrl ? 'Service address saved. Open a class invitation to verify access.' : 'Service address cleared. Class actions are unavailable until a service is configured.');
  render();
}
function saveToken() {
  state.token = $('#invite-token')?.value.trim() || '';
  localStorage.setItem(STORE.token, state.token);
  toast('Invite token saved for this browser.');
}
function saveName() {
  state.memberName = $('#display-name')?.value.trim() || state.memberName;
  localStorage.setItem(STORE.name, state.memberName);
  toast('Display name saved.');
  render();
}

async function downloadStudyPack() {
  if (!state.lecture || !state.lecture.export?.available) return toast('The study pack will be available after this lecture has been processed.');
  if (!isApiMode()) return toast('Connect to the class service before downloading its study pack.');
  const blob = await apiRequest(state.lecture.export.downloadPath);
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `${state.lecture.courseCode.toLowerCase().replace(/[^a-z0-9]+/g,'-')}-study-pack.zip`;
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
  toast('Study pack downloaded from the class service.');
}

function wireDynamicInputs() {
  const consent = $('#consent-check');
  if (consent) consent.addEventListener('change', () => {
    setConsent(consent.checked);
    state.consentNeeded = false;
    if (consent.checked) { const note = $('.consent-needed'); if (note) note.remove(); $('.capture-consent')?.classList.remove('needs'); }
  });
}
// Asking for permission is a tick box near the top. Buttons stay usable; if it is not ticked yet, the box says so.
function needConsent() {
  if (consentGiven()) return false;
  state.consentNeeded = true;
  state.focusSelector = '#consent-check';
  render();
  return true;
}

const HERO_VIDEO_SOURCES = [
  { file:'/videos/lectio-hero.mp4', poster:'/videos/posters/lectio-hero.jpg', title:'In the lecture hall' },
  { file:'/videos/lectio-lecture.mp4', poster:'/videos/posters/lectio-lecture.jpg', title:'Following the lecturer' },
  { file:'/videos/lectio-notes.mp4', poster:'/videos/posters/lectio-notes.jpg', title:'Keeping the important details' },
  { file:'/videos/lectio-board.mp4', poster:'/videos/posters/lectio-board.jpg', title:'What happens at the board' },
  { file:'/videos/lectio-study.mp4', poster:'/videos/posters/lectio-study.jpg', title:'Studying together' }
];
let heroVideos = [];
let heroVideoIndex = 0;
let heroVideoTimer = null;
let heroVideoPaused = false;

function heroMotionAllowed() {
  return !matchMedia('(prefers-reduced-motion: reduce)').matches && !navigator.connection?.saveData;
}
function startHeroTimer() {
  clearInterval(heroVideoTimer);
  heroVideoTimer = null;
  if (heroVideoPaused || !heroMotionAllowed() || heroVideos.length < 2) return;
  heroVideoTimer = setInterval(() => moveHeroVideo(1), 7600);
}
function setHeroPaused(paused) {
  heroVideoPaused = paused;
  const video = $('#hero-video');
  const toggle = $('#hero-video-toggle');
  if (toggle) {
    toggle.setAttribute('aria-pressed', String(paused));
    toggle.setAttribute('aria-label', paused ? 'Play videos' : 'Pause videos');
    const icon = $('span', toggle); if (icon) icon.innerHTML = paused ? '&#9654;' : '&#10074;&#10074;';
  }
  if (paused) { video?.pause(); clearInterval(heroVideoTimer); heroVideoTimer = null; }
  else { video?.play().catch(() => {}); startHeroTimer(); }
}
// Hero clips are decorative and silent. They load only when the carousel is on screen,
// and not at all when the visitor prefers reduced motion or has Data Saver on.
function initHeroVideoCarousel() {
  const panel = $('#hero-video-carousel');
  if (!panel) return;
  heroVideos = [...HERO_VIDEO_SOURCES];
  const dots = $('#hero-video-dots');
  dots.innerHTML = heroVideos.map((clip, index) => `<button type="button" data-action="video-select" data-index="${index}" aria-label="Show video ${index + 1}: ${esc(clip.title)}" aria-current="${index === 0 ? 'true' : 'false'}"><i aria-hidden="true"></i></button>`).join('');
  if (!heroMotionAllowed()) {
    heroVideoPaused = true;
    setHeroPaused(true);
    return;
  }
  const begin = () => { showHeroVideo(0); startHeroTimer(); };
  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) { observer.disconnect(); begin(); }
    }, { rootMargin: '120px' });
    observer.observe(panel);
  } else begin();
  panel.addEventListener('mouseenter', () => { clearInterval(heroVideoTimer); heroVideoTimer = null; });
  panel.addEventListener('mouseleave', startHeroTimer);
  panel.addEventListener('focusin', () => { clearInterval(heroVideoTimer); heroVideoTimer = null; });
  panel.addEventListener('focusout', startHeroTimer);
}
function showHeroVideo(index) {
  if (!heroVideos.length) return;
  heroVideoIndex = (index + heroVideos.length) % heroVideos.length;
  const clip = heroVideos[heroVideoIndex];
  const video = $('#hero-video');
  if (!video) return;
  video.classList.remove('ready');
  video.pause();
  video.poster = clip.poster;
  $('#hero-video-title').textContent = clip.title;
  $$('#hero-video-dots button').forEach((button, i) => button.setAttribute('aria-current', i === heroVideoIndex ? 'true' : 'false'));
  if (heroVideoPaused) return; // keep the poster; nothing downloads until the visitor presses play
  video.src = clip.file;
  video.onloadeddata = () => video.classList.add('ready');
  video.onerror = () => {
    heroVideos.splice(heroVideoIndex, 1);
    if (heroVideos.length) showHeroVideo(heroVideoIndex % heroVideos.length);
    else $('#hero-video-carousel').hidden = true;
  };
  video.load();
  video.play().catch(() => {});
}
function moveHeroVideo(step) {
  if (!heroVideos.length) return;
  heroVideoPaused = false;
  setHeroPaused(false);
  showHeroVideo(heroVideoIndex + step);
  startHeroTimer();
}

// Main interaction delegation.
document.addEventListener('click', async (event) => {
  const actionNode = event.target.closest('[data-action]');
  if (!actionNode) return;
  const action = actionNode.dataset.action;
  try {
    if (action === 'home') { setView(APP_LAUNCH && state.classInfo ? 'workspace' : HOME_VIEW); history.replaceState(null,'',location.pathname + location.search); }
    else if (action === 'about') { setView('landing'); }
    else if (action === 'account-signin') startSignIn(actionNode.dataset.intent);
    else if (action === 'account-signout') signOut();
    else if (action === 'account-retry') await completeSignIn(state.auth.token);
    else if (action === 'devices-show') await loadDevices();
    else if (action === 'device-remove-ask') { state.auth.confirmRemove = actionNode.dataset.device; render(); $(`[data-action="device-remove-yes"]`)?.focus(); }
    else if (action === 'device-remove-cancel') { state.auth.confirmRemove = ''; render(); }
    else if (action === 'device-remove-yes') await removeDevice(actionNode.dataset.device);
    else if (action === 'restore-open') await openRestoredClass(Number(actionNode.dataset.index));
    else if (action === 'prompt-dismiss') { acct.dismissPrompt(localStorage); render(); }
    else if (action === 'tour-skip' || action === 'tour-done') closeTour();
    else if (action === 'tour-next') moveTour(1);
    else if (action === 'tour-back') moveTour(-1);
    else if (action === 'tour-replay') openTour(0);
    else if (action === 'start-open') await openApp();
    else if (action === 'app-status') showModal('app-status');
    else if (action === 'start-join') showModal('join');
    else if (action === 'start-create') showModal('create');
    else if (action === 'video-toggle') setHeroPaused(!heroVideoPaused);
    else if (action === 'video-prev') moveHeroVideo(-1);
    else if (action === 'video-next') moveHeroVideo(1);
    else if (action === 'video-select') moveHeroVideo(Number(actionNode.dataset.index) - heroVideoIndex);
    else if (action === 'modal-settings') { closeModal(); setView('settings'); }
    else if (action === 'join-open') showModal('join');
    else if (action === 'create-open') showModal('create');
    else if (action === 'modal-close') closeModal();
    else if (action === 'view') { setView(actionNode.dataset.view); if (state.view === 'people') await loadMembers(); if (state.view === 'review') await loadReview(); if (state.view === 'notes') await loadFlags(); }
    else if (action === 'lecture-create') { state.lessonCourseId = actionNode.dataset.courseId || ''; showModal('lecture'); }
    else if (action === 'course-create') { state.courseEdit = null; showModal('course'); }
    else if (action === 'course-edit') { state.courseEdit = state.courses.find((course) => course.id === actionNode.dataset.courseId) || null; if (state.courseEdit) showModal('course'); }
    else if (action === 'course-add-time') {
      const rows = $('#schedule-rows');
      if (rows.children.length >= COURSE_MAX_TIMES) { toast(`A course can have at most ${COURSE_MAX_TIMES} weekly times.`); }
      else { rows.insertAdjacentHTML('beforeend', scheduleRowHtml()); rows.lastElementChild.querySelector('select')?.focus(); }
    }
    else if (action === 'course-remove-time') { const row = actionNode.closest('[data-schedule-row]'); const next = row.nextElementSibling || row.previousElementSibling; row.remove(); (next?.querySelector('select') || $('[data-action="course-add-time"]'))?.focus(); }
    else if (action === 'course-delete') await deleteCourse();
    else if (action === 'flag-open') {
      const note = (state.lecture.notes?.sections || []).find((item) => item.id === actionNode.dataset.note);
      if (note) { state.flagTarget = note; showModal('flag'); }
    }
    else if (action === 'flag-resolve') await resolveFlag(actionNode.dataset.flagId, actionNode.dataset.outcome);
    else if (action === 'load-newer') await loadNewerVersion();
    else if (action === 'graph-add') { state.graphEdit = null; showModal('graph'); }
    else if (action === 'graph-edit') { state.graphEdit = (state.lecture.graphs || []).find((item) => item.id === actionNode.dataset.graph) || null; if (state.graphEdit) showModal('graph'); }
    else if (action === 'graph-remove') await removeGraph(actionNode.dataset.graph);
    else if (action === 'graph-play') await toggleGraphSound(actionNode.dataset.graph);
    else if (action === 'graph-speak') toggleGraphSpeech(actionNode.dataset.graph);
    else if (action === 'pwa-install') { const choice = await promptInstall(); if (choice.outcome === 'accepted') { closeModal(); toast('Lectio is being installed.'); } else showModal('app-status'); }
    else if (action === 'pwa-update') applyUpdate();
    else if (action === 'pwa-dismiss') dismissUpdate();
    else if (action === 'pwa-check') await runUpdateCheck();
    else if (action === 'photo-auto') await photoAuto(actionNode.dataset.photo);
    else if (action === 'photo-read') await readBoardPhoto(actionNode.dataset.photo);
    else if (action === 'photo-remove') await removePhoto(actionNode.dataset.photo);
    else if (action === 'marker-add') addMarker(actionNode.dataset.segment);
    else if (action === 'marker-remove') removeMarker(actionNode.dataset.markerId);
    else if (action === 'review-publish') await publishReview();
    else if (action === 'review-discard') await discardReview();
    else if (action === 'review-more') { state.reviewShown += 120; state.focusSelector = ''; render(); }
    else if (action === 'open-lecture') {
      const id = actionNode.dataset.id;
      if (isApiMode()) { const nextLecture = (await apiRequest(`/v1/lectures/${encodeURIComponent(id)}`)).lecture; if (state.lecture?.id !== nextLecture.id) releaseMediaUrls(); state.lecture = nextLecture; }
      else if (state.lecture?.id !== id) throw new Error("We couldn't find that lecture. Open a class invitation to access shared course material.");
      state.selectedRecordingId = state.lecture?.selection?.recordingId || null;
      state.answers = {};
      if (canPublish() && state.lecture?.review?.available && !state.lecture.revision) { await loadReview(); setView('review'); }
      else { state.newerRevision = 0; await loadFlags(); if (state.lecture?.status === 'ready') saveProgress('study', acct.progressKey(state.lecture.id, 'opened'), { lectureId: state.lecture.id }); setView(state.lecture?.status === 'ready' ? 'notes' : 'capture'); }
    }
    else if (action === 'copy-invite') copyInvite();
    else if (action === 'share-open') openShare();
    else if (action === 'share-copy') await shareCopy();
    else if (action === 'share-rotate') setShareConfirm('rotate');
    else if (action === 'share-cancel') setShareConfirm('cancel');
    else if (action === 'share-confirm-no') setShareConfirm(null);
    else if (action === 'share-confirm-yes') await changeInvite(state.shareConfirm === 'cancel' ? 'cancel' : 'rotate');
    else if (action === 'share-rotate-now') await changeInvite('rotate');
    else if (action === 'share-native') await shareNative();
    else if (action === 'share-qr-download') await shareQrDownload();
    else if (action === 'refresh-lecture') await refreshLectureStatus();
    else if (action === 'record-start') startRecording();
    else if (action === 'pick-audio') { if (!needConsent()) $('#audio-upload')?.click(); }
    else if (action === 'pick-photos') { if (!needConsent()) $('#photo-upload')?.click(); }
    else if (action === 'record-stop') stopRecording();
    else if (action === 'process') processLecture(state.lecture.revision > 0);
    else if (action === 'source') await activateSource(actionNode.dataset.segment);
    else if (action === 'audio-load') await loadLectureAudio({ play:false });
    else if (action === 'audio-variant') await loadLectureAudio({ variant:actionNode.dataset.variant, play:false });
    else if (action === 'photo-source') await activatePhoto(actionNode.dataset.photo);
    else if (action === 'answer') answerQuestion(actionNode.dataset.question, actionNode.dataset.choice);
    else if (action === 'download-pack') await downloadStudyPack();
    else if (action === 'recording-listen') await loadRecordingPreview(actionNode.dataset.recordingId);
    else if (action === 'save-api') saveSettings();
    else if (action === 'test-api') await testApiService();
    else if (action === 'leave-class') leaveClass();
    else if (action === 'save-token') saveToken();
    else if (action === 'save-name') saveName();
    else if (action === 'menu-toggle') $('.coco-nav')?.classList.toggle('open');
  } catch (error) { toast(error.message || 'Something went wrong.'); }
});

document.addEventListener('submit', async (event) => {
  if (event.target.id === 'create-form') { event.preventDefault(); await createClass(event.target); }
  if (event.target.id === 'join-form') { event.preventDefault(); await joinClass(); }
  if (event.target.id === 'lecture-form') { event.preventDefault(); await createLecture(); }
  if (event.target.id === 'course-form') { event.preventDefault(); await saveCourse(event.submitter?.dataset.submit === 'more'); }
  if (event.target.id === 'graph-form') { event.preventDefault(); await saveGraph(); }
  if (event.target.id === 'flag-form') { event.preventDefault(); await createFlag(); }
  if (event.target.classList?.contains('photo-edit-form')) { event.preventDefault(); await savePhotoEdit(event.target.dataset.photo); }
});
document.addEventListener('change', async (event) => {
  if (event.target.id === 'audio-upload') {
    const file = event.target.files?.[0]; if (!file) return;
    if (needConsent()) { event.target.value=''; return; }
    try { const duration = await validateAudioFile(file); await addAudioFile(file,duration); }
    catch (error) { toast(error.message); }
    event.target.value = '';
  }
  if (event.target.name === 'share-scope') {
    state.shareScope = event.target.value;
    $('#modal-body').innerHTML = renderShareBody();
    $(`input[name="share-scope"][value="${state.shareScope}"]`)?.focus();
    return;
  }
  if (event.target.id === 'photo-upload') {
    const files = [...(event.target.files || [])]; if (!files.length) return;
    if (needConsent()) { event.target.value = ''; return; }
    try { await addPhotoFiles(files); } catch (error) { toast(error.message); }
    event.target.value = '';
  }
  if (event.target.dataset?.markerNote) {
    await saveMarkerNote(event.target.dataset.markerNote, event.target.value.trim());
    return;
  }
  if (event.target.dataset?.roleFor) {
    await changeRole(event.target.dataset.roleFor, event.target.value, event.target);
    return;
  }
  if (event.target.name === 'recording-choice') {
    state.selectedRecordingId = event.target.value;
    toast('New source selected. Use Reprocess to publish notes from it.');
    render();
  }
});

// A shared invite fragment pre-fills the join form. It never exposes the token to a server URL.
// Coming back from Google: the short-lived sign-in is in the address after the #. Take it out of the address at once.
const signInReturn = acct.parseSignInHash(location.hash);
if (signInReturn) history.replaceState(null, '', acct.cleanAddress(location));
const returningFromSignIn = Boolean(signInReturn) || new URLSearchParams(location.search).get('signin') === '1';
if (returningFromSignIn) { if (!signInReturn) history.replaceState(null, '', acct.cleanAddress(location)); state.view = 'welcome'; state.tour.skipAuto = true; }
const initialParams = new URLSearchParams(location.hash.slice(1));
const initialToken = initialParams.get('token');
state.pendingLessonId = initialParams.get('lesson') || '';
// Someone who is already in this class does not need to join again.
const alreadyInClass = Boolean(initialToken && state.memberToken && state.token === initialToken);
if (initialToken && !alreadyInClass) {
  showModal('join');
  const input = $('#join-token'); if (input) input.value = initialToken;
}

// Gentle parallax, with no scroll hijack and a reduced-motion fallback.
if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
  let scheduled = false;
  window.addEventListener('scroll', () => {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      const y = window.scrollY || 0;
      $$('[data-parallax]').forEach((node) => { node.style.transform = `translate3d(0, ${Math.min(38,y * .075)}px, 0)`; });
      scheduled = false;
    });
  }, { passive:true });
}
initPwa({
  isBusy: () => Boolean(state.recording || state.uploading),
  toast,
  announce: (message) => { const live = $('#pwa-live'); if (live) { live.textContent = ''; setTimeout(() => { live.textContent = message; }, 30); } },
});
onPwaChange(() => {
  if (state.currentModal === 'app-status' && !$('#modal').hidden) $('#modal-body').innerHTML = renderAppStatus();
});
render();
startVersionWatch();
initHeroVideoCarousel();
if (!initialToken || alreadyInClass) {
  state.opening = (APP_LAUNCH || returningFromSignIn) && hasSavedClass();
  if (state.opening) render();
  restoreSavedClass().finally(() => {
    // A saved class that could not be reopened leaves the start screen, not the introduction page.
    if (state.opening) { state.opening = false; if (state.view === 'welcome') render(); }
    maybeOfferTour();
  });
}
// Ask the class service whether sign-in is switched on. Until it says yes, none of the sign-in screens exist.
(async () => {
  await loadAuthConfig();
  await loadAiStatus();
  if (signInReturn?.accessToken && authOn()) {
    await sleepUntilClassSettled();
    await completeSignIn(signInReturn.accessToken);
  } else if (signInReturn?.error && authOn()) {
    state.auth.error = 'The Google sign-in did not finish. You can try again whenever you like.';
    setView('account');
  } else { loadProgress(); }
})();
function sleepUntilClassSettled() {
  return new Promise((resolve) => { const started = Date.now(); const tick = () => { if (!state.opening || Date.now() - started > 8000) resolve(); else setTimeout(tick, 100); }; tick(); });
}
