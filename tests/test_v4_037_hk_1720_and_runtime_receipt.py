"""Tests for V4-037 Track 3: HK close review partial stage evidence acceptance & fail-closed boundaries."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

WT_ROOT = Path(__file__).resolve().parents[1]
if str(WT_ROOT) not in sys.path:
    sys.path.insert(0, str(WT_ROOT))

from ops import publish_research_panel_runtime_receipt as pub


def _write_hk_bundle(tmp_path: Path, review_status: str, *, day: str = "20261208"):
    rec_dir = tmp_path / "producer_receipts"
    rec_dir.mkdir(parents=True, exist_ok=True)
    producer_receipt = rec_dir / f"hk-{day}.json"
    producer_receipt.write_text(
        json.dumps(
            {
                "target_date": day,
                "status": "READY",
                "row_count": 100,
                "coverage_rate": 1.0,
                "sha256": "a" * 64,
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            }
        ),
        encoding="utf-8",
    )
    review_path = tmp_path / "close_review.json"
    review_bytes = json.dumps(
        {
            "trade_date": day,
            "status": review_status,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }
    ).encode("utf-8")
    review_path.write_bytes(review_bytes)
    review_sha = hashlib.sha256(review_bytes).hexdigest()

    review_receipt_path = tmp_path / "close_review_receipt.json"
    review_receipt_path.write_text(
        json.dumps(
            {
                "trade_date": day,
                "source_sha256": review_sha,
                "payload_path": str(review_path),
            }
        ),
        encoding="utf-8",
    )
    return rec_dir, review_path, review_receipt_path


def test_hk_publish_accepts_partial_stage_evidence_as_partial_lane(tmp_path, monkeypatch):
    monkeypatch.setattr(pub, "_allowed_input_path", lambda p: Path(p))
    rec_dir, review_path, review_receipt_path = _write_hk_bundle(tmp_path, "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE")

    out = pub._publish_hk("20261208", rec_dir, review_path, review_receipt_path)
    assert out["status"] == "PARTIAL"
    assert out["reason"] == "HK_CLOSE_REVIEW_PARTIAL_STAGE_EVIDENCE"
    assert out["cannot_confirm"] == ["HK_CLOSE_REVIEW_PARTIAL_STAGE_EVIDENCE"]
    assert out["close_review_status"] == "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE"
    assert out["row_count"] == 100


def test_hk_publish_preserves_ready_and_rejects_failed_or_tampered_sha(tmp_path, monkeypatch):
    monkeypatch.setattr(pub, "_allowed_input_path", lambda p: Path(p))
    sub_ready = tmp_path / "ready"
    rec_dir, review_path, review_receipt_path = _write_hk_bundle(sub_ready, "MODEL_REVIEW_READY")
    out_ready = pub._publish_hk("20261208", rec_dir, review_path, review_receipt_path)
    assert out_ready["status"] == "READY"
    assert out_ready["reason"] == "READY"

    sub_fail = tmp_path / "failed"
    rec_f, rev_f, rrec_f = _write_hk_bundle(sub_fail, "FAILED")
    out_fail = pub._publish_hk("20261208", rec_f, rev_f, rrec_f)
    assert out_fail["status"] == "CANNOT_CONFIRM"
    assert "HK_CLOSE_REVIEW_NOT_READY:FAILED" in out_fail["reason"]

    # Tamper close review after receipt -> fail closed on receipt SHA mismatch
    rev_f.write_text(
        json.dumps(
            {
                "trade_date": "20261208",
                "status": "MODEL_REVIEW_READY",
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            }
        ),
        encoding="utf-8",
    )
    out_tamper = pub._publish_hk("20261208", rec_f, rev_f, rrec_f)
    assert out_tamper["status"] == "CANNOT_CONFIRM"
    assert "HK_CLOSE_REVIEW_RECEIPT_MISMATCH" in out_tamper["reason"]
