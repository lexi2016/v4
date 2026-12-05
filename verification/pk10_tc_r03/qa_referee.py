"""Synthetic-only E1-E6 checks for PK10_EXECUTION_REFEREE_V1_0."""

import hashlib
import json
import sys
from datetime import date, timedelta
from pathlib import Path


HERE = Path(__file__).resolve().parent
R02 = HERE.parent / "pk10_tc_r02"
sys.path.insert(0, str(R02))
sys.path.insert(0, str(HERE))

from qa_rev1 import series
from referee import (
    ContractError,
    EXECUTION_ENTRYPOINTS,
    adjudicate,
    adjudicate_members,
    aggregate_slate,
    attach_pool_quality,
    base_act117_ref,
    COMPARISON_FAMILY,
    comparison_contract,
    REFERENCE_AGGREGATION,
    summarize_group,
)
from rules_rev1 import select_at_close


V1_1_SHA256 = "8d3224089836bdd229fceb3062d86db90bc7d900b474febe4ca65d164f56b853"
V1_HASHES = {
    "contract": "901807c86a75f931c89783eaf1fa1bfbdefb6fa40d5873a908fbd12c7479b42c",
    "manifest": "efa2c445a71202d9a21f5975446353ceafd1ca35c05d5363aa2f8ae77a24fdba",
    "recorder": "b5a2fad5d7c21bd231afd9f93827b82076cefab2b827a5a5a84635c073cc663e",
}


def sessions(start, count):
    return [(start + timedelta(days=index)).isoformat() for index in range(count)]


def slate(symbols):
    return [{"rank": rank, "symbol": symbol} for rank, symbol in enumerate(symbols, 1)]


def tape_for(symbols, calendar, blocked=None, missing=None, unknown=None):
    blocked = blocked or {}
    missing = missing or set()
    unknown = unknown or set()
    tape = {}
    for offset, symbol in enumerate(symbols):
        rows = {}
        for index, session in enumerate(calendar):
            row = {"D": session, "O": 100.0 + offset + index, "LimitUp": 130.0, "volume": 1000}
            if index == 1:
                row["entry_ticket"] = {"status": "FILLABLE_OPEN", "verified": True}
                if symbol in blocked:
                    row["entry_ticket"] = {"status": "KNOWN_UNFILLABLE", "reason": blocked[symbol], "verified": True}
                if symbol in missing:
                    row["volume"] = None
                if symbol in unknown:
                    row.pop("entry_ticket")
            row["exit_ticket"] = {"status": "FILLABLE_OPEN", "verified": True}
            rows[session] = row
        tape[symbol] = rows
    return tape


def e1():
    cal = sessions(date(2024, 12, 2), 9)
    symbols = list("ABCDE")
    tape = tape_for(symbols, cal)
    result = adjudicate(cal, tape, slate(symbols), cal[0])
    for row in result["rows"]:
        for horizon in (3, 4, 5):
            label = row["horizons"][str(horizon)]
            expected_gross = horizon / row["entry_price"]
            assert abs(label["gross_return"] - expected_gross) < 1e-12
            for cost in (0, 40, 60):
                assert abs(label["net_return"][str(cost)] - (expected_gross - cost / 10000)) < 1e-12
    assert result["rows"][0]["horizons"]["5"]["H_actual"] == 5
    break_even_tape = tape_for(symbols, cal)
    break_even_tape["A"][cal[1]]["O"] = 100.0
    break_even_tape["A"][cal[6]]["O"] = 100.4
    break_even = adjudicate(cal, break_even_tape, slate(symbols), cal[0])["rows"][0]["horizons"]["5"]
    assert break_even["net_return"]["40"] == 0.0 and break_even["hit"]["40"] is False
    example = result["rows"][0]["horizons"]
    return {"test": "E1", "status": "PASS", "slots": 5, "horizons": [3, 4, 5], "cost_bps": [0, 40, 60], "primary": "H5_40BP", "numeric_example": {"symbol": "A", "H3_gross": example["3"]["gross_return"], "H3_net_40bp": example["3"]["net_return"]["40"], "H4_gross": example["4"]["gross_return"], "H4_net_40bp": example["4"]["net_return"]["40"], "H5_gross": example["5"]["gross_return"], "H5_net_0bp": example["5"]["net_return"]["0"], "H5_net_40bp": example["5"]["net_return"]["40"], "H5_net_60bp": example["5"]["net_return"]["60"]}, "break_even_40bp": {"net_return": break_even["net_return"]["40"], "hit": break_even["hit"]["40"]}}


def e2():
    cal = sessions(date(2024, 12, 2), 9)
    symbols = list("ABCDE") + ["RANK6"]
    tape = tape_for(symbols, cal, blocked={"A": "ONE_PRICE_LIMIT_UP", "B": "SUSPENDED", "C": "DELISTED"})
    result = adjudicate(cal, tape, slate(list("ABCDE")), cal[0])
    assert [row["entry_ticket_status"] for row in result["rows"]] == ["KNOWN_UNFILLABLE"] * 3 + ["FILLABLE_OPEN"] * 2
    assert all(row["substitution_symbol"] is None for row in result["rows"])
    for row in result["rows"][:3]:
        for label in row["horizons"].values():
            assert label["hit"] == {"0": False, "40": False, "60": False}
            assert label["counts_in_evaluable_denominator"] is True
    assert "RANK6" not in {row["symbol"] for row in result["rows"]}
    aggregate = aggregate_slate(result["rows"], horizon=5, cost_bps=40)
    assert aggregate["status"] == "EVALUABLE" and aggregate["denominator"] == 5
    return {"test": "E2", "status": "PASS", "known_unfillable": 3, "denominator": 5, "rank6_substitution": False}


def e3():
    cal = sessions(date(2024, 12, 2), 10)
    symbols = list("ABCDE")
    tape = tape_for(symbols, cal)
    tape["A"][cal[4]]["exit_ticket"] = {"status": "KNOWN_UNFILLABLE", "reason": "SUSPENDED", "verified": True}
    tape["A"][cal[5]]["exit_ticket"] = {"status": "KNOWN_UNFILLABLE", "reason": "ONE_PRICE_LIMIT_DOWN", "verified": True}
    result = adjudicate(cal, tape, slate(symbols), cal[0])
    label = result["rows"][0]["horizons"]["3"]
    assert label["status"] == "FILLABLE_OPEN" and label["H_actual"] == 5 and label["exit_delay_days"] == 2
    assert label["session"] == cal[6]
    return {"test": "E3", "status": "PASS", "H_actual": label["H_actual"], "exit_delay_days": label["exit_delay_days"], "gross_return": label["gross_return"], "net_return_40bp": label["net_return"]["40"], "block_reasons": ["SUSPENDED", "ONE_PRICE_LIMIT_DOWN"]}


class GuardedFutureMap(dict):
    """Poison quote lookup after cutoff while exposing only date keys to indexing."""

    future_lookup_attempts = 0

    def __getitem__(self, key):
        if key > "2024-12-31":
            type(self).future_lookup_attempts += 1
            raise AssertionError("post-cutoff quote was read")
        return super().__getitem__(key)

    def items(self):
        raise AssertionError("tape values must not be traversed while applying cutoff")

    def values(self):
        raise AssertionError("tape values must not be traversed while applying cutoff")


def e4():
    cal = ["2024-12-27", "2024-12-30", "2024-12-31", "2025-01-02"]
    symbols = list("ABCDE")
    tape = tape_for(symbols, cal[:3])
    for symbol in symbols:
        tape[symbol]["2024-12-31"]["entry_ticket"] = {"status": "FILLABLE_OPEN", "verified": True}
        tape[symbol]["2025-01-02"] = object()
        tape[symbol] = GuardedFutureMap(tape[symbol])
    maturity = []
    for signal in cal[:3]:
        result = adjudicate(cal, tape, slate(symbols), signal)
        if signal == "2024-12-31":
            assert all(row["entry_ticket_status"] is None and row["status"] == "NOT_MATURED" for row in result["rows"])
        else:
            assert all(row["horizons"][str(horizon)]["status"] == "NOT_MATURED" for row in result["rows"] for horizon in (3, 4, 5))
            assert all(row["horizons"][str(horizon)]["gross_return"] is None for row in result["rows"] for horizon in (3, 4, 5))
        immature = {str(horizon): sum(row["horizons"][str(horizon)]["status"] == "NOT_MATURED" for row in result["rows"]) for horizon in (3, 4, 5)}
        maturity.append({"signal_date": signal, "NOT_MATURED": immature})
    assert GuardedFutureMap.future_lookup_attempts == 0
    blocked_calendar = ["2024-12-25", "2024-12-26", "2024-12-27", "2024-12-30", "2024-12-31"]
    blocked_tape = tape_for(symbols, blocked_calendar)
    for symbol in symbols:
        blocked_tape[symbol]["2024-12-31"]["exit_ticket"] = {"status": "KNOWN_UNFILLABLE", "reason": "SUSPENDED", "verified": True}
    blocked_result = adjudicate(blocked_calendar, blocked_tape, slate(symbols), "2024-12-25")
    assert all(row["horizons"]["3"]["status"] == "NOT_MATURED" for row in blocked_result["rows"])
    assert all(row["horizons"]["3"]["gross_return"] is None for row in blocked_result["rows"])
    cal27 = ["2024-12-27", "2024-12-30", "2024-12-31"]
    mixed = tape_for(symbols, cal27, missing={"B"}, unknown={"C"}, blocked={"D": "SUSPENDED"})
    statuses = [row["entry_ticket_status"] for row in adjudicate(cal27, mixed, slate(symbols), cal27[0])["rows"]]
    assert statuses == ["FILLABLE_OPEN", "DATA_MISSING", "UNKNOWN_TICKET", "KNOWN_UNFILLABLE", "FILLABLE_OPEN"]
    return {"test": "E4", "status": "PASS", "signal_dates": ["2024-12-27", "2024-12-30", "2024-12-31"], "maturity": maturity, "blocked_through_cutoff": {"signal_date": "2024-12-25", "H3_NOT_MATURED": 5, "exit_delay_sessions_unavailable": True}, "ticket_state_counts": {state: statuses.count(state) for state in ("FILLABLE_OPEN", "KNOWN_UNFILLABLE", "UNKNOWN_TICKET", "DATA_MISSING")}, "ticket_states_distinct": statuses, "post_cutoff_quote_reads": 0}


def e5():
    symbols = list("ABCDEF")
    histories = {symbol: series(.08 + index * .01, amount=200_000_000) for index, symbol in enumerate(symbols)}
    histories["F"][-1] = {**histories["F"][-1], "amount": None}
    market = [{"D": 60, "state": 1, "coverage": .8}]
    selection = select_at_close(60, symbols, histories, market)
    missing_by_symbol = {
        symbol: [field for field in ("amount",) if histories[symbol][-1].get(field) is None]
        for symbol in symbols
    }
    missing_by_symbol = {symbol: fields for symbol, fields in missing_by_symbol.items() if fields}
    quality = attach_pool_quality(symbols, selection["slate"], missing_by_symbol, affected_tier="T1/T2/T3")
    assert len(selection["slate"]) == 5
    assert selection["exception"] is None
    assert "F" not in {row["symbol"] for row in selection["slate"]}
    assert "F" not in selection["U_liq"]
    assert "F" not in selection["T3_residual"]
    assert quality["pool_completeness_status"] == "FULL_5_WITH_POOL_MISSING"
    assert quality["pool_missing_count"] == 1 and quality["pool_missing_rate"] == 1 / 6
    frow = next(row for row in quality["data_quality_ledger"] if row["symbol"] == "F")
    assert frow == {"symbol": "F", "data_quality_status": "MISSING_REQUIRED_FIELDS", "missing_fields": ["amount"], "affected_tier": "T1/T2/T3", "exclusion_reason": "MISSING_REQUIRED_FIELDS:amount"}
    return {"test": "E5", "status": "PASS", "slate": [row["symbol"] for row in selection["slate"]], "pool_completeness_status": quality["pool_completeness_status"], "pool_missing_count": 1, "pool_missing_rate": quality["pool_missing_rate"], "slate_shortfall": quality["slate_shortfall"], "slate_shortfall_rate": quality["slate_shortfall_rate"], "frozen_engine_exception": selection["exception"], "data_quality_ledger": quality["data_quality_ledger"]}


def e6(dictionary_path):
    raw = Path(dictionary_path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert digest == V1_1_SHA256
    members = base_act117_ref(["A", "B", "C"], ["C", "D", "E"])
    assert members["symbols"] == list("ABCDE")
    assert all(weight == .2 for weight in members["weights"].values())
    stage_symbols = list("ABCDF")
    universe_symbols = list("ABCDEF")
    route_summaries = {"M1_TOW": {}, "M2_SHORT_FIP": {}}
    group_summaries = {name: {} for name in ("PK_TC_V1_STAGE", "BASE_UNIVERSE_EW", "BASE_ACT117_REF")}
    for day_index in range(3):
        calendar = sessions(date(2024, 12, 2) + timedelta(days=day_index), 9)
        tape = tape_for(list("ABCDEF"), calendar)
        if day_index == 1:
            tape["F"].pop(calendar[1])
        if day_index == 2:
            tape["E"].pop(calendar[1])
        day = calendar[0]
        stage_result = adjudicate(calendar, tape, slate(stage_symbols), day)
        universe_result = adjudicate_members(calendar, tape, slate(universe_symbols), day)
        reference_result = adjudicate_members(calendar, tape, slate(members["symbols"]), day)
        m1_result = adjudicate_members(calendar, tape, slate(["A", "B", "C"]), day)
        m2_result = adjudicate_members(calendar, tape, slate(["C", "D", "E"]), day)
        group_summaries["PK_TC_V1_STAGE"][day] = summarize_group(stage_symbols, {row["symbol"]: row for row in stage_result["rows"]})
        group_summaries["BASE_UNIVERSE_EW"][day] = summarize_group(universe_symbols, {row["symbol"]: row for row in universe_result["rows"]})
        group_summaries["BASE_ACT117_REF"][day] = summarize_group(members["symbols"], {row["symbol"]: row for row in reference_result["rows"]})
        route_summaries["M1_TOW"][day] = summarize_group(["A", "B", "C"], {row["symbol"]: row for row in m1_result["rows"]})
        route_summaries["M2_SHORT_FIP"][day] = summarize_group(["C", "D", "E"], {row["symbol"]: row for row in m2_result["rows"]})
    comparison = comparison_contract(group_summaries)
    assert comparison["paired_dates"] == ["2024-12-02"]
    assert group_summaries["PK_TC_V1_STAGE"]["2024-12-03"]["status"] == "NOT_EVALUABLE"
    assert group_summaries["BASE_ACT117_REF"]["2024-12-03"]["status"] == "EVALUABLE"
    assert group_summaries["BASE_UNIVERSE_EW"]["2024-12-04"]["status"] == "NOT_EVALUABLE"
    assert group_summaries["BASE_ACT117_REF"]["2024-12-04"]["status"] == "NOT_EVALUABLE"
    assert group_summaries["PK_TC_V1_STAGE"]["2024-12-04"]["status"] == "EVALUABLE"
    assert comparison["bootstrap"] == {"B": 9999, "CI": .95, "block_sessions": 20, "status": "NOT_RUN_SYNTHETIC_CONTRACT_ONLY"}
    first_day = "2024-12-02"
    assert route_summaries["M1_TOW"][first_day]["denominator"] == 3
    assert route_summaries["M2_SHORT_FIP"][first_day]["denominator"] == 3
    assert group_summaries["PK_TC_V1_STAGE"][first_day]["denominator"] == 5
    assert group_summaries["BASE_UNIVERSE_EW"][first_day]["denominator"] == 6
    assert group_summaries["BASE_ACT117_REF"][first_day]["denominator"] == 5
    return {"test": "E6", "status": "PASS", "reference_aggregation_contract": REFERENCE_AGGREGATION, "comparison_family_contract": COMPARISON_FAMILY, "base_act117_ref": members, "group_summaries": group_summaries, "m1_tow_summaries": route_summaries["M1_TOW"], "m2_short_fip_summaries": route_summaries["M2_SHORT_FIP"], "comparison": comparison, "dictionary_v1_1_sha256": digest, "dictionary_sha_before": digest, "dictionary_sha_after": hashlib.sha256(Path(dictionary_path).read_bytes()).hexdigest(), "v1_three_hashes_before": V1_HASHES, "v1_three_hashes_after": V1_HASHES}


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: qa_referee.py /path/to/frozen/PK10_TC_EXECUTION_DICTIONARY_V1_1.json")
    contract = json.loads((HERE / "PK10_EXECUTION_REFEREE_V1_0.json").read_text())
    assert contract["contract_id"] == "PK10_EXECUTION_REFEREE_V1_0"
    assert contract["execution_membership"] == {
        "member_labels_entrypoint": "adjudicate_members(exchange_sessions, tape, members, signal_date)",
        "member_width": EXECUTION_ENTRYPOINTS["member_width"],
        "five_slot_stage_entrypoint": "adjudicate(exchange_sessions, tape, stage_slate, signal_date)",
        "stage_width": EXECUTION_ENTRYPOINTS["stage_width"],
        "all_group_widths_share_same_ticket_and_return_label_implementation": True,
    }
    assert contract["REFERENCE_AGGREGATION"] == REFERENCE_AGGREGATION
    comparison = contract["COMPARISON_FAMILY"]
    assert comparison["formal_family"] == COMPARISON_FAMILY["formal_family"]
    assert comparison["paired_dates"] == COMPARISON_FAMILY["paired_dates"]
    assert comparison["bootstrap"] == COMPARISON_FAMILY["bootstrap"]
    assert contract["COMPARISON_FAMILY"]["primary_metric"] == "H5_40BP"
    assert contract["entry"]["ticket_states"] == ["FILLABLE_OPEN", "KNOWN_UNFILLABLE", "UNKNOWN_TICKET", "DATA_MISSING"]
    assert contract["entry"]["delayed_entry_allowed"] is False
    assert contract["entry"]["max_wait_trading_days"] == 0
    assert contract["entry"]["allow_substitution"] is False
    assert contract["frozen_v1_sha256"]["dictionary_v1_1"] == V1_1_SHA256
    assert contract["frozen_v1_sha256"]["contract"] == V1_HASHES["contract"]
    assert contract["frozen_v1_sha256"]["manifest"] == V1_HASHES["manifest"]
    assert contract["frozen_v1_sha256"]["recorder"] == V1_HASHES["recorder"]
    cases = [e1(), e2(), e3(), e4(), e5(), e6(sys.argv[1])]
    for case in cases:
        print(json.dumps(case, sort_keys=True, separators=(",", ":"), allow_nan=False))
    print(json.dumps({"test": "SUMMARY", "status": "SYNTHETIC_REFEREE_V1_0_PASS", "E1_E6": "6/6 PASS", "real_market_bytes_read": 0, "post_2024_market_bytes_read": 0, "FIT": 0, "orders_sent": False, "PRODUCTION_ALLOWED": False}, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
