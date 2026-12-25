# Current contract

Puppy supports the current installed state and API protocol 2. Existing databases,
config, backup archives, browser catalogs, and client storage must already match
their current shapes. Fresh installations initialize those shapes; startup and
restore never convert an outdated format.

## Installing this change

Update the controller and every backend together from the reviewed release.
Protocol 0/1 peers are rejected, including peers that omit or stringify their
protocol number. Capabilities still describe available services and engine
features, and HTTP polling still handles a disconnected state stream.

The protocol 1 signed updater rejects protocol 2 artifacts. This boundary requires
installing the new backend package through the node's normal local installation
procedure (or updating its checkout), then restarting it with the current
controller. Subsequent compatible releases retain the signed updater and its
health-checked rollback. The cleanup does not change live files or deploy services.

Before applying, verify each node's persisted state against the current contract.
If a value is outdated, stop the affected service and manually repair it first;
do not add a conversion path to startup. A node running the latest release can
still contain a value written before that release.

## Durable state

- `session_context_window.<id>` is absent for the engine default. Otherwise
  it contains exactly `{"format":1,"tokens":N}` for an existing session and
  a positive integer up to 2,147,483,647. Startup and restore validate the
  record through `db.require_current_schema`. Session deletion removes it.
  A queued window change has kind `config` and exactly three string fields,
  `engine`, `window_model` and `context_window`. The last is a canonical
  decimal token count, with `"0"` for reset.
- `session_queue.<id>` records contain exactly `queue`, `held`, and `paused` lists.
  Prompts are nonempty strings; structured items contain exactly `kind`, `fields`,
  and their matching `key`. Engine switches contain all captured target choices,
  configuration rows name their validating engine, and tool rows name their
  engine and action. Paused indexes are unique, sorted, and point to queue prompts.
  Empty records are absent. Startup and backup validation reject invalid records
  without dropping work. Restart still parks valid queued work as held.
- `data/browser/shared/state.json` contains exactly `v`, `serial`, `cookies`, and
  `storage`. Version is integer 1; serial is a nonnegative integer. Cookie records
  contain canonical cookies and float `seen` timestamps; storage records contain
  string maps under `items` and float `ts` timestamps. Invalid files make shared
  storage unavailable and remain untouched until repaired. Normal expiry, merge,
  size limits, and retry after a failed save remain active.
- Browser catalogs accept `agent` and `user` origins. The retired `legacy`
  singleton origin is rejected. Closed-browser storage cleanup remains crash
  recovery, and closed IDs still retain their reuse protection.
- Tasks retain their durable relationships and isolated copies. The feature's
  detach-for-rollback command and rollback-only instructions are removed.
- `system-prompt-mcp-v1` extends `GET /api/system-prompt` with `engines`,
  `sessions`, `files` and their `_default` texts. PATCH accepts those three
  policies and preserves omitted fields. The console hides them on older
  nodes. The optional `engines_guidance`, `session_guidance` and
  `files_guidance` meta records follow the same exact `{format: 1, text}`
  contract as `preview_guidance`. Absence selects the default. See
  [editable guidance](agent-bridges.md#editable-guidance).
- `config.system_prompt` contains exactly `custom`, `remote_workspace`,
  `browser`, `terminal`, `vnc`, `spawn`, and `tasks`. A `config.json` written
  before the remote-screen policy must have `system_prompt.vnc` added by hand
  before that node starts - any string, or Puppy's `DEFAULT_VNC_SYSTEM_PROMPT` -
  and one written before the task tools `system_prompt.tasks` - any string, or
  Puppy's `DEFAULT_TASKS_SYSTEM_PROMPT` - every runtime, headless nodes
  included. Startup and backup validation reject an earlier shape instead of
  filling it in, and a backup archive exported before either change is refused
  for the same reason.
- `session_task_auto_apply.<sid>` records are optional exact `{format: 1,
  armed_at, rounds, resolving}` rows (`rounds` 0 to 8) belonging to an
  existing task; absent means Apply to Main when done is off, so existing
  databases need no preparation. See [Tasks](session-tasks.md).
- `config.timers` contains exactly `cli_release_minutes`,
  `model_catalog_minutes`, `cli_status_minutes`, `git_check_minutes`,
  `remote_session_seconds`, `remote_engine_seconds` and
  `completion_sync_seconds`. A `config.json` written before the Git repository
  check must have `"git_check_minutes": 15` (1 to 10080) added to `timers` by
  hand before that node starts; startup and backup validation reject the
  six-field shape, and an archive exported before this change is refused.
  See [Git repositories](session-git.md).
- `config.titles` contains exactly `enabled`, `backend`, `engine`, `model`,
  `effort` and `prompt`. A `config.json` written before generated session
  titles must have the section added by hand before that node starts - every
  runtime, headless nodes included; startup and backup validation reject a
  config without it, and an archive exported before this change is refused.
  `session_title.<sid>` records are exact `{format: 1, state, text,
  placeholder, requested_at}` rows belonging to existing sessions. See
  [Session titles](session-titles.md).
- `token_usage.<YYYY-MM-DD>` records are exact `{format: 2, rows}` days of the
  token ledger: each row `[ref, at, session, source, engine, model, input,
  output, cache_read, cache_write, reasoning]`, ordered by time, ref and
  model, inside its UTC day. Startup and backup validation reject any other
  shape. Existing ledgers require manual preparation for format 2 before
  upgrade; older ledger formats in snapshot archives are also refused. A new
  node has no records. See [Token usage](token-usage.md).
- `quota_history.<provider>.<bucket>.<account key>` records are exact
  `{format: 1, runs}` traces of a weekly allowance: each run `[first_at,
  last_at, used_percent, resets_at]` in whole seconds and percent, in order,
  `resets_at` null when unknown. Startup and backup validation reject any other
  shape. They need no preparation: a node has none until its first reading.
  `usage_monitor.history` carries them, additive under
  `account-quota-history-v1`. See [Shared usage](shared-usage.md).
- Scheduled prompts are meta records only, so no `config.json` changes. On the
  controller, `schedule.<id>` is the exact settings-and-timing record and
  `schedule_runs.<id>` the exact bounded run history; on every node,
  `session_schedule.<sid>` is the exact `{format: 1, schedule, name, run}`
  mark of a session a schedule started, deleted with its session. All are
  optional - absent means no schedules - so existing databases need no
  preparation. See [Scheduled prompts](schedules.md).

## Runtime APIs and console

- `/api/ws/updates` answers a text message `{"type":"ping"}` with
  `{"type":"pong"}` on both runtimes. A node that does not is only connected to
  again after a sleep; nothing is negotiated.
- Both runtimes advertise `session-context-window-v1` for
  `GET` and `PUT /api/sessions/{sid}/context-window`. The engine field
  `supports_context_window` permits a check. Only a fresh GET can offer
  a window. The optional `default_tokens` and corresponding
  `default_usable_tokens` or `default_compact_at` are live display values.
  The session's `context_window` is the configured size or zero.
  The result event's field of the same name remains the engine's own
  reading. See the [backend API](../backend/README.md#session-tools).
- Terminal and browser viewers always use identified instances. Anonymous
  `/api/ws/term` and singleton `/api/ws/browser` routes are removed. Terminal
  creation uses `command`; the anonymous route's `cmd` alias is rejected.
  Behind `terminal-engine-cli`, `engine` in its place runs that engine's own
  interactive CLI in the node's scratch home for it, and instances carry the
  additive `engine` field.
- Durable completion records drive notifications. Browser-reported completion
  `/api/notify/fire` and its deduplication cache are removed.
- Both runtimes advertise `engine-inspection-v1` for the turn-bound
  `puppy_engines` tools. A supporting controller adds `engines=1` to its
  session-links WebSocket on capable backends. Only then can that channel
  carry `engines.list_engines` and `engines.status` in the existing relay
  envelope. Inspection reads the published state, with no new HTTP route,
  persisted record or change to the stream. See
  [engine checks](shared-usage.md#engine-checks-by-agents).
- Engine notices are additive session-socket messages: `engine_notice` carries
  `{engine, notice:{text,tone,resets_at?}}`, while `rate_limit` keeps native
  `info` and adds a readable `notice` or explicit null for a quiet sample.
  There is no durable-shape change. Older nodes' raw statuses get a general
  usage update in the console. See [Engine messages](engine-messages.md).
- Session payloads add `model_substitute`, either null or
  `{requested, served, baseline, note}`, for another model serving the request.
  This state is in memory and clears on backend restart; `model_switch` and
  `model_substituted` info events remain in the transcript. No protocol,
  database or snapshot shape changes are required. See
  [Model substitutions](engine-messages.md#model-substitutions).
- A `tool_result` can carry `interrupted: true` alongside `is_error: true`
  when the runner or startup/restore recovery closes a call whose result was
  never recorded. Its content names the interruption and unknown outcome;
  recovery never reruns a call or replaces existing events. This additive
  event field changes no database schema, snapshot format or protocol version.
- A `tool_result` can carry `images: [{id, type, size}]` naming the pictures a
  tool gave the model. The node stores each one beside the session's uploads
  under a `t`-prefixed upload id (`t<13 digits>-<10 hex>`) and serves it through
  the existing `GET /api/sessions/{sid}/upload/{id}` preview route; the event
  never carries the bytes. Those directories are never orphan-swept and go with
  the session's storage and its backups. Older events have no `images` and keep
  their `[image]` text. This additive field changes no database schema,
  snapshot format, capability or protocol version.
- `session-tool-image-files` adds GET/HEAD
  `/api/sessions/{sid}/tool-image/{seq}` for a successful recorded native
  `imageView`, `image_view` or `view_image` result. Its matching call owns the
  path; no caller-supplied path is accepted. The original file must still be a
  readable, regular non-symlink raster image within the tool-image byte limit; a
  drive that does not answer is 503, which retires no preview.
  File and upload previews use `private, no-store`. Consoles check visible
  previews periodically and on viewer opening, retiring missing images from
  every entry point. No event, database or snapshot shape changes.
- `upload-originals` adds GET `/api/sessions/{sid}/upload/{id}/original` and the
  optional `X-Puppy-Original` upload header, with which a marked copy names the
  upload it was drawn on. The node notes it as a private file beside the copy
  (`o<upload id>`, holding one upload id), keeps that picture for as long as the
  copy, and answers with its `upload_id`, `path`, `name`, `size` and
  `content_type`, or `null`; the preview route serves it. The note goes with its
  copy, travels with a task's adopted attachments and in backups, and is read
  exactly or refused, never repaired. A node without the capability ignores the
  header. No event, database or snapshot shape changes.
- `session-previews` adds GET `/api/sessions/{sid}/previews` (the session's
  previews with their secret tokens), DELETE `/api/sessions/{sid}/previews/{id}`
  and GET/HEAD `/api/previews/{token}/{path}`, which serves a preview's file
  sandboxed (`Content-Security-Policy: sandbox ...; frame-ancestors 'self'`,
  `nosniff`, `no-referrer`, `Access-Control-Allow-Origin: *`, ETag, gzip) behind
  the node's own authentication for a controller to relay at its public
  `/preview/<backend>/<token>/` route. The turn-bound `puppy_preview` bridge
  records previews in the exact `session_previews.<sid>` meta record and sends
  the session's sockets an ephemeral `preview_activity` event (`preview_id`,
  `event`, optional `closed` and `name`). The preview policy is the optional
  exact `preview_guidance` meta record, carried in the system prompt payload as
  `previews`/`previews_default`. No config.json shape changes. See
  [Previews](previews.md).
- `session-shared-files` adds GET `/api/sessions/{sid}/files` (the session's
  shares, newest first) and GET/HEAD `/api/sessions/{sid}/files/{id}` for one
  file an agent shared through the turn-bound `puppy_files` bridge, served only
  as an `application/octet-stream` attachment with `nosniff`, a sandboxing
  content policy and `private, no-store`. A share is an `f<32 hex>` one-file
  directory beside the session's uploads, never orphan-swept, deleted with the
  session and carried in its backups. A controller streams a backend's share
  and imposes the download headers itself. No database or snapshot shape
  changes. See [Shared files](shared-files.md).
- `shared-files-manage` adds POST `/api/sessions/{sid}/files/delete` (`{ids}`:
  one to 2000 different share ids; answers `removed`, `missing` and `failed`
  beside the fresh list), GET `/api/shared-files` (every session holding shares,
  the most bytes first) and `total`, `bytes` and `limit_bytes` in the session's
  list. A deletion sends the session's sockets an ephemeral
  `shared_files_changed` event with the `removed` ids. No database, config or
  snapshot shape changes.
- Session reordering requires both starting-order and pin-cohort compare tokens.
  `session-order-recency` adds durable `order_at` timestamps for merging the
  sidebar across backends below all pins, and an optional `expected_recency`
  compare token for activity that leaves the node's ID order unchanged.
- Session payloads add `cwd_available` (`null` until checked, then boolean).
  Each node checks its execution directories off the event loop, wakes on
  relevant filesystem events where available, and rechecks every 15 seconds.
  Missing or inaccessible directories turn the sidebar location red; recovery
  restores the normal color through the existing sessions state topic. Linked
  workspaces report the private execution copy. No new capability, route,
  persisted shape or protocol version; an omitted field remains unknown.
  A directory on a drive that has not answered for ten seconds is `false`, and
  `agent_notes` beside it is what the same check last saw there. Routes that need
  such a directory answer 409 with the reason instead of waiting. See
  [drives that stop answering](silent-drives.md).
- Session payloads add `agent_note_sizes`, the size in bytes of each file
  `agent_notes` names, from that same check: a file edited in place is measured
  at its next look, within 15 seconds. The size over which the console marks
  one red is the controller's alone: `agent_notes_limit_kb` in `GET` and `PATCH
  /api/settings` and in `/api/state`, and the `agent_notes` state topic
  (`limit_kb`). It is kept in the optional exact `agent_notes_limit` meta record
  (`{"format":1,"kb":N}`, 1 to 10240 KB of 1024 bytes), absent while it is off;
  startup and a restored backup refuse any other shape. No `config.json` key,
  new capability or protocol version.
- Remote spawned jobs always use controller-chosen IDs and ownership leases.
  Use `idle_timeout_s` and `max_runtime_s`; the old `timeout_s` field is rejected.
  With `timeout-settings`, omitted limits use the executing node's settings;
  zero removes a deadline and positive limits may exceed two hours. Older
  peers retain their advertised spawn contract. Ownership leases still apply.
- `spawn-reply` adds `POST /api/spawn/{job_id}/reply` (`{message, round,
  wait_s}`) for a relayed agent that has finished: its next round resumes the
  agent's own engine conversation with one more message. `round` names the
  round the reply begins, so a resend after a lost answer finds that round
  instead of starting another; any other round is refused with 409, and a
  turn-owned or unknown job answers 404. Job payloads add `round` and, once
  finished, `replyable`. A finished leased job stays available while its lease
  is renewed (`POST /api/spawn/renew` renews finished jobs too, still listed
  under `finished`). A poll or a resent reply that arrives while a reply waits
  for the previous run's process to exit is answered with the round that reply
  begins. Replying is optional; nothing changes for a controller that never
  replies, and a node without the capability is never sent one.
- A job route's `wait_s` (`GET /api/spawn/{job_id}?wait_s=`, a start's or a
  reply's) is honoured up to 300 seconds, where it was 30; a controller
  long-polls a relayed job at most a minute at a time, so a node that still
  answers at 30 is simply asked again. Running payloads add `last_tool`, the
  name of the job's latest tool call, beside `tool_calls`. No new capability,
  persisted shape or protocol version.
- Upgrade readiness and backend availability come from their current owners;
  missing fields are not inferred from session lists or browser polls.
- The console requires shared drafts, upload IDs, engine defaults, complete
  system-prompt settings including the remote-screen policy, current queued
  choices, and task configuration, attachments, conflict resolution, and
  conversation folding. Search jumps use the forward event cursor. Session
  elapsed time requires server timing fields.
- `session-draft-presence` adds expiring, anonymous typing hints to the existing
  session socket and optional revision comparisons for shared-draft writes.
  Conflicts retain the local editor and its existing journal until reviewed;
  no draft, config, database or backup format changes are needed. A draft
  write's optional `caret` is relayed on the accepted frame, never stored, so
  consoles that are not editing can follow the writer's caret.
- Internal browser bridge aliases and the obsolete engines-response `user`
  alias are removed.
- `session-loops` adds `POST /api/sessions/{sid}/loop` with `{text, iterations}`:
  a nonempty prompt of at most 262,144 characters and an integer from 1 to 100.
  Both runtimes accept all iterations in one synchronous batch, preserving
  earlier queue entries and the engine-upgrade guard. An idle, empty session
  starts one immediately; the rest are ordinary prompt strings in the existing
  durable queue. The response is `{queued, iterations}`, with `queued` true
  when the batch joined existing work. Drafts are untouched. No persisted
  format, migration, scheduler or mandatory capability changes are needed.
- `session-loop-config` adds an optional `configurations` array to `/loop`,
  exactly one `{engine, model, effort}` object per iteration. Both runtimes
  refresh the selected catalogs, then validate the whole batch and every
  engine-upgrade guard before any mutation. Settings use existing ordered
  engine/config rows before prompt strings, preserving native context within
  an engine and the normal handoff across engines. Permission defaults and
  Fast resets follow the switch contract; the final settings remain in force.
  Omitting the array preserves basic loops; null and incomplete rows are
  refused. No persisted format or mandatory capability changes are needed.
- Final turn completion refuses new steering and side questions, while
  already-sent steering may acknowledge for up to two seconds afterward.
  Native refusals and unconfirmed handoffs remain distinct in their error
  wording. Steering and side-question reply deadlines are independent;
  background pauses continue accepting side questions, except for the few
  seconds Puppy's own check on that background work is out (readiness is
  false meanwhile). This changes no stored format or wire capability.
- The session tools read and search the asking session's own history:
  `refs: ["this"]` or its own reference pass the mentions' scope, `sessions`
  lists it first marked `this`, and `["all"]` never includes it.
  A session is never sent requests or workflow steps by itself; a send reusing
  mentions that name it goes to the others. `read` accepts `view: "turns"`
  (`limit` up to 50 turns): one row per prompt with that turn's
  final answer and outcome, texts cut at a stated length.
  A controller asks a backend for it only behind the additive
  `session-turns-view` capability. No stored format changes.
- `read` takes `order` (`oldest` or `newest`) and `after_seq`, `before_seq` or
  both as a range, in either view, and answers with the `order` it read in,
  `next_after_seq` and `next_before_seq` (the one that continues the page, or
  both null). The additive `session-read-range` capability names it: a backend
  without it is asked for one cursor and the turns from the oldest, and anything
  else is refused with its name. No stored format changes.
- Since v1.0.657 a `read` without `view` is the turns view unless it opens a
  message (`around_seq`, a character `offset`), and the
  controller names the view it relays: a backend without
  `session-turns-view` is read by events when the call named none. Pages are
  bounded (`EVENTS_PAGE`, `EVENT_CHARS`, `EVENTS_BUDGET`; `TURN_PROMPT_CHARS`,
  `TURN_ANSWER_CHARS`, `TURNS_BUDGET`) and a long text keeps its start and
  end (`excerpt`) with the events-view call that reads it whole. `refs` take
  a four-character ID or a mention, resolved on the controller
  (`expand_refs`). What an agent's tool returns is `for_agent`'s shape -
  sessions without their channel states, requests and workflows newest first
  with bounded answers, listings without answers - while the console's routes
  keep the full records. A request's stored answer keeps the end of the turn
  that gave it. No stored format or wire capability changes.
- Since v1.0.658 a tool call's `["all"]` is the user's selection: the
  sessions their mentions named, kept across turns until they mention others,
  and every other session only after `@Session-All` or with nothing
  mentioned yet (`selection_refs`, for read, search, send and workflow steps
  alike). A ref outside the selection is refused naming the selected
  sessions' mentions and the `@Session-All` link (`outside_selection`); the
  agent's `sessions` listing marks them `selected` and says so in
  `selection`. `"[all]"` and `"[this]"`, the notation's spelling, read as
  those words. No stored format or wire capability changes.
- Since v1.0.665 a controller relays a request carrying `X-Puppy-Operation`
  with a six-hour backstop (`PROXY_OPERATION_TIMEOUT`) instead of the ordinary
  60 seconds, so a node still working on a long operation is no longer cut
  off and marked offline; the operation's own Cancel is relayed as before.
  No stored format or wire capability changes.
- Since v1.0.664 prompt recall also walks the questions put with Ask:
  `session-prompt-history-asks` lets `GET /api/sessions/{sid}/events` take
  `kind=side_question` beside `kind=user` (repeated `kind` parameters, one
  page in transcript order, the filter before the limit; any other kind is
  `400`). The console sends both kinds only to a node that advertises it and
  recalls a `side_question` event's `question`; an older node is asked for
  prompts alone. No stored format changes.
- Since v1.0.663 agents show what they build through previews
  (`session-previews`, above) instead of web servers of their own on the
  network.
- Since v1.0.709 a node answers the session tools' `search` for all the
  sessions it is asked about at once: `results` are those with a match, best
  first, `session_offset` and `session_limit` page through these, `searched`
  equals `selected`, the additive `matched` counts them, and an additive `note`
  says that the node's index is still being built. An older node pages through
  the sessions in the order given, and `next_session_offset` followed until null
  covers both. The search index has a new shape and builds itself again once.
- Since v1.0.662 the agent's session `search` results carry excerpts without
  the console's `\u0001`/`\u0002` highlight marks (`session_links.for_agent`;
  the console's own search keeps them for `<mark>`), and the Codex driver no
  longer repeats the bridges' built-in instructions in each turn's prompt.
  The editable policies travel separately. Codex
  0.172.0 shows every MCP server's instructions to its model, whole, as the
  description of that server's tool namespace (probed through `exec` and
  `app-server` against a loopback stand-in API). No route, stored format or
  capability changes.
- Since v1.0.661 the session tools' `send` requires `action` (no default
  task) and takes `wait_s` (0-25, waited after the durable send); `wait`,
  `cancel`, `workflow` and `cancel_workflow` take the agent's own
  `request_id`, in `id` or `request_id` (`session_actions.named`), and
  `workflow` takes `wait_s`; `sessions` matches every word of its query;
  `read` takes `around_seq`, which the controller turns into an ordinary
  events page with that message in the middle (marked `hit`), so any node
  answers it; and the agent's events view words each event by its kind
  (`session_links.event_text`) instead of a payload's JSON. Reads take one
  of the two read places per calling session. Bridge-local: no route,
  stored format or capability changes.
- Since v1.0.660 a Claude Code turn's `--mcp-config` carries
  `"alwaysLoad": true` for each Puppy bridge whose tools the session called
  or looked up within its last 5000 events, or that the prompt names with a
  composer mention (`tool_loading.mark`, for drivers with `defers_mcp_tools`),
  so those tools are sent in full instead of waiting behind the CLI's tool
  search. Other engines load every MCP tool already and are not marked. No
  route, stored format or capability changes.
- Since v1.0.659 the terminal bridge's `type` takes an optional `enter`
  (Enter after the text, in one write) and `type`/`press` answer the output
  sequence their input was written at. `wait_for` without `after_sequence`
  looks after the last input an agent sent to that terminal (everything
  retained when there is none), never on the line the terminal echoes an
  agent's input on, reads the whole searched output as stripped text at most
  every 50 ms, and its answer names where it looked and when the text stood
  only on that echo. Bridge-local; no route, stored format or capability
  changes.
- A session's `background_tasks` rows (snapshot and live) carry three optional
  additive fields: `tool_use_id`, the call the engine said started the task;
  `call_seq`, that call's event in the transcript when this turn wrote it; and
  `started_at`, that call's stamp in the node's clock, else when the turn
  first heard of the task. The console's task list lands on `call_seq` and
  times rows from `started_at`; rows without them are still listed. The
  persisted `background_wait` row's `tasks` may carry `tool_use_id`. No
  capability, route or stored format changes.
- An agent's `background_tasks` row (claude's `local_agent`, `remote_agent`
  and `in_process_teammate` tasks, or any task whose call or messages name a
  model) carries three more optional additive fields: `engine`, the driver's
  key; `model`, the model the agent's own messages answer on (their
  `agent_id` and `parent_tool_use_id`, claude 2.1.336), else the one its
  Agent call named; and `effort`, the one its call named, replaced by the
  effort Claude Code records on the agent's messages in its own transcript
  (`<config>/projects/<project>/<conversation>/subagents/agent-<id>.jsonl`),
  which the runner reads through `places` a few times over the first minutes
  of the task until it is there (`Driver.reads_task_effort`,
  `background_task_effort`). Nothing is written or kept past the turn; the
  persisted `background_wait` row's `tasks` may carry `engine`, `model` and the
  call's `effort`.
  No capability, route or stored format changes.
- A search runs for at most 8 seconds and a few run at a time. `GET /api/search`
  answers `503 {error}` with `Retry-After` for one that was stopped or found no
  place, where it used to keep its caller waiting, and the session tools' `search`
  names the refused references under `unavailable`. Bare words of one or two
  Latin letters or digits match whole words rather than prefixes. `search` and
  `read` results keep their shape; no capability, stored shape or index format
  changes. See [worker threads](worker-pools.md).
- `POST /api/sessions/{sid}/background-tasks/{task_id}/stop` (both runtimes,
  additive `session-background-task-stop` capability) stops one task of the
  running turn's live set through the driver's control channel (claude's
  `stop_task`), waiting up to 15 s for the engine's answer: `200 {ok, task_id}`
  once the task has left the live set, else `409 {error}` (not running, the
  turn cannot take a stop, the engine refused or kept it running, no answer,
  the turn ended). Two requests for one task share one engine request. The
  live `background_tasks` payload adds `stoppable` (the turn can take a stop);
  consoles offer one only behind both. The persisted `task` row of a task the
  person stopped adds `by_user: true` with the text "Stopped by user: …", and
  stopping the last task an answered turn waits on ends the wait at once with
  a `background_wait_stopped` row. No stored format changes.
- `POST /api/sessions/{sid}/tool-calls/{seq}/stop` on both runtimes
  (additive `session-tool-call-stop`) accepts the positive event number of
  a live foreground command. The optional `stoppable_calls` array on the
  `background_tasks` snapshot and replacements lists those numbers. Absence
  clears the set. Only the server resolves a number to a native task ID.
  Concurrent stops share one request. A matching stopped notice and a
  successful engine reply within the existing 15 s timeout give
  `200 {ok, call_seq}`. A stale, unsupported, refused or unconfirmed stop
  gives `409 {error}`. The existing `task` notice with `by_user` records
  the stop. No new persisted fields.
- A wait the node ends (the background task limit, a STOP from its check, an
  engine that never continued, the person's Stop) ends its tasks with the
  same `stop_task` per task before closing stdin: since claude 2.1.288
  (probed on 2.1.337) stdin EOF leaves live tasks running. Their `task` rows
  add `by_puppy: true` ("Stopped by Puppy: …") for the node's own stops. The
  `background_wait_stopped` row adds `reason` (`limit`, `not needed`,
  `timeout`, `engine did not continue`, `stopped by user`) and, except for
  `timeout`, `wait_seq` (its `background_wait` row's seq), `summary` and
  `waited`; the person's Stop of a wait ends it with an `interrupted` row of
  the same shape. Consoles fold such a row into the wait's own card; older
  rows without `wait_seq` read as before. An engine still running 10 s after
  a wait ended, or owning a task after any final result, gets SIGINT and,
  5 s later, SIGKILL; a turn timeout sends SIGINT before any SIGKILL and
  says "Turn timeout after Ns - stopped". All additive; no stored format
  changes.

This cleanup preserves transaction rollback, interrupted-operation recovery,
offline retry, historical transcript rendering, and external engine/Chromium
capability handling. Those remain part of normal operation.

A question the engine asks the person is the ordinary approval with two
additive fields: the claude driver marks an `AskUserQuestion` permission
request `kind: "question"` and carries `questions` (the rows `puppy/questions.py`
read from the tool's input, each with its `index`, `key` - the engine's own
question text - `question`, `header`, `description`, `kind`, `multi` and
`options`) and `question_title`; `approval_request` and the attach snapshot's
`pending_approval` carry them alike. The console's `approval_response` may
add `answers`, a map from row index to a label, a list of labels or the
person's text; the driver keys it by question text into the allow's
`updatedInput.answers`, an empty map is a deliberate skip, and a reply
without one is the plain allow. No persisted shape or capability changes.

Scratch promotion is additive `workspace-move`: both execution runtimes serve
`POST /api/sessions/{sid}/workspace/move` with `{destination: string}` and
return `{ok: true, session}`. See the [backend contract](../backend/README.md).
No persisted shape changes: the existing session changes from `temporary` to
`directory`; the transcript records a `workspace_move` info event.

Project moves are additive `project-move`: the same route takes an ordinary
`directory` session and answers `{ok: true, session, moved, retained}`. On such
nodes the body may add an `expected_cwd` string for either kind of session,
naming the folder the request was made about; a folder that has moved since is
refused with 409, and any other key is still a 400. `moved` holds the ids of
every session that followed the folder, `retained` the original's path when a
cross-filesystem copy could not remove it completely, otherwise empty. Every
directory session on the node working in the folder or below it follows in one
transaction with its native context cleared and a `workspace_move` info event.
A console shows **Move project** only for nodes that advertise this; the scratch
contract above is unchanged. No persisted shape changes.

The sidebar's Git mark is additive `session-git`: every session payload carries
`git` (`null` until the node has looked, then a `repo`/`checked_at` record, with
`error` when the directory could not be read; a repository also carries the
additive `changes` and `unpushed` counts - beside them the additive rundown
an orange mark's tooltip reads, `branch` (`null` with `HEAD` detached) and
the `staged`/`unstaged`/`untracked`/`conflicts` kinds that add up to
`changes` - or `null` for both counts with `error` and no rundown when `git`
would not read its state), both execution runtimes serve
`POST /api/sessions/{sid}/git/refresh`, and the node's `git_check_minutes` timer
rides the existing `timer-settings` payload. The node re-checks a directory
when a prompt finishes in it (never a task's), when a task's changes are
applied to it, and when its agent notes are written. A console reads a node
without the capability as before: no mark, and its six timers still editable;
a node from before the counts answers a repository without them, which is a
plain repository, never the warn tone, and one from before the rundown
answers counts alone, whose tooltip says only what it knows. Nothing is
persisted beyond the timer value; nothing changes a backup shape except that
timer, and no availability verdict moves.

The sheet behind a repository's mark is additive `session-git-detail`: both
execution runtimes serve `GET /api/sessions/{sid}/git`, one more inspection
of the directory that answers the fresh `git` record (the cache and the
published mark move with it), the work tree's `root`, and the `detail` behind
the counts - `head`, `upstream` with `ahead`/`behind`, `remotes`, the first
500 `paths` (`kind`, git's two-column `code`, `path`, a rename's `from`) and
the first 200 `commits` (`hash`, `subject`, `author`, `at`), with
`more_paths`/`more_commits` counting what the bounds cut; `root` and
`detail` are `null` outside a repository, `detail` alone when `git` refused.
A console makes a repository's mark a button that opens the sheet only for
nodes that advertise this; on every other node the mark stays the labelled
image it was. Nothing is persisted, nothing enters the cache or a payload
beyond the record, and no backup shape changes.

Generated session titles are additive `session-titles`: both execution
runtimes accept `auto_title` on session and task creation, carry the additive
`auto_title` record (`null`, or `{state, requested_at}` - never the message)
on every session payload, serve `GET`/`POST /api/sessions/{sid}/title` to
read a request's text and settle it with a `name` or an `error`, and serve
`POST /api/titles/jobs`, one spawn job of the chosen engine in an empty
private directory that the spawn job routes then poll and cancel. The
controller alone owns the settings (`GET`/`PUT /api/titles`, `POST
/api/titles/toggle`, the cancellable `POST /api/titles/test`), publishes their
public state on `/api/state` and the `titles` stream topic, consumes requests
from its own sessions and from every sessions payload a backend answers with,
and raises a failed title as a `toast` frame on the updates stream. A console
offers the creation dialogs' choice only for nodes that advertise this; a
node without it names a session from its first line as before. The `titles`
config section is a persisted-shape change (above); nothing else changes a
backup shape.

Scheduled prompts' run marks are additive `session-schedule-runs`: both
execution runtimes accept an optional `schedule` object (`{id, name, run}`)
on `POST /api/sessions`, keep it as the session's `session_schedule.<sid>`
record and carry it on every session payload as the additive `schedule`
(`{id, name, run, waiting}`, `waiting` true while the run waits for an
approval), re-sending the session list when that changes. The controller
alone owns the schedules (`/api/schedules`, its routes in [Scheduled
prompts](schedules.md)), publishes them on `/api/state` and the `schedules`
stream topic, starts runs through the ordinary session routes, and never
schedules a run on a node without this marker. Every session payload's
`schedule` is absent for sessions no schedule started.

The sheet's History is additive `session-git-log`: both execution runtimes
serve `GET /api/sessions/{sid}/git/log?skip=N&limit=M`, one page of the
short log of everything on `HEAD` - `{ok, total, skip, commits: [{hash,
subject, author, at}], more}`, newest first, `limit` 1 to 100 (the default)
and `skip` from 0, anything else `400`, git's refusal `409` with its reason,
an unborn branch a `total` of 0 - read from the session's own directory. A
console draws the History list only for nodes that advertise this. Nothing
is persisted and the read is never counted as a mutation.

The prompt gutter's index is additive `session-prompt-index`: both execution
runtimes serve `GET /api/sessions/{sid}/prompts?after_seq=N&limit=M`, the
session's prompts as `{prompts: [[seq, ts, steered, excerpt]], total, more}`,
oldest first, after the optional cursor (0 or more), `limit` 1 to 2000 (the
default), anything else `400`. The excerpt is the prompt's first line that is
not an attachment marker, whitespace collapsed and cut to 120 characters, or
the attached files' names; `steered` is 1 for a prompt steered into a running
turn; `total` counts every prompt the session holds, which lets a console
that reads only what follows its copy notice when that copy no longer adds
up. A console without the capability on a node reads its kind=user event
pages instead. Nothing is persisted and the read is never counted as a
mutation.

Additive `session-prompt-answers` extends each row to `[seq, ts, steered,
excerpt, answer_seq, outcome]`. A prompt's turn runs to the next prompt that
was not steered into it and ends at its first `result` that is not a session
tool's (compaction, undo): `outcome` is `"ok"` or `"bad"` from that result's
`ok`, and `answer_seq` the last `assistant` event before an ok result - the
result itself when there is none, and always for a failed one. A turn with no
result ended at its last interruption (`"stopped"`) or error (`"bad"`), which
`answer_seq` names; one with neither says `""`, with its last `assistant`
event or 0. A steered prompt says 0 and `""`. Only the newest prompt's turn
can still change, so a console reads the index again from that prompt (the
cursor one below it) and trusts every earlier row; older consoles read the
first four fields alone.

The sheet's actions are additive `session-git-actions`: both execution
runtimes serve `POST /api/sessions/{sid}/git/push` (the checked-out branch's
commits sent to its upstream, or to the one remote - `remote.pushDefault`
or the only one - with the upstream set by the push; never forced) and
`POST /api/sessions/{sid}/git/revert` (`reset --hard HEAD` then `clean -fd`
from the work tree's root: tracked paths back to the last commit, untracked
paths removed, ignored files and nested repositories kept, the session's own
directory put back if it went). The listing carries the additive
`detail.push_to` (`origin/main`, or `null` with `HEAD` detached, no remote,
or several remotes and nothing choosing) so a console knows whether to offer
Push. Both answer the read's fresh `git`/`root`/`detail` plus `pushed`
(`to`, `commits`) or `reverted` (`changes`), refuse with `409` for a task's
copy, a mirrored workspace, a repository `git` would not read, nothing to
do or no push target. Both take the project lock that serializes task
preparation and apply. A prompt sent meanwhile waits for it. Push honours
the `operation-cancel-v1` header. The console offers these actions only on
nodes advertising them. Neither changes the backup shape.

With the additive `session-git-checked-push` capability the console sends
`{branch, head, push_to}` from the sheet on Push. The node refuses a stale
branch, full commit id or target label with `409` and malformed checks with
`400`. An empty body or `{}` keeps the original request format and uses the
node's fresh read for the checks. During a running turn or an unpaused
queued prompt or tool in the project the node accepts a push only from a
clean work tree and sends the checked commit by id. Revert still requires
an idle project. Older nodes receive `{}` and retain their idle requirement.

Host activity is additive `host-metrics-v1`: both execution runtimes serve
`GET /api/host/metrics`, returning that node's in-memory CPU history, its
cores/load/memory/uptime, the trimmed process tree below its own Puppy
process - a managed browser's or terminal's own process carrying the additive
`tool`, `{kind: "browser" | "terminal", id}`, which a console reads as the
tool every row under it belongs to and ignores when absent or unknown - and
the additive `disks` object: `mounts` (one row per filesystem
holding Puppy's program or data directory or a session's working directory -
`mount`, `fs`, `total`/`used`/`available` bytes from `statvfs`, `puppy`,
`projects` and up to six sample `paths`; or `error` in place of the sizes),
`stalled` (mount points that did not answer within a second, or are known
[not to](silent-drives.md), which are not asked) and
`sampled_at`, cached ten seconds. A console reads a node without `disks` as
one that does not report disk space. The controller samples already-online backends every four seconds,
independently of viewers. Its `GET /api/backends/latency` returns cached readings
without probing: each measured row includes `measured_at` and `history` (up to
40 successful `[seconds, milliseconds]` pairs). Offline rows have empty history;
newly online nodes collect a fresh series. Removal, connection changes and
snapshot restore discard old observations, including in-flight results. Neither
surface adds persisted state, changes a backup shape, or moves an availability
verdict. Host metrics requests require the capability; latency uses the existing
ping route and is controller-only.

Token usage is additive `token-usage`: both execution runtimes serve
`GET /api/token-usage?since=&until=&step=&offset=`, the node's own ledger
summed per hour (`step=3600`) or per day at a fixed offset (`step=86400`),
per engine and model, in total, per session and per job source, with `turns`
counting turns alone. Every runtime records its own turns, spawned agents and
title jobs as they end. A console asks every node that advertises this and
names the rest; the read is never counted as a mutation, and only the
instance's own ledger is in its backup.

Cancellation is additive: `operation-cancel-v1` covers audited preparation
requests and authenticated operation controls; `engine-upgrade-cancel`,
`side-question-cancel` and `browser-navigation-stop` cover their native running
operations. `GET /api/operations/{id}` may add `phase` and `detail`, the step a
running operation last reported and its figures; a node that reports none omits
both. See [the cancellation contract](cancellation.md). Existing persisted
shapes are unchanged; a commit boundary is never presented as rolled back.
