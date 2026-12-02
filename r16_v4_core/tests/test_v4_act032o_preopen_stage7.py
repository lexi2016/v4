from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import REAL_CAPTURE
from v4_core.runner.native_d1 import PREPARED_MODE, STAGE7_POOL
from v4_core.runner.preopen_board_gate import read_gate, run_gate
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner

SOURCE = "2026-12-02"
TARGET = "2026-12-03"
ROLE = "stage/STAGE_1445_1500"
A_POOL = "a_share_main_pool"
SHA = "b" * 64
MODE = "NATURAL"


def test_preopen_receipt_persists_and_exposes_stage_only_gap(capture_home):
    cfg = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    assert read_gate(cfg.logs_dir, SOURCE)["status"] == "NOT_RUN"
    detail = {
        "source_date": "2026-12-01", "observation_date": SOURCE, "status": "PASS_WITH_STAGE7_GAP",
        "checks": {"d35c": {"status": "PASS"}, "perfect_group": {"status": "PASS"},
                   "stage7": {"status": "GAP_ONLY", "other_effective_pools": 2}},
    }
    record = run_gate(cfg.logs_dir, SOURCE, {}, release_seal=SHA, commit="abc",
                      execute=lambda *_: detail, origin="CONTROLLED_REPLAY")
    assert read_gate(cfg.logs_dir, SOURCE, origin="CONTROLLED_REPLAY") == record
    assert read_gate(cfg.logs_dir, SOURCE)["status"] == "NOT_RUN"
    assert read_gate(cfg.logs_dir, TARGET)["status"] == "NOT_RUN"
    stale = read_gate(cfg.logs_dir, SOURCE, release_seal="a" * 64, commit="abc", origin="CONTROLLED_REPLAY")
    assert (stale["status"], stale["reason"]) == ("NOT_RUN", "PREOPEN_GATE_RECEIPT_RELEASE_CHANGED")
    client = TestClient(create_app(cfg))
    assert client.get("/api/v4/tasks/status", params={"date": SOURCE}).json()["preopen_board_gate"]["status"] == "NOT_RUN"


def test_preopen_timeout_persists_explicit_block(capture_home):
    def timeout(*args):
        raise subprocess.TimeoutExpired("sandboxed browser", 35)

    cfg = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    run_gate(cfg.logs_dir, SOURCE, {}, release_seal=SHA, commit="abc", execute=timeout)
    receipt = read_gate(cfg.logs_dir, SOURCE, origin="CONTROLLED_LEGACY")
    assert receipt["status"] == "BLOCKED"
    assert receipt["reason"] == "PREOPEN_GATE_TIMEOUTEXPIRED"


def _admit_stage(owner, case):
    source_dir = owner.inputs / SOURCE
    source_dir.mkdir(parents=True)
    ready = case != "snapshot"
    window_count = 14 if case == "short_window" else 15
    raw_scope = Path("runs/20261202/A_SHARE_1MIN_STAGE_1445_1500/fixture-minutes")
    raw_dir = source_dir / "raw" / raw_scope
    raw = (
        "trade_date,code,name,bar_time,update_time,window_start,window_end,temporal_cutoff_safe,source_bar_count,last_price\n"
        f"20261202,SH.600001,分钟样本,14:59:00,{SOURCE}T14:59:00+08:00,14:45:00,14:59:00,true,{window_count},11.50\n"
    ).encode()
    art_sha = sha256(raw).hexdigest()
    manifest = {
        "trade_date": SOURCE, "market": "A_SHARE", "role": "A_SHARE_1MIN_STAGE_1445_1500",
        "stage_id": "STAGE_1445_1500", "run_id": "fixture-minutes", "artifact_sha256": art_sha,
        "row_count": 1, "status": "READY", "temporal_cutoff_safe": True, **SAFE,
    }
    manifest_raw = json_bytes(manifest)
    manifest_sha = sha256(manifest_raw).hexdigest()
    if case not in {"missing_raw", "snapshot"}:
        raw_dir.mkdir(parents=True)
        (raw_dir / "artifact.csv").write_bytes(raw)
        (raw_dir / "manifest.json").write_bytes(manifest_raw)
        canonical = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        (raw_dir / "receipt.json").write_bytes(json_bytes({
            **manifest, "manifest_sha256": sha256(canonical).hexdigest(), "requested_rows": 1,
            "window": "14:45-15:00", "cutoff_at": "15:00:00",
        }))
    if case == "forged_manifest":
        manifest_sha = "c" * 64
    record = {
        "role": ROLE, "trade_date": SOURCE, "capture_mode": REAL_CAPTURE,
        "source_timestamp": SOURCE + "T14:59:00+08:00", "observed_at": SOURCE + "T15:00:55+08:00",
        "upstream_evidence": {"A": {"artifact_ref": {"sha256": art_sha, "path": str(raw_scope / "artifact.csv")},
                                      "manifest_ref": {"sha256": manifest_sha, "path": str(raw_scope / "manifest.json")},
                                      "eligible": 1, "requested": 1}} if ready else {"acquisition_mode": "FUTU_SNAPSHOT"},
        "markets": {"A": {"status": "READY" if ready else "PARTIAL", "cutoff_at": SOURCE + "T15:00:00+08:00",
                          "candidate_rows": [{"symbol": "600001.SH", "name": "分钟样本", "market": "A",
                                              "trade_date": SOURCE, "last_price": 11.5,
                                              "available_at": SOURCE + "T14:59:00+08:00",
                                              "raw_artifact_sha256": art_sha, "raw_manifest_sha256": manifest_sha,
                                              **({"volume": 99_000} if case == "forged_volume" else {}),
                                              **({"source_bar_count": window_count, "stage_window_complete": ready}
                                                 if case != "omitted_coverage" else {})}], "gaps": [], **SAFE}},
        **SAFE,
    }
    raw = json_bytes(record)
    digest = sha256(raw).hexdigest()
    (source_dir / "exact.json").write_bytes(raw)
    (source_dir / "manifest.json").write_bytes(json_bytes({
        "schema": "v4.native_workflow_inputs.v1", "trade_date": SOURCE,
        "sources": {ROLE: {"path": "exact.json", "sha256": digest}}, **SAFE,
    }))
    return digest


@pytest.mark.parametrize(("case", "reason"), (
    ("complete", None),
    ("snapshot", "D1_STAGE7_EXACT_A_MINUTE_SOURCE_UNAVAILABLE"),
    ("missing_raw", "STAGE_RAW_SOURCE_UNBOUND_OR_AMBIGUOUS"),
    ("forged_manifest", "D1_STAGE7_RAW_REFERENCE_MISMATCH"),
    ("forged_volume", "D1_STAGE7_RAW_NUMERIC_MISMATCH"),
    ("short_window", "D1_STAGE7_RAW_MINUTE_COVERAGE_UNVERIFIED"),
    ("omitted_coverage", "D1_STAGE7_RAW_MINUTE_COVERAGE_UNVERIFIED"),
))
def test_natural_stage7_carries_exact_minutes_without_touching_target_base(capture_home, monkeypatch, case, reason):
    cfg = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    calendar = Path(__file__).resolve().parents[2] / "contracts" / "market_calendar_2026.json"
    monkeypatch.setenv("V4_NATIVE_STAGE7_CALENDAR", str(calendar))
    monkeypatch.setenv("V4_NATIVE_STAGE7_CALENDAR_SHA256", sha256(calendar.read_bytes()).hexdigest())
    owner = WorkflowOwner(cfg)
    digest = _admit_stage(owner, case)
    asof = datetime.fromisoformat(SOURCE + "T15:01:00+08:00")
    scheduled = datetime.fromisoformat(SOURCE + "T15:00:00+08:00")
    before = owner.publications.publish(TARGET, "pool", "d1", {
        "target_date": TARGET, "prepared_evidence_asof": asof.isoformat(),
        "pools": {A_POOL: {"market": "A", "rows": [{"symbol": "600000.SH", "name": "主池样本"}]}},
        "cannot_confirm": [f"{STAGE7_POOL}:D1_STAGE7_PRIOR_SESSION_SOURCE_UNAVAILABLE"],
        "rejected_pools": {STAGE7_POOL: "D1_STAGE7_PRIOR_SESSION_SOURCE_UNAVAILABLE"}, **SAFE,
    }, input_sha256=SHA, observed_at=asof.isoformat(), mode=PREPARED_MODE, run_id="base")
    kwargs = dict(asof=asof, mode=MODE, scheduled_for=scheduled, run_id="native_stage", roles=frozenset({ROLE}))
    result = owner.run_date(SOURCE, **kwargs)
    assert result["publications"][0]["slot"] == "STAGE_1445_1500", result
    assert owner.publications.read(TARGET, "pool", "d1") == before
    carry = owner.publications.read(TARGET, "pool", "d1_stage7")
    if reason is None:
        assert carry["execution_mode"] == PREPARED_MODE
        payload = carry["payload"]
        assert payload["stage_publication_id"] == result["publications"][0]["publication_id"]
        assert (payload["signal_date"], payload["target_date"], payload["stage7_source_sha256"]) == (SOURCE, TARGET, digest)
        lane = payload["pool"]
        assert lane["source_binding"]["raw_run_id"] == "fixture-minutes"
        assert len(lane["source_binding"]["raw_receipt_sha256"]) == 64
        assert [row["symbol"] for row in lane["rows"]] == ["600001.SH"]
        assert lane["rows"][0]["stage_selection_eligible"] is False
        assert owner.run_date(SOURCE, **kwargs)["publications"][1]["publication_id"] == carry["publication_id"]
    else:
        assert carry is None
        assert result["cannot_confirm"]["pool/d1-stage7-next"].endswith(reason)
    client = TestClient(create_app(cfg))
    view = client.get("/api/v4/preselection-pools", params={"date": TARGET}).json()
    assert view["input_fingerprint"] == before["publication_id"]
    assert any(pool["pool_id"] == A_POOL for pool in view["pools"])
    assert any(pool["pool_id"] == STAGE7_POOL for pool in view["pools"]) is (reason is None)
