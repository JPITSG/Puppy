# Backup and restore

Settings → **Backup & restore** can export an archive to your browser or save
compressed archives on the instance's machine, manually or on a daily schedule.
The controls use the same settings form and status rows as the other cards.

## Scheduled and saved backups

Scheduling starts **off**. Choose **Daily at**, an absolute **Save to directory**
path on the instance's machine, and **Copies to keep** (1–100, initially 7).
The initial time is 03:00 and the initial directory is `backups/` inside the
instance's data directory. Set **Scheduled** and press **Save**; the switch and
all four fields take effect together. The time uses the instance's local clock,
with the same 12/24-hour presentation as the other time settings.

**Run now** queues a backup using the saved directory and retention count. It
works while scheduling is off; save any edits first. A repeated request while
one is pending coalesces into that request. The instance must be running to make
backups. Busy sessions, queued messages, terminals and other snapshot blockers
make the backup wait for idle time. Nothing is stopped to make it run. If a daily
run is overdue after downtime, one backup runs when possible, followed by the
next local day's scheduled time. A failed attempt is logged; the next daily run
still takes place. Turning scheduling off withdraws a scheduled backup still
waiting for idle time, but does not cancel a queued Run now or an active backup.

The destination must be a writable absolute directory without symbolic links.
Missing directories are created. Destinations inside backup contents or staging
are refused to prevent recursive archives. Each saved file is a gzip-compressed
`.tar.gz`, with private file permissions. Saved copies use the same archive
validation and restore path as **Export backup**. They are not encrypted.

Rotation runs only after a new archive has been successfully published. It keeps
the configured number of newest copies across this feature's saved directories;
changing the directory does not forget previous copies. Lowering the count takes
effect after the next successful backup. Only catalogued files with matching
file identities and sizes can be deleted. Other files in the directory are left
alone. A rotation failure is a warning alongside the new backup, and older files
that could not be removed remain listed.

A directory on a [drive that does not answer](silent-drives.md) holds nothing up.
A backup due then is recorded as failed with the reason, before an archive is
built for nothing; copies saved there read **Unavailable** until it answers. A
copy under way when the drive stops answering is given up once the drive has not
answered for ten minutes, and what was written of it is removed as soon as it
does. Stopping Puppy does not wait for such a copy: the next start makes it again.

**Recent backups** shows the next scheduled run or current waiting/running state,
the last 20 outcomes, and any older copies still retained. **Download** links are
authenticated and can be used repeatedly. Missing or changed files are marked
**Unavailable**; copies removed by rotation are marked **Rotated**. Each saved
copy's row ends with a bin that deletes it after a destructive confirmation
naming its time, size, file and directory: only the catalogued file with its
recorded identity is unlinked, and the copy leaves the catalogue and the outcome
history together, so it is never shown as rotated. A copy whose file is already
gone, or whose name now holds another file (or whose directory can no longer be
trusted), only leaves the list - nothing at its place is touched - and the notice
says which. A file that cannot be removed stays listed, with the reason inline.
Deleting is refused while a backup, export or restore runs, and a scheduled or
manual backup waits for a delete in progress, so neither writes over the other's
catalogue. A line with no copy behind it - a failed attempt, or a copy rotation
already removed - ends with the same bin, which clears it from the list at once,
without a confirmation and touching nothing on disk; it is refused under the
same conditions, and a line whose copy is still listed goes only with that copy.
The card
refreshes while visible, preserving unsaved settings and an unchanged history's
scroll and focus. Browser Back/Forward preserves the form and never runs a backup
or replays Save.

## Coverage and restore

All archives include this instance's settings, users, backend registrations,
local sessions and transcripts, uploads, notification history, spelling additions,
token ledger, managed scratch/task copies, TLS identities and saved workspace
conflict copies. The schedule, saved-file catalogue and outcome history travel
with the database, as do session context windows and pending changes.
Each restored window is checked against the installed CLI before use.
An in-flight backup request is omitted from the exported copy
so restoring it cannot replay a Run now.

Saved archive files themselves are excluded; there are no archives inside each
new archive. Restoring the catalogue does not restore those files or relocate the
configured directory. Copies that no longer match the files at their original
locations are unavailable to download. A saved `.tar.gz` can still be selected
through **Import backup** on another instance.

**Export backup** additionally includes the exporting browser's tabs and local
drafts. Scheduled backups and Run now have no browser-local state. Ordinary
project directories, remote backend data, managed-browser profiles and shared
sign-ins, and external engine credentials/native histories are excluded.

### Scratch workspaces and task copies

A scratch workspace (a task's copy, a temporary session's folder) is a working
copy, so a backup takes it the way a task copy is made rather than byte for
byte. Where it is the top of a Git work tree, the archive holds its `.git`, every
file `git ls-files --cached --others --exclude-standard` lists, a repository
nested inside it whole, and its root `AGENTS.md`/`CLAUDE.md` even when ignored.
What the project's own ignore rules exclude - a cache, build output, a chroot an
agent built to run a tool - is left out, and the result names it with its file
count and size. Ignored content never reaches Main through Review and Apply
either, so nothing a task can deliver is lost. A folder that is not a work tree,
or one Git cannot read, is taken whole.

A link inside a working copy is its own content (a chroot's `/var/lock ->
/run/lock`, a Wine prefix's `z: -> /`) and is kept exactly as written, absolute or
pointing out of the copy. A restore writes every link after every file and
refuses an archive that places anything beneath a link, so nothing is ever
written through one. Puppy's own stores - uploads, TLS identities, conflict
copies - still hold only links that stay inside them.

What a backup cannot hold is left out by name instead of failing everything: a
socket, a named pipe or a device (Git lists none of them, so they are found in
the folders it does not ignore), a file past the per-file bound, a name a backup
cannot carry, a folder on another mounted filesystem, an entry that cannot be
read. A copy that alone would take the backup past its 50,000 entries or its
unpacked-size bound is left out whole and restored as a missing copy, as one
whose folder had gone when the backup was made. The backup is still made, as a
warning: a saved backup's history line reads "Backup saved · 1 item left out:
<the session>: run/dev.sock (a socket)", after a clause for what Git ignored
(which alone keeps the line ok), and **Export backup**'s notice carries the same
clauses after "Backup ready". The archive's own format is unchanged; older
archives restore as before.

Import validates the entire archive and requires the instance to be idle. It
then replaces live state atomically, rolling back if installation fails. Export
preparation and import upload/validation can be cancelled; once restore starts
replacing live state, it finishes or rolls back. Only the current database,
configuration and archive shapes are accepted.

## Archive limit

**Archive limit (MiB)** in the same form bounds every archive: Export backup,
Run now and scheduled backups, and Import backup (16–16384 MiB, 512 MiB by
default). Any one file inside may be up to twice the limit and the unpacked
contents up to four times it, never less than the 1 GiB and 2 GiB they always
allowed, with at most 50,000 archive entries. An archive past the limit is
refused with its own size ("snapshot archive is 540 MiB, over the 512 MiB
archive limit"), an import by its declared length before any byte is stored
or as soon as the upload passes it. Each backup or import reads the limit once
when it starts. Lowering it never invalidates copies already saved: they stay
listed and downloadable, though importing one needs a limit it fits.

The limit is its own optional `backup_limit` meta record, `{format: 1,
archive_mib}`, written by **Save** in the same transaction as the schedule. No
record means the default, so a database or archive from before the setting is
current as it is; any other shape is refused at startup and in a restored
archive, never repaired. The record travels with the database like the
schedule, so a restore brings back the limit it was backed up with.

## Implementation

`puppy/backup_schedule.py` owns one daily worker in the full runtime, plus the
strict, versioned `backup_schedule` meta record and the optional `backup_limit`
record beside it; `snapshots.limits()` turns the limit into the archive, file and
unpacked bounds. There is no new database table or configuration migration. Startup and snapshot validation reject malformed
records. The headless backend does not run this controller-only worker.

Routes, all authenticated and uncached:

- `GET /api/snapshot/backups`: settings, current status, outcomes and saved copies.
- `PUT /api/snapshot/backups`: replace the four settings and `archive_limit_mib`
  together; `GET` answers `archive_limit_mib` and its `archive_limit` range
  (`min`, `max`, `default`).
- `POST /api/snapshot/backups/run`: enqueue one saved backup; returns 202.
- `GET /api/snapshot/saved/{id}`: download one retained file; each listed copy
  also carries its `directory`.
- `DELETE /api/snapshot/saved/{id}`: delete one saved copy and forget it; answers
  the new listing plus `deleted`: `deleted`, `missing` (its file was gone) or
  `kept` (another file stands at its name and was left alone). 404 for a copy not
  in the list, 409 while a backup, export or another delete runs (or when the
  file cannot be removed), 503 during a restore.
- `DELETE /api/snapshot/history/{id}`: clear one outcome with no saved copy
  behind it (failed or rotated) from the history; answers the new listing. 404
  for an outcome not in the list, 409 for one whose copy is still listed or while
  a backup, export or delete runs, 503 during a restore.

Manual export and the scheduler share the snapshot freeze and archive builder.
Publication records the completed temporary file before linking its final name,
so restart recovery can finish that publication without building another copy.
Downloads hold a verified open file descriptor; concurrent rotation cannot swap
the bytes being downloaded. Shutdown waits for current backup work to finish.

Archive protection has a single extension point, `ARCHIVE_WRITERS`, after
compression and before publication. Only `none` is accepted today, recorded as
the file's `protection` value. Future encryption can wrap this compressed stream
and add the corresponding validation, decryption and key handling. No encryption,
password controls or key storage are enabled now.

Checks: `python3 tests/backup_schedule_test.py`,
`python3 tests/snapshot_test.py`, `node tests/backup_schedule_ui_test.js`, and
`python3 tests/console_browser_test.py --backup-schedule-only`.

## Contracts in code

`puppy/snapshots.py` owns the versioned full-WebUI backup format. Snapshots
cover Puppy-owned durable data, managed scratch workspaces, and namespaced
browser state; they intentionally never sweep ordinary project directories or
external engine credential/native-session stores. Preserve idle gating, private
staging, strict path/link/type/size and manifest validation, atomic
database/directory replacement, exact current database/config shapes, rollback,
and authenticated one-use downloads.

Any new durable Puppy state must be reviewed for snapshot coverage and added to
`tests/snapshot_test.py` when appropriate.

### Working copies

For a Git working copy, `_plan_scratch` and `_copy_scratch` include `.git`,
the files listed by `git ls-files --cached --others --exclude-standard`,
complete nested repositories and the root `SCRATCH_NOTES`. The backup reports
ignored files through `_git_listing`, which counts each ignored directory as a
single entry. If the directory is not the root of a Git work tree or Git
cannot list it, the backup walks the entire directory.

Links in `scratch/` are kept as written (`_safe_link_target`: absolute and
escaping alike, never followed; the restore writes links last and refuses
content beneath one) while uploads/tls/keeps keep the strict rule. What a backup
cannot hold - sockets, pipes and devices (found by a walk of what Git does not
ignore, `_ignored_by_git`), a file past the per-file bound, a bad name, another
device - is left out by name, and a copy alone past the room left
(`_ScratchFull`) goes whole into `scratch_missing`: never fail the whole backup
for one working copy.

`result["ignored"]`/`["left_out"]` read through `outcome()` into "Backup saved ·
…" (warn only for left-out items) on the scheduler's history line and the export
toast; the manifest shape and `FORMAT_VERSION` are unchanged. The storage
estimate counts scratch through the same plan (`_scratch_bytes`).

### Archive limit in code

Archive size is a setting: the optional exact `backup_limit` meta record
(`{format:1, archive_mib}`, 16-16384, absent = 512) owned by `backup_schedule`
(`validate_limit`, `_load_limit`, `validate_limit_persisted` at startup and in
`_validate_database`), saved by the card's Archive limit field in the same
`meta_apply` as the schedule - never a fifth key in the schedule record, which
would make every existing archive's database an older shape - and read once per
backup or import by `snapshots.limits()`: the archive at it, a file at twice it
and the unpacked contents at four times it, never below `MEMBER_FLOOR_BYTES` (1
GiB) and `EXTRACTED_FLOOR_BYTES` (2 GiB); `over_archive_limit` names the size.

A catalogue entry is bounded by `LIMIT_MAX_MIB`, never the limit in force, so
lowering it keeps saved copies readable.

### Deleting saved copies

A saved copy is deleted by hand from its row's bin (`backup-delete`, after
Download, behind a destructive `modalConfirm`) through `DELETE
/api/snapshot/saved/{id}`: `Scheduler.delete` refuses during a backup, export,
restore or another delete, holds `tick` off with `deleting` while `remove_saved`
unlinks only the identity-checked file (`deleted`/`missing`/`kept`, never a
replacement), then drops the entry and its history line in one save.

A line with no copy behind it (failed, rotated) ends with the same bin, which
clears it without a confirm through `DELETE /api/snapshot/history/{id}`
(`Scheduler.forget`: synchronous, refused under the same conditions and for a
line whose copy is still catalogued). See `tests/backup_schedule_test.py` and
`tests/backup_schedule_ui_test.js`.
