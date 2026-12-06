"""Focused offline regression for the opt-in 033B reader."""

from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.publication import PublicationState
from v4_core.publication_index import Publication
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
    root = tmp_path / "com.lexi.v35.local/state"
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
    for patch in ({"research_date": "20261203"}, {"endpoint_mode": "UNSUPPORTED"}, {"publication_id": "d" * 64}):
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


def _swap_source(audit, group, artifact, receipt):
    artifact_path = _reference_path(audit, group, "artifact")
    artifact_ref = _write(artifact_path, artifact)
    ref_field = "source_sha256" if group == "hk_review" else "payload_sha256"
    receipt_path = _reference_path(audit, group, "receipt")
    receipt_ref = _write(receipt_path, {**receipt, ref_field: artifact_ref["sha256"]})
    audit["evidence"][group][DAY].update(artifact=artifact_ref, receipt=receipt_ref)


def _reference_path(audit, group, key):
    return Path(audit["evidence"][group][DAY][key]["path"])


def _read_reference(audit, group, key):
    return json.loads(_reference_path(audit, group, key).read_text())


def _load_audit(replay, audit):
    path = replay.root.parent / "parity-audit.json"
    return SameSourceReplay.from_audit(audit_path=path, audit_sha256=_write(path, audit)["sha256"],
                                       publication_id=HEAD, owner_root=replay.root)


@pytest.fixture
def parity(inputs):
    replay, audit, hk = inputs
    a = _read_reference(audit, "a_review", "artifact")
    counts = {"up_count": 459, "down_count": 5093, "flat_count": 22, "market_width": 0.082347,
              "limit_up_count": 38, "limit_down_count": 69, "amount_yi": 20386.0639}
    _swap_source(audit, "a_review", {
        **a, "big_picture": [{**counts, "trade_date": DAY}], "model_review": {
            "review_date": DAY, "market_summary": counts, "safety": {"SHADOW_ONLY": True, "NO_BUY_GATE": True},
            "shadow_watch_pool": {"abstain": True, "boundary": "SHADOW_ONLY", "abstain_reason": "WEAK_MARKET_WIDTH"},
        },
        "quality_gate": [{"trade_date": DAY, "status": "CANNOT_CONFIRM", "item": "15:00 PIT",
                          "producer_type": "SOURCE_GATE"}],
        "next_day_trigger_tree": [
            {"trade_date": DAY, "direction": direction, "upgrade": "up", "invalidation": "down",
             "producer_type": "DETERMINISTIC_PYTHON"} for direction in ("stronger", "inline", "weaker")],
        "close_chain": {"trade_date": DAY, **SAFETY, "schema_version": "v3_5.close_review_chain.v1",
                        "status": "PARTIAL_REVIEW", "cannot_confirm": ["MISSING"], "nodes": [
                            {"slot": f"15:{pos:02d}", "task_id": f"step_{pos}", "label": "step", "reason": "reason",
                             "status": "READY" if pos < 3 else "NOT_MATERIALIZED"} for pos in range(10)]},
    }, _read_reference(audit, "a_review", "receipt"))
    chosen = [f"HK.{idx:05d}" for idx in (*range(1, 11), *range(21, 111))]
    hits = chosen[:10]
    _swap_source(audit, "hk_review", {
        **hk, "kpi": {"model_0_2_close_top20_hits": 10, "stage_union_close_top20_hits": None},
        "models": {"0.2_prob_active": {"evidence_status": "READY", "hit_count": 10, "selected_count": 100,
                                     "hit_codes": hits, "selected_codes": chosen}},
        "model_rows": [{"code": code, "trade_date": DAY, "hit_top20": code in hits} for code in chosen],
        "row_counts": {"model_0_2": 100},
    }, _read_reference(audit, "hk_review", "receipt"))
    finance_path = f"research/peripherals/{DAY}/external_finance.json"
    official = {"trade_date": DAY, "source": "external_finance", "item_count": 1,
                "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY", "feed_receipts": [], **SAFETY}
    finance = _write(replay.root / "data" / finance_path, {
        **official, "schema_version": "v3_5.research_peripheral.v1", "raw_item_count": 50, "status": "READY",
        "fetched_at": "2026-12-04T07:09:01Z", "cannot_confirm": [], "overview": [{"id": "approved", "title": "headline"}],
        "details": [{"id": "approved", "title": "headline", "unapproved_field": "do not disclose"}],
    })
    finance_receipt = _write(replay.root / "data/receipts" / finance_path, {
        **official, "schema_version": "v3_5.research_peripheral_receipt.v1",
        "payload_sha256": finance["sha256"], "payload_path": finance_path,
    })
    audit["evidence"]["external_finance"] = {DAY: {"artifact": finance, "receipt": finance_receipt}}

    stage_id, run_id, role = "STAGE_0925", "run-77e1620d3aad2d9db7af27f7", "A_SHARE_SELECTION_STAGE_0925"
    relative = f"selection_runs/{DAY}/{role}/{run_id}"
    directory = replay.root.parent.parent / "com.lexi.v4.local/state/stage/selection" / relative
    directory.mkdir(parents=True)
    csv = directory / "artifact.csv"
    csv.write_text("code,score,rank,status\n" + "".join(f"A.{i:06d},100.0,{i},source\n" for i in range(1, 11)))
    artifact = {"path": str(csv), "sha256": sha256(csv.read_bytes()).hexdigest()}
    owner = {"trade_date": DAY, "stage_id": stage_id, "market": "A_SHARE", "run_id": run_id,
             "algorithm_id": "V3_STAGE_SELECTION_V1", "algorithm_sha256": "a" * 64, "raw_artifact_sha256": "b" * 64,
             "selection_status": "PARTIAL_WITH_ROWS", **SAFETY}
    manifest = {
        **owner, "schema_version": "stage_center.selection.manifest.v1", "owner": "stage_center",
        "role": role, "artifact_relative": f"{relative}/artifact.csv", "artifact_sha256": artifact["sha256"],
        "row_count": 10, "selection_envelope": {
            **owner, "schema_version": "stage_center.selection.v2", "artifact_id": "selection-fixture",
            "selected_rows": 10, "source_rows": 302, "source_status": "PARTIAL_WITH_ROWS", "cannot_confirm": ["PROXY_ONLY"],
            "rows": [{"code": f"A.{i:06d}", "rank": i, "score": 100.0, "status": "source", "name": f"样本 {i}",
                      "trade_status": "WATCH_ONLY", "action_level": "NO_BUY", "formal_eligible": False}
                     for i in range(1, 11)]},
    }
    receipt = {**{key: value for key, value in manifest.items() if key != "selection_envelope"},
               "schema_version": "stage_center.selection.receipt.v1", "manifest_sha256": canonical(manifest)}
    audit["evidence"]["a_auction"] = {
        DAY: {"artifact": artifact, "manifest": _write(directory / "manifest.json", manifest),
              "receipt": _write(directory / "receipt.json", receipt)},
    }
    return _load_audit(replay, audit), audit


def test_parity_finance_and_latest_morning_news(parity):
    replay, _ = parity
    for mode in ("EXACT", "LATEST"):
        result = replay.research(_lane() | {"endpoint_mode": mode})
        finance = result["external_finance"]
        assert finance["status"] == "READY" and finance["raw_item_count"] == 50 and finance["item_count"] == 1
        assert finance["overview"] == finance["details"] == [{"id": "approved", "title": "headline"}]
        assert result["morning_news"]["article_count"] == 3
        assert "external_finance" in result["same_source_replay"]["sources"]
    native = {"status": "READY_EMPTY", "raw_item_count": 0}
    assert replay.research(_lane() | {"external_finance": native})["external_finance"] is native


def test_parity_a_market_summary_triggers_chain_gates_and_hk_formal(parity):
    replay, _ = parity
    old = _review()
    a, hk = replay.review(old)["market_reviews"].values()
    assert a["big_picture"][0]["down_count"] == 5093
    assert a["model_review"]["market_summary"]["amount_yi"] == 20386.0639
    assert a["model_review"]["safety"]["SHADOW_ONLY"] and a["model_review"]["shadow_watch_pool"]["abstain"]
    assert len(a["next_day_trigger_tree"]) == 3
    assert all(row["recommendation_status"] == "WATCH_ONLY" for row in a["next_day_trigger_tree"])
    assert a["close_chain"]["status"] == "PARTIAL_REVIEW"
    assert [row["status"] for row in a["close_chain"]["nodes"]] == ["READY"] * 3 + ["NOT_MATERIALIZED"] * 7
    assert a["quality_gate"][0]["status"] == "CANNOT_CONFIRM"
    model = hk["model_selection_review"]
    assert model["models"]["0.2_prob_active"] == {"evidence_status": "READY", "selected_count": 100, "hit_count": 10}
    assert model["kpi"] == {"model_0_2_close_top20_hits": 10} and model["row_counts"]["model_0_2"] == 100
    assert len(model["top20_attribution"]) == 20 and "stage_union" not in model
    assert hk["post_close_hk100"] == {"existing": True}
    old["market_reviews"]["A"]["big_picture"] = [{"native": 1}]
    old["market_reviews"]["A"]["model_review"] = {"market_summary": {"native": 2}}
    old["market_reviews"]["HK"]["model_selection_review"] = {"models": {"0.2_prob_active": {"native": 3}}}
    new = replay.review(old)["market_reviews"]
    assert new["A"]["big_picture"] == [{"native": 1}]
    assert new["A"]["model_review"]["market_summary"] == {"native": 2}
    assert new["HK"]["model_selection_review"]["models"]["0.2_prob_active"] == {"native": 3}



def test_parity_a_native_overview_wins_in_either_representation(parity):
    replay, _ = parity
    response = _review()
    a = response["market_reviews"]["A"]
    a["big_picture"] = [{"up_count": 777}]
    a["model_review"] = {"market_summary": {}}
    projected = replay.review(response)["market_reviews"]["A"]
    assert projected["big_picture"] == [{"up_count": 777}]
    assert projected["model_review"]["market_summary"] == {}
    assert projected["model_review"]["safety"]["SHADOW_ONLY"] is True

    a["big_picture"] = []
    a["model_review"] = {"market_summary": {"up_count": 888}}
    projected = replay.review(response)["market_reviews"]["A"]
    assert projected["big_picture"] == []
    assert projected["model_review"]["market_summary"] == {"up_count": 888}
    assert len(projected["next_day_trigger_tree"]) == 3



def test_parity_hk_formal_does_not_mix_conflicting_native_evidence(parity):
    replay, _ = parity
    before = _review()
    same_day = replay.review(before)["market_reviews"]["HK"]["model_selection_review"]
    official = same_day["models"]["0.2_prob_active"]
    attribution = same_day["top20_attribution"]
    conflict_cases = (
        {"row_counts": {"model_0_2": 87}},
        {"top20_attribution": attribution[:1], "row_counts": {"model_0_2": 87}},
        {"top20_attribution": attribution[:1]},
        {"models": {"0.2_prob_active": {**official, "selected_count": 87}}},
        {"kpi": {"model_0_2_close_top20_hits": 11}},
        {"top20_attribution": [{**attribution[0], "model_0_2_hit": False}, *attribution[1:]]},
    )
    for native in conflict_cases:
        model = {"status": "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE", "top20_attribution": attribution, **native}
        before["market_reviews"]["HK"]["model_selection_review"] = model
        assert replay.review(before)["market_reviews"]["HK"]["model_selection_review"] == model

    existing = {"status": "MODEL_REVIEW_PARTIAL_STAGE_EVIDENCE", "top20_attribution": attribution,
                "row_counts": {"model_0_2": 100, "close_top20": 20},
                "models": {"0.2_prob_active": official, "observed_0.2_prob_active": {"selected_count": 77}}}
    before["market_reviews"]["HK"]["model_selection_review"] = existing
    result = replay.review(before)["market_reviews"]["HK"]["model_selection_review"]
    assert result == {**existing, "kpi": {"model_0_2_close_top20_hits": 10}}



def test_parity_hk_pending_attribution_shares_formal_compatibility_gate(parity):
    replay, _ = parity
    before = _review()
    hk = before["market_reviews"]["HK"]
    official = replay.review(before)["market_reviews"]["HK"]["model_selection_review"]
    native = {"status": "CANNOT_CONFIRM", "row_counts": {"model_0_2": 87}, "top20_attribution": [],
              "kpi": {"model_0_2_close_top20_hits": 3}}
    hk["model_selection_review"] = native
    assert replay.review(before)["market_reviews"]["HK"]["model_selection_review"] == native
    native.update(models=official["models"], row_counts=official["row_counts"], kpi=official["kpi"])
    result = replay.review(before)["market_reviews"]["HK"]["model_selection_review"]
    assert result["top20_attribution"] == official["top20_attribution"]
    assert all(result[key] == native[key] for key in ("models", "row_counts", "kpi"))


def _api(tmp_path, replay, *, native_a=None):
    iso = "2026-12-04"
    snapshot = SimpleNamespace(publication_id=HEAD, references={f"{iso}/research/1900": "a" * 64})
    manifests = SimpleNamespace(claimed=lambda: True, active=lambda: snapshot)
    def resolve(day, *, publication_id=None, **_options):
        if publication_id not in (None, HEAD):
            raise KeyError(publication_id)
        owned_stages, sources = native_a or ({}, {})
        return Publication(HEAD, day, sources, {}, None, None, {},
                           PublicationState("CANNOT_CONFIRM", False, None, "RESEARCH_ONLY"), (),
                           owned_stages=owned_stages, owned={"research": {}}, composite_snapshot=snapshot)

    index = SimpleNamespace(reference=False, native=SimpleNamespace(manifests=manifests), resolve=resolve,
                            clock=lambda: datetime(2026, 12, 5, 12, tzinfo=ZoneInfo("Asia/Shanghai")))
    config = V4Config.from_env(tmp_path / "parity-state", api_port=18874, enable_native_workflows=True)
    return TestClient(create_app(config, publication_index=index, default_ui_compat=True, same_source_replay=replay,
                                 read_only_replay=True))


def test_parity_auction_exact_alias_batch_and_latest_route(parity, tmp_path):
    replay, _ = parity
    with _api(tmp_path, replay) as client:
        exact = "/api/v4/workbench/stage?date=20261204&stage=STAGE_0925"
        results = [client.get(path).json() for path in (exact, exact.replace("/workbench/stage", "/stage-center/selection"))]
        batch = client.get("/api/v4/workbench/stage-batch?date=20261204&stages=STAGE_0925").json()
        for stage in (*results, batch["items"][0]["payload"]):
            assert stage["status"] == "PARTIAL_WITH_ROWS" and stage["selected_a_rows"] == 10
            assert stage["markets"]["A"]["source_rows"] == 302 and stage["markets"]["HK"]["rows"] == []
            assert stage["execution_verified"] is stage["natural_verified"] is False
            assert all(row["trade_status"] == "WATCH_ONLY" and row["formal_eligible"] is False for row in stage["rows"])
        assert batch["stages"]["STAGE_0925"]["selected_a_rows"] == 10
        compressed = client.get(exact, headers={"Accept-Encoding": "gzip"})
        assert compressed.headers["content-encoding"] == "gzip" and compressed.json() == results[0]
        assert client.get(exact, headers={"Accept-Encoding": "identity"}).json() == results[0]
        assert replay.morning_archive("2026-12-04", HEAD)["article_count"] == 3
        assert replay.morning_archive("2026-12-05", HEAD) is None
        assert replay.morning_archive("2026-12-04", "0" * 64) is None
        hk_only = client.get(exact + "&market=HK").json()
        assert hk_only["rows"] == [] and "same_source_replay" not in hk_only
        lane = client.get("/api/v4/research/lane").json()
        assert lane["endpoint_mode"] == "LATEST" and lane["selected_date"] == lane["source_date"] == DAY
        assert lane["morning_news"]["article_count"] == 3 and lane["external_finance"]["item_count"] == 1
        assert client.post("/api/v4/workbench/stage/ensure").status_code == 405


def test_replay_stage_batch_reuses_duplicate_slots_without_changing_order_or_failure(parity, tmp_path, monkeypatch):
    from v4_core.read_models.workflows import WorkflowReads
    from v4_core.runner.evidence import EvidenceError

    replay, _ = parity
    project = WorkflowReads.stage
    seen = []

    def instrument(reads, stage, *args, **kwargs):
        seen.append(stage)
        if stage == "STAGE_0930_0935":
            raise EvidenceError("INVALID_STAGE_FIXTURE")
        return project(reads, stage, *args, **kwargs)

    monkeypatch.setattr(WorkflowReads, "stage", instrument)
    stages = ["STAGE_0925", "STAGE_0930_0935", "STAGE_0925", "STAGE_0930_0935"]
    with _api(tmp_path, replay) as client:
        response = client.get("/api/v4/workbench/stage-batch",
                              params={"date": DAY, "publication_id": HEAD, "stages": ",".join(stages)})
        assert response.status_code == 200
        batch = response.json()
        assert batch["publication_id"] == HEAD
        assert batch["stage_ids"] == [item["stage"] for item in batch["items"]] == stages
        first, invalid, duplicate, invalid_duplicate = batch["items"]
        assert first == duplicate
        assert invalid == invalid_duplicate
        assert invalid["payload"]["execution_evidence"]["cannot_confirm"] == ["STAGE_EVIDENCE_UNAVAILABLE"]
        assert seen == stages[:2]


def test_parity_rejects_wrong_owner_even_with_resealed_audit(parity):
    replay, audit = parity
    receipt = _read_reference(audit, "a_auction", "receipt")
    path = _reference_path(audit, "a_auction", "receipt")
    audit["evidence"]["a_auction"][DAY]["receipt"] = _write(path, {**receipt, "owner": "unexpected_owner"})
    replay = _load_audit(replay, audit)
    payload = {"trade_date": DAY, "publication_id": HEAD, "stage_id": "STAGE_0925", "market": "ALL"}
    assert replay.a_auction_stage(payload) is None


def test_parity_rejects_wrong_sha_before_projection(parity):
    replay, audit = parity
    path = _reference_path(audit, "external_finance", "artifact")
    path.write_bytes(path.read_bytes() + b"\n")
    result = replay.research(_lane())
    assert result["external_finance"] == {} and result["morning_news"]["article_count"] == 3


def test_parity_rejects_wrong_trade_date_without_cross_day_lookup(parity, tmp_path):
    replay, _ = parity
    with _api(tmp_path, replay) as client:
        exact = client.get("/api/v4/research/lane?date=20261207").json()
        assert exact["research_date"] == "20261207" and exact["morning_news"]["articles"] == []
        assert exact["external_finance"]["status"] == "CANNOT_CONFIRM"
        stage = client.get("/api/v4/workbench/stage?date=20261207&stage=STAGE_0925").json()
        assert stage["selected_a_rows"] == 0 and stage["status"] == "CANNOT_CONFIRM"


def test_parity_rejects_wrong_publication(parity, tmp_path):
    replay, _ = parity
    with _api(tmp_path, replay) as client:
        for path in ("/api/v4/workbench/stage?date=20261204&stage=STAGE_0925", "/api/v4/research/lane?date=20261204"):
            assert client.get(path + "&publication_id=" + "d" * 64).status_code == 404


def test_parity_auction_preserves_native_empty_stage(parity, tmp_path):
    replay, _ = parity
    groups = {"STAGE_0925": {"A": {"rows": [], "data_completeness": "READY_EMPTY", "gaps": []}}}
    refs = {"A/STAGE_0925": {"manifest_sha256": "a" * 64, "source_rows": 0}}
    with _api(tmp_path, replay, native_a=(groups, refs)) as client:
        exact = client.get("/api/v4/workbench/stage?date=20261204&stage=STAGE_0925&market=A").json()
        assert exact["status"] == "READY_EMPTY"
        assert exact["markets"]["A"]["rows"] == [] and exact["markets"]["A"]["source_rows"] == 0
        assert "same_source_replay" not in exact
