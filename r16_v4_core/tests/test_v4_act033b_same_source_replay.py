"""Focused offline regression for the opt-in 033B reader."""

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.read_models.same_source_replay import SameSourceReplay
from v4_core.runner.live_research_owner import SAFETY, canonical


DAY = "20261204"
HEAD = "c" * 64


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    path.write_bytes(raw)
    return {"path": str(path), "sha256": sha256(raw).hexdigest()}


@pytest.fixture
def inputs(tmp_path):
    root = tmp_path / "owner"
    a = {
        "trade_date": DAY, "schema_version": "v3_5.a_share_review.v1", "write_policy": "review_only_read_only",
        "source_role": "V3_5_NATIVE_CLOSE_MODEL", "market_regime": "retreat_or_negative_breadth",
        "risk_tone": "retreat_or_negative_breadth", **SAFETY,
    }
    a_ref = _write(root / f"data/a_share_reviews/{DAY}.json", a)
    receipt = {"schema_version": "v3_import_receipt.v1", "trade_date": DAY}
    a_receipt = _write(root / f"data/a_share_reviews/receipts/{DAY}.json", {
        **receipt, "payload_path": f"a_share_reviews/{DAY}.json", "payload_sha256": a_ref["sha256"],
    })

    snapshot = _write(root / f"data/hkconnect_close_snapshots/{DAY}.json", {
        "trade_date": DAY, "schema_version": "v3_5.hkconnect_close_snapshot.v1", "status": "READY", **SAFETY,
    })
    top20 = [{"trade_date": DAY, "rank": idx, "code": f"HK.{idx:05d}", "name": f"fit {idx}",
              "pct_chg_close": idx / 3} for idx in range(1, 21)]
    hk = {
        "trade_date": DAY, "schema_version": "v3_5.close_review.v1", "status": "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE",
        "write_policy": "review_only_read_only", "RESEARCH_ONLY": True, "reference_snapshot": False,
        "close_source_sha256": snapshot["sha256"], "close_top20": top20, **SAFETY,
        "top20_attribution": [
            {**row, "model_0_2_hit": row["rank"] < 11, "stage_union_hit": None, "classification": None,
             "first_stage": None, "observed_stage_union_hit": None, "all_stages": []} for row in top20
        ],
    }
    hk_ref = _write(root / f"data/close_reviews/{DAY}.json", hk)
    hk_receipt = _write(root / f"data/receipts/close_reviews/{DAY}.json", {
        **receipt, "payload_path": f"close_reviews/{DAY}.json", "source_sha256": hk_ref["sha256"],
    })

    news_root = root / "workspace/v3_shared_data/.runtime/data"
    run = f"{DAY}-morning-news-{'a' * 12}"
    prefix = f"morning_news/runs/{DAY}/{run}"
    news = {
        "trade_date": DAY, "schema_version": "v3_shared_data.morning_news.v1", "source_role": "JIUYANGONGSHE_MORNING_NEWS",
        "status": "MORNING_NEWS_READY", "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY",
        **SAFETY, "article_count": 3, "articles": [{"title": f"sample {i}"} for i in range(3)],
    }
    news_payload = _write(news_root / prefix / "payload.json", news)
    news_common = {
        "trade_date": DAY, "run_id": run, "article_count": 3, "payload_sha256": canonical(news), **SAFETY,
    }
    news_manifest = _write(news_root / prefix / "manifest.json", news_common)
    news_receipt = _write(news_root / prefix / "receipt.json", {
        **news_common, "manifest_sha256": canonical(news_common),
    })
    _write(news_root / "morning_news/latest.json", {
        "schema_version": "v3_shared_data.morning_news_latest.v1",
        "entries": {DAY: {**news_common, **{
            f"{kind}_relative": f"{prefix}/{kind}.json" for kind in ("payload", "manifest", "receipt")
        }}},
    })
    audit = {"act": "V4-ACT-033A", "status": "READONLY_INVENTORY_COMPLETE", "evidence": {
        "a_review": {DAY: {"artifact": a_ref, "receipt": a_receipt}},
        "hk_review": {DAY: {"artifact": hk_ref, "receipt": hk_receipt, "source_snapshot": snapshot}},
        "morning_news": {DAY: {"artifact": news_payload, "manifest": news_manifest, "receipt": news_receipt}},
    }}
    ref = _write(tmp_path / "audit.json", audit)
    replay = SameSourceReplay.from_audit(audit_path=tmp_path / "audit.json", audit_sha256=ref["sha256"],
                                       owner_root=root, publication_id=HEAD)
    return replay, audit, hk


def _review():
    return {"trade_date": DAY, "publication_id": HEAD, "status": "CANNOT_CONFIRM", "execution_mode": None,
            "market_reviews": {"A": {"status": "CANNOT_CONFIRM", "mainlines": [], "stage_validation_rows": []},
                               "HK": {"status": "CANNOT_CONFIRM", "post_close_hk100": {"existing": True}}}}


def _lane():
    return {"research_date": DAY, "publication_id": HEAD, "endpoint_mode": "EXACT", "execution_mode": "BACKFILL",
            "morning_news": {"status": "CANNOT_CONFIRM", "articles": []}, "external_finance": {},
            "research_quality_summary": {"unchanged": True}}


def test_review_preserves_missing_fields_and_null_stage_status(inputs):
    replay, _, _ = inputs
    before = _review()
    output = replay.review(before)
    assert output["status"] == "CANNOT_CONFIRM" and output["execution_mode"] is None
    a, hk = output["market_reviews"]["A"], output["market_reviews"]["HK"]
    assert a["market_regime"] == a["risk_tone"] == "retreat_or_negative_breadth"
    assert not a["mainlines"] and not a["stage_validation_rows"]
    assert hk["status"] == "CANNOT_CONFIRM" and hk["post_close_hk100"] == {"existing": True}
    rows = hk["model_selection_review"]["top20_attribution"]
    assert len(rows) == 20 and sum(row["model_0_2_hit"] for row in rows) == 10
    assert hk["model_selection_review"]["row_counts"] == {"close_top20": 20}
    assert all(row["stage_union_hit"] is None and row["classification"] is None for row in rows)
    assert "stage_union" not in hk["model_selection_review"]
    assert "model_selection_review" not in before["market_reviews"]["HK"]
    assert output["same_source_replay"]["execution_mode"] == "READ_ONLY_ARCHIVE_REPLAY"
    assert set(output["same_source_replay"]["sources"]) == {"A.market_regime", "A.risk_tone", "HK.top20_attribution"}
    native_counts = before["market_reviews"]["HK"]
    native_counts["model_selection_review"] = {
        "status": "CANNOT_CONFIRM", "row_counts": {"close_top20": 12, "stage_rows": None},
    }
    filled = replay.review(before)["market_reviews"]["HK"]["model_selection_review"]
    assert filled["row_counts"] == {"close_top20": 12, "stage_rows": None}
    assert len(filled["top20_attribution"]) == 20


def test_exact_news_reuses_owner_binding_and_keeps_other_sources(inputs):
    replay, _, _ = inputs
    before = _lane()
    result = replay.research(before)
    assert len(result["morning_news"]["articles"]) == 3
    assert result["morning_news"]["status"] == "MORNING_NEWS_READY"
    assert result["execution_mode"] == "BACKFILL"
    assert result["external_finance"] == {} and result["research_quality_summary"] == {"unchanged": True}
    assert set(result["same_source_replay"]["sources"]["morning_news.articles"]) == {"artifact", "manifest", "receipt"}


def test_writes_and_older_pin_do_not_promote_replay(inputs, tmp_path):
    replay, _, _ = inputs
    for port in (8873, 18874):
        cfg = V4Config.from_env(tmp_path / "unstarted", api_port=port, enable_native_workflows=True)
        with pytest.raises(ValueError):
            create_app(cfg, default_ui_compat=(port != 8873), same_source_replay=replay)
    assert not (tmp_path / "unstarted").exists()
    for patch in ({"publication_id": "d" * 64}, {"trade_date": "20261207"}):
        before = _review() | patch
        assert replay.review(before) is before
    for patch in ({"research_date": "20261203"}, {"endpoint_mode": "LATEST"}, {"publication_id": "d" * 64}):
        before = _lane() | patch
        assert replay.research(before) is before


def test_known_owner_values_and_empty_result_are_not_overwritten(inputs):
    replay, _, _ = inputs
    before = _review()
    before["market_reviews"]["A"]["market_regime"] = "native regime"
    before["market_reviews"]["HK"]["model_selection_review"] = {"status": "READY", "top20_attribution": []}
    output = replay.review(before)
    assert output["market_reviews"]["A"]["market_regime"] == "native regime"
    assert output["market_reviews"]["A"]["risk_tone"] == "retreat_or_negative_breadth"
    assert output["market_reviews"]["HK"] == before["market_reviews"]["HK"]
    for status, articles in (("READY_EMPTY", []), ("MORNING_NEWS_READY", [{"title": "native"}])):
        lane = _lane() | {"morning_news": {"status": status, "articles": articles}}
        assert replay.research(lane) is lane


def test_tampered_artifact_fails_closed_without_blocking_other_domains(inputs):
    replay, audit, hk = inputs
    assert len(replay.review(_review())["market_reviews"]["HK"]["model_selection_review"]["top20_attribution"]) == 20
    raw = replay.root / replay.hk_review["artifact"].path
    _write(raw, {**hk, "trade_date": "20261203"})
    output = replay.review(_review())
    assert "model_selection_review" not in output["market_reviews"]["HK"]
    assert output["market_reviews"]["A"]["market_regime"] == "retreat_or_negative_breadth"
    news = replay.root / replay.morning_news["artifact"].path
    news.write_bytes(news.read_bytes() + b"\n")
    lane = _lane()
    assert replay.research(lane) is lane
    audit = deepcopy(audit)
    audit["evidence"]["a_review"][DAY]["artifact"]["path"] = str(raw)
    bad = _write(replay.root.parent / "bad-audit.json", audit)
    with pytest.raises(ValueError, match="AUDIT_PATH_INVALID"):
        SameSourceReplay.from_audit(audit_path=replay.root.parent / "bad-audit.json",
                                   audit_sha256=bad["sha256"], owner_root=replay.root, publication_id=HEAD)
