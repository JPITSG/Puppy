"""Account-bound quota observations, never credentials.

Drivers establish the account and exact bucket; the console joins matching
observations across nodes. Old persisted rate_limit rows have no account
provenance and must never be assigned to the currently signed-in account.

The latest observation lives in memory only. What the last days read is kept
per account and bucket in one exact-shape meta record,
``quota_history.<provider>.<bucket>.<account>``::

    {"format": 1, "runs": [[first_at, last_at, used_percent, resets_at], ...]}

A run is a stretch that read the same whole percent: its first and last
reading in Unix seconds, and the reset time that came with them (null when
none did). Only account keys name a record, so a login without a proven
identity keeps none. Records are validated at startup and on a snapshot
restore and never repaired; ones nobody has added to for longer than the kept
days are deleted at startup.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time

log = logging.getLogger("puppy.quota")

HISTORY_PREFIX = "quota_history."
HISTORY_FORMAT = 1
WINDOW_MINUTES = 10080
WINDOW = WINDOW_MINUTES * 60
# The console draws seven calendar days, the oldest up to seven days back.
HISTORY_KEEP = 8 * 86400
MAX_RUNS = 512
# A stretch that goes on reading the same percent is stored this often.
HISTORY_FLUSH = 900
# Turns running side by side report the shared figure a moment apart, so it can
# seem to step back a point or two; more than that is the allowance changing.
JITTER = 2
RESET_WOBBLE = 3600
_HISTORY_KEY = re.compile(
    re.escape(HISTORY_PREFIX) + r"[a-z0-9-]{1,80}\.[a-z0-9_-]{1,120}\.[a-f0-9]{64}")


def read_object(path):
    """Bounded private metadata read. Never log the contents or parse errors."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return {}
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def account_key(provider, *identifiers):
    if not identifiers or any(not isinstance(value, str) or not value.strip()
                              or len(value) > 512 for value in identifiers):
        return None
    # Stable non-secret IDs, not email, model names, or rotating token bytes.
    return hashlib.sha256(json.dumps(
        ["puppy-quota-v1", provider, *identifiers],
        separators=(",", ":")).encode()).hexdigest()


def finite(value):
    try:
        return isinstance(value, (float, int)) and not isinstance(value, bool) and \
            math.isfinite(value)
    except OverflowError:
        return False


def weekly_sample(used, resets, observed_at=None):
    if not finite(used) or used < 0:
        return None
    return {"used_percent": float(used),
            "resets_at": resets if finite(resets) and resets > 0 else None,
            "observed_at": time.time() if observed_at is None else observed_at}


class ShapeError(ValueError):
    """A persisted record is not the current shape; it is refused, not repaired."""


def _whole(value) -> bool:
    return type(value) is int and value > 0


def _parse_history(key, raw) -> list:
    """One record's runs, exactly as stored, or ShapeError."""
    def refuse(name):
        raise ValueError("invalid JSON constant {}".format(name))
    try:
        value = json.loads(raw, parse_constant=refuse)
    except (TypeError, ValueError):
        value = None
    runs = value.get("runs") if isinstance(value, dict) else None
    good = _HISTORY_KEY.fullmatch(key) and isinstance(runs, list) and \
        set(value) == {"format", "runs"} and type(value["format"]) is int and \
        value["format"] == HISTORY_FORMAT and 0 < len(runs) <= MAX_RUNS
    previous = 0
    for run in runs if good else ():
        good = isinstance(run, list) and len(run) == 4 and _whole(run[0]) and \
            _whole(run[1]) and previous <= run[0] <= run[1] and \
            type(run[2]) is int and 0 <= run[2] <= 100 and \
            (run[3] is None or _whole(run[3]))
        if not good:
            break
        previous = run[1]
    if not good:
        raise ShapeError("weekly allowance history has an unsupported persisted shape")
    return runs


def validate_persisted(connection) -> list:
    """Reject a malformed record before startup or a restore, never repair it.

    Returns each record's key with its newest reading's time.
    """
    return [(str(key), _parse_history(str(key), raw)[-1][1]) for key, raw in
            connection.execute("SELECT key,value FROM meta WHERE key GLOB ?",
                               (HISTORY_PREFIX + "*",)).fetchall()]


def register(app) -> None:
    async def check(_app):
        from puppy import db
        stale = [key for key, at in validate_persisted(db.connect())
                 if at < time.time() - HISTORY_KEEP]
        if stale:
            db.meta_apply(delete_keys=stale)
    app.on_startup.append(check)


class History:
    """What one account's bucket read over the last days, kept by this node."""

    def __init__(self, provider, bucket, identity):
        from puppy import db   # the engines' bridges use this module without storage
        self.key = "{}{}.{}.{}".format(HISTORY_PREFIX, provider, bucket, identity)
        row = db.query_one("SELECT value FROM meta WHERE key=?", (self.key,))
        self.runs = _parse_history(self.key, row["value"]) if row else []
        self.stored_at = self.runs[-1][1] if self.runs else 0

    def add(self, sample):
        """Take in one observation; whole percents and seconds are enough."""
        at = int(sample["observed_at"])
        used = int(min(100, max(0, round(sample["used_percent"]))))
        resets = sample["resets_at"]
        resets = int(resets) if resets and int(resets) > 0 else None
        # A clock put back leaves readings from a future that no longer counts.
        while self.runs and self.runs[-1][0] > at + 3600:
            self.runs.pop()
        last = self.runs[-1] if self.runs else None
        if at <= 0 or (last and at <= last[1]):
            return
        # A new week started since: the announced reset is another one, not the
        # same one named a few seconds apart.
        renewed = last and resets and resets - WINDOW > last[1] and \
            (last[3] is None or resets - last[3] > RESET_WOBBLE)
        # An untouched allowance's reset time moves along with the clock.
        if last and (last[2] == used == 0 or
                     not renewed and 0 <= last[2] - used <= JITTER):
            last[1] = at
            fresh = False
        else:
            self.runs.append([at, at, used, resets])
            fresh = True
        while len(self.runs) > MAX_RUNS or self.runs[0][1] < at - HISTORY_KEEP:
            self.runs.pop(0)
        if fresh or at - self.stored_at >= HISTORY_FLUSH:
            self.stored_at = at
            from puppy import db
            db.meta_set(self.key, {"format": HISTORY_FORMAT, "runs": self.runs})


class Monitor:
    """One exact displayed bucket: its latest reading, cleared on account
    changes and restarts, and the account's stored history."""

    def __init__(self, provider, bucket):
        self.provider = provider
        self.bucket = bucket
        self.identity = None
        self.sample = None
        self.history = None

    def bind(self, identity):
        if identity != self.identity:
            self.identity, self.sample = identity, None
            self.history = History(self.provider, self.bucket, identity) if identity else None

    def observe(self, identity, turn_identity, sample):
        self.bind(identity)
        # An old process must not relabel its quota after a login switch.
        if turn_identity != identity or sample is None:
            return
        if self.sample and sample["observed_at"] <= self.sample["observed_at"]:
            return
        self.sample = dict(sample)
        if self.history:
            try:
                self.history.add(sample)
            except Exception:
                # The reading itself still counts; only its trace is lost.
                log.exception("weekly allowance history not stored")
        from puppy import state_stream
        state_stream.wake("engines")

    def payload(self, identity):
        self.bind(identity)
        sample = self.sample
        if sample and sample["resets_at"] and sample["resets_at"] <= time.time():
            sample = None
        return {"version": 1, "provider": self.provider, "account": identity,
                "bucket": self.bucket, "window_minutes": WINDOW_MINUTES,
                "sample": dict(sample) if sample else None,
                "history": [list(run) for run in self.history.runs] if self.history else []}
