# The console front end

`puppy/static/index.html`, `app.css` and `app.js`: one page of plain JavaScript
with no build step. These are the contracts every surface of it shares. The
prompt box, the image viewer, conversations, notices and browser history have
documents of their own: [composer](composer.md), [image
viewer](image-viewer.md), [conversation view](conversation-view.md),
[notifications](notifications.md) and [browser history](browser-history.md).

## Assets and start-up

Frontend is a no-build vanilla JS SPA:
`puppy/static/{index.html,app.css,app.js}`. Anonymous visitors receive the
separate, unbranded `auth.html` / `auth.js` sign-in page. Only `auth.css` and
`auth.js` are public static assets; keep console HTML, scripts, vendor assets,
and instance names authenticated. `auth.css` owns shared form rules and their
generic tokens, loaded before `app.css` in the console; do not duplicate those
rules or expose console assets to reuse them on sign-in.

Vendored libs live in `puppy/static/vendor/` (xterm, fit addon, marked,
dompurify). The engine marks are data URIs in `app.css`, equal to the vendored
files, so no first paint waits for them.

### What a browser keeps

Root HTML and state use `Cache-Control: no-store`: every visit passes sign-in
and reads the current page. A script, style or dictionary is kept by the browser
under an address that names its content: `web.h_index` puts each file's digest
(`assets.version`) where the template says `?v=__V__`, and all of them in the
page's `console-assets` JSON, which `consoleAssetUrl(file)` reads for whatever
loads later. An unchanged file is then not asked for again, across updates too,
and Chromium keeps its compiled form with it.

`compression` answers with `assets.CACHE_CONTROL` (`private`, a year, immutable)
only when the address names the digest of the very bytes it serves; any other
address, a range and a conditional request stay `no-store`. The kept copy holds
Puppy's published code and nothing of the user's, a shared cache may not hold
it, and fetching one still needs the session. A browser keeps nothing it fetched
past a certificate warning, so a self-signed address loads as before.

### Compression

`compression.middleware`, after authentication and the mutation guard, serves
gzip for startup HTML/state and static JS/CSS when accepted. Code assets use a
bounded in-memory cache keyed by file identity; file reads and compression run
in the `io` pool. Never cache state responses or generate gzip siblings for
these assets. Range and conditional file requests keep `FileResponse`'s own
handling. Signed-in startup calls `/api/state` directly; its 401 uses `showAuth`
to return to sign-in. The separate public sign-in page still uses auth/status.

### Opening a page

What does not depend on each other is asked for at once. The page's own head
requests `/api/state` before `app.js` has loaded and `refreshState()` takes that
answer the first time (`takeOpeningState`), asking again unless it is the state.
`enterApp()` starts the conversation libraries and the socket of the
conversation about to be shown beside the state (`openConversationEarly`, this
node's sessions only); messages are held until its view takes it over in
`connect()`, and a socket nobody takes is closed after `OPENING_SOCKET_MS`.

Several arrivals within one frame redraw the sidebar and the state views once:
use `queueSidebar()`/`queueStateViews()` for what a message changes, and
`renderSidebar()` itself only where the next line reads the result. A page
nobody looks at gets no frames, so `UNSEEN_REDRAW_MS` draws it anyway.
[The conversation view](conversation-view.md#opening-and-reconnecting) describes
its own first rows.

### Coming back to an open page

A device that slept, or changed networks, wakes with sockets that read as open
and lead nowhere. `wakeConnections()` runs when the page becomes visible, the
browser reports a network, or the page's one-second clock stood still for
`WAKE_PAUSE_MS`. It sends `{"type":"ping"}` on `/api/ws/updates`; the node
answers `{"type":"pong"}`. Silence for `WAKE_ANSWER_MS`, or the socket closing
instead, means that everything opened before went the same way, and every such
socket is replaced at once (`replaceLostConnections`). One that answers keeps
them all. Views opened since are left alone.

A lost socket's own `onclose` says what losing it means, so
`giveUpConnection(ws)` runs that handler instead of waiting for the event, which
a dead connection can hold back for a minute. The first retry after waking does
not wait, and only the first (`reconnectWait`). A new kind of view with a socket
keeps it in `this.ws`, ignores events of a socket it replaced, and has a
`resumeConnection()`; a terminal's brings back a shell that still runs, not one
that ended, and leaves a caret in use where it is.

See `tests/compression_test.py`, `tests/auth_surface_test.py`,
`tests/auth_ui_test.js` and the console browser suite's startup checks;
`tests/wake_ui_test.js` and its `--reentry-only` and `--wake-only` lanes for
returning.

### Optional assets

Optional vendor assets are loaded by `loadConsoleAsset` from the address
`consoleAssetUrl` gives. One promise per asset coalesces
concurrent panes; errors/timeouts evict only the failed asset for retry.
`SessionView.connect` waits for the Markdown parser and sanitizer before
receiving history (escaped text remains usable if either fails).
`TermView.start` waits for xterm, its fit addon and CSS before opening a
renderer or PTY, with the vendor CSS inserted before the shared and console
styles.

A closed view must never connect after a pending load; a failed terminal shows
Retry in its existing overlay. Browser/VNC require no vendor library. See
`tests/lazy_assets_ui_test.js` and the console suite's `--lazy-assets-only`
lane.

## The shared look

The console's look is a small set of shared contracts, not per-surface styling.
Tokens in `app.css` and shared `auth.css` `:root` own the scales: the type steps
(`--fs-2xs`..`--fs-4xl`, the last a stat tile's figure), three motion durations
on one curve (`--t-fast`, `--t-base`, `--t-slow` with `--ease`), the layer
ladder (`--z-pane`.. `--z-drag`), radii (`--r-xs`..`--r-lg`, `--btn-r`), control
tiers (`--btn-h`, `--btn-h-sm`, `--toolbar-h`, `--field-h`), dot sizes (`--dot`,
`--dot-sm`), hover washes (`--hov-soft`, `--hov`, `--hov-strong`) and dialog
widths (`--modal-w`, `--modal-w-editor`, `--modal-w-wide`, set per dialog
through `--modal-w`).

Never write a literal font size, duration, z-index or hover tint; add a token if
a new step is genuinely needed.

### Text, icons and dialogs

Text has three voices: the uppercase kicker (card/modal `h2`, field labels, fact
labels), body copy (`.copy`, `.modal-copy`) and help (`.hint`, `.help` and the
note classes grouped with them); monospace is for paths, commands and
identifiers only. Status words everywhere take one tone vocabulary,
`ok`/`warn`/`bad`/`busy` (never `err` or `stale`), and every icon is drawn SVG
(never a font glyph or emoji). `modal()` owns the dialog stack: only the topmost
answers Escape, Tab stays inside, focus returns to the opener.

An open list belongs to the person reading it: the enhanced `<select>`
(`choice-control`, a real `<select>` on touch) and the shared `openChoiceMenu`
floats close on a press outside, Escape, a pick or losing their control, and on
nothing else. A repaint of the control redraws the rows in place rather than
dismissing them (`choiceSignature` says whether anything changed at all), and a
scroll dismisses a float only when the anchor it was placed against actually
moved - never because a transcript, a sidebar or another pane scrolled.
In an action menu, a label can reserve the width of its longer wording
with `reserveLabel`. When just the wording or availability changes, update
the buttons in place so a refresh between press and release preserves the
click on another tool.

### Sidebar geometry

Every leading dot in the sidebar's footer - a backend's health, an engine's
colour, a host row's kind - stands in the one column `footIcon` builds
(`.foot-ico`, sized by `--foot-ico`/`--foot-ico-pull`), so whatever its size it
stands centred on that one column and every one of those names starts in one
column, half as far from its dot as the dot is from the sidebar's edge. The
sidebar's `.side-content` holds its contents apart from the resize grip.

During collapse and reveal it holds its width against the column's right edge
and slides past the viewport's left edge as the column fades. `setSideCollapsed`
preserves that width across a drag release or reversal so the contents never
jump back to the saved open width mid-slide.

### Scrollbars

Scrollbars are the one global `::-webkit-scrollbar` set in `app.css`, and a
scroll box with rounded corners keeps its thumb out of them: the
`::-webkit-scrollbar-track` list under those rules insets the track by the box's
own radius (textareas, code blocks, the review sheets, `.dirpick`, menus and
floats, the modal), so a thumb parked at either end never sits in the curve with
its `--bg` border cutting across the box's border, while a square pane's thumb
runs edge to edge.

Every new scroll box that draws a rounded border joins that list under its
radius; the console browser suite reads the rendered corners.

### Boxes of text

A box of text is inset the same above its first line and below its last as
beside them: the letters stand as far below the top border, and their baseline
as far above the bottom one, as the text stands in from the left, which padding
alone cannot say because a line box carries leading above and below its letters.
The `text-box` list in `app.css` (every textarea and its placeholder, `.md pre`,
`.approval pre`, the review sheets' lists, `.session-git-list`,
`.session-request-list`) trims that leading off both ends (`trim-both cap
alphabetic`: the first line to its cap height, the last to its baseline, so a
descender dips into the inset below as an ascender rises into the one above) and
each box is padded the same on every side (the composer's counts its box and its
textarea together, 9+5 above and 11+3 beside; below, a row of controls follows
rather than a border, and the textarea keeps 8px - the 2px that set the last
line off the row plus the leading that stood under it - because a textarea is a
scroll box holding its lines itself and a bottom shallower than the trimmed
leading is a pixel to scroll on every keystroke).

A scroll box counts its own line boxes, leading and all, as room to scroll, so
no scroll box holds its lines itself: they stand in one block inside it - `.md
pre`'s own `code` and `.box-lines` in the approval's command, the review sheets'
lists and the composer's spelling layer, both `display:block`, the Git sheet's
groups - through which the trim reaches the first and the last line, and the
layer reaches exactly the textarea's scroll positions; every new box of text
joins the list padded the same on every side, with its lines in one block when
it scrolls.

The mirrors that measure or shadow a textarea - `CARET_MIRROR_STYLES` and the
autosize ghost - copy the trim, and the ghost is read with `Math.ceil` because a
trimmed line is a fractional height. The console browser suite reads the
rendered insets of every kind of box against a trimmed line of that box's own
font, and a one-line box of each kind sized by its text: the padding and a cap
height tall, with nothing to scroll.

### Buttons and wording

A button row reads from the least to the most consequential press. A dialog's
right-aligned `.m-btns` puts Cancel or Close first, plain secondary verbs next
(Refresh, Terminal, Use shared draft) and the primary last; a verb that undoes
or destroys without being the dialog's purpose (engine-defaults Reset, the Git
sheet's Revert, the request sheet's Stop remaining work) stands apart at the
row's start with `margin-right:auto`, never beside the primary, and a sheet that
only reads (Close, Refresh) has no primary at all.

An ended pane's centred pair reads the same way (Close, then New shell or
Reconnect). A settings card's left-aligned row leads with its primary and its
status text follows it; an inline strip (a backend row, a task card, the
approval answers with Allow and the engine's wider allows together) ends with
its destructive verb. A dismiss says Close on a sheet and Cancel only where
there is something to abandon. `modalConfirm` names its verb through
`confirmLabel` and is red only with `destructive: true`, which also puts first
focus on Cancel; every dialog with a text field is a `<form>` so Enter submits,
and multi-line editors save on Ctrl/Cmd+Enter.

Wording: the machine a session runs on is a "backend" (the WebUI process is the
"instance"), "Sign in"/"Sign out", browser/terminal/queue are common nouns,
`backendStateNote()` is the one wording for an unreachable backend and
`fmtStamp()` the one timestamp shape, a result line's clock alone for a turn
that ended today the one exception (`turnStamp`). Form failures stay
inline in `.form-error` with the submit button busy, never a toast.

A tooltip is the one `tips` bubble. Assign `title` for words, `tips.live` for
words read while it shows, and `tips.drawn(anchor, label, read)` for a card
that lays itself out: `label` is the anchor's `aria-label`, and `read`, called
only once the card is wanted, gives `{text, build}`. The text says the same in
words and must change whenever the drawing does, because only that rebuilds the
card. Nothing in the bubble can be pressed, and a touch does not open it.

## Taking the caret

A pane coming onto the screen takes the caret into its text field only where
`focusOnShow()` says so: a precise primary pointer (`precisePointer()`,
`(hover:hover) and (pointer:fine)`, the same test `prefersNativeChoices`
inverts). On a touch screen a script-made focus raises the on-screen keyboard
over a third of the page, so the chat's `onShow`, the terminal's show and socket
open, the Search tab's first show and the browser pane's typing row never focus
by themselves there (the browser takes its stage instead); a press on a control
that exists to type (Reconnect, New shell, a dialog opened to type into) still
focuses as before.

See `tests/reading_place_ui_test.js` and the console suite's `--show-focus-only`
lane (touch emulation and real taps).

## Lists that scroll under a drag

Every reorder drag scrolls the list it is in through one shared helper:
`aimDragScroll(event, {surface, scroller, horizontal, active, follow})` in
`app.js`, aimed from the drag's surface on every dragover. The surface is where
the drag is accepted and lands - the whole `#side` for the session list
(`.side-scroll` scrolls) and the footer's backend box (`#foot-engines` scrolls
itself), a `.tabbar` for its `.tabs` strip (sideways), the `.queue-strip` box
for its rows - so a row held past the list's edge, over the search box, the
footer or the strip's buttons, keeps scrolling and a drop there still commits,
where the list's own drop zone could not see it.

Within `DRAG_SCROLL_BAND` (48px) of the scroller's edge on the drag's axis the
list moves toward that edge on animation frames, quadratically from nothing at
the band's inner side to `DRAG_SCROLL_SPEED` (600px/s) at the edge and anywhere
past it; the drag's `follow` re-places the slot every frame because no dragover
comes for a still pointer, and every `place` clamps the pointer to the
scroller's box (`dragSlotCoordinate`) so a pointer past the edge takes the last
slot shown, never one scrolled out of sight.

A frame something else scrolled (Chromium's own 20px drag belt, a wheel) adds
nothing, so the two never double up. The document's capture dragover parks the
loop while the pointer is off the surface (`parkDragScroll`); every drag's end -
each cancel function and drop handler - calls `stopDragScroll`, which also drops
the `reorder-scroll` class that turns scroll anchoring off on the scroller for
the drag. Never give a new sortable list its own autoscroll; aim this one from
its surface.

See `tests/drag_scroll_ui_test.js`, the strip section of
`tests/tab_drag_ui_test.js` and the console browser suite's lane.

## Strips swiped sideways

Horizontal strips that are swiped sideways on phones (`overflow-x:auto`, hidden
scrollbar, `touch-action:pan-x`: the tab bar, the chat head's chips, the
composer's chips) must also move sideways under a mouse wheel:
`WHEEL_SWIPE_STRIPS` in `app.js` is the one document-level hook (vertical wheel
turns become horizontal scroll, no cursor change, falls through to the page at
either end). Whenever that swipe behavior is added to a new strip, add its
selector to that list in the same change.

A turn's result line is such a strip inside the transcript (`.result-scroll`
in an `.edge-scroll-viewport`, see
[the conversation view](conversation-view.md#when-a-turn-ended)). Being inside
a vertical scroller, it keeps the default touch-action, so a vertical swipe
across it still scrolls the conversation and only a sideways one moves the
line.

## Clocks

User-facing wall clocks follow the primary WebUI process's runtime `LC_TIME`
hour cycle, never the viewing browser's independent 12/24-hour preference.
`puppy/localization.py` detects it at process startup, `/api/state` publishes
`clock_format`, and `app.js` routes every timestamp through the shared clock
helpers. Node-owned schedules remain persisted and transmitted as canonical
24-hour `HH:MM`; only their WebUI display/edit face is localized.

## Engine names that open the engine's CLI

The footer's engine names are links to the engine's own CLI. `engineCliOpenable`
in `app.js` makes the name a `foot-eng-open` button exactly when the CLI is
installed there (signed in or not - the CLI is where one signs in), the node
offers terminals and the additive `terminal-engine-cli` capability, and the
backend is reachable; it keeps the plain text's face to the pixel (inherited
font, colour and line, no box, no hover wash) with the pointer's cursor the only
tell, and a backend from before the route shows plain text.

A press is `openEngineTerminal`: the live CLI tab for that backend and engine if
there is one, else `openTermTab` with `{engine}` - a term tab whose `engine` key
is persisted, whose title is `<Label> <ID> @ <backend>` (`terminalCliLabel`,
`terminalTabTitle`), whose request is `terminalCreateBody` (`engine` alone,
never a command or directory) and whose ended pane says `<Label> ended` with
**Close terminal** and `Start <Label>` (`terminalDeadWording`), never a shell.

On the node `terminal.TerminalRegistry.create(engine=...)` runs `_engine_cli` -
the registered driver's `resolved_binary()`, bare, refused when missing or while
`cli_upgrade.is_running` - as `command`, in `cli_home(key)`:
`<tempfile.gettempdir()>/puppy-cli-<uid>/<engine>/`, one per engine per node,
mode 0700, kept between openings so the CLI's folder trust and `--resume` list
carry over, holding nothing Puppy owns and outside backups; `_private_directory`
uses only a directory this account owns and refuses (never follows or replaces)
a symlink, a file or another account's directory.

Instances and status payloads carry the additive `engine`, the CLI's exit ends
the terminal as `<Label> ended`, and `runner.engine_blockers` counts
`engine_instances` so the updater waits for an open CLI like for a running
session. Never hardcode a CLI name or arguments here: the driver resolves the
binary. See `tests/engine_terminal_ui_test.js`, the engine sections of
`tests/terminal_test.py` and the console browser suite's lane.

## The clipboard in a terminal

`TermView` copies on select and gives right-click two meanings. Shift+right-click
is always the browser's own menu.

- On a web address it copies the address and says so (`copyUrl`), on a plain-HTTP
  origin too. The toast names the host alone: it stays in the
  notification history, and the rest of an address may hold a sign-in code.
- Anywhere else it pastes through xterm, which needs a secure origin and a live
  shell; without either the browser's menu opens.

`urlUnder(event)` finds the address. A link the program printed as one (OSC 8)
answers first, with its real target: `linkHandler.hover` is the only place xterm
names it, and it counts only on its own cells, because a long press moves no
pointer. Everywhere else `terminalUrlAt` reads the characters. It joins the rows
xterm wrapped, and rows a program cut to the width itself: the row above is full
to its last column and the next one holds nothing but one unbroken word that
starts no address of its own. `terminalUrlIn` then cuts out the address: any
`scheme://`, without the sentence's punctuation or a bracket that never opened
inside it. Both read a bounded number of rows and never backtrack, since one line
may fill the whole scrollback.

xterm activates a printed link on the release of any button, so `activate`
ignores all but a left press that opened no menu; that press asks in the
console's own dialog before it opens the address in a new tab. See
`tests/terminal_link_ui_test.js` and the console browser suite's
`--terminal-links-only` lane.

## What a backend already runs

What a backend already runs is a press away in every console, an agent's browser
opened while no console watched or from another machine included. `runningList`
in `app.js` (the "what a backend already runs" section before
`modalNewTerminal`) puts one list in New browser, New terminal and New VNC
connection, ahead of the form's error line and buttons, following its backend
picker: `RUNNING_KINDS` names each kind's catalog (`state.browserStatus`/
`remoteBrowserStatus`, `state.terminalInstances`, `vncInstancesFor`), its fresh
read (`browser/status`, `terminal/instances`, `vnc/instances` - the catalog wins
only while a live stream keeps it), the tab it already has and how a row opens
one (`openBrowserTab`/`openTermTab` by ID with its bound `sid` and the CLI's
`engine`, never its command; `openVncTab` with its host); `runningEntry` words a
row (name, `In a tab here`/`Open elsewhere`/
`Running`/`Idle`/`Ended`/`Connected`/`Disconnected`/`Not connected`, who started
it, the session it serves, command and cwd or the VNC target in `mono-inline`,
`fmtStamp`), `runningEntries` puts the ones without a tab here first and newest
first, a signature keeps unchanged rows the same nodes (a repaint between press
and release swallowed the click), the list hides while the backend holds none
and follows `nodeStateListeners` until the dialog closes.

`openBrowserFromMenu` still opens a browser at once on one backend only when
`runningHidden` finds nothing (it reads the catalog first where no stream keeps
it). `SessionView.syncBrowserChips`/ `syncTerminalChips`/`syncVncChips` add a
chip for each catalog browser, running terminal and VNC connection bound to the
session (`untabbedRunning`) with no tab here; a VNC instance's `session_id` is
the session whose agent last chose it (`VncRegistry.bind`, published with the
catalog).

`showRunning` opens it beside the chat (Main's tab for a task). Without a live
stream nothing keeps those three catalogs, so every session snapshot calls
`refreshRunningCatalogs(bid)` (one read per backend at a time, applied only
while no stream does). A node binds one browser per session, so a newer agent
browser takes the session from the older one. See
`tests/running_list_ui_test.js` and the console browser suite's `--running-only`
lane.

## A session in a window of its own

A session tab can move to a window of its own. `POPOUT` (`popoutTarget`,
`?popout=s:<bid>:<sid>` on the console's own path, so the storage namespace is
shared) marks the page and sets `html.popout`. In a full console,
`sessionContextMenu`'s first row on a tab (`options.tab`, never a sidebar row)
is Move to new window, then a separator: `moveSessionToWindow` opens
`popoutUrl(tab id)` named `puppy:<LS_NS>:<tab id>` (one window per session;
moving it again reloads that window) with `popup=yes`, width, height, left and
top from the pane's box and the window's frame, and
`toolbar=no,location=no,menubar=no,status=no` for engines older than the token,
then `closeTab`s it; a blocked or refused pop-up is one `bad` toast and the tab
stays.

A browser set to put new windows in tabs makes a tab anyway:
`popoutOpenedAsTab()` (the window's own `toolbar.visible` true while it has an
opener, only under `precisePointer()`, since a touch screen cannot drag a tab
out) makes the window's start one `warn` toast naming the drag out of the tab
bar. The two windows are independent consoles by design: the same session may be
open in both, and nothing coordinates them. In a session's window, `enterApp`
builds the one tab instead of `loadTabs` (a task's number re-opens its Main's
window on that task), `saveTabs` never writes, `navigation.start` and
`navigationApply` take only routes naming its own tab, its bar has no burger
or + and its tab no drag, `openSessionTab` refuses other sessions, the menu
drops Move to new window and Terminal on…, Workspace details drops Terminal,
closing its last tab calls `window.close()` (an empty hint says "No session in
this window" where the browser refuses), the theme follows the `storage` event,
and CSS hides the sidebar, its backdrop and the drawer edge.

What it cannot show goes to `openingConsole()` - the opener, same origin and
mount, `consoleWindowKind() === "console"` - called directly:
`showSessionInConsole` for references to other sessions (else a new console tab
at `#session=`), and the three `handle*Activity` for its own session's and
tasks' screens (`popoutOwns`), which that console's dedupe already covers for
local sessions. It keeps the console's usual page title. See
`tests/popout_ui_test.js`, the session-window case in `tests/auth_ui_test.js`
and the console browser suite's `--popout-only` lane.
