"""Wire contract shared by the full console and headless backend nodes.

Controllers and backends must speak the current protocol. Bump API_PROTOCOL
when removing or changing a wire contract incompatibly; additive fields and
capabilities do not require it. Capabilities also describe optional services.
"""
from __future__ import annotations

API_PROTOCOL = 2
SUPPORTED_BACKEND_PROTOCOLS = (API_PROTOCOL,)

# The node owns scratch creation, reset, deletion and missing-workspace recovery.
# The wire name describes the session-owned lifecycle, not OS-temp storage.
TEMPORARY_WORKSPACE_CAPABILITY = "temporary-workspaces"
WORKSPACE_MOVE_CAPABILITY = "workspace-move"
# The same move route also takes an ordinary directory session: its project
# folder moves (a rename, or a copy across filesystems) and every session on
# the node working in that folder follows, keeping its transcript.
PROJECT_MOVE_CAPABILITY = "project-move"
USAGE_REFRESH_CAPABILITY = "engine-usage-refresh"
MANUAL_USAGE_REFRESH_CAPABILITY = "engine-usage-refresh-manual"
SHARED_USAGE_CAPABILITY = "account-quota-v1"
# The same monitor carries what its account read over the last days.
USAGE_HISTORY_CAPABILITY = "account-quota-history-v1"
# Turn-bound read-only engine tools. A controller that also supports the
# tools offers fleet reads on its authenticated session-links socket.
ENGINES_AGENT_CAPABILITY = "engine-inspection-v1"
FILE_UPLOAD_CAPABILITY = "file-uploads"
# Forced installed/latest checks and vendor-delegated engine CLI upgrades.
ENGINE_UPGRADE_CAPABILITY = "engine-upgrade"
# Managed-browser status and enable toggle. Availability (a usable binary) and
# the enable switch are reported dynamically by /api/browser/status.
BROWSER_CAPABILITY = "browser"
# Independent four-character browser instances, create/delete routes, and
# the ID-scoped screencast/input WebSocket.
BROWSER_INSTANCES_CAPABILITY = "browser-instances"
# Per-viewer, correlated CSS cursor hints over the identified browser socket.
BROWSER_CURSOR_CAPABILITY = "browser-cursor"
# Assign one identified browser to a chat, expose its binding to viewers,
# and change it through the authenticated instance API.
BROWSER_HANDOFF_CAPABILITY = "browser-handoff"
# Turn-bound browser file helpers: a chat may place one of its own Puppy upload
# records into a file input, and inspect downloads belonging to its bound
# browser. Neither operation accepts an arbitrary caller-supplied path.
BROWSER_FILE_WORKFLOWS_CAPABILITY = "browser-file-workflows"
# Node-owned shared sign-in store: POST /api/browser/shared-storage and the
# shared_storage field on /api/browser/status.
BROWSER_SHARED_STORAGE_CAPABILITY = "browser-shared-storage"
BROWSER_SOFTWARE_WEBGL_CAPABILITY = "browser-software-webgl"
# GET/PATCH of the node's unattended engine-update schedule. The upgrade itself
# is the engine-upgrade surface; this only decides when the node runs it, so a
# node may support upgrading by hand without advertising the scheduler.
ENGINE_AUTO_UPGRADE_CAPABILITY = "engine-auto-upgrade"
# GET/PUT per-engine starting choices; engines payloads carry session_defaults.
ENGINE_DEFAULTS_CAPABILITY = "engine-defaults"
# GET/PATCH of the node-owned engine cache timers. The same payload also
# carries controller-only synchronization intervals; remote consoles expose
# those only for their own controller, never as if a headless node used them.
TIMER_SETTINGS_CAPABILITY = "timer-settings"
# Node-owned execution/unattended deadlines, including zero = unlimited for
# turn/spawn limits. Spawn calls with omitted limits use the executing node.
TIMEOUT_SETTINGS_CAPABILITY = "timeout-settings"
# GET/PATCH of node-owned custom, remote-workspace, and browser system-prompt
# text. Conditional guidance remains turn-scoped: remote-workspace text needs a
# cross-node mirror, and browser text needs browser tools enabled for the turn.
SYSTEM_PROMPT_CAPABILITY = "system-prompt"
# The same route also carries the engines, sessions and files policies.
SYSTEM_PROMPT_MCP_CAPABILITY = "system-prompt-mcp-v1"
# GET on an upload id returns the stored image, so a preview outlives the
# blob URL held by the page.
UPLOAD_PREVIEW_CAPABILITY = "upload-preview"
# A marked copy's upload may name the upload it was drawn on (X-Puppy-Original):
# the node keeps that picture as long as the copy and GET
# /api/sessions/{sid}/upload/{id}/original says which one it is. An older node
# ignores the header and keeps no originals, so a console asks only nodes that
# advertise this.
UPLOAD_ORIGINALS_CAPABILITY = "upload-originals"
# Recorded native image-view calls can preview their still-present local file.
TOOL_IMAGE_FILES_CAPABILITY = "session-tool-image-files"
# An agent shares one file into its conversation (the turn-bound puppy_files
# bridge); GET|HEAD /api/sessions/{sid}/files/{id} serves it back only as a
# download, and GET /api/sessions/{sid}/files lists a session's shares.
SHARED_FILES_CAPABILITY = "session-shared-files"
# The user deletes what agents shared: POST /api/sessions/{sid}/files/delete
# takes the ids, GET /api/shared-files lists every session holding shares with
# their sizes, and the session's own list says what it holds and may hold.
SHARED_FILES_MANAGE_CAPABILITY = "shared-files-manage"
# An agent shows a folder it built (the turn-bound puppy_preview bridge): GET
# /api/sessions/{sid}/previews lists a session's previews with their secret
# tokens, DELETE .../previews/{id} ends one, and GET /api/previews/{token}/
# {path} serves a preview's files, sandboxed, for a controller to relay at
# its public /preview/<backend>/<token>/ route.
PREVIEWS_CAPABILITY = "session-previews"
# A headless node sends one best-effort ``node_stopping`` event to its update
# and session WebSockets before graceful shutdown waits for/interrupts turns.
# Full WebUI runtimes do not advertise this: only the separately managed
# backend process owns this lifecycle signal.
SHUTDOWN_NOTICE_CAPABILITY = "shutdown-notice"
# /api/ws/updates sends ordered, revisioned state: an attach snapshot, then
# replacements for session, engine, node, browser and terminal topics. Each
# controller owns one upstream subscription per capable online backend;
# HTTP polling remains available when that subscription is disconnected.
NODE_STATE_STREAM_CAPABILITY = "node-state-stream-v1"
# The session WebSocket accepts active-turn controls with correlated
# completion frames. Native request ids remain turn-scoped idempotency keys;
# the authenticated HTTP routes serve request/response callers as well.
SESSION_CONTROL_WS_CAPABILITY = "session-control-ws-v1"
# Session snapshots expose paused queue indexes; the session socket accepts
# set_queue_paused.
QUEUE_PAUSE_CAPABILITY = "queue-pause"
# Move a waiting prompt into the durable shared composer in the same guarded
# operation that removes it from the queue.
QUEUE_EDIT_CAPABILITY = "queue-edit"
# POST /api/sessions/{sid}/loop accepts a prompt and 1..100 iterations as
# one batch of ordinary messages: start now when idle, queue the remainder.
SESSION_LOOPS_CAPABILITY = "session-loops"
# Optional configurations list on /loop: one {engine, model, effort} per
# iteration, compiled into the existing engine/config rows and prompt strings.
SESSION_LOOP_CONFIG_CAPABILITY = "session-loop-config"
# The switch route queues an engine change behind running/queued work instead
# of refusing it, and answers with the additive ``queued`` flag. Queue payloads
# then contain {kind:"engine"} rows beside {kind:"config"} ones.
QUEUED_ENGINE_SWITCH_CAPABILITY = "queued-engine-switch"
# Permission choices use ordered configuration rows beside model/effort.
# Engine switch rows carry the captured target permission default.
QUEUED_PERMISSION_CAPABILITY = "queued-permission-config"
# Hold automatic dequeue during a live queue drag, then atomically accept
# a revision-guarded permutation.
QUEUE_REORDER_CAPABILITY = "queue-reorder"
# Durable, versioned shared composer drafts in snapshots and session-socket
# edits/broadcasts. The browser journal retains unacknowledged edits.
SESSION_DRAFT_CAPABILITY = "session-drafts"
SESSION_DRAFT_PRESENCE_CAPABILITY = "session-draft-presence"
# Authenticated steering requires an expected_turn_id compare token and
# turn-scoped idempotency. Session payloads expose current readiness.
ACTIVE_TURN_STEERING_CAPABILITY = "active-turn-steering"
# Remote-workspace surfaces are two independent additive roles. A provider can
# lease one local project directory to its controller and serve the streamed
# manifest/fetch/apply protocol over it; a mirror host can run linked sessions
# whose engine works in a private synchronized copy behind per-turn sync
# barriers. Nodes never contact each other: every byte is brokered by the
# controller over the channels it already authenticates.
WORKSPACE_PROVIDER_CAPABILITY = "workspace-provider"
WORKSPACE_MIRROR_CAPABILITY = "workspace-mirror"
# A rebuilt mirror exposes a one-use reset marker in its manifest. The
# controller seeds it from the authoritative workspace and acknowledges only
# after a clean pull, preventing an empty mirror from meaning deletions.
WORKSPACE_MIRROR_RESET_CAPABILITY = "workspace-mirror-reset"
# Spawned-agent execution: POST /api/spawn starts a non-interactive engine
# run in a named directory on this node, and the job routes poll/cancel it.
# The controller relays a session's cross-node spawn requests here and never
# offers them to a node without this marker.
SPAWN_EXEC_CAPABILITY = "spawn-exec"
# Sliding recognized-progress limits and PATCH /api/spawn/{job_id} to replace
# either live deadline during a run.
SPAWN_LIMITS_CAPABILITY = "spawn-progress-limits"
# POST /api/spawn honors a controller-chosen job_id idempotently. Poll/cancel
# wait behind its in-flight start. The controller registers the relay handle
# before transmitting, so a lost response still leaves a trackable job.
SPAWN_CLIENT_IDS_CAPABILITY = "spawn-client-job-ids"
# Relayed starts carry lease_s. Polls, limit updates and POST /api/spawn/renew
# renew it; a job whose controller stops renewing ends as abandoned once its
# lease lapses. Turn-owned local jobs have no ownership lease.
SPAWN_OWNER_LEASE_CAPABILITY = "spawn-owner-lease"
# POST /api/spawn/{job_id}/reply continues a finished relayed agent's own
# engine conversation as its next round ({message, round, wait_s}; a round
# already begun answers with that round). Payloads carry ``round`` and, once
# finished, ``replyable``; a renewed lease keeps a finished agent available.
SPAWN_REPLY_CAPABILITY = "spawn-reply"
# GET /api/search searches this node's full transcript history through a
# rebuildable FTS index. Consoles query online, search-capable nodes only.
SEARCH_CAPABILITY = "session-search"
# The same route takes sids=<id,id,...> (at most 500): the grouped answer held
# to those sessions, for a console searching the sessions its user chose.
SEARCH_SESSIONS_CAPABILITY = "session-search-sessions"
# GET /api/sessions/{sid}/events accepts after_seq and returns subsequent
# events oldest first, supporting bounded windows around search hits.
SESSION_EVENT_WINDOW_CAPABILITY = "session-event-window"
# GET /api/sessions/{sid}/events accepts kind=user, filtering before its limit
# for cursor-paged composer recall across the session's entire stored history.
SESSION_PROMPT_HISTORY_CAPABILITY = "session-prompt-history"
# The same route takes kind=side_question too, beside kind=user in one request
# (kind=user&kind=side_question), so recall walks the questions asked beside a
# running turn with the prompts. An older node reads only the first kind given.
SESSION_PROMPT_HISTORY_ASKS_CAPABILITY = "session-prompt-history-asks"
# GET /api/sessions/{sid}/prompts answers the session's prompt index: one
# [seq, ts, steered, excerpt] row per prompt (the first line, bounded), oldest
# first, after an optional after_seq cursor, in pages with ``more`` and the
# session's prompt ``total``. The console's prompt gutter numbers and lists
# prompts from it; a node without it is read through kind=user event pages.
SESSION_PROMPT_INDEX_CAPABILITY = "session-prompt-index"
# The prompt index's rows go on as [seq, ts, steered, excerpt, answer_seq,
# outcome]: where the prompt's turn left its final answer (the last assistant
# message before its result, else the result, interruption or error it ended
# on; 0 for none and for a steered prompt) and how it ended - "ok", "bad",
# "stopped", or "" while it has not. The prompt list marks every prompt with it
# and jumps to that answer; only the newest prompt's row can still change.
SESSION_PROMPT_ANSWERS_CAPABILITY = "session-prompt-answers"
# POST /api/sessions/{sid}/tool runs one engine-native maintenance action:
# "compact" summarizes the native context in place (queued behind pending work
# as an additive runnable {kind:"tool"} row) and "undo" drops the last prompt
# and its reply from the native conversation (idle sessions only; files are
# never touched). Each engine lists what it offers in the engines payload's
# additive tool_options; a console shows the composer's tools menu only here.
SESSION_TOOLS_CAPABILITY = "session-tools"
# PATCH /api/sessions/{sid} accepts a semantic Fast boolean, ordered beside
# model/effort/permission changes. Only an engine that advertises support and
# a model whose live catalog supplies a Fast service tier may enable it; the
# opaque native tier is never part of this wire contract.
SESSION_FAST_MODE_CAPABILITY = "session-fast-mode"
# GET/PUT on a session's context-window. Only a fresh GET can offer it.
SESSION_CONTEXT_WINDOW_CAPABILITY = "session-context-window-v1"
# GET/PUT /api/sessions/{sid}/agent-notes read and replace the AGENTS.md and
# CLAUDE.md files in a session's working directory (exactly those two names,
# bounded in size), and every session payload carries the additive
# agent_notes list naming which of them exist and the additive
# agent_note_sizes map of the bytes in each. A console shows the sidebar's
# notes button and its editor only for nodes that advertise this, and never
# marks the notes of a node that reports no sizes as too large.
SESSION_AGENT_NOTES_CAPABILITY = "session-agent-notes"
# Every session payload carries the additive ``git`` record saying whether the
# working directory is inside a Git work tree (null until the node has
# looked) and, inside one, the additive ``changes``/``unpushed`` counts of
# work it is holding (null with ``error`` when git would not read them) with
# the additive rundown behind them - ``branch`` (null with HEAD detached)
# and the ``staged``/``unstaged``/``untracked``/``conflicts`` kinds adding
# up to ``changes`` - that an orange mark's tooltip reads; the node
# re-checks on its ``git_check_minutes`` timer - carried in its timers
# payload - when a prompt finishes in the directory, and on
# POST /api/sessions/{sid}/git/refresh for one session at once. A console
# shows the sidebar's Git mark only for nodes that advertise this, reads a
# repository without counts as a plain repository, and one without the
# rundown as counts alone.
SESSION_GIT_CAPABILITY = "session-git"
# GET /api/sessions/{sid}/git looks at the directory once more and answers
# the fresh ``git`` record with the work tree's ``root`` and the ``detail``
# behind the counts: the paths git's status lists (each with its kind, git's
# own two-column code and, for a rename, the old name), the commits no
# remote-tracking branch holds (abbreviated hash, subject, author, time),
# HEAD, the upstream with its ahead/behind counts and the remotes, bounded
# with ``more_paths``/``more_commits`` for what the bounds cut. The record
# in the cache moves with the same look. A console makes a repository's
# mark open its sheet only for nodes that advertise this.
SESSION_GIT_DETAIL_CAPABILITY = "session-git-detail"
# The sheet's two actions: POST /api/sessions/{sid}/git/push sends the
# checked-out branch's commits where a push would go (its upstream, or the
# one remote with the upstream set as it goes - the listing's additive
# ``push_to`` names that target, null when there is none) and
# POST /api/sessions/{sid}/git/revert discards every uncommitted change in
# the work tree (tracked paths back to HEAD, untracked ones removed, ignored
# ones kept). Both answer the read's fresh ``git``/``root``/``detail`` plus ``pushed``
# (``to``, ``commits``) or ``reverted`` (``changes``); a push honours the
# operation-cancel header. A console offers Push and Revert only for nodes
# that advertise this.
SESSION_GIT_ACTIONS_CAPABILITY = "session-git-actions"
# Push accepts the sheet's {branch, head, push_to} as preconditions. On a
# busy project only a clean tree can be pushed, by its checked commit id.
SESSION_GIT_CHECKED_PUSH_CAPABILITY = "session-git-checked-push"
# The sheet's history: GET /api/sessions/{sid}/git/log?skip=&limit= answers
# one page of the short log of everything on HEAD (``total``, ``skip``,
# ``commits`` of hash/subject/author/at newest first, ``more``), at most 100
# a page, git's refusal as a 409 reason. A console draws the History list
# only for nodes that advertise this.
SESSION_GIT_LOG_CAPABILITY = "session-git-log"
# The node's token ledger: GET /api/token-usage?since=&until=&step=&offset=
# answers what every engine run on this node used in that span - summed per
# time bucket (an hour, or a day at a fixed offset), engine and model, in
# total, for the heaviest sessions and for runs that belong to no session
# here. A console charts only the nodes that advertise this.
TOKEN_USAGE_CAPABILITY = "token-usage"
# Node-owned pinned flags and session order. Drag-and-drop requires the
# complete starting order and pin cohort as compare tokens.
SESSION_PINNING_CAPABILITY = "session-pinning"
# Durable ordinary-slot recency for cross-backend sidebar merging, plus the
# optional expected_recency reorder compare token (aligned with expected_order).
SESSION_ORDER_RECENCY_CAPABILITY = "session-order-recency"
# A node keeps a bounded, durable sequence of authoritative activity-block
# completions and serves GET /api/completions?after=<seq>. Controllers use it
# for remote completion commands without relying on an open browser.
COMPLETION_EVENTS_CAPABILITY = "completion-events"
# POST /api/sessions/{sid}/ask puts a question alongside an active turn
# without changing its conversation. Session payloads expose readiness, and
# the answer is recorded in separate transcript rows. Offered only by engines
# with a native side-question channel.
SIDE_QUESTION_CAPABILITY = "active-turn-side-question"

# Node-owned VNC client connections: the instance list/create/delete routes
# and the ID-scoped viewer WebSocket that carries decoded damage rectangles
# and viewer input. Nothing is installed or probed - a node either serves
# these routes or does not advertise them.
VNC_CAPABILITY = "vnc"
VNC_INSTANCES_CAPABILITY = "vnc-instances"
# Create request IDs and DELETE /api/vnc/connect/{request_id} abort pending dials.
VNC_CONNECT_CANCEL_CAPABILITY = "vnc-connect-cancel"
# The same routes, catalog and viewer socket also dial Windows Remote Desktop:
# a create request may carry protocol "rdp" with a user name and desktop size,
# and every catalog entry names its protocol. Additive: an older node takes
# only VNC and lists entries without the field.
RDP_CAPABILITY = "rdp"

# GET /api/host/metrics reports this node's own CPU history, memory/load
# facts, and the trimmed process tree descending from its Puppy process. It is
# read-only telemetry a node keeps in memory only; nothing is persisted and a
# node either serves the route or does not advertise it.
HOST_METRICS_CAPABILITY = "host-metrics-v1"

SESSION_REFERENCES_CAPABILITY = "session-references"
# The session tools' read takes view "turns": one row per prompt with that
# turn's final answer, read from the prompt index (prompt_index.read), so an
# agent can go through a long conversation - its own included - without its
# tool output. A controller asks a node without this marker for events only.
SESSION_TURNS_VIEW_CAPABILITY = "session-turns-view"
# That read takes ``order`` (oldest or newest: the end a page is taken from)
# and after_seq with before_seq as a range, in either view, and answers with
# the order it read in. A controller refuses what a node without this marker
# would leave out, in words, and asks it only for what it always read.
SESSION_READ_RANGE_CAPABILITY = "session-read-range"
# POST /api/sessions/{sid}/background-tasks/{task_id}/stop stops one engine
# background task the running turn holds, through the driver's own control
# channel, and answers once the engine has let it go; the live
# ``background_tasks`` payload says whether the turn can take one
# (``stoppable``). A console offers the stop only to a node with this marker.
SESSION_BACKGROUND_TASK_STOP_CAPABILITY = "session-background-task-stop"
# The background_tasks snapshot and updates also name independently
# stoppable foreground calls by event seq. Only the node knows the handle.
SESSION_TOOL_CALL_STOP_CAPABILITY = "session-tool-call-stop"

# Generated session titles. A node keeps the per-session intent (POST
# /api/sessions with auto_title, the same field on task creation) as the
# exact session_title.<sid> record, carries it on every session payload as
# the additive ``auto_title`` (``{state, requested_at}`` or null), serves
# GET/POST /api/sessions/{sid}/title to read a request's text and settle it
# with the generated name or an error, and runs the model's one-shot title
# job through POST /api/titles/jobs (a spawn job in an empty private
# directory, polled and cancelled through the spawn routes). The controller
# that consumes requests never asks a node without this marker.
SESSION_TITLES_CAPABILITY = "session-titles"

# Scheduled prompts. POST /api/sessions accepts an optional ``schedule``
# object ({id, name, run}) that the node keeps as the exact
# session_schedule.<sid> record, deleted with the session, and carries on
# every session payload as the additive ``schedule`` ({id, name, run,
# waiting}); the session list is re-sent when such a run starts or stops
# waiting for an approval. The controller that owns schedules never starts a
# run on a node without this marker.
SESSION_SCHEDULE_RUNS_CAPABILITY = "session-schedule-runs"

# A task set to apply to Main when it is done (see BASE_CAPABILITIES).
SESSION_TASK_AUTO_APPLY_CAPABILITY = "session-task-auto-apply"
# The task MCP bridge and its editable system-prompt policy.
SESSION_TASK_AGENT_CAPABILITY = "session-task-agent"

BASE_CAPABILITIES = (
    "operation-cancel-v1",
    "side-question-cancel",
    "engine-upgrade-cancel",
    "browser-navigation-stop",
    # Apply may start one conflict-resolution prompt in the task, for re-review.
    "session-task-conflict-resolution",
    # Refresh an unchanged task copy and its review baseline from Main.
    "session-task-refresh",
    "session-tasks",
    # Task creation accepts explicit engine/model/effort/permission choices.
    "session-task-config",
    # Beside a turn working in the project, a dirty work tree's refusal names
    # the changes and the last commit (409 ``uncommitted``), and task creation
    # accepts ``leave_uncommitted`` to start from that commit without them.
    "session-task-from-commit",
    # Task creation copies the files a prompt's attachment marker lines stage
    # under Main into the task's own upload storage and rewrites their paths.
    "session-task-attachments",
    # Per-session tasks_enabled PATCH; disabling requires no child tasks.
    "session-tasks-toggle",
    # POST .../tasks/{tid}/remove folds a task's condensed conversation into
    # Main as an info row (subtype session_task_archive) before deleting it,
    # applied rows carry their file list, and the per-session tasks_digest
    # PATCH controls whether Main's turns are told about folded tasks.
    "session-task-fold",
    # Apply to Main when done: POST .../tasks/{tid}/auto-apply {enabled},
    # task creation's auto_apply, and the task payload's additive auto_apply
    # ({armed_at, rounds, max_rounds, resolving, phase, note} or null). The
    # node applies such a task itself once it finished and Main is idle,
    # merging Main's newer files with Git and handing real conflicts back to
    # the task for bounded rounds, then folds it into Main.
    SESSION_TASK_AUTO_APPLY_CAPABILITY,
    # Every prompt turn of a session with Tasks, and of each task, receives
    # the task MCP bridge (puppy_tasks), and GET/PATCH /api/system-prompt
    # carry its editable ``tasks`` policy with ``tasks_default``.
    SESSION_TASK_AGENT_CAPABILITY,
    SESSION_REFERENCES_CAPABILITY,
    SESSION_TURNS_VIEW_CAPABILITY,
    SESSION_READ_RANGE_CAPABILITY,
    SESSION_BACKGROUND_TASK_STOP_CAPABILITY,
    SESSION_TOOL_CALL_STOP_CAPABILITY,
    "session-short-references",
    "session-communication",
    "session-coordination",
    "sessions",
    "session-stream",
    "approvals",
    "message-queue",
    QUEUE_PAUSE_CAPABILITY,
    QUEUE_EDIT_CAPABILITY,
    SESSION_LOOPS_CAPABILITY,
    SESSION_LOOP_CONFIG_CAPABILITY,
    QUEUE_REORDER_CAPABILITY,
    SESSION_DRAFT_CAPABILITY,
    SESSION_DRAFT_PRESENCE_CAPABILITY,
    ACTIVE_TURN_STEERING_CAPABILITY,
    SIDE_QUESTION_CAPABILITY,
    # model/effort changes made while work is pending hold their place in the
    # message queue ({kind:"config"} items) instead of applying immediately
    "queued-config",
    # engine switches requested while work is pending join the same queue as
    # additive {kind:"engine"} rows and apply in order; config rows also carry
    # the engine that validated them.
    QUEUED_ENGINE_SWITCH_CAPABILITY,
    QUEUED_PERMISSION_CAPABILITY,
    "uploads",
    FILE_UPLOAD_CAPABILITY,
    "filesystem",
    "engine-switch",
    TEMPORARY_WORKSPACE_CAPABILITY,
    WORKSPACE_MOVE_CAPABILITY,
    PROJECT_MOVE_CAPABILITY,
    USAGE_REFRESH_CAPABILITY,
    MANUAL_USAGE_REFRESH_CAPABILITY,
    SHARED_USAGE_CAPABILITY,
    USAGE_HISTORY_CAPABILITY,
    ENGINES_AGENT_CAPABILITY,
    ENGINE_UPGRADE_CAPABILITY,
    BROWSER_CAPABILITY,
    BROWSER_INSTANCES_CAPABILITY,
    BROWSER_CURSOR_CAPABILITY,
    BROWSER_HANDOFF_CAPABILITY,
    BROWSER_FILE_WORKFLOWS_CAPABILITY,
    BROWSER_SHARED_STORAGE_CAPABILITY,
    BROWSER_SOFTWARE_WEBGL_CAPABILITY,
    VNC_CAPABILITY,
    VNC_INSTANCES_CAPABILITY,
    VNC_CONNECT_CANCEL_CAPABILITY,
    RDP_CAPABILITY,
    UPLOAD_PREVIEW_CAPABILITY,
    UPLOAD_ORIGINALS_CAPABILITY,
    TOOL_IMAGE_FILES_CAPABILITY,
    SHARED_FILES_CAPABILITY,
    SHARED_FILES_MANAGE_CAPABILITY,
    PREVIEWS_CAPABILITY,
    ENGINE_AUTO_UPGRADE_CAPABILITY,
    ENGINE_DEFAULTS_CAPABILITY,
    TIMER_SETTINGS_CAPABILITY,
    TIMEOUT_SETTINGS_CAPABILITY,
    SYSTEM_PROMPT_CAPABILITY,
    SYSTEM_PROMPT_MCP_CAPABILITY,
    WORKSPACE_PROVIDER_CAPABILITY,
    WORKSPACE_MIRROR_CAPABILITY,
    WORKSPACE_MIRROR_RESET_CAPABILITY,
    SPAWN_EXEC_CAPABILITY,
    SPAWN_LIMITS_CAPABILITY,
    SPAWN_CLIENT_IDS_CAPABILITY,
    SPAWN_OWNER_LEASE_CAPABILITY,
    SPAWN_REPLY_CAPABILITY,
    SEARCH_CAPABILITY,
    SEARCH_SESSIONS_CAPABILITY,
    SESSION_EVENT_WINDOW_CAPABILITY,
    SESSION_PROMPT_HISTORY_CAPABILITY,
    SESSION_PROMPT_HISTORY_ASKS_CAPABILITY,
    SESSION_PROMPT_INDEX_CAPABILITY,
    SESSION_PROMPT_ANSWERS_CAPABILITY,
    SESSION_TOOLS_CAPABILITY,
    SESSION_FAST_MODE_CAPABILITY,
    SESSION_CONTEXT_WINDOW_CAPABILITY,
    SESSION_AGENT_NOTES_CAPABILITY,
    SESSION_GIT_CAPABILITY,
    SESSION_GIT_DETAIL_CAPABILITY,
    SESSION_GIT_ACTIONS_CAPABILITY,
    SESSION_GIT_CHECKED_PUSH_CAPABILITY,
    SESSION_GIT_LOG_CAPABILITY,
    TOKEN_USAGE_CAPABILITY,
    SESSION_PINNING_CAPABILITY,
    SESSION_ORDER_RECENCY_CAPABILITY,
    COMPLETION_EVENTS_CAPABILITY,
    SESSION_TITLES_CAPABILITY,
    SESSION_SCHEDULE_RUNS_CAPABILITY,
    NODE_STATE_STREAM_CAPABILITY,
    SESSION_CONTROL_WS_CAPABILITY,
    HOST_METRICS_CAPABILITY,
)
TERMINAL_CAPABILITY = "terminal"
# Identified node-owned PTYs, create/list/delete routes, and the ID-scoped
# viewer WebSocket.
TERMINAL_INSTANCES_CAPABILITY = "terminal-instances"
# Explicitly link one identified terminal to one chat. The linked engine turn
# receives the private terminal MCP bridge and first-use activity events.
TERMINAL_HANDOFF_CAPABILITY = "terminal-handoff"
# POST /api/terminal/instances accepts ``engine`` instead of a command: the
# node starts that engine's own interactive CLI (the installed binary its
# driver resolves, in the node's private scratch home for that engine under
# the system temporary directory) and reports the engine on the instance.
TERMINAL_ENGINE_CLI_CAPABILITY = "terminal-engine-cli"
# POST /api/notify/exec runs a controller-supplied completion command. It is
# part of the node's shell surface, so it exists exactly when terminal does.
NOTIFY_EXEC_CAPABILITY = "notify-exec"

# An HTTPS backend advertises this when its pairing data includes a stable
# SHA-256 leaf-certificate pin. The API token remains application-layer auth;
# TLS provides confidentiality and peer identity on the same port.
TLS_PIN_CAPABILITY = "pinned-tls"

# Signed/staged remote upgrades are advertised only while the external
# health-check/rollback launcher is active. The descriptor must include
# readiness; POST remains the final authority on idle state and races.
UPGRADE_CAPABILITY = "remote-upgrade"
UPGRADE_API_PATH = "/api/node/upgrade"


def execution_capabilities(include_terminal: bool = True) -> list:
    caps = list(BASE_CAPABILITIES)
    if include_terminal:
        caps.append(TERMINAL_CAPABILITY)
        caps.append(TERMINAL_INSTANCES_CAPABILITY)
        caps.append(TERMINAL_HANDOFF_CAPABILITY)
        caps.append(TERMINAL_ENGINE_CLI_CAPABILITY)
        caps.append(NOTIFY_EXEC_CAPABILITY)
    return caps
