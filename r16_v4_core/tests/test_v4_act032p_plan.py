from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from v4_core.runner import cli, schedule
from v4_core.runner.plan import DYNAMIC_EVENT_TYPES, SessionScope, dynamic_event, fixed_windows, plan_for_date
from v4_core.runner.plan_ledger import PlanConflict, PlanLedger, RecoveryInput


DAY = "2026-12-01"
NEXT = "2026-12-02"
CURRENT_RELEASE = "a" * 64
NEXT_RELEASE = "b" * 64
INPUT_SHA = "c" * 64


def beijing(clock, day=DAY):
    return datetime.fromisoformat(f"{day}T{clock}:00+08:00")


def create(ledger, *, day=DAY, at=None):
    ledger.register(day, plan_for_date(day), at=at or beijing("00:00", day))


def event_key(clock, task):
    return f"fixed:{clock.replace(':', '')}:{task}"


def get(ledger, key, *, day=DAY):
    return ledger.read(day)["events"][key]


def test_fixed_registry_retains_existing_31_and_adds_exactly_required_seven():
    exact_original = {
        (7, 0), (8, 0), (8, 30), (9, 0), (9, 25), (9, 35), (9, 40), (9, 45),
        (10, 0), (10, 30), (11, 0), (11, 30), (12, 0), (13, 0), (13, 15), (14, 0),
        (15, 0), (15, 30), (15, 40), (15, 55), (16, 0), (16, 10), (16, 30),
        (17, 0), (17, 20), (17, 30), (18, 0), (19, 0), (20, 0), (21, 0), (21, 15),
    }
    new = {(1, 0), (2, 0), (6, 30), (8, 10), (8, 50), (22, 0), (23, 0)}
    assert cli.NATIVE_WORKFLOW_WINDOWS is schedule.NATIVE_WORKFLOW_WINDOWS
    assert set(schedule.NATIVE_WORKFLOW_WINDOWS) == exact_original
    assert fixed_windows() == tuple(sorted(exact_original | new))
    events = plan_for_date(DAY)
    assert {(event.scheduled_for.hour, event.scheduled_for.minute)
            for event in events if event.trigger == "fixed"} == set(fixed_windows())
    assert {event.key for event in events} >= {
        "fixed:0800:preopen_market_inputs", "fixed:0810:formal_preopen_publish",
        "fixed:0830:preopen_market_context", "fixed:0850:preopen_pool_freeze",
        "fixed:1530:a_daily_preflight", "fixed:1530:hourly_research",
        "fixed:1540:a_daily_primary", "fixed:1555:main_stage", "fixed:1555:a_daily_early",
        "fixed:1610:a_daily_retry", "fixed:1610:manager_workbench",
        "fixed:1900:evening", "fixed:1900:hourly_research",
    }
    assert len(DYNAMIC_EVENT_TYPES) == 4
    deferred = [event for event in events if event.trigger == "chart_review"]
    assert len(deferred) == 1
    assert (deferred[0].scheduled_for.hour, deferred[0].recovery) == (3, "DEFERRED_USER")


def test_tomorrow_registration_at_1906_cannot_revoke_today_evening(tmp_path):
    ledger = PlanLedger(tmp_path)
    create(ledger)
    at_1906 = beijing("19:06")
    create(ledger, day=NEXT, at=at_1906)
    # Reopening the ledger models startup under a new immutable release.
    restarted = PlanLedger(tmp_path)
    for clock, task in [("20:00", "hourly_research"), ("21:00", "hourly_research"),
                        ("21:15", "review"), ("22:00", "hourly_research"),
                        ("23:00", "hourly_research")]:
        key = event_key(clock, task)
        assert get(restarted, key)["state"] == "NOT_DUE"
        assert restarted.claim(NEXT, key, at=beijing(clock), release_sha256=NEXT_RELEASE) is None
        claim = restarted.claim(DAY, key, at=beijing(clock), release_sha256=NEXT_RELEASE)
        assert claim["execution_mode"] == "NATURAL"
        restarted.complete(DAY, key, claim["attempt_id"], at=beijing(clock), status="DONE",
                           refs=(f"publication:{clock}",))
        assert get(restarted, key)["attempts"][-1]["refs"] == [f"publication:{clock}"]
        assert get(restarted, key, day=NEXT)["state"] == "NOT_DUE"


def test_wake_missed_allows_only_bound_durable_recovery(tmp_path):
    ledger = PlanLedger(tmp_path)
    create(ledger)
    stage_key = event_key("09:35", "main_stage")
    research_key = event_key("20:00", "hourly_research")
    assert ledger.claim(DAY, research_key, at=beijing("20:00"), release_sha256=CURRENT_RELEASE,
                        inputs_ready=False) is None
    assert get(ledger, research_key)["state"] == "WAITING_INPUT"
    wake = beijing("01:00", NEXT)
    expired = ledger.reconcile(DAY, at=wake)
    assert expired[stage_key] == expired[research_key] == "MISSED"
    assert get(ledger, "dynamic:chart_review_deferred:user")["state"] == "DEFERRED_USER"
    assert ledger.claim(DAY, research_key, at=wake, release_sha256=CURRENT_RELEASE) is None
    with pytest.raises(PlanConflict, match="INPUT_IDENTITY"):
        ledger.recover(DAY, research_key, at=wake,
                       evidence=RecoveryInput(NEXT, research_key, INPUT_SHA, wake))
    with pytest.raises(PlanConflict, match="NOT_RECOVERABLE"):
        ledger.recover(DAY, stage_key, at=wake, evidence=RecoveryInput(DAY, stage_key, INPUT_SHA, wake))
    ledger.recover(DAY, research_key, at=wake, evidence=RecoveryInput(DAY, research_key, INPUT_SHA, wake))
    assert get(ledger, research_key)["state"] == "RECOVERY"
    attempt = ledger.claim(DAY, research_key, at=wake, release_sha256=NEXT_RELEASE)
    assert attempt["execution_mode"] == "RECOVERY"
    assert attempt["recovery_input"]["source_sha256"] == INPUT_SHA
    ledger.complete(DAY, research_key, attempt["attempt_id"], at=wake, status="DONE", refs=("same-day-source",))
    assert [item["state"] for item in get(ledger, research_key)["history"]] == [
        "NOT_DUE", "WAITING_INPUT", "MISSED", "RECOVERY", "RUNNING", "DONE",
    ]


def test_abandoned_attempt_expiry_and_stale_completion(tmp_path):
    ledger = PlanLedger(tmp_path)
    create(ledger)
    key = event_key("19:00", "evening")
    start = beijing("19:00")
    initial = ledger.claim(DAY, key, at=start, release_sha256=CURRENT_RELEASE, lease_seconds=60)
    assert ledger.claim(DAY, key, at=start, release_sha256=NEXT_RELEASE) is None
    ledger.heartbeat(DAY, key, initial["attempt_id"], at=start + timedelta(seconds=30), lease_seconds=90)
    assert key not in ledger.reconcile(DAY, at=beijing("19:01"))
    assert ledger.reconcile(DAY, at=beijing("19:02"))[key] == "FAILED"
    recovery_time = beijing("19:05")
    ledger.recover(DAY, key, at=recovery_time, evidence=RecoveryInput(DAY, key, INPUT_SHA, recovery_time))
    retry = ledger.claim(DAY, key, at=recovery_time, release_sha256=NEXT_RELEASE)
    assert retry["attempt_id"] != initial["attempt_id"]
    with pytest.raises(PlanConflict, match="NOT_ACTIVE"):
        ledger.complete(DAY, key, initial["attempt_id"], at=recovery_time,
                        status="DONE", refs=("late-stale-writer",))
    ledger.complete(DAY, key, retry["attempt_id"], at=recovery_time, status="PARTIAL", refs=("verified",))
    assert [attempt["status"] for attempt in get(ledger, key)["attempts"]] == ["FAILED", "PARTIAL"]


def test_dynamic_events_record_date_scopes_and_conflicts_are_atomic(tmp_path):
    ledger = PlanLedger(tmp_path)
    close = datetime(2026, 12, 1, 21, tzinfo=timezone.utc)
    event = dynamic_event("us_verified_close", "us_close_verification", close, occurrence="nyse-20261201",
                          condition_ref="calendar:nyse/pinned-close",
                          session_scopes=(SessionScope("US", DAY, NEXT),))
    assert event.execution_date == NEXT
    assert event.scheduled_for == beijing("05:00", NEXT)
    create(ledger, day=NEXT)
    ledger.register(NEXT, [event], at=beijing("02:00", NEXT))
    path = Path(tmp_path, NEXT, "plan.json")
    original = path.read_bytes()
    ledger.register(NEXT, [event], at=beijing("04:00", NEXT))
    assert path.read_bytes() == original
    spec = get(ledger, event.key, day=NEXT)["spec"]
    assert spec["session_scopes"] == [{"market": "US", "source_session": DAY, "observation_date": NEXT}]
    visibility = dynamic_event("stage_followup", "opening_visibility", beijing("09:37", NEXT),
                               occurrence="a-hk", condition_ref="stage:0930-0935")
    with pytest.raises(PlanConflict, match="SPEC_CONFLICT"):
        ledger.register(NEXT, [visibility, replace(event, condition_ref="different")], at=beijing("04:00", NEXT))
    assert path.read_bytes() == original


def test_hk_and_hk_connect_use_independent_sessions(tmp_path):
    ledger = PlanLedger(tmp_path)
    create(ledger)
    key = event_key("20:00", "hourly_research")
    attempt = ledger.claim(DAY, key, at=beijing("20:00"), release_sha256=CURRENT_RELEASE, session_scopes=(
        SessionScope("HK", DAY, NEXT), SessionScope("HK_CONNECT", "2026-11-30", NEXT),
    ))
    assert attempt["session_scopes"] == [
        {"market": "HK", "source_session": DAY, "observation_date": NEXT},
        {"market": "HK_CONNECT", "source_session": "2026-11-30", "observation_date": NEXT},
    ]
