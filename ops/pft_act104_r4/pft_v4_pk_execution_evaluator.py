"""ACT-104 R6. Pure in-memory execution scoring for synthetic verification.

The caller supplies the ordered exchange calendar, common qualified dates and
pools, normalized R1 tickets, and adjudicated open execution evidence. This
module cannot establish data authority, PIT, or an execution policy for delayed
or rejected orders. R3 output needs a provenance-preserving R1 ticket adapter
before any real binding. This freeze does not admit real evaluation.

Prices are finite decimal values, converted to exact rational numbers. Rates
and returns in the result are Fractions. Net return is exit/entry - 1 minus
the full round-trip cost. R1's KNOWN_MISS requires a confirmed unfilled entry.
An unfilled exit leaves a held position pending. Missing outcome fields remain None.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from random import Random
from typing import Mapping, Sequence

HORIZONS = (3, 4, 5)
RANKS = (1, 2, 3, 4, 5)
COSTS_BPS = (40, 60)
REGIMES = ("BULL", "RANGE", "BEAR", "UNKNOWN")
EXECUTABLE = "EXECUTABLE"
KNOWN_NOT_FILLED = "KNOWN_NOT_FILLED"
KNOWN_MISS = "KNOWN_MISS"
EXIT_UNFILLED_PENDING = "EXIT_UNFILLED_PENDING"
UNRESOLVED = (
    "DATA_ANOMALY", "RULE_VIOLATION", "MISSING_ARCHIVE", "UNKNOWN_EXEC", "UNMATURED",
    EXIT_UNFILLED_PENDING,
)
STATUS_CODES = (EXECUTABLE, KNOWN_MISS, *UNRESOLVED)
BLOCK_LENGTH = 5
BOOTSTRAP_REPLICATES = 10_000
BOOTSTRAP_SEED = 20261205
RUNNABLE_REAL_EVALUATION = False

_SHANGHAI = timezone(timedelta(hours=8))
_HEX = frozenset("0123456789abcdef")
_PLACEHOLDERS = frozenset({"CASH", "EMPTY", "MISSING", "NULL", "NONE", "N/A", "NA", "-", "--"})


@dataclass(frozen=True)
class CommonDay:
    D: str
    market_regime_id: str
    eligible_pool: tuple[str, ...] | None  # None means PIT qualification is unverifiable.


@dataclass(frozen=True)
class Ticket:
    D: str
    security_id: str | None
    rank: int
    ticket_sha256: str | None
    signal_timestamp: str
    t_cut_D: str
    market_regime_id: str
    stock_phase_id: str
    route_branch_id: str
    fallback_triggered: bool
    fallback_reason: str | None
    code_sha256: str
    config_sha256: str


@dataclass(frozen=True)
class ExitObservation:
    session: str
    status: str
    open_price: Decimal | str | int | None = None


@dataclass(frozen=True)
class ExecutionEvidence:
    # The status concerns entry. Exits are independently evidenced at each target open.
    status: str
    entry_session: str | None = None
    entry_open: Decimal | str | int | None = None
    exits: Mapping[int, ExitObservation] = field(default_factory=dict)
    no_fill_confirmed_session: str | None = None


def _session_date(session):
    if not isinstance(session, str):
        raise ValueError("exchange session must be an ISO date string")
    parsed = date.fromisoformat(session)
    if parsed.isoformat() != session:
        raise ValueError("exchange session must be a canonical ISO date")
    return parsed


def _valid_id(value):
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and value.upper() not in _PLACEHOLDERS)


def _valid_sha(value):
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def _valid_clock(ticket):
    try:
        signal = datetime.fromisoformat(ticket.signal_timestamp)
        cutoff = datetime.fromisoformat(ticket.t_cut_D)
        session = _session_date(ticket.D)
        if signal.utcoffset() is None or cutoff.utcoffset() is None:
            return False
        signal = signal.astimezone(_SHANGHAI)
        cutoff = cutoff.astimezone(_SHANGHAI)
    except (ValueError, TypeError, OverflowError):
        return False
    return signal.date() == cutoff.date() == session and signal <= cutoff


def _valid_ticket(ticket, common_day):
    return (
        ticket.D == common_day.D and _valid_id(ticket.security_id)
        and ticket.market_regime_id == common_day.market_regime_id
        and _valid_sha(ticket.ticket_sha256) and _valid_sha(ticket.code_sha256)
        and _valid_sha(ticket.config_sha256) and _valid_clock(ticket)
        and _valid_id(ticket.stock_phase_id) and _valid_id(ticket.route_branch_id)
        and type(ticket.fallback_triggered) is bool
        and (bool(ticket.fallback_reason and ticket.fallback_reason.strip())
             if ticket.fallback_triggered and isinstance(ticket.fallback_reason, str)
             else not ticket.fallback_triggered and ticket.fallback_reason is None)
    )


def _number(price):
    if type(price) not in (Decimal, str, int):
        return None
    try:
        value = Decimal(price)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return Fraction(value)


def _row(status, attempt_session, entry_session=None, exit_session=None, gross_return=None):
    by_cost = {}
    for cost in COSTS_BPS:
        net_return = None if gross_return is None else gross_return - Fraction(cost, 10_000)
        if status == EXECUTABLE:
            hit = int(net_return > 0)
        else:
            hit = 0 if status == KNOWN_MISS else None
        by_cost[cost] = {"net_return": net_return, "hit": hit}
    return {
        "status": status,
        "attempt_session": attempt_session,
        "entry_session": entry_session,
        "exit_session": exit_session,
        "position_state": "OPEN" if status == EXIT_UNFILLED_PENDING else None,
        "gross_return": gross_return,
        "by_cost": by_cost,
    }


def _row_for_observation(observation, attempt, entry, target, entry_price):
    if observation is None:
        return _row("MISSING_ARCHIVE", attempt, entry, target)
    if observation.session != target:
        return _row("DATA_ANOMALY", attempt, entry, target)
    if observation.status in (KNOWN_NOT_FILLED, EXIT_UNFILLED_PENDING):
        return _row(EXIT_UNFILLED_PENDING, attempt, entry, target)
    if observation.status in UNRESOLVED:
        return _row(observation.status, attempt, entry, target)
    exit_price = _number(observation.open_price)
    if observation.status != EXECUTABLE or exit_price is None:
        return _row("DATA_ANOMALY", attempt, entry, target)
    return _row(EXECUTABLE, attempt, entry, target, exit_price / entry_price - 1)


def _rank_outcomes(evidence, dispatch_state, calendar, indexes, dispatch_index, as_of_index):
    attempt_index = dispatch_index + 1
    attempt = calendar[attempt_index] if attempt_index < len(calendar) else None

    def same_outcome(status):
        return {horizon: _row(status, attempt) for horizon in HORIZONS}

    if dispatch_state is not None:
        return same_outcome(dispatch_state)
    if attempt_index > as_of_index:
        return same_outcome("UNMATURED")
    if evidence is None:
        return same_outcome("MISSING_ARCHIVE")
    if evidence.status in UNRESOLVED and evidence.status != EXIT_UNFILLED_PENDING:
        return same_outcome(evidence.status)
    if evidence.status == KNOWN_NOT_FILLED:
        return _known_no_fill(evidence, indexes, attempt_index, as_of_index, same_outcome)
    if evidence.status != EXECUTABLE:
        return same_outcome("DATA_ANOMALY")

    entry_index = indexes.get(evidence.entry_session)
    if entry_index is None or entry_index < attempt_index:
        return same_outcome("DATA_ANOMALY")
    entry = evidence.entry_session
    if entry_index > as_of_index:
        return {horizon: _row("UNMATURED", attempt) for horizon in HORIZONS}
    entry_price = _number(evidence.entry_open)
    if entry_price is None:
        return same_outcome("DATA_ANOMALY")

    outcomes = {}
    for horizon in HORIZONS:
        target_index = entry_index + horizon
        target = calendar[target_index] if target_index < len(calendar) else None
        if target_index > as_of_index:
            outcomes[horizon] = _row("UNMATURED", attempt, entry, target)
        else:
            outcomes[horizon] = _row_for_observation(
                evidence.exits.get(horizon), attempt, entry, target, entry_price,
            )
    return outcomes


def _known_no_fill(evidence, indexes, attempt_index, as_of_index, same_outcome):
    confirmed = indexes.get(evidence.no_fill_confirmed_session)
    if confirmed is None or confirmed < attempt_index:
        return same_outcome("DATA_ANOMALY")
    if confirmed > as_of_index:
        return same_outcome("UNMATURED")
    if evidence.entry_session is not None or evidence.entry_open is not None or evidence.exits:
        return same_outcome("DATA_ANOMALY")
    return same_outcome(KNOWN_MISS)


def _pool_members(pool):
    if isinstance(pool, tuple) and all(_valid_id(symbol) for symbol in pool):
        members = frozenset(pool)
        if len(members) == len(pool):
            return members
    return None


def _dispatch(common_day, pool_members, submissions):
    objective_anomaly = pool_members is None or len(pool_members) < len(RANKS)

    ranked = defaultdict(list)
    invalid_ranks = []
    for ticket in submissions:
        if type(ticket.rank) is int and ticket.rank in RANKS:
            ranked[ticket.rank].append(ticket)
        else:
            invalid_ranks.append(ticket)
    symbols = Counter(ticket.security_id for ticket in submissions if _valid_id(ticket.security_id))
    hashes = Counter(ticket.ticket_sha256 for ticket in submissions if _valid_sha(ticket.ticket_sha256))

    slots = []
    for rank in RANKS:
        candidates = tuple(ranked[rank])
        ticket = candidates[0] if len(candidates) == 1 else None
        if invalid_ranks or len(candidates) > 1:
            state = "RULE_VIOLATION"
        elif ticket is None:
            state = "DATA_ANOMALY" if objective_anomaly else "RULE_VIOLATION"
        elif (objective_anomaly and ticket.security_id is None
              and ticket.ticket_sha256 is None and ticket.D == common_day.D):
            # A blank position records an observed shortage, without issuing a ticket.
            state = "DATA_ANOMALY"
            ticket = None
        elif (not _valid_ticket(ticket, common_day) or symbols[ticket.security_id] > 1
              or hashes[ticket.ticket_sha256] > 1
              or (pool_members is not None and ticket.security_id not in pool_members)):
            state = "RULE_VIOLATION"
            ticket = None
        else:
            state = "DATA_ANOMALY" if objective_anomaly else None
        slots.append({
            "rank": rank,
            "ticket": ticket,
            "raw_submissions": candidates,
            "dispatch_state": state,
            "qualified_ticket": ticket is not None and pool_members is not None
            and state != "RULE_VIOLATION",
        })
    return slots, tuple(invalid_ranks), objective_anomaly


def _counts(rows):
    counts = Counter(row["status"] for row in rows)
    return {status: counts[status] for status in STATUS_CODES}


def _percentile(sorted_values, probability):
    index = (len(sorted_values) * probability.numerator - 1) // probability.denominator
    return sorted_values[index]


def _tail_mean(sorted_values, probability):
    weight = len(sorted_values) * probability
    whole, remainder = divmod(weight.numerator, weight.denominator)
    lower = sum(sorted_values[:whole])
    if remainder:
        lower += sorted_values[whole] * Fraction(remainder, weight.denominator)
    return lower / weight


def _drawdown(daily_returns):
    nav = peak = Fraction(1)
    worst = Fraction(0)
    for daily_return in daily_returns:
        nav = max(Fraction(0), nav * (1 + daily_return))
        peak = max(peak, nav)
        worst = max(worst, 1 - nav / peak)
    return worst


def _regime_report(days, cost, horizon, off_calendar_rule_violation_count):
    """R1 regime fields plus the pending-exit outcome count.

    Coverage counts complete valid original dispatches; route shares condition
    on verified tickets. Fill rate counts complete executable paths / all
    original slots, and net_return_mean conditions on executable paths. The
    four downside fields use chronological 1/5-weighted daily opportunity
    returns. Known misses contribute no modeled P&L. Unresolved outcomes and
    candidate-wide off-calendar violations block fill and return metrics.
    P05 is inverse empirical CDF. CVaR5 averages the lowest 5% of mass using a
    fractional boundary. Drawdown is positive, from NAV 1 with a zero floor on
    the hypothetical path.
    """
    slots = [slot for day in days for slot in day["slots"]]
    dispatched = [slot["ticket"] for slot in slots if slot["qualified_ticket"]]
    rows = [slot["outcomes"][horizon] for slot in slots]
    counts = _counts(rows)
    day_count = len(days)
    complete = (day_count > 0 and not off_calendar_rule_violation_count
                and not any(counts[status] for status in UNRESOLVED))
    report = {
        "day_count": day_count,
        "original_slot_count": len(slots),
        "5_of_5_coverage": (
            Fraction(sum(all(slot["qualified_ticket"] for slot in day["slots"]) for day in days), day_count)
            if day_count else None
        ),
        "primary_share": (
            Fraction(sum(not ticket.fallback_triggered for ticket in dispatched), len(dispatched))
            if dispatched else None
        ),
        "fallback_share": (
            Fraction(sum(ticket.fallback_triggered for ticket in dispatched), len(dispatched))
            if dispatched else None
        ),
        "fill_rate": None,
        "net_return_mean": None,
        "P05": None,
        "CVaR5": None,
        "worst_day": None,
        "max_drawdown": None,
        **{status: counts[status] for status in UNRESOLVED},
    }
    if complete:
        returns = [row["by_cost"][cost]["net_return"] for row in rows if row["status"] == EXECUTABLE]
        daily = [
            sum(slot["outcomes"][horizon]["by_cost"][cost]["net_return"] for slot in day["slots"]
                if slot["outcomes"][horizon]["status"] == EXECUTABLE) / Fraction(len(RANKS))
            for day in days
        ]
        ordered = sorted(daily)
        tail = Fraction(1, 20)
        report.update(
            fill_rate=Fraction(len(returns), len(slots)),
            net_return_mean=sum(returns) / len(returns) if returns else None,
            P05=_percentile(ordered, tail), CVaR5=_tail_mean(ordered, tail),
            worst_day=ordered[0], max_drawdown=_drawdown(daily),
        )
    return report


def _score(ledger, cost, off_calendar_rule_violation_count):
    denominators = len(RANKS) * len(ledger)
    horizon_results = {}
    for horizon in HORIZONS:
        rows = [slot["outcomes"][horizon] for day in ledger for slot in day["slots"]]
        counts = _counts(rows)
        hits = sum(row["by_cost"][cost]["hit"] == 1 for row in rows)
        complete = denominators > 0 and not off_calendar_rule_violation_count and not any(
            counts[status] for status in UNRESOLVED
        )
        horizon_results[horizon] = {
            "denominator": denominators,
            "hits_observed": hits,
            "resolved_count": counts[EXECUTABLE] + counts[KNOWN_MISS],
            "status_counts": counts,
            "hit_rate": Fraction(hits, denominators) if complete else None,
        }
    rates = [result["hit_rate"] for result in horizon_results.values()]
    return {
        "point_score": sum(rates) / len(HORIZONS) if all(rate is not None for rate in rates) else None,
        "horizons": horizon_results,
        "off_calendar_rule_violation_count": off_calendar_rule_violation_count,
        "by_regime": {
            regime: {
                horizon: _regime_report(
                    [day for day in ledger if day["regime"] == regime],
                    cost, horizon, off_calendar_rule_violation_count,
                )
                for horizon in HORIZONS
            }
            for regime in REGIMES
        },
    }


def evaluate(
    exchange_sessions: Sequence[str],
    common_days: Sequence[CommonDay],
    issued_by_day: Mapping[str, Sequence[Ticket]],
    evidence_by_ticket: Mapping[str, ExecutionEvidence],
    *,
    as_of_session: str,
):
    """Score the original five ranks per common day for 40 and 60 bp.

    Exchange sessions must be ordered and unique. A completed session bounds
    the observation view of opens. The cutoff and eligible pool are prepared
    inputs; this function validates normalized shape without granting authority.
    """
    calendar = tuple(exchange_sessions)
    calendar_dates = tuple(_session_date(session) for session in calendar)
    if any(first >= second for first, second in zip(calendar_dates, calendar_dates[1:])):
        raise ValueError("exchange calendar must be strictly increasing")
    indexes = {session: index for index, session in enumerate(calendar)}
    if as_of_session not in indexes:
        raise ValueError("as-of session is outside the exchange calendar")
    as_of_index = indexes[as_of_session]
    common_days = tuple(common_days)
    common_names = tuple(day.D for day in common_days)
    if (len(set(common_names)) != len(common_names)
            or any(session not in indexes or indexes[session] > as_of_index for session in common_names)
            or any(first >= second for first, second in zip(common_names, common_names[1:]))):
        raise ValueError("common days must be unique, chronological exchange sessions through as-of")
    if any(day.market_regime_id not in REGIMES for day in common_days):
        raise ValueError("unrecognized common-day market regime")

    common_name_set = set(common_names)
    off_calendar_submissions = {
        session: tuple(tickets)
        for session, tickets in issued_by_day.items()
        if session not in common_name_set and tickets
    }
    ledger = []
    common_identity = []
    for day in common_days:
        pool_members = _pool_members(day.eligible_pool)
        common_identity.append((day.D, day.market_regime_id, pool_members))
        slots, invalid_ranks, objective_anomaly = _dispatch(
            day, pool_members, tuple(issued_by_day.get(day.D, ())),
        )
        for slot in slots:
            evidence = None
            if slot["dispatch_state"] is None:
                evidence = evidence_by_ticket.get(slot["ticket"].ticket_sha256)
            slot["outcomes"] = _rank_outcomes(
                evidence, slot["dispatch_state"], calendar, indexes, indexes[day.D], as_of_index,
            )
        ledger.append({
            "session": day.D, "regime": day.market_regime_id,
            "eligible_pool": day.eligible_pool,
            "slots": tuple(slots), "invalid_rank_submissions": invalid_ranks,
            "objective_data_anomaly": objective_anomaly,
        })

    off_calendar_rule_violation_count = sum(map(len, off_calendar_submissions.values()))
    scores = {cost: _score(ledger, cost, off_calendar_rule_violation_count) for cost in COSTS_BPS}
    dispatch_counts = Counter(slot["dispatch_state"] for day in ledger for slot in day["slots"])
    return {
        "common_identity": (calendar, as_of_session, tuple(common_identity)),
        "ledger": tuple(ledger),
        "off_calendar_submissions": off_calendar_submissions,
        "off_calendar_submission_status": "RULE_VIOLATION" if off_calendar_submissions else None,
        "off_calendar_rule_violation_count": off_calendar_rule_violation_count,
        "common_day_count": len(ledger),
        "common_slots_per_horizon": len(RANKS) * len(ledger),
        "dispatch_slot_counts": {
            "accepted": dispatch_counts[None],
            "DATA_ANOMALY": dispatch_counts["DATA_ANOMALY"],
            "RULE_VIOLATION": dispatch_counts["RULE_VIOLATION"],
        },
        "score_complete": all(score["point_score"] is not None for score in scores.values()),
        "crown_authorized": False,
        "runnable_real_evaluation": RUNNABLE_REAL_EVALUATION,
        "scores": scores,
    }


def _daily_hits(day, cost_bps):
    return sum(
        slot["outcomes"][horizon]["by_cost"][cost_bps]["hit"]
        for slot in day["slots"] for horizon in HORIZONS
    )


def paired_block_ci(left, right, *, cost_bps=40, seed=BOOTSTRAP_SEED):
    """Return a 95% paired moving-block CI of common-session hit-score differences.

    Blocks are overlapping contiguous blocks of five common sessions, sampled
    using shared left/right dates and truncated back to the original length.
    An incomplete, mismatched, or non-resampleable common window has no CI.
    The direction diagnostic does not confer a crown; external coverage,
    risk, family and independent review gates still govern a competition.
    The seed argument accepts only the pre-registered integer seed.
    """
    if type(seed) is not int or seed != BOOTSTRAP_SEED:
        raise ValueError(f"paired block seed must be {BOOTSTRAP_SEED}")
    left_score = left["scores"][cost_bps]["point_score"]
    right_score = right["scores"][cost_bps]["point_score"]
    count = left["common_day_count"]
    result = {
        "cost_bps": cost_bps,
        "block_length": BLOCK_LENGTH,
        "seed": seed,
        "replicates": 0,
        "left_minus_right": None,
        "ci_low": None,
        "ci_high": None,
        "direction": None,
        "verdict": "NO_WINNER",
    }
    if left["common_identity"] != right["common_identity"]:
        return {**result, "status": "COMMON_IDENTITY_MISMATCH"}
    if left_score is None or right_score is None:
        return {**result, "status": "UNRESOLVED_COMMON_WINDOW"}
    if count <= BLOCK_LENGTH:
        return {**result, "status": "INSUFFICIENT_COMMON_SESSIONS"}

    differences = [
        _daily_hits(left_day, cost_bps) - _daily_hits(right_day, cost_bps)
        for left_day, right_day in zip(left["ledger"], right["ledger"], strict=True)
    ]
    source_starts = count - BLOCK_LENGTH + 1
    whole_blocks, tail = divmod(count, BLOCK_LENGTH)
    block_sums = [sum(differences[start:start + BLOCK_LENGTH]) for start in range(source_starts)]
    tail_sums = [sum(differences[start:start + tail]) for start in range(source_starts)]
    rng = Random(seed)
    samples = []
    for _ in range(BOOTSTRAP_REPLICATES):
        total = sum(block_sums[rng.randrange(source_starts)] for _ in range(whole_blocks))
        if tail:
            total += tail_sums[rng.randrange(source_starts)]
        samples.append(total)
    samples.sort()
    denominator = count * len(RANKS) * len(HORIZONS)
    low = Fraction(_percentile(samples, Fraction(1, 40)), denominator)
    high = Fraction(_percentile(samples, Fraction(39, 40)), denominator)
    direction = "LEFT_HIGHER" if low > 0 else "RIGHT_HIGHER" if high < 0 else None
    return {
        **result,
        "status": "COMPUTED",
        "replicates": BOOTSTRAP_REPLICATES,
        "left_minus_right": Fraction(sum(differences), denominator),
        "ci_low": low,
        "ci_high": high,
        "direction": direction,
        "verdict": "NO_WINNER" if direction else "TIE_OR_NO_WINNER",
    }
