"""Node-owned model prompt settings and their shared execution API."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from puppy import config

# Browser MCP children import the value accessors below on every turn. Keep the
# comparatively heavy WebUI package off that startup path; handlers import it
# only after the full aiohttp application is already running.
if TYPE_CHECKING:
    from aiohttp import web


def custom_prompt() -> str:
    """Return safe custom guidance even if a hand-edited config is malformed."""
    value = config.get("system_prompt.custom", "")
    try:
        return config.normalize_system_prompt(value, "custom system prompt")
    except ValueError:
        return ""


def browser_prompt() -> str:
    """Return the editable browser policy, falling back to Puppy's default."""
    value = config.get("system_prompt.browser", config.DEFAULT_BROWSER_SYSTEM_PROMPT)
    try:
        return config.normalize_system_prompt(value, "browser system prompt")
    except ValueError:
        return config.DEFAULT_BROWSER_SYSTEM_PROMPT


def terminal_prompt() -> str:
    """Return the editable shared-terminal policy with a safe fallback."""
    value = config.get("system_prompt.terminal", config.DEFAULT_TERMINAL_SYSTEM_PROMPT)
    try:
        return config.normalize_system_prompt(value, "terminal system prompt")
    except ValueError:
        return config.DEFAULT_TERMINAL_SYSTEM_PROMPT


def vnc_prompt() -> str:
    """Return the editable remote-screen policy with a safe fallback."""
    value = config.get("system_prompt.vnc", config.DEFAULT_VNC_SYSTEM_PROMPT)
    try:
        return config.normalize_system_prompt(value, "VNC system prompt")
    except ValueError:
        return config.DEFAULT_VNC_SYSTEM_PROMPT


def spawn_prompt() -> str:
    """Return the editable spawned-agent policy with a safe fallback."""
    value = config.get("system_prompt.spawn", config.DEFAULT_SPAWN_SYSTEM_PROMPT)
    try:
        return config.normalize_system_prompt(value, "spawn system prompt")
    except ValueError:
        return config.DEFAULT_SPAWN_SYSTEM_PROMPT


def tasks_prompt() -> str:
    """Return the editable task-tool policy with a safe fallback."""
    value = config.get("system_prompt.tasks", config.DEFAULT_TASKS_SYSTEM_PROMPT)
    try:
        return config.normalize_system_prompt(value, "task system prompt")
    except ValueError:
        return config.DEFAULT_TASKS_SYSTEM_PROMPT


# field -> (database key, shipped policy). An absent row means the default,
# while an empty string explicitly suppresses that policy.
META_PROMPTS = {
    "engines": ("engines_guidance", config.DEFAULT_ENGINES_SYSTEM_PROMPT),
    "sessions": ("session_guidance", config.DEFAULT_SESSION_SYSTEM_PROMPT),
    "files": ("files_guidance", config.DEFAULT_FILES_SYSTEM_PROMPT),
    "previews": ("preview_guidance", config.DEFAULT_PREVIEW_SYSTEM_PROMPT),
}


def meta_prompt(field: str, connection=None) -> str:
    """Read one exact policy record, also from a backup being validated."""
    key, default = META_PROMPTS[field]
    sql = "SELECT value FROM meta WHERE key=?"
    if connection is not None:
        row = connection.execute(sql, (key,)).fetchone()
    else:
        from puppy import db
        row = db.query_one(sql, (key,))
    if row is None:
        return default
    value = json.loads(row[0])
    if not isinstance(value, dict) or set(value) != {"format", "text"} or \
            type(value["format"]) is not int or value["format"] != 1:
        raise ValueError("invalid {} record".format(key))
    text = config.normalize_system_prompt(value["text"], field + " system prompt")
    if text != value["text"]:
        raise ValueError("invalid {} record".format(key))
    return text


def bridge_prompt(field: str) -> str:
    """A bad hand edit after startup must not break a model turn."""
    try:
        return meta_prompt(field)
    except ValueError:
        return META_PROMPTS[field][1]


def validate_persisted(connection) -> None:
    for field in META_PROMPTS:
        meta_prompt(field, connection)


def _set_meta_prompts(changes: dict) -> None:
    """Apply validated edits and resets together, preserving omitted fields."""
    from puppy import db
    upserts = {}
    deletes = []
    for field, text in changes.items():
        key, default = META_PROMPTS[field]
        if text == default:
            deletes.append(key)
        else:
            upserts[key] = {"format": 1, "text": text}
    db.meta_apply(upserts, delete_keys=deletes)


def remote_workspace_prompt() -> str:
    """Return remote-workspace guidance, falling back to Puppy's default."""
    value = config.get(
        "system_prompt.remote_workspace",
        config.DEFAULT_REMOTE_WORKSPACE_SYSTEM_PROMPT)
    try:
        return config.normalize_system_prompt(
            value, "remote workspace system prompt")
    except ValueError:
        return config.DEFAULT_REMOTE_WORKSPACE_SYSTEM_PROMPT


def turn_prompt(remote_workspace: bool = False) -> str:
    """Compose node guidance for one turn without leaking conditional text."""
    parts = [custom_prompt()]
    if remote_workspace:
        parts.append(remote_workspace_prompt())
    return "\n\n".join(part.strip() for part in parts if part.strip())


def payload() -> dict:
    result = {
        "custom": custom_prompt(),
        "remote_workspace": remote_workspace_prompt(),
        "remote_workspace_default": config.DEFAULT_REMOTE_WORKSPACE_SYSTEM_PROMPT,
        "browser": browser_prompt(),
        "browser_default": config.DEFAULT_BROWSER_SYSTEM_PROMPT,
        "terminal": terminal_prompt(),
        "terminal_default": config.DEFAULT_TERMINAL_SYSTEM_PROMPT,
        "vnc": vnc_prompt(),
        "vnc_default": config.DEFAULT_VNC_SYSTEM_PROMPT,
        "spawn": spawn_prompt(),
        "spawn_default": config.DEFAULT_SPAWN_SYSTEM_PROMPT,
        "tasks": tasks_prompt(),
        "tasks_default": config.DEFAULT_TASKS_SYSTEM_PROMPT,
        "max_chars": config.MAX_SYSTEM_PROMPT_CHARS,
    }
    for field, (_, default) in META_PROMPTS.items():
        result[field] = meta_prompt(field)
        result[field + "_default"] = default
    return result


async def h_get(request: web.Request):
    from aiohttp import web
    return web.json_response({"system_prompt": payload()})


async def h_patch(request: web.Request):
    from aiohttp import web
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid system prompt request"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "system prompt request must be an object"}, status=400)
    unknown = set(body) - {"custom", "remote_workspace", "browser", "terminal",
                           "vnc", "spawn", "tasks"} - META_PROMPTS.keys()
    if unknown:
        return web.json_response(
            {"error": "unknown system prompt field: {}".format(sorted(unknown)[0])},
            status=400)
    if not body:
        return web.json_response({"error": "no system prompt fields supplied"}, status=400)
    try:
        # Validate all fields before touching either store. Older consoles
        # omit newer policies, so only change rows explicitly sent.
        values = {key: config.normalize_system_prompt(text, key + " system prompt")
                  for key, text in body.items()}
        changes = {key: values.pop(key) for key in META_PROMPTS if key in values}
        previous = {key: meta_prompt(key) for key in changes}
        if changes != previous:
            _set_meta_prompts(changes)
        try:
            config.set_system_prompts(
                values.get("custom", custom_prompt()),
                values.get("remote_workspace", remote_workspace_prompt()),
                values.get("browser", browser_prompt()),
                values.get("terminal", terminal_prompt()),
                values.get("vnc", vnc_prompt()),
                values.get("spawn", spawn_prompt()),
                values.get("tasks", tasks_prompt()))
        except Exception:
            if changes != previous:
                _set_meta_prompts(previous)
            raise
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({"ok": True, "system_prompt": payload()})


def register(app: web.Application) -> None:
    app.router.add_get("/api/system-prompt", h_get)
    app.router.add_patch("/api/system-prompt", h_patch)
