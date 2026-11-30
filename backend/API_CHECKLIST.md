# API implementation checklist (contract v0.1)

Routes and JSON field names follow `contract.md`. No silent renames.

## Implemented

| Method | Path | Status |
| --- | --- | --- |
| POST | `/v1/classes` | 201 |
| POST | `/v1/classes/join` | 200 |
| GET | `/v1/classes/{classId}` | 200 |
| POST | `/v1/classes/{classId}/invite/rotate` | 200, editor or owner |
| DELETE | `/v1/classes/{classId}/invite` | 200, editor or owner |
| DELETE | `/v1/classes/{classId}` | 204 |
| PATCH | `/v1/classes/{classId}` | 200, editor or owner |
| GET | `/v1/classes/{classId}/courses` | 200 |
| POST | `/v1/classes/{classId}/courses` | 201, `course_role` (editor by default); `/subjects` is the older name |
| PATCH | `/v1/courses/{courseId}` | 200, same role |
| PUT | `/v1/courses/{courseId}/schedule` | 200, same role |
| DELETE | `/v1/courses/{courseId}` | 204, 409 while it has lessons |
| POST | `/v1/classes/{classId}/lectures` | 201 |
| GET | `/v1/lectures/{lectureId}` | 200 |
| DELETE | `/v1/lectures/{lectureId}` | 204 |
| POST | `/v1/lectures/{lectureId}/recordings` | 201 multipart |
| POST | `/v1/lectures/{lectureId}/photos` | 201 multipart |
| PATCH | `/v1/photos/{photoId}` | 200 JSON, the person who added it or an editor |
| DELETE | `/v1/photos/{photoId}` | 204, same people |
| POST | `/v1/lectures/{lectureId}/graphs` | 201 JSON, any member |
| PATCH | `/v1/graphs/{graphId}` | 200 JSON, the person who added it or an editor |
| DELETE | `/v1/graphs/{graphId}` | 204, same people |
| POST | `/v1/lectures/{lectureId}/process` | 202, idempotent |
| POST | `/v1/lectures/{lectureId}/reprocess` | 202, 409 if running |
| GET | `/v1/lectures/{lectureId}/job` | 200 |
| GET | `/v1/lectures/{lectureId}/export` | 200 zip, or 409 |
| GET | `/v1/media/{assetId}` | 200, token header required |

Error body is always `{ "error": { "code", "message", "retryable" } }`.

Lecture, recording, selection, cleanup, transcript, notes, questions, photos, job, and export objects use the contract names, including `pendingRecordingId`.

Worker order: rank every recording, choose auto or requested id, set pending target, basic cleanup, transcribe that file only, generate notes and questions, validate source segment ids, publish together, set `revision` to 1 on first success.

## Documented behaviour that the contract left open, or honest additions

- `GET /health` returns `{ "ok": true }` so a client can see the server is up. It is not a product route.
- During the first process, `selection.recordingId` is `null` until publish. `pendingRecordingId` is set after the target is chosen. This matches "pending may appear before notes exist."
- `GET /v1/lectures/{id}/job` returns `{ "job": null }` when no job has started.
- A valid token for a different class yields `404`, not `401`, so we do not confirm that the id exists.
- Deleting a lesson needs the editor or owner role. Deleting a class needs the owner role. There are no passwords. A personal member token identifies a person in one class.
- If a successful revision exists but `offline-reader/` files are not on disk, `export.available` is `false` and `GET .../export` returns `409` with `offline_reader_not_configured`. The backend does not invent an offline UI.
- If there is no successful revision, export returns `409` `export_not_ready`.
- There is no duration cap by default. If `LECTIO_MAX_DURATION_SEC` is set above 0, upload duration allows 1.0 second of container padding on top of it (`LECTIO_DURATION_TOLERANCE_SEC`).
- Chunked uploads (`/v1/lectures/{id}/uploads`, `PUT /v1/uploads/{id}?offset=N`, `.../complete`) are an addition to the contract for long recordings. They use the same validation as the single-request route.
- `error.details` is an optional object on some errors (for example `receivedBytes` on `upload_offset_mismatch`).
- If basic cleanup fails, the job still continues and `cleanup.applied` is `false`. The original file is kept.
- Draft lectures use empty arrays for `recordings`, `photos`, and `questions`. `notes`, `transcript`, `cleanup`, and `selection` stay `null` until a successful revision (selection may appear earlier once a target is chosen).
- CORS is an exact origin list from `CORS_ORIGINS`. There is no wildcard.
- `DATABASE_URL` switches data to PostgreSQL and `SUPABASE_URL` with `SUPABASE_SERVICE_KEY` switch media to a private Supabase Storage bucket. Without them: SQLite and the local disk. Neither value is logged.
- Ranking is a simple energy, noise-floor, clipping, and relative-duration heuristic. It is not a speech recognizer and has not been tested in a real lecture hall.

## Not implemented, on purpose

- No public class listing route
- No `POST .../selection` route (reprocess with `recordingId` is the only way to change the published pick)
- No production login
- No live Groq call in this increment
