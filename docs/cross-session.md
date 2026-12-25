# Work across sessions

Referencing, reading, messaging and coordinating other conversations.

## How it works

Cross-session work is owned by `session_links.py` (references and the
controller-opened authenticated relay), `session_actions.py` (durable idempotent
inbox/outbox requests through the ordinary queue), and `session_coordination.py`
(finite dependency plans). `session_agent.py` exposes the same turn-bound MCP
bridge to every driver. Settings → System prompt → **Session guidance**
covers how agents use references, cite findings and coordinate work.
Changing this policy leaves the selection and access checks in place.
Node UUID/session-id references survive renames.
`session_aliases.py` owns optional exact-shape `session_alias.<CODE>` meta
reservations (`{format:1, ref}`), including the `all` selection.

Codes are four uppercase letters/digits, controller-local, allocated atomically
and never reused, even after deletion. Composer links are `@Session-NAME-CODE`;
the name is only a label. Resolve on the controller before the turn, through its
authenticated relay on a backend; refuse an ambiguous controller. Preserve UUID
mentions, snapshot coverage and strict registry validation. The shared Composer
filters session-name prefixes while typing `@Session-`, behind additive
`session-short-references`.

Never use display names or mutable backend ids as persisted references, let
backend nodes contact peers, or pass peer tokens through the relay. Register
both runtime surfaces behind additive `session-references`,
`session-communication`, and `session-coordination`. Referencing grants reading;
actions need explicit user intent.

### A session's own history

A turn always reads and searches its OWN conversation: `broker` takes `refs:
["this"]` or the session's own ref past the mentions' scope, `sessions` lists it
first marked `this`, `["all"]` never names it, and the composer's `@Session`
picker (`sessionMentionItems`) lists it first with a "this session · " hint so
the user can name it. It is never a destination: `session_actions.send` drops it
from a selection the mentions supplied (`implicit`) and refuses it named (`this`
or its ref), and a workflow step naming it is refused.

`read`'s `view: "turns"` (`session_links._turns`, off the loop, behind the
additive `session-turns-view` capability a controller checks before asking a
backend) pages a conversation in one row per prompt
with its turn's final answer from `prompt_index.read` (its answer seq and
outcome - `unfinished` while it runs, a steered prompt with none), texts cut at
`TURN_PROMPT_CHARS`/`TURN_ANSWER_CHARS` naming their length,
`TURNS_PAGE`/`TURNS_MAX` turns and `TURNS_BUDGET` characters a page;
`_turn_text` reads a failed result's `error`.

Both views page the same way (`_cursors`, `read_order`). `after_seq` and
`before_seq` bound a page and together are a range, neither message in it; a
turn belongs where its prompt is, and its answer is given though it came after
the range. `order` names the end a page is taken from, `oldest` or `newest`.
Without it one cursor says so itself - on from `after_seq`, back from
`before_seq` - and with none the turns start from the oldest and the messages
from the newest. Every page runs in time order, what does not fit is left out at
its far end, and `next_after_seq` or `next_before_seq` continues it with the
other arguments unchanged, both null at the end.

The answer names its `order`. A backend without `session-read-range` is asked in
the terms it knows (`_older_read`) and refused what it would read from the wrong
end; `dispatch` refuses an answer whose order is not the one asked for, which is
what a controller without it gives.

`TOOL_INSTRUCTIONS` explain how to page a long history and keep running
notes against compaction. The default Session guidance asks agents to check
findings against later turns and the work and cite the source links.
See the own-history section of `tests/session_links_test.py`,
`tests/composer_ui_test.js` and the console browser suite's
`--session-mention-only` lane.

### What the tools answer

What a turn's session tools answer is `session_links.for_agent`'s shape, applied
in `dispatch` alone - the console's `h_action`/catalog routes keep the full
records. `read` without `view` is the turns view (`read_view`: events only when
the call opens a message, by `around_seq` or a character `offset`), and `remote_call` names
the view it relays (a backend without `session-turns-view` is read by events
when none was named). Pages are bounded - `EVENTS_PAGE` 20, `EVENT_CHARS` 8000 a
message among others (a message read alone, limit 1, takes the whole
`EVENTS_BUDGET` 40000), `TURN_PROMPT_CHARS` 2000, `TURN_ANSWER_CHARS` 4000,
`TURNS_BUDGET` 40000 - and a long text is `excerpt`'s start and end around a
named gap, a turns row carrying `whole`, the events call that reads it entire.

### References and the selection

`refs` take a four-character ID, bare or in its `@Session-NAME-XXXX` mention
(`expand_refs`, `CODE_REF_RE`, resolved by `session_aliases.resolve` on the
controller in `broker`, steps of a `coordinate` too); `this`/`all` in any case,
or in the brackets and quotes of their notation (`"[all]"`, `_word`), stay those
words. `["all"]` is the user's selection: the mentions' sessions, kept across
turns until the user mentions others, and every other session only after
`@Session-All` or with nothing mentioned yet - `scoped(scope)` says which,
`selection_refs` expands it for read, search, send and workflow steps alike, and
never into the asking session.

A ref past the selection is `outside_selection`'s refusal, naming the selected
sessions' mentions, `["all"]`/no refs and `["this"]`, and the `@Session-All`
link only the user can type; the agent's `sessions` listing marks the selection
`selected` and states the boundary in `selection`. Never widen the boundary on
the agent's say-so. An unreachable node is named only where it costs coverage -
a read or search of every session, a ref not found (naming the nodes not
reached), the `sessions` listing - never beside sessions that answered, and
`unavailable` is left out when empty.

Agents read sessions without `id`, `node`, `bid`, `side_question`, `steering`
(and `turn_id` while idle); requests (`_request_view`) and workflows
(`_workflow_view`) newest first (`operate` sorts by `created_at` for both
paths), answers shared within `AGENT_ANSWERS_BUDGET` at most
`AGENT_ANSWER_CHARS` each with their ends kept, listings with `answer_chars` and
no answers. A request's stored answer (`turn_finished`) keeps the turn's LAST
messages within `ANSWER_LIMIT`, the earliest dropped first behind
`EARLIER_LEFT_OUT`, and a workflow hands a dependency its answer's `excerpt` -
never `text[:N]`, which would throw the conclusion away. See `agent_results` in
`tests/session_links_test.py`.

### Sending and waiting

`send` requires `action` - a task runs work elsewhere, so it is never the silent
default - and takes `wait_s` (0-25, checked before anything is sent, waited in
`broker` after the `durable_call` send through `session_actions.wait_for`);
`wait`/`cancel`/`workflow`/`cancel_workflow` name a record by Puppy's id or the
agent's own request_id, in `id` or `request_id` (`named`: the hash `request_id`
makes, salted `workflow:` for plans, so another session's key never reaches it);
`workflow` takes `wait_s`; `sessions` matches every word of its query; `read`'s
`around_seq` is turned by `broker` into an ordinary `after_seq` page of
`AROUND_PAGE` (9) with the message in the middle marked `hit` - a session's seqs
have no gaps (`MAX(seq)+1`), so any node, an older one too, answers it; and
`_events` words each event by kind (`event_text`: a tool call its tool and every
argument a line, a result its output with `(failed)`/`(interrupted)`, a turn's
end how it ended, ids, native ids, usage and timings left out of the rest) -
never a payload's JSON.

`_reads` gives one of its two places per calling session (`key` the source ref,
a task read its Main; relayed reads name none), and an agent's search excerpts
lose the console's `\x01`/`\x02` highlight marks (`_search_row`; `broker`'s
answer keeps them for the console's `<mark>`). See `agent_calls`.

### Searching the selected sessions

One call searches every selected session of a node in one pass over its index
(`search.query_sessions`) and answers with those that match, the best match
first: `session_offset`/`session_limit` (20 by default) page through the
sessions that match, `offset`/`limit` within each one's matches, and `matched`
says how many there are; `searched` equals `selected`. A node before v1.0.709
pages through the selected sessions in the order they were named instead, 20 at
a time, so `searched` is that page's size and a page may be empty. Following
`next_session_offset` until it is null covers everything on either. While a
node's index is still being built its answer carries a `note` saying so.

### Requests and workflows

Native side questions are used only when ready; queued questions and tasks use
the existing prompt-string queue. Steer/stop require the target's current turn
token. Client request ids are durable and idempotent; uncertain submissions
remain tracked. Cancellation targets only its own work. Finite workflows release
dependencies only on successful results and cannot target their originating
session or form waiting cycles. Preserve exact current meta record validation,
snapshot coverage/blocking, bounded waits and relays, character and search
pagination, source links, and named coverage gaps.

### The request sheet

The transcript's View request/View workflow card opens `modalSessionRequest`,
the Git sheet's shape: nothing until the read answers (the card's copy is as old
as the card), then the facts on the review column (`State` in the shared tones
from `SESSION_REQUEST_STATES`, `Kind` from the request's `action`, `Created`,
`Deadline` only while not `SESSION_REQUEST_DONE`, a workflow's `Name`) and the
targets on `.session-request-list` - the review sheets' list surface in the body
face, its rows in one `.srl-rows` block: the session's name (`.srl-name`,
closing the sheet and opening the session at its answer) with its backend, the
state word at the row's end, the answer or the error (bad tone) under it; a
workflow captions one list per step, headed by the step's request and state.

Stop remaining work shows only while work is left, behind a destructive confirm,
and takes its own line on a phone; a failed read keeps the last listing with its
reason in `.form-error`. See `tests/session_request_ui_test.js` and the console
browser suite's `--session-request-only` lane.
