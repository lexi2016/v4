"""Exercise the real 17:20–18:00 native owner on isolated date-bound evidence."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import runpy
import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from v4_core.composite_manifest import CompositeManifests, PublicationConflict
from v4_core.config import V4Config
from v4_core.contracts.workflows import HK_CLOSE_ROLES, SAFE
from v4_core.runner.cache_lanes import HK_CACHE_ROLE, read_hk_cache
from v4_core.runner import hk_original_owner as hk_owner
from v4_core.runner.hk_original_owner import (
    CACHE_STORE, CAPTURE_OWNER, LEGACY_RELEASE, OriginalOwnerPending, active_cache_claim,
    dispatch_receipt_digest, panel_fields, stage_original,
)
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import WriterBusy, json_bytes, writer_lease
from v4_core.runner.workflow_owner import WorkflowOwner
from v4_core.storage.db import V4Store

from test_v4_act032p_a2_plan_reads import _app, _statuses
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar

DAY = "2026-12-03"
NEXT_DAY = "2026-12-04"
RELEASE = "a" * 64


def at(clock, day=DAY):
    return datetime.fromisoformat(f"{day}T{clock}+08:00")


def staged_bars(day=DAY, *, bars_day=None, finished="17:20:05", release=LEGACY_RELEASE):
    data_date = day.replace("-", "")
    panel = json_bytes({"schema_version": "v3.macos.research_panel_receipt.v1", "target_date": data_date, "lane": "HK", "status": "READY", "row_count": 1,
                        "source_sha256": "c" * 64,
                        "rows": [{"code": "HK.00700", "trade_date": (bars_day or day).replace("-", ""), "open": 100,
                                  "high": 120, "low": 90, "close": 110, "turnover": 1000, "volume": 100}],
                        **SAFE})
    observed = at(finished, day).isoformat()
    dispatch = {"release_id": release, "slot": "1720", "mode": "LIVE", "status": "SUCCEEDED",
                           "business_date": data_date, "scheduled_date": data_date, "target_date": data_date,
                           "finished_at": observed, "prev_ledger_sha256": "", "run_id": "d" * 32, **SAFE,
                           "workload_results": [{"workload_id": "research_panel_daily_hk", "status": "SUCCEEDED",
                            **SAFE, "_authoritative_payload": {"target_date": data_date, "lane": "HK", "status": "READY",
                             **SAFE, "lanes": {"HK": {"status": "READY", "receipt_bytes": len(panel),
                                                       "receipt_sha256": sha256(panel).hexdigest()}}}}]}
    dispatch["ledger_sha256"] = dispatch_receipt_digest(dispatch)
    return {"observed_at": observed, "source_timestamp": observed,
            "original_owner": panel_fields(json_bytes(dispatch), panel)}


def test_shared_scheduler_successor_is_verified_only_with_its_signed_manifest(monkeypatch):
    day = "2026-12-08"
    valid = json_bytes({"release_id": hk_owner.DAILY_SPLIT_RELEASE, "RESEARCH_ONLY": True, **SAFE})
    captured, changed = [], [valid]

    def read(root, relative):
        captured.append((root, relative))
        return changed[0]

    monkeypatch.setattr(hk_owner, "_read", read)
    monkeypatch.setattr(hk_owner, "DAILY_SPLIT_RELEASE_SHA256", sha256(valid).hexdigest())
    current = staged_bars(day, release=hk_owner.DAILY_SPLIT_RELEASE)
    observed, rows = hk_owner.verified_original_bars(day, at("17:20:00", day), at("17:20:06", day), current)
    assert observed == at("17:20:05", day) and rows[0]["symbol"] == "00700.HK"
    assert captured == [(Path.home(), hk_owner.DAILY_SPLIT_MANIFEST)]
    changed[0] = valid.replace(b"false", b"true")
    with pytest.raises(ValueError, match="HK_ORIGINAL_1720_DISPATCH_UNBOUND"):
        hk_owner.verified_original_bars(day, at("17:20:00", day), at("17:20:06", day), current)
    earlier = "2026-12-07"
    with pytest.raises(ValueError, match="HK_ORIGINAL_1720_DISPATCH_UNBOUND"):
        hk_owner.verified_original_bars(earlier, at("17:20:00", earlier), at("17:20:06", earlier),
                                       staged_bars(earlier, release=hk_owner.DAILY_SPLIT_RELEASE))
    assert hk_owner.verified_original_bars(earlier, at("17:20:00", earlier), at("17:20:06", earlier),
                                           staged_bars(earlier))[1][0]["symbol"] == "00700.HK"


def test_hk_original_packed_partition_retains_only_the_unquarantined_bars():
    source = staged_bars()
    authority = source["original_owner"]
    panel = json.loads(authority["panel_receipt"])
    dispatch = json.loads(authority["dispatch_receipt"])
    day = DAY.replace("-", "")
    panel["rows"].append({**panel["rows"][0], "code": "HK.03033", "turnover": 2**65})
    panel.update(packed_codes=["HK.00700"], packed_code_count=1, expected_code_count=2,
                 expected_price_codes=["HK.00700", "HK.03033"], quarantined_code_count=1,
                 quarantine=[{"code": "HK.03033", "trade_date": day, "reason": "PACK_RANGE"}])

    def reseal():
        panel_raw = json_bytes(panel)
        cited = dispatch["workload_results"][0]["_authoritative_payload"]["lanes"]["HK"]
        cited.update(receipt_bytes=len(panel_raw), receipt_sha256=sha256(panel_raw).hexdigest())
        dispatch["ledger_sha256"] = dispatch_receipt_digest(dispatch)
        source["original_owner"] = panel_fields(json_bytes(dispatch), panel_raw)

    reseal()
    _, rows = hk_owner.verified_original_bars(DAY, at("17:20:00"), at("17:20:06"), source)
    assert [row["symbol"] for row in rows] == ["00700.HK"]
    panel["quarantine"][0]["code"] = "HK.00700"
    reseal()
    with pytest.raises(ValueError, match="HK_ORIGINAL_1720_PANEL_PARTITION_INVALID"):
        hk_owner.verified_original_bars(DAY, at("17:20:00"), at("17:20:06"), source)


def staged_cache(target=NEXT_DAY, *, finished="17:30:05"):
    proof = "fixture-exact-history-proof"
    history_id = sha256(proof.encode()).hexdigest()
    raw = "trade_date,signal_date,code_norm,rank,score_prob_active,history_resolution_identity\n"
    raw += "".join(f"{target},{DAY},{rank:05d},{rank},0.8,{history_id}\n" for rank in range(1, 101))
    observed = at(finished).isoformat()
    artifact_sha = sha256(raw.encode()).hexdigest()
    manifest = json_bytes({"schema_version": "v3_shared_data.manifest.v1", "trade_date": target, "signal_date": DAY,
                           "provenance": {"signal_date": DAY, "source_contract": "tdx_vipdoc_71_day_prob_active",
                                          "history_resolution_proof": proof},
                           "market": "HK_CONNECT", "stage_id": "D1_PREMARKET", "temporal_cutoff_safe": True,
                           "captured_at": observed, "cutoff_at": "17:30:00", "row_count": 100,
                           "artifact_sha256": artifact_sha}).decode()
    run_id = "original-hk-cache"
    receipt = json_bytes({"schema_version": "v3_shared_data.receipt.v1", "owner": "v3_shared_data", "trade_date": target, "role": HK_CACHE_ROLE, "stage_id": "D1_PREMARKET",
                          "status": "READY", "run_id": run_id, "finished_at": observed,
                          "manifest_sha256": sha256(manifest.encode()).hexdigest(),
                          "artifact_sha256": artifact_sha, **SAFE}).decode()
    root = f"runs/{target.replace('-', '')}/{HK_CACHE_ROLE}/{run_id}"
    files = {f"{root}/artifact.csv": raw, f"{root}/manifest.json": manifest, f"{root}/receipt.json": receipt}
    pointer = {"owner": "v3_shared_data", "status": "READY", "run_id": run_id, "idempotency_key": "f" * 64,
               "updated_at": observed}
    for path, content in files.items():
        kind = Path(path).stem
        pointer[f"{kind}_relative"] = path
        pointer[f"{kind}_sha256"] = sha256(content.encode()).hexdigest()
    return {"observed_at": observed, "source_timestamp": observed, "files": files,
            "original_owner": {"pointer": pointer, "pointer_sha256": sha256(json_bytes(pointer)).hexdigest()}}


def stage_drop(owner, role, fields, *, capture_owner=CAPTURE_OWNER):
    stage = owner.inputs / DAY / "staged"
    stage.mkdir(parents=True, exist_ok=True)
    raw = json_bytes({"trade_date": DAY, "role": role, "capture_mode": REAL_CAPTURE, **fields, **SAFE})
    digest = sha256(raw).hexdigest()
    index = json_bytes({"schema": STAGING_SCHEMA, "trade_date": DAY, "capture_mode": REAL_CAPTURE,
                        "capture_owner": capture_owner, "sources": {role: {"path": f"{digest}.json", "sha256": digest}},
                        **SAFE})
    pin = sha256(index).hexdigest()
    (stage / f"{digest}.json").write_bytes(raw)
    (stage / f"{pin}.json").write_bytes(index)
    return pin


def write_original_tree(old, bars, cache):
    compact = DAY.replace("-", "")
    dispatch = old / "dispatcher/receipts/live" / compact / "1720" / ("d" * 32 + ".dispatch-receipt.json")
    panel = old / "research_panel_daily/receipts" / f"hk-{compact}.json"
    objects = {dispatch: bars["original_owner"]["dispatch_receipt"], panel: bars["original_owner"]["panel_receipt"]}
    shared = old / CACHE_STORE
    objects.update({shared / k: v for k, v in cache["files"].items()})
    latest = {"schema_version": "v3_shared_data.latest.v1",
              "entries": {f"{NEXT_DAY.replace('-', '')}/{HK_CACHE_ROLE}": cache["original_owner"]["pointer"]}}
    objects[shared / "latest.json"] = json_bytes(latest).decode()
    for path, content in objects.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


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

    return owner, live, run, moment


def test_shared_hk_export_uses_native_staging_lock_and_rejects_late_or_wrong_date(chain, tmp_path, monkeypatch):
    owner, live, _, _ = chain
    original = tmp_path / "original-owner"
    first, second, cache = staged_bars(), staged_bars(finished="17:20:07"), staged_cache()
    write_original_tree(original, first, cache)
    stage = owner.inputs / DAY / "staged"

    def export():
        return stage_original(original, live.config.base_dir, live.calendar, "1720", at("17:20:10"))

    with writer_lease(stage, live.config.logs_dir, "isolated-native-staging-writer"):
        with pytest.raises(OriginalOwnerPending, match="STAGE_BUSY"):
            export()
    assert not list(stage.glob("*.json"))

    read_original = hk_owner._ingest_source

    def rotate_after_first_read(*args):
        result = read_original(*args)
        write_original_tree(original, second, cache)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(hk_owner, "_ingest_source", rotate_after_first_read)
        with pytest.raises(ValueError, match="SOURCE_GENERATION_CHANGED"):
            export()
    assert all(json.loads(path.read_bytes()).get("schema") != STAGING_SCHEMA for path in stage.glob("*.json"))

    published = export()
    assert export() == published
    write_original_tree(original, first, cache)
    with pytest.raises(ValueError, match="STAGE_GENERATION_CONFLICT"):
        export()
    previous_index = stage / f"{published['staging_sha256']}.json"
    assert sha256(previous_index.read_bytes()).hexdigest() == published["staging_sha256"]

    wrong_index = json_bytes({**json.loads(previous_index.read_bytes()), "trade_date": NEXT_DAY})
    (stage / f"{sha256(wrong_index).hexdigest()}.json").write_bytes(wrong_index)
    write_original_tree(original, second, cache)
    with pytest.raises(ValueError, match="STAGE_GENERATION_UNBOUND"):
        export()


def test_natural_evening_hk_ingest_cache_write_read(chain, monkeypatch, tmp_path):
    owner, live, run, _ = chain
    old = tmp_path / "original-owner"
    write_original_tree(old, staged_bars(), staged_cache())
    bars = stage_original(old, live.config.base_dir, live.calendar, "1720", at("17:20:10"))
    ingest_pin = bars["staging_sha256"]
    assert stage_original(old, live.config.base_dir, live.calendar, "1720", at("17:20:15")) == bars
    assert run("hk_ingest")["state"] == "DONE"
    assert len(V4Store(live.config.db_path).get_date_bars("HK", DAY, table="daily_bars")) == 1
    ingest = owner.publications.read(DAY, "hk", "1720")
    assert ingest["execution_mode"] == "NATURAL" and ingest["payload"]["staging_sha256"] == ingest_pin

    cache = stage_original(old, live.config.base_dir, live.calendar, "1730", at("17:30:10"))
    written = run("hk_cache_write")
    read = run("hk_cache_read")
    assert written["state"] == read["state"] == "DONE"
    assert written["attempts"][-1]["execution_mode"] == read["attempts"][-1]["execution_mode"] == "NATURAL"
    first = owner.publications.read(DAY, "hk", "1730")
    last = owner.publications.read(DAY, "hk", "1800")
    disk, rows = read_hk_cache(live.config.data_dir, DAY, NEXT_DAY)
    assert len(rows) == 100 and first["payload"]["staging_sha256"] == cache["staging_sha256"]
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
    owner, live, run, _ = chain
    stage_drop(owner, "hk/1730", staged_cache())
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
    ("stale-bars", "HK_ORIGINAL_1720_PANEL_ROWS_INVALID"),
    ("pre-close-original", "HK_ORIGINAL_1720_RECEIPT_OUTSIDE_NATURAL_WINDOW"),
    ("stale-drop", "CAPTURE_MEMBER_PRECEDES_WINDOW"),
    ("wrong-owner", "HK_EXACT_ORIGINAL_OWNER_ID_UNBOUND"),
    ("distorted-original", "HK_ORIGINAL_1720_PANEL_RECEIPT_NOT_CITED"),
    ("wrong-ledger-sha", "HK_ORIGINAL_1720_DISPATCH_LEDGER_SHA_MISMATCH"),
])
def test_invalid_hk_ingest_is_not_published(chain, mutation, reason):
    owner, _, run, _ = chain
    payload = staged_bars(bars_day="2026-12-02" if mutation == "stale-bars" else DAY,
                          finished="15:59:00" if mutation == "pre-close-original" else "17:20:05")
    if mutation == "pre-close-original":
        payload["observed_at"] = payload["source_timestamp"] = at("17:20:05").isoformat()
    elif mutation == "stale-drop":
        payload["observed_at"] = payload["source_timestamp"] = at("16:45:00").isoformat()
    elif mutation == "distorted-original":
        upstream = payload["original_owner"]
        payload["original_owner"] = panel_fields(upstream["dispatch_receipt"].encode(),
                                                (upstream["panel_receipt"] + "\n").encode())
    elif mutation == "wrong-ledger-sha":
        upstream = payload["original_owner"]
        dispatch = json.loads(upstream["dispatch_receipt"])
        dispatch["ledger_sha256"] = "a" * 64
        payload["original_owner"] = panel_fields(json_bytes(dispatch), upstream["panel_receipt"].encode())
    stage_drop(owner, "hk/1720", payload,
               capture_owner="unexpected-producer" if mutation == "wrong-owner" else CAPTURE_OWNER)
    failed = run("hk_ingest")
    assert failed["state"] == "FAILED" and failed["attempts"][-1]["reason"] == reason
    assert owner.publications.read(DAY, "hk", "1720") is None


@pytest.mark.parametrize("mutation,reason", [
    ("wrong-date", "HK_ORIGINAL_1730_CACHE_PATH_UNBOUND"),
    ("pre-close-original", "HK_ORIGINAL_1730_RECEIPT_OUTSIDE_NATURAL_WINDOW"),
    ("wrong-artifact-pin", "HK_CACHE_ARTIFACT_SHA_MISMATCH"),
    ("mutated-cache", "HK_CACHE_WRITER_OUTPUT_SHA_MISMATCH"),
    ("wrong-writer-composite", "HK_CACHE_WRITER_NATURAL_PIN_UNBOUND"),
])
def test_hk_cache_refuses_wrong_scope_or_mutated_bytes(chain, mutation, reason):
    owner, live, run, _ = chain
    source = staged_cache("2026-12-07" if mutation == "wrong-date" else NEXT_DAY,
                          finished="16:00:00" if mutation == "pre-close-original" else "17:30:05")
    if mutation == "wrong-artifact-pin":
        source["files"][source["original_owner"]["pointer"]["artifact_relative"]] += "\n"
    elif mutation == "pre-close-original":
        source["observed_at"] = source["source_timestamp"] = at("17:30:05").isoformat()
    stage_drop(owner, "hk/1730", source)
    written = run("hk_cache_write")
    if mutation in {"wrong-date", "wrong-artifact-pin", "pre-close-original"}:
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
    _, live, run, _ = chain
    missing = run("hk_ingest")
    assert missing["state"] == "WAITING_INPUT" and not missing["attempts"]
    spec = missing["spec"]
    assert live.resolve_source(spec, at("17:20:10"), "BACKFILL").status == "BLOCKED"
    assert live.resolve_source(spec, at("17:25:00"), "NATURAL").status == "BLOCKED"
    holiday = {**spec, "execution_date": "2026-12-25", "scheduled_for": at("17:20:00", "2026-12-25").isoformat()}
    decision = live.resolve_source(holiday, at("17:20:00", "2026-12-25") + timedelta(seconds=1), "NATURAL")
    assert decision.status == "BLOCKED" and decision.reason == "HK_CLOSE_MARKET_SESSION_UNBOUND"


def test_exporter_refuses_past_clock_waits_for_new_receipt_and_limits_io(chain, tmp_path):
    _, live, _, _ = chain
    old = tmp_path / "upstream"
    old.mkdir()
    with pytest.raises(ValueError, match="OUTSIDE_NATURAL_WINDOW"):
        stage_original(old, live.config.base_dir, live.calendar, "1720", at("17:22:00"))
    with pytest.raises(OriginalOwnerPending):
        stage_original(old, live.config.base_dir, live.calendar, "1720", at("17:20:01"))
    write_original_tree(old, staged_bars(), staged_cache())
    with pytest.raises(OriginalOwnerPending, match="RECEIPT_AFTER_POLL"):
        stage_original(old, live.config.base_dir, live.calendar, "1720", at("17:20:01"))
    with pytest.raises(ValueError, match="OUTSIDE_NATURAL_WINDOW"):
        stage_original(old, live.config.base_dir, live.calendar, "1720", at("17:21:59"),
                       clock=lambda: at("17:22:00"))

    hook_factory = runpy.run_path(str(Path(__file__).resolve().parents[1] / "launch/plan_hk_export.py"))["audit_hook"]
    stage = live.config.data_dir / "native_inputs" / DAY / "staged"
    permitted = old / "research_panel_daily/receipts" / f"hk-{DAY.replace('-', '')}.json"
    protected = old / "private"
    check = hook_factory(stage, (permitted,), (old,), ())
    check("open", (str(permitted), "r", 0))
    for event, args in [
        ("open", (str(protected), "r", 0)),
        ("open", (str(permitted), "w", 1)),
        ("subprocess.Popen", ("/usr/bin/curl",)),
        ("socket.connect", ((127, 0, 0, 1),)),
    ]:
        with pytest.raises(PermissionError, match="PLAN_HK_EXPORT_IO_DENIED"):
            check(event, args)


def test_1730_claims_at_original_clock_and_accepts_independent_1733_source(chain, tmp_path, monkeypatch):
    owner, live, run, moment = chain
    old = tmp_path / "old"
    write_original_tree(old, staged_bars(), staged_cache(finished="17:33:46"))
    start, late = at("17:30:00"), at("17:33:46")
    actions = []

    def clock_sleep(seconds):
        moment[0] += timedelta(seconds=seconds)
        if moment[0] >= late and not actions:
            with pytest.raises(ValueError, match="NATURAL_CLAIM_UNBOUND"):
                active_cache_claim(live.ledger, DAY, start, moment[0], "f" * 64)
            claim_at = active_cache_claim(live.ledger, DAY, start, moment[0], RELEASE)
            actions.append(stage_original(old, live.config.base_dir, live.calendar, "1730", moment[0],
                                          claimed_at=claim_at))

    monkeypatch.setattr("v4_core.runner.native_hk_windows.sleep", clock_sleep)
    result = run("hk_cache_write")
    assert result["state"] == "DONE" and actions
    attempt = result["attempts"][-1]
    assert attempt["execution_mode"] == "NATURAL"
    assert attempt["started_at"] == at("17:30:10").isoformat()
    assert attempt["completed_at"] == late.isoformat()
    cache = owner.publications.read(DAY, "hk", "1730")
    assert cache["payload"]["available_at"] == late.isoformat()


def test_1730_missing_source_heartbeats_then_stops_without_late_claim(chain, monkeypatch):
    owner, live, run, moment = chain

    def clock_sleep(_):
        moment[0] += timedelta(seconds=30)

    monkeypatch.setattr("v4_core.runner.native_hk_windows.sleep", clock_sleep)
    result = run("hk_cache_write")
    attempt = result["attempts"][-1]
    assert result["state"] == "FAILED" and attempt["reason"] == "HK_CACHE_ORIGINAL_RECEIPT_DEADLINE"
    assert datetime.fromisoformat(attempt["lease_expires_at"]) > at("17:45:00")
    assert owner.publications.read(DAY, "hk", "1730") is None
    assert not (live.config.data_dir / "hk_cache" / f"{DAY}.json").exists()
    assert live.resolve_source(result["spec"], at("17:32:00"), "NATURAL").status == "BLOCKED"



@pytest.mark.parametrize("crosses_deadline", [False, True])
def test_1730_stage_discovery_uses_post_scan_clock(chain, monkeypatch, crosses_deadline):
    owner, live, run, moment = chain
    original_find = live.hk_close.find_staged
    finishes = at("17:44:59") if crosses_deadline else at("17:30:12")
    staged = False

    def find_with_concurrent_arrival(cfg, start, *, roles):
        nonlocal staged
        if not staged and (not crosses_deadline or moment[0] >= at("17:44:40")):
            stage_drop(owner, "hk/1730", staged_cache(finished=finishes.strftime("%H:%M:%S")))
            moment[0] = finishes + timedelta(seconds=1)
            staged = True
        return original_find(cfg, start, roles=roles)

    def clock_sleep(_):
        moment[0] += timedelta(seconds=30)

    monkeypatch.setattr(live.hk_close, "find_staged", find_with_concurrent_arrival)
    monkeypatch.setattr("v4_core.runner.native_hk_windows.sleep", clock_sleep)
    result = run("hk_cache_write")
    assert staged
    if crosses_deadline:
        assert result["state"] == "FAILED"
        assert result["attempts"][-1]["reason"] == "HK_CACHE_ORIGINAL_RECEIPT_DEADLINE"
        assert owner.publications.read(DAY, "hk", "1730") is None
        assert not (live.config.data_dir / "hk_cache" / f"{DAY}.json").exists()
    else:
        assert result["state"] == "DONE"
        record = owner.publications.read(DAY, "hk", "1730")
        assert record["payload"]["available_at"] == finishes.isoformat()


def test_1730_retries_only_transient_heartbeat_contention(chain, monkeypatch):
    owner, live, run, moment = chain
    heartbeat = live.ledger.heartbeat
    owner_available = at("17:30:44")
    attempts = []

    def transient_heartbeat(*args, **kwargs):
        attempts.append(moment[0])
        if len(attempts) == 1:
            raise WriterBusy("fixture ledger contention")
        return heartbeat(*args, **kwargs)

    def clock_sleep(seconds):
        moment[0] += timedelta(seconds=seconds)
        if moment[0] == owner_available:
            stage_drop(owner, "hk/1730", staged_cache(finished="17:30:44"))

    monkeypatch.setattr(live.ledger, "heartbeat", transient_heartbeat)
    monkeypatch.setattr("v4_core.runner.native_hk_windows.sleep", clock_sleep)
    result = run("hk_cache_write")
    assert result["state"] == "DONE" and len(result["attempts"]) == 1
    assert attempts == [at("17:30:40"), at("17:30:41")]
    assert owner.publications.read(DAY, "hk", "1730") is not None


@pytest.mark.parametrize("admit_sqlite", [False, True])
def test_hk_ingest_under_natural_scheduler_fence(chain, admit_sqlite):
    owner, live, _, _ = chain
    stage_drop(owner, "hk/1720", staged_bars())
    stage_drop(owner, "hk/1730", staged_cache())
    core = Path(__file__).resolve().parents[1]
    program = """
import json, os, runpy, socket, sqlite3, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
core, home, calendar, enabled = Path(sys.argv[1]), Path(sys.argv[2]), bytes.fromhex(sys.argv[3]), sys.argv[4] == "1"
sys.path[:0] = [str(core), sys.argv[5]]
from datetime import datetime
from hashlib import sha256
from v4_core.config import V4Config
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.runner import native_capture_scope, native_hk_windows
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.workflow_owner import WorkflowOwner

native_capture_scope._trusted_workspace = lambda: home.parent
cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
calendar = SessionCalendar.from_bytes(calendar, sha256(calendar).hexdigest())
day = "2026-12-03"
ledger = PlanLedger(cfg.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
now = None
bindings = NativePlanOwners(cfg, calendar=calendar, clock=lambda: now, ledger=ledger)
dispatcher = PlanDispatcher(ledger, clock=lambda: now, release_sha256="a" * 64,
                            resolve_source=bindings.resolve_source, owners=bindings.tasks)
owner = WorkflowOwner(cfg)
launch = runpy.run_path(str(core / "launch/plan_tick.py"))
original = native_hk_windows.run_slot

def denied(operation):
    try:
        operation()
    except PermissionError as err:
        assert str(err) == "PLAN_DRY_RUN_EXTERNAL_IO_DENIED", err
    else:
        raise AssertionError("permission fence leaked")

def check_active(*args, **kwargs):
    if enabled:
        denied(lambda: sqlite3.connect(home / "data" / "other.sqlite3"))
        denied(lambda: sqlite3.connect(cfg.db_path.as_uri() + "?mode=rw", uri=True))
        denied(socket.socket)
        with ThreadPoolExecutor(max_workers=1) as thread:
            thread.submit(lambda: denied(lambda: sqlite3.connect(cfg.db_path))).result()
    return original(*args, **kwargs)
native_hk_windows.run_slot = check_active
files = {p.relative_to(core).as_posix(): sha256(p.read_bytes()).hexdigest()
         for p in (core / "v4_core").rglob("*.py")}
release = {"legacy_paths": [], "protected_roots": [], "files": files,
           "native_capture_roles": "pins/native-capture-roles.json"}
audit = launch["install_fence"](core, release, writable_state=home, allow_hk_ingest_sqlite=enabled)
denied(lambda: sqlite3.connect(cfg.db_path))
denied(socket.socket)
denied(lambda: subprocess.Popen(["/bin/true"]))
states = []
for slot, task in (("1720", "hk_ingest"), ("1730", "hk_cache_write"), ("1800", "hk_cache_read")):
    now = datetime.fromisoformat(f"{day}T{slot[:2]}:{slot[2:]}:10+08:00")
    dispatcher.tick()
    event = ledger.read(day)["events"][f"fixed:{slot}:{task}"]
    states.append([event["state"], event["attempts"][-1]["reason"]])
    denied(lambda: sqlite3.connect(cfg.db_path))
report = audit()
if enabled:
    first = owner.publications.read(day, "hk", "1720")
    assert first["payload"]["detail"]["hk_ingested_accepted"] == 1
    assert report["hk_ingest_sqlite_authorized_events"]["sqlite3.connect"] > 0
first = owner.publications.read(day, "hk", "1730")
last = owner.publications.read(day, "hk", "1800")
assert first["payload"]["cache_sha256"] == last["payload"]["cache_sha256"]
assert last["payload"]["writer_publication_id"] == first["publication_id"]
print(json.dumps({"states": states, "audit": report}))
"""
    result = subprocess.run(
        [sys.executable, "-IBS", "-c", program, str(core), str(live.config.base_dir),
         live.calendar.raw.hex(), str(int(admit_sqlite)), str(Path(pytest.__file__).parent.parent)],
        check=False, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    expected = ["DONE", ""] if admit_sqlite else ["FAILED", "OSERROR:PLAN_DRY_RUN_EXTERNAL_IO_DENIED"]
    assert report["states"] == [expected, ["DONE", ""], ["DONE", ""]]
    assert report["audit"]["denials_by_method"]["sqlite3.connect"] >= 4
