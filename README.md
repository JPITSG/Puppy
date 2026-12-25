<p align="center">
  <img src="assets/desktop-dark.png" alt="Puppy console on a desktop: session sidebar, running task tabs, a transcript with tool cards, a compact composer, and a full-history search pane" width="900">
</p>

<h1 align="center">Puppy 🐾</h1>

<p align="center"><strong>One persistent web console for every coding agent you run.</strong><br>
Drive <b>Claude Code</b>, <b>Codex</b> and <b>OpenCode</b> from your browser, from your phone, across every machine you own.</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#the-tour">The tour</a> ·
  <a href="#multi-machine">Multi-machine</a> ·
  <a href="#settings">Settings</a> ·
  <a href="#data-privacy-and-security">Security</a> ·
  <a href="#tests">Tests</a> ·
  <a href="#license">License</a>
</p>

---

Puppy runs the official `claude`, `codex` and `opencode` CLIs for you, turns their
raw event streams into one clean, searchable transcript, and keeps that transcript
and every session forever in its own SQLite database. Close the laptop, open your
phone, and the same conversation is waiting for you, with your half-typed prompt
still in the box.

There is no build step, no npm, no daemon besides Puppy itself: Python 3.9+,
`aiohttp`, and the agent CLIs you already have.

## Why Puppy

- **Every engine, one console.** Claude Code, Codex and OpenCode sessions sit side
  by side. A session can switch engines at any time and the new engine picks up
  the story from a transcript handoff.
- **Talk to the agent while it works.** Steer a running turn, ask it a side
  question it answers without derailing its work, queue the next prompts, approve
  or deny tool calls and answer the questions it asks you, all from the same box.
- **Tasks in parallel.** Spin off tasks that work in isolated Git clones of your
  project, review their diffs, and apply the winners to your working tree - or
  let a finished task apply itself, resolving its conflicts with Main first,
  and fold its chat into Main.
- **A fleet, not a box.** Pair other machines as backends, run sessions there,
  attach shared terminals and managed browsers on any of them, and let agents
  delegate work to other agents or talk to other sessions across the fleet.
- **Prompts on a schedule.** A cron for prompts: send one once, every few
  minutes, on chosen days or by a cron expression, on any backend with the
  engine, model, effort and permissions you pick, and get told when a run
  fails or when the agent decides something needs you.
- **Nothing gets lost.** Durable message queues, drafts that follow you between
  devices, full-history search, and one-click backup and restore.
- **Type together without losing your place.** On backends with typing presence,
  the chat shows when another console is typing, and while you are not editing
  yourself your caret follows theirs to the spot being written (a long draft
  scrolls to it), so picking the draft up on this device continues exactly
  where the other one left off. Concurrent edits keep your
  text, caret, and attachments in place; **Review drafts** lets you compare
  your local version with the shared one, keep editing, use the shared draft,
  or share yours. A conflicting local draft survives reloads in that browser's
  draft journal. Sending it submits your version and preserves a different
  shared draft. The indicator stops after a pause or disconnect and respects
  reduced motion.
- **Built for the phone.** A responsive layout, a swipeable sidebar drawer, and
  light and dark themes. Overflowing tab and chip strips, and a turn's result
  line, stay on one line, fade their contents at the edges and scroll sideways
  while surrounding borders stay visible. Menus close when you tap or
  move focus elsewhere, including when you open the sidebar. On a touch screen,
  opening a session or switching tabs leaves the on-screen keyboard down until
  you tap the message box or terminal; with a mouse or trackpad the caret lands
  in the box as before.

<p align="center">
  <img src="assets/mobile-dark.png" alt="Puppy on a phone in dark mode, showing a transcript with tool cards and the composer" width="270">
  &nbsp;&nbsp;
  <img src="assets/mobile-light.png" alt="Puppy on a phone in light mode, showing the same transcript" width="270">
  &nbsp;&nbsp;
  <img src="assets/mobile-dark-sidebar.png" alt="Puppy on a phone with the session drawer open, listing demo projects and the engine status footer" width="270">
</p>

The screenshots above use fictional demo people, projects and hosts.

## Quick start

```sh
git clone <repository-url> puppy
cd puppy
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
PUPPY_PYTHON="$PWD/.venv/bin/python" ./run.sh  # http://127.0.0.1:10888
```

Open `http://127.0.0.1:10888` on the host and create the administrator account.
Fresh installs listen on loopback only; move the listener to another address
from Settings once the account exists. Sign in to the engines with their own
tools (`claude auth login`, `codex login`, OpenCode's provider authentication) as
the user that runs Puppy.

**Requirements**

- Linux with Bash.
- Python 3.9 or newer with SQLite FTS5 support and `aiohttp` (the sole direct
  Python dependency). The commands above also need Python's `venv` and `pip` support.
- One or more of the `claude`, `codex` and `opencode` CLIs on the service's
  `PATH` (OpenCode is also found at `$HOME/.opencode/bin/opencode`).
- Git, if you want to use Tasks.
- Optional: a Chromium or Chrome binary (major version 112 or newer, on `PATH`
  or named by `PUPPY_BROWSER_BIN`) for managed browsers.
- Optional: the `openssl` command for generating self-signed HTTPS certificates
  on the console or a headless backend. Imported certificates do not need it.

`run.sh` uses `python3` from `PATH`; set `PUPPY_PYTHON` to an absolute
interpreter path to use a specific virtual environment. Run it under whichever
service manager your host uses, preserving that interpreter setting and the
service user's `HOME` and engine `PATH`. If `aiohttp` is already installed for
your chosen interpreter, you can run `./run.sh` directly. The default project
directory is the service user's home; change it in Settings. Private state
defaults to `data/` beside the source; set `PUPPY_DATA` to an absolute directory
to keep it elsewhere. Restart settings are described under
[Security](#data-privacy-and-security).

## The tour

<p align="center">
  <img src="assets/desktop-light.png" alt="The same desktop console in the light theme" width="900">
</p>

### Sessions that live as long as you want

A session is a working directory plus an engine, a model, a reasoning effort
and a permission mode. Puppy spawns the engine CLI for every turn, resumes the
engine's own native session by id, and records everything the engine says as a
normalized transcript: prompts, replies, thinking, tool calls with their results,
side questions, engine switches and a result line for every turn with elapsed
time, tokens in and out, how full the model's context is when the engine
reports it, and when the turn ended: the clock alone for a turn that ended
today, the date as well for one that ended on an earlier day (a console left
open past midnight adds the date to the previous day's lines by itself). On a
narrow screen a line too long to fit stays on one line that you swipe
sideways, faded where it is cut. Click
a thinking section's label or chevron to expand or collapse its text,
including while it streams. A section without thinking text stays
closed. An opened tool card shows the call's input; when it is very long, the
longest values (a long command, say) are cut short with an ellipsis so that
every field - a command's description and timeout included - stays in view.
Tool cards and folded-task headers share a vertically centered row
for their carets, icons and status marks, with equal spacing from the chevron to
the tool icon and from the icon to its label. Hover a running tool's status
spinner to see a live elapsed clock for that individual call, including shell
commands. It uses the saved call timestamp, survives reloads and reconnects,
and stops when the call or its turn finishes. A finished call's check or cross
reads **Completed · 1:20** or **Failed · 0:07** on hover: how long the call
took, from its saved call timestamp to its result's, or to its background
task's ending once that is attached to the card. If a turn ends or Puppy restarts
without a tool result, Puppy records the call as **interrupted**, with its
outcome unknown. Restoring a snapshot closes unanswered calls the same way.
This cleanup preserves recorded results and never reruns the missing calls.
In a partial history window, an old call whose result has not loaded reads
**ended** until its result is available, instead of spinning indefinitely.
Reading at the foot of a live transcript keeps you there: a card that grows
where it stands - a background
task ending, an answer to a side question, a result dropped into a card you
opened - carries the view down with it, exactly as a new message does, while a
reading anywhere further up is never pulled away from it.

- **Stop one command.** On a running Claude Code **Bash** card, click the
  square beside the spinner and confirm **Stop command**. It appears when
  Claude Code gives the command its own task ID, usually after about three
  seconds. The card reads **Stopped by user**. The agent learns you stopped
  the command and is asked to leave it stopped. The rest of the turn continues
  and changes already made stay in place. Background commands have their own
  stop in the header's task list. The button requires a backend and engine
  that can stop an individual call. Codex and OpenCode currently lack that
  control in Puppy.
- **Choose what the chat shows.** Open **Chat log** in the session's **…** menu
  to reveal **Questions**, **Answers** and **Tools** as check rows beneath it.
  Picks take effect immediately and keep the menu open. Questions covers your
  prompts and side questions; Answers includes replies and thinking; Tools
  includes tool results and background-task updates. The choices also apply
  to entries inside folded tasks. Each conversation, including each task,
  remembers its own choices in your browser; the sidebar's session context
  menu offers the same control for Main. A dot on **…** marks an active filter.
  Notices (compaction cards included), errors and pending questions or
  approvals remain visible. Filtering keeps the transcript intact; opening a
  search hit or message link temporarily reveals its target without changing
  the saved choices.
- **Skip between your prompts.** Every prompt you sent has a numbered pin in
  the transcript's left gutter, level with it and showing its time, its
  number in a capsule that widens with the digits; a prompt you steered into
  a running turn is a small violet dot instead. The pins sit on a
  thread between two round buttons at the gutter's ends: **↑** goes to the
  previous prompt and **↓** to the next, landing it near the top of the
  transcript with its pin lit, and a press on a pin goes to that prompt. Past
  the last prompt **↓** goes to the newest message, a double click on it goes
  there from anywhere, and it greys only once you are there. The
  list button under **↑** opens every prompt of the session, one line each -
  its number, first line and when it was sent - with the one you are reading
  lit. Its numbers stand in capsules of one width, so the lines start in one
  column however many prompts a session has, and a steered prompt hangs as a
  violet dot from the prompt it was steered into. Beside each number a small
  mark says how that prompt's turn ended - a tick for its final answer, a
  cross where it failed, a dash where it was stopped, a spinner while it is
  still working - and a click on the mark (or Shift+Enter) goes straight to
  that final answer, or to where the turn ended, or, on a spinner, to the
  newest message at the bottom of the transcript, while a click on the number
  or the line goes to the prompt; the number and the mark each light up under
  the pointer. Type in its filter to narrow thousands of prompts by their
  words or their number, then pick one with the arrow keys and Enter or a
  click.
  Numbers count from the session's first prompt, and the buttons and the list
  reach prompts in older history that is not loaded yet - the gutter stays
  even when a long turn has pushed its own prompt above everything loaded so
  far; a backend reads its
  prompt list as one short line per prompt and sends only the prompts that
  are new since the last read, with the newest prompt's turn read again as it
  ends (one from before the turn marks lists its prompts without them, one
  from before the short lines falls back to reading prompts in full, and one
  without the prompt-history read covers only the prompts on the page). The gutter uses the column's own margin and takes
  room only from a narrow pane; it is not shown on a phone or while the chat
  log hides Questions. Stepping between prompts adds no browser history entry.
- **Three workspaces to choose from.** Point a session at a project directory,
  start it in a private disposable **Scratch** workspace with no folder to
  choose, or work on a project that lives on another backend
  (see [Remote workspaces](#remote-workspaces)).
- **Keep a scratch project.** Choose **Move to directory** in the session menu
  to move its files into a new folder on the same backend, including on another
  filesystem. Choose an existing parent outside Puppy's data directory and a
  destination that does not exist. The session must be idle with no queued or
  held work and no tasks. The conversation stays; the next turn starts fresh
  engine context with a transcript handoff. Reopen terminals after moving.
  Deleting the session then leaves the project files intact. Permanent project
  directories are outside Puppy's backup coverage.
- **Move a project.** Choose **Move project** in the session menu to move a
  session's folder to a new path on its backend. On one filesystem it is a
  single rename; otherwise the files are copied - permissions, times, links and
  Git data included, and owners when Puppy runs as root, with **Cancel** until
  the copy is done - and the original is removed once the sessions point at the
  copy. Every session on that backend working in the folder or below it,
  archived ones too, moves with it; the dialog names them first. Each keeps its
  conversation, and its next turn starts fresh engine context with a transcript
  handoff. The destination must not exist, its parent must, and it must be
  outside Puppy's data directory. Those sessions must be idle with nothing
  queued; held prompts stay held and run in the new place. A folder shared with
  a linked session on another backend, a mount point or a folder containing one,
  a top-level system folder, and any folder holding Puppy itself, the Python it
  runs on or its account's home folder are refused. Git worktrees linked to or
  from the folder are repaired. Reopen terminals after moving.
- **Model, effort and permissions per session.** Each engine's model catalog
  and per-model effort levels are discovered from the CLI itself, with a
  provisional fallback list until a catalog loads. Claude offers its aliases
  and effort levels, Codex its models
  and reasoning efforts (plus **Fast mode** where the catalog offers a Fast
  tier), OpenCode every provider model that installation knows. Change any of
  them mid-conversation; while work is pending the change waits its turn in
  the queue and applies in order, its row naming both sides of every field
  (*Effort Max → Medium*) against what is in force where it stands - the
  session's settings plus every change queued ahead of it, or the whole
  queue for a held row, which re-sends to the queue's end. Drag a waiting
  change, engine switch or Compact to run it at another point in the queue,
  and every row reads again from where it now stands; a change or Compact
  moved away from the engine it was made for says *Skipped here · made for
  Claude Code*, and is skipped with a note in the transcript unless it is
  moved back. Claude's saved
  aliases and full model IDs, including `[1m]` context selectors, use the
  matching catalog name and effort
  choices without rewriting the saved request: every spelling the CLI has
  shown for a model stays that model's alias across catalog refreshes, a
  running turn's picker adds to the list rather than replacing it, and a
  saved default or session model the list does not name is resolved by
  the CLI itself, so a catalogued model never reads as Custom… because a
  later turn spelled it differently. A catalog that has never
  loaded successfully keeps unlisted saved choices visible by ID until it does.
- **Context window per session.** Opening the chat wrench checks the
  selected model. While the check runs, the **Context window** row shows
  the current choice or last known default in gray, or **Checking…** on
  first use. Other tools stay usable. The row becomes selectable only when
  the CLI confirms support. If the check fails, the row disappears until
  a later check succeeds. Choose **Engine default**,
  **Extended** where offered, **Maximum**, or **Custom** for an exact token
  count within the displayed range. With **Engine default** selected, the
  wrench and dialog show the default size in tokens when the CLI confirms it.
  Codex sets the model window. The dialog also shows how many tokens are
  usable after the engine's reserve when known. Claude Code sets the window
  for automatic compaction, leaving the model's native capacity unchanged.
  The dialog shows the token count at which compaction starts by default.
  Larger windows can increase usage. The choice waits behind pending work
  and resets on a model or engine change. If a later check fails, the turn
  uses the engine default and the transcript explains why. See
  [context windows](docs/engines.md#context-windows).
- **Engine defaults per backend.** Save the starting permission, model and
  effort for each engine; new sessions, tasks and engine switches start from them.
  On a desktop, the composer's Permissions, Model and Effort lists star the
  saved default; pressing another row's star (or Shift+Enter on it) makes that
  the default without changing the session you are in.
- **Switch engines any time.** A session can move between installed engines.
  The new engine starts a fresh native session seeded with a handoff of the
  conversation so far, in the same working directory.
- **Session tools.** Claude, Codex and OpenCode sessions can **Compact context**
  using the engine's own compaction. Claude and Codex also offer **Undo last
  turn** to drop the last prompt and reply from the engine's memory without
  touching your files. OpenCode verifies the native summary. If an operation
  begins changing context and is interrupted or cannot be verified, Puppy
  holds queued work and prepares fresh engine context from its bounded
  transcript handoff for your next prompt. A compaction - from the prompt
  box's **Tools** button, a typed Claude `/compact`, or one Claude or Codex
  starts itself near its context limit - shows as one **Compact context**
  card shaped like a tool card: a spinner while it runs, then a check, a cross
  with the reason, or why it was skipped, beside *manual* or *automatic* and
  the token counts the engine reports. Open it for who started it, the
  engine, the sizes before and after that the engine reports (after with its
  share of the window) and how long it took; a compaction waiting in the
  queue wears the same icon.
- **Pins, colors, archive, drag-and-drop.** Sessions carry a color, can be
  pinned to the top, archived out of the way, renamed, and reordered by
  dragging. Every list reordered by dragging - sessions, the footer's
  backends, tabs and the queue - scrolls itself while the dragged item
  is held near its edge, faster toward the edge, and keeps scrolling with
  the item at the last visible slot while it is held past that edge over
  the rest of the sidebar, tab bar or queue box; releasing it there still
  lands it. New session preselects a least-used color across the console's
  known sessions on all backends, including archived sessions, breaking ties
  randomly; you can choose another color. The order belongs to the backend,
  so every console sees the same list. Session context menus stay within the screen and scroll when there
  are more actions than the available height.
- **Directory availability.** A session's location turns red when its working
  directory is missing, is no longer a directory, or cannot be read or entered
  by its backend. It returns to its normal color when access recovers. Each
  backend watches filesystem changes where supported and rechecks every 15
  seconds to cover network mounts and missed events; changes reach open
  consoles through the existing session stream, without browser polling.
  An offline backend alone does not mark its paths missing. Linked workspaces
  report availability of the executing backend's synchronized copy.
  A network drive, removable disk or FUSE mount that stops answering counts as
  unavailable after ten seconds and holds up nothing but its own sessions: the
  rest of Puppy never waits for it, and Puppy starts and restarts without it.
  Whatever needs the drive - the folder picker, agent notes, the Git sheet, a
  terminal, a task, a move or a backup there - says that it is not answering,
  and what was refused is never done later. See
  [drives that stop answering](docs/silent-drives.md).
  While the directory is unavailable the session is paused: its chat box
  keeps the draft but takes no typing or files and says why, Send, Queue
  and the session tools are greyed, **New loop** leaves the `@` list, and
  the backend refuses new prompts, tools and re-sends of held prompts. A
  queue that was waiting holds as it stands and moves on by itself once the
  directory is back. Whatever else reads or writes the directory waits too:
  the agent notes and Git marks open nothing, **Move project** is greyed,
  and the task strip's **+**, a task's **Review changes** (its own copy),
  **Refresh from Main** and the review's **Apply to Main** grey with the
  directory they need. A task set to apply when done waits for Main's
  directory instead of giving up. A running turn keeps Stop, Steer and Ask,
  and a scratch workspace session is the exception: sending still gives it
  a new one, as before.
- **Git repositories.** A branch mark on every session row, between the pin
  and the agent notes, shows whether the session's directory is inside a Git
  repository - and turns orange when that repository is holding work you have
  not committed or pushed: uncommitted changes (staged, unstaged or untracked)
  or commits that no remote has yet. Its label says how much of each, or
  "nothing to commit or push", and hovering an orange mark shows why in a few
  lines: the branch, the changes sorted into staged, unstaged, untracked and
  conflicts, and the commits no remote has. A repository with no remote has
  nowhere to push to and is never flagged for its commits. The backend that runs the session
  checks its directory every 15 minutes (Settings → Timers), whenever you open
  or switch to the session, and every time a prompt finishes in it - a task's
  prompts excepted, since a task works in its own clone; applying a task's
  changes to Main re-checks Main instead. A directory it has not looked at
  yet, or could not read, keeps a faint mark with the reason in its label, and
  a repository whose state `git` refuses to read keeps the plain mark with
  `git`'s reason. Click a repository's mark to see exactly what is behind it:
  the sheet shows the branch, its upstream and
  how far ahead or behind it is, the state that gives the mark its colour, and
  lists the changes themselves -
  every path grouped as `git status` groups them (staged, unstaged, untracked,
  conflicts) with what `git` would do with it - and every unpushed commit with
  its hash, subject, author and time (the first 500 paths and 200 commits,
  the rest counted). Under those, **History** is the short log of everything
  on the branch, listed exactly as the unpushed commits are (hash, subject,
  author and time), read a hundred
  commits at a time: the first hundred once the sheet has read the
  repository, the next hundred whenever the list is scrolled to its foot or
  its **Load more** is pressed, the caption counting them all. It reads the
  repository afresh when opened and on
  Refresh, and the mark follows what it finds. The sheet also acts on the
  two counts. **Push** sends unpushed commits to the branch's upstream or,
  if it has none, to `remote.pushDefault` or the only remote. It appears
  when there are commits and a destination. Puppy never forces a push,
  shows Git's reason for a rejection inline and offers Cancel after five
  seconds. On nodes with checked pushes, a running turn or an unpaused
  prompt or tool queued anywhere in the project still allows Push if Git
  reports a clean work tree. Puppy checks the branch, commit and destination
  against the open sheet and asks you to refresh if any changed. It sends
  the reviewed commit even if the turn commits again during the push.
  An idle project can still push commits with uncommitted changes present.
  **Revert** appears while there are uncommitted changes
  and, after a confirmation that spells out what goes, discards every one
  of them - tracked paths return to the last commit, untracked paths are
  deleted, ignored files and nested repositories are left alone, and a merge
  stopped on a conflict is abandoned. Revert requires an idle project.
  Neither action runs alongside task preparation or apply. Prompts sent
  or resumed during either action wait for it to finish.
  A mark that says "no repository", "not checked yet" or "could not be
  checked" opens nothing.
- **Agent notes.** A mark on every session row shows whether its directory has
  an `AGENTS.md` or `CLAUDE.md`, and opens a small editor for exactly those two
  files, with the size of each in KB. The mark turns red when either file is
  over the size set in Settings → **Agent notes**. A folder inside Puppy's own data directory (a scratch workspace, a
  task copy, a remote workspace's local copy, the folder titles are written
  in) reads only its own notes, or those of its own Git clone: Claude Code,
  Codex and OpenCode never take up the notes of a project that data directory
  happens to sit in. The user's own notes in their home folder still apply.
- **Session titles come free.** An unnamed session takes its title from the
  first line of its first prompt. With **Session titles** switched on in
  Settings, a model can write a better one: the New session dialog offers
  **Generate a title from the first message** (on by default, and stepping
  aside for a name you type), the first line stands in while the chosen
  engine, model and effort - on whichever backend you picked - read the
  message and answer with a title, the name shimmers until it lands, and a
  name you type in the meantime is kept. A title that does not come keeps the
  first line and says so in a toast; the model is never asked twice.

### Talk to it while it works

The composer changes shape with the session's state. While a turn is running
you can:

- **Steer** – send an extra instruction or attachments into the running turn on
  any engine. Steering waits until every file has finished uploading.
- **Ask** – put a side question to Claude Code beside its turn. The answer comes
  from a tool-less fork of the live conversation, so the engine's own work never
  sees the exchange. Follow-ups thread; the card sits in the transcript next to
  the work it was about. While it answers, **Cancel question** withdraws only
  that question and leaves the main turn running (requires `side-question-cancel`).
- **Queue** – line up the next prompts. The queue is written to the backend on
  every change, can be paused, reordered by dragging, edited back into the
  composer, and survives restarts (a restart parks it as *held* work you
  re-send explicitly).
- **Approve or deny** – engine permission requests appear as cards with the
  proposed action, plus the engine's own suggestions such as *Always allow* or
  allow-and-switch-mode. Cards stay visible until the backend confirms the
  response; their controls are disabled while reconnecting or awaiting
  confirmation.
- **Answer its questions** – when Claude Code asks you something with its
  AskUserQuestion tool, the same card becomes a form: each question with its
  header, its options as radios (or checkboxes for a multi-select) with their
  descriptions and previews, an *Other* box under every one for your own
  words, and a text or number field for its open-ended kinds. *Answer* sends
  what you filled in - the engine reads it back as its own answers, so the
  model sees "Your questions have been answered: …" - and *Skip* leaves the
  questions unanswered in the engine's own words. The transcript's tool card
  shows the questions as asked and marks what was chosen once the result
  arrives. Answers ride the existing approval reply, so a console attaching
  mid-question sees the same form, and a request the console cannot read
  stays an ordinary permission card. Tall questions scroll within their card;
  at the top or bottom, scrolling continues into the chat history.
- **Stop** – interrupt the turn; the engine gets an orderly shutdown and the
  answer so far is kept.

In narrow desktop panes, Ask, Steer and Queue use icons so Stop stays visible.
The controls wrap onto another row when the pane is too narrow for one line.
When their text labels are visible, the small checkboxes at the top right of
**Steer** and **Queue** choose what `Enter` does during a turn. Only one is
selected; Queue is the default, and the choice is remembered in this browser.
Selecting a checkbox never sends
the draft. If Steer is disabled, Enter waits; if the engine does not offer
Steer, Enter queues. When idle, Enter sends normally. Compact icon buttons
hide the checkboxes and keep the saved Enter choice.

Everything typed at an agent goes through one shared prompt box: `Enter` sends
(using the chosen action during a running turn),
`Shift+Enter` or `Ctrl+J` breaks a line, and `@` opens the mention list (browsers,
terminals, VNC and RDP screens, sessions, a new spawn; session chats also offer **New loop**).
A word starting with `./` or `../` opens a folder list in the same place: the
subfolders of that path, relative to the folder the session's agent works in (a
schedule's own folder in the schedule editor), with `..` first to step up a level.
The arrow keys highlight a row and `Enter` or a click moves into that folder,
typing filters by name and `Tab` completes it, and `Escape` closes the list.
Nothing is highlighted when the list opens, so `Enter` still sends.
In session chats, `↑` at the start of the box recalls earlier prompts. The New task
and New loop boxes keep normal Up/Down caret movement without prompt recall.
On a desktop a session chat's box can be made taller or shorter by dragging its
top edge, which lights up under the pointer like the sidebar's edge; the
transcript always keeps a few lines in view. Double-click the edge for the
box's normal size. The size is for the message being written: once it is sent
(`Enter`, Steer, Queue or Ask) the box returns to its condensed size.
Recall reads the session's stored prompts - and the questions put to a busy
session with Ask, in their place among them - loading older pages as
needed with no history limit, all the way back to its first prompt, on any
device. `↓` at the end walks forward again and restores your unsent draft and
attachments after the newest prompt. Each new recall walk picks up prompts
sent from other devices too. Each sent text message also has a hidden **Reuse message**
button to the left of Copy, revealed on hover or keyboard focus. It prepends the
message text to the chat box with a blank line before any existing text, selects
that existing text, and focuses the box. Staged attachments stay in place.
Drafts are shared through the session's backend, so the
half-finished prompt on your desktop is on your phone too. Reopening a session
or reloading the app restores a saved draft with the caret at the end and
scrolls the message box to show it. On backends with
typing presence, another console's typing also moves this console's caret to
the same spot while you are not editing here, and scrolls a long draft to show
it, so you can carry on from where the other device stopped. Overlapping edits
stay local until you review the drafts or send your message; another console's
edits never interrupt your typing or move your caret while you type.
The status row below the tools appears only for typing activity, a draft conflict,
or a save/send error; it takes no space when idle.

Type **@Loop** in a session chat and choose **New loop** to repeat a prompt.
The dialog uses the same prompt box, including attachments, mentions and spelling,
and an iteration count from **1 to 100** (default **3**).
**Use the same engine, model and effort** is checked by default: one set of
selectors applies to every iteration, initially matching the session's settings
after its waiting work. Uncheck it to choose each iteration's engine, model and
effort in a numbered row. Each model offers its own supported effort levels;
switching engines selects that engine's saved defaults. Individual choices survive
toggling the checkbox or reducing and restoring the iteration count while the
dialog stays open. These selectors require the backend's `session-loop-config`
capability.

Closing New loop without starting it keeps the chat draft and leaves its
@ menu dismissed.

**Start loop** starts
the first iteration immediately when the session is idle and has no waiting work;
the remaining copies join its ordinary queue. If work is already running or queued,
all iterations join behind it. The selected settings apply before their prompt;
engine changes use the normal transcript handoff, and the last iteration's
settings remain selected afterward. Permissions stay as they are within an engine;
an engine switch uses its saved permission default and turns Fast off. Each run
continues the same conversation. The usual
queue controls can pause, reorder, edit or remove any waiting iteration, and a
restart parks the remaining work as held prompts. The entry requires the backend's
`session-loops` capability and is offered in session chats, including existing tasks.

[Desktop preview](assets/loop-desktop-dark.png) ·
[Phone preview](assets/loop-mobile-light.png) ·
[Per-iteration choices](assets/loop-iterations-desktop-dark.png)

Steer accepts the same files as ordinary messages, including attachments without
text. The agent receives their paths and uses its file or image tools to inspect
them; image understanding depends on the selected model. Ask accepts text only.
Text edits and attachment changes made while either send is awaiting
acknowledgement remain in the composer for the next message.
Steering already sent can be acknowledged after the answer finishes: Puppy
waits up to two seconds for that reply. A missing acknowledgement is reported
as unconfirmed; an explicit engine refusal is reported as rejected. With Claude
Code, a steer that arrives while the agent is already writing its final answer
is read straight after it: Claude Code runs it as another round of the same
turn, so the turn stays running - Steer, Ask, approvals and Stop keep working -
and ends with one result, its token counts covering both rounds. If that round
does not begin within 15 seconds, the answer stands as the turn's result.

**Spell check** is Puppy's own, not the browser's. Every prompt box turns the
browser's checker and its autocorrection off, so a phone, a desktop and a kiosk
all behave the same and the words Puppy knows are the words that shipped with
it: a 190,500-word English dictionary built from
[SCOWL](http://wordlist.aspell.net/) and bundled in the repository. It goes
past a collected word list where English does: `-able` applies to any verb, so
the build forms `scrollable`, `draggable` and `resizable` from SCOWL's own
verbs and inflections, and `un-` over the adjectives they make. It also includes
the 2026 standard dictionaries' additions, such as `deduplication`, `deserialize`
and `cybersecurity`, plus `anonymize`/`anonymise` and their verb forms. These
additions are recognized and suggested without becoming autocorrect targets.
Nothing you type is sent anywhere to be checked, and no dictionary is downloaded from the
internet. The tools button in every prompt box — the chat's, New task's and
New loop's — carries two switches:

- **Spell check** (on by default) underlines what it does not know, once you
  have finished the word: nothing is marked under your fingers while you are
  still typing it. Code fences, inline code, paths, URLs, identifiers,
  acronyms, versions, `@` mentions and attachment markers are never checked.
  Right-click (or long-press on Android) a marked word for suggestions, or
  **Add to dictionary** to keep the word for good; clicking anywhere else
  closes the list. The added words are Puppy's, not the browser's: every
  browser signed in to the instance shares one list, and a backup carries
  it. A marked word you send anyway, five times within seven days - from
  whichever browsers - is added for you: each message counts once, however
  often the word is in it, sends older than seven days no longer count, and
  a notice says so; right-click any added word, learned or added by hand,
  for **Remove from dictionary**. The underlines move with your text the
  moment it re-wraps, so a `Ctrl+J` that pushes a line down takes them with
  it.
- **Autocorrect** (off by default) fixes a clear typo as you finish the word,
  and is unavailable while spell check is off. It is deliberately timid: it
  only replaces a word it does not know, only with a common word one edit away
  (a transposed, doubled or missing letter, a lost apostrophe), only when that
  candidate stands clear of the runner-up, and never by capitalising a word
  for you. Rare and formed words are offered in the suggestion list but are
  never typed for you. **Backspace** straight after a correction takes it back
  — the word you typed returns, the space that finished it stays, and that
  word is left alone for the rest of the message — and `Ctrl+Z` takes one back
  too. Pasted text is never rewritten.

The bundled dictionary is fetched once per console, only when a prompt box
with spell check on is on screen, and the added words arrive on the console's
live stream; both switches are remembered per browser, the added words and
the count of sends behind them by the instance. The word
list, its build script and the rules behind every correction are described in
[docs/spellcheck.md](docs/spellcheck.md).

**Attachments** go in with the `+` button, a paste, or a drop from your file
manager: images, documents, archives, source, anything. Files stream straight to
the session's backend, each one's preview or card showing the percentage sent
so far, and stay private under `data/uploads/`. Images preview in the
transcript. An AVIF picture, which none of the engines can open, is
converted by the browser as it is attached: the session receives a PNG of it at
its own size and under its own name (a JPEG when the PNG would pass the
backend's upload limit), so it previews, opens and takes marks like any other
image and the agent can view it. One the browser cannot draw, or that fits the
limit neither way, is attached as the file it is, with a notice saying why.
Images in Markdown replies shrink to fit the available width while keeping
their proportions; smaller images keep their natural size.

Press an image's preview, in a sent message or in a prompt box before it is
sent, to open it full screen. The picture grows out of its thumbnail and fits
the window, never past its own size. Zoom with the wheel, a pinch, a double
click or double tap, the bar's − and + buttons or the `+`, `-`, `0` (fit) and
`1` (actual size) keys, up to 800%; from 400% the pixels are drawn square. Drag
a zoomed picture to pan it. The side arrows, a swipe, PageUp/PageDown or the
arrow keys step through the other images of the same message or prompt box;
while a zoomed picture is wider than the window, the arrow keys pan it instead.
The bar's download button saves the picture shown under its own name, and on a
console served over HTTPS (or opened on the same machine) its copy button, or
Ctrl/Cmd+C, puts the picture on the clipboard as a PNG; browsers allow that
only on a secure page, so a plain-HTTP console shows no copy button.
Escape, Back, the close button or a press beside the picture close it, and the
picture flies back to its thumbnail when that is in view (with reduced motion
it simply closes); Forward opens it again. On a touch screen
the arrows give way to swiping, a tap on the picture hides the controls, and
pulling it up or down puts it away.

You can mark up a picture in the prompt box as soon as it opens, even while
it uploads. The bar starts with a **box** (a rectangle with rounded
corners), an **arrow** and a **line** tool, a colour button and an undo
button. With the box on, drag across what you mean (hold Shift for a square)
or click to box a spot. With the arrow on, press on what you mean and let go in
any direction: the arrow points at the press and comes from where you let go
(a plain click points up and to the left). With the line on, drag from one end
to the other to underline something or join two things (hold Shift to keep it
level, upright or on a diagonal); a click draws no line. Marks are red until
the colour button picks another from the standard set (red, orange, yellow,
green, blue, purple, black and white); each mark keeps the colour it was drawn
in, and the browser remembers the last one picked. Ctrl/Cmd+Z takes back the
last mark, and a second finger still zooms. On a phone the bar's − and +
buttons give their room to the marking tools; a pinch, a double tap or the
zoom level still zoom. Marks are sized for the picture, whatever the zoom, and closing the
viewer puts a marked PNG copy (`<name>-marked.png`) in the picture's place;
the message waits for both the original and the marked copy to finish
uploading. The prompt box keeps the unmarked picture,
so opening the copy again shows the marks to change, and undoing them all
brings the original back.

The **Original** button beside the close button, or the `O` key, shows a marked
picture as it was before its marks - in the same place and at the same zoom, so
the two compare at a press - and shows the marks again on the next one. Its
download and copy follow what is shown: with the marks in view they carry them.
While the picture still waits in a prompt box, the marking tools then make room
for **Revert to original**, which takes every mark off at once; undo brings
them back until the viewer closes.

The backend keeps the unmarked picture for as long as it keeps the marked copy,
so the original can be shown and put back after a reload or in another browser.
A marked picture opened from the chat history has the same **Original** button,
including one that went to a task with its first prompt. Pictures marked by an
earlier version kept no original, so in the chat history they have no button.

Pictures a tool hands back to the engine open the same way: Claude Code reading
an image or a screenshot, the managed browser's and remote screens' captures, and the images
in Codex's MCP results (an image in an OpenCode tool update is read the same
way). The backend keeps a copy with the session's files, so a folded tool card
shows a small thumbnail beside its status and the opened card shows the picture
under the result. Either one opens
the viewer on that call's pictures, named for the file the call read. Native
`imageView` / `view_image` calls also show their local PNG, JPEG, WebP or GIF,
including older calls whose recorded path still exists on the backend; these
previews read the original file instead of keeping a copy. Other older results
without saved image bytes still read as `[image]`.

Missing or unreadable images lose their clickable previews. The console checks
visible tool cards and attachments every 30 seconds and checks again when opening
the viewer, including when a browser still holds a cached image. A missing image
is removed from both the tool card's thumbnail and its result's image controls;
its filename and the tool's text remain. An open viewer disables the missing
picture, and Forward cannot reopen a picture already known to be missing.

**Files from the agent** arrive as links in its answer: "The latest STL file
is [here]", one click and the file downloads under its own name. When you ask
for a file, or the agent made one you will want to keep (a model, an export, an
archive, a log), it calls Puppy's `share_file` tool on one file inside the
session's working folder or the system's temporary folder. Puppy copies it at
that moment into the session's private storage on its backend, so the link
always serves exactly what was shared, and hands the agent the link to write;
a session on another backend downloads through the controller like everything
else. The tool's card offers the same download in its folded head and under its
result, and a link whose file has since gone reads as unavailable. Copies stay
with the session's other files: deleted with it, carried in its backups, and
moved into Main when a task is folded into it. One file may be up to 256 MiB, a
conversation may hold 1 GiB of them and a turn may share 20; sharing the same
unchanged file again reuses its copy. **Shared files** in the session's menu
lists what a conversation holds, newest first, with how much of its 1 GiB is
used: tick files one by one, as a run with Shift, all at once or every older
copy of a name that was shared again, and delete them behind one confirm. Their
links then read as unavailable; the project's own files stay. Settings → **Shared
files** lists every conversation that holds some. A file is read once, hashed while it is
copied, and one shared before and untouched since is not read again at all. Puppy's own data folder, the engines'
CLI homes, the hidden files and folders directly in the home folder (where
sign-ins and keys live) and system locations such as `/etc/shadow` or `/proc`
are never shared. The design is described in
[docs/shared-files.md](docs/shared-files.md).

**Previews of what the agent built** open beside the chat. When an agent
builds something you look at in a browser - an HTML mockup, a 3D model viewer,
a wiring diagram, a set of images - it calls Puppy's `show_preview` tool on
the folder instead of starting a web server of its own, and the page opens in
a Preview tab beside its chat without taking focus, with a link in its answer
that opens the tab again (a middle click opens the page in a browser tab of its
own). The tab is the managed browser's bar around the page: the folder it
serves, Reload, a window of its own, and Stop, which asks first. Files are read
from disk at every load, so after a change the agent shows the preview again
and your tab reloads, keeping its ID and link; switching tabs leaves the page
as it was in browsers that can move a frame without reloading it (current
Chromium-based ones). A preview serves one folder inside the session's working
folder or the system's temporary folder - its `index.html`, or a listing when
it has none - and never hidden files, Puppy's own data folder, the engines'
CLI homes or system locations; a link out of the folder leads nowhere. Its page
runs in a sandbox: its scripts, its own files, WebGL and downloads work, while
cookies, local storage and the console itself are out of its reach. A preview
lasts until the agent or you stop it, or its session is deleted, across
restarts; a session on another backend is served through the controller. The
design is described in [docs/previews.md](docs/previews.md).

Engines that keep working after answering are handled too: Claude Code's
background commands, agents and monitors keep their turn alive until they end.
Their completion, failure and stop updates are labeled and left-aligned, attached
to the originating tool card when the native tool ID and card are available.
Updates remain visible with the card collapsed; those without a matching card
stand on their own. A long update (more than 3 lines or 240 characters) folds to
one line with its first line and size, and opens on a press or a search landing
on it. Transient engine failures (such as an OAuth refresh lock)
retry on their own with a back-off note in the transcript. When an engine no
longer has a session's conversation (Claude Code deletes saved conversations
after 30 days by default), the prompt starts again at once in a fresh
conversation seeded with the transcript, with a note saying so.

A task the model left behind does not hold the session forever. Every Claude
turn is told up front that tasks still running at its final answer hold the
session, and to stop a server, watcher or waiter it no longer needs before it
answers. Once a wait after Claude's answer has lasted two minutes, or at once
when a prompt is waiting in the queue, Puppy asks Claude through a side
question the conversation never sees whether any of those tasks is still
needed - only one whose end should wake Claude to continue the work, or one
that stopping would leave half done, counts; a server kept for you to look
at does not, since it cannot outlive the turn anyway. Only a plain **STOP**
ends the wait early: Puppy stops the tasks through Claude Code's own stop
request (closing its input alone no longer ends them), the answer stands as
a normal completion, the queue moves on and the transcript names what was
stopped. Any other reply keeps waiting, and the status line says when Claude
still needs a task; the question is put again ten minutes later, naming the
earlier KEEP and how long the wait has lasted, and at once when a prompt
joins the queue after it. Your own **Ask** waits the few seconds the check
takes, and no wait after an answer lasts longer than the backend's maximum
background task duration (24 hours by default, under Settings → Timeouts),
when Puppy stops the tasks the same way. Pressing Stop during the wait does
too. That wait does not count toward the turn's own time limit. A wait
Puppy ends folds into the wait's own card, which then reads **Background
wait ended**, says how long it waited and how it ended: neutral when the
tasks were no longer needed or were stopped by you, amber when the wait
reached its limit or Claude Code never continued after its tasks finished.

Retries an engine performs inside a running turn (Codex counting a dropped
response stream back up while it falls back to another transport) appear in the
status line in the engine's own words - except in a turn's first ten seconds,
where the status simply stays **Starting…**. A connection the engine repairs
itself before the model has said anything is the turn coming up, not trouble to
report; anything the engine will not retry is still shown as an error.

A blue pill in the session header shows the live background-task count (for
example, **2 tasks**), including while the model is still working. Clicking it
lists them: each task's kind (a command, a watch or an agent), what it does, its
ID and how long it has run, kept up to date while the list is open. An agent's
row also names the engine and model it runs on (the model its call asked for
until the agent's own first message names the one answering it) and its effort:
the effort its call named, or the one Claude Code records in its own transcript
of that agent, which appears once the agent has answered. Clicking a
row whose starting call Claude Code reported lands on that call in the
transcript, loading it first if it is no longer on the page. The square at a
row's end stops that one task: the row turns red and asks with **Keep** and
**Stop** in place of the clock, without moving anything else in the row
(Escape or Keep takes it back), and only **Stop** sends it. The row reads
**Stopping…** until Claude Code has let the task go, the transcript marks it
"Stopped by user", and stopping the last task an answered turn was waiting
on ends that turn with the answer it has - Claude Code wakes nobody for a
stop. A refusal puts the row back with a notice saying why. The pill
disappears at zero, on disconnect and when the turn ends; reconnecting restores
the current list. Only engine-reported background work counts, excluding
internal housekeeping. This indicator is currently available for Claude Code.
Codex and OpenCode do not yet supply a reliable complete background-task list
through Puppy's integrations, so they show no counter.

When the engine answers with a model other than the one requested (Claude Code
falling back because the requested model is overloaded or unavailable, for
example, or Codex rerouting a turn), the model's name in the session header and
the composer's **Model** value turn amber for as long as that model is the one
answering. A **Model switched** card marks where it happened, in the engine's own
words when it gives them, and **Requested model resumed** marks the requested
model coming back within the same turn. The prompt then ends with an **Answered
by another model** card just above its result line, naming every model that
stood in and whether it answered all or part of the prompt. Subagents running on
their own models do not count. The next prompt tries the requested model again.
Changing the session's model or engine clears the amber state once that change
takes effect. The backend holds that state in memory, so a restart clears it
too; the transcript cards remain.

Project-move confirmations use the same left-aligned cards, with green headings
and the paths and handoff details below. Interruptions, background waits and
engine-reported model notices also use these cards. Headings are green for
success, blue for active work or waiting, amber for interruptions, stops and
another model answering, red for failures, and neutral for ordinary model-change
notices. Engine switches and requested model/effort changes remain centered
dividers.

### Tasks: parallel work in isolated copies

Open a session and press **+ Task** beside **Main**. Each task is its own
conversation with its own engine choice, queue, approvals and Stop control,
working in an independent Git clone of Main's project that starts from Main's
current files, uncommitted changes included. Run several at once on different
features. A task can start while Main or another session is working in the
project: it then starts from the last commit, never from files the running
turn may be writing, and unpushed commits do not matter. With no uncommitted
changes that commit is all of Main's files. With uncommitted changes, **Start
task** asks first: **Start from last commit** (Cancel is focused) starts the
task from that commit without them, naming the commit, how many changes it
leaves out and of what kind. They stay in Main untouched; the task cannot see
them, its changes are applied beside them (a change to the same lines is a
conflict, never an overwrite), and both conversations note what its copy
lacks. Cancel keeps the refusal, so the task can wait until Main is idle or
the changes are committed. A task Main's agent creates starts from the last
commit in that case and its answer says so. New tasks initially
select Main's engine and use that backend's saved model, effort and
permission defaults. Adjust these choices before starting.
An unnamed task is named from its prompt's first line, or by a model when
**Generate a title from the task** is on (offered while Session titles are
configured; a typed name is kept). Attachments are locked while the task is
preparing. On a project with a long or unpacked Git history, preparing can take
a while - nearly all of it Git packing and copying that history - so the
progress dialog says on one line which step it is on and how far it has come
(for example **Packing Main's Git history · 7 left of 7,767 objects**, then
copying the history, checking it and copying Main's working files), with the
time taken so far counting beside it. On backends advertising
`operation-cancel-v1`, **Cancel**, Escape and clicking outside the progress dialog
stop preparation and clean up the task copy and staged attachments before any
agent starts. An older backend may finish after the dialog closes; a late reply
does not reopen its tab. Once started, use the task's **Stop** control.

- Tasks appear beside Main on every device, including tasks created while a
  device was away, without switching the selected conversation. They stay there
  until closed on that device or removed. Closing a tab keeps the task running;
  reopen it from the **Tasks** sheet.
- Two buttons between the **Tasks** button and **+** act on the selected
  task, never on Main: the eye opens **Review changes** and is greyed
  exactly when the task's menu row is (nothing to review while the task is
  running, queued, starting or held); the bin removes the task through the
  same **Remove task** confirm as its menu and the sheet, and is greyed
  while the task cannot go yet - while it is running, waiting for an
  approval or queued (stop it first).
- Drag task tabs to reorder them with the same drag card and sliding animation
  as workspace tabs. Main stays first; the order is saved in this browser.
- Running task tabs animate one, two, then three dots in a fixed-width slot,
  keeping the tab and its contents still. Reduced motion shows three static dots.
- Phone task tabs keep the desktop label space; swipe the strip horizontally
  to reach more tasks.
- The **Tasks** sheet lists every task with its state and latest answer. Tasks
  ready for review show **Review** in the sheet and their tabs.
- **Review changes** shows the changed files with a coloured diff; **Apply to
  Main** writes that delta into your working tree, refusing overlapping edits
  that would not apply cleanly. Applied tasks can keep going; the next review
  contains only what changed since. Paused prompts in Main or another session
  on the project leave it idle, even with settings changes queued between
  them. You can create, refresh and apply tasks without clearing that queue.
- **Refresh from Main**, directly below **Review changes** in a task's menu,
  replaces an unchanged task's files and starting point with Main's current
  working files, including uncommitted changes. Its conversation, directory
  and draft stay in place. Main and the task must be idle; task edits, staged
  changes and collisions with local ignored files are refused. The next model
  turn is told to re-read files before editing. Requires a backend advertising
  `session-task-refresh`.
- **Resolve conflicts** (on by default) lets a conflicting apply send one
  follow-up to the task's own agent with snapshots of the baseline, the task
  and Main, so the agent reconciles both sides in its copy for you to review
  again. Without **Apply to Main when done**, nothing is ever applied unseen.
- **Apply to Main when done** - a switch in the New task dialog and in each
  task's menu, off by default - has Puppy finish the task for you: once a turn
  of the task ends successfully and Main is idle, Puppy applies its changes the
  way the review sheet does, folds its conversation into Main and closes it.
  The New task checkbox starts unchecked each time you open the dialog.
  When Main has moved under the task, Git merges Main's newer changes with the
  task's; where both changed the same lines, Puppy merges Main into the task's
  copy with standard conflict markers and sends its agent one follow-up to
  resolve them, then tries again - at most eight rounds, so tasks applying into
  the same files one after another settle in turn. Tasks that apply cleanly go
  first, in the order they finished. A resolution that still holds unmerged
  files or Puppy's conflict markers is never applied, and nothing is written
  into Main while any turn works in its project. The tab carries an arrow
  turning into Main (↳) and reads **Resolving** during a conflict round,
  **Applying** once the task has finished, or **Waiting** while Main is busy;
  the Tasks sheet says where it stands. A task whose turn fails or is stopped
  waits for a successful one; switching it off leaves the task for review, and
  after eight rounds Puppy stops and says so in Main. Requires a backend
  advertising `session-task-auto-apply`.
- Task starts, applied changes (by hand or automatically), conflict-resolution
  rounds and merges of Main into a task appear as labeled, left-aligned cards
  in Main’s or the task's transcript, matching background-task updates.
- **Fold into Main** keeps a condensed, searchable copy of the task's
  conversation as a collapsible card in Main's transcript when the task is
  removed, with the files it applied. Optionally let Main's model see the
  newest folded tasks at the start of its turns.

Tasks need a Git repository; merging Main's newer changes into a task needs Git
2.40 or newer on that backend. Limits: 64 tasks per session, 50,000 files or
512 MiB per source snapshot, 64 MiB per review. Details and the exact
persistence contract are in [docs/session-tasks.md](docs/session-tasks.md).
The session menu's **Enable tasks** switch hides or restores the task strip;
disabling it requires removing that session's existing tasks first. **Show
status bar**, in the same menus, is the session's setting too: Main and every
task tab show or hide their head strips together, and the sidebar's context
menu on the session brings them back once they are hidden.

### Terminals, browsers and remote screens

Browser, terminal and remote screen identity and session-link rows stay on one line. When
space is tight, their edges fade and you can scroll sideways with touch, a
trackpad, or the mouse wheel, just like the chat chips and tab bar.

- **Shared terminals.** Open a terminal tab on any backend (xterm.js over a
  node-owned PTY, your configured shell command). Every terminal has a
  four-character ID and can be linked to one chat. Turns on a terminal-enabled
  backend carry a private bridge into these same PTYs (snapshot, type with or
  without Enter, press keys, wait for output), and the shipped guidance tells
  the model to use it only when you ask, with `@Terminal A8AR` or `@New
  terminal`. You both see and type in one screen. Typing and key presses say
  where the output they cause begins, and a wait looks at what follows the
  agent's last input - never at the line echoing the command it typed, which
  holds the very text that command was told to print. Ordinary shell work still uses the engine's own tools.
  Input resumes on PTY write readiness; ready output is combined into bounded
  bursts without a batching timer. Resizing signals the foreground application
  only when the grid changes. Each viewer's pending output queue is capped at
  4 MiB or 512 messages; a viewer that falls behind is disconnected without
  blocking other viewers or the terminal. Agent snapshots render only the
  requested tail after stripping terminal escapes, keeping large scrollback
  reads from needlessly processing every old line, and a wait reads the
  stripped output at most every 50 ms while it keeps arriving. See the
  [terminal latency audit](docs/terminal-latency.md) for measurements and limits.
- **Copy and paste in a terminal.** Selecting text copies it. Right-clicking a
  web address copies the whole of it, over as many rows as it takes, and a
  notice names the site (*URL copied · github.com*); a link that a program
  printed under other words gives its address. Right-clicking anywhere else
  pastes where the browser lets a page read the clipboard (HTTPS or localhost)
  and opens the browser's menu where it does not. Shift+right-click always opens
  that menu.
- **The engine CLIs themselves.** Every installed engine's name in the
  footer's status box is a link: it opens that backend's own `claude`, `codex`
  or `opencode` interactively in a shared terminal (a *Claude Code A8AR @
  backend* tab), signed in or not - the CLI is where you sign in. The backend
  runs the binary its engine driver resolves, never your shell, in a private
  scratch home of its own under the system temporary directory
  (`/tmp/puppy-cli-<uid>/<engine>/`, one per engine, kept between openings so
  the CLI's folder trust and `--resume` list carry over), so quitting the CLI
  ends the terminal and leaves the pane with **Close terminal** and **Start
  Claude Code** rather than a shell prompt. Pressing the name again returns
  to the CLI already open on that backend. An open CLI counts as that
  engine's running process: its updater waits for it. Backends from before
  this route show plain names.
- **Managed browsers.** Enable Browser on a backend that has Chromium and Puppy
  runs isolated headless instances, each with a four-character ID and its own
  profile. You get a live view in a tab with an address bar, back and reload
  controls, and full mouse and keyboard input. Mouse drags work as they do in a
  local browser - a page's scrollbars, text selection, sliders and drag and drop
  follow the pointer, even when it runs off the view, and the release still
  reaches the page. Browser launch can be cancelled;
  reload becomes **Stop loading** during navigation on backends advertising
  `browser-navigation-stop`. The pointer follows the page's
  standard CSS cursor on a best-effort basis, including links, text fields and
  resize cursors. It refreshes while hovering even if the mouse is still;
  custom cursor images use their declared keyword fallback. Cross-process
  frames, native widgets and drag feedback may differ from a local browser;
  unavailable lookups fall back to the default pointer. A pill beside the session link
  shows stream width × height in pixels and frames presented by your viewer
  per second (FPS); a static page can read zero. The pill stays hidden until
  dimensions and an FPS sample are available, and hides again when the viewer
  is paused or disconnected. Each replacement image loads
  off-screen before it is swapped into view, keeping only the newest waiting
  frame if loading falls behind. Over a slow connection frames are sent as the
  connection takes them, so the view shows the page as it is now at a lower FPS
  instead of running behind it. Pointer and scroll gestures start immediately,
  with subsequent events coalesced each display frame. The agent gets a high-level
  toolset for the same browser: navigate, snapshot the accessibility tree,
  click, type, hover, press, scroll, select, check, screenshot, switch pages,
  set the screen size, read console messages and network failures, upload one of
  the session's own attachments into a file input, and inspect downloads. It can
  close a browser an agent opened; the ones you open are yours to close. A page
  normally takes the size of its tab. The agent can hold it at another size, or
  put it on a phone's screen (390 × 844 unless it asks for another), where
  sites see a phone's browser and touch: its clicks are taps, your mouse is a
  finger that taps and swipes, and a page made for wide screens is shown whole,
  as a phone does. A pill then reads **Fixed size** or **Phone screen**, and its
  **Fit to tab** gives the page your tab's size again. An element keeps its
  ref from one snapshot to the next until the page loads a new document, a
  printable key types its character, text waits ignore case and spacing, and
  each action can return a screenshot of its result. A condition an action
  waits for that does not appear in time is reported in its result rather
  than as a failed action, a move within the current page answers at once,
  and a link or URL that turns into a download says so. A page the agent opens
  appears as a tab beside the chat without stealing focus, pages follow your
  light or dark theme, and an optional shared sign-in store carries cookies
  across all of a backend's browsers.
  For trusted WebGL pages on a backend without a usable GPU, turn on
  **Browser** in Settings under **Instance** or the relevant **Backends**
  row. **Software WebGL** then appears directly below **Browser**. Turn it
  on and open a new managed browser. The WebGL switch is off by default. It lets
  Chromium use its bundled SwiftShader CPU renderer when available. Running
  browsers keep the setting they launched with.
- **Remote screens over VNC.** *New VNC connection* dials any VNC server from
  the chosen backend and shows its screen in a tab that looks and behaves like
  the browser tab: the same toolbar, the same identity and statistics pills,
  the same stage, the same mouse, keyboard, wheel and touch handling. Give it a
  host and either a port or a bare display number (`1` means 5901); IPv6 goes
  in brackets. A password entered in this connection dialog is kept only in
  memory for the connection. *View only* watches
  without sending input. *Cancel*, Escape and clicking outside the connection
  dialog remain available while connecting; cancellation aborts the dial on
  backends advertising `vnc-connect-cancel`. Older backends finish their attempt
  and any successful late connection is closed without opening a tab.
  A Ctrl+Alt+Del button and a typing row (for
  phones, and for keys a soft keyboard cannot express) sit beside the address.
  Beside the dimensions and FPS, a throughput pill shows incoming VNC traffic
  at the backend in B/s, KiB/s or MiB/s, refreshed once a second (zero when
  quiet). It measures the encoded stream before decoding, excluding TCP/IP
  overhead and the separate stream from the backend to your console.
  The dimensions/FPS and throughput pills stay hidden until their readings
  are available, and hide again when paused or disconnected; valid zero
  readings remain visible.
  Puppy is the VNC client itself - no viewer, proxy, gateway or extra package
  is installed. It speaks RFB 3.3 through 3.8 with the ZRLE, Hextile, Zlib,
  RRE, CopyRect and Raw encodings plus desktop resize and clipboard text,
  decodes the screen on
  the backend, and sends your browser only the parts whose pixels changed, as
  raw pixels the canvas can paint without decoding anything. An area the server
  sends again as it was is not passed on, and a rectangle the server
  merely moved carries no pixels at all. Full-screen refreshes stream in bands
  so large screens remain complete even when they exceed the viewer's delta
  queue limit. With the tab hidden, in a background
  window, or with no viewer attached, and no agent call in the last two minutes,
  Puppy stops asking the server for frames altogether; the connection is dropped entirely after the unattended timeout,
  and reopening the tab dials again. Every connection has a four-character ID,
  and closing its tab closes it. A server that goes away is reported in the pane
  itself, with the reason and a *Reconnect* button; Puppy redials a few times,
  with a growing pause, and then waits for you rather than filling the screen
  with notifications. Cached frames cannot change a disconnected pane back to
  *Connected*; that requires a successful reconnection status from the backend.
  The agent gets the same screen as a toolset: look at it, move, click or tap,
  drag or swipe, scroll, type, press keys and shortcuts, send a short batch of
  such steps in one call (up to ten: click a field, type, Tab, type, Enter,
  every step checked before the first is sent, with a wait where a menu, dialog
  or page has to open first; a wait that runs out ends the batch there, and
  nothing after it is sent), read and set the text on the
  remote machine's clipboard, wait for the picture to settle
  or to change, and connect or disconnect. The clipboard carries text exactly
  and in full, also what is scrolled out of sight: the agent copies there and
  reads it, or sets it and pastes there. It gets what the server shares (some
  share nothing), any language where the server speaks RFB's extended clipboard
  and Western European (Latin-1) text to one that does not; it is text only,
  up to 32,768 characters at a time to the server, and is not synced with your
  own clipboard. Screenshots are PNGs Puppy builds
  from the decoded framebuffer itself, reduced by a whole factor to what the
  engine's model reads at its own size - 2000 pixels a side for Claude, up to
  6000 for Codex (which is asked to read them at their original detail), and
  for OpenCode Claude's size with an Anthropic model and otherwise one whose
  shorter side is at most 768 - so a position read off the picture stays true.
  Every coordinate is a remote screen pixel, so the agent works the machine the
  way you would, or a position the agent measured in its last picture, which
  Puppy scales and offsets for it. Each action can return its own picture of the result: Puppy
  waits for the part of the screen the agent last looked at to react, says what
  changed and where or that nothing did, and answers a picture identical to the
  last one with a short note. Areas a server sends again unchanged, a blinking
  text cursor and a video or clock that was already moving before the action do
  not hold that picture up. A shortcut can be written as one key
  (`Control+Alt+Delete`), and an argument a tool does not take is refused
  rather than ignored. `@VNC A8AR` in the chat box
  points it at an open connection and `@VNC 192.168.1.10:5900 password` at a
  server to dial; the `@` menu's *New VNC connection* wizard builds either for
  you. Passwords included in a prompt are saved with that conversation; to
  avoid this, connect through the VNC tab's dialog and mention only its ID.
  A screen the agent touches opens as a tab beside the chat, so you can
  watch it work and take over at any moment.
- **Windows desktops over RDP.** *New RDP connection* dials a Windows Remote
  Desktop server from the chosen backend into the same kind of tab as a VNC
  screen: the same pills, Ctrl+Alt+Del button, typing row, unattended timeout,
  ID and agent toolset, but for the clipboard. Give it a host (port 3389 unless you write one), a user
  name (`user`, `DOMAIN\user` or `user@domain`), the password, and one of the
  dialog's desktop sizes (1280 × 800 unless you pick another; the agent may ask
  for any size from 200 to 4096 pixels a side, and the server has the last
  word). Puppy is the Remote Desktop client itself, with nothing installed: it
  signs in with Network Level Authentication (CredSSP with NTLMv2, not
  Kerberos, inside TLS), sends the password only after the server has proved
  it holds both the password's key and the TLS key the connection is
  encrypted with, and keeps the password only in memory. A server that allows
  connections without Network Level Authentication is reached over TLS alone;
  given no user name, it shows its own sign-in screen. The tab's address
  tooltip names the user, the security in use and the certificate's SHA-256
  fingerprint, because Remote Desktop certificates are almost always
  self-signed. Puppy asks for plain bitmaps only (Interleaved RLE or
  uncompressed, at 15, 16 or 24 bits per pixel) and decodes them on the
  backend; keys travel as scan codes and typed text as Unicode, so any
  keyboard layout types the right characters. With nobody watching, Puppy
  tells the server to stop sending the screen and asks for it again when you
  or the agent look. Closing the tab disconnects and leaves the Windows
  session running and locked for the next connection. `@RDP A8AR` points the
  agent at an open connection and `@RDP host user password` at a server to
  dial; the `@` menu's *New RDP connection* wizard builds either. Not
  supported: legacy RDP security, servers that hand out client licenses
  (Remote Desktop Session Hosts with licensing configured), smart-card sign-in,
  redirection by a connection broker, and the clipboard, audio, drive and other
  channels.
- **Finding what is already running.** Browsers, terminals and remote screens
  belong to their backend, not to the console that opened them,
  so one an agent opened while no console was watching, or one opened from
  another machine, has no tab in this console. *New browser*, *New terminal*,
  *New VNC connection* and *New RDP connection* list what the chosen backend
  already runs of their kind - who started each, the session it serves, what
  it runs or reaches, and when - with the ones that have no tab here first. A
  click shows it in a tab, attached to that same browser, terminal or
  connection rather than a new one. A session's chat head also shows a chip for
  each browser, running terminal and remote screen its backend binds to that
  session (a screen is bound to the session whose agent last used it), with a
  tab here or without, and a click opens it beside the chat. *New browser* still opens a browser at once
  when its one backend holds nothing else to show.

### Agents that delegate and collaborate

- **Spawned agents.** `@Spawn an agent on build-node using codex at high effort
  and review the changes` starts a
  non-interactive engine run on any backend, or up to twelve in parallel -
  identical runs, or a mix of engines, models and backends in one call (one
  directive for each, all started or none). The
  `@` menu's wizard inserts the selected settings without a trailing “to”,
  leaving the task wording to you. Sent directives render as blue mention
  tokens with or without “to”, each covering its whole directive with the model
  id however the engine spells it (`fable[1m]`, `provider/model:free`); the
  agent takes the task from your surrounding request. A
  session hosted on a backend spawns on that backend only. The spawning turn
  waits for the answers and acts on them: a wait returns as soon as one of
  the agents has an answer the turn has not seen, or as soon as you steer
  the turn, gives each answer once, and blocks up to five minutes a call
  where the engine allows a tool call that long. An answer is normally the whole
  exchange, but the agent may reply to a finished spawned agent to continue
  that agent's own conversation - a point to clarify, a claim to challenge -
  rather than spawn a fresh one; replying is the agent's option, never
  required. Jobs die with their turn, renew their inactivity timer only on
  real progress, and use the executing backend's timeout settings unless a
  limit is explicitly supplied. Defaults are ten minutes without progress and
  two hours total, counted afresh for each reply; either can be set to
  unlimited.
- **Session references.** Type `@Session-` to select one, several or all
  sessions, including archived ones. The picker follows your typing:
  `@Session-P` lists names starting with P (case-insensitive). It inserts
  readable links such as `@Session-Project-plan-A7K2`; spaces and punctuation
  in names become hyphens. Each four-character uppercase letter/digit ID is
  permanently reserved by the controller across its backends, survives renames
  and restarts, and stays reserved after deletion. The name is only a label;
  the ID determines the target. All sessions has its own `@Session-All-XXXX`
  link. IDs are unique within one controller, not across independent controllers.
  Remote execution requires the backend's `session-short-references` capability.
  A backend connected to several controllers requires an explicit UUID reference
  to avoid ambiguous short IDs; older UUID mentions still work. Alias reservations are included in backups.
  The agent can then read their transcripts, search
  their histories with exact-message links, and, when you ask, send them a
  question, a task, a steering instruction or a stop. It may name a session by
  its stable reference, its four-character ID or the link itself. A read is
  one prompt per row with that turn's final answer unless it asks for the
  messages, from the oldest, from the newest or between two points, and every
  page is sized to fit one tool result: a long text keeps
  its start and its end and says how to read it whole. Read as messages, a
  tool call shows its tool and arguments and a turn's end says how it ended,
  and a search hit opens with the messages either side of it in one read;
  looking for a session by name matches every word given, in any order. One
  search covers all the chosen sessions at once and lists the ones that match,
  the best first.
  **All sessions** means
  every session but the one you are typing in. The sessions you mention stay
  the agent's boundary in later messages too, until you mention others: its
  "all" then means those, and a session outside them is refused with the ones
  you chose named, since only your mentions widen it (with nothing mentioned
  yet it may read every session). An unreachable backend is
  named only where it leaves something out - a search of every session, or a
  session it could not find - never beside sessions that answered. Each request leaves a
  **View request** card in the transcript; its sheet shows the request's state,
  kind, creation time and deadline, then every session it went to with that
  session's state and its answer or error. A request's answer is the end of
  the turn that answered it - its earliest messages go first when the turn ran
  long - and the agent lists its requests and workflows newest first, reading
  their answers one request at a time. A request always says what it is (a
  question, task, steer or stop), the agent can name one by the id it chose
  when sending it, and sending or checking a workflow can wait up to 25
  seconds for the answers in the same call. A session's name opens it, and
  **Stop remaining work** cancels whatever the request still has pending.
- **The session's own history.** The picker lists the session you are typing
  in first, marked *this session*, and the agent can read and search its own
  conversation whether you mention it or not - all of it, not only what its
  context still holds. To go through a long history ("scan this session and
  list the bugs we have not fixed yet") it reads one row per prompt with that
  turn's final answer, without the tool output, then checks what it found
  against later turns and the work itself, linking each finding to its
  message. A session never sends requests, steering or workflows to itself.
- **Coordination.** Ask for a plan and the agent can build a finite workflow of
  up to 24 question or task steps with dependencies across sessions, watched
  from a **View workflow** card in the transcript. Workflows survive restarts
  and never create new sessions on their own. One request can address up to
  512 sessions; requests default to a one-hour deadline and workflows to two
  hours, never more than two hours from creation.
- **Task tools.** In a session with Tasks, Main's agent can list its tasks
  with each one's phase - working, resolving conflicts with Main, finished,
  applied - read their conversations and their changes, whole or one file at a
  time, and, when you ask, start a task, message or stop tasks, refresh them
  from Main, remove them, or have them apply to Main when done. It can also
  wait until tasks are finished, applied, or folded into Main and closed, then
  carry on: "wait until the login task is resolved and folded, then run the
  tests". While Main's agent waits, Puppy may apply finished tasks into Main; the wait returns only after
  any apply it allowed is over. Type `@` in Main's chat for its tasks
  (`@Task-Fix-login-12` - the name is only a label, the number is the task's),
  **All tasks**, and **New task**, whose wizard inserts `@New task` or
  `@New task using codex <model> at high effort` for the agent to start one.
  Inside a task, the agent sees its own changes and whether they would apply
  to Main, can merge Main's current files into its copy with Git and resolve
  the conflicts, can wait for its sibling tasks, and can ask Puppy to apply it
  to Main when done; **Apply when done** in a task's `@` menu inserts that
  request, so "add this feature, then @Apply when done" merges, folds and
  closes the task on its own. A look at a task (its status or changes) never
  waits out another task operation: it names the one under way, and an
  operation that outlasts the tool call that started it writes how it ended
  into that conversation.
- **Engine checks.** Ask which CLI version a backend runs, whether an engine
  is signed in and ready, or how much of its weekly allowance remains. The
  read-only `puppy_engines` tools list nodes and engines and check one engine
  at a time. They use Puppy's latest observations and show their age and
  source. Checking starts no CLI, model request or account refresh.
  You can give the agent a time limit and a minimum percentage to keep.
  Its default guidance says to check before and during work, allow a margin,
  and stop at the first limit or pause if the balance cannot be verified.
  This relies on agent polling. Usage can change between checks. A weekly
  observation older than five minutes or without a reset time cannot confirm
  the balance for a limit. See [engine checks](docs/shared-usage.md#engine-checks-by-agents).

All of this reaches the model through turn-bound MCP bridges Puppy starts for
each prompt turn, on every engine. Each tool group has editable guidance in
**Settings → System prompt**. The tools keep their built-in instructions
about how calls work and which data they can access.
On Claude Code the bridges' tools that only look - screenshots, page and
screen snapshots, lists, reads and waits - are allowed up front, so in auto
mode they run at once instead of each waiting for Claude Code's safety check;
actions such as clicks, typing, sending and spawning still take whatever the
session's permission mode decides. Such look-only calls sent together - a
conversation read, a page snapshot and a screenshot, say - are answered side
by side rather than one after another (one turn's searches still take their
place on the node one at a time); an action waits for them and runs alone, in
order. Claude Code otherwise holds MCP tools back until the model looks them
up, and every turn is a fresh start: so a bridge the session called or looked
up within its last 5000 events, or that the prompt names with one of the `@`
mentions, has its tools loaded up front, and the model calls them without a
lookup first.
The API-only headless package provides the same bridges without running a web
UI, including the backend's configured browser, terminal, remote screen,
spawn and task policies.

### Prompts on a schedule

The clock in the sidebar's footer opens **Schedules**, a cron for prompts. A
schedule names its prompt, the backend, engine, model, effort and permissions
it runs with, and a working directory there or a fresh scratch workspace for
every run. It repeats **once** at a date and time, **every** N minutes, hours or
days from a start, **every day** at one or more times, on chosen **days of the
week** or **days of the month** (including the last), or by a five-field **cron
expression**; it can end on a date or after a number of runs. Times are this
instance's own wall clock, and the editor shows the next runs as you type.

Every run is a new conversation on that backend, kept out of the sidebar: open
it from the schedule's **History** to read every step, answer an approval or
carry on the conversation, and its chat head names the schedule and run. The
history keeps each run's state, timing and the first part of its final answer.
Only one run of a schedule works at a time: one that cannot start on time -
the previous run still working, the backend offline, Puppy not running - either
runs as soon as it can or is skipped, as the schedule says. A time limit (60
minutes by default) stops a run that works too long; **Run now** and **Stop**
work from the card, and the card's switch turns the schedule off. The newest
10 conversations are kept by default.

**Notify me** tells you about failed, stopped, missed and approval-waiting
runs, about every finished run, or only when the agent flags something: the
run is asked to end its answer with a `NOTIFY:` line when the result needs you,
so "check /var/log for the last 24 hours and tell me if anything needs
attention" becomes a notice only on the days it matters. Notices go to the
notification history and every open console, and can also run the completion
alert command with the notice's text as `{message}`. See
[scheduled prompts](docs/schedules.md).

### Find anything, on any backend

The sidebar box filters sessions by title, location and backend as you type.
While it is in use, three ticks inside it - Name, Path and Backend - choose
which of those it looks in: all three by default, at least one always, and
remembered in this browser. Clearing the search with its × (or Escape) puts
all three back. You can also start from the list: click a session once to
select it, or reach it with Tab, and type - the letters go to the box as a new
search, in place of any words left there.
The advanced **Search** tab searches the full history of every online backend:
prompts, replies, thinking, tool activity and system notes, with phrases,
`-exclusion`, `OR`, kind filters, a time window, relevance or newest ordering,
and grouped results. A slow backend holds nobody up: what the others found is
on the page while the status line says who is still searching, later results
are sorted in without moving the one you are reading, and **Cancel** keeps
what was found. Words match from their start; words of one or two letters
match only whole. Once a search has run, changing a backend, kind, time or
sort filter searches again at once for the same query; the query box searches
only when you press Enter or Search. The Sessions row narrows a search to the
sessions you choose: **Add session** opens a list of every session by backend,
with a filter at its head, and each one you tick becomes a chip with its own ×
(**All sessions** puts everything back). A chosen session's tasks are searched
with it, and the backend chips then follow the sessions chosen. The query box
says what a search will cover: all session history, one backend, one session
by name, or how many sessions are chosen. Chosen sessions stay in this page's
history but are not kept across a reload. Opening a hit lands on that exact
message with a window of history around it. A search that takes longer than 8
seconds is stopped and says so, and the searches agents run never take the
places kept for yours. The index behind it is made from your conversations and
belongs to the backend that holds them: when an update changes its shape it
builds itself again in the background, the session used last first, and the
Search tab says while it is still building. See [worker
threads](docs/worker-pools.md).

### Never lose your place

- **Your spot in every conversation.** Flip between tabs - sessions, Main and
  task tabs, Settings, Search, a terminal - and an idle conversation comes
  back to the message you were reading, at the same height, even if the
  window or pane changed width meanwhile. A running turn, or one that ran and
  finished while you were away, shows its newest message instead, and closing
  another tab or selecting the tab you are already on never moves the
  transcript. The spot lives in this page only: closing the tab or reloading
  starts from the latest message again.
- **Browser Back and Forward.** Navigate between tabs, Main and tasks, submitted
  searches, result/message locations and Settings backends. Back dismisses the
  top dialog, phone drawer or Host activity panel; Forward reopens supported
  surfaces. Settings drafts and recent reading/search positions stay in place.
  History never repeats a command or recreates a closed terminal, browser or
  remote screen connection. Leaving a form runs its usual cleanup; Forward opens a fresh
  form. Reload restores available views and message locations, while recent
  search results and dialog reopen state live only in this page's memory.
  Dialogs also have a close X in the header; it follows the same dismissal and
  cancellation behavior as Escape.
  See [browser history](docs/browser-history.md) for the full behavior.
- **Tabs and splits.** Sessions, terminals, browsers and search open as tabs;
  drag a tab to the edge of a pane to split the workspace. Tab layout is
  remembered per browser. Drag a divider or use its arrow keys to resize panes;
  double-click a divider to reset it.
- **A session in its own window.** Right-click a session's tab and choose
  **Move to new window** to take it out of the workspace into a separate
  popup window, sized and placed like the pane it leaves. A browser set to
  open new windows as tabs opens a tab instead and a notice says so; drag
  that tab out of the tab bar to give it a window of its own. That window holds
  just the session - its tab, Main and its tasks, the chat and the composer -
  with no sidebar and no other tabs. It is a console of its own, so you can
  open the same session in the main window again at any time. It follows the
  console's light or dark theme, never changes the main window's saved tabs,
  and closes when you close its tab. A link to another session opens in the
  window it came from, or in a new console tab once that one is closed.
  Browsers, terminals and remote screens its agent opens appear in the window it
  came from. If the browser blocks the pop-up, a notice says so and the tab
  stays where it was.
- **Sidebar width.** Drag its right edge to resize it, or double-click to reset
  the width. Its minimum fits every footer button and the CPU reading at 100%,
  including when restoring a saved width or opening the phone drawer. Pull
  farther left to slide it off the left edge while it fades out; the
  workspace's menu button or a drag from the left edge opens it again.
- **Status at a glance.** Every session row shows a spinner and a running clock
  while its agent works, the backend it runs on when idle, and task activity or
  a waiting approval. The executing backend owns the clock: refreshing,
  reconnecting or opening another browser preserves elapsed time, including
  across consecutive queued turns. The footer lists every backend with its
  Puppy version and each of its engines with sign-in state, an orange *Ready*
  when a newer CLI is published, a green spinner beside the status while a
  session or task uses that engine on that backend (hover to see its models), and the remaining
  weekly quota where the engine reports it. An installed engine's name is a
  link (only the pointer says so) that opens its CLI in a shared terminal on
  that backend. Claude and Codex entries with
  verified matching provider, user, account/workspace and quota bucket share
  the newest percentage across
  connected backends. Hovering the percentage opens a card with what is left and
  used, when it resets, which backend reported it and when, and the last seven
  days: a line of what was left, rising where a new week began, what each day
  used and the average a day (`~` marks a day whose readings lie so far apart
  that the use between them is spread evenly). Each backend keeps the readings
  its own engines reported, for eight days, and they are part of its backup; the
  line joins those of every connected backend on the same account. Other
  accounts and model-specific allowances stay separate; engine readiness and
  upgrade status remain per backend. See [shared usage](docs/shared-usage.md)
  for identity requirements and freshness rules.
- **Host activity.** The CPU reading in the footer's corner (a bare
  percentage beside the connection dot, which pulses red while the console has
  lost its instance) opens a box under
  the engine stats. CPU, Disk, Latency and Processes each have a chevron to
  collapse or expand their contents. Every opening shows them collapsed,
  except a section whose status is not green, which opens by itself once the
  box has read it: CPU when a node cannot be read or works at 90% or more,
  Disk when a filesystem is 90% full or more or did not answer, Latency when
  a round trip fails (Processes has no status of its own). A section that
  stops being green while the box is open opens too, and none folds away by
  itself. A chevron you press keeps your choice through live updates until
  the box closes; the next opening starts over.
  Each node draws its own CPU over the last quarter of an hour - the
  instance's own chart keeps moving with its live reading - beside its cores,
  load, memory and uptime. Under Disk, each node lists the free space on every
  filesystem its work lives on: the one holding Puppy (or the headless
  backend) and its data, marked **Puppy**, and every one holding a session's
  project. Each row has a meter of the share in use that turns amber from 90%
  and red from 95%, and a hover names the filesystem, the sizes and the
  projects on it. The reading is best effort: a mount that does not answer
  within a second (a network share whose server went away) shows "no answer"
  instead of holding up the box, and is asked again on a later read once it
  has come back. Where backends are paired, the instance
  samples the round trip to each reachable backend every four seconds, even
  with the box closed or no browsers connected. It keeps only the last 40
  successful measurements per backend in memory, so opening the box loads an
  already populated sparkline. A restart or newly online backend starts a fresh
  series; offline, removed or changed connections lose their old readings, and
  recovery wakes the sampler immediately. The measurements sit side by side,
  scaled to their own peak so one slow round trip
  reads as the spike it was. Only reachable nodes appear: an unavailable
  backend is left out of the box entirely - no chart, no round trip, no
  processes - rather than being probed, and with none of them reachable the
  round-trip section goes with them. Under that, every node lists the
  processes Puppy is running there as a tree drawn with real branches, a
  corner closing each last child: the engines, their turn-bound agent bridges,
  managed browsers and terminals, each with its CPU share and memory, folded
  where a row repeats (*agent bridges ×5*) and trimmed with a *+n more* where
  a branch is too wide or too deep to read. A click on a managed browser's or
  a terminal's row, or on any row under it, brings that tool's tab forward,
  or opens one when this console has none; on a phone the drawer closes so
  the tab shows. With the keyboard, Tab reaches the tool's own row and Enter or
  Space opens it. VNC and Remote Desktop connections run inside Puppy's own
  process, so they have no row of their own. The box slides in under the engine
  stats and slides shut again the way the sidebar's other panels do, the
  engine stats giving up their height in the same motion. The console polls
  the panel only while it is open and the page is visible. Each backend keeps
  sampling in the background, retaining up to half an hour of CPU history in
  memory; none of these readings is written to disk.
- **Notices that stay readable.** Confirmations, warnings and failures appear
  as compact messages in the bottom-right corner, coloured by outcome and worded
  the same way wherever they came from. Long text, including URLs, paths and
  unbroken identifiers, wraps inside the notice on desktop and phone. The same
  notice arriving again counts up on the row it already occupies (*2 ×*, *3 ×*)
  and restarts its timer instead of stacking copies; anything naming a next
  step stays up longer. With a mouse or trackpad, every notice ends in a small
  ✕ strip that dismisses it at once; on touch, hold a notice to keep it or swipe
  it right to dismiss it.
  Engine notices use readable messages: approaching a usage limit is distinct
  from reaching it, with the reported percentage and local reset time when
  available. Native warning text is preserved, retries remain activity updates,
  and unfamiliar codes get a cautious description. Diagnostic JSON stays out
  of notices. See [Engine messages](docs/engine-messages.md) for each engine's
  coverage and compatibility behavior.
- **Notification history.** Every notice shown is also kept by the instance,
  so a line that scrolled away can be read later from any browser. The tray in
  the footer, between the usage chart and *Sign out*, slides open a box under the
  engine stats listing the last 100 notifications newest first - each with its
  outcome dot, its text and the time it last arrived. Clicking the tray again
  or the box's Notifications header hides it, keeping the history. It shares
  that space with the host box. A notice repeating the
  newest entry counts up on it (*2 ×*) rather than adding a row, and the
  oldest entry falls away past 100. The count in the box's head is a pill with
  a clear beside it, enabled only while there is something to clear: one press
  empties the history for every console. The list is stored in the instance's
  database, updates live in every open console, and a notice raised while the
  instance is unreachable is reported once the connection returns.
- **Token usage.** Every node keeps a ledger of the tokens its engines used:
  each session turn as it ends, split by model where the engine breaks a turn
  down, plus spawned agents and session-title runs. Codex uses its recorded
  per-turn usage when available, including compaction and native subagent
  responses attributed to that turn. Cache reads and writes each come out
  of input once. A stopped run counts the usage Puppy can recover.
  The chart button in the footer, between the schedules
  clock and the notification tray, opens a sheet that asks the instance and every reachable
  backend at once and names any it could not ask. Pick the last 24 hours,
  7, 30 or 90 days, or all of it; tiles give the total, fresh input, cache reads
  and writes, output with its reasoning part, and turns. The stacked chart
  splits each hour for the 24-hour range, or each day (or week or month), by
  backend, engine or model and counts all tokens or only input, cache or
  output; each engine keeps its own colour and every series keeps its colour
  as the choices change. Hover, tap or use the arrow keys to read a column in
  the line above the chart, where every series keeps its place.
  Under it, a breakdown table lists every series with its share, and the
  heaviest sessions open with a press. Deleting a session never rewrites what
  it used. Each ledger lives in its node's database; the browser remembers
  only its three choices. See [token usage](docs/token-usage.md).
- **Completion alerts.** Run separate success and failure commands on a chosen
  backend when a session finishes everything it had queued (play a sound, ping
  your home automation). Leave either command empty to skip that outcome;
  stopped turns stay silent. Test either command before saving; **Cancel** stops
  a running test and its child processes on capable backends. Effects already
  completed by the command remain.
  Placeholders and `PUPPY_*` environment variables carry the session, engine,
  model, status, duration and directory. Arm or silence it with the bell in the
  footer. A scheduled run never fires it by itself: its schedule decides what
  is told, and can run the same command with the notice as `{message}`.
- **Backup and restore.** Export one `.tar.gz` with settings, accounts, backend
  registrations, sessions and transcripts, schedules and their run history,
  notification history, the words
  added to the spelling dictionary, the instance's token ledger, uploads,
  scratch workspaces, task copies, tabs and drafts. Import validates the whole
  archive first, only runs while the instance is idle, and rolls back if the
  install fails. **Cancel**
  stops export preparation or import upload/validation and removes staging.
  Once restore starts replacing live state, it finishes or rolls back safely;
  the progress dialog then offers **Close**.
  The archive includes this instance's TLS identities and saved workspace
  conflict copies, plus the exporting browser's Puppy tabs and drafts. It
  excludes remote backend data, ordinary project directories, managed-browser
  profiles and shared sign-ins, and engine credentials and native histories;
  back those up separately if needed. The compressed archive is held to the
  card's **Archive limit** (16–16384 MiB, 512 MiB by default) for every export,
  saved backup and import; any one file inside may be twice that and the
  unpacked contents four times, never less than 1 GiB and 2 GiB, in at most
  50,000 archive entries. A backup past the limit names its own size, so the
  limit can be raised to fit. A scratch workspace or task copy that is a Git
  work tree goes in as a task copy is made: its repository, every file Git does
  not ignore and its AGENTS.md/CLAUDE.md, while what the project's own
  `.gitignore` excludes (a cache, build output, a chroot) is left out and named
  in the result. Links inside working copies are kept exactly as written and
  restored as links. What a backup cannot hold - a socket or pipe, one file past
  the per-file bound, another filesystem mounted inside - is left out by name,
  and a copy that alone would pass the entry or unpacked-size bound is left out
  whole and restored as a missing copy. The backup is still made, and what was
  left out follows "Backup saved" in the card's history (a warning when it was
  more than what Git ignores) and "Backup ready" in **Export backup**'s notice.
  Restore requires the
  current database, configuration and archive shapes; older shapes are refused
  without automatic migration.
  The same card can save compressed backups on the instance's machine, daily
  at a chosen local time or with **Run now**, even when scheduling is off.
  Set an absolute destination directory and 1–100 retained copies; the switch,
  time, path, count and archive limit take effect with **Save**. Scheduling starts off, at
  03:00 with 7 copies in the data directory's `backups/` folder. Busy work makes
  a backup wait for idle time; a missed daily run is coalesced into one attempt.
  Rotation removes only this feature's older copies after a successful backup.
  A short history shows outcomes and repeatable **Download** links for saved
  copies, each with a bin that deletes that copy's archive file after a
  confirmation (a copy whose file is missing or was replaced only leaves the
  list, and the file at its place is left alone); a failed or rotated line's bin
  clears it from the list without asking. Both are refused while a backup,
  export or restore runs. Scheduled backups and Run now include server-side data without
  browser-local tabs or drafts. The schedule and history are backed up; saved
  archives themselves are excluded. Backups are not encrypted.
  See [Backup and restore](docs/backups.md) for scheduling, retention and coverage.
  The card measures approximate uncompressed file storage for this instance's
  backup-covered data when Settings opens, including the database's live sidecars.
  It counts working copies as a backup takes them and excludes remote data,
  ordinary projects, caches (what Git ignores in a working copy included), logs,
  exported archives, and browser-local tabs and drafts; the compressed download
  size will differ.

Long operations use a shared progress dialog with **Cancel** during preparation,
including task review/apply, scratch and project moves, backend add/edit/test, engine refresh,
listener verification and workspace sync. It appears only once the work has run
for five seconds, so anything that answers sooner never interrupts, and shows how
long the work has taken, counting each second, beside the step it is on where the
backend names one. A task's review and apply name every step, a wait for another
operation on the same project included, and end only at **Cancel** or their own
bounds, never at a deadline of the console's; an interrupted one leaves nothing in
the task's copy that refuses the next. Saves, file
applies, remote-session creation and backend upgrade handoffs finish safely once
their commit begins.
**Stop update** can stop a running engine CLI updater and keeps its output and
version recheck. These backend controls are negotiated; older peers retain their
existing behavior. Search has **Cancel**, and sign-in has **Stop waiting** while a
request is pending. See [cancellation behavior and audit](docs/cancellation.md).

## Multi-machine

Puppy's console is a **controller**. Any number of other machines can be paired
as **backends** from Settings → Backends, either full Puppy instances or the
API-only headless package, by pasting a pairing block or entering a URL and
API token. Enter in an Add backend text field submits the form. Failed adds
keep their inline error and entered values; failed removals keep the backend
and show a named error so you can retry. Your browser only ever talks to the
controller, which proxies HTTP and WebSocket traffic to the backends it
authenticates with their API tokens and pinned TLS certificates.

In Engines and Settings → Backends, disconnected backends cycle through their
configured URLs; the version follows the displayed address with consistent spacing.

- Sessions on a backend appear in the same sidebar, merged with local ones by
  activity, and open in the same tabs.
- Terminals, browsers, spawned agents, search and session references work on
  every capable backend.
- An unreachable backend is detected by the controller alone, shown muted with
  its last known sessions, and probed with back-off until it returns.

### The headless backend

`backend/` builds a single-file, API-only runtime with no web UI and no cookie
login:

```sh
python3 backend/build.py
backend/dist/puppy-backend.pyz --version
```

On the remote machine, create its private configuration once with the
`pairing` command (it prints a pasteable pairing block with the API token and a
SHA-256 certificate pin), then run it through the bundled launcher. Fresh
backends default to HTTPS with a self-signed identity Puppy pins; a CA-issued
certificate or explicit cleartext are options. With the launcher in place the
controller can **upgrade backends from Settings**: it builds a matching
artifact, self-tests and signs it, the backend replaces itself atomically only
when idle, and the launcher health-checks the new version and rolls back if it
does not come up. An optional **Auto-upgrade when idle** switch does the same
without you.

[backend/README.md](backend/README.md) covers pairing, TLS choices, the systemd
example, and every wire contract; [docs/current-contract.md](docs/current-contract.md)
lists the protocol requirements. Only API protocol 2 peers are accepted.

### Remote workspaces

A session on one backend can work on a project directory that lives on another.
The engine works in a private mirror on its own machine; the controller
synchronizes the two between turns, byte-verified and crash-safe, and never
lets the backends talk to each other. Edits that diverge on both sides become
conflicts that keep both versions until you pick a side in the **Linked
workspace** sheet; the losing bytes are preserved so nothing is silently
overwritten. On phones, the sheet stacks its action buttons so the terminal's
backend name stays readable; long button labels wrap within the button.

## Settings

- **Instance** – name, default working directory, terminal command, bind IP and
  port, and HTTP or HTTPS with a generated or imported certificate. This card
  also has switches for **Browser**, **Software WebGL**, and **Shared cookies & storage**.
- **Engines** – per backend: sign-in state, installed and latest versions, a
  **Refresh** and an **Update** button that runs each vendor's own updater
  (`claude update`, `codex update`, `opencode upgrade`), plus an **Engine
  updates** schedule for unattended updates that tries each new version once.
  An npm-published release must remain unchanged for ten minutes after the
  backend first observes it before a manual or automatic update can run.
  Updates are refused while that engine has running sessions, queued work,
  spawned jobs or its CLI open in a shared terminal; automatic updates wait
  until it is idle. New turns are refused while its updater runs.
- **Usage refresh** – how often each backend refreshes its read-only account
  usage snapshot without starting a model turn (Codex today), with an on-demand
  refresh control. Claude supplies fresh percentages during turns. Account-bound
  readings are kept in memory: after a restart, a fresh reading from that backend
  or a verified matching peer is needed. Unidentified historical readings are
  never assigned to the current login.
- **File uploads** – the per-file attachment limit on each backend: 8 MiB by
  default, configurable from 0 to 1024 MiB; **0 disables uploads**.
- **Shared files** – every conversation holding files its agents shared, on this
  instance and each connected backend, the fullest first, with tasks, archived
  sessions and scheduled runs included; a row opens that conversation's files to
  delete what is no longer needed.
- **Completion alerts** – success and failure commands, their shared backend,
  and a test button for each outcome. The enabled switch and sidebar bell
  control both commands; tests run the entered draft even while alerts are off.
  Both commands are included in Backup & restore. See
  [completion alert configuration](docs/completion-alerts.md) for the saved shape.
- **Session titles** – the switch, then which backend, engine, model and
  effort name unnamed sessions and tasks from their first message, the prompt
  they are given (with `{message}` where the message goes, and a reset to
  Puppy's default, offered while the prompt differs from it), and **Try it**,
  which titles a sample message with the values on the card before they are
  saved. The switch applies immediately; the rest waits for Save. See
  [Session titles](docs/session-titles.md) for the saved shape and the manual
  preparation step.
- **Timers** – per backend: release checks, model catalog and sign-in caching,
  and how often the backend re-checks whether each session's directory is a
  Git repository with uncommitted or unpushed work (15 minutes); for this
  instance, the controller's polling and synchronization intervals. A backend from before the Git check keeps its
  other timers editable with that row disabled. Validation and save errors
  appear beneath the affected field; edit it or press Escape to clear the error.
- **Timeouts** – per backend: maximum agent turn duration (2 hours), maximum
  background task duration - how long a turn keeps waiting on background tasks
  after the agent answers (24 hours; that wait does not count toward the turn
  duration) - spawned-agent runtime (2 hours) and inactivity (10 minutes), and
  unattended terminal, browser and remote screen (VNC and RDP) timeouts (15
  minutes each). Values are
  seconds; **0 means unlimited**. Turn and spawn settings initialize new runs;
  changing an unattended timeout restarts that timer immediately. Agent
  interaction renews unattended timers. Spawned agents still stop with their
  owning turn. Each field has an Apply control, and Reset to defaults restores
  the selected backend's defaults. A backend from before the background task
  limit keeps its other timeouts editable with that row disabled.
- **System prompt** – choose a backend to edit your general prompt, remote
  workspace guidance and the policies for all nine Puppy tool groups. In
  order, these are Engines, Session, Task, Spawned agent, Browser, Terminal,
  Remote screen, Preview and Shared file. Older backends show the policies
  they support. Each policy has a **Reset to default** button enabled only
  while the text differs from that backend's default. Leave a policy blank
  to omit its guidance without disabling the tools. **Save prompt** applies
  changes to new turns that receive the corresponding tools.
- **Agent notes** – one size in KB (1024 bytes) for the sessions of every
  backend: a session whose `AGENTS.md` or `CLAUDE.md` is larger shows its notes
  mark in red. **0, the default, turns it off**. Sessions on a backend from
  before this setting are not marked.
- **Backends** – add, edit, test, upgrade and auto-upgrade paired machines.
- **Security** – change your password.
- **Backup & restore** – export and import the full-instance archive.

Engine defaults are edited from the composer's dropdowns - one field at a time
by their stars, or all three in the Engine defaults dialog at their foot - or
the session menu.

Timeout persistence and manual preparation of existing installations are
documented in [Timeout settings](docs/timeouts.md); the Git repository check,
its timer and the same preparation step in [Git repositories](docs/session-git.md);
generated session titles and theirs in [Session titles](docs/session-titles.md).

Signed-in console startup uses one authenticated state request. Startup scripts,
styles, HTML and the initial state use gzip when supported. Compressed scripts
and styles are reused in server memory until their source changes. The browser
keeps scripts, styles and the spelling dictionary until their content changes, so
coming back downloads none of them again; the page itself and its state are asked
for, behind sign-in, on every visit. (Browsers keep nothing from an address with a
certificate warning.) A conversation shows its newest messages first and fills in
the ones above them.

A console left open while the computer or phone slept checks its connection when
it wakes and replaces a dead one within seconds. Conversations then continue from
what is on the page, and a terminal whose shell still runs reconnects by itself.

Long work never takes the threads the pages need: task copies, moves, backups,
workspace sync, Git checks and searches run in threads of their own. If
Puppy's event loop or the pages' threads stop answering for ten seconds, it
writes what every thread is doing to its log and shows a notice. See
[worker threads](docs/worker-pools.md).
Terminal scripts and styles load when the first terminal is shown; Markdown
parsing and sanitizing libraries load when a conversation opens. Concurrent panes
share the same downloads, and later panes reuse them. Browser and remote screen views use
built-in browser APIs and require no additional libraries.

## Data, privacy and security

- **Self-hosted, single-user.** Accounts are stored with PBKDF2; sign-in
  cookies last 30 days and are `__Host-` secured over HTTPS; failed sign-ins are
  rate limited. Puppy drives the installed CLIs and leaves authentication and
  provider requests to them. To match usage readings across backends, it reads
  local account metadata, including identity claims in Codex's stored ID token;
  it publishes a hashed account key, never raw credentials or account IDs.
- **Unbranded sign-in.** The sign-in and first-run setup page uses neutral
  wording and a lock icon. Its HTML, styles, scripts and favicon contain no
  product branding; console assets and the instance name require authentication.
  The page shares the console's form styling and remembers its theme within
  the current tab. This reduces casual identification; existing TLS certificate
  metadata and authenticated console branding are unchanged.
- **Loopback first.** A new install only listens on `127.0.0.1`. If an operator
  configures another address before the first account exists, setup requires a
  high-entropy bootstrap code printed to the startup output and the private
  `data/puppy.log`, or supplied through `PUPPY_SETUP_CODE` (16 to 128
  non-whitespace ASCII characters). A generated code rotates on every restart,
  and setup stops accepting either form once an administrator exists.
- **Lockout-safe listener changes.** A new bind address or port is saved only
  after the browser you are using proves it can reach the new endpoint, and the
  page carries your sign-in, tabs and drafts over to the new origin when Puppy
  restarts. Automatic activation is deployment-owned: set `PUPPY_RESTART_HOOK`
  to an absolute executable implementing two fixed commands, `hook probe PID`
  (exit zero only when it can restart that exact Puppy process) and
  `hook restart PID` (queue an idle-aware, graceful restart). Puppy invokes
  both without a shell; the hook must be a regular, executable, non-symlink
  file owned by root or the service user and not group- or world-writable.
  Without a hook the verified setting is saved and waits for a manual restart.
  An HTTPS reverse-proxy page cannot prove a plain-HTTP endpoint (browsers
  block it as mixed content), so it fails closed.
- **Puppy's server-side private state lives in `data/`** (gitignored): `config.json`,
  `puppy.db`, uploads, scratch and task workspaces, browser profiles, TLS
  identities, the search index and logs. `PUPPY_DATA` relocates it. Browser-local
  preferences and draft journals stay in your viewing browser; ordinary project
  files and the engines' own stores stay at their configured locations. Backup
  archives contain password hashes, API tokens and TLS material: treat them as
  credentials.
- **Backends never talk to each other** and never learn each other's tokens;
  the controller relays everything over channels it already authenticates.
  Managed browsers are reachable only through Puppy's private debugging pipe,
  never a DevTools port.
- **Remote screen passwords stay in memory.** A VNC or RDP connection's
  password lives only in the backend process that dialled the server, for as
  long as that connection exists; neither client persists it. A password you
  include in a chat prompt or tool call can still appear in the transcript and
  its backups, so use the connection dialog and share the connection ID with
  the agent. RFB's own challenge is legacy DES over at most eight characters
  and its screen traffic is unencrypted, so treat a VNC server the way VNC
  itself does: reach it over a trusted network or a tunnel, not the open
  internet. Remote Desktop traffic is TLS-encrypted, and with Network Level
  Authentication the password is sent only to a server that proves it holds
  both the password's key and the certificate's key; without it, the password
  rides TLS to a certificate nobody verified, so check the fingerprint the
  tab shows.
- **Previews are sandboxed and reached by a secret token.** A preview's page
  runs in a sandbox with an origin of its own (`Content-Security-Policy:
  sandbox` without `allow-same-origin`), so neither it nor anything it loads
  from the internet can read the console's cookies or storage, touch its page
  or call its API; only the console may frame it. Because such a page's own
  requests carry no cookie, its address carries a random 192-bit token instead
  - `/preview/<backend>/<token>/` - which only the signed-in console reads from
  the session's previews and the transcript never holds; anyone given that
  address could open the preview until it is stopped, so treat it like the
  session's own link. A wrong token is a plain 404 that names nothing, and the
  headless backend serves preview files only behind its API token, for the
  controller to relay.
- **Shared files are copies, served only as downloads.** A link an agent
  shares names an unguessable id, never a path, and resolves only inside its
  own session, behind the console's sign-in. The bytes are always sent as an
  attachment of type `application/octet-stream` with sniffing off and a
  sandboxing content policy, so a shared page or SVG can never run as part of
  the console; a controller relaying a backend's file imposes those headers
  itself, whatever the backend answers. The source file is opened without
  following a symbolic link anywhere along its path.
- **Clocks follow the server.** Times in the console use the Puppy process's
  locale hour cycle, not the browser's.

## Tests

The suites below use stubs, local files and loopback servers; they do not need
an external network, a real engine, a browser or subscription quota. Install
Node.js to run the JavaScript suites:

```sh
python3 tests/compression_test.py    # startup gzip, cache invalidation and static HTTP behavior
python3 tests/auth_surface_test.py   # public sign-in isolation and authenticated assets
node tests/auth_ui_test.js           # sign-in/setup, direct state startup, session windows and expired logins
node tests/lazy_assets_ui_test.js     # optional libraries, retries and closed-view guards
node tests/terminal_link_ui_test.js   # right-click on a web address in a terminal: which address, what is copied and said
node tests/opening_ui_test.js        # where a conversation's first drawing may be cut
node tests/wake_ui_test.js           # connections checked and replaced after sleep
node tests/sidebar_ui_test.js        # sidebar ordering, pins, reorders, filtering
python3 tests/session_directories_test.py # directory events, recovery and fallback on both runtimes
node tests/tab_drag_ui_test.js       # task discovery, saved visibility and tab dragging
node tests/popout_ui_test.js         # a session tab's own window and what it hands back
node tests/running_list_ui_test.js   # what a backend already runs: the New dialogs' lists and the chat head's chips
node tests/drag_scroll_ui_test.js    # the lists a reorder drag scrolls, and the drops past their ends
node tests/menu_dismiss_ui_test.js   # menu dismissal, toggles and open dropdowns
node tests/navigation_ui_test.js    # browser Back/Forward, dialogs and cancellation ownership
python3 tests/session_loop_test.py  # loop batches, queue controls, bounds and both runtimes
python3 tests/context_window_test.py # window probes, per-session choices and queued turns
node tests/composer_ui_test.js       # the shared prompt box, its "@" list and folder list
node tests/backend_settings_ui_test.js # backend forms, removal errors and retry
node tests/task_config_ui_test.js    # the New task dialog
python3 tests/task_agent_test.py     # apply when done, Git's merges into tasks, the task tools, both runtimes
node tests/task_auto_apply_ui_test.js # apply when done in the console and Settings' Task guidance
node tests/system_prompt_ui_test.js  # Settings' system prompt resets, offered only off the default
node tests/operation_ui_test.js      # the progress line and clock, cancellation, commit races and cleanup feedback
python3 tests/operations_test.py     # progress, cancellation/rollback on both runtimes
node tests/task_fold_ui_test.js      # task removal and the folded archive card
node tests/status_bar_ui_test.js     # the status bar: one session setting, followed by every task tab
node tests/tool_result_ui_test.js    # tool results folded into their call's card
node tests/compaction_card_ui_test.js # every compaction as one card, its rows folded in
python3 tests/tool_images_test.py    # tool pictures: the reader, each driver, storage, both runtimes
python3 tests/upload_originals_test.py # the picture under a marked copy: storage, sweeps, tasks, both runtimes
node tests/image_viewer_ui_test.js   # the image viewer, and the pictures on tool cards
python3 tests/shared_files_test.py   # files an agent shares: what may be shared, storage, routes, deleting, the relay, the tool
node tests/shared_files_ui_test.js   # shared-file links in answers and on the share tool's card, and Settings' list
python3 tests/previews_test.py       # previews: what may be shown, the record, serving, the relay, the bridge
node tests/previews_ui_test.js       # preview tabs, announcements, links, the pane and kept-alive frames
node tests/session_request_ui_test.js # the session request and workflow sheet
node tests/prompt_gutter_ui_test.js   # the prompt gutter: pins, numbers, plates, steps, the prompt list and its answer marks
python3 tests/prompt_index_test.py   # the prompt index: one line per prompt and its turn's end, paged, on both runtimes
node tests/toast_ui_test.js          # notice grammar, tones, lives, folded repeats, the dismiss strip and their reports
node tests/notices_ui_test.js        # the notification box: its slide, rows, live arrivals, its clear
python3 tests/engine_messages_test.py # native notices, safe fallbacks, both runtimes' session sockets
node tests/engine_messages_ui_test.js # readable notices, reset clocks, safe text and notification history
python3 tests/notices_test.py        # the notification history record, routes and stream topic
node tests/spellcheck_ui_test.js     # the bundled dictionary, its marks and autocorrect
python3 tests/spelling_test.py       # the added words: the record, the learning rule, routes and stream topic
python3 tests/quota_test.py          # weekly allowances: whose reading it is, freshness and the kept days
node tests/quota_ui_test.js          # the shared percentage and its last seven days
node tests/token_usage_ui_test.js    # the Token usage sheet: nodes asked, sums, columns, colours, readout
python3 tests/schedules_test.py      # scheduled prompts: timing, shapes, runs through the runner, both runtimes
node tests/schedules_ui_test.js      # the Schedules sheet, a schedule's history and the editor
python3 tests/token_usage_test.py    # the token ledger: counts, day records, the report and its route
node tests/host_panel_ui_test.js     # the host box: charts, disks, latency rows, process tree
python3 tests/host_metrics_test.py   # CPU history, disk space, the process tree and backend latency
python3 tests/backend_test.py        # headless package, auth, protocol, capabilities
python3 tests/snapshot_test.py       # backup export/import, rollback and working copies (what Git ignores, links, what is left out)
python3 tests/backup_schedule_test.py # daily backups, rotation, downloads, recovery and the archive limit
node tests/backup_schedule_ui_test.js # backup settings and the archive limit, status polling and edits
python3 tests/search_test.py         # the search index, query language, limits, lanes and cancellation
python3 tests/workers_test.py        # thread pools: who uses which, lanes, stuck pools, the watchdog
node tests/search_ui_test.js         # the Search tab's results, Show all pages, chosen sessions and cancellation
python3 tests/spawn_test.py          # spawned agents and their optional replies against a stub engine
python3 tests/session_titles_test.py # generated titles: the record, the job and both runtimes' routes
node tests/titles_ui_test.js         # the Session titles card and the dialogs' title choice
python3 tests/engines_agent_test.py  # live snapshots, weekly floors, turn ownership and controller relay
python3 tests/mcp_startup_test.py     # source/zipapp MCP startup with filtered environments
python3 tests/bridge_calls_test.py   # the bridges' stdio server: look-only calls side by side, actions in order
python3 tests/tool_loading_test.py   # which bridges' tools Claude Code loads up front, through real turns
python3 tests/workspace_sync_test.py # remote workspace sync and conflicts
python3 tests/browser_test.py        # managed browsers against a stub Chromium
python3 tests/vnc_test.py            # the VNC client and its agent tools against a stub RFB server
python3 tests/rdp_test.py            # the RDP client, its sign-in and agent tools against a stub RDP server
node tests/vnc_ui_test.js            # damage painting, button mapping, input coalescing, quiet reconnection
python3 tests/browser_cursor_test.py # bounded, private cursor reads and input latency
node tests/browser_cursor_ui_test.js # cursor refresh, stale replies and viewer lifecycle
node tests/browser_frames_ui_test.js # bounded image loading, stale frames and resource cleanup
node tests/browser_input_ui_test.js  # immediate gesture starts and bounded trailing input
python3 tests/cli_upgrade_test.py    # engine CLI updates against a stub updater
python3 tests/codex_turn_test.py     # Codex turn statuses and the start-up retry grace
python3 tests/session_links_test.py  # session references, a session's own history, requests, workflows
python3 tests/portability_test.py     # service homes, saved settings and relocatable launch
```

`python3 tests/console_browser_test.py` exercises the console with real host
Chromium. `python3 tests/browser_performance_test.py` measures the embedded
browser's decoded frame cadence and input response at desktop and phone sizes,
using real Chromium and local test pages; it writes results under `data/`.
Its optional `--external-url` scrolls a public page and requires network access.
`tests/browser_performance_compare_test.py` compares two console profiles
watching the same page; see the [measurement method and results](docs/browser-performance.md).
These suites do not invoke an engine or spend subscription quota.

`tests/integration_test.py` and `tests/side_question_test.py` drive real engines
and spend a little subscription quota; run them deliberately. The remaining
`tests/*_test.py` and `tests/*_test.js` files cover engine defaults, model
catalogs, agent notes, Git repository marks, timers, terminals, workspaces,
tasks and the live controls in the same no-quota style. The
[testing guide](docs/testing.md) describes what each suite covers.

## License

Puppy is released under the [MIT License](LICENSE). Vendored front-end
libraries in `puppy/static/vendor/` (xterm.js, marked, DOMPurify) keep their own
license notices. The bundled SCOWL dictionary retains its separate
[copyright and license notices](puppy/static/dict/COPYRIGHT).
