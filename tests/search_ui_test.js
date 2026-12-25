/* Run with node tests/search_ui_test.js. No browser, engine, network or quota.
   The Search tab's results against the fake DOM, through the real SearchView:
   a query fanned out to the online backends, the "Show all N matches" button
   a session with more hits than the first page gets, the page it loads and
   the pages after it, a failure that hands the button back with its own
   label, and the page requests cancelled - silently - when a new search
   replaces the results or the tab closes, while a page that Back has moved
   into history's memory still lands in its own list. Then the live filters:
   a backend, kind, time or sort change once a search has run searches again
   for the results' own query and leaves the box's draft alone, while a
   filter before the first search, a choice already made, the last kind, a
   reachability repaint and typing ask nothing. A backend that refused the
   search says why, and "No matches" is said only when one has searched.
   A backend that takes longer than the others is not waited for: their
   results are drawn, its own are sorted in among them when they come -
   the same order whoever answers first - and a result being read, pointed
   at or expanded keeps its place on the screen and its node.
   Then the chosen sessions: the Sessions row's chips, the pick list (its
   backends, rows, filter, keys, ticks that keep it open, greyed rows on a
   backend that is offline or cannot hold a search to its sessions), the
   backends following the picks, each backend asked only for its own chosen
   sessions and their tasks, the query box saying what it will search, and
   the picks in the search's own history destination. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const { FakeDocument, FakeEvent } = require("./fake_dom.js");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  if (start < 0 || end < 0) throw new Error("slice not found: " + from);
  return source.slice(start, end);
};

const document = new FakeDocument();
const el = (tag, cls = "", text = "") => {
  const node = document.createElement(tag); node.className = cls; node.textContent = text; return node;
};
const state = {
  backends: [{ id: 7, name: "Peer", capabilities: ["session-search"] },
             { id: 8, name: "Asleep", capabilities: ["session-search"] }],
  remoteOk: { 7: true, 8: false },
  sessions: [], remoteSessions: {},
};
const sessionsFor = bid => bid ? (state.remoteSessions[bid] || []) : state.sessions;
/* Every request is held until the test answers it, the way a backend
   answers in its own time, and honours the signal the way api() does: an
   abort rejects at once with a cancelled error. */
let requests = [], toasts = [], opened = [], stops = 0;
function api(bid, route, options = {}) {
  const request = { bid, route, options, params: new URLSearchParams(route.split("?")[1] || "") };
  requests.push(request);
  return new Promise((resolve, reject) => {
    request.resolve = resolve;
    request.reject = reject;
    if (options.signal) options.signal.addEventListener("abort", () => reject(
      Object.assign(new Error("Request cancelled"), { cancelled: true })), { once: true });
  });
}
/* the moment the first answers are gathered for passes when the test says so */
let gathers = [];
const context = vm.createContext({
  document, el, state, api, console,
  setTimeout: (run, ms) => { const timer = { run, ms }; gathers.push(timer); return timer; },
  clearTimeout: timer => { gathers = gathers.filter(item => item !== timer); }, AbortController, URLSearchParams,
  toast: (text, tone) => toasts.push({ text: context.toastText(text), tone }),
  navigationRemember() {}, navigationChanged() { stops++; },
  lsGet: () => null, lsSet() {},
  backendName: bid => bid ? state.backends.find(node => node.id === bid).name : "Studio",
  sessDot: () => el("span", "sdot"), provIcon: () => el("svg"),
  sessionLocationTitle: session => session.cwd || "",
  fmtStamp: ts => "t" + ts,
  openSessionLocation: (bid, sid, session, seq) => opened.push({ bid, sid, seq }),
  sessionsFor, findSessionMeta: (bid, sid) => sessionsFor(bid).find(s => s.id === sid),
  sortNodeGroups: nodes => nodes, scheduledRunHidden: () => false,
  plusIcon: () => el("svg", "plus"), xIcon: () => el("svg", "x"),
  choiceSvg: kind => el("svg", "choice-" + kind), focusOnShow: () => true,
  positionAnchoredMenu: () => ({ top: 0, left: 0 }),
  /* the shared floats' door: every .dyn float goes, saying whether the
     anchor's own was among them */
  closeAllMenus: anchor => {
    let was = false;
    for (const menu of document.querySelectorAll(".dyn")) {
      if (anchor && menu._anchor === anchor) was = true;
      menu.remove();
    }
    return was;
  },
});
vm.runInContext([
  "let navigationSearchSequence = 0;",
  between("function toastText(", "/* The console's one tone vocabulary"),
  between("function choiceOptionNode(", "function closeChoiceMenu("),
  between("function mergeSidebarRows(", "function renderSidebar("),
  between("const SEARCH_KIND_CHIPS =", "class SettingsView {"),
  "Object.assign(globalThis, { SearchView, SEARCH_PER_SESSION, SEARCH_PAGE, SEARCH_KIND_CHIPS, SEARCH_GATHER });",
].join("\n"), context);
const { SearchView, SEARCH_PER_SESSION, SEARCH_PAGE, SEARCH_KIND_CHIPS, SEARCH_GATHER } = context;

const settle = () => new Promise(resolve => setImmediate(resolve));
const match = (seq, kind = "assistant") => ({ seq, kind, ts: seq, snippet: `hit ${seq} here` });
const group = (id, total, shown = Math.min(total, SEARCH_PER_SESSION)) => ({
  session: { id, name: `Session ${id}`, engine: "claude", cwd: "/p" },
  total, matches: Array.from({ length: shown }, (_, i) => match(i + 1)),
});
const buttons = root => root.querySelectorAll("button");
const showAll = hit => buttons(hit).find(node => node.classList.contains("sh-more"));
const rows = hit => hit.querySelector(".sh-matches").children;

async function search(view, query, replies) {
  view.input.value = query;
  const pending = view.runSearch();
  await settle();
  const answered = requests.splice(0);
  assert.equal(answered.length, Object.keys(replies).length, "one request per online backend");
  for (const request of answered) request.resolve(replies[request.bid]);
  await pending;
}

/* Results as they arrive. Three backends; the test decides who answers when
   and when the moment the first answers are gathered for is over. */
async function arrivals() {
  state.remoteOk[8] = true;
  const view = new SearchView({ id: "search", type: "search" });
  document.body.appendChild(view.root);
  const names = () => [...view.resultsBox.children].map(hit =>
    hit.querySelector(".sh-name") ? hit.querySelector(".sh-name").textContent : hit.textContent);
  const start = async query => {
    view.input.value = query;
    const done = view.runSearch();
    await settle();
    const asked = Object.fromEntries(requests.splice(0).map(request => [request.bid, request]));
    assert.deepEqual(Object.keys(asked), ["0", "7", "8"]);
    assert.equal(gathers.length, 1);
    assert.equal(gathers[0].ms, SEARCH_GATHER);
    return { done, asked, async reply(bid, data) { asked[bid].resolve(data); await settle(); },
      async gathered() { gathers.pop().run(); await settle(); } };
  };
  const at = (id, ts, total = 1) => ({ ...group(id, total), matches:
    Array.from({ length: Math.min(total, SEARCH_PER_SESSION) }, (_, i) => ({ ...match(i + 1), ts: ts - i })) });
  const answer = (...groups) => ({ total: groups.reduce((sum, item) => sum + item.total, 0),
    session_total: groups.length, sessions: groups });
  const studio = answer(at(1, 50, 9), at(2, 40)), peer = answer(at(5, 90), at(6, 10)), asleep = answer(at(8, 70, 3));

  /* The order is the same whichever backend answers first. */
  for (const [order, expected] of [
    ["relevance", ["Session 5", "Session 8", "Session 1", "Session 2", "Session 6"]],
    ["recent", ["Session 2", "Session 5", "Session 8", "Session 1", "Session 6"]]]) {
    view.order = order;
    for (const turns of [[0, 7, 8], [8, 7, 0], [7, 0, 8]]) {
      const run = await start("ground");
      await run.gathered();
      assert.equal(view.resultsBox.children.length, 0, "nobody has answered yet");
      assert.match(view.statusBox.textContent, /^Searching 3 backends…$/);
      for (const bid of turns) await run.reply(bid, { 0: answer(at(1, 50, 9), at(2, 95)), 7: peer, 8: asleep }[bid]);
      await run.done;
      assert.deepEqual(names(), expected, `${order} ${turns}`);
      assert.match(view.statusBox.textContent, /^15 matches in 5 sessions · searched 3 backends$/);
      assert.equal(gathers.length, 0);
    }
  }
  view.order = "relevance";

  /* Answers within the first moment are drawn in one go, and all of them at
     once when nobody is left to wait for. */
  let run = await start("ground");
  await run.reply(0, studio);
  assert.equal(view.resultsBox.children.length, 0, "the others get a moment");
  await run.reply(7, peer);
  await run.reply(8, asleep);
  await run.done;
  assert.equal(view.resultsBox.children.length, 5);
  assert.equal(gathers.length, 0, "and the moment ends with the last of them");

  /* Then a slow one is not waited for: the status says who is missing. */
  run = await start("ground");
  await run.reply(7, peer);
  await run.gathered();
  assert.deepEqual(names(), ["Session 5", "Session 6"]);
  assert.match(view.statusBox.textContent, /^2 matches in 2 sessions · still searching 2 backends…$/);
  assert.ok(view.statusBox.querySelector(".spinner"));
  assert.equal(view.goButton.textContent, "Cancel");
  await run.reply(0, studio);
  assert.deepEqual(names(), ["Session 5", "Session 1", "Session 2", "Session 6"]);
  assert.match(view.statusBox.textContent, /^12 matches in 4 sessions · still searching Asleep…$/);
  /* one that is expanded meanwhile keeps its rows and its place in the list */
  const open = view.resultsBox.children[1];
  showAll(open).click();
  requests.pop().resolve({ total: 9, matches: Array.from({ length: 9 }, (_, i) => match(i + 1)) });
  await settle();
  assert.equal(rows(open).length, 9);
  await run.reply(8, asleep);
  await run.done;
  assert.deepEqual(names(), ["Session 5", "Session 8", "Session 1", "Session 2", "Session 6"]);
  assert.equal(view.resultsBox.children[2], open, "results on the page are never drawn again");
  assert.equal(rows(open).length, 9);
  assert.match(view.statusBox.textContent, /^15 matches in 5 sessions · searched 3 backends$/);
  assert.equal(view.statusBox.querySelector(".spinner"), null);

  /* No match yet is not "No matches", and a failure is told at the end. */
  run = await start("ground");
  await run.reply(0, answer());
  await run.gathered();
  assert.match(view.statusBox.textContent, /^Searching 2 backends…$/);
  assert.equal(view.resultsBox.children.length, 0);
  run.asked[8].reject(new Error("timed out")); await settle();
  assert.match(view.statusBox.textContent, /^Searching Peer…$/);
  await run.reply(7, answer());
  await run.done;
  assert.deepEqual(names(), ['No matches for "ground"']);
  assert.match(view.statusBox.textContent, /^Asleep: timed out$/);

  /* Cancel keeps what was found, and says what it is. */
  run = await start("ground");
  await run.reply(0, studio);
  await run.gathered();
  view.goButton.click();
  await run.done;
  assert.ok(run.asked[7].options.signal.aborted);
  assert.deepEqual(names(), ["Session 1", "Session 2"]);
  assert.equal(view.statusBox.textContent, "Search cancelled · 10 matches in 2 sessions so far");
  assert.equal(view.goButton.textContent, "Search");
  /* before anything was drawn there is nothing to keep, and a new search
     takes everything away; nobody draws for a search that is over */
  run = await start("ground");
  assert.equal(view.resultsBox.children.length, 0);
  await run.reply(0, studio);
  const late = gathers[0];
  view.cancelSearch();
  assert.equal(view.statusBox.textContent, "Search cancelled");
  late.run();
  await run.done;
  assert.equal(view.resultsBox.children.length, 0);
  assert.equal(gathers.length, 0);

  /* What the person is at stays where it is on the screen. Each result is
     100 high and starts 300 down the page, in a window of 600. */
  const layout = () => {
    view.scroller.getBoundingClientRect = () => ({ top: 0, bottom: 600 });
    for (const hit of view.resultsBox.children) hit.getBoundingClientRect = () => {
      const top = 300 + 100 * [...view.resultsBox.children].indexOf(hit) - view.scroller.scrollTop;
      return { top, bottom: top + 100 };
    };
  };
  const real = view.searchHitNode;
  view.searchHitNode = function (...args) { const hit = real.apply(this, args); queueLayout(hit); return hit; };
  const queueLayout = hit => { hit.getBoundingClientRect = () => {
    const top = 300 + 100 * [...view.resultsBox.children].indexOf(hit) - view.scroller.scrollTop;
    return { top, bottom: top + 100 };
  }; };
  layout();
  const over = (hit, type = "pointermove") => (hit || view.resultsBox).dispatchEvent(new FakeEvent(type, { bubbles: true }));
  const cases = [
    ["nobody is at one", () => {}, 0],
    ["pointed at", hits => over(hits[1].querySelector(".sh-match")), 200],
    ["pointed at, then left", hits => { over(hits[1]); over(null, "pointerleave"); }, 0],
    ["holding the keys", hits => hits[0].querySelector(".sh-head").focus(), 100],
    ["scrolled to", () => { view.scroller.scrollTop = 420; }, 420 + 200],
    ["pointed at but scrolled away", hits => { over(hits[0]); view.scroller.scrollTop = 420; }, 420 + 200],
  ];
  for (const [what, act, scrolled] of cases) {
    document.activeElement = null;
    view.scroller.scrollTop = 0;
    run = await start("ground");
    await run.reply(0, studio);
    await run.gathered();
    act([...view.resultsBox.children]);
    await run.reply(7, answer(at(5, 90), at(6, 45)));
    assert.deepEqual(names(), ["Session 5", "Session 1", "Session 6", "Session 2"]);
    assert.equal(view.scroller.scrollTop, scrolled, what);
    await run.reply(8, answer());
    await run.done;
    assert.equal(view.scroller.scrollTop, scrolled, what + ", to the end");
  }
  document.activeElement = null;
  view.destroy();
  state.remoteOk[8] = false;
  assert.deepEqual(toasts, []);
}

async function main() {
  const view = new SearchView({ id: "search", type: "search" });
  document.body.appendChild(view.root);

  /* The query goes to this console and the online peer only; a session
     with more matches than its first page carries the button. */
  await search(view, "dashboard", {
    0: { total: 14, session_total: 2, sessions: [group(1, 12), group(2, 2)] },
    7: { total: 3, session_total: 1, sessions: [group(5, 3)] },
  });
  assert.equal(view.searchController, null);
  assert.equal(view.goButton.textContent, "Search");
  assert.match(view.statusBox.textContent, /17 matches in 3 sessions · searched 2 backends/);
  assert.match(view.statusBox.textContent, /1 backend skipped \(offline\)/);
  const hits = view.resultsBox.querySelectorAll(".search-hit");
  assert.equal(hits.length, 3);
  const [big, small, peer] = hits;
  assert.equal(rows(big).length, SEARCH_PER_SESSION);
  assert.equal(showAll(big).textContent, "Show all 12 matches");
  assert.equal(showAll(small), undefined, "a session shown whole has no button");
  assert.equal(showAll(peer), undefined);
  assert.equal(big.querySelector(".sh-count").textContent, "12 matches");
  rows(big)[2].click();
  assert.deepEqual(opened.pop(), { bid: 0, sid: 1, seq: 3 }, "a row opens its own message");

  /* The regression: the press asks the backend for that session's page
     with the search's own filters and a live signal, and throws nothing. */
  showAll(big).click();
  assert.deepEqual(toasts, [], "the press raises no notice of its own");
  assert.equal(showAll(big).disabled, true, "the press is loading, not failing");
  assert.equal(showAll(big).textContent, "Loading…");
  assert.equal(requests.length, 1, "the press makes exactly one request");
  let page = requests.pop();
  assert.equal(page.bid, 0);
  assert.equal(page.params.get("q"), "dashboard");
  assert.equal(page.params.get("sid"), "1");
  assert.equal(page.params.get("limit"), String(SEARCH_PAGE));
  assert.equal(page.params.get("offset"), "0");
  assert.equal(page.params.has("per"), false, "a page is not a fan-out query");
  assert.ok(page.options.signal instanceof AbortSignal && !page.options.signal.aborted);
  assert.equal(view.pageRequests.size, 1);
  page.resolve({ total: 12, matches: Array.from({ length: 12 }, (_, i) => match(i + 1)) });
  await settle();
  assert.equal(rows(big).length, 12, "the page replaces the preview");
  assert.equal(showAll(big), undefined, "everything shown removes the button");
  assert.equal(view.pageRequests.size, 0);
  assert.deepEqual(toasts, []);
  assert.equal(rows(big)[11].querySelector("mark").textContent, "12");

  /* A session with more than one page keeps loading from where it stopped. */
  await search(view, "cards", {
    0: { total: 120, session_total: 1, sessions: [group(3, 120)] },
    7: { total: 0, session_total: 0, sessions: [] },
  });
  const long = view.resultsBox.querySelector(".search-hit");
  showAll(long).click();
  page = requests.pop();
  assert.equal(page.params.get("offset"), "0");
  page.resolve({ total: 120, matches: Array.from({ length: SEARCH_PAGE }, (_, i) => match(i + 1)) });
  await settle();
  assert.equal(rows(long).length, SEARCH_PAGE);
  assert.equal(showAll(long).textContent, `Load more (${SEARCH_PAGE} of 120)`);
  assert.equal(showAll(long).disabled, false);
  showAll(long).click();
  page = requests.pop();
  assert.equal(page.params.get("offset"), String(SEARCH_PAGE), "the next page starts after the rows shown");
  assert.equal(page.params.get("sid"), "3");
  page.resolve({ total: 120, matches: Array.from({ length: SEARCH_PAGE }, (_, i) => match(SEARCH_PAGE + i + 1)) });
  await settle();
  assert.equal(rows(long).length, 2 * SEARCH_PAGE, "a later page appends");
  assert.equal(rows(long)[0].querySelector("mark").textContent, "1");
  assert.equal(showAll(long).textContent, `Load more (${2 * SEARCH_PAGE} of 120)`);

  /* A failed page is one notice in the console's grammar, and the button
     comes back with the label it had - a continuation still says so. */
  showAll(long).click();
  requests.pop().reject(new Error("network error"));
  await settle();
  assert.deepEqual(toasts.splice(0), [{ text: "Studio: Could not load matches · network error", tone: "bad" }]);
  assert.equal(showAll(long).disabled, false);
  assert.equal(showAll(long).textContent, `Load more (${2 * SEARCH_PAGE} of 120)`);
  assert.equal(rows(long).length, 2 * SEARCH_PAGE, "nothing shown is lost");
  assert.equal(view.pageRequests.size, 0);
  showAll(long).click();
  page = requests.pop();
  assert.equal(page.params.get("offset"), String(2 * SEARCH_PAGE), "the retry continues from the same place");
  page.resolve({ total: 120, matches: [match(101)] });
  await settle();
  assert.equal(rows(long).length, 2 * SEARCH_PAGE + 1);

  /* A new search replaces the results, so a page still on its way is
     cancelled without a notice; its button is handed back so a list that
     Back brings out of history's memory can be pressed again. */
  showAll(long).click();
  page = requests.pop();
  assert.equal(view.pageRequests.size, 1);
  const kept = [...view.resultsBox.children];
  const pending = view.runSearch();
  await settle();
  assert.equal(page.options.signal.aborted, true, "replacing the results aborts their pages");
  assert.equal(view.pageRequests.size, 0);
  assert.equal(long.isConnected, false);
  assert.equal(showAll(long).disabled, false);
  assert.equal(showAll(long).textContent, `Load more (${2 * SEARCH_PAGE + 1} of 120)`);
  assert.deepEqual(toasts, [], "a cancelled page is not a failure");
  for (const request of requests.splice(0))
    request.resolve({ total: 6, session_total: 1, sessions: [group(9, 6)] });
  await pending;
  assert.equal(view.resultsBox.querySelectorAll(".search-hit").length, 2);

  /* Back swaps the results for remembered ones without a new search: a
     page requested before the swap is not the swapped-in list's, but it
     is its own list's, and lands there for Forward to show. */
  const fresh = view.resultsBox.querySelector(".search-hit");
  showAll(fresh).click();
  page = requests.pop();
  view.resultsBox.replaceChildren(...kept);   // what navigationApply does for Back
  assert.equal(fresh.isConnected, false);
  assert.equal(page.options.signal.aborted, false, "history's swap cancels nothing");
  page.resolve({ total: 6, matches: Array.from({ length: 6 }, (_, i) => match(i + 1)) });
  await settle();
  assert.equal(rows(fresh).length, 6, "the page lands in the list it was pressed in");
  assert.equal(showAll(fresh), undefined);
  assert.equal(rows(kept[0]).length, 2 * SEARCH_PAGE + 1, "the list on show is untouched");
  assert.deepEqual(toasts, []);

  /* Closing the tab ends a page in flight the same way. */
  showAll(kept[0]).click();
  page = requests.pop();
  view.destroy();
  await settle();
  assert.equal(page.options.signal.aborted, true, "a closed tab ends its page requests");
  assert.equal(view.pageRequests.size, 0);
  assert.equal(showAll(kept[0]).disabled, false);
  assert.deepEqual(toasts, []);
  assert.equal(view.root.isConnected, false);

  await arrivals();

  /* ---- live filters ---- */
  const live = new SearchView({ id: "search", type: "search" });
  document.body.appendChild(live.root);
  const kindChip = label => [...live.kindsBox.children].find(chip => chip.textContent === label);
  const nodeChip = name => [...live.nodesBox.children].find(chip =>
    chip.querySelector(".search-chip-label").textContent === name);
  const seg = (box, label) => [...box.children].find(btn => btn.textContent === label);
  const empty = { total: 0, session_total: 0, sessions: [] };
  const answer = (reply = { total: 1, session_total: 1, sessions: [group(1, 1)] }) => {
    for (const request of requests.splice(0)) request.resolve(request.bid ? empty : reply);
    return settle();
  };
  const kindsExcept = key => SEARCH_KIND_CHIPS.map(chip => chip.key).filter(k => k !== key).join(",");

  /* Before the first search a filter is a setting for it: nothing is asked
     and no destination is recorded. */
  let marker = stops;
  kindChip("Tools").click();
  seg(live.timeBox, "7 days").click();
  seg(live.orderBox, "Newest").click();
  nodeChip("Peer").click();
  await settle();
  assert.equal(requests.length, 0, "a filter before the first search asks nothing");
  assert.equal(stops, marker);
  assert.equal(JSON.stringify([live.kinds.has("tool"), live.timeKey, live.order, [...live.excludedNodes]]),
    JSON.stringify([false, "week", "recent", [7]]), "the settings are still taken");
  kindChip("Tools").click();
  seg(live.timeBox, "Any time").click();
  seg(live.orderBox, "Relevance").click();
  nodeChip("Peer").click();
  await settle();
  assert.equal(requests.length, 0);

  /* Results up, and a draft in the box nobody submitted: a kind pressed
     off searches again for the query the results answer, with the kinds
     that remain, and the draft stays where it was. */
  await search(live, "dashboard", {
    0: { total: 14, session_total: 2, sessions: [group(1, 12), group(2, 2)] },
    7: { total: 3, session_total: 1, sessions: [group(5, 3)] },
  });
  assert.equal(live.resultsBox.querySelectorAll(".search-hit").length, 3);
  live.input.value = "cards draft";
  live.input.dispatchEvent(new FakeEvent("input", { bubbles: true }));
  live.input.dispatchEvent(new FakeEvent("keydown", { key: "s", bubbles: true }));
  await settle();
  assert.equal(requests.length, 0, "typing alone asks nothing");
  marker = stops;
  kindChip("Tools").click();
  await settle();
  assert.equal(requests.length, 2, "one request per online backend, without a press on Search");
  for (const request of requests) {
    assert.equal(request.params.get("q"), "dashboard", "the results' own query, not the draft");
    assert.equal(request.params.get("kinds"), kindsExcept("tool"));
    assert.equal(request.params.get("per"), String(SEARCH_PER_SESSION), "a fan-out query, like Search");
  }
  assert.equal(live.input.value, "cards draft", "the draft is not submitted");
  assert.equal(live.goButton.textContent, "Cancel");
  assert.equal(stops, marker + 1, "a filter search is a destination of its own");
  assert.equal(JSON.stringify(live.navigationQuery), JSON.stringify({ query: "dashboard",
    kinds: kindsExcept("tool").split(","), time: "any", order: "relevance", excluded: [], picked: [] }));
  await answer();
  assert.equal(live.resultsBox.querySelectorAll(".search-hit").length, 1, "the results are replaced");
  assert.equal(live.lastCore.kinds, kindsExcept("tool"), "pages take the new filters");
  assert.equal(live.goButton.textContent, "Search");

  /* The last kind cannot go, so nothing is asked. */
  live.kinds = new Set(["info"]);
  live.renderKindChips();
  kindChip("System").click();
  await settle();
  assert.equal(requests.length, 0, "a kind that must stay asks nothing");
  assert.equal(JSON.stringify([...live.kinds]), '["info"]');
  live.kinds = new Set(kindsExcept("tool").split(","));
  live.renderKindChips();

  /* A search in flight is replaced, not joined: the time window asks
     again, the sort cancels that and asks once more, and the choice
     already made is not a change. */
  seg(live.timeBox, "7 days").click();
  await settle();
  const windowed = requests.splice(0);
  assert.equal(windowed.length, 2);
  assert.ok(windowed.every(request => Number(request.params.get("after")) > 0), "the window rides the query");
  seg(live.orderBox, "Newest").click();
  await settle();
  assert.ok(windowed.every(request => request.options.signal.aborted), "the next change cancels the last's requests");
  const sorted = requests.splice(0);
  assert.equal(sorted.length, 2);
  assert.ok(sorted.every(request => request.params.get("order") === "recent" &&
    Number(request.params.get("after")) > 0));
  marker = stops;
  seg(live.orderBox, "Newest").click();
  seg(live.timeBox, "7 days").click();
  await settle();
  assert.equal(requests.length, 0, "the choice already made asks nothing");
  assert.equal(stops, marker);
  assert.ok(sorted.every(request => !request.options.signal.aborted), "and cancels nothing");
  assert.deepEqual(toasts, [], "a replaced search is not a failure");
  for (const request of sorted) request.resolve({ total: 0, session_total: 0, sessions: [] });
  await settle();
  assert.match(live.resultsBox.textContent, /No matches for "dashboard"/);

  /* A backend that could not search says why, and only one that did may say
     there is nothing to find. */
  const refused = new Error("the search took longer than 8 seconds and was stopped · use more distinctive words");
  for (const [answered, says] of [[true, true], [false, false]]) {
    seg(live.timeBox, live.timeKey === "day" ? "7 days" : "24 h").click();
    await settle();
    for (const request of requests.splice(0)) {
      if (request.bid || !answered) request.reject(refused);
      else request.resolve({ total: 0, session_total: 0, sessions: [] });
    }
    await settle();
    assert.equal(/No matches for/.test(live.resultsBox.textContent), says, live.resultsBox.textContent);
    assert.match(live.statusBox.textContent, /Peer: the search took longer than 8 seconds and was stopped · use more distinctive words/);
    assert.equal(/Studio: the search took/.test(live.statusBox.textContent), !answered);
    assert.equal(live.goButton.textContent, "Search");
  }
  assert.deepEqual(toasts, [], "a refusal stands beside the results, never as a notice too");
  seg(live.timeBox, "7 days").click();
  await settle();
  for (const request of requests.splice(0)) request.resolve({ total: 0, session_total: 0, sessions: [] });
  await settle();

  /* Nothing found is still an answer: widening the window asks again. */
  seg(live.timeBox, "Any time").click();
  await settle();
  assert.equal(requests.length, 2);
  assert.ok(requests.every(request => !request.params.has("after")));
  await answer();
  assert.equal(live.resultsBox.querySelectorAll(".search-hit").length, 1);

  /* Backends: leaving the peer out asks this console alone; a repaint for
     reachability asks nothing; nothing selected shows nothing, because
     the earlier results do not stand for backends no longer searched. */
  nodeChip("Peer").click();
  await settle();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].bid, 0);
  await answer({ total: 2, session_total: 1, sessions: [group(1, 2)] });
  assert.equal(rows(live.resultsBox.querySelector(".search-hit")).length, 2);
  state.remoteOk[8] = true;
  live.syncRemoteState();
  assert.equal(nodeChip("Asleep").disabled, false, "the repaint took the change");
  state.remoteOk[8] = false;
  live.syncRemoteState();
  assert.equal(nodeChip("Asleep").disabled, true);
  await settle();
  assert.equal(requests.length, 0, "a reachability repaint asks nothing");
  const shown = live.resultsBox.querySelector(".search-hit");
  nodeChip("Studio").click();
  await settle();
  assert.equal(requests.length, 0, "nothing selected asks nothing");
  assert.match(live.statusBox.textContent, /No online backends are selected to search/);
  assert.equal(live.resultsBox.children.length, 0, "and shows nothing");
  assert.equal(shown.isConnected, false);
  assert.equal(live.goButton.textContent, "Search");
  nodeChip("Studio").click();
  await settle();
  assert.equal(requests.length, 1, "selecting one again asks it");
  assert.equal(requests[0].params.get("q"), "dashboard");
  await answer();

  /* A cancelled search keeps its filters live: leaving out the backend
     that was slow is the very thing to do, and it runs again without it. */
  nodeChip("Peer").click();
  await settle();
  assert.equal(requests.length, 2);
  live.cancelSearch();
  assert.ok(requests.every(request => request.options.signal.aborted));
  requests.splice(0);
  assert.match(live.statusBox.textContent, /Search cancelled/);
  nodeChip("Peer").click();
  await settle();
  assert.equal(requests.length, 1, "a filter after a cancel searches again");
  assert.equal(requests[0].bid, 0);
  await answer();
  assert.equal(live.resultsBox.querySelectorAll(".search-hit").length, 1);

  /* Back to the tab before its first search: the filters are settings
     again until Enter or Search runs one. */
  live.cancelSearch(); live.lastCore = null;   // what navigationApply does for that entry
  live.resultsBox.replaceChildren(); live.statusBox.replaceChildren();
  marker = stops;
  kindChip("Tools").click();
  seg(live.orderBox, "Relevance").click();
  await settle();
  assert.equal(requests.length, 0, "no search to run again");
  assert.equal(stops, marker);
  live.input.value = "dashboard";
  live.input.dispatchEvent(new FakeEvent("keydown", { key: "Enter", bubbles: true }));
  await settle();
  assert.equal(requests.length, 1, "Enter runs the box");
  assert.equal(requests[0].params.get("q"), "dashboard");
  assert.equal(requests[0].params.has("kinds"), false, "every kind again");
  await answer();
  live.destroy();
  assert.deepEqual(toasts, []);

  /* ---- chosen sessions ---- */
  state.sessions = [
    { id: 1, name: "Console polish", color: "#111111", updated_at: 100, order_at: 50, cwd: "/p/console" },
    { id: 2, name: "Backup scheduler", color: "#222222", updated_at: 90, order_at: 40, cwd: "/p/backups" },
    { id: 3, name: "Old notes", color: "#333333", updated_at: 10, order_at: 60, archived: true, cwd: "/p/notes" },
    { id: 4, name: "Console polish task", task: { parent: 1 }, cwd: "/tmp/copy" },
    { id: 9, name: "Pinned plan", color: "#999999", updated_at: 5, pinned: true, cwd: "/p/plan" },
  ];
  state.remoteSessions = {
    7: [{ id: 5, name: "Garden sensors", color: "#444444", updated_at: 95, order_at: 45, cwd: "/srv/garden" }],
    8: [{ id: 6, name: "Trail map", color: "#555555", updated_at: 80, order_at: 30, cwd: "/c/trail" }],
  };
  state.backends[0].capabilities = ["session-search", "session-search-sessions"];
  const scoped = new SearchView({ id: "search", type: "search" });
  document.body.appendChild(scoped.root);
  const pickChips = () => scoped.sessionsBox.querySelectorAll(".search-pick");
  const pickNames = () => pickChips().map(chip => chip.querySelector(".search-pick-label").textContent);
  const menuPanel = () => document.querySelector(".search-pick-menu");
  const pickRow = name => menuPanel().querySelectorAll(".search-pick-row").find(row =>
    row.querySelector(".choice-option-label").textContent === name);
  const groupNames = () => menuPanel().querySelectorAll(".search-pick-group").map(head =>
    head.querySelector(".search-pick-node").textContent);
  const scopedNode = name => [...scoped.nodesBox.children].find(chip =>
    chip.querySelector(".search-chip-label").textContent === name);
  const key = (name, init = {}) => new FakeEvent("keydown", { key: name, bubbles: true, ...init });

  /* Nothing chosen: every session, said by the box and the row's chip. */
  assert.equal(scoped.sessionsBox.children[0], scoped.allChip);
  assert.equal(scoped.sessionsBox.children[1], scoped.addChip);
  assert.ok(scoped.allChip.classList.contains("on"));
  assert.equal(scoped.allChip.getAttribute("aria-pressed"), "true");
  assert.equal(scoped.input.placeholder, "Search all session history");
  assert.equal(scoped.input.getAttribute("aria-label"), "Search all session history");

  /* The list: every backend's sessions in the sidebar's order (pins first,
     archived last), tasks and nothing of their own, a stamp per row, an
     offline backend's rows greyed. */
  scoped.addChip.click();
  assert.ok(menuPanel(), "the chip opens the pick list");
  assert.equal(scoped.addChip.getAttribute("aria-expanded"), "true");
  assert.equal(document.activeElement, scoped.pickMenu.filter, "the filter takes the keys");
  assert.deepEqual(groupNames(), ["Studio", "Peer", "Asleep"]);
  const studioRows = () => menuPanel().querySelectorAll(".search-pick-row")
    .filter(row => row._key.startsWith("0:")).map(row => row.querySelector(".choice-option-label").textContent);
  assert.deepEqual(studioRows(), ["Pinned plan", "Console polish", "Backup scheduler", "Old notes"],
    "pins first, then recency, archived last, and no task");
  assert.ok(pickRow("Old notes").querySelector(".pill"), "an archived session says so");
  assert.equal(pickRow("Console polish").querySelector(".search-pick-when").textContent, "t100");
  const asleepHead = menuPanel().querySelectorAll(".search-pick-group")[2];
  assert.equal(asleepHead.querySelector(".search-pick-note").textContent, "offline");
  assert.equal(pickRow("Trail map").disabled, true, "an offline backend's sessions cannot be chosen");
  assert.equal(pickRow("Garden sensors").disabled, false);

  /* A tick keeps the list open, marks its row and puts a chip in the row;
     before any search it asks nothing. */
  pickRow("Console polish").click();
  assert.deepEqual([...scoped.picked], ["0:1"]);
  assert.ok(menuPanel(), "a tick keeps the list open for the next");
  assert.equal(pickRow("Console polish").getAttribute("aria-selected"), "true");
  assert.ok(pickRow("Console polish").querySelector(".choice-check"), "the chosen row carries its tick");
  assert.deepEqual(pickNames(), ["Console polish"]);
  assert.equal(pickChips()[0].querySelector(".sess-dot").style.color, "#111111");
  assert.equal(scoped.allChip.classList.contains("on"), false);
  assert.equal(scoped.input.placeholder, "Search Console polish");
  assert.equal(scoped.input.getAttribute("aria-label"), "Search Console polish");
  assert.equal(requests.length, 0, "a pick before the first search asks nothing");

  /* The filter narrows by name or folder; Enter ticks the lit row;
     Escape clears the filter, then closes the list. */
  const filter = scoped.pickMenu.filter;
  filter.value = "garden";
  filter.dispatchEvent(new FakeEvent("input", { bubbles: true }));
  assert.deepEqual(groupNames(), ["Peer"]);
  filter.dispatchEvent(key("Enter"));
  assert.deepEqual([...scoped.picked], ["0:1", "7:5"]);
  assert.equal(scoped.input.placeholder, "Search 2 chosen sessions");
  filter.value = "/p/back";
  filter.dispatchEvent(new FakeEvent("input", { bubbles: true }));
  assert.deepEqual(studioRows(), ["Backup scheduler"], "a folder finds its session");
  filter.value = "nothing like it";
  filter.dispatchEvent(new FakeEvent("input", { bubbles: true }));
  assert.equal(menuPanel().querySelector(".choice-empty").textContent, "No session matches");
  filter.dispatchEvent(key("Escape"));
  assert.equal(filter.value, "", "Escape clears the filter first");
  assert.ok(menuPanel());
  /* the keys walk the rows that can be chosen, skipping the greyed ones */
  filter.dispatchEvent(key("ArrowDown"));
  assert.equal(scoped.pickMenu.active, "0:1");
  for (let i = 0; i < 6; i++) filter.dispatchEvent(key("ArrowDown"));
  assert.equal(scoped.pickMenu.active, "7:5", "the last row that can be chosen");
  filter.dispatchEvent(key("Escape"));
  assert.equal(menuPanel(), null, "a second Escape closes the list");
  assert.equal(scoped.addChip.getAttribute("aria-expanded"), "false");
  assert.equal(document.activeElement, scoped.addChip, "focus goes back to the chip");

  /* The chip toggles its list, and a list the shared floats took away is
     known to be gone. */
  scoped.addChip.click();
  assert.ok(menuPanel());
  scoped.addChip.click();
  assert.equal(menuPanel(), null, "a press on the open list's chip closes it");
  scoped.addChip.click();
  context.closeAllMenus(null);
  assert.equal(scoped.livePickMenu(), null);
  assert.equal(scoped.addChip.getAttribute("aria-expanded"), "false");

  /* With sessions chosen the backends follow them and cannot be pressed. */
  assert.ok(scopedNode("Studio").classList.contains("following"));
  assert.ok(scopedNode("Studio").classList.contains("on"));
  assert.ok(scopedNode("Peer").classList.contains("on"));
  assert.equal(scopedNode("Studio").getAttribute("aria-disabled"), "true");
  assert.equal(scopedNode("Studio").title, "Follows the chosen sessions");
  assert.equal(scopedNode("Asleep").disabled, true);
  scopedNode("Studio").click();
  assert.deepEqual([...scoped.excludedNodes], [], "a following chip changes nothing");

  /* A search asks only the backends holding a chosen session, each for its
     own of them, a Main's tasks with it. */
  scoped.input.value = "retention";
  let scopedSearch = scoped.runSearch();
  await settle();
  let asked = requests.splice(0);
  assert.deepEqual(asked.map(request => request.bid).sort(), [0, 7]);
  assert.equal(asked.find(request => request.bid === 0).params.get("sids"), "1,4");
  assert.equal(asked.find(request => request.bid === 7).params.get("sids"), "5");
  for (const request of asked) {
    assert.equal(request.params.has("sid"), false, "the grouped answer, not one session's page");
    assert.equal(request.params.get("per"), String(SEARCH_PER_SESSION));
  }
  for (const request of asked) request.resolve(request.bid ?
    { total: 2, session_total: 1, sessions: [group(5, 2)] } :
    { total: 3, session_total: 1, sessions: [group(1, 3)] });
  await scopedSearch;
  assert.match(scoped.statusBox.textContent, /5 matches in 2 sessions · searched 2 backends/);
  assert.equal(scoped.lastCore.sids, undefined, "a page asks by its own session, whatever was chosen");
  assert.deepEqual([...scoped.navigationQuery.picked], ["0:1", "7:5"], "the picks belong to the destination");

  /* A chip's cross takes its session out and searches again at once. */
  marker = stops;
  pickChips()[0].querySelector(".search-pick-x").click();
  await settle();
  assert.deepEqual([...scoped.picked], ["7:5"]);
  assert.deepEqual(pickNames(), ["Garden sensors"]);
  assert.equal(scoped.input.placeholder, "Search Garden sensors");
  asked = requests.splice(0);
  assert.deepEqual(asked.map(request => [request.bid, request.params.get("sids")]), [[7, "5"]]);
  assert.equal(stops, marker + 1);
  for (const request of asked) request.resolve(empty);
  await settle();

  /* A renamed session renames its chip; one its backend no longer lists
     keeps the name it had. */
  state.remoteSessions[7][0].name = "Garden probes";
  scoped.syncSessions();
  assert.deepEqual(pickNames(), ["Garden probes"]);
  state.remoteSessions[7] = [];
  scoped.syncSessions();
  assert.deepEqual(pickNames(), ["Garden probes"]);
  state.remoteSessions[7] = [{ id: 5, name: "Garden sensors", color: "#444444", updated_at: 95, order_at: 45, cwd: "/srv/garden" }];
  scoped.syncSessions();

  /* A backend that cannot hold a search to its sessions offers them greyed,
     a chosen one still able to come out, and is not searched. */
  state.backends[0].capabilities = ["session-search"];
  scoped.picked = ["0:2", "7:5"];
  scoped.renderSessionChips(); scoped.renderNodeChips();
  scoped.addChip.click();
  const peerHead = menuPanel().querySelectorAll(".search-pick-group")[1];
  assert.equal(peerHead.querySelector(".search-pick-note").textContent, "needs a Puppy upgrade");
  assert.equal(pickRow("Garden sensors").disabled, false, "a chosen row can still be taken out");
  context.closeAllMenus(null);
  assert.equal(scopedNode("Peer").disabled, true);
  scopedSearch = scoped.runSearch();
  await settle();
  asked = requests.splice(0);
  assert.deepEqual(asked.map(request => [request.bid, request.params.get("sids")]), [[0, "2"]]);
  for (const request of asked) request.resolve(empty);
  await scopedSearch;
  assert.match(scoped.statusBox.textContent, /1 backend skipped \(needs a Puppy upgrade\)/);
  scoped.picked = ["7:5"];
  scoped.renderSessionChips(); scoped.renderNodeChips();
  await scoped.runSearch();
  assert.equal(requests.length, 0);
  assert.equal(scoped.statusBox.textContent, "None of the chosen sessions can be searched now");
  state.backends[0].capabilities = ["session-search", "session-search-sessions"];

  /* All sessions clears the picks and searches everywhere again; the
     backend choices made before come back. */
  scoped.picked = ["0:1"];
  scoped.excludedNodes = new Set([7]);
  scoped.renderSessionChips(); scoped.renderNodeChips();
  assert.equal(scopedNode("Peer").classList.contains("following"), true);
  scoped.allChip.click();
  await settle();
  assert.deepEqual([...scoped.picked], []);
  asked = requests.splice(0);
  assert.deepEqual(asked.map(request => request.bid), [0], "Peer stays left out as it was");
  assert.equal(asked[0].params.has("sids"), false);
  assert.equal(scoped.input.placeholder, "Search session history on Studio");
  for (const request of asked) request.resolve(empty);
  await settle();
  assert.equal(scopedNode("Peer").classList.contains("following"), false);
  scopedNode("Peer").click();
  await settle();
  for (const request of requests.splice(0)) request.resolve(empty);
  await settle();
  assert.equal(scoped.input.placeholder, "Search all session history");
  scopedNode("Studio").click();
  scopedNode("Peer").click();
  await settle();
  for (const request of requests.splice(0)) request.resolve(empty);
  await settle();
  assert.equal(scoped.input.placeholder, "Search session history", "nothing to search says no place");
  scopedNode("Studio").click();
  await settle();
  for (const request of requests.splice(0)) request.resolve(empty);
  await settle();
  scoped.addChip.click();
  scoped.destroy();
  assert.equal(menuPanel(), null, "a closed tab takes its list with it");
  assert.deepEqual(toasts, []);

  console.log("PASS: search results, drawn as the backends answer in one order whoever is first, a slow one not waited for, what is read, pointed at or expanded kept in place, the Show all button, its pages and continuations, a failed page's notice and label, pages cancelled by a new search or a closed tab but not by Back, the filters that search again once results are up - never the draft in the box - and the chosen sessions: chips, the pick list, following backends, each backend held to its own sessions and their tasks, and a query box that says what it searches");
}

main().catch(error => { console.error(error); process.exit(1); });
