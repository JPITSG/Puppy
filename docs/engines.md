# Engines and their drivers

How Puppy runs the installed engine CLIs. A running turn is described in
[turns](turns.md), work left behind by one in [background
work](background-work.md), and readable engine wording in [engine
messages](engine-messages.md).

## Drivers

Engine integrations are drivers (`puppy/drivers/`). New engine = new subclass
registered in `drivers/__init__.py`; the runner/web layers stay engine-agnostic.
Driver event vocabularies are normalized in `drivers/base.py` docstring.
Readable engine messages use the shared `drivers/messages.py` helpers and
engine-owned public code meanings, never terminal-output matching. A `notice`
action broadcasts `engine_notice`; `rate_limit` keeps native `info` and adds
`notice` (null means quiet).

Both runtimes scrub display payloads, and the console's `showEngineNotice` uses
the existing toast/history and `fmtStamp`. Keep retries distinct from outcomes,
omit missing figures, never infer quota recovery, and keep unfamiliar
codes/diagnostic JSON out of display text. See [engine
messages](engine-messages.md), `tests/engine_messages_test.py` and
`tests/engine_messages_ui_test.js` for coverage, fixtures and upgrade checks.

## Pinned CLI contracts

Engine CLI contracts are pinned by real probes (claude 2.1.219, codex 0.149.0,
opencode 1.18.25): claude headless stream-json with `--permission-prompt-tool
stdio` control protocol; codex `exec --json` thread/item/turn events, flags
BEFORE the `resume` subcommand. Effort: claude `--effort
low|medium|high|xhigh|max`, codex `-c model_reasoning_effort=<same levels>`.
OpenCode uses ACP v1 over JSON-RPC stdio (`initialize`, new/resume-or-load,
config options, prompt, permission requests, updates, cancel).

Every engine's answer reaches the console while it is written, as `delta`
messages that are broadcast and never stored: the completed item or message
replaces them. Codex app-server sends `item/agentMessage/delta`,
`item/reasoning/summaryTextDelta` and `item/reasoning/summaryPartAdded` in
order between an item's `item/started` and `item/completed` (probed on 0.179.0
against a loopback stand-in API). Only the running turn of the conversation's
own thread is shown.

Model catalogs are engine-owned and pinned separately against claude 2.1.259,
codex 0.153.0, and opencode 1.18.27: claude's no-turn stream-json `initialize`
reply, codex app-server `model/list` pagination, and `opencode models --verbose`
(plus `--refresh` only for an explicit force). `Driver` owns their shared,
timer-configured single-flight, last-known-good cache and escalating failure
retry; preserve per-model effort choices rather than presenting a global union
as valid for every model.

Codex Fast is likewise model-catalog-owned: persist only the semantic session
boolean, find the tier whose advertised name is `Fast`, carry its opaque id only
in that turn's stable app-server `serviceTierForTurn`, and once a non-empty tier
proves that additive field exists, send the protocol's explicit `default` when
off (tierless older builds receive no unknown field). Never hardcode a tier id,
model name, config-file toggle, or TUI slash command; a missing tier disables
Fast and an engine switch resets it.

Never hardcode an OpenCode provider/model. Its health is binary availability
because authentication is provider-specific.

## Context windows

The chat wrench checks the selected engine and model on demand. A driver
opts in with `supports_context_window`. The console needs a successful
`context_window_options` reply before offering a size. Simultaneous checks
for one executable, model and size share a bounded probe. Readings that do
not need each other's answer are taken side by side. The
[wrench](composer.md#tools-and-task-attachments)
can show a cached label while waiting, but it always fetches fresh options,
and saving a size verifies the requested value again.

Starting a prompt with a size goes through `Driver.launch_context_window`,
because a check starts the CLI two or three times and every prompt would wait
for it. A size proven by an earlier launch serves for `WINDOW_PROOF_SECONDS`
(an hour) while the executable and the files the driver names in
`window_proof_paths` (the CLI's settings and sign-in) keep the same identity.
From `WINDOW_PROOF_RENEW_SECONDS` (ten minutes) on, a launch that uses the
proof also checks again beside the turn, and a check that fails drops it. A
failed turn, an engine refresh, an upgrade and a restart drop it too, so the
next launch waits for a new check. Proofs live in memory only.

A timeout, an upgrade, an unfamiliar response or an
ignored flag leaves the turn on engine defaults with a transcript note.
The saved choice stays available if support returns. Reset removes the
override. No global CLI settings change and no prompt is sent by a check.

- Codex CLI 0.177.4 reports the visible model in app-server `model/list`
  and its bounds in `codex debug models`. The range runs from the listed
  `context_window` to a strictly larger `max_context_window`. An omitted
  selection uses the configured model or the server's declared default.
  The picker checks `-c model_context_window=500000` through `config/read`.
  The reported origin must be `sessionFlags`, even when the global setting
  happens to match. A turn uses the same flag with the chosen size. The
  effective window reported by a turn can be smaller than the configured size.
  To show the default, read the same model again without the flag.
  A numeric `model_context_window` sets the default and an explicit null
  uses the catalog's `context_window`. A missing field leaves it unknown.
  The picker also shows usable tokens when the model's
  `effective_context_window_percent` yields a whole number.
- Claude Code 2.1.346 uses `--autocompact`. Puppy checks the unmodified
  picker first because `--model` can add a synthetic row. Two no-turn
  `get_context_usage` control replies must confirm distinct windows on
  the same listed model, enabled automatic compaction, the override source
  and a threshold below the window. The range starts at 100,000 tokens.
  Puppy requests up to 1,000,000 and respects a lower reported limit.
  The threshold leaves room for a reply. This setting does not increase
  the model's native capacity.
  A separate `get_context_usage` without `--autocompact` reports the
  default for the same resolved model. Require a `model-default` or
  `settings` source, matching `maxTokens` and `rawMaxTokens`, and an
  earlier `autoCompactThreshold`.

Only the picker requests the extra default reading. It runs alongside
the last support check. If the default is unavailable, the console keeps
the plain **Engine default** label. Selecting it always sends zero so
future changes to the engine default take effect.

The picker suggests 500,000 and 600,000 tokens respectively when strictly
inside the verified range. Only a verified prompt launch receives a window
argument. Manual compaction and undo keep their native tool behavior.

## Which notes an engine reads

A scratch or task copy reads its own notes, never those of Puppy's checkout.
Every engine climbs from its cwd for notes - Claude Code to `/` (CLAUDE.md,
CLAUDE.local.md, AGENTS.md, `.claude/{CLAUDE,AGENTS}.md`, `.claude/rules`),
Codex and OpenCode to the nearest `.git` - and `data/` sits inside Puppy's own
checkout, so scratch and task copies, mirrors and the title job would read any
notes kept there as their own. `drivers.base.own_folder(cwd)` is the boundary
for a cwd spelled inside `config.DATA_DIR` (either spelling; a project folder is
never touched, it runs on the loop; None until config is loaded, so a driver
used alone binds nothing): `root` is the cwd or the nearest folder below
DATA_DIR holding `.git`, `above` every folder over it in both spellings.

Claude: `--settings {"claudeMdExcludes": notes_excludes()}`, every name in every
`above` folder by escaped absolute path, the home folder's `.claude` kept (the
user's memory). Codex without a clone: `-c project_root_markers=[]` (the folder
is its own root). OpenCode without a clone: `OPENCODE_DISABLE_PROJECT_CONFIG=1`
plus the inline config's `instructions` naming `own_notes(root)`, the first of
`AGENTS.md`, `CLAUDE.md` or `CONTEXT.md` in OpenCode's search order.

All probed on claude 2.1.337, codex 0.174.0, opencode 1.19.6
(`tests/workspace_notes_live_test.py`). One gap remains: Claude Code's gitStatus
block still describes Puppy's checkout in a scratch folder, because it ignores
`GIT_CEILING_DIRECTORIES`.

## Installed versions and updates

Engine CLI version data is advisory and refreshes itself: `cli_releases.py` owns
the periodic latest-release check (6 h by default, 15 min after a failure unless
the configured cadence is shorter) and `drivers/base.py` caches installed
`--version`/auth probes for 5 minutes by default. `cli_upgrade.py` delegates
upgrades to each vendor's own updater (`claude update`, `codex update`,
`opencode upgrade`) - never reimplement install-method detection.

Keep that run driver-owned and bounded: fixed argv from `Driver.upgrade_source`,
never request input, no shell, at most one run per engine (independent engine
vendors may update concurrently), streamed and capped output, detached process
group, a version re-probe afterwards because a zero exit code alone is not proof
of an upgrade, and two bounds: the 15-minute hard cap is only the backstop -
`_GroupActivity` samples the updater's whole process group through /proc every
`SAMPLE_INTERVAL` and a run with no output, no CPU beyond a sliver, no I/O
beyond a trickle, and no process-tree change for `IDLE_SECONDS`
(`IDLE_NETWORK_SECONDS` while it holds sockets) is stopped as "no sign of
progress", keeping its transcript.

Never special-case an engine, host, or install method in that detection. An
npm-backed release must remain the observed latest for at least
`cli_releases.RELEASE_STABILIZATION_SECONDS` before either a manual or automatic
updater may run. First sighting is version/source-specific and durable under
`cli_release_observed.*`; repeated refreshes and restarts keep its original
timestamp. The shared `cli_upgrade.start` gate performs one final registry read
and fails closed, so neither caller can bypass the wait and a newly moved
dist-tag resets it before any package is rewritten.

`POST /api/engines/refresh` forces version, auth, release and model-catalog
checks concurrently; a completed CLI upgrade invalidates and re-reads that
engine's catalog. It and `POST /api/engines/{key}/upgrade` are registered in
`register_execution_api` (so both runtimes serve them) behind the additive
`engine-upgrade` capability, and the upgrade is refused while any session on
that engine is running or has queued work; new turns on that engine are refused
while its updater is running.

## Unattended updates

`puppy/cli_auto_upgrade.py` only schedules the upgrade `cli_upgrade.py` already
performs - it must never grow its own update path. Keep both rules intact: one
attempt per (installed -> latest) version pair, recorded durably in the
`engine_upgrade_attempt.*` meta ledger so a restart grants no retry and a
refusal (busy engine, same-engine upgrade running, snapshot busy) is not an
attempt; start every eligible engine in a pass before awaiting their results;
and keep `at` as a two-hour window rather than an instant.

`engines.auto_upgrade` is per-node config behind the additive
`engine-auto-upgrade` capability, with the schedule served beside every engines
payload and validated in one place by `config.normalize_engine_auto_upgrade`.

## Account usage

The independent Codex usage refresh uses the installed 0.149.0 app-server JSONL
contract: initialize with `experimentalApi`, send `initialized`, then call
`account/rateLimits/read`. It is a read-only account query, not a turn. Preserve
request coalescing, configured failure backoff, rollout fallback, and the rule
that status polling must never consume model quota. The authenticated manual
refresh POST works even when the scheduled interval is off, coalesces
overlapping reads, and is offered to remote nodes only through their explicit
`engine-usage-refresh-manual` capability.
