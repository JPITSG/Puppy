#!/usr/bin/env python3
"""The size above which a session's agent notes are marked: what the node says
of each file's size, the controller's record and its exact persisted shape, and
the routes and state topic that carry it. Both runtimes are booted; no engine,
network or quota."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from tests.scratch import private_root
TEST_ROOT = private_root("agent-notes-limit-")
os.environ["PUPPY_DATA"] = str(TEST_ROOT / "data")

from aiohttp.test_utils import TestClient, TestServer
from puppy import agent_notes, config, db, runner
from puppy import web as webui
from backend.puppy_backend.app import build_app as backend_app


def stored():
    row = db.query_one("SELECT value FROM meta WHERE key=?", (agent_notes.LIMIT_KEY,))
    return json.loads(row["value"]) if row else None


def measured():
    root = TEST_ROOT / "measured"
    root.mkdir()
    assert agent_notes.measure("") == agent_notes.measure(str(root)) == {}
    assert agent_notes.measure("nul\0name") == {}
    (root / "CLAUDE.md").write_bytes("zażółć".encode("utf-8"))
    (root / "AGENTS.md").mkdir()
    assert agent_notes.measure(str(root)) == {"CLAUDE.md": 10}, "bytes, and files alone"
    (root / "AGENTS.md").rmdir()
    (root / "AGENTS.md").symlink_to("CLAUDE.md")
    found = agent_notes.measure(str(root))
    assert found == {"AGENTS.md": 10, "CLAUDE.md": 10} and list(found) == list(agent_notes.NOTE_FILES)
    assert agent_notes.note_size(str(root / "AGENTS.md")) == 10
    assert agent_notes.note_size(str(root)) is agent_notes.note_size(str(root / "gone")) is None
    (root / "CLAUDE.md").unlink()
    assert agent_notes.measure(str(root)) == {}, "a dangling link is no note"


def record():
    connection = db.connect()
    assert agent_notes.limit_kb() == 0 and stored() is None, "nothing is marked until a size is set"
    agent_notes.validate_persisted(connection)
    agent_notes.set_limit(32)
    assert agent_notes.limit_kb() == agent_notes.limit_kb(connection) == 32
    assert stored() == {"format": 1, "kb": 32}
    agent_notes.set_limit(agent_notes.LIMIT_MAX_KB)
    assert agent_notes.limit_kb() == 10240
    for value in (-1, 10241, 1.5, 32.0, "32", None, True, [], {}):
        try:
            agent_notes.set_limit(value)
        except ValueError:
            continue
        raise AssertionError("a limit of {!r} was accepted".format(value))
    assert agent_notes.limit_kb() == 10240
    agent_notes.set_limit(0)
    assert stored() is None and agent_notes.limit_kb() == 0, "no limit keeps no record"

    for value in ("", "32", "[]", "{}", '{"format":1}', '{"format":2,"kb":32}', '{"format":true,"kb":32}',
                  '{"format":1,"kb":0}', '{"format":1,"kb":"32"}', '{"format":1,"kb":true}',
                  '{"format":1,"kb":10241}', '{"format":1,"kb":32,"bytes":1}'):
        db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (agent_notes.LIMIT_KEY, value))
        try:
            agent_notes.validate_persisted(connection)
        except ValueError:
            assert db.query_one("SELECT value FROM meta WHERE key=?", (agent_notes.LIMIT_KEY,))["value"] == value
            continue
        raise AssertionError("a record of {!r} was accepted".format(value))
    db.execute("DELETE FROM meta WHERE key=?", (agent_notes.LIMIT_KEY,))


async def routes():
    app = webui.build_app()
    startup = [hook for hook in app.on_startup if hook.__name__ == "publish_agent_notes"]
    assert len(startup) == 1, "the full runtime validates and publishes the limit at startup"
    app.on_startup.clear()
    app.on_shutdown.clear()
    app.on_cleanup.clear()
    runner.configure_updates(app["puppy_runtime_id"])
    db.execute("INSERT INTO meta(key,value) VALUES(?,?)", (agent_notes.LIMIT_KEY, "{}"))
    try:
        await startup[0](app)
    except ValueError:
        pass
    else:
        raise AssertionError("a malformed limit must refuse to start")
    db.execute("DELETE FROM meta WHERE key=?", (agent_notes.LIMIT_KEY,))
    await startup[0](app)
    headers = {"X-Puppy-Token": config.get("auth.api_token")}
    async with TestClient(TestServer(app)) as client:
        socket = await client.ws_connect("/api/ws/updates", headers=headers)

        async def streamed():
            while True:
                message = await socket.receive_json(timeout=3)
                if message.get("type") == "agent_notes":
                    return message["limit_kb"]

        async def said():
            out = []
            for path in ("/api/state", "/api/settings"):
                response = await client.get(path, headers=headers)
                out.append((await response.json())["agent_notes_limit_kb"])
            return out
        assert await streamed() == 0 and await said() == [0, 0]
        response = await client.patch("/api/settings", json={"agent_notes_limit_kb": 40})
        assert response.status == 401 and stored() is None
        name = config.get("instance_name")
        response = await client.patch("/api/settings", headers=headers, json={"agent_notes_limit_kb": 40})
        assert response.status == 200 and (await response.json())["agent_notes_limit_kb"] == 40
        assert await streamed() == 40 and await said() == [40, 40]
        for value in (-1, "40", 10241, None, 1.5):
            response = await client.patch("/api/settings", headers=headers, json={
                "agent_notes_limit_kb": value, "instance_name": "Changed"})
            assert response.status == 400 and "KB" in (await response.json())["error"]
        assert config.get("instance_name") == name and await said() == [40, 40], "a refused save saves nothing"
        response = await client.patch("/api/settings", headers=headers, json={"agent_notes_limit_kb": 0})
        assert response.status == 200 and await streamed() == 0 and await said() == [0, 0]
        await socket.close()

    headless = backend_app()
    for hooks in (headless.on_startup, headless.on_shutdown, headless.on_cleanup):
        hooks.clear()
    async with TestClient(TestServer(headless)) as client:
        assert (await client.get("/api/settings", headers=headers)).status == 404, "a console's setting alone"
        response = await client.get("/api/sessions", headers=headers)
        assert all(isinstance(row["agent_note_sizes"], dict) for row in (await response.json())["sessions"])


def main():
    try:
        config.load()
        db.connect()
        db.create_session("Demo", "codex", str(TEST_ROOT), "", "", "", "default")
        measured()
        record()
        asyncio.run(routes())
        print("PASS: agent notes' sizes, the limit's record, its routes and its stream")
    finally:
        shutil.rmtree(str(TEST_ROOT), ignore_errors=True)


if __name__ == "__main__":
    main()
