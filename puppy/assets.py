"""The console's own files, named by their content so a browser can keep them.

The signed-in page asks for each script, style and data file as
``/static/<name>?v=<digest of its bytes>``. An answer whose bytes are the ones
its address names never goes out of date, so the browser may keep it, and
opening the console again downloads and compiles nothing it already has. Every
other answer - an address without a digest, or with one the file no longer
matches because it was edited or upgraded since - keeps the ``no-store`` that
authentication puts on it.

Nothing about access changes: the page that carries the addresses and every
request that reaches the server still need the signed-in user. The files are
the program's own and hold nothing of the user's.

Everything here reads files, so it runs in the ``io`` pool.
"""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import stat

CACHE_CONTROL = "private, max-age=31536000, immutable"
SUFFIXES = {".js", ".css", ".txt"}
DIGEST_CHARS = 20
DIGEST_CACHE_ENTRIES = 64


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def digest(body):
    return hashlib.sha256(body).hexdigest()[:DIGEST_CHARS]


def read(path, known):
    """The file's bytes, or OSError when it is no longer the one ``known``
    describes: bytes must never be kept under another file's identity."""
    with path.open("rb") as source:
        body = source.read()
        if identity(os.fstat(source.fileno())) != known:
            raise OSError("Asset changed while reading")
    return body


@lru_cache(maxsize=DIGEST_CACHE_ENTRIES)
def _file_digest(path, known):
    return digest(read(path, known))


def locate(directory, filename):
    """``(path, stat)`` of a regular file inside the asset folder."""
    root = Path(directory).resolve()
    path = (root / filename).resolve()
    path.relative_to(root)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Not a regular file")
    return path, info


def version(directory, filename):
    path, info = locate(directory, filename)
    return _file_digest(path, identity(info))


def versions(directory):
    """``{name: digest}`` of every file the console may ask for by its digest.
    One that cannot be read is left out, and is then simply never kept."""
    found = {}
    root = Path(directory).resolve()
    for path in sorted(root.rglob("*")):
        if path.suffix not in SUFFIXES:
            continue
        name = path.relative_to(root).as_posix()
        try:
            found[name] = version(root, name)
        except (OSError, ValueError, RuntimeError):
            continue
    return found
