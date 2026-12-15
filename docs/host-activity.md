# Host activity

The box behind the footer's CPU reading.

## How it works

Host activity is the box the footer's CPU reading opens under the engine stats.
`puppy/host_metrics.py` owns it on every node: one sampler per process keeps the
newest reading plus `HISTORY_SAMPLES` of history in memory (a full runtime also
publishes each sample as the `host_metrics` state event the reading itself
uses), and `GET /api/host/metrics`, registered in `register_execution_api`
behind the additive `host-metrics-v1` capability, serves that history with the
node's cores, load, memory, uptime and the process tree descending from its own
pid.

The tree comes from `/proc` alone - never `ps`, never a new dependency - takes
each process's share from two scans (a recycled pid must match its start time),
and is trimmed rather than dumped: identical childless siblings fold into one
counted row (the per-turn MCP bridges are one family), children are capped per
parent, depth and node count are bounded, and every cut is reported as `more`.
One lock owns the scan and the second-long cache in front of it, so two consoles
share one reading instead of blanking each other's, and only the processes that
survive the trim have their command lines read.

Engine and browser rows are recognised through `drivers.engine_keys()` and
`browser.BINARY_CANDIDATES`, never a hardcoded name.

### Tools in the tree

A managed browser's own process and a terminal's (`Manager.pid`,
`TerminalInstance.pid`) carry the additive `tool`, `{kind: "browser" |
"terminal", id}`. `h_metrics` reads `tool_pids()` on the event loop before the
scan - the registries belong to the loop, and it never creates one - and hands
the scan a plain mapping. The root is never a tool, and a tool's own process
never folds into a counted row: two idle terminals' shells are two terminals.
VNC and Remote Desktop connections run inside Puppy's own process, so no row is
one.

The console (`hostProcessTool`, `hostProcessToolRow`) marks that row and every
row under it `.tool`. A press calls `RUNNING_KINDS[kind].open` with what this
console already knows of the tool, so the tab it has comes forward or one
attaches in the focused pane, and a phone's drawer goes away. Only the tool's
own row is a keyboard stop (`role=button`, Enter or Space), so a browser's
helper processes are not a dozen more; a redraw hands the focus to that row's
replacement, or to the Processes chevron once the tool has gone. No row shows
the text caret, and a tool's rows show the pointer.

### Disk space

The same answer carries the additive `disks` (drawn between CPU and Latency):
`await disks()` goes to Puppy's `config.BASE_DIR`/`DATA_DIR` and every session's
cwd (`project_directories`, archived too) through `places.visit`, whose scout
brings a foreign mount's space along (`Place.space`, `place_scout.space`;
Puppy's own mounts are asked by `places.ask`), under one `DISK_TIMEOUT_SECONDS`
deadline, never in a thread of its own: a thread that hangs would keep the
process from ending.

A project dir that is gone lies nowhere; a mount that misses the deadline
(`_point_of`, unless it answered for another path) or is silent
(`NotAnswering.point`) is in `stalled`. One reading is shared and cached
`DISK_CACHE_SECONDS`. The console's `hostDiskGroup`/`hostDiskRow` draw it on the
latency rows' shape - the dot column, the mount in mono, a `Puppy` tag, a 4px
meter of used/(used+free) in the sparkline's place (blue, warn from
`HOST_DISK_WARN` 0.9, bad from `HOST_DISK_BAD` 0.95, on its own hue's lighter
track, the dot in the same tone) and `hostDiskBytes`'s four-figure free space in
a 10ch column so the meters stand in one column; a node answering without
`disks` "does not report disk space". The console browser suite's
`--host-panel-only` lane measures it.

### Sections

The four sections' chevrons are presentation only and every opening starts them
shut: `openHostPanel` resets `hostPanel.collapsed`, `touched` and `seen`, and
once this opening has read a source (`seen`: "nodes", "latency")
`hostSectionAttention` opens each untouched section that is not green - CPU for
a node it could not read or at `HOST_CPU_WARN` (90) or more, Disk for a mount at
`HOST_DISK_WARN` or more, stalled or unreadable, Latency for a failed round
trip; Processes has no status.

Nothing shuts by itself while the box is open, a chevron the person pressed
(`touched`) holds until it closes, and `hostSection` re-syncs a mounted button
through the shared `disclosureButton`'s `syncDisclosure`. Nothing here is
persisted, so nothing belongs in a backup.

### Latency

Latency is the controller's own measurement: one controller worker times
`/api/ping` every four seconds even with no viewers, retaining only
`LATENCY_HISTORY_SAMPLES` (40) successful readings per online backend in memory.
`GET /api/backends/latency` returns cached rows with `history`, never starting
or waiting for a probe. The console replaces its sparkline from that bounded
history on each read. Offline, deleted, edited or restored connections discard
their observations; recovery wakes the worker immediately, and late
pre-transition results cannot revive discarded history.

The route reports an offline node from the health worker's verdict instead of
probing it - a failed measurement never changes availability. The console shows
only the nodes that verdict calls reachable: an unavailable backend has no
chart, no latency row and no process tree, and with no reachable backend the
latency section itself is not drawn.

### Drawing

`hostChart` draws every chart: the fill is one closed shape from the floor
(never a second subpath, which closes on the first sample), and the latency
sparkline is the last measurements side by side - a spell with the tab hidden is
not a gap in the link - scaled to their own peak with `HOST_SPARK_HEADROOM`, on
a drawn floor. The tree draws its own rails - one cell per level, a bar only
where that ancestor still has rows below it, a tee or a closing corner at the
row's own level - rather than one border per indent, and it hangs from the
footer's shared dot column: a root row with no rails puts its dot in that
column, and the first level's bar stands in it.

The console polls only while the box is open, pauses with a hidden tab, and
closes the box when the connection drops. It opens and closes on the sidebar's
one disclosure slide (`setDisclosureCollapsed`), which carries a panel's own
gap, top padding and rule down with its height so a box with a separator
collapses to nothing rather than a hairline - the footer's rows hold that gap
themselves instead of a column gap the motion could not take with it, the engine
box gives up its height in the same motion, the content is released only once a
close has finished, and readings that land mid-slide re-aim it through
`refreshDisclosureHeight` instead of snapping at the end. See
`tests/host_metrics_test.py` and `tests/host_panel_ui_test.js`.
