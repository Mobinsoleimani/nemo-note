# Nemo-Note

**Turn your class recordings into organized study notes — for free, on your own computer.**

Nemo-Note is a small desktop-style app for university students. You give it a
recording of your professor's lecture (45-60 minutes is normal), and it:

1. Transcribes the speech to text **on your own computer** (no uploads, no cloud, no subscription).
2. Produces **structured text**: paragraphs that follow the natural pauses of the lecture,
   plus timestamped files (TXT, Markdown, SRT subtitles, JSON).
3. Builds **structured study notes** on the same computer — topics with
   timestamps, definitions, key points, examples, formulas, and review
   questions — exportable as Markdown, JSON, or a print-ready PDF page.

The transcription model is **Shenava-Koochik v1.5** (Persian speech recognition,
Apache-2.0), running locally through **sherpa-onnx** on the CPU. No GPU needed.

```
 +----------+     +-----------+     +----------------+     +-------------+
 |  Upload  | --> | Audio I/O | --> | Speech finding | --> |  Speech to  |
 | recording|     | 16 kHz    |     | (silence-aligned|     |  text (CPU) |
 +----------+     +-----------+     |  45s windows)  |     +------+------+
                                    +----------------+            |
                                                                  v
 +------------------------------------------------------------------------+
 |  transcript.txt / .md / .srt / .json                                    |
 |  -> download them, or press "Study notes" for a local structured        |
 |     study guide (Markdown / JSON / print-ready PDF page)                |
 +------------------------------------------------------------------------+
```

## Main features

- **Private and local.** Your audio is processed only on your computer. The app
  makes no network connections while transcribing.
- **Free.** No subscription, no account, no paid service, no centralized server.
- **Fast on ordinary laptops.** A 45-60 minute lecture transcribes in about
  1.5-2.5 minutes on a typical student laptop (measured: 47 minutes of audio in
  74 seconds on an Intel i7 laptop, CPU only).
- **Made for long lectures.** Silence-aware windowing keeps accuracy high and
  never cuts through words.
- **Structured output.** Paragraphs at natural pauses; downloadable as TXT,
  Markdown, SRT (subtitles), and JSON (with timestamps).
- **Local study notes.** One click turns the transcript into a structured
  study guide — fully offline, no account needed.
- **Works offline** after the one-time installation (the optional LLM
  enhancement stays off until you configure it).

## System requirements

| | Minimum | Recommended |
|---|---|---|
| OS | Windows 10/11 (64-bit) or Linux (64-bit) | Windows 11 / recent Linux |
| CPU | 4 cores, any modern x86-64 | 4+ cores |
| RAM | 4 GB | 8 GB |
| Disk | ~2 GB free (program + model + outputs) | more for lecture recordings |
| GPU | not needed | not needed |
| Python | **You do not install it manually.** Windows: `setup.bat` installs Python 3.12 automatically if missing (via winget). Linux: `setup.sh` offers to install Python 3.10+ for you (asks first, needs sudo). | - |
| ffmpeg | Optional. Needed only for M4A/MP4/WebM recordings. WAV/MP3/FLAC/OGG work without it | install ffmpeg for full format support |

## Installation

### Windows (double-click, no command line needed)

1. Download or extract the project to a folder (for example `Documents\nemo-note`).
2. **Double-click `setup.bat`.**
   - It installs Python automatically if you don't have it (you'll be asked first).
   - It creates the app environment, installs dependencies, and downloads the
     speech model (~140 MB, one time).
   - Keep the window open until it says `[OK] Setup complete!`
3. **Double-click `run.bat`.** Your browser opens at `http://127.0.0.1:8000`.
4. To stop the app: close the black console window (or press Ctrl+C in it).

Notes for Windows:
- If Windows SmartScreen appears, click "More info" then "Run anyway" (the file
  is a small script you downloaded from your university project folder).
- ffmpeg is optional; for M4A/MP4 recordings install it with
  `winget install ffmpeg` (only needed once).

### Linux

```bash
./scripts/setup.sh        # installs everything (offers to install Python if missing)
./run.sh                  # starts the app and opens your browser
```

To stop: press Ctrl+C in the terminal.

## How to use the app

1. Open Nemo-Note (the browser opens automatically when you run it).
2. **Drag and drop** your lecture recording onto the page (or click to browse).
   Supported: wav, mp3, flac, ogg, m4a, aac, opus, webm, wma, mp4, mkv, mov
   (up to 500 MB; changeable in settings).
3. Watch the progress bar. When it finishes you get:
   - a text preview,
   - download buttons: **TXT**, **Markdown**, **SRT** (subtitles), **JSON**,
   - a **copy** button.
4. Files are also saved on disk under the `output/` folder.
5. Press **"Study notes"** for a fully local study guide (see next section) —
   no account, no internet needed.

## Structured study notes (local)

Finished jobs get a **Study notes** button that turns the transcript into a
university-style study guide **on your own computer**:

- **What you get:** lecture info, introduction, learning objectives,
  **topics and subtopics** with timestamps, definitions, key points, examples
  from the lecture, formulas/equations (kept verbatim), important notes
  (emphasis / exam-relevant *only when the lecture itself says so* / warnings
  / distinctions), a summary, and review questions — every item tied back to
  its place in the transcript.
- **Pipeline:** transcript cleaning (punctuation, paragraph boundaries,
  ASR stutters removed; numbers, equations, names and technical terms
  preserved; uncertain sentences flagged, never rewritten) → topic
  segmentation (silences + discourse cues; long lectures are split and
  chunked with context carried across chunk boundaries) → grounded
  generation. The **raw transcript is never modified** — it stays available
  through the existing TXT/Markdown/SRT/JSON downloads.
- **No LLM required.** The default "Basic" mode is deterministic and fully
  offline: everything it shows is extracted or assembled from the transcript
  itself (nothing is invented). Optional LLM enhancement (below) only
  *enriches* explanations/questions and must label anything not supported by
  the transcript with "Supplementary Explanation — Not explicitly stated in
  the lecture."
- **Editing:** the Edit button opens the notes JSON (the source of truth for
  every export). Invalid edits are rejected with the exact problems; saving
  keeps the edited version, and all downloads then serve the edited notes.
  Regenerating replaces the notes and discards the old edited version (with
  a confirmation).
- **Exports:** **Markdown** (primary portable format), **JSON** (structured,
  versioned schema `1.0`), and **PDF** — there is no bundled PDF engine, so
  "Save as PDF" opens a styled, print-ready page (cover header, numbered
  topic cards, colour-coded items, correct Persian RTL, page-break control,
  no external resources): use your browser's Print → Save as PDF (enable
  page numbers in the print dialog if you want them; uncheck "Headers and
  footers" there so the page URL is not printed into the PDF).
- **Timestamps** are shown as text next to every topic/item. The audio file
  itself is deleted after transcription (existing behavior), so jumping back
  into the audio is not possible from the notes view.

### Optional LLM enhancement (offline-friendly, off by default)

Basic notes never call any network service. If you *want* AI-enriched
explanations and questions, configure an OpenAI-compatible endpoint in
`.env` — this covers **local** runners (Ollama `http://localhost:11434/v1`,
LM Studio `http://localhost:1234/v1`) and cloud APIs alike:

```
NOTES_LLM_ENABLED=true
NOTES_LLM_BASE_URL=http://localhost:11434/v1
NOTES_LLM_MODEL=llama3.2
# NOTES_LLM_API_KEY=...        # only needed by providers that require one
# NOTES_LLM_TIMEOUT=120
# NOTES_LANG=fa                # "" = auto-detect from the transcript
```

When enabled, generation runs in the background job queue (long lectures
never block the UI), and **any provider problem — offline, slow, malformed
output — falls back to the Basic notes automatically**; generation never
fails because of the provider. The API key is never logged, and only the
hostname of the endpoint is recorded in the notes metadata.

### Study notes vs raw transcript

| | Raw transcript | Study notes (local) |
|---|---|---|
| Needs internet/account | No | **No** |
| Who writes it | The ASR model | Deterministic extraction (+ optional local/cloud LLM) |
| Where it lives | `output/<job>/transcript.*` | `output/<job>/notes/` |
| Editable in Nemo-Note | No (never modified) | **Yes** (JSON editor) |

## Privacy (what actually leaves your computer)

- **Transcription: nothing.** Audio and transcripts are processed and stored
  locally. The app code contains no network client; with the network cable
  unplugged, everything keeps working (verified by running the full pipeline
  inside an isolated network namespace).
- **Installation: one-time downloads.** The setup scripts download open-source
  packages and the ~140 MB speech model from public repositories.
- **Study notes: nothing.** They are generated on your computer from the
  transcript; nothing is uploaded.
- **Optional LLM enhancement: only if you configure it.** If you set up a
  provider via `NOTES_LLM_*` in `.env`, note text is sent only to that
  provider of your choice (e.g. Ollama on your own machine). Off by default;
  no provider configured means no network calls.
- The app stores no personal data, no analytics, no telemetry.

## Troubleshooting

| Problem | Fix |
|---|---|
| `run.bat` says "Virtual environment not found" | Run `setup.bat` first (double-click), then `run.bat` |
| Setup fails at "installing dependencies" | Usually no internet connection. Check the network and re-run setup |
| "Model files missing" when starting | Run `python scripts/download_models.py` (or re-run setup) |
| M4A/MP4/WebM upload fails | Install ffmpeg: Windows `winget install ffmpeg`, macOS `brew install ffmpeg`, Debian/Ubuntu `sudo apt install ffmpeg` |
| Upload rejected: too large | Raise `MAX_UPLOAD_MB` in `.env` (see Configuration) |
| Port 8000 already in use | Set another port: Windows `set RUN_PORT=8010` then `run.bat`; Linux `RUN_PORT=8010 ./run.sh` |
| Transcript text looks wrong | The model is trained on colloquial Persian and may miss technical terms; recordings with a closer mic and less background noise help |
| App is slow | Close heavy applications; the model already uses the fast int8 path. You can also lower `ASR_WINDOW_SECONDS` |

## How to update the application

1. If you installed with git: `git pull` in the project folder.
   Otherwise: download the new version and copy your old `output/` folder
   (your transcripts) and `.env` (if you made one) into it — or simply keep
   using the same folder; setup never deletes your transcripts.
2. Re-run the setup script (`setup.bat` / `./scripts/setup.sh`). It is safe to
   re-run: dependencies and the already-downloaded model are kept.
3. Start again with `run.bat` / `./run.sh`.

## Configuration (all optional)

Copy `.env.example` to `.env` and edit, or set variables in your shell.

| Variable | Default | Meaning |
|---|---|---|
| `RUN_HOST` / `RUN_PORT` | `127.0.0.1` / `8000` | address the app listens on (`0.0.0.0` to allow other devices on your LAN) |
| `MAX_UPLOAD_MB` | `500` | largest accepted recording |
| `ASR_NUM_THREADS` | `min(4, cores)` | CPU threads for the model |
| `ASR_WINDOW_SECONDS` | `45` | length of each decode window |
| `NOTES_LLM_ENABLED` | `false` | opt in to LLM-enriched study notes. Basic (deterministic, offline) notes are generated regardless; with this on, a configured provider enriches explanations/questions and any provider failure falls back to Basic |
| `NOTES_LLM_BASE_URL` | (empty) | OpenAI-compatible endpoint, e.g. Ollama `http://localhost:11434/v1` or LM Studio `http://localhost:1234/v1` |
| `NOTES_LLM_MODEL` | (empty) | model name your endpoint serves (e.g. `llama3.2`) |
| `NOTES_LLM_API_KEY` | (empty) | only for providers that require a key; never logged |
| `NOTES_LLM_TIMEOUT` | `120` | seconds per LLM request |
| `NOTES_LANG` | (empty) | notes language: `fa`, `en`, or empty = auto-detect from the transcript |
| `OUTPUT_DIR` | `output` | where transcripts are saved |

## For scripts and automation (optional)

```bash
# queue a job (multipart field name: file)
curl -F "file=@lecture.mp3" http://127.0.0.1:8000/api/jobs
# poll:  GET /api/jobs/<id>
# download: GET /api/jobs/<id>/download?format=txt|md|srt|json
# study notes: POST /api/jobs/<id>/study-notes (then poll the same URL)
#              GET  /api/jobs/<id>/study-notes/download?format=md|json|html
```

Interactive API docs: `http://127.0.0.1:8000/docs`

## Project layout

```
app/                 the application (Python + web UI)
  main.py            web server and API
  jobs.py            background transcription queue
  asr_service.py     speech-to-text model wrapper
  segmentation.py    silence finding and window splitting
  transcript.py      TXT/Markdown/SRT/JSON rendering
  audio_io.py        audio format conversion
  study_notes.py     local study-notes pipeline (clean, segment, export)
  notes_llm.py       optional LLM enrichment (OpenAI-compatible, off by default)
  static/            the web interface (open index.html to see the structure)
scripts/
  setup.sh / setup.ps1 / setup.bat    installers (Linux/macOS, Windows PowerShell, Windows launcher)
  download_models.py  model downloader (also used to re-download)
  run.py              starts the server and opens the browser
  selftest.py         tests the whole pipeline with the real model
tests/               automated tests: python tests/run_all.py
output/              your transcripts and saved files (created automatically)
nemo-dependency/     the speech model files (downloaded by setup)
```

## Development and testing

```bash
python tests/run_all.py                     # fast tests, no model needed
python scripts/selftest.py --file rec.wav   # full pipeline on a real recording
python scripts/selftest.py --long 45        # 45-minute stress test
```

## Credits and license

- Runtime: [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (k2-fsa),
  FastAPI, and the Python standard library.
- Nemo-Note itself: free to use and modify for your studies.
