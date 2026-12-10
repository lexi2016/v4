import json
from datetime import datetime, timedelta
from hashlib import sha256

import pytest

from v4_core.runner.formal_hourly_archive import build_handoff, read_handoff

DAY, SLOT = "2026-12-10", "1000"
PIN = "a" * 64
RUN = "b" * 32
SOURCE = "c" * 64
SAFE = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def at(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}+08:00")


def raw(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()


def fixture(*, changes=None, finished="10:00:43", first_seen="10:00:13"):
    manifest = {"trade_date": DAY, "hourly_slot": SLOT, "capture_origin": "ORIGINAL_SLOT",
                "original_time_capture": True, "natural_execution_verified": False, "publication_clock_contract": "ACTUAL_COMPLETION_V1",
                "pit_cutoff": at("10:00:59").isoformat()}
    if changes:
        manifest.update(changes)
    archive = raw({"schema_version": "v3_5.research_archive.v1", "archive_date": "20261210",
                   "recommendation_status": "RESEARCH_ONLY", "write_policy": "read_only", **SAFE,
                   "status": "READY", "source_input_sha256": SOURCE, "source_generated_at": at("10:00:41").isoformat(),
                   "article_count": 1, "stock_pool_count": 1,
                   "articles": [{"stock_code": "000001", "dedupe_key": "key1", "archive_date": "20261210",
                                 "recommendation_status": "RESEARCH_ONLY", "published_at": at("09:59:00").isoformat(),
                                 "first_seen_at": at(first_seen).isoformat(), "collected_at": at(first_seen).isoformat()}],
                   "stock_pool": [{"stock_code": "000001", "archive_date": "20261210", "recommendation_status": "RESEARCH_ONLY"}],
                   "cannot_confirm": []})
    proof = {"RESEARCH_ONLY": True, **SAFE, "schema_version": "v4.hourly_research_publication.v1",
             "trade_date": "20261210", "slot": SLOT, "mode": "LIVE",
             "artifact_ref": "research/hourly/live/20261210/1000.json", "artifact_sha256": sha256(archive).hexdigest(),
             "receipt_ref": "receipts/research/hourly/live/20261210/1000.json", "receipt_sha256": "e"*64,
             "source_input_sha256": SOURCE, "input_publication_sha256": "d"*64, "materializer_sha256": "3"*64,
             "available_at": at("10:00:42").isoformat(), "input_available_at": at("10:00:41").isoformat(),
             "completion_witness": {"kind": "ORIGINAL_SCHEDULER_LOCAL_COMPLETION_UPPER_BOUND", "run_id": RUN,
                 "receipt_ref": f"receipts/live/20261210/1000/{RUN}.dispatch-receipt.json",
                 "receipt_sha256": "f"*64, "ledger_sha256": "1"*64,
                 "finished_at": at(finished).isoformat(), "release_id": "v4-source", "whole_ledger_malicious_rewrite_authenticated": False}}
    return proof, manifest, archive


def test_captures_real_archive_inside_its_pit_clock_and_native_claim(tmp_path):
    proof, manifest, archive = fixture()
    handoff = build_handoff(proof, manifest, archive, day=DAY, slot=SLOT, owner_manifest_sha=PIN, now=at("10:00:45"))
    path = tmp_path / "registered_hourly_archives" / DAY / f"{SLOT}.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw(handoff))
    with pytest.raises(ValueError, match="TIMING_INVALID"):
        read_handoff(tmp_path, DAY, SLOT, PIN, at("10:00:43"))
    record, member_sha = read_handoff(tmp_path, DAY, SLOT, PIN, at("10:00:46"))
    assert record["article_count"] == 1 and record["shared_publication"]["source_input_sha256"] == SOURCE
    assert record["source_cutoff_at"] == at("10:00:59").isoformat()
    assert record["archive_scope"] == "HOURLY_RESEARCH_ONLY_NO_STAGE_SELECTION"
    assert len(member_sha) == 64
    for change in ({"source_origin": "LATE_RECOVERY"}, {"archive_raw": archive.decode().replace("key1", "key2")}):
        path.write_bytes(raw({**handoff, **change}))
        with pytest.raises(ValueError):
            read_handoff(tmp_path, DAY, SLOT, PIN, at("10:00:46"))


@pytest.mark.parametrize(("kwargs", "now", "match"), [
    ({"changes": {"capture_origin": "LATE_RECOVERY"}}, "10:00:45", "ORIGIN_INVALID"),
    ({"changes": {"pit_cutoff": "2026-12-10T10:01:15+08:00"}}, "10:00:45", "TIMING_INVALID"),
    ({"changes": {"trade_date": "2026-12-09"}}, "10:00:45", "ORIGIN_INVALID"),
    ({"finished": "10:02:00"}, "10:02:01", "TIMING_INVALID"),
    ({"first_seen": "10:01:15"}, "10:01:20", "ARTICLE_CUTOFF_INVALID"),
])
def test_rejects_recovery_wrong_date_late_completion_and_after_cutoff_rows(kwargs, now, match):
    with pytest.raises(ValueError, match=match):
        build_handoff(*fixture(**kwargs), day=DAY, slot=SLOT, owner_manifest_sha=PIN, now=at(now))


def test_native_preclaim_waits_for_formal_archive_not_prior_export(tmp_path, monkeypatch):
    from v4_core.config import V4Config
    from v4_core.runner.plan import plan_for_date
    from v4_core.runner.plan_dispatch import PlanDispatcher
    from v4_core.runner.plan_ledger import PlanLedger
    from v4_core.runner.plan_native_owner import NativePlanOwners
    from v4_core.runner.workflow_owner import WorkflowOwner
    from types import SimpleNamespace

    monkeypatch.setenv("V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE", json.dumps({
        "owner_manifest_sha256": PIN, "slots": [SLOT], "effective_at": at("09:00:00").isoformat()}))
    config = V4Config(tmp_path, tmp_path / "data", tmp_path / "data/state.db",
                      tmp_path / "data/bars", tmp_path / "logs", api_port=18874,
                      enable_native_workflows=True)
    ledger = PlanLedger(config.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    ledger.register(DAY, plan_for_date(DAY), at=at("09:00:00"))
    clock = [at("10:00:01")]
    owners = NativePlanOwners(config, calendar=SimpleNamespace(), clock=lambda: clock[0],
                              ledger=ledger, require_scope=lambda *_args, **_kwargs: None,
                              find_staged=lambda *_args, **_kwargs: "a" * 64)
    key = "fixed:1000:hourly_research"
    dispatch = PlanDispatcher(ledger, clock=lambda: clock[0], release_sha256=PIN,
                              resolve_source=owners.resolve_source, owners=owners.tasks)
    first = dispatch.run_due(DAY, key)
    assert first["status"] == "WAITING_INPUT"
    holding = ledger.read(DAY)["events"][key]
    assert holding["attempts"] == [] and holding["history"][-1]["reason"] == "FORMAL_HOURLY_ARCHIVE_PENDING"

    path = config.data_dir / "registered_hourly_archives" / DAY / f"{SLOT}.json"
    path.parent.mkdir(parents=True)
    clock[0] = at("10:00:45")
    value = build_handoff(*fixture(), day=DAY, slot=SLOT, owner_manifest_sha=PIN, now=clock[0])
    value_raw = raw(value)
    path.write_bytes(value_raw)
    result = dispatch.run_due(DAY, key)
    assert result["status"] == "DONE" and result["exit_code"] == 0
    publication = WorkflowOwner(config).publications.read(DAY, "research", SLOT)
    assert publication["run_id"] == result["attempt_id"]
    assert publication["payload"]["article_count"] == 1
    assert publication["input_sha256"] == sha256(value_raw).hexdigest()


@pytest.mark.parametrize(("published_at", "expected"), [
    ("10:01:50", "READY"),
    ("10:02:00", "WAITING_INPUT"),
])
def test_native_preclaim_observes_late_original_handoff_inside_the_unchanged_deadline(
    tmp_path, monkeypatch, published_at, expected,
):
    from types import SimpleNamespace
    from v4_core.config import V4Config
    from v4_core.runner.plan import plan_for_date
    from v4_core.runner import plan_native_owner

    monkeypatch.setenv("V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE", json.dumps({
        "owner_manifest_sha256": PIN, "slots": [SLOT], "effective_at": at("09:00:00").isoformat()}))
    config = V4Config(tmp_path, tmp_path / "data", tmp_path / "data/state.db",
                      tmp_path / "data/bars", tmp_path / "logs", api_port=18874,
                      enable_native_workflows=True)
    path = config.data_dir / "registered_hourly_archives" / DAY / f"{SLOT}.json"
    path.parent.mkdir(parents=True)
    capsule = build_handoff(*fixture(finished="10:01:49"), day=DAY, slot=SLOT,
                            owner_manifest_sha=PIN, now=at("10:01:50"))
    clock = [at("10:01:49.713718")]

    def sleep_seconds(seconds):
        clock[0] += timedelta(seconds=seconds)
        if clock[0] >= at(published_at) and not path.exists():
            path.write_bytes(raw(capsule))

    monkeypatch.setattr(plan_native_owner, "sleep", sleep_seconds, raising=False)
    owners = plan_native_owner.NativePlanOwners(config, calendar=SimpleNamespace(), clock=lambda: clock[0],
                                                require_scope=lambda *_args, **_kwargs: None)
    event = next(event for event in plan_for_date(DAY) if event.key == f"fixed:{SLOT}:hourly_research")
    decision = owners.resolve_source({"task": event.task, "execution_date": DAY,
                                      "scheduled_for": event.scheduled_for.isoformat()}, clock[0], "NATURAL")
    assert decision.status == expected
    if expected == "READY":
        assert at(published_at) <= clock[0] < at("10:02:00")
