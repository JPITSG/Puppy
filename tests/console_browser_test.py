#!/usr/bin/env python3
"""Real console profiles, embedded browser input, and anonymous screenshots.

Uses host Chromium through Puppy's debugging-pipe driver; no dependencies,
engine turns, or external services. --screenshots refreshes assets/ - the five
console captures and the four Timeouts panel previews docs/timeouts.md links -
and --serve keeps the demo open for interactive review (mira / preview-password).
"""
import argparse
import asyncio
import base64
from contextlib import ExitStack
import json
import math
import os
import re
from pathlib import Path
import shlex
import shutil
import socket
import stat
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from tests.scratch import private_root
ROOT = private_root("console-")
os.environ["PUPPY_DATA"] = str(ROOT / "data")

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from puppy import agent_notes, auth, backends, browser, config, db, host_metrics, notices, runner, search, session_directories, session_git, session_tasks, session_aliases, terminal, token_usage, uploads, workspaces
from puppy import web as webui
from puppy.drivers import all_drivers, get_driver

# Git's own discovery, for the lanes that work in a real scratch repository
# while the demo's invented projects are answered from DEMO_GIT.
REAL_GIT_INSPECT = session_git.inspect


async def engines(*args, **kwargs):
    observed = time.time()
    return [{**webui._engine_choices(driver), "installed": True, "auth": "ok",
             "version": "", "model_catalog_loaded": True,
             **({"usage_monitor": {"version": 1,
                 "provider": "demo-" + driver.key, "account": "a" * 64,
                 "bucket": "week", "window_minutes": 10080,
                 "sample": {"used_percent": 31 if driver.key == "claude" else 74,
                            "observed_at": observed, "resets_at": observed + 86400}}}
                if driver.key in ("claude", "codex") else {}),
             "model_options": [{"value": "", "label": "Default",
                                "effort_options": [{"value": "", "label": "Default"}]}]}
            for driver in all_drivers()]


# The Git marks of the invented projects. The node's own discovery would
# find no such directories, so its cache is seeded with these answers and
# every later look (the worker's pass, a focus refresh, the sheet's read)
# is answered from here. The garden is the heads-up: work its owner has
# not committed or pushed, with the rundown its tooltip reads and the paths
# and the commit its sheet lists; the atlas has no remote to push to; the
# notes are no repository.
DEMO_GIT = {"/home/mira/projects/" + folder: dict(record) for folder, record in (
    ("harbor", {"repo": True, "changes": 0, "unpushed": 0, "branch": "main",
                "staged": 0, "unstaged": 0, "untracked": 0, "conflicts": 0}),
    ("garden", {"repo": True, "changes": 3, "unpushed": 1, "branch": "main",
                "staged": 1, "unstaged": 1, "untracked": 1, "conflicts": 0}),
    ("atlas", {"repo": True, "changes": 0, "unpushed": None, "branch": "main",
               "staged": 0, "unstaged": 0, "untracked": 0, "conflicts": 0}),
    ("notes", {"repo": False}),
    ("harbor-task", {"repo": True, "changes": 2, "unpushed": 0}))}
# What the sheet lists behind those counts, per project.
DEMO_GIT_DETAIL = {"/home/mira/projects/" + folder: dict(detail) for folder, detail in (
    ("harbor", {"head": "9b1d2e4c" * 5, "upstream": "origin/main", "ahead": 0, "behind": 0,
                "remotes": ["origin"], "push_to": "origin/main", "paths": [], "commits": [],
                "more_paths": 0, "more_commits": 0}),
    ("garden", {"head": "4f2c9ab7" * 5, "upstream": "origin/main", "ahead": 1, "behind": 2,
                "remotes": ["origin"], "push_to": "origin/main",
                "paths": [{"kind": "staged", "code": "M.", "path": "src/planner.css"},
                          {"kind": "unstaged", "code": ".M", "path": "src/beds.js"},
                          {"kind": "untracked", "code": "??", "path": "notes/spring.md"}],
                "commits": [{"hash": "4f2c9ab", "subject": "Shade map for the north beds",
                             "author": "Mira Holt", "at": time.time() - 7200}],
                "more_paths": 0, "more_commits": 0}),
    ("atlas", {"head": "c07e5a19" * 5, "upstream": None, "ahead": None, "behind": None,
               "remotes": [], "push_to": None, "paths": [], "commits": [],
               "more_paths": 0, "more_commits": 0}))}


# The short log behind the sheet's History, per project: the garden's runs
# to 250 commits so the list pages, and its newest subject is long enough
# to wrap in the box. The commits stand an hour apart down from a fixed
# moment (2026-09-14 08:30 UTC), so the lane can say what each row's stamp
# must read.
DEMO_GIT_LOG = {"/home/mira/projects/harbor": 3, "/home/mira/projects/garden": 250,
                "/home/mira/projects/atlas": 12}
DEMO_GIT_LOG_AT = 1789374600
DEMO_GIT_LONG_SUBJECT = ("Shade map for the north beds, with the irrigation lines redrawn so every "
                         "raised bed drains toward the path and nothing pools by the shed door")


def demo_log(cwd, skip, limit):
    total = DEMO_GIT_LOG.get(str(cwd))
    if total is None:
        raise session_git.GitRefused("fatal: not a git repository (or any of the parent directories): .git")
    commits = []
    for at in range(skip, min(total, skip + limit)):
        commits.append({"hash": "{:07x}".format(0x4f2c9ab - at), "author": "Mira Holt",
                        "subject": DEMO_GIT_LONG_SUBJECT if at == 0 else "Entry {}".format(total - at),
                        "at": DEMO_GIT_LOG_AT - 3600 * at})
    return {"total": total, "skip": skip, "commits": commits, "more": skip + len(commits) < total}


# The invented token history behind the Token usage sheet: sixty days of the
# preview sessions' turns, quieter at weekends, each on its engine's invented
# model - every third day on its second model instead, so no day uses them
# all, and a helper model beside it on some turns - plus a title job now and
# then. Deterministic, so the lane can say what the sheet must show.
DEMO_USAGE_DAYS = 60
DEMO_USAGE_MODELS = {"claude": ("preview-standard", "preview-extended"),
                     "codex": ("preview-swift", "preview-deep"), "opencode": ("vendor/preview-open",)}


def demo_token_usage(now=None):
    now = now or time.time()
    sessions = [row for row in db.list_sessions() if not session_tasks.record(row["id"])]
    rows = []
    today = time.localtime(now)

    def midnight(back):
        # mktime normalises the day, across a month's end or a DST change
        return time.mktime((today.tm_year, today.tm_mon, today.tm_mday - back, 0, 0, 0, 0, 0, -1))

    for day in range(DEMO_USAGE_DAYS):
        # every day's work inside that local day and never after now, so a
        # chart of the last N days has N columns at any hour, midnight included
        back = DEMO_USAGE_DAYS - 1 - day
        start = midnight(back)
        room = min(midnight(back - 1), now) - start
        weekday = time.localtime(start).tm_wday
        weight = 0.35 if weekday >= 5 else 1.0
        for index, session in enumerate(sessions):
            turns = int((3 + (day * 7 + index * 5) % 6) * weight)
            engine = session["engine"]
            models = DEMO_USAGE_MODELS.get(engine, ("preview-standard",))
            for turn in range(turns):
                at = start + room * (2 + (turn * 5 + index) % 9) / 12
                model = models[-1] if day % 3 == 0 else models[0]
                scale = 1 + ((day * 13 + turn * 7 + index * 3) % 10) / 4
                ref = "turn:{}:{}".format(session["id"], day * 100 + turn)
                amounts = {"input": int(900 * scale), "output": int(14000 * scale),
                           "cache_read": int(420000 * scale), "cache_write": int(9000 * scale),
                           "reasoning": int(5000 * scale) if engine != "claude" else 0}
                rows.append(token_usage._row(ref, at, session["id"], "turn", engine, model,
                                             amounts))
                if engine == "claude" and turn % 3 == 0:
                    rows.append(token_usage._row(ref, at, session["id"], "turn", engine,
                                                 "preview-helper", {"input": 2400, "output": 300,
                                                 "cache_read": 0, "cache_write": 0, "reasoning": 0}))
        if day % 4 == 0:
            rows.append(token_usage._row("spawn:title{}:{}".format(day, int(start)), start + room / 2,
                                         None, "title", "claude", "preview-helper",
                                         {"input": 600, "output": 20, "cache_read": 0,
                                          "cache_write": 0, "reasoning": 0}))
    token_usage.store(rows)
    return rows


def demo_git(cwd, listing=False):
    record = dict(DEMO_GIT.get(str(cwd), {"repo": False}), checked_at=time.time())
    if listing and record["repo"] is True:
        record["root"] = str(cwd)
        if str(cwd) in DEMO_GIT_DETAIL:
            record["detail"] = dict(DEMO_GIT_DETAIL[str(cwd)])
    return record


async def fixture():
    config.load()
    config.set_value("instance_name", "Studio")
    config.set_value("sessions.default_cwd", "/home/mira/projects")
    db.connect()
    auth.create_user("mira", "preview-password")
    sid = db.create_session("Harbor dashboard", "claude", "/home/mira/projects/harbor", "", "", "", "default")
    for name, engine, folder in [("Release checklist", "codex", "harbor"),
                                  ("Garden planner", "opencode", "garden"),
                                  ("API cleanup", "claude", "atlas"),
                                  ("Weekend notes", "codex", "notes")]:
        db.create_session(name, engine, "/home/mira/projects/" + folder, "", "", "", "default")
    db.meta_set(session_aliases.PREFIX + "A7K2", {"format": 1, "ref": db.node_uuid() + "/2"})
    db.bump_session_to_top(sid)
    # Real task rows keep the shared task-strip renderer in every preview.
    # Only their status is simulated; no engine or project operation runs.
    for name in ("Card spacing", "Phone navigation"):
        tid = db.create_session(name, "codex", "/home/mira/projects/harbor-task", "", "", "", "default",
                                workspace_kind="temporary")
        session_tasks._save(tid, {"format": 1, "parent": sid,
            "request_id": "preview-task-" + str(tid), "prompt": name,
            "context": "", "base": "0" * 40, "created_at": time.time(),
            "outcome": "pending", "summary": "", "completed_at": 0,
            "applied_at": 0, "result_seq": 0})
        runner.hub(tid).status = "running"
        db.touch_session(tid, status="running")
    events = [
        ("user", {"text": "Make the dashboard easier to scan on a phone. Keep the activity feed and simplify the cards. Use @Session-Release-checklist-A7K2 for context."}),
        ("assistant", {"text": "I’ll check the card layout and navigation first, then test the narrow-screen view."}),
        ("tool_use", {"tool_use_id": "demo-read", "tool": "Read", "input": {"file_path": "/home/mira/projects/harbor/src/dashboard.css"}}),
        ("tool_result", {"tool_use_id": "demo-read", "content": "Dashboard layout and shared card styles"}),
        ("assistant", {"text": "The cards share one layout rule. I can reduce the visual noise without changing how the activity feed works."}),
        ("tool_use", {"tool_use_id": "demo-edit", "tool": "Edit", "input": {"file_path": "/home/mira/projects/harbor/src/dashboard.css", "old_string": "gap: 24px;", "new_string": "gap: 16px;"}}),
        ("tool_result", {"tool_use_id": "demo-edit", "content": "Updated the shared card spacing"}),
        ("tool_use", {"tool_use_id": "demo-test", "tool": "Bash", "input": {"command": "npm test -- dashboard --viewport=phone --check=card-spacing,activity-feed,navigation"}}),
        ("tool_result", {"tool_use_id": "demo-test", "content": "Command running in background"}),
        ("info", {"subtype": "task", "status": "completed", "task_id": "demo-layout-check",
                  "tool_use_id": "demo-test", "text": "12 layout tests passed, including card spacing, the activity feed and phone navigation"}),
        ("info", {"subtype": "session_task", "task_id": 8,
                  "text": "Task started: Activity feed headings"}),
        ("info", {"subtype": "session_task", "task_id": 8,
                  "text": "Conflict resolution started in task: Activity feed headings. Review its updated changes before applying."}),
        ("info", {"subtype": "session_task", "task_id": 8,
                  "text": "Task changes applied: Activity feed headings", "files": "M\tsrc/dashboard.css"}),
        ("info", {"subtype": "interrupted", "text": "Turn interrupted by user"}),
        ("info", {"subtype": "model_switch", "text": "engine model changed: preview-standard → preview-extended"}),
        ("info", {"subtype": "compact", "trigger": "auto", "pre_tokens": 184200, "engine": "claude",
                  "text": "Context compacted · 184,200 tokens before"}),
        ("info", {"subtype": "workspace_move", "text": "Project moved from /home/mira/scratch/harbor to /home/mira/projects/harbor. The next turn starts fresh engine context with a transcript handoff."}),
        ("info", {"subtype": "workspace_move", "text": "Project moved from /home/mira/projects/harbor to /home/mira/projects/harbor-dashboard. The next turn starts fresh engine context with a transcript handoff."}),
        ("assistant", {"text": "The dashboard now uses consistent spacing and clearer card headings. The activity feed stays visible on smaller screens.\n\nAll 12 layout tests passed, including the phone navigation checks."}),
        ("result", {"ok": True, "duration_ms": 12400, "usage": {"input_tokens": 8400, "output_tokens": 1250}}),
    ]
    for kind, data in events:
        db.add_event(sid, kind, data)
    search.reconcile()
    demo_token_usage()
    for cwd in DEMO_GIT:
        session_git._store(cwd, demo_git(cwd))
        # Invented availability: one unavailable project demonstrates the
        # sidebar's red path without probing any real person's directories.
        session_directories._records[cwd] = not cwd.endswith("/notes")
    app = webui.build_app()
    app.on_startup.clear()
    app.on_shutdown.clear()
    app.on_cleanup.clear()
    # Even an accidental click in the interactive preview cannot run an engine.
    for session in db.list_sessions():
        runner.hub(session["id"]).send_message = lambda text: {"error": "Preview only"}
        runner.hub(session["id"]).send_loop = lambda text, iterations, configurations=None: {"error": "Preview only"}
    return app, sid


async def evaluate(instance, expression):
    result = await instance.call("Runtime.evaluate", {
        "expression": expression, "returnByValue": True, "awaitPromise": True,
        "userGesture": True}, session=instance.page_session)
    if result.get("exceptionDetails"):
        raise AssertionError(result["exceptionDetails"])
    return result.get("result", {}).get("value")


async def evaluate_in(instance, session, expression):
    """evaluate() on a page other than the one the managed browser shows."""
    result = await instance.call("Runtime.evaluate", {
        "expression": expression, "returnByValue": True, "awaitPromise": True,
        "userGesture": True}, session=session)
    if result.get("exceptionDetails"):
        raise AssertionError(result["exceptionDetails"])
    return result.get("result", {}).get("value")


async def until(instance, expression):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if await evaluate(instance, expression):
            return
        await asyncio.sleep(.03)
    raise AssertionError("browser condition timed out: " + expression)


def settle_viewports(instance):
    """An emulated size reaches the page after the CDP call returns, and its
    resize event - which closes every open menu and float - a frame after
    that, so a press made at once can open a menu the late resize then shuts.
    Every size change on the console page returns once the page has the size
    and two frames have passed (a phone's layout width can differ from the
    device's, so a size the page never reports only costs the wait)."""
    call = instance.call

    async def settled(method, params=None, **kwargs):
        answer = await call(method, params, **kwargs)
        if method == "Emulation.setDeviceMetricsOverride" and \
                kwargs.get("session") == instance.page_session:
            end = time.monotonic() + 2
            expected = "innerWidth===%d && innerHeight===%d" % (params["width"], params["height"])
            while time.monotonic() < end and not await evaluate(instance, expected):
                await asyncio.sleep(.03)
            await evaluate(instance, """new Promise(r=>{ setTimeout(r,500,true);
                requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))); })""")
        return answer

    instance.call = settled


async def open_console(instance, url, sid):
    await instance.ensure_started()
    settle_viewports(instance)
    await instance.call("Page.navigate", {"url": url}, session=instance.page_session)
    await until(instance, "typeof fetch === 'function' && location.pathname === '/' && document.querySelector('input') !== null")
    await evaluate(instance, "fetch('/api/auth/login', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'mira',password:'preview-password'})}).then(r=>r.json())")
    await instance.call("Page.reload", session=instance.page_session)
    await until(instance, "typeof state !== 'undefined' && state.sessions.length > 0")
    startup = await evaluate(instance, """performance.getEntriesByType('resource').map(e => ({
        path:new URL(e.name).pathname, encoded:e.encodedBodySize, decoded:e.decodedBodySize}))""")
    assert not any(entry["path"] == "/api/auth/status" for entry in startup), startup
    assert not any("/static/vendor/" in entry["path"] and entry["path"].endswith((".js", ".css"))
                   for entry in startup), startup
    for path in ("/static/app.js", "/static/app.css", "/api/state"):
        entries = [entry for entry in startup if entry["path"] == path]
        assert len(entries) == 1 and 0 < entries[0]["encoded"] < entries[0]["decoded"], (path, entries)
    await evaluate(instance, "openSessionTab(0," + str(sid) + ",state.sessions.find(s=>s.id===" + str(sid) + ")); window.demoView=state.views['s:0:" + str(sid) + "'].activeView(); true")
    await until(instance, "!!demoView.sharedDraft && demoView.draftReady")
    libraries = await evaluate(instance, """performance.getEntriesByType('resource')
        .map(e => new URL(e.name).pathname).filter(p => p.includes('/static/vendor/') && /\.(js|css)$/.test(p)).sort()""")
    assert libraries == ["/static/vendor/marked.min.js", "/static/vendor/purify.min.js"], libraries
    assert await evaluate(instance, """(() => {
        const box = document.createElement('div');
        box.innerHTML = md('**Formatted** <img onerror="bad()"><script>bad()</script>');
        return box.querySelector('strong').textContent === 'Formatted' &&
            !box.querySelector('script, [onerror]') && typeof Terminal === 'undefined';
    })()""")
    print("PASS: compressed one-request startup without vendor libraries; first chat loads only the parser and sanitizer", flush=True)


async def lazy_assets_checks(console, sid):
    """Two first-use terminal panes, a failed download/retry, and reload restore."""
    tabs, terminals = [], []
    command = shlex.join([sys.executable, str(BASE / "tests/terminal_latency_bench.py"), "--child", "--screen"])
    await console.call("Network.enable", session=console.page_session)
    await console.call("Network.setBlockedURLs", {"urls": ["*vendor/xterm.min.js*"]}, session=console.page_session)
    try:
        tabs = await evaluate(console, "[1, 2].map(() => openTermTab(0, %s, null, %s).id)" %
                              (json.dumps(command), json.dumps(str(ROOT))))
        await until(console, """%s.every(id => {
            const v = state.views[id], b = v.root.querySelector('.term-dead-new');
            return b && b.textContent === 'Retry' && !b.disabled && !v.term && !v.tab.terminalId;
        })""" % json.dumps(tabs))
        await console.call("Network.setBlockedURLs", {"urls": []}, session=console.page_session)
        await evaluate(console, """%s.forEach(id => state.views[id].root.querySelector('.term-dead-new').click()); true""" % json.dumps(tabs))
        try:
            await until(console, "%s.every(id => !!state.views[id].dataSub)" % json.dumps(tabs))
        except AssertionError:
            print(await evaluate(console, "%s.map(id => {const v=state.views[id]; return {id, loading:v.loadingLibraries, term:!!v.term, ws:v.ws && v.ws.readyState, reason:v.deadReason};})" % json.dumps(tabs)), flush=True)
            raise
        terminals = await evaluate(console, "%s.map(id => state.views[id].tab.terminalId)" % json.dumps(tabs))
        assert len(set(terminals)) == 2, terminals
        resources = await evaluate(console, """performance.getEntriesByType('resource')
            .filter(e => e.encodedBodySize > 0 && /vendor\\/(xterm|addon-fit)/.test(e.name))
            .map(e => new URL(e.name).pathname).sort()""")
        assert resources == ["/static/vendor/addon-fit.min.js", "/static/vendor/xterm.css",
                             "/static/vendor/xterm.min.js"], resources
        assert await evaluate(console, """(() => {
            const sheets = [...document.querySelectorAll('link[rel="stylesheet"]')].map(n => new URL(n.href).pathname);
            return sheets.indexOf('/static/vendor/xterm.css') < sheets.indexOf('/static/auth.css');
        })()""")
        await console.call("Page.reload", session=console.page_session)
        await until(console, """typeof state !== 'undefined' && state.views[%s] && !!state.views[%s].dataSub""" %
                    (json.dumps(tabs[-1]), json.dumps(tabs[-1])))
        assert await evaluate(console, "state.views[%s].tab.terminalId" % json.dumps(tabs[-1])) == terminals[-1]
        restored = await evaluate(console, """performance.getEntriesByType('resource')
            .map(e => new URL(e.name).pathname).filter(p => /vendor\\/(xterm|addon-fit)/.test(p)).sort()""")
        assert restored == resources, restored
        print("PASS: first-use terminal assets shared by two panes, failed download retries without starting a shell, CSS order and restored terminal IDs", flush=True)
    finally:
        await console.call("Network.setBlockedURLs", {"urls": []}, session=console.page_session)
        await evaluate(console, "%s.forEach(id => closeTab(id)); activateTab('s:0:%d'); "
                       "window.demoView=state.views['s:0:%d'].activeView(); true" % (json.dumps(tabs), sid, sid))
        for terminal_id in terminals:
            await terminal.manager().close(terminal_id, "test finished")
        await until(console, "!!demoView.sharedDraft && demoView.draftReady")


async def type_text(instance, text):
    await evaluate(instance, "demoView.composer.ta.focus()")
    await instance.call("Input.insertText", {"text": text}, session=instance.page_session)


async def narrow_composer_checks(instance, capture=False):
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1,
        "mobile": False}, session=instance.page_session)
    await evaluate(instance, """openSearchTab(null, 'dashboard');
        splitTabIntoPane('s:0:1', workspacePaneForTab('search').id, 'left');
        demoView.status = 'running';
        demoView.setSteeringState({supported:true, ready:true, turn_id:'layout-test'});
        demoView.setSideQuestionState({supported:true, ready:true, turn_id:'layout-test'});
        demoView.updateRunState(); true""")
    try:
        for theme in ("dark", "light"):
            # The reported width, a smaller pane requiring wrapping, then a
            # wide pane that must regain its text labels without a reload.
            for ratio in (.27, .15, .7):
                await evaluate(instance, """applyTheme(%s); state.layout.ratio=%s; renderTabs();
                    (() => {const split=$('workspace-tree').firstElementChild;
                        applySplitRatio(state.layout, split.children[0], split.children[2], split.children[1]);})(); true""" %
                               (json.dumps(theme), ratio))
                await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                result = await evaluate(instance, """(() => {
                    const v = demoView, box = v.composer.box.getBoundingClientRect();
                    const buttons = [v.askBtn, v.steerBtn, v.queueBtn, v.sendBtn];
                    return {buttons:buttons.map(b => {
                        const r = b.getBoundingClientRect();
                        const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
                        return {label:b.getAttribute('aria-label'), width:r.width,
                            inside:r.left>=box.left && r.right<=box.right &&
                                r.top>=box.top && r.bottom<=box.bottom,
                            hittable:!!hit && b.contains(hit)};
                    }), choices:[...v.root.querySelectorAll('.composer-enter-choice')].map(n=>!!n.getBoundingClientRect().width),
                    compact:getComputedStyle(v.askBtn.querySelector('.composer-action-label')).display==='none',
                    wrapped:v.sendBtn.getBoundingClientRect().top>v.composerMetaViewport.getBoundingClientRect().top};
                })()""")
                assert all(b["width"] > 0 and b["inside"] and b["hittable"]
                           for b in result["buttons"]), (theme, ratio, result)
                assert result["compact"] == (ratio < .7), result
                assert result["choices"] == [ratio == .7, ratio == .7], result
                if ratio == .15:
                    assert result["wrapped"], result
                if capture and ratio == .27:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("composer-narrow-fixed-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
    finally:
        await evaluate(instance, """demoView.status='idle';
            demoView.setSteeringState({}); demoView.setSideQuestionState({});
            demoView.updateRunState(); closeTab('search'); applyTheme('dark'); true""")
    print("PASS: narrow desktop running controls stay visible and clickable, wrap when needed, and regain wide labels in both themes", flush=True)


async def composer_enter_checks(instance, capture=False):
    await evaluate(instance, """window.enterProbe={steer:demoView.steer,submit:demoView.submit,
        saved:lsGet('puppy.composer.enter-action'),calls:[]};
        demoView.steer=()=>enterProbe.calls.push('steer');
        demoView.submit=()=>enterProbe.calls.push('queue');
        lsDel('puppy.composer.enter-action');
        demoView.status='running';
        demoView.setSteeringState({supported:true,ready:true,turn_id:'enter-test'});
        demoView.updateRunState(); true""")
    try:
        for width in (1440, 700, 390):
            for scale in (1, 2):
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": 900 if width == 1440 else 844,
                    "deviceScaleFactor": scale, "mobile": width != 1440},
                    session=instance.page_session)
                for theme in ("dark", "light"):
                    await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); true")
                    result = await evaluate(instance, """(() => {
                        const actions=demoView.composer.enterActions;
                        return actions.map(({button,input})=>{
                            const b=button.getBoundingClientRect(), r=input.getBoundingClientRect();
                            const label=button.querySelector('.composer-action-label');
                            const text=label.getBoundingClientRect();
                            const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
                            const target=input.parentNode.getBoundingClientRect();
                            return {shown:!!r.width,textShown:!!text.width,hit:hit===input,
                                target:target.width,mark:r.width,
                                top:r.top-b.top,right:b.right-r.right,
                                centered:Math.abs(text.top+text.height/2-b.top-b.height/2)<.1,
                                trimmed:getComputedStyle(label).textBoxTrim==='trim-both'};
                        });
                    })()""")
                    for row in result:
                        assert row["shown"] == row["textShown"] == (width == 1440), result
                        if row["shown"]:
                            assert row["hit"] and row["target"] >= 24 and row["mark"] == 12, result
                            assert 0 <= row["top"] <= 4 and 0 <= row["right"] <= 4, result
                            assert row["centered"] and row["trimmed"], result
                    if capture and width == 1440 and scale == 2:
                        clip = await evaluate(instance, """(() => {
                            const r=demoView.composerRow.getBoundingClientRect();
                            return {x:r.x,y:r.y-4,width:r.width,height:r.height+8,scale:2};
                        })()""")
                        shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": clip},
                                                   session=instance.page_session)
                        (BASE / "data" / ("composer-enter-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
        # Native click and keyboard events: choosing is not sending, Space
        # preserves exactly one checkbox, and Enter dispatches the chosen action.
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
        point = await evaluate(instance, """(() => {
            const input=demoView.composer.enterActions[0].input, r=input.getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2};
        })()""")
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {
                "type": kind, **point, "button": "left", "clickCount": 1}, session=instance.page_session)
        assert await evaluate(instance, "enterProbe.calls.length===0 && demoView.composer.enterActions[0].input.checked && !demoView.composer.enterActions[1].input.checked")
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {
                "type": kind, "key": " ", "code": "Space", "windowsVirtualKeyCode": 32}, session=instance.page_session)
        assert await evaluate(instance, "enterProbe.calls.length===0 && demoView.composer.enterActions[0].input.checked")
        await evaluate(instance, "demoView.composer.ta.focus(); true")
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {
                "type": kind, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}, session=instance.page_session)
        assert await evaluate(instance, "JSON.stringify(enterProbe.calls)==='[\"steer\"]'")
    finally:
        await evaluate(instance, """demoView.steer=enterProbe.steer; demoView.submit=enterProbe.submit;
            if(enterProbe.saved===null) lsDel('puppy.composer.enter-action');
            else lsSet('puppy.composer.enter-action',enterProbe.saved);
            demoView.status='idle'; demoView.setSteeringState({}); demoView.updateRunState();
            delete window.enterProbe; applyTheme('dark'); true""")
    print("PASS: Enter checkboxes are exclusive, clickable and keyboard usable; hidden on compact buttons; labels centered in both themes at 1x/2x", flush=True)


async def context_menu_checks(instance, capture=False):
    await evaluate(instance, """window.menuTestLinks=state.workspaceLinks;
        state.workspaceLinks=[{id:999, exec_backend:0, session_id:1,
            ws_backend:0, ws_name:'Atlas', root:'/home/mira/projects/harbor'}];
        window.menuTestSession={...demoView.session, has_native:true,
            workspace:{root:'/home/mira/projects/harbor', node:'Atlas'}}; true""")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone"),
                                    (390, 360, "short")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                # Let the resize event dismiss old floats before opening this menu.
                await evaluate(instance, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                result = await evaluate(instance, """(() => {
                    if (innerWidth<=900) $('app').classList.add('side-open');
                    sessionContextMenu({preventDefault(){}, stopPropagation(){},
                        clientX:150, clientY:innerHeight-20}, 0, menuTestSession);
                    const menu=document.querySelector('.menu.dyn');
                    const r=menu.getBoundingClientRect();
                    const buttons=[...menu.querySelectorAll('button')];
                    const reach=b => {
                        b.scrollIntoView({block:'nearest'});
                        const q=b.getBoundingClientRect();
                        const hit=document.elementFromPoint(q.x+q.width/2,q.y+q.height/2);
                        return !!hit && b.contains(hit);
                    };
                    return {inside:r.left>=8 && r.top>=8 && r.right<=innerWidth-8 && r.bottom<=innerHeight-8,
                        scrolls:menu.scrollHeight>menu.clientHeight,
                        first:reach(buttons[0]),
                        archive:reach(buttons.find(b=>b.textContent==='Archive')),
                        last:reach(buttons.find(b=>b.textContent==='Delete session'))};
                })()""")
                assert result["inside"] and result["first"] and result["archive"] and result["last"], result
                assert result["scrolls"] == (name == "short"), result
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("context-menu-fixed-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
                assert await evaluate(instance, """(() => {
                    const menu=document.querySelector('.menu.dyn');
                    [...menu.querySelectorAll('button')].find(b=>b.textContent==='Dot color').click();
                    const picker=document.querySelector('.menu.color-menu');
                    const r=picker.getBoundingClientRect();
                    return picker.querySelectorAll('.swatch').length>0 &&
                        r.left>=8 && r.top>=8 && r.right<=innerWidth-8 && r.bottom<=innerHeight-8;
                })()""")
                await evaluate(instance, "closeAllMenus(null); closeDrawer(); true")
    finally:
        await evaluate(instance, """closeAllMenus(null); closeDrawer();
            state.workspaceLinks=menuTestLinks; delete window.menuTestLinks;
            delete window.menuTestSession; applyTheme('dark'); true""")
    print("PASS: session menus and color pickers fit desktop, phone and short screens; Archive/Delete remain reachable in both themes", flush=True)


async def workspace_footer_checks(instance, capture=False):
    await evaluate(instance, "window.footerTestLinks=state.workspaceLinks; true")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone"), (320, 640, "narrow")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                for backend in ("Atlas", "Garden laptop", "Garden-" + "workstation" * 8):
                    await evaluate(instance, """(() => {
                        const backend=%s;
                        state.workspaceLinks=[{id:999, exec_backend:0, session_id:1,
                            ws_backend:0, ws_name:backend, exec_name:'Studio',
                            root:'/home/mira/projects/harbor', state:'ok', conflicts:[]}];
                        modalWorkspaceLink(0, {...demoView.session,
                            workspace:{root:'/home/mira/projects/harbor', node:backend}});
                    })()""" % json.dumps(backend))
                    await evaluate(instance, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                    result = await evaluate(instance, """(() => {
                        const modal=document.querySelector('.ws-link-modal');
                        const buttons=[...modal.querySelectorAll('.m-btns .btn:not(.hidden)')];
                        let previous=null;
                        return modal.scrollWidth<=modal.clientWidth && buttons.length===3 && buttons.every(b=>{
                            b.scrollIntoView({block:'nearest'});
                            const r=b.getBoundingClientRect();
                            const range=document.createRange();range.selectNodeContents(b);
                            const text=range.getBoundingClientRect();
                            const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
                            const fits=text.left>=r.left+14 && text.right<=r.right-14 &&
                                text.top>=r.top && text.bottom<=r.bottom && b.contains(hit);
                            const separated=!previous || r.top>=previous.bottom || r.left>=previous.right;
                            previous=r;
                            return fits && separated;
                        });
                    })()""")
                    assert result, (width, theme, backend)
                    if capture and backend == "Garden laptop":
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                                   session=instance.page_session)
                        (BASE / "data" / ("workspace-footer-fixed-" + name + "-" + theme + ".png")).write_bytes(
                            base64.b64decode(shot["data"]))
                    await evaluate(instance, "document.querySelector('#wsl-close').click(); true")
    finally:
        await evaluate(instance, """document.querySelector('#wsl-close')?.click();
            state.workspaceLinks=footerTestLinks; delete window.footerTestLinks;
            applyTheme('dark'); true""")
    print("PASS: linked workspace footer labels fit and actions remain reachable with short and long backend names on desktop and phones in both themes", flush=True)


async def new_session_choices_checks(instance, capture=False):
    await evaluate(instance, "window.savedNativeChoices=prefersNativeChoices; true")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone"), (320, 640, "narrow")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            for native in (False, True):
                await evaluate(instance, "prefersNativeChoices=()=>%s; true" % json.dumps(native))
                for theme in ("dark", "light"):
                    await evaluate(instance, "applyTheme(%s); modalNewSession(0)" % json.dumps(theme))
                    await until(instance, "document.querySelector('#ns-model').options.length>0 && document.querySelector('#ns-perm').options.length>0")
                    await evaluate(instance, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                    result = await evaluate(instance, """(() => {
                        const modal=document.querySelector('.new-session-modal');
                        const row=modal.querySelector('.field-row');
                        row.scrollIntoView({block:'nearest'});
                        const r=row.getBoundingClientRect();
                        return modal.scrollWidth<=modal.clientWidth && [...row.querySelectorAll('select')].every(s=>{
                            const b=s._choiceControl?.button || s;
                            const q=b.getBoundingClientRect();
                            const hit=document.elementFromPoint(q.x+q.width/2,q.y+q.height/2);
                            return q.left>=r.left && q.right<=r.right+1 && q.width>0 && b.contains(hit);
                        });
                    })()""")
                    assert result, (width, native, theme)
                    if capture:
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                                   session=instance.page_session)
                        mode = "touch" if native else "mouse"
                        (BASE / "data" / ("new-session-fixed-" + name + "-" + mode + "-" + theme + ".png")).write_bytes(
                            base64.b64decode(shot["data"]))
                    if not native:
                        for field in ("model", "effort", "perm"):
                            assert await evaluate(instance, """(() => {
                                const c=document.querySelector('#ns-%s')._choiceControl;
                                c.button.click();
                                const r=c.menu.getBoundingClientRect();
                                const fits=r.left>=8 && r.right<=innerWidth-8 && r.top>=8 && r.bottom<=innerHeight-8;
                                closeChoiceMenu(true);return fits;
                            })()""" % field), (width, theme, field)
                    await evaluate(instance, "document.querySelector('#ns-cancel').click(); true")
    finally:
        await evaluate(instance, """document.querySelector('#ns-cancel')?.click();
            prefersNativeChoices=savedNativeChoices; delete window.savedNativeChoices;
            applyTheme('dark'); true""")
    print("PASS: New session model, effort and permission controls fit desktop and narrow windows with mouse and touch choices in both themes", flush=True)


async def model_alias_checks(instance):
    from puppy.drivers.claude import parse_model_catalog

    driver = next(item for item in all_drivers() if item.key == "claude")
    models = parse_model_catalog([
        {"value": "default", "displayName": "Default"},
        {"value": "fable", "displayName": "Fable", "resolvedModel": "claude-fable-5-1",
         "supportedEffortLevels": ["high", "max"]},
    ])
    saved = dict(config.get("engines.defaults.claude"))

    async def alias_engines(*args, **kwargs):
        payload = await engines()
        for engine in payload:
            if engine["key"] == "claude":
                engine["model_options"] = models
        return payload

    try:
        config.set_value("engines.defaults.claude", {
            "model": "fable[1m]", "effort": "max", "permission_mode": "auto"})
        with patch.object(driver, "model_options", return_value=models), \
                patch.object(driver, "model_catalog_loaded", return_value=True), \
                patch.object(webui, "_engines_payload", alias_engines):
            await evaluate(instance, "(async()=>{rememberEnginePayload(0, await api(0,'engines')); return true})()")
            for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1,
                    "mobile": width < 900}, session=instance.page_session)
                for prefix, opening, wrap in [
                    ("nt", "modalNewTask(state.views['s:0:1'])", "nt-model-custom-wrap"),
                    ("ns", "modalNewSession()", "ns-model-custom-wrap"),
                    ("ed", "modalEngineDefaults(0,'claude')", "ed-custom-wrap"),
                ]:
                    await evaluate(instance, opening + "; true")
                    await until(instance, "document.querySelector('#%s-model')?.value==='fable[1m]'" % prefix)
                    result = await evaluate(instance, """(() => {
                        const select=document.querySelector('#%s-model');
                        return [select.selectedOptions[0].textContent,
                            document.querySelector('#%s-effort').value,
                            document.querySelector('#%s').classList.contains('hidden'),
                            [...select.options].filter(o=>o.textContent==='Fable').length];
                    })()""" % (prefix, prefix, wrap))
                    assert result == ["Fable", "max", True, 1], (name, prefix, result)
                    if prefix == "nt":
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                                   session=instance.page_session)
                        (BASE / "data" / ("fable-task-" + name + ".png")).write_bytes(
                            base64.b64decode(shot["data"]))
                    await evaluate(instance, "document.querySelector('#%s-cancel').click(); true" % prefix)
    finally:
        config.set_value("engines.defaults.claude", saved)
        await evaluate(instance, """(async()=>{
            document.querySelector('#nt-cancel,#ns-cancel,#ed-cancel')?.click();
            rememberEnginePayload(0, await api(0,'engines')); return true})()""")
    print("PASS: saved Fable context alias is named in New task, New session and Engine defaults on desktop and phone; request and Max effort preserved", flush=True)


async def context_window_checks(instance):
    """The real wrench, session route and history. No engine runs."""
    row = """[...document.querySelectorAll('.composer-choice-menu .choice-option')]
        .find(n => n._choiceValue === 'context-window')"""
    dialog = "document.querySelector('.context-window-modal')"

    async def click(selector):
        point = await evaluate(instance, """(() => {
            const r=document.querySelector(%s).getBoundingClientRect();
            return {x:r.left+r.width/2, y:r.top+r.height/2};
        })()""" % json.dumps(selector))
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    async def choose(value, phone):
        if phone:
            # The OS owns the native picker. Deliver its change to the select.
            await evaluate(instance, """(() => {const s=%s.querySelector('select');
                s.value=%s; s.dispatchEvent(new Event('change', {bubbles:true}))})()""" %
                           (dialog, json.dumps(value)))
        else:
            await click(".context-window-modal .choice-arrow")
            assert await evaluate(instance, "!!%s?.querySelector('.choice-button[aria-expanded=true]')" % dialog), \
                "The arrow should open the size list and leave the dialog open"
            await click('.choice-menu .choice-option[data-choice-value="%s"]' % value)
        assert await evaluate(instance, "%s?.querySelector('select').value===%s" % (dialog, json.dumps(value)))

    async def open_window(current=0):
        nonlocal cached
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            started.set()
            await release.wait()
            return offer

        # Hold the real session route open until the menu has painted.
        geometry = """(() => {
            const menu=(%s).closest('.choice-menu');
            return [menu.offsetLeft,menu.offsetTop,menu.offsetWidth,menu.offsetHeight,
                ...[...menu.querySelectorAll('button')].map(b=>b.offsetTop)];
        })()""" % row
        probe.side_effect = delayed
        try:
            await evaluate(instance, "windowView.composer.toolsButton.click()")
            await asyncio.wait_for(started.wait(), 5)
            await until(instance, "(%s)?.closest('.choice-menu').style.visibility==='visible'" % row)
            before = await evaluate(instance, geometry)
            assert await evaluate(instance, """(() => {
                const r=(%s), current=%d, cached=%d;
                const label=current ? current.toLocaleString() :
                    cached ? 'Default ('+cached.toLocaleString()+')' : 'Checking…';
                r.click();
                return r.disabled && Number(getComputedStyle(r).opacity)<1 && !%s &&
                    r.isConnected && r.textContent==='Context window · '+label &&
                    !!r.closest('.choice-menu').querySelector('button:enabled');
            })()""" % (row, current, cached, dialog))
            # A press on a different action may span the refresh. Intercept
            # its click so the fixture never actually runs the action.
            point = await evaluate(instance, """(() => {
                const other=(%s).closest('.choice-menu').querySelector('button:enabled');
                window.toolClicked=false;
                other.addEventListener('click', event=>{
                    event.stopImmediatePropagation();
                    window.toolClicked=true;
                }, {capture:true,once:true});
                const r=other.getBoundingClientRect();
                return {x:r.left+r.width/2,y:r.top+r.height/2,button:'left',clickCount:1};
            })()""" % row)
            await instance.call("Input.dispatchMouseEvent", dict(point, type="mousePressed"),
                                session=instance.page_session)
        finally:
            release.set()
            probe.side_effect = None
        await until(instance, "(%s)?.disabled===false" % row)
        after = await evaluate(instance, geometry)
        await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseReleased"),
                            session=instance.page_session)
        assert before == after, (current, cached, size, before, after)
        assert await evaluate(instance, "window.toolClicked"), "refresh swallowed a press"
        cached = size
        assert await evaluate(instance, """(() => {const r=(%s).getBoundingClientRect();
            return r.width>0 && r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight})()""" % row)
        assert await evaluate(instance, """(() => {
            const label=(%s).querySelector('.choice-option-label'), current=%d, size=%d;
            const value=current ? current.toLocaleString() : 'Default ('+size.toLocaleString()+')';
            return label.textContent==='Context window · '+value && label.scrollWidth<=label.clientWidth;
        })()""" % (row, current, size))
        await evaluate(instance, "(%s).click()" % row)
        await until(instance, "!!%s?.querySelector('form:not(.hidden)')" % dialog)
        assert await evaluate(instance, """(() => {
            const m=%s, s=m.querySelector('select'), face=m.querySelector('.choice-value');
            const label='Engine default · '+(%d).toLocaleString()+' tokens';
            return s.options[0].textContent===label && m.querySelector('.btn-pri').disabled &&
                (%d!==0 || (s.value==='0' && (!face || (face.textContent===label && face.scrollWidth<=face.clientWidth))));
        })()""" % (dialog, size, current))

    async def check_hint(visible):
        assert await evaluate(instance, """(() => {
            const hint=%s.querySelector('.hint').textContent;
            return hint.includes((%d).toLocaleString())===%s;
        })()""" % (dialog, detail, json.dumps(visible)))

    await evaluate(instance, "window.savedWindowNative=prefersNativeChoices; true")
    try:
        for sid, key, kind in ((1, "claude", "compaction"), (2, "codex", "context")):
            driver = get_driver(key)
            await evaluate(instance, "openSessionTab(0,%d,findSessionMeta(0,%d)); "
                           "window.windowView=sessionViewFor(0,%d); true" % (sid, sid, sid))
            await until(instance, "!!windowView?.draftReady")
            cached = 0
            size, detail = (1000000, 967000) if kind == "compaction" else (320000, 304000)
            offer = {"kind": kind, "minimum": 200000, "maximum": 1000000, "suggested": 500000,
                     "default_tokens": size,
                     "default_compact_at" if kind == "compaction" else "default_usable_tokens": detail}
            with patch.object(driver, "context_window_options", AsyncMock(return_value=offer)) as probe:
                for width, height, phone in ((1440, 900, False), (390, 844, True)):
                    await instance.call("Emulation.setDeviceMetricsOverride", {
                        "width": width, "height": height, "deviceScaleFactor": 1,
                        "mobile": phone}, session=instance.page_session)
                    for theme in ("light", "dark"):
                        await evaluate(instance, "applyTheme('%s'); prefersNativeChoices=()=>%s; true" %
                                       (theme, json.dumps(phone)))
                        await open_window()
                        await check_hint(True)
                        await choose("500000", phone)
                        await check_hint(False)
                        assert await evaluate(instance, "!%s.querySelector('.btn-pri').disabled" % dialog)
                        await click(".context-window-modal .m-btns button[type=button]")
                        await until(instance, "!%s" % dialog)
                        assert db.get_session(sid)["context_window"] == 0
                        # The next reply changes the default. The disabled
                        # label should still show the last verified value.
                        size, detail = (320000, 295000) if size == 1000000 else (1000000, 950000)
                        offer["default_tokens"] = size
                        offer["default_compact_at" if kind == "compaction" else "default_usable_tokens"] = detail
                        await open_window()
                        assert await evaluate(instance, "%s.querySelector('select').value==='0'" % dialog)
                        await choose("custom", phone)
                        assert await evaluate(instance, """(() => {
                            const m=%s, form=m.querySelector('form'), s=form.querySelector('select');
                            if(m.scrollWidth>m.clientWidth || m.scrollHeight>m.clientHeight ||
                               s.options.length!==4) return false;
                            const input=form.querySelector('input'), save=form.querySelector('.btn-pri');
                            input.value='1100000'; input.dispatchEvent(new Event('input'));
                            if(!save.disabled || !form.querySelector('.form-error:not(.hidden)')) return false;
                            input.value='412345'; input.dispatchEvent(new Event('input'));
                            return !save.disabled && input.offsetWidth && m.scrollWidth<=m.clientWidth &&
                                m.scrollHeight<=m.clientHeight && (m.textContent.includes('compacted')===%s);
                        })()""" % (dialog, json.dumps(kind == "compaction")))
                        if os.environ.get("WINDOW_SHOT"):
                            shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                                       session=instance.page_session)
                            Path(os.environ["WINDOW_SHOT"], "window-%s-%s-%s.png" %
                                 (key, width, theme)).write_bytes(base64.b64decode(shot["data"]))
                        await click(".context-window-modal .btn-pri")
                        await until(instance, "!%s && windowView.session.context_window===412345" % dialog)
                        assert db.get_session(sid)["context_window"] == 412345
                        await open_window(412345)
                        await check_hint(False)
                        assert await evaluate(instance, "%s.querySelector('input').value==='412345'" % dialog)
                        if not phone and theme == "light":
                            await evaluate(instance, "history.back()")
                            await until(instance, "!%s" % dialog)
                            await evaluate(instance, "history.forward()")
                            await until(instance, "%s?.querySelector('input').value==='412345'" % dialog)
                        await choose("0", phone)
                        await check_hint(True)
                        await click(".context-window-modal .btn-pri")
                        await until(instance, "!%s && windowView.session.context_window===0" % dialog)
                        assert db.get_session(sid)["context_window"] == 0
                probe.return_value = None
                await evaluate(instance, "windowView.composer.toolsButton.click()")
                await until(instance, "!(%s)" % row)
                await evaluate(instance, "windowView.composer.toolsButton.click()")
                probe.return_value = offer
                assert await evaluate(instance, "windowView.composer.toolsButton.click(); !(%s)" % row)
                await until(instance, "(%s)?.disabled===false" % row)
                await evaluate(instance, "windowView.composer.toolsButton.click()")
    finally:
        await evaluate(instance, "prefersNativeChoices=savedWindowNative; applyTheme('dark'); activateTab('s:0:1'); true")
        await instance.call("Emulation.clearDeviceMetricsOverride", {}, session=instance.page_session)
    print("PASS: stable wrench during context checks, cached sizes, clicks during refresh, picker, Cancel, "
          "validation, reset, Back/Forward and lost support on desktop and phone", flush=True)


async def engine_star_checks(instance, capture=False):
    """The composer's Permissions / Model / Effort lists star what new sessions
    start with (the engine defaults), in real layout over the node's own
    defaults route. A real click opens each list: every row leads with its
    star column, the starred row's glyph is filled in the accent, its ink
    stands where the row's text would begin, every label starts in one column
    and the Engine defaults footer in that column too, in both themes. A real
    click on a star saves that field on the node (the other two as saved) with
    the list kept open and the session's own choice untouched, Shift+Enter
    stars the row the keys are on, a model without the saved effort puts the
    effort back to the engine's own, and the effort list offers only levels
    the default model takes. The CLI's catalog is stubbed: no engine runs."""
    from puppy.drivers.claude import parse_model_catalog

    driver = next(item for item in all_drivers() if item.key == "claude")
    models = parse_model_catalog([
        {"value": "default", "displayName": "Default", "supportedEffortLevels": ["low", "high"]},
        {"value": "standard", "displayName": "Standard", "supportedEffortLevels": ["low", "medium", "high"]},
        {"value": "extended", "displayName": "Extended", "supportedEffortLevels": ["high", "max"]},
    ])
    saved = dict(config.get("engines.defaults.claude"))

    async def star_engines(*args, **kwargs):
        payload = await engines()
        for engine in payload:
            if engine["key"] == "claude":
                engine["model_options"] = models
        return payload

    async def press(expression):
        point = await evaluate(instance, """(() => {const r=(%s).getBoundingClientRect();
            return {x:r.left+r.width/2, y:r.top+r.height/2};})()""" % expression)
        await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseMoved"), session=instance.page_session)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    menu = "document.querySelector('.composer-choice-menu')"

    async def open_list(chip):
        await press("starView.root.querySelector('.mini.%s')" % chip)
        await until(instance, "!!%s && getComputedStyle(%s).visibility==='visible'" % (menu, menu))
        await evaluate(instance, "new Promise(resolve=>setTimeout(resolve,200))")
    row = lambda label: ("[...%s.querySelectorAll('.choice-option')].find(r => "
                         "r.querySelector('.choice-option-label')?.textContent === %s)" % (menu, json.dumps(label)))
    star = lambda label: "(%s).querySelector('.choice-star')" % row(label)
    measure = """(() => {
        const m=%s, rows=[...m.querySelectorAll('.choice-option')];
        const options=rows.filter(r=>r._choiceValue!==undefined), foot=rows.find(r=>r._choiceValue===undefined);
        const text=node=>{const range=document.createRange(); range.selectNodeContents(node); return range.getBoundingClientRect();};
        const probe=document.createElement('span'); probe.style.color='var(--acc2)'; m.append(probe);
        const accent=getComputedStyle(probe).color; probe.remove();
        const on=options.filter(r=>r.querySelector('.choice-star.on'));
        const glyph=on[0] && on[0].querySelector('.choice-star svg');
        return {
            first: options.every(r=>r.firstElementChild.classList.contains('choice-star')),
            on: on.map(r=>r.querySelector('.choice-option-label').textContent),
            filled: !!glyph && getComputedStyle(glyph.querySelector('path')).fill===accent &&
                getComputedStyle(on[0].querySelector('.choice-star')).color===accent &&
                getComputedStyle(on[0].querySelector('.choice-star')).opacity==='1',
            ink: glyph ? glyph.getBoundingClientRect().left + 1.3 - on[0].getBoundingClientRect().left : null,
            labels: [...new Set(options.map(r=>Math.round(text(r.querySelector('.choice-option-label')).left*2)/2))],
            foot: foot ? Math.round(text(foot).left*2)/2 : null,
            fits: m.scrollWidth<=m.clientWidth,
        };
    })()""" % menu

    try:
        config.set_value("engines.defaults.claude", {"permission_mode": "auto", "model": "standard", "effort": "low"})
        with patch.object(driver, "model_options", return_value=models), \
                patch.object(driver, "model_catalog_loaded", return_value=True), \
                patch.object(driver, "refresh_model_options", AsyncMock(return_value=None)), \
                patch.object(webui, "_engines_payload", star_engines):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
            # this headless Chromium has no fine pointer, which gives the
            # composer native selects; the lists are what a mouse gets
            await evaluate(instance, """(async()=>{
                window.savedNativeChoices=prefersNativeChoices; prefersNativeChoices=()=>false;
                rememberEnginePayload(0, await api(0,'engines'));
                await api(0,'sessions/1',{method:'PATCH',body:{permission_mode:'acceptEdits',model:'standard',effort:'medium'}});
                closeTab('s:0:1'); openSessionTab(0,1,findSessionMeta(0,1));
                window.starView=state.views['s:0:1'].activeView(); return true})()""")
            await until(instance, "starView.root.querySelector('button.mini.perm') && starView.session && "
                                  "starView.session.permission_mode==='acceptEdits'")
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                for chip, on in (("perm", "Auto"), ("model", "Standard"), ("effort", "Low")):
                    await open_list(chip)
                    m = await evaluate(instance, measure)
                    where = (theme, chip, m)
                    assert m["first"] and m["on"] == [on] and m["filled"] and m["fits"], where
                    assert 10.5 <= m["ink"] <= 12, where
                    assert len(m["labels"]) == 1 and m["foot"] == m["labels"][0], where
                    if capture:
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                        Path("/tmp/engine-stars-%s-%s.png" % (chip, theme)).write_bytes(base64.b64decode(shot["data"]))
                    await evaluate(instance, "closeAllMenus(); true")
            await evaluate(instance, "applyTheme('dark'); true")

            # a real click on a star: saved on the node, the list open, the
            # session's own choice left as it was
            await open_list("perm")
            await press(star("Plan"))
            await until(instance, "%s.classList.contains('on')" % star("Plan"))
            await until(instance, "[...document.querySelectorAll('.toast')].some(t=>t.textContent.includes("
                                  "'Claude Code defaults saved · new sessions start with Plan permissions'))")
            assert config.get("engines.defaults.claude") == {
                "permission_mode": "plan", "model": "standard", "effort": "low"}, config.get("engines.defaults.claude")
            assert await evaluate(instance, "!!%s && !%s.classList.contains('on') && "
                                  "starView.session.permission_mode==='acceptEdits' && "
                                  "%s.classList.contains('selected')" % (menu, star("Auto"), row("Accept edits")))

            # the keys: Shift+Enter on the row they are on
            await evaluate(instance, "(%s).focus(); true" % row("Auto"))
            for kind in ("keyDown", "keyUp"):
                await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter",
                                    "windowsVirtualKeyCode": 13, "modifiers": 8}, session=instance.page_session)
            await until(instance, "%s.classList.contains('on')" % star("Auto"))
            assert config.get("engines.defaults.claude")["permission_mode"] == "auto"
            assert await evaluate(instance, "!!%s && starView.session.permission_mode==='acceptEdits'" % menu)
            await evaluate(instance, "closeAllMenus(); true")

            # a model without the saved effort puts it back to the engine's own
            await open_list("model")
            await press(star("Extended"))
            await until(instance, "%s.classList.contains('on')" % star("Extended"))
            await until(instance, "[...document.querySelectorAll('.toast')].some(t=>t.textContent.includes("
                                  "'new sessions start with Extended · effort back to the engine'))")
            assert config.get("engines.defaults.claude") == {
                "permission_mode": "auto", "model": "extended", "effort": ""}, config.get("engines.defaults.claude")
            assert await evaluate(instance, "starView.session.model==='standard'")
            await evaluate(instance, "closeAllMenus(); true")

            # the effort list offers only what the default model takes
            await open_list("effort")
            offered = await evaluate(instance, """[...%s.querySelectorAll('.choice-option')]
                .filter(r=>r.querySelector('.choice-star svg')).map(r=>r.querySelector('.choice-option-label').textContent)""" % menu)
            assert offered == ["Engine default", "High"], offered
            await evaluate(instance, "closeAllMenus(); true")
    finally:
        config.set_value("engines.defaults.claude", saved)
        await evaluate(instance, """(async()=>{
            closeAllMenus(); applyTheme('dark');
            if (window.savedNativeChoices) prefersNativeChoices=window.savedNativeChoices;
            delete window.savedNativeChoices; delete window.starView;
            rememberEnginePayload(0, await api(0,'engines'));
            closeTab('s:0:1'); openSessionTab(0,1,findSessionMeta(0,1));
            window.demoView=state.views['s:0:1'].activeView(); return true})()""")
        await until(instance, "demoView.draftReady")
    print("PASS: the composer's three lists star what new sessions start with on the node's own defaults route: "
          "the column first in every row with the default filled in the accent where the text would start, labels "
          "and the footer in one column in both themes, a real click and Shift+Enter saving one field with the list "
          "open and the session's own choice kept, the effort put back for a model without it, and effort stars only "
          "where the default model has the level", flush=True)


async def model_substitute_checks(instance, capture=False):
    """Another model answering in place of the requested one, from the real
    runner's reports over the session's real socket: the head's model name
    and the composer's Model value take the warn tone (under the pointer too)
    exactly while it applies, the cards land where each switch happened with
    the summary just above the result line, and every line stays inside its
    box in both themes on a desktop and a phone."""
    from puppy.drivers.claude import parse_model_catalog

    driver = next(item for item in all_drivers() if item.key == "claude")
    models = parse_model_catalog([
        {"value": "default", "displayName": "Default", "resolvedModel": "preview-main-1"},
        {"value": "main", "displayName": "Main 1", "resolvedModel": "preview-main-1"},
        {"value": "lite", "displayName": "Lite 2", "resolvedModel": "preview-lite-2"},
    ])
    note = "Switched to Lite 2 due to high demand for Main 1"
    sid = db.create_session("Model switch preview", "claude", "/home/mira/projects/harbor",
                            "main", "", "", "default")
    hub = runner.hub(sid)
    session = db.get_session(sid)
    ctx = {"model_options": models}
    hub._turn_models = runner._TurnModels("main")
    runner.broadcast_sessions()
    try:
        await until(instance, "!!findSessionMeta(0,%d)" % sid)
        await evaluate(instance, """openSessionTab(0,%d,findSessionMeta(0,%d));
            window.modelView=state.views['s:0:%d'].activeView(); true""" % (sid, sid, sid))
        await until(instance, "!!modelView.sharedDraft && modelView.draftReady")
        hub._emit("user", {"text": "Check the dashboard layout."})
        hub._note_effective_model(session, driver, ctx, "preview-main-1")
        hub._emit("assistant", {"text": "Checking the shared layout."})
        hub._note_effective_model(session, driver, ctx, "preview-lite-2", note)
        hub._emit("assistant", {"text": "The dashboard fits the phone viewport."})
        hub._note_turn_models(session)
        hub._emit("result", {"ok": True, "duration_ms": 1200})
        hub.broadcast({"type": "turn_done", "continued": False})
        await until(instance, "modelView.root.querySelectorAll('.model-summary').length===1 && !!modelView.root.querySelector('.eng-model.substituted')")
        assert await evaluate(instance, """(() => {
            const summary=modelView.root.querySelector('.model-summary');
            return summary.textContent.includes('part of this prompt') &&
                summary.nextElementSibling.matches('.result-line') &&
                modelView.root.querySelector('.model-update').textContent.includes(%s);
        })()""" % json.dumps(note))
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 2,
                "mobile": width < 900}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); modelView.scroll.scrollTop=modelView.scroll.scrollHeight; true" % json.dumps(theme))
                await evaluate(instance, "new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
                result = await evaluate(instance, """(() => {
                    const root=modelView.root, probe=document.createElement('span');
                    probe.style.color='var(--warn)'; root.append(probe);
                    const warn=getComputedStyle(probe).color; probe.remove();
                    const head=root.querySelector('.eng-model'), mini=root.querySelector('.mini.model .mini-value');
                    return {head:getComputedStyle(head).color===warn,
                        mini:getComputedStyle(mini).color===warn,
                        labels:[...root.querySelectorAll('.model-update .task-update-label,.model-summary .task-update-label')]
                            .every(n=>getComputedStyle(n).color===warn),
                        fits:modelView.scroll.scrollWidth<=modelView.scroll.clientWidth &&
                            [...root.querySelectorAll('.model-update,.model-summary')].every(n=>n.scrollWidth<=n.clientWidth)};
                })()""")
                assert all(result.values()), (name, theme, result)
                point = await evaluate(instance, """(() => {const r=modelView.root.querySelector('.mini.model').getBoundingClientRect();
                    return {x:r.x+r.width/2,y:r.y+r.height/2};})()""")
                await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseMoved"), session=instance.page_session)
                assert await evaluate(instance, """(() => {const root=modelView.root;
                    return getComputedStyle(root.querySelector('.mini.model .mini-value')).color===
                        getComputedStyle(root.querySelector('.eng-model')).color;})()""")
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("model-substitute-" + name + "-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
        # Reopening reads persisted cards and the same live state from snapshot.
        await evaluate(instance, "closeTab('s:0:%d'); openSessionTab(0,%d,findSessionMeta(0,%d)); window.modelView=state.views['s:0:%d'].activeView(); true" % (sid, sid, sid, sid))
        await until(instance, "!!modelView.root.querySelector('.model-summary') && !!modelView.root.querySelector('.eng-model.substituted')")
        # Within a fresh turn, the requested model resuming gets a green card.
        hub._turn_models = runner._TurnModels("main")
        hub._note_effective_model(session, driver, ctx, "preview-lite-2")
        hub._note_effective_model(session, driver, ctx, "preview-main-1")
        await until(instance, "!modelView.root.querySelector('.substituted') && [...modelView.root.querySelectorAll('.model-update')].some(n=>n.textContent.includes('Requested model resumed'))")
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
            assert await evaluate(instance, """(() => {const root=modelView.root, probe=document.createElement('span');
                probe.style.color='var(--ok)'; root.append(probe); const ok=getComputedStyle(probe).color; probe.remove();
                return getComputedStyle([...root.querySelectorAll('.model-update .task-update-label')].at(-1)).color===ok;
            })()""")
    finally:
        await evaluate(instance, "closeTab('s:0:%d'); activateTab('s:0:1'); applyTheme('dark'); delete window.modelView; true" % sid)
        runner.drop_hub(sid)
        db.delete_session(sid)
        runner.broadcast_sessions()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: model stand-ins reach the real console, keep amber names under hover, fit desktop/phone in both themes, survive reattach and clear on recovery", flush=True)


async def result_stamp_checks(instance, capture=False):
    """A turn's result line in a real browser, over the node's own route: it
    ends with when the turn ended - the clock alone for a turn that ended
    today, the date as well for one from an earlier day - in one run of text
    with the rest, and it stays one line at any width. On a desktop both
    lines fit with no fade; on a phone in both themes the longer one runs past
    the transcript, faded at its cut edge only and inside its box, a real
    swipe and a real wheel turn move it sideways with the fades following,
    and its touch-action leaves vertical swipes to the transcript. Once the
    viewer's day turns, the one-second tick dates the line that showed
    today's bare clock, and a transcript built afresh keeps every line's
    fades following its width."""
    sid = db.create_session("Turn times preview", "claude", "/home/mira/projects/harbor",
                            "main", "", "", "default")
    db.add_event(sid, "user", {"text": "Check the dashboard layout."})
    older = db.add_event(sid, "result", {"ok": True, "duration_ms": 1479600, "usage": {
        "input_tokens": 26100000, "output_tokens": 17200},
        "context_window": 200000, "context_used": 176000})
    db.add_event(sid, "user", {"text": "And the phone layout."})
    newer = db.add_event(sid, "result", {"ok": True, "duration_ms": 12400, "usage": {
        "input_tokens": 8400, "output_tokens": 1250}})
    # the first turn ended two days ago, as a session reopened today shows it
    ended = time.time() - 2 * 86400
    conn = db.connect()
    conn.execute("UPDATE events SET created_at=? WHERE session_id=? AND seq<=?", (ended, sid, older["seq"]))
    conn.commit()
    runner.broadcast_sessions()
    view = "state.views['s:0:%d'].activeView()" % sid
    rows = "[...%s.root.querySelectorAll('.result-line')]" % view
    strip = "%s[0].firstElementChild" % rows
    # the fades each side of a line, as the shared edge cue draws them
    fades = """(row => ['left', 'right'].map(side =>
        parseFloat(row.style.getPropertyValue('--edge-scroll-' + side + '-fade-size')) || 0))"""
    try:
        await until(instance, "!!findSessionMeta(0,%d)" % sid)
        await evaluate(instance, "openSessionTab(0,%d,findSessionMeta(0,%d)); true" % (sid, sid))
        await until(instance, "!!%s && %s.length===2" % (view, rows))
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 2,
                "mobile": width < 900}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await evaluate(instance, "new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
                shown = await evaluate(instance, """(() => {
                    const [older, newer] = %s, view = %s, fades = %s;
                    view.scroll.scrollTop = view.scroll.scrollHeight;
                    /* the transcript's content box, inside its padding */
                    const pane = view.inner.getBoundingClientRect(), pad = getComputedStyle(view.inner);
                    const box = {left: pane.left + parseFloat(pad.paddingLeft) + parseFloat(pad.borderLeftWidth),
                                 right: pane.right - parseFloat(pad.paddingRight) - parseFloat(pad.borderRightWidth)};
                    const ink = node => { const range = document.createRange(); range.selectNode(node);
                        return [...range.getClientRects()]; };
                    const strip = row => row.firstElementChild;
                    /* the time follows the facts as the next word on their one
                       line would, with no box of its own and no flex gap before it */
                    const joined = row => { const facts = ink(strip(row).childNodes[1]), time = ink(strip(row).lastChild);
                        return new Set([...facts, ...time].map(r => Math.round(r.top))).size === 1 &&
                            Math.abs(time[0].left - facts.at(-1).right) < .5; };
                    const inside = row => { const r = row.getBoundingClientRect();
                        return r.left >= box.left - .5 && r.right <= box.right + .5 && row.scrollWidth <= row.clientWidth + 1; };
                    const over = row => strip(row).scrollWidth > strip(row).clientWidth + 1;
                    return {older: older.textContent, newer: strip(newer).lastChild.textContent,
                        stamp: fmtStamp(%r), clock: fmtTime(%r), olderClock: fmtTime(%r),
                        marked: [older.dataset.ts || null, newer.dataset.ts || null],
                        nodes: [strip(older).childNodes.length, strip(newer).childNodes.length],
                        joined: [joined(older), joined(newer)], inside: [inside(older), inside(newer)],
                        over: [over(older), over(newer)], fades: [fades(older), fades(newer)],
                        size: parseFloat(getComputedStyle(older).getPropertyValue('--edge-scroll-fade-size')),
                        touch: getComputedStyle(strip(older)).touchAction};
                })()""" % (rows, view, fades, ended, newer["ts"], ended))
                assert shown["older"] == " · 1479.6s · 26.1M in · 17.2k out · 88% ctx · " + shown["stamp"], shown
                assert shown["stamp"] != shown["olderClock"], ("an earlier day's turn says its date", shown)
                assert shown["newer"] == shown["clock"], ("today's turn says its clock alone", shown)
                assert shown["marked"] == [None, str(newer["ts"])] and shown["nodes"] == [3, 3], shown
                assert shown["joined"] == [True, True] and shown["inside"] == [True, True], (width, theme, shown)
                assert shown["touch"] == "auto", ("a vertical swipe across a line scrolls the transcript", shown)
                cut = width < 900
                assert shown["over"] == [cut, False], (width, theme, shown)
                assert shown["fades"] == [[0, shown["size"] if cut else 0], [0, 0]], (width, theme, shown)
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("result-stamp-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
        # On the phone, a real swipe takes the cut line to its end, the fades
        # trading sides, with the transcript left where it was; a real wheel
        # turn over it brings it back.
        point = await evaluate(instance, """(() => { const r = %s.getBoundingClientRect();
            return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
                    top: %s.scroll.scrollTop}; })()""" % (strip, view))
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1},
                            session=instance.page_session)
        try:
            # a finger drawn leftwards across the line, as on a phone
            await instance.call("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [
                {"x": point["x"], "y": point["y"]}]}, session=instance.page_session)
            for step in range(1, 9):
                await instance.call("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [
                    {"x": point["x"] - 20 * step, "y": point["y"]}]}, session=instance.page_session)
                await asyncio.sleep(.016)
            await instance.call("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []},
                                session=instance.page_session)
            await until(instance, "%s.scrollLeft >= %s.scrollWidth - %s.clientWidth - 1" % (strip, strip, strip))
        finally:
            await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": False},
                                session=instance.page_session)
        # the fades follow the strip's own scroll event, which comes a frame
        # after it moves
        faded = "(f => f[0]===%r && f[1]===%r)(%s(%s[0]))"
        await until(instance, faded % (shown["size"], 0, fades, rows))
        top = await evaluate(instance, "%s.scroll.scrollTop" % view)
        assert top == point["top"], ("a sideways swipe leaves the transcript where it was", top, point)
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": point["x"], "y": point["y"]},
                            session=instance.page_session)
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": point["x"], "y": point["y"],
                                                         "deltaX": 0, "deltaY": -600}, session=instance.page_session)
        await until(instance, "%s.scrollLeft === 0 && " % strip + faded % (0, shown["size"], fades, rows))
        # The day turns: within a tick, today's bare clock takes its date and
        # the line is let go, its fades measured again for the longer text;
        # the earlier day's line is left as it was.
        dated = await evaluate(instance, """new Promise(resolve => {
            const [older, newer] = %s, real = Date.now, started = performance.now(), before = older.textContent;
            const fades = %s;
            Date.now = () => real.call(Date) + 2 * 86400000;
            const look = () => {
                if (newer.dataset.ts && performance.now() - started < 4000) return void setTimeout(look, 50);
                Date.now = real;
                const strip = newer.firstElementChild, over = strip.scrollWidth > strip.clientWidth + 1;
                resolve({marked: newer.dataset.ts || null, text: strip.lastChild.textContent,
                         stamp: fmtStamp(%r), clock: fmtTime(%r), older: older.textContent === before,
                         fadesKept: fades(newer)[1] > 0 === over});
            };
            look();
        })""" % (rows, fades, newer["ts"], newer["ts"]))
        assert dated["marked"] is None and dated["text"] == dated["stamp"] != dated["clock"], dated
        assert dated["older"] and dated["fadesKept"], dated
        # The transcript built afresh, as a reconnect or a jump does, empties
        # the view's observer; the new lines join it, so they fade where they
        # are cut and stop fading once a wider window fits them.
        await evaluate(instance, """(async () => {
            const view = %s;
            const d = await api(view.tab.bid, 'sessions/' + view.tab.sid + '/events?after_seq=0&limit=200');
            view.rebuildTranscript(d.events, {attached: true});
            return true;
        })()""" % view)
        await until(instance, "%s.length===2 && " % rows + faded % (0, shown["size"], fades, rows))
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 2, "mobile": False}, session=instance.page_session)
        await until(instance, faded % (0, 0, fades, rows))
    finally:
        await evaluate(instance, "closeTab('s:0:%d'); activateTab('s:0:1'); applyTheme('dark'); true" % sid)
        runner.drop_hub(sid)
        db.delete_session(sid)
        runner.broadcast_sessions()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: a result line ends with when its turn ended - the clock alone today, the date as well on an "
          "earlier day - as one line that fits a desktop and, cut on a phone, fades at its edge and moves under "
          "a real swipe and wheel in both themes, also once rebuilt; a new day dates today's", flush=True)


async def loop_checks(instance, capture=False):
    """Real @ entry, dialog, history, and one atomic request to the node."""
    sid = db.create_session("Layout review", "claude", "/home/mira/projects/harbor", "", "", "", get_driver("claude").default_permission())
    hub = runner.hub(sid)
    runner.broadcast_sessions()
    await until(instance, "!!findSessionMeta(0,%d)" % sid)
    await evaluate(instance, "openSessionTab(0,%d,findSessionMeta(0,%d)); window.loopView=sessionViewFor(0,%d); true" % (sid, sid, sid))
    await until(instance, "loopView.draftReady")
    started = []
    used = []
    models = [{"value": "", "label": "Engine default", "effort_options": [{"value": "", "label": "Engine default"}]},
              {"value": "preview-quick", "label": "Preview Quick", "effort_options": [
                  {"value": "", "label": "Engine default"}, {"value": "low", "label": "Low"}]},
              {"value": "preview-precise", "label": "Preview Precise", "effort_options": [
                  {"value": "", "label": "Engine default"}, {"value": "high", "label": "High"}]}]

    async def loop_engines(*args, **kwargs):
        return [{**item, "model_options": models} for item in await engines()]

    def start(text):
        started.append(text)
        used.append({key: db.get_session(sid)[key] for key in ("engine", "model", "effort")})
        hub.status = "running"
        db.touch_session(sid, status="running")
        runner.broadcast_sessions()

    async def click(selector):
        await evaluate(instance, "document.querySelector(%s).scrollIntoView({block:'nearest'})" % json.dumps(selector))
        # A tall phone dialog scrolls on the compositor; layout can report
        # the new rect before hit testing has reached that scroll position.
        await until(instance, """(() => {const n=document.querySelector(%s),r=n.getBoundingClientRect();
            return n.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));})()""" % json.dumps(selector))
        point = await evaluate(instance, """(() => { const n=document.querySelector(%s);
            const r=n.getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2}; })()""" % json.dumps(selector))
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1), session=instance.page_session)

    async def open_dialog():
        await evaluate(instance, "loopView.composer.focus(); loopView.composer.ta.select(); true")
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}, session=instance.page_session)
        await instance.call("Input.insertText", {"text": "@Loop"}, session=instance.page_session)
        await until(instance, "loopView.composer.mention?.items[0]?.kind==='new-loop'")
        await click('.chat.on .mention-item')
        await until(instance, "!!document.querySelector('.loop-modal') && !navigation.pending && !navigation.scheduled")

    async def closed_dialog():
        await until(instance, "!document.querySelector('.loop-modal') && !navigation.pending")
        await evaluate(instance, "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        assert await evaluate(instance, "!loopView.composer.mention && loopView.composer.mentionEl.classList.contains('hidden')"), "returning focus must leave the @ menu dismissed"
        assert await evaluate(instance, "loopView.composer.text()") == "@Loop"

    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(hub, "_start_turn", side_effect=start))
            stack.enter_context(patch.object(webui, "_engines_payload", loop_engines))
            for driver in all_drivers():
                stack.enter_context(patch.object(driver, "refresh_model_options", new=AsyncMock()))
                stack.enter_context(patch.object(driver, "model_options", return_value=models))
            await evaluate(instance, "api(0,'engines').then(data=>rememberEnginePayload(0,data))")
            await evaluate(instance, """window.loopMedia=window.matchMedia;
                window.matchMedia=q=>q==='(hover:hover) and (pointer:fine)' ? {matches:innerWidth>600} : loopMedia.call(window,q); true""")
            for width, height, scale, name in [(1440, 900, 1, "desktop"), (390, 844, 2, "mobile")]:
                await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                    "deviceScaleFactor": scale, "mobile": name == "mobile"}, session=instance.page_session)
                for theme in ("dark", "light"):
                    await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                    await open_dialog()
                    # Leave an untouched form through Escape and the close button.
                    if theme == "dark":
                        for kind in ("keyDown", "keyUp"):
                            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27}, session=instance.page_session)
                    else:
                        await click('.loop-modal .modal-close')
                    await closed_dialog()
                    await open_dialog()
                    await instance.call("Input.insertText", {"text": "Review the dashboard layout, improve one detail, and run the relevant checks."}, session=instance.page_session)
                    if name == "desktop":
                        assert await evaluate(instance, "document.querySelectorAll('.loop-config-row .choice-button').length") == 3
                        await click('.loop-config-row .choice-button')
                        await until(instance, "!!openChoiceControl")
                        await evaluate(instance, "api(0,'engines').then(data=>rememberEnginePayload(0,data))")
                        assert await evaluate(instance, "!!openChoiceControl"), "a catalog refresh preserves the open picker"
                        for kind in ("keyDown", "keyUp"):
                            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27}, session=instance.page_session)
                        await until(instance, "!openChoiceControl && !!document.querySelector('.loop-modal')")
                    else:
                        assert await evaluate(instance, "document.querySelectorAll('.loop-config-row .choice-button').length") == 0
                    geometry = await evaluate(instance, """(() => {
                        const m=document.querySelector('.loop-modal'), r=m.getBoundingClientRect(),
                            c=Composer.of(m.querySelector('#loop-prompt')), buttons=[...m.querySelector('.m-btns').children];
                        return {fits:r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight && m.scrollWidth<=m.clientWidth,
                            shared:!!c && !c.host.loop, buttons:buttons.map(b=>b.textContent),
                            count:m.querySelector('#loop-count').value,
                            same:m.querySelector('#loop-same').checked, rows:m.querySelectorAll('.loop-config-row').length,
                            plan:m.querySelector('.loop-plan').textContent,
                            labeled:m.querySelector('label[for="loop-prompt"]')?.textContent};
                    })()""")
                    assert geometry == {"fits": True, "shared": True, "buttons": ["Cancel", "Start loop"],
                        "count": "3", "plan": "1 iteration starts now · 2 queued", "labeled": "Prompt",
                        "same": True, "rows": 1}, (name, theme, geometry)
                    if capture:
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                        (BASE / "assets" / ("loop-" + name + "-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
                    await click('#loop-same')
                    assert await evaluate(instance, "document.querySelectorAll('.loop-config-row').length") == 3
                    await evaluate(instance, """(() => {
                        const rows=[...document.querySelectorAll('.loop-config-row')];
                        for (const [i,row] of rows.entries()) {
                            for (const [field,value] of Object.entries({engine:['claude','codex','opencode'][i],
                                model:i===1?'preview-precise':'preview-quick',effort:i===1?'high':'low'})) {
                                const select=row.querySelector('.loop-'+field); select.value=value; select.dispatchEvent(new Event('change'));
                            }
                        }
                        document.querySelector('.loop-modal').scrollTop=0;
                    })()""")
                    assert await evaluate(instance, """(() => {const m=document.querySelector('.loop-modal'),r=m.getBoundingClientRect();
                        return m.scrollWidth<=m.clientWidth && [...m.querySelectorAll('.loop-config-fields label')]
                          .every(n=>{const b=n.getBoundingClientRect();return b.left>=r.left && b.right<=r.right});})()""")
                    if capture:
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                        (BASE / "assets" / ("loop-iterations-" + name + "-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
                    # Back cleans up; Forward opens a fresh form and never sends.
                    await evaluate(instance, "history.back(); true")
                    await closed_dialog()
                    assert not started and not hub.queue
                    await evaluate(instance, "history.forward(); true")
                    await until(instance, "!!document.querySelector('.loop-modal') && !navigation.pending")
                    assert await evaluate(instance, "document.querySelector('#loop-prompt').value") == ""
                    assert await evaluate(instance, "document.querySelector('#loop-same').checked && document.querySelectorAll('.loop-config-row').length===1")
                    assert await evaluate(instance, "!JSON.stringify(history.state).includes('dashboard layout')")
                    await click('#loop-cancel')
                    await closed_dialog()
            await open_dialog()
            await click('#loop-start')
            assert await evaluate(instance, "document.querySelector('.loop-modal .form-error').textContent") == "Enter a prompt for the loop"
            await evaluate(instance, "document.querySelector('#loop-prompt').focus(); true")
            await instance.call("Input.insertText", {"text": "Review one detail"}, session=instance.page_session)
            # Ctrl+Enter uses the shared Composer's send contract.
            for kind in ("keyDown", "keyUp"):
                await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter",
                    "windowsVirtualKeyCode": 13, "modifiers": 2}, session=instance.page_session)
            try:
                await until(instance, "!document.querySelector('.loop-modal') && loopView.queued.length===2 && !navigation.pending")
            except AssertionError:
                print("Loop send diagnostics:", await evaluate(instance, """({error:document.querySelector('.loop-modal .form-error')?.textContent,
                    disabled:document.querySelector('#loop-start')?.disabled, queue:loopView.queued,
                    choices:[...document.querySelectorAll('.loop-config-row select')].map(s=>({value:s.value,disabled:s.disabled}))})"""), flush=True)
                raise
            assert started == ["Review one detail"] and hub.queue == ["Review one detail"] * 2
            assert await evaluate(instance, "loopView.composer.text()") == ""
            await evaluate(instance, "history.forward(); true")
            await until(instance, "!navigation.pending && !navigation.applying")
            assert not await evaluate(instance, "!!document.querySelector('.loop-modal')")
            assert len(started) == 1 and len(hub.queue) == 2
            # A second loop joins an active session without interrupting it.
            await open_dialog()
            assert await evaluate(instance, "document.querySelector('.loop-plan').textContent") == "3 iterations join the queue after existing work"
            await instance.call("Input.insertText", {"text": "Follow-up pass"}, session=instance.page_session)
            await click('#loop-start')
            await until(instance, "!document.querySelector('.loop-modal') && loopView.queued.length===5 && !navigation.pending")
            assert len(started) == 1 and hub.queue[-3:] == ["Follow-up pass"] * 3
            hub.clear_queue()
            hub.status = "idle"
            db.touch_session(sid, status="idle")
            runner.broadcast_sessions()
            await until(instance, "loopView.status!=='running' && loopView.queued.length===0")
            await open_dialog()
            await click('#loop-same')
            choices = [{"engine": "claude", "model": "preview-quick", "effort": "low"},
                       {"engine": "codex", "model": "preview-precise", "effort": "high"},
                       {"engine": "opencode", "model": "preview-quick", "effort": "low"}]
            await evaluate(instance, """(() => {
                const rows=[...document.querySelectorAll('.loop-config-row')];
                for (const [i,choice] of %s.entries()) for (const [field,value] of Object.entries(choice)) {
                    const s=rows[i].querySelector('.loop-'+field); s.value=value; s.dispatchEvent(new Event('change'));
                }
                Composer.of(document.querySelector('#loop-prompt')).set('Configured pass');
            })()""" % json.dumps(choices))
            await click('#loop-start')
            await until(instance, "!document.querySelector('.loop-modal') || !!document.querySelector('.loop-modal .form-error:not(.hidden)')")
            assert not await evaluate(instance, "!!document.querySelector('.loop-modal')"), await evaluate(instance, "document.querySelector('.loop-modal .form-error').textContent")
            await until(instance, "loopView.queued.length===4")
            for expected in choices:
                assert used[-1] == expected, used
                hub.status = "idle"
                hub._start_queue_if_ready()
            assert started == ["Review one detail"] + ["Configured pass"] * 3 and not hub.queue
    finally:
        hub.clear_queue()
        hub.status = "idle"
        db.touch_session(sid, status="idle")
        runner.broadcast_sessions()
        await evaluate(instance, "closeTab('s:0:%d'); activateTab('s:0:1'); applyTheme('dark'); delete window.loopView; true" % sid)
        await evaluate(instance, "if(window.loopMedia) {window.matchMedia=loopMedia;delete window.loopMedia;} true")
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        # later lanes count the fixture's five sessions
        runner.drop_hub(sid)
        db.delete_session(sid)
        runner.broadcast_sessions()
        await until(instance, "!findSessionMeta(0,%d)" % sid)
    print("PASS: @Loop shared/per-iteration choices, desktop/phone in both themes, Back/Forward cleanup, validation, keyboard send, busy-session ordering and three configured turns", flush=True)


async def thinking_disclosure_checks(instance):
    """A status update between press and release must not swallow a toggle."""
    await evaluate(instance, """demoView.clearLive(); demoView.status='running';
        demoView.setStatus('Thinking…'); demoView.appendLive('thinking','');
        demoView.flushLive(); demoView.scrollBottom(true); true""")

    # A tap's click is synthesised after touchEnd returns: count the clicks
    # that reach the page so every reading waits for the one it follows.
    await evaluate(instance, """window.thinkClicks=0;
        window.thinkCount=()=>window.thinkClicks++;
        document.addEventListener('click', thinkCount, true); true""")

    async def press(target, touch=False, update=True):
        clicks = await evaluate(instance, "thinkClicks")
        point = await evaluate(instance, """(() => {
            const n=demoView.liveEl.querySelector(%s);
            n.scrollIntoView({block:'nearest'});
            const r=n.getBoundingClientRect();
            return {x:r.left+5,y:r.top+r.height/2};
        })()""" % json.dumps(target))
        if touch:
            await instance.call("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]},
                                session=instance.page_session)
        else:
            await instance.call("Input.dispatchMouseEvent", dict(point, type="mousePressed", button="left", clickCount=1),
                                session=instance.page_session)
        if update:
            await evaluate(instance, "demoView.setStatus('Thinking… 42 tokens'); true")
        if touch:
            await instance.call("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []},
                                session=instance.page_session)
        else:
            await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseReleased", button="left", clickCount=1),
                                session=instance.page_session)
        await until(instance, "thinkClicks > %d" % clicks)

    try:
        for touch in (False, True):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 390 if touch else 1440, "height": 844 if touch else 900,
                "deviceScaleFactor": 2 if touch else 1, "mobile": touch}, session=instance.page_session)
            await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": touch}, session=instance.page_session)
            await evaluate(instance, """demoView.clearLive(); demoView.appendLive('thinking','');
                demoView.flushLive(); demoView.scrollBottom(true); true""")
            await press('.think-label', touch)
            assert not await evaluate(instance, "demoView.liveEl.open"), "empty thinking remains inert"
            await evaluate(instance, "demoView.appendLive('thinking','Checking the next step.'); demoView.flushLive(); true")
            await press('.think-label', touch)
            assert await evaluate(instance, "demoView.liveEl.open"), (touch, "label click lost during status update")
            await evaluate(instance, "demoView.appendLive('thinking',' Still working.'); demoView.flushLive(); true")
            assert await evaluate(instance, "demoView.liveEl.open && demoView.liveEl.querySelector('.tbody').textContent.endsWith('Still working.')")
            await press('.think-label', touch)
            assert not await evaluate(instance, "demoView.liveEl.open"), (touch, "label closes while streaming")
            await press('summary', touch)
            assert await evaluate(instance, "demoView.liveEl.open"), (touch, "chevron still opens")
            await press('summary', touch)
            assert not await evaluate(instance, "demoView.liveEl.open"), (touch, "chevron still closes")
        await evaluate(instance, "demoView.liveEl.querySelector('summary').focus(); true")
        for key, code in (("Enter", 13), (" ", 32)):
            for kind in ("keyDown", "keyUp"):
                await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": key,
                    "code": "Space" if key == " " else key, "windowsVirtualKeyCode": code,
                    **({"text": "\r" if key == "Enter" else " "} if kind == "keyDown" else {})}, session=instance.page_session)
            assert await evaluate(instance, "demoView.liveEl.open") == (key == "Enter"), (key, "keyboard toggle")
    finally:
        await evaluate(instance, """demoView.clearLive(); demoView.status='idle'; demoView.setStatus('');
            document.removeEventListener('click', thinkCount, true); true""")
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": False}, session=instance.page_session)
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: live thinking opens and closes from its label and chevron across status updates on desktop and phone; empty and keyboard behavior preserved", flush=True)


async def show_focus_checks(instance):
    """Switching sessions and tabs puts the caret in the prompt box only on a
    mouse device. On a touch screen - Chromium's own touch emulation on a
    phone's viewport, real taps - opening a session from the drawer, choosing
    another tab and coming back leave every text field alone, so no on-screen
    keyboard rises by itself, while a tap on the box still focuses it. The same
    tab switch with a precise pointer focuses the box as it always has."""
    sid = db.create_session("Keyboard preview", "claude", "/home/mira/projects/harbor", "", "", "", "default")
    db.add_event(sid, "user", {"text": "Open me on a phone"})
    db.add_event(sid, "assistant", {"text": "The keyboard stays down until the box is tapped."})
    runner.broadcast_sessions()
    # the drawer's slide and the tab strip's motion, never a spinner that turns forever
    settled = ("Promise.all(document.getAnimations().filter(a=>a.effect && a.effect.getTiming().iterations!==Infinity)"
               ".map(a=>a.finished.catch(()=>{})))")
    typing = "(() => { const a=document.activeElement; return !!a && a.matches('textarea,input,[contenteditable]'); })()"
    row = "document.querySelector('#sess-groups .sess-item[data-bid=\"0\"][data-session-id=\"%d\"]')" % sid
    tab = lambda tab_id: "document.querySelector('.tab[data-tab-id=\"%s\"]')" % tab_id
    box = "sessionViewFor(0,%d).composer.ta" % sid
    point_of = """(() => { const n=%s; n.scrollIntoView({block:'nearest', inline:'nearest'});
        const r=n.getBoundingClientRect(); return {x:r.x+r.width/2, y:r.y+r.height/2}; })()"""

    async def tap(expression):
        point = await evaluate(instance, point_of % expression)
        await instance.call("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]},
                            session=instance.page_session)
        await instance.call("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []},
                            session=instance.page_session)

    async def click(expression):
        point = await evaluate(instance, point_of % expression)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    await until(instance, "!!findSessionMeta(0,%d)" % sid)
    await instance.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
        "deviceScaleFactor": 2, "mobile": True}, session=instance.page_session)
    await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5},
                        session=instance.page_session)
    try:
        assert await evaluate(instance, "!precisePointer() && matchMedia('(pointer:coarse)').matches"), "Chromium answers as a touch screen"
        await evaluate(instance, "openSessionTab(0,1,findSessionMeta(0,1)); document.activeElement.blur(); openDrawer(); true")
        await until(instance, "(() => { const r=%s.getBoundingClientRect(); return r.left>=0 && r.right<=innerWidth; })()" % row)
        await evaluate(instance, settled)
        await tap(row)
        await until(instance, "state.active==='s:0:%d' && !!sessionViewFor(0,%d) && sessionViewFor(0,%d).draftReady"
                    " && !document.getElementById('app').classList.contains('side-open')" % (sid, sid, sid))
        assert not await evaluate(instance, typing), "a session opened from the drawer leaves the keyboard down"
        await evaluate(instance, settled)
        await tap(tab("s:0:1"))
        await until(instance, "state.active==='s:0:1'")
        assert not await evaluate(instance, typing), "switching tabs leaves the keyboard down"
        await tap(tab("s:0:%d" % sid))
        await until(instance, "state.active==='s:0:%d'" % sid)
        assert not await evaluate(instance, typing), "and so does coming back"
        await tap(box)
        await until(instance, "document.activeElement===%s" % box)
    finally:
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": False}, session=instance.page_session)
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    # Pipe-driven headless Chromium reports hover:none even with touch off, so
    # the page answers the precise-pointer query as a mouse would while the
    # same switch is made with real clicks.
    await evaluate(instance, """window.showFocusMedia=window.matchMedia;
        window.matchMedia=q=>q==='(hover:hover) and (pointer:fine)' ? {matches:true} : showFocusMedia.call(window,q);
        document.activeElement.blur(); true""")
    try:
        assert await evaluate(instance, "precisePointer() && focusOnShow()")
        await click(tab("s:0:1"))
        await until(instance, "state.active==='s:0:1'")
        await click(tab("s:0:%d" % sid))
        await until(instance, "state.active==='s:0:%d' && document.activeElement===%s" % (sid, box))
    finally:
        await evaluate(instance, "window.matchMedia=showFocusMedia; delete window.showFocusMedia; true")

    # A durable draft has no saved caret hint. Leaving the app and reopening
    # it must land at the end and reveal the last line, even without focus.
    view = "sessionViewFor(0,%d)" % sid
    return_url = await evaluate(instance, "location.href")
    draft = "\n".join("Unsent line %d" % n for n in range(1, 41)) + " — 🌱"
    try:
        for touch in (False, True):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 390 if touch else 1440, "height": 844 if touch else 900,
                "deviceScaleFactor": 2 if touch else 1, "mobile": touch}, session=instance.page_session)
            await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": touch},
                                session=instance.page_session)
            await evaluate(instance, "%s.composer.set(''); %s.focus(); true" % (view, box))
            await instance.call("Input.insertText", {"text": draft}, session=instance.page_session)
            await until(instance, "!%s.sharedDraft.flight && !%s.draftJournal" % (view, view))
            assert db.get_session_draft(sid)["text"] == draft
            await evaluate(instance, "%s.setSelectionRange(0,0); true" % box)
            if touch:
                await evaluate(instance, "activateTab('s:0:1'); true")
            await instance.call("Page.navigate", {"url": "about:blank"}, session=instance.page_session)
            await until(instance, "location.href==='about:blank'")
            await instance.call("Page.navigate", {"url": return_url}, session=instance.page_session)
            await until(instance, "typeof state!=='undefined' && !!%s && %s.draftReady" % (view, view))
            if touch:
                await evaluate(instance, "activateTab('s:0:%d'); true" % sid)
            reading = await evaluate(instance, """(() => {
                const ta=%s;
                return {text:ta.value, end:ta.selectionStart===ta.value.length && ta.selectionEnd===ta.value.length,
                    top:ta.scrollTop, room:ta.scrollHeight-ta.clientHeight,
                    line:parseFloat(getComputedStyle(ta).lineHeight), focused:document.activeElement===ta};
            })()""" % box)
            assert reading["text"] == draft and reading["end"], (touch, reading)
            assert reading["room"] > 0 and reading["top"] >= reading["room"] - reading["line"], (touch, reading)
            if touch:
                assert not reading["focused"], "restoring a draft leaves the phone keyboard down"
            # A transient reconnect must keep a selection made in this box.
            await evaluate(instance, "%s.setSelectionRange(2,8); window.draftSocket=%s.ws; draftSocket.close(); true" % (box, view))
            await until(instance, "%s.ws!==draftSocket && %s.draftReady" % (view, view))
            assert await evaluate(instance, "[%s.selectionStart,%s.selectionEnd]" % (box, box)) == [2, 8]
            # Closing the session tab creates a fresh box on its next open.
            await evaluate(instance, "closeTab('s:0:%d'); openSessionTab(0,%d,findSessionMeta(0,%d)); true" % (sid, sid, sid))
            await until(instance, "!!%s && %s.draftReady" % (view, view))
            assert await evaluate(instance, "%s.selectionStart===%s.value.length && %s.selectionEnd===%s.value.length" % (box, box, box, box))
            await evaluate(instance, "%s.focus(); true" % box)
            await instance.call("Input.insertText", {"text": " continued"}, session=instance.page_session)
            assert await evaluate(instance, "%s.value" % box) == draft + " continued"
    finally:
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": False}, session=instance.page_session)
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "window.demoView=sessionViewFor(0,1); true")
    await evaluate(instance, "closeTab('s:0:%d'); true" % sid)
    runner.drop_hub(sid)
    db.delete_session(sid)
    runner.broadcast_sessions()
    await until(instance, "!findSessionMeta(0,%d)" % sid)
    print("PASS: switching sessions and tabs on a touch screen leaves the prompt box and its keyboard alone until tapped; a mouse device still lands in the box", flush=True)
    print("PASS: leaving the app and reopening a saved draft puts the caret at its visible end on desktop and phone; reconnects preserve selections", flush=True)


async def chat_filter_checks(instance, peer, capture=False):
    """Inline personal filters through real history, sockets and rendered CSS."""
    sid = db.create_session("Chat log preview", "claude", "/home/mira/projects/harbor", "", "", "", "default")
    for index in range(18):
        db.add_event(sid, "user", {"text": "Dashboard question {}: keep the activity feed readable.".format(index)})
        db.add_event(sid, "assistant", {"text": "Dashboard answer {}: the cards share consistent spacing.".format(index)})
    events = [
        ("thinking", {"text": "Checking the layout."}),
        ("tool_use", {"tool_use_id": "filter-read", "tool": "Read", "input": {"file_path": "/home/mira/projects/harbor/layout.css"}}),
        ("tool_result", {"tool_use_id": "filter-read", "content": "Shared card spacing"}),
        ("side_question", {"request_id": "filter-side", "question": "Does it fit a phone?"}),
        ("side_question_result", {"request_id": "filter-side", "ok": True, "text": "Yes, the cards stack."}),
        ("info", {"subtype": "task", "task_id": "filter-check", "status": "completed", "text": "Layout checks passed"}),
        ("info", {"subtype": "compact", "text": "Context compacted"}),
        ("error", {"text": "Preview error remains visible"}),
        ("info", {"subtype": "session_task_archive", "task_id": 900, "name": "Earlier layout task",
                  "engine": "claude", "outcome": "completed", "prompt": "Check the earlier layout", "entries": [
                      {"kind": "user", "text": "Check the earlier layout"},
                      {"kind": "assistant", "text": "The earlier layout fits"},
                      {"kind": "tool", "tool": "Read", "text": "layout.css"}]}),
        ("result", {"ok": True, "duration_ms": 1200}),
    ]
    for kind, data in events:
        db.add_event(sid, kind, data)
    hub = runner.hub(sid)
    runner.broadcast_sessions()
    setup = """openSessionTab(0,%d,findSessionMeta(0,%d));
        window.filterView=sessionViewFor(0,%d); true""" % (sid, sid, sid)

    async def click(selector):
        point = await evaluate(instance, """(() => {
            const n=[...document.querySelectorAll(%s)].find(n=>n.getBoundingClientRect().height>0);
            n.scrollIntoView({block:'nearest'});
            const r=n.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};
        })()""" % json.dumps(selector))
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    try:
        await until(instance, "!!findSessionMeta(0,%d)" % sid)
        await evaluate(instance, setup)
        await until(instance, "filterView.draftReady && !!filterView.inner.querySelector('.task-archive')")
        await evaluate(instance, """filterView.inner.querySelector('.task-archive .tool-head').click();
            window.filterVisible=n=>!!n && n.getBoundingClientRect().height>0; true""")
        # All eight combinations, including both parts of a side question and
        # entries in a folded task. Nothing is removed from history or paired twice.
        for mask in range(8):
            result = await evaluate(instance, """(() => {
                setChatLogMask(0,%d,%d);
                const root=filterView.inner, mask=%d, shown=selector=>[...root.querySelectorAll(selector)].every(filterVisible),
                    hidden=selector=>[...root.querySelectorAll(selector)].every(n=>!filterVisible(n));
                return {questions:(mask&1 ? shown : hidden)('.msg-user,.aside-q,.ta-prompt'),
                    answers:(mask&2 ? shown : hidden)('.msg-assistant,.think,.aside-a,.ta-assistant'),
                    tools:(mask&4 ? shown : hidden)('.tool-card:not(.task-archive):not(.compaction-card),.background-task,.ta-tool'),
                    notices:shown('.compaction-card,.err-card,.result-line,.task-archive'),
                    paired:Object.keys(filterView.toolCards).length===1 && root.querySelectorAll('.tool-card:not(.task-archive):not(.compaction-card)').length===1
                        && root.querySelectorAll('.compaction-card').length===1,
                    indicator:filterView.root.querySelector('.menu-btn').classList.contains('chat-log-filtered')===(mask!==7)};
            })()""" % (sid, mask, mask))
            assert all(result.values()), (mask, result)
        assert await evaluate(instance, "filterView.inner.querySelectorAll('.msg-user').length===19")
        # Preserve a surviving message at the same height when content above
        # it disappears; a reader at the tail keeps following it in both directions.
        assert await evaluate(instance, """(() => {
            setChatLogMask(0,%d,7);
            const n=filterView.inner.querySelectorAll('.msg-assistant')[8], s=filterView.scroll;
            s.scrollTop+=n.getBoundingClientRect().top-s.getBoundingClientRect().top+12;
            const top=n.getBoundingClientRect().top;
            setChatLogMask(0,%d,6);
            const held=Math.abs(n.getBoundingClientRect().top-top)<1;
            const place=filterView.captureScroll();
            setChatLogMask(0,%d,7); filterView.restoreScroll(place);
            const restored=Math.abs(n.getBoundingClientRect().top-top)<1;
            filterView.scrollBottom(true); setChatLogMask(0,%d,2);
            const tail=s.scrollHeight-s.scrollTop-s.clientHeight<1;
            setChatLogMask(0,%d,7);
            return held && restored && tail && s.scrollHeight-s.scrollTop-s.clientHeight<1;
        })()""" % (sid, sid, sid, sid, sid))
        assert await evaluate(instance, """(() => {
            const s=filterView.scroll, question=filterView.inner.querySelectorAll('.msg-user')[8];
            s.scrollTop+=question.getBoundingClientRect().top-s.getBoundingClientRect().top+10;
            const place=filterView.captureScroll(); setChatLogMask(0,%d,6);
            filterView.restoreScroll(place);
            const landed=filterView.captureScroll(), node=filterView.findEventNode(landed.seq);
            return landed.seq>place.seq && filterVisible(node) && Math.abs(landed.offset-place.offset)<1;
        })()""" % sid), "a saved question anchor hidden later lands on the next visible answer"
        # Menus fit on short windows and narrow phones in both themes. One
        # disclosure adds no navigation stop, and its native rows keep focus.
        # Its choices hang indented from the rail under the row's label, their
        # tick boxes in the one column every other setting row's box stands in.
        # Each row draws its own piece of the rail: the pieces meet up the
        # column, a tee branches into every choice but the last at its middle
        # and ends at the row's edge, and the last takes an elbow instead.
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone"), (320, 480, "narrow")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 2,
                "mobile": width < 900}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); closeAllMenus(null); setChatLogMask(0,%d,7); true" % (json.dumps(theme), sid))
                await evaluate(instance, "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                before = await evaluate(instance, "history.length")
                await click(".chat.on .menu-btn")
                await click(".chat-log-toggle")
                await click(".chat-log-choice[data-chat-log-type=tools]")
                assert await evaluate(instance, """(() => {
                    const m=document.querySelector('.menu.dyn'), options=m.querySelector('.chat-log-options'),
                        choices=[...options.children], r=m.getBoundingClientRect(),
                        box=[...m.querySelectorAll(':scope > .menu-check .menu-check-mark')].map(n=>n.getBoundingClientRect()),
                        marks=choices.map(n=>n.querySelector('.menu-check-mark').getBoundingClientRect()),
                        label=m.querySelector('.chat-log-toggle span').getBoundingClientRect(),
                        rows=choices.map(n=>n.getBoundingClientRect()),
                        pieces=choices.map((n,i)=>{ const b=getComputedStyle(n,'::before'), a=getComputedStyle(n,'::after');
                            return {rail:rows[i].left+parseFloat(b.left), bar:b.borderLeftWidth, top:parseFloat(b.top),
                                foot:b.borderBottomWidth, tall:parseFloat(b.height), wide:parseFloat(b.width),
                                branch:a.content==='none' ? null : {from:rows[i].left+parseFloat(a.left),
                                    to:rows[i].left+parseFloat(a.left)+parseFloat(a.width), at:parseFloat(a.top), line:a.borderTopWidth}}; }),
                        rail=pieces[0].rail;
                    return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight &&
                        m.scrollWidth<=m.clientWidth && !options.hidden && !document.querySelector('.modal') &&
                        box.length>0 && marks.every(b=>Math.abs(b.right-box[0].right)<0.5 && Math.abs(b.width-box[0].width)<0.5) &&
                        rail>label.left && choices.every(n=>n.querySelector('.menu-check-label').getBoundingClientRect().left>rail) &&
                        pieces.every(p=>Math.abs(p.rail-rail)<0.5 && p.bar==='1px' && p.top===0) &&
                        rows.slice(1).every((r,i)=>Math.abs(r.top-rows[i].bottom)<0.5) &&
                        pieces.slice(0,-1).every((p,i)=>p.branch && p.foot==='0px' && p.branch.line==='1px' &&
                            Math.abs(p.branch.from-rail)<0.5 && Math.abs(p.branch.to-rows[i].left)<0.5 &&
                            Math.abs(p.branch.at-rows[i].height/2)<0.5) &&
                        !pieces[2].branch && pieces[2].foot==='1px' && Math.abs(pieces[2].tall-(rows[2].height/2+1))<0.5 &&
                        Math.abs(pieces[2].rail+pieces[2].wide-rows[2].left)<0.5 &&
                        choices.every(n=>n.scrollWidth<=n.clientWidth) &&
                        choices[2].getAttribute('aria-checked')==='false' && !choices[2].querySelector('svg') &&
                        choices[0].getAttribute('aria-checked')==='true' && !!choices[0].querySelector('.menu-check-mark svg') &&
                        document.activeElement===choices[2] &&
                        m.querySelector('.chat-log-summary').textContent==='2 of 3' && history.length===%d;
                })()""" % before), (name, theme)
                if capture and name != "narrow":
                    await evaluate(instance, "Promise.all(document.querySelector('.menu.dyn').getAnimations({subtree:true}).map(a=>a.finished.catch(()=>{})))")
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("chat-filters-" + name + "-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
                # Enter uses the browser's native button activation; Escape
                # closes this menu and returns to its opener.
                for key, code in [("Enter", 13), ("Escape", 27)]:
                    for kind in ("keyDown", "keyUp"):
                        await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": key,
                            "code": key, "windowsVirtualKeyCode": code,
                            **({"text": "\r"} if key == "Enter" and kind == "keyDown" else {})}, session=instance.page_session)
                assert await evaluate(instance, "filterView.chatLogMask===7 && !document.querySelector('.menu.dyn') && document.activeElement===filterView.root.querySelector('.menu-btn')")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        # Sidebar also owns one disclosure, at its pointer-based position.
        await evaluate(instance, """sessionContextMenu({preventDefault(){},stopPropagation(){},clientX:250,clientY:870,
            currentTarget:document.querySelector('.sess-item')},0,findSessionMeta(0,%d)); true""" % sid)
        await click(".chat-log-toggle")
        await click(".chat-log-choice[data-chat-log-type=questions]")
        assert await evaluate(instance, "filterView.chatLogMask===6 && document.querySelector('.menu.dyn').getBoundingClientRect().bottom<=innerHeight")
        await evaluate(instance, "closeAllMenus(null); setChatLogMask(0,%d,0); true" % sid)
        hub._emit("tool_use", {"tool_use_id": "hidden-live", "tool": "Read", "input": {"file_path": "layout.css"}})
        hub._emit("tool_result", {"tool_use_id": "hidden-live", "content": "Hidden result still attaches"})
        await until(instance, "!!filterView.toolCards['hidden-live'] && filterView.toolCards['hidden-live'].textContent.includes('Hidden result still attaches')")
        assert await evaluate(instance, "!filterVisible(filterView.toolCards['hidden-live']) && !filterView.toolCards['hidden-live'].querySelector('.t-state').classList.contains('busy')")
        hub.broadcast({"type": "turn_done", "continued": True})
        hub.broadcast({"type": "delta", "block": "thinking", "text": "Hidden live thinking"})
        await until(instance, "!!filterView.liveEl")
        assert await evaluate(instance, "!filterVisible(filterView.liveEl) && filterVisible(filterView.statusRow)")
        hub._emit("assistant", {"text": "Hidden final answer"})
        await until(instance, "!filterView.liveEl && filterView.inner.textContent.includes('Hidden final answer')")
        assert await evaluate(instance, "[...filterView.inner.querySelectorAll('.msg-assistant')].every(n=>!filterVisible(n))")
        hub.broadcast({"type": "turn_done", "continued": False})
        for req in [
            {"request_id": "filter-question", "kind": "question", "tool_name": "AskUserQuestion",
             "questions": [{"header": "Layout", "question": "Which layout?", "options": [{"label": "Compact"}, {"label": "Wide"}]}]},
            {"request_id": "filter-approval", "tool_name": "Read", "input": {"file_path": "layout.css"}},
        ]:
            await evaluate(instance, "filterView.showApproval(%s); true" % json.dumps(req))
            assert await evaluate(instance, "filterVisible(filterView.approvalEl) && filterView.approvalEl.querySelectorAll('button').length>0")
            await evaluate(instance, "filterView.hideApproval(); true")
        # Reattach and reload use the persisted choices; another browser sees
        # all categories, because these are each reader's preferences.
        await until(peer, "!!findSessionMeta(0,%d)" % sid)
        await evaluate(peer, setup)
        await until(peer, "filterView.draftReady")
        assert await evaluate(peer, "filterView.chatLogMask===7")
        await instance.call("Page.reload", session=instance.page_session)
        await until(instance, "typeof state!=='undefined' && !!sessionViewFor(0,%d) && sessionViewFor(0,%d).draftReady" % (sid, sid))
        await evaluate(instance, "window.filterView=sessionViewFor(0,%d); true" % sid)
        assert await evaluate(instance, "filterView.chatLogMask===0 && filterView.inner.querySelector('.msg-user').getBoundingClientRect().height===0")
        # Explicit message links temporarily reveal the target without saving a
        # different filter; Back and Forward keep the preference and destination.
        await evaluate(instance, "filterView.jumpToSeq(1)")
        await until(instance, "filterView.findEventNode(1).getBoundingClientRect().height>0")
        assert await evaluate(instance, "chatLogMask(0,%d)===0 && filterView.inner.querySelectorAll('.chat-filter-reveal').length===1" % sid)
        await evaluate(instance, "filterView.jumpToSeq(2)")
        await until(instance, "filterView.navigationSeq===2 && filterView.findEventNode(2).getBoundingClientRect().height>0")
        await evaluate(instance, "history.back(); true")
        await until(instance, "filterView.navigationSeq===1 && filterView.findEventNode(1).getBoundingClientRect().height>0")
        await evaluate(instance, "history.forward(); true")
        await until(instance, "filterView.navigationSeq===2 && filterView.findEventNode(2).getBoundingClientRect().height>0")
        assert await evaluate(instance, "chatLogMask(0,%d)===0 && chatLogMask(0,1)===7" % sid)
    finally:
        for console in (instance, peer):
            await evaluate(console, """closeAllMenus(null); setChatLogMask(0,%d,7); closeTab('s:0:%d');
                activateTab('s:0:1'); window.demoView=sessionViewFor(0,1); applyTheme('dark');
                delete window.filterView; delete window.filterVisible; true""" % (sid, sid))
            await until(console, "!!demoView && demoView.draftReady")
        runner.drop_hub(sid)
        db.delete_session(sid)
        runner.broadcast_sessions()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: chat filters cover eight combinations, live and folded history, scroll anchors, pointer/keyboard menus, pending input, reload, independent readers and Back/Forward on desktop/phone in both themes", flush=True)


async def reply_image_checks(instance, capture=False):
    await evaluate(instance, r"""(() => {
        const canvas=document.createElement('canvas');canvas.width=1200;canvas.height=600;
        const c=canvas.getContext('2d');c.fillStyle='#19364c';c.fillRect(0,0,1200,600);
        c.fillStyle='#63c8ba';c.fillRect(40,40,1120,520);
        c.fillStyle='#19364c';c.font='48px sans-serif';c.fillText('Harbor image preview',100,180);
        c.font='32px sans-serif';c.fillText('1200 × 600 · fits the conversation',100,250);
        c.fillRect(100,320,280,120);c.fillRect(460,320,280,120);c.fillRect(820,320,280,120);
        const large=canvas.toDataURL();canvas.width=120;canvas.height=60;
        c.fillStyle='#63c8ba';c.fillRect(0,0,120,60);
        window.imageTestNode=demoView.buildEventNode({kind:'assistant',data:{text:
            'Large image preview\n\n![Harbor preview]('+large+')\n\nSmall images keep their natural size.\n\n![Small preview]('+canvas.toDataURL()+')'}});
        demoView.inner.appendChild(imageTestNode);
    })()""")
    try:
        await until(instance, "[...imageTestNode.querySelectorAll('img')].length===2 && [...imageTestNode.querySelectorAll('img')].every(i=>i.complete && i.naturalWidth>0)")
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone"), (320, 640, "narrow")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); imageTestNode.scrollIntoView({block:'end'}); true" % json.dumps(theme))
                await evaluate(instance, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                result = await evaluate(instance, """(() => {
                    const imgs=[...imageTestNode.querySelectorAll('img')];
                    const box=imageTestNode.querySelector('.md').getBoundingClientRect();
                    return demoView.scroll.scrollWidth<=demoView.scroll.clientWidth && imgs.every(i=>{
                        const r=i.getBoundingClientRect();
                        return r.left>=box.left && r.right<=box.right+1 &&
                            r.width<=i.naturalWidth && Math.abs(r.width/r.height-2)<.01;
                    }) && imgs[1].getBoundingClientRect().width===120;
                })()""")
                assert result, (width, theme)
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("reply-image-fixed-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
    finally:
        await evaluate(instance, "imageTestNode.remove(); delete window.imageTestNode; applyTheme('dark'); true")
    print("PASS: large reply images fit the transcript without distortion or horizontal overflow; small images retain their natural size in both themes", flush=True)


async def image_viewer_checks(instance, capture=False):
    """A sent image opens full screen from its thumbnail, behaving the way a
    picture viewer is expected to. Real clicks, wheel turns, drags, double
    clicks, keys and taps against Chromium's own layout: the picture grows out
    of the pressed thumbnail and settles fitted between the caption and the
    zoom bar - never past its own pixels - centred in the window; a wheel
    zooms about the pointer, a drag pans a zoomed picture and never leaves a
    gap at its edges, a double click zooms where it lands and back, the keys
    zoom, fit and page, the bar's download saves the picture shown under its
    own name, its Copy puts it on the clipboard as PNG at its own size, and a
    magnified picture is drawn with square pixels. Escape, a
    press beside the picture and Back close it at once while the picture
    flies home to its thumbnail, focus returns to the thumbnail that opened
    it, and Forward opens it again on the picture last shown. On a phone in
    both themes a tap opens it with the arrows' width given to the picture,
    two fingers zoom about their middle, a double tap zooms, a swipe pages
    and a pull closes; with reduced motion nothing flies."""
    page = instance.page_session
    settled = ("Promise.all(document.getAnimations().filter(a => a.effect && "
               "a.effect.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {})))"
               ".then(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))))")
    geometry = """(() => {
        const v = imageViewerOpen;
        if (!v) return null;
        const r = v.img.getBoundingClientRect(), head = v.head.getBoundingClientRect();
        const bar = v.bar.getBoundingClientRect(), prev = v.prevButton.getBoundingClientRect();
        return {s: v.s, x: v.x, y: v.y, fit: v.fit, index: v.index, w: v.width, h: v.height, ready: v.ready,
            left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height,
            headBottom: head.bottom, barTop: bar.top, barBottom: bar.bottom, navRight: prev.width ? prev.right : 0,
            vw: innerWidth, vh: innerHeight, meta: v.meta.textContent, name: v.name.textContent,
            level: v.level.textContent, href: v.downloadLink.getAttribute('href'),
            download: v.downloadLink.download, rendering: getComputedStyle(v.img).imageRendering,
            focused: document.activeElement === v.m || v.m.contains(document.activeElement),
            layers: (history.state && history.state.layers || []).length};
    })()"""
    # the thumbnail on the screen and nothing over it - an earlier lane may
    # leave the phone's drawer open - where a press will land
    thumb = """(async () => { if (typeof closeDrawer === 'function') closeDrawer();
        const b = viewerNode.querySelectorAll('.attach-view')[%d];
        b.scrollIntoView({block: 'center'});
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
        const hit = document.elementFromPoint(x, y);
        return {x, y, hit: !!hit && b.contains(hit), what: hit ? hit.className : ''}; })()"""

    async def settle():
        await evaluate(instance, settled)

    async def mouse(kind, x, y, count=1, buttons=0):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "button": "left" if kind != "mouseMoved" or buttons else "none",
            "buttons": buttons, "clickCount": count}, session=page)

    async def click(x, y, count=1):
        await mouse("mousePressed", x, y, count, 1)
        await mouse("mouseReleased", x, y, count, 0)

    async def key(name, code, vk, text=None):
        for kind in ("keyDown", "keyUp"):
            params = {"type": kind, "key": name, "code": code, "windowsVirtualKeyCode": vk}
            if text and kind == "keyDown":
                params["text"] = text
            await instance.call("Input.dispatchKeyEvent", params, session=page)

    async def touch(kind, *points):
        await instance.call("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [
            {"x": x, "y": y, "id": n} for n, (x, y) in enumerate(points)]}, session=page)

    async def open_by_click(index):
        spot = await evaluate(instance, thumb % index)
        assert spot["hit"], ("the thumbnail is under the press", spot)
        await click(spot["x"], spot["y"])
        await until(instance, "!!imageViewerOpen && imageViewerOpen.ready")
        await settle()
        return await evaluate(instance, geometry)

    def framed(g, multiple=True):
        pad_y = max(g["headBottom"], g["vh"] - g["barTop"]) + 12
        pad_x = max(24, g["navRight"] + 12) if multiple else 24
        assert g["top"] >= pad_y - 0.6 and g["bottom"] <= g["vh"] - pad_y + 0.6, g
        assert g["left"] >= pad_x - 0.6 and g["right"] <= g["vw"] - pad_x + 0.6, g
        assert min(g["top"] - pad_y, g["left"] - pad_x) < 0.6 or abs(g["s"] - 1) < 1e-9, \
            ("the fitted picture fills its frame on one axis", g)
        assert abs((g["left"] + g["right"]) / 2 - g["vw"] / 2) < 0.6, g
        assert abs((g["top"] + g["bottom"]) / 2 - g["vh"] / 2) < 0.6, g
        assert abs(g["width"] / g["height"] - g["w"] / g["h"]) < 0.01 * g["w"] / g["h"], g
        assert g["width"] <= g["w"] + 0.5, ("never past its own pixels", g)

    def shows(g):
        """The drawn picture is where the viewer says it is."""
        assert abs(g["left"] - g["x"]) < 0.6 and abs(g["top"] - g["y"]) < 0.6, g
        assert abs(g["width"] - g["w"] * g["s"]) < 0.6, g

    sid = await evaluate(instance, "demoView.tab.sid")
    preview_ids = []
    for name in ("desktop.png", "phone.png", "detail.png"):
        folder = uploads._new_upload_directory(sid)
        (folder / name).write_bytes(demo_png(1, 1, (99, 200, 186)))
        preview_ids.append(folder.name)
    await evaluate(instance, "window.viewerUploadIds = " + json.dumps(preview_ids))
    await evaluate(instance, r"""(async () => {
        const draw = (w, h, base, accent, label) => new Promise(resolve => {
            const c = document.createElement('canvas'); c.width = w; c.height = h;
            const g = c.getContext('2d');
            g.fillStyle = base; g.fillRect(0, 0, w, h);
            g.fillStyle = accent; g.fillRect(w * .05, h * .08, w * .9, h * .84);
            g.fillStyle = base; g.font = Math.round(Math.min(w, h) / 9) + 'px sans-serif';
            g.fillText(label, w * .1, h * .3);
            for (let y = 0; y < 8; y++) for (let x = 0; x < 8; x++) {
                g.fillStyle = (x + y) % 2 ? '#ffffff' : '#000000'; g.fillRect(x, y, 1, 1);
            }
            c.toBlob(blob => resolve(URL.createObjectURL(blob)), 'image/png');
        });
        window.viewerUrls = [await draw(2400, 1500, '#19364c', '#63c8ba', 'Harbor desktop'),
                             await draw(900, 1950, '#281c46', '#9d7bff', 'Phone'),
                             await draw(360, 220, '#3c1e14', '#ffb64d', 'Detail')];
        const paths = ['desktop.png', 'phone.png', 'detail.png'].map((name, n) =>
            '/home/mira/.puppy/uploads/' + demoView.tab.sid + '/' + viewerUploadIds[n] + '/' + name);
        paths.forEach((path, n) => demoView.composer.sentThumbs.set(path, viewerUrls[n]));
        window.viewerNode = demoView.buildEventNode({kind: 'user', data: {text: 'The current screens\n' +
            paths.map(path => ATTACH_IMAGE_PREFIX + path + ATTACH_IMAGE_SUFFIX).join('\n')}});
        demoView.inner.appendChild(viewerNode);
        viewerNode.scrollIntoView({block: 'center'});
        await Promise.all([...viewerNode.querySelectorAll('.attach-thumb')].map(img => img.decode()));
        return true;
    })()""")
    try:
        assert await evaluate(instance, """viewerNode.querySelectorAll('.attach-view').length === 3 &&
            getComputedStyle(viewerNode.querySelector('.attach-view')).cursor === 'zoom-in'""")
        before = await evaluate(instance, "(history.state && history.state.layers || []).length")

        # opened by a real click on the second thumbnail, framed and centred
        g = await open_by_click(1)
        assert g["index"] == 1 and g["name"] == "phone.png" and g["meta"] == "900 × 1950 · 2 of 3", g
        assert g["href"] == await evaluate(instance, "viewerUrls[1]") and g["download"] == "phone.png", g
        assert g["focused"] and g["layers"] == before + 1, g
        framed(g)
        shows(g)
        assert g["level"] == str(round(g["s"] * 100)) + "%", g

        # a wheel zooms about the pointer (at whole pixels: Chromium delivers
        # a mouse event's position rounded, whatever was dispatched)
        px, py = round((g["left"] + g["right"]) / 2), round(g["top"] + g["height"] * 0.4)
        point = ((px - g["x"]) / g["s"], (py - g["y"]) / g["s"])
        await mouse("mouseMoved", px, py)
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": px, "y": py,
            "deltaX": 0, "deltaY": -300}, session=page)
        await settle()
        g = await evaluate(instance, geometry)
        assert abs(g["s"] / g["fit"] - math.exp(0.6)) < 1e-6, g
        assert abs((px - g["x"]) / g["s"] - point[0]) < 0.5 and abs((py - g["y"]) / g["s"] - point[1]) < 0.5, \
            ("the picture point under the wheel stays under it", g, point)
        shows(g)

        # a drag pans the zoomed picture, and never past its edge
        y0 = g["y"]
        await mouse("mousePressed", px, py, 1, 1)
        for step in range(1, 6):
            await mouse("mouseMoved", px + 16 * step, py - 30 * step, 0, 1)
        await asyncio.sleep(0.15)
        await mouse("mouseReleased", px + 80, py - 150, 1, 0)
        await settle()
        g = await evaluate(instance, geometry)
        assert abs(g["y"] - (y0 - 150)) < 0.6, ("followed the drag", g, y0)
        assert abs((g["left"] + g["right"]) / 2 - g["vw"] / 2) < 0.6, ("a picture narrower than the window stays centred", g)
        await mouse("mousePressed", px, py, 1, 1)
        for step in range(1, 6):
            await mouse("mouseMoved", px, py + 150 * step, 0, 1)
        await asyncio.sleep(0.15)
        await mouse("mouseReleased", px, py + 750, 1, 0)
        await settle()
        g = await evaluate(instance, geometry)
        assert abs(g["top"]) < 0.6, ("dragged past its edge, it settles flush with it", g)
        shows(g)

        # a double click fits, another zooms to its own pixels where it lands
        await click(px, g["top"] + 200)
        await click(px, g["top"] + 200, 2)
        await settle()
        g = await evaluate(instance, geometry)
        assert abs(g["s"] - g["fit"]) < 1e-9, g
        framed(g)
        await click(px, (g["top"] + g["bottom"]) / 2)
        await click(px, (g["top"] + g["bottom"]) / 2, 2)
        await settle()
        g = await evaluate(instance, geometry)
        assert abs(g["s"] - 1) < 1e-9 and g["level"] == "100%", g
        shows(g)

        # keys: 0 fits, the arrow pages, + magnifies with square pixels
        await key("0", "Digit0", 48, "0")
        await settle()
        await key("ArrowRight", "ArrowRight", 39)
        await until(instance, "imageViewerOpen.ready && imageViewerOpen.index === 2")
        await settle()
        g = await evaluate(instance, geometry)
        assert g["name"] == "detail.png" and g["meta"] == "360 × 220 · 3 of 3" and g["level"] == "100%", g
        assert abs(g["width"] - 360) < 0.6, ("a small picture at its own size", g)
        assert g["download"] == "detail.png" and g["href"] == await evaluate(instance, "viewerUrls[2]"), g
        assert await evaluate(instance, "imageViewerOpen.nextButton.disabled && !imageViewerOpen.prevButton.disabled")
        framed(g)
        # a real press on the bar's download saves the picture shown, by its own name
        saved = Path(instance.root) / "downloads" / "detail.png"
        if saved.exists():
            saved.unlink()
        link = await evaluate(instance, """(() => { const r = imageViewerOpen.downloadLink.getBoundingClientRect();
            return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()""")
        await click(link["x"], link["y"])
        end = time.monotonic() + 10
        while time.monotonic() < end and not (saved.exists() and saved.stat().st_size > 24):
            await asyncio.sleep(0.05)
        data = saved.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and \
            (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")) == (360, 220), data[:24]
        assert await evaluate(instance, "!!imageViewerOpen && imageViewerOpen.index === 2"), "downloading keeps the viewer"
        # a real press on Copy (this page is a secure one) puts the picture on the clipboard as PNG
        await instance.call("Browser.grantPermissions", {"permissions": ["clipboardReadWrite", "clipboardSanitizedWrite"]})
        copy = await evaluate(instance, """(() => { const b = imageViewerOpen.copyButton;
            if (!b.isConnected) return null;
            const r = b.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()""")
        assert copy, "a secure page offers Copy"
        await click(copy["x"], copy["y"])
        await until(instance, "imageViewerOpen.copyButton.classList.contains('done')")
        pasted = await evaluate(instance, """(async () => { const [item] = await navigator.clipboard.read();
            const bitmap = await createImageBitmap(await item.getType('image/png'));
            return {types: [...item.types], width: bitmap.width, height: bitmap.height,
                    label: imageViewerOpen.copyButton.getAttribute('aria-label')}; })()""")
        assert pasted == {"types": ["image/png"], "width": 360, "height": 220, "label": "Copied"}, pasted
        for _ in range(2):
            await key("+", "Equal", 187, "+")
        await settle()
        g = await evaluate(instance, geometry)
        assert abs(g["s"] - 2.25) < 1e-9 and g["rendering"] == "auto", ("smooth while reading", g)
        for _ in range(2):
            await key("+", "Equal", 187, "+")
        await settle()
        g = await evaluate(instance, geometry)
        assert abs(g["s"] - 1.5 ** 4) < 1e-9 and g["rendering"] == "pixelated", ("square pixels when inspecting", g)
        if capture:
            shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=page)
            (BASE / "data" / "image-viewer-zoomed.png").write_bytes(base64.b64decode(shot["data"]))
        await key("PageUp", "PageUp", 33)
        await until(instance, "imageViewerOpen.ready && imageViewerOpen.index === 1")

        # Escape closes at once; the picture flies home; focus returns
        await key("Escape", "Escape", 27)
        assert await evaluate(instance, "!imageViewerOpen && !document.querySelector('.image-viewer')")
        assert await evaluate(instance, "!!document.querySelector('.iv-ghost')"), "the picture flies home"
        assert await evaluate(instance, "(history.state && history.state.layers || []).length") == before
        await settle()
        await until(instance, "!document.querySelector('.iv-ghost')")
        assert await evaluate(instance, "document.activeElement === viewerNode.querySelectorAll('.attach-view')[1]"), \
            "focus is back on the thumbnail that opened it"

        # Back closes, Forward opens a fresh viewer on the picture last shown
        await open_by_click(0)
        await key("ArrowRight", "ArrowRight", 39)
        await until(instance, "imageViewerOpen.ready && imageViewerOpen.index === 1")
        await evaluate(instance, "history.back(); true")
        await until(instance, "!imageViewerOpen && !document.querySelector('.image-viewer')")
        await evaluate(instance, "history.forward(); true")
        await until(instance, "!!imageViewerOpen && imageViewerOpen.ready && imageViewerOpen.index === 1")
        await settle()
        framed(await evaluate(instance, geometry))

        # a press beside the picture closes
        g = await evaluate(instance, geometry)
        await click(g["left"] - 60, g["vh"] / 2)
        await until(instance, "!imageViewerOpen")
        await settle()

        # both themes on the desktop, for the eye
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
            g = await open_by_click(0)
            framed(g)
            if capture:
                shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=page)
                (BASE / "data" / ("image-viewer-desktop-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
            await key("Escape", "Escape", 27)
            await settle()

        # a phone: taps, pinches, double taps, swipes and pulls
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
            "deviceScaleFactor": 2, "mobile": True}, session=page)
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5},
                            session=page)
        try:
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await settle()
                spot = await evaluate(instance, thumb % 0)
                assert spot["hit"], ("the thumbnail is under the tap", theme, spot)
                # straight after the previous pass's pull, a synthetic tap lands in
                # Chromium's own tap suppression after a fling; a finger lifted
                # and put down again takes longer than this
                await asyncio.sleep(0.5)
                await touch("touchStart", (spot["x"], spot["y"]))
                await touch("touchEnd")
                await until(instance, "!!imageViewerOpen && imageViewerOpen.ready")
                await settle()
                g = await evaluate(instance, geometry)
                assert g["navRight"] == 0, ("no arrows on a touch screen", g)
                framed(g)
                assert abs(g["width"] - (390 - 48)) < 0.6, ("the arrows' width goes to the picture", g)
                assert g["barBottom"] <= g["vh"] and g["headBottom"] > 0, g
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=page)
                    (BASE / "data" / ("image-viewer-phone-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
                cx, cy = g["vw"] / 2, g["vh"] / 2
                await touch("touchStart", (cx - 40, cy), (cx + 40, cy))
                for step in range(1, 5):
                    await touch("touchMove", (cx - 40 - 20 * step, cy), (cx + 40 + 20 * step, cy))
                await touch("touchEnd")
                await settle()
                g = await evaluate(instance, geometry)
                assert abs(g["s"] / g["fit"] - 3) < 0.02, ("two fingers 80px apart spread to 240 zoom three times", g)
                assert abs((g["left"] + g["right"]) / 2 - cx) < 1, ("about their middle", g)
                for _ in range(2):
                    await touch("touchStart", (cx, cy))
                    await touch("touchEnd")
                await settle()
                g = await evaluate(instance, geometry)
                assert abs(g["s"] - g["fit"]) < 1e-9, ("a double tap fits again", g)
                await touch("touchStart", (cx + 80, cy))
                for step in range(1, 5):
                    await touch("touchMove", (cx + 80 - 45 * step, cy + 2))
                await touch("touchEnd")
                await until(instance, "imageViewerOpen.ready && imageViewerOpen.index === 1")
                await settle()
                g = await evaluate(instance, geometry)
                assert g["name"] == "phone.png", ("a swipe pages", g)
                framed(g)
                await touch("touchStart", (cx, cy - 100))
                for step in range(1, 6):
                    await touch("touchMove", (cx, cy - 100 + 50 * step))
                await touch("touchEnd")
                await until(instance, "!imageViewerOpen")
                await settle()
        finally:
            await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": False}, session=page)
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
                "deviceScaleFactor": 1, "mobile": False}, session=page)

        # reduced motion: nothing flies in and nothing flies home
        await evaluate(instance, "applyTheme('dark'); true")
        await instance.call("Emulation.setEmulatedMedia", {"features": [
            {"name": "prefers-reduced-motion", "value": "reduce"}]}, session=page)
        try:
            spot = await evaluate(instance, thumb % 2)
            assert spot["hit"], spot
            await click(spot["x"], spot["y"])
            await until(instance, "!!imageViewerOpen && imageViewerOpen.ready")
            assert await evaluate(instance, """!imageViewerOpen.img.classList.contains('iv-anim') &&
                !imageViewerOpen.img.style.clipPath"""), "it opens in place"
            await key("Escape", "Escape", 27)
            assert await evaluate(instance, "!imageViewerOpen && !document.querySelector('.iv-ghost')"), \
                "and closes without a flight"
        finally:
            await instance.call("Emulation.setEmulatedMedia", {"features": []}, session=page)
    finally:
        await evaluate(instance, """(() => {
            if (imageViewerOpen) imageViewerOpen.dialog.close();
            document.querySelectorAll('.iv-ghost').forEach(node => node.remove());
            if (window.viewerNode) viewerNode.remove();
            (window.viewerUrls || []).forEach(url => URL.revokeObjectURL(url));
            delete window.viewerNode; delete window.viewerUrls; applyTheme('dark'); return true;
        })()""")
    print("PASS: sent images open from their thumbnails framed and centred, zoom about the wheel, pan without gaps, "
          "double click, keys, download and copy; Escape, Back, Forward and a press beside close or reopen with focus home; "
          "phone taps, pinches, double taps, swipes and pulls in both themes; reduced motion opens in place", flush=True)


def demo_png(width, height, colour):
    """A real PNG of one colour, built with zlib alone."""
    import struct
    import zlib
    row = b"\x00" + bytes(colour) * width

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + \
            struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


# A 48 x 32 AVIF, blue on its left half and orange on its right, made once
# with ffmpeg's libaom encoder and kept here as bytes: the lane needs no tool.
AVIF_FIXTURE = base64.b64decode(
    "AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUEAAAD5bWV0YQAAAAAAAAAvaGRscgAAAAAAAAAAcGljdAAAAAAAAAAA"
    "AAAAAFBpY3R1cmVIYW5kbGVyAAAAAA5waXRtAAAAAAABAAAAHmlsb2MAAAAARAAAAQABAAAAAQAAASEAAABFAAAAKGlpbmYA"
    "AAAAAAEAAAAaaW5mZQIAAAAAAQAAYXYwMUNvbG9yAAAAAGppcHJwAAAAS2lwY28AAAAUaXNwZQAAAAAAAAAwAAAAIAAAABBw"
    "aXhpAAAAAAMICAgAAAAMYXYxQ4EgAAAAAAATY29scm5jbHgAAgACAAIAAAAAF2lwbWEAAAAAAAAAAQABBAECgwQAAABNbWRh"
    "dAoGOBUv+2CAMjtEQAAAEAAAEOk+gKI8aGy6voCXR5Su5eJYXsfYD4lO1KZGykPWVSSQvlyDCGCoOwJ9Cn58I3/2WEwMgA==")


async def avif_attachment_checks(instance):
    """An AVIF is a picture the agent can view. Picked through the prompt
    box's own file input - Chromium's picker path, with Chromium's own type
    for the file - it is drawn by the box and the node stores a PNG of it at
    its own size under the picture's name; the chip is a picture with its
    thumbnail, the marker an image marker, the node's preview route serves
    the PNG back with the picture's own colours, and a real click opens it in
    the viewer under its new name, which saves it as that PNG."""
    page = instance.page_session
    source = ROOT / "avif-lane" / "shelf-photo.avif"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(AVIF_FIXTURE)
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=page)
    await evaluate(instance, "if (typeof closeDrawer === 'function') closeDrawer();"
                             " demoView.composer.replace(''); true")
    # the type Chromium itself gives the picked file, read as the box reads it
    await evaluate(instance, """(() => { const input = demoView.composer.fileInput;
        window.avifPickedType = null;
        input.addEventListener('change', () => { avifPickedType = input.files[0] && input.files[0].type; },
                               {once: true, capture: true});
        return true; })()""")
    handle = await instance.call("Runtime.evaluate", {"expression": "demoView.composer.fileInput"}, session=page)
    await instance.call("DOM.setFileInputFiles", {"files": [str(source)], "objectId": handle["result"]["objectId"]},
                        session=page)
    await until(instance, "demoView.composer.attachments.length === 1 && !!demoView.composer.attachments[0].path")
    staged = await evaluate(instance, """(async () => {
        const a = demoView.composer.attachments[0];
        const chip = demoView.composer.attachStrip.querySelector('.attach-chip');
        const img = chip.querySelector('img');
        if (img && !img.complete) await new Promise(r => img.addEventListener('load', r, {once: true}));
        return {picked: avifPickedType, name: a.name, path: a.path, type: a.contentType, preview: a.preview,
            size: a.size, chip: chip.className, thumb: img ? [img.naturalWidth, img.naturalHeight] : null,
            message: demoView.composer.message()}; })()""")
    assert staged["picked"] in ("image/avif", ""), ("Chromium's own type for the file", staged)
    assert staged["name"] == "shelf-photo.png" and staged["type"] == "image/png" and staged["preview"], staged
    assert staged["chip"] == "attach-chip image" and staged["thumb"] == [48, 32], staged
    assert staged["path"].endswith("/shelf-photo.png"), staged
    assert staged["message"] == ("[image attached: " + staged["path"] +
                                 " — view it with your image/file tools]"), staged
    stored = Path(staged["path"]).read_bytes()
    assert stored[:8] == b"\x89PNG\r\n\x1a\n" and stored[12:16] == b"IHDR", "the node holds a PNG"
    assert (int.from_bytes(stored[16:20], "big"), int.from_bytes(stored[20:24], "big")) == (48, 32), \
        "at the picture's own size"
    assert staged["size"] == len(stored)
    served = await evaluate(instance, """(async () => {
        const a = demoView.composer.attachments[0];
        const response = await fetch(uploadPreviewUrl(0, a.path), {cache: 'no-store'});
        const bitmap = await createImageBitmap(await response.blob());
        const canvas = document.createElement('canvas');
        canvas.width = bitmap.width; canvas.height = bitmap.height;
        const g = canvas.getContext('2d'); g.drawImage(bitmap, 0, 0);
        const at = (x, y) => [...g.getImageData(x, y, 1, 1).data];
        return {status: response.status, type: response.headers.get('content-type'),
            size: [bitmap.width, bitmap.height], left: at(4, 4), right: at(43, 27)}; })()""")
    assert served["status"] == 200 and served["type"] == "image/png" and served["size"] == [48, 32], served
    for got, want in ((served["left"], (31, 95, 192, 255)), (served["right"], (224, 128, 33, 255))):
        assert all(abs(a - b) <= 20 for a, b in zip(got, want)), ("the picture's own colours", served)
    spot = await evaluate(instance, """(async () => {
        const b = demoView.composer.attachStrip.querySelector('.attach-view');
        b.scrollIntoView({block: 'center'});
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        const r = b.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()""")
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": spot["x"], "y": spot["y"], "button": "none" if kind == "mouseMoved" else "left",
            "buttons": 1 if kind == "mousePressed" else 0, "clickCount": 1}, session=page)
    await until(instance, "!!imageViewerOpen && imageViewerOpen.ready")
    viewer = await evaluate(instance, """({name: imageViewerOpen.name.textContent,
        download: imageViewerOpen.downloadLink.download, size: [imageViewerOpen.width, imageViewerOpen.height]})""")
    assert viewer == {"name": "shelf-photo.png", "download": "shelf-photo.png", "size": [48, 32]}, viewer
    for kind in ("keyDown", "keyUp"):
        await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape",
                                                       "windowsVirtualKeyCode": 27}, session=page)
    await until(instance, "!imageViewerOpen")
    await evaluate(instance, "demoView.composer.removeAttachment(demoView.composer.attachments[0]); "
                             "demoView.composer.replace(''); true")
    await until(instance, "demoView.composer.attachments.length === 0")
    shutil.rmtree(source.parent, ignore_errors=True)
    print("avif attachment checks passed")


async def upload_progress_checks(instance):
    """An uploading chip says how far its file has got. Four files picked
    through the prompt box's own file input to a node that reads them slowly,
    on a desktop and a phone in both themes: every chip's figure
    climbs from the browser's own account of the bytes it has sent, in the
    chip that was there, and never says 100%. On a wide picture it stands
    after the word, on a narrower one and a sliver alone, always whole inside
    the picture; a file card carries it before the size. Nothing moves while
    it counts, nor when it goes. UPLOAD_SHOT names a directory to save what
    each looks like."""
    page = instance.page_session
    shots = os.environ.get("UPLOAD_SHOT")
    lane = ROOT / "upload-lane"
    lane.mkdir(parents=True, exist_ok=True)
    # more than the sockets between them hold, after a PNG's end where nothing reads it
    ballast = os.urandom(7 << 20)
    files = []
    for name, width, height, colour in (("wide.png", 960, 540, (88, 126, 170)), ("photo.png", 800, 600, (150, 120, 92)),
                                        ("tall.png", 450, 1000, (104, 140, 104))):
        (lane / name).write_bytes(demo_png(width, height, colour) + ballast)
        files.append(str(lane / name))
    (lane / "notes.txt").write_bytes(ballast)
    files.append(str(lane / "notes.txt"))
    boxes = """demoView.composer.attachments.map(a => {
        const chip = [...demoView.composer.attachStrip.children].find(c => c._attachment === a);
        const box = n => { if (!n || getComputedStyle(n).display === 'none') return null;
            const r = n.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
        const size = chip.querySelector('.attach-file-size');
        return {name: a.name, same: chip === uploadSeen[a.name].chip, chip: box(chip),
            picture: box(chip.querySelector('.attach-thumb')), note: box(chip.querySelector('.attach-note')),
            word: box(chip.querySelector('.attach-word')), figure: box(chip.querySelector('.attach-percent')),
            shown: chip.querySelector('.attach-percent')?.textContent || '', size: size ? size.textContent : '',
            bytes: fmtBytes(a.size), sizeBox: box(size),
            view: !!chip.querySelector('.attach-view') && document.elementFromPoint(
                (box(chip)[0] + box(chip)[2]) / 2, box(chip)[3] - 10)?.closest('.attach-view') !== null}; })"""

    # The node's end of an upload, taken a little at a time while `slow` is
    # on, from a socket that holds little: the rest waits in the browser,
    # whose count is of what has left it.
    slow, read_chunks = [False], aiohttp.StreamReader.iter_chunked

    def read_slowly(reader, size):
        async def chunks():
            connection = reader._protocol.transport
            if slow[0] and connection is not None:
                connection.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
            async for chunk in read_chunks(reader, 32 * 1024):
                if slow[0]:
                    await asyncio.sleep(0.03)
                yield chunk
        return chunks()

    aiohttp.StreamReader.iter_chunked = read_slowly
    try:
        for width, height, scale, mobile, theme in ((1440, 900, 1, False, "dark"), (1440, 900, 1, False, "light"),
                                                    (390, 844, 2, True, "dark"), (360, 740, 2, True, "light")):
            where = (width, theme)
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile}, session=page)
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); if (typeof closeDrawer === 'function')"
                                     " closeDrawer(); demoView.composer.replace(''); true")
            slow[0] = True
            # each chip's own element as it is first drawn, and every figure it ever showed
            await evaluate(instance, """(() => { window.uploadSeen = {};
                const strip = demoView.composer.attachStrip;
                const note = () => { for (const chip of strip.children) {
                    const a = chip._attachment, figure = chip.querySelector('.attach-percent');
                    if (!a || !figure) continue;
                    const seen = uploadSeen[a.name] ||= {figures: []};
                    seen.chip = chip;
                    if (seen.figures.at(-1) !== figure.textContent) seen.figures.push(figure.textContent);
                } };
                window.uploadWatch = new MutationObserver(note);
                uploadWatch.observe(strip, {childList: true, subtree: true, characterData: true});
                return true; })()""")
            handle = await instance.call("Runtime.evaluate", {"expression": "demoView.composer.fileInput"}, session=page)
            await instance.call("DOM.setFileInputFiles", {
                "files": files, "objectId": handle["result"]["objectId"]}, session=page)
            await until(instance, "demoView.composer.attachments.length === 4 && "
                                  "Object.values(uploadSeen).every(seen => seen.figures.length >= 4)")
            climbed = await evaluate(instance, """Object.values(uploadSeen)
                .map(seen => seen.figures.map(figure => parseInt(figure, 10)))""")
            for seen in climbed:
                assert seen[0] == 0 and seen == sorted(seen) and len(set(seen)) == len(seen) and seen[-1] <= 99, \
                    ("the figure climbs", where, climbed)
            mid = await evaluate(instance, boxes)
            if shots:
                data = await instance.call("Page.captureScreenshot", {"format": "png"}, session=page)
                Path(shots, "upload-{}-{}.png".format(width, theme)).write_bytes(base64.b64decode(data["data"]))
            # one digit and two, read in one go so no progress lands between
            figures = await evaluate(instance, """[0, 7, 10, 42, 99].map(n => {
                for (const a of demoView.composer.attachments)
                    demoView.composer.showUploadProgress(a, n, 100);
                return """ + boxes + "; })")
            for row in figures:
                for a, b in zip(row, figures[0]):
                    assert a["same"] and [a["chip"], a["note"], a["word"], a["figure"], a["sizeBox"]] == \
                        [b["chip"], b["note"], b["word"], b["figure"], b["sizeBox"]], ("nothing moves", where, a, b)
            assert [[a["shown"] for a in row] for row in figures] == [[str(n) + "%"] * 4 for n in (0, 7, 10, 42, 99)]
            for a in mid:
                assert a["same"] and a["shown"].endswith("%") and 0 < int(a["shown"][:-1]) <= 99, (where, a)
                if a["name"] == "notes.txt":
                    assert a["size"] == "Uploading {} · {}".format(a["shown"], a["bytes"]), (where, a)
                    assert a["sizeBox"][3] - a["sizeBox"][1] < 16, ("on one line", where, a)
                    assert a["sizeBox"][2] <= a["chip"][2] - 28, ("clear of the remove button", where, a)
                    continue
                picture, box, figure = a["picture"], a["note"], a["figure"]
                assert picture[0] <= box[0] and box[2] <= picture[2] and box[3] <= picture[3] - 3, \
                    ("the note is whole, inside its picture", where, a)
                assert box[0] <= figure[0] and figure[2] <= box[2], ("and the figure in the note", where, a)
                assert a["view"], ("a press on the note is a press on the picture", where, a)
                assert bool(a["word"]) == (a["name"] == "wide.png"), ("the word where there is room", where, a)
                if a["name"] == "tall.png":
                    assert abs((box[0] + box[2]) - (picture[0] + picture[2])) <= 1, ("centred on a sliver", where, a)
                else:
                    assert abs(box[0] - picture[0] - 4) < 0.6, (where, a)
            slow[0] = False
            await until(instance, "!demoView.composer.sendBlocker() && demoView.composer.attachments.every(a => a.path)")
            done = await evaluate(instance, """({left: demoView.composer.attachStrip.querySelectorAll('.attach-percent,.attach-state').length,
                chips: [...demoView.composer.attachStrip.children].map(c => { const r = c.getBoundingClientRect();
                    return [r.left, r.top, r.right, r.bottom]; })})""")
            assert done["left"] == 0, ("the note goes with the upload", where, done)
            assert done["chips"] == [a["chip"] for a in mid], ("and leaves every chip where it was", where, done, mid)
            await evaluate(instance, "uploadWatch.disconnect(); for (const a of [...demoView.composer.attachments])"
                                     " demoView.composer.removeAttachment(a, true); demoView.composer.replace(''); true")
    finally:
        aiohttp.StreamReader.iter_chunked = read_chunks
        await evaluate(instance, "if (window.uploadWatch) uploadWatch.disconnect(); delete window.uploadSeen;"
                                 " delete window.uploadWatch; applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=page)
        shutil.rmtree(lane, ignore_errors=True)
    print("upload progress checks passed")


async def composer_resize_checks(instance):
    """A chat's box is drawn taller by its top edge, on the sidebar grip's own
    terms, and goes back to its condensed size when its message is sent. In
    real layout on a desktop in both themes: the grip's 1px line lands on the
    box's top border pixel and stays off its rounded corners, its hover and
    drag rules are the sidebar grip's own (one rule for both), a real drag
    lights it and grows the box upward under the pointer with the transcript
    kept at its foot, the box stops where the transcript would keep fewer
    than a few lines, a real double click hands back the box's own size, and
    so does a send. A phone has no grip."""
    page = instance.page_session

    async def mouse(kind, x, y, buttons=0, count=1):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "clickCount": count, "buttons": buttons,
            "button": "none" if kind == "mouseMoved" and not buttons else "left"}, session=page)

    read = """(() => {
        const c = demoView.composer, box = c.box, grip = c.sizeGrip, ta = c.ta;
        const b = box.getBoundingClientRect(), g = grip.getBoundingClientRect();
        const line = getComputedStyle(grip, '::before');
        const probe = document.createElement('span'); probe.style.color = 'var(--acc)';
        document.body.appendChild(probe); const acc = getComputedStyle(probe).color; probe.remove();
        return {first: box.firstElementChild === grip, boxTop: b.top, boxBottom: b.bottom, boxLeft: b.left,
            boxRight: b.right, radius: parseFloat(getComputedStyle(box).borderTopLeftRadius),
            gripTop: g.top, gripLeft: g.left, gripRight: g.right, gripHeight: g.height,
            lineTop: line.top, lineHeight: line.height, lineOpacity: line.opacity,
            lineImage: line.backgroundImage, lineFilter: line.filter, acc,
            cursor: getComputedStyle(grip).cursor, display: getComputedStyle(grip).display,
            active: grip.classList.contains('active'), sized: box.classList.contains('sized'),
            ta: ta.offsetHeight, scroll: demoView.scroll.clientHeight, atBottom: demoView.atBottom(),
            x: g.left + g.width / 2, y: g.top + g.height / 2};
    })()"""
    shared = """(() => {
        const found = {hover: false, active: false};
        for (const sheet of document.styleSheets) {
            let rules; try { rules = sheet.cssRules; } catch (error) { continue; }
            const walk = (list, hovering) => {
                for (const rule of list) {
                    if (rule.cssRules) walk(rule.cssRules, hovering ||
                        /hover\\s*:\\s*hover/.test(rule.conditionText || (rule.media && rule.media.mediaText) || ''));
                    const sel = rule.selectorText || '';
                    if (hovering && sel.includes('.side-resize:hover::before') &&
                        sel.includes('.composer-grip:hover::before')) found.hover = true;
                    if (sel.includes('.side-resize.active::before') &&
                        sel.includes('.composer-grip.active::before')) found.active = true;
                }
            };
            walk(rules, false);
        }
        return found;
    })()"""
    try:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=page)
        assert await evaluate(instance, shared) == {"hover": True, "active": True}, \
            "the grip's hover and drag rules are the sidebar grip's own"
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); "
                           "if (typeof closeDrawer === 'function') closeDrawer(); "
                           "demoView.composer.setSize(null); demoView.composer.replace(''); true")
            await asyncio.sleep(.1)
            empty = (await evaluate(instance, read))["ta"]
            await evaluate(instance, "demoView.composer.replace(Array.from({length: 40}, (_, i) => 'line ' + (i + 1)).join('\\n')); "
                           "demoView.scrollBottom(true); true")
            await asyncio.sleep(.25)
            g = await evaluate(instance, read)
            where = (theme, g)
            assert g["first"] and g["display"] == "block" and g["cursor"] == "row-resize", where
            assert abs(g["gripTop"] + 3 - g["boxTop"]) < .01 and g["lineTop"] == "3px" and \
                g["lineHeight"] == "1px", ("the line lands on the box's top border pixel", where)
            assert g["gripLeft"] >= g["boxLeft"] + g["radius"] - .01 and \
                g["gripRight"] <= g["boxRight"] - g["radius"] + .01, ("off the rounded corners", where)
            assert g["lineOpacity"] == "0" and not g["sized"], ("unseen at rest", where)
            assert g["lineImage"].startswith("linear-gradient(90deg, rgba(0, 0, 0, 0), " + g["acc"]) and \
                g["lineImage"].endswith(g["acc"] + " calc(100% - 30px), rgba(0, 0, 0, 0))") and \
                "drop-shadow" in g["lineFilter"], ("a line that fades in from both ends, its glow with it", where)
            assert g["ta"] == 224 and g["atBottom"], ("a long draft holds the box at its cap", where)
            # a real drag: lit while held, the box grows upward under the pointer
            start = g
            await mouse("mouseMoved", start["x"], start["y"])
            await mouse("mousePressed", start["x"], start["y"], 1)
            for step in range(1, 5):
                await mouse("mouseMoved", start["x"], start["y"] - 50 * step, 1)
            await asyncio.sleep(.3)  # the line's own fade, --t-fast
            held = await evaluate(instance, read)
            assert held["active"] and held["lineOpacity"] == "1", ("lit while held", theme, held)
            # the lit edge as drawn: the border row and the glow two rows above it
            clip = {"x": held["boxLeft"], "y": held["boxTop"] - 2, "scale": 1,
                    "width": held["boxRight"] - held["boxLeft"], "height": 3}
            lit = (await instance.call("Page.captureScreenshot", {"format": "png", "clip": clip},
                                       session=page))["data"]
            assert held["sized"] and held["ta"] == start["ta"] + 200, ("follows the pointer", theme, held)
            assert abs(held["boxBottom"] - start["boxBottom"]) < .01 and \
                abs(held["boxTop"] - (start["boxTop"] - 200)) < .01, ("grows upward", theme, held)
            assert held["atBottom"], ("the transcript keeps its foot", theme, held)
            await mouse("mouseReleased", start["x"], start["y"] - 200, 0)
            await asyncio.sleep(.3)
            let_go = await evaluate(instance, read)
            assert not let_go["active"] and let_go["lineOpacity"] == "0" and \
                let_go["ta"] == held["ta"], ("let go, it stays", theme, let_go)
            rest = (await instance.call("Page.captureScreenshot", {"format": "png", "clip": clip},
                                        session=page))["data"]
            # Along the lit border, how far each pixel has gone from the edge at
            # rest toward the accent, and how much glow stands above it: both
            # rise from nothing at the line's ends beside the corners to full
            # strength two radii in, the same at both ends.
            r, left, right = held["radius"], held["gripLeft"] - held["boxLeft"], held["gripRight"] - held["boxLeft"]
            steps = [1, r / 2, r, 1.5 * r, 2 * r + 2]
            xs = [left + d for d in steps] + [right - d for d in steps] + [clip["width"] / 2]
            edge = await evaluate(instance, """(async (lit, rest, xs, acc) => {
                const rows = async data => {
                    const img = new Image(); img.src = 'data:image/png;base64,' + data; await img.decode();
                    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
                    const g = c.getContext('2d', {willReadFrequently: true}); g.drawImage(img, 0, 0);
                    return (x, y) => [...g.getImageData(Math.floor(x), y, 1, 1).data].slice(0, 3);
                };
                const a = await rows(lit), b = await rows(rest);
                const target = acc.match(/\d+/g).map(Number);
                return xs.map(x => {
                    const on = a(x, 2), off = b(x, 2), want = target.map((v, i) => v - off[i]);
                    const span = want.reduce((t, v) => t + v * v, 0) || 1;
                    const lift = on.map((v, i) => v - off[i]).reduce((t, v, i) => t + v * want[i], 0) / span;
                    const glow = a(x, 0).reduce((t, v, i) => t + Math.abs(v - b(x, 0)[i]), 0);
                    return [lift, glow];
                });
            })(%s, %s, %s, %s)""" % (json.dumps(lit), json.dumps(rest), json.dumps(xs), json.dumps(held["acc"])))
            lifts, glows = [v[0] for v in edge], [v[1] for v in edge]
            for side in (lifts[:5], lifts[5:10]):
                assert side[0] < .3 and side[-1] > .8, ("from nothing beside the corner to full", theme, lifts)
                assert all(b >= a - .05 for a, b in zip(side, side[1:])), ("rising evenly", theme, lifts)
            assert all(abs(a - b) < .15 for a, b in zip(lifts[:5], lifts[5:10])), ("both ends alike", theme, lifts)
            assert lifts[10] > .85, ("full strength between the ends", theme, lifts)
            assert glows[10] > 6 and glows[0] < glows[10] / 2 and glows[5] < glows[10] / 2, \
                ("the glow fades with the line", theme, glows)
            # pulled far past the room: a few lines of the conversation stay
            await mouse("mouseMoved", let_go["x"], let_go["y"])
            await mouse("mousePressed", let_go["x"], let_go["y"], 1)
            await mouse("mouseMoved", let_go["x"], 5, 1)
            await mouse("mouseReleased", let_go["x"], 5, 0)
            tall = await evaluate(instance, read)
            assert abs(tall["scroll"] - 120) <= 1 and tall["ta"] > held["ta"], ("the transcript keeps 120px", theme, tall)
            # a real double click: the box's own size again
            for count in (1, 2):
                await mouse("mousePressed", tall["x"], tall["y"], 1, count)
                await mouse("mouseReleased", tall["x"], tall["y"], 0, count)
            back = await evaluate(instance, read)
            assert not back["sized"] and back["ta"] == 224, ("a double click hands back its own size", theme, back)
            # drawn again, then the message is sent: condensed to one line
            await mouse("mouseMoved", back["x"], back["y"])
            await mouse("mousePressed", back["x"], back["y"], 1)
            await mouse("mouseMoved", back["x"], back["y"] - 150, 1)
            await mouse("mouseReleased", back["x"], back["y"] - 150, 0)
            assert (await evaluate(instance, read))["ta"] == 374
            await evaluate(instance, "demoView.composer.take(); true")
            await asyncio.sleep(.1)
            sent = await evaluate(instance, read)
            assert not sent["sized"] and sent["ta"] == empty < 30, ("sent: one line again", theme, sent, empty)
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True}, session=page)
        await asyncio.sleep(.2)
        assert (await evaluate(instance, read))["display"] == "none", "a phone has no grip"
    finally:
        await evaluate(instance, "demoView.composer.setSize(null); demoView.composer.replace(''); "
                                 "applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=page)
    print("composer resize checks passed")


async def image_mark_checks(instance):
    """A picture waiting in a prompt box takes red boxes and lines for the
    agent, and the bar that offers them keeps one even ring of bar around
    its first and last controls. In real layout on a desktop and phones in
    both themes: the bar inside the screen's width (the narrowest phone's
    buttons a little narrower), a lit box tool and the download as far in
    from the bar's ends as from its top and bottom, every control's corners
    following the bar's at that inset, a real drag drawing a box with
    rounded corners in the picture's red and another a line, the marked copy
    red along that line, and closing handing both to the prompt box.
    MARK_SHOT names a directory to save each bar and its marks for a look."""
    page = instance.page_session
    shots = os.environ.get("MARK_SHOT")
    measure = """(() => {
        const v = imageViewerOpen, bar = v.bar, b = bar.getBoundingClientRect(), cs = getComputedStyle(bar);
        const controls = [...bar.querySelectorAll('.icon-btn,.iv-level')].filter(n =>
            getComputedStyle(n).display !== 'none');
        const f = controls[0].getBoundingClientRect(), l = controls[controls.length - 1].getBoundingClientRect();
        return {first: controls[0].className, last: controls[controls.length - 1].className,
            on: controls[0].classList.contains('on'),
            left: f.left - b.left, right: b.right - l.right, top: f.top - b.top, bottom: b.bottom - f.bottom,
            lastTop: l.top - b.top, lastBottom: b.bottom - l.bottom,
            radius: parseFloat(cs.borderTopLeftRadius), border: parseFloat(cs.borderTopWidth),
            radii: controls.map(n => parseFloat(getComputedStyle(n).borderTopLeftRadius)),
            bar: [b.left, b.top, b.width, b.height], vw: innerWidth,
            line: v.lineButton ? v.lineButton.getAttribute('aria-label') : '',
            tools: [...bar.querySelectorAll('.iv-tool')].map(n => n.classList[2]),
            zoom: [...bar.querySelectorAll('.iv-out,.iv-in')].map(n => getComputedStyle(n).display !== 'none')};
    })()"""

    async def mouse(kind, x, y, buttons=0):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "button": "left" if kind != "mouseMoved" or buttons else "none",
            "buttons": buttons, "clickCount": 1}, session=page)

    async def click(x, y):
        await mouse("mousePressed", x, y, 1)
        await mouse("mouseReleased", x, y, 0)

    async def shot(name, clip):
        if not shots:
            return
        x, y, w, h = clip
        data = await instance.call("Page.captureScreenshot", {"format": "png", "clip": {
            "x": max(0, x - 12), "y": max(0, y - 12), "width": w + 24, "height": h + 24, "scale": 2}},
            session=page)
        Path(shots, name + ".png").write_bytes(base64.b64decode(data["data"]))

    try:
        for width, height, scale, mobile, theme in ((1280, 800, 1, False, "dark"), (1280, 800, 1, False, "light"),
                                                    (390, 844, 2, True, "dark"), (390, 844, 2, True, "light"),
                                                    (360, 740, 2, True, "dark")):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile}, session=page)
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); true")
            spot = await evaluate(instance, r"""(async () => {
                if (typeof closeDrawer === 'function') closeDrawer();
                document.querySelectorAll('.mark-lane').forEach(n => n.remove());
                lsDel('puppy.markColor');
                const c = document.createElement('canvas'); c.width = 800; c.height = 500;
                const g = c.getContext('2d'); g.fillStyle = '#dfe6ee'; g.fillRect(0, 0, 800, 500);
                const url = c.toDataURL('image/png');
                const strip = document.createElement('div');
                strip.className = 'attach-strip mark-lane';
                strip.style.cssText = 'position:fixed;left:20px;top:120px;z-index:5';
                const attachment = {name: 'pasted.png', path: '/u/p', preview: true};
                const chip = attachmentChipNode(attachment, url);
                strip.appendChild(chip); document.body.appendChild(strip);
                window.markApplied = [];
                const box = {markable: () => true, applyMarks(a, list) { markApplied.push(list); return true; }};
                const button = chip.querySelector('.attach-view');
                button._marking = {composer: box, attachment, marks: [], source: ''};
                const img = chip.querySelector('img');
                if (!img.complete) await new Promise(r => { img.addEventListener('load', r, {once: true}); });
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                const r = button.getBoundingClientRect();
                return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()""")
            await click(spot["x"], spot["y"])
            await until(instance, "!!imageViewerOpen && imageViewerOpen.ready && !!imageViewerOpen.boxButton")
            await evaluate(instance, "Promise.all(document.getAnimations().filter(a => a.effect && "
                                     "a.effect.getTiming().iterations !== Infinity)"
                                     ".map(a => a.finished.catch(() => {}))).then(() => true)")
            tool = await evaluate(instance, """(() => { const r = imageViewerOpen.boxButton.getBoundingClientRect();
                return {x: r.left + r.width / 2, y: r.top + r.height / 2,
                        label: imageViewerOpen.boxButton.getAttribute('aria-label')}; })()""")
            assert tool["label"] == "Draw a box", tool
            await click(tool["x"], tool["y"])
            await mouse("mouseMoved", 5, 5)
            g = await evaluate(instance, measure)
            where = (width, theme, g)
            assert g["first"] == "icon-btn iv-tool iv-box on" and g["last"] == "icon-btn iv-download", where
            inset = g["border"] + 4
            for side in ("left", "right", "top", "bottom", "lastTop", "lastBottom"):
                assert abs(g[side] - inset) < 0.6, ("one even ring around the ends", side, where)
            assert all(abs(r - (g["radius"] - inset)) < 0.01 for r in g["radii"]), \
                ("every control's corners follow the bar's", where)
            assert g["tools"] == ["iv-box", "iv-arrow", "iv-line", "iv-color", "iv-undo"] and \
                g["line"] == "Draw a line", where
            assert g["zoom"] == ([False, False] if width <= 440 else [True, True]), \
                ("on a phone the zoom buttons give the tools their room", where)
            assert g["bar"][0] >= 4 and g["bar"][0] + g["bar"][2] <= g["vw"] - 4, ("the bar fits the screen", where)
            await shot("bar-{}-{}".format(width, theme), g["bar"])
            # a real drag across the picture draws a box with rounded corners
            pic = await evaluate(instance, """(() => { const r = imageViewerOpen.img.getBoundingClientRect();
                return [r.left, r.top, r.width, r.height]; })()""")
            ax, ay = pic[0] + pic[2] * 0.25, pic[1] + pic[3] * 0.3
            bx, by = pic[0] + pic[2] * 0.7, pic[1] + pic[3] * 0.65
            await mouse("mouseMoved", ax, ay)
            await mouse("mousePressed", ax, ay, 1)
            await mouse("mouseMoved", (ax + bx) / 2, (ay + by) / 2, 1)
            await mouse("mouseMoved", bx, by, 1)
            await mouse("mouseReleased", bx, by, 0)
            drawn = await evaluate(instance, """(() => { const v = imageViewerOpen, rect = v.marksLayer.querySelector('rect');
                const r = rect && rect.getBoundingClientRect();
                return {marks: v.items[0].marks.map(m => ({...m})), tag: rect ? 'rect' : '',
                        rx: rect ? +rect.getAttribute('rx') : 0, stroke: rect ? rect.getAttribute('stroke') : '',
                        color: IMAGE_MARK_COLOR, screen: r ? [r.left, r.top, r.width, r.height] : null}; })()""")
            assert drawn["tag"] == "rect" and len(drawn["marks"]) == 1, (where, drawn)
            mark = drawn["marks"][0]
            assert mark["kind"] == "box" and mark["r"] > 0 and abs(drawn["rx"] - mark["r"]) < 1e-6, drawn
            assert drawn["stroke"] == drawn["color"], drawn
            assert abs(mark["width"] / mark["height"] - (0.45 * pic[2]) / (0.35 * pic[3])) < 0.02, \
                ("the box between the press and the release", drawn, pic)
            # the colour: the console's own choice menu over the viewer, Escape closing it alone
            spot_of = """(() => { const r = %s.getBoundingClientRect();
                return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()"""
            swatch = await evaluate(instance, spot_of % "imageViewerOpen.colorButton")
            await click(swatch["x"], swatch["y"])
            placed = ("document.querySelectorAll('.choice-menu.dyn .choice-option').length === 8 && "
                      "document.querySelector('.choice-menu.dyn').style.visibility === 'visible'")
            await until(instance, placed)
            menu = await evaluate(instance, """(() => { const menu = document.querySelector('.choice-menu.dyn');
                const rows = [...menu.querySelectorAll('.choice-option')], r = menu.getBoundingClientRect();
                const bar = imageViewerOpen.bar.getBoundingClientRect();
                return {labels: rows.map(row => row.querySelector('.choice-option-label').textContent),
                    swatches: rows.map(row => getComputedStyle(row.querySelector('.choice-swatch')).backgroundColor),
                    selected: rows.filter(row => row.classList.contains('selected')).map(row => row.textContent),
                    top: rows.every(row => { const b = row.getBoundingClientRect();
                        return row.contains(document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2)); }),
                    inside: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight,
                    above: r.bottom <= bar.top,
                    clip: [Math.min(r.left, bar.left), r.top, Math.max(r.right, bar.right) - Math.min(r.left, bar.left),
                           bar.bottom - r.top]}; })()""")
            await shot("menu-{}-{}".format(width, theme), menu["clip"])
            assert menu["labels"] == ["Red", "Orange", "Yellow", "Green", "Blue", "Purple", "Black", "White"], menu
            assert menu["swatches"][0] == "rgb(255, 43, 43)" and menu["swatches"][-1] == "rgb(255, 255, 255)", menu
            assert menu["selected"] == ["Red"] and menu["top"] and menu["inside"] and menu["above"], (where, menu)
            await instance.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
            await instance.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
            await until(instance, "!document.querySelector('.choice-menu.dyn') && !!imageViewerOpen")
            await click(swatch["x"], swatch["y"])
            await until(instance, placed)
            blue = await evaluate(instance, spot_of % "document.querySelectorAll('.choice-menu.dyn .choice-option')[4]")
            await click(blue["x"], blue["y"])
            await until(instance, "!document.querySelector('.choice-menu.dyn') && "
                                  "imageViewerOpen.colorButton.getAttribute('aria-label') === 'Mark color: Blue'")
            await shot("color-{}-{}".format(width, theme), g["bar"])
            # the line tool: a real drag draws a straight blue line between press and release
            tool = await evaluate(instance, """(() => { const r = imageViewerOpen.lineButton.getBoundingClientRect();
                return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()""")
            await click(tool["x"], tool["y"])
            cx, cy = pic[0] + pic[2] * 0.15, pic[1] + pic[3] * 0.85
            dx, dy = pic[0] + pic[2] * 0.85, pic[1] + pic[3] * 0.8
            await mouse("mouseMoved", cx, cy)
            await mouse("mousePressed", cx, cy, 1)
            await mouse("mouseMoved", (cx + dx) / 2, (cy + dy) / 2, 1)
            await mouse("mouseMoved", dx, dy, 1)
            await mouse("mouseReleased", dx, dy, 0)
            lined = await evaluate(instance, """(async () => { const v = imageViewerOpen;
                const line = v.marksLayer.querySelector('line');
                const marks = v.items[0].marks.map(m => ({...m}));
                const mark = marks[marks.length - 1];
                // the copy the agent receives: red along the line, the picture's own colour beside it
                const blob = await imageWithMarks(v.items[0].url, marks);
                const img = new Image(); img.src = URL.createObjectURL(blob); await img.decode();
                const c = document.createElement('canvas'); c.width = img.naturalWidth; c.height = img.naturalHeight;
                const g = c.getContext('2d'); g.drawImage(img, 0, 0);
                const at = (x, y) => [...g.getImageData(Math.round(x), Math.round(y), 1, 1).data];
                const mx = (mark.x1 + mark.x2) / 2, my = (mark.y1 + mark.y2) / 2;
                return {count: marks.length, kind: mark.kind, tool: v.lineButton.classList.contains('on'),
                        stroke: line ? line.getAttribute('stroke') : '', cap: line ? line.getAttribute('stroke-linecap') : '',
                        on: at(mx, my), off: at(mx, my - mark.w * 4), size: [c.width, c.height],
                        mark, box: v.marksLayer.querySelector('rect').getAttribute('stroke')}; })()""")
            assert lined["count"] == 2 and lined["kind"] == "line" and lined["tool"], (where, lined)
            assert lined["stroke"] == "#2f80ff" and lined["cap"] == "round", lined
            assert lined["box"] == "#ff2b2b", ("the box drawn earlier keeps its red", lined)
            mark = lined["mark"]
            assert abs((mark["x2"] - mark["x1"]) / lined["size"][0] - 0.7) < 0.02 and \
                abs((mark["y2"] - mark["y1"]) / lined["size"][1] + 0.05) < 0.02, ("from press to release", lined)
            # the stroke's own blue, give or take its anti-aliased edge
            r, g, b = lined["on"][:3]
            assert b >= 235 and r <= 110 and 100 <= g <= 160, ("the copy is blue on the line", lined)
            assert lined["off"][:3] == [0xdf, 0xe6, 0xee], ("and the picture beside it", lined)
            await shot("marks-{}-{}".format(width, theme), pic)
            await instance.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
            await instance.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
            await until(instance, "!imageViewerOpen && markApplied.length === 1")
            applied = await evaluate(instance, "markApplied[0]")
            assert [(mark["kind"], mark["color"]) for mark in applied] == [("box", "#ff2b2b"), ("line", "#2f80ff")], \
                applied
    finally:
        await evaluate(instance, "document.querySelectorAll('.mark-lane').forEach(n => n.remove()); "
                                 "lsDel('puppy.markColor'); applyTheme('dark'); true")
        await instance.call("Emulation.clearDeviceMetricsOverride", {}, session=page)
    print("PASS: a waiting picture's marking bar fits the screen (the zoom buttons stepping aside on a phone) and "
          "keeps one even ring around its ends with its controls' corners following the bar's; the colour menu "
          "opens over the viewer with Escape closing it alone, and real drags draw a red box and, after a real "
          "pick of blue, a blue line - blue in the marked copy - handed to the prompt box, desktop and phones in "
          "both themes", flush=True)


async def image_original_checks(instance, sid):
    """A marked picture is one press from how it was before its marks, and one
    more from having it back, while it waits and once it is sent. In real
    layout and through the node's own storage: a picture picked through the
    file input, a real drag drawing a box, a real click on Original hiding it
    in place - the picture, the bar and its controls where they were, the
    tools' place holding Revert to original - and another bringing it back;
    Revert and the undo of it; the marked copy stored with its original. After
    a reload, with the page's own memory of the marks gone, the same switch
    shows the node's original over the copy at the same box and zoom, and
    Revert puts that picture back in the message. A copy then sent shows its
    original from the transcript with nothing to revert and downloads it under
    its own name. The head keeps its name, the switch and the close button
    apart on a desktop and phones in both themes. ORIGINAL_SHOT names a
    directory to save what each looks like."""
    page = instance.page_session
    shots = os.environ.get("ORIGINAL_SHOT")
    lane = ROOT / "original-lane"
    lane.mkdir(parents=True, exist_ok=True)
    plain = (223, 230, 238)
    source = lane / "shelf photo.png"
    source.write_bytes(demo_png(900, 600, plain))

    async def mouse(kind, x, y, buttons=0):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "button": "left" if kind != "mouseMoved" or buttons else "none",
            "buttons": buttons, "clickCount": 1}, session=page)

    async def click(expression):
        spot = await evaluate(instance, """(async () => { const node = %s;
            node.scrollIntoView({block: 'center'});
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            const r = node.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
            const hit = document.elementFromPoint(x, y);
            return {x, y, hit: !!hit && (hit === node || node.contains(hit)), what: hit && hit.className}; })()""" % expression)
        assert spot["hit"], (expression, spot)
        await mouse("mouseMoved", spot["x"], spot["y"])
        await mouse("mousePressed", spot["x"], spot["y"], 1)
        await mouse("mouseReleased", spot["x"], spot["y"])

    async def drag(x1, y1, x2, y2):
        box = await evaluate(instance, """(() => { const r = imageViewerOpen.img.getBoundingClientRect();
            return [r.left, r.top, r.width, r.height]; })()""")
        at = lambda fx, fy: (box[0] + box[2] * fx, box[1] + box[3] * fy)
        await mouse("mouseMoved", *at(x1, y1))
        await mouse("mousePressed", *at(x1, y1), 1)
        await mouse("mouseMoved", *at((x1 + x2) / 2, (y1 + y2) / 2), 1)
        await mouse("mouseMoved", *at(x2, y2), 1)
        await mouse("mouseReleased", *at(x2, y2))

    async def escape():
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
        await until(instance, "!imageViewerOpen")

    async def settle():
        await evaluate(instance, "Promise.all(document.getAnimations().filter(a => a.effect && "
                                 "a.effect.getTiming().iterations !== Infinity)"
                                 ".map(a => a.finished.catch(() => {}))).then(() => new Promise(r => "
                                 "requestAnimationFrame(() => requestAnimationFrame(() => r(true)))))")

    async def opened(expression):
        await click(expression)
        await until(instance, "!!imageViewerOpen && imageViewerOpen.ready")
        await settle()

    async def shot(name):
        if shots:
            data = await instance.call("Page.captureScreenshot", {"format": "png"}, session=page)
            Path(shots, name + ".png").write_bytes(base64.b64decode(data["data"]))

    async def pixel(fx, fy):
        """What the screen shows at a share of the picture's box."""
        box = await evaluate(instance, """(() => { const r = imageViewerOpen.img.getBoundingClientRect();
            return [r.left, r.top, r.width, r.height]; })()""")
        data = await instance.call("Page.captureScreenshot", {"format": "png", "clip": {
            "x": box[0] + box[2] * fx - 1, "y": box[1] + box[3] * fy - 1, "width": 2, "height": 2, "scale": 1}},
            session=page)
        return await evaluate(instance, """(async () => { const img = new Image();
            img.src = 'data:image/png;base64,%s'; await img.decode();
            const c = document.createElement('canvas'); c.width = c.height = 2;
            const g = c.getContext('2d'); g.drawImage(img, 0, 0, 2, 2);
            return [...g.getImageData(0, 0, 1, 1).data].slice(0, 3); })()""" % data["data"])

    def is_plain(rgb):
        return all(abs(a - b) <= 3 for a, b in zip(rgb, plain))

    def is_red(rgb):
        return rgb[0] > 200 and rgb[1] < 120 and rgb[2] < 120

    state = """(() => { const v = imageViewerOpen, q = s => v.m.querySelector(s);
        const box = n => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.width, r.height].map(Math.round); };
        const seen = n => !!n && getComputedStyle(n).visibility === 'visible' && getComputedStyle(n).display !== 'none';
        return {button: seen(v.originalButton), disabled: v.originalButton.disabled, text: v.originalButton.textContent,
            pressed: v.originalButton.getAttribute('aria-pressed'), name: v.name.textContent,
            href: v.downloadLink.getAttribute('href'), download: v.downloadLink.download,
            tools: seen(v.boxButton), revert: seen(v.revertButton), marks: seen(v.marksLayer),
            main: seen(v.img), original: seen(v.originalImg), undo: v.undoButton ? !v.undoButton.disabled : null,
            picture: box(v.img), over: box(v.originalImg), bar: box(v.bar),
            controls: [...v.bar.querySelectorAll('.iv-level,.iv-download')].map(box),
            head: {caption: box(q('.iv-caption')), button: box(v.originalButton), close: box(q('.modal-close'))},
            vw: innerWidth}; })()"""
    chip = "demoView.composer.attachStrip.querySelector('.attach-view')"

    async def staged(path=None):
        await evaluate(instance, "if (typeof closeDrawer === 'function') closeDrawer(); "
                                 "lsDel('puppy.markColor'); demoView.composer.replace(''); true")
        handle = await instance.call("Runtime.evaluate", {"expression": "demoView.composer.fileInput"}, session=page)
        await instance.call("DOM.setFileInputFiles", {
            "files": [str(source)], "objectId": handle["result"]["objectId"]}, session=page)
        await until(instance, "demoView.composer.attachments.length === 1 && !!demoView.composer.attachments[0].path")
        return await evaluate(instance, "demoView.composer.attachments[0].path")

    async def landed():
        await until(instance, "demoView.composer.attachments.length === 1 && !demoView.composer.sendBlocker()")
        return await evaluate(instance, "demoView.composer.attachments[0].path")

    def check_head(g, where):
        caption, button, close = g["head"]["caption"], g["head"]["button"], g["head"]["close"]
        assert caption[0] + caption[2] + 6 <= button[0], ("the switch stands clear of the name", where, g)
        assert 6 <= close[0] - button[0] - button[2] <= 12 and close[0] + close[2] <= g["vw"] - 6, \
            ("beside the close button", where, g)
        assert abs(button[1] - close[1]) <= 1 and abs(button[3] - close[3]) <= 1, ("level with the close", where, g)
        assert caption[2] >= 60, ("and leaves the name room", where, g)

    try:
        for width, height, scale, mobile, theme in ((1280, 800, 1, False, "dark"), (1280, 800, 1, False, "light"),
                                                    (390, 844, 2, True, "dark"), (360, 740, 2, True, "light")):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile}, session=page)
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); true")
            where = (width, theme)
            first = await staged()
            await opened(chip)
            g = await evaluate(instance, state)
            assert g["button"] and g["disabled"] and g["text"] == "Original" and g["pressed"] == "false", (where, g)
            assert g["tools"] and not g["revert"] and g["name"] == "shelf photo.png", (where, g)
            check_head(g, where)
            # a real drag draws a box; the switch comes alive
            await click("imageViewerOpen.boxButton")
            await drag(0.3, 0.3, 0.7, 0.7)
            g = await evaluate(instance, state)
            assert not g["disabled"] and g["marks"] and g["undo"], (where, g)
            assert is_red(await pixel(0.5, 0.3)) and is_plain(await pixel(0.5, 0.5)), where
            await shot("editing-{}-{}".format(width, theme))
            before = g
            # what is copied and saved is what is shown
            saved = """(async () => { const v = imageViewerOpen;
                const blob = await imagePngBlob(v.shownPicture(), v.shownMarks());
                const bitmap = await createImageBitmap(blob), c = document.createElement('canvas');
                c.width = bitmap.width; c.height = bitmap.height;
                const g = c.getContext('2d'); g.drawImage(bitmap, 0, 0);
                return {size: [c.width, c.height], name: v.downloadLink.download,
                        at: [...g.getImageData(450, 180, 1, 1).data].slice(0, 3)}; })()"""
            got = await evaluate(instance, saved)
            assert got["size"] == [900, 600] and got["name"] == "shelf photo-marked.png" and is_red(got["at"]), (where, got)
            # Original: the marks out of sight, nothing moved, the tools' place offering the revert
            await click("imageViewerOpen.originalButton")
            g = await evaluate(instance, state)
            assert g["pressed"] == "true" and not g["marks"] and not g["tools"] and g["revert"], (where, g)
            assert is_plain(await pixel(0.5, 0.3)), ("the picture without its marks", where)
            for key in ("picture", "bar", "controls", "head"):
                assert g[key] == before[key], ("a press moves nothing", key, where, g, before)
            assert await evaluate(instance, "!imageViewerOpen.tool"), "no tool draws on what is not shown"
            got = await evaluate(instance, saved)
            assert got["name"] == "shelf photo.png" and is_plain(got["at"]), (where, got)
            await shot("original-{}-{}".format(width, theme))
            await click("imageViewerOpen.originalButton")
            g = await evaluate(instance, state)
            assert g["pressed"] == "false" and g["marks"] and g["tools"] and not g["revert"], (where, g)
            assert is_red(await pixel(0.5, 0.3)), where
            # Revert takes every mark and one undo brings them back
            await click("imageViewerOpen.originalButton")
            await click("imageViewerOpen.revertButton")
            g = await evaluate(instance, state)
            assert g["disabled"] and g["pressed"] == "false" and g["tools"] and not g["revert"] and g["undo"], (where, g)
            assert is_plain(await pixel(0.5, 0.3)), where
            assert await evaluate(instance, "imageViewerOpen.m.contains(document.activeElement) || "
                                            "imageViewerOpen.m === document.activeElement"), "the keys stay with the viewer"
            await click("imageViewerOpen.undoButton")
            assert is_red(await pixel(0.5, 0.3)), ("the undo of a revert", where)
            await escape()
            marked = await landed()
            assert marked.endswith("/shelf photo-marked.png") and marked != first, (where, marked)
            note = Path(marked).parent.parent / ("o" + Path(marked).parent.name)
            assert note.read_text() == Path(first).parent.name and stat.S_IMODE(note.stat().st_mode) == 0o600, \
                ("the node notes what the copy was drawn on", where)
            # this page still holds the marks: they come back to change, with the original a press away
            await opened(chip)
            g = await evaluate(instance, state)
            assert not g["disabled"] and g["marks"], (where, g)
            await click("imageViewerOpen.originalButton")
            g = await evaluate(instance, state)
            assert g["name"] == "shelf photo.png" and g["download"] == "shelf photo.png", (where, g)
            await escape()
            assert await evaluate(instance, "demoView.composer.attachments[0].path") == marked, \
                "looking at the original changes nothing"

            # a page that never drew the marks: the node knows the original
            await evaluate(instance, "demoView.sharedDraft && demoView.sharedDraft.flush ? "
                                     "(demoView.sharedDraft.flush(), true) : true")
            end = time.monotonic() + 10
            while marked not in (db.get_session_draft(sid)["text"] or ""):
                assert time.monotonic() < end, "the draft names the marked copy"
                await asyncio.sleep(.05)
            await instance.call("Page.reload", session=page)
            await until(instance, "typeof state !== 'undefined' && state.sessions.length > 0")
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); openSessionTab(0," + str(sid) +
                           ",state.sessions.find(s=>s.id===" + str(sid) + ")); window.demoView=state.views['s:0:" +
                           str(sid) + "'].activeView(); true")
            await until(instance, "!!demoView.sharedDraft && demoView.draftReady && "
                                  "demoView.composer.attachments.length === 1")
            assert await evaluate(instance, "!demoView.composer.attachments[0].original && "
                                            "demoView.composer.attachments[0].path") == marked
            await evaluate(instance, "if (typeof closeDrawer === 'function') closeDrawer(); true")
            await until(instance, chip + ".querySelector('img').naturalWidth === 900")
            await opened(chip)
            await until(instance, "!imageViewerOpen.originalButton.disabled")
            before = await evaluate(instance, state)
            assert before["name"] == "shelf photo-marked.png" and before["main"] and not before["original"], (where, before)
            assert is_red(await pixel(0.5, 0.3)), where
            await click("imageViewerOpen.originalButton")
            await until(instance, "imageViewerOpen.swapped")
            g = await evaluate(instance, state)
            assert g["original"] and not g["main"] and g["over"] == g["picture"] == before["picture"], \
                ("the original on the same box", where, g)
            assert g["name"] == "shelf photo.png" and Path(first).parent.name in g["href"], (where, g)
            assert is_plain(await pixel(0.5, 0.3)), where
            for key in ("bar", "controls"):
                assert g[key] == before[key], (key, where, g, before)
            assert g["head"]["button"] == before["head"]["button"], \
                ("a shorter name never moves the switch under the pointer", where, g, before)
            check_head(g, where)
            await shot("reloaded-{}-{}".format(width, theme))
            await click("imageViewerOpen.revertButton")
            g = await evaluate(instance, state)
            assert g["original"] and g["disabled"] and g["undo"] and g["tools"], (where, g)
            await escape()
            assert await landed() == first, ("the picture as it was is what the message carries", where)
            assert await evaluate(instance, "demoView.composer.message()") == \
                "[image attached: " + first + " — view it with your image/file tools]"

            # sent: the transcript's own thumbnail opens the marked copy, its original a press away
            await evaluate(instance, """(() => { document.querySelectorAll('.original-lane').forEach(n => n.remove());
                const node = demoView.buildEventNode({kind: 'user', seq: 900001, ts: Date.now() / 1000, data: {
                    text: 'The tunnel, as drawn\\n\\n[image attached: ' + %s + ' \u2014 view it with your image/file tools]'}});
                node.classList.add('original-lane'); demoView.inner.appendChild(node);
                node.scrollIntoView({block: 'center'}); return true; })()""" % json.dumps(marked))
            sent = "document.querySelector('.original-lane .attach-view')"
            await until(instance, sent + ".querySelector('img').naturalWidth === 900 && !" + sent + ".disabled")
            await opened(sent)
            await until(instance, "!imageViewerOpen.originalButton.disabled")
            g = await evaluate(instance, state)
            assert g["button"] and g["undo"] is None and not g["revert"], ("nothing to revert in a sent message", where, g)
            assert is_red(await pixel(0.5, 0.3)), where
            check_head(g, where)
            await click("imageViewerOpen.originalButton")
            await until(instance, "imageViewerOpen.swapped")
            g = await evaluate(instance, state)
            assert g["pressed"] == "true" and g["download"] == "shelf photo.png", (where, g)
            assert is_plain(await pixel(0.5, 0.3)), where
            await shot("sent-original-{}-{}".format(width, theme))
            for kind in ("keyDown", "keyUp"):
                await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "o", "code": "KeyO",
                                                               "windowsVirtualKeyCode": 79}, session=page)
            await until(instance, "!imageViewerOpen.swapped")
            assert is_red(await pixel(0.5, 0.3)), ("the O key flips it back", where)
            await shot("sent-marked-{}-{}".format(width, theme))
            await escape()
            assert await evaluate(instance, "document.activeElement === " + sent), "focus returns to the thumbnail"
            # a picture that was never marked has no switch at all
            await evaluate(instance, """(() => { document.querySelectorAll('.original-lane').forEach(n => n.remove());
                const node = demoView.buildEventNode({kind: 'user', seq: 900002, ts: Date.now() / 1000, data: {
                    text: '[image attached: ' + %s + ' \u2014 view it with your image/file tools]'}});
                node.classList.add('original-lane'); demoView.inner.appendChild(node);
                node.scrollIntoView({block: 'center'}); return true; })()""" % json.dumps(first))
            await until(instance, sent + ".querySelector('img').naturalWidth === 900 && !" + sent + ".disabled")
            await opened(sent)
            await asyncio.sleep(.2)
            assert not (await evaluate(instance, state))["button"], where
            await escape()
            await evaluate(instance, "document.querySelectorAll('.original-lane').forEach(n => n.remove()); "
                                     "demoView.composer.replace(''); true")
    finally:
        await evaluate(instance, "document.querySelectorAll('.original-lane').forEach(n => n.remove()); "
                                 "demoView.composer.replace(''); lsDel('puppy.markColor'); applyTheme('dark'); true")
        await instance.call("Emulation.clearDeviceMetricsOverride", {}, session=page)
        shutil.rmtree(lane, ignore_errors=True)
    print("PASS: a marked picture's original is one press away in the prompt box and in the transcript - drawn here, "
          "after a reload and once sent - at the same box and zoom with nothing moving, Revert puts it back and undo "
          "takes that back, desktop and phones in both themes", flush=True)


async def tool_image_checks(instance):
    """A picture a tool gave the model opens in the same viewer. The node
    stores it (uploads.store_tool_images) and the call's card, built by the
    view itself, wears it as a thumbnail in its folded head - standing in the
    head's centre without growing it - and as the sent image's chip under its
    result: a real click on either opens the viewer on the node's own bytes,
    named for the file the call read, without folding or unfolding the card,
    and Escape brings focus home to the thumbnail."""
    page = instance.page_session
    sid = await evaluate(instance, "demoView.tab.sid")
    stored = uploads.store_tool_images(sid, [{"type": "image/png", "data": base64.b64encode(
        demo_png(640, 360, (99, 200, 186))).decode()}])
    assert len(stored) == 1, stored
    spot = """(async () => { if (typeof closeDrawer === 'function') closeDrawer();
        const b = %s;
        b.scrollIntoView({block: 'center'});
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
        const hit = document.elementFromPoint(x, y);
        return {x, y, hit: !!hit && b.contains(hit)}; })()"""

    async def click(expression):
        point = await evaluate(instance, spot % expression)
        assert point["hit"], (expression, point)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": point["x"], "y": point["y"],
                                "button": "left", "clickCount": 1}, session=page)

    async def escape():
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape",
                                "windowsVirtualKeyCode": 27}, session=page)
        await until(instance, "imageViewerOpen === null")

    await evaluate(instance, """(() => {
        window.toolShot = document.createElement('div');
        const add = event => { const node = demoView.buildEventNode(event); if (node) toolShot.appendChild(node); };
        add({kind: 'tool_use', seq: 1, ts: 1, data: {tool: 'Read', tool_use_id: 'toolu_shot',
             input: {file_path: '/tmp/shots/10-crop.png'}}});
        add({kind: 'tool_result', seq: 2, ts: 2, data: {tool_use_id: 'toolu_shot', content: '[image]',
             is_error: false, images: %s}});
        add({kind: 'tool_use', seq: 3, ts: 3, data: {tool: 'Read', tool_use_id: 'toolu_text',
             input: {file_path: '/tmp/notes.txt'}}});
        add({kind: 'tool_result', seq: 4, ts: 4, data: {tool_use_id: 'toolu_text', content: 'notes', is_error: false}});
        demoView.inner.appendChild(toolShot);
        window.toolCard = toolShot.querySelector('.tool-card');
        return true;
    })()""" % json.dumps(stored))
    try:
        await until(instance, "toolCard.querySelector('.t-thumb img').complete && "
                              "toolCard.querySelector('.t-thumb img').naturalWidth === 640")
        head = await evaluate(instance, """(() => {
            const heads = [...toolShot.querySelectorAll('.tool-head')].map(h => h.getBoundingClientRect());
            const t = toolCard.querySelector('.t-thumb').getBoundingClientRect();
            const state = toolCard.querySelector('.t-state').getBoundingClientRect();
            return {with: heads[0].height, without: heads[1].height, thumb: t.height,
                    centre: t.top + t.height / 2 - (heads[0].top + heads[0].height / 2),
                    before: state.left - t.right, cursor: getComputedStyle(toolCard.querySelector('.t-thumb')).cursor,
                    label: toolCard.querySelector('.t-thumb').getAttribute('aria-label')};
        })()""")
        assert head["with"] == head["without"], ("the picture never grows its head", head)
        assert head["thumb"] == 24 and abs(head["centre"]) < 0.6, head
        assert head["before"] > 0 and head["cursor"] == "zoom-in", head
        assert head["label"] == "View 10-crop.png", head

        await click("toolCard.querySelector('.t-thumb')")
        await until(instance, "!!imageViewerOpen && imageViewerOpen.ready")
        shown = await evaluate(instance, """({name: imageViewerOpen.name.textContent, meta: imageViewerOpen.meta.textContent,
            href: imageViewerOpen.downloadLink.getAttribute('href'), download: imageViewerOpen.downloadLink.download,
            open: toolCard.classList.contains('open')})""")
        assert shown["name"] == "10-crop.png" and shown["meta"] == "640 × 360", shown
        assert shown["href"].endswith("/api/sessions/%d/upload/%s?preview=1" % (sid, stored[0]["id"])), shown
        assert shown["download"] == "10-crop.png" and shown["open"] is False, ("the card stays folded", shown)
        await escape()
        assert await evaluate(instance, "document.activeElement === toolCard.querySelector('.t-thumb')")

        # unfolded, the result shows the sent image's chip and opens the same picture
        await click("toolCard.querySelector('.t-sum')")
        await until(instance, "toolCard.classList.contains('open') && "
                              "toolCard.querySelector('.tool-images .attach-thumb').naturalWidth === 640")
        assert await evaluate(instance, "toolCard.querySelectorAll('.tool-body pre').length === 1 && "
                                        "[...toolCard.querySelectorAll('.tool-body .tb-label')].pop().nextElementSibling"
                                        ".classList.contains('tool-images')"), "the result is the picture, no [image] text"
        await click("toolCard.querySelector('.tool-images .attach-view')")
        await until(instance, "!!imageViewerOpen && imageViewerOpen.ready && imageViewerOpen.name.textContent === '10-crop.png'")
        await escape()
        assert await evaluate(instance, "toolCard.classList.contains('open')")

        # The native call has a path and no returned bytes, including already
        # recorded history. Serve it through its result event on this node.
        native_file = ROOT / "native-tool.png"
        native_file.write_bytes(demo_png(480, 240, (99, 160, 186)))
        use = db.add_event(sid, "tool_use", {"tool": "imageView", "tool_use_id": "native-shot",
                                            "input": {"path": str(native_file)}})
        result = db.add_event(sid, "tool_result", {"tool_use_id": "native-shot",
                                                  "content": "(imageView completed)", "is_error": False})
        await evaluate(instance, """(() => {
            window.nativeCard = demoView.buildEventNode(%s);
            toolShot.appendChild(nativeCard); demoView.buildEventNode(%s);
            nativeCard.scrollIntoView({block: 'center'}); return true;
        })()""" % (json.dumps(use), json.dumps(result)))
        await until(instance, "nativeCard.querySelector('.t-thumb img').naturalWidth === 480 && "
                              "!nativeCard.querySelector('.t-thumb').disabled")
        await click("nativeCard.querySelector('.t-thumb')")
        await until(instance, "imageViewerOpen?.ready && imageViewerOpen.name.textContent === 'native-tool.png'")
        assert await evaluate(instance, "imageViewerOpen.width === 480 && imageViewerOpen.height === 240")
        # Both the source file and an existing stored tool picture disappear
        # without a reload. The open viewer and every thumbnail must agree.
        native_file.unlink()
        uploads._validated_upload_file(sid, stored[0]["id"]).unlink()
        await evaluate(instance, "checkImagePreviews().then(() => true)")
        await until(instance, "!nativeCard.querySelector('.t-thumb') && !nativeCard.querySelector('.attach-view') && "
                              "imageViewerOpen.m.classList.contains('iv-failed')")
        assert await evaluate(instance, "!imageViewerOpen.downloadLink.hasAttribute('href') && !imageViewerOpen.ready")
        await evaluate(instance, "history.back(); true")
        await until(instance, "!imageViewerOpen && !document.querySelector('.image-viewer')")
        assert await evaluate(instance, """new Promise(resolve => {
            window.addEventListener('popstate', () => requestAnimationFrame(() => requestAnimationFrame(() =>
                resolve(!imageViewerOpen && !document.querySelector('.image-viewer')))), {once: true});
            history.forward();
        })"""), "Forward cannot revive a picture known to be missing"
        await evaluate(instance, "toolCard.scrollIntoView({block: 'center'}); checkImagePreviews().then(() => true)")
        await until(instance, "!toolCard.querySelector('.t-thumb') && !toolCard.querySelector('.attach-view')")
    finally:
        await evaluate(instance, """(() => { if (imageViewerOpen) imageViewerOpen.dialog.close();
            document.querySelectorAll('.iv-ghost').forEach(node => node.remove());
            if (window.toolShot) toolShot.remove(); delete window.toolShot; delete window.toolCard;
            delete demoView.toolCards.toolu_shot; delete demoView.toolCards.toolu_text;
            delete demoView.toolCards['native-shot']; delete window.nativeCard; return true; })()""")
    print("PASS: a tool's picture opens in the image viewer from the folded card's head and from its result, "
          "named for the file read, the card never folded by it, its head never grown, focus home on Escape", flush=True)


async def preview_checks(instance, sid):
    """A preview an agent showed, in real Chromium. The node records a real
    preview of a scratch folder whose page reports, by postMessage, what its
    sandbox lets it do: it fetches its own data file, while cookies, storage,
    the console's document and the console's API are out of its reach. The
    node's announcement opens the tab beside the chat without focus; a real
    click shows the page, framed edge to edge under the managed browser's bar
    on a desktop and a phone in both themes; real tab switches leave the page
    as it was (the frame is moved, never reloaded); a second announcement
    reloads it; a real click on the answer's link opens it; Stop asks, and
    ends it on the node; a wrong token is a plain 404."""
    import tempfile
    from puppy import places, previews
    page = instance.page_session
    scratch = Path(tempfile.mkdtemp(prefix="puppy-preview-lane-"))
    (scratch / "data.json").write_text(json.dumps({"value": "harbor"}))
    (scratch / "index.html").write_text("""<!doctype html><html><head><meta charset="utf-8">
<title>Harbor bracket</title><style>html,body{margin:0;height:100%;background:#123}
#mark{position:fixed;inset:0;border:3px solid #f80}</style></head><body><div id="mark"></div><script>
const report = {born: Math.random().toString(36).slice(2)};
try { report.cookie = document.cookie; } catch (e) { report.cookie = 'error:' + e.name; }
try { localStorage.setItem('x', '1'); report.storage = 'ok'; } catch (e) { report.storage = 'error:' + e.name; }
try { report.parent = parent.document.title; } catch (e) { report.parent = 'error:' + e.name; }
const send = () => parent.postMessage({preview: report}, '*');
fetch('data.json').then(r => r.json()).then(j => { report.own = j.value; },
  e => { report.own = 'error:' + e.name; })
  .then(() => fetch('/api/state').then(r => 'status:' + r.status, e => 'error:' + e.name))
  .then(api => { report.api = api; send(); });
addEventListener('message', event => { if (event.data === 'who') send(); });
</script></body></html>""")
    here = await places.visit(str(scratch))
    # the demo session works in an invented folder: the page is in the temporary one
    found = await places.ask(here.real, previews.resolve, db.get_session(sid)["cwd"], here.real)
    assert found["base"] == "temp", found
    item, _ = previews.remember(sid, found, "Harbor bracket")
    tab_id = "p:0:" + item["id"]
    tab = "document.querySelector('.workspace-pane .tab[data-tab-id=\"%s\"]')" % tab_id
    session_tab = "document.querySelector('.workspace-pane .tab[data-tab-id=\"s:0:%d\"]')" % sid

    async def click(expression):
        point = await evaluate(instance, """(async () => { if (typeof closeDrawer === 'function') closeDrawer();
            const b = %s; b.scrollIntoView({block: 'center', inline: 'center'});
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
            const hit = document.elementFromPoint(x, y);
            return {x, y, hit: !!hit && b.contains(hit)}; })()""" % expression)
        assert point["hit"], (expression, point)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": point["x"],
                                "y": point["y"], "button": "left", "clickCount": 1}, session=page)

    async def report(after=0):
        await until(instance, "window.previewReports.length > %d" % after)
        return await evaluate(instance, "previewReports[previewReports.length - 1]")

    await evaluate(instance, """(() => { window.previewReports = [];
        addEventListener('message', event => {
          if (event.data && event.data.preview) previewReports.push(event.data.preview); });
        activateTab('s:0:%d'); return true; })()""" % sid)
    try:
        # the node's announcement opens the tab beside the chat, the chat kept in focus
        runner.hub(sid).preview_activity("", item["id"], name=item["name"])
        await until(instance, "state.tabs.some(t => t.id === %s)" % json.dumps(tab_id))
        assert await evaluate(instance, "state.active") == "s:0:%d" % sid, "the chat keeps the focus"
        placed = await evaluate(instance, """(() => { const pane = workspacePaneForTab(%s);
            return pane.tabs.indexOf(%s) - pane.tabs.indexOf('s:0:%d'); })()""" % (
            json.dumps(tab_id), json.dumps(tab_id), sid))
        assert placed == 1, ("beside its chat", placed)
        title = await evaluate(instance, tab + ".textContent")
        assert title.startswith("Harbor bracket @ "), title
        await click(tab)
        try:
            first = await report()
        except AssertionError:
            dump = await evaluate(instance, """(async () => {
                const view = state.views[%s];
                const r = await fetch(view.url(), {credentials: 'omit'});
                return {src: view.frame && view.frame.src, state: view.root.querySelector('.pv-state-text').textContent,
                  status: r.status, csp: r.headers.get('content-security-policy'), body: (await r.text()).slice(0, 80),
                  active: state.active}; })()""" % json.dumps(tab_id))
            tree = await instance.call("Page.getFrameTree", {}, session=page)
            print("DIAG", dump, json.dumps(tree)[:1500])
            raise
        assert first["own"] == "harbor", ("its own files, by relative fetch", first)
        assert str(first["storage"]).startswith("error:"), ("no storage in the sandbox", first)
        assert str(first["cookie"]).startswith("error:"), ("no cookies in the sandbox", first)
        assert first["parent"] == "error:SecurityError", ("never the console's document", first)
        assert first["api"] != "status:200", ("never the console's API", first)
        measure = """(() => {
            const view = state.views[%s], r = node => node.getBoundingClientRect();
            const frame = view.root.querySelector('.pv-frame'), stage = view.root.querySelector('.br-stage');
            const bar = view.root.querySelector('.br-bar'), where = view.root.querySelector('.pv-where');
            const buttons = [...bar.querySelectorAll('.icon-btn')].map(node => [r(node).width, r(node).height]);
            const toolbar = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--toolbar-h'));
            const f = r(frame), st = r(stage);
            return {sandbox: frame.getAttribute('sandbox'), src: frame.getAttribute('src'),
              fills: Math.abs(f.left - st.left) < 1 && Math.abs(f.right - st.right) < 1 &&
                     Math.abs(f.top - st.top) < 1 && Math.abs(f.bottom - st.bottom) < 1,
              buttons, toolbar, where: where.textContent, whereHeight: r(where).height,
              state: view.root.querySelector('.pv-state-text').textContent,
              open: view.root.querySelector('.pv-open').getAttribute('href'),
              ident: view.root.querySelector('.br-id').textContent,
              owner: view.root.querySelector('.br-owner-text').textContent,
              barOverflow: bar.scrollWidth > bar.clientWidth + 1,
              paneOverflow: view.root.scrollWidth > view.root.clientWidth + 1};
        })()""" % json.dumps(tab_id)
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                "deviceScaleFactor": 2 if mobile else 1, "mobile": mobile}, session=page)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await until(instance, "state.views[%s].root.querySelector('.pv-state-text').textContent "
                                      "=== 'Live'" % json.dumps(tab_id))
                g = await evaluate(instance, measure)
                label = (width, theme)
                assert "allow-scripts" in g["sandbox"] and "allow-same-origin" not in g["sandbox"], (label, g)
                assert g["src"] == "/preview/0/%s/" % item["token"] and g["open"] == g["src"], (label, g)
                assert g["fills"], ("the page fills the stage", label, g)
                assert all(size == [g["toolbar"], g["toolbar"]] for size in g["buttons"]), (label, g)
                assert g["where"] == str(Path(found["real_root"])) + "/", (label, g)
                assert g["whereHeight"] == g["toolbar"], (label, g)
                assert g["ident"] == item["id"] and g["owner"], (label, g)
                assert not g["barOverflow"] and not g["paneOverflow"], (label, g)
                if os.environ.get("PREVIEW_SHOT"):
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=page)
                    Path(os.environ["PREVIEW_SHOT"], "preview-%d-%s.png" % (width, theme)).write_bytes(
                        base64.b64decode(shot["data"]))
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, "applyTheme('dark'); true")
        # real tab switches move the frame without reloading its page
        kept = await evaluate(instance, "typeof Element.prototype.moveBefore === 'function'")
        await click(session_tab)
        await until(instance, "state.active === 's:0:%d'" % sid)
        await click(tab)
        await until(instance, "state.active === %s" % json.dumps(tab_id))
        count = await evaluate(instance, "previewReports.length")
        await evaluate(instance, "state.views[%s].frame.contentWindow.postMessage('who', '*'); true"
                       % json.dumps(tab_id))
        again = await report(count)
        if kept:
            assert again["born"] == first["born"], ("a tab switch never reloads the page", first, again)
        else:
            print("NOTE: this Chromium has no Element.moveBefore; a tab switch reloads a preview")
        # the agent showing it again reloads it where it stands, without focus
        await click(session_tab)
        count = await evaluate(instance, "previewReports.length")
        runner.hub(sid).preview_activity("", item["id"])
        reloaded = await report(count)
        assert reloaded["born"] != first["born"], "a second announcement reloads the page"
        assert await evaluate(instance, "state.active") == "s:0:%d" % sid
        # the answer's link opens it
        await evaluate(instance, """(() => {
            window.previewShot = document.createElement('div');
            const node = demoView.buildEventNode({kind: 'assistant', seq: 1, ts: 1,
              data: {text: 'The bracket viewer is [here](puppy-preview:%s).'}});
            previewShot.appendChild(node); demoView.inner.appendChild(previewShot);
            window.previewLink = previewShot.querySelector('a.md-preview'); return !!previewLink; })()"""
            % item["id"])
        await until(instance, "previewLink.getAttribute('href') === %s" % json.dumps(
            "/preview/0/%s/" % item["token"]))
        await click("previewLink")
        await until(instance, "state.active === %s" % json.dumps(tab_id))
        # a wrong token is a plain 404 from this Puppy
        wrong = await evaluate(instance, """fetch('/preview/0/%s/', {credentials: 'omit'})
            .then(async r => [r.status, await r.text(), r.headers.get('content-security-policy')])"""
            % ("Z" * 32))
        assert wrong[0] == 404 and wrong[1] == "Not found" and wrong[2].startswith("sandbox"), wrong
        # Stop asks, then ends it on the node
        await click("state.views[%s].root.querySelector('.pv-stop')" % json.dumps(tab_id))
        await until(instance, "!!document.querySelector('.modal .btn-danger')")
        assert await evaluate(instance, "document.querySelector('.modal h2').textContent") == \
            "Stop Preview %s?" % item["id"]
        await click("document.querySelector('.modal .btn-danger')")
        await until(instance, "!!state.views[%s].root.querySelector('.pv-dead')" % json.dumps(tab_id))
        assert previews.previews_of(sid) == [], "ended on the node"
        assert await evaluate(instance, "state.views[%s].root.querySelector('.pv-dead "
                                        ".term-dead-message').textContent" % json.dumps(tab_id)) == \
            "Preview ended"
        await until(instance, "previewLink.classList.contains('unavailable')")
        await click("state.views[%s].root.querySelector('.pv-dead .btn')" % json.dumps(tab_id))
        await until(instance, "!state.tabs.some(t => t.id === %s)" % json.dumps(tab_id))
    finally:
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, """(() => { if (window.previewShot) previewShot.remove();
            delete window.previewShot; delete window.previewLink; delete window.previewReports;
            if (state.tabs.some(t => t.id === %s)) closeTab(%s);
            activateTab('s:0:%d'); return true; })()""" % (json.dumps(tab_id), json.dumps(tab_id), sid))
        previews.forget(sid, item["id"])
        shutil.rmtree(str(scratch), ignore_errors=True)
    print("PASS: a preview opens beside its chat, runs its page sandboxed - its own files, never the "
          "console's cookies, storage, document or API - fills its stage under the browser's bar on a "
          "desktop and a phone in both themes, survives tab switches, reloads when shown again, opens "
          "from its link and stops behind a confirm")


async def shared_file_checks(instance):
    """A file an agent shared, in real layout on a desktop and a phone in both
    themes. The node holds a real share (shared_files.share) and the view
    builds the share tool's card and an answer linking it: the answer's link
    keeps the agent's words with the drawn download glyph standing on their
    line, a link whose file is gone reads in the help colour with no address,
    the folded card's head offers the file without growing and the opened
    card's result carries the file's chip. Real clicks download the node's
    own bytes under the file's own name from the answer and from the head -
    which never folds or unfolds the card - and a press on the gone link
    explains instead of downloading."""
    import tempfile
    from puppy import shared_files
    page = instance.page_session
    sid = await evaluate(instance, "demoView.tab.sid")
    scratch = Path(tempfile.mkdtemp(prefix="puppy-share-lane-"))
    payload = b"solid harbor-bracket\n" + bytes(range(256)) * 64 + b"endsolid harbor-bracket\n"
    (scratch / "bracket.stl").write_bytes(payload)
    share = shared_files.share(sid, str(scratch / "bracket.stl"))
    gone = "f" + "e" * 32
    text = ("Shared bracket.stl (%s) for download in this conversation.\nMarkdown link: %s\n"
            "Put that link in your answer where the user should click; any link text works."
            % (shared_files._size(len(payload)), share["link"]))
    downloads = Path(instance.root) / "downloads"
    saved = downloads / "bracket.stl"
    spot = """(async () => { if (typeof closeDrawer === 'function') closeDrawer();
        const b = %s;
        b.scrollIntoView({block: 'center'});
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        const r = b.getBoundingClientRect(), x = r.left + Math.min(r.width / 2, 12), y = r.top + r.height / 2;
        const hit = document.elementFromPoint(x, y);
        return {x, y, hit: !!hit && b.contains(hit)}; })()"""

    async def click(expression):
        point = await evaluate(instance, spot % expression)
        assert point["hit"], (expression, point)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": point["x"], "y": point["y"],
                                "button": "left", "clickCount": 1}, session=page)

    async def downloaded():
        end = time.monotonic() + 10
        while time.monotonic() < end and not (saved.exists() and saved.stat().st_size == len(payload)):
            await asyncio.sleep(.05)
        assert saved.exists() and saved.read_bytes() == payload, "the node's own bytes, by the file's own name"
        saved.unlink()

    await evaluate(instance, """(() => {
        window.shareShot = document.createElement('div');
        const add = event => { const node = demoView.buildEventNode(event); if (node) shareShot.appendChild(node); };
        add({kind: 'tool_use', seq: 1, ts: 1, data: {tool: 'mcp__puppy_files__share_file', tool_use_id: 'toolu_share',
             input: {path: 'build/bracket.stl'}}});
        add({kind: 'tool_result', seq: 2, ts: 2, data: {tool_use_id: 'toolu_share', content: %s, is_error: false}});
        add({kind: 'tool_use', seq: 3, ts: 3, data: {tool: 'Read', tool_use_id: 'toolu_plain',
             input: {file_path: '/tmp/notes.txt'}}});
        add({kind: 'tool_result', seq: 4, ts: 4, data: {tool_use_id: 'toolu_plain', content: 'notes', is_error: false}});
        add({kind: 'assistant', seq: 5, ts: 5, data: {text: %s}});
        demoView.inner.appendChild(shareShot);
        window.shareCard = shareShot.querySelector('.tool-card');
        window.shareAnswer = shareShot.querySelector('.msg-assistant');
        return true;
    })()""" % (json.dumps(text), json.dumps(
        "The bracket is ready: [bracket.stl](puppy-file:%s). Last week's [print log](puppy-file:%s) is gone, "
        "and [the guide](https://example.test/guide) explains the supports." % (share["id"], gone))))
    measure = """(() => {
        const r = node => node.getBoundingClientRect();
        const [link, lost] = shareAnswer.querySelectorAll('a.md-file');
        const web = shareAnswer.querySelector('a:not(.md-file)');
        const icon = r(link.querySelector('.md-file-icon svg')), box = r(link);
        const lastLine = node => {
            const range = document.createRange();
            range.selectNodeContents(node.firstChild);
            const rects = [...range.getClientRects()];
            return rects[rects.length - 1];
        };
        const words = lastLine(link), lostWords = lastLine(lost);
        const lostIcon = r(lost.querySelector('.md-file-icon svg'));
        const heads = [...shareShot.querySelectorAll('.tool-head')].map(r);
        const file = shareCard.querySelector('.t-file'), state = shareCard.querySelector('.t-state');
        const style = getComputedStyle(link), lostStyle = getComputedStyle(lost), webStyle = getComputedStyle(web);
        const help = getComputedStyle(document.documentElement).getPropertyValue('--txt3').trim();
        const probe = document.createElement('span');
        probe.style.color = help; document.body.appendChild(probe);
        const helpColour = getComputedStyle(probe).color; probe.remove();
        return {
            words: link.firstChild.textContent, href: link.getAttribute('href'), title: link.title,
            download: link.getAttribute('download'), colour: style.color, webColour: webStyle.color,
            iconGap: icon.left - words.right, iconCentre: icon.top + icon.height / 2 - (words.top + words.height / 2),
            iconSize: [icon.width, icon.height],
            lostGap: lostIcon.left - lostWords.right,
            lostCentre: lostIcon.top + lostIcon.height / 2 - (lostWords.top + lostWords.height / 2),
            copied: (() => { const range = document.createRange(); range.selectNodeContents(shareAnswer);
                const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range);
                const text = selection.toString(); selection.removeAllRanges(); return text; })(),
            lostHref: lost.getAttribute('href'), lostColour: lostStyle.color, helpColour,
            lostLine: lostStyle.textDecorationLine, lostCursor: lostStyle.cursor, lostTitle: lost.title,
            headWith: heads[0].height, headWithout: heads[1].height,
            fileSize: [r(file).width, r(file).height],
            fileCentre: r(file).top + r(file).height / 2 - (heads[0].top + heads[0].height / 2),
            beforeState: r(state).left - r(file).right, fileLabel: file.getAttribute('aria-label'),
            fileHref: file.getAttribute('href'), overflow: shareAnswer.scrollWidth > shareAnswer.clientWidth + 1,
        };
    })()"""
    try:
        await until(instance, "shareAnswer.querySelectorAll('a.md-file').length === 2 && "
                              "shareAnswer.querySelectorAll('a.md-file')[0].title.startsWith('Download bracket.stl')")
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                "deviceScaleFactor": 2 if mobile else 1, "mobile": mobile}, session=page)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); shareAnswer.scrollIntoView({block: 'center'}); true"
                               % json.dumps(theme))
                g = await evaluate(instance, measure)
                label = (width, theme)
                assert g["words"] == "bracket.stl" and g["download"] == "", (label, g)
                assert g["href"].endswith("/api/sessions/%d/files/%s" % (sid, share["id"])), (label, g)
                assert g["title"] == "Download bracket.stl · %s" % await evaluate(
                    instance, "fmtBytes(%d)" % len(payload)), (label, g)
                assert g["colour"] == g["webColour"], ("a share reads as a link", label, g)
                assert 2 <= g["iconGap"] <= 4.5 and abs(g["iconCentre"]) <= 1.5, ("the glyph on its line", label, g)
                assert 2 <= g["lostGap"] <= 4.5 and abs(g["lostCentre"]) <= 1.5, ("never wrapped from its words", label, g)
                assert "\u2060" not in g["copied"] and "bracket.stl. Last week" in g["copied"].replace("\n", " "), \
                    ("a copy of the answer is its words", label, g["copied"])
                assert g["iconSize"] == [12, 12] and not g["overflow"], (label, g)
                assert g["lostHref"] is None and g["lostColour"] == g["helpColour"], ("gone reads as gone", label, g)
                assert g["lostLine"] == "none" and g["lostCursor"] == "default", (label, g)
                assert g["lostTitle"] == "This file is no longer available", (label, g)
                assert g["headWith"] == g["headWithout"], ("the head never grows", label, g)
                assert g["fileSize"] == [24, 24] and abs(g["fileCentre"]) < 0.6 and g["beforeState"] > 0, (label, g)
                assert g["fileLabel"] == "Download bracket.stl" and g["fileHref"] == g["href"], (label, g)
                if os.environ.get("SHARE_SHOT"):
                    clip = await evaluate(instance, """(() => {
                        const a = shareCard.getBoundingClientRect(), b = shareAnswer.getBoundingClientRect();
                        return {x: Math.min(a.left, b.left) - 8, y: a.top - 8, width: Math.max(a.right, b.right) -
                                Math.min(a.left, b.left) + 16, height: b.bottom - a.top + 16, scale: 2}; })()""")
                    shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": clip}, session=page)
                    Path(os.environ["SHARE_SHOT"], "share-%d-%s.png" % (width, theme)).write_bytes(
                        base64.b64decode(shot["data"]))
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, "applyTheme('dark'); true")
        if saved.exists():
            saved.unlink()
        # a real click on the answer's link downloads the shared bytes
        await click("shareAnswer.querySelector('a.md-file')")
        await downloaded()
        # the folded card's head downloads too, and the card stays folded
        await click("shareCard.querySelector('.t-file')")
        await downloaded()
        assert await evaluate(instance, "!shareCard.classList.contains('open')"), "the card never folds or unfolds"
        # opened, the result carries the file's chip, which downloads the same bytes
        await click("shareCard.querySelector('.t-sum')")
        await until(instance, "shareCard.classList.contains('open') && "
                              "shareCard.querySelector('.tool-body a.attach-chip.shared-file .attach-file-size')"
                              ".textContent === fmtBytes(%d)" % len(payload))
        chip = await evaluate(instance, """(() => { const c = shareCard.querySelector('a.attach-chip.shared-file');
            return {name: c.querySelector('.attach-file-name').textContent, pre: !!c.closest('.tool-body'),
                    strips: shareShot.querySelectorAll('.attach-strip.shared-files').length}; })()""")
        assert chip == {"name": "bracket.stl", "pre": True, "strips": 1}, chip
        if os.environ.get("SHARE_SHOT"):
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                clip = await evaluate(instance, """(async () => {
                    const strip = shareCard.querySelector('.attach-strip.shared-files');
                    strip.scrollIntoView({block: 'center'});
                    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                    const label = [...shareCard.querySelectorAll('.tb-label')].pop().getBoundingClientRect();
                    const a = shareCard.getBoundingClientRect(), b = strip.getBoundingClientRect();
                    return {x: a.left - 8, y: label.top - 12, width: a.width + 16, height: b.bottom - label.top + 28,
                            scale: 2}; })()""")
                shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": clip}, session=page)
                Path(os.environ["SHARE_SHOT"], "share-open-%s.png" % theme).write_bytes(base64.b64decode(shot["data"]))
            await evaluate(instance, "applyTheme('dark'); true")
        await click("shareCard.querySelector('a.attach-chip.shared-file')")
        await downloaded()
        assert await evaluate(instance, "shareCard.classList.contains('open')")
        # a press on the gone file explains, and downloads nothing
        before = sorted(child.name for child in downloads.iterdir()) if downloads.exists() else []
        await click("shareAnswer.querySelectorAll('a.md-file')[1]")
        await until(instance, "[...document.querySelectorAll('.toast')].some(t => "
                              "t.textContent.includes('Could not download the file · it is no longer available'))")
        await asyncio.sleep(.5)
        after = sorted(child.name for child in downloads.iterdir()) if downloads.exists() else []
        assert after == before, ("nothing downloads", before, after)
    finally:
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, """(() => { if (window.shareShot) shareShot.remove();
            delete window.shareShot; delete window.shareCard; delete window.shareAnswer;
            delete demoView.toolCards.toolu_share; delete demoView.toolCards.toolu_plain;
            applyTheme('dark'); return true; })()""")
        shutil.rmtree(str(scratch), ignore_errors=True)
        for item in shared_files.shared(sid):
            shutil.rmtree(str(uploads._validated_upload_file(sid, item["id"]).parent), ignore_errors=True)
    print("PASS: a shared file is a link in the answer with the drawn download glyph on its line, a gone one "
          "reads as gone, the share tool's folded head offers it without growing and its result carries its "
          "chip, on a desktop and a phone in both themes; real clicks download the node's bytes by the "
          "file's own name and the gone one explains", flush=True)


async def shared_files_sheet_checks(instance):
    """The Shared files sheet and the Settings card, in real layout on a
    desktop and a phone in both themes, over the node's own files. Real
    presses open the sheet from the chat's session menu, tick a row by its
    name, take a run with Shift, every file and every older copy, and move
    nothing: the list, the line below it and the buttons stand where they
    stood. The ticks share one column, a long list scrolls inside the sheet
    with its rounded corners free of the thumb, and nothing spills sideways.
    Delete asks first, in red, with the focus on Cancel, then takes exactly
    the ticked files off the node's disk, marks their links in the chat as
    gone and leaves the sheet open on what is left. The Settings card lists
    the conversations that hold files, the fullest first, a row opens the
    same sheet, and the card follows a deletion made in it."""
    import tempfile
    from puppy import shared_files
    page = instance.page_session
    sid = await evaluate(instance, "demoView.tab.sid")
    other = next(s["id"] for s in db.list_sessions() if s["id"] != sid and s["name"] and
                 s["name"] not in ("Card spacing", "Phone navigation"))
    scratch = Path(tempfile.mkdtemp(prefix="puppy-share-sheet-"))
    limit = shared_files.MAX_SESSION_BYTES
    shared_files.MAX_SESSION_BYTES = 4 * 1024 * 1024

    def put(session, name, size, at):
        (scratch / name).write_bytes(os.urandom(size))
        item = shared_files.share(session, str(scratch / name))
        os.utime(str(shared_files._session_root(session) / item["id"]), (at, at))
        return item["id"]

    async def key(name, down):
        await instance.call("Input.dispatchKeyEvent", {"type": "keyDown" if down else "keyUp", "key": name,
            "code": name + "Left", "windowsVirtualKeyCode": 16, "modifiers": 8 if down else 0}, session=page)

    async def click(expression, shift=False):
        point = await evaluate(instance, """(async () => { const b = %s;
            b.scrollIntoView({block: 'nearest'});
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            const r = b.getBoundingClientRect(), x = r.left + Math.min(r.width / 2, 40), y = r.top + r.height / 2;
            const hit = document.elementFromPoint(x, y);
            return {x, y, hit: !!hit && (b.contains(hit) || hit.contains(b))}; })()""" % expression)
        assert point["hit"], (expression, point)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": point["x"], "y": point["y"],
                "button": "left", "clickCount": 1, "modifiers": 8 if shift else 0}, session=page)

    async def shot(name):
        if os.environ.get("SHARE_SHOT"):
            image = await instance.call("Page.captureScreenshot", {"format": "png"}, session=page)
            Path(os.environ["SHARE_SHOT"], name + ".png").write_bytes(base64.b64decode(image["data"]))

    async def size(width, height, mobile):
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
            "deviceScaleFactor": 2 if mobile else 1, "mobile": mobile}, session=page)

    now = time.time()
    names = [("bracket.stl", 620_000, 9), ("bracket.stl", 640_000, 5), ("assembly guide.pdf", 310_000, 4),
             ("bracket.stl", 655_000, 1)] + \
        [("harbor-dashboard-phone-screenshots-dark-and-light-%02d.zip" % n, 90_000 + n * 1000, 12 + n) for n in range(10)]
    ids = [put(sid, name, length, now - days * 86400 - 600) for name, length, days in names]
    elsewhere = put(other, "notes.txt", 2048, now - 3600)
    rows = "[...document.querySelectorAll('.shared-files-modal .sf-row')]"
    ticked = rows + ".filter(r => r.querySelector('input').checked).map(r => r.querySelector('.sf-name').textContent)"
    named = rows + ".find(r => r.querySelector('.sf-name').textContent === %s).querySelector('.sf-name')"
    places = """(() => { const r = q => { const b = document.querySelector('.shared-files-modal ' + q).getBoundingClientRect();
        return [b.left, b.top, b.width, b.height]; };
        return [r('.shared-files-list'), r('.sf-picked'), r('#shared-files-close'), r('#shared-files-delete'),
                r('.sf-older'), r('.sf-sort')]; })()"""
    try:
        await evaluate(instance, """(() => { closeDrawer(); activateTab(demoView.tab.id);
            window.sheetAnswer = document.createElement('div');
            sheetAnswer.appendChild(demoView.buildEventNode({kind: 'assistant', seq: 5, ts: 5, data: {text:
                'The [first bracket](puppy-file:%s) and the [latest one](puppy-file:%s).'}}));
            demoView.inner.appendChild(sheetAnswer); return true; })()""" % (ids[0], ids[3]))
        await until(instance, "sheetAnswer.querySelectorAll('a.md-file[title^=Download]').length === 2")
        await click("demoView.root.querySelector('.chat-head .icon-btn[aria-label=\"Session menu\"], "
                    ".chat-head .chat-menu') || demoView.root.querySelector('.ch-menu')")
        await until(instance, "[...document.querySelectorAll('.menu.dyn button')].some(b => b.textContent === 'Shared files')")
        await click("[...document.querySelectorAll('.menu.dyn button')].find(b => b.textContent === 'Shared files')")
        await until(instance, rows + ".length === 14")
        assert await evaluate(instance, "document.activeElement.id") == "shared-files-close"
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            await size(width, height, mobile)
            for theme in ("dark", "light"):
                label = (width, theme)
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                g = await evaluate(instance, """(() => { const m = document.querySelector('.shared-files-modal');
                    const q = s => m.querySelector(s), list = q('.shared-files-list');
                    const mid = n => { const b = n.getBoundingClientRect(); return b.left + b.width / 2; };
                    const tall = n => { const b = n.getBoundingClientRect(); return b.top + b.height / 2; };
                    const box = m.getBoundingClientRect();
                    const rows = [...m.querySelectorAll('.sf-row')];
                    return { facts: [...m.querySelectorAll('.ws-fact')].map(f => f.textContent),
                        tone: q('.wsf-v').className, subject: q('.modal-subject').textContent,
                        newest: rows.slice(0, 3).map(r => r.querySelector('.sf-name').textContent),
                        older: rows.filter(r => r.textContent.includes('older copy')).length,
                        columns: rows.map(r => mid(r.querySelector('input')) - mid(q('.sf-all'))),
                        ends: new Set(rows.map(r => Math.round(r.querySelector('.sf-download').getBoundingClientRect().right))).size,
                        scrolls: list.scrollHeight > list.clientHeight + 1, wide: list.scrollWidth > list.clientWidth,
                        spills: m.scrollWidth > m.clientWidth || m.scrollHeight > m.clientHeight + 1,
                        inside: box.top >= 0 && box.bottom <= innerHeight,
                        track: getComputedStyle(list, '::-webkit-scrollbar-track').marginTop,
                        radius: getComputedStyle(list).borderTopLeftRadius,
                        level: Math.max(...rows.flatMap(r => ['input', '.sf-copy', '.sf-download']
                            .map(s => Math.abs(tall(r.querySelector(s)) - tall(r))))),
                        tools: Math.abs(tall(q('.sf-all')) - tall(q('.sf-older'))),
                        sortWide: Math.abs(q('.sf-sort').getBoundingClientRect().width -
                            list.getBoundingClientRect().width) < 1 }; })()""")
                assert g["subject"] == "Harbor dashboard", (label, g)
                assert g["facts"] == ["Stored3.0 MiB of 4.0 MiB", "Files14"] and g["tone"] == "wsf-v warn", (label, g)
                assert g["level"] < 1.1 and g["tools"] < 1.1, ("each row on one centre", label, g)
                assert g["sortWide"] is mobile, ("a phone's sort spans the list", label, g)
                assert g["newest"] == ["bracket.stl", "assembly guide.pdf", "bracket.stl"] and g["older"] == 2, (label, g)
                assert max(abs(x) for x in g["columns"]) < .6 and g["ends"] == 1, ("one column", label, g)
                assert g["scrolls"] and not g["wide"] and not g["spills"] and g["inside"], (label, g)
                assert g["track"] == g["radius"], ("the thumb keeps out of the corners", label, g)
                # every way to tick, and nothing moves under any of them
                before = await evaluate(instance, places)
                assert await evaluate(instance, "document.querySelector('#shared-files-delete').disabled")
                await click(rows + "[1].querySelector('.sf-name')")
                assert await evaluate(instance, ticked) == ["assembly guide.pdf"], label
                assert await evaluate(instance, "document.querySelector('.sf-all').indeterminate")
                await key("Shift", True)
                await click(rows + "[4].querySelector('.sf-name')", shift=True)
                await key("Shift", False)
                assert len(await evaluate(instance, ticked)) == 4, label
                assert await evaluate(instance, "getSelection().toString()") == "", "a run selects no text"
                assert await evaluate(instance, places) == before, label
                await shot("sheet-%d-%s" % (width, theme))
                await click("document.querySelector('.sf-all')")
                assert len(await evaluate(instance, ticked)) == 14, label
                await click("document.querySelector('.sf-older')")
                assert await evaluate(instance, ticked) == ["bracket.stl"] * 2, label
                assert (await evaluate(instance, "document.querySelector('.sf-picked').textContent")) == \
                    "2 files selected · " + await evaluate(instance, "fmtBytes(1260000)"), label
                assert await evaluate(instance, places) == before, label
                await click("document.querySelector('.sf-all')")
                await click("document.querySelector('.sf-all')")
                assert await evaluate(instance, ticked) == [], label
        await evaluate(instance, "applyTheme('dark'); true")
        await size(1440, 900, False)
        # sorted otherwise, the same files
        await click("[...document.querySelectorAll('.sf-sort .seg-btn')][1]")
        assert await evaluate(instance, rows + ".slice(0, 4).map(r => r.querySelector('.sf-sub').textContent"
                              ".split(' · ')[0])") == [await evaluate(instance, "fmtBytes(%d)" % n)
                                                        for n in (655000, 640000, 620000, 310000)]
        await click("[...document.querySelectorAll('.sf-sort .seg-btn')][0]")
        # Delete asks; Cancel keeps everything
        await click("document.querySelector('.sf-older')")
        await click("document.querySelector('#shared-files-delete')")
        await until(instance, "document.querySelectorAll('.modal').length === 2")
        asked = await evaluate(instance, """(() => { const m = [...document.querySelectorAll('.modal')].pop();
            return [m.querySelector('h2').textContent, document.activeElement.textContent,
                    m.querySelector('#mc-yes').className]; })()""")
        assert asked == ["Delete 2 shared files?", "Cancel", "btn btn-danger btn-solid"], asked
        await shot("sheet-confirm")
        await click("document.querySelector('#mc-no')")
        await until(instance, "document.querySelectorAll('.modal').length === 1")
        assert len(shared_files.shared(sid)) == 14 and len(await evaluate(instance, ticked)) == 2
        # then it deletes what was ticked, and only that
        await click("document.querySelector('#shared-files-delete')")
        await until(instance, "!!document.querySelector('#mc-yes')")
        await click("document.querySelector('#mc-yes')")
        await until(instance, rows + ".length === 12")
        left = [item["id"] for item in shared_files.shared(sid)]
        assert len(left) == 12 and ids[0] not in left and ids[1] not in left and ids[3] in left
        assert await evaluate(instance, "[...document.querySelectorAll('.toast')].some(t => "
                                        "t.textContent.includes('2 shared files deleted · 1.2 MiB freed'))")
        assert await evaluate(instance, "[...sheetAnswer.querySelectorAll('a.md-file')].map(a => "
                              "a.classList.contains('unavailable'))") == [True, False], "the chat's links say so"
        assert await evaluate(instance, "document.querySelector('.sf-older').classList.contains('hidden') && "
                              "document.querySelector('#shared-files-delete').disabled && "
                              "document.activeElement.id === 'shared-files-close'")
        # a file deleted elsewhere leaves the open sheet, announced by the node
        gone = await evaluate(instance, "fetch('/api/sessions/%d/files/delete', {method: 'POST', headers: "
                              "{'Content-Type': 'application/json'}, body: JSON.stringify({ids: ['%s']})})"
                              ".then(r => r.status)" % (sid, ids[-1]))
        assert gone == 200
        await until(instance, rows + ".length === 11")
        await click("document.querySelector('#shared-files-close')")
        await until(instance, "!document.querySelector('.modal')")
        # the Settings card: every conversation, the fullest first
        await evaluate(instance, "openSettingsTab(); true")
        card = "[...document.querySelectorAll('.shared-files-card .sf-session')]"
        await until(instance, card + ".length >= 2")
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            await size(width, height, mobile)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); closeDrawer(); document.querySelector('.shared-files-card')"
                               ".scrollIntoView({block: 'center'}); true" % json.dumps(theme))
                g = await evaluate(instance, """(() => { const c = document.querySelector('.shared-files-card');
                    const rows = %s; return { names: rows.map(r => r.querySelector('.sf-name').textContent),
                        subs: rows.map(r => r.querySelector('.sf-sub').textContent),
                        total: c.querySelector('#shared-files-total').textContent,
                        ends: new Set(rows.map(r => Math.round(r.querySelector('.sf-held').getBoundingClientRect().right))).size,
                        wide: c.scrollWidth > c.clientWidth }; })()""" % card)
                assert g["ends"] == 1 and not g["wide"], (width, theme, g)
                assert "in 12 files · 2 conversations" in g["total"], g
                assert "11 files" in g["subs"][0] and "1 file" in g["subs"][1], g
                await shot("card-%d-%s" % (width, theme))
        await evaluate(instance, "applyTheme('dark'); true")
        await size(1440, 900, False)
        await click(card + "[1]")
        await until(instance, rows + ".length === 1")
        await click(named % json.dumps("notes.txt"))
        await click("document.querySelector('#shared-files-delete')")
        await until(instance, "!!document.querySelector('#mc-yes')")
        assert await evaluate(instance, "[...document.querySelectorAll('.modal')].pop().querySelector("
                              "'.modal-subject').textContent") == "notes.txt"
        await click("document.querySelector('#mc-yes')")
        await until(instance, "document.querySelector('.shared-files-modal .shared-files-list').textContent === "
                              "'No shared files'")
        assert shared_files.shared(other) == [] and elsewhere
        await until(instance, card + ".length === 1")
        # Back closes the sheet, Forward opens it afresh on the same conversation
        await evaluate(instance, "history.back(); true")
        await until(instance, "!document.querySelector('.modal')")
        await evaluate(instance, "history.forward(); true")
        await until(instance, "!!document.querySelector('.shared-files-modal')")
        await evaluate(instance, "modalStack[modalStack.length - 1].close(); true")
    finally:
        shared_files.MAX_SESSION_BYTES = limit
        await size(1440, 900, False)
        await evaluate(instance, """(() => { while (modalStack.length) modalStack[modalStack.length - 1].close();
            closeAllMenus(null); if (window.sheetAnswer) sheetAnswer.remove(); delete window.sheetAnswer;
            applyTheme('dark'); closeTab('settings'); activateTab(demoView.tab.id); return true; })()""")
        shutil.rmtree(str(scratch), ignore_errors=True)
        for session in (sid, other):
            shared_files.remove(session, [item["id"] for item in shared_files.shared(session)])
    print("PASS: the Shared files sheet opens from the session menu on a desktop and a phone in both themes, "
          "ticks by row, run, all and older copies without moving anything, deletes exactly the ticked files "
          "behind a red confirm and marks their links gone; the Settings card lists the conversations that "
          "hold files, opens the same sheet and follows its deletions", flush=True)


async def prompt_gutter_checks(instance):
    """The prompt gutter in real layout. A session longer than the page, its
    first prompts not loaded: a pin level with every prompt on the page,
    numbered from the session's first prompt (the node's index) in capsules
    their digits fit, a steer a small violet bead with no time; pins, thread and plates on one line, the thread running
    from under one plate to under the other; the column still aligned with
    the composer. Real clicks on the top plate step back prompt by prompt,
    each landing just under the plate with its pin lit, into history the
    page did not hold, until the first prompt greys it; the bottom plate steps
    back to the tail. A narrow pane makes the gutter's room with every column
    moving together; a phone and a transcript with Questions filtered out
    show none. Both themes. Then the prompt list over a session of four
    hundred prompts, only its newest page loaded, read from the node's
    compact index: a real click opens it beside the gutter, drawing only the
    rows in view with the prompt being read lit; a real wheel takes it to the
    first prompt; typed text and a number filter it; Enter lands a prompt the
    page did not hold under the list button, and a real click on a row lands
    another. Beside every number its turn's mark - a tick, the cross of a
    failed turn, the dash of a stopped one, none for a steer, whose bead and
    rail stay under the capsules - in the tone colours, one pair 4px apart and
    centred; under a real hover the number and the mark light on their own and
    the lit capsule deepens; Shift+Enter lands a final answer the page did not
    hold, a real click on a working turn's spinner takes that window of history
    back to the newest message at the foot, and one on a cross lands where its
    turn failed."""
    page = instance.page_session
    sid = db.create_session("Prompt history", "claude", "/home/mira/projects/harbor", "", "", "", "default")
    steered = {7, 19, 28}
    for turn in range(1, 31):
        db.add_event(sid, "user", {"text": "Step %d of the migration" % turn})
        for index in range(7):
            db.add_event(sid, "assistant", {"text": "Working on step %d, part %d." % (turn, index + 1)})
            if turn in steered and index == 3:
                db.add_event(sid, "user", {"text": "Keep the old column for step %d" % turn, "steering": True,
                                           "request_id": "steer-%d" % turn, "turn_id": "turn-%d" % turn})
        db.add_event(sid, "result", {"ok": True, "duration_ms": 1000})
    # a long closing answer, which a narrower column wraps onto more lines
    db.add_event(sid, "assistant", {"text": " ".join(["The migration notes cover every table, its new column "
                                                      "and the backfill that fills it."] * 80)})
    runner.broadcast_sessions()
    view = "sessionViewFor(0,%d)" % sid
    await until(instance, "!!findSessionMeta(0,%d)" % sid)
    await instance.call("Emulation.setEmulatedMedia", {"features": [
        {"name": "prefers-reduced-motion", "value": "reduce"}]}, session=page)
    await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
        "deviceScaleFactor": 1, "mobile": False}, session=page)
    await evaluate(instance, "openSessionTab(0,%d,findSessionMeta(0,%d)); true" % (sid, sid))
    await until(instance, "!!%s && %s.draftReady && %s.promptGutter.index.size === 33 && "
                          "%s.scroll.querySelectorAll('.prompt-pin').length > 0" % (view, view, view, view))
    measure = """(() => {
        const v = %s, g = v.promptGutter, r = n => n.getBoundingClientRect();
        const scroll = r(v.scroll), up = r(g.up), down = r(g.down), thread = r(g.thread);
        const centre = box => box.left + box.width / 2, middle = box => box.top + box.height / 2;
        const inner = r(v.inner), composer = r(v.composer.box);
        const bubbles = new Map(g.bubbles().map(node => [node.dataset.seq, node]));
        const pins = [...g.pins.entries()].map(([seq, pin]) => {
            const box = r(pin), dot = r(pin.querySelector('.prompt-pin-dot'));
            return {seq, number: pin.querySelector('.prompt-pin-dot').textContent, steer: pin.classList.contains('steer'),
                    centre: centre(dot), gap: box.top - r(bubbles.get(String(seq))).top, right: box.right,
                    tucked: pin.classList.contains('tucked'), on: pin.classList.contains('on'),
                    fill: getComputedStyle(pin.querySelector('.prompt-pin-dot')).backgroundColor, width: dot.width,
                    fits: pin._dot.scrollWidth <= pin._dot.clientWidth,
                    timeShown: pin.querySelector('.prompt-pin-time').getClientRects().length > 0};
        });
        const probe = document.createElement('span');
        probe.style.color = 'var(--viz-7)'; document.body.appendChild(probe);
        const violet = getComputedStyle(probe).color; probe.remove();
        const list = r(g.listButton);
        return {pins, up: centre(up), down: centre(down), thread: centre(thread),
                list: centre(list), listTop: list.top, upBottom: up.bottom,
                threadTop: thread.top, threadBottom: thread.bottom, upMiddle: middle(up), downMiddle: middle(down),
                inner: inner.left, composer: composer.left, scrollTop: scroll.top,
                upDisabled: g.up.disabled, downDisabled: g.down.disabled, violet,
                discs: [g.up, g.down].map(b => { const c = getComputedStyle(b);
                    return {opacity: c.opacity, background: c.backgroundColor}; }),
                hidden: g.layer.classList.contains('hidden') || g.plates.classList.contains('hidden'),
                gutter: v.root.style.getPropertyValue('--prompt-gutter'),
                oldest: v.oldestSeq, detached: v.detached};
    })()""" % view

    def lined(g, label):
        assert not g["hidden"] and g["pins"], (label, g)
        for pin in g["pins"]:
            assert abs(pin["centre"] - g["thread"]) < 0.6, ("each pin on the thread", label, pin, g["thread"])
            assert abs(pin["gap"] - 4) < 0.6, ("level with its prompt", label, pin)
            assert pin["right"] <= g["inner"] - 4, ("clear of the column", label, pin, g["inner"])
        assert abs(g["up"] - g["thread"]) < 0.6 and abs(g["down"] - g["thread"]) < 0.6, (label, g)
        assert abs(g["list"] - g["thread"]) < 0.6 and abs(g["listTop"] - g["upBottom"] - 10) < 0.6, \
            ("the list button on the thread, under the top plate", label, g)
        assert abs(g["threadTop"] - g["upMiddle"]) < 0.6 and abs(g["threadBottom"] - g["downMiddle"]) < 0.6, \
            ("the thread ends under both plates", label, g)
        assert abs(g["inner"] - g["composer"]) < 0.6, ("the column still lines up with the composer", label, g)

    async def press(plate):
        point = await evaluate(instance, """(() => { const b = %s.promptGutter.%s.getBoundingClientRect();
            return {x: b.left + b.width / 2, y: b.top + b.height / 2}; })()""" % (view, plate))
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=page)
        await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

    try:
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
            await evaluate(instance, "%s.returnToTail ? %s.returnToTail(false) : null" % (view, view))
            await until(instance, "!%s.detached && %s.scroll.querySelectorAll('.prompt-pin').length > 0" % (view, view))
            await evaluate(instance, "%s.scrollBottom(true); %s.promptGutter.render(); true" % (view, view))
            g = await evaluate(instance, measure)
            lined(g, theme)
            assert g["gutter"] == "0px", ("a 1440px desktop column keeps its own margin", g["gutter"])
            numbers = [pin["number"] for pin in g["pins"] if not pin["steer"]]
            assert numbers[-1] == "30" and int(numbers[0]) > 1, ("numbered from the session's first prompt", numbers)
            assert g["oldest"] > 1, "the first prompts are not on the page"
            steer = [pin for pin in g["pins"] if pin["steer"]]
            assert steer and all(pin["fill"] == g["violet"] and pin["number"] == "" and abs(pin["width"] - 8) < 0.1
                                 and not pin["timeShown"] for pin in steer), ("a violet bead, no time", theme, steer)
            assert all(pin["fits"] and pin["timeShown"] for pin in g["pins"] if not pin["steer"]), \
                ("every number inside its capsule, its time under it", theme, g["pins"])
            assert g["downDisabled"] and not g["upDisabled"], ("at the tail only the top plate steps", g)
            # a greyed plate fades its arrow, never its disc: the thread ends under it
            assert all(d["opacity"] == "1" and not d["background"].startswith("rgba") for d in g["discs"]), \
                ("both discs solid, the greyed one too", theme, g["discs"])
        await evaluate(instance, "applyTheme('dark'); true")

        # real clicks on the top plate, prompt by prompt, back into history not on the page
        landing = await evaluate(instance, "PROMPT_LANDING")
        seen = []
        for _ in range(40):
            g = await evaluate(instance, measure)
            if g["upDisabled"]:
                break
            await press("up")
            await until(instance, "!!%s.promptGutter.layout && %s.promptGutter.layout.some(e => e.pin.classList.contains('on'))" % (view, view))
            landed = await evaluate(instance, """(() => { const v = %s, g = v.promptGutter;
                const lit = g.layout.find(e => e.pin.classList.contains('on'));
                const node = g.bubbles().find(n => n.dataset.seq === String(lit.seq));
                return {seq: lit.seq, offset: node.getBoundingClientRect().top - v.scroll.getBoundingClientRect().top,
                        flashed: node.classList.contains('search-flash'), scrollTop: v.scroll.scrollTop}; })()""" % view)
            seen.append(landed["seq"])
            if landed["scrollTop"] > 0:
                assert abs(landed["offset"] - landing) < 2, ("landed under the list button", landed)
            assert landed["flashed"], landed
        # from the tail, a long answer past the last prompt, every prompt in turn: all 33
        assert len(seen) == 33 and seen == sorted(seen, reverse=True) and seen[-1] == 1, \
            ("every prompt, newest to oldest", seen)
        g = await evaluate(instance, measure)
        assert g["upDisabled"] and g["oldest"] == 1, ("the first prompt reached through older history", g)
        first = [pin for pin in g["pins"] if pin["on"]]
        assert first and first[0]["number"] == "1", first
        # and the bottom plate walks back down to the tail
        for _ in range(40):
            if (await evaluate(instance, measure))["downDisabled"]:
                break
            await press("down")
        assert (await evaluate(instance, "%s.promptGutter.layout.at(-1).pin.classList.contains('on')" % view)), \
            "the last prompt reached"

        foot = """(() => { const v = %s, s = v.scroll, g = v.promptGutter;
            return {gap: s.scrollHeight - s.scrollTop - s.clientHeight, disabled: g.down.disabled,
                    label: g.down.getAttribute('aria-label')}; })()""" % view
        assert (await evaluate(instance, foot))["disabled"], "at the newest message the bottom plate greys"
        # a real double click on the bottom plate, from prompts back: the newest message
        for _ in range(4):
            await press("up")
        assert not (await evaluate(instance, foot))["disabled"]
        point = await evaluate(instance, """(() => { const b = %s.promptGutter.down.getBoundingClientRect();
            return {x: b.left + b.width / 2, y: b.top + b.height / 2}; })()""" % view)
        for count in (1, 2):
            for kind in ("mousePressed", "mouseReleased"):
                await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=count),
                                    session=page)
        await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        state = await evaluate(instance, foot)
        assert state["gap"] < 1 and state["disabled"], ("a double click goes to the newest message", state)
        # past the last prompt, short of the foot: one press goes to the newest message
        await evaluate(instance, """(() => { const v = %s, s = v.scroll, last = v.promptGutter.layout.at(-1);
            s.scrollTop = Math.min(last.top - PROMPT_LANDING + 40, s.scrollHeight - s.clientHeight - 40); })()"""
                       % view)
        await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        state = await evaluate(instance, foot)
        assert not state["disabled"] and state["label"] == "Newest message", ("live short of the foot", state)
        await press("down")
        state = await evaluate(instance, foot)
        assert state["gap"] < 1 and state["disabled"], ("one press past the last prompt", state)

        # a narrow pane: the gutter takes its room and every column moves with it
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 920, "height": 800,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, "%s.promptGutter.render(); true" % view)
        g = await evaluate(instance, measure)
        assert g["gutter"] == "44px", ("the gutter's room", g["gutter"])
        lined(g, "narrow")
        # a tab switched away from at the foot and back lands on the foot: hidden, the
        # transcript keeps the gutter's room, so nothing re-wraps under the landing
        for _ in range(3):
            await evaluate(instance, "%s.scrollBottom(true); activateTab('s:0:1'); true" % view)
            await until(instance, "!%s.scroll.clientHeight" % view)
            await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            await evaluate(instance, "activateTab('s:0:%d'); true" % sid)
            await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => "
                                     "requestAnimationFrame(r))))")
            back = await evaluate(instance, """(() => { const s = %s.scroll;
                return {gap: s.scrollHeight - s.scrollTop - s.clientHeight,
                        gutter: %s.root.style.getPropertyValue('--prompt-gutter')}; })()""" % (view, view))
            assert back["gap"] < 1 and back["gutter"] == "44px", ("back at the foot after a tab switch", back)
        # the drawer covers the plates: an open sidebar over the pane is what a
        # press there reaches, never a plate or the list button laid over it
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 860, "height": 800,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, "%s.promptGutter.render(); true" % view)
        await until(instance, "!%s.promptGutter.plates.classList.contains('hidden')" % view)
        covered = """(() => [...%s.promptGutter.plates.children].map(b => {
            const r = b.getBoundingClientRect();
            const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return {cls: b.className, plate: b.contains(hit), side: !!(hit && hit.closest('#side, .side-backdrop'))};
          }))()""" % view
        before = await evaluate(instance, covered)
        assert all(b["plate"] for b in before), ("the plates answer with the drawer closed", before)
        await evaluate(instance, "openDrawer(); true")
        await evaluate(instance, "new Promise(r => setTimeout(r, 400))")
        under = await evaluate(instance, covered)
        assert all(not b["plate"] and b["side"] for b in under), ("the drawer covers the plates", under)
        await evaluate(instance, "closeDrawer(); true")
        # a phone shows none, and neither does a transcript without its questions
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
            "deviceScaleFactor": 2, "mobile": True}, session=page)
        await evaluate(instance, "closeDrawer(); %s.promptGutter.render(); true" % view)
        g = await evaluate(instance, measure)
        assert g["hidden"] and g["gutter"] == "0px", ("no gutter on a phone", g)
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, "%s.applyChatLogMask(6); %s.promptGutter.render(); true" % (view, view))
        assert (await evaluate(instance, measure))["hidden"], "Questions filtered out: no gutter"
        await evaluate(instance, "%s.applyChatLogMask(7); %s.promptGutter.render(); true" % (view, view))
        assert not (await evaluate(instance, measure))["hidden"]
        await evaluate(instance, "closeTab('s:0:%d'); true" % sid)
        await prompt_list_checks(instance, landing)
    finally:
        await instance.call("Emulation.setEmulatedMedia", {"features": []}, session=page)
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, "applyTheme('dark'); if (%s) closeTab('s:0:%d'); activateTab('s:0:1'); true" % (view, sid))
        runner.drop_hub(sid)
        db.delete_session(sid)
        runner.broadcast_sessions()
        await until(instance, "!findSessionMeta(0,%d)" % sid)
    print("PASS: the prompt gutter's pins level with their prompts and numbered from the session's first in capsules "
          "their digits fit, steers as violet beads with no time, pins, thread and plates on one line with the thread ending under both plates and the column aligned "
          "with the composer, in both themes; real plate clicks stepping prompt by prompt into history not on the page "
          "and back, each landing under the list button, a real double click and a press past the last prompt going "
          "to the newest message; a narrow pane making room, a phone and a filtered transcript "
          "showing none; the prompt list over four hundred prompts read from the node's compact index, opened by a "
          "real click beside the gutter, drawing only the rows in view in capsules of one width, scrolled by a real wheel, filtered by text "
          "and number, Enter and a real click landing prompts the page did not hold, each turn's mark beside its number "
          "lighting on its own under a real hover, Shift+Enter and a real click on a mark landing a final answer or "
          "where a turn failed and a working turn's spinner the newest message, in both themes", flush=True)


async def prompt_list_checks(instance, landing):
    page = instance.page_session
    sid = db.create_session("Long project", "claude", "/home/mira/projects/harbor", "", "", "", "default")
    topics = ["the checkout flow", "the coupon field", "a flaky test", "the release notes", "the German strings"]
    ends = {}
    for turn in range(1, 401):
        db.add_event(sid, "user", {"text": "Prompt %d: look at %s again and tell me what changed"
                                           % (turn, topics[turn % len(topics)])})
        if turn == 398:
            db.add_event(sid, "user", {"text": "Keep the old wording too", "steering": True,
                                       "request_id": "steer-398", "turn_id": "turn-398"})
        answer = db.add_event(sid, "assistant", {"text": "Looked at it; answer %d." % turn})["seq"]
        # how a turn ends, as its mark says: answered, failed at its result, stopped by the person
        if turn == 395:
            ends[turn] = db.add_event(sid, "result", {"ok": False, "error": "overloaded", "duration_ms": 1000})["seq"]
        elif turn == 396:
            ends[turn] = db.add_event(sid, "info", {"subtype": "interrupted", "text": "Turn interrupted by user"})["seq"]
        else:
            ends[turn] = answer
            db.add_event(sid, "result", {"ok": True, "duration_ms": 1000})
    runner.broadcast_sessions()
    view = "sessionViewFor(0,%d)" % sid
    # a desktop's precise pointer, which headless Chromium does not report: the list's filter takes the keys
    await evaluate(instance, """window.promptListMedia = window.matchMedia; window.matchMedia = q =>
        q === '(hover:hover) and (pointer:fine)' ? {matches: true} : promptListMedia.call(window, q); true""")
    try:
        await until(instance, "!!findSessionMeta(0,%d)" % sid)
        await evaluate(instance, "performance.clearResourceTimings(); openSessionTab(0,%d,findSessionMeta(0,%d)); true"
                       % (sid, sid))
        await until(instance, "!!%s && %s.draftReady && %s.promptGutter.index.size === 401 && "
                              "%s.promptGutter.active" % (view, view, view, view))
        reads = await evaluate(instance, """performance.getEntriesByType('resource').map(e => new URL(e.name))
            .filter(u => u.pathname.includes('/sessions/%d/')).map(u => u.pathname.split('/').pop() + u.search)""" % sid)
        assert "prompts?after_seq=0" in reads and not any(r.startswith("events?kind=user") for r in reads), \
            ("the node's compact index, not every prompt in full", reads)
        oldest = await evaluate(instance, "%s.oldestSeq" % view)
        assert oldest > 300, ("only the newest page is on the page", oldest)
        measure = """(() => {
            const g = %s.promptGutter, panel = document.querySelector('.prompt-list');
            if (!panel) return null;
            const r = n => n.getBoundingClientRect(), box = r(panel), button = r(g.listButton);
            const rows = panel.querySelector('.prompt-list-rows'), shown = r(rows);
            const drawn = [...panel.querySelectorAll('.prompt-list-row')];
            // a windowed list appends rows in the order it draws them: read them by place
            const visible = drawn.filter(n => r(n).bottom > shown.top + 1 && r(n).top < shown.bottom - 1)
                .sort((a, b) => r(a).top - r(b).top);
            const current = panel.querySelector('.prompt-list-row.current');
            const row = visible[0];
            return {left: box.left, right: box.right, top: box.top, bottom: box.bottom, buttonRight: button.right,
                    buttonTop: button.top, vw: innerWidth, vh: innerHeight, drawn: drawn.length,
                    visible: visible.map(n => n.querySelector('.prompt-list-num').textContent),
                    // every capsule one width, its number inside it, every first line in one column
                    capsules: [...new Set(visible.filter(n => !n.classList.contains('steer'))
                        .map(n => r(n.querySelector('.prompt-list-num')).width))],
                    fits: visible.every(n => { const c = n.querySelector('.prompt-list-num');
                        return c.scrollWidth <= c.clientWidth; }),
                    texts: [...new Set(visible.map(n => r(n.querySelector('.prompt-list-text')).left))],
                    first: visible.length ? visible[0].querySelector('.prompt-list-text').textContent : '',
                    current: current ? {number: current.querySelector('.prompt-list-num').textContent,
                        inView: r(current).top >= shown.top - 0.5 && r(current).bottom <= shown.bottom + 0.5} : null,
                    count: panel.querySelector('.prompt-list-count').textContent,
                    focus: document.activeElement === panel.querySelector('.prompt-list-filter'),
                    overflow: rows.scrollWidth > rows.clientWidth + 1,
                    clipped: row ? row.querySelector('.prompt-list-text').scrollWidth >
                                   row.querySelector('.prompt-list-text').clientWidth : false,
                    timeRight: row ? r(row.querySelector('.prompt-list-time')).right : 0,
                    rowRight: row ? r(row).right : 0,
                    expanded: g.listButton.getAttribute('aria-expanded')};
        })()""" % view

        async def click_at(point):
            for kind in ("mousePressed", "mouseReleased"):
                await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                    session=page)

        async def mouse_to(point):
            await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseMoved"), session=page)

        # every visible row named by its number, the pair measured against its capsule and the text after it
        pair_measure = """(() => {
            const panel = document.querySelector('.prompt-list'), r = n => n.getBoundingClientRect();
            const shown = r(panel.querySelector('.prompt-list-rows'));
            const rows = [...panel.querySelectorAll('.prompt-list-row')]
                .filter(n => r(n).bottom > shown.top + 1 && r(n).top < shown.bottom - 1);
            const numbered = rows.filter(n => !n.classList.contains('steer'));
            for (const n of numbered) n.dataset.n = n.querySelector('.prompt-list-num').textContent;
            const marks = {}, tones = {};
            const round = v => Math.round(v * 2) / 2;
            const gaps = new Set(), sizes = new Set(), textGaps = new Set();
            let centred = true;
            for (const n of numbered) {
                const mark = n.querySelector('.prompt-list-mark'), cap = r(n.querySelector('.prompt-list-num'));
                if (!mark) continue;
                const state = ['ok', 'bad', 'stopped', 'busy'].find(c => mark.classList.contains(c));
                marks[n.dataset.n] = state;
                tones[state] = getComputedStyle(mark).color;
                const box = r(mark);
                gaps.add(round(box.left - cap.right));
                sizes.add(Math.round(box.width) + 'x' + Math.round(box.height));
                textGaps.add(round(r(n.querySelector('.prompt-list-text')).left - box.right));
                centred = centred && Math.abs((box.top + box.bottom) / 2 - (cap.top + cap.bottom) / 2) < 0.6;
            }
            delete tones.busy;
            const want = {};
            for (const name of ['ok', 'err', 'warn', 'acc']) {
                const probe = panel.appendChild(document.createElement('span'));
                probe.style.color = 'var(--' + name + ')';
                want[name] = getComputedStyle(probe).color;
                probe.remove();
            }
            const steer = rows.find(n => n.classList.contains('steer'));
            const cap = r(numbered[0].querySelector('.prompt-list-num')), middle = (cap.left + cap.right) / 2;
            const bead = r(steer.querySelector('.prompt-list-num'));
            const rail = r(steer).left + parseFloat(getComputedStyle(steer, '::before').left) + 1;
            const current = panel.querySelector('.prompt-list-row.current .prompt-list-num');
            return {marks, tones, want, gaps: [...gaps], sizes: [...sizes], textGaps: [...textGaps], centred,
                    currentFill: current ? getComputedStyle(current).backgroundColor : '',
                    steerMark: !!steer.querySelector('.prompt-list-mark'),
                    bead: Math.abs((bead.left + bead.right) / 2 - middle), rail: Math.abs(rail - middle)};
        })()"""

        # the capsule's and the mark's fills once the hover's fade has finished
        async def settled_hover(number, part="num"):
            script = """(() => { const row = document.querySelector('.prompt-list-row[data-n="%s"]');
                const fill = n => n ? getComputedStyle(n).backgroundColor : '';
                const num = row.querySelector('.prompt-list-num'), mark = row.querySelector('.prompt-list-mark');
                return {num: fill(num), mark: fill(mark), hovered: (%s).matches(':hover')}; })()""" % (
                number, "num" if part != "mark" else "mark")
            await until(instance, "(%s).hovered" % script)
            await evaluate(instance, "new Promise(r => setTimeout(r, 400))")
            return await evaluate(instance, script)

        async def centre(script):
            return await evaluate(instance, """(() => { const b = (%s).getBoundingClientRect();
                return {x: b.left + b.width / 2, y: b.top + b.height / 2}; })()""" % script)

        async def lands(number):
            await until(instance, """(() => { const v = %s, g = v.promptGutter;
                const lit = g.layout && g.layout.find(e => e.pin.classList.contains('on'));
                return !!lit && lit.pin.querySelector('.prompt-pin-dot').textContent === %s; })()"""
                        % (view, json.dumps(str(number))))
            return await evaluate(instance, """(() => { const v = %s, g = v.promptGutter;
                const lit = g.layout.find(e => e.pin.classList.contains('on'));
                const node = g.bubbles().find(n => n.dataset.seq === String(lit.seq));
                return {offset: node.getBoundingClientRect().top - v.scroll.getBoundingClientRect().top,
                        flashed: node.classList.contains('search-flash')}; })()""" % view)

        async def answered(seq):
            await until(instance, "!!%s.inner.querySelector('[data-seq=\"%d\"].search-flash')" % (view, seq))
            return await evaluate(instance, """(() => { const v = %s, node = v.inner.querySelector('[data-seq="%d"]');
                return {offset: node.getBoundingClientRect().top - v.scroll.getBoundingClientRect().top,
                        text: node.textContent.trim(), result: node.classList.contains('result-line'),
                        open: !!document.querySelector('.prompt-list')}; })()""" % (view, seq))

        # this headless Chromium reports no hover (hover:none): the list's own (hover:hover) rules are laid over it
        borrowed = await evaluate(instance, """(() => {
            const rules = [];
            for (const sheet of document.styleSheets) for (const rule of sheet.cssRules)
                if (rule.type === CSSRule.MEDIA_RULE && rule.conditionText.replace(/\\s/g, '') === '(hover:hover)')
                    for (const inner of rule.cssRules)
                        if (/\\.prompt-list-(pair|mark)/.test(inner.cssText)) rules.push(inner.cssText);
            const style = document.createElement('style');
            style.id = 'prompt-list-hover-test';
            style.textContent = rules.join('\\n');
            document.head.appendChild(style);
            return rules.length;
        })()""")
        assert borrowed == 2, borrowed   # the number's and the mark's fill, the lit capsule's deepening
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); %s.scrollBottom(true); true" % (json.dumps(theme), view))
            await click_at(await centre("%s.promptGutter.listButton" % view))
            await until(instance, "!!document.querySelector('.prompt-list')")
            g = await evaluate(instance, measure)
            assert g["expanded"] == "true" and g["focus"], (theme, g)
            assert g["left"] >= g["buttonRight"] and abs(g["top"] - g["buttonTop"] + 6) < 1, ("beside the gutter", theme, g)
            assert g["right"] <= g["vw"] and g["bottom"] <= g["vh"], ("inside the window", theme, g)
            assert g["count"] == "400", g["count"]
            assert g["drawn"] < 60, ("only the rows in view, not four hundred", g["drawn"])
            assert g["current"] == {"number": "400", "inView": True}, ("the prompt being read, lit and in view", g)
            assert len(g["capsules"]) == 1 and g["capsules"][0] > 22 and g["fits"] and len(g["texts"]) == 1, \
                ("three digits in capsules of one width, the first lines in one column", theme, g)
            assert not g["overflow"] and g["clipped"] and abs(g["timeRight"] - g["rowRight"] + 8) < 1, \
                ("one line a row, its time at the end", theme, g)
            m = await evaluate(instance, pair_measure)
            assert len(m["marks"]) > 10 and m["marks"].pop("395") == "bad" and m["marks"].pop("396") == "stopped" and \
                set(m["marks"].values()) == {"ok"} and not m["steerMark"], ("each turn's mark", theme, m)
            assert m["gaps"] == [4] and m["sizes"] == ["20x20"] and m["centred"] and m["textGaps"] == [10], \
                ("the number and its mark one pair, the first lines after it", theme, m)
            assert m["tones"] == {"ok": m["want"]["ok"], "bad": m["want"]["err"], "stopped": m["want"]["warn"]}, \
                ("tick, cross and dash in the tone vocabulary", theme, m)
            assert m["bead"] < 0.6 and m["rail"] < 0.6, ("the steer's bead and rail under the capsules", theme, m)
            # under the pointer the number and the mark light on their own
            await mouse_to(await centre("document.querySelector('.prompt-list-row[data-n=\"394\"] .prompt-list-num')"))
            lit = await settled_hover("394")
            assert lit["num"] == m["want"]["acc"] and lit["mark"] != m["want"]["acc"], ("the number alone", theme, lit)
            await mouse_to(await centre("document.querySelector('.prompt-list-row[data-n=\"394\"] .prompt-list-mark')"))
            lit = await settled_hover("394", "mark")
            assert lit["mark"] == m["want"]["acc"] and lit["num"] != m["want"]["acc"], ("the mark alone", theme, lit)
            await mouse_to(await centre("document.querySelector('.prompt-list-row.current .prompt-list-num')"))
            lit = await settled_hover("400")
            assert m["currentFill"] == m["want"]["acc"] and lit["num"] != m["want"]["acc"], \
                ("the lit capsule deepens", theme, m["currentFill"], lit)
            await mouse_to({"x": 2, "y": 2})
            # a real wheel takes the list to the first prompt
            point = await centre("document.querySelector('.prompt-list-rows')")
            for _ in range(40):
                await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseWheel", deltaX=0, deltaY=-2000),
                                    session=page)
                if (await evaluate(instance, "document.querySelector('.prompt-list-rows').scrollTop")) == 0:
                    break
            await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            g = await evaluate(instance, measure)
            assert g["visible"][0] == "1" and g["first"].startswith("Prompt 1:"), ("the first prompt", g["visible"][:3])
            assert g["drawn"] < 60, g["drawn"]
            # typed text filters it; Escape clears the filter, then closes the list
            await instance.call("Input.insertText", {"text": "coupon"}, session=page)
            g = await evaluate(instance, measure)
            assert g["count"] == "80 found" and g["drawn"] < 60, g
            await instance.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
            await instance.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
            g = await evaluate(instance, measure)
            assert g["count"] == "400", g
            await instance.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=page)
            await until(instance, "!document.querySelector('.prompt-list') && "
                                  "document.activeElement === %s.promptGutter.listButton" % view)
        await evaluate(instance, "applyTheme('dark'); true")

        # a number and Enter land a prompt the page did not hold, under the list button
        await click_at(await centre("%s.promptGutter.listButton" % view))
        await until(instance, "!!document.querySelector('.prompt-list')")
        await instance.call("Input.insertText", {"text": "#123"}, session=page)
        g = await evaluate(instance, measure)
        assert g["visible"] == ["123"], g["visible"]
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter",
                                                           "windowsVirtualKeyCode": 13}, session=page)
        landed = await lands(123)
        assert abs(landed["offset"] - landing) < 2 and landed["flashed"], ("under the list button", landed)
        assert await evaluate(instance, "!document.querySelector('.prompt-list') && %s.oldestSeq < %d"
                              % (view, oldest)), "older history loaded for it"
        # a real click on a row lands that prompt
        await click_at(await centre("%s.promptGutter.listButton" % view))
        await until(instance, "!!document.querySelector('.prompt-list')")
        await instance.call("Input.insertText", {"text": "Prompt 7:"}, session=page)
        await click_at(await centre("document.querySelector('.prompt-list-row')"))
        landed = await lands(7)
        assert abs(landed["offset"] - landing) < 2, landed
        # Shift+Enter lands a prompt's final answer the page did not hold, a real click on a mark where a turn failed
        await click_at(await centre("%s.promptGutter.listButton" % view))
        await until(instance, "!!document.querySelector('.prompt-list')")
        await instance.call("Input.insertText", {"text": "#123"}, session=page)
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter",
                                                           "windowsVirtualKeyCode": 13, "modifiers": 8}, session=page)
        landed = await answered(ends[123])
        assert abs(landed["offset"] - landing) < 2 and landed["text"] == "Looked at it; answer 123.", landed
        # while the newest turn works its mark is a spinner, and a real click on it takes the transcript -
        # a window of older history just now - back to the newest message at its foot
        await until(instance, "%s.detached" % view)
        await evaluate(instance, "(() => { const v = %s, g = v.promptGutter; v.status = 'running'; "
                                 "g.index.get(g.ordered().last).outcome = ''; return true; })()" % view)
        try:
            await click_at(await centre("%s.promptGutter.listButton" % view))
            await until(instance, "!!document.querySelector('.prompt-list')")
            await instance.call("Input.insertText", {"text": "#400"}, session=page)
            await until(instance, "!!document.querySelector('.prompt-list .prompt-list-mark.busy')")
            busy = await evaluate(instance, """(() => { const m = document.querySelector('.prompt-list-mark.busy');
                return {cursor: getComputedStyle(m).cursor, label: m.getAttribute('aria-label'),
                        number: m.closest('.prompt-list-row').querySelector('.prompt-list-num').textContent}; })()""")
            assert busy == {"cursor": "pointer", "label": "Still working · jump to the newest message",
                            "number": "400"}, busy
            await click_at(await centre("document.querySelector('.prompt-list-mark.busy')"))
            await until(instance, """(() => { const v = %s, s = v.scroll;
                return !document.querySelector('.prompt-list') && !v.detached &&
                       s.scrollHeight - s.scrollTop - s.clientHeight < 2; })()""" % view)
        finally:
            await evaluate(instance, "(() => { const v = %s, g = v.promptGutter; v.status = 'idle'; "
                                     "g.index.get(g.ordered().last).outcome = 'ok'; return true; })()" % view)
        await click_at(await centre("%s.promptGutter.listButton" % view))
        await until(instance, "!!document.querySelector('.prompt-list')")
        await instance.call("Input.insertText", {"text": "#395"}, session=page)
        await click_at(await centre("document.querySelector('.prompt-list-row .prompt-list-mark.bad')"))
        landed = await answered(ends[395])
        assert landed["result"] and not landed["open"], ("where the turn failed, the list closed", landed)
        # the button closes its own open list
        await click_at(await centre("%s.promptGutter.listButton" % view))
        await until(instance, "!!document.querySelector('.prompt-list')")
        await click_at(await centre("%s.promptGutter.listButton" % view))
        await until(instance, "!document.querySelector('.prompt-list')")
    finally:
        await evaluate(instance, "document.querySelectorAll('.prompt-list, #prompt-list-hover-test').forEach(n => n.remove()); "
                                 "if (window.promptListMedia) { window.matchMedia = promptListMedia; delete window.promptListMedia; } "
                                 "applyTheme('dark'); if (%s) closeTab('s:0:%d'); true" % (view, sid))
        runner.drop_hub(sid)
        db.delete_session(sid)
        runner.broadcast_sessions()
        await until(instance, "!findSessionMeta(0,%d)" % sid)


async def session_request_checks(instance):
    """The session request sheet in real layout, on a desktop and a phone in
    both themes: the facts on one column, the sessions on one list with no
    sideways overflow - a long name cut short with its state still at the
    row's end, answers under their names - Stop remaining work at the row's
    start on a desktop and on a line of its own on a phone with Close and
    Refresh sharing the next, and a real click on a name closing the sheet
    and opening that session. The node's session-links reads are answered in
    the page; opening the session uses the node's own route."""
    page = instance.page_session
    sid = await evaluate(instance, "demoView.tab.sid")
    node = db.node_uuid()
    ref = lambda value: "{}/{}".format(node, value)
    long_name = "Quarterly release coordination for the harbor dashboard and its mobile companion"
    await evaluate(instance, """(() => {
        const ref = %s, node = %s, sid = %d, long = %s;
        window.srCatalog = {controller: node, sessions: [
            {ref: ref + sid, title: 'Harbor dashboard', node_name: 'Studio', node, bid: 0, id: sid},
            {ref: ref + 9001, title: 'Release checklist', node_name: 'Studio', node, bid: 0, id: 9001},
            {ref: ref + 9002, title: long, node_name: 'Workshop', node, bid: 0, id: 9002}]};
        window.srRequest = {id: 'r1', source: ref + 9003, action: 'question', status: 'running',
            created_at: Date.now() / 1000 - 600, deadline: Date.now() / 1000 + 3000, unavailable: [],
            targets: [ref + sid, ref + 9001, ref + 9002], results: [
                {id: 'a', target: ref + sid, status: 'completed', error: '', start_seq: 0, end_seq: 0,
                 answer: 'Smoke tests passed on staging.\\nOnly the changelog entry is still open.'},
                {id: 'b', target: ref + 9001, status: 'running', error: '', answer: ''},
                {id: 'c', target: ref + 9002, status: 'failed', error: 'The session was stopped before it answered', answer: ''}]};
        window.srSaved = api;
        api = (bid, route, options = {}) => route === 'session-links/catalog' ? Promise.resolve(srCatalog)
            : route === 'session-links/action' ? Promise.resolve(JSON.parse(JSON.stringify(srRequest)))
            : srSaved(bid, route, options);
        return true;
    })()""" % (json.dumps(node + "/"), json.dumps(node), sid, json.dumps(long_name)))
    measure = """(() => {
        const m = document.querySelector('.session-request-modal');
        const r = node => node.getBoundingClientRect();
        const values = [...m.querySelectorAll('.session-request-facts .wsf-v')].map(n => r(n).left);
        const labels = [...m.querySelectorAll('.session-request-facts .field-lbl')].map(n => r(n).left);
        const list = m.querySelector('.session-request-list'), block = r(m.querySelector('.srl-rows'));
        const rows = [...m.querySelectorAll('.srl-row')].map(row => {
            const name = row.querySelector('.srl-name'), state = row.querySelector('.srl-state');
            const text = row.querySelector('.srl-text');
            return {nameLeft: r(name).left, nameRight: r(name).right, nameBottom: r(name).bottom,
                    clipped: name.scrollWidth > name.clientWidth, stateLeft: r(state).left,
                    stateRight: r(state).right, textTop: text ? r(text).top : null,
                    textLeft: text ? r(text).left : null};
        });
        const buttons = [...m.querySelectorAll('.m-btns .btn:not(.hidden)')].map(b => {
            const box = r(b); return {label: b.textContent, left: box.left, right: box.right, top: box.top,
                                      width: box.width, clipped: b.scrollWidth > b.clientWidth + 1};
        });
        const row = r(m.querySelector('.m-btns'));
        return {values, labels, rows, buttons, rowLeft: row.left, rowRight: row.right, rowWidth: row.width,
                blockLeft: block.left, blockRight: block.right,
                overflow: m.scrollWidth > m.clientWidth + 1 || list.scrollWidth > list.clientWidth + 1,
                vw: innerWidth, modalRight: r(m).right, modalLeft: r(m).left};
    })()"""
    try:
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                "deviceScaleFactor": 2 if mobile else 1, "mobile": mobile}, session=page)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); modalSessionRequest({id: 'r1', source: srRequest.source, "
                                         "targets: srRequest.targets, status: 'pending', controller: %s}); true"
                               % (json.dumps(theme), json.dumps(node)))
                await until(instance, "document.querySelectorAll('.session-request-modal .srl-row').length === 3")
                g = await evaluate(instance, measure)
                label = (width, theme)
                assert len(g["values"]) == 4 and max(g["values"]) - min(g["values"]) < 0.6, (label, g["values"])
                assert max(g["labels"]) - min(g["labels"]) < 0.6, (label, g["labels"])
                assert not g["overflow"] and g["modalLeft"] >= 0 and g["modalRight"] <= g["vw"] + 0.5, (label, g)
                for row in g["rows"]:
                    assert abs(row["nameLeft"] - g["blockLeft"]) < 0.6, (label, row)
                    assert abs(row["stateRight"] - g["blockRight"]) < 0.6, ("the state at the row's end", label, row)
                    assert row["nameRight"] <= row["stateLeft"] - 8, ("never under the name", label, row)
                    if row["textTop"] is not None:
                        assert row["textTop"] >= row["nameBottom"] - 0.5 and abs(row["textLeft"] - g["blockLeft"]) < 0.6, (label, row)
                assert g["rows"][2]["clipped"], ("the long name is cut short", label, g["rows"][2])
                assert [b["label"] for b in g["buttons"]] == ["Stop remaining work", "Close", "Refresh"], g["buttons"]
                assert not any(b["clipped"] for b in g["buttons"]), (label, g["buttons"])
                stop, close_button, refresh = g["buttons"]
                assert abs(stop["left"] - g["rowLeft"]) < 0.6 and abs(refresh["right"] - g["rowRight"]) < 0.6, (label, g)
                if mobile:
                    assert abs(stop["width"] - g["rowWidth"]) < 1, ("Stop takes its own line", label, stop)
                    assert close_button["top"] > stop["top"] and close_button["top"] == refresh["top"], (label, g["buttons"])
                    assert abs(close_button["width"] - refresh["width"]) < 1, (label, g["buttons"])
                else:
                    assert stop["top"] == close_button["top"] == refresh["top"], (label, g["buttons"])
                    assert close_button["left"] - stop["right"] > 40, ("Stop stands apart", label, g["buttons"])
                await evaluate(instance, "document.querySelector('.session-request-modal .sr-close').click(); true")
                await until(instance, "!document.querySelector('.session-request-modal')")
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        await evaluate(instance, "applyTheme('dark'); activateTab('s:0:1'); true")
        # a real click on a name closes the sheet and opens that session
        await evaluate(instance, "modalSessionRequest({id: 'r1', source: srRequest.source, targets: srRequest.targets, "
                                 "status: 'pending', controller: %s}); true" % json.dumps(node))
        await until(instance, "document.querySelectorAll('.session-request-modal .srl-row').length === 3")
        point = await evaluate(instance, """(() => { const b = document.querySelector('.session-request-modal .srl-name');
            const r = b.getBoundingClientRect(); return {x: r.left + Math.min(40, r.width / 2), y: r.top + r.height / 2}; })()""")
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1), session=page)
        await until(instance, "!document.querySelector('.session-request-modal') && state.active === 's:0:%d'" % sid)
    finally:
        await evaluate(instance, """(() => { if (window.srSaved) api = srSaved;
            document.querySelectorAll('.session-request-modal').forEach(m => m.closest('.modal-backdrop').remove());
            delete window.srSaved; delete window.srCatalog; delete window.srRequest; applyTheme('dark'); return true; })()""")
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
    print("PASS: the session request sheet's facts on one column and its sessions on one list without overflow - a long "
          "name cut short, states at the row's end, answers under names - Stop apart on a desktop and on its own line on "
          "a phone in both themes, and a real click on a name opening that session", flush=True)


def seed_schedules():
    """Two invented schedules for the sheet: one that has run - a failed start
    and a finished run whose long answer flags something, its conversation a
    demo session - and one switched off with a cron timing and a long name.
    Answers the run conversation's session id."""
    from puppy import schedules
    from puppy.drivers import get_driver
    driver = get_driver("claude")
    now = time.time()
    answer = "## Log review\n\n" + "\n".join(
        "- line {}: sshd reported a failed password for root from 10.0.0.{}".format(i, i) for i in range(1, 15))
    run_sid = db.create_session("Log review · run 2", "claude", "/var/log", "", "", "#4dd0c4", "default")
    schedules.mark_run(run_sid, {"format": 1, "schedule": "c0ffee000001", "name": "Log review", "run": 2})

    def seed(ident, name, enabled, runs, **changes):
        record = schedules.normalize_settings({
            "name": name, "prompt": "Check /var/log for the last 24 hours and tell me what needs attention.",
            "enabled": enabled, "backend": 0, "engine": "claude", "model": "", "effort": "",
            "permission_mode": driver.default_permission(), "workspace_kind": "directory",
            "cwd": "/var/log", "timing": {"kind": "weekly", "days": [1, 2, 3, 4, 5], "times": ["06:00", "18:30"]},
            "until": "", "max_runs": 0, "late": "run", "limit_minutes": 60, "notify": "agent",
            "alert_command": False, "keep": 10, **changes})
        record.update(format=1, id=ident, created_at=now - 1000 + len(name), updated_at=now,
                      next_at=0.0, pending_at=0.0, scheduled_runs=len(runs))
        record["next_at"] = schedules._next_at(record, now)
        schedules._save(record, {"format": 1, "next_run": len(runs) + 1, "runs": runs})

    run = lambda n, state, **extra: dict({"n": n, "trigger": "schedule", "due_at": now - 90000 * (3 - n),
        "started_at": now - 90000 * (3 - n), "finished_at": now - 90000 * (3 - n) + 263, "backend": 0,
        "session": 0, "state": state, "reason": "", "answer": "", "flag": "", "notified": False, "kept": False}, **extra)
    seed("c0ffee000001", "Log review", True, [
        run(1, "failed", reason="could not create its session · directory does not exist: /var/log/old"),
        run(2, "ok", session=run_sid, kept=True, answer=answer, flag="14 failed SSH logins from 10.0.0.5")])
    seed("c0ffee000002", "A schedule with a rather long name that has to be cut short in its card", False, [],
         timing={"kind": "cron", "expr": "*/30 9-17 * * mon-fri"}, notify="failure")
    schedules.publish()
    runner.broadcast_sessions()
    return run_sid


async def schedules_checks(instance):
    """The schedules sheet in real layout, on a desktop and a phone in both
    themes: the footer's clock among the footer's buttons on their one row,
    the sheet opened by a real click (from the drawer on a phone), cards that
    fit the sheet with the switch at the head's end and their verbs wrapping
    inside, the history's facts on one column with the runs under them - a
    long answer folded with Show all, a flag in the warn tone, a run's
    conversation opened by a real click - and the editor's fields inside the
    sheet with the instance's own preview of the next runs; then a schedule
    made with real typing and real clicks over the controller's routes, and
    turned off by a real click on its switch. Nothing runs."""
    from puppy import schedules
    from puppy.drivers import get_driver
    page = instance.page_session
    driver = get_driver("claude")
    run_sid = seed_schedules()
    await until(instance, "state.schedules && state.schedules.list.length === 2 && "
                          "!!findSessionMeta(0, %d)" % run_sid)

    async def click(expression):
        point = await evaluate(instance, """(() => { const b = %s; b.scrollIntoView({block: 'nearest'});
            const r = b.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()""" % expression)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=page)

    footer = """(() => { const r = n => n.getBoundingClientRect();
        const buttons = [...document.querySelectorAll('.foot-row .icon-btn')].filter(b => b.offsetParent);
        const clock = document.getElementById('btn-schedules'), svg = r(clock.querySelector('svg')), box = r(clock);
        return {ids: buttons.map(b => b.id), tops: buttons.map(b => r(b).top), widths: buttons.map(b => r(b).width),
                cx: svg.left + svg.width / 2 - (box.left + box.width / 2),
                cy: svg.top + svg.height / 2 - (box.top + box.height / 2)}; })()"""
    sheet = """(() => { const m = document.querySelector('.schedules-modal'), r = n => n.getBoundingClientRect();
        const cards = [...m.querySelectorAll('.schedule-card')].map(card => {
            const c = r(card), sw = r(card.querySelector('.schedule-switch')), name = card.querySelector('.schedule-name');
            const head = card.querySelector('.schedule-card-head'), pad = parseFloat(getComputedStyle(card).paddingRight);
            const buttons = [...card.querySelectorAll('.schedule-card-actions .btn')].map(b => r(b));
            return {left: c.left, right: c.right, switchRight: sw.right, contentRight: c.right - pad - 1,
                    nameClipped: name.scrollWidth > name.clientWidth, headOverflow: head.scrollWidth > head.clientWidth + 1,
                    buttonsInside: buttons.every(b => b.left >= c.left - 0.5 && b.right <= c.right + 0.5),
                    labels: [...card.querySelectorAll('.schedule-card-actions .btn')].map(b => b.textContent)};
        });
        return {cards, overflow: m.scrollWidth > m.clientWidth + 1, left: r(m).left, right: r(m).right, vw: innerWidth}; })()"""
    history = """(() => { const m = document.querySelector('.schedule-history-modal'), r = n => n.getBoundingClientRect();
        const labels = [...m.querySelectorAll('.schedule-facts .field-lbl')].map(n => r(n).left);
        const values = [...m.querySelectorAll('.schedule-facts .wsf-v')].map(n => r(n).left);
        const runs = [...m.querySelectorAll('.schedule-run')].map(node => r(node));
        const answer = m.querySelector('.sr-answer'), line = parseFloat(getComputedStyle(answer).lineHeight);
        const flag = m.querySelector('.sr-flag');
        return {labels, values, runs: runs.map(b => [b.left, b.right]), answerHeight: r(answer).height, line,
                more: !!m.querySelector('.sr-more'), overflow: m.scrollWidth > m.clientWidth + 1,
                flagColor: getComputedStyle(flag).color, warn: getComputedStyle(document.documentElement).getPropertyValue('--warn').trim(),
                left: r(m).left, right: r(m).right, vw: innerWidth}; })()"""
    editor = """(() => { const m = document.querySelector('.schedule-editor-modal'), r = n => n.getBoundingClientRect();
        const box = r(m), fields = [...m.querySelectorAll('input:not([type=checkbox]),select,textarea,.choice-control')]
            .filter(n => n.offsetParent).map(n => r(n));
        return {overflow: m.scrollWidth > m.clientWidth + 1, inside: fields.every(f => f.left >= box.left - 0.5 && f.right <= box.right + 0.5),
                preview: m.querySelector('#sc-preview').textContent, left: box.left, right: box.right, vw: innerWidth}; })()"""
    close_all = "(() => { while (modalStack.length) modalStack[modalStack.length - 1].close(); return true; })()"
    async def no_refresh(*args, **kwargs):
        return None
    try:
        with patch.object(driver, "refresh_model_options", side_effect=no_refresh):
            for width, height, mobile in ((1440, 900, False), (390, 844, True)):
                await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                    "deviceScaleFactor": 2 if mobile else 1, "mobile": mobile}, session=page)
                for theme in ("dark", "light"):
                    label = (width, theme)
                    await evaluate(instance, "applyTheme(%s); %s" % (json.dumps(theme), "openDrawer(); true" if mobile else "true"))
                    f = await evaluate(instance, footer)
                    ids = [item for item in f["ids"] if item != "btn-bell"]
                    assert ids == ["btn-settings", "btn-theme", "btn-schedules", "btn-usage", "btn-notices", "btn-logout"], (label, f)
                    assert len(set(f["tops"])) == 1 and len(set(f["widths"])) == 1, (label, f)
                    assert abs(f["cx"]) < 0.6 and abs(f["cy"]) < 0.6, ("the clock is centred", label, f)
                    await click("document.getElementById('btn-schedules')")
                    await until(instance, "document.querySelectorAll('.schedules-modal .schedule-card').length === 2")
                    g = await evaluate(instance, sheet)
                    assert not g["overflow"] and g["left"] >= 0 and g["right"] <= g["vw"] + 0.5, (label, g)
                    for card in g["cards"]:
                        assert abs(card["switchRight"] - card["contentRight"]) < 1.5, ("the switch ends the head", label, card)
                        assert card["buttonsInside"] and not card["headOverflow"], (label, card)
                    if mobile:
                        assert g["cards"][1]["nameClipped"], ("a long name is cut short", label, g["cards"][1])
                    assert g["cards"][0]["labels"] == ["Run now", "History", "Edit", "Duplicate", "Delete"], g["cards"][0]
                    await click("document.querySelector('.schedules-modal .schedule-card [data-act=\"history\"]')")
                    await until(instance, "document.querySelectorAll('.schedule-history-modal .schedule-run').length === 2")
                    await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                    h = await evaluate(instance, history)
                    assert max(h["labels"]) - min(h["labels"]) < 0.6 and max(h["values"]) - min(h["values"]) < 0.6, (label, h)
                    assert not h["overflow"] and h["left"] >= 0 and h["right"] <= h["vw"] + 0.5, (label, h)
                    assert h["answerHeight"] <= h["line"] * 6 + 1 and h["more"], ("a long answer is folded", label, h)
                    assert len({tuple(item) for item in h["runs"]}) == 1, ("the runs share one column", label, h)
                    await evaluate(instance, close_all)
                    await evaluate(instance, "modalSchedules(); true")
                    await click("document.querySelector('.schedules-modal #sl-new')")
                    await until(instance, "!!document.querySelector('.schedule-editor-modal') && "
                                          "document.querySelector('#sc-preview').textContent.startsWith('Next:')")
                    e = await evaluate(instance, editor)
                    assert not e["overflow"] and e["inside"] and e["left"] >= 0 and e["right"] <= e["vw"] + 0.5, (label, e)
                    assert "time zone" in e["preview"], e
                    await evaluate(instance, close_all)
                    if mobile:
                        await evaluate(instance, "closeDrawer(); true")
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
                "deviceScaleFactor": 1, "mobile": False}, session=page)
            await evaluate(instance, "applyTheme('dark'); true")
            # Back closes the editor over the sheet, then the sheet; Forward
            # opens each again, the editor fresh
            await click("document.getElementById('btn-schedules')")
            await until(instance, "document.querySelectorAll('.schedules-modal .schedule-card').length === 2")
            await click("document.querySelector('.schedules-modal #sl-new')")
            await until(instance, "!!document.querySelector('.schedule-editor-modal #sc-name')")
            await evaluate(instance, "document.querySelector('#sc-name').value = 'Draft'; true")
            await evaluate(instance, "history.back(); true")
            await until(instance, "!document.querySelector('.schedule-editor-modal') && "
                                  "!!document.querySelector('.schedules-modal')")
            await evaluate(instance, "history.back(); true")
            await until(instance, "!document.querySelector('.schedules-modal')")
            await evaluate(instance, "history.forward(); true")
            await until(instance, "document.querySelectorAll('.schedules-modal .schedule-card').length === 2")
            await evaluate(instance, "history.forward(); true")
            await until(instance, "!!document.querySelector('.schedule-editor-modal #sc-name') && "
                                  "document.querySelector('#sc-name').value === ''")
            await evaluate(instance, close_all)
            # a run's conversation opens from the history with a real click
            await evaluate(instance, "modalScheduleHistory('c0ffee000001'); true")
            await until(instance, "document.querySelectorAll('.schedule-history-modal .schedule-run').length === 2")
            await click("[...document.querySelectorAll('.schedule-history-modal .btn')].find(b => b.textContent === 'Open conversation')")
            await until(instance, "!document.querySelector('.schedule-history-modal') && state.active === 's:0:%d'" % run_sid)
            await evaluate(instance, "closeTab('s:0:%d'); true" % run_sid)
            # a schedule made by real typing and clicks, then turned off
            await evaluate(instance, "modalSchedules(); true")
            await click("document.querySelector('.schedules-modal #sl-new')")
            await until(instance, "!!document.querySelector('.schedule-editor-modal #sc-name')")
            await click("document.querySelector('#sc-name')")
            await instance.call("Input.insertText", {"text": "Disk check"}, session=page)
            await click("document.querySelector('.schedule-editor-modal .composer-box textarea')")
            await instance.call("Input.insertText", {"text": "Check the free space on every disk."}, session=page)
            await click("document.querySelector('#sc-save')")
            await until(instance, "!document.querySelector('.schedule-editor-modal') && "
                                  "state.schedules.list.some(s => s.name === 'Disk check' && s.state === 'scheduled')")
            made = next(item for item in schedules._load_all() if item["name"] == "Disk check")
            assert made["prompt"] == "Check the free space on every disk." and \
                made["timing"] == {"kind": "daily", "times": ["06:00"]} and made["next_at"] > time.time()
            await until(instance, "[...document.querySelectorAll('.schedules-modal .schedule-name')]"
                                  ".some(n => n.textContent === 'Disk check')")
            await click("[...document.querySelectorAll('.schedules-modal .schedule-card')].find(c => "
                        "c.querySelector('.schedule-name').textContent === 'Disk check').querySelector('.be-auto-track')")
            await until(instance, "state.schedules.list.some(s => s.name === 'Disk check' && s.state === 'off')")
            assert not schedules._load(made["id"])["enabled"]
    finally:
        await evaluate(instance, close_all + "; applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
        db.execute("DELETE FROM meta WHERE key GLOB 'schedule.*' OR key GLOB 'schedule_runs.*'")
        schedules.publish()
        if db.get_session(run_sid):
            db.delete_session(run_sid)
        runner.broadcast_sessions()
    print("PASS: the schedules clock among the footer's buttons, the sheet's cards with their switch at the head's end, "
          "the history's facts on one column with a long answer folded and a run opened by a real click, and the "
          "editor's fields inside the sheet with the instance's preview, on a desktop and a phone in both themes; a "
          "schedule made and turned off by real typing and clicks", flush=True)


async def question_scroll_checks(instance, capture=False):
    """A real wheel scrolls the question first, then its history at either
    edge. The card fits the chat pane, including short windows and phones;
    its last choice and answer controls remain reachable."""
    await evaluate(instance, """(() => {
        window.questionScrollStatus=demoView.status;
        demoView.status='running';demoView.updateRunState();
        window.questionScrollHistory=el('div','msg assistant');
        for(let i=0;i<18;i++) questionScrollHistory.appendChild(
            el('p',null,'Earlier dashboard discussion '+(i+1)+': keep the activity feed easy to scan.'));
        demoView.inner.appendChild(questionScrollHistory);
        // The live status row stays the transcript's last row, as the console
        // keeps it. Left above this history, the next status repaint would
        // move it back down and re-pin the tail in the middle of a check.
        demoView.syncLiveStatus();
        const preview=Array.from({length:12},(_,i)=>
            '- Detail '+(i+1)+': keep the project status and recent updates readable.').join('\\n');
        window.questionScrollReq={request_id:'question-scroll',tool_name:'AskUserQuestion',kind:'question',
            questions:[{question:'Which dashboard layout should I use?',header:'Layout',options:[
                {label:'Compact overview',description:'Summary cards followed by the activity feed.',preview},
                {label:'Activity first',description:'Recent updates followed by the summary cards.',preview},
                {label:'Split workspace',description:'Both sections together on wider screens.',preview}
            ]}]};
        for(const option of questionScrollReq.questions[0].options)
            option.preview='### '+option.label+' details\\n\\n'+preview;
        window.questionScrollState=()=>{
            const q=demoView.approvalEl,s=demoView.scroll,r=q.getBoundingClientRect(),b=s.getBoundingClientRect();
            return {question:q.scrollTop,history:s.scrollTop,max:q.scrollHeight-q.clientHeight,
                nested:s.contains(q),top:r.top,bottom:r.bottom,height:r.height,width:r.width,left:r.left,
                chatTop:b.top,chatBottom:b.bottom,chatHeight:s.clientHeight,
                overflow:q.scrollWidth>q.clientWidth,
                composerBottom:demoView.composer.box.getBoundingClientRect().bottom};
        };
        return true;
    })()""")

    async def read():
        return await evaluate(instance, "questionScrollState()")

    async def wheel(delta):
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y,
                            "deltaX": 0, "deltaY": delta}, session=instance.page_session)
        await asyncio.sleep(.25)
        return await read()

    try:
        for width, height in [(1440, 900), (1074, 961), (390, 844), (900, 400)]:
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                "deviceScaleFactor": 1, "mobile": width == 390}, session=instance.page_session)
            for light in (False, True):
                await evaluate(instance, "document.documentElement.classList.toggle('light',%s); demoView.showApproval(questionScrollReq)" % json.dumps(light))
                start = await read()
                assert start["nested"] and start["max"] > start["height"], start
                assert start["top"] >= start["chatTop"] and start["bottom"] <= start["chatBottom"], start
                assert start["height"] < start["chatHeight"] and not start["overflow"], start
                assert start["composerBottom"] <= height and start["question"] == 0, start
                x = start["left"] + start["width"] / 2
                y = start["bottom"] - min(20, start["height"] / 10)
                await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y}, session=instance.page_session)

                # Inside the question only its own contents move, in either direction.
                down = await wheel(120)
                assert down["question"] > start["question"] and down["history"] == start["history"], (start, down)
                up = await wheel(-60)
                assert up["question"] < down["question"] and up["history"] == start["history"], (down, up)

                # At the upper edge the same wheel goes to the chat history.
                await wheel(-2000)
                top = await wheel(-60)
                assert top["question"] == 0 and top["history"] < start["history"], (start, top)

                # At the lower edge it returns toward the history's tail.
                # The previous upward scroll left room for this movement.
                await wheel(2000)
                bottom = await wheel(40)
                assert abs(bottom["question"]-bottom["max"]) <= 1 and bottom["history"] > top["history"], (top, bottom)
                await evaluate(instance, "demoView.scrollBottom(true)")
                visible = await evaluate(instance, """(() => {
                    const card=demoView.approvalEl,r=card.getBoundingClientRect();
                    return [...card.querySelectorAll('.aq-other-input,.ap-btns button')].every(node=>{
                        const b=node.getBoundingClientRect();return b.top>=r.top&&b.bottom<=r.bottom;
                    });
                })()""")
                assert visible, (width, height, light, bottom)
                if capture and height != 400:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("question-scroll-{}-{}.png".format(width, "light" if light else "dark"))).write_bytes(
                        base64.b64decode(shot["data"]))

                # A new question starts at its beginning; ordinary approvals
                # still use their existing position above the composer.
                await evaluate(instance, "demoView.showApproval(questionScrollReq)")
                assert (await read())["question"] == 0
                # Keyboard focus must reveal the answer controls inside both
                # scroll boxes, without submitting or losing the selection.
                await evaluate(instance, """(() => {
                    const q=demoView.approvalEl;q.querySelector('input[type=radio]').checked=true;
                    demoView.updateApprovalControl();q.querySelector('.aq-other-input').focus();
                })()""")
                for _ in range(2):
                    for kind in ("keyDown", "keyUp"):
                        await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Tab", "code": "Tab",
                            "windowsVirtualKeyCode": 9}, session=instance.page_session)
                assert await evaluate(instance, """(() => {
                    const q=demoView.approvalEl,a=q.querySelector('.aq-answer-btn');
                    const b=a.getBoundingClientRect(),r=q.getBoundingClientRect(),s=demoView.scroll.getBoundingClientRect();
                    return document.activeElement===a&&!a.disabled&&b.top>=Math.max(r.top,s.top)&&b.bottom<=Math.min(r.bottom,s.bottom);
                })()""")
                await evaluate(instance, "demoView.showApproval({...questionScrollReq,questions:[{question:'Ready?',options:['Continue','Wait']}]})")
                if height != 400:
                    assert (await read())["max"] == 0, "short questions do not need their own scrollbar"
                await evaluate(instance, "demoView.showApproval({request_id:'plain',tool_name:'Read',input:{file_path:'src/dashboard.css'}})")
                assert await evaluate(instance, "demoView.approvalEl.parentNode===demoView.root && !demoView.approvalEl.classList.contains('question')")
                await evaluate(instance, "demoView.hideApproval()")

        # A scrollable code preview keeps its own native place in the chain:
        # code first, then the question, then the history.
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        point = await evaluate(instance, """(() => {
            const preview='```text\\n'+Array.from({length:80},(_,i)=>'preview line '+(i+1)).join('\\n')+
                '\\n```\\n\\n'+Array.from({length:20},()=>'- More layout details.').join('\\n');
            demoView.showApproval({...questionScrollReq,questions:[{question:'Use this layout?',options:[
                {label:'Continue',preview},{label:'Wait'}]}]});
            const r=demoView.approvalEl.querySelector('pre').getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2};
        })()""")
        x, y = point["x"], point["y"]
        start = await read()
        code = await wheel(80)
        assert await evaluate(instance, "demoView.approvalEl.querySelector('pre').scrollTop>0")
        assert code["question"] == 0 and code["history"] == start["history"], (start, code)
        await wheel(2000)
        parent = await wheel(80)
        assert parent["question"] > 0 and parent["history"] == start["history"], (start, parent)
    finally:
        await evaluate(instance, "demoView.hideApproval(); questionScrollHistory.remove(); demoView.status=questionScrollStatus; demoView.updateRunState(); document.documentElement.classList.remove('light')")
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "demoView.scrollBottom(true)")
    print("PASS: tall questions stay inside the chat pane; real wheel input scrolls the question first and chains to history at both ends, with reachable answers on desktop, phone and short windows in both themes", flush=True)


async def side_question_wrap_checks(instance, capture=False):
    await evaluate(instance, r"""(() => {
        const hash='0123456789abcdef'.repeat(4);
        window.wrapTestCard=asideCardNode({question:'Can you check this identifier?\n'+hash});
        fillAsideAnswer(wrapTestCard,{ok:true,text:'The identifier is:\n\n'+hash});
        demoView.inner.appendChild(wrapTestCard);
    })()""")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone"), (320, 640, "narrow")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            # Wait for the sidebar resize transition before taking evidence.
            await asyncio.sleep(.35)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); wrapTestCard.scrollIntoView({block:'end'}); true" % json.dumps(theme))
                await evaluate(instance, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                result = await evaluate(instance, """(() => {
                    const card=wrapTestCard.getBoundingClientRect();
                    const nodes=[wrapTestCard,...wrapTestCard.querySelectorAll('.aside-q,.aside-a,.md')];
                    return demoView.scroll.scrollWidth<=demoView.scroll.clientWidth && nodes.every(n=>n.scrollWidth<=n.clientWidth) &&
                        [...wrapTestCard.querySelectorAll('.aside-q,.md p')].every(n=>{
                            const range=document.createRange();range.selectNodeContents(n);
                            return [...range.getClientRects()].every(r=>r.left>=card.left && r.right<=card.right);
                        });
                })()""")
                assert result, (width, theme)
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("side-question-fixed-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
    finally:
        await evaluate(instance, "wrapTestCard.remove(); delete window.wrapTestCard; applyTheme('dark'); true")
    print("PASS: long identifiers wrap inside side-question questions and answers without horizontal overflow on desktop and phones in both themes", flush=True)


async def side_question_state_checks(instance, capture=False):
    """A waiting side question's state word ends with the turn status's own
    animated dots (asking, answering, retrying), which really animate, keep
    the word's width and stop with reduced motion; the answer's word is
    plain."""
    make = r"""(() => {
        if (window.asideStateCard) asideStateCard.remove();
        window.asideStateCard=asideCardNode({question:'just curious, could I get a status report?',request_id:'aside-dots'});
        demoView.asideCards['aside-dots']=asideStateCard;
        demoView.inner.appendChild(asideStateCard);
        asideStateCard.scrollIntoView({block:'end'});
        return true;
    })()"""
    read = r"""(() => {
        const state=asideStateCard.querySelector('.aside-state');
        const head=asideStateCard.querySelector('.aside-head').getBoundingClientRect();
        const box=state.getBoundingClientRect();
        const after=getComputedStyle(state,'::after');
        return {text:state.textContent, label:state.getAttribute('aria-label'),
            live:state.classList.contains('prompt-status-label'),
            content:after.content, animation:after.animationName, clip:after.clipPath,
            width:box.width, right:box.right, headRight:head.right,
            oneLine:box.height<=parseFloat(getComputedStyle(state).lineHeight)+1};
    })()"""
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            await asyncio.sleep(.35)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await evaluate(instance, make)
                asking = await evaluate(instance, read)
                assert asking["live"] and asking["text"] == "asking" and asking["label"] == "asking…", asking
                assert asking["content"] == '"..."' and asking["animation"] == "prompt-status-dots", asking
                assert asking["right"] <= asking["headRight"] + .5 and asking["oneLine"], asking
                # the dots step through one, two and three while the word holds its width
                clips, widths = set(), set()
                for _ in range(9):
                    sample = await evaluate(instance, read)
                    clips.add(sample["clip"])
                    widths.add(round(sample["width"], 2))
                    await asyncio.sleep(.15)
                assert len(clips) >= 2 and len(widths) == 1, (clips, widths)
                await evaluate(instance, "demoView.noteAskProgress({request_id:'aside-dots',status:'started'}); true")
                answering = await evaluate(instance, read)
                assert answering["live"] and answering["text"] == "answering", answering
                assert answering["label"] == "answering…" and answering["animation"] == "prompt-status-dots", answering
                assert answering["right"] <= answering["headRight"] + .5 and answering["oneLine"], answering
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("side-question-dots-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
                await evaluate(instance, "demoView.noteAskProgress({request_id:'aside-dots',status:'api_retry',attempt:2,max_retries:10}); true")
                retrying = await evaluate(instance, read)
                assert retrying["text"] == "retrying 2/10" and retrying["label"] == "retrying 2/10…", retrying
                assert retrying["animation"] == "prompt-status-dots", retrying
                await evaluate(instance, "demoView.noteAskProgress({request_id:'aside-dots',status:'started'}); true")
        await instance.call("Emulation.setEmulatedMedia", {"features": [
            {"name": "prefers-reduced-motion", "value": "reduce"}]}, session=instance.page_session)
        still = await evaluate(instance, read)
        assert still["animation"] == "none" and still["content"] == '"..."', still
        await instance.call("Emulation.setEmulatedMedia", {"features": []}, session=instance.page_session)
        await evaluate(instance, "fillAsideAnswer(asideStateCard,{ok:true,text:'All good.'}); "
                       "delete demoView.asideCards['aside-dots']; true")
        answered = await evaluate(instance, read)
        assert not answered["live"] and answered["text"] == "answered" and answered["label"] is None, answered
        assert answered["content"] in ("none", "normal") and answered["animation"] == "none", answered
        # a late progress frame for an answered question changes nothing
        await evaluate(instance, "demoView.noteAskProgress({request_id:'aside-dots',status:'started'}); true")
        assert (await evaluate(instance, read))["text"] == "answered"
        for result, word in [({"ok": False, "cancelled": True}, "cancelled"),
                             ({"ok": False, "error": "No answer"}, "unanswered"),
                             ({"ok": True, "synthetic": True, "text": "API error"}, "no answer")]:
            settled = await evaluate(instance, r"""(() => {
                const card=asideCardNode({question:'q'}); demoView.inner.appendChild(card);
                fillAsideAnswer(card,%s);
                const state=card.querySelector('.aside-state');
                const out={text:state.textContent, live:state.classList.contains('prompt-status-label'),
                    animation:getComputedStyle(state,'::after').animationName};
                card.remove(); return out;
            })()""" % json.dumps(result))
            assert settled == {"text": word, "live": False, "animation": "none"}, (word, settled)
    finally:
        await instance.call("Emulation.setEmulatedMedia", {"features": []}, session=instance.page_session)
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
        await evaluate(instance, "window.asideStateCard && asideStateCard.remove(); delete window.asideStateCard; "
                       "delete demoView.asideCards['aside-dots']; applyTheme('dark'); true")
    print("PASS: a waiting side question's asking, answering and retrying words end with the status line's own "
          "animated dots, stepping while the word keeps its width inside the card's head, still under reduced "
          "motion, and every answered, unanswered, cancelled or placeholder word is plain, on desktop and phone "
          "in both themes", flush=True)


async def status_color_checks(instance, capture=False):
    await evaluate(instance, "window.statusTestLinks=state.workspaceLinks; true")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            await asyncio.sleep(.35)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                for surface in ("tasks", "review", "workspace"):
                    if surface == "tasks":
                        await evaluate(instance, """(() => {
                            window.statusTestModal=modal('<h2>Tasks</h2><div class="status-test-tasks"></div>');
                            const preview={overview:statusTestModal.m.querySelector('.status-test-tasks'),tab:{bid:0}};
                            SessionWorkspaceView.prototype.renderOverview.call(preview,[{
                                ...demoView.session,id:999,name:'Review dashboard spacing',
                                task:{state:'running',created_at:1,prompt:'Check the desktop and phone layouts.'}}]);
                        })()""")
                        selector = ".status-test-tasks .t-state"
                        tone = "busy"
                    elif surface == "review":
                        await evaluate(instance, """(async () => {
                            const savedApi=api;
                            api=async (bid,path,options) => path.endsWith('/tasks/999/review') ?
                                {files:'',diff:'',has_changes:false} : savedApi(bid,path,options);
                            try { await modalReviewTask({tab:{bid:0,sid:1}}, {
                                id:999,name:'Review dashboard spacing',task:{state:'failed'}}); }
                            finally { api=savedApi; }
                        })()""")
                        selector = ".task-review-facts .wsf-v.bad"
                        tone = "bad"
                    else:
                        await evaluate(instance, """state.workspaceLinks=[{id:999,exec_backend:0,session_id:1,
                            ws_backend:0,ws_name:'Garden laptop',exec_name:'Studio',state:'conflict',
                            conflicts:[],root:'/home/mira/projects/harbor'}];
                            modalWorkspaceLink(0,{...demoView.session,
                                workspace:{root:'/home/mira/projects/harbor',node:'Garden laptop'}}); true""")
                        selector = ".ws-link-modal .wsf-v.warn"
                        tone = "warn"
                    result = await evaluate(instance, """(() => {
                        const node=document.querySelector(%s);
                        const original=node.className;
                        const tones={ok:'--ok',warn:'--warn',bad:'--err',busy:'--acc2'};
                        const result=Object.entries(tones).every(([tone,token])=>{
                            node.classList.remove('ok','warn','bad','busy');node.classList.add(tone);
                            const probe=document.createElement('span');probe.style.color='var('+token+')';node.parentNode.appendChild(probe);
                            const match=getComputedStyle(node).color===getComputedStyle(probe).color;
                            probe.remove();return match;
                        });
                        node.className=original;return result && node.classList.contains(%s);
                    })()""" % (json.dumps(selector),json.dumps(tone)))
                    assert result, (width, theme, surface)
                    await evaluate(instance, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                    if capture:
                        shot=await instance.call("Page.captureScreenshot", {"format":"png"},session=instance.page_session)
                        (BASE / "data" / ("status-colors-fixed-"+surface+"-"+name+"-"+theme+".png")).write_bytes(base64.b64decode(shot["data"]))
                    await evaluate(instance, """document.querySelector('#tr-close')?.click();
                        document.querySelector('#wsl-close')?.click();
                        if(window.statusTestModal){statusTestModal.close();delete window.statusTestModal;} true""")
    finally:
        await evaluate(instance, "state.workspaceLinks=statusTestLinks; delete window.statusTestLinks; applyTheme('dark'); true")
    print("PASS: task, review and workspace statuses use all four shared tone colors on desktop and phone in both themes", flush=True)


async def vnc_throughput_checks(instance, capture=False):
    await evaluate(instance, """(() => {
        window.vncPreview = modal('<h2>Remote screen · demo</h2>');
        vncPreview.m.style.setProperty('--modal-w', 'var(--modal-w-wide)');
        window.vncDemo = new VncView({bid:0, vncId:'A8AR', vncHost:'desk.example'});
        vncDemo.root.classList.add('on');
        vncDemo.root.style.position='relative';
        vncDemo.root.style.height='280px';
        vncPreview.m.appendChild(vncDemo.root);
        if (getComputedStyle(vncDemo.frameStats).display!=='none' ||
            getComputedStyle(vncDemo.throughputText).display!=='none')
            throw new Error('Unavailable VNC statistics must be hidden');
        vncDemo.connected=true; vncDemo.viewerActive=true;
        vncDemo.renderIdentity(); vncDemo.setSize(1280,800);
        vncDemo.recordFrame();
        vncDemo.handleMessage({type:'throughput',bytes_per_second:1572864});
    })()""")
    try:
        await until(instance, "!vncDemo.frameStats.classList.contains('hidden')")
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": name == "phone"}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); vncDemo.throughputText.scrollIntoView({block:'nearest',inline:'end'}); true" % json.dumps(theme))
                await asyncio.sleep(.25)
                assert await evaluate(instance, """(() => {
                    const p=vncDemo.throughputText, r=p.getBoundingClientRect();
                    const stats=p.previousElementSibling, s=stats.getBoundingClientRect();
                    const viewport=vncDemo.meta.getBoundingClientRect();
                    return p.textContent==='1.5 MiB/s' && stats.contains(vncDemo.fpsText) &&
                        r.height===s.height && r.top===s.top && r.left>s.right &&
                        r.right<=viewport.right && r.left>=viewport.left &&
                        document.documentElement.scrollWidth<=innerWidth;
                })()"""), (width, theme)
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format":"png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("vnc-throughput-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
        assert await evaluate(instance, """(() => {
            vncDemo.handleMessage({type:'gone',reason:'The VNC server closed the connection'});
            const frame=new ArrayBuffer(14), head=new DataView(frame);
            head.setUint8(0,1); head.setUint16(6,1,true); head.setUint16(8,1,true);
            vncDemo.applyFrame(frame);
            return !vncDemo.connected && vncDemo.stateText.textContent==='Disconnected' &&
                vncDemo.isDead() && getComputedStyle(vncDemo.throughputText).display==='none';
        })()"""), "late pixels must not erase a visible disconnect"
    finally:
        await evaluate(instance, "vncDemo.destroy(); vncPreview.close(); applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width":1440,"height":900,"deviceScaleFactor":1,"mobile":False},
                            session=instance.page_session)
    print("PASS: VNC throughput pill beside dimensions/FPS on desktop and phone in both themes", flush=True)


async def rdp_checks(instance):
    """Remote Desktop in real layout. A real click on the + menu's New RDP
    connection opens the remote screen dialog with the RDP fields - port 3389,
    a user name, the password and a desktop size - on a desktop and a phone in
    both themes, nothing reaching past the dialog and Connect in view; a real
    click on Connect posts protocol rdp with the user and the size it shows,
    and the tab opens knowing its protocol. The pane of an RDP connection
    names itself RDP, and its address names the user, the security and the
    certificate's fingerprint. The composer's "@" list offers New RDP
    connection, whose wizard builds the directive the agent's guidance reads,
    inserted by a real click."""
    async def press(expression):
        point = await evaluate(instance, """(() => {const n=(%s); n.scrollIntoView({block:'nearest'});
            const r=n.getBoundingClientRect(); return {x:r.left+r.width/2, y:r.top+r.height/2};})()""" % expression)
        await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseMoved"), session=instance.page_session)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    shots = os.environ.get("RDP_SHOT")
    await evaluate(instance, """(() => {
        window.rdpApi = api; window.rdpPosts = [];
        api = (bid, path, opts = {}) => {
            if (path === 'vnc/instances' && opts.method === 'POST') {
                rdpPosts.push(JSON.parse(JSON.stringify(opts.body)));
                return Promise.resolve({ok: true, vnc: {id: 'RD01', protocol: 'rdp',
                    host: opts.body.host, port: 3389, label: ''}});
            }
            return rdpApi(bid, path, opts);
        };
        window.rdpOpen = openVncTab; window.rdpOpened = [];
        openVncTab = (...args) => { rdpOpened.push(JSON.parse(JSON.stringify(args))); return null; };
        return true;
    })()""")
    try:
        posts = 0
        for width, height, scale, name in [(1440, 900, 1, "desktop"), (390, 844, 2, "mobile")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": scale,
                "mobile": name == "mobile"}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await press("document.querySelector('.workspace-pane.focused .tab-add-wrap .icon-btn')")
                await until(instance, "!$('tab-add-menu').classList.contains('hidden')")
                await press("document.querySelector('#tab-add-menu button[data-act=new-rdp]')")
                await until(instance, "!!document.querySelector('#nv-user')")
                facts = await evaluate(instance, """(() => {
                    const m = $('nv-form').closest('.modal'), box = m.getBoundingClientRect();
                    const shown = [...m.querySelectorAll('input,select,button,.choice-control')]
                        .filter(n => n.getClientRects().length && getComputedStyle(n).display !== 'none');
                    const go = $('nv-go').getBoundingClientRect();
                    return {title: m.querySelector('h2').textContent, port: $('nv-port').value,
                        size: $('nv-size').value, hint: !!m.querySelector('.hint'),
                        inside: shown.every(n => { const r = n.getBoundingClientRect();
                            return r.left >= box.left - 0.5 && r.right <= box.right + 0.5; }),
                        sideways: m.scrollWidth > m.clientWidth + 1,
                        connect: go.width > 0 && go.bottom <= innerHeight + 0.5};
                })()""")
                assert facts == {"title": "New RDP connection", "port": "3389", "size": "1280x800",
                                 "hint": True, "inside": True, "sideways": False, "connect": True}, \
                    (name, theme, facts)
                if shots:
                    data = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("rdp-dialog-%s-%s.png" % (name, theme))).write_bytes(
                        base64.b64decode(data["data"]))
                await evaluate(instance, """$('nv-host').value = 'desk.example';
                    $('nv-user').value = 'CORP\\\\alice'; $('nv-pass').value = 'pw';
                    $('nv-size').value = '1920x1080';
                    $('nv-size').dispatchEvent(new Event('change', {bubbles: true})); true""")
                await press("$('nv-go')")
                posts += 1
                await until(instance, "rdpPosts.length === %d && !document.querySelector('#nv-form')" % posts)
                sent = await evaluate(instance, "rdpPosts[rdpPosts.length - 1]")
                assert {key: sent[key] for key in ("protocol", "host", "port", "username", "width",
                                                   "height", "password")} == {
                    "protocol": "rdp", "host": "desk.example", "port": "3389",
                    "username": "CORP\\alice", "width": 1920, "height": 1080, "password": "pw"}, sent
                opened = await evaluate(instance, "rdpOpened[rdpOpened.length - 1]")
                assert opened[1] == "RD01" and opened[3]["protocol"] == "rdp", opened

        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
        pane = await evaluate(instance, """(() => {
            window.rdpPreview = modal('<h2>Remote screen · demo</h2>');
            rdpPreview.m.style.setProperty('--modal-w', 'var(--modal-w-wide)');
            window.rdpView = new VncView({bid: 0, vncId: 'RD01', vncHost: 'desk.example',
                vncPort: 3389, vncProtocol: 'rdp'});
            rdpView.root.classList.add('on');
            rdpView.root.style.position = 'relative'; rdpView.root.style.height = '280px';
            rdpPreview.m.appendChild(rdpView.root);
            rdpView.handleMessage({type: 'status', id: 'RD01', protocol: 'rdp', host: 'desk.example',
                port: 3389, connected: true, view_only: false, width: 1280, height: 800,
                name: 'DESK-01', username: 'CORP\\\\alice', security: 'NLA',
                certificate: 'AB:CD:EF', viewers: 1});
            return {kind: rdpView.root.querySelector('.vnc-kind').textContent,
                    target: rdpView.targetText.textContent, title: rdpView.targetText.title,
                    state: rdpView.stateText.textContent,
                    cad: getComputedStyle(rdpView.cadBtn).display !== 'none'};
        })()""")
        assert pane == {"kind": "RDP", "target": "desk.example · DESK-01",
                        "title": "desk.example · DESK-01\nSigned in as CORP\\alice\n"
                                 "Network Level Authentication over TLS\n"
                                 "Certificate SHA-256 AB:CD:EF",
                        "state": "Connected", "cad": True}, pane
        if shots:
            data = await instance.call("Page.captureScreenshot", {"format": "png"},
                                       session=instance.page_session)
            (BASE / "data" / "rdp-pane.png").write_bytes(base64.b64decode(data["data"]))
        await evaluate(instance, "rdpView.destroy(); rdpPreview.close(); true")

        # The composer's "@" list and its RDP wizard, by real clicks.
        await evaluate(instance, """(() => { const c = demoView.composer;
            c.ta.focus(); c.set('look at @rdp'); c.ta.setSelectionRange(12, 12);
            c.ta.dispatchEvent(new Event('input', {bubbles: true})); return true; })()""")
        await until(instance, "demoView.composer.mention && demoView.composer.mention.items.some(i => i.label === 'New RDP connection')")
        await press("[...demoView.root.querySelectorAll('.mention-pop .mention-item')]"
                    ".find(n => n.textContent.includes('New RDP connection'))")
        await until(instance, "!!document.querySelector('#vs-user')")
        await evaluate(instance, """(() => { for (const [id, value] of [['vs-host', 'desk.example'],
                ['vs-user', 'CORP\\\\alice'], ['vs-pass', 'two words']]) {
                $(id).value = value; $(id).dispatchEvent(new Event('input', {bubbles: true})); }
            return true; })()""")
        assert await evaluate(instance, "$('vs-preview').textContent") == \
            '@RDP desk.example CORP\\alice "two words"'
        await press("$('vs-go')")
        await until(instance, "!document.querySelector('#vs-form')")
        assert await evaluate(instance, "demoView.composer.ta.value") == \
            'look at @RDP desk.example CORP\\alice "two words" '
        await evaluate(instance, "demoView.composer.set(''); true")
    finally:
        await evaluate(instance, "api = rdpApi; openVncTab = rdpOpen; applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
    print("PASS: New RDP connection from the + menu with its fields in view on a desktop and a phone in "
          "both themes, Connect posting protocol rdp with the user and size shown, the pane naming RDP, "
          "its user, security and fingerprint, and the composer's RDP wizard inserting the directive",
          flush=True)


async def vnc_connection_checks(instance):
    await evaluate(instance, """(() => {
        window.vncOriginalApi=api;
        window.vncRequests=[];
        api=(bid,path,opts={}) => {
            if(path==='vnc/instances' && opts.method==='POST') {
                vncRequests.push({bid,path,opts});
                return new Promise((resolve,reject) => {window.vncRejectConnect=reject;});
            }
            if(path.startsWith('vnc/connect/') && opts.method==='DELETE') {
                vncRequests.push({bid,path,opts});
                vncRejectConnect(new Error('VNC connection cancelled'));
                return Promise.resolve({ok:true});
            }
            return vncOriginalApi(bid,path,opts);
        };
    })()""")
    try:
        for width, height in [(1440, 900), (390, 844)]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width":width,"height":height,"deviceScaleFactor":1,"mobile":width==390},
                session=instance.page_session)
            for dismiss in ["document.querySelector('#nv-cancel').click()",
                            "document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))",
                            "document.querySelector('#nv-form').closest('.modal-backdrop').dispatchEvent(new MouseEvent('mousedown',{bubbles:true}))"]:
                assert await evaluate(instance, """(() => {
                    vncRequests.length=0; modalNewVnc();
                    document.querySelector('#nv-host').value='screen.example';
                    document.querySelector('#nv-form').requestSubmit();
                    const cancel=document.querySelector('#nv-cancel');
                    const r=cancel.getBoundingClientRect();
                    return !cancel.disabled && document.querySelector('#nv-go').disabled &&
                        r.width>0 && r.height>0 && r.bottom<=innerHeight;
                })()"""), (width, "Cancel must stay enabled and visible")
                await evaluate(instance, dismiss + "; true")
                await until(instance, "!document.querySelector('#nv-form') && vncRequests.length===2")
                assert await evaluate(instance, "vncRequests[1].path==='vnc/connect/'+vncRequests[0].opts.body.request_id")
    finally:
        await evaluate(instance, "api=vncOriginalApi; delete window.vncOriginalApi; true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width":1440,"height":900,"deviceScaleFactor":1,"mobile":False},
            session=instance.page_session)
    print("PASS: VNC Connect stays cancellable by button, Escape and backdrop on desktop and phone", flush=True)


async def operation_progress_checks(instance):
    """The progress dialog's one line in real layout. A single dialog stays
    open while every step a new task's preparation can say passes through it
    on a desktop and phones in both themes: always one line, the dialog never
    changing height, the clock at its right end, whole and never under the
    text, every step whole even where its figures are cut short, every line
    whole on a desktop, and the clock counting by itself. OPERATION_SHOT
    names a directory to save the dialog for a look."""
    page = instance.page_session
    shots = os.environ.get("OPERATION_SHOT")
    history = list(dict.fromkeys(session_tasks.CLONE_PHASES.values()))
    figures = {"Reading Main's Git history": "861,053 objects",
               "Packing Main's Git history": "3,374 left of 6,134 objects",
               "Copying Main's Git history": "45% · 341.20 MiB", "Checking the copied history": "80%",
               "Checking out Main's last commit": "11,284 of 12,043 files"}
    lines = [("Working…", "")] + [(step, "") for step in (
        "Waiting for this session's other task work", "Checking Claude Code's models", "Checking Main's repository",
        "Checking Main for uncommitted changes")] + [(step, figures[step]) for step in history] + [
        ("Copying Main's working files", "11,284 of 12,043 · 412.6 MiB"), ("Recording the copy's starting point", ""),
        ("Starting the task's conversation", ""), ("Finishing · can no longer be cancelled", "")]
    await evaluate(instance, """(() => {
        window.progressOriginalFetch = fetch; window.progressSaid = {state: 'running'};
        fetch = (url, opts = {}) => {
            if (url === '/api/progress-fixture') return new Promise(resolve => { window.progressFinish = () =>
                resolve(new Response(JSON.stringify({ok: true}), {status: 200})); });
            if (url.startsWith('/api/operations/')) return Promise.resolve(new Response(JSON.stringify(progressSaid)));
            return progressOriginalFetch(url, opts);
        };
        window.progressDone = false;
        api(0, 'progress-fixture', {method: 'POST', operation: 'Preparing task'}).then(() => { window.progressDone = true; });
        return true;
    })()""")
    measure = """(() => {
        const line = document.querySelector('.operation-line'), part = name => line.querySelector('.operation-' + name);
        const r = node => node.getBoundingClientRect();
        const text = part('text'), style = getComputedStyle(line), m = line.closest('.modal');
        const content = r(m).right - parseFloat(getComputedStyle(m).paddingRight) - parseFloat(getComputedStyle(m).borderRightWidth);
        return {step: part('step').textContent, figures: part('figures').textContent, time: part('time').textContent,
            lines: r(line).height / parseFloat(style.lineHeight), modal: r(m).height,
            whole: text.scrollWidth <= text.clientWidth + 0.5, stepWhole: r(part('step')).right <= r(text).right + 0.5,
            timeEnd: content - r(part('time')).right, gap: r(part('time')).left - r(text).right,
            wide: m.scrollWidth > m.clientWidth + 1 || document.documentElement.scrollWidth > innerWidth,
            clip: [r(m).left, r(m).top, r(m).width, r(m).height]};
    })()"""
    try:
        await until(instance, "!!document.querySelector('.operation-line')")
        first = await evaluate(instance, measure)
        assert first["step"] == "Working…" and re.fullmatch(r"0:0\d", first["time"]), first
        await until(instance, "document.querySelector('.operation-time').textContent !== %s" % json.dumps(first["time"]))
        for width, height, mobile in ((1440, 900, False), (390, 844, True), (360, 740, True)):
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                "deviceScaleFactor": 2 if mobile else 1, "mobile": mobile}, session=page)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                tall = set()
                for step, detail in lines:
                    # as the poll paints it, without waiting for one each
                    await evaluate(instance, """((step, detail) => {
                        progressSaid = {state: 'running', phase: step, detail};
                        document.querySelector('.operation-step').textContent = step;
                        document.querySelector('.operation-figures').textContent = detail ? ' · ' + detail : '';
                        return true; })(%s, %s)""" % (json.dumps(step), json.dumps(detail)))
                    g = await evaluate(instance, measure)
                    where = (width, theme, g)
                    assert abs(g["lines"] - 1) < 0.05, ("one line", where)
                    assert g["stepWhole"], ("the step is never cut", where)
                    assert mobile or g["whole"], ("a desktop shows the whole line", where)
                    assert abs(g["timeEnd"]) < 0.6 and g["gap"] >= 8 and not g["wide"], ("the clock at the end", where)
                    tall.add(round(g["modal"], 1))
                    if shots and step.startswith("Packing"):
                        x, y, w, h = g["clip"]
                        data = await instance.call("Page.captureScreenshot", {"format": "png", "clip": {
                            "x": x - 10, "y": y - 10, "width": w + 20, "height": h + 20, "scale": 2}}, session=page)
                        Path(shots, "operation-%d-%s.png" % (width, theme)).write_bytes(base64.b64decode(data["data"]))
                assert len(tall) == 1, ("the dialog never changes height", width, theme, tall)
        # the real poll brings the next step by itself
        await evaluate(instance, "progressSaid = {state: 'running', phase: \"Packing Main's Git history\", detail: '61%'}; true")
        await until(instance, "document.querySelector('.operation-line').textContent.startsWith(\"Packing Main's Git history · 61%\")")
        await evaluate(instance, "progressFinish(); true")
        await until(instance, "progressDone && !document.querySelector('.operation-line')")
    finally:
        await evaluate(instance, """(() => { if (window.progressFinish) progressFinish();
            if (window.progressOriginalFetch) fetch = progressOriginalFetch;
            delete window.progressOriginalFetch; delete window.progressSaid; delete window.progressFinish;
            applyTheme('dark'); return true; })()""")
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=page)
    print("PASS: the progress dialog's one line never wraps or moves the dialog, every step whole and the running "
          "clock at its end on a desktop and phones in both themes", flush=True)


async def operation_cancellation_checks(instance):
    await evaluate(instance, """(() => {
        window.cancelOriginalFetch=fetch;
        fetch=(url,opts={}) => {
            if (url==='/api/cancel-fixture')
                return new Promise(resolve => {window.cancelFinish=() => resolve(new Response(
                    JSON.stringify({error:'Operation cancelled',cancelled:true}),{status:409}));});
            if (url.startsWith('/api/operations/')) {
                if(opts.method!=='DELETE')
                    return Promise.resolve(new Response(JSON.stringify({state:'running'})));
                window.cancelSent=true;
                return Promise.resolve(new Response(JSON.stringify({state:'cancelling'})));
            }
            return cancelOriginalFetch(url,opts);
        };
    })()""")
    try:
        for width, height in [(1440, 900), (390, 844)]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width":width,"height":height,"deviceScaleFactor":1,"mobile":width==390},
                session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                for dismiss in ["document.querySelector('.operation-cancel').click()",
                                "history.back()",
                                "document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))",
                                "document.querySelector('.operation-cancel').closest('.modal-backdrop').dispatchEvent(new MouseEvent('mousedown',{bubbles:true}))"]:
                    assert await evaluate(instance, """(() => {
                        window.cancelSent=false; window.cancelOutcome=false;
                        api(0,'cancel-fixture',{method:'POST',operation:'Preparing task'}).catch(
                            error => {window.cancelOutcome=error.cancelled;});
                        return !document.querySelector('.operation-cancel');
                    })()"""), (width, theme, "the dialog waits out its delay before interrupting")
                    await until(instance, "!!document.querySelector('.operation-cancel')")
                    assert await evaluate(instance, """(() => {
                        const button=document.querySelector('.operation-cancel'), r=button.getBoundingClientRect();
                        return !button.disabled && document.activeElement===button && r.width>0 &&
                            r.bottom<=innerHeight && document.documentElement.scrollWidth<=innerWidth;
                    })()"""), (width, theme, "Cancel must be focused, visible and reachable")
                    await evaluate(instance, dismiss + "; true")
                    await until(instance, "cancelSent && document.querySelector('.operation-cancel').disabled")
                    assert await evaluate(instance, "!cancelOutcome && document.querySelector('.modal-copy').textContent.includes('waiting for cleanup')")
                    await evaluate(instance, "cancelFinish(); true")
                    await until(instance, "cancelOutcome && !document.querySelector('.operation-cancel')")
    finally:
        await evaluate(instance, "fetch=cancelOriginalFetch; delete window.cancelOriginalFetch; applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width":1440,"height":900,"deviceScaleFactor":1,"mobile":False},
            session=instance.page_session)
    print("PASS: deferred progress dialog, then Cancel, Escape and backdrop stay visible through cleanup on desktop and phone in both themes", flush=True)


async def identity_pill_checks(instance, capture=False):
    await evaluate(instance, """(() => {
        window.identityStops=[];
        window.identityPreview=modal('<h2>Browser and terminal IDs</h2><p class="modal-copy">Component comparison · anonymous preview</p>');
        for(const [label,id] of [['Browser','A7K2'],['Terminal','B8L3']]) {
            const meta=el('div','br-meta edge-scroll-viewport'+(label==='Terminal'?' term-meta':''));
            const strip=el('div','br-meta-scroll');meta.appendChild(strip);
            const pill=el('div','br-ident');pill.setAttribute('aria-label',label+' identity');
            pill.append(el('span','br-ident-label',label),el('span','br-id',id));
            const button=el('button','icon-btn br-copy-id'+(label==='Terminal'?' term-copy-id':''));
            button.type='button';button.setAttribute('aria-label','Copy '+label+' ID');
            button.appendChild(copyIcon());pill.appendChild(button);strip.appendChild(pill);
            const owner=el('button','br-owner');
            owner.appendChild(el('span','br-owner-text','Harbor accessibility and dashboard navigation review for the autumn release'));
            strip.appendChild(owner);
            if(label==='Browser') strip.appendChild(el('span','br-stats','813 × 961 · 60.0 FPS'));
            identityPreview.m.appendChild(meta);
            identityStops.push(wireMetadataScrolling(meta));
        }
    })()""")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone"), (320, 640, "narrow")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width":width,"height":height,"deviceScaleFactor":1,"mobile":width<900},session=instance.page_session)
            await asyncio.sleep(.35)
            for theme in ("dark","light"):
                await evaluate(instance,"applyTheme(%s); true" % json.dumps(theme))
                result=await evaluate(instance,"""[...identityPreview.m.querySelectorAll('.br-ident')].every(p=>{
                    const b=p.querySelector('.br-copy-id'),r=p.getBoundingClientRect(),q=b.getBoundingClientRect();
                    const icon=b.querySelector('svg').getBoundingClientRect();
                    const owner=p.parentElement.querySelector('.br-owner').getBoundingClientRect();
                    const hit=document.elementFromPoint(q.x+q.width/2,q.y+q.height/2);
                    return r.height===28 && q.width===27 && q.top>=r.top+1 && q.bottom<=r.bottom-1 &&
                        q.left>=r.left+1 && q.right<=r.right-1 && owner.left>=r.right &&
                        icon.top>=q.top && icon.bottom<=q.bottom && b.contains(hit);
                })""")
                assert result,(width,theme)
                # Check actual layout and the document wheel hook together:
                # overflow stays one row, fades follow scrolling to both ends.
                assert await evaluate(instance, """[...identityPreview.m.querySelectorAll('.br-meta-scroll')].every(s=>{
                    const v=s.parentElement, css=getComputedStyle(s), top=s.firstElementChild.getBoundingClientRect().top;
                    const e=new WheelEvent('wheel',{deltaY:10000,bubbles:true,cancelable:true});
                    const fits=[...s.children].every(p=>Math.abs(p.getBoundingClientRect().top-top)<1);
                    const faded=parseFloat(v.style.getPropertyValue('--edge-scroll-right-fade-size'))>0;
                    s.dispatchEvent(e);
                    return fits && faded && e.defaultPrevented && css.overflowX==='auto' &&
                        css.touchAction.includes('pan-x') && css.maskImage.includes('linear-gradient');
                })"""), (width,theme)
                await until(instance, """[...identityPreview.m.querySelectorAll('.br-meta-scroll')].every(s=>
                    Math.abs(s.scrollLeft-(s.scrollWidth-s.clientWidth))<1 &&
                    parseFloat(s.parentElement.style.getPropertyValue('--edge-scroll-right-fade-size'))===0)""")
                assert await evaluate(instance, """[...identityPreview.m.querySelectorAll('.br-meta-scroll')].every(s=>{
                    const e=new WheelEvent('wheel',{deltaY:100,bubbles:true,cancelable:true});s.dispatchEvent(e);
                    const left=parseFloat(s.parentElement.style.getPropertyValue('--edge-scroll-left-fade-size'))>0;
                    s.dispatchEvent(new WheelEvent('wheel',{deltaY:-10000,bubbles:true,cancelable:true}));
                    return left && !e.defaultPrevented;
                })"""), (width,theme)
                await until(instance, """[...identityPreview.m.querySelectorAll('.br-meta-scroll')].every(s=>s.scrollLeft===0 &&
                    parseFloat(s.parentElement.style.getPropertyValue('--edge-scroll-left-fade-size'))===0)""")
                if capture:
                    shot=await instance.call("Page.captureScreenshot",{"format":"png"},session=instance.page_session)
                    (BASE / "data" / ("identity-pills-fixed-"+name+"-"+theme+".png")).write_bytes(base64.b64decode(shot["data"]))
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width":1440,"height":900,"deviceScaleFactor":1,"mobile":False},session=instance.page_session)
        await evaluate(instance,"identityPreview.m.querySelectorAll('.br-owner-text').forEach(p=>p.textContent='Harbor'); true")
        await until(instance,"""[...identityPreview.m.querySelectorAll('.br-meta-scroll')].every(s=>s.scrollWidth===s.clientWidth &&
            parseFloat(s.parentElement.style.getPropertyValue('--edge-scroll-right-fade-size'))===0)""")
        await evaluate(instance,"identityPreview.m.querySelector('.br-stats').textContent='Stream dimensions and frame rate '.repeat(8); true")
        await until(instance,"parseFloat(identityPreview.m.querySelector('.br-meta').style.getPropertyValue('--edge-scroll-right-fade-size'))>0")
    finally:
        await evaluate(instance,"identityStops.forEach(stop=>stop()); delete window.identityStops; identityPreview.close(); delete window.identityPreview; applyTheme('dark'); true")
    print("PASS: browser and terminal identity rows stay single-line with working wheel scrolling, boundary fades and Copy ID controls on desktop and phones in both themes",flush=True)


async def timer_error_checks(instance, capture=False):
    await evaluate(instance, """(() => {
        window.timerPreview=modal('<h2>Settings preview</h2>');
        window.timerView={renderGeneration:1};
        timerPreview.m.appendChild(SettingsView.prototype.timerSettingsCard.call(timerView,
            [{bid:0,name:'Studio'}],state.timers,1));
    })()""")
    try:
        for width,height,name in [(1440,900,"desktop"),(390,844,"phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride",{"width":width,"height":height,"deviceScaleFactor":1,"mobile":width<900},session=instance.page_session)
            await asyncio.sleep(.35)
            for theme in ('dark','light'):
                await evaluate(instance,"applyTheme(%s); true" % json.dumps(theme))
                result=await evaluate(instance,"""(async () => {
                    const row=timerPreview.m.querySelector('.timer-row'), input=row.querySelector('input'),button=row.querySelector('button'),error=row.querySelector('.form-error');
                    const oldApi=api;let calls=0;
                    api=async ()=>{calls++;throw new Error('Preview save failure');};
                    try {
                        input.value='-1';await row.onsubmit({preventDefault(){}});
                        if(calls || error.classList.contains('hidden') || !error.textContent.includes('whole number')) return false;
                        timerView.timerSettingsSync();
                        if(input.value!=='-1' || error.classList.contains('hidden')) return false;
                        input.value=input.min;input.dispatchEvent(new Event('input'));
                        if(!error.classList.contains('hidden')) return false;
                        await row.onsubmit({preventDefault(){}});
                        if(calls!==1 || !error.textContent.includes('Preview save failure') || button.disabled) return false;
                        input.onkeydown({key:'Escape'});
                        if(!error.classList.contains('hidden')) return false;
                        input.value='-1';await row.onsubmit({preventDefault(){}});
                        row.scrollIntoView({block:'center'});
                        return !document.querySelector('.toast') && input.getAttribute('aria-invalid')==='true';
                    } finally {api=oldApi;}
                })()""")
                assert result,(width,theme)
                if capture:
                    shot=await instance.call('Page.captureScreenshot',{'format':'png'},session=instance.page_session)
                    (BASE/'data'/('timer-errors-fixed-'+name+'-'+theme+'.png')).write_bytes(base64.b64decode(shot['data']))
    finally:
        await evaluate(instance,"timerPreview.close(); delete window.timerPreview; delete window.timerView; applyTheme('dark'); true")
    print('PASS: timer validation and save failures stay inline, persist across repaint, clear on edit/Escape, and never toast',flush=True)


async def usage_error_checks(instance, capture=False):
    await evaluate(instance, """(() => {
        window.usagePreview=modal('<h2>Usage refresh</h2>');
        window.usageTestRow=SettingsView.prototype.usageRefreshRow.call({},'Studio',0);
        usagePreview.m.appendChild(usageTestRow.root);
    })()""")
    try:
        for width,height,name in [(1440,900,'desktop'),(390,844,'phone'),(320,640,'narrow')]:
            await instance.call('Emulation.setDeviceMetricsOverride',{'width':width,'height':height,'deviceScaleFactor':1,'mobile':width<900},session=instance.page_session)
            await asyncio.sleep(.35)
            for theme in ('dark','light'):
                await evaluate(instance,'applyTheme(%s); true' % json.dumps(theme))
                for message in ('The account refresh could not finish because the backend is temporarily unavailable. Check its connection and try again.', 'Request failed: '+('0123456789abcdef'*8)):
                    await evaluate(instance,'usageTestRow.update({enabled:true,minutes:5,last_error:%s}, "ok", true); true' % json.dumps(message))
                    result=await evaluate(instance,"""(() => {
                        const note=usageTestRow.root.querySelector('.usage-refresh-note');
                        const r=note.getBoundingClientRect(),range=document.createRange();range.selectNodeContents(note);
                        return note.scrollWidth<=note.clientWidth && note.scrollHeight<=note.clientHeight &&
                            [...range.getClientRects()].every(q=>q.left>=r.left && q.right<=r.right+1 && q.top>=r.top-1 && q.bottom<=r.bottom+1) &&
                            usagePreview.m.scrollWidth<=usagePreview.m.clientWidth;
                    })()""")
                    assert result,(width,theme,message)
                    if capture and message.startswith('The account'):
                        shot=await instance.call('Page.captureScreenshot',{'format':'png'},session=instance.page_session)
                        (BASE/'data'/('usage-error-fixed-'+name+'-'+theme+'.png')).write_bytes(base64.b64decode(shot['data']))
    finally:
        await evaluate(instance,"usagePreview.close(); delete window.usagePreview; delete window.usageTestRow; applyTheme('dark'); true")
    print('PASS: complete usage-refresh errors and long identifiers remain visible without overflow on desktop and phones in both themes',flush=True)


async def sidebar_width_checks(instance, capture=False):
    """The footer fits at its worst case, through every way of setting width."""
    async def viewport(width, phone=False):
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": 844 if phone else 900,
            "deviceScaleFactor": 2 if phone else 1, "mobile": phone}, session=instance.page_session)
        await evaluate(instance, "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")

    async def mouse(kind, x, clicks=1):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": 100, "button": "left",
            "buttons": 0 if kind == "mouseReleased" else 1,
            "clickCount": clicks}, session=instance.page_session)

    async def settled():
        await until(instance, "!$('app').classList.contains('side-animating') && "
                    "!$('app').classList.contains('side-dragging')")

    motion = """(() => {
        const rect=n=>{const r=n.getBoundingClientRect();return {left:r.left,right:r.right,width:r.width}};
        return {side:rect($('side')),main:rect(document.querySelector('.main')),
            opacity:Number(getComputedStyle($('side')).opacity),
            parts:[...$('side').querySelectorAll('.side-actions,.side-scroll,.side-search,.side-foot')].map(rect)};
    })()"""

    async def sample_motion(action=""):
        await evaluate(instance, """window.sideFrames=[]; %s;
            (()=>{const frames=sideFrames; const sample=()=>{frames.push(%s);
                if($('app').classList.contains('side-animating') || $('app').classList.contains('side-dragging'))
                    requestAnimationFrame(sample)}; sample()})(); true""" % (action, motion))

    async def moved_together(content_width):
        await settled()
        frames = await evaluate(instance, "sideFrames")
        moving = [frame for frame in frames if 0 < frame["side"]["width"] < content_width - 1]
        assert len(moving) >= 2, frames
        for frame in moving:
            width = frame["side"]["width"]
            head = frame["parts"][0]
            assert abs(head["width"] - content_width) < .1, frame
            assert abs(head["left"] - (width - content_width)) < .1, frame
            assert abs(frame["main"]["left"] - width) < .1, frame

    async def fits(where):
        value = await evaluate(instance, """(() => {
            $('conn-dot').classList.add('ok'); renderHostCpu(100);
            $('btn-bell').classList.remove('hidden');
            const side=$('side').getBoundingClientRect(), foot=$('side').querySelector('.side-foot');
            const items=[...foot.querySelectorAll('.foot-row .icon-btn,.host-cpu,.conn-dot')].map(n=>{
                const r=n.getBoundingClientRect();
                return {id:n.id,left:r.left,right:r.right,width:r.width,height:r.height,
                    clipped:n.scrollWidth>n.clientWidth+1, icon:n.classList.contains('icon-btn')};
            });
            return {width:side.width,left:side.left,right:side.right,viewport:innerWidth,items,
                inset:parseFloat(getComputedStyle(foot).paddingRight),cpu:$('host-cpu').textContent};
        })()""")
        assert value["cpu"] == "100%", (where, value)
        assert value["left"] >= -.1 and value["right"] <= value["viewport"] + .1, (where, value)
        for item in value["items"]:
            assert item["width"] > 0 and not item["clipped"], (where, value)
            assert item["left"] >= value["left"] + value["inset"] - .1, (where, value)
            assert item["right"] <= value["right"] - value["inset"] + .1, (where, value)
            if item["icon"]:
                assert abs(item["width"] - item["height"]) < .1, (where, value)
        for before, after in zip(value["items"], value["items"][1:]):
            assert before["right"] <= after["left"], (where, value)
        return value["width"]

    await viewport(1440)
    # the connection dot pulses while it is red, and only then; reduced motion stills it
    dot = """(() => { const d = $('conn-dot'), was = d.classList.contains('ok'), read = () => {
        return {name: getComputedStyle(d).animationName}; };
      d.classList.remove('ok'); const red = read(); d.classList.add('ok'); const green = read();
      d.classList.toggle('ok', was); return {red, green}; })()"""
    pulse = await evaluate(instance, dot)
    assert pulse["red"]["name"] == "conn-dot-pulse" and pulse["green"]["name"] == "none", pulse
    await instance.call("Emulation.setEmulatedMedia", {"features": [
        {"name": "prefers-reduced-motion", "value": "reduce"}]}, session=instance.page_session)
    assert (await evaluate(instance, dot))["red"]["name"] == "none"
    await instance.call("Emulation.setEmulatedMedia", {"features": []}, session=instance.page_session)
    # A width saved by an older console is corrected during boot, even while
    # the bell and CPU are hidden. Showing either must not resize the sidebar.
    await evaluate(instance, "lsSet('puppy.sidew','200'); lsSet('puppy.sidecollapsed',''); true")
    await instance.call("Page.reload", session=instance.page_session)
    await until(instance, "typeof navigation!=='undefined' && !!navigation.current && state.sessions.length>0")
    hidden_width = await evaluate(instance, "$('side').getBoundingClientRect().width")
    minimum = await fits("saved narrow width on reload")
    assert minimum == hidden_width, (minimum, hidden_width)
    for theme in ("dark", "light"):
        await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
        # Shrinking from a normal width cannot leave a squeezed footer behind.
        await evaluate(instance, "lsSet('puppy.sidew','360'); setSideCollapsed(false,false); true")
        await mouse("mousePressed", 360)
        await mouse("mouseMoved", minimum)
        before_slide = await evaluate(instance, motion)
        await mouse("mouseMoved", 200)
        sliding = await evaluate(instance, motion)
        assert abs(sliding["main"]["left"] - 200) < .1, sliding
        assert 0 < sliding["opacity"] < 1, sliding
        for before, moving in zip(before_slide["parts"], sliding["parts"]):
            assert abs(moving["left"] - before["left"] - (200 - minimum)) < .1, (before_slide, sliding)
            assert abs(moving["width"] - before["width"]) < .1, (before_slide, sliding)
        if capture:
            shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
            (BASE / "data" / ("sidebar-slide-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
        await asyncio.sleep(.15)  # release by position rather than fling speed
        await sample_motion()
        await mouse("mouseReleased", 200)
        await moved_together(minimum)
        await fits(theme + " after dragging below the minimum")
        # Releasing into a full collapse holds the same content width as the
        # drag; the button then brings the saved wider sidebar in from the left.
        await mouse("mousePressed", 360)
        await mouse("mouseMoved", 80)
        await asyncio.sleep(.15)
        await sample_motion()
        await mouse("mouseReleased", 80)
        await moved_together(minimum)
        assert await evaluate(instance, "$('side').getBoundingClientRect().width===0")
        await sample_motion("document.querySelector('.burger').click()")
        await moved_together(360)
        assert await fits(theme + " button reopen") == 360
        edge = await evaluate(instance, "$('side').getBoundingClientRect().right")
        for count in (1, 2):
            await mouse("mousePressed", edge, count)
            await mouse("mouseReleased", edge, count)
        await settled()
        assert await fits(theme + " double-click reset") == minimum
        # Changing the reading through its digit boundaries keeps that width.
        for cpu in (0, 9, 10, 99, 100):
            assert await evaluate(instance, "renderHostCpu(%d); $('side').getBoundingClientRect().width" % cpu) == minimum
        # Collapsing and reloading must also repair a stale saved open width.
        await evaluate(instance, "lsSet('puppy.sidew','200'); setSideCollapsed(true,false); true")
        await instance.call("Page.reload", session=instance.page_session)
        await until(instance, "typeof navigation!=='undefined' && !!navigation.current && state.sessions.length>0")
        assert await evaluate(instance, "$('app').classList.contains('side-collapsed') && $('side').getBoundingClientRect().width===0")
        await mouse("mousePressed", 4)
        await mouse("mouseMoved", minimum - 10)
        await asyncio.sleep(.15)
        await sample_motion()
        await mouse("mouseReleased", minimum - 10)
        await moved_together(minimum)
        assert await fits(theme + " reopen from collapsed reload") == minimum

    # The minimum follows actual controls and font metrics, not today's count
    # or a guessed pixel width. Simulate another footer control and larger type.
    await evaluate(instance, """window.widthExtra=$('btn-settings').cloneNode(true);
        widthExtra.id='sidebar-width-fixture'; $('side').querySelector('.foot-row').insertBefore(widthExtra,$('host-cpu').parentNode);
        document.documentElement.style.setProperty('--fs-2xs','14px');
        window.dispatchEvent(new Event('resize')); true""")
    assert await fits("additional control and larger CPU font") > minimum + 26
    await evaluate(instance, "widthExtra.remove(); document.documentElement.style.removeProperty('--fs-2xs'); "
                             "window.dispatchEvent(new Event('resize')); true")
    assert await fits("restored controls and font") == minimum
    for width in (320, 390):
        await viewport(width, True)
        await evaluate(instance, "openDrawer(); true")
        await until(instance, "Math.abs($('side').getBoundingClientRect().left)<.1")
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
            assert await fits("%dpx phone in %s" % (width, theme)) >= minimum
        await evaluate(instance, "closeDrawer(); true")
    await viewport(1440)
    await evaluate(instance, """lsDel('puppy.sidew'); setSideCollapsed(false,false); applyTheme('dark'); syncBell();
        openSessionTab(0,1,findSessionMeta(0,1)); window.demoView=state.views['s:0:1'].activeView(); true""")
    await until(instance, "demoView.draftReady")
    await evaluate(instance, "delete window.sideFrames; true")
    print("PASS: sidebar slides left with its contents and fades through drag, release and reopening; "
          "footer fits every button and a 100% CPU reading after narrow saved widths, drag, reset, "
          "collapsed reload and reopen; measured controls/fonts, steady CPU digit changes and both themes "
          "on desktop and 320/390px phones", flush=True)


async def pane_resize_checks(instance):
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1,
        "mobile": False}, session=instance.page_session)
    await evaluate(instance, """openSearchTab(null, 'dashboard');
        splitTabIntoPane('search', workspacePaneForTab('s:0:1').id, 'right');
        openSessionTab(0, 2, state.sessions.find(s=>s.id===2));
        splitTabIntoPane('s:0:2', workspacePaneForTab('search').id, 'bottom'); true""")
    await until(instance, "state.views['s:0:2'].activeView().draftReady")
    await evaluate(instance, "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")

    async def mouse(kind, x, y):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "button": "left",
            "buttons": 0 if kind == "mouseReleased" else 1,
            "clickCount": 1}, session=instance.page_session)

    async def verify(active=False):
        await until(instance, "!document.querySelector('.pane-size-badge') && "
                    "sizeDivider.classList.contains('active') === %s" % json.dumps(active))

    dimensions = "[...document.querySelectorAll('.workspace-pane')].map(p=>{const r=p.getBoundingClientRect(); return [r.width,r.height]})"

    try:
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
            for axis in ("row", "column"):
                point = await evaluate(instance, """(() => {
                    window.sizeDivider=document.querySelector('.workspace-split.%s > .splitter');
                    const r=sizeDivider.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2};
                })()""" % axis)
                x, y = point["x"], point["y"]
                await mouse("mousePressed", x, y)
                await verify(True)
                before = await evaluate(instance, dimensions)
                x += 45 if axis == "row" else 0
                y += 45 if axis == "column" else 0
                await mouse("mouseMoved", x, y)
                await verify(True)
                after = await evaluate(instance, dimensions)
                assert before != after, (axis, before, after)
                await mouse("mouseReleased", x, y)
                await verify()
                # Cancellation, capture loss and leaving the window all clean up.
                for event in ("pointercancel", "lostpointercapture", "blur"):
                    await mouse("mousePressed", x, y)
                    await verify(True)
                    await evaluate(instance, """%s.dispatchEvent(new Event(%s)); true""" %
                                   ("window" if event == "blur" else "sizeDivider", json.dumps(event)))
                    await verify()
                    await mouse("mouseReleased", x, y)
                await evaluate(instance, "sizeDivider.dispatchEvent(new KeyboardEvent('keydown',{key:%s})); true" %
                               json.dumps("ArrowLeft" if axis == "row" else "ArrowUp"))
                await verify()
                await evaluate(instance, "sizeDivider.dispatchEvent(new MouseEvent('dblclick')); true")
                await verify()
        await evaluate(instance, "sizeDivider.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp'})); closeTab('s:0:2'); true")
        await verify()
    finally:
        await evaluate(instance, "closeTab('s:0:2'); closeTab('search'); applyTheme('dark'); delete window.sizeDivider; true")
    print("PASS: nested horizontal/vertical resizing without size badges in both themes; release, cancellation, capture loss, blur, keyboard, reset and rebuild cleanup", flush=True)


async def reading_place_checks(instance):
    """Scroll position memory across tabs, with real layout and display:none:
    an idle conversation left mid-transcript comes back to the same message at
    the same height, whatever width the box has meanwhile; a running turn, or
    one that ran while the tab was away, shows its newest message; Main and a
    task tab keep their places independently; closing another tab or
    re-selecting this one moves nothing; Back restores the place too."""
    metrics = lambda width: instance.call("Emulation.setDeviceMetricsOverride", {
        "width": width, "height": 420, "deviceScaleFactor": 1, "mobile": False},
        session=instance.page_session)
    await metrics(1440)
    await evaluate(instance, "activateTab('s:0:1'); state.views['s:0:1'].select(1); window.placeView=state.views['s:0:1'].activeView(); true")
    await until(instance, "placeView.scroll.scrollHeight - placeView.scroll.clientHeight > 200")
    at = "placeView.scroll.scrollTop"
    tail = "placeView.scroll.scrollTop === placeView.scroll.scrollHeight - placeView.scroll.clientHeight"
    anchored = """(() => { const edge = placeView.scroll.getBoundingClientRect().top;
        const node = placeView.findEventNode(Number(placeAnchor.seq));
        return node.dataset.seq === placeAnchor.seq &&
            Math.abs(node.getBoundingClientRect().top - edge - placeAnchor.offset) < 1; })()"""
    spot = await evaluate(instance, """(() => {
        const box = placeView.scroll;
        box.scrollTop = Math.round((box.scrollHeight - box.clientHeight) / 2);
        const edge = box.getBoundingClientRect().top;
        const node = [...placeView.inner.children].find(n => n.dataset.seq && n.getBoundingClientRect().bottom > edge);
        window.placeAnchor = {seq: node.dataset.seq, offset: node.getBoundingClientRect().top - edge};
        return box.scrollTop; })()""")
    assert spot > 50, spot
    await evaluate(instance, "openSettingsTab(); true")
    assert await evaluate(instance, "placeView.scroll.clientHeight === 0 && !placeView.onScreen && placeView.place.seq === Number(placeAnchor.seq)")
    await evaluate(instance, "activateTab('s:0:1'); true")
    assert await evaluate(instance, at) == spot, "an idle conversation comes back to the reader's place"
    assert await evaluate(instance, anchored)
    await evaluate(instance, "closeTab('settings'); true")
    assert await evaluate(instance, at) == spot, "closing another tab moves nothing"
    await evaluate(instance, "activateTab('s:0:1'); true")
    assert await evaluate(instance, at) == spot, "re-selecting the tab moves nothing"
    # Main and a task tab keep their places independently.
    shown = await evaluate(instance, """(() => { const w = state.views['s:0:1']; window.placeTask = w.tasks()[0].id;
        w.openTask(placeTask); const task = w.activeView();
        return task !== placeView && task.scroll.clientHeight > 0 && task.onScreen && placeView.scroll.clientHeight === 0; })()""")
    assert shown
    await evaluate(instance, "state.views['s:0:1'].select(1); true")
    assert await evaluate(instance, at) == spot, "Main comes back to its place from a task tab"
    # The anchor, not the pixel: the box is a different width when the tab returns.
    await evaluate(instance, "openSettingsTab(); true")
    await metrics(900)
    await evaluate(instance, "activateTab('s:0:1'); true")
    assert await evaluate(instance, anchored), "the same message stands at the same height after a resize"
    await metrics(1440)
    # A running turn shows its newest message; so does one that ran while the tab was away.
    await evaluate(instance, "placeView.scroll.scrollTop = %d; placeView.status = 'running'; openSettingsTab(); activateTab('s:0:1'); placeView.status = 'idle'; true" % spot)
    assert await evaluate(instance, tail), "a running turn lands on the tail"
    await evaluate(instance, """placeView.scroll.scrollTop = %d; window.placeNewest = placeView.newestSeq; openSettingsTab();
        placeView.handle({type:'event', event:{seq: placeNewest + 1, kind:'info', ts: Date.now() / 1000,
            data:{subtype:'note', text:'A note that arrived while the tab was away'}}});
        activateTab('s:0:1'); true""" % spot)
    assert await evaluate(instance, tail), "newer messages than the place knew of land on the tail"
    # The note was never persisted: the node's own transcript takes the view
    # back, recorded as the Jump to latest control records it, so history's
    # current destination is the one being read from.
    await evaluate(instance, "placeView.returnToTail(); true")
    await until(instance, "!placeView._returning && placeView.newestSeq === placeNewest && !navigation.pending && !navigation.scheduled")
    # History restores the place as well.
    await evaluate(instance, "placeView.scroll.scrollTop = %d; navigationRemember(); openSettingsTab(); true" % spot)
    await until(instance, "!navigation.pending && !navigation.scheduled")
    await evaluate(instance, "history.go(-1); true")
    await until(instance, "state.active === 's:0:1' && !navigation.pending && !navigation.scheduled")
    assert await evaluate(instance, at) == spot, "Back restores the reading position"
    await evaluate(instance, "closeTab('settings'); delete window.placeView; delete window.placeAnchor; delete window.placeTask; delete window.placeNewest; true")
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
        session=instance.page_session)
    print("PASS: reading place kept across tab switches for idle conversations, anchored through a resize, independent for Main and tasks, unmoved by closing another tab or re-selecting, tail for running turns and newer messages, restored by Back", flush=True)


async def task_strip_verbs_checks(instance):
    """The strip's two verbs for the selected task, Review and the bin, on
    the console's own icon-button face: absent with Main selected; both
    greyed with a running task selected; both live once the node reports
    that task stopped, standing between the Tasks button and + on the
    strip's 26px box with their glyphs centred in it and named for the
    task; the bin taking the error tone under a real hover while Review
    takes the ordinary one; a real click on Review opening the review sheet
    for that task and Cancel closing it with the focus back on the button;
    a real click on the bin opening the Remove task confirm named for that
    task with Cancel holding the first focus, Cancel leaving the task and
    the bin in place with the focus back on the bin; both verbs going grey
    the moment the node reports the task working, the bin keeping its place
    at the console's disabled look and taking no tone under the pointer."""
    workspace = "state.views['s:0:1']"
    hidden = lambda button: workspace + "." + button + ".classList.contains('hidden')"
    review_hidden, bin_hidden = hidden("reviewButton"), hidden("removeButton")
    review_greyed, bin_greyed = workspace + ".reviewButton.disabled", workspace + ".removeButton.disabled"
    tid = next(s["id"] for s in db.list_sessions() if s["name"] == "Card spacing")
    hub = runner.hub(tid)
    record = session_tasks.record(tid)

    async def click(x, y):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y,
                                "button": "left", "clickCount": 1}, session=instance.page_session)

    async def hover(x, y):
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y},
                            session=instance.page_session)

    await evaluate(instance, "activateTab('s:0:1'); %s.select(1); true" % workspace)
    assert await evaluate(instance, review_hidden + " && " + bin_hidden), "Main offers neither verb"
    await evaluate(instance, "%s.openTask(%d); true" % (workspace, tid))
    await until(instance, "%s.selected === %d" % (workspace, tid))
    assert await evaluate(instance, "!%s && %s && !%s && %s" % (review_hidden, review_greyed, bin_hidden, bin_greyed)), \
        "a running task: Review greyed like the menu's row, the bin greyed in its place"
    try:
        hub.status = "idle"
        db.touch_session(tid, status="idle")
        session_tasks._save(tid, dict(record, outcome="ok", completed_at=time.time()))
        runner.broadcast_sessions()
        await until(instance, "!%s && !%s && !%s && !%s" % (review_hidden, review_greyed, bin_hidden, bin_greyed))
        row = await evaluate(instance, """(() => {
            const wrap = document.querySelector('.task-tab-actions');
            const buttons = [...wrap.children];
            const boxes = buttons.map(node => node.getBoundingClientRect());
            const mid = box => box.top + box.height / 2;
            const centre = box => [box.left + box.width / 2, mid(box)];
            /* every glyph's ink box stands on its button's centre */
            const centred = buttons.every(node => {
                const [bx, by] = centre(node.getBoundingClientRect());
                const [gx, gy] = centre(node.querySelector('svg').getBoundingClientRect());
                return Math.abs(bx - gx) < 1 && Math.abs(by - gy) < 1; });
            return {order: buttons.map(node => node.className.split(' ').find(cls => cls.startsWith('task-'))),
                    face: buttons.every(node => node.classList.contains('icon-btn') && node.type === 'button'),
                    left: boxes.every((box, i) => !i || boxes[i - 1].right <= box.left),
                    boxes: boxes.map(box => [Math.round(box.width), Math.round(box.height)]),
                    level: boxes.every(box => Math.abs(mid(box) - mid(boxes[0])) < 1),
                    centred,
                    labels: buttons.slice(1, 3).map(node => node.getAttribute('aria-label')),
                    review: centre(boxes[1]), bin: centre(boxes[2]),
                    away: [boxes[0].left - 40, mid(boxes[0])]}; })()""")
        assert row["order"] == ["task-overview-button", "task-review-button", "task-remove-button", "task-add-button"], row
        assert row["face"] and row["left"] and row["level"] and row["centred"], row
        assert row["boxes"] == [[26, 26]] * 4, row
        assert row["labels"] == ["Review Card spacing", "Remove Card spacing"], row
        # the tones under the pointer: the console's error tone on the bin,
        # the ordinary hover on Review - read against the tokens themselves.
        # Pipe-driven headless Chromium reports hover:none, so the desktop
        # media branch is switched on while its real :hover rules are read.
        tones = "(() => { const probe = document.createElement('span'); document.body.appendChild(probe);" \
                " probe.style.color = 'var(--err)'; const err = getComputedStyle(probe).color;" \
                " probe.style.color = 'var(--txt)'; const txt = getComputedStyle(probe).color; probe.remove();" \
                " const bin = getComputedStyle(%s.removeButton);" \
                " return {err, txt, review: getComputedStyle(%s.reviewButton).color," \
                " bin: bin.color, opacity: bin.opacity}; })()" % (workspace, workspace)
        hover_rules_on = """window.verbHoverRules=[...document.styleSheets].flatMap(s=>[...s.cssRules])
            .filter(r=>r.media && r.conditionText==='(hover: hover)');
            verbHoverRules.forEach(r=>r.media.mediaText='all'); true"""
        hover_rules_off = "verbHoverRules.forEach(r=>r.media.mediaText='(hover: hover)'); delete window.verbHoverRules; true"
        await evaluate(instance, hover_rules_on)
        try:
            await hover(*row["bin"])
            await until(instance, "(t => t.bin === t.err && t.review !== t.err && t.opacity === '1')(%s)" % tones)
            await hover(*row["review"])
            await until(instance, "(t => t.review === t.txt && t.bin !== t.err)(%s)" % tones)
            await hover(*row["away"])
        finally:
            await evaluate(instance, hover_rules_off)
        # Review by a real click: the sheet for that task, closed by Cancel
        await click(*row["review"])
        await until(instance, "!!document.querySelector('.task-review-modal')")
        await until(instance, "document.querySelector('.task-review-modal .form-error:not(.hidden)') !== null || "
                              "document.querySelector('.task-review-modal #tr-files').textContent !== 'Loading changes…'")
        sheet = await evaluate(instance, """(() => {
            const m = document.querySelector('.task-review-modal');
            const facts = [...m.querySelectorAll('.ws-fact')].map(row => [row.querySelector('.field-lbl').textContent,
                row.querySelector('.wsf-v').textContent]);
            return {facts: facts.slice(0, 2), top: modalStack[modalStack.length - 1].m === m}; })()""")
        assert sheet["facts"] == [["Task", "Card spacing"], ["State", "Review"]] and sheet["top"], sheet
        await evaluate(instance, "document.querySelector('#tr-close').click(); true")
        await until(instance, "!document.querySelector('.task-review-modal')")
        assert await evaluate(instance, "document.activeElement === %s.reviewButton" % workspace), \
            "Cancel hands the focus back to Review"
        # the bin by a real click: the confirm named for that task
        await click(*row["bin"])
        await until(instance, "!!document.querySelector('.remove-task-modal')")
        confirm = await evaluate(instance, """({subject: document.querySelector('.remove-task-modal .modal-subject').textContent,
            fold: document.querySelector('#rt-fold').checked,
            focus: document.activeElement === document.querySelector('#rt-no')})""")
        assert confirm == {"subject": "Card spacing", "fold": True, "focus": True}, confirm
        await evaluate(instance, "document.querySelector('#rt-no').click(); true")
        await until(instance, "!document.querySelector('.remove-task-modal')")
        assert await evaluate(instance, "%s.tasks().some(s => s.id === %d) && !%s && !%s && document.activeElement === %s.removeButton"
                              % (workspace, tid, bin_hidden, review_greyed, workspace)), \
            "Cancel keeps the task, both verbs and the bin's focus"
        hub.status = "running"
        db.touch_session(tid, status="running")
        session_tasks._save(tid, record)
        runner.broadcast_sessions()
        await until(instance, "%s && %s && !%s && !%s" % (bin_greyed, review_greyed, review_hidden, bin_hidden))
        # the greyed bin keeps its place on the strip at the console's
        # disabled look, and a real hover over it lands on the strip beneath
        # (pointer-events off) instead of painting the error tone
        greyed = await evaluate(instance, """(() => {
            const wrap = document.querySelector('.task-tab-actions');
            const boxes = [...wrap.children].map(node => node.getBoundingClientRect());
            const centre = box => [box.left + box.width / 2, box.top + box.height / 2];
            return {review: centre(boxes[1]), bin: centre(boxes[2]),
                    boxes: boxes.map(box => [Math.round(box.width), Math.round(box.height)])}; })()""")
        assert greyed["bin"] == row["bin"] and greyed["review"] == row["review"], (greyed, row)
        assert greyed["boxes"] == [[26, 26]] * 4, greyed
        await evaluate(instance, hover_rules_on)
        try:
            await hover(*row["bin"])
            await until(instance, "document.querySelector('.task-tab-actions:hover') !== null")
            assert await evaluate(instance, "(t => t.bin !== t.err && t.opacity === '0.4')(%s)" % tones), \
                "a greyed bin takes no tone under the pointer"
            await hover(*row["away"])
        finally:
            await evaluate(instance, hover_rules_off)
    finally:
        hub.status = "running"
        db.touch_session(tid, status="running")
        session_tasks._save(tid, record)
        runner.broadcast_sessions()
        await evaluate(instance, "%s.select(1); true" % workspace)
    print("PASS: the task strip's Review and bin stand between Tasks and + for the selected task only, both greyed while it works with the bin keeping its place and taking no tone, glyphs centred on the strip's box, the bin red under the pointer, real clicks opening the review sheet and the named Remove task confirm, Cancel keeping everything", flush=True)


async def task_tab_spacing_checks(instance, explore=False):
    """A task tab's items stand an equal distance apart, measured on their ink
    and not on their boxes. The tab is screenshotted at twice the pixels, and
    in the page every item's own pixels - the dot or spinner, the name, the
    apply mark, the state words, the close cross - are found by what differs
    from the tab's face on the same row, so the empty room inside an item (the
    cross's 18px button around 6.5px of cross, the mark's margin inside its 12
    box, a name's room after its ellipsis) counts as the gap it looks like.
    Checked on a desktop and a phone in both themes, for a short name and one
    cut by its ellipsis, with the apply mark, without it, and in the finished
    state: every gap within two and a half pixels of the others (the letters'
    own side room is about a pixel, the old spread was six) and all of them tighter
    than the eleven pixels the shortest used to be, the cross as far from the
    tab's right edge as the dot is from its left, a cut name handing the room
    it did not need back to the tab. The state's animated dots keep all three
    in layout, so the tab never changes width, and the third hangs a dot into
    the gap before the cross: that gap is the equal one while two dots show,
    a dot wider while one does and a dot narrower while all three do; a strip
    first drawn while its workspace was hidden is fitted when it is shown.
    The worker is held still so the demo copies are never touched."""
    workspace = "state.views['s:0:1']"
    tid = next(s["id"] for s in db.list_sessions() if s["name"] == "Card spacing")
    other = next(s["id"] for s in db.list_sessions() if s["name"] == "Phone navigation")
    hub = runner.hub(tid)
    record = session_tasks.record(tid)
    armed = {"format": 1, "armed_at": time.time(), "rounds": 0, "resolving": False}
    SHORT, LONG = "Fix lint", "Polish Android App Alignment and UI"
    FIRST = ".prompt-status-label::after{animation:none!important;clip-path:inset(0 66.6667% 0 0)!important}"
    MIDDLE = ".prompt-status-label::after{animation:none!important;clip-path:inset(0 33.3333% 0 0)!important}"
    FULL = ".prompt-status-label::after{animation:none!important;clip-path:none!important}"
    await evaluate(instance, """(() => {
        // transitions off, the strip's edge fade off (it tints a tab at the strip's end)
        const style = document.createElement('style'); style.id = 'tabInkFreeze';
        style.textContent = '.task-tab,.task-tab *{transition:none!important}' +
            '.tab-scroll,.tabs,.task-tabbar{-webkit-mask-image:none!important;mask-image:none!important}';
        document.head.appendChild(style);
        const dots = document.createElement('style'); dots.id = 'tabInkDots'; document.head.appendChild(dots);
        window.tabScan = async (data, spec) => {
            // the image is a pixel-aligned crop: k device pixels to a CSS pixel, the tab
            // standing (ox, oy) CSS pixels inside it
            const img = new Image(); img.src = 'data:image/png;base64,' + data; await img.decode();
            const canvas = document.createElement('canvas'); canvas.width = img.width; canvas.height = img.height;
            const ctx = canvas.getContext('2d', {willReadFrequently: true}); ctx.drawImage(img, 0, 0);
            const k = spec.k, ox = spec.ox, width = img.width;
            const px = ctx.getImageData(0, 0, img.width, img.height).data;
            const y0 = Math.floor((spec.oy + spec.rows[0]) * k), y1 = Math.ceil((spec.oy + spec.rows[1]) * k);
            const ref = Math.round((ox + spec.ref) * k);
            const ink = x => {
                for (let y = y0; y < y1; y++) {
                    const i = (y * width + x) * 4, j = (y * width + ref) * 4;
                    if (Math.abs(px[i] - px[j]) + Math.abs(px[i + 1] - px[j + 1]) + Math.abs(px[i + 2] - px[j + 2]) > spec.threshold)
                        return true;
                }
                return false;
            };
            // runs of inked columns, left to right; the items are told apart by the widest
            // gaps between them - a letter space is narrower than the gap between two items
            const runs = [];
            let start = null;
            for (let x = Math.floor((ox + spec.span[0]) * k); x < Math.ceil((ox + spec.span[1]) * k); x++) {
                if (ink(x)) { if (start === null) start = x; }
                else if (start !== null) { runs.push([start / k - ox, x / k - ox]); start = null; }
            }
            if (start !== null) runs.push([start / k - ox, Math.ceil((ox + spec.span[1]) * k) / k - ox]);
            const gaps = runs.slice(1).map((run, i) => [run[0] - runs[i][1], i]);
            const cuts = gaps.sort((a, b) => b[0] - a[0]).slice(0, spec.count - 1).map(gap => gap[1]).sort((a, b) => a - b);
            const clusters = [];
            let from = 0;
            for (const cut of [...cuts, runs.length - 1]) {
                clusters.push(from > cut || !runs.length ? [null, null] : [runs[from][0], runs[cut][1]]);
                from = cut + 1;
            }
            return clusters;
        };
        return true;
    })()""")

    async def dots(css):
        await evaluate(instance, "document.getElementById('tabInkDots').textContent = %s; true" % json.dumps(css))

    async def measure(label):
        """Every item's ink extent, relative to the tab's left edge."""
        await evaluate(instance, """document.querySelector('.task-tab[data-sid="%d"]')
            .scrollIntoView({inline: 'center', block: 'nearest'}); true""" % tid)
        await asyncio.sleep(.2)
        box = await evaluate(instance, """(() => {
            const tab = document.querySelector('.task-tab[data-sid="%d"]');
            const t = tab.getBoundingClientRect(), title = tab.querySelector('.t-title');
            const items = [...tab.children].map(node => {
                const r = node.getBoundingClientRect();
                return {name: node.className.split(' ')[0], left: r.left - t.left, right: r.right - t.left};
            });
            // a pixel-aligned crop with room around the tab, so a fractional width
            // or position never stretches or shifts what is read from it
            const clip = {x: Math.floor(t.x) - 2, y: Math.floor(t.y) - 2,
                          width: Math.ceil(t.width) + 4, height: Math.ceil(t.height) + 4, scale: 1};
            return {x: t.x, y: t.y, width: t.width, height: t.height, items, clip,
                    ox: t.x - clip.x, oy: t.y - clip.y, k: window.devicePixelRatio,
                    cut: title.scrollWidth > Math.ceil(title.getBoundingClientRect().width)};
        })()""" % tid)
        shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": box["clip"]},
                                   session=instance.page_session)
        spec = {"k": box["k"], "ox": box["ox"], "oy": box["oy"], "rows": [9, box["height"] - 3], "ref": 4,
                "threshold": 48, "span": [2, box["width"] - 2], "count": len(box["items"])}
        ink = await evaluate(instance, "tabScan(%s, %s)" % (json.dumps(shot["data"]), json.dumps(spec)))
        rows = [(item["name"], first, last) for item, (first, last) in zip(box["items"], ink)]
        assert all(first is not None for _name, first, _last in rows), (label, rows)
        gaps = [round(rows[i + 1][1] - rows[i][2], 2) for i in range(len(rows) - 1)]
        edges = [round(rows[0][1], 2), round(box["width"] - rows[-1][2], 2)]
        row = {"label": label, "width": round(box["width"], 2), "cut": box["cut"],
               "names": [name for name, _first, _last in rows], "ink": rows, "gaps": gaps, "edges": edges}
        if explore:
            print(label, "| width", row["width"], "| cut", row["cut"], "| edges", edges, "| gaps", gaps,
                  "|", " ".join("{}[{:.1f}..{:.1f}]".format(n, a, b) for n, a, b in rows),
                  "| boxes", " ".join("{}[{:.1f}..{:.1f}]".format(i["name"], i["left"], i["right"]) for i in box["items"]), flush=True)
        return row

    def check(row, cut):
        gaps, edges, label = row["gaps"], row["edges"], row["label"]
        assert row["names"][0] == "t-dot" and row["names"][-1] == "t-close", row
        assert max(gaps) - min(gaps) <= 2.5, ("the gaps are not equal", label, gaps)
        assert 6.5 <= min(gaps) and max(gaps) <= 10.0, ("the gaps are not the tighter 8-9px", label, gaps)
        assert abs(edges[0] - edges[1]) <= 1.5 and all(9 <= edge <= 12 for edge in edges), \
            ("the cross is not as far from the right edge as the dot is from the left", label, edges)
        assert row["cut"] == cut, ("the name should%s be cut" % ("" if cut else " not"), label)
        if cut:
            assert row["width"] < 199, ("a cut name should hand its spare room back to the tab", label, row["width"])

    async def put(name, armed_on, review):
        db.touch_session(tid, name=name)
        if armed_on:
            session_tasks._save_auto(tid, dict(armed, rounds=0, resolving=False))
        else:
            db.meta_del(session_tasks.AUTO_PREFIX + str(tid))
        if review:
            hub.status = "idle"
            db.touch_session(tid, status="idle")
            session_tasks._save(tid, dict(record, outcome="ok", completed_at=time.time(), result_seq=5))
        else:
            hub.status = "running"
            db.touch_session(tid, status="running")
            session_tasks._save(tid, dict(record))
        runner.broadcast_sessions()
        await until(instance, "document.querySelector('.task-tab[data-sid=\"%d\"] .t-title')?.textContent === %s"
                    % (tid, json.dumps(name)))
        await until(instance, "!!document.querySelector('.task-tab[data-sid=\"%d\"] .t-state')" % tid)
        await asyncio.sleep(.3)

    async def open_tabs(theme):
        await evaluate(instance, "applyTheme(%s); closeDrawer && closeDrawer(); activateTab('s:0:1'); "
                       "%s.openTask(%d); %s.openTask(%d); %s.select(%d); true"
                       % (json.dumps(theme), workspace, other, workspace, tid, workspace, tid))

    results = []
    with patch.object(session_tasks, "_auto_pass", AsyncMock()):
        try:
            await dots(MIDDLE)
            for width, height, mobile, scale in ((1440, 900, False, 2), (390, 844, True, 2)):
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile},
                    session=instance.page_session)
                for theme in ("dark", "light"):
                    await open_tabs(theme)
                    for name, cut in ((SHORT, False), (LONG, True)):
                        for armed_on, review in ((True, False), (False, False), (False, True)):
                            await put(name, armed_on, review)
                            state = "finished" if review else ("running+mark" if armed_on else "running")
                            row = await measure("{} {} {} {}".format(width, theme, "long" if cut else "short", state))
                            check(row, cut)
                            results.append(row)
            # the animated dots: the tab never changes width, and the gap before the
            # cross is wider by at most the dots that are not showing yet
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 2, "mobile": False}, session=instance.page_session)
            await open_tabs("dark")
            await put(LONG, True, False)
            middle = await measure("dots two")
            await dots(FIRST)
            first = await measure("dots one")
            await dots(FULL)
            full = await measure("dots three")
            await dots(MIDDLE)
            assert first["width"] == middle["width"] == full["width"], \
                ("the dots moved the cross", first["width"], middle["width"], full["width"])
            # a period is about 2.7px: one dot wider with one showing, one narrower with three
            assert 1.5 <= first["gaps"][-1] - middle["gaps"][-1] <= 4.5, (middle["gaps"], first["gaps"])
            assert 1.5 <= middle["gaps"][-1] - full["gaps"][-1] <= 4.5, (middle["gaps"], full["gaps"])
            # the spinner turns, so the dot's own edge moves by a half pixel between frames
            assert all(max(a, b, c) - min(a, b, c) <= 1.0 for a, b, c in
                       zip(first["gaps"][:-1], middle["gaps"][:-1], full["gaps"][:-1])), \
                ("the dots moved something besides the cross's gap", first["gaps"], middle["gaps"], full["gaps"])
            # a strip first drawn while its workspace was hidden is fitted when it is shown
            await put(SHORT, True, False)
            await evaluate(instance, "openSettingsTab(null); true")
            await until(instance, "getComputedStyle(%s.root).display === 'none'" % workspace)
            await put(LONG, True, False)
            hidden = await evaluate(instance, "document.querySelector('.task-tab[data-sid=\"%d\"] .t-title').style.width" % tid)
            assert hidden == "", ("a hidden strip has no layout to fit", hidden)
            await evaluate(instance, "closeTab('settings'); activateTab('s:0:1'); true")
            await until(instance, "document.querySelector('.task-tab[data-sid=\"%d\"] .t-title').style.width !== ''" % tid)
            shown = await measure("shown after hidden")
            check(shown, True)
        finally:
            db.meta_del(session_tasks.AUTO_PREFIX + str(tid))
            hub.status = "running"
            db.touch_session(tid, status="running", name="Card spacing")
            session_tasks._save(tid, dict(record))
            runner.broadcast_sessions()
            await evaluate(instance, "document.getElementById('tabInkFreeze')?.remove(); "
                           "document.getElementById('tabInkDots')?.remove(); delete window.tabScan; "
                           "closeTab('settings'); activateTab('s:0:1'); applyTheme('dark'); true")
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: a task tab's dot, name, apply mark, state and cross stand an equal 8-9px apart on their ink "
          "(the cross as far from the right edge as the dot from the left, a cut name handing its room back, "
          "the animated dots never moving the cross, a strip drawn while hidden fitted when shown) on a desktop "
          "and a phone in both themes", flush=True)
    return results


async def task_tools_checks(instance, capture=False):
    """Apply to Main when done in real layout, on a desktop and a phone in
    both themes: a task set to apply carries its drawn mark between its name
    and its state, level with the tab and in the accent; its state words
    follow the record (Resolving during a conflict round); the Tasks sheet
    names where it stands in the help voice; the task's menu offers the
    switch right under Refresh from Main, checked, and a real click turns it
    off over the node's own route, the mark leaving the tab; the New task
    dialog offers the choice off, inside the dialog without overflow; Main's
    "@" list names the tasks, All tasks and New task; and Settings' System
    prompt card carries all nine default tool policies. The
    worker is held still so the demo copies are never touched."""
    workspace = "state.views['s:0:1']"
    tid = next(s["id"] for s in db.list_sessions() if s["name"] == "Card spacing")
    other = next(s["id"] for s in db.list_sessions() if s["name"] == "Phone navigation")
    armed = {"format": 1, "armed_at": time.time(), "rounds": 0, "resolving": False}

    async def click(x, y):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y,
                                "button": "left", "clickCount": 1}, session=instance.page_session)

    async def shoot(name):
        if capture:
            shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                       session=instance.page_session)
            (BASE / "data" / ("task-tools-" + name + ".png")).write_bytes(base64.b64decode(shot["data"]))

    with patch.object(session_tasks, "_auto_pass", AsyncMock()):
        try:
            for width, height, mobile, scale in ((1440, 900, False, 1), (390, 844, True, 2)):
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile},
                    session=instance.page_session)
                for theme in ("dark", "light"):
                    where = "{} {}".format(width, theme)
                    session_tasks._save_auto(tid, dict(armed, rounds=0, resolving=False))
                    runner.broadcast_sessions()
                    await evaluate(instance, "applyTheme(%s); closeDrawer && closeDrawer(); activateTab('s:0:1'); "
                                   "%s.openTask(%d); %s.openTask(%d); %s.select(%d); true"
                                   % (json.dumps(theme), workspace, other, workspace, tid, workspace, tid))
                    await until(instance, "!!document.querySelector('.task-tab[data-sid=\"%d\"] .t-auto')" % tid)
                    tab = await evaluate(instance, """(() => {
                        const tab = document.querySelector('.task-tab[data-sid="%d"]');
                        const mark = tab.querySelector('.t-auto'), box = mark.getBoundingClientRect();
                        const title = tab.querySelector('.t-title').getBoundingClientRect();
                        const stateBox = tab.querySelector('.t-state').getBoundingClientRect();
                        const tabBox = tab.getBoundingClientRect();
                        const probe = document.createElement('span'); document.body.appendChild(probe);
                        probe.style.color = 'var(--acc)'; const acc = getComputedStyle(probe).color; probe.remove();
                        return {size: [box.width, box.height], svg: !!mark.querySelector('svg path'),
                                order: title.right <= box.left + .5 && box.right <= stateBox.left + .5,
                                level: Math.abs((box.top + box.bottom) / 2 - (tabBox.top + tabBox.bottom) / 2),
                                colour: getComputedStyle(mark).color === acc,
                                label: mark.getAttribute('aria-label'),
                                other: !!document.querySelector('.task-tab[data-sid="%d"] .t-auto'),
                                within: box.right <= tabBox.right && box.left >= tabBox.left}; })()""" % (tid, other))
                    assert tab["size"] == [12, 12] and tab["svg"] and tab["order"] and tab["colour"], (where, tab)
                    assert tab["level"] <= 1 and tab["within"] and not tab["other"], (where, tab)
                    assert tab["label"] == "Applies to Main when done", (where, tab)
                    # a conflict round: the tab says so, and so does the sheet
                    session_tasks._save_auto(tid, dict(armed, rounds=1, resolving=True))
                    runner.broadcast_sessions()
                    await until(instance, "document.querySelector('.task-tab[data-sid=\"%d\"] .t-state')"
                                          ".textContent.startsWith('Resolving')" % tid)
                    await evaluate(instance, "%s.openTaskOverview(); true" % workspace)
                    await until(instance, "!!document.querySelector('.task-overview-modal .task-card-auto')")
                    sheet = await evaluate(instance, """(() => {
                        const line = document.querySelector('.task-overview-modal .task-card-auto');
                        const card = line.closest('.session-task-card').getBoundingClientRect();
                        const box = line.getBoundingClientRect();
                        const probe = document.createElement('p'); probe.className = 'help';
                        document.body.appendChild(probe); const help = getComputedStyle(probe);
                        const voice = [help.fontSize, help.color]; probe.remove();
                        const own = getComputedStyle(line);
                        return {text: line.textContent, voice: own.fontSize === voice[0] && own.color === voice[1],
                                inside: box.left >= card.left && box.right <= card.right}; })()""")
                    assert sheet["text"] == "Applies to Main when done · resolving conflicts with Main, round 1 of 8", \
                        (where, sheet)
                    assert sheet["voice"] and sheet["inside"], (where, sheet)
                    await shoot("sheet-{}-{}".format(width, theme))
                    await evaluate(instance, "%s.closeTaskOverview(); true" % workspace)
                    # the sheet hands the focus back to its button as it goes
                    # and again once its closing motion ends; a menu opened
                    # before that would close on the move
                    await until(instance, "!document.querySelector('.task-overview-modal') && "
                                          "document.activeElement === %s.overviewButton" % workspace)
                    await evaluate(instance, "Promise.all(document.getAnimations().filter(a => a.effect && "
                                             "isFinite(a.effect.getComputedTiming().endTime))"
                                             ".map(a => a.finished.catch(() => {})))"
                                             ".then(() => new Promise(r => setTimeout(r, 400)))")
                    # the switch: under Refresh from Main, checked, off by a real
                    # click - the menu opened by a real press on the task's ⋮
                    dots = await evaluate(instance, """(() => {
                        const box = %s.taskViews.get(%d).root.querySelector('.menu-btn').getBoundingClientRect();
                        return [box.left + box.width / 2, box.top + box.height / 2]; })()""" % (workspace, tid))
                    await click(*dots)
                    await until(instance, "!!document.querySelector('.menu.dyn')")
                    row = await evaluate(instance, """(() => {
                        const menu = document.querySelector('.menu.dyn');
                        const rows = [...menu.children];
                        const row = rows.find(node => node.textContent === 'Apply to Main when done');
                        const refresh = rows.find(node => node.textContent === 'Refresh from Main');
                        const box = row.getBoundingClientRect(), outer = menu.getBoundingClientRect();
                        return {checked: row.getAttribute('aria-checked'),
                                after: rows.indexOf(row) === rows.indexOf(refresh) + 1,
                                inside: box.left >= outer.left && box.right <= outer.right,
                                at: [box.left + box.width / 2, box.top + box.height / 2]}; })()""")
                    assert row["checked"] == "true" and row["after"] and row["inside"], (where, row)
                    await shoot("menu-{}-{}".format(width, theme))
                    await click(*row["at"])
                    await until(instance, "!document.querySelector('.task-tab[data-sid=\"%d\"] .t-auto')" % tid)
                    assert session_tasks.auto_record(tid) is None, where
                    # the New task dialog's choice, off, inside the dialog
                    await evaluate(instance, "modalNewTask(%s); true" % workspace)
                    await until(instance, "!!document.querySelector('.new-task-modal #nt-auto-wrap:not(.hidden)')")
                    dialog = await evaluate(instance, """(() => {
                        const m = document.querySelector('.new-task-modal');
                        const wrap = m.querySelector('#nt-auto-wrap'), box = wrap.getBoundingClientRect();
                        const frame = m.getBoundingClientRect();
                        const perms = m.querySelector('#nt-perm').closest('.field-row').getBoundingClientRect();
                        return {checked: m.querySelector('#nt-auto').checked,
                                inside: box.left >= frame.left && box.right <= frame.right,
                                below: box.top >= perms.bottom,
                                overflow: m.scrollWidth > m.clientWidth + 1,
                                note: m.querySelector('#nt-auto-note').textContent}; })()""")
                    assert dialog["checked"] is False and dialog["inside"] and dialog["below"], (where, dialog)
                    assert not dialog["overflow"] and "closes it" in dialog["note"], (where, dialog)
                    await shoot("new-task-{}-{}".format(width, theme))
                    await evaluate(instance, "document.querySelector('#nt-cancel').click(); true")
                    await until(instance, "!document.querySelector('.new-task-modal')")
            # Main's "@" list: its tasks, all of them, and a new one
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
                session=instance.page_session)
            await evaluate(instance, "applyTheme('dark'); %s.select(1); true" % workspace)
            await evaluate(instance, "demoView.composer.ta.value = ''; demoView.composer.ta.focus(); true")
            await type_text(instance, "Wait for @")
            await until(instance, "!!demoView.composer.mention")
            labels = await evaluate(instance, "demoView.composer.mention.items.map(item => item.label)")
            for label in ("Task Card spacing", "Task Phone navigation", "All tasks", "New task"):
                assert label in labels, labels
            await shoot("mentions-1440-dark")
            await evaluate(instance, "demoView.composer.hideMention(); demoView.composer.set(''); true")
            # All nine tool policies, in the same order on desktop and phone.
            await evaluate(instance, "openSettingsTab(); true")
            await until(instance, "!!document.querySelector('.system-prompt-files:not(.hidden) textarea')")
            defaults = [config.DEFAULT_ENGINES_SYSTEM_PROMPT, config.DEFAULT_SESSION_SYSTEM_PROMPT,
                        config.DEFAULT_TASKS_SYSTEM_PROMPT, config.DEFAULT_SPAWN_SYSTEM_PROMPT,
                        config.DEFAULT_BROWSER_SYSTEM_PROMPT, config.DEFAULT_TERMINAL_SYSTEM_PROMPT,
                        config.DEFAULT_VNC_SYSTEM_PROMPT, config.DEFAULT_PREVIEW_SYSTEM_PROMPT,
                        config.DEFAULT_FILES_SYSTEM_PROMPT]
            for width, height, mobile, scale in ((1440, 900, False, 1), (390, 844, True, 2)):
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile},
                    session=instance.page_session)
                for theme in ("dark", "light"):
                    await evaluate(instance, "applyTheme(%s); closeDrawer(); true" % json.dumps(theme))
                    policies = await evaluate(instance, """(() => {
                        const card = document.querySelector('.system-prompt-card');
                        const sections = card.querySelectorAll('.system-prompt-section:not(.hidden)');
                        return Array.from(sections).slice(2).map(section => {
                            const field = section.querySelector('textarea');
                            const reset = section.querySelector('.system-prompt-reset');
                            return {head: section.querySelector('h3').textContent, text: field.value,
                                fits: section.scrollWidth <= section.clientWidth + 1 &&
                                    field.offsetWidth > 0 && reset.offsetWidth > 0 && reset.disabled};
                        }); })()""")
                    assert [row["head"] for row in policies] == [name + " guidance" for name in (
                        "Engines", "Session", "Task", "Spawned agent", "Browser", "Terminal",
                        "Remote screen", "Preview", "Shared file")], policies
                    assert [row["text"] for row in policies] == defaults
                    assert all(row["fits"] for row in policies), (width, theme, policies)
                    await evaluate(instance, "document.querySelector('.system-prompt-engines').scrollIntoView(); true")
                    await shoot("settings-{}-{}".format(width, theme))
            await evaluate(instance, "closeTab('settings'); true")
        finally:
            db.meta_apply(delete_keys=(session_tasks.AUTO_PREFIX + str(tid),))
            runner.broadcast_sessions()
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
                session=instance.page_session)
            await evaluate(instance, "applyTheme('dark'); activateTab('s:0:1'); %s.select(1); true" % workspace)
    print("PASS: Apply to Main when done in real layout on a desktop and a phone in both themes: the tab's mark, "
          "its Resolving state and the sheet's line, the menu's switch turned off by a real click, the New task "
          "dialog's choice, Main's task mentions and Settings' nine tool policies", flush=True)


async def task_from_commit_checks(instance, capture=False):
    """A task started beside a turn working in Main's project while Main
    holds uncommitted changes, in real layout on a desktop and a phone in
    both themes: a real press on Start task brings the node's refusal and,
    over the New task dialog, the offer naming the changes, the branch and
    the commit, focus on Cancel and the action a plain primary on one line;
    Cancel leaves the refusal on the form, Escape takes the offer away
    alone, and Start from last commit starts the task from that commit over
    the node's own route - Main's files untouched, the copy without them and
    the task's conversation saying so in the warn tone."""
    project = ROOT / "from-commit-example"
    project.mkdir()
    session_tasks._git(project, "init", "--quiet", "--initial-branch=main")
    (project / "example.txt").write_text("Original example\n")
    session_tasks._git(project, "add", "-A")
    session_tasks._git(project, "commit", "-qm", "Example baseline")
    head = session_tasks._git(project, "log", "-1", "--format=%h").decode().strip()
    parent = db.create_session("Commit example", "codex", str(project), "", "", "", "workspace-write")
    peer = db.create_session("Working beside", "codex", str(project), "", "", "", "workspace-write")
    runner.hub(peer).status = "running"
    (project / "example.txt").write_text("Main's work in progress\n")
    (project / "draft.txt").write_text("Draft\n")
    runner.broadcast_sessions()
    workspace = "state.views['s:0:%d']" % parent
    created = []
    offer = "[...document.querySelectorAll('.modal')].find(m=>m.querySelector('#mc-yes'))"
    refusal = ("Main or another session is using this project and it has uncommitted changes; "
               "try again when it is idle, or once they are committed")

    def start(hub, prompt):
        hub.status = "running"
        hub._active_prompt_text = prompt
        db.add_event(hub.id, "user", {"text": prompt})
        created.append(hub.id)

    def inspect(cwd, listing=False):
        mine = os.path.commonpath([str(project), str(cwd)]) == str(project)
        return REAL_GIT_INSPECT(cwd, listing=listing) if mine else demo_git(cwd, listing)

    async def click(selector):
        # a phone's dialog scrolls; hit testing may lag the scroll a frame
        await until(instance, "!!(%s)" % selector)
        await evaluate(instance, "(%s).scrollIntoView({block:'nearest'}); true" % selector)
        await until(instance, """(() => {const n=%s; if(!n) return false; const r=n.getBoundingClientRect();
            return r.width>0 && n.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));})()""" % selector)
        point = await evaluate(instance, """(() => {const r=(%s).getBoundingClientRect();
            return {x:r.x+r.width/2, y:r.y+r.height/2};})()""" % selector)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    async def key(name, code):
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": name, "code": name,
                                "windowsVirtualKeyCode": code}, session=instance.page_session)

    async def ask():
        await click("document.querySelector('.new-task-modal #nt-start')")
        await until(instance, "!!(%s) && !document.querySelector('.new-task-modal')?.getAttribute('aria-busy')"
                              "?.includes('true')" % offer)

    try:
        with patch.object(runner.SessionHub, "_start_turn", start), \
                patch.object(session_git, "inspect", inspect):
            stack = [patch.object(driver, "refresh_model_options", new=AsyncMock()) for driver in all_drivers()]
            for item in stack:
                item.start()
            try:
                await until(instance, "!!findSessionMeta(0,%d)" % parent)
                for width, height, mobile, scale in ((1440, 900, False, 1), (390, 844, True, 2)):
                    await instance.call("Emulation.setDeviceMetricsOverride", {
                        "width": width, "height": height, "deviceScaleFactor": scale, "mobile": mobile},
                        session=instance.page_session)
                    for theme in ("dark", "light"):
                        where = "{} {}".format(width, theme)
                        before = len(created)
                        await evaluate(instance, "applyTheme(%s); closeDrawer && closeDrawer(); "
                                       "openSessionTab(0,%d,findSessionMeta(0,%d)); modalNewTask(%s); true"
                                       % (json.dumps(theme), parent, parent, workspace))
                        await until(instance, "!!document.querySelector('.new-task-modal #nt-start:not([disabled])')")
                        await evaluate(instance, "document.querySelector('#nt-prompt').focus(); true")
                        await instance.call("Input.insertText", {"text": "Tidy the example at " + where},
                                            session=instance.page_session)
                        await ask()
                        seen = await evaluate(instance, """(() => {
                            const m = %s, frame = m.getBoundingClientRect();
                            const yes = m.querySelector('#mc-yes'), no = m.querySelector('#mc-no');
                            const a = yes.getBoundingClientRect(), b = no.getBoundingClientRect();
                            const dialogs = [...document.querySelectorAll('.modal')];
                            return {title: m.querySelector('h2').textContent,
                                    subject: m.querySelector('.modal-subject').textContent,
                                    copy: [...m.querySelectorAll('.modal-copy:not(.modal-subject)')].map(p => p.textContent),
                                    top: dialogs.at(-1) === m, behind: !!document.querySelector('.new-task-modal'),
                                    focus: document.activeElement === no,
                                    order: b.right <= a.left, primary: yes.classList.contains('btn-pri') &&
                                        !yes.classList.contains('btn-danger'),
                                    label: yes.textContent, oneLine: Math.abs(a.height - b.height) < .5,
                                    inside: frame.left >= 0 && frame.right <= innerWidth && frame.top >= 0 &&
                                        frame.bottom <= innerHeight && a.right <= frame.right && b.left >= frame.left,
                                    overflow: m.scrollWidth > m.clientWidth + 1}; })()""" % offer)
                        assert seen["title"] == "Start from the last commit?", (where, seen)
                        assert seen["subject"] == head + " · Example baseline", (where, seen)
                        assert seen["copy"][0] == ("Main is working and has 2 uncommitted changes on main: "
                                                   "1 unstaged, 1 untracked. The task can start from the last "
                                                   "commit without them."), (where, seen)
                        assert seen["copy"][1].startswith("They stay in Main untouched"), (where, seen)
                        assert seen["top"] and seen["behind"] and seen["focus"] and seen["order"], (where, seen)
                        assert seen["primary"] and seen["label"] == "Start from last commit", (where, seen)
                        assert seen["oneLine"] and seen["inside"] and not seen["overflow"], (where, seen)
                        if capture:
                            shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                                       session=instance.page_session)
                            (BASE / "data" / "task-from-commit-{}-{}.png".format(width, theme)).write_bytes(
                                base64.b64decode(shot["data"]))
                        # Cancel: the refusal stays on the form, nothing started
                        await click(offer + ".querySelector('#mc-no')")
                        await until(instance, "!(%s)" % offer)
                        form = await evaluate(instance, """(() => { const e = document.querySelector('.new-task-modal .form-error');
                            return {text: e.textContent, shown: !e.classList.contains('hidden'),
                                    ready: !document.querySelector('#nt-start').disabled}; })()""")
                        assert form == {"text": refusal, "shown": True, "ready": True}, (where, form)
                        # Escape answers the offer alone, the dialog stays
                        await ask()
                        await key("Escape", 27)
                        await until(instance, "!(%s)" % offer)
                        assert await evaluate(instance, "!!document.querySelector('.new-task-modal')"), where
                        assert len(created) == before, (where, created)
                        # Start from last commit: the task starts from that commit
                        await ask()
                        await click(offer + ".querySelector('#mc-yes')")
                        await until(instance, "!document.querySelector('.new-task-modal') && !(%s)" % offer)
                        await until(instance, "%s.selected===%d" % (workspace, created[-1])
                                    if len(created) > before else "false")
                        tid = created[-1]
                        copy = Path(db.get_session(tid)["cwd"])
                        assert (copy / "example.txt").read_text() == "Original example\n", where
                        assert not (copy / "draft.txt").exists(), where
                        assert (project / "example.txt").read_text() == "Main's work in progress\n", where
                        assert (project / "draft.txt").exists(), where
                        await until(instance, "!!%s.activeView().root.querySelector('.session-task-update .warn')" % workspace)
                        row = await evaluate(instance, """(() => { const n = %s.activeView().root.querySelector('.session-task-update');
                            return {label: n.querySelector('.task-update-label').textContent,
                                    tone: n.querySelector('.task-update-label').classList.contains('warn'),
                                    text: n.querySelector('.task-update-text').textContent}; })()""" % workspace)
                        assert row == {"label": "Started from Main's last commit", "tone": True,
                                       "text": head + " Example baseline · Main's 2 uncommitted changes are "
                                       "not in this copy"}, (where, row)
            finally:
                for item in stack:
                    item.stop()
    finally:
        runner.hub(peer).status = "idle"
        for sid in created + [peer, parent]:
            session = db.get_session(sid)
            if session and sid in created:
                runner.hub(sid).status = "idle"
                workspaces.remove_temporary(session)
            runner.drop_hub(sid)
            db.delete_session(sid)
        runner.broadcast_sessions()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: beside a turn working in Main with uncommitted changes, a real press on Start task brings the "
          "node's refusal and, over the New task dialog, the offer naming the changes, the branch and the "
          "commit with Cancel focused; Cancel keeps the refusal on the form, Escape answers the offer alone, "
          "and Start from last commit starts the task from that commit with Main untouched and the task's "
          "conversation saying so, on a desktop and a phone in both themes", flush=True)


async def task_refresh_checks(instance):
    """The task menu refreshes a real copy, without replaying the command on
    Back/Forward, and reports a refused edit on desktop and narrow screens."""
    project = ROOT / "refresh-example"
    project.mkdir()
    session_tasks._git(project, "init", "--quiet")
    (project / "example.txt").write_text("Original example\n")
    session_tasks._git(project, "add", "-A")
    session_tasks._git(project, "commit", "-qm", "Example baseline")
    parent = db.create_session("Refresh example", "codex", str(project), "", "", "", "workspace-write")
    path = workspaces.create_temporary()
    base = session_tasks._copy_project(str(project), path)
    tid = db.create_session("Design discussion", "codex", path, "", "", "", "workspace-write", workspace_kind="temporary")
    session_tasks._save(tid, {"format": 1, "parent": parent, "request_id": "refresh-preview",
        "prompt": "Discuss the design before editing", "context": "", "base": base,
        "created_at": time.time(), "outcome": "ok", "summary": "Design discussed; no edits yet",
        "completed_at": time.time(), "applied_at": 0, "result_seq": 0})
    db.add_event(tid, "assistant", {"text": "The discussion can continue after refreshing the files."})
    runner.broadcast_sessions()
    workspace = "state.views['s:0:%d']" % parent
    view = workspace + ".activeView()"
    route = "/api/sessions/%d/tasks/%d/refresh" % (parent, tid)

    async def press(expression):
        point = await evaluate(instance, """(() => {const b=%s, r=b.getBoundingClientRect();
            return {x:r.x+r.width/2, y:r.y+r.height/2, visible:r.width>0 && r.height>0 &&
                r.top>=0 && r.bottom<=innerHeight && r.left>=0 && r.right<=innerWidth};})()""" % expression)
        assert point.pop("visible"), (expression, point)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    row = lambda label: "[...document.querySelectorAll('.menu button')].find(b=>b.textContent===%s)" % json.dumps(label)
    try:
        await until(instance, "!!findSessionMeta(0,%d)" % tid)
        await evaluate(instance, """window.refreshOriginalFetch=fetch; window.refreshRequests=0;
            fetch=(url,opts)=>{if(url===%s) refreshRequests++; return refreshOriginalFetch(url,opts);};
            openSessionTab(0,%d,findSessionMeta(0,%d)); %s.openTask(%d); closeDrawer(); true""" %
            (json.dumps(route), parent, parent, workspace, tid))
        await until(instance, "%s.session?.id===%d && !navigation.pending && !navigation.scheduled" % (view, tid))
        for width, height in ((1440, 900), (390, 844)):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1, "mobile": width == 390},
                session=instance.page_session)
            (project / "example.txt").write_text("Main's next revision at %d\n" % width)
            before = await evaluate(instance, "({requests:refreshRequests, history:history.length})")
            await press(view + ".root.querySelector('.menu-btn')")
            labels = await evaluate(instance, "[...document.querySelectorAll('.menu button')].map(b=>b.textContent)")
            assert "Refresh from Main" in labels and \
                labels.index("Refresh from Main") == labels.index("Review changes") + 1, labels
            await press(row("Refresh from Main"))
            await until(instance, "refreshRequests===%d && !refreshingTasks.has('0:%d') && "
                                  "document.querySelector('#toasts').textContent.includes('Refreshed from Main')" %
                                  (before["requests"] + 1, tid))
            assert (Path(path) / "example.txt").read_bytes() == (project / "example.txt").read_bytes()
            assert await evaluate(instance, "history.length===%d && %s.selected===%d" % (before["history"], workspace, tid))
            # Reading the new review is navigable; neither reopening that
            # sheet nor returning to the task repeats its refresh command.
            await press(view + ".root.querySelector('.menu-btn')")
            await press(row("Review changes"))
            await until(instance, "document.querySelector('#tr-files')?.textContent==='No changes to apply' && !navigation.scheduled")
            await evaluate(instance, "history.back(); true")
            await until(instance, "!document.querySelector('.task-review-modal') && !navigation.pending")
            await evaluate(instance, "history.forward(); true")
            await until(instance, "document.querySelector('#tr-files')?.textContent==='No changes to apply' && !navigation.pending")
            await press("document.querySelector('#tr-close')")
            await until(instance, "!document.querySelector('.task-review-modal') && !navigation.pending")
            assert await evaluate(instance, "refreshRequests===%d" % (before["requests"] + 1))
            # Local edits stay intact and a refusal uses the normal notice.
            (Path(path) / "example.txt").write_text("Keep this task edit\n")
            await press(view + ".root.querySelector('.menu-btn')")
            await press(row("Refresh from Main"))
            await until(instance, "refreshRequests===%d && !refreshingTasks.has('0:%d') && "
                                  "document.querySelector('#toasts').textContent.includes('Could not refresh task from Main')" %
                                  (before["requests"] + 2, tid))
            assert (Path(path) / "example.txt").read_text() == "Keep this task edit\n"
            (Path(path) / "example.txt").write_bytes((project / "example.txt").read_bytes())
        assert len([e for e in db.get_events(tid) if e["data"].get("subtype") == session_tasks.REFRESH_SUBTYPE]) == 2
    finally:
        await evaluate(instance, "fetch=refreshOriginalFetch; delete window.refreshOriginalFetch; "
                                 "closeAllMenus(null); closeTab('s:0:%d'); activateTab('s:0:1'); true" % parent)
        workspaces.remove_temporary(db.get_session(tid))
        runner.drop_hub(tid); db.delete_session(tid)
        runner.drop_hub(parent); db.delete_session(parent)
        runner.broadcast_sessions()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: Refresh from Main directly below Review changes, real copy updated, refused edits kept, no history replay, desktop and phone", flush=True)


async def drag_scroll_checks(instance):
    """A reorder drag scrolls its list, in real Chromium through the drag
    the browser itself starts: a session row held past the list's end, over
    the footer, scrolls the list to its end with the row riding the last
    slot shown and lands last when let go there; held past the top, over
    the New session button, it scrolls back and lands first; held inside
    the list's bottom band, the list moves and the slot follows the rows
    under the still pointer, and a cancelled drag puts the rows back; and
    a tab held past the strip's end, over the + button, scrolls the strip
    to its end and lands last."""
    original = db._session_order_lists(db.connect())
    extras = [db.create_session("Drag row %02d" % i, "claude", "/home/mira/projects/harbor",
                                "", "", "", "default") for i in range(30)]
    runner.broadcast_sessions()
    intercepted = []
    original_on_message = instance._on_message

    def on_message(message):
        if message.get("method") == "Input.dragIntercepted":
            intercepted.append(message.get("params") or {})
        return original_on_message(message)

    instance._on_message = on_message
    list_top = "document.querySelector('.side-scroll').scrollTop"
    list_end = "(document.querySelector('.side-scroll').scrollHeight - document.querySelector('.side-scroll').clientHeight)"
    rows = "[...document.querySelectorAll('#sess-groups .sess-item')]"
    dragged_at = rows + ".findIndex(node => node.classList.contains('dragging'))"
    marked = "document.querySelector('.side-scroll').classList.contains('reorder-scroll')"
    unpinned = lambda: db._session_order_lists(db.connect())[1]

    async def mouse(kind, x, y, **extra):
        await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **extra},
                            session=instance.page_session)

    async def lift(selector):
        """Press on the element and move until the browser starts its drag."""
        await until(instance, "!dragSess && !dragTab && sessionOrderPending.size === 0")   # the last reorder has landed
        spot = await evaluate(instance, "(() => { const r = document.querySelector(%s).getBoundingClientRect();"
                              " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()" % json.dumps(selector))
        intercepted.clear()
        await mouse("mouseMoved", spot["x"], spot["y"])
        await mouse("mousePressed", spot["x"], spot["y"], button="left", clickCount=1)
        for step in range(1, 8):
            await mouse("mouseMoved", spot["x"], spot["y"] + step * 6, button="left", buttons=1)
            await asyncio.sleep(.04)
        end = time.monotonic() + 5
        while not intercepted and time.monotonic() < end:
            await asyncio.sleep(.03)
        assert intercepted, "the browser started a drag on " + selector
        return spot, intercepted[0]["data"]

    async def carry(data, x, y, kind="dragOver"):
        """One drag event at the point; a move onto another element fires
        only dragenter there, the next one at the same point its dragover,
        as a real pointer's stream of moves would."""
        for _ in range(2 if kind == "dragOver" else 1):
            await instance.call("Input.dispatchDragEvent", {"type": kind, "x": x, "y": y, "data": data},
                                session=instance.page_session)

    async def hold_at(selector, data, spot, dy=0):
        """Enter the drag at the lifted row, then hold it at the element."""
        target = await evaluate(instance, "(() => { const r = document.querySelector(%s).getBoundingClientRect();"
                                " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()" % json.dumps(selector))
        await carry(data, spot["x"], spot["y"] + 40, "dragEnter")
        await carry(data, target["x"], target["y"] + dy)
        return target

    async def let_go(data, at):
        await carry(data, at["x"], at["y"], "drop")
        await mouse("mouseReleased", at["x"], at["y"], button="left", clickCount=1)

    try:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1100, "height": 520, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
        await until(instance, rows + ".length >= 35 && " + list_end + " > 600")
        await evaluate(instance, "document.querySelector('.side-scroll').scrollTop = 0; true")
        await instance.call("Input.setInterceptDrags", {"enabled": True}, session=instance.page_session)

        # past the end: the list scrolls to its end, the row riding the last slot shown
        spot, data = await lift("[data-session-key='0:2']")
        foot = await hold_at(".foot-row", data, spot)
        await until(instance, "!!document.querySelector('.sess-item.dragging') && " + marked)
        await asyncio.sleep(.3)
        early = await evaluate(instance, "({top: %s, slot: %s})" % (list_top, dragged_at))
        assert 0 < early["top"] < 600, early
        assert 1 < early["slot"] < 34, early
        await until(instance, list_top + " >= " + list_end + " - 1")
        assert await evaluate(instance, dragged_at + " === 34"), "the row is last once the list has scrolled to its end"
        assert await evaluate(instance, "document.querySelector('.foot-row').closest('.side').dataset.sessionReorderWired === '1'")
        await let_go(data, foot)
        await until(instance, "!document.querySelector('.sess-item.dragging') && !" + marked)
        end = time.monotonic() + 10
        while unpinned()[-1] != 2 and time.monotonic() < end:
            await asyncio.sleep(.05)
        assert unpinned()[-1] == 2, unpinned()
        await until(instance, rows + ".pop().dataset.sessionKey === '0:2'")
        assert await evaluate(instance, list_top + " >= " + list_end + " - 1"), "the list stays where the drag left it"

        # past the top: back up, and first
        spot, data = await lift("[data-session-key='0:2']")
        head = await hold_at("#btn-new-session", data, spot)
        await until(instance, list_top + " <= 0")
        assert await evaluate(instance, dragged_at + " === 0")
        await let_go(data, head)
        await until(instance, "!document.querySelector('.sess-item.dragging')")
        end = time.monotonic() + 10
        while unpinned()[0] != 2 and time.monotonic() < end:
            await asyncio.sleep(.05)
        assert unpinned()[0] == 2, unpinned()
        await until(instance, rows + "[0].dataset.sessionKey === '0:2'")

        # inside the bottom band: the list moves and the slot follows the still pointer
        spot, data = await lift("[data-session-key='0:2']")
        band = await hold_at(".side-scroll", data, spot)
        box = await evaluate(instance, "document.querySelector('.side-scroll').getBoundingClientRect().bottom")
        await carry(data, band["x"], box - 12)
        await until(instance, list_top + " > 40")
        slot = await evaluate(instance, dragged_at)
        assert slot > 0, slot
        await asyncio.sleep(.4)
        later = await evaluate(instance, "({top: %s, slot: %s})" % (list_top, dragged_at))
        assert later["slot"] > slot, (slot, later)
        await carry(data, band["x"], box - 12, "dragCancel")
        await mouse("mouseReleased", band["x"], box - 12, button="left", clickCount=1)
        await until(instance, "!document.querySelector('.sess-item.dragging') && !" + marked + " && " +
                    rows + "[0].dataset.sessionKey === '0:2'")
        assert unpinned()[0] == 2, "a cancelled drag changes nothing"

        # a tab held past the strip's end, over the + button
        await evaluate(instance, "for (const s of state.sessions.filter(s => s.name.startsWith('Drag row')).slice(0, 8))"
                       " openSessionTab(0, s.id, s); true")
        strip = "document.querySelector('.workspace-pane .tabbar > .tab-scroll > .tabs')"
        await until(instance, strip + ".scrollWidth > " + strip + ".clientWidth + 200")
        await evaluate(instance, strip + ".scrollLeft = 0; true")
        first = await evaluate(instance, strip + ".querySelector('.tab').dataset.tabId")
        spot, data = await lift(".workspace-pane .tabbar > .tab-scroll > .tabs > .tab")
        plus = await hold_at(".workspace-pane .tabbar .tab-add-wrap .icon-btn", data, spot)
        await until(instance, "!!document.querySelector('.tab.dragging') && " + strip + ".classList.contains('reorder-scroll')")
        await until(instance, strip + ".scrollLeft >= " + strip + ".scrollWidth - " + strip + ".clientWidth - 1")
        assert await evaluate(instance, "[..." + strip + ".querySelectorAll('.tab')].pop().classList.contains('dragging')"), \
            "the tab is last once the strip has scrolled to its end"
        await let_go(data, plus)
        await until(instance, "!document.querySelector('.tab.dragging') && !" + strip + ".classList.contains('reorder-scroll')")
        assert await evaluate(instance, "workspacePaneForTab(%s).tabs.slice(-1)[0] === %s" % (json.dumps(first), json.dumps(first))), \
            "let go over +, the tab lands last"
    finally:
        instance._on_message = original_on_message
        await instance.call("Input.setInterceptDrags", {"enabled": False}, session=instance.page_session)
        await evaluate(instance, "for (const t of [...state.tabs]) if (t.type === 'session' && t.sid > 7) closeTab(t.id, false);"
                       " activateTab('s:0:1'); window.demoView = state.views['s:0:1'].activeView(); true")
        for sid in extras:
            db.delete_session(sid)
        pinned, current = db._session_order_lists(db.connect())
        db.reorder_sessions(original[0] + original[1], pinned + current, pinned)
        runner.broadcast_sessions()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
        await until(instance, rows + ".length === 5 && demoView.draftReady")
    print("PASS: a held session row scrolls the list past either end and lands there, the slot follows the "
          "rows under a still pointer, a cancelled drag puts them back, and a held tab scrolls its strip", flush=True)

async def queue_drag_checks(a, b, hub):
    """A waiting change moves like a waiting prompt, in real Chromium through
    the drag the browser itself starts and the node's own queue. A real drag
    takes an effort change behind a switch to another engine and back, then
    the switch to the top and a Compact ahead of it: every row is offered the
    drag, the node holds each new order (a paused prompt staying paused), a
    second console follows, every row's from side reads from where it now
    stands, and a row away from its engine says it will be skipped, whole, in
    the warn tone, on a desktop and a phone in both themes. A prompt still
    drags among them, a cancelled drag changes nothing, and a press on a
    change's cross cancels it without starting one."""
    def row(kind, key_of, **fields):
        return {"kind": kind, "fields": fields, "key": key_of(fields)}
    effort = row("config", runner._queued_config_key, engine="claude", effort="low")
    compact = row("tool", runner._queued_tool_key, engine="claude", tool="compact")
    switch = row("engine", runner._queued_engine_key, engine="codex", model="", effort="", fast_mode="off",
                 permission_mode=str(runner.get_driver("codex").permission_options()[0]["value"]))
    later = row("config", runner._queued_config_key, engine="codex", effort="high")
    start = ["first prompt", effort, compact, "second prompt", switch, later]
    intercepted = []
    original_on_message = a._on_message

    def on_message(message):
        if message.get("method") == "Input.dragIntercepted":
            intercepted.append(message.get("params") or {})
        return original_on_message(message)

    read = """[...demoView.queueEl.querySelectorAll('.q-live')].map(row=>({
        n:row.querySelector('.q-n').textContent, text:row.querySelector('.q-t').textContent,
        skip:(row.querySelector('.q-skip')||{}).textContent||'',
        sortable:row.classList.contains('q-sortable') && row.draggable,
        cursor:getComputedStyle(row).cursor}))"""

    async def mouse(kind, x, y, **extra):
        await a.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **extra}, session=a.page_session)

    async def drag(source, target, kind="drop"):
        """Press a row, wait for the node's hold, move until the browser starts
        its drag, carry it over a row's far half and let go."""
        points = await evaluate(a, """(() => {
            const rows=[...demoView.queueEl.querySelectorAll('.q-live')];
            const from=rows[%d].getBoundingClientRect(), to=rows[%d].getBoundingClientRect();
            return {x:from.left+160, y:from.top+from.height/2,
                    to:%d>%d ? to.bottom-1 : to.top+1};
        })()""" % (source, target, target, source))
        x, y = points["x"], points["y"]
        intercepted.clear()
        await mouse("mouseMoved", x, y)
        await mouse("mousePressed", x, y, button="left", clickCount=1)
        await until(a, "!!demoView.queueDrag && demoView.queueDrag.ready")
        for step in range(1, 8):
            await mouse("mouseMoved", x, y + step * 2, button="left", buttons=1)
            await asyncio.sleep(.04)
        end = time.monotonic() + 5
        while not intercepted and time.monotonic() < end:
            await asyncio.sleep(.03)
        assert intercepted, "the browser started a drag on row %d" % source
        data = intercepted[0]["data"]

        async def carry(event, at):
            await a.call("Input.dispatchDragEvent", {"type": event, "x": x, "y": at, "data": data},
                         session=a.page_session)
        await carry("dragEnter", y)
        await until(a, "!!demoView.queueEl.querySelector('.q-item.dragging')")
        await carry("dragOver", points["to"])
        await carry("dragOver", points["to"])
        await asyncio.sleep(.25)   # the rows' slide
        if kind == "drop":
            await carry("drop", points["to"])
        else:
            await carry("dragCancel", points["to"])
        await mouse("mouseReleased", x, points["to"], button="left", clickCount=1)
        await until(a, "!demoView.queueDrag && !demoView.queueEl.querySelector('.q-item.dragging')")

    async def landed(expected):
        end = time.monotonic() + 5
        while hub.queue != expected and time.monotonic() < end:
            await asyncio.sleep(.03)
        assert hub.queue == expected, hub.queue
        assert hub._queue_reorder is None
        await until(a, "demoView.queueEl.querySelectorAll('.q-live').length===%d && "
                       "!demoView.queuePendingRequest" % len(expected))
        # The answer and the broadcast are two frames in either order, and a
        # repaint ends any drag begun under it: a person's next press is never
        # this quick, this one has to wait for the second frame.
        await asyncio.sleep(.2)
        return await evaluate(a, read)

    hub.status = "running"
    a._on_message = on_message
    try:
        await a.call("Input.setInterceptDrags", {"enabled": True}, session=a.page_session)
        hub.queue = list(start)
        hub.paused_queue = {3}
        await evaluate(a, "demoView.queueOpen=true; true")
        await evaluate(b, "demoView.queueOpen=true; true")
        hub._broadcast_queue()
        rows = await landed(start)
        assert all(r["sortable"] and r["cursor"] == "grab" for r in rows), rows
        assert [r["skip"] for r in rows] == [""] * 6, rows
        assert rows[1]["text"].startswith("Effort ") and rows[2]["text"] == "Compact context", rows
        assert " → Codex" in rows[4]["text"], rows

        # the effort change behind the switch: on the far side of its engine
        await drag(1, 5)
        rows = await landed(["first prompt", compact, "second prompt", switch, later, effort])
        assert [r["n"] for r in rows] == list("123456"), rows
        assert rows[5]["skip"] == "Skipped here · made for Claude Code", rows
        assert not any(r["skip"] for r in rows[:5]), rows
        assert hub._paused_wire() == [2], "the paused prompt keeps its pause"
        await until(b, "demoView.queueEl.querySelectorAll('.q-skip').length===1 && "
                       "demoView.queueEl.querySelectorAll('.q-live')[5].querySelector('.q-skip')!==null")

        # what the note looks like, wherever it may be read
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await a.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1, "mobile": name == "phone"},
                session=a.page_session)
            for theme in ("dark", "light"):
                await evaluate(a, "applyTheme(%s); true" % json.dumps(theme))
                await asyncio.sleep(.05)
                look = await evaluate(a, """(() => {
                    const note=demoView.queueEl.querySelector('.q-skip'), row=note.closest('.q-item');
                    const plain=demoView.queueEl.querySelectorAll('.q-live')[0];
                    const probe=document.createElement('span');
                    probe.style.color='var(--warn)'; document.body.appendChild(probe);
                    const warn=getComputedStyle(probe).color; probe.remove();
                    const box=note.getBoundingClientRect(), own=row.getBoundingClientRect();
                    return {color:getComputedStyle(note).color, warn,
                        whole:note.scrollWidth<=note.clientWidth,
                        inside:box.right<=own.right+.5,
                        oneLine:Math.abs(own.height-plain.getBoundingClientRect().height)<.6,
                        fits:document.documentElement.scrollWidth<=innerWidth};
                })()""")
                assert look["color"] == look["warn"], (name, theme, look)
                assert all(look[key] for key in ("whole", "inside", "oneLine", "fits")), (name, theme, look)
        await a.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=a.page_session)
        await evaluate(a, "applyTheme('dark'); true")
        await asyncio.sleep(.1)

        # and back above the switch: the note goes with the stranding
        await drag(5, 1)
        rows = await landed(["first prompt", effort, compact, "second prompt", switch, later])
        assert not any(r["skip"] for r in rows), rows

        # a drag let go nowhere changes nothing and releases the hold
        await drag(1, 3, "cancel")
        rows = await landed(["first prompt", effort, compact, "second prompt", switch, later])

        # the switch to the top: both Claude rows now stand behind it, and the
        # row that follows it reads from the switch rather than the session
        await drag(4, 0)
        rows = await landed([switch, "first prompt", effort, compact, "second prompt", later])
        assert [bool(r["skip"]) for r in rows] == [False, False, True, True, False, False], rows
        assert hub._paused_wire() == [4]

        # the Compact ahead of it: at home again, whatever it passed
        await drag(3, 0)
        rows = await landed([compact, switch, "first prompt", effort, "second prompt", later])
        assert [bool(r["skip"]) for r in rows] == [False, False, False, True, False, False], rows

        # a prompt still moves among them
        await drag(2, 5)
        rows = await landed([compact, switch, effort, "second prompt", later, "first prompt"])
        assert rows[5]["text"] == "first prompt" and hub._paused_wire() == [3], rows

        # a press on a change's cross is that and no drag
        spot = await evaluate(a, """(() => {
            const r=demoView.queueEl.querySelectorAll('.q-live')[2].querySelector('.q-x').getBoundingClientRect();
            return {x:r.left+r.width/2, y:r.top+r.height/2};
        })()""")
        await mouse("mouseMoved", spot["x"], spot["y"])
        await mouse("mousePressed", spot["x"], spot["y"], button="left", clickCount=1)
        await mouse("mouseReleased", spot["x"], spot["y"], button="left", clickCount=1)
        await landed([compact, switch, "second prompt", later, "first prompt"])
        assert not await evaluate(a, "!!demoView.queueDrag")
    finally:
        a._on_message = original_on_message
        await a.call("Input.setInterceptDrags", {"enabled": False}, session=a.page_session)
        hub.queue = []
        hub.paused_queue = set()
        hub.status = "idle"
        hub.active_since = None
        hub._broadcast_queue()
        for instance in (a, b):
            await evaluate(instance, "demoView.queueOpen=false; true")
            await until(instance, "!demoView.queued.length")
    print("PASS: a real drag moves a waiting change, engine switch and Compact like a prompt over the node's own "
          "queue, every row reading from where it now stands and one away from its engine saying it will be "
          "skipped on a desktop and a phone in both themes; a cancelled drag and a cross press start no move",
          flush=True)


async def folder_pause_checks(instance, sid):
    """A session whose working folder is gone on its node is paused in the
    console, in real layout: the node's verdict reaches the list, and with it
    the sidebar's path and the head's location read red, the Git and notes
    marks become readings, the chat box keeps its draft but takes no typing,
    says why on its own line in the same red and greys Send, a real Enter is
    refused with the reason, the tools offer no session tool, the menus grey
    Move project, the task strip greys its +, and the queue says what it
    waits for - on a desktop and a phone in both themes. The folder back,
    every one of them is a press away again."""
    cwd = db.get_session(sid)["cwd"]
    hub = runner.hub(sid)

    async def mouse(x, y, button="left"):
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y},
                            session=instance.page_session)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button,
                                                             "clickCount": 1}, session=instance.page_session)

    async def click(expression, button="left"):
        spot = await evaluate(instance, "(() => { const n = %s; n.scrollIntoView({block:'nearest'});"
                              " const r = n.getBoundingClientRect();"
                              " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()" % expression)
        await mouse(spot["x"], spot["y"], button)

    async def key(name, code, vk):
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": name, "code": code,
                                                           "windowsVirtualKeyCode": vk}, session=instance.page_session)

    async def verdict(value):
        session_directories._records[cwd] = value
        runner.broadcast_sessions()
        await until(instance, "(demoView.composer.pausedReason === '') === %s" % ("true" if value else "false"))

    row = "document.querySelector(\"[data-session-key='0:%d']\")" % sid
    read = """(() => {
        const row = %s, box = demoView.composer.box, line = box.querySelector('.composer-presence');
        const probe = document.createElement('span'); probe.style.color = 'var(--err)';
        document.body.appendChild(probe); const err = getComputedStyle(probe).color; probe.remove();
        const chip = demoView.root.querySelector('.chip.cwd');
        const add = document.querySelector('.task-add-button');
        return {path: row.querySelector('.si-sub').classList.contains('bad'),
            marks: [...row.querySelectorAll('.si-git,.si-notes')].map(m => m.getAttribute('role')),
            chip: chip.classList.contains('bad'), chipRed: getComputedStyle(chip).color === err,
            readOnly: demoView.composer.ta.readOnly, paused: box.classList.contains('paused'),
            line: line.classList.contains('hidden') ? '' : line.querySelector('.composer-presence-text').textContent,
            lineRed: getComputedStyle(line).color === err,
            lineFits: line.scrollWidth <= line.clientWidth + 1,
            send: demoView.sendBtn.disabled, sendLabel: demoView.sendBtn.getAttribute('aria-label'),
            attach: demoView.composer.attachButton.disabled,
            add: add ? add.disabled : null,
            head: (demoView.queueEl.querySelector('.q-head') || {}).textContent || '',
            edit: (demoView.queueEl.querySelector('.q-edit') || {}).disabled,
            fits: document.documentElement.scrollWidth <= innerWidth};
    })()""" % row
    try:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "applyTheme('dark'); demoView.composer.set('Keep this draft', true); true")
        hub.queue = ["Later, the release notes"]
        hub._broadcast_queue()
        await until(instance, "demoView.queueEl.querySelectorAll('.q-item').length === 1")
        before = await evaluate(instance, read)
        assert not before["path"] and not before["chip"] and not before["readOnly"] and not before["send"], before
        assert before["marks"] == ["button", "button"] and before["add"] is False, before
        assert before["head"] == "queued · 1" and before["edit"] is False, before

        await verdict(False)
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1, "mobile": name == "phone"},
                session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await asyncio.sleep(.1)
                after = await evaluate(instance, read)
                where = (name, theme, after)
                assert after["path"] and after["chip"] and after["chipRed"], where
                assert after["marks"] == ["img", "img"], where
                assert after["readOnly"] and after["paused"] and after["attach"], where
                assert after["line"] == "Paused · the working folder is unavailable" and after["lineRed"], where
                assert after["lineFits"] and after["fits"], where
                assert after["send"] and after["sendLabel"] == "Send · Paused · the working folder is unavailable", where
                assert after["add"] is True, where
                assert after["head"] == "queued · 1 · waiting for the folder", where
                assert after["edit"] is True, where
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "applyTheme('dark'); true")
        assert await evaluate(instance, "demoView.composer.ta.value") == "Keep this draft"

        # a real Enter in the box is refused with the reason, and nothing is sent
        await evaluate(instance, "window.folderSent = []; const realSend = demoView.ws.send.bind(demoView.ws);"
                                 "demoView.ws.send = text => { folderSent.push(text); return realSend(text); }; true")
        await click("demoView.composer.ta")
        await key("Enter", "Enter", 13)
        await until(instance, "[...document.querySelectorAll('.toast')].some(t =>"
                              " t.textContent.includes('Could not send · the working folder is unavailable'))")
        assert await evaluate(instance, "folderSent.filter(t => JSON.parse(t).type === 'message').length") == 0
        assert await evaluate(instance, "demoView.composer.ta.value") == "Keep this draft"

        # the tools: every session tool greys, with the reason
        await click("demoView.composer.box.querySelector('.tools-open')")
        await until(instance, "!!document.querySelector('.choice-menu.dyn')")
        tools = await evaluate(instance, """[...document.querySelector('.choice-menu.dyn')
            .querySelectorAll('button')].filter(b => /Compact context|Undo last turn/.test(b.textContent))
            .map(b => b.disabled)""")
        assert tools and all(tools), tools
        await mouse(800, 300)   # a press outside closes the float
        await until(instance, "!document.querySelector('.choice-menu.dyn')")

        # the head's ⋮ and the row's own menu grey Move project
        for opener in ("demoView.root.querySelector('.menu-btn')", row):
            await click(opener, "right" if opener == row else "left")
            await until(instance, "!!document.querySelector('.menu.dyn')")
            move = await evaluate(instance, "[...document.querySelector('.menu.dyn').children]"
                                            ".filter(b => b.textContent === 'Move project').map(b => b.disabled)")
            assert move == [True], (opener, move)
            await evaluate(instance, "closeAllMenus(null); true")
            await until(instance, "!document.querySelector('.menu.dyn')")

        # the folder back: every one of them is a press away again
        await verdict(True)
        back = await evaluate(instance, read)
        assert not back["path"] and not back["chip"] and not back["readOnly"] and not back["paused"], back
        assert back["line"] == "" and not back["send"] and not back["attach"] and back["add"] is False, back
        assert back["marks"] == ["button", "button"] and back["head"] == "queued · 1", back
        assert back["edit"] is False, back
    finally:
        session_directories._records[cwd] = True
        runner.broadcast_sessions()
        hub.queue = []
        hub._broadcast_queue()
        await evaluate(instance, "demoView.composer.set('', true); applyTheme('dark'); true")
    print("PASS: a session whose folder is gone is paused in the console - red path and location, inert marks, "
          "a read-only box saying why, Send and Enter refused, no session tools, Move project and + greyed, the "
          "queue waiting - on a desktop and a phone in both themes, and all of it back with the folder", flush=True)


async def search_sessions_checks(instance, capture=False):
    """The Search tab's Sessions row in real layout over the node's own route.
    A real click on Add session opens the pick list below its chip, inside
    the window, every session the sidebar lists (never a task) under its
    backend; typing filters it, a real click on a row ticks it with the caret
    kept in the filter and the list kept open, and the results on display are
    searched again at once, held to the chosen sessions - a chosen Main with
    its tasks - with the query box saying what it searches. Escape clears the
    filter, then closes the list with focus back on its chip. The chips sit
    on the row's one line at the chips' height on a desktop and a phone in
    both themes. Back and Forward step through the choices without asking
    the node again; a chip's cross and All sessions take them away."""
    view = "state.views.search"
    named = {row["name"]: row["id"] for row in db.list_sessions()}
    garden, api, harbor = named["Garden planner"], named["API cleanup"], named["Harbor dashboard"]
    tasks = sorted(named[name] for name in ("Card spacing", "Phone navigation"))
    added = [db.add_event(garden, "user", {"text": "Plant the lighthouse bed along the fence."})["seq"],
             db.add_event(api, "user", {"text": "Rename the lighthouse endpoint and keep the old one."})["seq"],
             db.add_event(tasks[0], "assistant", {"text": "The lighthouse card keeps its spacing."})["seq"]]
    search.reconcile()
    shots = os.environ.get("SEARCH_PICK_SHOT")

    async def settled():
        await until(instance, "!%s.searchController && !navigation.pending && !navigation.scheduled" % view)

    async def travel(delta, condition):
        await evaluate(instance, "history.go(%d); true" % delta)
        await until(instance, condition + " && !navigation.pending && !navigation.scheduled")

    async def click(expression):
        spot = await evaluate(instance, "(() => { const r = (%s).getBoundingClientRect();"
                              " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()" % expression)
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": spot["x"], "y": spot["y"]},
                            session=instance.page_session)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": spot["x"], "y": spot["y"],
                                                             "button": "left", "clickCount": 1},
                                session=instance.page_session)

    async def escape():
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=instance.page_session)

    menu, add = "document.querySelector('.search-pick-menu')", "%s.addChip" % view
    row = lambda name: "[...%s.querySelectorAll('.search-pick-row')].find(r => r.querySelector('.choice-option-label')" \
                       ".textContent === %s)" % (menu, json.dumps(name))
    found = """(() => ({
        hits: [...document.querySelectorAll('.search-results .sh-name')].map(n => n.textContent).sort(),
        placeholder: %s.input.placeholder, label: %s.input.getAttribute('aria-label'),
        picks: [...%s.sessionsBox.querySelectorAll('.search-pick-label')].map(n => n.textContent),
        asked: navPicks.length,
    }))()""" % (view, view, view)

    async def expect(hits, placeholder, picks, asked):
        answer = await evaluate(instance, found)
        assert answer == {"hits": sorted(hits), "placeholder": placeholder, "label": placeholder,
                          "picks": picks, "asked": asked}, answer

    measure = """(() => {
        const rect = n => n.getBoundingClientRect(), panel = %s, chip = %s;
        const box = %s.sessionsBox, chips = [...box.children].map(rect);
        const picks = [...box.querySelectorAll('.search-pick')].map(p => {
            const x = rect(p.querySelector('.search-pick-x')), r = rect(p);
            return {height: r.height, xMid: x.top + x.height / 2 - (r.top + r.height / 2), xRight: r.right - x.right,
                cut: p.querySelector('.search-pick-label').scrollWidth > p.querySelector('.search-pick-label').clientWidth};
        });
        const m = rect(panel), c = rect(chip), rows = panel.querySelector('.search-pick-rows');
        const items = [...panel.querySelectorAll('.search-pick-row')].map(r => {
            const label = r.querySelector('.choice-option-label'), when = r.querySelector('.search-pick-when');
            return {height: rect(r).height, line: Math.abs(rect(label).top - rect(when).top) < 4,
                after: rect(when).left >= rect(label).right};
        });
        return {chips: chips.map(r => r.height), lines: new Set(chips.map(r => Math.round(r.top))).size, picks,
            menu: {left: m.left, right: m.right, top: m.top, bottom: m.bottom}, chip: {bottom: c.bottom, top: c.top, left: c.left},
            width: innerWidth, height: innerHeight, items,
            fits: rows.scrollWidth <= rows.clientWidth, groups: panel.querySelectorAll('.search-pick-group').length};
    })()""" % (menu, add, view)

    try:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "for (const item of [...modalStack].reverse()) item.close(); closeAllMenus(); true")
        await evaluate(instance, "openSearchTab(); true")
        await until(instance, "state.active === 'search' && !!%s" % view)
        await evaluate(instance, """window.navPickApi = api; window.navPicks = [];
            api = (bid, path, opts) => { if (path.startsWith('search?')) {
                const params = new URLSearchParams(path.slice(7));
                navPicks.push({q: params.get('q'), sids: params.get('sids')}); }
              return navPickApi(bid, path, opts); }; true""")
        assert await evaluate(instance, "%s.input.placeholder" % view) == "Search all session history"
        await evaluate(instance, "%s.presetQuery('lighthouse'); true" % view)
        await settled()
        await expect(["Garden planner", "API cleanup", "Card spacing"], "Search all session history", [], 1)
        assert await evaluate(instance, "navPicks[0].sids") is None

        # the list: below its chip, every sidebar session and no task
        await click(add)
        await until(instance, "!!%s" % menu)
        listed = await evaluate(instance, "[...%s.querySelectorAll('.search-pick-row .choice-option-label')].map(n => n.textContent)" % menu)
        assert sorted(listed) == sorted(["Harbor dashboard", "Release checklist", "Garden planner", "API cleanup",
                                         "Weekend notes"]) and listed[0] == "Harbor dashboard", listed
        assert await evaluate(instance, "%s.getAttribute('aria-expanded') === 'true' && %s.classList.contains('open')" % (add, add))

        # typing filters it; a real click ticks a row, keeps the caret and the
        # list, and searches the results' query again held to that session
        await click("%s.querySelector('.search-pick-filter')" % menu)
        await instance.call("Input.insertText", {"text": "api"}, session=instance.page_session)
        await until(instance, "%s.querySelectorAll('.search-pick-row').length === 1" % menu)
        await click(row("API cleanup"))
        await settled()
        await expect(["API cleanup"], "Search API cleanup", ["API cleanup"], 2)
        assert await evaluate(instance, "navPicks[1]") == {"q": "lighthouse", "sids": str(api)}
        assert await evaluate(instance, "!!%s && document.activeElement === %s.querySelector('.search-pick-filter')"
                                        " && %s.getAttribute('aria-selected') === 'true'" % (menu, menu, row("API cleanup")))

        # Escape clears the filter and keeps the list; a chosen Main brings
        # its tasks along
        await escape()
        assert await evaluate(instance, "!!%s && %s.querySelector('.search-pick-filter').value === ''"
                                        " && %s.querySelectorAll('.search-pick-row').length === 5" % (menu, menu, menu))
        await click(row("Harbor dashboard"))
        await settled()
        await expect(["API cleanup", "Card spacing"], "Search 2 chosen sessions", ["API cleanup", "Harbor dashboard"], 3)
        assert await evaluate(instance, "navPicks[2].sids") == ",".join(str(n) for n in [api, harbor] + tasks)
        # Escape on the empty filter closes the list, focus back on its chip
        await escape()
        await until(instance, "!%s && document.activeElement === %s" % (menu, add))
        assert await evaluate(instance, "%s.getAttribute('aria-expanded') === 'false' && !%s.classList.contains('open')" % (add, add))

        # in real layout on a desktop and a phone, in both themes
        for phone in (False, True):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 390 if phone else 1440, "height": 844 if phone else 900,
                "deviceScaleFactor": 2 if phone else 1, "mobile": phone}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); closeDrawer(); closeAllMenus(); %s.closePickMenu(); "
                                         "%s.scrollIntoView({block: 'nearest'}); true" % (json.dumps(theme), view, add))
                await asyncio.sleep(.4)
                hit = await evaluate(instance, "(() => { const r = %s.getBoundingClientRect(), n = document.elementFromPoint("
                                               "r.left + r.width / 2, r.top + r.height / 2); return %s.contains(n) || "
                                               "(n && (n.className + ' ' + n.tagName + ' ' + (n.id || ''))); })()" % (add, add))
                assert hit is True, hit
                await click(add)
                await until(instance, "!!%s" % menu)
                # the float's own fade in done
                await until(instance, "!%s.getAnimations().length" % menu)
                m = await evaluate(instance, measure)
                where = ("phone" if phone else "desktop", theme, m)
                assert all(abs(h - 24) < .5 for h in m["chips"]) and (phone or m["lines"] == 1), where
                assert all(abs(p["xMid"]) < .75 and 1.5 <= p["xRight"] <= 3.5 and not p["cut"] for p in m["picks"]), where
                assert m["menu"]["left"] >= 7.5 and m["menu"]["right"] <= m["width"] - 7.5, where
                assert m["menu"]["top"] >= m["chip"]["bottom"] and m["menu"]["bottom"] <= m["height"], where
                assert m["groups"] == 1 and len(m["items"]) == 5 and m["fits"], where
                assert all(i["height"] >= 30 and i["line"] and i["after"] for i in m["items"]), where
                if shots:
                    os.makedirs(shots, exist_ok=True)
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    with open(os.path.join(shots, "%s-%s.png" % ("phone" if phone else "desktop", theme)), "wb") as out:
                        out.write(base64.b64decode(shot["data"]))
                await escape()
                await until(instance, "!%s" % menu)
        await evaluate(instance, "applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)

        # Back and Forward step through the choices without asking again
        await travel(-1, "%s.picked.length === 1" % view)
        await expect(["API cleanup"], "Search API cleanup", ["API cleanup"], 3)
        await travel(-1, "%s.picked.length === 0" % view)
        await expect(["Garden planner", "API cleanup", "Card spacing"], "Search all session history", [], 3)
        await travel(1, "%s.picked.length === 1" % view)
        await travel(1, "%s.picked.length === 2" % view)
        await expect(["API cleanup", "Card spacing"], "Search 2 chosen sessions", ["API cleanup", "Harbor dashboard"], 3)

        # a chip's cross takes its session out, All sessions takes them all
        await click("%s.sessionsBox.querySelector('.search-pick-x')" % view)
        await settled()
        await expect(["Card spacing"], "Search Harbor dashboard", ["Harbor dashboard"], 4)
        assert await evaluate(instance, "navPicks[3].sids") == ",".join(str(n) for n in [harbor] + tasks)
        await click("%s.allChip" % view)
        await settled()
        await expect(["Garden planner", "API cleanup", "Card spacing"], "Search all session history", [], 5)
        assert await evaluate(instance, "navPicks[4].sids") is None
        assert await evaluate(instance, "%s.allChip.getAttribute('aria-pressed')" % view) == "true"
    finally:
        await evaluate(instance, "if (window.navPickApi) api = navPickApi; closeAllMenus();"
                                 " if (state.views.search) state.views.search.closePickMenu(); closeTab('search');"
                                 " applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        for sid, seq in zip((garden, api, tasks[0]), added):
            db.execute("DELETE FROM events WHERE session_id=? AND seq=?", (sid, seq))
        search.reconcile()
    print("PASS: Search's chosen sessions: the pick list under its chip by real clicks, filtered, ticked with the caret"
          " kept, results searched again held to the chosen sessions and a Main's tasks over the node's own route, the"
          " query box saying what it searches, Escape, Back and Forward, the cross and All sessions, on a desktop and a"
          " phone in both themes", flush=True)


async def side_search_checks(instance):
    """What the sidebar's quick search looks in, in real layout. A real click
    in the box slides the three choices out inside its border, above the
    input and set off by a hairline; the box is the same 30px as before while
    they are away. They spread from the text's own column to the same inset at
    the right with the room shared between them, on one line, at the default
    width and the narrowest the sidebar takes, in both themes. A real click on
    a choice leaves the caret in the box and the list follows at once; the
    last one left cannot be taken away; the browser keeps the choice through a
    reload. Left with words in it, the box keeps them out; a real click on the
    cross, or Escape, clears the words and puts all three choices back with
    the caret kept, and Escape on the empty box lets it go, the choices
    sliding away with it.

    Real keys after a real click that selected a row land in the box, the
    first one included and whether or not the list was redrawn under the
    click, in place of an earlier search's words; a shortcut does not, nor
    does anything typed once a double-click - or a tap in the phone's drawer -
    opened the session."""
    box, panel, field = "$('side-search')", "$('side-search-in')", "$('side-search-input')"
    rows = "document.querySelectorAll('#sess-groups .sess-item').length"

    async def mouse(x, y):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left",
                                                             "clickCount": 1}, session=instance.page_session)

    async def click(expression):
        spot = await evaluate(instance, "(() => { const r = (%s).getBoundingClientRect();"
                              " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()" % expression)
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": spot["x"], "y": spot["y"]},
                            session=instance.page_session)
        await mouse(spot["x"], spot["y"])

    async def escape():
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Escape", "code": "Escape",
                                                           "windowsVirtualKeyCode": 27}, session=instance.page_session)

    choice = lambda n: "%s.querySelectorAll('.side-search-choice')[%d]" % (panel, n)
    settled = "!%s.classList.contains('disclosure-animating')" % panel
    measure = """(() => {
        const rect=n=>n.getBoundingClientRect();
        const outer=rect(%s), input=rect(%s), choices=%s.querySelector('.side-search-choices');
        const items=[...choices.children].map(item=>{
            const range=document.createRange(); range.selectNodeContents(item.children[1]);
            return {tick:rect(item.children[0]), label:range.getBoundingClientRect(), item:rect(item)};
        });
        return {height:outer.height, panel:rect(%s).height, row:rect(choices).height,
            left:outer.left+1, right:outer.right-1, input:input.left,
            items:items.map(i=>({tick:i.tick.left, labelRight:i.label.right, top:i.item.top, height:i.item.height})),
            fits:choices.scrollWidth<=choices.clientWidth && document.querySelector('.side-content').scrollWidth<=document.querySelector('.side-content').clientWidth};
    })()""" % (box, field, panel, panel)

    try:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "lsDel(SIDE_SEARCH_KEY); sideSearchIn = SIDE_SEARCH_ALL; syncSideSearchIn(); "
                                 "clearSideSearch(); document.activeElement.blur(); true")
        await until(instance, "%s.hidden && %s" % (panel, settled))
        closed = await evaluate(instance, "(%s).getBoundingClientRect().height" % box)
        assert closed == 30, closed

        await click(field)
        assert await evaluate(instance, "document.activeElement === %s" % field)
        await until(instance, "!%s.hidden && %s" % (panel, settled))
        for width in ("default", "narrowest"):
            if width == "narrowest":
                await evaluate(instance, "document.documentElement.style.setProperty('--side-w', sideMinWidth + 'px');"
                                         "document.documentElement.style.setProperty('--side-w-open', sideMinWidth + 'px'); true")
                await asyncio.sleep(.3)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                m = await evaluate(instance, measure)
                where = (width, theme, m)
                assert m["height"] == 30 + m["panel"] and m["row"] == 30, where
                assert abs(m["items"][0]["tick"] - m["input"]) < .5, where
                inset = m["input"] - m["left"]
                assert abs((m["right"] - m["items"][2]["labelRight"]) - inset) < 1, where
                gaps = [m["items"][i + 1]["tick"] - m["items"][i]["labelRight"] for i in range(2)]
                assert abs(gaps[0] - gaps[1]) < 1 and gaps[0] >= 8, where
                assert len({round(i["top"]) for i in m["items"]}) == 1 and all(i["height"] == 22 for i in m["items"]), where
                assert m["fits"], where
        await evaluate(instance, "applyTheme('dark'); const saved = savedSideWidth();"
                                 "document.documentElement.style.setProperty('--side-w', saved + 'px');"
                                 "document.documentElement.style.setProperty('--side-w-open', saved + 'px'); true")
        await asyncio.sleep(.3)

        # a press on a choice keeps the caret, and the list follows at once
        await instance.call("Input.insertText", {"text": "mira"}, session=instance.page_session)
        await until(instance, rows + " === 5")
        await click(choice(1))
        assert await evaluate(instance, "document.activeElement === %s && %s.getAttribute('aria-checked') === 'false'"
                              % (field, choice(1)))
        await until(instance, rows + " === 0 && !!document.querySelector('#sess-groups .sess-empty')")
        assert await evaluate(instance, "lsGet(SIDE_SEARCH_KEY)") == "5"
        await click(choice(1))
        await until(instance, rows + " === 5")
        # the last one left stays
        await click(choice(0))
        await click(choice(1))
        assert await evaluate(instance, "%s.getAttribute('aria-disabled')" % choice(2)) == "true"
        await click(choice(2))
        assert await evaluate(instance, "sideSearchIn") == 4 and await evaluate(instance, "lsGet(SIDE_SEARCH_KEY)") == "4"
        assert await evaluate(instance, "document.activeElement === %s" % field)

        # left with words in it, they stay
        await mouse(800, 450)
        await asyncio.sleep(.4)
        assert await evaluate(instance, "document.activeElement !== %s && !%s.hidden" % (field, panel))

        # the browser keeps the choice
        await instance.call("Page.reload", session=instance.page_session)
        await until(instance, "typeof state !== 'undefined' && state.sessions.length > 0 && !!state.views['s:0:1']")
        await evaluate(instance, "window.demoView = state.views['s:0:1'].activeView(); true")
        await until(instance, "demoView.draftReady")
        assert await evaluate(instance, "sideSearchIn") == 4
        ticks = "[...%s.querySelectorAll('.side-search-choice')].map(c => c.getAttribute('aria-checked')).join()" % panel
        assert await evaluate(instance, ticks) == "false,false,true"

        # the cross clears the words and starts the choices over at all three,
        # the caret staying in the box and the choices with it
        await click(field)
        await until(instance, "!%s.hidden && %s" % (panel, settled))
        await instance.call("Input.insertText", {"text": "mira"}, session=instance.page_session)
        await until(instance, rows + " === 0 && !!document.querySelector('#sess-groups .sess-empty')")
        await click("$('side-search-go')")
        await until(instance, rows + " === 5")
        assert await evaluate(instance, "%s.value === '' && document.activeElement === %s && !%s.hidden"
                              % (field, field, panel))
        assert await evaluate(instance, ticks) == "true,true,true"
        assert await evaluate(instance, "sideSearchIn === SIDE_SEARCH_ALL && lsGet(SIDE_SEARCH_KEY) === null")

        # Escape over words is the same clear; Escape on the empty box lets it
        # go, and the choices slide away with it
        await click(choice(1))
        await instance.call("Input.insertText", {"text": "mira"}, session=instance.page_session)
        await until(instance, rows + " === 0")
        await escape()
        assert await evaluate(instance, "%s.value === '' && document.activeElement === %s && !%s.hidden"
                              % (field, field, panel))
        assert await evaluate(instance, ticks) == "true,true,true"
        await escape()
        await until(instance, "%s.hidden && %s" % (panel, settled))
        assert await evaluate(instance, "(%s).getBoundingClientRect().height" % box) == 30

        # typing with the session list in hand
        row = "document.querySelector('#sess-groups .sess-item[data-session-key=\"0:1\"]')"
        typed = "({value: %s.value, caret: document.activeElement === %s, open: state.active})" % (field, field)

        async def keys(text, **extra):
            for char in text:
                event = {"key": char, "code": "Key" + char.upper(), "windowsVirtualKeyCode": ord(char.upper()), **extra}
                await instance.call("Input.dispatchKeyEvent", dict(event, type="keyDown", **(
                    {} if extra else {"text": char})), session=instance.page_session)
                await instance.call("Input.dispatchKeyEvent", dict(event, type="keyUp"), session=instance.page_session)

        opened = await evaluate(instance, "state.active")
        await click(row)
        assert await evaluate(instance, "state.selectedSession === '0:1' && document.activeElement !== %s" % field)
        await keys("a", modifiers=2)
        assert await evaluate(instance, typed) == {"value": "", "caret": False, "open": opened}, "a shortcut is no search"
        await keys("garden")
        assert await evaluate(instance, typed) == {"value": "garden", "caret": True, "open": opened}
        await until(instance, "!%s.hidden && %s" % (panel, settled))
        found = "[...document.querySelectorAll('#sess-groups .sess-item')].map(n => n.dataset.sessionKey)"
        assert await evaluate(instance, found) == ["0:3"]
        # another row pressed in that shorter list starts a new search
        await click("document.querySelector('#sess-groups .sess-item')")
        await keys("harbor")
        assert await evaluate(instance, typed) == {"value": "harbor", "caret": True, "open": opened}
        await until(instance, "%s.includes('0:1')" % found)
        # the list redrawn after the click has dropped the pressed row's focus
        await click("$('side-search-go')")
        await click(row)
        await evaluate(instance, "renderSidebar(); true")
        assert await evaluate(instance, "document.activeElement === document.body")
        await keys("ph")
        assert await evaluate(instance, typed) == {"value": "ph", "caret": True, "open": opened}
        await evaluate(instance, "clearSideSearch(); %s.blur(); true" % field)

        # a double-click opens the session, whose prompt box has the keys (the
        # page answers as a mouse would: headless Chromium reports none)
        await evaluate(instance, """window.sideSearchMedia=window.matchMedia;
            window.matchMedia=q=>q==='(hover:hover) and (pointer:fine)' ? {matches:true} : sideSearchMedia.call(window,q);
            true""")
        try:
            spot = await evaluate(instance, "(() => { const r = %s.getBoundingClientRect();"
                                  " return {x: r.left + r.width / 2, y: r.top + 12}; })()" % row)
            for count in (1, 2):
                for kind in ("mousePressed", "mouseReleased"):
                    await instance.call("Input.dispatchMouseEvent", dict(spot, type=kind, button="left", clickCount=count),
                                        session=instance.page_session)
            await until(instance, "state.active === 's:0:1' && document.activeElement === demoView.composer.ta")
            await keys("ph")
            assert await evaluate(instance, "demoView.composer.ta.value.endsWith('ph') && %s.value === ''" % field)
        finally:
            await evaluate(instance, "window.matchMedia=sideSearchMedia; delete window.sideSearchMedia;"
                                     "demoView.composer.set('', true); document.activeElement.blur(); true")

        # a tap in the phone's drawer opens it too, and leaves the closed drawer be
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True}, session=instance.page_session)
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1},
                            session=instance.page_session)
        try:
            await evaluate(instance, "openDrawer(); true")
            await until(instance, "(() => { const r=%s.getBoundingClientRect(); return r.left>=0 && r.right<=innerWidth; })()" % row)
            spot = await evaluate(instance, "(() => { const r = %s.getBoundingClientRect();"
                                  " return {x: r.left + r.width / 2, y: r.top + 12}; })()" % row)
            await instance.call("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [spot]},
                                session=instance.page_session)
            await instance.call("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []},
                                session=instance.page_session)
            await until(instance, "!$('app').classList.contains('side-open')")
            await keys("ph")
            assert await evaluate(instance, typed) == {"value": "", "caret": False, "open": "s:0:1"}
        finally:
            await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": False}, session=instance.page_session)
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    finally:
        await evaluate(instance, "lsDel(SIDE_SEARCH_KEY); true")
    print("PASS: the quick search's choices slide out inside its border on a real click, spread from the text's "
          "column to the same inset at either width in both themes, keep the caret and filter at once, never "
          "leave nothing, stay while words are in the box, go with it when left empty, are kept by the browser and "
          "start over at all three when the cross or Escape clears the search; real keys after a click on a session "
          "row start a new search in it, the list redrawn or not, and go to the prompt box once the session is opened",
          flush=True)


async def session_mention_checks(instance):
    await evaluate(instance, "demoView.composer.set('', true); demoView.composer.ta.focus(); true")
    await type_text(instance, "@Session-P")
    await until(instance, "demoView.composer.mentionSession?.data?.sessions.length > 0")
    found = await evaluate(instance, "demoView.composer.mention.items.filter(i=>i.kind==='session-select').map(i=>i.label)")
    assert found == ["Phone navigation"], found
    await type_text(instance, "ho")
    found = await evaluate(instance, "demoView.composer.mention.items.filter(i=>i.kind==='session-select').map(i=>i.label)")
    assert found == ["Phone navigation"], found
    await evaluate(instance, """(() => {
        const c=demoView.composer;
        c.applyMention(c.mention.items.find(i=>i.kind==='session-select'));
        c.applyMention(c.mention.items.find(i=>i.kind==='session-insert'));
    })()""")
    value = await evaluate(instance, "demoView.composer.ta.value")
    assert re.fullmatch(r"@Session-Phone-navigation-[A-Z0-9]{4} ", value), value
    # the session typed in is listed too, first and marked, for its agent to
    # read its own history
    await evaluate(instance, "demoView.composer.set('', true); demoView.composer.hideMention(); true")
    await type_text(instance, "@Session-")
    await until(instance, "demoView.composer.mentionSession?.data?.sessions.length > 0")
    first = await evaluate(instance, """(() => { const row = demoView.composer.mention.items
        .find(i => i.kind === 'session-select'); return [row.label, row.hint]; })()""")
    assert first[0] == "Harbor dashboard" and first[1].startswith("this session · "), first
    await evaluate(instance, "demoView.composer.set('', true); demoView.composer.hideMention(); true")
    # Rendered links resolve the alias through the real HTTP endpoint.
    await evaluate(instance, """(() => {
        const node=document.createElement('div');
        decorateMentionsInto(node,'@Session-Release-checklist-A7K2');
        window.shortMentionTest=node.firstChild;
    })()""")
    assert await evaluate(instance, "shortMentionTest.getAttribute('role')") == "link"
    await evaluate(instance, "shortMentionTest.onclick()")
    await until(instance, "!!state.views['s:0:2']")
    await evaluate(instance, "closeTab('s:0:2'); activateTab('s:0:1'); delete window.shortMentionTest; true")
    print("PASS: typed session-name prefixes, short insertion and clickable transcript references", flush=True)


async def workspace_move_checks(instance, capture=False):
    dialogs = [("scratch", "modalMoveWorkspace(0, {id: 999, name: 'Harbor sketch', workspace_kind: 'temporary'}); true",
                "/home/mira/projects/harbor"),
               ("project", "modalMoveWorkspace(0, {...findSessionMeta(0, 1), cwd: '/home/mira/projects/' + "
                           "'harbor-dashboard-with-a-long-folder-name/web/client'}); true",
                "/home/mira/archive/harbor-dashboard-with-a-long-folder-name")]
    for kind, opener, destination in dialogs:
        await evaluate(instance, opener)
        try:
            for width, height, name in [(1440, 900, 'desktop'), (390, 844, 'phone'), (320, 640, 'narrow')]:
                await instance.call('Emulation.setDeviceMetricsOverride', {
                    'width': width, 'height': height, 'deviceScaleFactor': 2 if width < 900 else 1,
                    'mobile': width < 900}, session=instance.page_session)
                for theme in ('dark', 'light'):
                    await evaluate(instance, "applyTheme(%s); document.querySelector('#move-cwd').value=%s; "
                                   "document.querySelector('#move-cwd').blur(); true" % (
                                       json.dumps(theme), json.dumps(destination)))
                    await asyncio.sleep(.2)
                    assert await evaluate(instance, """(() => {
                        const m=document.querySelector('.modal'), go=m.querySelector('#move-go');
                        const r=m.getBoundingClientRect(), b=go.getBoundingClientRect();
                        const subject=m.querySelector('.modal-subject');
                        const s=subject ? subject.getBoundingClientRect() : r;
                        return m.scrollWidth<=m.clientWidth && r.left>=0 && r.right<=innerWidth &&
                            b.left>=r.left && b.right<=r.right && go.form!==null &&
                            s.left>=r.left && s.right<=r.right;
                    })()"""), (kind, width, theme)
                    if capture:
                        shot=await instance.call('Page.captureScreenshot', {'format':'png'}, session=instance.page_session)
                        (BASE/'data'/('workspace-move-'+kind+'-'+name+'-'+theme+'.png')).write_bytes(base64.b64decode(shot['data']))
            if kind == "project":
                # The path to edit arrives whole and selected, the list closed.
                await instance.call('Emulation.setDeviceMetricsOverride', {
                    'width': 1440, 'height': 900, 'deviceScaleFactor': 1, 'mobile': False},
                    session=instance.page_session)
                await evaluate(instance, "document.querySelector('#move-cancel').click(); "
                               "modalMoveWorkspace(0, findSessionMeta(0, 1)); true")
                assert await evaluate(instance, """(() => {
                    const input=document.querySelector('#move-cwd'), list=document.querySelector('.modal .dirpick');
                    return document.activeElement===input && input.value===findSessionMeta(0, 1).cwd &&
                        input.selectionStart===0 && input.selectionEnd===input.value.length &&
                        list.classList.contains('hidden') &&
                        /work in this folder too|works in this folder too|The conversation stays/
                            .test(document.querySelector('.move-note').textContent);
                })()""")
                # A note under an open folder list keeps the gap it keeps under its field.
                closed_gap = await evaluate(instance, """(() => {
                    const input=document.querySelector('#move-cwd'), note=document.querySelector('.move-note');
                    return note.getBoundingClientRect().top - input.getBoundingClientRect().bottom;
                })()""")
                await evaluate(instance, "const i=document.querySelector('#move-cwd'); i.value='/'; "
                               "i.dispatchEvent(new Event('input')); true")
                await until(instance, "!document.querySelector('.modal .dirpick').classList.contains('hidden') && "
                                      "document.querySelectorAll('.modal .dirpick button').length > 1")
                open_gap = await evaluate(instance, """(() => {
                    const list=document.querySelector('.modal .dirpick'), note=document.querySelector('.move-note');
                    return note.getBoundingClientRect().top - list.getBoundingClientRect().bottom;
                })()""")
                assert 5.5 <= open_gap <= 6.5 and abs(open_gap - closed_gap) < 1.5, (open_gap, closed_gap)
        finally:
            await evaluate(instance, "document.querySelector('#move-cancel').click(); applyTheme('dark'); true")
    print('PASS: scratch and project move dialogs fit desktop and phones in both themes; the project path '
          'arrives selected and a note keeps its gap under an open folder list', flush=True)


async def message_reuse_checks(instance):
    await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
        "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    # Pipe-driven headless Chromium reports hover:none. Enable the desktop
    # media branch in the fixture while exercising its actual :hover rules.
    await evaluate(instance, """window.reuseHoverRules=[...document.styleSheets].flatMap(s=>[...s.cssRules])
        .filter(r=>r.media && r.conditionText==='(hover: hover)');
        reuseHoverRules.forEach(r=>r.media.mediaText='all');
        window.reuseNode=demoView.buildEventNode({kind:'user',data:{text:'Earlier message'}});
        demoView.inner.appendChild(reuseNode); reuseNode.scrollIntoView({block:"center",behavior:"instant"}); true""")
    try:
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0}, session=instance.page_session)
        await asyncio.sleep(.3)
        layout = await evaluate(instance, """(() => {
            const reuse=reuseNode.querySelector('.user-reuse'), copy=reuseNode.querySelector('.user-copy');
            const r=reuse.getBoundingClientRect(), c=copy.getBoundingClientRect();
            return {hidden:getComputedStyle(reuse).opacity==='0', left:r.right<c.left,
                x:r.x+r.width/2,y:r.y+r.height/2};
        })()""")
        assert layout["hidden"] and layout["left"], layout
        assert await evaluate(instance, "document.elementFromPoint(%s,%s)===reuseNode.querySelector('.user-reuse') || reuseNode.querySelector('.user-reuse').contains(document.elementFromPoint(%s,%s))" % (layout["x"], layout["y"], layout["x"], layout["y"])), layout
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": layout["x"], "y": layout["y"]}, session=instance.page_session)
        await until(instance, "getComputedStyle(reuseNode.querySelector('.user-reuse')).opacity==='1'")
        for draft in ("", "Existing draft\nsecond line"):
            result = await evaluate(instance, """(() => {
                const c=demoView.composer; c.set(%s);
                reuseNode.querySelector('.user-reuse').click();
                return {text:c.ta.value, start:c.ta.selectionStart, end:c.ta.selectionEnd,
                    focused:document.activeElement===c.ta};
            })()""" % json.dumps(draft))
            prefix = "Earlier message" + ("\n\n" if draft else "")
            assert result == {"text": prefix + draft, "start": len(prefix),
                              "end": len(prefix + draft), "focused": True}, result
    finally:
        await evaluate(instance, "reuseNode.remove(); delete window.reuseNode; reuseHoverRules.forEach(r=>r.media.mediaText='(hover: hover)'); delete window.reuseHoverRules; demoView.composer.set(''); true")
    print("PASS: message reuse is hidden until hover, sits left of Copy, focuses the composer and selects only the previous draft", flush=True)


async def spell_check_checks(instance, capture=False):
    """The bundled dictionary, the marks and autocorrect in a real browser."""
    await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
        "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    keys = [{"type": "keyDown", "text": ch, "unmodifiedText": ch,
             "key": ch, "windowsVirtualKeyCode": ord(ch.upper())} for ch in "teh "]

    async def press(text):
        for ch in text:
            code = ord(ch.upper())
            await instance.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": ch,
                "unmodifiedText": ch, "key": ch, "windowsVirtualKeyCode": code},
                session=instance.page_session)
            await instance.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": ch,
                "windowsVirtualKeyCode": code}, session=instance.page_session)

    async def click(x, y):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y,
                "button": "left", "clickCount": 1}, session=instance.page_session)

    try:
        # The console's own boxes never hand their text to the browser's checker.
        assert await evaluate(instance, """(() => {
            const ta = demoView.composer.ta;
            return ta.getAttribute('spellcheck') === 'false' &&
                ta.getAttribute('autocorrect') === 'off' && ta.spellcheck === false;
        })()""")
        await evaluate(instance, "setSpellPref('check', true); true")
        await until(instance, "!!spellDictionary.data")
        # It came over the wire as the gzip sibling aiohttp serves beside it.
        transfer = await evaluate(instance, """(() => {
            const entry = performance.getEntriesByType('resource')
                .find(item => item.name.endsWith('/static/dict/en.txt'));
            return entry ? {encoded: entry.encodedBodySize, decoded: entry.decodedBodySize} : null;
        })()""")
        assert transfer and transfer["decoded"] > 1000000, transfer
        assert transfer["encoded"] * 2 < transfer["decoded"], transfer

        # The marks are laid out exactly where the words are: on the field's
        # scrollport (its box less the scrollbar, which takes its width from
        # the text once a prompt overflows), with the same metrics, the same
        # wrapping and the same scroll. Every paragraph of the text is built
        # to end just past the field's edge and just short of the field's
        # full width, so a layer as wide as the whole field - which once
        # stood a line short of the text per paragraph and, scrolled to the
        # end, hung every mark that far below its word - would fail `wraps`
        # and `bottom`; `exposes` says the text has that shape first.
        layout = await evaluate(instance, """(() => {
            const c = demoView.composer, ta = c.ta;
            const ts = getComputedStyle(ta);
            /* the text's height wrapped in the field's own metrics at a width */
            const wrapped = (text, width) => {
              const mirror = document.createElement('div');
              for (const prop of CARET_MIRROR_STYLES) mirror.style[prop] = ts[prop];
              mirror.style.cssText += ';position:absolute;top:0;left:-9999px;visibility:hidden;' +
                'white-space:pre-wrap;overflow-wrap:break-word;box-sizing:border-box;width:' +
                width + 'px';
              mirror.textContent = text + '\\n';
              document.body.appendChild(mirror);
              const height = mirror.getBoundingClientRect().height;
              mirror.remove();
              return height;
            };
            /* the field at its full height carries the scrollbar */
            c.set('x\\n'.repeat(40));
            const inner = ta.clientWidth, outer = ta.offsetWidth;
            const one = wrapped('x', inner);
            const pool = ['teh', 'quick', 'brown', 'fox', 'jumpd', 'over', 'the', 'lazy', 'dog', 'sentance'];
            const bad = ['teh', 'jumpd', 'sentance'];
            const paragraphs = [];
            let next = 0, shaped = true;
            for (let i = 0; i < 14; i++) {
              /* words while they fit the field's line, then single letters -
                 which the checker never marks - until one no longer does */
              let line = pool[next++ % pool.length];
              for (;;) {
                const longer = line + ' ' + pool[next % pool.length];
                if (wrapped(longer, inner) > one) break;
                line = longer;
                next++;
              }
              while (wrapped(line + ' i', inner) === one) line += ' i';
              line += ' i';
              /* past the field's edge, within the layer's former width */
              if (wrapped(line, inner) === one || wrapped(line, outer) !== one) shaped = false;
              paragraphs.push(line);
            }
            const text = paragraphs.join('\\n');
            c.set(text);
            c.spellDraw(true);
            const layer = c.box.querySelector('.spell-layer');
            ta.scrollTop = 0;
            ta.dispatchEvent(new Event('scroll'));
            const marks = [...layer.querySelectorAll('.sp-bad')];
            const box = ta.getBoundingClientRect(), mine = layer.getBoundingClientRect();
            const ls = getComputedStyle(layer);
            const same = ['fontFamily','fontSize','lineHeight','letterSpacing','paddingTop',
                          'paddingLeft','paddingRight','paddingBottom','textBoxTrim','textBoxEdge']
                .every(prop => ts[prop] === ls[prop]);
            const first = marks[0].getBoundingClientRect();
            const last = marks[marks.length - 1].getBoundingClientRect();
            ta.scrollTop = ta.scrollHeight;
            ta.dispatchEvent(new Event('scroll'));
            const bottom = ta.scrollTop > 40 && layer.scrollTop === ta.scrollTop;
            ta.scrollTop = 40;
            ta.dispatchEvent(new Event('scroll'));
            return {words: marks.map(node => node.textContent),
                expected: text.split(/\\s+/).filter(word => bad.includes(word)), same,
                /* the scrollbar takes its width from the text here, and every
                   paragraph wraps into one more line for it */
                gutter: inner < outer && ta.clientWidth === inner,
                shaped, exposes: wrapped(text, outer) < wrapped(text, inner),
                /* the layer is the field's client box, not its border box */
                aligned: Math.abs(mine.x - (box.x + ta.clientLeft)) < .5 &&
                    Math.abs(mine.y - (box.y + ta.clientTop)) < .5 &&
                    Math.abs(mine.width - ta.clientWidth) < .5 &&
                    Math.abs(mine.height - ta.clientHeight) < .5,
                inside: first.width > 0 && first.height > 0 &&
                    first.top >= box.top - .5 && first.left >= box.left - .5 &&
                    first.bottom <= box.bottom + .5,
                /* the same text, wrapped into the same lines, to the pixel */
                wraps: ta.scrollHeight === layer.scrollHeight && ta.scrollHeight > ta.clientHeight,
                lines: last.top > first.top + 4,
                decoration: ls.textDecorationLine === 'none' &&
                    getComputedStyle(marks[0]).textDecorationLine.includes('underline') &&
                    getComputedStyle(marks[0]).textDecorationStyle === 'wavy',
                hidden: ls.color === 'rgba(0, 0, 0, 0)',
                /* the field paints over the layer: positioned, and after it */
                under: layer.nextElementSibling === ta && ts.position === 'relative',
                /* and the layer reaches the field's last scroll position */
                bottom,
                scrolled: ta.scrollTop > 0 && layer.scrollTop === ta.scrollTop,
                clipped: ls.overflow === 'hidden'};
        })()""")
        assert layout["words"] == layout["expected"] and len(layout["words"]) > 20, layout
        assert layout["gutter"] and layout["shaped"] and layout["exposes"], layout
        assert layout["same"] and layout["aligned"] and layout["inside"], layout
        assert layout["wraps"] and layout["lines"], layout
        assert layout["decoration"] and layout["hidden"] and layout["under"], layout
        assert layout["bottom"] and layout["scrolled"] and layout["clipped"], layout
        if capture:
            shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                       session=instance.page_session)
            (BASE / "data" / "spell-marks.png").write_bytes(base64.b64decode(shot["data"]))
        # A pane split down the middle gives the field a fractional width, and
        # the browser breaks its lines at exactly that width while clientWidth
        # reports it rounded. A run of one narrow letter, broken wherever the
        # edge falls, tells the two apart: the box widths are tried until one
        # wraps the run differently at the exact and the rounded width, and
        # the layer must then stand on the exact one.
        fraction = await evaluate(instance, """(() => {
            const c = demoView.composer, ta = c.ta;
            const ts = getComputedStyle(ta);
            const wrapped = (text, width) => {
              const mirror = document.createElement('div');
              for (const prop of CARET_MIRROR_STYLES) mirror.style[prop] = ts[prop];
              mirror.style.cssText += ';position:absolute;top:0;left:-9999px;visibility:hidden;' +
                'white-space:pre-wrap;overflow-wrap:break-word;box-sizing:border-box;width:' +
                width + 'px';
              mirror.textContent = text + '\\n';
              document.body.appendChild(mirror);
              const height = mirror.getBoundingClientRect().height;
              mirror.remove();
              return height;
            };
            const run = 'i'.repeat(4000);
            c.box.style.maxWidth = 'none';
            let found = null;
            for (const width of [896.5, 897.5, 898.5, 896.25, 897.25, 898.25, 896.75, 897.75, 898.75]) {
              c.box.style.width = width + 'px';
              c.set(run);
              const exact = ta.getBoundingClientRect().width - (ta.offsetWidth - ta.clientWidth);
              if (exact !== ta.clientWidth && wrapped(run, exact) !== wrapped(run, ta.clientWidth)) {
                found = {width, exact, rounded: ta.clientWidth};
                break;
              }
            }
            let result = {found};
            if (found) {
              c.spellDraw(true);
              const layer = c.box.querySelector('.spell-layer');
              const mine = layer.getBoundingClientRect(), box = ta.getBoundingClientRect();
              ta.scrollTop = ta.scrollHeight;
              ta.dispatchEvent(new Event('scroll'));
              result = {found, gutter: ta.clientWidth < ta.offsetWidth,
                exact: Math.abs(mine.width - found.exact) < 1 / 64 &&
                    Math.abs(mine.x - box.x) < 1 / 64 && Math.abs(mine.y - box.y) < 1 / 64,
                wraps: ta.scrollHeight === layer.scrollHeight && ta.scrollHeight > ta.clientHeight,
                bottom: ta.scrollTop > 40 && layer.scrollTop === ta.scrollTop};
            }
            c.box.style.width = '';
            c.box.style.maxWidth = '';
            c.set('');
            return result;
        })()""")
        assert fraction["found"] and fraction["gutter"], fraction
        assert fraction["exact"] and fraction["wraps"] and fraction["bottom"], fraction

        # A ctrl+j moves every line after it down and grows the box under it.
        # The marks go with their words in the same tick: the debounced scan is
        # taken away first, so nothing but the edit itself can have moved them.
        await evaluate(instance, """(() => {
            const c = demoView.composer, ta = c.ta;
            c.set('Teh quick brown fox jumpd over the lazy dog.');
            c.spellDraw(true);
            const layer = c.box.querySelector('.spell-layer');
            const top = ta.getBoundingClientRect().top;
            window.__before = [...layer.querySelectorAll('.sp-bad')]
                .map(node => node.getBoundingClientRect().top - top + ta.scrollTop);
            c.spellPaint = () => {};       // the scan is out of the picture
            ta.focus();
            ta.setSelectionRange(3, 3);
            return true;
        })()""")
        for phase in ("rawKeyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": phase, "modifiers": 2,
                "key": "j", "code": "KeyJ", "windowsVirtualKeyCode": 74},
                session=instance.page_session)
        broke = await evaluate(instance, """(() => {
            const c = demoView.composer, ta = c.ta;
            const layer = c.box.querySelector('.spell-layer');
            const box = ta.getBoundingClientRect(), mine = layer.getBoundingClientRect();
            const marks = [...layer.querySelectorAll('.sp-bad')];
            const now = marks.map(node =>
                node.getBoundingClientRect().top - box.top + ta.scrollTop);
            const line = parseFloat(getComputedStyle(ta).lineHeight);
            const was = window.__before;
            return {value: ta.value, words: marks.map(node => node.textContent),
                text: layer.textContent,
                aligned: Math.abs(mine.x - (box.x + ta.clientLeft)) < .5 &&
                    Math.abs(mine.y - (box.y + ta.clientTop)) < .5 &&
                    Math.abs(mine.width - ta.clientWidth) < .5 &&
                    Math.abs(mine.height - ta.clientHeight) < .5,
                wraps: ta.scrollHeight === layer.scrollHeight,
                stayed: Math.abs(now[0] - was[0]) < 1,
                shifted: Math.abs((now[1] - was[1]) - line) < 1};
        })()""")
        assert broke["value"] == "Teh\n quick brown fox jumpd over the lazy dog.", broke
        assert broke["words"] == ["Teh", "jumpd"] and broke["text"].startswith("Teh\n"), broke
        assert broke["aligned"] and broke["wraps"], broke
        assert broke["stayed"] and broke["shifted"], broke
        await evaluate(instance, "delete demoView.composer.spellPaint; true")

        # A word still being typed is not marked; the space that ends it, or the
        # caret leaving it, is what earns the underline.
        await evaluate(instance, "demoView.composer.set(''); demoView.composer.ta.focus(); true")
        await press("woord")
        await until(instance, "demoView.composer.ta.value === 'woord'")
        await asyncio.sleep(.4)
        assert await evaluate(instance, "!demoView.composer.box.querySelector('.sp-bad')"), \
            "the word under the fingers carries no mark"
        await press(" ")
        await until(instance, "demoView.composer.box.querySelector('.sp-bad')?.textContent === 'woord'")
        await press("hhigh")
        await asyncio.sleep(.4)
        assert await evaluate(instance, "demoView.composer.box.querySelectorAll('.sp-bad').length === 1")
        for phase in ("rawKeyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": phase, "key": "Home",
                "code": "Home", "windowsVirtualKeyCode": 36}, session=instance.page_session)
        await until(instance, "demoView.composer.box.querySelectorAll('.sp-bad').length === 2")

        # Autocorrect, typed on a real keyboard, and taken back by a real undo.
        await evaluate(instance, "setSpellPref('correct', true); demoView.composer.set(''); "
                                 "demoView.composer.ta.focus(); true")
        for event in keys:
            await instance.call("Input.dispatchKeyEvent", {**event}, session=instance.page_session)
            await instance.call("Input.dispatchKeyEvent",
                {"type": "keyUp", "key": event["key"],
                 "windowsVirtualKeyCode": event["windowsVirtualKeyCode"]},
                session=instance.page_session)
        await until(instance, "demoView.composer.ta.value === 'the '")
        assert await evaluate(instance, "demoView.composer.ta.selectionStart === 4")
        for phase in ("rawKeyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": phase, "modifiers": 2,
                "key": "z", "code": "KeyZ", "windowsVirtualKeyCode": 90},
                session=instance.page_session)
        await until(instance, "demoView.composer.ta.value.startsWith('teh')")
        assert await evaluate(instance, "demoView.composer.spellRefused.has('teh')")
        # And the phone keyboard's gesture: backspace, straight after a
        # correction typed on a real keyboard, gives the typed word back.
        await evaluate(instance, "demoView.composer.spellRefused.clear(); "
                                 "demoView.composer.set(''); demoView.composer.ta.focus(); true")
        for event in keys:
            await instance.call("Input.dispatchKeyEvent", {**event}, session=instance.page_session)
            await instance.call("Input.dispatchKeyEvent",
                {"type": "keyUp", "key": event["key"],
                 "windowsVirtualKeyCode": event["windowsVirtualKeyCode"]},
                session=instance.page_session)
        await until(instance, "demoView.composer.ta.value === 'the '")
        for phase in ("rawKeyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": phase, "key": "Backspace",
                "code": "Backspace", "windowsVirtualKeyCode": 8},
                session=instance.page_session)
        await until(instance, "demoView.composer.ta.value === 'teh '")
        assert await evaluate(instance, "demoView.composer.ta.selectionStart === 4"), \
            "the caret carries on where the typist left it"
        assert await evaluate(instance, "demoView.composer.spellRefused.has('teh')")
        await until(instance, "demoView.composer.box.querySelector('.sp-bad')?.textContent === 'teh'")
        # a second backspace is an ordinary backspace again
        for phase in ("rawKeyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": phase, "key": "Backspace",
                "code": "Backspace", "windowsVirtualKeyCode": 8},
                session=instance.page_session)
        await until(instance, "demoView.composer.ta.value === 'teh'")

        # The word the writer restored is neither corrected nor marked again.
        await evaluate(instance, """(() => { const c = demoView.composer;
            c.set(''); c.ta.value = 'teh'; c.ta.selectionStart = c.ta.selectionEnd = 3;
            c.ta.dispatchEvent(new InputEvent('input', {inputType:'insertText', data:'h'}));
            c.ta.value = 'teh '; c.ta.selectionStart = c.ta.selectionEnd = 4;
            c.ta.dispatchEvent(new InputEvent('input', {inputType:'insertText', data:' '}));
            return true; })()""")
        assert await evaluate(instance, "demoView.composer.ta.value === 'teh '")

        # The suggestion menu on a marked word, and the tools menu behind the
        # two switches, are ordinary console menus.
        await evaluate(instance, """(() => {
            const c = demoView.composer, ta = c.ta;
            c.set('a kittn here'); c.spellDraw(true);
            ta.selectionStart = ta.selectionEnd = 4;
            const spot = c.box.querySelector('.sp-bad').getBoundingClientRect();
            ta.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true,
                clientX: spot.x + spot.width / 2, clientY: spot.bottom}));
            return true;
        })()""")
        # the menu takes its place on the next frame, like every other float
        await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        menu = await evaluate(instance, """(() => {
            const open = document.querySelector('.choice-menu.dyn');
            if (!open) return null;
            const rect = open.getBoundingClientRect();
            const rows = [...open.querySelectorAll('.choice-option')].map(row => row.textContent);
            return {rows, fits: rect.left >= 8 && rect.top >= 8 &&
                rect.right <= innerWidth - 8 && rect.bottom <= innerHeight - 8};
        })()""")
        assert menu and menu["fits"], menu
        assert "kitten" in menu["rows"] and "Add to dictionary" in menu["rows"], menu
        # It takes the keys without the browser painting a focus ring around
        # it, and a click anywhere else - the prompt box included - closes it.
        spot = await evaluate(instance, """(() => {
            const open = document.querySelector('.choice-menu.dyn');
            const menu = open.getBoundingClientRect(), ta = demoView.composer.ta.getBoundingClientRect();
            const x = ta.right - 24, y = ta.top + ta.height / 2;
            const covered = x >= menu.left && x <= menu.right && y >= menu.top && y <= menu.bottom;
            return {focused: open.contains(document.activeElement),
                outline: getComputedStyle(open).outlineStyle, x, y, covered};
        })()""")
        assert spot["focused"] and spot["outline"] == "none" and not spot["covered"], spot
        await click(spot["x"], spot["y"])
        await until(instance, "!document.querySelector('.choice-menu.dyn')")
        await evaluate(instance, """(() => {
            const c = demoView.composer, ta = c.ta;
            ta.selectionStart = ta.selectionEnd = 4;
            const spot = c.box.querySelector('.sp-bad').getBoundingClientRect();
            ta.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true,
                clientX: spot.x + spot.width / 2, clientY: spot.bottom}));
            return true;
        })()""")
        await until(instance, "!!document.querySelector('.choice-menu.dyn')")
        picked = await evaluate(instance, """(() => {
            const rows = [...document.querySelectorAll('.choice-menu.dyn .choice-option')];
            rows.find(row => row.textContent === 'kitten').click();
            return demoView.composer.ta.value;
        })()""")
        assert picked == "a kitten here", picked
        tools = await evaluate(instance, """(() => {
            closeAllMenus(null);
            setSpellPref('check', false);
            demoView.composer.box.querySelector('.tools-open').click();
            const menu = document.querySelector('.choice-menu.dyn');
            const rows = [...menu.querySelectorAll('.menu-check')].map(row => [
                row.querySelector('.menu-check-label').textContent,
                row.getAttribute('aria-checked'), row.disabled]);
            const marks = demoView.composer.box.querySelector('.spell-layer');
            closeAllMenus(null);
            return {rows, marks: !!marks};
        })()""")
        assert tools["rows"][-2:] == [["Spell check", "false", False],
                                      ["Autocorrect", "false", True]], tools
        assert not tools["marks"], "switching the checker off clears the marks"
    finally:
        await evaluate(instance, """closeAllMenus(null); setSpellPref('check', true);
            setSpellPref('correct', false); demoView.composer.spellRefused.clear();
            demoView.composer.set(''); true""")
    print("PASS: bundled dictionary served compressed, marks aligned with the text it "
          "underlines, autocorrect typed and taken back by undo and by backspace, "
          "suggestion and tools menus", flush=True)


async def icon_alignment_checks(instance):
    """Measure rendered centers: font baselines and optical shims can look
    plausible in one screenshot but move the same icon in another row."""
    await evaluate(instance, """(() => {
        window.iconProbe=el('div');
        demoView.inner.appendChild(iconProbe);
        const names=[...Object.keys(TOOL_ICON_DRAWERS),'custom_tool','exec_command',
            'apply_patch','view_image','collab_agent'];
        for(const tool of names) for(const status of ['running','done','failed']) {
            const card=toolCardNode({tool,input:{command:'Check the dashboard layout'},
                is_error:status==='failed'},status!=='running');
            card.dataset.probe=tool+' '+status;
            iconProbe.appendChild(card);
        }
        iconProbe.appendChild(taskArchiveNode({name:'Layout review',outcome:'applied',
            turns:2,folded_at:1,entries:[]},1,0));
        return true;
    })()""")
    try:
        for width, height in [(1440, 900), (390, 844)]:
            for scale in (1, 2):
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": scale,
                    "mobile": width == 390}, session=instance.page_session)
                for theme in ("dark", "light"):
                    await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); true")
                    for opened in (False, True):
                        await evaluate(instance, """(() => {
                            for(const card of iconProbe.children)
                                card.classList.toggle('open',""" + json.dumps(opened) + """);
                            return true;
                        })()""")
                        await asyncio.sleep(.22)  # disclosure rotation has settled
                        result = await evaluate(instance, """(() => {
                            const failures=[]; let checked=0;
                            const center=n=>{const r=n.getBoundingClientRect();return r.top+r.height/2;};
                            const check=(mark,row,label)=>{
                                if(!mark || !row || !mark.getBoundingClientRect().height) return;
                                checked++;
                                const delta=center(mark)-center(row);
                                if(Math.abs(delta)>.05) failures.push({label,delta});
                            };
                            for(const head of iconProbe.querySelectorAll('.tool-head')) {
                                const name=head.parentNode.dataset.probe||'folded task';
                                for(const selector of ['.t-caret svg','.t-ico svg','.t-state'])
                                    check(head.querySelector(selector),head,name+' '+selector);
                                check(head.querySelector('.t-state svg, .t-state .spinner'),head,name+' status mark');
                                // Compare the visible chevron edge, including its stroke,
                                // with the icon's symmetric slot padding and the label.
                                // Equal flex gaps alone miss the arrow's empty SVG padding.
                                const arrow=head.querySelector('.t-caret svg');
                                const box=arrow.getBBox(), matrix=arrow.getScreenCTM();
                                const right=Math.max(...[box.x,box.x+box.width].flatMap(x=>
                                    [box.y,box.y+box.height].map(y=>new DOMPoint(x,y).matrixTransform(matrix).x)));
                                const stroke=parseFloat(getComputedStyle(arrow.firstElementChild).strokeWidth);
                                const edge=right+stroke/2*Math.hypot(matrix.a,matrix.c);
                                const icon=head.querySelector('.t-ico svg').getBoundingClientRect();
                                const label=head.querySelector('.t-name').getBoundingClientRect();
                                const before=icon.left-edge, after=label.left-icon.right;
                                if(Math.abs(before-after)>.05)
                                    failures.push({label:name+' horizontal spacing',before,after});
                            }
                            const pairs=[
                                ['.btn .btn-ico svg','.btn'], ['.icon-btn>svg','.icon-btn'],
                                ['.disclosure-toggle svg','.disclosure-toggle'],
                                ['.side-search-btn svg','.side-search-btn'],
                                ['.si-pin svg','.si-pin'], ['.si-git svg','.si-git'],
                                ['.si-notes svg','.si-notes'],
                                ['.t-close svg','.t-close'], ['.tab .t-dot svg','.t-dot'],
                                ['.composer-row .mini svg','.mini'],
                                ['.foot-node-act svg','.foot-node-act'],
                                ['.foot-engine-head>.foot-ico','.foot-engine-head'],
                                ['.si-row>.sess-dot','.si-row'],
                                ['.result-line svg','.result-line'],
                            ];
                            for(const [selector,parent] of pairs)
                                for(const mark of document.querySelectorAll(selector))
                                    check(mark,mark.closest(parent),selector);
                            return {checked,failures};
                        })()""")
                        assert result["checked"] >= 200, result
                        assert not result["failures"], (width, scale, theme, opened, result)
    finally:
        await evaluate(instance, "iconProbe.remove(); delete window.iconProbe; applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1,
            "mobile": False}, session=instance.page_session)
    print("PASS: tool, task, result, sidebar, tab and control icons share their row's "
          "vertical center; tool/task headers have equal spacing around the icon "
          "in both themes, desktop/phone, at 1x/2x", flush=True)


async def scrollbar_corner_checks(instance, capture=False):
    """Read the rendered pixels of every kind of rounded scroll box: a thumb
    parked at either end of its bar begins after the box's own radius, the
    box's background fills the corner it would have sat in, and a square
    pane's thumb still runs to the edge. Both bars, both themes, 1x/2x."""
    await evaluate(instance, """(() => {
        const lines=Array.from({length:80},(_,i)=>'        line '+(i+1)).join('\\n');
        const wide='        '+'wide '.repeat(120);
        window.sbProbe=el('div');
        sbProbe.style.cssText='position:fixed;left:24px;top:24px;width:320px;z-index:2147483647;'+
            'display:flex;flex-direction:column;gap:12px;background:var(--bg)';
        document.body.appendChild(sbProbe);
        const place=(node,probe,css,parent)=>{
            node.dataset.probe=probe; node.style.cssText+=';'+css;
            (parent||sbProbe).appendChild(node); return node;
        };
        place(el('textarea'),'textarea','height:96px;resize:none').value=lines;
        const md=el('div','md'); sbProbe.appendChild(md);
        const code=el('pre'); code.appendChild(el('code',null,wide));
        place(code,'code block','height:56px',md);
        const diff=el('div','task-review-diff'); diff.appendChild(el('div','box-lines',wide+'\\n'+lines));
        place(diff,'review diff','height:96px;min-height:0');
        const menu=place(el('div','choice-menu'),'choice menu',
            'position:static;height:96px;width:320px;max-width:none;animation:none;box-shadow:none');
        for(let i=1;i<=40;i++) menu.appendChild(el('div',null,'row '+i)).style.paddingLeft='24px';
        const modal=place(el('div','modal'),'modal','height:120px;box-shadow:none');
        modal.appendChild(el('div',null,lines)).style.cssText='white-space:pre;padding-left:24px';
        place(el('div','approval question',lines),'question',
            'height:96px;overflow:auto;white-space:pre;margin:0;width:320px;box-shadow:none');
        place(el('div',null,lines),'square pane',
            'height:96px;overflow:auto;white-space:pre;background:var(--panel2)');
        // Sampled from a screenshot of one box: the image is decoded in the
        // page, and every coordinate is a CSS pixel of the box's border box.
        window.sbSample=async(data,points)=>{
            const img=new Image(); img.src='data:image/png;base64,'+data; await img.decode();
            const canvas=document.createElement('canvas');
            canvas.width=img.width; canvas.height=img.height;
            const ctx=canvas.getContext('2d',{willReadFrequently:true});
            ctx.drawImage(img,0,0);
            const k=img.width/points.width;
            return points.list.map(([x,y])=>
                [...ctx.getImageData(Math.floor((x+.5)*k),Math.floor((y+.5)*k),1,1).data].slice(0,3));
        };
        window.sbColor=value=>{
            const swatch=sbProbe.appendChild(el('div'));
            swatch.style.background=value;
            const rgb=getComputedStyle(swatch).backgroundColor; swatch.remove();
            return rgb.match(/[\\d.]+/g).slice(0,3).map(Number);
        };
        return true;
    })()""")
    geometry = """(() => {
        const node=sbProbe.querySelector('[data-probe=%s]'), cs=getComputedStyle(node);
        const r=node.getBoundingClientRect();
        return {x:r.x,y:r.y,width:r.width,height:r.height,
            border:[cs.borderTopWidth,cs.borderRightWidth,cs.borderBottomWidth,cs.borderLeftWidth].map(parseFloat),
            radius:parseFloat(cs.borderTopLeftRadius),
            vertical:node.scrollHeight>node.clientHeight, horizontal:node.scrollWidth>node.clientWidth,
            thumb:sbColor('var(--scrollbar-thumb)')};
    })()"""
    close = lambda a, b: all(abs(p - q) <= 3 for p, q in zip(a, b))

    async def sample(geom, points):
        clip = {"x": geom["x"], "y": geom["y"], "width": geom["width"], "height": geom["height"], "scale": 1}
        shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": clip},
                                   session=instance.page_session)
        return await evaluate(instance, "sbSample(%s, %s)" % (
            json.dumps(shot["data"]), json.dumps({"width": geom["width"], "list": points})))

    async def bar_checks(name, geom, axis, parked, label):
        # A bar's own axis (0 = vertical, 1 = horizontal), its start and end
        # corners, and the thumb after the inset - the box's own radius -
        # mirrored through `at`.
        top, right, bottom, left = geom["border"]
        inset = geom["radius"]
        length = geom["height"] if axis == 0 else geom["width"]
        lead = top if axis == 0 else left
        trail = bottom if axis == 0 else right
        across = (geom["width"] - right - 5) if axis == 0 else (geom["height"] - bottom - 5)
        at = (lambda along: [across, along]) if axis == 0 else (lambda along: [along, across])
        inner = geom["radius"] - lead
        # rows/columns of the corner that lie inside the box's inner curve
        clear = int(math.ceil(inner - math.sqrt(max(inner * inner - (inner - 5) ** 2, 0)))) + 1 if inner > 0 else 0
        corner = list(range(lead + clear, lead + inset - 1)) if parked == "start" else \
            list(range(length - trail - inset + 1, length - trail - clear))
        thumb_at = lead + inset + 3 if parked == "start" else length - trail - inset - 4
        # the box's own background: the same row inside the left padding for a
        # vertical bar, the middle of the bar's own row for a horizontal one
        reference = (lambda along: [max(geom["radius"], 12), along]) if axis == 0 else \
            (lambda along: [geom["width"] // 2, across])
        points = [at(along) for along in corner] + [reference(along) for along in corner] + [at(thumb_at)]
        pixels = await sample(geom, points)
        seen = pixels[:len(corner)]
        expected = pixels[len(corner):2 * len(corner)]
        thumb = pixels[-1]
        for along, pixel, background in zip(corner, seen, expected):
            assert close(pixel, background), (label, name, parked, "corner", along, pixel, background)
        assert close(thumb, geom["thumb"]), (label, name, parked, "thumb", thumb_at, thumb, geom["thumb"])
        if corner:
            assert not close(thumb, expected[0]), (label, name, parked, "thumb is not the background", thumb)

    boxes = ("textarea", "code block", "review diff", "choice menu", "modal", "question", "square pane")
    try:
        for scale in (1, 2):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": scale, "mobile": False},
                session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); true")
                await asyncio.sleep(.4)  # colour transitions have settled
                label = "%dx %s" % (scale, theme)
                for name in boxes:
                    geom = await evaluate(instance, geometry % json.dumps(name))
                    assert all(float(geom[key]).is_integer() for key in ("x", "y", "width", "height")), (name, geom)
                    assert (geom["radius"] > 0) == (name != "square pane"), (name, geom)
                    axes = [axis for axis, has in ((0, geom["vertical"]), (1, geom["horizontal"])) if has]
                    assert axes, (name, geom)
                    for axis in axes:
                        for parked in ("start", "end"):
                            if parked == "end" and len(axes) == 2:
                                continue  # that end meets the other bar, not a corner
                            await evaluate(instance, """(() => {
                                const node=sbProbe.querySelector('[data-probe=%s]');
                                node[%s]=%s; return true;
                            })()""" % (json.dumps(name), json.dumps("scrollTop" if axis == 0 else "scrollLeft"),
                                       "0" if parked == "start" else "1e6"))
                            await asyncio.sleep(.05)
                            await bar_checks(name, geom, axis, parked, label)
                if capture and scale == 2:
                    geom = await evaluate(instance, geometry % json.dumps("textarea"))
                    await evaluate(instance, "sbProbe.querySelector('[data-probe=textarea]').scrollTop=0; true")
                    clip = {"x": geom["x"], "y": geom["y"], "width": geom["width"], "height": geom["height"], "scale": 2}
                    shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": clip},
                                               session=instance.page_session)
                    (BASE / "data" / ("scrollbar-corner-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
    finally:
        await evaluate(instance, "sbProbe.remove(); delete window.sbProbe; delete window.sbSample; delete window.sbColor; applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1,
            "mobile": False}, session=instance.page_session)
    print("PASS: a rounded scroll box's thumb starts after the box's radius at both ends of a "
          "vertical or horizontal bar (textarea, code block, review diff, choice menu, modal, question), "
          "the corner keeps the box's background, and a square pane's thumb runs to the edge, "
          "in both themes at 1x/2x", flush=True)


async def text_inset_checks(instance):
    """Read the rendered pixels of every kind of text box: the first line's
    letters stand as far below the top border, and the last line's baseline
    as far above the bottom one, as the text stands in from the left. A
    line box carries leading above and below its letters, so app.css trims
    it off the first and the last line and the padding above and below
    becomes the padding beside; where a font's letters then land is the
    font's own affair (the host's hinted mono renders its caps a pixel or
    two above their declared height, and a glyph has a side bearing), so
    every box is read against a trimmed line of its own text and font with
    no padding at all. The chat composer, with a typed line and with its
    placeholder alone - one trimmed line tall either way, the letters in the
    same place - and a textarea, a code block, the approval's command, the
    review diff and the Git sheet's list built from the console's own
    classes, at 1x/2x; then a one-line box of each kind sized by its text
    alone, which is the padding and a cap height tall with nothing to
    scroll, its letters as far from the bottom border as from the top."""
    assert await evaluate(instance, "CSS.supports('text-box', 'trim-both cap alphabetic')"), \
        "the host Chromium does not trim leading (text-box needs 133 or newer)"
    await evaluate(instance, """(() => {
        window.insetProbe=el('div');
        // room under the last child: a capture's margin never reaches past
        // the probe into whatever the page draws beneath it
        insetProbe.style.cssText='position:fixed;left:24px;top:24px;width:360px;z-index:2147483647;'+
            'display:flex;flex-direction:column;gap:14px;padding-bottom:24px;background:var(--bg)';
        document.body.appendChild(insetProbe);
        const place=(node,probe,css,parent)=>{
            node.dataset.probe=probe; node.style.cssText+=';'+css;
            (parent||insetProbe).appendChild(node); return node;
        };
        // Every scroll box holds its lines in one block, as the console
        // builds them: the code block's code, .box-lines, the list's groups.
        const lines=(box,cls,text)=>{ box.appendChild(el(cls==='code'?'code':'div',cls==='code'?null:cls,text)); return box; };
        place(el('textarea'),'textarea','height:96px;resize:none').value='Hello world\\nsecond line';
        const md=el('div','md'); insetProbe.appendChild(md);
        place(lines(el('pre'),'code','Hello world\\nsecond line'),'code block','height:56px',md);
        const approval=el('div','approval'); approval.style.cssText='margin:0;width:auto;max-width:none';
        insetProbe.appendChild(approval);
        place(lines(el('pre'),'box-lines','Hello world\\nsecond line'),'approval','',approval);
        place(lines(el('div','task-review-diff'),'box-lines','Hello world\\nsecond line'),'review diff','height:96px;min-height:0');
        const list=place(el('div','session-git-list'),'git list','');
        const group=list.appendChild(el('div','sgl-group'));
        group.appendChild(el('div','sgl-kind','Unstaged'));
        const rows=group.appendChild(el('div','sgl-rows'));
        rows.appendChild(el('span','sgl-what','modified')); rows.appendChild(el('span','sgl-path','README.md'));
        // One line of each kind, sized by that line alone: the height a
        // pinned box hides is the one a box holding a single line shows.
        const one=el('textarea'); one.rows=1;
        place(one,'one textarea','height:auto;min-height:0;resize:none;field-sizing:content').value='Hello world';
        const md1=el('div','md'); insetProbe.appendChild(md1);
        place(lines(el('pre'),'code','Hello world'),'one code block','',md1);
        const approval1=el('div','approval'); approval1.style.cssText='margin:0;width:auto;max-width:none';
        insetProbe.appendChild(approval1);
        place(lines(el('pre'),'box-lines','Hello world'),'one approval','',approval1);
        place(lines(el('div','task-review-files'),'box-lines','Hello world'),'one review files','min-height:0');
        const list1=place(el('div','session-git-list'),'one git list','');
        list1.appendChild(el('div','sgl-empty','Hello world'));
        // The reference: one trimmed line of the same text in the same font,
        // with no padding, on the probe's own background.
        window.insetReference=(source,text)=>{
            insetProbe.querySelectorAll('[data-probe=reference]').forEach(node=>node.remove());
            const cs=getComputedStyle(source), line=el('div',null,text);
            line.dataset.probe='reference';
            line.style.cssText='text-box:trim-both cap alphabetic;padding:0;border:0;margin:8px 0 8px 8px;'+
                'white-space:pre;width:max-content';
            for (const prop of ['fontFamily','fontSize','fontWeight','fontStyle','lineHeight',
                                'letterSpacing','textTransform','wordSpacing','color'])
                line.style[prop]=cs[prop];
            insetProbe.appendChild(line);
            return line;
        };
        // The capture around a node: its top-left corner and a margin,
        // snapped to whole pixels so the image's rows are the page's; a
        // box read to its bottom edge is captured whole.
        window.insetClip=(node,margin,whole)=>{
            const r=node.getBoundingClientRect();
            const clip={x:Math.floor(r.x-margin),y:Math.floor(r.y-margin),width:0,height:0};
            clip.width=Math.ceil(r.x+Math.min(r.width,80))-clip.x;
            clip.height=Math.ceil(r.y+(whole?r.height:Math.min(r.height,60))+margin)-clip.y;
            return clip;
        };
        // Where the ink starts inside a node, in CSS pixels from the inner
        // edge of its border (negative: above or left of it, which only the
        // unpadded reference can show), and where it ends above the inner
        // bottom edge: the capture is decoded in the page and scanned at
        // device resolution, a pixel counting as ink when it leaves the
        // background - the top padding row past the corner for a box, the
        // margin for the reference - and the corners outside the border's
        // curve left out.
        window.insetInk=async(data,node,margin,whole)=>{
            const r=node.getBoundingClientRect(), cs=getComputedStyle(node), clip=insetClip(node,margin,whole);
            const border=parseFloat(cs.borderTopWidth), inner=parseFloat(cs.borderTopLeftRadius)-border;
            const img=new Image(); img.src='data:image/png;base64,'+data; await img.decode();
            const canvas=document.createElement('canvas');
            canvas.width=img.width; canvas.height=img.height;
            const ctx=canvas.getContext('2d',{willReadFrequently:true});
            ctx.drawImage(img,0,0);
            const k=img.width/clip.width, step=1/k;
            const px=(x,y)=>[...ctx.getImageData(Math.floor(x*k),Math.floor(y*k),1,1).data].slice(0,3);
            const ox=r.x-clip.x+border, oy=r.y-clip.y+border, innerH=r.height-2*border;
            const bg=margin?px(1,1):px(ox+inner+6,oy+1);
            const inside=(dx,dy)=>{
                if (margin) return true;
                // a box off the device grid has its border snapped onto it:
                // the device pixel just inside the border edge is border
                if (dx<step||dy<step||dy>=innerH-step) return false;
                if (dx<inner&&(dy<inner||dy>=innerH-inner)) {   // a corner: only well inside the curve
                    const cx=inner-dx, cy=dy<inner?inner-dy:dy-(innerH-inner);
                    return cx*cx+cy*cy<(inner-1.5)*(inner-1.5);
                }
                return true;
            };
            const rows=whole?clip.height:Math.min(clip.height,oy+40);
            let top=null, left=null, bottom=null;
            for (let y=0;y<rows;y+=step) for (let x=0;x<Math.min(clip.width,ox+60);x+=step) {
                const dx=x-ox, dy=y-oy;
                if (!inside(dx,dy)) continue;
                const p=px(x,y);
                if (Math.abs(p[0]-bg[0])+Math.abs(p[1]-bg[1])+Math.abs(p[2]-bg[2])<=60) continue;
                if (top===null||dy<top) top=dy;
                if (left===null||dx<left) left=dx;
                if (bottom===null||innerH-(dy+step)<bottom) bottom=innerH-(dy+step);
            }
            // how far the box can actually scroll (scrollHeight is a
            // rounded integer, a fractional line's is a pixel too many)
            const held=node.scrollTop; node.scrollTop=1e6; const scrollable=node.scrollTop; node.scrollTop=held;
            return {top,left,bottom:whole?bottom:null,height:r.height,innerHeight:innerH,
                paddingTop:parseFloat(cs.paddingTop),paddingLeft:parseFloat(cs.paddingLeft),
                paddingBottom:parseFloat(cs.paddingBottom),trim:cs.textBoxTrim,edge:cs.textBoxEdge,scrollable};
        };
        return true;
    })()""")

    async def ink(node, margin=0, whole=False):
        clip = await evaluate(instance, "insetClip(%s, %d, %s)" % (node, margin, "true" if whole else "false"))
        shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": dict(clip, scale=1)},
                                   session=instance.page_session)
        return await evaluate(instance, "insetInk(%s, %s, %d, %s)" % (
            json.dumps(shot["data"]), node, margin, "true" if whole else "false"))

    async def reference(source, text):
        await evaluate(instance, "insetReference(%s, %s); true" % (source, json.dumps(text)))
        return await ink("insetProbe.querySelector('[data-probe=reference]')", 8, True)

    def landed(label, box, ref, top, left, bottom=None):
        # the letters stand exactly the padding from the border, once the
        # font's own rendering (the reference's offsets) is allowed for
        assert box["top"] is not None and box["left"] is not None, (label, box)
        assert abs(box["top"] - (top + ref["top"])) <= 1, (label, "top", box, ref, top)
        assert abs(box["left"] - (left + ref["left"])) <= 1, (label, "left", box, ref, left)
        if bottom is not None:
            assert box["bottom"] is not None, (label, box)
            assert abs(box["bottom"] - (bottom + ref["bottom"])) <= 1, (label, "bottom", box, ref, bottom)

    def trimmed(label, box):
        assert (box["trim"], box["edge"]) == ("trim-both", "cap alphabetic"), (label, box)
        assert box["paddingTop"] == box["paddingLeft"] == box["paddingBottom"], (label, box)

    # each box and the element whose font its first line is set in
    boxes = (("textarea", None), ("code block", "code"), ("approval", ".box-lines"),
             ("review diff", ".box-lines"), ("git list", ".sgl-kind"))
    ones = (("one textarea", None), ("one code block", "code"), ("one approval", ".box-lines"),
            ("one review files", ".box-lines"), ("one git list", ".sgl-empty"))
    try:
        for scale in (1, 2):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": scale, "mobile": False},
                session=instance.page_session)
            await asyncio.sleep(.2)
            for name, first in boxes:
                node = "insetProbe.querySelector('[data-probe=%s]')" % json.dumps(name)
                box = await ink(node)
                trimmed(name, box)
                source = node + (".querySelector(%s)" % json.dumps(first) if first else "")
                ref = await reference(source, "Unstaged" if first == ".sgl-kind" else "Hello world")
                landed("%dx %s" % (scale, name), box, ref, box["paddingTop"], box["paddingLeft"])
            # One line, the box sized by it: the padding above, the cap
            # height, the padding below and nothing more - so nothing to
            # scroll - with the baseline standing the padding above the
            # bottom border as the caps stand below the top one.
            for name, line in ones:
                node = "insetProbe.querySelector('[data-probe=%s]')" % json.dumps(name)
                box = await ink(node, 0, True)
                trimmed(name, box)
                ref = await reference(node + (".querySelector(%s)" % json.dumps(line) if line else ""), "Hello world")
                landed("%dx %s" % (scale, name), box, ref,
                       box["paddingTop"], box["paddingLeft"], box["paddingBottom"])
                assert abs(box["innerHeight"] - (box["paddingTop"] + box["paddingBottom"] + ref["height"])) < .5, \
                    (name, box, ref)
                assert box["scrollable"] < .5, (name, box)
            # The composer: its box's padding and its textarea's add up the
            # same above and beside, the last line's baseline stands the
            # textarea's bottom padding above its edge with nothing to
            # scroll, and an empty box is exactly one trimmed line tall with
            # the placeholder's letters where typed ones go.
            seen = {}
            for text in ("Hello world", ""):
                await evaluate(instance, "demoView.composer.set(%s); true" % json.dumps(text))
                await asyncio.sleep(.1)
                box = await ink("demoView.composer.box")
                field = await ink("demoView.composer.ta", 0, True)
                assert (field["trim"], field["edge"]) == ("trim-both", "cap alphabetic"), field
                top = box["paddingTop"] + field["paddingTop"]
                left = box["paddingLeft"] + field["paddingLeft"]
                assert top == left, (box, field)
                ref = await reference("demoView.composer.ta", "Hello world")
                landed("%dx composer %r" % (scale, text), box, ref, top, left)
                # the typed line's baseline stands the padding above the
                # field's bottom edge (the placeholder ends in a descender)
                landed("%dx composer field %r" % (scale, text), field, ref,
                       field["paddingTop"], field["paddingLeft"], field["paddingBottom"] if text else None)
                # one trimmed line: the reference's height plus the padding,
                # never the floor, and nothing to scroll
                minimum, line_height = await evaluate(instance, """(() => {
                    const cs=getComputedStyle(demoView.composer.ta);
                    return [parseFloat(cs.minHeight), parseFloat(cs.lineHeight)];
                })()""")
                assert minimum < field["height"], (minimum, field)
                assert abs(field["height"] - (field["paddingTop"] + field["paddingBottom"] + ref["height"])) < .5, \
                    (field, ref)
                assert ref["height"] < line_height, (field, ref)
                assert field["scrollable"] < .5, field
                seen[text] = (box["top"], box["left"], field["height"])
            # the same height, and the placeholder's letters where the typed
            # ones stand (its fainter grey gives up half a device pixel of
            # antialiasing at the top of a glyph)
            typed, empty = seen["Hello world"], seen[""]
            assert typed[2] == empty[2] and abs(typed[0] - empty[0]) <= .5 and \
                abs(typed[1] - empty[1]) <= 1, seen
    finally:
        await evaluate(instance, "insetProbe.remove(); delete window.insetProbe; delete window.insetReference; "
                       "delete window.insetClip; delete window.insetInk; demoView.composer.set(''); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1,
            "mobile": False}, session=instance.page_session)
    print("PASS: a text box's letters stand as far below the top border, and their baseline as far "
          "above the bottom one, as the text stands in from the left (the composer typed and empty, "
          "a textarea, a code block, the approval's command, the review diff, the Git sheet's list, "
          "and a one-line box of each kind sized by its text with nothing to scroll) at 1x/2x, and "
          "an empty composer is one trimmed line tall", flush=True)


async def queue_expand_checks(instance, capture=False):
    """Expanding the queue must not raise a horizontal scrollbar.

    `.queue-strip.expanded` only names overflow-y, and a lone overflow-y
    computes the other axis to auto; each row's cancel tap target reaches 6px
    past the strip, which is enough to paint a horizontal bar over "Show
    fewer" even when there is nothing to scroll vertically."""
    await evaluate(instance, """(() => {
        window.queueSaved={q:demoView.queued,held:demoView.held,
            paused:demoView.pausedQueue,open:demoView.queueOpen};
        window.queueFill=n=>{
            demoView.queueOpen=false;
            demoView.renderQueue(Array.from({length:n},(_,i)=>
                `queued prompt ${i+1} — a line long enough to run past the right edge of the strip`),
                [], [], demoView.queueRevision);
        };
        window.queueBars=()=>{
            const box=demoView.queueEl, css=getComputedStyle(box);
            return {expanded:box.classList.contains('expanded'),
                hbar:box.offsetHeight-box.clientHeight,
                vbar:box.offsetWidth-box.clientWidth,
                overflowX:css.overflowX, overflowY:css.overflowY,
                hOverflow:box.scrollWidth-box.clientWidth,
                vOverflow:box.scrollHeight-box.clientHeight,
                more:(box.querySelector('.q-more')||{}).textContent||''};
        };
        true;
    })()""")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            # Wait for the sidebar resize transition before measuring.
            await asyncio.sleep(.35)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                # A short queue: expanding it has nothing to scroll vertically,
                # so a horizontal bar would be the only one on screen.
                for rows, vertical in ((9, False), (60, True)):
                    await evaluate(instance, "queueFill(%d)" % rows)
                    await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                    collapsed = await evaluate(instance, "queueBars()")
                    assert collapsed["expanded"] is False, (name, theme, rows, collapsed)
                    assert collapsed["hbar"] == 0 and collapsed["vbar"] == 0, (name, theme, rows, collapsed)
                    assert collapsed["more"] == "+%d more" % (rows - 5), (name, theme, rows, collapsed)
                    # A real click on the real control, not a flag flip.
                    await evaluate(instance, "demoView.queueEl.querySelector('.q-more').click(); true")
                    await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                    open_ = await evaluate(instance, "queueBars()")
                    assert open_["expanded"] is True, (name, theme, rows, open_)
                    assert open_["more"] == "Show fewer", (name, theme, rows, open_)
                    assert open_["hbar"] == 0, (name, theme, rows, open_)
                    assert open_["overflowX"] != "auto", (name, theme, rows, open_)
                    # The cap still applies, and the vertical bar is the one
                    # the expanded strip is allowed to grow.
                    assert (open_["vOverflow"] > 0) is vertical, (name, theme, rows, open_)
                    assert (open_["vbar"] > 0) is vertical, (name, theme, rows, open_)
                    if capture and rows == 9 and width == 1440:
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                                   session=instance.page_session)
                        (BASE / "data" / ("queue-expanded-" + name + "-" + theme + ".png")).write_bytes(
                            base64.b64decode(shot["data"]))
                    # Collapsing again returns the "+N more" foot.
                    await evaluate(instance, "demoView.queueEl.querySelector('.q-more').click(); true")
                    back = await evaluate(instance, "queueBars()")
                    assert back["expanded"] is False and back["hbar"] == 0, (name, theme, rows, back)
    finally:
        await evaluate(instance, """demoView.queueOpen=queueSaved.open;
            demoView.renderQueue(queueSaved.q||[], queueSaved.held||[], queueSaved.paused||[],
                demoView.queueRevision);
            delete window.queueFill; delete window.queueBars; delete window.queueSaved;
            applyTheme('dark'); true""")
    print("PASS: expanding the queue raises no horizontal scrollbar on desktop or phone in "
          "either theme, with and without a vertical one, and Show fewer collapses it again", flush=True)


async def task_fold_checks(instance, name, theme):
    """A long background task ending, in real layout: one line in the tool
    head's own shape, with the caret in the head's column, on a card and
    alone. A real press opens it with nothing else on the row moving and the
    text wrapped under the label; another shuts it. A pane too narrow for the
    first line gives that up before the label starts to cut, and keeps the
    size whole."""
    probe = await evaluate(instance, """(() => {
        const card=demoView.toolCards['demo-background-completed'];
        const row=card.querySelector('.background-task');
        row.scrollIntoView({block:'center'});
        const box=n=>{const r=n.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,r:r.right};};
        const part=name=>row.querySelector('.task-update-'+name);
        const toolHead=card.querySelector('.tool-head');
        const alone=[...demoView.inner.children].find(n=>n.classList.contains('task-update-fold'));
        return {head:box(part('head')),toolHead:box(toolHead),row:box(row),alone:box(alone),
            aloneHead:box(alone.querySelector('.task-update-head')),
            caret:box(part('head').querySelector('.t-caret')),toolCaret:box(toolHead.querySelector('.t-caret')),
            caretTurn:getComputedStyle(part('head').querySelector('.t-caret svg')).transform,
            toolTurn:getComputedStyle(toolHead.querySelector('.t-caret svg')).transform,
            label:box(part('label')),first:box(part('first')),size:box(part('size')),
            cut:part('first').scrollWidth>part('first').clientWidth,
            oneLine:part('head').scrollHeight<=part('head').clientHeight+1,
            shut:getComputedStyle(part('text')).display,
            fontFirst:getComputedStyle(part('first')).fontFamily,
            sans:getComputedStyle(document.body).fontFamily};
    })()""")
    assert abs(probe["head"]["h"] - probe["toolHead"]["h"]) < .6, (name, theme, probe)
    assert abs(probe["caret"]["x"] - probe["toolCaret"]["x"]) < .1, (name, theme, probe)
    assert probe["caretTurn"] == probe["toolTurn"], (name, theme, probe)
    assert probe["oneLine"] and probe["cut"] and probe["shut"] == "none", (name, theme, probe)
    assert probe["fontFirst"] == probe["sans"], (name, theme, probe)
    assert probe["size"]["r"] <= probe["row"]["r"] - 10, (name, theme, probe)
    assert probe["aloneHead"]["h"] == probe["head"]["h"], (name, theme, probe)
    assert probe["alone"]["h"] <= probe["aloneHead"]["h"] + 2, (name, theme, probe)

    async def press(x, y):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(x=x, y=y, type=kind, button="left", clickCount=1),
                                session=instance.page_session)

    await press(probe["first"]["x"] + 8, probe["head"]["y"] + probe["head"]["h"] / 2)
    await asyncio.sleep(.4)   # the caret's turn
    opened = await evaluate(instance, """(() => {
        const card=demoView.toolCards['demo-background-completed'];
        const row=card.querySelector('.background-task');
        const part=name=>row.querySelector('.task-update-'+name);
        const box=n=>{const r=n.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,r:r.right};};
        const text=part('text');
        return {open:row.classList.contains('open'),expanded:part('head').getAttribute('aria-expanded'),
            cardOpen:card.classList.contains('open'),
            head:box(part('head')),label:box(part('label')),size:box(part('size')),first:box(part('first')),
            firstShown:getComputedStyle(part('first')).visibility,
            text:box(text),shown:getComputedStyle(text).display,
            fits:text.scrollWidth<=text.clientWidth+1 && row.scrollWidth<=row.clientWidth+1,
            turn:getComputedStyle(part('head').querySelector('.t-caret svg')).transform,
            toolTurn:getComputedStyle(card.querySelector('.tool-head .t-caret svg')).transform,
            lines:text.offsetHeight};
    })()""")
    assert opened["open"] and opened["expanded"] == "true" and not opened["cardOpen"], (name, theme, opened)
    for key in ("label", "size", "first"):
        assert opened[key]["x"] == probe[key]["x"] and opened[key]["w"] == probe[key]["w"], (name, theme, key, opened, probe)
    assert opened["firstShown"] == "hidden" and opened["shown"] == "block", (name, theme, opened)
    assert opened["fits"] and opened["lines"] > 24, (name, theme, opened)
    assert abs(opened["text"]["x"] + 27.45 - opened["label"]["x"]) < .1, (name, theme, opened)
    # The row's caret turns down; the shut card's above it stays turned.
    assert opened["turn"] == "matrix(1, 0, 0, 1, -1.75, 0)", (name, theme, opened)
    assert opened["toolTurn"] == probe["toolTurn"], (name, theme, opened)
    await press(opened["head"]["x"] + 20, opened["head"]["y"] + opened["head"]["h"] / 2)
    await asyncio.sleep(.4)
    assert await evaluate(instance, """(() => {
        const card=demoView.toolCards['demo-background-completed'];
        const row=card.querySelector('.background-task');
        // an open card leaves the shut row's caret as it was
        card.classList.add('open');
        const turned=getComputedStyle(row.querySelector('.t-caret svg')).transform;
        card.classList.remove('open');
        return !row.classList.contains('open') && turned===%s &&
            getComputedStyle(row.querySelector('.task-update-text')).display==='none';
    })()""" % json.dumps(probe["caretTurn"])), (name, theme)

    # A pane narrower than the label and size together: the first line goes
    # first, the label cuts next and the size stays whole inside the row.
    narrow = await evaluate(instance, """(() => {
        const inner=demoView.inner, saved=inner.style.width;
        const row=demoView.toolCards['demo-background-completed'].querySelector('.background-task');
        const part=name=>row.querySelector('.task-update-'+name);
        const read=()=>({first:part('first').getBoundingClientRect().width,
            label:part('label').getBoundingClientRect().width,
            labelCut:part('label').scrollWidth>part('label').clientWidth,
            sizeRight:part('size').getBoundingClientRect().right,
            sizeWhole:part('size').scrollWidth<=part('size').clientWidth,
            rowRight:row.getBoundingClientRect().right,
            fits:part('head').scrollWidth<=part('head').clientWidth+1});
        inner.style.width='330px';
        const roomy=read();
        inner.style.width='200px';
        const tight=read();
        inner.style.width=saved;
        return {roomy,tight};
    })()""")
    assert not narrow["roomy"]["labelCut"], (name, theme, narrow)
    assert narrow["tight"]["first"] == 0 and narrow["tight"]["labelCut"], (name, theme, narrow)
    assert narrow["tight"]["sizeWhole"] and narrow["tight"]["fits"], (name, theme, narrow)
    assert narrow["tight"]["sizeRight"] <= narrow["tight"]["rowRight"], (name, theme, narrow)


async def background_task_checks(instance, capture=False):
    await evaluate(instance, """(async () => {
        window.backgroundSavedEvents=(await api(demoView.tab.bid,
            `sessions/${demoView.tab.sid}/events?limit=200`)).events;
        const command='node tests/layout.js --report=/home/mira/projects/harbor/'+'long-path-'.repeat(35);
        window.backgroundDemoEvents=[];
        let seq=1;
        for(const status of ['completed','failed','stopped']) {
            const id='demo-background-'+status;
            backgroundDemoEvents.push(
                {seq:seq++,kind:'tool_use',data:{tool:'Bash',tool_use_id:id,input:{command}}},
                {seq:seq++,kind:'tool_result',data:{tool_use_id:id,content:'Command running in background'}},
                {seq:seq++,kind:'info',data:{subtype:'task',tool_use_id:id,task_id:id,status,
                    text:status==='completed'?command:`Background task ${status}: ${command}`}});
        }
        backgroundDemoEvents.push(
            {seq:seq++,kind:'info',data:{subtype:'task',task_id:'missing-card',
                tool_use_id:'outside-window',status:'completed',text:command}},
            {seq:seq++,kind:'info',data:{subtype:'task',task_id:'unlinked',
                status:'failed',text:'Background task failed: '+command}});
        for (const label of ['Task started','Task changes applied','Conflict resolution started in task'])
            backgroundDemoEvents.push({seq:seq++,kind:'info',data:{subtype:'session_task',task_id:8,
                text:label+': '+command}});
        for (const [subtype,text] of [
            ['interrupted','Turn interrupted by user'],
            ['interrupted','Stopped waiting for background tasks; the engine ended them'],
            ['background_wait','Waiting for 1 background task: '+command],
            ['background_wait_stopped','Stopped waiting for background tasks; the engine ended them'],
            ['model_switch','engine model changed: preview-standard → '+command],
            ['model_switch',"requested model 'preview-standard' but engine is serving "+command]])
            backgroundDemoEvents.push({seq:seq++,kind:'info',data:{subtype,text}});
        // a wait Puppy ended: its end folds into the wait's own card
        const waitSeq=seq++;
        backgroundDemoEvents.push(
            {seq:waitSeq,kind:'info',data:{subtype:'background_wait',
                text:'Waiting for 1 background task: '+command}},
            {seq:seq++,kind:'info',data:{subtype:'background_wait_stopped',reason:'not needed',
                wait_seq:waitSeq,waited:754,
                text:'Preview Agent no longer needed its background task, so Puppy stopped it: '+command,
                summary:'Preview Agent no longer needed it, so Puppy stopped it'}});
        demoView.rebuildTranscript(backgroundDemoEvents,{attached:true});
        return true;
    })()""")
    try:
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "mobile")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": name == "mobile"}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); true")
                layout = await evaluate(instance, """(() => {
                    const updates=[...demoView.inner.querySelectorAll('.task-update')];
                    return {count:updates.length,
                        standalone:updates.filter(n=>n.parentNode===demoView.inner).length,
                        centered:demoView.inner.querySelectorAll('.info-line').length,
                        folded:updates.filter(n=>n.classList.contains('task-update-fold')).length,
                        fits:updates.every(n=>n.scrollWidth<=n.clientWidth+1 &&
                            n.querySelector('.task-update-text').scrollWidth<=n.clientWidth+1),
                        left:updates.every(n=>getComputedStyle(n).textAlign==='left'),
                        visible:updates.every(n=>n.getBoundingClientRect().height>30),
                        collapsed:[...demoView.inner.querySelectorAll('.tool-body')].every(n=>getComputedStyle(n).display==='none'),
                        tones:['completed','failed','stopped'].map(status=>{
                            const card=demoView.toolCards['demo-background-'+status];
                            const label=card.querySelector('.task-update-label');
                            return {label:label.textContent,color:getComputedStyle(label).color,
                                head:getComputedStyle(card.querySelector('.t-state')).color};
                        }),
                        ended:(()=>{
                            const n=demoView.inner.querySelector('.background-wait-update.ended');
                            if(!n) return null;
                            const label=n.querySelector('.task-update-label');
                            const probe=document.createElement('div');
                            probe.className='task-update-label';
                            demoView.inner.appendChild(probe);
                            const plain=getComputedStyle(probe).color;
                            probe.remove();
                            return {label:label.textContent,color:getComputedStyle(label).color,plain,
                                lines:[...n.querySelectorAll('.task-update-text')].map(x=>x.textContent),
                                fits:n.scrollWidth<=n.clientWidth+1};
                        })(),
                        pageFits:document.documentElement.scrollWidth<=innerWidth};
                })()""")
                assert layout["count"] == 15 and layout["standalone"] == 12, layout
                ended = layout["ended"]
                assert ended and ended["label"] == "Background wait ended", layout
                assert ended["color"] == ended["plain"] and ended["fits"], ended
                assert ended["lines"][0].startswith(
                    "Waited 12m 34s for 1 background task: node tests/layout.js"), ended
                assert ended["lines"][1:] == [
                    "Preview Agent no longer needed it, so Puppy stopped it"], ended
                assert layout["folded"] == 5, layout
                assert layout["centered"] == 0, layout
                assert all(layout[k] for k in ("fits", "left", "visible", "collapsed", "pageFits")), layout
                assert [row["label"] for row in layout["tones"]] == [
                    "Background task completed", "Background task failed", "Background task stopped"], layout
                assert len({row["color"] for row in layout["tones"]}) == 3, layout
                assert all(row["color"] == row["head"] for row in layout["tones"]), layout
                await task_fold_checks(instance, name, theme)
                if capture:
                    await evaluate(instance, "demoView.scroll.scrollTop=0; true")
                    await asyncio.sleep(.1)
                    data = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("background-tasks-" + name + "-" + theme + ".png")).write_bytes(base64.b64decode(data["data"]))
        # Search can land directly on a visible update inside a folded card,
        # and landing on a long one shows the words it was looking for.
        assert await evaluate(instance, """(async () => {
            await demoView.jumpToSeq(6);
            const n=demoView.findEventNode(6);
            return n.classList.contains('background-task') && n.classList.contains('search-flash') &&
                n.classList.contains('open') &&
                getComputedStyle(n.querySelector('.task-update-text')).display==='block' &&
                n.getBoundingClientRect().bottom>0 && n.getBoundingClientRect().top<innerHeight;
        })()""")
        # Rebuilding a narrow history window retains the notice. Bringing its
        # origin into view reparents that node instead of duplicating it.
        assert await evaluate(instance, """(async () => {
            demoView.rebuildTranscript([backgroundDemoEvents[2]],{attached:false,mayHaveOlder:true});
            const update=demoView.findEventNode(3);
            if(update.parentNode!==demoView.inner) return false;
            const savedApi=api;
            let requests=0;
            api=async (bid,route,...args)=>{
                if(route.includes('/events?before_seq=3')) {
                    requests++;
                    return {events:backgroundDemoEvents.slice(0,2)};
                }
                return savedApi(bid,route,...args);
            };
            try {
                await demoView._loadOlderFn();
                const card=demoView.toolCards['demo-background-completed'];
                return requests===1 && update.parentNode===card && card.parentNode===demoView.inner &&
                    !demoView.inner.querySelector('.load-older') && demoView.oldestSeq===1 &&
                    demoView.inner.querySelectorAll('.background-task').length===1 &&
                    demoView.findEventNode(3)===update;
            } finally {api=savedApi;}
        })()""")
    finally:
        await evaluate(instance, """demoView.rebuildTranscript(backgroundSavedEvents,{attached:true});
            delete window.backgroundSavedEvents; delete window.backgroundDemoEvents;
            demoView.scrollBottom(true); true""")
    print("PASS: background-task updates attach by native ID, remain visible in folded cards, a long one standing as one line in the tool head's shape until a real press or a search opens it with nothing else moving, wrap on desktop and phone in both themes, and retain history/search targets", flush=True)


async def background_count_checks(a, b, hub):
    """Real session sockets share replacements and reconnect from snapshots."""
    task_rows = [{"id": "demo-watch", "type": "local_bash", "description": "Layout watcher"},
                 {"id": "demo-agent", "type": "local_agent", "description": "Check navigation"}]
    saved_status = hub.status
    count = "demoView.root.querySelector('.chip.background-tasks')"
    try:
        hub.status = "running"
        for viewer in list(hub.watchers):
            await hub.attach_with_snapshot(viewer)
        for instance in (a, b):
            await until(instance, "demoView.status === 'running'")
        hub._set_background_tasks(task_rows)
        for instance in (a, b):
            await until(instance, count + "?.textContent === '2 tasks'")
        # A real disconnect removes old evidence. The reconnect snapshot
        # restores the count even though no further task update is emitted.
        await evaluate(b, "demoView.retry=5000; demoView.ws.close(); true")
        await until(b, "demoView.reconnecting && !" + count)
        await evaluate(b, "demoView.resumeConnection(); true")
        await until(b, "!demoView.reconnecting && " + count + "?.textContent === '2 tasks'")
        for width, height, scale in [(1440, 900, 1), (390, 844, 2)]:
            await a.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": scale,
                "mobile": width == 390}, session=a.page_session)
            for theme in ("dark", "light"):
                await evaluate(a, "applyTheme(" + json.dumps(theme) + "); true")
                await asyncio.sleep(.4)   # the pill's colours ease into the theme like its neighbours'
                layout = await evaluate(a, """(() => {
                    const chip=demoView.root.querySelector('.chip.background-tasks');
                    const lane=chip.parentElement;
                    const reference=el('button','chip browser','Browser DEMO');
                    lane.insertBefore(reference,chip);
                    chip.scrollIntoView({block:'nearest',inline:'nearest'});
                    const style=getComputedStyle(chip), ref=getComputedStyle(reference);
                    const bounds=chip.getBoundingClientRect(), other=reference.getBoundingClientRect();
                    const result={sameBlue:style.color===ref.color &&
                        style.backgroundColor===ref.backgroundColor && style.borderColor===ref.borderColor,
                        sameSize:bounds.height===other.height && style.borderRadius===ref.borderRadius,
                        centered:Math.abs(bounds.top-other.top)<.5,
                        countFits:chip.scrollWidth<=chip.clientWidth,
                        noPageOverflow:document.documentElement.scrollWidth<=innerWidth,
                        control:chip.tagName==='BUTTON' && style.cursor==='pointer' &&
                            chip.getAttribute('aria-haspopup')==='menu',
                        named:chip.getAttribute('aria-label')==='2 background tasks running · list them',
                        swipe:getComputedStyle(lane).overflowX==='auto'};
                    reference.remove(); return result;
                })()""")
                assert all(layout.values()), layout
        hub._set_background_tasks(task_rows[1:])
        for instance in (a, b):
            await until(instance, count + "?.textContent === '1 task'")
        hub._set_background_tasks([])
        for instance in (a, b):
            await until(instance, "!" + count)
    finally:
        hub._set_background_tasks([])
        hub.status = saved_status
        for viewer in list(hub.watchers):
            await hub.attach_with_snapshot(viewer)
        for instance in (a, b):
            await until(instance, "demoView.status === " + json.dumps(saved_status))
    print("PASS: live background-task counts over two session sockets, reconnect snapshots, "
          "zero removal and blue pill geometry on desktop/phone in both themes", flush=True)


async def attachment_steering_checks(instance, hub):
    # Real uploads and native clicks, with a held handoff so the editor can
    # change before acknowledgement. Both server transports are covered by
    # steering_test.py; this checks the rendered control and shared Composer.
    fields = ("status", "proc", "_proc_ready", "_driver_ctx", "_active_turn_id")
    saved = {key: getattr(hub, key) for key in fields}
    hub.status, hub._proc_ready, hub._active_turn_id = "running", True, "attachment-ui"
    hub.proc = SimpleNamespace(returncode=None, stdin=SimpleNamespace(is_closing=lambda: False))
    hub._driver_ctx = {"initial_user_replayed": True, "tool": ""}
    for viewer in list(hub.watchers):
        await hub.attach_with_snapshot(viewer)
    await until(instance, "demoView.steering.ready")
    await evaluate(instance, """window.attachmentProbe={
        send:demoView.sendActiveTurnControl, draft:demoView.composer.value(),
        release:null};
        demoView.sendActiveTurnControl=(kind,body)=>new Promise(resolve=>{
            attachmentProbe.kind=kind; attachmentProbe.body=body; attachmentProbe.release=resolve;
        }); true""")
    try:
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 2 if mobile else 1,
                "mobile": mobile}, session=instance.page_session)
            await evaluate(instance, """$('app').classList.remove('side-open'); demoView.composer.replace('');
                demoView.status='running'; demoView.setSteeringState({supported:true,ready:true,turn_id:'attachment-ui'});
                demoView.updateRunState(); attachmentProbe.body=null;
                demoView.composer.uploadFile(new File(['Invented fixture'], 'note.txt', {type:'text/plain'}))""")
            await until(instance, "!demoView.steerBtn.disabled && demoView.composer.attachments[0]?.path")
            await asyncio.sleep(.2)  # let the responsive composer finish its height change
            assert await evaluate(instance, "demoView.composer.text()===''"), "attachment-only steering"
            await evaluate(instance, "attachmentProbe.expected=demoView.composer.message(); true")
            point = await evaluate(instance, """(() => {
                const r=demoView.steerBtn.getBoundingClientRect();
                return {x:r.x+r.width/2,y:r.y+r.height/2};
            })()""")
            for kind in ("mousePressed", "mouseReleased"):
                await instance.call("Input.dispatchMouseEvent", {
                    "type": kind, **point, "button": "left", "clickCount": 1}, session=instance.page_session)
            await until(instance, "!!attachmentProbe.body")
            assert await evaluate(instance, "attachmentProbe.kind==='steer' && attachmentProbe.body.text===attachmentProbe.expected && attachmentProbe.body.expected_turn_id==='attachment-ui'")
            assert await evaluate(instance, "demoView.steerBtn.disabled && demoView.composer.attachments.length===1")
            await evaluate(instance, "attachmentProbe.release({ok:true,status:'sent'}); true")
            await until(instance, "demoView.composer.isEmpty() && !demoView.steerPending")

            # A second upload begun during the handoff must survive, even
            # before its response has supplied a path for draft serialization.
            await evaluate(instance, """demoView.composer.uploadFile(new File(['Original'], 'first.txt', {type:'text/plain'}))""")
            await until(instance, "!demoView.composer.sendBlocker()")
            await evaluate(instance, """attachmentProbe.body=null; demoView.steer();
                attachmentProbe.post=window.postUpload;
                window.postUpload=(url,opts)=>new Promise((resolve,reject)=>{
                    attachmentProbe.upload=()=>attachmentProbe.post(url,opts).then(resolve,reject);
                });
                demoView.composer.uploadFile(new File(['Next'], 'second.txt', {type:'text/plain'})); true""")
            await until(instance, "!!attachmentProbe.body && !!attachmentProbe.upload")
            assert await evaluate(instance, "demoView.composer.attachments[1].uploading && demoView.steerBtn.disabled")
            await evaluate(instance, "attachmentProbe.release({ok:true,status:'sent'}); true")
            await until(instance, "!demoView.steerPending")
            assert await evaluate(instance, "demoView.composer.attachments.length===2 && demoView.composer.attachments[1].uploading")
            await evaluate(instance, "window.postUpload=attachmentProbe.post; attachmentProbe.upload(); true")
            await until(instance, "!demoView.composer.sendBlocker() && !demoView.steerBtn.disabled")
            assert await evaluate(instance, "demoView.composer.attachments[1].name==='second.txt'")
    finally:
        for key, value in saved.items():
            setattr(hub, key, value)
        for viewer in list(hub.watchers):
            await hub.attach_with_snapshot(viewer)
        await evaluate(instance, """if(attachmentProbe.post) window.postUpload=attachmentProbe.post;
            demoView.sendActiveTurnControl=attachmentProbe.send;
            demoView.composer.replace(attachmentProbe.draft); demoView.saveDraft();
            demoView.status='idle'; demoView.setSteeringState({}); demoView.updateRunState();
            delete window.attachmentProbe; true""")
    print("PASS: attachment-only steering by real desktop/phone clicks; uploads and edits survive delayed handoffs", flush=True)


async def git_mark_checks(a, b):
    """Every row carries the Git mark between its pin and its notes, drawn
    from the node's record: a repository holding uncommitted or unpushed
    work in the console's warn tone with the counts in its label and the
    rundown in its tooltip - raised by a real hover, one line per cause -
    the rest as before, with no tooltip. Focusing another session asks the
    node to look again, and a changed answer - a mark or a count - reaches
    every console through the list."""
    # The demo normally keeps the notes folder unavailable. Make it
    # available to test a change from "No Git repository" on focus.
    notes = next(s for s in db.list_sessions() if s["cwd"].endswith("/notes"))
    available = session_directories.record(notes["cwd"])
    session_directories._records[notes["cwd"]] = True
    runner.broadcast_sessions()
    for instance in (a, b):
        await until(instance, "state.sessions.find(s => s.id === %d).cwd_available" % notes["id"])
    marks = await evaluate(a, """(() => {
        const probe = document.createElement('span');
        probe.style.color = 'var(--warn)'; document.body.appendChild(probe);
        const warn = getComputedStyle(probe).color; probe.remove();
        return Array.from(document.querySelectorAll('.sess-item')).map(row => {
        const lane = Array.from(row.querySelector('.si-actions').children).map(m => m.className.split(' ')[0]);
        const git = row.querySelector('.si-git');
        return {lane, has: git.classList.contains('has'), warn: git.classList.contains('warn'),
            orange: getComputedStyle(git).color === warn,
            label: git.getAttribute('aria-label'), name: row.querySelector('.si-name').textContent,
            role: git.getAttribute('role'), cursor: getComputedStyle(git).cursor,
            focusable: git.tabIndex === 0,
            size: git.querySelector('svg').getBoundingClientRect().width};
    })})()""")
    assert len(marks) == 5, marks
    for mark in marks:
        assert mark["lane"] == ["si-pin", "si-git", "si-notes"], mark
        assert mark["cursor"] == "pointer" and mark["size"] == 14, mark
        assert mark["orange"] == mark["warn"], mark
        # a repository's mark is the button that opens its sheet; the rest
        # are labelled images
        assert mark["role"] == ("button" if mark["has"] else "img"), mark
        assert mark["focusable"] == mark["has"], mark
    assert [mark["has"] for mark in marks] == [True, True, True, True, False], marks
    assert marks[-1]["label"] == "No Git repository", marks[-1]
    assert marks[0]["label"] == "Git repository · nothing to commit or push · open details"
    by_name = {mark["name"]: mark for mark in marks}
    assert [name for name, mark in by_name.items() if mark["warn"]] == ["Garden planner"], marks
    assert by_name["Garden planner"]["label"] == \
        "Git repository · 3 uncommitted changes · 1 unpushed commit · open details"
    assert by_name["API cleanup"]["label"] == "Git repository · nothing to commit · no remote · open details"
    # The orange mark alone carries a tooltip: the console's own bubble,
    # raised by hovering it, with the branch on its first line and then
    # one line for each cause, kept on separate lines by the bubble.
    rundown = ("Uncommitted and unpushed work on main\n"
               "3 changes · 1 staged, 1 unstaged, 1 untracked\n1 unpushed commit")
    tips = await evaluate(a, """Array.from(document.querySelectorAll('.sess-item')).map(row => {
        const git = row.querySelector('.si-git');
        return [row.querySelector('.si-name').textContent,
            git.hasAttribute('title') ? git.getAttribute('title') : git.getAttribute('data-tip')]; })""")
    assert dict(tips) == {name: (rundown if name == "Garden planner" else None) for name in by_name}, tips
    # a desktop, where the sidebar stands beside the chat and a pointer can
    # rest on its marks (the checks before this one end on a phone)
    await a.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
                 "deviceScaleFactor": 1, "mobile": False}, session=a.page_session)
    await a.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0}, session=a.page_session)
    await evaluate(a, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    spot = await evaluate(a, """(() => { const r = Array.from(document.querySelectorAll('.sess-item'))
        .find(row => row.querySelector('.si-name').textContent === 'Garden planner')
        .querySelector('.si-git').getBoundingClientRect();
        return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()""")
    await a.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": spot["x"], "y": spot["y"]},
                 session=a.page_session)
    await until(a, "(() => { const tip = document.getElementById('tip'); return !!tip && !tip.hidden && "
                   "tip.querySelector('.tip-card').textContent === %s; })()" % json.dumps(rundown))
    bubble = await evaluate(a, """(() => { const card = document.querySelector('#tip .tip-card');
        const style = getComputedStyle(card); const box = card.getBoundingClientRect();
        const mark = document.querySelector('.sess-item .si-git.warn').getBoundingClientRect();
        return {whiteSpace: style.whiteSpace, lines: box.height / parseFloat(style.lineHeight),
            below: box.top >= mark.bottom, centred: Math.abs((box.left + box.right) / 2 - (mark.left + mark.right) / 2) <= 8}; })()""")
    assert bubble["whiteSpace"] == "pre-line" and 3 <= bubble["lines"] < 4, bubble
    assert bubble["below"] and bubble["centred"], bubble
    await a.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0}, session=a.page_session)
    await until(a, "document.getElementById('tip').hidden")
    # a fresh answer for the focused session: the node re-checks on focus
    # and publishes the changed mark to the other console as well
    DEMO_GIT[notes["cwd"]] = {"repo": True, "changes": 1, "unpushed": None}
    try:
        await evaluate(a, "openSessionTab(0,%d,state.sessions.find(s=>s.id===%d)); true" % (notes["id"], notes["id"]))
        for instance in (a, b):
            await until(instance, "state.sessions.find(s=>s.id===%d).git.changes===1 && "
                        "document.querySelectorAll('.si-git.has').length===5 && "
                        "document.querySelectorAll('.si-git.has.warn').length===2" % notes["id"])
        # the count alone moving is news too: the same repository, more work
        DEMO_GIT[notes["cwd"]]["changes"] = 2
        session_git._store(notes["cwd"], demo_git(notes["cwd"]))
        runner.broadcast_sessions()
        for instance in (a, b):
            await until(instance, "document.querySelector('.sess-item[data-session-key=\"0:%d\"] .si-git')"
                        ".getAttribute('aria-label')==='Git repository · 2 uncommitted changes · no remote · open details'"
                        % notes["id"])
    finally:
        DEMO_GIT[notes["cwd"]] = {"repo": False}
        session_directories._records[notes["cwd"]] = available
        session_git._store(notes["cwd"], demo_git(notes["cwd"]))
        runner.broadcast_sessions()
        for instance in (a, b):
            await until(instance, "document.querySelectorAll('.si-git.has').length===4 && "
                        "document.querySelectorAll('.si-git.warn').length===1")
        await evaluate(a, "closeTab('s:0:%d'); activateTab('s:0:1'); true" % notes["id"])
    print("PASS: the Git mark between pin and notes on every row, drawn from the node's record - "
          "orange with its counts for uncommitted or unpushed work and the rundown in its hovered "
          "tooltip - re-checked on focus and published to every console", flush=True)


async def git_sheet_checks(a):
    """The sheet an orange mark opens, by a real click: the session's facts
    in the review sheet's voice with the State in the mark's own tone, the
    paths grouped by kind with git's verbs and the unpushed commit on the
    review sheet's list surface, read over the node's own route; Refresh
    reading again; Back closing it and Forward opening a fresh one; and, on
    a phone, the commit's author and time stepping under its subject with
    nothing pushed off the screen; the History's first hundred commits on
    the unpushed list's own grid - the same cells in the same columns, the
    hash in the Upstream fact's colour, the subject at full strength and
    wrapping when long, the author and the console's one stamp in the help
    colour - and the next hundred read by a real scroll to its foot. The
    type is the console's: the fact
    labels and the captions in the field voice, the kind kickers on the
    kicker step, the lists in the one monospace; the facts stand on the
    review sheet's column, its own step under the title and one row under
    the next at its step. Then the actions: Revert on its own side of the
    row and Push, the primary, at its end on the desktop, two lines of two
    on a phone with every word fitting; a real click on Push and one on
    Revert through its confirm, each over the node's route, taking its
    count off the row's mark and its button off the row with a toast."""
    garden = next(s for s in db.list_sessions() if s["cwd"].endswith("/garden"))
    reads = "performance.getEntriesByType('resource').filter(e => e.name.endsWith('/api/sessions/%d/git')).length" % garden["id"]
    active = await evaluate(a, "document.querySelector('.sess-item.active') ? document.querySelector('.sess-item.active').querySelector('.si-name').textContent : ''")
    spot = await evaluate(a, """(() => { const r = Array.from(document.querySelectorAll('.sess-item'))
        .find(row => row.querySelector('.si-name').textContent === 'Garden planner')
        .querySelector('.si-git').getBoundingClientRect();
        return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()""")
    for kind in ("mousePressed", "mouseReleased"):
        await a.call("Input.dispatchMouseEvent", {"type": kind, "x": spot["x"], "y": spot["y"],
                     "button": "left", "clickCount": 1}, session=a.page_session)
    pages = "performance.getEntriesByType('resource').filter(e => e.name.includes('/api/sessions/%d/git/log?')).length" % garden["id"]
    await until(a, "!!document.querySelector('.session-git-modal') && " + reads + " === 1 && "
                   "!document.querySelector('.session-git-modal').hasAttribute('aria-busy') && "
                   + pages + " === 1 && document.querySelectorAll('.session-git-log .sgl-hash').length === 100")
    sheet = await evaluate(a, """(() => {
        const m = document.querySelector('.session-git-modal');
        const probe = document.createElement('span'); document.body.appendChild(probe);
        const computed = (prop, value) => { probe.style[prop] = value; return getComputedStyle(probe)[prop]; };
        const warn = computed('color', 'var(--warn)'), mono = computed('fontFamily', 'var(--mono)');
        const kicker = computed('fontSize', 'var(--fs-2xs)'), field = computed('fontSize', 'var(--fs-xs)');
        const help = computed('color', 'var(--txt3)');
        probe.remove();
        const style = node => getComputedStyle(node);
        /* the review sheet, as a probe: the step its rows keep */
        const review = document.createElement('div'); review.className = 'modal task-review-modal';
        review.innerHTML = '<h2>Review task</h2><div class="ws-facts task-review-facts"><div class="ws-fact"><span class="field-lbl">Task</span><span class="wsf-v">x</span></div></div>';
        document.body.appendChild(review);
        const reviewFacts = review.querySelector('.ws-facts');
        const reviewStep = parseFloat(style(reviewFacts).rowGap);
        const reviewLabel = style(review.querySelector('.field-lbl')).fontSize;
        review.remove();
        const facts = m.querySelector('.session-git-facts');
        const head = m.querySelector('.modal-head');
        const rows = Array.from(m.querySelectorAll('.ws-fact')).map(row => row.getBoundingClientRect());
        const label = m.querySelector('.ws-fact .field-lbl'), caption = m.querySelector('.session-git-section .field-lbl');
        const kind = m.querySelector('.sgl-kind'), list = m.querySelector('.session-git-list');
        const state = Array.from(m.querySelectorAll('.ws-fact')).find(row => row.querySelector('.field-lbl').textContent === 'State').querySelector('.wsf-v');
        const staged = m.querySelector('.sgl-group .sgl-rows');
        const what = staged.children[0].getBoundingClientRect(), path = staged.children[1].getBoundingClientRect();
        const commit = m.querySelector('.sgl-commits');
        return {title: m.querySelector('h2').textContent, intro: !!m.querySelector('.session-git-intro'),
            facts: Array.from(m.querySelectorAll('.ws-fact')).map(row => [row.querySelector('.field-lbl').textContent, row.querySelector('.wsf-v').textContent]),
            reviewStep, factStep: parseFloat(style(facts).rowGap),
            titleStep: facts.getBoundingClientRect().top - head.getBoundingClientRect().bottom,
            headMargin: parseFloat(style(head).marginBottom),
            steps: rows.slice(1).map((box, i) => box.top - rows[i].bottom),
            captionSteps: (() => {
                const sections = Array.from(m.querySelectorAll('.session-git-section'));
                const caps = sections.map(node => node.querySelector('.field-lbl').getBoundingClientRect());
                const lists = sections.map(node => node.querySelector('.session-git-list').getBoundingClientRect());
                return {first: caps[0].top - rows[rows.length - 1].bottom,
                    above: caps[1].top - lists[0].bottom, below: lists[1].top - caps[1].bottom}; })(),
            stateOrange: style(state).color === warn,
            captions: Array.from(m.querySelectorAll('.session-git-section .field-lbl')).map(node => node.textContent),
            kinds: Array.from(m.querySelectorAll('.sgl-kind')).map(node => node.textContent),
            rows: Array.from(m.querySelectorAll('.sgl-rows')).map(node => Array.from(node.children).map(cell => cell.textContent)),
            commit: Array.from(commit.children).map(cell => cell.textContent),
            metaRight: commit.lastElementChild.getBoundingClientRect().right,
            metaTop: commit.lastElementChild.getBoundingClientRect().top,
            subjectTop: commit.children[1].getBoundingClientRect().top,
            listRight: list.getBoundingClientRect().right,
            width: m.getBoundingClientRect().width,
            labelField: style(label).fontSize === field && style(label).fontSize === reviewLabel &&
                style(label).textTransform === 'uppercase' && parseFloat(style(label).marginBottom) === 0,
            kindKicker: style(kind).fontSize === kicker && style(kind).textTransform === 'uppercase' &&
                style(kind).color === help,
            captionField: style(caption).fontSize === field && style(caption).textTransform === 'uppercase',
            noteCase: style(caption.querySelector('.field-optional')).textTransform === 'none',
            listMono: style(list).fontFamily === mono, factMono: style(state).fontFamily === mono,
            columns: path.left > what.right && Math.abs(path.top - what.top) < 1,
            buttons: Array.from(m.querySelectorAll('.m-btns .btn')).map(b => [b.textContent, b.disabled, b.classList.contains('btn-pri'), b.classList.contains('btn-danger')]),
            row: (() => { const row = m.querySelector('.m-btns').getBoundingClientRect();
                const boxes = Array.from(m.querySelectorAll('.m-btns .btn')).map(b => b.getBoundingClientRect());
                return {revertAtStart: Math.abs(boxes[0].left - row.left) < 1, pushAtEnd: Math.abs(boxes[3].right - row.right) < 1,
                    oneLine: boxes.every(b => Math.abs(b.top - boxes[0].top) < 1),
                    apart: boxes[1].left - boxes[0].right > 100}; })(),
            focused: document.activeElement === m.querySelector('#session-git-close')};
    })()""")
    assert sheet["title"] == "Git repository" and not sheet["intro"], sheet
    assert sheet["facts"] == [["Branch", "main"], ["Upstream", "origin/main · 1 ahead, 2 behind"],
                              ["State", "Uncommitted and unpushed work"], ["Checked", sheet["facts"][3][1]]], sheet
    assert sheet["facts"][3][1] and sheet["stateOrange"], sheet
    # the facts directly under the title at the shared modal header's step
    assert sheet["headMargin"] == 12 and sheet["titleStep"] == sheet["headMargin"], sheet
    # the four facts one under the next at the review sheet's own step
    assert sheet["reviewStep"] == 6 and sheet["factStep"] == sheet["reviewStep"], sheet
    assert len(sheet["steps"]) == 3 and all(abs(step - sheet["reviewStep"]) < .5 for step in sheet["steps"]), sheet
    # the captions at that same step: Changes under the last fact, Unpushed
    # commits under the first list and above its own
    assert all(abs(step - sheet["reviewStep"]) < .5 for step in sheet["captionSteps"].values()), sheet["captionSteps"]
    assert sheet["captions"] == ["Changes · 3 · 1 staged, 1 unstaged, 1 untracked", "Unpushed commits · 1 · not on origin",
                                 "History · 250"], sheet
    assert sheet["kinds"] == ["Staged", "Unstaged", "Untracked"], sheet
    assert sheet["rows"] == [["modified", "src/planner.css"], ["modified", "src/beds.js"], ["notes/spring.md"]], sheet
    assert sheet["commit"][:2] == ["4f2c9ab", "Shade map for the north beds"] and sheet["commit"][2].startswith("Mira Holt · "), sheet
    assert abs(sheet["metaTop"] - sheet["subjectTop"]) < 1 and sheet["listRight"] - sheet["metaRight"] > 8, sheet
    assert sheet["width"] == 640, sheet
    assert sheet["labelField"] and sheet["kindKicker"] and sheet["captionField"] and sheet["noteCase"], sheet
    assert sheet["listMono"] and sheet["factMono"] and sheet["columns"], sheet
    # the row: Revert alone at the start, Close, Refresh and the primary
    # Push together at the end, on one line
    assert sheet["buttons"] == [["Revert", False, False, True], ["Close", False, False, False],
                                ["Refresh", False, False, False], ["Push", False, True, False]], sheet
    assert all(sheet["row"].values()), sheet["row"]
    assert sheet["focused"], sheet
    # the History: the first hundred commits of the short log on the
    # unpushed list's own grid - the same three cells a commit (the hash in
    # the colour the Upstream fact's "origin/main · 1 ahead" is written in,
    # the subject at the list's full strength, the author and the
    # console's one stamp in the help colour) in the same columns, the
    # newest first, a long subject wrapping in its column rather than
    # widening the box, the sheet and the page no wider - and the foot
    # offering the next hundred
    log = await evaluate(a, """(() => {
        const m = document.querySelector('.session-git-modal'), box = m.querySelector('.session-git-log');
        const style = node => getComputedStyle(node);
        const unpushed = m.querySelector('.sgl-commits'), grid = box.querySelector('.sgl-commits');
        const cells = Array.from(grid.children), row = n => cells.slice(3 * n, 3 * n + 3);
        const help = (() => { const probe = document.createElement('span'); document.body.appendChild(probe);
            probe.style.color = 'var(--txt3)'; const c = style(probe).color; probe.remove(); return c; })();
        const upstream = style(Array.from(m.querySelectorAll('.ws-fact'))
            .find(row => row.querySelector('.field-lbl').textContent === 'Upstream').querySelector('.wsf-v')).color;
        const left = cell => cell.getBoundingClientRect().left;
        return {count: cells.length / 3, first: row(0).map(cell => cell.textContent), last: row(99).map(cell => cell.textContent),
            stamps: [fmtStamp(%d), fmtStamp(%d)],
            cells: row(0).map(cell => cell.className), unpushedCells: Array.from(unpushed.children).map(cell => cell.className),
            /* the computed template is the tracks' pixel widths, which
               the two lists' contents set apart, so the grids are compared
               by class and by where their hash and subject columns stand */
            sameGrid: unpushed !== grid && grid.className === unpushed.className && style(grid).display === 'grid' &&
                style(grid).columnGap === style(unpushed).columnGap &&
                Math.abs(left(row(0)[0]) - left(unpushed.children[0])) < 1 &&
                Math.abs(left(row(0)[1]) - left(unpushed.children[1])) < 1,
            columns: cells.every((cell, at) => Math.abs(left(cell) - left(cells[at %% 3])) < 1) &&
                left(row(0)[1]) > left(row(0)[0]) && left(row(0)[2]) > left(row(0)[1]),
            hashUpstream: style(row(0)[0]).color === upstream && style(unpushed.children[0]).color === upstream,
            subjectFull: style(row(0)[1]).color === style(box).color, metaHelp: style(row(0)[2]).color === help,
            threeColours: new Set([help, upstream, style(box).color]).size === 3,
            wraps: row(0)[1].getBoundingClientRect().height > 1.5 * parseFloat(style(box).lineHeight) &&
                row(1)[1].getBoundingClientRect().height < 1.5 * parseFloat(style(box).lineHeight),
            noSideways: box.scrollWidth <= box.clientWidth,
            sheetWidth: m.getBoundingClientRect().width, pageFits: document.documentElement.scrollWidth <= innerWidth,
            mono: style(box).fontFamily === style(m.querySelector('.session-git-list')).fontFamily,
            foot: box.querySelector('.sgl-foot').textContent, footButton: !!box.querySelector('.sgl-foot button.sgl-load'),
            scrolls: box.scrollHeight > box.clientHeight};
    })()""" % (DEMO_GIT_LOG_AT, DEMO_GIT_LOG_AT - 3600 * 99))
    newest, hundredth = log["stamps"]
    assert re.fullmatch(r"(?=.*\d\d:\d\d).+", newest) and newest != hundredth, log["stamps"]
    assert log["count"] == 100 and log["first"] == ["4f2c9ab", DEMO_GIT_LONG_SUBJECT, "Mira Holt · " + newest], log
    assert log["last"] == ["4f2c948", "Entry 151", "Mira Holt · " + hundredth], log
    assert log["cells"] == ["sgl-hash", "sgl-subject", "sgl-meta"] and log["unpushedCells"] == log["cells"], log
    assert log["sameGrid"] and log["columns"] and log["mono"], log
    assert log["hashUpstream"] and log["subjectFull"] and log["metaHelp"] and log["threeColours"], log
    assert log["wraps"] and log["noSideways"] and log["pageFits"] and log["sheetWidth"] == 640, log
    assert log["foot"] == "Load 100 more" and log["footButton"] and log["scrolls"], log
    # a real scroll to the foot asks for the next hundred, once; the rows
    # already shown keep their place under it
    spot = await evaluate(a, """(() => { const box = document.querySelector('.session-git-log');
        box.scrollIntoView({block: 'center'});
        const r = box.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2, inView: r.top >= 0 && r.bottom <= innerHeight}; })()""")
    assert spot["inView"], spot
    for _ in range(40):
        asked = await evaluate(a, pages + " >= 2")
        if asked:
            break
        await a.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": spot["x"], "y": spot["y"],
                     "deltaX": 0, "deltaY": 400}, session=a.page_session)
        await asyncio.sleep(0.05)
    await until(a, pages + " === 2 && document.querySelectorAll('.session-git-log .sgl-hash').length === 200")
    more = await evaluate(a, """(() => {
        const box = document.querySelector('.session-git-log'), cells = Array.from(box.querySelector('.sgl-commits').children);
        const row = n => cells.slice(3 * n, 3 * n + 3).map(cell => cell.textContent), hashes = box.querySelectorAll('.sgl-hash');
        return {hundredth: row(100), last: row(199), foot: box.querySelector('.sgl-foot').textContent,
            stamps: [fmtStamp(%d), fmtStamp(%d)],
            kept: hashes[99].getBoundingClientRect().bottom <= hashes[100].getBoundingClientRect().top + 1,
            pages: %s}; })()""" % (DEMO_GIT_LOG_AT - 3600 * 100, DEMO_GIT_LOG_AT - 3600 * 199, pages))
    assert more["hundredth"] == ["4f2c947", "Entry 150", "Mira Holt · " + more["stamps"][0]], more
    assert more["last"] == ["4f2c8e4", "Entry 51", "Mira Holt · " + more["stamps"][1]], more
    assert more["foot"] == "Load 50 more" and more["kept"] and more["pages"] == 2, more
    # a press on the mark opened the sheet and nothing else: the row it sits
    # on was not selected by it
    assert await evaluate(a, "document.querySelector('.sess-item.active') ? document.querySelector('.sess-item.active').querySelector('.si-name').textContent : ''") == active
    # Refresh reads again, once per press
    button = await evaluate(a, "(() => { const b = document.querySelector('#session-git-refresh'); b.scrollIntoView({block: 'center'}); const r = b.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
    for kind in ("mousePressed", "mouseReleased"):
        await a.call("Input.dispatchMouseEvent", {"type": kind, "x": button["x"], "y": button["y"],
                     "button": "left", "clickCount": 1}, session=a.page_session)
    await until(a, reads + " === 2 && !document.querySelector('.session-git-modal').hasAttribute('aria-busy') && " + pages + " === 3")
    assert await evaluate(a, "document.querySelectorAll('.session-git-modal .sgl-rows').length === 3")
    assert await evaluate(a, "document.querySelectorAll('.session-git-log .sgl-hash').length === 100"), "a fresh read starts the history over"
    # Back closes the sheet; Forward opens a fresh one, read anew
    await evaluate(a, "history.back(); true")
    await until(a, "!document.querySelector('.session-git-modal')")
    await evaluate(a, "history.forward(); true")
    await until(a, "!!document.querySelector('.session-git-modal') && " + reads + " === 3 && "
                   "!document.querySelector('.session-git-modal').hasAttribute('aria-busy') && " + pages + " === 4")
    # a phone: the commit's author and time step under the subject, and the
    # sheet keeps to the screen
    await a.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
                 "deviceScaleFactor": 1, "mobile": True}, session=a.page_session)
    await evaluate(a, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    phone = await evaluate(a, """(() => {
        const m = document.querySelector('.session-git-modal'), commit = m.querySelector('.sgl-commits');
        const meta = commit.lastElementChild.getBoundingClientRect(), subject = commit.children[1].getBoundingClientRect();
        const row = m.querySelector('.m-btns').getBoundingClientRect();
        const buttons = Array.from(m.querySelectorAll('.m-btns .btn'));
        const boxes = buttons.map(b => b.getBoundingClientRect());
        return {under: meta.top >= subject.bottom - 1 && Math.abs(meta.left - subject.left) < 1,
            fits: m.getBoundingClientRect().right <= innerWidth && document.documentElement.scrollWidth <= innerWidth,
            listFits: m.querySelector('.session-git-list').scrollWidth <= m.querySelector('.session-git-list').clientWidth,
            names: buttons.map(b => b.textContent),
            /* two lines of two: Revert and Close, then Refresh and Push, each
               pair sharing a line and the row's two edges, the second line
               below the first, every word inside its button */
            lines: [Math.abs(boxes[0].top - boxes[1].top) < 1, Math.abs(boxes[2].top - boxes[3].top) < 1, boxes[2].top > boxes[0].bottom],
            edges: [Math.abs(boxes[0].left - row.left) < 1, Math.abs(boxes[1].right - row.right) < 1,
                    Math.abs(boxes[2].left - row.left) < 1, Math.abs(boxes[3].right - row.right) < 1],
            widths: boxes.map(b => Math.round(b.width)),
            words: buttons.every(b => b.scrollWidth <= b.clientWidth)};
    })()""")
    assert phone["under"] and phone["fits"] and phone["listFits"], phone
    assert phone["names"] == ["Revert", "Close", "Refresh", "Push"], phone
    assert all(phone["lines"]) and all(phone["edges"]) and phone["words"], phone
    assert len(set(phone["widths"])) == 1 and phone["widths"][0] > 100, phone
    button = await evaluate(a, "(() => { const b = document.querySelector('#session-git-close'); b.scrollIntoView({block: 'center'}); const r = b.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()")
    for kind in ("mousePressed", "mouseReleased"):
        await a.call("Input.dispatchMouseEvent", {"type": kind, "x": button["x"], "y": button["y"],
                     "button": "left", "clickCount": 1}, session=a.page_session)
    await until(a, "!document.querySelector('.session-git-modal')")
    await a.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
                 "deviceScaleFactor": 1, "mobile": False}, session=a.page_session)

    # The actions, by real clicks, against a node whose push and revert are
    # stubbed to move the invented record the way the real ones move a
    # repository's: the route, the guards and the fresh look are the real
    # ones. Push takes the commit off the row's mark and the button off the
    # row, and says so in a toast.
    record, listing = DEMO_GIT[garden["cwd"]], DEMO_GIT_DETAIL[garden["cwd"]]
    kept, kept_listing = dict(record), dict(listing)
    hub = runner.hub(garden["id"])
    old_status = hub.status
    clicks = "performance.getEntriesByType('resource').filter(e => /\\/api\\/sessions\\/%d\\/git\\/(push|revert)$/.test(e.name)).length" % garden["id"]
    mark = "Array.from(document.querySelectorAll('.sess-item')).find(row => row.querySelector('.si-name').textContent === 'Garden planner').querySelector('.si-git').getAttribute('aria-label')"

    def fake_push(root, expected, busy):
        assert root == garden["cwd"], root
        assert expected == {"branch": record["branch"], "head": listing["head"], "push_to": "origin/main"}
        assert busy == (hub.status == "running")
        record["unpushed"] = 0
        listing.update({"commits": [], "ahead": 0})
        return {"to": "origin/main"}

    def fake_revert(root, cwd):
        assert (root, cwd) == (garden["cwd"], garden["cwd"]), (root, cwd)
        record.update({"changes": 0, "staged": 0, "unstaged": 0, "untracked": 0})
        listing["paths"] = []

    async def press(selector):
        # the sheet is taller than the screen with its History listed, and a
        # real click needs its button on the screen. History loads separately
        # from the facts; wait for it before measuring a button it moves down.
        await until(a, "document.querySelectorAll('.session-git-log .sgl-hash').length >= 100")
        spot = await evaluate(a, "(() => { const b = document.querySelector(%s); b.scrollIntoView({block: 'center'}); const r = b.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()" % json.dumps(selector))
        for kind in ("mousePressed", "mouseReleased"):
            await a.call("Input.dispatchMouseEvent", {"type": kind, "x": spot["x"], "y": spot["y"],
                         "button": "left", "clickCount": 1}, session=a.page_session)

    try:
        await evaluate(a, "modalSessionGit(0, state.sessions.find(s => s.id === %d)); true" % garden["id"])
        await until(a, "!!document.querySelector('.session-git-modal') && !document.querySelector('.session-git-modal').hasAttribute('aria-busy')")
        assert await evaluate(a, mark) == "Git repository · 3 uncommitted changes · 1 unpushed commit · open details"
        with patch.object(session_git, "_push", fake_push), patch.object(session_git, "_revert", fake_revert):
            await press("#session-git-push")
            await until(a, clicks + " === 1 && !document.querySelector('.session-git-modal').hasAttribute('aria-busy')")
            after = await evaluate(a, """(() => { const m = document.querySelector('.session-git-modal');
                return {buttons: Array.from(m.querySelectorAll('.m-btns .btn')).map(b => b.textContent),
                    caption: m.querySelectorAll('.session-git-section .field-lbl')[1].textContent,
                    state: Array.from(m.querySelectorAll('.ws-fact')).find(row => row.querySelector('.field-lbl').textContent === 'State').querySelector('.wsf-v').textContent,
                    toast: (document.querySelector('#toasts .toast:last-child .toast-text') || {}).textContent,
                    error: m.querySelector('.form-error').classList.contains('hidden'),
                    focused: document.activeElement === m.querySelector('#session-git-close')}; })()""")
            assert after["buttons"] == ["Revert", "Close", "Refresh"], after
            assert after["caption"] == "Unpushed commits · 0" and after["state"] == "Uncommitted work", after
            assert after["toast"] == "Pushed 1 commit to origin/main" and after["error"] and after["focused"], after
            assert await evaluate(a, mark) == "Git repository · 3 uncommitted changes · nothing to push · open details"
            # Revert asks first - a destructive confirm, Cancel focused - and
            # its Cancel sends nothing; the confirm's Revert does the rest
            await press("#session-git-revert")
            await until(a, "document.querySelectorAll('.modal').length === 2 && document.activeElement && document.activeElement.id === 'mc-no'")
            confirm = await evaluate(a, """(() => { const m = document.querySelectorAll('.modal')[1];
                return {title: m.querySelector('h2').textContent, subject: m.querySelector('.modal-subject').textContent,
                    copy: m.querySelector('.modal-copy:not(.modal-subject)').textContent,
                    verb: m.querySelector('#mc-yes').textContent, red: m.querySelector('#mc-yes').classList.contains('btn-danger')}; })()""")
            assert confirm["title"] == "Revert 3 changes?" and confirm["subject"] == "/home/mira/projects/garden", confirm
            assert confirm["copy"].startswith("Every uncommitted change in the work tree on main is discarded: 1 staged, 1 unstaged, 1 untracked."), confirm
            assert confirm["verb"] == "Revert" and confirm["red"], confirm
            await press("#mc-no")
            await until(a, "document.querySelectorAll('.modal').length === 1")
            assert await evaluate(a, clicks) == 1
            await press("#session-git-revert")
            await until(a, "document.querySelectorAll('.modal').length === 2")
            await press("#mc-yes")
            await until(a, clicks + " === 2 && document.querySelectorAll('.modal').length === 1 && !document.querySelector('.session-git-modal').hasAttribute('aria-busy')")
            after = await evaluate(a, """(() => { const m = document.querySelector('.session-git-modal');
                return {buttons: Array.from(m.querySelectorAll('.m-btns .btn')).map(b => b.textContent),
                    caption: m.querySelectorAll('.session-git-section .field-lbl')[0].textContent,
                    state: Array.from(m.querySelectorAll('.ws-fact')).find(row => row.querySelector('.field-lbl').textContent === 'State').querySelector('.wsf-v').textContent,
                    empty: Array.from(m.querySelectorAll('.sgl-empty')).map(node => node.textContent),
                    toast: (document.querySelector('#toasts .toast:last-child .toast-text') || {}).textContent}; })()""")
            assert after["buttons"] == ["Close", "Refresh"], after
            assert after["caption"] == "Changes · 0" and after["state"] == "Nothing to commit or push", after
            assert after["empty"] == ["Nothing to commit", "Nothing to push"], after
            assert after["toast"] == "Reverted 3 changes", after
            assert await evaluate(a, mark) == "Git repository · nothing to commit or push · open details"

            # A turn advances a clean branch after the sheet opens. The
            # stale click must not reach Git. After Refresh it can push.
            hub.status = "running"
            record["unpushed"] = 1
            listing.update(ahead=1, commits=kept_listing["commits"])
            await press("#session-git-refresh")
            await until(a, "!!document.querySelector('#session-git-push:enabled')")
            listing.update(head="5a1d" * 10, commits=[dict(listing["commits"][0], hash="5a1d5a1")])
            await press("#session-git-push")
            await until(a, "document.querySelector('.session-git-modal .form-error').textContent.includes('Refresh')")
            assert record["unpushed"] == 1
            await press("#session-git-refresh")
            await until(a, "document.querySelector('.session-git-modal .sgl-hash').textContent === '5a1d5a1'")
            await press("#session-git-push")
            await until(a, "!document.querySelector('#session-git-push')")
            assert record["unpushed"] == 0 and hub.status == "running"
        await press("#session-git-close")
        await until(a, "!document.querySelector('.session-git-modal')")
    finally:
        # the invented heads-up is put back for the lanes after this one
        hub.status = old_status
        record.clear()
        record.update(kept)
        listing.clear()
        listing.update(kept_listing)
        session_git._store(garden["cwd"], demo_git(garden["cwd"]))
        runner.broadcast_sessions()
    await until(a, mark + " === 'Git repository · 3 uncommitted changes · 1 unpushed commit · open details'")
    print("PASS: the Git sheet opened by a real click on the orange mark - facts, grouped paths and the "
          "unpushed commit in the console's own type, read over the node's route, read again by Refresh, "
          "closed by Back and reopened fresh by Forward, and fitting a phone with its four buttons on two "
          "lines; the History's first hundred commits on the unpushed list's own grid, the next "
          "hundred by a real scroll to its foot, and a fresh read starting it over; Push and Revert by "
          "real clicks over the node's routes, the confirm before a revert, each taking its count off the "
          "mark and its button off the row with a toast", flush=True)


async def checks(a, b, hub, capture=False):
    await background_count_checks(a, b, hub)
    await queue_drag_checks(a, b, hub)
    await side_search_checks(a)
    await search_sessions_checks(a)
    await folder_pause_checks(a, hub.id)
    await git_mark_checks(a, b)
    await git_sheet_checks(a)
    await icon_alignment_checks(a)
    await scrollbar_corner_checks(a, capture)
    await text_inset_checks(a)
    await background_task_checks(a, capture)
    await queue_expand_checks(a, capture)
    await message_reuse_checks(a)
    await spell_check_checks(a, capture)
    await workspace_move_checks(a, capture)
    await session_mention_checks(a)
    await pane_resize_checks(a)
    await reading_place_checks(a)
    await task_strip_verbs_checks(a)
    await task_refresh_checks(a)
    await drag_scroll_checks(a)
    await narrow_composer_checks(a, capture)
    await composer_enter_checks(a, capture)
    await attachment_steering_checks(a, hub)
    await context_menu_checks(a, capture)
    await workspace_footer_checks(a, capture)
    await new_session_choices_checks(a, capture)
    await reply_image_checks(a, capture)
    await side_question_wrap_checks(a, capture)
    await side_question_state_checks(a, capture)
    await question_scroll_checks(a, capture)
    await status_color_checks(a, capture)
    await identity_pill_checks(a, capture)
    await session_request_checks(a)
    await prompt_gutter_checks(a)
    await vnc_throughput_checks(a, capture)
    await vnc_connection_checks(a)
    await rdp_checks(a)
    await operation_progress_checks(a)
    await operation_cancellation_checks(a)
    await timer_error_checks(a, capture)
    await usage_error_checks(a, capture)
    await host_panel_checks(a, capture)
    await notices_panel_checks(a, capture)
    await notice_wrapping_checks(a, capture)
    await toast_dismiss_checks(a, capture)
    await token_usage_checks(a, capture)
    # Measure real layout: an idle status must not reserve a row below tools.
    for width, height in [(1440, 900), (390, 844)]:
        await a.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height,
                     "deviceScaleFactor": 1, "mobile": width == 390}, session=a.page_session)
        for args, visible in [("", False), ("1", True), ("0,true", True),
                              ("0,false,true,'Save failed'", True), ("", False)]:
            layout = await evaluate(a, """(() => {
                const c = demoView.composer;
                c.showPresence(%s);
                const row = c.box.querySelector('.composer-presence');
                const tools = c.box.querySelector('.composer-row');
                return {height:row.getBoundingClientRect().height,
                    gap:c.box.getBoundingClientRect().bottom-tools.getBoundingClientRect().bottom,
                    padding:parseFloat(getComputedStyle(c.box).paddingBottom)+parseFloat(getComputedStyle(c.box).borderBottomWidth)};
            })()""" % args)
            assert (layout["height"] > 0) == visible, layout
            if not visible:
                assert abs(layout["gap"] - layout["padding"]) < 1, layout
    await a.call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 800,
                 "deviceScaleFactor": 1, "mobile": False}, session=a.page_session)
    print("PASS: idle composer collapses below tools on desktop and phone; active status remains visible", flush=True)
    # Typing on one console puts the other console's caret on the same spot
    # and brings that spot into view, so a draft picked up on the next device
    # continues exactly where the last one left off: after the text typed at
    # the end, at the insertion made in the middle, then at the top, with a
    # long draft scrolling the box to wherever the writing happens.
    await evaluate(b, "demoView.composer.ta.blur(); true")
    caret_b = "[demoView.composer.ta.selectionStart, demoView.composer.ta.selectionEnd]"
    await type_text(a, "Ship the fix")
    await until(b, "demoView.composer.text() === 'Ship the fix' && " + caret_b + ".join() === '12,12'")
    await evaluate(a, "demoView.composer.ta.setSelectionRange(5, 5); true")
    await type_text(a, "login ")
    await until(b, "demoView.composer.text() === 'Ship login the fix' && " + caret_b + ".join() === '11,11'")
    lines = "\n".join("line %d" % n for n in range(1, 41))
    middle = lines.index("line 20")
    await evaluate(a, "demoView.composer.set(%s); true" % json.dumps(lines))
    await until(b, "demoView.composer.text().endsWith('line 40') && " + caret_b + ".join() === '%d,%d'"
                % (len(lines), len(lines)))
    scroll_b = ("({top:demoView.composer.ta.scrollTop, room:demoView.composer.ta.scrollHeight-demoView.composer.ta.clientHeight,"
                " line:parseFloat(getComputedStyle(demoView.composer.ta).lineHeight)})")
    scrolled = await evaluate(b, scroll_b)
    assert scrolled["room"] > scrolled["line"] and scrolled["room"] - scrolled["top"] < scrolled["line"], scrolled
    await evaluate(a, "demoView.composer.ta.setSelectionRange(%d, %d); true" % (middle, middle))
    await type_text(a, "Mid: ")
    await until(b, "demoView.composer.text().includes('Mid: line 20') && " + caret_b + ".join() === '%d,%d'"
                % (middle + 5, middle + 5))
    scrolled = await evaluate(b, scroll_b)
    assert scrolled["line"] < scrolled["top"] < scrolled["room"] - scrolled["line"], scrolled
    await evaluate(a, "demoView.composer.ta.setSelectionRange(0, 0); true")
    await type_text(a, "Top: ")
    await until(b, "demoView.composer.text().startsWith('Top: line 1') && " + caret_b + ".join() === '5,5'")
    scrolled = await evaluate(b, scroll_b)
    assert scrolled["top"] < scrolled["line"], scrolled
    await evaluate(a, "demoView.composer.set(''); true")
    await until(b, "demoView.composer.text() === '' && !demoView.sharedDraft.flight")
    await until(a, "!demoView.sharedDraft.flight")
    print("PASS: a peer's typing moves this console's caret to the same spot and scrolls a long draft to it", flush=True)
    # Take the second editor offline, so both edits really begin from the
    # same revision. Reconnect must retain the local fork and reveal it.
    await evaluate(b, "demoView.ws.close(); true")
    await until(b, "!demoView.draftReady")
    await type_text(b, "My private idea")
    await type_text(a, "Start with the activity feed")
    await until(a, "!demoView.sharedDraft.flight")
    await until(b, "demoView.draftReady && demoView.sharedDraft.conflict")
    assert await evaluate(b, "demoView.composer.text()") == "My private idea"
    # Live input on the private branch still advertises presence, but never
    # changes the peer's text, selection, or textarea height. The status row
    # itself appears only while there is something to show.
    await evaluate(a, "demoView.composer.ta.setSelectionRange(6,10); true")
    before = await evaluate(a, "({text:demoView.composer.text(),start:demoView.composer.ta.selectionStart,end:demoView.composer.ta.selectionEnd,height:demoView.composer.ta.getBoundingClientRect().height})")
    await type_text(b, " while you work")
    await until(a, "demoView.sharedDraft.count === 1")
    after = await evaluate(a, "({text:demoView.composer.text(),start:demoView.composer.ta.selectionStart,end:demoView.composer.ta.selectionEnd,height:demoView.composer.ta.getBoundingClientRect().height})")
    assert before == after, (before, after)
    await b.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844,
                 "deviceScaleFactor": 2, "mobile": True}, session=b.page_session)
    await evaluate(b, "demoView.composer.box.querySelector('.composer-draft-review').click(); true")
    await until(b, "!!document.querySelector('.draft-review-form')")
    assert await evaluate(b, "document.querySelector('.draft-local').value") == "My private idea while you work"
    assert await evaluate(b, "[...document.querySelectorAll('.draft-review-form button')].every(b=>b.scrollWidth<=b.clientWidth+1 && b.getBoundingClientRect().right<innerWidth)")
    if capture:
        shot = await b.call("Page.captureScreenshot", {"format": "png"}, session=b.page_session)
        (BASE / "data" / "draft-review-mobile.png").write_bytes(base64.b64decode(shot["data"]))
    await evaluate(b, "document.querySelector('.draft-cancel').click(); demoView.composer.ta.focus(); true")
    await b.call("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 800,
                 "deviceScaleFactor": 1, "mobile": False}, session=b.page_session)
    await type_text(b, " — continued")
    assert await evaluate(b, "demoView.composer.text().endsWith('— continued')")
    # A full reload restores the losing variant from the existing journal.
    await b.call("Page.reload", session=b.page_session)
    await until(b, "typeof state !== 'undefined' && !!state.views['s:0:1'] && !!state.views['s:0:1'].sharedDraft")
    await evaluate(b, "window.demoView=state.views['s:0:1'].activeView(); true")
    await until(b, "demoView.draftReady && demoView.sharedDraft.conflict")
    assert await evaluate(b, "demoView.composer.text().endsWith('— continued')")
    await evaluate(b, "demoView.sharedDraft.review(); document.querySelector('.draft-use-shared').click(); true")
    assert await evaluate(b, "demoView.composer.text()") == before["text"]
    await evaluate(b, "demoView.composer.stopTyping(); true")
    await until(a, "demoView.sharedDraft.count === 0")
    # Hold the backend write barrier until both live editors have sent a
    # different value based on the same revision.
    async with hub._draft_lock:
        await evaluate(a, "demoView.composer.caretToEnd(); true")
        await type_text(a, " and a summary")
        await type_text(b, " with filters")
        local_a = await evaluate(a, "demoView.composer.text()")
        local_b = await evaluate(b, "demoView.composer.text()")
    await until(b, "demoView.sharedDraft.conflict && !demoView.sharedDraft.flight")
    assert await evaluate(a, "demoView.composer.text()") == local_a
    assert await evaluate(b, "demoView.composer.text()") == local_b
    # Rejection keeps the real box intact and permits a retry. Success sends
    # the private variant without consuming the other editor's shared draft.
    await evaluate(b, "demoView.submit(); true")
    await until(b, "!!demoView.sharedDraft.sendError")
    assert await evaluate(b, "demoView.composer.text()") == local_b
    submitted = []
    hub.send_message = lambda text: submitted.append(text) or {"ok": True}
    await evaluate(b, "demoView.sharedDraft.review(); true")
    await until(b, "!demoView.sharedDraft.sent")
    assert submitted == [local_b]
    assert db.get_session_draft(hub.id)["text"] == local_a
    assert await evaluate(a, "demoView.composer.text()") == local_a
    print("PASS: two real browser profiles, simultaneous/offline collisions, presence, caret/selection/height, review, reload, refused send and retry", flush=True)


async def directory_checks(instance, app):
    project = ROOT / "directory-preview"
    project.mkdir()
    sid = db.create_session("Directory preview", "codex", str(project), "", "", "", "default")
    original = session_directories.inspect

    def inspect(cwd):
        return not cwd.endswith("/notes") if cwd in DEMO_GIT else original(cwd)

    with patch.object(session_directories, "inspect", inspect), \
            patch.object(session_directories, "CHECK_SECONDS", 3600):
        worker = session_directories._lifecycle(app)
        await worker.__anext__()
        selector = '.sess-item[data-session-key="0:%d"] .si-sub' % sid
        try:
            await until(instance, "!!document.querySelector(%s)" % json.dumps(selector))
            for width, height in [(1440, 900), (390, 844)]:
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1,
                    "mobile": width == 390}, session=instance.page_session)
                await evaluate(instance, "$('app').classList.add('side-open'); true")
                for theme in ("dark", "light"):
                    await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                    project.rmdir()
                    await until(instance, "document.querySelector(%s)?.classList.contains('bad')" % json.dumps(selector))
                    assert await evaluate(instance, """(() => {
                        const n=document.querySelector(%s), probe=document.createElement('i');
                        probe.style.color='var(--err)'; document.body.append(probe);
                        const ok=getComputedStyle(n).color===getComputedStyle(probe).color &&
                            n.getAttribute('aria-label').includes('unavailable');
                        probe.remove();return ok;})()""" % json.dumps(selector))
                    project.mkdir()
                    await until(instance, "!document.querySelector(%s)?.classList.contains('bad')" % json.dumps(selector))
                    assert await evaluate(instance, """(() => {
                        const n=document.querySelector(%s), probe=document.createElement('i');
                        probe.style.color='var(--txt3)'; document.body.append(probe);
                        const ok=getComputedStyle(n).color===getComputedStyle(probe).color &&
                            !n.getAttribute('aria-label').includes('unavailable');
                        probe.remove();return ok;})()""" % json.dumps(selector))
        finally:
            await worker.aclose()
            db.delete_session(sid)
            runner.broadcast_sessions()
            await evaluate(instance, "$('app').classList.remove('side-open'); applyTheme('dark'); true")
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1,
                "mobile": False}, session=instance.page_session)
    print("PASS: directory disappearance and recovery reach the sidebar by filesystem event and session stream, desktop/phone in both themes", flush=True)


async def screenshots(instance):
    assets = BASE / "assets"
    # Invented live work demonstrates the count through the real snapshot
    # contract. It is separate from the completed transcript's earlier task.
    preview_hub = runner.hub(1)
    preview_hub.status = "running"
    preview_hub._set_background_tasks([
        {"id": "demo-watch", "type": "local_bash", "description": "Layout watcher"},
        {"id": "demo-agent", "type": "local_agent", "description": "Check navigation"}])
    for viewer in list(preview_hub.watchers):
        await preview_hub.attach_with_snapshot(viewer)
    await until(instance, "demoView.root.querySelector('.chip.background-tasks')?.textContent === '2 tasks'")
    await until(instance, "document.querySelectorAll('.task-tab .prompt-status-label').length === 2")
    for width, height, scale, name in [(1440, 900, 1, "desktop"), (390, 844, 2, "mobile")]:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": scale,
            "mobile": name == "mobile"}, session=instance.page_session)
        if name == "desktop":
            await evaluate(instance, "openSearchTab(null, 'dashboard'); splitTabIntoPane('search',workspacePaneForTab('s:0:1').id,'right'); state.layout.ratio=.55; renderTabs(); true")
        else:
            await evaluate(instance, "closeTab('search'); activateTab('s:0:1'); true")
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); demoView.sharedDraft.count=0; demoView.sharedDraft.paint(); demoView.composer.ta.blur(); demoView.scrollBottom(true); true")
            await evaluate(instance, "demoView.root.querySelector('.chip.background-tasks').scrollIntoView({block:'nearest',inline:'nearest'}); true")
            await asyncio.sleep(.3)
            data = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
            (assets / (name + "-" + theme + ".png")).write_bytes(base64.b64decode(data["data"]))
    await evaluate(instance, "applyTheme('dark'); $('app').classList.add('side-open'); true")
    await asyncio.sleep(.3)
    data = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
    (assets / "mobile-dark-sidebar.png").write_bytes(base64.b64decode(data["data"]))

    # The Timeouts panel previews linked from docs/timeouts.md come from this
    # same invented world, so adding or renaming a field cannot leave them
    # showing a card the console no longer has.
    await evaluate(instance, "$('app').classList.remove('side-open'); "
                             "closeTab('search'); openSettingsTab(null); true")
    await until(instance, "!!document.querySelector('.timeouts-card .timer-row')")
    for width, height, scale, name in [(1440, 900, 1, "desktop"), (390, 844, 2, "mobile")]:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": scale,
            "mobile": name == "mobile"}, session=instance.page_session)
        for theme in ("dark", "light"):
            # The card fits a desktop pane whole; a phone can only ever show
            # part of it, so frame it from its heading down.
            block = "start" if name == "mobile" else "center"
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); "
                           "document.querySelector('.timeouts-card')"
                           ".scrollIntoView({block:" + json.dumps(block) + "}); true")
            await asyncio.sleep(.3)
            data = await instance.call("Page.captureScreenshot", {"format": "png"},
                                       session=instance.page_session)
            (assets / ("timeouts-" + name + "-" + theme + ".png")).write_bytes(
                base64.b64decode(data["data"]))
    print("PASS: regenerated nine console screenshots with invented demo data",
          flush=True)


async def quota_checks(instance):
    result = await evaluate(instance, """(() => {
        const saved = {engines: state.engines, backends: state.backends,
                       engCache: state.engCache, remoteOk: state.remoteOk};
        const now=Date.now()/1000;
        const make=(used, at) => ({key:'codex', label:'Codex', installed:true,
            auth:'ok', update_available:false, usage_monitor:{version:1,
            provider:'quota-test', account:'b'.repeat(64), bucket:'codex',
            window_minutes:10080, sample:used===null?null:{used_percent:used,
            observed_at:at, resets_at:now+3600}}});
        try {
            state.engines=[make(20,now-50)];
            state.backends=[{id:999,name:'Workshop',capabilities:['account-quota-v1']}];
            state.engCache={999:[make(44,now-10)]}; state.remoteOk={999:true};
            renderFootEngines();
            const shared=[...document.querySelectorAll('.st-quota')].map(e=>e.textContent);
            const titles=[...document.querySelectorAll('.st-quota')].map(e=>e.title);
            state.engCache[999][0].usage_monitor.account='c'.repeat(64);
            state.engCache[999][0].usage_monitor.sample=null;
            renderFootEngines();
            const after=[...document.querySelectorAll('.st-quota')].map(e=>e.textContent);
            return {shared,titles,after};
        } finally {
            Object.assign(state,saved); sharedQuotaObservations.clear(); renderFootEngines();
        }
    })()""")
    assert result["shared"] == ["56% wk", "56% wk"], result
    assert all("reading from Workshop" in title for title in result["titles"]), result
    assert result["after"] == ["56% wk"], result
    print("PASS: real footer shares only matching accounts and retains the newest observation", flush=True)


async def session_activity_checks(a, b):
    """Two real consoles, an unopened session, and an aged attach snapshot."""
    h = runner.hub(2)  # neither console has this session's transcript socket
    h.status = "running"
    h.active_since = time.time() - 125
    try:
        # Model a publication made two minutes ago without waiting two minutes.
        # The real update writer, HTTP bootstrap and browser clocks do the rest.
        old_clock = SimpleNamespace(time=lambda: time.time() - 120,
                                    monotonic=lambda: time.monotonic() - 120)
        with patch.object(runner, "time", old_clock):
            runner.publish_state(runner.sessions_payload(), broadcast=False)
        expression = """(() => {
            const label=document.querySelector('[data-session-key="0:2"] .active-time');
            if (!label) return -1;
            return label.textContent.split(':').reduce((n, part) => n*60+Number(part), 0);
        })()"""

        async def reload_and_read(instance):
            await evaluate(instance, "window.activityReloadMarker=true")
            await instance.call("Page.reload", session=instance.page_session)
            await until(instance, "!window.activityReloadMarker && "
                        "typeof localStateStreamTopics !== 'undefined' && "
                        "localStateStreamTopics.has('sessions')")
            seconds = await evaluate(instance, expression)
            assert 124 <= seconds < 145, seconds
            return seconds

        first = await reload_and_read(a)
        second = await reload_and_read(b)
        assert abs(first - second) <= 3, (first, second)
        again = await reload_and_read(a)
        assert again >= first, (first, again)

        # Reconnect only the state socket, retaining the page and its anchors.
        await evaluate(a, "window.activitySocket=updatesWs; updatesWs.close(); true")
        await until(a, "updatesWs && updatesWs !== activitySocket && "
                    "localStateStreamTopics.has('sessions')")
        assert await evaluate(a, expression) >= again

        h.status = "idle"
        h.active_since = None
        runner.broadcast_sessions()
        for instance in (a, b):
            await until(instance, expression + " === -1")
        h.status = "running"
        h.active_since = time.time()
        runner.broadcast_sessions()
        for instance in (a, b):
            await until(instance, expression + " >= 0")
            assert await evaluate(instance, expression) < 5
    finally:
        h.status = "idle"
        h.active_since = None
        runner.broadcast_sessions()
        for instance in (a, b):
            await evaluate(instance, "window.demoView=state.views['s:0:1'].activeView(); true")
            await until(instance, "demoView.draftReady")
    print("PASS: backend session clock survives reloads, a second browser and socket reconnect; idle clears it and new work starts from zero", flush=True)


def seed_tool_clocks(sid=2):
    """Two aged, unfinished calls in the demo; no command or engine runs."""
    h = runner.hub(sid)
    h.status, h.active_since = "running", time.time() - 600
    db.touch_session(sid, status="running")
    events = []
    for tool, key, age, inputs in (
            ("Bash", "clock-shell", 75, {"command": "npm test -- dashboard"}),
            ("inspect_assets", "clock-other", 12, {"path": "/home/mira/projects/harbor/assets"})):
        clock = SimpleNamespace(time=lambda age=age: time.time() - age)
        with patch.object(db, "time", clock):
            events.append(db.add_event(sid, "tool_use", {"tool": tool, "tool_use_id": key, "input": inputs}))
    runner.broadcast_sessions()
    return h, events


def clock_seconds(reading):
    """The seconds a tool mark's "<State> · m:ss" or "h:mm:ss" reading says."""
    return sum(int(v) * 60 ** i for i, v in enumerate(reversed(reading.split(" · ")[1].split(":"))))


async def tool_clock_checks(instance, capture=False):
    engine = db.get_session(2)["engine"]
    db.touch_session(2, engine="claude")
    h, events = seed_tool_clocks()
    key = "s:0:2"

    async def bind():
        await until(instance, "typeof state!=='undefined' && !!state.views['s:0:2']")
        await evaluate(instance, "window.clockView=state.views['s:0:2'].activeView(); true")
        await until(instance, "clockView.status==='running' && !!clockView.toolCards['clock-other']")

    async def hover(tool_id, reading=None):
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0}, session=instance.page_session)
        point = await evaluate(instance, """(() => {
            const m=clockView.toolCards[%s].querySelector('.t-state'); m.scrollIntoView({block:'center'});
            const r=m.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};
        })()""" % json.dumps(tool_id))
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point}, session=instance.page_session)
        shown = ("document.querySelector('#tip .tip-card').textContent.startsWith('Running · ')" if reading is None else
                 "document.querySelector('#tip .tip-card').textContent===%s" % json.dumps(reading))
        try:
            await until(instance, "!!document.querySelector('#tip:not([hidden]):not(.out) .tip-card') && %s && document.querySelector('#tip .tip-card').textContent===tips.text(clockView.toolCards[%s].querySelector('.t-state'))" % (shown, json.dumps(tool_id)))
        except AssertionError:
            detail = await evaluate(instance, """(() => {const mark=clockView.toolCards[%s].querySelector('.t-state');
                return {status:clockView.status,closed:clockView.closed,end:clockView.toolClockEndSeq,
                    meta:findSessionMeta(0,2),anchor:sessionActivityAnchors.get('0:2'),text:tips.text(mark),mark:mark.outerHTML,
                    tip:document.querySelector('#tip')?.outerHTML,hit:document.elementFromPoint(%s,%s)?.outerHTML};})()""" %
                (json.dumps(tool_id), point['x'], point['y']))
            raise AssertionError(detail)
        value = await evaluate(instance, "document.querySelector('#tip .tip-card').textContent")
        if reading is not None:
            return value
        seconds = clock_seconds(value)
        event = next(row for row in events if row['data']['tool_use_id'] == tool_id)
        assert abs(seconds - (time.time() - event['ts'])) < 3, (tool_id, value, event)
        return seconds

    async def took(outcome, call, ending):
        return await evaluate(instance, "%s+' · '+formatSessionActivity(%s*1000,%s*1000)" % (
            json.dumps(outcome), json.dumps(call["ts"]), json.dumps(ending["ts"])))

    async def command_stop():
        # A real card, socket and HTTP route. The engine is a stand-in.
        seq = h._emit("tool_use", {"tool": "Bash", "tool_use_id": "shell-watch",
                      "input": {"command": "npm test -- --watch", "timeout": 600000,
                                "description": "Watch for changes and rerun tests"}})["seq"]
        card = "clockView.toolCards['shell-watch']"
        stop = card + ".querySelector('.tool-call-stop')"
        yes = "document.querySelector('#mc-yes')"
        async def sample(name):
            if capture:
                await asyncio.sleep(.3)
                shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                (BASE / "data" / f"command-{name}-{width}-{theme}.png").write_bytes(base64.b64decode(shot["data"]))

        with patch.object(h, "_task_stop_ready", return_value=True), \
                patch.object(h, "stop_tool_call", return_value={"ok": True, "call_seq": seq}) as sent, \
                patch.object(h, "_stoppable_calls", {seq: "shell-task"}):
            h._publish_background()
            await until(instance, "!!" + card + " && !!" + stop)
            assert await evaluate(instance, "clockView.root.querySelectorAll('.tool-call-stop').length===1")
            await evaluate(instance, card + ".querySelector('.tool-head').click(); true")
            for width in (1440, 390):
                await instance.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": 900 if width == 1440 else 844,
                    "deviceScaleFactor": 1, "mobile": width == 390}, session=instance.page_session)
                for theme in ("light", "dark"):
                    await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                    await evaluate(instance, card + ".scrollIntoView({block:'center'}); true")
                    await until(instance, """(() => {
                        const card=clockView.toolCards['shell-watch'], b=card.querySelector('.tool-call-stop');
                        const r=b.getBoundingClientRect(), box=card.getBoundingClientRect();
                        return r.left>=box.left && r.right<=box.right && r.right<=innerWidth &&
                            b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
                    })()""")
                    await sample("stop")
                    await evaluate(instance, stop + ".click(); true")
                    await until(instance, "document.activeElement?.id==='mc-no'")
                    assert await evaluate(instance, yes + ".textContent==='Stop command' && "
                                          "clockView.toolCards['shell-watch'].classList.contains('open')")
                    assert await evaluate(instance, "document.querySelector('.modal-subject').textContent.includes('npm test')")
                    await sample("confirm")
                    if theme == "light":
                        await evaluate(instance, "history.back(); true")
                    else:
                        await evaluate(instance, "document.querySelector('#mc-no').click(); true")
                    await until(instance, "!" + yes)
            sent.assert_not_awaited()
            await evaluate(instance, "clockView.retry=5000; clockView.ws.close(); true")
            await until(instance, "clockView.reconnecting && !" + stop)
            await evaluate(instance, "clockView.resumeConnection(); true")
            await until(instance, "!clockView.reconnecting && !!" + stop)
            await evaluate(instance, stop + ".click(); true")
            await until(instance, "!!" + yes)
            await evaluate(instance, yes + ".click(); true")
            await until(instance, stop + ".disabled")
            await until(instance, "!" + yes)
            sent.assert_awaited_once_with(seq)
        h._publish_background()
        h._emit("info", {"subtype": "task", "task_id": "shell-task", "tool_use_id": "shell-watch",
                         "status": "stopped", "by_user": True, "text": "Stopped by user: Watch for changes and rerun tests"})
        h._emit("tool_result", {"tool_use_id": "shell-watch", "is_error": True, "content": "Exit code 137"})
        await until(instance, "!" + stop)
        await until(instance, card + ".querySelector('.task-update-label')?.textContent==='Stopped by user' && "
                    "clockView.status==='running' && !!clockView.toolCards['clock-shell'].querySelector('.t-state.busy')")
        await sample("stopped")

    try:
        await evaluate(instance, "openSessionTab(0,2,findSessionMeta(0,2)); true")
        await bind()
        await command_stop()
        for width in (1440, 390):
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900 if width == 1440 else 844,
                "deviceScaleFactor": 1, "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await hover("clock-shell")
                before = await evaluate(instance, "document.querySelector('#tip .tip-card').textContent")
                tip_width = await evaluate(instance, "document.querySelector('#tip').getBoundingClientRect().width")
                geometry = """(() => {const r=clockView.toolCards['clock-shell'].getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()"""
                box = await evaluate(instance, geometry)
                await until(instance, "document.querySelector('#tip .tip-card').textContent!==%s" % json.dumps(before))
                assert await evaluate(instance, geometry) == box, "the live clock must not resize or move the call"
                assert await evaluate(instance, "document.querySelector('#tip').getBoundingClientRect().width") == tip_width, "clock digits must keep their width"
                assert await evaluate(instance, """(() => {const r=document.querySelector('#tip').getBoundingClientRect();
                    return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight;})()""")
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("tool-clock-{}-{}.png".format(width, theme))).write_bytes(base64.b64decode(shot["data"]))
                await hover("clock-other")
        elapsed = await hover("clock-shell")
        await evaluate(instance, "window.clockReloadMarker=true; true")
        await instance.call("Page.reload", session=instance.page_session)
        await until(instance, "!window.clockReloadMarker")
        await bind()
        assert await hover("clock-shell") >= elapsed, "reload reset the call's clock"
        await evaluate(instance, "window.clockSocket=clockView.ws; clockView.ws.close(); true")
        await until(instance, "clockView.ws!==clockSocket && clockView.draftReady")
        assert await hover("clock-shell") >= elapsed, "reconnect reset the call's clock"
        # Complete the hovered call while the pointer stays on its status mark:
        # the bubble stays, its clock stopped at the call's own result.
        finished = db.add_event(2, "tool_result", {"tool_use_id": "clock-shell", "content": "Checks complete"})
        h.broadcast({"type": "event", "event": finished})
        completed = await took("Completed", events[0], finished)
        assert completed.startswith("Completed · ") and \
            elapsed <= clock_seconds(completed) <= finished["ts"] - events[0]["ts"] + 1, (completed, elapsed)
        await until(instance, "clockView.toolCards['clock-shell'].querySelector('.t-state').classList.contains('ok') && !document.querySelector('#tip').hidden && !document.querySelector('#tip').classList.contains('out') && document.querySelector('#tip .tip-card').textContent===%s" % json.dumps(completed))
        await asyncio.sleep(1.2)
        assert await evaluate(instance, "document.querySelector('#tip .tip-card').textContent") == completed, "a finished call's time must stand still"
        # A call that fails reads its time on the cross the same way.
        with patch.object(db, "time", SimpleNamespace(time=lambda: time.time() - 7)):
            failing = db.add_event(2, "tool_use", {"tool": "Bash", "tool_use_id": "clock-failed", "input": {"command": "npm run lint"}})
        h.broadcast({"type": "event", "event": failing})
        failure = db.add_event(2, "tool_result", {"tool_use_id": "clock-failed", "content": "exit 1", "is_error": True})
        h.broadcast({"type": "event", "event": failure})
        failed = await took("Failed", failing, failure)
        assert failed.startswith("Failed · ") and 7 <= clock_seconds(failed) <= 8, failed
        await until(instance, "!!clockView.toolCards['clock-failed'] && clockView.toolCards['clock-failed'].querySelector('.t-state').classList.contains('bad')")
        for width in (1440, 390):
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900 if width == 1440 else 844,
                "deviceScaleFactor": 1, "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                for tool_id, reading in (("clock-shell", completed), ("clock-failed", failed)):
                    assert await hover(tool_id, reading) == reading
                    # a bubble shown from another spot glides there; measure where it lands
                    await until(instance, "document.querySelector('#tip').getAnimations({subtree:true}).length===0")
                    bubble = await evaluate(instance, """(() => {const r=document.querySelector('#tip').getBoundingClientRect();
                        return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:innerWidth,height:innerHeight,
                            cls:document.querySelector('#tip').className,transform:document.querySelector('#tip').style.transform};})()""")
                    assert bubble["left"] >= 0 and bubble["right"] <= bubble["width"] and \
                        bubble["top"] >= 0 and bubble["bottom"] <= bubble["height"], (tool_id, width, theme, bubble)
                    if capture:
                        shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                        (BASE / "data" / ("tool-clock-{}-{}-{}.png".format(tool_id[6:], width, theme))).write_bytes(base64.b64decode(shot["data"]))
        await hover("clock-other")
        # An interrupted call can lack a tool_result. Its persisted turn ending
        # must still hide the clock, including if work continues immediately.
        stopped = db.add_event(2, "info", {"subtype": "interrupted", "text": "Turn interrupted by user"})
        h.broadcast({"type": "event", "event": stopped})
        await until(instance, "document.querySelector('#tip').hidden")
        assert await evaluate(instance, "tips.text(clockView.toolCards['clock-other'].querySelector('.t-state'))==='' && clockView.status==='running'")
        assert await evaluate(instance, "clockView.toolCards['clock-other'].querySelector('.t-state').textContent==='ended'")
        # The actual missing-result payload persists and travels over the
        # socket; it reads as an unknown interruption in every history window.
        from puppy import tool_calls
        pending = tool_calls.PendingTools()
        pending.observe("tool_use", events[1]["data"])
        h._emit("tool_result", next(pending.results(tool_calls.RESTARTED)))
        await until(instance, "clockView.toolCards['clock-other'].querySelector('.t-state').textContent==='interrupted'")
        assert await evaluate(instance, "tips.text(clockView.toolCards['clock-other'].querySelector('.t-state'))===''"), "an interrupted call has no time to read"
        for width in (1440, 390):
            await instance.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": 900 if width == 1440 else 844,
                "deviceScaleFactor": 1, "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                assert await evaluate(instance, """(() => {
                    const card=clockView.toolCards['clock-other'], mark=card.querySelector('.t-state');
                    const box=card.getBoundingClientRect(), r=mark.getBoundingClientRect();
                    const sample=document.createElement('span'); sample.style.color='var(--warn)'; document.body.append(sample);
                    const colour=getComputedStyle(sample).color; sample.remove();
                    return mark.classList.contains('warn') && mark.getAttribute('aria-label')==='interrupted' &&
                        getComputedStyle(mark).color===colour && r.left>=box.left && r.right<=box.right &&
                        !card.classList.contains('open') && !card.classList.contains('err') &&
                        card.textContent.includes('outcome is unknown');
                })()""")
        await evaluate(instance, "window.recoveryReloadMarker=true; true")
        await instance.call("Page.reload", session=instance.page_session)
        await until(instance, "!window.recoveryReloadMarker")
        await bind()
        assert await evaluate(instance, "clockView.toolCards['clock-other'].querySelector('.t-state').textContent==='interrupted'")
        # The history's own stamps give the same readings after a reload.
        assert await hover("clock-shell", completed) == completed, "reload changed a finished call's time"
        assert await hover("clock-failed", failed) == failed
    finally:
        h.status, h.active_since = "idle", None
        db.touch_session(2, status="idle", engine=engine)
        db.execute("DELETE FROM events WHERE session_id=? AND seq>=?", (2, events[0]["seq"]))
        runner.broadcast_sessions()
        await evaluate(instance, "closeTab(%s); activateTab('s:0:1'); applyTheme('dark'); window.demoView=state.views['s:0:1'].activeView(); true" % json.dumps(key))
        await instance.call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900,
            "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: per-tool hover clocks and recovered interruptions fit both themes and phone, survive reload/reconnect, and end on completion/interruption; finished calls read Completed or Failed with how long they took, unmoving and the same after a reload", flush=True)


async def engine_activity_checks(instance):
    result = await evaluate(instance, """(() => {
        const saved = {engines:state.engines, backends:state.backends,
            engCache:state.engCache, remoteOk:state.remoteOk,
            sessions:state.sessions, remoteSessions:state.remoteSessions,
            sessionFilter:state.sessionFilter};
        const engine = key => ({key,label:key,installed:true,auth:'ok',update_available:true});
        const read = () => [...document.querySelectorAll('.foot-eng')].map(row => {
            const icon=row.querySelector('.foot-engine-activity');
            const word=row.querySelector('.st-word');
            if (!icon) {
                const status=row.querySelector('.st');
                if (status.firstElementChild !== word) {
                    throw new Error('Idle engine status must start with its status word');
                }
                if (status.className !== 'st' || getComputedStyle(status).display !== 'block' ||
                    getComputedStyle(status).whiteSpace !== 'normal') {
                    throw new Error('Idle engine status must retain its original layout');
                }
                return null;
            }
            const a=icon.getBoundingClientRect(), b=word.getBoundingClientRect();
            const separator=icon.nextElementSibling;
            if (!separator.classList.contains('st-sep') || separator.textContent !== ' · ' ||
                separator.nextElementSibling !== word) {
                throw new Error('Active engine status must separate spinner and word with a middle dot');
            }
            const css=getComputedStyle(icon.querySelector('svg'));
            const probe=document.createElement('span');
            probe.style.color='var(--ok)'; row.appendChild(probe);
            const green=getComputedStyle(icon).color===getComputedStyle(probe).color;
            probe.remove();
            return {label:icon.getAttribute('aria-label'), width:a.width,height:a.height,
                gap:b.left-a.right, separatorWidth:separator.getBoundingClientRect().width,
                centered:Math.abs((a.top+a.height/2)-(b.top+b.height/2))<1,
                green, word:word.textContent,
                warning:word.classList.contains('warn'), animation:css.animationName,
                duration:css.animationDuration};
        });
        try {
            state.engines=[engine('claude'),engine('codex')];
            state.backends=[{id:999,name:'Workshop',capabilities:[]}];
            state.engCache={999:[engine('claude'),engine('codex')]};
            state.remoteOk={999:true};
            state.sessions=[{id:1,engine:'claude',model:'demo-a',status:'running',task:{parent:2}},
                {id:2,engine:'codex',model:'demo-b',status:'idle',queue:['waiting']}];
            state.remoteSessions={999:[{id:1,engine:'codex',model:'demo-c',status:'running'}]};
            state.sessionFilter='no matching sessions';
            renderFootEngines();
            const active=read();
            state.sessions[0].status='idle'; renderFootEngines();
            const stopped=read();
            state.remoteOk[999]=false; renderFootEngines();
            const offline=read();
            return {active,stopped,offline};
        } finally { Object.assign(state,saved); renderFootEngines(); }
    })()""")
    local, idle, other_idle, remote = result["active"]
    assert idle is None and other_idle is None, result
    for entry, model in [(local, "demo-a"), (remote, "demo-c")]:
        assert entry["label"] == "In use · " + model, result
        assert entry["width"] == entry["height"] == 10, result
        assert entry["gap"] == entry["separatorWidth"] > 0 and entry["centered"] and entry["green"], result
        assert entry["word"] == "Ready" and entry["warning"], result
        assert entry["animation"] == "spin" and entry["duration"] == "0.8s", result
    assert result["stopped"][:3] == [None, None, None], result
    assert result["stopped"][3] is not None, result
    assert result["offline"] == [None, None], result
    print("PASS: footer activity scopes running tasks to backend/engine, ignores queued/filtered rows, clears on stop/offline, and aligns a 10px spinner before Ready", flush=True)


async def terminal_io_checks(console):
    """Real input -> PTY -> xterm parsing/rendering, including resize delivery."""
    command = shlex.join([sys.executable, str(BASE / "tests/terminal_latency_bench.py"),
                          "--child", "--screen"])
    tab_id = terminal_id = ""
    try:
        tab_id = await evaluate(console, "openTermTab(0, %s, null, %s).id" %
                                (json.dumps(command), json.dumps(str(ROOT))))
        await evaluate(console, "window.ioView=state.views[%s]; true" % json.dumps(tab_id))
        await until(console, "!!ioView.term && !!ioView.dataSub")
        await evaluate(console, """window.ioText = () => {
            // the whole screen and the 50 lines above it: 'ready' is the
            // first row, which a screen taller than 50 rows still shows
            const b=ioView.term.buffer.active, lines=[];
            for (let i=Math.max(0,b.length-ioView.term.rows-50);i<b.length;i++)
                lines.push(b.getLine(i).translateToString(true));
            return lines.join('\\n');
        }; true""")
        await until(console, "ioText().includes('ready')")
        terminal_id = await evaluate(console, "ioView.tab.terminalId")
        await evaluate(console, "ioView.term.focus(); true")
        await console.call("Input.insertText", {"text": "p"}, session=console.page_session)
        await until(console, "ioText().trimEnd().endsWith('p')")
        # Fractional container changes within one cell must not emit resize
        # messages. A grid change must still reach the foreground PTY process.
        await evaluate(console, """window.ioResizes=[];
            const send=ioView.ws.send.bind(ioView.ws);
            ioView.ws.send=data=>{if(typeof data==='string' && JSON.parse(data).type==='resize')
                ioResizes.push(JSON.parse(data)); send(data);};
            window.ioWidth=ioView.mount.getBoundingClientRect().width;
            ioView.mount.style.width=(ioWidth-.01)+'px'; true""")
        await evaluate(console, "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        assert await evaluate(console, "ioResizes.length") == 0
        await evaluate(console, "ioView.mount.style.width=(ioWidth-80)+'px'; true")
        await until(console, "ioResizes.length===1 && ioText().includes('RESIZE '+ioView.term.cols+'x'+ioView.term.rows)")
        # Exercise the retained xterm parser, including UTF-8 split over PTY
        # reads and a burst much larger than the server's single-callback cap.
        await evaluate(console, """window.ioStart=performance.now(); window.ioFinished=null;
            window.ioRendered=false;
            window.ioParsed=ioView.term.onWriteParsed(()=>{
                if(ioText().includes('BURST DONE: café € 終')) ioFinished=performance.now()-ioStart;
            });
            window.ioRender=ioView.term.onRender(()=>{
                if(ioText().includes('BURST DONE: café € 終')) ioRendered=true;
            }); ioView.term.focus(); true""")
        await console.call("Input.insertText", {"text": "b"}, session=console.page_session)
        await until(console, "ioFinished!==null && ioRendered")
        elapsed = await evaluate(console, "ioFinished")
        await evaluate(console, "ioParsed.dispose(); ioRender.dispose(); true")
        # Input remains usable after the burst; there was no output loss or
        # parser overflow. Closing the tab disposes the resize subscription.
        await console.call("Input.insertText", {"text": "p"}, session=console.page_session)
        await until(console, "ioText().trimEnd().endsWith('p')")
        print("PASS: real terminal input, 3.6 MB burst parsed/rendered (%.1f ms), Unicode and foreground resize" % elapsed,
              flush=True)
    finally:
        if tab_id:
            await evaluate(console, "closeTab(%s); true" % json.dumps(tab_id))
        if terminal_id:
            await terminal.manager().close(terminal_id, "test finished")


async def start_stub_rfb(width=320, height=200):
    """The least of an RFB 3.8 server on loopback: no security, one Raw frame
    for each full request, nothing for an incremental one (a still screen)."""
    import struct

    async def serve(reader, writer):
        try:
            writer.write(b"RFB 003.008\n")
            await reader.readexactly(12)
            writer.write(b"\x01\x01")                      # one type: None
            await reader.readexactly(1)
            writer.write(struct.pack(">I", 0))
            await reader.readexactly(1)                      # ClientInit
            name = b"demo screen"
            writer.write(struct.pack(">HHBBBBHHHBBB3xI", width, height, 32, 24, 0, 1,
                                     255, 255, 255, 16, 8, 0, len(name)) + name)
            await writer.drain()
            while True:
                kind = (await reader.readexactly(1))[0]
                if kind == 0:
                    await reader.readexactly(19)
                elif kind == 2:
                    count = struct.unpack(">xH", await reader.readexactly(3))[0]
                    await reader.readexactly(4 * count)
                elif kind == 3:
                    incremental = (await reader.readexactly(9))[0]
                    if not incremental:
                        pixel = bytes((0x2a, 0x6f, 0xd8, 0))
                        writer.write(struct.pack(">BxHHHHHi", 0, 1, 0, 0, width, height, 0) +
                                     pixel * (width * height))
                        await writer.drain()
                elif kind == 4:
                    await reader.readexactly(7)
                elif kind == 5:
                    await reader.readexactly(5)
                elif kind == 6:
                    length = struct.unpack(">3xI", await reader.readexactly(7))[0]
                    await reader.readexactly(length)
                else:
                    return
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    return await asyncio.start_server(serve, "127.0.0.1", 0)


async def background_task_list_checks(instance):
    """The chat head's background-task count opens their list, in real
    layout. A session waits on three tasks the way a claude turn does after
    answering: a dev server started by a call 230 messages back - off the
    page the console loads - a log watch started near the end, and an agent
    whose call no event names. A real click on the chip opens the list under
    it on a desktop and a phone in both themes, inside the window, its rows
    one height with their glyphs centred in their rings, the clocks in the
    activity blue; Escape closes it with the focus back on the chip. A real
    click on the dev server's row loads its call into the transcript and
    lands on it, flashed, inside the transcript's box; the watch's row lands
    on its call on the page; the agent's row is no button, and names the
    engine, model and effort it runs on in a line of the body face under its
    name, whole and one line taller than the others. A task ending while the
    list is open redraws it in place, and the last one takes it away with the
    chip."""
    sid = db.create_session("Dev server preview", "claude", "/home/mira/projects/harbor",
                            "", "", "", "default")
    hub = runner.hub(sid)
    hub.status = "running"
    hub.active_since = time.time() - 900
    db.touch_session(sid, status="running")
    hub._emit("user", {"text": "Start the dev server for my phone, watch the build log, and have a helper check the card contrast."})
    hub._emit("tool_use", {"tool_use_id": "toolu_dev", "tool": "Bash", "input": {
        "command": "npm run dev -- --host --port 5173", "run_in_background": True}})
    hub._emit("tool_result", {"tool_use_id": "toolu_dev", "content": "Command running in background with ID: b7k2q9"})
    for index in range(230):
        hub._emit("assistant", {"text": "Checked card %d of the dashboard layout." % (index + 1)})
    hub._emit("tool_use", {"tool_use_id": "toolu_watch", "tool": "Monitor", "input": {
        "command": "tail -f logs/build.log | grep -i error"}})
    hub._emit("tool_result", {"tool_use_id": "toolu_watch", "content": "Monitoring started"})
    hub._emit("assistant", {"text": "The dev server is up on port 5173; I'm watching the build log."})
    hub._bg_tasks = [
        {"id": "b7k2q9", "type": "local_bash", "description": "Start the dev server for phone testing",
         "tool_use_id": "toolu_dev"},
        {"id": "m3x8rt", "type": "monitor_ws", "description": "Watch the build log for errors",
         "tool_use_id": "toolu_watch"},
        {"id": "a9c4fz", "type": "local_agent", "description": "Check card colour contrast",
         "engine": "claude", "model": "claude-agent-test-7", "effort": "xhigh"},
    ]
    hub._bg_wait_since = time.time()
    runner.broadcast_sessions()
    view = "state.views['s:0:%d'].activeView()" % sid
    chip = view + ".root.querySelector('.chip.background-tasks')"
    listed = "document.querySelector('.choice-menu.background-task-list')"

    async def press(point):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left",
                                                                 clickCount=1), session=instance.page_session)

    async def centre(script):
        return await evaluate(instance, """(() => { const n = %s; n.scrollIntoView({block: 'nearest', inline: 'nearest'});
            const b = n.getBoundingClientRect(); return {x: b.left + b.width / 2, y: b.top + b.height / 2}; })()""" % script)

    async def key(name):
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {
                "type": kind, "key": name, "code": name, "windowsVirtualKeyCode": 27},
                session=instance.page_session)

    try:
        await until(instance, "!!findSessionMeta(0,%d)" % sid)
        await evaluate(instance, "openSessionTab(0,%d,findSessionMeta(0,%d)); true" % (sid, sid))
        await until(instance, "!!state.views['s:0:%d'] && !!(%s) && (%s).textContent === '3 tasks'" % (sid, chip, chip))
        assert await evaluate(instance, "!%s.toolCards.toolu_dev && !!%s.toolCards.toolu_watch" % (view, view)), \
            "the dev server's call is off the loaded page, the watch's on it"
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await press(await centre(chip))
                await until(instance, "!!" + listed)
                geometry = await evaluate(instance, """(() => {
                    const menu = %s, anchor = %s, box = menu.getBoundingClientRect(), at = anchor.getBoundingClientRect();
                    const rows = [...menu.querySelectorAll('.background-task-row')];
                    const probe = document.createElement('span'); probe.style.color = 'var(--acc2)';
                    document.body.append(probe); const blue = getComputedStyle(probe).color; probe.remove();
                    return {
                      below: box.top >= at.bottom - 0.5, inside: box.left >= -0.5 && box.right <= innerWidth + 0.5 &&
                        box.bottom <= innerHeight + 0.5,
                      expanded: anchor.getAttribute('aria-expanded'),
                      count: menu.querySelector('.background-task-count').textContent,
                      kinds: rows.map(r => r.querySelector('.background-task-meta').textContent),
                      tags: rows.map(r => r.querySelector('.background-task-main').tagName),
                      heights: rows.map(r => Math.round(r.getBoundingClientRect().height * 2) / 2),
                      agents: rows.map(r => { const n = r.querySelector('.background-task-agent');
                          if (!n) return null; const meta = r.querySelector('.background-task-meta');
                          return {text: n.textContent, whole: n.scrollWidth <= n.clientWidth,
                            face: getComputedStyle(n).fontFamily === getComputedStyle(r).fontFamily,
                            line: n.getBoundingClientRect().height, under: n.getBoundingClientRect().top >=
                              r.querySelector('.background-task-name').getBoundingClientRect().bottom - 0.5 &&
                              n.getBoundingClientRect().bottom <= meta.getBoundingClientRect().top + 0.5}; }),
                      expected: backgroundTaskAgent(0, {engine: 'claude', model: 'claude-agent-test-7',
                          effort: 'xhigh'}).join(' · '),
                      centred: rows.every(r => { const ring = r.querySelector('.background-task-glyph').getBoundingClientRect(),
                          ink = r.querySelector('.background-task-glyph svg').getBoundingClientRect();
                          return Math.abs((ring.left + ring.right) - (ink.left + ink.right)) <= 1 &&
                                 Math.abs((ring.top + ring.bottom) - (ink.top + ink.bottom)) <= 1; }),
                      fits: rows.every(r => r.scrollWidth <= r.clientWidth + 1),
                      clocks: rows.slice(0, 2).every(r => /^\d+:\d\d$/.test(r.querySelector('.background-task-age').textContent) &&
                          getComputedStyle(r.querySelector('.background-task-age')).color === blue),
                    }; })()""" % (listed, chip))
                assert geometry["below"] and geometry["inside"], (name, theme, geometry)
                assert geometry["expanded"] == "true" and geometry["count"] == "3 running", (name, theme, geometry)
                assert geometry["kinds"] == ["Command · b7k2q9", "Watch · m3x8rt", "Agent · a9c4fz"], geometry
                assert geometry["tags"] == ["BUTTON", "BUTTON", "DIV"], geometry
                agent = geometry["agents"][2]
                assert geometry["agents"][:2] == [None, None] and agent, geometry
                assert agent["text"] == geometry["expected"] and agent["text"].startswith("Claude Code · ") and \
                    agent["text"].endswith(" effort"), (name, theme, agent, geometry["expected"])
                assert agent["whole"] and agent["face"] and agent["under"], (name, theme, agent)
                heights = geometry["heights"]
                assert heights[0] == heights[1] and abs(heights[2] - heights[0] - agent["line"]) <= 1.5, \
                    (name, theme, heights, agent)
                if os.environ.get("BGTASK_SHOT"):
                    await asyncio.sleep(.3)   # the float's own entrance
                    box = await evaluate(instance, "(() => { const b = %s.getBoundingClientRect(); "
                                         "return {x: b.left, y: b.top, width: b.width, height: b.height, "
                                         "scale: 2}; })()" % listed)
                    shot = await instance.call("Page.captureScreenshot", {"format": "png", "clip": box},
                                               session=instance.page_session)
                    Path(os.environ["BGTASK_SHOT"], "tasks-%s-%s.png" % (name, theme)).write_bytes(
                        base64.b64decode(shot["data"]))
                assert geometry["centred"] and geometry["fits"] and geometry["clocks"], (name, theme, geometry)
                assert await evaluate(instance, "document.activeElement === " + listed), \
                    "the keys land on the list at once"
                await key("Escape")
                await until(instance, "!%s && document.activeElement === %s && (%s).getAttribute('aria-expanded') === 'false'"
                            % (listed, chip, chip))
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "applyTheme('dark'); true")
        # the call off the page is loaded and landed on, inside the transcript's box
        await press(await centre(chip))
        await until(instance, "!!" + listed)
        await press(await centre(listed + ".querySelector('.background-task-row')"))
        await until(instance, "!%s && !!%s.toolCards.toolu_dev && %s.toolCards.toolu_dev.classList.contains('search-flash')"
                    % (listed, view, view))
        # the landing's smooth scroll runs from the foot of a long transcript
        await until(instance, """(() => { const v = %s, card = v.toolCards.toolu_dev.getBoundingClientRect(),
            box = v.scroll.getBoundingClientRect(); return card.top >= box.top - 1 && card.bottom <= box.bottom + 1; })()""" % view)
        # the list follows the tasks while it is open, and goes with the last
        await evaluate(instance, "%s.returnToTail(false); true" % view)
        await until(instance, "!(%s).detached && !!(%s).toolCards.toolu_watch" % (view, view))
        await press(await centre(chip))
        await until(instance, "!!" + listed)
        hub._bg_tasks = hub._bg_tasks[1:]
        hub._publish_background()
        await until(instance, "!!%s && %s.querySelector('.background-task-count').textContent === '2 running' && "
                              "(%s).textContent === '2 tasks'" % (listed, listed, chip))
        await press(await centre(listed + ".querySelector('.background-task-row')"))
        await until(instance, "!%s && %s.toolCards.toolu_watch.classList.contains('search-flash')" % (listed, view))
        await press(await centre(chip))
        await until(instance, "!!" + listed)
        hub._bg_tasks = []
        hub._publish_background()
        await until(instance, "!%s && !(%s)" % (listed, chip))

        # A row's end is its stop. The node's own stop is stood in for here
        # (the engine's side is exercise_claude_background_turn's): a real
        # click on the square asks in the row - red, Keep focused, and not a
        # pixel of the text, the glyph or the row moving - on a desktop and a
        # phone in both themes; a real double click only asks; Escape takes
        # it back; a real click on Stop sends one request and the task goes.
        stops = []

        async def stand_in_stop(task_id):
            stops.append(task_id)
            hub._bg_tasks = [row for row in hub._bg_tasks if row["id"] != task_id]
            hub._publish_background()
            return {"ok": True, "task_id": task_id}

        hub._task_stop_ready = lambda session=None: True
        hub.stop_background_task = stand_in_stop
        hub._bg_tasks = [
            {"id": "b7k2q9", "type": "local_bash", "description": "Start the dev server for phone testing",
             "tool_use_id": "toolu_dev"},
            {"id": "m3x8rt", "type": "monitor_ws", "description": "Watch the build log for errors",
             "tool_use_id": "toolu_watch"},
            {"id": "a9c4fz", "type": "local_agent", "description": "Check card colour contrast"},
        ]
        hub._publish_background()
        await until(instance, "(%s) && (%s).textContent === '3 tasks' && %s.backgroundStoppable" % (chip, chip, view))
        first_row = listed + ".querySelector('.background-task-row')"
        square = first_row + ".querySelector('.background-task-stop')"
        measure = """(() => { const row = %s, r = n => { const b = n.getBoundingClientRect();
            return [b.left, b.top, b.width, b.height]; };
          return {row: r(row), glyph: r(row.querySelector('.background-task-glyph')),
            name: r(row.querySelector('.background-task-name')), meta: r(row.querySelector('.background-task-meta')),
            end: r(row.querySelector('.background-task-end')), state: row.querySelector('.background-task-end').dataset.state,
            text: row.querySelector('.background-task-name').textContent + '|' + row.querySelector('.background-task-meta').textContent,
            fits: row.scrollWidth <= row.clientWidth + 1 &&
              [...row.querySelectorAll('.background-task-confirm .btn')].every(b => b.getBoundingClientRect().right <= row.getBoundingClientRect().right + 0.5),
            tint: getComputedStyle(row).backgroundColor,
            keep: document.activeElement === row.querySelector('.background-task-keep')}; })()""" % first_row
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await asyncio.sleep(.4)   # the theme's colour transitions
                await press(await centre(chip))
                await until(instance, "!!" + listed)
                await asyncio.sleep(.3)   # the float's own 2px entrance
                before = await evaluate(instance, measure)
                assert before["state"] == "rest", before
                await press(await centre(square))
                await until(instance, "(%s).querySelector('.background-task-end').dataset.state === 'confirm'" % first_row)
                await asyncio.sleep(.2)   # the tint's transition
                after = await evaluate(instance, measure)
                tint = await evaluate(instance, """(() => { const p = document.createElement('span');
                    p.style.backgroundColor = 'var(--err-dim)'; document.body.append(p);
                    const c = getComputedStyle(p).backgroundColor; p.remove(); return c; })()""")
                for part in ("row", "glyph", "name", "meta", "end"):
                    assert before[part] == after[part], (name, theme, part, before[part], after[part])
                assert before["text"] == after["text"], (name, theme, after)
                assert after["fits"] and after["keep"] and after["tint"] == tint, (name, theme, after, tint)
                assert stops == [], "the square only asks"
                await key("Escape")
                await until(instance, "!!%s && (%s).querySelector('.background-task-end').dataset.state === 'rest' && "
                                      "document.activeElement === %s" % (listed, first_row, square))
                back = await evaluate(instance, measure)
                assert all(back[part] == before[part] for part in ("row", "glyph", "name", "meta", "end")), \
                    (name, theme, back, before)
                await key("Escape")
                await until(instance, "!" + listed)
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "applyTheme('dark'); true")
        # a real double click on the square asks and no more: Stop stands
        # where the square was, and the second press is no confirmation
        await press(await centre(chip))
        await until(instance, "!!" + listed)
        point = await centre(square)
        for count in (1, 2):
            for kind in ("mousePressed", "mouseReleased"):
                await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left",
                                                                     clickCount=count), session=instance.page_session)
        await until(instance, "(%s).querySelector('.background-task-end').dataset.state === 'confirm'" % first_row)
        await asyncio.sleep(.5)
        assert stops == [], stops
        # a real click on Stop sends it, once, and the task leaves the list
        await press(await centre(first_row + ".querySelector('.background-task-yes')"))
        await until(instance, "!!%s && %s.querySelector('.background-task-count').textContent === '2 running' && "
                              "(%s).textContent === '2 tasks'" % (listed, listed, chip))
        assert stops == ["b7k2q9"], stops
        assert await evaluate(instance, "%s.querySelector('.background-task-meta').textContent" % first_row) == \
            "Watch · m3x8rt"
        await key("Escape")
        await until(instance, "!" + listed)
        hub._bg_tasks = []
        hub._publish_background()
        await until(instance, "!(%s)" % chip)
    finally:
        await evaluate(instance, "closeTab('s:0:%d'); activateTab('s:0:1'); applyTheme('dark'); true" % sid)
        hub.status = "idle"
        hub._bg_tasks = []
        hub._bg_wait_since = None
        runner.drop_hub(sid)
        db.delete_session(sid)
        runner.broadcast_sessions()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: the background-task count opens their list under it on desktop and phone in both themes, "
          "rows one height with centred glyphs and blue clocks, an agent's engine, model and effort whole on a line of its own, Escape back to the chip, a real click landing "
          "a call off the page and one on it, live redraws and the list gone with the last task; a real click "
          "on a row's stop asks in the row without moving a pixel of it, Escape takes it back, a double "
          "click only asks, and a real click on Stop sends one request and the task goes", flush=True)


async def running_list_checks(instance, sid, capture=False):
    """What a backend already runs, recovered in real layout. The node starts
    a browser and a terminal for a session the way an agent does while no
    console watches - no tab for either - and this console finds them: the
    session's chat head shows a chip for each, and a real click on the browser
    chip opens its tab beside the chat with its screen live. A second agent
    browser keeps New browser a dialog, which lists it first and the one in a
    tab after it, on a desktop and a phone in both themes, nothing spilling
    out of the dialog; a real click on its row shows it. New terminal lists
    the agent's terminal and a real click attaches a tab to it by its ID, and
    New VNC connection lists a connection the catalog names. Last, the node
    dials a loopback screen and binds it to the session as an agent's connect
    does: the chat head shows its chip in the browser chip's own face, and a
    real click opens its tab beside the chat, live and tied to the session."""
    page = await browser.manager().create(origin="agent", owner_session=sid)
    second = None
    shell = await terminal.manager().create(command="", cwd=str(ROOT), origin="agent", owner_session=sid)
    rfb = screen = None
    bid_js = "0"

    async def press(point):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left",
                                                                 clickCount=1), session=instance.page_session)

    async def centre(script):
        return await evaluate(instance, """(() => { const n = %s; n.scrollIntoView({block: 'nearest'});
            const b = n.getBoundingClientRect(); return {x: b.left + b.width / 2, y: b.top + b.height / 2}; })()""" % script)

    async def menu(act):
        await press(await centre("document.querySelector('.workspace-pane.focused .tab-add-wrap .icon-btn')"))
        await until(instance, "!$('tab-add-menu').classList.contains('hidden')")
        await press(await centre("document.querySelector('#tab-add-menu button[data-act=%s]')" % act))

    rows_js = """[...document.querySelectorAll('.modal .running-item')].map(n => ({
        name: n.querySelector('.si-name').textContent, word: n.querySelector('.ri-state').textContent,
        sub: n.querySelector('.ri-sub').textContent}))"""
    fits_js = """(() => { const box = document.querySelector('.modal .running-box');
        const dialog = box.closest('.modal').getBoundingClientRect(), list = box.querySelector('.running-list');
        const rows = [...box.querySelectorAll('.running-item')];
        return {inside: rows.every(n => { const r = n.getBoundingClientRect();
                    return r.left >= dialog.left - 0.5 && r.right <= dialog.right + 0.5; }),
                sideways: list.scrollWidth > list.clientWidth + 1,
                cut: rows.every(n => { const sub = n.querySelector('.ri-sub');
                    return sub.scrollWidth <= sub.clientWidth + 1 || getComputedStyle(sub).textOverflow === 'ellipsis'; }),
                above: box.getBoundingClientRect().bottom <=
                    box.closest('form').querySelector('.m-btns').getBoundingClientRect().top + 0.5}; })()"""
    try:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        # a console opened after the agent made them - another machine's, say
        await instance.call("Page.reload", session=instance.page_session)
        await until(instance, "typeof state !== 'undefined' && state.sessions.length > 0")
        await evaluate(instance, "openSessionTab(0, %d, findSessionMeta(0, %d)); true" % (sid, sid))
        view = "sessionViewFor(0, %d)" % sid
        await until(instance, "!!%s && %s.draftReady" % (view, view))
        chip = lambda kind, ident: ("[...%s.root.querySelectorAll('.chip.%s')].find(n => "
                                    "n.textContent === '%s %s')" % (view, kind, kind.capitalize(), ident))
        await until(instance, "!!(%s) && !!(%s)" % (chip("browser", page.browser_id), chip("terminal", shell.terminal_id)))
        assert await evaluate(instance, "!state.tabs.some(t => t.id === 'b:0:%s')" % page.browser_id), \
            "the agent's browser has no tab here yet"
        await press(await centre(chip("browser", page.browser_id)))
        await until(instance, "state.active === 'b:0:%s' && state.views['b:0:%s'] && "
                              "state.views['b:0:%s'].screen.classList.contains('live')"
                    % ((page.browser_id,) * 3))
        order = await evaluate(instance, """(() => { const pane = workspacePaneForTab('s:0:%d');
            return pane.tabs.indexOf('b:0:%s') - pane.tabs.indexOf('s:0:%d'); })()"""
                               % (sid, page.browser_id, sid))
        assert order == 1, ("the browser opens beside its chat", order)
        await evaluate(instance, "activateTab('s:0:%d'); true" % sid)

        # New browser lists what the backend holds: the hidden one first
        second = await browser.manager().create(origin="agent", owner_session=sid)
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                if width == 390:
                    await evaluate(instance, "openBrowserFromMenu(state.activeGroup); true")
                else:
                    await menu("new-browser")
                await until(instance, "document.querySelectorAll('.modal .running-item').length === 2")
                rows = await evaluate(instance, rows_js)
                assert [r["name"] for r in rows] == ["Browser " + second.browser_id, "Browser " + page.browser_id], rows
                assert rows[1]["word"] == "In a tab here" and rows[0]["word"] in ("Running", "Idle"), rows
                assert rows[0]["sub"].startswith("Started by an agent · Harbor dashboard"), rows
                fits = await evaluate(instance, fits_js)
                assert fits == {"inside": True, "sideways": False, "cut": True, "above": True}, (name, theme, fits)
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("running-browser-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
                await evaluate(instance, "document.querySelector('.modal #nb-cancel').click(); true")
                await until(instance, "!document.querySelector('.modal .running-box')")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "applyTheme('dark'); true")
        await menu("new-browser")
        await until(instance, "document.querySelectorAll('.modal .running-item').length === 2")
        await press(await centre("document.querySelector('.modal .running-item')"))
        await until(instance, "!document.querySelector('.modal') && state.active === 'b:0:%s'" % second.browser_id)

        # New terminal: the agent's terminal, attached by its ID
        await menu("new-terminal")
        await until(instance, "[...document.querySelectorAll('.modal .running-item')].some(n => "
                              "n.querySelector('.si-name').textContent === 'Terminal %s')" % shell.terminal_id)
        rows = await evaluate(instance, rows_js)
        mine = next(r for r in rows if r["name"] == "Terminal " + shell.terminal_id)
        assert mine["word"] == "Running" and mine["sub"].startswith(shell.command + " · Harbor dashboard · "), mine
        assert (await evaluate(instance, fits_js))["inside"]
        if capture:
            shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
            (BASE / "data" / "running-terminal-desktop-dark.png").write_bytes(base64.b64decode(shot["data"]))
        await press(await centre("[...document.querySelectorAll('.modal .running-item')].find(n => "
                                 "n.querySelector('.si-name').textContent === 'Terminal %s')" % shell.terminal_id))
        await until(instance, "state.tabs.some(t => t.type === 'term' && t.terminalId === '%s' && t.id === state.active)"
                    % shell.terminal_id)
        await until(instance, "Object.values(state.views).some(v => v.tab && v.tab.terminalId === '%s' && "
                              "v.ws && v.ws.readyState === 1)" % shell.terminal_id)
        assert shell.viewer_count() >= 1, "the tab is a viewer of the agent's own terminal"
        assert await evaluate(instance, "[...%s.root.querySelectorAll('.chip.terminal')].length" % view) == 1, \
            "one chip, the tab's"

        # New VNC connection lists what the node answers (a connection it holds, as its route says)
        from puppy import vnc as vnc_module
        listed = [{"id": "VNC1", "host": "192.168.1.40", "port": 5901, "label": "Lab desk", "origin": "agent",
                   "connected": True, "view_only": False, "viewers": 0, "width": 1920, "height": 1080,
                   "name": "lab", "error": "", "created_at": time.time()}]
        with patch.object(vnc_module.manager(), "instance_payloads", return_value=listed):
            await menu("new-vnc")
            await until(instance, "document.querySelectorAll('.modal .running-item').length === 1")
            rows = await evaluate(instance, rows_js)
            assert rows[0]["name"] == "Lab desk" and rows[0]["word"] == "Connected" and \
                rows[0]["sub"].startswith("VNC VNC1 · 192.168.1.40:5901 · Started by an agent"), rows
            assert (await evaluate(instance, fits_js))["above"]
            if capture:
                shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                (BASE / "data" / "running-vnc-desktop-dark.png").write_bytes(base64.b64decode(shot["data"]))
            await evaluate(instance, "document.querySelector('.modal #nv-cancel').click(); true")
        await until(instance, "!document.querySelector('.modal')")

        # A screen the session's agent chose: its chip, the browser chip's face, a press showing it
        await evaluate(instance, "activateTab('s:0:%d'); true" % sid)
        rfb = await start_stub_rfb()
        screen = await vnc_module.manager().create(host="127.0.0.1", port=rfb.sockets[0].getsockname()[1],
                                                   origin="agent")
        vnc_module.manager().bind(sid, screen.vnc_id)
        vnc_chip = ("[...%s.root.querySelectorAll('.chip.vnc')].find(n => n.textContent === 'VNC %s')"
                    % (view, screen.vnc_id))
        await until(instance, "!!(%s)" % vnc_chip)
        assert await evaluate(instance, "!state.tabs.some(t => t.id === 'v:0:%s')" % screen.vnc_id), \
            "the agent's screen has no tab here yet"
        face = await evaluate(instance, """(() => {
            const pick = n => { const c = getComputedStyle(n);
              return [c.backgroundColor, c.color, c.borderTopColor, c.borderRadius, c.height, c.fontSize,
                      c.cursor, n.tagName, !!n.querySelector('svg')]; };
            return {vnc: pick(%s), browser: pick(%s), label: (%s).getAttribute('aria-label')}; })()"""
                             % (vnc_chip, "%s.root.querySelector('.chip.browser, .chip.terminal')" % view, vnc_chip))
        assert face["vnc"] == face["browser"], ("the VNC chip wears the browser chip's face", face)
        assert face["label"] == "Show VNC " + screen.vnc_id, face
        if capture:
            shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
            (BASE / "data" / "running-vnc-chip-desktop-dark.png").write_bytes(base64.b64decode(shot["data"]))
        await press(await centre(vnc_chip))
        await until(instance, "state.active === 'v:0:%s' && state.tabs.find(t => t.id === 'v:0:%s').sid === %d"
                    % (screen.vnc_id, screen.vnc_id, sid))
        await until(instance, "state.views['v:0:%s'] && state.views['v:0:%s'].ws && "
                              "state.views['v:0:%s'].ws.readyState === 1" % ((screen.vnc_id,) * 3))
        order = await evaluate(instance, """(() => { const pane = workspacePaneForTab('s:0:%d');
            return pane.tabs.indexOf('v:0:%s') - pane.tabs.indexOf('s:0:%d'); })()"""
                               % (sid, screen.vnc_id, sid))
        assert order == 1, ("the screen opens beside its chat", order)
        assert screen.viewer_count() >= 1, "the tab is a viewer of the agent's own connection"
        await evaluate(instance, "activateTab('s:0:%d'); true" % sid)
        assert await evaluate(instance, "[...%s.root.querySelectorAll('.chip.vnc')].length" % view) == 1, \
            "one chip, the tab's"
    finally:
        await evaluate(instance, """document.querySelectorAll('.modal #nb-cancel, .modal #nt-cancel, .modal #nv-cancel')
            .forEach(n => n.click());
            for (const t of [...state.tabs]) if (t.type === 'browser' || (t.type === 'term' && t.terminalId === %s))
              closeTab(t.id); activateTab('s:0:%d'); applyTheme('dark'); true""" % (json.dumps(shell.terminal_id), sid))
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        for made in (page, second):
            if made is not None:
                try:
                    await browser.manager().close(made.browser_id)
                except Exception:
                    pass
        try:
            await terminal.manager().close(shell.terminal_id, "test finished")
        except Exception:
            pass
        if screen is not None:
            await evaluate(instance, "if (state.tabs.some(t => t.id === 'v:0:%s')) closeTab('v:0:%s'); true"
                           % (screen.vnc_id, screen.vnc_id))
            try:
                await vnc_module.manager().close(screen.vnc_id, "test finished")
            except Exception:
                pass
        if rfb is not None:
            rfb.close()
    print("PASS: what a backend already runs - an agent's browser and terminal for a session with no tab here, "
          "found by the chat head's chips (a real click opening the browser beside its chat, live) and listed by "
          "New browser, New terminal and New VNC connection on a desktop and a phone in both themes, a real "
          "click on a row showing that browser or attaching a tab to that terminal; and an agent's VNC screen's "
          "chip in the browser chip's face, a real click showing it live beside its chat", flush=True)


async def popout_checks(instance, sid, capture=False):
    """A session tab moved to a window of its own. A real right-click on the
    tab offers Move to new window first, and a real click on it opens a real
    window - the managed browser follows it as it follows any popup - holding
    the session alone: its one tab, Main and the tasks, the chat and the
    composer, with no sidebar, burger or +, filling the window on a desktop
    and a phone in both themes. The tab leaves the main window; the new one
    saves no layout, keeps a history of its own, follows the main window's
    theme and closes with its tab, handing the browser back to the main
    window, where the session is put back where it was."""
    tab_id = "s:0:%d" % sid
    tab_js = json.dumps(tab_id)
    main_target = instance.page_target
    popup_target, extra, before = "", "", None

    async def press(point, button="left"):
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(
                point, type=kind, button=button, clickCount=1,
                buttons=(2 if button == "right" else 1) if kind == "mousePressed" else 0),
                session=instance.page_session)

    async def centre(script):
        return await evaluate(instance, """(() => { const b = (%s).getBoundingClientRect();
            return {x: b.left + b.width / 2, y: b.top + b.height / 2}; })()""" % script)

    menu_rows = """[...document.querySelector('.menu.dyn').children]
        .map(node => node.classList.contains('menu-sep') ? '-' : node.textContent)"""
    outer_tab = "document.querySelector('.workspace-pane .tab[data-tab-id=\"%s\"]')" % tab_id
    shape = """(() => {
        const shown = node => !!node && getComputedStyle(node).display !== 'none' &&
            node.getBoundingClientRect().width > 0;
        const pane = document.querySelector('.workspace-pane');
        const bar = pane.querySelector(':scope > .tabbar');
        const tabs = [...bar.querySelectorAll('.tab')];
        const view = state.views[%s], chat = view.activeView(), r = pane.getBoundingClientRect();
        return {
            popout: document.documentElement.classList.contains('popout'),
            side: shown($('side')), edge: shown($('drawer-edge')), backdrop: shown($('side-backdrop')),
            panes: document.querySelectorAll('.workspace-pane').length,
            tabs: tabs.map(t => t.querySelector('.t-title').textContent),
            draggable: tabs.map(t => t.draggable),
            burger: !!bar.querySelector('.burger'), add: !!bar.querySelector(':scope > .tab-add-wrap'),
            fills: Math.abs(r.left) < .5 && Math.abs(r.right - innerWidth) < .5 &&
                Math.abs(r.bottom - innerHeight) < .5,
            strip: [...view.root.querySelectorAll('.task-tabbar .tab')]
                .map(t => t.querySelector('.t-title').textContent),
            head: shown(chat.root.querySelector('.chat-head')),
            prompts: chat.root.querySelectorAll('.msg-user').length,
            composer: shown(chat.composer.box),
            stateTabs: state.tabs.length, layout: localStorage.getItem('puppy.tabs'),
        };
    })()""" % tab_js
    try:
        before = await evaluate(instance, """(() => {
            activateTab(%s);
            const pane = workspacePaneForTab(%s);
            return {pane: pane.id, index: pane.tabs.indexOf(%s), tabs: state.tabs.length};
        })()""" % (tab_js, tab_js, tab_js))
        await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        await press(await centre(outer_tab), "right")
        await until(instance, "!!document.querySelector('.menu.dyn')")
        rows = await evaluate(instance, menu_rows)
        assert rows[:2] == ["Move to new window", "-"], rows
        await press(await centre("document.querySelector('.menu.dyn').children[0]"))
        end = time.monotonic() + 10
        while instance.page_target == main_target and time.monotonic() < end:
            await asyncio.sleep(.05)
        popup_target = instance.page_target
        assert popup_target != main_target, "the press opened a real window"
        await until(instance, "location.search === %s && typeof state !== 'undefined' && "
                              "state.authed && !!state.views[%s] && state.views[%s].activeView().draftReady"
                    % (json.dumps("?popout=" + tab_id), tab_js, tab_js))
        attached = await instance.call("Target.attachToTarget", {"targetId": main_target, "flatten": True})
        extra = attached["sessionId"]
        main = await evaluate_in(instance, extra, """({tabs: state.tabs.map(t => t.id),
            layout: localStorage.getItem('puppy.tabs'), menus: document.querySelectorAll('.menu.dyn').length})""")
        assert tab_id not in main["tabs"] and len(main["tabs"]) == before["tabs"] - 1, (before, main)
        assert main["menus"] == 0, main
        assert '"%s"' % tab_id not in main["layout"], ("the main window saved its layout without the tab", main)
        # A popup by the browser's own account: no toolbar, so nothing to tell
        # (a mouse stands in for this headless browser's missing pointer).
        with_mouse = """(() => { const media = window.matchMedia;
            window.matchMedia = q => q === '(hover:hover) and (pointer:fine)' ? {matches: true} : media.call(window, q);
            try { return {toolbar: window.toolbar.visible, tab: popoutOpenedAsTab()}; }
            finally { window.matchMedia = media; } })()"""
        seen = await evaluate(instance, with_mouse)
        assert seen == {"toolbar": False, "tab": False}, ("the press opened a popup, not a tab", seen)

        for width, height, scale, name in [(1280, 800, 1, "desktop"), (390, 844, 2, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": scale,
                "mobile": name == "phone"}, session=instance.page_session)
            for theme in ("dark", "light"):
                # the main window's switch; this window follows it through storage
                await evaluate_in(instance, extra, "applyTheme(%s); true" % json.dumps(theme))
                await until(instance, "document.documentElement.classList.contains('light') === %s"
                            % json.dumps(theme == "light"))
                await evaluate(instance, "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                got = await evaluate(instance, shape)
                context = (name, theme, got)
                assert got["popout"] and not got["side"] and not got["edge"] and not got["backdrop"], context
                assert got["panes"] == 1 and got["tabs"] == ["Harbor dashboard"], context
                assert got["draggable"] == [False] and not got["burger"] and not got["add"], context
                assert got["fills"] and got["head"] and got["composer"] and got["prompts"] > 0, context
                assert got["strip"][0] == "Main" and len(got["strip"]) >= 2, context
                assert got["stateTabs"] == 1 and got["layout"] == main["layout"], context
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("popout-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
        await evaluate_in(instance, extra, "applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1280, "height": 800, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)

        # Its own history: a task picked from the strip, and Back to Main.
        await press(await centre("state.views[%s].root.querySelectorAll('.task-tabbar .tab')[1]" % tab_js))
        await until(instance, "state.views[%s].selected !== %d" % (tab_js, sid))
        await evaluate(instance, "history.back(); true")
        await until(instance, "state.views[%s].selected === %d" % (tab_js, sid))
        assert await evaluate(instance, "localStorage.getItem('puppy.tabs')") == main["layout"], \
            "nothing in this window ever writes the main window's layout"

        # Its tab's menu is the session's, without the move it already made.
        await press(await centre(outer_tab), "right")
        await until(instance, "!!document.querySelector('.menu.dyn')")
        rows = await evaluate(instance, menu_rows)
        assert "Move to new window" not in rows and rows[0] == "Rename", rows
        await evaluate(instance, "closeAllMenus(null); true")

        # Its tab's close closes the window, and the browser goes back to the main one.
        await press(await centre(outer_tab + ".querySelector('.t-close')"))
        end = time.monotonic() + 10
        while instance.page_target in ("", popup_target) and time.monotonic() < end:
            await asyncio.sleep(.05)
        assert instance.page_target == main_target, "the window closed with its tab"
        popup_target = ""
        await until(instance, "location.search === '' && typeof state !== 'undefined' && state.authed")

        # The same window opened as a plain tab - what a browser set to put new
        # windows in tabs makes of the request - knows it is one.
        await evaluate(instance, "window.open(%s, '_blank'); true" % json.dumps("/?popout=" + tab_id))
        end = time.monotonic() + 10
        while instance.page_target == main_target and time.monotonic() < end:
            await asyncio.sleep(.05)
        popup_target = instance.page_target
        assert popup_target != main_target, "the plain tab opened"
        await until(instance, "location.search === %s && typeof state !== 'undefined' && state.authed"
                    % json.dumps("?popout=" + tab_id))
        seen = await evaluate(instance, with_mouse)
        assert seen == {"toolbar": True, "tab": True}, ("a tab the browser chose is told apart", seen)
        await evaluate(instance, "window.close(); true")
        end = time.monotonic() + 10
        while instance.page_target in ("", popup_target) and time.monotonic() < end:
            await asyncio.sleep(.05)
        assert instance.page_target == main_target, "the plain tab closed"
        popup_target = ""
        await until(instance, "location.search === '' && typeof state !== 'undefined' && state.authed")
        print("PASS: a session tab moved to a window of its own - a real right-click and press open a real "
              "popup (no toolbar, by the browser's own account) holding the session alone (its tab, Main and "
              "the tasks, the chat and the composer; no sidebar, burger or +) on a desktop and a phone in both "
              "themes, the tab leaving the main window; the window saving no layout, keeping its own history, "
              "following the main window's theme and closing with its tab; the same page opened as a plain "
              "tab knowing it is one", flush=True)
    finally:
        if extra:
            try:
                await instance.call("Target.detachFromTarget", {"sessionId": extra})
            except Exception:
                pass
        if popup_target:
            try:
                await instance.call("Target.closeTarget", {"targetId": popup_target})
            except Exception:
                pass
            end = time.monotonic() + 10
            while instance.page_target != main_target and time.monotonic() < end:
                await asyncio.sleep(.05)
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
        # the session goes back to its place in the main window, for what follows
        await evaluate(instance, """(() => {
            openSessionTab(0, %d, findSessionMeta(0, %d));
            const id = %s, home = workspacePanes().find(pane => pane.id === %s);
            const now = workspacePaneForTab(id);
            if (home && now) {
                now.tabs.splice(now.tabs.indexOf(id), 1);
                home.tabs.splice(Math.min(%d, home.tabs.length), 0, id);
                home.active = id;
                normalizeWorkspace();
                activateTab(id);
            }
            window.demoView = state.views[id].activeView();
            return true;
        })()""" % (sid, sid, tab_js, json.dumps(before and before["pane"]),
                   before["index"] if before else 0))
        await until(instance, "!!demoView.sharedDraft && demoView.draftReady")


async def engine_terminal_checks(console, sid):
    """The footer's engine names as links to the engine's own CLI, in a real
    browser: the plain text's face to the pixel with the pointer's cursor the
    only tell; a real click opening a terminal the node starts as the CLI
    itself in its scratch home, the tab named for it; the CLI's own quit
    ending the pane with Close terminal and Start Claude Code; a fresh start
    from that button in the same home; the name pressed again going to the
    live tab; and Close terminal closing it on the node."""
    script = ROOT / "fake-claude"
    script.write_text("#!/bin/sh\nprintf 'PUPPY_CLI_HOME=%s\\n' \"$PWD\"\nread -r line\nexit 0\n",
                      encoding="utf-8")
    script.chmod(0o755)
    cli_tmp = ROOT / "tmp"
    cli_tmp.mkdir(exist_ok=True)
    home = cli_tmp / ("puppy-cli-%d" % os.geteuid()) / "claude"
    claude = next(driver for driver in all_drivers() if driver.key == "claude")

    def stub_cli(key):
        assert key == "claude", key
        return claude, str(script)

    local = "document.querySelector('#foot-engines .foot-engine-group[data-node-key=\"local\"]')"
    # The face, against the same rows drawn by a node without the route: the
    # name is a button whose letters stand exactly where the plain text's
    # stood, in the row's font and colour, with no box of its own, the status
    # word where it was - and the pointer's cursor, which the plain text
    # never had. The letters are read the same way in both: a range over the
    # text node, the button's own box being the line it sits on.
    face = await evaluate(console, """(() => {
        const local = () => %s;
        const measure = () => [...local().querySelectorAll('.foot-eng')].map(row => {
            const button = row.querySelector('.foot-eng-open');
            const text = button ? button.firstChild : [...row.childNodes].find(n => n.nodeType === 3);
            const range = document.createRange(); range.selectNode(text);
            const rect = range.getBoundingClientRect();
            const style = getComputedStyle(button || row);
            const status = row.querySelector('.st').getBoundingClientRect();
            return {name: text.textContent, link: !!button, cursor: style.cursor,
                type: [style.fontFamily, style.fontSize, style.fontWeight, style.lineHeight,
                       style.color, style.letterSpacing, style.textTransform].join('|'),
                box: [rect.left, rect.top, rect.width, rect.height].map(v => Math.round(v * 2) / 2),
                status: Math.round(status.left * 2) / 2,
                row: Math.round(row.getBoundingClientRect().height * 2) / 2,
                background: style.backgroundColor, border: style.borderStyle,
                padding: style.padding, margin: style.margin,
                label: button ? button.getAttribute('aria-label') : null};
        });
        const saved = state.nodeCapabilities;
        try {
            state.nodeCapabilities = saved.filter(c => c !== 'terminal-engine-cli');
            renderFootEngines();
            const plain = measure();
            state.nodeCapabilities = saved;
            renderFootEngines();
            return {plain, links: measure()};
        } finally { state.nodeCapabilities = saved; renderFootEngines(); }
    })()""" % local)
    assert [row["name"] for row in face["links"]] == ["Claude Code", "Codex", "OpenCode"], face
    for plain, link in zip(face["plain"], face["links"]):
        assert not plain["link"] and link["link"], (plain, link)
        assert plain["cursor"] != "pointer" and link["cursor"] == "pointer", (plain, link)
        assert link["label"] == "Open %s in a terminal on Studio" % link["name"], link
        for key in ("name", "type", "box", "status", "row"):
            assert plain[key] == link[key], (key, plain, link)
        assert link["background"] == "rgba(0, 0, 0, 0)" and link["border"] == "none", link
        assert link["padding"] == "0px" and link["margin"] == "0px", link

    tab_count = await evaluate(console, "state.tabs.length")
    button = "%s.querySelector('.foot-eng-open')" % local
    centre = "(() => { const r = %s.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()"

    async def click(selector):
        point = await evaluate(console, centre % selector)
        for kind in ("mousePressed", "mouseReleased"):
            await console.call("Input.dispatchMouseEvent", {
                "type": kind, **point, "button": "left", "clickCount": 1},
                session=console.page_session)

    async def press_enter():
        await evaluate(console, "cliView.term.focus(); true")
        for kind in ("keyDown", "keyUp"):
            await console.call("Input.dispatchKeyEvent", {
                "type": kind, "key": "Enter", "code": "Enter",
                "text": "\r" if kind == "keyDown" else "",
                "windowsVirtualKeyCode": 13}, session=console.page_session)

    first = second = None
    try:
        with patch.object(terminal, "_engine_cli", stub_cli), \
                patch.object(terminal.tempfile, "gettempdir", return_value=str(cli_tmp)):
            # A real click on the name: one terminal tab, asking the node for
            # the engine, which starts the CLI itself where it keeps it.
            await click(button)
            await until(console, "state.tabs.length === %d && state.tabs[state.tabs.length - 1].type === 'term' && "
                                 "state.tabs[state.tabs.length - 1].engine === 'claude'" % (tab_count + 1))
            await evaluate(console, "window.cliTab = state.tabs[state.tabs.length - 1]; "
                                    "window.cliView = state.views[cliTab.id]; true")
            await until(console, "!!cliView && !!cliView.term && !!cliView.dataSub && !!cliTab.terminalId")
            await evaluate(console, """window.cliText = () => {
                const b = cliView.term.buffer.active, lines = [];
                for (let i = 0; i < b.length; i++) lines.push(b.getLine(i).translateToString(true));
                return lines.join('\\n');
            }; true""")
            first = terminal.manager().get(await evaluate(console, "cliTab.terminalId"))
            assert first.engine == "claude" and first.engine_label == "Claude Code", first.status_payload()
            assert first.cwd == str(home) and home.is_dir(), first.cwd
            assert first.command == shlex.quote(str(script)), first.command
            await until(console, "cliText().includes('PUPPY_CLI_HOME=%s')" % home)
            assert await evaluate(console, "cliTab.cmd === '' && cliTab.cwd === ''"), "the node chose both"
            # the tab is named for the CLI and is the one on screen
            assert await evaluate(console, "state.active === cliTab.id && document.querySelector('.tab.active .t-title').textContent") == \
                "Claude Code %s @ Studio" % first.terminal_id
            # the name pressed again goes to this tab and opens nothing
            await evaluate(console, "activateTab('s:0:%d'); true" % sid)
            await until(console, "state.active === 's:0:%d'" % sid)
            await click(button)
            await until(console, "state.active === cliTab.id")
            assert await evaluate(console, "state.tabs.length") == tab_count + 1
            assert terminal.manager().engine_instances("claude") == [first]
            # The CLI's own quit ends the terminal in the pane - under its
            # name, with Close terminal and Start Claude Code, no shell.
            await press_enter()
            await until(console, "cliView.isDead()")
            pane = await evaluate(console, """(() => {
                const dead = cliView.root.querySelector('.term-dead');
                return {message: dead.querySelector('.term-dead-message').textContent,
                    buttons: [...dead.querySelectorAll('button')].map(b => [b.textContent, b.classList.contains('btn-pri')])};
            })()""")
            assert pane == {"message": "Claude Code ended",
                            "buttons": [["Close terminal", False], ["Start Claude Code", True]]}, pane
            assert not first.running and first.ended_reason == "Claude Code ended"
            assert terminal.manager().engine_instances("claude") == []
            # Start Claude Code starts the CLI again: a new terminal in the
            # same home, the old one released on the node.
            await click("cliView.root.querySelector('.term-dead-new')")
            await until(console, "!cliView.isDead() && cliTab.terminalId !== %s && !!cliView.dataSub" %
                        json.dumps(first.terminal_id))
            second = terminal.manager().get(await evaluate(console, "cliTab.terminalId"))
            assert second.engine == "claude" and second.cwd == str(home), second.status_payload()
            await until(console, "cliText().includes('PUPPY_CLI_HOME=%s')" % home)
            try:
                terminal.manager().get(first.terminal_id)
            except terminal.TerminalError:
                pass
            else:
                raise AssertionError("the ended terminal was kept on the node")
            assert await evaluate(console, "document.querySelector('.tab.active .t-title').textContent") == \
                "Claude Code %s @ Studio" % second.terminal_id
            # Close terminal takes the tab and the node's terminal with it.
            await press_enter()
            await until(console, "cliView.isDead()")
            await click("cliView.root.querySelector('.term-dead-close')")
            await until(console, "!state.tabs.some(t => t.id === cliTab.id) && state.tabs.length === %d" % tab_count)
            try:
                terminal.manager().get(second.terminal_id)
            except terminal.TerminalError:
                pass
            else:
                raise AssertionError("Close terminal left the terminal on the node")
        print("PASS: footer engine names are links with the plain face; a real click opens the CLI in its "
              "scratch home, the CLI's quit ends the pane with Close terminal and Start Claude Code, "
              "a restart reuses the home, the name pressed again goes to the live tab", flush=True)
    finally:
        await evaluate(console, "if (window.cliTab && state.tabs.some(t => t.id === cliTab.id)) closeTab(cliTab.id); true")
        for instance in (first, second):
            if instance is not None:
                await terminal.manager().close(instance.terminal_id, "test finished")


async def agent_notes_checks(console, app):
    """Notes larger than the size set in Settings: the limit saved by real keys
    and a press, the marks red in the console's own error tone on a real file's
    size, the tooltip that says why, a file edited past the limit turning its
    mark by itself, and the editor's sizes following the text - measured on a
    desktop and a phone in both themes. The limit off, nothing is red."""
    shots = os.environ.get("NOTES_SHOT")
    projects = [ROOT / name for name in ("notes-large", "notes-small")]
    for project, kb in zip(projects, (60, 4)):
        project.mkdir()
        (project / "AGENTS.md").write_text("# Harbor notes\n" + "Keep the tide tables in step with the port. \n" * (kb * 22))
    (projects[0] / "CLAUDE.md").write_text("Answer briefly.\n")
    sids = [db.create_session(name, "claude", str(project), "", "", "", "default")
            for name, project in zip(("Harbor guide", "Tide tables"), projects)]
    original = session_directories.inspect

    async def shot(name):
        if not shots:
            return
        data = await console.call("Page.captureScreenshot", {"format": "png"}, session=console.page_session)
        Path(shots, name + ".png").write_bytes(base64.b64decode(data["data"]))

    async def press(expression):
        spot = await evaluate(console, "(() => { const n = %s; n.scrollIntoView({block:'center'});"
                              " const r = n.getBoundingClientRect();"
                              " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()" % expression)
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            await console.call("Input.dispatchMouseEvent", {"type": kind, **spot, "button": "left", "clickCount": 1},
                               session=console.page_session)

    async def typed(text):
        await console.call("Input.insertText", {"text": text}, session=console.page_session)

    async def apply(value):
        await evaluate(console, "openSettingsTab(); true")
        field = "document.getElementById('set-notes-limit')"
        await until(console, "!!" + field)
        await press(field)
        await evaluate(console, field + ".select(); true")
        await typed(value)
        await press(field + ".closest('form').querySelector('button')")

    def mark(sid):
        return "document.querySelector('.sess-item[data-session-key=\"0:%d\"] .si-notes')" % sid
    tone = """(() => { const of = (n, name) => { const probe = document.createElement('i');
        probe.style.color = 'var(' + name + ')'; document.body.append(probe);
        const same = getComputedStyle(n).color === getComputedStyle(probe).color; probe.remove(); return same; };
        return %s; })()"""

    def inspect(cwd):
        return True if cwd in DEMO_GIT else original(cwd)

    with patch.object(session_directories, "inspect", inspect), \
            patch.object(session_directories, "CHECK_SECONDS", .3):
        worker = session_directories._lifecycle(app)
        await worker.__anext__()
        try:
            await until(console, "!!%s && %s.classList.contains('has')" % (mark(sids[0]), mark(sids[0])))
            assert await evaluate(console, "document.querySelectorAll('.si-notes.large').length") == 0
            await apply("1.5")
            refused = "[...document.querySelectorAll('.settings .form-error')].find(n => /whole number of KB/.test(n.textContent))"
            await until(console, "!!" + refused)
            await apply("32")
            await until(console, "document.getElementById('set-notes-note').textContent === 'Files over 32 KB are shown in red'")
            assert agent_notes.limit_kb() == 32 and not await evaluate(console, "!!" + refused)
            await until(console, mark(sids[0]) + ".classList.contains('large')")
            for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
                await console.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1 if width > 400 else 2,
                    "mobile": name == "phone"}, session=console.page_session)
                for theme in ("dark", "light"):
                    where = (name, theme)
                    await evaluate(console, "applyTheme(%s); $('app').classList.add('side-open'); true" % json.dumps(theme))
                    await asyncio.sleep(.3)
                    assert await evaluate(console, tone % ("of(%s, '--err') && !of(%s, '--err')" % (
                        mark(sids[0]), mark(sids[1])))), where
                    await shot("notes-sidebar-%s-%s" % where)
                    card = await evaluate(console, """(() => {
                        $('app').classList.remove('side-open');
                        const field = document.getElementById('set-notes-limit'), card = field.closest('.card');
                        card.scrollIntoView({block: 'center'});
                        const box = n => { const r = n.getBoundingClientRect(); return [r.left, r.right]; };
                        const [left, right] = box(card);
                        return {fits: card.scrollWidth <= card.clientWidth,
                            inside: [...card.querySelectorAll('input,button,p,.usage-refresh-note')]
                                .filter(n => n.getClientRects().length).every(n => box(n)[0] >= left && box(n)[1] <= right)};
                    })()""")
                    assert card["fits"] and card["inside"], (where, card)
                    await asyncio.sleep(.1)
                    await shot("notes-settings-%s-%s" % where)
                    await evaluate(console, "modalAgentNotes(0, sessionsFor(0).find(s => s.id === %d)); true" % sids[0])
                    size = "document.querySelectorAll('.agent-notes-size')"
                    await until(console, size + ".length === 2")
                    seen = await evaluate(console, """(() => {
                        const sizes = [...%s], of = (n, name) => { const probe = document.createElement('i');
                            probe.style.color = 'var(' + name + ')'; document.body.append(probe);
                            const same = getComputedStyle(n).color === getComputedStyle(probe).color; probe.remove(); return same; };
                        return {texts: sizes.map(n => n.textContent), red: sizes.map(n => of(n, '--err')),
                            ends: sizes.map(n => Math.round(n.getBoundingClientRect().right)),
                            remove: sizes.map(n => Math.round(n.nextElementSibling.getBoundingClientRect().left)),
                            lines: sizes.map(n => n.getBoundingClientRect().height),
                            name: sizes.map(n => n.parentNode.firstElementChild.scrollWidth <= n.parentNode.firstElementChild.clientWidth + 1),
                            fits: sizes.every(n => n.parentNode.scrollWidth <= n.parentNode.clientWidth)};
                    })()""" % size)
                    assert re.match(r"5\d\.\d KB · over 32 KB$|6\d\.\d KB · over 32 KB$", seen["texts"][0]), (where, seen)
                    assert seen["texts"][1] == "0.1 KB" and seen["red"] == [True, False], (where, seen)
                    assert seen["ends"][0] == seen["ends"][1] and seen["remove"] == [seen["ends"][0] + 8] * 2, (where, seen)
                    assert seen["fits"] and all(seen["name"]) and max(seen["lines"]) < 20, (where, seen)
                    await shot("notes-editor-%s-%s" % where)
                    if where == ("desktop", "dark"):
                        # the size is the text's own as it is typed, and nothing else on its line moves
                        steady = "[...document.querySelectorAll('.agent-notes-head')[1].querySelectorAll('.agent-notes-name,.agent-notes-remove')]" \
                            ".map(n => n.getBoundingClientRect().left).join()"
                        before = await evaluate(console, steady)
                        await press("document.querySelectorAll('.agent-notes-text')[1]")
                        await evaluate(console, "document.querySelectorAll('.agent-notes-text')[1].select(); true")
                        await typed("x" * 33000)
                        await until(console, size + "[1].textContent === '32.3 KB · over 32 KB'")
                        assert await evaluate(console, steady) == before
                    await evaluate(console, "document.querySelector('#agent-notes-cancel').click(); true")
            await console.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=console.page_session)
            await evaluate(console, "applyTheme('dark'); true")
            # why it is red, on a hover
            spot = await evaluate(console, "(() => { const r = %s.getBoundingClientRect();"
                                  " return {x: r.left + r.width / 2, y: r.top + r.height / 2}; })()" % mark(sids[0]))
            await console.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **spot}, session=console.page_session)
            await until(console, "document.getElementById('tip')?.hidden === false && "
                        "/^Over the 32 KB limit\\nAGENTS\\.md · \\d+\\.\\d KB$/.test(document.getElementById('tip').textContent)")
            await shot("notes-tip")
            # a note an agent edits in place turns its mark by itself
            with (projects[1] / "AGENTS.md").open("a") as handle:
                handle.write("More of the same.\n" * 2000)
            await until(console, mark(sids[1]) + ".classList.contains('large')")
            await apply("0")
            await until(console, "document.querySelectorAll('.si-notes.large').length === 0")
            assert agent_notes.limit_kb() == 0
            assert await evaluate(console, "document.getElementById('set-notes-note').textContent") == "Off"
        finally:
            await worker.aclose()
            agent_notes.set_limit(0)
            for sid in sids:
                db.delete_session(sid)
            runner.broadcast_sessions()
            await evaluate(console, "closeTab('settings'); $('app').classList.remove('side-open'); applyTheme('dark'); true")
            await console.call("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=console.page_session)
    print("PASS: notes over the size set in Settings are red in the sidebar, sized in the editor, "
          "on desktop and phone in both themes", flush=True)


async def backend_columns_checks(console):
    """Different capability lists and upgrade labels share column edges."""
    await evaluate(console, """closeTab('settings');
        for (const [id, name] of [[991,'Studio'], [992,'Workshop render station']]) {
            const capabilities = ['browser','remote-upgrade','browser-shared-storage'];
            if (id === 991) capabilities.push('browser-software-webgl');
            state.backends.push({id, name, capabilities, role:'backend', url:'https://studio.example.test',
                remote_version:id === 991 ? %s : '1.0.100', availability:{state:'offline'}});
            state.remoteOk[id] = false;
        }
        state.remoteBrowser[991] = {enabled:true};
        state.remoteBrowserStatus[991] = {enabled:true, available:true, shared_storage:false, software_webgl:true};
        openSettingsTab(); true""" % json.dumps(webui.__version__))
    try:
        await until(console, "document.querySelectorAll('#be-list>.be-row').length >= 2")
        for width in (1440, 800, 390):
            await console.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 900, "mobile": False, "deviceScaleFactor": 1},
                session=console.page_session)
            rows = await evaluate(console, """[...document.querySelectorAll('#be-list>.be-row')].slice(-2).map(row => {
                const buttons = [...row.querySelectorAll('.be-actions button')];
                const cells = [row.querySelector('.be-details'), row.querySelector('.be-toggles'), ...buttons];
                const [browser, webgl] = [...row.querySelectorAll('.be-browser-options label')]
                    .flatMap(label => [...label.getClientRects()]);
                return {edges:cells.map(e => {const r=e.getBoundingClientRect();return [r.left,r.right]}),
                    webglBelow:!!webgl && webgl.left === browser.left && webgl.top >= browser.bottom,
                    lines:new Set(buttons.map(b => b.getBoundingClientRect().top)).size,
                    status:buttons[2].textContent, switches:[...row.querySelectorAll('.be-auto-label')]
                        .filter(label => label.getClientRects().length).map(label => label.textContent)};
            })""")
            first, second = rows
            assert [first["status"], second["status"]] == ["Current", "Unavailable"], rows
            assert first["switches"] == ["Auto-upgrade", "Browser", "Software WebGL", "Shared cookies"], rows
            assert first["webglBelow"] and not second["webglBelow"], rows
            assert second["switches"] == ["Auto-upgrade", "Browser", "Shared cookies"], rows
            assert first["edges"] == second["edges"], (width, rows)
            assert first["lines"] == second["lines"] == (2 if width == 390 else 1)
    finally:
        await evaluate(console, """closeTab('settings'); state.backends=state.backends.filter(b=>![991,992].includes(b.id));
            delete state.remoteOk[991]; delete state.remoteOk[992];
            delete state.remoteBrowser[991]; delete state.remoteBrowserStatus[991]; true""")
        await console.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "mobile": False, "deviceScaleFactor": 1}, session=console.page_session)
    print("PASS: backend column edges match on desktop, tablet and phone", flush=True)


async def browser_webgl_checks(console):
    """Run on a Chromium distribution with WebGL and SwiftShader bundled."""
    await evaluate(console, "openSettingsTab(); true")
    control = "document.getElementById('set-browser-webgl')"
    await until(console, control + " && !" + control + ".disabled")
    assert await evaluate(console, control + ".closest('label').previousElementSibling.contains(document.getElementById('set-browser'))")
    assert not await evaluate(console, control + ".checked")
    await evaluate(console, control + ".click(); true")
    await until(console, "state.browserStatus?.software_webgl === true && !" + control + ".disabled")
    master = "document.getElementById('set-browser')"
    await evaluate(console, master + ".click(); true")
    await until(console, "state.browserStatus?.enabled === false && !" + master + ".disabled")
    assert await evaluate(console, control + ".closest('label').getClientRects().length === 0")
    await evaluate(console, master + ".click(); true")
    await until(console, control + ".checked && !" + control + ".disabled && " +
                control + ".closest('label').getClientRects().length === 1")
    page = await browser.manager().create()
    pixels = """['webgl','webgl2'].map(name => {
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = 2;
        const gl = canvas.getContext(name);
        if (!gl) return null;
        gl.clearColor(0.2, 0.4, 0.6, 1);
        gl.clear(gl.COLOR_BUFFER_BIT);
        const pixel = new Uint8Array(4);
        gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
        return [...pixel, gl.getError()];
    })"""
    try:
        expected = [[51, 102, 153, 255, 0]] * 2
        assert await evaluate(page, pixels) == expected
        await evaluate(console, control + ".click(); true")
        await until(console, "state.browserStatus?.software_webgl === false && !" + control + ".disabled")
        assert await evaluate(page, pixels) == expected, "a running browser keeps its launch setting"
    finally:
        await browser.manager().close(page.browser_id)
    print("PASS: Settings enables WebGL 1 and 2 pixel rendering in a new managed browser; "
          "switching it off keeps that browser usable", flush=True)


async def browser_cursor_checks(console):
    """Actual CDP hit testing -> authenticated viewer socket -> image cursor."""
    page = await browser.manager().create()
    tab_id = ""
    try:
        await evaluate(console, "openBrowserTab(0, %s); true" % json.dumps(page.browser_id))
        await until(console, "Object.values(state.views).some(v => v instanceof BrowserView && v.cursorSupported)")
        await evaluate(console, "window.cursorView=Object.values(state.views).find(v => v instanceof BrowserView); true")
        tab_id = await evaluate(console, "cursorView.tab.id")
        await until(console, "cursorView.screen.classList.contains('live')")
        html = """<!doctype html><style>
          body {margin:0} .box {position:absolute;left:20px;width:180px;height:35px}
          #link:hover {cursor:zoom-in}
        </style>
        <a class=box id=link style="top:20px" href="#">Link</a>
        <input class=box style="top:70px" value="Text field">
        <div class=box style="top:120px;cursor:ew-resize">Resize</div>
        <div class=box id=dynamic style="top:170px;cursor:grab">Drag</div>
        <div class=box style="top:220px;cursor:url(data:image/png;base64,AA==),crosshair">Image fallback</div>
        <div class=box style="top:270px;cursor:none">Hidden cursor</div>
        <div class=box id=shadow style="top:320px"></div>
        <iframe class=box style="top:370px;border:0" srcdoc="<style>body{margin:0;cursor:help}</style>Frame"></iframe>
        <div class=box style="top:420px">Selectable text</div>
        <button class=box style="top:470px" disabled>Disabled</button>
        <div class=box style="top:520px;cursor:default">Default</div>
        <script>document.querySelector('#shadow').attachShadow({mode:'closed'}).innerHTML =
          '<div style="height:35px;cursor:cell">Closed shadow root</div>';</script>"""
        tree = await page.call("Page.getFrameTree", session=page.page_session)
        await page.call("Page.setDocumentContent", {
            "frameId": tree["frameTree"]["frame"]["id"], "html": html}, session=page.page_session)
        await until(page, "document.querySelector('iframe').contentDocument.body?.textContent === 'Frame'")

        async def hover(x, y, expected):
            # Map viewport CSS pixels onto the actual streamed image, also
            # exercising letterboxing and the input relay's normalized points.
            point = await evaluate(console, """(() => {const r=cursorView.screen.getBoundingClientRect();
                return {x:r.left+r.width*%s/%s, y:r.top+r.height*%s/%s};})()""" %
                (x, page.viewport["width"], y, page.viewport["height"]))
            await console.call("Input.dispatchMouseEvent", {"type":"mouseMoved", **point},
                               session=console.page_session)
            await until(console, "cursorView.screen.style.cursor === %s" % json.dumps(expected))

        for y, expected in [(25, "zoom-in"), (80, "text"), (130, "ew-resize"),
                            (180, "grab"), (230, "crosshair"), (280, "none"),
                            (330, "cell"), (380, "help"), (425, "text"),
                            (480, "default")]:
            await hover(30, y, expected)
        await hover(30, 80, "text")
        point = await evaluate(console, """(() => {const r=cursorView.screen.getBoundingClientRect();
            return {x:r.left+r.width*30/%s,y:r.top+r.height*80/%s};})()""" %
            (page.viewport["width"], page.viewport["height"]))
        for kind in ("mousePressed", "mouseReleased"):
            await console.call("Input.dispatchMouseEvent", {
                "type": kind, **point, "button": "left", "clickCount": 1},
                session=console.page_session)
        for kind in ("keyDown", "keyUp"):
            await console.call("Input.dispatchKeyEvent", {
                "type": kind, "key": "z", "code": "KeyZ", "text": "z" if kind == "keyDown" else ""},
                session=console.page_session)
        await until(page, "document.querySelector('input').value.includes('z')")
        print("PASS: native click and typing traverse the embedded viewer into the real page input", flush=True)
        await hover(30, 180, "grab")
        # No mouse movement or visual change: CSS cursor alone must refresh.
        await evaluate(page, "document.querySelector('#dynamic').style.cursor='wait'; true")
        await until(console, "cursorView.screen.style.cursor === 'wait'")
        await hover(30, 25, "zoom-in")
        await until(console, "cursorView.screen.tagName === 'IMG' && cursorView.screen.naturalWidth === cursorView.frameW && cursorView.screen.naturalHeight === cursorView.frameH")
        await evaluate(console, "cursorView.onVisibility(false);true")
        await evaluate(page, """(() => {const cover=document.createElement('div');
          cover.style.cssText='position:fixed;inset:0;background:rgb(19,93,171)';
          document.body.appendChild(cover);return true;})()""")
        assert await evaluate(console, "cursorView.fpsFrames === 0")
        await evaluate(console, "cursorView.onVisibility(true);true")
        await until(console, """(() => {
          const canvas=document.createElement('canvas');canvas.width=canvas.height=1;
          const ctx=canvas.getContext('2d');
          ctx.drawImage(cursorView.screen,20,20,1,1,0,0,1,1);
          const p=ctx.getImageData(0,0,1,1).data;
          return Math.abs(p[0]-19)<5 && Math.abs(p[1]-93)<5 && Math.abs(p[2]-171)<5;
        })()""")
        print("PASS: real decoded image dimensions, hidden-viewer draw suppression and fresh pixels on resume", flush=True)
        await hover(31, 25, "default")
        await page.call("Page.navigate", {"url":"about:blank"}, session=page.page_session)
        await until(console, "cursorView.screen.style.cursor === 'default'")
        await console.call("Input.dispatchMouseEvent", {"type":"mouseMoved", "x":1,"y":1},
                           session=console.page_session)
        await until(console, "cursorView.cursorPoint === null && cursorView.cursorTimer === null && cursorView.screen.style.cursor === ''")
        print("PASS: real embedded cursor hover CSS, inputs, resize, image fallback, none, closed shadow DOM, iframe, text, disabled controls, stationary changes, navigation and leave", flush=True)
    finally:
        if tab_id:
            await evaluate(console, "closeTab(%s); true" % json.dumps(tab_id))
        await browser.manager().close(page.browser_id, "Cursor test finished")


async def browser_drag_checks(console):
    """A press in the browser pane is the page's until it is released, through
    every real layer: real mouse events in the console, its viewer socket, and
    a real page in another Chromium, read back from that page. A real drag
    moves the page's own scrollbar (the report: the wheel worked, the thumb did
    not follow); run off the stage and released over the sidebar it keeps
    following and the page is not left holding a button. Dragging selects text
    and moves a slider, page scripts see event.buttons, and a native drag of a
    link leaves the page taking clicks."""
    page = await browser.manager().create()
    tab_id = ""
    try:
        await evaluate(console, "openBrowserTab(0, %s); true" % json.dumps(page.browser_id))
        await until(console, "Object.values(state.views).some(v => v instanceof BrowserView && v.tab.browserId === %s && v.screen.classList.contains('live'))"
                    % json.dumps(page.browser_id))
        await evaluate(console, "window.dragView=Object.values(state.views).find(v => v instanceof BrowserView && v.tab.browserId === %s); true"
                       % json.dumps(page.browser_id))
        tab_id = await evaluate(console, "dragView.tab.id")
        html = """<!doctype html><style>
          body {margin:0;font:16px sans-serif} .b {position:absolute;left:20px}
        </style>
        <div style="height:6000px"></div>
        <a class=b id=link href="#moved" style="top:20px">A link to drag</a>
        <div class=b id=text style="top:70px;width:500px">Selectable words to drag across</div>
        <input class=b id=range type=range min=0 max=100 value=0 style="top:120px;width:300px">
        <button class=b id=button style="top:170px;width:120px;height:30px"
          onclick="window.clicks=(window.clicks||0)+1">Press</button>
        <script>
          window.moves=[];addEventListener('mousemove',e=>moves.push(e.buttons));
          window.drags=[];for(const t of ['dragstart','dragend'])addEventListener(t,e=>drags.push(t));
        </script>"""
        tree = await page.call("Page.getFrameTree", session=page.page_session)
        await page.call("Page.setDocumentContent", {
            "frameId": tree["frameTree"]["frame"]["id"], "html": html}, session=page.page_session)
        await until(page, "document.querySelector('#button') !== null && innerHeight > 0")
        # the frame of this page has to have reached the screen before its
        # pixels mean anything; the viewport is the one this pane asked for
        await until(console, "dragView.screen.naturalWidth === %d" % page.viewport["width"])

        async def place(x, y):
            return await evaluate(console, """(() => {const r=dragView.screen.getBoundingClientRect();
                return {x:r.left+r.width*%s/%s, y:r.top+r.height*%s/%s};})()""" %
                (x, page.viewport["width"], y, page.viewport["height"]))

        async def real(kind, point, button="none", buttons=0, clicks=0):
            await console.call("Input.dispatchMouseEvent", {
                "type": kind, "x": point["x"], "y": point["y"], "button": button,
                "buttons": buttons, "clickCount": clicks}, session=console.page_session)

        async def drag_to(point):
            await real("mouseMoved", point, "left", 1)
            await asyncio.sleep(.06)

        async def press(point):
            await real("mouseMoved", point)
            await asyncio.sleep(.06)
            await real("mousePressed", point, "left", 1, 1)
            await asyncio.sleep(.06)

        width, height = page.viewport["width"], page.viewport["height"]
        bar = width - 7
        assert await evaluate(page, "innerWidth - document.documentElement.clientWidth") >= 8, \
            "the page draws a scrollbar to drag"
        assert await evaluate(page, "scrollY") == 0

        # the report: a real drag on the page's own scrollbar scrolls it
        await press(await place(bar, 30))
        for step in range(1, 5):
            await drag_to(await place(bar, 30 + step * height * .1))
        await until(page, "scrollY > 1000")
        inside = await evaluate(page, "scrollY")
        # off the stage it keeps following: over the sidebar, the thumb still
        # tracks the pointer's height with the page's x held at its edge
        stage = await evaluate(console, """(() => {const r=dragView.stage.getBoundingClientRect();
            return {left:r.left, top:r.top, right:r.right, bottom:r.bottom};})()""")
        assert stage["left"] > 60, stage
        outside = await place(bar, 30 + height * .6)
        outside["x"] = stage["left"] - 40
        await drag_to(outside)
        await until(page, "scrollY > %d" % inside)
        off_stage = await evaluate(page, "scrollY")
        # released over the sidebar: the release still reaches the page
        await real("mouseReleased", outside, "left", 0, 1)
        await asyncio.sleep(.25)
        await evaluate(page, "moves.length=0; true")
        hover = await place(bar, 30)
        await real("mouseMoved", hover)
        await asyncio.sleep(.3)
        assert await evaluate(page, "scrollY") == off_stage, "the thumb was let go with the release"
        hover = await place(300, 300)
        await real("mouseMoved", hover)
        await until(page, "moves.length > 0")
        assert set(await evaluate(page, "moves")) == {0}, "the page holds no button after a release off the stage"
        print("PASS: a real drag moves a real page's scrollbar in the browser pane, follows off the stage, and lets go on a release over the sidebar", flush=True)

        # dragging also selects, moves a slider, and page scripts see it held
        await evaluate(page, "scrollTo(0,0); moves.length=0; true")
        await until(page, "scrollY === 0")
        await press(await place(24, 80))
        for x in (80, 140, 200):
            await drag_to(await place(x, 80))
        await real("mouseReleased", await place(200, 80), "left", 0, 1)
        await until(page, "getSelection().toString().length > 3")
        assert 1 in await evaluate(page, "moves"), "event.buttons says a button is held"
        await evaluate(page, "getSelection().removeAllRanges(); true")
        await press(await place(26, 128))
        for x in (80, 140, 200):
            await drag_to(await place(x, 128))
        await real("mouseReleased", await place(200, 128), "left", 0, 1)
        await until(page, "Number(document.querySelector('#range').value) > 30")
        # a native drag starts and ends, and the page goes on taking clicks
        await evaluate(page, "drags.length=0; window.clicks=0; true")
        await press(await place(40, 28))
        for y in (60, 100, 140):
            await drag_to(await place(120, y))
        await real("mouseReleased", await place(120, 140), "left", 0, 1)
        await until(page, "drags.includes('dragstart') && drags.includes('dragend')")
        button = await place(60, 185)
        await press(button)
        await real("mouseReleased", button, "left", 0, 1)
        await until(page, "window.clicks === 1")
        print("PASS: drags select text, move a slider and start and end a native drag in the browser pane, event.buttons is true to them, and the page goes on taking clicks", flush=True)
    finally:
        if tab_id:
            await evaluate(console, "closeTab(%s); true" % json.dumps(tab_id))
        await browser.manager().close(page.browser_id, "Drag test finished")


async def host_section_checks(instance, capture=False):
    # Add an invented reachable peer to exercise Latency as well as the two
    # sections a standalone instance has. Pause polling while using this data.
    # An ordinary state refresh replaces state.backends and would drop the
    # invented peer mid-check, so pin it behind an accessor for the duration
    # rather than re-injecting it and hoping no refresh lands in between.
    await evaluate(instance, """window.sectionSaved={backends:state.backends, remoteOk:state.remoteOk};
        clearTimeout(hostPanel.timer); hostPanel.timer=null;
        window.sectionPeer={id:998,name:'Workshop',capabilities:[]};
        window.sectionBackends=state.backends;
        Object.defineProperty(state,'backends',{configurable:true,
            get(){return [...window.sectionBackends, window.sectionPeer];},
            set(value){window.sectionBackends=value.filter(b=>b.id!==998);}});
        window.sectionOk={...state.remoteOk,998:true};
        window.sectionOkView=new Proxy(window.sectionOk,{
            get:(t,k)=>k==='998'?true:t[k],
            set:(t,k,v)=>{if(k!=='998')t[k]=v; return true;}});
        Object.defineProperty(state,'remoteOk',{configurable:true,
            get(){return window.sectionOkView;},
            set(value){Object.assign(window.sectionOk, value);}});
        hostPanel.latency=[{id:998,name:'Workshop',ok:true,ms:2.4}];
        renderHostPanel(); true""")
    # Warm the controller's real sampler without a panel read, then let the
    # first authenticated latency GET draw that history in both viewport sizes.
    peer = web.Application()
    async def ping(_request):
        return web.json_response({"ok": True})
    peer.router.add_get("/api/ping", ping)
    server = TestServer(peer)
    await server.start_server()
    url = str(server.make_url("")).rstrip("/")
    db.execute("INSERT INTO backends(id,name,url,urls,token,created_at) VALUES(?,?,?,?,?,?)",
               (998, "Workshop", url, json.dumps([url]), "demo-token", time.time()))
    backends._mark_backend_online(998)
    interval = backends.LATENCY_INTERVAL_SECONDS
    backends.LATENCY_INTERVAL_SECONDS = .02
    await backends.start_latency_worker(None)
    try:
        deadline = time.monotonic() + 3
        while len(backends._latency.get(998, {}).get("history", [])) < 3:
            assert time.monotonic() < deadline, "latency worker did not collect history"
            await asyncio.sleep(.01)
        backends.LATENCY_INTERVAL_SECONDS = interval
        drawn = await evaluate(instance, """(async () => {
            hostPanel.pings.clear(); hostPanel.latency=[];
            await readHostLatency(hostPanel.sequence);
            return {count:hostPanel.pings.get(998)?.length,
                chart:!!document.querySelector('.host-ping .host-chart.spark')};
        })()""")
        assert drawn["count"] >= 3 and drawn["chart"], drawn
        # the new peer's Latency is green, so it came in shut: open it as the
        # person would, so every section starts this check open
        assert await evaluate(instance, "document.querySelector('#host-section-latency "
                                        ".disclosure-toggle').getAttribute('aria-expanded')==='false'")
        await evaluate(instance, "document.querySelector('#host-section-latency .disclosure-toggle').click(); true")
        await until(instance, "!document.querySelector('.host-sec-body.disclosure-animating')")
        for width, height in [(1440, 900), (390, 844)]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            await evaluate(instance, "$('app').classList.toggle('side-open', innerWidth<900); true")
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                await asyncio.sleep(.3)
                spacing = await evaluate(instance, """(() => {
                    const backend=document.querySelector('.foot-engine-head');
                    const control=backend.querySelector('.disclosure-toggle');
                    return [...document.querySelectorAll('.host-sec-head')].every(head=>{
                        const button=head.querySelector('.disclosure-toggle');
                        return getComputedStyle(head).gap===getComputedStyle(backend).gap &&
                            getComputedStyle(button).marginLeft===getComputedStyle(control).marginLeft &&
                            button.getBoundingClientRect().width===control.getBoundingClientRect().width &&
                            button.getAttribute('aria-expanded')==='true';
                    });
                })()""")
                assert spacing, (width, theme)
                for key in ("cpu", "disk", "latency", "processes"):
                    selector = "#host-section-" + key
                    point = await evaluate(instance, """(() => {
                        const button=document.querySelector(%s+' .disclosure-toggle');
                        if(!button) return {missing:true, open:hostPanel.open,
                            ids:[...$('foot-host').children].map(c=>c.id),
                            backends:state.backends.map(b=>b.id),
                            remoteOk:JSON.stringify(state.remoteOk),
                            latency:hostPanel.latency.length,
                            err:hostPanel.latencyError};
                        button.scrollIntoView({block:'nearest'});
                        const r=button.getBoundingClientRect();
                        return {x:r.x+r.width/2,y:r.y+r.height/2};
                    })()""" % json.dumps(selector))
                    for kind in ("mousePressed", "mouseReleased"):
                        await instance.call("Input.dispatchMouseEvent", {
                            "type": kind, **point, "button": "left", "clickCount": 1},
                            session=instance.page_session)
                    # An update during the slide must keep the same button,
                    # focus, collapsed choice and running animation.
                    kept = await evaluate(instance, """(() => {
                        const section=document.querySelector(%s);
                        const button=section.querySelector('.disclosure-toggle');
                        const body=section.querySelector('.host-sec-body');
                        const moving=body.classList.contains('disclosure-animating');
                        renderHostPanel(); hostCpuSample(22);
                        return {moving, focused: document.activeElement===button,
                            activeClass: document.activeElement ? document.activeElement.className : null,
                            same: document.getElementById(body.id)===body,
                            expanded: button.getAttribute('aria-expanded'),
                            hidden: body.hidden,
                            ids:[...$('foot-host').children].map(c=>c.id),
                            backends:state.backends.map(b=>b.id)};
                    })()""" % json.dumps(selector))
                    assert not point.get("missing"), (width, theme, key, point)
                    assert kept and kept["moving"] and kept["focused"] and kept["same"] \
                        and kept["expanded"] == "false", (width, theme, key, kept)
                    await until(instance, "document.querySelector(%s+' .host-sec-body').hidden" %
                                json.dumps(selector))
                assert await evaluate(instance, "document.querySelectorAll('.host-sec-body[hidden]').length===4")
                assert await evaluate(instance, "$('foot-host').scrollHeight <= $('foot-host').clientHeight"), "Collapsed sections must not leave a scrollbar"
                # Native keyboard activation works with both Enter and Space.
                for key, name, code, number in [("cpu", "Enter", "Enter", 13),
                                               ("disk", " ", "Space", 32),
                                               ("latency", " ", "Space", 32),
                                               ("processes", "Enter", "Enter", 13)]:
                    selector = "#host-section-" + key
                    await evaluate(instance, "document.querySelector(%s+' .disclosure-toggle').focus(); true" %
                                   json.dumps(selector))
                    for kind in ("keyDown", "keyUp"):
                        await instance.call("Input.dispatchKeyEvent", {
                            "type": kind, "key": name, "code": code,
                            "text": ("\r" if name == "Enter" else " ") if kind == "keyDown" else "",
                            "windowsVirtualKeyCode": number}, session=instance.page_session)
                    await until(instance, "document.querySelector(%s+' .disclosure-toggle').getAttribute('aria-expanded')==='true'" %
                                json.dumps(selector))
                await until(instance, "!document.querySelector('.host-sec-body.disclosure-animating')")
                if capture:
                    await evaluate(instance, "$('foot-host').scrollTop=0; true")
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    name = "desktop" if width > 900 else "phone"
                    (BASE / "data" / ("host-sections-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
    finally:
        backends.LATENCY_INTERVAL_SECONDS = interval
        await backends.stop_latency_worker()
        db.execute("DELETE FROM backends WHERE id=998")
        backends._clear_backend_health(998)
        await server.close()
        await backends.close_client()
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1,
            "mobile": False}, session=instance.page_session)
        await evaluate(instance, """delete state.backends; delete state.remoteOk;
            state.backends=sectionSaved.backends; state.remoteOk=sectionSaved.remoteOk;
            delete window.sectionSaved; delete window.sectionPeer; delete window.sectionBackends;
            delete window.sectionOk; delete window.sectionOkView;
            hostPanel.collapsed.clear();
            $('app').classList.remove('side-open'); applyTheme('dark'); renderHostPanel(); true""")
    print("PASS: background latency history on the first panel read, independent host section chevrons, backend spacing, live updates during slides, keyboard focus and Enter/Space on desktop and phone in both themes", flush=True)


async def host_tool_row_checks(instance):
    """A managed browser and a terminal in the open box's tree, in a real
    browser: the node names each one's own process, no row shows the text
    caret while a tool's rows show the pointer, and a real press on the
    terminal's row or on one of the browser's helper rows, or Enter on the
    browser's own row, brings that tool's tab forward - on a phone with the
    drawer put away."""
    before = await evaluate(instance, "state.active")
    page = await browser.manager().create(origin="agent")
    shell, term_id = None, ""

    async def press(script):
        # a row stands still under the pointer before it is pressed: the
        # phone's drawer slides in
        last, end = None, time.monotonic() + 5
        while True:
            point = await evaluate(instance, """(() => { const n = %s;
                n.scrollIntoView({block: 'center'});
                const b = n.getBoundingClientRect(), x = b.left + b.width / 2, y = b.top + b.height / 2;
                const hit = document.elementFromPoint(x, y);
                return hit && hit.closest('.host-proc') === n ? {x, y} : null; })()""" % script)
            if point is not None and point == last:
                break
            assert time.monotonic() < end, ("the row never stood still under the pointer", script, point)
            last = point
            await asyncio.sleep(.15)
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left",
                                                                 clickCount=1), session=instance.page_session)

    try:
        shell = await terminal.manager().create(command="", cwd=str(ROOT), origin="agent")
        term_id = shell.terminal_id
        own = "document.querySelector('#foot-host .host-proc[data-tool=\"0:%s:%s\"]')"
        term_row, browser_row = own % ("terminal", term_id), own % ("browser", page.browser_id)
        helper_row = ("[...document.querySelectorAll('#foot-host .host-proc.tool:not([data-tool])')]"
                      ".find(n => n.title.startsWith(%s))" % json.dumps("Browser %s · " % page.browser_id))
        term_tab = ("state.tabs.find(t => t.type === 'term' && (t.bid || 0) === 0 && t.terminalId === %s)"
                    % json.dumps(term_id))
        # The node's answer is cached for a second, so read it until both
        # tools are in it; then hold the tree still, since a poll redraws it
        # in CPU order and could move a row between measuring and pressing.
        end = time.monotonic() + 10
        while not await evaluate(instance, "pollHostPanel().then(() => !!(%s) && !!(%s) && !!(%s))"
                                 % (term_row, browser_row, helper_row)):
            assert time.monotonic() < end, "the tools' rows never came"
            await asyncio.sleep(.3)
        await evaluate(instance, """(() => { if (hostPanel.timer !== null) clearTimeout(hostPanel.timer);
            hostPanel.timer = null; hostPanel.sequence++; return true; })()""")
        rows = await evaluate(instance, """(() => {
            const all = [...document.querySelectorAll('#foot-host .host-proc')];
            const tool = n => n.classList.contains('tool');
            const cursors = rows => [...new Set(rows.flatMap(n => [n, ...n.querySelectorAll('*')])
                .map(n => getComputedStyle(n).cursor))];
            const term = %s, page = %s, helpers = all.filter(n => tool(n) && !n.dataset.tool);
            return {plain: cursors(all.filter(n => !tool(n))), tools: cursors(all.filter(tool)),
                    owners: all.filter(n => n.dataset.tool).map(n => n.dataset.tool),
                    stops: [term.tabIndex, page.tabIndex, ...new Set(helpers.map(n => n.tabIndex))],
                    labels: [term.getAttribute('aria-label'), page.getAttribute('aria-label')],
                    roles: [term.getAttribute('role'), page.getAttribute('role')]};
        })()""" % (term_row, browser_row))
        assert rows["plain"] == ["default"] and rows["tools"] == ["pointer"], rows
        assert {"0:terminal:" + term_id, "0:browser:" + page.browser_id} <= set(rows["owners"]), rows
        assert rows["stops"] == [0, 0, -1] and rows["roles"] == ["button", "button"], rows
        assert rows["labels"] == ["Show Terminal " + term_id, "Show Browser " + page.browser_id], rows
        # the terminal's own row attaches its tab here, a helper of the
        # browser's is the browser, and the terminal's row again goes back to
        # the tab it has rather than opening another
        assert await evaluate(instance, "!(%s)" % term_tab), "the terminal has no tab here yet"
        await press(term_row)
        await until(instance, "!!(%s) && state.active === (%s).id" % (term_tab, term_tab))
        await press(helper_row)
        await until(instance, "state.active === 'b:0:%s'" % page.browser_id)
        await press(term_row)
        await until(instance, "state.active === (%s).id" % term_tab)
        assert await evaluate(instance, "state.tabs.filter(t => t.type === 'term' && t.terminalId === %s)"
                              ".length" % json.dumps(term_id)) == 1
        await evaluate(instance, "(%s).focus(); true" % browser_row)
        for kind in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter",
                                "windowsVirtualKeyCode": 13}, session=instance.page_session)
        await until(instance, "state.active === 'b:0:%s'" % page.browser_id)
        assert await evaluate(instance, "hostPanel.open && !!(%s)" % term_row), "the box stays open"
        # on a phone the box is in the drawer, which a press puts away
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True}, session=instance.page_session)
        await until(instance, "drawerLayout()")
        await evaluate(instance, "openDrawer(); true")
        await until(instance, "$('app').classList.contains('side-open')")
        await press(term_row)
        await until(instance, "state.active === (%s).id && !$('app').classList.contains('side-open')" % term_tab)
    finally:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, """(() => {
            for (const t of [...state.tabs])
                if ((t.type === 'term' && t.terminalId && t.terminalId === %s) || t.id === %s) closeTab(t.id);
            if (%s && state.tabs.some(t => t.id === %s)) activateTab(%s);
            closeDrawer(); pollHostPanel(); return true; })()""" % (
            json.dumps(term_id), json.dumps("b:0:" + page.browser_id),
            json.dumps(before), json.dumps(before), json.dumps(before)))
        try:
            await browser.manager().close(page.browser_id)
        except Exception:
            pass
        if shell is not None:
            try:
                await terminal.manager().close(shell.terminal_id, "test finished")
            except Exception:
                pass


async def host_panel_checks(instance, capture=False):
    """The CPU reading's box, in a real browser: a real click opens it, the
    node answers over the real HTTP route, the chart is drawn where the data
    says, the disks stand in one column under it, the tree indents, and the
    box scrolls instead of the sidebar."""
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1,
        "mobile": False}, session=instance.page_session)
    await asyncio.sleep(.35)
    point = await evaluate(instance, """(() => {
        const chip=document.getElementById('host-cpu');
        chip.classList.remove('hidden');           // the stream may not have sampled yet
        const r=chip.getBoundingClientRect();
        return {x:r.x+r.width/2, y:r.y+r.height/2, expanded:chip.getAttribute('aria-expanded')};
    })()""")
    assert point["expanded"] == "false", point
    # The node's disks answer with one nearly full filesystem while the box
    # opens, so its Disk section is not green; everything green stays shut.
    real_disks = host_metrics.disks

    async def demo_disks(projects=(), now=None, **_):
        return {
            "mounts": [{"mount": "/", "fs": "ext4", "puppy": True, "total": 100 << 30,
                        "used": 96 << 30, "available": 4 << 30, "projects": 1, "paths": []}],
            "stalled": [], "sampled_at": time.time()}
    host_metrics.disks = demo_disks
    for kind in ("mousePressed", "mouseReleased"):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": point["x"], "y": point["y"], "button": "left",
            "clickCount": 1}, session=instance.page_session)
    try:
        # The box polls this node over the same authenticated route a backend
        # would answer, so its own process is what comes back. It slides in
        # like the sidebar's other panels, so let that motion settle before
        # measuring anything drawn inside it.
        await until(instance, "hostPanel.open && document.querySelectorAll('.host-proc').length > 0")
        await until(instance, "!document.getElementById('foot-host')"
                              ".classList.contains('disclosure-animating')")
        # Every opening shows its sections shut and opens what is not green
        # once it has read it: the disks here, the CPU only at 90% or more.
        await until(instance, "hostPanel.seen.has('nodes') && document.querySelector("
                              "'#host-section-disk .disclosure-toggle').getAttribute('aria-expanded')==='true'")
        opened = await evaluate(instance, """(() => {
            const series=hostSeries(0), cpu=series.length?series[series.length-1][1]:0;
            const state=key=>document.querySelector('#host-section-'+key+' .disclosure-toggle')
                .getAttribute('aria-expanded');
            return {cpu, states:Object.fromEntries(['cpu','disk','processes'].map(k=>[k,state(k)]))};
        })()""")
        assert opened["states"] == {"cpu": "true" if opened["cpu"] >= 90 else "false",
                                    "disk": "true", "processes": "false"}, opened
        host_metrics.disks = real_disks
        # the rest of the box is measured open: real clicks on the shut ones
        for key in ("cpu", "processes"):
            toggle = await evaluate(instance, """(() => {
                const button=document.querySelector('#host-section-%s .disclosure-toggle');
                if (button.getAttribute('aria-expanded')==='true') return null;
                const r=button.getBoundingClientRect(); return {x:r.x+r.width/2, y:r.y+r.height/2};
            })()""" % key)
            if toggle:
                for kind in ("mousePressed", "mouseReleased"):
                    await instance.call("Input.dispatchMouseEvent", dict(
                        toggle, type=kind, button="left", clickCount=1), session=instance.page_session)
        await until(instance, "[...document.querySelectorAll('#foot-host .disclosure-toggle')]"
                              ".every(b=>b.getAttribute('aria-expanded')==='true') && "
                              "!document.querySelector('.host-sec-body.disclosure-animating')")
        served = await evaluate(instance, """(() => {
            const data=hostPanel.nodes.get(0).data;
            return {pid:data.processes.root.pid, label:data.processes.root.label,
                    cores:data.cpu.cores, total:data.processes.total,
                    counted:data.processes.counted,
                    expanded:document.getElementById('host-cpu').getAttribute('aria-expanded'),
                    open:document.querySelector('.side-foot').classList.contains('host-open')};
        })()""")
        assert served["pid"] > 0 and served["cores"] >= 1, served
        assert served["total"] >= served["counted"] >= 1, served
        assert served["expanded"] == "true" and served["open"] is True, served
        # The footer's rows keep the spacing the column gap used to give them:
        # 4px of air above the box's rule (the engine scroller's own -4px
        # overhang eats half of the 8px) and 8px down to the icon row.
        spacing = await evaluate(instance, """(() => {
            const box=document.getElementById('foot-host').getBoundingClientRect();
            const engines=document.getElementById('foot-engines').getBoundingClientRect();
            const row=document.querySelector('.foot-row').getBoundingClientRect();
            return {above:box.top-engines.bottom, below:row.top-box.bottom};
        })()""")
        assert abs(spacing["above"] - 4) < 0.6, spacing
        assert abs(spacing["below"] - 8) < 0.6, spacing
        # Every leading dot in the footer stands in one column, the box's as
        # much as the backend and engine rows above it: whatever the dot's
        # size its centre is the same distance from the sidebar's edge, and
        # the name belongs to its dot - the air after the dot is half the air
        # before it.
        column = await evaluate(instance, """(() => {
            const edge=document.getElementById('side').getBoundingClientRect().left;
            const ink=node=>{const range=document.createRange();range.selectNode(node);
                return range.getBoundingClientRect();};
            /* the name is a button when it opens the engine's CLI, plain
               text otherwise; either way its ink is the name's box */
            const label=row=>row.querySelector('.foot-eng-open')||[...row.childNodes].find(n=>n.nodeType===3);
            const measure=(row, dot, text)=>{
                const d=row.querySelector(dot).getBoundingClientRect();
                const t=(typeof text==='string' ? row.querySelector(text)
                    .getBoundingClientRect() : ink(text(row)));
                return {before:d.left-edge, mid:d.left+d.width/2-edge, after:t.left-d.right};
            };
            return {
                backend:measure(document.querySelector('.foot-engine-head'),
                                '.gdot', '.foot-engine-name'),
                engine:measure(document.querySelector('.foot-eng'),
                               '.engine-dot', label),
                node:measure(document.querySelector('.host-node-head'),
                             '.gdot', '.host-node-name'),
                process:measure(document.querySelector('.host-proc'),
                                '.host-proc-dot', '.host-proc-name'),
                disk:measure(document.querySelector('.host-disk'),
                             '.gdot', '.host-disk-name'),
            };
        })()""")
        for row in column.values():
            assert abs(row["before"] / 2 - row["after"]) < 0.6, column
            assert abs(row["mid"] - column["backend"]["mid"]) < 0.6, column
        # A known series, drawn: the line spans the well, the peak reaches its
        # top and the trough its floor, and the stroke keeps its width despite
        # the box being stretched to the sidebar's width.
        geometry = await evaluate(instance, """(() => {
            const now=Date.now()/1000;
            const data=hostPanel.nodes.get(0).data;
            const step=data.cpu.interval;   // a minute of samples, floor to peak
            data.cpu.history=[];
            for (let i=0;i<=20;i++)
                data.cpu.history.push([now-(20-i)*step, i===10?100:(i%2?50:0)]);
            hostPanel.live.length=0;
            renderHostPanel();
            const svg=document.querySelector('.host-chart');
            const slot=svg.parentElement.clientWidth;
            const box=svg.getBoundingClientRect();
            const line=svg.querySelector('.host-chart-line').getBoundingClientRect();
            const stroke=parseFloat(getComputedStyle(svg.querySelector('.host-chart-line')).strokeWidth);
            return {wide:box.width>200, fills:Math.abs(box.width-slot)<1.5,
                    segments:svg.querySelectorAll('.host-chart-line').length,
                    top:line.top-box.top, bottom:box.bottom-line.bottom,
                    left:line.left-box.left, right:box.right-line.right,
                    stroke, note:document.querySelector('.host-node-note').textContent};
        })()""")
        assert geometry["wide"] and geometry["fills"], geometry
        assert geometry["segments"] == 1, geometry
        for edge in ("top", "bottom", "left", "right"):
            assert abs(geometry[edge]) <= 1.5, (edge, geometry)
        assert 1 <= geometry["stroke"] <= 1.5, geometry
        assert geometry["note"] == "0% · peak 100%", geometry
        # Real layout: every child row is indented past its parent, its rails
        # are drawn as a tree - a corner for a last child, a tee where a
        # trimmed "+n more" still follows - and one level's cells share a
        # column and the full row height, so their bars join up.
        layout = await evaluate(instance, """(() => {
            const node=(label,kind,children,extra={}) => ({label,kind,children,cpu:1,rss:1048576,
                threads:1,pid:1,uptime:1,cmd:label,...extra});
            hostPanel.nodes.get(0).data.processes.root=node('python3 -m puppy','puppy',[
                node('claude','claude',[node('agent bridges','bridge',[],{count:5,group:true})],
                     {more:2})]);
            renderHostPanel();
            const rows=[...document.querySelectorAll('.host-proc')];
            const cells=r=>[...r.querySelectorAll('.host-rail')];
            const lead=r=>Math.round((r.querySelector('.host-proc-dot') ||
                r.querySelector('.host-proc-more-label')).getBoundingClientRect().left);
            /* the bar of a row's own level, which must stand in the column
               its parent's dot stands in rather than beside it */
            const bar=r=>{const c=cells(r).pop().getBoundingClientRect();
                return Math.round(c.left+c.width/2);};
            const shape=r=>cells(r).map(c=>c.className.includes('line')?'|':
                c.className.includes('tee')?'T':c.className.includes('end')?'L':'.').join('');
            const last=r=>cells(r).pop().getBoundingClientRect();
            return {lefts:rows.map(lead), shapes:rows.map(shape),
                    labels:rows.map(r=>r.textContent),
                    bars:rows.slice(1).map(bar),
                    dots:rows.map(r=>{const d=r.querySelector('.host-proc-dot');
                        return d ? Math.round(d.getBoundingClientRect().left+
                            d.getBoundingClientRect().width/2) : null;}),
                    column:Math.abs(last(rows[2]).left-last(rows[3]).left),
                    stretched:rows.slice(1).every(r=>
                        Math.abs(last(r).height-r.getBoundingClientRect().height)<.5),
                    inside:rows.every(r=>r.scrollWidth<=r.clientWidth)};
        })()""")
        assert layout["lefts"][0] < layout["lefts"][1] < layout["lefts"][2], layout
        assert layout["lefts"][3] == layout["lefts"][2], layout
        # The tree hangs from that same column: the first level's bar stands in
        # the root's own dot rather than beside it, and one level's cells keep
        # sharing a column below that.
        assert layout["bars"][0] == layout["dots"][0], layout
        assert layout["bars"][1] == layout["bars"][2], layout
        assert layout["shapes"] == ["", "L", ".T", ".L"], layout
        assert layout["column"] < 0.5 and layout["stretched"], layout
        assert "×5" in layout["labels"][2] and layout["labels"][3] == "+2 more", layout
        assert layout["inside"], layout
        # The node's disks, between CPU and the processes: its own answer
        # first (the mount holding this test's Puppy, marked), then a set of
        # mounts to measure - every meter and figure in one column at the
        # row's end, a fill as long as the share in use in its tone, a long
        # mount point cut short, nothing past the box, in both themes.
        served_disks = await evaluate(instance, """(() => {
            const disks=hostPanel.nodes.get(0).data.disks;
            return {count:disks.mounts.length, puppy:disks.mounts[0].puppy,
                    stalled:disks.stalled.length,
                    tag:document.querySelector('#host-section-disk .host-disk-tag')?.textContent,
                    ids:[...$('foot-host').children].map(c=>c.id)};
        })()""")
        assert served_disks["count"] >= 1 and served_disks["puppy"] is True, served_disks
        assert served_disks["stalled"] == 0 and served_disks["tag"] == "Puppy", served_disks
        assert served_disks["ids"][:2] == ["host-section-cpu", "host-section-disk"], served_disks
        assert served_disks["ids"][-1] == "host-section-processes", served_disks
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
            await asyncio.sleep(.3)
            disks = await evaluate(instance, """(() => {
                const G=1024**3;
                hostPanel.nodes.get(0).data.disks={sampled_at:Date.now()/1000, stalled:['/mnt/archive'], mounts:[
                  {mount:'/',fs:'ext4',puppy:true,total:100*G,used:40*G,available:55*G,projects:2,paths:['/home/mira/harbor']},
                  {mount:'/srv/projects',fs:'xfs',puppy:false,total:2048*G,used:1900*G,available:148*G,projects:9,paths:[]},
                  {mount:'/mnt/a-very-long-mount-point-name/that/keeps/going',fs:'btrfs',puppy:false,
                   total:10*G,used:9.7*G,available:.3*G,projects:1,paths:[]}]};
                renderHostPanel();
                const r=n=>n.getBoundingClientRect();
                const rows=[...document.querySelectorAll('#host-section-disk .host-disk')];
                const meters=rows.map(row=>row.querySelector('.host-disk-meter')).filter(Boolean);
                const free=rows.map(row=>row.querySelector('.host-disk-free'));
                const probe=v=>{const p=document.createElement('span');p.style.color=v;
                    document.body.append(p);const c=getComputedStyle(p).color;p.remove();return c;};
                const name=rows[2].querySelector('.host-disk-name');
                const box=r($('foot-host'));
                return {count:rows.length,
                  meterRights:[...new Set(meters.map(m=>Math.round(r(m).right*2)/2))],
                  meterHeights:[...new Set(meters.map(m=>r(m).height))],
                  freeRights:[...new Set(free.map(f=>Math.round(r(f).right*2)/2))],
                  inside:rows.every(row=>row.scrollWidth<=row.clientWidth+1 && r(row).right<=box.right+.5),
                  cut:name.scrollWidth>name.clientWidth,
                  fills:meters.map(m=>Math.round(r(m.querySelector('.host-disk-fill')).width/r(m).width*100)),
                  colors:meters.map(m=>getComputedStyle(m.querySelector('.host-disk-fill')).backgroundColor),
                  tones:[probe('var(--acc2)'),probe('var(--warn)'),probe('var(--err)')],
                  heights:[...new Set(rows.map(row=>Math.round(r(row).height)))],
                  quiet:getComputedStyle(free[3]).color===probe('var(--txt3)')};
            })()""")
            assert disks["count"] == 4, (theme, disks)
            assert len(disks["meterRights"]) == 1 and disks["meterHeights"] == [4], (theme, disks)
            assert len(disks["freeRights"]) == 1, (theme, disks)
            assert disks["inside"] and disks["cut"], (theme, disks)
            assert disks["fills"] == [42, 93, 97], (theme, disks)
            assert disks["colors"] == disks["tones"], (theme, disks)
            assert len(disks["heights"]) == 1 and disks["quiet"], (theme, disks)
        await evaluate(instance, "applyTheme('dark'); true")
        await host_section_checks(instance, capture)
        # It is the box that scrolls, not the session list under it.
        scrolling = await evaluate(instance, """(() => {
            const box=document.getElementById('foot-host');
            const list=document.querySelector('.side-scroll');
            const engines=document.getElementById('foot-engines');
            for (let i=0;i<40;i++)
                hostPanel.nodes.get(0).data.processes.root.children.push({
                    label:'worker-'+i,kind:'proc',children:[],cpu:0,rss:1024,threads:1,
                    pid:100+i,uptime:1,cmd:'worker'});
            renderHostPanel();
            box.scrollTop=9999;
            return {scrolls:box.scrollHeight>box.clientHeight, moved:box.scrollTop>0,
                    inside:box.getBoundingClientRect().bottom<=window.innerHeight,
                    list:list.getBoundingClientRect().height>0,
                    engines:engines.getBoundingClientRect().height>0};
        })()""")
        assert all(scrolling.values()), scrolling
        if capture:
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                           session=instance.page_session)
                (BASE / "data" / ("host-panel-" + theme + ".png")).write_bytes(
                    base64.b64decode(shot["data"]))
        await host_tool_row_checks(instance)
        # It leaves the way the sidebar's other panels do: the moment it is
        # closed it is still on screen and still holding what it was showing,
        # clipped and aimed at nothing, with its own rule and padding going
        # down with its height.
        closing = await evaluate(instance, """(() => {
            const box=document.getElementById('foot-host');
            closeHostPanel();
            return {animating:box.classList.contains('disclosure-animating'),
                    hidden:box.hidden===true, kept:box.children.length>0,
                    standing:box.getBoundingClientRect().height>0,
                    height:box.style.height, padding:box.style.paddingTop,
                    border:box.style.borderTopWidth, margin:box.style.marginTop,
                    clipped:getComputedStyle(box).overflowY==='hidden'};
        })()""")
        assert closing == {"animating": True, "hidden": False, "kept": True,
                           "standing": True, "height": "0px", "padding": "0px",
                           "border": "0px", "margin": "0px",
                           "clipped": True}, closing
    finally:
        host_metrics.disks = real_disks
        await evaluate(instance, "closeHostPanel(); applyTheme('dark'); true")
    # ...and only once that slide has finished is the box hidden and let go
    await until(instance, "document.getElementById('foot-host').hidden === true")
    closed = await evaluate(instance, """(() => ({
        empty: document.getElementById('foot-host').children.length === 0,
        styled: document.getElementById('foot-host').getAttribute('style') || '',
        expanded: document.getElementById('host-cpu').getAttribute('aria-expanded'),
        open: document.querySelector('.side-foot').classList.contains('host-open'),
        polling: hostPanel.timer !== null,
        engines: getComputedStyle(document.getElementById('foot-engines'))
            .transitionProperty,
    }))()""")
    assert closed == {"empty": True, "styled": "", "expanded": "false",
                      "open": False, "polling": False,
                      "engines": "max-height"}, closed
    # The end of that slide is the closed footer: a box collapsed to nothing
    # takes no room at all, so hiding it cannot make the footer jump by a gap,
    # a padding or a rule the motion could not take with it.
    footer = await evaluate(instance, """(() => {
        const foot=document.querySelector('.side-foot');
        const box=document.getElementById('foot-host');
        const engines=document.getElementById('foot-engines').getBoundingClientRect();
        const row=document.querySelector('.foot-row').getBoundingClientRect();
        const shut=foot.getBoundingClientRect().height;
        box.hidden=false;
        for (const [name,value] of [['height','0px'],['paddingTop','0px'],
                                    ['borderTopWidth','0px'],['marginTop','0px']])
            box.style[name]=value;
        const flat=foot.getBoundingClientRect().height;
        box.hidden=true; box.removeAttribute('style');
        return {shut, flat, back:foot.getBoundingClientRect().height,
                gap:row.top-engines.bottom};
    })()""")
    assert abs(footer["flat"] - footer["shut"]) < 0.5, footer
    assert abs(footer["back"] - footer["shut"]) < 0.5, footer
    assert abs(footer["gap"] - 4) < 0.6, footer
    print("PASS: the CPU reading opens a drawn, scrolling host box - real route, "
          "chart geometry, indented tree, a browser's and a terminal's rows opening their "
          "tabs on desktop and phone - and it slides shut and stops polling", flush=True)

async def notices_panel_checks(instance, capture=False):
    """The tray's box, in a real browser: a real click on the tray between the
    usage chart and Sign out opens it, an empty history is the head alone centred
    between the rules with its pill's clear disabled, a notice raised in the
    page reaches the controller over the real route and lands at the top of
    the open box, a repeat counts up on the row it already has, the dots stand
    in the footer's dot column, a full history scrolls inside the box rather
    than the sidebar, and a real click on the pill's clear empties it over the
    real route for the stream to bring back. It shares the footer with the
    host box and slides shut like it."""
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1,
        "mobile": False}, session=instance.page_session)
    await asyncio.sleep(.35)
    point = await evaluate(instance, """(() => {
        const tray=document.getElementById('btn-notices');
        const r=tray.getBoundingClientRect();
        return {x:r.x+r.width/2, y:r.y+r.height/2, expanded:tray.getAttribute('aria-expanded'),
                before:tray.previousElementSibling.id, after:tray.nextElementSibling.id,
                drawn:tray.querySelector('svg')!==null, width:r.width, height:r.height};
    })()""")
    assert point["expanded"] == "false", point
    assert point["before"] == "btn-usage" and point["after"] == "btn-logout", point
    assert point["drawn"] and point["width"] > 0 and point["height"] > 0, point
    await evaluate(instance, "openHostPanel(); true")
    await until(instance, "hostPanel.open")
    for kind in ("mousePressed", "mouseReleased"):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": point["x"], "y": point["y"], "button": "left",
            "clickCount": 1}, session=instance.page_session)
    try:
        await until(instance, "noticesPanel.open && !hostPanel.open && !!state.notices")
        await until(instance, "!document.getElementById('foot-notices')"
                              ".classList.contains('disclosure-animating')")
        opened = await evaluate(instance, """(() => ({
            expanded:document.getElementById('btn-notices').getAttribute('aria-expanded'),
            open:document.querySelector('.side-foot').classList.contains('notices-open'),
            hostOpen:document.querySelector('.side-foot').classList.contains('host-open'),
            title:document.querySelector('#foot-notices .host-sec-title').textContent,
            rows:document.querySelectorAll('#foot-notices .notice-row').length,
            empty:document.querySelector('#foot-notices .host-empty')!==null,
        }))()""")
        assert opened["expanded"] == "true" and opened["open"] and not opened["hostOpen"], opened
        assert opened["title"] == "Notifications", opened
        assert opened["rows"] == len(notices.payload()["items"]) and not opened["empty"], opened
        # With nothing recorded the box is its head alone, the pill reading
        # "0" with its clear disabled and no line saying so: the list takes
        # no room, the words stand as far under the box's own rule as they do
        # above the footer row's, the pill is centred on the same line, and
        # nothing hangs below it to give a one-line box a scrollbar.
        blank = await evaluate(instance, """(() => {
            window.keptNotices=state.notices;
            applyNotices({type:'notices', items:[]});
            const box=document.getElementById('foot-notices');
            const rule=box.getBoundingClientRect().top+parseFloat(getComputedStyle(box).borderTopWidth);
            const row=document.querySelector('.foot-row').getBoundingClientRect().top;
            const title=box.querySelector('.host-sec-title').getBoundingClientRect();
            const pill=box.querySelector('.notices-pill').getBoundingClientRect();
            const clear=box.querySelector('.notices-clear');
            const button=clear.getBoundingClientRect();
            const icon=clear.querySelector('svg').getBoundingClientRect();
            return {rows:box.querySelectorAll('.notice-row').length,
                    empty:box.querySelector('.host-empty')!==null,
                    list:getComputedStyle(box.querySelector('.notices-list')).display,
                    count:box.querySelector('.notices-count').textContent,
                    disabled:clear.disabled, label:clear.getAttribute('aria-label'),
                    tooltip:box.querySelector('.notices-head').title+box.querySelector('.notices-pill').title+clear.title,
                    dim:parseFloat(getComputedStyle(clear).opacity),
                    above:title.top-rule, below:row-title.bottom,
                    pillAbove:pill.top-rule, pillBelow:row-pill.bottom,
                    pillRight:box.getBoundingClientRect().right-parseFloat(getComputedStyle(box).paddingRight)-pill.right,
                    inset:[icon.left-button.left, icon.top-button.top],
                    scrolls:box.scrollHeight>box.clientHeight,
                    gutter:box.offsetWidth-box.clientWidth};
        })()""")
        assert blank["rows"] == 0 and not blank["empty"] and blank["list"] == "none", blank
        assert blank["count"] == "0" and blank["tooltip"] == "", blank
        assert blank["disabled"] and blank["label"] == "Clear notifications", blank
        assert blank["dim"] < 0.6, blank
        assert abs(blank["above"] - blank["below"]) < 0.6 and abs(blank["above"] - 9) < 0.6, blank
        assert abs(blank["pillAbove"] - blank["pillBelow"]) < 0.6, blank
        assert abs(blank["pillRight"]) < 0.6, blank
        assert blank["inset"] == [5, 2], blank   # the bin sits on whole pixels in its cell
        assert not blank["scrolls"] and blank["gutter"] == 0, blank
        await evaluate(instance, "applyNotices({type:'notices', items:keptNotices.items}); true")
        await until(instance, "document.querySelectorAll('#foot-notices .notice-row').length===%d"
                    % opened["rows"])
        # A notice raised in the page is reported over the real route and the
        # stream brings it back to the top of the open box; a repeat counts
        # up on that same row, and a different notice goes above it while the
        # earlier row keeps its node and moves down.
        await evaluate(instance, "toast('Harbor dashboard: Session renamed', 'ok'); true")
        await until(instance, "document.querySelector('#foot-notices .notice-row .notice-text')"
                              " && document.querySelector('#foot-notices .notice-row .notice-text')"
                              ".textContent==='Harbor dashboard: Session renamed'")
        await evaluate(instance, "document.querySelector('#foot-notices .notice-row').__first=true;"
                                 " toast('Harbor dashboard: Session renamed', 'ok'); true")
        await until(instance, "document.querySelector('#foot-notices .notice-row .toast-count')"
                              " && document.querySelector('#foot-notices .notice-row .toast-count')"
                              ".textContent==='2 ×'")
        await evaluate(instance, "toast('Garden laptop: Could not reach it · retrying', 'bad', TOAST_LONG); true")
        await until(instance, "document.querySelectorAll('#foot-notices .notice-row').length>=2"
                              " && document.querySelector('#foot-notices .notice-row .notice-text')"
                              ".textContent==='Garden laptop: Could not reach it · retrying'")
        rows = await evaluate(instance, """(() => {
            const rows=[...document.querySelectorAll('#foot-notices .notice-row')];
            const item=state.notices.items[0];
            return {
                top:rows[0].querySelector('.gdot').className, entered:rows[0].classList.contains('notice-new'),
                kept:rows[1].__first===true, count:rows[1].querySelector('.toast-count').textContent,
                second:rows[1].querySelector('.gdot').className,
                stamp:rows[0].querySelector('.notice-time').textContent, expected:fmtStamp(item.at),
                note:document.querySelector('#foot-notices .notices-count').textContent,
                total:state.notices.items.length,
                clearable:!document.querySelector('#foot-notices .notices-clear').disabled,
                tooltips:[document.querySelector('#foot-notices .notices-head'), ...rows]
                    .filter(node=>node.title).length,
            };
        })()""")
        assert rows["top"] == "gdot bad" and rows["entered"], rows
        assert rows["kept"] and rows["count"] == "2 ×" and rows["second"] == "gdot ok", rows
        assert rows["stamp"] and rows["stamp"] == rows["expected"], rows
        assert rows["note"] == str(rows["total"]) and rows["tooltips"] == 0, rows
        assert rows["clearable"], rows
        stored = notices.payload()["items"]
        assert stored[0]["text"] == "Garden laptop: Could not reach it · retrying", stored[:2]
        assert stored[0]["tone"] == "bad" and stored[0]["count"] == 1, stored[:2]
        assert stored[1]["text"] == "Harbor dashboard: Session renamed", stored[:2]
        assert stored[1]["tone"] == "ok" and stored[1]["count"] == 2, stored[:2]
        # The box keeps the host box's spacing under the engine stats, and its
        # dots stand in the footer's one column beside the backend head's.
        spacing = await evaluate(instance, """(() => {
            const box=document.getElementById('foot-notices').getBoundingClientRect();
            const engines=document.getElementById('foot-engines').getBoundingClientRect();
            const row=document.querySelector('.foot-row').getBoundingClientRect();
            const edge=document.getElementById('side').getBoundingClientRect().left;
            const measure=(row, dot, text)=>{
                const d=row.querySelector(dot).getBoundingClientRect();
                const t=row.querySelector(text).getBoundingClientRect();
                return {before:d.left-edge, mid:d.left+d.width/2-edge, after:t.left-d.right,
                        line:Math.abs((d.top+d.height/2)-(t.top+parseFloat(getComputedStyle(row.querySelector(text)).lineHeight)/2))};
            };
            return {above:box.top-engines.bottom, below:row.top-box.bottom,
                    backend:measure(document.querySelector('.foot-engine-head'),'.gdot','.foot-engine-name'),
                    notice:measure(document.querySelector('#foot-notices .notice-row'),'.gdot','.notice-text')};
        })()""")
        assert abs(spacing["above"] - 4) < 0.6 and abs(spacing["below"] - 8) < 0.6, spacing
        assert abs(spacing["notice"]["mid"] - spacing["backend"]["mid"]) < 0.6, spacing
        assert abs(spacing["notice"]["before"] / 2 - spacing["notice"]["after"]) < 0.6, spacing
        assert spacing["notice"]["line"] < 1.5, spacing
        # A full history - a hundred rows, brought by the stream - scrolls
        # inside the box; the session list and the engine stats keep theirs.
        for number in range(notices.LIMIT):
            notices.record("Weekend notes: Draft saved {}".format(number), "info")
        await until(instance, "document.querySelectorAll('#foot-notices .notice-row').length===%d"
                    % notices.LIMIT)
        scrolling = await evaluate(instance, """(() => {
            const box=document.getElementById('foot-notices');
            const list=document.querySelector('.side-scroll');
            const engines=document.getElementById('foot-engines');
            const first=document.querySelector('#foot-notices .notice-text').textContent;
            box.scrollTop=9999;
            return {scrolls:box.scrollHeight>box.clientHeight, moved:box.scrollTop>0,
                    inside:box.getBoundingClientRect().bottom<=window.innerHeight,
                    list:list.getBoundingClientRect().height>0,
                    engines:engines.getBoundingClientRect().height>0,
                    newest:first, note:document.querySelector('#foot-notices .notices-count').textContent,
                    wrapped:[...document.querySelectorAll('#foot-notices .notice-text')]
                        .every(node=>node.getBoundingClientRect().right<=box.getBoundingClientRect().right)};
        })()""")
        assert scrolling["newest"] == "Weekend notes: Draft saved %d" % (notices.LIMIT - 1), scrolling
        assert scrolling["note"] == str(notices.LIMIT), scrolling
        assert all(scrolling[key] for key in ("scrolls", "moved", "inside", "list", "engines", "wrapped")), scrolling
        if capture:
            await evaluate(instance, "document.getElementById('foot-notices').scrollTop=0; true")
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
                shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                           session=instance.page_session)
                (BASE / "data" / ("notices-panel-" + theme + ".png")).write_bytes(
                    base64.b64decode(shot["data"]))
        # A real click on the pill's clear sends the hundred away over the
        # real route: the stream brings the emptied list to the box, the
        # count reads 0 with the clear disabled again, the scrollbar goes
        # with the rows, and the controller has nothing left. A notice raised
        # afterwards is a fresh row with a later id, so nothing cleared can
        # come back as a repeat.
        clear = await evaluate(instance, """(() => {
            document.getElementById('foot-notices').scrollTop=0;
            const r=document.querySelector('#foot-notices .notices-clear').getBoundingClientRect();
            return {x:r.x+r.width/2, y:r.y+r.height/2, width:r.width, height:r.height};
        })()""")
        assert clear["width"] >= 18 and clear["height"] >= 14, clear
        last_id = notices.payload()["items"][0]["id"]
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {
                "type": kind, "x": clear["x"], "y": clear["y"], "button": "left",
                "clickCount": 1}, session=instance.page_session)
        await until(instance, "!noticesPanel.clearing && state.notices.items.length===0"
                              " && document.querySelectorAll('#foot-notices .notice-row').length===0")
        cleared = await evaluate(instance, """(() => {
            const box=document.getElementById('foot-notices');
            return {count:box.querySelector('.notices-count').textContent,
                    disabled:box.querySelector('.notices-clear').disabled,
                    empty:box.querySelector('.host-empty')!==null,
                    scrolls:box.scrollHeight>box.clientHeight,
                    failed:[...document.querySelectorAll('#toasts .toast')]
                        .filter(node=>node.textContent.includes('Could not clear')).length};
        })()""")
        assert cleared == {"count": "0", "disabled": True, "empty": False, "scrolls": False,
                           "failed": 0}, cleared
        assert notices.payload()["items"] == []
        await evaluate(instance, "toast('Harbor dashboard: Session renamed', 'ok'); true")
        await until(instance, "state.notices.items.length===1"
                              " && !document.querySelector('#foot-notices .notices-clear').disabled")
        stored = notices.payload()["items"]
        assert [(item["text"], item["count"]) for item in stored] == \
            [("Harbor dashboard: Session renamed", 1)], stored
        assert stored[0]["id"] > last_id, (stored, last_id)
        await evaluate(instance, "document.getElementById('toasts').replaceChildren(); true")
        # The header dismisses the same panel as the tray. Its native button
        # supports the keyboard, and the count shares the pointer target;
        # none of these actions clears a recorded notice.
        for width, height, theme, target in [(1440, 900, "dark", ".notices-close"),
                                            (390, 844, "light", ".notices-count")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width < 900}, session=instance.page_session)
            await evaluate(instance, "applyTheme(%s); if(innerWidth<900) $('app').classList.add('side-open'); true" % json.dumps(theme))
            await until(instance, "!document.getElementById('foot-notices').classList.contains('disclosure-animating')")
            await asyncio.sleep(.3)  # drawer reveal finishes before the pointer lands
            hit = await evaluate(instance, """(() => {const r=document.querySelector(%s).getBoundingClientRect();
                return {x:r.x+r.width/2,y:r.y+r.height/2};})()""" % json.dumps("#foot-notices " + target))
            for kind in ("mousePressed", "mouseReleased"):
                await instance.call("Input.dispatchMouseEvent", dict(hit, type=kind, button="left", clickCount=1), session=instance.page_session)
            await until(instance, "!noticesPanel.open && document.getElementById('foot-notices').hidden")
            assert await evaluate(instance, "document.activeElement.id==='btn-notices' && state.notices.items.length===1")
            await evaluate(instance, "openNoticesPanel(); true")
        await evaluate(instance, "$('app').classList.remove('side-open'); applyTheme('dark'); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        for key, code in [("Enter", 13), (" ", 32)]:
            await until(instance, "!document.getElementById('foot-notices').classList.contains('disclosure-animating')")
            await evaluate(instance, "document.querySelector('#foot-notices .notices-close').focus(); true")
            for kind in ("keyDown", "keyUp"):
                await instance.call("Input.dispatchKeyEvent", {"type": kind, "key": key,
                    "code": "Enter" if code == 13 else "Space",
                    "text": ("\r" if code == 13 else " ") if kind == "keyDown" else "",
                    "windowsVirtualKeyCode": code}, session=instance.page_session)
            await until(instance, "!noticesPanel.open && document.getElementById('foot-notices').hidden")
            assert await evaluate(instance, "document.activeElement.id==='btn-notices' && state.notices.items.length===1")
            await evaluate(instance, "openNoticesPanel(); true")
        # Opening the host box takes the notification box's place under the
        # engine stats, and the tray closes its box the way it opened it.
        await evaluate(instance, "openHostPanel(); true")
        await until(instance, "hostPanel.open && !noticesPanel.open")
        await evaluate(instance, "closeHostPanel(); openNoticesPanel(); true")
        await until(instance, "noticesPanel.open && !document.getElementById('foot-notices')"
                              ".classList.contains('disclosure-animating')")
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {
                "type": kind, "x": point["x"], "y": point["y"], "button": "left",
                "clickCount": 1}, session=instance.page_session)
        await until(instance, "!noticesPanel.open")
    finally:
        await evaluate(instance, "closeNoticesPanel(); closeHostPanel(); applyTheme('dark'); "
                                 "document.getElementById('toasts').replaceChildren(); true")
    await until(instance, "document.getElementById('foot-notices').hidden === true")
    closed = await evaluate(instance, """(() => ({
        empty: document.getElementById('foot-notices').children.length === 0,
        styled: document.getElementById('foot-notices').getAttribute('style') || '',
        expanded: document.getElementById('btn-notices').getAttribute('aria-expanded'),
        open: document.querySelector('.side-foot').classList.contains('notices-open'),
        kept: state.notices.items.length,
    }))()""")
    assert closed == {"empty": True, "styled": "", "expanded": "false", "open": False,
                      "kept": 1}, closed
    print("PASS: the tray between the bell and Sign out opens a notification box - real "
          "route and stream, an empty head centred between the rules with its pill's "
          "clear disabled, counted repeats, dot column, a scrolling hundred cleared by "
          "one real click - that shares the footer with the host box and slides shut",
          flush=True)


async def notice_wrapping_checks(instance, capture=False):
    """Long backend prose and unbroken text stay readable inside live toasts
    and their history rows, with and without a folded repeat count."""
    message = ("Workshop: Could not load the preview helper from PATH. "
               "See https://docs.example.test/runner/concepts/sandboxing"
               "#prerequisites-for-unprivileged-sandboxing for setup instructions. "
               "File /home/mira/projects/" + "preview" * 16 + "/settings.json "
               "could not be read. Reference " + "a9c7" * 40 + " · try again after setup")
    try:
        for width, height, scale, name in ((1440, 900, 1, "desktop"),
                                           (390, 844, 2, "phone"),
                                           (320, 640, 2, "narrow-phone")):
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": scale,
                "mobile": name != "desktop"}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); $('app').classList.add('side-open'); "
                               "openNoticesPanel(); true" % json.dumps(theme))
                for count in (1, 2):
                    if count == 1:
                        await evaluate(instance, "liveToasts.clear(); $('toasts').replaceChildren(); true")
                    await evaluate(instance, "toast(%s, 'warn', TOAST_LONG); true" % json.dumps(message))
                    await until(instance, "document.querySelector('#foot-notices .notice-text')"
                                "?.textContent === %s" % json.dumps(message))
                    await until(instance, "!noticeFlush && noticeOutbox.length === 0 && "
                                "!$('foot-notices').classList.contains('disclosure-animating')")
                    measured = await evaluate(instance, """(() => {
                        const toast=$('toasts').querySelector('.toast');
                        for (const node of [toast, ...toast.children])
                            for (const animation of node.getAnimations()) animation.finish();
                        const rect=toast.getBoundingClientRect();
                        const fits=(row, selector)=>{
                            const label=row.querySelector(selector), r=label.getBoundingClientRect();
                            const box=row.getBoundingClientRect(), css=getComputedStyle(row);
                            const range=document.createRange(); range.selectNodeContents(label);
                            const lines=[...range.getClientRects()];
                            return {inside:r.left>=box.left+parseFloat(css.paddingLeft) &&
                                           r.right<=box.right-parseFloat(css.paddingRight)+1,
                                    readable:lines.length>1 && lines.every(line=>
                                        line.left>=r.left-1 && line.right<=r.right+1 &&
                                        line.top>=r.top-1 && line.bottom<=r.bottom+1),
                                    scrolls:row.scrollWidth>row.clientWidth+1,
                                    text:label.textContent};
                        };
                        const badge=toast.querySelector('.toast-count');
                        const history=$('foot-notices'); history.scrollTop=0;
                        return {viewport:rect.left>=0 && rect.right<=innerWidth &&
                                         rect.top>=0 && rect.bottom<=innerHeight,
                                toast:fits(toast,'.toast-text'),
                                history:fits(history.querySelector('.notice-row'),'.notice-text'),
                                historyScrolls:history.scrollWidth>history.clientWidth+1,
                                count:badge ? badge.textContent : null,
                                countFits:!badge || badge.getBoundingClientRect().right<
                                    toast.querySelector('.toast-text').getBoundingClientRect().left};
                    })()""")
                    context = (name, theme, count, measured)
                    assert measured["viewport"] and measured["countFits"], context
                    assert measured["count"] == ("2 ×" if count == 2 else None), context
                    assert not measured["historyScrolls"], context
                    for surface in ("toast", "history"):
                        assert measured[surface] == {"inside": True, "readable": True,
                                                    "scrolls": False, "text": message}, context
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                               session=instance.page_session)
                    (BASE / "data" / ("notice-wrapping-" + name + "-" + theme + ".png")).write_bytes(
                        base64.b64decode(shot["data"]))
    finally:
        await evaluate(instance, "closeNoticesPanel(); $('app').classList.remove('side-open'); "
                       "applyTheme('dark'); liveToasts.clear(); $('toasts').replaceChildren(); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1,
            "mobile": False}, session=instance.page_session)
    print("PASS: long prose, URLs, paths and unbroken identifiers wrap inside toasts and "
          "notification history, including repeat counts, on desktop and two phone widths "
          "in both themes", flush=True)


async def toast_dismiss_checks(instance, capture=False):
    """A toast ends in a full-height dismiss strip where the primary pointer is
    a mouse - on one line and on many, in both themes - a real press dismisses
    only its own toast, and a touch screen has no strip and its full width."""
    long_text = ("Laptop: Could not move project · /home/mira/projects/" + "preview" * 8 +
                 "/with/nested/folders is a mount point · choose a folder on the same filesystem")
    measure = """(() => {
        const rows=[...$('toasts').querySelectorAll('.toast')];
        for (const row of rows) for (const node of [row, ...row.children])
            for (const animation of node.getAnimations()) animation.finish();
        return rows.map(row => {
            const r=row.getBoundingClientRect(), css=getComputedStyle(row);
            const x=row.querySelector('.toast-x'), b=x.getBoundingClientRect(), xs=getComputedStyle(x);
            const icon=x.querySelector('svg').getBoundingClientRect();
            const text=row.querySelector('.toast-text').getBoundingClientRect();
            const border=parseFloat(css.borderTopWidth), rule=parseFloat(xs.borderLeftWidth);
            return {text:row.querySelector('.toast-text').textContent, display:xs.display,
                    label:x.getAttribute('aria-label'), type:x.type, last:row.lastElementChild===x,
                    width:b.width, top:b.top-r.top-border, bottom:r.bottom-border-b.bottom,
                    right:r.right-border-b.right, rule:xs.borderLeftWidth, padRight:css.paddingRight,
                    centre:[icon.left+icon.width/2-(b.left+rule+(b.width-rule)/2),
                            icon.top+icon.height/2-(b.top+b.height/2)],
                    gap:b.left-text.right, height:r.height, lines:Math.round(text.height/18.75),
                    inside:r.left>=0 && r.right<=innerWidth};
        });
    })()"""
    try:
        # This headless Chromium has no pointing device (pointer:none, and CDP
        # cannot emulate one), so the strip starts hidden - the gate working as
        # written. A mouse is then simulated by laying the stylesheet's own
        # (hover:hover) and (pointer:fine) rules over it, unconditionally.
        await evaluate(instance, "liveToasts.clear(); $('toasts').replaceChildren();"
                                 " toast('Gate', 'ok', 600000); true")
        gate = await evaluate(instance, """(() => ({
            media:matchMedia('(hover:hover) and (pointer:fine)').matches,
            display:getComputedStyle($('toasts').querySelector('.toast-x')).display}))()""")
        assert gate == {"media": False, "display": "none"}, gate
        borrowed = await evaluate(instance, """(() => {
            const rules=[];
            for (const sheet of document.styleSheets) for (const rule of sheet.cssRules)
                if (rule.type===CSSRule.MEDIA_RULE &&
                    rule.conditionText.replace(/\\s/g,'')==='(hover:hover)and(pointer:fine)')
                    for (const inner of rule.cssRules)
                        if (inner.cssText.includes('.toast')) rules.push(inner.cssText);
            const style=document.createElement('style'); style.id='toast-mouse-test';
            style.textContent=rules.join('\\n'); document.head.appendChild(style);
            return rules.length;
        })()""")
        assert borrowed >= 5, borrowed   # the padding, the strip, its hover, press and focus ring
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); liveToasts.clear(); $('toasts').replaceChildren();"
                           " toast('Copied', 'ok', 600000);"
                           " toast('Could not copy to the clipboard', 'bad', 600000);"
                           " toast('Could not copy to the clipboard', 'bad', 600000);"
                           " toast(%s, 'warn', 600000); true" % (json.dumps(theme), json.dumps(long_text)))
            rows = await evaluate(instance, measure)
            assert len(rows) == 3 and rows[1]["text"] == "Could not copy to the clipboard", rows
            for row in rows:
                context = (theme, row)
                assert row["display"] == "grid" and row["type"] == "button" and row["last"], context
                assert row["label"] == "Dismiss notification" and row["inside"], context
                assert row["width"] == 34 and row["rule"] == "1px" and row["padRight"] == "0px", context
                # the strip fills the toast's end exactly, inside its border
                assert abs(row["top"]) < .6 and abs(row["bottom"]) < .6 and abs(row["right"]) < .6, context
                assert abs(row["centre"][0]) < .6 and abs(row["centre"][1]) < .6, context
                assert abs(row["gap"] - 12) < .6, context
            # a one-line toast is no taller than a line of text and its padding;
            # a long one wraps and the strip grows with it
            assert rows[0]["height"] < 42 and rows[1]["height"] < 42, rows
            assert rows[2]["lines"] > 1 and rows[2]["height"] > rows[0]["height"] + 18, rows
            if capture:
                shot = await instance.call("Page.captureScreenshot", {"format": "png"},
                                           session=instance.page_session)
                (BASE / "data" / ("toast-dismiss-" + theme + ".png")).write_bytes(
                    base64.b64decode(shot["data"]))
        # a real press on the first toast's strip: the pointer's wash first,
        # then only that toast slides out and goes; the others stay put and
        # its notice can arrive again as a fresh row
        point = await evaluate(instance, """(() => {
            const r=$('toasts').querySelector('.toast .toast-x').getBoundingClientRect();
            return {x:r.x+r.width/2, y:r.y+r.height/2};
        })()""")
        await instance.call("Input.dispatchMouseEvent", dict(point, type="mouseMoved"),
                            session=instance.page_session)
        await until(instance, "getComputedStyle($('toasts').querySelector('.toast .toast-x'))"
                              ".backgroundColor!=='rgba(0, 0, 0, 0)'")
        washed = await evaluate(instance, """(() => {
            const x=$('toasts').querySelector('.toast .toast-x'), css=getComputedStyle(x);
            return {wash:css.backgroundColor, cursor:css.cursor};
        })()""")
        assert washed["cursor"] == "pointer" and washed["wash"] != "rgba(0, 0, 0, 0)", washed
        await evaluate(instance, """(() => {
            const row=$('toasts').querySelector('.toast');
            window.__slide=new Promise(done => {
                row.addEventListener('transitionend', event => done(event.propertyName), {once:true});
                setTimeout(() => done('none'), 1500);
            });
            return true;
        })()""")
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", dict(point, type=kind, button="left", clickCount=1),
                                session=instance.page_session)
        # the slide really ran: the browser's own transition ended, not the fallback timer
        assert await evaluate(instance, "window.__slide") in ("transform", "opacity")
        await until(instance, "[...$('toasts').querySelectorAll('.toast-text')].map(n=>n.textContent)"
                              ".join('|').startsWith('Could not copy to the clipboard')")
        left = await evaluate(instance, """(() => ({
            texts:[...$('toasts').querySelectorAll('.toast-text')].map(n=>n.textContent),
            count:$('toasts').querySelector('.toast-count').textContent,
            live:liveToasts.size}))()""")
        assert left["texts"][0] == "Could not copy to the clipboard" and len(left["texts"]) == 2, left
        assert left["count"] == "2 ×" and left["live"] == 2, left
        await evaluate(instance, "toast('Copied', 'ok', 600000); true")
        assert await evaluate(instance, "$('toasts').querySelectorAll('.toast').length===3"
                                        " && !$('toasts').lastElementChild.querySelector('.toast-count')")
        # a touch screen swipes instead: no strip, and the toast keeps its padding
        await evaluate(instance, "document.getElementById('toast-mouse-test').remove(); true")
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True},
            session=instance.page_session)
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5},
                            session=instance.page_session)
        assert await evaluate(instance, "!precisePointer() && matchMedia('(pointer:coarse)').matches")
        phone = await evaluate(instance, """(() => [...$('toasts').querySelectorAll('.toast')].map(row => {
            const x=row.querySelector('.toast-x'), css=getComputedStyle(row);
            const text=row.querySelector('.toast-text').getBoundingClientRect(), r=row.getBoundingClientRect();
            return {display:getComputedStyle(x).display, box:x.getBoundingClientRect().width,
                    padRight:css.paddingRight, room:r.right-1-text.right};
        }))()""")
        for row in phone:
            assert row["display"] == "none" and row["box"] == 0, phone
            assert row["padRight"] == "14px" and abs(row["room"] - 14) < .6, phone
    finally:
        await instance.call("Emulation.setTouchEmulationEnabled", {"enabled": False},
                            session=instance.page_session)
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            session=instance.page_session)
        await evaluate(instance, "document.getElementById('toast-mouse-test')?.remove();"
                                 " applyTheme('dark'); liveToasts.clear(); $('toasts').replaceChildren(); true")
    print("PASS: toasts are gated to a mouse and end in a full-height dismiss strip on one line "
          "and many, in both themes; a real press dismisses only its own toast; a touch screen "
          "has none", flush=True)


# The chart palette the validator passed on the console's two surfaces
# (#12141a dark, #ffffff light): the Engine grouping wears each engine's slot.
USAGE_PALETTE = {
    "dark": {"claude": "#d95926", "codex": "#199e70", "opencode": "#9085e9"},
    "light": {"claude": "#eb6834", "codex": "#1baf7a", "opencode": "#4a3aa7"},
}


def css_rgb(colour):
    value = colour.lstrip("#")
    return "rgb({}, {}, {})".format(*(int(value[at:at + 2], 16) for at in (0, 2, 4)))


async def token_usage_checks(instance, capture=False):
    """The Token usage sheet, in a real browser: the chart button stands
    between the schedules clock and the tray, drawn and sized like them; a real click
    opens the sheet, which reads this node's ledger over the real route and
    shows what the node's own report says; stacked columns stay thin with the
    surface gap between segments, the rounded end on the stack's top alone
    and each engine in its validated hue in both themes, text never in a
    series colour; a real hover and the arrow keys read one column, Escape
    goes back to the range without closing the sheet, and a pointer run
    across every column by model moves neither the plot nor any series in
    the readout, on a desktop or a phone; on a phone nothing
    overflows, the table folds its split under the names and the dates under
    the chart never touch; Back closes the sheet and Forward reads a fresh
    one; and a real click on a session opens it."""
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1,
        "mobile": False}, session=instance.page_session)
    await evaluate(instance, "applyTheme('dark'); for (const key of ['puppy.usage.range',"
                             "'puppy.usage.by','puppy.usage.measure']) "
                             "localStorage.removeItem(lsKey(key)); true")
    await asyncio.sleep(.35)
    point = await evaluate(instance, """(() => {
        const button=document.getElementById('btn-usage'), tray=document.getElementById('btn-notices');
        const r=button.getBoundingClientRect(), t=tray.getBoundingClientRect();
        const glyph=button.querySelector('svg').getBoundingClientRect();
        const trayGlyph=tray.querySelector('svg').getBoundingClientRect();
        return {x:r.x+r.width/2, y:r.y+r.height/2, before:button.previousElementSibling.id,
                after:button.nextElementSibling.id, label:button.getAttribute('aria-label'),
                box:[r.width, r.height, r.top], trayBox:[t.width, t.height, t.top],
                glyph:[glyph.width, glyph.height], trayGlyph:[trayGlyph.width, trayGlyph.height],
                centre:glyph.top+glyph.height/2-(r.top+r.height/2)};
    })()""")
    assert point["before"] == "btn-schedules" and point["after"] == "btn-notices", point
    assert point["label"] == "Token usage", point
    assert point["box"] == point["trayBox"] and point["glyph"] == point["trayGlyph"], point
    assert abs(point["centre"]) < .6, point
    reads = "performance.getEntriesByType('resource').filter(e=>e.name.includes('/api/token-usage?')).length"
    before = await evaluate(instance, reads)
    for kind in ("mousePressed", "mouseReleased"):
        await instance.call("Input.dispatchMouseEvent", {
            "type": kind, "x": point["x"], "y": point["y"], "button": "left",
            "clickCount": 1}, session=instance.page_session)
    settled = ("!!document.querySelector('.token-usage-modal .tu-plot svg') && "
               "!document.querySelector('.token-usage-modal').hasAttribute('aria-busy')")
    await until(instance, settled)
    assert await evaluate(instance, reads) == before + 1, "one read of this node"
    # What the sheet shows is what the node's report says for the same span.
    span = await evaluate(instance, "usageSpan('30')")
    served = token_usage.report(span["since"], span["until"])
    totals = served["totals"]
    whole = totals["input"] + totals["output"] + totals["cache_read"] + totals["cache_write"]
    expected = await evaluate(instance, "[%d,%d,%d,%d].map(fmtUsage).concat([(%d).toLocaleString()])" % (
        whole, totals["input"], totals["cache_read"] + totals["cache_write"], totals["output"],
        totals["turns"]))
    shown = await evaluate(instance, """(() => {
        const m=document.querySelector('.token-usage-modal'), all=s=>[...m.querySelectorAll(s)].map(n=>n.textContent);
        return {labels:all('.tu-tile-label'), tiles:all('.tu-tile-value'), pressed:all('.seg-btn.on'),
                legend:all('.tu-legend-item'), rows:all('.tu-table .tu-name-label'),
                sessions:all('.tu-session-name'), caption:m.querySelector('.tu-sessions-section .field-optional').textContent,
                openable:m.querySelectorAll('button.tu-session').length,
                clipped:[...m.querySelectorAll('.tu-tile-value,.tu-tile-sub')].filter(n=>n.scrollWidth>n.clientWidth+1).length};
    })()""")
    assert shown["labels"] == ["Total", "Input", "Cache", "Output", "Turns"], shown
    assert shown["tiles"] == expected, (shown, expected)
    assert shown["pressed"] == ["30 days", "Backend", "All"] and shown["clipped"] == 0, shown
    assert shown["rows"] == ["Studio"] and shown["legend"] == [], "one backend is one series, with no legend"
    names = [entry["name"] for entry in served["sessions"]]
    assert shown["sessions"] == names + ["Session titles"], (shown, names)
    assert shown["caption"] == "· {}".format(served["session_count"]) and shown["openable"] == len(names), shown

    async def press(selector):
        spot = await evaluate(instance, """(() => {
            const node=document.querySelector(%s);
            node.scrollIntoView({block:'nearest'});
            const r=node.getBoundingClientRect();
            return {x:r.x+r.width/2, y:r.y+r.height/2};
        })()""" % json.dumps(selector))
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {
                "type": kind, "x": spot["x"], "y": spot["y"], "button": "left",
                "clickCount": 1}, session=instance.page_session)

    await press(".token-usage-modal .tu-lens .seg-btn:nth-child(2)")
    await until(instance, "document.querySelector('.tu-lens .seg-btn.on').textContent === 'Engine'")
    assert await evaluate(instance, reads) == before + 1, "a grouping redraws what is in hand"
    columns = """(() => {
        const plot=document.querySelector('.token-usage-modal .tu-plot'), box=plot.getBoundingClientRect();
        const columns=new Map();
        for (const bar of plot.querySelectorAll('.tu-bar')) {
            const r=bar.getBoundingClientRect(), key=Math.round(r.left*4);
            if (!columns.has(key)) columns.set(key, []);
            columns.get(key).push({top:r.top, bottom:r.bottom, left:r.left, right:r.right,
                round:bar.getAttribute('d').includes('Q'), fill:getComputedStyle(bar).fill});
        }
        const legend=[...document.querySelectorAll('.token-usage-modal .tu-legend-item')].map(item => ({
            label:item.textContent, swatch:getComputedStyle(item.querySelector('.tu-swatch')).backgroundColor,
            colour:getComputedStyle(item.querySelector('.tu-legend-label')).color}));
        const texts=[...document.querySelectorAll('.token-usage-modal .tu-tile-value,.token-usage-modal .tu-read-value,'+
            '.token-usage-modal .tu-name-label,.token-usage-modal .tu-tick,.token-usage-modal .tu-read-label')]
            .map(node => node.tagName.toLowerCase() === 'text' ? getComputedStyle(node).fill : getComputedStyle(node).color);
        const base=plot.querySelector('.tu-base').getBoundingClientRect();
        return {box:{left:box.left, right:box.right, top:box.top, bottom:box.bottom},
                baseline:base.top+base.height/2, columns:[...columns.values()], legend, texts,
                engines:['claude','codex','opencode'].map(key => engineInfo(0, key).label)};
    })()"""
    for theme in ("dark", "light"):
        await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
        await asyncio.sleep(.2)
        drawn = await evaluate(instance, columns)
        palette = {key: css_rgb(value) for key, value in USAGE_PALETTE[theme].items()}
        assert [item["label"] for item in drawn["legend"]] == drawn["engines"], drawn["legend"]
        assert [item["swatch"] for item in drawn["legend"]] == \
            [palette["claude"], palette["codex"], palette["opencode"]], (theme, drawn["legend"])
        assert len(drawn["columns"]) == 30, len(drawn["columns"])
        colours = set(palette.values())
        assert not colours & set(drawn["texts"] + [item["colour"] for item in drawn["legend"]]), \
            "text wears text colours, never a series colour"
        # the baseline is a 1px hairline centred half a pixel under the
        # plot's floor: the stack stands on its top edge
        floor = drawn["baseline"] - .5
        for column in drawn["columns"]:
            column.sort(key=lambda part: part["top"])
            assert all(drawn["box"]["left"] <= part["left"] and part["right"] <= drawn["box"]["right"]
                       and part["right"] - part["left"] <= 24.01 for part in column), column
            # bottom to top in slot order: the engines' own hues, one each
            assert [part["fill"] for part in reversed(column)] == \
                [palette["claude"], palette["codex"], palette["opencode"]], (theme, column)
            assert column[0]["round"] and not any(part["round"] for part in column[1:]), column
            assert abs(column[-1]["bottom"] - floor) < .05, (column, floor)
            for upper, lower in zip(column, column[1:]):
                assert abs(lower["top"] - upper["bottom"] - 2) < .05, (upper, lower)
    await evaluate(instance, "applyTheme('dark'); true")
    # A real hover reads the column under the pointer; leaving goes back to
    # the whole range.
    drawn = await evaluate(instance, columns)
    ordered = sorted(drawn["columns"], key=lambda column: column[0]["left"])
    target = ordered[10]
    x = (target[0]["left"] + target[0]["right"]) / 2
    y = (drawn["box"]["top"] + drawn["box"]["bottom"]) / 2
    await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y},
                        session=instance.page_session)
    day = await evaluate(instance, """(() => {
        const s=usageSpan('30'), d=new Date(s.since*1000); d.setDate(d.getDate()+10);
        const next=new Date(d); next.setDate(next.getDate()+1);
        return {start:d.getTime()/1000, end:next.getTime()/1000,
                label:usageBucketLabel({start:d.getTime()/1000}, 'day', true)};
    })()""")
    await until(instance, "document.querySelector('.tu-read-when').textContent === %s" % json.dumps(day["label"]))
    used = sum(row[3] + row[4] + row[5] + row[6] for row in served["buckets"]
               if day["start"] <= row[0] < day["end"])
    hover = await evaluate(instance, """(() => {
        const m=document.querySelector('.token-usage-modal');
        return {sum:m.querySelector('.tu-read-sum').textContent, expected:fmtUsage(%d),
                hot:m.querySelectorAll('.tu-hot').length, dim:m.querySelectorAll('.tu-bar.dim').length,
                bars:m.querySelectorAll('.tu-bar').length};
    })()""" % used)
    assert hover["sum"] == hover["expected"] and hover["hot"] == 1, hover
    assert hover["dim"] == hover["bars"] - len(target), hover
    await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": drawn["box"]["top"] - 120},
                        session=instance.page_session)
    await until(instance, "document.querySelector('.tu-read-when').textContent === 'Last 30 days'")
    # The keys read one column at a time; Escape is the reader's, not the sheet's.
    await evaluate(instance, "document.querySelector('.token-usage-modal .tu-plot').focus(); true")

    async def key(name, code):
        for kind in ("rawKeyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {
                "type": kind, "key": name, "code": name, "windowsVirtualKeyCode": code},
                session=instance.page_session)

    today = await evaluate(instance, """(() => {
        const d=new Date(); d.setHours(0,0,0,0); const y=new Date(d); y.setDate(y.getDate()-1);
        return [usageBucketLabel({start:d.getTime()/1000}, 'day', true),
                usageBucketLabel({start:y.getTime()/1000}, 'day', true)];
    })()""")
    await key("End", 35)
    await until(instance, "document.querySelector('.tu-read-when').textContent === %s" % json.dumps(today[0]))
    await key("ArrowLeft", 37)
    await until(instance, "document.querySelector('.tu-read-when').textContent === %s" % json.dumps(today[1]))
    await key("Escape", 27)
    await until(instance, "document.querySelector('.tu-read-when').textContent === 'Last 30 days'")
    assert await evaluate(instance, "!!document.querySelector('.token-usage-modal')"), "the sheet stays open"
    # The readout stands still while it is read. By model, where the days
    # used different models, the pointer runs across every column: the plot
    # never moves, the readout keeps its height and every series keeps its
    # place, a column without one reading nought - on a desktop and a phone.
    await press(".token-usage-modal .tu-lens .seg-btn:nth-child(3)")
    await until(instance, "document.querySelector('.tu-lens .seg-btn.on').textContent === 'Model'")
    readout = """(() => {
        const m=document.querySelector('.token-usage-modal');
        return {plot:m.querySelector('.tu-plot').getBoundingClientRect().top,
                height:m.querySelector('.tu-readout').getBoundingClientRect().height,
                items:[...m.querySelectorAll('.tu-read-item')].map(item => {
                    const r=item.getBoundingClientRect();
                    return [Math.round(r.left*2)/2, Math.round(r.top*2)/2, Math.round(r.width*2)/2];
                }),
                none:m.querySelectorAll('.tu-read-item.none').length,
                clipped:[...m.querySelectorAll('.tu-read-value')].filter(n => n.scrollWidth > n.clientWidth + .5).length,
                when:m.querySelector('.tu-read-when').textContent};
    })()"""

    async def steady(where):
        drawn = await evaluate(instance, columns)
        rest = await evaluate(instance, readout)
        assert len(rest["items"]) >= 4 and rest["none"] == 0, (where, rest)
        y = (drawn["box"]["top"] + drawn["box"]["bottom"]) / 2
        seen, quiet = rest["when"], 0
        for column in sorted(drawn["columns"], key=lambda parts: parts[0]["left"]):
            x = (column[0]["left"] + column[0]["right"]) / 2
            await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y},
                                session=instance.page_session)
            await until(instance, "document.querySelector('.tu-read-when').textContent !== %s" % json.dumps(seen))
            read = await evaluate(instance, readout)
            seen = read["when"]
            quiet += read["none"] > 0
            assert abs(read["plot"] - rest["plot"]) < .01 and abs(read["height"] - rest["height"]) < .01, \
                (where, seen, rest, read)
            assert read["items"] == rest["items"] and read["clipped"] == 0, (where, seen, rest, read)
        assert quiet, (where, "no column lacked a model, so nothing was proved")
        await instance.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": drawn["box"]["top"] - 120},
                            session=instance.page_session)
        await until(instance, "document.querySelector('.tu-read-when').textContent === 'Last 30 days'")

    await steady("desktop")
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True},
        session=instance.page_session)
    await evaluate(instance, "new Promise(resolve => setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(resolve)), 120))")
    await steady("phone")
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
        session=instance.page_session)
    await press(".token-usage-modal .tu-lens .seg-btn:nth-child(2)")
    await until(instance, "document.querySelector('.tu-lens .seg-btn.on').textContent === 'Engine'")
    if capture:
        shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
        (BASE / "data" / "token-usage-desktop.png").write_bytes(base64.b64decode(shot["data"]))
    # A phone: the sheet keeps to the screen, the chart is redrawn at its
    # width with dates that never touch, and the table's split rides under
    # each name instead of in columns of its own.
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True},
        session=instance.page_session)
    await evaluate(instance, "new Promise(resolve => setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(resolve)), 120))")
    for theme in ("light", "dark"):
        await evaluate(instance, "applyTheme(%s); true" % json.dumps(theme))
        phone = await evaluate(instance, """(() => {
            const m=document.querySelector('.token-usage-modal'), r=m.getBoundingClientRect();
            const plot=m.querySelector('.tu-plot'), svg=plot.querySelector('svg');
            const dates=[...svg.querySelectorAll('.tu-tick')].filter(t => t.getAttribute('text-anchor') !== 'end' ||
                    +t.getAttribute('y') > +svg.getAttribute('height') - 10)
                .map(t => t.getBoundingClientRect()).filter(b => b.top > plot.getBoundingClientRect().bottom - 20)
                .sort((a, b) => a.left - b.left);
            const wide=[...m.querySelectorAll('.tu-wide')].every(n => getComputedStyle(n).display === 'none');
            const split=[...m.querySelectorAll('.tu-split')].every(n => getComputedStyle(n).display !== 'none' && n.getBoundingClientRect().width > 0);
            const inside=[...m.querySelectorAll('.seg,.tu-tile,.tu-table,.tu-sessions,.tu-legend')]
                .every(n => n.getBoundingClientRect().right <= r.right + .5 && n.getBoundingClientRect().left >= r.left - .5);
            return {fits:r.left >= 0 && r.right <= innerWidth, overflow:m.scrollWidth - m.clientWidth,
                    svg:+svg.getAttribute('width'), plot:Math.round(plot.clientWidth), wide, split, inside,
                    dates:dates.map(b => [b.left, b.right]),
                    clipped:[...m.querySelectorAll('.tu-tile-value')].filter(n => n.scrollWidth > n.clientWidth + 1).length};
        })()""")
        assert phone["fits"] and phone["overflow"] <= 1 and phone["inside"], phone
        assert phone["svg"] == phone["plot"] and phone["wide"] and phone["split"], phone
        assert phone["clipped"] == 0 and len(phone["dates"]) >= 2, phone
        for (_, right), (left, _) in zip(phone["dates"], phone["dates"][1:]):
            assert left - right >= 4, phone["dates"]
        if capture:
            shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
            (BASE / "data" / ("token-usage-mobile-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
        session=instance.page_session)
    # Back closes the sheet; Forward opens a fresh one that reads again and
    # keeps the grouping chosen here.
    await evaluate(instance, "history.back(); true")
    await until(instance, "!document.querySelector('.token-usage-modal')")
    await evaluate(instance, "history.forward(); true")
    await until(instance, settled + " && document.querySelector('.tu-lens .seg-btn.on').textContent === 'Engine'")
    assert await evaluate(instance, reads) == before + 2
    # Rolling 24 hours asks for the exact span and draws hourly clock labels.
    await press(".tu-range .seg-btn:first-child")
    await until(instance, settled + " && document.querySelector('.tu-read-when').textContent === 'Last 24 hours'")
    span = await evaluate(instance, """(() => {
        const url=new URL(performance.getEntriesByType('resource').filter(e=>e.name.includes('/api/token-usage?')).at(-1).name);
        return Object.fromEntries(['since','until','step','offset'].map(key=>[key,Number(url.searchParams.get(key))]));
    })()""")
    assert span["until"] - span["since"] == 86400 and span["step"] == 3600, span
    served = token_usage.report(**span)
    expected = sum(served["totals"][key] for key in ("input", "output", "cache_read", "cache_write"))
    assert await evaluate(instance, "document.querySelector('.tu-read-sum').textContent===fmtUsage(%d)" % expected)
    for width, height in ((1440, 900), (390, 844), (320, 844)):
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 1,
            "mobile": width < 900}, session=instance.page_session)
        await evaluate(instance, "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(%s); document.querySelector('.token-usage-modal').scrollTop=0; true" % json.dumps(theme))
            layout = await evaluate(instance, """(() => {
                const m=document.querySelector('.token-usage-modal'), r=m.getBoundingClientRect();
                return {fits:r.left>=0 && r.right<=innerWidth, overflow:m.scrollWidth-m.clientWidth,
                    labels:[...m.querySelectorAll('.tu-tile-label')].map(n=>n.textContent),
                    prices:m.textContent.includes('$') || m.textContent.includes('cost'),
                    ranges:[...m.querySelectorAll('.tu-range .seg-btn')].map(n=>n.textContent),
                    ticks:[...m.querySelectorAll('.tu-tick')].map(n=>n.textContent).filter(s=>s.includes(':')),
                    clipped:[...m.querySelectorAll('.tu-range,.tu-read-head,.tu-tile-value')].filter(n=>n.scrollWidth>n.clientWidth+1).length};
            })()""")
            assert layout["fits"] and layout["overflow"] <= 1 and not layout["prices"] and not layout["clipped"], (width, theme, layout)
            assert layout["labels"] == ["Total", "Input", "Cache", "Output", "Turns"], layout
            assert layout["ranges"] == ["24 hours", "7 days", "30 days", "90 days", "All"] and len(layout["ticks"]) >= 2, layout
            # Hour/date labels must also fit while a narrow phone reads a
            # column, without moving the plot or its series readout.
            rest = await evaluate(instance, readout)
            await evaluate(instance, "document.querySelector('.tu-plot').dispatchEvent(new KeyboardEvent('keydown',{key:'Home',bubbles:true})); true")
            active = await evaluate(instance, readout)
            assert active["plot"] == rest["plot"] and active["items"] == rest["items"], (width, rest, active)
            assert await evaluate(instance, "(() => {const n=document.querySelector('.tu-read-head'); return n.scrollWidth<=n.clientWidth+1})()"), (width, active)
            await evaluate(instance, "document.querySelector('.tu-plot').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); true")
            if capture:
                shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                (BASE / "data" / ("token-usage-24h-%d-%s.png" % (width, theme))).write_bytes(base64.b64decode(shot["data"]))
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    await evaluate(instance, "document.querySelector('.tu-plot').focus(); true")
    await instance.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Home", "code": "Home", "windowsVirtualKeyCode": 36}, session=instance.page_session)
    assert await evaluate(instance, "document.querySelector('.tu-read-when').textContent.includes(':')")
    await instance.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27}, session=instance.page_session)
    await evaluate(instance, "history.back(); true")
    await until(instance, "!document.querySelector('.token-usage-modal')")
    await evaluate(instance, "history.forward(); true")
    await until(instance, settled + " && document.querySelector('.tu-read-when').textContent === 'Last 24 hours'")
    # A session's row opens that session and puts the sheet away.
    first = await evaluate(instance, "document.querySelector('button.tu-session .tu-session-name').textContent")
    sid = next(entry["id"] for entry in served["sessions"] if entry["name"] == first)
    opened_before = await evaluate(instance, "!!state.views['s:0:%d']" % sid)
    await press(".token-usage-modal button.tu-session")
    await until(instance, "!document.querySelector('.token-usage-modal') && !!state.views['s:0:%d']" % sid)
    if not opened_before:
        await evaluate(instance, "closeTab('s:0:%d'); true" % sid)
    await evaluate(instance, "activateTab('s:0:1'); for (const key of ['puppy.usage.range','puppy.usage.by',"
                             "'puppy.usage.measure']) localStorage.removeItem(lsKey(key)); true")
    print("PASS: token usage sheet - the button between the schedules clock and the tray, the node's own report "
          "read over its route, thin stacked columns with surface gaps in each engine's validated hue in "
          "both themes, hover and key readouts that never move the plot, a phone layout that keeps to "
          "the screen, Back/Forward "
          "and a session opened from its row", flush=True)


async def modal_header_checks(instance, capture=False):
    """Shared close control: layout, real pointer/keyboard input, and forms."""
    async def press(key, code, modifiers=0):
        for phase in ("keyDown", "keyUp"):
            await instance.call("Input.dispatchKeyEvent", {"type": phase, "key": key,
                "code": key, "windowsVirtualKeyCode": code, "modifiers": modifiers,
                **({"text": "\r"} if key == "Enter" and phase == "keyDown" else {})},
                session=instance.page_session)

    for width in (1440, 390, 320):
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": 900 if width == 1440 else 844,
            "deviceScaleFactor": 1, "mobile": width != 1440}, session=instance.page_session)
        for theme in ("dark", "light"):
            await evaluate(instance, "applyTheme(" + json.dumps(theme) + "); true")
            for name, script, ready in (
                ("git", "modalSessionGit(0,findSessionMeta(0,1))", "!document.querySelector('.session-git-modal').hasAttribute('aria-busy') && !!document.querySelector('.session-git-log .sgl-hash')"),
                ("usage", "modalTokenUsage()", "!!document.querySelector('.tu-plot svg')"),
                ("form", """window.headerSubmits=0; window.headerEditor=modal('<form><h2>A long dialog title that wraps safely alongside the close control</h2><input id="header-field"><div class="m-btns"><button type="submit" class="btn" id="header-save">Save</button></div></form>');
                    headerEditor.m.querySelector('form').onsubmit=e=>{e.preventDefault();headerSubmits++};
                    headerEditor.m.querySelector('#header-field').focus()""", "true"),
            ):
                await evaluate(instance, "document.getElementById('btn-usage').focus(); " + script + "; true")
                await until(instance, ready + " && !navigation.pending && !navigation.scheduled")
                layout = await evaluate(instance, """(() => {
                    const m=modalStack[modalStack.length-1].m; m.scrollTop=0;
                    const h=m.querySelector('h2'), b=m.querySelector('.modal-close'), svg=b.querySelector('svg');
                    const r=b.getBoundingClientRect(), title=h.getBoundingClientRect(), box=m.getBoundingClientRect(), icon=svg.getBoundingClientRect();
                    const style=getComputedStyle(m);
                    return {x:r.x+r.width/2,y:r.y+r.height/2,
                        label:b.getAttribute('aria-label'),type:b.type,count:m.querySelectorAll('.modal-close').length,
                        aligned:Math.abs(title.top+title.height/2-r.top-r.height/2)<.1,
                        centered:Math.abs(icon.x+icon.width/2-r.x-r.width/2)<.1 && Math.abs(icon.y+icon.height/2-r.y-r.height/2)<.1,
                        right:Math.abs(r.right-(box.left+parseFloat(style.borderLeftWidth)+m.clientWidth-parseFloat(style.paddingRight)))<1,
                        separate:title.right+12<=r.left+.1,hit:b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)),
                        fits:box.left>=0 && box.right<=innerWidth && m.scrollWidth<=m.clientWidth,
                        target:r.width>=32 && r.height>=32};
                })()""")
                assert layout["label"] == "Close dialog" and layout["type"] == "button" and layout["count"] == 1, layout
                for field in ("aligned", "centered", "right", "separate", "hit", "fits", "target"):
                    assert layout[field], (width, theme, name, field, layout)
                if capture and width != 320 and name != "form":
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("modal-header-{}-{}-{}.png".format(name, width, theme))).write_bytes(base64.b64decode(shot["data"]))
                if name == "form":
                    # The cross is first in the Tab loop, never an implicit submit.
                    await evaluate(instance, "document.getElementById('header-save').focus(); true")
                    await press("Tab", 9)
                    assert await evaluate(instance, "document.activeElement.classList.contains('modal-close')")
                    await press("Tab", 9, 8)
                    assert await evaluate(instance, "document.activeElement.id==='header-save'")
                    await press("Tab", 9)
                    await press("Enter", 13)
                else:
                    for phase in ("mousePressed", "mouseReleased"):
                        await instance.call("Input.dispatchMouseEvent", {"type": phase,
                            "x": layout["x"], "y": layout["y"], "button": "left", "clickCount": 1},
                            session=instance.page_session)
                try:
                    await until(instance, "!modalStack.length && !navigation.pending && !navigation.scheduled")
                except AssertionError:
                    detail = await evaluate(instance, "({open:modalStack.length,pending:navigation.pending,scheduled:navigation.scheduled,focus:document.activeElement.className,submits:window.headerSubmits})")
                    raise AssertionError((width, theme, name, detail))
                assert await evaluate(instance, "document.activeElement.id==='btn-usage'"), (name, "focus return")
                if name == "form":
                    assert await evaluate(instance, "headerSubmits===0"), "the X submitted its enclosing form"
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    await evaluate(instance, "applyTheme('dark'); true")
    print("PASS: modal header close alignment, desktop/phone in both themes, pointer and keyboard dismissal, Tab loop, focus return and no form submission")


async def navigation_checks(instance, url, sid, capture=False):
    """Real popstate, hash/reload and UI lifecycle; no command is replayed."""
    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
        session=instance.page_session)

    async def run(script):
        await evaluate(instance, script + "; true")
        await until(instance, "!navigation.pending && !navigation.scheduled")

    async def travel(delta, condition):
        await evaluate(instance, "history.go(%d); true" % delta)
        await until(instance, condition + " && !navigation.pending && !navigation.scheduled")

    await run("for (const item of [...modalStack].reverse()) item.close(); closeDrawer(); closeHostPanel(); closeNoticesPanel()")
    await modal_header_checks(instance, capture)
    await run("openSessionTab(0,1,findSessionMeta(0,1)); state.views['s:0:1'].select(1)")
    await run("openSessionTab(0,2,findSessionMeta(0,2))")
    await run("openSettingsTab()")
    await until(instance, "!!state.views.settings.inner.querySelector('input')")
    await run("window.navSettingsField=state.views.settings.inner.querySelector('input'); navSettingsField.value='history-draft'; window.navSettingsScroll=state.views.settings.root.querySelector('.settings-scroll'); navSettingsScroll.scrollTop=300; navigationRemember()")
    await run("openSearchTab()")
    await travel(-1, "state.active==='settings'")
    assert await evaluate(instance, "navSettingsField.isConnected && navSettingsField.value==='history-draft' && navSettingsScroll.scrollTop===300")
    await run("""window.navBackend={id:991,name:'History fixture',capabilities:['timeout-settings'],availability:{state:'online'}};
        state.backends.push(navBackend); state.remoteOk[991]=true; state.remoteTimeouts[991]=state.timeouts;
        window.navSettings=state.views.settings;
        navSettings.inner.querySelector('.timeouts-card').replaceWith(navSettings.timeoutSettingsCard(
          [{bid:0,name:'Studio'},{bid:991,name:'History fixture'}],state.timeouts,navSettings.renderGeneration));
        window.navBackendChoice=navSettings.inner.querySelector('.timeouts-card select');
        navBackendChoice.value='991'; navBackendChoice.dispatchEvent(new Event('change',{bubbles:true}))""")
    await travel(-1, "navBackendChoice.value==='0'")
    await travel(1, "navBackendChoice.value==='991'")
    await travel(-1, "navBackendChoice.value==='0'")
    await run("state.backends=state.backends.filter(node=>node!==navBackend); delete state.remoteOk[991]; delete state.remoteTimeouts[991]")
    await travel(-1, "state.active==='s:0:2'")
    await run("openSearchTab()")
    await run("state.views.search.presetQuery('dashboard')")
    await until(instance, "!state.views.search.searchController")
    # The session with more matches than its first page carries the button;
    # a real press loads the rest over the node's own route: every row where
    # the preview stood, the button gone, and no notice raised.
    await until(instance, "document.querySelector('.search-results .sh-more')?.textContent==='Show all 8 matches'"
                          " && document.querySelectorAll('.search-results .sh-matches .sh-match').length===5")
    await evaluate(instance, "document.getElementById('toasts').replaceChildren();"
                             " document.querySelector('.search-results .sh-more').click(); true")
    await until(instance, "!document.querySelector('.search-results .sh-more')"
                          " && document.querySelectorAll('.search-results .sh-matches .sh-match').length===8")
    assert await evaluate(instance, "!document.querySelector('#toasts .toast') && state.views.search.pageRequests.size===0")
    # Results on display make the filters live. Typing in the box asks
    # nothing; a real press on the Tools chip runs the results' own query
    # again over the node's own route - no press on Search, the draft left
    # in the box and not searched - and the tool rows leave with the kind.
    await run("""window.navSearchApi=api; window.navSearches=[];
        api=(bid,path,opts)=>{ if(path.startsWith('search?')) navSearches.push(new URLSearchParams(path.slice(7)).get('q'));
          return navSearchApi(bid,path,opts); };
        state.views.search.input.focus()""")
    await instance.call("Input.insertText", {"text": " draft"}, session=instance.page_session)
    assert await evaluate(instance, "state.views.search.input.value==='dashboard draft' && navSearches.length===0"
                                    " && !state.views.search.searchController")

    async def press_kind(label, pressed):
        point = await evaluate(instance, """(() => {
            const chip=[...document.querySelectorAll('.search-kinds .search-chip')].find(c=>c.textContent===%s);
            const r=chip.getBoundingClientRect();
            return {x:r.x+r.width/2, y:r.y+r.height/2, pressed:chip.getAttribute('aria-pressed')};
        })()""" % json.dumps(label))
        assert point["pressed"] == pressed, point
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {
                "type": kind, "x": point["x"], "y": point["y"], "button": "left",
                "clickCount": 1}, session=instance.page_session)
        await until(instance, "!state.views.search.searchController && !navigation.pending && !navigation.scheduled")

    await press_kind("Tools", "true")
    filtered = await evaluate(instance, """(() => ({
        asked: navSearches, draft: state.views.search.input.value,
        kinds: state.views.search.lastCore.kinds, tools: state.views.search.kinds.has('tool'),
        count: document.querySelector('.search-results .sh-count').textContent,
        rows: [...document.querySelectorAll('.search-results .sh-kind')].map(n=>n.textContent).sort(),
        more: !!document.querySelector('.search-results .sh-more'),
        toasts: document.querySelectorAll('#toasts .toast').length,
    }))()""")
    assert filtered == {"asked": ["dashboard"], "draft": "dashboard draft",
                        "kinds": "title,user,assistant,thinking,info", "tools": False,
                        "count": "4 matches", "rows": ["Prompt", "Reply", "System", "Title"],
                        "more": False, "toasts": 0}, filtered
    # Back restores the results the chip replaced - every kind, the eight
    # rows Show all loaded - without asking again; Forward the filtered
    # ones; the chip pressed back on searches once more and leaves the
    # saved kinds as they were found.
    await travel(-1, "state.views.search.kinds.has('tool')")
    assert await evaluate(instance, "navSearches.length===1 && state.views.search.input.value==='dashboard'"
                                    " && document.querySelectorAll('.search-results .sh-match').length===8"
                                    " && [...document.querySelectorAll('.search-kinds .search-chip')]"
                                    ".find(c=>c.textContent==='Tools').getAttribute('aria-pressed')==='true'")
    await travel(1, "!state.views.search.kinds.has('tool')")
    assert await evaluate(instance, "navSearches.length===1"
                                    " && document.querySelectorAll('.search-results .sh-match').length===4")
    await press_kind("Tools", "false")
    assert await evaluate(instance, "navSearches.length===2 && state.views.search.kinds.size===6"
                                    " && document.querySelector('.search-results .sh-more')?.textContent==='Show all 8 matches'"
                                    " && JSON.parse(lsGet('puppy.search')).kinds.length===6")
    await run("api=navSearchApi")
    await run("state.views.search.presetQuery('cards')")
    await until(instance, "!state.views.search.searchController")
    await travel(-1, "state.views.search.input.value==='dashboard'")
    assert await evaluate(instance, "state.views.search.lastCore.q==='dashboard' && !!state.views.search.resultsBox.children.length")
    await travel(1, "state.views.search.input.value==='cards'")
    await run("state.views.search.openMatch(0,findSessionMeta(0,1),4)")
    await until(instance, "state.active==='s:0:1' && state.views['s:0:1'].navigationSeq===4")
    await travel(-1, "state.active==='search' && state.views.search.input.value==='cards'")
    await travel(1, "state.active==='s:0:1' && state.views['s:0:1'].navigationSeq===4")

    # A slow transcript jump cannot overwrite a newer jump or leave the live
    # transcript detached after its result has been abandoned.
    await run("""window.navReadApi=api; window.navWindow=null;
        api=(bid,path,opts)=>path.includes('/events?after_seq=') ?
          new Promise(resolve=>navWindow=resolve) : navReadApi(bid,path,opts);
        window.navChat=state.views['s:0:1'].activeView(); navChat.jumpToSeq(5000)""")
    await until(instance, "!!navWindow")
    await run("navChat.jumpToSeq(4); navWindow({events:[]}); api=navReadApi")
    assert await evaluate(instance, "navChat.navigationSeq===4 && !navChat.detached")

    await run("window.navWorkspace=state.views['s:0:1']; navWorkspace.select(1); window.navTask=navWorkspace.tasks()[0].id; navWorkspace.openTask(navTask)")
    await travel(-1, "navWorkspace.selected===1")
    await travel(1, "navWorkspace.selected===navTask")
    count = await evaluate(instance, "history.length")
    await run("navWorkspace.select(navTask); renderSidebar(); navWorkspace.refreshTasks()")
    assert await evaluate(instance, "history.length") == count
    await run("navWorkspace.openTaskOverview()")
    await travel(-1, "!document.querySelector('.task-overview-modal')")
    await travel(1, "!!document.querySelector('.task-overview-modal')")
    await run("document.querySelector('#to-close').click()")

    await run("modalNewSession()")
    await until(instance, "!!document.querySelector('#ns-name')")
    await run("document.querySelector('#ns-name').value='Unsaved history test'; window.navConfirm=null; modalConfirm('Delete?','History must never submit this',{destructive:true}).then(value=>navConfirm=value)")
    await travel(-1, "navConfirm===false && modalStack.length===1")
    assert await evaluate(instance, "document.querySelector('#ns-name').value==='Unsaved history test'")
    await travel(-1, "modalStack.length===0")
    await travel(1, "!!document.querySelector('#ns-name')")
    assert await evaluate(instance, "!document.querySelector('#mc-yes') && document.activeElement.closest('.modal')!==null")
    await run("document.querySelector('#ns-name').value='Header draft'; window.navConfirm=null; modalConfirm('Delete?','Header close must cancel',{destructive:true}).then(value=>navConfirm=value)")
    await run("modalStack[modalStack.length-1].m.querySelector('.modal-close').click()")
    await until(instance, "navConfirm===false && modalStack.length===1")
    assert await evaluate(instance, "document.querySelector('#ns-name').value==='Header draft'")
    await run("document.querySelector('.modal-close').click()")
    await until(instance, "modalStack.length===0")
    await travel(1, "!!document.querySelector('#ns-name')")
    assert await evaluate(instance, "document.querySelector('#ns-name').value==='' && !document.querySelector('#mc-yes')")
    await run("document.querySelector('#ns-cancel').click(); openSettingsTab()")
    await travel(-1, "state.active==='s:0:1' && !modalStack.length")
    await run("openHostPanel()")
    await run("window.hostSectionHistory=JSON.stringify(history.state); document.querySelector('#host-section-cpu .disclosure-toggle').click()")
    assert await evaluate(instance, "JSON.stringify(history.state)===hostSectionHistory"), "Host disclosures add no history stop"
    await travel(-1, "!hostPanel.open")
    await travel(1, "hostPanel.open")
    # Forward is a new opening: the toggle is forgotten and CPU starts shut,
    # opening by itself only once read at 90% or more
    assert await evaluate(instance, """(() => {
        const button=document.querySelector('#host-section-cpu .disclosure-toggle');
        const series=hostSeries(0);
        const hot=hostPanel.seen.has('nodes') && series.length && series[series.length-1][1]>=90;
        return button.getAttribute('aria-expanded')===(hot ? 'true' : 'false');
    })()""")
    await run("delete window.hostSectionHistory")
    await run("closeHostPanel()")
    await run("openNoticesPanel()")
    await travel(-1, "!noticesPanel.open")
    await travel(1, "noticesPanel.open")
    assert await evaluate(instance, "document.getElementById('btn-notices').getAttribute('aria-expanded')==='true'")
    await run("document.querySelector('#foot-notices .notices-close').click()")
    assert await evaluate(instance, "!noticesPanel.open && document.activeElement.id==='btn-notices'")
    await travel(1, "noticesPanel.open")
    await travel(-1, "!noticesPanel.open")

    await instance.call("Emulation.setDeviceMetricsOverride", {
        "width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True},
        session=instance.page_session)
    await run("document.querySelector('.burger').click()")
    await travel(-1, "!document.querySelector('#app').classList.contains('side-open')")
    await travel(1, "document.querySelector('#app').classList.contains('side-open')")
    await run("document.querySelector('#btn-settings').click()")
    await travel(-1, "state.active==='s:0:1' && !document.querySelector('#app').classList.contains('side-open')")

    # Closing an identified viewer is a command. Traversal cannot reopen it or
    # issue its DELETE again. A stub view avoids touching any actual backend.
    # A notice reporting itself to the history is not a command, so it is
    # left out of the count.
    await run("""window.navApi=api; window.navWrites=[];
        api=(bid,path,opts={})=>{ if(opts.method && opts.method!=='GET' && path!=='notices') navWrites.push([path,opts.method]); return navApi(bid,path,opts); };
        state.views['v:0:HST1']={root:el('div','view'),onShow(){},destroy(){this.root.remove()}};
        openVncTab(0,'HST1')""")
    await travel(-1, "state.active==='s:0:1'")
    assert await evaluate(instance, "navWrites.length===0 && !!state.tabs.find(t=>t.id==='v:0:HST1')")
    await travel(1, "state.active==='v:0:HST1'")
    await run("closeTab('v:0:HST1')")
    writes = await evaluate(instance, "navWrites.length")
    assert writes == 1
    previous_index = await evaluate(instance, "history.state.index")
    await travel(-1, "history.state.index===%d" % (previous_index - 1))
    assert await evaluate(instance, "navWrites.length===1 && !state.tabs.find(t=>t.id==='v:0:HST1')")
    await run("api=navApi; openSessionTab(0,1,findSessionMeta(0,1)); state.views['s:0:1'].openTask(navTask)")
    await instance.call("Page.reload", session=instance.page_session)
    await until(instance, "typeof navigation!=='undefined' && !!navigation.current && state.active==='s:0:1' && state.views['s:0:1'].selected!==1")
    assert await evaluate(instance, "modalStack.length===0 && !hostPanel.open && !noticesPanel.open && !document.querySelector('#app').classList.contains('side-open')")
    await run("openSettingsTab()")
    await travel(-1, "state.active==='s:0:1'")
    await travel(1, "state.active==='settings'")

    # A reference resolving after the reader moves elsewhere must stay behind.
    await run("""window.navLinkApi=api; window.navCatalog=null;
        api=(bid,path,opts)=>path==='session-links/catalog' ?
          new Promise(resolve=>navCatalog=resolve) : navLinkApi(bid,path,opts);
        window.navLinkDone=openSessionReference('delayed/1',4)""")
    await run("openSearchTab(); navCatalog({sessions:[{ref:'delayed/1',bid:0,id:1}]}); api=navLinkApi")
    await evaluate(instance, "navLinkDone")
    assert await evaluate(instance, "state.active==='search'")
    await run("openSettingsTab()")

    # Existing cross-session citation URLs still bootstrap and enter history.
    ref = db.node_uuid() + "/1"
    await instance.call("Page.navigate", {"url": url + "#session=" + ref + "&seq=4"}, session=instance.page_session)
    await until(instance, "state.active==='s:0:1' && state.views['s:0:1'].navigationSeq===4")
    await travel(-1, "state.active==='settings'")
    await travel(1, "state.active==='s:0:1' && state.views['s:0:1'].navigationSeq===4")
    await run("location.hash=''")
    await until(instance, "state.active===null && !document.querySelector('#empty-hint').classList.contains('hidden')")
    assert await evaluate(instance, "state.tabs.length>0 && document.querySelector('#empty-hint').textContent.includes('Choose a tab')")
    await travel(-1, "state.active==='s:0:1'")
    await instance.call("Page.navigate", {"url": url + "?history-bootstrap=1#session=" + ref + "&seq=4"}, session=instance.page_session)
    await until(instance, "typeof navigation!=='undefined' && !!navigation.current && state.active==='s:0:1' && state.views['s:0:1'].navigationSeq===4")
    assert await evaluate(instance, "JSON.stringify(history.state).indexOf('history-draft')===-1")
    await run("""for (const tab of [...state.tabs]) if(['search','settings'].includes(tab.id) || tab.id==='s:0:2') closeTab(tab.id);
        activateTab('s:0:1'); state.views['s:0:1'].select(1);
        window.demoView=state.views['s:0:1'].activeView(); demoView.returnToTail(false)""")
    await until(instance, "demoView.draftReady && !demoView._returning")
    print("PASS: browser Back/Forward across tabs, search queries/results and live filters, tasks, nested dialogs, Host activity, Notifications and phone drawer; Settings backends/drafts/scroll, reload/citation routes, stale async results, and no replay of viewer close commands", flush=True)


async def backup_schedule_checks(instance, app, capture=False):
    """Actual settings routes and inputs, bounded history, links and navigation."""
    from puppy import backup_schedule
    folder = ROOT / "saved-backups"
    folder.mkdir(exist_ok=True)
    value = backup_schedule._new_state()
    value["settings"]["directory"] = str(folder)
    for number in range(1, 21):
        identity = "{:032x}".format(number)
        at = time.time() - (21 - number) * 3600
        value["history"].append({"id": identity, "at": at, "source": "scheduled",
                                 "tone": "ok", "message": "Backup saved"})
        if number >= 19:
            path = folder / ("puppy-backup-" + identity + ".tar.gz")
            path.write_bytes(b"demo-download")
            info = path.stat()
            value["files"].append({"id": identity, "at": at, "directory": str(folder),
                "filename": path.name, "size": info.st_size, "device": info.st_dev,
                "inode": info.st_ino, "protection": "none"})
    backup_schedule._save(value)

    async def click(selector):
        point = await evaluate(instance, """(() => { const n=document.querySelector(%s);
            n.scrollIntoView({block:'center'}); const r=n.getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2}; })()""" % json.dumps(selector))
        for kind in ("mousePressed", "mouseReleased"):
            await instance.call("Input.dispatchMouseEvent", {
                "type": kind, **point, "button": "left", "clickCount": 1}, session=instance.page_session)

    try:
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
        await evaluate(instance, "closeTab('settings'); openSettingsTab(); true")
        await until(instance, "!!document.querySelector('#backup-run') && !document.querySelector('#backup-run').disabled")
        await evaluate(instance, "window.backupView=state.views.settings; true")
        # Genuine input and Save: the route receives the displayed daily time,
        # retention count, path and switch, with no implied Run now.
        await click("#backup-at")
        await evaluate(instance, "document.querySelector('#backup-at').select(); true")
        await instance.call("Input.insertText", {"text": "04:15"}, session=instance.page_session)
        await click("#backup-keep")
        await evaluate(instance, "document.querySelector('#backup-keep').select(); true")
        await instance.call("Input.insertText", {"text": "3"}, session=instance.page_session)
        assert await evaluate(instance, "document.querySelector('#backup-limit').value") == "512"
        await click("#backup-limit")
        await evaluate(instance, "document.querySelector('#backup-limit').select(); true")
        await instance.call("Input.insertText", {"text": "1024"}, session=instance.page_session)
        await click("#backup-enabled + .be-auto-track")
        assert await evaluate(instance, "document.querySelector('#backup-run').disabled")
        await click("#backup-save")
        await until(instance, "document.querySelector('#backup-save').disabled && !document.querySelector('#backup-run').disabled")
        assert backup_schedule._load()["settings"] == {
            "enabled": True, "at": "04:15", "directory": str(folder), "keep": 3}
        assert db.meta_get(backup_schedule.LIMIT_KEY) == {"format": 1, "archive_mib": 1024}, \
            "the archive limit saved beside the schedule, in its own record"
        assert await evaluate(instance, "document.querySelector('#backup-limit').value") == "1024"
        assert backup_schedule._load()["pending"] is None
        # Following history never repeats an action and preserves a form draft.
        await evaluate(instance, """document.querySelector('#backup-at').value='05:20';
            document.querySelector('.snapshot-card form').dispatchEvent(new Event('input',{bubbles:true}));
            navigationRemember(); openSearchTab(); true""")
        await until(instance, "!navigation.pending && !navigation.scheduled")
        await evaluate(instance, "history.back(); true")
        await until(instance, "state.active==='settings' && !navigation.pending && !navigation.scheduled")
        assert await evaluate(instance, "document.querySelector('#backup-at').value==='05:20'")
        await evaluate(instance, """document.querySelector('#backup-at').value='04:15';
            document.querySelector('.snapshot-card form').dispatchEvent(new Event('input',{bubbles:true})); true""")
        # Refresh keeps the identical history nodes/focus/scroll in place.
        await evaluate(instance, """window.backupLink=document.querySelector('.backup-download');
            backupLink.focus(); document.querySelector('#backup-history').scrollTop=100;
            backupView.backupRefresh()""")
        assert await evaluate(instance, "backupLink===document.querySelector('.backup-download') && document.activeElement===backupLink && document.querySelector('#backup-history').scrollTop===100")
        assert await evaluate(instance, "fetch(backupLink.href).then(r=>r.text())") == "demo-download"
        await evaluate(instance, "document.querySelector('#backup-history').scrollTop=0; true")
        for width, height, name in [(1440, 900, "desktop"), (390, 844, "phone")]:
            await instance.call("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1,
                "mobile": width == 390}, session=instance.page_session)
            for theme in ("dark", "light"):
                await evaluate(instance, "applyTheme(%s); document.querySelector('.snapshot-card').scrollIntoView({block:'start'}); true" % json.dumps(theme))
                await evaluate(instance, "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                result = await evaluate(instance, """(() => {
                    const card=document.querySelector('.snapshot-card'), r=card.getBoundingClientRect();
                    const field=card.querySelector('#backup-directory'), history=card.querySelector('#backup-history');
                    return {fits:r.left>=0 && r.right<=innerWidth && card.scrollWidth<=card.clientWidth,
                        controls:[...card.querySelectorAll('input:not(.hidden),button,a')].filter(n=>getComputedStyle(n).display!=='none')
                            .every(n=>{const b=n.getBoundingClientRect();return b.left>=r.left && b.right<=r.right}),
                        scrolls:history.scrollHeight>history.clientHeight,
                        pathFont:getComputedStyle(field).fontFamily,
                        mono:getComputedStyle(card).getPropertyValue('--mono').trim(),
                        good:getComputedStyle(history.querySelector('.state-word.ok')).color,
                        expected:getComputedStyle(card).getPropertyValue('--ok').trim()}; })()""")
                assert result["fits"] and result["controls"] and result["scrolls"], (name, theme, result)
                assert "mono" in result["pathFont"].lower(), result
                # Shared token owns the status colour in both themes.
                assert await evaluate(instance, """(() => {const n=document.createElement('span');
                    n.style.color='var(--ok)'; document.body.append(n); const color=getComputedStyle(n).color;
                    n.remove();return color===getComputedStyle(document.querySelector('#backup-history .ok')).color;})()""")
                if capture:
                    shot = await instance.call("Page.captureScreenshot", {"format": "png"}, session=instance.page_session)
                    (BASE / "data" / ("backup-card-" + name + "-" + theme + ".png")).write_bytes(base64.b64decode(shot["data"]))
        await click("#backup-run")
        await until(instance, "document.querySelector('#backup-run').disabled")
        assert backup_schedule._load()["pending"]["source"] == "manual"
        await app["puppy_backups"].tick()  # fixture tasks are busy: wait, never interrupt
        await evaluate(instance, "backupView.backupRefresh()")
        await until(instance, "document.querySelector('#backup-status').textContent.includes('Waiting for idle time')")
        # A later error uses the same row and colour, beside previous downloads.
        current = backup_schedule._load()
        pending = current["pending"]
        current["pending"] = None
        current["history"] = current["history"][1:] + [{"id": pending["id"], "at": time.time(),
            "source": "manual", "tone": "bad", "message": "Could not save backup · directory unavailable"}]
        backup_schedule._save(current)
        await evaluate(instance, "backupView.backupRefresh()")
        await until(instance, "!!document.querySelector('#backup-history .bad') && document.querySelectorAll('.backup-download').length===2")
    finally:
        await evaluate(instance, "closeTab('settings'); closeTab('search'); activateTab('s:0:1'); applyTheme('dark'); delete window.backupView; delete window.backupLink; true")
        db.execute("DELETE FROM meta WHERE key=?", (backup_schedule.META_KEY,))
        db.execute("DELETE FROM meta WHERE key=?", (backup_schedule.LIMIT_KEY,))
        await instance.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=instance.page_session)
    print("PASS: Backup & restore card, real save and Run now routes, Back preserves edits, stable downloadable history and shared styles on desktop/phone in both themes", flush=True)


async def main(args):
    instances = []
    server = None
    try:
        with patch.object(webui, "_engines_payload", engines), patch.object(webui, "_node_user", return_value="mira"), \
                patch.object(session_git, "inspect", demo_git), patch.object(session_git, "_log_page", demo_log):
            app, sid = await fixture()
            server = web.AppRunner(app)
            await server.setup()
            site = web.TCPSite(server, "127.0.0.1", 0)
            await site.start()
            url = "http://127.0.0.1:{}/".format(site._server.sockets[0].getsockname()[1])
            print("Demo: " + url, flush=True)
            if args.serve:
                if args.tool_clock_only:
                    seed_tool_clocks()
                if args.schedules_only:
                    seed_schedules()
                await asyncio.Event().wait()
                return
            config.set_value("browser.enabled", True)
            # Sweep the registry before launching the two standalone viewer
            # profiles; they deliberately have no persistent catalog entries.
            browser.manager()
            instances = [browser.Manager("TSTA"), browser.Manager("TSTB")]
            for instance in instances:
                await open_console(instance, url, sid)
            if args.lazy_assets_only:
                await lazy_assets_checks(instances[0], sid)
                await terminal_io_checks(instances[0])
                return
            if args.navigation_only:
                await navigation_checks(instances[0], url, sid, args.screenshots)
                await loop_checks(instances[0], args.screenshots)
                return
            if args.loop_only:
                await loop_checks(instances[0], args.screenshots)
                if args.screenshots:
                    await screenshots(instances[0])
                return
            if args.model_substitute_only:
                await model_substitute_checks(instances[0], args.screenshots)
                return
            if args.result_stamp_only:
                await result_stamp_checks(instances[0], args.screenshots)
                return
            if args.context_window_only:
                await context_window_checks(instances[0])
                return
            if args.engine_stars_only:
                await engine_star_checks(instances[0], bool(os.environ.get("STAR_SHOT")))
                return
            if args.popout_only:
                await popout_checks(instances[0], sid, args.screenshots)
                return
            if args.running_only:
                await running_list_checks(instances[0], sid, args.screenshots or bool(os.environ.get("RUNNING_SHOT")))
                return
            if args.session_mention_only:
                await session_mention_checks(instances[0])
                return
            if args.background_tasks_only:
                await background_count_checks(*instances, runner.hub(sid))
                await background_task_checks(instances[0])
                await background_task_list_checks(instances[0])
                return
            if args.host_panel_only:
                await host_panel_checks(instances[0], args.screenshots)
                return
            if args.browser_drag_only:
                await browser_drag_checks(instances[0])
                return
            if args.browser_webgl_only:
                await browser_webgl_checks(instances[0])
                return
            if args.backend_columns_only:
                await backend_columns_checks(instances[0])
                return
            if args.agent_notes_only:
                await agent_notes_checks(instances[0], app)
                return
            if args.notices_only:
                await notices_panel_checks(instances[0], args.screenshots)
                await notice_wrapping_checks(instances[0], args.screenshots)
                await toast_dismiss_checks(instances[0], args.screenshots)
                return
            if args.chat_filter_only:
                await chat_filter_checks(*instances, args.screenshots)
                return
            if args.show_focus_only:
                await show_focus_checks(instances[0])
                return
            if args.queue_drag_only:
                await queue_drag_checks(*instances, runner.hub(sid))
                return
            if args.side_search_only:
                await side_search_checks(instances[0])
                return
            if args.search_sessions_only:
                await search_sessions_checks(instances[0])
                return
            if args.rdp_only:
                await rdp_checks(instances[0])
                return
            if args.folder_pause_only:
                await folder_pause_checks(instances[0], sid)
                return
            if args.git_only:
                await git_mark_checks(*instances)
                await git_sheet_checks(instances[0])
                return
            if args.avif_only:
                await avif_attachment_checks(instances[0])
                return
            if args.upload_progress_only:
                await upload_progress_checks(instances[0])
                return
            if args.composer_resize_only:
                await composer_resize_checks(instances[0])
                return
            if args.thinking_only:
                await thinking_disclosure_checks(instances[0])
                return
            if args.tool_clock_only:
                await tool_clock_checks(instances[0], args.screenshots)
                return
            if args.task_refresh_only:
                await task_refresh_checks(instances[0])
                return
            if args.task_tools_only:
                await task_tools_checks(instances[0], args.screenshots)
                return
            if args.task_from_commit_only:
                await task_from_commit_checks(instances[0], args.screenshots)
                return
            if args.task_tab_spacing_only:
                await task_tab_spacing_checks(instances[0], explore=True)
                return
            if args.token_usage_only:
                await token_usage_checks(instances[0], args.screenshots)
                return
            if args.question_scroll_only:
                await question_scroll_checks(instances[0], args.screenshots)
                return
            if args.side_question_only:
                await side_question_wrap_checks(instances[0], args.screenshots)
                await side_question_state_checks(instances[0], args.screenshots)
                return
            if args.prompt_gutter_only:
                await prompt_gutter_checks(instances[0])
                return
            if args.session_request_only:
                await session_request_checks(instances[0])
                return
            if args.schedules_only:
                await schedules_checks(instances[0])
                return
            if args.shared_files_only:
                await shared_file_checks(instances[0])
                await shared_files_sheet_checks(instances[0])
                return
            if args.previews_only:
                await preview_checks(instances[0], sid)
                return
            if args.operations_only:
                await operation_progress_checks(instances[0])
                await operation_cancellation_checks(instances[0])
                return
            if args.image_original_only:
                await image_original_checks(instances[0], sid)
                return
            if args.image_viewer_only:
                await image_viewer_checks(instances[0], args.screenshots)
                await image_mark_checks(instances[0])
                await image_original_checks(instances[0], sid)
                await tool_image_checks(instances[0])
                return
            await directory_checks(instances[0], app)
            if args.directories_only:
                if args.screenshots:
                    await screenshots(instances[0])
                return
            await backup_schedule_checks(instances[0], app, args.screenshots)
            if args.backup_schedule_only:
                return
            await lazy_assets_checks(instances[0], sid)
            await sidebar_width_checks(instances[0], args.screenshots)
            if args.sidebar_width_only:
                return
            await session_activity_checks(*instances)
            await tool_clock_checks(instances[0], args.screenshots)
            await quota_checks(instances[0])
            await engine_activity_checks(instances[0])
            await model_alias_checks(instances[0])
            await context_window_checks(instances[0])
            await engine_star_checks(instances[0])
            await model_substitute_checks(instances[0], args.screenshots)
            await result_stamp_checks(instances[0], args.screenshots)
            await background_task_list_checks(instances[0])
            await chat_filter_checks(*instances, args.screenshots)
            await show_focus_checks(instances[0])
            await thinking_disclosure_checks(instances[0])
            await loop_checks(instances[0], args.screenshots)
            await image_viewer_checks(instances[0], args.screenshots)
            await image_mark_checks(instances[0])
            await image_original_checks(instances[0], sid)
            await tool_image_checks(instances[0])
            await shared_file_checks(instances[0])
            await shared_files_sheet_checks(instances[0])
            await preview_checks(instances[0], sid)
            await avif_attachment_checks(instances[0])
            await upload_progress_checks(instances[0])
            await composer_resize_checks(instances[0])
            await task_tools_checks(instances[0])
            await task_from_commit_checks(instances[0])
            await task_tab_spacing_checks(instances[0])
            await checks(*instances, runner.hub(sid), args.screenshots)
            await browser_cursor_checks(instances[0])
            await browser_drag_checks(instances[0])
            await backend_columns_checks(instances[0])
            await agent_notes_checks(instances[0], app)
            await terminal_io_checks(instances[0])
            await engine_terminal_checks(instances[0], sid)
            await popout_checks(instances[0], sid)
            await running_list_checks(instances[0], sid)
            await schedules_checks(instances[0])
            await navigation_checks(instances[0], url, sid, args.screenshots)
            if args.screenshots:
                await screenshots(instances[0])
    finally:
        for instance in instances:
            await instance.stop("test finished")
        await browser.shutdown()
        await terminal.shutdown()
        if server:
            await server.cleanup()
        shutil.rmtree(ROOT)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--navigation-only", action="store_true")
    parser.add_argument("--model-substitute-only", action="store_true")
    parser.add_argument("--result-stamp-only", action="store_true")
    parser.add_argument("--context-window-only", action="store_true")
    parser.add_argument("--engine-stars-only", action="store_true")
    parser.add_argument("--notices-only", action="store_true")
    parser.add_argument("--host-panel-only", action="store_true")
    parser.add_argument("--browser-drag-only", action="store_true")
    parser.add_argument("--browser-webgl-only", action="store_true")
    parser.add_argument("--backend-columns-only", action="store_true")
    parser.add_argument("--agent-notes-only", action="store_true")
    parser.add_argument("--queue-drag-only", action="store_true")
    parser.add_argument("--side-search-only", action="store_true")
    parser.add_argument("--search-sessions-only", action="store_true")
    parser.add_argument("--rdp-only", action="store_true")
    parser.add_argument("--folder-pause-only", action="store_true")
    parser.add_argument("--git-only", action="store_true")
    parser.add_argument("--avif-only", action="store_true")
    parser.add_argument("--composer-resize-only", action="store_true")
    parser.add_argument("--upload-progress-only", action="store_true")
    parser.add_argument("--popout-only", action="store_true")
    parser.add_argument("--running-only", action="store_true")
    parser.add_argument("--background-tasks-only", action="store_true")
    parser.add_argument("--session-mention-only", action="store_true")
    parser.add_argument("--chat-filter-only", action="store_true")
    parser.add_argument("--show-focus-only", action="store_true")
    parser.add_argument("--thinking-only", action="store_true")
    parser.add_argument("--loop-only", action="store_true")
    parser.add_argument("--tool-clock-only", action="store_true")
    parser.add_argument("--task-refresh-only", action="store_true")
    parser.add_argument("--task-tools-only", action="store_true")
    parser.add_argument("--task-from-commit-only", action="store_true")
    parser.add_argument("--task-tab-spacing-only", action="store_true")
    parser.add_argument("--token-usage-only", action="store_true")
    parser.add_argument("--question-scroll-only", action="store_true")
    parser.add_argument("--side-question-only", action="store_true")
    parser.add_argument("--image-viewer-only", action="store_true")
    parser.add_argument("--image-original-only", action="store_true")
    parser.add_argument("--shared-files-only", action="store_true")
    parser.add_argument("--previews-only", action="store_true")
    parser.add_argument("--operations-only", action="store_true")
    parser.add_argument("--session-request-only", action="store_true")
    parser.add_argument("--schedules-only", action="store_true")
    parser.add_argument("--prompt-gutter-only", action="store_true")
    parser.add_argument("--sidebar-width-only", action="store_true")
    parser.add_argument("--backup-schedule-only", action="store_true")
    parser.add_argument("--lazy-assets-only", action="store_true")
    parser.add_argument("--directories-only", action="store_true")
    asyncio.run(main(parser.parse_args()))
