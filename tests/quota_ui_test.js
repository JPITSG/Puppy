"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const context = vm.createContext({Date, Map, JSON, fmtDateTime: value => String(value),
  hostDuration: value => `${value}s`});
vm.runInContext(source.slice(source.indexOf("const QUOTA_LOW_PERCENT ="),
                             source.indexOf("const TIMEOUT_FIELDS =")), context);
const now = 1000;
function engine(used, at = 990, extra = {}) {
  return {key: "codex", installed: true, auth: "ok", version: "1", update_available: false,
    usage_monitor: {version: 1, provider: "provider-a", account: "a".repeat(64),
      bucket: "all-model-week", window_minutes: 10080,
      sample: used === null ? null : {used_percent: used, resets_at: 2000, observed_at: at}, ...extra}};
}
function group(name, engines, extra = {}) {
  return {name, engines, sharedUsage: true, offline: false, ...extra};
}
const local = engine(42, 950), peer = engine(44), empty = engine(null);
peer.version = "2"; peer.update_available = true;
const groups = [group("Studio", [local]), group("Workshop", [peer]), group("Laptop", [empty])];
const before = JSON.stringify(groups);
let samples = context.sharedWeeklyQuotas(groups, now);
assert.equal(samples.get(local), samples.get(peer));
assert.equal(samples.get(empty), samples.get(peer));
assert.equal(context.weeklyQuotaLeft(samples.get(local)), 56);
assert.equal(JSON.stringify(groups), before, "only quota presentation may change");
assert.match(context.quotaTitle(local, samples.get(local)), /reported 990 · reading from Workshop/);

// Late delivery cannot override a newer observation; later measurements can
// decrease or increase, including around reset. Never sum percentages.
local.usage_monitor.sample = {used_percent: 20, observed_at: 900, resets_at: 2000};
samples = context.sharedWeeklyQuotas(groups, now);
assert.equal(samples.get(local).usedPercent, 44);
local.usage_monitor.sample = {used_percent: 3, observed_at: 999, resets_at: 3000};
samples = context.sharedWeeklyQuotas(groups, now);
assert.equal(samples.get(peer).usedPercent, 3);

for (const override of [{account: "b".repeat(64)}, {provider: "provider-b"},
                        {bucket: "model-specific-week"}, {account: null}]) {
  const independent = engine(90, 999, override);
  samples = context.sharedWeeklyQuotas([group("A", [peer]), group("B", [independent])], now);
  assert.equal(samples.get(peer).usedPercent, 44);
  assert.equal(samples.get(independent).usedPercent, 90);
}
// Multiple engines may share ONLY when their full declared scope agrees.
const otherEngine = engine(null); otherEngine.key = "another-driver";
samples = context.sharedWeeklyQuotas([group("A", [peer, otherEngine])], now);
assert.equal(samples.get(otherEngine).usedPercent, 44);

for (const condition of [{offline: true}, {sharedUsage: false}]) {
  samples = context.sharedWeeklyQuotas([group("A", [empty]), group("B", [peer], condition)], now);
  assert.equal(samples.get(empty), null);
}
const signedOut = engine(90, 999); signedOut.auth = "missing";
samples = context.sharedWeeklyQuotas([group("A", [peer]), group("B", [signedOut])], now);
assert.equal(samples.get(peer).usedPercent, 44);
assert.equal(samples.get(signedOut).usedPercent, 90);

for (const raw of [{used_percent: NaN, observed_at: 990, resets_at: 2000},
                   {used_percent: 99, observed_at: 990, resets_at: 900},
                   {used_percent: 99, observed_at: 2000, resets_at: 3000},
                   {used_percent: -1, observed_at: 990, resets_at: 2000},
                   {used_percent: "99", observed_at: 990, resets_at: 2000}]) {
  const bad = engine(99, 999, {sample: raw});
  samples = context.sharedWeeklyQuotas([group("A", [empty]), group("B", [bad])], now);
  assert.equal(samples.get(empty), null);
}
const noReset = engine(99, 999, {sample: {used_percent: 99, observed_at: 999, resets_at: null}});
samples = context.sharedWeeklyQuotas([group("A", [empty]), group("B", [noReset])], now);
assert.equal(samples.get(empty), null);
assert.equal(samples.get(noReset).usedPercent, 99);

// Restart/login changes publish an empty new monitor. Old persisted rows must
// not be attached to the current identity or resurrected through fallback.
const reset = engine(null, 999, {account: "b".repeat(64)});
reset.quota = {weekly_used_percent: 99};
samples = context.sharedWeeklyQuotas([group("A", [peer]), group("B", [reset])], now);
assert.equal(samples.get(reset), null);
const legacy = {key: "codex", quota: {weekly_used_percent: 77}};
samples = context.sharedWeeklyQuotas([group("A", [empty]), group("Old node", [legacy])], now);
assert.equal(samples.get(legacy).usedPercent, 77);
assert.equal(samples.get(empty), null);
// A contributor going offline or changing its login must not roll back the
// latest valid observation for other entries still using its former account.
const cache = new Map(), older = engine(12, 900), latest = engine(44, 990);
context.sharedWeeklyQuotas([group("A", [older]), group("B", [latest])], now, cache);
samples = context.sharedWeeklyQuotas([group("A", [older]), group("B", [latest], {offline: true})], now, cache);
assert.equal(samples.get(older).usedPercent, 44);
latest.usage_monitor.account = "b".repeat(64);
latest.usage_monitor.sample = null;
samples = context.sharedWeeklyQuotas([group("A", [older]), group("B", [latest])], now, cache);
assert.equal(samples.get(older).usedPercent, 44);
assert.equal(samples.get(latest), null);
samples = context.sharedWeeklyQuotas([group("A", [older])], 2001, cache);
assert.equal(samples.get(older), null);
assert.equal(cache.size, 0);

// ---- what the last days read
const DAY = 86400, WEEK = 7 * DAY;
const run = source => vm.runInContext(source, context);
const midnight = back => { const d = new Date(2026, 5, 18 - back); return d.getTime() / 1000; };
const today = midnight(0), late = today + 20 * 3600;
const kept = (runs, extra = {}) => engine(10, late - 60, {history: runs, ...extra});
const usage = {usageHistory: true};

// Only a proven account on a node that keeps a history contributes, and every
// entry of that account gets the same readings, two for a stretch.
{
  const own = kept([[100, 200, 5, 9000], [300, 300, 6, null]]), twin = engine(null);
  const stranger = kept([[100, 100, 7, null]], {account: "c".repeat(64)});
  const unproven = kept([[100, 100, 7, null]], {account: null});
  const old = kept([[100, 100, 8, null]]), gone = kept([[100, 100, 9, null]]);
  const readings = context.sharedQuotaReadings([group("A", [own, unproven], usage),
    group("B", [twin, stranger], usage), group("Old", [old]),
    group("Gone", [gone], {...usage, offline: true})], late);
  assert.equal(JSON.stringify(readings.get(own)),
    "[[100,5,9000],[200,5,9000],[300,6,null]]");
  assert.equal(readings.get(twin), readings.get(own));
  assert.equal(readings.get(old), readings.get(own));
  assert.equal(JSON.stringify(readings.get(stranger)), "[[100,7,null]]");
  assert.equal(readings.has(unproven), false);
  assert.equal(readings.has(gone), false);
  for (const bad of [null, {}, [null], [[1, 2, 3]], [[0, 5, 1, null]], [[9, 5, 1, null]],
                     [[1, 5, 1.5, null]], [[1, 5, 101, null]], [[1, 5, -1, null]],
                     [[1, 5, 1, 0]], [[1, late + 120, 1, null]], [["1", 5, 1, null]]]) {
    const odd = kept(bad);
    assert.equal(context.sharedQuotaReadings([group("A", [odd], usage)], late).get(odd).length, 0);
  }
}
const sample = (usedPercent, asOf, resetsAt) => ({usedPercent, asOf, resetsAt, source: "quota", label: "week"});
const shown = trace => { context.trace = trace; return run("trace.days.map(quotaDayUse).join(' ')"); };

// A week read every few hours: each day has its own use, and the average is
// what those days add up to.
{
  const reset = midnight(5) + WEEK, readings = [];
  let used = 0;
  for (let at = midnight(5); at <= late; at += 3600) {
    readings.push([at, Math.round(used), reset]);
    used += .5;                       // 12% a day
  }
  const trace = context.quotaTrace(readings, sample(Math.round(used), late, reset), late);
  assert.equal(trace.days.length, 7);
  assert.equal(shown(trace).split(" ")[0], "–", "a day before the first reading has no figure");
  for (const day of shown(trace).split(" ").slice(1, 6)) assert.ok(/^1[123]%$/.test(day), day);
  assert.ok(Math.abs(trace.average - 12) < .5, String(trace.average));
  assert.equal(trace.points.some(point => point.guess), false);
  assert.match(context.quotaTitle(peer, sample(63, late, reset), trace, late),
    /week 63% used \(resets \d+, in \d+s\) · reported \d+ · used per day: \S+ –, /);
}
// A new week starts full where its reset time says, not at its first reading,
// and use is counted on both sides of it.
{
  const start = midnight(1) + 12 * 3600, before = midnight(2) + 12 * 3600;
  const trace = context.quotaTrace([[before, 80, start], [start - 1800, 90, start],
    [start + 3600, 4, start + WEEK]], sample(6, late, start + WEEK), late);
  const rise = trace.points.find(point => point.rise);
  assert.equal(rise.at, start);
  assert.equal(rise.left, 100);
  assert.equal(context.quotaAt(trace.points, start - 1, "left"), 10);
  assert.ok(Math.abs(context.quotaAt(trace.points, start + 1800, "left") - 98) < 1e-6);
  // 90 before it and 6 after, less the 20 of the week's first day and a half
  assert.ok(Math.abs(trace.days.reduce((sum, day) => sum + day.used, 0) - 76) < 1e-6);
}
// One week is one week: read in the second it starts, or its reset named a
// moment later the next time, it does not start twice.
{
  const start = midnight(1) + 3600, reset = start + WEEK;
  const trace = context.quotaTrace([[start - 7200, 90, start], [start, 0, reset],
    [start + 5, 1, reset], [start + 90, 2, reset + 60]], sample(3, start + 7200, reset + 61), late);
  assert.equal(trace.points.filter(point => point.rise).length, 1);
  assert.equal(trace.points[trace.points.length - 1].spent, 93);
}
// Turns side by side report a point or two late: that is no use, and no gift.
{
  const reset = midnight(1) + WEEK, at = midnight(0) + 3600;
  const trace = context.quotaTrace([[at, 51, reset], [at + 60, 52, reset], [at + 61, 51, reset],
    [at + 62, 52, reset]], sample(52, at + 63, reset), late);
  assert.equal(trace.points[trace.points.length - 1].spent, 52);
  assert.equal(trace.points.every((point, index, all) => !index || point.left <= all[index - 1].left), true);
  // More than that was given back: the line rises and no use is taken off.
  const back = context.quotaTrace([[at, 50, reset], [at + 7200, 20, reset]],
    sample(21, at + 7300, reset), late);
  assert.equal(back.points[back.points.length - 1].spent, 51);
  assert.equal(back.points.filter(point => point.rise).length, 1);
}
// Readings days apart: the use between them is spread evenly and says so.
{
  const reset = midnight(4) + WEEK;
  const trace = context.quotaTrace([[midnight(4) + 60, 0, reset], [midnight(1) + 60, 30, reset],
    [midnight(1) + 3660, 31, reset]], sample(31, midnight(1) + 7200, reset), late);
  assert.equal(shown(trace), "– – ~10% ~10% ~10% ~1% 0%");
}
// Less than a day of readings has no daily average; no reading, no chart.
assert.equal(context.quotaTrace([[late - 3600, 3, late - 7200 + WEEK]],
  sample(3, late, late - 7200 + WEEK), late).average, null);
assert.equal(context.quotaTrace([], sample(3, late, late + WEEK), late), null);
assert.equal(context.quotaTrace(undefined, sample(3, late, late + WEEK), late), null);
assert.equal(context.quotaTrace([[late, 3, null]], {...sample(3, late, null), source: "unified-seven-day"}, late), null);
console.log("PASS: shared percentages, exact buckets, isolation, freshness, legacy nodes and the last days' use");
