# Background work of a turn

Commands, monitors and agents an engine leaves running when its answer is done.

## How it works

Engine background work stays alive with its turn. Claude's `run_in_background`
commands, Monitor waits and backgrounded agents are the CLI's own tasks
(probe-pinned on claude 2.1.258): it reports the live set as
`system/background_tasks_changed` (REPLACE semantics; `ambient` rows are
housekeeping and excluded), the edges as `task_started`/`task_updated`/
`task_notification` (only `task_started` names the call that started a task, its
`tool_use_id` - probe-read on claude 2.1.311 - so the driver keeps it per task
in `task_calls`, for a foreground command the CLI moves to the background later
too, and lists each task with it), and while stdin stays open it wakes the model
itself when a task ends (a fresh `init`, the continuation, another `result` in
the same process).

Stdin EOF ended every task within ~5 s up to claude 2.1.287; since 2.1.288
(probed on 2.1.337) the CLI stays alive with its tasks on EOF, sending a
keep-alive every 30 s, and only `stop_task` or SIGINT ends them - and a SIGKILL
of its process group never reaches the commands, which it runs in sessions of
their own.

### Waiting

The driver therefore answers a successful `result` with live tasks as
`turn_pause` and the runner keeps the process alive with a persisted
`background_wait` info row, a `task` row per ending (retaining `tool_use_id`
when the native notification supplies it), the additive `background_tasks`
transient/snapshot object (`_background_payload` adds to each row the additive
`call_seq` - the event `_emit` wrote for its call this turn, kept in
`_turn_calls` - and `started_at`, that call's stamp or when the turn first heard
of the task, `_bg_seen`), and one folded `result` at the end
(`usage`/`num_turns` summed over every wake-up, the cumulative
`duration_api_ms`/`total_cost_usd` of the last result, a `wakeups` count).

### The task list

The header's count is a button to their list (`openBackgroundTaskList`, a
`choice-menu dyn` float on the shared floats' rules with the prompt list's
head): per task its kind's glyph and word (`BACKGROUND_TASK_KINDS`, an unknown
type still a task), its description over kind and id, and its clock on the
running clock's face (`backgroundTaskAge`, anchored like a running tool card's),
redrawn in place as tasks change (`syncBackgroundTaskList`, a signature for a
repeat) and gone with the last; only a row with `call_seq` is a button, landing
the call through `jumpToCall` - the prompt gutter's `gutterStep`, loading it
when it is off the page, revealing it under a filter, recording no navigation
entry.

### What a background agent runs on

An agent's row (engine and model first, effort where it can be derived) carries
the additive `engine`, `model` and `effort` (`ClaudeDriver._task_details`): the
model its own messages answer on (`agent_id`/`parent_tool_use_id`, probed on
claude 2.1.336: neither `task_started` nor any control reply names model or
effort), else its Agent call's (`_note_agent_request`, never a fork's), and the
effort its call named, replaced by the one the CLI writes on the agent's
messages in its own transcript (`~/.claude/projects/<cwd slug>/<native
id>/subagents/[dir/]agent-<id>.jsonl`; `clean_env` strips `CLAUDE_CONFIG_DIR`,
so it is always `_cli_config_dir()`), read by `background_task_effort` through
`places.ask` and asked for by the runner after each of `TASK_EFFORT_LOOKS`
(`_look_for_task_effort`, once per agent per turn, `_bg_effort` in memory only,
ended with the turn).

The console's `backgroundTaskAgent` names them by the backend's catalogs on
`.background-task-agent`, a sans line between the name and the mono kind and id.
See `tests/background_agents_test.py`.

### Stopping one task

A row's end is its stop: behind the additive `session-background-task-stop`
capability and the payload's `stoppable` (`_task_stop_ready`), the square
(`background-task-stop`, `stopSquareIcon`) arms the row (`armBackgroundTask`:
the `armed` tint, Keep focused like Cancel) and only its Stop sends `POST
/api/sessions/{sid}/background-tasks/{task_id}/stop` (`stopBackgroundTask`,
ignoring a double click's second press and a press within 350 ms of the
question); Keep or Escape takes it back first (`disarmBackgroundTask`).

The row's press is `background-task-main`, a button laid under the text so the
stop is its sibling, and the row's end stacks rest/confirm/stopping in one grid
cell (`.background-task-end`, `data-state`) so a press never moves the text: the
text column is never rewritten. The node (`SessionHub.stop_background_task`)
writes the driver's `stop_task_payload` (claude's `stop_task` control request,
probed on claude 2.1.312: the kill, a `stopped` notice and the shrunken set all
arrive BEFORE a success answer that it gives even for an unknown id) and judges
by the live set after the answer (`TASK_STOP_TIMEOUT`, one request per task);
the driver words the ending "Stopped by user" with `by_user`, and since a stop
wakes no model, `stop_task_result` ends a wait whose last task it was at once.
See the stop sections of `tests/background_task_ui_test.js` and
`exercise_claude_background_turn`.

### Stopping one foreground command

On claude 2.1.353 a foreground Bash command still running after about three
seconds gets a `task_started` with `task_type: local_bash`,
`is_backgrounded: false`, a task ID and the originating `tool_use_id`. The
driver keeps pending Bash calls in `shell_calls` and emits a replacement
`stoppable_calls` map when it can pair one with that handle. A task ending,
promotion to the background list or a tool result retires the handle. The
runner resolves only pending calls of this turn to their event numbers.
These travel beside the background list and never contribute to its count,
pause, cleanup or wake-up logic.

The [card's stop](conversation-view.md#stopping-a-command) uses the same
native `stop_task` request as the list. A probe against a loopback Messages
API with two concurrent commands saw the target's `killed` update,
`stopped` notification, control reply and error result, then the other
command's ordinary completion. The next model request included the CLI's
own notice naming the command and attributing the stop to the user or app.
The driver's prompt explains that a foreground stop came from the user
and asks the model to leave that command stopped. Puppy sends no steer
and starts no additional turn.

On codex 0.179.0 a loopback app-server probe with a live `commandExecution`
item confirmed that `command/exec/terminate` rejects its `processId`. That
request addresses client-created `command/exec` sessions. OpenCode's ACP
integration offers session cancellation only. Neither advertises these
handles. Puppy never infers an operating system process from command text.

### Ending a wait

Every end of a wait goes through `end_wait(reason)`: `_send_task_stops` writes
the driver's `stop_task_payload(..., by_user=False)` per live task (`wait_stop`,
done once every request is answered - the CLI reports a task's end before its
answer - or after `WAIT_STOP_TIMEOUT`), and `finish_wait` then writes ONE
`background_wait_stopped` row (`reason`; `_wait_ended`'s sentence; except for a
timeout `wait_seq`, `summary` and `waited`, so the console's
`endBackgroundWaitInto` folds it into the wait's own card, labelled Background
wait ended, warn only for `limit` and `engine did not continue`), closes stdin
and starts the exit clock (`exit_until`: `WAIT_EXIT_GRACE` 10 s, SIGINT,
`WAIT_EXIT_KILL` 5 s, SIGKILL; SIGINT at once when a task survived the stops).

The same clock follows any final result while the engine stays (an error result
with live tasks), and a turn timeout sends SIGINT, never a SIGKILL first, and is
never the label of an ended wait. The driver words Puppy's own stops "Stopped by
Puppy: …" with `by_puppy` (`puppy_stops`), which the console folds into the
call's card and never shows alone. Stop during the wait (`_interrupt_proc`)
sends the stops as the person's (`by_user`), waits for the live set to empty,
then closes stdin with SIGINT a second later; the answer so far becomes the
result after an `interrupted` row of the folding shape ("Stopped by user").

`kill` closes stdin and sends SIGINT at once. Queued prompts wait until the wait
ends. A resume after a killed task first reports it as stale and runs an empty
wake-up whose `result` precedes the prompt's replay, so the driver folds
pre-acknowledgement results instead of closing the turn (`/compact` is never
replayed; it acknowledges through `compact_boundary` or its replayed
`<local-command-stdout>`). An error result never waits, and spawned jobs follow
the same pause rule.

### Asking whether a wait is still needed

Background work can outlive its purpose. The runner asks the model whether
the session still needs to wait for it. Once a pause has
lasted `BACKGROUND_CHECK_AFTER` (120 s), or at once while `_prompt_waiting()` (a
runnable, unpaused queue row and no reorder lease), `background_check` in
`_run_turn` puts a side question through the driver's own
`side_question_payload` (`_background_check_question`: the live task ids and
descriptions, how long ago the turn ended, a KEEP given earlier in the pause and
a prompt waiting behind the wait; a task counts as needed only when its end
should wake the model or stopping it would leave work half done, never a server
kept for the user; KEEP or STOP, no history), under a `BACKGROUND_CHECK_PREFIX`
(`bgcheck-`) request id that never reaches the transcript or the user's thread.

A check that did not end the wait (KEEP, doubt, no answer, a failed write) is
put again `BACKGROUND_CHECK_AGAIN` (10 min) after it was asked, and at once when
a prompt joins the queue after a check asked with none waiting
(`bg_check_after`/`bg_check_prompted`/`bg_kept_at`, reset per pause). Every
prompt turn's system prompt ends with the driver's `background_guidance`
(claude's `BACKGROUND_GUIDANCE`, appended by the runner after the task guidance;
empty on the base driver, never on a tool turn), telling the model what a task
left running holds up, that it will be asked, and to stop servers, watchers and
waiters it no longer needs before answering.

Only a real answer (not synthetic, no refusal fallback) that
`_background_check_verdict` reads as exactly STOP, about the same pause with
every live task among those asked about, ends the wait through `end_wait` - a
normal completion, the queue moving on, the tasks stopped and a
`background_wait_stopped` row naming them - and only once no question of the
user's is pending; KEEP, an explanation, an error, no answer within
`BACKGROUND_CHECK_TIMEOUT` (withdrawn with `control_cancel_request`) or a
wake-up before the answer (withdrawn too; a late answer is ignored) keep
waiting.

While a check is out the user's Ask is not ready (`_bg_check_id`), and
`_bg_note` puts "asking … whether it is still needed" and "… still needs it" on
the status line.

### The limit

Every pause, whatever the check said, ends after the node's background task
limit - Settings → Timeouts' Maximum background task duration,
`timeouts.background_wait_seconds()` (24 hours by default, 0 unlimited),
captured per engine attempt like the turn timeout - and a pause never spends the
turn timeout: only the limit bounds it, and a wake-up adds the pause's length to
the turn's deadline. The limit is the optional exact `background_wait_limit`
meta record (`{format:1, seconds}`, absent = 86400) beside config.json's six
timeouts, never a config.json key, so adding it changed no node's config shape;
`puppy/timeouts.py` serves all seven through `/api/timeouts`, validates the
record at startup on both runtimes and in a backup and never repairs it, and the
console's `TIMEOUT_OPTIONAL_KEYS` keeps a backend from before it editable with
that row disabled.

Probe-pinned on claude 2.1.284 with haiku (a side question during a pause
answers the one word within ~4 s) and on 2.1.337 (stop_task then EOF: the tasks'
notices, the answer and an exit within a second; EOF then SIGINT: the tasks
ended and exit 0 at once); the fake CLI of `exercise_claude_background_turn` in
`tests/backend_test.py` behaves as 2.1.337 does (`ended()`, `stop_request`, its
SIGINT handler).
