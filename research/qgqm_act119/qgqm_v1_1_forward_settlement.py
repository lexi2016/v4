"""ACT-119 deterministic one-shot synthetic settlement, with real T0 held.

The caller can retain the frozen identity and receipt for review. There is no
durable runtime store, schedule, market-data loader, or order interface here.
"""
from dataclasses import dataclass
from math import ceil, fsum, isfinite
from threading import Lock
from typing import NamedTuple

import numpy as np

if __package__:
    from . import qgqm_v1_1_d2a_forward_radar as radar
else:
    import qgqm_v1_1_d2a_forward_radar as radar


BUY_FEE = .001
SELL_FEE = .003
EXIT_OFFSET = 5
MIN_LABEL_SESSIONS = 120
MIN_EVENT_SESSIONS = 60
BLOCK_LENGTH = 20
BOOTSTRAP_REPLICATES = 1999
BOOTSTRAP_SEED = 20261204
BASELINE = "DNA_KNOWN_EW_MEAN"
FALSIFIED = "FORWARD_FALSIFIED_ARCHIVE_V1"
NOT_FALSIFIED = "FORWARD_NOT_FALSIFIED_RESEARCH_ONLY"
PAIR_UNDEFINED = "FROZEN_EVENT_DAY_PAIRED_RETURN_UNDEFINED"


class EventDay(NamedTuple):
    signal_close: str
    planned_entry: str
    known: tuple
    top: tuple
    bottom: tuple
    label_sha256: str
    label_provenance_sha256: str
    projection_provenance_sha256: str


class Membership(NamedTuple):
    observation_count: int
    freeze_as_of_close: str
    events: tuple
    settlement_id: str


@dataclass(frozen=True, slots=True)
class Trade:
    security_id: str
    entry_date: str
    due_date: str | None
    state: str
    exit_date: str | None = None
    net_return: float | None = None
    deferrals: tuple = ()
    stale_mark_days: tuple = ()


@dataclass(frozen=True, slots=True)
class EventOutcome:
    day: EventDay
    trades: tuple
    r_q5: float | None
    r_q1: float | None
    r_known: float | None
    delta_known: float | None
    delta_q1: float | None


@dataclass(frozen=True, slots=True)
class Result:
    status: str
    membership: Membership | None
    sample_axis: tuple = ()
    samples: tuple = ()
    bootstrap: tuple = ()
    synthetic_only: bool = True
    formally_settled: bool = False
    T0: None = None
    runtime_allowed: bool = False
    production_allowed: bool = False
    buy_gate_updated: bool = False
    orders_sent: bool = False


def _check_rows(scope, preview, expected_as_of, expected_entry):
    rows, provenance, projection = radar._verified_label(scope, preview)
    if (type(preview) is not radar.ForwardPreview or preview.as_of_close != expected_as_of
            or preview.planned_entry_date != expected_entry):
        raise ValueError("LABEL_SNAPSHOT_NOT_NEXT_AUTHORIZED_CLOSE")
    if preview.status == radar.WARMUP_INSUFFICIENT and not rows:
        return rows, provenance, projection
    if preview.status != "SYNTHETIC_FORWARD_PREVIEW":
        raise ValueError("SYNTHETIC_LABEL_SNAPSHOT_REQUIRED")
    if tuple(row["security_id"] for row in rows) != scope.ids:
        raise ValueError("COMPLETE_FROZEN_LABEL_IDENTITY_REQUIRED")
    for row in rows:
        if (row["data_domain"] != radar.SYNTHETIC
                or row["preview_of_domain"] != radar.AUTHORIZED_FORWARD
                or row["observation_partition"] != radar.FORWARD_OBSERVATION
                or row["run_id"] != scope.authorization_id
                or row["as_of_close"] != expected_as_of or row["planned_entry_date"] != expected_entry
                or row["method_hash"] != radar.v1.METHOD_HASH
                or row["as_of_open_tradeability"] != "UNKNOWN"
                or row["T0"] is not None or row["runtime_allowed"] is not False
                or row["production_allowed"] is not False or row["orders_sent"] is not False
                or row["buy_gate_updated"] is not False):
            raise ValueError("FROZEN_LABEL_GOVERNANCE_OR_ORIGIN_MISMATCH")
    return rows, provenance, projection


def _event_day(as_of, planned, rows, provenance, projection):
    participants = tuple(row for row in rows if row.get("event_context") == radar.v1.SURGE
                         and row.get("event_status") == "CONFIRMED"
                         and row.get("low_amount_membership") is True)
    if not participants:
        return None
    try:
        known = tuple(sorted((row for row in participants if row["dna_available"] is True),
                             key=lambda row: row["rank"]))
    except TypeError as exc:
        raise ValueError("FROZEN_LABEL_RANK_REQUIRED") from exc
    n = len(known)
    if any(type(row["N"]) is not int or row["N"] != n or row["rank_N"] != n for row in participants):
        raise ValueError("FROZEN_LABEL_N_MISMATCH")
    if n < 5:
        return None
    if tuple(row["rank"] for row in known) != tuple(range(1, n + 1)):
        raise ValueError("FROZEN_LABEL_RANK_ORDER_MISMATCH")
    if any(not isfinite(row["raw_score"]) for row in known):
        raise ValueError("FROZEN_LABEL_KNOWN_SCORE_REQUIRED")
    identity = tuple(row["security_id"] for row in known)
    expected_order = tuple(row["security_id"] for row in
                           sorted(known, key=lambda row: (-row["raw_score"], row["security_id"])))
    if identity != expected_order:
        raise ValueError("FROZEN_LABEL_SCORE_ORDER_MISMATCH")
    expected_group = f"{planned}/{radar.v1.SURGE}/LOW_AMOUNT"
    candidate_ids = tuple(row["security_id"] for row in participants)
    expected_digest = radar.v1.content_hash((expected_group, candidate_ids, identity))
    if any(row["rank_universe_id"] != expected_group or row["rank_universe_hash"] != expected_digest
           for row in participants):
        raise ValueError("FROZEN_LABEL_RANK_UNIVERSE_MISMATCH")
    q = n // 5
    expected_tiers = ("Q5",) * q + ("Q2_Q4_NEUTRAL",) * (n - 2 * q) + ("Q1",) * q
    if tuple(row["dna_tier"] for row in known) != expected_tiers:
        raise ValueError("FROZEN_LABEL_TIER_MISMATCH")
    label_sha = radar.v1.content_hash(participants)
    return EventDay(as_of, planned, identity, identity[:q], identity[-q:], label_sha, provenance, projection)


def paired_block_intervals(deltas_known, deltas_q1):
    """Cartesian candidates are non-circular contiguous length-20 blocks.

    Each replicate draws ceil(n/20) starts with replacement and retains the
    full last block. The same indices feed both paired means; n is preserved
    for the original, unresampled means. Percentiles use linear interpolation.
    """
    deltas = np.column_stack((deltas_known, deltas_q1)).astype(np.float64)
    n = len(deltas)
    if n < BLOCK_LENGTH or not np.isfinite(deltas).all():
        raise ValueError("COMPLETE_FINITE_FROZEN_PAIR_AXIS_REQUIRED")
    starts = np.random.Generator(np.random.PCG64(BOOTSTRAP_SEED)).integers(
        0, n - BLOCK_LENGTH + 1, size=(BOOTSTRAP_REPLICATES, ceil(n / BLOCK_LENGTH)))
    indices = (starts[..., None] + np.arange(BLOCK_LENGTH)).reshape(BOOTSTRAP_REPLICATES, -1)
    means = deltas[indices].mean(axis=1)
    bounds = np.percentile(means, [2.5, 97.5], axis=0, method="linear")
    center = deltas.mean(axis=0)
    return tuple((float(center[i]), float(bounds[0, i]), float(bounds[1, i])) for i in range(2))


def _trade(code, d, through, cal, quote):
    due = d + EXIT_OFFSET
    due_date = cal[due] if due < len(cal) else None
    entry_date = cal[d]
    if through < d:
        return Trade(code, entry_date, due_date, "PENDING_ENTRY")
    entry, prior = quote(d), quote(d - 1)
    regime = radar.v1.regime_for(code, entry_date)
    if entry.verified_open is not True or not isfinite(entry.opening):
        return Trade(code, entry_date, due_date, "EXCLUDED_MISSING_OPEN")
    limit = {"L10": .095, "L20": .195}.get(regime)
    if limit is None or not prior.trusted_hfq:
        return Trade(code, entry_date, due_date, "EXCLUDED_UNKNOWN_OPENING_RULE")
    if entry.opening >= prior.close * (1 + limit):
        return Trade(code, entry_date, due_date, "EXCLUDED_OPENING_LIMIT_PROXY")

    last_trusted = prior.close
    stale, deferred = [], []
    for t in range(d, through + 1):
        bar = quote(t)
        trusted = bar.trusted_hfq
        if not trusted:
            stale.append(cal[t])
        if t >= due:
            if not trusted:
                deferred.append((cal[t], "missing_trusted_close"))
            elif bar.high == bar.low and bar.close < last_trusted:
                deferred.append((cal[t], "directional_one_price_down_proxy"))
            else:
                value = bar.close / entry.opening * (1 - SELL_FEE) / (1 + BUY_FEE) - 1
                return Trade(code, entry_date, due_date, "MATURE", cal[t], value,
                             tuple(deferred), tuple(stale))
        if trusted:
            last_trusted = bar.close
    return Trade(code, entry_date, due_date, "PENDING_EXIT", deferrals=tuple(deferred),
                 stale_mark_days=tuple(stale))


def _event_outcome(entry, trades):
    eligible = {trade.security_id: trade.net_return for trade in trades if trade.state == "MATURE"}
    groups = tuple(tuple(eligible[code] for code in group if code in eligible)
                   for group in (entry.top, entry.bottom, entry.known))
    q5, q1, known = (fsum(values) / len(values) if values else None for values in groups)
    return EventOutcome(entry, trades, q5, q1, known,
                        q5 - known if q5 is not None and known is not None else None,
                        q5 - q1 if q5 is not None and q1 is not None else None)


class ShadowSettlement:
    """Freeze labels chronologically and settle once on this bound instance.

    A future live caller would need a durable compare-and-set for settlement_id
    and ACT-120 authorization. This design-only instance never makes trades.
    """

    def __init__(self, scope):
        radar._scope_required(scope)
        self._scope = scope
        self._lock = Lock()
        self._count = 0
        self._event_days = ()
        self._membership = None
        self._terminal = None

    @property
    def membership(self):
        return self._membership

    def ingest_label(self, preview):
        with self._lock:
            if self._membership is not None:
                raise ValueError("FROZEN_MEMBERSHIP_CANNOT_APPEND")
            scope = self._scope
            at = scope.t0 + self._count
            if at + 1 > scope.last:
                raise ValueError("LABEL_CLOSE_OUTSIDE_AUTHORIZED_DATES")
            as_of, entry = scope.calendar[at:at + 2]
            rows, provenance, projection = _check_rows(scope, preview, as_of, entry)
            event = _event_day(as_of, entry, rows, provenance, projection)
            if event is not None:
                self._event_days = (*self._event_days, event)
            self._count += 1
            if self._count >= MIN_LABEL_SESSIONS and len(self._event_days) >= MIN_EVENT_SESSIONS:
                key = radar.v1.content_hash((scope.authenticated_manifest_sha256, as_of, self._count,
                                            self._event_days))
                self._membership = Membership(self._count, as_of, self._event_days, key)
            return self._membership

    def settle(self, cache):
        """Withhold on any pending entry or exit, preserving every frozen day."""
        with self._lock:
            if self._terminal is not None:
                raise ValueError("SETTLEMENT_ALREADY_FINALIZED")
            membership, scope = self._membership, self._scope
            if membership is None:
                return Result("MEMBERSHIP_NOT_FROZEN", None)
            daily, _entries, _projection_sha = radar._require_projection(scope, cache)
            cal = scope.calendar
            dates = tuple(day for day, _ in daily)
            if not dates or dates != cal[scope.first:scope.first + len(dates)] or dates[-1] > cal[scope.last]:
                raise ValueError("MATURITY_PROJECTION_MUST_BE_CONTIGUOUS_AND_AUTHORIZED")
            through = scope.first + len(dates) - 1
            symbols = {code: i for i, code in enumerate(scope.ids)}
            samples = []
            pending = False
            for event in membership.events:
                d = cal.index(event.planned_entry)
                trades = tuple(_trade(code, d, through, cal,
                                      lambda day: daily[day - scope.first][1][symbols[code]])
                               for code in event.known)
                pending = (pending or through < d + EXIT_OFFSET
                           or any(trade.state.startswith("PENDING") for trade in trades))
                samples.append(_event_outcome(event, trades))
            axis = tuple(event.planned_entry for event in membership.events)
            if pending:
                return Result("FROZEN_WAITING_FOR_MATURITY", membership, axis, tuple(samples))
            if any(sample.delta_known is None or sample.delta_q1 is None for sample in samples):
                self._terminal = Result(PAIR_UNDEFINED, membership, axis, tuple(samples))
                return self._terminal
            intervals = paired_block_intervals([sample.delta_known for sample in samples],
                                               [sample.delta_q1 for sample in samples])
            negative = any(mean <= 0 or upper < 0 for mean, _lower, upper in intervals)
            self._terminal = Result(FALSIFIED if negative else NOT_FALSIFIED, membership, axis,
                                    tuple(samples), intervals, formally_settled=True)
            return self._terminal


submit_order = update_buy_gate = write_production = radar.submit_order
