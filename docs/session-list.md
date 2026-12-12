# The session list

What a session row says and how the rows are ordered. Its Git mark is described
in [Git repositories](session-git.md).

## Order and pins

The sidebar's session order belongs to the node, never the browser:
`sessions.sort_order` is the order within each backend. The sidebar merges
ordinary rows across backends by descending durable `order_at`, behind ALL pins;
saved backend order only orders pins and breaks recency ties. The additive
`session-order-recency` capability exposes that field and the optional
`expected_recency` reorder compare token. The exact optional
`session_order_at.<id>` meta ledger stores positive finite UTC seconds for
ordinary slots; absence means no promotion yet, never backfill from message or
completion times.

Manual reordering transfers these values with the slots so other backends'
intervening rows keep their positions. Recency advances even when the activated
row is already first on its backend, and on unpin; pinning deletes it. Validate
at startup/restore and delete with the session. The sign of `sort_order` encodes
the additive `session-pinning` contract without changing the persisted schema:
pinned rows are the canonical dense negative block, ordinary rows are the
canonical dense positive block, and every writer must preserve that partition.

A new pin joins the pinned block's foot; an unpin joins the ordinary block's
head. `runner.SessionHub._start_turn` calls `db.bump_session_to_top` on every
idle -> running transition (the start of an activity block, not queued
continuations or completions), but that move stays below every pin and never
rearranges pins. Drag-and-drop edits the same order through a full-permutation
`POST /api/sessions/reorder`; compare its starting order and pin cohort so a
concurrent console wins with a conflict, and stable-partition every request
server-side so a client cannot put a pin below an ordinary row.

The browser only merges these authoritative lists, never infers promotions from
observed status or reorders within one.

## Folder availability

Directory availability is `puppy/session_directories.py`, registered in both
runtimes by `register_execution_api`: one in-memory answer per execution cwd
carried as additive `cwd_available` (`null` until checked, then boolean) on both
session payload builders. Linux inotify watches relevant path names, ancestors
and resolved symlink targets; file edits do not trigger checks. A 15-second
fallback covers network mounts and missed/unsupported watches.

Each folder is a check of its own (`Monitor.check` through `places.ask`), so a
drive that stops answering reads False after ten seconds and keeps nobody's
answer; one later than `PROMPT_SECONDS` is taken in by itself (`take_in`, never
a new pass: `again()` asks for one). Payload reads only wake an unknown path's
check (also safely from search's threads). The same check caches what payloads
and project locks read instead of going there: `notes(cwd)` (agent notes,
watched by inotify) and `real(cwd)` (every link followed), kept as they were
while a drive does not answer; `noted`/`reached` are for whoever has just been
there.

A changed verdict or note pushes the session list through its existing stream,
and a folder that is back has its Git mark looked at again. `sessionRowRows`
uses `bad` with the shared `--err` color for an unavailable path (including
missing scratch copies); unknown/older fields and offline backends alone imply
no failure. Linked sessions describe availability of their execution copy. No
persisted shape, extra route or browser timer.

See `tests/session_directories_test.py`, `tests/sidebar_ui_test.js` and the
console browser suite's `--directories-only` lane.

### Paused sessions

A session whose folder is gone is paused. The node:
`runner.folder_paused(session)` reads the cached verdict alone (never a stat on
the loop; unknown is not missing) and exempts a scratch Main, whose next turn
makes it a new folder as before; `_send_messages` (so loops, held re-sends,
session actions, schedules and task sends) and `request_tool` refuse with
`FOLDER_PAUSED`, `_take_next_turn` holds the whole queue as it stands and
`_prompt_waiting` says nothing waits, and the monitor's pass hands folders that
came back to `folders_returned`, which moves a waiting queue on.

`session_tasks._repo` names Main's gone folder instead of "no repository", and
the auto-apply worker waits with a note rather than `_give_up`. The console:
`sessionFolderMissing` (anything that reads or writes the folder) and
`sessionFolderPaused` (anything that starts a turn), read from the list row the
stream keeps current (`SessionView.folderMeta`); `syncFolderState` (every
`renderSidebar` and run state) puts the shared `Composer.setPaused` on an idle
box (read-only, no files, `FOLDER_PAUSED_TEXT` on its own status line), greys
Send and Queue but never Stop, reds the head's location chip and repaints the
queue ("waiting for the folder", held prompts' re-send and queued edits greyed);
the tools menu, New loop, Move project, the Git and notes marks, the task
strip's +, Review, Refresh from Main, the review sheet's Apply and the New task
dialog follow.

See `paused_sessions` in `tests/session_directories_test.py`,
`main_folder_gone_waits` in `tests/task_agent_test.py`, the fake-DOM suites and
the console browser suite's `--folder-pause-only` lane.

## Agent notes

Agent notes are the AGENTS.md / CLAUDE.md files in a session's working
directory: `puppy/agent_notes.py` owns detection (`measure`, two stat calls made
by the folder monitor; `present` and `sizes` are what it last saw, carried as
the additive `agent_notes` list and `agent_note_sizes` bytes by name on every
session payload), the bounded read/replace/remove routes in the place's own
thread (`GET/PUT /api/sessions/{sid}/agent-notes`, registered in
`register_execution_api` behind the additive `session-agent-notes` capability,
exactly those two names, written through a symlink to its target, mirror edits
marked `ws_dirty`), and the sidebar's bottom-right `si-notes` mark plus
`modalAgentNotes` editor in `app.js` reuse the backend-editor modal vocabulary.
Never widen it into a general file editor.

### The size limit

Settings' Agent notes card is one KB size for every backend's sessions: the
controller's optional exact `agent_notes_limit` meta record (`{format:1, kb}`,
absent = 0 = off; never a config.json key), `agent_notes_limit_kb` in
`/api/state` and `GET`/`PATCH /api/settings`, and the `agent_notes` state topic.
A file over it (`agentNoteTooLarge`, each alone) turns the mark `large`
(`--err`) and its size in the editor red; sizes read through `agentNoteKB`,
rounded up.

See `tests/agent_notes_limit_test.py` and the console browser suite's
`--agent-notes-only` lane (`NOTES_SHOT=<dir>`).
