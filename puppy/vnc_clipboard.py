"""The remote machine's clipboard, as RFB carries it.

RFB has two ways.  Every server may send its clipboard as Latin-1 text the
moment something is copied there, and take ours the same way.  A server that
answers the Extended Clipboard pseudo-encoding speaks a richer one: UTF-8, and
an owner that only says it has text and hands it over when asked.

A connection owns one ``RemoteClipboard``: it reads what the server says, keeps
what is known about the clipboard on that machine, and answers for the text
Puppy put there.  Nothing here reaches a viewer or a disk.
"""
from __future__ import annotations

import asyncio
import logging
import struct
import time
import zlib

log = logging.getLogger("puppy.vnc.clipboard")

ENC_EXTENDED_CLIPBOARD = -1063131698      # 0xC0A1E5CE

FORMAT_TEXT = 1 << 0
FORMATS = 0xFFFF
CAPS = 1 << 24
REQUEST = 1 << 25
PEEK = 1 << 26
NOTIFY = 1 << 27
PROVIDE = 1 << 28
_ACTIONS = CAPS | REQUEST | PEEK | NOTIFY | PROVIDE

# Text of the remote clipboard kept, and taken off the wire, at most.
MAX_BYTES = 1 << 20
# How long a copy caused by the agent's last input may take to be announced,
# and how long a server that promised its text, or was asked whether it has
# any, may take to answer.
REACTION = 1.5
ANSWER = 5.0
PEEK_ANSWER = 1.0

UNKNOWN = "unknown"      # the server has said nothing about it
TEXT = "text"            # .text is what was copied there
ANNOUNCED = "announced"  # the server has text and hands it over when asked
OTHER = "other"          # no text: a picture, files, or nothing
LONG = "long"            # text beyond MAX_BYTES
OURS = "ours"            # what Puppy put there


class ClipboardError(Exception):
    """What an agent asked of the clipboard cannot be done."""


def _plain_text(raw: bytes) -> str:
    """Text of the older message.  RFB says Latin-1; servers are seen to send
    UTF-8, which Latin-1 text practically never happens to be, and Windows
    ones their superset of Latin-1."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return _lines(text)


def _lines(text: str) -> str:
    return text.rstrip("\x00").replace("\r\n", "\n").replace("\r", "\n")


def _packed(text: str) -> bytes:
    """One text as the extended form carries it: CRLF lines, a closing NUL."""
    raw = text.replace("\n", "\r\n").encode("utf-8") + b"\x00"
    return zlib.compress(struct.pack(">I", len(raw)) + raw)


def _wire_size(text: str) -> int:
    return len(text.encode("utf-8")) + text.count("\n") + 1


class RemoteClipboard:
    """``send`` writes one complete client message, or does nothing when the
    connection is gone."""

    def __init__(self, send):
        self._send = send
        self._moved = asyncio.Event()
        self.reset()

    def reset(self) -> None:
        """A new connection knows nothing of the last one's clipboard."""
        self.actions = 0             # what an extended server can do
        self.unasked = 0             # bytes of text it takes without asking
        self.state = UNKNOWN
        self.text = ""
        self.changed_at = 0.0
        self.ours = None             # text to hand over when the server asks
        self._wake()

    def _wake(self) -> None:
        moved, self._moved = self._moved, asyncio.Event()
        moved.set()

    def _now_holds(self, state: str, text: str = "") -> None:
        # Text that was announced and then asked for was copied when it was
        # announced; anything else is news.
        if self.state != ANNOUNCED or state not in (TEXT, LONG):
            self.changed_at = time.monotonic()
        self.state = state
        self.text = text
        self._wake()

    # ---- from the server ----

    def plain(self, raw: bytes) -> None:
        text = _plain_text(raw)
        self._now_holds(TEXT if text else OTHER, text)

    def too_long(self) -> None:
        self._now_holds(LONG)

    def extended(self, raw: bytes) -> None:
        """One extended message.  Its frame was read whole, so a message that
        makes no sense is passed over and the connection goes on."""
        if len(raw) < 4:
            return
        flags = struct.unpack_from(">I", raw)[0]
        action = flags & _ACTIONS
        if action & CAPS:
            self._capabilities(flags, raw[4:])
        elif action == NOTIFY:
            self._now_holds(ANNOUNCED if flags & FORMAT_TEXT else OTHER)
        elif action == PROVIDE:
            self._provided(flags, raw[4:])
        elif action == REQUEST:
            if flags & FORMAT_TEXT and self.ours is not None:
                self._extended_send(PROVIDE | FORMAT_TEXT, _packed(self.ours))
        elif action == PEEK:
            self._extended_send(NOTIFY | (FORMAT_TEXT if self.ours is not None else 0))

    def _capabilities(self, flags: int, sizes: bytes) -> None:
        self.actions = flags & _ACTIONS if flags & FORMAT_TEXT else 0
        # one size for each format named, the lowest bit's first
        self.unasked = struct.unpack_from(">I", sizes)[0] \
            if flags & FORMAT_TEXT and len(sizes) >= 4 else 0
        self._extended_send(CAPS | REQUEST | PEEK | NOTIFY | PROVIDE | FORMAT_TEXT,
                            struct.pack(">I", MAX_BYTES))

    def _provided(self, flags: int, packed: bytes) -> None:
        if not flags & FORMAT_TEXT:
            return
        try:
            data = zlib.decompressobj().decompress(packed, MAX_BYTES + 4)
            size = struct.unpack_from(">I", data)[0]
        except (zlib.error, struct.error) as exc:
            log.debug("unreadable clipboard text: %s", exc)
            return
        if size > MAX_BYTES:
            self.too_long()
        elif len(data) >= 4 + size:
            text = _lines(data[4:4 + size].decode("utf-8", errors="replace"))
            self._now_holds(TEXT if text else OTHER, text)

    # ---- to the server ----

    def _extended_send(self, flags: int, data: bytes = b"") -> None:
        self._send(struct.pack(">BxxxiI", 6, -(4 + len(data)), flags) + data)

    def put(self, text: str) -> int:
        """Make ``text`` the remote clipboard, and say how long it is there:
        handed over at once where the server takes it unasked, promised where it
        asks once somebody pastes, and in the older form where it knows no
        other."""
        text = _lines(text)
        if self.actions & PROVIDE and _wire_size(text) <= self.unasked:
            self._extended_send(PROVIDE | FORMAT_TEXT, _packed(text))
        elif self.actions & NOTIFY:
            self._extended_send(NOTIFY | FORMAT_TEXT)
        else:
            try:
                raw = text.encode("latin-1")
            except UnicodeEncodeError as exc:
                raise ClipboardError(
                    "this server's clipboard takes only Western European (Latin-1) "
                    "characters, not {}; use type for this text".format(
                        ascii(text[exc.start])))
            self._send(struct.pack(">BxxxI", 6, len(raw)) + raw)
        self.ours = text
        self._now_holds(OURS, text)
        return len(text)

    # ---- for the agent ----

    async def _until(self, done, seconds: float) -> None:
        """Until ``done()`` holds after some change, at most ``seconds``."""
        deadline = time.monotonic() + seconds
        while not done():
            left = deadline - time.monotonic()
            if left <= 0:
                return
            try:
                await asyncio.wait_for(self._moved.wait(), left)
            except asyncio.TimeoutError:
                return

    async def look(self, acted_at: float = 0.0) -> str:
        """The clipboard's state, its text fetched: ``acted_at`` is when the
        agent last sent input, whose copy may still be on its way."""
        if acted_at > self.changed_at:
            await self._until(lambda: self.changed_at >= acted_at,
                              acted_at + REACTION - time.monotonic())
        if self.state == UNKNOWN and self.actions & PEEK:
            self._extended_send(PEEK)
            await self._until(lambda: self.state != UNKNOWN, PEEK_ANSWER)
        if self.state == ANNOUNCED:
            self._extended_send(REQUEST | FORMAT_TEXT)
            await self._until(lambda: self.state != ANNOUNCED, ANSWER)
        return self.state
