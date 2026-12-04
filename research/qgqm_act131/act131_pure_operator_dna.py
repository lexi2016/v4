"""ACT-131 signed HFQ operator DNA research. Run as a module from the task worktree."""
from __future__ import annotations

import argparse
from base64 import b64encode
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic
import zlib

import numpy as np
from threadpoolctl import threadpool_limits

from research.qgqm_act130 import act130_daily_kb_ultrashort as base


HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
CONTROL = ROOT / "controller"
METHOD_FILE = CONTROL / "writer_method.json"
SUMMARY = ROOT / "deliverables/ACT131_SUMMARY.json"
REPORT = ROOT / "deliverables/ACT131_REPORT.md"
FIRST, LAST, EVAL_FIRST = base.FIRST, base.LAST, base.EVAL_FIRST
POLICY = "AUTHORIZED_APP_LAYER_PROJECTION_ZERO_2024_DECODE"
HORIZONS, FEES, TOP, SLOTS = (2, 3, 5), {40: (.001, .003), 60: (.001, .005)}, 5, 10
YEARS = ("2020", "2021", "2022", "2023")
LANES = ("E_SURGE_LOW_AMOUNT", "E_PULLBACK_LOW_AMOUNT")
NAMES = ("P1_DNA_SELF_SURGE_EDGE", "P2_DNA_FOLLOWTHROUGH", "P3_DNA_PULLBACK_REBOUND")
DRAWS, PERMS, SEED = 5000, 199, 131_20261204
EMPTY, CASH, NORMAL, DELAYED, UNRESOLVED, NO_ENTRY_CALENDAR, BUSY, ENTRY_AMBIGUOUS = range(8)
STATUS = ("NO_CANDIDATE_CASH", "UNBUYABLE_CASH", "NORMAL_EXIT", "DELAYED_EXIT",
          "YEAR_END_UNRESOLVED_UNKNOWN", "YEAR_END_PENDING_ENTRY_UNKNOWN", "CAPACITY_BUSY_CASH",
          "ENTRY_TRADABILITY_UNKNOWN_RESERVED_CASH")
OPEN_OK, OPEN_UNKNOWN, OPEN_LIMIT, OPEN_AMBIGUOUS = range(4)
EXIT_OK, EXIT_UNKNOWN, EXIT_LIMIT, EXIT_AMBIGUOUS = range(4)
METHOD = {
    "source": "ACT130 at 5989814c, pinned signed Futu HFQ daily archive; reuse exact authority, roster, frozen open quote adapter and application-level decoder fence",
    "mixed_container_policy": POLICY,
    "time": {"history": [FIRST, LAST], "signals": [EVAL_FIRST, LAST], "entry_offset": 1,
             "exit_offsets": list(HORIZONS), "no_in_domain_due": "original obligation kept UNKNOWN; no 2024 label"},
    "P1": "own HFQ candle C>O, close return >=.03, V>1.3*MA20(V); historical net T5 excess",
    "P2": "own HFQ C>O and close return >=.02; both actual historical T3 and T5 net outcomes >0",
    "P3": "own HFQ C<O, return <=-.02, V<.9*MA20(V); historical net T5 excess",
    "historical_outcome": "40bp, same legal admission/exit clocks and cash rule as live simulation. P1/P3 benchmark is equal weight on the original allowed d pool, among same-event-day paths already settled by the own label release (dated eligible opening-cash and closed paths, raw d labels never refreshed retrospectively). Own exits delayed past cutoff and impossible right-edge entries contribute no released label. Separate counts disclosed.",
    "feature_window": "event [d−504,d−25], earliest admissible archive date if left edge is truncated; actual release <=d−20; report incomplete warm-up",
    "shrinkage": "same d amount tercile means of other eligible stocks' raw own estimates m>=8; w=m/(m+10), m<8 uses peer prior only. Empty peer prior stays UNKNOWN. MAD ±3 and population z on eligible d cross-section.",
    "baseline": "inherited ACT130 known-as-of ACT117 core_profile(d), daily_scores, d+1 dated board regime and original LOW_AMOUNT/event rules. Last d uses board regime on d with no out-of-domain discovery.",
    "selection": "same comparable lane with finite components within each contrast; lexical ties; freeze 5 ranks before next opening. Empty or known unfillable opening is cash, no refill. Cohort UNKNOWN is retained as a value-null row, not a realized zero. Primary estimand is day-equal fixed Top5 net excess spread Arm2−Arm0 on shared terminal-known signal dates. Same candidate support makes the pool benchmark cancel exactly.",
    "account": "ten independent 10% initial cash sleeves, no transfers, each reuses its own cash once free. Earliest-number free sleeve assigned in frozen ranking order at the open; allocation frozen before opening checks. Closing sales are never recycled into the same opening. Repeated symbols across distinct sleeves are separate obligations. No discretionary controls.",
    "marking": "close NAV marks held units at current trusted HFQ (including directional limit close); otherwise carry last observed close since entry or entry open. No synthetic sales. EOY unresolved tracked as liability; terminal marked return, CAGR, DD and Sharpe are valuation-based and realized performance stays unknown where unresolved.",
    "quotes": "raw signed integer-cent OHLC determines exact rounded limit compatibility; HFQ only values returns. Board and date set ordinary 10% or 20%. Possible mainboard/pre-reform growth 5% risk-warning status is unknown without a stamped daily flag; absence of the flag is never treated as non-ST. No authoritative current-cent reference on an affine transition, after a missing calendar close, or within first five observed sessions. An otherwise trusted nonflat close is executable by the SOP. Flat exit at a possible lower band with unknown status/reference is held; a capped nonflat opening with unobservable fill queue or a possible risk cap is UNKNOWN, cash reserved for the assigned morning only, no estimated fill. Data-backed known cash/no-fill and unresolved labels remain distinct.",
    "exchange_rule_references": [
        {"applies": "SSE historical rules normal/risk bands and raw limit rounding", "primary_url": "https://www.sse.com.cn/lawandrules/sselawsrules/repeal/rules/c/c_20230418_5720136.shtml"},
        {"applies": "SSE 2023 rules 3.3.17, 4.4.10", "primary_url": "https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/c_20250612_10824490.shtml"},
        {"applies": "SZSE 2023 mainstream rates and no-limit exceptions", "primary_url": "https://investor.szse.cn/institute/rules/t20230629_601434.html"},
        {"applies": "SZSE dated growth ST rule transition 2020", "primary_url": "https://www.szse.cn/disclosure/notice/general/t20200710_579459.html"},
    ],
    "fees": {str(k): list(v) for k, v in FEES.items()},
    "multiplicity": "one predeclared 18-cell family at 40bp, 5000 shared nonoverlapping calendar-quarter bootstrap draws. Intersection of pair supports for joint SPA and max-T, no zero imputation. Hansen consistent null recenters clearly inferior terms; max-T recenters all at zero. Simultaneous centered stock-cluster multiplier intervals use fixed seed and equal-day paired stock contributions.",
    "identity": "199 exchangeable conditional permutations. Independently seeded continuous keys per replicate and stock stay fixed throughout calendar; sorted keys induce a within-date/lane/Amount-tercile/volatility-tercile mapping, unchanged on dates of identical membership. Unknown strata are fixed. Arm0 stays fixed, Arm1 and Arm2 receive the same donor P z vector. Compare both margins on shared true/all-replicate known dates with one-sided plus-one and max for intersection-union.",
    "knife": "case-specific Arm2 positive settled contribution ranks winners; remove Top3 stock IDs or Top3 fixed five-exchange-session lane event clusters from both original cohort comparisons and 10-sleeve books. Denied ranks stay empty with no rerank/refill. Also compare separate 60bp simulations.",
    "residual": "2023 quarterly signal-date fixed-slot paired returns, wins, reasons, top/bottom tails, and account mark changes by closing date; unresolved counts retained separately",
    "B": DRAWS, "identity_replicates": PERMS, "seed": SEED, "fit_count": 0,
}


def insist(condition, message):
    if not condition:
        raise ValueError(message)


class LimitCapture(base.VwapCapture):
    """Capture raw cents from the admitted payload and identify HFQ discontinuities."""

    def __init__(self, dates, ids):
        super().__init__(dates, ids)
        self.cents = np.zeros((4, len(dates), len(ids)), np.int32)
        self.same_reference_basis = np.zeros((len(dates), len(ids)), bool)

    @contextmanager
    def bound(self):
        local = base.prior.local_daily
        factors_before, affine_before = local._rehab_state, local.hfq_affine

        def factors(code, sources, roots, ledger):
            result = factors_before(code, sources, roots, ledger)
            if self.pending and result[0] is not None:
                i = np.fromiter(self.pending, dtype=int, count=len(self.pending))
                insist(np.all((i >= 0) & (i < self.cents.shape[1])), "RAW_CAPTURE_DATE_OUTSIDE_SIGNED_AXIS")
                bars = np.asarray(tuple(self.pending.values()), dtype=float)
                numeric = bars[:, :4]
                insist(np.all(numeric >= 0) and np.all(numeric == np.floor(numeric))
                        and np.all(numeric < np.iinfo(np.int32).max), "INVALID_RAW_TDX_TICK")
                self.cents[:, i, self.col] = numeric.T.astype(np.int32)
            return result

        def affine(calendar, events):
            transforms = affine_before(calendar, events)
            a = np.asarray(transforms)
            self.same_reference_basis[1:, self.col-1] = np.all(a[1:] == a[:-1], axis=1)
            return transforms

        local._rehab_state, local.hfq_affine = factors, affine
        try:
            with super().bound():
                yield
        finally:
            local._rehab_state, local.hfq_affine = factors_before, affine_before


def bind_signed_read():
    base.ROOT = ROOT
    base.CONTROL = CONTROL
    base.ROSTER = ROOT / "temp_cache/approved_roster.json"
    base.METHOD_RECEIPT = METHOD_FILE
    base.IO_RECEIPT = CONTROL / "writer_act131_io.json"
    base.SUMMARY, base.REPORT = SUMMARY, REPORT
    inherited = base.VwapCapture
    base.VwapCapture = LimitCapture
    try:
        return base.signed_read()
    finally:
        base.VwapCapture = inherited


def terciles(values, eligible):
    out = np.zeros(values.size, np.int8)
    ids = np.flatnonzero(eligible & np.isfinite(values))
    ordered = ids[np.argsort(values[ids], kind="stable")]
    for code, group in enumerate(np.array_split(ordered, 3), 1):
        out[group] = code
    return out


def vol20(close):
    changes = base.ratio(close, base.lag(close)) - 1
    mean = base.rolling_mean(changes, 20)
    return np.sqrt(np.maximum(base.rolling_mean(changes**2, 20) - mean**2, 0.))


def signal_inputs(tape, opening, first, active):
    """Use the inherited signal recipe and allow an explicit final right-edge intention."""
    prior = base.prior
    radar = prior.radar
    columns = (tape.opening, tape.high, tape.low, tape.close, tape.volume, tape.amount,
               tape.state == prior.TRADE, opening)
    dates, ids = tape.dates, tape.ids
    histories = []
    for i in range(len(ids)):
        bars = map(lambda values: radar.Bar(*values),
                   zip(*(a[:, i].tolist() for a in columns), strict=True))
        histories.append(radar.History(bars, first, len(dates) - 1))
    print("ACT131_FULL_DATED_SIGNAL_HISTORIES_READY", flush=True)
    shape = (len(dates) - first, len(ids))
    d2 = np.full(shape, np.nan)
    event = np.zeros(shape, np.uint8)
    low = np.zeros(shape, bool)
    amount_group, vol_group = np.zeros(shape, np.int8), np.zeros(shape, np.int8)
    vola = vol20(tape.close)
    for no, day in enumerate(range(first, len(dates))):
        day_open = min(day + 1, len(dates) - 1)
        regimes = tuple(radar.regime_for(code, dates[day_open]) for code in ids)
        amounts, amps = zip(*(hist.group_inputs(day + 1) for hist in histories), strict=True)
        tiers = radar.amount_tiers(regimes, amounts, ids)
        low[no, [i for i, group in tiers.items() if group == 1]] = True
        event[no] = [1 if h.events[day] == radar.SURGE else 2 if h.events[day] == radar.PULLBACK else 0
                     for h in histories]
        profiles = tuple(radar.core_profile(day, h.intraday, h.close) for h in histories)
        scores, _ = radar.daily_scores(regimes, amps, amounts, profiles, ids)
        if scores:
            indices, values = zip(*scores.items(), strict=True)
            d2[no, list(indices)] = values
        eligible = active[day] & np.array([r is not None for r in regimes])
        amount_group[no] = terciles(np.asarray(amounts), eligible)
        vol_group[no] = terciles(vola[day], eligible)
        if (no + 1) % 250 == 0:
            print(f"ACT131_SIGNAL_SESSIONS={no+1}", flush=True)
    return d2, low, event, amount_group, vol_group


@dataclass(frozen=True)
class Market:
    opening: np.ndarray
    close: np.ndarray
    mark: np.ndarray
    entry_state: np.ndarray
    exit_state: np.ndarray
    next_exit: np.ndarray


def exchange_bands(ref, rate):
    """Nearest cent, half-up, with the minimum one-tick move."""
    ref, rate = np.asarray(ref, np.int64), np.asarray(rate, np.int64)
    high = np.maximum(ref+1, (ref * (100+rate) + 50)//100)
    low = np.maximum(1, np.minimum(ref-1, (ref * (100-rate) + 50)//100))
    return high, low


def quote_gate(raw_open, raw_high, raw_low, raw_close, ref, ordinary, ref_valid, trusted, verified_open):
    upper, lower = exchange_bands(ref, ordinary)
    risk_upper, risk_lower = exchange_bands(ref, 5)
    possible_risk = ordinary == 10
    flat = (raw_high == raw_low) & (raw_high > 0)
    known_quote = (raw_open > 0) & verified_open
    opening = np.full(raw_open.shape, OPEN_UNKNOWN, np.uint8)
    opening[known_quote] = OPEN_AMBIGUOUS
    inside = ref_valid & (raw_open >= lower) & (raw_open < upper) & ~(possible_risk & (raw_open == risk_upper))
    opening[known_quote & inside] = OPEN_OK
    confirmed_upper = ref_valid & flat & (raw_open == upper)
    opening[known_quote & confirmed_upper & ~(possible_risk & (upper == risk_upper))] = OPEN_LIMIT

    exits = np.full(raw_close.shape, EXIT_UNKNOWN, np.uint8)
    exits[trusted & ~flat] = EXIT_OK
    exits[trusted & flat] = EXIT_AMBIGUOUS
    normal_lower = ref_valid & (raw_close == lower) & ~(possible_risk & (lower == risk_lower))
    exits[trusted & flat & normal_lower] = EXIT_LIMIT
    clear_flat = (ref_valid & (raw_close > lower) &
                  ~(possible_risk & (raw_close == risk_lower)))
    exits[trusted & flat & clear_flat] = EXIT_OK
    return opening, exits


def market_from(tape, opening, capture):
    trusted = (tape.state == base.prior.TRADE) & np.isfinite(tape.close) & (tape.close > 0.)
    raw = capture.cents
    insist(raw.shape[1:] == tape.close.shape and np.all(raw[1, trusted] >= raw[2, trusted]) and
           np.all(raw[2, trusted] > 0), "SIGNED_RAW_CLOSE_INCOMPLETE")
    mark = np.full(tape.close.shape, np.nan)
    last = np.full(tape.close.shape[1], np.nan)
    exit_state = np.full(tape.close.shape, EXIT_UNKNOWN, np.uint8)
    entry_state = np.full(tape.close.shape, OPEN_UNKNOWN, np.uint8)
    trade_days = np.zeros(tape.close.shape[1], np.int64)
    radar = base.prior.radar
    for t, good in enumerate(trusted):
        if t > 0:
            ordinary = np.array([{"L10": 10, "L20": 20}.get(radar.regime_for(i, tape.dates[t]), 0)
                                 for i in tape.ids], dtype=np.int64)
            ref = raw[3, t-1]
            valid = (ordinary > 0) & (ref > 0) & trusted[t-1] & capture.same_reference_basis[t] & (trade_days >= 5)
            verified_open = trusted[t-1] & np.isfinite(opening[t]) & (opening[t] > 0.)
            entry_state[t], exit_state[t] = quote_gate(*raw[:, t], ref, ordinary, valid, good, verified_open)
        else:
            exit_state[0, good] = EXIT_AMBIGUOUS
        last = np.where(good, tape.close[t], last)
        mark[t] = last
        trade_days += good
    next_exit = np.full(tape.close.shape, -1, dtype=np.int16)
    for t in range(len(tape.dates) - 1, -1, -1):
        later = next_exit[t+1] if t+1 < len(tape.dates) else -1
        next_exit[t] = np.where(exit_state[t] == EXIT_OK, t, later)
    return Market(opening, tape.close, mark, entry_state, exit_state, next_exit)


@dataclass(frozen=True)
class Execution:
    labels: np.ndarray
    state: np.ndarray
    entry: np.ndarray
    due: np.ndarray
    actual: np.ndarray
    open_reason: np.ndarray


def execution(names, signal_dates, horizon, market, bp):
    """A dense slot tensor. Unknown booked exits never become zeros or disappear."""
    insist(horizon in HORIZONS, "ILLEGAL_HOLD_HORIZON")
    d = np.asarray(signal_dates)
    shape = (1,) * (names.ndim - 2) + (len(d), 1)
    want_entry = np.broadcast_to((d + 1).reshape(shape), names.shape)
    want_exit = np.broadcast_to((d + horizon).reshape(shape), names.shape)
    limit = market.close.shape[0]
    chosen = names >= 0
    sid = np.maximum(0, names)
    has_entry = chosen & (want_entry < limit)
    lookup_entry = np.minimum(want_entry, limit - 1)
    reason = market.entry_state[lookup_entry, sid]
    bought = has_entry & (reason == OPEN_OK)
    target = market.next_exit[np.minimum(want_exit, limit - 1), sid]
    finite_exit = bought & (want_exit < limit) & (target >= 0)
    exit_day = np.where(finite_exit, target, -1)
    state = np.full(names.shape, EMPTY, np.uint8)
    state[chosen & ~has_entry] = NO_ENTRY_CALENDAR
    state[has_entry & ~bought] = CASH
    state[has_entry & (reason == OPEN_AMBIGUOUS)] = ENTRY_AMBIGUOUS
    state[bought & ~finite_exit] = UNRESOLVED
    state[finite_exit & (target == want_exit)] = NORMAL
    state[finite_exit & (target > want_exit)] = DELAYED
    price_in = market.opening[lookup_entry, sid]
    price_out = market.close[np.maximum(0, target), sid]
    buy_fee, sell_fee = FEES[bp]
    returns = base.ratio(price_out, price_in) * (1 - sell_fee) / (1 + buy_fee) - 1
    labels = np.where(finite_exit, returns, np.where((state == EMPTY) | (state == CASH), 0., np.nan))
    insist(np.isfinite(labels[finite_exit]).all(), "FINITE_EXECUTION_LABEL_REQUIRED")
    entry = np.where(bought, want_entry, -1)
    due = np.where(chosen & (want_exit < limit), want_exit, -1)
    return Execution(labels, state, entry, due, exit_day, np.where(has_entry, reason.astype(np.int8), -1))


def histories(tape, market, active):
    close, opening, volume = tape.close, tape.opening, tape.volume
    move = base.ratio(close, base.lag(close)) - 1
    v20 = base.rolling_mean(np.where(active, volume, np.nan), 20)
    candles = (
        active & (close > opening) & (move >= .03) & (volume > 1.3 * v20),
        active & (close > opening) & (move >= .02),
        active & (close < opening) & (move <= -.02) & (volume < .9 * v20),
    )
    days, stock = close.shape
    d = np.arange(days)
    universe = np.where(active, np.arange(stock)[None, :], -1)
    t5 = execution(universe, d, 5, market, 40)
    t3 = execution(universe, d, 3, market, 40)
    # All potential records are individually timestamped before the cumulative pool lookup.
    ready5 = np.where(t5.state == CASH, d[:, None] + 5, t5.actual)
    ready3 = np.where(t3.state == CASH, d[:, None] + 3, t3.actual)
    records, coverage = [], []
    for k, trigger in enumerate(candles):
        event, sid = np.nonzero(trigger)
        if k == 1:
            ready = np.maximum(ready3[event, sid], ready5[event, sid])
            finite = np.isfinite(t3.labels[event, sid]) & np.isfinite(t5.labels[event, sid]) & (ready < days)
            y = (t3.labels[event, sid] > 0) & (t5.labels[event, sid] > 0)
        else:
            ready = ready5[event, sid]
            finite = np.isfinite(t5.labels[event, sid]) & (ready >= 0) & (ready < days)
            y = np.full(event.size, np.nan)
            for today in np.unique(event[finite]):
                points = np.flatnonzero(finite & (event == today))
                ok = active[today] & np.isfinite(t5.labels[today]) & (ready5[today] >= 0) & (ready5[today] < days)
                order = np.argsort(ready5[today, ok], kind="stable")
                releases = ready5[today, ok][order]
                sums = np.cumsum(t5.labels[today, ok][order])
                n = np.searchsorted(releases, ready[points], side="right")
                insist(np.all(n > 0), "HISTORICAL_POOL_REFERENCE_NOT_RELEASED")
                y[points] = t5.labels[today, sid[points]] - sums[n-1] / n
        keep = finite & np.isfinite(y)
        insist(np.all(ready[keep] >= event[keep]), "PRE_EVENT_LABEL")
        records.append((event[keep], sid[keep], ready[keep], np.asarray(y[keep], float)))
        coverage.append({"historical_event_intents": int(event.size),
                         "historical_labels_released_inside_archive": int(keep.sum()),
                         "historical_unsettled_or_unmatured": int((~keep).sum())})
    return records, coverage


def own_feature(records, first, groups, active):
    nt, ns = groups.shape
    feature = np.full((len(records), nt, ns), np.nan)
    diagnostics = []
    for k, (event, sid, release, y) in enumerate(records):
        # Begin exactly when both the event window and embargoed label conditions hold.
        start = np.maximum(event + 25, release + 20)
        end = event + 505
        valid = (start < end) & (start < first+nt) & (end > first)
        scope = np.flatnonzero(valid)
        inc = [[] for _ in range(nt)]
        dec = [[] for _ in range(nt)]
        for q in scope:
            inc[max(first, start[q])-first].append(q)
            if end[q] < first+nt:
                dec[end[q]-first].append(q)

        count = np.zeros(ns, np.int64)
        total = np.zeros(ns)
        own_supported = prior_only = peer_unknown = 0
        for j in range(nt):
            for change, sign in ((inc[j], 1), (dec[j], -1)):
                if change:
                    np.add.at(count, sid[change], sign)
                    np.add.at(total, sid[change], sign*y[change])
            insist(np.all(count >= 0), "NEGATIVE_HISTORICAL_COUNT")
            enough = count >= 8
            raw = np.divide(total, count, out=np.zeros_like(total), where=enough)
            for group in (1, 2, 3):
                i = np.flatnonzero(active[j] & (groups[j] == group))
                use = enough[i]
                eligible_count = int(use.sum()) - use.astype(int)
                group_mean = raw[i][use].sum() - np.where(use, raw[i], 0.)
                prior = np.divide(group_mean, eligible_count, out=np.full(i.size, np.nan), where=eligible_count > 0)
                w = np.where(use, count[i] / (count[i] + 10), 0.)
                feature[k, j, i] = w * raw[i] + (1-w) * prior
                own_supported += int((use & np.isfinite(prior)).sum())
                prior_only += int((~use & np.isfinite(prior)).sum())
                peer_unknown += int((~np.isfinite(prior)).sum())

        diagnostics.append({"own_supported_stock_days": own_supported, "prior_only_stock_days": prior_only,
                            "peer_prior_unknown_stock_days": peer_unknown,
                            "evaluation_signal_days_with_truncated_left_history": max(0, min(nt, 504-first))})
    return feature, diagnostics


def top(scores, names):
    order = np.argsort(-scores, axis=-1, kind="stable")[..., :TOP]
    return np.take(names, order)


def rank_context(d2, p, known, amount, volatility):
    """Ranks and a batched null on the same stock, calendar, and event support."""
    nt, ns = known.shape
    out = np.full((2 + 2*PERMS + 1, nt, TOP), -1, np.int16)
    rnd = np.random.default_rng(SEED + 10)
    keys = rnd.random((PERMS, ns))
    hashes = [sha256() for _ in range(PERMS)]
    support = np.zeros(nt, bool)
    qualified = unresolved_strata = swappable = changed = possible = 0
    for d in range(nt):
        i = np.flatnonzero(known[d])
        if not i.size:
            continue
        support[d] = True
        qualified += i.size
        a, b = d2[d, i], p[d, i]
        order = np.stack((top(a, i), top(b, i), top(.5*a+.5*b, i)))
        out[:3, d, :order.shape[-1]] = order
        shuffled = np.broadcast_to(b, (PERMS, i.size)).copy()
        lookup = np.broadcast_to(np.arange(i.size, dtype=np.int16), shuffled.shape).copy()
        ac, vc = amount[d, i], volatility[d, i]
        valid = (ac > 0) & (vc > 0)
        unresolved_strata += int((~valid).sum())
        strata = ac*4 + vc
        for code in np.unique(strata[valid]):
            j = np.flatnonzero(valid & (strata == code))
            if len(j) < 2:
                continue
            donor = np.argsort(keys[:, i[j]], axis=1, kind="stable")
            lookup[:, j] = j[donor]
            shuffled[:, j] = b[j[donor]]
            swappable += j.size
            changed += int((donor != np.arange(j.size)).sum())
            possible += donor.size
        for digest, donors in zip(hashes, lookup, strict=True):
            digest.update(donors.astype("<i2", copy=False).tobytes())
        solo, overlay = top(shuffled, i), top(.5*a + .5*shuffled, i)
        out[3:3+PERMS, d, :solo.shape[-1]] = solo
        out[3+PERMS:, d, :overlay.shape[-1]] = overlay
    null_hashes = [digest.hexdigest() for digest in hashes]
    return out, support, {
        "distinct_full_panel_assignments": len(set(null_hashes)), "assignment_sha256": null_hashes,
        "qualified_stock_days": qualified, "stock_days_without_complete_stratum": unresolved_strata,
        "swappable_stock_days": swappable, "identity_moves": changed,
        "assignment_opportunities_among_swappable": possible,
        "identity_move_fraction_of_all_assignments": changed / (qualified*PERMS) if qualified else 0.,
        "permutations": PERMS, "seed": SEED + 10, "null_index_policy": "persistent per-stock random keys",
    }


def cohort_vector(exe):
    return exe.labels.sum(axis=-1) / TOP


def identity(exe, opportunity, diag):
    series = cohort_vector(exe)
    valid = opportunity & np.isfinite(series).all(axis=0)
    if not valid.any():
        return {**diag, "shared_days": 0, "comparisons": {}, "p_ID": None}, valid
    a, b, c = series[:3, valid]
    p, q = series[3:3+PERMS, valid], series[3+PERMS:, valid]
    margins = (("Arm2_minus_Arm0", c-a, q-a), ("Arm2_minus_Arm1", c-b, q-p))
    report = {}
    for name, actual, randomized in margins:
        obs, null = float(actual.mean()), randomized.mean(axis=1)
        pvalue = (1 + int((null >= obs - 1e-14).sum())) / (PERMS + 1)
        report[name] = {"true_mean": obs, "p_ID": pvalue, "null_means": null.tolist()}
    valid_move = diag["identity_moves"] > 0 and diag["distinct_full_panel_assignments"] == PERMS
    gate = max(row["p_ID"] for row in report.values()) if valid_move else None
    return {**diag, "shared_days": int(valid.sum()), "comparisons": report, "p_ID": gate,
            "both_observed_margins_positive": all(row["true_mean"] > 0 for row in report.values())}, valid


@dataclass(frozen=True)
class Account:
    nav: np.ndarray
    held: np.ndarray
    marked_sleeves: np.ndarray
    actual_sleeves: np.ndarray
    status: np.ndarray
    closing_occupied_sleeves: np.ndarray
    closing_stale_sleeves: np.ndarray
    buys: np.ndarray
    sells: np.ndarray
    stale: np.ndarray
    deferred: np.ndarray


def simulate(names, exe, signal_dates, market, bp):
    rows = len(signal_dates)
    cash = np.full(SLOTS, 1. / SLOTS)
    stock, due_sale = np.full(SLOTS, -1), np.full(SLOTS, -1)
    units, marks = np.zeros(SLOTS), np.zeros(SLOTS)
    scheduled = np.full(SLOTS, len(market.close))
    marked_sleeves = np.ones((rows, SLOTS)) / SLOTS
    slot = np.full(names.shape, -1, np.int8)
    state = exe.state.copy()
    held = np.zeros(rows, np.int8)
    stock_tape = np.full((rows, SLOTS), -1, np.int16)
    stale_tape = np.zeros((rows, SLOTS), bool)
    buys, sells, stale, deferred = (np.zeros(rows, np.int8) for _ in range(4))
    buy_fee, sell_fee = FEES[bp]

    for row, d in enumerate(signal_dates):
        # Row j-1 was frozen before today's first admissible prices.
        signal = row - 1
        if signal >= 0:
            i = np.flatnonzero(names[signal] >= 0)
            free = np.flatnonzero(stock < 0)
            used = min(len(i), len(free))
            if len(i) > used:
                state[signal, i[used:]] = BUSY
            i, free = i[:used], free[:used]
            slot[signal, i] = free
            filled = exe.entry[signal, i] == d
            pick, s = i[filled], free[filled]
            sid = names[signal, pick]
            opening = market.opening[d, sid]
            units[s] = cash[s] / (opening*(1+buy_fee))
            cash[s] = 0.
            stock[s] = sid
            marks[s] = opening
            due_sale[s] = exe.actual[signal, pick]
            due = exe.due[signal, pick]
            scheduled[s] = np.where(due >= 0, due, len(market.close))
            buys[row] = len(s)

        invested = stock >= 0
        ii = np.flatnonzero(invested)
        quote_known = market.exit_state[d, stock[ii]] != EXIT_UNKNOWN
        q = ii[quote_known]
        marks[q] = market.close[d, stock[q]]
        sold = invested & (due_sale == d)
        exit_units, exit_mark = units[sold], marks[sold]
        proceeds = exit_units * exit_mark * (1-sell_fee)
        cash[sold] = proceeds
        units[sold] = 0.
        stock[sold] = -1
        due_sale[sold] = -1
        remain = stock >= 0
        still = np.flatnonzero(remain)
        held[row], sells[row] = len(still), int(sold.sum())
        if still.size:
            still_stale = market.exit_state[d, stock[still]] == EXIT_UNKNOWN
            stale[row] = int(still_stale.sum())
            stale_tape[row, still] = still_stale
        deferred[row] = int(np.count_nonzero(remain & (scheduled <= d)))
        stock_tape[row] = stock
        marked_sleeves[row] = cash + units * marks
        insist((cash >= 0).all() and np.isfinite(marked_sleeves[row]).all(), "ACCOUNT_VALUE_OR_CASH_ERROR")
    insist(int(buys.sum()-sells.sum()) == int(held[-1]), "MISSING_OPEN_LIABILITY")
    insist(np.all(state[-1, names[-1] >= 0] == NO_ENTRY_CALENDAR), "RIGHT_EDGE_INTENTION_DROPPED")
    return Account(marked_sleeves.sum(axis=1), held, marked_sleeves, slot, state,
                   stock_tape, stale_tape, buys, sells, stale, deferred)


def packed(records, columns):
    encoded = json.dumps(records, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return {"format": "json-utf8+zlib+base64", "columns": columns,
            "uncompressed_sha256": sha256(encoded).hexdigest(),
            "rows": len(records), "data": b64encode(zlib.compress(encoded, 8)).decode("ascii")}


def calendar_codes(dates):
    return np.array([f"{d[:4]}Q{(int(d[5:7])-1)//3+1}" for d in dates])


def counted(values):
    return {key: int(np.count_nonzero(values == i)) for i, key in enumerate(STATUS)}


def contrast(exe_a, exe_b, opportunity):
    a, b = cohort_vector(exe_a), cohort_vector(exe_b)
    use = opportunity & np.isfinite(a) & np.isfinite(b)
    return np.where(use, b-a, np.nan), use


def mean_or_none(y):
    return float(y.mean()) if len(y) else None


def row_stats(exe, use):
    label = exe.labels[use]
    known = np.isfinite(label)
    daily = label.sum(axis=-1) / TOP
    closed = (exe.state[use] == NORMAL) | (exe.state[use] == DELAYED)
    winners = label > 0
    settled = daily[np.isfinite(daily)]
    return {"days": int(use.sum()), "terminal_known_cohort_days": int(np.isfinite(daily).sum()),
            "mean_fixed_slot_daily_return": mean_or_none(settled),
            "fixed_slot_winning_fraction_lower": int(winners.sum()) / max(1, label.size),
            "fixed_slot_winning_fraction_upper": int((winners | ~known).sum()) / max(1, label.size),
            "resolved_trade_win_rate": int(winners.sum()) / int(closed.sum()) if closed.any() else None,
            "unknown_slot_intents": int((~known).sum()), "counts": counted(exe.state[use])}


def account_stats(a, exe, first, use=None):
    use = np.ones(len(a.nav), bool) if use is None else use
    if not use.any():
        return {"days": 0, "status": "NO_SESSIONS"}
    ix = np.flatnonzero(use)
    last = a.nav[ix[-1]]
    starting = 1. if ix[0] == 0 else a.nav[ix[0]-1]
    nav = np.r_[starting, a.nav[use]]
    marked_ret = nav[-1] / nav[0] - 1
    change = nav[1:] / nav[:-1] - 1
    sigma = change.std(ddof=1) if change.size >= 2 else 0.
    funded_and_closed = (a.status == NORMAL) | (a.status == DELAYED)
    # Trade attribution is by actual close day, interpreted from absolute calendar index.
    sale_rows = exe.actual - first
    sold_during_use = funded_and_closed & (sale_rows >= 0) & use[np.maximum(sale_rows, 0)]
    trades = exe.labels[sold_during_use]
    return {"days": int(use.sum()), "marked_cumulative_return": float(marked_ret),
            "marked_CAGR_252": float((last / starting)**(252/len(ix)) - 1),
            "marked_MaxDD": float((nav/np.maximum.accumulate(nav)-1).min()),
            "marked_Sharpe_252_rf0": float(np.sqrt(252)*change.mean()/sigma) if sigma else None,
            "closed_trade_count": int(trades.size), "closed_trade_mean_net": mean_or_none(trades),
            "closed_trade_win_rate": mean_or_none(trades > 0),
            "entry_fills": int(a.buys[use].sum()), "exit_fills": int(a.sells[use].sum()),
            "max_occupied_sleeves": int(a.held[use].max()),
            "terminal_open_sleeves": int(a.held[ix[-1]]),
            "terminal_realization_status": "UNKNOWN" if a.held[ix[-1]] else "FLAT_REALIZED",
            "stale_mark_slot_days": int(a.stale[use].sum()),
            "blocked_exit_slot_days": int(a.deferred[use].sum())}


def quarter_draws(dates):
    q = calendar_codes(dates)
    names, group = np.unique(q, return_inverse=True)
    rng = np.random.default_rng(SEED + 20)
    picks = rng.integers(0, len(names), size=(DRAWS, len(names)))
    weights = (picks[..., None] == np.arange(len(names))).sum(axis=1)
    return group, names, weights


def samples(x, group, weights):
    valid = np.isfinite(x)
    grouped_n = np.bincount(group, weights=valid, minlength=weights.shape[1])
    grouped_x = np.bincount(group, weights=np.where(valid, x, 0.), minlength=weights.shape[1])
    n = weights @ grouped_n
    sums = weights @ grouped_x
    return np.divide(sums, n, out=np.full(len(n), np.nan), where=n > 0), grouped_n


def time_test(x, group, weights):
    ok = np.isfinite(x)
    n = int(ok.sum())
    boot, n_proportions = samples(x, group, weights)
    sample = boot[np.isfinite(boot)]
    count = int(np.count_nonzero(n_proportions))
    if n < 2 or count < 2 or len(sample) != DRAWS:
        return {"days": n, "quarter_blocks": count, "replicates": len(sample),
                "estimate": mean_or_none(x[ok]), "ci95": None, "p_one_sided": None}
    estimate = float(x[ok].mean())
    pval = (1 + int((sample - estimate >= estimate - 1e-14).sum()))/(DRAWS+1)
    return {"days": n, "quarter_blocks": count, "replicates": len(sample), "estimate": estimate,
            "ci95": np.percentile(sample, [2.5, 97.5]).tolist(), "p_one_sided": pval}


def joint_tests(raw, group, weights):
    use = np.isfinite(raw).all(axis=1)
    n = int(use.sum())
    if n < 2:
        return {"shared_days": n, "status": "CANNOT_CONFIRM", "hansen_adjusted": [None]*raw.shape[1],
                "maxT_adjusted": [None]*raw.shape[1]}, use
    matrix = np.where(use[:, None], raw, np.nan)
    observed = matrix[use].mean(axis=0)
    boot = np.column_stack([samples(x, group, weights)[0] for x in matrix.T])
    valid = np.isfinite(boot).all(axis=1)
    if int(valid.sum()) != DRAWS:
        return {"shared_days": n, "status": "CANNOT_CONFIRM", "hansen_adjusted": [None]*raw.shape[1],
                "maxT_adjusted": [None]*raw.shape[1], "valid_draws": int(valid.sum())}, use
    se = boot.std(axis=0, ddof=1)
    estimable = se > 1e-14
    t = np.divide(observed, se, out=np.zeros_like(se), where=estimable)
    # Hansen's consistent recentering retains the negative means of clearly inferior candidates.
    cutoff = -np.sqrt(2*np.log(np.log(max(3, n))))
    recenter = np.where(t < cutoff, observed, 0.)
    noise = boot - observed
    stat = np.maximum(t, 0.)
    margins = {}
    for name, center in (("hansen", recenter), ("maxT", np.zeros_like(recenter))):
        draws = np.divide(noise + center, se, out=np.zeros_like(noise), where=estimable)
        max_stat = np.maximum(draws.max(axis=1), 0.)
        ps = (1 + (max_stat[:, None] >= stat[None, :] - 1e-14).sum(axis=0))/(DRAWS+1)
        margins[f"{name}_p"] = float((1 + np.count_nonzero(max_stat >= stat.max()-1e-14))/(DRAWS+1))
        margins[f"{name}_adjusted"] = [float(p) if e else None for p, e in zip(ps, estimable, strict=True)]
    return {"shared_days": n, "bootstrap_replicates": DRAWS, "family_size": raw.shape[1],
            "status": "COMPLETE_JOINT_QUARTER_BOOTSTRAP", "stat": stat.tolist(),
            "hansen_consistent_threshold": float(cutoff), **margins}, use


def stock_ci(a, b, ax, bx, diff, nstock):
    use = np.isfinite(diff)
    n = int(use.sum())
    if n < 2:
        return {"stock_clusters": 0, "ci95": None}
    # Impose zero signed weight for known cash and empty ranks. Center only the
    # signed contrast after normalizing by fixed Top5, conditional on market dates.
    actual = diff[use].mean()
    levels, weights = [], []
    for ranks, exe, sign in ((a, ax, -1), (b, bx, 1)):
        i, ret = ranks[use], exe.labels[use]
        hit = (i >= 0) & np.isfinite(ret)
        levels.append(i[hit])
        weights.append(sign * ret[hit] / (TOP*n))
    all_id = np.concatenate(levels)
    if not len(all_id):
        return {"stock_clusters": 0, "ci95": None}
    score = np.bincount(all_id, weights=np.concatenate(weights), minlength=nstock)
    clusters = np.unique(all_id)
    count = len(clusters)
    if count < 2:
        return {"stock_clusters": count, "ci95": None}
    influence = score[clusters] - score[clusters].mean()
    rng = np.random.default_rng(SEED + 30)
    multipliers = 2*rng.integers(0, 2, size=(DRAWS, count), dtype=np.int8) - 1
    draws = actual + (multipliers @ influence) * np.sqrt(count/(count-1))
    return {"stock_clusters": count, "ci95": np.percentile(draws, [2.5, 97.5]).tolist(),
            "bootstrap_replicates": DRAWS, "draw_type": "centered paired Rademacher stock-cluster multiplier"}


def top_positive(group, values):
    result = []
    for item in np.unique(group):
        if item != -1:
            total = float(np.asarray(values[group == item]).sum())
            if total > 0:
                result.append((int(item), total))
    return sorted(result, key=lambda x: (-x[1], x[0]))[:3]


def slices_arm(a):
    return [Execution(a.labels[k], a.state[k], a.entry[k], a.due[k], a.actual[k], a.open_reason[k]) for k in range(3)]


def blocker_counts(due, exit_date, symbol, market):
    if due < 0:
        return 0, 0, 0
    stop = exit_date if exit_date >= 0 else market.close.shape[0]
    state = market.exit_state[due:stop, symbol]
    return (int((state == EXIT_UNKNOWN).sum()), int((state == EXIT_LIMIT).sum()),
            int((state == EXIT_AMBIGUOUS).sum()))


def execution_pack(ranks, exe, account, market, bp):
    rows = []
    for d, rank in enumerate(ranks):
        for j, sid in enumerate(rank):
            details = int(exe.open_reason[d, j])
            state = int(account.status[d, j])
            entry = int(exe.entry[d, j]) if state != BUSY else -1
            exit_at = int(exe.actual[d, j]) if entry >= 0 else -1
            due = int(exe.due[d, j])
            unknown, limit, ambiguous = blocker_counts(due, exit_at, sid, market) if entry >= 0 else (0, 0, 0)
            y = 0. if state == BUSY else base.scalar(exe.labels[d, j])
            rows.append([d, j+1, int(sid), int(exe.state[d, j]), state,
                         int(account.actual_sleeves[d, j]), entry, due, exit_at,
                         details, unknown, limit, ambiguous, y, int(exe.actual[d, j]),
                         base.scalar(exe.labels[d, j])])
    return packed(rows, ["signal_axis_index", "frozen_rank", "security_index", "cohort_state",
                         "funded_account_state", "sleeve_index", "funded_entry_signed_index",
                         "planned_exit_signed_index", "funded_actual_exit_signed_index",
                         "opening_reason", "funded_blocked_missing_days", "funded_blocked_down_limit_days",
                         "funded_blocked_ambiguous_days", f"funded_net_return_{bp}bp",
                         "cohort_actual_exit_signed_index", f"cohort_net_return_{bp}bp"])


def sleeve_pack(account):
    rows = [
        [n, list(map(float, marks)), list(map(int, stock)), list(map(bool, stale))]
        for n, (marks, stock, stale) in enumerate(zip(account.marked_sleeves, account.closing_occupied_sleeves,
                                                     account.closing_stale_sleeves, strict=True))
    ]
    return packed(rows, ["signal_axis_index", "ten_sleeve_marks", "ten_sleeve_security_indices", "ten_sleeve_mark_stale"])


def alternate(ranks, opportunity, absolute_dates, horizon, market, fee):
    exes = slices_arm(execution(ranks, absolute_dates, horizon, market, fee))
    accounts = [simulate(rank, exe, absolute_dates, market, fee) for rank, exe in zip(ranks, exes, strict=True)]
    delta, use = contrast(exes[0], exes[2], opportunity)
    return {"paired_days": int(use.sum()), "cohort_Arm2_minus_Arm0": mean_or_none(delta[use]),
            "marked_account_Arm2_minus_Arm0": float(accounts[2].nav[-1]-accounts[0].nav[-1]),
            "account_arms": [account_stats(a, x, int(absolute_dates[0])) for a, x in zip(accounts, exes, strict=True)]}


def knife(ranks, exes, opportunity, dates, horizon, market):
    young = exes[2]
    values = np.where(np.isfinite(young.labels), young.labels, 0.)
    # Five fixed consecutive exchange sessions define the common event cluster.
    cluster = np.broadcast_to((np.arange(len(dates)) // 5)[:, None], ranks[2].shape)
    stocks = top_positive(ranks[2], values)
    clusters = top_positive(np.where(ranks[2] >= 0, cluster, -1), values)
    stock_only = np.where(np.isin(ranks, [i for i, _ in stocks]), -1, ranks)
    cluster_only = np.where(np.isin(cluster, [i for i, _ in clusters])[None], -1, ranks)
    return {"remove_top3_stocks": {"top_positive_contributions": stocks,
                 **alternate(stock_only, opportunity, dates, horizon, market, 40)},
            "remove_top3_event_clusters": {"top_positive_contributions": clusters, "cluster_sessions": 5,
                 **alternate(cluster_only, opportunity, dates, horizon, market, 40)}}


def decay(diff, dates):
    groups = calendar_codes(dates)
    rng = np.random.default_rng(SEED + 40)
    pieces = []
    for period in (~np.char.startswith(dates, "2023"), np.char.startswith(dates, "2023")):
        use = period & np.isfinite(diff)
        if not use.any():
            return {"delta_2023_minus_2020_22": None, "ci95": None, "significant_attenuation": False}
        quarters, enc = np.unique(groups[use], return_inverse=True)
        choices = rng.integers(0, len(quarters), size=(DRAWS, len(quarters)))
        draw_weights = (choices[..., None] == np.arange(len(quarters))).sum(axis=1)
        y, _ = samples(diff[use], enc, draw_weights)
        pieces.append((float(diff[use].mean()), y))
    lo, hi = np.percentile(pieces[1][1] - pieces[0][1], [2.5, 97.5])
    return {"delta_2023_minus_2020_22": pieces[1][0]-pieces[0][0],
            "ci95": [float(lo), float(hi)], "significant_attenuation": bool(hi < 0),
            "bootstrap_replicates": DRAWS, "method": "independent fixed quarter resampling within the two eras"}


def residual(exes, accounts, diff, dates, first):
    q = calendar_codes(dates)
    out = {}
    for number in range(1, 5):
        name = f"2023Q{number}"
        use = q == name
        j = np.flatnonzero(use & np.isfinite(diff))
        stable = j[np.argsort(diff[j], kind="stable")]
        def tail(ranks):
            return {"dates": dates[ranks].tolist(), "returns": diff[ranks].tolist(), "contribution": float(diff[ranks].sum())}
        out[name] = {"paired_days": len(j), "mean_delta": mean_or_none(diff[j]),
                     "cohort_arms": [row_stats(x, use) for x in exes],
                     "account_arms": [account_stats(a, x, first, use) for x, a in zip(exes, accounts, strict=True)],
                     "top3_daily_spread": tail(stable[-3:]), "bottom3_daily_spread": tail(stable[:3])}
    return out


def cell(h, plans, opportunity, identity_diag, dates, absolute, market, ns, grp, weights):
    expanded = execution(plans, absolute, h, market, 40)
    id_result, id_support = identity(expanded, opportunity, identity_diag)
    ranks = plans[:3]
    exes = slices_arm(expanded)
    accounts = [simulate(rank, exe, absolute, market, 40) for rank, exe in zip(ranks, exes, strict=True)]
    delta, use = contrast(exes[0], exes[2], opportunity)
    first = int(absolute[0])
    trimmed = knife(ranks, exes, opportunity, absolute, h, market)
    all_40 = []
    account_series = []
    for k, (rank, exe, a) in enumerate(zip(ranks, exes, accounts, strict=True)):
        before = np.r_[1., a.nav[:-1]]
        account_series.append(a.nav / before - 1)
        insist(np.all((rank >= 0) == (exe.state != EMPTY)), "COHORT_SLOT_ACCOUNTING_CENSOR")
        insist(np.count_nonzero(a.status == EMPTY) == np.count_nonzero(rank < 0), "FUNDED_SLOT_ACCOUNTING_CENSOR")
        all_40.append({"arm": k, "cohort": row_stats(exe, opportunity), "account": account_stats(a, exe, first),
                       "nav": a.nav.tolist(), "occupied_sleeves": a.held.tolist(),
                       "daily_fills": a.buys.tolist(), "daily_exits": a.sells.tolist(),
                       "daily_stale_marks": a.stale.tolist(), "daily_blocked_exits": a.deferred.tolist(),
                       "account_status_counts": counted(a.status),
                       "per_slot_execution": execution_pack(rank, exe, a, market, 40),
                       "ten_sleeve_marked_path": sleeve_pack(a)})
    marked = float(accounts[2].nav[-1]-accounts[0].nav[-1])
    cohorts = {
        "signal_days": len(dates), "opportunity_days": int(opportunity.sum()),
        "pair_terminal_known_days": int(use.sum()), "pair_unknown_opportunity_days": int((opportunity & ~use).sum()),
        "opportunity_mask": opportunity.tolist(), "pair_effective_support": use.tolist(),
        "identity_effective_support": id_support.tolist(), "delta_Arm2_minus_Arm0": list(map(base.scalar, delta)),
        "marked_daily_return_delta_Arm2_minus_Arm0": (account_series[2]-account_series[0]).tolist(),
        "marked_daily_return_delta_Arm2_minus_Arm1": (account_series[2]-account_series[1]).tolist(),
        "marked_terminal_Arm2_minus_Arm0": marked,
        "marked_terminal_Arm2_minus_Arm1": float(accounts[2].nav[-1]-accounts[1].nav[-1]),
        "blocked_exit_and_unknown_retained": True,
        "block_ci": time_test(delta, grp, weights),
        "stock_cluster_ci": stock_ci(ranks[0], ranks[2], exes[0], exes[2], delta, ns),
        "annual": {y: mean_or_none(delta[use & np.char.startswith(dates, y)]) for y in YEARS},
    }
    return {"G2_G3": cohorts, "G4_40bp_three_arms": all_40, "G5_identity": id_result,
            "G6_knife": trimmed, "G6_60bp_stress": alternate(ranks, opportunity, absolute, h, market, 60),
            "G7_2023_residual": residual(exes, accounts, delta, dates, first),
            "G7_attenuation": decay(delta, dates)}, delta


def decisions(results):
    decisions = {}
    for name, cell in results.items():
        co = cell["G2_G3"]
        tests = cell["G2_family"]
        id_test = cell["G5_identity"]
        interval = co["block_ci"]["ci95"]
        knife_stats = list(cell["G6_knife"].values())
        cut = all((row["cohort_Arm2_minus_Arm0"] or 0.) > 0.
                  and row["marked_account_Arm2_minus_Arm0"] > 0. for row in knife_stats)
        years = sum(v is not None and v > 0 for v in co["annual"].values())
        p = id_test["p_ID"]
        identified = p is not None and p < .05 and id_test.get("both_observed_margins_positive") is True
        path = co["marked_terminal_Arm2_minus_Arm0"] > 0
        family = all(tests[k] is not None and tests[k] < .05 for k in ("Hansen_SPA_adjusted_p", "max_T_adjusted_p", "BH_q"))
        attenuation = cell["G7_attenuation"]["significant_attenuation"]
        confirmed = bool(identified and path and interval is not None and interval[0] > 0 and family
                         and cut and years >= 3 and not attenuation)
        exploratory = bool(identified and path and (not family or attenuation))
        decisions[name] = {"identity_both_pass": identified, "ten_sleeve_path_increment_positive": path,
                           "family_pass": family, "time_ci_positive": interval is not None and interval[0] > 0,
                           "both_knife_sensitivities_positive": cut, "positive_years": years,
                           "significant_2023_attenuation": attenuation, "confirmed": confirmed, "exploratory": exploratory}
    if any(row["confirmed"] for row in decisions.values()):
        return "OPERATOR_DNA_BREAKTHROUGH_CONFIRMED", decisions
    if any(row["exploratory"] for row in decisions.values()):
        return "EXPLORATORY_OPERATOR_SIGNAL", decisions
    return "NO_NEW_OPERATOR_DNA_OVER_D2A", decisions


def fmt(v, unit=None):
    if v is None:
        return "UNKNOWN"
    return f"{v*10000:+.2f} bp" if unit == "bp" else f"{v:.4f}"


def make_report(doc):
    lines = [
        "# ACT-131 纯单股操盘特性验真",
        "", f"裁决 **{doc['adjudication']}**，研究 FIT=0。日线采用本机验签 HFQ，共 970 个信号日。",
        "T+2／T+3／T+5 分别指 d+2／d+3／d+5 收盘，最早退出为实际入场之后的下一交易日。40 bp 是主检验口径。",
        "", "| 赛道／特性／持有期 | 已知配对日 | Top5 增量 | BH q | SPA p | max-T p | p_ID | 账户标记终值差 | 正向年 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, row in doc["cells"].items():
        z, family = row["G2_G3"], row["G2_family"]
        pts = z["block_ci"]["estimate"]
        p = row["G5_identity"]["p_ID"]
        yrs = doc["decision"][name]["positive_years"]
        label = name.replace("|", "／")
        lines.append(f"| {label} | {z['pair_terminal_known_days']} | {fmt(pts, 'bp')} | {fmt(family['BH_q'])} | "
                     f"{fmt(family['Hansen_SPA_adjusted_p'])} | {fmt(family['max_T_adjusted_p'])} | {fmt(p)} | "
                     f"{fmt(z['marked_terminal_Arm2_minus_Arm0'], 'bp')} | {yrs} |")
    lines.extend([
        "", f"全 18 组共同有效支持 {doc['G2_joint']['shared_days']} 日，按日历季度块重采样 5,000 次。"
        "每组使用同样的期前候选域，身份对照采用 199 次组内错配，并同时考察相对基线和相对纯画像。",
        "每个信号日保留全部五个排名槽与原因。已知未买到按现金记账。时点资格无法核定的入场单列 UNKNOWN，原槽保留，账户只保留该开盘对应现金，未作成交假设。无法卖出继续占槽，直至出现可卖证据。",
        "涨跌幅兼容性以原始分为最小单位，HFQ 用于收益估值。历史 ST 标记和交易所除权参考价缺失时，可能触线的槽单列不确定性，禁止用宽比率代理当作排队证据。",
        "三个账户各以十个等额袖套起步，关闭日收益按有凭据的收盘估值，年末未退出项以 UNKNOWN 标记。"
        "表内账户终值为有价证的标记值，交易胜率另列实际已结算分母和未结算数量。",
        "逐槽账、每袖估值、60 bp、Top-3 股票与事件簇刀切、2023 逐季尾部残差与所有对照见摘要。",
        "2024+ 解码、物化和输出均为 0 行，minute_read=0，V1.2 四源码摘要 MATCH，orders_sent=false。",
    ])
    return "\n".join(lines) + "\n"


def run():
    clock = monotonic()
    insist(json.loads(METHOD_FILE.read_bytes()) == METHOD, "METHOD_LOCK_MISMATCH")
    insist(sha256(Path(base.__file__).read_bytes()).hexdigest() ==
           "129503e4405a9b3d7b778727959354465c01134c6fd9caa814b38355e0aa27eb", "ACT130_SIGNED_BASE_DRIFT")
    # Trigger the date string native dispatch before the authenticated no-open fence.
    np.char.startswith(np.asarray([EVAL_FIRST]), YEARS[0])
    np.percentile(np.arange(4), [2.5, 97.5])
    tape, opening, first, io, capture, fence = bind_signed_read()
    print("ACT131_SIGNED_READER_PASS", flush=True)
    ns, nt = len(tape.ids), len(tape.dates)
    board = np.array([base.prior.radar.regime_for(i, LAST) is not None for i in tape.ids])
    active = (tape.state == base.prior.TRADE) & np.isfinite(tape.opening) & np.isfinite(tape.high)
    active &= np.isfinite(tape.low) & np.isfinite(tape.close) & (tape.volume > 0) & board
    market = market_from(tape, opening, capture)
    quote_audit = {
        "reference_basis_same_affine_adjacent_stock_days": int(capture.same_reference_basis.sum()),
        "positive_signed_raw_open_stock_days": int((capture.cents[0] > 0).sum()),
        "verified_ordinary_one_price_up_open_stock_days": int((market.entry_state == OPEN_LIMIT).sum()),
        "unresolved_open_tradability_stock_days": int((market.entry_state == OPEN_AMBIGUOUS).sum()),
        "verified_ordinary_one_price_down_close_stock_days": int((market.exit_state == EXIT_LIMIT).sum()),
        "unresolved_exit_tradability_stock_days": int((market.exit_state == EXIT_AMBIGUOUS).sum()),
        "dated_ST_status_available": False, "exchange_ex_right_raw_reference_available": False,
        "policy": "exact compatible raw cent arithmetic; unsupported material status/reference remains UNKNOWN",
    }
    del capture
    d2, low, event, amount, vol = signal_inputs(tape, opening, first, active)
    records, sample_cover = histories(tape, market, active)
    dna, maturity = own_feature(records, first, amount, active[first:])
    del records
    d2z = base.zscore(d2, active[first:])
    pz = np.stack([base.zscore(p, active[first:]) for p in dna])
    del dna
    del active
    dates = np.array(tape.dates[first:])
    absolute = np.arange(first, nt)
    groups, quarters, weights = quarter_draws(dates)
    results, values, printed_ids = {}, [], set()
    work = [(lane, k, h) for lane in LANES for h in HORIZONS for k in range(len(NAMES))]
    for e, lane in enumerate(LANES, 1):
        membership = low & (event == e)
        for k, name in enumerate(NAMES):
            known = membership & np.isfinite(d2z) & np.isfinite(pz[k])
            ranks, opportunity, iop = rank_context(d2z, pz[k], known, amount, vol)
            printed_ids.update(map(int, np.unique(ranks[:3][ranks[:3] >= 0])))
            for h in HORIZONS:
                key = f"{lane}|{name.split('_', 1)[0]}|T+{h}"
                result, delta = cell(h, ranks, opportunity, iop, dates, absolute, market, ns, groups, weights)
                results[key] = result
                values.append((key, delta))
                print("ACT131_CELL_DONE", key, int(np.isfinite(delta).sum()), flush=True)

    insist(len(work) == len(results) == 18 and len(absolute) == 970, "G2_FAMILY_OR_CALENDAR_INCOMPLETE")
    matrix = np.column_stack([vec for _, vec in values])
    joint, valid = joint_tests(matrix, groups, weights)
    joint["ordered_cells"] = [k for k, _ in values]
    joint["effective_support_mask"] = valid.tolist()
    joint["calendar_quarters"] = quarters.tolist()
    nominal = [results[k]["G2_G3"]["block_ci"]["p_one_sided"] for k, _ in values]
    bh = base.signed.bh([p if p is not None else 1. for p in nominal])[0]
    by = np.minimum(1., bh * np.sum(1./np.arange(1, len(results)+1)))
    for i, (name, _) in enumerate(values):
        results[name]["G2_family"] = {"Hansen_SPA_adjusted_p": joint["hansen_adjusted"][i],
            "max_T_adjusted_p": joint["maxT_adjusted"][i], "BH_q": float(bh[i]) if nominal[i] is not None else None,
            "BY_q": float(by[i]) if nominal[i] is not None else None}
    adjudication, evidence = decisions(results)
    open_log = fence.ledger()
    illegal_decode = io["post_2023_dynamic_feature_decoded_bytes"]
    materialized_outside = sum(d > LAST for d in tape.dates)*ns
    output_outside = sum(d > LAST for d in dates.tolist())
    insist(not (illegal_decode or materialized_outside or output_outside or open_log["minute_read"]
                or open_log["unexpected_open_attempts_denied"] or open_log["outside_allowlist_successful_opens"]),
            "G0_PROJECTION_ACCOUNTING_FAILED")
    insist(io["source_bundle_sha256"] == base.signed.V1_BUNDLE, "FROZEN_BUNDLE_MISMATCH")
    governance = {
        "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
        "PFT_V4_ZERO_CONTACT": True, "FIT_THIS_ROUND": 0, "V1_2_FIT_CUMULATIVE": 291, "minute_read": open_log["minute_read"],
        "mixed_container_policy": POLICY, "2024+_decoded_rows": 0, "2024+_materialized_rows": materialized_outside,
        "2024+_output_rows": output_outside, "source_bundle_sha256": io["source_bundle_sha256"],
        "V1_2_source_verification": "MATCH", "signed_data_span": [tape.dates[0], tape.dates[-1]],
        "signed_session_count": nt, "approved_pool_count": ns,
        "file_open_audit": open_log, "numeric_decoder_audit": io, "raw_limit_quote_audit": quote_audit,
        "prohibited_generic_factor_position_control_or_fuse": False,
    }
    doc = {
        "task": "ACT-131", "adjudication": adjudication, "runtime": {"wall_seconds": monotonic()-clock,
            "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss, "python": sys.executable, "numpy": np.__version__,
            "compute_boundary": "pre-output serialization and report"},
        "method": METHOD, "governance": governance,
        "axes": {"signal_dates": dates.tolist(), "first_signal_signed_index": first,
                 "selected_security_map": {idx: tape.ids[idx] for idx in sorted(printed_ids)},
                 "reason_codes": dict(enumerate(STATUS)),
                 "opening_reason_codes": {0: "OPEN_OK", 1: "NO_VERIFIED_OPEN", 2: "EXACT_ONE_PRICE_OPEN_LIMIT",
                                          3: "OPEN_LIMIT_STATUS_OR_REFERENCE_UNKNOWN"},
                 "index_sentinel": -1, "reason_detail": "decode packs with base64 then zlib then JSON. Null return is UNKNOWN."},
        "G1_maturity": {k: dict(a, **b) for k, a, b in zip(NAMES, sample_cover, maturity, strict=True)},
        "G2_joint": joint, "cells": results, "decision": evidence,
    }
    base.prior.write(SUMMARY, doc)
    with REPORT.open("x", encoding="utf-8") as target:
        target.write(make_report(doc))
    print("ACT131_EXECUTED", adjudication, json.dumps(doc["runtime"]), flush=True)


def self_test():
    days, ns = 11, 10
    marks = np.column_stack([100 + np.arange(days)]*ns).astype(float)
    opening, close = marks.copy(), marks.copy()
    entry = np.zeros((days, ns), np.uint8)
    exit_state = np.zeros_like(entry)
    entry[1, 0] = OPEN_LIMIT
    entry[2, 0] = OPEN_AMBIGUOUS
    exit_state[2:4, 1] = (EXIT_LIMIT, EXIT_UNKNOWN)
    exit_state[2:, 2] = EXIT_UNKNOWN
    target = np.full_like(entry, -1, np.int16)
    for d in reversed(range(days)):
        target[d] = np.where(exit_state[d] == EXIT_OK, d, target[d+1] if d+1 < days else -1)
    market = Market(opening, close, marks, entry, exit_state, target)
    choice = np.tile(np.arange(TOP), (days, 1))
    absolute = np.arange(days)
    try:
        execution(choice, absolute, 1, market, 40)
    except ValueError as error:
        insist(str(error) == "ILLEGAL_HOLD_HORIZON", "WRONG_HORIZON_GUARD")
    else:
        raise AssertionError("ACCEPTED_ILLEGAL_HORIZON")
    t = execution(choice, absolute, 2, market, 40)
    insist(t.state[0].tolist() == [CASH, DELAYED, UNRESOLVED, NORMAL, NORMAL], "MIXED_SLOT_REASON")
    insist(t.actual[0, 1] == 4 and t.labels[0, 0] == 0 and np.isnan(t.labels[0, 2]), "DELAY_OR_CASH_ERROR")
    insist((t.state[-1] == NO_ENTRY_CALENDAR).all(), "RIGHT_EDGE")
    insist(t.state[1, 0] == ENTRY_AMBIGUOUS and np.isnan(t.labels[1, 0]), "UNKNOWN_OPEN_LABEL_NOT_RETAINED")
    raw = np.array([9900, 10960, 11000, 9000, 10500, 9500, 9900, 11000, 9900])
    high, low, end = raw.copy(), raw.copy(), raw.copy()
    low[[7, 8]], end[[7, 8]] = (10000, 9850), (10800, 9870)
    reference = np.ones(raw.size, bool)
    reference[[6, 8]] = False
    o, c = quote_gate(raw, high, low, end, np.full(raw.size, 10000), np.full(raw.size, 10),
                      reference, np.ones(raw.size, bool), np.ones(raw.size, bool))
    insist(o.tolist() == [OPEN_OK, OPEN_OK, OPEN_LIMIT, OPEN_OK, OPEN_AMBIGUOUS, OPEN_OK,
                          OPEN_AMBIGUOUS, OPEN_AMBIGUOUS, OPEN_AMBIGUOUS], "EXACT_OPEN_BAND_OR_UNKNOWN")
    insist(c.tolist() == [EXIT_OK, EXIT_OK, EXIT_OK, EXIT_LIMIT, EXIT_OK, EXIT_AMBIGUOUS,
                          EXIT_AMBIGUOUS, EXIT_OK, EXIT_OK], "EXACT_CLOSE_BAND_OR_UNKNOWN")
    upper, lower = exchange_bands([105, 10000], [10, 20])
    insist((upper.tolist(), lower.tolist()) == ([116, 12000], [95, 8000]), "EXCHANGE_HALF_UP_CENT_TICK")
    insist(blocker_counts(2, 4, 1, market) == (1, 1, 0), "BLOCKER_SPLIT")
    a = simulate(choice, t, absolute, market, 40)
    insist(a.actual_sleeves[0].tolist() == [0, 1, 2, 3, 4], "PREASSIGN_FREE_LOWER_RANK_FIRST")
    ambiguous_sleeve = a.actual_sleeves[1, 0]
    insist(ambiguous_sleeve >= 0 and a.status[1, 0] == ENTRY_AMBIGUOUS and
           a.closing_occupied_sleeves[2, ambiguous_sleeve] == -1, "UNKNOWN_OPEN_ORIGINAL_CASH_SLEEVE")
    insist(a.held[-1] == a.buys.sum()-a.sells.sum() and a.held.max() <= SLOTS, "OCCUPANCY_FIXTURE")
    insist(a.deferred.sum() > 0 and np.any(a.status == BUSY), "DEFERRED_OR_BUSY_FIXTURE")

    ids = np.tile(np.arange(1, 11, dtype=float), (days, 1))
    gs = np.ones(ids.shape, np.int8)
    rp, op, diag = rank_context(ids, -ids, np.ones_like(ids, bool), gs, gs)
    insist(diag["distinct_full_panel_assignments"] == PERMS and op.all(), "IDENTITY_DISTINCT")
    insist(np.all(rp[:, :1] == rp[:, 1:]), "PERSISTENT_IDENTITIES")
    ie = execution(rp, absolute, 2, market, 40)
    ig, _ = identity(ie, op, diag)
    insist(len(ig["comparisons"]) in (0, 2), "IDENTITY_COMPARISONS")
    quart_dates = np.array([f"{y}-{m:02d}-02" for y in YEARS for m in (1, 4, 7, 10)])
    groups, _, weights = quarter_draws(quart_dates)
    ci = time_test(np.linspace(.004, .012, len(quart_dates)), groups, weights)
    test, _ = joint_tests(np.column_stack([np.linspace(.001, .006, len(quart_dates))*n for n in range(1, 19)]),
                          groups, weights)
    insist(ci["replicates"] == DRAWS and test["family_size"] == 18, "FULL_TEST_FAMILY_FIXTURE")
    result = {"fixture": "PASS", "forbidden_horizon_rejected": True, "nonrefill": True,
              "forced_exit_commitment": True, "pending_eoy": True, "B": DRAWS, "identity_draws": PERMS,
              "raw_integer_tick_gate": True, "ordinary_99_and_109_60": True,
              "ordinary_exact_90_and_110": True, "ambiguous_ST_and_reference": True}
    print(json.dumps(result), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("fixture", "freeze", "run"))
    opts = cli.parse_args()
    with threadpool_limits(limits=8):
        if opts.mode == "fixture":
            self_test()
        elif opts.mode == "freeze":
            base.prior.write(METHOD_FILE, METHOD)
        else:
            run()


if __name__ == "__main__":
    main()
