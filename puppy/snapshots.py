"""Versioned, validated backups of Puppy-owned settings and session state.

Snapshots deliberately exclude ordinary project directories, rebuildable
workspace mirrors/leases, and external engine credential/session stores. They
include the SQLite database, complete config, uploads, browser UI state,
Puppy-managed scratch contents, and preserved conflict losers.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
from typing import Dict, List

from puppy import (__version__, config, db, listener_handoff, operations, runner, terminal,
                   upgrade_contract, uploads, web_tls, workspace_sync,
                   workspaces)

log = logging.getLogger("puppy.snapshots")

FORMAT_VERSION = 3
PRODUCT = "puppy-state"
ARCHIVE_ROOT = "puppy-snapshot"
MIB = 1024 * 1024
GIB = 1024 * MIB
# The archive itself is held to the configured limit (backup_schedule's
# backup_limit, 512 MiB unless set); any one file may be twice that and the
# unpacked contents four times, never less than these floors.
MEMBER_FLOOR_BYTES = GIB
EXTRACTED_FLOOR_BYTES = 2 * GIB
MAX_MEMBERS = 50_000
MAX_UI_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
EXPORT_TTL = 10 * 60
_UI_KEY = re.compile(r"^puppy\.[A-Za-z0-9_.:-]{1,240}$")
_exports: Dict[str, dict] = {}
_exports_lock = threading.Lock()
_work_cleanup_lock = threading.Lock()
_last_work_cleanup = 0.0


class SnapshotError(RuntimeError):
    pass


def limits(archive_mib=None) -> dict:
    """The size bounds of one backup or restore, read once when it starts:
    the compressed archive, any one file in it and everything unpacked."""
    if archive_mib is None:
        from puppy import backup_schedule
        archive_mib = backup_schedule.archive_limit_mib()
    archive = archive_mib * MIB
    return {"archive": archive, "member": max(MEMBER_FLOOR_BYTES, 2 * archive),
            "extracted": max(EXTRACTED_FLOOR_BYTES, 4 * archive)}


def size_text(count: int) -> str:
    """A bound in the unit the setting uses: whole GiB where it is one, else MiB."""
    if count >= GIB and count % GIB == 0:
        return "{} GiB".format(count // GIB)
    return "{} MiB".format(-(-count // MIB))


def over_archive_limit(limit: int, size=None) -> str:
    """The refusal of an archive past the limit, naming its size when known
    (rounded up, so it never reads as the limit itself)."""
    if size is None:
        return "snapshot archive exceeds the {} MiB archive limit".format(limit // MIB)
    return "snapshot archive is {} MiB, over the {} MiB archive limit".format(
        -(-size // MIB), limit // MIB)


class SnapshotBusy(SnapshotError):
    """A consistent snapshot must wait for existing work to finish."""


def storage_usage() -> dict:
    """Approximate live file bytes in the backup scope, without making an archive.

    Include SQLite sidecars in current storage. Never follow links, read file
    contents, or sweep unrelated data (browser profiles, logs, mirrors, exports).
    Active writes may change the total while it is being measured.
    """
    root = Path(config.DATA_DIR).resolve()
    paths = [Path(config.CONFIG_PATH), Path(config.DB_PATH)]
    paths.extend(Path(config.DB_PATH + suffix) for suffix in ("-wal", "-shm"))
    paths.extend(root / name for name in ("uploads", "tls", "workspace/keeps"))
    total = 0
    # scratch workspaces as a backup takes them: without what Git ignores
    # or what it would leave out
    bounds = limits()
    for scratch in {Path(session["cwd"]) for session in db.list_sessions(include_archived=True)
                    if workspaces.is_temporary(session) and workspaces.is_available(session)}:
        try:
            total += _scratch_bytes(scratch, bounds)
        except OSError:
            pass
    deadline = time.monotonic() + 10

    def size(path, dir_fd=None):
        if time.monotonic() > deadline:
            raise SnapshotError("storage measurement timed out")
        try:
            info = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return 0
        return info.st_size if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) else 0

    def failed(exc):
        if not isinstance(exc, FileNotFoundError):
            raise exc

    for path in set(paths):
        total += size(path)
        try:
            if not stat.S_ISDIR(path.lstat().st_mode):
                continue
        except FileNotFoundError:
            continue
        # fwalk checks the opened directory's identity and does not follow
        # symlinks, including a root replaced by a symlink during this scan.
        for _directory, dirs, files, fd in os.fwalk(path, follow_symlinks=False,
                                                  onerror=failed):
            for name in dirs + files:
                total += size(name, fd)
    return {"bytes": total}


def work_root() -> Path:
    global _last_work_cleanup
    root = Path(config.DATA_DIR).resolve() / "snapshots"
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
    except OSError as exc:
        raise SnapshotError("cannot create private snapshot staging: {}".format(exc)) from exc
    uid_getter = getattr(os, "geteuid", None) or getattr(os, "getuid")
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or \
            info.st_uid != int(uid_getter()):
        raise SnapshotError("snapshot staging is not a private service-owned directory")
    try:
        root.chmod(0o700)
    except OSError as exc:
        raise SnapshotError("cannot secure snapshot staging: {}".format(exc)) from exc
    now = time.time()
    with _work_cleanup_lock:
        if now - _last_work_cleanup > 60:
            _last_work_cleanup = now
            for child in root.iterdir():
                if not child.name.startswith(
                        ("export-", "import-", "upload-", ".snapshot-")):
                    continue
                try:
                    if now - child.lstat().st_mtime < 24 * 60 * 60:
                        continue
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(str(child))
                    else:
                        child.unlink()
                except OSError as exc:
                    log.warning("stale snapshot work item retained: %s", exc)
    return root


def blockers() -> List[str]:
    reasons = []
    session_blockers = runner.upgrade_blockers()
    if session_blockers:
        ids = ", ".join(str(item["id"]) for item in session_blockers)
        reasons.append("running or queued session work: {}".format(ids))
    active_terminals = terminal.active_count()
    if active_terminals:
        reasons.append("{} active terminal{}".format(
            active_terminals, "" if active_terminals == 1 else "s"))
    active_uploads = uploads.active_count()
    if active_uploads:
        reasons.append("{} active file upload{}".format(
            active_uploads, "" if active_uploads == 1 else "s"))
    # Mirrors are rebuildable caches and stay outside snapshot coverage, but a
    # mirror holding changes its authoritative project has not accepted yet is
    # user data this archive would silently omit. Idle sessions carry the flag
    # only after a failed post-turn sync, so this clears itself once the
    # controller finishes that sync.
    dirty = [str(row["id"]) for row in db.query(
        "SELECT id FROM sessions WHERE ws_dirty=1")]
    if dirty:
        reasons.append(
            "unsynced remote-workspace changes in session(s): {}".format(
                ", ".join(dirty)))
    # Imported lazily to keep module initialization acyclic. A controller-side
    # automatic upgrade is a durable external mutation just like a manual one,
    # so backup/restore must not race its artifact replacement and restart.
    from puppy import backends
    reasons.extend(backends.upgrade_blockers())
    from puppy import workspace_links
    reasons.extend(workspace_links.snapshot_blockers())
    from puppy import notify
    reasons.extend(notify.snapshot_blockers())
    from puppy import schedules
    reasons.extend(schedules.snapshot_blockers())
    from puppy import session_tasks
    if session_tasks.busy():
        reasons.append("workspace copy, apply, move, push or revert in progress")
    from puppy import session_coordination
    if session_coordination.busy():
        reasons.append("unfinished session requests or coordination workflows")
    return reasons


def validate_ui_state(value) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SnapshotError("browser state must be an object")
    cleaned = {}
    size = 0
    for key, item in value.items():
        if not isinstance(key, str) or not _UI_KEY.fullmatch(key):
            raise SnapshotError("browser state contains an invalid key")
        if not isinstance(item, str):
            raise SnapshotError("browser state values must be strings")
        if key == "puppy.tabs":
            try:
                tabs = json.loads(item)
            except Exception as exc:
                raise SnapshotError("browser tab state is invalid") from exc
            if not isinstance(tabs, dict) or tabs.get("version") != 2 or \
                    set(tabs) != {"version", "tabs", "active", "activeGroup", "layout"} or \
                    not isinstance(tabs.get("tabs"), list) or \
                    not isinstance(tabs.get("layout"), dict) or \
                    (tabs.get("active") is not None and
                     not isinstance(tabs.get("active"), str)) or \
                    (tabs.get("activeGroup") is not None and
                     not isinstance(tabs.get("activeGroup"), str)):
                raise SnapshotError("browser tab state is not current")
        if key.startswith("puppy.sessionTasks.") and key.endswith(".hidden"):
            match = re.fullmatch(r"puppy\.sessionTasks\.[0-9]+\.([1-9][0-9]*)\.hidden", key)
            try:
                hidden = json.loads(item)
            except Exception as exc:
                raise SnapshotError("hidden task tab state is invalid") from exc
            if not match or not isinstance(hidden, list) or len(hidden) > 64 or \
                    not all(type(sid) is int and 0 < sid <= 9007199254740991 and
                            sid != int(match.group(1)) for sid in hidden) or \
                    len(set(hidden)) != len(hidden):
                raise SnapshotError("hidden task tab state is not current")
        size += len(key.encode("utf-8")) + len(item.encode("utf-8"))
        if size > MAX_UI_BYTES:
            raise SnapshotError("browser state is too large")
        cleaned[key] = item
    return cleaned


def _link_target_kept(target: str) -> bool:
    """Whether a working copy's link can be held as written."""
    if not target or len(target) > 4096 or "\x00" in target:
        return False
    try:
        target.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _safe_link_target(relative: PurePosixPath, target: str) -> None:
    """A link Puppy may stage or restore. In a scratch workspace a link is the
    working copy's own content - a chroot's /var/lock -> /run/lock, a Wine
    prefix's z: -> / - kept and restored as written, never followed: the
    restore writes every link after every file and refuses content beneath
    one. Puppy's own stores (uploads, TLS, conflict keeps) only ever hold
    links that stay inside them."""
    if not relative.parts:
        raise SnapshotError("unsafe symbolic link path")
    if relative.parts[0] == "scratch":
        if len(relative.parts) < 3:
            raise SnapshotError("scratch workspace root cannot be a symbolic link")
        if not _link_target_kept(target):
            raise SnapshotError("unsafe symbolic link: {}".format(relative))
        return
    link = PurePosixPath(target)
    if link.is_absolute() or not target or len(target) > 4096 or "\\" in target:
        raise SnapshotError("unsafe symbolic link: {} -> {}".format(relative, target))
    parts = list(relative.parent.parts)
    for part in link.parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise SnapshotError("symbolic link escapes snapshot: {}".format(relative))
            parts.pop()
        else:
            parts.append(part)
    if relative.parts[0] in ("uploads", "tls", "keeps"):
        boundary = relative.parts[:1]
    else:
        raise SnapshotError("symbolic links are not allowed in snapshot metadata")
    if tuple(parts[:len(boundary)]) != tuple(boundary):
        raise SnapshotError("symbolic link leaves its restored data tree: {}".format(relative))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            operations.checkpoint()
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _inventory(root: Path, bounds: dict) -> dict:
    entries = {}
    total = 0
    count = 0
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        relative = PurePosixPath(path.relative_to(root).as_posix())
        if relative.as_posix() == "manifest.json":
            continue
        info = path.lstat()
        count += 1
        if count > MAX_MEMBERS:
            raise SnapshotError("snapshot contains too many files")
        if stat.S_ISDIR(info.st_mode):
            entries[relative.as_posix()] = {
                "type": "directory", "mode": stat.S_IMODE(info.st_mode) & 0o777,
            }
        elif stat.S_ISREG(info.st_mode):
            total += info.st_size
            if info.st_size > bounds["member"] or total > bounds["extracted"]:
                raise SnapshotError(_too_large(bounds))
            entries[relative.as_posix()] = {
                "type": "file", "size": info.st_size, "sha256": _sha256(path),
                "mode": stat.S_IMODE(info.st_mode) & 0o777,
            }
        elif stat.S_ISLNK(info.st_mode):
            target = os.readlink(str(path))
            _safe_link_target(relative, target)
            entries[relative.as_posix()] = {"type": "symlink", "target": target}
        else:
            raise SnapshotError("unsupported file type in snapshot: {}".format(relative))
    return entries


def _too_large(bounds: dict) -> str:
    return "snapshot contents are too large · at most {} per file and {} in all".format(
        size_text(bounds["member"]), size_text(bounds["extracted"]))


def _copy_source_tree(source: Path, destination: Path, namespace: str,
                      budget: dict) -> None:
    """Validate an owned tree before copytree can encounter a FIFO or device."""
    try:
        root_info = source.lstat()
    except FileNotFoundError:
        destination.mkdir(mode=0o700, parents=True)
        return
    if not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode):
        raise SnapshotError("{} storage is not a regular directory".format(namespace))

    stack = [(source, PurePosixPath(namespace))]
    while stack:
        operations.checkpoint()
        directory, relative_dir = stack.pop()
        try:
            with os.scandir(str(directory)) as children:
                for child in children:
                    relative = relative_dir / child.name
                    display = relative.as_posix()
                    try:
                        component_bytes = child.name.encode("utf-8")
                        path_bytes = display.encode("utf-8")
                    except UnicodeEncodeError as exc:
                        raise SnapshotError(
                            "snapshot source contains a non-UTF-8 path") from exc
                    if len(path_bytes) > 4096 or "\\" in display or "\x00" in display or \
                            len(component_bytes) > 255:
                        raise SnapshotError("snapshot source contains an unsupported path")
                    try:
                        info = child.stat(follow_symlinks=False)
                    except OSError as exc:
                        raise SnapshotError(
                            "cannot inspect {}: {}".format(relative, exc)) from exc
                    budget["members"] += 1
                    if budget["members"] > MAX_MEMBERS - 8:
                        raise SnapshotError("snapshot contains too many files")
                    if stat.S_ISDIR(info.st_mode):
                        stack.append((Path(child.path), relative))
                    elif stat.S_ISREG(info.st_mode):
                        budget["bytes"] += info.st_size
                        if info.st_size > budget["limits"]["member"] or \
                                budget["bytes"] > budget["limits"]["extracted"]:
                            raise SnapshotError(_too_large(budget["limits"]))
                    elif stat.S_ISLNK(info.st_mode):
                        try:
                            target = os.readlink(child.path)
                        except OSError as exc:
                            raise SnapshotError(
                                "cannot inspect {}: {}".format(relative, exc)) from exc
                        _safe_link_target(relative, target)
                    else:
                        raise SnapshotError(
                            "snapshot source contains an unsupported file type: {}".format(
                                relative))
        except SnapshotError:
            raise
        except OSError as exc:
            raise SnapshotError("cannot inspect {}: {}".format(relative_dir, exc)) from exc
    shutil.copytree(str(source), str(destination), symlinks=True, copy_function=operations.copy2)


# ---- scratch workspaces ----
# A scratch workspace (a task's copy, a temporary session's folder) is a
# working copy, and backing one up whole made one cache fail every backup:
# a chroot an agent built in a task copy held 50,000 files and links such as
# /var/lock -> /run/lock. A copy that is a Git work tree is kept as a task
# copy is made: its repository, every file Git does not ignore and the notes
# at its root; what the project's own ignore rules exclude is left out and
# named. Whatever cannot be held - a socket, a file past the per-file bound, a
# name a backup cannot carry, another filesystem mounted inside - is left out
# by name, and a copy that alone is past what the backup can still hold is
# left out whole (restored like a missing one), so no workspace fails the
# backup of everything else.

SCRATCH_NOTES = ("AGENTS.md", "CLAUDE.md")
GIT_LIST_SECONDS = 120
_KIND_WORDS = ((stat.S_ISSOCK, "a socket"), (stat.S_ISFIFO, "a named pipe"),
               (stat.S_ISCHR, "a device"), (stat.S_ISBLK, "a device"))


class _ScratchFull(Exception):
    """The copy alone is past what the backup can still hold."""


def _git_listing(root: Path):
    """What Git keeps of a scratch copy that is a work tree: (kept, ignored)
    paths relative to it, the ignored ones collapsed to their folders - or
    None where the copy is not the top of a work tree or Git cannot say, and
    the copy is then taken whole."""
    if not os.path.lexists(str(root / ".git")):
        return None
    from puppy import session_git

    def run(*args):
        argv, env = session_git._git_command(str(root), args)
        result = operations.run_process(argv, env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=GIT_LIST_SECONDS)
        if result.returncode:
            raise SnapshotError(result.stderr.decode("utf-8", "replace").strip()[:300] or
                                "git refused")
        return result.stdout

    try:
        top = os.fsdecode(run("rev-parse", "--show-toplevel").strip())
        if os.path.realpath(top) != os.path.realpath(str(root)):
            return None
        kept = run("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        ignored = run("ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                      "--directory")
    except (SnapshotError, OSError, subprocess.SubprocessError) as exc:
        log.warning("backing up scratch workspace %s whole: git could not list it: %s", root, exc)
        return None
    paths = lambda raw: [os.fsdecode(item) for item in raw.split(b"\0") if item]  # noqa: E731
    # a folder Git ignores whole keeps its slash, for the report
    return [path.rstrip("/") for path in paths(kept)], \
        [path for path in paths(ignored) if path.rstrip("/") not in SCRATCH_NOTES]


def _ignored_by_git(root: Path, paths) -> set:
    """Which of these paths the work tree's own rules ignore; none where Git
    cannot say."""
    from puppy import session_git
    argv, env = session_git._git_command(str(root), ("check-ignore", "-z", "--stdin"))
    try:
        result = operations.run_process(
            argv, env=env, input=b"".join(os.fsencode(path) + b"\0" for path in paths),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=GIT_LIST_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return set()
    if result.returncode not in (0, 1):
        return set()
    return {os.fsdecode(item) for item in result.stdout.split(b"\0") if item}


def _name_problem(rel: str) -> str:
    try:
        encoded = rel.encode("utf-8")
    except UnicodeEncodeError:
        return "a name that is not UTF-8"
    if len(encoded) > 4096 or "\\" in rel or "\x00" in rel or \
            any(len(part.encode("utf-8")) > 255 for part in rel.split("/")):
        return "a name a backup cannot hold"
    return ""


def _plan_scratch(source: Path, namespace: str, budget: dict, count_ignored: bool = True) -> dict:
    """What one scratch workspace puts into the backup, without copying any
    of it: the entries (dirs before what they hold), what is left out and
    why, and what Git ignores there (counted only with ``count_ignored``).
    Raises _ScratchFull when the copy alone is past the room the backup has
    left."""
    from puppy import places
    limit = budget["limits"]["member"]
    room_members = MAX_MEMBERS - 8 - budget["members"]
    room_bytes = budget["limits"]["extracted"] - budget["bytes"]
    plan = {"entries": [], "left_out": [], "ignored": None, "members": 0, "bytes": 0}
    planned = set()
    mounted_word = "another filesystem is mounted there"

    def foreign(rel: str) -> bool:
        """Something mounted right there, known from the kernel's table
        without touching it: a drive that stopped answering inside a copy
        must not hold the backup."""
        return places.mounted(str(source / rel))

    def add(rel: str, info) -> bool:
        """Plan one entry; True for a directory whose contents follow."""
        if rel in planned:
            return False
        reason = _name_problem(rel)
        mode = info.st_mode
        target = None
        if not reason:
            if stat.S_ISDIR(mode):
                pass
            elif stat.S_ISREG(mode):
                if info.st_size > limit:
                    reason = "larger than the {} a backup holds of one file".format(size_text(limit))
            elif stat.S_ISLNK(mode):
                try:
                    target = os.readlink(str(source / rel))
                except OSError:
                    reason = "a link that could not be read"
                else:
                    if not _link_target_kept(target):
                        reason = "a link a backup cannot hold"
            else:
                reason = next((word for test, word in _KIND_WORDS if test(mode)),
                              "a kind of file a backup cannot hold")
        if reason:
            plan["left_out"].append((rel, reason))
            return False
        planned.add(rel)
        kind = "dir" if stat.S_ISDIR(mode) else "file" if stat.S_ISREG(mode) else "link"
        plan["members"] += 1
        if kind == "file":
            plan["bytes"] += info.st_size
        if plan["members"] > room_members:
            raise _ScratchFull("left out whole: past the {:,} entries a backup holds".format(MAX_MEMBERS))
        if plan["bytes"] > room_bytes:
            raise _ScratchFull("left out whole: past the {} a backup unpacks to".format(
                size_text(budget["limits"]["extracted"])))
        plan["entries"].append((rel, kind, info, target))
        return kind == "dir"

    def walk(top: str) -> None:
        stack = [top]
        while stack:
            operations.checkpoint()
            current = stack.pop()
            try:
                with os.scandir(str(source / current) if current else str(source)) as children:
                    found = sorted(children, key=lambda child: child.name)
            except OSError:
                plan["left_out"].append((current or ".", "a folder that could not be read"))
                continue
            for child in found:
                rel = current + "/" + child.name if current else child.name
                try:
                    if child.is_dir(follow_symlinks=False) and foreign(rel):
                        plan["left_out"].append((rel, mounted_word))
                        continue
                    info = child.stat(follow_symlinks=False)
                except OSError:
                    plan["left_out"].append((rel, "could not be read"))
                    continue
                if add(rel, info):
                    stack.append(rel)

    listing = _git_listing(source)
    if listing is None:
        walk("")
        return plan
    kept, ignored = listing
    wanted = set(kept) | {".git"} | {name for name in SCRATCH_NOTES
                                     if os.path.lexists(str(source / name))}
    unreachable = set()
    whole = {".git"}
    for rel in sorted(wanted):
        operations.checkpoint()
        parts = rel.split("/")
        reached = True
        for depth in range(1, len(parts)):
            parent = "/".join(parts[:depth])
            if parent in planned:
                continue
            if parent in unreachable:
                reached = False
                break
            if foreign(parent):
                plan["left_out"].append((parent, mounted_word))
                unreachable.add(parent)
                reached = False
                break
            try:
                info = source.joinpath(parent).lstat()
            except OSError:
                info = None
            # a tracked path under a folder that is now a link or gone is
            # not in the work tree; the link, if any, is listed itself
            if info is None or not stat.S_ISDIR(info.st_mode) or not add(parent, info):
                unreachable.add(parent)
                reached = False
                break
        if not reached:
            continue
        if foreign(rel):
            plan["left_out"].append((rel, mounted_word))
            continue
        try:
            info = source.joinpath(rel).lstat()
        except FileNotFoundError:
            continue            # tracked, deleted from the work tree
        except OSError:
            plan["left_out"].append((rel, "could not be read"))
            continue
        if stat.S_ISDIR(info.st_mode):
            # the repository, or one nested in the copy (Git lists it as a
            # folder and never looks inside), goes whole; another folder is
            # in the listing through the files it holds
            if rel == ".git" or os.path.lexists(str(source / rel / ".git")):
                whole.add(rel)
                if add(rel, info):
                    walk(rel)
            continue
        add(rel, info)
    # Git lists no socket, pipe or device at all: find those in the folders
    # it does not ignore, and name the ones its rules do not ignore either
    pruned = whole | {path.rstrip("/") for path in ignored if path.endswith("/")}
    specials, stack = [], [""]
    while stack:
        operations.checkpoint()
        current = stack.pop()
        try:
            with os.scandir(str(source / current) if current else str(source)) as children:
                found = list(children)
        except OSError:
            continue
        for child in found:
            rel = current + "/" + child.name if current else child.name
            try:
                if child.is_dir(follow_symlinks=False):
                    if rel not in pruned and not foreign(rel):
                        stack.append(rel)
                elif not child.is_file(follow_symlinks=False) and not child.is_symlink():
                    specials.append(rel)
            except OSError:
                continue
    if specials:
        skipped = _ignored_by_git(source, specials)
        for rel in sorted(specials):
            if rel in skipped:
                continue
            try:
                info = source.joinpath(rel).lstat()
            except OSError:
                continue
            add(rel, info)
    files = size = 0
    for shown in ignored if count_ignored else ():
        path = str(source / shown.rstrip("/"))
        if places.mounted(path):
            continue
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            files += 1
            size += info.st_size if stat.S_ISREG(info.st_mode) else 0
            continue
        for directory, dirs, names in os.walk(path):
            operations.checkpoint()
            keep = []
            for name in dirs:
                inside = os.path.join(directory, name)
                if places.mounted(inside):
                    continue
                try:
                    entry = os.lstat(inside)
                except OSError:
                    continue
                if stat.S_ISLNK(entry.st_mode):
                    files += 1
                else:
                    keep.append(name)
            dirs[:] = keep
            for name in names:
                try:
                    entry = os.lstat(os.path.join(directory, name))
                except OSError:
                    continue
                files += 1
                size += entry.st_size if stat.S_ISREG(entry.st_mode) else 0
    if ignored:
        plan["ignored"] = {"paths": ignored, "files": files, "bytes": size}
    return plan


def _copy_scratch(source: Path, destination: Path, namespace: str, budget: dict) -> dict:
    """Stage one scratch workspace as `_plan_scratch` says: answers the plan's
    report, or {"whole": reason} when the copy is left out whole."""
    try:
        root_info = source.lstat()
    except OSError as exc:
        return {"whole": "left out whole: could not be read ({})".format(exc.strerror or exc)}
    if not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode):
        return {"whole": "left out whole: not a folder"}
    try:
        plan = _plan_scratch(source, namespace, budget)
    except _ScratchFull as exc:
        return {"whole": str(exc)}
    destination.mkdir(mode=0o700)
    directories = [("", root_info)]
    gone = []
    for rel, kind, info, target in plan["entries"]:
        operations.checkpoint()
        if gone and rel.startswith(tuple(gone)):
            continue
        path = destination / rel
        try:
            if kind == "dir":
                path.mkdir(mode=0o700)
                directories.append((rel, info))
            elif kind == "link":
                os.symlink(target, str(path))
            else:
                operations.copy2(str(source / rel), str(path))
        except FileNotFoundError:
            # gone since the plan was made (the copy is idle, so a rarity):
            # a folder's contents go with it
            plan["left_out"].append((rel, "gone while the backup was made"))
            if kind == "dir":
                gone.append(rel + "/")
        except OSError as exc:
            raise SnapshotError("cannot copy {}/{}: {}".format(namespace, rel, exc)) from exc
    for rel, info in sorted(directories, key=lambda item: item[0].count("/"), reverse=True):
        path = destination / rel if rel else destination
        if path.is_dir():
            os.chmod(str(path), stat.S_IMODE(info.st_mode))
            os.utime(str(path), ns=(info.st_atime_ns, info.st_mtime_ns))
    budget["members"] += plan["members"]
    budget["bytes"] += plan["bytes"]
    return {"left_out": plan["left_out"], "ignored": plan["ignored"]}


def _scratch_bytes(source: Path, bounds: dict) -> int:
    """The bytes a backup would take of this scratch workspace now: what
    `_plan_scratch` keeps (nothing of a copy it would leave out whole)."""
    try:
        plan = _plan_scratch(source, "scratch", {"members": 0, "bytes": 0, "limits": bounds},
                             count_ignored=False)
    except _ScratchFull:
        return 0
    return plan["bytes"] + sum(info.st_size for _rel, kind, info, _target in plan["entries"]
                               if kind == "link")


def _bytes_text(count: int) -> str:
    for unit, size in (("GiB", GIB), ("MiB", MIB), ("KiB", 1024)):
        if count >= size:
            value = count / size
            return "{:.1f} {}".format(value, unit) if value < 10 else "{:,.0f} {}".format(value, unit)
    return "{} bytes".format(count)


def _short(text: str, limit: int = 40) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def outcome(result: dict) -> tuple:
    """How a finished backup reads: its tone and the clauses that follow
    "Backup saved" - what Git ignores and was left out (by design, so still
    ok), and anything else left out (a warning)."""
    clauses = []
    ignored = (result or {}).get("ignored") or []
    if ignored:
        files = sum(item["files"] for item in ignored)
        size = sum(item["bytes"] for item in ignored)
        names = ["{}: {}".format(_short(item["name"], 32), ", ".join(
            _short(path, 40) for path in item["paths"][:3]) +
            (", …" if len(item["paths"]) > 3 else "")) for item in ignored[:3]]
        clauses.append("left out {:,} file{} ({}) Git ignores in {} workspace cop{} ({}{})".format(
            files, "" if files == 1 else "s", _bytes_text(size), len(ignored),
            "y" if len(ignored) == 1 else "ies", "; ".join(names),
            "; …" if len(ignored) > 3 else ""))
    left = (result or {}).get("left_out") or []
    if left:
        shown = ["{}: {}".format(_short(item["name"], 32), item["reason"]) if not item["path"]
                 else "{}: {} ({})".format(_short(item["name"], 32), _short(item["path"], 60),
                                           item["reason"])
                 for item in left[:4]]
        clauses.append("{} left out: {}{}".format(
            "1 item" if len(left) == 1 else "{:,} items".format(len(left)), "; ".join(shown),
            "; and {:,} more".format(len(left) - 4) if len(left) > 4 else ""))
    return ("warn" if left else "ok"), clauses


def _tar_filter(info: tarfile.TarInfo) -> tarfile.TarInfo:
    operations.checkpoint()
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mode &= 0o777
    return info


def create_archive(ui_state: dict) -> dict:
    """Build a private archive and return its path plus non-secret metadata."""
    ui_state = validate_ui_state(ui_state)
    bounds = limits()
    root = work_root()
    temporary = Path(tempfile.mkdtemp(prefix="export-", dir=str(root)))
    stage = temporary / ARCHIVE_ROOT
    archive_tmp = root / (".snapshot-{}.tar.gz.tmp".format(secrets.token_hex(12)))
    archive_path = archive_tmp.with_suffix("")
    try:
        stage.mkdir(mode=0o700)
        (stage / "uploads").mkdir(mode=0o700)
        (stage / "scratch").mkdir(mode=0o700)
        (stage / "keeps").mkdir(mode=0o700)
        source_budget = {"members": 0, "bytes": 0, "limits": bounds}

        db.backup_to(str(stage / "puppy.db"), progress=operations.checkpoint)
        from puppy import backup_schedule
        backup_schedule.prepare_snapshot(stage / "puppy.db")
        _validate_database(stage / "puppy.db")
        cfg = config.export_data()
        (stage / "config.json").write_text(
            json.dumps(cfg, indent=2, sort_keys=True), encoding="utf-8")
        (stage / "config.json").chmod(0o600)
        (stage / "ui.json").write_text(
            json.dumps(ui_state, separators=(",", ":"), sort_keys=True), encoding="utf-8")
        (stage / "ui.json").chmod(0o600)

        uploads = Path(config.DATA_DIR).resolve() / "uploads"
        if uploads.exists() or uploads.is_symlink():
            (stage / "uploads").rmdir()
            _copy_source_tree(uploads, stage / "uploads", "uploads", source_budget)
        tls_dir = Path(config.DATA_DIR).resolve() / "tls"
        if tls_dir.exists() or tls_dir.is_symlink():
            _copy_source_tree(tls_dir, stage / "tls", "tls", source_budget)
        try:
            web_tls.validate_snapshot(stage / "tls", web_tls.load_state())
        except web_tls.WebTLSError as exc:
            raise SnapshotError(
                "WebUI TLS state cannot be backed up: {}".format(exc)) from exc
        keeps_dir = Path(config.DATA_DIR).resolve() / "workspace" / "keeps"
        if keeps_dir.exists() or keeps_dir.is_symlink():
            (stage / "keeps").rmdir()
            _copy_source_tree(keeps_dir, stage / "keeps", "keeps",
                              source_budget)

        scratch_saved = []
        scratch_missing = []
        ignored, left_out = [], []
        sessions = db.list_sessions(include_archived=True)
        for session in sessions:
            if not workspaces.is_temporary(session):
                continue
            if not workspaces.is_available(session):
                scratch_missing.append(session["id"])
                continue
            report = _copy_scratch(
                Path(session["cwd"]), stage / "scratch" / str(session["id"]),
                "scratch/{}".format(session["id"]), source_budget)
            name = session.get("name") or "session {}".format(session["id"])
            if "whole" in report:
                # restored like a copy that was missing when the backup was made
                scratch_missing.append(session["id"])
                left_out.append({"session": session["id"], "name": name, "path": "",
                                 "reason": report["whole"]})
                continue
            scratch_saved.append(session["id"])
            left_out.extend({"session": session["id"], "name": name, "path": rel, "reason": reason}
                            for rel, reason in report["left_out"])
            if report["ignored"]:
                ignored.append(dict(report["ignored"], session=session["id"], name=name))

        manifest = {
            "format": FORMAT_VERSION,
            "product": PRODUCT,
            "source_version": __version__,
            "created_at": int(time.time()),
            "source_data_dir": str(Path(config.DATA_DIR).resolve()),
            "sessions": len(sessions),
            "scratch_saved": scratch_saved,
            "scratch_missing": scratch_missing,
            "files": _inventory(stage, bounds),
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
        (stage / "manifest.json").chmod(0o600)
        if 1 + sum(1 for _path in stage.rglob("*")) > MAX_MEMBERS:
            raise SnapshotError("snapshot contains too many entries")

        with archive_tmp.open("wb") as raw:
            with tarfile.open(fileobj=operations.CheckedIO(raw), mode="w:gz", compresslevel=6) as archive:
                archive.add(str(stage), arcname=ARCHIVE_ROOT, recursive=True,
                            filter=_tar_filter)
        size = archive_tmp.stat().st_size
        if size > bounds["archive"]:
            raise SnapshotError(over_archive_limit(bounds["archive"], size))
        operations.checkpoint()
        os.replace(str(archive_tmp), str(archive_path))
        archive_path.chmod(0o600)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(manifest["created_at"]))
        return {
            "path": str(archive_path),
            "filename": "puppy-snapshot-{}.tar.gz".format(stamp),
            "size": size,
            "sessions": len(sessions),
            "ignored": ignored,
            "left_out": left_out,
        }
    except BaseException:
        for path in (archive_tmp, archive_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        raise
    finally:
        shutil.rmtree(str(temporary), ignore_errors=True)


def _clean_exports(now: float) -> None:
    expired = [token for token, item in _exports.items()
               if now - item["created"] > EXPORT_TTL or not Path(item["path"]).is_file()]
    for token in expired:
        item = _exports.pop(token, None)
        if item:
            try:
                Path(item["path"]).unlink()
            except FileNotFoundError:
                pass


def register_export(result: dict, user: str) -> str:
    token = secrets.token_urlsafe(24)
    with _exports_lock:
        _clean_exports(time.time())
        _exports[token] = {**result, "user": user, "created": time.time()}
    return token


def claim_export(token: str, user: str):
    with _exports_lock:
        _clean_exports(time.time())
        item = _exports.pop(token, None)
    if not item or item["user"] != user:
        if item:
            try:
                Path(item["path"]).unlink()
            except FileNotFoundError:
                pass
        return None
    return item


def expire_export(token: str) -> None:
    with _exports_lock:
        item = _exports.pop(token, None)
    discard_export(item)


def discard_export(item) -> None:
    if not item:
        return
    try:
        Path(item["path"]).unlink()
    except FileNotFoundError:
        pass


def _member_relative(name: str) -> PurePosixPath:
    if not isinstance(name, str) or not name or len(name) > 4096 or "\x00" in name or \
            "\\" in name or name.startswith("/"):
        raise SnapshotError("snapshot contains an unsafe path")
    path = PurePosixPath(name)
    if not path.parts or path.parts[0] != ARCHIVE_ROOT or \
            any(part in ("", ".", "..") for part in path.parts):
        raise SnapshotError("snapshot contains an unsafe path: {}".format(name))
    if any(len(part.encode("utf-8")) > 255 for part in path.parts):
        raise SnapshotError("snapshot path component is too long")
    if len(path.parts) == 1:
        return PurePosixPath(".")
    return PurePosixPath(*path.parts[1:])


def _extract_archive(archive_path: Path, destination: Path, bounds: dict) -> Path:
    raw = archive_path.open("rb")
    try:
        archive = tarfile.open(fileobj=operations.CheckedIO(raw), mode="r:gz")
    except BaseException as exc:
        raw.close()
        if isinstance(exc, (tarfile.TarError, OSError)):
            raise SnapshotError("invalid tar.gz snapshot") from exc
        raise
    with raw, archive:
        members = []
        for member in archive:
            operations.checkpoint()
            members.append(member)
            if len(members) > MAX_MEMBERS:
                raise SnapshotError("snapshot contains too many entries")
        if not members:
            raise SnapshotError("snapshot has an invalid number of entries")
        seen = set()
        links = set()
        total = 0
        validated = []
        for member in members:
            relative = _member_relative(member.name)
            key = relative.as_posix()
            if key in seen:
                raise SnapshotError("snapshot contains duplicate paths")
            seen.add(key)
            if member.isdir():
                kind = "dir"
            elif member.isreg():
                kind = "file"
                if member.size < 0 or member.size > bounds["member"]:
                    raise SnapshotError("snapshot member is larger than the {} per-file limit".format(
                        size_text(bounds["member"])))
                total += member.size
                if total > bounds["extracted"]:
                    raise SnapshotError("snapshot expands beyond the {} limit".format(
                        size_text(bounds["extracted"])))
            elif member.issym():
                kind = "link"
                _safe_link_target(relative, member.linkname)
                links.add(key)
            else:
                raise SnapshotError("snapshot contains an unsupported entry type")
            validated.append((member, relative, kind))
        free = shutil.disk_usage(str(destination.parent)).free
        if total + 64 * 1024 * 1024 > free:
            raise SnapshotError("not enough free space to stage this snapshot")
        for _member, relative, _kind in validated:
            parts = relative.parts
            for index in range(1, len(parts)):
                if PurePosixPath(*parts[:index]).as_posix() in links:
                    raise SnapshotError("snapshot places content beneath a symbolic link")

        root = destination / ARCHIVE_ROOT
        root.mkdir(mode=0o700, parents=True)
        directory_modes = []
        for member, relative, kind in validated:
            operations.checkpoint()
            if relative == PurePosixPath("."):
                if kind != "dir":
                    raise SnapshotError("snapshot root is not a directory")
                continue
            target = root.joinpath(*relative.parts)
            if kind == "dir":
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
                directory_modes.append((target, member.mode & 0o777))
            elif kind == "file":
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise SnapshotError("snapshot file could not be read")
                with source, target.open("xb") as output:
                    remaining = member.size
                    while remaining:
                        operations.checkpoint()
                        chunk = source.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise SnapshotError("snapshot file ended unexpectedly")
                        output.write(chunk)
                        remaining -= len(chunk)
                    if source.read(1):
                        raise SnapshotError("snapshot file exceeds its declared size")
                target.chmod(member.mode & 0o777)
        for member, relative, kind in validated:
            operations.checkpoint()
            if kind != "link":
                continue
            target = root.joinpath(*relative.parts)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.symlink(member.linkname, str(target))
        for target, mode in sorted(directory_modes, key=lambda item: len(item[0].parts),
                                   reverse=True):
            target.chmod(mode)
        root.chmod(0o700)
        return root


def _load_json(path: Path, label: str, max_bytes: int = MAX_UI_BYTES):
    try:
        if path.stat().st_size > max_bytes:
            raise SnapshotError("{} is too large".format(label))
        return json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError("invalid JSON constant {}".format(value))))
    except SnapshotError:
        raise
    except Exception as exc:
        raise SnapshotError("{} is invalid".format(label)) from exc


def _validate_database(path: Path):
    connection = None
    try:
        connection = sqlite3.connect(
            "file:{}?mode=ro&immutable=1".format(path), uri=True)
        connection.row_factory = sqlite3.Row
        check = connection.execute("PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            raise SnapshotError("snapshot database failed its integrity check")
        objects = connection.execute(
            "SELECT type,name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_autoindex_%'").fetchall()
        if any(row["type"] in ("trigger", "view") for row in objects):
            raise SnapshotError("snapshot database contains unsupported executable schema")
        if any("VIRTUAL TABLE" in str(row["sql"] or "").upper() for row in objects):
            raise SnapshotError("snapshot database contains an unsupported virtual table")
        try:
            db.require_current_schema(connection)
        except db.SchemaMismatchError as exc:
            raise SnapshotError("snapshot database schema is not current") from exc
        try:
            runner.validate_persisted_queues(connection)
        except (ValueError, TypeError) as exc:
            raise SnapshotError("snapshot session queue state is not current") from exc
        from puppy import session_links
        try:
            session_links.validate_persisted(connection)
            from puppy import session_tasks
            session_tasks.validate_persisted(connection)
        except (ValueError, TypeError) as exc:
            raise SnapshotError("snapshot session references are not current") from exc
        from puppy import session_titles
        try:
            session_titles.validate_persisted(connection)
        except (ValueError, TypeError) as exc:
            raise SnapshotError("snapshot session title state is not current") from exc
        from puppy import schedules
        try:
            schedules.validate_persisted(connection)
        except (ValueError, TypeError) as exc:
            raise SnapshotError("snapshot schedule state is not current") from exc
        from puppy import agent_notes, browser, previews, system_prompts
        try:
            agent_notes.validate_persisted(connection)
        except (ValueError, TypeError) as exc:
            raise SnapshotError("snapshot database contains an invalid agent notes limit") from exc
        try:
            browser.software_webgl_enabled(connection)
        except ValueError as exc:
            raise SnapshotError("snapshot database contains an invalid software WebGL setting") from exc
        try:
            previews.validate_persisted(connection)
        except (ValueError, TypeError) as exc:
            raise SnapshotError("snapshot database contains invalid previews") from exc
        try:
            system_prompts.validate_persisted(connection)
        except (ValueError, TypeError) as exc:
            raise SnapshotError(
                "snapshot database contains invalid MCP guidance") from exc
        transport_row = connection.execute(
            "SELECT value FROM meta WHERE key=?", (web_tls.STATE_KEY,)).fetchone()
        if transport_row is None:
            raise SnapshotError("snapshot database is missing WebUI transport state")
        try:
            transport = web_tls.normalize_state(json.loads(transport_row["value"]))
        except (ValueError, TypeError, json.JSONDecodeError,
                web_tls.WebTLSError) as exc:
            raise SnapshotError(
                "snapshot database contains invalid WebUI transport state") from exc
        for row in connection.execute("SELECT url,urls FROM backends"):
            try:
                urls = json.loads(row["urls"])
            except Exception as exc:
                raise SnapshotError(
                    "snapshot database contains an invalid backend URL list") from exc
            if not isinstance(urls, list) or not 0 < len(urls) <= 8 or \
                    not all(isinstance(value, str) and value for value in urls) or \
                    urls[0] != row["url"] or len(set(urls)) != len(urls):
                raise SnapshotError(
                    "snapshot database contains an invalid backend URL list")
        invalid_draft = connection.execute(
            "SELECT 1 FROM session_drafts d LEFT JOIN sessions s ON s.id=d.session_id "
            "WHERE s.id IS NULL OR typeof(d.text)!='text' OR "
            "typeof(d.revision)!='integer' OR d.revision<0 OR "
            "typeof(d.updated_at) NOT IN ('integer','real') OR "
            "d.updated_at<0 OR length(d.text)>? LIMIT 1",
            (db.MAX_DRAFT_CHARS,)).fetchone()
        if invalid_draft is not None:
            raise SnapshotError("snapshot database contains an invalid session draft")
        invalid_workspace = connection.execute(
            "SELECT 1 FROM sessions WHERE workspace_kind NOT IN ('directory','temporary') "
            "LIMIT 1").fetchone()
        if invalid_workspace:
            raise SnapshotError("snapshot database contains an invalid workspace type")
        from puppy import notify
        try:
            notify.validate_database_state(connection)
        except ValueError as exc:
            raise SnapshotError(
                "snapshot database contains invalid completion state") from exc
        from puppy import notices
        try:
            notices.validate_persisted(connection)
        except ValueError as exc:
            raise SnapshotError(
                "snapshot database contains invalid notification history") from exc
        from puppy import spelling
        try:
            spelling.validate_persisted(connection)
        except ValueError as exc:
            raise SnapshotError(
                "snapshot database contains an invalid spelling dictionary") from exc
        from puppy import token_usage
        try:
            token_usage.validate_persisted(connection)
        except ValueError as exc:
            raise SnapshotError(
                "snapshot database contains an invalid token usage ledger") from exc
        from puppy import quota
        try:
            quota.validate_persisted(connection)
        except ValueError as exc:
            raise SnapshotError(
                "snapshot database contains an invalid weekly allowance history") from exc
        from puppy import backup_schedule
        try:
            backup_schedule.validate_persisted(connection)
        except ValueError as exc:
            raise SnapshotError("snapshot database contains an invalid backup schedule") from exc
        try:
            backup_schedule.validate_limit_persisted(connection)
        except ValueError as exc:
            raise SnapshotError("snapshot database contains an invalid backup archive limit") from exc
        from puppy import timeouts
        try:
            timeouts.validate_persisted(connection)
        except ValueError as exc:
            raise SnapshotError("snapshot database contains an invalid background task limit") from exc
        orphan = connection.execute(
            "SELECT 1 FROM events e LEFT JOIN sessions s ON s.id=e.session_id "
            "WHERE s.id IS NULL LIMIT 1").fetchone()
        if orphan:
            raise SnapshotError("snapshot database contains orphaned events")
        return (int(connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]),
                transport)
    except SnapshotError:
        raise
    except sqlite3.Error as exc:
        raise SnapshotError("snapshot database is invalid") from exc
    finally:
        if connection is not None:
            connection.close()


def _verify_manifest(root: Path, manifest: dict, bounds: dict) -> None:
    required_manifest = {
        "format", "product", "source_version", "created_at", "source_data_dir",
        "sessions", "scratch_saved", "scratch_missing", "files",
    }
    if not isinstance(manifest, dict) or set(manifest) != required_manifest or \
            manifest.get("product") != PRODUCT or \
            not isinstance(manifest.get("format"), int) or \
            isinstance(manifest.get("format"), bool) or \
            manifest.get("format") != FORMAT_VERSION:
        raise SnapshotError("unsupported Puppy snapshot format")
    source_version = str(manifest.get("source_version") or "")
    try:
        if upgrade_contract.version_key(source_version) > upgrade_contract.version_key(__version__):
            raise SnapshotError(
                "snapshot v{} is newer than this Puppy v{}".format(source_version, __version__))
    except ValueError as exc:
        raise SnapshotError("snapshot has an invalid Puppy version") from exc
    expected = manifest.get("files")
    if not isinstance(expected, dict) or expected != _inventory(root, bounds):
        raise SnapshotError("snapshot contents do not match its manifest")
    sessions = manifest.get("sessions")
    if not isinstance(sessions, int) or isinstance(sessions, bool) or sessions < 0:
        raise SnapshotError("snapshot manifest has an invalid session count")
    source_data = manifest.get("source_data_dir")
    if not isinstance(source_data, str) or not source_data.startswith("/") or \
            not source_data or len(source_data) > 4096:
        raise SnapshotError("snapshot manifest has an invalid source data directory")
    for key in ("scratch_saved", "scratch_missing"):
        values = manifest.get(key)
        if not isinstance(values, list) or any(
                not isinstance(value, int) or isinstance(value, bool) or value < 1
                for value in values) or len(set(values)) != len(values):
            raise SnapshotError("snapshot manifest has invalid scratch-workspace metadata")
    allowed = {"manifest.json", "config.json", "puppy.db", "ui.json",
               "uploads", "scratch", "tls", "keeps"}
    if any(path.name not in allowed for path in root.iterdir()):
        raise SnapshotError("snapshot contains an unknown top-level entry")
    for name in ("config.json", "puppy.db", "ui.json"):
        if not (root / name).is_file() or (root / name).is_symlink():
            raise SnapshotError("snapshot is missing {}".format(name))
    for name in ("uploads", "scratch", "keeps"):
        if not (root / name).is_dir() or (root / name).is_symlink():
            raise SnapshotError("snapshot is missing its {} directory".format(name))


def _prepare_scratch(candidate_db: Path, root: Path, manifest: dict) -> List[str]:
    created = []
    connection = sqlite3.connect(str(candidate_db))
    connection.row_factory = sqlite3.Row
    try:
        temporary = connection.execute(
            "SELECT id,cwd FROM sessions WHERE workspace_kind='temporary'").fetchall()
        expected_ids = {str(row["id"]) for row in temporary}
        scratch_root = root / "scratch"
        scratch_items = list(scratch_root.iterdir()) if scratch_root.is_dir() else []
        if any(not item.is_dir() or item.is_symlink() for item in scratch_items):
            raise SnapshotError("snapshot contains an invalid scratch workspace")
        actual_ids = {item.name for item in scratch_items}
        if not actual_ids.issubset(expected_ids):
            raise SnapshotError("snapshot contains an unknown scratch workspace")
        saved = {str(value) for value in manifest["scratch_saved"]}
        missing = {str(value) for value in manifest["scratch_missing"]}
        if saved & missing or saved | missing != expected_ids or saved != actual_ids:
            raise SnapshotError("snapshot scratch-workspace metadata is inconsistent")
        for row in temporary:
            sid = str(row["id"])
            new_path = workspaces.create_temporary()
            created.append(new_path)
            if sid in saved:
                shutil.copytree(str(scratch_root / sid), new_path,
                                symlinks=True, dirs_exist_ok=True, copy_function=operations.copy2)
                Path(new_path).chmod(0o700)
            else:
                workspaces.discard_created(new_path)
            connection.execute("UPDATE sessions SET cwd=? WHERE id=?", (new_path, row["id"]))

        source_data = str(manifest.get("source_data_dir") or "").rstrip("/")
        destination_data = str(Path(config.DATA_DIR).resolve()).rstrip("/")
        if source_data and source_data != destination_data:
            connection.execute(
                "UPDATE events SET payload=replace(payload, ?, ?)",
                (source_data + "/uploads/", destination_data + "/uploads/"))
            connection.execute(
                "UPDATE session_drafts SET text=replace(text, ?, ?)",
                (source_data + "/uploads/", destination_data + "/uploads/"))
        from puppy import tool_calls
        tool_calls.recover(connection, tool_calls.RESTORED)
        connection.execute("UPDATE sessions SET status='idle'")
        connection.commit()
        return created
    except BaseException:
        connection.rollback()
        for path in created:
            workspaces.discard_created(path)
        raise
    finally:
        connection.close()


def _linked_descriptor(raw) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except (TypeError, ValueError):
        value = None
    if not isinstance(value, dict) or set(value) != {"uid", "root", "node", "label"}:
        raise SnapshotError(
            "snapshot database contains an invalid linked-workspace descriptor")
    uid, root, node, label = (value.get("uid"), value.get("root"),
                              value.get("node"), value.get("label"))
    try:
        workspace_sync.mirror_base(uid)
    except workspace_sync.SyncError as exc:
        raise SnapshotError(
            "snapshot database contains an invalid linked-workspace id") from exc
    if not isinstance(root, str) or not root.startswith("/") or \
            os.path.normpath(root) != root or not 1 < len(root) <= 4096 or \
            "\x00" in root or not isinstance(node, str) or len(node) > 80 or \
            not isinstance(label, str) or len(label) > 512:
        raise SnapshotError(
            "snapshot database contains an invalid linked-workspace descriptor")
    return value


def _prepare_mirrors(candidate_db: Path, temporary: Path,
                     manifest: dict) -> dict:
    """Create empty, reset-marked mirror trees at their stable live paths.

    Mirrors and three-way bases are caches, so archive bytes never seed them.
    The reset marker makes the first capable controller pull from the
    authoritative workspace before acknowledging the reset.
    """
    prepared_mirrors = temporary / "prepared-mirrors"
    prepared_base = temporary / "prepared-workspace-base"
    prepared_mirrors.mkdir(mode=0o700)
    prepared_base.mkdir(mode=0o700)
    source_data = os.path.normpath(str(manifest["source_data_dir"]))
    live_data = os.path.normpath(str(Path(config.DATA_DIR).resolve()))
    connection = sqlite3.connect(str(candidate_db))
    connection.row_factory = sqlite3.Row
    seen = set()
    try:
        rows = connection.execute(
            "SELECT id,cwd,workspace,workspace_kind,ws_dirty,native_session_id "
            "FROM sessions").fetchall()
        for row in rows:
            raw = str(row["workspace"] or "")
            if not raw:
                continue
            if row["workspace_kind"] != "directory" or int(row["ws_dirty"]) != 0:
                raise SnapshotError(
                    "snapshot contains a linked workspace with unsynchronized changes")
            descriptor = _linked_descriptor(raw)
            uid = descriptor["uid"]
            if uid in seen:
                raise SnapshotError(
                    "snapshot database reuses a private workspace mirror")
            seen.add(uid)
            leaf = workspace_sync.mirror_leaf(
                os.path.basename(descriptor["root"].rstrip("/")) or "project")
            expected_old = os.path.join(source_data, "mirrors", uid, leaf)
            if os.path.normpath(str(row["cwd"] or "")) != expected_old:
                raise SnapshotError(
                    "snapshot database contains an invalid workspace mirror path")
            base = prepared_mirrors / uid
            tree = base / leaf
            tree.mkdir(mode=0o700, parents=True)
            base.chmod(0o700)
            workspace_sync.mark_mirror_reset(
                str(base), secrets.token_hex(16))
            live_cwd = os.path.join(live_data, "mirrors", uid, leaf)
            clear_native = live_cwd != expected_old
            connection.execute(
                "UPDATE sessions SET cwd=?,native_session_id=? WHERE id=?",
                (live_cwd, "" if clear_native else row["native_session_id"],
                 row["id"]))
            if clear_native:
                connection.execute("DELETE FROM meta WHERE key=?",
                                   ("session_undo.{}".format(row["id"]),))
        # A restored controller must rediscover both sides and rebuild each
        # excluded three-way base before reporting a link as synchronized.
        connection.execute(
            "UPDATE workspace_links SET state='init',conflicts='[]',"
            "resolutions='{}',last_error=''")
        connection.commit()
        return {"mirrors": str(prepared_mirrors),
                "base": str(prepared_base)}
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def stage_import(archive_path: str) -> dict:
    """Extract, validate, and prepare a restore without touching live state."""
    archive = Path(archive_path)
    bounds = limits()
    if not archive.is_file():
        raise SnapshotError("snapshot archive is missing")
    if archive.stat().st_size > bounds["archive"]:
        raise SnapshotError(over_archive_limit(bounds["archive"], archive.stat().st_size))
    temporary = Path(tempfile.mkdtemp(prefix="import-", dir=str(work_root())))
    created_scratch = []
    try:
        root = _extract_archive(archive, temporary / "extracted", bounds)
        manifest = _load_json(
            root / "manifest.json", "snapshot manifest", MAX_MANIFEST_BYTES)
        _verify_manifest(root, manifest, bounds)
        try:
            cfg = config.normalize_import(_load_json(root / "config.json", "snapshot config"))
        except ValueError as exc:
            raise SnapshotError("snapshot config is invalid: {}".format(exc)) from exc
        ui = validate_ui_state(_load_json(root / "ui.json", "browser state"))
        candidate_db = root / "puppy.db"
        session_count, transport = _validate_database(candidate_db)
        if session_count != manifest["sessions"]:
            raise SnapshotError("snapshot session count does not match its database")
        try:
            web_tls.validate_snapshot(root / "tls", transport)
        except web_tls.WebTLSError as exc:
            raise SnapshotError("snapshot WebUI TLS state is invalid: {}".format(exc)) from exc
        created_scratch = _prepare_scratch(candidate_db, root, manifest)
        prepared_workspace = _prepare_mirrors(candidate_db, temporary, manifest)
        return {
            "temporary": str(temporary), "root": str(root), "database": str(candidate_db),
            "config": cfg, "ui": ui, "manifest": manifest,
            "created_scratch": created_scratch,
            "prepared_mirrors": prepared_workspace["mirrors"],
            "prepared_workspace_base": prepared_workspace["base"],
        }
    except BaseException:
        for path in created_scratch:
            workspaces.discard_created(path)
        shutil.rmtree(str(temporary), ignore_errors=True)
        raise


def discard_staged(staged) -> None:
    if not staged:
        return
    for path in staged.get("created_scratch", []):
        workspaces.discard_created(path)
    shutil.rmtree(staged.get("temporary", ""), ignore_errors=True)


def _remove_exact(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
        shutil.rmtree(str(path))
    else:
        path.unlink()


def commit_import(staged: dict) -> dict:
    """Install a fully staged snapshot, rolling back every live file on error."""
    root = Path(staged["root"])
    rollback = Path(tempfile.mkdtemp(prefix="rollback-", dir=str(work_root())))
    rollback_db = rollback / "puppy.db"
    db.backup_to(str(rollback_db))
    old_config = config.export_data()
    swapped = []
    database_changed = False
    try:
        trees = (
            ("uploads", Path(config.DATA_DIR).resolve() / "uploads",
             root / "uploads"),
            ("tls", Path(config.DATA_DIR).resolve() / "tls", root / "tls"),
            ("keeps", Path(config.DATA_DIR).resolve() / "workspace" / "keeps",
             root / "keeps"),
            ("workspace-base",
             Path(config.DATA_DIR).resolve() / "workspace" / "base",
             Path(staged["prepared_workspace_base"])),
            ("mirrors", Path(config.DATA_DIR).resolve() / "mirrors",
             Path(staged["prepared_mirrors"])),
        )
        for name, current, incoming in trees:
            current.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            previous = rollback / name
            if current.exists() or current.is_symlink():
                os.replace(str(current), str(previous))
            # Record the tree as soon as its live name may have moved, so an
            # incoming-rename failure still restores the previous directory.
            swapped.append((current, previous))
            if incoming.exists() or incoming.is_symlink():
                os.replace(str(incoming), str(current))

        config.replace_all(staged["config"])
        db.replace_from(staged["database"])
        database_changed = True
    except Exception as exc:
        rollback_errors = []
        try:
            db.replace_from(str(rollback_db))
        except Exception as rollback_exc:
            rollback_errors.append("database: {}".format(rollback_exc))
        try:
            config.replace_all(old_config)
        except Exception as rollback_exc:
            rollback_errors.append("config: {}".format(rollback_exc))
        for current, previous in reversed(swapped):
            try:
                _remove_exact(current)
                if previous.exists() or previous.is_symlink():
                    os.replace(str(previous), str(current))
            except Exception as rollback_exc:
                rollback_errors.append("{}: {}".format(current, rollback_exc))
        if rollback_errors:
            detail = "; rollback errors: {}; recovery files retained in {}".format(
                ", ".join(rollback_errors), rollback)
        else:
            detail = ""
            shutil.rmtree(str(rollback), ignore_errors=True)
        raise SnapshotError("restore failed: {}{}".format(exc, detail)) from exc
    finally:
        if not database_changed:
            for path in staged.get("created_scratch", []):
                workspaces.discard_created(path)

    staged["created_scratch"] = []
    shutil.rmtree(str(rollback), ignore_errors=True)
    try:
        workspaces.cleanup_orphans()
    except Exception as exc:
        log.warning("post-restore scratch cleanup failed: %s", exc)
    # Listener handoffs are intentionally transient and excluded from the
    # archive. A successfully restored identity/configuration must not leave a
    # capability prepared against the state that was just replaced.
    listener_handoff.discard()
    return {
        "ok": True,
        "source_version": staged["manifest"]["source_version"],
        "sessions": staged["manifest"]["sessions"],
        "ui": staged["ui"],
    }
