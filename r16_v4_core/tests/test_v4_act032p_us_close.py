from dataclasses import asdict
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import runpy

import pytest

from test_v4_act032p_session_calendar import native_calendar, pinned_calendar

from v4_core.config import V4Config
from v4_core.contracts.session_calendar import SessionCalendar, US_CALENDAR_URL
from v4_core.contracts.workbench import CONTEXT_ROLE, CONTEXT_SLOT, KIND
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import REAL_CAPTURE
from v4_core.runner.native_market_context import _us_benchmarks
from v4_core.runner.native_source_capture import US_CLOSE_ROLE, capture_timed_context
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_dynamic_events import CalendarPlanEvents
from v4_core.runner.plan_ledger import PlanLedger, RecoveryInput
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner


DAY = "2026-12-02"
SESSION = "2026-12-01"
KEY = f"dynamic:us_close_verification:nyse-{SESSION}"
RELEASE = "a" * 64
START = datetime.fromisoformat(f"{DAY}T05:15:00+08:00")


def digest(raw):
    return sha256(raw).hexdigest()


def bind_us_context(owner, calendar, captured_at, mode, *, member_dir="staged", wrapper_observed_at=None):
    session = calendar.session("US", SESSION)
    staged = owner.inputs / DAY / "staged"
    staged.mkdir(parents=True, exist_ok=True)

    def artifact(raw, url):
        pin = digest(raw)
        path = f"{pin}.json"
        (staged / path).write_bytes(raw)
        return {"path": path, "sha256": pin, "source_url": url, "recorded_at": captured_at.isoformat()}

    references = {"calendar": {**artifact(calendar.raw, US_CALENDAR_URL),
                               "session_close_at": session.close_at.isoformat()}, "benchmarks": {}}
    for code in (".DJI", ".SPX", ".IXIC"):
        stock = {"marketLabel": "US", "stockCode": code}
        row = {**stock, "time": int(session.close_at.timestamp() * 1_000),
               "priceNominal": "101", "priceLastClose": "100", "changeRatio": "1.00%"}
        html = "已收盘 window.__INITIAL_STATE__=".encode() + json_bytes(
            {"stock_info": stock, "index_quote": {"indexQuotes": [row]}})
        references["benchmarks"][code] = artifact(html, f"https://www.futunn.com/index/{code}-US")
    dates = asdict(calendar.date_context("US", captured_at, observation_session=calendar.next_session("US", SESSION).date))
    original = json_bytes({"role": CONTEXT_ROLE, "trade_date": DAY, "capture_mode": REAL_CAPTURE,
                           "observed_at": (wrapper_observed_at or captured_at).isoformat(),
                           "source_timestamp": captured_at.isoformat(),
                           "us": references, "date_context": {"US": dates}, **SAFE})
    pin = digest(original)
    relative = Path(member_dir) / f"{pin}.json"
    member = owner.inputs / DAY / relative
    member.parent.mkdir(parents=True, exist_ok=True)
    member.write_bytes(original)
    (owner.inputs / DAY / "manifest.json").write_bytes(json_bytes({
        "schema": "v4.native_workflow_inputs.v1", "trade_date": DAY,
        "sources": {CONTEXT_ROLE: {"path": relative.as_posix(), "sha256": pin}}, **SAFE,
    }))
    us = _us_benchmarks(staged, DAY, references, captured_at,
                        {"path": f"/native_inputs/{DAY}/staged/{pin}.json", "sha256": pin}, sealed_calendar=calendar)
    payload = {"schema": "v4.native_workbench_market_context.v1", "observation_date": DAY,
               "date_context": {"US": dates}, "us_benchmarks": us, **SAFE}
    record = owner.publications.publish(DAY, KIND, CONTEXT_SLOT, payload, input_sha256=pin,
                                       observed_at=captured_at.isoformat(), mode=mode, run_id="controlled-us-fixture")
    return pin, record


def setup(capture_home, calendar):
    cfg = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    times = [START]
    owner = WorkflowOwner(cfg)
    ledger = PlanLedger(cfg.logs_dir / "us-close-fixture", origin="CONTROLLED_CALENDAR_FIXTURE")
    adapter = NativePlanOwners(cfg, calendar=calendar, clock=lambda: times[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: times[0], release_sha256=RELEASE,
                            resolve_source=adapter.resolve_source, owners=adapter.tasks,
                            event_source=CalendarPlanEvents(calendar))
    return owner, ledger, times, worker


def test_source_wrapper_requires_the_signed_slots_and_exact_exchange_clock(tmp_path, monkeypatch, pinned_calendar):
    entry = Path(__file__).resolve().parents[1] / "patches" / "r21_act032j" / "entry_032j.py"
    schedule = runpy.run_path(str(entry))["public_source_schedule"]
    monkeypatch.setitem(schedule.__globals__, "ROOT", tmp_path)
    home = tmp_path / "release_home"
    monkeypatch.setitem(schedule.__globals__, "HOME", home)
    calendar_path = "rollout/native-session-calendar.json"
    loaded = []

    def load(path, digest, *, require_v2):
        loaded.append((path, digest, require_v2))
        return pinned_calendar

    monkeypatch.setattr(SessionCalendar, "load", load)
    release = {"trade_date": DAY, "native_windows": [[8, 0], [8, 30]],
               "files": {calendar_path: pinned_calendar.sha256}}
    with pytest.raises(SystemExit, match="TIMED_CONTEXT_CAPABILITY_UNSEALED"):
        schedule(release, DAY, "us-close", str(home), START)
    assert not loaded
    release["timed_public_context"] = {"schema": "v4.timed_public_context_capability.v1",
        "calendar": calendar_path, "calendar_sha256": pinned_calendar.sha256, "slots": ["0800-context", "us-close"]}
    due, pinned = schedule(release, DAY, "us-close", str(home), START + timedelta(seconds=20))
    assert (due, pinned) == (START, pinned_calendar)
    asia = START.replace(hour=8, minute=0)
    due, pinned = schedule(release, DAY, "0800-context", str(home), asia + timedelta(seconds=119, milliseconds=500))
    assert (due, pinned) == (asia, pinned_calendar)
    assert loaded[-1] == (tmp_path / calendar_path, pinned_calendar.sha256, True)
    with pytest.raises(SystemExit, match="OUTSIDE_BOUND_WINDOW"):
        schedule(release, DAY, "us-close", str(home), START + timedelta(minutes=2))
    with pytest.raises(SystemExit, match="SCOPE_MISMATCH"):
        schedule(release, DAY, "0300-context", str(home), START.replace(hour=3, minute=0))
    with pytest.raises(SystemExit, match="SCOPE_MISMATCH"):
        schedule(release, DAY, "0800-context", str(tmp_path), asia)
    assert schedule(release, DAY, "0830", str(home), asia.replace(minute=30))[1] is None


@pytest.mark.parametrize("mixed_ref", [False, True])
def test_timed_native_us_archive_is_consumed_before_0830(capture_home, native_calendar, monkeypatch, mixed_ref):
    owner, ledger, times, worker = setup(capture_home, native_calendar)
    assert worker.tick()["events"][f"{DAY}/{KEY}"]["status"] == "WAITING_INPUT"
    times[0] += timedelta(seconds=18)
    close = native_calendar.session("US", SESSION).close_at
    originals = {}

    def fetch(url, cap, *, allowed):
        code = url.rsplit("/", 1)[1].removesuffix("-US")
        assert (cap, allowed) == (1_200_000, {"www.futunn.com"})
        stock = {"marketLabel": "US", "stockCode": code}
        change = {".DJI": 1, ".SPX": 2, ".IXIC": -3}[code]
        row = {**stock, "time": int(close.timestamp() * 1_000),
               "priceNominal": str(100 + change), "priceLastClose": "100", "changeRatio": f"{change:.2f}%"}
        originals[code] = "已收盘 window.__INITIAL_STATE__=".encode() + json_bytes(
            {"stock_info": stock, "index_quote": {"indexQuotes": [row]}})
        return originals[code]

    staged = capture_timed_context(capture_home, US_CLOSE_ROLE, START, calendar=native_calendar,
                                   clock=lambda: times[0], fetch=fetch)
    assert list(originals) == [".DJI", ".SPX", ".IXIC"]
    ref = f"staged:{US_CLOSE_ROLE}:{DAY}:{staged['pin']}:{staged['sources'][US_CLOSE_ROLE]}"
    result = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert (result["status"], result["refs"]) == ("DONE", [ref])
    assert owner.publications.read(DAY, KIND, CONTEXT_SLOT) is None
    if mixed_ref:
        times[0] += timedelta(seconds=7)
        later_archive = capture_timed_context(capture_home, US_CLOSE_ROLE, START, calendar=native_calendar,
                                              clock=lambda: times[0], fetch=fetch)
        wrong_member = later_archive["sources"][US_CLOSE_ROLE]
        assert wrong_member != staged["sources"][US_CLOSE_ROLE]
        read = ledger.read

        def mix_attempt_members(day):
            document = read(day)
            if day == DAY:
                document["events"][KEY]["attempts"][-1]["refs"] = [f"{ref.rsplit(':', 1)[0]}:{wrong_member}"]
            return document

        monkeypatch.setattr(ledger, "read", mix_attempt_members)

    times[0] = datetime.fromisoformat(f"{DAY}T06:30:00+08:00")
    event = worker.tick()["events"][f"{DAY}/fixed:0630:preopen_cross_check"]
    summary = owner.publications.read(DAY, "preopen", "0630")
    reason = "OVERNIGHT_COMPLETED_US_SESSION_CONTEXT_UNBOUND"
    if mixed_ref:
        assert summary is None and event["status"] == "FAILED"
        assert event["reason"].startswith("VALUE_ERROR:NATIVE_OVERNIGHT_NO_VERIFIED_EVIDENCE:")
        return

    assert summary["execution_mode"] == "NATURAL"
    payload = summary["payload"]
    assert payload["refs"]["verified_us"] == payload["us_close_refs"] == [ref]
    assert payload["source_session"] == SESSION and reason not in payload["cannot_confirm"]
    benchmarks = payload["us_close_benchmarks"]
    assert benchmarks["us_session_date"] == SESSION.replace("-", "")
    assert benchmarks["observation_date"] == DAY
    assert benchmarks["calendar_ref"]["sha256"] == payload["calendar_sha256"] == native_calendar.sha256
    assert benchmarks["raw_ref"]["sha256"] == staged["sources"][US_CLOSE_ROLE]
    assert [(row["symbol"], row["value"], row["change_pct"], row["raw_sha256"]) for row in benchmarks["rows"]] == [
        (code, 100 + change, change, digest(originals[code]))
        for code, change in ((".DJI", 1), (".SPX", 2), (".IXIC", -3))
    ]


def test_us_due_waits_for_actual_bound_source_and_only_verifies_read_only(capture_home, pinned_calendar):
    owner, ledger, times, worker = setup(capture_home, pinned_calendar)
    waiting = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert waiting["status"] == "WAITING_INPUT"
    assert ledger.read(DAY)["events"][KEY]["history"][-1]["reason"] == "NATIVE_US_CLOSE_BENCHMARK_ORIGINAL_UNAVAILABLE"
    times[0] += timedelta(seconds=15)
    _, record = bind_us_context(owner, pinned_calendar, times[0], "NATURAL")
    head = owner.publications.manifests.active().publication_id
    confirmed = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert confirmed["status"] == "DONE"
    assert confirmed["refs"] == [f"native:workbench/market-context:{DAY}:{record['publication_id']}",
                                 f"native:composite:{head}"]
    assert owner.publications.manifests.active().publication_id == head
    times[0] = datetime.fromisoformat(f"{DAY}T06:30:00+08:00")
    worker.tick()
    payload = owner.publications.read(DAY, "preopen", "0630")["payload"]
    assert payload["refs"]["verified_us"] == confirmed["refs"]
    assert not {"us_close_benchmarks", "source_session", "us_close_refs"} & payload.keys()
    assert "OVERNIGHT_COMPLETED_US_SESSION_CONTEXT_UNBOUND" in payload["cannot_confirm"]


def test_us_0830_context_requires_independently_pinned_recovery(capture_home, pinned_calendar):
    owner, ledger, times, worker = setup(capture_home, pinned_calendar)
    morning = datetime.fromisoformat(f"{DAY}T08:30:00+08:00")
    pin, _ = bind_us_context(owner, pinned_calendar, morning, "BACKFILL")
    assert worker.tick()["events"][f"{DAY}/{KEY}"]["status"] == "WAITING_INPUT"
    times[0] = morning
    assert worker.tick()["reconciled"][f"{DAY}/{KEY}"] == "MISSED"
    ledger.recover(DAY, KEY, at=morning, evidence=RecoveryInput(DAY, KEY, "d" * 64, morning))
    refused = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert refused["reason"] == "BLOCKED:NATIVE_US_CLOSE_RECOVERY_COMMITTED_PRODUCT_NOT_FOUND"
    ledger.recover(DAY, KEY, at=morning, evidence=RecoveryInput(DAY, KEY, pin, morning))
    verified = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert (verified["execution_mode"], verified["status"]) == ("RECOVERY", "DONE")


def test_us_due_refuses_damaged_raw_quote_even_with_intact_publication(capture_home, pinned_calendar):
    owner, _, times, worker = setup(capture_home, pinned_calendar)
    times[0] += timedelta(seconds=15)
    _, record = bind_us_context(owner, pinned_calendar, times[0], "NATURAL")
    head = owner.publications.manifests.active().publication_id
    raw = record["payload"]["us_benchmarks"]["rows"][0]["raw_ref"]["path"]
    (owner.inputs / DAY / "staged" / Path(raw).name).write_bytes(b"damaged controlled fixture")

    failed = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert (failed["status"], failed["reason"]) == ("FAILED", "BLOCKED:CAPTURE_MEMBER_DIGEST_MISMATCH")
    assert owner.publications.manifests.active().publication_id == head


@pytest.mark.parametrize("member_dir", ["inbox/payloads", "staged"])
def test_us_recovery_uses_historical_product_and_original_after_new_context(capture_home, pinned_calendar, member_dir):
    owner, ledger, times, worker = setup(capture_home, pinned_calendar)
    worker.tick()
    first_at = datetime.fromisoformat(f"{DAY}T08:30:00+08:00")
    pin, record = bind_us_context(owner, pinned_calendar, first_at, "BACKFILL", member_dir=member_dir)
    first = owner.publications.manifests.active().publication_id
    updated_at = first_at + timedelta(seconds=30)
    newer_pin, _ = bind_us_context(owner, pinned_calendar, updated_at, "BACKFILL")
    current = owner.publications.manifests.active().publication_id
    assert current != first and owner._manifest(DAY)[CONTEXT_ROLE]["sha256"] == newer_pin != pin
    times[0] = updated_at
    assert worker.tick()["reconciled"][f"{DAY}/{KEY}"] == "MISSED"

    ledger.recover(DAY, KEY, at=updated_at, evidence=RecoveryInput(DAY, KEY, pin, first_at))
    verified = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert (verified["execution_mode"], verified["status"]) == ("RECOVERY", "DONE")
    assert verified["refs"] == [f"native:workbench/market-context:{DAY}:{record['publication_id']}",
                                f"native:composite:{first}"]
    assert owner.publications.manifests.active().publication_id == current


def test_us_recovery_refuses_missing_archived_original(capture_home, pinned_calendar):
    owner, ledger, times, worker = setup(capture_home, pinned_calendar)
    worker.tick()
    times[0] = datetime.fromisoformat(f"{DAY}T08:30:00+08:00")
    pin, _ = bind_us_context(owner, pinned_calendar, times[0], "BACKFILL", member_dir="inbox/payloads")
    head = owner.publications.manifests.active().publication_id
    (owner.inputs / DAY / "inbox" / "payloads" / f"{pin}.json").unlink()

    assert worker.tick()["reconciled"][f"{DAY}/{KEY}"] == "MISSED"
    ledger.recover(DAY, KEY, at=times[0], evidence=RecoveryInput(DAY, KEY, pin, times[0]))
    failed = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert (failed["status"], failed["reason"]) == ("FAILED", "BLOCKED:NATIVE_US_CLOSE_RECOVERY_CONTEXT_ORIGINAL_NOT_RETAINED")
    assert owner.publications.manifests.active().publication_id == head


def test_us_recovery_refuses_wrapper_newer_than_operator_availability(capture_home, pinned_calendar):
    owner, ledger, times, worker = setup(capture_home, pinned_calendar)
    worker.tick()
    available = datetime.fromisoformat(f"{DAY}T08:30:00+08:00")
    wrapper_observed = available + timedelta(minutes=1)
    pin, _ = bind_us_context(owner, pinned_calendar, available, "BACKFILL", wrapper_observed_at=wrapper_observed)
    times[0] = wrapper_observed + timedelta(minutes=1)
    assert worker.tick()["reconciled"][f"{DAY}/{KEY}"] == "MISSED"

    ledger.recover(DAY, KEY, at=times[0], evidence=RecoveryInput(DAY, KEY, pin, available))
    failed = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert (failed["status"], failed["reason"]) == ("FAILED", "BLOCKED:NATIVE_WORKFLOW_INPUT_BINDING_INVALID")


def test_us_recovery_refuses_two_committed_products_for_one_source_pin(capture_home, pinned_calendar):
    owner, ledger, times, worker = setup(capture_home, pinned_calendar)
    worker.tick()
    times[0] = datetime.fromisoformat(f"{DAY}T08:30:00+08:00")
    pin, first = bind_us_context(owner, pinned_calendar, times[0], "BACKFILL")
    duplicate = owner.publications.publish(DAY, KIND, CONTEXT_SLOT, first["payload"], input_sha256=pin,
                                           observed_at=times[0].isoformat(), mode="NATURAL", run_id="other-fixture")
    assert duplicate["publication_id"] != first["publication_id"]

    assert worker.tick()["reconciled"][f"{DAY}/{KEY}"] == "MISSED"
    ledger.recover(DAY, KEY, at=times[0], evidence=RecoveryInput(DAY, KEY, pin, times[0]))
    failed = worker.tick()["events"][f"{DAY}/{KEY}"]
    assert (failed["status"], failed["reason"]) == ("FAILED", "BLOCKED:NATIVE_US_CLOSE_RECOVERY_COMMITTED_PRODUCT_AMBIGUOUS")
