# Spawned agents

Delegate engine runs: one prompt in, one answer out, with optional replies.

## How it works

Spawned agents are delegate engine runs: `puppy/spawn_exec.py` owns validation
(engine/model/effort/permission refused with the valid values, never silently
corrected), the generic driver run loop (reuses each driver's pinned
build_cmd/initial_stdin/parse_line contract; approval requests are auto-denied
with an explanation), the in-memory deadline-bounded job manager with its
turn-reaping sweeper, and the `POST/GET/PATCH/DELETE /api/spawn` routes
registered in `register_execution_api`.

The additive `spawn-exec` capability covers base execution;
`spawn-progress-limits` covers its live PATCH contract. Each job defaults to a
600-second sliding inactivity lease and an absolute 7200-second runtime from
creation, configurable per node through `timeout-settings`; zero removes either
deadline. Omitted limits use the executing node’s settings. See
[timeouts](timeouts.md). Renew only on positive normalized engine progress
(non-empty text/thinking, changed token/status telemetry, tool transitions, or
protocol progress), never raw stdout or an identical repeating status.

### Replies

An answer is normally the whole exchange, and a reply is optional (the agent
may, never must): the bridge's `reply` continues a finished agent's own
conversation as the job's next round. The job keeps the `native_id` its driver
reported and `run()` resumes it through the driver's ordinary resume path
(`first_turn` false, `native_session_id` set) - never a fresh conversation or a
replayed transcript. `_Manager.reply` refuses a running or replying job and one
with no conversation (`check_reply`), waits out the previous round's process
(`REPLY_SETTLE_S`, so the engine resumes a complete transcript), then re-checks
the job, its owner, the updater and capacity with no await before `next_round`
(limits counted from the round's start; answer, usage and errors reset) and the
new run.

`settle_reply` makes a poll, a wait and a resent reply meet the round a pending
reply begins. A finished job stays while its owner may still reply (`_kept`: its
turn active, or its lease renewed), and the controller renews finished replyable
handles too. Relayed replies are `POST /api/spawn/{id}/reply` behind the
additive `spawn-reply` capability, carrying the `round` the reply begins (that
round again answers it; any other is a 409): the handle moves to that round
before transmission, an earlier round's finished payload afterwards is a reply
that never arrived (`_settled_round`'s `reply_note`, never the old answer passed
off as the new one), and a 404 ends the conversation (`lost`, not replyable).

`reply_for_turn` refuses the whole call on anything this node can know first,
sends concurrently, names each agent it could not reach ahead of the answers
(`_rendered`'s `note`, kept by the bridge's shortening) and collects within
`REPLY_BUDGET_S`. Every round is its own ledger run
(`spawn:<id>:<created>#<round>`).

### The tools

`puppy/spawn_agent.py` is the turn-bound stdio MCP bridge
(targets/spawn/wait/reply/update_limits/cancel) with the editable
`system_prompt.spawn` policy; a bridge call blocks at most its budget (the
engine's per-call limit, see [calls that
wait](agent-bridges.md#calls-that-wait); `WAIT_MAX_S` 300 of waiting within
`LONGEST_CALL`), never past it. `spawn` looks for a quick answer for
`SPAWN_WAIT_S` (2) and hands back the ids; `wait` (`_collect`) watches every
named agent at once - local through `manager().wait`, relayed long-polled
`REMOTE_POLL_S` at a time (a node from before answers at 30) - and returns on
the first answer the turn has not had (`until` any, the default) or on the last
(`all`), when the user steers the turn (`hub._steers_pending()`: the engine
reads a steer only when the call returns), or at its limit, naming a cut
`wait_s` (`_cut_note`).

Each answer is given once per turn (`delivered_round` on the job or handle; a
wait over several names one given before as such, a wait on that id alone reads
it again), a reply still settling counts as the round it begins
(`_local_state`), and a running agent's line names its tool calls and
`last_tool`. Lease renewals go `RENEW_CHUNK` (16) ids a request, what an older
node accepts.

### When jobs end

Jobs die with their spawning turn, block that engine's CLI upgrade while
running, are refused while its updater runs, and stay outside snapshot coverage.
That death is synchronous: the runner awaits `spawn_exec.end_turn` in the turn's
finally block BEFORE the post-turn workspace barrier and the next queued prompt
(local jobs killed and relayed handles cancelled concurrently under
`END_TURN_GRACE_S`), `runner.shutdown()` runs `manager().shutdown()` after its
turns are down but while the backend channels are still open so relayed jobs are
told to stop rather than forgotten, and the 10 s sweeper is only the backstop.

Backend self-upgrade readiness counts `live_jobs()` (a running job or one still
tearing down) as busy, like a running turn.

### Relayed jobs

A relay handle is registered under a controller-chosen id (`job_id` in the POST,
behind the additive `spawn-client-job-ids` capability; the node's start is
idempotent for it and its poll/cancel routes wait behind an in-flight start)
before transmission, so an answer lost in flight yields an "unconfirmed" start
that still names its id; a node that answers 404 ends the job as `lost`, while
an unreachable node keeps the handle for retry (turn end, then the sweeper every
30 s, dropped only after the ownership lease has had time to lapse since
abandonment).

A bridge call that runs out of time names the turn's still-tracked job ids.
Never treat a node's own 404 as transient and never drop a handle before the
node acknowledged the cancel. A controller crash is covered by ownership leases
(additive `spawn-owner-lease`): a relayed start carries `lease_s`
(`REMOTE_LEASE_S`, 300 s), the node folds the lease into the job's deadline and
stops a lapsed job as `abandoned` (its own idle/hard limits take precedence),
any poll or PATCH renews it, and the controller's sweeper renews every live
handle whose turn is still active in one bulk `POST /api/spawn/renew` per node
every `LEASE_RENEW_INTERVAL_S` (nodes the ping marked offline are skipped - the
lease outlasts that backoff; `unknown` ids older than the start window settle as
lost).

A handle whose turn ended is deliberately not renewed, so the lease also ends
jobs on a node the cancel retry cannot reach. Turn-owned local jobs carry no
lease. A relayed verdict is kept on its handle (`final`) until the purge window
so a re-read needs no round trip; `cancel` resolves every id first, then cancels
concurrently and reports per job (an error only when every cancel failed).
`_Manager.start_job` re-checks `cli_upgrade.is_running` with no await before the
job counts as a blocker, and `engine_blockers` counts `live_jobs()` so a job
tearing down after its verdict still blocks the updater.

Bridge frames are UTF-8 JSON (`ensure_ascii=False`) with a 1 MiB request cap
sized for the largest prompt at six bytes per character; a combined result over
the 1 MiB response cap is re-rendered through `jobs_text(entries,
answer_limit=...)` with shrinking per-answer caps (`ANSWER_SHORTENING_STEPS`) so
every id and a "wait with this id alone" hint survive - never a generic size
error.

### Nodes and fleets

Cross-node spawns are controller-relayed over existing authenticated channels
(nodes never talk to each other), so backend-hosted sessions can spawn only
locally; a linked remote workspace supplies the default cwd on its provider
node. Parallel fan-out is a bridge-level expansion, never a wire change: spawn's
`count` (≤12) starts that many independent jobs (a remote fleet is N relayed
single starts, cancelled all-or-nothing and concurrently on a partial failure),
and its `agents` list (a mix of engines in one call) one entry per kind of
agent - `AGENT_FIELDS` node, engine, model, effort, permission_mode and count,
what an entry leaves out the call's own field, never `count` beside it, at most
`MAX_SPAWN_COUNT` runs in all - which `_start_agents` checks entry by entry
(resolving, `prepare_request`, capabilities, capacity) before starting any,
starts as relayed fleets and local jobs, cancels every start if one fails (the
error names the entry) and collects through the one `_collect`, `wait` takes
job-id lists and waits concurrently under one budget, `update_limits`/`cancel`
also take job-id lists, and `MAX_RUNNING_JOBS` caps each node.

Node references are display names (case/whitespace-insensitive) or the `#<id>`
`targets` shows; a name that fits more than one node is refused naming every
candidate, never a silent first match. `backends.node_name_conflict` /
`instance_name_conflict` keep the namespace clean: backend add/edit and the
instance-name setting refuse duplicates, the local instance name, the reserved
aliases (`RESERVED_NODE_NAMES`), and names starting with `#`.

### Changing limits

A live limit replacement remains turn-ownership checked, may set either value
only within 0–2147483647 seconds (zero is unlimited), and keeps max runtime
measured from job creation; the MCP guidance permits it only after explicit user
steering.

### The composer's wizard

The composer's "New spawn" @ row opens a sliding wizard (count → node → engine →
model → effort, single-choice parts skipped) that inserts the exact directive
`@Spawn <an agent|N agents> [on <node>] using <engine> [<model>] [at <effort>
effort]`; task wording comes from the surrounding request, with no required "to"
separator; `spawnMentionInsert`/`MENTION_TOKEN_RE` (whose spawn and new-task
model id is the one `MENTION_MODEL` rule: any run but space, quotes and
brackets, a bracket only as a pair closed inside the id, never ending on a
sentence's punctuation - never a list of the characters today's catalogs happen
to use) in `app.js` and the wording contract in `spawn_agent.TOOL_INSTRUCTIONS`
must stay in lockstep, and the row appears only behind the node's `spawn-exec`
capability.
