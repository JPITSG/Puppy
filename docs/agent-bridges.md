# Puppy's MCP bridges

Every turn gets its tools from small turn-bound stdio servers (`python -m
puppy.<bridge>`). These rules hold for all of them; what each offers is
described in [engine checks](shared-usage.md#engine-checks-by-agents),
[managed browsers](managed-browser.md), [VNC](vnc.md), [shared
files](shared-files.md), [previews](previews.md), [tasks](session-tasks.md),
[spawned agents](spawned-agents.md) and [work across
sessions](cross-session.md).

## Shared rules

Every bridge's MCP `instructions` are its built-in rules alone
(`TOOL_INSTRUCTIONS`, a task role's text) and stay at or under
`drivers.claude.MCP_INSTRUCTIONS_LIMIT` (4000): Claude Code shows them in its
system prompt and cuts each server's at 4096 characters, so an editable policy
prepended to them would push Puppy's own rules off the end. The policy rides
each engine's system prompt alone as the descriptor's `engine_guidance`
(claude's `--append-system-prompt`, codex's tagged blocks, opencode's agent
prompt); a descriptor whose guidance its own instructions already carry says
`guidance_in_instructions` (session, files, engines) and neither the claude driver nor
the codex driver repeats it: Codex shows the model every MCP server's
instructions, whole, as the description of the server's tool namespace
(`mcp__<server>`, probed on 0.172.0 through `exec` and `app-server` against a
loopback stand-in API, 9000 characters uncut), so its tagged blocks carry the
editable policies alone - they ride every turn's message into the thread.
OpenCode is unprobed and still gets every block.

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
