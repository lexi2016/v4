from datetime import timedelta
import os

from fastapi.testclient import TestClient

from test_v4_act032f_default_and_d1 import DAY as TARGET, PRIOR, binding
from test_v4_act032p_d1_chain import at, config, stage_d1
from test_v4_act032p_session_calendar import pinned_calendar
from v4_core.api.app import create_app
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_d1 import next_market_session_binding
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.workflow_owner import WorkflowOwner

RELEASE = "a" * 64


def _app(cfg):
    return create_app(config=cfg, default_ui_compat=True, runtime_identity={
        "status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(),
        "candidate_commit_sha": "b" * 40, "release_manifest_sha256": RELEASE,
        "started_at": f"{PRIOR}T00:00:01+08:00",
    })


def _statuses(client, day, pin):
    workflow = client.get("/api/v4/research/workbench/workflow-contract",
                          params={"source_date": day, "revision": pin})
    tasks = client.get("/api/v4/tasks/status", params={"date": day, "publication_id": pin})
    assert workflow.status_code == tasks.status_code == 200, (workflow.text, tasks.text)
    workflow, tasks = workflow.json(), tasks.json()
    assert len(workflow["rows"]) == len(tasks["slots"]) == 6
    assert workflow["task_runs"] == tasks["task_runs"]
    assert workflow["revision"] == tasks["publication_id"] == pin
    return workflow, tasks


def test_plan_apis_bind_actual_cross_day_prepared_d1_without_legacy_journal(capture_home, pinned_calendar, monkeypatch):
    cfg, observed = config(capture_home), at(PRIOR, "19:00")
    owner = WorkflowOwner(cfg)
    ledger = PlanLedger(cfg.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    authority = binding()
    authority["calendars"] = {
        "A": {**next_market_session_binding(PRIOR, "A", pinned_calendar), "source_sha256": "8" * 64},
        "HK": {**next_market_session_binding(PRIOR, "HK_CONNECT", pinned_calendar), "source_sha256": "9" * 64},
    }
    stage_d1(owner, TARGET, observed, authority)
    adapters = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: observed, ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: observed, release_sha256=RELEASE,
                              resolve_source=adapters.resolve_source, owners=adapters.tasks)
    outcome = dispatch.tick()["events"][f"{PRIOR}/fixed:1900:evening"]
    assert outcome["status"] == "PARTIAL"
    snapshot = owner.publications.manifests.active()
    record = owner.publications.read_pinned(snapshot, TARGET, "pool", "d1")
    assert record and not any(scope.startswith(PRIOR + "/") for scope in snapshot.references)

    def reject_old_journal(*_args, **_kwargs):
        raise AssertionError("PlanLedger projection must not open the old daily journal")

    monkeypatch.setattr("v4_core.api.routes_review.schedule_registrations", reject_old_journal)
    with TestClient(_app(cfg)) as client:
        workflow, tasks = _statuses(client, PRIOR, snapshot.publication_id)
    attempt = next(row for row in workflow["task_runs"] if row["event_key"] == "fixed:1900:evening")
    proof, = attempt["native_publication_evidence"]
    assert attempt["status"] == "PARTIAL" and proof["role"] == "PREPARED_D1" and proof["trade_date"] == TARGET
    assert proof["ref"] == f"native:pool/d1:{TARGET}:{record['publication_id']}"
    assert tasks["scheduler_observation"]["receipt_namespace"] == "plan_ledger"
    slot = next(row for row in workflow["rows"] if row["slot_id"] == attempt["display_slot"])
    assert slot["status"] == "PARTIAL" and slot["publication_bound_window_count"] == 1


def test_plan_same_pin_projects_read_only_observer_and_rejects_wrong_producer_role(capture_home, pinned_calendar):
    cfg, start = config(capture_home), at(PRIOR, "09:00")
    app = _app(cfg)
    ledger = PlanLedger(cfg.logs_dir / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    native = app.state.publication_index.native
    research = next(event for event in plan_for_date(PRIOR) if event.key == "fixed:0900:hourly_research")
    ledger.register(PRIOR, (research,), at=start)
    claim = ledger.claim(PRIOR, research.key, at=start, release_sha256=RELEASE)
    wrong = native.publish(PRIOR, "research", "1000", {"articles": [], **SAFE}, input_sha256="c" * 64,
                           observed_at=start.isoformat(), mode="NATURAL", run_id=claim["attempt_id"])
    old = native.manifests.active().publication_id
    ledger.complete(PRIOR, research.key, claim["attempt_id"], at=start + timedelta(seconds=1), status="DONE",
                    refs=[f"native:research/1000:{wrong['publication_id']}", f"native:composite:{old}"])
    before = at(PRIOR, "09:35")
    product = native.publish(PRIOR, "stage", "STAGE_0930_0935", {"markets": {}, **SAFE}, input_sha256="d" * 64,
                             observed_at=before.isoformat(), mode="NATURAL", run_id="stage-owner")
    observed = at(PRIOR, "09:37")
    adapters = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: observed, ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: observed, release_sha256=RELEASE,
                              resolve_source=adapters.resolve_source, owners=adapters.tasks)
    outcome = dispatch.tick()["events"][f"{PRIOR}/dynamic:opening_visibility:opening-stage"]
    assert outcome["status"] == "DONE"
    assert outcome["attempt_id"] != product["run_id"]
    latest = native.manifests.active().publication_id

    with TestClient(app) as client:
        workflow, _ = _statuses(client, PRIOR, latest)
        old_workflow, _ = _statuses(client, PRIOR, old)
    attempts = {row["event_key"]: row for row in workflow["task_runs"]}
    assert attempts[research.key]["status"] == "CANNOT_CONFIRM"
    observation = attempts["dynamic:opening_visibility:opening-stage"]
    assert observation["status"] == "DONE"
    assert observation["native_publication_evidence"] == [{
        "ref": f"native:stage/STAGE_0930_0935:{product['publication_id']}", "role": "OBSERVER", "trade_date": PRIOR,
    }]
    assert all(row["execution_ref"] is None for row in old_workflow["task_runs"])


def test_date_catalog_excludes_wechat_only_intake_day(tmp_path):
    cfg = config(tmp_path)
    app = _app(cfg)
    native = app.state.publication_index.native
    native.publish(PRIOR, "research", "wechat-stage-a", {"rows": [], **SAFE}, input_sha256="c" * 64,
                   observed_at=at(PRIOR, "10:00").isoformat(), mode="BACKFILL", run_id="corpus")
    native.publish(TARGET, "research", "0900", {"articles": [], **SAFE}, input_sha256="d" * 64,
                   observed_at=at(TARGET, "09:00").isoformat(), mode="BACKFILL", run_id="regular-research")
    with TestClient(app) as client:
        result = client.get("/api/v1/runs/date-list").json()
    assert result["research_dates"] == [TARGET.replace("-", "")]
    assert PRIOR.replace("-", "") not in result["dates"]
