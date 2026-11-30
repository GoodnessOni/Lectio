# Lectio backend

Local FastAPI service for Lectio. It stores class and lecture data, accepts recordings and photos, ranks recordings, transcribes a chosen file once, and generates source-linked notes and questions.

ffmpeg must be on the PATH. The service can decode wav, mp3, m4a/mp4, webm, and ogg.

## Setup

From the `backend` folder:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` locally if you have a Groq key. Do not commit `.env`. If `GROQ_API_KEY` is empty, process jobs fail honestly with "AI provider is not configured." The server will still run, and class and upload routes still work.

## Run

```bash
cd backend
source .venv/bin/activate
uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Health check: `GET http://127.0.0.1:8000/health`.

A local web app can set `VITE_API_BASE_URL` to `http://localhost:8000`.

Default CORS origins: `http://localhost:5173` and `http://127.0.0.1:5173`. Change `CORS_ORIGINS` for any other exact origin. No wildcard.

By default data and uploaded media go to `backend/var/` (or `LECTIO_DATA_DIR`): a SQLite file and a media folder. To keep them somewhere that survives a restart of the host, see [Hosted storage](#hosted-storage).

## AI helpers (Groq and Google Gemini, free tiers)

Both are optional. Without a key the rest of Lectio works; only the step that needs that helper says so in plain words.

| Variable | What it does |
| --- | --- |
| `GROQ_API_KEY` | Turns on transcription (Whisper large v3 turbo) and note and question writing. Without it, processing a lesson stops with `provider_not_configured` and the recordings stay safe. |
| `GROQ_TRANSCRIBE_MODEL`, `GROQ_CHAT_MODEL`, `GROQ_TIMEOUT_SEC` | Model names and the wait per call. Defaults `whisper-large-v3-turbo`, `openai/gpt-oss-120b`, 120. |
| `GEMINI_API_KEY` | Turns on reading board photos. `GOOGLE_API_KEY` is accepted as another name. Without it photos upload and place as before, with no text read from them. |
| `GEMINI_MODEL`, `GEMINI_TIMEOUT_SEC` | Defaults `gemini-3.5-flash-lite` and 60. |
| `LECTIO_TRANSCRIBE_CHUNK_SEC` | Length of each piece of a long recording, default 600. |

How it behaves on the free tiers:

- A recording over 20 MB or 30 minutes is cut into small speech-quality pieces (about 1.8 MB per 10 minutes) so every request is far below Groq's 25 MB file limit. Timings are put back together.
- A rate limit (HTTP 429), a server error or a network hiccup is retried up to 4 times, waiting as long as the provider asks (otherwise 2, 4, 8 seconds). If the provider asks for more than 90 seconds, for example when the daily allowance is used up, Lectio stops at once with "has reached its free limit for now. Try again in about N minutes" (`provider_rate_limited`, retryable) and the lesson can be processed again later.
- Large board photos are shrunk before they are sent to Gemini. A new photo is read in the background; the person can read it again with `POST /v1/photos/{photoId}/read`.
- `GET /v1/ai/status` says yes or no for `transcription`, `notes` and `boardReading`. It never shows a key.

## Hosted storage

Two switches, independent of each other. Neither is needed for local use.

| Variable | What it does |
| --- | --- |
| `DATABASE_URL` | A `postgresql://` connection string. When set, all class and lecture data lives in PostgreSQL instead of the SQLite file. The tables are created and upgraded on start (schema version 8). |
| `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` | Both or neither. When set, audio, photos and graph sounds go to a Supabase Storage bucket instead of the local disk. `SUPABASE_SERVICE_ROLE_KEY` is accepted as another name for the key. |
| `SUPABASE_BUCKET` | Bucket name, default `lectio-media`. Created private on start if missing. |
| `LECTIO_STORAGE_PART_BYTES` | Size at which a file is stored in parts, default 40 MB (see limits below). |

Using a Supabase project on the Free plan:

1. In the project, open Connect and copy the **Session pooler** connection string (port 5432). The direct connection address is IPv6 only and many free hosts cannot reach it. Put the database password in it and set it as `DATABASE_URL` on the host.
2. Copy the project URL (`https://<ref>.supabase.co`) into `SUPABASE_URL` and the `service_role` key into `SUPABASE_SERVICE_KEY`. That key can read and write every file, so it lives only in the host's environment. It is never sent to the web app and never printed in logs.
3. Start the service. It creates the tables and the private bucket on its own. Nothing is public: the web app asks this API for a file, the API checks the class token, then reads it from the bucket.

What to expect on the Free plan:

- The database is limited to 500 MB and file storage to 1 GB across all classes. A recording of an hour is roughly 10 MB as browser audio and 50 to 60 MB as a phone recording, plus a cleaned copy.
- Supabase refuses a single file above 50 MB, so Lectio stores a larger file as parts of 40 MB and puts them together when it is read. Callers see one file.
- A project that gets no traffic for a week is paused by Supabase and has to be resumed from its dashboard. Class data is kept.
- Unfinished chunked uploads stay on the host's temporary disk (`<data dir>/uploads`) until they finish. If the host restarts during an upload, the person starts that file again. Finished files are never kept only on that disk.
- If the media store cannot be reached, the API answers `503` with `error.code` `storage_unavailable` and `retryable: true`. Class data is not lost.

An import tool that moves an existing local SQLite database and media folder into these services is planned.

## Tests

```bash
cd backend
source .venv/bin/activate
python -m pytest -q
```

Tests use a labelled mock provider. They do not call Groq and do not need a key.

To run the whole suite against PostgreSQL and a stand-in for Supabase Storage:

```bash
pip install pixeltable-pgserver   # a throwaway local PostgreSQL, test use only
LECTIO_TEST_BACKEND=postgres python -m pytest -q
```

Set `LECTIO_TEST_DATABASE_URL` to use a server you already run instead. Each test gets its own schema, and the storage calls go to an in-memory fake (`tests/fake_supabase.py`). Tests that build an old SQLite file by hand are skipped in that mode.

## Offline export

The zip is packaged only after these files exist:

- `offline-reader/index.html` with a `<script type="application/json" id="lectio-manifest">` tag
- `offline-reader/assets/reader.js`
- `offline-reader/assets/reader.css`

The backend injects escaped lecture JSON into that tag, adds relative `audio/` and `photos/` files, and includes `manifest.json` for tools. The reader must not fetch `manifest.json`. Until those files exist, `GET /v1/lectures/{id}/export` returns `409` `offline_reader_not_configured`.

## Optional sign-in

Sign-in is optional and off until `LECTIO_AUTH_GOOGLE=1` is set together with `SUPABASE_URL` and `SUPABASE_SERVICE_KEY`. Joining a class by link or QR code never needs it. Signing in adds three things: getting classes, roles and progress back on a new phone, a limit on how many phones share an account, and the proof of identity that owner and editor roles need.

| Variable | Default | Meaning |
| --- | --- | --- |
| `LECTIO_AUTH_GOOGLE` | `0` | Switch Google sign-in on. |
| `LECTIO_ROLE_SIGNIN` | `grace` | `off`, `grace` (existing owners and editors keep the role for the grace period) or `on`. |
| `LECTIO_ROLE_GRACE_DAYS` | `30` | Length of the grace period. |
| `LECTIO_MAX_DEVICES` | `3` | Devices per account. |
| `LECTIO_JOIN_RATE_IP`, `LECTIO_JOIN_RATE_CLASS`, `LECTIO_ACCOUNT_RATE_IP`, `LECTIO_RATE_WINDOW_SEC` | `40`, `120`, `30`, `600` | Attempts allowed in the window. |
| `LECTIO_PROXY_HOPS` | `1` | Trusted proxies in front of the service (Render adds one). |

Dashboard steps (done by a person, not by the service). The full numbered checklist with exact addresses is in [docs/google-signin-setup.md](../docs/google-signin-setup.md):

1. In Google Cloud Console, create an OAuth client of type Web application. Add `https://<project-ref>.supabase.co/auth/v1/callback` as an authorised redirect URI.
2. In the Supabase dashboard, open Authentication, Sign In / Providers, enable Google and paste the client ID and secret.
3. In Authentication, URL Configuration, set the Site URL to the website address and add each website address you use (Render, Vercel, local) to the redirect URLs.
4. On the API host, set `LECTIO_AUTH_GOOGLE=1`. Phone one-time codes are planned and need an SMS provider that may cost money, so they are not built.

## Recordings kept per lesson

There is no fixed number of recordings. After a pick is published, the clearest `LECTIO_KEEP_RECORDINGS` (default 3) are kept and the others are removed from storage after `LECTIO_RECORDING_GRACE_MIN` minutes (default 1440). Per lesson, `LECTIO_LECTURE_STORAGE_BYTES` (600 MB), `LECTIO_LECTURE_UPLOAD_RATE` per `LECTIO_LECTURE_UPLOAD_WINDOW_SEC`, `LECTIO_LECTURE_OPEN_UPLOADS` and `LECTIO_MEMBER_OPEN_UPLOADS` guard storage. The Supabase free plan holds 1 GB of files in total, so keep these low.

## Deletion and retention

`DELETE` removes the lecture or class from this app's database and media folder only. Retention at an AI provider or a future host has not been verified. Do not claim deletion everywhere.

## Secrets

API credentials stay in environment variables on the server. They are not accepted from the client and are not written into the repository.
