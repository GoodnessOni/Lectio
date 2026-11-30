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

## Deletion and retention

`DELETE` removes the lecture or class from this app's database and media folder only. Retention at an AI provider or a future host has not been verified. Do not claim deletion everywhere.

## Secrets

API credentials stay in environment variables on the server. They are not accepted from the client and are not written into the repository.
