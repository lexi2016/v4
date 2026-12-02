"""Exercise the exact stage→stock→research→review contract via create_app."""
from datetime import datetime
from hashlib import sha256
import json

import pytest
from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.publication_index import PublicationIndex, SLICE_STAGE
from v4_core.runner.live_research_owner import SAFETY, ZONE, canonical

DAY = "2026-12-01"
STAMP = "20261201"
SAMPLES = [
    ("A", "BJ.920298", "920298.BJ", None, 6.5266, 103.97, 97.6, 103.97),
    ("A", "SZ.301391", "301391.SZ", "卡莱特", 4.7808, 79.34, 75.72, 79.34),
    ("HK", "HK.07688", "07688.HK", "拓璞数控", 2.024, 13.61, 13.21, 15.38),
]


def write(root, relative, data):
    file = root / relative
    file.parent.mkdir(parents=True, exist_ok=True)
    content = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    file.write_bytes(content)
    return sha256(content).hexdigest()


def owner_stage(config, owner, *, empty=False, corrupt=False):
    bindings, results = {}, {}
    for market, label in (("A", "A_SHARE"), ("HK", "HK_CONNECT")):
        run = f"run-{market}"
        path = f"selection_runs/{STAMP}/{label}_SELECTION_{SLICE_STAGE}/{run}"
        shared = {"market": label, "trade_date": DAY, "stage_id": SLICE_STAGE, "run_id": run,
                  "algorithm_sha256": "a" * 64, "raw_artifact_sha256": "b" * 64, **SAFETY}
        csv = "code,rank,score,status\n"
        rows, recorded = [], []
        for rank, (m, code, ticker, name, pct, quote, support, pressure) in enumerate(
            (sample for sample in SAMPLES if sample[0] == market and not empty), start=1,
        ):
            csv += f"{code},{rank},31.0,WATCH_ONLY\n"
            rows.append({"code": code, "rank": rank, "score": 31.0, "status": "WATCH_ONLY", "name": name,
                         "last_price": quote, "current_change_pct": pct, "support_primary_price": support,
                         "pressure_price": pressure, "invalidation_price": support, "next_validation_time": "09:40:05",
                         "source_last_bar_time": f"{DAY} 09:40:00", "news_quality_score": None})
            recorded.append({"symbol": ticker, "rank": rank, "stage_score": 31.0,
                             "owner_selection_status": "WATCH_ONLY"})
        if market == "A" and corrupt:
            rows[0]["rank"] = 8
        source_status = "READY_EMPTY" if empty else "PARTIAL"
        sources = {}
        artifact = write(owner / "selection", f"{path}/artifact.csv", csv.encode())
        envelope = {**shared, "artifact_id": run, "rows": rows, "selected_rows": len(rows),
                    "source_rows": len(rows), "source_status": source_status, "selection_status": source_status}
        manifest = {**shared, "artifact_sha256": artifact, "row_count": len(rows), "selection_envelope": envelope}
        receipt = {**shared, "artifact_sha256": artifact, "manifest_sha256": canonical(manifest)}
        files = {"artifact": ("artifact.csv", artifact)}
        for key, data in (("manifest", manifest), ("receipt", receipt)):
            files[key] = (f"{key}.json", write(owner / "selection", f"{path}/{key}.json", data))
        for key, (name, digest) in files.items():
            sources.update({f"{key}_relative": f"{path}/{name}", f"{key}_bytes_sha256": digest})
        bindings[label] = {**shared, **sources, "artifact_id": run, "selected_rows": len(rows),
                           "manifest_canonical_sha256": canonical(manifest), "receipt_canonical_sha256": canonical(receipt)}
        results[market] = {"status": source_status, "owner_rows": recorded, "owner_row_count": len(rows),
                           "source": {"cutoff_at": "09:40:05"}, "owner_selection": {
                               **{key: {"path": f"{path}/{filename}", "sha256": digest,
                                        "bytes": (owner / "selection" / path / filename).stat().st_size}
                                  for key, (filename, digest) in files.items()},
                               "raw_artifact_sha256": shared["raw_artifact_sha256"], "run_id": run,
                               "algorithm_sha256": shared["algorithm_sha256"], "artifact_id": run,
                               "manifest_canonical_sha256": canonical(manifest), "receipt_canonical_sha256": canonical(receipt),
                               "status": source_status, "source_rows": len(rows), "source_status": source_status,
                               "owner_schema": None, "gap_count": 0, "cannot_confirm": [],
                           }}
    receipt_path = f"receipts/{STAMP}/{SLICE_STAGE}/receipt.json"
    ref = {"path": receipt_path, "sha256": write(owner, receipt_path, {
        "schema_version": "stage_center.runner.receipt.v1", "trade_date": DAY, "stage_id": SLICE_STAGE,
        "runner": "stage_center", "write_performed": True, "selection_artifacts": bindings,
        "dispatch_mode": "RECOVERY", "due_status": "LATE_CATCHUP_REPLAY", **SAFETY,
    })}
    window = f"main_windows_backfill/{DAY}/{SLICE_STAGE}.json"
    digest = write(config.data_dir, window, {
        "schema": "v4_core.main_window.v1", "trade_date": DAY, "stage_id": SLICE_STAGE, "status": "PARTIAL",
        "source_owner_root": str(owner), "owner_receipt": ref, "market_results": results,
        "execution_mode": "BACKFILL", **SAFETY,
    })
    write(config.logs_dir, f"daily_windows_backfill/{DAY}_0940.jsonl", {
        "trade_date": DAY, "window": "09:40", "execution_mode": "BACKFILL", "schedule_status": "PARTIAL",
        "workload": {"detail": {"stage_id": SLICE_STAGE, "artifact": str(config.data_dir / window),
                                "artifact_sha256": digest, "owner_receipt": ref}},
    })


def owner_research(root, news, *, empty=False):
    articles = [] if empty else [
        {"archive_date": STAMP, "article_id": "stock-evidence", "source_type": "zsxq",
         "stock_code": "301391", "stock_name": "卡莱特", "source_title": "卡莱特(301391) 研报.pdf",
         "published_at": f"{DAY}T09:02:00+08:00"},
        {"archive_date": STAMP, "article_id": "mention-only", "source_type": "zsxq",
         "stock_code": "920298", "stock_name": "正文证券", "source_title": "卡莱特(301391) 研报.pdf",
         "published_at": f"{DAY}T09:03:00+08:00"},
    ]
    stocks = [] if empty else [{"archive_date": STAMP, "stock_code": x["stock_code"], "stock_name": x["stock_name"]} for x in articles]
    index = {}
    for slot in ("0830", "0900"):
        path = f"research/hourly/live/{STAMP}/{slot}.json"
        shared = {"archive_date": STAMP, "source_input_sha256": "4" * 64,
                  "article_count": len(articles), "stock_pool_count": len(stocks), **SAFETY}
        index[path] = write(root, path, {**shared, "schema_version": "v3_5.research_archive.v1",
                                         "status": "READY_EMPTY" if empty else "READY",
                                         "source_generated_at": f"{DAY}T{slot[:2]}:{slot[2:]}:00+08:00",
                                         "articles": articles, "stock_pool": stocks})
        write(root, "receipts/" + path, {**shared, "schema_version": "v3_5.hourly_research_receipt.v1",
                                        "mode": "LIVE", "slot": slot, "payload_path": path, "payload_sha256": index[path]})
    write(root, "manifest.json", index)
    evidence = [] if empty else [
        {"title": "盘前解读", "url": "https://example.test/preopen", "body_text": "卡莱特出现在正文记录。", "category": "盘前",
         "published_at": f"{DAY} 07:16:38", "fetched_at": f"{DAY}T09:20:00+08:00"},
        {"title": "迟到", "url": "https://example.test/late", "body_text": "卡莱特晚到", "category": "盘中",
         "published_at": f"{DAY} 09:41:00", "fetched_at": f"{DAY}T09:41:10+08:00"},
    ]
    run = f"{STAMP}-morning-news-0123456789ab"
    payload = {"schema_version": "v3_shared_data.morning_news.v1", "source_role": "JIUYANGONGSHE_MORNING_NEWS",
               "trade_date": STAMP, "articles": evidence, "article_count": len(evidence), **SAFETY}
    paths = {key: f"morning_news/runs/{STAMP}/{run}/{key}.json" for key in ("payload", "manifest", "receipt")}
    write(news, paths["payload"], payload)
    manifest = {"run_id": run, "trade_date": STAMP, "payload_sha256": canonical(payload), "article_count": len(evidence), **SAFETY}
    write(news, paths["manifest"], manifest)
    write(news, paths["receipt"], {**manifest, "manifest_sha256": canonical(manifest)})
    write(news, "morning_news/latest.json", {"schema_version": "v3_shared_data.morning_news_latest.v1", "entries": {
        STAMP: {**manifest, **{f"{key}_relative": path for key, path in paths.items()}},
    }})


def app_fixture(tmp_path, *, empty=False, corrupt=False, missing_research=False):
    cfg = V4Config.from_env(tmp_path / "candidate", api_port=18874)
    stage_owner, research, news = (tmp_path / name for name in ("stage_owner", "research_owner", "morning_owner"))
    owner_stage(cfg, stage_owner, empty=empty, corrupt=corrupt)
    if not missing_research:
        owner_research(research, news, empty=empty)
    idx = PublicationIndex(cfg.data_dir, cfg.logs_dir, stage_owner=stage_owner, research_roots=(research, news),
                           clock=lambda: datetime.fromisoformat(DAY).replace(hour=11, tzinfo=ZONE))
    app = create_app(cfg, publication_index=idx)
    return app


def endpoint(client, path, **params):
    return client.get(f"/api/v4/{path}", params=params)


def test_rich_stage_stock_evidence_and_intraday_share_one_publication(tmp_path):
    with TestClient(app_fixture(tmp_path)) as client:
        stage = endpoint(client, "workbench/stage", date=STAMP, stage=SLICE_STAGE).json()
        assert stage["status"] == "PARTIAL_WITH_ROWS" and stage["execution_mode"] == "BACKFILL"
        assert stage["source_verified"] and not stage["natural_verified"] and stage["production_allowed"] is False
        pub_id = stage["publication_id"]
        by_code = {row["symbol"]: row for row in stage["rows"]}
        assert len(by_code) == 3
        for _, _, ticker, name, pct, price, support, pressure in SAMPLES:
            row = by_code[ticker]
            stock = endpoint(client, f"workbench/stage/stock/{ticker}", date=DAY, publication_id=pub_id).json()
            assert stock["publication_id"] == pub_id and stock["stage_selection"] == row
            assert (row["name"], row["current_change_pct"], row["last_price"], row["support_primary_price"],
                    row["pressure_price"], row["next_validation_time"], row["recommendation_status"]) == (
                name, pct, price, support, pressure, "09:40:05", "WATCH_ONLY",
            )
            assert row["data_cutoff"] == f"{DAY} 09:40:00"
        link = by_code["301391.SZ"]["news_link"]
        assert (link["score"], link["article_count"], link["pit_capture_verified"]) == (48.0, 1, False)
        assert by_code["301391.SZ"]["news_quality_score"] is None
        assert link["articles"][0]["source_url"] == "https://example.test/preopen"
        lane = endpoint(client, "research/lane", research_date=STAMP, publication_id=pub_id).json()
        assert lane["publication_id"] == pub_id
        assert lane["hourly_research"]["slot_count"] == 2
        assert lane["zsxq_hourly"]["topic_count"] == len(lane["stock_research_timeline"]) == 2
        assert [row["report_subject_eligible"] for row in lane["stock_research_daily"]] == [True, False]
        for date_arg in (STAMP, DAY):
            review = endpoint(client, "review", date=date_arg, publication_id=pub_id).json()
            assert review["trade_date"] == STAMP and review["publication_id"] == pub_id
            summary = review["intraday_research"]
            assert summary["research_event_count"] == 2 and len(summary["stage_evidence"]) == 3
            assert {row["symbol"] for row in review["market_reviews"]["A"]["stage_validation_rows"]} == {"920298.BJ", "301391.SZ"}
        assert endpoint(client, "review", date="20261202", publication_id=pub_id).status_code == 404


def test_legal_empty_and_unbound_sources_are_distinct(tmp_path):
    with TestClient(app_fixture(tmp_path / "empty", empty=True)) as client:
        stage = endpoint(client, "workbench/stage", date=DAY, stage=SLICE_STAGE).json()
        lane = endpoint(client, "research/lane", date=DAY).json()
        assert stage["status"] == "READY_EMPTY" and stage["selected_total_rows"] == 0
        assert lane["source_verified"] and lane["zsxq_hourly"]["topic_count"] == 0
    with TestClient(app_fixture(tmp_path / "corrupt", corrupt=True, missing_research=True)) as client:
        stage = endpoint(client, "workbench/stage", date=DAY, stage=SLICE_STAGE).json()
        assert stage["selected_a_rows"] == 0 and stage["selected_hk_rows"] == 1
        assert stage["markets"]["A"]["selected_rows"] is None and not stage["markets"]["A"]["source_verified"]
        assert stage["selected_total_rows"] is None
        assert "STAGE_MARKET_BINDING_UNVERIFIED:A" in stage["cannot_confirm"]
        lane = endpoint(client, "research/lane", date=DAY).json()
        assert lane["status"] == "NOT_MATERIALIZED" and lane["zsxq_hourly"]["topic_count"] is None
        assert endpoint(client, "review", date="20260230").status_code == 422


def test_native_review_compact_date_reads_same_iso_store_record(tmp_path):
    app = create_app(V4Config.from_env(tmp_path, api_port=18874))
    app.state.store.save_review_record(DAY, "GENERATED", {"evidence": "same date"}, plan_run_id="same-day-run")
    with TestClient(app) as client:
        for value in (STAMP, DAY):
            result = endpoint(client, "review", date=value).json()
            assert result["plan_run_id"] == "same-day-run" and result["data"]["evidence"] == "same date"


def test_completed_dated_owners_coexist_with_intraday_publication(tmp_path):
    app = app_fixture(tmp_path)
    root = app.state.publication_index.research_roots[0]
    path = f"research/day/archives/{STAMP}.json"
    slots = [f"{hour:02d}00" for hour in range(10, 18)]
    product = {
        "schema_version": "v3_5.research_day_product.v1", "contract_id": "v3_5.research_day_product.v1",
        "workflow_name": "V4_DAILY_RESEARCH_AUTHORITY_V1", "pass_signal": "V4_DAILY_RESEARCH_AUTHORITY_PASS_V1",
        "date_mode": "EXACT", "timezone": "Asia/Shanghai",
        "archive_date": STAMP, "status": "READY", "authoritative": True, "expected_slots": slots,
        "coverage": {"complete": True, "ready_slots": 8, "missing_slots": []}, "counts": {"events": 2},
        "RESEARCH_ONLY": True, "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY", **SAFETY,
    }
    write(root, path, product)
    digest = canonical(product)
    index = json.loads((root / "manifest.json").read_text())
    write(root, "manifest.json", {**index, path: digest})
    write(root, "receipts/" + path, {
        "schema_version": "v3_5.research_day_product_receipt.v1", "contract_id": product["contract_id"],
        "archive_date": STAMP, "payload_path": path, "payload_sha256": digest,
        "source_slots": slots, "counts": product["counts"], "status": "READY", "authoritative": True, **SAFETY,
    })
    app.state.store.save_review_record(DAY, "GENERATED", {
        "trade_date": STAMP, "status": "READY", "market_reviews": {
            "A": {"trade_date": STAMP, "market": "A", "status": "READY", "headline": "A completed"},
            "HK": {"trade_date": STAMP, "market": "HK", "status": "READY", "headline": "HK completed"},
        }, "research_review": {"trade_date": STAMP, "status": "READY"}, **SAFETY,
    })
    with TestClient(app) as client:
        lane = endpoint(client, "research/lane", date=DAY).json()
        assert lane["status"] == "LIVE_HOURLY"
        assert lane["daily_archive_status"] == "READY"
        assert lane["daily_archive_binding"]["payload_sha256"] == digest
        assert lane["hourly_research"]["slot_count"] == 2
        review = endpoint(client, "review", date=STAMP, publication_id=lane["publication_id"]).json()
        assert review["status"] == "READY"
        assert review["market_reviews"]["A"]["headline"] == "A completed"
        assert review["market_reviews"]["HK"]["headline"] == "HK completed"
        assert review["research_review"]["status"] == "READY"
        assert review["intraday_research"]["publication_id"] == lane["publication_id"]
        assert len(review["intraday_research"]["stage_evidence"]) == 3


def test_mixed_stage_batch_preserves_adjacent_reader(tmp_path):
    app = app_fixture(tmp_path)
    app.state.store.upsert_stage_selections([{
        "trade_date": DAY, "market": "A", "symbol": "000001.SZ", "stage": "STAGE_0925",
        "rank": 1, "display_name": "邻窗", "status": "PARTIAL",
        "payload": {"last_price": 10.0},
    }])
    with TestClient(app) as client:
        batch = endpoint(client, "workbench/stage-batch", date=STAMP, stages=f"STAGE_0925,{SLICE_STAGE}").json()
        first, second = [item["payload"] for item in batch["items"]]
        assert first.get("publication_id") is None and first["rows"][0]["symbol"] == "000001.SZ"
        assert second["publication_id"] and len(second["rows"]) == 3
