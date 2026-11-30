(function () {
  'use strict';
  var root = document.getElementById('lectio-manifest');
  var data;
  try { data = JSON.parse(root.textContent); }
  catch (error) { document.getElementById('lecture-title').textContent = 'Study pack could not be read'; return; }
  var lecture = data.lecture || data;
  var $ = function (id) { return document.getElementById(id); };
  var segmentById = {};
  (lecture.transcript && lecture.transcript.segments || []).forEach(function (segment) { segmentById[segment.id] = segment; });
  $('lecture-title').textContent = lecture.title || 'Untitled lecture';
  $('lecture-meta').textContent = [lecture.courseCode, lecture.lectureDate ? 'Date ' + lecture.lectureDate : '', 'Revision ' + (lecture.revision || 0)].filter(Boolean).join('. ');
  $('revision-label').textContent = 'Revision ' + (lecture.revision || 0);
  var pack = lecture.pack || {};
  var packRevision = Number(pack.revision != null ? pack.revision : lecture.revision) || 0;
  $('pack-info').textContent = 'Saved version: revision ' + packRevision + (pack.publishedAt ? ', published ' + day(pack.publishedAt) : '') + (pack.builtAt ? '. Downloaded ' + day(pack.builtAt) : '') + '.';
  var markerBySegment = {};
  (lecture.markers || []).forEach(function (marker) { markerBySegment[marker.segmentId] = marker; });
  if ((lecture.markers || []).length) {
    var count = lecture.markers.length;
    $('marker-notice').hidden = false;
    $('marker-notice').textContent = count + (count === 1 ? ' passage is' : ' passages are') + ' marked as unclear because the audio was hard to hear. Check the recording before you rely on those lines.';
  }
  checkForNewerVersion();
  var selected = (lecture.recordings || []).find(function (r) { return r.id === (lecture.selection || {}).recordingId; });
  var audioPath = selected && selected.audioUrl && !selected.audioUrl.match(/^https?:|^\//) ? selected.audioUrl : null;
  if (audioPath) {
    $('audio-section').hidden = false;
    $('lecture-audio').src = audioPath;
    $('audio-label').textContent = selected.fileName || 'Original recording';
    $('media-notice').textContent = 'This pack contains a local audio file. No network request is needed.';
  } else {
    $('media-notice').textContent = 'This study pack contains notes, a transcript and practice questions. No source audio file was supplied, so playback is not included.';
  }
  function jump(id) {
    var segment = segmentById[id];
    if (!segment) return;
    document.querySelectorAll('.segment').forEach(function (item) { item.classList.toggle('active', item.getAttribute('data-id') === id); });
    if (!$('audio-section').hidden) {
      $('lecture-audio').currentTime = segment.startSec || 0;
      $('lecture-audio').play().catch(function () {});
    }
    $('transcript').scrollIntoView({ behavior:'smooth', block:'start' });
  }
  var notes = lecture.notes && lecture.notes.sections || [];
  $('notes').innerHTML = notes.length ? notes.map(function (note, index) {
    var steps = note.steps && note.steps.length ? '<ol>' + note.steps.map(function (s) { return '<li>' + escapeHtml(s) + '</li>'; }).join('') + '</ol>' : '';
    var sources = (note.sourceSegmentIds || []).map(function (id) { var seg = segmentById[id]; return '<button class="source" data-id="' + escapeAttr(id) + '">Open source at ' + (seg ? time(seg.startSec) : '') + '</button>'; }).join('');
    return '<article class="note"><div class="note-no">' + String(index + 1).padStart(2,'0') + '</div><div><h2>' + escapeHtml(note.heading) + '</h2><p>' + escapeHtml(note.body) + '</p>' + steps + sources + '</div></article>';
  }).join('') : '<p class="empty">No published notes in this pack.</p>';
  var allPhotos = lecture.photos || [];
  function photoSrc(photo) { return photo.imageUrl && !photo.imageUrl.match(/^https?:|^\//) ? photo.imageUrl : ''; }
  function photoWhere(photo) {
    if (photo.placement === 'unplaced' || photo.timestampSec == null) return 'Not placed on the timeline';
    return 'At ' + time(photo.timestampSec) + (photo.placement === 'matched' ? ', placed from when it was taken' : '');
  }
  var photosBySegment = {};
  allPhotos.forEach(function (photo) {
    if (photo.placement !== 'unplaced' && photo.matchedSegmentId && photoSrc(photo)) (photosBySegment[photo.matchedSegmentId] = photosBySegment[photo.matchedSegmentId] || []).push(photo);
  });
  var allGraphs = (lecture.graphs || []).filter(function (graph) { return graph && graph.id; });
  function graphSrc(graph) { return graph.soundUrl && !graph.soundUrl.match(/^https?:|^\//) ? graph.soundUrl : ''; }
  function graphWhere(graph) {
    if (graph.timestampSec == null) return 'Not tied to a moment in the lecture';
    return 'At ' + time(graph.timestampSec) + (graph.placement === 'photo' ? ', next to its board photo' : '');
  }
  var graphsBySegment = {};
  allGraphs.forEach(function (graph) {
    if (graph.timestampSec != null && graph.matchedSegmentId && graphSrc(graph)) (graphsBySegment[graph.matchedSegmentId] = graphsBySegment[graph.matchedSegmentId] || []).push(graph);
  });
  var segments = lecture.transcript && lecture.transcript.segments || [];
  $('transcript').innerHTML = segments.length ? segments.map(function (segment) {
    var marker = markerBySegment[segment.id];
    var tag = marker ? '<span class="marker-tag">Unclear audio</span> ' : '';
    var note = marker && marker.note ? '<span class="marker-note">Editor note: ' + escapeHtml(marker.note) + '</span>' : '';
    var graphsHere = (graphsBySegment[segment.id] || []).map(function (graph) { return '<div class="graph-inline"><button type="button" class="graph-play" data-graph="' + escapeAttr(graph.id) + '" data-title="' + escapeAttr(graph.title) + '">Play graph: ' + escapeHtml(graph.title) + '</button><a href="#graph-' + escapeAttr(graph.id) + '">Read the description</a></div>'; }).join('');
    var inline = (photosBySegment[segment.id] || []).map(function (photo) { return '<figure class="photo timeline-photo"><img src="' + escapeAttr(photoSrc(photo)) + '" alt="' + escapeAttr(photo.caption || 'Lecture board photo') + '"/><figcaption>Board photo. ' + escapeHtml(photoWhere(photo)) + '</figcaption></figure>'; }).join('');
    return '<button class="segment' + (marker ? ' has-marker' : '') + '" data-id="' + escapeAttr(segment.id) + '"><small>' + time(segment.startSec) + ' to ' + time(segment.endSec) + '</small>' + tag + escapeHtml(segment.text) + note + '</button>' + inline + graphsHere;
  }).join('') : '<p class="empty">No transcript was included.</p>';
  $('graphs-section').hidden = !allGraphs.length;
  $('graphs').innerHTML = allGraphs.map(function (graph) {
    var src = graphSrc(graph);
    var xl = graph.xLabel || 'x', yl = graph.yLabel || 'y';
    var rows = (graph.points || []).map(function (point) { return '<tr><td>' + escapeHtml(point.x) + '</td><td>' + escapeHtml(point.y) + '</td></tr>'; }).join('');
    var controls = src ? '<div class="graph-controls"><button type="button" class="graph-play" data-graph="' + escapeAttr(graph.id) + '" data-title="' + escapeAttr(graph.title) + '">Play graph: ' + escapeHtml(graph.title) + '</button>' + (speechOk() ? '<button type="button" class="graph-speak" data-speak="' + escapeAttr(graph.id) + '">Read the description aloud</button>' : '') + '</div><audio id="ga-' + escapeAttr(graph.id) + '" controls preload="none" src="' + escapeAttr(src) + '" aria-label="Sound of the graph: ' + escapeAttr(graph.title) + '" aria-describedby="gs-' + escapeAttr(graph.id) + '"></audio>' : '<p class="empty">The sound file for this graph was not included.</p>';
    return '<article class="graph" id="graph-' + escapeAttr(graph.id) + '" aria-labelledby="gh-' + escapeAttr(graph.id) + '"><h3 id="gh-' + escapeAttr(graph.id) + '">' + escapeHtml(graph.title) + '</h3><p class="graph-where">' + escapeHtml(graphWhere(graph)) + (graph.relatedNoteHeading ? '. Related note: ' + escapeHtml(graph.relatedNoteHeading) : '') + '.</p><p class="graph-summary" id="gs-' + escapeAttr(graph.id) + '">' + escapeHtml(graph.summary) + '</p>' + (graph.note ? '<p class="graph-note">Note: ' + escapeHtml(graph.note) + '</p>' : '') + controls + '<details class="graph-values"><summary>Show the values (' + (graph.points || []).length + ' points)</summary><table><caption>Values for ' + escapeHtml(graph.title) + '</caption><thead><tr><th scope="col">' + escapeHtml(xl) + '</th><th scope="col">' + escapeHtml(yl) + '</th></tr></thead><tbody>' + rows + '</tbody></table></details></article>';
  }).join('');
  var photos = allPhotos;
  $('photos').innerHTML = photos.length ? photos.map(function (photo) {
    var src = photoSrc(photo);
    var related = photo.relatedNoteHeading ? ' Related note: ' + escapeHtml(photo.relatedNoteHeading) + '.' : '';
    return src ? '<figure class="photo"><img src="' + escapeAttr(src) + '" alt="' + escapeAttr(photo.caption || 'Lecture board photo') + '"/><figcaption>' + escapeHtml(photo.caption || photo.fileName || 'Board photo') + '. ' + escapeHtml(photoWhere(photo)) + '.' + related + '</figcaption></figure>' : '';
  }).join('') || '<p class="empty">No board photo files were included.</p>' : '<p class="empty">No board photo files were included.</p>';
  var questions = lecture.questions || [];
  $('questions').innerHTML = questions.length ? questions.map(function (question, index) {
    var choices = (question.choices || []).map(function (choice, choiceIndex) { return '<div class="choice">' + String.fromCharCode(65 + choiceIndex) + '. ' + escapeHtml(choice.text) + '</div>'; }).join('');
    var answer = (question.choices || []).find(function (choice) { return choice.id === question.answerId; });
    var source = (question.sourceSegmentIds || []).map(function (id) { return '<button class="source" data-id="' + escapeAttr(id) + '">Open source at ' + (segmentById[id] ? time(segmentById[id].startSec) : '') + '</button>'; }).join('');
    return '<article class="question"><h3>' + String(index + 1) + '. ' + escapeHtml(question.prompt) + '</h3>' + choices + '<p class="answer">Answer: ' + escapeHtml(answer ? answer.text : question.answerId) + '<br/><span>' + escapeHtml(question.explanation) + '</span></p>' + source + '</article>';
  }).join('') : '<p class="empty">No practice questions were included.</p>';
  // Graph sound plays from a file inside the pack. Only one thing plays at a time, and every change is announced.
  var graphById = {};
  allGraphs.forEach(function (graph) { graphById[graph.id] = graph; });
  var speaking = null;
  function speechOk() { return typeof window.speechSynthesis !== 'undefined' && typeof window.SpeechSynthesisUtterance === 'function'; }
  function say(text) { $('graph-status').textContent = ''; setTimeout(function () { $('graph-status').textContent = text; }, 30); }
  function syncPlayLabels(id, playing) {
    var graph = graphById[id];
    document.querySelectorAll('.graph-play[data-graph="' + id + '"]').forEach(function (button) {
      button.textContent = (playing ? 'Stop graph: ' : 'Play graph: ') + (graph ? graph.title : '');
    });
  }
  function stopSpeech() {
    if (speechOk()) window.speechSynthesis.cancel();
    if (speaking) { document.querySelectorAll('.graph-speak[data-speak="' + speaking + '"]').forEach(function (button) { button.textContent = 'Read the description aloud'; }); speaking = null; }
  }
  function toggleGraph(id) {
    var audio = $('ga-' + id), graph = graphById[id];
    if (!audio || !graph) return;
    if (!audio.paused) { audio.pause(); audio.currentTime = 0; syncPlayLabels(id, false); say('Graph stopped.'); return; }
    stopSpeech();
    audio.currentTime = 0;
    var started = audio.play();
    if (started && started.catch) started.catch(function () { say('The graph sound could not be played here. Read the description instead.'); });
    syncPlayLabels(id, true);
    say('Playing graph: ' + graph.title + '. It lasts about ' + Math.round(graph.soundDurationSec || 0) + ' seconds.');
  }
  function toggleSpeech(id) {
    var graph = graphById[id];
    if (!graph || !speechOk()) return;
    if (speaking === id) { stopSpeech(); say('Stopped reading.'); return; }
    stopSpeech();
    document.querySelectorAll('audio').forEach(function (audio) { if (!audio.paused) audio.pause(); });
    var utterance = new window.SpeechSynthesisUtterance(graph.title + '. ' + graph.summary);
    utterance.onend = utterance.onerror = function () { if (speaking === id) stopSpeech(); };
    speaking = id;
    document.querySelectorAll('.graph-speak[data-speak="' + id + '"]').forEach(function (button) { button.textContent = 'Stop reading'; });
    window.speechSynthesis.speak(utterance);
  }
  document.addEventListener('play', function (event) {
    var playing = event.target;
    if (!playing || playing.tagName !== 'AUDIO') return;
    stopSpeech();
    document.querySelectorAll('audio').forEach(function (audio) { if (audio !== playing && !audio.paused) { audio.pause(); } });
    var id = (playing.id || '').indexOf('ga-') === 0 ? playing.id.slice(3) : null;
    allGraphs.forEach(function (graph) { syncPlayLabels(graph.id, graph.id === id); });
  }, true);
  document.addEventListener('pause', function (event) { var id = event.target && (event.target.id || '').indexOf('ga-') === 0 ? event.target.id.slice(3) : null; if (id) syncPlayLabels(id, false); }, true);
  document.addEventListener('ended', function (event) { var id = event.target && (event.target.id || '').indexOf('ga-') === 0 ? event.target.id.slice(3) : null; if (id) { syncPlayLabels(id, false); say('Graph finished.'); } }, true);
  document.addEventListener('click', function (event) {
    var play = event.target.closest('[data-graph]');
    if (play && play.classList.contains('graph-play')) { toggleGraph(play.getAttribute('data-graph')); return; }
    var speak = event.target.closest('[data-speak]');
    if (speak) toggleSpeech(speak.getAttribute('data-speak'));
  });
  document.addEventListener('click', function (event) { var button = event.target.closest('[data-id]'); if (button) jump(button.getAttribute('data-id')); });
  // A saved pack cannot know about newer notes unless it can reach the service. It asks once when it
  // opens, sends no credentials, and says plainly when it could not check.
  function checkForNewerVersion() {
    var box = $('version-notice');
    function show(state, text) { box.setAttribute('data-state', state); box.textContent = text; }
    var base = 'This pack is revision ' + packRevision + (pack.publishedAt ? ', published ' + day(pack.publishedAt) : '') + '.';
    if (!pack.versionCheckUrl || typeof fetch !== 'function') {
      show('unknown', base + ' This pack cannot check for a newer version. Open Lectio online to see the latest notes.');
      return;
    }
    if (navigator.onLine === false) {
      show('unknown', 'You are offline, so this pack cannot check for a newer version. ' + base);
      return;
    }
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = setTimeout(function () { if (controller) controller.abort(); }, 6000);
    fetch(pack.versionCheckUrl, { cache: 'no-store', credentials: 'omit', signal: controller ? controller.signal : undefined })
      .then(function (response) { if (!response.ok) throw new Error('bad status'); return response.json(); })
      .then(function (latest) {
        clearTimeout(timer);
        var newest = Number(latest.revision) || 0;
        if (newest > packRevision) show('newer', 'A newer version of these notes is available: revision ' + newest + (latest.publishedAt ? ', published ' + day(latest.publishedAt) : '') + '. You are reading revision ' + packRevision + '. Open Lectio online and download a new study pack to get it.');
        else show('current', 'You have the latest version, revision ' + packRevision + '. Checked just now.');
      })
      .catch(function () {
        clearTimeout(timer);
        show('unknown', 'Lectio could not be reached, so this pack could not check for a newer version. ' + base);
      });
  }
  function day(value) {
    var date = new Date(value);
    if (isNaN(date.getTime())) return '';
    try { return date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }); } catch (error) { return date.toISOString().slice(0, 10); }
  }
  function time(sec) { sec = Math.max(0, Math.floor(Number(sec) || 0)); return String(Math.floor(sec/60)).padStart(2,'0') + ':' + String(sec%60).padStart(2,'0'); }
  function escapeHtml(value) { return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) { return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]); }); }
  function escapeAttr(value) { return escapeHtml(value); }
})();
