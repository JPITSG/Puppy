# Token usage

Every node keeps a ledger of the tokens its engines used, and the console
draws the ledgers of the instance and its backends side by side. The chart
button in the sidebar's footer, between the bell and the notification tray,
opens the **Token usage** sheet.

## What is counted

A row is written the moment an engine run ends, on the node that ran it:

- **A session's turn**: the runner's persisted `result` event, with the
  engine and the model the session was using. A turn that waits on
  background work is counted once, when its folded result lands, with the
  tokens of every wake-up in it. A compaction or other tool turn counts like
  any turn. A stopped run, an engine exit without a result, or a metered
  attempt followed by an automatic retry can also report usage. Its closing
  interruption, error or retry event identifies that run in the ledger.
- **A spawned agent**, when its job ends: attributed to the session whose
  turn started it when that session is on the same node, otherwise (a job a
  controller relayed for a session elsewhere) to no session.
- **A session-title job**, when it ends, attributed to no session.

A turn whose engine breaks its tokens down by model is split into one row
per model, all under the one turn. Claude Code reports its subagents and
helper calls in `modelUsage`. Nothing is ever derived from a
transcript at read time: deleting or renaming a session never rewrites what
it used.

At the end of a Codex run, Puppy reads the most recent `token_usage_record`
for its exact thread and turn from the rollout named by app-server. Its
`turn_token_usage` includes provider responses for context compaction.
Puppy uses the individual responses for the model breakdown when they add
up to that turn total. It can also count work from a native subagent whose
own rollout attributes it to the same `root_turn_id`. Copied parent history
in a fork contributes nothing to the child's figures. The read runs off
the event loop with a time limit. Older CLIs and unavailable records fall
back to the parent's live usage notifications, which can omit compaction.
The context percentage on a result line uses the latest context snapshot.
Existing ledger rows keep the figures recorded when the run ended.

The counts are the drivers' usage vocabulary (see `drivers/base.py`) made
disjoint, so they add up:

| Count | What it is |
|---|---|
| input | fresh input, read without the cache |
| cache read | input served from the prompt cache (Claude's `cache_read_input_tokens`, Codex's `cached_input_tokens`) |
| cache write | input written into the cache (Claude's `cache_creation_input_tokens`, Codex's `cache_write_input_tokens`) |
| output | everything generated |
| reasoning | the part of the output spent thinking, where the engine reports it |

The modal's total is fresh input + cache read + cache write + output.
For OpenAI, fresh input is reported input minus both cache counts. The
output figure already includes reasoning. [Prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching)

## The ledger

One exact-shape meta record per UTC day, `token_usage.<YYYY-MM-DD>`:

```json
{"format": 2, "rows": [[ref, at, session, source, engine, model,
                        input, output, cache_read, cache_write, reasoning]]}
```

- `ref` is `turn:<session>:<seq>` for a turn (the closing event's own
  sequence number) or `spawn:<job>:<created>` for a spawned agent or title
  job, at most 200 characters. A spawned agent's later rounds - a reply that
  continued its conversation - are runs of their own,
  `spawn:<job>:<created>#<round>` with `<created>` that round's start.
- `at` is the run's end in epoch seconds, inside the record's own UTC day.
- `session` is the session's id, or `null` for a run that belongs to none.
- `source` is `turn`, `spawn` or `title`.
- `engine` is the engine's key (1 to 64 characters); `model` is the model
  the engine reported serving, else the one the session or job asked for (at
  most 200 characters, empty for the engine's default).
- The five counts are whole numbers from 0, and at least one of input,
  output, cache read and cache write is not 0.
- `rows` is not empty, is ordered by `at`, then `ref`, then `model`, and
  holds a `(ref, model)` pair once.

A ref already present in its day is never counted again, whoever reports it
first; one immediate transaction covers every day a write touches. Records
are validated at startup and when a backup is restored, and a record that is
not exactly this shape is refused - the node does not start, the archive is
not restored - never repaired. Existing nodes must have their ledger records
prepared manually for format 2 before upgrading; older ledger formats, including
those in snapshot archives, are rejected. A fresh node has no records.

The ledger lives in the node's database. The instance's own ledger travels
with its backup like the transcripts; a backend's ledger is that backend's
data, outside the instance's backup like the rest of it.

## The route

Both runtimes serve `GET /api/token-usage?since=&until=&step=&offset=` behind
the additive `token-usage` capability:

- `since` and `until` are epoch seconds, `since` above 0 and below `until`,
  at most five years apart (`until` defaults to now, `since` to thirty days
  before it).
- `step` is `3600` (hours) or `86400` (days).
- `offset` is the clock's UTC offset in seconds, positive east of UTC,
  in whole minutes within fourteen hours. Both bucket sizes align to that
  clock; a daily bucket starts at its midnight.

Anything else is a `400`; a ledger record of the wrong shape is a `500`. The
answer is:

```json
{"ok": true, "since": 1787443200, "until": 1790035260, "step": 3600, "offset": 0,
 "first_at": 1785024000.5,
 "columns": ["at", "engine", "model", "input", "output", "cache_read",
             "cache_write", "reasoning", "turns"],
 "buckets": [[1790031600, "claude", "claude-opus-5-5[1m]", 12, 340, 5600, 78, 0, 1]],
 "totals": {"input": 12, "output": 340, "cache_read": 5600, "cache_write": 78,
            "reasoning": 0, "turns": 1},
 "sessions": [{"id": 4, "name": "Harbor dashboard", "color": "#e0784f",
               "deleted": false, "parent": null, "parent_name": "",
               "engines": ["claude"], "last_at": 1790033412.25,
               "input": 12, "output": 340, "cache_read": 5600, "cache_write": 78,
               "reasoning": 0, "turns": 1}],
 "session_count": 1,
 "jobs": {}}
```

Every amount object - `totals`, each session, each of `jobs`' `spawn` and
`title` entries - carries the five counts and `turns`.

`buckets` sums the rows by time bucket, engine and model; `totals` sums them
all; `sessions` lists the 20 heaviest sessions (a deleted session by its id,
a task with its Main's name) and `session_count` how many sessions used any
tokens; `jobs` sums the runs that belong to no session, by source. `turns`
counts turns only - a spawned agent or a title job is a run of its own,
counted with its job entry - and a turn split by model is still one turn.
`first_at` is the earliest row the node keeps, whatever the span. The read is
never counted as a mutation.

## The sheet

The console asks the instance and every backend at once for the chosen
range. A backend that cannot be reached, or that is too old to keep a
ledger, is named under the range with the reason rather than silently left
out; the sheet reports an error only when no node answered.

- **Range**: **24 hours** covers the rolling last 24 hours, drawn in hourly
  columns aligned to the browser's clock. Quiet hours stay visible; the first
  and last columns may be partial hours. The readout includes the date, time
  and time zone, so repeated hours at a clock change stay distinct.
  **7, 30 or 90 days** each run from their first local midnight to now and are
  drawn a day per column - from the first day any node counted, when that is
  later, since nothing before it was counted - or **All**, up to five years of the ledger drawn
  by the day while it holds 120 days or fewer, by the week (from Monday) up
  to two years, and by the month beyond.
- **Tiles**: the total, the fresh input, the cache (read and written), the
  output (with its reasoning part), the turns and how many sessions they were
  in.
- **By**: the columns are split per **Backend**, **Engine** or **Model**.
  A model is one series per engine under the name its engine's catalog
  gives it - a requested alias, the id the engine resolved it to, and one
  model two backends' catalogs file under different rows are one series -
  or under its id where the catalog does not name it, and "*Engine*
  default" for a turn on the engine's default model.
  **Tokens** counts **All** of them, or only the input, the cache or the
  output: the chart, its readout, the breakdown and the sessions follow it,
  while the tiles always show every kind.
- **The chart** is stacked columns on the palette validated for the
  console's two surfaces. A series keeps its colour while the page lives,
  across ranges and measures; an engine always wears its own (Claude's
  orange, Codex's teal, OpenCode's violet); past seven series the smallest
  fold into *Other*. The line above the plot reads the range - its total and
  its busiest column - and hovering, tapping or the arrow keys (Home, End,
  Escape) read one column at a time. Every series keeps its place in that
  line whatever the column holds - a series the column did not use reads
  nought in the help colour - so reading the chart never moves it.
- **Breakdown** is the chart's table: every series with its total, its share
  and its input, cache and output (on a phone, under its name).
- **Sessions** lists the twelve heaviest sessions across the nodes with
  their backend and engines, a task with its Main's name; a press opens a
  session the sidebar lists, while a deleted one is named as such and opens
  nothing. Session titles and agents spawned for another backend's sessions
  close the list as runs of their own.

The browser keeps only the three choices - `puppy.usage.range`,
`puppy.usage.by` and `puppy.usage.measure`, exact strings or the default.
The sheet is a dialog on the browser's history: Back closes it and Forward
opens a fresh one, read anew.

## Tests

`python3 tests/token_usage_test.py` covers the vocabulary, the day records,
the persisted shape, the report, the route on both runtimes and fixture
turns through the real runner. Its Codex fixtures cover compaction, splits
by model, nested subagents, early exits and title jobs.
`node tests/token_usage_ui_test.js` runs the
sheet against the fake DOM, and the console browser suite's lane runs it in
a real browser on both themes and a phone. No engine, network or quota.
