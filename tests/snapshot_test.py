#!/usr/bin/env python3
"""No-quota round-trip and adversarial tests for Puppy state snapshots."""
from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import socket
import sqlite3
import sys
import tarfile
import time
from unittest.mock import patch

import aiohttp
from aiohttp import web

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from tests.scratch import private_root  # noqa: E402

TEST_ROOT = private_root("snapshot-")
os.environ["PUPPY_DATA"] = str(TEST_ROOT / "data")

from puppy import (agent_notes, auth, backup_schedule, browser, cli_releases, config, db, listener_handoff, notices, notify,
                   previews, schedules, spelling, system_prompts,
                   runner as session_runner, snapshots, terminal, timeouts, token_usage, uploads,
                   web_tls, workspace_sync,
                   workspaces)  # noqa: E402
from puppy.web import build_app  # noqa: E402
from tests.session_state import completed_records

RELEASE_OBSERVATION_KEY = cli_releases.OBSERVATION_PREFIX + "codex"
RELEASE_OBSERVATION = {
    "source": "npm:@openai/codex",
    "version": "9.8.7",
    "first_seen_at": 1700000000.0,
}


def expect_snapshot_error(call, contains: str) -> None:
    try:
        call()
    except snapshots.SnapshotError as exc:
        assert contains.lower() in str(exc).lower(), str(exc)
    else:
        raise AssertionError("invalid snapshot was accepted")


def malicious_archive(path: Path, member: tarfile.TarInfo, payload: bytes = b"") -> None:
    with tarfile.open(str(path), "w:gz") as archive:
        root = tarfile.TarInfo(snapshots.ARCHIVE_ROOT)
        root.type = tarfile.DIRTYPE
        root.mode = 0o700
        archive.addfile(root)
        archive.addfile(member, io.BytesIO(payload) if member.isreg() else None)


async def exercise_http(archive_ui: dict, session_id: int, project: Path) -> None:
    token = config.get("auth.api_token")
    app = build_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    url = "http://127.0.0.1:{}".format(port)
    headers = {"X-Puppy-Token": token}
    try:
        async with aiohttp.ClientSession() as http:
            async with http.get(url + "/api/snapshot/storage", allow_redirects=False) as response:
                assert response.status in (401, 302), response.status
            busy_hub = session_runner.hub(session_id)
            busy_hub.queue.append("wait until after the backup")
            async with http.get(url + "/api/snapshot/storage", headers=headers) as response:
                usage = await response.json()
                assert response.status == 200, usage
                assert usage["bytes"] > 0, usage
                assert response.headers["Cache-Control"] == "no-store"
            async with http.post(url + "/api/snapshot/export", headers=headers,
                                 json={"ui": archive_ui}) as response:
                blocked = await response.json()
                assert response.status == 409, blocked
                assert "queued" in blocked["error"]
            busy_hub.clear_queue()

            uploads._active_uploads = 1
            try:
                async with http.post(url + "/api/snapshot/export", headers=headers,
                                     json={"ui": archive_ui}) as response:
                    blocked = await response.json()
                    assert response.status == 409, blocked
                    assert "file upload" in blocked["error"]
            finally:
                uploads._active_uploads = 0

            archived_stream = notify.completion_events(0)["stream_id"]
            cursor_bid = int(db.query_one("SELECT id FROM backends")["id"])
            cursor_key = "notify_completion_cursor.{}".format(cursor_bid)
            db.meta_set(cursor_key, {
                "version": 1, "stream_id": "f" * 32, "cursor": 4})
            async with http.post(url + "/api/snapshot/export", headers=headers,
                                 json={"ui": archive_ui}) as response:
                prepared = await response.json()
                assert response.status == 200, prepared
                assert prepared["sessions"] == 3
            async with http.get(url + prepared["download"], headers=headers) as response:
                payload = await response.read()
                assert response.status == 200
                assert response.headers["Content-Type"].startswith("application/gzip")
                assert "attachment" in response.headers["Content-Disposition"]
            async with http.get(url + prepared["download"], headers=headers) as response:
                assert response.status == 404

            busy_hub.queue.append("wait until after the restore")
            async with http.post(url + "/api/snapshot/import", headers={
                    **headers, "Content-Type": "application/gzip"}, data=payload) as response:
                blocked = await response.json()
                assert response.status == 409, blocked
                assert "queued" in blocked["error"]
            busy_hub.clear_queue()

            config.set_value("instance_name", "changed-over-http")
            config.set_value("engines.usage_refresh_minutes", 60)
            config.set_engine_defaults("codex", {"permission_mode": "", "model": "", "effort": ""})
            config.set_timers({"remote_session_seconds": 30})
            config.set_timeouts(config.TIMEOUT_DEFAULTS)
            config.set_value("uploads.max_file_size_mb", 2)
            db.meta_set(RELEASE_OBSERVATION_KEY, {
                "source": "npm:@openai/codex", "version": "changed",
                "first_seen_at": time.time(),
            })
            app["puppy_bind_verifications"]["stale-before-restore"] = {
                "timer": None, "server": None,
            }
            # Ended PTYs do not block a restore, but their memory-only replay
            # and old database session binding must not cross that boundary.
            stale_terminal = await terminal.manager().create(
                command="/bin/true", cwd=str(project), owner_session=session_id)
            for _ in range(100):
                if not stale_terminal.running:
                    break
                await asyncio.sleep(0.02)
            assert not stale_terminal.running
            assert terminal.manager().instance_payloads()
            async with http.post(url + "/api/snapshot/import", headers={
                    **headers, "Content-Type": "application/gzip"}, data=payload) as response:
                restored = await response.json()
                assert response.status == 200, restored
            assert app["puppy_bind_verifications"] == {}
            assert terminal.manager().instance_payloads() == []
            assert restored["ui"] == archive_ui
            assert restored["sessions"] == 3
            assert config.get("instance_name") == "saved-instance"
            assert config.get("sessions.default_cwd") == str(project)
            assert config.get("engines.usage_refresh_minutes") == 30
            assert config.get("engines.defaults.codex") == {
                "permission_mode": "read-only", "model": "saved/model", "effort": "high"}
            assert config.get("timers.remote_session_seconds") == 17
            assert config.timeout_values() == {
                "turn_seconds": 0, "spawn_runtime_seconds": 14400,
                "spawn_idle_seconds": 0, "terminal_idle_seconds": 1800,
                "browser_idle_seconds": 0, "vnc_idle_seconds": 1200,
            }
            assert config.get("engines.opencode") is None
            assert config.get("uploads.max_file_size_mb") == 19
            assert notify.completion_events(0)["stream_id"] != archived_stream
            assert db.meta_get(cursor_key) is None

            # Restore closes pre-restore viewers. A newly attached state
            # consumer must nevertheless receive snapshots from the replaced
            # database, even if it does not bootstrap through /api/state.
            updates = await http.ws_connect(url + "/api/ws/updates", headers=headers)
            ready = await updates.receive_json(timeout=3)
            assert ready["type"] == "updates_ready" and ready["stream_version"] == 1
            wanted = {"sessions", "node", "backends", "workspace_links", "notify",
                      "notices", "spelling", "agent_notes"}
            streamed = {}
            deadline = time.monotonic() + 6
            while wanted - set(streamed) and time.monotonic() < deadline:
                message = await updates.receive_json(timeout=6)
                if message.get("type") in wanted:
                    streamed[message["type"]] = message
            await updates.close()
            assert set(streamed) == wanted, streamed.keys()
            assert streamed["node"]["name"] == "saved-instance"
            assert len(streamed["sessions"]["sessions"]) == 3
            assert len(streamed["backends"]["backends"]) == 1
            assert streamed["workspace_links"]["links"]
            assert streamed["notify"]["configured"] is True
            assert [item["text"] for item in streamed["notices"]["items"]] == \
                ["NAS: Could not save", "Session deleted"], \
                "the restored notification history is on the stream"
            assert streamed["spelling"]["words"] == ["eval", "zorbium"], \
                "the restored spelling dictionary is on the stream"
            assert streamed["agent_notes"]["limit_kb"] == 48, \
                "the restored agent notes limit is on the stream"
    finally:
        await runner.cleanup()


def working_copy(root: Path) -> None:
    """What agents leave in a task copy: a chroot the project ignores, with
    links out of it, ignored logs and notes, links of its own pointing
    anywhere, a socket, and a repository cloned into it."""
    (root / ".gitignore").write_text("cache/\n*.log\nAGENTS.md\n", encoding="utf-8")
    rootfs = root / "cache" / "kicad" / "rootfs"
    (rootfs / "var").mkdir(parents=True)
    (rootfs / "bin").mkdir()
    os.symlink("/run/lock", str(rootfs / "var" / "lock"))
    os.symlink("/", str(rootfs / "host"))
    for number in range(30):
        (rootfs / "bin" / "tool{}".format(number)).write_bytes(b"x" * 100)
    (root / "noise.log").write_text("ignored\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("ignored notes travel\n", encoding="utf-8")
    os.symlink("/etc/hosts", str(root / "absolute-link"))
    os.symlink("../../../outside", str(root / "escaping-link"))
    nested = root / "vendor" / "lib"
    nested.mkdir(parents=True)
    from puppy import session_tasks
    session_tasks._git(str(nested), "init", "--quiet")
    (nested / "lib.txt").write_text("cloned\n", encoding="utf-8")
    (nested / "build.log").write_text("its own ignored log goes with it\n", encoding="utf-8")
    here = os.getcwd()
    os.chdir(str(root))
    try:
        listener = socket.socket(socket.AF_UNIX)
        listener.bind("dev.sock")
        listener.close()
    finally:
        os.chdir(here)


def check_working_copy_archive(result: dict, scratch_id: int) -> None:
    prefix = "{}/scratch/{}/".format(snapshots.ARCHIVE_ROOT, scratch_id)
    with tarfile.open(result["path"], "r:gz") as archive:
        members = {member.name[len(prefix):]: member for member in archive.getmembers()
                   if member.name.startswith(prefix)}
    # the links a working copy holds go in as written
    assert members["absolute-link"].issym() and members["absolute-link"].linkname == "/etc/hosts"
    assert members["escaping-link"].linkname == "../../../outside"
    # what the project ignores stays out; its notes and a nested repository go in
    assert not any(name.startswith("cache") for name in members), sorted(members)
    assert "noise.log" not in members and "AGENTS.md" in members and ".gitignore" in members
    assert "vendor/lib/lib.txt" in members and "vendor/lib/build.log" in members
    assert "vendor/lib/.git/HEAD" in members and ".git/HEAD" in members
    assert "dev.sock" not in members
    ignored = [item for item in result["ignored"] if item["session"] == scratch_id]
    assert len(ignored) == 1 and set(ignored[0]["paths"]) == {"cache/", "noise.log"}, ignored
    assert ignored[0]["files"] == 33 and ignored[0]["bytes"] == 3008, ignored
    assert result["left_out"] == [{"session": scratch_id, "name": "scratch session",
                                   "path": "dev.sock", "reason": "a socket"}], result["left_out"]
    tone, notes = snapshots.outcome(result)
    assert tone == "warn" and len(notes) == 2, notes
    assert notes[0] == ("left out 33 files (2.9 KiB) Git ignores in 1 workspace copy "
                        "(scratch session: cache/, noise.log)"), notes[0]
    assert notes[1] == "1 item left out: scratch session: dev.sock (a socket)", notes[1]


def check_restored_working_copy(root: Path) -> None:
    assert os.readlink(str(root / "absolute-link")) == "/etc/hosts"
    assert os.readlink(str(root / "escaping-link")) == "../../../outside"
    assert not (root / "cache").exists() and not (root / "noise.log").exists()
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == "ignored notes travel\n"
    assert (root / "vendor" / "lib" / "lib.txt").read_text(encoding="utf-8") == "cloned\n"
    assert not (root / "dev.sock").exists()
    for name in ("absolute-link", "escaping-link", "AGENTS.md", ".gitignore"):
        (root / name).unlink()
    shutil.rmtree(str(root / "vendor"))


def scratch_copies() -> None:
    """One scratch workspace, staged on its own: the backup's room, the
    bound on one file, a repository Git cannot read, and a hostile archive
    placing a file beneath a working copy's link."""
    base = TEST_ROOT / "scratch-copies"
    shutil.rmtree(str(base), ignore_errors=True)
    source = base / "copy"
    source.mkdir(parents=True)
    for number in range(20):
        (source / "f{}.txt".format(number)).write_bytes(b"y" * 50)
    bounds = snapshots.limits(512)
    # a copy alone past the room left is left out whole and nothing is staged
    full = {"members": snapshots.MAX_MEMBERS - 8 - 5, "bytes": 0, "limits": bounds}
    report = snapshots._copy_scratch(source, base / "staged-full", "scratch/1", full)
    assert report == {"whole": "left out whole: past the 50,000 entries a backup holds"}, report
    assert not (base / "staged-full").exists() and full["members"] == snapshots.MAX_MEMBERS - 13
    tight = {"members": 0, "bytes": bounds["extracted"] - 100, "limits": bounds}
    report = snapshots._copy_scratch(source, base / "staged-bytes", "scratch/1", tight)
    assert report["whole"].startswith("left out whole: past the"), report
    # one file past the bound on a file is left out by name, the rest kept
    (source / "big.bin").write_bytes(b"z" * 300)
    small = {"members": 0, "bytes": 0, "limits": dict(bounds, member=200)}
    report = snapshots._copy_scratch(source, base / "staged-small", "scratch/1", small)
    assert report["left_out"] == [("big.bin", "larger than the 1 MiB a backup holds of one file")], report
    assert len(list((base / "staged-small").iterdir())) == 20 and small["members"] == 20
    # something mounted inside a copy is never entered, only named
    (source / "mnt").mkdir()
    (source / "mnt" / "remote.txt").write_text("on another drive\n", encoding="utf-8")
    from puppy import places
    mount_point = str(source / "mnt")
    with patch.object(places, "mounted", side_effect=lambda path: path == mount_point):
        mounted = {"members": 0, "bytes": 0, "limits": dict(bounds, member=200)}
        report = snapshots._copy_scratch(source, base / "staged-mounted", "scratch/1", mounted)
    assert ("mnt", "another filesystem is mounted there") in report["left_out"], report
    assert not (base / "staged-mounted" / "mnt").exists()
    shutil.rmtree(str(source / "mnt"))
    # a repository Git cannot read is taken whole
    (source / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
    plain = {"members": 0, "bytes": 0, "limits": bounds}
    report = snapshots._copy_scratch(source, base / "staged-plain", "scratch/1", plain)
    assert report == {"left_out": [], "ignored": None}, report
    assert (base / "staged-plain" / ".git").is_file() and (base / "staged-plain" / "big.bin").is_file()
    # the storage estimate counts what a backup takes
    assert snapshots._scratch_bytes(source, bounds) == 20 * 50 + 300 + len("gitdir: /nowhere\n")
    # links are content in a working copy only, and nothing lands beneath one
    snapshots._safe_link_target(PurePosixPath("scratch/4/var/lock"), "/run/lock")
    expect_snapshot_error(lambda: snapshots._safe_link_target(
        PurePosixPath("uploads/4/leak"), "/etc/passwd"), "unsafe symbolic link")
    expect_snapshot_error(lambda: snapshots._safe_link_target(
        PurePosixPath("scratch/4"), "/etc"), "root cannot be a symbolic link")
    hostile = base / "beneath-link.tar.gz"
    with tarfile.open(str(hostile), "w:gz") as archive:
        for name, kind in (("", tarfile.DIRTYPE), ("/scratch", tarfile.DIRTYPE),
                           ("/scratch/4", tarfile.DIRTYPE), ("/scratch/4/etc", tarfile.SYMTYPE),
                           ("/scratch/4/etc/cron.d", tarfile.REGTYPE)):
            item = tarfile.TarInfo(snapshots.ARCHIVE_ROOT + name)
            item.type = kind
            item.mode = 0o700
            if kind == tarfile.SYMTYPE:
                item.linkname = "/etc"
            payload = b"* * * * * root true\n" if kind == tarfile.REGTYPE else b""
            item.size = len(payload)
            archive.addfile(item, io.BytesIO(payload) if payload else None)
    expect_snapshot_error(lambda: snapshots.stage_import(str(hostile)), "beneath a symbolic link")
    shutil.rmtree(str(base), ignore_errors=True)
    print("scratch copies: room, per-file bound, unreadable repository, links and a hostile archive passed")


async def main() -> None:
    project = TEST_ROOT / "ordinary-project"
    project.mkdir()
    project_file = project / "outside.txt"
    project_file.write_text("before export", encoding="utf-8")
    direct_archive = None
    original_scratch = None
    try:
        config.load()
        db.connect()
        scratch_copies()
        auth.create_user("snapshot-user", "secret123")
        config.set_value("instance_name", "saved-instance")
        config.set_value("sessions.default_cwd", str(project))
        config.set_value("engines.usage_refresh_minutes", 30)
        for key in ("claude", "codex", "opencode"):
            config.set_engine_defaults(key, {
                "permission_mode": "read-only" if key == "codex" else "auto",
                "model": "saved/model", "effort": "high"})
        saved_engine_defaults = config.get("engines.defaults").copy()
        saved_timeouts = config.set_timeouts({
            "turn_seconds": 0, "spawn_runtime_seconds": 14400,
            "spawn_idle_seconds": 0, "terminal_idle_seconds": 1800,
            "browser_idle_seconds": 0, "vnc_idle_seconds": 1200,
        })
        # the background task limit is a meta record, carried by the database
        timeouts.update({"background_wait_seconds": 5400})
        config.set_timers({
            "cli_release_minutes": 240,
            "model_catalog_minutes": 7,
            "cli_status_minutes": 8,
            "git_check_minutes": 45,
            "remote_session_seconds": 17,
            "remote_engine_seconds": 75,
            "completion_sync_seconds": 3,
        })
        config.set_value("uploads.max_file_size_mb", 19)
        config.set_value("browser.enabled", True)
        config.set_value("browser.color_scheme", "light")
        config.set_value("browser.shared_storage", True)
        db.meta_set(browser.SOFTWARE_WEBGL_KEY, True)
        config.set_system_prompts(
            "Keep answers concise.\nPreserve operator terminology.",
            "Remember that this project is stored on another node.",
            "Use the shared browser before standalone automation.",
            "Use the shared terminal only when explicitly requested.",
            "Work remote screens only when asked to.",
            "Spawn delegate agents only on an explicit request.")
        config.set_value("engines.auto_upgrade",
                         {"enabled": True, "mode": "at", "at": "04:15"})
        config.set_value("notify.enabled", True)
        config.set_value("notify.backend", 1)
        config.set_value("notify.success_command", "printf done: %s {session}")
        config.set_value("notify.failure_command", "printf failed: %s {session}")
        config.set_titles({"enabled": True, "backend": 1, "engine": "claude",
                           "model": "haiku", "effort": "low",
                           "prompt": "Name this session: {message}"})
        backend_id = db.execute(
            "INSERT INTO backends(name,url,urls,token,protocol,capabilities,remote_version,role,"
            "tls_fingerprint,auto_upgrade,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("saved-backend", "https://backend.test:10888",
             '["https://backend.test:10888","https://backend-vpn.test:10888"]',
             "private-backend-token", 1, '["sessions"]', "1.2.3", "backend",
             "ab" * 32, 1, time.time()))
        db.meta_set("backend_last_known.{}".format(backend_id), {
            "version": 1,
            "node_uuid": "1" * 32,
            "usage_refresh": {"minutes": 30, "enabled": True},
            "uploads": {"enabled": True, "max_file_size_mb": 19,
                        "max_file_size_bytes": 19 * 1024 * 1024},
        })
        db.meta_set("backend_last_sessions.{}".format(backend_id), {
            "version": 1,
            "sessions": [{"id": 91, "name": "cached remote session",
                          "status": "idle", "active_since": None}],
        })
        # First-seen npm release ages are safety state: restoring a node must
        # retain the elapsed stabilization window rather than starting an
        # update immediately or silently resetting every version to minute zero.
        db.meta_set(RELEASE_OBSERVATION_KEY, RELEASE_OBSERVATION)

        directory_id = db.create_session(
            "directory session", "codex", str(project), "", "", "#4dd0c4",
            "workspace-write", workspace_kind="directory")
        # what the last turn requested; last_model separately carries any
        # provider reroute for transcript provenance
        db.touch_session(directory_id,
                         used_config='{"model": "gpt-5.6-sol", "effort": "max"}',
                         fast_mode=1, context_window=512345)
        scratch_path = workspaces.create_temporary()
        original_scratch = Path(scratch_path)
        scratch_id = db.create_session(
            "scratch session", "codex", scratch_path, "", "", "#9d7bff",
            "workspace-write", workspace_kind="temporary")
        nested = original_scratch / "nested"
        nested.mkdir()
        (nested / "file.txt").write_text("scratch contents", encoding="utf-8")
        os.symlink("nested/file.txt", str(original_scratch / "safe-link"))

        # Current storage includes managed data but never follows a workspace
        # link into a project, or sweeps unrelated private caches/exports.
        before_storage = snapshots.storage_usage()["bytes"]
        (nested / "storage-test").write_bytes(b"x" * 1234)
        assert snapshots.storage_usage()["bytes"] == before_storage + 1234
        (nested / "storage-test").unlink()
        excluded = Path(config.DATA_DIR) / "browser"
        excluded.mkdir(exist_ok=True)
        (excluded / "storage-test").write_bytes(b"x" * 4321)
        project_file.write_bytes(b"x" * 5678)
        assert snapshots.storage_usage()["bytes"] == before_storage
        escape = original_scratch / "external-storage-link"
        escape.symlink_to(project, target_is_directory=True)
        assert snapshots.storage_usage()["bytes"] == before_storage + escape.lstat().st_size
        escape.unlink()
        (excluded / "storage-test").unlink()
        project_file.write_text("before export", encoding="utf-8")

        mirror_uid = workspace_sync.new_mirror_uid()
        mirror_cwd = workspace_sync.allocate_mirror(mirror_uid, project.name)
        linked_id = db.create_session(
            "linked session", "codex", mirror_cwd, "", "", "#7aa2f7",
            "workspace-write", workspace_kind="directory",
            workspace=json.dumps({
                "uid": mirror_uid, "root": str(project), "node": "saved-backend",
                "label": "saved-backend:" + str(project),
            }, separators=(",", ":")))
        db.touch_session(linked_id, native_session_id="native-linked", ws_dirty=0)
        db.set_session_pinned(linked_id, True)
        db.set_session_pinned(directory_id, True)
        saved_session_order = [row["id"] for row in
                               db.list_sessions(include_archived=True)]
        assert saved_session_order == [linked_id, directory_id, scratch_id]
        db.bump_session_to_top(scratch_id)
        saved_recency = db.get_session(scratch_id)["order_at"]
        assert saved_recency > 0
        saved_completion = notify._record_completion(
            db.get_session(linked_id), "ok", 7)
        # The notification history is Puppy-owned durable state in the same
        # database, so it travels with the backup exactly as recorded.
        notices.record("Session deleted", "ok")
        notices.record("NAS: Could not save", "bad")
        notices.record("NAS: Could not save", "bad")
        saved_notices = notices.payload()["items"]
        assert [item["count"] for item in saved_notices] == [2, 1]
        # So is the spelling dictionary: the words added to it and the tally
        # behind the ones it is learning.
        spelling.add("zorbium")
        spelling.add("eval")
        spelling.sent(["frobz"])
        saved_spelling = json.loads(db.query_one(
            "SELECT value FROM meta WHERE key=?", (spelling.META_KEY,))["value"])
        agent_notes.set_limit(48)
        # A session's previews and the preview policy are records of the same
        # database: they come back as they were, tokens and all.
        previews.remember(linked_id, {"base": "temp", "root": "harbor-viewer", "entry": "",
                                      "real_root": "/tmp/harbor-viewer", "folder": True},
                          "Harbor viewer")
        saved_previews = previews.previews_of(linked_id)
        saved_policies = {"previews": "Saved preview policy", "sessions": "",
                          "engines": "Check first", "files": "Offer downloads"}
        system_prompts._set_meta_prompts(saved_policies)
        saved_backups = backup_schedule._new_state()
        saved_backups["settings"].update(enabled=True, at="04:15", keep=12)
        saved_backups["next_at"] = backup_schedule.next_occurrence("04:15", time.time())
        backup_schedule._save(saved_backups)
        assert saved_spelling["words"] == ["eval", "zorbium"] and \
            list(saved_spelling["tally"]) == ["frobz"]
        # And the token ledger: what every engine run used, one record a day,
        # outliving the sessions it counts.
        assert token_usage.store([
            ["turn:{}:7".format(linked_id), 1789992000.0, linked_id, "turn", "claude",
             "preview-standard", 12, 340, 5600, 78, 0],
            ["spawn:ab12cd34:1789995600", 1789995600.5, None, "title", "codex",
             "", 90, 12, 0, 0, 4]]) == 2

        def usage_records():
            return {row["key"]: row["value"] for row in db.query(
                "SELECT key,value FROM meta WHERE key GLOB ?", (token_usage.PREFIX + "*",))}
        saved_usage = usage_records()
        assert list(saved_usage) == ["token_usage.2026-09-21"], saved_usage
        # And what the weekly allowance read over the last days.
        quota_key = "quota_history.provider-x.week." + "a" * 64
        saved_quota = {"format": 1, "runs": [[1789992000, 1789995600, 12, 1790500000],
                                             [1789999200, 1789999200, 13, None]]}
        db.meta_set(quota_key, saved_quota)
        # And the schedules: their settings, run history and the mark one of
        # the run sessions carries.
        saved_schedule = schedules.normalize_settings({
            "name": "Log review", "prompt": "Check the logs", "enabled": True, "backend": 0,
            "engine": "claude", "model": "", "effort": "", "permission_mode": "default",
            "workspace_kind": "temporary", "cwd": "", "timing": {"kind": "daily", "times": ["06:00"]},
            "until": "", "max_runs": 0, "late": "run", "limit_minutes": 60, "notify": "agent",
            "alert_command": False, "keep": 10})
        saved_schedule.update(format=1, id="a1b2c3d4e5f6", created_at=time.time(),
                              updated_at=time.time(), next_at=time.time() + 600, pending_at=0.0,
                              scheduled_runs=1)
        saved_runs = {"format": 1, "next_run": 2, "runs": [{
            "n": 1, "trigger": "schedule", "due_at": 1.0, "started_at": 2.0, "finished_at": 3.0,
            "backend": 0, "session": scratch_id, "state": "ok", "reason": "", "answer": "All quiet",
            "flag": "", "notified": False, "kept": True}]}
        schedules._save(saved_schedule, saved_runs)
        schedules.mark_run(scratch_id, {"format": 1, "schedule": "a1b2c3d4e5f6",
                                        "name": "Log review", "run": 1})
        db.execute(
            "INSERT INTO workspace_links(uid,exec_backend,session_id,ws_backend,"
            "root,lease,state,generation,conflicts,resolutions,last_error,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (mirror_uid, 0, linked_id, backend_id, str(project), "old-lease",
             "ok", 4, "[]", "{}", "", time.time()))
        (Path(mirror_cwd) / "clean-cache.txt").write_text(
            "excluded mirror bytes", encoding="utf-8")
        keep_file = (Path(config.DATA_DIR) / "workspace" / "keeps" /
                     mirror_uid / "4" / "conflict.txt")
        keep_file.parent.mkdir(parents=True, mode=0o700)
        keep_file.write_text("preserved loser", encoding="utf-8")
        base_file = (Path(config.DATA_DIR) / "workspace" / "base" /
                     (mirror_uid + ".json.gz"))
        base_file.parent.mkdir(parents=True, mode=0o700)
        base_file.write_bytes(b"excluded base cache")

        upload = (Path(config.DATA_DIR) / "uploads" / str(directory_id) /
                  "1700000000000-abcdef0123" / "image.png")
        upload.parent.mkdir(parents=True)
        upload.write_bytes(b"saved-upload")
        # a marked copy's note names the picture it was drawn on, beside it
        uploads._write_original(directory_id, "1700000000001-abcdef0124", "1700000000000-abcdef0123")
        tls_dir = Path(config.DATA_DIR) / "tls"
        tls_dir.mkdir(mode=0o700)
        tls_key = tls_dir / "identity.key"
        tls_key.write_bytes(b"saved-private-tls-material")
        tls_key.chmod(0o600)
        web_tls.commit_change(web_tls.prepare_change(
            "https", "auto", "", "", ("snapshot.test", "127.0.0.1")))
        saved_web_identity = web_tls.settings_payload()["identities"]["auto"]
        assert saved_web_identity["available"] is True
        web_tls.commit_change(web_tls.prepare_change(
            "http", "auto", "", "", ("snapshot.test", "127.0.0.1")))
        db.add_event(directory_id, "user", {
            "text": "image at {}".format(upload),
        })
        db.add_event(scratch_id, "assistant", {"text": "remembered transcript"})
        directory_draft = "still editing\n\n[image attached: {} — view it with your image/file tools]".format(
            upload)
        db.set_session_draft(directory_id, directory_draft)
        db.set_session_draft(scratch_id, "unfinished prompt")
        invalid_draft_db = TEST_ROOT / "invalid-draft.db"
        db.backup_to(str(invalid_draft_db))
        invalid_connection = sqlite3.connect(str(invalid_draft_db))
        invalid_connection.execute(
            "UPDATE session_drafts SET revision=-1 WHERE session_id=?", (scratch_id,))
        invalid_connection.commit()
        invalid_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_draft_db), "invalid session draft")
        invalid_draft_db.unlink()

        incomplete_draft_db = TEST_ROOT / "missing-drafts.db"
        db.backup_to(str(incomplete_draft_db))
        incomplete_connection = sqlite3.connect(str(incomplete_draft_db))
        incomplete_connection.execute("DROP TABLE session_drafts")
        incomplete_connection.commit()
        incomplete_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(incomplete_draft_db),
            "schema is not current")
        incomplete_draft_db.unlink()
        invalid_completion_db = TEST_ROOT / "invalid-completion.db"
        db.backup_to(str(invalid_completion_db))
        invalid_completion_connection = sqlite3.connect(
            str(invalid_completion_db))
        invalid_completion_connection.execute(
            "UPDATE meta SET value='{}' WHERE key='completion_log'")
        invalid_completion_connection.commit()
        invalid_completion_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_completion_db),
            "completion state")
        invalid_completion_db.unlink()
        invalid_notices_db = TEST_ROOT / "invalid-notices.db"
        db.backup_to(str(invalid_notices_db))
        invalid_notices_connection = sqlite3.connect(str(invalid_notices_db))
        invalid_notices_connection.execute(
            "UPDATE meta SET value='{\"format\":1}' WHERE key=?", (notices.META_KEY,))
        invalid_notices_connection.commit()
        invalid_notices_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_notices_db),
            "notification history")
        invalid_notices_db.unlink()
        invalid_spelling_db = TEST_ROOT / "invalid-spelling.db"
        db.backup_to(str(invalid_spelling_db))
        invalid_spelling_connection = sqlite3.connect(str(invalid_spelling_db))
        invalid_spelling_connection.execute(
            "UPDATE meta SET value='{\"format\":1,\"words\":[\"Eval\"],\"tally\":{}}' "
            "WHERE key=?", (spelling.META_KEY,))
        invalid_spelling_connection.commit()
        invalid_spelling_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_spelling_db),
            "spelling dictionary")
        invalid_spelling_db.unlink()
        invalid_notes_db = TEST_ROOT / "invalid-agent-notes.db"
        db.backup_to(str(invalid_notes_db))
        with sqlite3.connect(str(invalid_notes_db)) as invalid:
            invalid.execute("UPDATE meta SET value='{\"format\":1,\"kb\":0}' WHERE key=?", (agent_notes.LIMIT_KEY,))
        invalid.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_notes_db), "agent notes limit")
        invalid_notes_db.unlink()
        invalid_previews_db = TEST_ROOT / "invalid-previews.db"
        db.backup_to(str(invalid_previews_db))
        invalid_previews_connection = sqlite3.connect(str(invalid_previews_db))
        invalid_previews_connection.execute(
            "UPDATE meta SET value='{\"format\":1,\"items\":[]}' WHERE key=?",
            (previews.PREFIX + str(linked_id),))
        invalid_previews_connection.commit()
        invalid_previews_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_previews_db), "invalid previews")
        invalid_previews_db.unlink()
        invalid_guidance_db = TEST_ROOT / "invalid-guidance.db"
        for key, _ in system_prompts.META_PROMPTS.values():
            db.backup_to(str(invalid_guidance_db))
            with sqlite3.connect(str(invalid_guidance_db)) as invalid:
                invalid.execute("UPDATE meta SET value=? WHERE key=?",
                                ('{"format":2,"text":"x"}', key))
            invalid.close()
            expect_snapshot_error(
                lambda: snapshots._validate_database(invalid_guidance_db), "MCP guidance")
            invalid_guidance_db.unlink()
        invalid_webgl_db = TEST_ROOT / "invalid-webgl.db"
        db.backup_to(str(invalid_webgl_db))
        with sqlite3.connect(str(invalid_webgl_db)) as invalid:
            invalid.execute("UPDATE meta SET value='1' WHERE key=?", (browser.SOFTWARE_WEBGL_KEY,))
        invalid.close()
        expect_snapshot_error(lambda: snapshots._validate_database(invalid_webgl_db), "software WebGL")
        invalid_webgl_db.unlink()
        invalid_usage_db = TEST_ROOT / "invalid-usage.db"
        db.backup_to(str(invalid_usage_db))
        invalid_usage_connection = sqlite3.connect(str(invalid_usage_db))
        invalid_usage_connection.execute(
            "UPDATE meta SET value='{\"format\":1,\"rows\":[]}' WHERE key=?",
            ("token_usage.2026-09-21",))
        invalid_usage_connection.commit()
        invalid_usage_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_usage_db),
            "token usage ledger")
        invalid_usage_db.unlink()
        invalid_quota_db = TEST_ROOT / "invalid-quota.db"
        db.backup_to(str(invalid_quota_db))
        with sqlite3.connect(str(invalid_quota_db)) as invalid:
            invalid.execute("UPDATE meta SET value='{\"format\":1,\"runs\":[]}' WHERE key=?",
                            (quota_key,))
        invalid.close()
        expect_snapshot_error(lambda: snapshots._validate_database(invalid_quota_db),
                              "weekly allowance history")
        invalid_quota_db.unlink()
        invalid_schedule_db = TEST_ROOT / "invalid-schedule.db"
        db.backup_to(str(invalid_schedule_db))
        invalid_schedule_connection = sqlite3.connect(str(invalid_schedule_db))
        invalid_schedule_connection.execute(
            "UPDATE meta SET value='{\"format\":1,\"next_run\":1,\"runs\":[]}' WHERE key=?",
            (schedules.PREFIX + "a1b2c3d4e5f6",))
        invalid_schedule_connection.commit()
        invalid_schedule_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(invalid_schedule_db),
            "schedule state")
        invalid_schedule_db.unlink()
        missing_transport_db = TEST_ROOT / "missing-web-transport.db"
        db.backup_to(str(missing_transport_db))
        missing_transport_connection = sqlite3.connect(str(missing_transport_db))
        missing_transport_connection.execute(
            "DELETE FROM meta WHERE key=?", (web_tls.STATE_KEY,))
        missing_transport_connection.commit()
        missing_transport_connection.close()
        expect_snapshot_error(
            lambda: snapshots._validate_database(missing_transport_db),
            "transport state")
        missing_transport_db.unlink()
        invalid_queue_db = TEST_ROOT / "invalid-queue.db"
        queue_key = "session_queue.{}".format(directory_id)
        for key, raw in ((queue_key, '{'), (queue_key, '{"queue":["keep me"]}'),
                         (queue_key, '{"queue":[],"held":[],"paused":[]}'),
                         ("session_queue.999999", '{"queue":["keep me"],"held":[],"paused":[]}')):
            db.backup_to(str(invalid_queue_db))
            connection = sqlite3.connect(str(invalid_queue_db))
            connection.execute("INSERT INTO meta(key,value) VALUES(?,?)", (key, raw))
            connection.commit()
            connection.close()
            before = invalid_queue_db.read_bytes()
            expect_snapshot_error(lambda: snapshots._validate_database(invalid_queue_db),
                                  "session queue state is not current")
            assert invalid_queue_db.read_bytes() == before
        invalid_queue_db.unlink()
        invalid_window_db = TEST_ROOT / "invalid-window.db"
        window_key = "session_context_window.{}".format(directory_id)
        for key, raw in ((window_key, "{"), (window_key, '{"format":1,"tokens":true}'),
                         (window_key, '{"format":1,"tokens":0}'),
                         (window_key, '{"format":1,"tokens":500000,"extra":false}'),
                         ("session_context_window.999999", '{"format":1,"tokens":500000}')):
            db.backup_to(str(invalid_window_db))
            connection = sqlite3.connect(str(invalid_window_db))
            connection.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, raw))
            connection.commit()
            connection.close()
            before = invalid_window_db.read_bytes()
            expect_snapshot_error(lambda: snapshots._validate_database(invalid_window_db),
                                  "database schema is not current")
            assert invalid_window_db.read_bytes() == before
        invalid_window_db.unlink()
        queue_record = {"queue": ["pending prompt"], "held": ["held prompt"], "paused": [0]}
        db.meta_set(queue_key, queue_record)
        tab_id = "s:0:{}".format(scratch_id)
        pane_id = "pane:snapshot"
        ui = {
            "puppy.theme": "light",
            "puppy.sessionTasks.0.{}.hidden".format(scratch_id): "[9001,9002]",
            "puppy.sessionTasks.0.{}".format(scratch_id): json.dumps({
                "format": 1, "open": [9003], "active": scratch_id, "seen": {},
            }, separators=(",", ":")),
            "puppy.tabs": json.dumps({
                "version": 2,
                "tabs": [{"id": tab_id, "type": "session", "bid": 0,
                          "sid": scratch_id, "ended": False}],
                "active": tab_id,
                "activeGroup": pane_id,
                "layout": {"kind": "pane", "id": pane_id,
                           "tabs": [tab_id], "active": tab_id},
            }, separators=(",", ":")),
            "puppy.draft.s:0:{}".format(scratch_id): json.dumps({
                "_puppy_draft": 1, "text": "unfinished prompt",
                "base_revision": 1, "submitted": False,
            }, separators=(",", ":")),
        }
        expect_snapshot_error(
            lambda: snapshots.validate_ui_state({
                "puppy.tabs": json.dumps({"active": tab_id})}),
            "not current")
        hidden_key = "puppy.sessionTasks.0.{}.hidden".format(scratch_id)
        for hidden in (None, {}, [True], [0], [-1], [scratch_id], [9001, 9001],
                       [1.5], [9007199254740992], [[9001]], list(range(9001, 9066))):
            expect_snapshot_error(
                lambda: snapshots.validate_ui_state({hidden_key: json.dumps(hidden)}),
                "hidden task tab state is not current")
        expect_snapshot_error(
            lambda: snapshots.validate_ui_state({hidden_key: "["}),
            "hidden task tab state is invalid")

        listener_handoff.create(
            {"puppy_runtime_id": "pre-snapshot-runtime"}, "snapshot-user",
            "127.0.0.2", 10888, "127.0.0.2", "http://127.0.0.1:10888",
            "http", "auto", "")
        handoff_path = Path(config.DATA_DIR) / "runtime" / "listener-handoff.json"
        assert handoff_path.is_file()

        from puppy import session_tasks
        await session_tasks.set_enabled(linked_id, False)
        await session_tasks.set_digest(directory_id, True)
        invalid_tasks_db = TEST_ROOT / "invalid-tasks-setting.db"
        for key, value in ((session_tasks.DISABLED_PREFIX + str(linked_id), 'false'),
                           (session_tasks.DISABLED_PREFIX + '999999', 'true'),
                           (session_tasks.DIGEST_PREFIX + str(directory_id), 'false'),
                           (session_tasks.DIGEST_PREFIX + '999999', 'true')):
            db.backup_to(str(invalid_tasks_db))
            connection = sqlite3.connect(str(invalid_tasks_db))
            connection.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, value))
            connection.commit()
            connection.close()
            expect_snapshot_error(lambda: snapshots._validate_database(invalid_tasks_db), "not current")
        invalid_tasks_db.unlink()
        # a title request rides in the archive exactly as recorded; a record
        # of another shape or without a session refuses the archive
        from puppy import session_titles
        session_titles.arm(linked_id)
        title_request = session_titles.request(directory_id, "Name me from this", "Name me from this")
        invalid_titles_db = TEST_ROOT / "invalid-session-titles.db"
        for key, value in (
                (session_titles.PREFIX + "999999", json.dumps(title_request)),
                (session_titles.PREFIX + str(scratch_id), '{"format": 1, "state": "armed"}'),
                (session_titles.PREFIX + str(scratch_id), json.dumps(dict(title_request, text=""))),
                (session_titles.PREFIX + str(scratch_id), json.dumps(dict(title_request, state="done")))):
            db.backup_to(str(invalid_titles_db))
            connection = sqlite3.connect(str(invalid_titles_db))
            connection.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, value))
            connection.commit()
            connection.close()
            expect_snapshot_error(lambda: snapshots._validate_database(invalid_titles_db),
                                  "session title state is not current")
        invalid_titles_db.unlink()
        invalid_order_db = TEST_ROOT / "invalid-session-order.db"
        order_key = "session_order_at." + str(scratch_id)
        for key, value in (
                (order_key, 'true'), (order_key, '0'), (order_key, '-1'),
                (order_key, 'NaN'), (order_key, 'Infinity'), (order_key, '{}'),
                (order_key, '"123"'), (order_key, '1' * 400),
                ("session_order_at.0" + str(scratch_id), '123'),
                ("session_order_at.999999", '123'),
                ("session_order_at." + str(directory_id), '123')):
            db.backup_to(str(invalid_order_db))
            connection = sqlite3.connect(str(invalid_order_db))
            connection.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, value))
            connection.commit()
            connection.close()
            before = invalid_order_db.read_bytes()
            expect_snapshot_error(lambda: snapshots._validate_database(invalid_order_db), "not current")
            assert invalid_order_db.read_bytes() == before
        invalid_order_db.unlink()
        session_tasks._git(original_scratch, "init", "--quiet")
        session_tasks._git(original_scratch, "add", "-A")
        session_tasks._git(original_scratch, "commit", "-qm", "Task baseline")
        task_base = session_tasks._git(original_scratch, "rev-parse", "HEAD").decode().strip()
        # Resolution inputs are ordinary pinned Git objects in the managed
        # task copy, including trees never committed by the engine.
        resolution_ref = "refs/puppy/resolve/" + "1" * 64
        resolution_blob = session_tasks._git(original_scratch, "hash-object", "-w", "--stdin",
                                             data=b"resolution-only bytes\n").decode().strip()
        resolution_tree = session_tasks._git(original_scratch, "mktree", data=(
            "100644 blob " + resolution_blob + "\tresolution.txt\n").encode()).decode().strip()
        for name, oid in (("base", task_base), ("main", task_base), ("task", resolution_tree)):
            session_tasks._git(original_scratch, "update-ref", resolution_ref + "/" + name, oid)
        task_record = {"format":1, "parent":directory_id, "request_id":"snapshot-task",
            "prompt":"Keep this task", "context":"Main context", "base":task_base,
            "created_at":1, "outcome":"ok", "summary":"Ready for review", "completed_at":2,
            "applied_at":0, "result_seq":1}
        session_tasks._save(scratch_id, task_record)
        # a task conversation never owns a folded-task digest marker
        db.backup_to(str(invalid_tasks_db))
        connection = sqlite3.connect(str(invalid_tasks_db))
        connection.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                           (session_tasks.DIGEST_PREFIX + str(scratch_id), 'true'))
        connection.commit()
        connection.close()
        expect_snapshot_error(lambda: snapshots._validate_database(invalid_tasks_db), "not current")
        invalid_tasks_db.unlink()
        session_records = completed_records(db.node_uuid(), directory_id, scratch_id)
        session_records.update({
            "session_alias.A7K2": {"format": 1, "ref": db.node_uuid() + "/" + str(directory_id)},
            # Retired and remote identities are reservations, too.
            "session_alias.OLD1": {"format": 1, "ref": "e" * 32 + "/99999"},
            "session_alias.ALL1": {"format": 1, "ref": "all"},
        })
        db.meta_apply(session_records)
        for value in ({"format": 0, "ref": "all"}, {"format": 1, "ref": "bad"},
                      {"format": 1, "ref": "all", "extra": True}, {"format": 1, "ref": "all"}):
            db.backup_to(str(invalid_tasks_db))
            connection = sqlite3.connect(str(invalid_tasks_db))
            connection.execute("INSERT INTO meta(key,value) VALUES(?,?)", ("session_alias.BAD1", json.dumps(value)))
            connection.commit()
            connection.close()
            before = invalid_tasks_db.read_bytes()
            expect_snapshot_error(lambda: snapshots._validate_database(invalid_tasks_db), "not current")
            assert invalid_tasks_db.read_bytes() == before
            invalid_tasks_db.unlink()
        working_copy(original_scratch)
        direct_archive = snapshots.create_archive(ui)
        await session_tasks.set_enabled(linked_id, True)
        archive_path = Path(direct_archive["path"])
        check_working_copy_archive(direct_archive, scratch_id)
        assert archive_path.stat().st_mode & 0o777 == 0o600
        with tarfile.open(str(archive_path), "r:gz") as archive:
            names = archive.getnames()
        assert snapshots.ARCHIVE_ROOT + "/manifest.json" in names
        assert any(name.endswith("/keeps/{}/4/conflict.txt".format(mirror_uid))
                   for name in names)
        assert not any("/mirrors/" in name or "/workspace/base/" in name
                       for name in names)
        assert not any("puppy.log" in name or "/snapshots/" in name or "/runtime/" in name
                       for name in names)

        # Mutate every restored surface and an excluded ordinary project file.
        db.bump_session_to_top(scratch_id)
        assert db.get_session(scratch_id)["order_at"] > saved_recency
        config.set_value("instance_name", "mutated-instance")
        db.meta_apply(delete_keys=list(session_records) + [queue_key])
        config.set_value("engines.usage_refresh_minutes", 5)
        config.set_engine_defaults("codex", {"permission_mode": "", "model": "", "effort": ""})
        config.set_timers({
            "cli_release_minutes": 60,
            "model_catalog_minutes": 2,
            "cli_status_minutes": 2,
            "git_check_minutes": 2,
            "remote_session_seconds": 3,
            "remote_engine_seconds": 10,
            "completion_sync_seconds": 1,
        })
        config.set_value("uploads.max_file_size_mb", 2)
        config.set_value("browser.enabled", False)
        db.meta_del(browser.SOFTWARE_WEBGL_KEY)
        config.set_value("browser.color_scheme", "dark")
        config.set_value("browser.shared_storage", False)
        config.set_system_prompts(
            "mutated custom prompt", "mutated remote prompt",
            "mutated browser prompt", "mutated terminal prompt",
            "mutated VNC prompt", "mutated spawn prompt")
        config.set_value("engines.auto_upgrade",
                         {"enabled": False, "mode": "now", "at": "03:30"})
        config.set_value("notify.enabled", False)
        config.set_value("notify.success_command", "mutated")
        config.set_value("notify.failure_command", "mutated failure")
        config.set_titles({"enabled": False, "backend": 0, "engine": "", "model": "",
                           "effort": "", "prompt": config.DEFAULT_TITLE_PROMPT})
        db.execute("DELETE FROM events")
        db.execute("DELETE FROM session_drafts")
        db.execute("DELETE FROM sessions")
        db.execute("DELETE FROM backends")
        db.execute("DELETE FROM meta WHERE key=?",
                   ("backend_last_known.{}".format(backend_id),))
        db.execute("DELETE FROM meta WHERE key=?",
                   ("backend_last_sessions.{}".format(backend_id),))
        db.execute("DELETE FROM meta WHERE key IN (?,?)", (
            "completion_log", "session_completion.{}".format(linked_id)))
        notices.record("mutated after export", "warn")
        system_prompts._set_meta_prompts({
            field: default for field, (_, default) in system_prompts.META_PROMPTS.items()})
        backup_schedule._save(backup_schedule._new_state())
        token_usage.store([["turn:{}:8".format(linked_id), 1790078400.0, linked_id, "turn",
                            "claude", "", 1, 1, 0, 0, 0]])
        assert list(usage_records()) == ["token_usage.2026-09-21", "token_usage.2026-09-22"]
        db.meta_set(quota_key, {"format": 1, "runs": [[1790078400, 1790078400, 90, None]]})
        db.execute("DELETE FROM meta WHERE key=?", (notices.META_KEY,))
        assert notices.payload()["items"] == []
        (Path(mirror_cwd) / "newer-cache.txt").write_text(
            "must not survive restore", encoding="utf-8")
        keep_file.write_text("mutated loser", encoding="utf-8")
        base_file.write_bytes(b"mutated base cache")
        web_tls.commit_change(web_tls.prepare_change(
            "http", "custom", "", "", ("snapshot.test", "127.0.0.1")))
        shutil.rmtree(Path(config.DATA_DIR) / "uploads")
        tls_key.write_bytes(b"mutated-private-tls-material")
        project_file.write_text("changed after export", encoding="utf-8")
        timeouts.update({"background_wait_seconds": 60})

        staged = snapshots.stage_import(str(archive_path))
        restored = snapshots.commit_import(staged)
        snapshots.discard_staged(staged)
        assert not handoff_path.exists()
        assert restored["ui"] == ui
        assert db.meta_get(queue_key) == queue_record
        for key, value in session_records.items():
            assert db.meta_get(key) == value, key
        # An outdated session-state shape is rejected, never filled in.
        invalid_session_db = TEST_ROOT / "invalid-session-state.db"
        db.backup_to(str(invalid_session_db))
        invalid_conn = sqlite3.connect(str(invalid_session_db))
        invalid_conn.execute("UPDATE meta SET value=? WHERE key=?", (
            '{"format":0,"refs":[]}', "session_references.{}".format(directory_id)))
        invalid_conn.commit()
        invalid_conn.close()
        expect_snapshot_error(lambda: snapshots._validate_database(invalid_session_db),
                              "session references")
        invalid_session_db.unlink()
        assert config.get("instance_name") == "saved-instance"
        assert config.get("sessions.default_cwd") == str(project)
        assert config.get("engines.usage_refresh_minutes") == 30
        assert config.get("engines.defaults") == saved_engine_defaults
        assert config.timeout_values() == saved_timeouts
        assert timeouts.background_wait_seconds() == 5400
        # a background task limit of another shape is refused, never repaired
        invalid_limit_db = TEST_ROOT / "invalid-background-limit.db"
        db.backup_to(str(invalid_limit_db))
        invalid_conn = sqlite3.connect(str(invalid_limit_db))
        invalid_conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE "
                             "SET value=excluded.value",
                             (timeouts.BACKGROUND_KEY, '{"format":1,"seconds":1.5}'))
        invalid_conn.commit()
        invalid_conn.close()
        expect_snapshot_error(lambda: snapshots._validate_database(invalid_limit_db),
                              "background task limit")
        invalid_limit_db.unlink()
        assert config.timer_values() == {
            "cli_release_minutes": 240,
            "model_catalog_minutes": 7,
            "cli_status_minutes": 8,
            "git_check_minutes": 45,
            "remote_session_seconds": 17,
            "remote_engine_seconds": 75,
            "completion_sync_seconds": 3,
        }
        assert config.get("engines.opencode") is None
        assert config.get("uploads.max_file_size_mb") == 19
        assert config.get("browser.enabled") is True
        assert browser.software_webgl_enabled()
        assert config.get("browser.color_scheme") == "light"
        assert config.get("browser.shared_storage") is True
        assert web_tls.load_state() == {
            "format": 1, "scheme": "http", "https_source": "auto"}
        assert web_tls.settings_payload()["identities"]["auto"]["sha256"] == \
            saved_web_identity["sha256"]
        assert config.get("titles") == {
            "enabled": True, "backend": 1, "engine": "claude", "model": "haiku",
            "effort": "low", "prompt": "Name this session: {message}"}
        assert config.get("system_prompt.custom") == \
            "Keep answers concise.\nPreserve operator terminology."
        assert config.get("system_prompt.remote_workspace") == \
            "Remember that this project is stored on another node."
        assert config.get("system_prompt.browser") == \
            "Use the shared browser before standalone automation."
        assert config.get("system_prompt.terminal") == \
            "Use the shared terminal only when explicitly requested."
        assert config.get("system_prompt.vnc") == \
            "Work remote screens only when asked to."
        assert config.get("system_prompt.spawn") == \
            "Spawn delegate agents only on an explicit request."
        missing_prompts = config.export_data()
        missing_prompts.pop("system_prompt", None)
        previous_prompt_shape = config.export_data()
        previous_prompt_shape["system_prompt"].pop("remote_workspace", None)
        previous_terminal_prompt_shape = config.export_data()
        previous_terminal_prompt_shape["system_prompt"].pop("terminal", None)
        previous_vnc_prompt_shape = config.export_data()
        previous_vnc_prompt_shape["system_prompt"].pop("vnc", None)
        previous_spawn_prompt_shape = config.export_data()
        previous_spawn_prompt_shape["system_prompt"].pop("spawn", None)
        missing_cwd = config.export_data()
        missing_cwd["sessions"].pop("default_cwd", None)
        missing_spawn = config.export_data()
        missing_spawn.pop("spawn")
        missing_browser_idle = config.export_data()
        missing_browser_idle["browser"].pop("idle_timeout")
        missing_terminal_idle = config.export_data()
        missing_terminal_idle["terminal"].pop("idle_timeout")
        missing_timers = config.export_data()
        missing_timers.pop("timers", None)
        previous_timer_shape = config.export_data()
        previous_timer_shape["timers"].pop("completion_sync_seconds", None)
        pre_git_timer_shape = config.export_data()
        pre_git_timer_shape["timers"].pop("git_check_minutes", None)
        missing_engine_defaults = config.export_data()
        missing_engine_defaults["engines"].pop("defaults")
        partial_engine_defaults = config.export_data()
        partial_engine_defaults["engines"]["defaults"]["codex"].pop("effort")
        mistyped_engine_defaults = config.export_data()
        mistyped_engine_defaults["engines"]["defaults"]["claude"]["model"] = None
        unknown_selection = config.export_data()
        unknown_selection["engines"]["opencode"] = {
            "models": ["provider/model-a", "second/model-b"]}
        for invalid in (missing_prompts, previous_prompt_shape,
                        previous_terminal_prompt_shape,
                        previous_vnc_prompt_shape,
                        previous_spawn_prompt_shape,
                        missing_cwd, missing_timers, previous_timer_shape,
                        pre_git_timer_shape,
                        missing_spawn, missing_browser_idle, missing_terminal_idle,
                        unknown_selection, missing_engine_defaults,
                        partial_engine_defaults, mistyped_engine_defaults):
            try:
                config.normalize_import(invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("outdated config shape was accepted")
        missing_titles = config.export_data()
        missing_titles.pop("titles", None)
        partial_titles = config.export_data()
        partial_titles["titles"].pop("prompt", None)
        for invalid in (missing_titles, partial_titles):
            try:
                config.normalize_import(invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("outdated titles config shape was accepted")
        for titles_shape in (
                dict(config.export_data()["titles"], engine="gemini"),
                dict(config.export_data()["titles"], backend=-1),
                dict(config.export_data()["titles"], prompt="")):
            invalid = config.export_data()
            invalid["titles"] = titles_shape
            try:
                config.normalize_import(invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid titles config was accepted")
        for notify_shape in (
                {"enabled": True, "backend": 0, "command": "old"},
                {"enabled": True, "backend": 0, "success_command": "only"},
                {"enabled": True, "backend": 0, "success_command": "", "failure_command": None}):
            invalid = config.export_data()
            invalid["notify"] = notify_shape
            try:
                config.normalize_import(invalid)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid notification config was accepted")
        noncanonical = config.export_data()
        noncanonical["web"]["port"] = float(noncanonical["web"]["port"])
        try:
            config.normalize_import(noncanonical)
        except ValueError as exc:
            assert "canonical" in str(exc), str(exc)
        else:
            raise AssertionError("noncanonical config values were accepted")
        invalid_timer = config.export_data()
        invalid_timer["timers"]["remote_session_seconds"] = 1
        try:
            config.normalize_import(invalid_timer)
        except ValueError as exc:
            assert "remote_session_seconds" in str(exc), str(exc)
        else:
            raise AssertionError("out-of-range timer was accepted")
        assert config.get("engines.auto_upgrade") == \
            {"enabled": True, "mode": "at", "at": "04:15"}
        # an unattended upgrade schedule must survive import validation intact
        for bad in ({"mode": "whenever"}, {"at": "24:00"}, {"enabled": "yes"}):
            try:
                config.normalize_import(dict(config.export_data(),
                                             engines={"usage_refresh_minutes": 30,
                                                      "auto_upgrade": bad}))
            except ValueError:
                pass
            else:
                raise AssertionError("accepted an invalid schedule: {}".format(bad))
        # and a tampered archive cannot smuggle in an unknown rendering mode
        try:
            config.normalize_import(dict(config.export_data(),
                                         browser={"enabled": True,
                                                  "idle_timeout": 900,
                                                  "color_scheme": "neon",
                                                  "shared_storage": False}))
        except ValueError as exc:
            assert "color_scheme" in str(exc), str(exc)
        else:
            raise AssertionError("an invalid browser color scheme was accepted")
        # nor a non-boolean shared sign-in store setting
        try:
            config.normalize_import(dict(config.export_data(),
                                         browser={"enabled": True,
                                                  "idle_timeout": 900,
                                                  "color_scheme": "dark",
                                                  "shared_storage": "yes"}))
        except ValueError as exc:
            assert "shared_storage" in str(exc), str(exc)
        else:
            raise AssertionError("an invalid shared storage setting was accepted")
        for field in ("custom", "remote_workspace", "browser", "terminal",
                      "vnc", "spawn"):
            for invalid_prompt in (
                    None, "x" * (config.MAX_SYSTEM_PROMPT_CHARS + 1), "bad\x00text"):
                prompts = dict(config.export_data()["system_prompt"])
                prompts[field] = invalid_prompt
                try:
                    config.normalize_import(dict(
                        config.export_data(), system_prompt=prompts))
                except ValueError:
                    pass
                else:
                    raise AssertionError(
                        "an invalid {} system prompt was accepted".format(field))
        assert config.get("notify.enabled") is True
        assert config.get("notify.backend") == 1
        assert config.get("notify.success_command") == "printf done: %s {session}"
        assert config.get("notify.failure_command") == "printf failed: %s {session}"
        assert len(db.list_sessions(include_archived=True)) == 3
        restored_order = db.list_sessions(include_archived=True)
        assert [row["id"] for row in restored_order] == saved_session_order
        assert [row["pinned"] for row in restored_order] == [True, True, False]
        assert [row["order_at"] for row in restored_order] == [0, 0, saved_recency]
        assert session_runner.parse_used_config(
            db.get_session(directory_id)["used_config"]) == {"model": "gpt-5.6-sol", "effort": "max"}
        assert db.get_session(directory_id)["fast_mode"] is True
        assert db.get_session(directory_id)["context_window"] == 512345
        assert db.get_session(scratch_id)["context_window"] == 0
        assert db.get_session(scratch_id)["fast_mode"] is False
        assert db.query_one("SELECT token FROM backends")["token"] == "private-backend-token"
        assert db.query_one("SELECT auto_upgrade FROM backends")["auto_upgrade"] == 1
        assert json.loads(db.query_one("SELECT urls FROM backends")["urls"]) == [
            "https://backend.test:10888", "https://backend-vpn.test:10888"]
        restored_backend_cache = db.meta_get(
            "backend_last_known.{}".format(backend_id))
        assert restored_backend_cache["uploads"]["max_file_size_mb"] == 19
        restored_session_cache = db.meta_get(
            "backend_last_sessions.{}".format(backend_id))
        assert restored_session_cache == {"version": 1, "sessions": [
            {"id": 91, "name": "cached remote session",
             "status": "idle", "active_since": None}]}
        assert db.meta_get(RELEASE_OBSERVATION_KEY) == RELEASE_OBSERVATION
        assert db.query_one("SELECT username FROM users")["username"] == "snapshot-user"
        restored_scratch = db.get_session(scratch_id)
        assert restored_scratch["cwd"] != str(original_scratch)
        assert Path(restored_scratch["cwd"]).parent == Path(config.DATA_DIR).resolve() / "workspaces"
        assert not original_scratch.exists()
        assert session_tasks.record(scratch_id) == task_record
        assert session_tasks.enabled(linked_id) is False
        assert session_tasks.enabled(directory_id) is True
        assert session_tasks.digest_enabled(directory_id) is True
        assert session_tasks.digest_enabled(linked_id) is False
        session_tasks.validate_persisted(db.connect())
        assert session_titles.record(linked_id)["state"] == "armed"
        assert session_titles.record(directory_id) == title_request
        session_titles.validate_persisted(db.connect())
        session_tasks._git(restored_scratch["cwd"], "cat-file", "-e", task_base)
        for name in ("base", "main", "task"):
            session_tasks._git(restored_scratch["cwd"], "cat-file", "-e", resolution_ref + "/" + name)
        assert session_tasks._git(restored_scratch["cwd"], "show", resolution_ref + "/task:resolution.txt") == b"resolution-only bytes\n"
        assert session_tasks.children(directory_id) == [scratch_id]
        assert (Path(restored_scratch["cwd"]) / "nested" / "file.txt").read_text(
            encoding="utf-8") == "scratch contents"
        assert (Path(restored_scratch["cwd"]) / "safe-link").read_text(
            encoding="utf-8") == "scratch contents"
        check_restored_working_copy(Path(restored_scratch["cwd"]))
        assert not original_scratch.exists()
        restored_upload = (Path(config.DATA_DIR) / "uploads" / str(directory_id) /
                           "1700000000000-abcdef0123" / "image.png")
        assert restored_upload.read_bytes() == b"saved-upload"
        restored_note = restored_upload.parent.parent / "o1700000000001-abcdef0124"
        assert restored_note.stat().st_mode & 0o777 == 0o600
        assert uploads._original_file(directory_id, "1700000000001-abcdef0124") == restored_upload
        assert tls_key.read_bytes() == b"saved-private-tls-material"
        assert tls_key.stat().st_mode & 0o777 == 0o600
        assert str(Path(config.DATA_DIR).resolve() / "uploads") in \
            db.get_events(directory_id)[0]["data"]["text"]
        assert db.get_session_draft(scratch_id)["text"] == "unfinished prompt"
        restored_directory_draft = db.get_session_draft(directory_id)
        assert restored_directory_draft["revision"] == 1
        assert restored_directory_draft["text"] == directory_draft
        assert str(restored_upload) in restored_directory_draft["text"]
        assert project_file.read_text(encoding="utf-8") == "changed after export"
        restored_linked = db.get_session(linked_id)
        assert restored_linked["cwd"] == mirror_cwd
        assert session_runner.session_payload(restored_linked)["cwd"] == str(project)
        restored_completion = notify.completion_record(linked_id)
        assert restored_completion["completion_id"] == \
            saved_completion["completion_id"]
        assert restored_completion["cwd"] == str(project)
        assert notices.payload()["items"] == saved_notices
        assert json.loads(db.query_one(
            "SELECT value FROM meta WHERE key=?", (spelling.META_KEY,))["value"]) == saved_spelling
        assert previews.previews_of(linked_id) == saved_previews, "previews come back as recorded"
        for field, text in saved_policies.items():
            assert system_prompts.meta_prompt(field) == text
        assert usage_records() == saved_usage, "the ledger comes back as recorded, and only it"
        assert db.meta_get(quota_key) == saved_quota
        assert backup_schedule._load() == saved_backups, "the daily backup settings come back as recorded"
        restored_schedule = schedules._load("a1b2c3d4e5f6")
        assert {key: value for key, value in restored_schedule.items() if key != "next_at"} == \
            {key: value for key, value in saved_schedule.items() if key != "next_at"}, \
            "a schedule comes back as recorded, its next run counted from the restore"
        assert restored_schedule["next_at"] > 0
        assert schedules._load_history("a1b2c3d4e5f6") == saved_runs
        assert schedules.run_record(scratch_id)["schedule"] == "a1b2c3d4e5f6"
        restored_mirror = Path(restored_linked["cwd"])
        assert restored_mirror.is_dir()
        assert not (restored_mirror / "clean-cache.txt").exists()
        assert not (restored_mirror / "newer-cache.txt").exists()
        reset_store = workspace_sync.mirror_store_for(restored_linked)
        assert workspace_sync.mirror_reset(reset_store)
        assert keep_file.read_text(encoding="utf-8") == "preserved loser"
        assert not base_file.exists()
        restored_link = db.query_one(
            "SELECT state,conflicts,resolutions,last_error FROM workspace_links "
            "WHERE session_id=?", (linked_id,))
        assert dict(restored_link) == {
            "state": "init", "conflicts": "[]", "resolutions": "{}",
            "last_error": ""}

        unsupported = Path(restored_scratch["cwd"]) / "named-pipe"
        os.mkfifo(str(unsupported))
        piped = snapshots.create_archive(ui)
        try:
            assert {"session": scratch_id, "name": "scratch session", "path": "named-pipe",
                    "reason": "a named pipe"} in piped["left_out"], piped["left_out"]
            tone, notes = snapshots.outcome(piped)
            assert tone == "warn" and any("left out" in note and "named-pipe (a named pipe)" in note
                                          for note in notes), notes
        finally:
            snapshots.discard_export(piped)
        unsupported.unlink()

        await exercise_http(ui, directory_id, project)

        # A failed database install must put config and filesystem trees back.
        config.set_value("instance_name", "rollback-current")
        rollback_notify = config.set_notify({"success_command": "rollback success",
                                             "failure_command": "rollback failure"})
        rollback_choices = {"permission_mode": "workspace-write", "model": "rollback/model", "effort": "low"}
        config.set_engine_defaults("codex", rollback_choices)
        config.set_value("engines.usage_refresh_minutes", 60)
        config.set_timers({"completion_sync_seconds": 9})
        config.set_value("uploads.max_file_size_mb", 23)
        current_upload = Path(config.DATA_DIR) / "uploads" / "current.txt"
        current_upload.write_text("keep me", encoding="utf-8")
        tls_key.write_bytes(b"keep current tls material")
        current_mirror_sentinel = restored_mirror / "rollback-current.txt"
        current_mirror_sentinel.write_text("keep current mirror", encoding="utf-8")
        keep_file.write_text("keep current loser", encoding="utf-8")
        base_file.parent.mkdir(parents=True, exist_ok=True)
        base_file.write_bytes(b"keep current base")
        staged = snapshots.stage_import(str(archive_path))
        original_replace = db.replace_from
        calls = {"count": 0}

        def fail_first_replace(path: str) -> None:
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated install failure")
            original_replace(path)

        db.replace_from = fail_first_replace
        try:
            expect_snapshot_error(lambda: snapshots.commit_import(staged), "simulated")
        finally:
            db.replace_from = original_replace
            snapshots.discard_staged(staged)
        assert calls["count"] == 2
        assert config.get("instance_name") == "rollback-current"
        assert config.get("notify") == rollback_notify
        assert config.get("engines.defaults.codex") == rollback_choices
        assert config.get("engines.usage_refresh_minutes") == 60
        assert config.get("timers.completion_sync_seconds") == 9
        assert config.get("uploads.max_file_size_mb") == 23
        assert current_upload.read_text(encoding="utf-8") == "keep me"
        assert tls_key.read_bytes() == b"keep current tls material"
        assert len(db.list_sessions(include_archived=True)) == 3
        assert current_mirror_sentinel.read_text(encoding="utf-8") == \
            "keep current mirror"
        assert keep_file.read_text(encoding="utf-8") == "keep current loser"
        assert base_file.read_bytes() == b"keep current base"
        assert not list(snapshots.work_root().glob("rollback-*"))

        traversal = TEST_ROOT / "traversal.tar.gz"
        item = tarfile.TarInfo(snapshots.ARCHIVE_ROOT + "/../escape")
        item.size = 1
        malicious_archive(traversal, item, b"x")
        expect_snapshot_error(lambda: snapshots.stage_import(str(traversal)), "unsafe path")
        assert not (TEST_ROOT / "escape").exists()

        escaping_link = TEST_ROOT / "escaping-link.tar.gz"
        item = tarfile.TarInfo(snapshots.ARCHIVE_ROOT + "/uploads/leak")
        item.type = tarfile.SYMTYPE
        item.linkname = "../config.json"
        malicious_archive(escaping_link, item)
        expect_snapshot_error(
            lambda: snapshots.stage_import(str(escaping_link)), "restored data tree")

        tamper_root = TEST_ROOT / "tamper"
        with tarfile.open(str(archive_path), "r:gz") as archive:
            archive.extractall(str(tamper_root))  # trusted archive generated above
        tamper_stage = tamper_root / snapshots.ARCHIVE_ROOT
        manifest_path = tamper_stage / "manifest.json"
        original_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        unknown_manifest = dict(original_manifest, obsolete_field=True)
        manifest_path.write_text(json.dumps(unknown_manifest), encoding="utf-8")
        noncurrent_manifest = TEST_ROOT / "noncurrent-manifest.tar.gz"
        with tarfile.open(str(noncurrent_manifest), "w:gz") as archive:
            archive.add(str(tamper_stage), arcname=snapshots.ARCHIVE_ROOT)
        expect_snapshot_error(
            lambda: snapshots.stage_import(str(noncurrent_manifest)),
            "unsupported Puppy snapshot format")
        manifest_path.write_text(json.dumps(original_manifest), encoding="utf-8")
        (tamper_root / snapshots.ARCHIVE_ROOT / "ui.json").write_text(
            '{"puppy.theme":"tampered"}', encoding="utf-8")
        tampered = TEST_ROOT / "tampered.tar.gz"
        with tarfile.open(str(tampered), "w:gz") as archive:
            archive.add(str(tamper_root / snapshots.ARCHIVE_ROOT),
                        arcname=snapshots.ARCHIVE_ROOT)
        expect_snapshot_error(lambda: snapshots.stage_import(str(tampered)), "manifest")

        print("snapshot round-trip, HTTP, rollback, and archive validation passed")
    finally:
        if direct_archive:
            snapshots.discard_export(direct_archive)
        try:
            for session in db.list_sessions(include_archived=True):
                if workspaces.is_temporary(session):
                    workspaces.remove_temporary(session)
        except Exception:
            pass
        shutil.rmtree(TEST_ROOT, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
