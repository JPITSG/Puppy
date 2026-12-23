# The conversation view

What a transcript's reader controls and what its cards show, beyond the messages
themselves.

## Opening and reconnecting

A conversation opens at its foot, so its newest `OPENING_ROWS` are drawn first
and the rest of the page follows above them in short steps, once those have been
shown (`openTranscript`, `fillOpening`). `openingSplit()` picks the cut: never
between a row and one folded into it (a call and its result, a question and its
answer, a turn and the reports that read its prompt), so the finished page is
the one a single drawing gives. A page with a message to jump to, or out of
sight, is drawn whole, and anything that needs an older row
(`findEventNode`, the load-older button) finishes the page first.

A connection that comes back continues from the rows already there
(`continueTranscript`): stored messages are only ever added to, so just the newer
ones are drawn, opened cards stay open and older messages stay loaded. When the
snapshot does not hold the newest message on the page, with the time it was
written, the page is drawn again. The reader stays where they were in a
conversation that stood still, and otherwise lands on the newest message, as a
tab coming onto the screen does.

A new row that folds into an earlier one, or reads one, joins `openingSplit()`
and `REENTRY_PAGE` in `tests/console_browser_test.py`, whose `--reentry-only`
lane compares both paths with a page drawn whole.

## The prompt gutter

The prompt gutter is `PromptGutter` (its own section before `SessionView` in
`app.js`, one per conversation view, `view.promptGutter`): a numbered
`.prompt-pin` beside every prompt bubble on the page (`.msg-user` with
`data-seq`, `data-at`, `data-excerpt` and `data-steering` from
`buildEventNode`), in a `.prompt-pins` layer inside `.chat-scroll` - which is
`position:relative` for it - so pins scroll with their prompts; a number stands
in a capsule as wide as its digits (`min-width` 22px, 5px either side, tabular
figures), and a steered prompt is an 8px violet (`--viz-7`) bead with no number
and no time.

A `.prompt-thread` stands still between two `.prompt-plate` buttons fixed at the
pane's ends (`.prompt-plates`, over the view), starting and ending under them:
it lives in the view's root just before `.chat-scroll`, painting under the
scroller's content, so no scroll ever moves it. A scroll costs `follow()` one
read of the scroller and class writes only (a pin behind a plate or the list
button is `tucked`, the read one `on`); `render` reads every place before it
writes and measures the pins' heights once, the pins layer is
`overflow-anchor:none` so a pin is never a scroll anchor, and `ordered()` keeps
the index sorted and numbered until it changes, so neither sorts. Numbers count
the session's prompts with steers aside.

### The prompt index

The index is the node's: `puppy/prompt_index.py` serves `GET
/api/sessions/{sid}/prompts` (registered in `register_execution_api` behind the
additive `session-prompt-index` capability) - one `[seq, ts, steered, excerpt]`
row per prompt, oldest first, `PAGE_LIMIT` per page with `more`, after an
`after_seq` cursor, with the session's prompt `total` - reading only a
`SCAN_LIMIT` slice of each prompt inside SQLite (`json_extract`, with a Python
fallback where SQLite has no JSON functions; a payload that is not JSON or a
text that is not a string lists as no text), and `excerpt` is the line a prompt
is listed by: its first line that is not an attachment marker, collapsed and cut
to `EXCERPT_LIMIT`, or the files' names when it has no text - the console's
`promptExcerpt` says the same for prompts on the page.

`refreshIndex` (every socket snapshot) reads after `indexSeq`, the newest prompt
the node answered for, and whole again only when the prompts it holds up to
there no longer match `total` (events are append-only and go only with their
session); a node with only `session-prompt-history` is read through its
kind=user event pages, whole; prompts on the page join live.

### The plates

The plates reach history not loaded yet: `neighbour` takes the nearest prompt on
the page whose landing would actually move the transcript, else the index's
beyond `oldestSeq`/`newestSeq`, and greys the top plate with none. The bottom
plate is "Next prompt" while `neighbour(1)` names one and "Newest message" past
it: a press with no next prompt, and the second press of a double click
(`event.detail >= 2`, the first having stepped already), is
`SessionView.goToNewest` - the foot, or `returnToTail(false)` from a detached
window, bumping `_jumpSequence` so a step still loading lands nowhere - and it
greys only at the foot of an attached transcript.

`SessionView.jumpToPrompt` loads through `loadAround` (the paging/window
`jumpToSeq` uses) and `land` puts the prompt `PROMPT_LANDING` under the top of
the pane - clear of the list button - with one `search-flash` at a time; a step
records no navigation entry. The lit pin is the last prompt at the reading line,
or the last in view at the transcript's end; `current` is its seq, or the newest
prompt before the page when none of the page's is.

### The prompt list

The `.prompt-list-button` under the top plate opens the prompt list
(`openList`): a `choice-menu prompt-list dyn` float whose `_anchor` is the
button, so the shared floats close it (a press outside, another menu, a resize)
and `liveList()` lets go of one they took away; Escape, a pick and the button
itself close it too, and a transcript scroll never does. It holds a filter
(`combobox`, the keys' home: Up/Down/PageUp/PageDown move the active row, Enter
lands it, Escape clears a filter and then closes, focus only where
`focusOnShow()`) and a `listbox` of one-line rows (number or steer bead,
excerpt, `fmtStamp`) windowed on one measured row height - only the rows in view
and `PROMPT_LIST_OVERSCAN` either side exist - opening on `current`, lit and
centred.

Every capsule is `--prompt-list-cap`, the capsule of the session's largest
number, and the number column `--prompt-list-num` that capsule plus its answer
mark, both measured by `fit()` (again only when that number gains a digit or the
marks come or go), so every capsule is one width and every first line starts in
one column; a steer's bead stands under the capsules, hanging on a faint violet
rail (`rail-up`/ `rail-down`) from the row above only where `ordered()`'s
`places` say the two rows are neighbours in the session, never across a row a
filter put between them; the filter matches the excerpt or a prompt's number
(`#12`), a new index under the same filter keeps the active row, and a pick is
`jumpToPrompt` with focus back on the button.

### Answer marks

Behind the additive `session-prompt-answers` capability (always for the local
node, `gutter.answers`) each index row goes on with `answer_seq` and `outcome`:
`prompt_index._turns` runs a prompt's turn to the next prompt that was not
steered and ends it at its first result that is not a session tool's
(`ok`/`bad`, the answer the last assistant before an ok result, else the
result), else at its last interruption (`stopped`) or error (`bad`), else `""` -
one `_ends` scan of seq/kind and a result's or interruption's keys, never the
messages.

In the list each number stands in a `.prompt-list-pair` with a
`.prompt-list-mark` (`answerState`: tick `ok`, cross `bad`, dash `stopped` in
the tone colours, `busy` - a spinner - for the newest prompt, `ordered().last`,
while the view runs and its outcome is not `ok`; none for a steer or a turn with
no answer); the number and the row land the prompt, the mark and Shift+Enter
`jumpToAnswer` (`gutterStep`, the same landing, revealing a filtered card) and a
spinner `goToNewest` (still working goes to the very bottom of the thread), and
under `(hover:hover)` the number and the mark each take the accent fill on their
own, the lit capsule deepening.

Only the newest prompt's turn can change, so `readPromptIndex` re-reads from
`openTurn()` - 1; `answersMoved()` (`turn_done`, a new prompt joining past
`indexSeq`) reads at once under an open list, else on its next opening, and
`runChanged()` (from `updateRunState`) redraws its marks.

### Room for the gutter

The gutter takes `--prompt-gutter` (`PROMPT_GUTTER`) only when the column's own
margin is narrower than a pin's reach, and `.chat-scroll`, `.composer`,
`.queue-strip` and `.approval` all add it on the left so every column stays
aligned; it is hidden (its list closed) below `PROMPT_GUTTER_MIN_WIDTH`, with no
prompts, or with Questions filtered out - "no prompts" meaning the session's
index holds none, never the page: a long turn's prompt can sit above the 200
events a page loads, and the gutter stays with its plates reaching it.

A hidden transcript (a tab switched away from, `clientHeight` 0) is not a narrow
one: `render` leaves its gutter as it was, because releasing the room there and
taking it back on show re-wrapped the column under the landing and left a tab
short of its foot; a real change of room keeps a reader at the exact foot on it.
See `tests/prompt_gutter_ui_test.js`, `tests/prompt_index_test.py` and the
console browser suite's `--prompt-gutter-only` lane.

## The reader's place

A conversation's scroll position is the reader's place, and it is the
`SessionView`'s own: `captureScroll()` reads it while the box is laid out (the
exact tail, or the first message still below the box's top edge and its height
there - an anchor, never a bare pixel offset, so a resized window or a
re-rendered card above it still puts the same message on screen) and keeps it
while the view is hidden; `restoreScroll()` hands one back (taken at once by a
view on the screen, held by one that is not); `onVisibility(false)` is the one
hide signal (the task strip's `select` and the workspace rebuild's
`onVisibility` both send it) and `onShow` the one show signal, which lands only
a view coming ONTO the screen - re-selecting the current tab, closing a
neighbour or re-attaching the workspace under the reader never moves the
transcript.

`land()` is the whole policy: an idle conversation (or a detached history
window) goes back to its place; a running turn, newer messages than the place
knew of (`newest` against `newestSeq`), or no place at all is the tail.
History's `navigationCapture`/`navigationApply` carry the same place and restore
it unconditionally. Nothing is persisted: a closed tab or a reload starts at the
tail. A conversation put on display by anything but its own selection (its tab
closed, its task vanished) lands through `refreshTasks`'s `shown` tracking. See
`tests/reading_place_ui_test.js` and the console browser suite's reading place
section.

## Chat log filters

Chat log filters are personal presentation, one inline disclosure in the header
and sidebar session menus. `chatLogMenu` owns Questions/Answers/Tools check rows
(`chat-log-choice`, the menu's own tick box in its column, indented on a rail
under the row's label that each row draws itself - a tee into every choice, a
rounded elbow into the last; Up/Down wrap between them); picks retain focus and
keep the menu open, with no navigation entry or network mutation.

The mount-namespaced `puppy.chatLog.<bid>.<sid>` value is exactly one digit 0..7
(question/answer/tool bits 1/2/4); absent means all, malformed values are
refused, and blocked storage uses the page's memory. Main and tasks have
independent choices. `SessionView` hides existing nodes through root classes so
live pairing and history cursors remain intact. Folded task containers, notices
(compaction cards among them: they say what happened to the conversation, not
what a tool did) and pending approval/question forms stay; their conversation
entries follow the corresponding filters.

Preserve a visible scroll anchor or the exact tail; explicit message jumps
reveal one target card temporarily without changing the preference. See
`tests/chat_filter_ui_test.js` and the console suite's `--chat-filter-only`
lane.

## Compaction cards

Every context compaction is one card shaped like a tool call's (`tool-card
compaction-card`, the `compactIcon` glyph, "Compact context"), however it
started: from the Tools menu, typed as claude's `/compact`, or by claude or
codex itself near its context limit. The rows behind it are in
[turns](turns.md#how-a-compaction-shows). The card is its start row; the rows
reporting on it fold in by `compaction_seq`: the engine's report (sizes,
done), a Tools compaction's errors (failed), its result (outcome, the size
afterwards where the engine measured it), its interruption and its context
reset (the card's "next"). The turn's own result line and interruption still
show below it, as after any turn; that result line leaves out a compaction's
zero usage rather than read "0 in · 0 out" (`tool` on a Tools compaction's
result, `compacted` on a typed `/compact`'s).

The head reads `manual` or `automatic` and the tokens (`A → B tokens`, `from A
tokens`, `B tokens after`), the error's first line when it failed, or why it was
skipped. The mark is the tool card's: the ring while it runs, check or cross,
`interrupted`, `skipped`, `unconfirmed` (an engine that finished a Tools
compaction without reporting one), or `ended` when the turn ended before any
report (`refreshToolStates` sweeps compaction cards with the calls,
`toolStateCards`). The body, built when opened, lists Outcome, Started by,
Engine, Before, After (with its share of the window) and Took, then the
reason, error and next text; a failed card opens itself once. A queued
compaction's row in the queue strip wears the same glyph.

Paging back reunites a card with its start: a report or error whose start is
not on the page stands as the card (a result is kept for it) in
`compactionEnds`, and the start row takes it over. Rows written before
`compaction_seq` pair by order within a Tools compaction's turn
(`compactionOpen`, saved around an older page); an older reset or skip renders
as it did. An engine report that joins no start is a card of its own, its
starter read from its `trigger` and the last prompt on the page
(`compactionPrompt`, also saved around an older page): in a `/compact` prompt's
turn it was typed; a row from before `trigger` in any other prompt's turn was
the engine's own; with no prompt on the page a `manual` row names only "You"
and a row without `trigger` names nobody. See
`tests/compaction_card_ui_test.js`.

## When a turn ended

A turn's result line ends with when it ended (`turnStamp`): the bare clock
(`fmtTime`) for a turn that ended on the viewer's today, `fmtStamp`'s day and
clock for any other, so a transcript reopened on a later day says which day
each turn ended on. The stamp is the line's last text node, in one run of text
with the facts before it rather than a flex item of its own.

The line never wraps. The row is an `.edge-scroll-viewport` holding one
`.result-scroll` strip, right-aligned and as wide as its text up to the
transcript's width; past that the strip scrolls sideways under the shared edge
fades, like the chat head's chips, by touch, trackpad or wheel
(`WHEEL_SWIPE_STRIPS`). It keeps the default touch-action, so a vertical swipe
across it still scrolls the transcript. `watchResultStrip` keeps each line's
fades true: its own scroll events, and one `ResizeObserver` per view for every
change of its width (the pane, the window, the view coming back on screen),
emptied when `rebuildTranscript()` drops the rows and disconnected in
`destroy()`.

A row drawn with today's bare clock carries `data-ts`; once the viewer's
calendar day (`localDayKey`) turns, the console's one-second tick
(`refreshTurnStamps`) dates those rows, measures their fades again for the
longer text and drops the mark, so a console left open overnight does not pass
yesterday's turns off as today's.

## A tool card's input

A tool card's INPUT is `displayInput` (beside `displayValue`): within
`toolCardNode`'s 12000 characters it is the pretty JSON as ever; past them every
key still shows - the long strings are cut, each with "…" inside its own quotes,
to the one length found by halving that lets the whole fit, never under
`TOOL_INPUT_STRING_FLOOR` (200), so a long command can never take its
description or timeout out of sight; what will not fit even so is cut as text as
before. The head's one line (`toolSummary`) is unchanged. See the input section
of `tests/tool_result_ui_test.js`.

## Stopping a command

`SessionView.setBackgroundTasks` replaces `stoppableCalls` with the executing
node's live event numbers behind `session-tool-call-stop`. `syncToolStop`
puts a square beside the spinner only on those running cards, including
ones loaded later. The same button works with the card open or closed.
A result, task ending, turn end, disconnect or removal from the set takes
it away. Reconnection restores the current set.

The button opens the shared destructive confirmation with the command
summary as text and Cancel focused. Confirmation rechecks the button
and event before sending and disables the button until the node reports
the ending or refuses. A `stopped` task notice with `by_user` reads
**Stopped by user** even on a collapsed card, and its stopped mark survives
the command's exit code. See [background work](background-work.md#stopping-one-foreground-command).
