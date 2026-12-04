#!/usr/bin/env python3
"""What each background agent runs on: engine, model and effort.

Claude Code's background agents are tasks of its own. The claude driver
gives an agent's row the engine's key, the model the agent's own messages
answer on (their agent_id and parent_tool_use_id name the task and its
call; claude 2.1.336) - or, until it first answers, the model its Agent call
named - and the effort that call named. The effort a call leaves to the CLI
reaches no stream message, so the driver reads it from the CLI's own
transcript of the agent (<config>/projects/<project>/<conversation>/
subagents/agent-<id>.jsonl), and the runner asks for it until it is there.

Covered: the driver's rows (named and unnamed calls, a fork, a command, a
<synthetic> stand-in, repeats that change nothing, the bounded memory, the
conversation's own model untouched); the reader against scratch transcripts
(the newest effort, a message still being written, a transcript longer than
one look, a nested folder, a long project path, a resolved link, values it
does not know, ids that would leave the folder); and a fixture engine
speaking claude's stream-json through the real runner on both runtimes, the
agents' engine, model and effort reaching the session socket while the turn
waits on them. No installed engine, network or model quota is used.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from contextlib import ExitStack
from unittest.mock import patch


def fixture(config_dir):
    """An engine whose answer leaves two background agents running: one its
    call names a model and effort for, one left to the CLI. Each agent says
    something on its own model, and the CLI's transcript of each records the
    effort it runs at - the first's not the one its call asked for."""
    def read():
        line = sys.stdin.readline()
        assert line, "stdin closed before the expected request"
        return json.loads(line)

    def send(value):
        print(json.dumps(value), flush=True)

    def system(subtype, **fields):
        value = {"type": "system", "subtype": subtype, "session_id": "native-session"}
        value.update(fields)
        send(value)

    def result(text):
        send({"type": "result", "subtype": "success", "is_error": False,
              "session_id": "native-session", "num_turns": 1,
              "usage": {"input_tokens": 2, "output_tokens": 1}, "result": text})

    def record(task_id, effort):
        project = re.sub(r"[^a-zA-Z0-9]", "-", os.getcwd())
        folder = Path(config_dir, "projects", project, "native-session", "subagents")
        folder.mkdir(parents=True, exist_ok=True)
        with open(str(folder / "agent-{}.jsonl".format(task_id)), "w") as fh:
            fh.write(json.dumps({"type": "user", "agentId": task_id}) + "\n")
            for _ in range(2):
                fh.write(json.dumps({"type": "assistant", "agentId": task_id,
                                     "effort": effort, "message": {"model": "x"}}) + "\n")

    init = read()
    assert init["request"]["subtype"] == "initialize"
    send({"type": "control_response", "response": {
        "subtype": "success", "request_id": init["request_id"], "response": {}}})
    prompt = read()
    system("init", model="vendor-main-1", tools=[])
    send({"type": "user", "isReplay": True, "uuid": "u-prompt",
          "session_id": "native-session", "message": prompt["message"]})
    send({"type": "assistant", "message": {"role": "assistant", "model": "vendor-main-1",
          "content": [
              {"type": "tool_use", "id": "toolu_named", "name": "Agent", "input": {
                  "description": "Named review", "subagent_type": "general-purpose",
                  "run_in_background": True, "model": "lite", "effort": "high",
                  "prompt": "review"}},
              {"type": "tool_use", "id": "toolu_plain", "name": "Agent", "input": {
                  "description": "Plain review", "subagent_type": "general-purpose",
                  "run_in_background": True, "prompt": "review"}}]}})
    agents = [{"task_id": "anamed1", "task_type": "local_agent", "description": "Named review"},
              {"task_id": "aplain2", "task_type": "local_agent", "description": "Plain review"}]
    for agent, call in zip(agents, ("toolu_named", "toolu_plain")):
        system("task_started", task_id=agent["task_id"], tool_use_id=call,
               is_backgrounded=True, description=agent["description"],
               task_type="local_agent")
    system("background_tasks_changed", tasks=agents)
    send({"type": "assistant", "message": {"role": "assistant", "model": "vendor-main-1",
          "content": [{"type": "text", "text": "Both reviews are running."}]}})
    result("Both reviews are running.")
    # the agents answer, each on its own model, and the CLI writes them down
    record("anamed1", "medium")
    record("aplain2", "max")
    for agent, call, model in (("anamed1", "toolu_named", "vendor-lite-2"),
                               ("aplain2", "toolu_plain", "vendor-main-1")):
        send({"type": "assistant", "parent_tool_use_id": call, "agent_id": agent,
              "subagent_type": "general-purpose", "message": {
                  "role": "assistant", "model": model,
                  "content": [{"type": "text", "text": "Looking."}]}})
    time.sleep(2.0)
    system("background_tasks_changed", tasks=[])
    for agent, call in zip(agents, ("toolu_named", "toolu_plain")):
        system("task_notification", task_id=agent["task_id"], tool_use_id=call,
               status="completed", summary=agent["description"] + " done")
    system("init", model="vendor-main-1", tools=[])
    send({"type": "assistant", "message": {"role": "assistant", "model": "vendor-main-1",
          "content": [{"type": "text", "text": "Both reviews are in."}]}})
    result("Both reviews are in.")
    while sys.stdin.readline():
        pass


if __name__ == "__main__" and sys.argv[1:2] == ["--fixture"]:
    fixture(sys.argv[2])
    raise SystemExit

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from tests.scratch import private_root  # noqa: E402

ROOT = private_root("background-agents-")
os.environ["PUPPY_DATA"] = str(ROOT / "data")

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from puppy import config, db, runner  # noqa: E402
from puppy.drivers import claude as claude_module  # noqa: E402
from puppy.drivers import get_driver  # noqa: E402
from puppy.drivers.claude import ClaudeDriver  # noqa: E402
from puppy.web import build_app  # noqa: E402
from backend.puppy_backend.app import build_app as backend_app  # noqa: E402


def line(value):
    return json.dumps(value)


def rows(actions):
    """The rows of the last background_tasks action, None without one."""
    found = [a["tasks"] for a in actions if a.get("a") == "background_tasks"]
    return found[-1] if found else None


def call(block_id, **args):
    return line({"type": "assistant", "message": {"role": "assistant", "model": "vendor-main-1",
                 "content": [{"type": "tool_use", "id": block_id, "name": "Agent",
                              "input": dict({"description": "d", "prompt": "p"}, **args)}]}})


def started(task_id, tool_use_id="", task_type="local_agent"):
    value = {"type": "system", "subtype": "task_started", "task_id": task_id,
             "is_backgrounded": True, "description": "work on " + task_id,
             "task_type": task_type}
    if tool_use_id:
        value["tool_use_id"] = tool_use_id
    return line(value)


def agent_says(model, agent_id="", parent=""):
    value = {"type": "assistant", "message": {"role": "assistant", "model": model,
             "content": [{"type": "text", "text": "agent words"}]}}
    if agent_id:
        value["agent_id"] = agent_id
    if parent:
        value["parent_tool_use_id"] = parent
    return line(value)


def test_driver():
    driver = ClaudeDriver()
    ctx = driver.turn_context({"cwd": "/srv/robot arm"}, True, "go", "pin")
    assert ctx["cwd"] == "/srv/robot arm"
    # a call naming a model and an effort: nothing listed yet, nothing moves
    acts = driver.parse_line(call("toolu_a", model="sonnet", effort="high",
                                  run_in_background=True), ctx)
    assert rows(acts) is None and [a["kind"] for a in acts if a["a"] == "event"] == ["tool_use"]
    # its task starts: an agent of this engine, on what its call asked for
    assert rows(driver.parse_line(started("a1", "toolu_a"), ctx)) == [{
        "id": "a1", "type": "local_agent", "description": "work on a1",
        "tool_use_id": "toolu_a", "engine": "claude", "model": "sonnet", "effort": "high"}]
    # its first message names the model answering it; the conversation's own
    # model is not moved by it, and its words stay in the transcript
    acts = driver.parse_line(agent_says("vendor-sonnet-5", "a1", "toolu_a"), ctx)
    assert rows(acts)[0]["model"] == "vendor-sonnet-5" and rows(acts)[0]["effort"] == "high"
    assert not [a for a in acts if a["a"] == "model"], acts
    assert [a["data"]["text"] for a in acts if a["a"] == "event"] == ["agent words"]
    # the same again changes nothing; a stand-in for the CLI is no model
    assert rows(driver.parse_line(agent_says("vendor-sonnet-5", "a1", "toolu_a"), ctx)) is None
    assert rows(driver.parse_line(agent_says("<synthetic>", "a1", "toolu_a"), ctx)) is None
    # the CLI's own list replaces the set and keeps what is known
    acts = driver.parse_line(line({"type": "system", "subtype": "background_tasks_changed",
                                   "tasks": [{"task_id": "a1", "task_type": "local_agent",
                                              "description": "work on a1"},
                                             {"task_id": "b1", "task_type": "local_bash",
                                              "description": "sleep"}]}), ctx)
    assert rows(acts) == [
        {"id": "a1", "type": "local_agent", "description": "work on a1",
         "tool_use_id": "toolu_a", "engine": "claude", "model": "vendor-sonnet-5",
         "effort": "high"},
        {"id": "b1", "type": "local_bash", "description": "sleep"}], "a command is no agent"
    # a call leaving both to the CLI: the engine at once, the model with the
    # agent's first message - known by its task id, or by its call alone
    driver.parse_line(call("toolu_b", run_in_background=True), ctx)
    listed = rows(driver.parse_line(started("a2", "toolu_b"), ctx))
    assert listed[-1] == {"id": "a2", "type": "local_agent", "description": "work on a2",
                          "tool_use_id": "toolu_b", "engine": "claude"}
    assert rows(driver.parse_line(agent_says("vendor-main-1", "a2", "toolu_elsewhere"),
                                  ctx))[-1]["model"] == "vendor-main-1"
    # a message with no call is the conversation's own, never an agent's
    acts = driver.parse_line(agent_says("vendor-main-1", agent_id="a9"), ctx)
    assert rows(acts) is None and "a9" not in ctx["agent_models"]
    driver.parse_line(call("toolu_c"), ctx)
    driver.parse_line(started("a3", "toolu_c"), ctx)
    assert rows(driver.parse_line(agent_says("vendor-lite-2", parent="toolu_c"), ctx))[-1][
        "model"] == "vendor-lite-2"
    # a fork runs as its caller: what its call names is not its own
    driver.parse_line(call("toolu_f", subagent_type="fork", model="haiku", effort="low"), ctx)
    forked = rows(driver.parse_line(started("a4", "toolu_f"), ctx))[-1]
    assert "model" not in forked and "effort" not in forked and forked["engine"] == "claude"
    # "inherit" names nothing; an effort that is no word is left out
    driver.parse_line(call("toolu_i", model="inherit", effort="X-High!"), ctx)
    inherited = rows(driver.parse_line(started("a5", "toolu_i"), ctx))[-1]
    assert "model" not in inherited and "effort" not in inherited
    # what the turn remembers is bounded
    for n in range(200):
        driver.parse_line(agent_says("vendor-x", "agent%d" % n, "toolu_x%d" % n), ctx)
        driver.parse_line(call("toolu_y%d" % n, model="m", effort="low"), ctx)
    for key in ("agent_models", "agent_call_models", "agent_requests"):
        assert len(ctx[key]) == claude_module._AGENT_KEEP, key
    # the main conversation's model still moves on its own messages only
    acts = driver.parse_line(line({"type": "assistant", "message": {
        "role": "assistant", "model": "vendor-main-2", "content": []}}), ctx)
    assert [a["model"] for a in acts if a["a"] == "model"] == ["vendor-main-2"]
    print("PASS: an agent's row carries the engine, the model its own messages answer on "
          "(its call's until then) and the effort its call named; commands, forks, "
          "stand-ins and repeats change nothing, and the memory is bounded")


def transcript(path, records, tail=b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "wb") as fh:
        for value in records:
            fh.write(json.dumps(value).encode() + b"\n")
        fh.write(tail)


async def test_reader():
    config_dir = ROOT / "reader" / ".claude"
    cwd = "/srv/robot arm/firmware"
    project = config_dir / "projects" / "-srv-robot-arm-firmware"
    folder = project / "conv-1" / "subagents"
    effort = claude_module._agent_effort
    user = {"type": "user", "message": {"content": "x"}}
    # the newest message naming an effort, past one still being written
    transcript(folder / "agent-a1.jsonl",
               [user, {"type": "assistant", "effort": "high"}, user,
                {"type": "assistant", "effort": "xhigh"}],
               tail=b'{"type":"assistant","effort":"lo')
    assert effort(str(config_dir), cwd, "conv-1", "a1", "") == (str(folder), "xhigh")
    # the folder already found is used as it is; a vanished one is looked for
    assert effort(str(config_dir), "/elsewhere", "conv-1", "a1", str(folder)) == \
        (str(folder), "xhigh")
    assert effort(str(config_dir), cwd, "conv-1", "a1", str(ROOT / "gone")) == \
        (str(folder), "xhigh")
    # a transcript longer than one look: the end has no effort to say, the start does
    big = {"type": "user", "message": {"content": "y" * (claude_module.AGENT_RECORD_CHUNK + 10)}}
    transcript(folder / "agent-a2.jsonl", [{"type": "assistant", "effort": "max"}, big])
    assert effort(str(config_dir), cwd, "conv-1", "a2", "")[1] == "max"
    # values that are no effort word, and records that are no message, say nothing
    transcript(folder / "agent-a3.jsonl",
               [{"type": "assistant", "effort": "Extra high"}, {"type": "assistant", "effort": 3},
                {"type": "user", "effort": "low"}, ["assistant", "effort"]])
    assert effort(str(config_dir), cwd, "conv-1", "a3", "")[1] == ""
    # an agent kept in a folder of its own beneath, and one not written yet
    transcript(folder / "workflow-7" / "agent-a4.jsonl", [{"type": "assistant", "effort": "low"}])
    assert effort(str(config_dir), cwd, "conv-1", "a4", "")[1] == "low"
    assert effort(str(config_dir), cwd, "conv-1", "a9", "") == (str(folder), "")
    # a project the CLI named apart from the path (a long one, a resolved
    # link) is found by its conversation
    long_cwd = "/srv/" + "very-long-folder-name/" * 12
    other = config_dir / "projects" / ("-srv-" + "x" * 230) / "conv-2" / "subagents"
    transcript(other / "agent-b1.jsonl", [{"type": "assistant", "effort": "medium"}])
    assert effort(str(config_dir), long_cwd, "conv-2", "b1", "") == (str(other), "medium")
    assert effort(str(config_dir), "/somewhere/else", "conv-2", "b1", "")[1] == "medium"
    # nothing at all
    assert effort(str(config_dir), cwd, "conv-3", "a1", "") == ("", "")
    assert effort(str(ROOT / "nowhere"), cwd, "conv-1", "a1", "") == ("", "")

    # the driver's look: through places, from the turn's own conversation,
    # keeping the folder it found; ids that would leave it are never used
    driver = ClaudeDriver()

    async def look(ctx, task):
        with patch.object(claude_module, "_cli_config_dir", return_value=str(config_dir)):
            return await driver.background_task_effort(ctx, task)

    ctx = driver.turn_context({"cwd": cwd}, True, "go", "pin")
    assert await (look(ctx, {"id": "a1"})) == "", "no conversation known yet"
    ctx["native_session_id"] = "conv-1"
    assert await (look(ctx, {"id": "a1"})) == "xhigh"
    assert ctx["agent_folder"] == str(folder)
    resumed = driver.turn_context({"cwd": cwd, "native_session_id": "conv-1"}, False, "go", "pin")
    assert await (look(resumed, {"id": "a2"})) == "max", "a resumed conversation's"
    for bad in ("../a1", "a1/../../x", "", "a" * 200):
        assert await (look(ctx, {"id": bad})) == "", bad
    ctx["native_session_id"] = "../conv-1"
    assert await (look(ctx, {"id": "a1"})) == ""
    assert driver.reads_task_effort is True
    print("PASS: an agent's effort is read from the CLI's own transcript - the newest "
          "message naming one, the start of a long transcript, a nested folder, a long or "
          "resolved project path - and nothing else is taken for one")


async def frame(ws, kind, timeout=15):
    while True:
        value = await ws.receive_json(timeout=timeout)
        if value["type"] == kind:
            return value


async def fixture_turn(client, headers, sid, config_dir):
    """One prompt through the real runner with the fixture engine; returns
    every background_tasks frame the session socket carried."""
    driver = get_driver("claude")
    hub = runner.hub(sid)

    def command(*args, **kwargs):
        return [sys.executable, str(Path(__file__).resolve()), "--fixture", str(config_dir)]

    frames = []
    with ExitStack() as stack:
        stack.enter_context(patch.object(driver, "build_cmd", side_effect=command))
        stack.enter_context(patch.object(claude_module, "_cli_config_dir",
                                         return_value=str(config_dir)))
        stack.enter_context(patch.object(runner, "TASK_EFFORT_LOOKS", (.1, .2, .4, .8)))
        stack.enter_context(patch.object(runner, "STEERING_ACK_GRACE", .2))
        stack.enter_context(patch.object(runner, "SIDE_QUESTION_GRACE", .2))
        ws = await client.ws_connect("/api/ws/session/{}".format(sid), headers=headers)
        try:
            await frame(ws, "snapshot")
            assert hub.send_message("go") == {"queued": False}
            deadline = time.monotonic() + 30
            while True:
                assert time.monotonic() < deadline, "the fixture turn did not end"
                value = await ws.receive_json(timeout=20)
                if value["type"] == "background_tasks":
                    frames.append(value)
                if value["type"] == "turn_done":
                    break
            if hub.turn_task:
                await hub.turn_task
        finally:
            await ws.close()
    return frames, hub


async def runtime_contract(factory):
    app = factory()
    app.on_startup.clear()
    app.on_shutdown.clear()
    app.on_cleanup.clear()
    headers = {"X-Puppy-Token": config.get("auth.api_token")}
    config_dir = ROOT / ("runtime-" + factory.__module__.replace(".", "-")) / ".claude"
    work = ROOT / "robot arm"
    work.mkdir(exist_ok=True)
    async with TestClient(TestServer(app)) as client:
        sid = db.create_session("Agents fixture", "claude", str(work), "main", "high", "", "default")
        try:
            frames, hub = await fixture_turn(client, headers, sid, config_dir)
            seen = {}
            for value in frames:
                for task in value["tasks"]:
                    seen.setdefault(task["id"], []).append(
                        (task.get("engine"), task.get("model"), task.get("effort")))
            named, plain = seen["anamed1"], seen["aplain2"]
            # before the agents answer: what the call asked for, or the engine alone
            assert named[0] == ("claude", "lite", "high"), named
            assert ("claude", None, None) in plain, plain
            # then the model each answers on and the effort the CLI wrote down,
            # the first's over what its call asked for
            assert ("claude", "vendor-lite-2", "medium") in named, named
            assert ("claude", "vendor-main-1", "max") in plain, plain
            assert frames[-1]["tasks"] == [], "the list empties as the turn ends"
            assert hub._bg_effort == {} and hub._bg_seek == {} and hub._turn_driver is None
            # the persisted wait names the agents as the engine reported them
            waits = [e["data"] for e in db.get_events(sid)
                     if e["kind"] == "info" and e["data"].get("subtype") == "background_wait"]
            assert waits and waits[0]["tasks"][0]["engine"] == "claude", waits
        finally:
            runner.drop_hub(sid)
            db.delete_session(sid)
    print("PASS: " + factory.__module__ + " sends each background agent's engine, model and "
          "effort to the session socket while the turn waits on them")


async def main():
    config.load()
    config.set_value("auth.api_token", "background-agents-test-token-0123456789")
    db.connect()
    test_driver()
    await test_reader()
    await runtime_contract(build_app)
    await runtime_contract(backend_app)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        shutil.rmtree(ROOT, ignore_errors=True)
