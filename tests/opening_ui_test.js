/* A conversation's first drawing: where its opening page may be cut so that the
   newest rows can be shown first. Runs the console's own function; the drawing
   itself is compared in a real browser by the console suite's --reentry-only. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const from = source.indexOf("function openingSplit("), to = source.indexOf("\nclass SessionView {", from);
assert(from > 0 && to > from);
const { openingSplit } = vm.runInNewContext(source.slice(from, to) + "\n({ openingSplit })");

let seq = 0;
const ev = (kind, data = {}) => ({ seq: ++seq, kind, data });
const said = () => ev("assistant", { text: "Done." });
const many = n => Array.from({ length: n }, said);
const call = id => ev("tool_use", { tool_use_id: id });
const result = id => ev("tool_result", { tool_use_id: id });
const info = (subtype, data = {}) => ev("info", { subtype, ...data });

assert.equal(openingSplit(many(20), 20), 0, "a page that fits is not cut");
assert.equal(openingSplit(many(21), 20), 1);
assert.equal(openingSplit(many(200), Infinity), 0, "the rest in one step is all of it");
assert.equal(openingSplit([], 5), 0);

/* Each of these starts with a row a later one is folded into. A cut that would
   part them moves up to just before the first. */
const pairs = {
  "a result and its call": [call("a"), ...many(4), result("a")],
  "a background task's end and its call": [call("b"), ...many(4), info("task", { tool_use_id: "b" })],
  "an answer and its question": [ev("side_question", { request_id: "q" }), ...many(4),
    ev("side_question_result", { request_id: "q" })],
};
const waiting = info("background_wait");
pairs["a wait's end and its start"] = [waiting, ...many(4), info("background_wait_stopped", { wait_seq: waiting.seq })];
const compacting = info("compact_start");
pairs["a result and the compaction it ends"] = [ev("user", { text: "/compact" }), compacting, ...many(4), ev("result", { compaction_seq: compacting.seq })];
for (const [name, pair] of Object.entries(pairs)) {
  const page = [...many(30), ...pair, ...many(3)];
  for (let rows = 1; rows <= 3; rows++)
    assert.equal(openingSplit(page, rows), page.length - rows, `${name}: a cut below both is free`);
  for (let rows = 4; rows <= 9; rows++)
    assert.equal(openingSplit(page, rows), 30, `${name}: ${rows} rows from the end`);
  assert.equal(openingSplit(page, 12), page.length - 12, `${name}: a cut above both is free`);
  assert.equal(openingSplit([...pair, ...many(3)], 5), 0, `${name}: nowhere to cut`);
}

/* What is not on the page at all cannot be parted from it. */
const orphan = [...many(10), result("gone"), info("task", { tool_use_id: "gone" }),
  ev("side_question_result", { request_id: "gone" }), info("background_wait_stopped", { wait_seq: 999999 }), ...many(2)];
assert.equal(openingSplit(orphan, 4), orphan.length - 4);

/* Rows that read the turn they are in - a compaction's reports, an error or an
   interruption that may be one - stay with the prompt that began it. */
for (const row of [() => info("compact"), () => info("context_reset"), () => info("interrupted"),
  () => ev("error", { text: "No" }), () => ev("result", { tool: "compact" }), () => info("compact_start")]) {
  const page = [...many(20), ev("user", { text: "Go on" }), ...many(6), row(), ...many(2)];
  assert.equal(openingSplit(page, 2), page.length - 2);
  assert.equal(openingSplit(page, 5), 20, "the turn's prompt comes along");
  assert.equal(openingSplit(page, 15), page.length - 15, "and nothing before it has to");
  const steered = [...many(20), ev("user", { text: "Go on", steering: true }), ...many(6), row(), ...many(2)];
  assert.equal(openingSplit(steered, 5), 0, "a steered message begins no turn");
}
assert.equal(openingSplit([...many(20), ev("result", { ok: true }), ...many(6)], 8), 19,
  "an ordinary result line stands by itself");
console.log("PASS: the opening page is cut only where no row reads one above the cut");
