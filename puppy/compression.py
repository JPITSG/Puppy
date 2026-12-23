"""Gzip for console startup, after the ordinary authentication and routing.

Code assets retain a small process-local cache of compressed bytes, keyed by
their file identity. Nothing is written beside the source files, and an edit
invalidates its cached representation automatically. Reads and compression run
outside the event loop. JSON/HTML responses are compressed but never cached.
An asset asked for by the digest of its bytes (``assets.py``) is marked as one
the browser may keep.
"""
from functools import lru_cache
import gzip
import mimetypes
from pathlib import Path

from aiohttp import web

from puppy import assets, workers

MIN_BYTES = 1024
GZIP_LEVEL = 6
ASSET_CACHE_ENTRIES = 32
BODY_PATHS = {"/", "/api/state"}
FILE_CONDITIONS = ("Range", "If-Range", "If-Match", "If-None-Match",
                   "If-Modified-Since", "If-Unmodified-Since")


def accepts_gzip(request):
    """An explicit refusal wins over a wildcard; absent encoding stays plain."""
    qualities = {}
    for entry in request.headers.get("Accept-Encoding", "").split(","):
        parts = entry.strip().lower().split(";")
        quality = 1.0
        for parameter in parts[1:]:
            name, _, value = parameter.strip().partition("=")
            if name.strip() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        qualities[parts[0].strip()] = quality if 0 <= quality <= 1 else 0.0
    return qualities.get("gzip", qualities.get("*", 0)) > 0


def vary_encoding(response):
    value = ", ".join(response.headers.getall("Vary", []))
    fields = {part.strip().lower() for part in value.split(",")}
    if "*" not in fields and "accept-encoding" not in fields:
        response.headers["Vary"] = (value + ", " if value else "") + "Accept-Encoding"


def _gzip(body):
    return gzip.compress(body, compresslevel=GZIP_LEVEL, mtime=0)


@lru_cache(maxsize=ASSET_CACHE_ENTRIES)
def _gzip_asset(path, identity):
    # An edit that races the read raises: FileResponse then serves the current
    # file, and no bytes are retained under the old file's identity.
    body = assets.read(path, identity)
    return _gzip(body), assets.digest(body)


def _asset(directory, filename):
    path, info = assets.locate(directory, filename)
    if info.st_size < MIN_BYTES:
        return None
    body, digest = _gzip_asset(path, assets.identity(info))
    content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return body, content_type, digest


async def _keep_named(request, response, directory, filename):
    """Let the browser keep a whole file it asked for by its digest."""
    named = request.query.get("v", "")
    if not named or any(name in request.headers for name in FILE_CONDITIONS):
        return
    try:
        current = await workers.io.run(assets.version, directory, filename)
    except (OSError, ValueError, RuntimeError):
        return
    if named == current:
        response.headers["Cache-Control"] = assets.CACHE_CONTROL


@web.middleware
async def middleware(request, handler):
    response = await handler(request)
    if request.method not in ("GET", "HEAD") or response.status != 200 or \
            response.prepared or "Content-Encoding" in response.headers:
        return response

    if isinstance(response, web.FileResponse):
        # Only the static router's files. Its normal path checks have already
        # run; downloads and other file responses keep their own behavior, and
        # so does the dictionary's gzip sibling.
        info = request.match_info.route.resource.get_info()
        filename = request.match_info.get("filename", "")
        if "directory" not in info:
            return response
        if Path(filename).suffix not in (".js", ".css"):
            await _keep_named(request, response, info["directory"], filename)
            return response
        vary_encoding(response)
        if not accepts_gzip(request) or any(name in request.headers for name in FILE_CONDITIONS):
            await _keep_named(request, response, info["directory"], filename)
            return response
        try:
            asset = await workers.io.run(_asset, info["directory"], filename)
        except (OSError, ValueError, RuntimeError):
            # Preserve FileResponse's missing-file, permission and path errors.
            return response
        if asset is None:
            await _keep_named(request, response, info["directory"], filename)
            return response
        body, content_type, digest = asset
        headers = response.headers.copy()
        headers["Content-Encoding"] = "gzip"
        # The digest of the very bytes this answer carries, so an address can
        # never be kept with another file's contents behind it.
        if request.query.get("v") == digest:
            headers["Cache-Control"] = assets.CACHE_CONTROL
        headers.setdefault("Content-Type", content_type)
        return web.Response(body=body, headers=headers)

    if request.path in BODY_PATHS and isinstance(response, web.Response) and \
            isinstance(response.body, bytes) and len(response.body) >= MIN_BYTES:
        vary_encoding(response)
        if accepts_gzip(request):
            response.body = await workers.io.run(_gzip, response.body)
            response.headers["Content-Encoding"] = "gzip"
    return response
