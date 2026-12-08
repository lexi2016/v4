"""Exercise the existing scheduled owner with a controlled managed authority export."""

from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import shutil

from fastapi.testclient import TestClient
import pytest

from test_v4_act032h_native_workbench import DAY, PEER, STOCK, TARGET, _close_input
from test_v4_act032h_native_workbench import _stage as _stage_direct
from test_v4_act032p_admitted_domain_owners import Run, _at, _display_close_input, _stage
from test_v4_act032p_d35c_coverage import PERFECT_ONLY, _perfect_ref
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar  # fixtures
from v4_core import publications
from v4_core.api.app import create_app
from v4_core.contracts.workbench import APPROVED_FORMULA_SHA256, HK_DAILY_SLOT, ROLE, SAFETY_FLAGS
from v4_core.contracts.workflows import SAFE
from v4_core.read_models import perfect_pattern
from v4_core.runner import a_daily_verified_backfill, native_workbench
from v4_core.runner.a_daily_verified_backfill import BACKFILL_ROLE, backfill_source_reference
from v4_core.runner.native_capture import (
    collect_native_inputs, collect_window_inputs, submit_a_workbench_completion, window_staged_pin,
)
from v4_core.runner.native_workbench import materialize_workbench
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_authority import (
    AUTHORITY_SCHEMA, MANAGED_SCHEMA, OFFICIAL_CLOSE_RANK_BASIS, PREFIX_SCHEMA, ROSTER_SCHEMA, STOCK_DETAIL_ROLE,
)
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


def _verified_backfill(source, observed):
    refs = source["source_refs"]
    authority = source["authority_panel"]
    official_sha = refs["top200_owner"].setdefault("official_input_sha256", "e" * 64)
    return {"schema": "v4.a_daily_verified_backfill.v1", "source_date": DAY,
            "observed_at": observed.isoformat(), "execution_mode": "BACKFILL", "status": "READY_ACCEPTED_ONLY",
            "accepted_count": 5572, "eligible_target_count": 5573, "verified_no_trade_or_delisted_count": 1,
            "unresolved_count": 0, "RESEARCH_ONLY": True, "production_switch": "NO_GO", "historical_PIT": False,
            "gap_rows": [{"symbol": "600899.SH", "owner_classification": "QUARANTINED",
                          "owner_reason": "INVALID_BAR", "owner_failure_type": "invalid_bar:non_positive_ohlc",
                          "disposition": "OFFICIAL_SAME_DAY_ZERO_TRADE_PLACEHOLDER",
                          "business_status": "SUSPENDED_OR_DELISTED", "evidence_code": "NO_TRADE_EXEMPT",
                          "official_member": {"ohlc": [0, 0, 0, 5], "volume_shares": 0, "amount_cny": 0}}],
            "identity": {"qfq_generation": authority["generation"], "qfq_input_sha256": authority["input_sha256"],
                         "official_input_sha256": official_sha, "artifact_sha256": {"selector": refs["selector_close"]["sha256"]}},
            **SAFE}


def _pin_test_backfill(monkeypatch, receipt, calendar, now, input_sha):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(a_daily_verified_backfill, "_TRUSTED_BACKFILLS", {DAY: (receipt, calendar.sha256, input_sha)})
    monkeypatch.setattr(native_workbench, "datetime", FixedDateTime)
    monkeypatch.setattr(publications, "datetime", FixedDateTime)


def _managed_source(run, monkeypatch, *, time="15:39:55", empty=False, prefix_gap=False,
                    wrong_roster=False, wrong_perfect_generation=False, include_long=False, pattern_ref=None,
                    unknown_group=None, official_source=False):
    source = _close_input()
    del source["history"]
    source.update(schema=MANAGED_SCHEMA, history_price_basis="QFQ_ASOF_20261130",
                  history_volume_basis="QFQ_EVENT_VOLUME")
    refs = source["source_refs"]
    refs["history"] = {"sha256": refs["formula_evaluation"]["adjusted_history_sha256"], "provenance": "fixture QFQ"}
    if official_source:
        refs["top200_owner"] = {
            "sha256": "e" * 64, "provenance": "verified owner original", "source_date": DAY,
            "rank_basis": OFFICIAL_CLOSE_RANK_BASIS, "directory_count": len(source["rows"]),
            "missing_quote_count": 0, "eligible_count": len(source["rows"]), "official_input_sha256": "9" * 64,
        }
        for row in source["rows"]:
            row["official_close_rank_eligible"] = True
            row["canonical_close_quote"] = {
                "source_selector_sha256": refs["selector_close"]["sha256"], "close": row["close"],
                "amount_cny": row["amount_cny"], "reference_pre_close": row["reference_pre_close"],
            }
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
    roster_sources = {"top200": refs.get("top200_owner", refs["selector_close"])["sha256"],
                      "perfect_pattern": refs["perfect_pattern"]["sha256"]}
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
        "source_timestamp": _at(DAY, time).isoformat(), "selector_sha256": refs["selector_close"]["sha256"],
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


def test_explicit_verified_backfill_keeps_source_day_and_real_after_midnight_clocks(
    capture_home, native_calendar, monkeypatch,
):
    now = _at(TARGET, "00:14:37")
    run = Run(capture_home, native_calendar, now, origin="NATURAL_ADMITTED_OWNER")
    source, authority, _ = _managed_source(run, monkeypatch, official_source=True)
    source["source_timestamp"] = authority["source_timestamp"]
    receipt = _verified_backfill(source, _at(TARGET, "00:12:23"))
    proof, _ = _protected_member(run, receipt)
    source["source_refs"][BACKFILL_ROLE] = backfill_source_reference(json_bytes(receipt))
    assert proof["sha256"] == source["source_refs"][BACKFILL_ROLE]["sha256"]
    pin = _stage_direct(run.cfg, source)
    _pin_test_backfill(monkeypatch, proof["sha256"], native_calendar, now, pin)
    with pytest.raises(ValueError, match="WORKBENCH_VERIFIED_A_BACKFILL_SCOPE_INVALID"):
        materialize_workbench(run.cfg, DAY, pin, calendar=native_calendar)
    with pytest.raises(ValueError, match="WORKBENCH_VERIFIED_A_BACKFILL_SCOPE_INVALID"):
        materialize_workbench(run.cfg, DAY, pin, clock=now + timedelta(days=1), calendar=native_calendar,
                              verified_backfill_sha=proof["sha256"])
    result = materialize_workbench(run.cfg, DAY, pin, calendar=native_calendar,
                                   verified_backfill_sha=proof["sha256"])
    record = run.owner.publications.read(DAY, "workbench", "daily", publication_id=result["publication_id"])
    assert record == run.owner.publications.read(DAY, "workbench", "daily")
    assert record["trade_date"] == DAY and record["input_sha256"] == pin
    assert record["observed_at"] == record["executed_at"] == now.isoformat()
    assert record["execution_mode"] == "BACKFILL"
    assert record["payload"]["observation_date"] == TARGET
    future = (now + timedelta(days=1)).isoformat()
    for slot, mode in (("daily", "BACKFILL"), ("daily", "RECOVERY"), ("daily", "NATURAL"), (HK_DAILY_SLOT, "BACKFILL")):
        with pytest.raises(ValueError, match="WORKBENCH_VERIFIED_BACKFILL_REQUIRES_EXPLICIT_ENTRY"):
            run.owner.publications.publish(DAY, "workbench", slot, record["payload"], input_sha256=pin,
                                           observed_at=future, mode=mode, run_id="invalid-generic",
                                           executed_at=future)
    with pytest.raises(ValueError, match="WORKBENCH_VERIFIED_BACKFILL_PUBLICATION_CLOCK_INVALID"):
        publications._publication_instant(future, DAY, "workbench", "daily", "BACKFILL", record["payload"], future)
    hk_pin = _stage_direct(run.cfg, {**source, "schema": native_workbench.HK_INPUT_SCHEMA_V2})
    with pytest.raises(ValueError, match="WORKBENCH_VERIFIED_A_BACKFILL_SCOPE_INVALID"):
        materialize_workbench(run.cfg, DAY, hk_pin, calendar=native_calendar)


def test_verified_backfill_rejects_self_pinned_staging_and_scheduled_admission(capture_home, native_calendar, monkeypatch):
    now = _at(TARGET, "00:14:37")
    run = Run(capture_home, native_calendar, now, origin="NATURAL_ADMITTED_OWNER")
    source, authority, _ = _managed_source(run, monkeypatch, official_source=True)
    source["source_timestamp"] = authority["source_timestamp"]
    receipt = _verified_backfill(source, _at(DAY, "15:39:55"))
    trusted, _ = _protected_member(run, receipt)
    source["source_refs"][BACKFILL_ROLE] = backfill_source_reference(json_bytes(receipt))
    trusted_stage = _stage_direct(run.cfg, source)
    _pin_test_backfill(monkeypatch, trusted["sha256"], native_calendar, now, trusted_stage)
    different_stage = _stage_direct(run.cfg, {**source, "changed": True})
    with pytest.raises(ValueError, match="A_BACKFILL_INDEPENDENT_STAGED_PIN_MISMATCH"):
        materialize_workbench(run.cfg, DAY, different_stage, calendar=native_calendar,
                              verified_backfill_sha=trusted["sha256"])
    tampered = {**receipt, "accepted_count": 5573, "eligible_target_count": 5574}
    forged, _ = _protected_member(run, tampered)
    source["source_refs"][BACKFILL_ROLE] = backfill_source_reference(json_bytes(tampered))
    pin = _stage_direct(run.cfg, source)
    with pytest.raises(ValueError, match="A_BACKFILL_INDEPENDENT_RECEIPT_PIN_MISMATCH"):
        materialize_workbench(run.cfg, DAY, pin, calendar=native_calendar, verified_backfill_sha=forged["sha256"])
    source["source_refs"][BACKFILL_ROLE] = backfill_source_reference(json_bytes(receipt))
    _stage(run.owner, DAY, ROLE, "15:39:55", source)
    run.tick("15:40:00", "a_daily_primary")
    assert run.owner.publications.read(DAY, "workbench", "daily") is None


@pytest.mark.parametrize("defect", ["positive_trade", "unknown_reason", "absent_member", "unproven_disposition"])
def test_no_trade_exemption_requires_qualified_owner_and_literal_evidence(defect):
    source = {"authority_panel": {"generation": "a" * 64, "input_sha256": "b" * 64},
              "source_refs": {"top200_owner": {}, "selector_close": {"sha256": "a" * 64}}}
    receipt = _verified_backfill(source, _at(TARGET, "00:12:23"))
    row = receipt["gap_rows"][0]
    if defect == "positive_trade":
        row["official_member"]["volume_shares"] = 100
    if defect == "unknown_reason":
        row["owner_failure_type"] = "unknown"
    if defect == "absent_member":
        del row["official_member"]
    if defect == "unproven_disposition":
        del row["official_member"]
        row["disposition"] = "UNRESOLVED_OFFICIAL_MEMBER_ABSENT"
    with pytest.raises(ValueError, match="A_BACKFILL_MANAGED_GAP_PROOF_MISMATCH"):
        backfill_source_reference(json_bytes(receipt))


@pytest.mark.parametrize("key", ["qfq_generation", "official_input_sha256"])
def test_verified_backfill_rejects_mixed_authority_before_publish(
    capture_home, native_calendar, monkeypatch, key,
):
    now = _at(TARGET, "00:14:37")
    run = Run(capture_home, native_calendar, now, origin="NATURAL_ADMITTED_OWNER")
    source, authority, _ = _managed_source(run, monkeypatch, official_source=True)
    source["source_timestamp"] = authority["source_timestamp"]
    receipt = _verified_backfill(source, _at(TARGET, "00:12:23"))
    receipt["identity"][key] = "d" * 64
    proof, _ = _protected_member(run, receipt)
    source["source_refs"][BACKFILL_ROLE] = backfill_source_reference(json_bytes(receipt))
    pin = _stage_direct(run.cfg, source)
    _pin_test_backfill(monkeypatch, proof["sha256"], native_calendar, now, pin)
    with pytest.raises(ValueError, match="A_BACKFILL_MANAGED_AUTHORITY_BINDING_MISMATCH"):
        materialize_workbench(run.cfg, DAY, pin, calendar=native_calendar,
                              verified_backfill_sha=proof["sha256"])
    assert run.owner.publications.read(DAY, "workbench", "daily") is None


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


def _owner_completion_source(run, calendar, monkeypatch, *, wrong_top_generation=False):
    source, authority, _ = _managed_source(run, monkeypatch, time="17:36:20", official_source=True)
    source["source_timestamp"] = authority["source_timestamp"]
    validated = native_workbench.validate_workbench_input(source, DAY, calendar=calendar)
    ranking = [{"rank": index, "symbol": row["symbol"]} for index, row in enumerate(validated[5], 1)]
    raw = json_bytes({"schema": "V4_A_SHARE_TOP200_V1", "status": "PARTIAL_DESCRIPTIVE",
                      "data_date": DAY.replace("-", ""),
                      "source_generation": "c" * 64 if wrong_top_generation else authority["generation"],
                      "input_sha256": authority["input_sha256"],
                      "numeric_manifest": {"sha256": authority["numeric_manifest_sha256"]},
                      "top200_count": len(ranking), "top200": ranking, "RESEARCH_ONLY": True, **SAFE})
    digest = sha256(raw).hexdigest()
    source["source_refs"]["top200_owner"]["sha256"] = digest
    authority["group_rosters"]["top200"]["source_sha256"] = digest
    ref, _ = _protected_member(run, authority)
    source["authority_panel"]["sha256"] = ref["sha256"]
    return source, authority, raw


def test_completed_owner_export_runs_recovery_once(capture_home, pinned_calendar, monkeypatch):
    from v4_core.runner.plan_native_owner import NativePlanOwners

    run = Run(capture_home, pinned_calendar, _at(DAY, "16:12:01"), origin="NATURAL_ADMITTED_OWNER")
    bindings = NativePlanOwners(run.cfg, calendar=pinned_calendar, clock=lambda: run.now, ledger=run.ledger)
    run.dispatch.recovery_resolver = bindings.resolve_recovery
    run.tick("16:12:01")
    source, authority, top = _owner_completion_source(run, pinned_calendar, monkeypatch)
    run.now = _at(DAY, "17:36:21")
    kwargs = dict(top200_raw=top, completed_at=run.now, calendar=pinned_calendar, clock=lambda: run.now)
    staged = submit_a_workbench_completion(run.cfg, DAY, source, **kwargs)
    assert staged["status"] == "STAGED"
    assert staged["owner_completion"]["generation"] == authority["generation"]
    assert run.owner.publications.read(DAY, "workbench", "daily") is None
    renewed = submit_a_workbench_completion(run.cfg, DAY, source, **kwargs)
    assert renewed == {**staged, "status": "ALREADY_STAGED"}

    task = "fixed:1610:a_daily_retry"
    outcome = run.tick("17:36:22")[f"{DAY}/{task}"]
    assert outcome["execution_mode"] == "RECOVERY"
    published = run.owner.publications.read(DAY, "workbench", "daily")
    assert published["input_sha256"] == staged["source_sha256"]
    assert published["payload"]["authority_panel"]["generation"] == authority["generation"]
    run.tick("17:36:23")
    record = run.ledger.read(DAY)["events"][task]
    assert len(record["attempts"]) == 1
    assert record["attempts"][0]["recovery_input"]["staging_pin"] == staged["stage_manifest_sha256"]
    assert "MISSED" in [item["state"] for item in record["history"]]
    assert run.ledger.read(DAY)["events"]["fixed:1540:a_daily_primary"]["state"] == "MISSED"


@pytest.mark.parametrize("fault", ["wrong_top_generation", "missing_formula", "missing_prefix",
                                  "previous_window", "next_date", "future_completion"])
def test_owner_completion_declines_unbound_exports(capture_home, pinned_calendar, monkeypatch, fault):
    run = Run(capture_home, pinned_calendar, _at(DAY, "17:36:21"), origin="NATURAL_ADMITTED_OWNER")
    source, authority, top = _owner_completion_source(
        run, pinned_calendar, monkeypatch, wrong_top_generation=fault == "wrong_top_generation",
    )
    completed = run.now
    if fault == "missing_formula":
        folder = run.owner.inputs / DAY / "authority" / authority["generation"]
        (folder / (authority["formula_evaluation_sha256"] + ".json")).unlink()
    if fault == "missing_prefix":
        folder = run.owner.inputs / DAY / "authority" / authority["generation"]
        ref = next(iter(authority["members"].values()))
        (folder / (ref["sha256"] + ".json")).unlink()
    if fault == "previous_window":
        completed = _at(DAY, "16:09:59")
    if fault == "next_date":
        run.now = _at(TARGET, "00:01:00")
    if fault == "future_completion":
        completed += timedelta(seconds=1)
    with pytest.raises((OSError, ValueError)):
        submit_a_workbench_completion(run.cfg, DAY, source, top200_raw=top, completed_at=completed,
                                      calendar=pinned_calendar, clock=lambda: run.now)
    assert not list((run.owner.inputs / DAY / "staged").glob("*.json"))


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


def test_managed_day_retains_exact_quotes_with_28_independent_chart_or_score_gaps(capture_home, pinned_calendar, monkeypatch):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:39:59"), origin="NATURAL_ADMITTED_OWNER")
    source, authority, path = _managed_source(run, monkeypatch)
    source["rows"].extend(
        {"symbol": f"{symbol}.SZ", "close": 9.0, "reference_pre_close": 10.0, "amount_cny": 1_000}
        for symbol in range(300000, 300000 + 5572 - len(source["rows"]))
    )
    no_quote = {f"{symbol}.SZ" for symbol in range(309000, 309007)}
    selector_sha = source["source_refs"]["selector_close"]["sha256"]
    source["source_refs"]["top200_owner"] = {
        "sha256": selector_sha, "provenance": "fixture official exact day close", "source_date": DAY,
        "rank_basis": "CLOSE_GAIN_DESC_SYMBOL_ASC", "directory_count": len(source["rows"]) + len(no_quote),
        "missing_quote_count": len(no_quote), "eligible_count": len(source["rows"]),
        "official_input_sha256": "arbitrary-unbound-text",
    }
    others = [code for code in sorted(authority["members"]) if code not in {STOCK, PEER, PERFECT_ONLY}]
    negative = {STOCK, *others[:21]}
    short = set(others[21:24])
    missing_close = set(others[24:26])
    bbi = others[26]
    for row in source["rows"]:
        row["official_close_rank_eligible"] = True
        if row["symbol"] not in missing_close:
            row["canonical_close_quote"] = {
                "source_selector_sha256": selector_sha, "close": row["close"], "amount_cny": row["amount_cny"],
                "reference_pre_close": row["reference_pre_close"],
            }
    for symbol in negative | short | missing_close | {bbi}:
        previous = authority["members"][symbol]
        fragment = json.loads((path.parent / (previous["sha256"] + ".json")).read_bytes())
        bars = fragment["bars"]
        if symbol in negative:
            bars[0].update(open="0", low="-1", high="0", close="0")
            if symbol == STOCK:
                bars[2].update(open="0", low="-1", high="0", close="0")
                excluded_dates = {str(bar["trade_date"]) for bar in bars[:3]}
        elif symbol in short:
            bars = bars[-119:]
        elif symbol in missing_close:
            bars = bars[:-1]
        else:
            for bar in bars[-24:]:
                bar.update(open="11.00", close="11.00", low="10.98", high="11.02")
        fragment["bars"] = bars
        ref, _ = _protected_member(run, fragment)
        date_text = str(bars[0]["trade_date"])
        engine_rows = [{k: v for k, v in bar.items() if k != "amount_cny"} for bar in bars]
        authority["members"][symbol] = {**ref, "rows": len(bars),
            "first_date": f"{date_text[:4]}-{date_text[4:6]}-{date_text[6:]}",
            "prefix_sha256": sha256(json_bytes(engine_rows).removesuffix(b"\n")).hexdigest()}
    authority["session_rows_sha256"] = _digest(source["rows"])
    ref, _ = _protected_member(run, authority)
    source["authority_panel"]["sha256"] = ref["sha256"]
    _stage(run.owner, DAY, ROLE, "15:39:55", source)
    report = run.tick("15:40:00", "a_daily_primary")
    record = run.owner.publications.read(DAY, "workbench", "daily")
    assert record is not None, report
    assert record["payload"]["status"] == "PARTIAL"
    display = record["payload"]["display_readiness"]
    assert display["snapshot_status"] == "READY"
    assert display["complete_count"] == display["required_count"] - 28
    assert display["snapshot_quote_count"] == display["required_count"] - 2
    assert set(display["reasons_by_symbol"]) == negative | short | missing_close | {bbi}
    assert display["reasons_by_symbol"][STOCK] == dict.fromkeys(
        ("daily_k", "original_d35c", "five_score"), "WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE")
    assert all(display["reasons_by_symbol"][symbol]["daily_k"] == "WORKBENCH_QFQ_EXACT_120_WINDOW_TOO_SHORT"
               for symbol in short)
    assert all(display["reasons_by_symbol"][symbol]["daily_k"] == "WORKBENCH_QFQ_EXACT_CLOSE_BAR_MISSING"
               and display["reasons_by_symbol"][symbol]["source_close"] == "WORKBENCH_BOUND_ARTIFACT_UNAVAILABLE"
               for symbol in missing_close)
    assert display["reasons_by_symbol"][bbi] == {"five_score": "BBI_EQUALITY_UNRESOLVED"}
    with TestClient(create_app(config=run.cfg, default_ui_compat=True)) as api:
        base = f"/api/v4/research/workbench/days/{DAY}"
        day = api.get(base).json()
        params = {"revision": day["revision"]}
        top = api.get(base + "/top200", params=params).json()
        assert top["directory_count"] == 5579 and top["valid_quote_count"] == 5572 and top["missing_quote_count"] == 7
        assert no_quote.isdisjoint(item["symbol"] for item in top["top200"])
        assert day["source_close_reference"]["rows"][STOCK]["price"] == 11
        assert day["d35c_coverage"]["symbols"][STOCK]["reason"] == "WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE"
        assert "official_close_reference" not in day
        assert missing_close.isdisjoint(day["source_close_reference"]["rows"])
        for symbol in (STOCK, min(short), min(missing_close)):
            chart = api.get(base + f"/formula-daily-k/{symbol}", params={**params, "limit": 120}).json()
            score = api.get(base + f"/single-research/{symbol}", params=params).json()
            reasons = display["reasons_by_symbol"][symbol]
            assert "original_marks" not in chart
            if symbol == STOCK:
                assert chart["status"] == "PARTIAL_TRUNCATED_NON_POSITIVE_QFQ"
                assert chart["truncation"]["discarded_rows"] == 3
                assert chart["truncation"]["prefix"] == authority["members"][symbol]
                assert len(chart["rows"]) == chart["truncation"]["positive_suffix_rows"] == 117
                assert excluded_dates.isdisjoint(row["trade_date"] for row in chart["rows"])
                assert all(min(row[key] for key in ("open", "high", "low", "close")) > 0 for row in chart["rows"])
                assert chart["rows"][-1]["close"] == day["source_close_reference"]["rows"][symbol]["price"]
                assert chart["d35c_coverage"]["status"] == "CANNOT_CONFIRM"
                small = api.get(base + f"/formula-daily-k/{symbol}", params={**params, "limit": 3}).json()
                assert small["rows"] == chart["rows"][-3:]
            else:
                assert chart["rows"] == []
            assert chart["cannot_confirm"] == [reasons["daily_k"]]
            assert chart["d35c_coverage"]["reason"] == reasons["original_d35c"]
            assert score["row"] is None and score["reason"] == reasons["five_score"]
        short_chart = api.get(base + f"/formula-daily-k/{min(short)}", params={**params, "limit": 60}).json()
        assert short_chart["status"] == "READY" and len(short_chart["rows"]) == 60
        assert short_chart["original_marks"]["lines"]["白线"]
        assert short_chart["rows"][-1]["trade_date"] == DAY.replace("-", "")
        chart = api.get(base + f"/formula-daily-k/{bbi}", params=params).json()
        assert chart["status"] == "READY" and len(chart["rows"]) == 120
        assert api.get(base + f"/single-research/{bbi}", params=params).json()["reason"] == "BBI_EQUALITY_UNRESOLVED"
        assert api.get(base + f"/single-research/{PEER}", params=params).json()["status"] == "MATERIALIZED"

        broken = path.parent / (authority["members"][STOCK]["sha256"] + ".json")
        broken.write_bytes(broken.read_bytes() + b" ")
        gap = api.get(base + f"/formula-daily-k/{STOCK}", params=params).json()
        assert gap["status"] == "CANNOT_CONFIRM" and gap["rows"] == []


@pytest.mark.parametrize("defect", ["valid", "same_identity", "replacement_unavailable", "future_delist", "notice_bad_host"])
def test_dated_owner_backfill_keeps_alias_out_of_no_trade_stock_count(defect):
    source = {"authority_panel": {"generation": "a" * 64, "input_sha256": "b" * 64},
              "source_refs": {"top200_owner": {}, "selector_close": {"sha256": "a" * 64}}}
    receipt = _verified_backfill(source, _at(TARGET, "00:12:23"))
    existing = receipt["gap_rows"][0]
    existing["symbol"] = "920023.BJ"
    authority = a_daily_verified_backfill
    alias = {"symbol": "832023.BJ", "owner_classification": "QUARANTINED",
             "owner_reason": authority.ALIAS_REASON, "disposition": authority.ALIAS_DISPOSITION,
             "business_status": "SUPERSEDED_IDENTITY", "evidence_code": "BSE_ALIAS_EXCLUDED",
             "alias_proof": {"replacement_symbol": "920023.BJ", "effective_date": "2025-10-09",
                             "crosswalk_sha256": authority.ALIAS_FACT_ASSET_SHA,
                             "review_sha256": authority.ALIAS_FACT_REVIEW_SHA,
                             "replacement_status": existing["disposition"]}}
    delisted = {"symbol": "688121.SH", "owner_classification": "QUARANTINED", "owner_reason": "TARGET_DATE_MISSING",
                "disposition": "VERIFIED_LIFECYCLE_DELISTED", "business_status": "SUSPENDED_OR_DELISTED",
                "evidence_code": "NO_TRADE_EXEMPT", "lifecycle_effective_date": DAY.replace("-", ""),
                "delisting_proof": {"schema": authority.DELISTING_PROOF_SCHEMA, "source_date": DAY, "symbol": "688121.SH",
                                    "delisting_effective_date": DAY.replace("-", ""),
                                    "notice": {"path": "/fixture/issuer.pdf", "url": "https://www.hkex.com.hk/issuer.pdf",
                                               "sha256": "1" * 64}}}
    receipt["identity"]["supplemental_delisting_sha256"] = "2" * 64
    receipt.update(eligible_target_count=5575, security_eligible_count=5574,
                   verified_no_trade_or_delisted_count=2, verified_identity_alias_count=1)
    receipt["gap_rows"].extend((alias, delisted))
    if defect == "valid":
        projection = backfill_source_reference(json_bytes(receipt))
        assert projection["eligible_target_count"] == 5575
        assert projection["security_eligible_count"] == 5574
        assert {row["symbol"] for row in projection["no_trade_exemptions"]} == {"920023.BJ", "688121.SH"}
        assert [row["symbol"] for row in projection["excluded_identity_aliases"]] == ["832023.BJ"]
    else:
        if defect == "same_identity":
            alias["alias_proof"]["replacement_symbol"] = alias["symbol"]
        elif defect == "replacement_unavailable":
            alias["alias_proof"]["replacement_symbol"] = "920024.BJ"
        elif defect == "future_delist":
            delisted["delisting_proof"]["delisting_effective_date"] = TARGET.replace("-", "")
        else:
            delisted["delisting_proof"]["notice"]["url"] = "https://mock.invalid/issuer.pdf"
        with pytest.raises(ValueError, match="A_BACKFILL_"):
            backfill_source_reference(json_bytes(receipt))


@pytest.mark.parametrize("defect", ["match", "different_date", "receipt", "descriptor", "package", "real_host"])
def test_only_reviewed_hostless_original_transport_is_adapted(defect):
    module = a_daily_verified_backfill
    target, receipt, descriptor, package = module._HOSTLESS_G4DAY
    sync = {"authority": {"host": None, "official_daily_source": {
          "source_kind": "OFFICIAL_G4DAY", "input_ref": {"sha256": descriptor}, "package": {"sha256": package}}}}
    if defect == "different_date":
        target -= 1
    elif defect == "receipt":
        receipt = "f" * 64
    elif defect == "descriptor":
        sync["authority"]["official_daily_source"]["input_ref"]["sha256"] = "f" * 64
    elif defect == "package":
        sync["authority"]["official_daily_source"]["package"]["sha256"] = "f" * 64
    elif defect == "real_host":
        sync["authority"]["host"] = "unrelated host"
    original_bytes = json_bytes(sync)
    normalized, proof = module._legacy_provider_input(sync, target, receipt, "OFFICIAL_G4DAY")
    if defect == "match":
        assert normalized["authority"]["host"] == "OFFICIAL_G4DAY"
        assert proof == {"original_host": None, "verified_transport": "OFFICIAL_G4DAY",
                         "descriptor_sha256": descriptor, "package_sha256": package}
    else:
        assert normalized is sync and proof is None
    assert json_bytes(sync) == original_bytes


def test_exact_stock_detail_resolves_positive_suffix_outside_formula_and_rank_rosters(
    capture_home, pinned_calendar, monkeypatch,
):
    run = Run(capture_home, pinned_calendar, _at(DAY, "15:39:59"), origin="NATURAL_ADMITTED_OWNER")
    source, authority, _ = _managed_source(run, monkeypatch, official_source=True)
    ref = source["authority_panel"]
    root = run.owner.inputs / DAY / "authority" / ref["generation"]
    stock = next(row for row in source["rows"] if row["symbol"] == STOCK)
    detail = "600823.SH"
    source["rows"].append({**stock, "symbol": detail, "name": "测试证券",
                           "official_close_rank_eligible": False,
                           "group_states": dict.fromkeys(stock["group_states"], "FALSE")})
    source["source_refs"]["top200_owner"]["directory_count"] += 1
    original = authority["members"][STOCK]
    fragment = json.loads((root / f"{original['sha256']}.json").read_bytes())
    fragment["symbol"] = detail
    bars = fragment["bars"]
    bars[0].update(open="0", low="-1", high="0", close="0")
    raw_ref, _ = _protected_member(run, fragment)
    engine = [{key: value for key, value in bar.items() if key != "amount_cny"} for bar in bars]
    authority["members"][detail] = {**original, **raw_ref,
        "prefix_sha256": sha256(json_bytes(engine).removesuffix(b"\n")).hexdigest()}
    ref_body = {"source_date": DAY, "members": {detail: raw_ref["sha256"]}}
    source["source_refs"][STOCK_DETAIL_ROLE] = {**ref_body, "sha256": _digest(ref_body), "provenance": "fixture owner"}
    authority["session_rows_sha256"] = _digest(source["rows"])
    raw_ref, _ = _protected_member(run, authority)
    ref["sha256"] = raw_ref["sha256"]
    _stage(run.owner, DAY, ROLE, "15:39:55", source)
    report = run.tick("15:40:00", "a_daily_primary")
    record = run.owner.publications.read(DAY, "workbench", "daily")
    assert record is not None, report
    with TestClient(create_app(config=run.cfg, default_ui_compat=True)) as api:
        base = f"/api/v4/research/workbench/days/{DAY}"
        day = api.get(base).json()
        assert day["stock_detail_names"] == {detail: "测试证券"}
        assert detail not in {row["symbol"] for row in day["rows"]}
        assert detail not in {row["symbol"] for row in api.get(base + "/top200").json()["top200"]}
        for size in (60, 120):
            chart = api.get(base + f"/formula-daily-k/{detail}", params={"limit": size}).json()
            assert chart["status"] == "PARTIAL_TRUNCATED_NON_POSITIVE_QFQ"
            assert chart["symbol"] == detail and chart["rows"][-1]["trade_date"] == DAY.replace("-", "")
            assert len(chart["rows"]) == min(size, len(bars) - 1)
            assert chart["cannot_confirm"] == ["WORKBENCH_QFQ_HISTORICAL_NONPOSITIVE"]
            assert "original_marks" not in chart


def test_pinned_price_only_canary_can_acquire_derived_detail_without_joining_rosters(tmp_path, monkeypatch):
    from v4_core.read_models import workbench_native

    symbol, prefix = "600004.SH", "a" * 64
    record = {"payload": {
        "source_refs": {workbench_native.CHART_ONLY_CANARY_ROLE: {"symbol": symbol, "sha256": prefix},
                        STOCK_DETAIL_ROLE: {"members": {symbol: prefix}}},
        "history_sha256": {symbol: "b" * 64},
        "d35c_coverage": {"symbols": {}}, "rows": [], "top200": [],
    }}

    def chart(_root, _record, requested, limit):
        days = [day.strftime("%Y%m%d") for day in _dates(limit)]
        return {"symbol": requested, "status": "READY", "identity": "same",
                "rows": [{"trade_date": day} for day in days], "d35c_coverage": {"groups": []},
                "original_marks": {"identity": "same", "status": "READY",
                                   "lines": {name: [{"trade_date": day, "y": "5.0"} for day in days]
                                             for name in ("白线", "黄线")}}}

    monkeypatch.setattr(workbench_native, "native_daily_chart", chart)
    bound = lambda value: value.get("identity") == "same"
    workbench_native._verify_price_only_canary(tmp_path, record, bound, DAY.replace("-", ""))
    record["payload"]["rows"].append({"symbol": symbol})
    with pytest.raises(workbench_native.DisplayReadbackFailure, match="SCOPE_CONFLICT"):
        workbench_native._verify_price_only_canary(tmp_path, record, bound, DAY.replace("-", ""))
    record["payload"]["rows"].clear()
    record["payload"]["source_refs"][STOCK_DETAIL_ROLE]["members"][symbol] = "c" * 64
    with pytest.raises(workbench_native.DisplayReadbackFailure, match="SCOPE_CONFLICT"):
        workbench_native._verify_price_only_canary(tmp_path, record, bound, DAY.replace("-", ""))


@pytest.mark.parametrize("defect", ["valid", "old_date", "other_symbol", "other_generation", "staged_ref", "prefix_sha"])
def test_chart_only_canary_uses_dated_signed_prefix_without_roster_changes(tmp_path, monkeypatch, defect):
    from v4_core.read_models import workbench_native

    source_date, code, generation = workbench_native._CHART_ONLY_CANARY
    source_input_sha = "1" * 64
    authority = {"generation": generation, "input_sha256": source_input_sha, "sha256": "2" * 64}
    end = date.fromisoformat(source_date)
    rows = [{"trade_date": int((end - timedelta(days=offset)).strftime("%Y%m%d")), "open": "10", "low": "9",
             "high": "12", "close": "11", "vol": "1000", "amount_cny": "11000"}
            for offset in reversed(range(120))]
    prefix = {"schema": PREFIX_SCHEMA, "symbol": code, "market": "A", "source_date": source_date,
              "generation": generation, "input_sha256": source_input_sha, "bars": rows, **SAFETY_FLAGS}
    raw = json_bytes(prefix)
    digest = sha256(raw).hexdigest()
    folder = tmp_path / "native_inputs" / source_date / "authority" / generation
    folder.mkdir(parents=True)
    (folder / f"{digest}.json").write_bytes(raw)
    price_only_ref = {"source_date": source_date, "symbol": code, "sha256": digest,
                      "provenance": "synthetic exact selector test"}
    refs = {workbench_native.CHART_ONLY_CANARY_ROLE: price_only_ref,
            "formula_evaluation": {"sha256": "3" * 64}, "selector_close": {"sha256": "4" * 64}}
    staged = {"schema": MANAGED_SCHEMA, "authority_panel": authority, "source_refs": refs,
              "observation_date": "2026-12-08", "history_price_basis": "QFQ_ASOF_20261207",
              "history_volume_basis": "QFQ_EVENT_VOLUME"}
    staged_raw = json_bytes(staged)
    staged_sha = sha256(staged_raw).hexdigest()
    staged_folder = tmp_path / "native_inputs" / source_date / "staged"
    staged_folder.mkdir()
    (staged_folder / f"{staged_sha}.json").write_bytes(staged_raw)
    engine = [{k: v for k, v in bar.items() if k != "amount_cny"} for bar in rows]
    root = {"generation": generation, "input_sha256": source_input_sha, "members": {
        code: {"sha256": digest, "prefix_sha256": sha256(json_bytes(engine).removesuffix(b"\n")).hexdigest(),
               "rows": len(rows), "first_date": (end - timedelta(days=119)).isoformat()}
    }}
    monkeypatch.setattr(workbench_native, "read_authority_manifest", lambda *args: root)
    record = {"trade_date": source_date, "publication_id": "5" * 64, "input_sha256": staged_sha,
              "payload": {**staged, "d35c_coverage": {"symbols": {}}, "history_sha256": {}, "rows": [], "top200": []}}
    requested = code
    if defect == "old_date":
        record["trade_date"] = "2026-12-04"
    elif defect == "other_symbol":
        requested = "600060.SH"
    elif defect == "other_generation":
        record["payload"]["authority_panel"] = {**authority, "generation": "6" * 64}
    elif defect == "staged_ref":
        record["payload"]["source_refs"] = {**refs, workbench_native.CHART_ONLY_CANARY_ROLE: {**price_only_ref, "sha256": "7" * 64}}
    elif defect == "prefix_sha":
        (folder / f"{digest}.json").write_bytes(raw + b" ")
    before = json_bytes(record)
    chart = workbench_native.native_daily_chart(tmp_path, record, requested, 60)
    assert json_bytes(record) == before
    if defect == "valid":
        assert chart["symbol"] == requested and chart["chart_only"] is True
        assert len(chart["rows"]) == 60 and chart["rows"][-1]["trade_date"] == "20261207"
        assert chart["rows"][-1]["close"] == 11.0
        assert chart["d35c_coverage"]["groups"] == [] and "original_marks" not in chart
        assert chart["chart_source_sha256"] == digest
    else:
        assert chart["status"] == "CANNOT_CONFIRM" and chart["rows"] == []


def test_exact_display_revision_preserves_verified_backfill_pins():
    from v4_core.runner.a_daily_verified_backfill import require_trusted_backfill_pin

    day = "2026-12-07"
    proof = "ba911f087276662200051fe0378011ca4f3f41a602d29128ea2caf09653b89dc"
    previous = "4e2009341fee913bf9c2e946a18a800729fd34a89edc630c9d3fa07a3869b590"
    revision = "4df3b9a0192382e1a84442d8c17e70d339f5152e0efe0966509551ed7f4f5112"
    for sealed in (previous, revision):
        require_trusted_backfill_pin(day, proof, source_sha=sealed)
    with pytest.raises(ValueError, match="INDEPENDENT_STAGED_PIN_MISMATCH"):
        require_trusted_backfill_pin(day, proof, source_sha="f" * 64)
    with pytest.raises(ValueError, match="INDEPENDENT_RECEIPT_PIN_MISMATCH"):
        require_trusted_backfill_pin(day, "f" * 64, source_sha=revision)


@pytest.mark.parametrize("symbol", ("600060.SH", "600827.SH"))
def test_full_signed_prefix_marks_do_not_change_partial_price_window(tmp_path, monkeypatch, symbol):
    from copy import deepcopy

    from v4_core.read_models import workbench_native as reader
    from v4_core.runner.workbench_original_chart import (
        ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256, ORIGINAL_MARK_SCHEMA, chart_rows_sha256,
    )

    day = "2026-12-07"
    bars = [{"trade_date": date.isoformat(), "open": 28.0, "high": 29.0, "low": 27.0, "close": 28.54,
             "volume": 100.0, "amount_cny": 2800.0} for date in (value + (date.fromisoformat(day) - date.fromisoformat(DAY)) for value in _dates(120))]
    prefix = {"sha256": "a" * 64, "prefix_sha256": "b" * 64, "rows": 121, "first_date": "2009-09-30"}
    panel = {"sha256": "c" * 64, "generation": "d" * 64, "input_sha256": "e" * 64}
    truncation = {"prefix": prefix, "authority_panel": panel, "discarded_rows": 1, "positive_suffix_rows": 120,
                  "last_nonpositive_date": "2009-09-30"}
    input_sha = "f" * 64
    monkeypatch.setattr(reader, "_SIGNED_PREFIX_D35C_INPUT", (day, input_sha, panel["sha256"]))
    revisions = {}
    monkeypatch.setattr(reader, "_SIGNED_PREFIX_D35C_REVISIONS", revisions, raising=False)

    def set_binding(pin):
        monkeypatch.setattr(reader, "_SIGNED_PREFIX_D35C", {
            symbol: (prefix["sha256"], prefix["prefix_sha256"], pin),
        })
    monkeypatch.setattr(reader, "_truncated_authority_history", lambda *args: (bars, truncation))
    record = {"trade_date": day, "publication_id": "1" * 64, "input_sha256": input_sha,
              "payload": {"observation_date": "2026-12-08", "history_sha256": {}, "authority_panel": panel,
                          "history_price_basis": "QFQ_ASOF_20261207", "history_volume_basis": "QFQ_EVENT_VOLUME",
                          "source_refs": {"selector_close": {"sha256": "2" * 64}, "formula_evaluation": {"sha256": "3" * 64},
                                          STOCK_DETAIL_ROLE: {"members": {symbol: prefix["sha256"]}}},
                          "d35c_coverage": {"symbols": {}}}}
    points = {name: [{"trade_date": bar["trade_date"].replace("-", ""), "y": value} for bar in bars]
              for name, value in (("白线", "27.11939606435397348927248888"),
                                  ("黄线", "27.06235767543859645614035088"))}
    item = {"status": "READY", "source_kind": "DERIVED_BOUND_SELECTOR_PREFIX",
            "source_sha256": prefix["prefix_sha256"], "chart_rows_sha256": chart_rows_sha256(bars),
            "unresolved_conditions": 0, "unresolved_by_trade_date": {}, "lines": points, "marks": []}
    bundle = {"schema": ORIGINAL_MARK_SCHEMA, "engine_sha256": ORIGINAL_ENGINE_SHA256,
              "formula_sha256": ORIGINAL_FORMULA_SHA256, "source_date": day, "published_input_sha256": input_sha,
              "authority_panel": panel, "prefix": prefix, "historical_PIT": False, "price_basis": "QFQ_ASOF_20261207",
              "volume_basis": "QFQ_EVENT_VOLUME", "items": {symbol: item}, **SAFETY_FLAGS}
    before = reader.native_daily_chart(tmp_path, record, symbol, 120)
    raw = json_bytes(bundle)
    pin = sha256(raw).hexdigest()
    path = tmp_path / "native_inputs" / day / "staged" / f"{pin}.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    set_binding(pin)
    for limit in (60, 120):
        chart = reader.native_daily_chart(tmp_path, record, symbol, limit)
        assert chart["status"] == before["status"] == reader.PARTIAL_POSITIVE_QFQ
        assert chart["rows"] == before["rows"][-limit:]
        assert chart["truncation"] == truncation
        assert chart["d35c_coverage"]["status"] == "CANNOT_CONFIRM"
        marks = chart["original_marks"]
        assert marks["status"] == "READY" and marks["source_sha256"] == prefix["prefix_sha256"]
        assert marks["lines"] == {name: values[-limit:] for name, values in points.items()}
    for mismatch in ("published_input_sha256", "formula_sha256", "engine_sha256"):
        forged = deepcopy(bundle)
        forged[mismatch] = "7" * 64
        changed = json_bytes(forged)
        drift = sha256(changed).hexdigest()
        path.with_name(f"{drift}.json").write_bytes(changed)
        set_binding(drift)
        assert reader.native_daily_chart(tmp_path, record, symbol, 120) == before
    set_binding(pin)
    revision, revision_panel = "8" * 64, {**panel, "sha256": "9" * 64}
    revised_bundle = {**bundle, "published_input_sha256": revision, "authority_panel": revision_panel}
    revised_raw = json_bytes(revised_bundle)
    revised_pin = sha256(revised_raw).hexdigest()
    path.with_name(f"{revised_pin}.json").write_bytes(revised_raw)
    revisions[day, revision, revision_panel["sha256"]] = {symbol: revised_pin}
    revised_record = {**record, "input_sha256": revision, "payload": {**record["payload"], "authority_panel": revision_panel}}
    revised_truncation = {**truncation, "authority_panel": revision_panel}
    monkeypatch.setattr(reader, "_truncated_authority_history", lambda *args: (bars, revised_truncation))
    revised = reader.native_daily_chart(tmp_path, revised_record, symbol, 120)
    assert revised["rows"] == before["rows"]
    assert revised["original_marks"]["lines"] == points
    assert "original_marks" not in reader.native_daily_chart(tmp_path, record, symbol, 120)
    monkeypatch.setattr(reader, "_truncated_authority_history", lambda *args: (bars, truncation))
    assert "original_marks" not in reader.native_daily_chart(tmp_path, revised_record, symbol, 120)
    record["input_sha256"] = "7" * 64
    assert "original_marks" not in reader.native_daily_chart(tmp_path, record, symbol, 120)
    record["input_sha256"] = input_sha
    path.write_bytes(raw + b" ")
    assert reader.native_daily_chart(tmp_path, record, symbol, 120) == before
