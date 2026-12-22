"""Claude Code driver.

Spawns the official `claude` binary per turn in headless stream-json mode:
  claude -p --output-format stream-json --input-format stream-json \
         --include-partial-messages --replay-user-messages --verbose \
         --permission-mode <mode> --permission-prompt-tool stdio \
         (--session-id <uuid> | --resume <uuid>) [--model <m>]

Interactive permission prompts arrive as control_request/can_use_tool on stdout
and are answered with control_response on stdin (verified against claude 2.1.219).

The AskUserQuestion tool rides that same channel (verified against claude
2.1.278): its can_use_tool carries the questions as the tool input, and the
allow's updatedInput carries the person's answers back, keyed by each
question's own text - which is all the CLI matches on. puppy.questions reads
the input into the rows the console draws and builds that map; a request it
cannot read stays an ordinary approval, and an allow without answers is the
CLI's own "The user did not answer the questions."

Side questions ("/btw") are a client-originated control_request, verified
against claude 2.1.258: request {subtype:"side_question", question, history?}
answered by exactly one control_response {response, synthetic, refusal_fallback?}
with system/control_request_progress rows (started, api_retry) in between, and
withdrawn with control_cancel_request. The CLI forks the live conversation for
a single tool-less answer that never enters its transcript, so the running turn
is untouched. history is ours to keep - the CLI ignores its own for SDK callers.
An unknown subtype is refused with an error control_response, never a crash.
Probed facts the runner depends on: it answers while an approval is pending and
during a background-task wait, and it can answer AFTER the turn's own result,
so stdin must stay open until it resolves.

Background work (Bash run_in_background, Monitor, backgrounded agents) is the
CLI's own, verified against claude 2.1.258: it reports the live set as
system/background_tasks_changed (REPLACE semantics, ambient housekeeping
flagged), the edges as task_started/task_updated/task_notification, and while
stdin stays open it wakes the model itself when a task ends - a fresh
system/init, a continuation, and another result in the same process. Closing
stdin ends every task (~5 s, reported as stopped) and exits; a later resume
first reports such a task as stale and runs an empty wake-up whose result
precedes the prompt's own. duration_api_ms accumulates over
the process while usage and num_turns are per result.
One task is stopped with the client control_request {subtype:"stop_task",
task_id}, probed on claude 2.1.312 in this headless mode: the CLI kills it
and reports task_updated {status:"killed"}, task_notification {status:"stopped",
tool_use_id} and the shrunken background_tasks_changed, all BEFORE its
control_response; it answers success with an empty response even for an id it
does not hold, so the live set, not the answer, says the task is gone; and a
stopped task never wakes the model, so a wait whose last task the person
stopped would otherwise sit until the runner's wake grace.

Foreground Bash, probed on claude 2.1.353 against a loopback Messages API:
after about 3 s task_started names a local_bash task, is_backgrounded false,
and its tool_use_id. stop_task with that task_id produces killed, stopped,
then the control reply and a tool result. The next request to the model
includes the CLI's own task notification attributing the stop to the user
or connected app. No interrupt, steer or additional turn is needed.

The model answering is read from system/init and from each assistant message
of the main conversation, as claude 2.1.283's own SDK message schema defines
them: a subagent's messages carry the parent_tool_use_id of its tool call and
its own model, and never move the conversation's (the CLI's own served-model
report skips them the same way). When the CLI moves the conversation to another
model mid-turn it says so first in system/model_fallback (or
model_consent_fallback) with fallback_model and readable content; that wording
rides on the report of the model once it answers, as the model action's note.
Compliance note: we only drive the unmodified official binary; auth stays inside
the CLI's own login (subscription OAuth), which is the vendor-sanctioned path.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re

from puppy import questions, quota
from puppy.drivers import base as driver_base
from puppy.drivers import messages
from puppy.drivers.base import Driver, ToolUnavailable, stringify_content, tool_images
from puppy.user_paths import service_home

log = logging.getLogger("puppy.drivers")


# Public SDKRateLimitInfo / SDKResultError codes. Unrecognized windows retain
# the general meaning of status without guessing a model or a time window.
_LIMIT_NAMES = {
    "five_hour": "five-hour usage limit",
    "seven_day": "weekly usage limit",
    "seven_day_opus": "weekly Opus usage limit",
    "seven_day_sonnet": "weekly Sonnet usage limit",
    "overage": "extra usage limit",
}
_OVERAGE_REASONS = {
    "overage_not_provisioned": "extra usage is not enabled",
    "org_level_disabled": "extra usage is disabled by your organization",
    "org_level_disabled_until": "extra usage is temporarily disabled by your organization",
    "out_of_credits": "extra usage credits have run out",
    "seat_tier_level_disabled": "extra usage is disabled for your seat",
    "member_level_disabled": "extra usage is disabled for your account",
    "seat_tier_zero_credit_limit": "your seat has no extra usage allowance",
    "group_zero_credit_limit": "your group has no extra usage allowance",
    "member_zero_credit_limit": "your account has no extra usage allowance",
    "org_service_level_disabled": "extra usage is disabled for this service",
    "no_limits_configured": "extra usage has no configured allowance",
    "fetch_error": "extra usage availability could not be checked",
    "unknown": "extra usage is unavailable",
}
_RESULT_ERRORS = {
    "error_during_execution": "Could not complete the request",
    "error_max_turns": "Stopped after reaching the turn limit",
    "error_max_budget_usd": "Stopped after reaching the configured spending limit",
    "error_max_structured_output_retries": "Could not produce the requested response format after retrying",
}


def _rate_notice(info, ctx):
    status = messages.text(info.get("status"))
    using_extra = info.get("isUsingOverage") is True or info.get("overageInUse") is True
    if status == "allowed" and not using_extra:
        return None
    if not status:
        return None
    window = messages.text(info.get("rateLimitType"))
    name = _LIMIT_NAMES.get(window, "usage limit")
    if window and window not in _LIMIT_NAMES:
        messages.unknown("usage window", window)
    extra = messages.text(info.get("overageStatus"))
    tone = "warn"
    if status == "allowed_warning":
        sentence = "Approaching your " + name
    elif status == "rejected":
        sentence = name[:1].upper() + name[1:] + " reached"
        if not using_extra and extra not in ("allowed", "allowed_warning"):
            tone = "bad"
    elif status == "allowed" and using_extra:
        sentence = "Using extra usage allowance"
    else:
        messages.unknown("usage status", status)
        return messages.once(ctx, messages.notice(
            messages.first_text(info.get("message"), info.get("text")) or
            "Usage status changed", "info"),
            ("usage", status, window))
    used = messages.number(info.get("utilization"), 0, 1)
    if used is not None and status in ("allowed_warning", "rejected"):
        sentence += " · {:g}% used".format(round(used * 100, 1))
    if using_extra and status != "allowed":
        sentence += " · using extra usage allowance"
    elif status == "rejected" and extra in ("allowed", "allowed_warning"):
        sentence += " · extra usage is available"
    elif status == "rejected" and extra == "rejected":
        reason = messages.text(info.get("overageDisabledReason"))
        sentence += " · " + _OVERAGE_REASONS.get(reason, "extra usage is unavailable")
        if reason and reason not in _OVERAGE_REASONS:
            messages.unknown("extra usage", reason)
    # An "using extra usage" notice does not identify an exhausted window.
    # Its included-allowance reset must not be presented as the extra one.
    reset = info.get("resetsAt") if status != "allowed" else None
    return messages.once(ctx, messages.notice(sentence, tone, reset),
                         ("usage", status, window, reset, using_extra, extra,
                          info.get("overageDisabledReason"), info.get("surpassedThreshold")))


_TYPED_COMPACT = re.compile(r"/compact(\s|$)")


def _compact_trigger(ctx) -> str:
    """Who asked for the compaction this turn reports: the person - from
    the Tools menu, or by sending /compact as a prompt, which the CLI runs
    as the same local command - or the CLI itself, near the context limit."""
    if ctx.get("tool") == "compact" or \
            _TYPED_COMPACT.match(str(ctx.get("initial_prompt") or "").strip()):
        return "manual"
    return "auto"


def _retry_status(ev):
    parts = ["Retrying request"]
    attempt = messages.number(ev.get("attempt"), 1)
    maximum = messages.number(ev.get("max_retries"), 1)
    if attempt is not None and maximum is not None and attempt <= maximum:
        parts.append("attempt {:g} of {:g}".format(attempt, maximum))
    delay = messages.number(ev.get("retry_delay_ms"), 0)
    if delay is not None:
        parts.append("next attempt in {:g}s".format(round(delay / 1000, 1)))
    return " · ".join(parts)


# What Claude Code answers when asked to resume a conversation it no longer
# has (probed on claude 2.1.328: its cleanup deletes saved conversations after
# cleanupPeriodDays, 30 by default): one result, before any system/init, with
# no turn run and the requested id named in its error. Only that exact shape
# for the exact id resumed counts; any other failure stays a failure.
MISSING_CONVERSATION = "No conversation found with session ID: "


def _conversation_missing(ev, native) -> bool:
    errors = ev.get("errors")
    return bool(native) and ev.get("is_error") is True and \
        ev.get("subtype") == "error_during_execution" and \
        ev.get("num_turns") == 0 and isinstance(errors, list) and \
        MISSING_CONVERSATION + native in errors


def _result_error(ev):
    errors = ev.get("errors")
    detail = "\n".join(filter(None, map(messages.text, errors))) if isinstance(errors, list) else ""
    subtype = messages.text(ev.get("subtype"))
    fallback = _RESULT_ERRORS.get(subtype)
    if not fallback:
        messages.unknown("result error", subtype)
    return messages.first_text(ev.get("result"), detail, fallback) or "Could not complete the request"


USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens",
              "cache_creation_input_tokens")


def _quota_account():
    """Read only the CLI's non-secret OAuth account metadata.

    Auth status / the turn's initialize reply must separately prove that this
    stored account is the active first-party subscription, not an API provider.
    """
    if any(os.environ.get(key) for key in (
            "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
            "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
            "CLAUDE_CODE_USE_FOUNDRY")):
        return {}
    root = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(service_home(), ".claude")
    if not os.path.exists(os.path.join(root, ".credentials.json")):
        return {}
    path = os.path.join(root, ".config.json")
    if not os.path.exists(path):
        path = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or service_home(),
                            ".claude.json")
    account = quota.read_object(path).get("oauthAccount")
    if not isinstance(account, dict):
        return {}
    key = quota.account_key("anthropic-subscription", account.get("accountUuid"),
                            account.get("organizationUuid"))
    if not key:
        return {}
    return {"key": key, "email": account.get("emailAddress"),
            "organization": account.get("organizationName"),
            "org_id": account.get("organizationUuid")}


_TASK_ENDED = ("completed", "failed", "killed", "stopped")
# Background agents (claude 2.1.336): a background task of one of these types
# is an agent of the CLI's own, running on this engine. Its call (the Agent
# tool, "Task" before it was renamed) may name a model and an effort; every
# message the agent then writes reaches the stream with its task id
# (agent_id), its call (parent_tool_use_id) and the model that answered. Its
# effort reaches no stream message, task notice or control request: the CLI
# records it only on each message of the agent's own transcript.
_AGENT_TASK_TYPES = ("local_agent", "remote_agent", "in_process_teammate")
_AGENT_TOOLS = ("Agent", "Task")
_AGENT_KEEP = 64
_AGENT_RECORD_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_AGENT_EFFORT_WORD = re.compile(r"^[a-z][a-z0-9_-]{0,15}$")
# How much of an agent's transcript one look reads, from its end and then
# from its start: the newest message carrying an effort, else the first.
AGENT_RECORD_CHUNK = 256 * 1024
# The CLI names a project's folder after its path (claude 2.1.336: every
# character but a letter or digit made "-", cut at 200 with a hash after).
_PROJECT_NAME_LIMIT = 200
_PROJECT_SCAN_LIMIT = 5000


def _cli_config_dir() -> str:
    """Where the CLI a turn runs keeps its own state: the runner starts it
    with every CLAUDE_* variable stripped (clean_env) and HOME as this
    process has it, so always ~/.claude."""
    return os.path.join(os.path.expanduser("~"), ".claude")


def _remember(store, key, value) -> None:
    """Keep ``value`` under ``key`` in a bounded, oldest-first dict."""
    store.pop(key, None)
    store[key] = value
    while len(store) > _AGENT_KEEP:
        store.pop(next(iter(store)))


def _agent_folder(root, cwd, native_id) -> str:
    """The folder the CLI keeps a conversation's agent transcripts in: its
    project folder named after the working directory, else whichever project
    folder holds that conversation (a long path, a resolved link)."""
    projects = os.path.join(root, "projects")
    name = re.sub(r"[^a-zA-Z0-9]", "-", cwd or "")
    if name and len(name) <= _PROJECT_NAME_LIMIT:
        folder = os.path.join(projects, name, native_id, "subagents")
        if os.path.isdir(folder):
            return folder
    try:
        with os.scandir(projects) as entries:
            for count, entry in enumerate(entries):
                if count >= _PROJECT_SCAN_LIMIT:
                    break
                folder = os.path.join(entry.path, native_id, "subagents")
                if os.path.isdir(folder):
                    return folder
    except OSError:
        pass
    return ""


def _agent_record(folder, task_id) -> str:
    """An agent's transcript in its conversation's folder, where the CLI
    keeps some under a subfolder of their own."""
    name = "agent-{}.jsonl".format(task_id)
    path = os.path.join(folder, name)
    if os.path.isfile(path):
        return path
    try:
        with os.scandir(folder) as entries:
            subfolders = [entry.path for entry in entries
                          if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return ""
    for sub in subfolders[:_AGENT_KEEP]:
        path = os.path.join(sub, name)
        if os.path.isfile(path):
            return path
    return ""


def _record_effort(path) -> str:
    """The effort on the newest message of an agent's transcript that names
    one, read from its last AGENT_RECORD_CHUNK bytes and, failing that, its
    first: "" when neither says (a message still being written, a message
    longer than the chunk, a record format this reader does not know)."""
    try:
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            starts = [max(0, size - AGENT_RECORD_CHUNK)]
            if starts[0]:
                starts.append(0)
            for start in starts:
                fh.seek(start)
                lines = fh.read(AGENT_RECORD_CHUNK).split(b"\n")
                if start:
                    lines = lines[1:]   # begins mid-line
                for line in (reversed(lines) if start == starts[0] else lines):
                    if b'"effort"' not in line or b'"assistant"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    effort = record.get("effort") if isinstance(record, dict) and \
                        record.get("type") == "assistant" else None
                    if isinstance(effort, str) and _AGENT_EFFORT_WORD.match(effort):
                        return effort
    except OSError:
        pass
    return ""


def _agent_effort(root, cwd, native_id, task_id, known_folder):
    """(the conversation's agent folder, the agent's effort) - each "" when
    the CLI's own files do not say. Runs where places put it, never on the
    event loop."""
    folder = known_folder if known_folder and os.path.isdir(known_folder) else \
        _agent_folder(root, cwd, native_id)
    if not folder:
        return "", ""
    path = _agent_record(folder, task_id)
    return folder, (_record_effort(path) if path else "")


# Our request ids travel on the wire, so they are namespaced rather than
# trusted to be distinct from the CLI's own.
_ID_SQ_PREFIX = "puppy-sq:"
_ID_STOP_PREFIX = "puppy-stop:"
_MODEL_REQUEST_ID = "puppy-models"
_MODEL_OUTPUT_LIMIT = 8 * 1024 * 1024
_MODEL_MESSAGE_LIMIT = 128
# Claude's documented context selector is metadata on a model choice. The
# provider-facing assistant event can omit it even when system/init and the
# picker resolution retain it. Match the capacity syntax, never a model family
# or version, so future catalog names remain opaque to Puppy.
_CONTEXT_SELECTOR_RE = re.compile(r"\[[1-9][0-9]*(?:\.[0-9]+)?[km]\]$", re.I)
_EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max", "ultra")
# Unlisted request spellings the CLI is asked to resolve per catalog read.
MODEL_RESOLVE_LIMIT = 6
_EFFORT_HINTS = {
    "low": "Fastest, minimal reasoning",
    "medium": "Balanced",
    "high": "More reasoning",
    "xhigh": "Extensive reasoning",
    "max": "Maximum reasoning",
    "ultra": "Maximum reasoning with delegation",
}


def _effort_option(value: str) -> dict:
    label = "X-High" if value == "xhigh" else value.replace("_", " ").title()
    return {"value": value, "label": label,
            "hint": _EFFORT_HINTS.get(value, "Claude model effort")}


def _claude_efforts(values=None) -> list:
    options = [{"value": "", "label": "Default", "hint": "Claude model default"}]
    seen = set()
    normalized = []
    for raw in _EFFORT_ORDER[:-1] if values is None else values:
        value = str(raw or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    order = {value: index for index, value in enumerate(_EFFORT_ORDER)}
    normalized.sort(key=lambda value: (order.get(value, len(order)), value))
    for value in normalized:
        options.append(_effort_option(value))
    return options


def _model_aliases(value: str, resolved: str) -> list:
    """Request spellings covered by a named initialize row.

    Claude accepts its documented [1m] selector on aliases and full IDs even
    when the picker lists only the bare name (observed in 2.1.263). These are
    display/capability matches, not permission to rewrite a requested context
    window. Exact picker entries always take precedence over these aliases.
    """
    aliases = []
    for name in (value, resolved):
        if not name:
            continue
        forms = [name]
        selector = _CONTEXT_SELECTOR_RE.search(name)
        if selector is None:
            forms.append(name + "[1m]")
        elif selector.group().lower() == "[1m]":
            forms.append(name[:selector.start()])
        for form in forms:
            if form != value and form not in aliases:
                aliases.append(form)
    return aliases


def parse_model_catalog(models) -> list:
    """Normalize the initialize reply's model picker without guessing IDs."""
    if not isinstance(models, list):
        raise RuntimeError("Claude initialize response did not include models")
    options = []
    seen = set()
    for raw in models[:512]:
        if not isinstance(raw, dict) or not isinstance(raw.get("value"), str):
            continue
        native_value = raw["value"].strip()
        if not native_value:
            continue
        value = "" if native_value == "default" else native_value
        if value in seen:
            continue
        seen.add(value)
        label = str(raw.get("displayName") or native_value).strip()[:120]
        if not value and label.lower().startswith("default"):
            label = "Default"
        description = str(raw.get("description") or "").strip()
        resolved = str(raw.get("resolvedModel") or "").strip()
        hint = description
        if resolved and resolved not in hint:
            hint = "{}{}{}".format(hint, " · " if hint else "", resolved)
        option = {"value": value, "label": label or ("Default" if not value else value),
                  "hint": hint[:240]}
        if resolved:
            # Keep the engine's mapping as data. Model-move detection must not
            # reverse-engineer a changing alias or version from display text.
            option["resolved_model"] = resolved
        levels = raw.get("supportedEffortLevels")
        if raw.get("supportsEffort") is False:
            option["effort_options"] = _claude_efforts([])
        elif isinstance(levels, list):
            option["effort_options"] = _claude_efforts(levels)
        options.append(option)
    if "" not in seen:
        options.insert(0, {
            "value": "", "label": "Default", "hint": "Claude CLI default model",
            "effort_options": _claude_efforts(),
        })
    # A row explicitly resolving to an ID owns that spelling ahead of a
    # context variant inferred from another row. This keeps separate short
    # and extended entries' effort levels distinct, including full-ID picks.
    owners = {option["value"]: option for option in options}
    for option in options:
        if option["value"] and option.get("resolved_model"):
            owners.setdefault(option["resolved_model"], option)
    for option in options:
        if not option["value"]:
            continue
        option["aliases"] = [alias for alias in _model_aliases(
            option["value"], option.get("resolved_model", ""))
            if owners.setdefault(alias, option) is option]
    return options


def _static_model_options() -> list:
    efforts = _claude_efforts()
    return [
        {"value": "", "label": "Default", "hint": "Claude CLI default model",
         "effort_options": efforts},
        {"value": "fable", "label": "Fable", "hint": "Latest Fable - most capable",
         "effort_options": efforts},
        {"value": "opus", "label": "Opus", "hint": "Latest Opus",
         "effort_options": efforts},
        {"value": "sonnet", "label": "Sonnet", "hint": "Latest Sonnet",
         "effort_options": efforts},
        {"value": "haiku", "label": "Haiku", "hint": "Latest Haiku - fast and cheap",
         "effort_options": efforts},
    ]


async def _read_model_catalog(binary: str, model: str = "") -> list:
    """The CLI's picker from a no-turn initialize exchange.

    With ``model`` the CLI is started as a turn would be for that request,
    and its picker then carries a row spelled exactly that way with the
    model it resolves to (observed on 2.1.273: a spelling it knows lands on
    that model's row, an unknown one becomes a row resolving to itself).
    """
    payload = await _model_probe(binary, model)
    return parse_model_catalog(payload.get("models"))


async def _model_probe(binary, model, window=None):
    """Read the picker (None), native usage (0) or usage with an override."""
    argv = [
        binary, "-p", "--output-format", "stream-json",
        "--input-format", "stream-json", "--verbose",
        "--no-session-persistence", "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{}}',
    ]
    if model:
        argv += ["--model", model]
    if window:
        argv += ["--autocompact", str(window)]
    process = await driver_base.start_probe(argv, writable_stdin=True)
    total = 0

    async def control(request_id, request):
        nonlocal total
        body = json.dumps({
            "type": "control_request", "request_id": request_id,
            "request": request,
        }, separators=(",", ":")).encode("utf-8") + b"\n"
        process.stdin.write(body)
        await process.stdin.drain()
        for _ in range(_MODEL_MESSAGE_LIMIT):
            line = await process.stdout.readline()
            if not line:
                raise RuntimeError("Claude exited before reporting its models")
            total += len(line)
            if total > _MODEL_OUTPUT_LIMIT:
                raise RuntimeError("Claude model response is too large")
            try:
                event = json.loads(line)
            except (UnicodeError, ValueError):
                continue
            response = event.get("response") if isinstance(event, dict) and \
                event.get("type") == "control_response" else None
            if not isinstance(response, dict) or \
                    response.get("request_id") != request_id:
                continue
            if response.get("subtype") != "success":
                raise RuntimeError(str(response.get("error") or
                                       "Claude refused model discovery")[:400])
            payload = response.get("response")
            payload = payload if isinstance(payload, dict) else {}
            return payload
        raise RuntimeError("Claude returned too many unrelated model messages")

    try:
        picker = await control(_MODEL_REQUEST_ID, {"subtype": "initialize", "hooks": None})
        if window is None:
            return picker
        if not isinstance(picker.get("models"), list) or not picker["models"]:
            return None
        return await control("puppy-window", {"subtype": "get_context_usage"})
    finally:
        await driver_base.end_probe(process)


def _compaction_window(usage, resolved, ceiling, *, override):
    if not isinstance(usage, dict) or usage.get("model") != resolved:
        return None
    limit = usage.get("maxTokens")
    threshold = usage.get("autoCompactThreshold")
    sources = ("settings",) if override else ("model-default", "settings")
    if usage.get("isAutoCompactEnabled") is not True or \
            usage.get("autocompactSource") not in sources or \
            type(limit) is not int or type(usage.get("rawMaxTokens")) is not int or \
            limit != usage["rawMaxTokens"] or type(threshold) is not int or \
            not 0 < threshold < limit <= ceiling:
        return None
    return limit


# Told to every prompt turn with the node's guidance: the CLI keeps a
# backgrounded command, Monitor wait or backgrounded agent alive until stdin
# closes, so one still running at the final answer holds the session until
# the runner's check (runner.background_check) ends it or its end wakes the
# model. The model can end its own tasks (TaskStop, a kill) before answering.
BACKGROUND_GUIDANCE = (
    "Background tasks still running when you give your final answer (a command "
    "run in the background, a wait on one, a backgrounded agent) hold this "
    "session: the user's next message cannot start until they end, and Puppy, "
    "the app running this session, will ask you whether any of them is still "
    "needed and stop them when none is. Before you answer, stop any server, "
    "watcher or waiter you no longer need, and leave a task running only when "
    "its end should wake you to continue the work. When a task notification "
    "says the user or connected app stopped a foreground Bash command, the "
    "user chose Stop command in Puppy. Leave that command stopped unless "
    "the user asks to run it again.")


def _task_row(item) -> dict:
    """One live background task as the runner and consoles see it; empty for
    ambient housekeeping the CLI hides from user-visible activity. Listing it
    adds the call that started it (``tool_use_id``) once task_started named
    that call."""
    if not isinstance(item, dict) or item.get("ambient") or item.get("skip_transcript"):
        return {}
    task_id = str(item.get("task_id") or "")
    if not task_id:
        return {}
    return {"id": task_id, "type": str(item.get("task_type") or ""),
            "description": str(item.get("description") or "")[:200]}


def _task_notice(ev, by_user=False, by_puppy=False) -> str:
    status = str(ev.get("status") or "")
    summary = str(ev.get("summary") or "").strip()
    if by_user or by_puppy:
        return "Stopped by {}: {}".format(
            "user" if by_user else "Puppy",
            summary or ev.get("task_id") or "unknown task")
    if status == "completed" and summary:
        return summary
    label = "failed" if status == "failed" else \
        "completed" if status == "completed" else "stopped"
    return "Background task {}: {}".format(
        label, summary or ev.get("task_id") or "unknown task")


_MODEL_USAGE_FIELDS = (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens"),
                       ("cache_read_input_tokens", "cacheReadInputTokens"),
                       ("cache_creation_input_tokens", "cacheCreationInputTokens"))


def _model_usage(model_usage) -> dict:
    """The result's per-model breakdown (modelUsage) in the usage vocabulary,
    accumulated over the process, so the last result covers every wake-up of the turn -
    and every model the turn used, its subagents' and background calls'
    included, which the result's own usage (the main loop's) does not."""
    if not isinstance(model_usage, dict):
        return {}
    out = {}
    for model, entry in model_usage.items():
        if not isinstance(entry, dict) or not str(model or "").strip():
            continue
        row = {}
        for target, origin in _MODEL_USAGE_FIELDS:
            value = entry.get(origin)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                row[target] = int(value)
        if not any(row.values()):
            continue
        out[str(model).strip()[:200]] = row
    return out


def _context_window(model_usage, model) -> int:
    """The window of the model this turn ran on, from the result's per-model
    usage map (contextWindow per model id); the only or largest entry when
    the id seen mid-turn is not among them."""
    if not isinstance(model_usage, dict):
        return 0
    windows = {}
    for key, value in model_usage.items():
        if isinstance(value, dict):
            window = value.get("contextWindow")
            if isinstance(window, (int, float)) and not isinstance(window, bool) and window > 0:
                windows[str(key)] = int(window)
    if not windows:
        return 0
    return windows.get(str(model or ""), max(windows.values()))


# Claude Code shows each MCP server's instructions in its system prompt and
# cuts them at 4096 characters (seen on 2.1.332): every Puppy bridge keeps its
# own under this, which tests/mcp_startup_test.py holds them to.
MCP_INSTRUCTIONS_LIMIT = 4000

# The notes Claude Code reads from its working folder and from every folder
# above it up to `/` (probed on 2.1.337: AGENTS.md too, by itself, and each of
# these is skipped by an absolute path in `claudeMdExcludes`, a symlinked
# CLAUDE.md included); the last two belong to a home folder's `.claude`,
# which for the home folder itself is the user's own memory and stays.
NOTES_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md")
NOTES_DOT_FILES = (".claude/CLAUDE.md", ".claude/AGENTS.md", ".claude/rules/**")
_GLOB_SPECIAL = re.compile(r'([\\*?{}\[\]()|+!@"])')


def notes_excludes(folder) -> list:
    """`claudeMdExcludes` for a working folder in Puppy's own storage
    (`driver_base.own_folder`): every notes file over its root. The setting
    takes picomatch globs, so each path is escaped the way Claude Code
    escapes its own."""
    home = os.path.abspath(os.path.expanduser("~"))
    patterns = []
    for above in folder.above:
        literal = _GLOB_SPECIAL.sub(r"\\\1", above.rstrip("/"))
        names = NOTES_FILES if above == home else NOTES_FILES + NOTES_DOT_FILES
        patterns.extend(literal + "/" + name for name in names)
    return patterns


class ClaudeDriver(Driver):
    key = "claude"
    label = "Claude Code"
    binary = "claude"
    uses_stdin_stream = True
    supports_steering = True
    steering_acknowledged = True
    supports_side_questions = True
    background_guidance = BACKGROUND_GUIDANCE
    # its agents' effort is in their own transcripts (background_task_effort)
    reads_task_effort = True
    # Probed on 2.1.332: a 100 s MCP call answered normally; the CLI's own
    # per-call default (MCP_TOOL_TIMEOUT unset) is 1e8 ms.
    mcp_call_limit = 0
    # MCP tools wait behind ToolSearch unless their server says alwaysLoad
    # (probed on 2.1.332: only such a server's tools reach the API request)
    defers_mcp_tools = True
    dynamic_model_options = True
    supports_context_window = True
    release_source = {"kind": "npm", "package": "@anthropic-ai/claude-code"}
    upgrade_source = {"kind": "self", "args": ["update"]}

    def permission_options(self):
        return [
            {"value": "auto", "label": "Auto", "hint": "Standard rules - asks for risky actions (interactive approvals)"},
            {"value": "acceptEdits", "label": "Accept edits", "hint": "File edits auto-approved, still asks for commands"},
            {"value": "plan", "label": "Plan", "hint": "Read-only planning mode"},
            {"value": "manual", "label": "Ask everything", "hint": "Every tool use needs approval"},
            {"value": "dontAsk", "label": "Don't ask", "hint": "Skips prompts; disallowed actions are denied"},
            {"value": "bypassPermissions", "label": "Bypass all", "hint": "No permission checks at all - dangerous"},
        ]

    def default_permission(self) -> str:
        return "auto"

    def _fallback_model_options(self):
        # Stable family aliases remain useful on older CLIs which predate the
        # initialize catalog. A successful discovery replaces this whole list.
        return _static_model_options()

    async def _discover_model_options(self, force: bool):
        binary = self.resolved_binary()
        if not binary:
            raise RuntimeError("Claude binary not found")
        return driver_base.ModelCatalogResult(
            await _read_model_catalog(binary), source="engine")

    async def _probe_context_window(self, binary, model, tokens):
        # 2.1.346: --model also creates synthetic picker rows for arbitrary
        # names. Only accept a resolution already in the engine's picker.
        # get_context_usage reports the clamped auto-compact window, not
        # native capacity. Check two distinct sizes so an ignored flag or an
        # existing user setting can never pass as working support. None of the
        # readings needs another's answer, and each takes a second or more: a
        # prompt waiting for its size has all three taken side by side.
        readings = [_read_model_catalog(binary), _model_probe(binary, model, 1000000)]
        if tokens and tokens != 1000000:
            readings.append(_model_probe(binary, model, tokens))
        answers = await asyncio.gather(*readings, return_exceptions=True)
        for answer in answers:
            if isinstance(answer, BaseException):
                raise answer
        rows, upper = answers[:2]
        # With no --model the configured model can differ from the
        # picker's default. Both readings must name the same listed model.
        known = {row["resolved_model"] for row in rows if row.get("resolved_model")}
        resolved = None
        if model:
            row = self.model_option(model, rows) or self.model_option(model, self._model_catalog_state().options)
            resolved = (row or {}).get("resolved_model")
        if model and resolved not in known:
            return None
        if not upper or upper.get("model") not in known:
            return None
        resolved = resolved or upper["model"]
        maximum = _compaction_window(upper, resolved, 1000000, override=True)
        if maximum is None:
            return None
        size = tokens if tokens and tokens != maximum else 100000
        if size >= maximum:
            return None
        native = None
        if len(answers) > 2 and size == tokens:
            lower = answers[2]
        elif tokens:
            lower = await _model_probe(binary, model, size)
        else:
            # Only the picker needs a reading without --autocompact. Run it
            # alongside the second check. A failed reading gives no label.
            lower, native = await asyncio.gather(
                _model_probe(binary, model, size), _model_probe(binary, model, 0),
                return_exceptions=True)
        if _compaction_window(lower, resolved, size, override=True) != size:
            return None
        offer = {"kind": "compaction", "minimum": 100000,
                 "maximum": maximum, "suggested": 600000}
        default = _compaction_window(native, resolved, maximum, override=False)
        if default is not None:
            offer.update(default_tokens=default, default_compact_at=native["autoCompactThreshold"])
        return offer

    def window_proof_paths(self) -> list:
        # the account decides the models, the user's settings the window. The
        # CLI's own state file is left out: it is rewritten by every turn.
        return [os.path.join(_cli_config_dir(), name) for name in
                ("settings.json", "settings.local.json", ".credentials.json")]

    async def cover_model_spellings(self, spellings) -> None:
        """Ask the CLI which listed model each unlisted spelling names.

        The picker spells a model as it was last requested, so a saved
        default such as ``fable[1m]`` can be absent from a list that names
        the same model ``claude-fable-5-1[1m]``. Puppy never guesses that
        family from the text: the CLI started with ``--model <spelling>``
        reports the spelling's resolved model in its own picker, and only a
        spelling resolving to a model the catalog already lists becomes that
        row's alias. Each spelling is asked once per catalog, at most
        ``MODEL_RESOLVE_LIMIT`` per read, under the catalog's own lock.
        """
        state = self._model_catalog_state()
        if not state.options:
            return
        wanted = []
        for raw in spellings or ():
            spelling = str(raw or "").strip()
            if spelling and spelling not in wanted and \
                    spelling not in state.spelling_attempts and \
                    self.model_option(spelling, state.options) is None:
                wanted.append(spelling)
        if not wanted:
            return
        binary = self.resolved_binary()
        if not binary:
            return
        async with state.lock():
            for spelling in wanted[:MODEL_RESOLVE_LIMIT]:
                if not state.options or spelling in state.spelling_attempts or \
                        self.model_option(spelling, state.options) is not None:
                    continue
                if driver_base.cli_upgrade.is_running(self.key):
                    return
                state.spelling_attempts.add(spelling)
                try:
                    rows = await asyncio.wait_for(
                        _read_model_catalog(binary, model=spelling),
                        timeout=self.model_catalog_timeout(False))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.info("claude could not resolve model %r: %s", spelling, exc)
                    continue
                echo = next((row for row in rows
                             if row["value"].casefold() == spelling.casefold()), None)
                resolved = str((echo or {}).get("resolved_model") or "")
                if not resolved:
                    log.info("claude did not resolve model %r", spelling)
                elif state.learn_spelling(spelling, resolved):
                    log.info("claude resolves model %r to %s", spelling, resolved)
                else:
                    log.info("claude resolves model %r to unlisted %s", spelling, resolved)

    def effort_options(self):
        seen = {}
        for model in self.model_options():
            for option in model.get("effort_options") or []:
                if isinstance(option, dict) and isinstance(option.get("value"), str):
                    seen.setdefault(option["value"], dict(option))
        if len(seen) <= 1:
            return _claude_efforts()
        order = {value: index for index, value in enumerate(("",) + _EFFORT_ORDER)}
        return sorted(seen.values(), key=lambda item: (
            order.get(item["value"], len(order)), item["value"]))

    @staticmethod
    def _reported_model_forms(value: str) -> set:
        """Comparable forms of a Claude-reported model id.

        Claude Code may keep a capacity selector in its picker/system model
        while stripping it from the provider-facing assistant model. Nothing
        else is parsed: family names and version components remain opaque.
        """
        value = str(value or "").strip()
        if not value:
            return set()
        without_selector = _CONTEXT_SELECTOR_RE.sub("", value)
        return {value, without_selector}

    def models_equivalent(self, first: str, second: str, ctx=None) -> bool:
        return bool(self._reported_model_forms(first) &
                    self._reported_model_forms(second))

    def model_request_matches(self, requested: str, reported: str, ctx=None) -> bool:
        requested = str(requested or "").strip()
        if not requested:
            return True
        options = ctx.get("model_options") if isinstance(ctx, dict) else None
        if not isinstance(options, list):
            options = self.model_options()
        # Values are engine-owned and normally compared exactly. The casefold
        # fallback retains the CLI's long-standing case-insensitive aliases
        # without making provider-specific ids case-insensitive generally.
        option = self.model_option(requested, options)
        if option is None:
            folded = requested.casefold()
            option = next((item for item in options
                           if isinstance(item, dict) and
                           str(item.get("value") or "").casefold() == folded), None)
        resolved = str((option or {}).get("resolved_model") or "").strip()
        if resolved:
            return self.models_equivalent(resolved, reported, ctx)
        # Older CLIs and explicit full ids may not have a catalog row. Retain
        # the generic short-alias behavior, but compare forms after removing
        # only Claude's documented capacity selector.
        requested_forms = self._reported_model_forms(requested)
        reported_forms = self._reported_model_forms(reported)
        return any(left.casefold() in right.casefold()
                   for left in requested_forms for right in reported_forms)

    def _served_model(self, ctx, model) -> list:
        """One report of the model answering the main conversation, or none
        when it is the model already reported. The CLI's own words for a
        switch to it (system/model_fallback) ride along as the report's note."""
        model = str(model or "").strip()
        if not model or model == "<synthetic>":
            return []
        switch = ctx.get("model_switch")
        switched = switch and (self.models_equivalent(switch["model"], model, ctx) or
                               self.model_request_matches(switch["model"], model, ctx))
        if not switched and self.models_equivalent(model, ctx.get("model_seen"), ctx):
            return []
        ctx["model_seen"] = model
        action = {"a": "model", "model": model}
        if switched:
            ctx.pop("model_switch", None)
            action["note"] = switch["note"]
        return [action]

    def tool_options(self):
        return [
            {"value": "compact", "label": "Compact context",
             "hint": "Summarize the conversation so far into a shorter context"},
            {"value": "undo", "label": "Undo last turn",
             "hint": "Revert the engine's context to before your last prompt; "
                     "Puppy's transcript and files stay unchanged"},
        ]

    def tool_plan(self, tool, session, turns):
        """Verified against claude 2.1.258. Compaction is the ordinary
        stream-json turn whose user message is the local command "/compact".
        Undo cannot run on its own in print mode: the NEXT prompt resumes with
        --resume-session-at <last message of the turn before the dropped one>
        --resume-drops-turn <dropped prompt uuid>, which appends that prompt
        under the earlier message and leaves the dropped turn orphaned in the
        transcript for every later plain resume. Headless file rewinding is
        not enabled, so files stay as they are."""
        if tool == "compact":
            return {"run": True, "params": {}}
        if tool != "undo":
            raise ToolUnavailable("{} does not support {}".format(self.label, tool))
        if driver_base.undo_state_get(session.get("id")):
            raise ToolUnavailable(
                "The last undo is still pending - send a prompt before undoing again")
        last = turns[0] if turns else None
        if last is None:
            raise ToolUnavailable("Nothing to undo yet - this session has not run a turn")
        if last.get("kind") != "prompt":
            raise ToolUnavailable(
                "The last thing that ran was a {}, which cannot be undone".format(
                    "compaction" if last.get("tool") == "compact" else "session tool"))
        result = last.get("result") or {}
        native = str(session.get("native_session_id") or "")
        if not result:
            raise ToolUnavailable("The last turn did not finish, so it cannot be undone")
        if not result.get("native_prompt_id") or \
                str(result.get("native_session_id") or "") != native:
            raise ToolUnavailable(
                "The last turn predates undo support here and cannot be undone")
        previous = (turns[1].get("result") or {}) if len(turns) > 1 else {}
        resume_at = str(previous.get("native_tail_id") or "")
        if not resume_at or str(previous.get("native_session_id") or "") != native:
            raise ToolUnavailable("Only turns after the first can be undone")
        return {
            "run": False,
            "state": {"engine": self.key, "resume_at": resume_at,
                      "drops": str(result["native_prompt_id"])},
            "text": "Engine context reverted: the next prompt continues from before "
                    "the last turn (Puppy's transcript and files are unchanged)",
            "restore_text": str(last.get("text") or ""),
        }

    @staticmethod
    def _turn_text(prompt, tool):
        return "/compact" if driver_base.tool_name(tool) == "compact" else prompt

    def build_cmd(self, session, first_turn, prompt, pinned_id, browser_mcp=None,
                  system_prompt="", terminal_mcp=None, vnc_mcp=None,
                  spawn_mcp=None, session_mcp=None, task_mcp=None,
                  files_mcp=None, preview_mcp=None, tool=None, engines_mcp=None):
        tool_kind = driver_base.tool_name(tool)
        argv = [self.binary, "-p",
                "--output-format", "stream-json",
                "--input-format", "stream-json",
                "--include-partial-messages",
                "--replay-user-messages",
                "--verbose",
                "--permission-mode", session.get("permission_mode") or self.default_permission(),
                "--permission-prompt-tool", "stdio"]
        if not tool_kind and session.get("_verified_context_window"):
            argv += ["--autocompact", str(session["_verified_context_window"])]
        # a folder in Puppy's own storage reads its own notes, never those
        # of the project that storage happens to sit in (own_folder)
        folder = driver_base.own_folder(session.get("cwd"))
        if folder:
            argv += ["--settings", json.dumps({"claudeMdExcludes": notes_excludes(folder)},
                                              ensure_ascii=False, separators=(",", ":"))]
        # a tool turn only ever addresses the existing native conversation:
        # no agent bridges, no guidance, and never a fresh session
        mcps = [] if tool_kind else \
            [item for item in (browser_mcp, terminal_mcp, vnc_mcp, spawn_mcp,
                               session_mcp, task_mcp, files_mcp, preview_mcp, engines_mcp) if item]
        if mcps:
            mcp_config = {"mcpServers": {item["name"]: dict({
                "type": "stdio", "command": item["command"],
                "args": list(item.get("args") or []),
                "env": self.mcp_env(item, session),
            # a tool set this session uses loads up front, sparing the model
            # a tool search before its first call every turn (tool_loading)
            }, **({"alwaysLoad": True} if item.get("always_load") else {}))
                for item in mcps}}
            argv += ["--mcp-config", json.dumps(mcp_config, separators=(",", ":"))]
            # Tools that only look are allowed up front: in auto mode the CLI
            # otherwise asks its safety model before every call - probed on
            # 2.1.332, 0.34-0.67 s a call in a short conversation, a 6.5 s
            # median in long ones - and then runs them at once. Actions still
            # take whatever the session's permission mode decides.
            allowed = ["mcp__{}__{}".format(item["name"], tool) for item in mcps
                       for tool in item.get("read_only_tools") or ()]
            if allowed:
                argv += ["--allowedTools", ",".join(allowed)]
        guidance = [] if tool_kind else [str(system_prompt or "").strip()]
        # Claude Code already shows the server instructions. Append only
        # the editable policy for each bridge present on this turn.
        guidance.extend(str(item.get("engine_guidance") or "").strip() for item in mcps)
        guidance = "\n\n".join(part for part in guidance if part)
        if guidance:
            # Additive: preserve any system prompt the user or CLI already
            # supplies while making both configured layers model-visible.
            argv += ["--append-system-prompt", guidance]
        native = session.get("native_session_id") or ""
        if tool_kind:
            argv += ["--resume", native]
        elif first_turn or not native:
            argv += ["--session-id", pinned_id]
        else:
            argv += ["--resume", native]
            pending = driver_base.undo_state_get(session.get("id"))
            if pending.get("engine") == self.key and \
                    pending.get("native_session_id") == native and \
                    pending.get("resume_at") and pending.get("drops"):
                argv += ["--resume-session-at", str(pending["resume_at"]),
                         "--resume-drops-turn", str(pending["drops"])]
        model = (session.get("model") or "").strip()
        if model:
            argv += ["--model", model]
        effort = (session.get("effort") or "").strip()
        if effort:
            argv += ["--effort", effort]
        return argv

    def build_env(self, session, first_turn, prompt, pinned_id, browser_mcp=None,
                  system_prompt="", terminal_mcp=None, vnc_mcp=None,
                  spawn_mcp=None, session_mcp=None, task_mcp=None,
                  files_mcp=None, preview_mcp=None, tool=None, engines_mcp=None):
        # Claude normally refuses bypassPermissions when its effective user is
        # root. The vendor's sandbox marker is deliberately turn-scoped: the
        # runner starts every turn with clean_env(), then calls this method for
        # the freshly spawned process. Changing modes therefore removes or
        # restores the marker on the very next turn without persistent state.
        mode = session.get("permission_mode") or self.default_permission()
        if mode == "bypassPermissions" and getattr(os, "geteuid", lambda: -1)() == 0:
            return {"IS_SANDBOX": "1"}
        return {}

    def initial_stdin(self, session, prompt, tool=None):
        return [
            {"type": "control_request", "request_id": "init_1",
             "request": {"subtype": "initialize", "hooks": None}},
            {"type": "user", "message": {"role": "user",
             "content": [{"type": "text", "text": self._turn_text(prompt, tool)}]}},
        ]

    def turn_context(self, session, first_turn, prompt, pinned_id,
                     browser_mcp=None, system_prompt="", terminal_mcp=None,
                     vnc_mcp=None, spawn_mcp=None, session_mcp=None, task_mcp=None,
                     files_mcp=None, preview_mcp=None, tool=None, engines_mcp=None):
        # --replay-user-messages gives a protocol-level acknowledgement for
        # each text message accepted from stdin. Do not expose steering until
        # the original prompt itself has been replayed, and retain the exact
        # FIFO identities needed to correlate later replays without putting a
        # Puppy request id into model-visible text.
        return {
            "quota_account": _quota_account(),
            "quota_identity": None,
            "initial_prompt": self._turn_text(prompt, tool),
            "initial_user_replayed": False,
            "pending_steers": [],
            "tool": driver_base.tool_name(tool),
            # the native conversation build_cmd resumes ("" for a fresh one),
            # and whether the CLI got as far as loading it (its system/init)
            "resuming": (session.get("native_session_id") or "") if
                        (driver_base.tool_name(tool) or not first_turn) else "",
            "init_seen": False,
            # transcript identities a later undo needs: this turn's prompt and
            # its last chain entry (user/assistant/compaction messages carry
            # the uuid the CLI persists; results do not)
            "native_session_id": "",
            "prompt_uuid": "",
            "tail_uuid": "",
            "compacted": False,
            # the last API request's prompt size: what the model actually held
            "context_used": None,
            # a local command (compaction) acknowledges the request through its
            # replayed output rather than a replay of the "/compact" text
            "local_command_seen": False,
            # the initialize control_response: proof that the control channel
            # itself is live, which is what a side question rides on. The
            # user-message replay proves only that the query accepts prompts.
            "control_ready": False,
            # A turn's initialize mapping is authoritative for its own alias.
            # Start with last-known-good so an older CLI that omits the list
            # still benefits without coupling concurrent turns to later ingest.
            "model_options": self.model_options(),
            # background work the CLI still owns: REPLACE semantics from
            # background_tasks_changed, task edges as the fallback
            "background_tasks": [],
            # the call that started each task, by task id: only task_started
            # names it, the CLI's own task list does not
            "task_calls": {},
            # Pending Bash calls. Only a native foreground task_started
            # supplies a handle that can be stopped independently.
            "shell_calls": {},
            # background agents: the model and effort each agent's call named,
            # by call; the model each agent's own messages answer on, by task
            # id and by call; where the CLI keeps their transcripts (a look
            # at it says their effort) and from which working directory
            "agent_requests": {},
            "agent_models": {},
            "agent_call_models": {},
            "agent_folder": "",
            "cwd": str(session.get("cwd") or ""),
            # wake-up queries for tasks of a PREVIOUS process run ahead of our
            # own request; their results are folded, never taken as ours
            "stale_wakeups": 0,
            # every result of this process adds to the prompt's totals
            "folded_usage": {},
            "folded_turns": None,
            "wakeups": 0,
        }

    @staticmethod
    def _request_acknowledged(ctx) -> bool:
        return bool(ctx.get("initial_user_replayed") or ctx.get("compacted") or
                    ctx.get("local_command_seen"))

    def _task_details(self, ctx, row) -> dict:
        """A live task row with what this turn knows about it: the call that
        started it, and for an agent this engine's key with the model it
        answers on (its own messages', else the one its call named) and the
        effort its call named."""
        row = dict(row)
        calls = ctx.get("task_calls") or {}
        if row.get("id") in calls and not row.get("tool_use_id"):
            row["tool_use_id"] = calls[row["id"]]
        call = str(row.get("tool_use_id") or "")
        asked = (ctx.get("agent_requests") or {}).get(call) or {}
        model = (ctx.get("agent_models") or {}).get(row.get("id")) or \
            (ctx.get("agent_call_models") or {}).get(call) or asked.get("model") or ""
        if row.get("type") in _AGENT_TASK_TYPES or model or asked:
            row["engine"] = self.key
            if model:
                row["model"] = model
            if asked.get("effort") and not row.get("effort"):
                row["effort"] = asked["effort"]
        return row

    @staticmethod
    def _note_agent_request(ctx, block) -> bool:
        """The model and effort an Agent call names for the agent it starts
        (neither when it leaves them to the CLI; a fork runs as its caller).
        True when there was anything to note."""
        if block.get("name") not in _AGENT_TOOLS or not block.get("id"):
            return False
        args = block.get("input") if isinstance(block.get("input"), dict) else {}
        if args.get("subagent_type") == "fork":
            return False
        asked = {}
        model = args.get("model")
        if isinstance(model, str) and model.strip() and \
                model.strip().lower() not in ("inherit", "default"):
            asked["model"] = model.strip()[:200]
        effort = args.get("effort")
        if isinstance(effort, str) and _AGENT_EFFORT_WORD.match(effort.strip()):
            asked["effort"] = effort.strip()
        if not asked:
            return False
        _remember(ctx.setdefault("agent_requests", {}), str(block["id"])[:200], asked)
        return True

    @staticmethod
    def _note_agent_model(ctx, ev, model) -> bool:
        """An agent's own message names the model answering it: kept by the
        agent's task id and by the call that started it. True when that
        changed what this turn knew."""
        model = str(model or "").strip()[:200]
        if not model or model == "<synthetic>":
            return False
        changed = False
        for key, store in ((ev.get("agent_id"), "agent_models"),
                           (ev.get("parent_tool_use_id"), "agent_call_models")):
            key = str(key or "")[:200]
            known = ctx.setdefault(store, {})
            if key and known.get(key) != model:
                _remember(known, key, model)
                changed = True
        return changed

    async def background_task_effort(self, ctx, task) -> str:
        """An agent's effort from the CLI's own transcript of it, which names
        it on every message (claude 2.1.336:
        <config>/projects/<project>/<conversation>/subagents/agent-<id>.jsonl);
        nothing the CLI streams carries it. Read through places, a look at a
        few hundred kilobytes; "" until the agent has answered once."""
        task_id = str(task.get("id") or "")
        native = str(ctx.get("native_session_id") or ctx.get("resuming") or "")
        if not (_AGENT_RECORD_ID.match(task_id) and _AGENT_RECORD_ID.match(native)):
            return ""
        from puppy import places     # which needs the data path: never at import
        root = _cli_config_dir()
        try:
            folder, effort = await places.ask(
                root, _agent_effort, root, str(ctx.get("cwd") or ""), native, task_id,
                str(ctx.get("agent_folder") or ""))
        except OSError:
            return ""
        if folder:
            ctx["agent_folder"] = folder
        return effort

    @staticmethod
    def _stoppable_calls(ctx):
        return {"a": "stoppable_calls", "calls": {
            call: task for call, task in ctx["shell_calls"].items() if task}}

    def _forget_shell_tasks(self, ctx, task_ids) -> list:
        calls = ctx.get("shell_calls") or {}
        retired = [call for call, task in calls.items() if task and task in task_ids]
        for call in retired:
            del calls[call]
        return [self._stoppable_calls(ctx)] if retired else []

    def _set_tasks(self, ctx, tasks) -> list:
        tasks = [self._task_details(ctx, row) for row in tasks]
        if tasks == list(ctx.get("background_tasks") or []):
            return []
        ctx["background_tasks"] = tasks
        acts = self._forget_shell_tasks(ctx, {task["id"] for task in tasks})
        return acts + [{"a": "background_tasks", "tasks": [dict(row) for row in tasks]}]

    def _drop_task(self, ctx, task_id) -> list:
        task_id = str(task_id or "")
        acts = self._forget_shell_tasks(ctx, {task_id})
        return acts + self._set_tasks(ctx, [row for row in (ctx.get("background_tasks") or [])
                                            if row.get("id") != task_id])

    def approval_payload(self, request_id, behavior, original_input, message="",
                         updated_permissions=None, request=None, answers=None):
        if behavior == "allow":
            resp = {"behavior": "allow", "updatedInput": original_input or {}}
            if answers is not None and isinstance(request, dict) and \
                    request.get("kind") == "question":
                # the person's answers, keyed the way the CLI reads them
                resp["updatedInput"] = questions.reply_input(
                    original_input, request.get("questions"), answers)
            if updated_permissions:
                resp["updatedPermissions"] = updated_permissions
        else:
            resp = {"behavior": "deny", "message": message or "Denied by user"}
        return {"type": "control_response",
                "response": {"subtype": "success", "request_id": request_id, "response": resp}}

    def interrupt_payload(self, session=None, ctx=None):
        return {"type": "control_request", "request_id": "int_1",
                "request": {"subtype": "interrupt"}}

    def steer_payload(self, session, ctx, text, request_id):
        # stream-json input remains open for the whole invocation. Additional
        # user messages are incorporated by the active query at its next safe
        # processing boundary; no separate turn or session is created.
        if not self.steer_ready(session, ctx):
            return None
        ctx.setdefault("pending_steers", []).append({
            "request_id": request_id, "text": text,
        })
        return {"type": "user", "message": {"role": "user",
                "content": [{"type": "text", "text": text}]}}

    def steer_ready(self, session, ctx):
        # A pipe drain proves only that bytes reached the CLI process. Its
        # replay of the original user message proves that the live query has
        # actually accepted stream input and can receive additional guidance.
        return bool(ctx.get("initial_user_replayed")) and not ctx.get("tool")

    def side_question_payload(self, session, ctx, question, history, request_id):
        # A control_request, not a user message: the CLI answers it from a
        # one-shot tool-less fork of the same context and never shows it to
        # the running turn. Only answered exchanges are replayed, so a thread
        # never carries a placeholder forward as if the model had said it.
        if not self.side_question_ready(session, ctx):
            return None
        request = {"subtype": "side_question", "question": question}
        rows = []
        for item in history or []:
            row = {"question": str(item.get("question") or ""),
                   "response": str(item.get("response") or "")}
            if not row["question"] or not row["response"]:
                continue
            notice = str(item.get("fallback_notice") or "")
            if notice:
                row["fallback_notice"] = notice
            rows.append(row)
        if rows:
            request["history"] = rows
        return {"type": "control_request",
                "request_id": _ID_SQ_PREFIX + request_id, "request": request}

    def side_question_cancel_payload(self, session, ctx, request_id):
        return {"type": "control_cancel_request",
                "request_id": _ID_SQ_PREFIX + request_id}

    def side_question_ready(self, session, ctx):
        # The initialize reply is the control channel's own acknowledgement.
        # A tool turn addresses the native conversation with no live query to
        # fork, so it is never offered one.
        return bool(ctx.get("control_ready")) and not ctx.get("tool")

    def stop_task_payload(self, session, ctx, task_id, request_id, by_user=True):
        # One task of the live set, by the CLI's own id. The id is kept so its
        # ending reads as the person's stop (or Puppy's, ending a wait)
        # rather than the engine's.
        if not self.stop_task_ready(session, ctx):
            return None
        task_id = str(task_id)
        if by_user:
            ctx.setdefault("user_stops", set()).add(task_id)
            (ctx.get("puppy_stops") or set()).discard(task_id)
        elif task_id not in (ctx.get("user_stops") or ()):
            ctx.setdefault("puppy_stops", set()).add(task_id)
        return {"type": "control_request",
                "request_id": _ID_STOP_PREFIX + request_id,
                "request": {"subtype": "stop_task", "task_id": str(task_id)}}

    def stop_task_ready(self, session, ctx):
        return bool(ctx.get("control_ready")) and not ctx.get("tool")

    def parse_line(self, line, ctx):
        try:
            ev = json.loads(line)
        except Exception:
            return []
        if not isinstance(ev, dict):
            return []
        t = ev.get("type")

        if t == "stream_event":
            inner = ev.get("event") or {}
            it = inner.get("type")
            if it == "content_block_delta":
                delta = inner.get("delta") or {}
                if delta.get("type") == "text_delta":
                    return [{"a": "transient", "msg": {"type": "delta", "block": "text",
                                                      "text": delta.get("text", "")}}]
                if delta.get("type") == "thinking_delta":
                    return [{"a": "transient", "msg": {"type": "delta", "block": "thinking",
                                                      "text": delta.get("thinking", "")}}]
            elif it == "content_block_start":
                blk = (inner.get("content_block") or {})
                if blk.get("type") == "tool_use":
                    return [{"a": "transient", "msg": {"type": "status",
                                                      "text": f"Using {blk.get('name', 'tool')}..."}}]
            return []

        if t == "system":
            sub = ev.get("subtype")
            if sub == "control_request_progress":
                # the only long-running client request we make; other ids are
                # not ours to interpret
                rid = str(ev.get("request_id") or "")
                if not rid.startswith(_ID_SQ_PREFIX):
                    return []
                return [{"a": "side_question_progress",
                         "request_id": rid[len(_ID_SQ_PREFIX):],
                         "status": str(ev.get("status") or ""),
                         "attempt": ev.get("attempt"),
                         "max_retries": ev.get("max_retries"),
                         "retry_delay_ms": ev.get("retry_delay_ms")}]
            if sub == "init":
                ctx["init_seen"] = True
                ctx["native_session_id"] = str(ev.get("session_id") or "")
                acts = [{"a": "native_id", "id": ev.get("session_id", "")},
                        {"a": "transient", "msg": {"type": "turn_init",
                                                   "model": ev.get("model", ""),
                                                   "tools": len(ev.get("tools") or [])}}]
                acts.extend(self._served_model(ctx, ev.get("model")))
                return acts
            if sub in ("model_fallback", "model_consent_fallback"):
                # The CLI moved the conversation to another model (claude
                # 2.1.283's SDK schema: availability or a consent gate, with
                # fallback_model and its own readable content). The move
                # counts once that model answers; until then only its wording
                # is kept, for the report of that model.
                model = messages.text(ev.get("fallback_model"))
                note = messages.text(ev.get("content"))
                if model and note:
                    ctx["model_switch"] = {"model": model, "note": note}
                return []
            if sub == "status":
                code = messages.text(ev.get("status"))
                status = {"requesting": "Requesting", "compacting": "Compacting context", "": ""}.get(code)
                if status is None:
                    messages.unknown("activity status", code)
                    status = "Working…"
                actions = [{"a": "transient", "msg": {"type": "status", "text": status}}]
                if code == "compacting" and not ctx.get("compacting"):
                    # the start of the card its compact_boundary completes;
                    # in a Tools compaction the runner's own start row is it
                    ctx["compacting"] = True
                    actions.insert(0, {"a": "event", "kind": "info", "data": {
                        "subtype": "compact_start", "trigger": _compact_trigger(ctx),
                        "text": "Compacting context"}})
                return actions
            if sub == "api_retry":
                return [{"a": "transient", "msg": {"type": "status", "text": _retry_status(ev)}}]
            if sub == "notification":
                tone = {"error": "bad", "warning": "warn", "success": "ok"}.get(messages.text(ev.get("color")), "info")
                return messages.actions(ctx, messages.notice(ev.get("text"), tone))
            if sub == "informational":
                text = messages.text(ev.get("content"))
                if not text:
                    return []
                if ev.get("level") == "info":
                    return [{"a": "event", "kind": "info", "data": {"subtype": "engine_info", "text": text}}]
                tone = "warn" if ev.get("level") in ("warning", "suggestion") or ev.get("prevent_continuation") is True else "info"
                return messages.actions(ctx, messages.notice(text, tone))
            if sub == "thinking_tokens":
                return [{"a": "transient", "msg": {"type": "thinking_tokens",
                                                   "tokens": ev.get("estimated_tokens", 0)}}]
            if sub == "compact_boundary":
                ctx["compacted"] = True
                ctx["compacting"] = False
                if ev.get("uuid"):
                    ctx["tail_uuid"] = str(ev["uuid"])
                meta = ev.get("compact_metadata") if isinstance(
                    ev.get("compact_metadata"), dict) else {}
                pre = meta.get("pre_tokens")
                data = {"subtype": "compact", "trigger": _compact_trigger(ctx),
                        "text": "Context compacted"}
                if isinstance(pre, (int, float)) and not isinstance(pre, bool) and pre > 0:
                    data["text"] += " · {:,} tokens before".format(int(pre))
                    data["pre_tokens"] = int(pre)
                return [{"a": "event", "kind": "info", "data": data}]
            if sub == "background_tasks_changed":
                rows = [_task_row(item) for item in (ev.get("tasks") or [])]
                return self._set_tasks(ctx, [row for row in rows if row])
            if sub == "task_started":
                row = _task_row(ev)
                call = ev.get("tool_use_id")
                if row and isinstance(call, str) and call:
                    # recorded for any task: a foreground command the CLI
                    # moves to the background later keeps its call
                    known = ctx.setdefault("task_calls", {}).setdefault(row["id"], call[:200])
                    if known != call[:200]:
                        # Conflicting ids cannot safely address a command.
                        return self._forget_shell_tasks(ctx, {row["id"]})
                listed = list(ctx.get("background_tasks") or [])
                if row and isinstance(ev.get("task_id"), str) and row["type"] == "local_bash" and \
                        ev.get("is_backgrounded") is False and isinstance(call, str) and \
                        ctx.get("shell_calls", {}).get(call) == "" and \
                        all(item.get("id") != row["id"] for item in listed):
                    ctx["shell_calls"][call] = row["id"]
                    return [self._stoppable_calls(ctx)]
                if row and ev.get("is_backgrounded") and all(
                        item.get("id") != row["id"] for item in listed):
                    return self._set_tasks(ctx, listed + [row])
                if row:
                    # already listed by background_tasks_changed: name its call
                    return self._set_tasks(ctx, listed)
                return []
            if sub == "task_updated":
                patch = ev.get("patch") if isinstance(ev.get("patch"), dict) else {}
                if patch.get("status") in _TASK_ENDED:
                    return self._drop_task(ctx, ev.get("task_id"))
                return []
            if sub == "task_notification":
                acts = self._drop_task(ctx, ev.get("task_id"))
                if not self._request_acknowledged(ctx):
                    # a task of the previous process, reported before our own
                    # request: the CLI wakes the model for it ahead of the prompt
                    ctx["stale_wakeups"] = int(ctx.get("stale_wakeups") or 0) + 1
                    return acts
                if ev.get("skip_transcript") or ev.get("ambient"):
                    return acts
                task_id = str(ev.get("task_id") or "")
                # a task the person stopped from the console says so, and
                # one Puppy stopped as it ended the wait on it
                stopped = ev.get("status") in ("killed", "stopped")
                by_user = stopped and task_id in (ctx.get("user_stops") or ())
                by_puppy = stopped and not by_user and \
                    task_id in (ctx.get("puppy_stops") or ())
                data = {
                    "subtype": "task", "status": str(ev.get("status") or ""),
                    "task_id": task_id,
                    "text": _task_notice(ev, by_user, by_puppy)}
                if by_user:
                    data["by_user"] = True
                elif by_puppy:
                    data["by_puppy"] = True
                # Native provenance, when supplied: never guess a tool from
                # its command or task description. Some notices have no tool.
                if ev.get("tool_use_id"):
                    data["tool_use_id"] = str(ev["tool_use_id"])
                acts.append({"a": "event", "kind": "info", "data": data})
                return acts
            return []

        if t == "assistant":
            acts = []
            if ev.get("uuid"):
                ctx["tail_uuid"] = str(ev["uuid"])
            msg = ev.get("message") or {}
            if msg.get("model") == "<synthetic>":
                # The CLI speaks in the model's place: an API error (the
                # wrapper carries is_api_error_message/error) or a local
                # notice. Neither is a model move nor a request the model
                # held, and an error is reported as one.
                if ev.get("is_api_error_message") or ev.get("error"):
                    text = "\n".join(
                        blk.get("text") for blk in msg.get("content") or []
                        if isinstance(blk, dict) and blk.get("type") == "text"
                        and blk.get("text")).strip()
                    if text:
                        acts.append({"a": "event", "kind": "error", "data": {
                            "subtype": "engine_api_error",
                            "code": str(ev.get("error") or ""),
                            "text": text}})
                return acts
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
            if usage:
                ctx["context_used"] = sum(
                    int(usage.get(k) or 0) for k in
                    ("input_tokens", "cache_read_input_tokens",
                     "cache_creation_input_tokens", "output_tokens"))
            # Per-response model id: catches a mid-turn fallback. Only the
            # main conversation's - a subagent answers on its own model inside
            # its tool call (parent_tool_use_id names that call), which is
            # exactly how the CLI tells its own served model apart.
            if not ev.get("parent_tool_use_id"):
                acts.extend(self._served_model(ctx, msg.get("model")))
            asked = False
            for blk in msg.get("content") or []:
                bt = blk.get("type")
                if bt == "text" and blk.get("text"):
                    acts.append({"a": "event", "kind": "assistant", "data": {"text": blk["text"]}})
                elif bt == "thinking" and blk.get("thinking"):
                    acts.append({"a": "event", "kind": "thinking", "data": {"text": blk["thinking"]}})
                elif bt == "tool_use":
                    call = blk.get("id")
                    if blk.get("name") == "Bash" and isinstance(call, str) and 0 < len(call) <= 200:
                        ctx.setdefault("shell_calls", {}).setdefault(call, "")
                    asked = self._note_agent_request(ctx, blk) or asked
                    acts.append({"a": "event", "kind": "tool_use",
                                 "data": {"tool": blk.get("name", "?"),
                                          "input": blk.get("input") or {},
                                          "tool_use_id": blk.get("id", "")}})
            noted = bool(ev.get("parent_tool_use_id")) and \
                self._note_agent_model(ctx, ev, msg.get("model"))
            if asked or noted:
                acts.extend(self._set_tasks(ctx, list(ctx.get("background_tasks") or [])))
            return acts

        if t == "user":
            acts = []
            if ev.get("uuid"):
                ctx["tail_uuid"] = str(ev["uuid"])
            msg = ev.get("message") or {}
            content = msg.get("content")
            if isinstance(content, str) and "<local-command-stdout>" in content:
                ctx["local_command_seen"] = True
            if isinstance(content, list):
                texts = [blk.get("text") for blk in content
                         if isinstance(blk, dict) and
                         blk.get("type") == "text" and
                         isinstance(blk.get("text"), str)]
                for text in texts:
                    if "<local-command-stdout>" in text:
                        ctx["local_command_seen"] = True
                    if not ctx.get("initial_user_replayed") and \
                            text == ctx.get("initial_prompt"):
                        ctx["initial_user_replayed"] = True
                        ctx["prompt_uuid"] = str(ev.get("uuid") or "")
                        continue
                    pending = ctx.get("pending_steers") or []
                    match = next((index for index, item in enumerate(pending)
                                  if item.get("text") == text), None)
                    if match is not None:
                        item = pending.pop(match)
                        acts.append({"a": "steer_result",
                                     "request_id": item["request_id"],
                                     "ok": True, "error": ""})
                for blk in content:
                    if isinstance(blk, dict) and blk.get("type") == "tool_result":
                        call = blk.get("tool_use_id")
                        if isinstance(call, str) and ctx.get("shell_calls", {}).pop(call, None):
                            acts.append(self._stoppable_calls(ctx))
                        data = {"tool_use_id": blk.get("tool_use_id", ""),
                                "content": stringify_content(blk.get("content"))[:20000],
                                "is_error": bool(blk.get("is_error"))}
                        images = tool_images(blk.get("content"))
                        if images:
                            data["images"] = images
                        acts.append({"a": "event", "kind": "tool_result", "data": data})
            return acts

        if t == "control_response":
            resp = ev.get("response") or {}
            rid = str(resp.get("request_id") or "")
            if rid == "init_1":
                # the control channel answered: side questions can ride it
                ctx["control_ready"] = resp.get("subtype") == "success"
                if ctx["control_ready"] and isinstance(resp.get("response"), dict):
                    account = resp["response"].get("account")
                    expected = ctx.get("quota_account") or {}
                    if isinstance(account, dict) and expected.get("key") and \
                            account.get("apiProvider") == "firstParty" and \
                            account.get("subscriptionType") and \
                            not account.get("apiKeySource") and \
                            account.get("tokenSource") in (None, "claude.ai") and \
                            account.get("email") == expected.get("email") and \
                            account.get("organization") == expected.get("organization") and \
                            expected == _quota_account():
                        ctx["quota_identity"] = expected["key"]
                        self._quota_login = expected["key"]
                    try:
                        options = parse_model_catalog(resp["response"].get("models"))
                        ctx["model_options"] = options
                        self._model_catalog_state().ingest(options, source="turn")
                    except Exception:
                        # Picker metadata is optional and cannot affect the
                        # control channel's readiness for this real turn.
                        pass
                return []
            if rid.startswith(_ID_STOP_PREFIX):
                ok = resp.get("subtype") == "success"
                return [{"a": "stop_task_result",
                         "request_id": rid[len(_ID_STOP_PREFIX):], "ok": ok,
                         "error": "" if ok else str(
                             resp.get("error") or "the engine refused to stop it")}]
            if not rid.startswith(_ID_SQ_PREFIX):
                return []
            request_id = rid[len(_ID_SQ_PREFIX):]
            if resp.get("subtype") != "success":
                # an older CLI refuses the subtype outright; the wording is the
                # engine's own and is shown as the reason
                return [{"a": "side_question_result", "request_id": request_id,
                         "ok": False, "error": str(
                             resp.get("error") or "the engine refused the question")}]
            body = resp.get("response")
            body = body if isinstance(body, dict) else {}
            fallback = body.get("refusal_fallback")
            fallback = fallback if isinstance(fallback, dict) else {}
            return [{"a": "side_question_result", "request_id": request_id,
                     "ok": True, "text": str(body.get("response") or ""),
                     # the CLI's own placeholder for an API error or a model
                     # that tried to call a tool: shown, never threaded
                     "synthetic": bool(body.get("synthetic")),
                     "fallback_model": str(fallback.get("fallback_model") or ""),
                     "fallback_notice": str(fallback.get("content") or "")}]

        if t == "control_request":
            req = ev.get("request") or {}
            if req.get("subtype") == "can_use_tool":
                approval = {
                    "request_id": ev.get("request_id", ""),
                    "tool_name": req.get("tool_name", "?"),
                    "display_name": req.get("display_name") or req.get("tool_name", "?"),
                    "input": req.get("input") or {},
                    "description": req.get("description", ""),
                    "suggestions": req.get("permission_suggestions") or [],
                    "tool_use_id": req.get("tool_use_id", ""),
                }
                # a question to the person, drawn as a form rather than a
                # permission card; anything unreadable stays an approval
                asked = questions.questions_from(approval["tool_name"], approval["input"])
                if asked is not None:
                    approval["kind"] = "question"
                    approval["questions"], approval["question_title"] = asked
                return [{"a": "approval", "req": approval}]
            return []

        if t == "control_cancel_request":
            return [{"a": "approval_cancel", "request_id": ev.get("request_id", "")}]

        if t == "rate_limit_event":
            info = ev.get("rate_limit_info") or {}
            if isinstance(info, dict):
                windows = info.get("unifiedWindows")
                week = windows.get("seven_day") if isinstance(windows, dict) else None
                if not isinstance(week, dict) and info.get("rateLimitType") == "seven_day":
                    week = info
                if isinstance(week, dict) and quota.finite(week.get("utilization")):
                    self._quota_monitor().observe(self._quota_identity(),
                        ctx.get("quota_identity"), quota.weekly_sample(
                            week["utilization"] * 100, week.get("resetsAt")))
            if not isinstance(info, dict):
                return []
            return [{"a": "rate_limit", "info": info, "notice": _rate_notice(info, ctx)}]

        if t == "result":
            usage = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
            folded = ctx.setdefault("folded_usage", {})
            for key in USAGE_KEYS:
                value = usage.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    folded[key] = int(folded.get(key) or 0) + int(value)
            turns = ev.get("num_turns")
            if isinstance(turns, (int, float)) and not isinstance(turns, bool):
                ctx["folded_turns"] = int(ctx.get("folded_turns") or 0) + int(turns)
            if not self._request_acknowledged(ctx) and \
                    int(ctx.get("stale_wakeups") or 0) > 0:
                # the wake-up for a previous process's task ran ahead of our
                # request: its result is not the prompt's
                ctx["stale_wakeups"] = int(ctx["stale_wakeups"]) - 1
                return [{"a": "transient", "msg": {
                    "type": "status",
                    "text": "Catching up on an earlier background task..."}}]
            identity = {
                "native_session_id": ctx.get("native_session_id") or
                                     str(ev.get("session_id") or ""),
                "native_prompt_id": ctx.get("prompt_uuid") or "",
                "native_tail_id": ctx.get("tail_uuid") or "",
            }
            if ctx.get("tool") == "compact":
                identity["compacted"] = bool(ctx.get("compacted"))
            elif ctx.get("compacted") and _compact_trigger(ctx) == "manual":
                # a typed /compact: the turn was the compaction, nothing else
                identity["compacted"] = True
            window = _context_window(ev.get("modelUsage"), ctx.get("model_seen"))
            if ctx.get("context_used") is not None and window:
                identity["context_used"] = int(ctx["context_used"])
                identity["context_window"] = window
            data = {
                **identity,
                "ok": not ev.get("is_error", False),
                # duration_api_ms accumulates over the
                # process, so the last result already covers every wake-up.
                # API time is not wall time: the runner supplies the latter.
                "api_duration_ms": ev.get("duration_api_ms"),
                "stop_reason": ev.get("stop_reason", ""),
                "num_turns": ctx.get("folded_turns"),
                "usage": dict(folded),
                "error": _result_error(ev)[:2000] if ev.get("is_error") else "",
            }
            if not ctx.get("init_seen") and _conversation_missing(ev, ctx.get("resuming")):
                data["native_missing"] = ctx["resuming"]
            model_usage = _model_usage(ev.get("modelUsage"))
            if model_usage:
                data["model_usage"] = model_usage
            if ctx.get("wakeups"):
                data["wakeups"] = int(ctx["wakeups"])
            if data["ok"] and ctx.get("pending_steers") and not ctx.get("tool"):
                # A steer that reached the CLI while the model was already
                # writing its final answer waits in the CLI's queue, and the
                # CLI takes it the moment this result is written: it runs it
                # as another round in this same process, the steer's replay
                # arriving once that round's reply starts streaming (probed
                # on claude 2.1.325: system/init within milliseconds, then the
                # replay; several queued steers become one message). This
                # result is provisional - the round's own result ends the
                # turn, carrying the usage of both.
                return [{"a": "turn_continue", "data": data}]
            if data["ok"] and ctx.get("background_tasks") and not ctx.get("tool"):
                # the model has answered, but its background work is still
                # running and the CLI will wake it when that ends: keep the
                # process alive and treat this result as provisional
                ctx["wakeups"] = int(ctx.get("wakeups") or 0) + 1
                return [{"a": "turn_pause", "data": data,
                         "tasks": [dict(row) for row in ctx["background_tasks"]]}]
            return [{"a": "result", "data": data}]

        return []

    def auth_touch_paths(self):
        home = service_home()
        return [os.path.join(home, ".claude", ".credentials.json")]

    def _quota_identity(self):
        key = _quota_account().get("key")
        return key if key == getattr(self, "_quota_login", None) else None

    def _quota_monitor(self):
        if not hasattr(self, "_account_quota"):
            self._account_quota = quota.Monitor("anthropic-subscription", "seven_day")
        return self._account_quota

    def _extra_status(self):
        return {"usage_monitor": self._quota_monitor().payload(self._quota_identity())}

    async def _auth_status(self):
        """`claude auth status --json` is the CLI's own verdict ({"loggedIn":
        bool}), which stays true when a credentials file exists but the login
        behind it has expired or been revoked. Only a parsed loggedIn field is
        treated as authoritative; any other outcome (older CLI without the
        verb, changed output) falls back to the credentials-file heuristic, so
        a wording change can never flip a working login to "missing"."""
        expected = _quota_account()
        rc, out = await self._run_probe([self.binary, "auth", "status", "--json"])
        self._quota_login = None
        verdict = None
        try:
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            if isinstance(data, dict) and isinstance(data.get("loggedIn"), bool):
                verdict = data
        except (ValueError, TypeError):
            pass
        if verdict is not None:
            if verdict["loggedIn"]:
                if verdict.get("authMethod") == "claude.ai" and \
                        verdict.get("apiProvider") == "firstParty" and \
                        expected.get("key") and expected == _quota_account() and \
                        verdict.get("orgId") == expected.get("org_id") and \
                        verdict.get("email") == expected.get("email"):
                    self._quota_login = expected["key"]
                bits = [str(verdict.get(k)) for k in ("authMethod", "subscriptionType")
                        if verdict.get(k) and verdict.get(k) != "none"]
                return {"auth": "ok",
                        "detail": "logged in" + (" · " + " · ".join(bits) if bits else "")}
            return {"auth": "missing", "detail": "run `claude auth login` as this user"}
        home = service_home()
        cred = os.path.join(home, ".claude", ".credentials.json")
        if os.path.exists(cred):
            return {"auth": "ok", "detail": "credentials file present (auth verb unavailable)"}
        return {"auth": "missing", "detail": f"run `claude auth login` as this user ({cred} not found)"}
