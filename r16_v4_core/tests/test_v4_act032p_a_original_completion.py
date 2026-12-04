"""Original-owner completion → managed staged member → existing late RECOVERY."""
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from test_v4_act032h_native_workbench import DAY, PEER, STOCK, TARGET, _close_input
from test_v4_act032p_admitted_domain_owners import Run, _at
from test_v4_act032p_d35c_coverage import _perfect_ref
from test_v4_act032p_session_calendar import pinned_calendar  # fixture
from test_v4_act032p_workbench_authority import _dates
from v4_core.contracts.workbench import APPROVED_FORMULA_SHA256, SAFETY_FLAGS
from v4_core.runner import a_workbench_original_owner as owner
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_authority import ROSTER_SCHEMA


def _write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"path": str(path), "sha256": sha256(raw).hexdigest()}


def _write_json(path, value):
    return _write(path, json_bytes(value))


def _owner_completion(home, monkeypatch, *, wrong_formula=False, finished="17:36:20", reused=False):
    compact = DAY.replace("-", "")
    source = _close_input()
    generation, input_sha = "a" * 64, "b" * 64
    products = home / owner.PRODUCT
    _perfect_ref(products.parents[1], monkeypatch)
    selector = home / owner.OWNER_STATE / owner.SELECTOR_ROOT / compact / "a.parquet"
    anchor = owner.LOGICAL_MAGIC + json_bytes({"blocks": [{"path": str(selector.with_name("block.parquet"))}]})
    selector_ref = _write(selector, anchor)
    numeric = {"path": str(products / "versions" / compact / "manifest.json"), "sha256": "d" * 64}
    formula_ref = _write_json(home / owner.FORMULA / DAY / "artifacts/result.json", {
        "schema": ROSTER_SCHEMA, "source_date": DAY, "observation_date": TARGET,
        "formula_sha256": APPROVED_FORMULA_SHA256,
        "group_counts": {"b23_entry": 1, "pb2_confirm": 1}, "selector_sha256": selector_ref["sha256"],
        "numeric_manifest": numeric, "generation": "e" * 64 if wrong_formula else generation, "input_sha256": input_sha,
        "rows": [{"symbol": STOCK, "groups": ["b23_entry"]}, {"symbol": PEER, "groups": ["pb2_confirm"]}], **SAFETY_FLAGS,
    })
    rows = sorted(source["rows"], key=lambda row: (-row["close"] / row["reference_pre_close"], row["symbol"]))
    top_ref = _write_json(products / "top200" / compact / "top200.json", {
        "schema": "V4_A_SHARE_TOP200_V1", "status": "PARTIAL_DESCRIPTIVE", "data_date": compact,
        "source_generation": generation, "input_sha256": input_sha, "numeric_manifest": numeric,
        "top200_count": 200, "top200": [{"rank": index, "symbol": row["symbol"]} for index, row in enumerate(rows[:200], 1)],
        "directory_count": len(rows) + 1, "missing_quote_count": 1, "valid_daily_gain_rank_record_count": len(rows),
        "coverage": [{**row, "price_status": "VALID", "prev_close": row["reference_pre_close"],
                      "eligible_for_daily_gain_rank": True, "daily_gain_rank_eligibility": True} for row in rows]
                    + [{"symbol": "600777.SH", "close": 0, "amount_cny": 0, "price_status": "INVALID"}],
        "official_package": {"sha256": "3" * 64}, "official_input": {"sha256": "4" * 64}, **SAFETY_FLAGS,
    })
    latest_event = products / "events/latest.json"
    latest_index = products / "index.json"
    continuation = products / "continuations" / compact / generation / "top200"
    event = {"data_date": compact, "source_generation": generation, "input_sha256": input_sha, "manifest": numeric}
    event_ref = _write_json(latest_event, event)
    index = {"top200": {compact: top_ref}}
    index_ref = _write_json(latest_index, index)
    _write_json(continuation / "event.json", event)
    _write_json(continuation / "index.json", index)
    _write_json(latest_event, {**event, "score_action": "published after Top200"})
    _write_json(latest_index, {**index, "score_action": "published after Top200"})
    dated = _write_json(home / owner.OWNER_STATE / "research_panel_daily/receipts" / f"a-{compact}.json", {
        "selector": str(selector), "selector_sha256": selector_ref["sha256"],
        "formula": {"generation_id": generation, "input_sha256": input_sha,
                    "logical_reader_sha256": "c" * 64, "adjustment_snapshot": {"sha256": "5" * 64},
                    "market_basis": {"A": {"asof_date": int(compact), "price_basis": "QFQ_ASOF",
                                           "volume_basis": "QFQ_EVENT_VOLUME", "amount_basis": "RAW_TURNOVER"}}},
    })
    receipt_fields = ({"source_receipt": dated["path"], "source_receipt_sha256": dated["sha256"],
                       "migration_reuse": True} if reused else {"dated_source_receipt": dated})
    top_result = ({"status": "REUSED", "artifact": top_ref} if reused else
                  {"status": "PUBLISHED_TOP200", "event": event_ref, "index": index_ref})
    completion = home / owner.OWNER_STATE / "dispatcher/receipts/live" / compact / "1610" / "a.dispatch-receipt.json"
    _write_json(completion, {"mode": "LIVE", "target_date": compact, "slot": "1610",
                              "finished_at": _at(DAY, finished).isoformat(), "status": "SUCCEEDED",
                              "workload_results": [{"workload_id": "research_panel_daily_a", "status": "SUCCEEDED",
                                                    **receipt_fields, "provider_invoked": False,
                                                    "daily_derivatives": {"top200": top_result,
                                                                          "source_generation": generation,
                                                                          "completed_source_provenance": {"numeric_manifest": numeric}},
                                                    "formula_groups": {"status": "ALREADY_COMMITTED" if reused else "COMMITTED",
                                                                       "source_generation": generation,
                                                                       "artifact": formula_ref, "numeric_manifest": numeric},
                                                    "perfect_pattern": {"status": "PUBLISHED"}}]})
    return rows


@pytest.mark.parametrize(("scheduled", "finished", "staged_at", "claimed_at", "mode"), [
    ("16:10:05", "16:10:30", "16:10:40", "16:10:45", "NATURAL"),
    ("16:12:01", "17:36:20", "17:36:21", "17:36:22", "RECOVERY"),
])
def test_original_owner_completion_is_admitted_on_natural_or_existing_missed_ledger(
    capture_home, pinned_calendar, tmp_path, monkeypatch, scheduled, finished, staged_at, claimed_at, mode,
):
    import pyarrow as pa

    run = Run(capture_home, pinned_calendar, _at(DAY, scheduled), origin="NATURAL_ADMITTED_OWNER")
    native = NativePlanOwners(run.cfg, calendar=pinned_calendar, clock=lambda: run.now, ledger=run.ledger)
    run.dispatch.recovery_resolver = native.resolve_recovery
    previous_day = "2026-11-27"
    prior = run.owner.publications.publish(
        previous_day, "workbench", "daily", {"status": "PARTIAL", "observation_date": DAY},
        input_sha256="1" * 64, observed_at=_at(previous_day, "17:36:20").isoformat(), mode="BACKFILL", run_id="prior",
    )
    head_before = run.owner.publications.manifests.active()
    run.tick(scheduled)
    key = "fixed:1610:a_daily_retry"
    if mode == "RECOVERY":
        assert run.ledger.read(DAY)["events"][key]["state"] == "MISSED"
    rows = _owner_completion(tmp_path, monkeypatch, finished=finished, reused=mode == "NATURAL")
    daily = [{**row, "trade_date": session.strftime("%Y%m%d"),
              "ts_code": row["symbol"], "volume": 1000, "amount": row["amount_cny"],
              "open": row["close"], "high": row["close"], "low": row["close"], "pre_close": row["reference_pre_close"]}
             for row in rows[:3] for session in _dates(120)]
    daily = [{key: row[key] for key in owner.PREFIX_COLUMNS} for row in daily]

    def read_table(_selector, *, columns, filters):
        assert list(columns) == list(owner.PREFIX_COLUMNS)
        assert all(row["ts_code"] in filters[0][2] for row in daily)
        return pa.Table.from_pylist(daily)

    reader = lambda _: SimpleNamespace(parquet=SimpleNamespace(read_table=read_table))
    with pytest.raises(owner.OwnerPending):
        owner.stage_original_workbench(run.cfg, tmp_path, pinned_calendar, run.now, reader, clock=lambda: run.now)
    run.now = _at(DAY, staged_at)
    receipt = owner.stage_original_workbench(run.cfg, tmp_path, pinned_calendar, run.now, reader, clock=lambda: run.now)
    assert receipt["status"] == "STAGED" and receipt["prefix_count"] == 3 and receipt["prefix_bytes"] > 0
    assert owner.stage_original_workbench(run.cfg, tmp_path, pinned_calendar, run.now, reader,
                                          clock=lambda: run.now) == {**receipt, "status": "ALREADY_STAGED"}
    outcome = run.tick(claimed_at)[f"{DAY}/{key}"]
    assert outcome["execution_mode"] == mode
    assert run.owner.publications.read(DAY, "workbench", "daily")["input_sha256"] == receipt["source_sha256"]
    head_after = run.owner.publications.manifests.active()
    assert head_after.publication_id != head_before.publication_id
    assert head_after.references[f"{DAY}/workbench/daily"]
    assert run.owner.publications.read(previous_day, "workbench", "daily") == prior
    run.tick(claimed_at)
    result = run.ledger.read(DAY)["events"][key]
    assert [item["state"] for item in result["history"]].count("MISSED") == (1 if mode == "RECOVERY" else 0)
    assert len(result["attempts"]) == 1


def test_original_owner_refuses_mixed_generation_before_projection(tmp_path, monkeypatch):
    _owner_completion(tmp_path, monkeypatch, wrong_formula=True)
    now = _at(DAY, "17:36:21")
    _, completed = owner._completion(tmp_path / owner.OWNER_STATE / "dispatcher/receipts/live" / DAY.replace("-", ""),
                                     DAY.replace("-", ""), now)
    with pytest.raises(ValueError, match="FORMULA_GENERATION_UNBOUND"):
        owner._original_products(tmp_path, DAY, TARGET, completed)
    assert owner.owner_window(now)[1] - owner.owner_window(now)[0] == timedelta(hours=2, minutes=20)


def test_original_owner_refuses_all_market_prefixes_before_opening_reader():
    selected = {f"{number:06d}.SZ" for number in range(owner.MAX_PREFIX_SYMBOLS + 1)}
    with pytest.raises(ValueError, match="PREFIX_SCOPE_LIMIT"):
        owner._prefixes(None, None, DAY.replace("-", ""), selected, "a" * 64)


def test_export_waits_for_existing_writer_lease():
    from launch.plan_a_workbench_export import _wait_for_completion
    from v4_core.runner.state import WriterBusy

    attempts = []
    waits = []
    start = _at(DAY, "17:36:20")
    clock = lambda: start + timedelta(seconds=sum(waits))

    def attempt(now):
        attempts.append(now)
        if not waits:
            raise WriterBusy("occupied")
        return {"status": "STAGED"}

    assert _wait_for_completion(attempt, clock, start + timedelta(minutes=10), wait=waits.append) == {"status": "STAGED"}
    assert waits == [15] and attempts == [start, start + timedelta(seconds=15)]
