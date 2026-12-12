"""Small, allowlisted engine summaries for turn-bound reads.

Never call driver.status(), GET /engines or the session catalog here. Those
can run probes. Use only what the node and its live upstreams have published.
"""
from __future__ import annotations

import re
import time

from puppy import backends, cli_releases, config, engines_agent, protocol, quota, runner
from puppy.session_links import SessionLinkError

# As in the footer, a disconnected contributor must not roll a verified
# account back to an older reading during a later poll.
_newest = {}
MAX_ACCOUNTS = 1024


def reset():
    """Discard the old controller's observations on startup and restore."""
    _newest.clear()


def validate(method, args):
    fields = {"node"}
    if method == "engines.status":
        fields.update(("engine", "minimum_remaining_percent"))
    elif method != "engines.list_engines":
        raise SessionLinkError("unknown engine tool")
    if not isinstance(args, dict) or set(args) - fields:
        raise SessionLinkError("invalid engine tool arguments")
    for field, limit in (("engine", 128), ("node", 256)):
        if field in args:
            value = args[field]
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise SessionLinkError("invalid " + field)
    if "minimum_remaining_percent" in args:
        floor = args["minimum_remaining_percent"]
        if not quota.finite(floor) or not 0 <= floor <= 100:
            raise SessionLinkError("minimum_remaining_percent must be a number from 0 to 100")


def _stamp(value, now):
    return value if quota.finite(value) and 0 < value <= now + 60 else None


def _weekly(engine, shared, name, now):
    """Return a private join key and a public reading, independently optional."""
    monitor = engine.get("usage_monitor")
    if not isinstance(monitor, dict) or type(monitor.get("version")) is not int or \
            monitor["version"] != 1 or monitor.get("window_minutes") != 10080:
        return None, None
    provider, bucket = monitor.get("provider"), monitor.get("bucket")
    if not isinstance(provider, str) or not 0 < len(provider) <= 80 or \
            not isinstance(bucket, str) or not 0 < len(bucket) <= 120:
        return None, None
    account = monitor.get("account")
    key = None
    if shared and isinstance(account, str) and re.fullmatch("[a-f0-9]{64}", account):
        key = (provider, account, bucket, monitor["window_minutes"])
    sample = monitor.get("sample")
    if not isinstance(sample, dict) or "resets_at" not in sample:
        return key, None
    used, reset = sample.get("used_percent"), sample["resets_at"]
    observed = _stamp(sample.get("observed_at"), now)
    if not quota.finite(used) or used < 0 or not observed or \
            (reset is not None and (not quota.finite(reset) or reset <= now)):
        return key, None
    return key, {"used_percent": used, "remaining_percent": max(0, 100 - used),
                 "observed_at": observed, "resets_at": reset, "reported_by": name}


def _newer(first, second):
    if not first or not second:
        return first or second
    return max(first, second, key=lambda sample: (sample["observed_at"], sample["used_percent"]))


def _status(engine, now):
    """The CLI's free-form detail, diagnostics and upgrade log stay private."""
    installed = engine.get("installed")
    if type(installed) is not bool:
        installed = None
    binary_only = engine.get("availability_only")
    auth = engine.get("auth")
    if binary_only is True:
        auth = "not_checked"
    elif binary_only is not False or not installed or auth not in ("ok", "missing", "expired"):
        auth = "unknown"
    upgrade = engine.get("upgrade_state")
    ready = None
    if installed is False or upgrade == "running" or auth in ("missing", "expired"):
        ready = False
    elif installed and upgrade == "idle" and auth in ("ok", "not_checked"):
        ready = True
    update = engine.get("update_available")
    return {"engine": engine["key"], "label": engine["label"],
            "installed": installed, "auth": auth, "ready": ready,
            "availability_only": binary_only is True,
            "version": cli_releases.version_number(engine.get("version")),
            "version_checked_at": _stamp(engine.get("version_checked_at"), now),
            "latest_version": cli_releases.version_number(engine.get("latest_version")),
            "latest_checked_at": _stamp(engine.get("latest_checked_at"), now),
            "update_available": update if type(update) is bool else None,
            "upgrade_state": upgrade if upgrade in ("idle", "running") else "unknown",
            "weekly": None}


def _fleet(now, local_only):
    """Make all joins before narrowing to one node or one engine."""
    for key, sample in list(_newest.items()):
        if sample["resets_at"] <= now or sample["observed_at"] > now + 60:
            del _newest[key]
    nodes, members = {}, []
    directory = [(0, config.get("instance_name") or "this node",
                  protocol.execution_capabilities())]
    if not local_only:
        directory.extend(backends.engine_nodes())
    for bid, name, caps in directory:
        # Never let a disconnected backend take the controller's #0.
        ref = "local" if local_only else "#" + str(bid)
        node = nodes[bid] = {"node": name, "id": ref, "engines": []}
        if bid and not backends.backend_is_online(bid):
            node["unavailable"] = "backend is offline or still being checked"
            continue
        if bid and protocol.NODE_STATE_STREAM_CAPABILITY not in caps:
            node["unavailable"] = "backend does not support live engine snapshots"
            continue
        snapshot = runner.published_state("engines", bid) or {}
        rows = snapshot.get("engines")
        if not isinstance(rows, list) or not rows or len(rows) > 128 or any(
                not isinstance(e, dict) or not isinstance(e.get("key"), str) or
                not re.fullmatch("[A-Za-z0-9_-]{1,32}", e["key"]) or
                not isinstance(e.get("label"), str) or not 0 < len(e["label"]) <= 128
                for e in rows):
            node["unavailable"] = "no valid live engine snapshot"
            continue
        limits = snapshot.get("timeouts")
        values = limits.get("values") if isinstance(limits, dict) else None
        seconds = values.get("turn_seconds") if isinstance(values, dict) else None
        if type(seconds) is int and 0 <= seconds <= config.MAX_TIMEOUT_SECONDS:
            node["configured_turn_timeout_seconds"] = seconds
        for engine in rows:
            row = _status(engine, now)
            node["engines"].append(row)
            if row["auth"] != "ok":
                continue
            shared = not local_only and protocol.SHARED_USAGE_CAPABILITY in caps
            key, sample = _weekly(engine, shared, name, now)
            members.append((row, key, sample))
            if key and sample and sample["resets_at"] is not None:
                _newest[key] = _newer(_newest.get(key), sample)
    for row, key, local in members:
        # A newer local reading without a reset stays local and prevents
        # an older shared reading from incorrectly clearing a quota floor.
        sample = _newer(_newest.get(key), local)
        if sample:
            age = max(0, now - sample["observed_at"])
            row["weekly"] = dict(sample, age_seconds=int(age),
                                 stale=age > engines_agent.MAX_AGE_SECONDS)
    if len(_newest) > MAX_ACCOUNTS:
        for key in sorted(_newest, key=lambda k: _newest[k]["observed_at"])[:-MAX_ACCOUNTS]:
            del _newest[key]
    return nodes


def _select(nodes, wanted, origin):
    key = backends.node_key(wanted)
    if not key or key in backends.RESERVED_NODE_NAMES:
        return nodes[origin]
    matches = [node for node in nodes.values() if
               (node["id"] if key.startswith("#") else backends.node_key(node["node"])) == key]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise SessionLinkError("ambiguous node name, use " + " or ".join(n["id"] for n in matches))
    raise SessionLinkError("unknown node, use list_engines to see available nodes")


def inspect(method, args, origin, current_engine, local_reason=""):
    """Resolve both omitted selectors against the verified originating turn."""
    validate(method, args)
    now = time.time()
    nodes = _fleet(now, bool(local_reason))
    if origin not in nodes:
        raise SessionLinkError("the originating node is no longer available")
    result = {"read_at": now}
    if local_reason:
        result["local_only"] = local_reason
    if method == "engines.list_engines":
        selected = [_select(nodes, args["node"], origin)] if "node" in args else list(nodes.values())
        return dict(result, current_engine=current_engine, current_node=nodes[origin]["id"],
                    nodes=selected)
    node = _select(nodes, args.get("node"), origin)
    if "unavailable" in node:
        raise SessionLinkError("{}: {}".format(node["node"], node["unavailable"]))
    key = backends.node_key(args.get("engine", current_engine))
    matches = [row for row in node["engines"]
               if key in (backends.node_key(row["engine"]), backends.node_key(row["label"]))]
    if len(matches) != 1:
        raise SessionLinkError("unknown or ambiguous engine, use list_engines for this node")
    result.update(matches[0], node=node["node"], id=node["id"],
                  configured_turn_timeout_seconds=node.get("configured_turn_timeout_seconds"))
    if "minimum_remaining_percent" in args:
        floor = args["minimum_remaining_percent"]
        week = result["weekly"]
        comparison = "unknown"
        if not week:
            result["reason"] = "no valid weekly observation for this login"
        elif week["stale"]:
            result["reason"] = "weekly observation is older than {} seconds".format(
                engines_agent.MAX_AGE_SECONDS)
        elif week["resets_at"] is None:
            result["reason"] = "weekly reset time is unknown"
        else:
            comparison = "at_or_below" if week["remaining_percent"] <= floor else "above"
        result.update(minimum_remaining_percent=floor, comparison=comparison)
    return result
