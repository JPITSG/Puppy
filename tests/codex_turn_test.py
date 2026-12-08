#!/usr/bin/env python3
"""The Codex driver's turn-start grace over the CLI's own retries.

The notification bodies below are the ones codex-cli 0.154.0 really sends
while its response stream falls back from WebSockets to HTTPS. No engine runs,
no network, no quota.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import time

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from tests.scratch import private_root

ROOT = private_root("codex-turn-")
os.environ["PUPPY_DATA"] = str(ROOT / "data")
os.environ["CODEX_HOME"] = str(ROOT / "codex")

from puppy.drivers.codex import START_GRACE_SECONDS, CodexDriver  # noqa: E402

THREAD = "01a089cc-bbe5-7e30-a708-c8e0f7f6c8bf"
TURN = "01a089cf-2942-7780-88ff-f4c219038af2"

# One real "the stream dropped, I am trying again myself" notification.
RETRY = {"method": "error", "params": {
    "error": {
        "message": "Reconnecting... 2/5",
        "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": 503}},
        "additionalDetails": "unexpected status 503 Service Unavailable: "
                             "upstream connect error or disconnect/reset before "
                             "headers. reset reason: connection termination, url: "
                             "wss://chatgpt.com/backend-api/codex/responses",
        "misalignment": None,
    },
    "willRetry": True, "threadId": THREAD, "turnId": TURN,
}, "emittedAtMs": 1789018451437}

# The same channel when nothing more will be tried.
FATAL = {"method": "error", "params": {
    "error": {"message": "You've hit your usage limit."},
    "threadId": THREAD, "turnId": TURN,
}}


def turn_context(driver, age=0.0):
    """One turn's live context, optionally started `age` seconds ago."""
    session = {"id": 1, "engine": "codex", "cwd": str(ROOT), "model": "",
               "effort": "", "permission_mode": "read-only",
               "native_session_id": THREAD}
    ctx = driver.turn_context(session, False, "hello", "pinned-1")
    ctx.update(thread_id=THREAD, turn_id=TURN, phase="running")
    if age:
        ctx["started_at"] = ctx["started_at"] - age
    return ctx


def status_of(actions):
    assert len(actions) == 1, actions
    action = actions[0]
    assert action["a"] == "transient", action
    assert action["msg"]["type"] == "status", action
    return action["msg"]["text"]


def live_usage(driver):
    ctx = turn_context(driver)

    def update(thread, turn, last, total=None):
        body = {"last": last}
        if total is not None:
            body["total"] = total
        driver.parse_line(json.dumps({"method": "thread/tokenUsage/updated", "params": {
            "threadId": thread, "turnId": turn, "tokenUsage": body}}), ctx)

    before = {"inputTokens": 1000, "outputTokens": 80}
    ctx.update(phase="turn", turn_id="")
    update(THREAD, "previous", {"inputTokens": 60}, before)
    ctx.update(phase="running", turn_id=TURN)
    update(THREAD, TURN, {"inputTokens": 60}, before)  # restored snapshot
    update("other-thread", TURN, before, before)
    update(THREAD, "other-turn", before, before)
    assert not any(ctx["usage"].values())
    last = {"inputTokens": 40, "cachedInputTokens": 18, "cacheWriteInputTokens": 8,
            "outputTokens": 5, "reasoningOutputTokens": 2}
    total = {"inputTokens": 1040, "cachedInputTokens": 218, "cacheWriteInputTokens": 108,
             "outputTokens": 85, "reasoningOutputTokens": 32}
    # Subset counters missing from the replay first appear here.
    update(THREAD, TURN, last, total)
    update(THREAD, TURN, last, total)
    update(THREAD, TURN, last)  # an older server's last-only snapshot
    total = {k: v + last[k] for k, v in total.items()}
    update(THREAD, TURN, last, total)
    assert ctx["usage"] == {"input_tokens": 80, "cached_input_tokens": 36,
                            "cache_write_input_tokens": 16, "output_tokens": 10,
                            "reasoning_output_tokens": 4}
    # A reset cannot erase usage already reported in this turn. An estimate
    # after compaction changes the context display alone.
    update(THREAD, TURN, last, last)
    update(THREAD, TURN, {"totalTokens": 600}, last)
    assert ctx["context_used"] == 600
    assert ctx["usage"]["input_tokens"] == 120
    assert ctx["usage"]["cache_write_input_tokens"] == 24


def checks():
    driver = CodexDriver()
    live_usage(driver)

    # The runner builds the context immediately before spawning the process,
    # so the stamp dates the turn itself.
    fresh = turn_context(driver)
    assert isinstance(fresh["started_at"], float)
    assert abs(time.monotonic() - fresh["started_at"]) < 5

    # Inside the window the countdown never reaches the person who pressed
    # Send: they keep reading the word the console already showed.
    text = status_of(driver.parse_line(json.dumps(RETRY), fresh))
    assert text == "Starting…", text
    assert "Reconnecting" not in text, text
    # Masking is a status choice only - nothing is dropped from the record and
    # the turn is not treated as failing.
    assert not fresh.get("last_error")

    # A retry still going on after the window is worth reading, exactly as the
    # engine worded it.
    for age in (START_GRACE_SECONDS, START_GRACE_SECONDS + 30):
        late = turn_context(driver, age=age)
        assert status_of(driver.parse_line(json.dumps(RETRY), late)) == \
            "Retrying: Reconnecting... 2/5"

    # A context with no stamp (a caller that builds its own) is not in the
    # window: the engine's wording is the safe answer.
    unstamped = turn_context(driver)
    unstamped.pop("started_at")
    assert status_of(driver.parse_line(json.dumps(RETRY), unstamped)) == \
        "Retrying: Reconnecting... 2/5"

    # A failure the CLI will not retry is still an error row, inside the
    # window as much as outside it.
    for ctx in (turn_context(driver), turn_context(driver, age=START_GRACE_SECONDS + 1)):
        actions = driver.parse_line(json.dumps(FATAL), ctx)
        assert actions == [{"a": "event", "kind": "error", "data": {
            "text": "You've hit your usage limit."}}], actions
        assert ctx["last_error"] == "You've hit your usage limit."

    print("PASS: Codex live usage across resume, repeats and counter resets; "
          "turn-start grace masks the CLI's own retries and keeps real failures")


try:
    checks()
finally:
    shutil.rmtree(ROOT, ignore_errors=True)
