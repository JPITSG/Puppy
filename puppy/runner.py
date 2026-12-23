"""Turn execution engine. One SessionHub per active session: spawns the engine
CLI per turn, pumps its event stream into the DB and to websocket watchers,
relays interactive approvals, handles interrupts and a simple message queue."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import os
import re
import signal
import time
import uuid

from puppy import (agent_notes, browser_agent, config, db, engine_defaults, files_agent, handoff, notify,
                   engines_agent, preview_agent,
                   places, spawn_agent,
                   system_prompts, task_agent, terminal_agent, vnc_agent,
                   session_agent, session_directories, session_git, session_links, uploads, workspace_sync,
                   workers, workspaces, schedules, session_tasks, session_titles, timeouts,
                   token_usage, tool_calls, tool_loading)
from puppy.drivers import get_driver
from puppy.drivers import base as driver_base
from puppy.drivers import messages as engine_messages
from puppy.drivers.base import clean_env

log = logging.getLogger("puppy.runner")

_hubs = {}
_updates_watchers = {}  # websocket -> one ordered, bounded node-state writer
_update_runtime_id = ""
_update_state = {}       # topic -> last revisioned snapshot
_update_sampled_at = {}  # topic -> monotonic time when that snapshot was received
_update_revisions = {}   # topic -> process-local monotonic revision

UPDATE_STREAM_VERSION = 1
UPDATE_QUEUE_LIMIT = 256

STREAM_LIMIT = 16 * 1024 * 1024
QUEUE_REORDER_HOLD_SECONDS = 30
MAX_LOOP_ITERATIONS = 100
MAX_STEER_CHARS = 128 * 1024
MAX_STEER_TURN_ID_CHARS = 128
MAX_STEERS_PER_TURN = 64
# OpenCode 1.18.30 can acknowledge a concurrent session/prompt just AFTER
# the original prompt's result. Keep reading those replies before stdin EOF.
STEERING_ACK_GRACE = 2.0
# How long a provisional result held for a queued steer (the driver's
# `turn_continue`) waits for the engine to start the round that runs it. The
# CLI starts it within milliseconds; past this the result settles as before.
STEER_CONTINUE_GRACE = 15.0
MAX_SIDE_QUESTION_CHARS = 16 * 1024
MAX_SIDE_QUESTIONS_PER_TURN = 32
# Probed on claude 2.1.258: a side question can resolve seconds AFTER the
# turn's own result, and closing stdin ends it outright. A turn therefore
# holds its process open for a bounded grace rather than throwing away an
# answer the user already paid for.
SIDE_QUESTION_GRACE = 90.0
# How long a stop of one background task may wait for the engine's answer.
TASK_STOP_TIMEOUT = 15.0
_TASK_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
STEER_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def hub(session_id: int) -> "SessionHub":
    h = _hubs.get(session_id)
    if h is None:
        h = SessionHub(session_id)
        _hubs[session_id] = h
    return h


# Why nothing may start in a session whose working folder is gone. The
# console says the same in its own words; this is what a refused request
# answers with.
FOLDER_PAUSED = "The working folder is unavailable · this session waits until it is back"


def folder_paused(session) -> str:
    """Why nothing may start in this session: its working folder is
    unavailable to the node. Empty when it is not, or when nobody knows yet.

    The node's own cached verdict (session_directories) is the evidence -
    never a filesystem call here, on the loop - so an unknown folder is not a
    missing one. A scratch Main is never paused: its next turn gives it a new
    folder, as it always has. A task's copy, a linked session's mirror and an
    ordinary project folder cannot be made again, so their work waits for the
    folder, and folders_returned moves it on once the folder is back."""
    if not session:
        return ""
    if workspaces.is_temporary(session) and session_tasks.record(int(session["id"])) is None:
        return ""
    if session_directories.record(session.get("cwd")) is not False:
        return ""
    return FOLDER_PAUSED


def folders_returned(cwds) -> None:
    """Working folders the node can read again: a queue that waited for one
    moves on, as if the turn ahead of it had just ended."""
    cwds = {str(cwd) for cwd in cwds or () if cwd}
    if not cwds:
        return
    for session_id, h in list(_hubs.items()):
        if h.status == "running" or not h.queue:
            continue
        session = db.get_session(session_id)
        if session is not None and str(session.get("cwd") or "") in cwds:
            h._start_queue_if_ready()


def drop_hub(session_id: int) -> None:
    """Forget a session's hub when the session itself is being deleted.

    Queued and held work is discarded with its session before the asynchronous
    kill() runs, so parking cannot resurrect the durable queue record that
    db.delete_session removes. Shutdown keeps its parking semantics by calling
    kill() directly instead."""
    h = _hubs.pop(session_id, None)
    if h:
        h.queue.clear()
        h.held.clear()
        h.paused_queue.clear()
        asyncio.ensure_future(h.kill())
    driver_base.undo_state_clear(session_id)


# ---- session-list broadcasting ----

def _is_queued_config(item) -> bool:
    """Queue items are prompt strings, except pending configuration changes
    and pending engine switches."""
    return isinstance(item, dict) and item.get("kind") == "config"


def _is_queued_tool(item) -> bool:
    """A session tool waiting its turn: runnable like a prompt, ordered like a
    change, and tagged with the engine that accepted it."""
    return isinstance(item, dict) and item.get("kind") == "tool"


def _is_queued_turn(item) -> bool:
    """Only prompts and session tools start turns."""
    return isinstance(item, str) or _is_queued_tool(item)


def _is_queued_retry(item) -> bool:
    """The same prompt again after an engine's transient failure. Started
    directly by the turn that failed, ahead of the queue; never queued,
    persisted, or shown as a queue row."""
    return isinstance(item, dict) and item.get("kind") == "retry"


# Back-off before each further attempt at a prompt whose engine reported a
# transient failure (claude's OAuth refresh lock timeout says "retry in a
# minute"; a lock left by a dead process stays in the way for about that
# long). Three attempts in all.
ENGINE_RETRY_DELAYS = (30.0, 60.0)
ENGINE_MAX_ATTEMPTS = len(ENGINE_RETRY_DELAYS) + 1


# the session tools a console may request; drivers say which they offer
SESSION_TOOLS = {"compact": "Compact context", "undo": "Undo last turn"}


def _engine_label(key: str) -> str:
    """An engine's own name for the transcript, or its key when this node
    has no such driver."""
    try:
        return get_driver(key).label
    except KeyError:
        return key


def _queued_tool_key(fields: dict) -> str:
    return "tool:{}:{}".format(fields.get("engine") or "", fields.get("tool") or "")


def _is_queued_engine(item) -> bool:
    """A pending engine switch holding its place in the message queue."""
    return isinstance(item, dict) and item.get("kind") == "engine"


def _queued_config_key(fields: dict) -> str:
    """Stable identity a console echoes back to cancel a pending change."""
    return "config:" + json.dumps(fields, sort_keys=True)


def _queued_engine_key(fields: dict) -> str:
    """The same cancel identity for a pending engine switch; the distinct
    prefix can never collide with a configuration change."""
    return "engine:" + json.dumps(fields, sort_keys=True)


def _queued_item_key(item: dict) -> str:
    fields = item.get("fields") or {}
    if _is_queued_engine(item):
        return _queued_engine_key(fields)
    if _is_queued_tool(item):
        return _queued_tool_key(fields)
    return _queued_config_key(fields)


def _queued_item_wire(item):
    """Wire form of one queue entry: prompts are strings; a pending change
    is a {kind, key, ...fields} entry. Config rows carry the engine
    whose catalog validated them, engine rows the switch target."""
    if not isinstance(item, dict):
        return item
    entry = {"kind": item["kind"], "key": item["key"]}
    entry.update(item["fields"])
    return entry


def _valid_restored_item(item) -> bool:
    """Exactly the current queue-item shape; anything older is rejected rather
    than converted (every config row must name the engine that validated it,
    and every engine row carries all target defaults)."""
    if isinstance(item, str):
        return bool(item.strip())
    if not isinstance(item, dict) or set(item) != {"kind", "fields", "key"}:
        return False
    fields = item.get("fields") if isinstance(item, dict) else None
    if not isinstance(fields, dict) or not str(fields.get("engine") or ""):
        return False
    if not all(isinstance(value, str) for value in fields.values()):
        return False
    if item["key"] != _queued_item_key(item):
        return False
    if _is_queued_engine(item):
        if set(fields) != {"engine", "model", "effort", "permission_mode",
                           "fast_mode"}:
            return False
    elif _is_queued_tool(item):
        if set(fields) != {"engine", "tool"}:
            return False
        try:
            driver = get_driver(fields["engine"])
        except KeyError:
            return False
        return fields["tool"] in [str(option.get("value") or "")
                                  for option in driver.tool_options()]
    elif _is_queued_config(item):
        if "context_window" in fields:
            return set(fields) == {"engine", "window_model", "context_window"} and \
                len(fields["window_model"]) <= config.MAX_MODEL_ID_CHARS and \
                bool(re.fullmatch(r"0|[1-9][0-9]{0,9}", fields["context_window"])) and \
                int(fields["context_window"]) <= 2**31 - 1
        if not set(fields).issubset(
                {"engine", "model", "effort", "permission_mode", "fast_mode"}) or not \
                any(k in fields for k in
                    ("model", "effort", "permission_mode", "fast_mode")):
            return False
    else:
        return False
    if "permission_mode" in fields:
        try:
            driver = get_driver(fields["engine"])
        except KeyError:
            return False
        if fields["permission_mode"] not in [
                str(option.get("value") or "") for option in
                driver.permission_options()]:
            return False
    if "fast_mode" in fields and fields["fast_mode"] not in ("on", "off"):
        return False
    return True


def validate_queue_record(value):
    """Reject a non-current durable queue without dropping or repairing work."""
    if not isinstance(value, dict) or set(value) != {"queue", "held", "paused"} or \
            any(not isinstance(value[key], list) for key in ("queue", "held", "paused")):
        raise ValueError("session queue state is not current")
    if not value["queue"] and not value["held"]:
        raise ValueError("empty session queue records must be absent")
    if not all(_valid_restored_item(item) for item in value["queue"] + value["held"]):
        raise ValueError("session queue contains a non-current item")
    paused = value["paused"]
    if any(type(index) is not int or not 0 <= index < len(value["queue"]) or
           not isinstance(value["queue"][index], str) for index in paused) or \
            paused != sorted(set(paused)):
        raise ValueError("session queue pause state is not current")
    return value


def validate_persisted_queues(connection):
    session_ids = {row[0] for row in connection.execute("SELECT id FROM sessions")}
    for key, raw in connection.execute(
            "SELECT key,value FROM meta WHERE key GLOB 'session_queue.*'"):
        suffix = key[len("session_queue."):]
        if not re.fullmatch(r"[1-9][0-9]*", suffix) or int(suffix) not in session_ids:
            raise ValueError("session queue owner is not current")
        validate_queue_record(json.loads(raw))


def _config_after(session: dict, items) -> dict:
    """The target configuration left in force after the given queue rows apply
    in their visible order. Config rows whose validating engine no longer
    matches the engine at their position are skipped, exactly as application
    skips them."""
    cfg = {"engine": str(session.get("engine") or ""),
           "model": str(session.get("model") or ""),
           "context_window": str(session.get("context_window") or 0),
           "effort": str(session.get("effort") or ""),
           "permission_mode": str(session.get("permission_mode") or ""),
           "fast_mode": "on" if session.get("fast_mode") else "off"}
    for item in items:
        if not isinstance(item, dict):
            continue
        fields = item.get("fields") or {}
        if _is_queued_engine(item):
            cfg["engine"] = str(fields.get("engine") or "")
            cfg["context_window"] = "0"
            cfg["model"] = str(fields.get("model") or "")
            cfg["effort"] = str(fields.get("effort") or "")
            cfg["permission_mode"] = str(fields.get("permission_mode") or "")
            cfg["fast_mode"] = str(fields.get("fast_mode") or "off")
        elif str(fields.get("engine") or "") == cfg["engine"]:
            if "model" in fields and fields["model"] != cfg["model"]:
                cfg["context_window"] = "0"
            if fields.get("window_model") == cfg["model"]:
                cfg["context_window"] = fields["context_window"]
            for k in ("model", "effort", "permission_mode", "fast_mode"):
                if k in fields:
                    cfg[k] = str(fields.get(k) or "")
    return cfg


def loop_config_drivers(configurations, iterations) -> dict:
    """Check the optional wire list before refreshing any engine catalogs."""
    if type(iterations) is not int or not 1 <= iterations <= MAX_LOOP_ITERATIONS or \
            not isinstance(configurations, list) or len(configurations) != iterations:
        raise ValueError("supply one configuration for each iteration (1 to {})".format(
            MAX_LOOP_ITERATIONS))
    drivers = {}
    for index, row in enumerate(configurations, 1):
        if not isinstance(row, dict) or set(row) != {"engine", "model", "effort"} or \
                any(not isinstance(value, str) for value in row.values()):
            raise ValueError("iteration {} must contain engine, model and effort text".format(index))
        try:
            drivers[row["engine"]] = get_driver(row["engine"])
        except KeyError:
            raise ValueError("iteration {} has an unknown engine".format(index)) from None
    return drivers


def parse_used_config(raw):
    """Requested {model, effort} of the last turn sent to this engine.

    ``last_model`` is the separate engine-confirmed effective model.  Keeping
    the two sources distinct matters when a provider reroutes a request: the
    requested pair still decides whether the picker introduced a new segment,
    while transcript provenance must prefer the model the engine reported.
    """
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    return {"model": str(data.get("model") or ""), "effort": str(data.get("effort") or "")}


class _TurnModels:
    """Which models answered one prompt, against the model it asked for.

    One per prompt - a retry of the same prompt keeps adding to it - so the
    summary ahead of its result names every model that stood in, even when
    the requested one came back before the end. ``baseline`` stands in for
    the request when the engine's default was asked for: whatever this turn
    reported first, since nothing else says what that default is."""

    def __init__(self, requested: str = ""):
        self.requested = requested
        self.baseline = ""
        self.current = ""        # the model standing in right now, if one is
        self.note = ""           # the engine's own words for that switch
        self.substitutes = []    # each model that stood in, in order
        self.summarized = False
        self.requested_seen = False  # the request served any part of this prompt


def _model_names(models) -> str:
    names = [str(model) for model in models if model]
    return names[0] if len(names) == 1 else \
        ", ".join(names[:-1]) + " and " + names[-1] if names else ""


def _requested_phrase(requested: str, baseline: str = "") -> str:
    if requested:
        return "the requested " + requested
    return "the engine's default" + (", " + baseline if baseline else " model")


def _model_substitute(session: dict):
    """The live stand-in state for a session payload, or None.

    It belongs to the request and the served model it was recorded for, so
    a request changed while idle (not tried yet), an engine switch or a
    cleared last_model all read as nothing to say rather than a stale claim."""
    h = _hubs.get(session.get("id"))
    state = h._model_substitute if h else None
    if not state or state["engine"] != (session.get("engine") or "") or \
            state["requested"] != (session.get("model") or "").strip() or \
            not state["served"] or state["served"] != (session.get("last_model") or ""):
        return None
    return {"requested": state["requested"], "served": state["served"],
            "baseline": state["baseline"], "note": state["note"]}


def _starts_fresh_native_session(session: dict, workspace_reset: bool, driver) -> bool:
    """Whether this turn must allocate a new engine-native conversation."""
    return not session.get("native_session_id") or \
        (workspace_reset and driver.resume_requires_same_cwd)


def valid_steer_request_id(value: str) -> bool:
    return isinstance(value, str) and bool(STEER_REQUEST_ID_RE.fullmatch(value))


def _driver_steering_supported(session: dict) -> bool:
    try:
        return bool(get_driver(str((session or {}).get("engine") or "")).supports_steering)
    except KeyError:
        return False


def _driver_side_questions_supported(session: dict) -> bool:
    try:
        return bool(get_driver(
            str((session or {}).get("engine") or "")).supports_side_questions)
    except KeyError:
        return False


def session_payload(session):
    if session is None:
        return None
    out = dict(session)
    task = session_tasks.public(session["id"])
    if task:
        out["task"] = task
    out["session_ref"] = session_links.reference(session["id"])
    out["agent_notes"] = agent_notes.present(session.get("cwd"))
    out["agent_note_sizes"] = agent_notes.sizes(session.get("cwd"))
    out["git"] = session_git.record(session.get("cwd"))
    out["cwd_available"] = session_directories.record(session.get("cwd"))
    out["workspace_missing"] = workspaces.is_temporary(out) and not workspaces.is_available(out)
    out["used_config"] = parse_used_config(out["used_config"])
    # The status bar is the session's setting: a task's strip shows and
    # hides with Main's, so its payload says what Main's row says and its
    # own column is never read.
    main = db.get_session(task["parent"]) if task else None
    out["show_meta"] = (main if main is not None else out)["show_meta"] != 0
    out["tasks_enabled"] = session_tasks.enabled(session["id"])
    out["tasks_digest"] = session_tasks.digest_enabled(session["id"])
    out["auto_title"] = session_titles.public(session_titles.record(session["id"]))
    # the schedule a run session belongs to (schedules), when one started it
    run = schedules.run_payload(session["id"])
    if run is not None:
        out["schedule"] = run
    out["fast_mode"] = bool(out.get("fast_mode"))
    # Another model answering in place of the requested one, while it is the
    # one last_model names (see SessionHub._note_effective_model).
    out["model_substitute"] = _model_substitute(session)
    # Raw descriptor JSON becomes a structured object on the wire, while the
    # private mirror cwd never leaves the node.
    descriptor = workspace_sync.session_workspace(out)
    out["cwd"] = workspace_sync.public_cwd(out)
    out["workspace"] = descriptor
    out["ws_dirty"] = bool(out.get("ws_dirty"))
    return out


def _state_at_delivery(payload: dict, sampled_at: float) -> dict:
    """Advance a session sample's clock through cache and writer-queue time.

    active_since belongs to the executing backend. A cached server_time must
    advance with it on every delivery, including a controller's nested remote
    snapshot; replaying the original pair makes a reload lose all the time
    since publication. Use monotonic residence time, never the relay's UTC,
    and leave the revisioned snapshot and work-block start untouched.
    """
    sample = payload.get("event") if payload.get("type") == "remote_state" else payload
    if not isinstance(sample, dict) or sample.get("type") != "sessions":
        return payload
    server_time = sample.get("server_time")
    try:
        if type(server_time) not in (int, float) or not math.isfinite(server_time):
            return payload
        current = server_time + max(0.0, time.monotonic() - sampled_at)
    except OverflowError:
        return payload
    sample = dict(sample, server_time=current)
    return dict(payload, event=sample) if payload.get("type") == "remote_state" else sample


class _UpdateWatcher:
    """One serialized writer for the node-wide update stream.

    Replaceable state snapshots coalesce while they wait behind a slow socket;
    edge events never do.  Closing a client that cannot keep up is safer than
    letting an unbounded queue retain stale state indefinitely: reconnecting
    sends a fresh snapshot of every topic.
    """

    def __init__(self, ws):
        self.ws = ws
        self.queue = asyncio.Queue(maxsize=UPDATE_QUEUE_LIMIT)
        self.pending = {}
        self.barrier = 0
        self.closed = False
        self.waiters = set()
        self.task = asyncio.ensure_future(self._run())

    def send(self, payload: dict, state_topic: str = "", wait: bool = False,
             sampled_at=None):
        if self.closed:
            return None
        future = asyncio.get_running_loop().create_future() if wait else None
        if future is not None:
            self.waiters.add(future)
        topic = str(state_topic or "")
        sampled_at = time.monotonic() if sampled_at is None else sampled_at
        key = (topic, self.barrier) if topic and future is None else None
        previous = self.pending.get(key) if key is not None else None
        if previous is not None:
            previous["payload"] = payload
            previous["sampled_at"] = sampled_at
            return future
        if not topic:
            self.barrier += 1
        item = {
            # a published snapshot is never edited (publish_state), so every
            # viewer's queue holds the one; an edge event is its caller's own
            "payload": payload if topic else copy.deepcopy(payload),
            "key": key, "future": future,
            "sampled_at": sampled_at,
        }
        if key is not None:
            self.pending[key] = item
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            if key is not None and self.pending.get(key) is item:
                self.pending.pop(key, None)
            if future is not None and not future.done():
                future.set_exception(RuntimeError("update stream queue is full"))
            self._fail_slow_client()
        return future

    def _fail_slow_client(self) -> None:
        if self.closed:
            return
        self.closed = True
        asyncio.ensure_future(self.ws.close(
            code=1011, message=b"node-state viewer could not keep up"))

    def cancel(self) -> None:
        self.closed = True
        if not self.task.done():
            self.task.cancel()
        for future in list(self.waiters):
            if not future.done():
                future.cancel()
        self.waiters.clear()

    async def _run(self) -> None:
        try:
            while True:
                item = await self.queue.get()
                key = item["key"]
                if key is not None and self.pending.get(key) is item:
                    self.pending.pop(key, None)
                future = item["future"]
                try:
                    await self.ws.send_json(_state_at_delivery(
                        item["payload"], item["sampled_at"]))
                except Exception as exc:
                    if future is not None and not future.done():
                        future.set_exception(exc)
                    raise
                else:
                    if future is not None and not future.done():
                        future.set_result(True)
                finally:
                    if future is not None:
                        self.waiters.discard(future)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        finally:
            self.closed = True
            if _updates_watchers.get(self.ws) is self:
                _updates_watchers.pop(self.ws, None)
            for future in list(self.waiters):
                if not future.done():
                    future.cancel()
            self.waiters.clear()


def configure_updates(runtime_id: str) -> None:
    """Start one process-local state epoch before its application accepts I/O."""
    global _update_runtime_id
    _update_runtime_id = str(runtime_id or "")
    clear_published_state("")
    _update_revisions.clear()
    _publish_state(sessions_payload(), broadcast=False)


def _state_topic(payload: dict, topic: str = "") -> str:
    return str(topic or payload.get("type") or "")[:120]


def publish_state(payload: dict, topic: str = "", force: bool = False,
                  broadcast: bool = True) -> dict:
    """Remember and optionally broadcast one replaceable state snapshot. The
    answer is the caller's own copy."""
    return copy.deepcopy(_publish_state(payload, topic, force, broadcast))


def _publish_state(payload: dict, topic: str = "", force: bool = False,
                   broadcast: bool = True) -> dict:
    """``publish_state``, answering the stored snapshot itself: one copy is
    taken from the caller, and it is never edited afterwards."""
    if not isinstance(payload, dict):
        raise TypeError("state payload must be an object")
    key = _state_topic(payload, topic)
    if not key:
        raise ValueError("state payload needs a topic")
    canonical = copy.deepcopy(payload)
    canonical.pop("state_revision", None)
    canonical.pop("state_topic", None)
    canonical.pop("runtime_id", None)
    previous = _update_state.get(key)
    if not force and previous is not None:
        old = dict(previous)
        old.pop("state_revision", None)
        old.pop("state_topic", None)
        old.pop("runtime_id", None)
        if old == canonical:
            return previous
    revision = int(_update_revisions.get(key, 0)) + 1
    _update_revisions[key] = revision
    canonical["state_revision"] = revision
    canonical["state_topic"] = key
    canonical["runtime_id"] = _update_runtime_id
    _update_state[key] = canonical
    sampled_at = _update_sampled_at[key] = time.monotonic()
    if broadcast:
        for watcher in list(_updates_watchers.values()):
            watcher.send(canonical, state_topic=key, sampled_at=sampled_at)
    return canonical


def published_state(topic: str, bid: int = 0):
    """Borrow a snapshot for a synchronous read. Never edit it or keep it
    over an await. A remote snapshot needs its connected stream's epoch."""
    if not bid:
        return _update_state.get(topic)
    prefix = "remote:{}:".format(bid)
    stream = _update_state.get(prefix + "stream") or {}
    event = (_update_state.get(prefix + topic) or {}).get("event")
    if stream.get("connected") is True and isinstance(event, dict) and \
            stream.get("node_runtime_id") and stream["node_runtime_id"] == event.get("runtime_id"):
        return event
    return None


def clear_published_state(prefix: str) -> None:
    """Discard transient cached topics without rewinding this process's clock.

    A browser may already have observed the topic.  Keeping its revision
    counter monotonic lets a replacement backend/runtime reuse the same topic
    safely while its own nested runtime id resets the remote revisions.
    """
    prefix = str(prefix or "")
    if "engines".startswith(prefix):
        from puppy import engine_status
        engine_status.reset()
    for key in list(_update_state):
        if key.startswith(prefix):
            _update_state.pop(key, None)
            _update_sampled_at.pop(key, None)


def updates_attach(ws) -> None:
    watcher = _UpdateWatcher(ws)
    _updates_watchers[ws] = watcher
    watcher.send({
        "type": "updates_ready", "stream_version": UPDATE_STREAM_VERSION,
        "runtime_id": _update_runtime_id,
        "topics": list(_update_state),
    })
    for topic, payload in list(_update_state.items()):
        watcher.send(payload, state_topic=topic,
                     sampled_at=_update_sampled_at[topic])


def updates_reply(ws, payload: dict) -> None:
    """Answer one viewer, in order with what is already on its way to it."""
    watcher = _updates_watchers.get(ws)
    if watcher is not None:
        watcher.send(payload)


def updates_detach(ws) -> None:
    watcher = _updates_watchers.pop(ws, None)
    if watcher is not None:
        watcher.cancel()


def sessions_payload() -> dict:
    now = time.time()
    sessions = []
    for s in db.list_sessions(include_archived=True):
        h = _hubs.get(s["id"])
        descriptor = workspace_sync.session_workspace(s)
        completion = notify.completion_record(s["id"]) if h is None else None
        sessions.append({
            "id": s["id"], "name": s["name"], "engine": s["engine"],
            "session_ref": session_links.reference(s["id"]),
            "cwd": workspace_sync.public_cwd(s),
            "status": (h.status if h else "idle"), "archived": s["archived"],
            "pinned": bool(s["pinned"]),
            "order_at": s["order_at"],
            "active_since": (h.active_since if h and h.status == "running" else None),
            "completion_status": (
                h.last_completion_status if h and h.status == "idle" else
                str((completion or {}).get("status") or "") if not h else ""),
            "updated_at": s["updated_at"], "model": s["model"], "last_model": s["last_model"],
            "effort": s["effort"], "fast_mode": bool(s.get("fast_mode")),
            "context_window": s.get("context_window", 0),
            "color": s["color"], "permission_mode": s["permission_mode"],
            "has_native": bool(s["native_session_id"]),
            "workspace_kind": s["workspace_kind"],
            # which of AGENTS.md / CLAUDE.md the working directory holds
            "agent_notes": agent_notes.present(s["cwd"]),
            # and the bytes in each, for the console's size limit
            "agent_note_sizes": agent_notes.sizes(s["cwd"]),
            # whether it is inside a Git work tree: the node's cached answer,
            # null until its worker has looked (asking wakes the worker)
            "git": session_git.record(s["cwd"]),
            "cwd_available": session_directories.record(s["cwd"]),
            "workspace_missing": workspaces.is_temporary(s) and not workspaces.is_available(s),
            "workspace": descriptor,
            "ws_dirty": bool(s["ws_dirty"]),
            # non-empty while a turn holds at a sync barrier; the controller's
            # watcher reads this to know a linked session needs service
            "workspace_phase": (h._ws_phase if h else ""),
            # the sidebar menu is the way back once the head is hidden, so the
            # list has to carry this too - reading it only from the single
            # session payload left that menu permanently showing "on"; a
            # task row takes Main's value below, once decorate names Main
            "show_meta": s["show_meta"] != 0,
            # tasks_enabled and task grouping are added by session_tasks.decorate
            "steering": (h.steering_state(s) if h else {
                "supported": _driver_steering_supported(s),
                "ready": False,
                "turn_id": "",
            }),
            "side_question": (h.side_question_state(s) if h else {
                "supported": _driver_side_questions_supported(s),
                "ready": False,
                "turn_id": "",
            }),
        })
    session_tasks.decorate(sessions)
    session_titles.decorate(sessions)
    schedules.decorate(sessions)
    return {"type": "sessions", "server_time": now, "sessions": sessions}


def upgrade_blockers() -> list:
    """Sessions whose running turn or queued work makes a restart unsafe."""
    blockers = [
        {"id": h.id, "running": h.status == "running", "queued": len(h.queue)}
        for h in _hubs.values() if h.status == "running" or h.queue
    ]
    known = {row["id"] for row in blockers}
    blockers.extend({"id": sid, "running": True, "queued": 0}
                    for sid in session_tasks.busy_sessions() if sid not in known)
    return blockers


def engine_blockers(engine: str) -> list:
    """Busy sessions that would spawn one engine - replacing that CLI under
    them is unsafe.

    An updater unlinks and rewrites the installed package, so only sessions
    that would spawn (or are running) this engine need to be idle; work on the
    other engines is unaffected. A queued engine switch commits the prompts
    behind it to its target, so queued switch targets count as well. Held work
    never runs on its own and its explicit re-send paths carry their own
    updater guard."""
    out = []
    for h in _hubs.values():
        if h.status != "running" and not h.queue:
            continue
        session = db.get_session(h.id) or {}
        engines = {str(session.get("engine") or "")}
        for item in h.queue:
            if _is_queued_engine(item):
                engines.add(str((item.get("fields") or {}).get("engine") or ""))
        if str(engine) not in engines:
            continue
        out.append({"id": h.id, "name": session.get("name") or "",
                    "running": h.status == "running", "queued": len(h.queue)})
    # A spawned agent is a live process of this CLI too, even though no
    # session owns it (a relayed cross-node job has no local session) - and
    # so is one still tearing down after its verdict, whose process the
    # updater would otherwise rewrite from under.
    from puppy import spawn_exec
    for job in spawn_exec.manager().live_jobs():
        if job.engine == str(engine):
            out.append({"id": 0, "name": "spawned agent {}".format(job.id),
                        "running": True, "queued": 0})
    # So is the CLI itself, open interactively in a shared terminal: the
    # process the updater would rewrite from under is the one the person is
    # typing at.
    from puppy import terminal
    for instance in terminal.manager().engine_instances(engine):
        out.append({"id": 0, "name": "Terminal {}".format(instance.terminal_id),
                    "running": True, "queued": 0})
    return out


async def detach_for_restore() -> None:
    """Close authenticated live views before replacing their backing database."""
    if upgrade_blockers():
        raise RuntimeError("sessions became busy while preparing the restore")
    sockets = set(_updates_watchers)
    for h in _hubs.values():
        sockets.update(h.watchers)
    async def close_socket(ws) -> None:
        try:
            await ws.close(code=1012, message=b"Puppy state restored")
        except Exception:
            pass

    if sockets:
        try:
            await asyncio.wait_for(
                asyncio.gather(*(close_socket(ws) for ws in sockets)), timeout=3)
        except asyncio.TimeoutError:
            pass
    for watcher in list(_updates_watchers.values()):
        watcher.cancel()
    _updates_watchers.clear()
    _hubs.clear()


_workspace_hooks = []   # in-process controller broker: fn(session_id, phase)


def register_workspace_hook(fn) -> None:
    """The controller broker asks to hear local sessions' barrier phases.

    Remote execution nodes have no broker; their controllers observe the same
    phases through the updates websocket instead."""
    if fn not in _workspace_hooks:
        _workspace_hooks.append(fn)


def _notify_workspace_phase(session_id: int, phase: str) -> None:
    for hook in list(_workspace_hooks):
        try:
            hook(session_id, phase)
        except Exception:
            log.exception("workspace hook failed for session %s", session_id)


_session_changes = []


def sessions_changed():
    """A future the next published session list resolves: something a wait
    on sessions (a task tool's) may want to look at again."""
    future = asyncio.get_event_loop().create_future()
    _session_changes[:] = [item for item in _session_changes if not item.done()]
    _session_changes.append(future)
    return future


def broadcast_sessions() -> dict:
    payload = sessions_payload()
    _publish_state(payload)
    waiting, _session_changes[:] = list(_session_changes), []
    for future in waiting:
        if not future.done():
            future.set_result(None)
    try:
        from puppy import state_stream
        state_stream.wake("node")
    except Exception:
        pass
    return payload


def broadcast_update(payload: dict) -> None:
    """Send an additive controller update to every authenticated list watcher."""
    for watcher in list(_updates_watchers.values()):
        watcher.send(payload)


async def announce_node_stopping(reason: str = "shutdown") -> None:
    """Best-effort lifecycle notice while authenticated sockets are still open.

    Headless runtimes call this from aiohttp's shutdown signal, before the
    ordinary turn grace window begins.  Awaiting the writes for a short,
    bounded interval makes a SIGTERM useful to connected consoles without ever
    allowing a slow client to delay machine shutdown materially.
    """
    payload = {
        "type": "node_stopping",
        "reason": "restart" if reason == "restart" else "shutdown",
        "server_time": time.time(),
    }
    update_waiters = []
    for watcher in list(_updates_watchers.values()):
        future = watcher.send(payload, wait=True)
        if future is not None:
            update_waiters.append(future)
    sockets = set()
    for h in _hubs.values():
        sockets.update(h.watchers)
    if not sockets and not update_waiters:
        return
    try:
        await asyncio.wait_for(
            asyncio.gather(*update_waiters,
                           *(_safe_send(ws, payload) for ws in sockets),
                           return_exceptions=True),
            timeout=1.0)
    except asyncio.TimeoutError:
        log.debug("shutdown notice timed out for one or more websocket watchers")


async def _safe_send(ws, payload, pool=None) -> None:
    try:
        await ws.send_json(payload)
    except Exception:
        if pool is not None:
            pool.discard(ws)


# How long every background task may be gone without the engine waking the
# model before the wait is ended anyway (the CLI normally continues at once).
BACKGROUND_WAKE_GRACE = 60.0
# A wait on background work after the model has answered is checked with the
# model itself: once it has lasted BACKGROUND_CHECK_AFTER, or at once when a
# prompt is waiting in the queue, one side question asks whether any task is
# still needed, and only a plain STOP ends the wait early. An answer is given
# BACKGROUND_CHECK_TIMEOUT; any doubt keeps waiting, but is asked again
# BACKGROUND_CHECK_AGAIN later (and at once when a prompt joins the queue
# after a check asked with none waiting), and no wait after an answer
# outlasts the node's background task limit (Settings → Timeouts,
# timeouts.background_wait_seconds), which the turn timeout leaves alone.
BACKGROUND_CHECK_AFTER = 120.0
BACKGROUND_CHECK_TIMEOUT = 120.0
BACKGROUND_CHECK_AGAIN = 600.0
# how often a wait looks at the queue and its own clocks
BACKGROUND_WAIT_POLL = 2.0
# request ids of Puppy's own checks, apart from the user's side questions
BACKGROUND_CHECK_PREFIX = "bgcheck-"
# Ending a wait ends its tasks through the engine's own stop request: closing
# stdin alone no longer does (probed on claude 2.1.337: the CLI stays alive
# with its tasks running, where 2.1.287 ended them within seconds), and a
# SIGKILL of the engine's process group never reaches the commands it runs
# in sessions of their own, which then live on as orphans. The stops may take
# WAIT_STOP_TIMEOUT to empty the live set before stdin closes anyway; the
# engine then has WAIT_EXIT_GRACE to leave, is interrupted (SIGINT, which
# ends its tasks), and is killed WAIT_EXIT_KILL later.
WAIT_STOP_TIMEOUT = 10.0
WAIT_EXIT_GRACE = 10.0
WAIT_EXIT_KILL = 5.0
# When a background agent's effort is looked for, in seconds after the
# previous look: the engine writes it down once the agent first answers.
TASK_EFFORT_LOOKS = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0, 60.0, 120.0)
TYPING_LEASE_SECONDS = 6.0
_UNSET_DRAFT_REVISION = object()


def draft_caret(caret, text: str):
    """The selection a draft write says its writer had, as ``[start, end]``
    in the console's own UTF-16 offsets over the value it sent, or None.

    It is a hint for the other consoles' carets, relayed on the broadcast
    frame exactly as sent and never stored: anything else than two ordered
    non-negative integers within the text is dropped, never repaired."""
    if not (isinstance(caret, list) and len(caret) == 2 and
            all(type(value) is int for value in caret) and
            0 <= caret[0] <= caret[1]):
        return None
    if caret[1] > len(text.encode("utf-16-le", "surrogatepass")) // 2:
        return None
    return [caret[0], caret[1]]


def _background_wait_text(tasks) -> str:
    """The transcript row for a model that answered while its engine still
    owns background work."""
    names = [str(row.get("description") or row.get("id") or "task")[:80]
             for row in tasks if isinstance(row, dict)]
    if not names:
        return "Waiting for background tasks to finish"
    shown = ", ".join(names[:2])
    if len(names) > 2:
        shown += " and {} more".format(len(names) - 2)
    return "Waiting for {} background task{}: {}".format(
        len(names), "" if len(names) == 1 else "s", shown)


def _background_wait_status(tasks, note: str = "") -> str:
    if not tasks:
        return "Background tasks finished; waiting for the model to continue..."
    return _background_wait_text(tasks) + (" · " + note if note else "") + \
        " · Stop ends the wait"


def _background_task_names(tasks) -> str:
    names = [" ".join(str(row.get("description") or row.get("id") or "task").split())[:80]
             for row in tasks if isinstance(row, dict)]
    shown = "; ".join(names[:3])
    if len(names) > 3:
        shown += " and {} more".format(len(names) - 3)
    return shown


def _wait_ended(reason, label, tasks, waited_on, length="") -> tuple:
    """How a wait on background work ended, as the transcript says it: the
    row's own sentence, read on its own (search, handoff, an older console),
    and the short one a console shows under the wait's own row when it folds
    the two into one card. `tasks` are the ones still running when the wait
    ended (Puppy stopped them), `waited_on` the ones the wait began with, and
    `length` the limit in words for "limit" and "timeout"."""
    label = label or "The engine"
    one = len(tasks) == 1
    it = "it" if one else "them"
    names = _background_task_names(tasks)
    same = {str(row.get("id") or "") for row in tasks} == \
        {str(row.get("id") or "") for row in waited_on}
    if reason == "not needed":
        return ("{} no longer needed its background task{}, so Puppy stopped {}: {}".format(
                    label, "" if one else "s", it, names),
                "{} no longer needed {}, so Puppy stopped {}".format(
                    label, it if same else names, it))
    if reason == "limit":
        if not tasks:
            return ("Stopped waiting for background tasks after {} (the background "
                    "task limit)".format(length),
                    "Ended at the background task limit ({})".format(length))
        return ("Stopped waiting for background tasks after {} (the background task "
                "limit); Puppy stopped {}: {}".format(length, it, names),
                "Puppy stopped {} at the background task limit ({})".format(
                    it if same else names, length))
    if reason == "timeout":
        text = "Stopped the turn after {} (turn timeout)".format(length)
        if tasks:
            text += "; Puppy stopped its background task{}: {}".format(
                "" if one else "s", names)
        return text, ""
    started_one = len(waited_on) == 1
    if reason == "engine did not continue":
        return ("Background tasks finished but {} did not continue; the turn ends "
                "with the answer it has".format(label),
                "{} finished, but {} did not continue".format(
                    "It" if started_one else "They", label))
    # "stopped by user": the person stopped the last task from the console
    return ("The last background task was stopped by user; the turn ends with "
            "the answer it has",
            "It was stopped by user" if started_one else
            "The last of them was stopped by user")


def _ago(seconds) -> str:
    """How long ago, in whole minutes, as the check tells the model; under
    a minute is 'a moment ago'."""
    minutes = int(max(0.0, float(seconds or 0)) // 60)
    if minutes < 1:
        return "a moment ago"
    return _wait_length(minutes * 60) + " ago"


def _background_check_question(tasks, waited=0.0, prompt_waiting=False, kept=None) -> str:
    """The side question that asks the model whether the background work
    still running after its answer is needed: the tasks, how long ago the
    turn ended (`waited` seconds), a KEEP it answered `kept` seconds ago in
    this same pause, and a prompt of the user's waiting behind the wait. A
    task counts as needed only when its end should wake the model to
    continue, or when stopping it would leave work half done - never a
    server kept for the user, which cannot outlive the turn. Only an answer
    that is exactly STOP ends the wait; everything else keeps it."""
    rows = []
    for row in tasks:
        if not isinstance(row, dict):
            continue
        ident = " ".join(str(row.get("id") or "").split())[:40]
        text = " ".join(str(row.get("description") or "").split())[:200]
        rows.append("- " + (ident + ": " if ident else "") + (text or "(no description)"))
    parts = [
        "This question comes from Puppy, the app running this session, not from "
        "the user. Your last reply ended your turn {}, but background tasks you "
        "started are still running:\n".format(_ago(waited)) + "\n".join(rows) + "\n"]
    if kept is not None:
        parts.append("When asked {} you answered KEEP, and nothing has woken you "
                     "since.\n".format(_ago(kept)))
    if prompt_waiting:
        parts.append("The user has already sent another message, which cannot "
                     "start until this wait ends.\n")
    parts.append(
        "Puppy keeps your process alive only so that a task's end can wake you to "
        "continue this work, and ends the tasks when the wait ends. Is any of them "
        "still needed? A task is still needed only if you will continue this work "
        "when it finishes (you are waiting to report on it or to act on its "
        "result), or if stopping it now would leave work half done (a deploy, a "
        "build, an install or a copy still in progress). A server, a watcher or a "
        "waiter that nothing of yours is waiting for is not needed, even one you "
        "started for the user to look at: it cannot outlive this turn, and holding "
        "the turn open for it only keeps the user's next message from starting.\n"
        "Answer with exactly one word: KEEP if any of these tasks is still "
        "needed, or STOP if none is and all of them can be stopped now.")
    return "".join(parts)


def _wait_length(seconds: float) -> str:
    if seconds >= 7200 and seconds % 3600 == 0:
        hours = int(seconds // 3600)
        return "{} hours".format(hours)
    if seconds >= 60 and seconds % 60 == 0:
        minutes = int(seconds // 60)
        return "{} minute{}".format(minutes, "" if minutes == 1 else "s")
    return "{:g} second{}".format(seconds, "" if seconds == 1 else "s")


def _background_check_verdict(text) -> str:
    """'stop' or 'keep' for an answer that is that one word, allowing only
    emphasis, quotes and a full stop around it; '' for anything else."""
    word = str(text or "").strip(" \t\r\n`*_\"'.!").upper()
    return {"STOP": "stop", "KEEP": "keep"}.get(word, "")


class SessionHub:
    def __init__(self, session_id: int):
        self.id = session_id
        self.watchers = set()
        self.queue = []
        # Indexes in ``queue`` whose prompt must not start automatically.
        self.paused_queue = set()
        # Queue mutations carry a process-local revision so a drag can submit
        # a permutation of duplicate prompts without relying on their text.
        # The acknowledged hold prevents automatic dequeue while its owner has
        # a row in flight; disconnect and a short lease both fail open.
        self.queue_revision = 0
        self._queue_reorder = None       # (watcher, request id)
        self._queue_reorder_timer = None
        self._queue_waiting_completion = None
        # Work that survived a restart or an engine kill. Held items never run
        # on their own: the world may have moved since they were written, so
        # each one waits for an explicit re-send (or discard) in the console.
        self.held = []
        stored = db.query_one("SELECT value FROM meta WHERE key=?",
                              ("session_queue.{}".format(session_id),))
        if stored is not None:
            record = validate_queue_record(json.loads(stored["value"]))
            self.held = record["queue"] + record["held"]
            self._persist_queue()   # restart parks valid work; nothing runs itself
        self.status = "idle"
        # Start of one uninterrupted block of work. Queued turns inherit this
        # timestamp; it is cleared only when the turn and its queue are empty.
        self.active_since = None
        self.proc = None
        self._proc_ready = False
        self._driver_ctx = None
        self._interrupt_protocol_sent = False
        self._turn_generation = 0
        self._turn_result_seen = False
        self._turn_stopping = False
        self._steer_receipts = {}
        self._last_steering_state = None
        # Side questions asked during the active turn, in the order they were
        # asked. One turn is one thread: answered pairs are replayed so a
        # follow-up reads as a conversation.
        self._side_questions = {}
        self._last_side_question_state = None
        self.turn_task = None
        self.pending_approval = None
        self.interrupted = False
        # The outcome which ended the most recent activity block. It is
        # transient protocol state, used by controllers to distinguish a user
        # stop from work that completed while their session socket was hidden.
        completion = notify.completion_record(session_id)
        self.last_completion_status = str(
            (completion or {}).get("status") or "")
        self.stderr_tail = ""
        self._stdin_lock = asyncio.Lock()
        # whether this turn's divider already announced a model move, so the
        # engine reporting that same move is not repeated as if it surprised us
        self._model_move_announced = False
        # The models answering the current prompt (_TurnModels), and the live
        # stand-in state session payloads carry: {engine, requested, served,
        # baseline, note} from the report that started it until one serves
        # the request again. In memory only - after a restart the next
        # turn's own reports say again which model is answering.
        self._turn_models = None
        self._model_substitute = None
        # The row a compaction in progress began with - a Tools compaction's
        # start row, or an engine's compact_start - which the rows reporting
        # on it name as compaction_seq, so the console draws the whole
        # compaction as one card. A Tools compaction is a turn of its own, so
        # that turn's errors, result and ending are the compaction's as well.
        self._compaction_seq = 0
        self._compaction_tool = False
        # The browser MCP subprocess is authorized for exactly this engine
        # turn. Each distinct browser it touches is announced once to the UI.
        self._active_turn_id = ""
        self._browser_activity_announced = set()
        self._terminal_activity_announced = set()
        self._vnc_activity_announced = set()
        # The active prompt normally becomes a durable user event at the start
        # of _run_turn.  Keep it visible to attachment reference checks until
        # the turn closes so cancelling a duplicate queued marker cannot race
        # that event write and remove bytes the active turn still needs.
        self._active_prompt_text = ""
        # Draft mutations from several session sockets are serialized through
        # one lock so every watcher observes the same revision order.
        self._draft_lock = asyncio.Lock()
        # Typing is a socket-owned, expiring hint, never session history or
        # durable state. A missing stop frame cannot leave a ghost typist.
        self._typists = {}
        # Remote-workspace barrier state. While _ws_phase is set, the turn is
        # holding for the controller to reconcile the mirror; the grant route
        # (or the in-process hook for local sessions) releases it. _ws_map
        # rewrites the private mirror prefix to the authoritative project path
        # in everything persisted or shown, and back again for approval edits.
        self._ws_phase = ""
        self._ws_event = None
        self._ws_result = None
        self._ws_progress_at = 0.0
        self._ws_map = None
        self._interrupt_count = 0
        # Background work the engine still owns after answering (claude's
        # run_in_background commands, Monitor waits, backgrounded agents).
        # The process stays alive while the model waits on it so the CLI can
        # wake the model itself when a task ends; _bg_wait_since marks that
        # idle-but-attached phase for the stop path and for consoles.
        self._bg_tasks = []
        self._bg_wait_since = None
        # This turn's tool calls by native id - (seq, ts) of each call's event
        # - and when the turn first heard of each background task, so a
        # console can name the call that started a task and how long it runs.
        self._turn_calls = {}
        # Foreground commands the driver can stop individually, by this
        # session's tool_use event seq. Never count them as background work.
        self._stoppable_calls = {}
        self._bg_seen = {}
        # The effort each background agent runs at, where the engine records
        # it apart from what it streams (Driver.background_task_effort), and
        # the look for it each agent has under way; the running turn's driver
        # those looks ask.
        self._bg_effort = {}
        self._bg_seek = {}
        self._turn_driver = None
        # Stops of single tasks the person asked for and the engine has not
        # answered yet, by request id and by task id (a second press for the
        # same task shares the first request).
        self._task_stops = {}
        self._task_stops_by_task = {}
        # The side question Puppy has put to the model about that work, while
        # it is unanswered, and what the status line says about the check.
        self._bg_check_id = ""
        self._bg_note = ""

    # ---- watchers ----

    def attach(self, ws) -> None:
        self.watchers.add(ws)

    async def attach_with_snapshot(self, ws) -> None:
        """Attach without allowing a newer draft to overtake its snapshot."""
        async with self._draft_lock:
            self.attach(ws)
            try:
                snapshot = self.snapshot()
                snapshot["draft_presence"] = {"version": 1,
                                              "count": len(self._typists)}
                await ws.send_json(snapshot)
            except Exception:
                self.detach(ws)
                raise

    def detach(self, ws) -> None:
        self.watchers.discard(ws)
        self.typing(ws, False)
        context = self._queue_reorder
        if context is not None and context[0] is ws:
            self._release_queue_reorder(ws, context[1])
            self._resume_after_queue_reorder()

    def broadcast(self, payload: dict) -> None:
        for ws in list(self.watchers):
            asyncio.ensure_future(_safe_send(ws, payload, self.watchers))

    def typing(self, ws, active) -> None:
        """Renew a six-second lease; fan out only start/stop edges."""
        if type(active) is not bool:
            return
        previous = self._typists.pop(ws, None)
        if previous is not None:
            previous.cancel()
        if active and ws in self.watchers:
            self._typists[ws] = asyncio.get_running_loop().call_later(
                TYPING_LEASE_SECONDS, self.typing, ws, False)
        if bool(previous) == (ws in self._typists):
            return
        for viewer in list(self.watchers):
            payload = {"type": "typing",
                       "count": len(self._typists) - int(viewer in self._typists)}
            asyncio.ensure_future(_safe_send(viewer, payload, self.watchers))

    async def _broadcast_draft(self, payload: dict) -> None:
        """Write one ordered draft frame to every attached viewer."""
        sockets = list(self.watchers)
        if not sockets:
            return
        await asyncio.gather(
            *(_safe_send(ws, payload, self.watchers) for ws in sockets),
            return_exceptions=True)

    @staticmethod
    def _draft_identity(client_id, client_seq) -> dict:
        client_id = str(client_id or "")[:80]
        try:
            client_seq = int(client_seq)
        except (TypeError, ValueError):
            client_seq = 0
        return {"client_id": client_id, "client_seq": max(0, client_seq)}

    def _draft_payload(self, record: dict, client_id="", client_seq=0,
                       consumed=None) -> dict:
        payload = {"type": "draft", **record,
                   **self._draft_identity(client_id, client_seq)}
        if consumed is not None:
            payload["consumed"] = bool(consumed)
        return payload

    async def update_draft(self, text, client_id="", client_seq=0,
                           expected_revision=_UNSET_DRAFT_REVISION, recipient=None,
                           caret=None) -> dict:
        """Persist and fan out one full composer value in a total order.

        ``caret`` is the writer's selection over that value. It travels on
        the accepted frame so the other consoles can put their own caret on
        the spot being typed at; a conflict reply and the stored draft carry
        none."""
        if not isinstance(text, str):
            return {"error": "draft text must be text"}
        if len(text) > db.MAX_DRAFT_CHARS:
            return {"error": "draft cannot exceed {} characters".format(
                db.MAX_DRAFT_CHARS)}
        if expected_revision is not _UNSET_DRAFT_REVISION and (
                type(expected_revision) is not int or expected_revision < 0):
            return {"error": "expected draft revision must be a non-negative integer"}
        caret = draft_caret(caret, text)
        async with self._draft_lock:
            if db.get_session(self.id) is None:
                return {"error": "session gone"}
            try:
                current = db.get_session_draft(self.id)
                if expected_revision is not _UNSET_DRAFT_REVISION and \
                        current["revision"] != expected_revision:
                    payload = {**self._draft_payload(current, client_id, client_seq),
                               "type": "draft_conflict"}
                    if recipient is not None:
                        await _safe_send(recipient, payload, self.watchers)
                    return payload
                _, current = db.set_session_draft(self.id, text)
            except Exception:
                log.exception("could not persist draft for session %s", self.id)
                return {"error": "could not save draft"}
            payload = self._draft_payload(current, client_id, client_seq)
            if caret is not None:
                payload["caret"] = caret
            await self._broadcast_draft(payload)
            # Do not delete an upload merely because this revision dropped its
            # marker. A concurrent client may already have sent a later full
            # draft which still carries it but whose frame has not reached us
            # yet. Session deletion remains the unambiguous cleanup boundary.
            return payload

    async def consume_draft(self, expected_text, client_id="", client_seq=0,
                            recipient=None) -> dict:
        """Clear the value just sent without erasing a concurrent newer edit."""
        if not isinstance(expected_text, str):
            return {"error": "draft text must be text"}
        if len(expected_text) > db.MAX_DRAFT_CHARS:
            return {"error": "draft cannot exceed {} characters".format(
                db.MAX_DRAFT_CHARS)}
        async with self._draft_lock:
            try:
                consumed, previous, current = db.consume_session_draft(
                    self.id, expected_text)
            except Exception:
                log.exception("could not consume draft for session %s", self.id)
                return {"error": "could not save draft"}
            payload = self._draft_payload(
                current, client_id, client_seq, consumed=consumed)
            if consumed:
                await self._broadcast_draft(payload)
                self._discard_abandoned_uploads([previous["text"]])
            elif recipient is not None:
                # Other viewers already have this revision. The sender still
                # needs the authoritative value so its optimistic clear cannot
                # hide a concurrent edit.
                await _safe_send(recipient, payload, self.watchers)
            return payload

    def tool_turn_active(self, turn_id: str) -> bool:
        """Whether a private per-turn agent bridge belongs to this engine."""
        return self.status == "running" and bool(turn_id) and \
            turn_id == self._active_turn_id

    def browser_activity(self, turn_id: str, browser_id: str) -> bool:
        """Authorize and announce one browser used by the current turn."""
        if not self.tool_turn_active(turn_id):
            return False
        if browser_id in self._browser_activity_announced:
            return True
        self._browser_activity_announced.add(browser_id)
        payload = {"type": "browser_activity", "turn_id": turn_id,
                   "browser_id": browser_id}
        self.broadcast(payload)
        broadcast_update({**payload, "session_id": self.id})
        return True

    def terminal_activity(self, turn_id: str, terminal_id: str) -> bool:
        """Authorize and announce one shared terminal used by this turn."""
        if not self.tool_turn_active(turn_id):
            return False
        if terminal_id in self._terminal_activity_announced:
            return True
        self._terminal_activity_announced.add(terminal_id)
        payload = {"type": "terminal_activity", "turn_id": turn_id,
                   "terminal_id": terminal_id}
        self.broadcast(payload)
        broadcast_update({**payload, "session_id": self.id})
        return True

    def vnc_activity(self, turn_id: str, vnc_id: str) -> bool:
        """Authorize and announce one remote screen used by this turn."""
        if not self.tool_turn_active(turn_id):
            return False
        if vnc_id in self._vnc_activity_announced:
            return True
        self._vnc_activity_announced.add(vnc_id)
        payload = {"type": "vnc_activity", "turn_id": turn_id,
                   "vnc_id": vnc_id}
        self.broadcast(payload)
        broadcast_update({**payload, "session_id": self.id})
        return True

    def preview_activity(self, turn_id: str, preview_id: str, closed: bool = False,
                         name: str = "") -> bool:
        """Announce a preview shown (or reloaded, or closed) for this session.

        Unlike a browser's, every call is announced: showing a preview again
        is how an agent reloads the user's tab after changing its files. The
        event id lets a console that hears it over both of its sockets act
        once. A console's own close carries no turn."""
        if turn_id and not self.tool_turn_active(turn_id):
            return False
        payload = {"type": "preview_activity", "turn_id": turn_id,
                   "preview_id": preview_id, "event": uuid.uuid4().hex[:16]}
        if closed:
            payload["closed"] = True
        if name:
            payload["name"] = name      # the tab's title before the tab is shown
        self.broadcast(payload)
        broadcast_update({**payload, "session_id": self.id})
        return True

    def steering_state(self, session=None) -> dict:
        """Current compare-before-send token and driver readiness."""
        session = session or db.get_session(self.id) or {}
        try:
            driver = get_driver(str(session.get("engine") or ""))
        except KeyError:
            driver = None
        supported = bool(driver and driver.supports_steering)
        proc = self.proc
        turn_id = self._active_turn_id if self.status == "running" else ""
        ready = supported and bool(turn_id) and not self.interrupted and \
            not self._turn_stopping and \
            not self._turn_result_seen and self.pending_approval is None and \
            self._proc_ready and proc is not None and proc.returncode is None and \
            proc.stdin is not None and not proc.stdin.is_closing() and \
            bool(driver.steer_ready(session, self._driver_ctx))
        return {"supported": supported, "ready": bool(ready),
                "turn_id": turn_id}

    def _publish_steering_state(self, session=None) -> None:
        """Both live turn-input affordances change on exactly the same events
        (process up, approval, stop, result), so they share one publisher
        rather than a second set of call sites that could drift apart."""
        session = session or db.get_session(self.id) or {}
        changed = False
        state = self.steering_state(session)
        if state != self._last_steering_state:
            self._last_steering_state = dict(state)
            self.broadcast({"type": "steering_state", "steering": state})
            changed = True
        ask = self.side_question_state(session)
        if ask != self._last_side_question_state:
            self._last_side_question_state = dict(ask)
            self.broadcast({"type": "side_question_state", "side_question": ask})
            changed = True
        if changed:
            broadcast_sessions()

    def snapshot(self) -> dict:
        session = db.get_session(self.id)
        return {
            "type": "snapshot",
            "session": session_payload(session),
            "events": db.get_events(self.id, limit=200),
            "status": self.status,
            "active_since": self.active_since if self.status == "running" else None,
            "completion_status": (self.last_completion_status
                                  if self.status == "idle" else ""),
            "server_time": time.time(),
            "queued": self._queue_wire(),
            "queue_revision": self.queue_revision,
            "paused": self._paused_wire(),
            "held": self._held_wire(),
            "pending_approval": self._scrub_value(self.pending_approval),
            "steering": self.steering_state(session),
            "side_question": self.side_question_state(session),
            "background_tasks": self._background_payload(),
            "uploads": uploads.settings_payload(),
            "draft": db.get_session_draft(self.id),
            "draft_max_chars": db.MAX_DRAFT_CHARS,
        }

    def _queue_wire(self) -> list:
        return [_queued_item_wire(item) for item in self.queue]

    def _held_wire(self) -> list:
        return [_queued_item_wire(item) for item in self.held]

    def _paused_wire(self) -> list:
        """Queue indexes paused by the user, scrubbed against the live queue.

        Only prompt strings can be paused. Pending configuration and engine
        rows keep their ordered relationship to those prompts and held work
        already has its own explicit resend state.
        """
        return sorted(index for index in self.paused_queue
                      if 0 <= index < len(self.queue) and
                      isinstance(self.queue[index], str))

    def _pop_queue(self, index: int):
        """Pop one queue entry and keep every paused index aligned with it."""
        item = self.queue.pop(index)
        self.paused_queue = {
            paused - 1 if paused > index else paused
            for paused in self.paused_queue if paused != index
        }
        return item

    def _persist_queue(self) -> None:
        """Write-through on every mutation: queued work belongs to the user,
        not to this process, so it must survive puppy being restarted or
        killed mid-turn. Prompts stay strings and pending changes stay their
        raw dicts, so a restore is lossless."""
        try:
            key = "session_queue.{}".format(self.id)
            if self.queue or self.held:
                db.meta_set(key, {"queue": self.queue, "held": self.held,
                                  "paused": self._paused_wire()})
            else:
                # deleted, not nulled: an emptied record must not linger, and
                # a session deletion racing a late kill() must not resurrect it
                db.meta_del(key)
        except Exception as exc:
            log.warning("could not persist queue for session %s: %s", self.id, exc)

    def _broadcast_queue(self) -> None:
        self.queue_revision += 1
        self._persist_queue()
        self.broadcast({"type": "queued", "queued": self._queue_wire(),
                        "queue_revision": self.queue_revision,
                        "paused": self._paused_wire(), "held": self._held_wire()})

    def _discard_abandoned_uploads(self, items, retained=()) -> None:
        abandoned = [item for item in items if isinstance(item, str)]
        if not abandoned:
            return
        try:
            retained = list(retained or ()) + [
                item for item in self.queue + self.held if isinstance(item, str)]
            # A cancelled queued/held prompt may share a staged file with the
            # live composer on another device. The durable draft is an owner.
            retained.append(db.get_session_draft(self.id)["text"])
            if self._active_prompt_text:
                retained.append(self._active_prompt_text)
            uploads.discard_abandoned(self.id, abandoned, retained)
        except Exception as exc:
            # Queue controls must remain usable even if private storage has
            # become unavailable.  The upload helper itself also fails closed.
            log.warning("could not discard abandoned uploads for session %s: %s",
                        self.id, exc)

    # ---- public ops ----

    def send_message(self, text: str) -> dict:
        return self._send_messages(text, 1)

    def send_loop(self, text, iterations, configurations=None) -> dict:
        """Accept one bounded batch of ordinary prompts, without yielding.

        The existing scheduler, persistence and controls own every iteration;
        no loop state survives separately from its queued messages.
        """
        if not isinstance(text, str) or not text.strip():
            return {"error": "enter a prompt for the loop"}
        if len(text) > db.MAX_DRAFT_CHARS:
            return {"error": "loop prompt cannot exceed {} characters".format(db.MAX_DRAFT_CHARS)}
        if type(iterations) is not int or not 1 <= iterations <= MAX_LOOP_ITERATIONS:
            return {"error": "iterations must be a whole number from 1 to {}".format(MAX_LOOP_ITERATIONS)}
        result = self._send_messages(text, iterations, configurations)
        if "error" not in result:
            result["iterations"] = iterations
        return result

    def _loop_items(self, text: str, configurations, iterations: int) -> list:
        """Plan the whole batch before mutating anything, using ordinary rows.

        Permissions follow the existing switch contract: retain them within
        an engine, capture the target's saved default across engines. Fast
        turns off on a switch or a move to a model which does not offer it.
        """
        drivers = loop_config_drivers(configurations, iterations)
        from puppy import cli_upgrade
        for driver in drivers.values():
            if cli_upgrade.is_running(driver.key):
                raise ValueError("{} is being updated - try again when it finishes".format(driver.label))
        previous = self.pending_config()
        items = []
        for index, row in enumerate(configurations, 1):
            driver = drivers[row["engine"]]
            switching = row["engine"] != previous["engine"]
            permission = engine_defaults.values(driver)["permission_mode"] if switching else \
                previous["permission_mode"]
            try:
                choices = engine_defaults.validate(driver, {
                    "model": row["model"], "effort": row["effort"],
                    "permission_mode": permission})
            except ValueError as exc:
                raise ValueError("Iteration {}: {}".format(index, exc)) from None
            fast = "off" if switching else previous["fast_mode"]
            if fast == "on" and not driver.fast_mode_tier(choices["model"] or driver.default_model()):
                fast = "off"
            target = {"engine": driver.key, **choices, "fast_mode": fast}
            if switching:
                items.append({"kind": "engine", "fields": target,
                              "key": _queued_engine_key(target)})
            else:
                changed = {key: target[key] for key in ("model", "effort", "fast_mode")
                           if target[key] != previous[key]}
                if changed:
                    changed["engine"] = driver.key
                    items.append({"kind": "config", "fields": changed,
                                  "key": _queued_config_key(changed)})
            items.append(text)
            previous = target
        return items

    def _send_messages(self, text: str, iterations: int, configurations=None) -> dict:
        text = (text or "").strip()
        if not text:
            return {"error": "empty message"}
        session = db.get_session(self.id)
        if session is None:
            return {"error": "session gone"}
        # Nothing new starts or queues while the folder it would run in is
        # gone: the session is paused until the folder is back.
        paused = folder_paused(session)
        if paused:
            return {"error": paused}
        # The upgrade route checks the opposite direction before claiming its
        # slot. Check here as well so a message cannot spawn an engine after
        # its installed package has begun being rewritten in place. A new
        # prompt joins the queue tail, so the engine it will spawn is whatever
        # every pending switch ahead of it leaves in force.
        engine = self.pending_config()["engine"]
        from puppy import cli_upgrade
        if configurations is None and cli_upgrade.is_running(engine):
            return {"error": "{} is being updated - try again when it finishes".format(
                engine or "the engine")}
        try:
            items = [text] * iterations if configurations is None else \
                self._loop_items(text, configurations, iterations)
        except ValueError as exc:
            return {"error": str(exc)}
        if not session["name"]:
            name = db.auto_session_name(text)
            db.touch_session(self.id, name=name)
            # a session armed for a generated title asks for one now; the
            # first line stands in until it lands (or for good, otherwise)
            session_titles.first_prompt(self.id, text, name)
            broadcast_sessions()
        # also queue behind a non-empty queue while idle (the moment between a
        # turn ending and its successor starting): a pending change in there
        # must still apply before this prompt runs
        if self.status == "running" or self.queue:
            self.queue.extend(items)
            self._broadcast_queue()
            # A queue idle only because every earlier prompt is paused stays
            # idle on its own. This prompt is runnable now, so it pokes the
            # scheduler itself instead of waiting for a later pause toggle.
            if self.status != "running":
                self._start_queue_if_ready()
            return {"queued": True}
        if configurations is not None:
            self.queue.extend(items)
            self._broadcast_queue()
            self._start_queue_if_ready()
            return {"queued": False}
        if iterations > 1:
            self.queue.extend(items[1:])
            self._broadcast_queue()
        self._start_turn(text)
        return {"queued": False}

    @staticmethod
    def _steer_response(receipt: dict, duplicate: bool = False) -> dict:
        result = {
            "request_id": receipt["request_id"],
            "turn_id": receipt["turn_id"],
            "status": receipt["status"],
        }
        if duplicate:
            result["duplicate"] = True
        if receipt["status"] == "rejected":
            result["error"] = receipt.get("error") or "steering was rejected"
        else:
            result["ok"] = True
        return result

    def _publish_steer_status(self, receipt: dict) -> None:
        payload = {
            "type": "steer_status",
            "request_id": receipt["request_id"],
            "turn_id": receipt["turn_id"],
            "status": receipt["status"],
            "error": receipt.get("error") or "",
        }
        self.broadcast(payload)

    def _handle_steer_result(self, action: dict) -> None:
        request_id = str(action.get("request_id") or "")
        receipt = self._steer_receipts.get(request_id)
        if receipt is None or receipt.get("generation") != self._turn_generation or \
                receipt.get("status") not in ("sending", "sent"):
            return
        receipt["status"] = "accepted" if action.get("ok") else "rejected"
        receipt["error"] = "" if action.get("ok") else \
            str(action.get("error") or "the engine rejected steering")[:2000]
        self._publish_steer_status(receipt)
        if receipt["status"] == "rejected" and not receipt.get("error_event"):
            receipt["error_event"] = True
            self._emit("error", {
                "subtype": "steering_rejected",
                "text": "{}: {}".format(
                    "Could not confirm steering" if action.get("unconfirmed") else
                    "Steering was not accepted", receipt["error"]),
                "request_id": request_id,
                "turn_id": receipt["turn_id"],
            })

    def _steers_pending(self) -> bool:
        return any(receipt.get("generation") == self._turn_generation and
                   receipt.get("status") in ("sending", "sent")
                   for receipt in self._steer_receipts.values())

    def _reject_unacknowledged_steers(self, reason: str) -> None:
        """Resolve every transport-delivered steer before its turn vanishes."""
        for request_id, receipt in list(self._steer_receipts.items()):
            if receipt.get("status") not in ("sending", "sent"):
                continue
            self._handle_steer_result({
                "request_id": request_id,
                "ok": False,
                "unconfirmed": True,
                "error": reason,
            })

    def side_question_state(self, session=None) -> dict:
        """Whether this turn can carry a question asked beside its work."""
        session = session or db.get_session(self.id) or {}
        try:
            driver = get_driver(str(session.get("engine") or ""))
        except KeyError:
            driver = None
        supported = bool(driver and driver.supports_side_questions)
        proc = self.proc
        turn_id = self._active_turn_id if self.status == "running" else ""
        # Deliberately looser than steering: a question changes nothing the
        # turn does, so a held approval and a background-task wait both keep
        # it available - both were probe-verified to answer, and a held
        # approval is exactly when "why do you want to run that?" is asked.
        # A completed turn may only drain replies already in flight. A pause
        # for background work still belongs to the active turn.
        ready = supported and bool(turn_id) and not self.interrupted and \
            (not self._turn_result_seen or self._bg_wait_since is not None) and \
            not self._turn_stopping and not self._side_questions_pending() and \
            not self._bg_check_id and \
            self._proc_ready and proc is not None and proc.returncode is None and \
            proc.stdin is not None and not proc.stdin.is_closing() and \
            bool(driver.side_question_ready(session, self._driver_ctx))
        pending = next((record["request_id"] for record in self._side_questions.values()
                        if record.get("status") == "pending" and
                        record.get("generation") == self._turn_generation), "")
        return {"supported": supported, "ready": bool(ready),
                "turn_id": turn_id, "pending_request_id": pending}

    def _side_question_history(self) -> list:
        """This turn's answered exchanges, oldest first.

        A placeholder answer - an API error, or the model reaching for a tool
        it does not have - is left out, exactly as the engine leaves it out of
        its own thread. Replaying one would put words in the model's mouth.
        """
        rows = []
        for record in sorted(self._side_questions.values(),
                             key=lambda r: r.get("asked_at") or 0):
            if record.get("status") != "answered" or record.get("synthetic"):
                continue
            if not record.get("answer"):
                continue
            rows.append({"question": record["question"],
                         "response": record["answer"],
                         "fallback_notice": record.get("fallback_notice") or ""})
        return rows

    def _side_questions_pending(self) -> bool:
        return any(record.get("status") == "pending" and
                   record.get("generation") == self._turn_generation
                   for record in self._side_questions.values())

    @staticmethod
    def _ask_response(record: dict, duplicate: bool = False) -> dict:
        result = {"request_id": record["request_id"],
                  "turn_id": record["turn_id"],
                  "status": record["status"]}
        if duplicate:
            result["duplicate"] = True
        if record["status"] == "failed":
            result["error"] = record.get("error") or "the question was not answered"
        else:
            result["ok"] = True
        return result

    def _settle_side_question(self, record: dict, ok: bool, text: str = "",
                              synthetic: bool = False, fallback_model: str = "",
                              fallback_notice: str = "", error: str = "", cancelled: bool = False) -> None:
        """Resolve one question exactly once and persist its answer.

        The answer is its own transcript row rather than an edit of the
        question's: the event log stays append-only and a reload folds the
        pair back into one card, the same way a tool result folds into its
        tool call.
        """
        if record.get("status") != "pending":
            return
        if ok and not str(text or "").strip():
            ok, error = False, "the engine answered with nothing"
        record["status"] = "answered" if ok else "failed"
        record["answer"] = str(text or "") if ok else ""
        record["synthetic"] = bool(synthetic) if ok else False
        record["fallback_notice"] = str(fallback_notice or "") if ok else ""
        record["error"] = "" if ok else \
            str(error or "the question was not answered")[:2000]
        self._emit("side_question_result", {
            "request_id": record["request_id"],
            "turn_id": record["turn_id"],
            "ok": bool(ok),
            "text": record["answer"],
            "synthetic": record["synthetic"],
            "fallback_model": str(fallback_model or "") if ok else "",
            "fallback_notice": record["fallback_notice"],
            "error": record["error"],
            **({"cancelled": True} if cancelled else {}),
        })
        self._publish_steering_state()

    def _handle_side_question_result(self, action: dict) -> None:
        record = self._side_questions.get(str(action.get("request_id") or ""))
        if record is None or record.get("generation") != self._turn_generation:
            return
        self._settle_side_question(
            record, ok=bool(action.get("ok")),
            text=str(action.get("text") or ""),
            synthetic=bool(action.get("synthetic")),
            fallback_model=str(action.get("fallback_model") or ""),
            fallback_notice=str(action.get("fallback_notice") or ""),
            error=str(action.get("error") or ""))

    def _handle_side_question_progress(self, action: dict) -> None:
        """Transient: the engine accepted the question, or is retrying it."""
        record = self._side_questions.get(str(action.get("request_id") or ""))
        if record is None or record.get("status") != "pending":
            return
        self.broadcast({
            "type": "side_question_progress",
            "request_id": record["request_id"],
            "turn_id": record["turn_id"],
            "status": str(action.get("status") or ""),
            "attempt": action.get("attempt"),
            "max_retries": action.get("max_retries"),
            "retry_delay_ms": action.get("retry_delay_ms"),
        })

    def _fail_side_questions(self, reason: str) -> None:
        """Resolve every unanswered question before its engine can vanish."""
        for record in list(self._side_questions.values()):
            if record.get("status") == "pending":
                self._settle_side_question(record, ok=False, error=reason)

    async def cancel_question(self, request_id: str, expected_turn_id: str) -> dict:
        """Withdraw exactly one question, leaving its parent turn untouched."""
        if not isinstance(request_id, str) or not valid_steer_request_id(request_id) or \
                not isinstance(expected_turn_id, str) or not expected_turn_id:
            return {"error": "a valid question and expected turn id are required"}
        async with self._stdin_lock:
            record = self._side_questions.get(request_id)
            if record is None or record.get("turn_id") != expected_turn_id:
                return {"error": "that question does not belong to this turn"}
            if record.get("status") != "pending":
                return {"ok": True, "status": record["status"]}
            if self._active_turn_id != expected_turn_id or \
                    record.get("generation") != self._turn_generation:
                return {"error": "the active turn changed"}
            session = db.get_session(self.id)
            driver = get_driver(session["engine"])
            payload = driver.side_question_cancel_payload(session, self._driver_ctx, request_id)
            proc = self.proc
            if not isinstance(payload, dict) or proc is None or proc.stdin is None or \
                    proc.stdin.is_closing():
                return {"error": "the engine cannot cancel this question"}
            try:
                proc.stdin.write((json.dumps(payload) + "\n").encode())
                await asyncio.wait_for(proc.stdin.drain(), timeout=5)
            except (asyncio.TimeoutError, BrokenPipeError, ConnectionError, OSError, RuntimeError):
                return {"error": "could not send the question cancellation; retry"}
            if record.get("status") != "pending":
                return {"ok": True, "status": record["status"]}
            self._settle_side_question(record, ok=False, error="Question cancelled", cancelled=True)
            return {"ok": True, "status": "cancelled"}

    async def ask(self, question: str, request_id: str = "",
                  expected_turn_id: str = "") -> dict:
        """Put one question to the model beside this hub's running turn.

        The opposite of steer(): this must not change what the turn does. The
        driver addresses its engine's own side-question channel, which answers
        from a tool-less one-shot fork of the same context and never enters
        the engine's transcript. Puppy owns the thread, so a follow-up carries
        this turn's earlier answered pairs; the answer arrives asynchronously
        as its own transcript rows, not in this call's reply.
        """
        if not isinstance(question, str):
            return {"error": "the question must be text"}
        question = question.strip()
        if not question:
            return {"error": "empty question"}
        if len(question) > MAX_SIDE_QUESTION_CHARS:
            return {"error": "a question cannot exceed {} characters".format(
                MAX_SIDE_QUESTION_CHARS)}
        if not isinstance(request_id, str) or \
                (request_id and not valid_steer_request_id(request_id)):
            return {"error": "invalid question id"}
        request_id = request_id or str(uuid.uuid4())
        if not isinstance(expected_turn_id, str) or not expected_turn_id or \
                len(expected_turn_id) > MAX_STEER_TURN_ID_CHARS:
            return {"error": "a valid expected turn id is required"}

        session = db.get_session(self.id)
        if session is None:
            return {"error": "session gone"}
        try:
            driver = get_driver(session["engine"])
        except KeyError:
            return {"error": "the active engine is unavailable"}
        if not driver.supports_side_questions:
            return {"error": "{} cannot answer a question beside its running "
                             "turn".format(driver.label)}

        async with self._stdin_lock:
            existing = self._side_questions.get(request_id)
            if existing is not None:
                if existing.get("turn_id") != expected_turn_id:
                    return {"error": "that question id belongs to another turn"}
                if existing.get("question") != question:
                    return {"error": "that question id was already used for a "
                                     "different question"}
                return self._ask_response(existing, duplicate=True)

            state = self.side_question_state(session)
            if self.status != "running" or not state["turn_id"]:
                return {"error": "there is no active turn to ask"}
            if state["turn_id"] != expected_turn_id:
                return {"error": "the active turn changed before the question "
                                 "was sent"}
            if self.interrupted or self._turn_stopping:
                return {"error": "the active turn is stopping"}
            if not state["ready"]:
                return {"error": "the active turn cannot take a question yet"}
            if self._side_questions_pending():
                return {"error": "wait for the previous answer before asking again"}
            if len(self._side_questions) >= MAX_SIDE_QUESTIONS_PER_TURN:
                return {"error": "this turn has reached its question limit"}

            proc = self.proc
            generation = self._turn_generation
            payload = driver.side_question_payload(
                session, self._driver_ctx, question,
                self._side_question_history(), request_id)
            if not isinstance(payload, dict) or proc is None or \
                    proc.stdin is None or proc.stdin.is_closing():
                return {"error": "the active turn cannot take a question yet"}

            event = self._emit("side_question", {
                "request_id": request_id, "turn_id": expected_turn_id,
                "question": question,
                # position in this turn's thread, so a follow-up says so
                "index": len(self._side_questions)})
            record = {
                "request_id": request_id,
                "turn_id": expected_turn_id,
                "question": question,
                "generation": generation,
                "event_seq": event["seq"],
                "status": "pending",
                "answer": "",
                "synthetic": False,
                "fallback_notice": "",
                "error": "",
                "asked_at": time.time(),
            }
            self._side_questions[request_id] = record
            try:
                proc.stdin.write((json.dumps(payload) + "\n").encode())
                await proc.stdin.drain()
            except asyncio.CancelledError:
                # The bytes are already queued and the answer lands in the
                # transcript regardless of who is still holding the HTTP call.
                raise
            except (BrokenPipeError, ConnectionError, OSError, RuntimeError) as exc:
                log.info("side question write failed for session %s: %s",
                         self.id, exc)
                self._settle_side_question(
                    record, ok=False,
                    error="the active turn stopped before the question was sent")
                return self._ask_response(record)
            self._publish_steering_state(session)
            return self._ask_response(record)

    async def steer(self, text: str, request_id: str = "",
                    expected_turn_id: str = "") -> dict:
        """Send additional user guidance to this hub's active native turn.

        This path is intentionally separate from send_message(): it never
        joins the ordinary queue and a driver must prove that its live stdin
        protocol supports same-turn input before any transcript row is added.
        """
        if not isinstance(text, str):
            return {"error": "steering text must be text"}
        text = text.strip()
        if not text:
            return {"error": "empty steering message"}
        if len(text) > MAX_STEER_CHARS:
            return {"error": "steering message cannot exceed {} characters".format(
                MAX_STEER_CHARS)}
        if not isinstance(request_id, str) or \
                (request_id and not valid_steer_request_id(request_id)):
            return {"error": "invalid steering request id"}
        request_id = request_id or str(uuid.uuid4())
        if not isinstance(expected_turn_id, str) or not expected_turn_id or \
                len(expected_turn_id) > MAX_STEER_TURN_ID_CHARS:
            return {"error": "a valid expected turn id is required"}

        session = db.get_session(self.id)
        if session is None:
            return {"error": "session gone"}
        try:
            driver = get_driver(session["engine"])
        except KeyError:
            return {"error": "the active engine is unavailable"}
        if not driver.supports_steering:
            return {"error": "{} does not support active-turn steering".format(
                driver.label)}

        async with self._stdin_lock:
            existing = self._steer_receipts.get(request_id)
            if existing is not None:
                if existing.get("turn_id") != expected_turn_id:
                    return {"error": "steering request id belongs to another turn"}
                if existing.get("text") != text:
                    return {"error": "steering request id was already used for different text"}
                return self._steer_response(existing, duplicate=True)

            state = self.steering_state(session)
            if self.status != "running" or not state["turn_id"]:
                return {"error": "there is no active turn to steer"}
            if state["turn_id"] != expected_turn_id:
                return {"error": "the active turn changed before steering was delivered"}
            if self.interrupted or self._turn_stopping:
                return {"error": "the active turn is stopping"}
            if self._turn_result_seen:
                return {"error": "the active turn has already completed"}
            if self.pending_approval is not None:
                return {"error": "resolve the pending approval before steering"}
            if not state["ready"]:
                return {"error": "the active turn is not ready for steering"}
            if len(self._steer_receipts) >= MAX_STEERS_PER_TURN:
                return {"error": "the active turn has reached its steering limit"}

            proc = self.proc
            generation = self._turn_generation
            payload = driver.steer_payload(
                session, self._driver_ctx, text, request_id)
            if not isinstance(payload, dict) or proc is None or proc.stdin is None or \
                    proc.stdin.is_closing():
                return {"error": "the active turn is not ready for steering"}

            # Write only to the process captured after compare-before-send.
            # The user event and idempotency receipt are created before drain
            # can yield to completion/queue transition, so a late retry cannot
            # leak into the next native turn or reorder the transcript.
            event = self._emit("user", {
                "text": text, "steering": True,
                "request_id": request_id, "turn_id": expected_turn_id,
            })
            receipt = {
                "request_id": request_id,
                "turn_id": expected_turn_id,
                "text": text,
                "generation": generation,
                "event_seq": event["seq"],
                "status": "sending",
                "error": "",
            }
            self._steer_receipts[request_id] = receipt
            try:
                proc.stdin.write((json.dumps(payload) + "\n").encode())
                await proc.stdin.drain()
            except asyncio.CancelledError:
                # The authenticated HTTP caller can disappear after the bytes
                # were queued. Preserve idempotency for its retry rather than
                # leaving an ambiguous internal "sending" receipt.
                if receipt["status"] == "sending":
                    receipt["status"] = (
                        "sent" if driver.steering_acknowledged else "accepted")
                    self._publish_steer_status(receipt)
                raise
            except (BrokenPipeError, ConnectionError, OSError, RuntimeError) as exc:
                # A positive protocol acknowledgement, if one raced the drain,
                # is stronger evidence than the transport exception.
                if receipt["status"] != "accepted":
                    receipt["status"] = "rejected"
                    receipt["error"] = \
                        "the active turn stopped before steering was delivered"
                    log.info("steering write failed for session %s: %s", self.id, exc)
                    self._publish_steer_status(receipt)
                    self._emit("error", {
                        "subtype": "steering_rejected",
                        "text": "Steering was not accepted: {}".format(
                            receipt["error"]),
                        "request_id": request_id,
                        "turn_id": expected_turn_id,
                    })
                    receipt["error_event"] = True
                return self._steer_response(receipt)

            if receipt["status"] == "sending":
                receipt["status"] = (
                    "sent" if driver.steering_acknowledged else "accepted")
                self._publish_steer_status(receipt)
            return self._steer_response(receipt)

    def _recent_turns(self, limit: int = 3) -> list:
        """The most recent turns, newest first, read back from the persisted
        transcript: a result closes a turn and the user event before it names
        what ran; a prompt with no result did not finish. Nothing before an
        engine switch belongs to the current native conversation."""
        turns = []
        current = None
        for ev in reversed(db.get_events(self.id, limit=600)):
            kind = ev.get("kind")
            data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            if kind == "result":
                if current is not None:
                    turns.append(current)
                if data.get("tool"):
                    turns.append({"kind": "tool", "tool": str(data.get("tool")),
                                  "text": "", "result": data})
                    current = None
                else:
                    current = {"kind": "prompt", "tool": "", "text": "", "result": data}
            elif kind == "user":
                if current is None:
                    current = {"kind": "prompt", "tool": "", "text": "", "result": {}}
                current["text"] = str(data.get("text") or "")
                turns.append(current)
                current = None
            elif kind == "engine_switch":
                break
            if len(turns) >= limit:
                break
        return turns[:limit]

    def request_tool(self, tool: str) -> dict:
        """Run one session tool. Compaction joins the queue behind pending
        work (as a runnable tool row tagged with the engine in force there) or
        starts now; undo needs an idle session with an empty queue and either
        starts its own tool turn or records the rollback the next prompt
        applies. Errors are user-facing."""
        tool = str(tool or "").strip()
        session = db.get_session(self.id)
        if session is None:
            return {"error": "session gone"}
        paused = folder_paused(session)
        if paused:
            return {"error": paused}
        label = SESSION_TOOLS.get(tool, tool)
        engine = self.pending_config()["engine"]
        try:
            driver = get_driver(engine)
        except KeyError:
            return {"error": "unknown engine '{}'".format(engine)}
        if tool not in [str(option.get("value") or "")
                        for option in driver.tool_options()]:
            return {"error": "{} does not offer {}".format(driver.label, label)}
        from puppy import cli_upgrade
        if cli_upgrade.is_running(engine):
            return {"error": "{} is being updated - try again when it finishes".format(
                driver.label)}
        busy = self.status == "running" or bool(self.queue)
        if tool == "undo":
            if busy:
                return {"error": "Wait for the running turn and the queue to finish "
                                 "before undoing"}
            if not session.get("native_session_id"):
                return {"error": "Nothing to undo yet - this session has not run a turn"}
            try:
                plan = driver.tool_plan(tool, session, self._recent_turns())
            except driver_base.ToolUnavailable as exc:
                return {"error": str(exc)}
            restore = str(plan.get("restore_text") or "")
            if not plan.get("run"):
                state = dict(plan.get("state") or {})
                state["native_session_id"] = str(session.get("native_session_id") or "")
                driver_base.undo_state_set(self.id, state)
                self._emit("info", {"subtype": "tool", "tool": tool, "phase": "done",
                                    "text": str(plan.get("text") or "Undid the last turn")})
                return {"ok": True, "queued": False, "restore_text": restore}
            fields = {"engine": engine, "tool": tool}
            fields.update({str(k): str(v) for k, v in (plan.get("params") or {}).items()})
            self._start_turn({"kind": "tool", "fields": fields,
                              "key": _queued_tool_key(fields)})
            return {"ok": True, "queued": False, "restore_text": restore}
        if not busy and not session.get("native_session_id"):
            return {"error": "Nothing to compact yet - this session has not run a turn"}
        try:
            driver.tool_plan(tool, session, [])
        except driver_base.ToolUnavailable as exc:
            return {"error": str(exc)}
        fields = {"engine": engine, "tool": tool}
        row = {"kind": "tool", "fields": fields, "key": _queued_tool_key(fields)}
        if busy:
            if any(_is_queued_tool(item) and item.get("key") == row["key"]
                   for item in self.queue):
                return {"ok": True, "queued": True, "duplicate": True}
            self.queue.append(row)
            self._broadcast_queue()
            if self.status != "running":
                self._start_queue_if_ready()
            return {"ok": True, "queued": True}
        self._start_turn(row)
        return {"ok": True, "queued": False}

    def pending_config(self) -> dict:
        """The configuration in force after everything queued: what the next
        newly queued prompt or change would run under."""
        session = db.get_session(self.id) or {}
        return _config_after(session, self.queue)

    def queue_config(self, fields: dict) -> dict:
        """Hold a configuration change until everything already queued has run:
        the user changed it after sending those prompts, so they belong to the
        configuration that was showing when they were written.

        ``fields["engine"]`` names the engine whose catalog validated the
        change, and must match the engine in force at the queue tail (the
        session's own engine plus every pending switch). A mismatch means the
        session moved while the caller was validating, and is an explicit
        error rather than a silent misapply.

        Only a real difference is held. Consecutive changes collapse into the
        one pending entry, a change made while an engine switch is pending
        folds into that switch, and each field is measured against what is
        already in force at that point in the queue - fiddling with the
        pickers and landing back on the current value leaves nothing pending,
        and trims a pending entry that no longer changes anything.

        {"handled": False} means the caller applies these fields now."""
        if "context_window" in fields:
            return self._queue_window(fields)
        clean = {k: str(v) for k, v in fields.items()
                 if k in ("model", "effort", "permission_mode", "fast_mode")}
        tag = str(fields.get("engine") or "")

        if "fast_mode" in clean and clean["fast_mode"] not in ("on", "off"):
            return {"error": "invalid Fast mode"}

        def moved(current):
            return {"error": "that change belongs to {} - this session is on "
                             "{} now, so pick it again".format(
                                 tag, current or "another engine")}

        if not clean:
            return {"handled": False}
        session = db.get_session(self.id) or {}
        if self.status != "running" and not self.queue:
            if tag and tag != str(session.get("engine") or ""):
                return moved(session.get("engine"))
            return {"handled": False}
        tail = self.queue[-1] if self.queue and isinstance(self.queue[-1], dict) \
            else None
        # what runs just before the tail entry: the session's own configuration
        # plus every pending change queued ahead of it
        base = _config_after(session, [item for item in self.queue
                                       if item is not tail])
        if tail is not None and _is_queued_engine(tail):
            # picked while this switch is pending: the pick belongs to its
            # target, so the switch itself reseeds with it
            merged = dict(tail.get("fields") or {})
            if tag and tag != str(merged.get("engine") or ""):
                return moved(merged.get("engine"))
            merged.update(clean)
            tail["fields"] = merged
            tail["key"] = _queued_engine_key(merged)
            self._broadcast_queue()
            return {"handled": True}
        if tag and tag != base["engine"]:
            return moved(base["engine"])
        # a plain tail row from another engine (a reorder can leave one) must
        # not absorb picks validated for the engine now in force
        absorb = _is_queued_config(tail) and "context_window" not in tail["fields"] and \
            str((tail.get("fields") or {}).get("engine") or "") == base["engine"]
        merged = {k: v for k, v in (tail.get("fields") or {}).items()
                  if k in ("model", "effort", "permission_mode", "fast_mode")} \
            if absorb else {}
        merged.update(clean)
        merged = {k: v for k, v in merged.items() if v != base.get(k, "")}
        if absorb and merged:
            tail["fields"] = {**merged, "engine": base["engine"]}
            tail["key"] = _queued_config_key(tail["fields"])
        elif absorb:
            self._pop_queue(len(self.queue) - 1)
        elif merged:
            entry = {**merged, "engine": base["engine"]}
            self.queue.append({"kind": "config", "fields": entry,
                               "key": _queued_config_key(entry)})
        else:
            # already in force further down the queue: nothing to do
            return {"handled": True}
        self._broadcast_queue()
        return {"handled": True}

    def _queue_window(self, fields):
        """A separate change keeps its exact model guard through moves,
        holds and cancellation of an earlier model or engine change."""
        target = self.pending_config()
        if fields["engine"] != target["engine"] or fields["window_model"] != target["model"]:
            return {"error": "The selected model changed. Reopen the context window setting."}
        if self.status != "running" and not self.queue:
            return {"handled": False}
        if fields["context_window"] == target["context_window"]:
            return {"handled": True}
        tail = self.queue[-1] if self.queue else None
        if _is_queued_config(tail) and tail["fields"].get("window_model") == target["model"] \
                and tail["fields"]["engine"] == target["engine"]:
            self._pop_queue(len(self.queue) - 1)
        if fields["context_window"] != self.pending_config()["context_window"]:
            self.queue.append({"kind": "config", "fields": fields,
                               "key": _queued_config_key(fields)})
        self._broadcast_queue()
        return {"handled": True}

    def request_engine_switch(self, engine: str, model: str,
                              effort: str, permission_mode: str,
                              fast_mode: str = "off") -> dict:
        """Switch now when nothing is pending, otherwise hold the switch at
        the queue tail so prompts sent before it keep the engine they were
        written under. Consecutive requests collapse into the one pending
        switch (last pick wins, its configuration resets to the new target's
        defaults), and a switch to the current engine stays meaningful:
        applying it reseeds a fresh native session from the transcript."""
        if db.get_session(self.id) is None:
            return {"error": "session gone"}
        try:
            driver = get_driver(str(engine or ""))
        except KeyError:
            return {"error": "unknown engine '{}'".format(engine)}
        permission_mode = str(permission_mode or "")
        if permission_mode not in [str(option.get("value") or "") for option in
                                   driver.permission_options()]:
            return {"error": "invalid permission mode for {}".format(driver.label)}
        fast_mode = str(fast_mode or "off")
        if fast_mode not in ("on", "off"):
            return {"error": "invalid Fast mode"}
        if fast_mode == "on" and not driver.fast_mode_tier(model):
            return {"error": "Fast mode is not available for that {} model".format(
                driver.label)}
        fields = {"engine": str(engine or ""), "model": str(model or ""),
                  "effort": str(effort or ""),
                  "permission_mode": permission_mode,
                  "fast_mode": fast_mode}
        if self.status == "running" or self.queue:
            tail = self.queue[-1] if self.queue and \
                _is_queued_engine(self.queue[-1]) else None
            if tail is not None:
                tail["fields"] = fields
                tail["key"] = _queued_engine_key(fields)
            else:
                self.queue.append({"kind": "engine", "fields": fields,
                                   "key": _queued_engine_key(fields)})
            self._broadcast_queue()
            log.info("session %s queued engine switch -> %s", self.id, engine)
            return {"queued": True}
        if not self._apply_engine_switch(fields):
            return {"error": "could not switch engines"}
        return {"queued": False}

    def _apply_engine_switch(self, fields: dict) -> bool:
        """One engine transition: the divider event, a reset to the target's
        defaults, and a fresh native conversation (whose first turn seeds the
        new engine with the transcript handoff). Runs between turns, never
        inside one."""
        engine = str(fields.get("engine") or "")
        session = db.get_session(self.id)
        if session is None:
            return False
        try:
            driver = get_driver(engine)
        except KeyError:
            self._emit("error", {
                "text": "Cannot switch to unknown engine '{}'".format(engine)})
            return False
        permission_mode = str(fields.get("permission_mode") or "")
        if permission_mode not in [str(option.get("value") or "") for option in
                                   driver.permission_options()]:
            self._emit("error", {
                "text": "Cannot switch to {} with an invalid permission mode".format(
                    driver.label)})
            return False
        fast_mode = str(fields.get("fast_mode") or "off")
        if fast_mode not in ("on", "off"):
            self._emit("error", {
                "text": "Cannot switch engines with an invalid Fast mode"})
            return False
        target_model = str(fields.get("model") or driver.default_model())
        if fast_mode == "on" and not driver.fast_mode_tier(target_model):
            fast_mode = "off"
            self._emit("info", {
                "subtype": "config_adjusted",
                "text": "Fast mode was turned off because it is not available "
                        "for the target model.",
            })
        old = session["engine"]
        # Snapshot the outgoing request separately from the effective model
        # the engine reported. A provider fallback/reroute updates last_model,
        # and that confirmed value is what the transcript divider must name.
        # A session with no engine report falls back to the request/selection.
        # The incoming model is resolved later from its first turn.
        requested = parse_used_config(session["used_config"]) or \
            {"model": session["model"] or session["last_model"],
             "effort": session["effort"]}
        self._emit("engine_switch", {
            "from": old, "to": engine,
            "from_model": session.get("last_model") or requested["model"],
            "from_effort": requested["effort"],
        })
        db.touch_session(
            self.id, engine=engine, native_session_id="",
            model=target_model,
            effort=fields.get("effort") or "", last_model="", used_config="",
            permission_mode=permission_mode,
            fast_mode=1 if fast_mode == "on" else 0, context_window=0)
        self._model_substitute = None
        self.broadcast({"type": "session_meta",
                        "session": session_payload(db.get_session(self.id))})
        broadcast_sessions()
        driver_base.undo_state_clear(self.id)
        log.info("session %s switched %s -> %s", self.id, old, engine)
        return True

    def unqueue(self, index: int, text: str) -> dict:
        """Drop a message or pending change that is still waiting. The index is
        guarded by the item's text (its key, for a change) so a turn finishing
        between the click and this call - which shifts every index down by one
        - cannot cancel the wrong item."""
        if not 0 <= index < len(self.queue):
            return {"error": "that message already started"}
        item = self.queue[index]
        ident = item.get("key") if isinstance(item, dict) else item
        if ident != text:
            return {"error": "that message already started"}
        removed = self._pop_queue(index)
        if not self._start_queue_if_ready():
            self._broadcast_queue()
        # Persist the queue mutation first.  A crash may leave an orphan for a
        # later cleanup, but must never restore a prompt whose file was already
        # deleted.
        self._discard_abandoned_uploads([removed])
        return {"ok": True}

    async def edit_queued(self, index: int, text: str) -> dict:
        """Move one waiting prompt into the durable shared composer.

        Queue identity is checked while holding the draft mutation lock. Once
        acquired, the draft write, in-memory pop, paused-index remap, and
        durable queue write all finish before this method yields again, so a
        turn ending beside the click can neither run the edited prompt nor
        remove a shifted neighbor.
        """
        if not isinstance(text, str):
            return {"error": "message text must be text"}
        if len(text) > db.MAX_DRAFT_CHARS:
            return {"error": "that queued message is too long to edit"}
        async with self._draft_lock:
            if not 0 <= index < len(self.queue):
                return {"error": "that message already started"}
            item = self.queue[index]
            if isinstance(item, dict):
                return {"error": "queued changes cannot be edited as messages"}
            if item != text:
                return {"error": "that message already started"}
            if db.get_session(self.id) is None:
                return {"error": "session gone"}
            try:
                previous, current = db.set_session_draft(self.id, item)
            except Exception:
                log.exception("could not move queued message into draft for session %s",
                              self.id)
                return {"error": "could not save draft"}

            removed = self._pop_queue(index)
            started = self._start_queue_if_ready()
            if not started:
                self._broadcast_queue()
            payload = self._draft_payload(current)
            await self._broadcast_draft(payload)

        # The queued prompt is now the durable draft, so any attachment marker
        # it owns remains retained. The composer value it explicitly replaced
        # is no longer an owner, while queued/held/active references remain
        # protected by the ordinary abandoned-upload check.
        self._discard_abandoned_uploads([removed, previous["text"]])
        return {"ok": True, "started": started, "draft": payload}

    def set_queue_paused(self, index: int, text: str, paused: bool) -> dict:
        """Pause or resume one still-waiting prompt.

        The text guard makes an index shifted by a finishing turn harmless,
        just like ``unqueue``. Paused prompts remain in the visible order but
        automatic dequeue skips over them; configuration rows encountered on
        the way to a later runnable prompt still apply in their visible order.
        """
        if not 0 <= index < len(self.queue):
            return {"error": "that message already started"}
        item = self.queue[index]
        if isinstance(item, dict):
            return {"error": "queued changes cannot be paused"}
        if item != text:
            return {"error": "that message already started"}
        if paused:
            self.paused_queue.add(index)
        else:
            self.paused_queue.discard(index)

        # Either direction can expose runnable work in an otherwise-idle
        # queue: pausing its first prompt may reveal the next one, while
        # resuming may make the formerly-paused prompt runnable itself.
        if self._start_queue_if_ready():
            return {"ok": True, "paused": paused}
        self._broadcast_queue()
        return {"ok": True, "paused": paused}

    def _queue_reorder_result(self, started=False, error="") -> dict:
        result = {
            "ok": not bool(error), "started": bool(started),
            "queued": self._queue_wire(), "queue_revision": self.queue_revision,
            "paused": self._paused_wire(), "held": self._held_wire(),
        }
        if error:
            result["error"] = error
        return result

    def begin_queue_reorder(self, owner, request_id: str, revision: int) -> dict:
        """Acquire the short scheduler hold used by one queue drag.

        The UI does not let a native drag start until this acknowledgement is
        received, so a turn finishing while a row is actually in flight cannot
        consume any waiting item. The revision is a duplicate-safe snapshot
        guard; prompt text is deliberately not used as an identity here.
        """
        request_id = str(request_id or "")[:80]
        if not request_id:
            return {"error": "queue reorder request is missing an id"}
        if type(revision) is not int or revision != self.queue_revision:
            return {"error": "the queue changed before the drag started"}
        if len(self.queue) < 2:
            return {"error": "the queue no longer has enough items to reorder"}
        if self._queue_reorder is not None:
            if self._queue_reorder == (owner, request_id):
                return {"ok": True, "queue_revision": self.queue_revision}
            return {"error": "another queue reorder is already in progress"}
        self._queue_reorder = (owner, request_id)
        loop = asyncio.get_event_loop()
        self._queue_reorder_timer = loop.call_later(
            QUEUE_REORDER_HOLD_SECONDS,
            self._expire_queue_reorder, owner, request_id)
        return {"ok": True, "queue_revision": self.queue_revision}

    def _release_queue_reorder(self, owner, request_id: str) -> bool:
        if self._queue_reorder != (owner, str(request_id or "")[:80]):
            return False
        self._queue_reorder = None
        timer = self._queue_reorder_timer
        self._queue_reorder_timer = None
        if timer is not None:
            timer.cancel()
        return True

    def _expire_queue_reorder(self, owner, request_id: str) -> None:
        if not self._release_queue_reorder(owner, request_id):
            return
        self.broadcast({
            "type": "queue_reorder_cancelled", "request_id": request_id,
            "text": "Queue reorder timed out; automatic processing resumed",
        })
        self._resume_after_queue_reorder()

    def _resume_after_queue_reorder(self) -> bool:
        deferred = self._queue_waiting_completion
        started = self._start_queue_if_ready()
        if deferred is None:
            return started
        self._queue_waiting_completion = None
        completion_status = ""
        if not started:
            completion_status = self._finish_activity_block(*deferred)
        # Every viewer saw the preceding turn enter a temporary idle state.
        # Tell all of them whether releasing the drag resumed the same activity
        # block or finally completed it; the request response covers only the
        # socket which owned the drag.
        self.broadcast({
            "type": "turn_done", "continued": started,
            "queue_waiting": False, "completion_status": completion_status,
        })
        broadcast_sessions()
        return started

    def finish_queue_reorder(self, owner, request_id: str) -> dict:
        """Release a drag which ended without changing the queue."""
        if not self._release_queue_reorder(owner, request_id):
            return self._queue_reorder_result(error="that queue reorder is no longer active")
        return self._queue_reorder_result(
            started=self._resume_after_queue_reorder())

    def reorder_queue(self, owner, request_id: str, revision: int, order) -> dict:
        """Apply one full old-index permutation and release its scheduler hold."""
        if self._queue_reorder != (owner, str(request_id or "")[:80]):
            return self._queue_reorder_result(error="that queue reorder is no longer active")
        error = ""
        if type(revision) is not int or revision != self.queue_revision:
            error = "the queue changed while it was being reordered"
        elif not isinstance(order, list) or \
                any(type(index) is not int for index in order) or \
                sorted(order) != list(range(len(self.queue))):
            error = "invalid queue order"
        if error:
            self._release_queue_reorder(owner, request_id)
            started = self._resume_after_queue_reorder()
            return self._queue_reorder_result(started=started, error=error)

        previous = list(self.queue)
        previous_paused = set(self.paused_queue)
        changed = any(old_index != new_index
                      for new_index, old_index in enumerate(order))
        if changed:
            self.queue = [previous[index] for index in order]
            self.paused_queue = {
                new_index for new_index, old_index in enumerate(order)
                if old_index in previous_paused
            }
        self._release_queue_reorder(owner, request_id)
        started = self._resume_after_queue_reorder()
        if changed and not started:
            self._broadcast_queue()
        return self._queue_reorder_result(started=started)

    def _held_matches(self, index: int, ident: str):
        """The item at index, but only if ident still names it - the same
        stale-index guard unqueue uses."""
        if not 0 <= index < len(self.held):
            return None
        item = self.held[index]
        current = item.get("key") if isinstance(item, dict) else item
        return item if current == ident else None

    def requeue_held(self, index: int, ident: str) -> dict:
        """Send one held item again, through the same paths a fresh submit
        takes: a prompt starts now or queues behind running work, a pending
        change applies now or re-queues, an engine switch switches now or
        re-queues. A change validated by an engine the session is no longer
        heading for is refused rather than misapplied."""
        item = self._held_matches(index, ident)
        if item is None:
            return {"error": "that held item is gone"}
        if _is_queued_engine(item):
            fields = dict(item.get("fields") or {})
            engine = str(fields.get("engine") or "")
            from puppy import cli_upgrade
            if cli_upgrade.is_running(engine):
                return {"error": "{} is being updated - try again when it "
                                 "finishes".format(engine or "that engine")}
            self.held.pop(index)
            result = self.request_engine_switch(
                engine, fields.get("model") or "", fields.get("effort") or "",
                fields.get("permission_mode") or "",
                fields.get("fast_mode") or "off")
            if "error" in result:
                self.held.insert(index, item)   # nothing changed: keep it held
            self._broadcast_queue()
            return result if "error" in result else {"ok": True}
        if _is_queued_tool(item):
            fields = dict(item.get("fields") or {})
            self.held.pop(index)
            result = self.request_tool(str(fields.get("tool") or ""))
            if "error" in result:
                self.held.insert(index, item)   # nothing ran: keep it held
            self._broadcast_queue()
            return result if "error" in result else {"ok": True}
        if _is_queued_config(item):
            fields = dict(item.get("fields") or {})
            self.held.pop(index)
            result = self.queue_config(fields)
            if result.get("error"):
                self.held.insert(index, item)
                self._broadcast_queue()
                return {"error": result["error"]}
            if not result.get("handled"):
                self._apply_queued_config(fields)
            self._broadcast_queue()
            return {"ok": True}
        self.held.pop(index)
        result = self.send_message(item)
        if "error" in result:
            self.held.insert(index, item)   # nothing was sent: keep it held
        self._broadcast_queue()
        return result

    def discard_held(self, index: int, ident: str) -> dict:
        item = self._held_matches(index, ident)
        if item is None:
            return {"error": "that held item is gone"}
        self.held.pop(index)
        self._broadcast_queue()
        self._discard_abandoned_uploads([item])
        return {"ok": True}

    def clear_queue(self) -> int:
        """Drop everything that has not started yet and return the count."""
        count = len(self.queue)
        if count:
            removed = list(self.queue)
            self.queue.clear()
            self.paused_queue.clear()
            self._broadcast_queue()
            self._discard_abandoned_uploads(removed)
        return count

    def _start_turn(self, item) -> None:
        """Run one queue item now: a prompt string or a runnable tool row."""
        if self.active_since is None:
            self.active_since = time.time()
            self.last_completion_status = ""
            # Idle -> running moves an ordinary session to the front below the
            # pinned block in the durable order every console shares. Pinned
            # rows, queued continuations, and completions keep their positions.
            try:
                task = session_tasks.record(self.id)
                db.bump_session_to_top(task["parent"] if task else self.id)
            except Exception:
                log.warning("could not move session %s to the front", self.id,
                            exc_info=True)
        self.status = "running"
        self.interrupted = False
        self._proc_ready = False
        self._driver_ctx = None
        self._interrupt_protocol_sent = False
        self._turn_generation += 1
        self._turn_result_seen = False
        self._turn_stopping = False
        self._steer_receipts = {}
        self._last_steering_state = None
        self._side_questions = {}
        self._last_side_question_state = None
        self._active_turn_id = ""
        self._active_prompt_text = item if isinstance(item, str) else \
            str(item["fields"].get("text") or "") if _is_queued_retry(item) else ""
        self._bg_tasks = []
        self._bg_wait_since = None
        self._turn_calls = {}
        self._stoppable_calls = {}
        self._bg_seen = {}
        self._stop_task_effort_looks()
        self._bg_check_id = ""
        self._bg_note = ""
        self.turn_task = asyncio.ensure_future(self._run_turn(item))
        # Publish the active block immediately, before process startup and the
        # first persisted event have a chance to yield the event loop.
        self._publish_steering_state()

    def _start_queue_if_ready(self) -> bool:
        """Start the front prompt when an idle queue mutation unblocks it."""
        if self.status == "running":
            return False
        next_turn = self._take_next_turn()
        if next_turn is None:
            return False
        self._broadcast_queue()
        self._start_turn(next_turn)
        return True

    def has_queued_turn(self) -> bool:
        """An unpaused turn reserves the project even during a queue drag
        or a folder outage. Settings and engine switches start no work."""
        return bool(self.queue) and any(
            index not in self.paused_queue and _is_queued_turn(item)
            for index, item in enumerate(self.queue))

    def _prompt_waiting(self) -> bool:
        """Whether the queue holds a prompt or tool row that would start as
        soon as the running turn ends: not paused, and no reorder holding
        the queue still."""
        if self._queue_reorder is not None or _draining:
            return False
        if folder_paused(db.get_session(self.id)):
            return False   # nothing behind the wait could start
        return self.has_queued_turn()

    def _take_next_turn(self):
        """Advance within an activity block, or close it when the queue is
        out of runnable prompts. Paused prompts stay visible but are skipped;
        pending configuration changes before the selected runnable prompt apply
        in their visible order."""
        # A shutdown grace window only has to outlast the RUNNING turn. Feeding
        # it the next queued prompt would consume that prompt and then kill it
        # mid-answer; leaving the queue untouched lets kill() park it instead.
        if _draining and self.queue:
            self.status = "idle"
            self.active_since = None
            return None
        # A row may move only after the server acknowledges this hold. Nothing
        # can be consumed until the owner drops/cancels or the lease expires.
        if self._queue_reorder is not None and self.queue:
            self.status = "idle"
            return None

        prompt_indexes = [index for index, item in enumerate(self.queue) if _is_queued_turn(item)]
        if not prompt_indexes:
            applied = False
            while self.queue:
                self._apply_queued_item(self._pop_queue(0))
                applied = True
            if applied:
                self._broadcast_queue()
            self.status = "idle"
            self.active_since = None
            return None
        next_prompt = next((index for index in prompt_indexes
                            if index not in self.paused_queue), None)
        # A folder gone from under the session holds the whole queue as it
        # stands - nothing is applied or started - until folders_returned
        # moves it on.
        if next_prompt is None or folder_paused(db.get_session(self.id)):
            self.status = "idle"
            self.active_since = None
            return None

        # Remove only configuration/engine rows on the path to the selected
        # prompt. Earlier paused prose remains where the user left it and will
        # run later under whatever configuration its new execution position
        # sees.
        applied = False
        scan = 0
        while scan < next_prompt:
            if not _is_queued_turn(self.queue[scan]):
                self._apply_queued_item(self._pop_queue(scan))
                next_prompt -= 1
                applied = True
            else:
                scan += 1
        if applied:
            self._broadcast_queue()
        item = self._pop_queue(next_prompt)
        self._persist_queue()   # consumed: a crash must not run it twice
        return item

    def _apply_queued_item(self, item) -> None:
        """Apply one pending configuration or engine row. Never raises: this
        runs in the turn-completion path, where one bad row must not stop the
        queue behind it."""
        try:
            if _is_queued_engine(item):
                self._apply_engine_switch(item.get("fields") or {})
            else:
                self._apply_queued_config(item.get("fields") or {})
        except Exception:
            log.exception("could not apply a queued change for session %s",
                          self.id)

    def _apply_queued_config(self, fields: dict) -> None:
        clean = {k: v for k, v in fields.items()
                 if k in ("model", "effort", "permission_mode", "fast_mode", "context_window")}
        if not clean:
            return
        session = db.get_session(self.id)
        if session is None:
            return
        tag = str(fields.get("engine") or "")
        if tag and tag != str(session.get("engine") or ""):
            # its engine switch was cancelled or reordered away: dropping the
            # orphan beats applying model ids another engine validated
            self._emit("info", {
                "subtype": "config_skipped",
                "text": "Skipped a queued configuration change that belonged "
                        "to {} - this session is on {}.".format(
                            tag, session.get("engine") or "another engine"),
            })
            return
        if "context_window" in clean:
            if fields["window_model"] != (session.get("model") or ""):
                self._emit("info", {"subtype": "config_skipped",
                                    "text": "Skipped a context window change for another model."})
                return
            clean["context_window"] = int(clean["context_window"])
        if "permission_mode" in clean:
            try:
                driver = get_driver(str(session.get("engine") or ""))
            except KeyError:
                return
            allowed = [str(option.get("value") or "") for option in
                       driver.permission_options()]
            if str(clean["permission_mode"]) not in allowed:
                self._emit("info", {
                    "subtype": "config_skipped",
                    "text": "Skipped a queued permission mode that is not valid for {}.".format(
                        driver.label),
                })
                return
        if "fast_mode" in clean:
            value = str(clean["fast_mode"])
            if value not in ("on", "off"):
                return
            if value == "on":
                try:
                    driver = get_driver(str(session.get("engine") or ""))
                except KeyError:
                    return
                target_model = str(clean.get("model", session.get("model") or ""))
                if not driver.fast_mode_tier(target_model):
                    clean["fast_mode"] = "off"
                    self._emit("info", {
                        "subtype": "config_adjusted",
                        "text": "Fast mode was turned off because it is not "
                                "available for the selected model.",
                    })
            clean["fast_mode"] = 1 if clean["fast_mode"] == "on" else 0
        db.touch_session(self.id, **clean)
        self.broadcast({"type": "session_meta",
                        "session": session_payload(db.get_session(self.id))})
        broadcast_sessions()

    def _finish_activity_block(self, block_started, interrupted,
                               block_status) -> str:
        """Commit the one true idle transition for an activity block."""
        completion_status = "interrupted" if interrupted else block_status
        self.status = "idle"
        self.active_since = None
        self.last_completion_status = completion_status
        try:
            db.touch_session(self.id, status="idle")
        except Exception:
            pass
        try:
            notify.session_finished(
                db.get_session(self.id), completion_status,
                int(time.time() - block_started) if block_started else 0)
        except Exception:
            log.exception("completion notify failed for session %s", self.id)
        try:
            schedules.local_changed(self.id)
        except Exception:
            log.exception("schedule wake failed for session %s", self.id)
        return completion_status

    async def interrupt(self, clear_queue: bool = False) -> None:
        if clear_queue:
            self.clear_queue()
        if self.status != "running":
            return
        # counted separately from the sticky flag: a post-turn sync barrier
        # aborts only on a stop pressed after it began, never on the stop
        # that ended the engine turn it is trying to persist
        self._interrupt_count += 1
        already_interrupted = self.interrupted
        self.interrupted = True
        self._turn_stopping = True
        self._publish_steering_state()
        if not already_interrupted:
            self.broadcast({"type": "status", "text":
                            "Ending the wait for background tasks..."
                            if self._bg_wait_since is not None else
                            "Interrupting..."})
        proc = self.proc
        # A stop can arrive while create_subprocess_exec or the driver's initial
        # stdin handshake is in flight. _run_turn observes the flag as soon as
        # the process is ready, so this keypress is not lost in that window.
        if already_interrupted or proc is None or proc.returncode is not None or not self._proc_ready:
            return
        await self._interrupt_proc(proc)

    async def _interrupt_proc(self, proc, driver=None) -> None:
        if self._bg_wait_since is not None or self._turn_result_seen:
            # The model has answered; only background tasks or outstanding
            # control replies keep the process alive. Stop ends the tasks
            # through the engine's own stop request, then the wait through
            # EOF, rather than interrupting an already completed turn - and
            # EOF alone no longer ends them (WAIT_STOP_TIMEOUT), so SIGINT
            # follows at once for whatever is left.
            if self._bg_tasks:
                try:
                    session = db.get_session(self.id) or {}
                    if driver is None:
                        driver = get_driver(session["engine"])
                    if await self._send_task_stops(driver, session, by_user=True):
                        await self._tasks_gone(WAIT_STOP_TIMEOUT)
                except Exception as e:
                    log.warning("background task stops failed for session %s: %s",
                                self.id, e)
            self._close_stdin()
            for delay, sig in ((1, signal.SIGINT), (1 + WAIT_EXIT_GRACE, signal.SIGKILL)):
                asyncio.get_event_loop().call_later(delay, self._signal_if_alive, proc, sig)
            return
        try:
            session = db.get_session(self.id) or {}
            if driver is None:
                driver = get_driver(session["engine"])
            if self.pending_approval is not None:
                cancelled = driver.cancel_approval_payload(self.pending_approval)
                if cancelled is not None and proc.stdin is not None and \
                        not proc.stdin.is_closing():
                    await self._write_stdin(cancelled)
                rid = self.pending_approval.get("request_id", "")
                self.pending_approval = None
                self.broadcast({"type": "approval_resolved", "request_id": rid,
                                "behavior": "cancelled"})
            await self._send_protocol_interrupt(driver, session)
        except Exception as e:
            log.warning("interrupt payload failed for session %s: %s", self.id, e)
        for delay, sig in ((3, signal.SIGINT), (8, signal.SIGKILL)):
            asyncio.get_event_loop().call_later(delay, self._signal_if_alive, proc, sig)

    async def _send_protocol_interrupt(self, driver, session) -> bool:
        """Send the engine-native interrupt once its allocated turn id exists.

        A stop can race a JSONL engine's initialize/thread handshake. The first
        attempt then has no addressable turn; the stdout pump retries after
        each protocol message while the existing signal timers remain the
        bounded fallback.
        """
        if self._interrupt_protocol_sent:
            return True
        transport = driver.turn_transport(self._driver_ctx)
        if transport is not None and transport.interrupt():
            self._interrupt_protocol_sent = True
            return True
        proc = self.proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            return False
        payload = driver.interrupt_payload(session, self._driver_ctx)
        if payload is None:
            return False
        await self._write_stdin(payload)
        self._interrupt_protocol_sent = True
        return True

    def _signal_if_alive(self, proc, sig) -> None:
        # Engines are spawned in their own process group (start_new_session):
        # signal the whole group, because e.g. codex is a node wrapper whose
        # native child would otherwise survive as an orphan holding thread locks.
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                try:
                    proc.send_signal(sig)
                except ProcessLookupError:
                    pass

    async def approval_response(self, request_id: str, behavior: str,
                                message: str = "", updated_permissions=None,
                                answers=None) -> None:
        """Answer the pending approval. ``answers`` is the person's reply to
        a ``kind: "question"`` request, by row index; the driver turns it
        into the engine's own shape (an allow without one is "no answer")."""
        pending = self.pending_approval
        if not pending or pending.get("request_id") != request_id:
            return
        if not isinstance(answers, dict):
            answers = None
        self.pending_approval = None
        if session_tasks.record(self.id) or schedules.run_record(self.id):
            broadcast_sessions()
        session = db.get_session(self.id)
        driver = get_driver(session["engine"])
        try:
            payload = driver.approval_payload(request_id, behavior, pending.get("input") or {},
                                              message=self._unscrub_value(message),
                                              updated_permissions=self._unscrub_value(
                                                  updated_permissions),
                                              request=pending,
                                              answers=self._unscrub_value(answers))
            await self._write_stdin(payload)
        except Exception as e:
            log.error("approval write failed for session %s: %s", self.id, e)
        self._publish_steering_state(session)
        # a setMode suggestion accepted -> persist as the session's mode for future turns
        for perm in updated_permissions or []:
            if isinstance(perm, dict) and perm.get("type") == "setMode" and perm.get("mode"):
                db.touch_session(self.id, permission_mode=perm["mode"])
                self.broadcast({"type": "session_meta",
                                "session": session_payload(db.get_session(self.id))})
        self.broadcast({"type": "approval_resolved", "request_id": request_id, "behavior": behavior})

    async def kill(self) -> None:
        context = self._queue_reorder
        if context is not None:
            self._release_queue_reorder(context[0], context[1])
        if self.queue:
            # Parked, not discarded: these prompts were written by a person.
            # They come back after the restart marked as held, for an explicit
            # re-send, because the transcript they were queued behind may have
            # ended mid-thought.
            self.held.extend(self.queue)
            self.queue.clear()
            # Held work is already stopped and has resend/discard controls of
            # its own. Carrying pause into that state would be redundant and
            # would make a later explicit resend surprisingly stay blocked.
            self.paused_queue.clear()
            self._broadcast_queue()
        proc = self.proc
        if proc is None or proc.returncode is not None:
            return
        self._turn_stopping = True
        self._publish_steering_state()
        if self._bg_wait_since is not None or self._turn_result_seen:
            # Idle on background work or control replies: end the wait too.
            self._close_stdin()
        # SIGINT first: engines abort the turn cleanly (codex releases its
        # thread writer and records the interruption), then escalate.
        self._signal_if_alive(proc, signal.SIGINT)
        try:
            await asyncio.wait_for(proc.wait(), timeout=8)
        except asyncio.TimeoutError:
            self._signal_if_alive(proc, signal.SIGKILL)

    # ---- remote workspace ----

    def workspace_barrier_active(self) -> bool:
        """Whether this session's mirror is holding at a sync barrier."""
        return bool(self._ws_phase)

    def workspace_grant(self, body: dict) -> dict:
        """Controller-reported progress or result for a sync barrier."""
        if body.get("progress"):
            if not self._ws_phase:
                return {"ok": False, "error": "no sync barrier is waiting"}
            self._ws_progress_at = time.monotonic()
            return {"ok": True, "phase": self._ws_phase}
        phase = str(body.get("phase") or "")
        if self._ws_phase and phase == self._ws_phase:
            self._ws_result = dict(body)
            self._ws_progress_at = time.monotonic()
            if self._ws_event is not None:
                self._ws_event.set()
            return {"ok": True, "phase": phase}
        if phase == "idle" and self.status != "running":
            # a parked mirror was reconciled between turns: keep the durable
            # dirty flag truthful so blockers and badges clear themselves
            if body.get("ok") and body.get("clean"):
                try:
                    db.touch_session(self.id, ws_dirty=0)
                except Exception:
                    log.warning("could not clear the dirty flag for session %s",
                                self.id)
                broadcast_sessions()
            return {"ok": True, "phase": "idle"}
        return {"ok": False, "error": "no matching sync barrier is waiting"}

    async def _workspace_barrier(self, phase: str) -> dict:
        """Hold the turn at a sync barrier until a controller grant.

        Pre-turn, the engine must not start on a stale mirror; post-turn, the
        turn is not complete until the authoritative project durably holds its
        changes. The hub stays status='running' throughout, so queues, the
        shutdown grace window, and idle gating need no special cases.
        """
        self._ws_phase = phase
        self._ws_event = asyncio.Event()
        self._ws_result = None
        self._ws_progress_at = time.monotonic()
        started = time.monotonic()
        interrupts_before = self._interrupt_count
        self.broadcast({"type": "status", "text": "Syncing workspace files..."})
        broadcast_sessions()   # watchers see workspace_phase and service it
        _notify_workspace_phase(self.id, phase)
        # generous while a controller keeps reporting progress, strict when
        # nothing claims the barrier at all
        hard_limit = 1800.0 if phase == "pre" else 900.0
        quiet_limit = 240.0
        try:
            while not self._ws_event.is_set():
                try:
                    await asyncio.wait_for(self._ws_event.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                if phase == "pre" and self.interrupted:
                    return {"ok": False, "interrupted": True}
                if phase == "post" and self._interrupt_count > interrupts_before:
                    return {"ok": False,
                            "error": "sync wait stopped by the user"}
                if _draining:
                    return {"ok": False, "error": "backend is shutting down"}
                now = time.monotonic()
                if now - started > hard_limit or \
                        now - self._ws_progress_at > quiet_limit:
                    return {"ok": False,
                            "error": "no controller completed the workspace "
                                     "sync in time"}
            result = self._ws_result
            if not isinstance(result, dict):
                return {"ok": False, "error": "invalid sync grant"}
            return result
        finally:
            self._ws_phase = ""
            self._ws_event = None
            self._ws_result = None
            broadcast_sessions()

    def _park_queue(self) -> None:
        """Move waiting prompts to held, like a restart does: the failure
        that stopped this turn would stop each of them identically."""
        if not self.queue:
            return
        self.held.extend(self.queue)
        self.queue.clear()
        self.paused_queue.clear()
        self._broadcast_queue()

    def _scrub_value(self, value):
        """Present the authoritative project path instead of the mirror."""
        if not self._ws_map:
            return value
        prefix, label = self._ws_map
        if isinstance(value, str):
            return value.replace(prefix, label) if prefix in value else value
        if isinstance(value, list):
            return [self._scrub_value(item) for item in value]
        if isinstance(value, dict):
            return {key: self._scrub_value(item) for key, item in value.items()}
        return value

    def _unscrub_value(self, value):
        """User-authored approval edits travel back in the engine's paths."""
        if not self._ws_map:
            return value
        prefix, label = self._ws_map
        if isinstance(value, str):
            return value.replace(label, prefix) if label in value else value
        if isinstance(value, list):
            return [self._unscrub_value(item) for item in value]
        if isinstance(value, dict):
            return {key: self._unscrub_value(item) for key, item in value.items()}
        return value

    # ---- turn internals ----

    def _background_payload(self) -> dict:
        """Live engine background tasks for consoles, with the status line to
        show while the model waits on them. A task the engine tied to its
        call (``tool_use_id``) names that call's event (``call_seq``); every
        task says when it started (``started_at``, this node's clock): its
        call's stamp, else when this turn first heard of it. ``stoppable``
        says the turn can stop one of them (stop_background_task)."""
        tasks = []
        for row in self._bg_tasks:
            task = dict(row)
            call = self._turn_calls.get(str(task.get("tool_use_id") or ""))
            if call:
                task["call_seq"], task["started_at"] = call
            else:
                task["started_at"] = self._bg_seen.setdefault(
                    str(task.get("id") or ""), time.time())
            effort = self._bg_effort.get(str(task.get("id") or ""))
            if effort:
                task["effort"] = effort
            tasks.append(task)
        tasks = self._scrub_value(tasks)
        waiting = self._bg_wait_since is not None and self.status == "running"
        ready = bool(tasks or self._stoppable_calls) and self._task_stop_ready()
        payload = {"tasks": tasks, "waiting": waiting,
                   "stoppable": bool(tasks) and ready,
                   "text": _background_wait_status(tasks, self._bg_note) if waiting else ""}
        if ready and self._stoppable_calls and not self._turn_result_seen:
            payload["stoppable_calls"] = list(self._stoppable_calls)
        return payload

    def _publish_background(self) -> None:
        self._look_for_task_efforts()
        payload = self._background_payload()
        self.broadcast({"type": "background_tasks", **payload})
        if payload["waiting"]:
            self.broadcast({"type": "status", "text": payload["text"]})

    def _look_for_task_efforts(self) -> None:
        """Start a look for the effort of every background agent the engine
        records it for and this turn does not know yet (a row carrying
        ``engine``), once per agent per turn."""
        driver, ctx = self._turn_driver, self._driver_ctx
        if driver is None or ctx is None or not driver.reads_task_effort:
            return
        for row in self._bg_tasks:
            task_id = str(row.get("id") or "")
            if task_id and row.get("engine") and task_id not in self._bg_effort and \
                    task_id not in self._bg_seek:
                self._bg_seek[task_id] = asyncio.ensure_future(
                    self._look_for_task_effort(driver, ctx, task_id))

    async def _look_for_task_effort(self, driver, ctx, task_id) -> None:
        """Ask the driver after each of TASK_EFFORT_LOOKS seconds until it says:
        the engine writes it down only once the agent has answered. Ends with
        the task, the turn, or the first answer."""
        for delay in TASK_EFFORT_LOOKS:
            await asyncio.sleep(delay)
            row = next((item for item in self._bg_tasks
                        if str(item.get("id") or "") == task_id), None)
            if self._driver_ctx is not ctx or row is None:
                return
            try:
                effort = await driver.background_task_effort(ctx, dict(row))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.debug("session %s: effort of background task %s unread",
                          self.id, task_id, exc_info=True)
                effort = ""
            if self._driver_ctx is not ctx:
                return
            if effort:
                self._bg_effort[task_id] = str(effort)[:32]
                self._publish_background()
                return

    def _stop_task_effort_looks(self) -> None:
        for look in self._bg_seek.values():
            look.cancel()
        self._bg_seek = {}
        self._bg_effort = {}

    def _set_background_tasks(self, tasks) -> None:
        tasks = [dict(row) for row in tasks if isinstance(row, dict)]
        if tasks == self._bg_tasks:
            return
        self._bg_tasks = tasks
        self._publish_background()

    def _task_stop_ready(self, session=None) -> bool:
        """Whether the running turn can stop an individual task."""
        proc = self.proc
        if self.status != "running" or self.interrupted or \
                self._turn_stopping or self._driver_ctx is None or \
                not self._proc_ready or proc is None or proc.returncode is not None or \
                proc.stdin is None or proc.stdin.is_closing():
            return False
        session = session or db.get_session(self.id) or {}
        try:
            driver = get_driver(str(session.get("engine") or ""))
        except KeyError:
            return False
        return bool(driver.stop_task_ready(session, self._driver_ctx))

    async def stop_tool_call(self, seq: int) -> dict:
        """The console names only the card. Resolve its handle in this turn."""
        task_id = self._stoppable_calls.get(seq)
        if not task_id or self._turn_result_seen:
            return {"error": "that command is no longer available to stop"}
        return await self._stop_task(task_id, seq)

    async def stop_background_task(self, task_id: str) -> dict:
        """Stop one engine background task of this hub's running turn.

        The driver addresses the engine's own control channel. Its answer only
        says it took the request: the live set the engine reports ahead of
        that answer decides whether the task is gone. A second request for a
        task already being stopped shares the first. When the task was the
        last one a finished answer waited on, the turn loop ends the wait
        (stop_task_result), since the engine wakes nobody for a stop.
        """
        if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
            return {"error": "invalid background task id"}
        return await self._stop_task(task_id)

    async def _stop_task(self, task_id, call_seq=None) -> dict:
        subject = "command" if call_seq is not None else "background task"
        record = self._task_stops_by_task.get(task_id)
        if record is not None and record["call_seq"] != call_seq:
            return {"error": "that task is already being stopped"}
        if record is None:
            if call_seq is None and all(row.get("id") != task_id for row in self._bg_tasks):
                return {"error": "that background task is no longer running"}
            session = db.get_session(self.id)
            if session is None:
                return {"error": "session gone"}
            if not self._task_stop_ready(session):
                return {"error": "the active turn cannot stop a " + subject}
            driver = get_driver(session["engine"])
            request_id = uuid.uuid4().hex
            payload = driver.stop_task_payload(
                session, self._driver_ctx, task_id, request_id)
            if not isinstance(payload, dict):
                return {"error": "the active turn cannot stop a " + subject}
            record = {"request_id": request_id, "task_id": task_id, "call_seq": call_seq,
                      "future": asyncio.get_running_loop().create_future()}
            self._task_stops[request_id] = record
            self._task_stops_by_task[task_id] = record
            try:
                await self._write_stdin(payload)
            except (BrokenPipeError, ConnectionError, OSError, RuntimeError) as exc:
                log.info("task stop write failed for session %s: %s",
                         self.id, exc)
                self._settle_task_stop(
                    record, False, "the turn ended before the request was sent")
        try:
            ok, error = await asyncio.wait_for(
                asyncio.shield(record["future"]), TASK_STOP_TIMEOUT)
        except asyncio.TimeoutError:
            self._settle_task_stop(
                record, False, "the engine did not answer within {:g}s".format(
                    TASK_STOP_TIMEOUT))
            ok, error = record["future"].result()
        if not ok:
            return {"error": error}
        if call_seq is not None:
            # Acknowledgement alone also arrives for an unknown task, or
            # for a command that finished before the request reached it.
            if not record.get("stopped"):
                return {"error": "the engine did not confirm stopping that command"}
            return {"ok": True, "call_seq": call_seq}
        if any(str(row.get("id") or "") == task_id for row in self._bg_tasks):
            return {"error": "the engine kept the task running"}
        return {"ok": True, "task_id": task_id}

    def _settle_task_stop(self, record, ok, error="") -> None:
        self._task_stops.pop(record["request_id"], None)
        if self._task_stops_by_task.get(record["task_id"]) is record:
            del self._task_stops_by_task[record["task_id"]]
        if not record["future"].done():
            record["future"].set_result((bool(ok), str(error or "")))

    def _handle_task_stop_result(self, act) -> None:
        record = self._task_stops.get(str(act.get("request_id") or ""))
        if record is not None:
            self._settle_task_stop(record, bool(act.get("ok")),
                                   str(act.get("error") or ""))

    def _fail_task_stops(self, reason) -> None:
        for record in list(self._task_stops.values()):
            self._settle_task_stop(record, False, reason)

    async def _send_task_stops(self, driver, session, by_user=False) -> list:
        """Ask the engine to stop every background task still running, as a
        wait on them ends: its own stop request per task, the one the
        console's per-task stop sends. `by_user` says whose stop it is, for
        the ending's wording. Answers the ids of the requests that went out;
        the engine reports each task's end before it answers its request
        (probed on claude 2.1.312), and nothing here waits for either - the
        turn loop is the one reading."""
        ctx = self._driver_ctx
        proc = self.proc
        if ctx is None or proc is None or proc.returncode is not None or \
                proc.stdin is None or proc.stdin.is_closing() or \
                not driver.stop_task_ready(session, ctx):
            return []
        sent = []
        for row in list(self._bg_tasks):
            task_id = str(row.get("id") or "")
            if not _TASK_ID_RE.fullmatch(task_id):
                continue
            request_id = uuid.uuid4().hex
            payload = driver.stop_task_payload(session, ctx, task_id, request_id,
                                               by_user=by_user)
            if not isinstance(payload, dict):
                continue
            try:
                await self._write_stdin(payload)
            except (BrokenPipeError, ConnectionError, OSError, RuntimeError) as exc:
                log.info("background task stop write failed for session %s: %s",
                         self.id, exc)
                break
            sent.append(request_id)
        return sent

    async def _tasks_gone(self, timeout) -> bool:
        """Wait, from outside the turn loop, until the engine reports no
        background task left (or the process is gone), at most `timeout`."""
        end = time.monotonic() + timeout
        while self._bg_tasks:
            proc = self.proc
            if proc is None or proc.returncode is not None or time.monotonic() >= end:
                return not self._bg_tasks
            await asyncio.sleep(0.05)
        return True

    def _close_stdin(self) -> None:
        # Probed on claude 2.1.258: closing stdin ends an unanswered side
        # question outright, so nothing may be left waiting on an answer that
        # can no longer arrive. This is the single choke point for that.
        self._fail_side_questions("the turn ended before the engine answered")
        self._fail_task_stops("the turn ended before the engine answered")
        self._bg_check_id = ""
        self._bg_note = ""
        proc = self.proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            return
        try:
            proc.stdin.close()
        except Exception:
            pass

    async def _write_stdin(self, obj: dict) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise RuntimeError("no stdin")
        async with self._stdin_lock:
            proc.stdin.write((json.dumps(obj) + "\n").encode())
            await proc.stdin.drain()

    def _reports_on_compaction(self, kind: str, data: dict) -> bool:
        """Whether this row reports on the compaction in progress: the
        engine's own report of it, and for a Tools compaction also its
        turn's errors, result, interruption and context reset."""
        subtype = data.get("subtype") if kind == "info" else None
        if subtype == "compact":
            return True
        return self._compaction_tool and (
            kind in ("error", "result") or subtype in ("interrupted", "context_reset"))

    def _emit(self, kind: str, data: dict) -> dict:
        if self._compaction_seq and "compaction_seq" not in data and \
                self._reports_on_compaction(kind, data):
            data = dict(data, compaction_seq=self._compaction_seq)
        ev = db.add_event(self.id, kind, self._scrub_value(data))
        self.broadcast({"type": "event", "event": ev})
        if kind == "tool_use" and data.get("tool_use_id"):
            self._turn_calls[str(data["tool_use_id"])] = (ev["seq"], ev["ts"])
        elif kind == "info" and data.get("subtype") == "task" and data.get("by_user") and \
                data.get("status") == "stopped":
            record = self._task_stops_by_task.get(data.get("task_id"))
            call = self._turn_calls.get(data.get("tool_use_id"))
            if record and call and record["call_seq"] == call[0]:
                record["stopped"] = True
        return ev

    def _note_turn_config(self, session) -> None:
        """Record this turn's requested model/effort and mark request changes.

        Deliberately driven by turns, not by the picker: choosing a model in the
        UI changes nothing until a prompt is sent under it, so a selection that
        never reached an engine must not claim the session moved. The first turn
        of a session - or the first after an engine switch - only establishes
        the baseline; there is no earlier configuration to have moved from.

        The request is deliberately not called effective: an engine ``model``
        action later records that independently in ``last_model``.  When a
        divider closes the previous segment, it uses that confirmed model so a
        reroute is not rewritten as the picker value.
        """
        previous = parse_used_config(session.get("used_config"))
        current = {"model": session.get("model") or "", "effort": session.get("effort") or ""}
        self._model_move_announced = False
        if previous == current:
            return
        if previous is not None:
            def desc(cfg):
                return " ".join(x for x in (cfg["model"] or "default", cfg["effort"]) if x)
            self._emit("info", {
                "subtype": "config_change",
                "text": f"model/effort changed: {desc(previous)} → {desc(current)}",
                # the engine these names belong to: a later switch must not make
                # the WebUI read this line against a different engine's catalog
                "engine": session.get("engine") or "",
                "from_model": session.get("last_model") or previous["model"],
                "from_effort": previous["effort"],
                "to_model": current["model"], "to_effort": current["effort"],
            })
            self._model_move_announced = current["model"] != previous["model"]
        raw = json.dumps(current)
        session["used_config"] = raw
        update = {"used_config": raw}
        if previous is not None and current["model"] != previous["model"]:
            # The previous effective model belongs to the segment the divider
            # just closed. Until this turn's engine reports its model there is
            # no confirmed effective value for the new request - nor anything
            # standing in for it.
            session["last_model"] = ""
            update["last_model"] = ""
            self._model_substitute = None
        db.touch_session(self.id, **update)
        self.broadcast({"type": "session_meta",
                        "session": session_payload(db.get_session(self.id))})

    def _note_effective_model(self, session, driver, ctx, new_model: str,
                              note: str = "") -> None:
        """Record an engine model report and surface only semantic moves.

        Requested aliases and effective ids belong to the driver protocol.
        The runner keeps their raw values for audit/display, but delegates
        equivalence so it never learns vendor families, versions or modifiers.

        A reported model that does not serve this turn's request stands in
        for it: the engine said it switched (``note``, in its own words), or
        the model is not the one asked for - for the engine's default, not
        the one this turn reported first. Each stand-in that starts, and the
        requested model coming back within the turn, is a transcript card;
        while one answers, session payloads carry model_substitute; and the
        prompt's result is preceded by a summary (_note_turn_models). The
        requested model returning at a later turn's start is expected - a
        fallback lasts one turn - and passes quietly.
        """
        new_model = str(new_model or "")
        if not new_model:
            return
        note = str(note or "")
        requested = (session.get("model") or "").strip()
        turn = self._turn_models
        if turn is None:
            turn = self._turn_models = _TurnModels(requested)
        if requested:
            serves = driver.model_request_matches(requested, new_model, ctx)
        else:
            if not turn.baseline and not note:
                turn.baseline = new_model
            serves = bool(turn.baseline) and driver.models_equivalent(
                turn.baseline, new_model, ctx)
        standing_in = bool(note) or not serves
        if not standing_in:
            turn.requested_seen = True
        old_model = session.get("last_model") or ""
        model_changed = bool(old_model) and not driver.models_equivalent(
            old_model, new_model, ctx)
        first_report = not old_model
        # This turn's own divider already announced a requested move, so only
        # an unasked-for effective move is worth another transcript line.
        announced = self._model_move_announced
        self._model_move_announced = False
        previous = turn.current
        moved = False
        engine = session.get("engine") or ""
        if standing_in:
            if not previous or not driver.models_equivalent(previous, new_model, ctx):
                moved = True
                turn.note = note
                self._emit("info", {
                    "subtype": "model_switch", "state": "substituted",
                    "engine": engine, "requested": requested,
                    "baseline": turn.baseline if not requested else "",
                    "served": new_model, "note": note,
                    "text": note or "{} is answering instead of {}".format(
                        new_model, _requested_phrase(requested, turn.baseline))})
            elif note:
                turn.note = note
            if not any(driver.models_equivalent(model, new_model, ctx)
                       for model in turn.substitutes):
                turn.substitutes.append(new_model)
            turn.current = new_model
        elif previous:
            moved = True
            turn.current = ""
            turn.note = ""
            self._emit("info", {
                "subtype": "model_switch", "state": "resumed",
                "engine": engine, "requested": requested, "served": new_model,
                "text": "{} is answering again".format(new_model)})
        elif model_changed and not announced and self._model_substitute is None:
            self._emit("info", {
                "subtype": "model_switch", "state": "changed", "engine": engine,
                "from_model": old_model, "to_model": new_model,
                "text": "engine model changed: {} → {}".format(old_model, new_model),
            })

        # Equivalent protocol spellings do not churn last_model or its
        # session_meta broadcast. The first report and a real move remain raw.
        if first_report or model_changed:
            session["last_model"] = new_model
            db.touch_session(self.id, last_model=new_model)
            moved = True
        state = {"engine": engine, "requested": requested,
                 "served": session.get("last_model") or "",
                 "baseline": turn.baseline if not requested else "",
                 "note": turn.note} if standing_in else None
        if state != self._model_substitute:
            self._model_substitute = state
            moved = True
        # Every transition is published, even one leaving the payload as it
        # was: a console moves the served name itself at a turn's start
        # (turn_init) and needs the node's word on it that same turn.
        if moved:
            self.broadcast({"type": "session_meta",
                            "session": session_payload(db.get_session(self.id))})

    def _note_turn_models(self, session, tool: str = "") -> None:
        """The summary ahead of a prompt's result when another model answered.

        Written once, whenever any answer of the prompt came from a model
        other than the one requested - also when the requested model came
        back before the end (``throughout`` false). The cards where each
        switch happened and the live state tell it as it happens; this is
        what the finished prompt reads."""
        turn = self._turn_models
        if turn is None or not turn.substitutes or turn.summarized:
            return
        turn.summarized = True
        requested = turn.requested
        baseline = turn.baseline if not requested else ""
        what = "this turn" if tool else "this prompt"
        data = {
            "subtype": "model_substituted", "engine": session.get("engine") or "",
            "requested": requested, "baseline": baseline,
            "models": list(turn.substitutes), "throughout": not turn.requested_seen,
            "note": turn.note,
            "text": "{} answered {}{} instead of {}".format(
                _model_names(turn.substitutes), "part of " if turn.requested_seen else "",
                what, _requested_phrase(requested, baseline)),
        }
        if tool:
            data["tool"] = tool
        self._emit("info", data)

    async def _retry_pause(self, fields: dict, attempt: int) -> bool:
        """Hold a retried prompt for its back-off. False when the wait was cut
        short: a stop drops the prompt like any interrupted turn, a shutdown
        parks it as held, and a deleted session simply ends."""
        delay = max(0.0, float(fields.get("delay") or 0))
        if fields.get("fresh"):
            self.broadcast({"type": "status", "text": "Starting a fresh conversation..."})
        else:
            self.broadcast({"type": "status", "text":
                            "Retrying in {}s after the engine's transient failure "
                            "(attempt {} of {})...".format(
                                int(round(delay)), attempt, ENGINE_MAX_ATTEMPTS)})
        until = time.monotonic() + delay
        while True:
            if _hubs.get(self.id) is not self:
                return False
            if _draining:
                self.held.append(str(fields.get("text") or ""))
                self._persist_queue()
                self._broadcast_queue()
                self._emit("info", {"subtype": "interrupted",
                                    "text": "Retry parked by the restart; re-send "
                                            "the held prompt to continue"})
                return False
            if self.interrupted:
                self._emit("info", {"subtype": "interrupted",
                                    "text": "Retry cancelled by user"})
                return False
            remaining = until - time.monotonic()
            if remaining <= 0:
                return True
            await asyncio.sleep(min(0.5, remaining))

    async def _run_turn(self, item) -> None:
        tool_fields = dict(item.get("fields") or {}) if _is_queued_tool(item) else None
        tool = str(tool_fields.get("tool") or "") if tool_fields else ""
        retry_fields = dict(item.get("fields") or {}) if _is_queued_retry(item) else None
        attempt = max(1, int(retry_fields.get("attempt") or 1)) if retry_fields else 1
        text = "" if tool else \
            str(retry_fields.get("text") or "") if retry_fields else item
        got_result = False
        end_event = None       # closing event for a run without a result row
        reported_usage = None
        # a tool turn owns no prompt text; a retry's prompt is already there
        user_event_persisted = bool(tool) or retry_fields is not None
        user_seq = int(retry_fields.get("user_seq") or 0) if retry_fields else 0
        retry_delay = None   # set when this attempt ended in a transient failure
        fresh_retry = False  # ...or when the engine no longer had its conversation
        engine_ran = False
        descriptor = None
        transport = None
        stderr_task = None
        context_checkpoint = ""
        pending_tools = tool_calls.PendingTools()
        self._block_status = "error"   # until a result says otherwise
        self._compaction_seq = 0
        self._compaction_tool = False
        try:
            session = db.get_session(self.id)
            await session_tasks.wait_for_workspace(session, self)
            session = db.get_session(self.id)  # A workspace move may have finished while waiting.
            descriptor = workspace_sync.session_workspace(session)
            self._ws_map = ((session["cwd"],
                             str(descriptor.get("root") or session["cwd"]))
                            if descriptor else None)
            try:
                session, workspace_reset = workspaces.ensure_session(session)
            except workspaces.WorkspaceError as exc:
                self._emit("error", {"text": "Scratch workspace unavailable: {}".format(exc)})
                return
            if workspace_reset:
                self._emit("info", {
                    "subtype": "workspace_reset",
                    "text": "Scratch workspace recreated; its previous files were unavailable.",
                })
                self.broadcast({"type": "session_meta", "session": session_payload(session)})
                broadcast_sessions()
            driver = get_driver(session["engine"])
            # Fast is a semantic request, not a stored service-tier id. Refresh
            # the engine-owned catalog before each enabled turn (normally a
            # cache hit), then fail safe to standard if an upgrade removed or
            # renamed the model capability. The transcript makes that
            # adjustment explicit instead of silently claiming Fast stayed on.
            if session.get("fast_mode"):
                await driver.refresh_model_options()
                if not driver.fast_mode_tier(session.get("model") or ""):
                    db.touch_session(self.id, fast_mode=0)
                    session = db.get_session(self.id)
                    self._emit("info", {
                        "subtype": "config_adjusted",
                        "text": "Fast mode was turned off because this model's "
                                "current catalog no longer offers it.",
                    })
                    self.broadcast({"type": "session_meta",
                                    "session": session_payload(session)})
                    broadcast_sessions()
            db.touch_session(self.id, status="running")
            broadcast_sessions()

            if tool:
                tag = str(tool_fields.get("engine") or "")
                if tag and tag != str(session.get("engine") or ""):
                    # its engine switch was cancelled or reordered away
                    self._block_status = "ok"
                    current = str(session.get("engine") or "")
                    self._emit("info", {
                        "subtype": "config_skipped",
                        "text": "Skipped a queued {} that belonged to {} - this "
                                "session is on {}.".format(
                                    SESSION_TOOLS.get(tool, tool), _engine_label(tag),
                                    _engine_label(current) or "another engine"),
                        # the console names both engines on the skipped tool
                        "tool": tool, "engine": tag, "session_engine": current})
                    return
                if workspace_reset or not session.get("native_session_id"):
                    self._emit("error", {
                        "text": "Nothing to {} yet - this session has not run a "
                                "turn.".format("compact" if tool == "compact" else "undo"),
                        "tool": tool})
                    return

            if retry_fields is not None and \
                    not await self._retry_pause(retry_fields, attempt):
                return

            fresh_native_session = _starts_fresh_native_session(
                session, workspace_reset, driver)
            if fresh_native_session:
                # a rollback promised against the previous native conversation
                # cannot apply to a new one
                driver_base.undo_state_clear(self.id)
            do_handoff = fresh_native_session and \
                (workspace_reset or handoff.needs_handoff(session))
            user_ev = None
            if retry_fields is None:
                # one account per prompt: a retry of it keeps adding to it
                self._turn_models = _TurnModels((session.get("model") or "").strip())
            if tool:
                start = self._emit("info", {
                    "subtype": "tool", "tool": tool, "phase": "start",
                    "engine": session.get("engine") or "",
                    "text": "Compacting context" if tool == "compact"
                            else "Undoing the last turn"})
                if tool == "compact":
                    self._compaction_seq = int(start["seq"])
                    self._compaction_tool = True
            elif retry_fields is None:
                # ahead of the prompt: the divider introduces the turns below it
                self._note_turn_config(session)
                user_ev = self._emit("user", {"text": text})
                user_seq = int(user_ev.get("seq") or 0)
                user_event_persisted = True

            if descriptor is not None:
                grant = await self._workspace_barrier("pre")
                if grant.get("interrupted"):
                    self._emit("info", {
                        "subtype": "interrupted",
                        "text": "Turn interrupted while syncing the workspace"})
                    return
                if not grant.get("ok"):
                    self._emit("error", {"text": "Workspace sync failed: {}".format(
                        grant.get("error") or "unknown error")})
                    self._park_queue()
                    return
                if grant.get("conflicts"):
                    self._emit("info", {
                        "subtype": "workspace_conflicts",
                        "text": "{} path(s) differ between the project and this "
                                "session's copy; conflicting paths keep their "
                                "local state this turn - resolve them from the "
                                "workspace chip.".format(grant["conflicts"])})
                try:
                    db.touch_session(self.id, ws_dirty=1)
                except Exception:
                    log.warning("could not mark session %s workspace dirty",
                                self.id)

            prompt = text
            first_turn = fresh_native_session
            if do_handoff and user_seq:
                prompt = handoff.build(session, exclude_seq=user_seq) + text
                self.broadcast({"type": "status", "text": "Seeding new engine with handoff..."})

            pinned = str(uuid.uuid4())
            self._active_turn_id = pinned
            self._browser_activity_announced = set()
            self._terminal_activity_announced = set()
            self._vnc_activity_announced = set()
            # a tool turn addresses the native conversation alone: no agent
            # bridges and no guidance, so nothing can steer or extend it
            browser_mcp = None if tool else browser_agent.turn_mcp(self.id, pinned)
            terminal_mcp = None if tool else terminal_agent.turn_mcp(self.id, pinned)
            vnc_mcp = None if tool else vnc_agent.turn_mcp(self.id, pinned)
            spawn_mcp = None if tool else spawn_agent.turn_mcp(self.id, pinned)
            files_mcp = None if tool else files_agent.turn_mcp(self.id, pinned)
            preview_mcp = None if tool else preview_agent.turn_mcp(self.id, pinned)
            if not tool:
                await session_links.prepare_turn(self.id, pinned, text)
                from puppy import session_actions
                session_actions.turn_started(self.id, text, pinned, user_seq)
            session_mcp = None if tool else session_agent.turn_mcp(self.id, pinned)
            engines_mcp = None if tool else engines_agent.turn_mcp(self.id, pinned)
            # Main's agent manages its tasks; a task's agent its own apply
            task_mcp = None if tool else task_agent.turn_mcp(
                self.id, pinned, task_agent.role_for(session))
            if not tool and driver.defers_mcp_tools:
                await tool_loading.mark(self.id, text, (
                    browser_mcp, terminal_mcp, vnc_mcp, spawn_mcp, session_mcp,
                    task_mcp, files_mcp, preview_mcp, engines_mcp))
            system_prompt_text = "" if tool else system_prompts.turn_prompt(
                remote_workspace=descriptor is not None)
            if not tool:
                task_context = session_tasks.guidance(self.id, first_turn)
                if task_context:
                    system_prompt_text += "\n\n" + task_context
                # an engine that keeps background work alive past the answer
                # is told what a task left running holds up, and that it
                # will be asked about it (background_check below)
                if driver.background_guidance:
                    system_prompt_text += "\n\n" + driver.background_guidance
            driver_kwargs = {"browser_mcp": browser_mcp, "terminal_mcp": terminal_mcp,
                             "vnc_mcp": vnc_mcp, "spawn_mcp": spawn_mcp,
                             "system_prompt": system_prompt_text}
            if session_mcp:
                driver_kwargs["session_mcp"] = session_mcp
            if engines_mcp:
                driver_kwargs["engines_mcp"] = engines_mcp
            if task_mcp:
                driver_kwargs["task_mcp"] = task_mcp
            if files_mcp:
                driver_kwargs["files_mcp"] = files_mcp
            if preview_mcp:
                driver_kwargs["preview_mcp"] = preview_mcp
            if tool:
                driver_kwargs["tool"] = tool_fields
            elif session.get("context_window"):
                # Only this ephemeral copy can supply a launch argument.
                # A failed check leaves the preference dormant for this turn.
                tokens = session["context_window"]
                verified = await driver.launch_context_window(session.get("model") or "", tokens)
                if self.interrupted:
                    self._emit("info", {"subtype": "interrupted", "text": "Turn interrupted by user"})
                    return
                if verified:
                    session = dict(session, _verified_context_window=tokens)
                else:
                    self._emit("info", {
                        "subtype": "config_adjusted",
                        "text": "Could not verify the selected context window. "
                                "Using the engine default for this turn.",
                    })
            argv = driver.build_cmd(session, first_turn, prompt, pinned, **driver_kwargs)
            env = clean_env(dict(os.environ))
            runtime_home = os.path.expanduser("~")
            if runtime_home and runtime_home != "~":
                env.setdefault("HOME", runtime_home)
            env.update(driver.build_env(session, first_turn, prompt, pinned,
                                        **driver_kwargs))
            ctx = driver.turn_context(session, first_turn, prompt, pinned,
                                      **driver_kwargs)
            if not isinstance(ctx, dict):
                ctx = {}
            transport = driver.turn_transport(ctx)
            if transport is not None:
                env.update(transport.environment())
            self._driver_ctx = ctx
            self._turn_driver = driver
            self._publish_steering_state(session)

            try:
                folder = await places.visit(session["cwd"])
            except places.NotAnswering as exc:
                if self.interrupted:    # while it waited for the drive
                    self._emit("info", {"subtype": "interrupted", "text": "Turn interrupted by user"})
                else:
                    self._emit("error", {"text": f"Working directory unavailable: {exc}"})
                return
            if not folder.directory:
                self._emit("error", {"text": f"Working directory missing: {folder.path}"})
                return
            session_directories.reached(session["cwd"], folder.real)

            log.info("session %s turn: %s", self.id,
                     "{} {}".format(driver.label, tool) if transport is not None
                     else " ".join(argv[:8]) + " ...")
            turn_started = time.monotonic()
            argv, cwd = places.launch(folder, argv)
            self.proc = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, env=env,
                stdin=asyncio.subprocess.PIPE if driver.uses_stdin_stream else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,   # own process group so signals reach wrapper + children
                limit=STREAM_LIMIT)
            engine_ran = True

            stderr_task = asyncio.ensure_future(self._pump_stderr(self.proc))

            if driver.uses_stdin_stream:
                stdin_objects = driver.initial_stdin(session, prompt, tool=tool_fields) \
                    if tool else driver.initial_stdin(session, prompt)
                for obj in stdin_objects:
                    await self._write_stdin(obj)

            self._proc_ready = True
            if self.interrupted:
                await self._interrupt_proc(self.proc, driver)
            self._publish_steering_state(session)

            timeout = float(config.get("sessions.turn_timeout", 7200))
            # A pause on background work after the answer has its own limit
            # and does not count toward the turn's: its length is added to
            # the deadline when the model wakes (zero is unlimited for both).
            deadline = time.time() + timeout if timeout else float("inf")
            bg_limit = float(timeouts.background_wait_seconds())
            # The model's answer once it paused on background work. It becomes
            # the turn's result if the engine leaves before waking the model.
            pending_result = None
            wait_closed = ""       # why a wait was ended early, if it was
            # The model's answer held because a steer it had not read yet is
            # queued in the engine, which runs it as another round in this
            # same process (the driver's `turn_continue`): that round's result
            # ends the turn, and steering, side questions, approvals and Stop
            # stay live meanwhile. `continue_until` bounds the wait for that
            # round to begin; once it has, only the turn's own limit applies.
            held_for_steer = False
            continue_until = None
            timed_out = False
            bg_idle_since = None   # when every task ended without a wake-up
            # Each pause on background work is numbered; the model is asked
            # about its tasks once the pause has lasted, and again after any
            # answer but STOP (see background_check).
            bg_pause = 0
            bg_paused_at = 0.0     # monotonic start of the current pause
            bg_check_after = 0.0   # monotonic time the next check may be asked
            bg_check_prompted = False  # the last check was asked with a prompt waiting
            bg_kept_at = None      # monotonic time of the pause's last KEEP
            bg_check = None        # the unanswered check: id, pause, tasks, when
            bg_stop = None         # a STOP waiting for the user's own question
            bg_wait_seq = 0        # the current pause's own transcript row
            bg_wait_tasks = []     # the tasks that pause began with
            # A wait being ended: Puppy has asked the engine to stop its tasks
            # and closes stdin once they are gone (see WAIT_STOP_TIMEOUT).
            wait_stop = None
            # Once a wait is ended and stdin closed, when the engine is
            # interrupted, then killed, if it has not left (monotonic).
            exit_until = None
            exit_interrupted = False
            # Independent bounds for replies that can follow the turn result.
            # Neither channel may close stdin while the other is still owed a
            # response. These are durations, so wall-clock changes cannot
            # extend or cut short either grace.
            sq_grace_until = None
            steer_grace_until = None

            def settle_result(data) -> None:
                nonlocal got_result, retry_delay, sq_grace_until, context_checkpoint
                nonlocal steer_grace_until, fresh_retry
                if context_checkpoint and data.get("ok"):
                    if data.get("context_verified") is not True or \
                            data.get("native_session_id") != context_checkpoint:
                        data = dict(data, ok=False, stop_reason="error",
                                    error="The engine did not verify its compacted context")
                    else:
                        # The id is detached BEFORE native mutation. A crash
                        # at any earlier point therefore cannot resume an
                        # incomplete/empty native summary after restart.
                        db.touch_session(self.id, native_session_id=context_checkpoint)
                        context_checkpoint = ""
                got_result = True
                missing = str(data.get("native_missing") or "")
                if not data.get("ok") and missing and not context_checkpoint and \
                        missing == str(session.get("native_session_id") or ""):
                    # The engine no longer has the conversation this session
                    # resumes (Claude Code deletes saved conversations after
                    # 30 days by default). It can never be resumed, so the id
                    # goes and the next attempt is a fresh native conversation
                    # seeded with Puppy's transcript - for a prompt at once,
                    # in place of this failure.
                    session["native_session_id"] = ""
                    db.touch_session(self.id, native_session_id="")
                    driver_base.undo_state_clear(self.id)
                    name = getattr(driver, "label", "") or session.get("engine") or "The engine"
                    if not tool and not self.interrupted and not _draining:
                        fresh_retry = True
                        retry_delay = 0.0
                        self._block_status = "error"
                        self._emit("info", {
                            "subtype": "context_reset",
                            "text": "{} no longer has this conversation; starting a "
                                    "fresh one from Puppy's transcript".format(name)})
                        if driver.uses_stdin_stream:
                            self._close_stdin()
                        return
                    self._emit("info", {
                        "subtype": "context_reset",
                        "text": "{} no longer has this conversation; the next prompt "
                                "starts a fresh one from Puppy's transcript".format(name)})
                if not data.get("ok") and not tool and \
                        driver_base.looks_transient_auth(data.get("error")) and \
                        attempt < ENGINE_MAX_ATTEMPTS and \
                        not self.interrupted and not _draining:
                    # The vendor itself says "retry in a minute": the prompt
                    # runs again after a back-off, and only the final attempt's
                    # outcome becomes this prompt's result.
                    retry_delay = ENGINE_RETRY_DELAYS[
                        min(attempt, len(ENGINE_RETRY_DELAYS)) - 1]
                    self._block_status = "error"
                    retry_event = self._emit("info", {
                        "subtype": "engine_retry",
                        "text": "The engine reported a transient failure; "
                                "retrying in {}s (attempt {} of {})".format(
                                    int(round(retry_delay)), attempt + 1,
                                    ENGINE_MAX_ATTEMPTS),
                        "attempt": attempt + 1, "delay": int(round(retry_delay))})
                    if data.get("usage"):
                        token_usage.record_turn(session, retry_event, data)
                    if driver.uses_stdin_stream:
                        self._close_stdin()
                    return
                # One comparable duration on every result: elapsed wall time
                # from engine spawn through its final result, including tool
                # work and background-task wake-ups. Older/custom drivers may
                # still use duration_ms for a native measurement; retain it
                # under an explicit name before replacing the shared field.
                native_duration = data.get("duration_ms")
                if native_duration is not None and \
                        data.get("engine_duration_ms") is None:
                    data["engine_duration_ms"] = native_duration
                data["duration_ms"] = max(
                    0, int((time.monotonic() - turn_started) * 1000))
                self._block_status = "ok" if data.get("ok") else "error"
                if data.get("ok"):
                    driver_base.clear_auth_failure(session["engine"])
                elif driver_base.looks_like_auth_failure(data.get("error")):
                    driver_base.note_auth_failure(
                        session["engine"], str(data.get("error") or ""))
                if tool:
                    data["tool"] = tool
                # the last thing the prompt says before its result line
                self._note_turn_models(session, tool)
                token_usage.record_turn(session, self._emit("result", data))
                # A turn result completes the model's work, not necessarily
                # every protocol request. Drain outstanding acknowledgements
                # and side answers before ending the JSONL service.
                if driver.uses_stdin_stream:
                    if not self.interrupted:
                        now = time.monotonic()
                        if self._side_questions_pending():
                            sq_grace_until = now + SIDE_QUESTION_GRACE
                        if self._steers_pending():
                            steer_grace_until = now + STEERING_ACK_GRACE
                    if sq_grace_until is None and steer_grace_until is None:
                        self._close_stdin()

            async def end_wait(reason) -> None:
                """End a wait on background work for `reason`: ask the engine
                to stop the tasks still running - closing stdin alone no
                longer does (WAIT_STOP_TIMEOUT) - and finish once the engine
                reports them gone; at once when there are none, or when the
                engine cannot be asked."""
                nonlocal wait_closed, wait_stop
                if wait_closed:
                    return
                wait_closed = reason
                tasks = [dict(row) for row in self._bg_tasks]
                sent = await self._send_task_stops(driver, session) if tasks else []
                if sent:
                    # finished once every request is answered: the engine
                    # reports each task's end ahead of its answer
                    wait_stop = {"reason": reason, "tasks": tasks, "ids": set(sent),
                                 "until": time.monotonic() + WAIT_STOP_TIMEOUT}
                    self._bg_note = "stopping {}".format(
                        "it" if len(tasks) == 1 else "them")
                    self._publish_background()
                    self._publish_steering_state(session)
                    return
                finish_wait(reason, tasks)

            def finish_wait(reason, tasks) -> None:
                """The wait's end in the transcript, then stdin closed and the
                engine given WAIT_EXIT_GRACE to leave. A task still running
                here would keep it alive on EOF alone, so SIGINT, which ends
                the engine's tasks, follows at once."""
                nonlocal wait_stop, exit_until, exit_interrupted
                wait_stop = None
                length = _wait_length(bg_limit) if reason == "limit" else \
                    "{}s".format(int(timeout)) if reason == "timeout" else ""
                text, summary = _wait_ended(reason, driver.label, tasks,
                                            bg_wait_tasks, length)
                data = {"subtype": "background_wait_stopped", "reason": reason,
                        "text": text}
                if reason != "timeout" and bg_wait_seq:
                    # the pause's own row, which a console folds this one into
                    data.update(wait_seq=bg_wait_seq, summary=summary,
                                waited=round(max(0.0, time.monotonic() - bg_paused_at), 1))
                self._emit("info", data)
                self._bg_note = ""
                self._close_stdin()
                now = time.monotonic()
                if self._bg_tasks:
                    log.info("session %s: %d background task(s) still running as "
                             "the wait ends; interrupting the engine", self.id,
                             len(self._bg_tasks))
                    self._signal_if_alive(self.proc, signal.SIGINT)
                    exit_interrupted = True
                    exit_until = now + WAIT_EXIT_KILL
                else:
                    exit_until = now + WAIT_EXIT_GRACE

            async def withdraw_check(reason) -> None:
                """Take back an unanswered check: the pause it asked about is
                over, or its answer is overdue. No answer is doubt, so the
                wait itself carries on untouched."""
                nonlocal bg_check
                check, bg_check = bg_check, None
                if check is None:
                    return
                self._bg_check_id = ""
                self._bg_note = ""
                log.info("background check for session %s withdrawn: %s",
                         self.id, reason)
                payload = driver.side_question_cancel_payload(
                    session, self._driver_ctx, check["id"])
                proc = self.proc
                if isinstance(payload, dict) and proc is not None and \
                        proc.stdin is not None and not proc.stdin.is_closing():
                    try:
                        await self._write_stdin(payload)
                    except (BrokenPipeError, ConnectionError, OSError, RuntimeError):
                        pass
                self._publish_background()
                self._publish_steering_state(session)

            def check_answered(act) -> None:
                """The model's answer to a check. Only a plain STOP from a real
                answer, about the pause still going on, can end the wait; the
                engine's placeholder, a stand-in model, an explanation or a
                KEEP all leave it waiting."""
                nonlocal bg_check, bg_kept_at, bg_stop
                check = bg_check
                if check is None or str(act.get("request_id") or "") != check["id"]:
                    return      # taken back, or about a pause that has ended
                bg_check = None
                self._bg_check_id = ""
                text = str(act.get("text") or "")
                real = act.get("ok") and not act.get("synthetic") and \
                    not act.get("fallback_model") and not act.get("fallback_notice")
                verdict = _background_check_verdict(text) if real else ""
                log.info("background check for session %s: %s (%r)", self.id,
                         verdict or "unclear", (text or str(act.get("error") or ""))[:200])
                self._bg_note = ""
                if verdict == "stop" and check["pause"] == bg_pause:
                    bg_stop = {"pause": check["pause"], "tasks": check["tasks"]}
                elif verdict == "keep":
                    bg_kept_at = time.monotonic()
                    self._bg_note = "{} still needs {}".format(
                        driver.label,
                        "it" if len(check["tasks"]) == 1 else "at least one")
                self._publish_background()
                self._publish_steering_state(session)

            async def background_check() -> None:
                """While the model waits on background work after answering:
                end a wait that has lasted the background task limit; once it has
                lasted BACKGROUND_CHECK_AFTER, or at once when a prompt is
                waiting in the queue, ask the model whether the tasks are
                still needed - and ask again BACKGROUND_CHECK_AGAIN after a
                check that did not end the wait, or at once when a prompt
                joins the queue after a check asked with none waiting; take
                back an overdue question; and end the wait on a plain STOP
                about exactly the tasks still running, after any question of
                the user's own has been answered."""
                nonlocal bg_check, bg_check_after, bg_check_prompted, bg_stop
                if pending_result is None or wait_closed or \
                        self._bg_wait_since is None or self.interrupted or \
                        self._turn_stopping:
                    return
                now = time.monotonic()
                if bg_limit and now - bg_paused_at >= bg_limit:
                    await withdraw_check("the wait reached its limit")
                    await end_wait("limit")
                    return
                live = frozenset(str(row.get("id") or "") for row in self._bg_tasks)
                if bg_stop is not None:
                    if bg_stop["pause"] != bg_pause or not live or \
                            not live <= bg_stop["tasks"]:
                        bg_stop = None      # the work changed under the answer
                    elif not self._side_questions_pending():
                        bg_stop = None
                        await end_wait("not needed")
                    return
                if bg_check is not None:
                    if now - bg_check["asked_at"] >= BACKGROUND_CHECK_TIMEOUT:
                        await withdraw_check("no answer in time")
                    return
                if not live or not driver.supports_side_questions:
                    return
                prompt_waiting = self._prompt_waiting()
                if now < bg_check_after and not (prompt_waiting and not bg_check_prompted):
                    return
                async with self._stdin_lock:
                    proc = self.proc
                    if self._side_questions_pending() or proc is None or \
                            proc.stdin is None or proc.stdin.is_closing():
                        return      # after the user's own question, if at all
                    request_id = BACKGROUND_CHECK_PREFIX + uuid.uuid4().hex
                    payload = driver.side_question_payload(
                        session, self._driver_ctx,
                        _background_check_question(
                            self._bg_tasks, now - bg_paused_at, prompt_waiting,
                            None if bg_kept_at is None else now - bg_kept_at),
                        [], request_id)
                    if not isinstance(payload, dict):
                        return      # the control channel is not up yet
                    # whatever becomes of this question - KEEP, doubt, no
                    # answer, a failed write - the next one waits its turn
                    bg_check_after = now + BACKGROUND_CHECK_AGAIN
                    bg_check_prompted = prompt_waiting
                    bg_check = {"id": request_id, "pause": bg_pause,
                                "tasks": live, "asked_at": now}
                    self._bg_check_id = request_id
                    try:
                        proc.stdin.write((json.dumps(payload) + "\n").encode())
                        await proc.stdin.drain()
                    except (BrokenPipeError, ConnectionError, OSError,
                            RuntimeError) as exc:
                        log.info("background check write failed for session "
                                 "%s: %s", self.id, exc)
                        bg_check = None
                        self._bg_check_id = ""
                        return
                self._bg_note = "asking {} whether {} still needed".format(
                    driver.label, "it is" if len(live) == 1 else "they are")
                self._publish_background()
                self._publish_steering_state(session)

            while True:
                now = time.monotonic()
                if continue_until is not None and now >= continue_until:
                    # the engine never started the round for the queued
                    # steer: the held answer is the turn's result after all
                    continue_until = None
                    held_for_steer = False
                    held, pending_result = pending_result, None
                    if held is not None:
                        log.info("session %s: no round began for a queued steer "
                                 "within %gs; settling the held result",
                                 self.id, STEER_CONTINUE_GRACE)
                        settle_result(held)
                waiting_for_replies = sq_grace_until is not None or steer_grace_until is not None
                if steer_grace_until is not None:
                    if now >= steer_grace_until:
                        self._reject_unacknowledged_steers(
                            "the engine did not acknowledge steering within {:g}s "
                            "after the turn completed".format(STEERING_ACK_GRACE))
                    if not self._steers_pending():
                        steer_grace_until = None
                if sq_grace_until is not None:
                    if now >= sq_grace_until:
                        self._fail_side_questions("the turn ended before the engine answered")
                    if not self._side_questions_pending():
                        sq_grace_until = None
                if waiting_for_replies and sq_grace_until is None and steer_grace_until is None:
                    self._close_stdin()
                if wait_stop is not None and (not wait_stop["ids"] or
                                              now >= wait_stop["until"]):
                    # the engine answered every stop, or has not in time
                    if self._bg_tasks:
                        log.info("session %s: the engine kept %d background task(s) "
                                 "after its stop request", self.id, len(self._bg_tasks))
                    finish_wait(wait_stop["reason"], wait_stop["tasks"])
                if got_result and exit_until is None and self.proc is not None and \
                        self.proc.stdin is not None and self.proc.stdin.is_closing():
                    # The turn has its result and stdin is closed, so the
                    # engine should be leaving - but one still owning
                    # background tasks (an error result never waits on them)
                    # outlives EOF with them, and with no turn timeout nothing
                    # else would end it: the same exit clock as an ended wait.
                    if self._bg_tasks:
                        log.info("session %s: %d background task(s) still running "
                                 "after the result; interrupting the engine", self.id,
                                 len(self._bg_tasks))
                        self._signal_if_alive(self.proc, signal.SIGINT)
                        exit_interrupted = True
                        exit_until = now + WAIT_EXIT_KILL
                    else:
                        exit_until = now + WAIT_EXIT_GRACE
                if exit_until is not None and now >= exit_until:
                    # the turn is over, yet the engine has not left: interrupt
                    # it (it ends its own tasks on SIGINT), then kill it
                    if not exit_interrupted:
                        log.info("session %s: the engine was still running %gs after "
                                 "its turn ended; interrupting it", self.id, WAIT_EXIT_GRACE)
                        self._signal_if_alive(self.proc, signal.SIGINT)
                        exit_interrupted = True
                        exit_until = now + WAIT_EXIT_KILL
                    else:
                        log.warning("session %s: the engine ignored SIGINT after its "
                                    "turn ended; killing it", self.id)
                        self._signal_if_alive(self.proc, signal.SIGKILL)
                        exit_until = float("inf")    # nothing more to send
                if pending_result is not None and not wait_closed and \
                        not self.interrupted and bg_idle_since is not None and \
                        time.time() - bg_idle_since > BACKGROUND_WAKE_GRACE:
                    # every task ended, yet the engine never woke the model
                    await end_wait("engine did not continue")
                await background_check()
                # only the background task limit bounds a pause after the answer
                paused = pending_result is not None and not wait_closed and \
                    self._bg_wait_since is not None
                remaining = deadline - time.time()
                # an ended wait has clocks of its own (exit_until), never the turn's
                if remaining <= 0 and not paused and not wait_closed:
                    if pending_result is not None and not held_for_steer:
                        # the model woke for a finished task and worked on
                        # past the turn's limit: end it with the answer it has
                        await end_wait("timeout")
                        continue
                    self._turn_stopping = True
                    timed_out = True
                    self._publish_steering_state(session)
                    end_event = self._emit("error", {"text": f"Turn timeout after {int(timeout)}s - stopped"})
                    # SIGINT first: the engine ends the commands it runs in
                    # sessions of their own, which a SIGKILL would orphan
                    self._signal_if_alive(self.proc, signal.SIGINT)
                    break
                # a quiet wait still looks at its clocks and the queue
                read_cap = BACKGROUND_WAIT_POLL if paused or wait_closed else min(remaining, 60)
                for grace_until in (sq_grace_until, steer_grace_until, continue_until,
                                    wait_stop["until"] if wait_stop else None, exit_until):
                    if grace_until is not None:
                        read_cap = min(read_cap, max(0.001, grace_until - time.monotonic()))
                try:
                    if transport is not None:
                        actions = await asyncio.wait_for(
                            transport.read_actions(self.proc), timeout=read_cap)
                        line = actions is not None
                    else:
                        line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=read_cap)
                except asyncio.TimeoutError:
                    continue
                if not line:
                    self._turn_stopping = True
                    self._publish_steering_state(session)
                    break
                if transport is None:
                    try:
                        actions = driver.parse_line(line.decode(errors="replace").strip(), ctx)
                    except Exception as e:
                        log.exception("parse_line failed: %s", e)
                        continue
                for act in actions:
                    a = act.get("a")
                    if continue_until is not None and (
                            a in ("event", "steer_result") or
                            (a == "transient" and isinstance(act.get("msg"), dict) and
                             act["msg"].get("type") == "turn_init")):
                        # the round for the queued steer has begun
                        continue_until = None
                    if a == "event":
                        data = act["data"]
                        compaction = data.get("subtype") if act["kind"] == "info" and \
                            data.get("subtype") in ("compact_start", "compact") else ""
                        if compaction == "compact_start" and self._compaction_tool:
                            continue   # a Tools compaction's start row stands for it
                        if compaction:
                            data = dict(data, engine=session.get("engine") or "")
                        if act["kind"] == "tool_result" and data.get("images"):
                            # the pictures a tool gave the model, stored off
                            # the loop; the event names them, never carries them
                            data = dict(data)
                            stored = await workers.io.run(
                                uploads.store_tool_images, self.id, data.pop("images"))
                            if stored:
                                data["images"] = stored
                        event = self._emit(act["kind"], data)
                        pending_tools.observe(event["kind"], event["data"])
                        if compaction == "compact_start":
                            # the engine compacts on its own within this turn
                            self._compaction_seq = int(event["seq"])
                        elif compaction == "compact" and not self._compaction_tool:
                            self._compaction_seq = 0   # reported; later rows are the turn's
                    elif a == "transient":
                        msg = act["msg"]
                        if self._bg_wait_since is not None and \
                                isinstance(msg, dict) and msg.get("type") == "turn_init":
                            # the engine woke the model for a finished task:
                            # its answer continues within this same turn, whose
                            # own limit the pause did not spend
                            deadline += max(0.0, time.time() - self._bg_wait_since)
                            self._bg_wait_since = None
                            bg_idle_since = None
                            bg_stop = None
                            if wait_stop is not None:
                                # it woke while its tasks were being stopped:
                                # the turn goes on as any woken one, stdin open
                                wait_stop = None
                                wait_closed = ""
                            self._turn_result_seen = False
                            await withdraw_check("the model woke for a finished task")
                            self._bg_note = ""
                            self._publish_background()
                        self.broadcast(self._scrub_value(msg))
                    elif a == "stoppable_calls":
                        self._stoppable_calls = {
                            self._turn_calls[key][0]: task_id
                            for key, task_id in act["calls"].items()
                            if key in pending_tools.calls and key in self._turn_calls and
                            isinstance(task_id, str) and _TASK_ID_RE.fullmatch(task_id)}
                        self._publish_background()
                    elif a == "background_tasks":
                        self._set_background_tasks(act.get("tasks") or [])
                        if self._bg_wait_since is not None:
                            bg_idle_since = None if self._bg_tasks else time.time()
                    elif a == "turn_continue":
                        # The model answered, but a steer it had not read yet
                        # is queued in the engine, which runs it as another
                        # round in this process: the answer is provisional and
                        # the turn carries on, steerable and stoppable.
                        data = dict(act["data"])
                        if self.interrupted:
                            settle_result(data)
                            continue
                        pending_result = data
                        held_for_steer = True
                        continue_until = time.monotonic() + STEER_CONTINUE_GRACE
                    elif a == "turn_pause":
                        # The native turn still owns background work, and can
                        # acknowledge steering while paused. Only final
                        # completion starts the acknowledgement grace.
                        self._turn_result_seen = True
                        data = dict(act["data"])
                        if self.interrupted:
                            # a stop is not a wait: the answer stands as it is
                            settle_result(data)
                            continue
                        pending_result = data
                        # a round run for a queued steer that now waits on
                        # background work is that wait, nothing else
                        held_for_steer = False
                        continue_until = None
                        tasks = [dict(row) for row in (act.get("tasks") or [])
                                 if isinstance(row, dict)] or list(self._bg_tasks)
                        await withdraw_check("a new pause began")
                        bg_pause += 1
                        bg_paused_at = time.monotonic()
                        bg_check_after = bg_paused_at + BACKGROUND_CHECK_AFTER
                        bg_check_prompted = False
                        bg_kept_at = None
                        bg_stop = None
                        self._bg_note = ""
                        self._bg_wait_since = time.time()
                        bg_idle_since = None if tasks else time.time()
                        self._bg_tasks = tasks
                        bg_wait_tasks = [dict(row) for row in tasks]
                        bg_wait_seq = self._emit("info", {
                            "subtype": "background_wait",
                            "text": _background_wait_text(tasks),
                            "tasks": [dict(row) for row in tasks]})["seq"]
                        self._publish_background()
                        self._publish_steering_state(session)
                    elif a == "context_checkpoint":
                        nid = act.get("id")
                        ack = act.get("ack")
                        if isinstance(ack, asyncio.Future) and ack.cancelled():
                            # The transport stopped before it received the
                            # checkpoint; it was never allowed to mutate.
                            continue
                        if not tool or transport is None or context_checkpoint or \
                                not nid or nid != session.get("native_session_id") or \
                                not isinstance(ack, asyncio.Future) or ack.done():
                            raise RuntimeError("Invalid native context checkpoint")
                        db.touch_session(self.id, native_session_id="")
                        context_checkpoint = nid
                        ack.set_result(None)
                    elif a == "native_id" and not context_checkpoint:
                        nid = act.get("id") or ""
                        if nid and nid != session.get("native_session_id"):
                            session["native_session_id"] = nid
                            db.touch_session(self.id, native_session_id=nid)
                    elif a == "model":
                        self._note_effective_model(
                            session, driver, ctx, act.get("model"),
                            engine_messages.text(act.get("note")))
                    elif a == "approval":
                        # stored raw: the reply must echo the engine's own
                        # paths, so only the broadcast copy is rewritten
                        self.pending_approval = act["req"]
                        if session_tasks.record(self.id) or schedules.run_record(self.id):
                            broadcast_sessions()
                        self.broadcast({"type": "approval_request",
                                        "req": self._scrub_value(act["req"])})
                    elif a == "approval_cancel":
                        if self.pending_approval and self.pending_approval.get("request_id") == act.get("request_id"):
                            self.pending_approval = None
                            if session_tasks.record(self.id) or schedules.run_record(self.id):
                                broadcast_sessions()
                        self.broadcast({"type": "approval_resolved",
                                        "request_id": act.get("request_id", ""), "behavior": "cancelled"})
                    elif a == "stdin":
                        payload = act.get("data")
                        if isinstance(payload, dict):
                            await self._write_stdin(payload)
                    elif a == "steer_result":
                        self._handle_steer_result(act)
                    elif a == "stop_task_result":
                        self._handle_task_stop_result(act)
                        if wait_stop is not None:
                            wait_stop["ids"].discard(str(act.get("request_id") or ""))
                        if act.get("ok") and pending_result is not None and \
                                not wait_closed and self._bg_wait_since is not None and \
                                not self._bg_tasks and not self.interrupted:
                            # the person stopped the last task the answer
                            # waited on, and a stop wakes no model: the turn
                            # ends here with the answer it has (a Stop of the
                            # whole wait says so itself, as an interruption)
                            await withdraw_check("its last task was stopped")
                            await end_wait("stopped by user")
                    elif a in ("side_question_result", "side_question_progress") and \
                            str(act.get("request_id") or "").startswith(
                                BACKGROUND_CHECK_PREFIX):
                        # Puppy's own check never reaches the transcript or
                        # the user's thread of side questions
                        if a == "side_question_result":
                            check_answered(act)
                    elif a == "side_question_result":
                        self._handle_side_question_result(act)
                    elif a == "side_question_progress":
                        self._handle_side_question_progress(act)
                    elif a == "notice":
                        self.broadcast(self._scrub_value({"type": "engine_notice",
                            "engine": session["engine"], "notice": act["notice"]}))
                    elif a == "rate_limit":
                        # stamped so consoles can say how fresh the figure is;
                        # additive beside the CLI's own camelCase keys
                        info = dict(act["info"] or {})
                        info["captured_at"] = time.time()
                        db.meta_set(f"rate_limit.{session['engine']}", info)
                        self.broadcast(self._scrub_value({"type": "rate_limit", "engine": session["engine"],
                            "info": info, "notice": act.get("notice")}))
                    elif a == "result":
                        self._turn_result_seen = True
                        reported_usage = dict(act["data"])
                        reported_usage.update(await driver.final_usage(ctx))
                        if self.interrupted and act["data"].get("stop_reason") in \
                                ("cancelled", "canceled"):
                            # A persistent JSONL service still needs EOF before
                            # it exits. Preserve the existing interrupted
                            # transcript path while releasing that service.
                            if driver.uses_stdin_stream:
                                self._close_stdin()
                            continue
                        self._bg_wait_since = None
                        pending_result = None
                        held_for_steer = False
                        continue_until = None
                        settle_result(reported_usage)

                self._publish_steering_state(session)

                if self.interrupted and not self._interrupt_protocol_sent:
                    try:
                        await self._send_protocol_interrupt(driver, session)
                    except Exception as e:
                        log.warning("deferred interrupt payload failed for session %s: %s",
                                    self.id, e)

            try:
                await asyncio.wait_for(self.proc.wait(), timeout=8 if timed_out else 20)
            except asyncio.TimeoutError:
                # SIGINT before SIGKILL: the engine ends the commands it runs
                # in sessions of their own, which a SIGKILL would orphan
                self._signal_if_alive(self.proc, signal.SIGINT)
                try:
                    await asyncio.wait_for(self.proc.wait(), timeout=WAIT_EXIT_KILL)
                except asyncio.TimeoutError:
                    self._signal_if_alive(self.proc, signal.SIGKILL)
                    await self.proc.wait()
            stderr_task.cancel()

            if wait_stop is not None:
                # the engine left before it answered every stop: the wait's
                # end is still written, once
                finish_wait(wait_stop["reason"], wait_stop["tasks"])
            if not got_result and pending_result is not None:
                # The model had answered; only its background tasks kept the
                # engine alive, and the engine has now left. That answer is
                # the turn's result.
                if self.interrupted and wait_closed:
                    pass    # the wait's end is written already
                elif self.interrupted and self._bg_wait_since is not None:
                    # the person's Stop ended a wait: one more ending of the
                    # pause's own row, which a console folds it into
                    data = {"subtype": "interrupted",
                            "text": "Stopped waiting for background tasks; Stop ended them"}
                    if bg_wait_seq:
                        data.update(wait_seq=bg_wait_seq, summary="Stopped by user",
                                    waited=round(max(0.0, time.monotonic() - bg_paused_at), 1))
                    self._emit("info", data)
                elif self.interrupted:
                    self._emit("info", {"subtype": "interrupted",
                                        "text": "Turn interrupted by user"})
                elif held_for_steer:
                    if not timed_out:
                        tail = self.stderr_tail.strip()[-1500:]
                        self._emit("error", {
                            "text": "Engine exited before it finished acting on the "
                                    "steering message"
                                    + (f" (exit {self.proc.returncode})" if self.proc.returncode else "")
                                    + (f"\n{tail}" if tail else "")})
                elif not wait_closed:
                    tail = self.stderr_tail.strip()[-1500:]
                    self._emit("error", {
                        "text": "Engine exited while waiting for background tasks"
                                + (f" (exit {self.proc.returncode})" if self.proc.returncode else "")
                                + (f"\n{tail}" if tail else "")})
                settle_result(pending_result)
            if not got_result:
                if self.interrupted:
                    end_event = self._emit("info", {"subtype": "interrupted", "text": "Turn interrupted by user"})
                elif not timed_out:
                    # (a timeout has said so already: its exit is no news)
                    tail = self.stderr_tail.strip()[-1500:]
                    if driver_base.looks_like_auth_failure(tail):
                        driver_base.note_auth_failure(session["engine"], tail[-400:])
                    end_event = self._emit("error", {
                        "text": "Engine exited without a result"
                                + (f" (exit {self.proc.returncode})" if self.proc.returncode else "")
                                + (f"\n{tail}" if tail else "")})
        except Exception as e:
            log.exception("turn failed for session %s", self.id)
            try:
                end_event = self._emit("error", {"text": f"Internal error: {e}"})
            except Exception:
                pass
        finally:
            if transport is not None:
                try:
                    await transport.close()
                except Exception:
                    log.exception("engine transport cleanup failed for session %s", self.id)
            # Exceptions/cancellation can bypass the normal process wait.
            # Retain ownership until the engine exits instead of dropping its
            # handle while its children still own tools and native locks.
            if self.proc is not None and self.proc.returncode is None:
                self._signal_if_alive(self.proc, signal.SIGINT)
                try:
                    await asyncio.wait_for(self.proc.wait(), timeout=8)
                except asyncio.TimeoutError:
                    self._signal_if_alive(self.proc, signal.SIGKILL)
                    await self.proc.wait()
            if stderr_task is not None:
                stderr_task.cancel()
            if engine_ran and not got_result:
                # Stop, timeout and EOF keep their usual transcript endings.
                # Completed model requests still belong in the ledger.
                try:
                    usage = reported_usage if reported_usage is not None else await driver.final_usage(ctx)
                    if usage.get("usage"):
                        if end_event is None:
                            end_event = self._emit("info", {"subtype": "interrupted", "text": "Turn interrupted"})
                        token_usage.record_turn(session, end_event, usage)
                except Exception:
                    log.warning("could not account for unfinished session %s", self.id, exc_info=True)
            # This attempt has stopped reading the engine. Persist the missing
            # outcomes before turn_done or a queued/retried turn can start;
            # background pauses and protocol grace periods never reach here.
            try:
                for data in pending_tools.results(tool_calls.TURN_ENDED):
                    self._emit("tool_result", data)
            except Exception:
                # A storage failure must not skip engine/queue cleanup. The
                # durable unmatched calls are recovered at the next startup.
                log.exception("could not close tool calls for session %s", self.id)
            if context_checkpoint:
                # The old native session may already contain a bad summary.
                # Do not run queued prompts into it or silently spend them on
                # a fresh context. No new persisted format is needed: empty
                # native ids and held work already survive a restart.
                self._park_queue()
                self._emit("info", {
                    "subtype": "context_reset",
                    "text": "Compaction could not be verified. Queued work is held; "
                            "the next prompt will start fresh engine context from "
                            "Puppy's transcript.",
                })
            # the compaction's last report is written; nothing later is its
            self._compaction_seq = 0
            self._compaction_tool = False
            self._reject_unacknowledged_steers(
                "the active turn stopped before the engine acknowledged steering")
            self._active_prompt_text = ""
            if engine_ran and not tool:
                # the pending rollback rode along on this prompt's resume (or
                # the engine refused it); either way it is spent
                driver_base.undo_state_clear(self.id)
            if not user_event_persisted:
                self._discard_abandoned_uploads([text])
            ended_turn_id = self._active_turn_id
            self._active_turn_id = ""
            self._browser_activity_announced = set()
            self._terminal_activity_announced = set()
            self._vnc_activity_announced = set()
            if self.pending_approval is not None:
                rid = self.pending_approval.get("request_id", "")
                self.pending_approval = None
                self.broadcast({"type": "approval_resolved", "request_id": rid, "behavior": "cancelled"})
            self.proc = None
            self._proc_ready = False
            self._driver_ctx = None
            self._turn_driver = None
            self._stop_task_effort_looks()
            self._interrupt_protocol_sent = False
            self._turn_result_seen = True
            self._turn_stopping = True
            self._fail_side_questions("the turn ended before the engine answered")
            self._fail_task_stops("the turn ended before the engine answered")
            self._bg_wait_since = None
            self._bg_tasks = []
            self._stoppable_calls = {}
            self._bg_check_id = ""
            self._bg_note = ""
            # The engine no longer owns tasks. Clear the live indicator now:
            # post-turn workspace/spawn cleanup can delay turn_done.
            self._publish_background()
            self.stderr_tail = ""
            self._publish_steering_state(session)
            # A failed turn is fresh evidence about the engine (auth revoked,
            # binary broken): drop its cached probe so the next status poll
            # re-reads the truth instead of serving up to five stale minutes.
            if self._block_status == "error" and not self.interrupted:
                try:
                    driver_base.invalidate_status(session["engine"])
                except Exception:
                    pass
            if ended_turn_id:
                session_links.end_turn(self.id, ended_turn_id)
                # Everything this turn spawned dies with it - here, before the
                # post-turn sync or the next queued prompt can touch the same
                # working directory, not on the sweeper's next pass.
                try:
                    from puppy import spawn_exec
                    await spawn_exec.end_turn(self.id, ended_turn_id)
                except Exception:
                    log.exception("spawned-agent cleanup failed for session %s",
                                  self.id)
            if descriptor is not None and engine_ran:
                # the turn is not over until the authoritative project holds
                # this turn's files; an unserviced barrier leaves the durable
                # dirty flag set and the controller retries while idle
                try:
                    grant = await self._workspace_barrier("post")
                    if grant.get("ok"):
                        if grant.get("clean"):
                            db.touch_session(self.id, ws_dirty=0)
                        if grant.get("conflicts"):
                            self._emit("info", {
                                "subtype": "workspace_conflicts",
                                "text": "{} path(s) changed on both sides "
                                        "during this turn; both versions are "
                                        "preserved - resolve them from the "
                                        "workspace chip.".format(
                                            grant["conflicts"])})
                    else:
                        self._emit("info", {
                            "subtype": "workspace_sync_pending",
                            "text": "Workspace sync did not complete: {}. This "
                                    "backend keeps the changes and Puppy retries "
                                    "automatically.".format(
                                        grant.get("error") or "unknown error")})
                except Exception:
                    log.exception("post-turn workspace barrier failed for "
                                  "session %s", self.id)
            if engine_ran and not tool:
                # The prompt may have edited, committed or pushed in the
                # project: its Git mark is looked at again now rather than
                # at the node's next pass. A task's prompt is left out there -
                # its copy is a repository of its own.
                session_git.turn_finished(session)
            block_started = self.active_since
            queue_waiting = self._queue_reorder is not None and bool(self.queue)
            retry_item = None
            if retry_delay is not None and not self.interrupted and not _draining:
                # a fresh start is not one of the transient attempts: it keeps
                # the prompt's count and starts without a back-off
                retry_item = {"kind": "retry", "fields": {
                    "text": text, "attempt": attempt if fresh_retry else attempt + 1,
                    "delay": retry_delay, "user_seq": user_seq,
                    **({"fresh": True} if fresh_retry else {})}}
            if retry_item is None and not tool:
                from puppy import session_actions
                session_actions.turn_finished(self.id, text,
                    "interrupted" if self.interrupted else self._block_status, user_seq)
                session_tasks.finished(self.id,
                    "interrupted" if self.interrupted else self._block_status, user_seq)
            if retry_item is not None:
                # the same prompt again after its back-off, ahead of the queue
                nxt = retry_item
                continued = True
                completion_status = ""
                queue_waiting = False
            elif queue_waiting:
                # The acknowledged drag owns the transition. Mark the engine
                # idle without ending the activity block; its drop/cancel path
                # either starts the chosen next prompt or commits completion.
                nxt = None
                continued = False
                completion_status = ""
                self.status = "idle"
                self._queue_waiting_completion = (
                    block_started, self.interrupted, self._block_status)
                try:
                    db.touch_session(self.id, status="idle")
                except Exception:
                    pass
            else:
                nxt = self._take_next_turn()
                continued = nxt is not None
                completion_status = "" if continued else \
                    self._finish_activity_block(
                        block_started, self.interrupted, self._block_status)
            self.broadcast({"type": "turn_done", "continued": continued,
                            "queue_waiting": queue_waiting,
                            "completion_status": completion_status})
            if continued:
                self._broadcast_queue()
                self._start_turn(nxt)
            else:
                broadcast_sessions()
                # an idle task may now apply when done, and an idle Main
                # may now take a finished one
                session_tasks.wake_auto()

    async def _pump_stderr(self, proc) -> None:
        try:
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    break
                self.stderr_tail = (self.stderr_tail + chunk.decode(errors="replace"))[-4000:]
        except (asyncio.CancelledError, Exception):
            pass


_draining = False


def begin_shutdown() -> None:
    """Synchronously stop a finishing turn from consuming queued work."""
    global _draining
    _draining = True


async def shutdown() -> None:
    begin_shutdown()
    # Restarts are often triggered by an agent running INSIDE puppy (the user
    # drives puppy development through puppy). Give in-flight turns a grace
    # window to finish instead of SIGKILLing them mid-answer; the host service's
    # stop timeout must stay above this.
    grace = float(config.get("sessions.shutdown_grace", 60))
    deadline = time.time() + grace
    running = [h.id for h in _hubs.values() if h.status == "running"]
    if running:
        log.info("shutdown: waiting up to %.0fs for running turn(s) in session(s) %s",
                 grace, running)
    while time.time() < deadline and any(h.status == "running" for h in _hubs.values()):
        await asyncio.sleep(0.5)
    # together: an engine that waits for a drive, past any signal, is not
    # waited for by the others
    for outcome in await asyncio.gather(*(h.kill() for h in list(_hubs.values())),
                                        return_exceptions=True):
        if isinstance(outcome, Exception):
            log.error("stopping a turn failed", exc_info=outcome)
    # Spawned delegates go with their turns: local ones are killed and relayed
    # ones told to stop while the controller's backend channels are still open
    # (both runtimes close those only after this returns).
    try:
        from puppy import spawn_exec
        await spawn_exec.manager().shutdown()
    except Exception:
        log.exception("spawned-agent shutdown failed")
