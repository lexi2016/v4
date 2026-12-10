"""Timed source admission preserves role, natural deadline and truthful exit status."""
from datetime import datetime, timedelta

import pytest

from ops.release_overlays.v4_050.plan_public_morning_sources_addon import (
    OPERATIONS, guarded_fetch, owner_window, stage_operation,
)


DAY = "2026-12-10"


def at(value):
    return datetime.fromisoformat(f"{DAY}T{value}+08:00")


class Calendar:
    def __init__(self, markets):
        self.markets = frozenset(markets)

    def session(self, market, day):
        assert day == DAY
        return object() if market in self.markets else None


@pytest.mark.parametrize(("op", "at_time", "markets"), [
    ("0800-hk-daily", "08:00:00", ("HK", "HK_CONNECT")), ("0800-membership", "08:00:00", ("HK_CONNECT",)),
    ("0830-market-context", "08:30:00", ("A",)),
])
def test_owner_clock_uses_exact_trade_window(op, at_time, markets):
    start = at(at_time)
    assert owner_window(op, Calendar(markets), start, timedelta(minutes=2)) == start
    with pytest.raises(ValueError, match="SESSION_CLOSED"):
        owner_window(op, Calendar([]), start, timedelta(minutes=2))
    with pytest.raises(ValueError, match="OUTSIDE_WINDOW"):
        owner_window(op, Calendar(markets), start + timedelta(minutes=2), timedelta(minutes=2))


def test_registry_does_not_allow_hosts_from_another_role():
    seen = []
    fetch = guarded_fetch(lambda *a, **k: seen.append((a, k)) or b"public", {"query.sse.com.cn"},
                          at("08:02:00"), lambda: at("08:00:00"))
    assert fetch("https://query.sse.com.cn/commonQuery.do", 10, allowed={"query.sse.com.cn"}) == b"public"
    with pytest.raises(ValueError, match="HOST_OUTSIDE_SCOPE"):
        fetch("https://query1.finance.yahoo.com/abc", 10, allowed={"query1.finance.yahoo.com"})
    assert len(seen) == 1
    fetch("https://query.sse.com.cn/commonQuery.do", 10,
          allowed={"query.sse.com.cn", "www.szse.cn"})
    assert seen[-1][1]["allowed"] == {"query.sse.com.cn"}


def test_verified_partial_payload_stages_with_explicit_non_success_exit():
    role = OPERATIONS["0800-hk-daily"].role
    stage = lambda _home, _day, members: {"status": "STAGED", "roles": sorted(members), "pin": "a" * 64}
    clock = lambda: at("08:00:30")
    capture = lambda: {"status": "PARTIAL", "payloads": {role: b"exact"}, "captured": 75, "failed": 25}
    result, code = stage_operation(role, DAY, None, at("08:02:00"), clock, capture, stage)
    assert code == 2
    assert result["status"] == "PARTIAL" and result["captured"] == 75 and result["failed"] == 25
    assert result["pin"] == "a" * 64


@pytest.mark.parametrize(("observed", "payload", "reason"), [
    ("08:02:00", {"announcements/connect-membership": b"exact"}, "OUTSIDE_WINDOW"),
    ("08:00:31", {"workbench/hk-daily": b"unrelated"}, "PAYLOAD_SCOPE"),
])
def test_never_stages_late_or_wrong_role(observed, payload, reason):
    operation = OPERATIONS["0800-membership"]
    with pytest.raises(ValueError, match=reason):
        stage_operation(operation.role, DAY, None, at("08:02:00"), lambda: at(observed),
                        lambda: {"status": "READY", "payloads": payload},
                        lambda *_: pytest.fail("unbound stage must never be written"))


def test_atomic_stage_completion_past_deadline_reports_missed():
    operation = OPERATIONS["0800-membership"]
    ticks = iter([at("08:01:59.800000"), at("08:02:00.000001")])
    stage = lambda _home, _day, members: {"status": "STAGED", "roles": sorted(members), "pin": "a" * 64}
    capture = lambda: {"status": "READY", "payloads": {operation.role: b"exact"}}
    result, code = stage_operation(operation.role, DAY, None, at("08:02:00"), lambda: next(ticks), capture, stage)
    assert result["status"] == "CANNOT_CONFIRM"
    assert result["reason"] == "PUBLIC_MORNING_STAGE_COMPLETED_AFTER_CLAIM"
    assert code == 2


@pytest.mark.parametrize("single_market", ["HK", "HK_CONNECT"])
def test_hk_daily_requires_both_paired_market_sessions(single_market):
    with pytest.raises(ValueError, match="SESSION_CLOSED"):
        owner_window("0800-hk-daily", Calendar([single_market]), at("08:00:00"), timedelta(minutes=2))


def test_only_short_contention_retries_same_captured_bytes():
    from ops.release_overlays.v4_050.plan_public_morning_sources_addon import stage_with_lease_retry

    class Busy(RuntimeError):
        pass

    recorded = []
    payload = {"announcements/connect-membership": b"exact"}

    def stage(home, day, members):
        recorded.append(members)
        if len(recorded) == 1:
            raise Busy
        return {"status": "STAGED"}

    delays = []
    run = stage_with_lease_retry(stage, Busy, at("08:02:00"), lambda: at("08:01:00"), delays.append)
    assert run(None, DAY, payload) == {"status": "STAGED"}
    assert recorded == [payload, payload] and recorded[0] is recorded[1] and delays == [0.05]

    recorded.clear()
    run = stage_with_lease_retry(stage, Busy, at("08:02:00"), lambda: at("08:01:59.960000"), delays.append)
    with pytest.raises(Busy):
        run(None, DAY, payload)
    assert recorded == [payload] and delays == [0.05]
