/* Nemo-Note student UI -- vanilla JS, no build step, works offline. */
"use strict";

const $ = (id) => document.getElementById(id);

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
  currentJob: null,
  pollTimer: null,
  lastText: "",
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
  if (id === "notes-modal") stopNotesPolling();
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

/* -------------------------------------------------------------- actions */
function bindActions() {
  $("btn-copy").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(state.lastText);
      toast("Text copied.", "green");
    } catch (e) {
      toast("Copy failed -- please select the text manually.", "red");
    }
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

/* -------------------------------------------------------- study notes -----
   Local structured study notes: transcript cleaning -> topic segmentation
   -> grounded notes, with an optional user-configured LLM. No external
   services; the raw transcript is never modified. Everything is
   built with textContent (never innerHTML with data) so transcript content
   can never inject markup. */
const SUPPLEMENTARY_LABEL =
  "Supplementary Explanation — Not explicitly stated in the lecture.";

const notesState = {
  jobId: null, status: null, notes: null,
  pollTimer: null, pollFails: 0, editing: false,
};

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

function notesTs(sec) {
  return sec === null || sec === undefined ? "?" : fmtDuration(sec);
}

function setNotesTab(name) {
  for (const t of ["view", "summary", "transcript"]) {
    $("notes-tab-" + t).classList.toggle("active", t === name);
    $("notes-pane-" + t).classList.toggle("hidden", t !== name);
  }
}

async function openStudyNotes() {
  const job = state.currentJob;
  if (!job || job.status !== "done") {
    toast("Finish a transcription first — study notes build on its transcript.", "red");
    return;
  }
  notesState.jobId = job.id;
  notesState.notes = null;
  notesState.editing = false;
  notesState.pollFails = 0;
  openModal("notes-modal");
  showNotesEdit(false);
  setNotesTab("view");
  $("notes-view").textContent = "";
  $("notes-summary").textContent = "";
  $("notes-hint").classList.add("hidden");
  renderNotesTranscriptTab(job);
  await refreshNotesStatus();
}

function renderNotesTranscriptTab(job) {
  const preview = $("notes-transcript-preview");
  const p = job.preview || "";
  preview.textContent = p ? p + (p.length >= 600 ? " ..." : "")
                          : "(No speech was detected in this recording.)";
  const box = $("notes-transcript-dls");
  box.innerHTML = "";
  const files = job.files || {};
  for (const [fmt, label] of [["txt", "Raw TXT"], ["md", "Raw Markdown"],
                              ["srt", "Raw SRT"], ["json", "Raw JSON"]]) {
    if (!files[fmt]) continue;
    const a = el("a", "btn btn-small", label);
    a.href = files[fmt];
    box.appendChild(a);
  }
}

function setNotesStatusLine(text) {
  const node = $("notes-status-line");
  node.textContent = text || "";
  node.classList.toggle("hidden", !text);
}

async function refreshNotesStatus() {
  if (!notesState.jobId) return;
  let s;
  try {
    s = await api(`/api/jobs/${notesState.jobId}/study-notes`);
    notesState.pollFails = 0;
  } catch (e) {
    notesState.pollFails = (notesState.pollFails || 0) + 1;
    if (notesState.pollFails >= 5) {
      stopNotesPolling();
      setNotesStatusLine("Lost contact with the local server: " + e.message);
    }
    return;
  }
  notesState.status = s;
  const st = s.notes_status;
  if (st === "queued") {
    setNotesStatusLine("Study notes are queued…");
    scheduleNotesPoll();
    return;
  }
  if (st === "running") {
    setNotesStatusLine("Generating study notes on your computer… long lectures can take a moment.");
    scheduleNotesPoll();
    return;
  }
  stopNotesPolling();
  if (st === "error") {
    setNotesStatusLine("Study notes failed: " + (s.notes_error || "unknown error"));
    showNotesActions(false, "Try again", false);
    return;
  }
  if (st === "done" && s.has_notes) {
    try {
      notesState.notes = await api(
        `/api/jobs/${notesState.jobId}/study-notes/download?format=json`, {}, 30000
      );
    } catch (e) {
      setNotesStatusLine("Notes were generated but could not be loaded: " + e.message);
      showNotesActions(false, "Regenerate study notes", false);
      return;
    }
    renderNotesAll();
    const mode = s.notes_mode === "llm-enhanced" ? "LLM-enhanced" : "Basic (deterministic)";
    setNotesStatusLine(
      (s.has_edited ? "Notes ready — edited version in use" : "Notes ready") + " · " + mode
    );
    $("notes-hint").classList.add("hidden");
    showNotesActions(true, "Regenerate study notes", true);
  } else {
    setNotesStatusLine("");
    $("notes-hint").textContent = s.llm_configured
      ? "An LLM provider is configured (NOTES_LLM_* in .env): generation is enriched by it and falls back to Basic notes if the provider fails."
      : "Basic notes are deterministic and fully offline — no account, no internet. Optional: configure a local/cloud LLM via NOTES_LLM_* in .env to enrich explanations and questions.";
    $("notes-hint").classList.remove("hidden");
    showNotesActions(true, "Generate study notes", false);
  }
}

function scheduleNotesPoll() {
  stopNotesPolling();
  notesState.pollTimer = setTimeout(refreshNotesStatus, 2000);
}
function stopNotesPolling() {
  if (notesState.pollTimer) {
    clearTimeout(notesState.pollTimer);
    notesState.pollTimer = null;
  }
}

function showNotesActions(generate, label, downloads) {
  const btn = $("btn-notes-generate");
  btn.classList.toggle("hidden", !generate || notesState.editing);
  if (label) btn.textContent = label;
  btn.disabled = notesState.editing;
  for (const id of ["btn-notes-md", "btn-notes-pdf", "btn-notes-json", "btn-notes-edit"]) {
    $(id).classList.toggle("hidden", !downloads || notesState.editing);
  }
  if (downloads && notesState.jobId) {
    const base = `/api/jobs/${notesState.jobId}/study-notes/download?format=`;
    $("btn-notes-md").href = base + "md";
    $("btn-notes-pdf").href = base + "html";
    $("btn-notes-json").href = base + "json";
    $("btn-notes-pdf").title =
      "Opens a print-ready page: Print → Save as PDF. In the print dialog, uncheck 'Headers and footers' to keep the page URL out of the PDF.";
  }
}

async function onGenerateNotes() {
  const s = notesState.status || {};
  if (s.has_edited &&
      !confirm("Regenerating replaces the generated notes and discards your edited version. Continue?")) {
    return;
  }
  const btn = $("btn-notes-generate");
  btn.disabled = true;
  try {
    await postJson(`/api/jobs/${notesState.jobId}/study-notes`, { basic: false }, 30000);
    setNotesStatusLine("Starting study-notes generation…");
    await refreshNotesStatus();
  } catch (e) {
    toast(e.message, "red");
  } finally {
    btn.disabled = false;
  }
}

function renderNotesAll() {
  if (!notesState.notes) return;
  renderNotesView(notesState.notes);
  renderNotesSummary(notesState.notes);
}

function renderNotesView(notes) {
  const root = $("notes-view");
  root.innerHTML = "";
  const L = notes.lecture || {};
  root.appendChild(el("h4", "notes-lecture-title", L.title || "Lecture"));
  const meta = [];
  if (L.course) meta.push("Course: " + L.course);
  if (L.session_number) meta.push("Session: " + L.session_number);
  if (L.duration_seconds) meta.push("Duration: " + fmtDuration(L.duration_seconds));
  meta.push("Generated: " + String(L.created_at || "").slice(0, 16).replace("T", " "));
  root.appendChild(el("p", "notes-meta", meta.join(" · ")));
  if (notes.introduction) {
    root.appendChild(el("h5", null, "Introduction"));
    root.appendChild(el("p", null, notes.introduction));
  }
  if ((notes.learning_objectives || []).length) {
    root.appendChild(el("h5", null, "Learning objectives"));
    const ul = el("ul");
    for (const o of notes.learning_objectives) ul.appendChild(el("li", null, o));
    root.appendChild(ul);
  }
  root.appendChild(el("h5", null, "Main topics"));
  const topics = notes.topics || [];
  if (!topics.length) {
    root.appendChild(el("p", "notes-meta", "No topics were detected in this transcript."));
  }
  for (const topic of topics) {
    root.appendChild(renderNotesLeaf(topic, true));
    for (const sub of topic.subtopics || []) root.appendChild(renderNotesLeaf(sub, false));
  }
}

function renderNotesLeaf(leaf, isTopic) {
  const wrap = el("div", isTopic ? "notes-topic" : "notes-subtopic");
  const head = el("div", "notes-leaf-head");
  head.appendChild(el("span", "notes-leaf-title", leaf.title || "(untitled)"));
  head.appendChild(el("span", "ts",
    ` [${notesTs(leaf.start_timestamp)} – ${notesTs(leaf.end_timestamp)}]`));
  wrap.appendChild(head);
  if (leaf.explanation) {
    for (const para of String(leaf.explanation).split(/\n\s*\n/)) {
      if (para.trim()) wrap.appendChild(el("p", null, para));
    }
  }
  appendItemGroup(wrap, "Definitions", leaf.definitions);
  appendItemGroup(wrap, "Key points", leaf.key_points);
  appendItemGroup(wrap, "Examples from the lecture", leaf.examples);
  appendFormulaGroup(wrap, "Formulas & equations", leaf.formulas);
  appendNoteGroup(wrap, "Important notes", leaf.important_notes);
  return wrap;
}

function noteItemText(item) {
  if (typeof item === "string") return item;
  return (item && item.text) || "";
}

function noteFlags(item) {
  if (typeof item !== "object" || item === null) return [];
  const flags = [];
  if (item.at !== null && item.at !== undefined) flags.push(notesTs(item.at));
  if (item.uncertain) flags.push("unclear in the source recording");
  return flags;
}

function appendSupplementary(li, item) {
  if (typeof item === "object" && item !== null && item.supplementary) {
    li.appendChild(el("span", "supp-label", " [" + SUPPLEMENTARY_LABEL + "]"));
  }
}

function appendItemGroup(wrap, label, items) {
  if (!items || !items.length) return;
  wrap.appendChild(el("p", "notes-group-label", label));
  const ul = el("ul");
  for (const item of items) {
    const li = el("li");
    li.appendChild(el("span", null, noteItemText(item)));
    appendSupplementary(li, item);
    const flags = noteFlags(item);
    if (flags.length) li.appendChild(el("span", "ts", " [" + flags.join(" · ") + "]"));
    ul.appendChild(li);
  }
  wrap.appendChild(ul);
}

function appendFormulaGroup(wrap, label, items) {
  if (!items || !items.length) return;
  wrap.appendChild(el("p", "notes-group-label", label));
  for (const item of items) {
    wrap.appendChild(el("pre", "notes-formula", noteItemText(item)));
    const flags = noteFlags(item);
    const extra = flags.length ? flags.join(" · ") : "";
    const supp = typeof item === "object" && item !== null && item.supplementary;
    if (extra || supp) {
      const p = el("p", "ts", extra);
      appendSupplementary(p, item);
      wrap.appendChild(p);
    }
  }
}

function appendNoteGroup(wrap, label, items) {
  if (!items || !items.length) return;
  wrap.appendChild(el("p", "notes-group-label", label));
  const ul = el("ul");
  for (const item of items) {
    const li = el("li");
    const type = typeof item === "object" && item !== null ? item.type : "";
    if (type) li.appendChild(el("span", "notes-note-tag", "[" + type + "] "));
    li.appendChild(el("span", null, noteItemText(item)));
    appendSupplementary(li, item);
    const flags = noteFlags(item);
    if (flags.length) li.appendChild(el("span", "ts", " [" + flags.join(" · ") + "]"));
    ul.appendChild(li);
  }
  wrap.appendChild(ul);
}

function renderNotesSummary(notes) {
  const root = $("notes-summary");
  root.innerHTML = "";
  root.appendChild(el("h4", null, "Summary"));
  root.appendChild(el("p", null, notes.summary || "(No summary yet.)"));
  if ((notes.learning_objectives || []).length) {
    root.appendChild(el("h5", null, "Learning objectives"));
    const ul = el("ul");
    for (const o of notes.learning_objectives) ul.appendChild(el("li", null, o));
    root.appendChild(ul);
  }
  root.appendChild(el("h5", null, "Main concepts"));
  const ul = el("ul");
  for (const topic of notes.topics || []) {
    const li = el("li");
    li.appendChild(el("span", null, topic.title || "(untitled)"));
    li.appendChild(el("span", "ts",
      ` [${notesTs(topic.start_timestamp)} – ${notesTs(topic.end_timestamp)}]`));
    ul.appendChild(li);
  }
  root.appendChild(ul);
  if ((notes.review_questions || []).length) {
    root.appendChild(el("h5", null, "Review questions"));
    const ol = el("ol");
    for (const q of notes.review_questions) {
      const li = el("li");
      li.appendChild(el("span", "notes-note-tag", "[" + (q.type || "concept") + "] "));
      li.appendChild(el("span", null, q.question || ""));
      ol.appendChild(li);
    }
    root.appendChild(ol);
  }
}

/* ---- notes editing (JSON is the source of truth for every export) ---- */
function showNotesEdit(on) {
  notesState.editing = on;
  for (const t of ["view", "summary", "transcript"]) {
    $("notes-tab-" + t).disabled = on;
    if (on) $("notes-pane-" + t).classList.add("hidden");
  }
  $("notes-pane-edit").classList.toggle("hidden", !on);
  $("btn-notes-save-edit").classList.toggle("hidden", !on);
  $("btn-notes-cancel-edit").classList.toggle("hidden", !on);
  if (!on) setNotesTab("view");
  const s = notesState.status || {};
  showNotesActions(
    true,
    s.has_notes ? "Regenerate study notes" : "Generate study notes",
    !!s.has_notes
  );
}

function enterNotesEdit() {
  if (!notesState.notes) return;
  $("notes-edit-text").value = JSON.stringify(notesState.notes, null, 2);
  $("notes-edit-error").classList.add("hidden");
  showNotesEdit(true);
}

async function saveNotesEdit() {
  const errEl = $("notes-edit-error");
  errEl.classList.add("hidden");
  let parsed;
  try {
    parsed = JSON.parse($("notes-edit-text").value);
  } catch (e) {
    errEl.textContent = "Invalid JSON: " + e.message;
    errEl.classList.remove("hidden");
    return;
  }
  const btn = $("btn-notes-save-edit");
  btn.disabled = true;
  try {
    await api(`/api/jobs/${notesState.jobId}/study-notes/edited`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ notes: parsed }),
    }, 30000);
    toast("Edited notes saved.", "green");
    showNotesEdit(false);
    await refreshNotesStatus();
  } catch (e) {
    errEl.textContent = e.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
  }
}

function bindStudyNotes() {
  $("btn-study-notes").addEventListener("click", openStudyNotes);
  $("notes-tab-view").addEventListener("click", () => setNotesTab("view"));
  $("notes-tab-summary").addEventListener("click", () => setNotesTab("summary"));
  $("notes-tab-transcript").addEventListener("click", () => setNotesTab("transcript"));
  $("btn-notes-generate").addEventListener("click", onGenerateNotes);
  $("btn-notes-edit").addEventListener("click", enterNotesEdit);
  $("btn-notes-save-edit").addEventListener("click", saveNotesEdit);
  $("btn-notes-cancel-edit").addEventListener("click", () => showNotesEdit(false));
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

  $("btn-privacy").addEventListener("click", () => openModal("privacy-modal"));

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
  loadHistory();
  bindUpload();
  bindActions();
  bindModals();
  bindStudyNotes();
}

init();