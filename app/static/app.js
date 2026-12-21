/* Nemo-Note student UI -- vanilla JS, no build step, works offline. */
"use strict";

const $ = (id) => document.getElementById(id);

const EMAIL_RE = /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/;

/* Shown when a fetch fails at the network level (server down, stale tab,
   connection refused). We never surface raw browser error text to students. */
const SERVER_DOWN_MSG =
  "Unable to communicate with the local application server. " +
  "Please restart Nemo Note and try again.";

class AppError extends Error {
  constructor(message, kind) {
    super(message);
    this.kind = kind; // "network" | "timeout" | "http"
  }
}

const state = {
  config: null,
  nlm: null,            // last /api/notebooklm/status
  currentJob: null,
  pollTimer: null,
  loginPoll: null,
  lastText: "",
  disconnectArmed: false,
  healthFailures: 0,
};

/* --------------------------------------------------------------- helpers */
function fmtDuration(sec) {
  if (sec == null) return "--";
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function fmtDateTime(ts) {
  if (!ts) return "--";
  return new Date(ts * 1000).toLocaleString();
}

function toast(msg, kind = "") {
  const el = $("toast");
  el.textContent = msg;
  el.className = `toast ${kind ? "toast-" + kind : ""}`;
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), 5000);
}

/* Tracks whether the local server answers at all; after repeated network
   failures the persistent banner asks the student to restart the app. */
function noteServerHealth(alive) {
  state.healthFailures = alive ? 0 : state.healthFailures + 1;
  $("server-banner").classList.toggle("hidden", state.healthFailures < 3);
}

async function rawFetch(path, options = {}, timeoutMs = 20000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await fetch(path, { ...options, signal: ctrl.signal });
  } catch (e) {
    if (e && e.name === "AbortError") {
      throw new AppError(
        "The request timed out. The local server may be busy -- please try again.",
        "timeout"
      );
    }
    // TypeError (Firefox: "NetworkError when attempting to fetch resource."),
    // connection refused, DNS failures, etc. -- all mean: server unreachable.
    throw new AppError(SERVER_DOWN_MSG, "network");
  } finally {
    clearTimeout(timer);
  }
}

async function api(path, options = {}, timeoutMs = 20000) {
  let res;
  try {
    res = await rawFetch(path, options, timeoutMs);
  } catch (e) {
    noteServerHealth(false);
    throw e;
  }
  // Any HTTP response (even 4xx/5xx) proves the server is alive.
  noteServerHealth(true);
  const isJson = (res.headers.get("content-type") || "").includes("json");
  const body = isJson ? await res.json() : await res.text();
  if (!res.ok) {
    let detail = (body && body.detail) || body || `Request failed (HTTP ${res.status}).`;
    if (typeof detail !== "string") detail = JSON.stringify(detail);
    throw new AppError(detail, "http");
  }
  return body;
}

const postJson = (path, body = {}, timeoutMs = 20000) =>
  api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }, timeoutMs);

function setBadge(el, dotClass, text) {
  el.innerHTML = "";
  const dot = document.createElement("span");
  dot.className = `dot ${dotClass}`;
  el.appendChild(dot);
  el.appendChild(document.createTextNode(" " + text));
}

function openModal(id) {
  $(id).classList.remove("hidden");
}
function closeModal(id) {
  $(id).classList.add("hidden");
}

/* ------------------------------------------------------------- NLM state */
async function refreshNlmStatus() {
  const badge = $("nlm-badge");
  try {
    state.nlm = await api("/api/notebooklm/status");
  } catch (e) {
    if (e.kind === "network" || e.kind === "timeout") return state.nlm; // banner covers it
    state.nlm = { cli_found: false, authenticated: false, detail: "Status check failed." };
  }
  const nlm = state.nlm;
  if (!nlm.cli_found) {
    setBadge(badge, "dot-gray", "NotebookLM: not installed");
  } else if (nlm.login && nlm.login.state === "running") {
    setBadge(badge, "dot-blue", "NotebookLM: sign-in in progress");
  } else if (nlm.authenticated) {
    setBadge(badge, "dot-green", "NotebookLM: connected");
  } else {
    setBadge(badge, "dot-amber", "NotebookLM: not connected");
  }
  return state.nlm;
}

/* --------------------------------------------------------- connect flow */
function showConnectPanel(name) {
  for (const p of ["connect-form", "connect-waiting", "connect-result"]) {
    $(p).classList.toggle("hidden", p !== name);
  }
}

function openConnect() {
  if (state.nlm && state.nlm.authenticated) {
    toast("You are already connected to NotebookLM.");
    return;
  }
  if (state.nlm && state.nlm.login && state.nlm.login.state === "running") {
    // A sign-in is already in progress (possibly started before a page
    // reload): show the waiting panel and keep watching it instead of
    // starting a duplicate attempt.
    showConnectPanel("connect-waiting");
    if (state.nlm.login.message) {
      $("connect-waiting-text").textContent = state.nlm.login.message;
    }
    openModal("connect-modal");
    if (!state.loginPoll) startLoginPolling();
    return;
  }
  $("connect-email-error").classList.add("hidden");
  showConnectPanel("connect-form");
  openModal("connect-modal");
}

async function startConnect() {
  const email = $("connect-email").value.trim();
  const errEl = $("connect-email-error");
  if (email && !EMAIL_RE.test(email)) {
    errEl.textContent = "That does not look like a valid email address. Example: name@gmail.com";
    errEl.classList.remove("hidden");
    return;
  }
  errEl.classList.add("hidden");
  const btn = $("btn-connect-start");
  btn.disabled = true;
  try {
    await postJson("/api/notebooklm/login", { email }, 30000);
    showConnectPanel("connect-waiting");
    $("connect-waiting-text").textContent =
      "A browser window was opened -- complete the Google sign-in there, then return to this page.";
    startLoginPolling();
  } catch (e) {
    toast(e.message, "red");
    // If the server says a login is already running (e.g. a duplicate click
    // or an attempt started from another tab), watch that one instead.
    try {
      const st = await api("/api/notebooklm/login/status");
      if (st.login && st.login.state === "running") {
        showConnectPanel("connect-waiting");
        if (st.login.message) $("connect-waiting-text").textContent = st.login.message;
        if (!state.loginPoll) startLoginPolling();
      }
    } catch (e2) { /* ignore -- the toast above already explains */ }
  } finally {
    btn.disabled = false;
  }
}

/* Login status polling with bounded exponential backoff and automatic
   recovery. Polling NEVER stops permanently on transient errors: it backs
   off (2s -> 4s -> 8s -> 16s -> 30s cap) and returns to full speed after a
   successful poll. The sign-in itself happens in a separate browser window
   and may well succeed while the page temporarily loses the local server. */
const LOGIN_POLL_BASE_MS = 2000;
const LOGIN_POLL_MAX_MS = 30000;

function loginPollDelay(failures) {
  const exp = LOGIN_POLL_BASE_MS * Math.pow(2, Math.min(failures - 1, 4));
  return Math.min(exp, LOGIN_POLL_MAX_MS);
}

function scheduleLoginPoll(delayMs) {
  clearTimeout(state.loginPoll);
  state.loginPoll = setTimeout(pollLogin, delayMs);
}

function startLoginPolling() {
  state.loginFailures = 0;
  scheduleLoginPoll(LOGIN_POLL_BASE_MS);
}

async function pollLogin() {
  state.loginPoll = null;
  let data;
  try {
    data = await api("/api/notebooklm/login/status");
    state.loginFailures = 0;
  } catch (e) {
    // Transient local-server/network problem: back off and retry.
    state.loginFailures = (state.loginFailures || 0) + 1;
    const delay = loginPollDelay(state.loginFailures);
    const txt = $("connect-waiting-text");
    if (txt) {
      txt.textContent =
        `Can't reach the local server -- retrying in ${Math.round(delay / 1000)}s ` +
        `(attempt ${state.loginFailures}). The sign-in window may still be open in your browser.`;
    }
    scheduleLoginPoll(delay);
    return;
  }
  const login = data.login || {};
  if (login.state === "running") {
    if (login.message) $("connect-waiting-text").textContent = login.message;
    scheduleLoginPoll(LOGIN_POLL_BASE_MS);
    return;
  }
  const textEl = $("connect-result-text");
  if (login.state === "success") {
    textEl.textContent = "You are now connected to NotebookLM." +
      (login.account ? ` Account: ${login.account}` : "");
    toast("NotebookLM connected.", "green");
  } else if (login.state === "cancelled") {
    textEl.textContent = "Sign-in was cancelled. You can try again at any time.";
  } else if (login.state === "unverified") {
    textEl.textContent =
      (login.message || "Sign-in finished but the session could not be verified.") +
      ' Open Settings and press "Test connection" to re-check.';
  } else {
    // failed / timeout: show the reason the backend captured (no stack traces)
    textEl.textContent = (login.message || "Sign-in failed.") + " You can retry below.";
  }
  showConnectPanel("connect-result");
  await refreshNlmStatus();
}

async function cancelConnect() {
  try {
    await postJson("/api/notebooklm/login/cancel");
  } catch (e) { /* best effort */ }
  clearTimeout(state.loginPoll);
  state.loginPoll = null;
  showConnectPanel("connect-form");
}

async function declineConnect() {
  closeModal("connect-modal");
  try {
    await postJson("/api/notebooklm/settings", { mode: "off" });
    toast("Continuing without NotebookLM. Automatic syncing is turned off -- you can enable it in Settings anytime.");
  } catch (e) {
    toast("Continuing without NotebookLM.");
  }
  await refreshNlmStatus();
}

/* ------------------------------------------------------ settings modal */
async function openSettings() {
  const nlm = await refreshNlmStatus();
  renderNlmSettings(nlm || {});
  openModal("settings-modal");
  if (nlm && nlm.authenticated) await loadNotebooks();
}

function renderNlmSettings(nlm) {
  const dot = $("settings-nlm-dot");
  const text = $("settings-nlm-text");
  const account = $("settings-nlm-account");
  account.textContent = "";
  if (!nlm.cli_found) {
    dot.className = "dot dot-gray";
    text.textContent = "The NotebookLM command-line tool is not installed. Re-run setup with the NotebookLM extras to enable this feature.";
  } else if (nlm.authenticated) {
    dot.className = "dot dot-green";
    text.textContent = "Connected";
    account.textContent = nlm.account || "";
  } else if (nlm.login && nlm.login.state === "running") {
    dot.className = "dot dot-blue";
    text.textContent = "Sign-in in progress...";
  } else {
    dot.className = "dot dot-amber";
    text.textContent = nlm.detail || "Not connected.";
  }
  const connected = !!nlm.authenticated;
  $("notebook-select").disabled = !connected;
  $("notebook-new-title").disabled = !connected;
  $("btn-notebooks-refresh").disabled = !connected;
  $("btn-nlm-test").disabled = !connected;
  $("btn-nlm-connect").textContent = connected ? "Reconnect / switch account" : "Connect account";
  $("autosync-toggle").checked = (nlm.mode || "off") !== "off";
  $("autosync-toggle").disabled = !nlm.cli_found;
}

async function loadNotebooks() {
  const select = $("notebook-select");
  try {
    const data = await api("/api/notebooklm/notebooks");
    select.innerHTML = "";
    if (!data.ok) {
      select.appendChild(new Option(
        data.error === "not_authenticated" ? "Connect first" : "Could not load notebooks", ""));
      select.disabled = true;
      return;
    }
    select.appendChild(new Option("-- No selection (create a notebook per lecture) --", ""));
    for (const nb of data.notebooks || []) {
      select.appendChild(new Option(nb.title, nb.id));
    }
    if (state.nlm && state.nlm.notebook_id) select.value = state.nlm.notebook_id;
  } catch (e) {
    select.innerHTML = "";
    select.appendChild(new Option("Could not load notebooks", ""));
  }
}

async function testConnection() {
  toast("Checking the connection...");
  try {
    const res = await postJson("/api/notebooklm/test", {}, 90000);
    if (res.ok) toast("Connection verified." + (res.account ? ` Account: ${res.account}` : ""), "green");
    else toast(res.detail || "Connection check failed.", "red");
  } catch (e) {
    toast(e.message, "red");
  }
  await refreshNlmStatus();
}

async function disconnectNlm(btn) {
  if (!state.disconnectArmed) {
    state.disconnectArmed = true;
    const original = btn.textContent;
    btn.textContent = "Click again to confirm";
    setTimeout(() => {
      state.disconnectArmed = false;
      btn.textContent = original;
    }, 3500);
    return;
  }
  state.disconnectArmed = false;
  btn.textContent = "Disconnect";
  try {
    await postJson("/api/notebooklm/disconnect");
    toast("NotebookLM disconnected. Your Google account is not affected.", "green");
  } catch (e) {
    toast(e.message, "red");
  }
  const nlm = await refreshNlmStatus();
  renderNlmSettings(nlm || {});
  await loadNotebooks();
}

/* -------------------------------------------------------------- upload */
function bindUpload() {
  const dz = $("dropzone");
  const input = $("file-input");

  dz.addEventListener("click", () => input.click());
  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") input.click();
  });
  input.addEventListener("change", () => {
    if (input.files.length) uploadFile(input.files[0]);
    input.value = "";
  });

  ["dragenter", "dragover"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
    })
  );
  dz.addEventListener("drop", (e) => {
    const file = e.dataTransfer && e.dataTransfer.files[0];
    if (file) uploadFile(file);
  });
}

function uploadFile(file) {
  const wrap = $("upload-progress");
  const bar = $("upload-bar");
  const status = $("upload-status");
  wrap.classList.remove("hidden");
  bar.style.width = "0%";
  status.textContent = `Uploading "${file.name}"...`;

  const form = new FormData();
  form.append("file", file);

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/jobs");
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) {
      const pct = Math.round((e.loaded / e.total) * 100);
      bar.style.width = pct + "%";
      status.textContent = `Uploading... ${pct}%`;
    }
  };
  xhr.onload = () => {
    wrap.classList.add("hidden");
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch (_) { /* not JSON */ }
    if (xhr.status >= 200 && xhr.status < 300) {
      noteServerHealth(true);
      toast("File received -- transcription started.", "green");
      startJob(body.id);
    } else if (xhr.status === 0) {
      noteServerHealth(false);
      toast(SERVER_DOWN_MSG, "red");
    } else {
      toast(body.detail || `Upload failed (HTTP ${xhr.status}). Please try again.`, "red");
    }
  };
  xhr.onerror = () => {
    wrap.classList.add("hidden");
    noteServerHealth(false);
    toast(SERVER_DOWN_MSG, "red");
  };
  xhr.send(form);
}

/* ---------------------------------------------------------------- jobs */
function startJob(jobId) {
  clearInterval(state.pollTimer);
  $("job-card").classList.remove("hidden");
  $("result-card").classList.add("hidden");
  $("job-error").classList.add("hidden");
  $("job-name").textContent = jobId;
  setBadge($("job-status"), "dot-blue", "Queued");
  $("job-bar").style.width = "2%";
  $("job-stage").textContent = "Waiting in queue...";
  state.jobPollFailures = 0;
  pollJob(jobId);
  state.pollTimer = setInterval(() => pollJob(jobId), 1200);
}

async function pollJob(jobId) {
  let job;
  try {
    job = await api(`/api/jobs/${jobId}`);
    state.jobPollFailures = 0;
  } catch (e) {
    state.jobPollFailures = (state.jobPollFailures || 0) + 1;
    if (state.jobPollFailures >= 5) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      $("job-stage").textContent = e.message;
    }
    return;
  }
  state.currentJob = job;
  $("job-name").textContent = job.filename || jobId;
  renderJobCard(job);

  if (job.status === "done" || job.status === "error") {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
    if (job.status === "done") {
      renderResult(job);
      toast("Transcription finished.", "green");
    }
    loadHistory();
  }
}

const STATUS_BADGES = {
  queued: ["dot-gray", "badge-gray", "Queued"],
  processing: ["dot-blue", "badge-blue", "Processing"],
  done: ["dot-green", "badge-green", "Done"],
  error: ["dot-red", "badge-red", "Error"],
};

function renderJobCard(job) {
  const [dot, cls, label] = STATUS_BADGES[job.status] || ["dot-gray", "badge-gray", job.status];
  setBadge($("job-status"), dot, label);
  $("job-status").className = `badge ${cls}`;
  $("job-bar").style.width = Math.max(2, Math.round(job.progress * 100)) + "%";
  const stageLabel = job.stage_label || job.stage;
  $("job-stage").textContent = job.stage_detail ? `${stageLabel} (${job.stage_detail})` : stageLabel;
  if (job.status === "error" && job.error) {
    $("job-error").textContent = job.error;
    $("job-error").classList.remove("hidden");
  }
}

/* --------------------------------------------------------------- result */
function renderResult(job) {
  $("result-card").classList.remove("hidden");

  const speed = job.process_sec > 0 && job.duration_sec
    ? (job.duration_sec / job.process_sec).toFixed(1)
    : "--";
  $("result-stats").innerHTML = `
    <div class="stat">Audio length: <b>${fmtDuration(job.duration_sec)}</b></div>
    <div class="stat">Processing time: <b>${fmtDuration(job.process_sec)}</b></div>
    <div class="stat">Speed: <b>${speed}x</b> real-time</div>
    <div class="stat">Windows: <b>${job.window_count ?? "--"}</b></div>
  `;

  renderNlmLine(job);

  state.lastText = job.preview || "";
  $("result-preview").textContent = state.lastText
    ? state.lastText + (job.preview.length >= 600 ? " ..." : "")
    : "(No speech was detected in this recording.)";

  const files = job.files || {};
  for (const [fmt, id] of [["txt", "dl-txt"], ["md", "dl-md"], ["srt", "dl-srt"], ["json", "dl-json"]]) {
    const el = $(id);
    if (files[fmt]) {
      el.href = files[fmt];
      el.classList.remove("hidden");
    } else {
      el.classList.add("hidden");
    }
  }
}

function renderNlmLine(job) {
  const el = $("nlm-line");
  const nlm = job.nlm || { state: "pending", message: "" };
  if (nlm.state === "ok") {
    el.className = "nlm-line nlm-ok";
    el.textContent = "Sent to NotebookLM. You can now build notes, summaries, and flashcards there.";
  } else if (nlm.state === "failed") {
    el.className = "nlm-line nlm-warn";
    el.textContent = (nlm.message || "Sending to NotebookLM failed.") +
      " Use the 'Send to NotebookLM' button to try again.";
  } else if (nlm.state === "skipped") {
    el.className = "nlm-line nlm-off";
    el.textContent = nlm.message || "Not sent to NotebookLM.";
  } else {
    el.className = "nlm-line nlm-off";
    el.textContent = "NotebookLM status: waiting...";
  }
}

/* -------------------------------------------------------------- actions */
function nlmConnected() {
  return !!(state.nlm && state.nlm.authenticated);
}

async function doPush() {
  const job = state.currentJob;
  if (!job) return;
  const btn = $("btn-nlm");
  btn.disabled = true;
  showActionMsg("Sending to NotebookLM...");
  try {
    const updated = await postJson(`/api/jobs/${job.id}/notebooklm`, {}, 300000);
    state.currentJob = updated;
    renderNlmLine(updated);
    if ((updated.nlm || {}).state === "ok") {
      toast("Sent to NotebookLM.", "green");
    } else {
      toast((updated.nlm || {}).message || "Sending to NotebookLM failed.", "red");
      await refreshNlmStatus();
      if (!nlmConnected()) openConnect();
    }
  } catch (e) {
    toast(e.message, "red");
  } finally {
    btn.disabled = false;
    hideActionMsg();
  }
}

async function doNotes() {
  const job = state.currentJob;
  if (!job) return;
  const btn = $("btn-notes");
  btn.disabled = true;
  showActionMsg("NotebookLM is writing your notes -- this can take a minute.");
  try {
    const res = await postJson(`/api/jobs/${job.id}/notes`, {}, 300000);
    toast("Notes generated and saved in NotebookLM.", "green");
    if (res.note) showActionMsg("Notes preview:\n\n" + res.note.slice(0, 800));
  } catch (e) {
    toast(e.message, "red");
    if (/not connected|logged in|auth/i.test(e.message)) {
      await refreshNlmStatus();
      if (!nlmConnected()) openConnect();
    }
  } finally {
    btn.disabled = false;
    hideActionMsg();
  }
}

function bindActions() {
  $("btn-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(state.lastText);
      toast("Text copied.", "green");
    } catch (e) {
      toast("Copy failed -- please select the text manually.", "red");
    }
  });

  $("btn-nlm").addEventListener("click", () => {
    if (!nlmConnected()) { openConnect(); return; }
    doPush();
  });

  $("btn-notes").addEventListener("click", () => {
    if (!nlmConnected()) { openConnect(); return; }
    doNotes();
  });
}

function showActionMsg(text) {
  const el = $("action-msg");
  el.textContent = text;
  el.classList.remove("hidden");
}
function hideActionMsg() {
  $("action-msg").classList.add("hidden");
}

/* -------------------------------------------------------------- history */
async function loadHistory() {
  let data;
  try {
    data = await api("/api/jobs?limit=20");
  } catch (e) {
    return;
  }
  const jobs = data.jobs || [];
  const card = $("history-card");
  const tbody = $("history-table").querySelector("tbody");
  tbody.innerHTML = "";
  if (!jobs.length) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  for (const job of jobs) {
    const [dot, cls, label] = STATUS_BADGES[job.status] || ["dot-gray", "badge-gray", job.status];
    const tr = document.createElement("tr");

    const tdFile = document.createElement("td");
    tdFile.className = "file-cell";
    tdFile.textContent = job.filename;
    tdFile.title = job.filename;

    const tdStatus = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "badge " + cls;
    const dotEl = document.createElement("span");
    dotEl.className = "dot " + dot;
    badge.appendChild(dotEl);
    badge.appendChild(document.createTextNode(" " + label));
    tdStatus.appendChild(badge);

    const tdDur = document.createElement("td");
    tdDur.textContent = fmtDuration(job.duration_sec);

    const tdTime = document.createElement("td");
    tdTime.textContent = fmtDateTime(job.created_at);

    const tdAction = document.createElement("td");
    const btn = document.createElement("button");
    btn.className = "link-btn";
    btn.type = "button";
    btn.textContent = "View";
    btn.addEventListener("click", () => openJob(job.id));
    tdAction.appendChild(btn);

    tr.append(tdFile, tdStatus, tdDur, tdTime, tdAction);
    tbody.appendChild(tr);
  }
}

async function openJob(jobId) {
  try {
    const job = await api(`/api/jobs/${jobId}`);
    state.currentJob = job;
    $("job-card").classList.remove("hidden");
    $("job-name").textContent = job.filename;
    renderJobCard(job);
    if (job.status === "done") renderResult(job);
    else $("result-card").classList.add("hidden");
    window.scrollTo({ top: 0, behavior: "smooth" });
  } catch (e) {
    toast(e.message, "red");
  }
}

/* ------------------------------------------------------------ bindings */
function bindModals() {
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.close));
  });
  document.querySelectorAll(".modal-overlay").forEach((overlay) => {
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) overlay.classList.add("hidden");
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      document.querySelectorAll(".modal-overlay").forEach((m) => m.classList.add("hidden"));
    }
  });

  $("nlm-badge").addEventListener("click", openSettings);
  $("btn-settings").addEventListener("click", openSettings);
  $("btn-privacy").addEventListener("click", () => openModal("privacy-modal"));

  // connect modal
  $("btn-connect-start").addEventListener("click", startConnect);
  $("btn-connect-later").addEventListener("click", declineConnect);
  $("btn-connect-cancel").addEventListener("click", cancelConnect);
  $("btn-connect-retry").addEventListener("click", () => showConnectPanel("connect-form"));

  // settings modal
  $("btn-nlm-test").addEventListener("click", testConnection);
  $("btn-nlm-connect").addEventListener("click", () => {
    closeModal("settings-modal");
    openConnect();
  });
  $("btn-nlm-disconnect").addEventListener("click", (e) => disconnectNlm(e.currentTarget));
  $("btn-notebooks-refresh").addEventListener("click", loadNotebooks);
  $("notebook-select").addEventListener("change", async (e) => {
    const nbId = e.target.value;
    try {
      await postJson("/api/notebooklm/use", { notebook_id: nbId });
      await refreshNlmStatus();
      toast(nbId ? "Notebook selected." : "Notebook selection cleared.", "green");
    } catch (err) {
      toast(err.message, "red");
    }
  });
  $("btn-notebook-create").addEventListener("click", async () => {
    const title = $("notebook-new-title").value.trim();
    if (!title) {
      toast("Please enter a notebook title.", "red");
      return;
    }
    try {
      const res = await postJson("/api/notebooklm/notebooks", { title });
      $("notebook-new-title").value = "";
      toast("Notebook created.", "green");
      await refreshNlmStatus();
      await loadNotebooks();
      $("notebook-select").value = res.notebook_id;
    } catch (e) {
      toast(e.message, "red");
    }
  });
  $("autosync-toggle").addEventListener("change", async (e) => {
    try {
      await postJson("/api/notebooklm/settings", { mode: e.target.checked ? "auto" : "off" });
      toast(e.target.checked ? "Automatic syncing enabled." : "Automatic syncing disabled.", "green");
    } catch (err) {
      toast(err.message, "red");
    }
    await refreshNlmStatus();
  });
}

/* ----------------------------------------------------------------- init */
async function init() {
  try {
    state.config = await api("/api/config");
    const exts = state.config.supported_extensions.join(", ");
    $("dz-hint").textContent =
      `Supported formats: ${exts} -- up to ${state.config.max_upload_mb} MB`;
  } catch (e) {
    $("dz-hint").textContent = "Could not load configuration.";
  }
  await refreshNlmStatus();
  // Resume watching a sign-in that is still running (e.g. the page was
  // reloaded mid-login) so its result is shown without starting a new one.
  if (state.nlm && state.nlm.login && state.nlm.login.state === "running") {
    showConnectPanel("connect-waiting");
    if (state.nlm.login.message) {
      $("connect-waiting-text").textContent = state.nlm.login.message;
    }
    startLoginPolling();
  }
  loadHistory();
  bindUpload();
  bindActions();
  bindModals();
  // Keep the connection badge fresh (sign-in may finish in the browser).
  setInterval(() => {
    if (!document.hidden) refreshNlmStatus();
  }, 15000);
}

init();