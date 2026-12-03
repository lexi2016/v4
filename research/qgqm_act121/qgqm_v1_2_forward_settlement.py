"""ACT-121 full trading-session masked settlement with frozen D2A rules.

Synthetic callers have an in-memory helper. Real-domain formal settlement
must go through the V1.2 durable AtomicStore CAS. No trade or write interface.
"""
from dataclasses import dataclass
from math import ceil, fsum, isfinite
from threading import Lock
from typing import NamedTuple

import numpy as np

if __package__:
    from . import qgqm_v1_2_d2a_forward_radar as radar
else:
    import qgqm_v1_2_d2a_forward_radar as radar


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
BOOTSTRAP_PAUSED = "BOOTSTRAP_EMPTY_REPLICATE_PAUSED"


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
    sample_axis: tuple
    valid_event_mask: tuple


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
    T0: str | None = None
    runtime_allowed: bool = False
    production_allowed: bool = False
    buy_gate_updated: bool = False
    orders_sent: bool = False
    valid_event_mask: tuple = ()
    empty_replicate_count: int = 0
    bootstrap_index_sha256: str | None = None


def check_observation(scope, snapshot, expected_as_of, expected_entry):
    rows = snapshot["rows"]
    if snapshot["as_of_close"] != expected_as_of or snapshot["planned_entry"] != expected_entry:
        raise ValueError("LABEL_SNAPSHOT_NOT_NEXT_AUTHORIZED_CLOSE")
    if snapshot["status"] == radar.WARMUP_INSUFFICIENT and not rows:
        return rows
    synthetic = scope.domain == radar.SYNTHETIC
    if snapshot["status"] != ("SYNTHETIC_FORWARD_PREVIEW" if synthetic else "AUTHORIZED_FORWARD_LABEL"):
        raise ValueError("ISSUED_DOMAIN_LABEL_SNAPSHOT_REQUIRED")
    if tuple(row["security_id"] for row in rows) != scope.ids:
        raise ValueError("COMPLETE_FROZEN_LABEL_IDENTITY_REQUIRED")
    for row in rows:
        if (row["data_domain"] != scope.domain
                or row["observation_partition"] != radar.FORWARD_OBSERVATION
                or row["run_id"] != scope.authorization_id
                or row["as_of_close"] != expected_as_of or row["planned_entry_date"] != expected_entry
                or row["method_hash"] != radar.v1.METHOD_HASH
                or row["as_of_open_tradeability"] != "UNKNOWN"
                or row["T0"] != (None if synthetic else scope.calendar[scope.t0])
                or row["runtime_allowed"] is not (not synthetic)
                or row["production_allowed"] is not False or row["orders_sent"] is not False
                or row["buy_gate_updated"] is not False or row["RESEARCH_ONLY"] is not True):
            raise ValueError("FROZEN_LABEL_GOVERNANCE_OR_ORIGIN_MISMATCH")
        if synthetic:
            if row["preview_of_domain"] != radar.SYNTHETIC_PREVIEW_OF:
                raise ValueError("FROZEN_LABEL_PREVIEW_DOMAIN_MISMATCH")
        elif (row["implementation_hash"] != radar.SOURCE_SHA256
              or row["release_authorization_id"] != scope.authorization_id
              or row["input_manifest_hash"] != scope.authenticated_manifest_sha256):
            raise ValueError("FROZEN_LABEL_RELEASE_MISMATCH")
    return rows


def event_from_snapshot(scope, snapshot, at):
    if at + 1 > scope.last or at < scope.t0:
        raise ValueError("LABEL_CLOSE_OUTSIDE_AUTHORIZED_DATES")
    as_of, entry = scope.calendar[at:at + 2]
    rows = check_observation(scope, snapshot, as_of, entry)
    return _event_day(as_of, entry, rows, snapshot["label_provenance_sha256"], snapshot["projection_sha256"])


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


@dataclass(frozen=True, slots=True)
class PairedBootstrap:
    intervals: tuple
    empty_replicate_count: int
    candidate_block_count: int
    blocks_per_draw: int
    draw_index_sha256: str


def paired_block_intervals(valid_event_mask, deltas_known, deltas_q1):
    """Draw complete contiguous session blocks. Means count only mask hits."""
    mask = np.asarray(valid_event_mask)
    if (mask.dtype != np.bool_ or mask.ndim != 1 or len(mask) < BLOCK_LENGTH or not mask.any()
            or len(deltas_known) != len(mask) or len(deltas_q1) != len(mask)):
        raise ValueError("COMPLETE_FROZEN_SESSION_AXIS_AND_EVENT_MASK_REQUIRED")
    m = len(mask)
    deltas = np.column_stack((deltas_known, deltas_q1)).astype(np.float64)
    if deltas.shape != (m, 2) or not np.isfinite(deltas[mask]).all():
        raise ValueError(PAIR_UNDEFINED)
    starts_count, blocks = m - BLOCK_LENGTH + 1, ceil(m / BLOCK_LENGTH)
    starts = np.random.Generator(np.random.PCG64(BOOTSTRAP_SEED)).integers(
        0, starts_count, size=(BOOTSTRAP_REPLICATES, blocks))
    indices = (starts[..., None] + np.arange(BLOCK_LENGTH)).reshape(BOOTSTRAP_REPLICATES, -1)
    hits = mask[indices]
    counts = hits.sum(axis=1)
    empty = int((counts == 0).sum())
    draw_sha = radar.sha256(indices.astype(">i8").tobytes()).hexdigest()
    if empty:
        return PairedBootstrap((), empty, starts_count, blocks, draw_sha)
    totals = np.where(hits[..., None], deltas[indices], 0).sum(axis=1)
    means = totals / counts[:, None]
    bounds = np.percentile(means, [2.5, 97.5], axis=0, method="linear")
    center = deltas[mask].mean(axis=0)
    intervals = tuple((float(center[i]), float(bounds[0, i]), float(bounds[1, i])) for i in range(2))
    return PairedBootstrap(intervals, 0, starts_count, blocks, draw_sha)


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


def freeze_membership(scope, count, events):
    if count < MIN_LABEL_SESSIONS or len(events) < MIN_EVENT_SESSIONS:
        return None
    axis = scope.calendar[scope.t0:scope.t0 + count]
    ends = {day.signal_close for day in events}
    mask = tuple(day in ends for day in axis)
    if sum(mask) != len(events):
        raise ValueError("FROZEN_EVENTS_OUTSIDE_COMPLETE_SESSION_AXIS")
    key = radar.v1.content_hash(("QGQM_V12_MASKED_SESSION_SETTLEMENT", scope.authenticated_manifest_sha256,
                                 axis, mask, events))
    return Membership(count, axis[-1], events, key, axis, mask)


def _settle_membership(scope, membership, cache):
    """Internal calculation. The real caller publishes through durable CAS."""
    synthetic = scope.domain == radar.SYNTHETIC
    common = {"synthetic_only": synthetic, "T0": None if synthetic else scope.calendar[scope.t0],
              "runtime_allowed": not synthetic}
    if membership is None:
        return Result("MEMBERSHIP_NOT_FROZEN", None, **common)
    daily, _entries, _ = radar._require_projection(scope, cache)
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
        trades = tuple(_trade(code, d, through, cal, lambda day: daily[day - scope.first][1][symbols[code]])
                       for code in event.known)
        pending = (pending or through < d + EXIT_OFFSET
                   or any(trade.state.startswith("PENDING") for trade in trades))
        samples.append(_event_outcome(event, trades))
    details = {"sample_axis": membership.sample_axis, "samples": tuple(samples),
               "valid_event_mask": membership.valid_event_mask, **common}
    if pending:
        return Result("FROZEN_WAITING_FOR_MATURITY", membership, **details)
    if any(sample.delta_known is None or sample.delta_q1 is None for sample in samples):
        return Result(PAIR_UNDEFINED, membership, **details)
    by_signal = {sample.day.signal_close: sample for sample in samples}
    known = [by_signal[day].delta_known if day in by_signal else None for day in membership.sample_axis]
    q1 = [by_signal[day].delta_q1 if day in by_signal else None for day in membership.sample_axis]
    paired = paired_block_intervals(membership.valid_event_mask, known, q1)
    if paired.empty_replicate_count:
        return Result(BOOTSTRAP_PAUSED, membership, empty_replicate_count=paired.empty_replicate_count,
                      bootstrap_index_sha256=paired.draw_index_sha256, **details)
    negative = any(mean <= 0 or upper < 0 for mean, _lower, upper in paired.intervals)
    return Result(FALSIFIED if negative else NOT_FALSIFIED, membership, bootstrap=paired.intervals,
                  bootstrap_index_sha256=paired.draw_index_sha256, formally_settled=True, **details)


class ShadowSettlement:
    """Synthetic-only in-memory convenience, never a real finalization route."""

    def __init__(self, scope):
        radar._scope_required(scope)
        if scope.domain != radar.SYNTHETIC:
            raise PermissionError("REAL_FORMAL_SETTLEMENT_REQUIRES_DURABLE_CAS")
        self._scope = scope
        self._lock = Lock()
        self._count = 0
        self._events = ()
        self._membership = None
        self._terminal = None

    @property
    def membership(self):
        return self._membership

    def ingest_label(self, preview):
        with self._lock:
            if self._membership is not None:
                raise ValueError("FROZEN_MEMBERSHIP_CANNOT_APPEND")
            snapshot = radar.label_payload(self._scope, preview)
            event = event_from_snapshot(self._scope, snapshot, self._scope.t0 + self._count)
            if event is not None:
                self._events = (*self._events, event)
            self._count += 1
            self._membership = freeze_membership(self._scope, self._count, self._events)
            return self._membership

    def settle(self, cache):
        with self._lock:
            if self._terminal is not None:
                raise ValueError("SETTLEMENT_ALREADY_FINALIZED")
            result = _settle_membership(self._scope, self._membership, cache)
            if result.status not in ("MEMBERSHIP_NOT_FROZEN", "FROZEN_WAITING_FOR_MATURITY"):
                self._terminal = result
            return result


submit_order = update_buy_gate = write_production = radar.submit_order
