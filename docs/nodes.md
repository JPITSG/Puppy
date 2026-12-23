# Nodes, transport and live state

How the console, its controller and the backends it reaches fit together. The
headless package is described in [its README](../backend/README.md) and wire
shapes in the [current contract](current-contract.md).

## The headless package

The separately deployable API-only backend lives in `backend/`. It shares the
core `puppy/` database, runner, drivers, and execution handlers at build time;
`python3 backend/build.py` produces `backend/dist/puppy-backend.pyz` without
frontend assets.

## Protocol and capabilities

`puppy/protocol.py` owns the independently versioned controller/backend wire
protocol and capabilities. Additive fields normally do not bump the protocol;
incompatible changes do. Only protocol 2 is accepted; do not infer a protocol or
capability set for peers that omit it. See [current
contract](current-contract.md).

## The live state stream

Live console state rides `/api/ws/updates` behind the exact additive
`node-state-stream-v1` capability. `runner` owns one process epoch, monotonic
per-topic revisions, attach snapshots, serialized per-viewer writes, state
coalescing, edge barriers, and a bounded slow-client cutoff; `state_stream.py`
owns the single process-wide probe cadence and mutation wakes. Never reset a
controller topic revision while that controller process lives, even when a
nested remote backend restarts or is edited.

The full controller owns exactly one authenticated/TLS-pinned upstream state
socket per capable online backend and fans validated nested snapshots into its
local socket as `remote_stream`/`remote_state`; browsers must not multiply those
subscriptions. The UI stops recurring session/node/engine, upgrade-readiness,
and browser/terminal-catalog reads only after the corresponding negotiated
stream is live, and retains timer-driven HTTP while streams are disconnected.

A viewer may send `{"type":"ping"}` on `/api/ws/updates` and gets
`{"type":"pong"}`, in order with what is already on its way to it; anything else
it sends is passed over. The console asks after a sleep
([coming back](console.md#coming-back-to-an-open-page)).

Keep HTTP for bootstrap, explicit commands/queries, uploads/downloads,
search/history pagination, and other byte/request-response work. Active-turn
ask/steer handoffs may share `/api/ws/session/{id}` only behind
`session-control-ws-v1`, with correlated completion frames; authenticated HTTP
routes also serve request/response callers.

A published snapshot is copied once from its publisher and never edited
afterwards, so every viewer's queue holds the same object; `publish_state`
hands its caller a copy of its own. `backends.list_nodes()` answers routing,
polling and naming. Use `list_backends()` only where a console needs
`last_known`: decoding the kept snapshots of every node costs more than the
rest of the call, too much for a loop that runs every few seconds.

## Timers

Settings → Timers is backed by the exact-shape `config.timers` map and the
additive `timer-settings` GET/PATCH node API. Each backend controls its release
checks, model catalog refresh, installed version and sign-in checks, and
[Git repository checks](session-git.md#the-timer-in-code). The full controller
owns remote session polling, remote metadata and engine polling, and completion
synchronization. The browser scheduler wakes at the shorter of its
two polling intervals and independently gates each job, so either setting can be
lower without being silently rounded up by the other.

Timer changes wake sleeping workers or invalidate only the affected cache, and
backup/import must keep the complete current timer shape. After saving a
backend timer, Settings offers to copy it to other online backends that
advertise `timer-settings` and support that field. It sends the PATCH requests
concurrently and reports any failures by node.

On confirmation, Reset all to defaults fetches fresh defaults from the primary
and each eligible peer. It resets all the fields each node advertises. Current
nodes have seven fields. Older nodes without Git checks have six.

## Availability

Remote availability is controller-owned transient state. The controller's
authenticated, backoff-scheduled ping is the sole recovery traffic for an
offline node; browsers must consume that verdict and never use session, engine,
browser, or WebSocket proxy traffic to rediscover it. Proxy requests racing an
outage fail fast with 503 (never a synthesized 504), and ordinary
controller-side workers must also skip nodes already marked offline.

## Backend encryption

Backend transport encryption uses standard TLS plus a controller-enforced
SHA-256 leaf-certificate pin; the API token remains application auth and is
never a hand-rolled encryption key. Automatic identities persist privately under
backend `data/tls/`. Every backend HTTP, WebSocket, upgrade, and launcher health
path must enforce the stored pin before sending the token, must reject
redirects, and must never trust or rotate a new pin automatically. Preserve
explicit cleartext configuration and its UI warning.

## The console listener

The primary WebUI serves exactly one selected protocol per listener (plain HTTP
or standard aiohttp TLS; never a same-port protocol multiplexer).
`puppy/web_tls.py` owns the exact `web.transport` database record and private
identities under `data/tls/web/`. Generated certificates disclose only the
endpoint SANs required for reachability and the generic `Puppy` subject;
imported PEM pairs are copied from server-side paths and never returned to the
browser.

Keep strict startup validation, TLS 1.2+, `__Host-` secure cookies,
certificate-fingerprint-aware listener handoff, and snapshot coverage in
lockstep. The headless backend TLS identity remains independent.

## Moving the console to another address

`puppy/listener_handoff.py` owns automatic WebUI listener activation. Keep it
browser-login-only and gated by a fresh bind proof; the restart endpoint must
never become a generic service control. Preserve the hashed, expiring, one-use
capability, exact target/new-runtime checks, private-network CORS, cross-origin
cookie/UI-state handoff, process-identity check, verified restart hook, snapshot
exclusion/invalidation, and absence from the headless backend surface.

## Remote upgrades

Remote upgrading is implemented at `backend/puppy_backend/upgrade.py` and
`/api/node/upgrade`. It uses the shared HMAC contract in
`puppy/upgrade_contract.py`, an isolated candidate self-test, same-filesystem
atomic replacement, and `backend/launcher.py` for health-checked restart and
rollback. Never advertise `remote-upgrade` unless the opt-in setting AND the
external launcher environment are active. Changes to this flow must preserve
signature coverage, monotonic versions, idle-node gating, retained rollback,
crash-safe pending state, and launcher health validation.

## Automatic backend upgrades

Per-backend automatic upgrade opt-in is controller-owned durable state in the
`backends` table. `puppy/backends.py` must gate its worker on live remote
readiness, share the manual signed upgrade pipeline, coordinate with snapshot
export/import, back off failures, and leave the remote POST as the final
authority on idle state and races. Keep its add/edit controls usable on both
desktop and narrow touch viewports.
