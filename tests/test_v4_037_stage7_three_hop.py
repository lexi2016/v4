"""Tests for V4-037 Track 2: Stage7 Hop 2 (shared store publish) and Hop 3 (preselection export)."""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from pathlib import Path

WT_ROOT = Path(__file__).resolve().parents[1]
if str(WT_ROOT) not in sys.path:
    sys.path.insert(0, str(WT_ROOT))

from ops import stage7_shared_store_bridge as bridge


def test_stage7_hop2_publish_and_fail_closed(tmp_path):
    store_root = tmp_path / "shared_store"
    rows = [
        {
            "symbol": "300750.SZ",
            "trade_date": "20261208",
            "bar_time": "15:00:00",
            "window_end": "15:00:00",
            "temporal_cutoff_safe": True,
            "close": 265.4,
            "volume": 120000,
            "amount": 31848000.0,
        }
    ]
    pub = bridge.publish_stage7_shared_store(
        store_root,
        "20261208",
        rows,
        upstream_manifest_sha256="a" * 64,
        cutoff_at="15:00:00",
        source_status="PARTIAL_WITH_ROWS",
        shared_package_root=WT_ROOT / "upstreams" / "v3_shared_data",
    )
    assert pub["status"] == "READY"
    assert pub["role"] == "A_SHARE_1MIN_STAGE_1445_1500"
    assert pub["row_count"] == 1
    assert Path(pub["artifact_path"]).is_file()
    assert Path(pub["manifest_path"]).is_file()
    assert Path(pub["receipt_path"]).is_file()
    receipt = json.loads(Path(pub["receipt_path"]).read_bytes())
    assert receipt["status"] == "READY" and receipt["orders_sent"] is False and receipt["production_allowed"] is False
    latest = json.loads(Path(pub["latest_path"]).read_bytes())
    assert f"20261208/{pub['role']}" in latest["entries"]

    # Fail closed on post-cutoff timestamp
    bad_rows = [{**rows[0], "bar_time": "15:01:00"}]
    try:
        bridge.publish_stage7_shared_store(
            store_root,
            "20261208",
            bad_rows,
            shared_package_root=WT_ROOT / "upstreams" / "v3_shared_data",
        )
        raise AssertionError("Expected ValueError for post-cutoff bar_time")
    except ValueError as exc:
        assert "STAGE7" in str(exc)


def test_stage7_hop3_export_verified_and_fail_closed(tmp_path):
    stage7_store = tmp_path / "stage7_store"
    preselection_root = tmp_path / "preselection_inputs"
    target = "20261209"
    run_rel = Path("runs") / target / "D1_STAGE7_REPLAY_POOL_V1" / "run-001"
    run_dir = stage7_store / run_rel
    run_dir.mkdir(parents=True)

    artifact_bytes = json.dumps(
        {
            "target_date": target,
            "signal_date": "20261208",
            "status": "READY",
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
            "rows": [
                {
                    "rank": 1,
                    "code": "300750.SZ",
                    "symbol": "300750.SZ",
                    "name": "宁德时代",
                    "signal_date": "20261208",
                    "bar_time": "15:00:00",
                    "window_end": "15:00:00",
                    "last_price": 265.4,
                    "volume": 120000,
                }
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    manifest_bytes = json.dumps({"schema_version": "test.manifest.v1", "trade_date": target}).encode("utf-8")
    receipt_bytes = json.dumps({"schema_version": "test.receipt.v1", "trade_date": target, "status": "READY"}).encode("utf-8")
    (run_dir / "artifact.json").write_bytes(artifact_bytes)
    (run_dir / "manifest.json").write_bytes(manifest_bytes)
    (run_dir / "receipt.json").write_bytes(receipt_bytes)

    cur_dir = stage7_store / "current" / target / "D1_STAGE7_REPLAY_POOL_V1"
    cur_dir.mkdir(parents=True)
    current_payload = {
        "schema_version": "review_core.pool_store.current.v1",
        "role": "D1_STAGE7_REPLAY_POOL_V1",
        "trade_date": target,
        "status": "READY",
        "row_count": 1,
        "run_id": "run-001",
        "artifact_relative": str(run_rel / "artifact.json"),
        "artifact_sha256": hashlib.sha256(artifact_bytes).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    (cur_dir / "current.json").write_text(json.dumps(current_payload), encoding="utf-8")

    out = bridge.export_stage7_preselection_input(stage7_store, preselection_root, target)
    assert out["status"] == "READY"
    assert out["row_count"] == 1
    csv_path = preselection_root / target / "stage7.csv"
    man_path = preselection_root / target / "stage7.manifest.json"
    assert csv_path.is_file() and man_path.is_file()
    man = json.loads(man_path.read_bytes())
    assert man["schema_version"] == "v4.preselection_stage7_input_manifest.v1"
    assert man["source_role"] == "real_d1_stage7_tail_replay"
    assert man["csv_sha256"] == hashlib.sha256(csv_path.read_bytes()).hexdigest()
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1 and rows[0]["symbol"] == "300750.SZ"

    # Negative: tampered artifact SHA must fail closed
    (run_dir / "artifact.json").write_bytes(b"{}")
    fail_out = bridge.export_stage7_preselection_input(stage7_store, preselection_root, target)
    assert fail_out["status"] == "CANNOT_CONFIRM"
    assert "SHA_MISMATCH" in fail_out["reason"]


def test_stage7_coexistence_fupan_only_and_csv_sha256_verification(tmp_path):
    from domains.d1_review_lane_producer import ensure_preopen_lane_artifacts
    from domains.preselection_materializer import build_stage7_review_pool

    target, signal = "20261209", "20261208"
    out_dir = tmp_path / "preselection_inputs"
    target_dir = out_dir / target
    target_dir.mkdir(parents=True)
    csv_path = target_dir / "stage7.csv"
    man_path = target_dir / "stage7.manifest.json"
    csv_bytes = (
        "rank,market,code,symbol,name,signal_date,target_date,bar_time,window_end,last_price,volume,source_merge_role\n"
        f"1,A,300750.SZ,300750.SZ,宁德时代,{signal},{target},15:00:00,15:00:00,265.4,120000,SOURCE_ONLY\n"
    ).encode("utf-8")
    csv_path.write_bytes(csv_bytes)
    csv_sha = hashlib.sha256(csv_bytes).hexdigest()
    stage7_man = {
        "schema_version": "v4.preselection_stage7_input_manifest.v1",
        "status": "STAGE7_TAIL_POOL_READY",
        "target_date": target,
        "signal_date": signal,
        "source_role": "real_d1_stage7_tail_replay",
        "row_count": 1,
        "csv_sha256": csv_sha,
        "upstream_manifest": {
            "trade_date": signal,
            "stage_id": "STAGE_1445_1500",
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        },
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    man_path.write_text(json.dumps(stage7_man), encoding="utf-8")

    # 1. Consumer verifies csv_sha256 positively, then fails closed when CSV tampers
    pool_art = build_stage7_review_pool(csv_path, man_path, trade_date=target, signal_date=signal)
    assert pool_art["source_role"] == "VERIFIED_D1_STAGE7_REPLAY"
    csv_path.write_bytes(csv_bytes.replace(b"265.4", b"999.9"))
    try:
        build_stage7_review_pool(csv_path, man_path, trade_date=target, signal_date=signal)
        raise AssertionError("Expected ValueError on tampered stage7.csv csv_sha256")
    except ValueError as exc:
        assert "csv_sha256" in str(exc)

    # 2. fupan_only coexistence accepts v4.preselection_stage7_input_manifest.v1 without conflict
    src_dir = tmp_path / "fupan_src"
    src_dir.mkdir(parents=True)
    for fn in ("anchor_role.csv", "theme_stocks.csv", "prior_plan.csv", "intraday_handoff.csv"):
        (src_dir / fn).write_text("symbol,name\n", encoding="utf-8")
    res_coexist = ensure_preopen_lane_artifacts(target, signal_date=signal, source_dir=src_dir, output_dir=target_dir, fupan_only=True)
    assert res_coexist["status"] != "FUPAN_ONLY_STAGE7_OUTPUT_CONFLICT"

    # 3. Non-preselection stage7 manifest schema must still trigger FUPAN_ONLY_STAGE7_OUTPUT_CONFLICT
    bad_man = dict(stage7_man, schema_version="legacy.stage7.v0")
    man_path.write_text(json.dumps(bad_man), encoding="utf-8")
    res_conflict = ensure_preopen_lane_artifacts(target, signal_date=signal, source_dir=src_dir, output_dir=target_dir, fupan_only=True)
    assert res_conflict["status"] == "FUPAN_ONLY_STAGE7_OUTPUT_CONFLICT"
