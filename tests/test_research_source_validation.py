from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from domains.research_source_validation import (
    collector_source_cutoff,
    legacy_source_time,
    runner_manual_empty_time_shape,
    runner_source_cutoff,
    runner_timestamp,
    strict_source_receipt_time,
    validate_hourly_stage_source,
    validate_runner_point_in_time_source,
)


def test_collector_and_runner_keep_their_distinct_cutoff_precision() -> None:
    collector = collector_source_cutoff("20261012", "1700")
    runner = runner_source_cutoff("20261012", "1700")

    assert collector.isoformat(timespec="microseconds") == "2026-10-12T17:00:59.000000+08:00"
    assert runner.isoformat(timespec="microseconds") == "2026-10-12T17:00:59.999999+08:00"
    assert strict_source_receipt_time("2026-10-12T17:00:59") is None
    assert legacy_source_time("2026-10-12T17:00:59").utcoffset() == timedelta(hours=8)
    assert runner_timestamp("2026-10-12T17:00:59", "fixture").utcoffset() == timedelta(hours=8)


def test_runner_point_in_time_boundary_is_inclusive_through_final_microsecond() -> None:
    source = {
        "source_manifest": {
            "hourly_slot": "1700",
            "generated_at": "2026-10-12T17:00:59.999999+08:00",
            "published_at": "2026-10-12T17:00:59.999999+08:00",
        },
        "stock_research_timeline": [],
        "stock_research_daily": [],
    }

    validate_runner_point_in_time_source(
        source, business_date="20261012", slot="1700"
    )
    source["source_manifest"]["published_at"] = "2026-10-12T17:01:00+08:00"
    with pytest.raises(ValueError, match="point-in-time safe"):
        validate_runner_point_in_time_source(
            source, business_date="20261012", slot="1700"
        )


def test_stage_check_uses_callers_actual_cutoff_and_observation_exception() -> None:
    cutoff = datetime.fromisoformat("2026-10-12T17:00:01+08:00")
    source = {
        "trade_date": "20261012",
        "slot": "1700",
        "source_manifest": {
            "trade_date": "20261012",
            "hourly_slot": "1700",
            "producer": "ops.collect_hourly_research_input",
            "pit_cutoff": "2026-10-12T17:00:59+08:00",
            "generated_at": "2026-10-12T17:00:00+08:00",
            "published_at": "2026-10-12T17:00:00+08:00",
        },
        "raw_items": [],
        "research_items": [],
        "stock_research_timeline": [{
            "trade_date": "20261012",
            "slot": "1700",
            "last_checked_at": (cutoff + timedelta(seconds=1)).isoformat(),
        }],
        "stock_research_daily": [],
    }
    manifest_pit_cutoff = runner_source_cutoff("20261012", "1700").replace(
        microsecond=0
    )

    with pytest.raises(ValueError, match="HOURLY_SOURCE_ROW_PIT_MISMATCH"):
        validate_hourly_stage_source(
            source,
            trade_date="20261012",
            slot="1700",
            cutoff=cutoff,
            manifest_pit_cutoff=manifest_pit_cutoff,
        )
    validate_hourly_stage_source(
        source,
        trade_date="20261012",
        slot="1700",
        cutoff=cutoff,
        allow_late_observations=True,
        manifest_pit_cutoff=manifest_pit_cutoff,
    )


def test_runner_empty_time_shape_is_narrow_and_does_not_require_a_proof() -> None:
    source = {
        "source_manifest": {
            "materialization_origin": "MANUAL_RECOVERY",
            "capture_origin": "ORIGINAL_SLOT",
            "original_time_capture": True,
            "natural_execution_verified": False,
        },
        "hourly_research": {"status": "READY_EMPTY", "row_count": 0},
        "raw_items": [],
        "research_items": [],
        "stock_research_timeline": [],
        "stock_research_daily": [],
    }

    assert runner_manual_empty_time_shape(
        source, business_date="20261012", slot="1700", mode="LIVE"
    )
    assert not runner_manual_empty_time_shape(
        source, business_date="20261013", slot="1700", mode="LIVE"
    )


@pytest.mark.parametrize(("slot", "publication"), [
    ("0830", "08:33:06.123456"), ("0900", "09:01:03.123456"),
])
def test_bound_morning_aggregate_records_actual_clock_without_moving_zsxq_cutoff(
    tmp_path, monkeypatch: pytest.MonkeyPatch, slot: str, publication: str,
) -> None:
    import json
    from ops import collect_hourly_research_input as collector

    observed_now = datetime.fromisoformat(f"2026-12-07T{publication}+08:00")
    class CandidateClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return observed_now.astimezone(tz)

    monkeypatch.setattr(collector, "datetime", CandidateClock)
    monkeypatch.setattr(collector, "read_zsxq_slot_evidence", lambda *args: None)
    monkeypatch.setattr(collector, "_zsxq_rows", lambda *args, **kwargs: (
        [{"stock_code": "000555", "stock_name": "神州信息"}], []
    ))

    def snapshot(date, rows, master):
        return {
            "trade_date": date, "source_manifest": {}, "morning_news": {"articles_count": 0},
            "raw_items": [], "research_items": [], "stock_research_timeline": [],
            "stock_research_daily": [],
        }

    class MorningReader:
        def __init__(self, root):
            assert root == tmp_path / "shared"

        def read(self, date, *, as_of):
            assert date == "20261207"
            return {
                "status": "MORNING_NEWS_READY",
                "articles": [{"category": name, "body_status": "ARTICLE_BODY_READ",
                              "fetched_at": "2026-12-07T08:30:16.500000+08:00"}
                             for name in ("开盘必读", "盘前纪要", "盘前解读")],
                "article_count": 3, "stock_mentions": [], "mention_count": 0,
                "source_binding": {
                    "payload_sha256": "a" * 64, "manifest_sha256": "b" * 64,
                    "available_at": "2026-12-07T08:30:16.900000+08:00",
                    "bound_as_of": as_of.isoformat(),
                },
            }

    monkeypatch.setattr(collector, "build_research_lane_snapshot", snapshot)
    monkeypatch.setattr(collector, "SharedMorningNewsReader", MorningReader)
    result = collector.build_hourly_research_input(
        data_root=tmp_path, business_date="20261207", slot=slot, morning_news_root=tmp_path / "shared"
    )
    source = json.loads((tmp_path / result["source_path"]).read_text())
    manifest = source["source_manifest"]
    assert manifest["generated_at"] == manifest["published_at"] == result["available_at"] == observed_now.isoformat()
    assert source["morning_news"]["articles_count"] == result["morning_news_articles_count"] == 3
    logical = runner_source_cutoff("20261207", slot)
    assert manifest["pit_cutoff"] == logical.isoformat(timespec="seconds")
    validate_runner_point_in_time_source(source, business_date="20261207", slot=slot)
    validate_hourly_stage_source(
        source, trade_date="20261207", slot=slot, cutoff=logical, validating_logical_archive_slot=True
    )
    with pytest.raises(ValueError, match="OUTSIDE_STAGE_WINDOW"):
        validate_hourly_stage_source(source, trade_date="20261207", slot=slot, cutoff=logical)
    with pytest.raises(ValueError, match="OUTSIDE_STAGE_WINDOW"):
        validate_hourly_stage_source(
            source, trade_date="20261207", slot=slot, cutoff=observed_now - timedelta(seconds=1),
            manifest_pit_cutoff=logical,
        )

    source["stock_research_timeline"] = [{"last_checked_at": observed_now.isoformat()}]
    with pytest.raises(ValueError, match="point-in-time safe"):
        validate_runner_point_in_time_source(
            source, business_date="20261207", slot=slot, allow_late_observation_times=True
        )
    with pytest.raises(ValueError, match="HOURLY_SOURCE_ROW_PIT_MISMATCH"):
        validate_hourly_stage_source(
            source, trade_date="20261207", slot=slot, cutoff=observed_now,
            manifest_pit_cutoff=logical, allow_late_observations=True,
        )


@pytest.mark.parametrize("file_clock", ["2026-12-07T09:15:00+08:00", "2026-12-07T09:15:00.000001+08:00",
                                       "2026-12-08T08:33:00+08:00"])
def test_runner_rejects_late_final_bytes_for_marked_morning_aggregate(tmp_path: Path, file_clock: str) -> None:
    import json
    import os
    from domains.research_source_validation import MORNING_AGGREGATE_TIME_BASIS
    from ops.run_hourly_research import run_hourly_research_file

    source_path = tmp_path / "incoming.json"
    source_path.write_text(json.dumps({
        "source_manifest": {"publication_time_basis": MORNING_AGGREGATE_TIME_BASIS,
                            "available_at": "2026-12-07T08:33:04+08:00"},
    }), encoding="utf-8")
    mtime = datetime.fromisoformat(file_clock).timestamp()
    os.utime(source_path, (mtime, mtime))
    with pytest.raises(ValueError, match="MORNING_AGGREGATE_PHYSICAL_PUBLICATION_OUTSIDE_STAGE_WINDOW"):
        run_hourly_research_file(data_root=tmp_path / "state", source=source_path,
                                 business_date="20261207", target_date="20261207", slot="0830", mode="REPLAY")
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize(("explicit", "ready", "cutoff", "error"), [
    (None, "08:44:00", "08:40:00", "NOT_AVAILABLE_AT_BOUNDARY"),
    ("08:30:12", "08:44:00", "08:40:00", "NOT_AVAILABLE_AT_BOUNDARY"),
    ("08:30:12", "08:40:00", "08:40:00", "NOT_AVAILABLE_AT_BOUNDARY"),
    ("08:30:12", "08:40:00", "08:40:00.000001", None),
    ("08:30:09", "08:33:00", "08:40:00", "CAPTURE_AFTER_PUBLICATION"),
])
def test_one_actual_ready_clock_for_aggregate_and_research_entry(
    tmp_path: Path, explicit: str | None, ready: str, cutoff: str, error: str | None,
) -> None:
    import json
    import os
    from infrastructure.data_store import _sha256
    from infrastructure.shared_morning_news_reader import (
        SharedMorningNewsReader, verify_morning_news_availability,
    )

    def clock(value: str) -> datetime:
        return datetime.fromisoformat(f"2026-12-07T{value}+08:00")

    safety = dict(production_allowed=False, buy_gate_updated=False, orders_sent=False)
    articles = [
        {
            "category": category, "url": f"https://www.jiuyangongshe.com/a/{index}",
            "body_status": "ARTICLE_BODY_READ", "fetched_at": clock("08:30:10").isoformat(),
            "capture_time_source": "SUCCESSFUL_ARTICLE_RESPONSE_BODY_READ",
            "capture_time_evidence_sha256": str(index) * 64,
        }
        for index, category in enumerate(("开盘必读", "盘前纪要", "盘前解读"), start=1)
    ]
    payload = {
        "schema_version": "v3_shared_data.morning_news.v1", "trade_date": "20261207",
        "source_role": "JIUYANGONGSHE_MORNING_NEWS", "status": "MORNING_NEWS_READY",
        "articles": articles, "article_count": len(articles), "stock_mentions": [], "mention_count": 0,
        "source_hashes": {row["url"]: row["capture_time_evidence_sha256"] for row in articles},
        **safety,
    }
    manifest = {"payload_sha256": _sha256(payload)}
    receipt = {"manifest_sha256": _sha256(manifest), **safety}
    if explicit is not None:
        receipt["published_at"] = clock(explicit).isoformat()
    entry = {"payload_sha256": _sha256(payload)}
    evidence_paths = []
    for name, content, time in (("payload", payload, "08:30:11"),
                                ("manifest", manifest, "08:30:11"), ("receipt", receipt, ready)):
        relative = f"morning_news/{name}.json"
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding="utf-8")
        mtime = clock(time).timestamp()
        os.utime(path, (mtime, mtime))
        evidence_paths.append(path)
        entry[f"{name}_relative"] = relative
    (tmp_path / "morning_news/latest.json").write_text(json.dumps({
        "schema_version": "v3_shared_data.morning_news_latest.v1",
        "entries": {"20261207": entry},
    }), encoding="utf-8")
    reader = SharedMorningNewsReader(tmp_path)
    public_call = lambda: reader.read("20261207", as_of=clock(cutoff), resolve_mentions=False)
    shared_guard = lambda: verify_morning_news_availability(
        payload, receipt, evidence_paths=tuple(evidence_paths), as_of=clock(cutoff),
    )
    if error is not None:
        for entrypoint in (public_call, shared_guard):
            with pytest.raises(ValueError, match=error):
                entrypoint()
    else:
        bound = public_call()
        assert bound is not None
        assert datetime.fromisoformat(bound["source_binding"]["available_at"]) == shared_guard() == clock(ready)


@pytest.mark.parametrize(("slot", "clock", "scenario", "expected_reason"), [
    ("0830", "08:33:05.123456", "missing_category", "MORNING_NEWS_REQUIRED_ARTICLES_NOT_READY"),
    ("0830", "08:33:05.123456", "late", "MORNING_NEWS_NOT_AVAILABLE_AT_BOUNDARY"),
    ("0830", "08:33:05.123456", "no_root", "MORNING_NEWS_ROOT_UNCONFIGURED"),
    ("0900", "09:01:03.123456", "exact_date_missing", "MORNING_NEWS_EXACT_DATE_MISSING"),
])
def test_morning_companion_degrades_without_dropping_qualified_zsxq(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, slot: str, clock: str,
    scenario: str, expected_reason: str,
) -> None:
    import json
    from ops import collect_hourly_research_input as collector

    now = datetime.fromisoformat(f"2026-12-07T{clock}+08:00")
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    logical = collector_source_cutoff("20261207", slot)
    row = {"stock_code": "000555", "stock_name": "神州信息", "last_checked_at": logical.isoformat()}
    monkeypatch.setattr(collector, "datetime", FixtureClock)
    monkeypatch.setattr(collector, "read_zsxq_slot_evidence", lambda *args: None)
    monkeypatch.setattr(collector, "_zsxq_rows", lambda *args, **kwargs: ([row], []))
    monkeypatch.setattr(collector, "build_research_lane_snapshot", lambda date, rows, master: {
        "trade_date": date, "source_manifest": {}, "morning_news": {"articles_count": 0},
        "raw_items": [], "research_items": [], "stock_research_timeline": rows,
        "stock_research_daily": [],
    })
    class MorningReader:
        def __init__(self, root):
            assert root == tmp_path / "shared"

        def read(self, date, *, as_of):
            assert date == "20261207" and as_of == now
            if scenario == "exact_date_missing":
                return None
            raise ValueError(expected_reason)

    monkeypatch.setattr(collector, "SharedMorningNewsReader", MorningReader)
    result = collector.build_hourly_research_input(
        data_root=tmp_path, business_date="20261207", slot=slot, morning_aggregate=True,
        morning_news_root=None if scenario == "no_root" else tmp_path / "shared",
    )
    assert result["row_count"] == 1 and result["status"] == "READY_WITH_RESEARCH_POOL"
    assert result["available_at"] == now.isoformat()
    assert result["morning_news_status"] == "CANNOT_CONFIRM"
    assert result["morning_news_cannot_confirm_items"] == [f"MORNING_NEWS_BIND_FAILED:{expected_reason}"]
    source = json.loads((tmp_path / result["source_path"]).read_text(encoding="utf-8"))
    assert source["stock_research_timeline"] == [row]
    manifest = source["source_manifest"]
    assert manifest["generated_at"] == manifest["published_at"] == now.isoformat()
    assert manifest["source_cutoff"] == manifest["pit_cutoff"] == logical.isoformat()
    validate_runner_point_in_time_source(source, business_date="20261207", slot=slot)
    validate_hourly_stage_source(source, trade_date="20261207", slot=slot,
                                 cutoff=now, manifest_pit_cutoff=logical)
    with pytest.raises(ValueError, match="OUTSIDE_STAGE_WINDOW"):
        validate_hourly_stage_source(source, trade_date="20261207", slot=slot,
                                     cutoff=now-timedelta(microseconds=1), manifest_pit_cutoff=logical)
    row["last_checked_at"] = now.isoformat()
    source["stock_research_timeline"] = [row]
    with pytest.raises(ValueError, match="point-in-time safe"):
        validate_runner_point_in_time_source(source, business_date="20261207", slot=slot)
    with pytest.raises(ValueError, match="HOURLY_SOURCE_ROW_PIT_MISMATCH"):
        validate_hourly_stage_source(source, trade_date="20261207", slot=slot,
                                     cutoff=now, manifest_pit_cutoff=logical)
