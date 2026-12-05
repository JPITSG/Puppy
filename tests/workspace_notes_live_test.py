#!/usr/bin/env python3
"""Opt-in probe of the installed CLIs: does a folder in Puppy's own storage
read only its own notes? Builds a project holding a data folder holding a
scratch folder (no .git) and a task copy (its own .git), each file carrying
a marker, then runs each CLI's plain non-interactive mode there against a
loopback stand-in model that records what it is sent and refuses it: first
as the CLI is, which must read the project's notes (or the probe proves
nothing), then with the flags Puppy's own driver builds for that folder,
which must leave only the folder's own notes and the user's.

    python3 tests/workspace_notes_live_test.py [--engine claude|codex|opencode]

No account, network or quota: dummy keys, isolated homes, a loopback model
that answers every request with a refusal. Verified on claude 2.1.337, codex
0.174.0 and opencode 1.19.6."""
from __future__ import annotations

import argparse
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(tempfile.mkdtemp(prefix="puppy-notes-live-"))
PROJECT = ROOT / "project"
DATA = PROJECT / "data"
HOME = ROOT / "home"
os.environ["PUPPY_DATA"] = str(DATA)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# loaded first, as the runner and spawned jobs have it: the drivers bound
# only the storage of a loaded config
from puppy import config  # noqa: E402
from puppy.drivers import get_driver  # noqa: E402

SCRATCH = DATA / "workspaces" / "session-a"
TASK = DATA / "workspaces" / "session-b"
# a marker for every file a CLI might read; the project's must never arrive
PROJECT_MARKS = {
    "AGENTS.md": "PROJECT-AGENTS-7Q", "CLAUDE.local.md": "PROJECT-LOCAL-2W",
    ".claude/CLAUDE.md": "PROJECT-DOTCLAUDE-4E", ".claude/AGENTS.md": "PROJECT-DOTAGENTS-3D",
    ".claude/rules/rule.md": "PROJECT-RULE-8R",
}
SCRATCH_MARK, TASK_MARK, USER_MARK = "SCRATCH-NOTES-3K", "TASK-NOTES-6T", "USER-MEMORY-1U"
FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print("ok  ", name)
    else:
        print("FAIL", name, detail)
        FAILURES.append(name)


class StandIn(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.bodies = []
        super().__init__(("127.0.0.1", 0), Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _refuse(self):
        size = int(self.headers.get("content-length") or 0)
        self.server.bodies.append(self.rfile.read(size).decode("utf-8", "replace") if size else "")
        body = json.dumps({"type": "error", "error": {
            "type": "invalid_request_error", "message": "stand-in", "code": "stand-in"}}).encode()
        self.send_response(400)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _refuse


def git_init(path):
    subprocess.run(["git", "init", "-q", str(path)], check=True)


def build_tree():
    PROJECT.mkdir(parents=True)
    git_init(PROJECT)
    for name, mark in PROJECT_MARKS.items():
        (PROJECT / name).parent.mkdir(parents=True, exist_ok=True)
        (PROJECT / name).write_text(mark + " notes of the enclosing project\n")
    os.symlink("AGENTS.md", str(PROJECT / "CLAUDE.md"))   # as Puppy's own repository has it
    SCRATCH.mkdir(parents=True)
    (SCRATCH / "AGENTS.md").write_text(SCRATCH_MARK + " the scratch folder's own notes\n")
    TASK.mkdir(parents=True)
    git_init(TASK)
    (TASK / "AGENTS.md").write_text(TASK_MARK + " the task copy's own notes\n")
    (HOME / ".claude").mkdir(parents=True)
    (HOME / ".claude" / "CLAUDE.md").write_text(USER_MARK + " the user's own memory\n")


def session(cwd, engine):
    return {"id": 1, "engine": engine, "cwd": str(cwd), "model": "", "effort": "",
            "permission_mode": "", "native_session_id": ""}


def claude_run(binary, url, cwd, puppy):
    argv = [binary, "-p", "say hi", "--output-format", "json", "--model", "claude-haiku-4-5"]
    if puppy:
        built = get_driver("claude").build_cmd(session(cwd, "claude"), True, "hi", "pin")
        if "--settings" in built:
            argv += ["--settings", built[built.index("--settings") + 1]]
    env = {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_API_KEY": "stand-in-key",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1"}
    return argv, env


def codex_run(binary, url, cwd, puppy):
    home = ROOT / "codex-home"
    home.mkdir(exist_ok=True)
    (home / "config.toml").write_text(
        'model = "stand-in"\nmodel_provider = "standin"\n'
        '[model_providers.standin]\nname = "standin"\nbase_url = "{}/v1"\n'
        'wire_api = "responses"\nenv_key = "STAND_IN_KEY"\n'
        'request_max_retries = 0\nstream_max_retries = 0\n'.format(url))
    argv = [binary, "exec", "--skip-git-repo-check"]
    if puppy:
        built = get_driver("codex").build_cmd(session(cwd, "codex"), True, "hi", "pin")
        for i, item in enumerate(built[:-1]):
            if item == "-c" and built[i + 1].startswith("project_root_markers"):
                argv += ["-c", built[i + 1]]
    argv.append("say hi")
    return argv, {"CODEX_HOME": str(home), "STAND_IN_KEY": "stand-in"}


def opencode_run(binary, url, cwd, puppy):
    base = ROOT / "opencode"
    for name in ("config", "data", "cache", "state", "tmp"):
        (base / name).mkdir(parents=True, exist_ok=True)
    (base / "models.json").write_text("{}")
    (base / "fixture.json").write_text(json.dumps({
        "model": "fixture/sample", "small_model": "fixture/sample",
        "enabled_providers": ["fixture"], "autoupdate": False, "share": "disabled",
        "snapshot": False, "permission": {"*": "deny"},
        "provider": {"fixture": {"npm": "@ai-sdk/openai-compatible", "name": "Fixture",
                                 "options": {"baseURL": url + "/v1", "apiKey": "stand-in"},
                                 "models": {"sample": {"name": "sample", "limit": {
                                     "context": 64000, "output": 4096}}}}}}))
    env = {"TMPDIR": str(base / "tmp"), "XDG_CONFIG_HOME": str(base / "config"),
           "XDG_DATA_HOME": str(base / "data"), "XDG_CACHE_HOME": str(base / "cache"),
           "XDG_STATE_HOME": str(base / "state"), "OPENCODE_TEST_HOME": str(HOME),
           "OPENCODE_CONFIG": str(base / "fixture.json"), "OPENCODE_DISABLE_AUTOUPDATE": "1",
           "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_MODELS_PATH": str(base / "models.json"),
           "OPENCODE_PURE": "1", "OPENCODE_EXPERIMENTAL_DISABLE_FILEWATCHER": "1"}
    if puppy:
        built = get_driver("opencode").build_env(session(cwd, "opencode"), True, "hi", "pin")
        inline = json.loads(built["OPENCODE_CONFIG_CONTENT"])
        # Puppy's own agent needs the ACP session Puppy drives; the plain
        # run mode keeps its default agent and takes only the notes
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            {key: value for key, value in inline.items() if key == "instructions"})
        if "OPENCODE_DISABLE_PROJECT_CONFIG" in built:
            env["OPENCODE_DISABLE_PROJECT_CONFIG"] = built["OPENCODE_DISABLE_PROJECT_CONFIG"]
    return [binary, "run", "say hi"], env


RUNS = {"claude": claude_run, "codex": codex_run, "opencode": opencode_run}


def run(engine, binary, server, cwd, puppy):
    url = "http://127.0.0.1:{}".format(server.server_address[1])
    argv, extra = RUNS[engine](binary, url, cwd, puppy)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(HOME)}
    env.update(extra)
    server.bodies.clear()
    try:
        subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
    except subprocess.TimeoutExpired:
        pass
    return "\n".join(server.bodies)


def probe(engine, binary, server):
    print("--", engine, binary)
    sent = run(engine, binary, server, SCRATCH, puppy=False)
    check(engine + ": the stand-in was asked", bool(sent))
    check(engine + ": as the CLI is, the scratch folder reads the project's notes",
          PROJECT_MARKS["AGENTS.md"] in sent,
          "the CLI no longer climbs out of the folder: re-probe before trusting this test")
    sent = run(engine, binary, server, SCRATCH, puppy=True)
    leaked = sorted(mark for mark in PROJECT_MARKS.values() if mark in sent)
    check(engine + ": with Puppy's flags none of the project's notes arrive", sent and not leaked,
          leaked)
    check(engine + ": the scratch folder's own notes still arrive", SCRATCH_MARK in sent)
    if engine != "codex":   # Codex reads its own home's AGENTS.md, not ~/.claude
        check(engine + ": the user's own memory still arrives", USER_MARK in sent)
    sent = run(engine, binary, server, TASK, puppy=True)
    leaked = sorted(mark for mark in PROJECT_MARKS.values() if mark in sent)
    check(engine + ": a task copy reads its own notes alone", TASK_MARK in sent and not leaked,
          leaked)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=sorted(RUNS), action="append")
    engines = parser.parse_args().engine or sorted(RUNS)
    assert config.DATA_DIR == str(DATA), "the probe must never look at a real data folder"
    server = StandIn()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        build_tree()
        for engine in engines:
            binary = get_driver(engine).resolved_binary() or shutil.which(engine)
            if not binary:
                print("skip", engine, "(not installed)")
                continue
            probe(engine, binary, server)
    finally:
        server.shutdown()
        shutil.rmtree(str(ROOT), ignore_errors=True)
    if FAILURES:
        print("\n{} failed: {}".format(len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
