/* Sign-in and setup flows against the actual public script, without an engine. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { FakeDocument, fire } = require("./fake_dom.js");
const html = fs.readFileSync(path.join(__dirname, "../puppy/static/auth.html"), "utf8");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/auth.js"), "utf8");
const appSource = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));
const reply = (data, ok = true) => ({ ok, json: async () => data });

function startConsole(respond, { popout = null, hash = {}, asTab = false, opening, saved = null } = {}) {
  const document = new FakeDocument();
  document.body.innerHTML = '<div id="app" class="hidden"></div>';
  const calls = [], steps = [], notices = [], started = [], replaced = [], sockets = [];
  const window = { puppyOpeningState: opening };
  const state = { authed: false, tabs: [], sessions: [] };
  let reloads = 0;
  const context = { document, window, state, AbortController, clearTimeout,
    setTimeout: (fn, ms) => { const timer = setTimeout(fn, ms); timer.unref(); return timer; },
    lsGet: key => key === "puppy.tabs" && saved ? JSON.stringify(saved) : null,
    loadMarkdownLibraries: async () => { steps.push("formatting"); },
    WebSocket: class {
      static get OPEN() { return 1; }
      constructor(url) { this.url = url; this.readyState = 0; sockets.push(this); steps.push("socket"); }
    },
    $: id => document.getElementById(id), TOAST_LONG: 10000, POPOUT: popout,
    location: { reload: () => { reloads++; }, replace: url => replaced.push(url), pathname: "/" },
    popoutUrl: id => "/?popout=" + id, popoutOpenedAsTab: () => asTab,
    findSessionMeta: (bid, sid) => bid ? null : state.sessions.find(s => s.id === sid) || null,
    fetch: async (url, options) => { calls.push({ url, options }); return respond(url); },
    toast: (...args) => notices.push(args),
    browserInstancesFor: () => false, agentNotesLimitFrom: () => 0,
    openSessionHash: async () => steps.push("hash"),
    navigation: { start: route => { steps.push("history"); started.push(route); } },
    navigationHash: () => hash,
    loadTabs: () => {
      assert.equal(state.instance, "Demo", "state is installed before restoring tabs");
      state.tabs = [{id:"s:0:7", type:"session", bid:0, sid:7},
        {id:"s:0:99", type:"session", bid:0, sid:99}];
      state.active = "s:0:7"; steps.push("tabs");
    },
  };
  for (const name of ["syncSideMinimum", "syncBell", "rememberEnginePayload", "rememberUploadSettings",
      "hydrateBackendLastKnown", "ingestSessionActivity", "reconcileRemoteState", "queueSidebar", "renderSidebar",
      "normalizeWorkspace", "renderTabs", "sessionGitFocused", "connectUpdates", "startRemotePolling"])
    context[name] = () => steps.push(name);
  const between = (start, end) => appSource.slice(appSource.indexOf(start),
    appSource.indexOf(end, appSource.indexOf(start)));
  context.location.protocol = "https:";
  context.location.host = "example.test";
  vm.runInNewContext(between("function apiPath(", "/* Nothing a progress dialog") +
    between("function wsUrl(", "/* DOMPurify's own allowed-URI") +
    between("function storedTabs(", "function loadTabs(") +
    between("/* The conversation this page is about to put back", "function clearNodeStateRevisions(") +
    between("/* ================= go ================= */", "async function openSessionReference("), context);
  return { document, state, calls, steps, notices, started, replaced, sockets, window, context, reloads: () => reloads };
}

async function start(status) {
  const document = new FakeDocument();
  document.body.innerHTML = html.slice(html.indexOf("<body>") + 6, html.indexOf("</body>"));
  const calls = [];
  let reloads = 0;
  let respond = async () => reply(status);
  vm.runInNewContext(source, {
    document, AbortController, setTimeout, clearTimeout, location: { reload: () => { reloads++; } },
    fetch: async (url, options) => { calls.push({ url, options }); return respond(); },
  });
  await tick();
  const field = id => document.getElementById("auth-" + id);
  return { document, calls, field, reloads: () => reloads,
    respond: fn => { respond = fn; },
    submit: () => fire(field("form"), "submit"),
  };
}

(async () => {
  const login = await start({ authed: false, setup_required: false });
  assert.equal(login.document.title, "Sign in");
  assert(login.field("pass2-wrap").classList.contains("hidden"));
  assert.equal(login.field("pass").autocomplete, "current-password");
  login.field("user").value = " demo ";
  login.field("pass").value = "secret123";
  let finish;
  login.respond(() => new Promise(resolve => { finish = resolve; }));
  login.submit();
  login.submit();
  assert.equal(login.calls.length, 2, "only one in-flight credential submission");
  assert.equal(login.field("submit").disabled, true);
  assert.equal(login.field("submit").getAttribute("aria-busy"), "true");
  assert.deepEqual(JSON.parse(login.calls[1].options.body), { username: "demo", password: "secret123" });
  finish(reply({ error: "invalid credentials" }, false));
  await tick();
  assert.equal(login.field("err").textContent, "invalid credentials");
  assert.equal(login.field("submit").disabled, false);
  assert.equal(login.reloads(), 0);
  login.respond(async () => reply({ ok: true }));
  login.submit();
  await tick();
  assert.equal(login.reloads(), 1);
  assert.equal(login.field("pass").value, "");

  for (const setup_code_required of [true, false]) {
    const setup = await start({ authed: false, setup_required: true, setup_code_required });
    assert.equal(setup.field("setup-code").required, setup_code_required);
    assert.equal(setup.field("pass2").required, true);
    assert.equal(setup.field("pass").autocomplete, "new-password");
    setup.field("user").value = "demo";
    setup.field("pass").value = "secret123";
    setup.field("pass2").value = "mismatch";
    setup.submit();
    await tick();
    assert.equal(setup.calls.length, 1, "mismatched passwords never sent");
    assert.equal(setup.field("err").textContent, "passwords do not match");
    setup.field("pass2").value = "secret123";
    setup.field("setup-code").value = "bootstrap-code";
    setup.respond(async () => reply({ ok: true }));
    setup.submit();
    await tick();
    assert.equal(setup.calls[1].url, "/api/auth/setup");
    assert.equal(JSON.parse(setup.calls[1].options.body).setup_code, "bootstrap-code");
    assert.equal(setup.reloads(), 1);
    assert.equal(setup.field("setup-code").value, "");
  }
  const cancelled = await start({ authed: false, setup_required: false });
  cancelled.field("user").value = "demo";
  cancelled.field("pass").value = "keep-this-draft";
  let lateReply;
  cancelled.respond(() => new Promise(resolve => { lateReply = resolve; }));
  cancelled.submit();
  assert.equal(cancelled.field("cancel").classList.contains("hidden"), false);
  cancelled.field("cancel").onclick();
  lateReply(reply({ ok: true }));
  await tick();
  assert.equal(cancelled.reloads(), 0, "a late sign-in result cannot override Stop waiting");
  assert.equal(cancelled.field("pass").value, "keep-this-draft");
  assert.equal(cancelled.field("submit").disabled, false);
  assert.equal(cancelled.field("err").classList.contains("hidden"), true);

  const already = await start({ authed: true });
  assert.equal(already.reloads(), 1);

  // An unavailable status endpoint must not silently guess login vs setup.
  const failed = await start(null);
  assert.equal(failed.reloads(), 0);
  failed.respond(async () => reply({ authed: false, setup_required: true }));
  failed.submit();
  await tick();
  assert.equal(failed.calls[1].url, "/api/auth/status");
  assert.equal(failed.document.title, "Create account");
  assert.equal(failed.field("submit").disabled, false);

  let finishState;
  const boot = startConsole(() => new Promise(resolve => { finishState = resolve; }));
  assert.deepEqual(boot.calls.map(call => call.url), ["/api/state"],
    "signed-in startup requests state directly, with no preceding auth/status round trip");
  assert.equal(boot.document.getElementById("app").classList.contains("hidden"), false);
  assert.equal(boot.steps.includes("tabs"), false, "tab restoration waits for authoritative state");
  finishState(reply({instance_name:"Demo", sessions:[{id:7}], engines:[], backends:[]}));
  await tick();
  assert.deepEqual(boot.calls.map(call => call.url), ["/api/state"]);
  assert.equal(boot.state.authed, true);
  assert.equal(boot.state.tabs.length, 1, "missing local sessions are still pruned on startup");
  assert(boot.steps.includes("connectUpdates"));
  assert.deepEqual(boot.steps.slice(-2), ["hash", "history"]);
  assert.equal(boot.reloads(), 0);

  const expired = startConsole(async () => ({...reply({error:"auth required"}, false), status:401}));
  await tick();
  assert.equal(expired.reloads(), 1, "a login revoked since the root request returns to sign-in");
  assert.equal(expired.state.authed, false);
  assert.equal(expired.steps.includes("tabs"), false);
  assert.equal(expired.steps.includes("connectUpdates"), false);
  assert.equal(expired.notices.length, 0, "returning to sign-in is not a backend failure notice");

  const unavailable = startConsole(async () => { throw new Error("offline"); });
  await tick();
  assert.equal(unavailable.reloads(), 0, "a network failure is not an expired login");
  assert.equal(unavailable.steps.includes("connectUpdates"), false);
  assert.equal(unavailable.notices[0][0], "Could not reach the backend · network error");

  // The page asks for the state before the script is there. That answer is the
  // first read's, once; one that never came is asked for again.
  const demo = { instance_name: "Demo", sessions: [{id:7}], engines: [], backends: [] };
  const early = startConsole(async () => reply(demo), { opening: Promise.resolve(reply(demo)) });
  await tick();
  assert.deepEqual(early.calls, [], "the answer already on its way is used, with no second request");
  assert.equal(early.state.instance, "Demo");
  assert(early.steps.includes("connectUpdates"));
  await early.context.refreshState();
  assert.deepEqual(early.calls.map(call => call.url), ["/api/state"], "a later read asks again");
  const lost = startConsole(async () => reply(demo), { opening: Promise.reject(new Error("offline")) });
  await tick();
  assert.deepEqual(lost.calls.map(call => call.url), ["/api/state"]);
  assert(lost.steps.includes("connectUpdates"));
  const signedOut = {...reply({error:"auth required"}, false), status:401};
  const lapsed = startConsole(async () => signedOut, { opening: Promise.resolve(signedOut) });
  await tick();
  assert.equal(lapsed.reloads(), 1, "signed out goes to sign-in like any other visit");
  assert.equal(lapsed.calls.length, 1);
  // a proxy that sends the page's early requests elsewhere costs a request, not the console
  const astray = startConsole(async () => reply(demo),
    { opening: Promise.resolve({...reply({error:"not found"}, false), status:404}) });
  await tick();
  assert.deepEqual(astray.calls.map(call => call.url), ["/api/state"]);
  assert(astray.steps.includes("connectUpdates"));

  // The conversation about to be restored connects and fetches its formatting
  // beside the state. Only one on this node, and only the tab in front.
  const tabs = [{id:"s:0:7", type:"session", bid:0, sid:7}, {id:"s:4:9", type:"session", bid:4, sid:9},
    {id:"settings", type:"settings"}];
  const saving = active => ({ version: 2, tabs, active, layout: {} });
  const waiting = () => new Promise(() => {});
  const restoring = startConsole(waiting, { saved: saving("s:0:7") });
  assert.deepEqual(restoring.sockets.map(ws => ws.url), ["wss://example.test/api/ws/session/7"]);
  assert(restoring.steps.includes("formatting"));
  const [socket] = restoring.sockets;
  socket.onmessage("first"); socket.readyState = 1; socket.onmessage("second");
  assert.equal(restoring.context.takeOpeningSocket(0, 8), null, "it belongs to its own session");
  assert.equal(restoring.context.takeOpeningSocket(4, 7), null, "on its own node");
  assert.deepEqual([...restoring.context.takeOpeningSocket(0, 7).held], ["first", "second"],
    "nothing sent before the view was there is lost");
  assert.equal(restoring.context.takeOpeningSocket(0, 7), null, "one view takes it, once");
  const dropped = startConsole(waiting, { saved: saving("s:0:7") });
  dropped.sockets[0].readyState = 3;
  assert.equal(dropped.context.takeOpeningSocket(0, 7), null, "a connection already lost is made again");
  const elsewhere = startConsole(waiting, { saved: saving("s:4:9") });
  assert.deepEqual(elsewhere.sockets, [], "another node's connection waits for its state");
  assert(elsewhere.steps.includes("formatting"));
  for (const saved of [null, saving("settings"), saving("s:0:99"), { ...saving("s:0:7"), version: 1 }]) {
    const plain = startConsole(waiting, { saved });
    assert.deepEqual([...plain.sockets, ...plain.steps.filter(step => step === "formatting")], []);
  }

  // A session's own window starts on its one tab, never the saved layout, and
  // goes back only to its own session's places.
  const listing = sessions => async () => reply({instance_name:"Demo", sessions, engines:[], backends:[]});
  const route = tab => ({ tab, task: 0, seq: 12, search: 0, settings: [0, 0, 0] });
  const own = { bid: 0, sid: 7, id: "s:0:7" };
  const window_ = startConsole(listing([{id:7, name:"Harbor"}, {id:8}]), { popout: own, hash: route("s:0:8") });
  await tick();
  assert.equal(window_.steps.includes("tabs"), false, "a session's window never restores the saved layout");
  assert.deepEqual(Array.from(window_.state.tabs, t => [t.id, t.title]), [["s:0:7", "Harbor"]]);
  assert.equal(window_.state.active, "s:0:7");
  assert(window_.steps.includes("connectUpdates"), "it is a console of its own, with its own updates");
  assert.deepEqual(window_.started, [null], "another session's place is not one it goes back to");
  assert.equal(window_.notices.length, 0, "a popup has nothing to be told");
  const tabbed = startConsole(listing([{id:7}]), { popout: own, asTab: true });
  await tick();
  assert.deepEqual(Array.from(tabbed.notices, notice => [notice[0], notice[1]]), [[
    "This browser opened the session in a tab · drag the tab out of the tab bar for a window of its own",
    "warn"]], "a browser that made a tab of the popup says so once, with the way to a window");
  const back = startConsole(listing([{id:7}]), { popout: own, hash: route("s:0:7") });
  await tick();
  assert.deepEqual(back.started, [route("s:0:7")], "its own session's place is restored on a reload");
  const gone = startConsole(listing([{id:8}]), { popout: own });
  await tick();
  assert.equal(gone.state.tabs.length, 0, "a deleted session leaves the window empty");
  const task = startConsole(listing([{id:7}, {id:9, task:{parent:7}}]), { popout: { bid: 0, sid: 9, id: "s:0:9" } });
  await tick();
  assert.deepEqual(task.replaced, ["/?popout=s:0:7#view=s%3A0%3A7&task=9&seq=0"],
    "a task's number opens its Main's window on that task");
  assert.equal(task.steps.includes("connectUpdates"), false);
  console.log("Sign-in/setup, errors, submission guard, reload, direct state startup, a session's own window and expired-login recovery passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
