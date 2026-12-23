# VNC connections

Puppy is the VNC client. `puppy/vnc.py` dials a remote RFB server over an
ordinary TCP socket, decodes its framebuffer on the backend, and sends each
console viewer only the rectangles that changed. Nothing is installed, spawned
or proxied: the whole client is `asyncio`, `zlib` and a small DES for RFB's
legacy challenge.

The same surface also dials Windows Remote Desktop: an RDP connection is an
instance of this one with another wire beneath it, sharing the IDs, the
catalog, the viewer protocol below, the pane and the agent's tools. See
[Remote Desktop connections](rdp.md). Every catalog entry and status payload
names its `protocol`, `vnc` or `rdp`.

## What is spoken

| Layer | Supported |
| --- | --- |
| Protocol | RFB 3.3, 3.7, 3.8 (the client offers the highest the server names) |
| Security | `None` (1) and `VNC Authentication` (2) |
| Pixel format | client-imposed: 32 bpp, depth 24, little-endian, true colour, red/green/blue shifted 0/8/16 |
| Encodings | ZRLE (16), Hextile (5), Zlib (6), RRE (2), CopyRect (1), Raw (0) |
| Pseudo-encodings | DesktopSize (-223), LastRect (-224), Extended Clipboard (0xC0A1E5CE) |
| Input | `PointerEvent`, `KeyEvent` |
| Clipboard | `ServerCutText`, `ClientCutText`: Latin-1 text, or the extended form's UTF-8 text |

The encoding list is sent in that preference order. Tight is deliberately not
offered: its JPEG sub-encoding would need an image decoder, and ZRLE is
supported by every server that supports Tight. Cursor pseudo-encodings are not
requested either, so the server keeps compositing the pointer into the screen
and the picture stays complete.

The pixel format is chosen so a decoded pixel is *already* what a browser
canvas wants: little-endian 32-bit true colour shifted 0/8/16 puts R, G, B and
one pad byte in memory in that order. Only the pad byte is forced opaque, and
ZRLE's three-byte CPIXELs are widened in four C-level passes rather than per
pixel. Packed palettes are expanded through a 256-entry table built by
doubling, so a whole tile costs one `join` over its packed bytes.

A server sends the areas it believes changed, and some send whole windows again
and again exactly as they were. So every painted rectangle is first compared
with the framebuffer (`_apply`): whole rows at a time, then the rows that differ
in cells of 16 pixels, all C-level. Only what differs is a change: viewers are
sent that part of the rectangle, or nothing, and a waiting agent counts that
part. Comparing one 1920x1200 repaint takes about 5 ms when nothing changed and
up to 30 ms when text changed all over it, beside 50 to 80 ms of decoding.

## Viewer protocol

`GET /api/ws/vnc/{id}` carries JSON status in both directions and binary
damage rectangles from the node. Every binary frame starts with a 10-byte
little-endian header:

| Offset | Field |
| --- | --- |
| 0 | kind: 1 = pixels, 2 = copy |
| 1 | reserved, 0 |
| 2, 4 | destination x, y |
| 6, 8 | width, height |

A `pixels` frame is followed by `width × height × 4` RGBA bytes, which the
console wraps in an `ImageData` and paints with `putImageData` - no copy, no
codec, no decompressor in the page. A `copy` frame carries only a source x/y
and is painted with a canvas-to-canvas `drawImage`, so a window drag costs no
pixels at all. aiohttp's permessage-deflate compresses both, and large frames
are deflated in a worker thread rather than on the event loop.

Node to viewer, as JSON: `status` (the full instance payload), `size` after a
desktop resize, `gone` when the remote session ends, and `error`. Viewer to
node: `viewer_active`, `pointer`, `wheel`, `key`, `text`, `cad`, `refresh` and
`release_keys`. Pointer coordinates are normalized to 0..1 so the console never
has to know the framebuffer's size; the node maps them onto the pixel grid and
clamps them.

Active viewers also receive an additive `throughput` JSON message with
`bytes_per_second`, sampled about once a second using a monotonic clock.
This counts incoming RFB bytes read from the server before decompression,
including RFB headers but excluding TCP/IP overhead and the separate viewer
WebSocket traffic. The sender reports zero during quiet intervals, resets its
baseline on resume or redial, and sends no periodic samples to inactive viewers.
The console displays this rate in a pill beside dimensions and FPS, using
B/s, KiB/s, MiB/s or GiB/s. Each pill stays hidden until its readings are
available, and hides again when the viewer is hidden or disconnected. Valid
zero readings remain visible. Older backends that do not send the additive
message leave the throughput pill hidden.

Nobody watching means nobody paying. With every viewer inactive - a hidden
pane, a backgrounded window, or no viewer at all - and no agent tool call in the
last two minutes (`AGENT_ATTENTION`, the same rule as RDP's Suppress Output),
the node stops issuing `FramebufferUpdateRequest`s entirely, so an unwatched
connection costs one idle socket. A viewer that returns is settled with the whole screen in bands, and so
is one whose backlog had to be dropped. A refresh freezes one complete picture
and the socket writer sends its bands progressively, outside the 8 MiB delta
queue budget. Later deltas follow the frozen picture. Overflow discards pending
pixels and wakes the writer to take a fresh picture after the in-flight send
drains, even if the server sends no further damage. Resize and viewer inactivity
also discard pending pixels so an older picture cannot overwrite the new one.

## Lifecycle

Instances are node-owned and in-memory, with a random four-character A-Z0-9 ID
like browsers and terminals. `GET`/`POST /api/vnc/instances`,
`DELETE /api/vnc/instances/{id}` and the viewer socket are registered in
`register_execution_api`, so the full console and the headless backend serve
them identically, behind the additive `vnc` and `vnc-instances` capabilities.
The catalog rides the node state stream as the `vnc_instances` topic.

With the additive `vnc-connect-cancel` capability, the create POST accepts an
optional `request_id` (16–80 ASCII letters, digits, underscores or hyphens).
`DELETE /api/vnc/connect/{request_id}` cancels that attempt during TCP dial or
handshake and closes any connection whose successful reply raced cancellation.
It also records cancellation arriving before the POST, so request ordering
cannot start a dial the user already cancelled. IDs are single-use within the
retention window; retries use a fresh ID. Records are memory-only, contain no
passwords, and expire 120 seconds after completion (pruned on new requests),
with a cap of 512 records; pending attempts are never evicted. Repeated DELETEs
are harmless. Both runtimes authenticate the route through the execution API.

New VNC connection also lists the connections the chosen backend already
holds - its catalog, then one fresh `GET /api/vnc/instances` - and a click on
one opens its tab without dialling anything, so a screen an agent connected
while no console watched, or one opened from another machine, can be shown
here (the same list Puppy's New browser and New terminal dialogs keep for
their kinds).

The connection modal keeps Cancel enabled; its close hook also handles Escape
and the backdrop. Dismissed attempts cannot open tabs or show success notices.
Older backends use the existing create route, with a successful late reply
reclaimed through instance DELETE. Failed or timed-out creates also request
cancellation on capable nodes. The console allows 45 seconds for the create
request, covering the 15-second dial and 20-second handshake bounds.

A connection's password is held only by the process that dialled the server and
only while the instance exists. The VNC client never persists it or returns it
through a route. A password included in an agent prompt or tool call can still
be retained in the conversation and its backups. To keep it out of the
transcript, connect through the VNC tab's dialog and give the agent only the
connection's four-character ID.

The `vnc.idle_timeout` setting (Settings → Timeouts) drops an unwatched
connection but keeps its identity, so reopening the tab dials the same server
again. Closing the tab closes the connection. A dropped socket, a refused
handshake and a malformed update all end that one connection with a reason the
pane shows; nothing else on the node is affected, and a VNC connection never
blocks a turn, a backup or a node upgrade.

Disconnect invalidates queued damage and cached full-screen snapshots before
the `gone` notice. A disconnected instance never settles a viewer from its
cached framebuffer. The console likewise ignores damage until a successful
`status` says the server is connected, so bytes already in flight cannot erase
the reason or restore a Connected pill. The first disconnect paints the
Disconnected pill immediately. A `gone` closes that viewer socket; automatic
redials retain their budget until an RFB connection succeeds, rather than
resetting it whenever the viewer WebSocket opens.

## Agent tools

The same connection is what an engine turn works with. `puppy/vnc_agent.py` is
the turn-bound stdio MCP bridge every driver receives, behind a mode-0600,
same-uid Unix socket into the running node: `screens`, `connect`, `screenshot`,
`move`, `click`, `drag`, `scroll`, `type`, `press`, `read_clipboard`,
`set_clipboard`, `batch`, `wait` and `disconnect`.
Nothing in it speaks RFB - each tool is one high-level action on a connection
the node already owns, so there is no second path to the server.

An agent has no viewer, so for two minutes after each of its calls the picture
keeps coming as if one watched, and between its calls the framebuffer stays the
screen as it is. `sync()` issues one request by hand and waits for the answer;
a server that sends nothing means the framebuffer is already current. Every
applied update is logged with when it came, the rectangles it painted and the
boxes and cells that really changed (the last 256 updates, up to 16 boxes each,
else their bounding box), so `watch()` can wait on one region of the screen and
pass over a clock on another monitor. Its `stable` mode returns once the region
has been unchanged for the quiet interval - silence proves that only once a
whole interval has passed with no answer, so a budget shorter than the interval
is never called stable - and its `change` mode first waits for the region to
change and then for quiet. A change small enough and close enough to where the
pointer was or went (64 pixels) does not count as that change: the server draws
the pointer into the picture, since Puppy never asks for the cursor as a
separate shape. A log that has lost track counts as the whole region changing.

A busy screen must not use up every wait's whole budget, so three things do not
hold up the quiet:

- An area painted again as it was. In `change` mode such paint followed by none
  at all still ends the wait, as the only reaction there is, and the text says
  `Nothing changed: it was painted again as it was, then quiet for 300 ms`.
- A blinking text cursor: a spot of at most 64 pixels a side that turns back
  into exactly the pixels it had 0.2 to 1.5 seconds before (`_note_spot`). A
  spinner or a counter never does, and keeps counting as movement.
- For an action's `change` wait only, what was already moving before the action
  (`moving()`): the cells, and those beside them, that changed both in the last
  2 seconds and in the 2.5 before, leaving out the second after each of the
  agent's inputs. A video or a clock is passed over, and motion the action
  started - a spinner, a page loading - is waited out. The text names what was
  passed over: `Changed: 200x100 at 40,60, then quiet for 300 ms (460 ms in
  all), but for what was already moving: 320x240 at 900,500.` Where nothing else
  changes the wait runs its whole budget and says so. `stable`, `screenshot`
  and `wait` stay strict, since the end of such motion may be what they are
  for.

None of these makes a wait longer than counting every painted rectangle would.
A wait that runs out says where the region changed and, when only a small part
of that still moves, `lately only 64x64 at 900,10`, so the next one can watch
the rest.

Every action - `move`, `click`, `drag`, `scroll`, `type`, `press`, `batch` -
and `wait` takes a `screenshot` option, `{}` for its defaults, so one call acts and shows
the result. The picture shows the region of the last picture this chat
received of the screen (or the one passed, `{}` being the whole screen), and
the action's wait watches that region: by default for a change caused after
the action - updates that had stopped coming are caught up with first, so a
change made while nobody watched is not taken for the action's - then for
`settle_ms` (300) of quiet, within `timeout_ms` (2000). The text says what
changed and where (`Changed: 10x10 at 150,80`) or that nothing changed beyond
the pointer, which is a cheap sign the action missed. `screenshot` and `wait`
take `until: change` as well, meaning a change since the chat's last picture.
A picture identical to the last one this turn received of the same region and
scale is answered with a short note instead, unless `force` is set.

An argument a tool does not take is refused by name with the list of those it
does, never silently dropped; the names agents were seen writing for real
ones (`amount` and `notches` for scroll's `clicks`, `clicks` for click's
`count`, `from_x`/`from_y` for drag's start, `vnc_id` for `screen_id`,
`quiet_ms` and `settle_ms` for each other, wait's old `until_stable`) are
taken as what they meant. `press` takes a shortcut written as one key
(`Control+Alt+Delete`, `Ctrl++`), the punctuation keys by name (`minus`,
`plus`, `comma`, `slash`, ...) and the keypad (`Numpad0`-`Numpad9`,
`NumpadAdd`, `NumpadEnter`, ...; RDP sends the keypad's own scan codes).

`batch` sends a short run of input in one call with no picture between its
steps - click a field, type, Tab, type, Enter - for where the agent already
knows where each step lands. It takes `actions`, at most `BATCH_ACTIONS` (10)
objects each naming its `action` (`move`, `click`, `drag`, `scroll`, `type`,
`press`, `wait`, or `pause` with `ms`) beside that tool's own arguments and
aliases; drags, pauses and waits (their `timeout_ms`) together take at most
`BATCH_TIME_MS` (30 s). Every step is
checked before the first is sent - its arguments, its point on the screen,
its key, button, direction and counts (`_batch_steps`, `_check_input`) - so a
refused batch sends nothing; a step that fails once sending began says which
steps were sent. The text numbers what each step did, and the batch's
`screenshot` waits for the change the whole run caused. Its quiet counts from
the last input, so a pause that ends the batch is not waited out twice.

A batch's `wait` stands where a menu, a dialog or a page has to be there before
the next step. It watches a `region` (default: the one the picture shows) until
it has changed since the step before the wait and then stayed quiet for
`quiet_ms` (500), within `timeout_ms` (5000); `until: stable` waits for quiet
alone. What comes next was meant for what the wait was for, so a wait that runs
out ends the batch: nothing after it is sent, the text says so
(`That wait ran out, so steps 3-5 were not sent.`), and a picture asked for is
taken at once. The batch ends the same way when the screen has changed size and a
later step names a place on it, and when its turn has ended meanwhile.

Going on too early means typing blind, so a batch's wait is stricter than an
action's picture about what counts as a change:

- An area painted again as it was does not (`must_change`), however long nothing
  follows.
- What the screen still draws from before the step does not. The step a wait
  looks to is the last before it that clicks, drags, scrolls, types or presses
  (`_batch_causes`). Before a click, drag or scroll the pointer is moved there
  first; then the text typed earlier, the pointer's old place and what lights up
  under it may finish drawing (`BATCH_ECHO_MS`: 100 ms of quiet, 400 ms at most),
  and only what changes after that counts.
- What was already moving before the step does not, as for an action's picture.

A wait that comes before any input looks for a change since the chat's last
picture, like the `wait` tool. A picture after a batch that ends with a wait is
taken without another one, or after `settle_ms` of quiet where that is given. The
picture's own wait is cut so that the whole call ends within `BATCH_CALL_MS`
(50 s), before any engine gives it up.

`read_clipboard` and `set_clipboard` carry text between the agent and the remote
machine exactly and in full, where a picture shows only what is in sight and
typing lets an editor indent or complete along the way: Control+C there and
read, or set and Control+V there. A result holds 20,000 characters and names the
`offset` to go on from; `set_clipboard` takes up to 32,768. The text says when
the clipboard was copied there, and when that was before the agent's last input:
the copy that input should have caused has then not arrived within 1.5 seconds
(`REACTION`). What the clipboard holds is data from that machine, like its
screen. See [The clipboard](#the-clipboard).

The pointer tools and `batch` take `coordinates`: `screen` (the default) for
remote screen pixels, or `image` for a position measured in the last picture
this chat received of the screen. Each capture keeps, beside its region, its
reduction factor, its size and the screen's (`agent_views`), and `_on_screen`
turns a picture's pixel into the middle of the screen pixels it stands for
(`left + x * step + step // 2`, held inside the region), refusing a point
outside the picture or a picture of a screen whose size has since changed.
The action's text names both: `Left click at 101,81 (50,40 in your picture).`

A screenshot is a PNG built from the framebuffer with `zlib` and nothing else.
The rows are strided out as whole 32-bit pixels through one `memoryview` cast
and their pad byte is dropped in a single C-level pass - on the event loop,
between two updates, because the reader paints into that same buffer and a
worker reading it meanwhile could mix two frames - and only the deflate of
that copy runs in the `jobs` pool: no image library, and no per-pixel Python,
exactly like the decoders. A region larger than `max_dimension` (1920 by
default, so 1080p is 1:1) or than what the engine's model reads at its own size
is reduced by a whole factor (`_picture_step`), because a picture the model's
API shrinks on the way in would make the stated scale wrong. Each driver names
those limits as `Driver.picture_limits`, (longest side, pixels, shortest side
or 0), and puts them in every bridge's environment as `PUPPY_IMAGE_LIMITS`;
the bridge passes them with each request as `pictures` and the node checks
their bounds, using the defaults for anything else:

- Claude (and the default): 2000 pixels a side and 3.75 MP - Claude reads up
  to 2576 pixels, but once a conversation holds more than twenty images every
  side must fit 2000 and the area 3.75 MP.
- Codex: 6000 pixels a side and 10.24 MP, its models' original detail, which
  the picture asks for itself: `PUPPY_IMAGE_DETAIL=original` puts
  `_meta: {"codex/imageDetail": "original"}` on every image block
  (`bridge_calls.image_block`; probed on 0.172.0, a 2400x1300 screenshot
  reached the model unscaled).
- OpenCode: a picture's fate is its provider's. An `anthropic/` model reads
  Claude's sizes; any other, and the default whose provider is not known, gets
  2000 pixels, 3.75 MP and a shorter side of at most 768 - OpenAI's models
  shrink a picture to 2048 and then to 768 on its shorter side unless asked
  otherwise, and OpenCode asks nothing.

The result states the screen size, the image size and the factor, because
every coordinate an action takes is a remote screen pixel unless it says
`coordinates: image`.

The chat box inserts `@VNC A8AR` for an open connection and
`@VNC host:port password` for one to dial (`@RDP` likewise, with a user name
before the password); `vnc_agent.TOOL_INSTRUCTIONS` and `modalVncShortcut` in
`app.js` are the two halves of that wording and must stay in lockstep. Every
tool addresses a connection of either kind by its `screen_id`. Each screen first touched in a turn broadcasts one ephemeral
`vnc_activity` event, so its tab appears beside the chat without taking focus,
and the node remembers which screen a session's tools mean until it is closed.
The catalog names that session as each connection's additive `session_id` (the
session whose agent last chose the screen, `null` before any has), so that
chat's head shows a `VNC <ID>` (or `RDP <ID>`) chip for it like a browser's or a terminal's,
in every console, with a tab there or without.
The editable policy sent with every turn is Settings → System prompt → Remote
screen guidance (`system_prompt.vnc`).

## The clipboard

A server tells its clients what is copied on its machine, and takes their text,
in one of two ways. `puppy/vnc_clipboard.py` speaks both, and which one a server
knows shows in its answer to the Extended Clipboard pseudo-encoding.

- **The older form**, which every server may use: the whole text, sent the
  moment something is copied. RFB calls it Latin-1. Puppy reads it as UTF-8
  where it is that, since servers are seen to send it, and otherwise as
  Windows-1252, the Latin-1 superset Windows servers use. Text the other way is
  Latin-1, and characters outside it are refused by name, never replaced: the
  agent types such text instead.
- **The extended form**: UTF-8 text with CRLF line ends, deflated for each
  message. A server mostly announces that it has text, and Puppy asks for it
  only when an agent reads. An agent's text goes at once where the server takes
  that much unasked; otherwise Puppy announces it and hands it over when the
  server asks, which is when somebody pastes there. A server that said nothing
  yet is asked once, for a second, whether it has any. Formatted text, pictures
  and files are never asked for or offered.

What is copied there is the server's to share. Some send nothing until something
is copied after the connection, some wait several seconds after it, some have
the clipboard switched off, and none confirms text it was given, so the tools
say what is known and never guess: `unknown` until the server has said anything,
no text for an empty clipboard, a picture or files, and more than 1 MiB
(`MAX_BYTES`) is read off the wire and reported as too long. An extended message
that makes no sense is passed over and the connection goes on, since its frame
was read whole.

The text lives in memory with its connection and goes with it. It reaches no
viewer, route, log or disk; what an agent reads or sets is in its conversation,
like anything else it does. The console's pane neither shows nor syncs the
clipboard. A view-only connection may be read and never set, and a Remote Desktop
connection carries no clipboard: both tools say so there.

## Refusals

Validation refuses rather than corrects: an unreachable host, a wrong password,
a server that requires a security type Puppy does not implement, a screen size
outside 1..8192, a rectangle outside the screen, a copy from outside the
screen, an encoding that was never requested, an invalid ZRLE tile, and an
unknown server message all end the connection with a named reason. The console
says so in the pane itself, with the reason and a Reconnect button, rather than
as a toast: a screen that is switched off would otherwise repeat one for every
redial. Automatic redials back off and stop after five, and reopening the tab or
pressing Reconnect starts that budget again.

An agent tool refuses the same way: an argument the tool does not take, an
unknown key, a button that is not left/middle/right, a coordinate that is not
a number, a view-only connection asked for input or given clipboard text, text
the server's clipboard cannot hold, or an unbound session asking
for a screen it never named are all answered with what was wrong and what can
be named instead.

## Implementation notes

The VNC client is Puppy itself: `puppy/vnc.py` dials a remote RFB server over a
plain TCP socket and decodes its framebuffer on the node. No viewer, proxy,
gateway, image library or DES package may be introduced - it is asyncio, zlib
and the small in-module DES the RFB challenge needs. Instances are in-memory and
node-owned with a random four-character A-Z0-9 ID; the list/create/delete routes
and the ID-scoped viewer WebSocket are registered in `register_execution_api`
behind the additive `vnc`/`vnc-instances` capabilities, and the catalog rides
the state stream as `vnc_instances`.

### The wire in code

Contracts are pinned by the RFB specification and exercised against the stub
server in `tests/vnc_test.py`: RFB 3.3/3.7/3.8, security types None and VNC
Authentication, and the ZRLE, Hextile, Zlib, RRE, CopyRect and Raw encodings
plus DesktopSize, LastRect and the clipboard in both forms. Never offer Tight (its JPEG sub-encoding would
need an image decoder) or a cursor pseudo-encoding (the server must keep
compositing the pointer, so the framebuffer stays complete).

The client imposes the pixel format that makes a decoded pixel already RGBA - 32
bpp, depth 24, little-endian, true colour, shifts 0/8/16 - and every decoder
must stay free of per-pixel Python: whole runs, rows and tiles through C-level
bytes operations, packed palettes through the doubling-built 256-entry table,
and one buffered reader that pulls in chunks and serves synchronous slices with
exact sizes (a larger `need` would block on bytes the server will not send until
the next request).

### Viewers

Viewers receive damage rectangles, not frames - the part of each painted
rectangle that differs, and nothing for one that does not: a 10-byte
little-endian header plus raw RGBA for `pixels`, plus a source x/y and no
payload for `copy`, so the console paints with `putImageData` and `drawImage`
and never runs a codec or a decompressor. Deltas cannot be collapsed like a
screencast, so an overloaded viewer's backlog is dropped and settled with one
full frame once its socket drains. With no active viewer and no agent call in
the last `AGENT_ATTENTION` (120 s, RDP's Suppress Output rule too) the
update-request loop stops entirely.

`vnc.idle_timeout` drops an unwatched connection but keeps its identity so
reattaching redials; closing the tab closes it. A password lives only in the
dialling process - never persisted, never returned by a route, never in a
backup. A VNC connection is a view onto another machine, so it must never block
a turn, a backup or a node upgrade.

### The pane

The console's `VncView` is a host for the managed browser's own surfaces
(`br-bar`, `br-meta`, `br-ident`, `br-stats`, `br-stage`, `br-screen`,
`br-type`, `term-dead`): add what a remote screen genuinely has that a browser
does not, never a second styling of the same thing. A connection problem belongs
in that pane, with its reason and a Reconnect button, never in a toast a redial
would repeat; automatic redials back off and stop after `VNC_REDIALS`, and
returning to the tab or pressing Reconnect restores that budget.

### Agent access

Agent access to those screens is `puppy/vnc_agent.py`: the same turn-bound stdio
MCP shape as the browser and terminal bridges (mode-0600 same-uid socket,
`tool_turn_active`, one ephemeral `vnc_activity` per screen so its tab appears
beside the chat), offering `screens`, `connect`, `screenshot`, `move`, `click`,
`drag`, `scroll`, `type`, `press`, `read_clipboard`, `set_clipboard`, `batch`,
`wait` and `disconnect`. It adds no
protocol: every tool is one high-level action on a connection the node already
owns.

A turn has no viewer: its calls keep the picture coming for `AGENT_ATTENTION`,
`caught_up` says whether the framebuffer is the screen as it is (`_current()`),
and `sync` turns the loop by hand. Every applied update is `_note_update`'s
`damage_log` entry (what it painted, and the boxes and cells that changed), so
`watch(region, until, quiet, timeout, since, ignore, moving, acted)` waits on
one region - `stable`, or `change` (a change after `since` that is not just the
pointer the server draws near where it was or went, then quiet) - and never
calls a window stable that it could not wait out. Everything that paints goes
through `_apply`, which compares first; nothing may write the framebuffer past
it, or waits and viewers miss the change. Only an action's `change` wait passes
over what was `moving()` before, and no rule may make a wait longer than
counting every painted rectangle would.

Every action and `wait` take a `screenshot` object (`{}` the defaults, `true`
still read as that): the region of the chat's last picture
(`instance.agent_views`), a wait for the action's own change (updates that had
stopped are caught up with first), then `settle_ms`, and the text says what
changed where or that nothing did; a picture identical to the last one this turn
received of that region is a short note unless `force`. Options are checked
before the action is sent, an argument a tool does not take is refused by name
(`_arguments` accepts the aliases listed in `_ALIASES`), and
`press` reads `Control+Alt+Delete`, punctuation names and the keypad
(`agent_shortcut`, `_AGENT_KEYSYMS`, RDP's keypad scan codes).

### The clipboard in code

`vnc_clipboard.RemoteClipboard` holds one connection's clipboard and knows
nothing of the rest: `VncInstance` feeds it whole messages (`_read_cut_text`:
a negative length is the extended form, and more than `MAX_BYTES` is read past
in chunks), gives it `_send_message` and resets it in `_close_socket`. `put`
picks the way: `provide` unasked within the size the server named, else `notify`,
else Latin-1. `look` waits only for what may still be on its way - a copy after
the agent's last input, a `peek`'s answer, text asked for - and `changed_at` is
when it was copied there, not when its text arrived. Inflating stops at
`MAX_BYTES`, whatever a message claims. A wire without a clipboard returns `None`
from `_open_clipboard`, and `_agent_clipboard` refuses by the wire's name.

### Batches and picture coordinates

`batch` is a short run of input with no picture between its steps: `actions`, at
most `BATCH_ACTIONS` (10) objects naming their `action` (an input tool, `wait` or
`pause`) beside that tool's own arguments and aliases, drags, pauses and waits
together at most `BATCH_TIME_MS` (30 s), every step checked (`_batch_steps`,
`_batch_wait`, `_check_input`) before the first is sent and the steps numbered in
the text. `_run_batch` sends them and is the one place that decides whether to go
on: never let it send a step after a wait that was not met or once its turn has
ended, and never let it grow pictures between steps.

The pointer tools and `batch` take `coordinates: image`: a position measured in
the chat's last picture, which `_on_screen` turns into the middle of the screen
pixels it stands for from the capture's region, `step`, image and screen sizes
kept in `agent_views`, refusing a point outside the picture or a screen that
changed size.

### Screenshots

A screenshot is a PNG built from the framebuffer with `zlib` alone -
`agent_rows` strides whole pixels through one `memoryview` cast and drops the
pad byte in one C-level pass ON THE LOOP (the reader paints that buffer; a
worker reading it could mix two frames), and only the deflate of the copy runs
in `jobs` - never an image library and never per-pixel Python. Coordinates are
remote screen pixels unless `coordinates: image` says otherwise, and every
capture states the screen size, the image size and the whole-number reduction
factor, which `_picture_step` takes from what the engine's model reads at its
own size: `Driver.picture_limits` (longest side, pixels, shortest side or 0) in
every bridge's env as `PUPPY_IMAGE_LIMITS`, sent with each request as `pictures`
and bounds-checked by `_picture_limits` (anything else is the default
`AGENT_MAX_DIMENSION` 2000 / `AGENT_IMAGE_PIXELS` 3.75 MP: past twenty images in
a conversation Claude's API holds every picture to those and would shrink a
larger one, making the stated factor wrong).

Codex is 6000 / 10.24 MP, its models' original detail, and `picture_detail`
`original` makes `bridge_calls.image_block` add `_meta: {"codex/imageDetail":
"original"}` to every image (probed on 0.172.0: a 2400x1300 picture reached the
model unscaled); OpenCode's `model_picture_limits` gives an `anthropic/` model
Claude's and every other provider, the default included, 2000 / 3.75 MP / 768 on
the shorter side (OpenAI shrinks to 768 unless asked, and OpenCode asks
nothing).

Never derive these from anything but the driver. The session's selected screen
is in-memory like the instances, an explicit ID always wins, and nothing is ever
dialled that the user did not name. The composer's `@VNC` rows insert `@VNC
<ID>` for an open connection or `@VNC <host[:port]> [password]` for one to dial;
`modalVncShortcut` in `app.js` and the wording in `vnc_agent.TOOL_INSTRUCTIONS`
must stay in lockstep. Its editable policy is `system_prompt.vnc`.
