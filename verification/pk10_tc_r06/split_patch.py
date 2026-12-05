"""ACT-127 R4/R5 selection and a read-only liquidity diagnosis."""

from datetime import date

import bull_patch as v12
import gate_a
import gate_b
import rules_rev1 as v11
from ohlcv_proxy import CUTOFF
from referee import adjudicate_members
from stats_aggregation import STAGE

STRATEGY = "PK_TC_V1_3_R4R5_SPLIT"
DIAGNOSTIC = "BASE_ULIQ_EW"
ANCHOR = date(2020, 7, 6)


def _r4_cross_section(market, universe):
    """Use the original RANGE rank kernel inside R4's BULL route."""
    return v11.cross_section("RANGE" if market == "BULL" else market, universe)


def _r4_t12_scores(market, universe, ranked):
    if market != "BULL":
        return v11.t12_scores(market, universe, ranked)
    candidates, audit = v11.t12_scores("RANGE", universe, ranked)
    for symbol, item in audit.items():
        max20 = universe[symbol].get("max20_exact")
        admitted = max20 < v11.MAX20_CEILING if max20 is not None else None
        item["state_admission"] = admitted
        item["T12_data_eligible"] = item["T12_data_eligible"] and admitted is not None
        item["T1_eligible"] = item["T1_eligible"] and admitted is True
    return [
        {**row, "state_admission": audit[row["symbol"]]["state_admission"]}
        for row in candidates
        if audit[row["symbol"]]["T12_data_eligible"]
    ], audit


_select_r4 = v12._with_dependencies(
    v11.select_at_close, cross_section=_r4_cross_section, t12_scores=_r4_t12_scores,
)


def select_at_close(day, common_pool, stock_rows, market_rows):
    """Route on a valid as-of BULL state, delegating all other paths to V1.1."""
    market_rows = tuple(market_rows)
    try:
        admitted = v11.bounded_rows(market_rows, day)
    except ValueError:
        admitted = ()
    if admitted and admitted[-1]["D"] == day:
        row = admitted[-1]
        state = row.get("state")
        if v11.market_route(state, row.get("coverage")) == "BULL":
            selector = _select_r4 if state == 4 else v12.select_at_close
            return selector(day, common_pool, stock_rows, market_rows)
    return v11.select_at_close(day, common_pool, stock_rows, market_rows)


_prove_anchor = v12._with_dependencies(gate_a.prove_anchor, select_at_close=select_at_close)


def prove_anchor(sessions, ordinal, daily_common_pool, stock_rows, market_rows):
    sessions, ordinals = gate_a.validate_calendar(sessions)
    if sessions[-1] != CUTOFF or ordinals.get(ANCHOR) != ordinal:
        raise gate_a.GateAError("ACT-127 requires the frozen R4 anchor and full cutoff calendar")
    market_rows = tuple(market_rows)
    result = _prove_anchor(sessions, ordinal, daily_common_pool, stock_rows, market_rows)
    state = next(row["state"] for row in market_rows if row["D"] == ordinal)
    if result["market_stage"] != "BULL" or state != 4:
        raise gate_a.GateAError("The frozen ACT-127 anchor must bind to R4")
    return {**result, "regime_code": state}


def _amount_only_members(features):
    """Isolate the specified amount screen, without altering selector eligibility."""
    return tuple(
        symbol for symbol, row in features.items()
        if v11.finite(row.get("amt20")) and row["amt20"] >= v11.AMOUNT_MIN
    )


def evaluate_day(sessions, ordinal, common_pool, feature_rows, market_row, execution_bar):
    """Label the five stage seats and the amount-only diagnostic with the same referee."""
    if gate_a.check_ordinal(market_row, len(sessions)) != ordinal or sessions[-1] != CUTOFF:
        raise ValueError("Market row or execution calendar is not bound to the signal date")
    selector = select_at_close(
        ordinal, tuple(common_pool), gate_b._CloseHistory(feature_rows, ordinal, len(sessions)), (market_row,),
    )
    slate = selector["slate"]
    symbols = tuple(pick["symbol"] for pick in slate)
    diagnostic = _amount_only_members(selector["features"])
    additional = tuple(symbol for symbol in diagnostic if symbol not in symbols)
    outcomes = {}
    if symbols or additional:
        tape_dates, tape = gate_b._execution_tape(sessions, ordinal, symbols + additional, execution_bar)
        extra_slate = [
            {"rank": rank, "symbol": symbol}
            for rank, symbol in enumerate(additional, start=len(slate) + 1)
        ]
        labels = adjudicate_members(tape_dates, tape, slate + extra_slate, sessions[ordinal])["rows"]
        outcomes = {row["symbol"]: row for row in labels}
    seats = {symbol: gate_b._stats_seat(label) for symbol, label in outcomes.items()}
    return {
        "date": sessions[ordinal].isoformat(),
        "market_stage": selector["market_stage"],
        "regime_code": market_row["state"],
        "selector_exception": selector["exception"],
        "stage_seats": [
            {"selection": gate_a._exact(pick), "execution": outcomes[pick["symbol"]]}
            for pick in slate
        ],
        "arms": {
            STRATEGY: gate_b._arm_day(STAGE, symbols, seats, outcomes),
            DIAGNOSTIC: gate_b._arm_day(DIAGNOSTIC, diagnostic, seats, outcomes),
        },
    }
