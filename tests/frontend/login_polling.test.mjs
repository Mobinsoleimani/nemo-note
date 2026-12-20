/* Functional test for the Nemo-Note login-polling logic in app/static/app.js.
 *
 * Runs the real app.js inside a vm sandbox with a minimal DOM/fetch/timers
 * stub — no browser and no server needed. Driven by
 * tests/test_frontend_polling.py (which skips this file when node is absent).
 *
 * Run manually:  node tests/frontend/login_polling.test.mjs
 *
 * Covers:
 *   1. bounded exponential backoff on poll failures (2s→4s→8s→16s→30s cap),
 *   2. polling never stops permanently on transient errors (the old code
 *      stopped after 3 failures),
 *   3. recovery: a successful poll resets the backoff to the base delay,
 *   4. terminal states (success/failed) stop polling and render the result,
 *   5. page-reload resume: init() restarts polling when a login is running.
 */
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import path from "node:path";
import vm from "node:vm";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const appJsPath = path.resolve(here, "..", "..", "app", "static", "app.js");
const appJs = readFileSync(appJsPath, "utf8");

/* ------------------------------------------------------------------ stubs */
function makeElement(id) {
  const el = {
    id,
    textContent: "",
    className: "",
    innerHTML: "",
    value: "",
    title: "",
    type: "",
    disabled: false,
    hidden: false,
    style: {},
    dataset: {},
    _t: null,
    classList: {
      _set: new Set(),
      add(...cs) { cs.forEach((c) => this._set.add(c)); },
      remove(...cs) { cs.forEach((c) => this._set.delete(c)); },
      toggle(c, force) {
        if (force === undefined) {
          this._set.has(c) ? this._set.delete(c) : this._set.add(c);
        } else if (force) { this._set.add(c); } else { this._set.delete(c); }
      },
      contains(c) { return this._set.has(c); },
    },
    addEventListener() {},
    appendChild() {},
    append() {},
    querySelector() { return makeElement(id + ">sub"); },
  };
  return el;
}

function makeSandbox(routes) {
  const elements = new Map();
  const document = {
    hidden: false,
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, makeElement(id));
      return elements.get(id);
    },
    createElement(tag) { return makeElement("<" + tag + ">"); },
    createTextNode(text) { return { textContent: text }; },
    querySelectorAll() { return []; },
    addEventListener() {},
  };

  const timers = [];
  let nextTimerId = 1;
  const sandbox = {
    console,
    document,
    elements,
    timers,
    routes,
    fetchCalls: [],
    AbortController: class {
      constructor() { this.signal = {}; }
      abort() {}
    },
    fetch: async (url, opts) => {
      sandbox.fetchCalls.push(String(url));
      for (const [prefix, handler] of Object.entries(sandbox.routes)) {
        if (String(url).startsWith(prefix)) return handler(opts);
      }
      throw new Error("unexpected fetch: " + String(url));
    },
    setTimeout: (fn, ms) => {
      const t = { fn, ms, id: nextTimerId++, cleared: false };
      timers.push(t);
      return t.id;
    },
    clearTimeout: (id) => {
      const t = timers.find((x) => x.id === id);
      if (t) t.cleared = true;
    },
    setInterval: () => 10 ** 9,   // the 15s badge refresh; never fires in-test
    clearInterval: () => {},
  };
  return vm.createContext(sandbox);
}

function jsonResponse(obj) {
  return {
    ok: true,
    status: 200,
    headers: { get: (h) => (String(h).toLowerCase() === "content-type" ? "application/json" : null) },
    json: async () => obj,
  };
}

function livePollTimers(sandbox) {
  return sandbox.timers.filter((t) => !t.cleared && t.fn === sandbox.pollLogin);
}

const CONFIG = {
  max_upload_mb: 500,
  supported_extensions: ["wav", "mp3"],
  window_seconds: 45,
  threads: 4,
  notebooklm_mode: "auto",
};

/* ---------------------------------------------------------------- scenarios */
async function loadApp(routes) {
  const sandbox = makeSandbox({
    "/api/config": () => jsonResponse(CONFIG),
    "/api/jobs": () => jsonResponse({ jobs: [] }),
    "/api/notebooklm/status": () => jsonResponse({
      cli_found: true, authenticated: false, account: null, detail: "",
      mode: "auto", login: { state: "idle", message: "" },
    }),
    "/api/notebooklm/login/status": routes.loginStatus,
    ...routes.extra,
  });
  vm.runInNewContext(appJs, sandbox, { filename: "app.js" });
  await sleep(30); // let init()'s await chain settle
  return sandbox;
}

async function scenarioBackoffAndRecovery() {
  let mode = "fail";
  const sandbox = await loadApp({
    loginStatus: () => {
      if (mode === "fail") throw new Error("server unreachable");
      return jsonResponse({ ok: true, login: { state: mode, message: "" } });
    },
  });

  // Start polling manually (as startConnect would after a successful POST).
  sandbox.startLoginPolling();
  const first = livePollTimers(sandbox).at(-1);
  assert.ok(first, "startLoginPolling must schedule a poll");
  assert.equal(first.ms, 2000, "first poll delay must be the 2s base");

  // Transient failures: bounded exponential backoff, never a permanent stop.
  const expected = [2000, 4000, 8000, 16000, 30000, 30000];
  for (let i = 0; i < expected.length; i++) {
    await sandbox.pollLogin();
    const t = livePollTimers(sandbox).at(-1);
    assert.ok(t, `polling stopped permanently after failure ${i + 1} (regression!)`);
    assert.equal(t.ms, expected[i], `backoff delay ${i + 1}`);
  }

  // Recovery: a successful poll resets to the base delay.
  mode = "running";
  await sandbox.pollLogin();
  const recovered = livePollTimers(sandbox).at(-1);
  assert.ok(recovered, "polling must continue while login is running");
  assert.equal(recovered.ms, 2000, "backoff must reset after a successful poll");

  // Terminal state: polling stops scheduling and the result is rendered.
  // (Count-based: earlier manual pollLogin() calls left phantom timers in
  // the harness; what matters is that no NEW poll is scheduled.)
  const beforeTerminal = livePollTimers(sandbox).length;
  mode = "success";
  await sandbox.pollLogin();
  assert.equal(livePollTimers(sandbox).length, beforeTerminal,
    "terminal state must not schedule further polls");
  const resultText = sandbox.document.getElementById("connect-result-text").textContent;
  assert.match(resultText, /connected/i, "success must be shown to the student");

  // A failed login is distinguished from a running one.
  mode = "failed";
  const beforeFailed = livePollTimers(sandbox).length;
  await sandbox.pollLogin();
  assert.equal(livePollTimers(sandbox).length, beforeFailed,
    "failed state must not schedule further polls");
  const failText = sandbox.document.getElementById("connect-result-text").textContent;
  assert.match(failText, /retry/i, "failed login must offer a retry path");
  console.log("  [ok] backoff, recovery, terminal states");
}

async function scenarioResumeAfterReload() {
  // Page reload while a sign-in is running: init() must resume polling.
  const sandbox = await loadApp({
    loginStatus: () => jsonResponse({
      ok: true,
      login: { state: "running", message: "A browser window was opened — complete the Google sign-in there." },
    }),
    extra: {
      "/api/notebooklm/status": () => jsonResponse({
        cli_found: true, authenticated: false, account: null, detail: "",
        mode: "auto", login: { state: "running", message: "signing in" },
      }),
    },
  });
  const timers = livePollTimers(sandbox);
  assert.ok(timers.length >= 1, "init() must resume polling when a login is running");
  assert.equal(timers.at(-1).ms, 2000);
  const waiting = sandbox.document.getElementById("connect-waiting");
  assert.ok(!waiting.classList.contains("hidden"), "waiting panel must be shown on resume");
  console.log("  [ok] resume after page reload");
}

async function scenarioOpenConnectWhileRunning() {
  // Clicking "Connect account" while a login is running must NOT start a
  // second attempt; it shows the waiting panel instead.
  const sandbox = await loadApp({
    loginStatus: () => jsonResponse({ ok: true, login: { state: "running", message: "" } }),
    extra: {
      "/api/notebooklm/status": () => jsonResponse({
        cli_found: true, authenticated: false, account: null, detail: "",
        mode: "auto", login: { state: "running", message: "" },
      }),
    },
  });
  // state is a script-scoped const; populate it through the real API path.
  await sandbox.refreshNlmStatus();
  sandbox.openConnect();
  const form = sandbox.document.getElementById("connect-form");
  const waiting = sandbox.document.getElementById("connect-waiting");
  assert.ok(form.classList.contains("hidden"), "form must not be shown while running");
  assert.ok(!waiting.classList.contains("hidden"), "waiting panel must be shown while running");
  console.log("  [ok] duplicate-attempt prevention (openConnect while running)");
}

/* -------------------------------------------------------------------- main */
(async () => {
  await scenarioBackoffAndRecovery();
  await scenarioResumeAfterReload();
  await scenarioOpenConnectWhileRunning();
  console.log("frontend login-polling tests: all passed");
})().catch((err) => {
  console.error("frontend login-polling tests FAILED:", err);
  process.exitCode = 1;
});
