"""ACT-129 regime liquidity routing with a separate, read-only EDGE shadow."""

from decimal import Decimal
from fractions import Fraction

import bull_patch
import gate_a
import gate_b
from ohlcv_proxy import CUTOFF
import qliq_patch as v14
from referee import adjudicate_members
import rules_rev1 as v11
import split_patch as v13
from stats_aggregation import FILLABLE, STAGE

STRATEGY = "PK_TC_V1_5_REGIME_LIQ"
SHADOW = "SHADOW_V1_5_EDGE_Q80"
EDGE_Q_MAX = Fraction(4, 5)
OPEN_TO_LOW_FLOOR = Decimal("0.95")


def select_at_close(day, pool, stock_rows, market_rows):
    """Delegate to an entire frozen selector, including its eligible rank population."""
    market_rows = tuple(market_rows)
    try:
        past = v11.bounded_rows(market_rows, day)
        row = past[-1] if past and past[-1]["D"] == day else {}
    except ValueError:
        row = {}
    route = v11.market_route(row.get("state"), row.get("coverage"))
    selector = v14 if route in ("BEAR", "BULL") else v13
    return selector.select_at_close(day, pool, stock_rows, market_rows)


prove_anchor = bull_patch._with_dependencies(gate_a.prove_anchor, select_at_close=select_at_close)


def _shadow_selection(selector, pool, edge_by_symbol):
    """Use original scores and full populations; add the mask only to T1 admission."""
    market = selector["market_stage"]
    liquidity = selector["U_liq"]
    finite_edge = {
        symbol: value for symbol in liquidity
        if v11.finite(value := edge_by_symbol.get(symbol))
    }
    ranks = v11.finite_rank(finite_edge)
    wide = {symbol for symbol, rank in ranks.items() if rank > EDGE_Q_MAX}
    audit = selector["rank_audit"]
    blocked = {symbol for symbol in wide if audit.get(symbol, {}).get("T1_eligible")}
    edge_audit = {
        "qualifying_pool_size": len(liquidity),
        "edge_identified": len(ranks),
        "edge_unidentified": len(liquidity) - len(ranks),
        "wide_pool_members": len(wide),
        "otherwise_t1_eligible_blocked": len(blocked),
    }
    if not blocked:
        return selector["slate"], selector["exception"], edge_audit, ranks

    features = selector["features"]
    candidates = []
    for symbol, record in audit.items():
        if not record["T12_data_eligible"]:
            continue
        feature = features[symbol]
        # T2 requires a Boolean, so False implements a T1-only exclusion.
        candidates.append({
            "symbol": symbol,
            "stock_stage": feature["stage"],
            "amt20": feature["amt20"],
            "score": record["score"],
            "state_admission": False if symbol in blocked else record["state_admission"],
            "market_fact_valid": True,
            **{key: feature[key] for key in gate_a.VETO_NAMES},
        })

    residual_audit = {}

    def remaining(selected):
        residual = v11.t3_scores(features, selected)
        residual_audit.update((row["symbol"], row) for row in residual)
        return residual

    assemble = v11.assemble if market == "RANGE" else v14._assemble
    result = assemble(market, tuple({"symbol": symbol} for symbol in pool), candidates, remaining)
    slate = result["slate"]
    for pick in slate:
        source = residual_audit if pick["tier_source"] == "T3" else audit
        ranking = source[pick["symbol"]]
        pick.update(score=ranking["score"], q=ranking["q"])
    assert not any(pick["tier_source"] == "T1" and pick["symbol"] in wide for pick in slate)
    return slate, result["exception"], edge_audit, ranks


def _labels(sessions, ordinal, stage_slate, shadow_slate, execution_bar):
    original = tuple(pick["symbol"] for pick in stage_slate)
    original_set = set(original)
    shadow_only = tuple(pick["symbol"] for pick in shadow_slate if pick["symbol"] not in original_set)
    pool = original + shadow_only
    if not pool:
        return {}, {}, {}
    dates, tape = gate_b._execution_tape(sessions, ordinal, pool, execution_bar)
    extras = [
        {"symbol": symbol, "rank": rank}
        for rank, symbol in enumerate(shadow_only, start=len(stage_slate) + 1)
    ]
    rows = adjudicate_members(dates, tape, list(stage_slate) + extras, sessions[ordinal])["rows"]
    results = {row["symbol"]: row for row in rows}
    seats = {symbol: gate_b._stats_seat(row) for symbol, row in results.items()}
    return results, seats, tape


def _seat_rows(slate, outcomes):
    return [
        {"selection": gate_a._exact(pick), "execution": {**outcomes[pick["symbol"]], "rank": pick["rank"]}}
        for pick in slate
    ]


def _crash_marks(sessions, ordinal, tape, execution_low):
    entry = ordinal + 1
    if entry == len(sessions):
        return {}
    day = sessions[entry]
    marks = {}
    for symbol, observations in tape.items():
        bar = observations[day]
        if bar["entry_ticket"]["status"] != FILLABLE:
            continue
        low = execution_low(symbol, entry)
        opened = bar["O"]
        if v11.finite(low) and 0 < low <= opened:
            crash = Decimal(str(low)) <= Decimal(str(opened)) * OPEN_TO_LOW_FLOOR
            marks[symbol] = {"open": opened, "low": float(low), "crash": crash}
    return marks


def _crash_summary(symbols, marks):
    observed = [marks[symbol] for symbol in symbols if symbol in marks]
    crashes = sum(mark["crash"] for mark in observed)
    return {
        "observable_fillable_opens": len(observed),
        "crash_count": crashes,
        "rate": crashes / len(observed) if observed else None,
    }


def _select_day(sessions, ordinal, common_pool, feature_rows, market_row):
    if gate_a.check_ordinal(market_row, len(sessions)) != ordinal or sessions[-1] != CUTOFF:
        raise ValueError("Market row or execution calendar is not bound to the signal date")
    history = gate_b._CloseHistory(feature_rows, ordinal, len(sessions))
    return select_at_close(ordinal, common_pool, history, (market_row,))


def _main_result(sessions, ordinal, selector, market_row, outcomes, seats):
    slate = selector["slate"]
    symbols = tuple(pick["symbol"] for pick in slate)
    return {
        "date": sessions[ordinal].isoformat(),
        "market_stage": selector["market_stage"],
        "regime_code": market_row["state"],
        "selector_exception": selector["exception"],
        "stage_seats": _seat_rows(slate, outcomes),
        "pool_capacity": len(selector["U_liq"]),
        "arms": {STRATEGY: gate_b._arm_day(STAGE, symbols, seats, outcomes)},
    }


def evaluate_main_day(sessions, ordinal, pool, history, market_row, execution_bar):
    """Run the first-ten gate without touching the shadow or its extra inputs."""
    selector = _select_day(sessions, ordinal, tuple(pool), history, market_row)
    outcomes, seats, _ = _labels(sessions, ordinal, selector["slate"], (), execution_bar)
    return _main_result(sessions, ordinal, selector, market_row, outcomes, seats)


def evaluate_day(sessions, ordinal, pool, history, market_row, execution_bar, edge_by_symbol, *, execution_low):
    """Label both five-seat arms with one frozen referee and one execution tape."""
    common = tuple(pool)
    selector = _select_day(sessions, ordinal, common, history, market_row)
    slate = selector["slate"]
    shadow, exception, audit, ranks = _shadow_selection(selector, common, edge_by_symbol)
    outcomes, seats, tape = _labels(sessions, ordinal, slate, shadow, execution_bar)
    main = _main_result(sessions, ordinal, selector, market_row, outcomes, seats)
    shadow_symbols = tuple(pick["symbol"] for pick in shadow)
    main_symbols = tuple(pick["symbol"] for pick in slate)
    marks = _crash_marks(sessions, ordinal, tape, execution_low)
    main["arms"][STRATEGY]["d1_crash"] = _crash_summary(main_symbols, marks)
    shadow_arm = gate_b._arm_day(STAGE, shadow_symbols, seats, outcomes)
    shadow_arm["d1_crash"] = _crash_summary(shadow_symbols, marks)
    main["arms"][SHADOW] = shadow_arm
    main.update(
        shadow_seats=_seat_rows(shadow, outcomes),
        shadow_exception=exception,
        edge_pool=audit,
        edge_selected_midranks=gate_a._exact({symbol: ranks.get(symbol) for symbol in outcomes}),
        d1_crash_marks=marks,
    )
    return main
