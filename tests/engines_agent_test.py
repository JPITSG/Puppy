#!/usr/bin/env python3
"""Read-only engine inspection over the real stdio, turn socket and relay.
Invented node snapshots only. No engine, external connection or quota."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import time
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

BASE = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(BASE), str(BASE / "backend")]
from tests.scratch import private_root

ROOT = private_root("engines-")
os.environ["PUPPY_DATA"] = str(ROOT / "data")
from puppy import (backends, config, db, engine_status, engines_agent, protocol, runner,
                   session_agent, session_links as links)
from puppy.web import build_app
from puppy_backend.app import build_app as backend_app

NOW = time.time()
OWNER = "a" * 64
OTHER = "b" * 64
FLOOR = {"minimum_remaining_percent": 50}
CAPS = list(protocol.execution_capabilities())
STATUS = "engines.status"
LIST = "engines.list_engines"


def engine(used=25, age=10, account=OWNER, **kwargs):
    monitor = {"version": 1, "provider": "service", "account": account, "bucket": "all",
               "window_minutes": 10080, "sample": {
                   "used_percent": used, "observed_at": NOW - age, "resets_at": NOW + 600}}
    value = {"key": "alpha", "label": "Alpha Code", "installed": True, "auth": "ok",
             "availability_only": False, "detail": "private-login", "version": "alpha v1.2.3",
             "version_checked_at": NOW - 120, "latest_version": "1.2.4", "update_available": True,
             "upgrade_state": "idle", "upgrade_result": "private-log", "usage_monitor": monitor,
             "quota": {"weekly_used_percent": 99}, "rate_limit": {"private": "do not send"}}
    return dict(value, **kwargs)


def publish(bid, *rows, runtime="epoch"):
    event = {"type": "engines", "engines": list(rows)}
    if bid:
        backends._publish_remote_state(bid, dict(event, runtime_id=runtime))
        backends._publish_remote_stream(bid, True, runtime)
    else:
        runner.publish_state(event)


def peer(name, caps=CAPS):
    bid = db.execute("INSERT INTO backends(name,url,token,capabilities,created_at) VALUES(?,?,?,?,?)",
                     (name, "https://peer.invalid", "private-token", json.dumps(caps), NOW))
    backends._mark_backend_online(bid)
    return bid


def inspect(method=STATUS, **args):
    return engine_status.inspect(method, args, 0, "alpha")


def refused(call, text):
    try:
        call()
    except links.SessionLinkError as exc:
        assert text in str(exc), exc
    else:
        raise AssertionError("expected " + text)


def samples():
    publish(0, engine())
    status = inspect(**FLOOR)
    assert status["weekly"]["remaining_percent"] == 75
    assert status["comparison"] == "above" and status["weekly"]["age_seconds"] == 10
    assert status["version"] == "1.2.3" and status["update_available"] is True
    assert status["auth"] == "ok" and status["ready"] is True
    for bad in (True, -1, 101, "50", None, float("nan"), float("inf")):
        refused(lambda: inspect(minimum_remaining_percent=bad), "percent")
    for args in ({"node": 0}, {"engine": " "}, {"refresh": True}, {"node": "z"*257}):
        refused(lambda: inspect(**args), "invalid")
    refused(lambda: inspect(LIST, **FLOOR), "invalid")
    refused(lambda: inspect("engines.upgrade"), "unknown")
    refused(lambda: inspect(engine="beta"), "unknown")
    refused(lambda: inspect(node="elsewhere"), "unknown")

    for args, auth, ready in [
            ({"installed": False}, "unknown", False),
            ({"installed": "yes"}, "unknown", None),
            ({"auth": "expired"}, "expired", False),
            ({"auth": "missing"}, "missing", False),
            ({"auth": "unexpected"}, "unknown", None),
            ({"availability_only": True}, "not_checked", True),
            ({"upgrade_state": "running"}, "ok", False)]:
        publish(0, engine(version="private-output", **args))
        row = inspect()
        assert row["auth"] == auth and row["ready"] is ready and row["version"] is None, row
        if auth != "ok":
            assert row["weekly"] is None

    for changes in ({"used_percent": True}, {"used_percent": -1}, {"used_percent": float("inf")},
                    {"observed_at": NOW + 61}, {"observed_at": 0}, {"resets_at": NOW}):
        row = engine(account=None)
        row["usage_monitor"]["sample"].update(changes)
        publish(0, row)
        assert inspect(**FLOOR)["weekly"] is None and inspect(**FLOOR)["comparison"] == "unknown"
    for monitor in (None, {}, dict(engine()["usage_monitor"], version=True),
                    dict(engine()["usage_monitor"], window_minutes=300)):
        publish(0, engine(usage_monitor=monitor))
        assert inspect(**FLOOR)["weekly"] is None  # never borrow a rollout or raw event
    row = engine(account=None)
    row["usage_monitor"]["sample"]["resets_at"] = None
    publish(0, row)
    assert inspect(**FLOOR)["weekly"]["resets_at"] is None
    assert inspect(**FLOOR)["comparison"] == "unknown"
    publish(0, engine(age=301, account=None))
    assert inspect(**FLOOR)["weekly"]["stale"] and inspect(**FLOOR)["comparison"] == "unknown"
    for used, left, comparison in [(0, 100, "above"), (49.99, 50.01, "above"),
                                    (50, 50, "at_or_below"), (101, 0, "at_or_below")]:
        publish(0, engine(used, account=None))
        result = inspect(**FLOOR)
        assert abs(result["weekly"]["remaining_percent"] - left) < 1e-8
        assert result["comparison"] == comparison
    print("readiness, versions, strict inputs, fractional floors and unknown readings passed")


def fleet():
    publish(0, engine())
    one = peer("Build machine")
    two = peer("Other")
    old = peer("Older", [])
    publish(old, engine(95, 1))
    publish(one, engine(50, 5, version="2.0.0"))
    publish(two, engine(40, 5))
    result = inspect(**FLOOR)
    assert result["comparison"] == "at_or_below" and result["version"] == "1.2.3"
    assert result["weekly"]["reported_by"] == "Build machine"
    assert inspect(node=" build   MACHINE ", engine="ALPHA code") == inspect(node="#" + str(one))
    assert inspect(node="this backend") == inspect()
    assert inspect(node="other")["weekly"]["used_percent"] == 50
    for field, value in (("account", OTHER), ("provider", "another"), ("bucket", "one-model"),
                         ("account", None), ("account", "bad")):
        row = engine(90, 1)
        row["usage_monitor"][field] = value
        publish(two, row)
        assert inspect()["weekly"]["used_percent"] == 50
        assert inspect(node="other")["weekly"]["used_percent"] == 90
    local = engine(90, 1)
    local["usage_monitor"]["sample"]["resets_at"] = None
    publish(two, local)
    assert inspect(node="other", **FLOOR)["comparison"] == "unknown"
    assert inspect()["weekly"]["used_percent"] == 50
    publish(two, engine(90, 1, auth="expired"))
    assert inspect()["weekly"]["used_percent"] == 50 and inspect(node="other")["weekly"] is None
    publish(two, engine(90, 1))
    backends._publish_remote_stream(two, True, "other-epoch")
    assert inspect()["weekly"]["used_percent"] == 50
    refused(lambda: inspect(node="Other"), "snapshot")
    backends._mark_backend_offline(one, "private-reason")
    refused(lambda: inspect(node="Build machine"), "offline")
    assert inspect()["weekly"]["used_percent"] == 50  # no rollback on disconnect
    backends._mark_backend_online(one)
    publish(one, engine(52, 4))
    assert inspect()["weekly"]["used_percent"] == 52
    backends._publish_remote_stream(two, False)
    assert "unavailable" in inspect(LIST, node="other")["nodes"][0]
    assert "unavailable" in inspect(LIST, node="older")["nodes"][0]
    publish(two, engine(18, 0, account=OTHER, key="beta", label="Beta"))
    text = json.dumps(inspect(LIST))
    assert all(value not in text for value in ("private-", "peer.invalid", OWNER, OTHER, "do not send"))
    with patch.object(backends, "engine_nodes", return_value=[(1, "Desk", CAPS)]):
        refused(lambda: inspect(node="desk"), "ambiguous")
    runner.clear_published_state("engines")
    assert not engine_status._newest
    refused(lambda: inspect(), "snapshot")
    publish(0, engine())
    print("live streams, node and engine lookup, account matching, offline handling and privacy passed")
    return one, two


async def bridge(sid):
    assert engines_agent.turn_mcp(sid, "start") is None
    await session_agent.start()
    try:
        descriptor = engines_agent.turn_mcp(sid, "start")
        assert descriptor["engine_guidance"] == config.DEFAULT_ENGINES_SYSTEM_PROMPT
        assert "at least every few minutes" in descriptor["engine_guidance"]
        assert "at least every few minutes" not in engines_agent.instructions()
        assert descriptor["read_only_tools"] == ["list_engines", "status"]
        assert stat.S_IMODE(os.stat(session_agent.socket_path()).st_mode) == 0o600
        calls = [("list_engines", {}), ("status", FLOOR), ("status", {"node": "other", "engine": "beta"}),
                 ("status", {"refresh": True}), ("upgrade", {}), ("send", {})]
        wire = b"".join((json.dumps({"jsonrpc": "2.0", "id": index, "method": "tools/call",
                                     "params": {"name": name, "arguments": args}}) + "\n").encode()
                        for index, (name, args) in enumerate(calls))
        process = await asyncio.create_subprocess_exec(
            descriptor["command"], *descriptor["args"], env=descriptor["env"], cwd=ROOT,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(process.communicate(wire), 10)
        assert process.returncode == 0
        answers = {item["id"]: item["result"] for item in map(json.loads, out.splitlines())}
        assert [answers[i]["isError"] for i in range(len(calls))] == [False]*3 + [True]*3, answers
        assert json.loads(answers[1]["content"][0]["text"])["comparison"] == "at_or_below"
        assert json.loads(answers[2]["content"][0]["text"])["weekly"]["remaining_percent"] == 82
        for caller, token in ((sid, "ended"), (sid + 1, "start")):
            try:
                await session_agent._dispatch({"session_id": caller, "turn_id": token, "method": STATUS})
            except session_agent.SessionAgentError:
                pass
            else:
                raise AssertionError("accepted wrong session or turn")
    finally:
        await session_agent.stop()
    print("stdio calls through the owner-only socket, method isolation and turn checks passed")


async def controller(sid, one, two):
    """The controller side of the session relay, talking to a fake source."""
    backends._publish_remote_state(two, {"runtime_id": "epoch", "type": "sessions",
        "sessions": [{"id": sid, "engine": "beta", "status": "running", "steering": {"turn_id": "start"}}]})
    answers = []

    async def channel(request):
        assert request.headers["X-Puppy-Token"] == "test-key"
        assert request.query["engines"] == "1"
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        for turn, params in (("start", {}), ("start", {"node": "#" + str(one), "engine": "alpha"}),
                             ("ended", {}), ("start", {"refresh": True})):
            await ws.send_json({"id": "request", "method": STATUS, "params": params,
                                "turn_id": turn, "sid": sid, "scope": {
                                    "format": 1, "controller": db.node_uuid(), "refs": ["all"]}})
            answers.append(await ws.receive_json())
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/api/ws/session-links", channel)
    async with TestServer(app) as server:
        await asyncio.wait_for(links._serve_relay(two, {
            "urls": [str(server.make_url("/")).rstrip("/")], "token": "test-key",
            "ssl": True, "capabilities": CAPS}), 5)
    assert answers[0]["result"]["engine"] == "beta" and answers[0]["result"]["node"] == "Other"
    assert answers[1]["result"]["weekly"]["used_percent"] == 52
    assert "error" in answers[2] and "error" in answers[3]
    print("controller verifies the live turn, preserves its defaults and answers peer reads")


async def headless(sid):
    """The backend side of the session relay, talking to a fake controller."""
    app = web.Application()
    app.router.add_get("/api/ws/session-links", links.h_relay)
    session = db.get_session(sid)
    async def read():
        return await links.inspect_engines(session, "start", STATUS, FLOOR)

    with patch.object(links, "_app", {"puppy_role": "backend"}):
        local = await read()
        assert "local_only" in local and local["id"] == "local"
        assert local["weekly"]["used_percent"] == 25
        refused(lambda: engine_status.inspect(STATUS, {"node": "#0"}, 0, "alpha", "offline"), "unknown")
        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/api/ws/session-links?controller=" + "f"*32):
                assert "local_only" in await read()
            async with client.ws_connect("/api/ws/session-links?controller=" + "e"*32 + "&engines=1") as ws:
                call = asyncio.create_task(read())
                request = await asyncio.wait_for(ws.receive_json(), 3)
                assert request["method"] == STATUS and request["params"] == FLOOR
                assert request["sid"] == sid and request["turn_id"] == "start"
                await ws.send_json({"id": request["id"], "result": {"node": "source"}})
                assert (await call)["node"] == "source"
                async with client.ws_connect("/api/ws/session-links?controller=" + "d"*32 + "&engines=1"):
                    assert "multiple" in (await read())["local_only"]
    print("headless relay opt-in, correlation and unambiguous local fallback passed")


async def main():
    config.load()
    config.set_value("instance_name", "Desk")
    db.connect()
    for app in (build_app(), backend_app()):
        assert protocol.ENGINES_AGENT_CAPABILITY in app["puppy_capabilities"]
    sid = db.create_session("Inspect", "alpha", str(ROOT), "", "", "", "default")
    hub = runner.hub(sid)
    hub.status, hub._active_turn_id = "running", "start"
    with patch("puppy.web._engines_response", side_effect=AssertionError("engine probe")), \
            patch("puppy.usage_refresh.maybe_refresh", side_effect=AssertionError("usage refresh")), \
            patch("puppy.session_links.remote_call", side_effect=AssertionError("session catalog")):
        with patch.object(time, "time", return_value=NOW):
            samples()
            one, two = fleet()
        await bridge(sid)
        await controller(sid, one, two)
        await headless(sid)
    await backends.close_client()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        if db._conn is not None:
            db._conn.close()
        shutil.rmtree(ROOT)
