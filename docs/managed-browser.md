# Managed browsers

Headless Chromium instances owned by a node, and the tools an agent drives them
with. Measurements are in [embedded browser
performance](browser-performance.md).

## The browsers

The managed headless browsers are node-owned: `puppy/browser.py` drives
host-supplied Chromium/Chrome instances (PATH candidates or `PUPPY_BROWSER_BIN`,
major >= 112) exclusively over `--remote-debugging-pipe` on fds 3/4 - never a
DevTools TCP port, never a display server, no new dependencies. Each logical
browser has a random four-character A-Z0-9 ID, isolated profile/process, and
private catalog entry; closed-ID history is retained for 30 days to prevent
immediate reuse - the ID only, never its storage: a closed browser's profile is
discarded as soon as its process is down, and `_discard_closed_storage` sweeps
at startup whatever a crash left behind, so "closed" always means "owns no
storage".

Keep the per-instance fixed argv, `--no-sandbox` exactly when euid is 0, the
own-process-group spawn with INT-then-KILL, pidfile+cmdline stale reclaim scoped
to that instance's profile, and the no-viewer idle stop.

### Viewers

Viewer sockets carry an active/inactive hint: only workspace-visible panes
receive frames, the screencast pauses when none are active, and resume sends a
fresh screenshot without stopping the Browser process. Per-instance `frame_flow`
status is ephemeral instrumentation for received/captured/actually-forwarded
frames and surface/decode/inactive/backpressure drops; preserve it before
changing ACK pacing, quality, or frame rate.

Each viewer gets frames no faster than its link carries them (`_Pace`), because
a socket accepts megabytes long before they arrive and a slow link would show
the page seconds late. The node sends `{type:"frame_mark", id}` ahead of every
frame; the console returns the mark at once and answers the frame behind it with
`{type:"frame_ack", id}` as it arrives, before drawing it. The mark's answer is
the round trip, the time from it to the frame's the link's rate (the median of
`PACE_RATES` frames, so one freak reading changes nothing), and the next frame
leaves `PACE_SLACK` more than a round trip before the last one is due. Until
then the newest frame waits in `_Viewer.frame`, so the final state always
arrives; small messages never wait. On a busy link a mark queues behind the
frame before it, so every `PACE_TRIP_EVERY` seconds what is under way is let
through first and the round trip taken on a free link - without that the
estimate, and the delay with it, creeps up.

The marks are additive: a console that answers none is sent every frame as
before, a node that sends none is answered nothing, and a relaying controller
passes both ways unread. Chromium's own `Page.screencastFrameAck` still leaves
at once: holding it back can lose the page's last frame. The viewer socket and
its relay do not deflate; other channels do. `tests/browser_link_test.py`
measures the delay over emulated links
([browser performance](browser-performance.md)).

Chromium refuses `Page.startScreencast` ("Not attached to an active page")
while it exchanges one page for the next. `_resume_screencast` then has the
recovery task ask again; that task counts a stream as recovered only once it has
started, never because a single screenshot worked, which would leave a still
picture.

### Mouse input

A mouse press is the page's until it is released (`BrowserView.wireMouse`): to
Chromium a `mouseMoved` without a `button` is hovering whatever came before it,
so every move names the held button and carries the `buttons` mask (DOM and
DevTools count alike; `_dispatch_mouse` forwards a whole 0-31 mask, an older
node's `button` alone still drags). The STAGE captures the pointer, never the
screen: every frame `replaceWith`s the `<img>` and a capture dies with its
element.

While pressed the cursor logic stands down and the stage wears the screen's
cursor; a release the stage never saw is made good on the next move, and a press
begun outside stays a hover. A native drag of a link or image starts and ends in
headless Chromium without wedging input (probed). See
`tests/browser_input_ui_test.js` and the console suite's `--browser-drag-only`
lane, whose real drags are the only thing that sees the frame swap.

### Page size

The page's CSS viewport follows the latest viewer's pane (`{type:"viewport",
width, height}`, `pane_size`) until an agent holds it (`resize`, `held_view`:
`{width, height, phone}`). A held page ignores pane changes, which are kept for
the way back, and every attached page - a popup, a switched page - gets the held
view as well. It lasts until `resize` is called without a size, a viewer sends
`{type:"viewport_follow"}`, or the browser process ends; it is never persisted.
`_change_viewport` is the one place that changes either.

`frame_meta` carries the additive `held` (`"size"` or `"phone"`) while a view is
held. The console then shows the `.br-held` pill, whose **Fit to tab** sends the
pane's size and `viewport_follow`. It is last in the strip, where it moves
nothing, and right after the identity pill on a phone, where the end of the strip
is out of sight.

A phone's screen is three overrides on the attached session, told once per
session (`phone_session`) and undone together: `mobile` device metrics with a
matching `screenOrientation`, touch emulation, and a phone's user agent with
client hints that say mobile. The device scale stays 1, so a picture's pixels are
the screen's. Probed on Chromium 159:

- Media queries, `maxTouchPoints` and `navigator` change at once; request headers
  and `ontouchstart in window` with the next document. The result of `resize`
  therefore says to reload an open page; it never reloads by itself, which could
  lose a form.
- `Emulation.setEmitTouchEventsForMouse` leaves `Input.dispatchMouseEvent`
  without an answer. Touch is sent with `Input.dispatchTouchEvent` instead:
  `_agent_tap` for an agent's left click, `_dispatch_finger` for the viewer's
  left button. Chromium takes one touch at a time, so a new one cancels a finger
  that was never lifted. Other buttons and the wheel stay the mouse's.
- A page without a phone's `viewport` meta is laid out 980 px wide and shown
  smaller. Chromium takes input, and reports element boxes, in the page's own
  pixels: a position read off a picture is divided by the scale (`page_scale`,
  from the frames' `pageScaleFactor`; an agent's action asks
  `Page.getLayoutMetrics`), a position from a ref is not.
- A page wider than the screen moves the visual viewport before the document, so
  the scroll state adds `visualViewport`'s offset.

The console suite's `--browser-size-only` lane holds this against a real page.

### Appearance and settings

A fresh instance paints an identifying "ready" card into its launch tab with
`Page.setDocumentContent`, so the URL stays `about:blank` and no history entry
or network request is created; it is cosmetic and never fails a launch.
`browser.color_scheme` is per-node config: viewers push the WebUI theme over the
browser socket they already hold, and every attached page emulates that
`prefers-color-scheme` (never Chromium's force-dark filter), so pages and the
ready card match the user's theme even when the agent opened the browser with
nobody watching.

An unrecognised value must read as dark, never as an error. `browser.enabled` is
per-node config whose enable POST is gated on the availability probe. Software
WebGL is a separate, default-off opt-in: the optional meta row
`browser.software_webgl` holds exactly JSON true. Settings uses POST
`/api/browser/software-webgl` and the existing status stream on capable nodes.
Only newly launched Chromium processes receive `--enable-unsafe-swiftshader`
while it is on. The real console suite's `--browser-webgl-only` lane checks
WebGL 1 and 2 pixel readback.

### Routes and navigation

Instance create/delete and ID-scoped screencast+input routes are registered in
`register_execution_api` behind additive `browser`/`browser-instances`
capabilities. Viewers always use an identified instance. A controller reaches
remote browsers through the ordinary proxy and Chromium never binds a socket.
Viewer navigation (address bar, back/forward, reload) must never await a commit
inside the websocket read loop: it runs as a bounded background task while
main-frame lifecycle events drive the additive `loading` status flag, and a
transient failure answers as a non-terminal error (a toast), never a dead view.

### Shared sign-ins

`browser.shared_storage` is per-node config (additive `browser-shared-storage`
capability, POST `/api/browser/shared-storage`): when on,
`puppy/browser_store.py` three-way merges every browser's cookies against one
private trunk at `data/browser/shared/` (per-browser baselines; local edits win
conflicts; deletions propagate; partitioned cookies are never exported) and
best-effort captures page localStorage, re-seeding it only into documents that
lack the key.

Sync stays event-debounced and bounded, never in a viewer or agent hot path, and
turning the toggle off keeps the store file for a later re-enable.
`data/browser/` (profiles, HOME, downloads, logs, ID history, the shared sign-in
store) is deliberately outside snapshot coverage, like the engines' native
credential/session stores.

## Agent access

Agent browser access lives in `puppy/browser_agent.py`: each enabled engine turn
receives the same stdio MCP server and its hidden server instructions, backed by
a mode-0600, same-uid Unix socket into the running node. Keep that bridge
turn-bound, high-level (never raw CDP), optional when Browser is off, and
non-persistent. The node keeps a session's default browser binding across turns
and restarts; explicit IDs select existing browsers, explicit `new_browser`
calls allocate another clean instance, and a closed default is replaced on the
next unqualified call.

`close_browser` closes a browser an agent opened (`BrowserRegistry.agent_close`):
the chat's current one, or a named one no other chat is linked to. One with the
origin `user` is refused, whichever chat it is linked to, because its pages and
sign-ins are the user's. It waits for a call still working in that browser,
never opens or links one in order to close it, and announces no tab. The user's
tab stays and says "Closed by the agent".

MCP initialization must not affect the UI; each browser first used in a turn
broadcasts one ephemeral identified `browser_activity` event so the controller
inserts its tab beside the chat without taking focus. One oversized NUL-framed
CDP message fails only its own pending call and never tears down the pipe.

A snapshot reads the accessibility tree a node's children at a time (`_AxTree`)
under one time/node budget, with a bounded full-tree fallback for older
Chromium. A plain or scoped one walks the page in its order and reads only as
far as it shows, asking for the next `AX_CHILD_BATCH` nodes together; a `query`
reads level by level to the node cap (`_agent_ax_spread`, `AX_SEARCH_BATCH`) and
matches whole names, also past the 300 characters a line shows. The children of
a StaticText are the lines it was laid out in: they repeat it and are never
asked for. `_call_each` writes a batch at once under one deadline. The
`Accessibility` domain is on only while a snapshot reads
(`_agent_snapshot`): left on, Chromium updates the tree with every change and a
busy page paints a third fewer frames. Refs are DOM node ids and outlive it.

What an agent waits for is looked at again as soon as the document loads or the
page's address or title changes (`_agent_wake`), with a look every 100 ms for
what no event tells. The 350 ms look after a click or key that opened nothing is
deliberate: it lets the result say what the page did.

Closing waits for the browser's process and then its helpers to be gone
(`_reap_group`), not for a fixed time, before the profile is removed.

Directly verifiable actions avoid the generic navigation grace, scroll reads its
actual position, and page text is inspected only for explicit text conditions.
One `scroll` is one wheel event of up to `MAX_AGENT_SCROLL` (1,000,000) of the
page's own pixels, which Chromium moves in one step at any scale, a phone's
shrunk page included; a page that ends sooner is reported as moved less than
asked.

### What the tools promise

An element's ref is its own for as long as its DOCUMENT stands -
`agent_refs`/`agent_ref_ids` keyed by the main frame's `loaderId` from
`Page.frameNavigated` (`agent_document`, `_agent_current_refs`,
`_agent_ref_for`, a ref assigned only once it is shown, `MAX_AGENT_REFS`) - so a
later, a queried or a scoped snapshot, a new title, a URL change within the
document and a history step within it keep every ref, while a new document, a
reload, an attach or a page switch starts at b1 again; never clear refs on a URL
or title change.

An action's own `wait_for` that runs out is its outcome (`WaitTimeout`,
`_agent_awaited`: "Not observed: … (the input itself was sent)"), never the
action's failure, and a navigation's load that runs late says it may still be
loading; the standalone `wait_for` tool still answers a timeout as an error.
Text waits fold case and runs of spacing in the page's own script;
`_agent_wait_spec` refuses a key it does not know (`_WAIT_KEYS`) by name.

`press` types a printable key's character (`_agent_key_text`: shifted a capital,
with Alt, Control or Meta a shortcut that types nothing, `Space` by name) with
its physical `code` (`_agent_key_code`). Every action takes `include_screenshot`
beside `include_snapshot` (`_agent_extras`). The page's state before an action
is a reference only (`_agent_before`: `BEFORE_STATE_TIMEOUT` 1.5 s, else the
identity the node holds; identity reads `IDENTITY_TIMEOUT` 2 s; a wait's reads
never outlast its deadline), so a busy page costs no ten seconds.

`resize` answers with the viewport as a snapshot names it
(`_agent_viewport_text`): its size, that it is held or a phone's screen, and
where a held page is wider than the screen, how wide it is and whether it is
shrunk to fit or scrolls sideways. In phone mode a left `click` says it was a
tap.

A `Page.navigate` without a `loaderId` is within the current document and
answers at once. Downloads are reported as events (`Browser.setDownloadBehavior`
with `eventsEnabled`, retried without it, `_agent_download_began`/`_moved`,
`MAX_AGENT_DOWNLOADS`): `net::ERR_ABORTED` with a download begun within
`DOWNLOAD_NOTICE_MS` is the navigation's result ("started a download instead of
opening a page"), and any action names a download it started.

The tool list is kept small (19 KB): the actions' `wait_for` names its keys and
points at the `wait_for` tool instead of repeating their schema, `browser_id` is
one short line, and annotations leave MCP's defaults unsaid.
