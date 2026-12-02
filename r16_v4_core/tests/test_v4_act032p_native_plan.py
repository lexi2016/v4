from datetime import datetime, timedelta
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from v4_core.config import V4Config
from v4_core.runner import cli, native_capture, native_source_capture, zsxq_capture
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger, RecoveryInput
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import writer_lease


DAY = "2026-12-01"
NEXT = "2026-12-02"
SOURCE = "a" * 64
PUBLICATION = "b" * 64
COMPOSITE = "c" * 64


def at(clock, day=DAY):
    return datetime.fromisoformat(f"{day}T{clock}+08:00")


class Timebox:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


def test_native_owner_scopes_hourly_stage_visibility_and_preserves_recovery_sha(tmp_path):
    running = Timebox(at("22:00:00"))
    scoped_calls, calls, records = [], [], {}
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    ledger = PlanLedger(tmp_path / "ledger")

    class Owner:
        publications = SimpleNamespace(read=lambda day, kind, slot, **_: records.get((day, kind, slot)))

        def run_date(self, day, **kwargs):
            calls.append((day, kwargs))
            role, = kwargs["roles"]
            kind, slot = role.split("/")
            records[day, kind, slot] = {
                "publication_id": PUBLICATION, "observed_at": kwargs["asof"].isoformat(),
                "execution_mode": kwargs["mode"],
                "payload": {"markets": {"A": {"data_completeness": "READY_EMPTY"},
                                        "HK": {"data_completeness": "READY"}}},
            }
            return {"status": "READY", "composite_publication_id": COMPOSITE,
                    "publications": [{"kind": kind, "slot": slot, "input_sha256": SOURCE,
                                      "run_id": kwargs["run_id"], "publication_id": PUBLICATION}]}

    def admit(config, start, asof, *, requested_roles):
        assert config is cfg
        role, = requested_roles
        stamp = min(start, asof)
        return {"new_capture_verified": True, "sources": {role: {"sha256": SOURCE, "source_timestamp": stamp.isoformat()}}}

    def require(config, day, *, roles):
        assert config is cfg
        scoped_calls.append((day, roles))

    bindings = NativePlanOwners(cfg, calendar=SimpleNamespace(session=lambda *_: True), clock=running,
                               owner_factory=lambda _: Owner(), admit=admit, require_scope=require)
    dispatch = PlanDispatcher(ledger, clock=running, release_sha256=SOURCE, owners=bindings.tasks,
                              resolve_source=bindings.resolve_source)
    for clock, role in (("22:00:00", "research/2200"), ("23:00:00", "research/2300")):
        running.now = at(clock)
        outcome = dispatch.tick()["events"][f"{DAY}/fixed:{clock[:2]}00:hourly_research"]
        assert outcome["status"] == "DONE" and outcome["refs"][-1] == f"native:composite:{COMPOSITE}"
        assert calls[-1][1]["roles"] == {role}
        assert (DAY, frozenset({role})) in scoped_calls
    key = "fixed:2100:hourly_research"
    running.now = at("01:00:00", NEXT)
    ledger.recover(DAY, key, at=running(), evidence=RecoveryInput(DAY, key, "d" * 64, running()))
    rejected = dispatch.tick()["events"][f"{DAY}/{key}"]
    assert rejected["reason"] == "NATIVE_PLAN_RECOVERY_INPUT_SHA_MISMATCH"
    assert len(calls) == 2
    ledger.recover(DAY, key, at=running(), evidence=RecoveryInput(DAY, key, SOURCE, running()))
    recovered = dispatch.tick()["events"][f"{DAY}/{key}"]
    assert recovered["execution_mode"] == "RECOVERY" and recovered["status"] == "DONE"
    assert calls[-1][1]["asof"].date().isoformat() == DAY
    assert "executed_at" not in calls[-1][1]
    assert ledger.read(DAY)["events"][key]["attempts"][-1]["started_at"].startswith(NEXT)

    running.now = at("09:35:00", NEXT)
    stage_result = dispatch.tick()["events"][f"{NEXT}/fixed:0935:main_stage"]
    assert stage_result["status"] == "DONE"
    assert calls[-1][1]["roles"] == {"stage/STAGE_0930_0935"}
    assert ledger.read(NEXT)["events"]["fixed:0935:main_stage"]["attempts"][0]["capture"]["source_sha256"] == SOURCE
    running.now = at("09:37:00", NEXT)
    visibility = dispatch.tick()["events"][f"{NEXT}/dynamic:opening_visibility:opening-stage"]
    assert visibility["status"] == "DONE"
    assert len(calls) == 4  # Verification opened the read model only.


def test_legacy_sdk_preflight_before_visibility_without_global_publication_lock(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    clock = Timebox(at("09:35:00"))
    capture_seen = []
    monkeypatch.setenv("V4_NATIVE_FUTU_STAGE_SNAPSHOT", "1")
    monkeypatch.setattr(cli, "_scheduled_provenance", lambda *_: {"execution_mode": "NATURAL"})
    monkeypatch.setattr(native_source_capture, "capture_due_sources", lambda *_: None)
    monkeypatch.setattr(native_capture, "window_staged_pin", lambda *_a, **_k: None)
    monkeypatch.setattr(native_capture, "collect_window_inputs", lambda *_a, **_k: {"status": "READY"})

    def sdk_probe(config, start, role, *, clock):
        with writer_lease(config.data_dir, config.logs_dir, "isolated-sdk-lock-probe"):
            capture_seen.append((clock(), role))
        return {"status": "STAGED", "stage_manifest_sha256": SOURCE, "capture_performed": True}

    def mock_main(*args, **kwargs):
        assert clock() == at("09:37:00")
        return "DONE", {"publication_id": PUBLICATION}, {}

    monkeypatch.setattr(native_capture, "prepare_futu_stage_snapshot", sdk_probe)
    monkeypatch.setattr(cli, "dispatch_window", mock_main)
    monkeypatch.setattr(zsxq_capture, "capture_for_next_research_window",
                        lambda *_: (_ for _ in ()).throw(OSError("fixture next-window failure")))
    result = cli.run_scheduled_window(cfg, clock(), completion_clock=clock, poll_sleep=clock.sleep,
                                      wait_for_deadlines=True, _scheduled_cli=True)
    assert capture_seen == [(at("09:35:00"), "stage/STAGE_0930_0935")]
    assert result["schedule_status"] == "DONE" and result["workload"]["publication_id"] == PUBLICATION
    assert result["native_capture"]["next_window_acquisition"]["status"] == "CANNOT_CONFIRM"


def test_stalled_sdk_callback_cannot_continue_to_another_request_after_deadline():
    sdk_called, release_sdk, finished = Event(), Event(), Event()
    state = {}

    def pull(ensure_budget):
        try:
            sdk_called.set()
            assert release_sdk.wait(2)
            ensure_budget()
            pytest.fail("a second SDK request escaped the total capture budget")
        finally:
            finished.set()

    def run():
        try:
            native_capture._bounded_snapshot_pull(0.1, pull)
        except native_capture._SnapshotBudgetExhausted as exc:
            state["worker_still_running"] = exc.worker_still_running

    waiter = Thread(target=run, daemon=True)
    waiter.start()
    try:
        assert sdk_called.wait(1)
        waiter.join(2)
        assert not waiter.is_alive() and state["worker_still_running"]
        assert not finished.is_set()
    finally:
        release_sdk.set()
    assert finished.wait(1)
