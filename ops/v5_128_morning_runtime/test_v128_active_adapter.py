"""Focused V4-owner, cutoff and unchanged active PARTIAL behavior tests."""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from contracts.runtime_tasks import DispatchMode, DispatchRequest
from domains.research_source_validation import (
    MORNING_AGGREGATE_TIME_BASIS,
    collector_source_cutoff,
    validate_hourly_stage_source,
    validate_runner_point_in_time_source,
)
from infrastructure.scheduling import executor_registry_research as registry
from infrastructure.scheduling.catalog import load_workload_catalog
from ops import collect_hourly_research_input as collector
from ops import run_hourly_research as runner
from ops import run_scheduled_slot as slots
from ops import run_v4_macos_scheduler_due as due

CST = ZoneInfo("Asia/Shanghai")
DATE = "20261208"
LEGACY_DATE = "20261207"
APP = Path(registry.__file__).resolve().parents[2]
MOCK_ROOT = APP.parents[2] / "cache" / "a_canary"
SHARED_ORIGINAL = Path.home() / "Library/Application Support/com.lexi.v35.local/state/workspace/v3_shared_data/.runtime/data"


def when(value: str) -> datetime:
    return datetime.strptime(DATE + value, "%Y%m%d%H%M%S").replace(tzinfo=CST)


def req(slot: str) -> DispatchRequest:
    return DispatchRequest(DATE, DATE, DATE, slot, DispatchMode.LIVE)


def source(*, partial: bool, logical_slot: str = "0830") -> dict:
    cut = collector_source_cutoff(DATE, logical_slot)
    stamp = when("083305" if logical_slot == "0830" else "090029")
    event = when("090000") if logical_slot == "0900" else cut
    observed = when("083125") if partial else event
    marker = {
        "hourly_slot": logical_slot, "trade_date": DATE,
        "producer": "ops.collect_hourly_research_input",
        "publication_time_basis": MORNING_AGGREGATE_TIME_BASIS, "pit_cutoff": cut.isoformat(),
        "source_cutoff": cut.isoformat(), "morning_news_status": "CANNOT_CONFIRM",
        "generated_at": stamp.isoformat(), "published_at": stamp.isoformat(), "available_at": stamp.isoformat(),
    }
    if partial:
        marker.update(
            zsxq_source_completeness="PARTIAL",
            zsxq_fetched_at=when("083000").isoformat(),
            zsxq_source_completed_at=observed.isoformat(),
            capture_origin="ORIGINAL_SLOT",
            **{k: "a" * 64 for k in ("zsxq_status_sha256", "zsxq_summary_sha256", "zsxq_fetch_result_sha256")},
        )
    return {
        "trade_date": DATE, "slot": logical_slot, "source_manifest": marker,
        "morning_news": {
            "status": "CANNOT_CONFIRM", "articles_count": 0, "articles": [],
            "mention_count": 0, "stock_mentions": [], "cannot_confirm_items": ["MORNING_NEWS_BIND_FAILED:MISSING"],
        },
        "stock_research_timeline": [
            {"published_at": event.isoformat(), "first_seen_at": observed.isoformat(), "last_checked_at": observed.isoformat()}
        ],
        "stock_research_daily": [], "raw_items": [{"raw_payload": {"published_at": event.isoformat(), "crawl_time": observed.isoformat()}}],
        "research_items": [],
    }


class Clock(datetime):
    chosen: datetime

    @classmethod
    def now(cls, tz=None):
        return cls.chosen if tz is not None else cls.chosen.replace(tzinfo=None)


class Run:
    def __init__(self, *, partial: bool = False, bad_materialization: bool = False):
        self.partial = partial
        self.bad_materialization = bad_materialization
        self.calls = []
        self.data_root = MOCK_ROOT / "mock_exec"
        self.shared_data_root = MOCK_ROOT / "fake_board"
        self.shared_package_root = MOCK_ROOT / "untouched_hk_root"

    def _run(self, module, args, **kwargs):
        self.calls.append((module, args, kwargs))
        payload = {"status": "READY"}
        authority = {}
        if module == "ops.collect_hourly_research_input":
            payload = {"status": "PARTIAL_WITH_ROWS" if self.partial else "READY_WITH_RESEARCH_POOL",
                       "morning_news_status": "CANNOT_CONFIRM",
                       "morning_news_cannot_confirm_items": ["MORNING_NEWS_BIND_FAILED:MISSING"]}
        if module == "ops.run_hourly_research":
            authority = {"source_status":"PARTIAL","hourly_artifact_status":"PARTIAL_WITH_ROWS"} if self.partial and not self.bad_materialization else {}
        return {"status": "SUCCEEDED", "stdout": json.dumps(payload), "_authoritative_payload": authority}


class AdapterTests(unittest.TestCase):
    def test_01_catalog_exact_date(self):
        catalog = load_workload_catalog(APP / "contracts/runtime_workloads.json")
        self.assertIn("0833", slots.ALL_SLOTS)
        self.assertEqual(slots.compute_dates(business_date=DATE, slot="0833")["business_date"], DATE)
        self.assertIn("0833", due.CATCHUP_FIXED_SLOTS)
        self.assertEqual(due.resolve_due_slot(ledger_root=MOCK_ROOT / "ledger", now=when("083300"))["slot"], "0833")
        self.assertIsNotNone(catalog)

    def test_02_0830_fetch_vs_0833_archive_and_original_hooks(self):
        exe = Run()
        with patch.object(registry, "_collector_not_materialized_result", return_value=None, create=True):
            receipt = registry._zsxq_0830(exe, req("0830"))
            self.assertEqual(receipt["dispatch_phase"], "FETCH_0830")
            self.assertEqual([x[0] for x in exe.calls], ["ops.run_zsxq_hourly_delta"])
            exe.calls.clear()
            with patch.object(registry, "_refresh_opening_research_pool", side_effect=lambda _e, rq, result: {**result, "refresh_slot":rq.slot}), patch.object(registry, "_zsxq_pdf_post_success", side_effect=lambda _e, rq, result: {**result, "pdf_slot":rq.slot}):
                receipt = registry._zsxq_0830(exe, req("0833"))
        self.assertEqual([x[0] for x in exe.calls], ["ops.collect_hourly_research_input","ops.run_hourly_research"])
        self.assertEqual(receipt["dispatch_phase"], "AGGREGATE_0833")
        self.assertEqual(receipt["refresh_slot"], "0830")
        self.assertEqual(receipt["pdf_slot"], "0830")
        self.assertIn("--morning-aggregate", exe.calls[0][1])
        self.assertIn("0830", exe.calls[0][1])
        self.assertEqual(Path(exe.calls[0][2]["env"]["V3_SHARED_DATA_SOURCE_ROOT"]), APP/"v5_morning_shared")
        self.assertEqual(exe.shared_package_root, MOCK_ROOT / "untouched_hk_root")

    def test_03_existing_partial_materializer_stays_gated(self):
        with patch.object(registry, "_verified_partial_research_input", return_value=True), patch.object(registry, "WorkloadExecutionError", RuntimeError, create=True), patch.object(registry, "_refresh_opening_research_pool", side_effect=lambda _, req, result: result), patch.object(registry, "_zsxq_pdf_post_success", side_effect=lambda _, req, result: result):
            result = registry._zsxq_0830(Run(partial=True), req("0833"))
            self.assertEqual(result["hourly_artifact_status"], "PARTIAL_WITH_ROWS")
            with self.assertRaisesRegex(RuntimeError, "PARTIAL_MATERIALIZER_STATE_MISMATCH"):
                registry._zsxq_0830(Run(partial=True,bad_materialization=True), req("0833"))

    def test_04_publisher_only_uses_derived_child_and_roster(self):
        exe = Run()
        with patch.dict(os.environ, clear=False):
            os.environ.pop("V3_SHARED_A_SHARE_SECURITY_MASTER_ROOT", None)
            registry._morning_news_0830(exe, req("0830"))
            self.assertNotIn("V3_SHARED_A_SHARE_SECURITY_MASTER_ROOT", registry._morning_lane_environment("20261209")[1])
        _, _, kwargs = exe.calls[0]
        self.assertEqual(kwargs["cwd"], APP/"v5_morning_shared")
        self.assertEqual(Path(kwargs["env"]["V3_SHARED_A_SHARE_SECURITY_MASTER_ROOT"]), APP/"v5_morning_shared/identity")
        with patch.dict(os.environ, kwargs["env"]):
            from infrastructure.isolated_package_loader import load_isolated_package_module
            public = load_isolated_package_module(APP/"v5_morning_shared", package_directory="shared_data", module_leaf="public_morning_news", namespace_prefix="v128_test_morning")
            roster = public.load_shared_candidate_registry(MOCK_ROOT/"not_read",DATE)
        self.assertEqual((roster["expected_count"],roster["actual_count"],roster["signal_date"]),(5578,5578,"20261207"))

    def test_05_exact_original_ready_before_0833(self):
        snapshot={"morning_news":{}}
        clock=datetime(2026,12,7,8,33,5,tzinfo=CST)
        data=collector.bind_morning_news(snapshot,shared_root=SHARED_ORIGINAL,business_date=LEGACY_DATE,slot="0830",observed_at=clock)
        self.assertEqual(data["articles_count"],3)
        self.assertEqual(datetime.fromisoformat(data["source_binding"]["available_at"]).astimezone(CST).isoformat(),"2026-12-07T08:30:16.911038+08:00")
        with self.assertRaisesRegex(ValueError,"OUTSIDE_STAGE_WINDOW"):
            collector.bind_morning_news(snapshot,shared_root=SHARED_ORIGINAL,business_date=LEGACY_DATE,slot="0830",observed_at=clock.replace(minute=32))

    def test_06_valid_stages_and_attested_partial_deadlines(self):
        observation = when("083311")
        ordinary = source(partial=False)
        validate_hourly_stage_source(ordinary,trade_date=DATE,slot="0830",cutoff=observation,manifest_pit_cutoff=collector_source_cutoff(DATE,"0830"))
        validate_runner_point_in_time_source(ordinary,business_date=DATE,slot="0830",publication_available_at=observation)
        partial = source(partial=True)
        validate_hourly_stage_source(partial,trade_date=DATE,slot="0830",cutoff=observation,manifest_pit_cutoff=collector_source_cutoff(DATE,"0830"),morning_partial_attested_at=observation)
        validate_runner_point_in_time_source(partial,business_date=DATE,slot="0830",publication_available_at=observation)
        with self.assertRaisesRegex(ValueError,"point-in-time"):
            validate_runner_point_in_time_source(partial,business_date=DATE,slot="0830")
        with self.assertRaisesRegex(ValueError,"ROW_PIT"):
            validate_hourly_stage_source(partial,trade_date=DATE,slot="0830",cutoff=observation,manifest_pit_cutoff=collector_source_cutoff(DATE,"0830"))
        forged = deepcopy(partial)
        forged["source_manifest"]["zsxq_summary_sha256"] = "unbound"
        with self.assertRaisesRegex(ValueError,"PROVENANCE"):
            validate_runner_point_in_time_source(forged,business_date=DATE,slot="0830",publication_available_at=observation)
        late_event=deepcopy(partial)
        late_event["raw_items"][0]["raw_payload"]["published_at"]=when("083100").isoformat()
        with self.assertRaisesRegex(ValueError,"ROW_PIT"):
            validate_hourly_stage_source(late_event,trade_date=DATE,slot="0830",cutoff=observation,manifest_pit_cutoff=collector_source_cutoff(DATE,"0830"),morning_partial_attested_at=observation)
        late_row=deepcopy(partial)
        late_row["stock_research_timeline"][0]["last_checked_at"]=when("083130").isoformat()
        with self.assertRaisesRegex(ValueError,"point-in-time"):
            validate_runner_point_in_time_source(late_row,business_date=DATE,slot="0830",publication_available_at=observation)

    def test_07_physical_deadline_before_archive_or_attestation(self):
        MOCK_ROOT.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=MOCK_ROOT) as t:
            root=Path(t)
            path=root/"physical.json"
            for case in (when("091500"),when("091501"),when("083400").replace(day=9)):
                path.write_text(json.dumps(source(partial=False)),encoding="utf8")
                os.utime(path,(case.timestamp(),case.timestamp()))
                with self.assertRaisesRegex(ValueError,"PHYSICAL_PUBLICATION"):
                    runner.run_hourly_research_file(data_root=root,source=path,business_date=DATE,target_date=DATE,slot="0830",mode="LIVE")
            self.assertEqual(list(root.iterdir()),[path])

    def test_08_0900_binding_preserves_nonmorning_behavior(self):
        run=Run()
        self.assertIn("--morning-aggregate", registry._morning_lane_collect_binding(run,req("0900"))[0])
        value = source(partial=False,logical_slot="0900")
        validate_runner_point_in_time_source(value,business_date=DATE,slot="0900",publication_available_at=when("090030"))
        # Unmarked ordinary records retain the same existing slot validation.
        value["source_manifest"].pop("publication_time_basis")
        validate_runner_point_in_time_source(value,business_date=DATE,slot="0900",publication_available_at=when("090030"))

if __name__ == "__main__":
    unittest.main(verbosity=2)
