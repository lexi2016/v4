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
