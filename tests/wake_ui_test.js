/* A page that stayed open while its device slept: whether its connections still
   lead anywhere is asked, and what is dead is replaced at once. Runs the
   console's own functions on an invented clock and invented sockets; the same
   thing in a real browser is the console suite's --reentry-only. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const cut = (from, to) => {
  const at = source.indexOf(from), end = source.indexOf(to, at);
  assert(at >= 0 && end > at, `${from} … ${to}`);
  return source.slice(at, end);
};
const body = cut("const WAKE_ANSWER_MS", "\nfunction renderHostCpu(") +
  cut("function wakeSessionConnections() {", "\nwindow.addEventListener(\"online\"") +
  cut("let clockTickedAt", "\nsetInterval(");

function world() {
  let now = 1000000, timers = [], ids = 0;
  const sockets = [], log = [];
  class Socket {
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; this.closed = 0; sockets.push(this); }
    open() { this.readyState = 1; if (this.onopen) this.onopen(); return this; }
    say(message) { this.onmessage({ data: JSON.stringify(message) }); }
    end() { this.readyState = 3; if (this.onclose) this.onclose(); }
    send(text) { this.sent.push(JSON.parse(text)); }
    close() { this.closed++; if (this.readyState < 2) this.readyState = 2; }
  }
  Socket.CONNECTING = 0; Socket.OPEN = 1;
  const context = {
    WebSocket: Socket, console, Set, Map, JSON, Math: Object.assign(Object.create(Math), { random: () => .5, round: Math.round, min: Math.min }),
    Date: { now: () => now },
    setTimeout: (run, ms) => { timers.push({ id: ++ids, at: now + ms, run }); return ids; },
    clearTimeout: id => { timers = timers.filter(timer => timer.id !== id); },
    document: { visibilityState: "visible" },
    state: { authed: true, stateStreamReady: { 0: true } },
    views: [], remoteUpdateConnections: new Map(),
    wsUrl: (bid, at) => `${bid}:${at}`,
    setLocalConnection: on => log.push(on ? "up" : "down"),
    flushNotices() {}, nodeStateStreamActive: () => true, refreshAfterUpdatesReconnect() {},
    startRemotePolling() {}, wakeRemoteUpdateConnections() { log.push("remote"); },
    pollRemotes: () => { log.push("poll"); return Promise.resolve(); },
    handleUpdatesMessage: message => log.push(message.type),
  };
  context.liveViews = () => context.views;
  const api = vm.runInNewContext(`let updatesWs = null, updatesRetry = 800, updatesReconnectTimer = null,
    updatesConnectionSequence = 0, updatesHasOpened = false, updatesReconnectRefreshTimer = null,
    localStateStreamTopics = new Set();\n${body}\n({
      connectUpdates, wakeConnections, noticeSleep, reconnectWait, WAKE_ANSWER_MS, WAKE_SPAN_MS, WAKE_PAUSE_MS,
      get updates() { return updatesWs; }, get checking() { return !!wakeCheck; }, get retry() { return updatesRetry; } })`, context);
  /* A view as the console's own are: it lets go of a connection in its close
     handler, and takes a new one when it is told that the node answers. */
  const view = name => {
    const made = { name, ws: null, replaced: 0,
      take() { const ws = this.ws = new Socket(name); ws.onclose = () => { if (this.ws !== ws) return; this.ws = null; this.replaced++; }; return ws.open(); },
      resumeConnection() { if (!this.ws) this.take(); } };
    made.take();
    context.views.push(made);
    return made;
  };
  const pass = ms => {
    const until = now + ms;
    for (;;) {
      const next = timers.filter(timer => timer.at <= until).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!next) break;
      now = Math.max(now, next.at);
      timers = timers.filter(timer => timer !== next);
      next.run();
    }
    now = until;
  };
  api.connectUpdates();
  api.updates.open();
  return { api, context, sockets, log, view, pass, sleep: ms => { now += ms; }, get timers() { return timers.length; },
    updates: () => sockets.filter(socket => socket.url === "0:ws/updates") };
}

{ /* Still connected: one question, one answer, nothing replaced. */
  const w = world(), chat = w.view("chat"), first = w.api.updates;
  w.api.wakeConnections("resume");
  w.api.wakeConnections("online");
  assert.deepEqual(first.sent, [{ type: "ping" }], "two signs of one wake ask once");
  w.pass(400);
  first.say({ type: "pong" });
  assert.equal(w.api.checking, false);
  assert.equal(w.timers, 0);
  w.pass(60000);
  assert.equal(w.api.updates, first);
  assert.equal(chat.replaced, 0);
  assert.deepEqual(w.log, ["up", "remote", "poll", "remote", "poll", "pong"]);
}

{ /* Silence: every connection from before is replaced, without a wait. */
  const w = world(), chat = w.view("chat"), shell = w.view("shell"), first = w.api.updates;
  const remote = { ws: null }; remote.ws = { onclose() { remote.ws = null; }, close() { remote.closed = true; } };
  w.context.remoteUpdateConnections.set(3, remote);
  w.sleep(3600000);
  w.api.wakeConnections("resume");
  w.pass(w.api.WAKE_ANSWER_MS - 1);
  assert.equal(w.api.updates, first);
  assert.equal(chat.replaced, 0);
  w.pass(1);
  assert.equal(first.closed, 1);
  assert.equal(w.updates().length, 2, "the next one is on its way already");
  assert.notEqual(w.api.updates, first);
  assert.deepEqual([chat.replaced, shell.replaced], [1, 1]);
  assert(chat.ws && shell.ws && remote.closed);
  w.api.updates.open();
  first.end();   // its real close arrives much later and changes nothing
  first.onmessage({ data: '{"type":"pong"}' });
  w.pass(60000);
  assert.equal(w.updates().length, 2);
  assert.deepEqual([chat.replaced, shell.replaced], [1, 1]);
  assert.equal(w.log.filter(entry => entry === "down").length, 1);
}

{ /* The network answers for a node that forgot the connection: no waiting at all. */
  const w = world(), chat = w.view("chat"), first = w.api.updates;
  w.api.wakeConnections("resume");
  w.pass(20);
  first.end();
  assert.equal(w.api.checking, false);
  assert.equal(chat.replaced, 1);
  w.pass(0);
  assert.equal(w.updates().length, 2);
}

{ /* It was found closed before the page heard that it woke. */
  const w = world(), chat = w.view("chat"), fresh = w.view("fresh"), first = w.api.updates;
  first.end();
  fresh.ws.onclose(); fresh.take(); fresh.replaced = 0;   // connected since: it leads somewhere
  assert.equal(chat.replaced, 0, "losing one connection by itself says nothing about the others");
  w.api.wakeConnections("resume");
  assert.equal(chat.replaced, 1);
  assert.equal(fresh.replaced, 0);
  assert.equal(w.updates().length, 2, "connected at once, not when the retry was due");
  assert.equal(w.timers, 0);
}

{ /* Closed, and its event still to come: it is not taken for a connection. */
  const w = world(), chat = w.view("chat"), first = w.api.updates;
  first.readyState = 2;
  w.api.wakeConnections("resume");
  assert.deepEqual(first.sent, []);
  assert.equal(w.updates().length, 2);
  w.api.updates.open();
  first.end();
  assert.equal(w.updates().length, 2);
  assert(chat.ws);
}

{ /* What was still waiting to be read is no answer, but it does buy time. */
  const w = world(), first = w.api.updates;
  w.api.wakeConnections("resume");
  w.pass(2000);
  first.say({ type: "host_metrics" });
  w.pass(2000);
  assert.equal(w.api.updates, first);
  assert.equal(w.api.checking, true);
  w.pass(500);
  assert.notEqual(w.api.updates, first);
}

{ /* No network yet: one try at once, then the usual growing delays. */
  const w = world();
  w.api.updates.end();
  w.pass(799);
  assert.equal(w.updates().length, 1, "a connection lost while awake waits as before");
  w.sleep(60000);
  w.api.wakeConnections("resume");
  assert.equal(w.updates().length, 2);
  const tries = [];
  for (let i = 0; i < 4; i++) {
    const count = w.updates().length;
    w.api.updates.end();
    let waited = 0;
    while (w.updates().length === count) { w.pass(10); waited += 10; }
    tries.push(waited);
  }
  assert.deepEqual(tries, [10, 1280, 2050, 3280]);
}

{ /* A node that takes the connection and drops it is not called in a loop. */
  const w = world(), view = {}, other = {};
  w.api.wakeConnections("resume");
  assert.equal(w.api.reconnectWait(view, 800), 0);
  assert.equal(w.api.reconnectWait(view, 800), 800);
  assert.equal(w.api.reconnectWait(other, 5000), 0);
  w.sleep(w.api.WAKE_SPAN_MS);
  assert.equal(w.api.reconnectWait({}, 1360), 1360, "long after waking a retry waits its turn");
}

{ /* Sleep shows as a gap in the page's clock, and only once. */
  const w = world(), asked = () => w.log.filter(entry => entry === "poll").length;
  for (let i = 0; i < 30; i++) { w.sleep(1000); w.api.noticeSleep(); }
  w.sleep(w.api.WAKE_PAUSE_MS); w.api.noticeSleep();
  assert.equal(asked(), 0, "a busy page is not a sleeping one");
  w.sleep(600000); w.api.noticeSleep();
  assert.equal(asked(), 1);
  w.sleep(1000); w.api.noticeSleep();
  assert.equal(asked(), 1);
  w.sleep(600000); w.api.wakeConnections("resume"); w.api.noticeSleep();
  assert.equal(asked(), 2, "the page was told already");
  w.context.document.visibilityState = "hidden";
  w.sleep(600000); w.api.noticeSleep();
  assert.equal(asked(), 2, "out of sight the browser slows the clock itself");
}

{ /* Signed out, a wake does nothing. */
  const w = world();
  w.context.state.authed = false;
  w.api.wakeConnections("resume");
  assert.deepEqual(w.api.updates.sent, []);
  assert.deepEqual(w.log, ["up"]);
}

/* A shell comes back by itself only when it is still running on its node. */
{
  const method = vm.runInNewContext(`({ ${cut("  resumeConnection() {\n    const dead", "\n\n  showDead(")} })`,
    { backendConnectionAllowed: bid => bid !== 9 }).resumeConnection;
  const back = changes => {
    const tab = { terminalId: "AB12", bid: 0, ...changes.tab };
    const view = { closed: false, ws: null, term: {}, nodeEnded: false, dead: {}, ...changes, tab, calls: 0,
      root: { querySelector() { return view.dead; } }, reattach(dead) { assert.equal(dead, view.dead); this.calls++; } };
    method.call(view);
    return view.calls;
  };
  assert.equal(back({}), 1);
  assert.equal(back({ tab: { bid: 4 } }), 1);
  for (const reason of [{ closed: true }, { ws: {} }, { term: null }, { dead: null }, { nodeEnded: true },
    { tab: { ended: true } }, { tab: { terminalId: "" } }, { tab: { bid: 9 } }])
    assert.equal(back(reason), 0, JSON.stringify(reason));
}
console.log("PASS: a wake asks once, keeps what answers, replaces what is dead at once and never calls in a loop");
