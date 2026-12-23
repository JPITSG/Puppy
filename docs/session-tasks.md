# Tasks within a session

**Enable tasks** in Main's session menu or its sidebar context menu controls
Tasks for that session, independently of **Show status bar**. Tasks start enabled;
turning them off hides the conversation strip. The setting follows the session
across consoles and restarts and is included in backups. Remove every task
conversation before disabling Tasks, including finished tasks whose tabs were
hidden. Hiding a tab alone does not close its conversation or stop its work.

**Show status bar** is likewise the session's setting: Main and every task
tab show or hide their head strips together. The row in a task's own menu
sets Main's setting, and the sidebar's context menu on the session is the
way back once the strips - and the menu buttons they carry - are hidden. A
task's session payload and list row report Main's value; a `show_meta` write
aimed at a task is refused (409), because only Main's row is ever read.

Open a session and select **+ Task** beside **Main**. The task box is the chat's
own prompt box: `@` offers Main's browsers, terminals, sessions and a spawn,
images and files can be pasted, dropped or attached with **+**, Enter starts the
task and Shift+Enter breaks the line. Attached files are copied into the task's
own storage as it starts, so they belong to the task like any message's
attachments; a picture marked up in the box brings the picture under its marks.
Optionally name the task; left unnamed, it takes its prompt's
first line, or - with Session titles configured and **Generate a title from
the task** left on - a title a model writes from the prompt, which replaces
that first line when it arrives (see [Session titles](session-titles.md)).
The engine initially follows Main, even
if another task tab is selected. Model, effort and permissions start with that
engine's saved defaults on the selected backend. Adjust any of them
before starting; these choices apply only to the new task. Switching engines
loads that engine's saved defaults, and effort choices follow the selected model.
Preparation, review, refresh and the checks before applying can be cancelled
through the shared progress dialog on backends advertising `operation-cancel-v1`.
Cancellation waits for copy/Git cleanup and never starts a task prompt. Once
applying or refreshing files or dispatching conflict resolution begins, that
step must finish; a running task has its own Stop control.

That dialog says what the preparation is doing, on one line with the time taken
so far: the session's other task work it waits for, the engine's model check,
Main's repository and (beside a working turn) its uncommitted changes, then the
copy - **Reading**, **Packing** and **Copying Main's Git history**, **Checking
the copied history**, **Checking out Main's last commit**, **Copying Main's
working files**, **Recording the copy's starting point** - with git's own figures
for the clone (its `--progress`, read in an untranslated locale) and file counts
for the copy. The clone is nearly all of the wait on a large project: git packs
the history anew for each copy, so a repository holding thousands of loose
objects, or large binary files, spends its time there rather than on the disk.
Packing counts what is left instead of a percentage, because a handful of large
files take most of that step while git's own figure stands at 99%. A refresh and
a conflict snapshot copy Main the same way and say the same steps.
The task opens in its own inner tab; create another to work on a second
feature concurrently. Every device adds tasks beside Main when it receives the
session list, including tasks created while that device was away and tasks that
have already finished. Discovery keeps the selected conversation and appends
new tabs in creation order after any saved tab order.
Tasks inherit Main's Fast setting when keeping its engine,
plus bounded recent conversation excerpts. Each task
keeps its own conversation, draft, message queue, approvals and Stop control.
Sending a message targets the selected conversation. Each tab shows the
conversation's dot (spinning while it works) and the task's state; hiding a tab
with its close mark never stops the task. A tab stays visible until explicitly
hidden on that device or the task is removed; hiding is remembered across reloads
and does not hide it on other devices. Reopen hidden tabs from the **Tasks**
sheet, opened by the button at the right of the strip. Between that button and
**+** stand the selected task's own two verbs, shown only while a task is
selected, never for Main: the eye opens **Review changes** - the sheet the
task's menu row and the Tasks sheet open - and is greyed exactly when that menu
row is, since a task still running, queued, starting or held has nothing to
review yet; the bin removes the task through the same **Remove task** confirm
as the task's menu and the sheet's **Remove**, and is greyed while the task
cannot go yet - while it is running, waiting for an approval or queued - so a
task the node reports working again greys both verbs where they stand. Both
name the task in their hover, and the bin, the strip's one destructive verb,
turns red under the pointer like the menu's row; greyed, it takes no tone. The
sidebar lists the parent once; while Main is idle its activity slot reports
working tasks or an approval waiting for input. Task links and search results
open the corresponding inner conversation.

Drag task tabs to reorder them beside Main, using the workspace tabs' same drag
card and sliding animation. Main stays first. Reordering keeps the selected
conversation and saves the open-tab order in this browser across reloads;
reopened hidden tasks join the end. Tasks stay within their own session strip
and do not create workspace splits. Like the workspace tabs' strip, an
overflowing task strip scrolls sideways while the dragged tab is held near
either end or past it, over the strip's buttons, and a tab let go there lands
at the end it reached. Touch keeps the same horizontal swipe behavior as
workspace tabs.

The **Tasks** sheet lists every task with its state, latest answer and the
**Open**, **Review changes** and **Remove** actions, without scrolling Main's
chat. Review stays visible but disabled while a task or its queue is working and
becomes available as it finishes; a task's own menu offers the same review.
Remove is disabled exactly while the strip's bin would be greyed for that task:
a running or queued task must be stopped first.
**Review changes** shows the changed files and a coloured diff; **Apply to Main**
applies that task's delta to Main's working files. A review reads the task copy
through a private Git index, so it never stages files behind the engine's back.
This does not commit or deploy. It checks that the reviewed delta is still current
and refuses overlapping changes that cannot apply cleanly. Applied tasks can be
continued; the next review contains only changes since their last apply. Review
and apply again after resolving conflicts in the task or Main. Main does not
silently synchronize changes back into already-created task copies.

**Refresh from Main** sits immediately below **Review changes** in a task's
menu on backends advertising `session-task-refresh`. Use it after discussing a
task, before making its code changes, to continue on Main's latest files. It
captures the Main session's current local repository, whatever its branch or
subdirectory, including uncommitted changes, force-tracked ignored files and
nonignored untracked files. It does not fetch a remote branch. The task keeps
its directory, conversation, native engine session, settings, attachments and
draft. The task's current branch (or detached HEAD), index and review baseline
advance to the captured snapshot; subsequent reviews contain only new task edits.
Previously opened reviews must be refreshed before applying.

The task must have no changes since its review baseline and no staged edits,
including a staged edit hidden by restoring its working file. Running tasks,
queued or held work, unresolved Git conflicts and missing working copies are
refused. Main and other sessions using the source project must also be idle.
The command shares creation/apply's project guards and snapshot rules, including
the file/size limits and symlink/submodule restrictions. It retains ignored
local artifacts and refuses overlapping incoming paths instead of overwriting
them. An unchanged Main is a no-op. External editors remain the user's
responsibility, as with creation and apply.

A successful refresh appends a notice to the task's transcript. Its next ordinary
model turn receives a reminder that earlier file reads may be stale and that it
must re-read relevant files before editing, with a bounded list of changed paths.
The reminder survives restarts and failed turns until an ordinary turn succeeds;
maintenance actions such as compact do not consume it. Refresh does not start an
agent turn. Browser Back/Forward never repeat the refresh command; Back on its
delayed progress dialog uses the shared cancellation contract.

The review sheet's **Fold into Main after applying** checkbox is on for each
new review. When enabled, a successful apply (including **Mark as reviewed**)
keeps the condensed conversation in Main and removes the task and its private
working copy, using the same folding flow as **Remove task**. Its open tab and
the Tasks sheet close, and Main takes focus. A failed apply or a conflict
resolution follow-up leaves the task in place. If applying succeeds but folding
fails, the dialog reports that distinction and offers **Retry folding** without
applying the changes again.

The review sheet's **Resolve conflicts** switch is on for each new review.
When enabled, a conflicting **Apply to Main** sends one follow-up prompt to
that task's existing agent conversation. Puppy supplies snapshots of the old
baseline, the reviewed task, and Main's latest working files. The agent uses
the task's current engine settings, normal permissions and model quota to
reconcile both sets of changes inside the task copy. It may also inspect live
Main read-only when needed. Main is untouched by this
resolution attempt. Review the updated diff and apply again when the agent
finishes; the switch never approves unseen changes or starts an automatic
retry loop. Stop and approvals work as they do for other task turns. An engine
failure or an unresolved conflict may still need your input. Only a task set
to **Apply to Main when done** (below) is applied without that second review.

Applies to the same repository run one at a time, including when separate Main
sessions point to it. A later apply checks the files left by earlier applies;
if it conflicts, its resolution snapshot includes those changes. Main stays
available while agents resolve in their own copies. Another task or an external
editor can change Main again before the next apply, so another explicit review
and resolution may be necessary. Stale reviews, busy sessions, missing copies
and other operational failures do not trigger agent follow-ups.

The shared task guidance authorizes read-only inspection of Main when resolving
conflicts or source drift, including manual follow-ups such as “fix the drift.”
It supplies Main's current working-directory path on every turn, so the agent
does not need a separate user confirmation or a manually provided snapshot.
Engine permissions still apply. Supplied snapshots remain the preferred inputs;
the automatic resolution prompt also supplies Main's repository root and keeps
the pinned snapshot as the review baseline if live Main changes again. All edits,
generated files, Git writes and test runs stay in the task copy. Git inspection
of Main uses `--no-optional-locks` to avoid incidental index writes.

**Remove** asks whether to keep the task's conversation. The choice is one
checkbox that starts on: Puppy folds a condensed copy of the conversation into
Main's transcript as a single collapsible card at the point of removal, then
deletes the task and its working copy. The card carries the task's prompt,
outcome, engine, timestamps, the files its applies wrote into Main, files it
changed but never applied, and the exchange itself: every prompt and answer in
full, side questions with their answers, tool calls as one-line summaries,
errors and engine switches, without a size cap. Thinking, tool results and
turn results are not kept. A failed or stopped task folds the same way while
the box is on; turning it off removes the conversation permanently. The card is
searchable under Main and readable through the session tools; a folded task
cannot be reopened, continued or undone. Main's model is not told about folded
tasks unless **Model sees folded tasks** in Main's session menu is on, in which
case the newest folded tasks and their final answers are named at the start of
each of Main's turns. That setting is off by default, follows the session across
consoles and restarts, and is included in backups. Nodes without this version
keep the plain remove.

Main must use a local project directory on its executing node; linked remote
workspace mirrors are not supported for tasks yet. Each task uses an independent local Git clone in a Puppy-owned scratch workspace.
Its engine reads the notes of that clone and none from the folders above it, even when Puppy's data
directory sits inside Main's own project (`drivers.base.own_folder`).
It starts with Main's working files, including uncommitted changes and nonignored
untracked files. Untracked ignored files/dependencies are omitted; root AGENTS.md and
CLAUDE.md are retained. Submodules and absolute or outside-project symlinks are
refused. Each source snapshot is bounded to 50,000 files / 512 MiB, reviews to
64 MiB, and each session to 64 tasks. Main and other Puppy sessions working in the
source directory must be idle during refresh and apply. Other isolated tasks can
continue running. External editors remain the user's responsibility; these
working copies are not an OS security sandbox.

Paused prompts in Main or another session on the project leave its files
available for task creation, refresh, sync and manual or automatic apply.
Settings changes and engine switches waiting alongside them stay in the
queue. A prompt resumed during an operation waits for the project lock.
The task's own queue must still be empty for review, refresh or apply.

Creation does not wait for an idle project when Git says its work tree has no
uncommitted changes. While a turn runs or an unpaused prompt or tool waits in
the project, a fresh look at the repository (the Git mark's own check,
published like a focus refresh) decides: with nothing staged, unstaged or
untracked, the task starts from the last commit. Only this local state counts;
whether a remote holds the commit makes no difference. Git checks that commit
out into the clone itself, so a file the running turn is writing is never read;
only an ignored root AGENTS.md or CLAUDE.md is copied from Main, and the
checkout is held to the same file, size and symlink limits. A repository Git
could not read, or one with no commit, keeps the refusal, which names the cause.
An idle project is still copied from its working files, uncommitted changes
included, and no look is taken for it.

With uncommitted changes the last commit is not what Main holds, so the task
starts from it only when asked to. The refusal (409) carries `uncommitted`:
the look's `changes`, `branch`, `staged`, `unstaged`, `untracked` and
`conflicts`, and the `commit` (short hash) and `subject` it would start from.
On backends advertising `session-task-from-commit` the **New task** dialog
turns that into an offer over itself - **Start from the last commit?**, naming
the changes, their kinds and branch, and the commit, with Cancel focused - and
**Start from last commit** sends the same request again with
`leave_uncommitted: true`; Cancel leaves the refusal on the form. The task
then starts exactly as it does from a clean project, from the commit the
clone checked out: none of Main's uncommitted work is read, and its working
files and index are never written. Main's `session_task` row reads `Task started: <name> · from
the last commit <hash>, without Main's <n> uncommitted changes`, the task's
own conversation opens with a `session_task` row `Started from Main's last
commit: <hash> <subject> · Main's <n> uncommitted changes are not in this
copy`, and its first-turn excerpts open with a note telling its agent what
the copy lacks and not to recreate work it cannot find. Should Main commit
while the copy is made, that newer commit is named and what Main still holds
is counted again; nothing is noted when that commit took everything. An idle
project with `leave_uncommitted` is copied whole as usual. The changes left
out reach the task only once Main is idle - through **Refresh from Main** while
the task has no changes of its own, or its agent's `sync_main`; an apply writes the task's changes beside them, and a change to the same lines
is an apply conflict (with **Resolve conflicts**, a follow-up for the task)
or a merge round under **Apply to Main when done**, never an overwrite.
`new_task` from Main's agent always passes `leave_uncommitted` and its answer
names the commit and the changes left out. No persisted shape changed: the
note lives in the task record's existing `context` text and in transcript
rows.

## Apply to Main when done

**Apply to Main when done** hands a task's last step to Puppy: once one of the
task's turns ends successfully, with nothing left in its queue, and Main is
idle, Puppy applies the task to Main the way the review sheet's **Apply to
Main** with **Fold into Main after applying** would, folds its conversation
into Main and closes it. It starts unchecked each time you open the **New task**
dialog. Turn it on there, in the task's own menu (right under **Refresh from
Main**), through Main's agent (`apply_when_done`), or from inside the task,
where the agent sets it for itself when you ask it to merge into Main once it
is done (**Apply when done** in the task's `@` menu inserts `@Apply when done`
for that). Backends advertise it as `session-task-auto-apply`.

How an apply goes:

1. The task's delta since its review baseline is computed as for a review. An
   empty delta - the task changed nothing, or its changes were applied
   already - is folded straight away, without an apply row.
2. When that patch still applies to Main's files as they stand, it is applied
   (`git apply`, never touching Main's index), the next baseline is the
   task's tree, and Main's transcript gets **Task changes applied
   automatically** with the file list the fold keeps.
3. When Main has moved under the task, Puppy snapshots Main's working files
   into the task's repository and lets Git make a real three-way merge
   (`git merge-tree --write-tree`, Git 2.40 or newer) of Main's newer changes
   with the task's, in that repository alone. A clean merge is applied as the
   difference between the snapshot and the merged tree - Main's own changes
   can never be undone by it - and the row says it was merged with Main's
   newer changes.
4. Where both sides changed the same lines, Puppy writes the merge into the
   task's copy as `git merge` would: merged files in place, conflicted files
   with standard markers labelled `refs/puppy/sync/task` and
   `refs/puppy/sync/main`, and their stages unmerged in the copy's own index.
   The review baseline moves to Main's snapshot, so the task's diff stays its
   own changes. Puppy then sends the task's agent one follow-up naming the
   conflicted files and how each conflicts, and asks it to resolve them, `git
   add` them, run its checks, and to switch Apply to Main when done off if it
   cannot resolve them safely. Main's transcript shows **Resolving conflicts
   with Main in task** with the round, and the task's transcript the merge.
5. When that turn ends successfully, the task is tried again from step 1. A
   copy that still has unmerged files, or added lines still carrying Puppy's
   own markers, is never applied: the next round asks for them again without
   merging again. Each round is one follow-up; after eight rounds Puppy turns
   the switch off and says so in Main (**Task not applied automatically**), as
   it does for a missing copy, a refused patch or a failed merge.

Several tasks set to apply when done settle one at a time per repository, and
every Main by itself: one whose apply is held up - by a drive that stopped
answering, say - holds up no other. Each
pass of the worker takes Main's finished tasks in the order they finished,
applies every one that fits or merges cleanly first, and only then starts
conflict rounds, each against Main as the others left it - so tasks touching
the same files cost the fewest rounds their overlaps allow, and a task whose
resolution meets newer changes from another simply gets another round.

Main is never written while any turn works in its project, and new turns there
wait while an apply runs. The one exception is Main's own agent waiting for a
task through the task tools' `wait`: its engine is blocked on that very call,
so Puppy may apply then, and the wait cannot return until the apply is over.
A task whose turn fails or is stopped waits for a successful one; held
messages wait for you. A task with the switch on shows an arrow turning into
Main (↳) on its tab and reads **Resolving** during a conflict round,
**Applying** once finished, or **Waiting** while Main is busy; the Tasks sheet
carries the same line. Switching it off leaves the task as it is for an
ordinary review.

## Task tools for agents

Every prompt turn of a session with Tasks on gets the task MCP bridge
(`puppy_tasks`, advertised as `session-task-agent`), and so does every task's
turn, with a different set of tools. Its editable policy is Settings → System
prompt → **Task guidance** (`system_prompt.tasks`).

In Main, the agent can list the session's tasks with each one's phase -
working, resolving conflicts with Main (round n of 8), waiting for an
approval, queued, held, finished with changes not yet applied, applied,
stopped or failed - and whether it applies to Main when done; read a task's
conversation a page at a time; see its changed files, its diff - or one
file's - and whether the changes would apply to Main as it stands; and, at the
user's request, create a task (`new_task`, engine, model and effort refused with
the valid values rather than replaced), send a task a message, stop it, refresh it from
Main, set it to apply when done, or remove it (folded by default; a task with
changes not applied to Main is refused unless the user wants them discarded).
`wait` blocks for up to five minutes per call - less where the engine
allows a tool call less: Puppy tells Codex how long the task bridge's calls
may last, OpenCode's minute is kept going by progress notifications, and
Claude Code sets no such limit - until the named tasks are finished,
applied, or folded into Main and closed. It wakes for every change Puppy
publishes to the session list, returns early for a task that needs someone
- an approval, held messages, a stopped turn, or a task that will never fold
because it is not set to apply when done - and returns at once when the user
steers the waiting turn, which the engine reads only once the call is over.
A task is named by its number (`#12`), its exact name, or a mention; `all`
names every task, though `read` and `changes` take one task, and a task
folded into Main is named as such, with the event of Main's history that
holds its conversation. `read` takes `view: "turns"` for one row per prompt
with that turn's final answer, and in either view the oldest or the newest page
(`order`) and a range between two messages. Main's own turn reads Main's files for
`new_task` and `refresh` while it waits on them.

In a task, the agent sees its own changes, whether they would apply to Main
and any conflicts still unresolved (`status`), merges Main's current files
into its copy as described in step 4 above (`sync_main` - from Main's last
commit when a turn works in Main and its work tree is clean), sets or clears
Apply to Main when done for itself, and lists, reads and waits for its
sibling tasks.

One task operation runs at a time per Main: creating, reviewing and applying,
refreshing, merging Main in, removing, and moving the project all hold
Main's task lock, and each names itself while it does. A look that only
reads - a task's `status`, Main's `changes` - waits `LOOK_PATIENCE` (5 s) for
the lock and then answers with the operation under way ("Puppy is merging
Main into task #12 (since 10:36, 6 min); a look does not wait for it") instead
of waiting for all of it; `tasks` and `read` take no lock at all. A review's
progress line names the operation it waits behind. An operation started by a
tool call goes on when the call's time runs out, and how it then ends is
written into the calling conversation as a task row - "Task operation
finished: merging Main into this task" or "Task operation did not finish:
… · <the reason>" - so neither its agent nor the user is left guessing.

The console's `@` menu offers the matching mentions: in Main's chat, each
task as `@Task-NAME-12` (the name is only a label; the number is the task's
session id), **All tasks** (`@All tasks`), and **New task**, whose wizard -
the spawn wizard from its engine step on - inserts `@New task` (Main's engine
and saved defaults) or `@New task using <engine> [<model>] [at <effort>
effort]`; in a task's chat, **Apply when done** (`@Apply when done`).

## Storage

Task conversations, grouping and Git working copies are covered by the existing
full backup/restore. Copies live at `<data-dir>/workspaces/session-<random>/`
and survive service restarts and reboots. If a copy is missing, Puppy keeps the
transcript and refuses to silently recreate an empty task. Remove a task only
when its work is no longer needed; folding keeps its
conversation, never its working copy. Remove children before deleting their
parent. Applied changes remain in Main after removing a task.

## Persistence

Tasks are ordinary sessions grouped by exact-shape `session_task.<sid>` meta
records. The per-session Tasks toggle uses the `session_tasks_disabled.<sid>`
meta ledger: an exact `true` marker means off, and no entry means on.
**Model sees folded tasks** uses
the same pattern under `session_tasks_digest.<sid>`: an exact `true` marker
means on, and no entry means off. Startup and snapshot restore reject malformed
entries. A folded task is an ordinary `info` row of Main's transcript (subtype
`session_task_archive`). These records, preferences and transcript rows are
included in full backups.

**Apply to Main when done** is the optional `session_task_auto_apply.<sid>`
record, absent while off: exactly `{format: 1, armed_at, rounds, resolving}`
with a finite non-negative `armed_at`, `rounds` the conflict rounds already
started (0 to 8) and `resolving` true from a round's follow-up until the next
attempt. It must belong to an existing task; startup and snapshot restore
reject anything else rather than repairing it, and it is deleted with its
task. No earlier record exists, so nothing needs preparing. Why an apply is
waiting is held in memory only and published on the task payload's additive
`auto_apply` (`{armed_at, rounds, max_rounds, resolving, phase, note}`).

Tab order, selection and last-read result positions keep their exact
`puppy.sessionTasks.<backend-id>.<parent-id>` browser record. Explicitly hidden
tabs are a separate optional `puppy.sessionTasks.<backend-id>.<parent-id>.hidden`
record: an array of at most 64 unique positive task IDs, excluding Main's ID.
Both keys use the console's mount-path namespace and are included in the backup's
browser state. An absent hidden record means no tabs were explicitly hidden;
absence from the saved open-tab order alone does not hide a task. Malformed
hidden records are rejected by the console and backup validation without
replacing them. Older saved open-tab lists did not distinguish a hidden task
from one never discovered on that device, so previously hidden tabs can appear
once until explicitly closed again.

Each task copy also names its review baseline as the Git ref `refs/puppy/base`
so the engine's own history rewriting can never garbage-collect it.
Refresh updates that ref and the existing record's `base` together with the
task's files and Git starting point. Its reminder is an ordinary `info` event
with subtype `session_task_refresh` and Git name-status `files`; the existing
backup includes the event and the independent Git objects. No additional
persisted record shape or engine-specific state is used.
Conflict-resolution inputs are preserved at
`refs/puppy/resolve/<review-token>/{base,task,main}` inside that copy. The next
review uses the supplied Main snapshot as its baseline; preparation leaves the
task's working files and index intact for its agent to reconcile. These refs and
their independent Git objects are included in full backups. The switch is a
per-request choice and is not persisted.
Main's files reach a task's repository as one commit, built in place
(`_snapshot_into`): Main's last commit is fetched - only what the copy lacks
travels - and its working files (or with a busy Main its last commit) go
through a private index straight into the copy's own object store, held to
the same rules as the copy a creation makes (relative symlinks within the
project, no special files, the file and size limits). Main's files, index
and refs are only read. A sync, a refresh and a conflict resolution all use
it; only a creation clones Main.
A review's diff and a snapshot each build their private index in a folder of
their own inside the copy's git dir (`puppy-review-index-…`,
`puppy-snapshot-index-…`, `_private_index`), removed with the operation
whatever git left in it, so an interrupted one never leaves the next a lock to
trip over. Before it starts, each clears what an operation that never got to
clean up left under those names, and the scratch ref's lock
(`refs/puppy/snapshot/head.lock`). Cleanup leaves Git's own `index.lock`
and any files held by a running operation alone. Hashing a copy's working
files, diffing them and checking or applying the patch to Main have
`TREE_SECONDS` (600) each. The review dialog names each step and each wait -
for another task operation of the same Main, or for another operation on Main's
project - and has no deadline of its own.
A merge of Main into a task (a conflict round, or the task's own `sync_main`)
keeps its inputs at `refs/puppy/sync/{base,task,main}` inside that copy, moves
`refs/puppy/base` and the record's `base` to the Main snapshot, and appends an
`info` row of subtype `session_task_sync` (its text, Git name-status `files`
and the `conflicts` it left) to the task's transcript.

## Implementation notes

Inner session tasks live in `session_tasks.py`, behind additive `session-tasks`.
Child conversations are ordinary sessions with exact-shape `session_task.<sid>`
meta records and independent Git clones in owned temporary workspaces. Never
migrate existing session/config shapes or silently reset a missing task copy.
The parent alone appears in the sidebar; task views keep separate sockets,
drafts, queues and approvals under `SessionWorkspaceView`. Use `liveViews()` for
operations on leaf conversations and outer `state.views` for pane layout.

### The task strip

The strip's right end is the Tasks button, the selected task's two verbs and +:
Review (`task-review-button`, `reviewIcon` - an eye on the 12-grid -
`reviewSelectedTask` → the shared `modalReviewTask`) and the bin
(`task-remove-button`, `trashIcon` - a lidded can with two slats, its own
drawing rather than the notification pill's tapered `binIcon` -
`removeSelectedTask`: the shared `removeTask` confirm and request, one press one
request), the destructive verb last as in every inline strip.

Both glyphs take the Tasks button's 1.1 stroke, so the three drawn verbs read as
one set. Both stand only while the selected conversation is a task (never Main,
never a selection the node's list has not named) and are labelled `<Verb>
<name>` like the tab's close mark; each is `disabled` on its own rule and never
hidden for a task, so the strip never shifts under the pointer: Review exactly
when the menu's row is (`taskReviewable`), the bin unless `taskRemovable` says
the node would take the task back (not running - an approval wait is running -
and not queued).

The Tasks sheet's Remove is disabled on that same rule. They are the strip's
`icon-btn` face with drawn glyphs, the console's `:disabled` look (which also
takes the pointer away, so a greyed bin paints no tone), and the bin alone takes
`--err` under the pointer like the queue strip's remove and the menu's danger
row; a verb that goes grey or away from under the focus it held passes that
focus to the selected tab. See `tests/task_strip_ui_test.js` and the console
browser suite's lane.

### Task tab spacing

A task tab's items - the dot, the name, the apply mark, the state words and the
close cross - stand one `--tab-gap` (8px) apart measured on their INK, never
their boxes, so the gaps read equal. Each box holds empty room of its own and
takes it back with a negative margin: the cross is 6.5px of drawing in an 18px
button (5.75px each side, both sides, so it ends as far from the tab's right
edge as the dot starts from its left) and the mark's arrow stands 1.7px in from
its 12 box's left and 1.45px from its right (its path less its stroke).

Change either glyph's drawing and its margin with it. A name cut short by
`text-overflow` stops at the last glyph that leaves room for its ellipsis and
leaves a gap the flex gap never counted, so `fitTabTitles` (after every strip
render and on show - a hidden strip has no layout - never in the fake DOM, which
cannot measure) sizes the box to its ink with a `Range` and takes back the
ellipsis glyph's own side room, which it measures large so a small size's
rounding does not count; the tab, as wide as its content, gives the room back.

The state's animated dots keep all three in layout, so the tab never changes
width while one to three show; the third hangs `.27em` (a period) into the gap
before the cross, which makes that gap the equal one while two dots show, a dot
wider with one and a dot narrower with three. What stays unequal is the letters'
own side room, about a pixel. See `tests/console_browser_test.py
--task-tab-spacing-only`.

### The status bar setting

"Show status bar" (`sessions.show_meta`) is the SESSION's setting: a task tab's
head strip shows and hides with Main's, its payload and list row report Main's
value (`session_payload`, `session_tasks.decorate`), a `show_meta` write aimed
at a task is refused, and a task's own column is never read. In the console
`sessionMetaOwner` names the row the setting lives on (Main's list row for a
task), `sessionViewShowsMeta` is what a view's strip follows (Main's own socket
payload wins over the list; a task never reads its own), `setSessionShowsMeta`
is the one setter behind every menu row (it lands the answer on the list row,
Main's view and - through `renderSidebar` → `refreshTasks` →
`syncMetaVisibility` - every task view before the stream brings the list), and
the sidebar's row on the session is the way back once the strips and their ⋮ are
hidden. See `tests/status_bar_ui_test.js` and the status bar section of
`tests/session_tasks_test.py`.

### Starting a task beside a busy Main

Apply and refresh require an idle local source project. Task copies run
together. `_project_busy` checks for running turns and uses
`SessionHub.has_queued_turn()` for unpaused prompts and session tools.
Creation can proceed beside such a turn when `_from_commit`'s fresh look
(`session_git.refresh(parent, fresh=True)`, stored and published like a focus
refresh) says `changes == 0` - the local state alone; unpushed commits never
matter: then `_copy_project(root, path, committed=True)` keeps the clone's own
checkout of the last commit - never reading the working files a turn may be
writing - copies only ignored root notes (`NOTES`) from Main, and
`_checkout_size` holds it to `COPY_FILES`/`COPY_BYTES` and the relative-symlink
rule.

Unchecked work, or no commit (`_last_commit` None), refuses with its cause
(`BUSY_PROJECT` + the reason); `_busy_roots` still owns the root during the
copy. Uncommitted work raises `UncommittedChanges`, whose 409 carries
`uncommitted` (the look's count, kinds and branch, the commit and subject)
unless creation says `leave_uncommitted: true` (additive
`session-task-from-commit`): then the same committed start, nothing of Main's
uncommitted work read, and the task's start named from the clone
(`_last_commit(path, base + "^")`; a commit Main made meanwhile is counted
again, and nothing is named when it took everything) in Main's `Task started: …
· from the last commit …` row, a `session_task` row in the task ahead of its
prompt (the console's `Started from Main's last commit` heading, warn) and a
note first in the record's existing `context` (first-turn excerpts) - no
persisted shape changed.

The New task dialog makes it an offer, never a fallback: `offerTaskFromCommit`
is a `modalConfirm` over the dialog with `cancelFirst` (Cancel focused for an
ordinary choice), declined it leaves the refusal on the form, accepted it
resends the same request id with the flag. `new_task` from Main's agent always
passes the flag and names what was left out (`create(..., started={})`).
`sync_main` keeps its refusal. `snapshot_in_place` in
`tests/session_tasks_test.py` holds `_snapshot_into` to the clone-and-copy
snapshot's tree in both modes (modified, staged, deleted, untracked,
force-added, executable, symlinked, ignored and noted files), Main and the task
repository left as they were, and the copy's refusals.

See `busy_main_creation` and `leave_uncommitted_creation` in
`tests/session_tasks_test.py`, the offer in `tests/task_config_ui_test.js` and
the console browser suite's `--task-from-commit-only` lane.

### Refresh from Main

`session-task-refresh` adds POST `.../tasks/{tid}/refresh` and **Refresh from
Main** immediately below Review changes in the task menu. Reuse the source
snapshot and workspace guards; no branch, project, language or engine special
cases. Refuse task deltas, staged edits (even a net-clean worktree), queued/held
work and ignored-file collisions. Keep the task path, native conversation and
draft; advance HEAD/index and the existing baseline to the captured Main files.

The `session_task_refresh` transcript event supplies per-turn re-read guidance
until an ordinary successful result (never a maintenance result); no persisted
schema changes. The command adds no history stop; shared operation progress owns
cancellation. See `tests/task_refresh_test.py`, `tests/task_menu_ui_test.js` and
the console browser suite's `--task-refresh-only` lane.

### Applying and conflicts

Review tokens guard apply, Git checks refuse conflicting edits, and clone/apply
operations block backups/upgrades. The per-review, default-on Resolve conflicts
switch is behind additive `session-task-conflict-resolution`: only a failed
apply check may send one follow-up through the task's ordinary conversation. The
shared task guidance authorizes read-only Main inspection for conflict/drift
resolution (including manual follow-ups) and supplies its current cwd on every
turn; the resolution prompt also supplies the repository root.

Prefer pinned snapshots, retain engine permissions, use `git
--no-optional-locks` for Main inspection, and keep all edits, Git writes and
tests inside the task copy. Pin its previous base, reviewed tree and fresh Main
snapshot under `refs/puppy/resolve/<token>/`; advance the review baseline to
that Main snapshot without touching either working tree/index, then require
another user review and apply. Refused dispatch restores the old baseline.

Never auto-apply unseen resolutions or retry agent turns in a loop - the one
exception is a task the user set to Apply to Main when done, whose rounds are
bounded. Serialize applies by repository root as well as parent id so competing
tasks see earlier applies. Preserve snapshot coverage for records and
independent Git objects.

### Private indexes and locks

Private indexes live in a folder per operation (`_private_index`, prefixes
`PRIVATE_INDEXES`) removed with it whatever git left; each operation first
clears what a dead one left under those names and
`refs/puppy/snapshot/head.lock`, never git's own `index.lock` nor a folder in
`_private_live`. Never go back to one fixed index name per purpose. Work-tree
hashing, diffs and Main's apply check get `TREE_SECONDS` (600), and `review`
names every step and wait through `operations.report` (`_waiting`).

See `interrupted_indexes` in `tests/session_tasks_test.py` and `git_locks`/
`relayed_operation_deadline` in `tests/operations_test.py`.
`session_operation(sid, what)` names its holder in `_holders` (`_held_by`: what
and since when); a look that only reads (`changes`, so the task's `status`)
takes the lock through `_look` within `LOOK_PATIENCE` (5 s) or is refused naming
the holder - never waits out an operation. The bridge's four lasting calls pass
`durable_workspace_operation(..., report=(sid, what, task_id))`. When the
caller's budget expires, `_report_late` records the outcome in a
`session_task` row. The console renders it through `sessionTaskUpdateNode`
as `Task operation finished: …` or `Task operation did not finish: … · <reason>`.

See `large_main_snapshot` in `tests/session_tasks_test.py`,
`looks_and_late_reports` in `tests/task_agent_test.py` and `slow_reader_input`
in `tests/operations_test.py`.

### Removing and folding

Removing a task goes through `POST .../tasks/{tid}/remove` (additive
`session-task-fold`): with `fold` on (the console's default, one checkbox that
also governs failed/stopped tasks) `session_tasks.remove` appends one `info` row
of subtype `session_task_archive` to Main BEFORE `web.remove_session` deletes
the task, and a retry finds `already_folded` instead of writing twice. The
archive is the uncapped condensed conversation (user/assistant/aside/tool
one-liners/errors/switches, never thinking, tool results or `result` rows, so
Main's undo scan and prompt recall ignore it) plus the file lists applied rows
now carry as `files`.

`search`, `handoff` and `session_links` render it through
`archive_text`/`state_phrase`; the console folds it into a lazily built
tool-card. The per-Main `session_tasks_digest.<sid>` ledger (exact `true` = on,
default off, `tasks_digest` PATCH, "Model sees folded tasks") makes `guidance()`
name the newest folded tasks; validate it and delete it with its session like
the disabled ledger.

### Apply when done and the task tools, in code

Apply to Main when done and the task tools. The switch is the optional exact
`session_task_auto_apply.<sid>` meta record (`{format:1, armed_at, rounds,
resolving}`, absent = off), behind additive `session-task-auto-apply`: `POST
.../tasks/{tid}/auto-apply {enabled}` (answers `{session}`), creation's
`auto_apply`, and the task payload's `auto_apply` (`phase`
working/resolving/waiting/applying/paused/held and the in-memory `note`).

Validate it in `validate_persisted` (an existing task only), delete it in
`db.delete_session`, never repair it.

#### The worker

`session_tasks`'s worker (one per node, started in `lifecycle`, woken by
`wake_auto()` from `finished()` and every settled turn, polled every
`AUTO_POLL`; every Main is a look of its own, `_auto_parent`, waited for
`AUTO_PATIENCE` so one that is kept at it keeps no other, and a failure because
Main's folder went is a wait, never `_give_up`) takes Main's finished, idle,
successful armed tasks in completion order and applies them through
`durable_workspace_operation` + `workspace_operation(root, park=True)`: the
plain patch when `git apply --check` passes, else `_sync_snapshot`
(`_snapshot_into`: Main's files as one commit built in the task's own
repository - HEAD fetched, the files through a private index - the very tree
`_copy_project`'s clone made, which a sync, a refresh and a resolution no longer
make; only creation clones Main) + `_merge_trees` (`git merge-tree --write-tree
--merge-base`, Git 2.40+) in the task's repository, applying `diff(snapshot,
merged)` when clean - it can never revert Main - with the baseline set to the
task's tree as after any apply; then `remove(..., fold=True)`.

Clean ones go first; only then does `_auto_round` run for the conflicted,
against a fresh snapshot: `_sync_checkout` writes the merge into the copy
(markers labelled `refs/puppy/sync/task|main`, stages 1-3 unmerged in the copy's
own index built aside and swapped in under `index.lock`, ignored-file collisions
refused, full rollback), `_synced` moves the baseline on the event loop and
emits `session_task_sync`, and one follow-up is sent (`_round_prompt`), at most
`AUTO_ROUNDS` (8); `_give_up` turns the switch off with a Main row.

Unmerged paths or added lines with Puppy's own markers (`MARKERS`) are never
applied. Main counts busy whenever a turn works in its project, except a turn
parked in the bridge's `wait` (`parked()`): `_project_busy` collects it in
`relied` and `workspace_operation` holds that wait's return (`_hold`/`_release`,
`HOLD_LIMIT`) until the apply is over - check and hold with no await between.

#### The bridge

`puppy/task_agent.py` provides the `puppy_tasks` bridge behind the additive
`session-task-agent` capability. It checks `tool_turn_active` and uses a
mode-0600 socket under `data/tasks/` restricted to the same user ID.
Each driver receives `task_mcp` on prompt turns for tasks and for Main when
Tasks is on and the project is local. Tool turns receive no bridge.

`role_for` selects which tools the agent can use. Both roles have `tasks`,
`read`, `wait` and `apply_when_done`. Main also has `changes`, `new_task`,
`send`, `stop`, `refresh` and `remove`. A task also has `status` and
`sync_main`. The Codex driver includes the `<puppy_task_policy>` block.

Its editable policy is `system_prompt.tasks` (`DEFAULT_TASKS_SYSTEM_PROMPT`,
Settings' **Task guidance**, drawn only for a payload carrying `tasks`). `wait`
blocks up to `WAIT_MAX` (300) inside its call's budget less `HOLD_RESERVE` for
`HOLD_LIMIT` (`_wait_limit`; Codex is told `CALL_SECONDS` 370), wakes for every
published session list (`runner.sessions_changed()`, resolved by
`broadcast_sessions`) with a look every `WAIT_LOOK_EVERY` (2 s) for what
publishes nothing, and returns at once when the user steers the waiting turn.

`read` runs through `session_links._reads` in `workers.history` (never on the
loop), takes `view` events or turns with the session tools' cursors and `order`
([cross-session](cross-session.md)), and `read`/`changes` name one task
(`_one`); a folded task is named as such with its archive's seq (`_missing`).
`changes` with `file` is that file's part of the diff alone (`_file_changes`),
which Git makes again for its paths rather than Puppy cutting it out of the
patch: the file is named as the list shows it or as it is on disk, a renamed one
by either name, and one the task did not change is refused with the list of
those it did. That look leaves out whether the whole would apply.
`create(..., caller)` and `refresh(..., caller)` exclude the blocked Main turn
from the busy check because they only read Main. `new_task` refuses engine
choices with the valid values.

#### Mentions and the switch

Mentions: `@Task-NAME-<sid>` (`taskMentionText`, the session mention's slug),
`@All tasks`, `@New task [using <engine> [<model>] [at <effort> effort]]` (the
spawn wizard with `kind: "task"` from its engine step, "Same as Main" first)
and, in a task's chat, `@Apply when done` - `MENTION_TOKEN_RE`,
`composerTaskRole`, the chat host's `tasks: true` and
`task_agent.MAIN_INSTRUCTIONS`/`TASK_INSTRUCTIONS` stay in lockstep. The
console's switch is the task menu's check row under Refresh from Main
(`setTaskAutoApply`, answer landed on the list row), the New task dialog's
`#nt-auto`, the tab's `.t-auto` drawn mark (`applyWhenDoneIcon`) and state words
from `taskAutoLabel` (Resolving/Applying/Waiting), and the Tasks sheet's
`taskAutoApplyLine`. See `tests/task_agent_test.py` and
`tests/task_auto_apply_ui_test.js`.
