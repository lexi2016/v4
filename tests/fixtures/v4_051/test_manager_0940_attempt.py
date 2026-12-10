from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from v4_core.runner.plan import SessionScope, plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher, TaskContext
from v4_core.runner.plan_ledger import CaptureEvidence, PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.workflow_owner import WorkflowOwner
from v4_core.config import V4Config


DAY = "2026-12-11"
KEY = "fixed:0940:manager_open_observation"
STAGE_KEY = "fixed:0940:main_stage"
SLOT = "STAGE_0935_0940"
RELEASE = "a"*64
SOURCE = "d"*64


def at(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}+08:00")


@pytest.fixture
def scope(tmp_path):
    config = V4Config(tmp_path, tmp_path / "data", tmp_path / "data/state.db",
                      tmp_path / "data/bars", tmp_path / "logs", api_port=18874,
                      enable_native_workflows=True)
    ledger = PlanLedger(config.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    ledger.register(DAY, plan_for_date(DAY, include_manager_open_observation=True), at=at("08:00:00"))
    calendar = SimpleNamespace(sha256="c"*64, session=lambda market, day:
                               SimpleNamespace(open_at=at("09:30:00"), close_at=at("15:00:00")))
    owners = NativePlanOwners(config, calendar=calendar, clock=lambda: at("09:40:25"), ledger=ledger,
                              require_scope=lambda *_args, **_kwargs: None)
    return owners, ledger, WorkflowOwner(config)


def test_plan_declares_0940_manager_independently_at_the_same_slot():
    events = {event.key: event for event in plan_for_date(DAY, include_manager_open_observation=True)}
    assert KEY not in {event.key for event in plan_for_date(DAY)}
    assert events[KEY].scheduled_for == events[STAGE_KEY].scheduled_for == at("09:40:00")
    assert events[KEY].task != events[STAGE_KEY].task


def test_waits_for_exact_natural_stage_and_publishes_same_attempt_observation(scope):
    owners, ledger, owner = scope
    spec = ledger.read(DAY)["events"][KEY]["spec"]
    assert owners.resolve_source(spec, at("09:40:02"), "NATURAL").status == "WAITING_INPUT"
    stage_attempt = ledger.claim(DAY, STAGE_KEY, at=at("09:40:02"), release_sha256=RELEASE)
    stage_run = stage_attempt["attempt_id"]
    with owner.publications.transaction() as commit:
        stage = owner.publications.publish(DAY, "stage", SLOT, {"stage": SLOT, "markets": {
            "HK": {"data_origin": "NATIVE_RAW_RANKED", "data_completeness": "PARTIAL",
                   "gaps": ["FIXTURE_SOURCE_PARTIAL"], "rows": [{"symbol": "00001.HK"}]}}},
            input_sha256=SOURCE, observed_at=at("09:40:10").isoformat(), mode="NATURAL", run_id=stage_run)
    assert owners.resolve_source(spec, at("09:40:10"), "NATURAL").status == "WAITING_INPUT"
    ledger.complete(DAY, STAGE_KEY, stage_run, at=at("09:40:11"), status="PARTIAL",
                    refs=(f"native:stage/{SLOT}:{stage['publication_id']}", f"native:composite:{commit.publication_id}"),
                    capture=CaptureEvidence(SOURCE, at("09:40:00")))
    decision = owners.resolve_source(spec, at("09:40:12"), "NATURAL")
    assert decision.status == "READY"
    manager = ledger.claim(DAY, KEY, at=at("09:40:13"), release_sha256=RELEASE, session_scopes=decision.session_scopes)
    context = TaskContext(DAY, KEY, spec["task"], at("09:40:00"), None, None, manager["attempt_id"], "NATURAL",
                          RELEASE, decision.session_scopes, None, lambda: None)
    result = owners.tasks[spec["task"]](context)
    observation = owner.publications.read(DAY, "manager", "0940")
    assert result.status == "PARTIAL"
    assert observation["run_id"] == manager["attempt_id"] != stage_run
    assert observation["payload"]["source_binding"]["stage_attempt_id"] == stage_run
    assert observation["payload"]["source_binding"]["input_sha256"] == SOURCE
    assert observation["payload"]["lanes"]["hk_core"]["rows"] == [{"symbol": "00001.HK"}]


def test_0935_or_recovery_cannot_authorize_0940(scope):
    owners, ledger, owner = scope
    spec = ledger.read(DAY)["events"][KEY]["spec"]
    with owner.publications.transaction():
        owner.publications.publish(DAY, "stage", "STAGE_0930_0935", {"markets": {}},
            input_sha256=SOURCE, observed_at=at("09:35:10").isoformat(), mode="NATURAL", run_id="older")
    assert owners.resolve_source(spec, at("09:40:02"), "NATURAL").status == "WAITING_INPUT"
    assert owners.resolve_source(spec, at("09:40:02"), "RECOVERY").status == "BLOCKED"


@pytest.mark.parametrize(("state", "expected"), [
    ("DONE", 0), ("PARTIAL", 3), ("FAILED", 2),
])
def test_attempt_receipt_contains_typed_logical_exit_code(scope, state, expected):
    _, ledger, _ = scope
    attempt = ledger.claim(DAY, STAGE_KEY, at=at("09:40:02"), release_sha256=RELEASE)
    saved = ledger.complete(DAY, STAGE_KEY, attempt["attempt_id"], at=at("09:40:20"), status=state,
                            refs=("native:verified",), capture=CaptureEvidence(SOURCE, at("09:40:00")))
    assert saved["exit_code"] == expected and saved["exit_code_kind"] == "NATIVE_LOGICAL_SLOT"
    assert ledger.read(DAY)["events"][STAGE_KEY]["attempts"][-1]["exit_code"] == expected


def test_late_deployment_does_not_create_historical_manager_miss(scope):
    owners, ledger, _ = scope
    now = at("11:15:00")
    dispatch = PlanDispatcher(ledger, clock=lambda: now, release_sha256=RELEASE,
                              resolve_source=owners.resolve_source, owners=owners.tasks)
    # Mimic a day originally registered under the predecessor, without altering any other keys.
    ledger = PlanLedger(ledger.root / "late", origin="NATURAL_ADMITTED_OWNER")
    dispatch.ledger = ledger
    ledger.register(DAY, (event for event in plan_for_date(DAY) if event.key != KEY), at=at("08:00:00"))
    before = ledger.read(DAY)
    dispatch._add_current_declarations(DAY, now, before["events"])
    assert ledger.read(DAY) == before
    tomorrow = (now + timedelta(days=1)).replace(hour=7)
    dispatch._ensure_elapsed_dates(tomorrow)
    assert KEY in ledger.read(tomorrow.date().isoformat())["events"]


def test_closed_calendars_emit_independent_noop_with_exit_zero(scope):
    owners, ledger, _ = scope
    owners.calendar.session = lambda *_args: None
    clock = at("09:40:06")
    dispatch = PlanDispatcher(ledger, clock=lambda: clock, release_sha256=RELEASE,
                              resolve_source=owners.resolve_source, owners=owners.tasks)
    result = dispatch.run_due(DAY, KEY)
    assert result["status"] == "DONE"
    assert result["business_outcome"] == "NOOP" and result["exit_code"] == 0
    assert result["reason"] == "NOOP:NATIVE_MANAGER_0940_HK_CONNECT_CLOSED"
    assert ledger.read(DAY)["events"][STAGE_KEY]["attempts"] == []


def test_a_only_session_has_no_hk_manager_observation(scope):
    owners, ledger, _ = scope
    owners.calendar.session = lambda market, *_args: object() if market == "A" else None
    spec = ledger.read(DAY)["events"][KEY]["spec"]
    decision = owners.resolve_source(spec, at("09:40:02"), "NATURAL")
    assert decision.status == "READY" and decision.session_scopes == ()
    assert decision.reason == "NATIVE_MANAGER_0940_HK_CONNECT_CLOSED"


def test_effective_early_a_1555_five_minute_window_is_preserved():
    for enabled in (False, True):
        events = {event.key: event for event in plan_for_date(DAY, include_manager_open_observation=enabled)}
        assert events["fixed:1555:a_daily_early"].claim_before == at("16:00:00")
