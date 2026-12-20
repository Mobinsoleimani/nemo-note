# Nemo-Note

**Turn your class recordings into organized study notes — for free, on your own computer.**

Nemo-Note is a small desktop-style app for university students. You give it a
recording of your professor's lecture (45-60 minutes is normal), and it:

1. Transcribes the speech to text **on your own computer** (no uploads, no cloud, no subscription).
2. Produces **structured text**: paragraphs that follow the natural pauses of the lecture,
   plus timestamped files (TXT, Markdown, SRT subtitles, JSON).
3. Optionally sends the transcript to **your own NotebookLM account**, so Google's
   NotebookLM can build summaries, study guides, flashcards, and audio overviews for you.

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
 |  -> download them, and/or push to your NotebookLM -> notes & summaries  |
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
- **Optional NotebookLM connection.** Guided, in-app connection flow. Your
  Google password is never typed into this app and never stored by it.
- **Works offline** after the one-time installation (except the optional
  NotebookLM feature, which of course needs internet).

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
5. With NotebookLM connected (see below), press **"Send to NotebookLM"** on
   the finished job to send it — nothing is uploaded without that explicit
   action. (You can opt in to automatic syncing in Settings; then transcripts
   are sent automatically.) You can also use
   "Generate notes with NotebookLM" to have NotebookLM write structured study
   notes (summary, key topics, definitions, examples, review questions) —
   in Persian — and save them as a note in your notebook.

## Connecting NotebookLM (optional)

NotebookLM is Google's free note-taking AI service. Nemo-Note does **not** need
it — everything above works without it. If you want it:

1. In the app, click the **NotebookLM badge** (top right) or the **Settings**
   button.
2. Press **Connect account**.
3. A dialog explains the process. You may enter your Gmail address (it is only
   checked for typos — never stored or sent anywhere), then press
   **Connect my account**.
4. A browser window opens with **Google's official sign-in page**. Choose your
   Google account there and sign in directly with Google. This application
   never sees or stores your Google password.
5. When you finish in the browser, come back to Nemo-Note — it detects the
   success automatically and verifies the session before enabling sync.
6. In Settings you can also: test the connection, choose a default notebook
   (or create one), turn automatic syncing on/off, reconnect when a session
   expires, and disconnect (this only removes the saved session on your
   computer; your Google account is untouched).

If a session expires, the app tells you and offers the same connect flow again.

### NotebookLM: how login works, network, proxy and VPN

**How the sign-in works.** Pressing "Connect my account" starts the official
`notebooklm login` process from the installed `notebooklm-py` CLI (pinned to
0.8.4). It opens a real browser window on **Google's own sign-in page** — the
app never sees, asks for, or stores your password. When Google reports the
sign-in is complete, the CLI captures the resulting session and saves it
itself (`~/.notebooklm/…/storage_state.json`), then exits. Nemo-Note then runs
`notebooklm auth check` to **verify the saved session** before showing
"connected"; an exit code alone is never treated as success.

**Which browser?** Any browser you already have — Nemo-Note never downloads
one unless you explicitly opt in. It picks the mechanism automatically:

1. **Google Chrome / Microsoft Edge installed** → a sign-in window opens in
   that browser, using a dedicated CLI-managed profile under `~/.notebooklm/`
   (not your personal browsing profile — your regular history, extensions,
   and passwords are untouched).
2. **Any other installed browser** (Firefox, Brave, Chromium, Vivaldi, Opera,
   LibreWolf, Zen, Arc, Safari, ...) → Nemo-Note reads your Google session
   directly from that browser's local profile — **no login window at all**.
   Your browser just needs to be signed in to Google (notebooklm.google.com
   or accounts.google.com). If the message says the browser's session
   database is locked, close that browser completely and retry.
3. **Nothing found** → Nemo-Note lists the options instead of downloading
   anything.

Notes:

* The session import is performed by the official CLI
  (`notebooklm login --browser-cookies`, `notebooklm-py[cookies]` extra): a
  local read of the browser's own profile — nothing is uploaded, and the
  resulting session stays on your computer (0600/0700 permissions).
* **Windows + Chrome/Edge:** their cookie stores use App-Bound Encryption
  that external tools cannot read. On Windows, prefer **Firefox** as the
  import source (the CLI's own recommendation) — or use the Chrome/Edge
  sign-in window, which works there.
* **Bundled Chromium** (one-time ~150 MB download) is used only when you
  explicitly set `NOTEBOOKLM_LOGIN_BROWSER=chromium`.
* Force a specific mechanism with `NOTEBOOKLM_LOGIN_BROWSER`: window
  channels `chromium` / `chrome` / `msedge`, or an import name such as
  `firefox`, `brave`, `edge`, `safari`, `arc`, `vivaldi`, `opera`,
  `librewolf`, `zen`, `chromium`, `opera-gx`, `ie`, `octo`.

Two timeouts work together during sign-in:

* `NOTEBOOKLM_LOGIN_TIMEOUT` (default 300 s) — how long the CLI waits for you
  to finish the sign-in in the browser window.
* `NOTEBOOKLM_LOGIN_GRACE` (default 120 s) — extra time the app gives the
  login process *after* that, so it can capture cookies, write the session
  file, and finish post-login steps. The app only kills the process after
  this combined budget — and even then it first checks whether a valid
  session was already saved, so a sign-in that finished at the last moment is
  never discarded. If verification itself cannot run (e.g. the CLI is
  temporarily unreachable), the attempt ends as "unverified" instead of a
  false failure — use **Settings → Test connection** to re-check.

**Network requirements.** Two different network paths are involved:

1. **The sign-in browser window** must reach `accounts.google.com` and
   `notebook.google.com`. It uses your **operating-system** proxy/VPN
   settings. It does *not* reliably read `HTTP_PROXY`/`HTTPS_PROXY`
   environment variables (this is Chromium/Chrome behavior, not an app
   choice).
2. **The CLI's API calls** (Python/httpx) *do* honor `HTTP_PROXY`,
   `HTTPS_PROXY`, and `ALL_PROXY` environment variables. A `socks5://` proxy
   additionally needs the `socksio` package (installed by
   `requirements-notebooklm.txt`).

Because of this split, a browser that cannot reach Google while your terminal
can is the classic "login times out" symptom behind proxies/VPNs. Fixes, in
order of preference:

* Run your VPN/proxy client in **system/TUN mode** so all applications (the
  browser included) are covered.
* Or configure the **system proxy** in your OS network settings (Windows:
  Settings → Network → Proxy; macOS: System Settings → Wi-Fi → Details →
  Proxies; Linux: your desktop's network proxy settings).
* When proxy environment variables are present, the connect dialog shows a
  note about this (credentials are never displayed or logged).

**Common timeout causes.** Slow access to Google; a sign-in that genuinely
takes longer than the configured timeout (raise
`NOTEBOOKLM_LOGIN_TIMEOUT`); proxy/VPN interference (see above); or — only if
you explicitly opted in to the bundled Chromium — its one-time first-use
download (the app detects this and tells you to retry). If Google answers
with a CAPTCHA / "unusual traffic" / access-denied page, Nemo-Note says so
explicitly and never retries automatically (retrying would only prolong the
block) — wait a while and try again, possibly from a different network.

**Safe retry and recovery.** Retrying is always safe: the app kills the whole
sign-in process tree (including its browser window) on cancel, timeout, or
app shutdown, so a previous attempt cannot block the next one. If you ever
see a "profile is still locked" message, close any leftover sign-in windows
and wait a few seconds; restarting the app also clears leftovers.

**Limitations of the unofficial integration.** `notebooklm-py` is an
unofficial, community-maintained automation of NotebookLM's private web API
— it is **not affiliated with or endorsed by Google**. Google can change its
pages or rate-limit sign-ins at any time, which can break or slow the flow
independently of this app; the CLI is version-pinned to keep behavior stable.
Sessions expire server-side; the app's "session expired" notices and the
reconnect flow are the intended recovery. Do not report Google-account
problems to this project's issue tracker.

## Privacy (what actually leaves your computer)

- **Transcription: nothing.** Audio and transcripts are processed and stored
  locally. The app code contains no network client; with the network cable
  unplugged, everything except the optional NotebookLM feature keeps working
  (verified by running the full pipeline inside an isolated network namespace).
- **Installation: one-time downloads.** The setup scripts download open-source
  packages and the ~140 MB speech model from public repositories.
- **NotebookLM: only if you connect it.** The transcript file is uploaded from
  your computer to **your own** NotebookLM account through your browser session.
  Nobody else receives it. This is the only feature that uses the internet, and
  it is off until you connect.
- **Google authentication** happens on Google's own sign-in page in the browser.
  Nemo-Note never asks for, sees, or stores your password.
- Settings stored by the app: only your notebook choice and sync preference
  (a small JSON file in `output/`). No personal data, no analytics, no telemetry.

## Troubleshooting

| Problem | Fix |
|---|---|
| `run.bat` says "Virtual environment not found" | Run `setup.bat` first (double-click), then `run.bat` |
| Setup fails at "installing dependencies" | Usually no internet connection. Check the network and re-run setup |
| "Model files missing" when starting | Run `python scripts/download_models.py` (or re-run setup) |
| M4A/MP4/WebM upload fails | Install ffmpeg: Windows `winget install ffmpeg`, macOS `brew install ffmpeg`, Debian/Ubuntu `sudo apt install ffmpeg` |
| Upload rejected: too large | Raise `MAX_UPLOAD_MB` in `.env` (see Configuration) |
| Port 8000 already in use | Set another port: Windows `set RUN_PORT=8010` then `run.bat`; Linux `RUN_PORT=8010 ./run.sh` |
| NotebookLM says "Not connected" | Open Settings and press "Connect account", or run `notebooklm login` once in a terminal |
| NotebookLM login window never opens / browser error | Nemo-Note signs in with a system browser — install Google Chrome or Microsoft Edge. Only the explicit `NOTEBOOKLM_LOGIN_BROWSER=chromium` opt-in downloads a browser: run `.venv/bin/python -m playwright install chromium` (Windows: `.venv\Scripts\python.exe -m playwright install chromium`) |
| NotebookLM sign-in page never loads / login times out | Usually proxy/VPN: the sign-in browser uses your OS proxy settings, not `HTTP_PROXY` env vars. Use a system/TUN-mode VPN or configure the OS proxy (see "NotebookLM: how login works, network, proxy and VPN") |
| NotebookLM says "No Google session was found in the selected browser" | Sign in to Google in that browser (open notebooklm.google.com there), then retry. On Windows, Chrome/Edge cookie stores cannot be read by external tools — use Firefox as the import source, or the Chrome/Edge sign-in window. If the browser is open, close it when told the database is locked |
| NotebookLM says "403 Forbidden" / Google refused the request | Your network route works, but Google is blocking or security-checking it — usually a flagged VPN/proxy exit IP, a regional block, or an unusual-traffic check. Try a different VPN server or system/TUN mode, wait a while, and send again; if it persists, reconnect your account (Settings → Connect). Nemo-Note never retries this automatically, and your transcripts are saved locally regardless |
| NotebookLM says Google blocked the sign-in (CAPTCHA / unusual traffic) | A Google-side security check. Nemo-Note never retries automatically — wait a while and try again later, possibly from a different network |
| NotebookLM says "profile is still locked" | A previous sign-in window is still around: close leftover Nemo-Note/Chromium windows and retry, or restart the app (this closes leftover sign-in processes) |
| NotebookLM says "session could not be verified" | The sign-in finished but the check could not run (often network). Open Settings → "Test connection" to re-check; only reconnect if it still fails |
| NotebookLM session expired | Settings -> test connection -> follow the reconnect flow |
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
| `NOTEBOOKLM_MODE` | `off` | Default: no automatic syncing — every upload is an explicit "Send to NotebookLM" action. `auto` = sync automatically (create a notebook per lecture if none active); `source` = sync to the current notebook only. Both are opt-in via Settings |
| `NOTEBOOKLM_LOGIN_TIMEOUT` | `300` | seconds the CLI waits for the Google sign-in to finish in the browser window |
| `NOTEBOOKLM_LOGIN_GRACE` | `120` | extra seconds the app lets the sign-in process live after the timeout above (session saving, post-login steps). Raise only on very slow networks |
| `NOTEBOOKLM_LOGIN_BROWSER` | (empty = auto) | Sign-in mechanism. Empty = auto: Chrome/Edge sign-in window if installed, otherwise import the Google session from another installed browser (Firefox, Brave, …). `chromium` opts in to the bundled browser (~150 MB once); `chrome`/`msedge` force a window; `firefox`/`brave`/`edge`/`safari`/… import that browser's session |
| `NOTEBOOKLM_AUTH_CHECK_TIMEOUT` | `60` | seconds for `notebooklm auth check` subprocess calls (status banner, post-login verification, test connection) |
| `OUTPUT_DIR` | `output` | where transcripts are saved |

The Settings panel in the app also lets you change the sync mode and notebook
without touching files.

## For scripts and automation (optional)

```bash
# queue a job (multipart field name: file)
curl -F "file=@lecture.mp3" http://127.0.0.1:8000/api/jobs
# poll:  GET /api/jobs/<id>
# download: GET /api/jobs/<id>/download?format=txt|md|srt|json
# NotebookLM status/management: /api/notebooklm/status, /login, /test, /disconnect, ...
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
  settings.py        user preferences (sync mode, notebook choice)
  notebooklm_client.py / notebooklm_auth.py   NotebookLM integration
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
  FastAPI, and the community `notebooklm-py` CLI.
- NotebookLM is a product of Google. This project uses an unofficial CLI and is
  **not affiliated with or endorsed by Google**.
- Nemo-Note itself: free to use and modify for your studies.
