# Browser Back and Forward

Puppy's browser history tracks destinations in the console. The browser's Back
button, Forward button, keyboard shortcuts and history menu use the same path.
There is no extra entry trapping the reader at the console's starting page.

## Navigation audit

| Surface or action | History behavior |
| --- | --- |
| Open or select a session, Settings, Search, terminal, browser, VNC or preview tab, including a browser's or terminal's row under Processes in Host activity | One destination; Back changes the selected view and keeps other tabs and running work alive. On a phone a Processes row puts the drawer away and its layer with it, as a session picked there does, so neither Back nor Forward brings the drawer back over the tab |
| Context window in the chat wrench | Choosing a size leaves the form open. Cancel and Back discard unsaved edits. Forward checks the current model again and reads its saved or queued choice. No form values enter history and traversal never saves a setting. |
| Focus another split pane, or move a tab into another pane | Records the selected destination; traversal uses the tab's current pane and preserves the edited layout |
| Main and task tabs, including tasks opened from the Tasks sheet | Records the selected conversation, including hidden task tabs reopened by history |
| Refresh from Main in a task's menu | A command with no destination entry; Back/Forward never refresh again. Back on delayed progress requests cancellation and waits for cleanup |
| Submit a search, or change a filter once one has run | Records query, filters, backend selection, chosen sessions and result list together; ticking sessions in the open pick list records one stop per tick, and opening or closing the list records none; a filter changed before the first search or typing alone adds no stop. A session's "Show all" page lands in the result list it was pressed in, so Back and Forward show what was loaded; a new search or closing the tab cancels pages still loading and hands their buttons back |
| Open a search hit, session citation, or jump to latest | Records the conversation and message location; Back restores the prior reading position or search results |
| Chat log disclosure and its Questions, Answers and Tools toggles | Personal presentation choices; no history entry and no change to the saved transcript. Picks keep the menu open; history traversal dismisses it and keeps the chosen filters |
| Settings backend selectors in Timeouts, Timers and System prompt | Records the backend being viewed; restores it through the existing read and draft-handling paths |
| New session/task/terminal/browser/VNC, Open session, Tasks, Review task, Agent notes, Git repository, linked workspace, Move to directory, Move project, Edit backend, engine defaults/switch, VNC shortcut, draft conflict review, request/workflow detail, notices, Token usage, Shared files | Dialog entries; Back dismisses the top layer; Forward opens a fresh dialog using current data |
| Schedules, a schedule's History and its editor (new, edit or copy) | Dialog entries; Back dismisses the top layer, so an editor opened over the sheet closes back to it. Forward opens a fresh sheet or history from the current schedules, and a fresh editor: a new one blank, an edit or copy read from the controller again. Saving, the switch, Run now, Stop and deleting are commands Forward never replays; a run's conversation opened from a sheet closes the sheets and records that session as the destination |
| Ticking, sorting and deleting in the Shared files sheet | Inside its one dialog entry: none is a stop, and Forward opens the sheet afresh with nothing ticked and never repeats a deletion |
| Confirmations including Stop command, Remove task and Delete schedule, and one-field prompts | Back cancels the pending choice. Forward cannot revive or repeat it. The command text stays out of history. |
| Image viewer, opened from a sent, staged or tool image | One dialog layer; Back closes it at once while the picture flies back to its thumbnail, and Forward opens a fresh viewer on the picture last shown. Known missing pictures are excluded; with none left Forward opens no viewer. Opening rechecks file availability. Zooming, panning, paging between the strip's images, flipping a marked picture to its original, reverting to it, availability checks and downloading add no stops |
| New loop from the chat's @ menu | Back closes an unsent form and discards its private staged uploads; the chat draft remains with its @ menu dismissed. Forward opens a fresh form for the same session if it still exists, with shared settings checked and current queued settings selected. The shared/per-iteration checkbox, row selectors and count edits stay within this one entry; their values never enter browser history. Submission is a command: Back never undoes accepted iterations, and Forward never recreates a submitted form or replays its request |
| Delayed operation/read progress, including nested progress over a form | Back invokes the existing dismissal/cancellation contract; a cancellation that owns its dialog keeps it visible until cleanup finishes |
| Phone drawer, Host activity and Notifications | Separate layers, including the drawer's swipe gestures; Back closes them, Forward reopens them. The Notifications header closes its existing layer just like the tray; its clear button only clears history. The two footer boxes share the space under the engine stats, so opening one closes the other |
| Close a tab | Records the resulting destination. Session, Search and Settings views can be reopened; closed terminal/browser/VNC resources are never recreated |
| Move a session tab to a new window (its tab's menu) | In the window it leaves, the tab's ordinary close: Back reopens the session there as an ordinary tab, and Forward never opens another window. The new window keeps a history of its own that names only its session: Main and its tasks, and message locations in them. A typed or stale destination naming anything else lands on that session. A link to another session goes to the window it came from (or a new console tab) and adds no stop of its own |
| Re-select a destination, streaming updates, polling, background agent-created tabs | No additional navigation stop |
| Prompt gutter: a pin, the previous/next plate (the bottom one's newest message too), a row of its prompt list, or a row's answer mark (a working turn's spinner goes to the newest message) | Moves the reader as a scroll does, loading older history when the prompt or its answer is not on the page; no stop of its own, so Back returns to the last destination rather than the previous prompt. The list is one of the shared floats, not a layer: it never takes a history entry, and Back with it open closes it as it closes every open menu |
| Scroll, load more results/messages, expand a tool/task card, unfold a queue, sidebar disclosure/filter/archive controls (including CPU, Disk, Latency and Processes inside Host activity, which every opening starts shut except where the status is not green), choice/context menus, browser/VNC typing controls, notices arriving in an open Notifications box | Local presentation and input controls; no additional stop. Menus dismiss when history changes |
| Type a draft, recall a prompt, change a model/permission, send/steer/ask/stop, save/reset a setting, apply/delete/sync, clear the notification history, reorder/resize layout, toggle theme/alerts | Commands and preferences are not undone or replayed by history |
| Embedded browser's own Back/Forward buttons | Continue navigating that browser's website history; the enclosing console's history selects console views |
| A preview opened by its announcement, its link or its card; Reload; the agent showing it again | An announcement inserts the tab without a stop, like an agent-created browser tab; a press on the link or the card selects the tab as one destination. Reload and a reshow replace the page's frame with a new one, so they add no step |
| Links, forms and scripts inside a preview's page | The page's own navigation inside its frame adds the browser's own steps, which Back retraces inside the frame before it reaches the console's destinations, as a page embedded anywhere does; the console's history is untouched |

Closing a dialog with its own control, including the header's close X, consumes
its history layer. The X follows the same dismissal path as Escape: it cancels
a pending choice, and a cancellable operation keeps its progress visible until
cleanup finishes. It never submits a form. Closing a
sheet and opening another view in the same action creates one destination.
Opening a nested confirmation and going Back leaves the underlying editor and
its unsaved fields in place. Leaving the editor itself runs its normal cleanup:
Forward opens a fresh form, and cancelled staged task attachments stay discarded.
Back never silently submits a form. Settings fields survive ordinary tab switches.

The console stores only validated view identifiers, message positions, backend
IDs and opaque page-local keys in `history.state`. URLs contain view identifiers
and message/backend positions. Query text, results, form text, passwords, tokens,
terminal commands and reopen functions are not added to browser history storage.
Search results, reading positions and dialog reopen functions are retained for
the most recent 128 entries in this page's memory. Reloading or visiting an older
evicted entry still restores available base views and message destinations; it
does not resurrect a form, search results or a pending operation. Existing
`#session=<node UUID>/<session ID>&seq=<event>` citation links remain supported.
A deleted session or closed viewer reports that its view is unavailable. A
preview's address carries its secret token; it reaches the browser's own
history only when the page is opened in a window of its own, or the page's
own links are followed inside its frame.

## Implementation contract

`puppy/static/navigation.js` owns `ConsoleHistory`: strict entry validation,
initial `replaceState`, batched pushes, asynchronous close traversal, `popstate`,
bounded memory and layer ordering. It is an authenticated console asset loaded
before `app.js`, with the same version substitution and cache policy.

`app.js` supplies the adapter: `navigationRoute`, `navigationCapture`,
`navigationApply`, URL handling, and the shared `navigationRemember()` /
`navigationChanged()` hooks. Remember the current view **before** changing its
destination, then mark the change; synchronous parts of one action coalesce.
Background invalidation uses `reconcile()` to replace the current destination
instead of adding an action the reader never took. Scroll enriches the current
entry without pushing. A transcript position is the view's own reading place
(`SessionView.captureScroll()` / `restoreScroll()`): the tail, or an event
anchor and its height in the box, so replacing a loaded history window or
re-laying out the box never confuses an old pixel offset with new content.
History restores that place unconditionally; plain tab selection restores the
same place for an idle conversation (a running turn, or newer messages than the
place knew of, land on the tail) without adding a history stop.
Chat log filters preserve a surviving visible message at its current height,
or the exact tail. A saved anchor hidden by a later preference lands on the
nearest visible event. An explicit search, citation or history message jump
temporarily reveals its target card, keeping the saved filters intact; the
next filter pick, message jump or transcript rebuild clears that exception.
Async links and transcript windows check their request/revision before landing.

`modal(html, className, reopen)` registers every dialog with the shared layer
stack. Its optional third argument must only open a fresh surface, re-reading
current identities/data as needed. Never use a callback that starts an operation,
submits a form, resolves an old confirmation, or creates a remote resource.
`onClose` continues to own all listeners, Composer/upload cleanup and promise
settlement; `onDismiss` continues to own cancellation. Do not add a separate
`popstate` listener to a feature. A non-modal navigable panel uses
`navigation.layer(dismiss, reopen)` and calls its returned release function when
it closes. Keep permission, progress and destructive-action semantics intact.
The shared modal helper wraps the title and a labelled, non-submit close button
in one header. Only the top dialog's X can dismiss it; the button participates
in the same Tab loop and focus return as the rest of the dialog.

Every new or changed destination must update this audit and its regression
coverage. Run `node tests/navigation_ui_test.js` for the controller and
`python3 tests/console_browser_test.py --navigation-only` for the real console.
The full console browser suite also exercises Back during cancellable operations.
The authentication surface suite covers anonymous refusal of the history asset.
