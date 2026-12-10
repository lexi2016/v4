import csv
from datetime import datetime
from hashlib import sha256
import io

import pytest

from v4_core.runner.stage_a_shared_handoff import build_stage_packet, stage_group_for_d1

DAY, STAGE = "2026-12-10", "STAGE_0930_0935"
PIN = "a" * 64
SAFE = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def at(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}+08:00")


def packet(*, aggregate=True, partial=False, applied="09:35:04", last="09:35:00", row_pit="True"):
    fields = ["trade_date", "code", "last_price", "open_price", "high_price", "low_price", "turnover",
              "volume", "update_time", "window_start", "window_end", "bar_count", "temporal_cutoff_safe"]
    rows = [["20261210", code, "10", "9.7", "10", "9.4", "1000", "500", f"{DAY} {last}",
             f"{DAY} 09:31:00", f"{DAY} {last}", "4" if last == "09:34:00" else "5", row_pit] for code in ("SZ.000001", "SH.600000")]
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(fields); writer.writerows(rows)
    artifact = stream.getvalue().encode()
    digest = sha256(artifact).hexdigest()
    raw = {**SAFE, "trade_date": "20261210", "stage_id": STAGE, "market": "A_SHARE",
           "run_id": "raw-owner-run", "role": "A_SHARE_1MIN_STAGE_0930_0935", "owner": "stage_center",
           "source_id": "pytdx_hq", "status": "PARTIAL_WITH_ROWS" if partial else "READY",
           "requested_rows": 3 if partial else 2, "row_count": 2,
           "cutoff_at": "09:35:05", "temporal_cutoff_safe": aggregate, "artifact_sha256": digest,
           "manifest_sha256": "c"*64}
    dispatch = {**SAFE, "RESEARCH_ONLY": True, "schema_version": "stage_center.runner.receipt.v1",
                "trade_date": "20261210", "stage_id": STAGE, "dispatch_mode": "NATURAL",
                "runner": "stage_center", "recorded_at": at(applied).isoformat(), "write_performed": True,
                "bundle_id": "original-bundle",
                "selection_artifacts": {"A_SHARE": {"raw_artifact_sha256": digest}},
                "end_to_end_deadline": {"deadline_met": not partial, "natural_verified": not partial,
                    "events": [{"phase": "SCHEDULER_WAKE", "trade_date": "20261210",
                                "evaluated_at_is_synthetic": False, "wall_time_utc": at("09:35:01").isoformat()},
                               {"phase": "RAW_PUBLISH_COMPLETED", "market": "A_SHARE",
                                "wall_time_utc": at("09:35:03").isoformat()}],
                    "final_receipt": {"receipt_durable": True}}}
    bundle = {**SAFE, "owner": "stage_center", "trade_date": "20261210", "stage_id": STAGE,
              "bundle_id": "original-bundle", "markets": {"A_SHARE": {"receipt_sha256": "f"*64,
                  "artifact_sha256": digest, "run_id": raw["run_id"], "manifest_sha256": "c"*64}}}
    return dispatch, raw, "b"*64, "f"*64, artifact, bundle, "9"*64


def test_exact_pytdx_rows_bind_but_cannot_expand_native_d1_roles():
    scoped = build_stage_packet(*packet(), day=DAY, stage=STAGE, owner_manifest_sha=PIN, now=at("09:35:05"))
    group, proof = stage_group_for_d1(scoped, day=DAY, stage=STAGE, owner_manifest_sha=PIN,
        now=at("09:35:06"), d1={"000001.SZ": {"symbol": "000001.SZ", "name": "平安银行", "pool_score": 7}})
    assert group["status"] == "READY"
    assert [row["symbol"] for row in group["candidate_rows"]] == ["000001.SZ"]
    assert group["candidate_rows"][0]["quote_source"] == "STAGECENTER_PYTDX_HQ"
    assert group["candidate_rows"][0]["stage_window_complete"] is True
    assert "pct_chg" not in group["candidate_rows"][0]
    assert proof["raw_artifact_sha256"] == packet()[1]["artifact_sha256"]


@pytest.mark.parametrize(("options", "match"), [
    ({"aggregate": False}, "RAW_PIT_UNVERIFIED"),
    ({"row_pit": "False"}, "ROW_PIT_UNVERIFIED"),
    ({"last": "09:35:01"}, "ROW_PIT_UNVERIFIED"),
    ({"applied": "09:37:00"}, "TIMING_INVALID"),
])
def test_rejects_false_assertions_and_late_stage_owner(options, match):
    with pytest.raises(ValueError, match=match):
        build_stage_packet(*packet(**options), day=DAY, stage=STAGE, owner_manifest_sha=PIN, now=at("09:35:06"))


def test_auction_quote_is_not_a_minute_or_trade_handoff():
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        build_stage_packet(*packet(), day=DAY, stage="STAGE_0925", owner_manifest_sha=PIN, now=at("09:25:05"))


def test_partial_shared_stage_valid_right_open_rows_remain_partial():
    scoped = build_stage_packet(*packet(aggregate=False, partial=True, last="09:34:00"),
        day=DAY, stage=STAGE, owner_manifest_sha=PIN, now=at("09:35:05"))
    group, proof = stage_group_for_d1(scoped, day=DAY, stage=STAGE, owner_manifest_sha=PIN,
        now=at("09:35:06"), d1={"000001.SZ": {"symbol": "000001.SZ"}})
    assert group["status"] == "PARTIAL_WITH_ROWS"
    assert group["candidate_rows"][0]["available_at"] == at("09:34:00").isoformat()
    assert group["candidate_rows"][0]["stage_window_complete"] is False
    assert proof["shared_aggregate_pit"] is False
    assert proof["raw_available_at"] == at("09:35:03").isoformat()
