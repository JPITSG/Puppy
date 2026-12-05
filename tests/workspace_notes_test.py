#!/usr/bin/env python3
"""Notes stay with the folder: an engine working in Puppy's own storage (a
scratch or task copy, a mirror, the title job's folder) never reads the
AGENTS.md or CLAUDE.md of a project that storage happens to sit in. The
boundary (`drivers.base.own_folder`) for folders inside and outside that
storage, both spellings of a linked data folder, a task copy's clone and a
folder inside it, a gitfile, and never a touch of a project folder; then
what each driver makes of it - Claude Code's `claudeMdExcludes` (every notes
name over the boundary, the home folder's own memory kept, glob characters
escaped), Codex's `project_root_markers=[]` only where no clone stops it,
and OpenCode's project files switched off with the folder's own notes named
in their order. `tests/workspace_notes_live_test.py` checks the same flags
against the installed CLIs. No engine, network or quota."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(tempfile.mkdtemp(prefix="puppy-notes-test-"))
# the data folder sits inside a project, as Puppy's own does, under a name
# with glob characters in it so the excludes must escape them
PROJECT = ROOT / "pro[ject] (x)*"
DATA = PROJECT / "data"
os.environ["PUPPY_DATA"] = str(DATA)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from puppy import config  # noqa: E402
from puppy.drivers import base as driver_base  # noqa: E402
from puppy.drivers import claude as claude_driver  # noqa: E402
from puppy.drivers import get_driver  # noqa: E402
from puppy.drivers import opencode as opencode_driver  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print("ok  ", name)
    else:
        print("FAIL", name, detail)
        FAILURES.append(name)


def ancestors(path):
    out, folder = [], os.path.dirname(path)
    while folder not in out:
        out.append(folder)
        folder = os.path.dirname(folder)
    return out


def setup():
    (PROJECT / ".git").mkdir(parents=True)
    (PROJECT / "AGENTS.md").write_text("project notes\n")
    os.symlink("AGENTS.md", str(PROJECT / "CLAUDE.md"))
    for name in ("workspaces/session-a", "workspaces/session-b/sub", "workspaces/session-c",
                 "titles", "mirrors/u1/proj"):
        (DATA / name).mkdir(parents=True)
    (DATA / "workspaces/session-b/.git").mkdir()
    (DATA / "workspaces/session-c/.git").write_text("gitdir: /elsewhere/.git\n")
    (DATA / "mirrors/u1/proj/.git").mkdir()
    (ROOT / "elsewhere/inner").mkdir(parents=True)
    os.symlink(str(DATA), str(ROOT / "data-link"))


def boundary():
    scratch = str(DATA / "workspaces/session-a")
    folder = driver_base.own_folder(scratch)
    check("scratch folder is its own root", folder and folder.root == scratch and not folder.repo,
          folder)
    check("every folder over it is listed up to /", folder and list(folder.above) == ancestors(scratch),
          folder and folder.above)
    task = str(DATA / "workspaces/session-b")
    folder = driver_base.own_folder(task)
    check("task copy stops at its clone", folder and folder.root == task and folder.repo, folder)
    folder = driver_base.own_folder(task + "/sub")
    check("a folder inside a clone stops at the clone",
          folder and folder.root == task and folder.repo and task not in folder.above, folder)
    folder = driver_base.own_folder(str(DATA / "workspaces/session-c"))
    check("a gitfile counts as a clone", folder and folder.repo, folder)
    folder = driver_base.own_folder(str(DATA / "mirrors/u1/proj"))
    check("a mirror with its project's .git stops there", folder and folder.repo, folder)
    folder = driver_base.own_folder(str(DATA / "titles"))
    check("the title job's folder is its own root", folder and not folder.repo
          and folder.root == str(DATA / "titles"), folder)
    folder = driver_base.own_folder(str(DATA))
    check("the data folder itself", folder and folder.root == str(DATA) and not folder.repo, folder)
    check("a project elsewhere is left to the engine",
          driver_base.own_folder(str(ROOT / "elsewhere/inner")) is None)
    check("the project holding the data folder is left to the engine",
          driver_base.own_folder(str(PROJECT)) is None)
    check("a sibling sharing the data folder's prefix is not inside it",
          driver_base.own_folder(str(DATA) + "2/x") is None)
    check("no folder, no boundary", driver_base.own_folder("") is None
          and driver_base.own_folder(None) is None)
    # a driver used before Puppy's config is loaded must not load it: that
    # would bind the data path to whatever the environment holds right then
    loaded = sys.modules.pop("puppy.config")
    try:
        unloaded = driver_base.own_folder(scratch)
        check("no config loaded, no boundary and no config import",
              unloaded is None and "puppy.config" not in sys.modules, unloaded)
    finally:
        sys.modules["puppy.config"] = loaded

    # a data folder reached through a link: either spelling of a working
    # folder is inside it, and the excludes name both spellings' ancestors
    previous = config.DATA_DIR
    config.DATA_DIR = str(ROOT / "data-link")
    try:
        real = driver_base.own_folder(scratch)
        linked = driver_base.own_folder(str(ROOT / "data-link/workspaces/session-a"))
        check("the real spelling is inside a linked data folder", real and real.root == scratch, real)
        check("the linked spelling is inside it too", linked is not None and not linked.repo, linked)
        check("the linked spelling lists both spellings' folders",
              linked and str(ROOT) in linked.above and str(DATA / "workspaces") in linked.above
              and str(ROOT / "data-link/workspaces") in linked.above, linked and linked.above)
    finally:
        config.DATA_DIR = previous

    # nothing outside the data folder is ever touched: a project folder may
    # be a drive that does not answer, and this runs on the event loop
    touched = []
    real_lexists, real_realpath = os.path.lexists, os.path.realpath

    def lexists(path):
        touched.append(str(path))
        return real_lexists(path)

    def realpath(path, *args, **kwargs):
        touched.append(str(path))
        return real_realpath(path, *args, **kwargs)

    os.path.lexists, os.path.realpath = lexists, realpath
    try:
        driver_base.own_folder(str(ROOT / "elsewhere/inner"))
        outside = list(touched)
        touched.clear()
        driver_base.own_folder(task + "/sub")
        inside = list(touched)
    finally:
        os.path.lexists, os.path.realpath = real_lexists, real_realpath
    check("a project folder is never touched", outside == [str(DATA)], outside)
    check("inside, only the data folder's own paths are", all(
        path == str(DATA) or path.startswith(str(DATA) + "/") for path in inside), inside)


def session(cwd, engine):
    return {"id": 1, "engine": engine, "cwd": cwd, "model": "", "effort": "",
            "permission_mode": "", "native_session_id": ""}


def settings_of(argv):
    if "--settings" not in argv:
        return None
    return json.loads(argv[argv.index("--settings") + 1])


def claude():
    driver = get_driver("claude")
    scratch = str(DATA / "workspaces/session-a")
    settings = settings_of(driver.build_cmd(session(scratch, "claude"), True, "hi", "pin"))
    excludes = (settings or {}).get("claudeMdExcludes") or []
    escaped = str(PROJECT).replace("[", "\\[").replace("]", "\\]").replace(
        "(", "\\(").replace(")", "\\)").replace("*", "\\*")
    check("a scratch turn passes the excludes as settings", settings is not None
          and list(settings) == ["claudeMdExcludes"], settings)
    for name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude/CLAUDE.md",
                 ".claude/AGENTS.md", ".claude/rules/**"):
        check("the project's {} is excluded, escaped".format(name),
              escaped + "/" + name in excludes, excludes[:8])
    check("folders up to / are excluded", "/CLAUDE.md" in excludes and "/AGENTS.md" in excludes)
    check("nothing inside the folder is excluded",
          not any(item.startswith(escaped + "/data/workspaces/session-a") for item in excludes))
    check("one setting per name per folder", len(excludes) == 6 * len(ancestors(scratch)),
          len(excludes))

    # the home folder's own .claude is the user's memory and stays
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(DATA / "workspaces")
    try:
        excludes = claude_driver.notes_excludes(driver_base.own_folder(scratch))
    finally:
        os.environ["HOME"] = previous or ""
    home = claude_driver._GLOB_SPECIAL.sub(r"\\\1", str(DATA / "workspaces"))
    check("a home folder's notes are excluded", home + "/CLAUDE.md" in excludes, excludes[:4])
    check("a home folder's own memory stays", home + "/.claude/CLAUDE.md" not in excludes
          and home + "/.claude/rules/**" not in excludes)

    task = driver.build_cmd(session(str(DATA / "workspaces/session-b/sub"), "claude"),
                            False, "hi", "pin")
    excludes = (settings_of(task) or {}).get("claudeMdExcludes") or []
    clone = claude_driver._GLOB_SPECIAL.sub(r"\\\1", str(DATA / "workspaces/session-b"))
    check("a folder inside a clone keeps the clone's notes",
          excludes and not any(item.startswith(clone + "/") for item in excludes), excludes[:4])
    check("a tool turn is bounded too", settings_of(driver.build_cmd(
        dict(session(scratch, "claude"), native_session_id="n1"), False, "", "pin",
        tool={"engine": "claude", "tool": "compact"})) is not None)
    check("a project elsewhere passes no settings", settings_of(driver.build_cmd(
        session(str(ROOT / "elsewhere/inner"), "claude"), True, "hi", "pin")) is None)
    check("the project holding the data folder passes none", settings_of(driver.build_cmd(
        session(str(PROJECT), "claude"), True, "hi", "pin")) is None)


def codex():
    driver = get_driver("codex")
    marker = ["-c", "project_root_markers=[]"]

    def has(argv):
        return any(argv[i:i + 2] == marker for i in range(len(argv) - 1))

    check("a scratch turn names no root markers", has(driver.build_cmd(
        session(str(DATA / "workspaces/session-a"), "codex"), True, "hi", "pin")))
    check("the title job's folder names none", has(driver.build_cmd(
        session(str(DATA / "titles"), "codex"), True, "hi", "pin")))
    check("a task copy keeps Codex's own markers", not has(driver.build_cmd(
        session(str(DATA / "workspaces/session-b"), "codex"), True, "hi", "pin")))
    check("a folder inside a clone keeps them", not has(driver.build_cmd(
        session(str(DATA / "workspaces/session-b/sub"), "codex"), True, "hi", "pin")))
    check("a project elsewhere keeps them", not has(driver.build_cmd(
        session(str(ROOT / "elsewhere/inner"), "codex"), True, "hi", "pin")))


def opencode():
    driver = get_driver("opencode")
    scratch = DATA / "workspaces/session-a"

    def env_for(cwd, **extra):
        env = driver.build_env(session(str(cwd), "opencode"), True, "hi", "pin",
                               system_prompt="be kind", **extra)
        return env, json.loads(env["OPENCODE_CONFIG_CONTENT"])

    env, inline = env_for(scratch)
    check("a scratch turn switches the project's files off",
          env.get("OPENCODE_DISABLE_PROJECT_CONFIG") == "1", env)
    check("a folder without notes names none", "instructions" not in inline, inline)
    check("Puppy's own agent is still configured",
          inline["agent"][opencode_driver.PUPPY_AGENT].get("prompt") == "be kind", inline)
    (scratch / "CONTEXT.md").write_text("context\n")
    (scratch / "CLAUDE.md").write_text("claude\n")
    env, inline = env_for(scratch)
    check("CLAUDE.md comes before CONTEXT.md", inline.get("instructions") == [
        str(scratch / "CLAUDE.md")], inline.get("instructions"))
    os.environ["OPENCODE_DISABLE_CLAUDE_CODE"] = "1"
    try:
        env, inline = env_for(scratch)
    finally:
        del os.environ["OPENCODE_DISABLE_CLAUDE_CODE"]
    check("with Claude Code's files off CONTEXT.md is next", inline.get("instructions") == [
        str(scratch / "CONTEXT.md")], inline.get("instructions"))
    (scratch / "AGENTS.md").write_text("agents\n")
    env, inline = env_for(scratch)
    check("AGENTS.md comes first", inline.get("instructions") == [str(scratch / "AGENTS.md")],
          inline.get("instructions"))
    (scratch / "notes-dir").mkdir()
    check("a folder named like notes is not notes", opencode_driver.own_notes(
        str(scratch / "notes-dir")) == "")
    env, inline = env_for(scratch, tool={"engine": "opencode", "tool": "compact"})
    check("a compaction is bounded too", env.get("OPENCODE_DISABLE_PROJECT_CONFIG") == "1"
          and inline.get("instructions") == [str(scratch / "AGENTS.md")], env)
    for name, cwd in (("a task copy", DATA / "workspaces/session-b"),
                      ("a folder inside a clone", DATA / "workspaces/session-b/sub"),
                      ("a project elsewhere", ROOT / "elsewhere/inner")):
        env, inline = env_for(cwd)
        check(name + " keeps OpenCode's own rules",
              "OPENCODE_DISABLE_PROJECT_CONFIG" not in env and "instructions" not in inline, env)


def titles():
    from puppy import session_titles
    folder = driver_base.own_folder(session_titles.job_cwd())
    check("the title job's real folder is bounded", folder is not None and not folder.repo, folder)


def main():
    try:
        setup()
        boundary()
        claude()
        codex()
        opencode()
        titles()
    finally:
        shutil.rmtree(str(ROOT), ignore_errors=True)
    if FAILURES:
        print("\n{} failed: {}".format(len(FAILURES), ", ".join(FAILURES)))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
