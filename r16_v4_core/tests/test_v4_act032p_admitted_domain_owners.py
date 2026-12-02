"""Scheduled exact-source bindings against an isolated synthetic evidence home."""

from datetime import datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest

from test_v4_act032h_native_workbench import DAY as CLOSE_DAY, _close_input
from test_v4_act032m_natural_chain import membership_payload, pool_publication
from test_v4_act032p_d1_chain import stage_drop
from test_v4_act032p_session_calendar import pinned_calendar
from v4_core.config import V4Config
from v4_core.contracts.workbench import CONTEXT_ROLE, ROLE as WORKBENCH_ROLE
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import collect_native_inputs
from v4_core.runner.native_source_capture import _SSE_PAGE, _SZSE_PAGE
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner


def _at(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}+08:00")


def _stage(owner, day, role, time, payload):
    observed = _at(day, time).isoformat()
    return stage_drop(owner, day, role, {**payload, "observed_at": observed, "source_timestamp": observed})


class Run:
    def __init__(self, home, calendar, now):
        self.cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
        self.owner = WorkflowOwner(self.cfg)
        self.ledger = PlanLedger(self.cfg.logs_dir / "plan_ledger")
        self.now = now
        bindings = NativePlanOwners(self.cfg, calendar=calendar, clock=lambda: self.now, ledger=self.ledger)
        self.dispatch = PlanDispatcher(self.ledger, clock=lambda: self.now, release_sha256="2" * 64,
                                       resolve_source=bindings.resolve_source, owners=bindings.tasks)

    def tick(self, clock, task=None):
        day = self.now.date().isoformat()
        self.now = _at(day, clock)
        reports = self.dispatch.tick()["events"]
        if task:
            return reports.get(f"{day}/fixed:{clock[:5].replace(':', '')}:{task}")
        return reports


@pytest.mark.parametrize("early", [True, False])
def test_1540_primary_and_1610_only_retry_of_exact_close(capture_home, pinned_calendar, early):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:39:59"))
    if early:
        pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:39:55", _close_input())
        admitted = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
        assert admitted["admission"] != "NOT_RUN"
    first = run.tick("15:40:00", "a_daily_primary")
    initial = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    if early:
        assert first["status"] == "PARTIAL"
        assert initial["execution_mode"] == "NATURAL"
        assert initial["observed_at"] == _at(CLOSE_DAY, "15:40:00").isoformat()
        assert initial["run_id"].endswith("-workbench-daily")
        assert f"native:workbench/daily:{initial['publication_id']}" in first["refs"]
    else:
        assert first["status"] == "WAITING_INPUT"
        assert initial is None
        _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "16:09:59", _close_input())
    reports = run.tick("16:10:00")
    retry = reports[f"{CLOSE_DAY}/fixed:1610:a_daily_retry"]
    manager = reports[f"{CLOSE_DAY}/fixed:1610:manager_workbench"]
    final = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    assert retry["status"] == "DONE"
    assert "manager" not in retry["reason"]
    assert manager["status"] == "WAITING_INPUT"  # Separate due input, independent of A-close success.
    if early:
        assert final["publication_id"] == initial["publication_id"]
        assert final["run_id"] == initial["run_id"]
    else:
        assert final["observed_at"] == _at(CLOSE_DAY, "16:10:00").isoformat()
        assert final["run_id"].endswith("-workbench-daily")
    assert f"native:workbench/daily:{final['publication_id']}" in retry["refs"]
    assert run.tick("16:10:01", "a_daily_retry") is None


def test_1610_manager_publishes_while_primary_lease_remains_running(capture_home, pinned_calendar):
    day, previous = "2026-12-02", "2026-12-01"
    run = Run(capture_home, pinned_calendar, _at(day, "15:40:00"))
    run.ledger.register(day, plan_for_date(day), at=run.now)
    primary_key = "fixed:1540:a_daily_primary"
    primary = run.ledger.claim(day, primary_key, at=run.now, release_sha256="2" * 64, lease_seconds=2400)
    assert primary is not None

    pool = pool_publication(capture_home)
    native = run.owner.publications
    execution = {"observed_at": _at(day, "08:00:05").isoformat(), "mode": "NATURAL"}
    authority = native.publish(day, "announcements", "connect-membership", membership_payload(day=day),
        input_sha256="b" * 64, run_id="membership-fixture", **execution)
    start = (datetime.fromisoformat(previous) - timedelta(days=120)).date().isoformat()
    sessions = pinned_calendar.session_window("HK", start, previous)[-61:]
    hk = native.publish(day, "workbench", "hk-daily", {
        "source_date": previous, "observation_date": day, "source_pool_publication_id": pool["publication_id"],
        "calendar": {"sessions": sessions, "sha256": pinned_calendar.sha256},
        "scope": {"00001.HK": "样本"}, "history": {}, "window_gaps": {},
    }, input_sha256="c" * 64, run_id="history-fixture", **execution)
    _stage(run.owner, day, "manager/workbench-research", "16:09:50", {
        "schema": "v4.native_workbench_manager_input.v1", "cutoff_at": _at(day, "16:10:00").isoformat(),
        "hk_history_publication_id": hk["publication_id"], "membership_publication_id": authority["publication_id"],
    })

    reports = run.tick("16:10:00")
    retry_key, manager_key = "fixed:1610:a_daily_retry", "fixed:1610:manager_workbench"
    assert reports[f"{day}/{retry_key}"]["status"] == "WAITING_INPUT"
    manager = reports[f"{day}/{manager_key}"]
    assert manager["status"] == "PARTIAL"  # The model-only source cannot prove full universe coverage.
    record = native.read(day, "manager", "workbench-research")
    assert record["payload"]["lanes"]["hk_core"]["count"] == 100
    assert record["run_id"] == f"{manager['attempt_id']}-manager-workbench-research"
    assert f"native:manager/workbench-research:{record['publication_id']}" in manager["refs"]
    assert run.ledger.read(day)["events"][primary_key]["state"] == "RUNNING"
    assert run.tick("16:10:01", "manager_workbench") is None
    assert len(run.ledger.read(day)["events"][manager_key]["attempts"]) == 1
    assert native.read(day, "manager", "workbench-research")["publication_id"] == record["publication_id"]


def test_opening_slots_publish_exact_admitted_membership_and_partial_context(capture_home, pinned_calendar):
    day, previous = "2026-12-02", "2026-12-01"
    run = Run(capture_home, pinned_calendar, _at(day, "08:00:00"))
    membership = membership_payload(day=day)
    urls = {"SSE": _SSE_PAGE + "&pageHelp.pageNo=1&pageHelp.beginPage=1&pageHelp.endPage=1",
            "SZSE": _SZSE_PAGE + "&PAGENO=1"}
    for provider, source in membership["providers"].items():
        source["source_pages"] = [{"url": urls[provider], "sha256": "3" * 64, "rows": source["record_count"]}]
    _stage(run.owner, day, "announcements/connect-membership", "08:00:00", membership)
    morning = run.tick("08:00:00", "preopen_market_inputs")
    assert morning["status"] == "PARTIAL"
    assert any(ref.startswith("native:announcements/connect-membership:") for ref in morning["refs"])
    assert "workbench/hk-daily:NATIVE_DOMAIN_EXACT_INPUT_UNAVAILABLE" in morning["reason"]
    assert run.owner.publications.read(day, "announcements", "connect-membership")["payload"]["status"] == "READY"

    workbench_sha = "b" * 64
    run.owner.publications.publish(previous, "workbench", "daily", {"observation_date": day},
        input_sha256=workbench_sha, observed_at=_at(previous, "19:00:00").isoformat(),
        mode="NATURAL", run_id="prior-workbench")
    recorded = _at(day, "08:30:00")
    blob = json_bytes({"chart": {"result": [{"meta": {
        "symbol": "^N225", "exchangeTimezoneName": "Asia/Tokyo",
        "regularMarketTime": int(recorded.astimezone(ZoneInfo("Asia/Tokyo")).timestamp()),
        "regularMarketPrice": 110, "chartPreviousClose": 100,
    }}]}})
    sha = sha256(blob).hexdigest()
    folder = run.owner.inputs / day / "staged"
    (folder / f"{sha}.json").write_bytes(blob)
    context = {"schema": "v4.native_workbench_market_context_input.v1", "source_date": previous,
               "workbench_input_sha256": workbench_sha, "RESEARCH_ONLY": True,
               "asia": {"^N225": {"path": f"{sha}.json", "sha256": sha, "recorded_at": recorded.isoformat(),
                                "source_url": "https://query1.finance.yahoo.com/v8/finance/chart/%5EN225"}}}
    _stage(run.owner, day, CONTEXT_ROLE, "08:30:00", context)
    opening = run.tick("08:30:00", "preopen_market_context")
    assert opening["status"] == "PARTIAL"
    assert any(ref.startswith("native:workbench/market-context:") for ref in opening["refs"])
    view = run.owner.publications.read(day, "workbench", "market-context")
    assert view["payload"]["asia"]["^N225"]["value"] == 110
    assert view["payload"].get("us_benchmarks") is None


def test_intraday_review_never_promotes_empty_capture_and_manager_keeps_own_run(capture_home, pinned_calendar):
    day = "2026-12-02"
    run = Run(capture_home, pinned_calendar, _at(day, "11:30:00"))
    _stage(run.owner, day, "review/1130", "11:29:50", {
        "review": {"trade_date": day, "status": "READY", **SAFE},
    })
    review = run.tick("11:30:00", "native_workflow")
    assert review["status"] == "PARTIAL"
    assert review["reason"] == "review/1130:NATIVE_DOMAIN_PRODUCT_PARTIAL"
    assert any(ref.startswith("native:review/1130:") for ref in review["refs"])

    _stage(run.owner, day, "manager/1630", "16:29:50", {
        "lanes": {"hk_core": {"status": "READY", "rows": [{"symbol": "00123.HK", "name": "资料样本"}]}},
    })
    manager = run.tick("16:30:00", "native_workflow")
    assert manager["status"] == "PARTIAL"
    assert any(ref.startswith("native:manager/1630:") for ref in manager["refs"])
    manager_record = run.owner.publications.read(day, "manager", "1630")
    assert manager_record["run_id"].endswith("-manager-1630")
    assert manager_record["payload"]["lanes"]["hk_core"]["count"] == 1
    review_record = run.owner.publications.read(day, "review", "1130")
    assert review_record["run_id"].endswith("-review-1130")
    assert review_record["run_id"] != manager_record["run_id"]
