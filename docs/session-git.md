# Git repositories

Every session row in the sidebar carries a branch mark between its pin and its
agent notes. It says two things: the session's working directory is inside a
Git repository, or it is not; and, inside one, whether that repository is
holding work - uncommitted changes, or commits no remote has - which turns the
mark orange, the console's warn tone, with the counts in its label. It is the
heads-up that there is something to commit or push here, and hovering an
orange mark says why: the branch, the changes sorted by what `git` would do
with them, and the commits no remote has. Clicking a repository's mark opens
its sheet, which lists exactly what those counts summarise - the paths and
the commits themselves - and acts on them: Push for the commits, Revert for
the changes.

## What is checked, and where

The answer belongs to the node that runs the session, because the directory
lives there. `puppy/session_git.py` looks for a repository the way `git`
itself does, without running it: from the working directory upward, a `.git`
directory holding a `HEAD` is a git dir, a `.git` file starting with `gitdir:`
is the gitfile of a linked worktree or submodule and counts when it names one,
and the walk stops at the filesystem root, at a mount boundary, or below a
`GIT_CEILING_DIRECTORIES` entry. A bare repository is not a work tree and does
not count. A directory that is missing or unreadable answers "could not be
checked" with the reason. No process runs for this part, so a directory whose
owner Git would call dubious still answers truthfully about what is on disk.

Inside a repository, the work state is the one thing `git` itself is asked, in
the same check:

- `changes` is the number of paths `git status --porcelain` lists - staged,
  unstaged and untracked alike, an untracked directory as one entry - for the
  whole work tree, whatever subdirectory the session sits in. Ignored files
  are not changes.
- `unpushed` is the number of commits on `HEAD` that no remote-tracking branch
  holds (`git rev-list --count <head-oid> --not --remotes`): a branch without an
  upstream is unpushed work like any other until some remote has its commits,
  and a commit pushed to any remote is pushed. It is `null` when the
  repository has no remote configured - there is nowhere to push to, so its
  commits are never a heads-up - and `0` on an unborn branch.
- The rundown behind those counts comes from the same `git status` call
  (`--porcelain=v2 --branch`, the stable format every `git` since 2.11
  writes): `branch` is the checked-out branch - an unborn
  one included - or `null` with `HEAD` detached, and `staged`, `unstaged`,
  `untracked` and `conflicts` sort the listed paths by what `git` would do
  with them. Each path is counted once: one staged and then edited again is
  staged, an unmerged path is a conflict whatever else it holds, so the four
  add up to `changes`.

Every `git` run is read-only and bounded: no prompt, no pager, no optional
index lock (`--no-optional-locks`, so an engine mid-turn is never blocked),
no file-monitor daemon left behind, and a 30-second limit that ends the whole
process group. A `git` that will not answer - not installed, timed out, or
refusing, as it does for a directory owned by another user - does not unmake
the repository: the record keeps `repo` true and carries the reason in
`error` instead of the counts, and the console shows the plain repository
mark with that reason in its label.

The answer is cached in memory, one record per working directory, never
persisted and outside every backup:

- A worker on each node re-checks every session's directory on the node's
  `git_check_minutes` timer (15 minutes by default, Settings → Timers).
- A directory no session payload has an answer for yet - a new session, a
  moved workspace, a fresh start - wakes the worker, so it is answered within
  moments rather than at the next scheduled pass. So does one that was
  unavailable and is back.
- Each look runs in a thread of its own, eight at a time, once the directory has
  shown that it answers; one on a [drive that does not](silent-drives.md) records
  that as its `error`, and a look that outlasts its drive ends with the same.
- Bringing a session into focus re-checks it at once: the console posts
  `POST /api/sessions/{sid}/git/refresh` when a session other than the one
  focused before is selected in the sidebar, activated as a tab, focused as a
  pane, or restored by a reload. Re-selecting the current session sends
  nothing, and a backend the health worker calls unreachable is never probed.
- Every finished prompt re-checks its session's directory: the turn may have
  edited, committed or pushed, so the runner asks the worker to look again
  the moment the engine's turn ends (`session_git.turn_finished`), whether
  it finished, failed or was stopped. A task's prompt does not: a task works
  in its own clone, which never changes the project's repository. The
  project's mark moves instead when a task's changes are applied to Main,
  and when its agent notes are written or removed through the console - both
  ask the same way (`session_git.request`). Compaction and undo touch no
  files and ask nothing.
- Directories no session uses any more are forgotten at the next pass.

A changed answer - the mark, a count, the branch or a kind - is published
with the session list, so every console sees the new mark and tooltip,
including consoles that did not ask.

## Wire contract

Both runtimes advertise the additive `session-git` capability and register the
refresh route in `register_execution_api`; a controller reaches a backend's
copy through the ordinary proxy. Every session payload carries the additive
`git` field:

| Value | Meaning |
| --- | --- |
| `null` | the node has not looked at this directory yet |
| `{"repo": true, "checked_at": <seconds>, "changes": <n>, "unpushed": <n> or null, "branch": "<name>" or null, "staged": <n>, "unstaged": <n>, "untracked": <n>, "conflicts": <n>}` | inside a Git work tree, holding that much uncommitted and unpushed work (`unpushed` is `null` with no remote, `branch` with `HEAD` detached; the four kinds add up to `changes`) |
| `{"repo": true, "checked_at": <seconds>, "changes": null, "unpushed": null, "error": "…"}` | inside a Git work tree whose state `git` would not read |
| `{"repo": false, "checked_at": <seconds>}` | not inside one |
| `{"repo": null, "checked_at": <seconds>, "error": "…"}` | could not be checked |

`POST /api/sessions/{sid}/git/refresh` answers `{"ok": true, "git": <record>}`
with a fresh record (404 for an unknown session). Concurrent refreshes of the
same directory share one inspection; a re-check asked for after a change (a
finished prompt, an apply) waits for an inspection already under way and
looks once more, so it never answers from a read that began before the
change. A record is published as changed when any of its fields moved - the
mark, a count, the branch or a kind - because each of them is something a
console draws. On the full runtime the refresh is left out of the snapshot
guard's mutation count - it changes nothing a backup could copy - while the
busy refusal during a backup or restore still applies.

## The sheet

Nodes advertising the additive `session-git-detail` capability also serve
`GET /api/sessions/{sid}/git`, the read behind the sheet a repository's mark
opens. It is one more inspection of the same directory - the same discovery,
the same `git status` and `rev-list` - that this time keeps what the record
only counts, and it answers

```json
{"ok": true, "git": <record>, "root": "<work tree>" | null, "detail": <listing> | null}
```

where `git` is the fresh record exactly as the refresh would answer it (and
the cache and every console's mark move with it, published when it changed),
`root` is the work tree the discovery stopped at - the directory holding
`.git`, resolved, which the listed paths are relative to whatever
subdirectory the session sits in - and `detail`, present when `git` read the
repository, is:

| Field | Meaning |
| --- | --- |
| `head` | the commit `HEAD` is at, `null` on an unborn branch |
| `upstream` | the branch's remote-tracking upstream (`origin/main`), `null` without one |
| `ahead`, `behind` | how far `HEAD` is from that upstream, `null` without one |
| `remotes` | the configured remotes, in `git remote` order |
| `paths` | the paths `git status` lists, in its order: `{"kind", "code", "path"}` plus `"from"` for a rename or copy - `kind` one of `staged`, `unstaged`, `untracked`, `conflicts` (empty for an entry kind Puppy does not know, still a listed path), `code` git's own two-column porcelain code (`M.`, `.M`, `A.`, `RM`, `??`, `UU`, …), and `path` exactly as git holds it, never C-quoted (`-z`) |
| `commits` | the commits on `HEAD` no remote-tracking branch holds, newest first: `{"hash", "subject", "author", "at"}` - the abbreviated hash git chooses for the repository, the subject, the author's name and the commit time in seconds |
| `more_paths`, `more_commits` | what the bounds cut: at most 500 paths and 200 commits are listed, and these count the rest |

Outside a repository `root` and `detail` are `null`; when `git` refuses,
`root` is still named and `detail` is `null`, the reason riding in the
record's `error` as ever. Concurrent reads of one directory share one
inspection, and a plain refresh that meets a listing inspection joins it -
a listing serves a plain check - while a read that meets a plain inspection
waits for it and looks once more. The read is a `GET`, so it never counts as
a mutation a backup would wait for; a restore refuses it like every other
read. The paths never enter the cache or a payload: the record the cache
keeps is exactly what the refresh answers.

The console opens the sheet from a repository's mark, which is a button
(role `button`, focusable, Enter or Space) only where the node advertises
`session-git-detail`; every other mark - no repository, not looked at yet,
could not be checked - stays a labelled image, and a press on it is a press
on the row. The sheet places its facts directly under its title in the
review sheet's voice, on that sheet's column and at its steps - the
work tree's root when the session sits below it, the branch (`main`, `main · no commits yet`, `HEAD
detached at 3f9c2a1`), the upstream with `up to date`, `1 ahead`, `2 behind`
or `1 ahead, 2 behind` (`not set` with remotes but no upstream, `no remote`
without any), the State in the mark's own tone (`Uncommitted and unpushed
work`, `Uncommitted work` or `Unpushed work` in the warn tone; `Nothing to
commit or push` or `Nothing to commit · no remote` in the ok tone; `Could not
be read · <reason>` in the bad tone), and when the node looked - then two
captioned lists on the review sheet's surface. **Changes** carries the count
and the kinds after a separator (`Changes · 3 · 1 staged, 1 unstaged, 1
untracked`, or `Changes · 0`)
and groups the paths as `git status` groups them - Staged, Unstaged,
Untracked, Conflicts - each path with the verb git would use for it
(`modified`, `new file`, `deleted`, `renamed` with `old → new`, `copied`,
`type changed`; a staged path edited again as `modified · edited since
staging`; a conflict as `both modified`, `deleted by them`, …; an untracked
path with none), the columns of one group aligned like git aligns its own.
**Unpushed commits** carries the count and which remote lacks them (`· 1 ·
not on origin`, `· 2 · not on any remote`, `· 0`, `· no remote`) and lists each
commit as its hash, subject and, in the help colour, author and time. A
clean repository says `Nothing to commit` and `Nothing to push`; one without
a remote, `No remote to push to`; what the bounds cut ends a list as `… and
40 more paths`. **History**, on nodes advertising `session-git-log`, is the
short log of everything on `HEAD`: its caption carries the total, its rows
are the unpushed list's own - each commit's abbreviated hash (in the colour
the facts' values take, the Upstream fact's `origin/main · 1 ahead`), its
subject at full strength, and its author and time in the help colour, on
the same three-column grid, the author and time stepping under the subject
on a phone - and it is read a page
of 100 at a time through `GET /api/sessions/{sid}/git/log?skip=N&limit=100`
(`{"ok": true, "total", "skip", "commits": [{"hash", "subject", "author",
"at"}, …], "more"}`; `limit` is 1 to 100, `skip` any count from 0, anything
else a `400`; git's refusal - no repository, a directory that is not there -
a `409` with its reason; an unborn branch a total of 0). The first page is
asked for once the sheet's read has answered, never before it; the next
whenever the list is scrolled to within 40px of its foot or the foot's
**Load N more** is pressed, one page at a time; a page that fails keeps
what was listed with `Could not read the history · <reason>` and **Try
again** at the foot; `No commits yet` is the foot of an empty log; a fresh
read (opening, Refresh, an action's answer) starts the history over and a
page from before it is dropped. The sheet reads on opening and on **Refresh** (one press, one
read, the button held while it runs), keeps the facts and captions from the
row's record until the read answers, hands the fresh record to the row so the
mark never disagrees with the sheet, keeps the last listing and reports
inline when a read fails, and is a dialog like the agent-notes editor: Back
closes it, Forward opens a fresh one for the session as it is then.

## The actions

Nodes advertising the additive `session-git-actions` capability also serve
the two writes behind the sheet's buttons, under `/api/sessions/{sid}/git/`:

- `POST …/push` sends the checked-out branch's commits where a push would
  go. That target is the branch's upstream (`branch.<name>.remote` and
  `.merge`) when it has one; otherwise `remote.pushDefault` if set, or the
  only remote there is. Puppy sets up tracking on a first push. With
  `HEAD` detached, without a remote, or with several
  remotes and nothing saying which, there is no target. The listing names it
  as the additive `detail.push_to` (`origin/main`, `null` when there is
  none), which is how the sheet knows whether to offer Push. The push is an
  explicit refspec (`git push origin main:refs/heads/main`), never forced;
  hooks run as they would from a terminal, and whatever credentials `git`
  finds non-interactively are the ones used - there is no terminal to prompt
  on and `GIT_TERMINAL_PROMPT` is off, so a push that would need one fails
  with `git`'s reason. A rejected push answers that reason too, taken from
  the rejected ref's own line (`[rejected] main -> main (fetch first)`).
- `POST …/revert` discards every uncommitted change in the work tree, from
  its root whatever subdirectory the session sits in: `git reset --hard HEAD`
  (a merge stopped on a conflict is abandoned with it; on an unborn branch,
  which has no `HEAD`, the index is emptied instead) followed by `git clean
  -fd` - untracked paths removed, ignored files kept because they were never
  part of the work, and a nested repository left alone as `git clean` leaves
  it. The session's own directory is put back if it went with them (an
  untracked directory the session was created in): empty, it is no change
  to `git`, and the session keeps a place to work.

With `session-git-checked-push` the console sends the sheet's `git.branch`,
`detail.head` (full commit id) and `detail.push_to` as `{branch, head, push_to}`.
These are checks only. The node derives the push arguments from Git. If the
branch, commit or destination label changed, it refuses with `409` and asks
for a refresh. Older consoles can still send `{}` or no body, in which case
the node checks against its own fresh read at the start of the request.
Malformed checks get `400`. The console sends `{}` to older nodes, which
still require an idle project for both actions.

Both answer exactly what the read answers - the fresh `git` record (the
cache and every console's mark move with it), `root` and `detail` - plus
`pushed` (`{"to": "origin/main", "commits": 2}`) or `reverted`
(`{"changes": 3}`) counting what the action took off the record (a nested
repository a revert leaves alone stays counted). An action refusal is a `409`
with its reason: a task's copy (reviewed and applied from Main, never pushed
or reverted), a session mirroring another node's project (acted on there),
Puppy draining, no repository or one `git` would not read, `Nothing to push`
/ `Nothing to revert`, a detached `HEAD` or no target for a push.

Both actions take the same lock as a task apply, keyed by the work tree's
real root. Neither runs alongside task preparation or apply. Prompts sent
or resumed during either action wait for it to finish. A running turn or
an unpaused prompt or tool queued anywhere in the project blocks Revert.
It permits Push only when a fresh status under the lock finds no staged,
unstaged, untracked or conflicted paths anywhere in the work tree. Ignored
files do not count. In an idle project, including one with only paused
prompts, Push can still send commits while the user has local edits.

A push honours the `operation-cancel-v1` header: cancelling ends
`git`'s process group while it still runs, and once it has succeeded the
operation commits so a late cancel cannot misreport it. Ownership outlives a
caller that disconnects, so a closed tab never abandons a push halfway;
while either runs the node counts as busy for backups and upgrades like a
task apply, and both count as mutations a backup waits for. Each command is
bounded by `ACTION_TIMEOUT` (300 seconds) rather than the reads' 30.

In the sheet, Push - the primary - stands beside Close and Refresh at the
end of the button row exactly while `unpushed` is above zero and the read
named a `push_to`; Revert stands on the row's other side, in the danger
tone, exactly while `changes` is above zero (on a phone the four make two
lines of two: Revert and Close, then Refresh and Push). Push is one press one
request; Revert asks first, with a destructive confirm ("Revert 3 changes?"
over the work tree's path, saying which kinds go, that untracked paths are
deleted and ignored files kept, that a merge is abandoned when a conflict is
among them, and that it cannot be undone; Cancel has first focus). The
answer lands like a read's - the facts, the captions, the lists and the
buttons move together, the row's mark with them - with a toast for what was
done ("Pushed 2 commits to origin/main", "Reverted 3 changes"); a refusal or
a failure stays inline in the sheet; a push cancelled from the operation
dialog is followed by a fresh read, because what it managed is unknown. The
row is held while any request runs, and focus returns to the pressed button
afterwards, or to Close when the press removed its own button. A node
without the capability shows Close and Refresh alone.

The console draws the mark only for nodes that advertise the capability: a
repository at full strength like present agent notes, in the warn tone when
`changes` or `unpushed` is above zero, no repository as the same faint
outline, and an unanswered or unreadable directory faint with the reason in
its label. The label carries the counts ("Git repository · 3 uncommitted
changes · 1 unpushed commit", "… · nothing to commit · no remote", "… ·
nothing to commit or push"). An orange mark also carries a tooltip - the
console's own bubble, on hover - saying why in a few lines: one naming the
work and the branch holding it ("Uncommitted and unpushed work on main",
"Unpushed work on a detached HEAD"), then one for each cause that applies -
the changes with their kinds ("3 changes · 1 staged, 1 unstaged, 1
untracked", listing only the kinds with anything in them) and the commits
("1 unpushed commit"). A plain mark carries no tooltip; its label already
says all there is. A node from before the work state answers a repository
without `changes`/`unpushed`, which the console reads as a plain repository,
never a heads-up; one from before the rundown answers counts without the
branch or the kinds, and the tooltip says only what it knows ("Uncommitted
work" over "3 uncommitted changes"). A repository's mark is a button that
opens the sheet where the node serves its read (see above); the other marks
are labelled images, and a press on one of those is a press on the row.

## The timer

`git_check_minutes` is one more key in the exact-shape `config.timers` map
(default 15, 1 to 10080 minutes), served and edited through the existing
`timer-settings` `GET`/`PATCH /api/timers` like the other backend timers, and
included in backup archives. Changing it wakes the sleeping worker so the new
interval applies at once. Settings → Timers shows it under Backend checks; a
backend from before this timer serves the other six and keeps them editable,
with the Git row disabled for it, and fleet propagation of the value skips
such backends.

## Existing installations and backups

Config and snapshot import require the complete current config shape. No
runtime migration, missing-field defaults, or previous-shape compatibility is
provided. Before applying this persisted-shape change to a running
installation, the operator must manually edit **each in-scope node's private
config.json**:

- Add `"git_check_minutes": 15` (or another whole number of minutes from 1 to
  10080) inside the existing `timers` object, preserving its other six fields.

A node started without it refuses to start (`config.timers is missing
git_check_minutes`), and a backup archive exported before this change is
refused without altering live data. New installations initialize the
complete shape directly. Take a fresh backup after updating the live
configuration.

## Implementation notes

The Git mark is the branch between a sidebar row's pin and its notes:
`puppy/session_git.py` owns it on every node (registered in
`register_execution_api` behind the additive `session-git` capability) and says
two things - the session's working directory is inside a Git work tree, or it is
not; and, inside one, whether the repository is holding uncommitted or unpushed
work, the heads-up that turns the mark orange (`warn`, the console's one warn
tone) with the counts in its label and the rundown in its hover tooltip.

Discovery is `inspect(cwd)`: a `.git` directory holding `HEAD` or a `gitdir:`
gitfile naming one, in the directory or a parent, stopping at the filesystem
root, a mount boundary or a `GIT_CEILING_DIRECTORIES` entry - never a `git`
process, so ownership rules cannot turn a repository into "no repository". The
work state is the one thing `git` itself is asked, in the same inspection
(`work_state`): `changes` is the number of paths `status --porcelain` lists
(staged, unstaged, untracked; an untracked directory as one; the whole work tree
whatever subdirectory the session sits in) and `unpushed` the commits on HEAD no
remote-tracking branch holds (`rev-list --count <head-oid> --not --remotes`; `null`
with no remote configured, 0 on an unborn branch); the same `status` call
(`--porcelain=v2 --branch`) gives the rundown beside them, `branch` (the
checked-out branch, `null` with HEAD detached) and the `DETAIL_KEYS` kinds
`staged`/`unstaged`/`untracked`/`conflicts`, each path counted once so they add
up to `changes`.

Every run is read-only, non-interactive, `--no-optional-locks` (an engine
mid-turn is never blocked), `core.fsmonitor=false`, its process group ended at
`GIT_TIMEOUT`; a git that refuses, is missing or times out keeps `repo` true and
puts the reason in `error` beside `null` counts - never a plain "no repository",
never a heads-up.

### Checking

The answer is cached in memory per directory, never persisted or backed up: the
worker re-checks every session's directory on the node's
`timers.git_check_minutes` (default 15, edited with the other backend timers,
`settings_changed()` re-aims the sleeping worker), `record(cwd)` on a session
payload wakes it for a directory nobody has looked at, `request(cwd)` makes its
next iteration look again at one directory something on this node changed - and
does so with `fresh`, so an inspection that began before the change finishes for
its own callers and a second one answers the request - `turn_finished(session)`
is the runner's call at the end of every prompt that ran the engine (in the
turn's finally block after the post-turn barrier, never for a tool turn, and
never for a task: its clone is not the project, whose mark moves when the task
is applied - `session_tasks.review` requests Main's directory - or its notes are
written - `agent_notes.h_put` requests it), `POST
/api/sessions/{sid}/git/refresh` re-checks one session at once (concurrent
refreshes share one inspection; the full runtime's `state_change_guard` leaves
it out of the mutation count because it changes nothing a backup copies),
directories no session uses are forgotten at the next pass, and a changed
record - mark, count, branch or kind - is published with the session list.

### The mark

Every session payload carries the additive `git` record (`null` until looked at;
`{repo, checked_at}` plus `changes`/`unpushed` and the rundown for a repository;
`error` when `repo` is null or the counts are, with no rundown). The console's
`sessionGitMark` draws only what the record says; `sessionGitWork` turns the
counts into the warn state and a repository without counts (an older node) or
with `error` is a plain repository; `sessionGitTip` is the orange mark's
`title` - the shared `#tip` bubble keeps its line breaks - one line naming the
work and the branch, then the changes with their kinds ("3 changes · 1 staged, 1
unstaged, 1 untracked", kept short enough for the bubble's width) and the
unpushed commits, only what the record says, and a plain mark carries none -
`sessionGitFocused` posts the refresh once per change of focus (sidebar
selection, tab activation, pane focus, reload; never an unreachable backend; a
failure changes nothing) and lands the answer through `sessionGitAnswered`,
`sessionGitSame` treats a changed count, branch or kind as a changed record, and
`sessionGitIcon` is the third glyph on the pin's grid.

### The sheet in code

A repository's mark opens its sheet: on the notes control's focusable-span
vocabulary it is `role=button` (Enter/Space, pointerdown/contextmenu stopped, in
the row's dragstart guard, the pin/notes hover, focus and press rules) exactly
when the record says `repo` and the node advertises the additive
`session-git-detail` capability, and a labelled image - a press on it a press on
the row - otherwise. `GET /api/sessions/{sid}/git` (`session_git.detail`,
registered beside the refresh) is one more inspection with `listing`:
`inspect(cwd, listing=True)` adds the work tree's `root` and the `detail`
`work_state` reads from the same `status --porcelain=v2 --branch -z` call
(`_parse_status`: the header's oid/branch/upstream/ahead/behind and one `(kind,
code, path, origin)` row per listed path, exact under `-z`) plus `git log <head-oid>
--not --remotes` (`_commits`: hash, subject, author, time, NUL-framed), bounded
by `DETAIL_PATHS`/`DETAIL_COMMITS` with `more_paths`/`more_commits`; the cache
keeps the record alone (`_store` strips `_LISTING_KEYS`), the fresh record is
stored and published like a refresh, and `_check`'s `listing` flag (the
`_listing` set) lets a listing inspection serve a plain check while a plain one
is waited out and repeated for a listing. The count and list both use
the commit id from the status header so a commit made during the read
cannot move either past the tip the sheet names.

`modalSessionGit` is the sheet: the facts directly under the title at the shared
modal header's 12px step, with no session name or location intro.
`.session-git-facts` carries no margin of its own in the sheet's flex column.
The facts use the linked-workspace sheet's voice and the lists use the review
sheet's list surface (`.session-git-list`, in the scrollbar inset list): the
row's record paints the facts and the captions at once, the read fills the root
(only when it differs from the session's directory), the upstream, the paths
grouped by kind (`SESSION_GIT_KIND_NAMES`, per-group grid columns,
`sessionGitWhat` wording git's codes -
`SESSION_GIT_VERBS`/`_SINCE`/`_CONFLICTS`) and the commits (hash, subject,
`author · fmtStamp`, stepping under the subject at the 560px breakpoint),
`sessionGitState` is the State fact's wording and tone (`sessionGitHeadline`
shared with the tooltip), the answer lands on the row through
`sessionGitAnswered` before the held session object so a changed record redraws,
Refresh is one press one read, a failed read keeps the last listing with the
error inline, and the dialog's `reopen` is `navigationSessionDialog`.

### History

Under the two lists stands the History, behind the additive `session-git-log`
capability: the short log of everything on HEAD, read a page at a time through
`GET /api/sessions/{sid}/git/log?skip=&limit=` (`h_history` → `history()` →
`_log_page` in a thread: `rev-list --count HEAD` for the `total`, `_commits(cwd,
"HEAD", skip=, limit=)` for the page - the same NUL-framed reader the unpushed
list uses, its bound resolved at call time so tests can patch `DETAIL_COMMITS` -
and `more`; `LOG_PAGE` 100 is the most a page holds, `skip`/`limit` outside
their bounds a 400, git's refusal a 409, an unborn branch a total of 0; the read
is a GET and so outside the mutation count).

In `modalSessionGit` the section is drawn only where
`backendSupportsSessionGitLog` says the node serves it: `fillHistory` draws the
commits read so far through the unpushed list's own `commitRow` on one
`.sgl-commits` grid (the hash in `.sgl-hash`, which takes the facts' value
colour - `--txt2`, the Upstream fact's "origin/main · 1 ahead" - in both lists,
the subject at full strength, `author · fmtStamp` in `.sgl-meta`, stepping under
the subject at the 560px breakpoint), so the two commit lists read as one,
inside a list carrying `session-git-log` (an identity for the tests, no styling
of its own), with the foot (`renderHistoryFoot`: `Loading…`, `Load N more` as a
`.sgl-load` button in the quiet text-action voice, `Could not read the history ·
<reason>` with `Try again`, `No commits yet`); `loadHistory` asks for the next
`SESSION_GIT_LOG_PAGE` commits from `history.commits.length` on when the list is
scrolled to within `SESSION_GIT_LOG_NEAR` of its foot or the foot is pressed,
one page in flight at a time, appending rows to that grid in place so the
reader's scroll position holds; `restartHistory` in `land()` starts the history
over on every read and bumps `historyGeneration`, which drops a page that
answers for a history since replaced; the first page is asked for from `land()`,
never before the read.

The console browser suite's Git lane patches `_log_page` with `demo_log` (250
invented commits an hour apart down from a fixed moment, the newest's subject
long enough to wrap), measures the rows against the unpushed list's grid, and
reads the next page by a real wheel scroll; the sidebar suite's sheet section
covers the rest.

### Push and Revert

The sheet's Push and Revert are the module's only writes, behind the additive
`session-git-actions` capability: `POST /api/sessions/{sid}/git/{push|revert}`
(`h_action`, `@operations.cancellable`, run through
`session_tasks.durable_workspace_operation` so a closed tab never abandons a
push) → `act()`, which refuses a task's copy, a mirrored workspace and a
draining Puppy, takes one fresh listing look for the root and the refusals (no
repository, git's refusal, nothing to push/revert), then runs the action inside
`session_tasks.workspace_operation`. Only Push passes `for_push=True`,
so it learns whether the project is busy after acquiring the lock while
Revert keeps the ordinary idle check. On success it calls
`operations.commit()` and answers one more fresh look stored and published like
a refresh plus `pushed` (`to`, `commits`) or `reverted` (`changes`).

`_push` checks the tip, branch and `_push_label(_push_target(...))` again
under the lock. On an idle project it pushes the branch by name and uses
`--set-upstream` for the first push. A running turn can still commit after
the check, so a busy push uses `<head-oid>:refs/heads/<destination>`.
A later commit stays local and does not reduce the reported push count.
Git cannot infer the local branch for `-u` from an object id. After a
successful first push Puppy uses `git branch --set-upstream-to` on the
original branch if it still lacks a merge ref. A failure to configure
tracking is logged and the push remains successful.

`_revert(root, cwd)` is `reset --hard HEAD` (or
`read-tree --empty` on an unborn branch) then `clean -fd` from the root - never
`-x`, so ignored files (Puppy's own `data/`) survive, never `-ff`, so a nested
repository does - and puts the session's own directory back if the clean took
it.

Every action command goes through `_action_git` (`operations.run_process`,
`ACTION_TIMEOUT` 300 s, the group ended on cancel or deadline). In
`modalSessionGit`, `renderActions` keeps a button in the row exactly while it
applies (`canRevert`: changes > 0; `canPush`: unpushed > 0 and
`detail.push_to`), Push `btn-pri` last and Revert `btn-danger` first with
`margin-right:auto` like the engine-defaults Reset, Refresh a plain button; on a
phone the quantity selector in `app.css` makes four buttons two lines of two.

Push is one press one request through `operation: "Pushing"` (a cancel is
followed by a read); Revert goes through a destructive `modalConfirm` naming the
count, the branch, the kinds and the root; `begin`/`end` hold the row and return
focus to the pressed button or to Close when it is gone; success is an `ok`
toast ("Pushed 2 commits to origin/main", "Reverted 3 changes"), a refusal stays
in `.form-error`. See the actions section of `tests/session_git_test.py` (real
bare remote, both runtimes, the cancel) and the sidebar and console browser
suites.

### The timer in code

The Timers card's `TIMER_OPTIONAL_KEYS` lets a backend from before the timer
keep its other six editable with that row disabled and left out of fleet
propagation. Adding to `config.timers` is a persisted-shape change: the operator
adds the key to every node's `config.json` by hand. See
`tests/session_git_test.py` (real scratch repositories, the listing, git's
refusals, the sheet's route and its coalescing on both runtimes, and
fixture-engine turns through the runner) and the sidebar suite's Git mark,
tooltip and sheet sections.
