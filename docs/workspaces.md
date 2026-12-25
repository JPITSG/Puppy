# Working folders

Scratch folders, moving a project, and projects that live on another node.

## Scratch workspaces

For sessions whose `workspace_kind` is `temporary`, `puppy/workspaces.py` owns
the disposable, mode-0700 `data/workspaces/session-<random>/` namespace, which
survives reboots. Cleanup must never prune the parent data directory. Never
delete a scratch path without its strict namespace/prefix/owner validation, and
never apply that lifecycle to a normal working directory. Task operation guards
must keep managed copies independent even when data lives inside Main's project.

Scratch promotion is `workspace-move`, POST `sessions/{sid}/workspace/move`:
copy to an unused directory outside data, commit the existing session as
`directory`, then reclaim the strictly validated source. The copy is a project
move's own (`project_move.copy_project`, below): symlinks are copied and never
followed, and named pipes and sockets are recreated and never opened - a pipe
nobody writes to would hold the copy, its locks and every later move for ever,
out of Cancel's reach. Use the shared session/task operation locks and durable
ownership; queued turns must re-read the session after waiting. Keep the
transcript and start fresh native context with a handoff.

## Moving a project

Project moves are `puppy/project_move.py`: the same `workspace/move` route for a
`directory` session, behind additive `project-move` (optional `expected_cwd`
compare field; the answer adds `moved` and `retained`). One `rename` over an
exclusive `mkdir` reservation on one filesystem; otherwise an lstat-only copy
(owners as root, modes, times, xattrs, in-tree hard links, symlinks verbatim,
FIFOs and sockets recreated, then `os.sync`) that Cancel stops before
`operations.commit()`, with the original removed only after
`db.relocate_sessions` commits every path in one transaction.

Every directory session on the node working in the folder - by its own spelling
or its real path, archived too - follows with native context cleared and a
`workspace_move` event; held work stays held. Refuse running or queued sessions
in the folder, lease overlaps, mount points (`/proc/self/mountinfo` sees bind
mounts), top-level system folders and anything holding Puppy's data or program,
its Python or the home folder; test those through `_source` alone, never by
attempting a move.

Hold `session_operation(sid)` and a `workspace_operation` for both paths;
`overlaps_busy` makes nested roots exclude each other for every workspace
operation. `git worktree repair` runs best-effort afterwards. The console's
**Move project** row and the shared `modalMoveWorkspace` name the following
sessions first (`projectMoveFollowers`) and prefill the path, selected, before
the folder list is wired.

## Remote workspaces

Remote workspaces let a session on one node work on a project directory that
lives on another node. `puppy/workspace_sync.py` is the shared node surface
(leases, streamed manifest/fetch/apply, the dirfd/O_NOFOLLOW applier with
per-file SHA-256 + compare-and-swap and an fsync'd crash journal, and the
per-session mirror + sync-barrier grant routes), registered in
`register_execution_api` behind the additive `workspace-provider` and
`workspace-mirror` capabilities.

`puppy/workspace_links.py` is controller-only: it owns the `workspace_links`
table and relays every byte between the two nodes over the channels the
controller already authenticates - nodes never talk to each other or learn each
other's tokens, and node 0 rides loopback through the same channel shape. Keep
reconciles barrier-only (pre-turn, post-turn, manual, idle retry): never write
into a mirror while its engine is mid-turn.

Never silently last-writer-wins - divergent paths become conflicts that keep
both versions until the user picks a side, with losing bytes preserved under
`data/workspace/keeps/<uid>/<generation>/`. A preserved loser is the only copy
of that edit, so it is bounded by SIZE and never aged out silently:
`enforce_keeps_budget` evicts oldest-first above `KEEPS_MAX_BYTES`, never
touches anything inside `KEEPS_MIN_AGE_SECONDS`, and orders by mtime rather than
generation number so a young generation cannot shield older ones.

The linked-workspace sheet shows the total with a deliberate Clear
(`GET`/`DELETE /api/workspaces/{lid}/keeps`). The mirror path
(`data/mirrors/<uid>/<name>`) stays constant because native resume can pin the
cwd, and it is rewritten to the authoritative project path in everything
persisted or broadcast (approval replies translate back). `sessions.workspace` /
`sessions.ws_dirty` and `workspace_links` are persisted state under the
no-migration rule.

Mirrors and leases are rebuildable caches outside snapshot coverage, but a dirty
mirror blocks backup export; pairings whose `/api/ping` `node_uuid`s match must
degrade to a plain direct-directory session instead of mirroring a machine onto
itself.
