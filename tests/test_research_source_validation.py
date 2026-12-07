from __future__ import annotations

from datetime import datetime, timedelta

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
