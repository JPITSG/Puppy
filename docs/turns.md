# Turns, the queue and steering

What happens between a prompt being sent and its result, in `puppy/runner.py`
and the drivers.

## The message queue

The session message queue is ordered state (`runner.SessionHub`): prompts are
strings; pending model/effort/permission changes are `{kind:"config"}` rows
tagged with the engine whose catalog validated them; pending engine switches are
`{kind:"engine"}` rows (additive `queued-engine-switch` capability). Permission
queueing and the switch row's target permission are separately advertised as
additive `queued-permission-config`. A switch requested while a turn runs or
prompts wait joins the queue instead of being refused, and applies in visible
order through the same divider/reset/handoff path as an immediate switch.

Every switch row carries the target engine's model, effort, and permission
defaults; later picker changes fold into it. A config row whose tag no longer
matches the engine at its position (its switch was cancelled or reordered away)
is skipped with a transcript note, never applied; held rows re-send through the
same guards.

A context window change is a separate configuration row naming its engine
and exact `window_model`. Consecutive changes for that pair collapse to the
last size, or cancel when they return to the size already in force. Moving
a row away from its model marks it skipped. An engine switch or a change
of model resets the window. The queue's next choice and the session strip
both follow this order. A running turn keeps its launch arguments.

`SessionHub.has_queued_turn()` checks for an unpaused prompt or session tool
anywhere in the queue. Those rows reserve the project for a turn even during
a queue drag or a temporary folder outage. Paused prompts, settings and engine
switches alone leave the project available for task operations and Git actions.
`_prompt_waiting()` also checks whether the scheduler can start the turn when
the current one ends.

### The queue strip

Every waiting row drags, a change, switch or tool as much as a prompt:
`reorder_queue` has always taken any permutation, so this is `paintQueue`'s gate
alone and no capability, and `queueRow` marks a change or tool standing away
from its engine `q-skipped` with `Skipped here · made for <engine>` in the warn
voice while it can still be moved back (a held row is refused at its re-send
instead). A repaint ends a drag under it. `engine_blockers()` counts queued
switch targets, and switch requests or held re-sends aimed at an engine whose
updater is running are refused.

Emptied queue records are deleted from meta, and `drop_hub` (the session-delete
path) discards queued work before its asynchronous kill so parking cannot
resurrect the record. The strip's row for a change names both sides of every
field, "Effort Max → Medium" (`describeQueuedConfig`): the from side is
`queueBaseline(index)` - `effectiveQueuedConfig` over the rows ahead of it, the
whole queue for a held row because a re-send joins the queue's end - read with
the engine in force there, the to side the row's own values with that row's
engine, an empty value "default" on either side, and an engine switch names both
engines with a Fast line whenever either side has it.

A `session_meta` that moves the configuration (`sessionConfigMoved`) while a
change row is on the strip (`queueReadsConfig`) repaints it, because a change
applied to an idle session or a switch applied at once lands on the row without
a queue broadcast; the drain path broadcasts `session_meta` before the queue, so
live rows always read the fresh row.

## Queue records

Queued work uses exact `session_queue.<id>` records (`queue`, `held`, `paused`)
and current item identities. Validate before startup/restore; malformed data
must never be filtered, repaired, or overwritten. A restart parks valid work as
held. The shared browser store likewise rejects invalid shapes without replacing
the file; surface persistence failure until the operator repairs it.

## Session tools

Session tools are engine-native maintenance actions behind the additive
`session-tools` capability: `POST /api/sessions/{sid}/tool` with `compact` or
`undo`, registered in `register_execution_api`, offered per engine through the
engines payload's `tool_options`, and surfaced by the composer's tools button.
Contracts are pinned by real probes (claude 2.1.258, codex 0.152.1): claude
compacts by sending `/compact` as the stream-json user message (a
`compact_boundary` system message marks it) and undoes by branching its
transcript on the NEXT prompt with `--resume-session-at <previous turn's last
message uuid> --resume-drops-turn <dropped prompt uuid>` (durable per-session
meta `session_undo.<id>`, cleared by that prompt, an engine switch, or a fresh
native session); codex compacts with `thread/compact/start` (its own turn with a
`contextCompaction` item) and undoes with `thread/revert {threadId,
beforeTurnId}` (`thread/rollback` is deprecated and refused for paginated
threads).

Both undo paths are conversation-only - headless file rewinding is not enabled
in either CLI - and need the native ids each prompt turn's result now records
(`native_session_id`, claude `native_prompt_id`/`native_tail_id`, codex
`native_turn_id`); a turn without them (older, interrupted, or the first) cannot
be undone.

### Compacting in OpenCode

OpenCode's ACP advertises neither command, so its only tool is compact through
the public HTTP API of a per-turn `opencode serve`
(`drivers/opencode_compact.py`, probed on 1.18.30, a `TurnTransport` the runner
reads actions from instead of stdout): loopback, port 0, a per-turn password in
the child's environment, a stdlib `-I -c` stdin guard that reaps the process
group on EOF. `POST /session/{id}/summarize` returns `true` for provider errors,
cancellations and empty summaries alike, so Puppy verifies the new native
messages (exactly one manual compaction request and its completed, tool-free,
nonempty summary) and, before the POST, asks the runner for an acknowledged
`context_checkpoint` that durably empties `native_session_id`; only a verified
success restores it, anything else holds the queue, emits a `context_reset` info
row and lets the next prompt start fresh from the transcript handoff.

Never hardcode a provider/model: an explicit model splits at its first `/`,
Default is read from the native session. See [opencode
compaction](opencode-compaction.md). Compact joins the queue as a runnable
`{kind:"tool"}` row while work is pending; undo is refused unless the session is
idle with an empty queue. A tool turn never receives agent bridges, guidance,
steering, or a handoff.

### How a compaction shows

Every compaction is one card in the console ([conversation
view](conversation-view.md#compaction-cards)), built from rows that name each
other. All of it is additive: an older console shows the new start row as a
plain info line, and rows written before these fields still render.

- A Tools compaction's turn starts with `info {subtype:"tool", tool:"compact",
  phase:"start", engine}`. An engine compacting inside a prompt's turn writes
  `info {subtype:"compact_start", trigger, engine}` as it starts: claude on the
  turn's first `compacting` status, codex when a `contextCompaction` item
  starts. In a Tools turn the runner drops it; the turn's start row stands for
  it.
- The engine's report is `info {subtype:"compact", trigger, engine}` with
  `pre_tokens` where the engine measured it (claude's
  `compact_metadata.pre_tokens`): claude's `compact_boundary`, a codex
  `contextCompaction` item completing (the item is `{type, id}` alone in
  codex-cli 0.177.4's app-server schema; the size afterwards is the turn
  result's `context_used`), OpenCode's verified summary. `trigger` is
  `manual` for a Tools turn and a typed claude `/compact`, `auto` for one the
  engine started.
- The runner stamps `compaction_seq`, the start row's seq, on the engine's
  report and - in a Tools turn, which is the compaction's own - on the turn's
  `error` rows, its `result`, its `interrupted` row and its `context_reset`. A
  report in a prompt turn closes the compaction; nothing later in that turn is
  stamped.
- A queued compaction skipped because its engine is no longer in force is
  `info config_skipped` with `tool`, `engine` (the engine it was queued for)
  and `session_engine`, its text naming both by label; one that comes up in a
  session with no turn yet is an `error` with `tool:"compact"`.
- A typed claude `/compact` whose turn compacted says `compacted: true` on its
  result, as a Tools compaction does.

## Steering

A turn result ends new steering, but does not reject steering already sent. The
runner drains native steering responses for `STEERING_ACK_GRACE` (2 s) after the
result, closing stdin as soon as all pending replies settle. This pins OpenCode
1.18.30's concurrent ACP prompt response, which can arrive just after the
original prompt's result. Steering and side-question grace deadlines are
independent and monotonic; neither closes the other's channel early.

Receipt outcomes are terminal: duplicates, stale generations and replies after
an acknowledgement timeout cannot rewrite them. A native refusal is a rejection;
missing acknowledgement at the deadline/EOF is an unconfirmed handoff (the
existing rejected receipt/error subtype, with accurate wording), never inferred
acceptance or an automatic resend. Background pauses keep reading
acknowledgements; Stop ends a completed turn's remaining wait via EOF.

### A steer that reaches a finishing turn

Claude's result is not always the end of a steered turn (probed on claude
2.1.325): the CLI takes a steer at the next tool boundary, but one that reaches
it while the model is writing its final answer waits in its queue
(`queue-operation enqueue`), and the moment that result is written the CLI
dequeues it and runs another round in the same process - a fresh `system/init`
within milliseconds, the queued steers replayed together as ONE user message
only once that round's reply starts streaming (well past `STEERING_ACK_GRACE` on
a large model), then the round's own result.

So the claude driver answers a successful result while `pending_steers` holds a
steer it has not seen replayed with `turn_continue` (ahead of `turn_pause`;
never for a tool turn or a failed result), and the runner holds that answer as
`pending_result` (`held_for_steer`) without setting `_turn_result_seen` or
closing stdin: Steer, Ask, approvals and the protocol Stop stay live, the
round's result is the one result row (usage folded by the driver, so the ledger
counts each round once), the replay accepts the steer through the ordinary
match, and a round that has not begun (no init, event or ack) within
`STEER_CONTINUE_GRACE` (15 s) settles the held answer as before.

A held turn's timeout is an ordinary kill, never the background wait's gentle
end, and an engine that exits while holding says so. Every Claude Stop still
records the CLI's own `[ede_diagnostic]` error text as a failed result. See
`tests/steering_ack_test.py` for native frame/process lifecycle coverage (its
claude scenarios replay the probed frames: a queued steer and two batched, a
steer sent while held, a side question beside it, a round that never starts,
Stop in the round and a background wait after it) and the driver half in
`exercise_driver_normalization` in `tests/backend_test.py`.

## Side questions

Side questions are the "ask while it works" channel, behind the additive
`active-turn-side-question` capability: `POST /api/sessions/{sid}/ask`
(registered in `register_execution_api`, `expected_turn_id` compare-token and
turn-scoped idempotency exactly like steering) puts one question to the engine's
model BESIDE its running turn. It is the opposite of steering and must never
change what the turn does. Contract pinned by real probes (claude 2.1.258): a
client-originated `control_request` `{subtype:"side_question", question,
history?}`, `system/control_request_progress` rows (`started`, `api_retry`)
while it runs, exactly one `control_response` `{response, synthetic,
refusal_fallback?}`, withdrawn with `control_cancel_request`; an unknown subtype
is refused with an error `control_response`, never a crash.

The CLI answers from a `maxTurns:1` tool-less fork of the live conversation with
`skipTranscript`, so the exchange stays out of the main conversation. The CLI
can answer while an approval is pending or during a `background_wait` pause.
A reply can also arrive after the turn's own `result`, so `settle_result`
holds stdin open for `SIDE_QUESTION_GRACE` to collect it.

Final completion refuses new questions while outstanding replies drain;
background pauses still allow them. `_close_stdin` is the single choke point
that resolves whatever is still unanswered. The thread is Puppy's, not the CLI's
(it passes `threadHistory:false` for SDK callers): one turn is one thread, and
only answered, non-synthetic pairs are replayed as `history` - a synthetic
placeholder is shown but never put back in the model's mouth.

Readiness carries the in-flight question so every console's control disables
together. The question and its answer are separate append-only transcript rows
folded into one card client-side, like a tool call and its result. The question
row (`side_question`, its `question`) is a message the person wrote in the box,
so Up recalls it among the prompts: behind the additive
`session-prompt-history-asks` the events route takes `kind=side_question` beside
`kind=user` (`web.RECALL_KINDS`, repeated `kind` parameters, `db.get_events`
with several kinds), `Composer.loadHistory` asks for both where the node offers
it and `recalledText` reads either; an older node is asked for prompts alone.

See `tests/prompt_history_test.py` and the recall section of
`tests/composer_ui_test.js`. Claude's driver `control_ready` (the `initialize`
reply) is the readiness proof, not the user-message replay steering uses; a tool
turn is never offered one, and engines with no native side-question channel
offer nothing. The card's state word while it waits (asking, answering, retrying
n/m) is the turn status's own `promptStatusLabel` - the shared width-stable
animated dots - and `settleAsideState` turns it into a plain word (answered, no
answer, cancelled, unanswered) when the answer lands. The console browser
suite's `--side-question-only` lane checks both.

## Questions an engine asks

Questions the engine asks the person (Claude Code's `AskUserQuestion`) ride the
approval channel: `puppy/questions.py` is the one reader (`questions_from` turns
the tool's input into the rows a card draws - keyed by the engine's own question
text, loose about renamed keys, string options, a single question, unknown
kinds, bounded - and `answer_map` turns the console's answers by row index back
into the map the CLI reads, labels of a multi-select joined its own way,
`join_labels`), the claude driver marks such a `can_use_tool` request `kind:
"question"` with `questions` and `question_title` and carries `answers` in the
allow's `updatedInput` (contract pinned on claude 2.1.278: an allow without
answers is the CLI's "The user did not answer the questions."; every answer a
label is "Your questions have been answered"; anything else "The user answered …
Read the answers carefully"), the runner and web layer only pass `answers`
through the ordinary `approval_response`, and the console's `questionRows` in
`app.js` - kept in lockstep with the module - draws the request as a form on the
approval card (`showQuestion`: radios or checkboxes with an Other box under
every choice question, a text or number field for the extended kinds, Skip then
Answer, Answer waiting for an answer).

A question moves inside `.chat-scroll`, bounded to 70% of its available height,
so native wheel/touch scrolling chains from previews to the question to history.
Its max-height rounds down to whole pixels: a fractional scrollport can strand a
wheel at its bottom. Plain approvals return to their place after the queue. The
transcript's tool card shows the questions asked, with the chosen options marked
from the result (`questionMarkChosen`).

A request neither reader can make sense of stays an ordinary permission card;
never add a second card or a second reader. See `tests/questions_test.py` and
`tests/question_ui_test.js`.

## Tool calls without an answer

Unanswered tool calls are lifecycle state, never proof of success. Shared
`tool_calls.PendingTools` follows native call ids, tool results and terminal
background notices; the runner closes the remaining calls in its finalizer with
ordinary `tool_result` events (`is_error` and additive `interrupted`, content
explicitly saying the outcome is unknown). `main.initialize_runtime` atomically
reconciles all histories before clearing stale activity flags, and snapshot
staging reconciles the imported database.

Existing events, results, session order and timestamps stay intact; no automatic
re-execution or age-based expiry. Console partial history marks a call whose
turn ended as `ended` until its real result loads; recovery results are
`interrupted` in the shared warning tone. See `tests/tool_calls_test.py`,
`tests/tool_result_ui_test.js` and the console suite's tool-clock lane.

## Model stand-ins

Model stand-ins: a driver's `model` action reports only the model answering the
main conversation (claude skips assistant messages with a `parent_tool_use_id` -
subagents on their own models - and `<synthetic>`), and carries `note`, the
engine's own words for a switch
(`system/model_fallback`/`model_consent_fallback`), on the report of the model
it switched to. `_note_effective_model` judges each report against the turn's
own request through the driver (`model_request_matches`; for the engine default,
the turn's first report is the baseline): a report that does not serve it, or
carries a note, is a stand-in - a `model_switch` card with `state`
substituted/resumed/changed (older rows carry text alone), the per-prompt
`_TurnModels` (kept across retries), and the `model_substituted` summary
`_note_turn_models` writes just ahead of the result.

The live state is `SessionHub._model_substitute`, in memory only and never
persisted, published as the additive `model_substitute` payload field only while
its engine, request and served model still match the session's
(`_model_substitute`); every transition broadcasts `session_meta`, and the
requested model returning at a later turn's start is quiet. The console's
`sessionModelSubstitute` takes it only for the model the head names (turn_init
moves that name first); the head's `.eng-model` and the composer's Model value
then wear `substituted` (warn), never for a queued change or engine switch, and
no tooltip.

See `tests/model_substitute_test.py`, `tests/model_substitute_ui_test.js` and
the console browser suite's `--model-substitute-only` lane. The summary says
part of the prompt if any report served the requested model, even when the last
report was a stand-in; an explicit fallback note is never discarded merely
because the catalog equates its two model spellings.

## Failures that retry

Transient engine failures retry on their own. Claude's OAuth refresh uses a file
lock with ~8 s of acquire attempts; when the holder died mid-refresh and the
token is already past expiry the CLI answers the prompt with a synthetic
`server_error` message ("another Claude Code process is refreshing it or exited
mid-refresh ... retry in a minute"), and the lock only becomes reclaimable about
a minute later. `looks_transient_auth` (drivers/base.py) keeps such wording out
of the durable auth evidence, the claude driver turns every `<synthetic>` API
error message into an `error` event (subtype `engine_api_error`, never assistant
text or a model move), and the runner re-runs the prompt through a
`{kind:"retry"}` item started directly from the failed turn (never queued or
persisted) after `ENGINE_RETRY_DELAYS` (30 s, 60 s), emitting an `engine_retry`
info row per attempt and one result at the end.

A stop during the back-off cancels it; a shutdown parks the prompt as held.
Codex instead retries inside its own turn and narrates the attempts (an `error`
notification with `willRetry`, such as the "Reconnecting... 2/5" countdown of a
response stream falling back to another transport). That wording is the turn's
status, except within `codex.START_GRACE_SECONDS` of the turn's own start -
`started_at`, stamped in `turn_context` immediately before the process is
spawned - where a retry the CLI is resolving itself keeps the console's own
`Starting…` instead: an engine still coming up is not news the person who
pressed Send can act on.

Masking is a status choice only; a failure the CLI will not retry is still an
error row, inside the window as much as outside it.

### A conversation the engine no longer has

A conversation the engine no longer has starts fresh (Claude Code's
`cleanupPeriodDays`, 30 by default, deletes saved conversations). A driver marks
the failed result `native_missing: <id>` only on the engine's own evidence for
the exact id it resumed: claude's one result before any `system/init`,
`error_during_execution`, `num_turns` 0, `errors` holding `No conversation found
with session ID: <id>` (probed on 2.1.328, `MISSING_CONVERSATION`); codex's
`thread/resume` error message `no rollout found for thread id <id>` (0.170.0,
`MISSING_ROLLOUT`, no error row); OpenCode's ACP says only "OpenCode service
failure" (1.19.6), so after resume and load both fail `_session_known` asks its
own `opencode.db` read-only and only a store answering "no such session" counts.

In `settle_result` the runner then drops the id (and any pending undo), emits a
`context_reset` info row (warn tone in the console, carried into the handoff)
and for a prompt starts the same prompt at once as a `{kind: "retry", fresh:
true}` item - no back-off, the transient attempt count untouched, the failed
result never written - so `_starts_fresh_native_session` seeds it with the
transcript; a tool turn only clears the id.

See the gone-conversation cases in `exercise_driver_normalization`, the OpenCode
exercise and `exercise_claude_background_turn` in `tests/backend_test.py`.
