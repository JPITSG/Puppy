"""Node-owned VNC (RFB) client connections shared by console viewers.

Puppy dials the remote VNC server itself over an ordinary TCP socket and keeps
one decoded framebuffer per identified connection.  Viewers receive damage
rectangles as raw RGBA over their own WebSocket, so the browser paints with
``putImageData`` and never runs an image codec or a decompressor of its own.

The whole client is stdlib: ``asyncio`` for the socket, ``zlib`` for the ZRLE
and Zlib encodings, and a small DES for the legacy VNC challenge.  Nothing is
installed, spawned, or written to disk - a connection's password lives only in
this process, exactly like a terminal's shell.

Cost discipline, because a framebuffer is the one place where per-pixel Python
would be ruinous:

* Every decoder writes whole runs, rows or tiles through C-level ``bytes``
  operations.  Packed ZRLE palettes are expanded through a 256-entry table
  built by doubling, so a row costs one ``join`` over its packed bytes rather
  than one step per pixel.
* The wire is read through one buffered reader that pulls in 64 KiB chunks and
  serves synchronous slices, so a Hextile tile costs a handful of awaits.
* The pixel format is negotiated so a pixel is already RGBA in memory: the
  server sends little-endian 32-bit true colour shifted 0/8/16, and only the
  alpha byte is forced to opaque.
* Nobody watching means nobody paying: with no active viewer the update
  request loop stops, so an unwatched connection costs one idle socket.

A VNC connection is a view onto another machine, not local state, so it never
blocks an engine turn, a backup, or a node upgrade.  Losing it costs the user
a reconnect and nothing else.
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import re
import secrets
import string
import struct
import time
import zlib

from aiohttp import WSMsgType, web

from puppy import config, live_websockets, vnc_clipboard

log = logging.getLogger("puppy.vnc")

VNC_ID_ALPHABET = string.ascii_uppercase + string.digits
VNC_ID_RE = re.compile(r"^[A-Z0-9]{4}$")

DEFAULT_PORT = 5900
MAX_HOST = 255
MAX_LABEL = 120
# The RFB challenge uses at most the first eight characters; a longer string is
# accepted so a pasted password is not silently rejected before truncation.
MAX_PASSWORD = 256
MAX_TEXT = 4096
MAX_CLIPBOARD = 32768             # characters an agent puts there in one call
CONNECT_TIMEOUT = 15.0
HANDSHAKE_TIMEOUT = 20.0
# Cancellation survives a POST/DELETE crossing in flight, including a lost
# successful reply. These short-lived records never retain connection passwords.
CONNECT_REQUEST_TTL = 120.0
MAX_CONNECT_REQUESTS = 512
_CONNECT_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{16,80}$")
# A server that announces something outside this is either broken or hostile.
MAX_DIMENSION = 8192

READ_CHUNK = 1 << 16
# One full-screen refresh is split into bands so a fresh viewer paints
# progressively instead of waiting on a single multi-megabyte message.
FULL_BAND_BYTES = 1 << 20
# Beyond this the viewer is hopelessly behind: drop what is queued and settle
# it with one fresh full frame once its socket has drained.
MAX_VIEWER_BYTES = 8 << 20
MAX_TEXT_BACKLOG = 64
# Above this many damage rectangles the per-rectangle headers and Python-level
# bookkeeping cost more than re-cutting one bounding rectangle out of the
# framebuffer, so the update collapses into it.
MAX_UPDATE_RECTS = 48

# Frames to the viewer. Both headers are byte-addressed, never aligned, because
# the browser reads them with a DataView and the payload as a Uint8 view.
FRAME_PIXELS = 1
FRAME_COPY = 2
_FRAME_HEAD = struct.Struct("<BBHHHH")
_FRAME_COPY_TAIL = struct.Struct("<HH")

ENC_RAW = 0
ENC_COPYRECT = 1
ENC_RRE = 2
ENC_HEXTILE = 5
ENC_ZLIB = 6
ENC_ZRLE = 16
ENC_DESKTOP_SIZE = -223
ENC_LAST_RECT = -224
# Preference order as sent: ZRLE first because its zlib stream arrives as one
# sized blob and decodes entirely synchronously, Raw last because it is only
# the mandatory fallback.
CLIENT_ENCODINGS = (ENC_ZRLE, ENC_HEXTILE, ENC_ZLIB, ENC_RRE, ENC_COPYRECT,
                    ENC_RAW, ENC_DESKTOP_SIZE, ENC_LAST_RECT,
                    vnc_clipboard.ENC_EXTENDED_CLIPBOARD)

# The agent surface. An engine turn drives the same connection the console
# does, so its bounds live beside the viewer's rather than in the bridge.
AGENT_SYNC_TIMEOUT = 1.5          # a silent server means "nothing changed"
# After an agent's call the picture keeps coming as if a viewer watched, so
# between its calls the framebuffer stays the screen as it is (RDP's rule).
AGENT_ATTENTION = 120.0
AGENT_QUICK_SYNC = 0.25           # a picture asked for with no settling at all
AGENT_FIRST_FRAME = 10.0          # the very first picture of a screen
AGENT_IMAGE_DIMENSION = 1920      # a 1080p screen is answered at 1:1
AGENT_MIN_DIMENSION = 160
# Claude reads up to 2576 px, but once a conversation holds more than twenty
# images every side must fit 2000 px and the area 3.75 MP: a larger picture
# is shrunk on the way in, and the scale this tool states would then be wrong.
# These are the limits when nobody says; each engine's driver names its
# model's own (Driver.picture_limits), which the bridge passes along.
AGENT_MAX_DIMENSION = 2000
AGENT_IMAGE_PIXELS = 3750000
AGENT_IMAGE_BYTES = 6 << 20       # beyond this the picture is halved again
# What changed where, for waits that watch one region: the boxes of the last
# updates (their bounding box past AGENT_DAMAGE_BOXES of them), and how near
# the pointer a small change may be the server drawing the pointer.
AGENT_DAMAGE_LOG = 256
AGENT_DAMAGE_BOXES = 16
AGENT_POINTER_REACH = 64
# Changes are found in cells of this many pixels a side.
CHANGE_CELL = 16
# What was already moving before an action: changes seen both within the last
# MOVING_RECENT seconds and in the MOVING_BEFORE seconds before those, leaving
# out the MOVING_REACTION seconds after each input, which are its own doing.
MOVING_SLOT = 0.5
MOVING_RECENT = 2.0
MOVING_BEFORE = 2.5
MOVING_REACTION = 1.0
# A blinking text cursor: a spot no larger than this that turns back into
# exactly what it was, after a pause of this many seconds.
BLINK_SPOT = 64
BLINK_SPOTS = 32
BLINK_PAUSE = (0.2, 1.5)
AGENT_WAIT_MODES = ("stable", "change")
AGENT_MAX_CLICKS = 5
AGENT_MAX_STEPS = 64
AGENT_MAX_WHEEL = 50
AGENT_MAX_GESTURE_MS = 5000

SEC_NONE = 1
SEC_VNC_AUTH = 2

_HEXTILE_RAW = 1
_HEXTILE_BG = 2
_HEXTILE_FG = 4
_HEXTILE_SUBRECTS = 8
_HEXTILE_COLOURED = 16

_manager = None


class VncError(RuntimeError):
    pass


class _Closed(VncError):
    """The remote end went away mid-message."""


# --------------------------------------------------------------------------
# DES, for the RFB "VNC Authentication" challenge only.
# --------------------------------------------------------------------------
# RFB predates every modern handshake: the server sends 16 random bytes and the
# client returns them encrypted with the password as a DES key, each key byte
# bit-reversed.  There is no DES in the standard library and the whole exchange
# happens twice per connection, so this is written for clarity, not speed.

_DES_IP = (
    58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36, 28, 20, 12, 4,
    62, 54, 46, 38, 30, 22, 14, 6, 64, 56, 48, 40, 32, 24, 16, 8,
    57, 49, 41, 33, 25, 17, 9, 1, 59, 51, 43, 35, 27, 19, 11, 3,
    61, 53, 45, 37, 29, 21, 13, 5, 63, 55, 47, 39, 31, 23, 15, 7)
_DES_FP = (
    40, 8, 48, 16, 56, 24, 64, 32, 39, 7, 47, 15, 55, 23, 63, 31,
    38, 6, 46, 14, 54, 22, 62, 30, 37, 5, 45, 13, 53, 21, 61, 29,
    36, 4, 44, 12, 52, 20, 60, 28, 35, 3, 43, 11, 51, 19, 59, 27,
    34, 2, 42, 10, 50, 18, 58, 26, 33, 1, 41, 9, 49, 17, 57, 25)
_DES_E = (
    32, 1, 2, 3, 4, 5, 4, 5, 6, 7, 8, 9, 8, 9, 10, 11, 12, 13,
    12, 13, 14, 15, 16, 17, 16, 17, 18, 19, 20, 21, 20, 21, 22, 23, 24, 25,
    24, 25, 26, 27, 28, 29, 28, 29, 30, 31, 32, 1)
_DES_P = (
    16, 7, 20, 21, 29, 12, 28, 17, 1, 15, 23, 26, 5, 18, 31, 10,
    2, 8, 24, 14, 32, 27, 3, 9, 19, 13, 30, 6, 22, 11, 4, 25)
_DES_PC1 = (
    57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18,
    10, 2, 59, 51, 43, 35, 27, 19, 11, 3, 60, 52, 44, 36,
    63, 55, 47, 39, 31, 23, 15, 7, 62, 54, 46, 38, 30, 22,
    14, 6, 61, 53, 45, 37, 29, 21, 13, 5, 28, 20, 12, 4)
_DES_PC2 = (
    14, 17, 11, 24, 1, 5, 3, 28, 15, 6, 21, 10,
    23, 19, 12, 4, 26, 8, 16, 7, 27, 20, 13, 2,
    41, 52, 31, 37, 47, 55, 30, 40, 51, 45, 33, 48,
    44, 49, 39, 56, 34, 53, 46, 42, 50, 36, 29, 32)
_DES_SHIFTS = (1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1)
_DES_SBOXES = (
    (14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7,
     0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8,
     4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0,
     15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13),
    (15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10,
     3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5,
     0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15,
     13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9),
    (10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8,
     13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1,
     13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7,
     1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12),
    (7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15,
     13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9,
     10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4,
     3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14),
    (2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9,
     14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6,
     4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14,
     11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3),
    (12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11,
     10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8,
     9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6,
     4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13),
    (4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1,
     13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6,
     1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2,
     6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12),
    (13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7,
     1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2,
     7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8,
     2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11))


def _des_permute(block: int, table, width: int) -> int:
    out = 0
    for position in table:
        out = (out << 1) | ((block >> (width - position)) & 1)
    return out


def _des_subkeys(key: int) -> list:
    permuted = _des_permute(key, _DES_PC1, 64)
    left, right = permuted >> 28, permuted & 0x0FFFFFFF
    keys = []
    for shift in _DES_SHIFTS:
        left = ((left << shift) | (left >> (28 - shift))) & 0x0FFFFFFF
        right = ((right << shift) | (right >> (28 - shift))) & 0x0FFFFFFF
        keys.append(_des_permute((left << 28) | right, _DES_PC2, 56))
    return keys


def _des_encrypt_block(block: bytes, subkeys: list) -> bytes:
    state = _des_permute(int.from_bytes(block, "big"), _DES_IP, 64)
    left, right = state >> 32, state & 0xFFFFFFFF
    for subkey in subkeys:
        expanded = _des_permute(right, _DES_E, 32) ^ subkey
        mixed = 0
        for index in range(8):
            chunk = (expanded >> (42 - 6 * index)) & 0x3F
            row = ((chunk & 0x20) >> 4) | (chunk & 1)
            column = (chunk >> 1) & 0x0F
            mixed = (mixed << 4) | _DES_SBOXES[index][row * 16 + column]
        left, right = right, left ^ _des_permute(mixed, _DES_P, 32)
    return _des_permute((right << 32) | left, _DES_FP, 64).to_bytes(8, "big")


_BIT_REVERSED = bytes(int("{:08b}".format(value)[::-1], 2) for value in range(256))


def vnc_auth_response(password: str, challenge: bytes) -> bytes:
    """Encrypt the server's 16-byte challenge with the RFB DES key schedule."""
    raw = password.encode("latin-1", errors="replace")[:8].ljust(8, b"\x00")
    subkeys = _des_subkeys(int.from_bytes(raw.translate(_BIT_REVERSED), "big"))
    return b"".join(_des_encrypt_block(challenge[index:index + 8], subkeys)
                    for index in (0, 8))


# --------------------------------------------------------------------------
# Keyboard
# --------------------------------------------------------------------------

# X11 keysyms for the keys a browser reports by name rather than as text.
_KEYSYMS = {
    "Backspace": 0xFF08, "Tab": 0xFF09, "Enter": 0xFF0D, "Escape": 0xFF1B,
    "Insert": 0xFF63, "Delete": 0xFFFF, "Home": 0xFF50, "End": 0xFF57,
    "PageUp": 0xFF55, "PageDown": 0xFF56, "ArrowLeft": 0xFF51,
    "ArrowUp": 0xFF52, "ArrowRight": 0xFF53, "ArrowDown": 0xFF54,
    "Shift": 0xFFE1, "Control": 0xFFE3, "Alt": 0xFFE9, "Meta": 0xFFEB,
    "CapsLock": 0xFFE5, "NumLock": 0xFF7F, "ScrollLock": 0xFF14,
    "ContextMenu": 0xFF67, "PrintScreen": 0xFF61, "Pause": 0xFF13,
    "AltGraph": 0xFE03,
}
for _index in range(1, 13):
    _KEYSYMS["F{}".format(_index)] = 0xFFBD + _index
# The right-hand modifiers are distinguishable only through ``code``.
_KEYSYMS_BY_CODE = {
    "ShiftRight": 0xFFE2, "ControlRight": 0xFFE4, "AltRight": 0xFFEA,
    "MetaRight": 0xFFEC, "NumpadEnter": 0xFF8D,
}
KEY_CONTROL = 0xFFE3
KEY_ALT = 0xFFE9
KEY_DELETE = 0xFFFF


def keysym_for(key: str, code: str = "") -> int:
    """Map one browser key event onto an X11 keysym, or 0 for nothing to send."""
    key = str(key or "")
    code = str(code or "")
    if code in _KEYSYMS_BY_CODE:
        return _KEYSYMS_BY_CODE[code]
    if key in _KEYSYMS:
        return _KEYSYMS[key]
    if len(key) == 1:
        return char_keysym(key)
    return 0


def char_keysym(char: str) -> int:
    point = ord(char)
    # Latin-1 is its own keysym range; everything else uses the Unicode block.
    return point if point < 256 else 0x01000000 + point


# What an agent may name. Everything here resolves through the same keysym
# table the console's key events use; the aliases only spell the names a model
# writes down ("Esc", "Ctrl", "Super") for keys that already exist.
_AGENT_KEY_ALIASES = {
    "esc": "Escape", "return": "Enter", "del": "Delete", "ins": "Insert",
    "space": " ", "spacebar": " ", "ctrl": "Control", "control": "Control",
    "cmd": "Meta", "command": "Meta", "super": "Meta", "win": "Meta",
    "windows": "Meta", "option": "Alt", "menu": "ContextMenu",
    "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft",
    "right": "ArrowRight", "pgup": "PageUp", "pgdn": "PageDown",
    "pageup": "PageUp", "pagedown": "PageDown", "backspace": "Backspace",
    "tab": "Tab", "enter": "Enter", "escape": "Escape", "delete": "Delete",
    "insert": "Insert", "home": "Home", "end": "End", "alt": "Alt",
    "shift": "Shift", "meta": "Meta", "capslock": "CapsLock",
    "numlock": "NumLock", "scrolllock": "ScrollLock", "pause": "Pause",
    "printscreen": "PrintScreen", "print": "PrintScreen",
    "contextmenu": "ContextMenu", "altgraph": "AltGraph", "altgr": "AltGraph",
    # The punctuation keys by the names a shortcut is written with
    # ("Control+minus" zooms out), each the one character it types.
    "minus": "-", "hyphen": "-", "dash": "-", "plus": "+", "equal": "=",
    "equals": "=", "comma": ",", "period": ".", "dot": ".", "slash": "/",
    "backslash": "\\", "semicolon": ";", "colon": ":", "quote": "'",
    "apostrophe": "'", "doublequote": '"', "backquote": "`", "backtick": "`",
    "grave": "`", "tilde": "~", "bracketleft": "[", "leftbracket": "[",
    "bracketright": "]", "rightbracket": "]", "braceleft": "{",
    "braceright": "}", "less": "<", "greater": ">", "question": "?",
    "exclamation": "!", "at": "@", "hash": "#", "dollar": "$",
    "percent": "%", "caret": "^", "ampersand": "&", "asterisk": "*",
    "star": "*", "parenleft": "(", "parenright": ")", "underscore": "_",
    "pipe": "|",
}
# Keys only an agent names: the numeric keypad, which a browser tells apart
# by its code alone, so the console's table above never sees these names.
_AGENT_KEYSYMS = {"Numpad{}".format(_digit): 0xFFB0 + _digit
                  for _digit in range(10)}
_AGENT_KEYSYMS.update({
    "NumpadAdd": 0xFFAB, "NumpadSubtract": 0xFFAD, "NumpadMultiply": 0xFFAA,
    "NumpadDivide": 0xFFAF, "NumpadDecimal": 0xFFAE, "NumpadEnter": 0xFF8D,
})
_AGENT_MODIFIER_NAMES = {
    0xFFE1: "Shift", 0xFFE3: "Control", 0xFFE9: "Alt", 0xFFEB: "Meta",
    0xFE03: "AltGraph",
}
_AGENT_BUTTON_BITS = {"left": 1, "middle": 2, "right": 4}
_AGENT_WHEEL_BITS = {"up": 1 << 3, "down": 1 << 4, "left": 1 << 5,
                     "right": 1 << 6}


def agent_keysym(key) -> tuple:
    """Resolve one agent-named key to its keysym and canonical spelling."""
    name = str(key or "").strip() or (" " if key == " " else "")
    if not name:
        raise VncError("supply a key to press")
    canonical = _AGENT_KEY_ALIASES.get(name.lower(), name)
    if len(canonical) > 1:
        canonical = canonical[0].upper() + canonical[1:]
        for known in list(_KEYSYMS) + list(_AGENT_KEYSYMS):
            if known.lower() == canonical.lower():
                canonical = known
                break
    keysym = _AGENT_KEYSYMS.get(canonical) or keysym_for(canonical)
    if not keysym:
        raise VncError(
            "unknown key: {} (name one key - Enter, F5, a, minus, Numpad7 - and "
            "write a shortcut as Control+Alt+Delete or put Control, Alt, Shift "
            "or Meta in modifiers)".format(name[:40]))
    return keysym, "Space" if canonical == " " else canonical


def agent_shortcut(key, modifiers=None) -> tuple:
    """Split a shortcut written in one string, "Control+Alt+Delete", into
    the key and the modifiers held for it, after any listed separately."""
    name = str(key or "").strip()
    if len(name) < 2 or "+" not in name:
        return key, modifiers
    if modifiers is not None and not isinstance(modifiers, (list, tuple)):
        raise VncError("modifiers must be a list")
    parts = name[:-2].split("+") + ["+"] if name.endswith("++") else name.split("+")
    parts = [part.strip() for part in parts]
    if not all(parts):
        raise VncError("write a shortcut as modifiers and one key joined by +, "
                       "such as Control+Shift+Escape")
    return parts[-1], list(modifiers or []) + parts[:-1]


def _agent_modifiers(values) -> list:
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        raise VncError("modifiers must be a list")
    held = []
    for value in values:
        keysym, _name = agent_keysym(value)
        if keysym not in _AGENT_MODIFIER_NAMES:
            raise VncError(
                "{} is not a modifier; use Control, Shift, Alt or Meta".format(
                    str(value)[:40]))
        if keysym not in held:
            held.append(keysym)
    return held


def _agent_button(button) -> int:
    bit = _AGENT_BUTTON_BITS.get(str(button or "left").lower())
    if bit is None:
        raise VncError("button must be left, middle or right")
    return bit


def _agent_count(value, limit: int, label: str) -> int:
    if value is None:
        return 1
    try:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or \
                value != value or int(value) != value:
            raise ValueError
    except (ValueError, OverflowError):        # NaN, infinity, 2.5
        raise VncError("{} must be a whole number".format(label))
    if not 1 <= int(value) <= limit:
        raise VncError("{} must be between 1 and {}".format(label, limit))
    return int(value)


def _agent_region(region, screen_width: int, screen_height: int) -> tuple:
    """Clamp a requested rectangle onto the screen rather than refusing it."""
    if region is None:
        return 0, 0, screen_width, screen_height
    if not isinstance(region, dict):
        raise VncError("region must be an object")
    unknown = set(region) - {"x", "y", "width", "height"}
    if unknown:
        raise VncError("unknown region field: " + sorted(unknown)[0])
    values = {}
    for key in ("x", "y", "width", "height"):
        value = region.get(key)
        if value is None:
            values[key] = None
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or value != value or value in (float("inf"), float("-inf")):
            raise VncError("region.{} must be a whole number".format(key))
        values[key] = int(value)
    x = min(max(values["x"] or 0, 0), screen_width - 1)
    y = min(max(values["y"] or 0, 0), screen_height - 1)
    width = screen_width - x if values["width"] is None else values["width"]
    height = screen_height - y if values["height"] is None else values["height"]
    return (x, y, min(max(width, 1), screen_width - x),
            min(max(height, 1), screen_height - y))


def _clip_box(box: tuple, region: tuple):
    """The part of one rectangle inside another, or None."""
    left = max(box[0], region[0])
    top = max(box[1], region[1])
    right = min(box[0] + box[2], region[0] + region[2])
    bottom = min(box[1] + box[3], region[1] + region[3])
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def _union_box(first, second: tuple) -> tuple:
    if first is None:
        return second
    left = min(first[0], second[0])
    top = min(first[1], second[1])
    right = max(first[0] + first[2], second[0] + second[2])
    bottom = max(first[1] + first[3], second[1] + second[3])
    return left, top, right - left, bottom - top


def _runs(bits: int) -> list:
    """The runs of set bits as (first, past the last); one clear bit between
    two of them does not part them."""
    out = []
    index = 0
    while bits:
        skip = (bits & -bits).bit_length() - 1
        index += skip
        bits >>= skip
        length = (~bits & (bits + 1)).bit_length() - 1
        if out and index - out[-1][1] <= 1:
            out[-1] = (out[-1][0], index + length)
        else:
            out.append((index, index + length))
        index += length
        bits >>= length
    return out


def _spot_change(old: list, new: list):
    """Exactly where two small pictures differ, as (left, top, width, height)
    of their bytes and rows."""
    left = top = bottom = None
    right = 0
    for index, (before, after) in enumerate(zip(old, new)):
        apart = int.from_bytes(before, "little") ^ int.from_bytes(after, "little")
        if not apart:
            continue
        if top is None:
            top = index
        bottom = index
        first = ((apart & -apart).bit_length() - 1) // 32
        left = first if left is None else min(left, first)
        right = max(right, (apart.bit_length() - 1) // 32)
    if top is None:
        return None
    return left, top, right - left + 1, bottom - top + 1


def _cell_span(x: int, width: int, begin: int, end: int) -> tuple:
    """Where a rectangle's cells from ``begin`` to before ``end`` lie in it,
    as pixels from its left edge."""
    shift = x % CHANGE_CELL
    return max(0, begin * CHANGE_CELL - shift), min(width, end * CHANGE_CELL - shift)


def _cell_groups(x: int, width: int) -> list:
    """A rectangle's cells for comparing one row of it, eight to a group:
    (mask, first byte, past the last, its cells as (bit, first, past))."""
    cells = []
    for index in range((x + width - 1) // CHANGE_CELL - x // CHANGE_CELL + 1):
        left, right = _cell_span(x, width, index, index + 1)
        cells.append((1 << index, left * 4, right * 4))
    return [(sum(cell[0] for cell in cells[start:start + 8]), cells[start][1],
             cells[min(start + 7, len(cells) - 1)][2], cells[start:start + 8])
            for start in range(0, len(cells), 8)]


def _near_pointer(box: tuple, points) -> bool:
    """A change small and close enough to a pointer position to be the server
    drawing the pointer there - it composites it into the picture, since
    Puppy never asks for the cursor as a separate shape."""
    reach = AGENT_POINTER_REACH
    for x, y in points:
        if box[0] >= x - reach and box[1] >= y - reach and \
                box[0] + box[2] <= x + reach and box[1] + box[3] <= y + reach:
            return True
    return False


def _picture_step(width: int, height: int, limit: int,
                  pixels: int = AGENT_IMAGE_PIXELS, short: int = 0) -> int:
    """The whole factor that fits a region into the image limits: its
    longest side, its area and, where a model shrinks by it, its shortest
    side."""
    step = 1
    while -(-max(width, height) // step) > limit or \
            (-(-width // step)) * (-(-height // step)) > pixels or \
            (short and -(-min(width, height) // step) > short):
        step += 1
    return step


def _rgb_rows(frame, stride: int, x: int, y: int, width: int, height: int,
              step: int) -> list:
    """Strided RGB rows: whole pixels through a cast view, alpha dropped."""
    pixels = memoryview(frame).cast("B").cast("I")
    rows = []
    for row_y in range(y, y + height, step):
        base = row_y * stride
        row = bytearray(pixels[base + x:base + x + width:step].tobytes())
        del row[3::4]
        rows.append(bytes(row))
    return rows


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data +
            struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _png(rows: list, width: int, height: int) -> bytes:
    """A truecolour PNG from finished RGB rows - zlib is the whole encoder."""
    if not rows or width < 1 or height < 1:
        raise VncError("there is nothing to capture")
    raw = bytearray()
    for row in rows:
        raw += b"\x00"          # filter 0: this codec adds no prediction
        raw += row
    return (b"\x89PNG\r\n\x1a\n" +
            _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                            8, 2, 0, 0, 0)) +
            _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6)) +
            _png_chunk(b"IEND", b""))


# --------------------------------------------------------------------------
# Wire helpers
# --------------------------------------------------------------------------

def normalize_vnc_id(value) -> str:
    vnc_id = str(value or "").strip().upper()
    if not VNC_ID_RE.fullmatch(vnc_id):
        raise VncError("invalid VNC ID")
    return vnc_id


def normalize_host(value) -> str:
    host = str(value or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1].strip()
    if not host or len(host) > MAX_HOST:
        raise VncError("supply the server's host name or address")
    if any(char.isspace() for char in host) or "\x00" in host or "/" in host:
        raise VncError("invalid host")
    return host


def normalize_port(value, display: bool = True, default: int = DEFAULT_PORT) -> int:
    """Validate a port, optionally reading 0-99 as a VNC display number."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, bool):
        raise VncError("port must be a whole number")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise VncError("port must be a whole number")
        port = int(text)
    elif isinstance(value, int) or (isinstance(value, float) and
                                    value == int(value)):
        port = int(value)
    else:
        raise VncError("port must be a whole number")
    # Bare display numbers are how VNC is written down everywhere: :1 is 5901.
    if display and 0 <= port <= 99:
        port += DEFAULT_PORT
    if not 1 <= port <= 65535:
        raise VncError("port must be between 1 and 65535")
    return port


def parse_target(value, default: int = DEFAULT_PORT, display: bool = True) -> tuple:
    """Split ``host``, ``host:port``, ``host::port`` or ``[v6]:port``.

    ``display`` reads a port below 100 as a VNC display number; Remote Desktop
    has no such shorthand, so its targets pass False and their own default.
    """
    text = str(value or "").strip()
    if not text:
        raise VncError("supply the server's host name or address")
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise VncError("invalid host")
        return normalize_host(text[1:end]), normalize_port(
            text[end + 1:].lstrip(":") or None, display, default)
    if "::" in text:
        # host::5901 is the traditional "this is a real port, not a display"
        # spelling, so the display-number shorthand does not apply.
        host, _, port = text.partition("::")
        return normalize_host(host), normalize_port(port, False, default)
    if text.count(":") == 1:
        host, _, port = text.partition(":")
        return normalize_host(host), normalize_port(port, display, default)
    return normalize_host(text), default


def _bounded_text(value, limit: int, label: str) -> str:
    text = "" if value is None else str(value)
    if "\x00" in text or len(text) > limit:
        raise VncError("invalid {}".format(label))
    return text


class _Stream:
    """Buffered reader: bulk pulls from the socket, synchronous slices out.

    A Hextile tile or an RFB header is a handful of small fields.  Awaiting the
    transport for each one costs more than the decode itself, so callers ask
    ``need`` once for a field group they can size exactly, then read it without
    suspending.  Sizes are always exact: over-reading would block a decode that
    has already consumed the server's last byte for this update.
    """

    __slots__ = ("reader", "buf", "pos", "received_bytes")

    def __init__(self, reader):
        self.reader = reader
        self.buf = bytearray()
        self.pos = 0
        self.received_bytes = 0

    async def need(self, count: int) -> None:
        if len(self.buf) - self.pos >= count:
            return
        if self.pos:
            del self.buf[:self.pos]
            self.pos = 0
        while len(self.buf) < count:
            data = await self.reader.read(max(READ_CHUNK, count - len(self.buf)))
            if not data:
                raise _Closed("the VNC server closed the connection")
            self.received_bytes += len(data)
            self.buf += data

    async def read(self, count: int) -> bytes:
        await self.need(count)
        return self.take(count)

    def take(self, count: int) -> bytes:
        end = self.pos + count
        out = bytes(memoryview(self.buf)[self.pos:end])
        self.pos = end
        return out

    def u8(self) -> int:
        value = self.buf[self.pos]
        self.pos += 1
        return value

    def u16(self) -> int:
        value = self.buf[self.pos] << 8 | self.buf[self.pos + 1]
        self.pos += 2
        return value

    def u32(self) -> int:
        value = int.from_bytes(memoryview(self.buf)[self.pos:self.pos + 4], "big")
        self.pos += 4
        return value

    def s32(self) -> int:
        value = self.u32()
        return value - 0x100000000 if value >= 0x80000000 else value


def _expand_rgbx(raw: bytes, pixels: int) -> bytearray:
    """Force the pad byte of already-RGBX wire pixels to opaque."""
    out = bytearray(raw)
    out[3::4] = b"\xff" * pixels
    return out


def _expand_cpixels(raw, pixels: int) -> bytearray:
    """Widen three-byte ZRLE CPIXELs to RGBA in four C-level passes."""
    out = bytearray(b"\xff" * (pixels * 4))
    source = bytes(raw)
    out[0::4] = source[0::3]
    out[1::4] = source[1::3]
    out[2::4] = source[2::3]
    return out


def _packed_palette_table(palette: list, bits: int) -> list:
    """One entry per packed byte, built by doubling rather than per pixel.

    A packed-palette tile row is then ``join``ed straight out of this table:
    the only Python-level step left is one lookup per byte of the row.
    """
    table = [palette[index] if index < len(palette) else palette[0]
             for index in range(1 << bits)]
    width = bits
    while width < 8:
        # The outer value supplies the high bits, so index == (a << width) | b.
        table = [high + low for high in table for low in table]
        width *= 2
    return table


class _Viewer:
    """One WebSocket watcher with a single serialized sender task.

    Damage is a stream of deltas, so unlike a screencast it cannot be collapsed
    to "the newest frame".  A viewer that falls too far behind therefore has its
    backlog dropped outright and is settled with one fresh full frame once its
    socket drains, which bounds memory without ever painting a torn picture.
    """

    __slots__ = ("ws", "active", "queue", "queued_bytes", "texts", "wake",
                 "closed", "needs_full", "task", "settle", "full", "full_top",
                 "traffic_source", "traffic_sample")

    def __init__(self, ws, settle, traffic_source=None):
        self.ws = ws
        self.active = True
        self.queue = collections.deque()
        self.queued_bytes = 0
        self.texts = collections.deque()
        self.wake = asyncio.Event()
        self.closed = False
        self.needs_full = True
        self.settle = settle
        self.full = None
        self.full_top = 0
        self.traffic_source = traffic_source
        self.traffic_sample = None
        self.task = asyncio.ensure_future(self._run())

    def sample_traffic(self) -> None:
        # Count the server's encoded RFB bytes, not the much larger decoded
        # RGBA rectangles sent to a viewer. Sample even on a quiet screen.
        stream = self.traffic_source() if self.traffic_source else None
        if not self.active or stream is None:
            self.traffic_sample = None
            return
        now = time.monotonic()
        previous = self.traffic_sample
        if previous is not None and previous[0] is stream:
            elapsed = now - previous[2]
            if elapsed < 1:
                return
            self.send_json({"type": "throughput", "bytes_per_second":
                            (stream.received_bytes - previous[1]) / elapsed})
        self.traffic_sample = (stream, stream.received_bytes, now)

    def invalidate(self) -> None:
        self.queue.clear()
        self.queued_bytes = 0
        self.full = None
        self.needs_full = True
        self.wake.set()

    def send_json(self, payload: dict) -> None:
        if len(self.texts) < MAX_TEXT_BACKLOG:
            self.texts.append(json.dumps(payload))
        self.wake.set()

    def send_frame(self, data: bytes) -> None:
        if not self.active or self.closed:
            self.invalidate()
            return
        if self.needs_full:
            return
        if self.queued_bytes + len(data) > MAX_VIEWER_BYTES:
            self.invalidate()
            return
        self.queue.append(data)
        self.queued_bytes += len(data)
        self.wake.set()

    def idle(self) -> bool:
        return not self.queue and self.full is None

    async def _run(self) -> None:
        try:
            while not self.closed:
                if self.active and self.traffic_source:
                    try:
                        await asyncio.wait_for(self.wake.wait(), 1)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await self.wake.wait()
                self.wake.clear()
                while not self.closed:
                    self.sample_traffic()
                    while self.texts:
                        await self.ws.send_str(self.texts.popleft())
                    if not self.active:
                        break
                    if self.needs_full:
                        self.settle(self)
                    if self.full is not None:
                        width, height, pixels = self.full
                        stride = width * 4
                        top = self.full_top
                        rows = min(height - top, max(1, FULL_BAND_BYTES // stride))
                        frame = _FRAME_HEAD.pack(
                            FRAME_PIXELS, 0, 0, top, width, rows) + \
                            pixels[top * stride:(top + rows) * stride]
                        self.full_top += rows
                        if self.full_top == height:
                            self.full = None
                        # Do not retain the snapshot through a blocked send once
                        # a resize, pause or overflow has invalidated it.
                        del pixels
                    elif self.queue:
                        frame = self.queue.popleft()
                        self.queued_bytes -= len(frame)
                    else:
                        break
                    await self.ws.send_bytes(frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    def close(self) -> None:
        self.closed = True
        self.queue.clear()
        self.queued_bytes = 0
        self.full = None
        self.task.cancel()


class VncInstance:
    """One identified connection to one remote VNC server.

    ``kind`` and ``protocol`` name the wire for the catalog and for messages;
    the Remote Desktop client in ``puppy.rdp`` subclasses this and replaces
    only the wire, so everything above it is shared.
    """

    kind = "VNC"
    protocol = "vnc"
    handshake_timeout = HANDSHAKE_TIMEOUT

    def __init__(self, vnc_id: str, host: str, port: int, password: str = "",
                 view_only: bool = False, label: str = "",
                 origin: str = "user"):
        self.vnc_id = vnc_id
        self.host = host
        self.port = port
        self.password = password
        self.view_only = bool(view_only)
        self.label = label
        self.origin = origin
        self.created_at = time.time()
        # The session whose agent last chose this screen, so that chat's head
        # can point at it from any console. In memory, like the bindings.
        self.session_id = None

        self.viewers = {}
        self.closed = False
        self.connected = False
        self.name = ""
        self.width = 0
        self.height = 0
        self.frame = bytearray()
        self.error = ""

        self.reader = None
        self.writer = None
        self.stream = None
        self.task = None
        self.idle_task = None
        self.start_lock = asyncio.Lock()
        self.start_task = None
        self.inflate_zlib = None
        self.inflate_zrle = None
        self.update_pending = False
        self.buttons = 0
        self.pointer = (0, 0)
        self.wheel_x = 0.0
        self.wheel_y = 0.0
        self.pressed = set()
        # An agent has no viewer, so it drives the update loop by hand: the
        # sequence counts applied updates and the event wakes whoever waits
        # for the next one.
        self.frame_seq = 0
        self.frame_wake = asyncio.Event()
        # Until when an agent counts as watching, and whether the framebuffer
        # has caught up with the screen since updates last stopped coming.
        self.attention_until = 0.0
        self.caught_up = False
        # What each of the last updates painted and really changed, so a wait
        # can watch one region and ignore a clock on another monitor.
        self.damage_log = collections.deque()
        self._forget_changes()
        # When an agent last sent input: what follows is its doing.
        self.acted_at = 0.0
        # Per session: the picture its agent last received of this screen.
        self.agent_views = {}
        self.clipboard = self._open_clipboard()

    # ---- catalog ----

    def viewer_count(self) -> int:
        return len(self.viewers)

    def payload(self) -> dict:
        return {
            "id": self.vnc_id,
            "protocol": self.protocol,
            "host": self.host,
            "port": self.port,
            "label": self.label,
            "origin": self.origin,
            "session_id": self.session_id,
            "connected": self.connected,
            "view_only": self.view_only,
            "viewers": len(self.viewers),
            "width": self.width,
            "height": self.height,
            "name": self.name,
            "error": self.error,
            "created_at": self.created_at,
        }

    def status_payload(self) -> dict:
        return {"type": "status", **self.payload()}

    # ---- lifecycle ----

    def _cancel_idle(self) -> None:
        if self.idle_task is not None:
            self.idle_task.cancel()
            self.idle_task = None

    def _arm_idle(self) -> None:
        self._cancel_idle()
        seconds = config.get("vnc.idle_timeout")
        if not seconds or self.viewers or not self.connected:
            return

        async def later():
            try:
                await asyncio.sleep(seconds)
            except asyncio.CancelledError:
                return
            if not self.viewers:
                await self.disconnect(
                    "No viewers for {} seconds".format(seconds))

        self.idle_task = asyncio.ensure_future(later())

    async def ensure_started(self) -> None:
        """Dial the server, or return at once when the session is already up."""
        if self.closed:
            raise VncError("{} {} is closed".format(self.kind, self.vnc_id))
        async with self.start_lock:
            if self.closed:
                raise VncError("{} {} is closed".format(self.kind, self.vnc_id))
            if self.connected:
                return
            self.start_task = asyncio.current_task()
            try:
                await self._connect()
            except BaseException:
                await self._close_socket()
                raise
            finally:
                self.start_task = None
        _state_changed()

    async def _connect(self) -> None:
        """The dial owned by start_task, so closing also cancels a handshake."""
        self.error = ""
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            self.error = "Could not reach {}:{} within {:.0f}s".format(
                self.host, self.port, CONNECT_TIMEOUT)
            raise VncError(self.error)
        except OSError as exc:
            self.error = "Could not reach {}:{}: {}".format(
                self.host, self.port, exc.strerror or exc)
            raise VncError(self.error)
        self.stream = self._open_stream()
        try:
            await asyncio.wait_for(self._handshake(), self.handshake_timeout)
        except asyncio.TimeoutError:
            self.error = "The {} server did not complete its handshake".format(
                self.kind)
            raise VncError(self.error)
        except VncError as exc:
            self.error = str(exc)
            raise
        except (OSError, asyncio.IncompleteReadError) as exc:
            self.error = "{} handshake failed: {}".format(self.kind, exc)
            raise VncError(self.error)
        self.connected = True
        self.task = asyncio.ensure_future(self._run())
        log.info("%s %s connected to %s:%s (%sx%s, %s)", self.kind, self.vnc_id,
                 self.host, self.port, self.width, self.height,
                 self.name or "unnamed")

    def _open_stream(self):
        return _Stream(self.reader)

    def _open_clipboard(self):
        """The remote machine's clipboard, or None where the wire has none."""
        return vnc_clipboard.RemoteClipboard(self._send_message)

    def _send_message(self, message: bytes) -> None:
        if self.writer is not None:
            try:
                self.writer.write(message)
            except Exception:
                pass    # the reader finds a connection that is gone

    async def _handshake(self) -> None:
        stream = self.stream
        greeting = await stream.read(12)
        match = re.match(rb"^RFB (\d{3})\.(\d{3})\n$", greeting)
        if not match:
            raise VncError("{}:{} is not a VNC server".format(self.host, self.port))
        major, minor = int(match.group(1)), int(match.group(2))
        if major != 3 or minor < 3:
            raise VncError("unsupported RFB protocol {}.{}".format(major, minor))
        minor = 8 if minor >= 8 else (7 if minor >= 7 else 3)
        self.writer.write("RFB 003.{:03d}\n".format(minor).encode("ascii"))
        await self.writer.drain()

        if minor >= 7:
            count = (await stream.read(1))[0]
            if count == 0:
                raise VncError(await self._read_reason(stream) or
                               "the VNC server refused the connection")
            offered = set(await stream.read(count))
            chosen = self._choose_security(offered)
            self.writer.write(bytes((chosen,)))
            await self.writer.drain()
        else:
            await stream.need(4)
            chosen = stream.u32()
            if chosen == 0:
                raise VncError(await self._read_reason(stream) or
                               "the VNC server refused the connection")
            if chosen not in (SEC_NONE, SEC_VNC_AUTH):
                raise VncError(
                    "the VNC server requires an unsupported security type")
            if chosen == SEC_VNC_AUTH and not self.password:
                raise VncError("this VNC server requires a password")

        if chosen == SEC_VNC_AUTH:
            challenge = await stream.read(16)
            self.writer.write(vnc_auth_response(self.password, challenge))
            await self.writer.drain()
        # RFB 3.3 reports no result for the "None" type; every later version
        # always does, and only 3.8 explains a failure.
        if minor >= 7 or chosen == SEC_VNC_AUTH:
            await stream.need(4)
            result = stream.u32()
            if result != 0:
                reason = await self._read_reason(stream) if minor >= 8 else ""
                raise VncError(reason or (
                    "the VNC password was rejected" if chosen == SEC_VNC_AUTH
                    else "the VNC server refused the connection"))

        # ClientInit: always share the desktop, never disconnect other viewers.
        self.writer.write(b"\x01")
        await self.writer.drain()

        await stream.need(24)
        width, height = stream.u16(), stream.u16()
        stream.take(16)          # the server's own pixel format; we replace it
        name_length = stream.u32()
        if name_length > 4096:
            raise VncError("the VNC server sent an oversized desktop name")
        raw_name = await stream.read(name_length)
        self.name = raw_name.decode("utf-8", errors="replace").strip()[:120]
        self._resize(width, height)

        await self._send_pixel_format()
        await self._send_encodings()

    def _choose_security(self, offered: set) -> int:
        if self.password and SEC_VNC_AUTH in offered:
            return SEC_VNC_AUTH
        if SEC_NONE in offered:
            return SEC_NONE
        if SEC_VNC_AUTH in offered:
            raise VncError("this VNC server requires a password")
        raise VncError("the VNC server requires an unsupported security type")

    @staticmethod
    async def _read_reason(stream) -> str:
        try:
            await stream.need(4)
            length = stream.u32()
            if length > 4096:
                return ""
            return (await stream.read(length)).decode(
                "utf-8", errors="replace").strip()[:200]
        except Exception:
            return ""

    async def _send_pixel_format(self) -> None:
        # 32 bits, depth 24, little-endian, true colour, red/green/blue shifted
        # 0/8/16: in memory that is exactly R,G,B,pad - the browser's RGBA
        # order, so no channel ever has to be rearranged in Python.
        self.writer.write(struct.pack(
            ">BxxxBBBBHHHBBBxxx", 0, 32, 24, 0, 1, 255, 255, 255, 0, 8, 16))
        await self.writer.drain()

    async def _send_encodings(self) -> None:
        self.writer.write(struct.pack(">BxH", 2, len(CLIENT_ENCODINGS)) +
                          b"".join(struct.pack(">i", value)
                                   for value in CLIENT_ENCODINGS))
        await self.writer.drain()

    async def _drain(self) -> None:
        """Flush the tiny outbound stream without ever ending the session.

        Input arrives on each viewer's own task while the reader loop runs, so
        two coroutines can reach the transport at once. Every write is one
        complete RFB message, and a drain that overlaps another is not worth a
        disconnection.
        """
        writer = self.writer
        if writer is None:
            return
        try:
            await writer.drain()
        except Exception:
            pass

    def _resize(self, width: int, height: int) -> None:
        if not 1 <= width <= MAX_DIMENSION or not 1 <= height <= MAX_DIMENSION:
            raise VncError("the VNC server announced an unusable screen size")
        self.width = width
        self.height = height
        self.frame = bytearray(b"\xff" * (width * height * 4))
        self._forget_changes()
        for viewer in self.viewers.values():
            viewer.invalidate()

    async def _close_socket(self) -> None:
        writer, self.writer = self.writer, None
        self.reader = None
        self.stream = None
        self.inflate_zlib = None
        self.inflate_zrle = None
        self.update_pending = False
        if self.clipboard is not None:
            self.clipboard.reset()
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def disconnect(self, reason: str = "Disconnected") -> None:
        """Drop the remote session but keep the identity for a reconnect."""
        if not self.connected and self.writer is None:
            return
        self.connected = False
        self.error = reason
        self._cancel_idle()
        task, self.task = self.task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        await self._close_socket()
        self.buttons = 0
        self.pressed.clear()
        for viewer in self.viewers.values():
            # Discard cached damage before the terminal notice. The sender
            # must never settle an ended session with its last framebuffer.
            viewer.invalidate()
            viewer.texts.clear()  # the disconnect must not lose a full notice queue
            viewer.send_json({"type": "gone", "reason": reason})
        log.info("%s %s disconnected: %s", self.kind, self.vnc_id, reason)
        _state_changed()

    async def close(self, reason: str = "Closed") -> None:
        self.closed = True
        starting = self.start_task
        if starting is not None and starting is not asyncio.current_task():
            starting.cancel()
            await asyncio.gather(starting, return_exceptions=True)
        await self.disconnect(reason)
        for viewer in list(self.viewers.values()):
            viewer.close()
        self.viewers = {}

    # ---- viewers ----

    def _streaming(self) -> bool:
        return any(viewer.active for viewer in self.viewers.values())

    def _wanted(self) -> bool:
        """A visible viewer, or an agent's call within AGENT_ATTENTION."""
        return self._streaming() or time.monotonic() < self.attention_until

    def _attend(self) -> None:
        """An agent is at the screen: keep the picture coming, as for a viewer."""
        if not self._wanted():
            self.caught_up = False
        self.attention_until = time.monotonic() + AGENT_ATTENTION
        self._request_update()

    async def attach_viewer(self, ws) -> None:
        await self.ensure_started()
        self._cancel_idle()
        viewer = _Viewer(ws, self._settle, lambda: self.stream)
        self.viewers[ws] = viewer
        viewer.send_json(self.status_payload())
        self._settle(viewer)
        self._request_update(True)
        _state_changed()

    def detach_viewer(self, ws) -> None:
        viewer = self.viewers.pop(ws, None)
        if viewer is not None:
            viewer.close()
        if not self.viewers and self.connected:
            self._arm_idle()
        _state_changed()

    def set_viewer_active(self, ws, active: bool) -> None:
        viewer = self.viewers.get(ws)
        if viewer is None or viewer.active == bool(active):
            return
        viewer.active = bool(active)
        viewer.traffic_sample = None
        if not viewer.active:
            viewer.invalidate()
            return
        self._settle(viewer)
        # A pane that just became visible must not wait for the next remote
        # change: with nobody watching, the request loop was parked.
        self._request_update(True)

    def _settle(self, viewer) -> None:
        """Freeze a complete picture; the writer sends one band per drain.

        Full pictures can exceed the delta backlog limit. Queueing all their
        bands at once would discard the top of a large screen on every retry.
        Later deltas queue behind this snapshot, preserving CopyRect order.
        """
        if not self.connected or not viewer.active or not self.width or not self.frame:
            return
        viewer.needs_full = False
        viewer.queue.clear()
        viewer.queued_bytes = 0
        viewer.full = (self.width, self.height, bytes(self.frame))
        viewer.full_top = 0
        viewer.wake.set()

    def _publish(self, rects: list) -> None:
        for viewer in self.viewers.values():
            if not viewer.active:
                viewer.needs_full = True
                continue
            if viewer.needs_full:
                # Only once the socket has caught up, so a viewer that is too
                # slow for the deltas is not also flooded with full frames.
                if viewer.idle():
                    self._settle(viewer)
                continue
            for frame in rects:
                viewer.send_frame(frame)

    def _broadcast_json(self, payload: dict) -> None:
        for viewer in self.viewers.values():
            viewer.send_json(payload)

    # ---- update loop ----

    def _request_update(self, full: bool = False, force: bool = False) -> None:
        """Ask for the next frame, unless one is already in flight.

        ``force`` is the agent's path: its tools have no viewer, so the loop
        that normally sleeps while nobody watches has to be turned by hand.
        """
        if not self.connected or self.writer is None:
            return
        if self.update_pending and not full and not force:
            return
        if not full and not force and not self._wanted():
            return
        try:
            self.writer.write(struct.pack(
                ">BBHHHH", 3, 0 if full else 1, 0, 0, self.width, self.height))
        except Exception:
            return
        self.update_pending = True

    async def _run(self) -> None:
        reason = "Connection closed"
        try:
            self._request_update(True)
            await self._drain()
            while self.connected:
                await self.stream.need(1)
                kind = self.stream.u8()
                if kind == 0:
                    await self._read_framebuffer_update()
                elif kind == 1:
                    await self._skip_colour_map()
                elif kind == 2:
                    pass                          # Bell
                elif kind == 3:
                    await self._read_cut_text()
                else:
                    raise VncError(
                        "the VNC server sent an unknown message ({})".format(kind))
        except asyncio.CancelledError:
            raise
        except _Closed as exc:
            reason = str(exc)
        except VncError as exc:
            reason = str(exc)
        except (OSError, asyncio.IncompleteReadError) as exc:
            reason = "VNC connection lost: {}".format(exc)
        except Exception:
            log.exception("VNC %s failed", self.vnc_id)
            reason = "VNC connection failed"
        self.task = None
        try:
            await self.disconnect(reason)
        except Exception:
            pass

    async def _skip_colour_map(self) -> None:
        await self.stream.need(5)
        self.stream.take(1)
        self.stream.u16()
        count = self.stream.u16()
        await self.stream.read(count * 6)

    async def _read_cut_text(self) -> None:
        """The server's clipboard; a negative length marks the extended form,
        which only a client that asked for it receives."""
        await self.stream.need(7)
        self.stream.take(3)
        length = self.stream.s32()
        extended = length < 0
        length = abs(length)
        if length <= vnc_clipboard.MAX_BYTES:
            raw = await self.stream.read(length)
            if extended:
                self.clipboard.extended(raw)
            else:
                self.clipboard.plain(raw)
            return
        while length:
            step = min(length, READ_CHUNK)
            await self.stream.read(step)
            length -= step
        self.clipboard.too_long()

    async def _read_framebuffer_update(self) -> None:
        stream = self.stream
        await stream.need(3)
        stream.take(1)
        count = stream.u16()
        rects = []
        boxes = []
        pixels = 0
        index = 0
        resized = False
        while index < count:
            index += 1
            await stream.need(12)
            x, y, width, height = stream.u16(), stream.u16(), stream.u16(), stream.u16()
            encoding = stream.s32()
            if encoding == ENC_LAST_RECT:
                break
            if encoding == ENC_DESKTOP_SIZE:
                self._resize(width, height)
                self._broadcast_json({"type": "size", "width": width,
                                      "height": height})
                rects = []
                boxes = [(0, 0, width, height)]
                self._changed_all()
                pixels = 0
                resized = True
                continue
            if x + width > self.width or y + height > self.height:
                raise VncError("the VNC server sent a rectangle off screen")
            if not width or not height:
                continue
            if encoding == ENC_COPYRECT:
                await stream.need(4)
                source_x, source_y = stream.u16(), stream.u16()
                if source_x + width > self.width or source_y + height > self.height:
                    raise VncError("the VNC server sent a copy from off screen")
                boxes.append((x, y, width, height))
                if self._copy_rect(x, y, width, height, source_x, source_y) \
                        and self._streaming():
                    rects.append(
                        _FRAME_HEAD.pack(FRAME_COPY, 0, x, y, width, height) +
                        _FRAME_COPY_TAIL.pack(source_x, source_y))
                continue
            buf = await self._decode(encoding, width, height)
            boxes.append((x, y, width, height))
            changed = self._apply(buf, x, y, width, height)
            if changed is None or not self._streaming():
                continue
            pixels += changed[2] * changed[3]
            rects.append(self._pixel_frame(buf, (x, y, width, height), changed))
        self.update_pending = False
        if boxes:
            self._note_update(boxes)
            # Even with nothing to send: a viewer that fell behind is settled
            # with a full picture here, and one not looking is marked for it.
            # Many small rectangles cost more in headers and per-frame work
            # than one clean cut out of the freshly updated framebuffer.
            if len(rects) > MAX_UPDATE_RECTS and pixels:
                rects = [self._bounding_frame(rects)]
            self._publish(rects)
        self._request_update(resized)
        await self._drain()

    def _pixel_frame(self, buf, box: tuple, changed: tuple) -> bytes:
        """A viewer's frame for one painted rectangle: only its changed part."""
        pixels = bytes(buf) if changed == box else self._extract(*changed)
        return _FRAME_HEAD.pack(FRAME_PIXELS, 0, *changed) + pixels

    def _bounding_frame(self, rects: list) -> bytes:
        left = top = 1 << 20
        right = bottom = 0
        for frame in rects:
            _, _, x, y, width, height = _FRAME_HEAD.unpack_from(frame)
            left = min(left, x)
            top = min(top, y)
            right = max(right, x + width)
            bottom = max(bottom, y + height)
        width, height = right - left, bottom - top
        return _FRAME_HEAD.pack(FRAME_PIXELS, 0, left, top, width, height) + \
            bytes(self._extract(left, top, width, height))

    # ---- what really changed ----
    # A server sends the areas it believes changed, and some send whole
    # windows again and again as they were. So every painted rectangle is
    # compared with the framebuffer first: a wait counts changed pixels, not
    # traffic, and viewers are sent only what differs.

    def _forget_changes(self) -> None:
        """Start afresh: another screen size means another grid of cells."""
        self.changes = []           # (box, a blinking cursor) of this update
        self.changed_cells = 0      # its cells, blinking cursors left out
        # One spare column keeps a neighbouring cell from wrapping to the
        # next row; whole bytes a row let a box's mask be built by repetition.
        self.cell_columns = (self.width // CHANGE_CELL + 9) // 8 * 8
        self.motion = collections.deque()       # [slot of time, cells]
        self.spots = collections.OrderedDict()  # box: (when, what it was)
        self.damage_log.clear()
        self.damage_lost = self.frame_seq       # the log is complete after it

    def _changed_all(self) -> None:
        whole = (0, 0, self.width, self.height)
        self.changes = [(whole, False)]
        self.changed_cells = self._cells(whole)

    def _cells(self, box: tuple) -> int:
        """The cells a box touches, as a mask with one bit a cell."""
        x, y, width, height = box
        first = x // CHANGE_CELL
        row = ((1 << ((x + width - 1) // CHANGE_CELL - first + 1)) - 1) << first
        top = y // CHANGE_CELL
        count = (y + height - 1) // CHANGE_CELL - top + 1
        return int.from_bytes(row.to_bytes(self.cell_columns // 8, "little") * count,
                              "little") << (top * self.cell_columns)

    def _note_update(self, boxes: list) -> None:
        """Count one applied update, remember what it painted and what that
        changed, and wake whoever waits for the screen."""
        def few(found):
            if len(found) <= AGENT_DAMAGE_BOXES:
                return tuple(found)
            union = None
            for box in found:
                union = _union_box(union, box)
            return (union,)

        now = time.monotonic()
        changes, self.changes = self.changes, []
        cells, self.changed_cells = self.changed_cells, 0
        self.frame_seq += 1
        self.caught_up = True
        if len(self.damage_log) >= AGENT_DAMAGE_LOG:
            self.damage_lost = self.damage_log.popleft()[0]
        self.damage_log.append((
            self.frame_seq, now, few(boxes),
            few([box for box, blink in changes if not blink]),
            few([box for box, blink in changes if blink]), cells))
        if cells and now - self.acted_at >= MOVING_REACTION:
            slot = int(now / MOVING_SLOT)
            if self.motion and self.motion[-1][0] == slot:
                self.motion[-1][1] |= cells
            else:
                self.motion.append([slot, cells])
                oldest = slot - int((MOVING_RECENT + MOVING_BEFORE) / MOVING_SLOT)
                while self.motion[0][0] < oldest:
                    self.motion.popleft()
        self.frame_wake.set()
        self.frame_wake.clear()

    def moving(self) -> tuple:
        """What moves on this screen by itself, as (cell columns, mask): the
        cells, and those beside them, that changed both lately and before."""
        turn = int(time.monotonic() / MOVING_SLOT) - int(MOVING_RECENT / MOVING_SLOT)
        oldest = turn - int(MOVING_BEFORE / MOVING_SLOT)
        recent = before = 0
        for slot, cells in self.motion:
            if slot > turn:
                recent |= cells
            elif slot >= oldest:
                before |= cells
        both = recent & before
        columns = self.cell_columns
        both |= both << 1 | both >> 1
        return columns, both | both << columns | both >> columns

    def _apply(self, buf, x: int, y: int, width: int, height: int):
        """Paint one rectangle, note what it changed, and answer the box
        around that, or None when every pixel was already there."""
        stride = self.width * 4
        row = width * 4
        frame = self.frame
        base = y * stride + x * 4
        first = x // CHANGE_CELL
        groups = None
        full = (1 << ((x + width - 1) // CHANGE_CELL - first + 1)) - 1
        bands = []
        top = 0
        while top < height:
            bottom = min(height, top + CHANGE_CELL - (y + top) % CHANGE_CELL)
            bits = 0
            low = high = 0
            for index in range(top, bottom):
                start = base + index * stride
                old = frame[start:start + row]
                new = buf[index * row:index * row + row]
                if old == new:
                    continue
                if not bits:
                    low = index
                high = index
                if bits == full:
                    continue
                if groups is None:
                    groups = _cell_groups(x, width)
                for mask, left, right, cells in groups:
                    if mask & ~bits and old[left:right] != new[left:right]:
                        for bit, left, right in cells:
                            if not bits & bit and old[left:right] != new[left:right]:
                                bits |= bit
            if bits:
                bands.append((top, bottom, bits, low, high))
            top = bottom
        if not bands:
            return None
        self._note_changes(buf, x, y, width, bands)
        columns = 0
        for top, bottom, bits, _low, _high in bands:
            columns |= bits
            for index in range(top, bottom):
                start = base + index * stride
                frame[start:start + row] = buf[index * row:index * row + row]
        left, right = _cell_span(x, width, (columns & -columns).bit_length() - 1,
                                 columns.bit_length())
        return (x + left, y + bands[0][3], right - left,
                bands[-1][4] - bands[0][3] + 1)

    def _note_changes(self, buf, x: int, y: int, width: int, bands: list) -> None:
        """Turn a rectangle's changed cells into boxes, before it is painted."""
        first = x // CHANGE_CELL
        columns = self.cell_columns
        cells = 0
        for top, _bottom, bits, _low, _high in bands:
            cells |= bits << (first + (y + top) // CHANGE_CELL * columns)
        found = []
        start = 0
        for index in range(1, len(bands) + 1):
            if index < len(bands) and bands[index][0] == bands[index - 1][1]:
                continue
            # bands that touch, parted where columns stayed as they were
            group, start = bands[start:index], index
            across = 0
            for band in group:
                across |= band[2]
            for begin, end in _runs(across):
                mask = ((1 << (end - begin)) - 1) << begin
                mine = [band for band in group if band[2] & mask]
                left, right = _cell_span(x, width, begin, end)
                found.append((left, mine[0][3], right - left,
                              mine[-1][4] - mine[0][3] + 1))
        if len(found) > AGENT_DAMAGE_BOXES:
            union = None
            for box in found:
                union = _union_box(union, box)
            found = [union]
        for left, top, across, down in found:
            blink = False
            if across <= BLINK_SPOT and down <= BLINK_SPOT:
                (left, top, across, down), blink = self._note_spot(
                    buf, x, y, width, (left, top, across, down))
            box = (x + left, y + top, across, down)
            if blink:
                cells &= ~self._cells(box)
            self.changes.append((box, blink))
        self.changed_cells |= cells

    def _note_spot(self, buf, x: int, y: int, width: int, spot: tuple) -> tuple:
        """The exact box of a small change, and whether it is a text cursor
        blinking: the spot turning back into just what it was a moment ago."""
        left, top, across, down = spot
        stride = self.width * 4
        old = []
        new = []
        for index in range(top, top + down):
            start = (y + index) * stride + (x + left) * 4
            old.append(bytes(self.frame[start:start + across * 4]))
            start = (index * width + left) * 4
            new.append(bytes(buf[start:start + across * 4]))
        exact = _spot_change(old, new)
        if exact is None:
            return spot, False
        inner, skip, across, down = exact
        cut = slice(inner * 4, (inner + across) * 4)
        was = b"".join(line[cut] for line in old[skip:skip + down])
        now_is = b"".join(line[cut] for line in new[skip:skip + down])
        spot = (left + inner, top + skip, across, down)
        key = (x + spot[0], y + spot[1], across, down)
        now = time.monotonic()
        before = self.spots.pop(key, None)
        self.spots[key] = (now, was)
        if len(self.spots) > BLINK_SPOTS:
            self.spots.popitem(last=False)
        return spot, before is not None and before[1] == now_is and \
            BLINK_PAUSE[0] <= now - before[0] <= BLINK_PAUSE[1]

    # ---- framebuffer ----

    def _extract(self, x: int, y: int, width: int, height: int) -> bytes:
        stride = self.width * 4
        row = width * 4
        view = memoryview(self.frame)
        if row == stride:
            return bytes(view[y * stride:(y + height) * stride])
        out = bytearray(row * height)
        source = y * stride + x * 4
        destination = 0
        for _ in range(height):
            out[destination:destination + row] = view[source:source + row]
            destination += row
            source += stride
        return bytes(out)

    def _copy_rect(self, x: int, y: int, width: int, height: int,
                   source_x: int, source_y: int):
        # Reading the whole source first keeps overlapping copies correct
        # without caring which way the rectangle moved.
        return self._apply(self._extract(source_x, source_y, width, height),
                           x, y, width, height)

    # ---- decoders ----

    async def _decode(self, encoding: int, width: int, height: int):
        if encoding == ENC_RAW:
            return _expand_rgbx(await self.stream.read(width * height * 4),
                                width * height)
        if encoding == ENC_RRE:
            return await self._decode_rre(width, height)
        if encoding == ENC_HEXTILE:
            return await self._decode_hextile(width, height)
        if encoding == ENC_ZLIB:
            await self.stream.need(4)
            length = self.stream.u32()
            raw = self._inflate("zlib", await self.stream.read(length),
                                width * height * 4)
            return _expand_rgbx(raw, width * height)
        if encoding == ENC_ZRLE:
            await self.stream.need(4)
            length = self.stream.u32()
            return self._decode_zrle(self._inflate(
                "zrle", await self.stream.read(length)), width, height)
        raise VncError("the VNC server used encoding {} we did not "
                       "request".format(encoding))

    def _inflate(self, which: str, data: bytes, expect: int = 0) -> bytes:
        # Zlib and ZRLE own separate streams that each span the whole session:
        # that shared history is what makes them cheap, so neither is ever
        # reset mid-connection and the two must never be mixed.
        attribute = "inflate_" + which
        stream = getattr(self, attribute)
        if stream is None:
            stream = zlib.decompressobj()
            setattr(self, attribute, stream)
        out = stream.decompress(data)
        if expect and len(out) != expect:
            raise VncError("the VNC server sent a short compressed rectangle")
        return out

    async def _decode_rre(self, width: int, height: int) -> bytearray:
        stream = self.stream
        await stream.need(8)
        count = stream.u32()
        background = stream.take(4)[:3] + b"\xff"
        out = bytearray(background * (width * height))
        if count > width * height + 1024:
            raise VncError("the VNC server sent an implausible RRE rectangle")
        await stream.need(count * 12)
        row = width * 4
        for _ in range(count):
            colour = stream.take(4)[:3] + b"\xff"
            x, y = stream.u16(), stream.u16()
            sub_width, sub_height = stream.u16(), stream.u16()
            if x + sub_width > width or y + sub_height > height:
                raise VncError("the VNC server sent an RRE subrectangle off "
                               "its rectangle")
            line = colour * sub_width
            start = y * row + x * 4
            for _ in range(sub_height):
                out[start:start + sub_width * 4] = line
                start += row
        return out

    async def _decode_hextile(self, width: int, height: int) -> bytearray:
        stream = self.stream
        out = bytearray(width * height * 4)
        row = width * 4
        background = b"\x00\x00\x00\xff"
        foreground = b"\xff\xff\xff\xff"
        for tile_y in range(0, height, 16):
            tile_height = min(16, height - tile_y)
            for tile_x in range(0, width, 16):
                tile_width = min(16, width - tile_x)
                await stream.need(1)
                mode = stream.u8()
                base = tile_y * row + tile_x * 4
                if mode & _HEXTILE_RAW:
                    pixels = tile_width * tile_height
                    tile = _expand_rgbx(await stream.read(pixels * 4), pixels)
                    line = tile_width * 4
                    source = 0
                    for offset in range(tile_height):
                        start = base + offset * row
                        out[start:start + line] = tile[source:source + line]
                        source += line
                    continue
                extra = (4 if mode & _HEXTILE_BG else 0) + \
                    (4 if mode & _HEXTILE_FG else 0) + \
                    (1 if mode & _HEXTILE_SUBRECTS else 0)
                if extra:
                    await stream.need(extra)
                if mode & _HEXTILE_BG:
                    background = stream.take(4)[:3] + b"\xff"
                if mode & _HEXTILE_FG:
                    foreground = stream.take(4)[:3] + b"\xff"
                line = background * tile_width
                for offset in range(tile_height):
                    start = base + offset * row
                    out[start:start + tile_width * 4] = line
                if not mode & _HEXTILE_SUBRECTS:
                    continue
                count = stream.u8()
                coloured = bool(mode & _HEXTILE_COLOURED)
                await stream.need(count * (6 if coloured else 2))
                for _ in range(count):
                    colour = stream.take(4)[:3] + b"\xff" if coloured \
                        else foreground
                    position = stream.u8()
                    extent = stream.u8()
                    sub_x, sub_y = position >> 4, position & 15
                    sub_width, sub_height = (extent >> 4) + 1, (extent & 15) + 1
                    if sub_x + sub_width > tile_width or \
                            sub_y + sub_height > tile_height:
                        raise VncError("the VNC server sent a Hextile "
                                       "subrectangle outside its tile")
                    fill = colour * sub_width
                    start = base + (sub_y * row) + sub_x * 4
                    for _ in range(sub_height):
                        out[start:start + sub_width * 4] = fill
                        start += row
        return out

    def _decode_zrle(self, data: bytes, width: int, height: int) -> bytearray:
        out = bytearray(width * height * 4)
        row = width * 4
        position = 0
        size = len(data)

        def take(count: int) -> bytes:
            nonlocal position
            end = position + count
            if end > size:
                raise VncError("the VNC server sent a short ZRLE rectangle")
            chunk = data[position:end]
            position = end
            return chunk

        for tile_y in range(0, height, 64):
            tile_height = min(64, height - tile_y)
            for tile_x in range(0, width, 64):
                tile_width = min(64, width - tile_x)
                pixels = tile_width * tile_height
                base = tile_y * row + tile_x * 4
                line = tile_width * 4
                mode = take(1)[0]
                if mode == 0:
                    tile = _expand_cpixels(take(pixels * 3), pixels)
                    wide = line
                elif mode == 1:
                    tile = (take(3) + b"\xff") * tile_width
                    wide = 0                 # every row is the first one
                elif mode < 17:
                    palette = self._zrle_palette(take(mode * 3), mode)
                    bits = 1 if mode == 2 else (2 if mode <= 4 else 4)
                    per_row = (tile_width * bits + 7) // 8
                    table = _packed_palette_table(palette, bits)
                    # The whole tile in one pass; a row padded to a whole
                    # byte unpacks wider than the tile and is cut below.
                    tile = b"".join(map(table.__getitem__,
                                        take(per_row * tile_height)))
                    wide = per_row * (8 // bits) * 4
                elif mode == 128 or mode > 129:
                    palette = None if mode == 128 else self._zrle_palette(
                        take((mode - 128) * 3), mode - 128)
                    tile, position = self._zrle_runs(data, position, pixels, palette)
                    wide = line
                else:
                    raise VncError(
                        "the VNC server sent an invalid ZRLE tile ({})".format(mode))
                source = 0
                for start in range(base, base + tile_height * row, row):
                    out[start:start + line] = tile[source:source + line]
                    source += wide
        return out

    @staticmethod
    def _zrle_palette(raw: bytes, count: int) -> list:
        return [raw[index * 3:index * 3 + 3] + b"\xff" for index in range(count)]

    @staticmethod
    def _zrle_runs(data: bytes, position: int, pixels: int, palette) -> tuple:
        """Plain or palette RLE: one C-level fill per run, never per pixel.
        Answers the pixels and where the next tile begins."""
        out = []
        remaining = pixels
        count = 0 if palette is None else len(palette)
        try:
            while remaining > 0:
                if palette is None:
                    colour = data[position:position + 3] + b"\xff"
                    position += 3
                    long = True
                else:
                    index = data[position]
                    position += 1
                    long = index >= 0x80
                    index &= 0x7F
                    if index >= count:
                        raise VncError("the VNC server sent a ZRLE palette index "
                                       "out of range")
                    colour = palette[index]
                if not long:
                    out.append(colour)
                    remaining -= 1
                    continue
                length = 1
                while True:
                    step = data[position]
                    position += 1
                    length += step
                    if step != 255:
                        break
                if length > remaining:
                    raise VncError("the VNC server sent an overlong ZRLE run")
                out.append(colour * length)
                remaining -= length
        except IndexError:
            raise VncError("the VNC server sent a short ZRLE rectangle")
        return b"".join(out), position

    # ---- input ----

    def _writable(self) -> bool:
        return self.connected and self.writer is not None and not self.view_only

    def _fb_point(self, data: dict) -> tuple:
        try:
            nx = float(data.get("nx"))
            ny = float(data.get("ny"))
        except (TypeError, ValueError):
            return self.pointer
        if nx != nx or ny != ny:                  # NaN
            return self.pointer
        x = int(min(1.0, max(0.0, nx)) * max(0, self.width - 1) + 0.5)
        y = int(min(1.0, max(0.0, ny)) * max(0, self.height - 1) + 0.5)
        return x, y

    def _pointer(self, x: int, y: int, mask: int) -> None:
        self.pointer = (x, y)
        self.buttons = mask & 0xFF
        self.writer.write(struct.pack(">BBHH", 5, self.buttons, x, y))

    def _key(self, keysym: int, down: bool) -> None:
        if keysym:
            self.writer.write(struct.pack(">BBxxI", 4, 1 if down else 0, keysym))

    def _tap(self, keysym: int) -> None:
        self._key(keysym, True)
        self._key(keysym, False)

    async def handle_client(self, data: dict, viewer_ws=None) -> None:
        kind = data.get("type")
        if kind == "viewer_active":
            if type(data.get("active")) is bool:
                self.set_viewer_active(viewer_ws, data["active"])
            return
        if kind == "refresh":
            self._request_update(True)
        elif kind == "pointer":
            if not self._writable():
                return
            try:
                mask = int(data.get("mask") or 0)
            except (TypeError, ValueError):
                mask = 0
            x, y = self._fb_point(data)
            self._pointer(x, y, mask)
        elif kind == "wheel":
            if not self._writable():
                return
            self._wheel(data)
        elif kind == "key":
            if not self._writable():
                return
            down = data.get("kind") == "down"
            keysym = keysym_for(data.get("key"), data.get("code"))
            if not keysym:
                return
            # Track what is held so a lost focus or a dropped socket cannot
            # strand a modifier down on the remote machine.
            if down:
                self.pressed.add(keysym)
            else:
                self.pressed.discard(keysym)
            self._key(keysym, down)
        elif kind == "text":
            if not self._writable():
                return
            text = _bounded_text(data.get("text"), MAX_TEXT, "text")
            for char in text.replace("\r\n", "\n"):
                if char in "\r\n":
                    self._tap(_KEYSYMS["Enter"])
                elif char == "\t":
                    self._tap(_KEYSYMS["Tab"])
                else:
                    self._tap(char_keysym(char))
        elif kind == "cad":
            if not self._writable():
                return
            for keysym in (KEY_CONTROL, KEY_ALT, KEY_DELETE):
                self._key(keysym, True)
            for keysym in (KEY_DELETE, KEY_ALT, KEY_CONTROL):
                self._key(keysym, False)
        elif kind == "release_keys":
            self._release_keys()
        else:
            return
        await self._drain()

    def _wheel(self, data: dict) -> None:
        """Turn scroll deltas into the button 4-7 taps RFB uses for a wheel."""
        try:
            dx = float(data.get("dx") or 0.0)
            dy = float(data.get("dy") or 0.0)
        except (TypeError, ValueError):
            return
        if dx != dx or dy != dy:
            return
        x, y = self._fb_point(data)
        self.pointer = (x, y)
        self.wheel_x += max(-4096.0, min(4096.0, dx))
        self.wheel_y += max(-4096.0, min(4096.0, dy))
        steps = []
        while self.wheel_y <= -_WHEEL_STEP:
            self.wheel_y += _WHEEL_STEP
            steps.append(1 << 3)                  # button 4, wheel up
        while self.wheel_y >= _WHEEL_STEP:
            self.wheel_y -= _WHEEL_STEP
            steps.append(1 << 4)                  # button 5, wheel down
        while self.wheel_x <= -_WHEEL_STEP:
            self.wheel_x += _WHEEL_STEP
            steps.append(1 << 5)
        while self.wheel_x >= _WHEEL_STEP:
            self.wheel_x -= _WHEEL_STEP
            steps.append(1 << 6)
        for bit in steps[:_MAX_WHEEL_STEPS]:
            self.writer.write(struct.pack(">BBHH", 5, self.buttons | bit, x, y))
            self.writer.write(struct.pack(">BBHH", 5, self.buttons, x, y))

    def _release_keys(self) -> None:
        if not self._writable() or not self.pressed:
            return
        for keysym in sorted(self.pressed):
            self._key(keysym, False)
        self.pressed.clear()

    # ---- agent surface ----
    # An engine turn has no viewer: it asks for one picture, acts, and asks
    # again. So every tool below turns the same update loop the console's
    # sockets turn, and never introduces a second way to reach the server.

    def touch(self) -> None:
        """Agent attention counts: restart the unattended timer, and keep the
        picture coming for AGENT_ATTENTION."""
        if self.connected and not self.viewers:
            self._arm_idle()
        self._attend()

    async def sync(self, timeout: float = AGENT_SYNC_TIMEOUT,
                   full: bool = False) -> bool:
        """Request the next update by hand and wait for it to be applied.

        Nothing arriving is an answer too: an incremental request the server
        does not answer means the framebuffer already holds the current
        screen, so a timeout here is success, not a failure.
        """
        return await self._await_update(timeout, full)

    async def _await_update(self, timeout: float, full: bool = False,
                            ask: bool = True) -> bool:
        """Wait for the next update, asking for it unless a request that is
        already out will bring it."""
        if not self.connected or self.writer is None:
            raise VncError("{} {} is not connected".format(self.kind, self.vnc_id))
        seq = self.frame_seq
        if ask or not self.update_pending:
            self._request_update(full=full or not seq, force=True)
            await self._drain()
        loop = asyncio.get_event_loop()
        deadline = loop.time() + max(0.0, float(timeout))
        try:
            while self.connected and self.frame_seq == seq:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return False
                try:
                    await asyncio.wait_for(self.frame_wake.wait(), remaining)
                except asyncio.TimeoutError:
                    return False
            return self.frame_seq != seq
        finally:
            # Answered or not, the server has been asked since anything else.
            self.caught_up = True

    def _current(self) -> bool:
        """Whether updates arrive by themselves and have caught up, so the
        framebuffer already is the screen as it is now."""
        return self.caught_up and self._wanted()

    def _look(self, seq: int, region=None, ignore=(), moving=None) -> dict:
        """What the updates after ``seq`` did inside ``region``.

        ``changed`` is the bounding box of the pixels that changed, ``own``
        that of what was not ``moving`` before and is no blinking text
        cursor, and ``painted`` whether anything was painted at all, changed
        or not. A small one close to a point in ``ignore`` is passed over: it
        may be the pointer being drawn there. ``painted_at`` and ``own_at``
        are when the last of each came, the pointer's included. More updates
        than the log keeps count as the whole region changing now.
        """
        whole = region or (0, 0, self.width, self.height)
        out = {"changed": None, "own": None, "painted": False,
               "painted_at": 0.0, "own_at": 0.0}
        if self.frame_seq <= seq:
            return out
        if seq < self.damage_lost:
            now = time.monotonic()
            return {"changed": whole, "own": whole, "painted": True,
                    "painted_at": now, "own_at": now}
        still = 0
        if moving is not None and moving[0] == self.cell_columns:
            still = moving[1]
        for entry, when, painted, changes, blinks, cells in self.damage_log:
            if entry <= seq:
                continue
            for box in painted:
                if _clip_box(box, whole) is not None:
                    out["painted_at"] = when
                    if not _near_pointer(box, ignore):
                        out["painted"] = True
            for box in blinks:
                part = _clip_box(box, whole)
                if part is not None and not _near_pointer(box, ignore):
                    out["changed"] = _union_box(out["changed"], part)
            for box in changes:
                part = _clip_box(box, whole)
                if part is None:
                    continue
                own = not still or bool(self._cells(part) & cells & ~still)
                if own:
                    out["own_at"] = when
                if _near_pointer(box, ignore):
                    continue
                out["changed"] = _union_box(out["changed"], part)
                if own:
                    out["own"] = _union_box(out["own"], part)
        return out

    def damage_since(self, seq: int, region=None, ignore=()):
        """The bounding box of what changed after update ``seq`` - inside
        ``region`` when one is given - or None when nothing did."""
        return self._look(seq, region, ignore)["changed"]

    def _changing(self, since: float, region=None):
        """The bounding box of what changed in ``region`` after a moment,
        blinking text cursors aside, or None."""
        found = None
        for _entry, when, _painted, changes, _blinks, _cells in self.damage_log:
            if when > since:
                for box in changes:
                    part = _clip_box(box, region or (0, 0, self.width, self.height))
                    if part is not None:
                        found = _union_box(found, part)
        return found

    async def watch(self, region=None, until: str = "stable", quiet_ms: int = 400,
                    timeout_ms: int = 4000, since=None, ignore=(), moving=None,
                    acted=None, must_change: bool = False) -> dict:
        """Wait on the screen, or on one region of it.

        ``stable`` returns once nothing there has changed for ``quiet_ms``.
        ``change`` first waits for something there to change after update
        ``since`` - not merely the pointer drawn where it was or went
        (``ignore``) - and then for quiet. What was already ``moving`` before
        an action does not hold up that quiet, nor does it count as the
        change; where nothing else changes, any repaint followed by none does,
        unless the caller goes on only once something ``must_change``.
        A blinking text cursor holds up neither. Silence proves quiet only
        once a whole window has passed unanswered, so a budget too short for
        it is not called stable. Quiet counts from ``acted``, when the input
        was sent, where that is given and updates kept coming since.

        The answer says what was seen: ``stable``, ``changed`` (the bounding
        box of the region's changes since ``since``, or None), ``own`` (that
        box holds something that was not moving before), ``repainted`` (only
        painted again as it was), ``still`` (where the region changed within
        the last quiet window, or None) and ``waited_ms``, from ``acted`` on
        where quiet counts from there.
        """
        if until not in AGENT_WAIT_MODES:
            raise VncError("until must be stable or change")
        start = time.monotonic()
        deadline = start + max(0, int(timeout_ms)) / 1000.0
        quiet = max(0, int(quiet_ms)) / 1000.0
        if not self.frame_seq:
            # There is nothing to compare with yet: the first picture.
            await self.sync(AGENT_FIRST_FRAME)
        seen = self.frame_seq if since is None else int(since)
        # With no viewer the framebuffer holds what the last answer brought,
        # so at least one request goes out before anything is called quiet.
        synced = self._current()
        changed = own = None
        painted = False
        asked = False
        begin = time.monotonic()
        if acted is not None and synced:
            begin = min(begin, acted)
        painted_at = own_at = begin
        while True:
            if self.frame_seq != seen:
                look = self._look(seen, region, ignore, moving)
                seen = self.frame_seq
                if look["changed"] is not None:
                    changed = _union_box(changed, look["changed"])
                if look["own"] is not None:
                    own = _union_box(own, look["own"])
                painted = painted or look["painted"]
                painted_at = max(painted_at, look["painted_at"])
                own_at = max(own_at, look["own_at"])
            # when each kind of quiet would be proved
            ready = []
            if until == "stable" or own is not None:
                ready.append(own_at + quiet)
            if until == "change" and painted and not must_change:
                ready.append(painted_at + quiet)
            now = time.monotonic()
            if synced and ready and now >= min(ready):
                stable = True
                break
            if synced and now >= deadline:
                stable = False
                break
            window = max(0.0, min(ready + [deadline]) - now)
            if not synced:
                window = max(window, AGENT_QUICK_SYNC)
            await self._await_update(max(window, 0.01), ask=not asked)
            asked = synced = True
            if not self.connected:
                raise VncError("{} {} is not connected".format(self.kind, self.vnc_id))
        lately = now - (quiet if stable else max(quiet, 0.25))
        return {"stable": stable, "changed": own or changed,
                "own": own is not None, "repainted": painted and changed is None,
                "still": self._changing(max(begin, lately), region),
                "waited_ms": int((now - min(begin, start)) * 1000)}

    async def settle(self, quiet_ms: int = 400, timeout_ms: int = 4000) -> bool:
        """Wait until the whole screen stops changing, or the budget runs out."""
        return (await self.watch(None, "stable", quiet_ms, timeout_ms))["stable"]

    def frame_snapshot(self) -> tuple:
        """One self-consistent view of the framebuffer and its size.

        The reader loop replaces the whole buffer on a desktop resize, so the
        three values are re-read until they agree.
        """
        for _attempt in range(4):
            frame, width, height = self.frame, self.width, self.height
            if width and height and len(frame) == width * height * 4:
                return frame, width, height
        raise VncError("the remote screen has not been received yet")

    def agent_rows(self, region=None, max_dimension: int = AGENT_IMAGE_DIMENSION,
                   step: int = 0, limits=None) -> dict:
        """Copy one region of the framebuffer out as finished RGB rows.

        This runs on the event loop, between two updates, so the picture is
        one moment of the screen: the reader writes into this same buffer,
        and a worker reading it meanwhile could mix two frames. The rows are
        strided out as whole 32-bit pixels and their pad byte is dropped in
        one C-level pass; only the deflate of this copy runs elsewhere.
        ``limits`` is what the engine's model reads as it is: (longest side,
        pixels, shortest side or 0), Claude's when not given.
        """
        frame, screen_width, screen_height = self.frame_snapshot()
        x, y, width, height = _agent_region(region, screen_width, screen_height)
        try:
            limit = int(max_dimension)
        except (TypeError, ValueError):
            raise VncError("max_dimension must be a whole number")
        longest, pixels, short = limits or (AGENT_MAX_DIMENSION, AGENT_IMAGE_PIXELS, 0)
        limit = min(longest, max(AGENT_MIN_DIMENSION, limit))
        step = max(int(step or 0), _picture_step(width, height, limit, pixels, short))
        rows = _rgb_rows(frame, screen_width, x, y, width, height, step)
        return {"rows": rows, "x": x, "y": y, "width": width, "height": height,
                "out_width": len(rows[0]) // 3 if rows else 0,
                "out_height": len(rows), "step": step,
                "screen_width": screen_width, "screen_height": screen_height}

    def screenshot(self, region=None, max_dimension: int = AGENT_IMAGE_DIMENSION):
        """Encode the framebuffer, or one region of it, as a PNG.

        No image library is involved and no pixel is touched from Python:
        zlib over the rows ``agent_rows`` copies is the whole encoder.
        """
        shot = self.agent_rows(region, max_dimension)
        while True:
            image = _png(shot["rows"], shot["out_width"], shot["out_height"])
            # A photographic desktop can defeat any single guess at a useful
            # size. Halving again is cheaper than failing the whole tool call.
            if len(image) <= AGENT_IMAGE_BYTES or shot["step"] >= 8:
                break
            shot = self.agent_rows(region, max_dimension, shot["step"] + 1)
        shot.pop("rows")
        shot["png"] = image
        return shot

    # ---- agent input ----

    def _agent_writable(self) -> None:
        if not self.connected or self.writer is None:
            raise VncError("{} {} is not connected".format(self.kind, self.vnc_id))
        if self.view_only:
            raise VncError("{} {} is view only, so it accepts no input".format(
                self.kind, self.vnc_id))
        self.acted_at = time.monotonic()

    def _agent_point(self, x, y) -> tuple:
        if not self.width or not self.height:
            raise VncError("the remote screen size is not known yet")
        try:
            px, py = int(round(float(x))), int(round(float(y)))
        except (TypeError, ValueError, OverflowError):
            raise VncError("pointer coordinates must be numbers of screen pixels")
        return (min(max(px, 0), self.width - 1),
                min(max(py, 0), self.height - 1))

    async def agent_move(self, x, y) -> tuple:
        self._agent_writable()
        point = self._agent_point(x, y)
        self._pointer(point[0], point[1], self.buttons)
        await self._drain()
        return point

    async def agent_click(self, x, y, button: str = "left", count: int = 1,
                          modifiers=None) -> tuple:
        """Move, then press and release: a click, a tap, or a double click."""
        self._agent_writable()
        bit = _agent_button(button)
        count = _agent_count(count, AGENT_MAX_CLICKS, "click count")
        point = self._agent_point(x, y)
        held = _agent_modifiers(modifiers)
        # _pointer records what is now held, so the button state to return to
        # is read once, before the press changes it.
        base = self.buttons
        for keysym in held:
            self._key(keysym, True)
        self._pointer(point[0], point[1], base)
        for _ in range(count):
            self._pointer(point[0], point[1], base | bit)
            self._pointer(point[0], point[1], base)
        for keysym in reversed(held):
            self._key(keysym, False)
        await self._drain()
        return point

    async def agent_drag(self, x, y, to_x, to_y, button: str = "left",
                         steps: int = 12, duration_ms: int = 250) -> tuple:
        """Press, travel and release: a drag, a swipe, or a selection.

        The intermediate positions are what makes this a gesture rather than a
        teleport: a touch desktop measures the swipe, and a desktop toolkit
        needs to see the pointer move while the button is down.
        """
        self._agent_writable()
        bit = _agent_button(button)
        start = self._agent_point(x, y)
        end = self._agent_point(to_x, to_y)
        steps = _agent_count(steps, AGENT_MAX_STEPS, "steps")
        duration = min(max(int(duration_ms or 0), 0), AGENT_MAX_GESTURE_MS)
        base = self.buttons
        self._pointer(start[0], start[1], base)
        self._pointer(start[0], start[1], base | bit)
        await self._drain()
        pause = (duration / 1000.0) / steps
        for index in range(1, steps + 1):
            if pause:
                await asyncio.sleep(pause)
            self._agent_writable()
            self._pointer(
                start[0] + (end[0] - start[0]) * index // steps,
                start[1] + (end[1] - start[1]) * index // steps,
                base | bit)
            await self._drain()
        self._pointer(end[0], end[1], base)
        await self._drain()
        return start + end

    async def agent_scroll(self, x, y, direction: str = "down",
                           clicks: int = 3) -> tuple:
        """RFB has no scroll axis: a wheel notch is a button 4-7 tap."""
        self._agent_writable()
        bit = _AGENT_WHEEL_BITS.get(str(direction or "").lower())
        if bit is None:
            raise VncError("scroll direction must be up, down, left or right")
        clicks = _agent_count(clicks, AGENT_MAX_WHEEL, "clicks")
        point = self._agent_point(x, y)
        self.pointer = point
        for _ in range(clicks):
            self.writer.write(struct.pack(">BBHH", 5, self.buttons | bit,
                                          point[0], point[1]))
            self.writer.write(struct.pack(">BBHH", 5, self.buttons,
                                          point[0], point[1]))
        await self._drain()
        return point

    async def agent_type(self, text: str) -> int:
        self._agent_writable()
        text = _bounded_text(text, MAX_TEXT, "text")
        if not text:
            raise VncError("supply the text to type")
        await self.handle_client({"type": "text", "text": text})
        return len(text)

    async def agent_press(self, key: str, modifiers=None, count: int = 1) -> str:
        self._agent_writable()
        key, modifiers = agent_shortcut(key, modifiers)
        keysym, name = agent_keysym(key)
        count = _agent_count(count, AGENT_MAX_CLICKS, "count")
        held = _agent_modifiers(modifiers)
        for held_sym in held:
            self._key(held_sym, True)
        for _ in range(count):
            self._tap(keysym)
        for held_sym in reversed(held):
            self._key(held_sym, False)
        await self._drain()
        return "+".join([_AGENT_MODIFIER_NAMES[sym] for sym in held] + [name])

    def _agent_clipboard(self):
        if self.clipboard is None:
            raise VncError("{} connections do not carry the clipboard; use type to "
                           "send text".format(self.kind))
        return self.clipboard

    async def agent_read_clipboard(self) -> dict:
        """What the remote clipboard holds, as far as the server says."""
        clipboard = self._agent_clipboard()
        if not self.connected or self.writer is None:
            raise VncError("{} {} is not connected".format(self.kind, self.vnc_id))
        state = await clipboard.look(self.acted_at)
        if not self.connected:
            raise VncError("{} {} disconnected meanwhile".format(
                self.kind, self.vnc_id))
        return {"state": state, "text": clipboard.text,
                "age": time.monotonic() - clipboard.changed_at,
                "before_input": self.acted_at > clipboard.changed_at}

    async def agent_set_clipboard(self, text: str) -> int:
        clipboard = self._agent_clipboard()
        self._agent_writable()
        text = _bounded_text(text, MAX_CLIPBOARD, "text")
        if not text:
            raise VncError("supply the text to put on the clipboard")
        try:
            size = clipboard.put(text)
        except vnc_clipboard.ClipboardError as exc:
            raise VncError(str(exc))
        await self._drain()
        return size


_WHEEL_STEP = 53.0        # one notch of a typical browser wheel event
_MAX_WHEEL_STEPS = 24


def _state_changed() -> None:
    """Publish the cheap catalog the console's tabs and menus read."""
    try:
        from puppy import state_stream
        instances = _manager.instance_payloads() if _manager is not None else []
        state_stream.publish({"type": "vnc_instances", "instances": instances})
    except Exception:
        pass


class VncRegistry:
    """Every VNC connection this node owns, keyed by its four-character ID."""

    def __init__(self):
        self.instances = {}
        self.lock = asyncio.Lock()
        self.connect_requests = {}
        # Which screen an agent means when it names none: the last one that
        # session connected to or acted on. In memory, like the connections.
        self.bindings = {}

    def _new_id(self) -> str:
        while True:
            candidate = "".join(secrets.choice(VNC_ID_ALPHABET) for _ in range(4))
            if candidate not in self.instances:
                return candidate

    async def create(self, host: str, port: int = DEFAULT_PORT,
                     password: str = "", view_only: bool = False,
                     label: str = "", origin: str = "user",
                     request_id: str = "", protocol: str = "vnc",
                     username: str = "", width: int = 0,
                     height: int = 0) -> VncInstance:
        attempt = None
        if request_id:
            self._prune_connect_requests()
            if request_id in self.connect_requests:
                raise VncError("VNC connection request was cancelled or already used")
            attempt = {"task": asyncio.current_task(), "id": None,
                       "expires": time.monotonic() + CONNECT_REQUEST_TTL,
                       "cancelled": False}
            self.connect_requests[request_id] = attempt
        instance = None
        try:
            async with self.lock:
                if protocol == "rdp":
                    from puppy import rdp
                    instance = rdp.RdpInstance(
                        self._new_id(), host, port, password, view_only, label,
                        origin, username=username,
                        width=width or rdp.DEFAULT_WIDTH,
                        height=height or rdp.DEFAULT_HEIGHT)
                else:
                    instance = VncInstance(self._new_id(), host, port, password,
                                           view_only, label, origin)
                self.instances[instance.vnc_id] = instance
                if attempt is not None:
                    attempt["id"] = instance.vnc_id
                    attempt["created_at"] = instance.created_at
            await instance.ensure_started()
            instance.touch()
        except BaseException:
            if instance is not None:
                self.instances.pop(instance.vnc_id, None)
                await instance.close("Connection cancelled or failed")
                _state_changed()
            raise
        finally:
            if attempt is not None:
                attempt["task"] = None
                attempt["expires"] = time.monotonic() + CONNECT_REQUEST_TTL
        return instance

    def _prune_connect_requests(self) -> None:
        now = time.monotonic()
        for key, attempt in list(self.connect_requests.items()):
            if attempt["task"] is None and attempt["expires"] <= now:
                del self.connect_requests[key]
        if len(self.connect_requests) >= MAX_CONNECT_REQUESTS:
            raise VncError("Too many recent connection requests; try again shortly")

    async def cancel_create(self, request_id: str) -> None:
        attempt = self.connect_requests.get(request_id)
        if attempt is None:
            self._prune_connect_requests()
            attempt = {"task": None, "id": None, "cancelled": True,
                       "expires": time.monotonic() + CONNECT_REQUEST_TTL}
            self.connect_requests[request_id] = attempt
        already_cancelled = attempt["cancelled"]
        attempt["cancelled"] = True
        task = attempt["task"]
        if task is not None:
            if not already_cancelled:
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        instance = self.instances.get(attempt["id"])
        if instance is not None and instance.created_at == attempt.get("created_at"):
            await self.close(attempt["id"], "Connection cancelled")

    def get(self, vnc_id) -> VncInstance:
        vnc_id = normalize_vnc_id(vnc_id)
        instance = self.instances.get(vnc_id)
        if instance is None or instance.closed:
            raise VncError("Remote screen {} is closed or unknown".format(vnc_id))
        return instance

    async def close(self, vnc_id, reason: str = "Closed by user") -> bool:
        vnc_id = normalize_vnc_id(vnc_id)
        async with self.lock:
            instance = self.instances.pop(vnc_id, None)
            for session_id in [key for key, value in self.bindings.items()
                               if value == vnc_id]:
                self.bindings.pop(session_id, None)
        if instance is None or instance.closed:
            return False
        await instance.close(reason)
        _state_changed()
        return True

    def instance_payloads(self) -> list:
        return [instance.payload() for instance in self.instances.values()]

    # ---- agent bindings ----

    def bind(self, session_id: int, vnc_id: str) -> None:
        """Remember which screen a session's agent tools mean by default.

        The screen names the session that last chose it in the catalog, the
        way a browser or a terminal names the session it serves.
        """
        session_id = int(session_id)
        instance = self.instances.get(vnc_id)
        if session_id <= 0 or instance is None:
            return
        self.bindings[session_id] = vnc_id
        if instance.session_id != session_id:
            instance.session_id = session_id
            _state_changed()

    async def agent_screen(self, session_id: int, requested_id=None) -> VncInstance:
        """The screen one agent tool call addresses, dialled if it dropped.

        An explicit ID always wins. Without one there is nothing to invent - a
        VNC connection needs a host and a password nobody but the user has - so
        an unbound session is told what it can name instead.
        """
        session_id = int(session_id)
        if requested_id:
            instance = self.get(requested_id)
        else:
            bound = self.bindings.get(session_id)
            instance = self.instances.get(bound) if bound else None
            if instance is None or instance.closed:
                self.bindings.pop(session_id, None)
                raise VncError(
                    "no remote screen is selected for this chat. " +
                    (self.agent_choices() or
                     "Ask the user for a host, then use connect."))
        await instance.ensure_started()
        self.bind(session_id, instance.vnc_id)
        instance.touch()
        return instance

    def agent_choices(self) -> str:
        live = [instance for instance in self.instances.values()
                if not instance.closed]
        if not live:
            return ""
        return "Open connections on this backend: {}.".format(", ".join(
            "{} ({} {}:{})".format(item.vnc_id, item.kind, item.host, item.port)
            for item in live))

    async def stop(self, reason: str) -> None:
        async with self.lock:
            instances = list(self.instances.values())
            self.instances = {}
        if instances:
            await asyncio.gather(*(instance.close(reason) for instance in instances),
                                 return_exceptions=True)
        self.connect_requests.clear()


def idle_settings_changed() -> None:
    if _manager is not None:
        for instance in list(_manager.instances.values()):
            instance._arm_idle()


def manager() -> VncRegistry:
    global _manager
    if _manager is None:
        _manager = VncRegistry()
    return _manager


def _desktop_size(value, label: str) -> int:
    from puppy import rdp
    if value is None or value == "":
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise VncError("{} must be a whole number of pixels".format(label))
    if not rdp.MIN_DIMENSION <= value <= rdp.MAX_DESKTOP:
        raise VncError("{} must be between {} and {} pixels".format(
            label, rdp.MIN_DIMENSION, rdp.MAX_DESKTOP))
    return value


def _request_spec(source) -> dict:
    """One connection request, VNC or RDP, validated the same way for both.

    Remote Desktop adds a user name and the desktop size to ask for, and has
    no display-number shorthand: its port is 3389 unless one is written.
    """
    if not isinstance(source, dict):
        raise VncError("invalid connection request")
    protocol = source.get("protocol", "vnc")
    if protocol in (None, ""):
        protocol = "vnc"
    if protocol not in ("vnc", "rdp"):
        raise VncError("protocol must be vnc or rdp")
    rdp_target = protocol == "rdp"
    default = 3389 if rdp_target else DEFAULT_PORT
    host = source.get("host")
    port = source.get("port")
    # A supplied port is authoritative, so a bare IPv6 address stays intact.
    # Only a lone target string is split, and then IPv6 needs its brackets.
    if port in (None, "") and isinstance(host, str):
        host, port = parse_target(host, default, display=not rdp_target)
    else:
        host = normalize_host(host)
        port = normalize_port(port, display=not rdp_target, default=default)
    view_only = source.get("view_only", False)
    if type(view_only) is not bool:
        raise VncError("view_only must be true or false")
    spec = {
        "protocol": protocol,
        "host": host,
        "port": port,
        "password": _bounded_text(source.get("password"), MAX_PASSWORD, "password"),
        "view_only": view_only,
        "label": _bounded_text(source.get("label"), MAX_LABEL, "label").strip(),
        "username": "",
        "width": 0,
        "height": 0,
    }
    if rdp_target:
        from puppy import rdp
        spec["username"] = _bounded_text(source.get("username"), rdp.MAX_USERNAME,
                                         "user name").strip()
        if spec["password"] and not spec["username"]:
            raise VncError("a Remote Desktop password needs the user name it belongs to")
        spec["width"] = _desktop_size(source.get("width"), "width")
        spec["height"] = _desktop_size(source.get("height"), "height")
    elif any(source.get(key) not in (None, "", 0) for key in
             ("username", "width", "height")):
        raise VncError("a user name and a desktop size are Remote Desktop settings")
    return spec


async def h_instances(request: web.Request):
    return web.json_response({"instances": manager().instance_payloads()})


def _connect_request_id(value) -> str:
    if not isinstance(value, str) or not _CONNECT_REQUEST_ID.fullmatch(value):
        raise VncError("invalid VNC connection request ID")
    return value


async def h_create(request: web.Request):
    if request.app.get("puppy_snapshot_busy"):
        return web.json_response(
            {"error": "Puppy backup or restore in progress"}, status=503)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid connection request"}, status=400)
    try:
        spec = _request_spec(body)
        request_id = (_connect_request_id(body["request_id"])
                      if "request_id" in body else "")
    except VncError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    try:
        instance = await manager().create(**spec, origin="user",
                                          request_id=request_id)
    except asyncio.CancelledError:
        attempt = manager().connect_requests.get(request_id)
        if attempt is None or not attempt["cancelled"]:
            raise
        return web.json_response({"error": "Connection cancelled"}, status=409)
    except VncError as exc:
        return web.json_response({"error": str(exc)}, status=502)
    _state_changed()
    return web.json_response({"ok": True, "vnc": instance.payload()}, status=201)


async def h_cancel_connect(request: web.Request):
    try:
        request_id = _connect_request_id(request.match_info.get("request_id"))
        await manager().cancel_create(request_id)
    except VncError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({"ok": True})


async def h_close(request: web.Request):
    try:
        vnc_id = normalize_vnc_id(request.match_info.get("vnc_id"))
        closed = await manager().close(vnc_id)
    except VncError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    if not closed:
        return web.json_response(
            {"error": "Remote screen {} is closed or unknown".format(vnc_id)},
            status=404)
    return web.json_response({"ok": True, "id": vnc_id})


async def ws_vnc(request: web.Request):
    # aiohttp negotiates permessage-deflate by default and compresses large
    # frames in a worker thread, so damage rectangles ride the socket already
    # deflated without the event loop ever paying for it.
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 20)
    await ws.prepare(request)
    live_websockets.track(request, ws)
    if request.app.get("puppy_snapshot_busy"):
        await ws.close(code=1013, message=b"Puppy backup or restore in progress")
        return ws
    try:
        instance = manager().get(request.match_info.get("vnc_id"))
    except VncError as exc:
        try:
            await ws.send_json({"type": "error", "text": str(exc), "terminal": True})
        except Exception:
            pass
        await ws.close()
        return ws
    try:
        await instance.attach_viewer(ws)
    except VncError as exc:
        # The identity survives a server that cannot be reached, so this is
        # the same "gone" the pane already shows with a Reconnect button -
        # never an error toast, which a reconnecting pane would repeat.
        try:
            await ws.send_json({"type": "gone", "reason": str(exc),
                                "dial": True})
        except Exception:
            pass
        await ws.close()
        return ws
    log.info("VNC %s viewer attached (%s total) for %s", instance.vnc_id,
             instance.viewer_count(), request.remote)
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                    break
                continue
            try:
                data = json.loads(msg.data)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            try:
                await instance.handle_client(data, viewer_ws=ws)
            except VncError as exc:
                try:
                    await ws.send_json({"type": "error", "text": str(exc)})
                except Exception:
                    break
            except Exception:
                log.exception("VNC input handling failed")
    finally:
        instance.detach_viewer(ws)
        log.info("VNC %s viewer detached (%s left)", instance.vnc_id,
                 instance.viewer_count())
    return ws


async def shutdown() -> None:
    if _manager is not None:
        await _manager.stop("Puppy is shutting down")


def register(app: web.Application) -> None:
    app.router.add_get("/api/vnc/instances", h_instances)
    app.router.add_post("/api/vnc/instances", h_create)
    app.router.add_delete("/api/vnc/connect/{request_id}", h_cancel_connect)
    app.router.add_delete("/api/vnc/instances/{vnc_id:[A-Z0-9]{4}}", h_close)
    app.router.add_get("/api/ws/vnc/{vnc_id:[A-Z0-9]{4}}", ws_vnc)

    async def on_startup(_app):
        manager()
        from puppy import vnc_agent
        await vnc_agent.start(_app)

    async def on_cleanup(_app):
        from puppy import vnc_agent
        await vnc_agent.stop(_app)
        await shutdown()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
