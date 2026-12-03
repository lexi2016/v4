"""Exercise the existing scheduled owner with a controlled managed authority export."""

from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
import shutil

from fastapi.testclient import TestClient
import pytest

from test_v4_act032h_native_workbench import DAY, PEER, STOCK, TARGET, _close_input
from test_v4_act032p_admitted_domain_owners import Run, _at, _display_close_input, _stage
from test_v4_act032p_d35c_coverage import PERFECT_ONLY, _perfect_ref
from test_v4_act032p_session_calendar import pinned_calendar  # fixture
from v4_core.api.app import create_app
from v4_core.contracts.workbench import APPROVED_FORMULA_SHA256, ROLE, SAFETY_FLAGS
from v4_core.read_models import perfect_pattern
from v4_core.runner.native_capture import collect_native_inputs, collect_window_inputs, window_staged_pin
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_authority import AUTHORITY_SCHEMA, MANAGED_SCHEMA, PREFIX_SCHEMA, ROSTER_SCHEMA
from v4_core.runner.workbench_original_chart import read_chart_checkpoint


def _digest(value):
    return sha256(json_bytes(value)).hexdigest()


def _protected_member(run, value, *, generation="a" * 64):
    raw = json_bytes(value)
    digest = sha256(raw).hexdigest()
    root = run.owner.inputs / DAY / "authority" / generation
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{digest}.json"
    path.write_bytes(raw)
    return {"sha256": digest}, path


def _dates(count):
    sessions, current = [], date.fromisoformat(DAY)
    while len(sessions) < count:
        if current.weekday() < 5:
            sessions.append(current)
        current -= timedelta(days=1)
    return list(reversed(sessions))


def _managed_source(run, monkeypatch, *, time="15:39:55", empty=False, prefix_gap=False,
                    wrong_roster=False, wrong_perfect_generation=False, include_long=False, pattern_ref=None, unknown_group=None):
    source = _close_input()
    del source["history"]
    source.update(schema=MANAGED_SCHEMA, history_price_basis="QFQ_ASOF_20261130",
                  history_volume_basis="QFQ_EVENT_VOLUME")
    refs = source["source_refs"]
    refs["history"] = {"sha256": refs["formula_evaluation"]["adjusted_history_sha256"], "provenance": "fixture QFQ"}
    if pattern_ref is None:
        ref = _perfect_ref(run.cfg.data_dir, monkeypatch)
        pattern_root = run.cfg.data_dir.joinpath(*perfect_pattern.ROOT_SUFFIX)
        pattern_ref = {**ref, "manifest": perfect_pattern.attest(perfect_pattern.read(pattern_root, DAY, TARGET), ref)}
        monkeypatch.delenv(perfect_pattern.ROOT_ENV)
    refs["perfect_pattern"] = pattern_ref
    if empty:
        for row in source["rows"]:
            row["group_states"] = {"b23_entry": "FALSE", "pb2_confirm": "FALSE"}
    lists = {"b23_entry": [] if empty else [STOCK], "pb2_confirm": [] if empty else [PEER]}
    if unknown_group is not None:
        lists[unknown_group] = None
        for row in source["rows"]:
            states = row.setdefault("group_states", {"b23_entry": "UNKNOWN", "pb2_confirm": "UNKNOWN"})
            states[unknown_group] = "UNKNOWN"
    source_id = {"source_date": DAY, "market": "A", "generation": "a" * 64,
                 "input_sha256": "f" * 64 if wrong_perfect_generation else "b" * 64}
    counts = {k: len(v) if v is not None else None for k, v in lists.items()}
    formula = {"schema": ROSTER_SCHEMA, "observation_date": TARGET, "selector_sha256": refs["selector_close"]["sha256"],
               "numeric_manifest": {"sha256": "3" * 64}, "formula_sha256": APPROVED_FORMULA_SHA256,
               "group_counts": counts, "rows": [{"symbol": code, "groups": [group]}
                                             for group, codes in lists.items() for code in (codes or ())],
               **source_id, **SAFETY_FLAGS}
    formula_ref, _ = _protected_member(run, formula)
    refs["formula_evaluation"].update(**formula_ref, group_counts=counts, numeric_generation=source_id["generation"],
                                     numeric_input_sha256=source_id["input_sha256"],
                                     numeric_selector_sha256=formula["selector_sha256"], numeric_manifest_sha256="3" * 64)
    ranked = sorted(source["rows"], key=lambda row: (
        -(row["close"] / row["reference_pre_close"] - 1), -row["amount_cny"], row["symbol"],
    ))
    lists["top200"] = [row["symbol"] for row in ranked[:200]]
    lists["perfect_pattern"] = [PERFECT_ONLY]
    roster_sources = {"top200": refs["selector_close"]["sha256"], "perfect_pattern": refs["perfect_pattern"]["sha256"]}
    rosters = {
        k: {"count": len(v), "symbols_sha256": _digest(v),
            "source_sha256": roster_sources.get(k, refs["formula_evaluation"]["sha256"])}
        if v is not None else {"count": None, "status": "CANNOT_CONFIRM",
                               "source_sha256": refs["formula_evaluation"]["sha256"]}
        for k, v in lists.items()
    }
    rosters["perfect_pattern"].update(version=refs["perfect_pattern"]["publication_version"], risk_status="NOT_AVAILABLE")
    if wrong_roster:
        rosters["top200"]["symbols_sha256"] = "0" * 64
    scope = {symbol for codes in lists.values() for symbol in (codes or ())}
    short, long = _dates(120), _dates(7052) if include_long else None
    members = {}
    for row in ranked:
        symbol = row["symbol"]
        if symbol not in scope or (prefix_gap and symbol == STOCK):
            continue
        periods = long if long is not None and symbol == STOCK else short
        tail_phase = (len(periods) - 1) % 6
        bars = []
        for index, session in enumerate(periods):
            ticks = round(row["close"] * 100) + (index % 6 - tail_phase)
            price = f"{ticks / 100:.2f}"
            bars.append({"trade_date": int(session.strftime("%Y%m%d")), "open": price, "close": price,
                         "high": f"{(ticks + 2) / 100:.2f}", "low": f"{(ticks - 2) / 100:.2f}",
                         "vol": "1000.0", "amount_cny": str(row["amount_cny"])})
        payload = {"schema": PREFIX_SCHEMA, "symbol": symbol, "bars": bars, **source_id, **SAFETY_FLAGS}
        ref, _ = _protected_member(run, payload)
        exact = [{key: val for key, val in bar.items() if key != "amount_cny"} for bar in bars]
        members[symbol] = {**ref, "rows": len(bars), "first_date": periods[0].isoformat(),
                           "prefix_sha256": sha256(json_bytes(exact).removesuffix(b"\n")).hexdigest()}
    authority = {
        "schema": AUTHORITY_SCHEMA, "producer": "CANONICAL_A_PANEL_AUTHORITY", "observation_date": TARGET,
        "source_timestamp": _at(DAY, time).isoformat(), "selector_sha256": roster_sources["top200"],
        "security_master_sha256": refs["security_master"]["sha256"],
        "adjusted_history_sha256": refs["history"]["sha256"],
        "adjustment_sha256": refs["formula_evaluation"]["adjustment_sha256"],
        "formula_evaluation_sha256": refs["formula_evaluation"]["sha256"],
        "numeric_manifest_sha256": refs["formula_evaluation"]["numeric_manifest_sha256"],
        "price_basis": source["history_price_basis"], "volume_basis": source["history_volume_basis"],
        "amount_basis": "RAW_TURNOVER", "session_rows_sha256": _digest(source["rows"]),
        "group_rosters": rosters, "members": members, **source_id, **SAFETY_FLAGS,
    }
    ref, path = _protected_member(run, authority)
    source["authority_panel"] = {**ref, "generation": authority["generation"], "input_sha256": authority["input_sha256"]}
    return source, authority, path


@pytest.mark.parametrize("empty", [False, True])
def test_primary_discovers_exact_authority_and_derives_full_prefix_without_manual_admission(
    capture_home, pinned_calendar, monkeypatch, empty,
):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:39:59"), origin="NATURAL_ADMITTED_OWNER")
    source, authority, path = _managed_source(run, monkeypatch, empty=empty, include_long=not empty)
    assert "history" not in source and "original_d35c" not in source["source_refs"]
    pin = _stage(run.owner, DAY, ROLE, "15:39:55", source)
    assert not (run.owner.inputs / DAY / "manifest.json").exists()
    report = run.tick("15:40:00", "a_daily_primary")
    record = run.owner.publications.read(DAY, "workbench", "daily")
    assert record is not None, report
    body = record["payload"]
    assert record["execution_mode"] == "NATURAL"  # Controlled dispatch origin, not real wall-clock evidence.
    assert "WORKBENCH_PERFECT_PATTERN_RISK_UNAVAILABLE" in body["cannot_confirm"]
    assert body["authority_panel"]["historical_fragment_dependencies"] == 0
    assert body["display_readiness"]["status"] == "READY"
    assert body["authority_panel"]["group_rosters"] == authority["group_rosters"]
    assert body["formula_group_status"] == ("READY_EMPTY" if empty else "READY")
    assert body["perfect_pattern_binding"]["view"]["risk_status"] == "NOT_AVAILABLE"
    chart = read_chart_checkpoint(run.cfg.data_dir, DAY, STOCK, record["input_sha256"],
                                  body["history_sha256"][STOCK], display=True)
    assert chart["authority_prefix"] == authority["members"][STOCK]
    assert len(chart["rows"]) == 120
    assert body["daily_scores"][STOCK]["cache_identity"]["input_rows"] == (120 if empty else 7052)
    assert (run.owner.inputs / DAY / "staged" / f"{pin}.json").is_file()
    shutil.rmtree(path.parent)
    if not empty:
        newer = _perfect_ref(run.cfg.data_dir, monkeypatch, unknown_count=2)
        assert newer["publication_version"] != body["perfect_pattern_binding"]["version"]
        monkeypatch.delenv(perfect_pattern.ROOT_ENV)
    with TestClient(create_app(config=run.cfg, default_ui_compat=True)) as api:
        base = f"/api/v4/research/workbench/days/{DAY}"
        day = api.get(base).json()
        params = {"revision": day["revision"]}
        pattern = api.get("/api/v4/research/workbench/perfect-pattern",
                          params={**params, "close_date": DAY, "observation_date": TARGET}).json()
        assert pattern["publication_version"] == body["perfect_pattern_binding"]["version"]
        assert pattern["counts"]["risk_unknown"] == 1
        assert set(day["authority_panel"]["group_rosters"]) == {"b23_entry", "pb2_confirm", "top200", "perfect_pattern"}
        previous_mode = api.get(base + f"/formula-daily-k/{STOCK}", params={**params, "limit": 120}).json()
        short_mode = api.get(base + f"/formula-daily-k/{STOCK}", params={**params, "limit": 60}).json()
        score = api.get(base + f"/single-research/{STOCK}", params=params).json()
        assert score["status"] == "MATERIALIZED"
        assert previous_mode["generation"] == short_mode["generation"] == score["generation"] == day["generation"]
        assert previous_mode["original_marks"]["chart_rows_sha256"] == chart["original_d35c"]["chart_rows_sha256"]
        assert short_mode["original_marks"]["lines"]["白线"] == previous_mode["original_marks"]["lines"]["白线"][-60:]
        assert short_mode["original_marks"]["lines"]["黄线"] == previous_mode["original_marks"]["lines"]["黄线"][-60:]
        assert 0 < short_mode["original_marks"]["unresolved_conditions"] < previous_mode["original_marks"]["unresolved_conditions"]


@pytest.mark.parametrize(("failure", "reason"), [
    ("wrong_roster", "WORKBENCH_CURRENT_AUTHORITY_ROSTERS_UNBOUND"),
    ("wrong_perfect_generation", "WORKBENCH_CURRENT_AUTHORITY_PERFECT_PATTERN_UNBOUND"),
    ("unsigned_formula_roster", "WORKBENCH_CURRENT_AUTHORITY_FORMULA_ROSTER_UNAVAILABLE"),
    ("stale_date", "WORKBENCH_INPUT_DATE_OR_SCHEMA_UNBOUND"),
    ("asset_drift", "CAPTURE_MEMBER_DIGEST_MISMATCH"),
])
def test_unbound_authority_keeps_previous_pointer(capture_home, pinned_calendar, monkeypatch, failure, reason):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:39:59"))
    prior = run.owner.publications.publish(
        DAY, "workbench", "daily", {"status": "PARTIAL", "observation_date": TARGET},
        input_sha256="1" * 64, observed_at=_at(DAY, "15:20:00").isoformat(), mode="BACKFILL", run_id="prior",
    )
    pointer = run.owner.publications.manifests.active().publication_id
    source, _, path = _managed_source(run, monkeypatch, wrong_roster=failure == "wrong_roster",
                                      wrong_perfect_generation=failure == "wrong_perfect_generation")
    if failure == "stale_date":
        source["source_date"] = "2026-11-27"
    elif failure == "asset_drift":
        path.write_bytes(b"{}")
    elif failure == "unsigned_formula_roster":
        digest = source["source_refs"]["formula_evaluation"]["sha256"]
        (path.parent / f"{digest}.json").unlink()
    _stage(run.owner, DAY, ROLE, "15:39:55", source)
    report = run.tick("15:40:00", "a_daily_primary")
    assert reason in report["reason"]
    assert run.owner.publications.manifests.active().publication_id == pointer
    assert run.owner.publications.read(DAY, "workbench", "daily") == prior


def test_primary_auto_admission_rejects_v1_and_other_windows(capture_home, pinned_calendar):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:39:59"))
    pin = _stage(run.owner, DAY, ROLE, "15:39:55", _close_input())
    start, asof = _at(DAY, "15:40:00"), _at(DAY, "15:40:01")
    scoped = frozenset({ROLE})
    assert window_staged_pin(run.cfg, start, roles=scoped, a_daily_primary_asof=asof) is None
    admitted = collect_window_inputs(run.cfg, start, asof, staged_pin=pin, requested_roles=scoped)
    assert admitted["reason"] == "A_DAILY_PRIMARY_MANAGED_CAPTURE_REQUIRED"
    with pytest.raises(ValueError, match="A_DAILY_PRIMARY_CAPTURE_SCOPE_INVALID"):
        window_staged_pin(run.cfg, _at(DAY, "16:10:00"), roles=scoped, a_daily_primary_asof=asof)
    assert not (run.owner.inputs / DAY / "manifest.json").exists()


def test_1610_managed_retry_restores_dated_symbol_without_changing_authority(capture_home, pinned_calendar, monkeypatch):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:39:59"), origin="NATURAL_ADMITTED_OWNER")
    incomplete, _, _ = _managed_source(run, monkeypatch, prefix_gap=True)
    _stage(run.owner, DAY, ROLE, "15:39:55", incomplete)
    report = run.tick("15:40:00", "a_daily_primary")
    initial = run.owner.publications.read(DAY, "workbench", "daily")
    assert initial is not None, report
    first = initial["payload"]["display_readiness"]
    assert first["complete_count"] == first["required_count"] - 1
    assert first["missing_by_symbol"] == {STOCK: ["daily_k", "original_d35c", "five_score"]}
    final, _, _ = _managed_source(run, monkeypatch, time="16:09:59",
                                  pattern_ref=incomplete["source_refs"]["perfect_pattern"])
    _stage(run.owner, DAY, ROLE, "16:09:59", final)
    report = run.tick("16:10:00", "a_daily_retry")
    successor = run.owner.publications.read(DAY, "workbench", "daily")
    assert successor["publication_id"] != initial["publication_id"], report
    assert successor["payload"]["display_readiness"]["status"] == "READY"
    assert successor["payload"]["authority_panel"]["generation"] == initial["payload"]["authority_panel"]["generation"]
    assert successor["payload"]["authority_panel"]["input_sha256"] == initial["payload"]["authority_panel"]["input_sha256"]


def test_formal_schedule_rejects_pre_admitted_and_retry_legacy_v1(capture_home, pinned_calendar):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:29:59"), origin="NATURAL_ADMITTED_OWNER")
    prior = run.owner.publications.publish(
        DAY, "workbench", "daily", {"status": "PARTIAL", "observation_date": TARGET},
        input_sha256="1" * 64, observed_at=_at(DAY, "15:20:00").isoformat(), mode="BACKFILL", run_id="prior",
    )
    pointer = run.owner.publications.manifests.active().publication_id
    legacy = _display_close_input(run.owner)
    pin = _stage(run.owner, DAY, ROLE, "15:29:55", legacy)
    admitted = collect_native_inputs(run.cfg, DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
    old_input = admitted["sources"][ROLE]["sha256"]
    preflight = run.tick("15:30:00", "a_daily_preflight")
    assert preflight["reason"] == "WORKBENCH_CURRENT_AUTHORITY_REQUIRED_FOR_FORMAL_SCHEDULE"
    assert run.tick("15:40:00", "a_daily_primary")["status"] == "WAITING_INPUT"
    retry_pin = _stage(run.owner, DAY, ROLE, "16:09:59", legacy)
    now = _at(DAY, "16:10:00")
    retry = collect_window_inputs(run.cfg, now, now, staged_pin=retry_pin, requested_roles=frozenset({ROLE}),
                                  a_daily_retry_calendar=pinned_calendar, a_daily_require_managed=True)
    assert retry["reason"] == "A_DAILY_RETRY_MANAGED_CAPTURE_REQUIRED"
    assert run.tick("16:10:00", "a_daily_retry")["status"] == "WAITING_INPUT"
    assert run.owner._manifest(DAY)[ROLE]["sha256"] == old_input
    assert run.owner.publications.manifests.active().publication_id == pointer
    assert run.owner.publications.read(DAY, "workbench", "daily") == prior


def test_managed_official_gain_ties_follow_symbol_and_exclude_source_flagged_rows(pinned_calendar):
    from v4_core.runner.native_workbench import validate_workbench_input
    from v4_core.runner.workbench_authority import OFFICIAL_CLOSE_RANK_BASIS

    source = _close_input()
    source.update(schema=MANAGED_SCHEMA, source_timestamp=_at(DAY, "15:39:55").isoformat())
    source["source_refs"]["top200_owner"] = {
        "sha256": "e" * 64, "provenance": "verified owner original",
        "source_date": DAY, "rank_basis": OFFICIAL_CLOSE_RANK_BASIS,
        "directory_count": len(source["rows"]) + 2, "missing_quote_count": 2,
        "eligible_count": len(source["rows"]) - 1,
    }
    for row in source["rows"]:
        row["official_close_rank_eligible"] = True
    lowest, higher, loaned = source["rows"][:3]
    higher["amount_cny"] = lowest["amount_cny"] * 100
    loaned.update(close=1000, official_close_rank_eligible=False)
    lowest["canonical_close_quote"] = {
        "source_selector_sha256": source["source_refs"]["selector_close"]["sha256"],
        "close": lowest["close"], "amount_cny": lowest["amount_cny"] + 3, "reference_pre_close": 10,
    }
    _, _, _, _, _, top200, _, _, nominal, eligible, quotes, _ = validate_workbench_input(
        source, DAY, calendar=pinned_calendar
    )
    assert top200[1]["symbol"] == lowest["symbol"]
    assert top200[2]["symbol"] == higher["symbol"]
    assert all(row["symbol"] != loaned["symbol"] for row in top200)
    assert quotes[lowest["symbol"]]["amount_source"] == lowest["amount_cny"] + 3
    assert top200[1]["amount_cny"] == lowest["amount_cny"]
    assert loaned["symbol"] not in quotes
    assert nominal == len(source["rows"]) + 2
    assert eligible == len(source["rows"]) - 1
    higher.pop("official_close_rank_eligible")
    with pytest.raises(ValueError, match="WORKBENCH_OFFICIAL_CLOSE_RANK_ELIGIBILITY_UNKNOWN"):
        validate_workbench_input(source, DAY, calendar=pinned_calendar)



def test_managed_partial_group_keeps_verified_roster_and_original_chart(capture_home, pinned_calendar, monkeypatch):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:39:59"), origin="NATURAL_ADMITTED_OWNER")
    source, _authority, _path = _managed_source(run, monkeypatch, unknown_group="pb2_confirm")
    _stage(run.owner, DAY, ROLE, "15:39:55", source)
    report = run.tick("15:40:00", "a_daily_primary")
    record = run.owner.publications.read(DAY, "workbench", "daily")
    assert record is not None, report
    assert record["payload"]["status"] == "PARTIAL"
    with TestClient(create_app(config=run.cfg, default_ui_compat=True)) as api:
        base = f"/api/v4/research/workbench/days/{DAY}"
        day = api.get(base).json()
        group = day["formula_groups"]
        assert group["status"] == "PARTIAL"
        assert group["group_counts"] == {"b23_entry": 1, "pb2_confirm": None}
        assert group["group_evidence"]["pb2_confirm"]["status"] == "CANNOT_CONFIRM"
        assert [row["symbol"] for row in day["rows"]] == [STOCK]
        assert day["rows"][0]["group_states"]["pb2_confirm"] == "UNKNOWN"
        assert day["authority_panel"]["group_rosters"]["pb2_confirm"]["count"] is None
        assert day["d35c_coverage"]["groups"]["pb2_confirm"]["status"] == "CANNOT_CONFIRM"
        chart = api.get(base + f"/formula-daily-k/{STOCK}", params={"revision": day["revision"], "limit": 60}).json()
        assert chart["status"] == "READY" and chart["generation"] == day["generation"]
        assert chart["d35c_coverage"]["groups"] == ["b23_entry", "top200"]
        assert len(chart["original_marks"]["lines"]["白线"]) == len(chart["original_marks"]["lines"]["黄线"]) == 60


@pytest.mark.parametrize("intake", ["staged", "admitted"])
@pytest.mark.parametrize("bad_evidence", ["authority_sha", "top200_roster"])
def test_late_managed_workbench_runs_once_as_recovery(capture_home, pinned_calendar, monkeypatch, intake, bad_evidence):
    from v4_core.runner.plan_native_owner import NativePlanOwners

    run = Run(capture_home, pinned_calendar, _at(DAY, "16:12:01"), origin="NATURAL_ADMITTED_OWNER")
    bindings = NativePlanOwners(run.cfg, calendar=pinned_calendar, clock=lambda: run.now, ledger=run.ledger)
    run.dispatch.recovery_resolver = bindings.resolve_recovery
    run.tick("16:12:01")
    late, authority, _ = _managed_source(run, monkeypatch, time="17:36:21")
    bad_sha = "f" * 64
    if bad_evidence == "top200_roster":
        rosters = {**authority["group_rosters"], "top200": {
            **authority["group_rosters"]["top200"], "symbols_sha256": "e" * 64,
        }}
        ref, _ = _protected_member(run, {
            **authority, "source_timestamp": _at(DAY, "17:36:20").isoformat(), "group_rosters": rosters,
        })
        bad_sha = ref["sha256"]
    bad = {**late, "authority_panel": {**late["authority_panel"], "sha256": bad_sha}}
    bad_pin = _stage(run.owner, DAY, ROLE, "17:36:20", bad)
    pin = _stage(run.owner, DAY, ROLE, "17:36:21", late)
    if bad_evidence == "top200_roster":
        with pytest.raises(ValueError, match="WORKBENCH_CURRENT_AUTHORITY_ROSTERS_UNBOUND"):
            run.owner.workbench_recovery_digest(_at(DAY, "16:10:00"), ROLE, asof=_at(DAY, "17:36:22"),
                                               calendar=pinned_calendar, staging_pin=bad_pin)
    if intake == "admitted":
        run.now = _at(DAY, "17:36:22")
        collect_native_inputs(run.cfg, DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
    task = "fixed:1610:a_daily_retry"
    attempt = run.tick("17:36:23")[f"{DAY}/{task}"]
    assert attempt["execution_mode"] == "RECOVERY"
    proof = run.ledger.read(DAY)["events"][task]
    assert "MISSED" in [item["state"] for item in proof["history"]]
    assert run.ledger.read(DAY)["events"]["fixed:1540:a_daily_primary"]["state"] == "MISSED"
    assert proof["attempts"][0]["recovery_input"].get("staging_pin") == (pin if intake == "staged" else None)
    record = run.owner.publications.read(DAY, "workbench", "daily")
    assert record["execution_mode"] == "RECOVERY"
    assert record["observed_at"] == _at(DAY, "17:36:23").isoformat()
    assert record["trade_date"] == DAY
    assert record["payload"]["observation_date"] == TARGET
    assert record["payload"]["display_readiness"]["status"] == "READY"
    assert record["payload"]["authority_panel"]["generation"] == authority["generation"]
    assert record["input_sha256"] == proof["attempts"][0]["recovery_input"]["source_sha256"]
    assert (run.owner.inputs / DAY / "staged" / f"{bad_pin}.json").is_file()
    committed = bindings.resolve_committed(proof, _at(DAY, "17:36:24"))
    assert committed is not None and committed.refs == tuple(attempt["refs"])
    run.tick("17:36:24")
    assert len(run.ledger.read(DAY)["events"][task]["attempts"]) == 1


@pytest.mark.parametrize("defect", ["legacy_partial", "wrong_market", "future_evidence", "changed_manifest", "wrong_observation",
                                    "before_retry_window"])
def test_late_recovery_refuses_unqualified_authority(capture_home, pinned_calendar, monkeypatch, defect):
    from v4_core.runner.plan_native_owner import NativePlanOwners

    run = Run(capture_home, pinned_calendar, _at(DAY, "16:12:01"), origin="NATURAL_ADMITTED_OWNER")
    bindings = NativePlanOwners(run.cfg, calendar=pinned_calendar, clock=lambda: run.now, ledger=run.ledger)
    run.dispatch.recovery_resolver = bindings.resolve_recovery
    run.tick("16:12:01")
    time = {"future_evidence": "17:36:23", "before_retry_window": "15:39:55"}.get(defect, "17:36:20")
    if defect == "legacy_partial":
        source = {**_close_input(), "status": "PARTIAL_WITH_ROWS", "authority_status": "REBUILD_REQUIRED"}
    else:
        source, authority, path = _managed_source(run, monkeypatch, time=time)
        if defect == "wrong_market":
            wrong, _ = _protected_member(run, {**authority, "market": "HK"})
            source["authority_panel"]["sha256"] = wrong["sha256"]
        elif defect == "changed_manifest":
            path.write_bytes(b"{}")
        elif defect == "wrong_observation":
            source["observation_date"] = DAY
    _stage(run.owner, DAY, ROLE, time, source)
    run.tick("17:36:22")
    assert run.ledger.read(DAY)["events"]["fixed:1610:a_daily_retry"]["state"] == "MISSED"
    assert not run.ledger.read(DAY)["events"]["fixed:1610:a_daily_retry"]["attempts"]
    assert run.owner.publications.read(DAY, "workbench", "daily") is None


def test_late_collect_requires_an_active_recovery_attempt(capture_home, pinned_calendar, monkeypatch):
    run = Run(capture_home, pinned_calendar, _at(DAY, "16:12:01"), origin="NATURAL_ADMITTED_OWNER")
    run.tick("16:12:01")
    late, _, _ = _managed_source(run, monkeypatch, time="17:36:21")
    pin = _stage(run.owner, DAY, ROLE, "17:36:21", late)
    result = collect_window_inputs(
        run.cfg, _at(DAY, "16:10:00"), _at(DAY, "17:36:22"), staged_pin=pin, requested_roles=frozenset({ROLE}),
        a_daily_retry_calendar=pinned_calendar, a_daily_require_managed=True, a_daily_recovery_attempt_id="f" * 32,
    )
    assert result["status"] == "CANNOT_CONFIRM"
    assert result["reason"] == "A_DAILY_RECOVERY_ADMISSION_SCOPE_INVALID"
    assert not (run.owner.inputs / DAY / "manifest.json").exists()


@pytest.mark.parametrize("admit_first", [False, True])
def test_two_qualified_recovery_digests_fail_closed(capture_home, pinned_calendar, monkeypatch, admit_first):
    from v4_core.runner.plan_native_owner import NativePlanOwners

    run = Run(capture_home, pinned_calendar, _at(DAY, "16:12:01"), origin="NATURAL_ADMITTED_OWNER")
    bindings = NativePlanOwners(run.cfg, calendar=pinned_calendar, clock=lambda: run.now, ledger=run.ledger)
    run.dispatch.recovery_resolver = bindings.resolve_recovery
    run.tick("16:12:01")
    first, _, _ = _managed_source(run, monkeypatch, time="17:36:19")
    first_pin = _stage(run.owner, DAY, ROLE, "17:36:19", first)
    if admit_first:
        run.now = _at(DAY, "17:36:20")
        collect_native_inputs(run.cfg, DAY, staged_pin=first_pin, admit=True, clock=lambda: run.now)
    second, _, _ = _managed_source(run, monkeypatch, time="17:36:21", pattern_ref=first["source_refs"]["perfect_pattern"])
    second_pin = _stage(run.owner, DAY, ROLE, "17:36:21", second)
    now = _at(DAY, "17:36:23")
    start = _at(DAY, "16:10:00")
    first_digest = run.owner.workbench_recovery_digest(start, ROLE, asof=now, calendar=pinned_calendar,
                                                     staging_pin=first_pin)
    second_digest = run.owner.workbench_recovery_digest(start, ROLE, asof=now, calendar=pinned_calendar,
                                                      staging_pin=second_pin)
    assert first_digest != second_digest
    with pytest.raises(ValueError, match="WORKBENCH_RECOVERY_SOURCE_AMBIGUOUS"):
        run.owner.workbench_recovery_source(start, ROLE, asof=now, calendar=pinned_calendar, used=frozenset())
    assert run.owner.workbench_recovery_source(
        start, ROLE, asof=now, calendar=pinned_calendar, used=frozenset({second_digest})
    ) == (first_digest, None if admit_first else first_pin)
    run.tick("17:36:23")
    event = run.ledger.read(DAY)["events"]["fixed:1610:a_daily_retry"]
    assert event["state"] == "MISSED" and not event["attempts"]
    assert run.owner.publications.read(DAY, "workbench", "daily") is None
