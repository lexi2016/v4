from datetime import datetime
import json
from hashlib import sha256
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from threading import Barrier, Event, Thread

from v4_core.runner.plan import SessionScope, plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher, PlanWorkers, SourceDecision, TaskResult
from v4_core.runner.plan_ledger import CaptureEvidence, PlanLedger, RecoveryInput


DAY = "2026-12-01"
NEXT = "2026-12-02"
RELEASE = "b" * 64
COMMIT = "a" * 40
ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self, at):
        self.set(at)

    def set(self, at):
        self.now = datetime.fromisoformat(at)

    def __call__(self):
        return self.now


def dispatcher(ledger, clock, owners, *, resolver=None, auxiliary=None, release=RELEASE):
    return PlanDispatcher(ledger, clock=clock, release_sha256=release,
                          resolve_source=resolver or (lambda *_: SourceDecision("READY", "fixture")),
                          owners=owners, auxiliary=auxiliary)


def done(context):
    capture = CaptureEvidence("d" * 64, context.capture_through) if context.capture_through else None
    return TaskResult("DONE", (f"fixture:{context.event_key}",), capture=capture)


def test_new_release_and_tomorrow_preparation_preserve_old_evening_ticks(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T19:00:00+08:00")
    dispatcher(ledger, clock, {"evening": done, "hourly_research": done}, release="a" * 64).tick()
    clock.set(f"{DAY}T19:06:00+08:00")
    ledger.register(NEXT, plan_for_date(NEXT), at=clock())
    restart = dispatcher(PlanLedger(tmp_path), clock, {"review": done, "hourly_research": done})
    for slot, task in [("20:00", "hourly_research"), ("21:00", "hourly_research"),
                       ("21:15", "review"), ("22:00", "hourly_research"), ("23:00", "hourly_research")]:
        clock.set(f"{DAY}T{slot}:00+08:00")
        key = f"fixed:{slot.replace(':', '')}:{task}"
        assert restart.tick()["events"][f"{DAY}/{key}"]["status"] == "DONE"
        assert ledger.read(DAY)["events"][key]["attempts"][0]["release_sha256"] == RELEASE
        assert ledger.read(NEXT)["events"][key]["state"] == "NOT_DUE"


def test_midnight_wake_missed_then_late_recovery_and_blocked(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T19:00:00+08:00")
    old_slot = "fixed:2000:hourly_research"
    ledger.register(DAY, plan_for_date(DAY), at=clock())
    # A future pre-registered plan must not hide an entire skipped day.
    later_day = "2026-12-03"
    ledger.register(later_day, plan_for_date(later_day), at=clock())
    clock.set(f"{later_day}T01:00:00+08:00")
    dispatch = dispatcher(
        PlanLedger(tmp_path), clock, {"hourly_research": done, "overnight_materials": done},
        resolver=lambda spec, *_: SourceDecision("BLOCKED", "SIGNED_T1_DEPENDENCY_MISSING")
        if spec["task"] == "overnight_materials"
        else SourceDecision("READY", "signed source", (SessionScope("A", DAY, NEXT),)),
    )
    wake = dispatch.tick()
    assert wake["reconciled"][f"{DAY}/{old_slot}"] == "MISSED"
    assert wake["reconciled"][f"{NEXT}/{old_slot}"] == "MISSED"
    blocked = wake["events"][f"{later_day}/fixed:0100:overnight_materials"]
    assert (blocked["status"], blocked["reason"]) == ("FAILED", "BLOCKED:SIGNED_T1_DEPENDENCY_MISSING")
    assert ledger.read(later_day)["events"]["fixed:0100:overnight_materials"]["state"] == "FAILED"
    ledger.recover(DAY, old_slot, at=clock(), evidence=RecoveryInput(DAY, old_slot, "c" * 64, clock()))
    assert dispatch.tick()["events"][f"{DAY}/{old_slot}"]["execution_mode"] == "RECOVERY"
    attempt = ledger.read(DAY)["events"][old_slot]["attempts"][0]
    assert attempt["session_scopes"] == [{"market": "A", "source_session": DAY, "observation_date": NEXT}]


def test_overnight_missing_owner_waits_with_prerequisites_and_never_publishes(tmp_path):
    clock = Clock(f"{DAY}T01:00:00+08:00")
    ledger = PlanLedger(tmp_path)
    dispatch = dispatcher(ledger, clock, {})
    cases = [
        ("01:00", "overnight_materials", "T1_PREPARED_D1,ASOF_MATERIAL_SECURITY_IDENTITY_AND_LOGIC"),
        ("02:00", "overnight_industry_mapping", "ASOF_0100_MATERIAL_INDEX,ASOF_ATTRIBUTED_INDUSTRY_BUSINESS_MAPPING"),
        ("06:30", "preopen_cross_check", "T1_PREPARED_D1,ASOF_0100_MATERIAL_INDEX,"
         "ASOF_0200_INDUSTRY_BUSINESS_MAPPING,COMPLETED_US_SESSION_CONTEXT"),
    ]
    for due, task, prerequisites in cases:
        key = f"fixed:{due.replace(':', '')}:{task}"
        clock.set(f"{DAY}T{due}:00+08:00")
        assert dispatch.tick()["events"][f"{DAY}/{key}"] == {"status": "WAITING_INPUT"}
        event = ledger.read(DAY)["events"][key]
        assert event["history"][-1]["reason"] == f"VERIFIED_INPUTS_UNCONFIRMED:{prerequisites}|OWNER_ADAPTER_UNBOUND"
        assert event["attempts"] == []
    clock.set(f"{DAY}T06:32:00+08:00")
    assert dispatch.tick()["reconciled"][f"{DAY}/fixed:0630:preopen_cross_check"] == "MISSED"
    for due, task, _ in cases:
        key = f"fixed:{due.replace(':', '')}:{task}"
        event = ledger.read(DAY)["events"][key]
        assert event["state"] == "MISSED" and event["attempts"] == []


def test_duplicate_worker_and_aux_failure_do_not_overwrite_primary(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T21:15:00+08:00")
    enter, leave = Event(), Event()
    key = "fixed:2115:review"

    def primary(context):
        enter.set()
        assert leave.wait(3)
        return done(context)

    def failed_after_commit(context):
        saved = ledger.read(DAY)["events"][key]
        assert saved["state"] == "DONE"
        assert saved["attempts"][0]["refs"] == [f"fixture:{key}"]
        raise OSError("auxiliary transport fails after primary commit")

    results = []
    first = dispatcher(ledger, clock, {"review": primary}, auxiliary={"review": failed_after_commit})
    thread = Thread(target=lambda: results.append(first.tick()), daemon=True)
    thread.start()
    try:
        assert enter.wait(2)
        duplicate = dispatcher(PlanLedger(tmp_path), clock, {"review": done}).tick()
        assert duplicate["events"] == {}
    finally:
        leave.set()
        thread.join(3)
    saved = ledger.read(DAY)["events"][key]
    assert len(saved["attempts"]) == 1
    assert results[0]["events"][f"{DAY}/{key}"]["auxiliary_status"] == "FAILED"
    attempt = saved["attempts"][0]
    assert attempt["refs"] == [f"fixture:{key}"]
    assert attempt["auxiliary"]["reason"] == "OWNER_EXCEPTION:OSError"
    assert saved["state"] == "DONE"


def test_independent_worker_and_elapsed_stage_never_acquires_late(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T09:35:00+08:00")
    entered, release_first, second = Event(), Event(), Event()
    invoked = []

    def stage(context):
        minute = context.scheduled_for.minute
        invoked.append(minute)
        if minute == 35:
            entered.set()
            assert release_first.wait(3)
        elif minute == 40:
            second.set()
        return done(context)

    dispatch = dispatcher(ledger, clock, {"main_stage": stage})
    with PlanWorkers(dispatch, capacity=2) as workers:
        workers.poll()
        try:
            assert entered.wait(2)
            clock.set(f"{DAY}T09:40:00+08:00")
            workers.poll()
            assert second.wait(2)
            assert not release_first.is_set()
        finally:
            release_first.set()
    clock.set(f"{DAY}T09:45:00+08:00")
    _, queued, _ = dispatch.due()
    key = "fixed:0945:main_stage"
    assert any(item[1] == key for item in queued)
    clock.set(f"{DAY}T09:47:00+08:00")
    assert dispatch.run_due(DAY, key) == {"status": "MISSED"}
    assert invoked == [35, 40]


def test_parallel_completion_retains_all_refs(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T19:00:00+08:00")
    joined = Event()
    barrier = Barrier(2, action=joined.set, timeout=3)

    def together(context):
        barrier.wait()
        return done(context)

    dispatch = dispatcher(ledger, clock, {"evening": together, "hourly_research": together})
    with PlanWorkers(dispatch, capacity=2) as workers:
        assert len(workers.poll()["in_flight"]) == 2
        assert joined.wait(3)
    for task in ("evening", "hourly_research"):
        key = f"fixed:1900:{task}"
        event = ledger.read(DAY)["events"][key]
        assert event["state"] == "DONE"
        assert event["attempts"][0]["refs"] == [f"fixture:{key}"]


def test_stale_natural_scope_cannot_approve_new_recovery(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T20:00:00+08:00")
    key = "fixed:2000:hourly_research"
    calls = []

    def resolve(spec, at, mode):
        assert mode == "NATURAL" and spec["recovery_input"] is None
        clock.set(f"{DAY}T20:03:00+08:00")
        ledger.reconcile(DAY, at=clock())
        ledger.recover(DAY, key, at=clock(), evidence=RecoveryInput(DAY, key, "e" * 64, clock()))
        return SourceDecision("READY", "approval for natural source only")

    delayed = dispatcher(ledger, clock, {"hourly_research": calls.append}, resolver=resolve).tick()
    assert delayed["events"][f"{DAY}/{key}"] == {
        "status": "CANNOT_CONFIRM", "reason": "PLAN_CLAIM_EXPECTATION_CHANGED",
    }
    assert calls == []
    saved = ledger.read(DAY)["events"][key]
    assert saved["state"] == "RECOVERY" and saved["attempts"] == []


def test_stale_recovery_scope_cannot_approve_replacement_proof(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T20:03:00+08:00")
    key = "fixed:2000:hourly_research"
    ledger.register(DAY, plan_for_date(DAY), at=clock())
    ledger.reconcile(DAY, at=clock())
    ledger.recover(DAY, key, at=clock(), evidence=RecoveryInput(DAY, key, "e" * 64, clock()))

    def resolve(spec, at, mode):
        assert mode == "RECOVERY" and spec["recovery_input"]["source_sha256"] == "e" * 64
        competing = ledger.claim(DAY, key, at=clock(), release_sha256=RELEASE)
        ledger.complete(DAY, key, competing["attempt_id"], at=clock(), status="FAILED", reason="fixture test")
        ledger.recover(DAY, key, at=clock(), evidence=RecoveryInput(DAY, key, "f" * 64, clock()))
        return SourceDecision("READY", "approval for old recovery proof")

    delayed = dispatcher(ledger, clock, {"hourly_research": done}, resolver=resolve).tick()
    assert delayed["events"][f"{DAY}/{key}"]["reason"] == "PLAN_CLAIM_EXPECTATION_CHANGED"
    saved = ledger.read(DAY)["events"][key]
    assert len(saved["attempts"]) == 1
    assert saved["pending_recovery"]["source_sha256"] == "f" * 64


def test_truncated_previous_day_reports_evidence_without_blocking_today(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{NEXT}T01:00:00+08:00")
    ledger.register(DAY, plan_for_date(DAY), at=clock())
    damaged = tmp_path / DAY / "plan.json"
    raw = b'{"events":'
    damaged.write_bytes(raw)
    run = dispatcher(ledger, clock, {"overnight_materials": done}).tick()
    assert run["status"] == "TICK_PARTIAL"
    assert run["ledger_issues"][DAY] == {
        "status": "CANNOT_CONFIRM", "reason": "PLAN_RECORD_CORRUPT", "path": str(damaged),
        "file_sha256": sha256(raw).hexdigest(), "bytes": len(raw),
    }
    assert run["events"][f"{NEXT}/fixed:0100:overnight_materials"]["status"] == "DONE"
    assert damaged.read_bytes() == raw


def test_ephemeral_result_uses_capture_clock_not_publication_clock(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T09:35:00+08:00")

    def after_cutoff(context):
        clock.set(f"{DAY}T09:38:00+08:00")
        return TaskResult("DONE", ("bad:late-capture",), capture=CaptureEvidence(
            "d" * 64, datetime.fromisoformat(f"{DAY}T09:35:01+08:00")))

    run = dispatcher(ledger, clock, {"main_stage": after_cutoff}).tick()
    invalid_key = "fixed:0935:main_stage"
    outcome = run["events"][f"{DAY}/{invalid_key}"]
    assert outcome["status"] == "FAILED" and outcome["reason"] == "PLAN_EPHEMERAL_CAPTURE_OUTSIDE_WINDOW"
    saved = ledger.read(DAY)["events"][invalid_key]["attempts"][0]
    assert saved["refs"] == []
    assert saved["rejected_result"]["refs"] == ["bad:late-capture"]

    clock.set(f"{DAY}T09:40:00+08:00")
    run = dispatcher(ledger, clock, {"main_stage": lambda _: TaskResult("DONE", ("bad:no-capture",))}).tick()
    assert run["events"][f"{DAY}/fixed:0940:main_stage"]["reason"] == "PLAN_EPHEMERAL_CAPTURE_MISSING"

    clock.set(f"{DAY}T09:45:00+08:00")
    def timely_capture(context):
        clock.set(f"{DAY}T09:48:00+08:00")
        return done(context)

    run = dispatcher(ledger, clock, {"main_stage": timely_capture}).tick()
    good_key = "fixed:0945:main_stage"
    assert run["events"][f"{DAY}/{good_key}"]["status"] == "DONE"
    saved = ledger.read(DAY)["events"][good_key]["attempts"][0]
    assert (saved["capture"]["observed_at"], saved["completed_at"]) == (
        f"{DAY}T09:45:00+08:00", f"{DAY}T09:48:00+08:00",
    )


def test_orphaned_auxiliary_reconciles_without_replaying_primary(tmp_path):
    ledger = PlanLedger(tmp_path)
    clock = Clock(f"{DAY}T21:15:00+08:00")
    key = "fixed:2115:review"
    ledger.register(DAY, plan_for_date(DAY), at=clock())
    claim = ledger.claim(DAY, key, at=clock(), release_sha256=RELEASE)
    ledger.complete(DAY, key, claim["attempt_id"], at=clock(), status="DONE",
                    refs=("published:review",), auxiliary_pending=True)
    clock.set(f"{NEXT}T01:00:00+08:00")
    restarted = dispatcher(PlanLedger(tmp_path), clock, {"review": done}).tick()
    assert restarted["reconciled"][f"{DAY}/{key}/auxiliary/{claim['attempt_id']}"] == "FAILED"
    current = ledger.read(DAY)["events"][key]
    assert current["state"] == "DONE"
    assert current["attempts"][0]["refs"] == ["published:review"]
    assert current["attempts"][0]["auxiliary"]["reason"] == "AUXILIARY_LEASE_EXPIRED"


def test_sealed_candidate_command_and_recurring_plist(tmp_path):
    isolated = tmp_path.resolve() / "release"
    (isolated / "launch").mkdir(parents=True)
    entry = isolated / "launch" / "plan_tick.py"
    shutil.copyfile(ROOT / "launch" / entry.name, entry)
    shutil.copytree(ROOT / "v4_core", isolated / "v4_core",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    config = isolated / "scenario.json"
    config.write_text(json.dumps({"simulate_tasks": ["hourly_research"]}))
    pins = {path.relative_to(isolated).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in [entry, config, *(isolated / "v4_core").rglob("*.py")]}
    release = {
        "schema": "v4.plan_launcher_dry_run.v1",
        "isolated_root": str(isolated),
        "candidate_commit_sha": COMMIT, "production_switch": "NO_GO", "RESEARCH_ONLY": True,
        "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
        "legacy_paths": [str(tmp_path / f"legacy{i}.py") for i in range(41)],
        "protected_roots": [str(tmp_path / "protected")], "files": pins, "scenario": config.name,
    }
    release_bytes = json.dumps(release).encode()
    manifest = isolated / "release_manifest.json"
    manifest.write_bytes(release_bytes)
    env = {"V4_RELEASE_MANIFEST_SHA256": sha256(release_bytes).hexdigest(), "V4_CANDIDATE_COMMIT_SHA": COMMIT}

    def call(*args):
        return subprocess.run([sys.executable, "-IB", str(entry), *args],
                              cwd=isolated, env=env, capture_output=True, timeout=10)

    plan_result = call("render-plist")
    assert plan_result.returncode == 0, plan_result.stderr.decode()
    plist = plistlib.loads(plan_result.stdout)
    assert {frozenset(event) for event in plist["StartCalendarInterval"]} == {frozenset({"Hour", "Minute"})}
    assert len(plist["StartCalendarInterval"]) == 38
    assert plist["RunAtLoad"] and plist["KeepAlive"] and plist["ProgramArguments"][-1] == "daemon"
    run = call("tick", "--at", f"{DAY}T23:00:00+08:00")
    assert run.returncode == 0, run.stderr.decode()
    result = json.loads(run.stdout)
    assert result["origin"] == "CANDIDATE_DRY_RUN" and result["history_calls"] == 0
    assert result["events"][f"{DAY}/fixed:2300:hourly_research"]["refs"] == [
        "dry-run:fixed:2300:hourly_research"
    ]
    config.write_text("{}")
    changed = call("tick", "--at", f"{NEXT}T01:00:00+08:00")
    assert changed.returncode != 0 and b"PLAN_RELEASE_MEMBER_SHA_MISMATCH" in changed.stderr
