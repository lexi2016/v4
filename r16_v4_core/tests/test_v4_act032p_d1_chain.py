from datetime import datetime, timedelta
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from test_v4_act032f_default_and_d1 import AVAILABLE, DAY as TARGET, PRIOR, binding
from test_v4_act032o_preopen_stage7 import ROLE, SOURCE as STAGE_DAY, TARGET as CARRY_TARGET, _admit_stage
from test_v4_act032p_session_calendar import pinned_calendar

from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA
from v4_core.runner.native_d1 import PREPARED_MODE, authority_bound_prior, next_market_session_binding, stage7_supplement
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import CaptureEvidence, PlanLedger, RecoveryInput
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import WriterBusy, json_bytes, writer_lease
from v4_core.runner.workflow_owner import WorkflowOwner


RELEASE = "a" * 64


def at(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}:00+08:00")


def config(home):
    return V4Config.from_env(home, api_port=18874, enable_native_workflows=True)


def stage_drop(owner, day, role, fields):
    staged = owner.inputs / day / "staged"
    staged.mkdir(parents=True, exist_ok=True)
    raw = json_bytes({"trade_date": day, "role": role, "capture_mode": REAL_CAPTURE, **fields, **SAFE})
    digest = sha256(raw).hexdigest()
    name = f"{digest}.json"
    (staged / name).write_bytes(raw)
    index = json_bytes({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                        "capture_owner": "isolated-test-original", "sources": {role: {"path": name, "sha256": digest}},
                        **SAFE})
    pin = sha256(index).hexdigest()
    (staged / f"{pin}.json").write_bytes(index)
    return pin


def stage_d1(owner, day, observed, authority):
    return stage_drop(owner, day, "pool/d1", {"d1_preparation": True, "observed_at": observed.isoformat(),
                      "source_timestamp": AVAILABLE, "native_d1_inputs": authority})


def admit_d1(owner, day, observed, authority):
    role = "pool/d1"
    raw = json_bytes({"trade_date": day, "role": role, "capture_mode": REAL_CAPTURE, "d1_preparation": True,
                      "observed_at": observed.isoformat(), "source_timestamp": AVAILABLE,
                      "native_d1_inputs": authority, **SAFE})
    digest = sha256(raw).hexdigest()
    relative = f"inbox/payloads/{digest}.json"
    payload = owner.inputs / day / relative
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_bytes(raw)
    drop = json_bytes({"schema": "v4.native_workflow_input_drop.v1", "trade_date": day,
                       "exported_at": observed.isoformat(), "capture_owner": "isolated-test-original",
                       "sources": {role: {"path": relative, "sha256": digest}}, **SAFE})
    pin = sha256(drop).hexdigest()
    (owner.inputs / day / "inbox" / f"{pin}.json").write_bytes(drop)
    return owner.admit_input_drop(day, pin, asof=observed, prepare_d1=True)


def test_actual_owner_evening_review_formal_delivery_freeze(capture_home, pinned_calendar):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    asof = [at(PRIOR, "19:00")]
    ledger = PlanLedger(cfg.data_dir / "plan-fixture")
    authority = binding()
    authority["calendars"] = {
        "A": next_market_session_binding(PRIOR, "A", pinned_calendar),
        "HK": next_market_session_binding(PRIOR, "HK_CONNECT", pinned_calendar),
    }
    authority["calendars"]["A"]["source_sha256"] = "8" * 64
    authority["calendars"]["HK"]["source_sha256"] = "9" * 64
    pin = stage_d1(owner, TARGET, asof[0], authority)
    assert owner.source_digest(TARGET, "pool/d1", asof=asof[0]) is None
    assert owner.publications.read(TARGET, "pool", "d1") is None
    bindings = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: asof[0], ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: asof[0], release_sha256=RELEASE,
                              resolve_source=bindings.resolve_source, owners=bindings.tasks)
    initial = dispatch.tick()["events"][f"{PRIOR}/fixed:1900:evening"]
    base = owner.publications.read(TARGET, "pool", "d1")
    assert initial["status"] == "PARTIAL"
    assert base["execution_mode"] == PREPARED_MODE and base["payload"]["calendar_sha256"] == pinned_calendar.sha256
    assert base["payload"]["owner_source_generation"] == 1
    assert owner._manifest_data(TARGET)["d1_source_versions"][0]["drop_sha256"] == base["payload"]["owner_drop_sha256"]
    assert set(base["payload"]["pools"]) >= {"a_share_main_pool", "hk_connect_pool"}
    for name, expected in (("a_share_main_pool", "8"), ("hk_connect_pool", "9")):
        assert base["payload"]["pools"][name]["source_binding"]["calendar_sha256"] == expected * 64
    assert f"native:pool/d1:{TARGET}:{base['publication_id']}" in initial["refs"]
    assert f"staged:pool/d1:{TARGET}:{pin}:{base['payload']['owner_source_sha256']}" in initial["refs"]

    asof[0] = at(PRIOR, "21:15")
    stage_drop(owner, PRIOR, "review/close", {
        "observed_at": asof[0].isoformat(), "source_timestamp": asof[0].isoformat(),
        "review": {"trade_date": PRIOR, "status": "READY", **SAFE},
    })
    closing = dispatch.tick()["events"][f"{PRIOR}/fixed:2115:review"]
    review = owner.publications.read(PRIOR, "review", "close")
    base = owner.publications.read(TARGET, "pool", "d1")
    assert review["execution_mode"] == "NATURAL" and review["publication_id"] != base["publication_id"]
    assert closing["status"] == "PARTIAL"
    assert f"native:review/close:{PRIOR}:{review['publication_id']}" in closing["refs"]
    assert f"native:pool/d1:{TARGET}:{base['publication_id']}" in closing["refs"]

    asof[0] = at(TARGET, "08:10")
    delivery = dispatch.tick()["events"][f"{TARGET}/fixed:0810:formal_preopen_publish"]
    assert delivery["status"] == "PARTIAL"
    formal = owner.publications.read(TARGET, "preopen", "0810")
    assert formal["payload"]["refs"]["d1"] == base["publication_id"]
    assert formal["payload"]["refs"][f"review/{PRIOR}"] == review["publication_id"]
    assert set(formal["payload"]["lane_counts"]) >= {"a_share_main_pool", "hk_connect_pool"}
    assert "PREOPEN_MARKET_CONTEXT_UNBOUND" in formal["payload"]["cannot_confirm"]
    assert owner.product_status(formal) == "PARTIAL"

    asof[0] = at(TARGET, "08:50")
    freeze = dispatch.tick()["events"][f"{TARGET}/fixed:0850:preopen_pool_freeze"]
    frozen = owner.publications.read(TARGET, "preopen", "0850")
    assert freeze["status"] == "PARTIAL"
    assert frozen["payload"]["refs"]["d1"] == base["publication_id"]
    assert frozen["payload"]["refs"]["formal_delivery"] == formal["publication_id"]
    assert frozen["publication_id"] != formal["publication_id"]


def test_archived_calendar_pin_does_not_override_a_real_intervening_session(pinned_calendar):
    claimed = {"prior_session": "2026-11-30", "target_date": "2026-12-02", "source_sha256": "8" * 64,
               "sessions": [{"trade_date": "2026-11-30", "is_session": True},
                            {"trade_date": "2026-12-01", "is_session": False},
                            {"trade_date": "2026-12-02", "is_session": True}]}
    with pytest.raises(ValueError, match="D1_MARKET_CALENDAR_SESSION_MISMATCH"):
        authority_bound_prior("2026-12-02", "A", claimed, pinned_calendar)


def test_late_d1_worker_extends_owner_generation_and_keeps_verified_lanes(capture_home, pinned_calendar):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    decision = [at(PRIOR, "19:00")]
    ledger = PlanLedger(cfg.logs_dir / "d1-generations")
    original = binding()
    original["calendars"] = {key: {**next_market_session_binding(PRIOR, market, pinned_calendar),
                                    "source_sha256": proof * 64}
                             for key, market, proof in (("A", "A", "8"), ("HK", "HK_CONNECT", "9"))}
    evening = deepcopy(original)
    evening["lanes"].pop("hk_connect_pool")
    stage_d1(owner, TARGET, decision[0], evening)
    # This candidate is already present in the isolated intake but cannot be consumed at 19:00.
    late = deepcopy(original)
    late["lanes"].pop("a_share_main_pool")
    stage_d1(owner, TARGET, at(PRIOR, "21:58"), late)
    adapters = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: decision[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: decision[0], release_sha256=RELEASE,
                            resolve_source=adapters.resolve_source, owners=adapters.tasks)
    first = worker.tick()["events"][f"{PRIOR}/fixed:1900:evening"]
    before = owner.publications.read(TARGET, "pool", "d1")
    assert f"native:pool/d1:{TARGET}:{before['publication_id']}" in first["refs"]
    assert "hk_connect_pool" not in before["payload"]["pools"]

    decision[0] = at(PRIOR, "22:00")
    # The later staged owner generation adds HK and preserves the independently verified A lane.
    refreshed = worker.tick()["events"][f"{PRIOR}/fixed:2200:d1_late_refresh"]
    after = owner.publications.read(TARGET, "pool", "d1")
    assert after["payload"]["owner_source_generation"] == 2
    assert f"native:pool/d1:{TARGET}:{after['publication_id']}" in refreshed["refs"]
    assert after["publication_id"] != before["publication_id"]
    assert after["payload"]["owner_drop_sha256"] == owner._manifest_data(TARGET)["d1_source_versions"][1]["drop_sha256"]
    assert after["payload"]["retained_lane_publications"]["a_share_main_pool"] == before["publication_id"]
    assert after["payload"]["pools"]["a_share_main_pool"] == before["payload"]["pools"]["a_share_main_pool"]
    assert len(after["payload"]["pools"]["hk_connect_pool"]["rows"]) == 100
    cutoff = at(PRIOR, "21:15")
    assert owner.source_digest(TARGET, "pool/d1", asof=cutoff) == before["payload"]["owner_source_sha256"]
    assert owner._available_overnight_product(TARGET, "pool", "d1", cutoff) == before
    with pytest.raises(ValueError, match="SOURCE_GENERATION_SUPERSEDED"):
        owner.prepare_d1(TARGET, asof=cutoff, calendar=pinned_calendar)
    with pytest.raises(ValueError, match="PUBLICATION_GENERATION_CONFLICT"):
        owner.prepare_d1(TARGET, asof=decision[0])
    with writer_lease(owner.inputs / TARGET, cfg.logs_dir, "isolated-shared-admission"):
        with pytest.raises(WriterBusy):
            owner.prepare_d1(TARGET, asof=decision[0], calendar=pinned_calendar)
    assert owner.publications.read(TARGET, "pool", "d1") == after

    decision[0] = at(PRIOR, "23:00")
    unchanged = worker.tick()["events"][f"{PRIOR}/fixed:2300:d1_late_refresh"]
    assert f"native:pool/d1:{TARGET}:{after['publication_id']}" in unchanged["refs"]
    decision[0] = at(TARGET, "06:30")
    cross_check = worker.tick()["events"][f"{TARGET}/fixed:0630:preopen_cross_check"]
    qualified = owner.publications.read(TARGET, "preopen", "0630")
    assert cross_check["status"] == "PARTIAL" and qualified["payload"]["refs"]["d1"] == after["publication_id"]
    decision[0] = at(TARGET, "08:10")
    worker.tick()
    delivery = owner.publications.read(TARGET, "preopen", "0810")
    assert delivery["payload"]["refs"]["d1"] == after["publication_id"]
    assert delivery["payload"]["refs"]["overnight_0630"] == qualified["publication_id"]


def test_next_morning_source_is_admitted_at_real_clock_and_freeze_keeps_exact_delivery(capture_home, pinned_calendar):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    ledger = PlanLedger(cfg.logs_dir / "d1-next-morning")
    clock = [at(PRIOR, "19:00")]
    adapters = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: clock[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: clock[0], release_sha256=RELEASE,
                            resolve_source=adapters.resolve_source, owners=adapters.tasks)
    original = binding()
    original["calendars"] = {side: {**next_market_session_binding(PRIOR, market, pinned_calendar),
                                      "source_sha256": token * 64}
                             for side, market, token in (("A", "A", "8"), ("HK", "HK_CONNECT", "9"))}
    evening = deepcopy(original)
    evening["lanes"].pop("hk_connect_pool")
    morning = deepcopy(original)
    morning["lanes"].pop("a_share_main_pool")
    stage_d1(owner, TARGET, clock[0], evening)
    worker.tick()
    previous = owner.publications.read(TARGET, "pool", "d1")
    assert previous["payload"]["owner_source_generation"] == 1
    for slot, label in (("01:00", "0100"), ("02:00", "0200")):
        clock[0] = at(TARGET, slot)
        worker.tick()
        assert owner.publications.read(TARGET, "preopen", label)["payload"]["refs"]["d1"] == previous["publication_id"]

    original_arrived = at(TARGET, "06:29")
    morning_pin = stage_d1(owner, TARGET, original_arrived, morning)
    clock[0] = at(TARGET, "06:30") + timedelta(seconds=16)
    event = worker.tick()["events"][f"{TARGET}/fixed:0630:preopen_cross_check"]
    refreshed = owner.publications.read(TARGET, "pool", "d1")
    data = refreshed["payload"]
    assert refreshed["observed_at"] == clock[0].isoformat()
    assert data["owner_source_observed_at"] == original_arrived.isoformat()
    assert data["owner_source_admitted_at"] == clock[0].isoformat()
    assert data["target_date"] == TARGET
    assert data["owner_source_generation"] == 2
    assert data["prior_d1_publication_id"] == previous["publication_id"]
    assert {lane["source_binding"]["signal_date"] for lane in data["pools"].values()} == {PRIOR}
    assert event["refs"][-1] == f"staged:pool/d1:{TARGET}:{morning_pin}:{data['owner_source_sha256']}"
    assert owner._available_overnight_product(TARGET, "pool", "d1", at(TARGET, "06:30")) == previous
    summary = owner.publications.read(TARGET, "preopen", "0630")
    assert set(summary["payload"]["refs"]) >= {"0100", "0200", "d1"}
    assert summary["payload"]["refs"]["d1"] == refreshed["publication_id"]

    clock[0] = at(TARGET, "08:10")
    worker.tick()
    delivery = owner.publications.read(TARGET, "preopen", "0810")
    assert delivery["payload"]["refs"]["d1"] == refreshed["publication_id"]
    assert delivery["payload"]["refs"]["overnight_0630"] == summary["publication_id"]
    stage_d1(owner, TARGET, at(TARGET, "08:11"), original)
    clock[0] = at(TARGET, "08:50")
    worker.tick()
    frozen = owner.publications.read(TARGET, "preopen", "0850")["payload"]["refs"]
    assert frozen["formal_delivery"] == delivery["publication_id"]
    assert frozen["d1"] == refreshed["publication_id"]
    assert owner.publications.read(TARGET, "pool", "d1") == refreshed
    assert len(owner._manifest_data(TARGET)["d1_source_versions"]) == 2


def test_conflicting_staged_d1_generations_leave_the_previous_owner_product_intact(capture_home, pinned_calendar):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    decision = [at(PRIOR, "19:00")]
    ledger = PlanLedger(cfg.logs_dir / "d1-conflict")
    original = binding()
    original["calendars"] = {key: next_market_session_binding(PRIOR, market, pinned_calendar)
                             for key, market in (("A", "A"), ("HK", "HK_CONNECT"))}
    stage_d1(owner, TARGET, decision[0], original)
    adapters = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: decision[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: decision[0], release_sha256=RELEASE,
                            resolve_source=adapters.resolve_source, owners=adapters.tasks)
    worker.tick()
    before = owner.publications.manifests.active().publication_id
    source_before = owner._manifest_data(TARGET)
    for when in ("21:55", "21:58"):
        stage_d1(owner, TARGET, at(PRIOR, when), original)
    decision[0] = at(PRIOR, "22:00")
    failed = worker.tick()["events"][f"{PRIOR}/fixed:2200:d1_late_refresh"]
    assert failed["status"] == "FAILED" and "D1_STAGED_GENERATION_AMBIGUOUS" in failed["reason"]
    assert owner.publications.manifests.active().publication_id == before
    assert owner._manifest_data(TARGET) == source_before


def test_holiday_split_and_unbound_pool_is_not_manufactured(capture_home, pinned_calendar):
    cfg = config(capture_home)
    day = "2026-12-24"
    now = at(day, "19:00")
    ledger = PlanLedger(cfg.data_dir / "plan-fixture")
    bindings = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: now, ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: now, release_sha256=RELEASE,
                              resolve_source=bindings.resolve_source, owners=bindings.tasks)
    key = "fixed:1900:evening"
    run = dispatch.tick()["events"][f"{day}/{key}"]
    assert run["status"] == "FAILED"
    scopes = ledger.read(day)["events"][key]["attempts"][0]["session_scopes"]
    assert scopes == [
        {"market": "A", "source_session": day, "observation_date": "2026-12-25"},
        {"market": "HK_CONNECT", "source_session": day, "observation_date": "2026-12-28"},
    ]
    assert not WorkflowOwner(cfg).publications.dates_for("pool", "d1")


@pytest.mark.parametrize(("case", "recover"), [("complete", False), ("complete", True), ("snapshot", False), ("late_raw", False)])
def test_stage7_carry_is_independent_uses_original_and_preserves_main(capture_home, pinned_calendar, case, recover):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    source_sha = _admit_stage(owner, "complete" if case == "late_raw" else case)
    hidden = None
    if case == "late_raw":
        receipt, = (owner.inputs / STAGE_DAY / "raw").glob("runs/*/*/*/receipt.json")
        hidden = receipt.with_name("receipt-after-window.json")
        receipt.rename(hidden)
    asof = [at(STAGE_DAY, "15:00")]
    ledger = PlanLedger(cfg.data_dir / "plan-fixture")
    ledger.register(STAGE_DAY, plan_for_date(STAGE_DAY), at=asof[0])
    primary = "fixed:1500:main_stage7"
    attempt = ledger.claim(STAGE_DAY, primary, at=asof[0], release_sha256=RELEASE)
    published_at = datetime.fromisoformat(f"{STAGE_DAY}T15:00:56+08:00")
    output = owner.run_date(STAGE_DAY, asof=published_at, scheduled_for=asof[0], mode="NATURAL",
                            run_id=attempt["attempt_id"], roles=frozenset({ROLE}), defer_stage7_carry=True)
    record = owner.publications.read(STAGE_DAY, "stage", "STAGE_1445_1500")
    assert output["publications"][0]["publication_id"] == record["publication_id"]
    primary_status = "DONE" if owner.product_status(record) in {"READY", "READY_EMPTY"} else "PARTIAL"
    ledger.complete(STAGE_DAY, primary, attempt["attempt_id"], at=published_at, status=primary_status,
                    refs=(f"native:{ROLE}:{record['publication_id']}",),
                    capture=CaptureEvidence(source_sha, at(STAGE_DAY, "14:59")))
    assert owner.publications.read(CARRY_TARGET, "pool", "d1_stage7") is None

    asof[0] = at(STAGE_DAY, "15:05" if recover else "15:02")
    bindings = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: asof[0], ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: asof[0], release_sha256=RELEASE,
                              resolve_source=bindings.resolve_source, owners=bindings.tasks)
    carry_key = "dynamic:stage7_carry:close-stage"
    if recover:
        ledger.reconcile(STAGE_DAY, at=asof[0])
        ledger.recover(STAGE_DAY, carry_key, at=asof[0], evidence=RecoveryInput(
            STAGE_DAY, carry_key, record["publication_id"], asof[0]))
    carry = dispatch.tick()["events"][f"{STAGE_DAY}/{carry_key}"]
    if hidden is not None:
        assert carry["status"] == "FAILED"
        assert owner.publications.read(CARRY_TARGET, "pool", "d1_stage7") is None
        hidden.rename(receipt)
        asof[0] = at(STAGE_DAY, "15:05")
        ledger.recover(STAGE_DAY, carry_key, at=asof[0], evidence=RecoveryInput(
            STAGE_DAY, carry_key, sha256(receipt.read_bytes()).hexdigest(), asof[0]))
        carry = dispatch.tick()["events"][f"{STAGE_DAY}/{carry_key}"]
    assert ledger.read(STAGE_DAY)["events"][primary]["state"] == primary_status
    assert carry["execution_mode"] == ("RECOVERY" if recover or hidden is not None else "NATURAL")
    assert owner.publications.read(STAGE_DAY, "stage", "STAGE_1445_1500") == record
    if case == "snapshot":
        assert carry["status"] == "FAILED"
        assert owner.publications.read(CARRY_TARGET, "pool", "d1_stage7") is None
    else:
        assert carry["status"] == "DONE"
        saved = owner.publications.read(CARRY_TARGET, "pool", "d1_stage7")
        assert saved["execution_mode"] == PREPARED_MODE
        assert saved["payload"]["stage_publication_id"] == record["publication_id"]
        if hidden is not None:
            base = {"trade_date": CARRY_TARGET, "execution_mode": PREPARED_MODE, "payload": {"pools": {}}}
            assert stage7_supplement(base, saved, cutoff=at(STAGE_DAY, "15:04")) is None
            assert stage7_supplement(base, saved, cutoff=at(STAGE_DAY, "15:05")) is not None
        rerun = owner.carry_stage7(STAGE_DAY, stage_publication_id=record["publication_id"],
                                   asof=at(STAGE_DAY, "17:00"), calendar=pinned_calendar)
        assert rerun["publication_id"] == saved["publication_id"]
    with pytest.raises(ValueError, match="TARGET_FREEZE_PASSED"):
        owner.carry_stage7(STAGE_DAY, stage_publication_id=record["publication_id"],
                            asof=at(CARRY_TARGET, "09:25"), calendar=pinned_calendar)


def test_stage7_native_scope_denial_reaches_ledger_and_never_executes(capture_home, pinned_calendar):
    day = "2026-12-04"
    now = at(day, "15:00")
    cfg = config(capture_home)
    ledger = PlanLedger(cfg.data_dir / "missing-stage7-role")
    ledger.register(day, plan_for_date(day), at=now)

    def require_scope(cfg_arg, day_arg, *, roles):
        assert cfg_arg is cfg and day_arg == day and roles == {ROLE}
        raise ValueError("CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED")

    def fail_owner(*args, **kwargs):
        pytest.fail("the ungranted close stage must never execute")

    bindings = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: now,
                               require_scope=require_scope, ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: now, release_sha256=RELEASE,
                              resolve_source=bindings.resolve_source, owners={"main_stage7": fail_owner})
    dispatch.tick()
    entry = ledger.read(day)["events"]["fixed:1500:main_stage7"]
    assert entry["state"] == "FAILED"
    assert entry["attempts"][-1]["reason"] == "BLOCKED:CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"
    assert entry["attempts"][-1]["session_scopes"] == []
    assert entry["attempts"][-1]["refs"] == []


@pytest.mark.parametrize("source_kind", ["complete", "snapshot"])
def test_stage7_dispatch_binds_primary_and_exact_independent_carry(capture_home, pinned_calendar, source_kind):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    source_sha = _admit_stage(owner, source_kind)
    start = at(STAGE_DAY, "15:00")
    now = [start + timedelta(seconds=56)]
    ledger = PlanLedger(cfg.data_dir / "stage7-replay")
    ledger.register(STAGE_DAY, plan_for_date(STAGE_DAY), at=start)

    def admitted_stage(config, scheduled, asof, *, requested_roles, **options):
        assert scheduled == start and asof == now[0] and requested_roles == {ROLE}
        return {"new_capture_verified": True, "sources": {
            ROLE: {"sha256": source_sha, "source_timestamp": at(STAGE_DAY, "14:59").isoformat()},
        }}

    bindings = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: now[0],
                               admit=admitted_stage, ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: now[0], release_sha256=RELEASE,
                              resolve_source=bindings.resolve_source, owners={
                                  "main_stage7": bindings.execute, "stage7_carry": bindings.carry_stage7,
                              })
    dispatch.tick()
    primary = ledger.read(STAGE_DAY)["events"]["fixed:1500:main_stage7"]
    assert primary["state"] in {"DONE", "PARTIAL"}
    record = owner.publications.read(STAGE_DAY, "stage", "STAGE_1445_1500")
    assert record["input_sha256"] == source_sha
    assert bindings._stage7_primary_pin(STAGE_DAY) == record["publication_id"]
    assert owner.publications.read(CARRY_TARGET, "pool", "d1_stage7") is None

    now[0] = at(STAGE_DAY, "15:02")
    dispatch.tick()
    carry = ledger.read(STAGE_DAY)["events"]["dynamic:stage7_carry:close-stage"]
    if source_kind == "complete":
        assert carry["state"] == "DONE"
        product = owner.publications.read(CARRY_TARGET, "pool", "d1_stage7")
        assert product["execution_mode"] == PREPARED_MODE
        assert product["payload"]["stage_publication_id"] == record["publication_id"]
    else:
        assert carry["state"] == "FAILED"
        assert carry["attempts"][-1]["reason"] == "D1_STAGE7_EXACT_A_MINUTE_SOURCE_UNAVAILABLE"
        assert owner.publications.read(CARRY_TARGET, "pool", "d1_stage7") is None


def test_scheduler_recovers_stage7_automatically_when_exact_raw_arrives(capture_home, pinned_calendar):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    source_sha = _admit_stage(owner, "complete")
    original = json.loads((owner.inputs / STAGE_DAY / "exact.json").read_bytes())
    (owner.inputs / STAGE_DAY / "manifest.json").unlink()
    stage_drop(owner, STAGE_DAY, ROLE, original)
    receipt, = (owner.inputs / STAGE_DAY / "raw").glob("runs/*/*/*/receipt.json")
    late = receipt.with_name("receipt-after-window.json")
    receipt.rename(late)
    times = [at(STAGE_DAY, "15:00") + timedelta(seconds=56)]
    ledger = PlanLedger(cfg.logs_dir / "stage7-autorecovery")
    bindings = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: times[0], ledger=ledger)
    dispatch = PlanDispatcher(ledger, clock=lambda: times[0], release_sha256=RELEASE,
                              resolve_source=bindings.resolve_source, owners=bindings.tasks,
                              recovery_resolver=bindings.resolve_recovery)
    primary, carry = "fixed:1500:main_stage7", "dynamic:stage7_carry:close-stage"
    natural = dispatch.tick()["events"][f"{STAGE_DAY}/{primary}"]
    original_pub = owner.publications.read(STAGE_DAY, "stage", "STAGE_1445_1500")
    assert natural["execution_mode"] == "NATURAL"
    assert original_pub["input_sha256"] == source_sha
    original_attempt = ledger.read(STAGE_DAY)["events"][primary]["attempts"]
    times[0] = at(STAGE_DAY, "15:02")
    assert dispatch.tick()["events"][f"{STAGE_DAY}/{carry}"]["status"] == "FAILED"
    times[0] = at(STAGE_DAY, "15:05")
    assert f"{STAGE_DAY}/{carry}" not in dispatch.tick()["events"]
    late.rename(receipt)
    recovered = dispatch.tick()["events"][f"{STAGE_DAY}/{carry}"]
    assert (recovered["status"], recovered["execution_mode"]) == ("DONE", "RECOVERY")
    events = ledger.read(STAGE_DAY)["events"]
    assert events[carry]["attempts"][-1]["recovery_input"]["source_sha256"] == sha256(receipt.read_bytes()).hexdigest()
    assert events[primary]["attempts"] == original_attempt
    saved = owner.publications.read(CARRY_TARGET, "pool", "d1_stage7")
    assert saved["payload"]["stage_publication_id"] == original_pub["publication_id"]
    assert saved["payload"]["carry_available_at"] == times[0].isoformat()
    assert f"{STAGE_DAY}/{carry}" not in dispatch.tick()["events"]
