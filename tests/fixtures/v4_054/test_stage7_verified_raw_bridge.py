import csv
import json
from pathlib import Path

import pytest

from ops import stage7_shared_store_bridge as bridge
from stage_center.raw_store import publish_raw_artifact


DAY = "20261210"
STAGE = "STAGE_1445_1500"


def _raw_stage(tmp_path, *, complete=False):
    row = {
        "batch_index": 1, "code": "SZ.000001", "name": "Synthetic",
        "update_time": "2026-12-10 14:59:00", "last_price": 10,
        "open_price": 10, "high_price": 11, "low_price": 9,
        "prev_close_price": "", "turnover": 125, "volume": 12,
        "bid_price": "", "ask_price": "", "bid_vol": "", "ask_vol": "",
        "window_start": "2026-12-10 14:46:00", "window_end": "2026-12-10 14:59:00",
        "bar_count": 14, "temporal_cutoff_safe": True,
    }
    if complete:
        row.update(window_end="2026-12-10 15:00:00", update_time="2026-12-10 15:00:00", bar_count=15)
    raw_root = tmp_path / "raw"
    raw_run = publish_raw_artifact(
        raw_root, trade_date=DAY, stage_id=STAGE, market="A_SHARE", source_id="pytdx_hq",
        source_status="READY" if complete else "PARTIAL_WITH_ROWS", rows=(row,),
        requested_rows=1 if complete else 2, missing_symbols=() if complete else ("SZ.000002",),
        cannot_confirm=() if complete else ("ONE_MINUTE_SERIES_MISSING",),
        window="14:45-15:00", cutoff_at="15:00:00",
    )
    return raw_root, raw_run, row


@pytest.fixture
def raw_stage(tmp_path):
    return _raw_stage(tmp_path)


def _publish(tmp_path, raw_stage):
    raw_root, raw_run, projected_row = raw_stage
    upstream_dir = Path(__file__).resolve().parents[3] / "upstreams" / "v3_shared_data"
    producer = getattr(bridge, "publish_stage7_from_raw_run", None)
    if producer is None:
        # Reproduce the previous StageCenter call with its 19-field projection.
        return bridge.publish_stage7_shared_store(tmp_path / "shared", DAY, (projected_row,),
            upstream_manifest_sha256=raw_run["manifest_sha256"], source_status="PARTIAL_WITH_ROWS",
            shared_package_root=upstream_dir)
    return producer(tmp_path / "shared", raw_root, DAY, raw_run, shared_package_root=upstream_dir)


def test_bridge_keeps_partial_coverage_at_the_original_raw_owner(tmp_path, raw_stage):
    result = _publish(tmp_path, raw_stage)
    assert result["status"] == "CANNOT_CONFIRM"
    assert result["reason"] == "STAGE7_UPSTREAM_COVERAGE_PARTIAL"
    assert result["raw_status"] == "PARTIAL_WITH_ROWS"
    assert result["raw_requested_rows"] == 2 and result["row_count"] == 1
    assert result["raw_artifact_sha256"] == raw_stage[1]["artifact_sha256"]
    assert not (tmp_path / "shared").exists()


def test_complete_verified_raw_stage_keeps_the_shared_ready_path(tmp_path):
    complete = _raw_stage(tmp_path, complete=True)
    result = _publish(tmp_path, complete)
    assert result["status"] == result["raw_status"] == "READY"
    assert result["raw_requested_rows"] == result["row_count"] == 1
    manifest = json.loads(Path(result["manifest_path"]).read_text())
    assert manifest["provenance"]["upstream_manifest_sha256"] == complete[1]["manifest_sha256"]
    with Path(result["artifact_path"]).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(row["trade_date"], row["bar_time"], row["window_end"]) for row in rows] == [
        (DAY, "15:00:00", "2026-12-10 15:00:00")
    ]
    replay = _publish(tmp_path, complete)
    assert replay["idempotent"] is True
    assert replay["run_id"] == result["run_id"]


def test_bridge_rejects_a_mismatched_original_receipt_before_publishing(tmp_path, raw_stage):
    raw_root, raw_run, projected_row = raw_stage
    with pytest.raises(ValueError, match="STAGE7_RAW_RUN_IDENTITY_MISMATCH"):
        _publish(tmp_path, (raw_root, {**raw_run, "manifest_sha256": "0" * 64}, projected_row))
    assert not (tmp_path / "shared/latest.json").exists()


def test_bridge_rejects_artifact_bytes_changed_after_raw_publication(tmp_path, raw_stage):
    raw_root, raw_run, _ = raw_stage
    artifact = raw_root / raw_run["artifact_relative"]
    artifact.write_bytes(artifact.read_bytes().replace(b"20261210", b"20261209"))
    with pytest.raises(ValueError, match="artifact sha mismatch"):
        _publish(tmp_path, raw_stage)
    assert not (tmp_path / "shared/latest.json").exists()
