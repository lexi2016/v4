from __future__ import annotations

import hashlib
import json
import importlib.util
import os
from pathlib import Path

import pytest

target = Path(os.environ["V405_REVIEW_PIPELINE_UNDER_TEST"])
spec = importlib.util.spec_from_file_location("review_core.review_pipeline", target)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
LocalReviewPipelineError = module.LocalReviewPipelineError
_load_verified_preselection_pools = module._load_verified_preselection_pools

SAFETY = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _write_json(path: Path, payload: dict) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _build_preselection_dir(
    tmp_path: Path,
    *,
    stage7_expected_missing: bool = True,
    premarket_expected_missing: bool = False,
    tamper_stage7_sha: bool = False,
    tamper_stage7_status: str | None = None,
) -> tuple[Path, Path]:
    state_root = tmp_path / "v35" / "state"
    public_root = state_root / "workspace" / "v3_shared_data" / ".runtime" / "data"
    pool_root = state_root / "data" / "preselection_pools" / "20261209"

    v192_src = public_root / "runs" / "20261209" / "A_SHARE_V192_PREMARKET_POOL_V3" / "r1" / "artifact.csv"
    v192_src.parent.mkdir(parents=True, exist_ok=True)
    v192_src.write_text("ts_code\n000001.SZ\n", encoding="utf-8")
    v192_src_sha = hashlib.sha256(v192_src.read_bytes()).hexdigest()

    fupan_src = state_root / "data" / "preselection_inputs" / "20261209" / "fupan.csv"
    fupan_src.parent.mkdir(parents=True, exist_ok=True)
    fupan_src.write_text("ts_code\n000002.SZ\n", encoding="utf-8")
    fupan_src_sha = hashlib.sha256(fupan_src.read_bytes()).hexdigest()

    if premarket_expected_missing:
        pm_art = {
            "schema_version": "v3_5.preselection_pool.v1",
            "pool_id": "a_d1_premarket_pool",
            "trade_date": "20261209",
            "source_role": "EXPECTED_MISSING",
            "source_path": "",
            "source_sha256": EMPTY_SHA256,
            "producer_id": "graph_expected_missing_v1",
            "status": "CANNOT_CONFIRM",
            **SAFETY,
        }
    else:
        pm_art = {
            "schema_version": "v3_5.preselection_pool.v1",
            "pool_id": "a_d1_premarket_pool",
            "trade_date": "20261209",
            "signal_date": "20261208",
            "source_role": "SHARED_VERIFIED_V192",
            "source_path": "runs/20261209/A_SHARE_V192_PREMARKET_POOL_V3/r1/artifact.csv",
            "source_sha256": v192_src_sha,
            "status": "V192_CANDIDATE_READY",
            "source_row_count": 1,
            "rows": [{
                "pool_id": "a_d1_premarket_pool",
                "trade_date": "20261209",
                "signal_date": "20261208",
                "ts_code": "000001.SZ",
                **SAFETY,
            }],
            **SAFETY,
        }
    pm_sha = _write_json(pool_root / "a_d1_premarket_pool.json", pm_art)
    _write_json(
        pool_root / "receipts" / "a_d1_premarket_pool.json",
        {
            "schema_version": "v3_5.preselection_pool_receipt.v1",
            "pool_id": "a_d1_premarket_pool",
            "trade_date": "20261209",
            "artifact_path": "preselection_pools/20261209/a_d1_premarket_pool.json",
            "artifact_sha256": pm_sha,
            "source_role": pm_art["source_role"],
            "source_sha256": pm_art["source_sha256"],
            "source_row_count": len(pm_art.get("rows") or []) if not premarket_expected_missing else None,
            **SAFETY,
        },
    )

    fupan_art = {
        "schema_version": "v3_5.preselection_pool.v1",
        "pool_id": "a_d1_fupan_watchlist_pool",
        "trade_date": "20261209",
        "signal_date": "20261208",
        "source_role": "VERIFIED_D1_FUPAN_REVIEW",
        "source_path": str(fupan_src),
        "source_sha256": fupan_src_sha,
        "status": "FUPAN_WATCHLIST_POOL_READY_DATA_PARTIAL",
        "source_row_count": 1,
        "rows": [{
            "pool_id": "a_d1_fupan_watchlist_pool",
            "trade_date": "20261209",
            "signal_date": "20261208",
            "ts_code": "000002.SZ",
            **SAFETY,
        }],
        **SAFETY,
    }
    fp_sha = _write_json(pool_root / "a_d1_fupan_watchlist_pool.json", fupan_art)
    _write_json(
        pool_root / "receipts" / "a_d1_fupan_watchlist_pool.json",
        {
            "schema_version": "v3_5.preselection_pool_receipt.v1",
            "pool_id": "a_d1_fupan_watchlist_pool",
            "trade_date": "20261209",
            "artifact_path": "preselection_pools/20261209/a_d1_fupan_watchlist_pool.json",
            "artifact_sha256": fp_sha,
            "source_role": "VERIFIED_D1_FUPAN_REVIEW",
            "source_sha256": fupan_src_sha,
            "source_row_count": 1,
            **SAFETY,
        },
    )

    if stage7_expected_missing:
        s7_art = {
            "schema_version": "v3_5.preselection_pool.v1",
            "pool_id": "a_d1_stage7_fenshi_review_pool",
            "trade_date": "20261209",
            "source_role": "EXPECTED_MISSING",
            "source_path": "",
            "source_sha256": EMPTY_SHA256,
            "producer_id": "graph_expected_missing_v1",
            "cannot_confirm": ["A_D1_STAGE7_FENSHI_EVIDENCE_MISSING"],
            "status": tamper_stage7_status or "CANNOT_CONFIRM",
            "market": "A",
            "rows": [],
            **SAFETY,
        }
        s7_sha = _write_json(pool_root / "a_d1_stage7_fenshi_review_pool.json", s7_art)
        _write_json(
            pool_root / "receipts" / "a_d1_stage7_fenshi_review_pool.json",
            {
                "schema_version": "v3_5.preselection_pool_receipt.v1",
                "pool_id": "a_d1_stage7_fenshi_review_pool",
                "trade_date": "20261209",
                "artifact_path": "preselection_pools/20261209/a_d1_stage7_fenshi_review_pool.json",
                "artifact_sha256": ("0" * 64) if tamper_stage7_sha else s7_sha,
                "source_role": "EXPECTED_MISSING",
                "source_sha256": EMPTY_SHA256,
                **SAFETY,
            },
        )
    return pool_root, public_root


def test_load_verified_preselection_pools_allows_verified_expected_missing_stage7(tmp_path: Path) -> None:
    pool_root, public_root = _build_preselection_dir(tmp_path, stage7_expected_missing=True)
    loaded = _load_verified_preselection_pools(pool_root, "20261209", public_source_root=public_root)
    assert loaded["stage_rows"] == []
    assert len(loaded["prior_plan_lineage_rows"]) == 1
    assert len(loaded["review_rows"]) == 1
    s7_ev = {item["pool_id"]: item for item in loaded["evidence"]}["a_d1_stage7_fenshi_review_pool"]
    assert s7_ev["source_role"] == "EXPECTED_MISSING"
    assert s7_ev["status"] == "CANNOT_CONFIRM"
    assert s7_ev["row_count"] == 0


def test_load_verified_preselection_pools_still_rejects_expected_missing_premarket(tmp_path: Path) -> None:
    pool_root, public_root = _build_preselection_dir(tmp_path, premarket_expected_missing=True)
    with pytest.raises(LocalReviewPipelineError, match="POOL_SOURCE_ROLE_MISMATCH:a_d1_premarket_pool"):
        _load_verified_preselection_pools(pool_root, "20261209", public_source_root=public_root)


def test_load_verified_preselection_pools_rejects_tampered_stage7_sha_or_status(tmp_path: Path) -> None:
    pool_root1, public_root1 = _build_preselection_dir(tmp_path / "c1", tamper_stage7_sha=True)
    with pytest.raises(LocalReviewPipelineError, match="POOL_ARTIFACT_SHA_MISMATCH:a_d1_stage7_fenshi_review_pool"):
        _load_verified_preselection_pools(pool_root1, "20261209", public_source_root=public_root1)

    pool_root2, public_root2 = _build_preselection_dir(tmp_path / "c2", tamper_stage7_status="READY")
    with pytest.raises(LocalReviewPipelineError, match="POOL_STATUS_NOT_READY:a_d1_stage7_fenshi_review_pool"):
        _load_verified_preselection_pools(pool_root2, "20261209", public_source_root=public_root2)


@pytest.mark.parametrize("reasons", [["UNKNOWN_UNCOVERED_MISSING"], "A_D1_STAGE7_FENSHI_EVIDENCE_MISSING"])
def test_rejects_unknown_or_malformed_stage7_missing_causes(tmp_path: Path, reasons) -> None:
    root, public_root = _build_preselection_dir(tmp_path)
    pool_id = "a_d1_stage7_fenshi_review_pool"
    artifact_path = root / f"{pool_id}.json"
    receipt_path = root / "receipts" / f"{pool_id}.json"
    artifact = json.loads(artifact_path.read_bytes())
    receipt = json.loads(receipt_path.read_bytes())
    artifact["cannot_confirm"] = reasons
    receipt["artifact_sha256"] = _write_json(artifact_path, artifact)
    _write_json(receipt_path, receipt)
    with pytest.raises(LocalReviewPipelineError, match="POOL_EXPECTED_MISSING_REASON_INVALID"):
        _load_verified_preselection_pools(root, "20261209", public_source_root=public_root)


def test_stage7_reason_survives_evidence_readback(tmp_path: Path) -> None:
    root, public_root = _build_preselection_dir(tmp_path)
    loaded = _load_verified_preselection_pools(root, "20261209", public_source_root=public_root)
    assert next(row for row in loaded["evidence"] if row["source_role"] == "EXPECTED_MISSING")[
        "cannot_confirm"
    ] == ["A_D1_STAGE7_FENSHI_EVIDENCE_MISSING"]


@pytest.mark.parametrize(("location", "field", "value"), [
    ("artifact", "row_count", 1),
    ("artifact", "rows", None),
    ("artifact", "market", "HK"),
    ("receipt", "market", "HK"),
    ("receipt", "status", "READY"),
    ("receipt", "source_path", "unexpected-source.csv"),
])
def test_rejects_contradictory_stage7_missing_claim(tmp_path: Path, location, field, value) -> None:
    root, public_root = _build_preselection_dir(tmp_path)
    pool_id = "a_d1_stage7_fenshi_review_pool"
    artifact_path = root / f"{pool_id}.json"
    receipt_path = root / "receipts" / f"{pool_id}.json"
    artifact = json.loads(artifact_path.read_bytes())
    receipt = json.loads(receipt_path.read_bytes())
    (artifact if location == "artifact" else receipt)[field] = value
    receipt["artifact_sha256"] = _write_json(artifact_path, artifact)
    _write_json(receipt_path, receipt)
    with pytest.raises(LocalReviewPipelineError, match="POOL_EXPECTED_MISSING_CONTRADICTION"):
        _load_verified_preselection_pools(root, "20261209", public_source_root=public_root)


def test_verified_gap_causes_remain_explicit_at_stage7_readback(tmp_path: Path) -> None:
    root, public_root = _build_preselection_dir(tmp_path)
    pool_id = "a_d1_stage7_fenshi_review_pool"
    artifact_path = root / f"{pool_id}.json"
    receipt_path = root / "receipts" / f"{pool_id}.json"
    artifact = json.loads(artifact_path.read_bytes())
    receipt = json.loads(receipt_path.read_bytes())
    causes = [
        "A_D1_STAGE7_FENSHI_EVIDENCE_MISSING",
        "A_MEMBERSHIP_IDENTITIES_UNKNOWN:A.920097",
        "RESEARCH_STAGE_EVIDENCE_MISSING",
    ]
    artifact["cannot_confirm"] = causes
    receipt["artifact_sha256"] = _write_json(artifact_path, artifact)
    _write_json(receipt_path, receipt)
    loaded = _load_verified_preselection_pools(root, "20261209", public_source_root=public_root)
    evidence = next(row for row in loaded["evidence"] if row["pool_id"] == pool_id)
    assert evidence["cannot_confirm"] == causes
    assert evidence["status"] == "CANNOT_CONFIRM"
    assert evidence["row_count"] == 0
