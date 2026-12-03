"""Exercise the real 17:20–18:00 native owner on isolated date-bound evidence."""
from datetime import datetime, timedelta
from hashlib import sha256
import json

import pytest
from fastapi.testclient import TestClient

from v4_core.composite_manifest import CompositeManifests, PublicationConflict
from v4_core.config import V4Config
from v4_core.contracts.workflows import HK_CLOSE_ROLES, SAFE
from v4_core.runner.cache_lanes import HK_CACHE_ROLE, read_hk_cache
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner
from v4_core.storage.db import V4Store

from test_v4_act032p_a2_plan_reads import _app, _statuses
from test_v4_act032p_d1_chain import stage_drop
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar

DAY = "2026-12-03"
NEXT_DAY = "2026-12-04"
RELEASE = "a" * 64


def at(clock, day=DAY):
    return datetime.fromisoformat(f"{day}T{clock}+08:00")


def hk_bars(day=DAY):
    return [{"symbol": "00700.HK", "trade_date": day, "market": "HK", "open": 100,
             "high": 120, "low": 90, "close": 110, "amount": 1000, "volume": 100}]


def staged_cache(target=NEXT_DAY):
    raw = (f"trade_date,signal_date,code_norm,rank,score_prob_active,history_resolution_identity\n"
           f"{target},{DAY},00700,1,0.8,exact-history-source\n")
    finished = at("17:30:05").isoformat()
    artifact_sha = sha256(raw.encode()).hexdigest()
    manifest = json_bytes({"trade_date": target, "signal_date": DAY, "provenance": {"signal_date": DAY},
                           "market": "HK_CONNECT", "stage_id": "D1_PREMARKET", "temporal_cutoff_safe": True,
                           "captured_at": finished, "cutoff_at": "17:30:00", "row_count": 1,
                           "artifact_sha256": artifact_sha}).decode()
    receipt = json_bytes({"trade_date": target, "role": HK_CACHE_ROLE, "stage_id": "D1_PREMARKET",
                          "status": "READY", "run_id": "original-hk-cache", "finished_at": finished,
                          "manifest_sha256": sha256(manifest.encode()).hexdigest(),
                          "artifact_sha256": artifact_sha, **SAFE}).decode()
    files = {"artifact.csv": raw, "manifest.json": manifest, "receipt.json": receipt}
    binding = {"source_date": DAY, "target_date": target}
    for name, content in files.items():
        binding[name.split(".")[0]] = {"path": name, "sha256": sha256(content.encode()).hexdigest()}
    return {"observed_at": finished, "source_timestamp": finished, "hk_cache": binding, "files": files}


@pytest.fixture
def chain(capture_home, native_calendar):
    cfg = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    owner = WorkflowOwner(cfg)
    ledger = PlanLedger(cfg.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    moment = [at("17:20:10")]
    live = NativePlanOwners(cfg, calendar=native_calendar, clock=lambda: moment[0], ledger=ledger)
    runner = PlanDispatcher(ledger, clock=lambda: moment[0], release_sha256=RELEASE,
                            owners=live.tasks, resolve_source=live.resolve_source,
                            committed_resolver=live.resolve_committed)

    def run(task):
        clock = HK_CLOSE_ROLES[task].split("/")[1]
        moment[0] = at(f"{clock[:2]}:{clock[2:]}:10")
        runner.tick()
        return ledger.read(DAY)["events"][f"fixed:{clock}:{task}"]

    return owner, live, run


def test_natural_evening_hk_ingest_cache_write_read(chain, monkeypatch):
    owner, live, run = chain
    raw = {"observed_at": at("17:17:01").isoformat(), "source_timestamp": at("16:10:00").isoformat(),
           "bars": hk_bars()}
    ingest_pin = stage_drop(owner, DAY, "hk/1720", raw)
    assert run("hk_ingest")["state"] == "DONE"
    assert len(V4Store(live.config.db_path).get_date_bars("HK", DAY, table="daily_bars")) == 1
    ingest = owner.publications.read(DAY, "hk", "1720")
    assert ingest["execution_mode"] == "NATURAL" and ingest["payload"]["staging_sha256"] == ingest_pin

    stage_drop(owner, DAY, "hk/1730", staged_cache())
    written = run("hk_cache_write")
    read = run("hk_cache_read")
    assert written["state"] == read["state"] == "DONE"
    assert written["attempts"][-1]["execution_mode"] == read["attempts"][-1]["execution_mode"] == "NATURAL"
    first = owner.publications.read(DAY, "hk", "1730")
    last = owner.publications.read(DAY, "hk", "1800")
    disk, rows = read_hk_cache(live.config.data_dir, DAY, NEXT_DAY)
    assert len(rows) == 1
    assert first["payload"]["cache_sha256"] == last["payload"]["cache_sha256"] == disk["cache_sha256"]
    assert last["payload"]["writer_publication_id"] == first["publication_id"]
    assert first["input_sha256"] == last["input_sha256"]
    assert f"native:hk/1800:{last['publication_id']}" in read["attempts"][-1]["refs"]
    # Both real status APIs must attribute each product to the exact attempt.
    pin = owner.publications.manifests.active().publication_id

    class ObservedClock(datetime):
        @classmethod
        def now(cls, zone):
            return at("18:15:00").astimezone(zone)

    monkeypatch.setattr("v4_core.api.plan_status.datetime", ObservedClock)
    with TestClient(_app(live.config)) as client:
        workflow, _ = _statuses(client, DAY, pin)
    proof = {row["event_key"]: row for row in workflow["task_runs"]}
    for slot, task, record in (("1720", "hk_ingest", ingest), ("1730", "hk_cache_write", first),
                               ("1800", "hk_cache_read", last)):
        row = proof[f"fixed:{slot}:{task}"]
        assert row["status"] == "DONE"
        assert row["native_publication_evidence"] == [{
            "ref": f"native:hk/{slot}:{record['publication_id']}", "role": "PRODUCER", "trade_date": DAY,
        }]


def test_cache_read_retries_only_composite_cas(chain, monkeypatch):
    owner, live, run = chain
    stage_drop(owner, DAY, "hk/1730", staged_cache())
    assert run("hk_cache_write")["state"] == "DONE"
    original_commit = CompositeManifests.commit
    original_read = read_hk_cache
    reads, attempts = [], []

    def conflicting_commit(self, *args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise PublicationConflict("NATIVE_COMPOSITE_CONCURRENT_COMMIT")
        return original_commit(self, *args, **kwargs)

    def counted_read(*args, **kwargs):
        reads.append(True)
        return original_read(*args, **kwargs)

    monkeypatch.setattr(CompositeManifests, "commit", conflicting_commit)
    monkeypatch.setattr("v4_core.runner.native_hk_windows.read_hk_cache", counted_read)
    assert run("hk_cache_read")["state"] == "DONE"
    assert len(attempts) == 2 and len(reads) == 1


@pytest.mark.parametrize("mutation,reason", [
    ("stale-bars", "HK_EXACT_CLOSE_ROWS_INVALID"),
    ("pre-close", "HK_EXACT_CLOSE_SOURCE_PIN_MISMATCH"),
    ("stale-drop", "CAPTURE_MEMBER_PRECEDES_WINDOW"),
])
def test_invalid_hk_ingest_is_not_published(chain, mutation, reason):
    owner, _, run = chain
    payload = {"observed_at": at("17:17:00").isoformat(), "source_timestamp": at("16:10:00").isoformat(),
               "bars": hk_bars()}
    if mutation == "stale-bars":
        payload["bars"] = hk_bars("2026-12-02")
    elif mutation == "pre-close":
        payload["source_timestamp"] = at("15:00:00").isoformat()
    else:
        payload["observed_at"] = at("16:45:00").isoformat()
    stage_drop(owner, DAY, "hk/1720", payload)
    failed = run("hk_ingest")
    assert failed["state"] == "FAILED" and failed["attempts"][-1]["reason"] == reason
    assert owner.publications.read(DAY, "hk", "1720") is None


@pytest.mark.parametrize("mutation,reason", [
    ("wrong-date", "HK_CACHE_SOURCE_SESSION_MISMATCH"),
    ("wrong-artifact-pin", "HK_CACHE_ARTIFACT_SHA_MISMATCH"),
    ("mutated-cache", "HK_CACHE_WRITER_OUTPUT_SHA_MISMATCH"),
    ("wrong-writer-composite", "HK_CACHE_WRITER_NATURAL_PIN_UNBOUND"),
])
def test_hk_cache_refuses_wrong_scope_or_mutated_bytes(chain, mutation, reason):
    owner, live, run = chain
    source = staged_cache("2026-12-07" if mutation == "wrong-date" else NEXT_DAY)
    if mutation == "wrong-artifact-pin":
        source["files"]["artifact.csv"] += "\n"
    stage_drop(owner, DAY, "hk/1730", source)
    written = run("hk_cache_write")
    if mutation in {"wrong-date", "wrong-artifact-pin"}:
        failed = written
    else:
        assert written["state"] == "DONE"
        if mutation == "mutated-cache":
            path = live.config.data_dir / "hk_cache" / f"{DAY}.json"
            data = json.loads(path.read_bytes())
            path.write_text(json.dumps(data, indent=2))
        else:
            writer = owner.publications.read(DAY, "hk", "1730")
            owner.publications.publish(DAY, "hk", "1730", {**writer["payload"], "unexpected": True},
                                       input_sha256=writer["input_sha256"], observed_at=at("17:45:00").isoformat(),
                                       mode="NATURAL", run_id="unrelated-replacement")
        failed = run("hk_cache_read")
    assert failed["state"] == "FAILED" and reason in failed["attempts"][-1]["reason"]
    assert owner.publications.read(DAY, "hk", "1800") is None


def test_missing_source_waits_and_holiday_or_replay_does_not_activate(chain):
    _, live, run = chain
    missing = run("hk_ingest")
    assert missing["state"] == "WAITING_INPUT" and not missing["attempts"]
    spec = missing["spec"]
    assert live.resolve_source(spec, at("17:20:10"), "BACKFILL").status == "BLOCKED"
    assert live.resolve_source(spec, at("17:25:00"), "NATURAL").status == "BLOCKED"
    holiday = {**spec, "execution_date": "2026-12-25", "scheduled_for": at("17:20:00", "2026-12-25").isoformat()}
    decision = live.resolve_source(holiday, at("17:20:00", "2026-12-25") + timedelta(seconds=1), "NATURAL")
    assert decision.status == "BLOCKED" and decision.reason == "HK_CLOSE_MARKET_SESSION_UNBOUND"
