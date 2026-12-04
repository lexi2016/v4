"""Controlled scheduler tests. Fixtures are never evidence of natural readiness."""
from datetime import timedelta
from dataclasses import replace

import pytest

from test_v4_act032p_d1_chain import PRIOR, TARGET, at as d1_at, binding, config, stage_d1, stage_drop
from test_v4_act032p_hk_windows import DAY, RELEASE, at, chain, staged_bars, staged_cache, write_original_tree
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar

from v4_core.contracts.workflows import SAFE
from v4_core.api.plan_status import read_plan_status
from v4_core.runner.hk_original_owner import stage_original
from v4_core.runner.native_d1 import PREPARED_MODE, next_market_session_binding
from v4_core.runner.plan import USER_DEFERRED_KEYS, plan_for_date, post_close_event
from v4_core.runner.plan_dispatch import PlanDispatcher, SourceDecision
from v4_core.runner.plan_dynamic_events import CalendarPlanEvents
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.workflow_owner import WorkflowOwner


def test_hk_visibility_follows_actual_writer_and_1800_fallback_reuses(chain, tmp_path):
    owner, bindings, run_fixed, now = chain
    old = tmp_path / "hk-owner"
    write_original_tree(old, staged_bars(), staged_cache())
    stage_original(old, bindings.config.base_dir, bindings.calendar, "1720", at("17:20:10"))
    assert run_fixed("hk_ingest")["state"] == "DONE"

    dispatch = PlanDispatcher(bindings.ledger, clock=lambda: now[0], release_sha256=RELEASE,
                              owners=bindings.tasks, resolve_source=bindings.resolve_source,
                              event_source=CalendarPlanEvents(bindings.calendar, dashboard_events=bindings.post_close_events))
    now[0] = at("17:21:00")
    assert f"{DAY}/dynamic:post_close:hk_cache_read" not in dispatch.tick()["events"]

    stage_original(old, bindings.config.base_dir, bindings.calendar, "1730", at("17:30:10"))
    assert run_fixed("hk_cache_write")["state"] == "DONE"
    current = owner.publications.read(DAY, "hk", "1730")
    now[0] = at("17:30:19")
    results = dispatch.tick()["events"]
    assert results[f"{DAY}/dynamic:post_close:hk_cache_read"]["status"] == "DONE"
    early = owner.publications.read(DAY, "hk", "1800")
    assert early["observed_at"] == now[0].isoformat()
    assert early["payload"]["row_count"] == 100
    assert early["payload"]["cache_sha256"] == current["payload"]["cache_sha256"]
    assert early["payload"]["writer_publication_id"] == current["publication_id"]
    assert f"{DAY}/dynamic:post_close:hk_cache_read" not in dispatch.tick()["events"]
    now[0] = at("18:00:10")
    status = dispatch.tick()["events"][f"{DAY}/fixed:1800:hk_cache_read"]
    assert status["status"] == "DONE"
    assert status["reason"] == "POST_CLOSE_DEPENDENCY_PRODUCT_ALREADY_CURRENT"
    assert owner.publications.read(DAY, "hk", "1800") == early
    active = owner.publications.manifests.active()
    view = read_plan_status(bindings.config.logs_dir, DAY, owner.publications, active, RELEASE)
    registrations = {row["workload_id"]: row for row in view["registrations"]}
    assert registrations["dynamic:post_close:hk_cache_read"]["native_publication_evidence"][0]["role"] == "PRODUCER"
    assert registrations["fixed:1800:hk_cache_read"]["native_publication_evidence"][0]["role"] == "POST_CLOSE_VERIFIED_REUSE"
    with bindings.ledger._edit(DAY) as events:
        events["dynamic:post_close:hk_cache_read"]["spec"]["condition_ref"] = "forged"
    broken = read_plan_status(bindings.config.logs_dir, DAY, owner.publications, active, RELEASE)
    forged = {row["workload_id"]: row for row in broken["registrations"]}
    assert forged["dynamic:post_close:hk_cache_read"]["status"] == "CANNOT_CONFIRM"
    assert forged["fixed:1800:hk_cache_read"]["status"] == "CANNOT_CONFIRM"


def test_d1_and_review_wait_for_exact_distinct_sources(capture_home, pinned_calendar):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    ledger = PlanLedger(cfg.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    now = [d1_at(PRIOR, "18:25")]
    bindings = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: now[0], ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: now[0], release_sha256=RELEASE,
                              owners=bindings.tasks, resolve_source=bindings.resolve_source,
                              event_source=CalendarPlanEvents(pinned_calendar, dashboard_events=bindings.post_close_events))
    for kind, slot, body, mode in (
        ("workbench", "daily", {"status": "PARTIAL", "schema": "v4.native_workbench_day.v1",
         "authority_panel": {field: "a" * 64 for field in ("sha256", "input_sha256", "generation")},
         "top200": [{"symbol": f"{i:06}.SZ"} for i in range(200)],
         "display_readiness": {"snapshot_status": "READY"}}, "RECOVERY"),
        ("hk", "1800", {"status": "READY", "row_count": 100, "source_date": PRIOR,
                        "target_date": TARGET}, "NATURAL"),
    ):
        owner.publications.publish(PRIOR, kind, slot, {**body, **SAFE}, observed_at=now[0].isoformat(),
                                   input_sha256="a" * 64, mode=mode, run_id="controlled-before-close-events")
    assert not any("/dynamic:post_close:" in key for key in dispatch.tick()["events"])
    authority = binding()
    authority["calendars"] = {
        "A": next_market_session_binding(PRIOR, "A", pinned_calendar),
        "HK": next_market_session_binding(PRIOR, "HK_CONNECT", pinned_calendar),
    }
    authority["calendars"]["A"]["source_sha256"] = "8" * 64
    authority["calendars"]["HK"]["source_sha256"] = "9" * 64
    source_at = d1_at(PRIOR, "18:26")
    stage_d1(owner, TARGET, source_at, authority)
    assert not any("/dynamic:post_close:" in key for key in dispatch.tick()["events"])
    now[0] = source_at
    result = dispatch.tick()["events"][f"{PRIOR}/dynamic:post_close:evening"]
    assert result["status"] == "PARTIAL"  # The test source intentionally has missing lanes.
    prepared = owner.publications.read(TARGET, "pool", "d1")
    assert prepared["execution_mode"] == PREPARED_MODE
    assert set(prepared["payload"]["pools"]) >= {"a_share_main_pool", "hk_connect_pool"}
    assert f"{PRIOR}/dynamic:post_close:review" not in dispatch.tick()["events"]

    now[0] += timedelta(seconds=20)
    stage_drop(owner, PRIOR, "review/close", {
        "observed_at": now[0].isoformat(), "source_timestamp": now[0].isoformat(),
        "review": {"trade_date": PRIOR, "status": "READY", **SAFE},
    })
    original = owner._verify_post_close_review
    forged_proof = ("b" * 64, TARGET, prepared["publication_id"], "c" * 64)
    with pytest.raises(ValueError, match="POST_CLOSE_REVIEW_DEPENDENCY_PIN_UNBOUND"):
        original(PRIOR, now[0], pinned_calendar, {"review/close": {"sha256": "c" * 64}}, forged_proof)
    result = dispatch.tick()["events"][f"{PRIOR}/dynamic:post_close:review"]
    review = owner.publications.read(PRIOR, "review", "close")
    assert result["status"] == "PARTIAL"
    assert review["execution_mode"] == "NATURAL" and review["observed_at"] == now[0].isoformat()
    assert review["payload"]["status"] == "PARTIAL"
    assert "POST_CLOSE_A_REVIEW_CARD_COMPONENTS_UNBOUND" in review["payload"]["cannot_confirm"]
    assert owner.publications.read(TARGET, "pool", "d1")["publication_id"] == prepared["publication_id"]


def test_fixed_fallback_does_not_claim_while_same_daily_event_runs(tmp_path):
    ledger = PlanLedger(tmp_path)
    now = at("17:59:58")
    with pytest.raises(ValueError, match="PLAN_POST_CLOSE_EVENT_UNBOUND"):
        post_close_event("hk_cache_read", now, "post-close:" + RELEASE, ())
    early = replace(post_close_event("hk_cache_read", at("17:49:59"), "post-close:" + RELEASE, ()),
                    scheduled_for=now, claim_before=at("18:00:00"))
    ledger.register(DAY, (*plan_for_date(DAY), early), at=now)
    claim = ledger.claim(DAY, early.key, at=now, release_sha256=RELEASE)
    assert claim is not None
    later = now + timedelta(seconds=6)
    assert ledger.claim(DAY, "fixed:1800:hk_cache_read", at=later, release_sha256=RELEASE) is None
    ledger.complete(DAY, early.key, claim["attempt_id"], at=later, status="FAILED", reason="NO_EARLY_SOURCE")
    assert ledger.claim(DAY, "fixed:1800:hk_cache_read", at=later, release_sha256=RELEASE) is not None


def test_manager_scheduler_defers_earlier_registered_plan_and_keeps_other_events(tmp_path):
    ledger = PlanLedger(tmp_path)
    now = at("15:59:59")
    events = [replace(event, recovery="DURABLE_INPUT") if event.key in USER_DEFERRED_KEYS else event
              for event in plan_for_date(DAY)]
    ledger.register(DAY, events, at=now)
    dispatch = PlanDispatcher(ledger, clock=lambda: now, release_sha256=RELEASE,
                              resolve_source=lambda *_: SourceDecision("BLOCKED", "TEST_ONLY"), owners={})
    dispatch.due()
    current = ledger.read(DAY)["events"]
    for key in USER_DEFERRED_KEYS:
        assert current[key]["state"] == "DEFERRED_USER"
        assert current[key]["history"][-1]["reason"] == "DEFERRED_BY_USER"
        assert not current[key]["attempts"]
    assert current["fixed:1610:a_daily_retry"]["state"] == "NOT_DUE"
