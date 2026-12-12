# Shared remaining usage

The footer uses one latest weekly percentage for every entry with the same
provider, user, account/workspace, exact quota bucket and window duration.
Changing machines or models does not create another allowance. Models with
separate allowances must not contribute to the all-model weekly figure.
Only percentages and their observation/reset information are shared. Engine
readiness, sign-in state, installed versions and upgrades remain node-owned.
The tooltip names the backend that supplied the selected observation.

## Identity and bucket proof

The additive `account-quota-v1` capability carries an engine's `usage_monitor`
object through the existing authenticated HTTP and state-stream payloads.
The monitor's account key is SHA-256 over namespaced, stable identifiers;
raw account IDs, email addresses and credentials are never published.

- Codex: the selected ChatGPT account ID in the CLI's `auth.json` must match
  its ID-token account claim; the ChatGPT user ID is also required. API-key,
  external/keyring-only and custom endpoint configurations without that proof
  cannot share. Token renewal does not change the key. This reads identity
  metadata from the CLI's own store, not a new authentication mechanism.
  Only an explicit `codex` limit ID (or the `codex` entry in the account
  response's named-limit map) supplies the displayed week. Live notifications
  follow the same bucket check as independent account reads.
- Claude: the CLI's non-secret `oauthAccount` account and organization UUIDs
  identify the owner. Its auth-status reply must confirm the matching
  first-party Claude subscription, organization and email. A turn separately
  proves its subscription account through `initialize`'s `account` metadata;
  API helpers, external tokens and third-party providers cannot borrow the
  stored subscription's identity. The displayed bucket is exactly
  `unifiedWindows.seven_day`, with exact `rateLimitType: seven_day` as the
  older event fallback. Five-hour and model-specific windows never replace it.
- OpenCode currently exposes no account-quota identity or weekly observations
  through its driver. Selecting a similarly named model does not opt it in.

The local Claude metadata paths and native account fields were checked against
the installed CLI source; Codex's local login shape was checked without printing
credentials or account values. Unsupported identity shapes fail closed.

## Freshness and compatibility

Each driver captures identity before a turn/read and checks it again when an
observation arrives. A login change clears that node's in-memory monitor; an
old process cannot label its result with the new account. No old database or
rollout reading is retroactively bound to the current login. A restart requires
a fresh observation or a verified matching connected peer.

Selection uses observation time, never packet arrival order or the largest
percentage. Account reads are dated at request start so a slow read cannot
overwrite a live observation received while it was pending. Equal timestamps
select the larger used percentage deterministically. Known expired windows
are hidden; missing reset times stay local. Future timestamps more than a
minute ahead are rejected. As with other cross-node wall-clock observations,
backends should keep their clocks synchronized.

Offline backends, unhealthy logins and nodes without `account-quota-v1` do not
contribute new shared observations. The console retains already received
observations until their reset (up to 1,024 account/bucket entries, oldest
first), so a contributor disconnecting or changing accounts cannot roll another
matching row back to an older percentage. Older nodes show their own legacy readings.
Nodes with an unidentified account can show fresh local observations but cannot
contribute them to other accounts. An unidentified bucket does not supply a
shared weekly percentage.

Polling intervals and the manual refresh control remain per backend. This
feature adds no model calls, database/config format changes or durable cache;
snapshot export/import is unchanged. Account keys and observations are rebuilt
from the current login and fresh engine data after restart.

Tests: `python3 tests/quota_test.py`, `node tests/quota_ui_test.js`, and
`python3 tests/usage_refresh_test.py` exercise synthetic identities, strict
bucket matching, login changes, delayed reads and the authenticated payload.

## Engine checks by agents

Every prompt turn gets the read-only `puppy_engines` MCP server. Settings →
System prompt → **Engines guidance** controls how the agent monitors quota
during long jobs. The stdio child uses
`bridge_calls.serve` and shares the session bridge's owner-only socket and
active-turn check. It offers two calls.

- `list_engines(node?)` shows the current node and engine, the controller's
  node names and `#id` selectors, engine keys and labels, and per-node gaps.
- `status(node?, engine?, minimum_remaining_percent?)` selects one engine.
  Omitted selectors mean the node and engine running this turn, even when
  the controller answers for a backend. Names and labels ignore case and
  repeated whitespace. Ambiguous names fail. `local` always selects the
  originating node. In a fleet, `#0` means the controller.

`engine_status.inspect` reads only published snapshots. A remote node must
be online with a connected `node-state-stream-v1` stream in the same runtime
epoch. This works even if that node predates the agent tools. A session on
a headless node uses its authenticated session-links relay when its sole
controller has negotiated engine inspection. Without a unique supporting
controller it sees only its own node, marked `local_only`. The controller
checks the source session and turn ID on its live stream before answering.
No inspection launches a probe, account refresh, updater or model turn.

The answer includes installation, the local auth verdict, readiness,
installed and latest recognized CLI versions with their check times,
update availability and upgrade state. A running upgrade prevents readiness.
For availability-only engines, readiness covers the executable alone and
auth is `not_checked`. A successful local check cannot guarantee a provider
will accept a request. The node's `configured_turn_timeout_seconds`, when
available, is its current setting (zero means unlimited). A running attempt
keeps the limit it captured when it began.

Only a healthy login with a valid weekly monitor can show `weekly`. There
is no fallback to raw events, token counts or old rollout data. The controller
applies the account and bucket rules above to observations seen during
inspection, keeping its own bounded in-memory cache until reset, restart
or restore. The tool exposes no account keys, credentials, addresses, CLI
diagnostics or upgrade logs.

A reading gives `used_percent`, `remaining_percent`, `observed_at`,
`resets_at`, `age_seconds`, `stale` and `reported_by`. Timestamps use Unix
seconds. Check `observed_at` for a new observation, as `read_at` advances on
every call. With a floor of 0 through 100 the comparison is `above` or
`at_or_below`. Missing, expired, reset-less or more than 300-second-old
observations yield `unknown` with a reason. The default policy says to pause
if it cannot confirm the balance, check periodically and before expensive
steps, and leave room for its final response. Polling cannot enforce a hard
cap or speed up a provider's reports. Independent usage refresh can be
slower than this freshness limit or turned off.

`python3 tests/engines_agent_test.py` covers the stdio server, both directions
of the relay, turn identity, node selection, quota sharing, expiry and
thresholds. `python3 tests/usage_refresh_test.py` checks repeated inspections
against one account read.
