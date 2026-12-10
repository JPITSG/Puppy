/* Run with node tests/agent_notes_ui_test.js. Real modal code, fake DOM;
   no browser, network, engine, or subscription quota. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const { FakeDocument, FakeEvent } = require("./fake_dom.js");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
const document = new FakeDocument();
let dialog, response, failure, pending, requests, confirmations;
const session = { id: 12, name: "Notes", cwd: "/project" };
const state = { agentNotesLimit: 0 };
const closers = [], toasts = [];
let painted = 0;
const context = vm.createContext({
  document, state, TextEncoder,
  modal: (html, className) => {
    const m = document.createElement("div");
    m.className = "modal " + className;
    m.innerHTML = html;
    document.body.appendChild(m);
    closers.length = 0;
    dialog = { m, close: () => { m.remove(); closers.splice(0).forEach(close => close()); }, onClose: f => closers.push(f) };
    return dialog;
  },
  api: async (bid, route, options) => {
    requests.push({ bid, route, ...options });
    if (options && pending) await pending;
    if (options && failure) throw new Error(failure);
    return response;
  },
  modalConfirm: async (...args) => { confirmations.push(args); return true; },
  sessionLocationLabel: () => "/project",
  sessionsFor: () => [session], renderSidebar: () => { painted++; }, toast: (...args) => toasts.push(args),
  xIcon: () => document.createElement("svg"),
});
vm.runInContext([
  between("const el = ", "/* Close buttons"),
  between("const AGENT_NOTE_FILES =", "function backendSupportsSessionPinning"),
  between("/* A notes file's size is said", "/* Bottom-right of every row"),
  between("function describeAgentNote(", "function sessDot("),
  `class View { ${between("  agentNotesCard() {", "  softwareWebGLToggle(")} }; this.View = View;`,
  "this.applyLimit = applyAgentNotesLimit; this.listeners = agentNotesLimitListeners;",
].join("\n"), context);
const plain = value => JSON.parse(JSON.stringify(value));
const node = selector => dialog.m.querySelector(selector);
const areas = () => dialog.m.querySelectorAll("textarea");
const file = (name, text = "", exists = !!text, extra = {}) =>
  ({ name, text, exists, readable: true, truncated: false, symlink: "", ...extra });
const data = (a = "", c = "", linked = false, available = true) => ({
  files: [file("AGENTS.md", a), file("CLAUDE.md", c, !!c, { symlink: linked ? "AGENTS.md" : "" })],
  present: [], shared: { linked, available, revision: "revision-1" },
});
async function open(payload) {
  if (dialog) dialog.close();
  response = payload; failure = null; pending = null; requests = []; confirmations = [];
  context.modalAgentNotes(7, session);
  await Promise.resolve(); await Promise.resolve();
  assert.equal(requests[0].route, "sessions/12/agent-notes");
}
function toggle(checked) {
  node("#agent-notes-shared").checked = checked;
  node("#agent-notes-shared").onchange();
}
const submit = () => node("form").onsubmit({ preventDefault() {} });

(async () => {
  await open(data());
  assert.equal(node("#agent-notes-shared-wrap").classList.contains("hidden"), false);
  assert.equal(node("#agent-notes-shared-wrap").classList.contains("check"), true);
  assert.equal(areas().length, 2);
  toggle(true);
  assert.equal(areas().length, 1);
  areas()[0].value = "Shared draft";
  assert.equal(requests.length, 1, "toggling and typing do not write before Save");
  await submit();
  assert.deepEqual(plain(requests[1]), { bid: 7, route: "sessions/12/agent-notes", method: "PUT",
    body: { shared: true, text: "Shared draft", expected_revision: "revision-1" } });
  assert.equal(dialog.m.isConnected, false);

  for (const [a, c] of [["Only agents", ""], ["", "Only claude"], ["Same", "Same"]]) {
    await open(data(a, c));
    toggle(true);
    assert.equal(areas()[0].value, a || c);
    toggle(false);
    assert.deepEqual(areas().map(area => area.value), [a, c], "toggle back preserves original drafts");
    toggle(true);
    areas()[0].value = "New shared draft";
    toggle(false);
    assert.deepEqual(areas().map(area => area.value), ["New shared draft", "New shared draft"]);
  }

  await open(data("Shared", "Shared", true));
  assert.equal(node("#agent-notes-shared").checked, true);
  assert.equal(areas().length, 1);
  await submit();
  assert.equal(requests.length, 1, "unchanged linked text needs no write");
  await open(data("", "", true));
  await submit();
  assert.deepEqual(plain(requests[1].body), { shared: true, text: "", expected_revision: "revision-1" },
    "saving a dangling canonical link initializes its missing source, even with empty text");
  await open(data("Shared", "Shared", true));
  toggle(false);
  assert.equal(areas().length, 2);
  areas()[1].value = "Claude only";
  await submit();
  assert.deepEqual(plain(requests[1].body), { shared: false,
    texts: { "AGENTS.md": "Shared", "CLAUDE.md": "Claude only" }, expected_revision: "revision-1" });

  await open(data("A", "C", false, false));
  assert.equal(node("#agent-notes-shared-wrap").classList.contains("hidden"), true);
  assert.equal(node("#agent-notes-shared-help").classList.contains("hidden"), true);
  assert.equal(areas().length, 2);
  areas()[1].value = "Updated C";
  await submit();
  assert.deepEqual(plain(requests[1].body), { name: "CLAUDE.md", text: "Updated C" });

  const legacy = data("A", "C"); delete legacy.shared;
  await open(legacy);
  assert.equal(node("#agent-notes-shared-wrap").classList.contains("hidden"), true);
  assert.equal(areas().length, 2, "older backends keep their existing editor");

  await open(data("A", ""));
  areas()[1].value = "Different unsaved draft";
  toggle(true);
  assert.equal(node("#agent-notes-shared").checked, false);
  assert.deepEqual(areas().map(area => area.value), ["A", "Different unsaved draft"]);
  assert.match(node(".form-error").textContent, /different text/);

  await open(data("Shared", "Shared", true));
  areas()[0].value = "Keep this draft";
  failure = "the notes changed; reopen the editor before saving";
  let release;
  pending = new Promise(resolve => { release = resolve; });
  const saving = submit();
  assert.equal(node("#agent-notes-shared").disabled, true);
  assert.equal(areas()[0].disabled, true);
  await submit();
  assert.equal(requests.length, 2, "busy form cannot submit twice");
  release(); await saving;
  assert.equal(dialog.m.isConnected, true);
  assert.equal(areas()[0].value, "Keep this draft");
  assert.equal(node("#agent-notes-shared").disabled, false);
  assert.match(node(".form-error").textContent, /notes changed/);

  await open(data("Shared", "Shared", true));
  const remove = node(".agent-notes-remove");
  assert.equal(remove.getAttribute("aria-label"), "Remove AGENTS.md and CLAUDE.md");
  response = data();
  await remove.onclick();
  assert.deepEqual(plain(requests[1].body), { shared: true, delete: true, expected_revision: "revision-1" });
  assert.deepEqual(plain(confirmations[0][2]), { confirmLabel: "Remove", destructive: true });
  assert.equal(areas().length, 2);

  const unreadable = data("", "C", false, false);
  unreadable.files[0].readable = false;
  await open(unreadable);
  areas()[1].value = "Changed";
  failure = "write failed";
  await submit();
  assert.equal(areas()[0].disabled, true, "failed save must not enable an unreadable editor");
  assert.equal(node("#agent-notes-shared").disabled, true);

  await open(data("Shared", "Shared", true));
  let keyboardSubmits = 0;
  node("form").requestSubmit = () => { keyboardSubmits++; };
  for (const modifier of ["ctrlKey", "metaKey"]) {
    const event = new FakeEvent("keydown", { key: "Enter", [modifier]: true });
    areas()[0].dispatchEvent(event);
    assert.equal(event.defaultPrevented, true);
  }
  assert.equal(keyboardSubmits, 2);
  toggle(false);
  node("#agent-notes-cancel").onclick();
  assert.equal(requests.length, 1, "Cancel never applies a link change");

  /* Sizes: as the node stores each file while its text is untouched, as Save
     would store it once it is edited, and none for a file that is not there. */
  const sizes = () => dialog.m.querySelectorAll(".agent-notes-size").map(size => size.classList.contains("hidden") ?
    null : [size.textContent, size.classList.contains("large")]);
  const type = (at, text) => { areas()[at].value = text; areas()[at].dispatchEvent(new FakeEvent("input")); };
  const sized = (name, text, size, extra) => file(name, text, true, { size, ...extra });
  state.agentNotesLimit = 0;
  await open({ ...data("", "", false), files: [sized("AGENTS.md", "a\nb", 306697, { truncated: true }),
    file("CLAUDE.md", "", false, { size: 0 })] });
  assert.deepEqual(sizes(), [["299.6 KB", false], null], "in KB, however large; nothing where there is no file");
  context.applyLimit(32);
  assert.deepEqual(sizes(), [["299.6 KB · over 32 KB", true], null], "a limit set meanwhile reaches an open editor");
  await open({ ...data(), files: [sized("AGENTS.md", "a\r\nb", 4, {}), file("CLAUDE.md", "", false, { size: 0 })] });
  areas()[0].value = "a\nb";     // what a textarea gives back for it
  areas()[0].dispatchEvent(new FakeEvent("input"));
  assert.deepEqual(sizes(), [["0.1 KB", false], null]);
  type(0, "ż".repeat(16 * 1024));
  assert.deepEqual(sizes()[0], ["32.0 KB", false], "at the limit is not over it, and bytes are what count");
  type(0, "ż".repeat(16 * 1024) + "!");
  assert.deepEqual(sizes()[0], ["32.1 KB · over 32 KB", true], "a hair over never reads as the limit itself");
  type(1, "New");
  assert.deepEqual(sizes(), [["32.1 KB · over 32 KB", true], ["0.1 KB", false]]);
  type(1, "");
  assert.equal(sizes()[1], null);
  type(0, "");
  assert.deepEqual(sizes()[0], ["0.0 KB", false], "a file that would be saved empty");
  await open({ ...data("S", "S", true), files: [sized("AGENTS.md", "S", 2048), sized("CLAUDE.md", "S", 2048,
    { symlink: "AGENTS.md" })] });
  assert.deepEqual(sizes(), [["2.0 KB", false]], "one file, one size");
  assert.equal(context.listeners.size, 1);
  dialog.close();
  assert.equal(context.listeners.size, 0, "a closed editor listens to nothing");

  /* What the editor has just read reaches the row's mark, where the node's own
     list says how large its notes are; an older node's never does. */
  const read = { ...data("A"), present: ["AGENTS.md"], files: [sized("AGENTS.md", "A", 40000), file("CLAUDE.md", "", false, { size: 0 })] };
  await open(read);
  assert.deepEqual(plain(session.agent_notes), ["AGENTS.md"]);
  assert.equal(session.agent_note_sizes, undefined);
  session.agent_note_sizes = { "AGENTS.md": 1 };
  await open(read);
  assert.deepEqual(plain(session.agent_note_sizes), { "AGENTS.md": 40000 });
  dialog.close();

  /* Settings' one size: refused inline, saved for every console, followed when
     another console saves it, never over a value being typed. */
  const view = new context.View();
  const card = view.agentNotesCard();
  document.body.appendChild(card);
  const limit = card.querySelector("#set-notes-limit"), apply = card.querySelector("button");
  const problem = card.querySelector(".form-error"), note = card.querySelector("#set-notes-note");
  const send = () => card.querySelector("form").onsubmit({ preventDefault() {} });
  assert.equal(limit.value, "32");
  assert.equal(note.textContent, "Files over 32 KB are shown in red");
  requests = []; failure = null; pending = null; toasts.length = 0;
  for (const bad of ["", " ", "-1", "1.5", "10241", "many"]) {
    limit.value = bad;
    await send();
    assert.equal(problem.textContent, "Use a whole number of KB from 0 to 10240", bad);
    assert.equal(problem.classList.contains("hidden"), false);
  }
  limit.dispatchEvent(new FakeEvent("input"));
  assert.equal(problem.classList.contains("hidden"), true, "editing clears the refusal");
  assert.equal(requests.length, 0);
  limit.value = "64";
  response = { agent_notes_limit_kb: 64 };
  let done;
  pending = new Promise(resolve => { done = resolve; });
  const applying = send();
  assert.deepEqual([limit.disabled, apply.disabled, apply.textContent], [true, true, "Saving…"]);
  await send();
  assert.equal(requests.length, 1, "one press one request");
  painted = 0;
  done(); await applying;
  assert.deepEqual(plain(requests[0]), { bid: 0, route: "settings", method: "PATCH", body: { agent_notes_limit_kb: 64 } });
  assert.deepEqual([state.agentNotesLimit, limit.value, apply.disabled, apply.textContent, painted], [64, "64", false, "Apply", 1]);
  assert.deepEqual(toasts.pop(), ["Agent notes size limit set to 64 KB", "ok"]);
  pending = null; limit.value = "12"; failure = "Puppy backup in progress";
  await send();
  assert.equal(problem.textContent, "Puppy backup in progress");
  assert.deepEqual([state.agentNotesLimit, limit.value, limit.disabled], [64, "12", false], "a refused save keeps what was typed");
  context.applyLimit(96);
  assert.deepEqual([limit.value, note.textContent], ["12", "Files over 96 KB are shown in red"], "never over a value being typed");
  limit.value = "96";
  context.applyLimit(80);
  assert.equal(limit.value, "80", "another console's save lands here too");
  failure = null; limit.value = "0"; response = { agent_notes_limit_kb: 0 };
  await send();
  assert.deepEqual([state.agentNotesLimit, note.textContent, toasts.pop()[0]], [0, "Off", "Agent notes size limit turned off"]);
  view.agentNotesCard();
  assert.equal(context.listeners.size, 1, "a repainted Settings tab listens once");
  view.notesLimitRetire();
  assert.equal(context.listeners.size, 0);
  for (const odd of [undefined, null, -5, 1.5, "64", NaN]) {
    context.applyLimit(odd);
    assert.equal(state.agentNotesLimit, 0);
  }
  console.log("agent notes UI tests passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
