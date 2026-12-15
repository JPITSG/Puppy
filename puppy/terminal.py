"""Node-owned interactive PTY terminals shared by xterm.js and model turns.

Each identified terminal has exactly one PTY reader. Output is fanned out to
every attached WebSocket viewer and retained in a bounded buffer for the
turn-scoped terminal MCP bridge. User and agent input pass through one lock so
individual writes stay intact. Every viewer attaches to an explicit terminal ID.

A terminal normally runs the configured shell in a directory the caller
names. Created with ``engine`` instead, it runs that engine's own interactive
CLI - the installed binary its driver resolves, exactly as a turn would spawn
it - in the node's private scratch home for that engine under the system
temporary directory (``cli_home``), so the CLI starts in an empty project of
its own rather than in Puppy's checkout or the service home, and so a
``/quit`` ends the terminal instead of dropping into a shell.
"""
from __future__ import annotations

import asyncio
import collections
import fcntl
import json
import logging
import os
import pty
import re
import secrets
import shlex
import signal
import stat
import string
import struct
import tempfile
import termios
import time

from aiohttp import WSMsgType, web

from puppy import config, live_websockets, places, workers
from puppy.drivers.base import clean_env
from puppy.user_paths import service_home

log = logging.getLogger("puppy.terminal")

TERMINAL_ID_ALPHABET = string.ascii_uppercase + string.digits
TERMINAL_ID_RE = re.compile(r"^[A-Z0-9]{4}$")
# Preserve the viewer socket's existing one-frame paste ceiling. Agent-side
# typing has its own much smaller bound in terminal_agent.py.
MAX_INPUT = 1 << 20
MAX_RAW_OUTPUT = 2 * 1024 * 1024
MAX_AGENT_TEXT = 64 * 1024
MAX_COMMAND = 16 * 1024
MAX_CWD = 4096
# The scratch homes engine CLIs start in: one private directory per engine
# under the system temporary directory, named for the account so two service
# users on one host never share (or refuse over) the same one.
CLI_HOME_PREFIX = "puppy-cli-"
# Drain a ready PTY in bounded bursts. There is no timer or wait to fill this:
# a keystroke echo leaves as soon as read() says nothing else is ready.
OUTPUT_READ_BUDGET = 64 * 1024
# Allow a complete reconnect replay plus live output, without letting larger
# batched frames multiply the old frame-count-only queue's memory footprint.
MAX_VIEWER_OUTPUT = 2 * MAX_RAW_OUTPUT

_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\].*?(?:\x07|\x1b\\)", re.S)
_ESC_RE = re.compile(r"\x1b[@-_]")
_CONTROL_RE = re.compile(r"[\x00-\x07\x0b\x0c\x0e-\x1f\x7f]")
# what a wait reads: the same text with backspaces gone too (no cursor model)
_MATCH_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# A wait looks past the terminal echoing an agent's own input back (the
# command line it typed holds the very text it waits for): the inputs
# remembered for that, the bytes an echoed line may carry beyond twice the
# input itself (prompt redraws), and how often a wait reads the output
# while it keeps arriving.
AGENT_INPUTS = 64
ECHO_SLACK = 1024
MATCH_EVERY = 0.05

_active_terminals = 0
_manager = None


class TerminalError(RuntimeError):
    pass


def _state_changed() -> None:
    """Publish the cheap catalog and refresh backend-upgrade readiness."""
    try:
        from puppy import state_stream
        instances = _manager.instance_payloads() if _manager is not None else []
        state_stream.publish({"type": "terminal_instances", "instances": instances})
        state_stream.wake("node")
    except Exception:
        pass


def active_count() -> int:
    return _active_terminals


def normalize_terminal_id(value) -> str:
    terminal_id = str(value or "").strip().upper()
    if not TERMINAL_ID_RE.fullmatch(terminal_id):
        raise TerminalError("invalid Terminal ID")
    return terminal_id


def _bounded_int(value, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(maximum, int(value)))
    except (TypeError, ValueError):
        return default


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except OSError:
        pass


def cli_home_root() -> str:
    """The parent of every engine's scratch home on this node."""
    return os.path.join(tempfile.gettempdir(),
                        "{}{}".format(CLI_HOME_PREFIX, os.geteuid()))


def _private_directory(path: str) -> None:
    """Create ``path`` as a mode-0700 directory of this account, or make sure
    that is what is already there.

    The temporary directory is world-writable, so an entry there is trusted
    only when this account created it: an engine CLI reads project settings
    (hooks, agent notes, config) from its working directory, and one planted
    by someone else would run their commands with the service's privileges. A
    directory of ours whose mode has drifted wider is tightened back; anything
    else - a symlink, a file, another account's directory - is refused, never
    replaced.
    """
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise TerminalError("could not create {}: {}".format(
            path, exc.strerror or exc))
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise TerminalError("could not inspect {}: {}".format(
            path, exc.strerror or exc))
    if not stat.S_ISDIR(info.st_mode):
        raise TerminalError("{} is not a directory".format(path))
    if info.st_uid != os.geteuid():
        raise TerminalError("{} belongs to another account".format(path))
    if stat.S_IMODE(info.st_mode) != 0o700:
        try:
            os.chmod(path, 0o700)
        except OSError as exc:
            raise TerminalError("could not make {} private: {}".format(
                path, exc.strerror or exc))


def cli_home(engine_key: str) -> str:
    """The private scratch directory an engine's interactive CLI starts in.

    One per engine per node, kept between openings so the CLI's own project
    memory - the trust it was given for that folder, the sessions it lists
    for ``--resume`` - applies to the next opening too. Nothing Puppy owns is
    kept there; a reboot may clear it like the rest of the temporary
    directory, and the next opening simply makes it again.
    """
    from puppy.drivers import engine_keys
    engine_key = str(engine_key or "")
    if engine_key not in engine_keys():
        raise TerminalError("unknown engine")
    root = cli_home_root()
    _private_directory(root)
    path = os.path.join(root, engine_key)
    _private_directory(path)
    return path


async def _start_folder(cwd: str):
    """Where a terminal opens: the folder it was asked for, the root when
    there is none. Found out before the terminal exists, because a drive that
    does not answer takes a while to say so."""
    try:
        place = await places.visit(cwd)
    except places.NotAnswering as exc:
        raise TerminalError(str(exc))
    return place if place.directory else await places.visit("/")


def _engine_cli(engine_key: str):
    """The driver and the executable behind an engine key, for a terminal
    that runs the CLI itself. Refused like a turn would be: no binary, or the
    vendor updater rewriting the package right now."""
    from puppy import cli_upgrade
    from puppy.drivers import get_driver
    try:
        driver = get_driver(str(engine_key or ""))
    except KeyError:
        raise TerminalError("unknown engine")
    binary = driver.resolved_binary()
    if not binary:
        raise TerminalError("{} is not installed on this backend".format(driver.label))
    if cli_upgrade.is_running(driver.key):
        raise TerminalError("{} is being updated on this backend".format(driver.label))
    return driver, binary


def _plain_terminal_text(raw: bytes, max_chars: int, max_lines: int) -> str:
    """Return a bounded shell-oriented view without terminal controls."""
    text = raw.decode("utf-8", errors="replace")
    text = _OSC_RE.sub("", text)
    text = _CSI_RE.sub("", text)
    text = _ESC_RE.sub("", text)
    text = _CONTROL_RE.sub("", text)
    # Newlines reset the cursor, so earlier lines cannot affect the requested
    # tail. Strip escape sequences first: an OSC payload can contain newlines.
    sources = text.split("\n")
    if max_lines > 0:
        sources = sources[-max_lines:]
    rendered = []
    for source in sources:
        # A final CR changes only the cursor, not the displayed line. Ordinary
        # LF/CRLF output (including very long lines) needs no per-character work.
        source = source.rstrip("\r")
        if not any(control in source for control in ("\r", "\b", "\t")):
            rendered.append(source.rstrip())
            continue
        line = []
        cursor = 0
        for char in source:
            if char == "\r":
                cursor = 0
                continue
            if char == "\b":
                cursor = max(0, cursor - 1)
                continue
            if char == "\t":
                spaces = 8 - (cursor % 8)
                for _ in range(spaces):
                    if cursor < len(line):
                        line[cursor] = " "
                    else:
                        line.append(" ")
                    cursor += 1
                continue
            if cursor < len(line):
                line[cursor] = char
            else:
                line.append(char)
            cursor += 1
        rendered.append("".join(line).rstrip())
    result = "\n".join(rendered).rstrip()
    if len(result) > max_chars:
        result = result[-max_chars:]
    return result


class _Viewer:
    """One ordered output queue so replay always precedes live PTY bytes."""

    def __init__(self, ws):
        self.ws = ws
        self.queue = asyncio.Queue(maxsize=512)
        self.queued_bytes = 0
        self.closed = False
        self.task = asyncio.ensure_future(self._run())

    def _put(self, item) -> None:
        if self.closed:
            return
        try:
            size = len(item[1]) if item is not None and item[0] == "bytes" else 0
            if self.queued_bytes + size > MAX_VIEWER_OUTPUT:
                raise asyncio.QueueFull
            self.queue.put_nowait(item)
            self.queued_bytes += size
        except asyncio.QueueFull:
            self.cancel()
            asyncio.ensure_future(self.ws.close(
                code=1011, message=b"terminal viewer could not keep up"))

    def send_bytes(self, data: bytes) -> None:
        self._put(("bytes", bytes(data)))

    def send_json(self, payload: dict) -> None:
        self._put(("json", dict(payload)))

    def finish(self) -> None:
        self._put(None)

    def cancel(self) -> None:
        self.closed = True
        self.task.cancel()

    async def _run(self) -> None:
        try:
            while True:
                item = await self.queue.get()
                if item is None:
                    break
                kind, payload = item
                if kind == "bytes":
                    self.queued_bytes -= len(payload)
                    await self.ws.send_bytes(payload)
                else:
                    await self.ws.send_json(payload)
        except (asyncio.CancelledError, Exception):
            pass
        finally:
            self.closed = True
            try:
                await self.ws.close()
            except Exception:
                pass


class TerminalInstance:
    """One PTY process, its viewers, transcript, and serialized input."""

    def __init__(self, terminal_id: str, command: str, cwd: str, cols: int,
                 rows: int, origin: str = "user", owner_session=None,
                 engine: str = "", engine_label: str = ""):
        self.terminal_id = normalize_terminal_id(terminal_id)
        if origin not in ("user", "agent"):
            raise TerminalError("invalid terminal origin")
        self.origin = origin
        self.owner_session = int(owner_session) if owner_session is not None else None
        self.command = command
        self.cwd = cwd
        # The engine whose interactive CLI this terminal runs, or "" for a
        # shell; its label names the process in the terminal's own messages.
        self.engine = str(engine or "")
        self.engine_label = str(engine_label or self.engine)
        self.cols = cols
        self.rows = rows
        self.pid = None
        self.master = None
        self.running = False
        self.closed = False
        self.started_at = 0.0
        self.ended_reason = ""
        self.viewers = {}
        self.input_lock = asyncio.Lock()
        self.write_ready = None
        self.lifecycle_lock = asyncio.Lock()
        self.raw_chunks = collections.deque()
        self.raw_size = 0
        self.output_sequence = 0
        self.output_truncated = False
        self.output_event = asyncio.Event()
        # (output sequence when written, bytes) of the latest agent inputs
        self.agent_inputs = collections.deque(maxlen=AGENT_INPUTS)
        self.idle_task = None
        self.end_task = None

    def viewer_count(self) -> int:
        return len(self.viewers)

    def status_payload(self) -> dict:
        return {
            "type": "status", "terminal_id": self.terminal_id,
            "running": self.running, "command": self.command, "cwd": self.cwd,
            "engine": self.engine or None,
            "cols": self.cols, "rows": self.rows,
            "sequence": self.output_sequence,
            "replay_truncated": self.output_truncated,
            "reason": self.ended_reason,
        }

    def _cancel_idle(self) -> None:
        if self.idle_task is not None:
            self.idle_task.cancel()
            self.idle_task = None

    def _arm_idle(self) -> None:
        self._cancel_idle()
        seconds = config.get("terminal.idle_timeout")
        if not seconds or self.viewers or not self.running:
            return

        async def later():
            try:
                await asyncio.sleep(seconds)
            except asyncio.CancelledError:
                return
            if not self.viewers and self.running:
                await self.stop("No viewers for {} seconds".format(seconds))

        self.idle_task = asyncio.ensure_future(later())

    def touch(self) -> None:
        """Restart the no-viewer grace period after agent-side activity."""
        if self.running and not self.viewers:
            self._arm_idle()

    async def start(self, place) -> None:
        global _active_terminals
        if self.running:
            return
        try:
            argv = shlex.split(self.command)
            if not argv:
                raise ValueError
        except Exception:
            raise TerminalError("bad terminal command")
        # the fork below still holds Puppy's own sockets until it has become
        # the program, which must not be in a drive's hands
        argv, cwd = places.launch(place, argv)
        env = clean_env(dict(os.environ))
        env["TERM"] = "xterm-256color"
        if not env.get("HOME"):
            env["HOME"] = service_home()

        try:
            pid, master = pty.fork()
        except OSError:
            raise TerminalError("could not start terminal")
        if pid == 0:
            try:
                os.chdir(cwd or "/")
                os.execvpe(argv[0], argv, env)
            except Exception:
                os._exit(127)

        try:
            _set_winsize(master, self.cols, self.rows)
            os.set_blocking(master, False)
            asyncio.get_event_loop().add_reader(master, self._on_readable)
        except Exception:
            try:
                os.close(master)
            except OSError:
                pass
            await _reap(pid)
            raise TerminalError("could not initialize terminal")
        self.pid = pid
        self.master = master
        self.running = True
        self.started_at = time.time()
        _active_terminals += 1
        _state_changed()
        self._arm_idle()
        log.info("Terminal %s spawned pid=%s cmd=%r", self.terminal_id, pid,
                 self.command)

    def _wake_output_waiters(self) -> None:
        event = self.output_event
        self.output_event = asyncio.Event()
        event.set()

    def _append_output(self, data: bytes) -> None:
        start = self.output_sequence
        self.output_sequence += len(data)
        self.raw_chunks.append((start, self.output_sequence, bytes(data)))
        self.raw_size += len(data)
        while self.raw_size > MAX_RAW_OUTPUT and len(self.raw_chunks) > 1:
            _start, _end, dropped = self.raw_chunks.popleft()
            self.raw_size -= len(dropped)
            self.output_truncated = True
        for viewer in list(self.viewers.values()):
            viewer.send_bytes(data)
        self._wake_output_waiters()

    def _on_readable(self) -> None:
        if not self.running or self.master is None:
            return
        chunks = []
        size = 0
        ended = False
        while size < OUTPUT_READ_BUDGET:
            try:
                data = os.read(self.master, OUTPUT_READ_BUDGET - size)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                data = b""
            if not data:
                ended = True
                break
            chunks.append(data)
            size += len(data)
        if chunks:
            self._append_output(b"".join(chunks))
        if not ended:
            return
        try:
            asyncio.get_event_loop().remove_reader(self.master)
        except Exception:
            pass
        if self.end_task is None:
            self.end_task = asyncio.ensure_future(self._natural_end())

    def _raw_since(self, sequence=None):
        if sequence is None:
            sequence = self.raw_chunks[0][0] if self.raw_chunks else self.output_sequence
        try:
            sequence = max(0, int(sequence))
        except (TypeError, ValueError):
            sequence = 0
        oldest = self.raw_chunks[0][0] if self.raw_chunks else self.output_sequence
        truncated = sequence < oldest
        sequence = max(sequence, oldest)
        pieces = []
        for start, end, data in self.raw_chunks:
            if end <= sequence:
                continue
            offset = max(0, sequence - start)
            pieces.append(data[offset:])
        return b"".join(pieces), truncated

    def transcript(self, sequence=None, max_chars: int = 16000,
                   max_lines: int = 200) -> dict:
        max_chars = _bounded_int(max_chars, 16000, 1, MAX_AGENT_TEXT)
        max_lines = _bounded_int(max_lines, 200, 1, 2000)
        raw, truncated = self._raw_since(sequence)
        return {
            "terminal_id": self.terminal_id,
            "running": self.running,
            "sequence": self.output_sequence,
            "truncated": truncated or self.output_truncated,
            "output": _plain_terminal_text(raw, max_chars, max_lines),
            "command": self.command,
            "cwd": self.cwd,
            "reason": self.ended_reason,
        }

    def last_agent_input(self):
        """The output sequence at the last input an agent sent here, or None."""
        return self.agent_inputs[-1][0] if self.agent_inputs else None

    def _oldest(self) -> int:
        return self.raw_chunks[0][0] if self.raw_chunks else self.output_sequence

    def _echoes(self, raw_start: int, raw: bytes) -> list:
        """Where the terminal may be echoing an agent's own input back, as
        (start, end) sequences: from the input to the end of the line it
        leaves the cursor on - its max(lines, 1)-th newline, raw bytes, so a
        wrapped command line is one line - when that comes within twice the
        input's length and ECHO_SLACK. An input still short of it covers
        everything after it so far (the line is still being echoed, or was
        typed without Enter); one followed by that much output with no line
        end, a full-screen program's redraw, covers nothing."""
        end = raw_start + len(raw)
        regions = []
        for mark, data in self.agent_inputs:
            if mark < raw_start or mark >= end:
                continue
            lines = max(1, data.count(b"\n") + data.count(b"\r") - data.count(b"\r\n"))
            position = mark - raw_start
            limit = position + 2 * len(data) + ECHO_SLACK
            found, cursor = 0, position
            while found < lines:
                newline = raw.find(b"\n", cursor, limit)
                if newline < 0:
                    break
                found, cursor = found + 1, newline + 1
            if found == lines:
                regions.append((mark, raw_start + cursor))
            elif len(raw) < limit:
                regions.append((mark, end))
        return regions

    @staticmethod
    def _match_text(raw: bytes) -> str:
        text = raw.decode("utf-8", errors="replace")
        text = _OSC_RE.sub("", text)
        text = _CSI_RE.sub("", text)
        text = _ESC_RE.sub("", text)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        return _MATCH_CONTROL_RE.sub("", text)

    def _search(self, text: str, start: int):
        """Where text stands in the output after start: "output" anywhere
        outside the echoes of an agent's own input, "echo" only on them,
        else None. The output is read as text stripped of terminal controls
        (a carriage return a line break), never rendered: a wait reads it
        again and again."""
        # an input whose echo bound ends before the start cannot reach it
        base = min([start] + [mark for mark, data in self.agent_inputs
                              if mark + 2 * len(data) + ECHO_SLACK > start])
        raw_start = max(base, self._oldest())
        raw, _truncated = self._raw_since(raw_start)
        end = raw_start + len(raw)
        cursor = max(start, raw_start)
        shown, echoed = [], []
        for first, last in sorted(self._echoes(raw_start, raw)):
            first = max(first, cursor)
            if last <= first:
                continue
            if first > cursor:
                shown.append((cursor, first))
            echoed.append((first, last))
            cursor = last
        shown.append((cursor, end))
        piece = lambda first, last: self._match_text(raw[first - raw_start:last - raw_start])
        if any(last > first and text in piece(first, last) for first, last in shown):
            return "output"
        if any(text in piece(first, last) for first, last in echoed):
            return "echo"
        return None

    async def wait_for(self, text: str = "", sequence=None, timeout_ms: int = 5000,
                       exit_requested: bool = False, quiet_ms: int = 0) -> dict:
        """Wait for text, the process's exit or a quiet interval. The text
        is looked for after sequence - by default the last input an agent
        sent here, else everything retained - and never on the line the
        terminal echoes an agent's own input on, which holds the very text
        a command was told to print."""
        timeout_ms = _bounded_int(timeout_ms, 5000, 0, 30000)
        quiet_ms = _bounded_int(quiet_ms, 0, 0, 10000)
        if sequence is None:
            start = self.last_agent_input()
            basis = "input" if start is not None else "all"
            shown_from = start
        else:
            start = _bounded_int(sequence, 0, 0, 1 << 62)
            basis, shown_from = "given", start
        if start is None:
            start = self._oldest()
        deadline = time.monotonic() + timeout_ms / 1000.0
        last_sequence = self.output_sequence
        quiet_since = time.monotonic()
        read_at = 0.0
        found = None

        def result(**flags):
            snapshot = self.transcript(sequence=shown_from)
            snapshot.update(flags, searched_after=start, basis=basis)
            return snapshot

        while True:
            # output arriving without pause wakes the wait for every burst;
            # it reads at most every MATCH_EVERY
            pause = min(read_at + MATCH_EVERY, deadline) - time.monotonic()
            if pause > 0:
                await asyncio.sleep(pause)
            event = self.output_event
            read_at = time.monotonic()
            if text:
                found = self._search(text, start)
                if found == "output":
                    return result(matched=True)
            if exit_requested and not self.running:
                return result(exited=True)
            now = time.monotonic()
            if self.output_sequence != last_sequence:
                last_sequence = self.output_sequence
                quiet_since = now
            if quiet_ms and (now - quiet_since) * 1000 >= quiet_ms:
                return result(quiet=True)
            remaining = deadline - now
            if remaining <= 0:
                return result(timed_out=True, echo_only=found == "echo")
            try:
                await asyncio.wait_for(event.wait(), timeout=min(remaining, 0.25))
            except asyncio.TimeoutError:
                pass

    async def _wait_writable(self, deadline: float) -> None:
        loop = asyncio.get_running_loop()
        master = self.master
        if master is None or not self.running:
            raise TerminalError("Terminal {} has ended".format(self.terminal_id))
        ready = loop.create_future()
        self.write_ready = ready

        def writable():
            if not ready.done():
                ready.set_result(None)

        try:
            loop.add_writer(master, writable)
            await asyncio.wait_for(ready, max(0, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            raise TerminalError("terminal input timed out")
        finally:
            # Closing the PTY already removed the watcher. Its fd may now
            # belong to an unrelated resource, so never remove it again.
            if self.master == master:
                loop.remove_writer(master)
            self.write_ready = None

    def _close_master(self) -> None:
        master, self.master = self.master, None
        if master is None:
            return
        loop = asyncio.get_running_loop()
        loop.remove_reader(master)
        loop.remove_writer(master)
        if self.write_ready is not None and not self.write_ready.done():
            self.write_ready.set_result(None)
        try:
            os.close(master)
        except OSError:
            pass

    async def write(self, data: bytes, source: str = "user"):
        """Write input; answers the output sequence it was written at (what
        it causes comes after), and remembers an agent's input so a wait can
        look past its echo."""
        if not isinstance(data, (bytes, bytearray)) or not data:
            return self.output_sequence
        if len(data) > MAX_INPUT:
            raise TerminalError("terminal input is too large")
        if not self.running or self.master is None:
            raise TerminalError("Terminal {} has ended".format(self.terminal_id))
        if source == "agent":
            self._broadcast_json({
                "type": "agent_input", "terminal_id": self.terminal_id})
        async with self.input_lock:
            mark = self.output_sequence
            if source == "agent":
                self.agent_inputs.append((mark, bytes(data)))
            offset = 0
            pending = memoryview(data)
            deadline = time.monotonic() + 5.0
            while offset < len(data):
                if not self.running or self.master is None:
                    raise TerminalError("Terminal {} has ended".format(
                        self.terminal_id))
                try:
                    written = os.write(self.master, pending[offset:])
                except (BlockingIOError, InterruptedError):
                    if time.monotonic() >= deadline:
                        raise TerminalError("terminal input timed out")
                    await self._wait_writable(deadline)
                    continue
                except OSError:
                    raise TerminalError("Terminal {} has ended".format(
                        self.terminal_id))
                if written <= 0:
                    raise TerminalError("terminal input failed")
                offset += written
        return mark

    async def resize(self, cols: int, rows: int) -> None:
        cols = _bounded_int(cols, 80, 10, 500)
        rows = _bounded_int(rows, 24, 4, 300)
        if (cols, rows) == (self.cols, self.rows):
            return
        self.cols, self.rows = cols, rows
        if self.running and self.master is not None:
            # TIOCSWINSZ signals the foreground process group itself. A second
            # SIGWINCH to the shell pid can cause an unnecessary TUI redraw.
            _set_winsize(self.master, self.cols, self.rows)

    def _broadcast_json(self, payload: dict) -> None:
        for viewer in list(self.viewers.values()):
            viewer.send_json(payload)

    async def attach_viewer(self, ws) -> None:
        if self.closed:
            raise TerminalError("Terminal {} is closed".format(self.terminal_id))
        self._cancel_idle()
        viewer = _Viewer(ws)
        viewer.send_json(self.status_payload())
        viewer.send_json(_binding_payload(self))
        raw, _truncated = self._raw_since(None)
        for offset in range(0, len(raw), 65536):
            viewer.send_bytes(raw[offset:offset + 65536])
        self.viewers[ws] = viewer
        _state_changed()
        if not self.running:
            viewer.finish()

    def detach_viewer(self, ws) -> None:
        viewer = self.viewers.pop(ws, None)
        if viewer is not None:
            viewer.cancel()
        if not self.viewers and self.running:
            self._arm_idle()
        _state_changed()

    def binding_changed(self) -> None:
        self._broadcast_json(_binding_payload(self))

    async def _natural_end(self) -> None:
        # The PTY has closed and its process is normally gone with it, but one
        # that closed its own ends may live on: it is looked for, never waited
        # for in a thread, and Close still ends it meanwhile.
        while self.running and not await workers.child_exit(self.pid, limit=1.0):
            pass
        async with self.lifecycle_lock:
            if not self.running:
                return
            # An engine CLI that exits (its /quit, a crash) ends the terminal
            # under its own name: there is no shell left to fall back to.
            self._finish("{} ended".format(self.engine_label) if self.engine
                         else "Terminal ended")

    def _finish(self, reason: str) -> None:
        global _active_terminals
        if not self.running:
            return
        self.running = False
        self.ended_reason = reason
        self._cancel_idle()
        self._close_master()
        _active_terminals = max(0, _active_terminals - 1)
        _state_changed()
        self._wake_output_waiters()
        payload = self.status_payload()
        for viewer in list(self.viewers.values()):
            viewer.send_json(payload)
            viewer.finish()
        log.info("Terminal %s pid=%s ended: %s", self.terminal_id, self.pid,
                 reason)

    async def stop(self, reason: str = "Terminal closed") -> None:
        async with self.lifecycle_lock:
            if not self.running:
                return
            self._close_master()
            await _reap(self.pid)
            self._finish(reason)


def _binding_payload(instance: TerminalInstance) -> dict:
    session_id = instance.owner_session
    session_name = ""
    if session_id is not None:
        try:
            from puppy import db
            session = db.get_session(session_id)
        except Exception:
            session = None
        if session is not None:
            session_name = str(session.get("name") or
                               "session {}".format(session_id))[:200]
        else:
            session_id = None
    return {
        "type": "binding", "terminal_id": instance.terminal_id,
        "session_id": session_id, "session_name": session_name,
    }


class TerminalRegistry:
    """Process-local catalog for ephemeral identified terminal instances."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.instances = {}
        self.bindings = {}
        self.used_ids = set()
        self.stopped = False

    @staticmethod
    def _normalize_owner(owner_session):
        if owner_session is None:
            return None
        if isinstance(owner_session, bool):
            raise TerminalError("invalid terminal session identity")
        try:
            owner_session = int(owner_session)
        except (TypeError, ValueError):
            raise TerminalError("invalid terminal session identity")
        if owner_session <= 0:
            raise TerminalError("invalid terminal session identity")
        return owner_session

    def _new_id(self) -> str:
        for _ in range(4096):
            terminal_id = "".join(
                secrets.choice(TERMINAL_ID_ALPHABET) for _ in range(4))
            if not any(char.isalpha() for char in terminal_id) or \
                    not any(char.isdigit() for char in terminal_id):
                continue
            if terminal_id not in self.used_ids:
                self.used_ids.add(terminal_id)
                return terminal_id
        raise TerminalError("could not allocate a unique Terminal ID")

    def _bind_locked(self, instance: TerminalInstance, owner_session) -> None:
        owner_session = self._normalize_owner(owner_session)
        affected = {instance.terminal_id}
        previous_owner = instance.owner_session
        if previous_owner is not None:
            self.bindings.pop(previous_owner, None)
        if owner_session is not None:
            previous_id = self.bindings.get(owner_session)
            if previous_id and previous_id != instance.terminal_id:
                previous = self.instances.get(previous_id)
                if previous is not None:
                    previous.owner_session = None
                    affected.add(previous_id)
            self.bindings[owner_session] = instance.terminal_id
        instance.owner_session = owner_session
        for terminal_id in affected:
            changed = self.instances.get(terminal_id)
            if changed is not None:
                changed.binding_changed()

    async def create(self, command: str = "", cwd: str = "", cols: int = 80,
                     rows: int = 24, origin: str = "user",
                     owner_session=None, engine: str = "") -> TerminalInstance:
        engine = str(engine or "")
        engine_label = ""
        if engine:
            # The node chooses both the command and the directory: the
            # engine's resolved binary, run bare so it opens its interactive
            # session, in the private scratch home kept for that engine.
            if str(command or "").strip() or str(cwd or "").strip():
                raise TerminalError(
                    "an engine terminal takes neither a command nor a directory")
            driver, binary = _engine_cli(engine)
            engine, engine_label = driver.key, driver.label
            command = shlex.quote(binary)
            cwd = cli_home(engine)
        command = str(command or "").strip() or config.get(
            "terminal.command", "/bin/bash -l")
        cwd = str(cwd or "").strip() or service_home()
        cols = _bounded_int(cols, 80, 10, 500)
        rows = _bounded_int(rows, 24, 4, 300)
        owner_session = self._normalize_owner(owner_session)
        place = await _start_folder(cwd)
        async with self.lock:
            if self.stopped:
                raise TerminalError("Puppy is stopping")
            instance = TerminalInstance(
                self._new_id(), command, place.path, cols, rows, origin, owner_session,
                engine=engine, engine_label=engine_label)
            self.instances[instance.terminal_id] = instance
            if owner_session is not None:
                self._bind_locked(instance, owner_session)
        try:
            await instance.start(place)
        except Exception:
            async with self.lock:
                self.instances.pop(instance.terminal_id, None)
                if owner_session is not None and \
                        self.bindings.get(owner_session) == instance.terminal_id:
                    self.bindings.pop(owner_session, None)
            raise
        _state_changed()
        return instance

    def get(self, terminal_id) -> TerminalInstance:
        terminal_id = normalize_terminal_id(terminal_id)
        instance = self.instances.get(terminal_id)
        if instance is None or instance.closed:
            raise TerminalError(
                "Terminal {} is closed or unknown".format(terminal_id))
        return instance

    async def close(self, terminal_id, reason: str = "Closed by user") -> bool:
        terminal_id = normalize_terminal_id(terminal_id)
        async with self.lock:
            instance = self.instances.pop(terminal_id, None)
            if instance is None or instance.closed:
                return False
            instance.closed = True
            if instance.owner_session is not None and \
                    self.bindings.get(instance.owner_session) == terminal_id:
                self.bindings.pop(instance.owner_session, None)
            instance.owner_session = None
        await instance.stop(reason)
        _state_changed()
        return True

    async def bind(self, terminal_id, session_id=None) -> TerminalInstance:
        terminal_id = normalize_terminal_id(terminal_id)
        session_id = self._normalize_owner(session_id)
        async with self.lock:
            instance = self.instances.get(terminal_id)
            if instance is None or instance.closed:
                raise TerminalError(
                    "Terminal {} is closed or unknown".format(terminal_id))
            if not instance.running:
                raise TerminalError(
                    "Terminal {} has ended".format(terminal_id))
            self._bind_locked(instance, session_id)
            _state_changed()
            return instance

    async def clear_session_binding(self, session_id: int) -> None:
        session_id = self._normalize_owner(session_id)
        async with self.lock:
            terminal_id = self.bindings.pop(session_id, None)
            instance = self.instances.get(terminal_id) if terminal_id else None
            if instance is not None:
                instance.owner_session = None
                instance.binding_changed()
        _state_changed()

    async def clear_session_bindings(self) -> None:
        async with self.lock:
            self.bindings = {}
            for instance in self.instances.values():
                if instance.owner_session is not None:
                    instance.owner_session = None
                    instance.binding_changed()
        _state_changed()

    async def linked_terminal(self, session_id: int) -> TerminalInstance:
        """Return this chat's current terminal without allocating a new one."""
        session_id = self._normalize_owner(session_id)
        async with self.lock:
            terminal_id = self.bindings.get(session_id)
            instance = self.instances.get(terminal_id) if terminal_id else None
            if instance is None or instance.closed:
                raise TerminalError("No shared Terminal is linked to this session")
            return instance

    async def agent_terminal(self, session_id: int, requested_id=None,
                             fresh: bool = False) -> TerminalInstance:
        session_id = self._normalize_owner(session_id)
        if fresh:
            from puppy import db
            session = db.get_session(session_id) or {}
            return await self.create(
                cwd=session.get("cwd") or service_home(), origin="agent",
                owner_session=session_id)
        explicit = requested_id is not None and str(requested_id).strip() != ""
        if explicit:
            return await self.bind(requested_id, session_id)
        async with self.lock:
            terminal_id = self.bindings.get(session_id)
            instance = self.instances.get(terminal_id) if terminal_id else None
            if instance is not None and instance.running and not instance.closed:
                return instance
        from puppy import db
        session = db.get_session(session_id) or {}
        return await self.create(
            cwd=session.get("cwd") or service_home(), origin="agent",
            owner_session=session_id)

    def instance_payloads(self) -> list:
        return [{
            "id": instance.terminal_id,
            "origin": instance.origin,
            "running": instance.running,
            "viewers": instance.viewer_count(),
            "session_id": instance.owner_session,
            "command": instance.command,
            "cwd": instance.cwd,
            "engine": instance.engine or None,
            "created_at": instance.started_at,
        } for instance in self.instances.values()]

    def engine_instances(self, engine: str) -> list:
        """The live terminals running one engine's interactive CLI - a
        process of that CLI as much as a turn is, so its updater waits."""
        engine = str(engine or "")
        return [instance for instance in self.instances.values()
                if instance.running and not instance.closed and
                instance.engine == engine]

    async def stop(self, reason: str) -> None:
        async with self.lock:
            instances = list(self.instances.values())
            self.instances = {}
            self.bindings = {}
            for instance in instances:
                instance.closed = True
                instance.owner_session = None
        if instances:
            await asyncio.gather(
                *(instance.stop(reason) for instance in instances),
                return_exceptions=True)


def idle_settings_changed() -> None:
    if _manager is not None:
        for instance in list(_manager.instances.values()):
            instance._arm_idle()


def manager() -> TerminalRegistry:
    global _manager
    if _manager is None:
        _manager = TerminalRegistry()
    return _manager


def running_pids() -> dict:
    """pid -> terminal ID for every terminal whose process is up, so the host
    box's process tree can open its tab from the row. Read on the event loop;
    never creates the registry."""
    if _manager is None:
        return {}
    return {instance.pid: instance.terminal_id
            for instance in list(_manager.instances.values())
            if instance.running and type(instance.pid) is int and instance.pid > 0}


def _request_spec(source) -> dict:
    if "cmd" in source:
        raise TerminalError("cmd is unsupported; use command")
    command = source.get("command") or ""
    cwd = source.get("cwd") or ""
    engine = source.get("engine") or ""
    if not isinstance(command, str) or "\x00" in command or \
            len(command) > MAX_COMMAND:
        raise TerminalError("invalid terminal command")
    if not isinstance(cwd, str) or "\x00" in cwd or len(cwd) > MAX_CWD:
        raise TerminalError("invalid terminal working directory")
    if not isinstance(engine, str) or len(engine) > 64:
        raise TerminalError("invalid terminal engine")
    command = command.strip()
    cwd = cwd.strip()
    engine = engine.strip()
    if engine and (command or cwd):
        raise TerminalError(
            "an engine terminal takes neither a command nor a directory")
    return {
        "command": command,
        "cwd": cwd,
        "engine": engine,
        "cols": _bounded_int(source.get("cols"), 80, 10, 500),
        "rows": _bounded_int(source.get("rows"), 24, 4, 300),
    }


async def h_instances(request: web.Request):
    return web.json_response({"instances": manager().instance_payloads()})


async def h_create(request: web.Request):
    if request.app.get("puppy_snapshot_busy"):
        return web.json_response(
            {"error": "Puppy backup or restore in progress"}, status=503)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid terminal request"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid terminal request"}, status=400)
    owner = body.get("session_id")
    if owner is not None:
        try:
            owner = TerminalRegistry._normalize_owner(owner)
        except TerminalError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        from puppy import db
        if db.get_session(owner) is None:
            return web.json_response({"error": "session not found"}, status=404)
    try:
        spec = _request_spec(body)
        instance = await manager().create(
            **spec, origin="user", owner_session=owner)
    except TerminalError as exc:
        return web.json_response({"error": str(exc)}, status=409)
    terminal_payload = next(item for item in manager().instance_payloads()
                            if item["id"] == instance.terminal_id)
    return web.json_response({
        "ok": True, "terminal": terminal_payload,
        **_binding_payload(instance),
    }, status=201)


async def h_close(request: web.Request):
    if request.app.get("puppy_snapshot_busy"):
        return web.json_response(
            {"error": "Puppy backup or restore in progress"}, status=503)
    try:
        terminal_id = normalize_terminal_id(request.match_info.get("terminal_id"))
        closed = await manager().close(terminal_id)
    except TerminalError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    if not closed:
        return web.json_response(
            {"error": "Terminal {} is closed or unknown".format(terminal_id)},
            status=404)
    return web.json_response({"ok": True, "id": terminal_id})


async def h_binding_get(request: web.Request):
    try:
        instance = manager().get(request.match_info.get("terminal_id"))
    except TerminalError as exc:
        return web.json_response({"error": str(exc)}, status=404)
    return web.json_response({"ok": True, **_binding_payload(instance)})


async def h_binding_set(request: web.Request):
    if request.app.get("puppy_snapshot_busy"):
        return web.json_response(
            {"error": "Puppy backup or restore in progress"}, status=503)
    try:
        body = await request.json()
    except Exception:
        return web.json_response(
            {"error": "invalid terminal binding request"}, status=400)
    raw_session = body.get("session_id") if isinstance(body, dict) else None
    try:
        session_id = TerminalRegistry._normalize_owner(raw_session)
    except TerminalError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    from puppy import db
    if db.get_session(session_id) is None:
        return web.json_response({"error": "session not found"}, status=404)
    try:
        instance = await manager().bind(
            request.match_info.get("terminal_id"), session_id)
    except TerminalError as exc:
        return web.json_response({"error": str(exc)}, status=404)
    log.info("Terminal %s linked to session %s", instance.terminal_id, session_id)
    return web.json_response({"ok": True, **_binding_payload(instance)})


async def h_binding_clear(request: web.Request):
    if request.app.get("puppy_snapshot_busy"):
        return web.json_response(
            {"error": "Puppy backup or restore in progress"}, status=503)
    try:
        instance = await manager().bind(
            request.match_info.get("terminal_id"), None)
    except TerminalError as exc:
        return web.json_response({"error": str(exc)}, status=404)
    log.info("Terminal %s unlinked", instance.terminal_id)
    return web.json_response({"ok": True, **_binding_payload(instance)})


async def _serve_viewer(request: web.Request, instance: TerminalInstance) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 20)
    await ws.prepare(request)
    live_websockets.track(request, ws)
    if request.app.get("puppy_snapshot_busy"):
        await ws.close(code=1013, message=b"Puppy backup or restore in progress")
        return ws
    try:
        await instance.attach_viewer(ws)
    except TerminalError as exc:
        try:
            await ws.send_json({"type": "error", "text": str(exc)})
        except Exception:
            pass
        await ws.close()
        return ws
    log.info("Terminal %s viewer attached (%s total) for %s",
             instance.terminal_id, instance.viewer_count(), request.remote)
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                try:
                    await instance.write(msg.data, source="user")
                except TerminalError:
                    break
            elif msg.type == WSMsgType.TEXT:
                try:
                    ctl = json.loads(msg.data)
                    if isinstance(ctl, dict) and ctl.get("type") == "resize":
                        await instance.resize(ctl.get("cols"), ctl.get("rows"))
                except Exception:
                    pass
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break
    finally:
        instance.detach_viewer(ws)
        log.info("Terminal %s viewer detached (%s left)",
                 instance.terminal_id, instance.viewer_count())
    return ws


async def ws_terminal_instance(request: web.Request):
    try:
        instance = manager().get(request.match_info.get("terminal_id"))
    except TerminalError as exc:
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 20)
        await ws.prepare(request)
        await ws.send_json({"type": "error", "text": str(exc)})
        await ws.close()
        return ws
    return await _serve_viewer(request, instance)


async def shutdown() -> None:
    if _manager is not None:
        _manager.stopped = True
        await _manager.stop("Puppy is shutting down")


def register(app: web.Application) -> None:
    app.router.add_get("/api/terminal/instances", h_instances)
    app.router.add_post("/api/terminal/instances", h_create)
    app.router.add_delete(
        "/api/terminal/instances/{terminal_id:[A-Z0-9]{4}}", h_close)
    app.router.add_get(
        "/api/terminal/instances/{terminal_id:[A-Z0-9]{4}}/binding",
        h_binding_get)
    app.router.add_post(
        "/api/terminal/instances/{terminal_id:[A-Z0-9]{4}}/binding",
        h_binding_set)
    app.router.add_delete(
        "/api/terminal/instances/{terminal_id:[A-Z0-9]{4}}/binding",
        h_binding_clear)
    app.router.add_get(
        "/api/ws/terminal/{terminal_id:[A-Z0-9]{4}}", ws_terminal_instance)

    async def on_startup(_app):
        manager().stopped = False
        from puppy import terminal_agent
        await terminal_agent.start(_app)

    async def on_cleanup(_app):
        from puppy import terminal_agent
        await terminal_agent.stop(_app)
        await shutdown()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)


async def _reap(pid: int) -> None:
    for sig, wait in ((signal.SIGHUP, 0.5), (signal.SIGTERM, 1.0),
                      (signal.SIGKILL, 2.0)):
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
            if done == pid:
                return
        except ChildProcessError:
            return
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        await asyncio.sleep(wait)
    if not await workers.child_exit(pid, limit=2.0):
        # It waits in the kernel, past any signal - for a drive that does not
        # answer, say. Closing its terminal does not wait with it.
        log.warning("process %s of a terminal cannot be ended yet", pid)
        asyncio.ensure_future(workers.child_exit(pid))
