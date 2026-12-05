"""Single BULL patch over the fixed V1.1 rule and execution stack."""

from datetime import date
from fractions import Fraction
from types import FunctionType

import gate_a
import gate_b
import rules_rev1 as v11
from ohlcv_proxy import CUTOFF
from referee import adjudicate_members
from stats_aggregation import STAGE

STRATEGY = "PK_TC_V1_2_BULL_ANTICHAZE"
ANCHOR = date(2020, 7, 6)
BULL_T1_Q_CEILING = Fraction(1, 2)


def cross_section(market, universe):
    if market != "BULL":
        return v11.cross_section(market, universe)
    neg_ret20 = v11.rank_field(universe, lambda row: v11.negative(row, "ret20"))
    return {
        "q": {
            "neg_ret20": neg_ret20,
            "neg_amp20": v11.rank_field(universe, lambda row: v11.negative(row, "amp20")),
        },
        "bull_t1_q_ret20": {symbol: 1 - value for symbol, value in neg_ret20.items()},
    }


def t12_scores(market, universe, ranked):
    if market != "BULL":
        return v11.t12_scores(market, universe, ranked)

    candidates = []
    audits = {}
    for symbol, row in universe.items():
        components = {name: values.get(symbol) for name, values in ranked["q"].items()}
        score = v11.score_sum(tuple(components.values()))
        max20 = row.get("max20_exact")
        q_ret20 = ranked["bull_t1_q_ret20"].get(symbol)
        admitted = (
            q_ret20 <= BULL_T1_Q_CEILING and max20 < v11.MAX20_CEILING
            if q_ret20 is not None and max20 is not None
            else None
        )
        vetoes = {name: row[name] for name in gate_a.VETO_NAMES}
        complete_vetoes = all(type(veto) is bool for veto in vetoes.values())
        eligible = (
            score is not None and admitted is not None and complete_vetoes
            and row["stage"] != v11.STAGE_UNKNOWN
        )
        audits[symbol] = {
            "q": components,
            "score": score,
            "bull_t1_q_ret20": q_ret20,
            "state_admission": admitted,
            "T12_data_eligible": eligible,
            "T1_eligible": eligible and admitted and not any(vetoes.values()),
        }
        if eligible:
            candidates.append({
                "symbol": symbol,
                "stock_stage": row["stage"],
                "amt20": row["amt20"],
                "score": score,
                "state_admission": admitted,
                "market_fact_valid": True,
                **vetoes,
            })
    return candidates, audits


def _with_dependencies(frozen, **dependencies):
    """Clone a frozen entry point with explicit private dependency overrides."""
    return FunctionType(
        frozen.__code__, {**frozen.__globals__, **dependencies},
        frozen.__name__, frozen.__defaults__, frozen.__closure__,
    )


select_at_close = _with_dependencies(v11.select_at_close, cross_section=cross_section, t12_scores=t12_scores)
_prove_anchor = _with_dependencies(gate_a.prove_anchor, select_at_close=select_at_close)


def prove_anchor(sessions, ordinal, daily_common_pool, stock_rows, market_rows):
    sessions, ordinals = gate_a.validate_calendar(sessions)
    if sessions[-1] != CUTOFF or ordinals.get(ANCHOR) != ordinal:
        raise gate_a.GateAError("ACT-126 requires the frozen BULL anchor and full cutoff calendar")
    result = _prove_anchor(sessions, ordinal, daily_common_pool, stock_rows, market_rows)
    if result["market_stage"] != "BULL":
        raise gate_a.GateAError("The frozen ACT-126 anchor must route to BULL")
    return result


def evaluate_day(sessions, ordinal, common_pool, feature_rows, market_row, execution_bar):
    """Select and label the original candidate-stage seats on one bounded date."""
    if gate_a.check_ordinal(market_row, len(sessions)) != ordinal or sessions[-1] != CUTOFF:
        raise ValueError("Market row or execution calendar is not bound to the signal date")
    selector = select_at_close(
        ordinal, tuple(common_pool), gate_b._CloseHistory(feature_rows, ordinal, len(sessions)), (market_row,),
    )
    slate = selector["slate"]
    symbols = tuple(pick["symbol"] for pick in slate)
    outcomes = {}
    if symbols:
        tape_dates, tape = gate_b._execution_tape(sessions, ordinal, symbols, execution_bar)
        labels = adjudicate_members(tape_dates, tape, slate, sessions[ordinal])["rows"]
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
        "arms": {STRATEGY: gate_b._arm_day(STAGE, symbols, seats, outcomes)},
    }
