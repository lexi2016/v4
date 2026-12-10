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


@pytest.mark.parametrize("hk", ["failed", "disabled", "ready"])
def test_native_shared_a_records_real_providers_and_keeps_valid_a(hk, monkeypatch, tmp_path):
    from contextlib import nullcontext
    import json
    from types import SimpleNamespace
    from v4_core import publications
    from v4_core.runner import native_capture

    root = tmp_path
    cfg = SimpleNamespace(data_dir=root, logs_dir=root, base_dir=root, min_free_gib=0)
    events = []
    a_row = {"symbol": "000001.SZ", "name": "平安银行"}
    hk_rows = [{"symbol": f"{i:05d}.HK", "target_date": DAY} for i in range(1, 101)]
    pool = {"publication_id": "d1", "observed_at": at("08:10:00").isoformat(), "payload": {"pools": {
        "native_pool": {"market": "A", "rows": [a_row]},
        "hk_connect_pool": {"market": "HK", "rows": hk_rows, "status": "READY",
                            "source_binding": {"role": "HK_CONNECT_D1_TOP100_0_2"}},
    }}}

    class Publications:
        manifests = SimpleNamespace(active=lambda: SimpleNamespace(publication_id="composite"))

        def __init__(self, *_):
            pass

        def read_pinned(self, _, day, domain, slot):
            assert day == DAY and domain == "pool"
            return pool if slot == "d1" else None

        def read(self, day, domain, slot):
            return self.read_pinned(None, day, domain, slot)

    def hk_child(_, request, budget):
        events.append("HK")
        assert set(request["candidates"]) == {"HK"} and budget > 0
        if hk == "failed":
            raise native_capture._SnapshotWorkerFailed("FUTU_STAGE_WORKER_CHILD_FAILED", pid=9823, status=6)
        return ({"HK": {"candidate_rows": [
            {"symbol": "00001.HK", "market": "HK", "available_at": at("09:35:00").isoformat()}
        ]}}, {}, [{"market": "HK"}]), {"mode": "SEALED_SUBPROCESS", "pid": 9823, "returncode": 0, "reaped": True}

    def shared_a(d1):
        events.append("A")
        original = build_stage_packet(*packet(aggregate=False, partial=True), day=DAY, stage=STAGE,
            owner_manifest_sha=PIN, now=at("09:35:05"))
        return stage_group_for_d1(original, day=DAY, stage=STAGE, owner_manifest_sha=PIN,
                                  now=at("09:35:06"), d1=d1)

    monkeypatch.setattr(publications, "NativePublications", Publications)
    monkeypatch.setattr(native_capture, "require_capture_config", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(native_capture, "assert_disk_space", lambda *_args: None)
    monkeypatch.setattr(native_capture, "writer_lease", lambda *_args: nullcontext())
    monkeypatch.setattr(native_capture, "publish_bytes", lambda path, content: (
        path.parent.mkdir(parents=True, exist_ok=True), path.write_bytes(content)))
    monkeypatch.setattr(native_capture, "_sealed_stage_pull", hk_child)
    scope = frozenset() if hk == "disabled" else frozenset({"HK"})
    got = native_capture.prepare_futu_stage_snapshot(cfg, at("09:35:00"), "stage/" + STAGE,
        clock=lambda: at("09:35:06"), market_scope=scope, shared_a_reader=shared_a)
    assert got["status"] == "STAGED", got.get("reason")
    assert events == (["A"] if hk == "disabled" else ["HK", "A"])
    if hk == "failed":
        assert got["sdk_process"]["reaped"] is True
        assert got["sdk_process"]["returncode"] == 6
    elif hk == "disabled":
        assert got["sdk_process"] == {"mode": "NOT_INVOKED"}
        assert got["collector_invoked"] is False
    assert got["history_requests"] == 0
    assert got["market_counts"]["A"]["same_window_verified"] == 1
    expected_providers = {"A": "STAGECENTER_PYTDX_HQ"}
    if hk == "ready":
        expected_providers["HK"] = "FUTU_OPENAPI_GET_MARKET_SNAPSHOT"
    expected_mode = "MIXED_STAGECENTER_PYTDX_AND_FUTU_SNAPSHOT" if hk == "ready" else "STAGECENTER_PYTDX_HQ"
    assert got["acquisition_mode"] == expected_mode
    assert got["market_acquisition_sources"] == expected_providers
    staged = root / "native_inputs" / DAY / "staged"
    receipt = json.loads((staged / f"{got['stage_manifest_sha256']}.json").read_text())
    assert receipt["capture_owner"] == "v4_core.native_stage_owner_intake"
    member = json.loads((staged / receipt["sources"]["stage/" + STAGE]["path"]).read_text())
    assert member["upstream_evidence"]["acquisition_mode"] == expected_mode
    assert member["upstream_evidence"]["market_acquisition_sources"] == expected_providers
