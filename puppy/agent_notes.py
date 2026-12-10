"""Per-session agent notes: the AGENTS.md and CLAUDE.md files in a session's
working directory, which the engines read for standing instructions.

The sidebar shows whether a session has either, and a small editor reads and
writes them in place. The surface is deliberately narrow: exactly these two
names, only inside the session's own working directory, bounded in size, and
registered in ``register_execution_api`` so a remote session's notes are
served by the node that runs it (the console reaches them through the
ordinary proxy). A linked remote workspace is edited in its private mirror,
which is then marked dirty so the controller's next reconcile carries the
change to the authoritative project.

The controller also keeps one size for every session of every backend: a notes
file larger than that turns its mark red in the sidebar. It is the optional
exact ``agent_notes_limit`` meta record (``{format:1, kb}``); absent, nothing
is ever marked.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import tempfile
import threading

from aiohttp import web

from puppy import db, places, session_directories, session_git, workspace_sync

log = logging.getLogger("puppy.agent_notes")

NOTE_FILES = ("AGENTS.md", "CLAUDE.md")
MAX_NOTE_BYTES = 256 * 1024
LIMIT_KEY = "agent_notes_limit"
LIMIT_FORMAT = 1
LIMIT_MAX_KB = 10240
_writing = {}   # folder -> the lock of whoever is writing its notes


class NotesError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def present(cwd) -> list:
    """Names of the note files a session's folder holds, for every session
    payload: what the folder monitor last saw there, none before it has
    looked. Building a payload never waits for a folder."""
    return session_directories.notes(cwd)


def sizes(cwd) -> dict:
    """How many bytes each of those files holds, as last seen."""
    return session_directories.note_sizes(cwd)


def measure(cwd, elsewhere=None) -> dict:
    """The note files that exist as regular files in ``cwd``, with the bytes
    each holds. This goes there, so it is for a thread that has arrived
    (places). A note that is a link to another drive is not gone to: it is
    added to ``elsewhere``, or taken for one that is there, with nothing in
    it, when nobody goes on to find out."""
    out = {}
    if not cwd:
        return out
    try:
        root = os.path.realpath(str(cwd))
    except ValueError:      # no name a folder could have
        return out
    for name in NOTE_FILES:
        path = os.path.join(root, name)
        try:
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                found = places.nearby(path, root)
                if found is None:
                    if elsewhere is None:
                        out[name] = 0
                    else:
                        elsewhere.append(name)
                    continue
                info = os.stat(found[0])
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(info.st_mode):
            out[name] = info.st_size
    return out


def note_size(path):
    """The bytes in a note, or None where there is no such file."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


def validate_limit(value) -> int:
    """A size in KB above which a note is marked; 0 never marks one."""
    if type(value) is not int or not 0 <= value <= LIMIT_MAX_KB:
        raise ValueError("Use a whole number of KB from 0 to {}".format(LIMIT_MAX_KB))
    return value


def limit_kb(connection=None) -> int:
    """The size the user set, 0 while there is none. A record of any other
    shape is refused, never repaired."""
    sql = "SELECT value FROM meta WHERE key=?"
    if connection is not None:
        row = connection.execute(sql, (LIMIT_KEY,)).fetchone()
    else:
        row = db.query_one(sql, (LIMIT_KEY,))
    if row is None:
        return 0
    value = json.loads(row[0])
    if not isinstance(value, dict) or set(value) != {"format", "kb"} or \
            type(value["format"]) is not int or value["format"] != LIMIT_FORMAT or \
            validate_limit(value["kb"]) == 0:
        raise ValueError("the agent notes limit has an unsupported persisted shape")
    return value["kb"]


def validate_persisted(connection) -> None:
    limit_kb(connection)


def publish_limit() -> dict:
    """Tell every console the size, as the ``agent_notes`` state topic."""
    from puppy import runner
    return runner.publish_state({"type": "agent_notes", "limit_kb": limit_kb()})


def set_limit(value) -> None:
    if validate_limit(value):
        db.meta_apply({LIMIT_KEY: {"format": LIMIT_FORMAT, "kb": value}})
    else:
        db.meta_apply(delete_keys=(LIMIT_KEY,))
    publish_limit()


def _validated_name(value) -> str:
    name = str(value or "")
    if name not in NOTE_FILES:
        raise NotesError("name must be one of {}".format(", ".join(NOTE_FILES)))
    return name


def _root(session: dict) -> str:
    root = str(session.get("cwd") or "")
    try:
        info = os.stat(root) if root else None
    except OSError:
        info = None
    if info is None or not stat.S_ISDIR(info.st_mode):
        raise NotesError("the session's working directory is not available on "
                         "this node", 404)
    return root


def _describe_file(root: str, name: str) -> dict:
    path = os.path.join(root, name)
    entry = {"name": name, "exists": False, "text": "", "size": 0,
             "symlink": "", "truncated": False, "readable": True,
             "utf8": True}
    try:
        link = os.readlink(path)
    except OSError:
        link = ""
    if link:
        entry["symlink"] = link
    try:
        info = os.stat(path)
    except OSError:
        return entry
    if not stat.S_ISREG(info.st_mode):
        entry["readable"] = False
        return entry
    entry["exists"] = True
    entry["size"] = int(info.st_size)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_NOTE_BYTES + 1)
    except OSError as exc:
        entry["readable"] = False
        entry["error"] = str(exc)
        return entry
    if len(raw) > MAX_NOTE_BYTES:
        raw = raw[:MAX_NOTE_BYTES]
        entry["truncated"] = True
    try:
        entry["text"] = raw.decode("utf-8")
    except UnicodeDecodeError:
        entry["text"] = raw.decode("utf-8", errors="replace")
        entry["utf8"] = False
    return entry


def describe(session: dict) -> dict:
    root = _root(session)
    files = [_describe_file(root, name) for name in NOTE_FILES]
    return {
        "cwd": workspace_sync.public_cwd(session),
        "max_bytes": MAX_NOTE_BYTES,
        "files": files,
        "present": list(measure(root)),
        # This additive response object also advertises the shared-file editor
        # to consoles talking to a backend with the original notes API.
        "shared": _shared_state(root, files),
    }


def _shared_state(root: str, files: list) -> dict:
    agents, claude = files
    linked = bool(claude["symlink"] and not agents["symlink"] and
                  os.path.abspath(os.path.join(root, claude["symlink"])) ==
                  os.path.abspath(os.path.join(root, "AGENTS.md")))
    available = (all(f["readable"] and f["utf8"] and not f["truncated"] for f in files) and
                 not agents["symlink"] and (not claude["symlink"] or linked) and
                 (not agents["text"] or not claude["text"] or
                  agents["text"] == claude["text"]))
    identities = []
    for name in NOTE_FILES:
        try:
            info = os.lstat(os.path.join(root, name))
            identities.append((info.st_dev, info.st_ino, info.st_mode,
                               info.st_size, info.st_mtime_ns))
        except FileNotFoundError:
            identities.append(None)
        except OSError as exc:
            identities.append({"error": exc.errno})
            available = False
    revision = hashlib.sha256(json.dumps(
        [files, identities], sort_keys=True).encode("utf-8")).hexdigest()
    return {"linked": linked, "available": bool(available), "revision": revision}


def _note_bytes(text) -> bytes:
    if not isinstance(text, str):
        raise NotesError("text must be a string")
    data = text.encode("utf-8")
    if len(data) > MAX_NOTE_BYTES:
        raise NotesError("the file may be at most {} KiB".format(
            MAX_NOTE_BYTES // 1024), 413)
    return data


def write_shared(session: dict, body: dict) -> None:
    """Save one source plus its relative link, or split them into two files.

    Recheck both notes before replacing either: an editor opened before an
    external edit must never discard newly distinct instructions. Stage both
    replacements and retain the old entries for rollback on a failed replace.
    No preference is persisted; the filesystem is the source of truth.
    """
    linked = body.get("shared")
    if type(linked) is not bool:
        raise NotesError("shared must be a boolean")
    root = _root(session)
    current = describe(session)["shared"]
    if body.get("expected_revision") != current["revision"]:
        raise NotesError("the notes changed; reopen the editor before saving", 409)
    if not current["available"]:
        raise NotesError("these notes cannot share a file", 409)
    deleting = body.get("delete") is True
    if deleting:
        if not linked or not current["linked"]:
            raise NotesError("only linked notes can be removed together", 409)
        contents = {}
    elif linked:
        contents = {"AGENTS.md": _note_bytes(body.get("text"))}
    else:
        if not current["linked"]:
            raise NotesError("the notes are no longer linked", 409)
        texts = body.get("texts")
        if not isinstance(texts, dict) or set(texts) != set(NOTE_FILES):
            raise NotesError("texts must contain both note files")
        contents = {name: _note_bytes(texts[name]) for name in NOTE_FILES}
    try:
        with tempfile.TemporaryDirectory(prefix=".agent-notes-", dir=root) as stage:
            originals = {}
            for name in NOTE_FILES:
                path = os.path.join(root, name)
                backup = os.path.join(stage, name + ".old")
                mode = 0o644
                if (name == "AGENTS.md" and not os.path.lexists(path) and
                        os.path.exists(os.path.join(root, "CLAUDE.md"))):
                    mode = stat.S_IMODE(os.stat(os.path.join(root, "CLAUDE.md")).st_mode)
                if os.path.lexists(path):
                    if os.path.islink(path):
                        os.symlink(os.readlink(path), backup)
                        if os.path.exists(path):
                            mode = stat.S_IMODE(os.stat(path).st_mode)
                    else:
                        os.link(path, backup)
                        mode = stat.S_IMODE(os.stat(path).st_mode)
                    originals[name] = backup
                if name in contents:
                    target = os.path.join(stage, name)
                    with open(target, "wb") as handle:
                        handle.write(contents[name])
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.chmod(target, mode)
                elif not deleting:
                    os.symlink("AGENTS.md", os.path.join(stage, name))
            if describe(session)["shared"]["revision"] != current["revision"]:
                raise NotesError("the notes changed; reopen the editor before saving", 409)
            replaced = []
            try:
                for name in NOTE_FILES:
                    path = os.path.join(root, name)
                    if deleting:
                        if os.path.lexists(path):
                            os.unlink(path)
                    else:
                        os.replace(os.path.join(stage, name), path)
                    replaced.append(name)
            except OSError:
                for name in reversed(replaced):
                    path = os.path.join(root, name)
                    if name in originals:
                        os.replace(originals[name], path)
                    elif os.path.lexists(path):
                        os.unlink(path)
                raise
    except OSError as exc:
        raise NotesError("could not save agent notes: {}".format(exc), 500)


def write(session: dict, name: str, text: str) -> None:
    """Replace one note file atomically. A symlinked note (CLAUDE.md pointing
    at AGENTS.md is a common layout) is written through to its target so the
    link survives; a link to anything but a regular file is refused."""
    root = _root(session)
    name = _validated_name(name)
    data = _note_bytes(text)
    path = os.path.join(root, name)
    target = os.path.realpath(path) if os.path.islink(path) else path
    mode = 0o644
    try:
        info = os.stat(target)
        if not stat.S_ISREG(info.st_mode):
            raise NotesError("{} is not a regular file here".format(name), 409)
        mode = stat.S_IMODE(info.st_mode)
    except FileNotFoundError:
        if os.path.islink(path):
            raise NotesError("{} is a dangling link".format(name), 409)
    fd, temporary = tempfile.mkstemp(prefix=".{}.".format(name), suffix=".tmp",
                                     dir=os.path.dirname(target) or root)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise NotesError("could not write {}: {}".format(name, exc), 500)


def remove(session: dict, name: str) -> None:
    root = _root(session)
    name = _validated_name(name)
    path = os.path.join(root, name)
    try:
        os.unlink(path)   # a link is removed as a link, its target untouched
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise NotesError("could not remove {}: {}".format(name, exc), 500)


def _session_or_404(request):
    session = db.get_session(int(request.match_info["sid"]))
    if session is None:
        raise web.HTTPNotFound(text=json.dumps({"error": "session not found"}),
                               content_type="application/json")
    return session


def _touch_linked(session: dict) -> None:
    """An edit inside a linked workspace's mirror is a change the authoritative
    project has not accepted yet; the dirty flag makes the controller carry
    it across at its next reconcile."""
    if workspace_sync.session_workspace(session):
        try:
            db.touch_session(int(session["id"]), ws_dirty=1)
        except Exception:
            log.warning("could not mark session %s workspace dirty",
                        session.get("id"))


def _save(session: dict, body: dict) -> None:
    """One whole change, in the place's own thread."""
    root = os.path.realpath(_root(session))
    with _writing.setdefault(root, threading.Lock()):
        if "shared" in body:
            write_shared(session, body)
        else:
            name = _validated_name(body.get("name"))
            if body.get("delete") is True:
                remove(session, name)
            else:
                write(session, name, body.get("text"))


async def _there(session: dict, function, *args):
    """The session's folder may be on a drive that does not answer, and so may
    a note that is a link."""
    root = session.get("cwd") or ""
    try:
        for name in NOTE_FILES:
            await places.visit(os.path.join(root, name))
        return await places.ask(root, function, session, *args)
    except places.NotAnswering as exc:
        raise NotesError(str(exc), 409)


async def h_get(request: web.Request):
    session = _session_or_404(request)
    try:
        return web.json_response(await _there(session, describe))
    except NotesError as exc:
        return web.json_response({"error": str(exc)}, status=exc.status)


async def h_put(request: web.Request):
    from puppy import runner
    session = _session_or_404(request)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid agent notes request"},
                                 status=400)
    try:
        await _there(session, _save, body)
        _touch_linked(session)
        payload = await _there(session, describe)
    except NotesError as exc:
        return web.json_response({"error": str(exc)}, status=exc.status)
    session_directories.noted(session["cwd"], {
        file["name"]: file["size"] for file in payload["files"] if file["name"] in payload["present"]})
    # a written or removed note is uncommitted work in the directory's repository
    session_git.request(session["cwd"])
    runner.broadcast_sessions()
    return web.json_response(dict(payload, ok=True))


def register(app) -> None:
    app.router.add_get("/api/sessions/{sid:\\d+}/agent-notes", h_get)
    app.router.add_put("/api/sessions/{sid:\\d+}/agent-notes", h_put)
