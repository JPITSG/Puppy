# The test suites

Use this guide to find the tests for a change. The [README](../README.md)
lists the main commands.

Suites use stubs, scratch repositories and loopback servers, and unless a
section says otherwise they invoke no engine, reach no network and spend no
quota. Run them from a checkout outside the system temporary folder: previews,
shared files and tasks treat that folder as one they may work in, so a checkout
inside it changes what they test.

Suites named `*_ui_test.js` run the real console code against the in-process DOM
of `tests/fake_dom.js`. `python3 tests/console_browser_test.py` runs the console
in real host Chromium: every lane has a `--<name>-only` flag (listed by
`--help`), `--screenshots` regenerates the anonymized pictures in `assets/`, and
`--serve` opens the demo console for review. Some lanes save what they see when
a `<NAME>_SHOT=<dir>` variable is set. Pass the server address as an argument
to live checks that need one.

## Browser history

`node tests/navigation_ui_test.js` exercises the real history controller with
asynchronous browser traversal: batching, Back/Forward, nested layer cleanup,
close-and-navigate races, cancellation ownership, scroll, bounded memory and
exact state validation. `python3 tests/console_browser_test.py
--navigation-only` exercises the console with real Chromium; the full suite
includes those checks and Back during operation cancellation. No engine or quota
is used.

## Opening and returning

`python3 tests/compression_test.py` and `python3 tests/auth_surface_test.py`
hold what a browser may keep: only an answer whose address names the digest of
the bytes it serves, and nothing before sign-in. `node tests/auth_ui_test.js`
covers the early state request and conversation socket, taken once or closed,
and `node tests/lazy_assets_ui_test.js` the addresses of later assets.
`node tests/opening_ui_test.js` checks where a conversation's first drawing may
be cut, and `node tests/wake_ui_test.js` the check of a page that slept, on an
invented clock and invented sockets: one question a wake, what answers kept,
what is dead replaced once, no retry loop.

In real Chromium, `python3 tests/console_browser_test.py --reentry-only` draws 60
invented conversations newest rows first, and again as one interrupted midway,
and compares both with a single drawing; then it returns to the console and
checks that no asset is downloaded again, on desktop and phone. `--wake-only`
opens a conversation and a terminal through a link that goes dead without
closing, silent or refusing, and checks that both come back with the rows, the
reader's place and the caret where they were. No engine, network or quota.

## The sidebar

`node tests/sidebar_ui_test.js` exercises the actual sidebar renderer against
the fake DOM: cross-backend activity, global pins, slot-preserving manual
reorders, filtering, offline rows, reloads, recency compare tokens and one
redraw for several arrivals.

For [agent notes](session-list.md#agent-notes),
`python3 tests/agent_notes_limit_test.py` checks the stored size limit,
settings routes and live updates. `node tests/agent_notes_ui_test.js` covers
the editor and size display. The console browser suite's `--agent-notes-only`
lane checks the sidebar mark, tooltip and editor on desktop and phone.

## The prompt box and the New task dialog

`node tests/composer_ui_test.js` and `node tests/task_config_ui_test.js` run the
shared prompt box and the New task dialog against a small in-process DOM
(`tests/fake_dom.js`): the key contract, the "@" list, pasted/dropped/attached
files becoming marker lines, marking during upload and AVIF conversion,
repeat edits, undo, upload failures, discard-on-cancel, and the dialog's choices,
catalog refresh and retry lifecycle. No browser, engine, network, or quota.

## Shared drafts and the console browser suite

`python3 tests/draft_presence_test.py` exercises anonymous typing leases and
revision-guarded draft collisions on both authenticated runtimes. The additive
`session-draft-presence` contract keeps presence socket-owned and transient, and
conflicts in the existing browser journal. `SharedDraft` handles negotiated
reconciliation; `Composer` owns input/IME activity and its inline
presence/review surface. Peer updates must never change a locally edited,
focused box or interrupt an upload.

No automatic merge or replay over a newer revision. `python3
tests/console_browser_test.py` exercises two real isolated browser profiles with
host Chromium through the existing pipe driver, without engines or external
services; `--screenshots` regenerates the nine anonymous assets (five console
captures and the four Timeouts panel previews) and `--serve` opens the isolated
demo fixture. It also reads the rendered pixels of every kind of rounded scroll
box (a textarea, a code block, the review diff with both bars, a choice menu, a
modal) and of a square pane: a thumb parked at either end of a vertical or
horizontal bar starts after the box's radius with the box's background in the
corner, and the square pane's thumb runs to the edge, in both themes at 1x/2x.

## The reader's place

`node tests/reading_place_ui_test.js` runs the real `SessionView` place and
landing methods and the real task workspace against the fake DOM with a modelled
transcript layout: the anchored place and exact tail, re-shows that move
nothing, running turns, newer messages, detached windows, rebuilt transcripts,
Main and task tabs, closed and vanished tasks, and the workspace rebuild
hand-over. `tests/console_browser_test.py` adds the real-browser half with real
layout and display:none: the place kept across tab switches, anchored through a
resize, independent for Main and a task, unmoved by closing another tab, the
tail for running turns and newer messages, and Back restoring it. No browser,
engine, network, or quota in the first.

## The image viewer and tool pictures

`node tests/image_viewer_ui_test.js` runs the image viewer against the fake DOM
and a hand-turned clock: its fit, range, clamp, zoom-about-a-point, cover-crop
and release-speed geometry, the thumbnail's button, the dialog it builds, keys,
wheel, mouse and touch gestures, the download link, the history reopen, a failed
load, a resize, the flights, a picture the page already holds setting out before
the page dims, the box each scale is drawn in and the teardown. `python3
tests/console_browser_test.py --image-viewer-only` drives real Chromium: real
clicks, wheel turns, drags, double clicks, keys, taps, pinches, swipes and pulls
on a desktop and a phone in both themes, every frame of a phone's opening (the
picture always there, only growing, its box no wider than the screen, the node
not asked again), a real download saved by name, Escape,
Back and Forward with focus returning to the thumbnail, a real press on Copy
read back from the clipboard as the picture's own PNG, and reduced motion; its
tool lane stores a real picture for the demo session and clicks the folded
card's head thumbnail and the unfolded result's chip, checking the head's height
and the card's fold.

`python3 tests/tool_images_test.py` covers the node half: the reader on every
engine's shape and its bounds, each driver, the store (types read from the
bytes, private files, a failed write left out, never swept, gone with the
session) and a fixture engine speaking claude's stream-json through the real
runner on both runtimes, the route serving the bytes back and the discard route
refusing them. No engine, network or quota.

## The picture under a marked copy

`python3 tests/upload_originals_test.py` covers the picture under a marked copy:
the note's exact form and every refusal, copies of copies, the sweep (sent,
drafted, queued and held prompts, a spoiled note keeping everything, one read of
the prompts), discards, a task's adoption with its failures, both runtimes'
routes, and a controller relaying to a backend. `python3
tests/console_browser_test.py --image-original-only` (also part of
`--image-viewer-only`) holds the first upload response until the viewer is
open or until it closes with marks. It checks the stored original, flips,
reverts, reloads and opens from the transcript in real Chromium on a desktop
and phones in both themes, reading the screen's own pixels
(`ORIGINAL_SHOT=<dir>` saves what each looks like). No engine, network or quota.

## The prompt gutter

`node tests/prompt_gutter_ui_test.js` runs the prompt gutter against the fake
DOM with a modelled layout: the line a prompt is listed by; the index from the
node's compact rows a page at a time, then only after its last prompt, whole
again when it stops adding up, an older node's event pages and no read from a
node with neither; numbers from the session's first prompt with steers as beads,
pins beside their bubbles, the list button under the top plate, the room taken
only from a narrow column, no gutter when too narrow, filtered or empty, the
thread from plate to plate, pins tucked under a plate or the button, the lit
prompt, the plates' reach into history not on the page and their greying, a
landing under the button with one flash at a time, live prompts and the
teardown; then the list over six hundred prompts - a shared float drawing only
the rows in view, the prompt being read lit and centred, a steer on a rail from
its own prompt and from no row a filter put above it, its own scroll, the filter
by text or number, the keys and the pointer, picks, a new index under it and
every way it closes; then each prompt's answer - its mark for every way a turn
ends, none for a steer, a spinner while the newest turn works, the mark and
Shift+Enter landing the answer (a spinner the newest message), the newest turn's
row read again when a turn ends or a new prompt closes it, under an open list at
once and under a closed one when it opens.

`python3 tests/prompt_index_test.py` covers the node half: the excerpt rule,
every prompt of a 2400-prompt session read in pages from SQLite's JSON functions
and from the Python fallback alike (a payload that is not JSON, a text that is
not a string), each turn's answer and outcome (answered, steered, compacted
after, failed at its result or by an engine exit, stopped, retried, a background
wait stopped, steers across a page boundary, still running, closed by a later
prompt) from SQL and from Python alike, every range of a session from either end
against the whole index, and the route on both runtimes - auth,
refusals, pages after a cursor, the total, bounded lines, session isolation and
a response a line per prompt.

`python3 tests/console_browser_test.py --prompt-gutter-only` measures it in real
layout with a 33-prompt session whose first prompts are not loaded: pins level
with their prompts and on the plates' line, every number inside its capsule with
its time under it, steers as violet beads with no time, the thread ending under
both plates, the list button on the thread under the top plate, the column
aligned with the composer, both themes, real plate clicks stepping every prompt
into unloaded history and back, a narrow pane's room, a phone and a filtered
transcript; then a 400-prompt session read from the node's compact index: the
list opened by a real click beside the gutter drawing only a window of rows with
the prompt being read lit, its three-digit numbers in capsules of one width and
its first lines in one column, a real wheel to the first prompt, typed filters,
Escape, and Enter and a real click landing prompts the page did not hold under
the list button, in both themes; the marks beside the numbers in the tone
colours (a failed and a stopped turn among them, a steer with none and its bead
and rail under the capsules), one pair 4px apart and centred, the number and the
mark each lit alone under a real hover with the list's `(hover:hover)` rules
laid over the page (headless Chromium reports none), Shift+Enter and a real
click on a cross landing a final answer and a failed turn's result, and a real
click on a working turn's spinner taking a detached window back to the
transcript's foot. No engine, network or quota.

## The session request sheet

`node tests/session_request_ui_test.js` runs the session request sheet against
the fake DOM: nothing before the read, the facts and their tones, the deadline
only while the request can run, the targets' list with names, states, answers
and errors, a workflow's step lists, a failed read kept with its reason, Stop
behind its confirm and only while work is left, a name closing the sheet and
opening its session, and the read asked of the console that tracks the request.

`python3 tests/console_browser_test.py --session-request-only` measures it in
real layout on a desktop and a phone in both themes: the facts' column, no
overflow, a long name cut short with its state at the row's end, the button row,
and a real click on a name. No engine, network or quota.

## Removing a task

`node tests/task_fold_ui_test.js` runs the task Remove confirm and the folded
archive card against the same fake DOM: the fold default and its choices, the
route chosen per node capability, and the lazily built card. No browser, engine,
network, or quota.

## What a backend already runs

`node tests/running_list_ui_test.js` runs what a backend already runs against
the fake DOM: each kind's rows and words, hidden items first and newest first,
the list in the three New dialogs (out of sight when empty, the backend picker,
the fresh read over a stale catalog and the live stream's over both, a late
answer dropped, a failure keeping what was shown, unchanged rows kept, a press
closing the dialog and opening that instance by ID), New browser's at-once path,
the coalesced catalog read and the chat head's chips.

`python3 tests/console_browser_test.py --running-only` has the node start an
agent browser and terminal for a session, reloads the console as another machine
would open it, finds both chips, opens the browser live beside its chat by a
real click, and lists and opens what the New dialogs show on a desktop and a
phone in both themes. No engine, network or quota.

## A session's own window

`node tests/popout_ui_test.js` runs a session tab's own window against the fake
DOM: which page is one, the tab's Move to new window row (first on a tab's menu,
never on a sidebar row or in a session's window), the window it opens over the
pane under a mount and on a small screen, a blocked or refused pop-up keeping
the tab, the window saving no layout, closing with its tab, its bar without
burger or + and its tab undragged and offering no terminal, other sessions
refused, and its own model's screens and other sessions' links going to the
console it came from - never a closed one, another mount or origin, another
session's window or the sign-in page - else a new console tab.

`tests/auth_ui_test.js` boots a session's window: its one tab, its own history
and a task's number re-opening its Main. `python3 tests/console_browser_test.py
--popout-only` drives it in real Chromium: a real right-click and press open a
real popup (no toolbar, by the browser's own account; the managed browser
follows it like any popup) holding the session alone on a desktop and a phone in
both themes, the main window dropping the tab and saving its layout without it,
the window following the main window's theme, keeping its own history, leaving
the saved layout alone, and closing with its tab; then the same page opened as a
plain tab knowing it is one. The fake-DOM suite and `tests/auth_ui_test.js`
cover the tab's start-up notice. No engine, network or quota.

## Lists that scroll under a drag

`node tests/drag_scroll_ui_test.js` runs the lists a reorder drag scrolls
against the fake DOM with a modelled layout: the speed curve toward either edge
and past it, the session list moving on frames with the slot following the rows
under a still pointer and clamped to the box, the pointer off the sidebar
parking it, a frame the browser's own belt moved adding nothing, the drop past
the list's end landing, the drag's end releasing the box, the footer's backend
box and the queue box wired once across repaints.

`tests/tab_drag_ui_test.js` adds the strips: a tab held past either end
scrolling its strip with the slot at the last tab shown, and a tab from another
pane moving its marker the same way. `tests/console_browser_test.py` adds the
real-browser lane through the drag Chromium itself starts: a row held over the
footer scrolling the list to its end and landing last, held over New session
scrolling back and landing first, held inside the bottom band moving with the
slot following under a still pointer and a cancel putting the rows back, and a
tab held over + scrolling its strip and landing last. No browser, engine,
network or quota in the first two.

## The queue strip

`node tests/queue_strip_ui_test.js` runs the queue strip's pending changes
against the fake DOM: every field of a queued model, effort, permission or Fast
change naming both sides ("Effort Max → Medium") against what is in force where
the row stands - the session's settings, the change ahead of it, a switch's
target, the whole queue for a held row - an engine switch naming both engines
with each side read by its own catalog, defaults called that, a tool row keeping
its name (a compaction's with its card's glyph ahead of it), the session's
settings landing without a queue broadcast repainting a
held row's from side, every waiting row offered the drag, and a row read from
where it was moved to, one away from its engine saying it will be skipped.

No browser, engine, network or quota. `python3 tests/console_browser_test.py
--queue-drag-only` drags through the browser's own drag and the node's own
queue: a change behind a switch and back, the switch to the top, a Compact ahead
of it and a prompt among them, with the pause kept, a second console following
and the note measured on a desktop and a phone in both themes; a cancelled drag
and a press on a change's cross move nothing.

`tests/backend_test.py` runs the moved rows through the real queue: the order
durable and valid, the switch applied ahead of its new prompt, the stranded
change skipped by name.

## The task strip

`node tests/task_strip_ui_test.js` runs the real task workspace against the fake
DOM for the strip's Review and bin: their place between Tasks and +, when they
show (a selected task; never Main or a selection the node's list has not named),
Review greyed exactly as the menu's row and the bin greyed for a running,
approval-waiting or queued task, the names they carry, one press one sheet or
one request, the focus they hand to the selected tab when a verb greys or goes,
and the Tasks sheet's Remove on the bin's rule.

`tests/console_browser_test.py` adds the real-browser lane: both absent for
Main, both greyed for a running task, both live on the strip's 26px box with
centred glyphs once the node reports the task stopped, the bin red and Review
plain under a real hover, real clicks opening the review sheet for that task and
the named Remove task confirm with Cancel focused, Cancel keeping everything
with the focus back on the button, and both greying as the task works again with
the bin keeping its place and taking no tone under the pointer. No browser,
engine, network or quota in the first.

## Task tab spacing

`python3 tests/console_browser_test.py --task-tab-spacing-only` measures
the gaps between the dot, name, apply mark, state and close button in a
2× screenshot. It uses the pixels that differ from the tab background to
find the visible edges of each item.

The test covers desktop and phone layouts in both themes, short and truncated
names, tabs with and without the apply mark, and finished tasks. Each gap must
be 6.5 to 10 pixels wide and within 2.5 pixels of the others. The test checks
equal outer margins, the space reclaimed after truncation, constant tab width
as the animated dots change, and the fit of a strip first drawn while hidden.

## Addresses in a terminal

`node tests/terminal_link_ui_test.js` holds what a right-click copies: which
address the characters under the pointer spell (punctuation, brackets, quotes,
one inside another, lists), rows the terminal wrapped or a program cut, wide
characters, a link whose text is not its address, the notice's words, and the
presses that still paste or open the browser's menu.
`python3 tests/console_browser_test.py --terminal-links-only` does it in real
Chromium with real mouse presses on a real terminal, as a secure page and as
plain HTTP, with the page's clipboard replaced so the machine's is left alone.

## Engine names that open the engine's CLI

`node tests/engine_terminal_ui_test.js` runs the footer's engine names as links
to the engine's CLI against the fake DOM: which names become buttons (an
installed CLI on a reachable backend whose node offers terminals and the route)
and which stay plain text, the plain face and the labels they carry, one press
opening one terminal tab that asks the node for the engine and the next press
going to it, the tab's title and its ended pane's words, and what a restored tab
keeps.

`python3 tests/terminal_test.py` covers the node half with a stand-in CLI: the
scratch home (made mode 0700, kept with its contents, a drifted mode tightened,
a symlink, a file, an unknown key or another account's directory refused), the
driver lookup's refusals, the terminal running the CLI in that home, counted as
the engine's process for the updater and ended under the engine's name by the
CLI's own exit, and the route on both runtimes with its refusals.

`tests/console_browser_test.py` adds the real-browser lane: the name's face
measured against the plain rendering with only the cursor different, a real
click opening the CLI in its home, the ended pane's words after the CLI's quit,
a restart in the same home, the name pressed again going to the live tab, and
Close terminal closing it on the node. No engine, network or quota.

## The status bar setting

`node tests/status_bar_ui_test.js` runs the status bar setting against the same
fake DOM on a local and a remote backend: what a view's strip follows (Main's
own payload, its list row before that, Main's row for a task, the default for an
unknown session), the row in a task head's menu and in the sidebar's menu
reading Main's setting and setting Main's - never the task's - with the answer
on the list row, Main's view and every task view before the stream, the list
landing on the task views when another console made the change, and a refusal
changing nothing. No browser, engine, network, or quota.

## Spell checking

`node tests/spellcheck_ui_test.js` checks the bundled dictionary asset (its
exact header, declared count, sorted order and the gzip sibling matching it byte
for byte), the checker itself (what it knows, the code/paths/mentions it refuses
to look at, its suggestions and its deliberately timid autocorrect), and the
shared prompt box against the fake DOM: the browser's checker off, the two
switches in its tools menu, the marks, the corrections it makes and every case
where it must keep its hands off, and the controller's added words against a
fake controller behind `api`: nothing marked until the list is known (the
stream's frame, or one read with its retry), Add and Remove from dictionary over
their routes with their refusals said, every send reporting its marked words
once and nothing when nothing is marked, the learned word known at once with its
notice, and a lost report silent (the task dialog suite checks a created task's
prompt reaches the report).

`python3 tests/spelling_test.py` boots both runtimes for the record itself: the
word form, add/remove, the count once per report, the window, the threshold, the
bounds, the exact persisted shape refused rather than repaired, the routes, the
stream topic, the backup guards and the headless 404; the snapshot suite carries
the record through a backup. `tests/console_browser_test.py` adds the
real-browser half: the gzip asset over the wire, the marks aligned with the text
to the pixel, a ctrl+j that carries them to the line their words moved to with
the scan taken away, autocorrect typed on a real keyboard and taken back with
ctrl+z and with the backspace that follows a correction, and the suggestion and
tools menus. No engine, network or quota.

## Notices and their history

`node tests/toast_ui_test.js` runs the console's one notice surface against the
same fake DOM and a hand-turned clock: the shared grammar `toastText()`
enforces, the tone vocabulary and its `error` alias, the two lives, and the
folding of an identical notice into a counted row whose deadline a repeat
extends, a held finger pauses and nothing shortens - plus the swipe that
releases its slot, the dismiss strip (its button, the slide-out and the fresh
row for a notice arriving during it, reduced motion, a touch on the strip never
starting a swipe, and the stylesheet's mouse-only gate), and the report every
shown notice sends to the history: in order, one at a time, kept through an
outage and a reconnect, dropped only on a refusal, bounded.

`node tests/notices_ui_test.js` runs the box behind the footer's tray: its
slide, the one read it makes when the stream cannot bring the list, rows in the
dot column with counts and stamps, live arrivals and repeats keeping existing
rows, and the revision guard. `python3 tests/notices_test.py` boots both
runtimes for the record itself: cleaning, folding, pruning, the exact persisted
shape refused rather than repaired, the routes, the stream topic, the backup
guards and the headless 404.

`tests/console_browser_test.py` adds the real-browser half: a click on the tray,
a toast raised in the page reaching the controller and the top of the open box,
the counted repeat, the dot column and a scrolling hundred; the `--notices-only`
lane also measures the dismiss strip in real layout - hidden while the browser
has no mouse (this headless Chromium reports `pointer:none` and CDP cannot
emulate one), then with the stylesheet's own mouse rules laid over it a 34px cap
filling the toast's end inside its border on one line and on many, the cross
centred, the hairline and the 12px gap, a one-line toast no taller than before,
a real hover wash and press dismissing only its own toast, and none on a touch
screen. No browser, engine, network, or quota in the first three.

## System prompt settings

`node tests/system_prompt_ui_test.js` runs Settings → System prompt against the
fake DOM: each Reset to default is offered only while its field's text differs
from Puppy's default for it (stored from an older default, typed, saved or not,
down to one space), greys again once the text is the default, puts the caret in
its field, and stays grey while a backend cannot be edited or a save is on its
way. It checks the order of all nine policies, separate drafts across
backends, blank values, keyboard saving and older nodes. The console
suite's `--task-tools-only` lane checks the order, shipped text and layout
on desktop and phone in both themes.

The Session titles card's prompt reset follows the same rule on the trimmed
prompt (`tests/titles_ui_test.js`). No browser, engine, network or quota.

## Timeouts

`python3 tests/timeouts_test.py` covers timeout validation, persistence
rollback, both authenticated runtimes, and finite/unlimited browser and terminal
idle timers. `node tests/timeouts_ui_test.js` covers the Settings forms, zero
values, inline failures, backend changes, draft preservation, and reset
defaults.

## Questions an engine asks

`python3 tests/questions_test.py` covers the questions an engine asks: the
reader on the CLI's exact shape, renamed keys, string options, a single
question, unknown kinds, refusals and bounds; the answer map keyed by the
question's own text with the CLI's multi-select join; the claude driver marking
the request and carrying the answers (the other drivers ignoring them); and a
fixture engine speaking claude's stream-json through the real runner on both
runtimes - the question reaching the session socket and a late attach's
snapshot, then the answers, a skip and an unreadable reply each landing in the
engine's own control_response.

`node tests/question_ui_test.js` runs the card against the fake DOM: the reader
on the node's rows and the engine's raw input, the form's radios, checkboxes,
Other box, text and number fields, Answer waiting for an answer, the reply by
row index, Skip, the socket guards, the fallback to the plain permission card,
and the tool card marking what was chosen. No engine, network or quota. The
console browser suite's `--question-scroll-only` lane checks real wheel chaining
at both edges with a still pointer, nested code previews, keyboard reachability
and short questions on desktop, phone and short windows in both themes.

## Background agents

`python3 tests/background_agents_test.py` covers what each background agent runs
on: the claude driver's rows (named and unnamed calls, forks, commands,
stand-ins, bounded memory), the transcript reader against scratch files (newest
effort, a partial line, a long transcript, nested folders, a long or resolved
project path, refused ids) and a fixture engine through the real runner on both
runtimes, the agents' engine, model and effort reaching the session socket while
the turn waits. No engine, network or quota.

## Background task endings

The foreground command tests in `tests/backend_test.py` exercise native
call identity, promotion to background work, two identical commands, an
empty acknowledgement, concurrent stop requests, continuation of the turn
and the authenticated backend route. `node tests/background_task_ui_test.js`
checks capability gating, refusal and completion during confirmation.
`python3 tests/console_browser_test.py --tool-clock-only` covers the card,
Cancel and Back, reconnect and the confirmed request through the console
route with a stand-in engine on desktop and phone in both themes.

`node tests/background_task_ui_test.js` exercises labeled, left-aligned engine
task endings and their native-ID association with tool cards, and the list the
header's count opens: kinds, names, ids, clocks, a way only to a named call,
live redraws and their end, keys, toggling and ownership. The console browser
suite's `--background-tasks-only` lane opens it by real clicks on a desktop and
a phone in both themes and lands a call that was off the page.

Updates stay visible outside the collapsed body, retain their search sequence,
and stand alone without provenance or a loaded tool; loading the earlier card
moves the same update into it. Never guess a match from command text. A long
ending (`taskUpdateFoldSize`: more than `TASK_UPDATE_FOLD_LINES` lines or
`TASK_UPDATE_FOLD_CHARS` characters; only `backgroundTaskUpdateNode` asks for
it, because for a command with no description the CLI's summary is the whole
command) is one `.task-update-fold` line in the tool head's shape: a
`button.task-update-head` with the caret, label, first line and size, opening
the text under it.

`jumpToSeq` opens it through `_openFold`, so a search lands on the words.
`tests/console_browser_test.py` checks the one line against the tool head, a
real press, nothing moving as it opens, a pane too narrow for the first line,
long-path wrapping, all three outcomes, and collapsed-card visibility on desktop
and phones in both themes.

## Steering

`python3 tests/steering_test.py` checks attachment steering on all three drivers
through authenticated HTTP and WebSocket routes on both runtimes, including
file-only/image-only messages, native acknowledgement fixtures, stale turns,
idempotency, transcript ownership and upload retention. No engine or quota.
`python3 tests/steering_live_test.py --engine claude|codex|opencode [--model ID]
[--scenario text|file|file-image]` is the opt-in real-model check: new text, a
file with a random code, or a file and image (the default) are steered after a
tool starts; the model must follow the text/read/view the attachments and
acknowledge in the same native turn/process, without any intermediate false
rejection event.

It spends a short turn, copies sign-in files into private test storage and
cleans up by default. Choose an image-capable model from the engine catalog.
Verified on claude 2.1.270, codex 0.154.0 and opencode 1.18.30.

## Side questions

`python3 tests/side_question_test.py` boots a real server and exercises the
ask-beside-the-turn surface end to end: capability advertisement, refusal while
idle, readiness during a live turn, an answer that lands while the turn is still
working, a threaded follow-up, the turn's own work finishing unaffected, proof
that the engine's conversation never saw the exchange, and persistence of both
rows. It spends a little real subscription quota - run deliberately, like the
integration test.

## Which notes an engine reads

`python3 tests/workspace_notes_test.py` holds the notes boundary: folders inside
and outside the data folder, a linked data folder, clones, gitfiles, no touch of
a project folder, and each driver's flags (escaped excludes, the home folder's
memory kept, markers only without a clone, OpenCode's notes order). `python3
tests/workspace_notes_live_test.py [--engine X]` is the opt-in probe of the
installed CLIs against a loopback stand-in model (dummy keys, isolated homes, no
quota): the project's notes must arrive without Puppy's flags and never with
them.

Run it after an engine update. Run suites from a tree outside the system temp
folder: previews, shared files and tasks treat `/tmp` as the temporary folder
they allow.

## Moving a project

`python3 tests/project_move_test.py` moves real scratch repositories: the rename
keeping inodes, the copy (forced, and across filesystems through `/dev/shm` when
it is one) keeping owners, modes, times, xattrs, links, FIFOs and sockets, the
sessions that follow (subfolders, archived rows, links in and out of the folder,
never a prefix-sharing sibling), every refusal changing nothing, rollback of a
refused rename, a database failure or a failed copy, a retained original, a long
copy holding turns, backups, upgrades and overlapping operations, Git worktrees
inside, outside and moved on their own, and both runtimes with the compare field
and Cancel.

`node tests/workspace_move_ui_test.js` runs both dialogs against the fake DOM;
the console browser suite measures them on desktop and phones in both themes. No
engine, network or quota.

## Apply when done and the task tools

`python3 tests/session_tasks_test.py` exercises creation, refresh, review and
apply on both runtimes with paused prompts around a queued model change in
Main. The queue stays intact, an idle copy includes local edits and a later
unpaused prompt or tool still blocks apply.

`python3 tests/task_agent_test.py` drives Apply to Main when done and the task
tools on real scratch repositories: a clean apply folded and closed with Main's
index untouched, Main's newer changes merged by Git beside the task's, a real
conflict merged into the copy with markers and unmerged stages and its rounds
(unresolved, still marked, resolved), the round bound and a switch turned off, a
failed turn waiting for a successful one, an empty task folded, an apply
proceeding once Main's last waiting prompt is paused, a busy Main
holding the apply back and a parked wait letting it through while its return is
held, three tasks contending in completion order, a task's own `sync_main` (from
Main's last commit while Main works, refused while conflicts remain), `read`
naming one task (its turns view, its newest turn, a range, a folded task named as
such), `changes` for one file as its own part of the whole diff (edited, renamed,
deleted, binary, a file become a link, a name outside ASCII, text that looks like
a diff), `wait` ending at once on a steer and within the engine's limit, the record's exact shape, both
bridge roles through `_dispatch`, all three drivers' descriptors, the routes and
the editable policy on both runtimes, and the stdio server per role.

`node tests/task_auto_apply_ui_test.js` runs the console's side against the fake
DOM: state words and the sheet's line, the switch's request, the transcript rows
and Settings' Task guidance with and without the backend field; the composer,
task menu, task strip and New task dialog suites carry their own pieces. No
engine, network or quota.

## Git repositories

`python3 tests/session_git_test.py` checks Git discovery against a real scratch
tree (git dirs, gitfiles, parents, links, a faked mount boundary, ceilings and
non-directories), the work state against real scratch repositories with `git`
itself (untracked, staged and modified paths and the kinds they sort into, a
subdirectory, a bare remote pushed and not, a branch without an upstream and its
name, a merge stopped on a conflict, a second remote, a detached head, a clone,
and git declining: a rejected git dir, no git on PATH, a git that never
answers), then boots both authenticated runtimes with the module's own worker:
the first pass answering every session with its counts and rundown, the focus
refresh and its coalescing, a new session answered without waiting for the next
pass, the request path and `turn_finished` - served for an ordinary session,
declined for a task - a real turn through the runner with a fixture engine for
each of the two, forgotten directories, the timer in `/api/timers`, and the
mutation-count exemption; the History paged from a real repository of 250
commits (in order, bounded, from a subdirectory, an unborn branch, refused
outside one) and its route on both runtimes (pages of two, the bounds, the
refusals, never a mutation); the listing behind the counts against real
repositories (paths by kind with git's codes and a rename's old name, a space
carried exactly, commits with hash/subject/author/time, the upstream and its
ahead/behind, the bounds, a conflict, a detached HEAD, git's refusal) and the
sheet's `GET` route on both runtimes with its coalescing against the refresh;
and the sheet's actions on both runtimes against a real bare remote from a
session in a subdirectory: the push target in the listing (the one remote, an
upstream, `remote.pushDefault`, none with two remotes or a detached HEAD), Push
setting the upstream and the remote holding HEAD, Revert taking staged,
modified, untracked and conflicted paths back while ignored files and a nested
repository stay and the session's own untracked directory is put back, the merge
abandoned, `Nothing to push`/`revert`, a rejected push's reason, the detached
refusal, running, queued and paused work in a peer session in the same tree,
a clean push during a turn, the check under lock catching an untracked
file created after the first read, staged and unstaged edits blocking a busy
push, stale branch, destination and tip checks, a commit made just before
Git runs staying local while the reviewed tip reaches the bare remote,
a task's copy, the route's guards, a push cancelled through its operation with
the project released, and on the full runtime the mutation count and the
snapshot refusal.

`node tests/sidebar_ui_test.js` adds the mark itself, its warn state and labels,
the button a repository's mark becomes (and does not on a node without the
read), the orange mark's tooltip wording, the focus re-check and the sheet - its
facts, captions, grouped paths, commits, empty lines, refusal, failed reads,
Refresh and reopen, the History (no section without the route, no page before
the read, the first hundred rows - the unpushed list's own cells: hash, subject,
author · stamp - and the caption's total, the next page by a scroll to the foot
or a press on Load more and never twice while one is on its way, the last page's
foot, a page dropped after a fresh read, a failed page kept with Try again, an
empty log), then the buttons in the row exactly while they apply, Push's
checks and the empty request to older nodes, Revert's confirm wording and
its request, refusals inline, a cancelled push followed by a read and
a node without the actions - against the
fake DOM. `python3 tests/console_browser_test.py --git-only` checks the orange
row, its tooltip raised by a real hover on three lines under the mark, a
re-check on focus reaching a second console, a changed count reaching both, the
mark's vertical centring, and the sheet opened by a real click: its type against
the console's tokens, the read over the node's route, Refresh, Back and Forward,
the four-button row on the desktop and on a phone, the History's first hundred
commits on the unpushed list's own grid - the same cells in the same columns,
the hash in the Upstream fact's rendered colour, the subject at full strength
and wrapping when long, the author and the console's one stamp in the help
colour - with the next hundred read by a real scroll to its foot, and Push and
Revert by real clicks over the node's routes against stubbed git. It also
checks that a stale click shows the refresh message and the next push
after Refresh succeeds while a turn is still running. These tests use no
engine, external network or quota. Git runs only on scratch repositories.

## Scheduled prompts

`python3 tests/schedules_test.py` covers scheduled prompts: the timing (once,
intervals across the change back to winter time, days of the week and the month
with the last day, cron with names, steps, shortcuts and Vixie's day rule, a
skipped summer-time hour), the settings' and records' exact shapes refused
rather than repaired (startup and the snapshot validator), the run mark on both
runtimes, completion alerts staying quiet for runs, and runs through the real
runner with a fixture engine speaking claude's stream-json - finished, flagged
with the alert command, failed, stopped at the time limit and by hand, kept and
let go, skipped and late beside a working run, missed while Puppy was down, an
offline backend, a run limit, a backup in progress - on this instance and on a
backend reached through the node requests (`FakeNode`), and the controller's
routes.

`node tests/schedules_ui_test.js` runs the sheet, the history and the editor
against the fake DOM; `python3 tests/console_browser_test.py --schedules-only`
measures them in real layout on a desktop and a phone in both themes and makes a
schedule with real typing (`--serve --schedules-only` seeds the demo with two
schedules). No engine, network or quota.

## Session titles

`python3 tests/session_titles_test.py` covers generated titles: the exact
`titles` config section (refusals, the write failure, the previous shape
refused), the text helpers (`build_prompt`, `clean_title`, `title_text`), the
per-session record's lifecycle and its persisted-shape refusals, the controller
naming its own sessions through a fixture engine speaking claude's stream-json
(the title landing, a typed name kept, failures kept as the placeholder with one
toast, a long answer cut, the switch off settling silently, an armed session
untouched, a hanging model cancelled), the whole path through the real runner,
remote sessions and a remote title backend through the controller's node
requests against a fake node (the request read, the job, the settle; a replayed
payload asking nothing; an unreachable node deferred and retried; a refusal
settled once without a second run; a request the node forgot; the title backend
offline or incapable), a task created with and without the choice, and both
runtimes' routes (the record, the job, the spawn poll; the settings, switch and
Try it on the controller alone).

`node tests/titles_ui_test.js` runs the Settings card and the dialogs' choice
against the fake DOM. No engine, network or quota.

## Host activity

`python3 tests/host_metrics_test.py` covers the CPU history and its window, disk
space (projects counted per mount with its filesystem, a missing project left
out, a mount that hangs named within the deadline and at once when that is
known, a link's own mount never blamed for where it leads, one reading shared),
the /proc parsing (a command containing `") "`, a recycled pid, a process that
ends), the trimmed tree against a fabricated /proc, a managed browser's and
terminals' own processes named as tools and never folded (the registries read,
never created), the route on both authenticated runtimes with its window clamp
and a real terminal's child named in it, and the controller's latency
measurement against a stub backend on loopback - including background sampling,
bounded retention, cached reads, coalescing, recovery, late results and its
refusal to probe a node the health worker has marked offline.

`node tests/host_panel_ui_test.js` runs the box against the fake DOM: what
opening and closing it polls, which sections each opening opens, the drawn chart
and the gaps it breaks on, the live sample that repaints one chart, the latency
rows, and the process tree with its folded and trimmed rows; a tool's rows
opening it (the own row a keyboard stop with Enter and Space, a helper row a
press only, anything not a known tool nothing) and the focus kept through a
redraw. `tests/console_browser_test.py` adds the real-browser half: a real
click on the reading, the node answering over its own route, the chart drawn
where the data says, the indented tree, the box scrolling instead of the
session list, and a real browser and terminal on the node - no row with the
text caret, their rows with the pointer, a real press or Enter bringing each
one's tab forward, and on a phone the drawer put away. No engine, network or
quota.

## Token usage

`python3 tests/token_usage_test.py` covers the token ledger: the usage
vocabulary made disjoint, rows split by model, day records counted once per ref,
the exact persisted shape refused rather than repaired, the report (buckets,
offsets, totals, turns apart from runs, sessions, jobs), the route and
capability on both runtimes, and fixture turns through the real runner. `node
tests/token_usage_ui_test.js` runs the sheet against the fake DOM: the nodes
asked and the ones named, sums, columns, colours kept per series, the keyboard
readout, the table view, sessions, remembered choices and a newer read winning.

`tests/console_browser_test.py` adds the real-browser lane: the button among its
neighbours, the node's own report shown, the stacked geometry and each engine's
hue in both themes, hover and key readouts, a pointer run across every column by
model on a desktop and a phone that moves neither the plot nor any series in the
readout, the phone layout, Back/Forward and a session opened from its row. No
engine, network or quota.

## The headless backend

`python3 tests/backend_test.py` builds the zipapp and exercises token auth,
protocol negotiation, capability storage, and the no-GUI headless surface; it
does not invoke an engine or spend subscription quota.

## Backups

`python3 tests/snapshot_test.py` exercises full state round-trip, browser
download/upload routes, rollback, scratch and upload restoration, and hostile
archive rejection without invoking an engine or spending subscription quota.

## Context windows

`python3 tests/context_window_test.py` checks both CLI protocols with
executable fixtures, both runtimes' authenticated routes, model changes
during a check, queue order and actual launch arguments through a stub
turn. It covers when a launch may use an earlier proof: reuse, renewal beside
the turn, expiry, a failed renewal, and changed settings, executable or
status. It includes ignored flags, changed response shapes, lost support,
configured defaults and missing or mismatched default readings.
`tests/snapshot_test.py` covers the optional record and rejects malformed
or orphaned values. `node tests/live_controls_ui_test.js` covers older
nodes, cache scope and out-of-order replies. `node tests/composer_ui_test.js`
checks that only the fresh answer for the open menu reaches its actions.
`node tests/queue_strip_ui_test.js` covers a window change moved away from
its model.

`python3 tests/console_browser_test.py --context-window-only` opens the
wrench and dialog on desktop and phone in both themes. It holds the check
open to measure the menu and row positions before and after the reply,
check the disabled label and keep a press on another tool through a refresh.
It clicks the desktop arrow and list items, simulates a native selection
on phones, and checks
that Cancel discards the choice on both. It checks the default size on
the wrench and picker, the usable count or compaction threshold only
when the default is selected, bounds, saving and resetting, Back and
Forward, and the menu after support disappears. The CLI replies are stubbed.

## Engine updates

`python3 tests/cli_upgrade_test.py` uses a stub updater binary to exercise the
engine version refresh route, the driver-owned argv validation, the idle gate,
and the success/no-op/failure/timeout paths of an upgrade. It never installs
anything, invokes a real engine, reaches the network, or spends quota.

## Codex turns

`python3 tests/codex_turn_test.py` replays the notifications codex-cli 0.154.0
really sends while its response stream falls back to HTTPS: the turn-start grace
that keeps a self-healing retry off the status line, the engine's own wording
once that window has passed or the stamp is missing, and the unretried failure
that is still an error row. It invokes no engine, reaches no network, and spends
no quota.

## Compaction cards

`node tests/compaction_card_ui_test.js` runs every compaction's rows through
`buildEventNode` against the fake DOM: a Tools compaction (Claude's report,
Codex's size afterwards), the engine compacting on its own inside a prompt's
turn, one the turn's end left unreported and a report arriving later, a typed
`/compact`, a failure with its reset folded in and opened once, an
interruption, both kinds of skip, an undo's rows left alone, rows written
before `compaction_seq` pairing by order, and paging back - a lone report or a
kept result taken over by its start. One card each, the result line kept. No
browser, engine, network or quota. `python3 tests/backend_test.py` pins the
Claude and Codex rows (start, report, trigger, size, a typed `/compact`'s
result), and `python3 tests/opencode_compact_test.py` the runner's
`compaction_seq` on every row of a real Tools turn.

## When a turn ended

`node tests/tool_result_ui_test.js` renders result lines through
`buildEventNode` against the fake DOM: one strip in an edge-fade viewport, the
facts and then `turnStamp`'s time, a row from today marked for the day turning
and one from another day not. `python3 tests/browser_test.py`'s clock checks
run the real `turnStamp`, `localDayKey` and `refreshTurnStamps`: the bare clock
today, the day as well yesterday and tomorrow, and a marked row dated and
measured again once the day turns and only then. `python3
tests/console_browser_test.py --result-stamp-only` opens a session whose first
turn ended two days ago over the node's own route: that line ends with the
date, today's with the clock alone, each one line and one run of text inside
the transcript in both themes - fitting a desktop with no fade, the longer cut
on a phone with the right fade only and the default touch-action - and on the
phone a real swipe takes it to its end (the fades trading sides, the
transcript unmoved) and a real wheel turn brings it back; a clock moved two
days on dates today's line within a tick; and a transcript built afresh still
fades its cut line, which stops fading once the window is wide enough. No
engine, network or quota.

## OpenCode compaction

`python3 tests/opencode_compact_test.py` drives OpenCode compaction against
authenticated HTTP fixtures: models, command setup, outcome verification,
pagination and response bounds, lost replies, cancellation, timeout, process and
owner death, the durable checkpoint/held-queue recovery and both runtime routes.

To probe the installed CLI, run
`python3 tests/opencode_compact_live_test.py --binary /path/to/opencode`.
The probe uses an isolated loopback model without an account, existing config,
history or quota. To test the packaged backend, first rebuild it with
`python3 backend/build.py`, then add `--package backend/dist/puppy-backend.pyz`
to the probe command. The backend test leaves `backend/dist/` unchanged.

## Release checks

`python3 tests/cli_releases_test.py` exercises SemVer comparison, request
coalescing, and the advisory latest-version fetch against a local fake registry,
including bodies that arrive in several chunks and bodies that exceed the
response cap. It reaches no real network and spends no quota.

## Account usage

`python3 tests/quota_test.py` covers whose weekly reading it is (identities,
buckets, login changes, delayed reads) and the readings kept over days: when a
stretch grows or a new one starts, a new week, restarts, the bounds, a failed
write and the exact record refused rather than repaired. `node
tests/quota_ui_test.js` covers the shared percentage and the seven days drawn
from it: joined nodes, a renewal counted once, late figures, readings far apart
and the average. `python3 tests/console_browser_test.py --quota-only` hovers the
card with a real pointer in both themes: figures, days and line agree, nothing
is cut, the footer's redraws leave it standing, and an older node's card has no
days (`QUOTA_SHOT=<dir>` saves what it looks like). No engine, network or quota.

`python3 tests/usage_refresh_test.py` uses a fake app-server process to exercise
interval persistence, coalescing, account snapshots, failures, and compatibility
without invoking a real engine or spending subscription quota.

## Shared files

`python3 tests/shared_files_test.py` covers files an agent shares: the source
rules against a scratch tree (the working and temporary folders, links, folders,
FIFOs, swapped paths, Puppy's data, CLI homes, the home folder's hidden entries,
system locations), the storage (ids, modes, names, reuse, every byte read once -
an untouched file not at all, a coarse clock's tick read again, an earlier share
once a process - the three caps, parallel shares, a failed write, the orphan
sweep, `adopt`), both runtimes' routes with their exact headers, HEAD and
ranges, what every conversation holds and the user's deletions on both runtimes
(the ids a request may name, another session's files, a backup, a copy in
progress, a folder that fails its checks, the announcement), a controller
streaming a real headless backend's share and a hostile stub's (wrong headers, a large body, cuts with and without a length, an
unreachable node), the bridge (identity, refusals, the backup count held for a
copy the request stopped waiting for, its socket, the stdio MCP server), every
driver's descriptor, and a fixture engine that calls the bridge's MCP server
itself through the real runner.

`tests/session_tasks_test.py`'s fold flow moves a task's share to Main. `node
tests/shared_files_ui_test.js` runs the console's side against the fake DOM,
the Settings card over reachable, older and unreachable backends included;
`python3 tests/console_browser_test.py --shared-files-only` measures it on a
desktop and a phone in both themes, downloads byte for byte by real clicks and
drives the Shared files sheet and the Settings card with real presses
(`SHARE_SHOT=<dir>` saves its screenshots). No engine, network or quota.

## Previews

`python3 tests/previews_test.py` covers previews: what may be shown (a folder or
file in the working or temporary folder, a root holding it, never the whole home
or system folder, Puppy's data, hidden names or devices), the exact record
refused rather than repaired, serving on both runtimes (the sandbox headers on
every answer, index pages, listings without hidden names or links out, the
folder slash, revalidation, gzip, HEAD, a wrong token's bland 404, a restore), a
controller relaying a real headless backend at `/preview/<bid>/<token>/`, the
bridge (identity, show, reload, list, close, the activity events, the socket,
the stdio server), every driver and the policy record.

`node tests/previews_ui_test.js` runs the console's side against the fake DOM;
`python3 tests/console_browser_test.py --previews-only` drives a page that
reports by postMessage what its sandbox allows, real tab switches that keep it
alive, a reshow that reloads it, its link, a wrong token and Stop, on a desktop
and a phone in both themes (`PREVIEW_SHOT=<dir>` saves screenshots). No engine,
network or quota.

## VNC

`python3 tests/vnc_test.py` exercises the VNC client against a stub RFB server
on loopback: the DES challenge against both published known-answer vectors, the
3.3/3.7/3.8 handshakes with and without a password, refusals and non-VNC
listeners, every advertised encoding decoded into an exact framebuffer,
DesktopSize and LastRect, hostile updates ending only their own connection,
damage/copy/settle frames and the slow-viewer catch-up, the no-viewer request
pause, pointer/key/text/wheel/Ctrl+Alt+Del translation and the view-only
refusal, the instance lifecycle with its idle redial, the HTTP and WebSocket
routes, and the agent surface: PNG captures decoded back to exact pixels,
regions and whole-factor reductions under the 2000 px / 3.75 MP limits, the row
copy a later paint cannot reach, agent-driven syncs, waits on one region (a
clock elsewhere, a window longer than its budget, a change the pointer alone
made, a log that lost track), waits on a busy screen (windows painted again as
they were, a video that was already playing, motion the action started, a
blinking text cursor against a counter, a pause that ends a batch), waits inside
a batch (what a step caused told from what was still being drawn, the pointer
put in place first, one that runs out, a screen of another size, a turn or a
connection that ends, and nothing sent after any of them), random
updates in several encodings against a plain reference (the framebuffer, a
viewer's picture rebuilt from its frames, the boxes and cells that claim every
change), streaming while an agent attends and parking
after, every pointer and keyboard action as RFB messages (shortcuts in one
string, punctuation names, the keypad), the remote clipboard in both of RFB's
forms (the stub's text in every encoding seen, too long or making no sense,
announced, asked for, promised and handed over, a late copy waited for, what is
forgotten with the connection), and the bridge's identity, selection,
tab announcement, action pictures (the last region, what changed, nothing
changed, the unchanged note and force), clipboard text read in parts and set,
aliases, refusals before anything is
sent, positions measured in a reduced picture or a region, the engine's picture
limits and their bounds, and batches in order with every refusal sending
nothing.

`node tests/vnc_ui_test.js` runs the pane against a stub canvas: DOM-to-RFB
button mapping, putImageData/drawImage painting, malformed-frame rejection,
resize, gesture coalescing, the state tones, and the bounded, toast-free
reconnection of a screen that is switched off. Neither invokes a VNC server,
viewer, engine, external network or quota.

## Remote Desktop

`python3 tests/rdp_test.py` holds the RDP client's NTLMv2 to the MS-NLMP vectors
and its RLE decoder to a per-pixel reference over random order streams, then
runs a stub RDP server on loopback (a throwaway openssl certificate) through
sign-in and every refusal, fast-path, fragmented and slow-path updates, resize,
the session's end, input on both paths, Suppress Output, both runtimes' routes
and the agent bridge. No Windows server, engine, network or quota.

## Dragging in an embedded browser

`python3 tests/console_browser_test.py --browser-drag-only` drags through every
real layer: real mouse events in the console, its viewer socket and a real page
in another Chromium, read back from that page - the page's own scrollbar
scrolled, followed off the stage and let go on a release over the sidebar, text
selected, a slider moved, a native link drag begun and ended, and a plain click
still taken. `node tests/browser_input_ui_test.js` adds every rule of the wiring
against a fake stage. No engine, network or quota.

## Managed browsers

`python3 tests/browser_test.py` drives the managed-browser surface against a
stub chromium speaking the debugging-pipe contract: probe/version gating, the
enable toggle, sandbox flag selection, screencast frames, input scaling,
active-viewer pause/resume, screenshot-first recovery, frame-flow telemetry,
bounded AX traversal and oversized-message isolation, a snapshot that reads only
what it shows and a search that reads the whole page (texts matched past what a
line shows, the tree switched off afterwards, also on failure), frames paced to
invented links and to a console that answers none, a stream Chromium refused
twice, a closed browser's helpers waited for, action latency/scroll
verification, input coalescing, reconnect behavior, URL normalization,
disable-while-running, and crash reporting, and the agent's rules: refs kept
across snapshots, a title change and a move within the page and started afresh
by a new document, an action's missed wait as its outcome, folded text waits,
unknown wait keys refused, printable keys typed, an action's screenshot, a busy
page that answers no script, a URL that downloads, and a size or a phone's
screen an agent holds: what Chromium is told and when, the pane kept for later,
taps and swipes, positions on a page shown smaller, a refusal halfway taken back
and both ways to let go; a scroll of 25,000 pixels in one event and one past the
page's end; and an agent closing its own chat's browser and a named one, after
the call still working there, while the user's and another chat's are refused and
nothing is opened. It launches no real browser, reaches no network, and spends no
quota.

`python3 tests/console_browser_test.py --browser-size-only` holds a real page at
a size and on a phone's screen through the console: what the page sees, the
pane's mouse as a finger, a page made for wide screens, the pill on a desktop and
a phone, and **Fit to tab**. `SIZE_SHOT=1` leaves pictures in `data/`.

`node tests/browser_frames_ui_test.js` holds the console's frame loading and its
answers to marks and frames; `tests/backend_test.py` the relay carrying both
ways uncompressed. `python3 tests/browser_link_test.py` is opt-in: a real browser
watched over emulated links (`--link wifi`, `--silent` for a console that
answers nothing), as root on Linux with iproute2, in a network namespace of its
own.

In the console browser suite, `--backend-columns-only` checks that backend
settings line up across rows with different capabilities. On Chromium builds
with WebGL and SwiftShader, `--browser-webgl-only` enables Software WebGL,
checks WebGL 1 and 2 pixel values in a new browser and confirms that turning
the setting off leaves the running browser usable.

## Changing the console address

`python3 tests/bind_test.py` exercises browser-reachable bind-endpoint
verification, one-use commit/restart handoffs, cross-origin login/UI-state
transfer, CORS/private-network preflights, and fail-closed errors; it does not
invoke an engine or spend subscription quota.

## Console encryption

`python3 tests/web_tls_test.py` exercises anonymous certificate generation,
custom PEM import, HTTPS-only serving, secure cookies, listener transport
changes, certificate renewal behavior, and uptime reporting without invoking an
engine, reaching the network, or spending quota.

## Spawned agents

`python3 tests/spawn_test.py` exercises the spawned-agent surface against a stub
engine driver: the run loop (final answer, auto-denied approvals, usage capture,
renewable-progress/hard-ceiling timeout and cancel paths with process-group
kills), request validation and node resolution, the turn-bound bridge dispatch
with identity checks, live local/relayed limit changes, and sweeper reaping,
parallel fleets (count validation, combined wait/update/cancel, the running-jobs
cap), one call starting a mix of engines, models, nodes and counts (each entry's
refusals named and starting nothing, a relayed refusal cancelling the rest), the
waits (spawn's 2 s look, until any and all, each answer once and the same agent
alone read again, a running agent's tool calls, a steer ending a wait at once,
the engine's limit cutting one and saying so), the bridge budgets per engine and
the progress notifications a slow answer sends, one real Unix-socket round trip,
and the HTTP job routes; then optional replies through a stub engine that keeps
a conversation by its own id: the next round resumed with every earlier message
and counted as its own ledger run, refusals before anything is sent, the
previous run's exit waited out (a wait following the reply, a second reply
refused, a turn's end or a cancel in that wait), several agents and a partial
failure, retention while the turn may still reply, the relayed rounds (the
capability, a reply lost on the way, one that arrived unconfirmed, a node that
forgot the agent, renewal of finished handles) and the reply route's idempotent
rounds. It invokes no real engine, reaches no network, and spends no quota.

## Bridge servers

`python3 tests/engines_agent_test.py` checks the engine tools through stdio
and the turn socket, both ends of the authenticated relay, node selection,
account matching and quota floors. `python3 tests/mcp_startup_test.py`
starts all nine bridges through each driver from source and the zipapp,
checking that each edited policy reaches the model once and stays out of
the MCP server instructions.

`python3 tests/bridge_calls_test.py` holds the bridges' one stdio server:
look-only calls side by side with a ping answered meanwhile, actions alone after
them and in order, the concurrency bound, refusals, failures and fallbacks as
before, the picture's detail and limits from the environment, every bridge's
child importing without asyncio, site packages or the node's own modules, and a
real session bridge child answering three look-only calls in about the time of
one. No engine, network or quota.

## Worker threads

`python3 tests/workers_test.py` holds the worker pools: the sources read for who
uses which threads (`IO_WORK` is the list of what may run in the default pool),
pools, lanes and child processes, both runtimes' default pool in place before
any startup hook, pages, scripts, state and a conversation answering while every
other pool is stuck, and the watchdog (a full pool, a loop that stands still,
repeats, recovery, the notice). No engine, network or quota.

## Drives that stop answering

`python3 tests/places_test.py` holds places without any drive: the mount table,
paths followed name by name, the real scout (from the tree and from a zipapp),
and through a scripted scout what callers are told and when - the line, silence,
return, remounts, work that outlasts the drive, nothing done later, scouts that
die, babble, hang or cannot start - and `launch`. `python3
tests/dead_mount_test.py` (two minutes) first asks both runtimes for everything
with a `Guard` on the loop's thread, then, as root with `/dev/fuse` (skipped
otherwise), repeats it on `tests/deadfs.py`'s drive that really hangs: what
answers as ever, what says so in time and at once, work already under way,
backups and schedules, coming back, starting, stopping with work stuck in it,
and a real service restarted meanwhile. Its mounts live in a namespace of the
test's own. No engine, network or quota.

## Session search

`python3 tests/search_test.py` exercises the search index against a scratch
database: build/incremental/rename/delete/shrink reconciles, the query language
(phrases, exclusion, OR, prefix, whole short words, kinds, time, ordering,
grouping, drill-down pagination), hostile query strings, ANSI scrubbing,
index-shape rebuild (an index with the texts in its documents' rows included),
and the HTTP route (`sids` held to chosen sessions, its refusals and bound);
then what a search may cost: the query plan, many sessions in one pass with each
one's own answer, the best sessions first in pages that together are the whole
answer, matches found and ranked with every text taken away, deadlines and
cancellation (never taken for a bad query), searches beside the writer's lock
and an endless search, and on both runtimes a crowd of endless searches from
turns and people - lanes, one turn's one place, a full line, callers, browsers
and bridge processes that go, the limit's wording, a relayed one, and shutdown.

It invokes no engine, reaches no network, and spends no quota. `node
tests/search_ui_test.js` runs the real `SearchView` against the fake DOM: the
query fanned out to online backends only, answers drawn as they arrive in one
order whoever is first, a slow backend named and not waited for, a result that
is pointed at, focused, scrolled to or expanded kept in place, Cancel keeping
what was found, the "Show all N matches" button a session with more hits than
its first page carries, the page it loads and the continuations after it, a
failed page's notice and restored label, pages cancelled by a new search or a
closed tab and a page that lands in its own list after Back has moved that list
into history's memory, then the live filters: a change once a search has run
searching again for the results' own query with the box's draft left alone, and
the changes that ask nothing, then the chosen sessions: the chips, the pick
list's rows, groups, filter, keys and notes, backends following the picks, each
backend asked with its own sessions and their tasks, a backend without the
capability never searched, Back restoring picks and the placeholder for every
scope.

`tests/console_browser_test.py` presses the real button over the node's own
route in its navigation section, and a real kind chip that searches again with
Back and Forward around it; its `--search-sessions-only` lane opens the pick
list by real clicks, filters and ticks rows with the caret kept, reads the
`sids` the node was asked with and the results held to them (a Main's task's hit
included), steps the picks with Back and Forward without asking again, and
measures the chips and the list on a desktop and a phone in both themes
(`SEARCH_PICK_SHOT=<dir>` saves screenshots). The same lane then lets three
backends answer one by one and measures, on a desktop and a phone, that the
result pointed at or read stays where it is while later ones are sorted in above
it. No browser, engine, network or quota in the first.

The sidebar's quick search has `node tests/side_search_ui_test.js` (the ticks,
what the browser keeps, clearing, and which keys typed with the session list in
hand go to the box) and the console suite's `--side-search-only` lane, which
does the same with real clicks and keys: typing after a click that selected a
row, after the list was redrawn under it, and after a double-click or a phone's
tap opened the session.

## Remote workspaces

`python3 tests/workspace_sync_test.py` exercises the reconcile planner, the
hardened apply surface (hostile paths, symlink escapes, stale-base and
lying-hash rejection, crash-journal recovery), and a full controller-brokered
link lifecycle - first clone, both-way sync, standing conflicts with pick-a-side
resolution and preserved losers, barrier grants over the real routes, same-node
passthrough, and cascade deletion - against one loopback Puppy. It invokes no
engine, reaches no network, and spends no quota.

## Real engines

`tests/integration_test.py` exercises auth, session CRUD, a live claude turn
(haiku), a live codex turn, engine switch handoff, and the terminal websocket.
It spends a little real subscription quota - run deliberately: `python3
tests/integration_test.py`.
