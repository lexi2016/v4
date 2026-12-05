"""Evaluate ACT-125-R2 on gated, bounded in-memory research inputs."""

from collections import Counter
from datetime import date
from functools import lru_cache
from hashlib import sha256
import json

import numpy as np

from gate_a import ANCHORS, _exact, check_ordinal, validate_calendar
from ohlcv_proxy import CUTOFF, proxy_bar
from referee import adjudicate_members, attach_pool_quality, base_act117_ref
from rules_rev1 import select_at_close
from stats_aggregation import (
    ARMS, AUXILIARY, CONTROLS, FILLABLE, HORIZONS, IMMATURE, MATURE, MISSING, PRIMARY,
    STAGE, STRESS, HorizonOutcome, Seat, aggregate_day, compare_arms,
)

DEVELOPMENT_FIRST = date(2015, 1, 5)
DEVELOPMENT_SESSIONS = 2431
SIDES = ("M1_TOW", "M2_SHORT_FIP")
UNIVERSE, REFERENCE = CONTROLS
REPORT_ARMS = (*ARMS, *SIDES)
MARKET_STAGES = ("BEAR", "RANGE", "BULL", "UNKNOWN")
STAGE_SEATS = 5


def require_gate_a(evidence):
    expected = [day.isoformat() for day in ANCHORS]
    anchors = evidence.get("anchors", ())
    if (
        evidence.get("status") != "PASS"
        or evidence.get("passed") != len(expected)
        or [anchor.get("anchor") for anchor in anchors] != expected
        or any(
            anchor.get("status") != "PASS"
            or not anchor.get("genuine_future_input")
            or len(anchor.get("top5", ())) != STAGE_SEATS
            or not anchor.get("byte_comparisons")
            or any(not section.get("byte_equal") for section in anchor["byte_comparisons"].values())
            for anchor in anchors
        )
    ):
        raise RuntimeError("Gate B requires five successful real Gate A witnesses")


class _CloseHistory:
    """Guard bounded rolling rows before passing them to stage selection."""

    def __init__(self, source, day, calendar_length):
        self.source = source
        self.day = day
        self.calendar_length = calendar_length

    def get(self, symbol, default):
        for row in self.source.get(symbol, default):
            ordinal = check_ordinal(row, self.calendar_length)
            if ordinal > self.day:
                raise RuntimeError("Gate B received a post-signal feature observation")
            yield row


def make_execution_cache(sessions, get_quote, *, certified_pair_symbols=()):
    """Cache recent bars. get_quote(symbol, ordinal) returns (Quote|None, previous_close)."""
    certified = frozenset(certified_pair_symbols)

    @lru_cache(maxsize=50000)
    def for_symbol(symbol, ordinal):
        if not 0 <= ordinal < len(sessions):
            raise RuntimeError("Execution attempted to read beyond the bounded calendar")
        quote, prior_close = get_quote(symbol, ordinal)
        return proxy_bar(
            symbol, sessions[ordinal], quote, prior_close, allow_paired_unmapped=symbol in certified,
        )

    return for_symbol


def _execution_tape(sessions, ordinal, symbols, execution_bar):
    """Keep exactly the D+1 and reachable exit observations needed by the referee."""
    tape = {}
    entry = ordinal + 1
    last_needed = min(entry, len(sessions) - 1)
    for symbol in symbols:
        observations = {}
        if entry < len(sessions):
            entry_bar = execution_bar(symbol, entry)
            observations[sessions[entry]] = entry_bar
            if entry_bar["entry_ticket"]["status"] == FILLABLE:
                visited = {}
                for horizon in (3, 4, 5):
                    for candidate in range(entry + horizon, len(sessions)):
                        if candidate not in visited:
                            bar = execution_bar(symbol, candidate)
                            visited[candidate] = bar["exit_ticket"]["status"]
                            observations[sessions[candidate]] = bar
                            last_needed = max(last_needed, candidate)
                        if visited[candidate] != "KNOWN_UNFILLABLE":
                            break
        tape[symbol] = observations
    return sessions[ordinal:last_needed + 1], tape


def _members(common_pool, stage, m1, m2):
    common = set(common_pool)
    m1, m2 = tuple(m1), tuple(m2)
    if len(set(m1)) != len(m1) or len(set(m2)) != len(m2) or not set((*m1, *m2)) <= common:
        raise ValueError("Each child membership must be distinct and within the frozen common pool")
    union = base_act117_ref(m1, m2)["symbols"]
    return {STAGE: tuple(stage), UNIVERSE: tuple(common_pool), REFERENCE: tuple(union), SIDES[0]: m1, SIDES[1]: m2}


def _stats_seat(row):
    entry = row["entry_ticket_status"]
    if entry is None:
        return Seat(None, {}, pre_entry_outcome=IMMATURE)
    if entry != FILLABLE:
        return Seat(entry, {})
    outcomes = {}
    for horizon in HORIZONS:
        label = row["horizons"][horizon[1:]]
        net = label["net_return"]["40"]
        status = MATURE if label["status"] == FILLABLE else label["status"]
        net_bps = net * 10000 if net is not None else None
        if status == MATURE:
            if (net_bps > 0) != label["hit"]["40"]:
                raise RuntimeError("Frozen referee and statistics disagree at the 40-bp boundary")
            if horizon == "H5" and (net_bps > 20) != label["hit"]["60"]:
                raise RuntimeError("Frozen referee and statistics disagree at the 60-bp boundary")
        outcomes[horizon] = HorizonOutcome(status, net_bps)
    return Seat(entry, outcomes)


def _timing_records(counts):
    return [
        {"H_actual": actual, "exit_delay_days": delay, "count": count}
        for (actual, delay), count in sorted(counts.items())
    ]


def _arm_day(arm, symbols, stats_seats, outcomes):
    seats = [stats_seats[symbol] for symbol in symbols]
    entry_counts = Counter(seat.entry_ticket or "NOT_MATURED_PRE_ENTRY" for seat in seats)
    if arm == STAGE:
        missing = STAGE_SEATS - len(seats)
        if missing < 0:
            raise RuntimeError("The frozen selector produced more than five seats")
        seats.extend(Seat(MISSING, {}) for _ in range(missing))
        if missing:
            entry_counts[MISSING] += missing
    metrics = aggregate_day(arm if arm in ARMS else REFERENCE, seats) if seats else None
    nets = {
        horizon: np.fromiter((
            seat.horizons[horizon].net_40bp_bps for seat in seats
            if horizon in seat.horizons and seat.horizons[horizon].status == MATURE
        ), dtype=np.float64)
        for horizon in HORIZONS
    }
    timing = {}
    for horizon in HORIZONS:
        ref_labels = (outcomes[symbol]["horizons"][horizon[1:]] for symbol in symbols)
        counts = Counter((label["H_actual"], label["exit_delay_days"])
                         for label in ref_labels if label["status"] == FILLABLE)
        if sum(counts.values()) != nets[horizon].size:
            raise RuntimeError("Exit timing and mature return counts disagree")
        timing[horizon] = _timing_records(counts)
    symbols_bytes = json.dumps(symbols, ensure_ascii=False, separators=(",", ":")).encode()
    named_counts = {status: entry_counts[status] for status in (
        FILLABLE, "KNOWN_UNFILLABLE", "UNKNOWN_TICKET", MISSING, "NOT_MATURED_PRE_ENTRY",
    )}
    return {
        "metrics": metrics,
        "net_samples": nets,
        "exit_timing_joint": timing,
        "member_count": len(symbols),
        "membership_order_sha256": sha256(symbols_bytes).hexdigest(),
        "entry_counts": named_counts,
    }


def _pool_quality(common_pool, stage_result, missing_by_symbol):
    if not common_pool:
        return {"pool_completeness_status": "SHORT_SLATE", "pool_missing_count": 0,
                "common_pool_size": 0, "pool_missing_rate": None, "slate_size": 0,
                "slate_shortfall": STAGE_SEATS, "slate_shortfall_rate": 1.0, "data_quality_ledger": []}
    audit = attach_pool_quality(common_pool, stage_result["slate"], missing_by_symbol)
    # Cleans are exactly the complement of the daily common-pool missing ledger.
    audit["data_quality_ledger"] = [row for row in audit["data_quality_ledger"] if row["missing_fields"]]
    audit["ledger_scope"] = "missing_only_with_exact_daily_common_pool_denominator"
    return audit


def evaluate_day(sessions, ordinal, common_pool, feature_rows, market_row, m1, m2,
                 missing_by_symbol, execution_bar):
    """Label one original calendar day with the sole frozen referee and stats implementation."""
    if check_ordinal(market_row, len(sessions)) != ordinal or sessions[-1] != CUTOFF:
        raise RuntimeError("The supplied market row or execution calendar does not bind to this day")
    common_pool = tuple(common_pool)
    selector = select_at_close(ordinal, common_pool,
                               _CloseHistory(feature_rows, ordinal, len(sessions)), (market_row,))
    stage = [pick["symbol"] for pick in selector["slate"]]
    membership = _members(common_pool, stage, m1, m2)
    all_symbols = sorted(set().union(*map(set, membership.values())))
    if all_symbols:
        dates, tape = _execution_tape(sessions, ordinal, all_symbols, execution_bar)
        combo = [{"symbol": symbol, "rank": rank} for rank, symbol in enumerate(all_symbols, start=1)]
        labels = adjudicate_members(dates, tape, combo, sessions[ordinal])["rows"]
        outcomes = {row["symbol"]: row for row in labels}
    else:
        outcomes = {}
    stats_seats = {symbol: _stats_seat(row) for symbol, row in outcomes.items()}
    return {
        "date": sessions[ordinal].isoformat(),
        "market_stage": selector["market_stage"],
        "selector_exception": selector["exception"],
        "stage_seats": [
            {"selection": _exact(pick), "execution": {**outcomes[pick["symbol"]], "rank": pick["rank"]}}
            for pick in selector["slate"]
        ],
        "pool_quality": _pool_quality(common_pool, selector, missing_by_symbol),
        "arms": {arm: _arm_day(arm, membership[arm], stats_seats, outcomes) for arm in REPORT_ARMS},
    }


def _mean(numbers):
    numbers = [value for value in numbers if value is not None]
    return float(np.mean(numbers, dtype=np.float64)) if numbers else None


def _summarize_arm(days, arm):
    data = [day["arms"][arm] for day in days]
    daily = [entry["metrics"] for entry in data if entry["metrics"] is not None]
    counts = Counter()
    for entry in data:
        counts.update(entry["entry_counts"])
    attempted = sum(counts.values())
    report = {
        "signal_days": len(days),
        "member_days": len(daily),
        "attempted_seats": attempted,
        "evaluable_h5_40bp_days": sum(row[PRIMARY] is not None for row in daily),
        "entry_status_counts": dict(counts),
        "fillable_rate": counts[FILLABLE] / attempted if attempted else None,
        **{metric: _mean(row[metric] for row in daily) for metric in (PRIMARY, STRESS, AUXILIARY)},
    }

    by_horizon = {}
    for horizon in HORIZONS:
        sample_count = sum(entry["net_samples"][horizon].size for entry in data)
        mean_bps = median_bps = None
        if sample_count:
            samples = np.concatenate([entry["net_samples"][horizon] for entry in data])
            mean_bps = float(np.mean(samples, dtype=np.float64))
            median_bps = float(np.median(samples, overwrite_input=True))
        statuses = Counter()
        for row in daily:
            statuses.update(row["horizons"][horizon]["status_counts"])
        timing = Counter()
        for entry in data:
            for bucket in entry["exit_timing_joint"][horizon]:
                timing[(bucket["H_actual"], bucket["exit_delay_days"])] += bucket["count"]
        by_horizon[horizon] = {
            "exit_timing_joint": _timing_records(timing),
            "net_40bp_seat_mean_bps": mean_bps,
            "net_40bp_seat_median_bps": median_bps,
            "net_40bp_equal_day_mean_bps": _mean(row["horizons"][horizon]["mean_net_40bp_bps"] for row in daily),
            "matured_samples": sample_count,
            "matured_rate": sample_count / attempted if attempted else None,
            "label_status_counts": dict(statuses),
        }
    report["horizons"] = by_horizon
    return report


def _summarize(days):
    statuses = Counter(day["pool_quality"]["pool_completeness_status"] for day in days)
    missing_count = sum(day["pool_quality"]["pool_missing_count"] for day in days)
    common_count = sum(day["pool_quality"]["common_pool_size"] for day in days)
    return {
        "arms": {arm: _summarize_arm(days, arm) for arm in REPORT_ARMS},
        "pool_completeness_counts": dict(statuses),
        "missing_member_days": missing_count,
        "potential_member_days": common_count,
        "pool_missing_rate": missing_count / common_count if common_count else None,
    }


def summarize_gate_b(gate_a, exchange_dates, day_results):
    """Freeze daily, ten-year, annual, regime and paired-bootstrap outputs."""
    require_gate_a(gate_a)
    sessions, _ = validate_calendar(exchange_dates)
    dates = tuple(day.isoformat() for day in sessions if DEVELOPMENT_FIRST <= day <= CUTOFF)
    if len(dates) != DEVELOPMENT_SESSIONS or dates[0] != DEVELOPMENT_FIRST.isoformat() or dates[-1] != CUTOFF.isoformat():
        raise RuntimeError("Expected the original 2,431-date development window")
    days = tuple(day_results)
    if tuple(day["date"] for day in days) != dates:
        raise RuntimeError("Run results must retain all original development sessions in order")
    by_arm = {
        arm: {day["date"]: day["arms"][arm]["metrics"] for day in days
              if day["arms"][arm]["metrics"] is not None}
        for arm in ARMS
    }
    pairing = compare_arms(dates, by_arm)
    pairing["common_primary_dates"] = [
        day for day in dates
        if all(by_arm[arm].get(day, {}).get(PRIMARY) is not None for arm in ARMS)
    ]
    if len(pairing["common_primary_dates"]) != pairing["common_primary_days"]:
        raise RuntimeError("Common primary date evidence disagrees with frozen statistics")
    annual = {year: _summarize([day for day in days if day["date"].startswith(year)])
              for year in map(str, range(2015, 2025))}
    market = {regime: _summarize([day for day in days if day["market_stage"] == regime])
              for regime in MARKET_STAGES}
    compact = [
        {**day, "arms": {arm: {key: value for key, value in record.items() if key != "net_samples"}
                         for arm, record in day["arms"].items()}}
        for day in days
    ]
    return {
        "status": "PASS",
        "exchange_days": dates,
        "total": _summarize(days),
        "annual": annual,
        "market_stage": market,
        "paired_bootstrap": pairing,
        "daily": compact,
        "post_2024_rows": {"feature": 0, "selection": 0, "referee": 0, "stats": 0},
        "annualized_cumulative": "NON_INDEPENDENT_APPROX_REFERENCE_ONLY_NOT_COMPUTED",
    }
