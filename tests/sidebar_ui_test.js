"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { FakeDocument, FakeEvent } = require("./fake_dom.js");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
function between(from, to) {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, from);
  return source.slice(start, end);
}

// Both sidebar and Open session use the same row and the node's explicit
// verdict. Unknown/older payloads and an offline backend imply no red path.
{
  const document = new FakeDocument();
  const el = (tag, cls = "", text = "") => {
    const n = document.createElement(tag); n.className = cls; n.textContent = text; return n;
  };
  const context = vm.createContext({el, sessDot: () => el("i"), provIcon: () => el("i"),
    titlePending: () => false, sessionLocationLabel: s => s.cwd,
    sessionLocationTitle: s => s.cwd, sessionWorkspace: () => null,
    backendName: bid => `Backend ${bid}`});
  vm.runInContext(between("/* A session's working folder is gone on its node", "/* Confirm copy:"), context);
  vm.runInContext(between("function sessionRowRows(", "/* Merge authoritative node lists"), context);
  const s = {id: 1, cwd: "/demo/project"};
  for (const bid of [0, 2]) {
    for (const value of [undefined, null, true, false, true]) {
      s.cwd_available = value;
      const path = context.sessionRowRows(bid, s).r2.querySelector(".si-sub");
      assert.equal(path.classList.contains("bad"), value === false);
      assert.equal(path.getAttribute("aria-label").includes("unavailable"), value === false);
      assert.equal(path.textContent, s.cwd);
    }
    const missingScratch = context.sessionRowRows(bid, {...s, workspace_missing: true}).r2;
    assert.ok(missingScratch.querySelector(".si-sub.bad"));
  }
}

function consoleFor(sessions, remoteSessions, marks = false) {
  const document = new FakeDocument();
  const el = (tag, cls = "", text = "") => {
    const node = document.createElement(tag);
    node.className = cls; node.textContent = text; return node;
  };
  for (const id of ["sess-groups", "toggle-archived"]) {
    const node = el("div"); node.id = id; document.body.appendChild(node);
  }
  const state = { sessions, remoteSessions, views: {}, tabs: [], backends: [{ id: 2 }],
    sessionFilter: "", showArchived: false, remoteOk: { 2: true }, selectedSession: "2:1",
    schedules: null };
  const context = vm.createContext({
    document, el, state, console, Date, dragSess: null,
    $: id => document.getElementById(id),
    sessionsFor: bid => bid ? state.remoteSessions[bid] || [] : state.sessions,
    sortNodeGroups: nodes => nodes,
    focusedSessionKey: () => null,
    sessionActivityAnchors: new Map(), sessionActivityKey: (bid, sid) => `${bid}:${sid}`,
    ingestOneSessionActivity() {}, formatSessionActivity: () => "1s", syncPromptSpinnerPhase() {},
    backendName: bid => `Backend ${bid}`, taskActivityLabel: () => "",
    sessionFilterHaystack: (bid, session) => session.name.toLowerCase(), liveViews: () => [],
    sessionRowRows: () => ({ r1: el("div"), r2: el("div") }),
    backendSupportsSessionPinning: () => marks, backendSupportsAgentNotes: () => marks,
    backendSupportsSessionGit: () => marks, backendConnectionAllowed: () => true,
    sessionOrderPending: new Set(), sessionOrderNodeKey: bid => `n${bid}`,
    setSessionPinned() {}, modalAgentNotes() {}, api: () => Promise.reject(new Error("no node")),
    modalSessionGit(bid, s) { opened.push([bid, s.id]); },
    selectSidebarSession(bid, sid) { selected.push([bid, sid]); }, openSessionTab() {}, closeDrawer() {},
    activationPointer: () => () => "mouse", suppressContextGestureActivation() {},
    wireSessionDrag() {}, wireSessionDropZone() {}, renderFootEngines() {},
    animateSessionRows: (root, rebuild) => rebuild(),
  });
  vm.runInContext([
    between("/* A session's working folder is gone on its node", "/* Confirm copy:"),
    between("function sidebarSessionKey(", "function focusedSessionKey("),
    between("function mergeSidebarRows(", "const AGENT_NOTE_FILES ="),
    between("function sessionOrderSnapshot(", "function acceptSessionListPayload("),
    between("function scheduleById(", "/* The clock in the footer"),
  ].concat(marks ? [
    /* the real marks and glyphs, so the lane is the one the console draws */
    between("function sessionPinIcon(", "/* A compact transport indicator"),
    between("function backendSupportsSessionGit(", "function describeAgentNote("),
  ] : []).join("\n"), context);
  return { state, context, render() {
    context.renderSidebar();
    return document.getElementById("sess-groups").children
      .filter(node => node.classList.contains("sess-item"))
      .map(node => node.dataset.sessionKey);
  }, document };
}

const session = (id, order_at = 0, extra = {}) => ({
  id, name: `Session ${id}`, order_at, status: "idle", ...extra,
});
/* the sheets the Git marks opened, and the rows a press reached: [bid, sid] each */
const opened = [], selected = [];
const localPin = session(9, 0, { pinned: true });
const remotePin = session(9, 0, { pinned: true });
const a = session(1, 20), b = session(2, 10), c = session(1, 5);
const ui = consoleFor([localPin, a, b], { 2: [remotePin, c] });
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:1", "0:2", "2:1"]);

// A remote session already first on its backend must overtake both local rows.
c.status = "running"; c.order_at = 30;
assert.deepEqual(ui.render(), ["0:9", "2:9", "2:1", "0:1", "0:2"]);
assert.ok(ui.document.getElementById("sess-groups").children[2].classList.contains("active"));
// Completion/edits do not change the durable order; neither does a disconnect.
c.status = "idle"; b.updated_at = 1000;
ui.state.remoteOk[2] = false;
const settled = ui.render();
assert.deepEqual(settled, ["0:9", "2:9", "2:1", "0:1", "0:2"]);
// Another browser and a reload derive exactly the same order, without history.
const reloaded = consoleFor(JSON.parse(JSON.stringify(ui.state.sessions)),
  JSON.parse(JSON.stringify(ui.state.remoteSessions)));
assert.deepEqual(reloaded.render(), settled);

// Local activity interleaves the backends. Continuations do not refresh recency.
a.status = "running"; a.order_at = 40;
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:1", "2:1", "0:2"]);
c.status = "running";
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:1", "2:1", "0:2"]);
const before = ui.context.sessionOrderSnapshot(0);
a.order_at = 50;
assert.equal(ui.context.sameSessionOrderSnapshot(before, ui.context.sessionOrderSnapshot(0)), false);

// Manual reorder swaps the node's slots; an intervening remote row stays put.
ui.state.sessions = [localPin, b, a]; b.order_at = 50; a.order_at = 10;
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "0:1"]);
b.archived = true;
assert.deepEqual(ui.render(), ["0:9", "2:9", "2:1", "0:1"]);
ui.state.showArchived = true;
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "0:1"]);
ui.state.sessionFilter = "session 1";
assert.deepEqual(ui.render(), ["2:1", "0:1"]);
ui.state.sessionFilter = "";

// Task rows never escape their parent, including a newer task timestamp.
ui.state.remoteSessions[2].push(session(3, 100, { task: { parent: 1 } }));
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "0:1"]);
// A schedule's run stays out of the list while its schedule keeps it; one
// whose schedule is gone, or no longer keeps it, is an ordinary row again.
ui.state.remoteSessions[2].push(session(4, 90, { schedule: { id: "a1b2c3d4e5f6", name: "Log review", run: 3 } }));
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "2:4", "0:1"]);
ui.state.schedules = { list: [{ id: "a1b2c3d4e5f6", kept_runs: [2, 3] }] };
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "0:1"]);
ui.state.schedules = { list: [{ id: "a1b2c3d4e5f6", kept_runs: [2] }] };
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "2:4", "0:1"]);
ui.state.schedules = null;
ui.state.remoteSessions[2].pop();
// A pinned session starting work cannot move within or out of the pin block.
remotePin.status = "running";
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "0:1"]);
// Unpin enters the head of the global ordinary block.
remotePin.pinned = false; remotePin.order_at = 60;
assert.deepEqual(ui.render(), ["0:9", "2:9", "0:2", "2:1", "0:1"]);

// Unpromoted/older peers have deterministic ties and retain their own order.
const old = consoleFor([session(2), session(1)], { 2: [
  { id: 2, name: "Older peer", pinned: true }, { id: 1, name: "Older peer" },
] });
assert.deepEqual(old.render(), ["2:2", "0:2", "0:1", "2:1"]);
console.log("sidebar cross-backend ordering tests passed");

// The Git mark stands between the pin and the notes on every row, drawing
// exactly what the node's record says: a repository at full strength, no
// repository or an unanswered directory as the faint outline, and the reason
// in its label when the node could not look. A repository's mark is a button
// on the notes control's vocabulary - it opens the sheet - while every other
// mark is a labelled image a press passes through to the row; and the mark
// is drawn only for nodes that advertise the capability.
const lane = consoleFor([
  session(1, 40, { git: { repo: true, checked_at: 1, changes: 0, unpushed: 0 }, agent_notes: ["AGENTS.md"] }),
  session(2, 30, { git: { repo: false, checked_at: 1 } }),
  session(3, 20, { git: null }),
  session(4, 10, { git: { repo: null, checked_at: 1, error: "Permission denied" } }),
  session(5, 5),
], {}, true);
lane.render();
const rows = lane.document.getElementById("sess-groups").children
  .filter(node => node.classList.contains("sess-item"));
assert.equal(rows.length, 5);
for (const [at, row] of rows.entries()) {
  const marks = row.querySelector(".si-actions").children;
  assert.deepEqual(marks.map(mark => mark.className.split(" ")[0]), ["si-pin", "si-git", "si-notes"]);
  const git = marks[1];
  assert.equal(git.tagName.toLowerCase(), "span");
  assert.equal(git.getAttribute("role"), at === 0 ? "button" : "img");
  assert.equal(git.tabIndex, at === 0 ? 0 : undefined, "only a repository's mark opens anything");
  assert.equal(marks[0].tabIndex, 0);
  assert.equal(git.children.length, 1);
  const svg = git.children[0];
  assert.equal(svg.getAttribute("viewBox"), "0 0 18 18");
  assert.equal(svg.getAttribute("width"), "14");
  assert.equal(svg.children.length, 4, "three nodes and the link");
  for (const part of svg.children) assert.equal(part.getAttribute("stroke-width"), "1.25");
}
const labels = rows.map(row => row.querySelector(".si-git").getAttribute("aria-label"));
assert.deepEqual(labels, [
  "Git repository · nothing to commit or push · open details", "No Git repository",
  "Git repository not checked yet",
  "Git repository could not be checked · Permission denied", "Git repository not checked yet",
]);
// a press on the button opens the sheet for that row and never reaches the
// row; Enter and Space open it too; the images answer to nothing
{
  const press = (mark, type, init) => {
    const event = new FakeEvent(type, { bubbles: true, ...init });
    mark.dispatchEvent(event);
    return event;
  };
  const button = rows[0].querySelector(".si-git");
  let click = press(button, "click");
  assert.deepEqual(opened, [[0, 1]]);
  assert.ok(click.defaultPrevented && click.propagationStopped, "the row is not activated");
  assert.ok(press(button, "pointerdown").propagationStopped, "no row drag starts on the mark");
  assert.ok(press(button, "contextmenu").propagationStopped, "no row menu opens from the mark");
  press(button, "keydown", { key: "Enter" });
  press(button, "keydown", { key: " " });
  press(button, "keydown", { key: "a" });
  assert.deepEqual(opened, [[0, 1], [0, 1], [0, 1]]);
  assert.deepEqual(selected, [], "the row behind the button was never reached");
  for (const row of rows.slice(1)) {
    click = press(row.querySelector(".si-git"), "click");
    assert.ok(!click.propagationStopped, "a press on an image is a press on the row");
  }
  assert.deepEqual(selected, [[0, 2], [0, 3], [0, 4], [0, 5]]);
  assert.deepEqual(opened, [[0, 1], [0, 1], [0, 1]]);
  opened.length = 0;
  selected.length = 0;
  // a node that answers the record but does not serve the sheet's read
  // keeps the repository's mark an image
  const older = consoleFor([session(1, 40, { git: { repo: true, checked_at: 1, changes: 1, unpushed: 0 } })], {}, true);
  older.context.backendSupportsSessionGitDetail = () => false;
  older.render();
  const mark = older.document.querySelector(".si-git");
  assert.equal(mark.getAttribute("role"), "img");
  assert.equal(mark.tabIndex, undefined);
  assert.equal(mark.getAttribute("aria-label"), "Git repository · 1 uncommitted change · nothing to push");
  assert.equal(mark.className, "si-git has warn", "the mark itself is as before");
}
assert.deepEqual(rows.map(row => row.querySelector(".si-git").classList.contains("has")),
  [true, false, false, false, false]);
assert.deepEqual(rows.map(row => row.querySelector(".si-git").classList.contains("warn")),
  [false, false, false, false, false]);
// a plain mark carries no tooltip: its label already says all there is
assert.deepEqual(rows.map(row => row.querySelector(".si-git").title), [undefined, undefined, undefined, undefined, undefined]);
assert.equal(rows[0].querySelector(".si-notes").classList.contains("has"), true);

// Notes larger than the size set in Settings: red on any backend that says
// how large they are, each file judged alone, strictly above the limit, with
// a label and a tooltip that name the ones it is about.
{
  const large = consoleFor([
    session(1, 90, { agent_notes: ["AGENTS.md", "CLAUDE.md"],
                     agent_note_sizes: { "AGENTS.md": 306697, "CLAUDE.md": 1024 } }),
    session(2, 80, { agent_notes: ["CLAUDE.md"], agent_note_sizes: { "CLAUDE.md": 32 * 1024 } }),
    session(3, 70, { agent_notes: ["CLAUDE.md"], agent_note_sizes: { "CLAUDE.md": 32 * 1024 + 1 } }),
    session(4, 60, { agent_notes: ["AGENTS.md"] }),     // a backend from before the sizes
    session(5, 50, { agent_notes: [], agent_note_sizes: {} }),
    session(6, 40, { agent_notes: ["AGENTS.md"], agent_note_sizes: { "AGENTS.md": 306697 }, cwd_available: false }),
  ], { 2: [session(1, 30, { agent_notes: ["AGENTS.md"], agent_note_sizes: { "AGENTS.md": 306697 } })] }, true);
  const read = limit => {
    large.state.agentNotesLimit = limit;
    large.render();
    return large.document.querySelectorAll(".si-notes").map(mark =>
      [mark.className, mark.getAttribute("aria-label"), mark.title]);
  };
  const plain = ["si-notes has", "Agent notes: CLAUDE.md · open editor", undefined];
  const at = read(32);
  assert.deepEqual(at, [
    ["si-notes has large", "Agent notes: AGENTS.md, CLAUDE.md · AGENTS.md over the 32 KB limit · open editor",
      "Over the 32 KB limit\nAGENTS.md · 299.6 KB"],
    plain,
    ["si-notes has large", "Agent notes: CLAUDE.md · CLAUDE.md over the 32 KB limit · open editor",
      "Over the 32 KB limit\nCLAUDE.md · 32.1 KB"],
    ["si-notes has", "Agent notes: AGENTS.md · open editor", undefined],
    ["si-notes", "No agent notes · create AGENTS.md or CLAUDE.md", undefined],
    ["si-notes", "Agent notes · the working folder is unavailable", undefined],
    ["si-notes has large", "Agent notes: AGENTS.md · AGENTS.md over the 32 KB limit · open editor",
      "Over the 32 KB limit\nAGENTS.md · 299.6 KB"],
  ]);
  for (const limit of [0, undefined, 400])
    assert.ok(read(limit).every(([name, , title]) => !name.includes("large") && title === undefined), `limit ${limit}`);
}

// A working folder gone on its node: the path reads red, and the marks that
// open the folder's own Git sheet and notes editor become readings - labelled,
// focusable by nothing, a press on them a press on the row.
{
  const gone = consoleFor([
    session(1, 40, { cwd_available: false, git: { repo: true, checked_at: 1, changes: 0, unpushed: 0 },
                     agent_notes: ["AGENTS.md"] }),
    session(2, 30, { cwd_available: true, git: { repo: true, checked_at: 1, changes: 0, unpushed: 0 } }),
    session(3, 20, { workspace_kind: "temporary", workspace_missing: true }),
  ], {}, true);
  gone.render();
  const goneRows = gone.document.getElementById("sess-groups").children
    .filter(node => node.classList.contains("sess-item"));
  const read = row => [".si-git", ".si-notes"].map(selector => {
    const mark = row.querySelector(selector);
    return [mark.getAttribute("role"), mark.tabIndex, mark.getAttribute("aria-label"), mark.classList.contains("has")];
  });
  assert.deepEqual(read(goneRows[0]), [
    ["img", undefined, "Git · the working folder is unavailable", true],
    ["img", undefined, "Agent notes · the working folder is unavailable", false],
  ]);
  assert.deepEqual(read(goneRows[1]).map(mark => mark[0]), ["button", "button"], "a folder that is there opens both");
  assert.deepEqual(read(goneRows[2]).map(mark => mark[0]), ["img", "img"], "a scratch copy gone is gone too");
  opened.length = 0;
  selected.length = 0;
  for (const selector of [".si-git", ".si-notes"]) {
    const click = new FakeEvent("click", { bubbles: true });
    goneRows[0].querySelector(selector).dispatchEvent(click);
    assert.ok(!click.propagationStopped, "a press on a reading is a press on the row");
  }
  assert.deepEqual(opened, [], "no sheet opened");
  assert.deepEqual(selected, [[0, 1], [0, 1]]);
  opened.length = 0;
  selected.length = 0;
}

// The heads-up: a repository holding uncommitted changes or commits no
// remote has takes the warn tone as well as full strength, and its label
// says how much of each. A repository with no remote has nowhere to push,
// so its commits are never unpushed; a repository git would not read keeps
// the plain mark with git's reason; and a node from before the work state
// answers without counts, which is a plain repository, never a heads-up.
{
  const work = consoleFor([
    session(1, 90, { git: { repo: true, checked_at: 1, changes: 3, unpushed: 2 } }),
    session(2, 80, { git: { repo: true, checked_at: 1, changes: 1, unpushed: 0 } }),
    session(3, 70, { git: { repo: true, checked_at: 1, changes: 0, unpushed: 1 } }),
    session(4, 60, { git: { repo: true, checked_at: 1, changes: 0, unpushed: null } }),
    session(5, 50, { git: { repo: true, checked_at: 1, changes: 2, unpushed: null } }),
    session(6, 40, { git: { repo: true, checked_at: 1, changes: null, unpushed: null,
      error: "detected dubious ownership in repository at '/srv/app'" } }),
    session(7, 30, { git: { repo: true, checked_at: 1 } }),
    session(8, 20, { git: { repo: false, checked_at: 1, changes: 4, unpushed: 4 } }),
  ], {}, true);
  work.render();
  const marks = work.document.getElementById("sess-groups").children
    .filter(node => node.classList.contains("sess-item"))
    .map(row => row.querySelector(".si-git"));
  assert.deepEqual(marks.map(mark => mark.className), [
    "si-git has warn", "si-git has warn", "si-git has warn", "si-git has", "si-git has warn",
    "si-git has", "si-git has", "si-git",
  ]);
  assert.deepEqual(marks.map(mark => mark.getAttribute("aria-label")), [
    "Git repository · 3 uncommitted changes · 2 unpushed commits · open details",
    "Git repository · 1 uncommitted change · nothing to push · open details",
    "Git repository · nothing to commit · 1 unpushed commit · open details",
    "Git repository · nothing to commit · no remote · open details",
    "Git repository · 2 uncommitted changes · no remote · open details",
    "Git repository · changes could not be checked · detected dubious ownership in repository at '/srv/app' · open details",
    "Git repository · open details",
    "No Git repository",
  ]);
  // every repository's mark opens the sheet, a refused one included - the
  // sheet is where git's reason is read in full
  assert.deepEqual(marks.map(mark => mark.getAttribute("role")),
    ["button", "button", "button", "button", "button", "button", "button", "img"]);
  // The orange marks alone carry a tooltip saying why: a node from before
  // the rundown answers counts alone, so these say only what they know.
  assert.deepEqual(marks.map(mark => mark.title), [
    "Uncommitted and unpushed work\n3 uncommitted changes\n2 unpushed commits",
    "Uncommitted work\n1 uncommitted change",
    "Unpushed work\n1 unpushed commit",
    undefined,
    "Uncommitted work\n2 uncommitted changes",
    undefined, undefined, undefined,
  ]);
  // a changed count is a changed record - the label and possibly the tone -
  // while null and a missing count are the same absence
  const same = work.context.sessionGitSame;
  const base = { repo: true, checked_at: 1, changes: 1, unpushed: 0 };
  assert.equal(same(base, { ...base, checked_at: 2 }), true);
  assert.equal(same(base, { ...base, changes: 2 }), false);
  assert.equal(same(base, { ...base, unpushed: 1 }), false);
  assert.equal(same(base, { ...base, unpushed: null }), false);
  assert.equal(same({ repo: true, checked_at: 1 }, { repo: true, checked_at: 2, changes: null, unpushed: null }), true);
  assert.equal(same({ repo: true, checked_at: 1 }, { repo: true, checked_at: 2, changes: 0, unpushed: 0 }), false);
  assert.equal(same({ repo: false, checked_at: 1 }, { repo: false, checked_at: 2 }), true);
  // the rundown is part of the record too: the same totals sorted into
  // other kinds, or on another branch, redraw the tooltip; a node that
  // stops naming the branch, or names it detached, is a change as well
  const full = { ...base, branch: "main", staged: 1, unstaged: 0, untracked: 0, conflicts: 0 };
  assert.equal(same(full, { ...full, checked_at: 2 }), true);
  assert.equal(same(full, { ...full, staged: 0, unstaged: 1 }), false);
  assert.equal(same(full, { ...full, branch: "feature" }), false);
  assert.equal(same(full, { ...full, branch: null }), false);
  assert.equal(same(full, base), false);
  assert.equal(same({ ...full, branch: null }, { ...full, branch: null, checked_at: 3 }), true);
}

// The tooltip of an orange mark: one line naming the work and the branch
// holding it, then the changes sorted by what git would do with them and
// the commits no remote has, each only when there is any. A kind with
// nothing in it is not listed, a detached HEAD is named as such, a record
// naming no branch says nothing about one, and only a record without the
// kinds spells "uncommitted" out again on the changes line.
{
  const tip = record => {
    const one = consoleFor([session(1, 10, { git: record })], {}, true);
    one.render();
    return one.document.querySelector(".si-git").title;
  };
  const repo = { repo: true, checked_at: 1 };
  assert.equal(tip({ ...repo, changes: 3, unpushed: 1, branch: "main",
    staged: 1, unstaged: 1, untracked: 1, conflicts: 0 }),
    "Uncommitted and unpushed work on main\n" +
    "3 changes · 1 staged, 1 unstaged, 1 untracked\n1 unpushed commit");
  assert.equal(tip({ ...repo, changes: 1, unpushed: 0, branch: "feature/login",
    staged: 0, unstaged: 0, untracked: 1, conflicts: 0 }),
    "Uncommitted work on feature/login\n1 change · 1 untracked");
  assert.equal(tip({ ...repo, changes: 0, unpushed: 2, branch: "main",
    staged: 0, unstaged: 0, untracked: 0, conflicts: 0 }),
    "Unpushed work on main\n2 unpushed commits");
  assert.equal(tip({ ...repo, changes: 3, unpushed: null, branch: "main",
    staged: 0, unstaged: 1, untracked: 0, conflicts: 2 }),
    "Uncommitted work on main\n3 changes · 1 unstaged, 2 conflicts");
  assert.equal(tip({ ...repo, changes: 1, unpushed: 1, branch: null,
    staged: 0, unstaged: 0, untracked: 0, conflicts: 1 }),
    "Uncommitted and unpushed work on a detached HEAD\n" +
    "1 change · 1 conflict\n1 unpushed commit");
  assert.equal(tip({ ...repo, changes: 2, unpushed: 0, staged: 2, unstaged: 0, untracked: 0, conflicts: 0 }),
    "Uncommitted work\n2 changes · 2 staged");
  assert.equal(tip({ ...repo, changes: 2, unpushed: 0, branch: "main" }),
    "Uncommitted work on main\n2 uncommitted changes");
  assert.equal(tip({ ...repo, changes: 0, unpushed: 0, branch: "main",
    staged: 0, unstaged: 0, untracked: 0, conflicts: 0 }), undefined, "nothing to say");
  assert.equal(tip({ ...repo, changes: null, unpushed: null, error: "no git" }), undefined);
  console.log("sidebar git tooltip tests passed");
}

// A node that does not advertise the capability gets no mark and no request.
const bare = consoleFor([session(1, 40, { git: { repo: true, checked_at: 1 } })], {}, false);
bare.render();
assert.equal(bare.document.querySelectorAll(".si-git").length, 0);

// Many reasons to redraw between two frames are one drawing, from the state
// they leave behind; a page given no frames is drawn by the timer instead.
{
  const frames = [], timers = [], drawn = [];
  const queue = vm.createContext({ console: { warn: (...args) => drawn.push(args[0]) },
    requestAnimationFrame: fn => { frames.push(fn); return frames.length; },
    cancelAnimationFrame: id => { frames[id - 1] = null; },
    setTimeout: (fn, ms) => { timers.push(fn); return timers.length; },
    clearTimeout: id => { timers[id - 1] = null; },
    renderSidebar: () => { drawn.push("sidebar"); }, drawRemoteStateViews: () => { drawn.push("views"); } });
  vm.runInContext(between("const UNSEEN_REDRAW_MS", "function renderSidebar("), queue);
  const run = list => { const due = list.splice(0); due.forEach(fn => fn && fn()); };
  queue.queueSidebar(); queue.queueSidebar(); queue.queueSidebar();
  assert.deepEqual(drawn, [], "nothing is drawn while messages still arrive");
  run(frames);
  assert.deepEqual(drawn.splice(0), ["sidebar"]);
  run(timers);
  assert.deepEqual(drawn, [], "the frame leaves the timer nothing to do");
  queue.queueSidebar(); queue.queueStateViews(true); queue.queueSidebar();
  run(timers);
  assert.deepEqual(drawn.splice(0), ["sidebar", "views"], "an unseen page is kept current as well");
  run(frames);
  assert.deepEqual(drawn, []);
  queue.queueSidebar(); run(frames);
  assert.deepEqual(drawn.splice(0), ["sidebar"], "the views are drawn only when they were asked for");
  queue.renderSidebar = () => { throw new Error("broken row"); };
  queue.queueStateViews(true); run(frames);
  assert.deepEqual(drawn, ["sidebar update failed", "views"], "one failing part does not stop the rest");
}

// Rows are measured only when something can have moved: reading one place makes
// the browser lay out the whole page.
{
  const document = new FakeDocument(), root = document.createElement("div");
  let now = 1000, reads = 0;
  const moved = [];
  const context = vm.createContext({ performance: { now: () => now }, window: {},
    REORDER_MOTION_MS: 200, REORDER_EASING: "ease" });
  vm.runInContext(between("let sessionRowsMoveUntil", "/* The two places a session is listed"), context);
  const draw = keys => context.animateSessionRows(root, () => {
    root.innerHTML = "";
    keys.forEach((key, index) => {
      const row = document.createElement("div");
      row.className = "sess-item"; row.dataset.sessionKey = key;
      row.getBoundingClientRect = () => { reads++; return { top: index * 40, height: 40 }; };
      row.animate = frames => { moved.push([key, frames[0].transform]); return {}; };
      root.appendChild(row);
    });
  }, keys);
  draw(["a", "b", "c"]); draw(["a", "b", "c"]); draw(["a", "b", "c"]);
  assert.equal(reads, 0, "an unchanged order is never measured");
  draw(["c", "a", "b"]);
  assert.deepEqual(moved.splice(0), [["c", "translate(0,80px)"], ["a", "translate(0,-40px)"], ["b", "translate(0,-40px)"]]);
  reads = 0; now += 50; draw(["c", "a", "b"]);
  assert.equal(reads, 6, "a move under way is carried on from where its rows are");
  now += 500; reads = 0; draw(["c", "a", "b"]);
  assert.equal(reads, 0);
  draw(["c", "a"]);
  assert.ok(reads > 0, "a row that left moves the others");
}

// Focusing a session asks the node once per change of focus: the same session
// again, however it is re-selected, sends nothing; a session on an unreachable
// node sends nothing; and an answer lands on the row and redraws the list.
{
  const calls = [];
  let answer = { ok: true, git: { repo: true, checked_at: 2 } };
  const focus = consoleFor([session(1, 40, { git: null }), session(2, 30, { git: null })],
    { 2: [session(7, 20, { git: null })] }, true);
  focus.context.api = (bid, path, options) => {
    calls.push([bid, path, options.method]);
    return Promise.resolve(answer);
  };
  let renders = 0;
  const realRender = focus.context.renderSidebar;
  focus.context.renderSidebar = () => { renders++; return realRender(); };
  focus.context.sessionGitFocused(0, 1);
  focus.context.sessionGitFocused(0, 1);
  assert.deepEqual(calls, [[0, "sessions/1/git/refresh", "POST"]]);
  Promise.resolve().then(() => Promise.resolve()).then(() => {
    assert.deepEqual(focus.state.sessions[0].git, { repo: true, checked_at: 2 });
    assert.equal(renders, 1, "a changed answer redraws once");
    // an unchanged answer draws nothing; an identical mark is the same mark
    answer = { ok: true, git: { repo: true, checked_at: 3 } };
    focus.context.sessionGitFocused(0, 2);
    focus.context.sessionGitFocused(0, 1);
    assert.equal(calls.length, 3);
    return Promise.resolve().then(() => Promise.resolve());
  }).then(() => {
    assert.equal(renders, 2, "session 2 changed; session 1 already said so");
    // a fresh count on the focused session is news: the row turns orange
    answer = { ok: true, git: { repo: true, checked_at: 4, changes: 2, unpushed: 0 } };
    focus.context.sessionGitFocused(0, 2);
    focus.context.sessionGitFocused(0, 1);
    return Promise.resolve().then(() => Promise.resolve());
  }).then(() => {
    assert.equal(renders, 4, "each session's count changed");
    const marks = focus.document.getElementById("sess-groups").children
      .filter(node => node.classList.contains("sess-item"))
      .map(row => row.querySelector(".si-git")).filter(Boolean).map(mark => mark.className);
    assert.deepEqual(marks, ["si-git has warn", "si-git has warn"], "the remote node offers no mark");
    focus.context.backendConnectionAllowed = bid => bid !== 2;
    focus.context.sessionGitFocused(2, 7);
    assert.equal(calls.length, 5, "an unreachable node is not probed");
    focus.context.backendConnectionAllowed = () => true;
    focus.context.api = () => Promise.reject(new Error("HTTP 503"));
    focus.context.sessionGitFocused(0, 2);
    focus.context.sessionGitFocused(0, 1);
    return Promise.resolve().then(() => Promise.resolve());
  }).then(() => {
    assert.equal(renders, 4, "a failed re-check changes nothing");
    assert.deepEqual(focus.state.sessions[0].git, { repo: true, checked_at: 4, changes: 2, unpushed: 0 });
    console.log("sidebar git mark tests passed");
  }).catch(error => { console.error(error); process.exit(1); });
}

// The sheet a repository's mark opens, against the fake DOM: the facts and
// the captions drawn from the row's record the moment it opens, the read
// through the node's own route filling in the root, the upstream, the
// paths grouped by kind with git's verbs and the commits, the row's record
// moving with that read, the empty lines of a clean repository, a
// repository with no remote, an unborn branch and a detached HEAD, git's
// refusal and a vanished repository, a read that fails, and Refresh; then
// the two actions - the buttons in the row exactly while they apply, Push
// one press one request and Revert behind its destructive confirm, each
// answer landing on the row and the sheet at once with its toast, a
// refusal inline, a cancelled push followed by a read, and no button at
// all on a node without the actions.
{
  const document = new FakeDocument();
  const el = (tag, cls = "", text = "") => {
    const node = document.createElement(tag);
    node.className = cls; node.textContent = text; return node;
  };
  const sessions = [];
  let dialog = null, reopen = null, replies = [], requests = [], renders = 0, dialogs = [];
  let actionsOffered = true, logOffered = false, confirmAnswer = true, confirms = [], toasts = [];
  const modal = (html, className = "", again = null) => {
    const m = document.createElement("div");
    m.className = "modal" + (className ? " " + className : "");
    m.innerHTML = html;
    document.body.appendChild(m);
    reopen = again;
    dialog = { m, close: () => m.remove() };
    dialogs.push(className);
    return dialog;
  };
  const context = vm.createContext({
    document, el, console, Date, modal, state: { backends: [] },
    api: (bid, path, options) => {
      requests.push([bid, path, JSON.parse(JSON.stringify(options))]);
      const reply = replies.shift();
      return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
    },
    sessionsFor: () => sessions, renderSidebar: () => { renders++; },
    sidebarSessionKey: (bid, sid) => `${bid}:${sid}`, backendSupportsSessionGit: () => true,
    backendSupportsSessionGitActions: () => actionsOffered,
    backendSupportsSessionGitLog: () => logOffered,
    modalConfirm: (title, text, options) => {
      confirms.push([title, text, JSON.parse(JSON.stringify(options))]);
      return Promise.resolve(confirmAnswer);
    },
    toast: (text, tone) => { toasts.push([text, tone]); },
    backendConnectionAllowed: () => true, sessionLocationLabel: s => `…/${s.cwd.split("/").pop()}`,
    fmtStamp: at => `at ${at}`, navigationSessionDialog: (bid, sid, open) => open(bid, { id: sid, cwd: "/p", git: null }),
  });
  vm.runInContext([
    between("function backendHasCapability(", "function backendSupportsShutdownNotice("),
    between("function backendSupportsCheckedPush(", "/* The sheet's History pages"),
    between("function sessionGitWork(", "/* The row itself is a button"),
    between("const SESSION_GIT_VERBS =", "function sessDot("),
  ].join("\n"), context);
  const settle = () => new Promise(resolve => setTimeout(resolve, 0));
  const text = selector => [...dialog.m.querySelectorAll(selector)].map(node => node.textContent);
  const facts = () => [...dialog.m.querySelectorAll(".ws-fact")]
    .map(row => [row.querySelector(".field-lbl").textContent, row.querySelector(".wsf-v").textContent,
                 row.querySelector(".wsf-v").className.replace("wsf-v", "").trim()]);
  const captions = () => text(".session-git-section .field-lbl");
  const buttons = () => [...dialog.m.querySelectorAll(".m-btns .btn")]
    .map(button => [button.textContent, button.className.replace("btn", "").trim(), button.disabled]);
  const lists = () => [...dialog.m.querySelectorAll(".session-git-list")].map(list => list.children.map(child => {
    if (child.classList.contains("sgl-group")) {
      const kind = child.querySelector(".sgl-kind");
      return [kind ? kind.textContent : "", child.querySelector(".sgl-rows").children.map(cell => cell.textContent)];
    }
    if (child.classList.contains("sgl-commits")) return child.children.map(cell => cell.textContent);
    return child.textContent;
  }));

  // the verbs git would use, from its own two-column codes
  const what = context.sessionGitWhat;
  assert.equal(what({ kind: "staged", code: "M." }), "modified");
  assert.equal(what({ kind: "staged", code: "A." }), "new file");
  assert.equal(what({ kind: "staged", code: "D." }), "deleted");
  assert.equal(what({ kind: "staged", code: "R." }), "renamed");
  assert.equal(what({ kind: "staged", code: "C." }), "copied");
  assert.equal(what({ kind: "staged", code: "T." }), "type changed");
  assert.equal(what({ kind: "staged", code: "MM" }), "modified · edited since staging");
  assert.equal(what({ kind: "staged", code: "AD" }), "new file · deleted since staging");
  assert.equal(what({ kind: "staged", code: "RT" }), "renamed · type changed since staging");
  assert.equal(what({ kind: "unstaged", code: ".M" }), "modified");
  assert.equal(what({ kind: "unstaged", code: ".D" }), "deleted");
  assert.equal(what({ kind: "unstaged", code: ".A" }), "new file");
  assert.equal(what({ kind: "untracked", code: "??" }), "");
  assert.equal(what({ kind: "conflicts", code: "UU" }), "both modified");
  assert.equal(what({ kind: "conflicts", code: "DD" }), "both deleted");
  assert.equal(what({ kind: "conflicts", code: "AU" }), "added by us");
  assert.equal(what({ kind: "conflicts", code: "UD" }), "deleted by them");
  assert.equal(what({ kind: "conflicts", code: "XY" }), "XY", "a code this does not know is shown as git wrote it");
  assert.equal(what({ kind: "staged", code: "X." }), "X");
  assert.equal(what({ kind: "", code: "" }), "");
  assert.equal(what({ kind: "staged" }), "");

  // the mark's tone as the sheet's State (values built inside the vm
  // context carry its own prototypes, hence the round trip)
  const stateOf = git => JSON.parse(JSON.stringify(context.sessionGitState(git)));
  const repo = { repo: true, checked_at: 1 };
  assert.deepEqual(stateOf({ ...repo, changes: 2, unpushed: 1 }), { text: "Uncommitted and unpushed work", tone: "warn" });
  assert.deepEqual(stateOf({ ...repo, changes: 2, unpushed: 0 }), { text: "Uncommitted work", tone: "warn" });
  assert.deepEqual(stateOf({ ...repo, changes: 0, unpushed: 3 }), { text: "Unpushed work", tone: "warn" });
  assert.deepEqual(stateOf({ ...repo, changes: 0, unpushed: 0 }), { text: "Nothing to commit or push", tone: "ok" });
  assert.deepEqual(stateOf({ ...repo, changes: 0, unpushed: null }), { text: "Nothing to commit · no remote", tone: "ok" });
  assert.deepEqual(stateOf({ ...repo, changes: null, unpushed: null, error: "no git" }), { text: "Could not be read · no git", tone: "bad" });
  assert.deepEqual(stateOf({ repo: null, checked_at: 1, error: "gone" }), { text: "Could not be checked · gone", tone: "bad" });
  assert.deepEqual(stateOf({ repo: false, checked_at: 1 }), { text: "No Git repository", tone: "" });
  assert.deepEqual(stateOf(repo), { text: "Repository", tone: "" });
  assert.deepEqual(stateOf(null), { text: "Not checked yet", tone: "" });

  const run = async () => {
    // opening: the row's record at once, the lists waiting on the read
    const row = { id: 1, name: "Garden", cwd: "/home/mira/garden/src", git: { repo: true, checked_at: 5,
      changes: 5, unpushed: 2, branch: "main", staged: 2, unstaged: 1, untracked: 1, conflicts: 1 } };
    sessions.length = 0; sessions.push(row);
    const read = { ok: true, git: { ...row.git, checked_at: 6 }, root: "/home/mira/garden", detail: {
      head: "abc1234def", upstream: "origin/main", ahead: 2, behind: 1, remotes: ["origin"], push_to: "origin/main",
      paths: [{ kind: "staged", code: "M.", path: "src/a.js" },
              { kind: "staged", code: "RM", path: "src/new name.js", from: "src/old.js" },
              { kind: "unstaged", code: ".D", path: "src/gone.js" },
              { kind: "untracked", code: "??", path: "notes/" },
              { kind: "conflicts", code: "UU", path: "src/index.js" }],
      commits: [{ hash: "abc1234", subject: "Tighten spacing", author: "Mira", at: 100 },
                { hash: "9876543", subject: "Shade map", author: "", at: null }],
      more_paths: 0, more_commits: 0 } };
    replies = [read];
    context.modalSessionGit(0, row);
    assert.deepEqual(dialogs, ["session-git-modal"]);
    assert.equal(dialog.m.querySelector(".session-git-intro"), null);
    assert.deepEqual(facts(), [["Branch", "main", ""], ["State", "Uncommitted and unpushed work", "warn"], ["Checked", "at 5", ""]]);
    assert.deepEqual(captions(), ["Changes · 5 · 2 staged, 1 unstaged, 1 untracked, 1 conflict", "Unpushed commits · 2"]);
    assert.deepEqual(lists(), [["Loading…"], ["Loading…"]]);
    assert.equal(dialog.m.querySelector("#session-git-refresh").disabled, true);
    assert.equal(dialog.m.getAttribute("aria-busy"), "true");
    assert.equal(document.activeElement, dialog.m.querySelector("#session-git-close"));
    assert.deepEqual(requests, [[0, "sessions/1/git", { timeoutMs: 45000 }]]);
    // Revert stands at the row's start from the row's own record, held
    // with Refresh while the read runs; Push waits for the read to say
    // where a push would go
    assert.deepEqual(buttons(), [["Revert", "btn-danger", true], ["Close", "", false], ["Refresh", "", true]]);
    await settle();
    assert.deepEqual(buttons(), [["Revert", "btn-danger", false], ["Close", "", false],
      ["Refresh", "", false], ["Push", "btn-pri", false]]);
    // the read: the root above the session's directory, the upstream, the
    // paths grouped the way git groups them, the commits, and the row's
    // record brought up to date - the list redrawn because it changed
    assert.deepEqual(facts(), [["Repository", "/home/mira/garden", ""], ["Branch", "main", ""],
      ["Upstream", "origin/main · 2 ahead, 1 behind", ""],
      ["State", "Uncommitted and unpushed work", "warn"], ["Checked", "at 6", ""]]);
    assert.deepEqual(captions(), ["Changes · 5 · 2 staged, 1 unstaged, 1 untracked, 1 conflict", "Unpushed commits · 2 · not on origin"]);
    assert.deepEqual(lists(), [[
      ["Staged", ["modified", "src/a.js", "renamed · edited since staging", "src/old.js → src/new name.js"]],
      ["Unstaged", ["deleted", "src/gone.js"]],
      ["Untracked", ["notes/"]],
      ["Conflicts", ["both modified", "src/index.js"]],
    ], [["abc1234", "Tighten spacing", "Mira · at 100", "9876543", "Shade map", ""]]]);
    const untracked = dialog.m.querySelectorAll(".sgl-path.full");
    assert.equal(untracked.length, 1, "an untracked path spans both columns: it has no verb");
    assert.equal(dialog.m.querySelector(".sgl-from").textContent, "src/old.js → ");
    assert.equal(dialog.m.querySelector("#session-git-refresh").disabled, false);
    assert.equal(dialog.m.getAttribute("aria-busy"), null);
    assert.equal(row.git.checked_at, 6, "the row carries the read's record");
    assert.equal(renders, 0, "an unchanged record redraws nothing");
    assert.ok(dialog.m.querySelector(".form-error").classList.contains("hidden"));

    // Refresh: one press one request, a press while it is pending sends
    // nothing; a changed count reaches the row and redraws the list; the
    // bounds' leftovers are counted at the foot of each list
    replies = [{ ...read, git: { ...read.git, checked_at: 7, changes: 6, untracked: 2 },
      detail: { ...read.detail, more_paths: 40, more_commits: 1 } }];
    dialog.m.querySelector("#session-git-refresh").click();
    dialog.m.querySelector("#session-git-refresh").click();
    assert.equal(requests.length, 2);
    await settle();
    assert.equal(row.git.changes, 6);
    assert.equal(renders, 1);
    assert.deepEqual(captions(), ["Changes · 6 · 2 staged, 1 unstaged, 2 untracked, 1 conflict", "Unpushed commits · 2 · not on origin"]);
    assert.deepEqual(lists()[0][4], "… and 40 more paths");
    assert.deepEqual(lists()[1][1], "… and 1 more commit");
    // a read that fails after one that answered keeps the lists and says
    // so inline; the first read failing leaves nothing to list
    replies = [new Error("HTTP 503")];
    dialog.m.querySelector("#session-git-refresh").click();
    await settle();
    assert.equal(dialog.m.querySelector(".form-error").textContent, "HTTP 503");
    assert.ok(!dialog.m.querySelector(".form-error").classList.contains("hidden"));
    assert.equal(lists().length, 2, "the last read's lists stay");
    assert.equal(dialog.m.querySelector("#session-git-refresh").disabled, false);
    dialog.m.querySelector("#session-git-close").click();
    assert.equal(dialog.m.isConnected, false);
    replies = [new Error("network error")];
    context.modalSessionGit(0, row);
    assert.deepEqual(lists(), [["Loading…"], ["Loading…"]]);
    await settle();
    assert.deepEqual(lists(), []);
    assert.equal(dialog.m.querySelector(".form-error").textContent, "network error");
    assert.deepEqual(facts().map(fact => fact[0]), ["Branch", "State", "Checked"], "the row's facts stay");
    dialog.close();

    // Back and Forward: the sheet is a dialog layer that reopens fresh for
    // the session as it is then
    assert.equal(typeof reopen, "function");
    replies = [{ ok: true, git: { repo: false, checked_at: 9 }, root: null, detail: null }];
    reopen();
    assert.deepEqual(dialogs.slice(-1), ["session-git-modal"]);
    await settle();
    assert.deepEqual(facts(), [["State", "No Git repository", ""], ["Checked", "at 9", ""]]);
    assert.deepEqual(lists(), [], "nothing to list outside a repository");
    dialog.close();

    // a clean repository says so on both lists; one with no remote has
    // nowhere to push; an unborn branch and a detached HEAD are named
    const clean = { id: 2, name: "", cwd: "/p", git: { repo: true, checked_at: 1, changes: 0, unpushed: 0, branch: "main",
      staged: 0, unstaged: 0, untracked: 0, conflicts: 0 } };
    const bare = { head: "1234567890", upstream: "origin/main", ahead: 0, behind: 0, remotes: ["origin"],
      paths: [], commits: [], more_paths: 0, more_commits: 0 };
    replies = [{ ok: true, git: clean.git, root: "/p", detail: bare }];
    context.modalSessionGit(0, clean);
    assert.equal(dialog.m.querySelector(".session-git-intro"), null);
    await settle();
    assert.deepEqual(facts(), [["Branch", "main", ""], ["Upstream", "origin/main · up to date", ""],
      ["State", "Nothing to commit or push", "ok"], ["Checked", "at 1", ""]]);
    assert.deepEqual(captions(), ["Changes · 0", "Unpushed commits · 0"]);
    assert.deepEqual(lists(), [["Nothing to commit"], ["Nothing to push"]]);
    dialog.close();
    replies = [{ ok: true, git: { ...clean.git, unpushed: null, branch: "trunk" }, root: "/p",
      detail: { ...bare, head: null, upstream: null, remotes: [] } }];
    context.modalSessionGit(0, { ...clean, git: { ...clean.git, unpushed: null } });
    await settle();
    assert.deepEqual(facts(), [["Branch", "trunk · no commits yet", ""], ["Upstream", "no remote", ""],
      ["State", "Nothing to commit · no remote", "ok"], ["Checked", "at 1", ""]]);
    assert.deepEqual(captions(), ["Changes · 0", "Unpushed commits · no remote"]);
    assert.deepEqual(lists(), [["Nothing to commit"], ["No remote to push to"]]);
    dialog.close();
    replies = [{ ok: true, git: { ...clean.git, unpushed: 1, branch: null }, root: "/p",
      detail: { ...bare, upstream: null, remotes: ["origin", "backup"],
        commits: [{ hash: "1234567", subject: "Five", author: "Mira", at: 3 }] } }];
    context.modalSessionGit(0, { ...clean, git: { ...clean.git, unpushed: 1, branch: null } });
    assert.deepEqual(captions(), ["Changes · 0", "Unpushed commits · 1"]);
    await settle();
    assert.deepEqual(facts(), [["Branch", "HEAD detached at 1234567", ""], ["Upstream", "not set", ""],
      ["State", "Unpushed work", "warn"], ["Checked", "at 1", ""]]);
    assert.deepEqual(captions(), ["Changes · 0", "Unpushed commits · 1 · not on any remote"]);
    assert.deepEqual(lists(), [["Nothing to commit"], [["1234567", "Five", "Mira · at 3"]]]);
    dialog.close();

    // git's refusal: the reason in the State fact, nothing to list and
    // nothing to act on
    replies = [{ ok: true, git: { repo: true, checked_at: 2, changes: null, unpushed: null,
      error: "detected dubious ownership in repository at '/p'" }, root: "/p", detail: null }];
    context.modalSessionGit(0, clean);
    await settle();
    assert.deepEqual(facts(), [["State", "Could not be read · detected dubious ownership in repository at '/p'", "bad"], ["Checked", "at 2", ""]]);
    assert.deepEqual(lists(), []);
    assert.deepEqual(buttons().map(b => b[0]), ["Close", "Refresh"]);
    dialog.close();

    // The actions. Push: one press one request through the operation
    // dialog, the answer landing on the row and the sheet at once - the
    // count gone, so the button with it and focus handed to Close - and
    // the toast naming what went where.
    const work = { id: 3, name: "Garden", cwd: "/home/mira/garden", git: { repo: true, checked_at: 1,
      changes: 3, unpushed: 2, branch: "main", staged: 1, unstaged: 1, untracked: 1, conflicts: 0 } };
    sessions.length = 0; sessions.push(work);
    const listing = { head: "abc1234def", upstream: "origin/main", ahead: 2, behind: 0, remotes: ["origin"],
      push_to: "origin/main", paths: [{ kind: "staged", code: "M.", path: "a" }, { kind: "unstaged", code: ".M", path: "b" },
      { kind: "untracked", code: "??", path: "c" }], commits: [{ hash: "abc1234", subject: "One", author: "Mira", at: 1 },
      { hash: "def5678", subject: "Two", author: "Mira", at: 2 }], more_paths: 0, more_commits: 0 };
    replies = [{ ok: true, git: { ...work.git }, root: "/home/mira/garden", detail: listing }];
    requests.length = 0; renders = 0; toasts.length = 0;
    context.modalSessionGit(0, work);
    await settle();
    assert.deepEqual(buttons().map(b => b[0]), ["Revert", "Close", "Refresh", "Push"]);
    const pushed = { ...work.git, checked_at: 2, unpushed: 0 };
    replies = [{ ok: true, git: pushed, root: "/home/mira/garden",
      detail: { ...listing, ahead: 0, commits: [] }, pushed: { to: "origin/main", commits: 2 } }];
    dialog.m.querySelector("#session-git-push").focus();
    dialog.m.querySelector("#session-git-push").click();
    dialog.m.querySelector("#session-git-push").click();
    assert.deepEqual(requests.slice(1), [[0, "sessions/3/git/push", { method: "POST",
      body: { branch: "main", head: listing.head, push_to: "origin/main" }, timeoutMs: 330000, operation: "Pushing" }]]);
    assert.deepEqual(buttons().map(b => b[2]), [true, false, true, true], "the row is held while the push runs");
    assert.equal(dialog.m.getAttribute("aria-busy"), "true");
    await settle();
    assert.deepEqual(buttons(), [["Revert", "btn-danger", false], ["Close", "", false], ["Refresh", "", false]]);
    assert.deepEqual(toasts, [["Pushed 2 commits to origin/main", "ok"]]);
    assert.equal(work.git, pushed, "the row carries the answer's record");
    assert.equal(renders, 1, "a changed record redraws the list");
    assert.deepEqual(facts()[2], ["State", "Uncommitted work", "warn"]);
    assert.deepEqual(captions()[1], "Unpushed commits · 0");
    assert.equal(document.activeElement, dialog.m.querySelector("#session-git-close"), "the pressed button is gone");
    assert.equal(dialog.m.getAttribute("aria-busy"), null);

    // Revert: the destructive confirm says what goes - the count, the
    // branch, the kinds - and names the work tree; Cancel sends nothing
    confirmAnswer = false; confirms.length = 0; toasts.length = 0; requests.length = 0;
    dialog.m.querySelector("#session-git-revert").click();
    await settle();
    assert.deepEqual(confirms, [["Revert 3 changes?",
      "Every uncommitted change in the work tree on main is discarded: 1 staged, 1 unstaged, 1 untracked. " +
      "Tracked paths return to the last commit and untracked paths are deleted; ignored files are kept. This cannot be undone.",
      { subject: "/home/mira/garden", confirmLabel: "Revert", destructive: true }]]);
    assert.deepEqual(requests, []);
    assert.deepEqual(buttons().map(b => b[0]), ["Revert", "Close", "Refresh"]);
    // Revert confirmed: one request, the answer landing like a read's,
    // the changes gone and the button with them
    confirmAnswer = true; confirms.length = 0;
    const reverted = { ...pushed, checked_at: 3, changes: 0, staged: 0, unstaged: 0, untracked: 0 };
    replies = [{ ok: true, git: reverted, root: "/home/mira/garden",
      detail: { ...listing, ahead: 0, commits: [], paths: [] }, reverted: { changes: 3 } }];
    dialog.m.querySelector("#session-git-revert").focus();
    dialog.m.querySelector("#session-git-revert").click();
    await settle();
    assert.deepEqual(requests, [[0, "sessions/3/git/revert", { method: "POST", body: {}, timeoutMs: 330000 }]]);
    assert.deepEqual(buttons(), [["Close", "", false], ["Refresh", "", false]]);
    assert.deepEqual(toasts, [["Reverted 3 changes", "ok"]]);
    assert.equal(work.git, reverted);
    assert.deepEqual(facts()[2], ["State", "Nothing to commit or push", "ok"]);
    assert.deepEqual(lists(), [["Nothing to commit"], ["Nothing to push"]]);
    assert.equal(document.activeElement, dialog.m.querySelector("#session-git-close"));
    dialog.close();

    // a conflict is named in the confirm; a refusal stays inline with the
    // buttons back; a push cancelled in the operation dialog is followed
    // by a read, because what it managed is unknown
    const merging = { id: 4, name: "", cwd: "/p/sub", git: { repo: true, checked_at: 1, changes: 2, unpushed: 1,
      branch: null, staged: 1, unstaged: 0, untracked: 0, conflicts: 1 } };
    sessions.length = 0; sessions.push(merging);
    replies = [{ ok: true, git: { ...merging.git }, root: "/p", detail: { ...listing, upstream: null, ahead: null, behind: null,
      remotes: ["origin", "backup"], push_to: null } }];
    requests.length = 0; toasts.length = 0; confirms.length = 0;
    context.modalSessionGit(0, merging);
    await settle();
    assert.deepEqual(buttons().map(b => b[0]), ["Revert", "Close", "Refresh"], "no Push without a place to push to");
    replies = [new Error("Main or another session is using this project; try again when it is idle")];
    dialog.m.querySelector("#session-git-revert").click();
    await settle();
    assert.deepEqual(confirms.map(c => [c[0], c[2].subject]), [["Revert 2 changes?", "/p"]]);
    assert.ok(confirms[0][1].startsWith("Every uncommitted change in the work tree is discarded: 1 staged, 1 conflict. "), confirms[0][1]);
    assert.ok(confirms[0][1].includes(" A merge stopped on a conflict is abandoned. This cannot be undone."), confirms[0][1]);
    assert.deepEqual(requests.map(r => r[1]), ["sessions/4/git", "sessions/4/git/revert"]);
    assert.equal(dialog.m.querySelector(".form-error").textContent, "Main or another session is using this project; try again when it is idle");
    assert.deepEqual(buttons().map(b => b[2]), [false, false, false], "the row is back after a refusal");
    assert.deepEqual(toasts, []);
    dialog.close();
    replies = [{ ok: true, git: { ...work.git, changes: 0, staged: 0, unstaged: 0, untracked: 0, unpushed: 2 },
      root: "/home/mira/garden", detail: listing }];
    sessions.length = 0; sessions.push({ ...work, git: { ...work.git, changes: 0, unpushed: 2 } });
    context.state.backends.push({ id: 7, capabilities: ["session-git-actions"] });
    context.modalSessionGit(7, sessions[0]);
    await settle();
    assert.deepEqual(buttons().map(b => b[0]), ["Close", "Refresh", "Push"], "no Revert without changes");
    const cancelled = Object.assign(new Error("Operation cancelled"), { cancelled: true });
    replies = [cancelled, { ok: true, git: { ...sessions[0].git, unpushed: 1 }, root: "/home/mira/garden", detail: listing }];
    requests.length = 0;
    dialog.m.querySelector("#session-git-push").click();
    await settle(); await settle();
    assert.deepEqual(requests.map(r => r[1]), ["sessions/3/git/push", "sessions/3/git"]);
    assert.deepEqual(requests[0][2].body, {}, "older nodes receive the original push request");
    context.state.backends[0].capabilities.push("session-git-checked-push");
    assert.equal(context.backendSupportsCheckedPush(7), true);
    assert.ok(dialog.m.querySelector(".form-error").classList.contains("hidden"), "a cancel is not a failure");
    assert.deepEqual(captions()[1], "Unpushed commits · 1 · not on origin");
    dialog.close();
    // a node without the actions: the row is Close and Refresh, whatever
    // the counts
    actionsOffered = false;
    replies = [{ ok: true, git: { ...work.git }, root: "/home/mira/garden", detail: listing }];
    context.modalSessionGit(0, work);
    await settle();
    assert.deepEqual(buttons(), [["Close", "", false], ["Refresh", "", false]]);
    dialog.close();
    actionsOffered = true;

    // The History: the short log of everything on HEAD on the unpushed
    // list's own commit grid (hash, subject, author · stamp),
    // read a page at a time through the node's own route once the sheet's
    // read has answered - never before it, and never on a node without the
    // route - its caption the node's total, the next page asked for when
    // the list is scrolled to its foot or Load more is pressed, a failed
    // page kept with its reason and a Try again, a fresh read starting it
    // over with a page from before it dropped.
    const page = (skip, total, subjects) => ({ ok: true, total, skip, more: skip + subjects.length < total,
      commits: subjects.map((subject, at) => ({ hash: `h${skip + at}`, subject, author: "Mira", at: skip + at })) });
    /* the history's rows as the unpushed list's are read: one cell each
       for the hash, the subject and the author · stamp, three a commit */
    const logRows = () => {
      const grid = dialog.m.querySelector(".session-git-log .sgl-commits");
      const cells = grid ? grid.children.map(cell => cell.textContent) : [];
      assert.equal(cells.length % 3, 0, "three cells a commit");
      return Array.from({ length: cells.length / 3 }, (_, at) => cells.slice(3 * at, 3 * at + 3));
    };
    const foot = () => { const node = dialog.m.querySelector(".session-git-log .sgl-foot"); return node ? node.textContent : null; };
    const logCaption = () => captions().find(caption => caption.startsWith("History"));
    const hundred = (skip, total) => page(skip, total, Array.from({ length: Math.min(100, total - skip) },
      (_, at) => `Entry ${total - skip - at}`));
    const look = { ok: true, git: { ...work.git }, root: "/home/mira/garden", detail: listing };
    replies = [look];
    requests.length = 0;
    context.modalSessionGit(0, work);
    await settle();
    assert.equal(logCaption(), undefined, "a node without the route has no History");
    assert.deepEqual(requests.map(r => r[1]), ["sessions/3/git"]);
    dialog.close();
    logOffered = true;
    replies = [look, hundred(0, 250)];
    requests.length = 0;
    context.modalSessionGit(0, work);
    // until the read answers the caption has no count and the list waits
    assert.equal(logCaption(), "History · …");
    assert.deepEqual(lists()[2], ["Loading…"]);
    assert.deepEqual(requests.map(r => r[1]), ["sessions/3/git"], "no page before the read");
    await settle();
    assert.deepEqual(requests.map(r => r[1]), ["sessions/3/git", "sessions/3/git/log?skip=0&limit=100"]);
    assert.deepEqual(requests[1][2], { timeoutMs: 45000 });
    assert.equal(logCaption(), "History · 250");
    const rows = logRows();
    assert.equal(rows.length, 100);
    // each row as the unpushed list draws one: the hash, the subject, and
    // who made it and when through the console's one stamp
    assert.deepEqual(rows[0], ["h0", "Entry 250", "Mira · at 0"]);
    assert.deepEqual(rows[99], ["h99", "Entry 151", "Mira · at 99"]);
    const grid = dialog.m.querySelector(".session-git-log .sgl-commits");
    assert.deepEqual(grid.children.slice(0, 3).map(cell => cell.className), ["sgl-hash", "sgl-subject", "sgl-meta"],
      "the unpushed list's own cells");
    assert.deepEqual(lists()[1], [["abc1234", "One", "Mira · at 1", "def5678", "Two", "Mira · at 2"]],
      "the unpushed list itself, drawn the same way");
    assert.deepEqual(lists()[2][0].slice(0, 6), ["h0", "Entry 250", "Mira · at 0", "h1", "Entry 249", "Mira · at 1"],
      "and read the same way");
    assert.equal(foot(), "Load 100 more");
    // a scroll short of the foot asks nothing; one at the foot asks for
    // the next page, and a second scroll while it is on its way asks no
    // second time
    // a read rebuilds the list, so the box is looked up afresh each time
    const logBox = () => dialog.m.querySelector(".session-git-log");
    const scrollTo = (top, height = 2000) => {
      const box = logBox();
      box.scrollHeight = height; box.clientHeight = 300; box.scrollTop = top;
      box.dispatchEvent(new FakeEvent("scroll"));
    };
    scrollTo(1000);
    assert.equal(requests.length, 2, "short of the foot");
    replies = [hundred(100, 250)];
    scrollTo(1700);
    logBox().dispatchEvent(new FakeEvent("scroll"));
    assert.equal(requests.length, 3);
    assert.equal(requests[2][1], "sessions/3/git/log?skip=100&limit=100");
    assert.equal(foot(), "Loading…");
    await settle();
    assert.equal(logRows().length, 200);
    assert.deepEqual(logRows()[100], ["h100", "Entry 150", "Mira · at 100"]);
    assert.equal(foot(), "Load 50 more", "the foot counts what is left");
    // the last page by a press on Load more: no more after it
    replies = [hundred(200, 250)];
    dialog.m.querySelector(".session-git-log .sgl-load").click();
    assert.equal(requests[3][1], "sessions/3/git/log?skip=200&limit=100");
    await settle();
    assert.equal(logRows().length, 250);
    assert.deepEqual(logRows()[249], ["h249", "Entry 1", "Mira · at 249"]);
    assert.equal(foot(), null, "nothing more: no foot");
    scrollTo(4000, 5000);
    assert.equal(requests.length, 4, "a scroll at the foot of a complete history asks nothing");
    // a fresh read starts the history over, and a page from before it
    // lands nowhere
    let late = null;
    context.api = (bid, path, options) => {
      requests.push([bid, path, JSON.parse(JSON.stringify(options))]);
      if (path.includes("/git/log?skip=100")) return new Promise(resolve => { late = resolve; });
      const reply = replies.shift();
      return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
    };
    replies = [look, hundred(0, 250)];
    dialog.m.querySelector("#session-git-refresh").click();
    // a refresh sends the read alone; the sheet re-reads the log after it
    await settle();
    assert.deepEqual(requests.slice(4).map(r => r[1]), ["sessions/3/git", "sessions/3/git/log?skip=0&limit=100"]);
    assert.equal(logRows().length, 100);
    scrollTo(1700);
    assert.equal(requests[6][1], "sessions/3/git/log?skip=100&limit=100");
    replies = [look, hundred(0, 3)];
    dialog.m.querySelector("#session-git-refresh").click();
    await settle();
    assert.equal(logCaption(), "History · 3");
    assert.equal(logRows().length, 3);
    late(hundred(100, 250));
    await settle();
    assert.equal(logRows().length, 3, "the page from before the read is dropped");
    assert.equal(foot(), null);
    // a page that fails keeps what was listed, says why at the foot, and
    // Try again asks for the same page
    context.api = (bid, path, options) => {
      requests.push([bid, path, JSON.parse(JSON.stringify(options))]);
      const reply = replies.shift();
      return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
    };
    replies = [look, hundred(0, 250), new Error("HTTP 503")];
    dialog.m.querySelector("#session-git-refresh").click();
    await settle();
    scrollTo(1700);
    await settle();
    assert.equal(logRows().length, 100);
    assert.equal(foot(), "Could not read the history · HTTP 503 Try again");
    replies = [hundred(100, 250)];
    dialog.m.querySelector(".session-git-log .sgl-load").click();
    assert.equal(requests[requests.length - 1][1], "sessions/3/git/log?skip=100&limit=100");
    await settle();
    assert.equal(logRows().length, 200);
    assert.equal(foot(), "Load 50 more");
    dialog.close();
    // an unborn branch: nothing to list, and the foot says so
    replies = [look, page(0, 0, [])];
    context.modalSessionGit(0, work);
    await settle();
    assert.equal(logCaption(), "History · 0");
    assert.deepEqual(logRows(), []);
    assert.equal(foot(), "No commits yet");
    // a read that fails on opening lists nothing and asks for no page
    replies = [new Error("HTTP 503")];
    requests.length = 0;
    context.modalSessionGit(0, { ...work, git: { ...work.git } });
    await settle();
    assert.deepEqual(requests.map(r => r[1]), ["sessions/3/git"]);
    assert.equal(logCaption(), undefined);
    dialog.close();
    logOffered = false;
    console.log("sidebar git sheet tests passed");
  };
  run().catch(error => { console.error(error); process.exit(1); });
}
