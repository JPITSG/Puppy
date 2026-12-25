# Session search

Full-text search over every conversation, kept on the node that holds them.

## How it works

Session search is node-local: `puppy/search.py` owns a rebuildable FTS5 cache at
`data/search/index.db` (never migrated - wrong shapes are deleted and rebuilt
from the events table; excluded from snapshots like mirrors) fed by
`db.add_change_listener` hooks plus a periodic reconcile worker, and serves `GET
/api/search` from `register_execution_api` behind the additive `session-search`
capability.

The index is laid out for a search that finds it cold, on the disk and not in
memory:

- **A document's id is its session and seq in one number** (`doc_id`, the seq in
  the low `SEQ_BITS`), so a session's documents are one range of ids and lie side
  by side in every table. A search held to one session, which is what agents
  mostly ask for, gives FTS5 that range (`_condition`); one held to several
  drops every other match by its id, before anything is looked up. The answer's
  session and seq come out of the id.
- **The texts lie apart** from what a search asks about every match: `docs` has a
  document's kind and time in a row of some twenty bytes, `texts` its text under
  the same id, which `docs_fts` is external-content over. A common word matches
  tens of thousands of documents and `_hits_sql` looks each one up in `docs`; with
  the text in the same row those look-ups would read most of the file. Only the
  excerpts that are shown open a text. `_add_doc` and `_drop_docs` alone write
  the two tables.
- **The pages are large** (`PAGE_BYTES`). The tables grow side by side, so each
  one's pages lie scattered over the file and a cold search waits for them one by
  one; larger pages are fewer.

A change of shape is a new `SCHEMA_VERSION`: the file is deleted and built again
in the background at the next start, the session used last first. Until the
first full pass is through (`complete()`) an answer says it is `partial`, which
the Search tab words as "an index is still building" and the session tools as a
`note`.

### What a search may cost

What a search costs is up to whoever words it, so `_run(lane, ...)` is the only
way in: `_people` (2 places, the route) and `_agents` (2, one per source
session, through `for_agent`), threads of `workers.search`, each under a `Job` -
`SEARCH_SECONDS` 8, SQLite's progress handler, and cancelled when its caller,
its browser (`_while_connected`), its turn's bridge process
(`session_agent._answered`) or the node goes (`_stop_searches`, first on
shutdown).

SQLite raises the same OperationalError for a stopped statement as for a bad
query: `_Reading.rows` asks `job.check()` first, so the literal retry never
repeats a stopped search. Searches read through `mode=ro` connections of their
own (`_reading`: one transaction over `temp.hits`/`temp.page`; a stopped or
large one is closed), never behind the writer's `_lock` (`connect()`'s hot path
takes none), and the writer is `workers.index`'s one thread.

`_hits_sql` uses `CROSS JOIN` to run the full-text match first. With a session
filter and no statistics, SQLite could otherwise repeat that match for every
row in a session. `query_sessions` calls `_collect` once for all the sessions
in the request, orders those with a match by their best one, and builds excerpts
only for the rows shown. Bare words match prefixes by default. To avoid scanning large parts of the index,
`_matches_prefixes` limits one- and two-character words that normalize to
ASCII to whole-word matches.

Refusals are 503 with `Retry-After` (a turn gets them under `unavailable`), and
the Search tab says "No matches" only when a backend searched.

### The console

The console's advanced Search tab fans a query out to the local node plus online
capable backends only (offline nodes contribute nothing - remote histories are
never mirrored), while the sidebar quick-search is purely client-side over
title/location/node name, as far as its choices say: focusing the box slides
Name/Path/Backend ticks out inside its own border above the input
(`#side-search-in`, `.side-search-choices` spread edge to edge with the text's
9px inset, the shared slide), and they go only when the box is left empty; a
mouse press on one keeps the caret.

`sessionFilterHaystack` reads `sideSearchIn` (bits 1/2/4, never 0 - the last
tick is held), which the browser keeps as the exact digit `puppy.sideSearchIn`
(absent = all, anything else read as all and left alone); `clearSideSearch` -
the × (`#side-search-go` while a search is in force) and Escape over words -
puts all three back.

Typing with the session list in hand goes to the same box. `sessionListKeys` is
true while the last thing pressed or focused was a row of `#sess-groups` (the
marks on it included), read from the document's capture pointerdown and focusin
rather than from the focus, because `renderSidebar` rebuilds the rows at any
moment and the pressed one's focus goes with it. The next character then moves
the caret to the box on its keydown, so the browser types it there itself, over
the selected words of an earlier search. Shortcuts, Space (the focused row's own
press), a dialog or an open menu leave the box alone, and `closeDrawer()`, which
opening a row calls, lets go of the keys: an opened session's prompt box has
them.

See `tests/side_search_ui_test.js` and the console suite's `--side-search-only`
lane.

### Results as they arrive

`runSearch` waits for no backend that takes longer than the others. What has
arrived `SEARCH_GATHER` (400 ms) after the start is drawn in one go - at once
when nobody is left to wait for - and each later answer as it comes
(`drawAnswers`). Its sessions are inserted among those on the page, which stay
the nodes they are, so a list that was expanded meanwhile keeps its rows.
`searchHitCompare` gives every hit one place, whichever backend answers first:
the order is the same as if all had answered together.

The status line counts what is on the page and names who is still searching;
failures, skipped backends and "No matches" come once everybody has answered.
Cancel keeps what was found and says how much that is.

`keepingPlace` holds the result a person is at where it is on the screen while
others are put above it: the one under a pointer that was moved there
(`pointedHit`, from `pointermove` - a pointer merely parked where results appear
holds nothing), else the one with the focus, else, on a page that was scrolled,
the first with at least half in view. `.search-scroll` turns the browser's own
scroll anchoring off, which would add to it.

### Live filters

Once a search has run its filters are live: a backend, kind, time or sort change
goes through `filtersChanged` and searches again for the query the results
answer (`lastCore.q`), never the text in the box, which is a draft until Enter
or Search submits it; a choice already made, the last kind and a reachability
repaint of the backend chips ask nothing, and nothing selected shows nothing.

### Chosen sessions

The Sessions row holds a search to chosen sessions: `SearchView.picked`
("bid:sid" keys, page memory and navigation memory only, never storage), a
persistent "All sessions" chip that clears them, one `.search-pick` chip per
pick (its session's dot, the name `pickedNames` remembers when the session goes,
a `.search-pick-x` cross) and the dashed "Add session" chip opening
`openPickMenu`: a `choice-menu dyn` float anchored to that chip on the shared
floats' rules (a press outside, another menu, a resize; Escape clears its
filter, then closes; Tab; a scroll of `.search-scroll` that moves the page,
never the chip sliding along its row), a filter (focused only where
`focusOnShow()`, else the panel holds the keys and a typed letter goes to the
filter) over `pickGroups()` - the sidebar's rows (`mergeSidebarRows`, so never a
task or a hidden scheduled run) by backend, archived ones last, a backend
offline or without the capability greyed with its note - each row a tick that
keeps the list open and the caret in the filter, the list redrawn in place by a
signature.

A change of picks is `filtersChanged` like any filter. With picks the backend
chips follow them (`following`, on only for a backend holding one) and each
backend is asked with `sids` - its picks and their tasks (`pickedSessionIds`) -
behind the additive `session-search-sessions` capability; a backend holding a
pick without it is greyed and never searched unfiltered. Node side: `h_search`
takes `sids` (comma list, at most `MAX_SESSION_FILTER` 500 ids, never with
`sid`, else 400) and `query_index(..., session_ids=)` runs the one grouped
`_collect` pass with the IN filter (an empty list still checks the query).

The query box's placeholder and label are `scopeText()` ("Search all session
history" only when it is): one pick by name, "N chosen sessions", one backend by
name, "N backends", or plain "Search session history" with none on. See the
chosen sessions section of `tests/search_ui_test.js`, `test_held_to_sessions` in
`tests/search_test.py` and the console suite's `--search-sessions-only` lane.

### Queries and landing on a hit

Keep query parsing tolerant (hostile input must 400, never 500), snippets
control-character-delimited (the client renders text and `<mark>`, never HTML),
and a snapshot restore must call `search.request_full_reconcile()`. Opening a
hit must land on the exact message: nodes advertise the additive
`session-event-window` capability (`after_seq` cursor on the events route) so
`SessionView.jumpToSeq` loads a window of history around the target and runs the
transcript detached (live events held, Load newer at the foot, a Jump-to-latest
pill) instead of paging back from the tail; nodes without it page back to a
generous ceiling, never a hard give-up.
