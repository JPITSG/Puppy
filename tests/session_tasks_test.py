#!/usr/bin/env python3
"""Task isolation, queue ownership, review/apply and API contracts without quota."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from unittest.mock import AsyncMock, patch
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from tests.scratch import private_root
ROOT = private_root('session-tasks-')
os.environ['PUPPY_DATA'] = str(ROOT / 'project' / 'data')
from puppy import config, db, runner, session_tasks as tasks, uploads, workspaces


def start(hub, prompt):
    hub.status = 'running'
    hub.interrupted = False
    hub._active_prompt_text = prompt
    hub.test_seq = db.add_event(hub.id, 'user', {'text':prompt})['seq']


def finish(sid, text='Implemented and checked.', status='ok'):
    hub = runner.hub(sid)
    db.add_event(sid, 'assistant', {'text':text})
    db.add_event(sid, 'result', {'ok':status == 'ok'})
    tasks.finished(sid, status, hub.test_seq)
    hub.status = 'idle'


async def rejected(call, contains):
    try:
        await call
    except tasks.TaskError as error:
        assert contains in str(error), str(error)
    else:
        raise AssertionError('expected rejection: ' + contains)


def assert_main_inspection(text, path):
    assert json.dumps(str(path), ensure_ascii=False) in text
    assert 'read-only' in text and 'separate user confirmation' in text
    assert 'engine\'s permissions in force' in text
    assert 'Keep all edits, generated files, Git writes and test runs in' in text
    assert "Never modify Main's files, index or refs" in text
    assert 'git --no-optional-locks' in text
    assert 'Do not access or edit' not in text


async def resolution_api(client, parent):
    prefix = '/api/sessions/{}/tasks'.format(parent)
    project = Path(db.get_session(parent)['cwd'])
    sid = None
    try:
        with patch.object(runner.SessionHub, '_start_turn', start):
            response = await client.post(prefix, json={'prompt': 'HTTP conflicts', 'request_id': 'http-conflicts'})
            assert response.status == 200, await response.text()
            row = (await response.json())['session']
            sid = row['id']
            (Path(row['cwd']) / 'http-conflict').write_text('task addition\n')
            (project / 'http-conflict').write_text('Main addition\n')
            finish(sid)
            route = prefix + '/' + str(sid)
            data = await (await client.post(route + '/review', json={})).json()
            token = data['token']
            for value in ('true', 1, None, [], {}):
                response = await client.post(route + '/apply', json={'token': token, 'resolve_conflicts': value})
                assert response.status == 409 and 'true or false' in (await response.json())['error']
            response = await client.post(route + '/apply', json={'token': token})
            assert response.status == 409 and 'already exists' in (await response.json())['error']
            assert len([event for event in db.get_events(sid) if event['kind'] == 'user']) == 1
            response = await client.post(route + '/apply', json={'token': token, 'resolve_conflicts': True})
            data = await response.json()
            assert response.status == 200 and data['resolving'] and not data['applied'], data
            assert data['task']['id'] == sid and data['task']['task']['state'] == 'running'
            response = await client.post(route + '/apply', json={'token': token, 'resolve_conflicts': True})
            assert response.status == 409
            assert len([event for event in db.get_events(sid) if event['kind'] == 'user']) == 2
            assert (project / 'http-conflict').read_text() == 'Main addition\n'
            finish(sid)
    finally:
        (project / 'http-conflict').unlink(missing_ok=True)
        if sid:
            runner.hub(sid).status = 'idle'
            workspaces.remove_temporary(db.get_session(sid))
            runner.drop_hub(sid)
            db.delete_session(sid)
    print('PASS: conflict-resolution HTTP opt-in, validation, follow-up delivery and duplicate rejection')


async def conflict_resolution():
    project = ROOT / 'resolution-project'
    project.mkdir()
    tasks._git(project, 'init', '--quiet')
    for name, text in {'a.txt': 'original\n', 'b.txt': 'original b\n', 'deleted.txt': 'delete me\n'}.items():
        (project / name).write_text(text)
    tasks._git(project, 'add', '-A')
    tasks._git(project, 'commit', '-qm', 'Initial')
    parent = db.create_session('Resolution', 'codex', str(project), '', '', '#e0784f', 'workspace-write')
    subdir = project / 'nested "Main"'
    subdir.mkdir()
    alias = db.create_session('Same project', 'codex', str(subdir), '', '', '#e0784f', 'workspace-write')
    with patch.object(runner.SessionHub, '_start_turn', start):
        rows = [await tasks.create(pid, {'prompt': 'Feature ' + name, 'request_id': name})
                for pid, name in ((parent, 'A'), (parent, 'B'), (alias, 'C'))]
        a, b, c = [row['id'] for row in rows]
        ap, bp, cp = [Path(row['cwd']) for row in rows]
        for sid, path, name in zip((a, b, c), (ap, bp, cp), ('A', 'B', 'C')):
            (path / 'a.txt').write_text(name + '\n')
            (path / ('new-' + name)).write_text(name + '\n')
            finish(sid)
        # Staged work must survive resolution preparation byte for byte.
        tasks._git(bp, 'add', '--', 'new-B')
        index = (bp / '.git' / 'index').read_bytes()
        main_index = (project / '.git' / 'index').read_bytes()
        reviews = [await tasks.review(pid, sid) for pid, sid in ((parent, a), (parent, b), (alias, c))]
        old_b = tasks.record(b)
        token = reviews[1]['token']
        users = lambda sid: len([row for row in db.get_events(sid) if row['kind'] == 'user'])
        for value in ('true', 1, None, [], {}):
            await rejected(tasks.review(parent, b, token, value), 'true or false')
        (project / 'a.txt').write_text('drift\n')
        await rejected(tasks.review(parent, b, token), 'patch')
        assert tasks.record(b) == old_b and users(b) == 1
        (bp / 'new-B').write_text('changed since review\n')
        await rejected(tasks.review(parent, b, token, True), 'review them again')
        (bp / 'new-B').write_text('B\n')
        runner.hub(parent).status = 'running'
        await rejected(tasks.review(parent, b, token, True), 'idle')
        runner.hub(parent).status = 'idle'
        # A refused engine dispatch rolls the baseline back. The same review
        # can retry even if Main has drifted again since its failed snapshot.
        with patch.object(runner.hub(b), 'send_message', return_value={'error': 'Engine unavailable'}):
            await rejected(tasks.review(parent, b, token, True), 'Engine unavailable')
        assert tasks.record(b) == old_b and users(b) == 1
        assert tasks._git(bp, 'rev-parse', 'refs/puppy/base').decode().strip() == old_b['base']
        (project / 'a.txt').write_text('different drift\n')
        with patch.object(runner.hub(b), 'send_message', return_value={'error': 'Engine unavailable'}):
            await rejected(tasks.review(parent, b, token, True), 'Engine unavailable')
        assert tasks.record(b) == old_b
        (project / 'a.txt').write_text('original\n')
        (project / 'b.txt').write_text('Main uncommitted change\n')
        (project / 'main-only').write_text('Main addition\n')
        (project / 'deleted.txt').unlink()
        original_git = tasks._git
        def fatal_git(cwd, *args, **kwargs):
            if args[:2] == ('apply', '--check'):
                raise tasks.GitError('Invalid patch', 128)
            return original_git(cwd, *args, **kwargs)
        with patch.object(tasks, '_git', fatal_git):
            await rejected(tasks.review(parent, b, token, True), 'Invalid patch')
        assert users(b) == 1
        # Hold A inside its project lock; both same-parent B and other-parent C
        # must wait, then capture A's applied result instead of racing it.
        loop = asyncio.get_running_loop()
        applying, release = asyncio.Event(), threading.Event()
        def slow_git(cwd, *args, **kwargs):
            if str(cwd) == str(project) and args[:2] == ('apply', '--binary'):
                loop.call_soon_threadsafe(applying.set)
                assert release.wait(10)
            return original_git(cwd, *args, **kwargs)
        with patch.object(tasks, '_git', slow_git):
            first = asyncio.create_task(tasks.review(parent, a, reviews[0]['token'], True))
            try:
                await asyncio.wait_for(applying.wait(), 5)
                second = asyncio.create_task(tasks.review(parent, b, token, True))
                third = asyncio.create_task(tasks.review(alias, c, reviews[2]['token'], True))
                await asyncio.sleep(.05)
                assert not second.done() and not third.done()
            finally:
                release.set()
            ar, br, cr = await asyncio.gather(first, second, third)
        assert ar['applied'] and not ar.get('resolving')
        assert br['resolving'] and cr['resolving'] and not br['applied'] and not cr['applied']
        assert users(a) == 1 and users(b) == users(c) == 2
        assert (project / 'a.txt').read_text() == 'A\n'
        assert not (project / 'new-B').exists() and not (project / 'new-C').exists()
        assert (bp / 'a.txt').read_text() == 'B\n' and (bp / '.git' / 'index').read_bytes() == index
        for sid, path, before in ((b, bp, reviews[1]), (c, cp, reviews[2])):
            ref = 'refs/puppy/resolve/' + before['token']
            assert tasks._git(path, 'show', ref + '/main:a.txt') == b'A\n'
            assert tasks._git(path, 'show', ref + '/main:b.txt') == b'Main uncommitted change\n'
            assert tasks._git(path, 'show', ref + '/task:a.txt') == (b'B\n' if sid == b else b'C\n')
            assert tasks._git(path, 'show', ref + '/base:a.txt') == b'original\n'
            assert tasks._git(path, 'remote').strip() == b''
            prompt = runner.hub(sid)._active_prompt_text
            assert ref in prompt and 'must review again' in prompt
            assert_main_inspection(prompt, project)
            assert 'rather than changing the pinned review baseline' in prompt
            assert_main_inspection(tasks.guidance(sid), project if sid == b else subdir)
        await rejected(tasks.review(parent, b, token, True), 'finish')
        # A failed/stopped resolution never applies or starts another prompt.
        finish(b, 'Needs more work', 'error')
        assert users(b) == 2 and (project / 'a.txt').read_text() == 'A\n'
        await rejected(tasks.review(parent, b, token, True), 'review them again')
        def reconcile(sid, path, merged, name):
            # Simulate the agent integrating the supplied Main snapshot and
            # reapplying its intent, including a staged file and Main deletes.
            tasks._git(path, 'restore', '--source', tasks.record(sid)['base'], '--worktree', '--', '.')
            (path / 'a.txt').write_text(merged + '\n')
            (path / ('new-' + name)).write_text(name + '\n')
            finish(sid, 'Resolved and checked')
        reconcile(b, bp, 'A+B', 'B')
        reconcile(c, cp, 'A+C', 'C')
        new_b, new_c = await tasks.review(parent, b), await tasks.review(alias, c)
        assert new_b['token'] != token and 'b.txt' not in new_b['files'] and 'deleted.txt' not in new_b['files']
        assert 'main-only' not in new_b['files'] and 'new-B' in new_b['files']
        await tasks.review(parent, b, new_b['token'])
        # C resolved against A, but B landed first. Its next explicit apply
        # takes a fresh snapshot and starts exactly one further resolution.
        cr = await tasks.review(alias, c, new_c['token'], True)
        assert cr['resolving'] and users(c) == 3
        assert tasks._git(cp, 'show', tasks.record(c)['base'] + ':a.txt') == b'A+B\n'
        reconcile(c, cp, 'A+B+C', 'C')
        await tasks.review(alias, c, (await tasks.review(alias, c))['token'])
        assert (project / 'a.txt').read_text() == 'A+B+C\n'
        assert all((project / ('new-' + name)).is_file() for name in ('A', 'B', 'C'))
        assert (project / 'b.txt').read_text() == 'Main uncommitted change\n'
        assert not (project / 'deleted.txt').exists()
        assert (project / '.git' / 'index').read_bytes() == main_index
        blob = tasks._git(bp, 'rev-parse', old_b['base'] + ':a.txt').decode().strip()
        tasks._git(bp, 'update-index', '--index-info', data=(
            '0 {0}\ta.txt\n100644 {1} 1\ta.txt\n100644 {1} 2\ta.txt\n'.format('0' * len(blob), blob)).encode())
        await rejected(tasks.review(parent, b), 'unresolved Git conflicts')
        tasks.validate_persisted(db.connect())
    print('PASS: opt-in conflict turns, snapshot preservation, refusal rollback, stale/duplicate guards, ordered cross-parent applies and repeated Main drift')


async def fold_flow(parent):
    """Removing a task folds its condensed conversation into Main by choice."""
    from puppy import handoff, search, web
    a = await tasks.create(parent, {'prompt': 'Fold me', 'request_id': 'fold-a'})
    aid, ap = a['id'], Path(a['cwd'])
    db.add_event(aid, 'thinking', {'text': 'private reasoning'})
    db.add_event(aid, 'tool_use', {'tool': 'Bash', 'tool_use_id': 't1',
                                   'input': {'command': 'echo hi', 'description': 'say hi'}})
    db.add_event(aid, 'tool_result', {'tool_use_id': 't1', 'content': 'hi from the shell'})
    db.add_event(aid, 'side_question', {'request_id': 'q1', 'question': 'why echo?'})
    db.add_event(aid, 'side_question_result', {'request_id': 'q1', 'ok': True, 'text': 'because'})
    (ap/'folded.txt').write_text('folded change\n')
    finish(aid, 'Implemented folding.')
    review = await tasks.review(parent, aid)
    await tasks.review(parent, aid, review['token'])
    applied = db.get_events(parent, limit=1)[0]['data']
    assert applied['subtype'] == 'session_task' and 'folded.txt' in applied['files'], applied
    (ap/'later.txt').write_text('never applied\n')
    # A file the task's agent shared from its own copy moves to Main with
    # the fold, so the archive's links keep working in Main's view.
    from puppy import shared_files
    (ap/'model.stl').write_bytes(b'solid fold\n')
    share = shared_files.share(aid, 'model.stl')
    (ap/'model.stl').unlink()
    result = await tasks.remove(parent, aid, True)
    assert result['folded'] is True and isinstance(result['seq'], int) and result['workspace_removed']
    assert tasks.record(aid) is None and db.get_session(aid) is None and not ap.exists()
    assert share['id'] in {item['id'] for item in shared_files.shared(parent)}
    assert shared_files.shared(aid) == []
    archive = db.get_events(parent, limit=1)[0]
    d = archive['data']
    assert archive['seq'] == result['seq'] and archive['kind'] == 'info'
    assert d['subtype'] == tasks.ARCHIVE_SUBTYPE and d['task_id'] == aid and d['name'] == a['name']
    assert d['text'].startswith('Task folded into Main: ') and d['prompt'] == 'Fold me'
    assert d['state'] == 'applied' and d['outcome'] == 'ok' and d['applied_at'] and d['folded_at']
    kinds = [e['kind'] for e in d['entries']]
    assert kinds == ['user', 'tool', 'aside', 'aside_answer', 'assistant'], kinds
    assert d['entries'][1] == {'kind': 'tool', 'ts': d['entries'][1]['ts'], 'tool': 'Bash', 'text': 'echo hi'}
    assert d['entries'][-1]['text'] == 'Implemented folding.' and d['turns'] == 1
    serialized = json.dumps(d)
    assert 'private reasoning' not in serialized and 'hi from the shell' not in serialized
    assert d['applied_files'] == 'A\tfolded.txt' and d['unapplied_files'] == 'A\tlater.txt', (d['applied_files'], d['unapplied_files'])
    assert d['summary'] == 'Implemented folding.'
    # Search indexes the condensed conversation under Main; the handoff and
    # cross-session reads render the same archive; Main's undo scan skips it.
    doc = search._event_doc('info', d)
    assert doc[0] == 'info' and all(part in doc[1] for part in ('Implemented folding.', 'why echo?', 'echo hi', 'folded.txt'))
    assert 'private reasoning' not in tasks.archive_text(d)
    text = handoff._fmt(archive)
    assert 'folded task' in text and 'applied to Main' in text and 'folded.txt' in text and 'Implemented folding.' in text
    assert runner.hub(parent)._recent_turns(1)[0]['kind'] == 'prompt'
    # The per-turn digest is off by default; on, the newest archives are named.
    assert a['name'] not in tasks.guidance(parent)
    assert runner.session_payload(db.get_session(parent))['tasks_digest'] is False
    await tasks.set_digest(parent, True)
    digest = tasks.guidance(parent)
    assert a['name'] in digest and 'applied to Main' in digest and 'Implemented folding.' in digest
    assert 'not new instructions' in digest
    assert runner.session_payload(db.get_session(parent))['tasks_digest'] is True
    assert next(s for s in runner.sessions_payload()['sessions'] if s['id'] == parent)['tasks_digest'] is True
    await tasks.set_digest(parent, False)
    assert a['name'] not in tasks.guidance(parent) and db.meta_get(tasks.DIGEST_PREFIX + str(parent)) is None
    await rejected(tasks.set_digest(parent, 'yes'), 'true or false')
    # An archive that was already written is found again, never duplicated:
    # a failed deletion leaves the task beside its archive for a retry.
    b = await tasks.create(parent, {'prompt': 'Fold twice', 'request_id': 'fold-b'})
    finish(b['id'], 'Broke.', status='error')
    before = len(tasks.folded(parent, 64))
    with patch.object(web, 'remove_session', side_effect=OSError('disk full')):
        try:
            await tasks.remove(parent, b['id'], True)
        except OSError:
            pass
        else:
            raise AssertionError('deletion failure must surface')
    assert len(tasks.folded(parent, 64)) == before + 1 and tasks.record(b['id'])
    assert not tasks._busy_roots, 'a failed removal must release the task copy'
    result = await tasks.remove(parent, b['id'], True)
    assert len(tasks.folded(parent, 64)) == before + 1 and tasks.record(b['id']) is None
    newest = tasks.folded(parent, 1)[0]
    assert newest['task_id'] == b['id'] and newest['state'] == 'failed' and result['seq'] == newest['seq']
    assert newest['applied_files'] == '' and newest['unapplied_files'] == ''
    await tasks.set_digest(parent, True)
    assert 'failed' in tasks.guidance(parent) and 'Broke.' in tasks.guidance(parent)
    await tasks.set_digest(parent, False)
    # Declining the fold removes the conversation outright.
    c = await tasks.create(parent, {'prompt': 'Discard me', 'request_id': 'fold-c'})
    finish(c['id'])
    (Path(c['cwd'])/'gone.stl').write_bytes(b'solid gone\n')
    discarded = shared_files.share(c['id'], 'gone.stl')
    (Path(c['cwd'])/'gone.stl').unlink()
    result = await tasks.remove(parent, c['id'], False)
    assert result['folded'] is False and result['seq'] is None
    assert discarded['id'] not in {item['id'] for item in shared_files.shared(parent)}
    assert not (Path(config.DATA_DIR).resolve()/'uploads'/str(c['id'])).exists()
    assert len(tasks.folded(parent, 64)) == before + 1 and tasks.record(c['id']) is None
    # Blockers: a running task, a foreign parent, and a busy copy.
    busy = await tasks.create(parent, {'prompt': 'Busy', 'request_id': 'fold-d'})
    await rejected(tasks.remove(parent, busy['id'], True), 'Stop the task')
    await rejected(tasks.remove(parent + 1000, busy['id'], True), 'belong')
    finish(busy['id'])
    tasks._busy_roots.add(str(Path(busy['cwd']).resolve()))
    await rejected(tasks.remove(parent, busy['id'], True), 'using')
    tasks._busy_roots.clear()
    await rejected(tasks.set_digest(busy['id'], True), 'main session')
    # The ledger is exact: a wrong marker, a task child or an unknown session
    # is refused at startup and on read; deleting a session clears its marker.
    db.meta_set(tasks.DIGEST_PREFIX + str(parent), 'yes')
    for call in (lambda: tasks.validate_persisted(db.connect()), lambda: tasks.digest_enabled(parent),
                 lambda: tasks.digest_ids()):
        try:
            call()
        except tasks.TaskError as error:
            assert 'digest' in str(error)
        else:
            raise AssertionError('wrong digest marker accepted')
    db.meta_apply(delete_keys=(tasks.DIGEST_PREFIX + str(parent),))
    for key in (tasks.DIGEST_PREFIX + str(busy['id']), tasks.DIGEST_PREFIX + '999999'):
        db.meta_set(key, True)
        try:
            tasks.validate_persisted(db.connect())
        except tasks.TaskError as error:
            assert 'digest' in str(error)
        else:
            raise AssertionError('misplaced digest marker accepted: ' + key)
        db.meta_apply(delete_keys=(key,))
    tasks.validate_persisted(db.connect())
    await tasks.remove(parent, busy['id'], False)
    throwaway = db.create_session('Digest cleanup', 'codex', str(ROOT), '', '', '#e0784f', 'workspace-write')
    await tasks.set_digest(throwaway, True)
    db.delete_session(throwaway)
    assert db.meta_get(tasks.DIGEST_PREFIX + str(throwaway)) is None
    print('PASS: fold on removal, condensed archive, search/handoff faces, digest toggle, idempotent retry, blockers and ledger validation')


async def actual_runner(parent):
    from puppy.drivers.base import Driver
    class ScriptDriver(Driver):
        key = "codex"
        label = "Script driver"
        binary = sys.executable
        def build_cmd(self, session, first_turn, prompt, pinned_id, **kwargs):
            assert "isolated project copy" in kwargs["system_prompt"]
            assert_main_inspection(kwargs['system_prompt'], db.get_session(parent)['cwd'])
            if 'Resolve conflicts for' in prompt:
                assert not first_turn and session['native_session_id'] == 'test-native-task'
                assert_main_inspection(prompt, db.get_session(parent)['cwd'])
            if prompt in ('Continue after refresh', 'Continue once more'):
                assert not first_turn and session['native_session_id'] == 'test-native-task'
                assert ('refreshed from Main' in kwargs['system_prompt']) == (prompt == 'Continue after refresh')
                assert (Path(session['cwd']) / 'runner-refresh').read_text() == 'Main advanced during discussion\n'
            return [sys.executable, "-c", "import json,time; time.sleep(" + ("3" if "Stop me" in prompt else ".4") + "); print(json.dumps({'a':'native_id','id':'test-native-task'})); print(json.dumps({'a':'event','kind':'assistant','data':{'text':'Actual runner finished'}})); print(json.dumps({'a':'result','data':{'ok':True}}))"]
        def parse_line(self, line, ctx):
            return [json.loads(line)]
    with patch.object(runner, "get_driver", return_value=ScriptDriver()):
        a = await tasks.create(parent, {"prompt":"Real runner A", "request_id":"runner-a"})
        b = await tasks.create(parent, {"prompt":"Real runner B", "request_id":"runner-b"})
        assert runner.hub(a['id']).status == runner.hub(b['id']).status == 'running'
        await asyncio.gather(runner.hub(a['id']).turn_task, runner.hub(b['id']).turn_task)
        for row in (a,b):
            assert tasks.public(row['id'])['state'] == 'ready', db.get_events(row['id'])
            assert tasks.public(row['id'])['summary'] == 'Actual runner finished'
        project = Path(db.get_session(parent)['cwd'])
        (project / 'runner-refresh').write_text('Main advanced during discussion\n')
        assert (await tasks.refresh(parent, a['id']))['refreshed']
        for prompt in ('Continue after refresh', 'Continue once more'):
            assert not runner.hub(a['id']).send_message(prompt).get('error')
            await runner.hub(a['id']).turn_task
            assert tasks.public(a['id'])['state'] == 'ready', db.get_events(a['id'])
        (Path(a['cwd']) / 'runner-conflict').write_text('task addition\n')
        (project / 'runner-conflict').write_text('Main addition\n')
        review = await tasks.review(parent, a['id'])
        response = await tasks.review(parent, a['id'], review['token'], True)
        assert response['resolving']
        await runner.hub(a['id']).turn_task
        assert tasks.public(a['id'])['state'] == 'ready', db.get_events(a['id'])
        assert len([row for row in db.get_events(a['id']) if row['kind'] == 'user']) == 4
        assert (project / 'runner-conflict').read_text() == 'Main addition\n'
        (project / 'runner-conflict').unlink()
        slow = await tasks.create(parent, {"prompt":"Stop me", "request_id":"stop-runner"})
        fast = await tasks.create(parent, {"prompt":"Keep working", "request_id":"keep-runner"})
        slow_hub, fast_hub = runner.hub(slow['id']), runner.hub(fast['id'])
        await asyncio.sleep(.1)
        await slow_hub.interrupt()
        await asyncio.gather(slow_hub.turn_task, fast_hub.turn_task)
        assert tasks.public(slow['id'])['state'] == 'stopped'
        assert tasks.public(fast['id'])['state'] == 'ready'
    print('PASS: real concurrent runner lifecycle, native history on conflict follow-ups, task guidance and independent Stop')


async def toggle_api(app, parent, child):
    from aiohttp.test_utils import TestClient, TestServer
    # Exercise real routes/middleware without starting external engine probes.
    app.on_startup.clear()
    app.on_shutdown.clear()
    app.cleanup_ctx.clear()
    client = TestClient(TestServer(app), headers={'X-Puppy-Token': config.get('auth.api_token')})
    await client.start_server()
    empty = db.create_session('Toggle only', 'codex', str(ROOT), '', '', '#e0784f', 'workspace-write')
    route = '/api/sessions/' + str(empty)
    try:
        assert 'session-tasks-toggle' in app['puppy_capabilities']
        assert 'session-task-config' in app['puppy_capabilities']
        assert 'session-task-conflict-resolution' in app['puppy_capabilities']
        assert 'session-task-refresh' in app['puppy_capabilities']
        assert 'session-task-fold' in app['puppy_capabilities']
        assert 'session-task-from-commit' in app['puppy_capabilities']
        await configured_creation_api(client, parent)
        await resolution_api(client, parent)
        await remove_api(client, app, parent)
        await busy_creation_api(client, app)
        await paused_main_api(client, app)
        for value in (None, 'true', 0, 1, [], {}):
            response = await client.patch(route, json={'tasks_digest': value})
            assert response.status == 400, await response.text()
        response = await client.patch(route, json={'tasks_digest': True, 'name': 'Wrong'})
        assert response.status == 400 and db.get_session(empty)['name'] == 'Toggle only'
        with patch.object(runner.hub(empty), 'broadcast') as broadcast:
            response = await client.patch(route, json={'tasks_digest': True})
            data = await response.json()
            assert response.status == 200 and data['session']['tasks_digest'] is True, data
            assert broadcast.call_args[0][0]['session']['tasks_digest'] is True
        assert (await (await client.get(route)).json())['session']['tasks_digest'] is True
        listed = (await (await client.get('/api/sessions')).json())['sessions']
        assert next(s for s in listed if s['id'] == empty)['tasks_digest'] is True
        assert next(s for s in listed if s['id'] == parent)['tasks_digest'] is False
        response = await client.patch('/api/sessions/' + str(child), json={'tasks_digest': True})
        assert response.status == 409 and 'main session' in (await response.json())['error']
        response = await client.patch(route, json={'tasks_digest': False})
        assert response.status == 200 and (await response.json())['session']['tasks_digest'] is False
        assert db.meta_get(tasks.DIGEST_PREFIX + str(empty)) is None
        for value in (None, 'false', 0, 1, [], {}):
            response = await client.patch(route, json={'tasks_enabled': value})
            assert response.status == 400, await response.text()
        response = await client.patch(route, json={'tasks_enabled': False, 'name': 'Wrong'})
        assert response.status == 400 and db.get_session(empty)['name'] == 'Toggle only'
        # Main may still be running; only task conversations are blockers.
        runner.hub(empty).status = 'running'
        with patch.object(runner.hub(empty), 'broadcast') as broadcast:
            response = await client.patch(route, json={'tasks_enabled': False})
            data = await response.json()
            assert response.status == 200 and data['session']['tasks_enabled'] is False, data
            assert broadcast.call_args[0][0]['session']['tasks_enabled'] is False
        runner.hub(empty).status = 'idle'
        assert (await (await client.get(route)).json())['session']['tasks_enabled'] is False
        listed = (await (await client.get('/api/sessions')).json())['sessions']
        assert next(s for s in listed if s['id'] == empty)['tasks_enabled'] is False
        assert next(s for s in listed if s['id'] == parent)['tasks_enabled'] is True
        response = await client.post(route + '/tasks', json={'prompt': 'Blocked', 'request_id': 'disabled'})
        assert response.status == 409 and 'disabled' in (await response.json())['error']
        # Status-bar visibility is independent and does not re-enable Tasks.
        response = await client.patch(route, json={'show_meta': False})
        assert response.status == 200 and (await response.json())['session']['tasks_enabled'] is False
        response = await client.patch(route, json={'tasks_enabled': True})
        data = await response.json()
        assert data['session']['tasks_enabled'] is True and data['session']['show_meta'] is False
        assert db.meta_get(tasks.DISABLED_PREFIX + str(empty)) is None
        # The status bar is the session's setting: a task's list row and
        # payload say what Main's says, a write aimed at the task is refused,
        # and Main's toggle turns every task row with it. The task's own
        # column is never read, so a stale value there changes nothing.
        task_route = '/api/sessions/' + str(child)
        main_route = '/api/sessions/' + str(parent)
        listed_show = lambda rows, sid: next(s for s in rows if s['id'] == sid)['show_meta']
        async def shown():
            rows = (await (await client.get('/api/sessions')).json())['sessions']
            single = (await (await client.get(task_route)).json())['session']['show_meta']
            return listed_show(rows, parent), listed_show(rows, child), single
        assert await shown() == (True, True, True)
        response = await client.patch(task_route, json={'show_meta': False})
        assert response.status == 409 and 'main session' in (await response.json())['error']
        assert db.get_session(child)['show_meta'] == 1 and await shown() == (True, True, True)
        with patch.object(runner.hub(parent), 'broadcast') as broadcast:
            response = await client.patch(main_route, json={'show_meta': False})
            assert response.status == 200 and (await response.json())['session']['show_meta'] is False
            assert broadcast.call_args[0][0]['session']['show_meta'] is False
        assert db.get_session(child)['show_meta'] == 1 and await shown() == (False, False, False)
        assert runner.session_payload(db.get_session(child))['show_meta'] is False
        db.touch_session(child, show_meta=0)
        response = await client.patch(main_route, json={'show_meta': True})
        assert response.status == 200 and await shown() == (True, True, True)
        assert runner.session_payload(db.get_session(child))['show_meta'] is True
        db.touch_session(child, show_meta=1)
        # Finished/hidden, running, queued, and held children all block it.
        hub = runner.hub(child)
        for status, queue, held in [('idle', [], []), ('running', [], []),
                                     ('idle', ['Later'], []), ('idle', [], ['Held'])]:
            hub.status, hub.queue, hub.held = status, queue, held
            response = await client.patch('/api/sessions/' + str(parent), json={'tasks_enabled': False})
            assert response.status == 409 and 'Remove all' in (await response.json())['error']
            assert tasks.enabled(parent)
        hub.status, hub.queue, hub.held = 'idle', [], []
        response = await client.patch('/api/sessions/' + str(child), json={'tasks_enabled': False})
        assert response.status == 409
        await tasks.set_enabled(empty, False)
        await tasks.set_digest(empty, True)
        tasks.validate_persisted(db.connect())
    finally:
        runner.drop_hub(empty)
        db.delete_session(empty)
        assert db.meta_get(tasks.DISABLED_PREFIX + str(empty)) is None
        assert db.meta_get(tasks.DIGEST_PREFIX + str(empty)) is None
        await client.close()
    print('PASS: ' + app['puppy_role'] + ' task toggle, broadcasts, per-session persistence, blockers and validation')


async def remove_api(client, app, parent):
    """The fold route on either runtime: choice validation, the snapshot gate,
    the archive row, and a deleted task that cannot be removed twice."""
    with patch.object(runner.SessionHub, '_start_turn', start):
        response = await client.post('/api/sessions/{}/tasks'.format(parent),
                                     json={'prompt': 'Fold over HTTP', 'request_id': 'fold-http'})
        data = await response.json()
        assert response.status == 200, data
        tid = data['session']['id']
        finish(tid, 'Done over HTTP.')
        route = '/api/sessions/{}/tasks/{}/remove'.format(parent, tid)
        response = await client.post(route, json={'fold': 'yes'})
        assert response.status == 409 and 'true or false' in (await response.json())['error']
        response = await client.post(route, data=b'not json')
        assert response.status == 409
        # The console's state-change guard freezes every mutation while a
        # snapshot runs; the headless backend relies on the route's own check.
        app['puppy_snapshot_busy'] = 'export'
        response = await client.post(route, json={'fold': True})
        status, wording = (503, 'in progress') if app['puppy_role'] == 'full' else (409, 'snapshot')
        assert response.status == status and wording in (await response.json())['error'], \
            (app['puppy_role'], response.status, await response.text())
        app['puppy_snapshot_busy'] = None
        assert tasks.record(tid) is not None
        assert (await client.post('/api/sessions/{}/tasks/{}/remove'.format(parent + 1000, tid),
                                  json={'fold': True})).status == 404
        before = len(tasks.folded(parent, 64))
        response = await client.post(route, json={'fold': True})
        data = await response.json()
        assert response.status == 200 and data['folded'] is True and isinstance(data['seq'], int), data
        archives = tasks.folded(parent, 64)
        assert len(archives) == before + 1 and archives[0]['task_id'] == tid and archives[0]['seq'] == data['seq']
        assert archives[0]['summary'] == 'Done over HTTP.' and archives[0]['state'] == 'ready'
        assert (await client.get('/api/sessions/{}'.format(tid))).status == 404
        assert (await client.post(route, json={'fold': True})).status == 409
        assert len(tasks.folded(parent, 64)) == before + 1
    print('PASS: ' + app['puppy_role'] + ' fold route validation, snapshot gate, archive row and single removal')


def committed_project(name):
    """A scratch repository whose one commit is all it holds."""
    project = ROOT / name
    project.mkdir()
    tasks._git(project, 'init', '--quiet')
    (project / 'a.txt').write_text('committed a\n')
    tasks._git(project, 'add', '-A')
    tasks._git(project, 'commit', '-qm', 'Initial')
    return project


def drop_tasks(ids):
    for tid in ids:
        runner.hub(tid).status = 'idle'
        workspaces.remove_temporary(db.get_session(tid))
        runner.drop_hub(tid)
        db.delete_session(tid)


async def creation_progress():
    """What a new task's preparation says, step by step, for the dialog that
    waits for it: git's own clone progress read from its real output, then
    the steps of a creation from working files and from the last commit."""
    read = tasks._clone_progress
    enumerated = "Cloning into 'x'...\nremote: Enumerating objects: 14554, done.        \n"
    assert read("") is None and read("Cloning into 'x'...\n") is None
    assert read(enumerated) == ("Reading Main's Git history", "14,554 objects")
    assert read(enumerated + "remote: Counting objects:  12% (1747/14554)        \r") == \
        ("Reading Main's Git history", "12%")
    assert read("remote: Compressing objects:  45% (3495/7767)        \r") == \
        ("Packing Main's Git history", "4,272 left of 7,767 objects")
    # a line still being written leaves the one before it standing
    assert read("remote: Compressing objects:  45% (3495/7767)        \rremote: Compressing objects:  46% (35") == \
        ("Packing Main's Git history", "4,272 left of 7,767 objects")
    packed = "remote: Total 14554 (delta 9942), reused 8412 (delta 5576), pack-reused 0 (from 0)        \n"
    assert read("remote: Compressing objects: 100% (7767/7767), done.        \n" + packed) == \
        ("Packing Main's Git history", "0 left of 7,767 objects")
    assert read(packed + "Receiving objects:  70% (10188/14554), 76.05 MiB | 8.10 MiB/s   \r") == \
        ("Copying Main's Git history", "70% · 76.05 MiB")
    assert read("Receiving objects:   1% (2/150)\r") == ("Copying Main's Git history", "1%")
    assert read("Resolving deltas:  80% (7953/9942)\r") == ("Checking the copied history", "80%")
    assert read("Checking objects: 100% (32768/32768), done.\n") == ("Checking the copied history", "100%")
    assert read("Updating files:  40% (1284/3210)\r") == \
        ("Checking out Main's last commit", "1,284 of 3,210 files")
    # a failure says what went wrong, without the progress made before it
    assert tasks._clone_error(enumerated + "remote: Compressing objects:  45% (3495/7767)        \r" + packed +
                              "error: file write error: No space left on device\nfatal: index-pack failed\n") == \
        "error: file write error: No space left on device\nfatal: index-pack failed"

    project = committed_project('progress-project')
    parent = db.create_session('Progress', 'codex', str(project), '', '', '#e0784f', 'workspace-write')
    said, created = [], []
    real = tasks.operations.report

    def listen(phase, detail=''):
        said.append((phase, detail))
        real(phase, detail)

    def steps():
        order = []
        for phase, _detail in said:
            if not order or order[-1] != phase:
                order.append(phase)
        said.clear()
        return order

    ahead = ["Waiting for this session's other task work", "Checking Codex's models", "Checking Main's repository"]
    # however much of itself a tiny clone had time to say
    cloning = set(tasks.CLONE_PHASES.values())
    try:
        with patch.object(runner.SessionHub, '_start_turn', start), patch.object(tasks.operations, 'report', listen):
            created.append((await tasks.create(parent, {'prompt': 'Idle Main', 'request_id': 'idle'}))['id'])
            counts = [detail for phase, detail in said if phase == "Copying Main's working files"]
            assert counts[0] == '{:,} files'.format(len(tasks._git(project, 'ls-files').splitlines())) and \
                re.fullmatch(r'0 of \d+ · 0\.0 MiB', counts[1]), counts
            idle = steps()
            assert idle[:4] == ahead + ["Reading Main's Git history"], idle
            assert [phase for phase in idle[3:] if phase not in cloning] == [
                "Copying Main's working files", "Recording the copy's starting point",
                "Starting the task's conversation"], idle
            runner.hub(parent).status = 'running'
            created.append((await tasks.create(parent, {'prompt': 'Busy Main', 'request_id': 'busy'}))['id'])
            busy = steps()
            assert busy[:5] == ahead + ["Checking Main for uncommitted changes", "Reading Main's Git history"], busy
            assert [phase for phase in busy[4:] if phase not in cloning] == [
                "Recording the copy's starting point", "Starting the task's conversation"], busy
    finally:
        runner.hub(parent).status = 'idle'
        for sid in created:
            runner.hub(sid).status = 'idle'
            workspaces.remove_temporary(db.get_session(sid))
            runner.drop_hub(sid)
            db.delete_session(sid)
        runner.drop_hub(parent)
        db.delete_session(parent)
    # a real clone that cannot be made carries git's reason alone
    taken = ROOT / 'taken'
    taken.mkdir()
    (taken / 'file').write_text('in the way')
    try:
        tasks._copy_project(str(project), str(taken))
    except tasks.GitError as error:
        assert str(error).startswith('fatal: destination path') and 'Cloning' not in str(error), str(error)
    else:
        raise AssertionError('a clone into a used folder must fail')
    print("PASS: a new task's preparation says each step, git's clone in its own figures, and a failed clone its reason alone")


async def leave_uncommitted_creation():
    """Beside a working turn, a dirty work tree's refusal names its changes
    and the last commit; with leave_uncommitted the task starts from that
    commit without them. Main's work stays untouched, both conversations say
    what the copy lacks, the task's first guidance tells its agent, a commit
    Main makes while the copy is prepared is the one named, and the task's
    changes apply to Main beside the changes it never saw."""
    project = committed_project('leave-project')
    (project / 'b.txt').write_text('committed b\n')
    tasks._git(project, 'add', '-A')
    tasks._git(project, 'commit', '-qm', 'Second commit')
    branch = tasks._git(project, 'symbolic-ref', '--short', 'HEAD').decode().strip()
    short = lambda: tasks._git(project, 'log', '-1', '--format=%h').decode().strip()
    parent = db.create_session('Leave project', 'codex', str(project), '', '', '#e0784f', 'workspace-write')
    hub, created = runner.hub(parent), []
    copy_project = tasks._copy_project

    async def create(key, **extra):
        started = {}
        row = await tasks.create(parent, dict({'prompt': 'Task ' + key, 'request_id': key}, **extra),
                                 started=started)
        created.append(row['id'])
        return row['id'], Path(row['cwd']), started

    def main_row(tid):
        rows = [row for row in db.get_events(parent, limit=50)
                if row['kind'] == 'info' and row['data'].get('task_id') == tid]
        return rows[-1]['data']['text']

    try:
        with patch.object(runner.SessionHub, '_start_turn', start):
            hub.status = 'running'
            (project / 'a.txt').write_text('uncommitted a\n')
            (project / 'staged.txt').write_text('staged\n')
            tasks._git(project, 'add', 'staged.txt')
            (project / 'new.txt').write_text('untracked\n')
            first = short()
            # the refusal names what Main holds and where the task would start
            try:
                await tasks.create(parent, {'prompt': 'Task dirty', 'request_id': 'dirty'})
            except tasks.UncommittedChanges as error:
                assert error.details == {'changes': 3, 'branch': branch, 'staged': 1, 'unstaged': 1,
                                         'untracked': 1, 'conflicts': 0, 'commit': first,
                                         'subject': 'Second commit'}, error.details
                assert 'it has uncommitted changes; try again when it is idle, or once they are ' \
                    'committed' in str(error)
            else:
                raise AssertionError('a dirty project beside a turn was not refused')
            await rejected(create('bad', leave_uncommitted='yes'), 'leave_uncommitted must be true or false')
            assert not created and not tasks._busy_roots
            tid, copy, started = await create('leave', leave_uncommitted=True)
            assert (copy / 'a.txt').read_text() == 'committed a\n'
            assert (copy / 'b.txt').read_text() == 'committed b\n'
            assert not (copy / 'staged.txt').exists() and not (copy / 'new.txt').exists()
            assert tasks._git(copy, 'status', '--porcelain') == b''
            # Main's work is exactly as it was
            assert (project / 'a.txt').read_text() == 'uncommitted a\n' and (project / 'new.txt').exists()
            assert tasks._git(project, 'diff', '--cached', '--name-only') == b'staged.txt\n'
            assert started == {'commit': first, 'subject': 'Second commit', 'left_out': 3,
                               'kinds': '1 staged, 1 unstaged, 1 untracked'}, started
            # both conversations say so, the task's ahead of its prompt
            rows = db.get_events(tid, limit=10)
            assert [row['kind'] for row in rows] == ['info', 'user'], rows
            assert rows[0]['data'] == {'subtype': 'session_task', 'task_id': tid, 'text':
                "Started from Main's last commit: " + first + " Second commit · Main's 3 uncommitted "
                "changes are not in this copy"}, rows[0]['data']
            assert main_row(tid).endswith(' · from the last commit ' + first +
                                          ", without Main's 3 uncommitted changes"), main_row(tid)
            note = ("This copy starts from Main's last commit " + first + ' ("Second commit"), not from '
                    "Main's working files: a turn was working in Main, whose work tree held 3 "
                    "uncommitted changes (1 staged, 1 unstaged, 1 untracked) that are not in this copy.")
            assert tasks.record(tid)['context'].startswith(note), tasks.record(tid)['context']
            assert note in tasks.guidance(tid, first_turn=True) and note not in tasks.guidance(tid)
            # the context keeps within its bound however long Main's history
            db.add_event(parent, 'assistant', {'text': 'x' * 30000})
            long_id, _, _ = await create('long', leave_uncommitted=True)
            context = tasks.record(long_id)['context']
            assert context.startswith(note) and len(context) <= 24000 and context.endswith('x' * 100)
            # Main committing while the copy is made: that commit is named,
            # and what Main still holds is counted again
            def committing(root, path, committed=False):
                tasks._git(project, 'commit', '-qm', 'Committed meanwhile')
                return copy_project(root, path, committed)
            with patch.object(tasks, '_copy_project', committing):
                meanwhile, copy, started = await create('meanwhile', leave_uncommitted=True)
            assert started == {'commit': short(), 'subject': 'Committed meanwhile', 'left_out': 2,
                               'kinds': '1 unstaged, 1 untracked'}, started
            assert short() != first and (copy / 'staged.txt').read_text() == 'staged\n'
            # ... and nothing is named when that commit took everything
            (project / 'a.txt').write_text('committed a\n')
            (project / 'new.txt').unlink()
            (project / 'third.txt').write_text('third\n')
            tasks._git(project, 'add', 'third.txt')
            with patch.object(tasks, '_copy_project', committing):
                whole, copy, started = await create('whole', leave_uncommitted=True)
            assert started == {} and (copy / 'third.txt').exists()
            assert [row['kind'] for row in db.get_events(whole, limit=10)] == ['user']
            assert main_row(whole) == 'Task started: Task whole'
            # an idle project is copied as it stands, the choice notwithstanding
            hub.status = 'idle'
            (project / 'a.txt').write_text('uncommitted again\n')
            idle, copy, started = await create('idle', leave_uncommitted=True)
            assert started == {} and (copy / 'a.txt').read_text() == 'uncommitted again\n'
            assert [row['kind'] for row in db.get_events(idle, limit=10)] == ['user']
            # the task's changes apply beside the work it never saw; a change
            # to the same lines is a conflict, never an overwrite
            finish(tid)
            (Path(db.get_session(tid)['cwd']) / 'b.txt').write_text('task b\n')
            review = await tasks.review(parent, tid)
            await tasks.review(parent, tid, review['token'])
            assert (project / 'b.txt').read_text() == 'task b\n'
            assert (project / 'a.txt').read_text() == 'uncommitted again\n'
            finish(long_id)
            (Path(db.get_session(long_id)['cwd']) / 'a.txt').write_text('task a\n')
            review = await tasks.review(parent, long_id)
            await rejected(tasks.review(parent, long_id, review['token']), 'a.txt')
            assert (project / 'a.txt').read_text() == 'uncommitted again\n'
            # no commit at all is nothing to start from
            hub.status = 'running'
            unborn = ROOT / 'leave-unborn'
            unborn.mkdir()
            tasks._git(unborn, 'init', '--quiet')
            (unborn / 'a.txt').write_text('never committed\n')
            lonely = db.create_session('Unborn', 'codex', str(unborn), '', '', '#e0784f', 'workspace-write')
            runner.hub(lonely).status = 'running'
            try:
                await rejected(tasks.create(lonely, {'prompt': 'Unborn', 'request_id': 'unborn',
                                                     'leave_uncommitted': True}),
                               'it has uncommitted changes but no commit to start from')
            finally:
                runner.hub(lonely).status = 'idle'
                runner.drop_hub(lonely)
                db.delete_session(lonely)
            assert not tasks._busy_roots
    finally:
        hub.status, hub.queue = 'idle', []
        drop_tasks(created)
        runner.drop_hub(parent)
        db.delete_session(parent)
    print('PASS: beside a working turn a dirty project\'s refusal names its changes and last commit, and a '
          'task may start from that commit without them: Main untouched, both conversations and the '
          'task\'s first guidance told, a racing commit named and counted again, an idle project still '
          'copied whole, the task\'s changes applied beside the work it never saw, no commit refused')


async def busy_main_creation():
    """A turn working in the project, or waiting in its queue, no longer
    blocks a new task while git says the work tree has no uncommitted
    changes, whatever a remote holds: the task starts from the last commit,
    which git checks out itself, so the files the turn is writing are never
    read. Uncommitted changes - or git not answering - keep the old refusal,
    naming why."""
    from puppy import session_git
    project = committed_project('busy-project')
    (project / '.gitignore').write_text('CLAUDE.md\nbuild/\n')
    (project / 'tool.sh').write_text('#!/bin/sh\n')
    (project / 'tool.sh').chmod(0o755)
    (project / 'link').symlink_to('a.txt')
    (project / 'nested').mkdir()
    (project / 'nested' / 'b.txt').write_text('committed b\n')
    tasks._git(project, 'add', '-A')
    tasks._git(project, 'commit', '-qm', 'More')
    (project / 'CLAUDE.md').write_text('ignored notes\n')
    (project / 'build').mkdir()
    (project / 'build' / 'out').write_text('artifact\n')
    parent = db.create_session('Busy project', 'codex', str(project), '', '', '#e0784f', 'workspace-write')
    hub, created, starts = runner.hub(parent), [], []
    copy_project = tasks._copy_project

    def in_flight(root, path, committed=False):
        # the running turn writes Main's files after the look said clean
        starts.append(committed)
        if committed:
            (project / 'a.txt').write_text('edit in flight\n')
            (project / 'new.txt').write_text('new in flight\n')
        return copy_project(root, path, committed)

    def settle():
        tasks._git(project, 'checkout', '--', 'a.txt')
        (project / 'new.txt').unlink(missing_ok=True)

    async def create(key):
        try:
            row = await tasks.create(parent, {'prompt': 'Task ' + key, 'request_id': key})
        finally:
            settle()
        created.append(row['id'])
        return Path(row['cwd'])

    def mark():
        return session_git.record(str(project))

    try:
        with patch.object(runner.SessionHub, '_start_turn', start), \
                patch.object(tasks, '_copy_project', in_flight):
            hub.status = 'running'
            copy = await create('clean')
            assert starts == [True]
            assert (copy / 'a.txt').read_text() == 'committed a\n' and not (copy / 'new.txt').exists()
            assert (copy / 'nested' / 'b.txt').read_text() == 'committed b\n'
            assert os.readlink(copy / 'link') == 'a.txt' and os.access(copy / 'tool.sh', os.X_OK)
            assert (copy / 'CLAUDE.md').read_text() == 'ignored notes\n' and not (copy / 'build').exists()
            assert tasks._git(copy, 'status', '--porcelain') == b''
            assert tasks._git(copy, 'remote') == b''
            assert tasks._git(copy, 'rev-parse', 'refs/puppy/base').decode().strip() == \
                tasks.record(created[-1])['base']
            # the look is the mark's own, published like a focus refresh
            assert mark()['changes'] == 0 and mark()['unpushed'] is None
            assert not tasks._busy_roots
            # uncommitted work refuses, and the mark says so at once
            (project / 'a.txt').write_text('uncommitted\n')
            await rejected(create('dirty'), 'Main or another session is using this project and it has '
                           'uncommitted changes; try again when it is idle, or once they are committed')
            assert mark()['changes'] == 1
            (project / 'untracked.txt').write_text('new\n')
            await rejected(create('untracked'), 'it has uncommitted changes;')
            (project / 'untracked.txt').unlink()
            # only the local state counts: commits no remote holds are fine,
            # and a refusal never names them
            remote = ROOT / 'busy-remote.git'
            tasks._git(ROOT, 'init', '--quiet', '--bare', str(remote))
            tasks._git(project, 'remote', 'add', 'origin', str(remote))
            assert (await create('unpushed') / 'a.txt').read_text() == 'committed a\n'
            assert starts[-1] is True and mark()['unpushed'] == 2
            (project / 'a.txt').write_text('uncommitted\n')
            await rejected(create('both'), 'it has uncommitted changes; try again')
            # a prompt waiting in the queue is a busy project as well
            hub.status, hub.queue = 'idle', ['Later']
            await create('queued')
            assert starts[-1] is True
            (project / 'a.txt').write_text('uncommitted\n')
            await rejected(create('queued-dirty'), 'it has uncommitted changes;')
            # an idle project is still copied as it stands, uncommitted work included
            hub.queue = []
            (project / 'a.txt').write_text('uncommitted\n')
            copy = await create('idle')
            assert starts[-1] is False and (copy / 'a.txt').read_text() == 'uncommitted\n'
            # a session busy in another project is no business of this one
            elsewhere = committed_project('busy-elsewhere')
            other = db.create_session('Elsewhere', 'codex', str(elsewhere), '', '', '#e0784f', 'workspace-write')
            runner.hub(other).status = 'running'
            try:
                assert not tasks._project_busy(str(project)) and tasks._project_busy(str(elsewhere))
                assert not tasks._project_busy(str(elsewhere), exclude=other)
            finally:
                runner.hub(other).status = 'idle'
                runner.drop_hub(other)
                db.delete_session(other)
            hub.status = 'running'
            # git not answering is no answer: refused with its reason
            unchecked = {'repo': True, 'checked_at': 0, 'changes': None, 'unpushed': None,
                         'error': 'git did not answer within 30 seconds'}
            with patch.object(session_git, 'refresh', AsyncMock(return_value=unchecked)):
                await rejected(create('unchecked'), 'Main or another session is using this project; try '
                               'again when it is idle · Git could not check it for uncommitted changes: '
                               'git did not answer within 30 seconds')
            # the commit's checkout keeps the copy's bounds and symlink rule,
            # and a refused copy leaves nothing behind
            spare = set(os.listdir(workspaces.temporary_root()))
            with patch.object(tasks, 'COPY_FILES', 4):
                await rejected(create('many'), 'too many files')
            with patch.object(tasks, 'COPY_BYTES', 24):
                await rejected(create('large'), '512 MiB')
            (project / 'escape').symlink_to(str(ROOT))
            tasks._git(project, 'add', 'escape')
            tasks._git(project, 'commit', '-qm', 'Escape')
            await rejected(create('escape'), 'relative symlinks within the project: escape')
            assert set(os.listdir(workspaces.temporary_root())) == spare
            assert starts[-3:] == [True, True, True] and not tasks._busy_roots
    finally:
        hub.status, hub.queue = 'idle', []
        drop_tasks(created)
        runner.drop_hub(parent)
        db.delete_session(parent)
    print('PASS: a task starts beside a running or queued turn from a clean project\'s last commit, '
          'pushed or not (never the files in flight, notes kept, bounds and symlink rule held); '
          'uncommitted or unchecked work refuses with its cause; idle copies unchanged')


async def busy_creation_api(client, app):
    """The same over either runtime's route: a clean project's task starts
    beside a running Main, uncommitted work is refused naming it."""
    project = committed_project('busy-http-' + app['puppy_role'])
    parent = db.create_session('Busy over HTTP', 'codex', str(project), '', '', '#e0784f', 'workspace-write')
    route = '/api/sessions/{}/tasks'.format(parent)
    created = []
    try:
        with patch.object(runner.SessionHub, '_start_turn', start):
            runner.hub(parent).status = 'running'
            response = await client.post(route, json={'prompt': 'Beside a turn', 'request_id': 'busy-clean'})
            data = await response.json()
            assert response.status == 200, data
            created.append(data['session']['id'])
            assert (Path(data['session']['cwd']) / 'a.txt').read_text() == 'committed a\n'
            (project / 'a.txt').write_text('uncommitted\n')
            response = await client.post(route, json={'prompt': 'Beside a dirty turn', 'request_id': 'busy-dirty'})
            data = await response.json()
            assert response.status == 409 and 'it has uncommitted changes;' in data['error'], data
            # the refusal names the changes and the commit the console may offer
            head = tasks._git(project, 'log', '-1', '--format=%h').decode().strip()
            details = data['uncommitted']
            assert details['changes'] == 1 and details['unstaged'] == 1 and details['commit'] == head
            assert details['subject'] == 'Initial', data
            for value in ('true', 1, None, []):
                response = await client.post(route, json={'prompt': 'Beside a dirty turn', 'request_id':
                                                          'busy-dirty', 'leave_uncommitted': value})
                data = await response.json()
                assert response.status == 409 and 'leave_uncommitted must be true or false' in data['error']
                assert 'uncommitted' not in data
            response = await client.post(route, json={'prompt': 'Beside a dirty turn', 'request_id': 'busy-dirty',
                                                      'leave_uncommitted': True})
            data = await response.json()
            assert response.status == 200, data
            created.append(data['session']['id'])
            assert (Path(data['session']['cwd']) / 'a.txt').read_text() == 'committed a\n'
            assert (project / 'a.txt').read_text() == 'uncommitted\n'
    finally:
        runner.hub(parent).status = 'idle'
        drop_tasks(created)
        runner.drop_hub(parent)
        db.delete_session(parent)
    print('PASS: ' + app['puppy_role'] + ' route starts a task beside a running Main from a clean project, '
          'and from a dirty one\'s last commit once asked')


async def paused_main_api(client, app):
    """Main has two paused prompts with a model change between them."""
    project = committed_project('paused-' + app['puppy_role'])
    parent = db.create_session('Paused', 'codex', str(project), '', '', '#e0784f', 'workspace-write')
    hub = runner.hub(parent)
    route = '/api/sessions/{}/tasks'.format(parent)
    created = []
    try:
        with patch.object(runner.SessionHub, '_start_turn', start):
            hub.status = 'running'
            hub.send_message('First')
            hub.queue_config({'model': 'alternative'})
            hub.send_message('Second')
            hub.set_queue_paused(0, 'First', True)
            hub.set_queue_paused(2, 'Second', True)
            assert hub._take_next_turn() is None and hub.status == 'idle'
            key = 'session_queue.' + str(parent)
            pending = db.meta_get(key)
            assert pending['paused'] == [0, 2] and pending['queue'][1]['kind'] == 'config'
            (project / 'a.txt').write_text('local edit\n')
            response = await client.post(route, json={'prompt': 'Build', 'request_id': 'paused'})
            data = await response.json()
            assert response.status == 200, data
            sid = data['session']['id']
            created.append(sid)
            copy = Path(data['session']['cwd'])
            assert (copy / 'a.txt').read_text() == 'local edit\n'
            finish(sid)
            route += '/' + str(sid)
            (project / 'a.txt').write_text('newer edit\n')
            response = await client.post(route + '/refresh', json={})
            assert response.status == 200 and (copy / 'a.txt').read_text() == 'newer edit\n'
            (copy / 'b.txt').write_text('task edit\n')
            response = await client.post(route + '/review', json={})
            assert response.status == 200, await response.text()
            apply = {'token': (await response.json())['token']}
            # A later runnable row still blocks the apply, even behind paused rows.
            for item in ('Third', {'kind': 'tool', 'fields': {'tool': 'compact'}}):
                hub.queue.append(item)
                response = await client.post(route + '/apply', json=apply)
                assert response.status == 409 and 'using this project' in (await response.json())['error']
                assert not (project / 'b.txt').exists()
                hub.queue.pop()
            response = await client.post(route + '/apply', json=apply)
            assert response.status == 200 and (await response.json())['applied']
            assert (project / 'b.txt').read_text() == 'task edit\n'
            assert hub.status == 'idle' and hub.queue == pending['queue'] and hub.paused_queue == {0, 2}
            assert db.meta_get(key) == pending and not db.get_session(parent)['model']
    finally:
        hub.status = 'idle'
        drop_tasks(created)
        runner.drop_hub(parent)
        db.delete_session(parent)
    print('PASS: ' + app['puppy_role'] + ' creation, refresh and apply leave paused Main work intact')


async def configured_creation_api(client, parent):
    """Explicit dialog choices reach the very first turn on either runtime."""
    from puppy.drivers import all_drivers
    models = [
        {'value': '', 'label': 'Default', 'effort_options': [{'value': ''}]},
        {'value': 'precise', 'label': 'Precise', 'effort_options': [{'value': ''}, {'value': 'high'}]},
        {'value': 'quick', 'label': 'Quick', 'effort_options': [{'value': ''}, {'value': 'low'}]},
    ]
    original = db.get_session(parent)
    original_defaults = dict(config.get('engines.defaults.codex'))
    before = set(tasks.children(parent))
    fields = ('engine', 'model', 'effort', 'permission_mode')
    chosen = dict(engine='codex', model='precise', effort='high', permission_mode='read-only')
    started = []
    def capture(hub, prompt):
        started.append({key: db.get_session(hub.id)[key] for key in fields})
        start(hub, prompt)
    async def create(body, status=200):
        response = await client.post('/api/sessions/{}/tasks'.format(parent), json=body)
        data = await response.json()
        assert response.status == status, (response.status, data)
        return data
    try:
        with ExitStack() as stack:
            for driver in all_drivers():
                stack.enter_context(patch.object(driver, 'refresh_model_options', AsyncMock()))
                stack.enter_context(patch.object(driver, 'model_options', return_value=models))
                stack.enter_context(patch.object(driver, 'allow_custom_model', False))
            stack.enter_context(patch.object(runner.SessionHub, '_start_turn', capture))
            config.set_engine_defaults('codex', {key: chosen[key] for key in fields if key != 'engine'})
            db.touch_session(parent, engine='codex', model='quick', effort='low',
                             permission_mode='workspace-write', fast_mode=1)
            defaulted = (await create({'prompt': 'Saved defaults', 'request_id': 'default-config'}))['session']
            assert started[-1] == chosen and defaulted['fast_mode'] is True
            # Defaults change after the browser captured its selections.
            config.set_engine_defaults('codex', {
                'model': 'quick', 'effort': 'low', 'permission_mode': 'workspace-write'})
            main_now = db.get_session(parent)
            body = dict(chosen, prompt='Captured choices', request_id='explicit-config')
            explicit = (await create(body))['session']
            assert started[-1] == chosen
            assert (await create(body))['session']['id'] == explicit['id']
            assert len(started) == 2, 'an uncertain retry must not start twice'
            config.set_engine_defaults('codex', {key: chosen[key] for key in fields if key != 'engine'})
            await create({'engine': 'codex', 'prompt': 'Same engine', 'request_id': 'same-engine'})
            assert started[-1] == chosen, 'explicitly selecting Main\'s engine still uses saved defaults'
            await create({'effort': '', 'prompt': 'Partial choices', 'request_id': 'partial-config'})
            assert started[-1] == dict(chosen, effort='')
            switched = dict(chosen, engine='claude', permission_mode='bypassPermissions')
            other = (await create(dict(switched, prompt='Other engine', request_id='other-config')))['session']
            assert started[-1] == switched and other['fast_mode'] is False
            native = dict(chosen, model='', effort='')
            await create(dict(native, prompt='Native defaults', request_id='native-config'))
            assert started[-1] == native, 'empty choices must not become saved defaults'
            with patch('puppy.engine_defaults.values', return_value={
                    'model': 'quick', 'effort': 'low', 'permission_mode': 'auto'}):
                await create({'engine': 'claude', 'prompt': 'Engine defaults', 'request_id': 'engine-config'})
                assert started[-1] == dict(engine='claude', model='quick', effort='low', permission_mode='auto')
            for index, invalid in enumerate(({'engine': []}, {'engine': 'unknown'},
                    {'model': 'retired'}, {'model': None}, {'effort': 'low'},
                    {'effort': 1}, {'permission_mode': 'invalid'}, {'permission_mode': None})):
                with patch.object(workspaces, 'create_temporary') as allocate:
                    data = await create(dict(body, **invalid, request_id='invalid-' + str(index)), 409)
                    assert data['error']
                    allocate.assert_not_called()
            config.set_engine_defaults('codex', {'model': 'retired', 'effort': 'high',
                                                'permission_mode': 'read-only'})
            with patch.object(workspaces, 'create_temporary') as allocate:
                data = await create({'prompt': 'Invalid saved defaults', 'request_id': 'invalid-defaults'}, 409)
                assert data['error']
                allocate.assert_not_called()
            assert all(db.get_session(parent)[key] == main_now[key] for key in fields + ('fast_mode',)), \
                'task choices must not edit Main'
            tasks.validate_persisted(db.connect())
    finally:
        config.set_engine_defaults('codex', original_defaults)
        db.touch_session(parent, **{key: original[key] for key in fields}, fast_mode=original['fast_mode'])
        for sid in set(tasks.children(parent)) - before:
            runner.hub(sid).status = 'idle'
            workspaces.remove_temporary(db.get_session(sid))
            runner.drop_hub(sid)
            db.delete_session(sid)
    print('PASS: task saved defaults, explicit and partial first-turn choices, validation, Fast inheritance/reset and retries')


async def attachment_adoption(parent):
    """Files staged under Main travel into the task's own storage with its prompt."""
    root = Path(config.DATA_DIR) / 'uploads'
    def stage(upload_id, name, data):
        directory = root / str(parent) / upload_id
        directory.mkdir(parents=True, mode=0o700)
        (directory / name).write_bytes(data)
        return str(directory / name)
    image = stage('1700000000000-a1b2c3d4e5', 'shot.png', b'png-bytes')
    doc = stage('1700000000001-b2c3d4e5f6', 'notes.txt', b'notes')
    kept = stage('1700000000002-c3d4e5f6a7', 'draft.png', b'main-draft')
    db.set_session_draft(parent, '[image attached: ' + kept + ' — view it with your image/file tools]')
    # prose naming a Main upload path is prose; only marker lines are adopted
    prose = 'Build it like the mockup at ' + image + ' and mention @Browser AB12'
    markers = ('[image attached: ' + image + ' — view it with your image/file tools]\n'
               '[file attached: ' + doc + ' (notes.txt, 5 B) — inspect it with your file tools]\n'
               '[image attached: ' + kept + ' — view it with your image/file tools]')
    prompt = prose + '\n\n' + markers
    tid = None
    try:
        with patch.object(workspaces, 'create_temporary') as allocate:
            gone = str(root / str(parent) / '1700000000009-d4e5f6a7b8' / 'gone.png')
            await rejected(tasks.create(parent, {'prompt': '[image attached: ' + gone +
                ' — view it with your image/file tools]', 'request_id': 'gone'}), 'no longer available')
            allocate.assert_not_called()
        created = await tasks.create(parent, {'prompt': prompt, 'request_id': 'attachments'})
        tid = created['id']
        task_root = root / str(tid)
        assert (task_root / '1700000000000-a1b2c3d4e5' / 'shot.png').read_bytes() == b'png-bytes'
        assert (task_root / '1700000000001-b2c3d4e5f6' / 'notes.txt').read_bytes() == b'notes'
        assert (task_root / '1700000000002-c3d4e5f6a7' / 'draft.png').read_bytes() == b'main-draft'
        expected = prose + '\n\n' + markers.replace(str(root / str(parent)) + '/', str(task_root) + '/')
        assert expected != prompt and str(root / str(parent)) in expected, 'prose keeps its path'
        assert tasks.record(tid)['prompt'] == expected, tasks.record(tid)['prompt']
        assert runner.hub(tid)._active_prompt_text == expected, 'the first turn carries the copies'
        assert [e['data']['text'] for e in db.get_events(tid) if e['kind'] == 'user'] == [expected]
        # Main's copies served only the dialog, except the one its own draft still names.
        assert not (root / str(parent) / '1700000000000-a1b2c3d4e5').exists()
        assert not (root / str(parent) / '1700000000001-b2c3d4e5f6').exists()
        assert (root / str(parent) / '1700000000002-c3d4e5f6a7' / 'draft.png').is_file()
        # A retry after a lost reply still carries Main's paths and finds its task.
        assert (await tasks.create(parent, {'prompt': prompt, 'request_id': 'attachments'}))['id'] == tid
        await rejected(tasks.create(parent, {'prompt': prompt + ' changed', 'request_id': 'attachments'}), 'different')
        assert uploads.rewrite_attachment_paths(parent, tid, 'no markers here') == 'no markers here'
        tasks.validate_persisted(db.connect())
    finally:
        db.set_session_draft(parent, '')
        shutil.rmtree(root / str(parent), ignore_errors=True)
        if tid is not None:
            runner.hub(tid).status = 'idle'
            workspaces.remove_temporary(db.get_session(tid))
            runner.drop_hub(tid)
            db.delete_session(tid)
            uploads.remove_session_storage(tid)
            assert not (root / str(tid)).exists()
            protected = ROOT / 'protected-upload-cleanup'
            protected.mkdir()
            (protected / 'keep.txt').write_text('preserve these bytes')
            link = root / str(tid)
            link.symlink_to(protected, target_is_directory=True)
            try:
                uploads.remove_session_storage(tid)
                assert (protected / 'keep.txt').read_text() == 'preserve these bytes'
                assert link.is_symlink()
            finally:
                link.unlink()
                shutil.rmtree(protected)
    print('PASS: task prompts adopt Main-staged attachments, keep prose, refuse missing files and retry by identity')


def auto_titles():
    # The first prompt names an unnamed session or task: first non-blank line,
    # cut hard at 48 characters, trailing whitespace trimmed, and an ellipsis
    # only when the line was actually cut.
    cut = db.auto_session_name
    assert cut('Feature A') == 'Feature A'
    assert cut('  \n\n  Feature A  \nmore') == 'Feature A'
    assert cut('') == '' and cut(None) == ''
    exact = 'x' * 48
    assert cut(exact) == exact and cut(exact + 'y') == exact + '\u2026'
    assert cut('when a task i active, the spinner for the session tab keeps') == \
        'when a task i active, the spinner for the sessio\u2026'
    assert cut('the buttons / icons in the session list, the pin and archive') == \
        'the buttons / icons in the session list, the pin\u2026'
    assert not cut('a' * 47 + ' b').endswith(' \u2026')


def _old_snapshot(root, cwd, committed=False):
    """The snapshot as Puppy made it before v1.0.654: a clone of Main given
    its files, fetched into the task's repository."""
    path = tasks.workspaces.create_temporary()
    try:
        main = tasks._copy_project(str(root), path, committed)
        tasks._git(cwd, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                   "--", path, "+refs/puppy/base:refs/puppy/old-snapshot")
        return main
    finally:
        tasks.workspaces.discard_created(path)


def snapshot_in_place():
    """Main's files as one commit in a task's repository, built without the
    clone: the very tree the clone and copy made, in both modes, Main left as
    it was, nothing left behind, and the copy's refusals kept."""
    import shutil
    main = ROOT / 'snap-main'
    shutil.rmtree(main, ignore_errors=True)
    main.mkdir()
    git = lambda *args: tasks._git(str(main), *args)  # noqa: E731
    git('init', '--quiet')
    (main / '.gitignore').write_text('ignored/\nAGENTS.md\n*.log\n')
    (main / 'kept.txt').write_text('kept\n')
    (main / 'changed.txt').write_text('before\n')
    (main / 'staged.txt').write_text('before\n')
    (main / 'gone.txt').write_text('soon gone\n')
    (main / 'sub').mkdir()
    (main / 'sub' / 'deep.txt').write_text('deep\n')
    (main / 'run.sh').write_text('#!/bin/sh\necho hi\n')
    os.chmod(main / 'run.sh', 0o755)
    os.symlink('sub/deep.txt', main / 'link')
    git('add', '-A')
    git('commit', '-qm', 'Initial')
    task = ROOT / 'snap-task'
    shutil.rmtree(task, ignore_errors=True)
    tasks._git(str(ROOT), 'clone', '--quiet', '--no-local', str(main), str(task))
    git('commit', '--allow-empty', '-qm', 'Main moved on')
    (main / 'changed.txt').write_text('after\n')
    (main / 'staged.txt').write_text('staged\n')
    git('add', 'staged.txt')
    (main / 'staged.txt').write_text('staged then edited\n')
    os.unlink(main / 'gone.txt')
    (main / 'new.txt').write_text('untracked\n')
    (main / 'noise.log').write_text('ignored\n')
    (main / 'ignored').mkdir()
    (main / 'ignored' / 'secret').write_text('never copied\n')
    (main / 'AGENTS.md').write_text('ignored notes travel\n')
    (main / 'forced.txt').write_text('force-added\n')
    (main / '.gitignore').write_text('ignored/\nAGENTS.md\n*.log\nforced.txt\n')
    git('add', '--force', 'forced.txt')
    status = git('status', '--porcelain', '-z')
    index = (main / '.git' / 'index').read_bytes()
    refs = git('for-each-ref')
    cwd = str(task)
    for committed in (False, True):
        new = tasks._snapshot_into(str(main), cwd, 'refs/puppy/new-snapshot', committed)
        old = _old_snapshot(main, cwd, committed)
        tree = lambda ref: tasks._git(cwd, 'rev-parse', ref + '^{tree}').strip()  # noqa: E731
        assert tree(new) == tree(old), (committed, tasks._git(cwd, 'diff', '--stat', old, new))
        assert tasks._git(cwd, 'rev-parse', 'refs/puppy/new-snapshot').strip().decode() == new
        assert tasks._git(cwd, 'rev-parse', new + '^').strip() == \
            tasks._git(cwd, 'rev-parse', old + '^').strip(), "both stand on Main's last commit"
        listed = tasks._git(cwd, 'ls-tree', '-r', '--name-only', new).decode().split()
        assert 'AGENTS.md' in listed and 'ignored/secret' not in listed and 'noise.log' not in listed
        assert ('new.txt' in listed) is (not committed) and ('gone.txt' in listed) is committed
        assert ('forced.txt' in listed) is (not committed)
        assert tasks._git(cwd, 'show', new + ':link').decode() == 'sub/deep.txt'
        assert b'100755 blob' in tasks._git(cwd, 'ls-tree', new, 'run.sh')
    # Main exactly as it was; nothing of the build left in the task's repository
    assert git('status', '--porcelain', '-z') == status
    assert (main / '.git' / 'index').read_bytes() == index and git('for-each-ref') == refs
    task_git = tasks._git(cwd, 'rev-parse', '--absolute-git-dir').decode().strip()
    assert not os.path.exists(os.path.join(task_git, 'puppy-snapshot-index'))
    assert not tasks._git(cwd, 'for-each-ref', 'refs/puppy/snapshot')
    assert tasks._refresh_snapshot(str(main), {"cwd": cwd})   # no ref of its own
    # the copy's refusals stand (git lists no untracked special file, so a
    # special file is one a tracked path has become)
    def tracked_fifo():
        (main / 'fifo').write_text('was a file\n')
        git('add', 'fifo')
        os.unlink(main / 'fifo')
        os.mkfifo(main / 'fifo')
    for name, make, needle in (
            ('outside', lambda: os.symlink('../elsewhere', main / 'outside'), 'relative symlinks'),
            ('absolute', lambda: os.symlink('/etc/hosts', main / 'absolute'), 'relative symlinks'),
            ('fifo', tracked_fifo, 'special file')):
        make()
        try:
            tasks._snapshot_into(str(main), cwd)
        except tasks.TaskError as exc:
            assert needle in str(exc), (name, exc)
        else:
            raise AssertionError('a snapshot took ' + name)
        os.unlink(main / name)
    # an unborn Main is a root commit holding its files
    empty = ROOT / 'snap-empty'
    shutil.rmtree(empty, ignore_errors=True)
    empty.mkdir()
    tasks._git(str(empty), 'init', '--quiet')
    (empty / 'first.txt').write_text('first\n')
    root_commit = tasks._snapshot_into(str(empty), cwd)
    assert tasks._git(cwd, 'ls-tree', '--name-only', root_commit).decode().split() == ['first.txt']
    assert tasks._git_run(cwd, 'rev-parse', '--verify', '--quiet', root_commit + '^').returncode != 0
    shutil.rmtree(main, ignore_errors=True)
    shutil.rmtree(task, ignore_errors=True)
    shutil.rmtree(empty, ignore_errors=True)
    print('PASS: Main snapshotted in place equals the clone-and-copy snapshot in both modes, '
          'leaves Main and the task repository as they were, and keeps the copy\'s refusals')


def interrupted_indexes():
    """What an interrupted review or snapshot leaves never refuses the next
    one: each builds its private index in a folder of its own that goes with
    it, and what an operation that never got to clean up left - the fixed
    index and its lock of the releases before v1.0.665, a dead process's
    folder, the scratch ref's lock - is cleared first. Git's own index.lock
    and a folder still in use are never touched."""
    import shutil
    import subprocess
    from puppy import operations
    main = ROOT / 'locks-main'
    task = ROOT / 'locks-task'
    for path in (main, task):
        shutil.rmtree(path, ignore_errors=True)
    main.mkdir()
    git = lambda *args: tasks._git(str(main), *args)  # noqa: E731
    git('init', '--quiet')
    (main / 'a.txt').write_text('one\n')
    git('add', '-A')
    git('commit', '-qm', 'Initial')
    tasks._git(str(ROOT), 'clone', '--quiet', '--no-local', str(main), str(task))
    cwd = str(task)
    base = tasks._git(cwd, 'rev-parse', 'HEAD').decode().strip()
    (task / 'a.txt').write_text('two\n')
    (main / 'b.txt').write_text('main\n')
    git_dir = task / '.git'
    session, value = {'cwd': cwd}, {'base': base}

    def leftovers():
        return sorted(entry for entry in os.listdir(git_dir) if entry.startswith(tasks.PRIVATE_INDEXES))

    def plant():
        # the fixed indexes and the locks a killed command left: one such
        # puppy-snapshot-index.lock refused every later apply of its task
        for name in ('puppy-snapshot-index', 'puppy-review-index'):
            (git_dir / name).write_bytes(b'stale')
            (git_dir / (name + '.lock')).write_bytes(b'')
        dead = git_dir / 'puppy-snapshot-index-deadbeef'
        dead.mkdir()
        (dead / 'index.lock').write_bytes(b'')
        head_lock = git_dir / tasks.SNAPSHOT_HEAD
        head_lock = head_lock.with_name(head_lock.name + '.lock')
        head_lock.parent.mkdir(parents=True, exist_ok=True)
        head_lock.write_bytes(b'')
        return head_lock

    with patch.object(tasks.workspaces, 'is_available', return_value=True):
        head_lock = plant()
        (git_dir / 'index.lock').write_bytes(b'')     # git's own: someone else's
        patch_text, tree, files = tasks._changes(session, value)
        assert b'+two' in patch_text and 'a.txt' in files, files
        assert not leftovers(), leftovers()
        head_lock = plant()
        commit = tasks._snapshot_into(str(main), cwd, 'refs/puppy/locks/main')
        listed = tasks._git(cwd, 'ls-tree', '--name-only', commit).decode().split()
        assert listed == ['a.txt', 'b.txt'], listed
        assert not leftovers() and not head_lock.exists()
        assert (git_dir / 'index.lock').exists(), "git's own index.lock is never Puppy's to take"
        os.unlink(git_dir / 'index.lock')
        assert not tasks._git(cwd, 'for-each-ref', 'refs/puppy/snapshot')

        # a command ended with its lock still held leaves nothing behind
        real = tasks._git_run
        def ended(word, error):
            def run(where, *args, **kwargs):
                if word in args:
                    index = (kwargs.get('env') or {}).get('GIT_INDEX_FILE')
                    assert index and os.path.dirname(index) != str(git_dir), index
                    Path(index + '.lock').write_bytes(b'')
                    raise error
                return real(where, *args, **kwargs)
            return run
        for function, word, error in (
                (lambda: tasks._snapshot_into(str(main), cwd), 'update-index', operations.Cancelled()),
                (lambda: tasks._changes(session, value), 'add', subprocess.TimeoutExpired(['git'], 600))):
            with patch.object(tasks, '_git_run', side_effect=ended(word, error)):
                try:
                    function()
                except type(error):
                    pass
                else:
                    raise AssertionError(word + ' was not interrupted')
            assert not leftovers(), (word, leftovers())
            assert not tasks._git(cwd, 'for-each-ref', 'refs/puppy/snapshot'), word
        assert tasks._changes(session, value)[0] == patch_text
        assert tasks._snapshot_into(str(main), cwd)

        # a folder this process is using is never another operation's to clear
        with tasks._private_index(str(git_dir), 'puppy-review-index') as held:
            mine = os.path.dirname(held['GIT_INDEX_FILE'])
            Path(held['GIT_INDEX_FILE']).write_bytes(b'in use')
            with tasks._private_index(str(git_dir), 'puppy-review-index') as other:
                assert os.path.dirname(other['GIT_INDEX_FILE']) != mine
                assert Path(held['GIT_INDEX_FILE']).read_bytes() == b'in use'
            assert os.path.isdir(mine)
        assert not leftovers() and not tasks._private_live
    for path in (main, task):
        shutil.rmtree(path, ignore_errors=True)
    print('PASS: an interrupted review or snapshot leaves no private index or lock behind, the '
          'leftovers of earlier runs are cleared first, and git\'s own lock and a folder in use are kept')


def large_main_snapshot():
    """A snapshot of a Main whose file list is past what a pipe holds, by a
    git slow to start reading it: the list reached git through a pipe fed by
    the first 0.1 s alone, and git waited for the rest of it until the
    command's deadline - every merge with Main of a large project, for ten
    minutes, whenever the machine was busy."""
    import shutil
    main = ROOT / 'large-main'
    task = ROOT / 'large-task'
    shells = ROOT / 'slow-git'
    for path in (main, task, shells):
        shutil.rmtree(path, ignore_errors=True)
    main.mkdir()
    git = lambda *args: tasks._git(str(main), *args)  # noqa: E731
    git('init', '--quiet')
    names = ['part-{:02d}/a-file-with-a-rather-long-name-{:05d}.txt'.format(number // 100, number)
             for number in range(3000)]
    for name in names:
        (main / name).parent.mkdir(exist_ok=True)
        (main / name).write_text(name + '\n')
    git('add', '-A')
    git('commit', '-qm', 'Initial')
    listing = b''.join(os.fsencode(name) + b'\0' for name in names)
    assert len(listing) > 2 * 65536, len(listing)
    tasks._git(str(ROOT), 'clone', '--quiet', '--no-local', str(main), str(task))
    (main / names[7]).write_text('changed in Main\n')
    # a git that starts reading its input half a second late, as on a busy machine
    shells.mkdir()
    real = shutil.which('git')
    (shells / 'git').write_text('#!/bin/sh\ncase " $* " in *" update-index "*) sleep 0.5;; esac\n'
                                'exec {} "$@"\n'.format(real))
    (shells / 'git').chmod(0o755)
    path = os.environ['PATH']
    os.environ['PATH'] = str(shells) + os.pathsep + path
    try:
        with patch.object(tasks, 'TREE_SECONDS', 20):
            started = time.monotonic()
            commit = tasks._snapshot_into(str(main), str(task))
            took = time.monotonic() - started
    finally:
        os.environ['PATH'] = path
    assert took < 15, took
    listed = tasks._git(str(task), 'ls-tree', '-r', '--name-only', commit).decode().split()
    assert sorted(listed) == sorted(names), len(listed)
    assert tasks._git(str(task), 'show', commit + ':' + names[7]) == b'changed in Main\n'
    for path in (main, task, shells):
        shutil.rmtree(path, ignore_errors=True)
    print('PASS: a Main of 3,000 files is snapshotted whole by a git slow to start reading its '
          'file list, in {:.1f} s'.format(took))


async def main():
    config.ensure_dirs()
    auto_titles()
    snapshot_in_place()
    interrupted_indexes()
    large_main_snapshot()
    await conflict_resolution()
    await creation_progress()
    await busy_main_creation()
    await leave_uncommitted_creation()
    # Match developing Puppy through itself: its private data/workspaces and
    # independent task repositories are physically inside Main's project.
    project = ROOT / 'project'
    project.mkdir(exist_ok=True)
    tasks._git(project, 'init', '--quiet')
    (project/'a.txt').write_text('original a\n')
    (project/'b.txt').write_text('original b\n')
    (project/'.gitignore').write_text('data/\nignored/\nCLAUDE.md\n')
    (project/'CLAUDE.md').write_text('project notes\n')
    (project/'ignored').mkdir()
    (project/'ignored'/'secret').write_text('synthetic private file')
    tasks._git(project,'add','-A')
    tasks._git(project,'commit','-qm','Initial')
    (project/'b.txt').write_text('uncommitted baseline b\n')
    (project/'untracked.txt').write_text('keep this too\n')
    parent = db.create_session('Project','codex',str(project),'','','#e0784f','workspace-write')
    db.add_event(parent,'user',{'text':'Use the existing design language.'})
    with patch.object(runner.SessionHub, '_start_turn', start):
        # A disable arriving during a real clone must wait and then refuse;
        # another queued creation still succeeds and retains its own work.
        loop = asyncio.get_running_loop()
        copying, release = asyncio.Event(), threading.Event()
        copy_project = tasks._copy_project
        def slow_copy(*args):
            loop.call_soon_threadsafe(copying.set)
            if not release.wait(10):
                raise AssertionError('copy was not released')
            return copy_project(*args)
        with patch.object(tasks, '_copy_project', slow_copy):
            first = asyncio.create_task(tasks.create(parent, {'prompt':'Feature A','request_id':'a'}))
            try:
                await asyncio.wait_for(copying.wait(), 5)
                disable = asyncio.create_task(tasks.set_enabled(parent, False))
                second = asyncio.create_task(tasks.create(parent, {'prompt':'Feature B','request_id':'b'}))
                await asyncio.sleep(0)
                assert not disable.done()
            finally:
                release.set()
            a, b = await asyncio.gather(first, second)
            await rejected(disable, 'Remove all')
        assert tasks.enabled(parent)
        aid, bid = a['id'], b['id']
        ap, bp = Path(a['cwd']), Path(b['cwd'])
        assert ap != bp and ap != project and bp != project
        assert ap.parent == bp.parent == Path(config.DATA_DIR).resolve() / 'workspaces'
        assert (ap/'b.txt').read_text() == 'uncommitted baseline b\n'
        assert (bp/'untracked.txt').is_file() and not (bp/'ignored').exists()
        assert not (ap/'data').exists() and not (bp/'data').exists()
        assert (ap/'CLAUDE.md').read_text() == 'project notes\n'
        assert tasks._git(ap,'rev-parse','--verify','refs/puppy/base').decode().strip() == tasks.record(aid)['base']
        assert all('tasks_enabled' in s for s in runner.sessions_payload()['sessions'])
        assert tasks._git(ap,'remote').strip() == b''
        assert a['permission_mode'] == 'workspace-write'
        assert db.get_session(aid)['name'] == 'Feature A'
        assert 'Use the existing design' in tasks.guidance(aid, True)
        assert_main_inspection(tasks.guidance(aid, True), project)
        assert_main_inspection(tasks.guidance(aid, False), project)
        # A manual drift follow-up gets the current path even without a
        # resolution snapshot. Quote unusual paths as data on one line.
        moved = str(ROOT / 'Main "renamed"\nfolder')
        try:
            db.touch_session(parent, cwd=moved)
            text = tasks.guidance(aid, False)
            assert_main_inspection(text, moved)
            assert json.loads(text.split('JSON-quoted path): ', 1)[1].splitlines()[0]) == moved
            assert 'Use the existing design' not in text
        finally:
            db.touch_session(parent, cwd=str(project))
        assert (await tasks.create(parent, {'prompt':'Feature A','request_id':'a'}))['id'] == aid
        await rejected(tasks.create(parent, {'prompt':'Different','request_id':'a'}),'different')
        assert runner.hub(aid).status == runner.hub(bid).status == 'running'
        tasks._busy_roots.add(str(project))
        try:
            assert tasks._root_busy(db.get_session(parent))
            assert tasks.delete_blocker(db.get_session(aid)) is None
            await asyncio.wait_for(tasks.wait_for_workspace(db.get_session(aid), runner.hub(aid)), .5)
        finally:
            tasks._busy_roots.discard(str(project))
        runner.hub(aid).send_message('A follow-up')
        assert runner.hub(aid).queue == ['A follow-up'] and not runner.hub(bid).queue
        runner.hub(aid).queue.clear()
        await rejected(tasks.review(parent,aid),'finish')
        (ap/'a.txt').write_text('feature a\n')
        (bp/'b.txt').write_text('feature b\n')
        finish(aid)
        assert (project/'a.txt').read_text() == 'original a\n'
        assert tasks.public(aid)['state'] == 'ready'
        review = await tasks.review(parent,aid)
        assert 'a.txt' in review['files'] and 'feature a' in review['diff']
        # The review reads the working tree through a private index: nothing
        # is staged behind the engine's back, and the force-copied notes file
        # stays tracked instead of showing up as a deletion.
        assert tasks._git(ap,'diff','--cached','--name-only').strip() == b''
        assert 'CLAUDE.md' not in review['files'] and not (ap/'.git'/'puppy-review-index').exists()
        # Only this session's own tasks and operations block deleting it.
        assert 'tasks' in tasks.delete_blocker(db.get_session(parent))
        assert tasks.delete_blocker(db.get_session(aid)) is None
        tasks._busy_roots.add(str(ap))
        assert 'using' in tasks.delete_blocker(db.get_session(aid))
        assert 'using' in tasks.reset_blocker(db.get_session(parent)) or 'tasks' in tasks.reset_blocker(db.get_session(parent))
        tasks._busy_roots.discard(str(ap))
        assert 'working copies' in tasks.reset_blocker(db.get_session(aid))
        await tasks.review(parent,aid,review['token'])
        assert (project/'a.txt').read_text() == 'feature a\n'
        assert tasks.public(aid)['state'] == 'applied'
        assert runner.hub(bid).status == 'running'
        finish(bid)
        # The applied tree is the next baseline and stays pinned in the copy.
        assert tasks._git(ap,'rev-parse','--verify','refs/puppy/base').decode().strip() == tasks.record(aid)['base']
        review = await tasks.review(parent,bid)
        await tasks.review(parent,bid,review['token'])
        assert (project/'b.txt').read_text() == 'feature b\n'
        # An applied task's next delta excludes its previously applied edits.
        (ap/'new.txt').write_text('follow-up delta\n')
        review = await tasks.review(parent,aid)
        assert 'new.txt' in review['files'] and 'a.txt' not in review['files']
        (ap/'new.txt').write_text('changed after review\n')
        await rejected(tasks.review(parent,aid,review['token']),'changed')
        # A conflicting patch must not partially apply its independent file.
        (ap/'a.txt').write_text('task overlapping edit\n')
        (project/'a.txt').write_text('Main overlapping edit\n')
        review = await tasks.review(parent,aid)
        await rejected(tasks.review(parent,aid,review['token']),'patch')
        assert not (project/'new.txt').exists()
        assert (project/'a.txt').read_text() == 'Main overlapping edit\n'
        assert (ap/'new.txt').is_file()
        # Busy workspace ownership survives a refused competing apply.
        tasks._busy_roots.add(str(project))
        await rejected(tasks.review(parent,bid,(await tasks.review(parent,bid))['token']),'another task')
        assert str(project) in tasks._busy_roots
        tasks._busy_roots.clear()
        runner.hub(parent).status = 'running'
        await rejected(tasks.create(parent, {'prompt':'C','request_id':'c'}),
                       'using this project and it has uncommitted changes; try again when it is idle')
        runner.hub(parent).status = 'idle'
        tasks.validate_persisted(db.connect())
        rows = runner.sessions_payload()['sessions']
        assert next(s for s in rows if s['id']==parent)['task_activity']['total'] == 2
        assert all(s['task']['parent']==parent for s in rows if s['id'] in (aid,bid))
        try: db.delete_session(parent)
        except ValueError: pass
        else: raise AssertionError('orphan tasks allowed')
        workspaces.remove_temporary(db.get_session(bid))
        await rejected(tasks.wait_for_workspace(db.get_session(bid),runner.hub(bid)), 'missing')
        runner.drop_hub(bid); db.delete_session(bid)
        assert tasks.record(bid) is None and tasks.children(parent)==[aid]
        # A clone containing symlinks cannot redirect a task copy outside it.
        (project/'external-link').symlink_to(str(ROOT))
        await rejected(tasks.create(parent, {'prompt':'Symlink copy','request_id':'symlink'}), 'relative symlinks')
        (project/'external-link').unlink()
        (project/'external-link').symlink_to('a.txt')
        copied = await tasks.create(parent, {'prompt':'Symlink copy','request_id':'symlink'})
        assert (Path(copied['cwd'])/'external-link').is_symlink()
        finish(copied['id'])
        await attachment_adoption(parent)
        await fold_flow(parent)
    await actual_runner(parent)
    from puppy.web import build_app
    sys.path.insert(0,str(BASE/'backend'))
    from puppy_backend.app import build_app as backend_app
    for build in (build_app, backend_app):
        app = build()
        assert 'session-tasks' in app['puppy_capabilities']
        assert '/api/sessions/{sid}/tasks/{tid}/{action}' in {r.resource.canonical for r in app.router.routes()}
        await toggle_api(app, parent, aid)
    print('PASS: concurrent independent queues/copies, dirty baselines, context/settings, idempotency, review tokens, compatible apply, atomic conflict rejection, busy ownership, lifecycle and both runtimes')


if __name__ == '__main__':
    try:
        # Task creation now validates saved defaults even with no supplied
        # choices. Keep catalog reads quota-free throughout this suite.
        from puppy.drivers.base import Driver
        with patch.object(Driver, 'refresh_model_options', AsyncMock()):
            asyncio.run(main())
    finally:
        for row in db.list_sessions(include_archived=True):
            if workspaces.is_temporary(row): workspaces.remove_temporary(row)
        shutil.rmtree(ROOT)
