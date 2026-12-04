# Lectio backend changelog

## 2026-12-04 (Africa/Lagos) - Sign in on the start screen (web)

- The Try on web start panel (Join a class and Create a class) now includes an optional Sign in with Google button when the class service has sign-in on. It uses the existing restore flow, so a returning student can see and open all their classes on a new phone without an invitation.
- After sign-in, Lectio stays on the class list instead of opening a class automatically. If the account has no classes yet, a short empty state offers Join a class and Create a class.
- The start-panel copy now says joining does not need an account, and that sign-in is only to get your classes back. Tour steps 1 and 5 mention this optional path.
- Tests in `web/tests/account.test.mjs` and `web/tests/tour.test.mjs`.


## 2026-12-04 (Africa/Lagos) - first-run tour (web)

- A short, skippable five-step tour now shows the first time someone enters the app on a device: join or create a class, record a lecture, add board photos and read the words on them, read the notes and practice questions, and optionally sign in with Google to save progress.
- The choice to skip or finish is remembered on that device. Settings has a Show the tour again button.
- The tour is a dialog with a focus trap, Escape to close, and labels for screen readers. Type stays at 18px for body text, with a 14px floor, 44px tap targets, and a phone-width layout at 100% zoom.
- Tests in `web/tests/tour.test.mjs`.


## 2026-11-30 (Africa/Lagos) - more practice questions

- The notes request now asks for a solid set of practice questions scaled to the lecture: 2 for under 100 spoken words up to 8 for about 1000 words and more. Mix of recall and application questions, 4 choices each, an explanation and citations.
- If fewer than the target minus 2 usable questions come back, one extra request asks for only the missing ones, without repeating existing ones. A failed top-up never fails the lesson.
- The right answer is moved round a, b, c, d so it is not always the same letter.
- Requests for `openai/gpt-oss` models use low reasoning effort and a token cap, to stay inside the free tier.
- Tests in `tests/test_ai_providers.py`.

## 2026-11-30 (Africa/Lagos) - AI helpers on free tiers

- `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) turns on reading board photos with Google Gemini (`GEMINI_MODEL`, default `gemini-3.5-flash-lite`). New photos are read in the background; `POST /v1/photos/{photoId}/read` reads again. Photos show `boardStatus` (`pending`, `read`, `unreadable`, `failed` or null) and `boardText`. Schema version 11.
- `GROQ_API_KEY` handling is unchanged. Retries now give up at once, with a plain message and code `provider_rate_limited`, when the provider asks for more than 90 seconds, instead of waiting out a used-up daily allowance.
- `GET /v1/ai/status` reports which helpers are on, as yes or no.
- Missing keys: photos still upload, and lessons stop with `provider_not_configured` without losing anything.
- New tests in `tests/test_ai_providers.py` (mocked Groq and Gemini).

## 2026-11-30 (Africa/Lagos) - recordings without a cap

- Anyone in a class can add a recording to a lesson. The limit of 3 recordings (`LECTIO_MAX_RECORDINGS`, `recording_limit`) is removed.
- After a pick is published, Lectio keeps the clearest `LECTIO_KEEP_RECORDINGS` (default 3) and removes the rest from storage once `LECTIO_RECORDING_GRACE_MIN` (default 1440) minutes have passed, so a student can still choose another recording. The published recording, a recording waiting for editor review and one a running job uses are never removed. The sweep runs when a lesson is opened and when the service starts. A removed recording leaves only its record.
- Storage guards per lesson: `LECTIO_LECTURE_STORAGE_BYTES` (600 MB), `LECTIO_LECTURE_UPLOAD_RATE` per `LECTIO_LECTURE_UPLOAD_WINDOW_SEC` (12 per hour), `LECTIO_LECTURE_OPEN_UPLOADS` (4) and `LECTIO_MEMBER_OPEN_UPLOADS` (2) unfinished chunked uploads. New error codes `lecture_storage_full` and `rate_limited` (with `Retry-After`).
- Recordings show `contribution`, and lessons show `retiredRecordings`. Schema version 10. New tests in `tests/test_retention.py`.

## 2026-11-30 (Africa/Lagos) - optional sign-in (M11)

- Google sign-in through Supabase Auth, switched on with `LECTIO_AUTH_GOOGLE=1` (needs `SUPABASE_URL` and `SUPABASE_SERVICE_KEY`). Without it nothing changes. The web page sends the short-lived Supabase access token once; the service asks Supabase who it belongs to and forgets it. Everything after uses member tokens Lectio issues.
- Accounts, devices, per-device member tokens and saved progress (schema version 9). Signing in on a new phone restores memberships, roles and progress. A device's own member is merged into the account's member of the same class, so there are no duplicates.
- Owners and editors are tied to an account (`LECTIO_ROLE_SIGNIN`: `grace` by default, `on`, or `off`; `LECTIO_ROLE_GRACE_DAYS` default 30). Existing owners and editors are not locked out: in grace mode they keep the role for the grace period, and after it they act as members, losing no content, until they sign in.
- Abuse limits: at most `LECTIO_MAX_DEVICES` (3) devices per account, joins limited per address (`LECTIO_JOIN_RATE_IP`) and per class (`LECTIO_JOIN_RATE_CLASS`), account calls limited per address (`LECTIO_ACCOUNT_RATE_IP`), counted over `LECTIO_RATE_WINDOW_SEC`. `LECTIO_PROXY_HOPS` says how many trusted proxies sit in front of the service. The counters live in the memory of one process.
- Roles are never granted by a link. The class invitation alone is a member.
- Planned: phone one-time codes, the lecturer, admin and Premium roles.
- New tests in `tests/test_accounts.py`.

## 2026-11-30 (Africa/Lagos) - Class > Courses

- A class is a student group with a name (`name`, with optional `level`, `department`, `session`). Create Class no longer asks for a course code. A class starts with no courses.
- Courses (the old subjects) gain `units`, `lecturer` and a weekly `schedule` of day, start, end and venue. New routes: `GET` and `POST /v1/classes/{id}/courses`, `PATCH` and `DELETE /v1/courses/{id}`, `PUT /v1/courses/{id}/schedule`, and `PATCH /v1/classes/{id}`. Who may change courses is set by `LECTIO_COURSE_ROLE` (default `editor`).
- Lessons belong to a course (`courseId`, `courseTitle`). A class with no course answers `400` `course_required`. A course with lessons cannot be removed (`409` `course_has_lessons`). Course codes are unique in a class (`409` `course_exists`).
- Older clients keep working: `POST /v1/classes` still accepts `courseCode` and `title`, and `subjects`, `subjectId` and `/subjects` still answer.
- Schema version 8: three columns on `classes`, two on `subjects`, and a `course_slots` table. Every class without a course gets one built from its old course code and title, and its lessons move into it.
- New tests in `tests/test_courses.py`, including the migration on both database engines.

## 2026-11-30 (Africa/Lagos) - hosted storage

- Data can live in PostgreSQL: set `DATABASE_URL`. SQLite stays the default. Both engines run the same numbered migrations (schema version 8) and the same queries. Write sections are serialised with an advisory lock, and a dropped connection is reopened.
- Media can live in a private Supabase Storage bucket: set `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` (`SUPABASE_BUCKET` is optional). The local disk stays the default. Files are still served through `GET /v1/media/{assetId}` after the token check, so the bucket stays private. A file above 40 MB is stored as parts and read back whole, because Supabase Free refuses objects above 50 MB.
- A storage outage answers `503` `storage_unavailable` (`retryable: true`). The connection string and key are never logged or shown in settings output.
- The whole test suite also runs against PostgreSQL with a stand-in for Supabase Storage (`LECTIO_TEST_BACKEND=postgres`). New tests in `tests/test_database.py` and `tests/test_storage.py`.
- Not built yet: importing an existing SQLite database and media folder into these services.

## 2026-11-30 (Africa/Lagos) - GraphSense in packs

- Members add a graph to a lesson from typed or pasted numbers (`POST /v1/lectures/{id}/graphs`). The service writes a plain description from the numbers and makes a stereo WAV of about nine seconds: pitch follows the value, the sound moves from the left ear to the right, a tick marks the start, two ticks the end, a high tick each zero crossing. No AI is used for either.
- `PATCH` and `DELETE /v1/graphs/{id}` for the person who added it and for editors. A changed graph gets a new description and a new sound.
- A graph follows its board photo unless it has its own moment. Removing a photo keeps its graphs. Graphs come back in lecture order, unplaced last. Limit: 30 per lecture and 200 points per graph.
- The offline pack carries `graphs/<id>.wav`, and each graph's `soundUrl` is a relative path. The reader shows a Graphs section and a Play button at the moment in the transcript.
- Not built yet: reading a graph from a photo, and chart types other than a line through points.
- Schema version 7: `graphs` table. Existing lectures are unchanged.
- New tests in `tests/test_graphsense.py` and `tests/test_graphs_api.py`.

## 2026-11-30 (Africa/Lagos) - replace or cancel the class invitation

- `POST /v1/classes/{id}/invite/rotate` replaces the invitation and `DELETE /v1/classes/{id}/invite` cancels it. Editors and the owner only.
- The old link stops working at once, for joining and for requests that carry only the invitation. A cancelled or replaced link never works again. Members keep their own tokens, names and roles.
- Editors see `inviteActive`, `inviteChangedAt` and `inviteChangedBy` on the class. Members see none of them.
- Schema version 6 (three columns on `classes`). Every existing class stays open.
- New tests in `tests/test_invite.py`.

## 2026-11-29 (Africa/Lagos) - board photo matching

- A board photo is placed on the lecture timeline from a typed moment, or from the time it was taken compared with when the recording began. A photo that cannot be matched is left unplaced with a reason. Nothing is guessed.
- JPEG capture time is read from EXIF (with its own UTC offset, or the browser's offset). The browser's file time is the fallback.
- `startedAt` on recordings (single upload and chunked-upload completion). Photos are matched again when the published recording changes.
- Photos carry `placement`, `placedBy`, `unplacedReason`, `matchedSegmentId`, `relatedNoteId`, `relatedNoteHeading`, `capturedAt` and `uploadedBy`.
- `timestampSec` on photo upload is optional. `PATCH` and `DELETE /v1/photos/{id}` for the person who added a photo and for editors.
- The offline reader shows photos inline in the transcript at their moment and lists unplaced photos separately.
- Schema version 5: `recordings.started_at` and four photo columns. Existing photos keep their typed times.
- New tests in `tests/test_photos.py`.

## 2026-11-28 (Africa/Lagos) - note flags and newer-version notice

- Members flag a published note (`POST /v1/lectures/{id}/flags`). Editors and the owner list flags and close them with `kept` or `will_reprocess`. Publishing a new revision closes every open flag with outcome `replaced`.
- Limits: one open flag per member per note, 20 open flags per member per lesson.
- Public `GET /v1/lectures/{id}/version` returns only the revision and publish time, so a saved pack can check for a newer version.
- Offline pack: `lecture.pack` metadata (revision, publish time, build time, version check URL). Tokens, viewer, review and flags are not included. The reader shows the version state and the published unclear-audio markers.
- `LECTIO_PUBLIC_URL` sets the address written into packs.
- Schema version 4: `flags` table. Migration runs on start.
- New tests in `tests/test_flags.py`.

## 2026-11-28 (Africa/Lagos) - editor review and unclear-audio markers

- `review: true` on Process and Reprocess holds the finished result as a draft for an editor. The published pack is not touched until an editor publishes.
- Review routes: `GET`, `DELETE /v1/lectures/{id}/review`, `PUT .../review/markers`, `POST .../review/publish` (`anyway` publishes with markers still present).
- Unclear-audio markers are created from transcription confidence and probable silence, and editors can add, remove and annotate them. Published markers are returned with the lecture and are visible to every member.
- Transcript segments keep optional `confidence` and `noSpeechProb` when the transcription service returns them.
- A failed review job, a refused publish and a discarded draft never change the last published pack.
- Schema version 3: `jobs.review`, `lectures.draft_json`, `markers_json`, `published_at`, `published_by`.
- New tests in `tests/test_review.py`.

## 2026-11-28 (Africa/Lagos) - subjects and roles

- Class > Subject > Lesson. Each class has subjects, and each lesson sits in one subject.
- Roles: `owner`, `editor`, `member`. Only editors and the owner publish (Process, Reprocess), add subjects, delete a lesson or see the member list. Only the owner changes roles or deletes the class. Members record, upload and study.
- Personal member tokens (`X-Member-Token`) are returned by create and join. The server uses them for the role and for `uploadedBy`.
- Versioned database migration (schema version 2). Existing classes keep every lecture, gain one subject built from their course code and title, and the first member becomes the owner. Existing members claim their name once.
- `LECTIO_LEGACY_INVITE_ROLE` (default `member`) sets the role of an invitation-only request.
- New tests in `tests/test_roles.py`, including a migration test that opens a version 1 database.

## 2026-11-28 (Africa/Lagos) - full-length lectures

- Removed the 3-minute cap. `LECTIO_MAX_DURATION_SEC` now defaults to `0` (no cap) and is still honoured when set.
- Audio size cap raised from 20 MB to 150 MB. Photos keep a separate 20 MB cap (`LECTIO_MAX_PHOTO_BYTES`).
- Uploads stream to disk in pieces instead of being held in memory.
- Added chunked, resumable upload: `POST /v1/lectures/{id}/uploads`, `PUT /v1/uploads/{id}?offset=N`, `GET /v1/uploads/{id}`, `POST /v1/uploads/{id}/complete`, `DELETE /v1/uploads/{id}`.
- Ranking decodes in streamed blocks. A 2 hour recording processed in about 140 MB of peak memory in a local test.
- Duration is measured by decoding when the header has none. Chrome WebM recordings have no header duration, so these were previously rejected as unreadable.
- Transcription: files over 20 MB or 30 minutes are cut into 10 minute Opus pieces, sent one at a time, and stitched back with correct timings. Rate limits (429) and 5xx are retried with backoff.
- Notes: long transcripts are summarised in windows and merged, so one request never carries a whole lecture.
- Cleaned audio for recordings over 15 minutes is AAC in `.m4a` (`audio/mp4`) instead of WAV.
- 60 automated tests pass (31 existing, 29 new). The Groq calls are tested against a mocked transport only; they have not been run against the live service with a full-length lecture.

## 2026-11-10 (Africa/Lagos) - first runnable increment

Built a local FastAPI backend that matches contract v0.1 field names and routes.

Proven by automated tests (25 passed):

- Class create and join with unguessable invite tokens
- `X-Invite-Token` required after create or join, including media and export
- Cross-class access is denied (404 for a valid token from another class)
- Query-string tokens do not grant media access
- Upload limits: type sniffing, ffmpeg decode of mp4/m4a, mp3, wav, webm, and ogg, duration cap, size cap, and a hard maximum of 3 recordings
- Photos accepted as jpeg/png/webp with a student-supplied timestamp
- Storage names are opaque asset ids, not original file names
- Rank-all, then transcribe only the chosen recording (call count is 1)
- Auto pick uses a documented energy heuristic; manual `recordingId` overrides it
- Process is idempotent once a revision is ready
- Concurrent process/reprocess/upload is guarded (409 `lecture_processing`)
- Reprocess success publishes revision 2 in one step
- Failed reprocess keeps revision 1 notes, transcript, and selection
- Missing provider fails the job with "AI provider is not configured." and invents no notes
- Invalid source segment ids are dropped; unsourced note text goes to `unsupportedClaims`
- Export is honest when offline-reader assets are not present (`offline_reader_not_configured`)
- When test reader assets are supplied, the zip embeds an escaped manifest, relative media paths, and `manifest.json`, with no external zip paths
- Member deletion removes the lecture or class from this app's SQLite and media folder

Pending, not claimed as done:

- Student web interface and offline reader assets (`offline-reader/`)
- A live Groq transcription on a real consented lecture recording (no API spend in this increment; provider was not configured in this environment)
- Public deploy, paid storage, or production login
- Real lecture-hall ranking quality (tests use short synthetic audio as a proxy)
- Lecturer-voice isolation (out of scope; cleanup is basic noise reduction only)

Review pass on the same day, still 2026-11-10 (Africa/Lagos):

- Transcript text is passed to the model as delimited untrusted data, with a system instruction not to follow instructions inside it
- Groq transcription parsing now handles verbose_json segment timestamps more carefully, including string numbers
- Question `answerId` values are normalized to strings and must match a choice id, and source segment ids must exist
- Upload filenames are stored as a base name only; media paths must be opaque ids under the class folder
- SQLite access uses a connection lock and fetches rows while that lock is held
- JSON bodies are capped, and a request body limit backs the file-size cap


## 2026-11-10 (later) - documentation wording

Public and technical docs were rewritten to describe Lectio as a product. Competition, deadline, and personal assignment language was removed. API behavior is unchanged.

