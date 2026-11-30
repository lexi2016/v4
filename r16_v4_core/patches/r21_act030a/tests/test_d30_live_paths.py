from datetime import datetime, timedelta
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from v4_core.config import V4Config
from v4_core.runner import cli, dispatch
from v4_core.runner.evidence import FileEvidence
from v4_core.runner.live_research_owner import canonical, preopen_sources, read_live_lane
from v4_core.runner.slots import run_slot_1_preopen_research
from v4_core.storage.db import V4Store


PATCHES = Path(__file__).resolve().parents[2]
DAY = "2026-11-23"
STAMP = DAY.replace("-", "")
SAFETY = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
PROOF = {"execution_mode": "BACKFILL", "candidate_commit_sha": "a" * 40, "release_manifest_sha256": "b" * 64}


def at(hour, minute):
    return datetime.fromisoformat(DAY).replace(hour=hour, minute=minute, tzinfo=cli.BEIJING)


def write(root, relative, value):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def overlay(name, path):
    spec = spec_from_file_location(f"content_projection.act030a_test_{name}", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage_rows_require_a_terminal_digest_and_verified_selection(tmp_path):
    from content_projection.live_stage_reads import LiveStageReads
    from v4_core.runner.main_windows import _read_selection

    home, owner = tmp_path / "home", tmp_path / "owner"
    stage = "STAGE_0925"
    lane = "A_SHARE"
    run = "run-one"
    prefix = f"selection_runs/{STAMP}/{lane}_SELECTION_{stage}/{run}"
    keys = {"market": lane, "stage_id": stage, "trade_date": DAY, "run_id": run,
            "algorithm_sha256": "a" * 64, "raw_artifact_sha256": "b" * 64, **SAFETY}
    artifact = write(owner / "selection", f"{prefix}/artifact.csv", b"code,rank,score,status\n000001.SZ,1,9.0,PARTIAL\n")
    envelope = {**keys, "artifact_id": "artifact-one", "selected_rows": 1}
    manifest = {**keys, "row_count": 1, "artifact_sha256": artifact, "selection_envelope": envelope}
    selection_receipt = {**keys, "artifact_sha256": artifact, "manifest_sha256": canonical(manifest)}
    binding = {**keys, "artifact_id": "artifact-one", "selected_rows": 1,
               "manifest_canonical_sha256": canonical(manifest),
               "receipt_canonical_sha256": canonical(selection_receipt)}
    for kind, name, contents in (("artifact", "artifact.csv", None), ("manifest", "manifest.json", manifest),
                                 ("receipt", "receipt.json", selection_receipt)):
        binding[f"{kind}_relative"] = f"{prefix}/{name}"
        binding[f"{kind}_bytes_sha256"] = write(owner / "selection", f"{prefix}/{name}", contents) if contents else artifact
    owner_file = f"receipts/{STAMP}/{stage}/receipt.json"
    owner_digest = write(owner, owner_file, {
        **SAFETY, "schema_version": "stage_center.runner.receipt.v1", "runner": "stage_center",
        "trade_date": DAY, "stage_id": stage, "dispatch_mode": "RECOVERY", "due_status": "LATE_CATCHUP_REPLAY",
        "write_performed": True, "selection_artifacts": {lane: binding},
    })
    rows, selection = _read_selection(owner, DAY, stage, "A", binding)
    relative = f"main_windows_backfill/{DAY}/{stage}.json"
    owner_ref = {"path": owner_file, "sha256": owner_digest}
    digest = write(home / "data", relative, {
        **SAFETY, "schema": "v4_core.main_window.v1", "status": "PARTIAL", "trade_date": DAY,
        "stage_id": stage, "source_owner_root": str(owner), "owner_receipt": owner_ref,
        "market_results": {"A": {"status": "PARTIAL", "owner_rows": rows, "watch_rows": [{"symbol": "000002.SZ"}],
                                "owner_row_count": 1, "owner_selection": selection}},
    })
    detail = {"stage_id": stage, "artifact": str(home / "data" / relative), "artifact_sha256": digest,
              "owner_receipt": owner_ref}
    path = f"daily_windows_backfill/{DAY}_0925.jsonl"
    write(home / "logs", path, {**PROOF, "schedule_status": "PARTIAL", "trade_date": DAY,
                               "window": "09:25", "workload": {"detail": detail}})
    raw = {"rows": [], "markets": {"A": {}, "HK": {}}, "selection_markets": {"A_SHARE": {}, "HK_CONNECT": {}},
           "stage": {}, "execution_evidence": {}, "cannot_confirm": ["OWNER_SELECTION_MANIFEST_RECEIPT_UNVERIFIED"]}
    reader = LiveStageReads(home / "data", owner)
    result = reader.stage(raw, STAMP, stage)
    assert result["status"] == "PARTIAL_WITH_ROWS"
    assert [row["symbol"] for row in result["rows"]] == ["000001.SZ"]
    assert result["selected_a_rows"] == 1
    assert result["rows"][0]["natural_verified"] is False
    assert "OWNER_SELECTION_MANIFEST_RECEIPT_UNVERIFIED" not in result["cannot_confirm"]
    (owner / "selection" / binding["artifact_relative"]).write_bytes(b"tampered")
    assert reader.stage(raw, STAMP, stage) is raw


def test_owner_wait_runs_parallel_window_and_recovers_only_new_evidence(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path / "home")
    owner = tmp_path / "owner"
    moment = at(9, 35)
    ready = {"STAGE_0930_0935": at(9, 45), "STAGE_0935_0940": at(9, 40)}
    digests = {"STAGE_0930_0935": "a", "STAGE_0935_0940": "b"}
    nested = []

    def observation(_owner, start, stage, now, *, repair=False):
        if now < ready[stage]:
            raise cli.EvidenceError("not yet")
        return FileEvidence(stage, digests[stage], b"{}"), {}

    def complete(_cfg, start, now, phase, slot, lease, **kwargs):
        stage = cli.MAIN_STAGES[start.hour, start.minute].stage_id
        return "PARTIAL", {"detail": {"owner_receipt": {"sha256": digests[stage]}}}, {}

    def poll(seconds):
        nonlocal moment
        moment += timedelta(seconds=seconds)
        if moment >= at(9, 40) and not nested:
            nested.append(cli.run_scheduled_window(cfg, at(9, 40), stage_owner_root=owner))

    monkeypatch.setattr(cli, "observe_stage_receipt", observation)
    monkeypatch.setattr(cli, "dispatch_window", complete)
    result = cli.run_scheduled_window(cfg, moment, stage_owner_root=owner, wait_for_deadlines=True,
                                      completion_clock=lambda: moment, poll_sleep=poll)
    assert result["evidence_observed_through"] == at(9, 45).isoformat()
    assert nested[0]["schedule_status"] == "PARTIAL"
    assert cli.run_scheduled_window(cfg, at(10, 0), stage_owner_root=owner,
                                   resume_window="09:35")["reason"] == "STAGE_OWNER_EVIDENCE_UNCHANGED"
    digests["STAGE_0930_0935"] = "new"
    recovered = cli.run_scheduled_window(cfg, at(10, 0), stage_owner_root=owner, resume_window="09:35")
    assert recovered["execution_mode"] == "RECOVERY"
    assert recovered["workload"]["detail"]["owner_receipt"]["sha256"] == "new"
    write(cfg.logs_dir, f"daily_windows/{DAY}_0940.jsonl",
          b'{"schedule_status":"WRITER_BUSY","execution_mode":"NATURAL"}\n')
    retried = cli.run_scheduled_window(cfg, at(10, 1), stage_owner_root=owner, resume_window="09:40")
    assert retried["execution_mode"] == "RECOVERY" and retried["schedule_status"] == "PARTIAL"


def test_live_lane_reads_only_exact_bound_owner_snapshot(tmp_path):
    owner, news = tmp_path / "owner", tmp_path / "news"
    path = f"research/hourly/live/{STAMP}/1000.json"
    articles = [{"archive_date": STAMP, "article_id": "one", "published_at": at(9, 50).isoformat()}]
    pool = [{"archive_date": STAMP, "stock_code": code} for code in ("000001", "251123")]
    basis = {**SAFETY, "archive_date": STAMP, "article_count": 1, "stock_pool_count": 2, "source_input_sha256": "c" * 64}
    digest = write(owner, path, {
        **basis, "schema_version": "v3_5.research_archive.v1", "status": "READY",
        "source_generated_at": at(10, 0).isoformat(), "articles": articles, "stock_pool": pool,
    })
    write(owner, "manifest.json", {path: digest})
    write(owner, f"receipts/{path}", {**basis, "schema_version": "v3_5.hourly_research_receipt.v1",
                                    "slot": "1000", "mode": "LIVE", "payload_path": path,
                                    "payload_sha256": digest})
    result = read_live_lane(DAY, "EXACT", roots=(owner, news), asof=at(10, 1))
    assert result["status"] == "LIVE_HOURLY"
    assert result["stock_research_daily"] == pool[:1]
    assert result["stock_research_timeline"][0]["event_id"] == "one"
    assert preopen_sources(DAY, at(7, 0), roots=(owner, news), market_root=tmp_path)["materials_count"] == 0
    write(owner, path, {})
    assert read_live_lane(DAY, "EXACT", roots=(owner, news), asof=at(10, 1)) is None


def test_new_day_slot1_route_reads_backfill_gap_without_falsifying_natural(tmp_path):
    cfg = V4Config.from_env(tmp_path / "home")
    result = run_slot_1_preopen_research(cfg, DAY, scheduled=True, receipt_provenance=PROOF,
                                         source_summary=preopen_sources(DAY, at(7, 0), roots=(tmp_path, tmp_path),
                                                                        market_root=tmp_path))
    assert result["status"] == "CANNOT_CONFIRM"
    src = overlay("slot1", PATCHES / "r21_act029d/content_projection/slot1_reads.py")
    app = overlay("overlay", PATCHES / "r21_act028/candidate/content_projection/read_overlay.py")
    candidate = app.ContentProjection.__new__(app.ContentProjection)
    candidate.app = FastAPI()
    candidate.slot1_reads = src.Slot1Reads(tmp_path, SimpleNamespace(), V4Store(cfg.db_path))
    with TestClient(candidate) as client:
        response = client.get(f"/api/v4/research/preopen-slot?date={STAMP}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["execution"]["execution_mode"] == "BACKFILL" and not payload["natural_verified"]
    assert payload["counts"]["us_market"]["eligible"] == 0 and payload["status"] == "CANNOT_CONFIRM"


def test_isolated_backfill_keeps_natural_receipt_and_newer_stage_slot(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path / "home", api_port=18874)
    cfg.ensure_dirs()
    monkeypatch.setenv("V4_CORE_HOME", str(cfg.base_dir))
    digest = write(tmp_path, "content_projection/formal_admission_manifest.json", {
        "track": "r21_isolated_readonly_18874", "candidate_commit_sha": PROOF["candidate_commit_sha"],
    })
    store = V4Store(cfg.db_path)
    slot = "slot_3_intraday_stage"
    store.record_slot_execution(DAY, slot, "09:35", "09:35", "PARTIAL", "first", {"stage_id": "STAGE_0930_0935"})
    original = store.record_slot_execution(DAY, slot, "10:30", "10:30", "CANNOT_CONFIRM", "natural",
                                           {"stage_id": "STAGE_0945_1030", "execution_mode": "NATURAL"})
    original_slot = next(x for x in store.get_slot_executions(DAY) if x["slot_id"] == slot)
    assert original_slot["schedule_time"] == "09:35"  # Legacy UPSERT kept the first clock.

    def publish(cfg_dir, _owner, start, stage, observed, **kw):
        return {"status": "PARTIAL", "stage_id": stage, "owner_receipt": {}}

    monkeypatch.setattr(dispatch, "materialize_stage_window", publish)
    for clock in ("09:25", "09:35"):
        result = cli.run_early_backfill(cfg, DAY, clock, observed=at(10, 1), stage_root=tmp_path,
                                        owner_root=None, expected_commit=PROOF["candidate_commit_sha"],
                                        expected_release=digest)
        assert result["workload"]["detail"]["execution_mode"] == "BACKFILL"
        assert result["workload"]["detail"]["candidate_commit_sha"] == PROOF["candidate_commit_sha"]
        if clock != "09:25":
            assert result["workload"]["slot_writeback"] == "PRESERVED_NEWER_STAGE"
    slots = {x["slot_id"]: x for x in store.get_slot_executions(DAY)}
    assert slots[slot] == original_slot
    assert slots["slot_2_preopen_pool_freeze"]["detail"]["execution_mode"] == "BACKFILL"

    # Protect the terminal natural record even when a previous buggy write already displaced its SQLite projection.
    natural = cfg.logs_dir / "daily_windows" / f"{DAY}_1030.jsonl"
    marker = (json.dumps({"execution_mode": "NATURAL", "trade_date": DAY, "slot_id": slot, "window": "10:30",
                          "schedule_status": "CANNOT_CONFIRM", "workload": original}) + "\n").encode()
    write(natural.parent, natural.name, marker)
    store.record_slot_execution(DAY, slot, "09:35", "09:35", "PARTIAL", "displaced",
                                {"execution_mode": "BACKFILL", "stage_id": "STAGE_0930_0935"})
    assert cli.run_early_backfill(cfg, DAY, "09:40", observed=at(11, 0), stage_root=tmp_path,
                                  owner_root=None, expected_commit=PROOF["candidate_commit_sha"],
                                  expected_release=digest)["workload"]["slot_writeback"] == "PRESERVED_NEWER_STAGE"
    assert next(x for x in store.get_slot_executions(DAY) if x["slot_id"] == slot)["run_id"] == "displaced"
    assert natural.read_bytes() == marker
