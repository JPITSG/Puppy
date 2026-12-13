#!/usr/bin/env python3
"""No real engines. Probe both CLI protocols, both runtimes and queued launches."""
import asyncio
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from tests.scratch import private_root
ROOT = private_root("context-window-")
os.environ["PUPPY_DATA"] = str(ROOT / "data")

from aiohttp.test_utils import TestClient, TestServer
from puppy import auth, cli_upgrade, config, db, protocol, runner
from puppy.web import build_app
from puppy.drivers import get_driver
from backend.puppy_backend.app import build_app as backend_app


def executable(name, source):
    path = ROOT / name
    path.write_text("#!" + sys.executable + "\n" + r'''
import json, sys
from pathlib import Path
args = sys.argv[1:]
mode = Path(__file__).with_name("mode").read_text()
def send(data):
    print(json.dumps(data), flush=True)
''' + source)
    path.chmod(0o700)
    return str(path)


CODEX = r'''
if args == ["debug", "models"]:
    send({"models": [{"slug": "basic", "visibility": "list", "context_window": 250000,
                      "effective_context_window_percent": "95" if mode == "percent" else 95,
                      "max_context_window": "900000" if mode == "shape" else 900000}]})
else:
    assert args[:2] == ["app-server", "--stdio"]
    tokens = int(args[3].split("=")[1]) if "-c" in args else None
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        if method == "initialized":
            continue
        if method == "initialize":
            result = {}
        elif method == "config/read":
            source = "user" if mode == "global" else "sessionFlags"
            result = {"origins": {"model_context_window": {"name": {"type": source}}},
                      "config": {"model": "basic", "model_provider": None,
                                 "model_context_window": None if mode == "ignored" else tokens}}
            if tokens is None:
                if mode == "no-default":
                    result["config"].pop("model_context_window")
                elif mode == "configured":
                    result["config"]["model_context_window"] = 400000
                elif mode == "bad-default":
                    result["config"]["model_context_window"] = "400000"
        else:
            assert method == "model/list"
            target = "other" if mode == "mismatch" and tokens is None else "basic"
            result = {"data": [{"model": target, "hidden": mode == "hidden", "isDefault": True}]}
        send({"id": request["id"], "result": result})
'''


CLAUDE = r'''
assert "--no-session-persistence" in args
for line in sys.stdin:
    request = json.loads(line)
    assert request["type"] == "control_request"
    if request["request"]["subtype"] == "initialize":
        result = {"models": [{"value": "default", "resolvedModel": "other"},
                             {"value": "basic", "resolvedModel": "basic-1"}]}
    else:
        assert request["request"]["subtype"] == "get_context_usage"
        override = "--autocompact" in args
        tokens = int(args[args.index("--autocompact") + 1]) if override else 350000
        size = 800000 if mode == "ignored" else min(tokens, 800000)
        result = {"model": "unknown" if mode == "unknown" else "basic-1",
                  "isAutoCompactEnabled": mode != "disabled", "autocompactSource": "settings",
                  "maxTokens": size, "rawMaxTokens": size, "autoCompactThreshold": size - 30000}
        if mode == "shape":
            result.pop("maxTokens")
        if not override:
            result["autocompactSource"] = "settings" if mode == "configured" else "model-default"
            if mode == "no-default":
                sys.exit(0)
            if mode == "bad-default":
                result["autoCompactThreshold"] = size
            if mode == "mismatch":
                result["model"] = "other"
    send({"type": "control_response", "response": {
        "subtype": "success", "request_id": request["request_id"], "response": result}})
'''


async def probes(driver):
    key = driver.key
    mode = ROOT / "mode"
    mode.write_text("ok")
    offer = await driver.context_window_options("basic")
    assert offer and offer == await driver.context_window_options("")
    assert offer["maximum"] == (800000 if key == "claude" else 900000)
    if key == "claude":
        assert offer["default_tokens"] == 350000 and offer["default_compact_at"] == 320000
    else:
        assert offer["default_tokens"] == 250000 and offer["default_usable_tokens"] == 237500
        mode.write_text("percent")
        assert "default_usable_tokens" not in await driver.context_window_options("basic")
    mode.write_text("configured")
    configured = await driver.context_window_options("basic")
    assert configured["default_tokens"] == (350000 if key == "claude" else 400000)
    if key == "codex":
        assert configured["default_usable_tokens"] == 380000
    bounds = {k: v for k, v in offer.items() if not k.startswith("default_")}
    assert await driver.context_window_options("basic", offer["maximum"]) == bounds
    for mode_name in ("no-default", "bad-default", "mismatch"):
        mode.write_text(mode_name)
        assert await driver.context_window_options("basic") == bounds, mode_name
    mode.write_text("ok")
    assert not await driver.context_window_options("unlisted")
    for tokens in (offer["minimum"] - 1, offer["maximum"] + 1):
        assert not await driver.context_window_options("basic", tokens)
    with patch.object(cli_upgrade, "is_running", return_value=True):
        assert not await driver.context_window_options("basic")
    specific = ("unknown", "disabled") if key == "claude" else ("hidden", "global")
    for fault in ("ignored", "shape", *specific):
        mode.write_text(fault)
        assert not await driver.context_window_options("basic"), fault
        assert not await driver.context_window_options("basic", 500000), fault
    mode.write_text("ok")
    assert await driver.context_window_options("basic", 500000)
    row = {"cwd": str(ROOT), "model": "basic", "context_window": 500000,
           "native_session_id": "resume-test"}
    flag = "--autocompact" if key == "claude" else "model_context_window=500000"
    assert flag not in driver.build_cmd(row, True, "hello", "pin")
    row["_verified_context_window"] = 500000
    for first in (True, False):
        assert flag in driver.build_cmd(row, first, "hello", "pin")
    assert flag not in driver.build_cmd(row, False, "", "pin", tool={"tool": "compact"})


async def launch(hub, driver, supported):
    # Capture the actual command, then answer the turn with a stream fixture.
    original = driver.build_cmd
    seen = []

    def build(*args, **kwargs):
        seen.extend(original(*args, **kwargs))
        return [sys.executable, str(BASE / "tests/tool_loading_test.py"), "--fixture"]

    (ROOT / "mode").write_text("ok" if supported else "ignored")
    with patch.object(driver, "build_cmd", side_effect=build):
        assert hub.send_message("test") == {"queued": False}
        await asyncio.wait_for(hub.turn_task, timeout=12)
    assert seen and ("--autocompact" in seen) == supported
    if supported:
        assert seen[seen.index("--autocompact") + 1] == "512345"
    else:
        assert any("Could not verify" in event["data"].get("text", "")
                   for event in db.get_events(hub.id) if event["kind"] == "info")


async def routes(factory, driver):
    app = factory()
    app.on_startup.clear()
    app.on_shutdown.clear()
    app.on_cleanup.clear()
    assert protocol.SESSION_CONTEXT_WINDOW_CAPABILITY in app["puppy_capabilities"]
    sid = db.create_session("Review", driver.key, str(ROOT), "basic", "", "", driver.default_permission())
    hub = runner.hub(sid)
    path = "/api/sessions/{}/context-window".format(sid)
    headers = {"X-Puppy-Token": config.get("auth.api_token")}
    key = "session_context_window." + str(sid)
    mode = ROOT / "mode"
    mode.write_text("ok")

    async with TestClient(TestServer(app)) as client:
        async def save(tokens, **overrides):
            body = dict({"engine": driver.key, "model": "basic", "tokens": tokens}, **overrides)
            return await client.put(path, headers=headers, json=body)

        assert (await client.get(path)).status == 401
        assert (await client.put(path, json={})).status == 401
        reply = await (await client.get(path, headers=headers)).json()
        assert reply["window"]["tokens"] == 0 and reply["window"]["model"] == "basic"
        assert reply["window"]["default_tokens"] == 350000
        assert reply["window"]["default_compact_at"] == 320000
        for bad in (-1, 3.5, True, "500000", None, 2**40):
            assert (await save(bad)).status == 400
        assert (await save(500000, model="other")).status == 409
        assert (await save(500000, extra=True)).status == 400
        assert (await save(9999999)).status == 409
        assert db.meta_get(key) is None
        assert (await save(512345)).status == 200
        assert db.meta_get(key) == {"format": 1, "tokens": 512345}
        reply = await (await client.get(path, headers=headers)).json()
        assert reply["window"]["tokens"] == 512345 and reply["window"]["default_tokens"] == 350000
        await launch(hub, driver, True)
        await launch(hub, driver, False)
        assert db.get_session(sid)["context_window"] == 512345
        assert await (await client.get(path, headers=headers)).json() == {"window": None}
        assert (await save(500000)).status == 409
        assert (await save(0)).status == 200 and db.meta_get(key) is None
        mode.write_text("ok")
        hub.status = "running"
        hub.send_message("ahead")
        assert (await (await save(500000)).json())["queued_config"]
        assert (await save(600000)).status == 200 and len(hub.queue) == 2
        assert hub.pending_config()["context_window"] == "600000"
        hub.queue_config({"engine": driver.key, "effort": "low"})
        assert len(hub.queue) == 3 and hub.queue[0] == "ahead"
        assert not db.get_session(sid)["context_window"]
        runner.validate_persisted_queues(db.connect())
        window = hub.queue[1]
        assert runner._valid_restored_item(window)
        for value in ("-1", "00", "100.0", "9999999999"):
            fields = dict(window["fields"], context_window=value)
            assert not runner._valid_restored_item(dict(window, fields=fields,
                                                       key=runner._queued_config_key(fields)))
        hub.clear_queue()
        hub.status = "idle"
        hub._apply_queued_config(window["fields"])
        assert db.get_session(sid)["context_window"] == 600000
        db.touch_session(sid, model="other")
        hub._apply_queued_config(window["fields"])
        assert not db.get_session(sid)["context_window"]
        assert hub.queue_config(window["fields"]).get("error")

        async def change_model(*args):
            db.touch_session(sid, model="other")
            return {"kind": "context", "minimum": 100000, "maximum": 900000}

        db.touch_session(sid, model="basic")
        with patch.object(driver, "context_window_options", side_effect=change_model):
            assert (await save(500000)).status == 409
        assert db.meta_get(key) is None
        db.touch_session(sid, context_window=512345)
        db.delete_session(sid)
        assert db.meta_get(key) is None
    print("PASS:", app["puppy_role"], "window validation, queue guards, launch and cleanup")


async def main():
    config.load()
    db.connect()
    auth.create_user("test", "test-password")
    assert not await get_driver("opencode").context_window_options("")
    for name, source in (("codex", CODEX), ("claude", CLAUDE)):
        driver = get_driver(name)
        with patch.object(driver, "binary", executable(name, source)):
            await probes(driver)
            if name == "claude":
                await routes(build_app, driver)
                await routes(backend_app, driver)
    print("PASS: live JSON protocol fixtures, including lost support and ignored flags")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        shutil.rmtree(ROOT)
