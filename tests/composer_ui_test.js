/* Run with node tests/composer_ui_test.js. No browser or engine required.
   The shared prompt box (Composer in app.js) against the fake DOM: its
   markup, key contract, "@" list, pasted/dropped/attached files becoming
   marker lines, sent-message recall, value replacement, host gating and
   what leaving the box releases. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const { FakeDocument, FakeElement, FakeEvent, fakeUploads, fire } = require("./fake_dom.js");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  if (start < 0 || end < 0) throw new Error("slice not found: " + from);
  return source.slice(start, end);
};

const document = new FakeDocument();
const calls = { api: [], fetch: [], toasts: [], vncWizard: [] };
/* the spelling switches are exercised in spellcheck_ui_test.js; this
   check runs with them off, as a box that was told to stay quiet */
const storage = new Map([["puppy.spellcheck", "0"]]);
let reviewDialog;
let blobs = 0;
let controlHold = null;
let controlFailure = "";
let historyRead = null;
let sessionCatalog = null;
let loopFailure = null, loopHold = null;
const enginePayloadListeners = new Set();
const loopOptions = values => values.map(value => ({ value, label: value || 'Engine default' }));
const loopEngine = key => ({ key, label: key, model_catalog_loaded: true,
  allow_custom_model: false, dynamic_model_options: true,
  model_options: [{ value: '', label: 'Engine default', effort_options: loopOptions(['']) },
    { value: 'precise', label: 'Precise', effort_options: loopOptions(['', 'high']) },
    { value: 'quick', label: 'Quick', effort_options: loopOptions(['', 'low']) }],
  session_defaults: { model: 'quick', effort: 'low', permission_mode: 'safe' } });
let storedEvents = [];
/* a small folder tree for "./" and "../", answered the way the node's /api/fs
   answers: the normalized path, its parent, its subfolders (hidden ones only
   with hidden=1), and a non-folder listed as its parent filtered by name */
const folderTree = {
  "/": [".cache", "home", "srv"], "/home": ["mira"], "/home/mira": ["harbor", "notes"],
  "/home/mira/harbor": [".git", "api", "apps", "docs", "web"], "/home/mira/harbor/docs": ["api", "guides"],
  "/home/mira/harbor/docs/api": [], "/srv": ["app"], "/srv/app": ["lib"], "/data/proj": ["src"],
};
const folderFiles = new Set(["/home/mira/harbor/readme.md"]);
const folderReads = [];
let folderHold = null;
const normalizeFolder = raw => {
  const stack = [];
  for (const part of raw.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") stack.pop(); else stack.push(part);
  }
  return "/" + stack.join("/");
};
async function folderAnswer(bid, route) {
  const query = new URLSearchParams(route.split("?")[1]);
  folderReads.push({ bid, path: query.get("path"), hidden: query.get("hidden") });
  if (folderHold) await folderHold;
  const path = normalizeFolder(query.get("path"));
  const parent = path === "/" ? null : normalizeFolder(path + "/..");
  if (folderFiles.has(path)) {
    const name = path.split("/").pop();
    return { path: parent, parent: null, dirs: folderTree[parent].filter(d => d.startsWith(name)), filter: name };
  }
  if (!folderTree[path]) throw new Error("not a directory");
  const dirs = folderTree[path].filter(d => query.get("hidden") === "1" || !d.startsWith("."));
  return { path, parent, dirs, filter: "" };
}
const promptEvent = (seq, text) => ({ seq, kind: "user", data: { text } });
function historyPage(route) {
  const query = new URLSearchParams(route.split("?")[1]);
  const before = Number(query.get("before_seq")) || Infinity;
  const kinds = query.getAll("kind");
  return { events: storedEvents.filter(e => e.seq < before && (!kinds.length || kinds.includes(e.kind)))
    .slice(-Number(query.get("limit"))) };
}
const state = {
  backends: [], tabs: [], engCache: {}, engines: [], views: {}, active: "",
  remoteBrowserStatus: {}, remoteUploadSettings: {}, terminalInstances: { 0: [{ id: "T1T1", session_id: 10 }] },
  vncInstances: { 0: [{ id: "V9V9", host: "192.168.1.10", port: 5901, label: "Kiosk" },
                      { id: "R1R1", protocol: "rdp", host: "desk.example", port: 3389,
                        label: "" }] },
  browserStatus: { enabled: true, instances: [
    { id: "AB12", session_id: 10, running: true }, { id: "CD34", session_id: 11, running: true }] },
  uploadSettings: { enabled: true, max_file_size_mb: 32, max_file_size_bytes: 32 * 1024 * 1024 },
};
const icon = () => document.createElement("svg");
const context = vm.createContext({
  document, window: { CSS: { supports: () => true } }, CSS: { supports: () => true },
  Event: FakeEvent, console,
  URL: { createObjectURL: () => "blob:fake-" + (++blobs), revokeObjectURL: () => {} },
  AbortController, setTimeout, clearTimeout, getComputedStyle: () => ({}),
  XMLHttpRequest: fakeUploads(upload => calls.fetch.push(upload)),
  api: async (bid, route, options = {}) => {
    calls.api.push({ bid, route, ...options });
    if (route.endsWith('/loop')) {
      if (loopHold) await loopHold;
      if (loopFailure) throw loopFailure;
      return { queued: false, iterations: options.body.iterations };
    }
    if (route.startsWith("fs?")) return await folderAnswer(bid, route);
    if (route === "session-links/catalog") return await sessionCatalog;
    if (/\/events\?/.test(route))
      return historyRead ? historyRead(bid, route, options) : historyPage(route);
    if (controlHold && /\/(ask|steer)$/.test(route)) await controlHold;
    if (controlFailure && /\/(ask|steer)$/.test(route)) throw new Error(controlFailure);
    return {};
  },
  backendSupportsSessionControlSocket: () => false,
  backendSupportsActiveSteering: () => true,
  remoteStoppingMessage: () => "",
  newDraftClientId: () => "control-test", TOAST_LONG: 7000,
  apiPath: (bid, route) => (bid ? `/api/b/${bid}/` : "/api/") + route,
  toast: (text, level) => calls.toasts.push({ text, level }),
  state,
  esc: text => String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"),
  fmtBytes: value => value + " B",
  plusIcon: icon, xIcon: icon, attachmentFileIcon: icon, globeIcon: icon, terminalIcon: icon,
  choiceSvg: icon, refreshIcon: icon, queueEditIcon: icon, toolsIcon: icon,
  uploadSettingsFor: bid => bid ? state.remoteUploadSettings[bid] || null : state.uploadSettings,
  rememberUploadSettings: () => null,
  backendSupportsFileUploads: () => true,
  backendConnectionAllowed: () => true,
  nodeStateStreamActive: () => true,
  WebSocket: { OPEN: 1 },
  lsGet: key => storage.has(key) ? storage.get(key) : null,
  lsSet: (key, value) => storage.set(key, value), lsDel: key => storage.delete(key),
  modal: (html, className, reopen) => {
    const m = document.createElement("div"); m.innerHTML = html; document.body.appendChild(m);
    const listeners = [];
    reviewDialog = { m, reopen, close() { m.remove(); listeners.forEach(fn => fn()); }, onClose: fn => listeners.push(fn) };
    return reviewDialog;
  },
  modalSubjectHtml: text => `<p class="modal-subject">${text}</p>`,
  nodeHasCapability: (bid, cap) => !bid || !!state.backends.find(b => b.id === bid && b.capabilities.includes(cap)),
  sessionViewFor: () => ({ status: "idle", queued: [] }),
  enginePayloadListeners, ENGINE_POLL_TIMEOUT: 60000,
  refreshChoiceSelect() {}, enhanceChoiceSelect() {},
  browserEnabledFor: () => true,
  vncEnabledFor: () => true,
  rdpEnabledFor: () => true,
  vncInstancesFor: bid => state.vncInstances[bid] || null,
  vncTargetLabel: tab => tab.vncLabel || tab.vncHost || "",
  vncIcon: icon,
  modalVncShortcut: (bid, screens, onInsert, current, protocol) => {
    calls.vncWizard.push({ bid, screens, onInsert, current, protocol });
    onInsert(protocol === "rdp" ? "@RDP desk.example CORP\\alice secret" :
      "@VNC 192.168.1.20:5900 secret");
  },
  backendHasCapability: (backend, capability) => !!backend && backend.capabilities.includes(capability),
  spawnExecFor: () => false,
  sessionsFor: () => [], tasksIcon: icon, applyWhenDoneIcon: icon, sessionWorkspace: () => null,
  folderIcon: icon, parentDirIcon: icon, linkForSession: () => null,
  linkifyInto: (node, text) => { node.appendChild(document.createTextNode(text)); return node; },
  findSessionMeta: (bid, sid) => ({ name: "Session " + sid, engine: 'first', model: 'precise', effort: 'high' }),
  backendName: bid => bid ? "node " + bid : "this node",
  browserInstancesFor: () => true, terminalInstancesFor: () => true,
  uploadPreviewUrl: () => "",
  rememberEnginePayload: (bid, data) => {
    if (bid) state.engCache[bid] = data.engines; else state.engines = data.engines;
    for (const listener of enginePayloadListeners) listener(bid, data.engines);
  },
});
vm.runInContext([
  between("const el = ", "/* Close buttons"),
  between("function userMessageReuseButton", "function userMessageCopyButton"),
  between("const MENTION_MODEL", "/* ================= tooltips ================= */"),
  between("const CARET_MIRROR_STYLES", "/* ctrl+j ->"),
  between("const MENTION_QUERY_MAX", "/* ================= Composer ================="),
  between("/* ================= Composer =================", "/* ================= SessionView ================="),
  between("/* A session's working folder is gone on its node", "/* Confirm copy:"),
  between("const ATTACHMENT_PREVIEW_TYPES", "/* Resolve the configuration at the queue tail"),
  between("const DRAFT_JOURNAL_VERSION", "function snapshotBrowserState"),
  between("class SharedDraft {", "class SessionView {"),
  between("class SessionView {", "/* ================= TermView"),
  between("const SCREEN_PROTOCOLS", "function vncTabTitle("),
  between("function shortcutWord(", "function modalVncShortcut("),
  between("const LOOP_MAX_ITERATIONS", "/* The review sheet:"),
  between("function engineStatusText(", "const headWord ="),
  between("function effectiveQueuedConfig(", "/* One workspace tab"),
  between("const TASK_STATES", "/* The one line the Tasks sheet gives"),
].join("\n"), context);
const { Composer, composerBoxHtml, SessionView, SharedDraft, composerFolderContext, folderParentPath,
        folderMatches } = vm.runInContext(
  "({ Composer, composerBoxHtml, SessionView, SharedDraft, composerFolderContext, folderParentPath, " +
  "folderMatches })", context);

function makeBox(host = {}, options = {}) {
  const wrap = document.createElement("div");
  wrap.innerHTML = composerBoxHtml({ placeholder: "Type…", ...options });
  document.body.appendChild(wrap);
  const box = wrap.querySelector(".composer-box");
  const events = { submit: 0, edited: 0, updated: 0 };
  const composer = new Composer(box, { bid: 0, sid: 10, promptHistory: true,
    submit: () => events.submit++, edited: () => events.edited++, updated: () => events.updated++, ...host });
  return { wrap, box, composer, events, ta: composer.ta };
}
const key = (ta, name, init = {}) => fire(ta, "keydown", { key: name, ...init });
const type = (ta, text) => { ta.value = text; ta.selectionStart = ta.selectionEnd = text.length; fire(ta, "input"); };
const image = { name: "shot.png", size: 5, type: "image/png" };
const paste = (ta, file = image) => fire(ta, "paste", { clipboardData: { items: [{ kind: "file", getAsFile: () => file }] } });
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
/* the node's answer to one upload: an id in its own shape, the stored path */
function completeUpload(entry, over = {}) {
  const id = "17000000000" + String(calls.fetch.indexOf(entry)).padStart(2, "0") + "-a1b2c3d4e5";
  const name = decodeURIComponent(entry.init.headers["X-Puppy-Filename"]);
  entry.resolve({ ok: true, status: 200, json: async () => ({ ok: true, upload_id: id,
    path: `/srv/data/uploads/10/${id}/${name}`, name, size: 5,
    content_type: entry.init.headers["Content-Type"], ...over }) });
  return id;
}
const deletes = from => calls.api.slice(from).filter(c => c.method === "DELETE").map(c => c.route);

(async () => {
  // Only a fresh read for this opening may supply a tool's options.
  {
    const reads = [], picks = [];
    context.openChoiceMenu = (_anchor, spec) => ({
      ...spec, isConnected: true, sync() { this.opts = spec.live().opts; },
    });
    const { composer, wrap } = makeBox({
      pendingTools: () => ({ label: "Cached", disabled: true }),
      tools: item => ({ opts: item ? [item] : [] }),
      readTools: () => new Promise(resolve => reads.push(resolve)),
      runTool: (value, item) => picks.push([value, item]),
    });
    const open = () => composer.showTools(composer.toolsButton);
    const old = open();
    assert.equal(old.opts[0].disabled, true);
    old.isConnected = false;
    const current = open();
    reads.shift()({ label: "Old" });
    await settle();
    assert.equal(current.opts[0].label, "Cached");
    const fresh = { label: "Fresh", maximum: 700000 };
    reads.shift()(fresh);
    await settle();
    assert.equal(current.opts[0], fresh);
    current.onPick("tool");
    assert.deepEqual(picks, [["tool", fresh]]);
    const unavailable = open();
    reads.shift()(null);
    await settle();
    assert.equal(unavailable.opts.length, 0);
    composer.destroy();
    wrap.remove();
    delete context.openChoiceMenu;
  }

  // Enter choices belong to the shared box; action clicks stay independent.
  {
    let steered = 0, queued = 0;
    const actions = '<button data-enter-action="steer">Steer</button>' +
      '<button data-enter-action="queue">Queue</button>';
    const host = { enterActions: { steer: () => steered++, queue: () => queued++ } };
    const a = makeBox(host, { actions }), b = makeBox(host, { actions });
    const [steer, queue] = a.composer.enterActions;
    assert.equal(queue.input.checked, true);
    assert.equal(steer.input.checked, false);
    assert.equal(steer.button.contains(steer.input), false, "no nested interactive controls");
    key(a.ta, "Enter");
    assert.equal(queued, 1);
    fire(steer.input, "change");
    assert.equal(steered, 0, "choosing never sends");
    assert.equal(steer.input.checked, true);
    assert.equal(queue.input.checked, false);
    assert.equal(b.composer.enterActions[0].input.checked, true, "other open chats stay in sync");
    fire(steer.input, "change");
    assert.equal(steer.input.checked, true, "the only choice cannot be unchecked");
    key(a.ta, "Enter");
    assert.equal(steered, 1);
    key(a.ta, "Enter", { shiftKey: true });
    key(a.ta, "Enter", { isComposing: true });
    assert.equal(steered, 1);
    steer.button.disabled = true;
    key(a.ta, "Enter");
    assert.equal(steered, 1);
    assert.equal(queued, 1, "disabled steering never queues instead");
    steer.button.classList.add("hidden");
    key(a.ta, "Enter");
    assert.equal(queued, 2, "an engine without steering queues");
    assert.equal(queue.input.checked, true, "the check reflects that fallback");
    queue.button.classList.add("hidden");
    key(a.ta, "Enter");
    assert.equal(a.events.submit, 1, "idle Enter sends normally");
    const c = makeBox(host, { actions });
    assert.equal(c.composer.enterActions[0].input.checked, true, "new boxes remember the preference");
    storage.set("puppy.composer.enter-action", "invalid");
    key(c.ta, "Enter");
    assert.equal(steered, 1);
    assert.equal(queued, 2);
    assert.equal(storage.get("puppy.composer.enter-action"), "invalid", "bad data is not rewritten");
    storage.delete("puppy.composer.enter-action");
    for (const box of [a, b, c]) { box.composer.destroy(); box.wrap.remove(); }
  }
  // Transcript reuse focuses the composer and selects only the previous draft.
  for (const draft of ["", "existing draft", "  spaced\nmultiline 🐾  "]) {
    const b = makeBox();
    type(b.ta, draft);
    context.reuseComposer = b.composer;
    const button = vm.runInContext('userMessageReuseButton("Earlier\\nmessage", reuseComposer)', context);
    assert.equal(button.getAttribute("aria-label"), "Reuse message");
    fire(button, "click");
    const prefix = "Earlier\nmessage" + (draft ? "\n\n" : "");
    assert.equal(b.ta.value, prefix + draft);
    assert.equal(b.ta.selectionStart, prefix.length);
    assert.equal(b.ta.selectionEnd, b.ta.value.length);
    assert.equal(document.activeElement, b.ta);
    assert.equal(b.events.submit, 0);
    assert.ok(b.composer.locallyEdited);
    b.composer.setBusy(true);
    b.composer.prepend("Blocked");
    assert.equal(b.ta.value, prefix + draft);
    b.composer.destroy();
    b.composer.prepend("Closed");
    assert.equal(b.ta.value, prefix + draft);
  }
  // The reported sentence renders one settings token and preserves its prose.
  const sentence = "when you have a final list, confer with " +
    "@Spawn an agent using codex gpt-6-astra at high effort and have them verify your findings.";
  context.mentionSample = sentence;
  const rendered = vm.runInContext('decorateMentionsInto(document.createElement("div"), mentionSample)', context);
  assert.equal(rendered.querySelectorAll(".mention-token").length, 1);
  assert.equal(rendered.querySelector(".mention-token").textContent,
    "@Spawn an agent using codex gpt-6-astra at high effort");
  assert.equal(rendered.textContent, sentence);

  /* A model id is however an engine's catalog spells one - its own bracketed
     selector included - so two directives in one sentence each render whole,
     and the prose around them stays prose. */
  const council = "create a council of 1 @Spawn an agent using codex gpt-6-astra at max effort and 1 " +
    "@Spawn an agent using claude fable[1m] at max effort as well as your own opinion.";
  context.mentionSample = council;
  const councilNode = vm.runInContext('decorateMentionsInto(document.createElement("div"), mentionSample)', context);
  assert.deepEqual(councilNode.querySelectorAll(".mention-token").map(node => node.textContent),
    ["@Spawn an agent using codex gpt-6-astra at max effort", "@Spawn an agent using claude fable[1m] at max effort"]);
  assert.equal(councilNode.textContent, council);
  const tokensIn = text => {
    context.mentionSample = text;
    return JSON.parse(vm.runInContext(
      "JSON.stringify([...mentionSample.matchAll(MENTION_TOKEN_RE)].map(m => m[2]))", context));
  };
  for (const model of ["fable[1m]", "claude-fable-5-1[1m]", "gpt-6-astra", "provider/model.v2:free",
      "llama3.1:8b-instruct-q4_K_M", "openrouter/vendor/model:beta", "model@2026-01", "o4-mini",
      "name(preview)", "tier{fast}", "Ünïcode-модель", "7b", "a"]) {
    for (const lead of ["@Spawn an agent using claude ", "@Spawn 2 agents on node-1 using claude ",
        "@New task using claude "]) {
      for (const effort of ["", " at max effort"]) {
        const directive = lead + model + effort;
        for (const [before, after] of [["", ""], ["see ", " and review it."], ["(", ")"], ["", "."],
            ["", ", please"], ["", ": check"], ['"', '"'], ["[", "]"], ["{", "}"], ["", "!\nnext"]])
          assert.deepEqual(tokensIn(before + directive + after), [directive], before + directive + after);
      }
    }
  }
  // a bracket the id never closes, a connector word and a stray quote are prose, not a model
  for (const [text, token] of [["@Spawn an agent using claude fable[1m to check", "@Spawn an agent using claude"],
      ["@Spawn an agent using claude and check", "@Spawn an agent using claude"],
      ["@Spawn an agent using claude 'opus' now", "@Spawn an agent using claude"],
      ["@Spawn an agent using claude opus) now", "@Spawn an agent using claude opus"]])
    assert.deepEqual(tokensIn(text), [token], text);

  /* Finishing a spawn directive leaves task wording to the user and keeps
     the ordinary mention spacing/caret behavior, including existing prose. */
  for (const [selection, directive, suffix] of [
    [{ engine: { key: "codex" } }, "@Spawn an agent using codex", ""],
    [{ engine: { key: "claude" }, model: { value: "haiku" } },
     "@Spawn an agent using claude haiku", ""],
    [{ engine: { key: "codex" }, effort: { value: "high" } },
     "@Spawn an agent using codex at high effort", ""],
    [{ engine: { key: "opencode" }, model: { value: "provider/model.v2:free" } },
     "@Spawn an agent using opencode provider/model.v2:free", ""],
    [{ count: 3, node: { name: "Build node" }, engine: { key: "codex" },
       model: { value: "test-model" }, effort: { value: "high" } },
     '@Spawn 3 agents on "Build node" using codex test-model at high effort', "\nreview this"],
  ]) {
    const spawnBox = makeBox();
    type(spawnBox.ta, "Please @spawn" + suffix);
    spawnBox.ta.setSelectionRange(13, 13);
    spawnBox.composer.mention = { start: 7 };
    spawnBox.composer.mentionSpawn = selection;
    spawnBox.composer.spawnFinish();
    assert.equal(spawnBox.ta.value, "Please " + directive + (suffix || " "));
    for (const ending of ["", " and have them verify your findings.",
        " to verify your findings.", "\nReview this.", ": review this.", ".", ", please."]) {
      context.mentionSample = "Confer with " + directive + ending;
      assert.equal(vm.runInContext(
        "MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]", context),
        directive, "spawn settings stay highlighted independently of task wording");
    }
    assert.equal(spawnBox.ta.selectionStart, 7 + directive.length + 1);
    assert.equal(spawnBox.composer.mentionSpawn, null);
    assert.equal(spawnBox.events.submit, 0);
    spawnBox.composer.destroy();
  }

  /* markup: one builder for every host, with the host's controls in place */
  const wrap = document.createElement("div");
  wrap.innerHTML = composerBoxHtml({ id: "nt-prompt", placeholder: "Describe…", rows: 6, className: "mention-below",
    controls: '<button class="mini extra"></button>', actions: '<button class="btn-send">Send</button>' });
  const built = wrap.querySelector(".composer-box");
  assert.ok(built.classList.contains("mention-below"));
  assert.equal(built.querySelector("textarea").id, "nt-prompt");
  assert.equal(built.querySelector("textarea").getAttribute("rows"), "6");
  assert.equal(built.querySelector("textarea").getAttribute("placeholder"), "Describe…");
  for (const selector of [".mention-pop", ".attach-strip", ".composer-row .composer-meta-scroll .attach-add",
      ".composer-meta-scroll .extra", ".composer-row .btn-send", ".attach-input"])
    assert.ok(built.querySelector(selector), selector);

  /* keys */
  const b = makeBox();
  assert.equal(Composer.of(b.ta), b.composer);
  type(b.ta, "hello");
  assert.deepEqual(b.events, { submit: 0, edited: 1, updated: 1 });
  assert.equal(key(b.ta, "Enter").defaultPrevented, true);
  assert.equal(b.events.submit, 1, "Enter sends");
  assert.equal(key(b.ta, "Enter", { shiftKey: true }).defaultPrevented, false, "Shift+Enter is a newline");
  assert.equal(b.events.submit, 1);
  assert.equal(key(b.ta, "Escape").defaultPrevented, false, "no list and no escape hook: the key propagates to a dialog");
  b.composer.newline();
  assert.equal(b.ta.value, "hello\n");
  assert.equal(b.events.edited, 2, "ctrl+j goes through the edit path");
  assert.equal(b.composer.message(), "hello");
  assert.equal(b.composer.value(), "hello\n");
  assert.equal(b.composer.sendBlocker(), "");
  assert.equal(b.composer.take(), "hello");
  assert.equal(b.ta.value, "");
  assert.equal(b.events.edited, 2, "take persists nothing itself; the send owns its draft frame");
  assert.ok(b.composer.isEmpty());
  let escapes = 0;
  const c = makeBox({ escape: event => { escapes++; event.preventDefault(); } });
  assert.equal(key(c.ta, "Escape").defaultPrevented, true);
  assert.equal(escapes, 1);

  /* Presence belongs to the shared box, never changes the value/caret, and
     releases on blur, backgrounding and destruction. IME owns its preedit. */
  const resizeEvents = [];
  const statusBox = makeBox({ beforeResize: () => { resizeEvents.push("before"); return "anchor"; },
    afterResize: anchor => resizeEvents.push(anchor) });
  const statusRow = statusBox.composer.box.querySelector(".composer-presence");
  resizeEvents.length = 0;
  statusBox.composer.showPresence();
  assert.ok(statusRow.classList.contains("hidden"), "idle status takes no space");
  assert.deepEqual(resizeEvents, [], "idle repaint does not resize the host");
  for (const args of [[1], [0, true], [0, false, true, "Save failed"],
      [0, false, true, "Send failed", true]]) {
    statusBox.composer.showPresence(...args);
    assert.ok(!statusRow.classList.contains("hidden"), "meaningful status stays visible");
    statusBox.composer.showPresence();
    assert.ok(statusRow.classList.contains("hidden"), "cleared status collapses");
  }
  assert.deepEqual(resizeEvents, Array(8).fill(["before", "anchor"]).flat(),
    "each visibility change preserves the host scroll anchor");
  statusBox.composer.showPresence(1, true, false);
  assert.ok(statusRow.classList.contains("hidden"), "disabled presence stays hidden");
  statusBox.composer.destroy();
  const presence = [], p = makeBox({ typing: active => presence.push(active) });
  p.ta.focus(); type(p.ta, "Keep my selection");
  p.ta.selectionStart = 2; p.ta.selectionEnd = 7;
  const attachmentState = p.composer.attachments;
  p.composer.showPresence(1);
  p.composer.showPresence(2, true);
  assert.equal(p.ta.value, "Keep my selection");
  assert.equal(p.ta.selectionStart, 2); assert.equal(p.ta.selectionEnd, 7);
  assert.equal(p.composer.attachments, attachmentState);
  assert.equal(p.ta.readOnly, false);
  assert.deepEqual(presence, [true], "repeated edits and paints do not flood presence");
  assert.equal(p.composer.protectsDraft(), true);
  fire(p.ta, "compositionstart");
  assert.equal(key(p.ta, "Enter", { isComposing: true }).defaultPrevented, false);
  fire(p.ta, "compositionend");
  fire(p.ta, "blur"); assert.deepEqual(presence, [true, false]);
  type(p.ta, "More");
  document.visibilityState = "hidden"; fire(document, "visibilitychange");
  assert.deepEqual(presence, [true, false, true, false]);
  document.visibilityState = "visible";
  type(p.ta, "Still editable"); p.composer.destroy();
  assert.deepEqual(presence, [true, false, true, false, true, false]);

  /* Real shared-draft state machine with deliberately delayed and colliding
     websocket replies. No replace can run during a local conflict. */
  function draftBox(id, text = "shared", beforeSnapshot = () => {}) {
    const sent = [], v = { tab: { id }, draftClientId: id, draftClientSeq: 0,
      draftReady: false, draftRevision: 0, draftJournal: null,
      status: "idle", updateRunState() {}, setStatus() {},
      ws: { readyState: 1, bufferedAmount: 0, send: raw => sent.push(JSON.parse(raw)) },
      draftValue() { return this.composer.value(); },
      clearDraftJournal() { storage.delete("puppy.draft." + id); this.draftJournal = null; },
    };
    const box = makeBox({ edited: () => sync.save(), typing: active => sync.typing(active),
      reviewDraft: () => sync.review() });
    v.composer = box.composer;
    const sync = new SharedDraft(v); v.sharedDraft = sync;
    beforeSnapshot(box);
    sync.initialize({ text, revision: 1 });
    return { ...box, v, sync, sent };
  }
  const wire = (text, revision, id = "peer", seq = 1, more = {}) =>
    ({ type: "draft", text, revision, client_id: id, client_seq: seq, ...more });
  const restored = draftBox("draft-restored", "Saved unsent text");
  assert.deepEqual([restored.ta.selectionStart, restored.ta.selectionEnd], [17, 17],
    "opening a saved draft lands at its end");
  assert.notEqual(document.activeElement, restored.ta, "restoring a draft never takes focus");
  restored.ta.setSelectionRange(2, 6);
  restored.sync.disconnect();
  restored.sync.initialize({ text: "Saved unsent text", revision: 1 });
  assert.deepEqual([restored.ta.selectionStart, restored.ta.selectionEnd], [2, 6],
    "reconnecting the same box keeps its selection");
  restored.sync.initialize({ text: "Saved unsent text with a peer's addition", revision: 2 });
  assert.deepEqual([restored.ta.selectionStart, restored.ta.selectionEnd], [2, 6],
    "a changed reconnect snapshot preserves the place in surviving text");
  restored.composer.destroy();
  const early = draftBox("draft-early", "Already typing", box => {
    box.ta.focus(); type(box.ta, "Already typing"); box.ta.setSelectionRange(3, 7);
  });
  assert.deepEqual([early.ta.selectionStart, early.ta.selectionEnd], [3, 7],
    "typing before the first snapshot keeps its selection");
  early.composer.destroy();
  const a = draftBox("draft-a");
  a.ta.focus(); type(a.ta, "my first edit"); type(a.ta, "my latest edit");
  assert.equal(a.sent.filter(x => x.type === "draft").length, 1, "typing coalesces while an echo waits");
  a.ta.selectionStart = 3; a.ta.selectionEnd = 8;
  a.sync.receive(wire("their edit", 2));
  a.sync.receive(wire("their edit", 2, "draft-a", 1, { type: "draft_conflict" }));
  assert.equal(a.ta.value, "my latest edit");
  assert.equal(a.ta.selectionStart, 3); assert.equal(a.ta.selectionEnd, 8);
  assert.equal(a.sync.conflict, true);
  const writes = a.sent.filter(x => x.type === "draft").length;
  type(a.ta, "I can keep typing");
  assert.equal(a.sent.filter(x => x.type === "draft").length, writes, "a private fork never overwrites the shared draft");
  a.sync.receive(wire("their newer edit", 3));
  assert.equal(a.ta.value, "I can keep typing");
  assert.equal(JSON.parse(storage.get("puppy.draft.draft-a")).text, "I can keep typing");
  a.v.draftReady = false; a.sync.disconnect();
  a.sync.initialize({ text: "their newest edit", revision: 4 });
  assert.equal(a.ta.value, "I can keep typing"); assert.equal(a.sync.conflict, true);
  a.sync.review();
  assert.equal(reviewDialog.m.querySelector(".draft-local").value, "I can keep typing");
  assert.equal(reviewDialog.m.querySelector(".draft-shared").value, "their newest edit");
  a.sync.receive(wire("changed during review", 5));
  fire(reviewDialog.m.querySelector("form"), "submit");
  assert.equal(reviewDialog.m.querySelector(".form-error").classList.contains("hidden"), false);
  assert.equal(a.sync.conflict, true, "a stale review cannot authorize overwriting a later edit");
  reviewDialog.close(); a.sync.review();
  fire(reviewDialog.m.querySelector("form"), "submit");
  const replacement = a.sent.filter(x => x.type === "draft").at(-1);
  assert.equal(replacement.expected_revision, 5);
  a.sync.receive(wire("I can keep typing", 6, "draft-a", replacement.client_seq));
  assert.equal(a.sync.conflict, false); assert.equal(a.v.draftJournal, null);
  a.ta.focus();
  a.sync.receive(wire("peer edits after my acknowledgement", 7));
  assert.equal(a.ta.value, "I can keep typing", "even acknowledged typing is protected while focused");
  a.sync.review(); reviewDialog.m.querySelector(".draft-use-shared").click();
  assert.equal(a.ta.value, "peer edits after my acknowledgement");

  const idle = draftBox("draft-idle");
  idle.sync.receive(wire("follow on another device", 2));
  assert.equal(idle.ta.value, "follow on another device");
  assert.equal(idle.sync.conflict, false);
  fire(idle.ta, "compositionstart");
  idle.sync.receive(wire("peer during composition", 3));
  assert.equal(idle.ta.value, "follow on another device", "preedit is never interrupted");
  fire(idle.ta, "compositionend");

  /* Every write carries this device's caret, and a peer's write that is
     adopted brings its caret here, so the caret on a device nobody is typing
     at sits where the typing happens. An echo of this device's own write
     only says where its caret was, a hint is clamped to the prose the marker
     split left and ignored unless it is two whole numbers, and a kept local
     draft keeps its caret with its text. */
  const follower = draftBox("draft-follow");
  const selection = () => [follower.ta.selectionStart, follower.ta.selectionEnd];
  follower.ta.focus();
  follower.ta.value = "mine"; follower.ta.setSelectionRange(2, 2); fire(follower.ta, "input");
  const written = follower.sent.filter(x => x.type === "draft").at(-1);
  assert.deepEqual(written.caret, [2, 2], "a write carries the caret at the moment of writing");
  follower.ta.setSelectionRange(4, 4);
  follower.sync.receive(wire("mine", 2, "draft-follow", written.client_seq, { caret: [2, 2] }));
  assert.deepEqual(selection(), [4, 4], "an own echo moves nothing");
  follower.ta.blur(); fire(follower.ta, "blur");
  follower.sync.receive(wire("mine and theirs", 3, "peer", 1, { caret: [9, 9] }));
  assert.equal(follower.ta.value, "mine and theirs");
  assert.deepEqual(selection(), [9, 9], "a peer's typing puts the caret where it types");
  follower.sync.receive(wire("mine and theirs", 4, "peer", 2, { caret: [5, 8] }));
  assert.deepEqual(selection(), [5, 8], "unchanged text still follows the peer's selection");
  follower.ta.focus(); type(follower.ta, "mine and theirs"); follower.ta.setSelectionRange(1, 1);
  follower.sync.receive(wire("mine and theirs", 5, "peer", 3, { caret: [15, 15] }));
  assert.deepEqual(selection(), [1, 1], "a typist who wrote the same text keeps their caret");
  follower.ta.blur(); fire(follower.ta, "blur");
  const peerMarker = "[image attached: /srv/data/uploads/10/1700000000000-peer/shot.png — view it with your image/file tools]";
  follower.sync.receive(wire("theirs \n\n" + peerMarker, 6, "peer", 4, { caret: [7, 7] }));
  assert.equal(follower.ta.value, "theirs");
  assert.deepEqual(selection(), [6, 6], "a caret past the prose is clamped, never thrown");
  follower.ta.setSelectionRange(0, 0);
  follower.sync.receive(wire("theirs!", 7, "peer", 5, { caret: [3] }));
  assert.deepEqual(selection(), [0, 0], "a hint that is not two whole numbers is not followed");
  follower.sync.receive(wire("theirs!?", 8, "peer", 6));
  assert.deepEqual(selection(), [0, 0], "and a frame without one keeps the caret's place");
  follower.ta.focus(); type(follower.ta, "theirs!? and mine"); follower.ta.setSelectionRange(2, 2);
  follower.sync.receive(wire("theirs!? and a peer", 10, "peer", 7, { caret: [19, 19] }));
  assert.equal(follower.ta.value, "theirs!? and mine"); assert.equal(follower.sync.conflict, true);
  assert.deepEqual(selection(), [2, 2], "a kept draft keeps its caret with its text");
  /* the stale write's own conflict reply repeats that revision without the
     peer's caret; choosing the shared draft still lands where it was typed */
  follower.sync.receive(wire("theirs!? and a peer", 10, "draft-follow", follower.sync.flight.seq,
    { type: "draft_conflict" }));
  follower.sync.review(); reviewDialog.m.querySelector(".draft-use-shared").click();
  assert.equal(follower.ta.value, "theirs!? and a peer");
  assert.deepEqual(selection(), [19, 19], "choosing the shared draft lands where it was typed");
  follower.composer.destroy();

  /* Send consumes its own saved prefix after overtaking coalesced edits; a
     peer's different draft remains intact and typing after Send survives. */
  const sending = draftBox("draft-send");
  sending.ta.focus(); type(sending.ta, "pre"); type(sending.ta, "precise message");
  const sendValue = sending.composer.value(), message = { text: sending.composer.take() };
  sending.sync.prepareSend(message, sendValue);
  sending.sync.receive(wire("pre", 2, "draft-send", 1));
  assert.equal(sending.ta.value, "");
  sending.sync.receive(wire("pre", 2, "draft-send", message.draft_client_seq, { consumed: false }));
  const clear = sending.sent.filter(x => x.type === "draft").at(-1);
  assert.equal(clear.text, ""); assert.equal(clear.expected_revision, 2);
  type(sending.ta, "next message");
  sending.sync.receive(wire("peer keeps this", 3, "draft-send", clear.client_seq, { type: "draft_conflict" }));
  assert.equal(sending.ta.value, "next message"); assert.equal(sending.sync.conflict, true);
  const next = { text: sending.composer.take() };
  sending.sync.prepareSend(next, "next message");
  sending.sync.receive(wire("peer keeps this", 3, "draft-send", next.draft_client_seq, { consumed: false }));
  assert.equal(sending.ta.value, "peer keeps this");
  for (const entry of [a, idle, sending]) entry.composer.destroy();

  const preedit = draftBox("draft-preedit");
  preedit.ta.focus(); fire(preedit.ta, "compositionstart");
  preedit.v.draftReady = false;
  preedit.sync.initialize({ text: "different attach snapshot", revision: 2 });
  assert.equal(preedit.ta.value, "shared", "initial snapshots cannot interrupt IME either");
  fire(preedit.ta, "compositionend"); preedit.composer.destroy();

  const uploading = draftBox("draft-upload");
  const upload = { uploading: true, name: "notes.txt" };
  uploading.composer.attachments.push(upload);
  uploading.sync.receive(wire("peer while uploading", 2));
  assert.equal(uploading.composer.attachments[0], upload);
  assert.equal(uploading.ta.value, "shared"); assert.equal(uploading.sync.conflict, true);
  uploading.composer.destroy();

  const refused = draftBox("draft-refused");
  refused.ta.focus(); type(refused.ta, "pending prompt");
  refused.sync.receive(wire("pending prompt", 2, "draft-refused", 1));
  const attempted = { text: refused.composer.message() };
  refused.sync.prepareSend(attempted, refused.composer.value());
  assert.equal(refused.ta.value, "pending prompt", "Send waits for acknowledgement without locking the editor");
  type(refused.ta, "pending prompt with a new thought");
  refused.sync.sendFailed({ client_seq: attempted.draft_client_seq, error: "Engine unavailable", accepted: false });
  assert.equal(refused.ta.value, "pending prompt with a new thought");
  assert.equal(refused.sync.sent, 0); assert.equal(refused.sync.sendError, true);
  assert.equal(refused.v.draftJournal.submitted, false);
  // A private send's journal must compare with the server at Send time, not
  // the much older common ancestor of its fork. A lost reply cannot authorize
  // an automatic overwrite of that shared version after a reload.
  refused.sync.receive(wire("peer draft", 8));
  refused.sync.prepareSend({}, refused.composer.value());
  assert.equal(refused.v.draftJournal.baseRevision, 8);
  refused.v.draftReady = false; refused.sync.disconnect();
  refused.sync.initialize({ text: "peer draft", revision: 8 });
  assert.equal(refused.ta.value, "pending prompt with a new thought");
  assert.equal(refused.sync.conflict, true);
  refused.composer.destroy();

  const cleared = draftBox("draft-cleared");
  cleared.ta.focus(); type(cleared.ta, "pre"); type(cleared.ta, "complete prompt");
  const complete = { text: cleared.composer.message() };
  cleared.sync.prepareSend(complete, cleared.composer.value());
  cleared.sync.receive(wire("pre", 2, "draft-cleared", 1));
  cleared.sync.receive(wire("pre", 2, "draft-cleared", complete.draft_client_seq, { consumed: false }));
  const clearAttempt = cleared.sent.filter(x => x.type === "draft").at(-1);
  cleared.sync.receive(wire("a newer peer draft", 3, "draft-cleared", clearAttempt.client_seq, { type: "draft_conflict" }));
  assert.equal(cleared.ta.value, "a newer peer draft");
  assert.equal(cleared.sync.conflict, false, "a rejected cleanup must not create a phantom empty local draft");
  cleared.composer.destroy();

  /* A newly started upload has no marker yet, so value equality cannot
     prove that a delayed Send acknowledgement may clear the whole box. */
  for (const cleanupFailed of [false, true]) {
    const id = "draft-send-upload-" + cleanupFailed, box = draftBox(id);
    const sent = { text: box.composer.message() };
    box.sync.prepareSend(sent, box.composer.value());
    const upload = { uploading: true, name: "next-file.txt" };
    box.composer.attachments.push(upload);
    if (cleanupFailed)
      box.sync.sendFailed({ client_seq: sent.draft_client_seq, accepted: true, error: "Cleanup failed" });
    else
      box.sync.receive(wire("", 2, id, sent.draft_client_seq, { consumed: true }));
    assert.equal(box.composer.attachments[0], upload, "acknowledgement keeps the new upload");
    assert.equal(box.ta.value, "shared", "the editor stays intact while the next upload is pending");
    box.composer.destroy();
  }

  /* the "@" list */
  type(b.ta, "see @ab");
  assert.deepEqual(Array.from(b.composer.mention.items.map(item => item.label)), ["Browser AB12"]);
  assert.equal(b.composer.mention.items[0].hint, "this session");
  assert.equal(b.box.querySelector(".mention-pop").classList.contains("hidden"), false);
  assert.equal(key(b.ta, "Enter").defaultPrevented, true);
  assert.equal(b.ta.value, "see @Browser AB12 ");
  assert.equal(b.composer.mention, null);
  assert.equal(b.events.submit, 1, "completing a mention is not a send");
  type(b.ta, "@");
  assert.deepEqual(Array.from(b.composer.mention.items.map(item => item.label)),
    ["Browser AB12", "Browser CD34", "Terminal T1T1", "VNC V9V9", "RDP R1R1", "Session",
     "New browser", "New terminal", "New VNC connection", "New RDP connection"]);
  assert.equal(b.composer.mention.items[3].hint, "192.168.1.10:5901 · Kiosk",
    "a live screen names the server it is watching");
  assert.equal(b.composer.mention.items[1].hint, "Session 11");
  key(b.ta, "ArrowDown");
  assert.equal(b.composer.mention.sel, 1);
  const escaped = key(b.ta, "Escape");
  assert.ok(escaped.defaultPrevented && escaped.propagationStopped, "Escape closes the list and nothing else");
  assert.equal(b.composer.mention, null);
  assert.equal(escapes, 1);
  type(b.ta, "");
  type(b.ta, "@ab");
  b.composer.dismissMentionOutside(b.ta);
  assert.ok(b.composer.mention, "typing retains the mention list");
  b.composer.dismissMentionOutside(b.box.querySelector(".mention-pop button"));
  assert.ok(b.composer.mention, "pressing a mention row leaves it available for its click");
  b.composer.dismissMentionOutside(c.ta);
  assert.equal(b.composer.mention, null, "another composer dismisses the list");
  type(b.ta, "@ab");
  b.composer.dismissMentionOutside(document.createElement("button"));
  assert.equal(b.composer.mention, null, "touching a control dismisses without requiring blur");
  const m = makeBox({ selfHint: "Main" });
  type(m.ta, "@AB1");
  assert.equal(m.composer.mention.items[0].hint, "Main", "a host names its own session in its own words");
  m.composer.mentionData.browsers = [{ id: "EF56", session_id: 10, running: true }];
  m.composer.updateMention();
  assert.equal(m.composer.mention, null, "a refreshed catalog drops instances that are gone");
  type(m.ta, "@ef");
  assert.deepEqual(Array.from(m.composer.mention.items.map(item => item.label)), ["Browser EF56"]);

  /* A remote screen is referenced like a browser or a terminal, and the
     wizard row hands back a finished directive rather than inserting a
     half-typed one: the same contract vnc_agent.TOOL_INSTRUCTIONS states. */
  type(b.ta, "look at @vnc");
  assert.deepEqual(Array.from(b.composer.mention.items.map(item => item.label)),
    ["VNC V9V9", "New VNC connection"]);
  b.composer.applyMention(b.composer.mention.items[0]);
  assert.equal(b.ta.value, "look at @VNC V9V9 ");
  type(b.ta, "look at @vnc");
  calls.vncWizard.length = 0;
  b.composer.applyMention(b.composer.mention.items[1]);
  assert.equal(calls.vncWizard.length, 1, "the row opens the shortcut wizard");
  assert.deepEqual(Array.from(calls.vncWizard[0].screens, row => row.id), ["V9V9"],
    "the wizard is offered the screens that already exist");
  assert.equal(b.ta.value, "look at @VNC 192.168.1.20:5900 secret ",
    "the finished directive replaces the token the row was chosen from");
  assert.equal(calls.vncWizard[0].protocol, "vnc");
  assert.equal(calls.vncWizard[0].current(), false, "history cannot reopen a shortcut over a changed prompt");
  const inserted = b.ta.value;
  calls.vncWizard[0].onInsert("@VNC stale.example");
  assert.equal(b.ta.value, inserted, "an old insertion callback cannot splice a newer draft");
  assert.match(calls.toasts[calls.toasts.length - 1].text, /prompt changed/);
  assert.equal(b.composer.mention, null);
  for (const text of ["@VNC A8AR", "@VNC 192.168.1.1:5900 pwd",
                      '@VNC 10.0.0.4 "two words"']) {
    context.mentionSample = text;
    assert.equal(vm.runInContext(
      "MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
      context), text);
  }
  /* The wizard's own wording, round-tripped through the token regex: what
     it builds must be exactly what a sent message renders as one mention. */
  const shortcut = vm.runInContext("vncShortcutText", context);
  assert.equal(shortcut("192.168.1.10", ""), "@VNC 192.168.1.10");
  assert.equal(shortcut("192.168.1.10:5901", "pwd"), "@VNC 192.168.1.10:5901 pwd");
  assert.equal(shortcut("host.lan", "two words"), '@VNC host.lan "two words"');
  for (const built of [shortcut("10.0.0.4", ""), shortcut("10.0.0.4:5905", "s3cret"),
                       shortcut("[fe80::1]:5901", "two words")]) {
    context.mentionSample = built;
    assert.equal(vm.runInContext(
      "MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
      context), built, built);
  }
  context.mentionSample = "@VNC host.lan and then wait";
  assert.equal(vm.runInContext(
    "MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
    context), "@VNC host.lan", "prose after a target is not a password");

  /* A Windows desktop is the same system: its own rows, its own wizard row
     handing the wizard its own screens, and a directive with a user name. */
  type(b.ta, "open @rdp");
  assert.deepEqual(Array.from(b.composer.mention.items.map(item => item.label)),
    ["RDP R1R1", "New RDP connection"]);
  assert.equal(b.composer.mention.items[0].hint, "desk.example", "the default port goes unsaid");
  b.composer.applyMention(b.composer.mention.items[0]);
  assert.equal(b.ta.value, "open @RDP R1R1 ");
  type(b.ta, "open @rdp");
  calls.vncWizard.length = 0;
  b.composer.applyMention(b.composer.mention.items[1]);
  assert.equal(calls.vncWizard[0].protocol, "rdp");
  assert.deepEqual(Array.from(calls.vncWizard[0].screens, row => row.id), ["R1R1"],
    "the RDP wizard is offered the RDP screens alone");
  assert.equal(b.ta.value, "open @RDP desk.example CORP\\alice secret ");
  const rdpShortcut = vm.runInContext("rdpShortcutText", context);
  assert.equal(rdpShortcut("desk.example", "", ""), "@RDP desk.example");
  assert.equal(rdpShortcut("desk.example:3390", "alice", ""), "@RDP desk.example:3390 alice");
  assert.equal(rdpShortcut("10.0.0.5", "First Last", "two words"),
    '@RDP 10.0.0.5 "First Last" "two words"');
  for (const built of ["@RDP R1R1", rdpShortcut("desk.example", "CORP\\alice", "pw"),
                       rdpShortcut("[fe80::1]:3390", "First Last", "two words"),
                       rdpShortcut("desk", "alice@corp.example", "")]) {
    context.mentionSample = built;
    assert.equal(vm.runInContext(
      "MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
      context), built, built);
  }
  context.mentionSample = "@RDP desk.example and then sign in";
  assert.equal(vm.runInContext(
    "MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
    context), "@RDP desk.example", "prose after a target is not a user name");
  type(b.ta, "");

  for (const text of ["@Session-Project-plan-A7K2", "@Session-Żółć-東京-A7K2"]) {
    context.mentionSample = text;
    assert.equal(vm.runInContext("MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]", context), text);
  }
  for (const text of ["@Session-P", "@Session-Project-ABCDE"]) {
    context.mentionSample = text;
    assert.equal(vm.runInContext("MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)", context), null);
  }

  /* The task tools' rows: a Main chat names its tasks - the session
     mention's shape, the task's number at the end - every task at once, and
     a New task directive built by the spawn wizard from the engine on; a
     task's chat asks to be applied when done. The wording is exactly what
     task_agent's instructions define and the token regex renders whole. */
  {
    const taskRows = [
      { id: 21, name: "Fix login button", task: { parent: 10, state: "running", created_at: 1,
        auto_apply: { phase: "working", rounds: 0, max_rounds: 8, note: "" } } },
      { id: 22, name: "Docs: ąć / 東京", task: { parent: 10, state: "ready", created_at: 2, auto_apply: null } },
      { id: 23, name: "Another Main's", task: { parent: 99, state: "ready", created_at: 3 } }];
    const metas = { 10: { name: "Main", tasks_enabled: true }, 21: { name: "Fix login button", task: taskRows[0].task } };
    const savedMeta = context.findSessionMeta;
    context.sessionsFor = () => taskRows;
    context.findSessionMeta = (bid, sid) => metas[sid] || savedMeta(bid, sid);
    const mainBox = makeBox({ tasks: true });
    let rows = mainBox.composer.mentionCandidates();
    const taskItems = rows.filter(row => row.kind === "task");
    assert.deepEqual(Array.from(taskItems, row => [row.label, row.hint, row.insert]), [
      ["Task Fix login button", "Running · applies when done", "@Task-Fix-login-button-21"],
      ["Task Docs: ąć / 東京", "Review", "@Task-Docs-ąć-東京-22"]]);
    assert.ok(rows.some(row => row.kind === "all-tasks" && row.insert === "@All tasks"));
    assert.ok(rows.some(row => row.kind === "new-task" && row.label === "New task"));
    assert.ok(!rows.some(row => row.kind === "apply-when-done"), "Main has no apply of its own");
    for (const row of rows.filter(row => row.insert && /^@(Task|All tasks)/.test(row.insert))) {
      context.mentionSample = "Wait for " + row.insert + ", then merge.";
      assert.equal(vm.runInContext("MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
        context), row.insert);
    }
    type(mainBox.ta, "@task");
    assert.deepEqual(Array.from(mainBox.composer.mention.items.map(item => item.kind)),
      ["task", "task", "all-tasks", "new-task"]);
    type(mainBox.ta, "");
    // New task: the spawn wizard from the engine step, Main's engine first
    state.engines = [Object.assign(loopEngine("first"), { installed: true }),
                     Object.assign(loopEngine("second"), { installed: true })];
    type(mainBox.ta, "Please @new t");
    mainBox.composer.applyMention(mainBox.composer.mention.items.find(item => item.kind === "new-task"));
    assert.equal(mainBox.composer.mentionSpawn.step, "engine");
    assert.equal(mainBox.box.querySelector(".mention-step-trail").textContent, "New task");
    assert.deepEqual(Array.from(mainBox.composer.mention.items.map(item => item.label)),
      ["Same as Main", "first", "second", "Back"]);
    mainBox.composer.applyMention(mainBox.composer.mention.items[0]);
    assert.equal(mainBox.ta.value, "Please @New task ");
    type(mainBox.ta, "Please @new t");
    mainBox.composer.applyMention(mainBox.composer.mention.items.find(item => item.kind === "new-task"));
    mainBox.composer.applyMention(mainBox.composer.mention.items.find(item => item.label === "first"));
    assert.equal(mainBox.composer.mentionSpawn.step, "model");
    mainBox.composer.applyMention(mainBox.composer.mention.items.find(item => item.label === "Precise"));
    assert.equal(mainBox.composer.mentionSpawn.step, "effort");
    assert.equal(mainBox.box.querySelector(".mention-step-trail").textContent, "New task · first · precise");
    mainBox.composer.applyMention(mainBox.composer.mention.items.find(item => item.label === "high"));
    assert.equal(mainBox.ta.value, "Please @New task using first precise at high effort ");
    context.mentionSample = "Do it: @New task using first precise at high effort to fix the docs.";
    assert.equal(vm.runInContext("MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
      context), "@New task using first precise at high effort");
    // Back from the engine step leaves the wizard, keeping the "@" list
    type(mainBox.ta, "@new t");
    mainBox.composer.applyMention(mainBox.composer.mention.items.find(item => item.kind === "new-task"));
    mainBox.composer.applyMention(mainBox.composer.mention.items.find(item => item.kind === "spawn-back"));
    assert.equal(mainBox.composer.mentionSpawn, null);
    mainBox.composer.destroy();
    // a task's own chat: Apply when done, and no tasks of its own
    const taskBox = makeBox({ sid: 21, tasks: true });
    rows = taskBox.composer.mentionCandidates();
    assert.ok(rows.some(row => row.kind === "apply-when-done" && row.insert === "@Apply when done"));
    assert.ok(!rows.some(row => ["task", "all-tasks", "new-task"].includes(row.kind)));
    context.mentionSample = "When you are done, @Apply when done.";
    assert.equal(vm.runInContext("MENTION_TOKEN_RE.lastIndex=0; MENTION_TOKEN_RE.exec(mentionSample)[2]",
      context), "@Apply when done");
    taskBox.composer.destroy();
    // no rows: a host that is not a chat, Tasks off, or a node without the tools
    const quiet = [makeBox(), makeBox({ tasks: true, bid: 88 })];
    state.backends.push({ id: 88, capabilities: [] });
    for (const box of quiet)
      assert.ok(!box.composer.mentionCandidates().some(row =>
        ["task", "all-tasks", "new-task", "apply-when-done"].includes(row.kind)));
    state.backends.pop();
    metas[10].tasks_enabled = false;
    const off = makeBox({ tasks: true });
    assert.ok(!off.composer.mentionCandidates().some(row => row.kind === "new-task"));
    for (const box of quiet.concat(off)) box.composer.destroy();
    context.sessionsFor = () => [];
    context.findSessionMeta = savedMeta;
    state.engines = [];
  }

  /* Session typing opens the same picker in both composer hosts. A name
     prefix never matches a backend/folder or a word in the middle of a name. */
  const catalog = {controller: "a".repeat(32), all_mention: "@Session-All-ALL1", sessions: [
    {ref: "self", id: 10, bid: 0, title: "Private origin", mention: "@Session-Private-origin-SELF", short_id: "SELF"},
    {ref: "p1", id: 11, bid: 0, title: "Project plan", mention: "@Session-Project-plan-A7K2", short_id: "A7K2", node_name: "Studio", cwd: "/work", status: "idle"},
    {ref: "p2", id: 11, bid: 2, title: "Project plan", mention: "@Session-Project-plan-9QMX", short_id: "9QMX", node_name: "NAS", cwd: "/work", status: "idle", archived: true},
    {ref: "p3", id: 12, bid: 0, title: "Phone layout", mention: "@Session-Phone-layout-PH01", short_id: "PH01", node_name: "Studio", cwd: "/work", status: "idle"},
    {ref: "other", id: 13, bid: 0, title: "Fix project", mention: "@Session-Fix-project-FIX1", short_id: "FIX1", node_name: "Project", cwd: "/Project", status: "idle"},
  ], unavailable: [{node: "Offline", error: "unreachable"}]};
  sessionCatalog = catalog;
  for (const host of [{}, {promptHistory: false, selfHint: "Main"}]) {
    const box = makeBox(host);
    type(box.ta, "Compare @Session-P");
    await settle();
    const refs = () => Array.from(box.composer.mention.items.filter(i => i.kind === "session-select").map(i => i.ref));
    assert.deepEqual(refs(), ["self", "p1", "p2", "p3"],
      "this conversation is listed first, for its agent to read its own history");
    const own = box.composer.mention.items.find(i => i.ref === "self");
    assert.equal(own.label, "Private origin");
    assert.match(own.hint, /^this session · /);
    assert.ok(!box.composer.mention.items.find(i => i.ref === "p1").hint.startsWith("this session"));
    assert.ok(box.composer.mention.items.some(i => i.label === "Offline: unavailable"));
    type(box.ta, "Compare @Session-pRoj");
    assert.deepEqual(refs(), ["p1", "p2"]);
    key(box.ta, "Enter"); // select the first duplicate
    assert.equal(box.composer.mentionSession.selected.has("p1"), true);
    box.composer.selectMention(box.composer.mention.items.findIndex(i => i.ref === "p2"));
    key(box.ta, "Enter");
    assert.equal(box.composer.mention.items[box.composer.mention.sel].ref, "p2",
      "duplicate titles preserve the selected identity while toggling");
    box.composer.applyMention(box.composer.mention.items.find(i => i.kind === "session-insert"));
    assert.equal(box.ta.value, "Compare @Session-Project-plan-A7K2 @Session-Project-plan-9QMX ");
    assert.equal(box.composer.mention, null);
    assert.equal(box.events.submit, 0);
    type(box.ta, "@Session-Z"); await settle();
    assert.deepEqual(refs(), []);
    assert.ok(box.composer.mention.items.some(i => i.label === "No matching sessions"));
    type(box.ta, "@Session-Pho");
    assert.deepEqual(refs(), ["p3"], "backspacing from no results keeps the wizard alive");
    key(box.ta, "Escape");
    box.composer.updateMention();
    assert.equal(box.composer.mention, null, "Escape dismisses this token");
    type(box.ta, ""); type(box.ta, "@Session-All"); await settle();
    box.composer.applyMention(box.composer.mention.items.find(i => i.kind === "session-all"));
    assert.equal(box.ta.value, "@Session-All-ALL1 ");
    type(box.ta, "@Session-Project-plan-A7K2"); await settle();
    assert.equal(box.composer.mention, null, "a fully typed mention lets Enter send");
    key(box.ta, "Enter");
    assert.equal(box.events.submit, 1);
    type(box.ta, "@Session-P"); await settle();
    type(box.ta, "@Sess");
    assert.equal(box.composer.mentionSession, null, "backspacing the prefix restores the flat picker");
    box.composer.destroy();
  }
  const delayed = makeBox();
  let deliverCatalog;
  sessionCatalog = new Promise(resolve => { deliverCatalog = resolve; });
  type(delayed.ta, "@Session-P");
  assert.equal(delayed.composer.mention.items[0].label, "Loading sessions…");
  type(delayed.ta, "@Session-Pho");
  deliverCatalog(catalog); await settle();
  assert.equal(delayed.composer.mention.items[0].ref, "p3", "late results use the latest typed prefix");
  delayed.composer.destroy();
  sessionCatalog = catalog;

  /* paste -> upload -> chip -> marker line */
  type(b.ta, "A task");
  assert.equal(paste(b.ta).defaultPrevented, true);
  assert.equal(calls.fetch.length, 1);
  assert.equal(calls.fetch[0].url, "/api/sessions/10/upload");
  assert.equal(calls.fetch[0].init.headers["X-Puppy-Filename"], "shot.png");
  assert.equal(b.composer.sendBlocker(), "Wait for file uploads to finish");
  assert.equal(b.box.querySelector(".attach-strip").classList.contains("hidden"), false);
  assert.ok(b.box.querySelector(".attach-chip.image.uploading"));
  const id1 = completeUpload(calls.fetch[0]);
  await settle();
  assert.equal(b.composer.sendBlocker(), "");
  assert.equal(b.box.querySelector(".attach-chip.uploading"), null);
  const marker = `[image attached: /srv/data/uploads/10/${id1}/shot.png — view it with your image/file tools]`;
  assert.equal(b.composer.message(), "A task\n\n" + marker);
  assert.equal(b.composer.value(), "A task\n\n" + marker);

  /* drop */
  const notes = { name: "notes.txt", size: 5, type: "text/plain" };
  const transfer = { types: ["Files"], items: [{ kind: "file", getAsFile: () => notes }], files: [notes] };
  fire(b.box, "dragenter", { dataTransfer: transfer });
  assert.ok(b.box.classList.contains("file-drag"));
  assert.equal(b.box.dataset.dropHint, "Drop files to attach");
  fire(b.box, "drop", { dataTransfer: transfer });
  assert.equal(b.box.classList.contains("file-drag"), false);
  const id2 = completeUpload(calls.fetch[1]);
  await settle();
  assert.equal(b.composer.attachments.length, 2);
  assert.equal(b.composer.message(), "A task\n\n" + marker + "\n" +
    `[file attached: /srv/data/uploads/10/${id2}/notes.txt (notes.txt, 5 B) — inspect it with your file tools]`);

  /* removing a chip deletes the bytes only for a box that owns them alone */
  let mark = calls.api.length;
  b.box.querySelectorAll(".attach-x")[1].onclick();
  assert.equal(b.composer.attachments.length, 1);
  assert.deepEqual(deletes(mark), [`sessions/10/upload/${id2}`]);
  const shared = makeBox({ privateUploads: () => false });
  paste(shared.ta);
  completeUpload(calls.fetch[2]);
  await settle();
  mark = calls.api.length;
  shared.box.querySelector(".attach-x").onclick();
  assert.deepEqual(deletes(mark), [], "a shared draft may still name the file on another device");

  /* take carries the message, keeps the sent preview, empties the box */
  assert.equal(b.composer.take(), "A task\n\n" + marker);
  assert.equal(b.composer.attachments.length, 0);
  assert.equal(b.composer.value(), "");
  assert.match(b.composer.sentPreview(`/srv/data/uploads/10/${id1}/shot.png`), /^blob:/);

  /* shell-style recall comes from the node, even on a fresh box */
  storedEvents = [promptEvent(1, "first"), promptEvent(2, "second")];
  const taskBox = makeBox({ promptHistory: undefined });
  for (const draft of ["", "A new task\nwith details"]) {
    type(taskBox.ta, draft);
    for (const position of [0, draft.length]) {
      taskBox.ta.setSelectionRange(position, position);
      for (const arrow of ["ArrowUp", "ArrowDown"]) {
        const before = calls.api.length;
        assert.equal(key(taskBox.ta, arrow).defaultPrevented, false);
        await settle();
        assert.equal(taskBox.ta.value, draft);
        assert.equal(taskBox.composer.history, null);
        assert.equal(calls.api.length, before, "task arrows never read session history");
      }
    }
  }
  taskBox.composer.destroy();
  b.ta.selectionStart = b.ta.selectionEnd = 0;
  key(b.ta, "ArrowUp");
  await settle();
  assert.equal(b.ta.value, "second");
  b.ta.selectionStart = b.ta.selectionEnd = 0;
  key(b.ta, "ArrowUp");
  assert.equal(b.ta.value, "first");
  key(b.ta, "ArrowDown");
  assert.equal(b.ta.value, "second");
  key(b.ta, "ArrowDown");
  assert.equal(b.ta.value, "", "walking past the newest entry returns the draft");
  assert.equal(b.composer.history, null);

  /* A second device, a remote task host, more than a thousand prompts, long
     tool-only tails, duplicate text and attachment-only prompts. */
  state.backends.push({ id: 7, capabilities: ["session-prompt-history"] });
  storedEvents = Array.from({ length: 1203 }, (_, i) =>
    promptEvent(i * 3 + 1, i < 2 ? "same prompt" : "prompt " + i));
  storedEvents[2].data.text = marker;
  storedEvents.push(...Array.from({ length: 700 }, (_, i) =>
    ({ seq: 3610 + i, kind: "tool_result", data: { text: "tool output" } })));
  const firstDevice = makeBox({ bid: 7, sid: 42, privateUploads: () => false });
  const secondDevice = makeBox({ bid: 7, sid: 42, privateUploads: () => false });
  const up = box => { box.ta.selectionStart = box.ta.selectionEnd = 0; return key(box.ta, "ArrowUp"); };
  const down = box => { box.composer.caretToEnd(); return key(box.ta, "ArrowDown"); };
  firstDevice.composer.replace("unfinished\n\n" + marker);
  const parked = firstDevice.composer.attachments[0];
  mark = calls.api.length;
  up(firstDevice); up(secondDevice); await settle();
  assert.equal(firstDevice.ta.value, "prompt 1202");
  assert.equal(secondDevice.ta.value, firstDevice.ta.value);
  assert.ok(calls.api.slice(mark).every(c => c.bid === 7 &&
    c.route.startsWith("sessions/42/events?limit=50&kind=user") && c.cache === "no-store" &&
    !c.route.includes("side_question")), "a node that cannot page asks is asked for prompts alone");
  storedEvents.push(promptEvent(5000, "sent from another device"));
  const walk = firstDevice.composer.history;
  firstDevice.composer.replace(firstDevice.composer.value());
  assert.equal(firstDevice.composer.history, walk, "unchanged reconnect draft preserves the walk");
  for (let i = 1201; i >= 0; i--) {
    up(firstDevice); await settle();
    assert.equal(firstDevice.composer.message(), storedEvents[i].data.text, "prompt " + i);
  }
  assert.equal(firstDevice.ta.value, "same prompt", "the first prompt is reachable");
  const pageCount = calls.api.length - mark;
  up(firstDevice); await settle();
  assert.equal(calls.api.length - mark, pageCount, "the beginning does not fetch forever");
  assert.equal(firstDevice.composer.history.index, 1202);
  for (let i = 0; i < 1203; i++) down(firstDevice);
  assert.equal(firstDevice.composer.value(), "unfinished\n\n" + marker);
  assert.equal(firstDevice.composer.attachments[0], parked, "original staged chip survives the whole walk");
  assert.equal(firstDevice.composer.history, null);
  up(firstDevice); await settle();
  assert.equal(firstDevice.ta.value, "sent from another device", "each new walk refreshes the tail");
  firstDevice.composer.destroy(); secondDevice.composer.destroy();

  /* Older nodes page the ordinary transcript, including empty prompt pages. */
  state.backends[0].capabilities = [];
  const older = makeBox({ bid: 7 });
  storedEvents = [promptEvent(1, "very first"), ...Array.from({ length: 650 }, (_, i) =>
    ({ seq: i + 2, kind: "assistant", data: { text: "reply" } }))];
  mark = calls.api.length;
  up(older); await settle();
  assert.equal(older.ta.value, "very first");
  assert.equal(calls.api.length - mark, 4);
  assert.ok(calls.api.slice(mark).every(c => !c.route.includes("kind=")));
  older.composer.destroy();

  /* A question put with Ask is a message written in this box too: Up
     recalls it in its place among the prompts - here and on a backend that
     pages the two together, and from an older node's unfiltered pages. */
  storedEvents = [promptEvent(1, "build the plate"),
    { seq: 2, kind: "assistant", data: { text: "working on it" } },
    { seq: 3, kind: "side_question", data: { question: "which screws are you using?" } },
    { seq: 4, kind: "side_question_result", data: { answer: "M2.5" } },
    promptEvent(5, "make it thinner"),
    { seq: 6, kind: "side_question", data: { question: "" } },
    { seq: 7, kind: "side_question", data: { text: "not a question" } }];
  for (const [bid, capabilities, route] of [
      [0, null, "&kind=user&kind=side_question"],
      [7, ["session-prompt-history", "session-prompt-history-asks"], "&kind=user&kind=side_question"],
      [7, [], ""]]) {
    if (capabilities) state.backends[0].capabilities = capabilities;
    const asking = makeBox({ bid, sid: 42 });
    mark = calls.api.length;
    up(asking); await settle();
    assert.equal(asking.ta.value, "make it thinner", "an empty or malformed question recalls nothing");
    up(asking); await settle();
    assert.equal(asking.ta.value, "which screws are you using?", "the asked question, in its place");
    up(asking); await settle();
    assert.equal(asking.ta.value, "build the plate");
    assert.ok(calls.api.slice(mark).every(c => route ? c.route.includes(route) :
      !c.route.includes("kind=")), bid + " " + route);
    asking.composer.destroy();
  }

  const offline = makeBox({ bid: 7 });
  offline.composer.replace("offline draft");
  context.backendConnectionAllowed = () => false;
  mark = calls.api.length;
  up(offline); await settle();
  assert.equal(calls.api.length, mark, "recall never probes a backend already marked offline");
  assert.equal(offline.ta.value, "offline draft");
  offline.composer.destroy();
  context.backendConnectionAllowed = () => true;

  /* Pending reads coalesce repeated arrows and never overwrite a later edit,
     draft from another console, send, host transaction, or closed box. */
  for (const action of ["repeat", "down", "type", "composing", "shared", "take", "busy", "destroy", "upload", "remove"]) {
    const box = makeBox({ privateUploads: () => false });
    box.composer.replace("draft\n\n" + marker);
    let release;
    historyRead = () => new Promise(resolve => { release = resolve; });
    mark = calls.api.length;
    up(box);
    const request = calls.api[calls.api.length - 1];
    assert.equal(box.ta.getAttribute("aria-busy"), "true");
    if (action === "repeat") { up(box); up(box); down(box); }
    else if (action === "down") down(box);
    else if (action === "type") type(box.ta, "new edit");
    else if (action === "composing") fire(box.ta, "compositionstart");
    else if (action === "shared") box.composer.replace("remote edit");
    else if (action === "take") box.composer.take();
    else if (action === "busy") box.composer.setBusy(true);
    else if (action === "destroy") box.composer.destroy();
    else if (action === "upload") paste(box.ta);
    else if (action === "remove") box.box.querySelector(".attach-x").onclick();
    const expected = box.composer.value();
    assert.equal(calls.api.length - mark, 1, "one pending history read");
    release({ events: [promptEvent(1, "oldest"), promptEvent(2, "middle"), promptEvent(3, "newest")] });
    await settle();
    if (action === "repeat") assert.equal(box.ta.value, "middle", "rapid Up/Down intentions are preserved");
    else {
      assert.equal(box.composer.value(), expected, action + " survives a late response");
      assert.ok(request.signal.aborted, action + " cancels the read");
    }
    assert.equal(box.ta.getAttribute("aria-busy"), null);
    if (action === "upload") { completeUpload(calls.fetch[calls.fetch.length - 1]); await settle(); }
    if (action !== "destroy") box.composer.destroy();
    historyRead = null;
  }

  /* Recall is a local editing intention before its first response arrives.
     Main's protected drafts keep a peer from cancelling it, and its guarded
     Send must cancel an earlier read even while it retains the editor. */
  const recalling = draftBox("draft-recall");
  recalling.ta.focus();
  let releaseRecall;
  historyRead = () => new Promise(resolve => { releaseRecall = resolve; });
  up(recalling);
  const pendingWalk = recalling.composer.history;
  assert.equal(recalling.composer.locallyEdited, false, "recall is pending before any value change");
  recalling.sync.receive(wire("peer draft during recall", 2));
  assert.equal(recalling.composer.history, pendingWalk, "focused recall survives a conflicting peer draft");
  assert.equal(recalling.ta.value, "shared");
  assert.equal(recalling.sync.conflict, true);
  releaseRecall({ events: [promptEvent(1, "the original prompt")] });
  await settle();
  assert.equal(recalling.ta.value, "the original prompt");
  assert.equal(recalling.sent.filter(frame => frame.type === "draft").length, 0,
    "recall must not overwrite the newer shared draft during a conflict");
  down(recalling);
  assert.equal(recalling.ta.value, "shared", "the parked local draft is restored");
  assert.equal(recalling.sync.server.text, "peer draft during recall");
  recalling.composer.destroy();

  const sendingRecall = draftBox("draft-send-recall");
  up(sendingRecall);
  const recallRequest = calls.api[calls.api.length - 1];
  const pendingSend = { text: sendingRecall.composer.message() };
  sendingRecall.sync.prepareSend(pendingSend, sendingRecall.composer.value());
  assert.ok(recallRequest.signal.aborted, "guarded Send cancels an earlier read before acknowledgement");
  assert.equal(sendingRecall.ta.value, "shared");
  releaseRecall({ events: [promptEvent(1, "must not arrive after Send")] });
  await settle();
  assert.equal(sendingRecall.ta.value, "shared");
  sendingRecall.sync.receive(wire("", 2, "draft-send-recall", pendingSend.draft_client_seq, { consumed: true }));
  assert.equal(sendingRecall.ta.value, "");
  sendingRecall.composer.destroy();
  historyRead = null;

  /* A failed older page retains the displayed prompt and retries the same
     cursor. Repeated text is still two separate positions. */
  const retry = makeBox();
  storedEvents = Array.from({ length: 51 }, (_, i) => promptEvent(i + 1, "entry " + i));
  up(retry); await settle();
  for (let i = 0; i < 49; i++) up(retry);
  historyRead = async () => { throw new Error("connection lost"); };
  up(retry); await settle();
  assert.equal(retry.ta.value, "entry 1");
  assert.match(calls.toasts[calls.toasts.length - 1].text, /Press Up to retry/);
  const failedRoute = calls.api[calls.api.length - 1].route;
  historyRead = null;
  up(retry); await settle();
  assert.equal(calls.api[calls.api.length - 1].route, failedRoute);
  assert.equal(retry.ta.value, "entry 0");
  retry.composer.destroy();

  for (const response of [{ events: [] }, { events: [promptEvent(0, "broken")] }, {}]) {
    const box = makeBox();
    box.composer.replace("keep my draft\n\n" + marker);
    historyRead = async () => response;
    up(box); await settle();
    assert.equal(box.composer.value(), "keep my draft\n\n" + marker);
    assert.equal(box.composer.history, null);
    box.composer.destroy();
  }
  historyRead = null;

  /* a shared value replaces text and chips without persisting anything */
  const edited = b.events.edited;
  const draft = "hello\n\n" + marker;
  b.composer.replace(draft, true);
  assert.equal(b.ta.value, "hello");
  assert.equal(b.ta.selectionStart, 5);
  assert.equal(b.composer.attachments.length, 1);
  assert.equal(b.composer.value(), draft);
  assert.equal(b.events.edited, edited);

  /* a host may refuse files beyond the node's own policy */
  const blocked = makeBox({ uploadsBlocked: () => "Upgrade this node to attach files to tasks" });
  assert.equal(blocked.box.querySelector(".attach-add").disabled, true);
  assert.equal(blocked.box.querySelector(".attach-add").getAttribute("aria-label"),
    "Upgrade this node to attach files to tasks");
  mark = calls.fetch.length;
  paste(blocked.ta);
  assert.equal(calls.fetch.length, mark);
  assert.equal(calls.toasts[calls.toasts.length - 1].text, "Upgrade this node to attach files to tasks");
  fire(blocked.box, "dragenter", { dataTransfer: transfer });
  assert.ok(blocked.box.classList.contains("drop-rejected"));
  fire(blocked.box, "dragleave", {});

  /* a host transaction holds the box */
  b.composer.setBusy(true);
  assert.equal(b.ta.readOnly, true);
  mark = calls.api.length;
  up(b);
  assert.equal(calls.api.length, mark, "a held box cannot start recall");
  assert.equal(b.box.querySelector(".attach-add").disabled, true);
  mark = calls.fetch.length;
  paste(b.ta);
  assert.equal(calls.fetch.length, mark);
  const heldValue = b.composer.value();
  assert.equal(b.box.querySelector(".attach-x").disabled, true);
  b.box.querySelector(".attach-x").onclick();
  assert.equal(b.composer.value(), heldValue, "busy chips cannot be removed, even by a queued click");
  b.composer.renderAttachments();
  assert.equal(b.box.querySelector(".attach-x").disabled, true, "rerenders keep the removal lock");
  b.composer.setBusy(false);
  assert.equal(b.ta.readOnly, false);
  assert.equal(b.box.querySelector(".attach-add").disabled, false);
  assert.equal(b.box.querySelector(".attach-x").disabled, false);

  /* leaving: a cancelled dialog discards, a closing view keeps, in flight is
     discarded when its late answer lands */
  const cancelled = makeBox();
  paste(cancelled.ta);
  const idc = completeUpload(calls.fetch[calls.fetch.length - 1]);
  await settle();
  mark = calls.api.length;
  cancelled.composer.setBusy(true);
  cancelled.composer.destroy({ discardUploads: true });
  assert.deepEqual(deletes(mark), [`sessions/10/upload/${idc}`]);
  assert.equal(Composer.live.has(cancelled.composer), false);
  assert.equal(Composer.of(cancelled.ta), null);
  const view = makeBox();
  paste(view.ta);
  completeUpload(calls.fetch[calls.fetch.length - 1]);
  await settle();
  mark = calls.api.length;
  view.composer.destroy();
  assert.deepEqual(deletes(mark), []);
  const late = makeBox();
  paste(late.ta);
  const pending = calls.fetch[calls.fetch.length - 1];
  mark = calls.api.length;
  late.composer.destroy({ discardUploads: true });
  assert.ok(pending.init.signal.aborted);
  completeUpload(pending);
  await settle();
  assert.deepEqual(deletes(mark), [], "a cancelled upload answers nothing more");
  // one that cannot be cancelled is discarded when its answer comes
  const landed = makeBox();
  paste(landed.ta);
  const landing = calls.fetch[calls.fetch.length - 1];
  landed.composer.attachments[0].controller = null;
  mark = calls.api.length;
  landed.composer.destroy({ discardUploads: true });
  const idl = completeUpload(landing);
  await settle();
  assert.deepEqual(deletes(mark), [`sessions/10/upload/${idl}`]);
  assert.equal(document.listeners.selectionchange.length, Composer.live.size,
    "every live box listens to the caret once; none outlives its box");

  /* Real Ask/Steer handoffs must treat a newly added file like a text edit,
     including uploads with no path yet and shared edits from another device. */
  for (const socket of [false, true]) for (const action of ["ask", "steer"])
    for (const change of ["none", "text", "composing", "uploading", "uploaded", "shared"]) {
      const box = makeBox({ privateUploads: () => false });
      type(box.ta, "Question");
      let release;
      controlHold = new Promise(resolve => { release = resolve; });
      context.backendSupportsSessionControlSocket = () => socket;
      let saves = 0;
      const view = Object.create(SessionView.prototype);
      Object.assign(view, { composer: box.composer, tab: { bid: 0, sid: 10 }, draftReady: true,
        sideQuestion: { ready: true, turn_id: "turn" }, steering: { ready: true, turn_id: "turn" },
        updateAskControl() {}, updateSteerControl() {}, scrollBottom() {}, saveDraft() { saves++; },
        sendActiveTurnControl: (kind, body) => context.api(0, `sessions/10/${kind}`, { body }),
      });
      const pending = view[action]();
      const request = calls.api[calls.api.length - 1];
      assert.equal(request.body[action === "ask" ? "question" : "text"], "Question");
      let upload;
      if (change === "text") type(box.ta, "Next message");
      else if (change === "composing") fire(box.ta, "compositionstart");
      else if (change === "shared") box.composer.replace("Question\n\n" + marker);
      else if (["uploading", "uploaded"].includes(change)) {
        paste(box.ta); upload = calls.fetch[calls.fetch.length - 1];
        if (change === "uploaded") { completeUpload(upload); await settle(); }
      }
      release(); await pending; controlHold = null;
      assert.equal(saves, change === "none" ? 1 : 0, `${action}/${change}: clear only an unchanged draft`);
      if (change === "none") assert.ok(box.composer.isEmpty());
      else if (change === "text") assert.equal(box.ta.value, "Next message");
      else if (change === "composing") {
        assert.equal(box.ta.value, "Question", `${action}: preedit survives acknowledgement`);
        assert.equal(box.composer.composing, true);
        fire(box.ta, "compositionend");
      }
      else {
        assert.equal(box.ta.value, "Question");
        assert.equal(box.composer.attachments.length, 1, `${action}/${change}: unsent chip survives`);
        if (change === "uploading") { completeUpload(upload); await settle(); }
        assert.ok(box.composer.attachments[0].path, "late upload still completes into the retained draft");
      }
      box.composer.destroy();
    }
  /* Steering carries the same completed files as Send, including files with
     no prose. Exercise both transports and preserve every kind of newer edit. */
  const makeSteerView = box => {
    const view = Object.create(SessionView.prototype);
    Object.assign(view, { composer: box.composer, tab: { bid: 0, sid: 10 },
      status: "running", draftReady: true,
      steering: { supported: true, ready: true, turn_id: "attachment-turn" },
      steerBtn: document.createElement("button"),
      updateAskControl() {}, scrollBottom() {}, saves: 0, saveDraft() { this.saves++; },
      sendActiveTurnControl: (kind, body) => context.api(0, `sessions/10/${kind}`, { body }),
    });
    return view;
  };
  const attach = async (box, file = image) => {
    paste(box.ta, file); completeUpload(calls.fetch.at(-1)); await settle();
  };
  const documentFile = { name: "notes (final), v2.txt", size: 5, type: "text/plain" };
  for (const socket of [false, true]) {
    context.backendSupportsSessionControlSocket = () => socket;
    for (const kind of ["file", "image", "mixed"]) {
      const box = makeBox({ privateUploads: () => false }), view = makeSteerView(box);
      if (kind !== "image") await attach(box, documentFile);
      if (kind !== "file") await attach(box);
      if (kind === "mixed") type(box.ta, "  Use these files\n ");
      const message = box.composer.message(), attachments = box.composer.attachments.slice();
      view.updateSteerControl();
      assert.equal(view.steerBtn.disabled, false, `${kind}: completed attachments can steer`);
      const mark = calls.api.length;
      await view.steer();
      const sent = calls.api.slice(mark).find(c => c.route.endsWith("/steer"));
      assert.equal(sent.body.text, message);
      assert.equal(sent.body.expected_turn_id, "attachment-turn");
      assert.ok(box.composer.isEmpty());
      assert.equal(view.saves, 1);
      assert.equal(deletes(mark).length, 0, "sent uploads remain owned by the transcript");
      for (const attachment of attachments.filter(a => a.preview))
        assert.equal(box.composer.sentThumbs.get(attachment.path), attachment.url);
      box.composer.recall(message);
      assert.equal(box.composer.message(), message, "steered files recall as attachments");
      box.composer.destroy();
    }
    for (const change of ["text", "uploading", "uploaded", "removed", "reordered", "shared", "composing", "failure"]) {
      const box = makeBox({ privateUploads: () => false }), view = makeSteerView(box);
      type(box.ta, "Use these files"); await attach(box, documentFile); await attach(box);
      const sent = box.composer.message();
      let release;
      controlHold = new Promise(resolve => { release = resolve; });
      const pending = view.steer();
      assert.equal(view.steerBtn.disabled, true, "an in-flight send disables steering");
      assert.equal(calls.api.at(-1).body.text, sent);
      let upload;
      if (change === "text") type(box.ta, "My next instruction");
      if (change === "uploading" || change === "uploaded") {
        paste(box.ta); upload = calls.fetch.at(-1);
        if (change === "uploaded") { completeUpload(upload); await settle(); }
      }
      if (change === "removed") box.composer.removeAttachment(box.composer.attachments[0]);
      if (change === "reordered") box.composer.attachments.reverse();
      if (change === "shared") box.composer.replace("Peer edit\n\n" + marker);
      if (change === "composing") fire(box.ta, "compositionstart");
      if (change === "failure") controlFailure = "The active turn changed";
      const current = box.composer.value(), chips = box.composer.attachments.slice();
      release(); await pending; controlHold = null; controlFailure = "";
      assert.equal(view.saves, 0, `${change}: the draft was not cleared`);
      assert.equal(box.composer.value(), current);
      assert.deepEqual(box.composer.attachments, chips);
      if (change === "uploading") { completeUpload(upload); await settle(); }
      if (change === "composing") fire(box.ta, "compositionend");
      box.composer.destroy();
    }
    const box = makeBox({ privateUploads: () => false }), view = makeSteerView(box);
    paste(box.ta);
    view.updateSteerControl();
    assert.equal(view.steerBtn.disabled, true);
    assert.match(view.steerBtn.getAttribute("aria-label"), /uploads to finish/);
    const mark = calls.api.length;
    await view.steer();
    assert.equal(calls.api.length, mark, "an unfinished upload is never sent");
    completeUpload(calls.fetch.at(-1)); await settle();
    view.steering.ready = false; view.steering.turn_id = "";
    view.updateSteerControl(); await view.steer();
    assert.equal(view.steerBtn.disabled, true);
    assert.equal(calls.api.length, mark, "finishing an upload cannot steer a completed turn");
    assert.equal(box.composer.attachments.length, 1);
    box.composer.destroy();
  }
  {
    const b = makeBox();
    paste(b.ta);
    const attachment = b.composer.attachments[0];
    b.composer.prepend("Reuse while uploading");
    assert.equal(b.composer.attachments[0], attachment);
    assert.equal(attachment.uploading, true);
    b.composer.destroy();
  }
  // Loop is a chat-host action, not a directive sent to the model. The
  // original draft survives cancellation and newer edits survive acceptance.
  let loopStarted;
  const loopSource = makeBox({ loop: done => { loopStarted = done; } });
  type(loopSource.ta, "Keep this @Loop");
  assert.equal(loopSource.composer.mention.items[0].kind, "new-loop");
  key(loopSource.ta, "Enter");
  assert.equal(loopSource.ta.value, "Keep this @Loop");
  assert.equal(loopSource.events.submit, 0);
  loopSource.ta.blur(); loopSource.ta.focus(); fire(document, "selectionchange");
  assert.equal(loopSource.composer.mention, null, "returning from the loop dialog keeps the menu dismissed");
  assert.equal(loopSource.box.querySelector('.mention-pop').classList.contains('hidden'), true);
  loopSource.ta.setSelectionRange(0, 0); fire(document, "selectionchange");
  loopSource.ta.setSelectionRange(loopSource.ta.value.length, loopSource.ta.value.length);
  fire(document, "selectionchange");
  assert.equal(loopSource.composer.mention.items[0].kind, "new-loop", "leaving and returning to the token offers the shortcut again");
  key(loopSource.ta, "Enter");
  loopStarted(); assert.equal(loopSource.ta.value, "Keep this ");
  type(loopSource.ta, "@Loop"); key(loopSource.ta, "Enter");
  type(loopSource.ta, "A newer draft"); loopStarted();
  assert.equal(loopSource.ta.value, "A newer draft");
  assert.ok(!makeBox().composer.mentionCandidates().some(row => row.kind === "new-loop"));
  loopSource.composer.destroy();
  const remoteLoop = makeBox({ bid: 77, loop() {} });
  state.backends.push({ id: 77, capabilities: [] });
  assert.ok(!remoteLoop.composer.mentionCandidates().some(row => row.kind === 'new-loop'));
  state.backends.at(-1).capabilities.push('session-loops');
  assert.ok(remoteLoop.composer.mentionCandidates().some(row => row.kind === 'new-loop'));
  remoteLoop.composer.destroy(); state.backends.pop();
  // a paused session's "@" list offers no loop: there is nothing to run it in
  let hostPaused = true;
  const pausedLoop = makeBox({ loop() {}, paused: () => hostPaused });
  assert.ok(!pausedLoop.composer.mentionCandidates().some(row => row.kind === "new-loop"));
  hostPaused = false;
  assert.ok(pausedLoop.composer.mentionCandidates().some(row => row.kind === "new-loop"));
  pausedLoop.composer.destroy();

  /* A paused box - its session's working folder is gone - keeps its draft
     but takes no typing or files, and says why on its own status line above
     anything else it would say there; a busy box going idle again does not
     undo the pause, and lifting the pause gives the box back as it was. */
  {
    let held = null;   // the host reads its own box's pause, as the chat does
    const paused = makeBox({ uploadsBlocked: () => held && held.composer.pausedReason ? "Paused" : "" });
    held = paused;
    const row = paused.box.querySelector(".composer-presence");
    const label = row.querySelector(".composer-presence-text");
    type(paused.ta, "Keep this draft");
    paused.composer.showPresence(0, true);
    assert.equal(label.textContent, "Your draft is kept here");
    paused.composer.setPaused("Paused · the working folder is unavailable");
    assert.equal(paused.ta.readOnly, true, "a paused box takes no typing");
    assert.equal(paused.ta.value, "Keep this draft", "and keeps the draft it had");
    assert.ok(paused.box.classList.contains("paused"));
    assert.ok(!row.classList.contains("hidden") && row.classList.contains("paused"));
    assert.equal(label.textContent, "Paused · the working folder is unavailable",
      "the pause is said above a draft's own state");
    assert.ok(!row.querySelector(".composer-draft-review").classList.contains("hidden"),
      "a draft's own button stays beside it");
    assert.equal(paused.composer.attachButton.disabled, true, "and no files");
    paused.composer.showPresence(2);
    assert.equal(label.textContent, "Paused · the working folder is unavailable");
    assert.ok(row.querySelector(".typing-dots").classList.contains("hidden"));
    paused.composer.setBusy(true);
    paused.composer.setBusy(false);
    assert.equal(paused.ta.readOnly, true, "the end of a busy spell is not the end of the pause");
    paused.composer.setPaused("");
    assert.equal(paused.ta.readOnly, false);
    assert.ok(!paused.box.classList.contains("paused") && !row.classList.contains("paused"));
    assert.equal(label.textContent, "Others are typing…", "the line goes back to what it would say");
    assert.equal(paused.composer.attachButton.disabled, false);
    paused.composer.showPresence();
    assert.ok(row.classList.contains("hidden"));
    paused.composer.setPaused("Paused · the working folder is unavailable");
    assert.ok(!row.classList.contains("hidden"), "a pause shows the line on its own");
    paused.composer.destroy();
  }

  const openLoop = (bid = 0) => {
    context.modalNewLoop(bid, 10);
    const d = reviewDialog, form = d.m.querySelector('.loop-form');
    form.requestSubmit = () => form.onsubmit(new FakeEvent('submit'));
    return { d, form, box: Composer.of(d.m.querySelector('#loop-prompt')),
      count: d.m.querySelector('#loop-count'), start: d.m.querySelector('#loop-start'),
      error: d.m.querySelector('.form-error'), send: () => form.requestSubmit() };
  };
  state.engines = [loopEngine('first'), loopEngine('second')];
  let loop = openLoop();
  assert.equal(loop.count.value, '3');
  assert.equal(document.activeElement, loop.box.ta);
  assert.equal(loop.box.host.promptHistory, undefined, 'a dialog never recalls session messages');
  await loop.send(); assert.match(loop.error.textContent, /Enter a prompt/);
  loop.box.set('Repeat this prompt');
  for (const n of ['', '0', '-1', '2.5', '101']) {
    loop.count.value = n; await loop.send(); assert.match(loop.error.textContent, /whole number/);
  }
  loop.count.value = '3';
  paste(loop.box.ta);
  await loop.send(); assert.match(loop.error.textContent, /uploads/);
  completeUpload(calls.fetch.at(-1)); await settle();
  const loopMessage = loop.box.message();
  let releaseLoop; loopHold = new Promise(resolve => { releaseLoop = resolve; });
  mark = calls.api.length;
  const loopPending = loop.send();
  await loop.send();
  assert.equal(calls.api.length, mark + 1, 'a double press submits one batch');
  assert.ok(loop.start.disabled && loop.box.busy && loop.count.disabled);
  assert.equal(calls.api.at(-1).body.text, loopMessage, 'every iteration carries the same attachment markers');
  assert.equal(calls.api.at(-1).body.iterations, 3);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.api.at(-1).body.configurations)),
    Array.from({ length: 3 }, () => ({ engine: 'first', model: 'precise', effort: 'high' })));
  releaseLoop(); await loopPending; loopHold = null;
  assert.equal(loop.d.m.isConnected, false);
  const savedDialog = reviewDialog; loop.d.reopen();
  assert.equal(reviewDialog, savedDialog, 'Forward cannot revive a submitted loop');

  loop = openLoop(); loop.box.set('Keep on refusal');
  loopFailure = Object.assign(new Error('backend busy'), { status: 400 });
  await loop.send();
  assert.equal(loop.box.text(), 'Keep on refusal');
  assert.equal(loop.start.disabled, false);
  assert.match(loop.error.textContent, /backend busy/);
  loopFailure = new Error('reply lost');
  await loop.send();
  assert.equal(loop.start.disabled, true, 'an uncertain response never invites a duplicate batch');
  assert.match(loop.error.textContent, /check the session queue/);
  loop.d.close(); loopFailure = null;
  loop = openLoop();
  paste(loop.box.ta); completeUpload(calls.fetch.at(-1)); await settle();
  mark = calls.api.length;
  loop.d.close(); await settle();
  assert.equal(deletes(mark).length, 1, 'cancelling discards private staged attachments');
  loop.d.reopen();
  assert.equal(reviewDialog.m.querySelector('#loop-prompt').value, '', 'Forward opens a fresh editor');
  reviewDialog.close();

  // One shared configuration by default, or one independently editable row
  // per iteration. Toggling and resizing the batch must not discard edits.
  loop = openLoop();
  const sameLoop = () => loop.d.m.querySelector('#loop-same');
  const loopRows = () => loop.d.m.querySelectorAll('.loop-config-row');
  const chooseLoop = (index, field, value) => {
    const input = loopRows()[index].querySelector('.loop-' + field);
    input.value = value; if (input.onchange) input.onchange();
  };
  const toggleLoop = checked => { sameLoop().checked = checked; sameLoop().onchange(); };
  const resizeLoop = value => { loop.count.value = String(value); loop.count.oninput(); };
  assert.equal(sameLoop().checked, true);
  assert.equal(loopRows().length, 1);
  toggleLoop(false);
  assert.equal(loopRows().length, 3);
  chooseLoop(1, 'engine', 'second');
  assert.equal(loopRows()[1].querySelector('.loop-model').value, 'quick', 'engine change uses its saved defaults');
  assert.equal(loopRows()[1].querySelector('.loop-effort').value, 'low');
  chooseLoop(1, 'model', 'precise');
  assert.equal(loopRows()[1].querySelector('.loop-effort').value, '', 'effort belongs to the selected model');
  chooseLoop(1, 'effort', 'high');
  chooseLoop(2, 'model', 'quick'); chooseLoop(2, 'effort', 'low');
  toggleLoop(true); chooseLoop(0, 'model', 'quick');
  toggleLoop(false);
  assert.equal(loopRows()[1].querySelector('.loop-engine').value, 'second');
  resizeLoop(1); resizeLoop(3);
  assert.equal(loopRows()[2].querySelector('.loop-model').value, 'quick');
  resizeLoop(100); assert.equal(loopRows().length, 100);
  assert.equal(loopRows()[99].querySelector('.loop-model').value, 'quick', 'new rows inherit the shared selection');
  resizeLoop(3);
  const beforeRefresh = loopRows()[1];
  context.rememberEnginePayload(0, { engines: [loopEngine('first'), loopEngine('second')] });
  assert.equal(loopRows()[1], beforeRefresh, 'refresh preserves the row and its controls');
  assert.equal(loopRows()[1].querySelector('.loop-effort').value, 'high');
  loop.box.set('Run with these choices');
  await loop.send();
  assert.deepEqual(JSON.parse(JSON.stringify(calls.api.at(-1).body.configurations)), [
    { engine: 'first', model: 'precise', effort: 'high' },
    { engine: 'second', model: 'precise', effort: 'high' },
    { engine: 'first', model: 'quick', effort: 'low' },
  ]);
  assert.equal(enginePayloadListeners.size, 0, 'closing removes the catalog subscription');

  // A provisional catalog does not turn a saved model into Custom. Once
  // loaded, aliases keep its request spelling; retired values stay visible.
  state.engines = [{ ...loopEngine('first'), allow_custom_model: true, model_catalog_loaded: false,
    model_options: [], effort_options: loopOptions(['', 'high']) }];
  const savedLoopApi = context.api;
  context.api = async (bid, route) => route === 'engines' ? { engines: state.engines } : {};
  loop = openLoop(); await settle();
  assert.equal(loopRows()[0].querySelector('.loop-model').value, 'precise');
  assert.ok(loopRows()[0].querySelector('.loop-custom-wrap').classList.contains('hidden'));
  const aliases = loopEngine('first');
  aliases.model_options[1].value = 'precise-v2'; aliases.model_options[1].aliases = ['precise'];
  context.rememberEnginePayload(0, { engines: [aliases] });
  assert.equal(loopRows()[0].querySelector('.loop-model').value, 'precise');
  assert.equal(loopRows()[0].querySelector('.loop-effort').value, 'high');
  context.rememberEnginePayload(0, { engines: [{ ...aliases, model_options: [] }] });
  loop.box.set('Do not silently replace a retired model');
  await loop.send(); assert.match(loop.error.textContent, /Choose an available/);
  loop.d.close();

  state.engines = [{ ...loopEngine('first'), allow_custom_model: true, effort_options: loopOptions(['', 'high']) }];
  loop = openLoop(); chooseLoop(0, 'model', '__custom__');
  loop.box.set('Custom model'); await loop.send();
  assert.match(loop.error.textContent, /Enter a custom model/);
  const customLoop = loopRows()[0].querySelector('.loop-custom');
  customLoop.value = 'bespoke'; customLoop.oninput();
  context.rememberEnginePayload(0, { engines: [{ ...state.engines[0], model_options: [
    ...state.engines[0].model_options, { value: 'bespoke', label: 'Bespoke', effort_options: loopOptions(['', 'high']) }] }] });
  assert.equal(loopRows()[0].querySelector('.loop-model').value, 'bespoke');
  assert.ok(loopRows()[0].querySelector('.loop-custom-wrap').classList.contains('hidden'));
  loop.d.close();
  context.api = savedLoopApi;

  state.backends.push({ id: 78, capabilities: ['session-loops', 'session-loop-config'] });
  state.engCache[78] = [loopEngine('first'), loopEngine('second')];
  context.sessionViewFor = () => ({ session: { engine: 'first', model: 'precise', effort: 'high' },
    status: 'running', queued: [{ kind: 'engine', engine: 'second', model: 'quick', effort: 'low',
      permission_mode: 'safe', fast_mode: 'off' }, 'Existing work'] });
  loop = openLoop(78);
  assert.equal(loopRows()[0].querySelector('.loop-engine').value, 'second', 'initial choices follow the queue tail');
  loop.box.set('Remote loop'); await loop.send();
  assert.equal(calls.api.at(-1).bid, 78);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.api.at(-1).body.configurations)),
    Array.from({ length: 3 }, () => ({ engine: 'second', model: 'quick', effort: 'low' })));
  state.backends.at(-1).capabilities = ['session-loops'];
  loop = openLoop(78);
  assert.ok(loop.d.m.querySelector('.loop-configs').classList.contains('hidden'));
  loop.box.set('Basic loop on an older node'); await loop.send();
  assert.equal('configurations' in calls.api.at(-1).body, false, 'an older backend receives only the basic contract');
  state.backends.pop(); delete state.engCache[78];
  console.log("PASS: shared prompt box keys, mentions, attachments, recall, replacements, controls and loop dialog validation, submission, cleanup and retry guards");

  /* ---- folder paths: "./" and "../" ---- */
  {
    const at = (text, caret = text.length, end = caret) =>
      JSON.parse(JSON.stringify(composerFolderContext(text, caret, end)));
    assert.deepEqual(at("./"), { start: 0, dir: "./", filter: "" });
    assert.deepEqual(at("look at ../src/pu"), { start: 8, dir: "../src/", filter: "pu" });
    assert.deepEqual(at("(./a"), { start: 1, dir: "./", filter: "a" }, "an opening bracket starts a word");
    assert.deepEqual(at("x\n../"), { start: 2, dir: "../", filter: "" });
    for (const text of ["a./b", "http://x/./", ".../", "./a b", "../ and"])
      assert.equal(at(text), null, `${JSON.stringify(text)} is not a folder being named`);
    assert.equal(at("./src", 1, 3), null, "a selection is not a caret");
    assert.equal(at("." + "/x".repeat(600)), null, "an over-long word is not a path");
    assert.deepEqual(at("./src/ more", 6), { start: 0, dir: "./src/", filter: "" }, "the caret ends the word");
    for (const [dir, up] of [["./", "../"], ["./src/", "./"], ["../", "../../"], ["../a/b/", "../a/"],
                             ["./a/../b/", "./"], ["./../", "../../"], ["../../", "../../../"]])
      assert.equal(folderParentPath(dir), up, `${dir} goes up to ${up}`);
    assert.deepEqual(JSON.parse(JSON.stringify(folderMatches([".git", "api", "Apps", "docs"], ""))),
      ["api", "Apps", "docs"], "hidden folders wait for a dot");
    assert.deepEqual(JSON.parse(JSON.stringify(folderMatches([".git", "api", "Apps", "docs"], "AP"))),
      ["api", "Apps"], "a typed name is a prefix, whatever its case");
    assert.deepEqual(JSON.parse(JSON.stringify(folderMatches([".git", ".github", "api"], ".git"))),
      [".git", ".github"]);

    const choices = box => [...box.box.querySelectorAll(".mention-item")].filter(row => !row.classList.contains("quiet"));
    const rows = box => choices(box).map(row => ({
      label: row.querySelector(".mention-label").textContent,
      hint: row.querySelector(".mention-hint") ? row.querySelector(".mention-hint").textContent : "",
      lit: row.classList.contains("sel") }));
    const labels = box => rows(box).map(row => row.label);
    const open = box => !box.composer.mentionEl.classList.contains("hidden");
    const head = box => box.box.querySelector(".mention-path").textContent.replace(/\u200e/g, "");
    const note = box => (box.box.querySelector(".mention-item.quiet .mention-label") || {}).textContent || "";
    const typeAt = async (b, text) => { b.ta.focus(); type(b.ta, text); await settle(); };

    const b = makeBox({ directory: () => ({ bid: 0, path: "/home/mira/harbor" }) });
    folderReads.length = 0;
    b.ta.focus(); type(b.ta, "./");
    assert.equal(open(b), false, "nothing shows before the folder has answered");
    await settle();
    assert.deepEqual(JSON.parse(JSON.stringify(folderReads)),
      [{ bid: 0, path: "/home/mira/harbor/./", hidden: "1" }], "one read of the folder, hidden ones included");
    assert.equal(open(b), true);
    assert.equal(b.composer.mentionEl.getAttribute("aria-label"), "Folders");
    assert.equal(head(b), "/home/mira/harbor", "the head names the folder listed");
    assert.deepEqual(JSON.parse(JSON.stringify(rows(b))), [
      { label: "..", hint: "mira", lit: false }, { label: "api", hint: "", lit: false },
      { label: "apps", hint: "", lit: false }, { label: "docs", hint: "", lit: false },
      { label: "web", hint: "", lit: false }], "folders only, the way up first, nothing lit");
    // Enter with nothing lit is a send, never a pick
    let sent = b.events.submit;
    key(b.ta, "Enter");
    assert.equal(b.events.submit, sent + 1, "Enter sends while no row is lit");
    assert.equal(b.ta.value, "./");
    // the arrows light a row; Enter then takes it and the list moves into that folder
    key(b.ta, "ArrowDown"); key(b.ta, "ArrowDown"); key(b.ta, "ArrowDown"); key(b.ta, "ArrowDown");
    assert.deepEqual(rows(b).filter(row => row.lit).map(row => row.label), ["docs"]);
    let release; folderHold = new Promise(resolve => { release = resolve; });
    sent = b.events.submit;
    key(b.ta, "Enter");
    assert.equal(b.events.submit, sent, "a lit row is a pick, not a send");
    assert.equal(b.ta.value, "./docs/", "a folder adds its name and a slash, with no space after it");
    assert.equal(b.ta.selectionStart, 7);
    assert.equal(open(b), true, "moving folders keeps the list");
    assert.deepEqual(labels(b), [], "the last folder's rows are gone while the next one loads");
    assert.equal(note(b), "Loading…");
    folderHold = null; release(); await settle();
    assert.equal(head(b), "/home/mira/harbor/docs");
    assert.deepEqual(labels(b), ["..", "api", "guides"]);
    assert.equal(rows(b).some(row => row.lit), false, "a new folder opens with nothing lit");
    // a typed name filters; Tab completes it
    await typeAt(b, "./docs/gu");
    assert.deepEqual(labels(b), ["guides"], "no way up once a name is typed");
    key(b.ta, "Tab");
    assert.equal(b.ta.value, "./docs/guides/");
    await typeAt(b, "./docs/zz");
    assert.equal(open(b), false, "a name no folder starts with closes the list");
    // ".." steps up the way a person writes it
    await typeAt(b, "./docs/");
    key(b.ta, "ArrowDown"); key(b.ta, "Enter");
    assert.equal(b.ta.value, "./");
    await settle();
    key(b.ta, "ArrowUp");
    assert.deepEqual(rows(b).filter(row => row.lit).map(row => row.label), ["web"], "Up from nothing lights the last row");
    key(b.ta, "ArrowDown");   // wraps to ".."
    key(b.ta, "Enter");
    assert.equal(b.ta.value, "../");
    await settle();
    assert.equal(head(b), "/home/mira");
    assert.deepEqual(labels(b), ["..", "harbor", "notes"]);
    // a click picks as well, from the text around it
    await typeAt(b, "see ../ please");
    b.ta.selectionStart = b.ta.selectionEnd = 7; fire(b.ta, "input"); await settle();
    choices(b)[2].onclick();
    assert.equal(b.ta.value, "see ../notes/ please", "the rest of the sentence stays");
    // hidden folders wait for a dot; Tab with nothing typed lights the first row
    await typeAt(b, "./");
    assert.equal(labels(b).includes(".git"), false);
    key(b.ta, "Tab");
    assert.equal(b.ta.value, "./");
    assert.deepEqual(rows(b).filter(row => row.lit).map(row => row.label), [".."]);
    await typeAt(b, "./.g");
    assert.deepEqual(labels(b), [".git"]);
    // Escape leaves this path alone until the caret leaves it
    await typeAt(b, "./a");
    key(b.ta, "Escape");
    assert.equal(open(b), false);
    await typeAt(b, "./ap");
    assert.equal(open(b), false, "the dismissed path stays quiet while it is typed on");
    await typeAt(b, "./ap ");
    await typeAt(b, "./ap ./");
    assert.equal(open(b), true, "a new path opens again");
    // a folder that cannot be read, and a file written as a folder, show nothing
    await typeAt(b, "./nope/");
    assert.equal(open(b), false);
    await typeAt(b, "./readme.md/");
    assert.equal(open(b), false, "a file is not a folder, even where the route lists its parent");
    // the "@" list keeps its place
    await typeAt(b, "@Brow");
    assert.notEqual(b.composer.mentionEl.getAttribute("aria-label"), "Folders");
    // the root has no way up
    const top = makeBox({ directory: () => ({ bid: 0, path: "/" }) });
    await typeAt(top, "./");
    assert.deepEqual(labels(top), [".cache", "home", "srv"].filter(name => !name.startsWith(".")));
    // an empty folder says so
    await typeAt(b, "./docs/api/");
    assert.deepEqual(labels(b), [".."]);
    assert.equal(note(b), "No folders here");
    b.composer.destroy(); top.composer.destroy();

    // with no host answer, "./" is the session's own directory
    const realView = context.sessionViewFor, realWorkspace = context.sessionWorkspace;
    context.sessionViewFor = () => ({ status: "idle", queued: [], session: { id: 10, cwd: "/srv/app" } });
    const own = makeBox();
    folderReads.length = 0;
    await typeAt(own, "./");
    assert.deepEqual(JSON.parse(JSON.stringify(folderReads.map(read => [read.bid, read.path]))),
      [[0, "/srv/app/./"]]);
    assert.deepEqual(labels(own), ["..", "lib"]);
    own.composer.destroy();
    // a linked workspace is listed on the backend holding its files
    context.sessionViewFor = () => ({ session: { id: 10, cwd: "/data/proj",
      workspace: { root: "/data/proj", node: "files" } } });
    context.sessionWorkspace = session => session.workspace || null;
    const linked = makeBox({}, {});
    folderReads.length = 0;
    await typeAt(linked, "./");
    assert.equal(folderReads.length, 0, "no link known, nothing listed");
    context.linkForSession = () => ({ ws_backend: 3 });
    await typeAt(linked, "./ ./");
    assert.deepEqual(JSON.parse(JSON.stringify(folderReads.map(read => [read.bid, read.path]))),
      [[3, "/data/proj/./"]]);
    linked.composer.destroy();
    context.linkForSession = () => null;
    // a missing scratch copy, or a box with no session, lists nothing
    context.sessionViewFor = () => ({ session: { id: 10, cwd: "/srv/app", workspace_missing: true } });
    const missing = makeBox();
    folderReads.length = 0;
    await typeAt(missing, "./");
    assert.equal(folderReads.length, 0);
    missing.composer.destroy();
    const none = makeBox({ sid: null });
    await typeAt(none, "./");
    assert.equal(folderReads.length, 0);
    none.composer.destroy();
    context.sessionViewFor = realView; context.sessionWorkspace = realWorkspace;
  }
  /* ---- marks on a waiting picture ---- */
  {
    const rendered = [];
    let renderFail = null;
    context.imageWithMarks = (url, marks) => {
      rendered.push({ url, marks: JSON.parse(JSON.stringify(marks)) });
      return renderFail ? Promise.reject(renderFail) : Promise.resolve({ size: 99, type: "image/png" });
    };
    const boxMark = { kind: "box", w: 6, x: 28, y: 22, width: 24, height: 16, r: 8 };
    const arrow = { kind: "arrow", w: 6, x1: 90, y1: 90, x2: 50, y2: 50 };
    const b = makeBox({ directory: () => null });
    b.ta.focus(); type(b.ta, "Look here");
    const from = calls.fetch.length, apiFrom = calls.api.length;
    paste(b.ta);
    const base = b.composer.attachments[0];
    assert.equal(b.box.querySelector(".attach-view")._marking.attachment, base,
      "the first thumbnail offers the drawing tools before any upload response");
    assert.equal(b.composer.markable(base), true);
    const baseId = completeUpload(calls.fetch[from]);
    await settle();
    assert.equal(b.composer.markable(base), true);
    const view = b.box.querySelector(".attach-view");
    assert.ok(view._marking && view._marking.attachment === base && view._marking.composer === b.composer,
      "the thumbnail carries what the viewer needs to mark it");
    assert.deepEqual(JSON.parse(JSON.stringify(view._marking.marks)), []);
    assert.equal(view._marking.source, "", "an unmarked picture opens as itself");
    assert.deepEqual(JSON.parse(JSON.stringify(view._stored)), { bid: 0, path: base.path },
      "and says where the node stores it");
    assert.equal(calls.fetch[from].init.headers["X-Puppy-Original"], undefined, "a picture of its own names no original");

    // the marked copy takes the picture's place at once, and a send waits for it
    assert.equal(b.composer.applyMarks(base, [boxMark]), true);
    let marked = b.composer.attachments[0];
    assert.ok(marked !== base && marked.original === base && marked.uploading);
    assert.equal(b.composer.attachments.length, 1);
    assert.equal(marked.name, "shot-marked.png");
    assert.equal(b.composer.sendBlocker(), "Wait for file uploads to finish");
    await settle();
    assert.deepEqual(rendered.at(-1), { url: base.url, marks: [boxMark] }, "drawn from the picture itself");
    const upload = calls.fetch.at(-1);
    assert.equal(upload.init.headers["Content-Type"], "image/png");
    assert.equal(upload.init.headers["X-Puppy-Filename"], "shot-marked.png");
    assert.equal(upload.init.headers["X-Puppy-Original"], baseId, "the node is told what the copy was drawn on");
    const markedId = completeUpload(upload);
    await settle();
    assert.equal(b.composer.sendBlocker(), "");
    assert.ok(b.composer.message().includes(`/${markedId}/shot-marked.png`) &&
      !b.composer.message().includes(`/${baseId}/`), "the message carries the marked copy alone");
    assert.deepEqual(deletes(apiFrom), [], "the picture under the marks is kept for the next change");
    const markedView = b.box.querySelector(".attach-view");
    assert.deepEqual(JSON.parse(JSON.stringify(markedView._marking.marks)), [boxMark]);
    assert.equal(markedView._marking.source, base.url, "a marked picture opens as it was, its marks laid over it");
    assert.equal(markedView._marking.name, "shot.png", "under its own name");
    assert.equal(markedView._stored.path, base.path, "and an original is asked for by the picture it opens");

    // marked again: drawn from the original, the earlier copy spent once the new one lands
    b.composer.applyMarks(marked, [boxMark, arrow]);
    const again = b.composer.attachments[0];
    assert.ok(again.original === base && again.previous === marked);
    await settle();
    assert.deepEqual(rendered.at(-1), { url: base.url, marks: [boxMark, arrow] });
    assert.equal(calls.fetch.at(-1).init.headers["X-Puppy-Original"], baseId, "the same picture under both");
    completeUpload(calls.fetch.at(-1));
    await settle();
    assert.deepEqual(deletes(apiFrom), [`sessions/10/upload/${markedId}`], "the earlier marked copy goes");
    assert.ok(again.previous === null && !base.removed);

    // no marks left: the picture comes back as it was
    const againId = again.uploadId;
    assert.equal(b.composer.applyMarks(again, []), true);
    assert.ok(b.composer.attachments[0] === base && !base.removed);
    assert.ok(deletes(apiFrom).includes(`sessions/10/upload/${againId}`));
    assert.equal(b.composer.applyMarks(base, []), false, "an unmarked picture has nothing to take back");

    // a copy that cannot be drawn, or uploaded, leaves the box as it was and says so
    calls.toasts.length = 0;
    renderFail = new Error("the picture could not be read");
    b.composer.applyMarks(base, [boxMark]);
    await settle();
    renderFail = null;
    assert.ok(b.composer.attachments[0] === base && !base.removed);
    assert.deepEqual(calls.toasts.map(t => t.text), ["Could not mark shot.png · the picture could not be read"]);
    b.composer.applyMarks(base, [boxMark]);
    await settle();
    calls.fetch.at(-1).resolve({ ok: false, status: 413, json: async () => ({ error: "too large" }) });
    await settle();
    assert.ok(b.composer.attachments[0] === base && !base.removed);
    assert.equal(calls.toasts.at(-1).text, "Could not mark shot.png · too large");
    assert.equal(b.composer.sendBlocker(), "");

    // removing a marked picture takes the one under its marks with it
    b.composer.applyMarks(base, [arrow]);
    await settle();
    const lastId = completeUpload(calls.fetch.at(-1));
    await settle();
    const removedAt = deletes(apiFrom).length;
    b.box.querySelector(".attach-x").onclick();
    assert.equal(b.composer.attachments.length, 0);
    assert.deepEqual(deletes(apiFrom).slice(removedAt), [`sessions/10/upload/${lastId}`],
      "the marked copy first: the node keeps a picture while a marked copy of it is stored");
    await settle();
    assert.deepEqual(deletes(apiFrom).slice(removedAt),
      [`sessions/10/upload/${lastId}`, `sessions/10/upload/${baseId}`], "then the picture under it");

    // a picture the node kept under a copy marked by another page: the viewer
    // reverts to it and it takes the copy's place, owned by nobody here
    const kept = { url: "/api/kept", path: "/srv/data/uploads/10/1700000000000-00000000aa/tunnel.jpg",
                   name: "tunnel.jpg", size: 12, contentType: "image/jpeg" };
    const reload = async () => {
      paste(b.ta);
      const copy = b.composer.attachments.at(-1);
      const id = completeUpload(calls.fetch.at(-1));
      await settle();
      return [copy, id];
    };
    const [copy, copyId] = await reload();
    let at = deletes(apiFrom).length;
    assert.equal(b.composer.applyMarks(copy, [], kept), true);
    const back = b.composer.attachments[0];
    assert.ok(back.path === kept.path && back.name === "tunnel.jpg" && back.uploadId === "" && copy.removed);
    assert.ok(b.composer.message().includes(`[image attached: ${kept.path} `), "the message carries the original");
    assert.deepEqual(deletes(apiFrom).slice(at), [`sessions/10/upload/${copyId}`]);
    b.composer.removeAttachment(back);
    await settle();
    assert.equal(deletes(apiFrom).length, at + 1, "a picture this box never uploaded is not its to delete");
    // reverted and marked again: the marks go on the original, and the copy it replaces goes once they land
    const [second, secondId] = await reload();
    at = deletes(apiFrom).length;
    assert.equal(b.composer.applyMarks(second, [arrow], kept), true);
    const remarked = b.composer.attachments[0];
    assert.ok(remarked.original.path === kept.path && remarked.previous === second && !second.removed);
    assert.equal(remarked.name, "tunnel-marked.png");
    await settle();
    assert.equal(calls.fetch.at(-1).init.headers["X-Puppy-Original"], "1700000000000-00000000aa");
    completeUpload(calls.fetch.at(-1));
    await settle();
    assert.deepEqual(deletes(apiFrom).slice(at), [`sessions/10/upload/${secondId}`]);
    assert.ok(second.removed && !remarked.original.removed && remarked.previous === null);
    b.composer.removeAttachment(remarked);
    await settle();
    // a copy marked here on top of an earlier page's marks, then reverted to what was under both
    const [layered] = await reload();
    b.composer.applyMarks(layered, [boxMark]);
    await settle();
    const layeredId = completeUpload(calls.fetch.at(-1));
    await settle();
    at = deletes(apiFrom).length;
    const top = b.composer.attachments[0];
    assert.equal(b.composer.applyMarks(top, [], kept), true);
    assert.ok(top.removed && layered.removed && b.composer.attachments[0].path === kept.path);
    await settle();
    assert.deepEqual(deletes(apiFrom).slice(at),
      [`sessions/10/upload/${layeredId}`, `sessions/10/upload/${layered.uploadId}`], "both marked copies go, in that order");
    b.composer.removeAttachment(b.composer.attachments[0]);

    // let go while a new marked copy is on its way: the one it replaces goes, then the picture under both
    const [held, heldId] = await reload();
    b.composer.applyMarks(held, [boxMark]);
    await settle();
    const heldCopy = completeUpload(calls.fetch.at(-1));
    await settle();
    b.composer.applyMarks(b.composer.attachments[0], [boxMark, arrow]);
    await settle();
    at = deletes(apiFrom).length;
    b.composer.removeAttachment(b.composer.attachments[0]);
    assert.deepEqual(deletes(apiFrom).slice(at), [`sessions/10/upload/${heldCopy}`]);
    await settle();
    assert.deepEqual(deletes(apiFrom).slice(at), [`sessions/10/upload/${heldCopy}`, `sessions/10/upload/${heldId}`],
      "the picture last, when no copy of it is stored");

    // a picture of another conversation, recalled here, is not this node session's to name
    b.composer.replace("[image attached: /srv/data/uploads/77/1700000000000-00000000bb/other.png — view it with your image/file tools]");
    const foreign = b.composer.attachments[0];
    assert.equal(foreign.path, "/srv/data/uploads/77/1700000000000-00000000bb/other.png");
    b.composer.applyMarks(foreign, [boxMark]);
    await settle();
    assert.equal(calls.fetch.at(-1).init.headers["X-Puppy-Original"], undefined);
    completeUpload(calls.fetch.at(-1));
    await settle();
    b.composer.removeAttachment(b.composer.attachments[0]);
    await settle();
    b.composer.replace("");

    // a sent marked picture leaves its original with the node, to look at; a busy box marks nothing
    paste(b.ta);
    const next = b.composer.attachments[0];
    const nextId = completeUpload(calls.fetch.at(-1));
    await settle();
    b.composer.applyMarks(next, [boxMark]);
    await settle();
    completeUpload(calls.fetch.at(-1));
    await settle();
    b.composer.take();
    await settle();
    assert.ok(next.removed && !deletes(apiFrom).includes(`sessions/10/upload/${nextId}`),
      "the box lets it go and the node keeps it");
    paste(b.ta);
    completeUpload(calls.fetch.at(-1));
    await settle();
    b.composer.setBusy(true);
    assert.equal(b.composer.markable(b.composer.attachments[0]), false);
    assert.equal(b.composer.applyMarks(b.composer.attachments[0], [boxMark]), false);
    b.composer.setBusy(false);
    b.composer.destroy();
    // a cancelled dialog lets go of everything, the marked copy before its picture
    const cancelled = makeBox({ directory: () => null });
    paste(cancelled.ta);
    const cancelledId = completeUpload(calls.fetch.at(-1));
    await settle();
    cancelled.composer.applyMarks(cancelled.composer.attachments[0], [boxMark]);
    await settle();
    const cancelledCopy = completeUpload(calls.fetch.at(-1));
    await settle();
    at = deletes(apiFrom).length;
    cancelled.composer.destroy({ discardUploads: true });
    assert.deepEqual(deletes(apiFrom).slice(at), [`sessions/10/upload/${cancelledCopy}`]);
    await settle();
    assert.deepEqual(deletes(apiFrom).slice(at),
      [`sessions/10/upload/${cancelledCopy}`, `sessions/10/upload/${cancelledId}`]);

    // Close the viewer with marks before the node answers for the picture.
    const early = makeBox(), prompt = early.composer;
    const staged = () => prompt.attachments[0];
    const figure = () => early.box.querySelector(".attach-percent").textContent;
    paste(early.ta);
    const initial = staged(), sending = calls.fetch.at(-1), count = calls.fetch.length;
    sending.progress(1, 4);
    assert.ok(prompt.applyMarks(initial, [boxMark]));
    await settle();
    assert.equal(figure(), "25%");
    sending.progress(3, 4);
    assert.equal(figure(), "75%", "the chip still counts the original's upload");
    assert.ok(staged().ownsUrl && staged().url !== initial.url, "the marked preview is already drawn");
    const editing = early.box.querySelector(".attach-view")._marking;
    assert.equal(editing.source, initial.url);
    assert.deepEqual(JSON.parse(JSON.stringify(editing.marks)), [boxMark]);
    assert.ok(prompt.applyMarks(editing.attachment, [boxMark, arrow]));
    await settle();
    assert.ok(editing.attachment.removed && !initial.removed && !sending.init.signal.aborted);
    assert.equal(calls.fetch.length, count, "no copy goes before the original has an id");
    assert.ok(prompt.sendBlocker() && !prompt.value());
    const initialId = completeUpload(sending);
    await settle();
    assert.equal(calls.fetch.length, count + 1, "only the latest drawing goes");
    const drawing = calls.fetch.at(-1);
    assert.equal(drawing.init.headers["X-Puppy-Original"], initialId);
    assert.deepEqual(rendered.at(-1), { url: initial.url, marks: [boxMark, arrow] });
    assert.ok(prompt.sendBlocker() && !prompt.value(), "no unmarked draft between the two uploads");
    drawing.progress(1, 3);
    assert.equal(figure(), "33%");
    const drawingId = completeUpload(drawing);
    await settle();
    assert.ok(!prompt.sendBlocker() && prompt.message().includes(drawingId) && !prompt.message().includes(initialId));

    // Editing again while a replacement is on the wire keeps the last saved copy for recovery.
    const saved = staged();
    prompt.applyMarks(saved, [boxMark]);
    await settle();
    const superseded = calls.fetch.at(-1);
    prompt.applyMarks(staged(), [arrow]);
    await settle();
    assert.ok(superseded.init.signal.aborted && !saved.removed && !initial.removed);
    calls.fetch.at(-1).fail();
    await settle();
    assert.equal(staged(), saved);
    assert.ok(!prompt.sendBlocker());
    prompt.removeAttachment(saved);
    await settle();

    // A reply can arrive while prompt history has the draft put aside.
    storedEvents = [promptEvent(1, "an older prompt")];
    for (const failOriginal of [true, false]) {
      paste(early.ta);
      const picture = staged(), request = calls.fetch.at(-1);
      prompt.applyMarks(picture, [boxMark]);
      up(early);
      await settle();
      assert.equal(prompt.value(), "an older prompt");
      if (failOriginal) request.fail();
      else {
        completeUpload(request);
        await settle();
        calls.fetch.at(-1).fail();
      }
      await settle();
      down(early);
      assert.equal(prompt.sendBlocker(), "");
      if (failOriginal) assert.ok(prompt.isEmpty());
      else assert.ok(prompt.take().includes(picture.path));
    }

    for (const end of ["undo", "remove", "failure", "draw failure", "destroy"]) {
      paste(early.ta);
      const picture = staged(), request = calls.fetch.at(-1);
      const before = calls.fetch.length, notices = calls.toasts.length;
      if (end === "draw failure") renderFail = new Error("could not draw");
      prompt.applyMarks(picture, [boxMark]);
      await settle();
      renderFail = null;
      if (end === "failure") request.fail();
      else if (end === "remove") prompt.removeAttachment(staged());
      else if (end === "destroy") prompt.destroy({ discardUploads: true });
      else {
        if (end === "undo") prompt.applyMarks(staged(), []);
        assert.ok(staged() === picture && !request.init.signal.aborted && prompt.sendBlocker());
        completeUpload(request);
      }
      await settle();
      assert.equal(calls.fetch.length, before, end + " leaves no copy to upload");
      assert.equal(calls.toasts.length - notices, end.includes("failure") ? 1 : 0, end);
      assert.equal(prompt.sendBlocker(), "", end);
      if (end === "undo" || end === "draw failure") assert.ok(prompt.take().includes(picture.path));
      else assert.ok(picture.removed && prompt.isEmpty(), end);
    }
    delete context.imageWithMarks;
  }
  console.log("PASS: marks on a waiting picture: a marked PNG takes its place at once and a send waits for it, the " +
              "picture under the marks is kept to mark again or to come back - the node's own where an earlier page " +
              "drew them - failures leave the box as it was, removing lets the copy and then the kept picture go, " +
              "and sending leaves it with the node");

  /* An AVIF - a picture no engine reads - is drawn by the box and goes to
     the node as a PNG (a JPEG where the PNG would pass the upload limit),
     a picture like any other from then on; one the browser cannot draw or
     that fits neither way goes as the file it is, and says so. */
  {
    const decode = { fail: false, width: 48, height: 32 };
    const sizes = { "image/png": 900, "image/jpeg": 300 };
    const drawn = [];
    class FakeImage {
      set src(url) {
        this._src = url;
        setImmediate(() => {
          if (decode.fail) { this.onerror(); return; }
          this.naturalWidth = decode.width; this.naturalHeight = decode.height;
          this.onload();
        });
      }
      get src() { return this._src; }
    }
    context.Image = FakeImage;
    const savedContext = FakeElement.prototype.getContext, savedBlob = FakeElement.prototype.toBlob;
    FakeElement.prototype.getContext = function () {
      const canvas = this;
      const ctx = {
        globalCompositeOperation: "source-over", fillStyle: "",
        drawImage: (img, x, y) => drawn.push(["draw", img._src, x, y, canvas.width, canvas.height]),
        fillRect: (x, y, w, h) => drawn.push(["fill", ctx.globalCompositeOperation, ctx.fillStyle, x, y, w, h]),
      };
      return ctx;
    };
    FakeElement.prototype.toBlob = function (done, type, quality) {
      drawn.push(["encode", type, quality]);
      setImmediate(() => done({ type, size: sizes[type], width: this.width, height: this.height }));
    };
    const limitBefore = state.uploadSettings;
    const avif = (name = "41k4qfq-GIL._AC_SX679_.avif", type = "image/avif") => ({ name, size: 358, type });
    const box = makeBox();

    // drawn and sent as a PNG of the picture at its own size
    let from = calls.fetch.length;
    paste(box.ta, avif());
    let chip = box.box.querySelector(".attach-chip");
    assert.ok(chip.classList.contains("image") && chip.classList.contains("uploading"),
      "a picture with its thumbnail at once, uploading");
    assert.equal(calls.fetch.length, from, "nothing goes until the copy is drawn");
    assert.equal(box.composer.sendBlocker(), "Wait for file uploads to finish");
    await settle();
    assert.equal(calls.fetch.length, from + 1);
    let upload = calls.fetch.at(-1);
    assert.equal(decodeURIComponent(upload.init.headers["X-Puppy-Filename"]), "41k4qfq-GIL._AC_SX679_.png");
    assert.equal(upload.init.headers["Content-Type"], "image/png");
    assert.equal(upload.init.headers["X-Puppy-Size"], "900");
    assert.equal(upload.init.body.type, "image/png", "the copy is what goes, not the AVIF");
    assert.deepEqual(drawn.map(step => step.slice(0, 2)),
      [["draw", drawn[0][1]], ["encode", "image/png"]], "drawn once, encoded once");
    assert.deepEqual(drawn[0].slice(2), [0, 0, 48, 32], "at the picture's own size");
    const staged = box.composer.attachments[0];
    assert.equal(staged.preview, true);
    assert.equal(staged.name, "41k4qfq-GIL._AC_SX679_.png");
    assert.equal(staged.contentType, "image/png");
    assert.ok(staged.url.startsWith("blob:") && staged.url !== drawn[0][1], "the preview is the copy's own");
    let id = completeUpload(upload);
    await settle();
    assert.equal(box.composer.message(),
      `[image attached: /srv/data/uploads/10/${id}/41k4qfq-GIL._AC_SX679_.png — view it with your image/file tools]`);
    chip = box.box.querySelector(".attach-chip");
    assert.ok(chip.classList.contains("image") && !chip.classList.contains("uploading"));
    assert.equal(box.composer.markable(staged), true, "it takes marks like any staged picture");
    box.composer.take();

    // Marks made during conversion must use the converted pixels and upload id.
    const savedMarks = context.imageWithMarks;
    let markedFrom = "";
    context.imageWithMarks = async url => { markedFrom = url; return { size: 12, type: "image/png" }; };
    paste(box.ta, avif("map.avif"));
    const converting = box.composer.attachments[0], avifUrl = converting.url;
    assert.ok(box.composer.applyMarks(converting, [{ kind: "box" }]));
    assert.equal(markedFrom, "");
    await settle();
    assert.ok(markedFrom === converting.url && markedFrom !== avifUrl);
    id = completeUpload(calls.fetch.at(-1));
    await settle();
    assert.equal(calls.fetch.at(-1).init.headers["X-Puppy-Original"], id);
    completeUpload(calls.fetch.at(-1));
    await settle();
    assert.ok(box.composer.take().includes("/map-marked.png"));
    context.imageWithMarks = savedMarks;

    // a file with no type is known by its name; any other unknown type is a file
    drawn.length = 0;
    paste(box.ta, avif("render.AVIF", ""));
    await settle();
    assert.equal(decodeURIComponent(calls.fetch.at(-1).init.headers["X-Puppy-Filename"]), "render.png");
    completeUpload(calls.fetch.at(-1));
    await settle();
    box.composer.take();
    from = calls.fetch.length;
    paste(box.ta, { name: "scan.tiff", size: 5, type: "image/tiff" });
    assert.equal(calls.fetch.length, from + 1, "not a picture the box converts: it goes at once");
    assert.equal(calls.fetch.at(-1).init.headers["Content-Type"], "image/tiff");
    completeUpload(calls.fetch.at(-1));
    await settle();
    box.composer.take();

    // a PNG past the upload limit: a JPEG, see-through parts on white
    drawn.length = 0;
    box.composer.uploadPolicy = { enabled: true, max_file_size_mb: 1, max_file_size_bytes: 600 };
    paste(box.ta, avif("hero.avif"));
    await settle();
    upload = calls.fetch.at(-1);
    assert.equal(decodeURIComponent(upload.init.headers["X-Puppy-Filename"]), "hero.jpg");
    assert.equal(upload.init.headers["Content-Type"], "image/jpeg");
    assert.deepEqual(drawn.slice(1).map(step => step.slice(0, 3)),
      [["encode", "image/png", undefined], ["fill", "destination-over", "#fff"], ["encode", "image/jpeg", 0.92]]);
    id = completeUpload(upload);
    await settle();
    assert.ok(box.composer.message().startsWith(`[image attached: /srv/data/uploads/10/${id}/hero.jpg`));
    box.composer.take();

    // fits neither way: the AVIF as it is, a file, with the reason
    sizes["image/jpeg"] = 700;
    let toasts = calls.toasts.length;
    paste(box.ta, avif("huge.avif"));
    assert.ok(box.composer.applyMarks(box.composer.attachments[0], [{ kind: "box" }]));
    await settle();
    upload = calls.fetch.at(-1);
    assert.equal(decodeURIComponent(upload.init.headers["X-Puppy-Filename"]), "huge.avif");
    assert.equal(upload.init.headers["Content-Type"], "image/avif");
    assert.equal(upload.init.body.name, "huge.avif", "the file itself");
    assert.ok(box.box.querySelector(".attach-chip.file.uploading"), "a file card, still uploading");
    assert.deepEqual(JSON.parse(JSON.stringify(calls.toasts.slice(toasts))), [{
      text: "Could not convert huge.avif for the agent · too large for the upload limit as a PNG or a JPEG · " +
        "it is attached as a file", level: "warn" }]);
    id = completeUpload(upload);
    await settle();
    assert.equal(box.composer.message(), `[file attached: /srv/data/uploads/10/${id}/huge.avif (huge.avif, 5 B) — ` +
      "inspect it with your file tools]");
    box.composer.take();
    box.composer.uploadPolicy = limitBefore;
    sizes["image/jpeg"] = 300;

    // a picture the browser cannot draw goes as the file it is
    decode.fail = true;
    toasts = calls.toasts.length;
    paste(box.ta, avif("broken.avif"));
    await settle();
    assert.equal(decodeURIComponent(calls.fetch.at(-1).init.headers["X-Puppy-Filename"]), "broken.avif");
    assert.equal(calls.toasts.slice(toasts)[0].text,
      "Could not convert broken.avif for the agent · this browser cannot draw it · it is attached as a file");
    completeUpload(calls.fetch.at(-1));
    await settle();
    box.composer.take();
    decode.fail = false;

    // let go while it is being drawn: nothing is sent or left behind
    from = calls.fetch.length;
    const apiFrom = calls.api.length;
    paste(box.ta, avif("gone.avif"));
    box.box.querySelector(".attach-x").onclick();
    await settle();
    assert.equal(calls.fetch.length, from, "no upload for a picture the box let go");
    assert.deepEqual(deletes(apiFrom), []);
    assert.equal(box.composer.attachments.length, 0);
    assert.equal(box.composer.sendBlocker(), "");

    box.composer.destroy();
    delete context.Image;
    FakeElement.prototype.getContext = savedContext;
    FakeElement.prototype.toBlob = savedBlob;
  }
  /* How far each upload has got stands in its chip: written over the figure
     that is there, never by rebuilding the strip, and never 100% before the
     node has answered. */
  {
    const box = makeBox();
    const from = calls.fetch.length;
    paste(box.ta);
    const upload = calls.fetch[from];
    const chips = () => box.box.querySelectorAll(".attach-chip");
    const figure = (at = 0) => chips()[at].querySelector(".attach-percent").textContent;
    const chip = chips()[0];
    assert.equal(upload.init.method, "POST");
    assert.equal(chip.querySelector(".attach-state").textContent, "Uploading0%", "the word and the figure, apart in the note");
    assert.equal(chip.querySelector(".attach-word").textContent, "Uploading");
    const updated = box.events.updated, edited = box.events.edited;
    for (const [sent, total, shown] of [[0, 1000, "0%"], [68, 1000, "6%"], [429, 1000, "42%"], [999, 1000, "99%"],
                                        [1000, 1000, "99%"]]) {
      upload.progress(sent, total);
      assert.equal(figure(), shown, sent + " of " + total);
    }
    assert.ok(chips()[0] === chip, "the chip is the same one all along");
    assert.deepEqual([box.events.updated, box.events.edited], [updated, edited], "and the host hears of nothing");
    upload.progress(5, 0);
    assert.equal(figure(), "99%", "a total nobody knows says nothing");

    // a second file rebuilds the strip: each keeps its own figure, a file card too
    upload.progress(500, 1000);
    const notes = { name: "notes.txt", size: 5, type: "text/plain" };
    paste(box.ta, notes);
    const other = calls.fetch[from + 1];
    assert.equal(figure(0), "50%", "the rebuilt chip draws what its upload had reached");
    assert.equal(chips()[1].querySelector(".attach-file-size").textContent, "Uploading 0% · 5 B");
    other.progress(3, 10);
    assert.equal(chips()[1].querySelector(".attach-file-size").textContent, "Uploading 30% · 5 B");
    upload.progress(750, 1000);
    assert.deepEqual([figure(0), figure(1)], ["75%", "30%"]);

    // the picture ahead of it removed: its figure is still found, and the cancelled one says nothing
    let toasts = calls.toasts.length;
    chips()[0].querySelector(".attach-x").onclick();
    assert.ok(upload.init.signal.aborted, "removing a chip stops its upload");
    upload.progress(900, 1000);
    other.progress(6, 10);
    assert.equal(chips().length, 1);
    assert.equal(figure(0), "60%");
    await settle();
    assert.equal(calls.toasts.length, toasts, "a cancelled upload is no failure");

    // stored: the figure goes with the word
    completeUpload(other);
    await settle();
    assert.equal(box.box.querySelector(".attach-percent"), null);
    assert.equal(chips()[0].querySelector(".attach-file-size").textContent, "5 B");
    box.composer.take();

    // a picture whose preview fails while it uploads becomes the card, at its own figure
    paste(box.ta);
    const broken = calls.fetch.at(-1);
    broken.progress(1, 4);
    chips()[0].querySelector(".attach-thumb").onerror();
    assert.equal(chips()[0].querySelector(".attach-file-size").textContent, "Uploading 25% · 5 B");
    broken.progress(2, 4);
    assert.equal(chips()[0].querySelector(".attach-file-size").textContent, "Uploading 50% · 5 B");
    completeUpload(broken);
    await settle();
    box.composer.take();

    // no answer, a refusal, an answer that is not one, and one from somewhere else
    for (const [end, reason] of [
      [entry => entry.fail(), "the connection was lost"],
      [entry => entry.resolve({ ok: false, status: 413, json: async () => ({ error: "too large" }) }), "too large"],
      [entry => entry.resolve({ ok: false, status: 502, json: async () => null }), "HTTP 502"],
      [entry => entry.resolve({ ok: true, status: 200, json: async () => null }), "backend returned an invalid upload response"],
      [entry => entry.resolve({ ok: true, status: 200, url: "/login", json: async () => ({ path: "/x", upload_id: "1" }) }),
        "the upload was redirected"],
    ]) {
      toasts = calls.toasts.length;
      paste(box.ta);
      calls.fetch.at(-1).progress(1, 2);
      end(calls.fetch.at(-1));
      await settle();
      assert.equal(box.composer.attachments.length, 0, reason);
      assert.deepEqual(calls.toasts.slice(toasts).map(t => t.text), ["Could not upload shot.png · " + reason]);
    }

    // a marked copy counts from its own start
    paste(box.ta);
    calls.fetch.at(-1).progress(9, 10);
    completeUpload(calls.fetch.at(-1));
    await settle();
    const savedMarks = context.imageWithMarks;
    context.imageWithMarks = async () => ({ type: "image/png", size: 9 });
    const at = calls.fetch.length;
    box.composer.applyMarks(box.composer.attachments[0], [{ kind: "box", w: 6, x: 1, y: 1, width: 5, height: 5 }]);
    assert.equal(figure(), "0%");
    await settle();
    calls.fetch[at].progress(1, 3);
    assert.equal(figure(), "33%");
    completeUpload(calls.fetch[at]);
    await settle();
    assert.equal(box.box.querySelector(".attach-percent"), null);
    context.imageWithMarks = savedMarks;
    box.composer.destroy();
  }
  /* A chat's box is drawn taller by its top edge: the grip is the chat
     host's alone, follows a drag between one line and the room its host
     leaves, and lets the size go on a double click and with every send. */
  {
    const plain = makeBox();
    assert.equal(plain.box.querySelector(".composer-grip"), null, "no grip for a box whose host gives no room");
    plain.composer.destroy();
    let room = 400;
    const box = makeBox({ sizeRoom: () => room });
    const grip = box.box.querySelector(".composer-grip");
    assert.ok(grip, "the chat host's box has the grip");
    assert.equal(box.box.firstElementChild, grip, "first, so the '@' list paints over it");
    assert.equal(grip.getAttribute("role"), "separator");
    assert.equal(grip.getAttribute("aria-orientation"), "horizontal");
    assert.equal(grip.getAttribute("aria-label"), "Resize message box");
    const press = (y, init = {}) => fire(grip, "pointerdown", { button: 0, pointerId: 3, isPrimary: true, clientY: y, ...init });
    const move = (y, id = 3) => fire(grip, "pointermove", { pointerId: id, clientY: y });
    const lift = (y) => fire(grip, "pointerup", { pointerId: 3, clientY: y });
    const sized = () => [box.composer.sizedHeight, box.box.classList.contains("sized"), box.box.style["--composer-h"]];
    box.ta.offsetHeight = 40;
    assert.equal(press(500).defaultPrevented, true, "a press on the grip selects no text");
    assert.ok(grip.classList.contains("active"), "lit while held, as the sidebar's grip");
    move(499.5);
    assert.equal(box.composer.sizedHeight, null, "under a pixel moves nothing");
    move(300, 9);
    assert.equal(box.composer.sizedHeight, null, "another pointer moves nothing");
    move(380);
    assert.deepEqual(sized(), [160, true, "160px"], "the box follows the pointer up");
    move(-1000);
    assert.equal(box.composer.sizedHeight, 400, "never past the room the host leaves");
    move(2000);
    assert.equal(box.composer.sizedHeight, 20, "never under one line");
    move(400);
    lift(400);
    assert.ok(!grip.classList.contains("active"));
    assert.equal(box.composer.sizedHeight, 140, "the size stays where it was let go");
    move(100);
    assert.equal(box.composer.sizedHeight, 140, "a move after the release draws nothing");
    fire(grip, "dblclick");
    assert.deepEqual(sized(), [null, false, undefined], "a double click: the box's own size again");
    assert.equal(press(500, { button: 2 }).defaultPrevented, false, "a right press is not a drag");
    move(300);
    assert.equal(box.composer.sizedHeight, null);

    // every send hands back the condensed box: Enter or Queue (take), Steer
    // and Ask (their handoffs take too) - and a failed handoff keeps it
    const draw = () => {
      box.ta.offsetHeight = 40;
      press(500); move(300); lift(300);
      assert.equal(box.composer.sizedHeight, 240);
    };
    draw();
    type(box.ta, "A long message");
    box.composer.take();
    assert.deepEqual(sized(), [null, false, undefined], "sent: condensed again");
    draw();
    type(box.ta, "steer this");
    assert.equal(box.composer.clearSentMessage("steer this"), true);
    assert.equal(box.composer.sizedHeight, null, "a steer handed over");
    draw();
    type(box.ta, "ask this");
    assert.equal(box.composer.clearSentText("ask this"), true);
    assert.equal(box.composer.sizedHeight, null, "a side question handed over");
    draw();
    type(box.ta, "edited meanwhile");
    assert.equal(box.composer.clearSentMessage("the old draft"), false);
    assert.equal(box.composer.sizedHeight, 240, "a handoff that cleared nothing keeps the drawn box");
    // a host not laid out yet gives no room: only the floor holds
    room = null;
    fire(grip, "dblclick");
    box.ta.offsetHeight = 40;
    press(500); move(-500); lift(-500);
    assert.equal(box.composer.sizedHeight, 1040);
    box.composer.destroy();
  }
  console.log("PASS: a chat's box is drawn taller or shorter by its top edge, between one line and the host's " +
              "room, and a double click or any send (Enter, Queue, Steer, Ask) hands back its condensed size");

  console.log("PASS: an uploading chip counts its own percentage in place - on a picture, a file card, a rebuilt " +
    "strip and a marked copy - never 100% before the node answers, and every way an upload ends is said once");
  console.log("PASS: an AVIF is drawn and sent as a PNG of the picture (a JPEG on white past the upload limit), " +
              "previewed, marked and sent as an image; untyped .avif names count; one the browser cannot draw or " +
              "that fits neither way goes as the file it is with the reason; one let go mid-draw sends nothing");

  console.log("PASS: folder paths: \"./\" and \"../\" open the box's folder list - folders only with the way up, " +
              "nothing lit until the arrows, Enter sends until then, picks move between folders, Tab completes, " +
              "Escape dismisses, and the folder is the session's own (a linked workspace's on its own backend)");
})().catch(error => { console.error(error); process.exitCode = 1; });
