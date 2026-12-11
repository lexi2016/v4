from types import SimpleNamespace

import pytest

from domains.preselection_materializer import build_shared_hk_0_2_pool


def _reader(**hashes):
    verification = {
        "run_id": "exact-signed-hk-run",
        "artifact_sha256": "a" * 64,
        "artifact_relative": "runs/20261214/HK_CONNECT_D1_TOP100_0_2/exact-signed-hk-run/artifact.csv",
        "row_count": 100,
        "status": "READY",
        **hashes,
    }
    receipt = dict.fromkeys(("production_allowed", "buy_gate_updated", "orders_sent"), False)
    rows = [
        {"code_norm": f"{i:05d}", "name": f"HK fixture {i}", "rank": i, "score_prob_active": 1 - i / 200,
         "signal_date": "20261211", "target_date": "20261214", "d1_freshness_status": "PASS",
         "selected_strategy": "prob_active"}
        for i in range(1, 101)
    ]
    pool = SimpleNamespace(run=SimpleNamespace(verification=verification, receipt=receipt, manifest={}), rows=rows)
    return lambda *_args, **_kwargs: pool


def test_exact_hk_producer_binds_verified_source_hashes(tmp_path):
    expected = {"manifest_sha256": "b" * 64, "receipt_sha256": "c" * 64}
    artifact = build_shared_hk_0_2_pool(tmp_path, trade_date="20261214", signal_date="20261211",
                                       reader=_reader(**expected))
    assert len(artifact["rows"]) == 100
    assert artifact["source_manifest_sha256"] == expected["manifest_sha256"]
    assert artifact["source_receipt_sha256"] == expected["receipt_sha256"]
    assert artifact["source_sha256"] == artifact["source_artifact_sha256"] == "a" * 64


@pytest.mark.parametrize(
    "hashes", [{"manifest_sha256": "b" * 64}, {"receipt_sha256": "c" * 64},
               {"manifest_sha256": "g" * 64, "receipt_sha256": "c" * 64},
               {"manifest_sha256": "b" * 64, "receipt_sha256": None}],
)
def test_exact_hk_producer_refuses_missing_and_invalid_source_hashes(tmp_path, hashes):
    with pytest.raises(ValueError, match="^HK_0_2_SOURCE_MANIFEST_OR_RECEIPT_UNBOUND$"):
        build_shared_hk_0_2_pool(tmp_path, trade_date="20261214", signal_date="20261211", reader=_reader(**hashes))
