# Cancellation of console operations

The cancellation audit covers the console and public sign-in scripts, their
HTTP and WebSocket handlers, background jobs, subprocesses, worker threads,
workspace ownership, and both execution runtimes. The following gaps are fixed.

| Surface | Control and effect | Point after which preparation cannot be cancelled |
| --- | --- | --- |
| New browser | Cancel launch, terminate startup and close its new identity/profile | Successful handoff to the browser tab |
| Browser navigation | Reload becomes Stop loading; sends `Page.stopLoading` and cancels pending viewer navigation tasks | Does not undo a page's completed actions |
| New session | Cancel engine/catalog preparation | Directory/session creation; remote creation commits before sending its first mutation to another backend |
| New task | Cancel cloning, copying and attachment adoption; clean up before any task prompt starts | Task record and prompt dispatch |
| Task review/apply | Cancel Git diff, apply-check and conflict-snapshot preparation; preserve Main | File apply, review-baseline update or dispatch of conflict resolution |
| Task removal/folding | Cancel Git inspection and transcript condensation | Appending the archive and deleting the task |
| Move scratch project | Cancel copying; remove the unused destination, retain the original and its session path | Session path commit; source reclamation then finishes |
| Move project | Cancel a cross-filesystem copy; remove the unused destination, keep the original and every session's path | The rename, or the session paths' commit after a copy; removing the original then finishes |
| Backup export | Cancel database copy, file staging, hashing and compression; discard staging | Issuing its one-use download; the browser's download controls own the transfer |
| Backup import | Cancel upload, extraction, validation and scratch preparation | Detaching clients and replacing live state; commit/rollback completes |
| Add/edit/test backend | Cancel network probes before storing the new connection | Saving the registration/connection; test observations are advisory |
| Upgrade backend | Cancel discovery, package build and candidate self-test | Signed upload/restart/health-check handoff; that pipeline completes or rolls back |
| Engine refresh | Cancel the requesting wait | Shared cache probes may continue for other consumers |
| Engine CLI update | Cancel preflight; Stop update ends an already-running updater process group, retains output and rechecks its version | Stopping does not undo package files already written by the vendor updater |
| Completion-command test | Cancel the local or relayed command process group | Completed command effects remain; older remote nodes cannot revoke a submitted command |
| Listener verification | Cancel preparation or the direct browser proof; no settings save or restart follows | Settings commit and graceful restart handoff |
| Workspace sync | Cancel manifest discovery | Replacing an expired provider lease, or reconciliation begins writing preserved conflict copies, applying batches and updating its baseline |
| Side question | Ask becomes Cancel question, including on other connected consoles; withdraw only the pending native question | An answer already received remains; cancellation never stops or steers the main turn |
| Full-history search | Search becomes Cancel; Escape, a replacement search or closing its tab aborts outstanding browser waits and stops the instance's own search | Read-only; another backend's search ends within its 8-second limit |
| Sign-in/setup | Stop waiting or Escape aborts the browser request, preserves input and suppresses late navigation | Does not reverse an account/session already created; retry first rechecks sign-in/setup state |

Operations that already had an exit were checked: running agent turns and
compact use Stop; queued/held work has removal controls; uploads have removable
chips and discard cleanup; VNC connects have request-scoped cancellation and
late-success reclamation; terminal startup has tab close and late-ID cleanup;
VNC/browser/terminal reconnections stop when their views close. Read-only sheets,
menus, history and Settings loads remain dismissible/navigable and guard against
writing obsolete results into disconnected views. Small confirmed writes,
deletions, permission responses and published restart handoffs are commits,
not reversible preparation. A queued graceful restart still follows the
existing drain and handoff rules.

## Shared implementation

`puppy/operations.py` owns the additive `operation-cancel-v1` contract. Only
explicitly decorated handlers participate. The browser passes a fresh random
`X-Puppy-Operation` header and uses authenticated
`GET`/`DELETE /api/operations/{id}` on the executing backend. IDs are scoped to
the authenticated principal. A cancel arriving before its POST reserves a
cancellation tombstone; duplicate POSTs cannot start work again. Records are
bounded, transient, expire ten minutes after completion and are not persisted
or included in backups. Active records are never evicted.

Cancellation is cooperative. Worker copies, Git processes and compressed
archive streams check it; cancellation-safe asynchronous waits cancel and drain
their child. `run_process` ends a child that a cancel or its deadline stops
through `end_group`: SIGTERM to its process group first, and SIGKILL to whatever
is left `TERM_GRACE` (2 s) later. Git answers SIGTERM by taking away the lock
files it holds, which a SIGKILL leaves behind for good: until v1.0.665 a
cancelled task apply left its private index's lock, and every later review or
apply of that task was refused with git's "File exists". A child's input
(`run_process(input=...)`) is an unlinked temporary file it reads at its own
pace, never a pipe: Python's `communicate` sends input only in the call that
carries it, and a pipe fed by the first 0.1 s wait alone stalled any child
that had not read it all by then - until v1.0.667 git, given a large project's
file list for a task's snapshot of Main, waited out its ten-minute deadline. Threads retain their owning operation and locks until cleanup
finishes. `commit()` arbitrates cancellation under the same lock before an
irreversible step. A refused cancellation is presented as Finishing with Close,
not as success. Accepted cancellation keeps the dialog visible until the owner
reports cleanup complete. Failed cancellation remains visible and retryable.
A lost HTTP reply triggers best-effort cancellation without claiming rollback.
A relayed operation (the controller's proxy sees its `X-Puppy-Operation`
header) waits for its answer up to `PROXY_OPERATION_TIMEOUT` (six hours) rather
than the 60 seconds of an ordinary relayed request: until v1.0.665 a task review
or apply still working after a minute was cut off and its backend called
offline. The task review, apply, refresh, removal and creation requests carry
no deadline of their own in the console either: their dialog's clock and Cancel
belong to the person, where a 120- or 180-second deadline used to cancel work
that was still under way.
Waiting for session, project or sync ownership is also cancellable, as is waiting
to hear whether a [drive answers](silent-drives.md); a waiter
never releases another operation's lock. When Puppy stops it waits for accepted
copies, applies and moves as long as their drives answer, and twenty seconds for
other operations still under way. Browser launch failure waits for its
closed profile to be removed before completing cancellation.

`operations.report(phase, detail)` says what the current operation is doing, from
the event loop or any thread it owns: the step in words, then its running
figures, each at most 120 characters and held only in memory. `GET` adds both to
an operation that is still `running`; past its commit, or once cancelled, the
state alone answers. A handler that reports nothing reads as before.
`run_process(tick=...)` calls back about ten times a second while a child runs,
which is how a task's clone turns git's own progress into that line.

`operationRequest()` is the shared console progress surface. Its one line shows
the step and figures with the time since the request at its end, counted by the
console each second so a step that says nothing new, or a backend that names
none, still shows that work is going on. The line is cut short rather than
wrapped - the figures first, never the clock - so the dialog keeps its height,
and only a change of step is announced to assistive technology. Cancel, Escape and
backdrop dismissal use the same handler. It is deferred: the dialog is built
only if the request is still running `CANCEL_DIALOG_DELAY` (five seconds) later,
so an operation that answers sooner neither interrupts nor takes the focus, and
no operation state is polled for it. A dialog that does open reads that state
immediately, because it arrives in the middle of the work rather than at its
start. The read-only wait uses the same delay. Control queries do not force
sign-in navigation while a restore is replacing authentication state. The API
helper combines caller abort signals with deadlines, including while reading JSON.
The separate public auth page exposes no console assets or instance identity.

The other additive capabilities are:

- `browser-navigation-stop`: viewer socket message `{type:"stop_loading"}`.
- `engine-upgrade-cancel`: `DELETE /api/engines/{key}/upgrade` with the exact
  observed `{started_at}` from `upgrade_started_at`; stale requests are refused.
  `upgrade_stopping` reports an accepted stop until the run settles.
- `side-question-cancel`: `DELETE /api/sessions/{sid}/ask` with `request_id` and
  `expected_turn_id`. Readiness includes `pending_request_id`. Cancellation is
  serialized with stdin writes, recorded as an append-only unanswered result,
  excluded from follow-up history, and ignores late answers.

All execution routes are shared by the full WebUI and headless backend. The
controller-only listener proof also has authenticated
`DELETE /api/settings/bind/prepare` with `{token}` to release its verifier.
Older peers are capability-gated and retain their existing behavior. No config,
database, archive or client-storage shapes changed.

## Verification

`tests/operations_test.py` uses private workspaces, real local HTTP, stub
processes and native-control fixtures. It covers early/duplicate cancellation,
commit races, worker draining, task/browser/copy cleanup on both authenticated
runtimes, cookie-authenticated backup/restore staging cleanup, command child
termination, updater output retention and side-question isolation.
`tests/operation_ui_test.js` exercises real request and modal code against a
hand-turned clock: the deferred dialog and the quick operation that never opens
one, the step, its figures and the running clock, keyboard and backdrop cancellation, cleanup waits, failed cancellation,
commit races, older nodes, abort deadlines and browser loading controls.
Existing task, auth, UI, backend, browser, snapshot, workspace, notification and
listener suites cover the surrounding behavior without paid engine turns. The
separate existing `side_question_test.py` is a live integration test and uses
subscription quota.
