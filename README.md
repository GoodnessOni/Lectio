# Lectio

Lectio is a class study workspace. It helps students turn one lecture into a shared set of notes they can check against the recording and study later, including when they are offline.

Lectio is under active development.

## Why it is useful

When several students record the same lecture, transcribing every copy costs time and money, and the class can end up with different notes. Lectio groups those recordings into one lecture, compares them, and transcribes a single chosen recording. Anyone in the class can add a recording; Lectio keeps the clearest few and removes the rest to save space. The class then shares one set of notes and practice questions, with links back to moments in the recording, and can download a study pack to use without a network.

## Current status

You can run the Lectio API locally from `backend/`. It can create a class, accept an invite, store recordings and board photos, rank recordings, transcribe the chosen file once, generate notes and questions that cite real transcript segments, and package an offline export when the offline reader files are present.

The student website source lives in `web/`. It is a static site: serve that folder and point it at the API. Editors and the owner invite classmates by link, WhatsApp message or QR code. Board photos are placed on the lesson timeline from when they were taken, and Lectio can read the words on each photo so they can be searched and studied as text (read by software, with a button to read again). Each lesson gets a solid set of practice questions that grows with its length, with answers and a short explanation. A graph typed in from the board gets a written description and a sound that is saved in the offline study pack. A QR code library (MIT licence) is included under `web/src/vendor/`. The website can be installed from the browser and opens offline (its own files only, never class data). An installed copy opens straight into the app (its saved class, or the join and create screen), never on the introduction page: the manifest start address is `/?source=pwa`, and a page running in standalone display mode does the same for copies installed earlier. A normal browser visit still shows the introduction page, and Try on web leads into the app. The first time someone enters the app on a device, a short skippable tour shows how to join or create a class, record a lecture, add board photos, read the notes and practice questions, and optionally sign in with Google. The tour is remembered on that device when it is skipped or finished, and can be shown again from Settings. On the start screen, Join a class and Create a class sit next to an optional Sign in with Google button, so a returning student can get their classes back on a new phone without an invitation. Joining still does not need an account. After sign-in, Lectio shows their class list, or a short empty state if they have no classes yet. After changing any file the app keeps for offline use, run `node web/scripts/stamp-sw.mjs`. Run the website's unit tests with `node --test web/tests/*.test.mjs`. This repository is not itself a hosted production service.

## Planned

These are not built yet.

- Timetable import and export (milestone 12): enter a timetable as structured entries, import it from a CSV file, and export it as ICS, PDF or CSV.
- Phone one-time code sign-in, and the lecturer, admin and Premium roles.
- AI graph from a board photo or from a spoken description in the recording (for example a demand curve shifting versus a movement along it): a clean redrawn graph image added to the notes beside the original photo, linked to the audio moment, and fed into GraphSense.
- AI-enhanced copy of an unclear board photo, shown next to the untouched original and clearly labelled as enhanced.
- A short how-to-use video.

The AI items depend on which AI provider is chosen.

## Getting started

To run the API on your machine, follow the setup steps in [backend/README.md](backend/README.md). You will need Python 3 and ffmpeg. Transcription and note generation also need an AI provider key in your local environment. Without a key, the server still runs, and processing jobs fail with a clear error instead of inventing notes.

To work on the website, serve the `web/` folder as static files (for example `python3 -m http.server` from that folder) and configure it to use your local or deployed API address.

## Repository

| Path | What it is |
| --- | --- |
| `backend/` | Local API, worker, tests, and technical setup |
| `web/` | Student website source (static HTML, CSS, and JavaScript) |
| `contract.md` | API and data contract for the current design |
| `lecture.fixture.json` | Example lecture object for interface work |
| `offline-reader/` | Planned offline study viewer assets |

## Developer documentation

Classes are student groups. Each class holds its courses, each with its own weekly times, and lessons are recorded inside a course.

By default the API keeps data in SQLite and media on its own disk. For a host whose disk is temporary, it can keep data in PostgreSQL and media in a private Supabase Storage bucket instead; see [Hosted storage](backend/README.md#hosted-storage).

Shared field names, routes, and behavior are defined in [contract.md](contract.md). Propose changes there before renaming anything. API setup and operation are in [backend/README.md](backend/README.md). Route coverage is in [backend/API_CHECKLIST.md](backend/API_CHECKLIST.md).

## Help

This repository is the project documentation while Lectio is under development. There is no separate support site yet.
