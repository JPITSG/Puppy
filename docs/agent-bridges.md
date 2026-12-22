# Puppy's MCP bridges

Every turn gets its tools from small turn-bound stdio servers (`python -S -m
puppy.<bridge>`). These rules hold for all of them; what each offers is
described in [engine checks](shared-usage.md#engine-checks-by-agents),
[managed browsers](managed-browser.md), [VNC](vnc.md), [shared
files](shared-files.md), [previews](previews.md), [tasks](session-tasks.md),
[spawned agents](spawned-agents.md) and [work across
sessions](cross-session.md).

## Editable guidance

Settings → System prompt edits one policy per bridge on the backend running
the model. The general prompt and remote workspace guidance come first.
The remaining fields follow the order below. Each policy accompanies its
bridge on new prompt turns. Blank text omits the policy. It leaves the
bridge, tool descriptions and access checks in place.

| Guidance | MCP server | API field | Storage |
| --- | --- | --- | --- |
| Engines | `puppy_engines` | `engines` | `engines_guidance` in meta |
| Session | `puppy_session` | `sessions` | `session_guidance` in meta |
| Task | `puppy_tasks` | `tasks` | `system_prompt.tasks` in config |
| Spawned agent | `puppy_spawn` | `spawn` | `system_prompt.spawn` in config |
| Browser | `puppy_browser` | `browser` | `system_prompt.browser` in config |
| Terminal | `puppy_terminal` | `terminal` | `system_prompt.terminal` in config |
| Remote screen | `puppy_vnc` | `vnc` | `system_prompt.vnc` in config |
| Preview | `puppy_preview` | `previews` | `preview_guidance` in meta |
| Shared file | `puppy_files` | `files` | `files_guidance` in meta |

The node serves each text and its `_default` in `GET /api/system-prompt`.
The console sends only supported fields in a PATCH. The optional meta
records have exactly `{"format": 1, "text": "..."}`. An absent record
selects the shipped default. Resetting and saving deletes the record.
Both runtimes and backup validation check these records. A save validates
all fields before writing, applies meta changes together and rolls them
back if the config write fails.

## Starting a bridge

A turn starts one child per bridge at the same moment as the engine itself, so
a child loads only what it serves with:

- A descriptor's `args` are `[*bridge_calls.LAUNCH, "puppy.<bridge>"]`. `-S`
  leaves out the host's site packages, which the child never uses: it is
  standard library alone.
- What only the node's side of a bridge module runs (`asyncio`,
  `puppy.workers`) is named with `bridge_calls.later(...)`: the node has it
  loaded and gets the module itself, the child never imports it.
  `tests/bridge_calls_test.py` fails for a bridge that loads one of them.
- `-m puppy.<bridge>` stays in the command line: the host panel recognises a
  bridge by it.

## Shared rules

Each bridge's MCP `instructions` contain its built-in rules only
(`TOOL_INSTRUCTIONS`, or a task role's text). Keep these within
`drivers.claude.MCP_INSTRUCTIONS_LIMIT` (4000). Claude Code cuts each
server's instructions at 4096 characters.

The descriptor carries the editable text separately as `engine_guidance`.
Claude Code receives it through `--append-system-prompt`, Codex through
tagged blocks and OpenCode through its agent prompt. Claude Code and Codex
already show the model the MCP instructions. Codex exposes them as the
description of the server's tool namespace (`mcp__<server>`, probed on
0.172.0 through `exec` and `app-server` against a loopback stand-in API,
9000 characters uncut). OpenCode's handling of these instructions is
unverified, so its agent prompt also retains the session and engine tool
contracts from `tool_instructions`.

### Tools that only look

Each descriptor builds `read_only_tools` from its tools' `readOnlyHint`.
The claude driver passes one comma-separated `--allowedTools` list so auto
mode skips classification for those calls (verified on 2.1.332). A tool
qualifies only if it starts nothing. The terminal's `snapshot` and `wait_for`
can start a shell when none is linked, so both stay off the list.

### Calls that wait

Every driver puts its engine's limit on one MCP call in each bridge's env
(`Driver.mcp_env`: `PUPPY_MCP_CALL_LIMIT`, 0 for none worth naming, and
`PUPPY_MCP_PROGRESS_RESETS`) - Claude Code 0 (probed on 2.1.332: a 100 s call
answered; its per-call default is 1e8 ms), Codex the `tool_timeout_sec` Puppy
sets (70, or a descriptor's `call_seconds`), OpenCode 60 with resets (probed on
1.19.6: a 90 s call ends at 60 s with "MCP error -32001: Request timed out" and
answers with progress every 15 s).

A bridge whose calls block (spawn, tasks) sizes each call through
`puppy/bridge_calls.py` (`call_budget`, the request's `budget_s`, the node's
`_budget`) and sends `notifications/progress` every `PROGRESS_EVERY` while it
waits (`exchange`) to a client that sent a `progressToken` (all three do). A
missing env reads as a 60 s limit.

### Calls side by side

Every bridge's stdio side is the one `bridge_calls.serve` - never a loop of its
own - and answers the calls of tools whose `readOnlyHint` is set side by side,
in threads of their own (`_Calls`, at most `CONCURRENT_CALLS` 8; Claude Code
sends the look-only calls of one message together, probed on 2.1.332), while any
other call first waits for those to end and runs alone, in the order it came;
stdout is `write_message`'s, under one lock, because answers and progress come
from several threads.

A tool marked read-only must therefore be safe beside any other look.
`tests/mcp_startup_test.py` holds all of it on all three drivers,
`tests/bridge_calls_test.py` the server and a real child.

### Tools loaded up front

Every turn is a fresh CLI, and Claude Code defers MCP tools behind ToolSearch
unless the server's config says `alwaysLoad` (probed on 2.1.332 against a
loopback stand-in API: only such a server's tools reach the request, all of
them; a tool's own `_meta["anthropic/alwaysLoad"]` does the same for one tool;
the CLI waits up to 5 s for such a server at startup).
`puppy/tool_loading.py` marks a turn's descriptors
`always_load` for a driver with `defers_mcp_tools` (claude): the servers its
tool calls or ToolSearch queries named in any engine's spelling (`SERVER_RE`)
within its last `RECENT_EVENTS` (5000, read through `workers.history` to
bound the scan even in long sessions), plus those the prompt
names with a composer mention (`MENTIONS`); a failed read marks the mentions
alone.

Loaded schemas head the prompt cache's prefix, so the set must change rarely: a
window that grows with use, never a per-turn guess, and never every server for
every session. Nothing is persisted. See `tests/tool_loading_test.py`.

## Terminal waits

The terminal bridge (`puppy/terminal_agent.py`) must not take the echo of a
typed line for its output: `wait_for("DONE")` after typing `… && echo DONE`
waits for the command. `TerminalInstance.write` answers the output sequence it
wrote at and keeps an agent's inputs (`agent_inputs`, `AGENT_INPUTS`); `type`
(with the optional `enter`, Enter in the same write) and `press` return that
sequence. `wait_for` without `after_sequence` looks after `last_agent_input()`
(everything retained when there is none), and `_search` never counts a match on
an agent input's echo (`_echoes`: from the input to its max(lines, 1)-th newline
in the raw bytes within twice its length and `ECHO_SLACK`; a line still short of
that covers all after it, a redraw past it with no line end nothing), so a
typed-but-unrun line says so (`echo_only`) instead of passing.

It reads stripped text (`_match_text`, a carriage return a line break) over the
whole searched output, never a per-character render, at most every `MATCH_EVERY`
(50 ms) ([terminal latency](terminal-latency.md)). The client socket waits
`CLIENT_TIMEOUT`, past the node's own `REQUEST_TIMEOUT`. See `check_agent_echo`
and the lifecycle's real-bash waits in `tests/terminal_test.py`.
