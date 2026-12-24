#!/usr/bin/env python3
"""Account/bucket provenance tests using invented metadata and no engine runs."""
import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import sys
import time
from unittest.mock import patch

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from tests.scratch import private_root

ROOT = private_root("quota-")
os.environ["PUPPY_DATA"] = str(ROOT / "data")
from puppy import db, quota
from puppy.drivers import claude, codex


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def codex_auth(user="user-a", account="workspace-a", nonce="one"):
    claims = {"iss": "https://auth.openai.com", "nonce": nonce,
              "https://api.openai.com/auth": {
                  "chatgpt_account_id": account, "chatgpt_user_id": user}}
    token = "header." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".signature"
    return {"auth_mode": "chatgpt", "OPENAI_API_KEY": None,
            "tokens": {"account_id": account, "id_token": token,
                       "access_token": "private-access", "refresh_token": "private-refresh"}}


def claude_auth(user="person-a", org="organization-a"):
    return {"oauthAccount": {"accountUuid": user, "organizationUuid": org,
            "emailAddress": user + "@example.invalid", "organizationName": org}}


def init_reply(account):
    return json.dumps({"type": "control_response", "response": {
        "request_id": "init_1", "subtype": "success", "response": {"account": account}}})


def rate_event(used=0.4, bucket="seven_day", reset=None):
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "rateLimitType": "seven_day_overage_included", "utilization": 0.99,
        "unifiedWindows": {bucket: {"utilization": used,
                                    "resetsAt": reset or time.time() + 3600}}}})


def stored(key):
    row = db.query_one("SELECT value FROM meta WHERE key=?", (key,))
    return json.loads(row["value"]) if row else None


def history_checks():
    """What one account's weekly allowance read, kept across restarts."""
    account, now = "c" * 64, int(time.time())
    key = "quota_history.provider-x.week." + account
    start = now - 3 * 86400
    reset = start + quota.WINDOW

    def restart():
        return quota.Monitor("provider-x", "week")

    def read(monitor, used, at, resets=reset):
        monitor.observe(account, account, quota.weekly_sample(used, resets, at))

    monitor = restart()
    assert monitor.payload(account)["history"] == [] and stored(key) is None
    read(monitor, 10.4, start + 10)
    assert stored(key) == {"format": 1, "runs": [[start + 10, start + 10, 10, reset]]}
    # The same whole percent only lengthens the stretch, stored now and then.
    read(monitor, 10.2, start + 70)
    assert monitor.payload(account)["history"] == [[start + 10, start + 70, 10, reset]]
    assert stored(key)["runs"][0][1] == start + 10
    read(monitor, 10, start + 1000)
    assert stored(key)["runs"][0][1] == start + 1000
    # A figure a point behind comes from another turn and changes nothing; a
    # bigger step back and any rise are new stretches.
    read(monitor, 12, start + 2000)
    read(monitor, 11, start + 2001)
    read(monitor, 5, start + 3000)
    assert [run[2] for run in stored(key)["runs"]] == [10, 12, 5]
    assert monitor.payload(account)["history"][1][1] == start + 2001
    # An older reading is not taken back, even just after a restart.
    monitor = restart()
    read(monitor, 99, start + 1500)
    assert [run[2] for run in monitor.payload(account)["history"]] == [10, 12, 5]
    # A new week is a new stretch although it reads the same.
    read(monitor, 5, start + 5000, start + 4000 + quota.WINDOW)
    assert [run[2] for run in stored(key)["runs"]] == [10, 12, 5, 5]
    # The same reset named a moment later is still that week.
    read(monitor, 5, start + 5100, start + 5050 + quota.WINDOW)
    assert stored(key)["runs"][-1][:3] == [start + 5000, start + 5000, 5]
    assert monitor.payload(account)["history"][-1][:3] == [start + 5000, start + 5100, 5]
    # Nothing used yet: the announced reset moves along, the stretch does not end.
    for step in range(6000, 9000, 1000):
        read(monitor, 0, start + step, start + step + quota.WINDOW)
    assert stored(key)["runs"][-1] == [start + 6000, start + 8000, 0,
                                       start + 6000 + quota.WINDOW]
    # The payload is a copy, and another login has a history of its own.
    monitor.payload(account)["history"][0][2] = 77
    assert monitor.payload(account)["history"][0][2] == 10
    assert monitor.payload("d" * 64)["history"] == []
    assert monitor.payload(None)["history"] == []
    assert len(monitor.payload(account)["history"]) == 5
    # A reading more than 100% used is still an empty allowance.
    read(monitor, 104.2, now - 86400)
    assert stored(key)["runs"][-1][2] == 100
    # Only the last days are kept, and never more than the limit.
    read(monitor, 40, now + 8 * 86400 - 3 * 86400 + 20000, None)
    assert [run[2] for run in stored(key)["runs"]] == [100, 40]
    # A clock put back drops readings from a future that no longer counts.
    read(monitor, 41, now, None)
    monitor = restart()
    read(monitor, 42, now + 1, None)
    assert [run[2] for run in stored(key)["runs"]] == [100, 42], stored(key)
    with patch.object(quota, "MAX_RUNS", 3):
        for step in range(5):
            read(monitor, 50 + step, now + 10 + step, None)
        assert [run[2] for run in stored(key)["runs"]] == [52, 53, 54]
    # Storage failing costs the trace, never the reading.
    with patch.object(db, "meta_set", side_effect=OSError("full")), \
            patch.object(quota.log, "exception") as logged:
        read(monitor, 60, now + 30, None)
        assert logged.called and monitor.payload(account)["sample"]["used_percent"] == 60

    good = {"format": 1, "runs": [[100, 200, 5, 9000], [200, 300, 6, None]]}
    assert quota.validate_persisted(db.connect()) == [(key, now + 14)]
    for name, value in ((key, None), (key, []), (key, dict(good, extra=1)), (key, dict(good, format=2)),
                        (key, dict(good, format=True)), (key, dict(good, runs=[])),
                        (key, dict(good, runs=[[100, 200, 5]])), (key, dict(good, runs=[[0, 200, 5, None]])),
                        (key, dict(good, runs=[[200, 100, 5, None]])), (key, dict(good, runs=[[1, 2, 5.0, None]])),
                        (key, dict(good, runs=[[1, 2, 101, None]])), (key, dict(good, runs=[[1, 2, 5, 0]])),
                        (key, dict(good, runs=[[5, 9, 5, None], [8, 10, 6, None]])),
                        (key, dict(good, runs=[[1, 2, 5, None]] * 513)),
                        ("quota_history.provider-x.week.someone", good)):
        db.meta_set(name, value)
        try:
            quota.validate_persisted(db.connect())
        except quota.ShapeError:
            pass
        else:
            raise AssertionError((name, value))
        if name != key:
            db.meta_del(name)
    db.meta_set(key, good)
    assert quota.validate_persisted(db.connect()) == [(key, 300)]

    # Start-up deletes a history nobody added to for longer than it is kept.
    fresh = "quota_history.provider-x.week." + "e" * 64
    db.meta_set(fresh, {"format": 1, "runs": [[now, now, 1, None]]})

    class App:
        on_startup = []
    quota.register(App)
    asyncio.run(App.on_startup[0](App))
    assert stored(key) is None and stored(fresh)
    db.meta_del(fresh)


async def checks():
    now = time.time()
    A, B = "a" * 64, "b" * 64
    with patch("puppy.state_stream.wake") as wake:
        monitor = quota.Monitor("provider", "bucket")
        monitor.observe(A, A, quota.weekly_sample(42, now + 500, now))
        assert monitor.payload(A)["sample"]["used_percent"] == 42
        monitor.observe(A, A, quota.weekly_sample(12, now + 500, now - 10))
        assert monitor.payload(A)["sample"]["used_percent"] == 42
        monitor.observe(B, A, quota.weekly_sample(55, now + 500, now + 1))
        assert monitor.payload(B)["sample"] is None
        assert monitor.payload(A)["sample"] is None  # switching back cannot resurrect it
        monitor.observe(A, A, quota.weekly_sample(42, now - 1, now))
        assert monitor.payload(A)["sample"] is None
        assert wake.called
    assert quota.weekly_sample(True, now) is None
    assert quota.weekly_sample(float("nan"), now) is None
    assert quota.weekly_sample(-1, now) is None
    assert quota.account_key("p", "user", None) is None
    assert quota.account_key("a", "b", "c") != quota.account_key("a", "bc")

    auth_path = ROOT / "codex" / "auth.json"
    write(auth_path, codex_auth())
    identity = codex._quota_identity()
    assert identity and len(identity) == 64
    write(auth_path, codex_auth(nonce="rotated-token"))
    assert codex._quota_identity() == identity
    write(auth_path, codex_auth(user="user-b"))
    assert codex._quota_identity() != identity
    write(auth_path, codex_auth(account="workspace-b"))
    assert codex._quota_identity() != identity
    mismatched = codex_auth()
    mismatched["tokens"]["account_id"] = "workspace-b"
    write(auth_path, mismatched)
    assert codex._quota_identity() is None
    for bad in ({}, {"auth_mode": "apikey"}, {"auth_mode": "chatgpt", "tokens": []},
                {"auth_mode": "chatgpt", "tokens": {"id_token": "not-a-token"}}):
        write(auth_path, bad)
        assert codex._quota_identity() is None
    write(auth_path, codex_auth())
    with patch.dict(os.environ, {"OPENAI_API_KEY": "private-api-key"}):
        assert codex._quota_identity() is None

    driver = codex.CodexDriver()
    context = driver.turn_context({"cwd": str(ROOT)}, True, "hello", "pin")
    limits = {"limitId": "codex", "secondary": {
        "windowDurationMins": 10080, "usedPercent": 42, "resetsAt": now + 3600}}
    with patch("puppy.state_stream.wake"):
        driver.parse_line(json.dumps({"method": "account/rateLimits/updated", "params": {
            "rateLimits": limits}}), context)
        monitor = driver._extra_status()["usage_monitor"]
        assert monitor["account"] == identity and monitor["sample"]["used_percent"] == 42
        assert all(secret not in json.dumps(monitor) for secret in
                   ("private-access", "private-refresh", "user-a", "workspace-a"))
        # Same duration, different bucket must not replace Codex's week.
        other = {**limits, "limitId": "other-model", "secondary": {
            **limits["secondary"], "usedPercent": 99}}
        driver._observe_quota(other, identity, now + 1)
        assert driver._extra_status()["usage_monitor"]["sample"]["used_percent"] == 42
        # A slow account read must not overwrite a live update which arrived meanwhile.
        driver._observe_quota(limits, identity, now - 20)
        assert driver._extra_status()["usage_monitor"]["sample"]["observed_at"] > now - 20
        write(auth_path, codex_auth(user="user-b"))
        driver._observe_quota(limits, context["quota_identity"])
        assert driver._extra_status()["usage_monitor"]["sample"] is None
        auth_path.unlink()
        assert driver._extra_status()["usage_monitor"]["account"] is None

    config_path = ROOT / "claude" / ".claude.json"
    write(config_path, claude_auth())
    write(ROOT / "claude" / ".credentials.json", {"secret": "never-read"})
    owner = claude._quota_account()
    assert owner["key"]
    driver = claude.ClaudeDriver()
    verdict = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
               "orgId": owner["org_id"], "email": owner["email"]}
    async def auth_probe(*args):
        return 0, json.dumps(verdict)
    with patch.object(driver, "_run_probe", auth_probe):
        await driver._auth_status()
    assert driver._extra_status()["usage_monitor"]["account"] == owner["key"]
    account = {"apiProvider": "firstParty", "subscriptionType": "max",
               "email": owner["email"], "organization": owner["organization"]}
    context = driver.turn_context({}, True, "hello", "pin")
    with patch("puppy.state_stream.wake"):
        driver.parse_line(init_reply(account), context)
        driver.parse_line(rate_event(), context)
        monitor = driver._extra_status()["usage_monitor"]
        assert monitor["sample"]["used_percent"] == 40
        assert monitor["account"] == owner["key"]
        assert "example.invalid" not in json.dumps(monitor)
        driver.parse_line(rate_event(0.99, "seven_day_overage_included"), context)
        assert driver._extra_status()["usage_monitor"]["sample"]["used_percent"] == 40
        for override in ({"apiProvider": "bedrock"}, {"apiKeySource": "apiKeyHelper"},
                         {"tokenSource": "CLAUDE_CODE_OAUTH_TOKEN"}, {"email": "different"}):
            other_context = driver.turn_context({}, True, "other", "pin")
            driver.parse_line(init_reply({**account, **override}), other_context)
            driver.parse_line(rate_event(0.99), other_context)
            assert driver._extra_status()["usage_monitor"]["sample"]["used_percent"] == 40
        write(config_path, claude_auth(org="organization-b"))
        driver.parse_line(rate_event(0.99), context)
        assert driver._extra_status()["usage_monitor"]["sample"] is None
        assert driver._extra_status()["usage_monitor"]["account"] is None
        # A reply for the old login cannot establish the new identity.
        driver.parse_line(init_reply(account), context)
        assert driver._quota_identity() is None
    with patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "https://example.invalid"}):
        assert not claude._quota_account()
    (ROOT / "claude" / ".credentials.json").unlink()
    assert not claude._quota_account()
    print("PASS: quota identities, bucket isolation, login races, freshness, privacy and the kept days")


try:
    with patch.dict(os.environ, {"CODEX_HOME": str(ROOT / "codex"),
                                 "CLAUDE_CONFIG_DIR": str(ROOT / "claude")}):
        history_checks()
        asyncio.run(checks())
finally:
    shutil.rmtree(ROOT)
