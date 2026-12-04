"""Scheduled exact-source bindings against an isolated synthetic evidence home."""

from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import pytest

from test_v4_act032h_native_workbench import DAY as CLOSE_DAY, PEER, STOCK, _close_input
from test_v4_act032m_natural_chain import membership_payload, pool_publication
from test_v4_act032p_d1_chain import stage_drop
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar
from v4_core.config import V4Config
from v4_core.api.app import create_app
from v4_core.contracts.workbench import CONTEXT_ROLE, ROLE as WORKBENCH_ROLE, SAFETY_FLAGS
from v4_core.contracts.workflows import SAFE
from v4_core.publications import read_json_file
from v4_core.read_models import workbench_native
from v4_core.runner.native_capture import collect_native_inputs
from v4_core.runner import native_source_capture
from v4_core.runner.native_source_capture import _SSE_PAGE, _SZSE_PAGE
from v4_core.runner.native_workbench import _display_readiness
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner
from v4_core.runner.workbench_original_chart import (
    ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256, ORIGINAL_MARK_SCHEMA, chart_rows_sha256,
)


def _at(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}+08:00")


def _stage(owner, day, role, time, payload):
    observed = _at(day, time).isoformat()
    return stage_drop(owner, day, role, {**payload, "observed_at": observed, "source_timestamp": observed})


def _display_close_input(owner, *, empty_groups=False):
    product = _close_input()
    target = date.fromisoformat(CLOSE_DAY)
    dates = []
    while len(dates) < 120:
        if target.weekday() < 5:
            dates.append(target.isoformat())
        target -= timedelta(days=1)
    dates.reverse()
    basis, volume = "QFQ_ASOF_20261130", "QFQ_EVENT_VOLUME"
    product.update(history_price_basis=basis, history_volume_basis=volume)
    refs = product["source_refs"]
    refs["history"] = {"sha256": "a" * 64, "provenance": "verified fixture adjusted history"}
    refs["formula_evaluation"].update(
        numeric_generation="e" * 64, numeric_input_sha256="f" * 64, numeric_manifest_sha256="1" * 64,
        numeric_selector_sha256="2" * 64, parser_sha256=ORIGINAL_ENGINE_SHA256,
        group_counts={"b23_entry": 0 if empty_groups else 1, "pb2_confirm": 0 if empty_groups else 1},
    )
    items = {}
    for row in product["rows"]:
        symbol, close = row["symbol"], row["close"]
        if empty_groups:
            row["group_states"] = {"b23_entry": "FALSE", "pb2_confirm": "FALSE"}
        bars = []
        for index, trading_day in enumerate(dates):
            price = close + (index % 6 - 5) / 10
            bars.append({"trade_date": trading_day, "open": price, "high": price + 0.02, "low": price - 0.02,
                         "close": price, "volume": 1000, "amount_cny": row["amount_cny"]})
        product["history"][symbol] = bars
        items[symbol] = {
            "status": "READY", "unresolved_conditions": 0, "source_kind": "DERIVED_BOUND_SELECTOR_PREFIX",
            "source_sha256": "3" * 64, "chart_rows_sha256": chart_rows_sha256(bars), "marks": [],
            "lines": {name: [{"trade_date": bar["trade_date"].replace("-", ""),
                              "y": str(bar["close"] + offset)} for bar in bars]
                      for name, offset in (("白线", 0.01), ("黄线", 0.02))},
        }
    bundle = {
        "schema": ORIGINAL_MARK_SCHEMA, "formula_sha256": ORIGINAL_FORMULA_SHA256,
        "engine_sha256": ORIGINAL_ENGINE_SHA256, "source_date": CLOSE_DAY, "historical_PIT": False,
        "generation": "e" * 64, "input_sha256": "f" * 64, "formula_group_sha256": "b" * 64,
        "numeric_manifest": {"sha256": "1" * 64}, "selector": {"sha256": "2" * 64},
        "snapshot": {"sha256": "a" * 64}, "price_basis": basis, "volume_basis": volume,
        "roster_symbols_sha256": sha256(json.dumps(sorted(items), separators=(",", ":")).encode()).hexdigest(),
        "items": items, **SAFETY_FLAGS,
    }
    blob = json_bytes(bundle)
    digest = sha256(blob).hexdigest()
    path = owner.inputs / CLOSE_DAY / "staged" / f"{digest}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    refs["original_d35c"] = {"sha256": digest, "provenance": "bound fixture canonical original formula output"}
    return product


class Run:
    def __init__(self, home, calendar, now, *, origin="CONTROLLED_ADMITTED_OWNER"):
        self.cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
        self.owner = WorkflowOwner(self.cfg)
        self.ledger = PlanLedger(self.cfg.logs_dir / "plan_ledger", origin=origin)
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


@pytest.mark.parametrize(("source_state", "expected"), [
    ("not_admitted", "A_DAILY_PREFLIGHT_INPUT_NOT_ADMITTED"),
    ("admitted", "A_DAILY_PREFLIGHT_RUNTIME_INPUT_VERIFIED"),
    ("wrong_observation", "WORKBENCH_OBSERVATION_DATE_INVALID"),
    ("before_close", "A_DAILY_RUNTIME_SOURCE_PRE_CLOSE"),
    ("changed_bytes", "CAPTURE_MEMBER_DIGEST_MISMATCH"),
])
def test_1530_lightweight_close_preflight_uses_admitted_runtime_scope(capture_home, pinned_calendar, source_state, expected):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:29:59"))
    source_sha = None
    if source_state != "not_admitted":
        source = _close_input()
        if source_state == "wrong_observation":
            source["observation_date"] = "2026-12-02"
        observed = "14:59:55" if source_state == "before_close" else "15:29:55"
        pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, observed, source)
        receipt = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
        assert receipt["admission"] != "NOT_RUN"
        binding = run.owner._manifest(CLOSE_DAY)[WORKBENCH_ROLE]
        source_sha = binding["sha256"]
        if source_state == "changed_bytes":
            (run.owner.inputs / CLOSE_DAY / binding["path"]).write_bytes(b"{}")
    events = run.tick("15:30:00")
    close = events[f"{CLOSE_DAY}/fixed:1530:a_daily_preflight"]
    assert f"{CLOSE_DAY}/fixed:1530:hourly_research" in events
    assert close["status"] == ("DONE" if source_state == "admitted" else "PARTIAL")
    assert close["reason"] == expected
    assert close["refs"][0] == f"calendar:A:{CLOSE_DAY}:{pinned_calendar.sha256}"
    if source_state == "admitted":
        assert close["refs"] == [close["refs"][0], f"input:workbench/daily:{source_sha}"]
    else:
        assert len(close["refs"]) == 1
    assert run.owner.publications.manifests.active() is None
    assert not (run.cfg.data_dir / "workbench_history").exists()


def test_preflight_does_not_follow_a_runtime_member_symlink(capture_home, pinned_calendar, tmp_path):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:29:59"))
    pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:29:55", _close_input())
    assert collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)["admission"] != "NOT_RUN"
    binding = run.owner._manifest(CLOSE_DAY)[WORKBENCH_ROLE]
    path = run.owner.inputs / CLOSE_DAY / binding["path"]
    outside = tmp_path / "matching-content.json"
    outside.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(outside)

    close = run.tick("15:30:00", "a_daily_preflight")
    assert close["status"] == "PARTIAL"
    assert close["reason"].startswith("OSERROR:")
    assert len(close["refs"]) == 1 and close["refs"][0].startswith("calendar:A:")
    assert run.owner.publications.manifests.active() is None


@pytest.mark.parametrize("empty_groups", [False, True])
def test_scheduled_display_commit_reads_exact_final_artifacts(capture_home, pinned_calendar, empty_groups):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:39:59"))
    product = _display_close_input(run.owner, empty_groups=empty_groups)
    pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:39:55", product)
    admitted = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
    input_sha = admitted["sources"][WORKBENCH_ROLE]["sha256"]
    run.tick("15:40:00", "a_daily_primary")
    daily = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    assert daily["payload"]["status"] == "READY"
    readiness = daily["payload"]["display_readiness"]
    assert readiness["status"] == "READY"
    groups = {"top200": min(row["symbol"] for row in daily["payload"]["top200"])}
    if not empty_groups:
        groups.update(b23_entry=STOCK, pb2_confirm=PEER)
    assert readiness["canaries_by_group"] == groups
    assert set(groups.values()) <= set(readiness["canary_symbols"])
    assert len(readiness["canary_symbols"]) >= 3
    original = product["source_refs"]["original_d35c"]["sha256"]
    for relative in (f"staged/{original}.json", f"inbox/payloads/{input_sha}.json"):
        (run.owner.inputs / CLOSE_DAY / relative).unlink()
    with TestClient(create_app(config=run.cfg, default_ui_compat=True)) as api:
        base = f"/api/v4/research/workbench/days/{CLOSE_DAY}"
        day = api.get(base).json()
        label = "READY_EMPTY" if empty_groups else "READY"
        assert day["status"] == "READY" and day["formula_groups"]["status"] == label
        assert day["formula_groups"]["group_counts"] == product["source_refs"]["formula_evaluation"]["group_counts"]
        params = {"revision": day["revision"]}
        assert api.get(base, params=params).json() == day
        top200 = api.get(base + "/top200", params=params).json()
        assert top200["top200_count"] == 200
        top_only = next(row["symbol"] for row in top200["top200"] if row["symbol"] not in {STOCK, PEER})
        for symbol in (STOCK, PEER, top_only):
            if empty_groups and symbol not in {row["symbol"] for row in top200["top200"]}:
                continue
            price = day["source_close_reference"]["rows"][symbol]
            assert price["price"] > 0 and price["amount_source"] == 100_000
            assert price["change_percent_source"] > 0
            chart = api.get(base + f"/formula-daily-k/{symbol}", params=params)
            assert chart.status_code == 200
            bars = chart.json()
            assert bars["status"] == "READY" and len(bars["rows"]) == 120
            assert bars["rows"][-1]["trade_date"] == CLOSE_DAY.replace("-", "")
            assert bars["rows"][-1]["close"] == price["price"]
            assert bars["original_marks"]["status"] == "READY"
            assert set(bars["original_marks"]["lines"]) == {"白线", "黄线"}
            assert bars["original_marks"]["sidecar"]["path"].endswith(f"/{symbol}/{CLOSE_DAY}-{input_sha}-display.json")
            short = api.get(base + f"/formula-daily-k/{symbol}", params={**params, "limit": 60}).json()
            assert len(short["rows"]) == 60
            assert all(len(points) == 60 and all(point["y"] is not None for point in points)
                       for points in short["original_marks"]["lines"].values())
            research = api.get(base + f"/single-research/{symbol}", params=params).json()
            assert research["status"] == "MATERIALIZED"
            assert research["row"]["hold_score"]["kb_hold_score_status"] == "COMPLETE"
            for body in (bars, research, top200):
                assert all(body[key] == day[key] for key in ("generation", "input_sha256", "numeric_manifest"))


@pytest.mark.parametrize("broken", [
    "quote_only", "list_without_history", "shared_formula_drift", "systemic_single_survivor", "private_stock_gap",
])
def test_scheduled_display_gate_isolates_private_gaps_and_preserves_prior_pointer(capture_home, pinned_calendar, broken):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:39:59"))
    earlier = run.owner.publications.publish(
        CLOSE_DAY, "workbench", "daily", {"status": "PARTIAL", "observation_date": "2026-12-01"},
        input_sha256="1" * 64, observed_at=_at(CLOSE_DAY, "15:20:00").isoformat(),
        mode="BACKFILL", run_id="previous-workbench",
    )
    if broken == "quote_only":
        product = _close_input(include_formula=False)
        reason = "WORKBENCH_REQUIRED_FORMULA_GROUPS_UNAVAILABLE"
    elif broken == "list_without_history":
        product = _close_input()
        del product["history"]
        reason = "WORKBENCH_REQUIRED_DISPLAY_ARTIFACTS_UNAVAILABLE:daily_k"
    else:
        product = _display_close_input(run.owner)
        if broken == "shared_formula_drift":
            pin = product["source_refs"]["original_d35c"]["sha256"]
            (run.owner.inputs / CLOSE_DAY / "staged" / f"{pin}.json").write_bytes(b"{}")
            reason = "WORKBENCH_D35C_BUNDLE_SHA256_MISMATCH"
        elif broken == "systemic_single_survivor":
            product["history"] = {PEER: product["history"][PEER]}
            reason = "WORKBENCH_DISPLAY_COVERAGE_BELOW_MINIMUM:1/200"
        else:
            del product["history"][STOCK]
    staged = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:39:55", product)
    collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=staged, admit=True, clock=lambda: run.now)
    stage = run.tick("15:40:00", "a_daily_primary")
    result = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    if broken != "private_stock_gap":
        assert result == earlier
        assert reason in stage["reason"]
        return
    assert result["publication_id"] != earlier["publication_id"]
    body = result["payload"]
    assert len(body["top200"]) == 200
    assert body["status"] == "PARTIAL"
    assert body["display_readiness"]["complete_count"] == body["display_readiness"]["required_count"] - 1
    assert body["display_readiness"]["missing_by_symbol"] == {STOCK: ["daily_k", "original_d35c", "five_score"]}
    with TestClient(create_app(config=run.cfg, default_ui_compat=True)) as api:
        base = f"/api/v4/research/workbench/days/{CLOSE_DAY}"
        day = api.get(base).json()
        assert day["status"] == "PARTIAL"
        params = {"revision": day["revision"]}
        bad = api.get(base + f"/formula-daily-k/{STOCK}", params=params).json()
        good = api.get(base + f"/formula-daily-k/{PEER}", params=params).json()
        assert bad["status"] == "CANNOT_CONFIRM" and not bad["rows"]
        assert good["status"] == "READY" and good["original_marks"]["status"] == "READY"


@pytest.mark.parametrize("size", [1, 2])
def test_display_canary_minimum_supports_naturally_small_complete_rosters(size):
    codes = [STOCK, PEER][:size]
    scope = {symbol: ["b23_entry", "top200"] for symbol in codes}
    evidence = dict.fromkeys(codes, {"change_percent_source": 0.0})
    ready = _display_readiness({"symbols": scope}, evidence, evidence, evidence,
                              {"chart_states": dict.fromkeys(codes, "READY")}, evidence)
    assert ready["status"] == "READY"
    assert ready["canary_symbols"] == sorted(codes)
    assert ready["complete_count"] == ready["required_count"] == size


@pytest.mark.parametrize("broken", ["quote", "chart_identity", "score"])
def test_display_consumer_failure_aborts_the_staged_commit(capture_home, pinned_calendar, monkeypatch, broken):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:39:59"))
    previous = run.owner.publications.publish(
        CLOSE_DAY, "workbench", "daily", {"status": "PARTIAL", "observation_date": "2026-12-01"},
        input_sha256="1" * 64, observed_at=_at(CLOSE_DAY, "15:20:00").isoformat(),
        mode="BACKFILL", run_id="previous-workbench",
    )
    prior_commit = run.owner.publications.manifests.active().publication_id
    source = _display_close_input(run.owner)
    pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:39:55", source)
    admitted = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
    input_sha = admitted["sources"][WORKBENCH_ROLE]["sha256"]

    projection = {"quote": "day_view", "chart_identity": "native_daily_chart", "score": "single_research_view"}[broken]
    original = getattr(workbench_native, projection)
    checked = []

    def corrupt(*args, **kwargs):
        record = args[1] if broken == "chart_identity" else args[0]
        staged = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
        assert run.owner.publications.manifests.active().publication_id == prior_commit
        assert staged == record and staged["publication_id"] != previous["publication_id"]
        assert record["input_sha256"] == input_sha
        checked.append(record["publication_id"])
        result = original(*args, **kwargs)
        if broken == "quote":
            prices = result["source_close_reference"]
            result["source_close_reference"] = {
                **prices, "rows": {code: {**row, "price": float("nan")} for code, row in prices["rows"].items()},
            }
        elif broken == "chart_identity":
            result["generation"] = previous["publication_id"]
        else:
            result["status"] = "CANNOT_CONFIRM"
        return result

    monkeypatch.setattr(workbench_native, projection, corrupt)
    report = run.tick("15:40:00", "a_daily_primary")
    reason = {"quote": "QUOTE", "chart_identity": "CHART", "score": "SCORE"}[broken]
    assert checked and len(set(checked)) == 1
    assert f"WORKBENCH_DISPLAY_{reason}_READBACK_INVALID" in report["reason"]
    assert run.owner.publications.manifests.active().publication_id == prior_commit
    assert run.owner.publications.read(CLOSE_DAY, "workbench", "daily") == previous


@pytest.mark.parametrize("early", [True, False])
def test_1540_primary_and_1610_only_retry_of_exact_close(capture_home, pinned_calendar, early):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:39:59"))
    if early:
        pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:39:55", _display_close_input(run.owner))
        admitted = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
        assert admitted["admission"] != "NOT_RUN"
    first = run.tick("15:40:00", "a_daily_primary")
    initial = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    if early:
        assert first["status"] == "PARTIAL"
        assert initial["execution_mode"] == "NATURAL"
        assert initial["observed_at"] == _at(CLOSE_DAY, "15:40:00").isoformat()
        assert initial["payload"]["calendar_sha256"] == pinned_calendar.sha256
        assert initial["run_id"].endswith("-workbench-daily")
        assert f"native:workbench/daily:{initial['publication_id']}" in first["refs"]
        tempting = _close_input()
        tempting["rows"][0]["close"] = 15.0
        _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "16:09:59", tempting)
    else:
        assert first["status"] == "WAITING_INPUT"
        assert initial is None
        _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "16:09:59", _display_close_input(run.owner))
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
        assert run.owner._manifest(CLOSE_DAY)[WORKBENCH_ROLE]["sha256"] == initial["input_sha256"]
    else:
        assert final["observed_at"] == _at(CLOSE_DAY, "16:10:00").isoformat()
        assert final["payload"]["calendar_sha256"] == pinned_calendar.sha256
        assert final["run_id"].endswith("-workbench-daily")
    assert f"native:workbench/daily:{final['publication_id']}" in retry["refs"]
    assert run.tick("16:10:01", "a_daily_retry") is None


@pytest.mark.parametrize("old_state", ["wrong_observation", "partial_history", "changed_close_authority"])
def test_1610_accepts_fresh_sealed_successor_after_bad_or_partial_primary(capture_home, pinned_calendar, old_state):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:29:59"))
    old = _display_close_input(run.owner)
    if old_state == "wrong_observation":
        old["observation_date"] = "2026-12-02"
    else:
        old["history"]["600173.SH"][0]["close"] = 15.0
    pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:29:55", old)
    admitted = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
    old_source = admitted["sources"][WORKBENCH_ROLE]["sha256"]
    preflight = run.tick("15:30:00", "a_daily_preflight")
    first = run.tick("15:40:00", "a_daily_primary")
    previous = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    assert preflight["status"] == ("PARTIAL" if old_state == "wrong_observation" else "DONE")
    if old_state == "wrong_observation":
        assert first["status"] in {"FAILED", "WAITING_INPUT"} and previous is None
    else:
        assert first["status"] == "PARTIAL" and previous["payload"]["status"] == "PARTIAL"

    successor = _display_close_input(run.owner)
    if old_state == "changed_close_authority":
        successor["rows"][0]["close"] = 99.0
    new_pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "16:09:59", successor)
    drop = run.tick("16:10:00", "a_daily_retry")
    if old_state == "changed_close_authority":
        assert drop["status"] == "FAILED" and "A_DAILY_RETRY_CLOSE_AUTHORITY_CHANGED" in drop["reason"]
        assert run.owner._manifest(CLOSE_DAY)[WORKBENCH_ROLE]["sha256"] == old_source
        assert run.owner.publications.read(CLOSE_DAY, "workbench", "daily") == previous
        return
    assert drop["status"] == "DONE", drop
    newer = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    assert newer["observed_at"] == _at(CLOSE_DAY, "16:10:00").isoformat()
    assert newer["execution_mode"] == "NATURAL" and newer["payload"]["status"] == "READY"
    new_source = run.owner._manifest(CLOSE_DAY)[WORKBENCH_ROLE]["sha256"]
    assert newer["input_sha256"] == new_source and new_source != old_source
    journal, _ = read_json_file(run.owner.inputs / CLOSE_DAY, Path("manifest.json"))
    replacement = next(receipt for receipt in journal["collector_drops"].values()
                       if receipt.get("superseded_workbench_source_sha256") == old_source)
    assert replacement["calendar_sha256"] == pinned_calendar.sha256
    assert run.owner.admit_input_drop(CLOSE_DAY, replacement["sha256"], asof=run.now,
                                     a_daily_retry=(run.now, pinned_calendar))["sha256"] == replacement["sha256"]
    assert f"native:workbench/daily:{newer['publication_id']}" in drop["refs"]
    assert (run.owner.inputs / CLOSE_DAY / "staged" / f"{new_pin}.json").is_file()
    assert (run.owner.inputs / CLOSE_DAY / "inbox/payloads" / f"{old_source}.json").is_file()
    if previous:
        assert run.owner.publications.read(CLOSE_DAY, "workbench", "daily",
                                          publication_id=previous["publication_id"]) == previous


@pytest.mark.parametrize("guard", ["sealed_unpublished", "missing_sealed_receipt", "published_partial"])
def test_1610_quarantines_only_a_proven_unpublished_bad_member(capture_home, pinned_calendar, guard):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:29:59"))
    old = _display_close_input(run.owner)
    if guard == "published_partial":
        old["history"]["600173.SH"][0]["close"] = 15.0
    old_pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:29:55", old)
    captured = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=old_pin, admit=True, clock=lambda: run.now)
    old_sha = captured["sources"][WORKBENCH_ROLE]["sha256"]
    old_drop_sha = captured["drop_sha256"]
    folder = run.owner.inputs / CLOSE_DAY
    old_member = folder / "inbox/payloads" / f"{old_sha}.json"
    if guard != "published_partial":
        old_member.write_bytes(b"{}")
    if guard == "missing_sealed_receipt":
        (folder / "inbox" / f"{old_drop_sha}.json").write_bytes(b"{}")

    preflight = run.tick("15:30:00", "a_daily_preflight")
    first = run.tick("15:40:00", "a_daily_primary")
    old_record = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    if guard == "published_partial":
        assert preflight["status"] == "DONE" and first["status"] == "PARTIAL"
        assert old_record["payload"]["status"] == "PARTIAL"
        old_member.write_bytes(b"{}")
    else:
        assert preflight["status"] == "PARTIAL" and preflight["reason"] == "CAPTURE_MEMBER_DIGEST_MISMATCH"
        assert first["status"] == "WAITING_INPUT" and old_record is None

    _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "16:09:59", _display_close_input(run.owner))
    retry = run.tick("16:10:00", "a_daily_retry")
    assert old_member.read_bytes() == b"{}"
    latest = run.owner.publications.read(CLOSE_DAY, "workbench", "daily")
    if guard != "sealed_unpublished":
        reason = ("A_DAILY_RETRY_PREVIOUS_DROP_UNVERIFIED" if guard == "missing_sealed_receipt"
                  else "A_DAILY_RETRY_PREVIOUS_PRODUCT_INPUT_INVALID")
        assert retry["status"] == "FAILED" and reason in retry["reason"]
        assert run.owner._manifest(CLOSE_DAY)[WORKBENCH_ROLE]["sha256"] == old_sha
        assert latest == old_record
        return

    assert retry["status"] == "DONE" and latest["payload"]["status"] == "READY"
    assert latest["input_sha256"] != old_sha and latest["observed_at"] == _at(CLOSE_DAY, "16:10:00").isoformat()
    journal, _ = read_json_file(folder, Path("manifest.json"))
    replacement = next(receipt for receipt in journal["collector_drops"].values()
                       if receipt.get("superseded_workbench_source_sha256") == old_sha)
    assert replacement["quarantined_workbench_source_sha256"] == old_sha
    assert replacement["quarantined_workbench_drop_sha256"] == old_drop_sha


def test_1610_preserves_a_partial_product_that_arrives_after_quarantine_admission(capture_home, pinned_calendar, monkeypatch):
    run = Run(capture_home, pinned_calendar, _at(CLOSE_DAY, "15:29:59"))
    pin = _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "15:29:55", _close_input())
    captured = collect_native_inputs(run.cfg, CLOSE_DAY, staged_pin=pin, admit=True, clock=lambda: run.now)
    old_sha = captured["sources"][WORKBENCH_ROLE]["sha256"]
    (run.owner.inputs / CLOSE_DAY / "inbox/payloads" / f"{old_sha}.json").write_bytes(b"{}")
    assert run.tick("15:30:00", "a_daily_preflight")["status"] == "PARTIAL"
    assert run.tick("15:40:00", "a_daily_primary")["status"] == "WAITING_INPUT"
    _stage(run.owner, CLOSE_DAY, WORKBENCH_ROLE, "16:09:59", _close_input())

    original_admission = WorkflowOwner.admit_input_drop
    interleaved = []

    def admit_then_publish(owner, *args, **kwargs):
        receipt = original_admission(owner, *args, **kwargs)
        assert kwargs["a_daily_retry"] is not None
        interleaved.append(owner.publications.publish(
            CLOSE_DAY, "workbench", "daily", {"status": "PARTIAL", "observation_date": "2026-12-01"},
            input_sha256=old_sha, observed_at=_at(CLOSE_DAY, "16:09:59").isoformat(),
            mode="NATURAL", run_id="interleaved-partial-workbench",
        ))
        return receipt

    monkeypatch.setattr(WorkflowOwner, "admit_input_drop", admit_then_publish)
    retry = run.tick("16:10:00", "a_daily_retry")
    assert retry["status"] == "FAILED" and "A_DAILY_RETRY_PREVIOUS_PRODUCT_INPUT_INVALID" in retry["reason"]
    assert run.owner.publications.read(CLOSE_DAY, "workbench", "daily") == interleaved[0]


@pytest.mark.parametrize("input_mode", ["externally_staged", "bound_native_prerequisites"])
def test_1610_manager_publishes_while_primary_lease_remains_running(capture_home, pinned_calendar, input_mode):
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
    if input_mode == "externally_staged":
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


def test_1610_manager_does_not_promote_backfill_prerequisites(capture_home, pinned_calendar):
    day = "2026-12-02"
    run = Run(capture_home, pinned_calendar, _at(day, "16:10:00"))
    native = run.owner.publications
    stamp = _at(day, "08:00:05").isoformat()
    native.publish(day, "announcements", "connect-membership", membership_payload(day=day),
                   input_sha256="b" * 64, run_id="membership-backfill", observed_at=stamp, mode="BACKFILL")
    native.publish(day, "workbench", "hk-daily", {"window_gaps": {}},
                   input_sha256="c" * 64, run_id="history-backfill", observed_at=stamp, mode="BACKFILL")

    result = run.tick("16:10:00", "manager_workbench")

    assert result["status"] == "WAITING_INPUT"
    observed = run.ledger.read(day)["events"]["fixed:1610:manager_workbench"]["history"][-1]
    assert observed["reason"] == "WORKBENCH_MANAGER_REQUIRED_DEPENDENCY_UNAVAILABLE:hk_history,membership"
    assert native.read(day, "manager", "workbench-research") is None


@pytest.mark.parametrize("context_mode", ["pinned-v2", "legacy-input", "legacy-calendar"])
def test_opening_slots_publish_exact_admitted_membership_and_partial_context(
    capture_home, monkeypatch, native_calendar, pinned_calendar, context_mode,
):
    day, previous = "2026-12-02", "2026-12-01"
    calendar = pinned_calendar if context_mode == "legacy-calendar" else native_calendar
    pin = (capture_home / "exchange-calendar.json").resolve()
    pin.write_bytes(calendar.raw)
    monkeypatch.setenv("V4_NATIVE_SESSION_CALENDAR", str(pin))
    monkeypatch.setenv("V4_NATIVE_SESSION_CALENDAR_SHA256", calendar.sha256)
    run = Run(capture_home, calendar, _at(day, "08:00:00"))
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
    session = calendar.latest_completed("US", recorded)

    def provider_fixture(url, _cap, *, allowed):
        parsed = urlsplit(url)
        assert parsed.hostname in allowed
        symbol = parsed.path.rsplit("/", 1)[-1]
        if parsed.hostname == "www.futunn.com":
            stock = {"marketLabel": "US", "stockCode": symbol.removesuffix("-US")}
            quote = {**stock, "time": int(session.close_at.timestamp() * 1000),
                     "priceNominal": "110", "priceLastClose": "100", "changeRatio": "10.00%"}
            packet = {"stock_info": stock, "index_quote": {"indexQuotes": [quote]}}
            return ("已收盘 window.__INITIAL_STATE__=" + json.dumps(packet)).encode()
        assert parsed.hostname == "query1.finance.yahoo.com"
        zone = "Asia/Tokyo" if symbol == "^N225" else "Asia/Seoul"
        return json_bytes({"chart": {"result": [{"meta": {
            "symbol": symbol, "exchangeTimezoneName": zone, "regularMarketTime": int(recorded.timestamp()),
            "regularMarketPrice": 110, "chartPreviousClose": 100,
        }}]}})

    monkeypatch.setattr(native_source_capture, "ISSUERS", ())
    captured = native_source_capture.capture_market_context(
        day, home=capture_home, clock=lambda: recorded, fetch=provider_fixture, calendar=calendar,
    )
    context = json.loads(captured["payloads"][CONTEXT_ROLE])
    # Preserve the original one-market Asia coverage and an independently missing ADR lane.
    context["asia"] = {"^N225": context["asia"]["^N225"]}
    del context["us_issuer_observations"]
    if context_mode == "legacy-input":
        context["schema"] = "v4.native_workbench_market_context_input.v1"
        del context["date_context"], context["us"]
    _stage(run.owner, day, CONTEXT_ROLE, "08:30:00", context)
    opening = run.tick("08:30:00", "preopen_market_context")
    view = run.owner.publications.read(day, "workbench", "market-context")
    if context_mode != "pinned-v2":
        assert opening["status"] == "FAILED"
        reason = ("MARKET_CONTEXT_HISTORICAL_REPLAY_REQUIRED" if context_mode == "legacy-input"
                  else "EXCHANGE_CALENDAR_NATIVE_V2_REQUIRED")
        assert reason in opening["reason"]
        assert view is None
        return
    assert opening["status"] == "PARTIAL"
    assert any(ref.startswith("native:workbench/market-context:") for ref in opening["refs"])
    payload = view["payload"]
    assert {key: quote["value"] for key, quote in payload["asia"].items()} == {"^N225": 110}
    assert {row["symbol"] for row in payload["us_benchmarks"]["rows"]} == {".DJI", ".SPX", ".IXIC"}
    assert payload["us_benchmarks"]["calendar_ref"]["sha256"] == native_calendar.sha256
    assert payload["date_context"]["US"]["source_session"] == previous
    assert payload["date_context"]["US"]["execution_date"] == day
    assert payload.get("us_issuer_observations") is None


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


def test_manager_recovers_only_after_exact_hk_workbench_dependencies(capture_home, pinned_calendar):
    day, previous = "2026-12-02", "2026-12-01"
    run = Run(capture_home, pinned_calendar, _at(day, "16:12:01"), origin="NATURAL_ADMITTED_OWNER")
    bindings = NativePlanOwners(run.cfg, calendar=pinned_calendar, clock=lambda: run.now, ledger=run.ledger)
    run.dispatch.recovery_resolver = bindings.resolve_recovery
    run.tick("16:12:01")
    key = "fixed:1610:manager_workbench"
    pool = pool_publication(capture_home)
    owner = run.owner.publications
    execution = {"observed_at": _at(day, "08:00:05").isoformat(), "mode": "NATURAL"}
    authority = owner.publish(day, "announcements", "connect-membership", membership_payload(day=day),
        input_sha256="b" * 64, run_id="membership-fixture", **execution)
    start = (datetime.fromisoformat(previous) - timedelta(days=120)).date().isoformat()
    sessions = pinned_calendar.session_window("HK", start, previous)[-61:]
    hk = owner.publish(day, "workbench", "hk-daily", {
        "source_date": previous, "observation_date": day, "source_pool_publication_id": pool["publication_id"],
        "calendar": {"sessions": sessions, "sha256": pinned_calendar.sha256},
        "scope": {"00001.HK": "样本"}, "history": {}, "window_gaps": {},
    }, input_sha256="c" * 64, run_id="history-fixture", **execution)
    manager = {
        "schema": "v4.native_workbench_manager_input.v1", "cutoff_at": _at(day, "17:50:00").isoformat(),
        "hk_history_publication_id": hk["publication_id"], "membership_publication_id": authority["publication_id"],
    }
    bad = _stage(run.owner, day, "manager/workbench-research", "17:49:59",
                 {**manager, "membership_publication_id": "f" * 64})
    run.tick("17:50:00")
    assert run.ledger.read(day)["events"][key]["state"] == "MISSED"
    assert owner.read(day, "manager", "workbench-research") is None
    (run.owner.inputs / day / "staged" / f"{bad}.json").unlink()
    _stage(run.owner, day, "manager/workbench-research", "17:50:01", manager)
    attempt = run.tick("17:50:02")[f"{day}/{key}"]
    assert attempt["status"] == "PARTIAL"
    assert attempt["execution_mode"] == "RECOVERY"
    record = owner.read(day, "manager", "workbench-research")
    assert record["execution_mode"] == "RECOVERY"
    event = run.ledger.read(day)["events"][key]
    assert len(event["attempts"]) == 1
    assert event["attempts"][0]["session_scopes"] == [
        {"market": "HK_CONNECT", "source_session": day, "observation_date": day}]
    assert "MISSED" in [item["state"] for item in event["history"]]
    run.tick("17:50:03")
    assert len(run.ledger.read(day)["events"][key]["attempts"]) == 1
