# Lectio contract v0.1

This file is the technical contract for Lectio: product rules, data shapes, HTTP routes, and acceptance behavior. Shared field names, status values, and routes should not change without agreement. Propose a change in this file, wait for a yes, then add a changelog line.

## Product

Lectio helps a class turn one lecture into a shared set of notes they can check against the recording and study later, even without internet. Students can upload recordings of the same lecture. Lectio ranks them, transcribes a chosen recording once, and produces notes, practice questions, and a downloadable study pack.

## Frontend and backend

Frontend (`/frontend`): React + Vite, mobile-first screens, join and invite, consent, in-browser record plus upload fallback, processing and compare UI, notes with audio source highlight, quiz, blob media playback, empty/loading/error states, and the offline viewer assets (`offline-reader/index.html`, `offline-reader/assets/reader.js`, `offline-reader/assets/reader.css`). The frontend may be developed against `lecture.fixture.json` first. Use `VITE_API_BASE_URL` (local example: `http://localhost:8000`).

Backend and AI (`/backend`): Python FastAPI plus a background worker, storage, quality ranking, basic noise cleanup, once-only transcription, note and question generation, job polling, `GET /v1/media/{assetId}`, and export zip packaging. After the offline viewer assets are present, the backend injects the escaped manifest, adds relative media, and includes `manifest.json` for tools. Secrets stay on the server. Groq is the provisional AI provider, not a promise that it is free or always available. Storage provider and deploy host are not configured yet. The API is intended to be run locally until a host is chosen. The backend requires ffmpeg (or equivalent) to decode every accepted audio type, including WebM and Ogg.

## Current limits (configurable)

Full-length lectures are supported. There is no per-recording duration cap by default (`LECTIO_MAX_DURATION_SEC` is `0`, which means unlimited; set a number of seconds to enforce one). The size cap is the real ceiling.

- No fixed number of recordings per lecture. Anyone in the class can add one. Lectio compares them all and, once a pick is published, keeps the clearest few (`LECTIO_KEEP_RECORDINGS`, default 3) and removes the rest from storage after a grace window (`LECTIO_RECORDING_GRACE_MIN`, default 1440 minutes). The published recording, one waiting for review and one a job is using are never removed.
- Storage guards per lecture: at most `LECTIO_LECTURE_STORAGE_BYTES` stored (default 600 MB, including unfinished uploads), at most `LECTIO_LECTURE_UPLOAD_RATE` new uploads per `LECTIO_LECTURE_UPLOAD_WINDOW_SEC` (default 12 per hour), at most `LECTIO_LECTURE_OPEN_UPLOADS` unfinished chunked uploads (default 4) and `LECTIO_MEMBER_OPEN_UPLOADS` per person (default 2).
- At most 150 MB per audio file (`LECTIO_MAX_UPLOAD_BYTES`). Browser Opus at 32 kbps is about 14 MB per hour, so a 150 MB file holds many hours. A 128 kbps MP3 holds about 2.6 hours.
- At most 20 MB per photo (`LECTIO_MAX_PHOTO_BYTES`). A typed photo time can be any number of seconds from 0.
- Files over about 20 MB should be sent with the chunked, resumable upload below. A single multipart request still works, but hosts and proxies in front of the API may reject very large single requests.
- Accepted audio: `audio/mp4` (.m4a, .mp4), `audio/mpeg` (.mp3), `audio/wav` (.wav), `audio/webm` (.webm), `audio/ogg` (.ogg, .oga). Reject other types clearly.
- Photos: `image/jpeg`, `image/png`, `image/webp`.
- One selected recording is transcribed per process run.

## Core rules

1. Same lecture is a manual grouping. A lecture (also called a lesson) belongs to one course, and a course belongs to one class. People add extra recordings to that lecture. The backend must not guess duplicates or merge lectures.
2. Rank first, transcribe once. The worker scores each recording with simple audio heuristics, chooses one (or uses a requested `recordingId`), then transcribes only that file, so we do not pay to transcribe every copy.
3. Heuristics are a guide, not a guarantee. The UI must say ranking can be wrong, and that the student should listen and override if needed.
4. Process is idempotent. Process and Reprocess publish notes, so they need the `editor` or `owner` role. A second Process call returns the existing job and does not start another transcription. To change the published recording or redo work, call Reprocess with an optional `recordingId`. There is no separate selection endpoint. A successful first process sets `revision` to 1. Later successful reprocess runs increment `revision` by 1 and replace transcript, notes, questions, cleanup, and published selection together, in one step.
5. While a job is running, uploads, photo adds, and new reprocess calls return `409` with `error.code` `lecture_processing`. Published artifacts do not change until a job succeeds. A failed reprocess keeps the previous successful revision as published.
6. Cleanup is basic noise reduction, not lecturer-voice isolation. The original file is always kept. The UI can switch between original and cleaned audio.
7. Notes and answers must point at real transcript segment ids. If a point cannot be supported, omit it or list it under `notes.unsupportedClaims`. Never invent a citation.
8. Quiz feedback is precomputed at generation time. The offline pack must not call any AI.

## The Lecture object

Shared shape. The canonical full example is `lecture.fixture.json`. Use these names exactly.

Top-level fields: `id`, `classId`, `courseId`, `courseCode`, `courseTitle`, `subjectId`, `subjectCode`, `subjectTitle` (the three `subject` names are the older names of the course fields, kept for older clients), `viewer`, `publishedAt`, `publishedBy`, `markers`, `reviewPending`, `review`, `title`, `lectureDate`, `status`, `revision`, `createdAt`, `updatedAt`, `error`, `job`, `recordings`, `selection`, `cleanup`, `transcript`, `notes`, `photos`, `graphs`, `questions`, `export`.

`status`: `draft` | `processing` | `ready` | `failed`.

`viewer`: `{ "role": "owner" | "editor" | "member", "displayName": "string or null" }`. It is the caller's own role, so the screen can show or hide publish controls. The server still enforces the role.

`revision` is `0` until the first successful process, then `1`, then `2`, and so on.

`error`: `null`, or `{ "code": "string", "message": "string", "retryable": true }`.

`job` is the latest job, or `null` if none has started. Compare UI may read `job.stage` and quality from `GET /v1/lectures/{id}`. Polling start and stop use `GET /v1/lectures/{id}/job` and `job.status` only, not `lecture.status` (that field can lag, and a failed reprocess can leave `lecture.status` as `ready`).

Recording:

```json
{
  "id": "rec_A1",
  "uploadedBy": "Goodness",
  "fileName": "bernoulli_front_row.m4a",
  "mimeType": "audio/mp4",
  "durationSec": 172,
  "sizeBytes": 2810000,
  "quality": {
    "score": 0.82,
    "speechRatio": 0.78,
    "noiseLevelDb": -42,
    "clippingRatio": 0.001,
    "coverageSec": 172,
    "flags": []
  },
  "selected": true,
  "selectionReason": "auto",
  "audioAssetId": "ast_rec_A1",
  "audioUrl": "/v1/media/ast_rec_A1"
}
```

`selectionReason`: `auto` | `manual` | `null` (not in the published selection). `quality` may be `null` until ranking has run, then it may appear on `GET /v1/lectures/{id}` while the job is still running. Scores are heuristic only. `quality.flags` may include `noisy`, `possibly_incomplete`, `clipping`, `low_speech`, `suspect`. If any flag is present, ask the student to listen before trusting the auto pick.

`audioUrl` and other media paths are `GET /v1/media/{assetId}` routes. They are not public files. See Media access below.

`selection` is `null` until a process has chosen a target. After that:

```json
{
  "recordingId": "rec_A1",
  "pendingRecordingId": null,
  "mode": "auto",
  "explanation": "Highest heuristic score: less background noise and longest coverage. Heuristic only, please listen and override if wrong."
}
```

`mode`: `auto` | `manual`. `recordingId` is the published choice (last successful revision). `pendingRecordingId` is the in-flight target during a job, or `null`. Never present published notes as if they came from `pendingRecordingId`. Label notes with the published `revision` and `recordingId`. During the first process (revision 0), quality and `pendingRecordingId` may appear before notes exist.

`cleanup`:

```json
{
  "applied": true,
  "method": "basic_noise_reduction",
  "cleanedAudioAssetId": "ast_rec_A1_clean",
  "originalAudioAssetId": "ast_rec_A1",
  "cleanedAudioUrl": "/v1/media/ast_rec_A1_clean",
  "originalAudioUrl": "/v1/media/ast_rec_A1"
}
```

If cleanup was skipped or failed, `applied` is `false` and the cleaned asset fields are `null`. Original asset fields still point at the kept original.

Transcript segment: `{ "id": "seg_001", "startSec": 0.0, "endSec": 14.2, "text": "..." }`, plus the optional `confidence` (0 to 1) and `noSpeechProb` (0 to 1) when the transcription service reports them. Clients must not require either. `transcript` is `null` until a successful revision exists, then `{ "language": "en", "segments": [ ... ] }`.

`notes`: `{ "sections": [ ... ], "unsupportedClaims": [] }`. Section: `{ "id", "heading", "kind", "body", "steps": ["..."], "sourceSegmentIds": ["seg_001"] }`. `kind`: `definition` | `worked_steps` | `key_point`. `steps` is required for `worked_steps`, omitted otherwise. Every section must include at least one `sourceSegmentIds` entry that exists in the transcript.

Photo: `{ "id", "fileName", "mimeType", "timestampSec", "placement", "placedBy", "unplacedReason", "matchedSegmentId", "relatedNoteId", "relatedNoteHeading", "capturedAt", "uploadedBy", "caption", "imageAssetId", "imageUrl" }`. `imageUrl` is `/v1/media/{imageAssetId}`.

Placement. `placement` is `manual`, `matched` or `unplaced`, and is worked out each time the lesson is read:

- `manual`: a person typed the moment (`timestampSec`). This always wins. `placedBy` is `person`.
- `matched`: the photo has a capture time and the recording has a start time (`recording.startedAt`), and the photo was taken between 60 seconds before the start and 60 seconds after the end. `timestampSec` is the offset into the recording, clamped to its length. `placedBy` is `exif` (the time stored in the JPEG, which is preferred) or `device` (the file's own time sent by the browser). The reference recording is the published one, else the selected one, else the first with a start time. When the selection changes, photos are matched again.
- `unplaced`: `timestampSec` is `null` and `unplacedReason` says why: `no_time` (nothing known about when it was taken), `no_recording_start` (no recording with a start time) or `outside_recording` (taken outside the lecture). Lectio does not guess. Someone sets the moment by hand.

`matchedSegmentId` is the transcript segment at that moment, and `relatedNoteId` and `relatedNoteHeading` name the note whose sources are nearest (within two minutes), when a transcript and notes exist. When `GEMINI_API_KEY` is set, Lectio reads the words on the board with Google Gemini after the photo is added. The photo then has `boardStatus` (`pending`, `read`, `unreadable`, `failed`, or `null` when reading is off) and `boardText` (plain text, at most 4000 characters, shown as text only). `POST /v1/photos/{photoId}/read` (the person who added the photo, an editor or the owner) reads again and returns `{photo}`; it answers `503` `provider_not_configured` when reading is off. `GET /v1/ai/status` returns `{transcription, notes, boardReading}` as booleans. Reading a graph out of a photo is still planned.

`capturedAt` is the capture time in UTC, or `null`. `uploadedBy` is the display name of whoever added it. Photos are returned placed first, in time order, then unplaced.

Graph (GraphSense): `{ "id", "title", "xLabel", "yLabel", "points": [{ "x", "y" }], "note", "summary", "photoId", "photoCaption", "timestampSec", "placement", "matchedSegmentId", "relatedNoteId", "relatedNoteHeading", "soundAssetId", "soundUrl", "soundDurationSec", "createdBy", "createdAt" }`. `soundUrl` is `/v1/media/{soundAssetId}`, an audio/wav file.

A graph is made from numbers a person types or pastes. Between 2 and 200 points, every number finite and no larger than 1e9 in size, each x used once (the points are sorted by x). A lecture holds at most 30 graphs. Lectio joins the points with straight lines. It does not read a graph out of a photo yet; that is planned, as are other chart types such as bars and scatter plots.

`summary` is a plain description built only from the numbers, with no AI: the axes and their ranges, where the line starts and ends, how it rises or falls, the highest and lowest values, where it crosses zero, and a sentence explaining the sound. It is rewritten whenever the title, an axis name or the points change. `soundUrl` is a stereo WAV of about nine seconds made on the server from the points. A higher pitch means a higher value (220 Hz to 880 Hz), the sound moves from the left ear to the right ear as the line goes from left to right, a low tick marks the start, two ticks mark the end, a high tick marks each place the line crosses zero and a lower tock marks where it passes x = 0. The sound is made again whenever the points change.

`placement` is `manual` (a person typed a moment; `timestampSec` is that moment), `photo` (the graph has no moment of its own and follows its board photo, so `timestampSec` is the photo's moment and moves with it) or `unplaced` (`timestampSec` is `null`). `matchedSegmentId`, `relatedNoteId` and `relatedNoteHeading` work as they do for photos. Graphs are returned in lecture order, with unplaced ones last. Removing a photo keeps its graphs, which then keep their own moment or become unplaced.

Question: `{ "id", "prompt", "choices": [{ "id", "text" }], "answerId", "explanation", "sourceSegmentIds" }`. Feedback uses these fields only.

`export`: `{ "available": true, "sizeBytes": 3400000, "downloadPath": "/v1/lectures/lec_7Qm2Xa/export" }` or `{ "available": false, "sizeBytes": null, "downloadPath": null }`. Download with the invite-token header, then save the blob. Do not put the token in the download URL.

Job:

```json
{
  "id": "job_22K",
  "lectureId": "lec_7Qm2Xa",
  "status": "running",
  "stage": "transcribing",
  "revision": 1,
  "targetRecordingId": "rec_A1",
  "error": null
}
```

`job.status`: `queued` | `running` | `succeeded` | `failed`. `job.stage`: `queued` | `ranking` | `selecting` | `cleaning` | `transcribing` | `generating` | `review` | `done`. `review` means the job finished and its result is held for an editor (see Review). `job.review` is `true` for a job that holds its result. `job.revision` is the revision that will be published if this job succeeds (1 on the first success). `job.targetRecordingId` is the recording being processed, once chosen.

If a successful revision already exists and a later reprocess fails, keep `lecture.status` as `ready`, keep the previous artifacts, and set `job.status` to `failed` with `job.error`. If no successful revision exists yet, a failed process sets `lecture.status` to `failed`.

## Endpoints (proposed v0.1)

Base URL is not deployed. Local example: `http://localhost:8000`. Until these routes are available, mock them or use the fixture.

Access: after create or join, send the personal member token in `X-Member-Token` on every request, including media and export. A member token identifies one person in one class and carries that person's role. The class invitation (`X-Invite-Token`) is for joining, and is also accepted on its own for reading and recording as an unnamed member (see `LECTIO_LEGACY_INVITE_ROLE` below). Do not put either token in a query string or path. Share links use a URL fragment, for example `/join#token=...`. The frontend reads the fragment and uses it to join. Tokens are unguessable random values. There is no password login. Classes are not listed publicly. There are no public raw upload paths.

CORS: allow only an explicit origin list (Vite dev origin, later the real site). That list is not configured yet.

Do not log names, tokens, or file names to the browser console. Recordings are private to class members.

### Roles

Class > Course > Lesson. A class is a group of students with a name, for example "300L Systems Engineering, Class of 2029", with an optional level, department and session. A course is one thing the class studies in a semester (code, title, optional units and lecturer), usually around ten, each with its own weekly times. A lesson is one lecture inside a course. Courses were called subjects before schema version 8, and the older routes and field names still answer.

| Role | What the person can do |
| --- | --- |
| `member` | Join, read and study every lesson, create a lesson, record, upload recordings and photos, download the study pack. |
| `editor` | Everything a member can do, plus publish and reprocess notes, add, change and remove courses (the lowest role for this is set by `LECTIO_COURSE_ROLE`, default `editor`), change the class details, delete a lesson, see the member list and the invitation, and replace or cancel the invitation. |
| `owner` | Everything an editor can do, plus change roles between `member` and `editor`, and delete the class. |

The person who creates a class is its owner. Everyone who joins starts as a member. A caller who lacks the role gets `403` with `error.code` `forbidden` and `error.details` of `{ "requiredRole": "editor", "yourRole": "member" }`.

`uploadedBy` on a recording is taken from the member token when one is sent. The form field is only used for requests that carry the invitation alone.

Joining twice with the same name is refused with `409` `name_taken`, because a name that already has a personal token belongs to someone. A class that existed before roles were added keeps every lesson, moves them into one subject built from the class's own course code and title, and makes the first member the owner. Existing members have no personal token yet, so the first person to join again with an existing name claims it (`claimedExistingName` is `true` in that response).

`LECTIO_LEGACY_INVITE_ROLE` (default `member`) sets the role of a request that carries only the invitation. Set it to `editor` or `owner` only while older clients are being replaced.

### Classes

`POST /v1/classes`

Request: `{ "name": "300L Systems Engineering, Class of 2029", "level": "300L", "department": "Systems Engineering", "session": "2025/2026", "createdByDisplayName": "Goodness", "courses": [ ...optional, same shape as a course below ] }`. Only `name` and `createdByDisplayName` are required. `level`, `department` and `session` are optional text. `courses` is optional (at most 40); courses can also be added later.

Response `201`: `{ "class": { "id": "cls_4Hk9Pz", "name": "300L Systems Engineering, Class of 2029", "level": "300L", "department": "Systems Engineering", "session": "2025/2026", "title": "300L Systems Engineering, Class of 2029", "courseCode": null, "inviteToken": "tok_...", "createdAt": "2026-11-10T10:00:00Z" }, "member": { "displayName": "Goodness", "role": "owner", "memberToken": "mem_..." }, "courses": [ ...Course ], "subject": null }`

A new class has no courses until some are added. `title` repeats `name`, and `courseCode` is the code of the first course or `null`; both are kept for older clients. `subject` is the first course or `null`. Save `memberToken`. It is shown once.

An older client may still send `{ "courseCode": "MEE 301", "title": "Fluid Mechanics", "createdByDisplayName": "Goodness" }`. The class is then named after `title` and that one course is created.

`PATCH /v1/classes/{classId}` (editor or owner)

Request: any of `name`, `level`, `department`, `session` (`null` or empty clears the optional ones). Response `200`: `{ "class": { ... } }`.

`POST /v1/classes/join`

Request: `{ "inviteToken": "tok_...", "displayName": "David" }`

Response `200`: `{ "class": { "id", "name", "level", "department", "session", "title", "courseCode" }, "member": { "displayName": "David", "role": "member", "memberToken": "mem_...", "claimedExistingName": false } }`

`GET /v1/classes/{classId}`

Response `200`: `{ "class": { "id", "name", "level", "department", "session", "title", "courseCode", "inviteToken", "createdAt" }, "me": { "role", "displayName" }, "courses": [Course], "subjects": [Course], "lectures": [{ "id", "title", "lectureDate", "status", "revision", "updatedAt", "courseId", "subjectId" }] }`. `subjects` repeats `courses` for older clients.

`inviteToken` is `null` for a member. Editors and the owner receive it, together with `inviteActive` (`true` or `false`), `inviteChangedAt` and `inviteChangedBy` (the display name of the person who last replaced or cancelled it, or `null`). For a member those three are `null`. While invitations are cancelled, `inviteToken` is `null` and `inviteActive` is `false`.

`POST /v1/classes/{classId}/invite/rotate` (editor or owner)

Replaces the invitation. The old link stops working at once, for joining and for any request that carries only the old invitation (`401` `unauthorized`, "This invitation is not valid any more. Ask an editor or the owner of the class for a new link."). Members keep their own member tokens, names and roles, so nobody who is already in is removed. If invitations were cancelled, this turns them back on with a new link. Response `200`: `{ "class": { ..., "inviteToken": "tok_new", "inviteActive": true, "inviteChangedBy": "Amaka" } }`. `403` for a member or for a request that carries only the invitation.

`DELETE /v1/classes/{classId}/invite` (editor or owner)

Cancels the invitation. Nobody can join until an editor or the owner makes a new link with `rotate`. The old link is gone for good, and a new link is always a different one. Response `200`: `{ "class": { ..., "inviteToken": null, "inviteActive": false } }`. Repeating it is harmless.

Someone who has joined can always sign back in on the same device with their own token. A person who lost their token and joins again with the same name still gets `409` `name_taken`, because a name belongs to the person who claimed it.

`GET /v1/classes/{classId}/members` (editor or owner)

Response `200`: `{ "members": [{ "displayName", "role", "joinedAt", "claimed" }] }`. Tokens are never listed.

`PUT /v1/classes/{classId}/members` (owner)

Request: `{ "displayName": "David", "role": "editor" }`. `role` is `member` or `editor`. The owner's role cannot be changed. Response `200`: `{ "member": { ... } }`.

### Courses

Course: `{ "id": "sub_...", "classId", "code": "GET 305", "title": "Engineering Statistics and Data Analytics", "units": 3, "lecturer": "Dr. Okafor", "schedule": [{ "id", "day": "mon", "start": "08:00", "end": "09:00", "venue": "Room 4" }], "createdBy", "createdAt", "lessonCount": 0 }`. `units` (0 to 30) and `lecturer` are `null` when not given. `schedule` lists the weekly times in week order. `day` is `mon`, `tue`, `wed`, `thu`, `fri`, `sat` or `sun` (a full name such as `Tuesday` is accepted and shortened), `start` and `end` are 24 hour `HH:MM` and `end` must be after `start`, `venue` is optional. A course has at most 14 weekly times and a class at most 40 courses. The course code is unique inside a class, ignoring case.

`GET /v1/classes/{classId}/courses` (any member). Response `200`: `{ "courses": [Course] }`.

`POST /v1/classes/{classId}/courses` (editor or owner by default)

Request: `{ "code": "GET 305", "title": "Engineering Statistics and Data Analytics", "units": 3, "lecturer": "Dr. Okafor", "schedule": [ ... ] }`. Only `code` and `title` are required. Response `201`: `{ "course": Course }`. `409` `course_exists` when the code is already used in the class. `POST /v1/classes/{classId}/subjects` is the older name; it answers with both `subject` and `course`.

`PATCH /v1/courses/{courseId}` (same role)

Request: any of `code`, `title`, `units`, `lecturer`, `schedule`. Only the fields sent change. `schedule` replaces the whole timetable of the course. Response `200`: `{ "course": Course }`.

`PUT /v1/courses/{courseId}/schedule` (same role)

Request: `{ "schedule": [ ... ] }`. Replaces the weekly times. Response `200`: `{ "course": Course }`.

`DELETE /v1/courses/{courseId}` (same role)

Response `204`. A course that still has lessons is refused with `409` `course_has_lessons`; remove its lessons first.

`DELETE /v1/classes/{classId}` (owner) removes the class, its courses and their weekly times, lessons and media. Response `204`.

No endpoint lists all classes.

### Lectures

`POST /v1/classes/{classId}/lectures`

Request: `{ "title": "Week 3: Bernoulli's Equation", "lectureDate": "2026-11-09", "courseId": "sub_..." }`. `courseId` (or the older `subjectId`) says which course the lesson belongs to. It defaults to the class's first course, and a class with no course yet answers `400` `course_required`. Any member can create a lesson.

Response `201`: `{ "lecture": { ...Lecture, status "draft", revision 0, job null, empty arrays, selection null } }`

`GET /v1/lectures/{lectureId}`

Response `200`: `{ "lecture": { ...full Lecture } }`. Use this to render compare, quality, published notes, and the current `job.stage`. After ranking, quality may be present while `job.status` is still `running`.

`POST /v1/lectures/{lectureId}/recordings` (multipart)

Fields: `file` (required), `uploadedBy` (required display name), `startedAt` (optional ISO 8601 moment the recording began, used to place board photos; the web recorder sends it).

Response `201`: `{ "recording": { ...Recording, quality null, selected false, selectionReason null } }`

Reject oversize, over-duration (only when a duration cap is configured), wrong type, with `400` and `error.code` of `file_too_large`, `duration_too_long` or `unsupported_type`. A lecture that holds as much as the storage guard allows answers `400` `lecture_storage_full`, and too many uploads at once answer `429` `rate_limited` with `Retry-After`. If `lecture.status` is `processing`, return `409` `lecture_processing`. Duration is read from the file header, or measured by decoding when the header has none (Chrome WebM recordings).

#### Chunked, resumable upload (recommended for long recordings)

1. `POST /v1/lectures/{lectureId}/uploads` with JSON `{ "uploadedBy": "Name", "fileName": "lecture.m4a", "sizeBytes": 52428800 }`. Response `201`: `{ "upload": { "id", "lectureId", "fileName", "sizeBytes", "receivedBytes": 0, "chunkBytes": 8388608 } }`. Rejects with `file_too_large` when `sizeBytes` is over the cap, `lecture_storage_full`, `rate_limited`, `lecture_processing`, or `409` `too_many_uploads`.
2. `PUT /v1/uploads/{uploadId}?offset=N` with the raw bytes as the body (`Content-Type: application/octet-stream`). `offset` must equal `receivedBytes`. A chunk is at most `chunkBytes`. Response `200`: `{ "upload": { ... } }`. A wrong offset returns `409` `upload_offset_mismatch` with `error.details.receivedBytes`. A failed or oversize chunk is rolled back, so `receivedBytes` stays exact.
3. `GET /v1/uploads/{uploadId}` returns the same `upload` object. Use it to resume after a dropped connection: read `receivedBytes`, then continue from that offset.
4. `POST /v1/uploads/{uploadId}/complete` takes an optional JSON body `{ "startedAt": "2026-11-29T09:00:00Z" }`, then checks that every byte arrived (`409` `upload_incomplete` otherwise), then validates the file exactly like the single-request route and returns `201` `{ "recording": { ... } }`. If validation fails, the session is deleted and the client starts a new upload.
5. `DELETE /v1/uploads/{uploadId}` cancels. Unfinished sessions expire after 24 hours (`LECTIO_UPLOAD_SESSION_TTL_SEC`). Sessions are scoped to the class token that made them.

Unfinished sessions live on the server's disk, which is temporary on free hosting, so a restart can lose them. The client then gets `404` and starts again.

`POST /v1/lectures/{lectureId}/photos` (multipart)

Fields: `file`, `timestampSec` (optional number, 0 or more, no upper limit; when sent the photo is `manual`), `caption` (optional), `capturedAt` (optional ISO 8601 time the file was made, from the device), `tzOffsetMinutes` (optional, the device's offset from UTC in minutes, used to read an EXIF time that has no offset of its own). With no `timestampSec`, the photo is placed from its capture time, or left `unplaced`. JPEGs are read for their EXIF capture time. Photos from messaging apps usually have no EXIF and a download time, and so come back `unplaced` or `outside_recording`.

Response `201`: `{ "photo": { ...Photo } }`. Same `409` if processing.

`PATCH /v1/photos/{photoId}` (the person who added the photo, an editor or the owner)

Request: `{ "timestampSec": 125.5, "caption": "Carnot cycle" }`. Either field alone is fine. `timestampSec: null` sends the photo back to automatic placement. Response `200`: `{ "photo": { ...Photo } }`. `403` `forbidden` for anyone else, `404` for another class's photo. Allowed while a lesson is processing, because photo times do not feed the notes.

`DELETE /v1/photos/{photoId}` (same people) removes the photo and its file. Response `204`.

`POST /v1/lectures/{lectureId}/graphs` (any member, also while a lesson is processing, because graphs do not feed the notes)

Request: `{ "title": "Velocity against time", "xLabel": "time (s)", "yLabel": "velocity (m/s)", "points": [{ "x": 0, "y": 0 }, { "x": 1, "y": 2 }], "note": "From the board", "timestampSec": 125.5, "photoId": "pho_..." }`. Only `title` and `points` are required (`points` may also be `[[x, y], ...]`). Response `201`: `{ "graph": { ...Graph } }`. Errors: `400` `invalid_graph` with a message that says what is wrong with the points, `400` `invalid_photo` when `photoId` is not part of the lecture, `400` `graph_limit` at 30 graphs, `400` `invalid_request` for a bad title or moment, `404` for another class's lecture.

`PATCH /v1/graphs/{graphId}` (the person who added it, an editor or the owner)

Any of `title`, `xLabel`, `yLabel`, `points`, `note`, `timestampSec` (`null` removes the typed moment), `photoId` (`null` detaches). The description is rewritten and the sound made again when they change. A changed graph gets a new `soundAssetId`, and the old sound is deleted. Response `200`: `{ "graph": { ...Graph } }`. `403` `forbidden` for anyone else, `404` for another class's graph.

`DELETE /v1/graphs/{graphId}` (same people) removes the graph and its sound. Response `204`. Deleting a lesson removes its graphs and sounds too.

`POST /v1/lectures/{lectureId}/process`

Optional JSON body: `{ "recordingId": "rec_A1", "review": true }` or `{}`. `review` (boolean, default `false`) holds the finished result for an editor instead of publishing it; the web app always sends `true`. If `recordingId` is omitted, the worker auto-picks after ranking. If present, that choice is manual. Idempotent. Response `202`: `{ "job": { ... } }`. If a job is already running, or the lecture already has a successful revision and is `ready`, return the existing job and do not transcribe again.

Worker order: rank every recording (quality becomes visible on GET lecture), choose the highest score unless a `recordingId` was requested, set `selection.pendingRecordingId` and `job.targetRecordingId`, flag weak candidates, basic cleanup on the chosen file, transcribe that file only, generate notes and questions with source segment ids, then publish selection plus artifacts together and set `revision` to 1 on first success.

`POST /v1/lectures/{lectureId}/reprocess`

Optional JSON body: `{ "recordingId": "rec_B2", "review": true }`. `review` works as for Process. If `recordingId` is present, that is the new manual target. If omitted, retry `job.targetRecordingId` from the last job, or the published `selection.recordingId` if there was no last target. Response `202`: `{ "job": { ... } }`. Sets `lecture.status` to `processing` and `selection.pendingRecordingId` to the target. Does not change published `selection.recordingId`, notes, transcript, questions, or cleanup until the job succeeds. If a job is already running, return `409` `lecture_processing`. On success, publish the new selection and artifacts in one step and increment `revision`. On failure after a successful revision already exists, leave those artifacts and that revision unchanged.

#### Review

With `review: true` the job stops after generating notes. It stores a draft on the lesson and ends with `job.status` `succeeded` and `job.stage` `review`. The published pack (`revision`, transcript, notes, questions, selection, cleanup, markers) does not change. A lesson with no published revision stays `draft`. One with a published revision stays `ready` and keeps showing it. A newer draft replaces an older one when its job succeeds. A job that fails never touches the published pack or an earlier draft.

`lecture.reviewPending` is `true` for everyone while a draft exists, so a member can be told that an editor is reviewing. `lecture.review` is `null` for members. For editors and the owner it is `null` or `{ "available": true, "createdAt", "baseRevision", "revision", "recordingId", "markerCount", "sectionCount", "questionCount" }`.

`markers` on the lecture are the unclear-audio markers that were published with the notes. Everyone can read them. Marker: `{ "id": "mk_001", "segmentId": "seg_002", "startSec", "endSec", "reason": "low_confidence" | "no_speech" | "inaudible_text" | "manual", "source": "auto" | "editor", "note": "" }`. Automatic markers come from the transcription (confidence under 0.55, a high no-speech probability, or text that says it was inaudible). A segment with no confidence data is never marked. A marker only flags a passage. It never changes the transcript.

`GET /v1/lectures/{lectureId}/review` (editor or owner)

Response `200`: `{ "review": { ...summary, "publishedRevision", "selection", "cleanup", "transcript", "notes", "questions", "markers", "reasons" } }`. `404` `no_review` when nothing is waiting.

`PUT /v1/lectures/{lectureId}/review/markers` (editor or owner)

Request: `{ "markers": [{ "id": "mk_001", "segmentId": "seg_002", "note": "Check the board photo." }] }`. The list replaces the draft's markers. An item that matches an existing marker keeps its reason and source. Any other item is a manual marker. One marker per segment, at most 200, note at most 280 characters. Bad input returns `400` and changes nothing. Response `200`: `{ "review": { ... } }`.

`POST /v1/lectures/{lectureId}/review/publish` (editor or owner)

Request: `{ "anyway": false }`. If the draft still has markers and `anyway` is not `true`, the reply is `409` `unclear_audio_markers` with `details.markerCount`, and nothing changes. Otherwise the draft is published in one step: `revision` goes up by one, transcript, notes, questions, cleanup, selection and markers replace the old ones together, and `publishedAt` and `publishedBy` are set. `409` `stale_review` if a newer revision was published after the draft was made. `409` `lecture_processing` while a job runs. Response `200`: `{ "lecture": { ... } }`.

`DELETE /v1/lectures/{lectureId}/review` (editor or owner) discards the draft and leaves the published pack alone. Response `204`.

There is no `POST .../selection`. Changing the published recording is always a reprocess with `recordingId`.

#### Flags and versions

Any member can flag a published note, and editors and the owner close the flag. A flag belongs to one note section (`notes.sections[].id`) in one revision.

`POST /v1/lectures/{lectureId}/flags` (any member)

Request: `{ "noteId": "note_2", "reason": "wrong", "comment": "optional, up to 500 characters" }`. `reason` is `wrong` | `unclear` | `missing_source` | `other`. Response `201`: `{ "flag": { "id", "lectureId", "noteId", "noteHeading", "revision", "createdBy", "reason", "comment", "status": "open", "outcome": null, "resolvedBy", "resolvedAt", "resolutionNote", "createdAt" } }`. Errors: `409` `not_published` before the first published revision, `404` `note_not_found`, `409` `already_flagged` (one open flag per member per note), `429` `too_many_flags` (20 open flags per member per lesson).

`GET /v1/lectures/{lectureId}/flags?status=open|resolved|all`

Editors and the owner receive every flag. A member receives only their own. Response `200`: `{ "flags": [ ... ] }`.

`POST /v1/lectures/{lectureId}/flags/{flagId}/resolve` (editor or owner)

Request: `{ "outcome": "kept", "note": "optional, up to 280 characters" }`. `outcome` is `kept` (the note is correct) or `will_reprocess` (an editor will process the lesson again). Response `200`: `{ "flag": { ... } }`. `409` `already_resolved` when the flag is closed. When a new revision is published, every open flag on the lesson is closed automatically with outcome `replaced`.

`lecture.flags` is `{ "open": <number or null>, "byNote": { "<noteId>": <count> } or null, "mine": [ { "id", "noteId", "status", "reason", "outcome" } ] }`. `open` and `byNote` are filled for editors and the owner only. `mine` lists the flags the viewer made.

`GET /v1/lectures/{lectureId}/version` (no token)

Response `200`: `{ "lectureId", "revision", "publishedAt" }` and nothing else, with `Access-Control-Allow-Origin: *` and `Cache-Control: no-store`. The lesson id is unguessable and the reply carries no lesson content. It exists so a pack opened from a file on disk can ask whether a newer version exists without any credentials. `404` for an unknown lesson.

`GET /v1/lectures/{lectureId}/job`

Response `200`: `{ "job": { ... } }`. Poll about every 2 seconds while `job.status` is `queued` or `running`. Stop when `job.status` is `succeeded` or `failed`. Then refresh `GET /v1/lectures/{id}` once.

`GET /v1/lectures/{lectureId}/export`

Requires the invite-token header. Response `200` with `Content-Type: application/zip` and a useful `Content-Disposition` filename, or `409` if no successful revision exists. The frontend fetches this as a blob and downloads it. Do not use a token query param.

`GET /v1/media/{assetId}`

Requires the invite-token header. The token must belong to the class that owns the asset. Response `200` is the raw file with a correct `Content-Type`. `401` if the token is missing or bad. `404` if the asset is unknown or not in that class. No public path, and no token in the query string.

HTML `<audio>` and `<img>` cannot send that header. The frontend must `fetch` with `X-Invite-Token`, `URL.createObjectURL(blob)` for the player or image, and `URL.revokeObjectURL` when leaving the lecture or replacing the blob. Fixture mode may create blobs from short local placeholders, or disable playback with a visible note. Never point `<audio src>` or `<img src>` at `/v1/media/...` directly.

`DELETE /v1/lectures/{lectureId}` and `DELETE /v1/classes/{classId}`

Response `204`. Demo deletion of that lecture, or of the class and its lectures, from our app storage as far as this prototype controls them.

Retention is provisional: data stays until a member deletes it or we take the demo down. We have not verified how long Groq or a future storage host retain copies. Do not claim deletion everywhere.

Errors: `401` bad or missing token; `404` unknown id; `409` wrong state (`lecture_processing`, or export before a successful revision); `400` validation; `500` unexpected. Body: `{ "error": { "code", "message", "retryable" } }`. A missing AI key fails the job with "AI provider is not configured." Never invent notes as a fallback.

## Offline export zip (proposed)

The zip must work after the student extracts it and opens `index.html` in a desktop browser, with no network. A `file://` page cannot reliably `fetch` a sibling `manifest.json` (browsers block it). The reader must not fetch the manifest, must not use ES modules or `import`, and must not load a CDN.

Required zip layout:

```
index.html
assets/reader.js
assets/reader.css
audio/original   (extension matches the source)
audio/cleaned    (omit if cleanup was not applied)
photos/pho_1.jpg
graphs/gph_1.wav   (one sound per graph; omit when the lecture has none)
manifest.json    (companion for tools only; the reader must not fetch this)
```

`index.html` must embed the same manifest JSON in a script element, safely escaped, for example by writing `<` as `\u003c` so lecture text cannot close the tag:

```html
<script type="application/json" id="lectio-manifest">{ ...escaped Lecture JSON... }</script>
<script src="assets/reader.js"></script>
```

`reader.js` is a classic bundled script (`<script src>`, no `type="module"`). It reads `document.getElementById("lectio-manifest").textContent` and `JSON.parse`s it. Media URLs in the embedded manifest are relative zip paths such as `audio/original.m4a`, `photos/pho_1.jpg` and `graphs/gph_1.wav` (a graph's `soundUrl` in the pack). The page may use those relative paths on `<audio>` and `<img>` because they are same-folder files, not the API.

The frontend delivers `offline-reader/index.html`, `offline-reader/assets/reader.js`, and `offline-reader/assets/reader.css`, including a placeholder script tag and a comment that the backend will replace the tag body with the escaped manifest. The backend packages the zip after those files are present: inject manifest, copy media, add `manifest.json` as a tools copy.

Version notice. `lecture.pack` in the embedded manifest is `{ "revision", "publishedAt", "builtAt", "versionCheckUrl" }`. `versionCheckUrl` points at the public `GET /v1/lectures/{id}/version`; the base is `LECTIO_PUBLIC_URL` when set, otherwise the address the request came in on. When the reader opens with a connection it asks that URL (no credentials, 6 second limit) and shows one of: a newer revision exists, you have the latest, you are offline, or Lectio could not be reached. Without a connection the pack opens normally and says it could not check. The pack never contains tokens, and `viewer`, `review` and `flags` are removed from it. Published unclear-audio markers are kept, so the reader marks those passages. Flagging a note needs a connection and is not part of the pack.

Graphs in the pack. Each graph's description, values and sound are in the pack, and the reader shows them without a network. A "Graphs" section lists every graph with its title, moment, description, an audio player for the sound, a "Play graph" button, and the values in a table behind "Show the values". A graph placed at a moment also shows a "Play graph" button and a link to its description in the transcript at that moment. Only one thing plays at a time, and the reader announces when a graph starts, stops or finishes. Where the browser has speech synthesis, "Read the description aloud" reads the title and description with the voice on that device. Whether those voices work without a connection depends on the device, so the written description and the sound file are the offline route that is always there.

Current target for offline use: extract the zip and open `index.html` in a laptop browser, including airplane mode. Opening an extracted zip on a phone varies by device and browser. Do not claim that path works until it is tested. A PWA install is optional later and is not promised.

## Installable app (PWA)

The website can be installed from a browser and opens like an app, with no address to type. It is the same website. A phone store app is planned and does not exist yet.

Files. `web/manifest.webmanifest` (name, start address `/`, standalone display, icons including a maskable one), `web/icons/` (192 and 512 pixel icons, a maskable icon and an Apple touch icon, drawn from `favicon.svg` by `web/scripts/make-icons.mjs`), `web/sw.js` (the service worker) and `web/src/pwa.js` (registration, install, update and offline notices). It needs https, or localhost for testing, which any production host already provides.

What the service worker keeps. Only the app's own files, listed in the `PRECACHE` block of `sw.js`: the page, scripts, styles, fonts, icons and manifest. They are stored together as one version, in a cache named `lectio-shell-<version>`. Hero pictures and videos are not kept and load from the network.

What it never keeps. Nothing from the class service. Lectures, recordings, photos, graphs, members, invitations, study packs and every other `/v1/` request go straight to the network each time, so another member's change, a removed role or a closed invitation is never hidden by an old copy. The same goes for any request that carries `X-Member-Token`, `X-Invite-Token` or `Authorization`, any request that is not a plain GET, any request to another address, range requests and requests with a query string. Tokens are never written to a cache, to local storage by the worker or to the start address. Leaving a class therefore has nothing private to clear from the worker.

Updates. Each version is named by a hash of the files it keeps. After changing any kept file, run `node web/scripts/stamp-sw.mjs`, which writes the new version into `sw.js`. A test fails when the version is out of date, when a file the page needs is missing from the list, or when a listed file is missing. Browsers notice the changed `sw.js`, fetch the new version in the background into its own cache, and leave it waiting. The old version keeps serving all of its own files until then, so a page never mixes old and new files and a half-downloaded update never breaks the app (a failed install keeps nothing). The app shows "A new version of Lectio is ready" with "Update now" and "Later", announces it to screen readers, and takes the new version only when the person chooses it. If a recording or an upload is in progress, Update now says to finish first and does nothing. After the switch the page reloads and the old cache is deleted. If another window of the app takes the update, this window offers "Reload". The app checks for updates when it opens, when it becomes visible, when it comes back online and every 20 minutes, and "Check for a new version" on the Connection details page checks on request. The hosting should send `Cache-Control: no-cache` for `/sw.js`, `/index.html` and `/manifest.webmanifest`; the worker is registered with `updateViaCache: 'none'`, and a new version fetches every kept code file with `cache: 'reload'`, so an old browser copy is never stored as the new version.

Offline. Without a connection the app opens from the kept files, shows "You are offline" at the top of the page, and says that lessons need a connection and that downloaded study packs still open. Lessons, notes, recordings and photos are not available offline in the app. Keeping them on the device for reading offline would mean storing the class's private material on it, and is planned only with a clear way to remove it. Downloaded study packs remain the offline route.

Install. The "Install the app" button opens a dialog. Where the browser offers installing it shows an "Install Lectio" button. On iPhone and iPad it explains Share, then Add to Home Screen. Elsewhere it points to the browser menu. When already installed it says so, and shows the app version. Browsers can remove stored files they have not seen used for a while, in which case the app loads from the network again and stores them afresh.

Not built yet (planned): lessons readable offline inside the app, uploads that finish in the background when the connection returns, push notifications and a phone store app.

## Frontend screens (mobile-first)

1. Landing. Use the two-sentence product intro above. Buttons: Create class, Join class. Join accepts a pasted token, a pasted invitation link, or a `#token=` fragment link. A link may also carry `&lesson=<lectureId>`, which opens that lesson after joining (an id that is not in the class is ignored). Someone who is already in the class that the link belongs to is not asked to join again.
2. Class workspace. Class name with its level, department and session, courses with their weekly times, lecturer, units and lessons and status, a weekly timetable of all courses, Create lesson, Add course and Edit course (editor), People and roles (editor, owner), Share with classmates (editor, owner; see 2b). Members see a plain note that only editors publish. Empty state: "No lessons yet. Create one and upload a recording."
2b. Share with classmates (editor and owner only, because members never see the invitation). The dialog also has "Replace this link" and "Cancel the link", each with a plain confirmation that the old link and QR code stop working and that people who are already in the class stay in. While the link is cancelled, the dialog says so and offers "Create a new link". It shows who last changed the link and when. A dialog shows the invitation link, a "Share on WhatsApp" link (`https://wa.me/?text=` with a short message and the link, opened in a new tab), "Share another way" where the browser offers the system share sheet, "Copy link", and a QR code of the same link with "Download the QR code (PNG)". Opened from a lesson, the dialog asks what the link should open (the class home or that lesson) and the lesson link adds `&lesson=<lectureId>`. The link is `<site address>#token=<invitation>`. The invitation stays after the `#`, which a browser does not send to the website. The QR code is drawn in the browser (black on white, quiet border, error correction M), so the invitation is not sent to any outside service. A plain warning says anyone with the link joins as a member.
3. Lecture capture, upload, and compare. Before any record or upload, a required checkbox: "I have permission from the lecturer and anyone clearly recorded to use this audio and these photos for this class demo." Leave Record and Upload disabled until it is checked. This is a UI consent step, not legal clearance. We do not claim it is. Offer Record and Upload. Record must be started by a user click. It needs a secure context (HTTPS or localhost) and microphone permission. Use `MediaRecorder` with a MIME type the browser actually reports as supported, preferring `audio/mp4` when `MediaRecorder.isTypeSupported` says so, otherwise `audio/webm` or `audio/ogg`. If Record is not available (no API, no permission, insecure page, or no supported MIME), hide or disable it and say to use Upload instead. Check size and duration before send. Upload up to 3 recordings and optional board photos. Each photo can be placed by a typed moment (seconds, mm:ss or h:mm:ss) or, when that is left empty, from the time it was taken. Several photos can be chosen at once. Start Process. Poll `GET .../job` and stop only when `job.status` is `succeeded` or `failed`. Refresh `GET .../lectures/{id}` to show `job.stage`, quality cards, flags, and the short reason. Highlight the published pick, and show a pending pick separately if `pendingRecordingId` is set. A student may choose another recording and confirm Reprocess (`{ "recordingId" }`). If flags include `possibly_incomplete` or `suspect`, warn them to listen first. Disable upload, record, and reprocess while `job.status` is `queued` or `running`.
4. Notes and quiz. Play published selected audio (toggle original and cleaned when both exist) using blob object URLs from `GET /v1/media/{assetId}`. Revoke those URLs when leaving the screen. Each note section has a source control. Tapping it seeks the audio and highlights the segment text. Photos appear near their timestamp and are tappable to jump there (also via blob URLs). Quiz: choose an answer, then show precomputed correct or incorrect feedback and the explanation. A source control jumps to the segment. Do not fetch new AI text here. If a reprocess is running or has failed, keep showing the published revision and say so clearly.
4b. Review (editors and owner). After Process, the editor opens the review before anything is published. It shows the transcript with unclear passages marked and the reason, the draft notes with their sources, and the practice questions. The editor can play a passage, keep or remove a marker, add a marker with a note, then Publish. If markers remain, the button reads "Publish anyway with N unclear passages" and says what that means. Discard leaves the published notes as they were. Members see the last published notes, with unclear passages marked, and a plain line while an editor is reviewing.
4e. Graphs. "Add a graph" is on the lecture timeline and on the recording screen. The form takes a title, optional axis names, the points one per line as `x, y` (commas, spaces, tabs or semicolons all work, so two columns pasted from a spreadsheet are fine), an optional moment (mm:ss), an optional board photo and an optional note. Mistakes are named by line ("Line 2: write two numbers, for example 2, 4.5."). A graph appears at its moment in the timeline as a card: title, where it sits and who added it, the written description, "Play graph sound" (it becomes "Stop graph sound" while playing, and a status line says what is happening), "Read the description aloud" where the browser offers it, and "Show the values" with a table of the numbers. A graph with no moment and no placed photo is listed under "Graphs not tied to a moment". The person who added a graph and every editor can change or remove it. Screen readers get the description as ordinary text, so the sound is an addition and not the only route. Formal testing with TalkBack and VoiceOver is planned; so far the pages have been checked with an automated accessibility scanner and by keyboard.
4d. Board photos on the timeline. A placed photo appears in the lecture timeline at its moment, with the caption, how it was placed ("placed from when it was taken" or "placed by you") and its related note. The timeline then shows a section "Photos not placed yet" with the reason and a control to set the moment as mm:ss. The person who added a photo and every editor can set the moment, return it to automatic placement, edit the caption or remove it. The recorder sends `startedAt` so that photos taken during the lecture can be matched.
4c. Flags and updates. Every note has "Flag this note" (reason and optional details). The member sees the state of their own flags, including "replaced by a newer version". Editors and the owner see a panel of open flags at the top of the notes, with a count beside each flagged note, and close each with "the note is correct" or "I will process this lesson again", with an optional reply. While a lesson is open the app checks `GET /v1/lectures/{id}/version` about once a minute and when the tab regains focus or the device comes back online. When a newer revision exists it shows a banner with "Load the new version" and announces it to screen readers. It never replaces what is on screen without the reader choosing to.
4f. Install and update. The landing page has "Install the app", which opens the install dialog described under Installable app. A bar at the top says when the device is offline. A bar at the bottom offers a waiting update with "Update now" and "Later". Connection details has a "This app" row with the version and "Check for a new version".
5. Offline download. Enable the button when `export.available` is true. Fetch the zip with the invite-token header and save the blob. Tell the student to extract the zip and open `index.html` in a laptop browser. Do not promise phone opening until that is tested.

Honest states:

- Loading: show the real `job.stage`, not fake notes.
- Error: show `error.message`, and Retry when `retryable` is true. Retry calls process or reprocess as specified. Do not invent a result.
- Missing API or missing provider: say the backend or AI provider is not configured. Fixture mode is allowed only when labelled "Demo fixture".

## Fixture mocks

`lecture.fixture.json` is a complete `ready` lecture at `revision` 1, with a succeeded job, two recordings (one cleaner m4a, one noisier shorter webm), media endpoint paths, selection with `pendingRecordingId` null, cleanup assets, five segments, three note sections, one photo, two questions, and export metadata. Mark fixture-driven screens "Demo fixture". `/v1/media/...` paths in the fixture are illustrative. Do not treat them as public static files. Do not present fixture text as a live model result.

Also mock locally (not API): `draft` with one unranked recording; `processing` at `stage: "transcribing"` with quality filled and `pendingRecordingId` set, published notes still from the previous revision if `revision` is already 1; `failed` first run with `{ "code": "provider_not_configured", "message": "AI provider is not configured.", "retryable": false }`.

## Acceptance tests

1. Two browsers join the same class with one invite token, open the same lecture, and both see the shared master notes after one process run.
2. Upload or record a cleaner file and a noisier or shorter one, press Process once, confirm only one transcription ran, and confirm the auto pick and notes. Notes must rest on real segments, not invented citations. Audio and photos play only after a token-authenticated media fetch (except clearly labelled fixture blobs).
3. Reprocess with the other `recordingId`, confirm `revision` goes from 1 to 2 only after success, and confirm notes follow the new transcript. During the job, old notes stay visible and are still labelled as the previous recording. A failed reprocess leaves revision 1 in place.
4. Download the zip, extract it, open `index.html` in a laptop browser (including airplane mode), and use notes, audio, photos, and quiz feedback with no network and no `fetch` of `manifest.json`.
5. Trigger an error (oversize file, fourth recording, or missing provider). The UI shows the real error and does not invent notes.

## Changelog

- 2026-11-30: Practice questions: the notes request asks for 2 to 8 multiple-choice questions scaled to the length of the lecture (4 choices each, answer and explanation, citations), asks once more for the missing ones when too few are usable, and moves the right answer round a, b, c, d. No API shape change. The web app shows `boardStatus` and `boardText` under each board photo and offers `POST /v1/photos/{photoId}/read`.
- 2026-11-30: AI helpers on free tiers. Board photo reading with Gemini (`boardStatus`, `boardText`, `POST /v1/photos/{photoId}/read`), `GET /v1/ai/status`, and a clear `provider_rate_limited` error when a free allowance is used up. Schema version 11.
- 2026-11-30: Optional sign-in (Google through Supabase Auth), built behind `LECTIO_AUTH_GOOGLE`. Joining by link or QR code never asks for a sign-in. New routes: `GET /v1/auth/config`, `POST /v1/account/restore`, `POST /v1/account/link`, `POST /v1/account/devices/list`, `DELETE /v1/account/devices/{deviceId}`, `GET /v1/me`, `GET /v1/me/progress` and `PUT` and `DELETE /v1/me/progress/{kind}/{key}` (kinds `quiz`, `study`, `note`). Signing in on a new phone restores memberships, roles and progress; a device member is merged into the account's member of the same class, without duplicates. Owners and editors are tied to an account: with `LECTIO_ROLE_SIGNIN=grace` (default) an existing one keeps the role for `LECTIO_ROLE_GRACE_DAYS` (30) days, then acts as a member until they sign in; `on` requires it at once; `off` changes nothing. At most `LECTIO_MAX_DEVICES` (3) devices per account (`409` `device_limit`). Joins and account calls are rate limited (`429` `rate_limited`). The lecturer, admin and Premium roles and phone one-time codes are planned. Schema version 9.
- 2026-11-30: No fixed recording cap. The 3 recording limit and `recording_limit` are gone. Lectio keeps the clearest recordings after a pick is published and removes the rest after a grace window; storage, rate and open-upload guards protect the host. Each recording has `contribution` (`used`, `compared` or `waiting`), and the lecture has `retiredRecordings` (compared, then removed: only a record is kept, so the contributor can be told it helped). Schema version 10.
- 2026-11-30: Installable app. Web app manifest and icons, a service worker that keeps only the app's own files (never anything from `/v1/` and never a request carrying a token), an update flow that waits for the person and never interrupts a recording or upload, an offline notice, and an install dialog. The "Mobile app: planned" buttons now say "Install the app". No API change.
- 2026-11-30: GraphSense in packs. Graphs from typed numbers with a written description and a stereo sound where pitch follows the values. `graphs` on the lecture, `POST /v1/lectures/{id}/graphs`, `PATCH` and `DELETE /v1/graphs/{id}`, errors `invalid_graph`, `invalid_photo`, `graph_limit`. The pack carries `graphs/<id>.wav` and the reader plays and describes each graph offline. Reading a graph from a photo and more chart types are planned. Schema version 7.
- 2026-11-30: Invitations can be replaced or cancelled. `POST /v1/classes/{classId}/invite/rotate` and `DELETE /v1/classes/{classId}/invite` for editors and the owner. The class object gains `inviteActive`, `inviteChangedAt` and `inviteChangedBy`. The old link stops at once, members stay in. Schema version 6.
- 2026-11-29: Sharing. Share dialog with WhatsApp link, copy link, system share sheet and a locally drawn QR code. Links may carry `&lesson=<lectureId>` to open a lesson after joining. Join accepts a pasted link as well as a token. No API change.
- 2026-11-29: Board photo matching. Photos can be placed from their EXIF or device capture time against `recording.startedAt`, with `placement`, `placedBy`, `unplacedReason`, `matchedSegmentId`, `relatedNoteId`, `relatedNoteHeading`, `capturedAt`, `uploadedBy` on the photo. `timestampSec` on upload is now optional, `capturedAt` and `tzOffsetMinutes` added, `startedAt` on recordings and on chunked-upload completion. `PATCH` and `DELETE /v1/photos/{photoId}`. The offline reader shows photos inline at their moment and lists unplaced ones. Schema version 5.
- 2026-11-28: Note flags and newer-version notice. `POST/GET /v1/lectures/{id}/flags`, `POST .../flags/{flagId}/resolve`, `lecture.flags`, public `GET /v1/lectures/{id}/version`, `lecture.pack` in the offline manifest, version check in the offline reader, unclear-audio markers shown in the reader. Errors `not_published`, `note_not_found`, `already_flagged`, `too_many_flags`, `already_resolved`. Schema version 4.
- 2026-11-28: Editor review before publish. `review` option on Process and Reprocess, held draft, `GET/PUT/POST/DELETE` review routes, unclear-audio markers (automatic and editor-made), publish or publish anyway, `publishedAt`, `publishedBy`, `markers` and `review` on the lecture, optional `confidence` and `noSpeechProb` on transcript segments, job stage `review`. A failed review never changes the published pack. Without `review`, Process and Reprocess publish at once as before.
- 2026-11-28: Class > Subject > Lesson, and roles. Added `owner`, `editor` and `member`, personal member tokens (`X-Member-Token`), `subjects`, `GET/PUT .../members`, `POST .../subjects`, `viewer` on the lecture, and `403 forbidden` and `409 name_taken`. Only editors and the owner publish (Process, Reprocess). Existing classes migrate in place with no lost lectures. The invitation alone now means an unnamed member (configurable with `LECTIO_LEGACY_INVITE_ROLE`).
- 2026-11-28: Full-length lectures. The 3-minute cap is removed (duration cap is now optional and off by default). Audio size cap raised from 20 MB to 150 MB. Photo size cap stays 20 MB. Chunked, resumable upload routes added. Long recordings are transcribed in pieces and summarised in windows. Cleaned audio for recordings over 15 minutes is AAC (`audio/mp4`) instead of WAV. Routes and fields from v0.1 are unchanged.
- 2026-11-10: Documentation wording updated so the contract describes the product and API, not a competition or personal assignment. API names, routes, and behavior are unchanged.
- 2026-11-10, later the same day: v0.1 updated. Media endpoint and blob object URLs. Embedded offline manifest (no file:// fetch). Reprocess with optional `recordingId` replaces a separate selection route. Pending vs published selection. Polling stops on `job.status`. In-browser MediaRecorder plus upload fallback, with WebM and Ogg accepted. Offline viewer assets are delivered by the frontend and packaged by the backend.
- 2026-11-10: v0.1 proposed. Contract, README, and `lecture.fixture.json`.
- 2026-11-30: Class > Course > Lesson. A class now has a `name` (with optional `level`, `department`, `session`) instead of a course code. Courses (the old subjects) gain `units`, `lecturer` and a weekly `schedule`. Added `PATCH /v1/classes/{id}`, `GET/POST /v1/classes/{id}/courses`, `PATCH/DELETE /v1/courses/{id}`, `PUT /v1/courses/{id}/schedule`, `courseId`, `courseTitle`, `courses`, and the errors `course_exists`, `course_has_lessons`, `course_required`. The older `subjects`, `subjectId` and `courseCode`/`title` request shape still work. Existing classes keep every lesson; a class without a course gets one built from its old course code and title. Schema version 8.
- 2026-11-30: Hosted storage. The API can keep data in PostgreSQL (`DATABASE_URL`) and media in a private Supabase Storage bucket (`SUPABASE_URL`, `SUPABASE_SERVICE_KEY`). No route or field changed. A storage outage answers `503` `storage_unavailable` with `retryable: true`.
