# Shared files

An agent can hand the user a file as a link in its answer - "The latest STL
file is [here]" - that downloads with one click. It asks for this explicitly:
every prompt turn carries Puppy's `puppy_files` bridge, whose one tool,
`share_file`, copies a file the agent names into the session's own storage
and answers the Markdown link the agent then writes. Nothing reaches the user
that the agent did not choose to share, and nothing is served from where the
agent works: the link always serves the copy taken at that moment.

## The tool

`share_file(path, name?)` takes one file's path - absolute, or relative to
the session's working folder - and an optional name for the download (the
name the agent gave the path otherwise; a symbolic link's own name, never its
target's). It answers three lines:

```
Shared model.stl (1.2 MiB) for download in this conversation.
Markdown link: [model.stl](puppy-file:f0123456789abcdef0123456789abcdef)
Put that link in your answer where the user should click; any link text works.
```

The link's text is the agent's to choose; its target is the share's id. The
default **Shared file guidance** in Settings → System prompt tells the agent
to share what the user asks for or what it made for them and to share a
changed file again. The tool's built-in instructions require links returned
in this conversation and forbid sharing credentials. Sharing the same
unchanged file under the same name again returns the earlier share.

Finding that out reads every byte once at most. A share is hashed (SHA-256)
while it is copied, and the node remembers, in memory only, each share's
digest beside the stored copy's identity and the identity - device, inode,
size, modification and change times - of the source it was last found equal
to. Sharing that source again while it is untouched reads nothing; a source
written since, under the same name and size, is copied while it is hashed
and the copy is dropped again (before any fsync) when its digest matches an
earlier share's. Only when no copy fits - the conversation's or the turn's
limit reached - is the source hashed first, to find the share it may already
be. A source is remembered only once it was left alone two seconds
(`SETTLED_SECONDS`) before it was read, because a coarse clock, a network
drive's say, could hide a change made within the same tick. After a restart
an earlier share is read once, the first time it is compared, and remembered
from then on (`KNOWN_SHARES` entries at most).

The bridge is the same shape as the browser, terminal, remote screen and
session bridges: a stdio MCP child (`python -S -m puppy.files_agent`) started by
the engine with the turn's identity, talking to the node over a mode-0600
same-uid Unix socket in a mode-0700 `data/files/`. The node refuses a call
from a turn that is no longer running, an unknown tool or field, and any call
while a backup or restore is in progress. Claude Code names the tool
`mcp__puppy_files__share_file`, Codex `puppy_files.share_file`; the console
recognises the share tool's card by the name's ending.

## What may be shared

A regular file inside the session's execution folder - the folder the agent
works in: a linked workspace's mirror, a task's copy, a scratch workspace - or
inside the system's temporary folder. A folder is shared as an archive the
agent makes first. Refused whatever the session's folder:

- Puppy's own data folder, except files inside a session folder Puppy manages
  there (a scratch workspace, a task's copy) when the session works in it;
- the engines' CLI homes (`<temp>/puppy-cli-<uid>/`, where the footer's CLI
  terminals sign in);
- hidden files and folders directly in the home folder, where sign-ins, keys
  and tokens live (`~/.ssh`, `~/.claude`, `~/.codex`, `~/.config`, ...),
  unless the session itself works inside that entry;
- `/proc`, `/sys`, `/dev`, `/run`, `/etc/shadow`, `/etc/gshadow` and
  `/etc/ssh`.

The path is resolved once, those rules are applied to the result, and the
file is then opened by walking the resolved path from the allowed folder one
component at a time with `O_NOFOLLOW`, so a symbolic link swapped into the
path afterwards fails the share instead of redirecting it. The opened file
must be the one examined (same device and inode) and a regular file; a FIFO
is never waited on.

These rules keep a careless or misled share - an instruction planted in a
page the agent read, say - away from where secrets live. They are not a wall
against the agent itself: it runs as the service's user, can read what that
user can read, and could copy a secret into its folder first, exactly as it
could paste one into its answer. Whatever is shared goes only to the signed-in
user's own browser.

Limits: 256 MiB per file, 1 GiB of shares per conversation and 20 shares per
turn (a reused share does not count). One session shares one file at a time,
so its limits hold under parallel calls. A refusal says what was wrong and
what to do instead, in words for the agent: one for a full conversation asks it
to have the user [delete what is no longer needed](#deleting-shared-files).

## Storage

A share is a one-file directory beside the session's attachments and tool
pictures: `data/uploads/<sid>/f<32 hex>/<name>`, the directory mode 0700 and
the file 0600, written with `O_EXCL | O_NOFOLLOW` and fsynced. The id is
random and is never an upload id, so:

- the orphan sweep, which only takes upload ids no message names, never takes
  a share;
- the composer's discard route and the attachment preview route never serve
  or remove one;
- deleting the session deletes its shares with the rest of its storage;
- backups carry them with the uploads tree, counted against the archive
  limit like any upload, and a restore brings them back;
- folding a task into Main moves the task's shares into Main's storage under
  the same ids, because the folded archive keeps the task's answers - links
  and all - and renders them in Main's view. Removing a task without folding
  deletes them with the task.

While a copy is being made it counts as an active upload, so a backup never
starts beside a half-written file; the count belongs to the copy until its
thread ends, even if the tool call stopped waiting for it. A session's shares are
made one at a time; one that has waited twenty seconds for the one before it
fails and says so. The session's folder and the file's own are asked first
whether they [answer](silent-drives.md), so a drive that does not fails the tool
call with the reason.

There is no persisted record beyond the files themselves, so no database,
config or snapshot shape changed.

## Deleting shared files

A share is kept until the user deletes it or its session goes. Nothing expires
by itself, because an old answer's link is still an answer's link, and the agent
cannot delete one: its bridge has only `share_file`. An agent that changes a file
shares it again as a new copy, so a conversation that iterates on one fills up
with its older versions until a share no longer fits.

**Shared files** in a session's menu - the chat head's, a sidebar row's and a
tab's, tasks included - opens the conversation's sheet: how much of its limit is
stored (in the warn tone from three quarters, the bad one from nine tenths) and
every file, newest first or by size or name, each with its download. A file whose
name a newer one carries is an *older copy*. Files are ticked one by one, as a
run with Shift, all at once, or every older copy with one button, and **Delete**
takes them behind one destructive confirm that says how much it frees. The
deletion is final: it removes the copies from the node's disk. The project's own
files are never touched, and a file shared again later is a new copy.

Settings → **Shared files** lists every conversation that holds some, on this
instance and every connected backend, the fullest first: tasks, archived
sessions and the runs of schedules too, which no list of sessions shows. A row
opens the same sheet. A backend that is unreachable or too old for this is named
below the list.

Deletions are the node's: `shared_files.remove` takes the session's own lock, so
it never runs beside a copy being made or compared, applies the same checks as a
download to every file, and answers for every id - removed, missing (gone
already) or failed (left where it is, with the reason in the log). One share of
another session is simply missing here. A deletion is refused while a backup or
restore runs, and a backup never starts beside one. The session's sockets hear
`shared_files_changed` with the ids that went, so in every open console their
links read as gone at once and an open sheet and the Settings card read again.

## Routes

Both runtimes serve them, the first two behind the additive
`session-shared-files` capability, the other two and the list's totals behind
`shared-files-manage`:

- `GET /api/sessions/{sid}/files` lists the session's shares, newest first:
  `{files: [{id, name, size, created_at}], more, total, bytes, limit_bytes}` (at
  most 2000, `more` when there are others; the totals count them all),
  `Cache-Control: no-store`.
- `GET|HEAD /api/sessions/{sid}/files/{id}` serves one share, only as a
  download: `Content-Type: application/octet-stream`,
  `Content-Disposition: attachment; filename="<ASCII>"; filename*=UTF-8''<name>`,
  `X-Content-Type-Options: nosniff`,
  `Content-Security-Policy: default-src 'none'; sandbox`,
  `Cache-Control: private, no-store`, `Cross-Origin-Resource-Policy:
  same-origin` and `Referrer-Policy: no-referrer`. Ranges and conditional
  requests work as for any file. An id this session does not hold is a 404
  ("this file is no longer available"); a directory that fails its checks (not
  the service's, not exactly one regular file) is a 409; a restore in progress
  is a 503.
- `POST /api/sessions/{sid}/files/delete` takes `{ids}`, one to 2000 different
  share ids and nothing else, and answers the fresh list with `removed`,
  `missing` and `failed`. A file still being shared into the session after
  twenty seconds is a 409, a backup or restore a 503.
- `GET /api/shared-files` lists every session holding shares, the most bytes
  first: `{sessions: [{id, name, archived, files, bytes, parent, parent_name,
  scheduled}], files, bytes, limit_bytes}`, `parent` being a task's Main.

A shared HTML page or SVG is therefore always a file to save, never a page
that runs on the console's origin. A controller relaying a backend's share
does not use its buffering relay (which keeps only a content type and holds
the whole answer): `backends._proxy_download` streams it, forwards ranges,
and answers with its own download headers whatever the backend sent, keeping
only an `attachment` disposition, the length, range, date and tag headers.
Before the backend answers, the usual failover and offline marking apply;
once it has, a failure ends the connection without the response's own end,
so the browser sees a failed download rather than a short one complete, and
the backend's health stays the health worker's to judge. Every buffered
relay now also carries `nosniff` and the sandboxing policy.

## In the console

`md()` keeps DOMPurify's own allowed-link rule with `puppy-file:` added, and
`decorateMarkdownLinks(root, source)` turns such a link into a download of
`sessions/<sid>/files/<id>` on the session's own backend where the words
belong to a session: the assistant's answers, a folded task's archive in Main
and a scheduled run's answer whose conversation this console knows. Anywhere
else, or from a backend without the capability, the link is reduced to its
words like any other non-web link. The link keeps the agent's words, followed
by the drawn download glyph, tied to the last word by a word joiner a copy of
the answer leaves out.

One read of the session's shares (`GET sessions/<sid>/files`, every link of a
page in one read, again only for an id it did not know) names each link
("Download model.stl · 1.2 MiB") and marks a link whose file has gone as
unavailable: no address, the help colour, and a press that explains instead
of downloading. A read that fails, or a list cut short, proves nothing about a
file, so the link stays a plain download. A press on a link to an unreachable
backend explains that too.

The share tool's own card - recognised by its name, never by a link quoted
in another tool's output - offers the download in its folded head, beside its
status, without growing the head or folding the card, and puts the file's card
under the result, named by the stored name rather than an engine's escaping
of it.

## Tests

- `python3 tests/shared_files_test.py`: what may be shared, the storage
  rules, both runtimes' routes, what every conversation holds and deleting
  from it, the controller's streaming relay against a
  real headless backend and a hostile stub, the bridge and its socket, the
  stdio MCP server, every driver carrying the bridge, and a fixture engine
  calling the bridge's MCP server through the real runner.
- `python3 tests/session_tasks_test.py`: shares moving to Main with a folded
  task, and gone with an unfolded one.
- `node tests/shared_files_ui_test.js`: the link rule, the reads, the
  unavailable state, the presses, the tool card's chips, a deletion's
  announcement and the Settings card over several backends.
- `python3 tests/console_browser_test.py --shared-files-only`: real layout on
  a desktop and a phone in both themes, real downloads checked byte for
  byte, and real presses in the Shared files sheet and the Settings card
  checked against the node's disk.

## Implementation notes

Files an agent shares as links that download are `puppy/shared_files.py` plus
the turn-bound `puppy/files_agent.py` bridge (`puppy_files`, one tool
`share_file(path, name?)`, like the browser, terminal and session bridges:
mode-0600 same-uid socket in a 0700 `data/files/`, `tool_turn_active`, refused
while `puppy_snapshot_busy`, with built-in `TOOL_INSTRUCTIONS` and an
[editable policy](agent-bridges.md#editable-guidance) in Codex's
`<puppy_files_policy>` block), passed as every driver's
`files_mcp` on every prompt turn, never a tool turn.

`share` copies one regular file (`resolve_source`: the raw execution cwd or
`temp_root()`; never `DATA_DIR` unless the cwd is inside it and the file inside
the cwd, never `terminal.cli_home_root()`, never a hidden entry directly in
`$HOME` unless the cwd is in it, never `SYSTEM_LOCATIONS`; `_open_source` walks
the resolved path with `O_NOFOLLOW` and matches dev/inode) into
`data/uploads/<sid>/f<32 hex>/<name>` (`FILE_ID`, 0700/0600, `O_EXCL`, fsynced;
`file_name` is the agent's name or the given path's basename, never URL-decoded,
Cc/Cf made `_`), one share at a time per session (`_session_lock`), reusing an
identical name+size+sha256 share - every byte read once at most: hashed while
copied, an untouched source known by its identity (`_identity`, remembered only
when `SETTLED_SECONDS` older than the read, for coarse clocks), earlier shares'
digests remembered in memory (`_known`, `KNOWN_SHARES`) and read once per
process otherwise, a duplicate copy dropped before its fsync, and the source
hashed first only when no copy would fit - capped by `MAX_FILE_BYTES` 256 MiB,
`MAX_SESSION_BYTES` 1 GiB and `MAX_TURN_SHARES` 20, and answers
`[name](puppy-file:<id>)` for the agent to write.

The copy counts in `uploads._active_uploads` until its thread ends (released
through `call_soon_threadsafe`, never by the waiting request). Not an upload id,
so never orphan-swept nor served by the upload routes; deleted with the session,
in backups with the uploads tree, moved to Main by `shared_files.adopt` in
`session_tasks.remove` when folding.

### Routes in code

Routes on both runtimes behind the additive `session-shared-files` capability:
`GET /api/sessions/{sid}/files` (list) and `GET|HEAD .../files/{id}` - only ever
`DOWNLOAD_HEADERS` (octet-stream, attachment with RFC 5987 name, nosniff,
`default-src 'none'; sandbox`, private no-store, CORP, no-referrer) through
`FileResponse`. `backends.proxy` streams these through `_proxy_download`
(`SHARED_FILE_PROXY_PATH`) with the controller's own download headers, failover
only before the backend answers, a mid-file failure closing the connection so it
never completes short; every buffered relay adds `RELAY_SAFETY_HEADERS`.

### The console in code

Deleting sits behind `shared-files-manage`: `POST .../files/delete` (`h_delete`
-> `remove` in `jobs`, under `_session_lock`, dropping the share's `_known`
entry) and `GET /api/shared-files` (`h_overview` -> `overview`, in `jobs` too, since it looks into every session's
folder); `listing` is the one shape of a session's list.

The console: `MD_URI_PATTERN` (DOMPurify 3.1.6's own rule plus `puppy-file`),
`decorateMarkdownLinks(root, source)` with a `{bid, sid}` source at the
assistant bubble, the task archive and a schedule run's answer (no source, an
incapable backend: words only), the shared-files section before
`PLAIN_CODE_LANGS` (`sharedFileRecord`, one batched list read per session,
`paintSharedFileLink`'s unavailable state, `sharedFileClick` explaining instead
of downloading), the share tool's card chips by `/share_file$/` on the tool name
(`sharedFileChipsInto`) and `toolIconNode`'s download glyph. `modalSharedFiles`
draws the same record (`record.sheet`), `noteSharedFiles` is the one place an
answer lands, `sharedFilesRemoved` the one place a deletion does - the window's
own and the event's, the second of which is no news - and
`SettingsView.sharedFilesCard` listens through `sharedFilesWatchers`.

See `tests/shared_files_test.py`, `tests/shared_files_ui_test.js` and the
console browser suite's `--shared-files-only` lane.
