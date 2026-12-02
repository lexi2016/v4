from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
import json

from test_v4_act032p_session_calendar import pinned_calendar

from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher, SourceDecision, TaskResult
from v4_core.runner.plan_dynamic_events import CalendarPlanEvents
from v4_core.runner.plan_ledger import PlanLedger


RELEASE = "a" * 64


def at(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}:00+08:00")


def make(ledger, clock, *, event_source=None, owners=None):
    return PlanDispatcher(ledger, clock=clock, release_sha256=RELEASE, owners=owners or {},
                          resolve_source=lambda *_: SourceDecision("READY", "fixture"), event_source=event_source)


def test_nyse_holiday_early_close_and_full_close_use_exchange_clock(pinned_calendar):
    events = CalendarPlanEvents(pinned_calendar)
    holiday = "2026-11-27"
    assert events(holiday, at(holiday, "05:00")).events == ()
    fixtures = [
        ("2026-11-28", "2026-11-27", "02:15"),  # Friday after Thanksgiving, 13:00 ET plus buffer.
        ("2026-12-02", "2026-12-01", "05:15"),  # Winter full day, 16:00 ET plus buffer.
        ("2026-06-03", "2026-06-02", "04:15"),  # EDT full day, 16:00 ET plus buffer.
    ]
    for execution, session, clock in fixtures:
        report = events(execution, at(execution, "00:00"))
        event, = report.events
        assert report.cannot_confirm == () and event.scheduled_for == at(execution, clock)
        assert event.execution_date == execution
        assert event.condition_ref == f"nyse-calendar:{pinned_calendar.sha256}:{session}"
        scope, = event.session_scopes
        assert (scope.market, scope.source_session, scope.observation_date) == ("US", session, session)


def test_us_dynamic_key_is_persisted_once_and_remains_blocked_without_owner(tmp_path, pinned_calendar):
    day, target = "2026-11-28", "dynamic:us_close_verification:nyse-2026-11-27"
    clock = [at(day, "01:50")]
    ledger = PlanLedger(tmp_path)
    first = make(ledger, lambda: clock[0], event_source=CalendarPlanEvents(pinned_calendar))
    assert first.tick()["events"] == {}
    assert ledger.read(day)["events"][target]["state"] == "NOT_DUE"
    clock[0] = at(day, "02:00")
    assert f"{day}/{target}" not in first.tick()["events"]
    assert ledger.read(day)["events"][target]["state"] == "NOT_DUE"
    clock[0] = at(day, "02:15")
    second = make(PlanLedger(tmp_path), lambda: clock[0], event_source=CalendarPlanEvents(pinned_calendar))
    assert second.tick()["events"][f"{day}/{target}"]["reason"] == "BLOCKED:OWNER_ADAPTER_UNBOUND"
    saved = ledger.read(day)["events"][target]
    assert len(saved["attempts"]) == 1
    assert second.tick()["events"].get(f"{day}/{target}") is None
    assert ledger.read(day)["events"][target] == saved


def test_unbuffered_legacy_declaration_conflicts_without_rewriting_attempt(tmp_path, pinned_calendar):
    day = "2026-12-02"
    now = at(day, "05:15")
    source = CalendarPlanEvents(pinned_calendar)
    official, = source(day, now).events
    earlier = timedelta(minutes=15)
    old = replace(official, scheduled_for=official.scheduled_for - earlier,
                  claim_before=official.claim_before - earlier)
    ledger = PlanLedger(tmp_path)
    ledger.register(day, [old], at=old.scheduled_for)
    claim = ledger.claim(day, old.key, at=old.scheduled_for, release_sha256=RELEASE)
    ledger.complete(day, old.key, claim["attempt_id"], at=old.scheduled_for, status="DONE", refs=("fixture:old-attempt",))
    original = ledger.read(day)["events"][old.key]

    called = []
    result = make(ledger, lambda: now, event_source=source, owners={old.task: called.append}).tick()
    assert result["ledger_issues"][day]["conditions"] == [f"DYNAMIC_EVENT_DECLARATION_CONFLICT:{old.key}"]
    assert ledger.read(day)["events"][old.key] == original and called == []


def test_wake_reconciliation_is_declared_only_with_independently_bound_receipt(tmp_path, pinned_calendar):
    day = "2026-11-27"
    clock = [at(day, "07:12")]
    ledger = PlanLedger(tmp_path)
    no_source = make(ledger, lambda: clock[0], event_source=CalendarPlanEvents(pinned_calendar))
    no_source.tick()
    assert not any("wake_reconciliation" in key for key in ledger.read(day)["events"])
    raw = json.dumps({"schema": "v4.host_wake.receipt.v1", "event": "HOST_WAKE",
                      "source": "DARWIN_POWER_LOG", "observed_at": clock[0].isoformat()}).encode()
    invalid = make(ledger, lambda: clock[0], event_source=CalendarPlanEvents(
        pinned_calendar, wake_receipts=lambda _: [(raw, "f" * 64)]))
    assert invalid.tick()["ledger_issues"][day]["conditions"] == ["HOST_WAKE_RECEIPT_UNVERIFIED"]
    assert not any("wake_reconciliation" in key for key in ledger.read(day)["events"])
    source_sha = sha256(raw).hexdigest()
    source = CalendarPlanEvents(pinned_calendar, wake_receipts=lambda _: [(raw, source_sha), (raw, source_sha)])
    dispatcher = make(ledger, lambda: clock[0], event_source=source)
    result = dispatcher.tick()
    key = f"dynamic:wake_reconciliation:{source_sha}"
    assert result["events"][f"{day}/{key}"]["reason"] == "BLOCKED:OWNER_ADAPTER_UNBOUND"
    assert ledger.read(day)["events"][key]["spec"]["condition_ref"] == f"wake-receipt:{source_sha}"
    assert len(ledger.read(day)["events"][key]["attempts"]) == 1


def test_new_current_day_event_preserves_existing_attempt_identity(tmp_path):
    day = "2026-12-01"
    now = at(day, "16:10")
    ledger = PlanLedger(tmp_path)
    old, added = "fixed:1610:a_daily_retry", "fixed:1610:manager_workbench"
    ledger.register(day, [event for event in plan_for_date(day) if event.key != added], at=now)
    first = ledger.claim(day, old, at=now, release_sha256=RELEASE)
    ledger.complete(day, old, first["attempt_id"], at=now, status="DONE", refs=("fixture:existing",))
    previous = ledger.read(day)["events"][old]
    outcome = make(ledger, lambda: now, owners={
        "manager_workbench": lambda _: TaskResult("DONE", ("fixture:new",)),
    }).tick()
    assert outcome["events"][f"{day}/{added}"]["status"] == "DONE"
    assert f"{day}/{old}" not in outcome["events"]
    assert ledger.read(day)["events"][old] == previous


def test_release_append_after_window_marks_missed_without_executing(tmp_path):
    day = "2026-12-01"
    key = "fixed:1610:manager_workbench"
    now = at(day, "17:00")
    ledger = PlanLedger(tmp_path)
    ledger.register(day, [event for event in plan_for_date(day) if event.key != key], at=now)
    called = []
    outcome = make(ledger, lambda: now, owners={"manager_workbench": called.append}).tick()
    assert outcome["reconciled"][f"{day}/{key}"] == "MISSED"
    assert called == [] and ledger.read(day)["events"][key]["attempts"] == []


def test_skipped_date_recovers_proven_us_clock_with_no_natural_attempt(tmp_path, pinned_calendar):
    day, skipped, resumed = "2026-12-01", "2026-12-02", "2026-12-03"
    current = [at(day, "07:00")]
    wake_calls, owner_calls = [], []
    ledger = PlanLedger(tmp_path)

    def receipts(execution_date):
        wake_calls.append(execution_date)
        return ()

    source = CalendarPlanEvents(pinned_calendar, wake_receipts=receipts)
    make(ledger, lambda: current[0], event_source=source).tick()
    prior_key = "dynamic:us_close_verification:nyse-2026-11-30"
    earlier_record = ledger.read(day)["events"][prior_key]
    assert earlier_record["history"][0]["at"] == current[0].isoformat()
    current[0] = at(resumed, "00:00")
    outcome = make(PlanLedger(tmp_path), lambda: current[0], event_source=source,
                   owners={"us_close_verification": owner_calls.append}).tick()
    key = "dynamic:us_close_verification:nyse-2026-12-01"
    missed = ledger.read(skipped)["events"][key]
    assert missed["spec"]["scheduled_for"] == at(skipped, "05:15").isoformat()
    assert missed["state"] == outcome["reconciled"][f"{skipped}/{key}"] == "MISSED"
    assert missed["attempts"] == [] and owner_calls == []
    assert ledger.read(day)["events"][prior_key] == earlier_record
    assert wake_calls == [day, resumed]


def test_skipped_date_does_not_inherit_unseen_calendar_pin_or_mutate_known_day(tmp_path, pinned_calendar):
    day, skipped, resumed = "2026-12-01", "2026-12-02", "2026-12-03"
    prior = PlanLedger(tmp_path / "new-seal")
    make(prior, lambda: at(day, "07:00"), event_source=CalendarPlanEvents(pinned_calendar)).tick()
    raw = pinned_calendar.raw + b"\n"
    different_pin = SessionCalendar.from_bytes(raw, sha256(raw).hexdigest())
    make(prior, lambda: at(resumed, "00:00"), event_source=CalendarPlanEvents(different_pin)).tick()
    key = "dynamic:us_close_verification:nyse-2026-12-01"
    assert key not in prior.read(skipped)["events"]
    assert prior.read(skipped)["events"]["fixed:0700:preopen_research"]["state"] == "MISSED"

    existing = PlanLedger(tmp_path / "already-declared")
    source = CalendarPlanEvents(pinned_calendar)
    make(existing, lambda: at(day, "07:00"), event_source=source).tick()
    existing.register(skipped, plan_for_date(skipped), at=at(skipped, "00:00"))
    make(existing, lambda: at(resumed, "00:00"), event_source=source).tick()
    assert key not in existing.read(skipped)["events"]
