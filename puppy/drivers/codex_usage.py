"""Provider usage from Codex's local rollout. A token_usage_record belongs to
one response and carries an independent cumulative total for its native turn.
The app-server's context-window notifications can omit compaction responses.
"""
import datetime
import json
import os
import sqlite3
import stat
import time
from pathlib import Path


FIELDS = {"input_tokens": "inputTokens", "output_tokens": "outputTokens",
          "cached_input_tokens": "cachedInputTokens",
          "cache_write_input_tokens": "cacheWriteInputTokens",
          "reasoning_output_tokens": "reasoningOutputTokens"}
# A slow or unusually large native history must not hold up the engine's
# verdict. Keep the latest full turn total even if its model split takes longer.
READ_SECONDS = 4


def _counts(value):
    """Only complete, internally consistent provider counts override the wire."""
    if not isinstance(value, dict):
        return None
    counts = {key: value.get(key, 0) for key in FIELDS}
    if not all(type(n) is int and 0 <= n < 2**63 for n in counts.values()):
        return None
    total = value.get("total_tokens")
    if "input_tokens" not in value or "output_tokens" not in value or type(total) is not int:
        return None
    cached = counts["cached_input_tokens"] + counts["cache_write_input_tokens"]
    if (counts["input_tokens"] + counts["output_tokens"] != total
            or cached > counts["input_tokens"]
            or counts["reasoning_output_tokens"] > counts["output_tokens"]):
        return None
    return counts


def _add(target, counts):
    for key, amount in counts.items():
        target[key] = target.get(key, 0) + amount


def _metadata_lines(stream, deadline):
    """Read backwards to the turn boundary. Skip oversized lines (images,
    tool output) without ever holding one in memory, and ignore a torn tail."""
    block_size = 64 * 1024
    pos = stream.seek(0, os.SEEK_END)
    suffix = None  # the bytes after the last newline are not a complete record
    while pos and time.monotonic() < deadline:
        size = min(pos, block_size)
        pos -= size
        stream.seek(pos)
        parts = stream.read(size).split(b"\n")
        for part in reversed(parts[1:]):
            if suffix is not None and len(part) + len(suffix) <= block_size:
                yield part + suffix
            suffix = b""
        if suffix is not None:
            suffix = parts[0] + suffix if len(parts[0]) + len(suffix) <= block_size else None
    if not pos and suffix:
        yield suffix


def _turns(path, directory, thread_id, root_turn, started, deadline, *, child=False):
    """Latest totals and, where fully covered, a model breakdown for each
    matching turn. Forked histories may contain the parent's receipts."""
    turns = {}
    path = os.path.realpath(path)
    if os.path.commonpath((directory, path)) != directory or \
            not os.path.basename(path).endswith("-" + thread_id + ".jsonl"):
        return turns
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return turns
        for line in _metadata_lines(stream, deadline):
            if b'"token_usage_record"' not in line and b'"task_started"' not in line:
                continue
            try:
                ev = json.loads(line)
            except (ValueError, RecursionError):
                continue
            data = ev.get("payload") if isinstance(ev, dict) else None
            if not isinstance(data, dict):
                continue
            turn_id = data.get("turn_id")
            if ev.get("type") == "event_msg" and data.get("type") == "task_started":
                if not child:
                    break
                # A child can answer several turns on the parent's behalf.
                # Stop at work predating the parent, including on an old
                # descendant which did nothing for this turn.
                stamp = ev.get("timestamp")
                if isinstance(stamp, str):
                    try:
                        at = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                        if at.timestamp() < started - 1:
                            break
                    except (ValueError, OverflowError, OSError):
                        pass
                continue
            if ev.get("type") != "token_usage_record" or data.get("thread_id") != thread_id or \
                    not isinstance(turn_id, str) or not turn_id:
                continue
            if (data.get("root_turn_id") if child else turn_id) != root_turn:
                continue
            running_total = _counts(data.get("turn_token_usage"))
            if turn_id not in turns:
                turns[turn_id] = (running_total, {}, set())
            total, models, responses = turns[turn_id]
            usage = _counts(data.get("usage"))
            response = data.get("response_id")
            model = data.get("model")
            if total and usage and isinstance(response, str) and response and \
                    response not in responses and isinstance(model, str) and model.strip():
                responses.add(response)
                _add(models.setdefault(model.strip()[:200], {}), usage)
            if not child and (not model or usage == running_total):
                # No per-model split is possible, or this is the first
                # receipt in the turn. Its final cumulative total is known.
                break
    return turns


def _child_rollouts(home, thread_id, started):
    """The CLI's optional local index locates recently active descendants.
    Only their receipts naming our root turn can contribute any tokens."""
    index = Path(os.environ.get("CODEX_SQLITE_HOME") or home) / "state_5.sqlite"
    connection = sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2)
    try:
        return connection.execute(
            "WITH RECURSIVE family(id) AS (VALUES(?) UNION SELECT child_thread_id "
            "FROM thread_spawn_edges JOIN family ON parent_thread_id=family.id) "
            "SELECT threads.id,rollout_path FROM threads JOIN family ON threads.id=family.id "
            "WHERE threads.id!=? AND updated_at>=?", (thread_id, thread_id, int(started))).fetchall()
    finally:
        connection.close()


def final_usage(ctx, home):
    """Count the parent and explicitly attributed native subagent turns.
    Missing receipts on older CLIs leave the parent's live count in place."""
    thread, turn = ctx["thread_id"], ctx["turn_id"]
    directory = os.path.realpath(os.path.join(home, "sessions"))
    deadline = time.monotonic() + READ_SECONDS
    paths = {thread: ctx.get("rollout_path")}
    try:
        paths.update(_child_rollouts(home, thread, ctx["started_wall"]))
    except (sqlite3.Error, OSError):
        pass
    paths.update(ctx.get("child_rollouts") or {})
    combined, by_model = {}, {}
    for owner, path in paths.items():
        child = owner != thread
        turns = {}
        if isinstance(path, str) and path:
            try:
                turns = _turns(path, directory, owner, turn, ctx["started_wall"], deadline, child=child)
            except (OSError, ValueError):
                pass
        fallback_model = "" if child else (ctx.get("served_model") or ctx.get("model") or "").strip()[:200]
        if not child and (turn not in turns or turns[turn][0] is None):
            turns[turn] = (ctx.get("usage"), {}, set())
        for total, models, _ in turns.values():
            if not total:
                continue
            _add(combined, total)
            covered = {}
            for amounts in models.values():
                _add(covered, amounts)
            if covered != total:
                models = {fallback_model: total}
            for model, amounts in models.items():
                _add(by_model.setdefault(model, {}), amounts)
    if not combined:
        return {}
    result = {"usage": combined}
    if any(by_model):
        result["model_usage"] = by_model
    return result
