/* Run with node tests/background_task_ui_test.js. Live counts and native
   background-task endings, and the list the count opens - its rows, their
   clocks and calls, live redraws, its keys and how it closes - with no
   browser or engine. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const {FakeDocument, fire} = require("./fake_dom.js");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, from);
  return source.slice(start, end);
};
const document = new FakeDocument();
const icon = () => document.createElement("svg");
const context = vm.createContext({
  document, Map, console, choiceSvg: icon, toolIconNode: icon,
  tips: {live() {}},
  xIcon: icon, checkIcon: icon, promptSpinnerNode: icon,
  navigationRemember() {}, navigationChanged() {}, setTimeout: () => 0,
  linkifyInto: (node, text) => { node.textContent = text; return node; },
});
vm.runInContext([
  between("const el = ", "/* Close buttons"),
  between("function displayValue(", "function toolIconNode("),
  between("function toolStateInto(", "/* A side question"),
  between("/* Task endings stay visible", "const ATTACHMENT_PREVIEW_TYPES"),
  between("function hostDuration(", "/* Compact enough for a sidebar row"),
  "class View {",
  between("  findEventNode(seq)", "  /* Dividers mark"),
  between("  buildEventNode(ev)", "  /* live streaming bubble */"),
  between("  atBottom() {", "  /* ---- outgoing ---- */"),
  between("  async jumpToSeq(seq, recordHistory = true) {", "  inLoadedRange(seq) {"),
  "} globalThis.View = View;",
].join("\n"), context);
/* one row is taller than the 160px of slack atBottom allows, so a single box
   arriving is the difference between following the tail and losing it */
const ROW = 200, VIEWPORT = 300;
function view() {
  const v = new context.View();
  v.toolCards = {};
  v.backgroundTaskUpdates = new Map();
  v.waitCards = new Map();
  v.waitEnds = new Map();
  v.orphanResults = new Map();
  v.inner = document.createElement("div");
  document.body.appendChild(v.inner);
  v.newestSeq = 0;
  /* Nothing here lays anything out, so the scroller is modelled: every box in
     the transcript is one row tall wherever it sits, so a card that grows in
     place moves the foot exactly as an appended node does. The real atBottom,
     scrollBottom and followingTail run against it. */
  const rows = () => v.inner.querySelectorAll(
    ".tool-card,.task-update,.msg,.tool-card.open .tb-label").length;
  v.scroll = {clientHeight: VIEWPORT, scrollTop: 0,
    get scrollHeight() { return rows() * ROW; }};
  return v;
}
const tool = (id, seq = 1) => ({seq, kind: "tool_use", data: {
  tool: "Bash", tool_use_id: id, input: {command: "node tests/example.js"},
}});
const result = (id, seq = 2) => ({seq, kind: "tool_result", data: {
  tool_use_id: id, content: "Command running in background", is_error: false,
}});
const notice = (status, id, seq = 3) => ({seq, kind: "info", data: {
  subtype: "task", task_id: "task-example", status,
  ...(id ? {tool_use_id: id} : {}),
  text: status === "completed" ? "node tests/example.js" :
    `Background task ${status}: node tests/example.js`,
}});
for (const [status, tone] of [["completed", "ok"], ["failed", "bad"], ["stopped", "warn"]]) {
  const v = view();
  [tool("one"), result("one"), tool("two", 4), notice(status, "one", 5)]
    .forEach(ev => v.renderEvent(ev, true));
  const card = v.toolCards.one, other = v.toolCards.two;
  const update = card.querySelector(".background-task");
  assert.ok(update, status);
  assert.equal(v.inner.children.length, 2, "the update belongs to its exact card");
  assert.equal(other.querySelector(".background-task"), null, "identical commands do not associate tools");
  assert.equal(update.querySelector(".task-update-label").textContent, `Background task ${status}`);
  assert.ok(update.querySelector(".task-update-label").classList.contains(tone));
  assert.equal(update.querySelector(".task-update-text").textContent, "node tests/example.js");
  assert.equal(update.parentNode, card, "the update stays outside the collapsed body");
  assert.equal(card.classList.contains("open"), false, "arrival does not open the card");
  assert.equal(card.classList.contains("err"), status === "failed");
  assert.ok(card.querySelector(".t-state").classList.contains(tone));
  assert.equal(v.findEventNode(5), update, "search finds the attached event itself");
  card.querySelector(".tool-head").onclick();
  assert.ok(card.classList.contains("open"));
  v.renderEvent(result("one", 6), true);
  assert.ok(card.querySelector(".t-state").classList.contains(tone), "a late launch result cannot overwrite task completion");
  assert.ok(card.classList.contains("open"), "updates preserve disclosure choice");
}

// Current records without native provenance remain fully readable. No
// migration, command matching, or pairing with the most recent tool.
const independent = view();
independent.renderEvent(tool("one"), false);
independent.renderEvent(notice("completed", null), false);
assert.equal(independent.inner.children.length, 2);
assert.equal(independent.toolCards.one.querySelector(".background-task"), null);
assert.equal(independent.inner.querySelectorAll(".info-line").length, 0);

// A history window can begin at the notice. Loading the earlier tool moves
// that same visible node into the card and keeps its search sequence.
const history = view();
history.renderEvent(notice("failed", "one", 9), false);
const original = history.findEventNode(9);
assert.equal(original.parentNode, history.inner);
history.renderEvent(tool("one"), false);
assert.equal(original.parentNode, history.toolCards.one);
assert.equal(history.inner.children.length, 1);
assert.equal(history.findEventNode(9), original);
assert.equal(history.newestSeq, 9);
history.renderEvent(result("one"), false);
assert.ok(history.toolCards.one.querySelector(".t-state").classList.contains("bad"));

const safe = view();
const unknown = notice("__proto__", null);
unknown.data.text = '<img src=x onerror="alert(1)">\n' + "x".repeat(1000);
safe.renderEvent(unknown, false);
assert.equal(safe.inner.querySelector(".task-update-label").textContent, "Background task updated");
assert.equal(safe.inner.querySelector(".task-update-text").textContent, unknown.data.text);
assert.equal(safe.inner.querySelector("img"), null, "engine text is not markup");

console.log("PASS: background-task labels, exact native tool association, visible folded updates, independent history, late results and search targets");

/* A long ending - a whole command, a log - stands as one line until pressed. */
const long = (status, text, id, seq = 3) => ({seq, kind: "info", data: {
  subtype: "task", task_id: "task-long", status, text, ...(id ? {tool_use_id: id} : {}),
}});
const SCRIPT = ["cp a.js /tmp/a.keep.js && python3 - <<'EOF'", "s = open('a.js').read()", "s = s.replace('a', 'b')", "EOF"].join("\n");
const head = row => row.querySelector(".task-update-head");
const part = (row, name) => row.querySelector(".task-update-" + name);
{
  // The bounds: three lines and 240 characters read in full, one more folds.
  const folds = text => {
    const v = view();
    v.renderEvent(long("completed", text), false);
    const row = v.inner.querySelector(".background-task");
    assert.equal(part(row, "text").textContent, text, "every word is kept either way");
    return head(row) ? part(row, "size").textContent : "";
  };
  assert.equal(folds("one\ntwo\nthree"), "");
  assert.equal(folds("one\ntwo\nthree\n"), "", "a closing newline is no line of its own");
  assert.equal(folds("x".repeat(240)), "");
  assert.equal(folds("one\ntwo\nthree\nfour"), "4 lines");
  assert.equal(folds("x".repeat(241)), "241 characters");
  assert.equal(folds("one\n" + "x".repeat(1500)), (1504).toLocaleString() + " characters",
    "two lines of that size are counted by what makes them long");

  // On its card: the head's shape, the card's state and its fold untouched.
  const v = view();
  [tool("one"), result("one"), long("completed", SCRIPT, "one", 5)].forEach(ev => v.renderEvent(ev, true));
  const card = v.toolCards.one, row = card.querySelector(".background-task");
  assert.equal(v.inner.children.length, 1, "the row belongs to its card");
  assert.equal(v.findEventNode(5), row, "search finds the row");
  assert.ok(row.classList.contains("task-update-fold") && row.classList.contains("task-update"));
  assert.equal(head(row).tagName.toLowerCase(), "button");
  assert.equal(head(row).type, "button");
  assert.equal(head(row).getAttribute("aria-expanded"), "false");
  assert.equal(head(row).children[0].className, "t-caret", "the tool head's caret comes first");
  assert.equal(part(row, "label").textContent, "Background task completed");
  assert.ok(part(row, "label").classList.contains("ok"));
  assert.ok(card.querySelector(".t-state").classList.contains("ok"), "the card still takes the ending's state");
  assert.equal(part(row, "first").textContent, "cp a.js /tmp/a.keep.js && python3 - <<'EOF'");
  assert.equal(part(row, "first").getAttribute("aria-hidden"), "true", "the button is named by its label and size");
  assert.equal(part(row, "size").textContent, "4 lines");
  assert.equal(part(row, "text").textContent, SCRIPT);
  assert.equal(part(row, "text").parentNode, row, "the text stands outside the button, to be selected and followed");
  assert.equal(row.classList.contains("open"), false, "it arrives shut");

  head(row).onclick();
  assert.ok(row.classList.contains("open"));
  assert.equal(head(row).getAttribute("aria-expanded"), "true");
  assert.equal(card.classList.contains("open"), false, "a press on the row leaves the card's own fold alone");
  card.querySelector(".tool-head").onclick();
  assert.ok(card.classList.contains("open") && row.classList.contains("open"), "and the card's press the row's");
  head(row).onclick();
  assert.equal(row.classList.contains("open"), false);
  assert.equal(head(row).getAttribute("aria-expanded"), "false");
  assert.ok(card.classList.contains("open"));
}
{
  // A failed one reads without its "Background task failed:" and keeps its tone.
  const v = view();
  v.renderEvent(long("failed", "Background task failed: npm run e2e\n  FAIL a\n  FAIL b\n  pass c"), false);
  const row = v.inner.querySelector(".background-task");
  assert.ok(part(row, "label").classList.contains("bad"));
  assert.equal(part(row, "first").textContent, "npm run e2e");
  assert.equal(part(row, "text").textContent, "npm run e2e\n  FAIL a\n  FAIL b\n  pass c");

  // The first line is the first with words on it, and its length is bounded.
  const blank = view();
  blank.renderEvent(long("completed", "\n  \n  the first words  \nb\nc\nd"), false);
  assert.equal(part(blank.inner.querySelector(".background-task"), "first").textContent, "the first words");
  const huge = view();
  huge.renderEvent(long("stopped", "x".repeat(20000)), false);
  const hugeRow = huge.inner.querySelector(".background-task");
  assert.equal(part(hugeRow, "first").textContent.length, 400);
  assert.equal(part(hugeRow, "text").textContent.length, 20000);
  assert.ok(part(hugeRow, "label").classList.contains("warn"));

  // Engine text is never markup, on either line.
  const markup = view();
  markup.renderEvent(long("completed", '<img src=x onerror="alert(1)">\nb\nc\nd'), false);
  assert.equal(markup.inner.querySelector("img"), null);

  // Only a background task's ending folds: any other card reads in full.
  const other = view();
  other.renderEvent({seq: 1, kind: "info", data: {subtype: "background_wait", text: "a\nb\nc\nd\ne"}}, false);
  assert.equal(other.inner.querySelector(".task-update-head"), null);
  assert.equal(part(other.inner, "text").textContent, "a\nb\nc\nd\ne");

  // Loading the earlier tool moves the same row, shut or opened as it was.
  const history = view();
  history.renderEvent(long("completed", SCRIPT, "one", 9), false);
  const moved = history.findEventNode(9);
  assert.equal(moved.parentNode, history.inner);
  head(moved).onclick();
  history.renderEvent(tool("one"), false);
  assert.equal(moved.parentNode, history.toolCards.one);
  assert.ok(moved.classList.contains("open"), "the reader's choice survives the move");
}
{
  // One wait on background work is one card: its end folds into the wait's
  // own row, says how long it waited and how it ended - in the warn tone only
  // where that is news - and a search lands on the end inside it.
  const wait = (seq, text = "Waiting for 1 background task: tail the log") =>
    ({seq, kind: "info", data: {subtype: "background_wait", text, tasks: []}});
  const ended = (seq, waitSeq, reason, summary, subtype = "background_wait_stopped") =>
    ({seq, kind: "info", data: {subtype, reason, text: `the whole sentence (${reason})`,
      ...(waitSeq ? {wait_seq: waitSeq, summary, waited: 754} : {})}});
  const label = node => node.querySelector(".task-update-label");
  const lines = node => Array.from(node.querySelectorAll(".task-update-text"))
    .map(line => line.textContent);
  const tone = node => ["ok", "warn", "bad", "busy"].filter(t => label(node).classList.contains(t));
  for (const [reason, subtype, summary, tones] of [
    ["not needed", "background_wait_stopped", "Claude Code no longer needed it, so Puppy stopped it", []],
    ["stopped by user", "background_wait_stopped", "It was stopped by user", []],
    [undefined, "interrupted", "Stopped by user", []],
    ["limit", "background_wait_stopped", "Puppy stopped it at the background task limit (24 hours)", ["warn"]],
    ["engine did not continue", "background_wait_stopped", "It finished, but Claude Code did not continue", ["warn"]],
  ]) {
    const v = view();
    v.renderEvent(wait(4), true);
    const card = v.inner.children[0];
    assert.equal(label(card).textContent, "Waiting for background tasks");
    assert.deepEqual(tone(card), ["busy"]);
    v.renderEvent(ended(6, 4, reason, summary, subtype), true);
    assert.equal(v.inner.children.length, 1, `${reason}: the end folds into the wait`);
    assert.equal(label(card).textContent, "Background wait ended");
    assert.deepEqual(tone(card), tones, reason);
    assert.ok(card.classList.contains("ended"));
    assert.deepEqual(lines(card), ["Waited 12m 34s for 1 background task: tail the log", summary]);
    const landing = v.findEventNode(6);
    assert.equal(landing.parentNode, card, "a search lands on the end inside the card");
    assert.equal(landing.textContent, summary);
    assert.equal(v.findEventNode(4), card);
  }

  // A wait the model woke from has no end: it stays as it was.
  const woke = view();
  woke.renderEvent(wait(4), true);
  woke.renderEvent(notice("completed", undefined, 5), true);
  assert.equal(label(woke.inner.querySelector(".background-wait-update")).textContent,
    "Waiting for background tasks");

  // An end whose wait is not on the page stands alone in the same words, until
  // paging back brings the wait in, which takes it into its card.
  const paged = view();
  paged.renderEvent(ended(6, 4, "limit", "Puppy stopped it at the background task limit (24 hours)"), false);
  const alone = paged.inner.children[0];
  assert.equal(label(alone).textContent, "Background wait ended");
  assert.deepEqual(tone(alone), ["warn"]);
  assert.deepEqual(lines(alone), ["the whole sentence (limit)"]);
  const card = paged.buildEventNode(wait(4, "Waiting for 2 background tasks: a, b"));
  assert.equal(alone.parentNode, null, "the lone end leaves the page");
  assert.deepEqual(lines(card), ["Waited 12m 34s for 2 background tasks: a, b",
    "Puppy stopped it at the background task limit (24 hours)"]);
  assert.equal(paged.waitEnds.size, 0);

  // A turn timeout stands on its own; rows from before the fold read as ever.
  for (const [data, text, tones] of [
    [{subtype: "background_wait_stopped", reason: "timeout", text: "Stopped the turn after 60s (turn timeout)"},
      "Turn timed out", ["warn"]],
    [{subtype: "background_wait_stopped", text: "Stopped waiting for background tasks after 24 hours; the engine is ending them"},
      "Background wait stopped", ["warn"]],
    [{subtype: "interrupted", text: "Stopped waiting for background tasks; the engine ended them"},
      "Interrupted", ["warn"]],
  ]) {
    const v = view();
    v.renderEvent(wait(4), true);
    v.renderEvent({seq: 6, kind: "info", data}, true);
    assert.equal(v.inner.children.length, 2, text);
    const row = v.inner.children[1];
    assert.equal(label(row).textContent, text);
    assert.deepEqual(tone(row), tones, text);
    assert.equal(label(v.inner.children[0]).textContent, "Waiting for background tasks");
  }

  // A task Puppy stopped as it ended the wait joins its call's card, and
  // never stands alone beside the wait that names it.
  const puppy = (seq, id) => ({seq, kind: "info", data: {
    subtype: "task", task_id: "task-example", status: "stopped", by_puppy: true,
    ...(id ? {tool_use_id: id} : {}), text: "Stopped by Puppy: tail the log"}});
  const stopped = view();
  [tool("one"), result("one"), wait(3), puppy(4, "one"), puppy(5)]
    .forEach(ev => stopped.renderEvent(ev, true));
  assert.equal(stopped.inner.children.length, 2, "the call's card and the wait's");
  assert.equal(stopped.toolCards.one.querySelector(".background-task .task-update-text").textContent,
    "Stopped by Puppy: tail the log");
  const later = view();
  later.renderEvent(puppy(4, "one"), false);
  assert.equal(later.inner.children.length, 0);
  later.renderEvent(tool("one", 1), false);
  assert.ok(later.toolCards.one.querySelector(".background-task"), "paging back brings it in");
  console.log("PASS: a wait's end folds into the wait's card (how long it waited, how it ended, warn only for the limit or a silent engine, a search landing on the end), stands alone until paging back brings the wait, a turn timeout and older rows read as ever, and a task Puppy stopped joins its call instead of standing alone");
}
(async () => {
  // A search lands on the words inside, so landing shows them - and a landing
  // on anything else opens nothing.
  const v = view();
  v.session = {};
  v.cancelNavigationWindow = () => {};
  v.loadAround = async () => {};
  v.revealChatEvent = () => {};
  [tool("one"), result("one"), long("completed", SCRIPT, "one", 5), tool("two", 6)]
    .forEach(ev => v.renderEvent(ev, false));
  const row = v.findEventNode(5);
  await v.jumpToSeq(6);
  assert.equal(row.classList.contains("open"), false);
  await v.jumpToSeq(5);
  assert.ok(row.classList.contains("open"));
  assert.equal(head(row).getAttribute("aria-expanded"), "true");
  assert.ok(row.classList.contains("search-flash"));
  head(row).onclick();
  assert.equal(row.classList.contains("open"), false, "and it can still be shut");
  console.log("PASS: a long ending folds past three lines or 240 characters to the tool head's line (caret, label, first line, size), its text outside the button, on a card and alone, in every tone, opening on a press or a search landing on it, its card's own fold apart, keeping its state when history moves it; nothing else folds");
})().catch(error => { console.error(error); process.exit(1); });

/* The tail follows a card that grows in place. An ending folded into a card
   already on screen adds its box to the transcript exactly as an appended node
   does, and the reader at the foot must be shown it - measured afterwards that
   growth is indistinguishable from having scrolled away, so the decision has
   to be sampled first and cannot be recovered. */
const tail = (rows) => {
  const v = view();
  for (let i = 0; i < rows; i++) v.renderEvent(tool(`t${i}`, i + 1), false);
  v.scroll.scrollTop = v.scroll.scrollHeight - v.scroll.clientHeight;  // at the foot
  assert.ok(v.atBottom(), "the reading starts on the tail");
  return v;
};

const folded = tail(4);
folded.renderEvent(notice("completed", "t0", 20), true);
assert.equal(folded.inner.children.length, 4, "the ending folded into its card");
assert.ok(folded.toolCards.t0.querySelector(".background-task"), "and is really there");
assert.ok(folded.atBottom(), "a card that grew in place keeps the reader on the tail");

const standalone = tail(4);
standalone.renderEvent(notice("completed", null, 20), true);
assert.equal(standalone.inner.children.length, 5, "no card to fold into");
assert.ok(standalone.atBottom(), "an appended ending follows the tail too");

const opened = tail(4);
opened.toolCards.t0.querySelector(".tool-head").onclick();   // the reader opens it
opened.scroll.scrollTop = opened.scroll.scrollHeight - opened.scroll.clientHeight;
opened.renderEvent(result("t0", 21), true);
assert.ok(opened.toolCards.t0.classList.contains("open"));
assert.ok(opened.atBottom(), "a result filled into an open card follows too");

const reading = tail(4);
reading.scroll.scrollTop = 0;   // scrolled up into the conversation
reading.renderEvent(notice("completed", "t0", 20), true);
assert.equal(reading.scroll.scrollTop, 0, "growth never yanks a reader off their place");

const detached = tail(4);
detached.detached = true;
const parked = detached.scroll.scrollTop;
detached.renderEvent(notice("completed", "t0", 20), true);
assert.equal(detached.scroll.scrollTop, parked,
  "a history window is never pulled to the tail");

const held = tail(4);
held.renderEvent(notice("completed", "t0", 20), true, false);
assert.ok(!held.atBottom(), "an explicit refusal to follow is still obeyed");
console.log("PASS: the tail follows content grown inside a card, and only when it was already following");

// Exercise the real socket dispatcher and lifecycle methods as well as the
// pill renderer: a history rebuild must never masquerade as live task state.
Object.assign(context, {
  tasksIcon: icon, globeIcon: icon, terminalIcon: icon,
  remoteStoppingMessage: () => "", noteSessionActivity() {},
  syncSessionBrowserChips() {}, state: {tabs: []},
  // the node's own catalogs are tested in running_list_ui_test.js: none here
  RUNNING_KINDS: {browser: {known: () => null}, terminal: {known: () => null}},
  refreshRunningCatalogs() {}, POPOUT: null,
});
vm.runInContext([
  between("function effectiveQueuedConfig(", "/* One workspace tab owns Main"),
  "class HeaderView {",
  between("  handle(d) {", "  /* A browser this session launched"),
  between("  syncBrowserChips() {", "  syncWorkspaceChip() {"),
  between("  updateRunState() {", "  setSteeringState(value) {"),
  between("  setReconnecting(value) {", "  setStatus(text) {"),
  /* session_meta asks whether the queue strip reads the session */
  between("  /* Whether a row on the strip reads", "  queueRow("),
  "} globalThis.HeaderView = HeaderView;",
].join("\n"), context);
function header(sid = 1, bid = 0) {
  const v = new context.HeaderView();
  v.tab = {sid, bid};
  v.session = {engine: "claude"};
  v.status = "running";
  v.root = document.createElement("div");
  v.root.innerHTML = '<div class="chat-meta-scroll"><span class="chip eng"></span>' +
    '<span class="chip cwd"></span><span class="chat-status"></span></div>';
  v.sendBtn = document.createElement("button");
  v.queueBtn = document.createElement("button");
  v.composer = {syncUploadButton() {}};
  v.promptGutter = {refreshIndex() {}, schedule() {}, runChanged() {}, answersMoved() {}};
  v.steering = v.sideQuestion = {};
  v.scrollBottom = v.syncHeadOverflow = v.updateSteerControl = v.renderStatus =
    v.updateApprovalControl = v.setSteeringState = v.setSideQuestionState =
    v.initializeDraft = v.continueTranscript = v.openTranscript = v.mergeSkipped = v.renderQueue =
    v.updateHead = v.syncLiveStatus = v.hideApproval = v.clearLive =
    v.renderEvent = v.syncTailPill = v.syncFolderState = () => {};
  v.setStatus = text => { v.statusText = text; };
  v.skippedEvents = [];
  v.atBottom = () => false;
  // the constructor's own state for the list's stop
  v.backgroundArmed = null;
  v.backgroundArmedAt = 0;
  v.backgroundStopping = new Set();
  return v;
}
const live = (...ids) => ({tasks: ids.map(id => ({id, type: "future-kind"}))});
const chip = v => v.root.querySelector(".chip.background-tasks");
const snapshot = (background_tasks, engine = "claude", status = "running") => ({
  type: "snapshot", session: {engine}, status, events: [], background_tasks,
});
const a = header(), b = header(2, 7);
a.handle(snapshot(live("a", "b")));
assert.equal(chip(a).textContent, "2 tasks", "attach restores the live count before any new event");
assert.equal(chip(a).getAttribute("aria-label"), "2 background tasks running · list them");
assert.equal(chip(a).tagName, "BUTTON", "the count is the button to their list");
assert.equal(chip(a).getAttribute("aria-haspopup"), "menu");
assert.equal(chip(a).getAttribute("aria-expanded"), "false");
assert.equal(chip(b), null, "each conversation/backend owns its own count");
const stable = chip(a);
a.handle({type: "background_tasks", ...live("a", "a", "b"), waiting: true, text: "Waiting"});
assert.equal(chip(a), stable, "repeats update in place without duplicates or focus changes");
assert.equal(chip(a).textContent, "2 tasks", "native identities deduplicate the set");
assert.equal(a.statusText, "Waiting", "the existing waiting status still works");
a.detached = true;
a.handle({type: "background_tasks", ...live("b"), waiting: false});
assert.equal(chip(a).textContent, "1 task", "live updates work while reading old history");
a.handle({type: "event", event: notice("completed", "b")});
assert.equal(chip(a).textContent, "1 task", "transcript endings cannot change the live list");
a.detached = false;
a.handle({type: "background_tasks", ...live()});
assert.equal(chip(a), null, "empty replacement removes the pill");
for (const value of [undefined, null, {}, {tasks: {}}, {tasks: "a"},
  {tasks: [null]}, {tasks: [{id: 4}]}, {tasks: [{id: " "}]},
  {tasks: [{id: "valid"}, {}]}]) {
  a.handle(snapshot(live("a")));
  a.handle(snapshot(value));
  assert.equal(chip(a), null, "unknown or malformed state hides the count");
}
for (const engine of ["claude", "codex", "opencode"]) {
  a.handle(snapshot(undefined, engine));
  assert.equal(chip(a), null, "engine name alone proves no background work");
  a.handle(snapshot(live(), engine));
  assert.equal(chip(a), null, "unsupported/idle drivers never show a zero counter");
}
a.handle(snapshot(live("a"), "future-engine"));
assert.equal(chip(a).textContent, "1 task", "normalized evidence needs no engine allowlist");
a.setReconnecting(true);
assert.equal(chip(a), null);
a.setReconnecting(false);
assert.equal(chip(a), null, "socket open cannot resurrect stale state");
a.handle(snapshot(live("a", "b")));
assert.equal(chip(a).textContent, "2 tasks", "fresh snapshot restores after reconnect");
for (const continued of [false, true]) {
  a.handle(snapshot(live("a")));
  a.handle({type: "turn_done", continued});
  assert.equal(chip(a), null, "completion clears even when queued work continues");
}
a.handle(snapshot(live("a")));
a.handle({type: "session_meta", session: {engine: "opencode"}});
assert.equal(chip(a), null, "an engine switch cannot retain the previous engine's count");
a.handle(snapshot(live("a"), "claude", "idle"));
assert.equal(chip(a), null, "an idle snapshot cannot display old tasks");

// Catalog repaints keep linked controls ahead of the count, without replacing
// it or letting a second session's browser leak into this session's header.
a.handle(snapshot(live("a")));
context.state.tabs = [
  {type: "browser", browserId: "A123", sid: 1, bid: 0, id: "browser"},
  {type: "term", terminalId: "B234", sid: 1, bid: 0, id: "term"},
  {type: "browser", browserId: "C345", sid: 2, bid: 7, id: "other"},
];
a.syncBrowserChips(); a.syncTerminalChips();
const lane = a.root.querySelector(".chat-meta-scroll");
assert.deepEqual(lane.children.map(n => n.className), [
  "chip eng", "chip cwd", "chip browser", "chip terminal", "chip background-tasks", "chat-status"]);
console.log("PASS: background-task pill snapshots, live replacements, deduplication, per-session ownership, unsupported engines, history, reconnects, turn/engine changes and linked controls");

// The count opens the list of what the engine still runs.
const listed = [];
let ticker = null;
Object.assign(context, {
  setInterval: (fn) => { ticker = fn; return 1; }, clearInterval() { ticker = null; },
  requestAnimationFrame: fn => fn(),
  placeChoiceMenu: (menu, anchor) => listed.push(anchor),
  findSessionMeta: () => ({active_since: 1000}),
  Date, JSON,
});
vm.runInContext([
  between("function closeMenusToggling(", "/* Capture before controls"),
  "function closeAllMenus(anchor) { return closeMenusToggling(anchor); }",
  between("const sessionActivityAnchors", "/* The sidebar's move-to-front"),
  between("function sessionActivityKey(", "function ingestOneSessionActivity("),
  between("function formatSessionActivity(", "function formatUptime("),
  // the kinds and clock helpers came with the task endings' section above
  "globalThis.sessionActivityAnchors = sessionActivityAnchors;",
].join("\n"), context);
const owner = header(3);
document.body.appendChild(owner.root);
const jumps = [];
owner.jumpToCall = seq => jumps.push(seq);
// the session's work began ten minutes ago by this browser's clock, at 1000
// by the backend's
context.sessionActivityAnchors.set(context.sessionActivityKey(0, 3), Date.now() - 600000);
const running = {tasks: [
  {id: "b7k2q9", type: "local_bash", description: "Start the dev server",
   tool_use_id: "toolu_1", call_seq: 41, started_at: 1030},
  {id: "m3x8rt", type: "monitor_ws", description: "Watch the build log", started_at: 1100},
  {id: "z9", type: "future-kind", description: "  "},
]};
owner.handle(snapshot(running));
const button = chip(owner);
button.getClientRects = () => [{}];   // laid out, as a chip on the screen is
const openList = () => document.querySelector(".choice-menu.background-task-list");
button.click();
let list = openList();
assert.ok(list, "a press opens the list");
assert.equal(button.getAttribute("aria-expanded"), "true");
assert.equal(list._anchor, button, "it hangs from the chip, on the shared floats' rules");
assert.equal(list.getAttribute("role"), "menu");
assert.equal(document.activeElement, list, "the keys land on the list, no row lit");
assert.equal(list.querySelector(".background-task-title").textContent, "Background tasks");
assert.equal(list.querySelector(".background-task-count").textContent, "3 running");
assert.equal(list.querySelector(".prompt-list-empty"), null);
let rows = list.querySelectorAll(".background-task-row");
const main = row => row.querySelector(".background-task-main");
assert.deepEqual(rows.map(row => main(row).tagName), ["BUTTON", "DIV", "DIV"],
  "only a task whose call the node named is a way to it");
assert.equal(list.querySelector(".background-task-stop"), null,
  "no stop where the turn cannot take one");
assert.deepEqual(rows.map(row => row.querySelector(".background-task-name").textContent),
  ["Start the dev server", "Watch the build log", "z9"], "a task with no words is named by its id");
assert.deepEqual(rows.map(row => row.querySelector(".background-task-meta").textContent),
  ["Command · b7k2q9", "Watch · m3x8rt", "Task · z9"], "an unknown kind is still a task");
const ages = rows.map(row => row.querySelector(".background-task-age").textContent);
assert.match(ages[0], /^9:(29|30|31)$/, "the call's own start, on the running clock's face");
assert.match(ages[1], /^8:(19|20|21)$/);
assert.equal(ages[2], "", "an unknown start is no figure, never an invented one");
assert.equal(main(rows[1]).getAttribute("aria-disabled"), "true");
assert.match(main(rows[0]).getAttribute("aria-label"), /^Start the dev server · Command b7k2q9 · show the call/);
// the clocks run while it is open
context.sessionActivityAnchors.set(context.sessionActivityKey(0, 3), Date.now() - 660000);
ticker();
assert.match(rows[0].querySelector(".background-task-age").textContent, /^10:(29|30|31)$/);
// keys: the arrows reach the rows a press can take, Escape gives the focus back
fire(list, "keydown", {key: "ArrowDown"});
assert.equal(document.activeElement, main(rows[0]));
fire(list, "keydown", {key: "ArrowDown"});
assert.equal(document.activeElement, main(rows[0]), "a row with no call is not a stop");
fire(list, "keydown", {key: "Escape"});
assert.equal(openList(), null);
assert.equal(document.activeElement, button);
assert.equal(button.getAttribute("aria-expanded"), "false");
// a second press on the chip closes what the first opened
button.click();
assert.ok(openList());
button.click();
assert.equal(openList(), null, "the chip toggles its list");
// a row lands on its call and closes the list
button.click();
openList().querySelector("button.background-task-main").click();
assert.deepEqual(jumps, [41], "the call that started the task, by its event");
assert.equal(openList(), null);
assert.equal(document.activeElement, button);
// the same set again changes nothing on screen; a changed set redraws in place
button.click();
list = openList();
const first = list.querySelector(".background-task-row");
owner.handle({type: "background_tasks", ...running, waiting: true, text: "Waiting"});
assert.equal(openList(), list);
assert.equal(list.querySelector(".background-task-row"), first, "a repeat keeps every row");
owner.handle({type: "background_tasks", tasks: running.tasks.slice(1), waiting: true, text: "Waiting"});
assert.equal(openList(), list, "the list stays open as tasks end");
assert.equal(list.querySelectorAll(".background-task-row").length, 2);
assert.equal(list.querySelector(".background-task-count").textContent, "2 running");
assert.equal(chip(owner).textContent, "2 tasks");
owner.handle({type: "background_tasks", tasks: [], waiting: false});
assert.equal(openList(), null, "the last task's end takes the list with it");
assert.equal(chip(owner), null);
// Tab leaves the list closed behind it; the list is never another view's
owner.handle(snapshot(running));
chip(owner).click();
fire(openList(), "keydown", {key: "Tab"});
assert.equal(openList(), null);
chip(owner).click();
const stranger = header(4);
document.body.appendChild(stranger.root);
stranger.handle(snapshot(running));
stranger.syncBackgroundTaskList();
assert.equal(openList()._ownerView, owner, "another conversation's tasks never redraw it");
// a chip taken off the screen (its tab switched away) takes its list along
chip(owner).getClientRects = () => [];
ticker();
assert.equal(openList(), null);
assert.equal(chip(owner).getAttribute("aria-expanded"), "false");
console.log("PASS: the count opens the list of running background tasks - kinds, names, ids and running clocks, a way to each named call, live redraws and their end, keys, toggling and ownership");

// An agent among them says what it runs on: its engine, the model its own
// messages answer on (or its call asked for) and its effort, as the backend's
// catalogs name them; a task that is not an agent says none of it.
vm.runInContext([
  between("function engineInfo(", "function engineReady("),
  between("function effortOptionsForModel(", "/* An alternate spelling"),
  between("function engineDefaultLabels(", "function initialEngineConfig("),
  between("/* A model as its engine's catalog names it", "/* The models that stood in"),
  between("function scheduleOptionLabel(", "/* Backend · engine · model"),
].join("\n"), context);
context.engineCatalogPending = () => false;
const claudeCatalog = {key: "claude", label: "Claude Code", allow_custom_model: true,
  effort_options: [{value: "", label: "Default"}, {value: "low", label: "Low"},
    {value: "xhigh", label: "X-High"}],
  model_options: [
    {value: "opus", label: "Opus 5.5", aliases: ["claude-opus-5-5"],
     effort_options: [{value: "high", label: "High"}, {value: "xhigh", label: "X-High"}]},
    {value: "sonnet", label: "Sonnet 5.5", aliases: ["claude-sonnet-5-5"]}]};
Object.assign(context.state, {engines: [claudeCatalog], engMap: {claude: claudeCatalog},
  engCache: {7: [{...claudeCatalog, label: "Claude Code (remote)", model_options: []}]}});
const agents = {tasks: [
  {id: "a351eb", type: "local_agent", description: "Review the dialog", engine: "claude",
   model: "claude-opus-5-5", effort: "xhigh", tool_use_id: "toolu_a", call_seq: 52, started_at: 1030},
  {id: "aa358a", type: "local_agent", description: "Review the profiles", engine: "claude"},
  {id: "a66c0d", type: "local_agent", description: "Review the buttons", engine: "claude",
   model: "sonnet", effort: "low"},
  {id: "a77d1e", type: "local_agent", description: "Try a new model", engine: "claude",
   model: "claude-future-9", effort: "ultra"},
  {id: "b0pge5", type: "local_bash", description: "Run the suite", model: "ignored"},
]};
const crew = header(5);
document.body.appendChild(crew.root);
crew.jumpToCall = () => {};
crew.handle(snapshot(agents));
chip(crew).getClientRects = () => [{}];
chip(crew).click();
list = openList();
const metas = () => list.querySelectorAll(".background-task-meta").map(node => node.textContent);
const agentLine = row => {
  const node = row.querySelector(".background-task-agent");
  return node ? node.textContent : null;
};
const agentLines = () => list.querySelectorAll(".background-task-row").map(agentLine);
assert.deepEqual(agentLines(), [
  "Claude Code · Opus 5.5 · X-High effort",
  "Claude Code",
  "Claude Code · Sonnet 5.5 · Low effort",
  "Claude Code · claude-future-9 · ultra effort",
  null,
], "engine, model and effort by the catalogs' names, else as the node spelled them; a command has none");
assert.deepEqual(metas(), ["Agent · a351eb", "Agent · aa358a", "Agent · a66c0d", "Agent · a77d1e",
  "Command · b0pge5"], "the kind and id line stays as it was");
rows = list.querySelectorAll(".background-task-row");
const textParts = rows[0].querySelector(".background-task-text").children.map(node => node.className);
assert.deepEqual(textParts, ["background-task-name", "background-task-agent", "background-task-meta"],
  "the agent's line stands under its name, the id's line last");
assert.match(main(rows[0]).getAttribute("aria-label"),
  /^Review the dialog · Agent a351eb · Claude Code · Opus 5.5 · X-High effort · show the call/);
assert.equal(main(rows[4]).getAttribute("aria-label"), "Run the suite · Command b0pge5");
// the model arriving with the agent's first answer, and its effort after it,
// redraw the row in place
const before = rows[1];
crew.handle({type: "background_tasks", waiting: true, text: "Waiting", tasks: agents.tasks.map(task =>
  task.id === "aa358a" ? {...task, model: "claude-opus-5-5"} : task)});
assert.equal(openList(), list);
assert.equal(agentLines()[1], "Claude Code · Opus 5.5");
crew.handle({type: "background_tasks", waiting: true, text: "Waiting", tasks: agents.tasks.map(task =>
  task.id === "aa358a" ? {...task, model: "claude-opus-5-5", effort: "xhigh"} : task)});
assert.equal(agentLines()[1], "Claude Code · Opus 5.5 · X-High effort");
assert.notEqual(list.querySelectorAll(".background-task-row")[1], before, "a changed row is drawn again");
list._dismiss();
// a remote backend's agents are named by that backend's catalogs
const far = header(6, 7);
document.body.appendChild(far.root);
far.handle(snapshot({tasks: [agents.tasks[0]]}));
chip(far).getClientRects = () => [{}];
chip(far).click();
assert.equal(agentLine(openList().querySelector(".background-task-row")),
  "Claude Code (remote) · claude-opus-5-5 · X-High effort");
openList()._dismiss();
console.log("PASS: an agent's row names its engine, model and effort by the backend's catalogs (the node's spelling where they have none), a command's names none, and a model or effort arriving redraws the row");

// A row's end is its stop where the turn can take one and the node serves
// it: a press asks in the row itself, Keep takes it back, only Stop sends it.
(async () => {
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const requests = [];
  const toasts = [];
  let answer = () => Promise.resolve({ok: true});
  let clock = 10000;
  Object.assign(context, {
    SVG_NS: "http://www.w3.org/2000/svg",
    performance: {now: () => clock},
    api: (bid, path, opts) => { requests.push([bid, path, opts.method]); return answer(); },
    toast: (text, tone) => toasts.push([text, tone]),
    TOAST_LONG: 9000,
    state: {tabs: [], backends: [{id: 7, capabilities: []},
      {id: 8, capabilities: ["session-background-task-stop", "session-tool-call-stop"]}]},
  });
  vm.runInContext([
    between("function backendHasCapability(", "function backendSupportsShutdownNotice("),
    between("function backendSupportsBackgroundTaskStop(", "function backendSupportsSessionGitLog("),
  ].join("\n"), context);
  const two = {tasks: running.tasks.slice(0, 2), stoppable: true, waiting: true, text: "Waiting"};
  const stopper = header(5);
  document.body.appendChild(stopper.root);
  const landed = [];
  stopper.jumpToCall = seq => landed.push(seq);
  stopper.handle(snapshot(two));
  const stopChip = chip(stopper);
  stopChip.getClientRects = () => [{}];
  stopChip.click();
  let list = openList();
  const rowsNow = () => openList().querySelectorAll(".background-task-row");
  const end = row => row.querySelector(".background-task-end");
  const part = (row, name) => row.querySelector(`[data-part="${name}"]`);
  let rows = rowsNow();
  assert.equal(rows.length, 2);
  for (const row of rows) {
    assert.equal(end(row).dataset.state, "rest");
    assert.ok(part(row, "stop"), "each row ends in its stop");
    assert.ok(part(row, "keep") && part(row, "yes") && row.querySelector(".background-task-busy"),
      "every state of the end stands in its one cell, so a press moves nothing beside it");
  }
  assert.equal(part(rows[0], "stop").getAttribute("aria-label"), "Stop Start the dev server");
  assert.equal(part(rows[0], "stop").parentNode.className, "background-task-rest",
    "the square stands after the clock");
  assert.equal(main(rows[0]).tagName, "BUTTON", "the row's press is the square's sibling");
  // the square asks; it neither presses the row nor sends anything
  part(rows[0], "stop").click();
  assert.equal(openList(), list, "the question is asked in the open list");
  rows = rowsNow();
  assert.equal(end(rows[0]).dataset.state, "confirm");
  assert.ok(rows[0].classList.contains("armed"));
  assert.equal(main(rows[0]).tagName, "DIV", "an asking row is not a way to its call");
  assert.equal(document.activeElement, part(rows[0], "keep"), "Keep has the keys, as Cancel does");
  assert.deepEqual(landed, []);
  assert.deepEqual(requests, []);
  assert.equal(rows[0].querySelector(".background-task-name").textContent, "Start the dev server");
  assert.equal(rows[0].querySelector(".background-task-meta").textContent, "Command · b7k2q9",
    "the text column never changes for the question");
  // Keep takes it back and hands the keys to the square
  part(rows[0], "keep").click();
  rows = rowsNow();
  assert.equal(end(rows[0]).dataset.state, "rest");
  assert.equal(document.activeElement, part(rows[0], "stop"));
  // one row asks at a time; Escape takes the question back before the list
  part(rows[0], "stop").click();
  part(rowsNow()[1], "stop").click();
  rows = rowsNow();
  assert.deepEqual(rows.map(row => end(row).dataset.state), ["rest", "confirm"]);
  fire(list, "keydown", {key: "Escape"});
  assert.equal(openList(), list, "Escape takes the question back first");
  rows = rowsNow();
  assert.deepEqual(rows.map(row => end(row).dataset.state), ["rest", "rest"]);
  assert.equal(document.activeElement, part(rows[1], "stop"));
  // the keys: Up/Down across rows, Left/Right along a row's own controls
  fire(list, "keydown", {key: "Home"});
  assert.equal(document.activeElement, main(rows[0]));
  fire(list, "keydown", {key: "ArrowRight"});
  assert.equal(document.activeElement, part(rows[0], "stop"));
  fire(list, "keydown", {key: "ArrowDown"});
  assert.equal(document.activeElement, part(rows[1], "stop"), "a row with no call has its stop alone");
  fire(list, "keydown", {key: "ArrowUp"});
  assert.equal(document.activeElement, main(rows[0]));
  fire(list, "keydown", {key: "ArrowLeft"});
  assert.equal(document.activeElement, main(rows[0]));
  // Stop stands where the square was: a double click's second press, or a
  // press within a moment of the question, is no confirmation
  part(rows[0], "stop").click();
  part(rowsNow()[0], "yes").click();
  assert.deepEqual(requests, [], "a press at once after the question");
  clock += 1000;
  fire(part(rowsNow()[0], "yes"), "click", {detail: 2});
  assert.deepEqual(requests, [], "the second press of a double click");
  // Stop sends it, once: the row says Stopping… until the task leaves
  let release;
  answer = () => new Promise(resolve => { release = resolve; });
  part(rowsNow()[0], "yes").click();
  assert.deepEqual(requests, [[0, "sessions/5/background-tasks/b7k2q9/stop", "POST"]]);
  rows = rowsNow();
  assert.equal(end(rows[0]).dataset.state, "stopping");
  assert.ok(rows[0].classList.contains("stopping"));
  assert.match(main(rows[0]).getAttribute("aria-label"), / · stopping$/);
  assert.equal(context.backgroundTaskControls(rows[0]).length, 0, "nothing to press while it stops");
  assert.equal(document.activeElement, openList(), "the keys stay on the list");
  stopper.handle({type: "background_tasks", ...two, tasks: two.tasks.slice(1)});
  assert.equal(rowsNow().length, 1, "the task leaves when the node says it is gone");
  release({ok: true, task_id: "b7k2q9"});
  await flush();
  assert.deepEqual(toasts, []);
  assert.equal(stopper.backgroundStopping.size, 0);
  // a refusal puts the row back with one notice
  answer = () => Promise.reject(new Error("the engine kept the task running"));
  part(rowsNow()[0], "stop").click();
  clock += 1000;
  part(rowsNow()[0], "yes").click();
  await flush();
  assert.equal(end(rowsNow()[0]).dataset.state, "rest");
  assert.deepEqual(toasts, [["Could not stop Watch the build log · the engine kept the task running", "bad"]]);
  // a refusal for a task that is gone anyway says nothing
  let fail;
  answer = () => new Promise((_, reject) => { fail = reject; });
  part(rowsNow()[0], "stop").click();
  clock += 1000;
  part(rowsNow()[0], "yes").click();
  stopper.handle({type: "background_tasks", tasks: [], waiting: false});
  assert.equal(openList(), null);
  fail(new Error("the turn ended before the engine answered"));
  await flush();
  assert.equal(toasts.length, 1, "no notice for a task that ended anyway");
  // a turn that cannot take a stop, or a node without the route, offers none
  stopper.handle(snapshot({...two, stoppable: false}));
  assert.equal(stopper.backgroundStoppable, false);
  const older = header(10, 7), newer = header(11, 8);
  older.handle(snapshot(two));
  newer.handle(snapshot(two));
  assert.equal(older.backgroundStoppable, false, "a node without the route");
  assert.equal(newer.backgroundStoppable, true, "a node that serves it");
  // Two identical commands. Only the advertised event may be stopped.
  const transcript = view();
  for (const event of [tool("left", 60), tool("right", 61)]) transcript.renderEvent(event, true);
  const cards = transcript.toolCards;
  const control = () => cards.right.querySelector(".tool-call-stop");
  const foreground = {tasks: [], stoppable_calls: [61]};
  older.toolCards = newer.toolCards = cards;
  older.handle(snapshot(foreground));
  assert.equal(control(), null);
  newer.handle(snapshot(foreground));
  assert.equal(chip(newer), null);
  assert.equal(cards.left.querySelector(".tool-call-stop"), null);
  const original = control();
  newer.handle({type: "background_tasks", ...foreground});
  assert.equal(control(), original, "a duplicate live set leaves the button in place");
  requests.length = toasts.length = 0;
  context.modalConfirm = async (title, text, options) => {
    assert.equal(options.destructive, true);
    assert.equal(options.subject, "node tests/example.js");
    return true;
  };
  answer = () => Promise.reject(new Error("command still running"));
  control().click();
  await flush();
  assert.deepEqual(requests, [[8, "sessions/11/tool-calls/61/stop", "POST"]]);
  assert.equal(control().disabled, false);
  assert.deepEqual(toasts, [["Could not stop command · command still running", "bad"]]);
  assert.equal(cards.right.classList.contains("open"), false);
  let confirm;
  context.modalConfirm = () => new Promise(resolve => { confirm = resolve; });
  control().click();
  transcript.renderEvent(result("right", 62), true);
  confirm(true);
  await flush();
  assert.equal(requests.length, 1, "finishing while confirmation is open cancels the stop");
  newer.handle(snapshot(foreground));
  assert.equal(control(), null, "an old snapshot cannot put Stop on a finished call");
  const stoppedCall = notice("stopped", "left", 63);
  Object.assign(stoppedCall.data, {by_user: true, text: "Stopped by user: node tests/example.js"});
  transcript.renderEvent(stoppedCall, true);
  transcript.renderEvent(result("left", 64), true);
  assert.equal(cards.left.querySelector(".task-update-label").textContent, "Stopped by user");
  assert.equal(cards.left.querySelector(".t-state").textContent, "stopped");
  console.log("PASS: stopping a foreground command targets one running card, handles refusal and retires on a late result");
  console.log("PASS: a row's stop asks in the row (Keep focused, the text column untouched, one row at a time, Escape first), Stop sends one request past a double click's second press, Stopping… until the task leaves, a refusal restored with one notice unless the task is gone, and no stop where the turn or node cannot take one");
})().catch(error => { console.error(error); process.exit(1); });
