/* Run with node tests/compaction_card_ui_test.js. Every context compaction is
   one card in the stream, shaped like a tool call's - asked for from the Tools
   menu, typed as /compact, or started by the engine itself - and every row
   reporting on it folds into that card: the engine's report, and a Tools
   compaction's error, result, interruption and context reset, by the start
   row they name. Rows written before that pairing existed pair by order, a
   skipped compaction is a card that says why, and paging back reunites a
   card with the start it was missing. No browser, engine or network. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const {FakeDocument, FakeElement} = require("./fake_dom.js");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, from);
  return source.slice(start, end);
};
const document = new FakeDocument();
const icon = () => document.createElement("svg");
const ENGINES = {claude: {label: "Claude Code"}, codex: {label: "Codex"}, opencode: {label: "OpenCode"}};
const context = vm.createContext({
  document, Map, Set, console, choiceSvg: icon, toolIconNode: icon,
  Element: FakeElement, window: {addEventListener() {}}, Date: {now: () => 2000000},
  findSessionMeta: () => null, turnStamp: () => ({text: "12:00", today: true}), fmtTokens: String,
  xIcon: icon, checkIcon: icon, promptSpinnerNode: icon,
  engineInfo: (bid, key) => ENGINES[key] || null,
  linkifyInto: (node, text) => { node.textContent = text; return node; },
  /* the prompt and answer bubbles around a compaction, as plain text */
  promptExcerpt: text => String(text || ""), splitAttachmentMarkers: text => ({text, attachments: []}),
  decorateMentionsInto: (node, text) => node.append(document.createTextNode(text)),
  userMessageReuseButton: () => document.createElement("button"),
  userMessageCopyButton: () => document.createElement("button"),
  md: text => String(text || ""), decorateMarkdownLinks() {}, decorateMarkdownImages() {}, decorateCodeBlocks() {},
});
vm.runInContext([
  between("const el = ", "/* Close buttons"),
  between("const tips =", "/* ================= state ================= */"),
  between("const sessionActivityAnchors =", "function reconcileRemoteState("),
  between("function formatSessionActivity(", "function formatUptime("),
  between("function displayValue(", "function toolIconNode("),
  between("function toolStateInto(", "/* A side question"),
  between("/* Task endings stay visible", "const ATTACHMENT_PREVIEW_TYPES"),
  "class View {",
  between("  findEventNode(seq)", "  /* Dividers mark"),
  between("  buildEventNode(ev)", "  /* live streaming bubble */"),
  "} globalThis.View = View;",
].join("\n"), context);

function view(status = "idle") {
  const v = new context.View();
  v.tab = {bid: 0, sid: 1};
  v.status = status;
  v.toolCards = {};
  v.compactionCards = new Map();
  v.compactionEnds = new Map();
  v.compactionOpen = null;
  v.compactionPrompt = null;
  v.backgroundTaskUpdates = new Map();
  v.waitCards = new Map();
  v.waitEnds = new Map();
  v.orphanResults = new Map();
  v.asideCards = {};
  v.inner = document.createElement("div");
  document.body.appendChild(v.inner);
  return v;
}
/* appended as the live stream and a forward page append */
function render(v, events) {
  for (const ev of events) {
    const node = v.buildEventNode(ev);
    if (node) { node.dataset.seq = String(ev.seq); v.inner.appendChild(node); }
  }
  return v;
}
let seq = 0;
const ev = (kind, data, ts = 1000 + seq) => ({seq: ++seq, kind, ts, data});
const cards = v => v.inner.querySelectorAll(".compaction-card");
const only = v => {
  const found = cards(v);
  assert.equal(found.length, 1, "one card per compaction");
  return found[0];
};
const summary = card => card.querySelector(".t-sum").textContent;
const mark = card => card.querySelector(".t-state");
/* the opened body's facts as {label: value} */
function facts(card) {
  if (!card.classList.contains("open")) card.querySelector(".tool-head").onclick();
  const cells = card.querySelectorAll(".ta-facts span");
  const out = {};
  for (let i = 0; i + 1 < cells.length; i += 2) out[cells[i].textContent] = cells[i + 1].textContent;
  return out;
}
const sections = card => card.querySelectorAll(".tb-label").map(n => n.textContent);
const kinds = v => v.inner.children.map(n => n.className.split(" ")[0]);

/* A Tools compaction: its start row is the card, the engine's report and the
   turn's result fill it, and the result line follows as after any turn. */
{
  const v = view();
  const start = ev("info", {subtype: "tool", tool: "compact", phase: "start", engine: "claude",
    text: "Compacting context"}, 1000);
  render(v, [start,
    ev("info", {subtype: "compact", trigger: "manual", pre_tokens: 184200, engine: "claude",
      compaction_seq: start.seq, text: "Context compacted · 184,200 tokens before"}, 1030),
    ev("result", {ok: true, tool: "compact", compacted: true, duration_ms: 41200,
      compaction_seq: start.seq, usage: {input_tokens: 0, output_tokens: 0}}, 1041)]);
  const card = only(v);
  assert.ok(card.classList.contains("tool-card"), "the stream's tool card shape");
  assert.equal(card.querySelector(".t-name").textContent, "Compact context");
  assert.equal(summary(card), "manual · from 184,200 tokens");
  assert.ok(mark(card).classList.contains("ok"));
  assert.deepEqual(kinds(v), ["tool-card", "result-line"], "the report folds in; the result line stays");
  assert.ok(!v.inner.querySelector(".result-line").textContent.includes("0 in"),
    "a compaction's zero usage is not reported as counted");
  assert.equal(card.dataset.seq, String(start.seq), "the card is its start row");
  assert.deepEqual(facts(card), {Outcome: "Compacted", "Started by": "You, from the Tools menu",
    Engine: "Claude Code", Before: "184,200 tokens", Took: "0:41"});
}

/* Codex measures the context afterwards: the result's size and window. */
{
  const v = view();
  const start = ev("info", {subtype: "tool", tool: "compact", phase: "start", engine: "codex",
    text: "Compacting context"});
  render(v, [start,
    ev("info", {subtype: "compact", trigger: "manual", engine: "codex", compaction_seq: start.seq,
      text: "Context compacted"}),
    ev("result", {ok: true, tool: "compact", context_used: 86953, context_window: 258400,
      compaction_seq: start.seq, usage: {input_tokens: 203568, output_tokens: 2350}})]);
  const card = only(v);
  assert.equal(summary(card), "manual · 86,953 tokens after");
  assert.equal(facts(card).After, "86,953 tokens · 34% of the window");
}

/* The engine compacting on its own inside a prompt's turn: running until its
   report, then done, the turn's own rows around it untouched. */
{
  const v = view("running");
  const start = ev("info", {subtype: "compact_start", trigger: "auto", engine: "codex",
    text: "Compacting context"});
  render(v, [ev("user", {text: "Move the endpoints"}), start]);
  const card = only(v);
  assert.ok(mark(card).classList.contains("busy"), "a running compaction spins like a running call");
  assert.equal(summary(card), "automatic");
  assert.equal(facts(card).Outcome, "Compacting…");
  render(v, [ev("info", {subtype: "compact", trigger: "auto", engine: "codex", compaction_seq: start.seq,
    text: "Context compacted"}), ev("assistant", {text: "Done."}), ev("result", {ok: true, usage: {}})]);
  assert.equal(only(v), card);
  assert.ok(mark(card).classList.contains("ok"));
  assert.equal(facts(card)["Started by"], "Codex, automatically");
  assert.deepEqual(kinds(v), ["msg", "tool-card", "msg", "result-line"]);
}

/* A turn that ends before the engine reports leaves the card ended, as a
   call whose result never came; a report arriving later still lands. */
{
  const v = view("running");
  const start = ev("info", {subtype: "compact_start", trigger: "auto", engine: "claude",
    text: "Compacting context"});
  render(v, [start]);
  const card = only(v);
  v.status = "idle";
  context.refreshToolStates(v);
  assert.equal(mark(card).textContent, "ended");
  assert.equal(facts(card).Outcome, "Unknown");
  render(v, [ev("info", {subtype: "compact", trigger: "auto", pre_tokens: 367551,
    compaction_seq: start.seq, text: "Context compacted · 367,551 tokens before"})]);
  assert.ok(mark(card).classList.contains("ok"));
  assert.equal(summary(card), "automatic · from 367,551 tokens");
}

/* A typed /compact: the prompt stays as sent, the compaction is its card. */
{
  const v = view();
  const start = ev("info", {subtype: "compact_start", trigger: "manual", engine: "claude",
    text: "Compacting context"});
  render(v, [ev("user", {text: "/compact"}), start,
    ev("info", {subtype: "compact", trigger: "manual", pre_tokens: 52000, compaction_seq: start.seq,
      text: "Context compacted · 52,000 tokens before"}),
    ev("result", {ok: true, compacted: true, usage: {input_tokens: 0, output_tokens: 0}})]);
  const card = only(v);
  assert.equal(summary(card), "manual · from 52,000 tokens");
  assert.equal(facts(card)["Started by"], "You, by typing /compact");
  assert.ok(!v.inner.querySelector(".result-line").textContent.includes("0 in"));
}

/* A failed Tools compaction: one card that says why and what comes next,
   opened once, in place of the error and reset rows; the result line stays. */
{
  const v = view();
  const start = ev("info", {subtype: "tool", tool: "compact", phase: "start", engine: "opencode",
    text: "Compacting context"});
  render(v, [start,
    ev("error", {text: "OpenCode produced an empty context summary", compaction_seq: start.seq}),
    ev("result", {ok: false, stop_reason: "error", tool: "compact", compaction_seq: start.seq,
      error: "OpenCode produced an empty context summary", usage: {}}),
    ev("info", {subtype: "context_reset", compaction_seq: start.seq,
      text: "Compaction could not be verified. Queued work is held; the next prompt will start " +
            "fresh engine context from Puppy's transcript."})]);
  const card = only(v);
  assert.deepEqual(kinds(v), ["tool-card", "result-line"]);
  assert.ok(card.classList.contains("err") && card.classList.contains("open"));
  assert.ok(mark(card).classList.contains("bad"));
  assert.equal(summary(card), "manual · OpenCode produced an empty context summary");
  assert.deepEqual(sections(card), ["error", "next"]);
  assert.equal(facts(card).Outcome, "Failed");
  card.querySelector(".tool-head").onclick();
  assert.ok(!card.classList.contains("open"), "the reader can fold it again");
  render(v, [ev("info", {subtype: "engine_info", text: "unrelated"})]);
  assert.ok(!card.classList.contains("open"), "and it stays folded");
}

/* Interrupted: the card says so, and the turn's own ending still shows. */
{
  const v = view("running");
  const start = ev("info", {subtype: "tool", tool: "compact", phase: "start", engine: "claude",
    text: "Compacting context"});
  render(v, [start, ev("info", {subtype: "interrupted", text: "Turn interrupted by user",
    compaction_seq: start.seq})]);
  const card = only(v);
  assert.equal(mark(card).textContent, "interrupted");
  assert.equal(v.inner.children.length, 2);
}

/* Skipped: a queued compaction whose engine is no longer in force, and one
   that came up before the session had a turn to compact. */
{
  const v = view();
  render(v, [ev("info", {subtype: "config_skipped", tool: "compact", engine: "codex",
    session_engine: "claude", text: "Skipped a queued Compact context that belonged to Codex - " +
    "this session is on Claude Code."})]);
  const card = only(v);
  assert.equal(summary(card), "queued for Codex, this session is on Claude Code");
  assert.equal(mark(card).textContent, "skipped");
  assert.equal(facts(card).Outcome, "Skipped");
  const nothing = render(view(), [ev("error", {tool: "compact",
    text: "Nothing to compact yet - this session has not run a turn."})]);
  assert.equal(summary(only(nothing)), "nothing to compact yet");
  assert.equal(nothing.inner.querySelectorAll(".err-card").length, 0);
  /* an undo's own rows are not a compaction's */
  const undo = render(view(), [ev("error", {tool: "undo", text: "Nothing to undo yet - this session has not run a turn."}),
    ev("info", {subtype: "config_skipped", tool: "undo", text: "Skipped a queued Undo last turn"})]);
  assert.equal(cards(undo).length, 0);
}

/* Rows written before compaction_seq: a Tools compaction pairs with the rows
   of its own turn by order; a lone report is a card of its own, its starter
   read from its turn's prompt as the drivers read it now; a reset line
   stays what it was. */
{
  const v = view();
  render(v, [ev("info", {subtype: "tool", tool: "compact", phase: "start", text: "Compacting context"}),
    ev("info", {subtype: "compact", text: "Context compacted · 184,200 tokens before"}),
    ev("result", {ok: true, tool: "compact", compacted: true, usage: {}})]);
  const card = only(v);
  assert.equal(summary(card), "manual · from 184,200 tokens");
  assert.ok(mark(card).classList.contains("ok"));
  assert.equal(facts(card).Engine, undefined, "an engine the row never named is not guessed");
  render(v, [ev("user", {text: "next"}), ev("info", {subtype: "compact", text: "Context compacted"})]);
  assert.equal(cards(v).length, 2, "a later report is not the finished compaction's");
  assert.equal(summary(cards(v)[1]), "automatic", "in a prompt's turn the engine compacted on its own");
  assert.equal(facts(cards(v)[1])["Started by"], "The engine, automatically");
  assert.equal(facts(cards(v)[1]).Before, undefined, "and no size is guessed");
  /* a steer is no prompt of its own; a /compact prompt's report was typed */
  render(v, [ev("user", {text: "/compact", steering: true}), ev("info", {subtype: "compact", text: "Context compacted"}),
    ev("user", {text: " /compact keep the plan"}),
    ev("info", {subtype: "compact", text: "Context compacted · 40,000 tokens before"})]);
  assert.equal(summary(cards(v)[2]), "automatic");
  assert.equal(summary(cards(v)[3]), "manual · from 40,000 tokens");
  assert.equal(facts(cards(v)[3])["Started by"], "You, by typing /compact");
  /* no prompt on the page: a row without trigger names nobody, a manual one only "You" */
  const top = render(view(), [ev("info", {subtype: "compact", text: "Context compacted"}),
    ev("info", {subtype: "compact", trigger: "manual", text: "Context compacted"}),
    ev("info", {subtype: "compact", trigger: "sideways", text: "Context compacted"})]);
  assert.equal(summary(cards(top)[0]), "");
  assert.equal(facts(cards(top)[0])["Started by"], undefined);
  assert.equal(facts(cards(top)[1])["Started by"], "You");
  assert.equal(facts(cards(top)[2])["Started by"], undefined, "an unknown trigger names nobody");
  /* a Tools compaction's turn has no prompt: an older /compact is not its starter */
  const tools = view();
  const toolStart = ev("info", {subtype: "tool", tool: "compact", phase: "start", engine: "claude",
    text: "Compacting context"});
  render(tools, [ev("user", {text: "/compact"}), toolStart,
    ev("info", {subtype: "compact", trigger: "manual", compaction_seq: toolStart.seq, text: "Context compacted"}),
    ev("info", {subtype: "compact", text: "Context compacted"})]);
  assert.equal(facts(cards(tools)[0])["Started by"], "You, from the Tools menu");
  assert.equal(facts(cards(tools)[1])["Started by"], undefined);
  const failed = view();
  render(failed, [ev("info", {subtype: "tool", tool: "compact", phase: "start", text: "Compacting context"}),
    ev("error", {text: "OpenCode produced an empty context summary"}),
    ev("result", {ok: false, tool: "compact", error: "OpenCode produced an empty context summary"}),
    ev("info", {subtype: "context_reset", text: "Compaction could not be verified."})]);
  assert.deepEqual(kinds(failed), ["tool-card", "result-line", "info-line"]);
  assert.ok(mark(only(failed)).classList.contains("bad"));
}

/* Paging back: a page that starts after the start row shows the report as
   a card; the older page's start takes it over, one card in the end. */
{
  const v = view();
  const start = ev("info", {subtype: "tool", tool: "compact", phase: "start", engine: "claude",
    text: "Compacting context"}, 2000);
  const report = ev("info", {subtype: "compact", trigger: "manual", pre_tokens: 90000,
    compaction_seq: start.seq, text: "Context compacted · 90,000 tokens before"}, 2020);
  const result = ev("result", {ok: true, tool: "compact", compacted: true, compaction_seq: start.seq,
    usage: {}}, 2025);
  render(v, [report, result]);
  assert.equal(summary(only(v)), "manual · from 90,000 tokens");
  const older = v.buildEventNode(start);
  older.dataset.seq = String(start.seq);
  v.inner.insertBefore(older, v.inner.children[0]);
  const card = only(v);
  assert.equal(card, older, "the start's card replaces the lone one");
  assert.deepEqual(facts(card), {Outcome: "Compacted", "Started by": "You, from the Tools menu",
    Engine: "Claude Code", Before: "90,000 tokens", Took: "0:25"});
  /* a page holding only the result keeps it for the start */
  const kept = view();
  render(kept, [result]);
  assert.equal(cards(kept).length, 0);
  kept.inner.insertBefore(kept.buildEventNode(start), kept.inner.children[0]);
  assert.ok(mark(only(kept)).classList.contains("ok"));
}

/* the shared state sweep sees compaction cards as it sees tool calls */
{
  const v = view("running");
  render(v, [ev("info", {subtype: "compact_start", trigger: "auto", text: "Compacting context"})]);
  assert.equal(context.toolStateCards(v).length, 1);
}

console.log("PASS: every compaction - Tools, typed, automatic, failed, interrupted, skipped, older rows " +
  "and paged history - is one tool-shaped card its reporting rows fold into");
