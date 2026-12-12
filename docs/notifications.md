# Notices and their history

Toasts say what happened once; the history keeps the last hundred. Completion
alerts are separate: see [completion alerts](completion-alerts.md). Engine
wording is in [engine messages](engine-messages.md).

## Toasts

Toasts are the console's one notice surface and `toast(text, tone, ms)` its only
door. Every message reads `[<Subject>: ]<What happened>[ · <detail>][ · <next
step>]`: the subject is a backend or an identified surface ("Browser A8AR"), so
`": "` only ever follows it and `" · "` is the only separator between clauses;
the opening clause is a capitalised sentence and later ones stay lower case;
failures say `Could not <verb> …`. Omit the final full stop.

Half of these lines are backend prose the console never wrote, so `toastText()`
is the one place that holds them to that shape (whitespace, separator spacing,
trailing stop, sentence case without capitalising a leading path, file name or
command), and `toastTone()` maps every level onto the same
`ok`/`warn`/`bad`/`busy` vocabulary as the rest of the console - `ok` for a
request that completed, `busy` for work that only started, `warn` for an outcome
with a caveat, `bad` for something that did not happen - with an unrecognised
word (and a peer still saying `error`) resolving rather than painting a class
nothing styles.

### Lives and repeats

There are exactly two lives, `TOAST_SHORT` and `TOAST_LONG` for anything naming
a next step. An identical notice never stacks: the live row becomes "2 ×", bumps
that count and renews its own deadline, which a repeat may extend and a held
finger may pause but nothing may shorten. Add a notice by wording it, never by
growing a second surface.

### Dismissing

A toast has two ways out and never a third: a touch screen swipes it right
(`wireToastSwipe`), and a mouse or trackpad presses its dismiss strip -
`button.toast-x`, always the row's last child, shown only under `(hover:hover)
and (pointer:fine)` (the `precisePointer()` test) in the stylesheet, which also
takes the row's right padding for it so the strip is a full-height end cap set
off by a hairline (one line a square cap, a wrapped toast a tall one; the
toast's own text width loses 39px on a mouse and nothing on a phone).

The press runs the swipe's own exit through `dismiss()` (the swipe's settling
and dismissing classes plus `toast-closing`, skipped under reduced motion) and
releases the notice's identity at once, so the same notice arriving mid-exit is
a new row and never a count on one that is leaving. A touch that lands on the
strip (a touch laptop) is a tap, never a swipe: the swipe's `pointerdown`
ignores it, because capturing the pointer would take the click.

The cross is the drawn `xIcon(12)`; its focus ring is inset
(`outline-offset:-2px`) because outside the strip it would fall off the toast's
edge. No per-toast hover pause exists or is implied. A notice the controller
already kept in the history itself (a schedule's, on a `toast` frame with
`recorded: true`) is shown through the same door with `toast(text, tone, ms,
{report: false})`, so it is never reported twice.

## The history

Notification history is the controller's record of every notice shown:
`puppy/notices.py` keeps the last `LIMIT` (100) in the one exact-shape `notices`
meta record (`{format:1, next_id, items:[{id, text, tone, count, first_at,
at}]}`, oldest first, ids strictly increasing, text its own `clean_text` form,
tone from the toast vocabulary), validated at the full runtime's startup and on
snapshot restore, never repaired. `toast()` reports every arrival - folded
repeats included - through `recordNotice` to `POST /api/notices` (full runtime
only; the headless backend has no console and answers 404): one at a time and in
order, because the controller folds a report that repeats the NEWEST entry (same
text and tone) into its count and stamp and makes anything else a new entry,
pruning past the limit.

A report the controller could not take waits in the bounded `noticeOutbox` for
the stream's reconnect or `NOTICE_RETRY_MS`; a 4xx other than 401/408/429 drops
it; a report never raises a toast.

### Clearing

`DELETE /api/notices` is the clear: `notices.clear` empties the items in one
transaction while `next_id` keeps advancing (ids stay strictly increasing across
a clear, so a console's keyed rows can never take a later entry for a cleared
one), it writes nothing when there is nothing to clear, and the emptied list is
published like a record. `state_change_guard` leaves the report and the clear
out of the mutation count (one atomic row the backup copies whole) while the
busy refusal still applies.

### The box

The list rides the `notices` state topic (published at startup, after a restore,
on every record and clear; `GET /api/notices` answers a console whose stream is
down) and the footer's tray (`#btn-notices`, between the usage chart and Sign
out) opens `#foot-notices` on the same disclosure slide as the host box - the
two share the space under the engine stats, so opening one closes the other -
with keyed rows (`noticesPanel.rows`) so an arrival enters at the top and a
repeat bumps its `toast-count` in place; the dot stands in the footer's dot
column, the stamp is `fmtStamp`, and nothing in the box carries a tooltip.

The head's count is the `notices-pill`: the number on the left and the drawn-bin
clear (`notices-clear`, `clearNotices()`) on the right, hidden until a list is
known, its clear `disabled` exactly while there is nothing to clear or a clear
is on its way (the focus it held passes to the tray, never to the page), one
press one request, a failure a `bad` toast ("Could not clear notifications ·
…"), never a confirm dialog; nothing may hang below the pill, because an empty
history ends the box at the head and any overhang is a scrollbar on a one-line
box.

An empty history is the head alone with its count of 0 - no line saying so -
centred between the box's rule and the footer row's (the list takes no room and
the head keeps the odd pixel). It is a `navigation.layer` like the host box; the
clear is a command history never replays. See `tests/notices_test.py`,
`tests/notices_ui_test.js` and the toast test's reporting section. The
Notifications header (including its count, excluding its clear) closes the panel
through `closeNoticesPanel`, returning focus to the tray; its `.notices-close`
title is a native button for Enter/Space. The console browser suite's
`--notices-only` lane checks pointer and keyboard closure.
