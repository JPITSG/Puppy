#!/usr/bin/env python3
"""No-quota tests for Puppy's built-in VNC client.

Everything runs against a stub RFB server on loopback that speaks the real
protocol: the version and security handshakes, the pixel format and encoding
negotiation, and framebuffer updates in each encoding the client advertises.
No VNC server, viewer, image library or external network is involved, and no
engine is invoked.
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
from pathlib import Path
import os
import random
import re
import shutil
import struct
import time
import sys
import zlib
from types import SimpleNamespace
from unittest.mock import patch

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from tests.scratch import private_root  # noqa: E402

TEST_ROOT = private_root("vnc-")
os.environ["PUPPY_DATA"] = str(TEST_ROOT / "data")

import aiohttp  # noqa: E402
from aiohttp import web as aioweb  # noqa: E402

from puppy import (config, db, protocol, runner, system_prompts, vnc,  # noqa: E402
                   vnc_agent, vnc_clipboard)
from puppy.drivers.claude import ClaudeDriver  # noqa: E402
from puppy.drivers.codex import CodexDriver  # noqa: E402
from puppy.drivers.opencode import OpenCodeDriver  # noqa: E402
from puppy.web import build_app  # noqa: E402
from backend.puppy_backend.app import build_app as backend_app  # noqa: E402


class CaptureSocket:
    """A stand-in for the console sockets the runner announces tabs on."""

    def __init__(self):
        self.messages = []

    async def send_json(self, payload):
        self.messages.append(payload)

    async def send_str(self, payload):
        self.messages.append(json.loads(payload))


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

async def wait_for(predicate, timeout=5.0, label="condition"):
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.01)
    raise AssertionError("timed out waiting for {}".format(label))


def rgba(*colours) -> bytes:
    """Expected framebuffer bytes for a run of (r, g, b) triples."""
    return b"".join(bytes((r, g, b, 255)) for r, g, b in colours)


def wire_pixel(r, g, b) -> bytes:
    """One pixel as the negotiated format puts it on the wire."""
    return bytes((r, g, b, 0))


def cpixel(r, g, b) -> bytes:
    return bytes((r, g, b))


def rect(x, y, width, height, encoding, payload=b"") -> bytes:
    return struct.pack(">HHHHi", x, y, width, height, encoding) + payload


def update(*rects, count=None) -> bytes:
    return struct.pack(">BxH", 0,
                       len(rects) if count is None else count) + b"".join(rects)


class ViewerSocket:
    """A stand-in for the viewer WebSocket the node writes frames to."""

    def __init__(self):
        self.texts = []
        self.frames = []
        self.closed = False

    async def send_str(self, payload):
        self.texts.append(json.loads(payload))

    async def send_bytes(self, payload):
        self.frames.append(bytes(payload))

    async def close(self, *args, **kwargs):
        self.closed = True

    def messages(self, kind):
        return [item for item in self.texts if item.get("type") == kind]

    def pixel_frames(self):
        return [decode_frame(frame) for frame in self.frames]


def decode_frame(frame: bytes) -> dict:
    kind, _, x, y, width, height = struct.unpack_from("<BBHHHH", frame)
    out = {"kind": kind, "x": x, "y": y, "w": width, "h": height}
    if kind == vnc.FRAME_COPY:
        out["sx"], out["sy"] = struct.unpack_from("<HH", frame, 10)
    else:
        out["pixels"] = frame[10:]
        assert len(out["pixels"]) == width * height * 4, out
    return out


class StubVncServer:
    """A scripted RFB server: real handshake, canned framebuffer updates."""

    def __init__(self, width=96, height=64, password="", security=(1, 2),
                 version=b"RFB 003.008\n", name="stub screen",
                 fail_reason=""):
        self.width = width
        self.height = height
        self.password = password
        self.security = security
        self.version = version
        self.name = name
        self.fail_reason = fail_reason
        self.updates = []
        self.pointer_events = []
        self.key_events = []
        self.cut_text = []
        self.requests = []
        self.encodings = []
        self.pixel_format = b""
        self.client_version = b""
        self.server = None
        self.port = 0
        self.connections = 0
        self.auth_failed = False
        # A real server answers a request the moment it has something to send,
        # so the stub holds outstanding requests rather than dropping them.
        self.pending = 0
        self.writer = None

    async def start(self):
        self.server = await asyncio.start_server(
            self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        if self.server is not None:
            self.server.close()
            try:
                await self.server.wait_closed()
            except Exception:
                pass
            self.server = None

    def queue(self, payload: bytes):
        self.updates.append(payload)
        self._flush()

    def copied(self, raw: bytes, length=None):
        """The server's clipboard, which it sends without being asked."""
        self.writer.write(struct.pack(
            ">Bxxxi", 3, len(raw) if length is None else length) + raw)

    def copied_extended(self, flags: int, data: bytes = b""):
        raw = struct.pack(">I", flags) + data
        self.copied(raw, -len(raw))

    def _flush(self):
        while self.pending and self.updates and self.writer is not None:
            self.pending -= 1
            self.writer.write(self.updates.pop(0))

    async def _serve(self, reader, writer):
        self.connections += 1
        try:
            await self._session(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionResetError,
                asyncio.CancelledError, BrokenPipeError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _session(self, reader, writer):
        self.writer = writer
        self.pending = 0
        writer.write(self.version)
        await writer.drain()
        self.client_version = await reader.readexactly(12)
        minor = int(self.client_version[8:11])
        if minor >= 7:
            if self.fail_reason:
                writer.write(b"\x00" + struct.pack(">I", len(self.fail_reason)) +
                             self.fail_reason.encode())
                await writer.drain()
                return
            writer.write(bytes((len(self.security),)) + bytes(self.security))
            await writer.drain()
            chosen = (await reader.readexactly(1))[0]
        else:
            chosen = self.security[0]
            writer.write(struct.pack(">I", chosen))
            await writer.drain()
        if chosen == 2:
            challenge = bytes(range(16))
            writer.write(challenge)
            await writer.drain()
            answer = await reader.readexactly(16)
            expected = vnc.vnc_auth_response(self.password, challenge)
            if answer != expected:
                self.auth_failed = True
                writer.write(struct.pack(">I", 1))
                if minor >= 8:
                    reason = b"bad password"
                    writer.write(struct.pack(">I", len(reason)) + reason)
                await writer.drain()
                return
            writer.write(struct.pack(">I", 0))
            await writer.drain()
        elif minor >= 7:
            writer.write(struct.pack(">I", 0))
            await writer.drain()
        await reader.readexactly(1)                       # ClientInit
        name = self.name.encode()
        writer.write(struct.pack(">HH", self.width, self.height) +
                     b"\x20\x18\x00\x01\x00\xff\x00\xff\x00\xff\x00\x08\x10"
                     b"\x00\x00\x00" + struct.pack(">I", len(name)) + name)
        await writer.drain()
        while True:
            kind = (await reader.readexactly(1))[0]
            if kind == 0:
                self.pixel_format = await reader.readexactly(19)
            elif kind == 2:
                head = await reader.readexactly(3)
                count = struct.unpack(">H", head[1:])[0]
                body = await reader.readexactly(count * 4)
                self.encodings = list(struct.unpack(">{}i".format(count), body))
            elif kind == 3:
                body = await reader.readexactly(9)
                self.requests.append(struct.unpack(">BHHHH", body))
                self.pending += 1
                self._flush()
                await writer.drain()
            elif kind == 4:
                body = await reader.readexactly(7)
                down, keysym = body[0], struct.unpack(">I", body[3:])[0]
                self.key_events.append((bool(down), keysym))
            elif kind == 5:
                body = await reader.readexactly(5)
                mask, x, y = body[0], struct.unpack(">H", body[1:3])[0], \
                    struct.unpack(">H", body[3:])[0]
                self.pointer_events.append((mask, x, y))
            elif kind == 6:
                body = await reader.readexactly(7)
                length = struct.unpack(">i", body[3:])[0]
                data = await reader.readexactly(abs(length))
                # a negative length marks the extended form: flags, then data
                self.cut_text.append(data if length >= 0 else (
                    struct.unpack_from(">I", data)[0], data[4:]))
            else:
                raise AssertionError("stub saw unknown client message {}".format(kind))


# --------------------------------------------------------------------------
# encoders used to script the stub
# --------------------------------------------------------------------------

def raw_payload(pixels) -> bytes:
    return b"".join(wire_pixel(*pixel) for pixel in pixels)


def rre_payload(background, subrects) -> bytes:
    out = struct.pack(">I", len(subrects)) + wire_pixel(*background)
    for colour, x, y, width, height in subrects:
        out += wire_pixel(*colour) + struct.pack(">HHHH", x, y, width, height)
    return out


def hextile_raw_tile(pixels) -> bytes:
    return b"\x01" + raw_payload(pixels)


def hextile_solid_tile(colour) -> bytes:
    return b"\x02" + wire_pixel(*colour)


def hextile_subrect_tile(background, foreground, subrects, coloured=False) -> bytes:
    mode = 0x02 | 0x04 | 0x08 | (0x10 if coloured else 0)
    out = bytes((mode,)) + wire_pixel(*background) + wire_pixel(*foreground)
    out += bytes((len(subrects),))
    for colour, x, y, width, height in subrects:
        if coloured:
            out += wire_pixel(*colour)
        out += bytes(((x << 4) | y, ((width - 1) << 4) | (height - 1)))
    return out


class ZrleWriter:
    """One deflate stream per connection, exactly as a real server keeps."""

    def __init__(self):
        self.compressor = zlib.compressobj()

    def rectangle(self, tiles: bytes) -> bytes:
        blob = self.compressor.compress(tiles) + \
            self.compressor.flush(zlib.Z_SYNC_FLUSH)
        return struct.pack(">I", len(blob)) + blob


def zrle_raw_tile(pixels) -> bytes:
    return b"\x00" + b"".join(cpixel(*pixel) for pixel in pixels)


def zrle_solid_tile(colour) -> bytes:
    return b"\x01" + cpixel(*colour)


def zrle_packed_tile(palette, indices, width, height) -> bytes:
    bits = 1 if len(palette) == 2 else (2 if len(palette) <= 4 else 4)
    out = bytes((len(palette),)) + b"".join(cpixel(*colour) for colour in palette)
    per_byte = 8 // bits
    for row in range(height):
        packed = bytearray()
        column = 0
        while column < width:
            value = 0
            for step in range(per_byte):
                value <<= bits
                if column + step < width:
                    value |= indices[row * width + column + step]
            packed.append(value)
            column += per_byte
        out += bytes(packed)
    return out


def _run_length(length: int) -> bytes:
    out = bytearray()
    remaining = length - 1
    while remaining >= 255:
        out.append(255)
        remaining -= 255
    out.append(remaining)
    return bytes(out)


def zrle_plain_rle_tile(runs) -> bytes:
    out = b"\x80"
    for colour, length in runs:
        out += cpixel(*colour) + _run_length(length)
    return out


def zrle_palette_rle_tile(palette, runs) -> bytes:
    out = bytes((128 + len(palette),)) + \
        b"".join(cpixel(*colour) for colour in palette)
    for index, length in runs:
        if length == 1:
            out += bytes((index,))
        else:
            out += bytes((index | 0x80,)) + _run_length(length)
    return out


# --------------------------------------------------------------------------
# checks
# --------------------------------------------------------------------------

def check_des() -> None:
    """The two published DES known-answer vectors, then the RFB key quirk."""
    subkeys = vnc._des_subkeys(0x133457799BBCDFF1)
    assert vnc._des_encrypt_block(bytes.fromhex("0123456789ABCDEF"),
                                  subkeys).hex().upper() == "85E813540F0AB405"
    assert vnc._des_encrypt_block(
        b"\x00" * 8, vnc._des_subkeys(0)).hex().upper() == "8CA64DE9C1B123A7"
    # RFB reverses the bits of every key byte before the schedule is built.
    assert vnc._BIT_REVERSED[0x01] == 0x80 and vnc._BIT_REVERSED[0x80] == 0x01
    answer = vnc.vnc_auth_response("secret", bytes(range(16)))
    assert len(answer) == 16
    # Only the first eight characters are key material, and both halves of the
    # challenge are encrypted independently under the same key.
    assert vnc.vnc_auth_response("secretXY", bytes(range(16))) != answer
    assert vnc.vnc_auth_response("secretXYZ", bytes(range(16))) == \
        vnc.vnc_auth_response("secretXY", bytes(range(16)))
    assert answer[:8] == vnc.vnc_auth_response("secret", bytes(range(8)) * 2)[:8]
    print("  DES challenge ok")


def check_validation() -> None:
    assert vnc.normalize_vnc_id("ab12") == "AB12"
    for bad in ("", "abc", "ABCDE", "AB-1", None):
        try:
            vnc.normalize_vnc_id(bad)
        except vnc.VncError:
            pass
        else:
            raise AssertionError("accepted VNC ID {!r}".format(bad))
    assert vnc.normalize_port(None) == 5900
    assert vnc.normalize_port(1) == 5901        # a display number, not a port
    assert vnc.normalize_port(0) == 5900
    assert vnc.normalize_port("5999") == 5999
    assert vnc.normalize_port(99) == 5999
    assert vnc.normalize_port(100) == 100
    assert vnc.normalize_port("1", display=False) == 1
    for bad in ("abc", "1.5", "-1", 0.5, True, 70000, -1, []):
        try:
            vnc.normalize_port(bad)
        except vnc.VncError:
            pass
        else:
            raise AssertionError("accepted port {!r}".format(bad))
    for bad in ("", "  ", "a b", "a/b", "x" * 300, "a\x00b"):
        try:
            vnc.normalize_host(bad)
        except vnc.VncError:
            pass
        else:
            raise AssertionError("accepted host {!r}".format(bad))
    assert vnc.parse_target("host") == ("host", 5900)
    assert vnc.parse_target("host:2") == ("host", 5902)
    assert vnc.parse_target("host:5905") == ("host", 5905)
    assert vnc.parse_target("host::5905") == ("host", 5905)
    assert vnc.parse_target("[fe80::1]:5901") == ("fe80::1", 5901)
    assert vnc.parse_target("[fe80::1]") == ("fe80::1", 5900)
    # A supplied port is authoritative, so a bare IPv6 host survives intact.
    spec = vnc._request_spec({"host": "fe80::1", "port": 5901})
    assert spec["host"] == "fe80::1" and spec["port"] == 5901, spec
    spec = vnc._request_spec({"host": " desk.example ", "port": "3",
                              "label": " Lab screen ", "view_only": True})
    assert spec == {"protocol": "vnc", "host": "desk.example", "port": 5903,
                    "password": "", "view_only": True, "label": "Lab screen",
                    "username": "", "width": 0, "height": 0}, spec
    try:
        vnc._request_spec({"host": "desk", "port": 1, "view_only": "yes"})
    except vnc.VncError:
        pass
    else:
        raise AssertionError("accepted a non-boolean view_only")
    assert vnc.keysym_for("a") == ord("a")
    assert vnc.keysym_for("Enter") == 0xFF0D
    assert vnc.keysym_for("Shift", "ShiftLeft") == 0xFFE1
    assert vnc.keysym_for("Shift", "ShiftRight") == 0xFFE2
    assert vnc.keysym_for("F7") == 0xFFC4
    assert vnc.keysym_for("Unidentified") == 0
    assert vnc.char_keysym("€") == 0x01000000 + 0x20AC
    print("  request validation ok")


def check_pixel_helpers() -> None:
    """The widening paths every decoder shares must be exact, not approximate."""
    raw = wire_pixel(1, 2, 3) + wire_pixel(250, 251, 252)
    assert bytes(vnc._expand_rgbx(raw, 2)) == rgba((1, 2, 3), (250, 251, 252))
    packed = cpixel(9, 8, 7) + cpixel(6, 5, 4) + cpixel(3, 2, 1)
    assert bytes(vnc._expand_cpixels(packed, 3)) == \
        rgba((9, 8, 7), (6, 5, 4), (3, 2, 1))
    palette = [b"\x01\x02\x03\xff", b"\x0a\x0b\x0c\xff"]
    table = vnc._packed_palette_table(palette, 1)
    assert len(table) == 256 and len(table[0]) == 32
    assert table[0b10000000] == palette[1] + palette[0] * 7
    assert table[0b00000001] == palette[0] * 7 + palette[1]
    four = vnc._packed_palette_table(palette + palette, 2)
    assert len(four) == 256 and len(four[0]) == 16
    assert four[0b00011011] == palette[0] + palette[1] + palette[0] + palette[1]
    print("  pixel expansion ok")


async def connected_instance(server, **kwargs):
    instance = vnc.VncInstance("T35T", "127.0.0.1", server.port, **kwargs)
    await instance.ensure_started()
    return instance


async def check_handshakes() -> None:
    # RFB 3.8 with no authentication at all.
    server = await StubVncServer(security=(1,)).start()
    instance = await connected_instance(server)
    assert instance.connected and instance.width == 96 and instance.height == 64
    assert instance.name == "stub screen"
    assert server.client_version == b"RFB 003.008\n"
    await wait_for(lambda: server.encodings, label="encoding negotiation")
    # The negotiated format is what makes a decoded pixel already RGBA: 32-bit
    # little-endian true colour with red/green/blue shifted 0/8/16.
    assert server.pixel_format[3:] == struct.pack(
        ">BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16), \
        server.pixel_format
    assert list(server.encodings) == list(vnc.CLIENT_ENCODINGS), server.encodings
    await instance.close("test")
    await server.stop()

    # RFB 3.3, where the server alone picks the security type.
    server = await StubVncServer(version=b"RFB 003.003\n", security=(1,)).start()
    instance = await connected_instance(server)
    assert instance.connected and server.client_version == b"RFB 003.003\n"
    await instance.close("test")
    await server.stop()

    # VNC authentication, right and wrong.
    server = await StubVncServer(password="hunter2", security=(2,)).start()
    instance = await connected_instance(server, password="hunter2")
    assert instance.connected and not server.auth_failed
    await instance.close("test")
    try:
        await connected_instance(server, password="wrong")
    except vnc.VncError as exc:
        assert "bad password" in str(exc), exc
    else:
        raise AssertionError("a wrong password connected")
    assert server.auth_failed
    # A server that offers only VNC auth must say so rather than fail obscurely.
    try:
        await connected_instance(server)
    except vnc.VncError as exc:
        assert "requires a password" in str(exc), exc
    else:
        raise AssertionError("connected to a password-protected server without one")
    await server.stop()

    # A refusal before security selection is reported with the server's reason.
    server = await StubVncServer(fail_reason="too many viewers").start()
    try:
        await connected_instance(server)
    except vnc.VncError as exc:
        assert "too many viewers" in str(exc), exc
    else:
        raise AssertionError("a refused connection reported success")
    await server.stop()

    # Something that is not a VNC server at all.
    server = await StubVncServer(version=b"HTTP/1.1 200").start()
    try:
        await connected_instance(server)
    except vnc.VncError as exc:
        assert "not a VNC server" in str(exc), exc
    else:
        raise AssertionError("a non-VNC listener reported success")
    await server.stop()

    # Nothing listening at all.
    closed = await StubVncServer().start()
    port = closed.port
    await closed.stop()
    instance = vnc.VncInstance("D34D", "127.0.0.1", port)
    try:
        await instance.ensure_started()
    except vnc.VncError as exc:
        assert "Could not reach" in str(exc), exc
    else:
        raise AssertionError("connected to a closed port")
    print("  handshakes ok")


async def check_encodings() -> None:
    """Every advertised encoding must land the same pixels in the buffer."""
    server = await StubVncServer(width=8, height=4).start()
    instance = await connected_instance(server)
    viewer = ViewerSocket()
    await instance.attach_viewer(viewer)
    stride = instance.width * 4

    def row(index):
        return bytes(instance.frame[index * stride:(index + 1) * stride])

    # Raw: a 2x2 patch in the corner.
    server.queue(update(rect(0, 0, 2, 2, vnc.ENC_RAW, raw_payload(
        [(10, 20, 30), (40, 50, 60), (70, 80, 90), (100, 110, 120)]))))
    await wait_for(lambda: row(0)[:8] == rgba((10, 20, 30), (40, 50, 60)),
                   label="raw rectangle")
    assert row(1)[:8] == rgba((70, 80, 90), (100, 110, 120))

    # CopyRect: move that patch two pixels right without sending pixels.
    server.queue(update(rect(2, 0, 2, 2, vnc.ENC_COPYRECT,
                             struct.pack(">HH", 0, 0))))
    await wait_for(lambda: row(0)[8:16] == rgba((10, 20, 30), (40, 50, 60)),
                   label="copyrect")
    copies = [frame for frame in viewer.pixel_frames()
              if frame["kind"] == vnc.FRAME_COPY]
    assert copies and copies[-1] == {"kind": vnc.FRAME_COPY, "x": 2, "y": 0,
                                     "w": 2, "h": 2, "sx": 0, "sy": 0}, copies

    # RRE: a background with one subrectangle painted over it.
    server.queue(update(rect(0, 2, 8, 2, vnc.ENC_RRE, rre_payload(
        (5, 5, 5), [((200, 100, 50), 1, 0, 2, 1)]))))
    await wait_for(lambda: row(2)[:16] == rgba(
        (5, 5, 5), (200, 100, 50), (200, 100, 50), (5, 5, 5)),
        label="rre rectangle")
    assert row(3)[:8] == rgba((5, 5, 5), (5, 5, 5))

    # Zlib: raw pixels through the session's own deflate stream.
    compressor = zlib.compressobj()
    blob = compressor.compress(raw_payload([(1, 1, 1), (2, 2, 2)])) + \
        compressor.flush(zlib.Z_SYNC_FLUSH)
    server.queue(update(rect(6, 0, 2, 1, vnc.ENC_ZLIB,
                             struct.pack(">I", len(blob)) + blob)))
    await wait_for(lambda: row(0)[24:32] == rgba((1, 1, 1), (2, 2, 2)),
                   label="zlib rectangle")

    # Hextile: a raw tile, a solid tile and a background/subrect tile.
    server.queue(update(rect(0, 0, 8, 4, vnc.ENC_HEXTILE,
                             hextile_raw_tile([(index, index, index)
                                               for index in range(32)]))))
    await wait_for(lambda: row(0)[:8] == rgba((0, 0, 0), (1, 1, 1)),
                   label="hextile raw tile")
    assert row(3)[28:32] == rgba((31, 31, 31))
    server.queue(update(rect(0, 0, 8, 4, vnc.ENC_HEXTILE,
                             hextile_solid_tile((9, 9, 9)))))
    await wait_for(lambda: bytes(instance.frame) == rgba(*([(9, 9, 9)] * 32)),
                   label="hextile solid tile")
    server.queue(update(rect(0, 0, 8, 4, vnc.ENC_HEXTILE,
                             hextile_subrect_tile((3, 3, 3), (7, 7, 7),
                                                  [(None, 1, 1, 2, 2)]))))
    await wait_for(lambda: row(1)[4:12] == rgba((7, 7, 7), (7, 7, 7)),
                   label="hextile subrectangles")
    assert row(0)[:4] == rgba((3, 3, 3)) and row(2)[4:8] == rgba((7, 7, 7))
    server.queue(update(rect(0, 0, 8, 4, vnc.ENC_HEXTILE,
                             hextile_subrect_tile((0, 0, 0), (0, 0, 0),
                                                  [((11, 22, 33), 5, 3, 3, 1)],
                                                  coloured=True))))
    await wait_for(lambda: row(3)[20:32] == rgba(
        (11, 22, 33), (11, 22, 33), (11, 22, 33)),
        label="coloured hextile subrectangles")

    # ZRLE: every tile mode, one rectangle at a time through one zlib stream.
    zrle = ZrleWriter()
    server.queue(update(rect(0, 0, 8, 4, vnc.ENC_ZRLE,
                             zrle.rectangle(zrle_solid_tile((60, 61, 62))))))
    await wait_for(lambda: bytes(instance.frame) == rgba(*([(60, 61, 62)] * 32)),
                   label="zrle solid tile")
    server.queue(update(rect(0, 0, 4, 2, vnc.ENC_ZRLE, zrle.rectangle(
        zrle_raw_tile([(index, 0, 255 - index) for index in range(8)])))))
    await wait_for(lambda: row(0)[:16] == rgba(
        (0, 0, 255), (1, 0, 254), (2, 0, 253), (3, 0, 252)),
        label="zrle raw tile")
    assert row(1)[:4] == rgba((4, 0, 251))
    palette = [(1, 2, 3), (4, 5, 6)]
    server.queue(update(rect(0, 0, 4, 2, vnc.ENC_ZRLE, zrle.rectangle(
        zrle_packed_tile(palette, [0, 1, 1, 0, 1, 0, 0, 1], 4, 2)))))
    await wait_for(lambda: row(0)[:16] == rgba(
        (1, 2, 3), (4, 5, 6), (4, 5, 6), (1, 2, 3)),
        label="zrle packed palette tile")
    assert row(1)[:16] == rgba((4, 5, 6), (1, 2, 3), (1, 2, 3), (4, 5, 6))
    server.queue(update(rect(0, 0, 4, 2, vnc.ENC_ZRLE, zrle.rectangle(
        zrle_plain_rle_tile([((8, 8, 8), 3), ((9, 9, 9), 5)])))))
    await wait_for(lambda: row(0)[:16] == rgba(
        (8, 8, 8), (8, 8, 8), (8, 8, 8), (9, 9, 9)),
        label="zrle plain RLE tile")
    server.queue(update(rect(0, 0, 4, 2, vnc.ENC_ZRLE, zrle.rectangle(
        zrle_palette_rle_tile([(2, 2, 2), (3, 3, 3)],
                              [(0, 1), (1, 6), (0, 1)])))))
    await wait_for(lambda: row(0)[:16] == rgba(
        (2, 2, 2), (3, 3, 3), (3, 3, 3), (3, 3, 3)),
        label="zrle palette RLE tile")
    assert row(1)[12:16] == rgba((2, 2, 2))

    # LastRect ends an update whose rectangle count was never known.
    server.queue(update(rect(0, 0, 1, 1, vnc.ENC_RAW, raw_payload([(77, 0, 0)])),
                        rect(0, 0, 0, 0, vnc.ENC_LAST_RECT),
                        count=0xFFFF))
    await wait_for(lambda: row(0)[:4] == rgba((77, 0, 0)), label="LastRect")

    # DesktopSize reallocates the framebuffer and tells the viewer.
    server.queue(update(rect(0, 0, 16, 8, vnc.ENC_DESKTOP_SIZE)))
    await wait_for(lambda: instance.width == 16 and instance.height == 8,
                   label="DesktopSize")
    assert len(instance.frame) == 16 * 8 * 4
    await wait_for(lambda: viewer.messages("size"), label="size notice")
    assert viewer.messages("size")[-1] == {"type": "size", "width": 16,
                                           "height": 8}
    instance.detach_viewer(viewer)
    await instance.close("test")
    await server.stop()
    print("  encodings ok")


async def check_hostile_updates() -> None:
    """A malformed or lying server ends its own connection, never the process."""
    cases = [
        ("off-screen rectangle",
         update(rect(90, 60, 40, 40, vnc.ENC_RAW, b"\x00" * 16))),
        ("copy from off screen",
         update(rect(0, 0, 4, 4, vnc.ENC_COPYRECT, struct.pack(">HH", 95, 63)))),
        ("unrequested encoding",
         update(rect(0, 0, 2, 2, vnc.ENC_RAW - 99, b""))),
        ("unknown server message", b"\x77"),
    ]
    for label, payload in cases:
        server = await StubVncServer(width=96, height=64).start()
        instance = await connected_instance(server)
        viewer = ViewerSocket()
        await instance.attach_viewer(viewer)
        server.queue(payload)
        await wait_for(lambda: not instance.connected, label=label)
        assert instance.error, label
        assert viewer.messages("gone"), label
        instance.detach_viewer(viewer)
        await instance.close("test")
        await server.stop()

    # An invalid ZRLE tile mode is refused inside the decoder itself.
    server = await StubVncServer(width=8, height=4).start()
    instance = await connected_instance(server)
    zrle = ZrleWriter()
    server.queue(update(rect(0, 0, 8, 4, vnc.ENC_ZRLE, zrle.rectangle(b"\x11"))))
    await wait_for(lambda: not instance.connected, label="invalid ZRLE tile")
    assert "ZRLE" in instance.error, instance.error
    await instance.close("test")
    await server.stop()

    # A screen size no client could hold is refused at the handshake.
    server = await StubVncServer(width=60000, height=60000).start()
    try:
        await connected_instance(server)
    except vnc.VncError as exc:
        assert "unusable screen size" in str(exc), exc
    else:
        raise AssertionError("accepted an impossible screen size")
    await server.stop()
    print("  hostile updates ok")


async def check_throughput() -> None:
    reader = asyncio.StreamReader()
    stream = vnc._Stream(reader)
    encoded = zlib.compress(b"x" * 4096)
    reader.feed_data(encoded)
    await stream.read(1)
    assert stream.received_bytes == len(encoded), "count socket read-ahead once"
    await stream.read(len(encoded) - 1)
    assert stream.received_bytes == len(encoded), "buffer slices add no traffic"

    socket = ViewerSocket()
    current = [stream]
    viewer = vnc._Viewer(socket, lambda watcher: None, lambda: current[0])
    try:
        def sample(now):
            with patch.object(vnc, "time", SimpleNamespace(monotonic=lambda: now)):
                viewer.sample_traffic()

        def latest():
            return json.loads(viewer.texts[-1])["bytes_per_second"]

        sample(10)
        reader.feed_data(encoded)
        await stream.read(len(encoded))
        sample(10.5)
        assert not viewer.texts, "no more than one sample per second"
        sample(12)
        assert latest() == len(encoded) / 2, "encoded bytes / actual elapsed time"
        sample(13)
        assert latest() == 0, "quiet streams return to zero"
        viewer.active = False
        sample(14)
        assert viewer.traffic_sample is None
        count = len(viewer.texts)
        stream.received_bytes += 1000
        viewer.active = True
        sample(20)
        assert len(viewer.texts) == count, "resume starts a fresh baseline"
        sample(21)
        assert latest() == 0, "hidden traffic is not attributed to resume"
        current[0] = vnc._Stream(asyncio.StreamReader())
        sample(22)
        assert latest() == 0, "redial resets rather than reporting negative bytes"
        current[0].received_bytes = 400
        sample(24)
        assert latest() == 200
        current[0] = None
        sample(25)
        assert viewer.traffic_sample is None
    finally:
        viewer.close()
        await asyncio.gather(viewer.task, return_exceptions=True)
    print("  encoded throughput, quiet intervals and resume/redial baselines ok")


async def check_viewer_frames() -> None:
    server = await StubVncServer(width=8, height=4).start()
    instance = await connected_instance(server)
    viewer = ViewerSocket()
    await instance.attach_viewer(viewer)
    # Attaching settles the viewer with the whole screen before any damage.
    await wait_for(lambda: viewer.frames, label="settle frame")
    first = decode_frame(viewer.frames[0])
    assert first["kind"] == vnc.FRAME_PIXELS and first["x"] == 0 and \
        first["y"] == 0 and first["w"] == 8 and first["h"] == 4, first
    assert viewer.messages("status")[0]["width"] == 8
    await wait_for(lambda: viewer.messages("throughput"), label="quiet throughput")
    assert viewer.messages("throughput")[-1]["bytes_per_second"] == 0

    # Damage carries only its own rectangle.
    viewer.frames.clear()
    server.queue(update(rect(3, 1, 2, 1, vnc.ENC_RAW,
                             raw_payload([(1, 2, 3), (4, 5, 6)]))))
    await wait_for(lambda: viewer.frames, label="damage frame")
    damage = decode_frame(viewer.frames[0])
    assert damage == {"kind": vnc.FRAME_PIXELS, "x": 3, "y": 1, "w": 2, "h": 1,
                      "pixels": rgba((1, 2, 3), (4, 5, 6))}, damage

    # An inactive viewer is not sent frames, and gets the whole screen back
    # when it returns rather than the deltas it slept through.
    instance.set_viewer_active(viewer, False)
    viewer.frames.clear()
    server.queue(update(rect(0, 0, 1, 1, vnc.ENC_RAW, raw_payload([(9, 9, 9)]))))
    await wait_for(lambda: bytes(instance.frame[:4]) == rgba((9, 9, 9)),
                   label="update while inactive")
    assert not viewer.frames
    instance.set_viewer_active(viewer, True)
    await wait_for(lambda: viewer.frames, label="resume frame")
    resumed = decode_frame(viewer.frames[0])
    assert resumed["w"] == 8 and resumed["h"] == 4, resumed
    assert resumed["pixels"][:4] == rgba((9, 9, 9))

    # A viewer that falls hopelessly behind is caught up, never unbounded.
    viewer.frames.clear()
    slow = instance.viewers[viewer]
    slow.queued_bytes = vnc.MAX_VIEWER_BYTES
    slow.send_frame(b"x" * 64)
    assert slow.needs_full and not slow.queue
    slow.queued_bytes = 0
    server.queue(update(rect(0, 0, 1, 1, vnc.ENC_RAW, raw_payload([(3, 3, 3)]))))
    await wait_for(lambda: any(decode_frame(frame)["w"] == 8
                               for frame in viewer.frames),
                   label="catch-up full frame")

    # A handful of rectangles are forwarded as they came.
    viewer.frames.clear()
    server.queue(update(
        rect(0, 0, 1, 1, vnc.ENC_RAW, raw_payload([(4, 4, 4)])),
        rect(7, 3, 1, 1, vnc.ENC_RAW, raw_payload([(5, 5, 5)]))))
    await wait_for(lambda: len(viewer.frames) == 2, label="two damage frames")
    assert [frame["x"] for frame in viewer.pixel_frames()] == [0, 7]

    # Past the limit they collapse into one cut of the framebuffer instead.
    viewer.frames.clear()
    rects = [rect(index % 8, (index // 8) % 4, 1, 1, vnc.ENC_RAW,
                  raw_payload([(index % 256, 0, 0)]))
             for index in range(vnc.MAX_UPDATE_RECTS + 1)]
    server.queue(update(*rects))
    await wait_for(lambda: viewer.frames, label="collapsed update")
    await asyncio.sleep(0.1)
    assert len(viewer.frames) == 1, len(viewer.frames)
    collapsed = decode_frame(viewer.frames[0])
    assert collapsed["w"] == 8 and collapsed["h"] == 4, collapsed
    assert collapsed["pixels"] == bytes(instance.frame)

    instance.detach_viewer(viewer)
    await instance.close("test")
    await server.stop()
    print("  viewer frames ok")


async def check_large_viewer_refresh() -> None:
    """Full pictures exceed the delta budget; blocked writers must still recover."""
    class GatedSocket(ViewerSocket):
        def __init__(self):
            super().__init__()
            self.gate = asyncio.Event()
            self.started = asyncio.Event()
            self.events = []

        async def send_str(self, payload):
            self.events.append("text")
            await super().send_str(payload)

        async def send_bytes(self, payload):
            self.started.set()
            await self.gate.wait()
            self.events.append("pixels")
            await super().send_bytes(payload)

    instance = vnc.VncInstance("BIG1", "screen.example", 5900)
    instance.connected = True  # synthetic live framebuffer, no RFB socket
    instance._resize(1080, 2400)
    original = b"".join(rgba((y % 256, 50, 70)) * instance.width
                        for y in range(instance.height))
    assert len(original) > vnc.MAX_VIEWER_BYTES
    instance.frame[:] = original
    socket = GatedSocket()
    viewer = vnc._Viewer(socket, instance._settle)
    instance.viewers[socket] = viewer

    def picture(frames, width, height):
        result = bytearray(width * height * 4)
        for payload in frames:
            item = decode_frame(payload)
            row = item["w"] * 4
            pixels = item.get("pixels")
            if item["kind"] == vnc.FRAME_COPY:
                pixels = b"".join(
                    result[((item["sy"] + y) * width + item["sx"]) * 4:
                           ((item["sy"] + y) * width + item["sx"]) * 4 + row]
                    for y in range(item["h"]))
            for y in range(item["h"]):
                start = ((item["y"] + y) * width + item["x"]) * 4
                result[start:start + row] = pixels[y * row:(y + 1) * row]
        return bytes(result)

    async def drain():
        socket.gate.set()
        await wait_for(lambda: viewer.idle() and not viewer.needs_full,
                       label="complete large picture")
        await asyncio.sleep(0)

    try:
        instance._settle(viewer)
        await asyncio.wait_for(socket.started.wait(), 2)
        # A delta arriving during a blocked refresh must follow the frozen
        # picture, including when it changes a band not sent yet.
        patch = rgba((1, 2, 3))
        instance._apply(patch, 0, 2399, 1, 1)
        delta = vnc._FRAME_HEAD.pack(vnc.FRAME_PIXELS, 0, 0, 2399, 1, 1) + patch
        instance._copy_rect(1, 2399, 1, 1, 0, 2399)
        copied = vnc._FRAME_HEAD.pack(vnc.FRAME_COPY, 0, 1, 2399, 1, 1) + \
            vnc._FRAME_COPY_TAIL.pack(0, 2399)
        instance._publish([delta, copied])
        await drain()
        assert picture(socket.frames[:-2], 1080, 2400) == original
        assert socket.frames[-2:] == [delta, copied]
        assert picture(socket.frames, 1080, 2400) == bytes(instance.frame)

        # Overflow while a send is blocked must recover even if the server
        # sends no more updates. Deltas after the loss must not run alone.
        socket.frames.clear()
        socket.gate.clear()
        socket.started.clear()
        instance._settle(viewer)
        await asyncio.wait_for(socket.started.wait(), 2)
        instance.frame[:] = rgba((80, 90, 100)) * (1080 * 2400)
        viewer.send_frame(b"x" * (vnc.MAX_VIEWER_BYTES + 1))
        viewer.send_frame(delta)
        assert viewer.needs_full and not viewer.queue
        await drain()
        assert picture(socket.frames, 1080, 2400) == bytes(instance.frame)
        assert not viewer.queue and viewer.queued_bytes == 0

        # Resize behind a blocked old band: discard all remaining old pixels,
        # send the size before any new bands, and recover without new damage.
        socket.frames.clear()
        socket.events.clear()
        socket.gate.clear()
        socket.started.clear()
        instance._settle(viewer)
        await socket.started.wait()
        instance._resize(4, 3)
        instance.frame[:] = rgba((9, 8, 7)) * 12
        instance._broadcast_json({"type": "size", "width": 4, "height": 3})
        await drain()
        assert len(socket.frames) == 2
        assert socket.events == ["pixels", "text", "pixels"]
        assert picture(socket.frames[1:], 4, 3) == bytes(instance.frame)
        assert socket.messages("size")[-1]["width"] == 4

        # Hiding drops a pending snapshot as well as queued deltas.
        socket.gate.clear()
        socket.started.clear()
        instance._settle(viewer)
        await socket.started.wait()
        instance.set_viewer_active(socket, False)
        assert viewer.full is None and not viewer.queue
        socket.gate.set()
        await asyncio.sleep(0)
        socket.frames.clear()
        instance.set_viewer_active(socket, True)
        await drain()
        assert picture(socket.frames, 4, 3) == bytes(instance.frame)
    finally:
        viewer.close()
        await asyncio.gather(viewer.task, return_exceptions=True)
    print("  large refresh, blocked writer recovery, resize and pause ok")


async def check_streaming_pause() -> None:
    """With nobody watching, the node stops asking the server for frames."""
    server = await StubVncServer(width=8, height=4).start()
    instance = await connected_instance(server)
    viewer = ViewerSocket()
    await instance.attach_viewer(viewer)
    server.queue(update(rect(0, 0, 1, 1, vnc.ENC_RAW, raw_payload([(1, 1, 1)]))))
    await wait_for(lambda: bytes(instance.frame[:4]) == rgba((1, 1, 1)),
                   label="first update")
    instance.set_viewer_active(viewer, False)
    before = len(server.requests)
    server.queue(update(rect(0, 0, 1, 1, vnc.ENC_RAW, raw_payload([(2, 2, 2)]))))
    await asyncio.sleep(0.2)
    assert len(server.requests) == before, server.requests[before:]
    instance.set_viewer_active(viewer, True)
    await wait_for(lambda: len(server.requests) > before,
                   label="request resumed for an active viewer")
    instance.detach_viewer(viewer)
    await instance.close("test")
    await server.stop()
    print("  streaming pause ok")


async def check_input() -> None:
    server = await StubVncServer(width=101, height=51).start()
    instance = await connected_instance(server)
    viewer = ViewerSocket()
    await instance.attach_viewer(viewer)

    # Normalized coordinates land on the framebuffer's own pixel grid, and the
    # middle/right buttons swap places between DOM and RFB numbering.
    await instance.handle_client({"type": "pointer", "nx": 0.0, "ny": 0.0,
                                  "mask": 1}, viewer)
    await instance.handle_client({"type": "pointer", "nx": 1.0, "ny": 1.0,
                                  "mask": 4}, viewer)
    await instance.handle_client({"type": "pointer", "nx": 0.5, "ny": 0.5,
                                  "mask": 0}, viewer)
    await wait_for(lambda: len(server.pointer_events) >= 3, label="pointer events")
    assert server.pointer_events[:3] == [(1, 0, 0), (4, 100, 50), (0, 50, 25)], \
        server.pointer_events
    # Out-of-range or nonsense coordinates clamp instead of escaping the screen.
    await instance.handle_client({"type": "pointer", "nx": 9, "ny": -9,
                                  "mask": 0}, viewer)
    await instance.handle_client({"type": "pointer", "nx": "x", "ny": None,
                                  "mask": 0}, viewer)
    await wait_for(lambda: len(server.pointer_events) >= 5, label="clamped pointer")
    assert server.pointer_events[3] == (0, 100, 0), server.pointer_events
    assert server.pointer_events[4] == (0, 100, 0), server.pointer_events

    # Keys travel as X11 keysyms, and typed text as press/release pairs.
    server.key_events.clear()
    await instance.handle_client({"type": "key", "kind": "down", "key": "Shift",
                                  "code": "ShiftLeft"}, viewer)
    await instance.handle_client({"type": "key", "kind": "down", "key": "A",
                                  "code": "KeyA"}, viewer)
    await instance.handle_client({"type": "key", "kind": "up", "key": "A",
                                  "code": "KeyA"}, viewer)
    await wait_for(lambda: len(server.key_events) >= 3, label="key events")
    assert server.key_events[:3] == [(True, 0xFFE1), (True, ord("A")),
                                     (False, ord("A"))], server.key_events
    # Whatever is still held is released when the viewer looks away.
    instance._release_keys()
    await wait_for(lambda: (False, 0xFFE1) in server.key_events,
                   label="held modifier released")

    server.key_events.clear()
    await instance.handle_client({"type": "text", "text": "hi\r\n\t"}, viewer)
    await wait_for(lambda: len(server.key_events) >= 8, label="typed text")
    assert server.key_events[:8] == [
        (True, ord("h")), (False, ord("h")), (True, ord("i")), (False, ord("i")),
        (True, 0xFF0D), (False, 0xFF0D), (True, 0xFF09), (False, 0xFF09)], \
        server.key_events

    server.key_events.clear()
    await instance.handle_client({"type": "cad"}, viewer)
    await wait_for(lambda: len(server.key_events) >= 6, label="ctrl-alt-del")
    assert server.key_events[:6] == [
        (True, 0xFFE3), (True, 0xFFE9), (True, 0xFFFF),
        (False, 0xFFFF), (False, 0xFFE9), (False, 0xFFE3)], server.key_events

    # A wheel notch is a button 4/5 tap; smaller deltas accumulate first.
    server.pointer_events.clear()
    await instance.handle_client({"type": "wheel", "nx": 0.0, "ny": 0.0,
                                  "dx": 0, "dy": 10}, viewer)
    await asyncio.sleep(0.05)
    assert not server.pointer_events, server.pointer_events
    await instance.handle_client({"type": "wheel", "nx": 0.0, "ny": 0.0,
                                  "dx": 0, "dy": 50}, viewer)
    await wait_for(lambda: len(server.pointer_events) >= 2, label="wheel step")
    assert server.pointer_events[:2] == [(1 << 4, 0, 0), (0, 0, 0)], \
        server.pointer_events
    server.pointer_events.clear()
    await instance.handle_client({"type": "wheel", "nx": 0.0, "ny": 0.0,
                                  "dx": 0, "dy": -120}, viewer)
    await wait_for(lambda: len(server.pointer_events) >= 4, label="wheel up steps")
    assert server.pointer_events[0] == (1 << 3, 0, 0), server.pointer_events

    # A full redraw is available on demand even when nothing changed.
    before = len(server.requests)
    await instance.handle_client({"type": "refresh"}, viewer)
    await wait_for(lambda: any(item[0] == 0 for item in server.requests[before:]),
                   label="full redraw request")
    instance.detach_viewer(viewer)
    await instance.close("test")

    # View-only refuses every input path while still painting the screen.
    instance = await connected_instance(server, view_only=True)
    viewer = ViewerSocket()
    await instance.attach_viewer(viewer)
    server.pointer_events.clear()
    server.key_events.clear()
    for payload in ({"type": "pointer", "nx": 0.5, "ny": 0.5, "mask": 1},
                    {"type": "key", "kind": "down", "key": "a", "code": "KeyA"},
                    {"type": "text", "text": "no"},
                    {"type": "wheel", "nx": 0, "ny": 0, "dx": 0, "dy": 500},
                    {"type": "cad"}):
        await instance.handle_client(payload, viewer)
    await asyncio.sleep(0.15)
    assert not server.pointer_events and not server.key_events
    assert instance.payload()["view_only"] is True
    instance.detach_viewer(viewer)
    await instance.close("test")
    await server.stop()
    print("  input ok")


async def check_lifecycle() -> None:
    server = await StubVncServer(width=8, height=4).start()
    registry = vnc.VncRegistry()
    old_manager = vnc._manager
    vnc._manager = registry
    try:
        instance = await registry.create("127.0.0.1", server.port,
                                         label="Lab screen")
        assert vnc.VNC_ID_RE.fullmatch(instance.vnc_id), instance.vnc_id
        payload = registry.instance_payloads()[0]
        assert payload["id"] == instance.vnc_id and payload["connected"] is True
        assert payload["label"] == "Lab screen" and payload["port"] == server.port
        assert payload["width"] == 8 and payload["name"] == "stub screen"
        assert registry.get(instance.vnc_id.lower()) is instance

        # An unwatched connection is dropped, and reattaching dials again.
        config.set_timeouts({"vnc_idle_seconds": 1})
        vnc.idle_settings_changed()
        viewer = ViewerSocket()
        await instance.attach_viewer(viewer)
        instance.detach_viewer(viewer)
        await wait_for(lambda: not instance.connected, timeout=6.0,
                       label="idle disconnect")
        assert registry.get(instance.vnc_id) is instance   # identity survives
        config.set_timeouts({"vnc_idle_seconds": 0})
        vnc.idle_settings_changed()
        before = server.connections
        viewer = ViewerSocket()
        await instance.attach_viewer(viewer)
        assert instance.connected and server.connections == before + 1
        assert instance.idle_task is None                  # zero disables it

        # Closing is final: the catalog forgets it and the socket is gone.
        assert await registry.close(instance.vnc_id) is True
        assert registry.instance_payloads() == []
        assert await registry.close(instance.vnc_id) is False
        try:
            registry.get(instance.vnc_id)
        except vnc.VncError:
            pass
        else:
            raise AssertionError("a closed VNC connection is still resolvable")
        try:
            await instance.ensure_started()
        except vnc.VncError as exc:
            assert "closed" in str(exc), exc
        else:
            raise AssertionError("a closed VNC connection reconnected")

        # A connection that cannot be established leaves no catalog entry.
        await server.stop()
        try:
            await registry.create("127.0.0.1", server.port)
        except vnc.VncError:
            pass
        else:
            raise AssertionError("a failed dial was catalogued")
        assert registry.instance_payloads() == []
    finally:
        config.set_timeouts({"vnc_idle_seconds":
                             config.TIMEOUT_DEFAULTS["vnc_idle_seconds"]})
        await registry.stop("test cleanup")
        vnc._manager = old_manager
        await server.stop()
    print("  lifecycle ok")


async def check_ended_session() -> None:
    server = await StubVncServer(width=8, height=4).start()
    instance = vnc.VncInstance("END1", "127.0.0.1", server.port)
    viewer = ViewerSocket()
    try:
        await instance.attach_viewer(viewer)
        await wait_for(lambda: viewer.frames, label="initial viewer frame")
        viewer.frames.clear()
        server.writer.close()
        await server.writer.wait_closed()
        await wait_for(lambda: viewer.messages("gone"), label="remote disconnect notice")
        await asyncio.sleep(0.02)
        assert not instance.connected and instance.writer is None
        assert "closed the connection" in instance.payload()["error"]
        assert not viewer.frames, "an ended session must not send a cached full frame after gone"
        # Neither returning to a hidden viewer nor an overflow recovery can
        # publish a stale snapshot after the server has closed the connection.
        instance.set_viewer_active(viewer, False)
        instance.set_viewer_active(viewer, True)
        await asyncio.sleep(0.02)
        assert not viewer.frames, "resume cannot settle a disconnected framebuffer"
    finally:
        await instance.close()
        await server.stop()
    # A full status backlog cannot swallow the disconnect notice either.
    instance = vnc.VncInstance("END2", "screen.example", 5900)
    instance.connected = True
    socket = ViewerSocket()
    viewer = vnc._Viewer(socket, instance._settle)
    instance.viewers[socket] = viewer
    try:
        for _ in range(vnc.MAX_TEXT_BACKLOG):
            viewer.send_json({"type": "status", "connected": True})
        await instance.disconnect("Server closed")
        await wait_for(lambda: socket.messages("gone"), label="disconnect with full notice queue")
        assert not socket.messages("status"), "queued live statuses are obsolete after disconnect"
    finally:
        await instance.close()
    print("  remote disconnect is authoritative ok")


async def check_cancelled_dial() -> None:
    registry = vnc.VncRegistry()
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def slow_dial(*args):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    with patch.object(asyncio, "open_connection", slow_dial):
        task = asyncio.ensure_future(registry.create(
            "screen.example", request_id="fixture-cancel-dial"))
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(registry.cancel_create("fixture-cancel-dial"), 1)
        assert task.cancelled() and cancelled.is_set()
        assert not registry.instances
        assert registry.connect_requests["fixture-cancel-dial"]["task"] is None

        # Closing an ID (or shutting down) also cancels an in-flight dial.
        entered.clear()
        task = asyncio.ensure_future(registry.create("screen.example"))
        await asyncio.wait_for(entered.wait(), 1)
        instance = next(iter(registry.instances.values()))
        await asyncio.wait_for(registry.close(instance.vnc_id), 1)
        assert task.cancelled() and instance.closed and not registry.instances

    # The cancellation ledger is bounded, and expiry frees old records.
    registry = vnc.VncRegistry()
    with patch.object(vnc, "MAX_CONNECT_REQUESTS", 2):
        await registry.cancel_create("fixture-cancel-one")
        await registry.cancel_create("fixture-cancel-two")
        await registry.cancel_create("fixture-cancel-one")  # idempotent even at capacity
        try:
            await registry.cancel_create("fixture-cancel-three")
        except vnc.VncError:
            pass
        else:
            raise AssertionError("unbounded connection request ledger")
        for attempt in registry.connect_requests.values():
            attempt["expires"] = 0
        await registry.cancel_create("fixture-cancel-three")
        assert len(registry.connect_requests) == 1
    print("  dial cancellation and bounded ledger ok")


async def check_http_cancellation(http, url, headers, server) -> None:
    path = url + "/api/vnc/connect/"
    token = "fixture-cancel-before"
    async with http.delete(path + token) as response:
        assert response.status == 401, "anonymous cancellation must be refused"
    async with http.delete(path + "bad", headers=headers) as response:
        assert response.status == 400
    async with http.delete(path + token, headers=headers) as response:
        assert response.status == 200
    connections = server.connections
    async with http.post(url + "/api/vnc/instances", headers=headers, json={
            "host": "127.0.0.1", "port": server.port, "request_id": token}) as response:
        assert response.status == 502
        assert "cancelled" in (await response.json())["error"]
    assert server.connections == connections, "Cancel arriving first must prevent the dial"

    # No greeting: reproduce a modal waiting for a server that never completes
    # its handshake. Cancellation must close its TCP socket immediately.
    entered, closed = asyncio.Event(), asyncio.Event()
    async def stall(reader, writer):
        entered.set()
        try:
            assert await reader.read() == b""
            closed.set()
        finally:
            writer.close()
            await writer.wait_closed()
    stalled = await asyncio.start_server(stall, "127.0.0.1", 0)
    port = stalled.sockets[0].getsockname()[1]
    token = "fixture-cancel-handshake"
    pending = asyncio.ensure_future(http.post(url + "/api/vnc/instances", headers=headers,
        json={"host": "127.0.0.1", "port": port, "request_id": token}))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        async with http.delete(path + token, headers=headers) as response:
            assert response.status == 200
        response = await asyncio.wait_for(pending, 2)
        assert response.status == 409, await response.text()
        await response.read()
        await asyncio.wait_for(closed.wait(), 2)
        assert not vnc.manager().instances, "cancelled handshakes leave no catalog entry"
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        stalled.close()
        await stalled.wait_closed()

    # The same token also reclaims a success whose reply raced Cancel or was
    # lost in flight. Repeated cancellation stays harmless.
    token = "fixture-cancel-success"
    async with http.post(url + "/api/vnc/instances", headers=headers, json={
            "host": "127.0.0.1", "port": server.port, "request_id": token}) as response:
        assert response.status == 201, await response.text()
        instance = vnc.manager().get((await response.json())["vnc"]["id"])
    assert instance.connected
    for _ in range(2):
        async with http.delete(path + token, headers=headers) as response:
            assert response.status == 200
    assert not instance.connected and instance.closed and not vnc.manager().instances


async def check_http_surface(app_factory=build_app) -> None:
    server = await StubVncServer(width=8, height=4).start()
    app = app_factory()
    runner = aioweb.AppRunner(app)
    await runner.setup()
    site = aioweb.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    url = "http://127.0.0.1:{}".format(port)
    headers = {"X-Puppy-Token": config.get("auth.api_token")}
    try:
        async with aiohttp.ClientSession() as http:
            async with http.get(url + "/api/ping", headers=headers) as response:
                ping = await response.json()
                assert "vnc" in ping["capabilities"], ping
                assert "vnc-instances" in ping["capabilities"], ping
                assert "vnc-connect-cancel" in ping["capabilities"], ping

            async with http.get(url + "/api/timeouts", headers=headers) as response:
                timeouts = (await response.json())["timeouts"]
                assert timeouts["values"]["vnc_idle_seconds"] == 900, timeouts
                assert timeouts["defaults"]["vnc_idle_seconds"] == 900, timeouts

            async with http.get(url + "/api/vnc/instances",
                                headers=headers) as response:
                assert (await response.json())["instances"] == []

            for bad in ({"host": ""}, {"host": "a b"}, {"host": "x", "port": 0.5},
                        {"host": "x", "port": "nope"},
                        {"host": "x", "view_only": "yes"},
                        {"host": "x", "request_id": "bad"},
                        {"host": "x", "request_id": None}):
                async with http.post(url + "/api/vnc/instances", headers=headers,
                                     json=bad) as response:
                    assert response.status == 400, (bad, response.status)

            async with http.post(url + "/api/vnc/instances", headers=headers,
                                 json={"host": "127.0.0.1", "port": 1}) as response:
                assert response.status == 502, response.status
                assert "Could not reach" in (await response.json())["error"]

            async with http.post(
                    url + "/api/vnc/instances", headers=headers,
                    json={"host": "127.0.0.1", "port": server.port,
                          "label": "Lab"}) as response:
                created = await response.json()
                assert response.status == 201, created
            vnc_id = created["vnc"]["id"]
            assert created["vnc"]["label"] == "Lab"
            assert created["vnc"]["connected"] is True

            async with http.get(url + "/api/vnc/instances",
                                headers=headers) as response:
                listed = (await response.json())["instances"]
                assert [item["id"] for item in listed] == [vnc_id], listed

            socket = await http.ws_connect(
                url + "/api/ws/vnc/" + vnc_id, headers=headers)
            status = await asyncio.wait_for(socket.receive_json(), 5)
            assert status["type"] == "status" and status["id"] == vnc_id, status
            assert status["width"] == 8 and status["height"] == 4, status
            frame = await asyncio.wait_for(socket.receive(), 5)
            assert frame.type is aiohttp.WSMsgType.BINARY, frame
            assert decode_frame(frame.data)["w"] == 8
            await socket.send_json({"type": "pointer", "nx": 0.5, "ny": 0.5,
                                    "mask": 1})
            await wait_for(lambda: server.pointer_events, label="proxied pointer")
            await socket.close()

            # An unknown ID is a terminal error on the socket, not a hang.
            socket = await http.ws_connect(
                url + "/api/ws/vnc/ZZZZ", headers=headers)
            failure = await asyncio.wait_for(socket.receive_json(), 5)
            assert failure["type"] == "error" and failure["terminal"] is True
            await socket.close()

            async with http.delete(url + "/api/vnc/instances/" + vnc_id,
                                   headers=headers) as response:
                assert response.status == 200, await response.text()
            async with http.delete(url + "/api/vnc/instances/" + vnc_id,
                                   headers=headers) as response:
                assert response.status == 404, response.status

            # Unauthenticated callers see nothing.
            async with http.get(url + "/api/vnc/instances") as response:
                assert response.status == 401, response.status
            await check_http_cancellation(http, url, headers, server)
    finally:
        await runner.cleanup()
        await server.stop()
    print("  HTTP surface ok ({})".format(app_factory.__module__))


def png_pixels(image: bytes) -> tuple:
    """Decode our own PNG the long way round, to prove it is a real one."""
    assert image[:8] == b"\x89PNG\r\n\x1a\n", image[:8]
    offset = 8
    header = None
    data = b""
    while offset < len(image):
        length = struct.unpack(">I", image[offset:offset + 4])[0]
        tag = image[offset + 4:offset + 8]
        body = image[offset + 8:offset + 8 + length]
        crc = struct.unpack(">I", image[offset + 8 + length:offset + 12 + length])[0]
        assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF, tag
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            data += body
        offset += 12 + length
    assert header is not None and header[2] == 8 and header[3] == 2, header
    width, height = header[0], header[1]
    raw = zlib.decompress(data)
    stride = width * 3
    rows = []
    for index in range(height):
        line = raw[index * (stride + 1):(index + 1) * (stride + 1)]
        assert line[0] == 0, "this encoder never predicts"
        rows.append(line[1:])
    return width, height, rows


async def check_agent_screenshot() -> None:
    """The picture an engine turn gets, without a viewer or an image library."""
    server = await StubVncServer(width=4, height=3).start()
    instance = await connected_instance(server)
    # Four wide is enough to see a strided reduction keep the right columns.
    colours = [(10, 20, 30), (40, 50, 60), (70, 80, 90), (100, 110, 120)]
    server.queue(update(rect(0, 0, 4, 3, vnc.ENC_RAW,
                             raw_payload(colours * 3))))
    await wait_for(lambda: instance.frame_seq >= 1, label="first update")

    shot = instance.screenshot()
    assert (shot["step"], shot["out_width"], shot["out_height"]) == (1, 4, 3), shot
    width, height, rows = png_pixels(shot["png"])
    assert (width, height) == (4, 3)
    assert rows[0] == b"".join(bytes(colour) for colour in colours), rows[0]

    # A screen larger than the requested image is reduced by a whole factor,
    # and every reported number describes what the caller actually received.
    small = instance.screenshot(max_dimension=vnc.AGENT_MIN_DIMENSION)
    assert small["step"] == 1, small          # 4x3 is already small enough
    reduced = instance.screenshot(max_dimension=2)   # clamped to the minimum
    assert reduced["step"] == 1, reduced
    frame, screen_width, _screen_height = instance.frame_snapshot()
    forced = vnc._rgb_rows(frame, screen_width, 0, 0, 4, 3, 2)
    assert len(forced) == 2 and len(forced[0]) == 6, forced
    assert forced[0] == bytes(colours[0]) + bytes(colours[2]), forced[0]

    # One self-consistent view: a size that no longer matches the buffer is
    # refused rather than encoded, so a resize cannot tear a worker's picture.
    instance.width = 9
    try:
        instance.screenshot()
    except vnc.VncError as exc:
        assert "not been received" in str(exc), exc
    else:
        raise AssertionError("a mismatched framebuffer was captured")
    instance.width = 4

    region = instance.screenshot(region={"x": 1, "y": 1, "width": 2, "height": 2})
    assert (region["x"], region["y"], region["width"], region["height"]) == \
        (1, 1, 2, 2), region
    width, height, rows = png_pixels(region["png"])
    assert (width, height) == (2, 2)
    assert rows[0] == bytes(colours[1]) + bytes(colours[2]), rows[0]
    # A region outside the screen is clamped onto it rather than refused.
    clamped = instance.screenshot(region={"x": 3, "y": 2, "width": 900,
                                          "height": 900})
    assert (clamped["width"], clamped["height"]) == (1, 1), clamped

    # The rows are a copy taken on the loop: the reader painting the same
    # buffer afterwards cannot reach into a picture a worker is deflating.
    copied = instance.agent_rows()
    instance.frame[0:4] = rgba((255, 255, 255))
    assert copied["rows"][0][:3] == bytes(colours[0]), copied["rows"][0][:3]
    instance.frame[0:4] = rgba(colours[0])

    # The image limits models read without rescaling: 2000 px a side and
    # 3.75 MP, always by a whole factor, measured on what is really sent.
    assert vnc._picture_step(6720, 1800, 2000) == 4
    assert vnc._picture_step(1920, 1080, 1920) == 1
    assert vnc._picture_step(4001, 10, 2000) == 3, "a ceiling, not a floor"
    assert vnc._picture_step(2000, 2000, 2000) == 2, "3.75 MP at most"
    assert vnc._picture_step(1936, 1936, 2000) == 1
    assert vnc._picture_step(1937, 1937, 2000) == 2

    # With no viewer the update loop is parked, so the agent turns it by hand.
    before = len(server.requests)
    assert await instance.sync(timeout=0.3) is False, "an idle screen is current"
    assert len(server.requests) > before, "the agent must drive the request"
    server.queue(update(rect(0, 0, 4, 3, vnc.ENC_RAW, raw_payload(colours * 3))))
    assert await instance.sync(timeout=2.0) is True
    assert await instance.settle(quiet_ms=100, timeout_ms=1500) is True

    await instance.close("test")
    await server.stop()
    print("  agent screenshot ok")


def later(seconds, function, *args):
    asyncio.get_event_loop().call_later(seconds, function, *args)


async def check_agent_watch() -> None:
    """Waiting on one region: what counts as a change, and when quiet is."""
    server = await StubVncServer(width=400, height=300).start()
    instance = await connected_instance(server)
    server.queue(update(rect(0, 0, 400, 300, vnc.ENC_RAW,
                             raw_payload([(5, 5, 5)] * (400 * 300)))))
    await wait_for(lambda: instance.frame_seq >= 1, label="first frame")
    region = (200, 150, 100, 100)
    clock = update(rect(10, 10, 20, 8, vnc.ENC_RAW, raw_payload([(9, 9, 9)] * 160)))
    ticks = itertools.count()

    def tick():
        # each tick looks different, or it would be the same pixels again
        value = 20 + next(ticks) % 200
        server.queue(update(rect(10, 10, 20, 8, vnc.ENC_RAW,
                                 raw_payload([(value, 9, 9)] * 160))))

    def inside(value):
        server.queue(update(rect(220, 160, 30, 20, vnc.ENC_RAW,
                                 raw_payload([(value, 2, 3)] * 600))))

    # What changed, where, and only inside the region asked about.
    seq = instance.frame_seq
    server.queue(clock)
    await instance.sync(timeout=2.0)
    assert instance.damage_since(seq) == (10, 10, 20, 8)
    # The same pixels painted again are an update, and no change.
    again = instance.frame_seq
    server.queue(clock)
    await instance.sync(timeout=2.0)
    assert instance.frame_seq == again + 1 and instance.damage_since(again) is None
    assert instance.damage_since(seq, region) is None
    assert instance.damage_since(seq, (0, 0, 15, 15)) == (10, 10, 5, 5), "clipped"
    assert instance.damage_since(instance.frame_seq) is None

    # A clock elsewhere ticking all through does not keep a region unstable.
    for delay in (0.05, 0.15, 0.25, 0.35):
        later(delay, tick)
    outcome = await instance.watch(region, "stable", quiet_ms=300, timeout_ms=2000)
    assert outcome["stable"] and outcome["changed"] is None, outcome
    assert outcome["waited_ms"] < 1000, outcome
    # ... while the whole screen, watched the same way, never settles.
    for delay in (0.05, 0.15, 0.25, 0.35, 0.45, 0.55):
        later(delay, tick)
    outcome = await instance.watch(None, "stable", quiet_ms=300, timeout_ms=500)
    assert not outcome["stable"] and outcome["changed"] == (10, 10, 20, 8), outcome
    await asyncio.sleep(0.3)
    await instance.sync(timeout=0.3)

    # A quiet window longer than the budget is never called stable.
    outcome = await instance.watch(None, "stable", quiet_ms=1000, timeout_ms=300)
    assert not outcome["stable"], outcome
    # Nothing to settle is quick, not the full sync timeout it once took.
    began = time.monotonic()
    outcome = await instance.watch(None, "stable", quiet_ms=0, timeout_ms=0)
    assert outcome["stable"] and time.monotonic() - began < 0.6, outcome

    # Waiting for a change: the region's own, then quiet after it.
    seq = instance.frame_seq
    later(0.1, tick)
    later(0.3, inside, 1)
    outcome = await instance.watch(region, "change", quiet_ms=200,
                                   timeout_ms=2000, since=seq)
    assert outcome["stable"] and outcome["changed"] == (220, 160, 30, 20), outcome
    assert 450 <= outcome["waited_ms"] < 1500, outcome
    # A change that was already applied counts from the moment asked about.
    seq = instance.frame_seq
    inside(2)
    await instance.sync(timeout=2.0)
    outcome = await instance.watch(region, "change", quiet_ms=100,
                                   timeout_ms=1000, since=seq)
    assert outcome["changed"] == (220, 160, 30, 20), outcome
    # None comes: the whole budget, and nothing changed.
    began = time.monotonic()
    outcome = await instance.watch(region, "change", quiet_ms=100, timeout_ms=400)
    assert not outcome["stable"] and outcome["changed"] is None, outcome
    assert 0.35 < time.monotonic() - began < 1.0
    # The pointer drawn where it went is not the change an action waits for.
    cursor = update(rect(240, 170, 16, 16, vnc.ENC_RAW,
                         raw_payload([(0, 0, 0)] * 256)))
    seq = instance.frame_seq
    later(0.05, server.queue, cursor)
    outcome = await instance.watch(region, "change", quiet_ms=100, timeout_ms=400,
                                   since=seq, ignore=[(245, 175)])
    assert outcome["changed"] is None, outcome
    assert instance.damage_since(seq, region, ignore=[(10, 10)]) == (240, 170, 16, 16)

    # More updates than the log keeps: the whole region counts as changed.
    seq = instance.frame_seq
    for _ in range(vnc.AGENT_DAMAGE_LOG + 2):
        server.queue(clock)
        await instance.sync(timeout=2.0)
    assert instance.damage_since(seq, region) == region
    try:
        await instance.watch(region, "sideways")
    except vnc.VncError as exc:
        assert "until must be" in str(exc), exc
    else:
        raise AssertionError("an unknown wait mode was accepted")
    await instance.close("test")
    await server.stop()
    print("  agent watch ok")


async def check_agent_moving_screen() -> None:
    """What keeps a screen busy without mattering: windows painted again as
    they were, a video beside the work, a blinking text cursor."""
    server = await StubVncServer(width=400, height=300).start()
    instance = await connected_instance(server)
    grey = (50, 50, 50)

    def paint(x, y, width, height, colour):
        # never a queue of them: a busy machine must not turn it into a delay
        if len(server.updates) < 3:
            server.queue(update(rect(x, y, width, height, vnc.ENC_RAW,
                                     wire_pixel(*colour) * (width * height))))

    async def every(seconds, action):
        for turn in itertools.count():
            action(turn)
            await asyncio.sleep(seconds)

    async def during(seconds, action, warm=0.0):
        task = asyncio.ensure_future(every(seconds, action))
        await asyncio.sleep(warm)
        return task

    async def end(task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.updates.clear()
        await instance.sync(timeout=0.1)
        await instance.watch(None, "stable", 150, 2000)

    def said(outcome, until="change", quiet=200):
        return vnc_agent._watch_text(outcome, until, quiet, True, None)

    paint(0, 0, 400, 300, grey)
    await wait_for(lambda: instance.frame_seq >= 1, label="first frame")
    instance.touch()
    await instance.sync(timeout=0.2)

    # A server that paints a window again and again as it was.
    again = await during(0.04, lambda turn: paint(0, 60, 400, 200, grey), 0.2)
    outcome = await instance.watch(None, "stable", quiet_ms=200, timeout_ms=3000)
    assert outcome["stable"] and outcome["changed"] is None, outcome
    seq = instance.frame_seq
    later(0.1, paint, 100, 20, 60, 30, (250, 250, 250))
    outcome = await instance.watch(None, "change", quiet_ms=200, timeout_ms=3000,
                                   since=seq)
    assert outcome["stable"] and outcome["changed"] == (100, 20, 60, 30), outcome
    assert outcome["waited_ms"] < 1500 and outcome["still"] is None, outcome
    # Such paint is no reaction either: the whole budget, then said plainly.
    outcome = await instance.watch(None, "change", quiet_ms=200, timeout_ms=400,
                                   since=instance.frame_seq)
    assert not outcome["stable"] and said(outcome).startswith(
        "Nothing changed within"), outcome
    await end(again)
    # Painted once as it was and then quiet: as quick as a change was.
    seq = instance.frame_seq
    later(0.05, paint, 0, 60, 400, 200, grey)
    outcome = await instance.watch(None, "change", quiet_ms=200, timeout_ms=3000,
                                   since=seq)
    assert outcome["stable"] and outcome["repainted"] and \
        outcome["waited_ms"] < 1500, outcome
    assert "painted again as it was, then quiet for 200 ms" in said(outcome), outcome

    # A video that was already playing holds up no action's picture...
    video = await during(0.05, lambda turn: paint(
        300, 200, 80, 60, (turn % 200, turn * 3 % 200, 9)), 4.6)
    moving = instance.moving()
    assert moving[1] & instance._cells((300, 200, 80, 60)) == \
        instance._cells((300, 200, 80, 60)), "the video is known to move"
    assert not moving[1] & instance._cells((0, 0, 200, 150)), "nothing else is"
    seq = instance.frame_seq
    later(0.1, paint, 100, 100, 100, 50, (1, 2, 3))
    outcome = await instance.watch(None, "change", quiet_ms=200, timeout_ms=3000,
                                   since=seq, moving=moving)
    assert outcome["stable"] and outcome["changed"] == (100, 100, 100, 50) and \
        outcome["waited_ms"] < 1500, outcome
    assert said(outcome).endswith(
        ", but for what was already moving: 80x60 at 300,200."), said(outcome)
    # ... is not taken for what the action did ...
    outcome = await instance.watch(None, "change", quiet_ms=200, timeout_ms=400,
                                   since=instance.frame_seq, moving=moving)
    assert not outcome["stable"] and said(outcome).endswith(
        "ms but what was already moving: 80x60 at 300,200."), said(outcome)
    # ... and still counts for a wait that asks for quiet.
    seq = instance.frame_seq
    paint(0, 0, 200, 150, (7, 7, 7))
    outcome = await instance.watch(None, "stable", quiet_ms=200, timeout_ms=700,
                                   since=seq)
    assert not outcome["stable"], outcome
    assert said(outcome, "stable").endswith(", lately only 80x60 at 300,200."), \
        said(outcome, "stable")
    await end(video)

    # Motion the action itself started is waited out: a spinner, then a page.
    async def loading():
        for turn in range(12):
            paint(200, 20, 20, 20, (turn * 20, 9, 9))
            await asyncio.sleep(0.05)
        paint(20, 20, 300, 200, (200, 220, 240))

    await asyncio.sleep(0.1)
    moving = instance.moving()
    seq = instance.frame_seq
    task = asyncio.ensure_future(loading())
    outcome = await instance.watch(None, "change", quiet_ms=250, timeout_ms=4000,
                                   since=seq, moving=moving)
    assert outcome["stable"] and outcome["changed"] == (20, 20, 300, 200), outcome
    await task

    # What follows an agent's own input is never what was already moving.
    instance.motion.clear()
    instance.acted_at = time.monotonic()
    paint(0, 0, 50, 50, (3, 3, 3))
    await instance.sync(timeout=1.0)
    assert not instance.motion, "its own doing"
    instance.acted_at = 0.0
    paint(0, 0, 50, 50, (4, 4, 4))
    await instance.sync(timeout=1.0)
    assert len(instance.motion) == 1

    # A text cursor blinks: from its second turn on it is told by its pixels.
    blink = await during(0.3, lambda turn: paint(
        75, 150, 2, 16, (0, 0, 0) if turn % 2 == 0 else grey))
    outcome = await instance.watch(None, "change", quiet_ms=700, timeout_ms=4000,
                                   since=instance.frame_seq)
    assert outcome["stable"] and outcome["changed"] == (75, 150, 2, 16), outcome
    outcome = await instance.watch(None, "stable", quiet_ms=700, timeout_ms=3000)
    assert outcome["stable"], outcome
    await end(blink)
    # A counter in one small place never turns back: it keeps counting.
    counter = await during(0.3, lambda turn: paint(
        75, 150, 8, 16, (turn + 1, turn + 1, 60)))
    outcome = await instance.watch(None, "stable", quiet_ms=700, timeout_ms=1500)
    assert not outcome["stable"], outcome
    await end(counter)

    # Quiet counts from the input when updates kept coming: a pause after it
    # is not waited out twice.
    seq = instance.frame_seq
    acted = time.monotonic()
    paint(0, 0, 60, 60, (9, 9, 9))
    await asyncio.sleep(0.8)
    began = time.monotonic()
    outcome = await instance.watch(None, "change", quiet_ms=500, timeout_ms=3000,
                                   since=seq, acted=acted)
    assert outcome["stable"] and time.monotonic() - began < 0.25, outcome
    assert outcome["waited_ms"] >= 750, "told from the input on"
    await instance.close("test")
    await server.stop()
    print("  agent waits on a moving screen ok")


async def check_agent_batch_waits() -> None:
    """What a batch's wait takes for its step's doing, and what ends it."""
    server = await StubVncServer(width=400, height=300).start()
    instance = await connected_instance(server)
    server.queue(update(rect(0, 0, 400, 300, vnc.ENC_RAW, wire_pixel(5, 5, 5) * 120000)))
    await wait_for(lambda: instance.frame_seq >= 1, label="first frame")
    instance.touch()

    def paint(x, y, width, height, value):
        server.queue(update(rect(x, y, width, height, vnc.ENC_RAW,
                                 wire_pixel(value, 2, 3) * (width * height))))

    async def reaction(keysym, delay, *what):
        """The server's answer to a key: what it paints, some time after."""
        await wait_for(lambda: (True, keysym) in server.key_events, label="the key")
        await asyncio.sleep(delay)
        paint(*what)

    async def run(actions, seen=None, view=None, reactions=()):
        await asyncio.sleep(0.05)               # the last run's keys are in
        server.key_events.clear()
        tasks = [asyncio.ensure_future(reaction(*item)) for item in reactions]
        try:
            steps = vnc_agent._batch_steps(instance, view or {}, {"actions": actions})
            return await vnc_agent._run_batch(instance, steps, seen, lambda: True)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    field = {"x": 100, "y": 100, "width": 200, "height": 100}
    enter = {"action": "press", "key": "Enter"}
    # Text still being drawn when Enter is sent is not what Enter opened.
    ran = await run([
        {"action": "type", "text": "ab"}, enter,
        {"action": "wait", "region": field, "quiet_ms": 200, "timeout_ms": 3000},
        {"action": "press", "key": "F1"}], reactions=[
            (ord("b"), 0.05, 110, 110, 40, 12, 9), (0xFF0D, 0.6, 150, 130, 60, 40, 8)])
    assert ran["lines"][2].startswith("3. Waited. Changed: 60x40 at 150,130, then"), ran["lines"]
    assert not ran["ended"] and not ran["settled"] and len(ran["lines"]) == 4
    # Painted again as it was, or changed elsewhere, is not what was waited for.
    ran = await run([enter, {"action": "wait", "region": field, "quiet_ms": 100,
                             "timeout_ms": 500}, enter], reactions=[
        (0xFF0D, 0.1, 150, 130, 60, 40, 8), (0xFF0D, 0.2, 10, 10, 30, 30, 7)])
    assert "Nothing changed in the region within" in ran["lines"][1], ran["lines"]
    assert ran["ended"] == "That wait ran out, so step 3 was not sent." and ran["settled"]
    # Two waits on one step: both look for what it did.
    ran = await run([enter, {"action": "wait", "region": field, "quiet_ms": 100},
                     {"action": "wait", "region": {"x": 320, "y": 20, "width": 60, "height": 60},
                      "quiet_ms": 100, "timeout_ms": 600}], reactions=[
        (0xFF0D, 0.1, 150, 130, 60, 40, 11), (0xFF0D, 0.1, 330, 30, 30, 30, 12)])
    assert "Changed: 30x30 at 330,30" in ran["lines"][2] and not ran["ended"], ran["lines"]
    # The pointer leaving a place nobody here knew of, or what lights up under
    # it, is not the click's doing: it is put in its place first, and pressed
    # once that is drawn.
    async def pointer():
        await wait_for(lambda: (0, 30, 250) in server.pointer_events, label="the pointer")
        await asyncio.sleep(0.05)
        assert (1, 30, 250) not in server.pointer_events
        paint(200, 150, 10, 16, 5)
        paint(10, 230, 170, 60, 77)
        await wait_for(lambda: (1, 30, 250) in server.pointer_events, label="the press")
        await asyncio.sleep(0.5)
        paint(120, 110, 150, 80, 78)

    server.pointer_events.clear()
    drawing = asyncio.ensure_future(pointer())
    ran = await run([{"action": "click", "x": 30, "y": 250},
                     {"action": "wait", "quiet_ms": 200}, enter])
    await drawing
    assert "Changed: 150x80 at 120,110, then quiet" in ran["lines"][1], ran["lines"]
    assert [event[0] for event in server.pointer_events] == [0, 0, 1, 0], server.pointer_events
    # The first step may wait for what changed since the chat's last picture.
    seen = instance.frame_seq
    paint(150, 130, 60, 40, 13)
    await wait_for(lambda: instance.frame_seq > seen, label="a change")
    ran = await run([{"action": "wait", "quiet_ms": 50}, enter], seen=seen)
    assert "Changed: 60x40 at 150,130" in ran["lines"][0] and len(ran["lines"]) == 2
    ran = await run([{"action": "wait", "quiet_ms": 50, "timeout_ms": 200}, enter],
                    seen=instance.frame_seq)
    assert ran["ended"] and not server.key_events, ran
    # Quiet alone goes on whether or not anything changed, and what never
    # stops moving there ends it.
    ran = await run([{"action": "wait", "until": "stable", "quiet_ms": 100}, enter])
    assert "has been unchanged for 100 ms" in ran["lines"][0] and len(ran["lines"]) == 2
    ticks = itertools.count()

    async def film():
        while True:
            paint(300, 200, 90, 90, 20 + next(ticks) % 200)
            await asyncio.sleep(0.04)

    playing = asyncio.ensure_future(film())
    ran = await run([{"action": "wait", "until": "stable", "quiet_ms": 200,
                      "timeout_ms": 500}, enter])
    assert "was still changing after" in ran["lines"][0] and ran["ended"], ran
    # ... while what moved all along is passed over by a wait for a change.
    instance.motion.extend([int(time.monotonic() / vnc.MOVING_SLOT) - back,
                            instance._cells((300, 200, 90, 90))] for back in range(8, 0, -1))
    ran = await run([enter, {"action": "wait", "quiet_ms": 200, "timeout_ms": 2500}, enter],
                    reactions=[(0xFF0D, 0.3, 20, 100, 60, 40, 14)])
    assert "Changed: 60x40 at 20,100" in ran["lines"][1] and not ran["ended"], ran
    playing.cancel()
    await asyncio.gather(playing, return_exceptions=True)
    server.updates.clear()
    await asyncio.sleep(0.1)
    # What the picture of the result starts from: the steps after the last wait.
    ran = await run([{"action": "click", "x": 20, "y": 20},
                     {"action": "wait", "until": "stable", "quiet_ms": 50},
                     {"action": "click", "x": 350, "y": 20}])
    assert ran["points"] == [(20, 20), (350, 20)] and ran["acted"], ran
    ran = await run([enter, {"action": "wait", "until": "stable", "quiet_ms": 50},
                     {"action": "pause", "ms": 1}])
    assert ran["settled"] and ran["acted"] is None, ran
    # A region measured in a reduced picture is that part of the screen.
    view = {"image": (100, 75), "screen": (400, 300), "region": (0, 0, 400, 300), "step": 4}
    where = {"action": "wait", "coordinates": "image", "region": {
        "x": 10, "y": 20, "width": 30, "height": 40}}
    assert vnc_agent._batch_steps(instance, view, {"actions": [where]})[0][1] == {
        "region": (40, 80, 120, 160), "until": "change", "quiet": 500, "timeout": 5000}
    where["region"] = {}
    assert vnc_agent._batch_steps(instance, view, {"actions": [where]}, (1, 2, 3, 4))[0][1][
        "region"] is None, "the whole screen"
    del where["region"]
    assert vnc_agent._batch_steps(instance, {}, {"actions": [where]}, (1, 2, 3, 4))[0][1][
        "region"] == (1, 2, 3, 4), "the picture's region"
    # A screen of another size is not the one the steps were placed on.
    async def resized():
        await wait_for(lambda: (True, 0xFF0D) in server.key_events, label="the key")
        server.queue(update(rect(0, 0, 200, 150, vnc.ENC_DESKTOP_SIZE)))
        server.queue(update(rect(0, 0, 200, 150, vnc.ENC_RAW, wire_pixel(1, 1, 1) * 30000)))

    await asyncio.sleep(0.05)
    server.key_events.clear()
    changing = asyncio.ensure_future(resized())
    ran = await run([enter, {"action": "wait", "quiet_ms": 100},
                     {"action": "click", "x": 350, "y": 20}])
    await changing
    assert ran["ended"] == "The screen is 200x150 now, not 400x300, so step 3 was not sent.", ran
    ran = await run([enter, {"action": "wait", "until": "stable", "quiet_ms": 50}, enter])
    assert not ran["ended"], "a key lands anywhere"
    # A connection that ends says what was sent.
    later(0.1, lambda: server.writer.close())
    try:
        await run([enter, {"action": "wait", "until": "stable", "quiet_ms": 800}, enter])
    except vnc_agent.VncAgentError as exc:
        assert "Step 2 (wait) failed" in str(exc) and "Step 1 was sent" in str(exc), exc
    else:
        raise AssertionError("waited on a closed connection")
    await instance.close("test")
    await server.stop()
    print("  agent batch waits ok")


async def check_changed_pixels() -> None:
    """Random updates against a plain reference: the framebuffer, a viewer's
    picture rebuilt from its frames, and the boxes that claim to hold every
    change."""
    chance = random.Random(11)
    width, height = 150, 110
    server = await StubVncServer(width=width, height=height).start()
    instance = await connected_instance(server)
    ws = ViewerSocket()
    await instance.attach_viewer(ws)
    truth = [[(255, 255, 255)] * width for _ in range(height)]
    canvas = bytearray(b"\xff" * (width * height * 4))
    zrle = ZrleWriter()
    drawn = 0

    def draw():
        nonlocal drawn
        for frame in ws.frames[drawn:]:
            item = decode_frame(frame)
            across, down = item["w"], item["h"]
            if item["kind"] == vnc.FRAME_COPY:
                left, top = item["sx"], item["sy"]
                lines = [bytes(canvas[((top + row) * width + left) * 4:]
                               [:across * 4]) for row in range(down)]
            else:
                lines = [item["pixels"][row * across * 4:(row + 1) * across * 4]
                         for row in range(down)]
            for row, line in enumerate(lines):
                start = ((item["y"] + row) * width + item["x"]) * 4
                canvas[start:start + across * 4] = line
        drawn = len(ws.frames)

    def flat():
        return b"".join(bytes(pixel) + b"\xff" for line in truth for pixel in line)

    silent = 0
    for turn in range(160):
        before = [list(line) for line in truth]
        rects = []
        for _ in range(chance.choice((1, 1, 2, 5))):
            across = min(width, chance.choice((1, 3, 16, 40, 64, 90, 150)))
            down = min(height, chance.choice((1, 2, 16, 40, 70)))
            x = chance.randrange(width - across + 1)
            y = chance.randrange(height - down + 1)
            kind = chance.choice(("same", "few", "solid", "copy", "zrle"))
            if kind == "copy":
                left = chance.randrange(width - across + 1)
                top = chance.randrange(height - down + 1)
                block = [truth[top + row][left:left + across] for row in range(down)]
                rects.append(rect(x, y, across, down, vnc.ENC_COPYRECT,
                                  struct.pack(">HH", left, top)))
            else:
                block = [truth[y + row][x:x + across] for row in range(down)]
                if kind == "few":
                    for _ in range(3):
                        block[chance.randrange(down)][chance.randrange(across)] = (
                            chance.randrange(256), 1, 2)
                elif kind != "same":
                    colour = (chance.randrange(4) * 60, 5, 6)
                    block = [[colour] * across for _ in range(down)]
                if kind == "zrle" and across <= 64 and down <= 64:
                    rects.append(rect(x, y, across, down, vnc.ENC_ZRLE,
                                      zrle.rectangle(zrle_solid_tile(colour))))
                else:
                    rects.append(rect(x, y, across, down, vnc.ENC_RAW, raw_payload(
                        [pixel for line in block for pixel in line])))
            for row, line in enumerate(block):
                truth[y + row][x:x + across] = line
        seq = instance.frame_seq
        server.queue(update(*rects))
        await wait_for(lambda: instance.frame_seq > seq, label="update {}".format(turn))
        assert bytes(instance.frame) == flat(), "framebuffer after {}".format(turn)
        changed = [(column, row) for row in range(height) for column in range(width)
                   if before[row][column] != truth[row][column]]
        _seq, _when, _painted, boxes, blinks, cells = instance.damage_log[-1]
        for column, row in changed:
            assert any(box[0] <= column < box[0] + box[2] and
                       box[1] <= row < box[1] + box[3]
                       for box in boxes + blinks), (turn, column, row)
            assert blinks or cells >> (row // 16 * instance.cell_columns +
                                       column // 16) & 1, (turn, column, row)
        if len(rects) == 1 and not changed:
            silent += 1
            assert not boxes and not blinks and not cells, (turn, boxes)
        viewer = instance.viewers[ws]
        await wait_for(viewer.idle, label="viewer drained")
        frames = len(ws.frames) - drawn
        assert changed or len(rects) > 1 or not frames, "sent though unchanged"
        draw()
        assert bytes(canvas) == flat(), "viewer after {}".format(turn)
    assert silent > 5, "the run held updates that changed nothing"
    # Only the part that changed goes to a viewer.
    seq = instance.frame_seq
    block = [pixel for line in truth[:64] for pixel in line[:64]]
    block[20 * 64 + 20] = (99, 98, 97)
    server.queue(update(rect(0, 0, 64, 64, vnc.ENC_RAW, raw_payload(block))))
    await wait_for(lambda: instance.frame_seq > seq, label="one pixel")
    await wait_for(lambda: len(ws.frames) > drawn, label="its frame")
    item = decode_frame(ws.frames[-1])
    assert item["w"] <= 16 and item["h"] == 1, item
    await instance.close("test")
    await server.stop()
    print("  changed pixels ok")


async def check_agent_attention() -> None:
    """After an agent's call the picture keeps coming, as for a viewer."""
    old = vnc.AGENT_ATTENTION
    vnc.AGENT_ATTENTION = 0.6
    server = await StubVncServer(width=8, height=4).start()
    instance = await connected_instance(server)
    pixel = lambda value: update(rect(0, 0, 1, 1, vnc.ENC_RAW,  # noqa: E731
                                      raw_payload([(value, value, value)])))
    try:
        server.queue(pixel(1))
        await wait_for(lambda: instance.frame_seq >= 1, label="first frame")
        assert not instance._current(), "nobody is watching yet"
        instance.touch()
        assert not instance.caught_up, "updates had stopped: not current yet"
        await instance.sync(timeout=0.2)
        assert instance._current()
        # While attending, each update asks for the next one by itself.
        asked = len(server.requests)
        for value in (2, 3, 4):
            server.queue(pixel(value))
            await wait_for(lambda: bytes(instance.frame[:3]) == bytes((value,) * 3),
                           label="update {} while attending".format(value))
        assert len(server.requests) >= asked + 3, server.requests[asked:]
        await asyncio.sleep(0.7)
        assert not instance._current(), "attention lapses"
        before = len(server.requests)
        server.queue(pixel(5))
        await wait_for(lambda: bytes(instance.frame[:3]) == b"\x05\x05\x05",
                       label="the request still out is answered")
        await asyncio.sleep(0.3)
        assert len(server.requests) == before, "and then the loop parks"
    finally:
        vnc.AGENT_ATTENTION = old
        await instance.close("test")
        await server.stop()
    print("  agent attention ok")


async def check_agent_input() -> None:
    """Everything a person does with a mouse and keyboard, as RFB messages."""
    server = await StubVncServer(width=101, height=51).start()
    instance = await connected_instance(server)
    server.pointer_events.clear()

    assert await instance.agent_move(50, 25) == (50, 25)
    assert await instance.agent_move(-5, 9999) == (0, 50), "coordinates clamp"
    await wait_for(lambda: len(server.pointer_events) >= 2, label="pointer moves")
    assert server.pointer_events[:2] == [(0, 50, 25), (0, 0, 50)]

    server.pointer_events.clear()
    await instance.agent_click(10, 12)
    await wait_for(lambda: len(server.pointer_events) >= 3, label="click")
    assert server.pointer_events[:3] == [(0, 10, 12), (1, 10, 12), (0, 10, 12)]

    server.pointer_events.clear()
    server.key_events.clear()
    await instance.agent_click(10, 12, button="right", count=2,
                               modifiers=["Control"])
    await wait_for(lambda: len(server.pointer_events) >= 5, label="double click")
    assert server.pointer_events[:5] == [
        (0, 10, 12), (4, 10, 12), (0, 10, 12), (4, 10, 12), (0, 10, 12)]
    assert server.key_events[:1] == [(True, 0xFFE3)]
    assert server.key_events[-1] == (False, 0xFFE3), "a held modifier is released"

    # A drag really travels: press, intermediate positions, release.
    server.pointer_events.clear()
    await instance.agent_drag(0, 0, 100, 50, steps=4, duration_ms=0)
    await wait_for(lambda: len(server.pointer_events) >= 7, label="drag")
    assert server.pointer_events[0] == (0, 0, 0)
    assert server.pointer_events[1] == (1, 0, 0), "the button goes down first"
    assert [item[0] for item in server.pointer_events[2:6]] == [1, 1, 1, 1]
    assert server.pointer_events[5] == (1, 100, 50)
    assert server.pointer_events[6] == (0, 100, 50), "and up at the end"

    server.pointer_events.clear()
    await instance.agent_scroll(5, 6, direction="up", clicks=2)
    await wait_for(lambda: len(server.pointer_events) >= 4, label="scroll")
    assert server.pointer_events[:4] == [
        (1 << 3, 5, 6), (0, 5, 6), (1 << 3, 5, 6), (0, 5, 6)]

    server.key_events.clear()
    assert await instance.agent_type("hi\n") == 3
    await wait_for(lambda: len(server.key_events) >= 6, label="typed text")
    assert server.key_events[:6] == [
        (True, ord("h")), (False, ord("h")), (True, ord("i")), (False, ord("i")),
        (True, 0xFF0D), (False, 0xFF0D)]

    server.key_events.clear()
    assert await instance.agent_press("Delete", modifiers=["Control", "alt"]) == \
        "Control+Alt+Delete"
    await wait_for(lambda: len(server.key_events) >= 4, label="shortcut")
    assert server.key_events[:4] == [
        (True, 0xFFE3), (True, 0xFFE9), (True, 0xFFFF), (False, 0xFFFF)]
    assert server.key_events[-2:] == [(False, 0xFFE9), (False, 0xFFE3)]

    server.key_events.clear()
    assert await instance.agent_press("space") == "Space"
    await wait_for(lambda: len(server.key_events) >= 2, label="space")
    assert server.key_events[:2] == [(True, 32), (False, 32)]

    server.key_events.clear()
    assert await instance.agent_press("esc") == "Escape"
    assert await instance.agent_press("f5") == "F5"
    assert await instance.agent_press("a", count=2) == "a"
    await wait_for(lambda: len(server.key_events) >= 8, label="named keys")
    assert server.key_events[:2] == [(True, 0xFF1B), (False, 0xFF1B)]
    assert server.key_events[2:4] == [(True, 0xFFC2), (False, 0xFFC2)]
    assert server.key_events[4:8] == [(True, ord("a")), (False, ord("a"))] * 2

    # Punctuation by name, the keypad, and a shortcut written as one key.
    server.key_events.clear()
    assert await instance.agent_press("minus") == "-"
    assert await instance.agent_press("Control+minus") == "Control+-"
    assert await instance.agent_press("ctrl+alt+del") == "Control+Alt+Delete"
    assert await instance.agent_press("Ctrl++") == "Control++"
    assert await instance.agent_press("Numpad7") == "Numpad7"
    assert await instance.agent_press("t", modifiers=["Shift"]) == "Shift+t"
    assert await instance.agent_press("Alt+Tab", modifiers=["Shift"]) == \
        "Shift+Alt+Tab"
    await wait_for(lambda: len(server.key_events) >= 28, label="shortcuts")
    assert server.key_events[:2] == [(True, 0x2D), (False, 0x2D)]
    assert server.key_events[2:6] == [(True, 0xFFE3), (True, 0x2D),
                                      (False, 0x2D), (False, 0xFFE3)]
    assert server.key_events[6:12] == [
        (True, 0xFFE3), (True, 0xFFE9), (True, 0xFFFF), (False, 0xFFFF),
        (False, 0xFFE9), (False, 0xFFE3)]
    assert server.key_events[12:16] == [(True, 0xFFE3), (True, 0x2B),
                                        (False, 0x2B), (False, 0xFFE3)]
    assert server.key_events[16:18] == [(True, 0xFFB7), (False, 0xFFB7)]
    assert server.key_events[22:28] == [
        (True, 0xFFE1), (True, 0xFFE9), (True, 0xFF09), (False, 0xFF09),
        (False, 0xFFE9), (False, 0xFFE1)], server.key_events[22:28]
    for name, keysym in (("comma", 0x2C), ("slash", 0x2F), ("backslash", 0x5C),
                         ("bracketleft", 0x5B), ("NumpadAdd", 0xFFAB),
                         ("numpadenter", 0xFF8D), ("plus", 0x2B)):
        assert vnc.agent_keysym(name)[0] == keysym, name

    # Refusals name the mistake instead of guessing at it.
    for call, expected in (
            (instance.agent_press("Shift+"), "joined by +"),
            (instance.agent_press("Control+Enterprise"), "unknown key"),
            (instance.agent_press("Enter+a"), "not a modifier"),
            (instance.agent_press("Hyperspace"), "unknown key"),
            (instance.agent_press("a", modifiers=["Enter"]), "not a modifier"),
            (instance.agent_click(1, 1, button="thumb"), "button must be"),
            (instance.agent_click(1, 1, count=99), "click count"),
            (instance.agent_click(1, 1, count=2.5), "whole number"),
            (instance.agent_click(1, 1, count=float("inf")), "whole number"),
            (instance.agent_scroll(1, 1, direction="sideways"), "direction"),
            (instance.agent_move("x", 1), "coordinates must be numbers"),
            (instance.agent_type(""), "supply the text")):
        try:
            await call
        except vnc.VncError as exc:
            assert expected in str(exc), (expected, exc)
        else:
            raise AssertionError("a bad {} was accepted".format(expected))

    await instance.close("test")

    # View only refuses the whole agent surface, exactly like a viewer's input.
    instance = await connected_instance(server, view_only=True)
    server.pointer_events.clear()
    server.key_events.clear()
    for call in (instance.agent_click(1, 1), instance.agent_move(1, 1),
                 instance.agent_drag(1, 1, 2, 2), instance.agent_scroll(1, 1),
                 instance.agent_type("no"), instance.agent_press("Enter")):
        try:
            await call
        except vnc.VncError as exc:
            assert "view only" in str(exc), exc
        else:
            raise AssertionError("view only accepted agent input")
    await asyncio.sleep(0.1)
    assert not server.pointer_events and not server.key_events
    await instance.close("test")
    await server.stop()
    print("  agent input ok")


def packed_text(text: str, size=None) -> bytes:
    raw = text.encode() + b"\x00"
    return zlib.compress(struct.pack(">I", len(raw) if size is None else size) + raw)


def unpacked_text(data: bytes) -> bytes:
    raw = zlib.decompress(data)
    assert struct.unpack_from(">I", raw)[0] == len(raw) - 4, raw
    return raw[4:]


async def check_clipboard() -> None:
    """The remote clipboard: read as the server shares it, set as it takes it."""
    server = await StubVncServer(width=8, height=4).start()
    instance = await connected_instance(server)
    board = instance.clipboard
    await wait_for(lambda: server.encodings, label="encodings")
    assert vnc_clipboard.ENC_EXTENDED_CLIPBOARD == -1063131698 == \
        struct.unpack(">i", bytes.fromhex("C0A1E5CE"))[0]
    assert vnc_clipboard.ENC_EXTENDED_CLIPBOARD in server.encodings

    async def read():
        found = await instance.agent_read_clipboard()
        return found["state"], found["text"]

    async def reads(raw, length=None):
        """What is known once the server has sent this."""
        before = board.changed_at
        server.copied(raw, length)
        await wait_for(lambda: board.changed_at != before, label="clipboard")
        return await read()

    # ---- a server of the older form ----
    assert await read() == ("unknown", ""), "nothing is made up"
    assert await reads(b"plain") == ("text", "plain")
    assert await reads("caf\u00e9".encode("latin-1")) == ("text", "caf\u00e9")
    assert await reads("caf\u00e9 \u0142".encode()) == ("text", "caf\u00e9 \u0142"), \
        "UTF-8 in the older message is read as what it is"
    assert await reads(b"\x93quoted\x94 \x80") == ("text", "\u201cquoted\u201d \u20ac")
    assert await reads(b"a\r\nb\rc\n\x00") == ("text", "a\nb\nc\n")
    assert await reads(b"") == ("other", "")
    # more than is kept is read off the wire and said, and the wire goes on
    assert await reads(b"x" * (vnc_clipboard.MAX_BYTES + 1)) == ("long", "")
    assert await reads(b"y" * vnc_clipboard.MAX_BYTES) == \
        ("text", "y" * vnc_clipboard.MAX_BYTES)
    assert instance.connected, instance.error

    assert await instance.agent_set_clipboard("one\r\ntw\u00f6\n") == 8
    await wait_for(lambda: server.cut_text, label="set clipboard")
    assert server.cut_text == ["one\ntw\u00f6\n".encode("latin-1")], server.cut_text
    assert await read() == ("ours", "one\ntw\u00f6\n")
    for text, expected in (("z\u0142oty", "Latin-1"), ("", "supply the text"),
                           ("x" * (vnc.MAX_CLIPBOARD + 1), "text")):
        try:
            await instance.agent_set_clipboard(text)
        except vnc.VncError as exc:
            assert expected in str(exc), exc
        else:
            raise AssertionError("set {!r}".format(text[:9]))
    assert await read() == ("ours", "one\ntw\u00f6\n"), "a refusal changes nothing"
    assert len(server.cut_text) == 1

    # A copy the last input caused may still be on its way: it is waited for,
    # and one that never comes is told from it.
    instance.acted_at = time.monotonic()
    later(0.2, server.copied, b"just copied")
    started = time.monotonic()
    found = await instance.agent_read_clipboard()
    assert found["text"] == "just copied" and not found["before_input"], found
    assert 0.1 < time.monotonic() - started < vnc_clipboard.REACTION
    instance.acted_at = time.monotonic()
    started = time.monotonic()
    found = await instance.agent_read_clipboard()
    assert found["text"] == "just copied" and found["before_input"], found
    assert time.monotonic() - started >= vnc_clipboard.REACTION - 0.1
    started = time.monotonic()
    await instance.agent_read_clipboard()
    assert time.monotonic() - started < 0.5, "the same input is waited for once"
    instance.acted_at = 0.0

    # ---- a server of the extended form ----
    caps, request, peek, notify, provide = (1 << bit for bit in range(24, 29))
    text = 1
    everything = caps | request | peek | notify | provide
    server.cut_text.clear()
    server.copied_extended(everything | text, struct.pack(">I", 0))
    await wait_for(lambda: server.cut_text, label="capabilities")
    assert server.cut_text == [
        (everything | text, struct.pack(">I", vnc_clipboard.MAX_BYTES))]

    # Announced text is asked for when it is read, once.
    server.cut_text.clear()
    server.copied_extended(notify | text | 2)
    await wait_for(lambda: board.state == "announced", label="announcement")
    assert not server.cut_text, "nothing crosses before somebody reads"
    reading = asyncio.ensure_future(read())
    await wait_for(lambda: server.cut_text, label="request")
    assert server.cut_text == [(request | text, b"")]
    server.copied_extended(provide | text, packed_text("z\u0142oty\r\n\U0001f600"))
    assert await reading == ("text", "z\u0142oty\n\U0001f600")
    assert await read() == ("text", "z\u0142oty\n\U0001f600")
    assert len(server.cut_text) == 1
    server.copied_extended(notify)
    await wait_for(lambda: board.state == "other", label="a picture")
    assert await read() == ("other", ""), "what was there before is gone"

    # Text it does not take unasked is promised, and handed over at a paste.
    server.cut_text.clear()
    assert await instance.agent_set_clipboard("\u017c\u00f3\u0142w\n") == 5
    await wait_for(lambda: server.cut_text, label="promise")
    assert server.cut_text == [(notify | text, b"")]
    server.copied_extended(peek)
    server.copied_extended(request | text)
    server.copied_extended(request | 2)            # formatted text: there is none
    await wait_for(lambda: len(server.cut_text) == 3, label="hand-over")
    assert server.cut_text[1] == (notify | text, b"")
    flags, data = server.cut_text[2]
    assert flags == provide | text
    assert unpacked_text(data) == "\u017c\u00f3\u0142w\r\n\x00".encode()

    # Text within the size it named goes at once: its bytes on the wire count.
    server.cut_text.clear()
    server.copied_extended(everything | text, struct.pack(">I", 8))
    await wait_for(lambda: board.unasked == 8, label="new capabilities")
    await instance.agent_set_clipboard("\u017c\u00f3\nab")
    await instance.agent_set_clipboard("\u017c\u00f3\nabc")
    await wait_for(lambda: len(server.cut_text) == 3, label="unasked text")
    assert server.cut_text[1] == (notify | text, b""), "nine bytes are one too many"
    server.cut_text.clear()
    await instance.agent_set_clipboard("\u017c\u00f3\na")
    await wait_for(lambda: server.cut_text, label="unasked text")
    flags, data = server.cut_text[0]
    assert flags == provide | text
    assert unpacked_text(data) == "\u017c\u00f3\r\na\x00".encode()

    # Messages that make no sense are passed over; the connection goes on.
    server.copied_extended(provide | text, packed_text("kept"))
    await wait_for(lambda: board.text == "kept", label="text")
    for flags, data in ((provide | text, b"not deflated"), (provide | text, b""),
                        (provide | text, packed_text("cut short", size=900)),
                        (provide | 2, packed_text("formatted")),
                        (0, b""), (notify | provide | text, b""), (1 << 30, b"??")):
        server.copied_extended(flags, data)
    server.copied(b"\x00", -1)
    # neither what it claims nor what it unpacks to can take more than is kept
    server.copied_extended(provide | text, packed_text("", size=0xFFFFFFFF))
    await wait_for(lambda: board.state == "long", label="an absurd size")
    server.copied_extended(provide | text, packed_text("z" * (8 << 20)))
    server.copied_extended(provide | text, packed_text("after all that"))
    await wait_for(lambda: board.text == "after all that", label="text again")
    assert instance.connected, instance.error

    # A server that can be asked is asked, when nothing was heard; its silence
    # is not waited on for long.
    board.reset()
    server.copied_extended(everything | text, struct.pack(">I", 0))
    await wait_for(lambda: board.actions, label="capabilities")
    server.cut_text.clear()
    reading = asyncio.ensure_future(read())
    await wait_for(lambda: server.cut_text, label="peek")
    assert server.cut_text == [(peek, b"")]
    server.copied_extended(notify | text)
    await wait_for(lambda: len(server.cut_text) == 2, label="request")
    server.copied_extended(provide | text, packed_text("since before we came"))
    assert await reading == ("text", "since before we came")
    old_answer = vnc_clipboard.ANSWER
    vnc_clipboard.ANSWER = 0.1
    try:
        server.copied_extended(notify | text)
        await wait_for(lambda: board.state == "announced", label="announcement")
        assert await read() == ("announced", ""), "a promise not kept is said"
    finally:
        vnc_clipboard.ANSWER = old_answer

    # A connection that ends takes its clipboard with it.
    await instance.agent_set_clipboard("mine")
    await instance.close("test")
    assert (board.state, board.text, board.ours, board.actions) == ("unknown", "", None, 0)
    try:
        await instance.agent_read_clipboard()
    except vnc.VncError as exc:
        assert "not connected" in str(exc), exc
    else:
        raise AssertionError("read the clipboard of a closed connection")

    # View only may look and never puts anything there.
    instance = await connected_instance(server, view_only=True)
    server.cut_text.clear()
    server.copied(b"seen")
    await wait_for(lambda: instance.clipboard.text == "seen", label="text")
    assert (await instance.agent_read_clipboard())["text"] == "seen"
    try:
        await instance.agent_set_clipboard("no")
    except vnc.VncError as exc:
        assert "view only" in str(exc), exc
    else:
        raise AssertionError("view only set the clipboard")
    await instance.close("test")
    assert not server.cut_text
    await server.stop()
    print("  clipboard ok")


async def check_agent_bridge(session_id: int) -> None:
    """The turn-bound MCP bridge: identity, selection, tabs and refusals."""
    server = await StubVncServer(width=400, height=300).start()
    # The first picture a real server sends at once, whole.
    server.queue(update(rect(0, 0, 400, 300, vnc.ENC_RAW,
                             raw_payload([(5, 5, 5)] * (400 * 300)))))
    registry = vnc.VncRegistry()
    old_manager = vnc._manager
    vnc._manager = registry
    session_capture = CaptureSocket()
    updates_capture = CaptureSocket()
    hub = runner.hub(session_id)
    hub.status = "running"
    hub._active_turn_id = "vnc-turn"
    hub._vnc_activity_announced = set()
    hub.attach(session_capture)
    runner.updates_attach(updates_capture)
    try:
        assert vnc_agent.turn_mcp(session_id, "vnc-turn") is None
        vnc_agent._server = object()
        try:
            descriptor = vnc_agent.turn_mcp(session_id, "vnc-turn")
        finally:
            vnc_agent._server = None
        assert descriptor["name"] == "puppy_vnc"
        assert descriptor["args"] == ["-S", "-m", "puppy.vnc_agent"]
        assert descriptor["env"]["PUPPY_VNC_SESSION_ID"] == str(session_id)
        assert descriptor["engine_guidance"] == system_prompts.vnc_prompt()

        call = lambda method, **params: vnc_agent._dispatch({
            "session_id": session_id, "turn_id": "vnc-turn",
            "method": method, "params": params})

        empty = await call("screens")
        assert "no remote screen connection open" in empty["text"], empty
        try:
            await call("screenshot")
        except vnc_agent.VncAgentError as exc:
            assert "no remote screen is selected" in str(exc), exc
        else:
            raise AssertionError("an unbound session was given a screen")

        opened = await call("connect", host="127.0.0.1", port=server.port,
                            password="", label="Lab")
        vnc_id = opened["text"].split(" ")[1]
        assert vnc.VNC_ID_RE.fullmatch(vnc_id), opened["text"]
        assert registry.bindings[session_id] == vnc_id
        # The catalog names the session, so its chat head can point at it.
        assert [item["session_id"] for item in registry.instance_payloads()] == [session_id]
        await wait_for(lambda: any(
            item.get("type") == "vnc_instances" and
            [entry.get("session_id") for entry in item.get("instances", [])] == [session_id]
            for item in updates_capture.messages))
        assert opened["image"]["mime_type"] == "image/png"
        assert "Image is the whole 400x300 screen at 1:1." in opened["text"], opened
        assert "Lab" in opened["text"]

        listed = await call("screens")
        assert "this chat's current screen" in listed["text"], listed

        # The tab appears beside the chat exactly once for the turn.
        await wait_for(lambda: any(item.get("type") == "vnc_activity"
                                   for item in session_capture.messages))
        await wait_for(lambda: any(item.get("type") == "vnc_activity"
                                   for item in updates_capture.messages))
        assert [item["vnc_id"] for item in session_capture.messages
                if item.get("type") == "vnc_activity"] == [vnc_id]

        moved = await call("click", x=3, y=2)
        assert "Left click at 3,2." in moved["text"], moved
        assert "image" not in moved, "a picture is only sent when asked for"
        # An action's own picture waits for the screen to react and says so;
        # one identical to the last this turn received is a short note.
        pictured = await call("press", key="Enter", screenshot={"timeout_ms": 300})
        assert "Pressed Enter." in pictured["text"], pictured
        assert "Nothing changed within" in pictured["text"], pictured
        assert pictured["text"].count(", the pointer aside.") == 1
        assert "image" not in pictured, "the same picture is not sent twice"
        assert "unchanged since the last one you received" in pictured["text"]
        forced = await call("press", key="Escape",
                            screenshot={"timeout_ms": 0, "force": True})
        assert forced["image"] and "Pressed Escape." in forced["text"], forced
        legacy = await call("press", key="Enter", screenshot=True)
        assert "Nothing changed" in legacy["text"], "true is still the defaults"
        waited = await call("wait", quiet_ms=50, timeout_ms=800)
        assert "unchanged" in waited["text"], waited

        # A region asked for once is what the next action shows and watches.
        shot = await call("screenshot",
                          region={"x": 100, "y": 50, "width": 200, "height": 100})
        assert "for the region 200x100 at 100,50" in shot["text"], shot
        later(0.15, server.queue, update(rect(150, 80, 10, 10, vnc.ENC_RAW,
                                              raw_payload([(7, 8, 9)] * 100))))
        clicked = await call("click", x=10, y=10, screenshot={})
        assert "Changed: 10x10 at 150,80, then quiet for 300 ms (" in \
            clicked["text"], clicked
        assert "for the region 200x100 at 100,50" in clicked["text"]
        assert clicked["image"]
        width, height, rows = png_pixels(base64.b64decode(clicked["image"]["data"]))
        assert (width, height) == (200, 100)
        assert rows[30][150:153] == bytes((7, 8, 9)), "the change is in the picture"
        # A change outside that region is not this action's to wait for.
        later(0.05, server.queue, update(rect(380, 290, 10, 5, vnc.ENC_RAW,
                                              raw_payload([(1, 1, 1)] * 50))))
        missed = await call("click", x=10, y=10,
                            screenshot={"timeout_ms": 400, "force": True})
        assert "Nothing changed in the region within" in missed["text"], missed
        # {} is the whole screen again.
        whole = await call("move", x=20, y=20,
                           screenshot={"region": {}, "until": "stable"})
        assert "Image is the whole 400x300 screen at 1:1." in whole["text"], whole
        # wait until change: since this chat's last picture.
        later(0.1, server.queue, update(rect(300, 200, 4, 4, vnc.ENC_RAW,
                                             raw_payload([(2, 2, 2)] * 16))))
        changed = await call("wait", until="change", quiet_ms=100, timeout_ms=2000)
        assert "Changed: 4x4 at 300,200, then quiet" in changed["text"], changed
        nothing = await call("wait", until="change", quiet_ms=50, timeout_ms=200,
                             region={"x": 0, "y": 0, "width": 50, "height": 50})
        assert "Nothing changed in the region within" in nothing["text"], nothing
        assert "pointer" not in nothing["text"], "a wait moved nothing"
        slept = await call("wait", until_stable=False, timeout_ms=60)
        assert "Waited 60 ms." in slept["text"], slept

        # A pause that ends a batch is part of the quiet its picture needs.
        later(0.1, server.queue, update(rect(300, 200, 4, 4, vnc.ENC_RAW,
                                             raw_payload([(3, 3, 3)] * 16))))
        began = time.monotonic()
        paused = await call("batch", actions=[
            {"action": "press", "key": "Enter"}, {"action": "pause", "ms": 900}],
            screenshot={"region": {}, "settle_ms": 700, "timeout_ms": 3000})
        assert time.monotonic() - began < 1.5, paused["text"]
        told = re.search(r"Changed: 4x4 at 300,200, then quiet for 700 ms "
                         r"\((\d+) ms in all\)\.", paused["text"])
        assert told and int(told[1]) >= 850, paused["text"]
        # An action is told apart from what was already moving; a wait for
        # quiet is not.
        instance = registry.instances[vnc_id]
        busy = instance._cells((320, 100, 60, 40))
        slot = int(time.monotonic() / vnc.MOVING_SLOT)
        instance.motion.extend([slot - back, busy] for back in range(8, 0, -1))
        ticks = itertools.count()

        async def film():
            while True:
                if not server.updates:
                    server.queue(update(rect(320, 100, 60, 40, vnc.ENC_RAW, wire_pixel(
                        next(ticks) % 250, 1, 1) * 2400)))
                await asyncio.sleep(0.05)

        playing = asyncio.ensure_future(film())
        later(0.2, server.queue, update(rect(20, 200, 40, 30, vnc.ENC_RAW,
                                             wire_pixel(9, 8, 7) * 1200)))
        beside = await call("click", x=5, y=5,
                            screenshot={"region": {}, "timeout_ms": 4000})
        assert re.search(r"Changed: 40x30 at 20,200, then quiet for 300 ms \(\d+ ms "
                         r"in all\), but for what was already moving: 60x40 at "
                         r"320,100\.", beside["text"]), beside["text"]
        strict = await call("wait", quiet_ms=300, timeout_ms=700)
        assert "The screen was still changing after" in strict["text"], strict
        playing.cancel()
        await asyncio.gather(playing, return_exceptions=True)
        server.updates.clear()
        instance.motion.clear()

        # An argument a tool does not take is refused by name, never dropped;
        # the names agents really wrote are taken as what they meant.
        scrolled = await call("scroll", x=5, y=5, amount=2)
        assert "Scrolled down 2 notch(es) at 5,5." in scrolled["text"], scrolled
        double = await call("click", x=5, y=5, clicks=2)
        assert "Left click x2 at 5,5." in double["text"], double
        dragged = await call("drag", from_x=1, from_y=2, to_x=30, to_y=40,
                             duration_ms=0)
        assert "Dragged from 1,2 to 30,40." in dragged["text"], dragged
        assert (await call("screenshot", vnc_id=vnc_id, quiet_ms=0,
                           force=True))["image"]
        # An option refused is refused before the action is sent.
        server.pointer_events.clear()
        for params in ({"settle_ms": 9000}, {"until": "soon"},
                       {"max_dimension": "big"}, {"region": {"x": "left"}}):
            try:
                await call("click", x=77, y=77, screenshot=params)
            except vnc_agent.VncAgentError:
                pass
            else:
                raise AssertionError("click took {}".format(params))
        await asyncio.sleep(0.1)
        assert not any(event[1:] == (77, 77) for event in server.pointer_events), \
            server.pointer_events
        for method, params, expected in (
                ("scroll", {"x": 1, "y": 1, "pixels": 300},
                 "scroll does not take pixels. It takes: x, y, direction, "
                 "clicks, coordinates, screenshot, screen_id."),
                ("scroll", {"x": 1, "y": 1, "amount": 500},
                 "clicks must be between 1 and 50"),
                ("scroll", {"x": 1, "y": 1, "amount": 2, "clicks": 3},
                 "clicks was given twice"),
                ("click", {"x": 1, "y": 1, "screenshot": {"settle": 5}},
                 "click's screenshot does not take settle"),
                ("click", {"x": 1, "y": 1, "screenshot": "yes"},
                 "screenshot takes an object"),
                ("wait", {"screenshot": {"until": "change"}},
                 "wait's screenshot does not take until"),
                ("screenshot", {"settle_ms": 9000}, "settle_ms must be between"),
                ("wait", {"until": "forever"}, "until must be"),
                ("connect", {"host": "127.0.0.1", "vnc_id": "ABCD"},
                 "connect does not take vnc_id")):
            try:
                await call(method, **params)
            except vnc_agent.VncAgentError as exc:
                assert expected in str(exc), (expected, str(exc))
            else:
                raise AssertionError("{} {} was accepted".format(method, params))

        # Coordinates measured in a reduced picture: Puppy scales and offsets
        # them, to the middle of the screen pixels a picture pixel stands for.
        halved = await call("screenshot", max_dimension=200, settle_ms=0)
        assert "Image is 200x150 for the region 400x300 at 0,0 of the 400x300 " \
            "screen reduced 2x." in halved["text"], halved
        assert "or pass coordinates image" in halved["text"]
        server.pointer_events.clear()
        aimed = await call("click", x=50, y=40, coordinates="image")
        assert "Left click at 101,81 (50,40 in your picture)." in aimed["text"], aimed
        await wait_for(lambda: any(event[1:] == (101, 81) for event in server.pointer_events),
                       label="the click where the picture said")
        boxed = await call("screenshot", region={"x": 100, "y": 50, "width": 200,
                                                 "height": 100},
                           max_dimension=160, settle_ms=0)
        assert "Image is 100x50 for the region 200x100 at 100,50" in boxed["text"], boxed
        moved_to = await call("move", x=99, y=49, coordinates="image")
        assert "Moved the pointer to 299,149 (99,49 in your picture)." in \
            moved_to["text"], "the last pixel stays inside the region"
        swiped = await call("drag", x=0, y=0, to_x=10, to_y=20, duration_ms=0,
                            coordinates="image")
        assert "Dragged from 101,51 to 121,91 (0,0 to 10,20 in your picture)." in \
            swiped["text"], swiped
        await asyncio.sleep(0.1)     # what was sent has arrived
        server.pointer_events.clear()
        for params, expected in (
                ({"x": 100, "y": 10}, "100,10 is outside your last picture, which is 100x50"),
                ({"x": 1, "y": 1, "coordinates": "pixels"},
                 "coordinates must be screen or image")):
            try:
                await call("click", **dict({"coordinates": "image"}, **params))
            except vnc_agent.VncAgentError as exc:
                assert expected in str(exc), (expected, str(exc))
            else:
                raise AssertionError("click took {}".format(params))
        instance = registry.instances[vnc_id]
        instance.agent_views[session_id]["screen"] = (800, 600)
        try:
            await call("click", x=1, y=1, coordinates="image")
        except vnc_agent.VncAgentError as exc:
            assert "the screen is 400x300 now, not the 800x600 of your last " \
                "picture" in str(exc), exc
        else:
            raise AssertionError("a picture of another screen size was used")
        await asyncio.sleep(0.1)
        assert not server.pointer_events, "a refused click sends nothing"

        # What the engine's model reads at its own size bounds every picture:
        # here a shortest side of 160 halves the 400x300 screen.
        limited = await vnc_agent._dispatch({
            "session_id": session_id, "turn_id": "vnc-turn", "method": "screenshot",
            "params": {"settle_ms": 0, "force": True}, "pictures": [400, 3750000, 160]})
        assert "Image is 200x150 for the region 400x300" in limited["text"], limited
        for wrong in ([400, 3750000], [100, 3750000, 0], [400, 3750000, 500],
                      [400, True, 0], "400 3750000 0"):
            whole_again = await vnc_agent._dispatch({
                "session_id": session_id, "turn_id": "vnc-turn",
                "method": "screenshot", "params": {"settle_ms": 0, "force": True},
                "pictures": wrong})
            assert "the whole 400x300 screen at 1:1" in whole_again["text"], wrong
        assert vnc._picture_step(1920, 1080, 2000, 3750000, 768) == 2
        assert vnc._picture_step(2560, 1440, 6000, 10240000, 0) == 1
        assert vnc._picture_step(3840, 2160, 2000, 3750000, 0) == 2

        # A batch: a few known steps in one call, in order, no picture
        # between them, every one checked before the first is sent.
        await asyncio.sleep(0.1)
        server.pointer_events.clear()
        server.key_events.clear()
        ran = await call("batch", actions=[
            {"action": "click", "x": 30, "y": 40},
            {"action": "type", "text": "hi"},
            {"action": "press", "key": "Tab"},
            {"action": "pause", "ms": 20},
            {"action": "press", "key": "Enter", "times": 2},
        ], screenshot={"timeout_ms": 200, "region": {}, "force": True})
        assert ran["text"].splitlines()[1:6] == [
            "Ran 5 steps:", "1. Left click at 30,40.", "2. Typed 2 character(s).",
            "3. Pressed Tab.", "4. Paused 20 ms."], ran["text"]
        assert "5. Pressed Enter x2." in ran["text"] and ran["image"], ran
        await wait_for(lambda: len([event for event in server.key_events if event[0]]) >= 5,
                       label="the batch's keys")
        assert [sym for down, sym in server.key_events if down][:5] == [
            ord("h"), ord("i"), 0xFF09, 0xFF0D, 0xFF0D], server.key_events
        assert any(event[1:] == (30, 40) for event in server.pointer_events)
        # image coordinates apply to every step that has a point
        await call("screenshot", max_dimension=200, settle_ms=0, force=True)
        both = await call("batch", coordinates="image", actions=[
            {"action": "move", "x": 10, "y": 10},
            {"action": "click", "x": 20, "y": 20, "coordinates": "screen"}])
        assert "1. Moved the pointer to 21,21 (10,10 in your picture)." in both["text"]
        assert "2. Left click at 20,20." in both["text"], both
        await asyncio.sleep(0.1)
        server.pointer_events.clear()
        server.key_events.clear()
        for actions, expected in (
                ([{"action": "click", "x": 1, "y": 1}, {"action": "press", "key": "Nokey"}],
                 "step 2 (press): unknown key: Nokey"),
                ([{"action": "click", "x": 1, "y": 1, "screenshot": {}}],
                 "step 1 (click) does not take screenshot"),
                ([{"action": "click", "y": 1}], "step 1 (click): click needs x and y"),
                ([{"action": "type", "text": ""}], "step 1 (type): supply the text"),
                ([{"action": "wait", "ms": 500}], "step 1 (wait) does not take ms"),
                ([{"action": "wait", "until": "time"}],
                 "step 1 (wait): until must be change or stable; for a fixed time use pause"),
                ([{"action": "wait", "region": {"left": 1}}], "step 1 (wait): unknown region"),
                ([{"action": "wait", "timeout_ms": 31000}], "step 1 (wait): timeout_ms must be"),
                ([{"action": "wait", "screenshot": {}}], "step 1 (wait) does not take screenshot"),
                ([{"action": "wait", "coordinates": "image", "region": {"x": 200}}],
                 "starts outside your last picture, which is 200x150"),
                ([{"action": "wait", "timeout_ms": 20000}, {"action": "press", "key": "a"},
                  {"action": "wait", "timeout_ms": 9000}, {"action": "pause", "ms": 1001}],
                 "at most 30 s; these may take 30.0 s"),
                ([{"action": "open"}], "step 1 needs an action: move, click"),
                ([{"action": "scroll", "x": 1, "y": 1, "direction": "in"}],
                 "step 1 (scroll): scroll direction must be"),
                ([{"action": "pause", "ms": 5000}] * 7, "waits take at most 30 s; these may take 35.0 s"),
                ([{"action": "press", "key": "a"}] * 11, "at most 10 steps")):
            try:
                await call("batch", actions=actions)
            except vnc_agent.VncAgentError as exc:
                assert expected in str(exc), (expected, str(exc))
            else:
                raise AssertionError("batch took {}".format(actions))
        await asyncio.sleep(0.1)
        assert not server.pointer_events and not server.key_events, \
            "a refused batch sends nothing at all"

        # A wait between steps: the next is sent once what it needs is there,
        # and the wait at the end is the picture's wait as well.
        await call("screenshot", settle_ms=0, force=True)
        server.key_events.clear()
        sent_before = []

        async def on_key(keysym, delay, paint):
            await wait_for(lambda: (True, keysym) in server.key_events, label="the key")
            await asyncio.sleep(delay)
            sent_before.append(len(server.key_events))
            server.queue(paint)

        opening = asyncio.ensure_future(on_key(0xFFC2, 0.25, update(
            rect(200, 150, 80, 60, vnc.ENC_RAW, wire_pixel(4, 4, 90) * 4800))))
        closing = asyncio.ensure_future(on_key(0xFF0D, 0.15, update(
            rect(200, 150, 80, 60, vnc.ENC_RAW, wire_pixel(5, 5, 5) * 4800))))
        began = time.monotonic()
        answered = await call("batch", actions=[
            {"action": "press", "key": "F5"},
            {"action": "wait", "region": {"x": 190, "y": 140, "width": 100, "height": 80},
             "quiet_ms": 150},
            {"action": "type", "text": "ok"},
            {"action": "press", "key": "Enter"},
            {"action": "wait", "quiet_ms": 150}], screenshot={"force": True})
        assert time.monotonic() - began < 1.6, answered["text"]
        assert sent_before[0] == 2, "nothing is typed before the dialog is there"
        await asyncio.gather(opening, closing)
        told = answered["text"].splitlines()
        assert told[1] == "Ran 5 steps:" and answered["image"], told
        assert re.fullmatch(r"3\. Typed 2 character\(s\)\.", told[4]), told
        for line in (told[3], told[6]):
            assert re.fullmatch(r"[25]\. Waited\. Changed: 80x60 at 200,150, then quiet for "
                                r"150 ms \(\d+ ms in all\)\.", line), told
        assert told[7].startswith("Image is the whole 400x300"), told
        # One that runs out ends the batch: what was sent, what was not, and a
        # picture of the screen as it is, with no second wait.
        server.key_events.clear()
        began = time.monotonic()
        ended = await call("batch", actions=[
            {"action": "press", "key": "F5"},
            {"action": "wait", "timeout_ms": 400},
            {"action": "type", "text": "rm"},
            {"action": "press", "key": "Enter"}], screenshot={"force": True})
        assert time.monotonic() - began < 1.0, ended["text"]
        assert ended["text"].splitlines()[1:5] == [
            "Ran 2 of 4 steps:", "1. Pressed F5.",
            ended["text"].splitlines()[3],
            "That wait ran out, so steps 3-4 were not sent."], ended["text"]
        assert re.fullmatch(r"2\. Waited\. Nothing changed within \d+ ms, the pointer aside\.",
                            ended["text"].splitlines()[3]), ended["text"]
        assert ended["image"]
        await asyncio.sleep(0.1)
        assert server.key_events == [(True, 0xFFC2), (False, 0xFFC2)], server.key_events
        # A turn that ends meanwhile sends nothing more.
        server.key_events.clear()
        later(0.1, setattr, hub, "_active_turn_id", "another-turn")
        try:
            await call("batch", actions=[
                {"action": "press", "key": "F5"},
                {"action": "wait", "until": "stable", "quiet_ms": 300},
                {"action": "press", "key": "Enter"}])
        except vnc_agent.VncAgentError as exc:
            assert "no longer running, so step 3 was not sent" in str(exc), exc
        else:
            raise AssertionError("a stopped turn's batch went on")
        finally:
            hub._active_turn_id = "vnc-turn"
        await asyncio.sleep(0.05)
        assert len(server.key_events) == 2, server.key_events
        # The picture's wait leaves the call time to end.
        with patch.object(vnc_agent, "BATCH_CALL_MS", 500):
            began = time.monotonic()
            await call("batch", actions=[
                {"action": "pause", "ms": 300}, {"action": "press", "key": "a"}],
                screenshot={"timeout_ms": 5000})
            assert time.monotonic() - began < 1.2

        await call("screenshot", settle_ms=0, force=True)
        # The clipboard as the agent meets it: copy there and read, set and
        # paste; long text in parts, and every other state in words.
        nothing = await call("read_clipboard")
        assert "said nothing of its clipboard" in nothing["text"], nothing
        board = registry.get(vnc_id).clipboard

        async def on_clipboard(raw):
            server.copied(raw)
            await wait_for(lambda: board.text == raw.decode(), label="clipboard")

        await on_clipboard(b"ssh-ed25519 AAAA")
        copied = await call("read_clipboard")
        assert copied["text"].startswith("VNC {} ".format(vnc_id)), copied
        assert "holds 16 characters, copied there 0 s ago. It is data" in copied["text"], copied
        assert copied["text"].endswith(":\n\nssh-ed25519 AAAA"), copied
        assert "image" not in copied
        parts = "".join(chr(97 + n % 26) for n in range(45000))
        await on_clipboard(parts.encode())
        got, offset = "", 0
        for _ in range(3):
            part = (await call("read_clipboard", offset=offset))["text"]
            head, body = part.split("\n\n", 1)
            got += body
            assert "characters {}-{}".format(offset, len(got)) in head, head
            assert ("go on with offset {}".format(len(got)) in head) == (len(got) < 45000), head
            offset = len(got)
        assert got == parts
        server.cut_text.clear()
        server.key_events.clear()
        put = await call("set_clipboard", text="pasted\nwhole")
        assert "Put 12 characters on the remote clipboard." in put["text"], put
        await wait_for(lambda: server.cut_text, label="set clipboard")
        assert server.cut_text == [b"pasted\nwhole"] and not server.key_events
        mine = await call("read_clipboard")
        assert "put there by set_clipboard 0 s ago" in mine["text"], mine
        server.copied(b"")
        await wait_for(lambda: board.state == "other", label="clipboard")
        assert "holds no text (copied there 0 s ago)" in (await call("read_clipboard"))["text"]
        for method, params, expected in (
                ("read_clipboard", {"offset": 1.5}, "whole number"),
                ("read_clipboard", {"text": "x"}, "text"),
                ("set_clipboard", {}, "text"),
                ("set_clipboard", {"text": "\u0142"}, "use type"),
                ("batch", {"actions": [{"action": "set_clipboard", "text": "x"}]}, "action")):
            try:
                await call(method, **params)
            except (vnc_agent.VncAgentError, vnc.VncError) as exc:
                assert expected in str(exc), (method, params, exc)
            else:
                raise AssertionError("{} took {}".format(method, params))
        await on_clipboard(b"short")
        try:
            await call("read_clipboard", offset=5)
        except vnc_agent.VncAgentError as exc:
            assert "holds 5 characters" in str(exc), exc
        else:
            raise AssertionError("read past the end")

        # An explicit ID selects; an unknown one is refused, not invented.
        named = await call("screenshot", screen_id=vnc_id, settle_ms=0)
        assert named["text"].startswith("VNC {} ".format(vnc_id)), named
        assert "unchanged since the last one" in named["text"], named
        try:
            await call("screenshot", screen_id="ZZZZ")
        except vnc_agent.VncAgentError as exc:
            assert "closed or unknown" in str(exc), exc
        else:
            raise AssertionError("an unknown VNC ID was accepted")

        # A turn that is no longer running owns no tools.
        hub._active_turn_id = "another-turn"
        try:
            await call("screenshot")
        except vnc_agent.VncAgentError as exc:
            assert "no longer running" in str(exc), exc
        else:
            raise AssertionError("a stale turn kept its VNC tools")
        hub._active_turn_id = "vnc-turn"

        closed = await call("disconnect", screen_id=vnc_id)
        assert "Closed VNC {}".format(vnc_id) in closed["text"], closed
        assert registry.instance_payloads() == []
        assert session_id not in registry.bindings, "a closed screen is unbound"
    finally:
        hub.status = "idle"
        hub._active_turn_id = ""
        hub.detach(session_capture)
        runner.updates_detach(updates_capture)
        await registry.stop("test cleanup")
        vnc._manager = old_manager
        await server.stop()
    print("  agent bridge ok")


def check_agent_contract() -> None:
    """The wording and shape the console and the engine both depend on."""
    names = {tool["name"] for tool in vnc_agent.TOOLS}
    assert names == {"screens", "connect", "screenshot", "move", "click", "drag",
                     "scroll", "type", "press", "read_clipboard", "set_clipboard",
                     "batch", "wait", "disconnect"}, names
    reads_only = {tool["name"] for tool in vnc_agent.TOOLS
                  if tool["annotations"]["readOnlyHint"]}
    assert "read_clipboard" in reads_only and "set_clipboard" not in reads_only
    texts = {tool["name"]: tool["inputSchema"]["properties"].get("text")
             for tool in vnc_agent.TOOLS}
    assert texts["set_clipboard"]["maxLength"] == vnc.MAX_CLIPBOARD
    # a full clipboard, every character escaped, fits one request to the node
    assert len(json.dumps("\U0001f600" * vnc.MAX_CLIPBOARD)) < vnc_agent.MAX_REQUEST
    for tool in vnc_agent.TOOLS:
        assert tool["inputSchema"]["additionalProperties"] is False, tool["name"]
        assert tool["description"] and tool["annotations"], tool["name"]
    # The mention wording is one contract shared with app.js.
    assert '"@VNC A8AR"' in vnc_agent.TOOL_INSTRUCTIONS
    assert '"@VNC host:port password"' in vnc_agent.TOOL_INSTRUCTIONS
    policy = "Node VNC policy."
    config.set_system_prompts(
        config.get("system_prompt.custom"),
        config.get("system_prompt.remote_workspace"),
        config.get("system_prompt.browser"),
        config.get("system_prompt.terminal"), policy,
        config.get("system_prompt.spawn"))
    try:
        # the policy rides the system prompt alone; the server sends its own rules
        assert vnc_agent.instructions() == vnc_agent.TOOL_INSTRUCTIONS
        session = {"cwd": str(TEST_ROOT)}
        vnc_agent._server = object()
        descriptor = vnc_agent.turn_mcp(1, "contract")
        vnc_agent._server = None
        claude = ClaudeDriver().build_cmd(session, True, "hi", "pin",
                                          vnc_mcp=descriptor)
        servers = json.loads(claude[claude.index("--mcp-config") + 1])
        assert set(servers["mcpServers"]) == {"puppy_vnc"}, servers
        assert claude[claude.index("--append-system-prompt") + 1] == policy
        codex = CodexDriver().turn_context(session, True, "hi", "pin",
                                           vnc_mcp=descriptor)
        assert "<puppy_vnc_policy>" in codex["prompt"] and policy in codex["prompt"]
        opencode = OpenCodeDriver().turn_context(session, True, "hi", "pin",
                                                 vnc_mcp=descriptor)
        assert [item["name"] for item in opencode["mcp_servers"]] == ["puppy_vnc"]
    finally:
        config.set_system_prompts(
            config.get("system_prompt.custom"),
            config.get("system_prompt.remote_workspace"),
            config.get("system_prompt.browser"),
            config.get("system_prompt.terminal"),
            config.DEFAULT_VNC_SYSTEM_PROMPT,
            config.get("system_prompt.spawn"))
    print("  agent contract ok")


def check_config_shape() -> None:
    exported = config.export_data()
    assert exported["vnc"] == {"idle_timeout": 900}, exported["vnc"]
    assert config.normalize_import(exported) == exported
    outdated = config.export_data()
    outdated.pop("vnc")
    try:
        config.normalize_import(outdated)
    except ValueError as exc:
        assert "vnc" in str(exc), exc
    else:
        raise AssertionError("a config without the VNC section was accepted")
    assert exported["system_prompt"]["vnc"] == config.DEFAULT_VNC_SYSTEM_PROMPT
    outdated = config.export_data()
    outdated["system_prompt"].pop("vnc")
    try:
        config.normalize_import(outdated)
    except ValueError as exc:
        assert "vnc" in str(exc), exc
    else:
        raise AssertionError("a config without the VNC prompt was accepted")
    assert protocol.VNC_CAPABILITY in protocol.BASE_CAPABILITIES
    assert protocol.VNC_INSTANCES_CAPABILITY in \
        protocol.execution_capabilities(include_terminal=False)
    print("  config and capabilities ok")


def check_static_contract() -> None:
    """The console's half of the wire contract, checked against the sources."""
    app_js = (BASE / "puppy" / "static" / "app.js").read_text()
    app_css = (BASE / "puppy" / "static" / "app.css").read_text()
    index = (BASE / "puppy" / "static" / "index.html").read_text()
    assert 'data-act="new-vnc"' in index
    assert "class VncView" in app_js
    assert "function modalNewVnc" in app_js
    # The composer's half of the mention contract vnc_agent.TOOL_INSTRUCTIONS
    # describes: existing screens by ID, and the wizard that builds a target.
    # The same rows name a Remote Desktop screen "@RDP <ID>" (see rdp_test).
    assert "`@${kind} ${inst.id}`" in app_js
    assert "function modalVncShortcut" in app_js
    assert "function vncShortcutText" in app_js
    assert "handleVncActivity" in app_js and "vnc_activity" in app_js
    assert 'field("vnc", "Remote screen"' in app_js
    assert "ws/vnc/${encodeURIComponent(this.tab.vncId)}" in app_js
    assert "vnc/instances" in app_js
    # The two frame kinds the node sends, and nothing else to decode them with.
    assert "putImageData" in app_js and "drawImage" in app_js
    assert "vnc_instances" in app_js
    # The pane must reuse the browser's own surfaces rather than restate them.
    for shared in ("br-bar", "br-meta", "br-ident", "br-stats", "br-stage",
                   "br-screen", "br-type", "term-dead"):
        assert shared in app_js.split("class VncView")[1].split(
            "/* ================= SettingsView")[0], shared
    assert ".vnc-target,.pv-where{" in app_css
    assert ".tab .t-dot.vnc,.tab .t-dot.preview{" in app_css
    print("  console contract ok")


async def main() -> None:
    try:
        config.load()
        db.connect()
        check_config_shape()
        check_static_contract()
        check_des()
        check_validation()
        check_pixel_helpers()
        await check_handshakes()
        await check_encodings()
        await check_hostile_updates()
        await check_throughput()
        await check_viewer_frames()
        await check_large_viewer_refresh()
        await check_streaming_pause()
        await check_input()
        await check_lifecycle()
        await check_ended_session()
        await check_cancelled_dial()
        await check_http_surface()
        await check_http_surface(backend_app)
        check_agent_contract()
        await check_agent_screenshot()
        await check_agent_watch()
        await check_agent_moving_screen()
        await check_agent_batch_waits()
        await check_changed_pixels()
        await check_agent_attention()
        await check_agent_input()
        await check_clipboard()
        await check_agent_bridge(db.create_session(
            "vnc agent", "codex", str(TEST_ROOT), "", "", "#7aa2f7",
            "danger-full-access"))
        print("vnc tests passed")
    finally:
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        shutil.rmtree(TEST_ROOT, ignore_errors=True)


if __name__ == "__main__":
    asyncio.get_event_loop().run_until_complete(main())
