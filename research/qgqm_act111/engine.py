"""Cutoff-safe ACT-111 profiles and opening-clock plans."""
from dataclasses import dataclass
from types import FunctionType

import numpy as np

from research.qgqm_act105 import local_daily
from research.qgqm_act105.engine import TRADE
from research.qgqm_act107a.engine import long_profile, risk_groups, terciles
from research.qgqm_act110b.engine import EVENTS, FIRST_EVAL, lag_mean, ratio

FEATURES = ("D2A_RAW", "D2A_ORTHO", "PRET_252", "OVERNIGHT_DNA")


def read_with_opening_view(dates, ids, labels, authority, config, roots, audit, progress):
    """Use the signed reader once, with an isolated open-only view of authenticated rows.

    The original reader's trusted candle requires intact OHLC and positive volume.
    Its opening column alone would inherit that end-of-day completeness test.
    Bind hooks in a private copy of its callable namespace. Archive/native merge,
    boundaries, trust checks, factor history and the original feature tape stay owned
    by the original reader. The extra in-memory O field only uses raw O and HFQ.
    """
    openings = np.full((len(dates), len(ids)), np.nan, order="F")
    pending, pending_col, cursor = None, None, 0

    def records(raw, keys, counts):
        nonlocal pending
        parsed = local_daily.raw_day_records(raw, keys, counts)
        if pending is None:
            # The reader merges verified native fallback into this exact object.
            pending = parsed
        return parsed

    def factors(symbol, histories, rehab_roots, counts):
        nonlocal pending, pending_col, cursor
        if cursor >= len(ids) or symbol != ids[cursor] or pending is None:
            raise ValueError("signed reader opening observer order changed")
        result = local_daily._rehab_state(symbol, histories, rehab_roots, counts)
        pending_col = (cursor, pending) if result[0] is not None and pending else None
        pending = None
        cursor += 1
        return result

    def affine(calendar, history):
        nonlocal pending_col
        transforms = local_daily.hfq_affine(calendar, history)
        if pending_col is None:
            raise ValueError("unexpected HFQ transform outside signed symbol")
        col, rows = pending_col
        indices = np.fromiter(rows, dtype=np.int32, count=len(rows))
        raw_open = np.fromiter((candle[0] for candle in rows.values()), dtype=float, count=len(rows))
        slope, offset = np.asarray(transforms)[indices].T
        opening = raw_open * slope / 100 + offset
        openings[indices, col] = np.where((raw_open > 0) & np.isfinite(opening) & (opening > 0), opening, np.nan)
        pending_col = None
        return transforms

    owner = local_daily.read_local_tape
    namespace = dict(owner.__globals__, raw_day_records=records, _rehab_state=factors, hfq_affine=affine)
    load = FunctionType(owner.__code__, namespace, owner.__name__, owner.__defaults__, owner.__closure__)
    tape = load(dates, ids, labels, authority, config, roots, audit, progress)
    regular = np.isfinite(tape.opening)
    if cursor != len(ids) or pending is not None or pending_col is not None or not np.array_equal(
            tape.opening[regular], openings[regular]):
        raise ValueError("open-only projection diverges on common trusted opens")
    audit["open_only_projection"] = {
        "same_as_trusted_candle_on_common_rows": int(regular.sum()),
        "open_available_without_trusted_full_candle": int((np.isfinite(openings) & ~regular).sum()),
        "source_fields": "authenticated raw positive O and signed HFQ affine only",
    }
    return tape, openings


def regimes_at(ids, date):
    main, growth, star = ids
    result = np.full(len(main), "", dtype="<U3")
    result[main] = "L10"
    result[growth] = "L20" if date >= "2020-08-24" else "L10"
    result[star] = "L20"
    return result


def regime_masks(ids):
    return tuple(np.fromiter((item.startswith(prefixes) for item in ids), dtype=bool, count=len(ids))
                 for prefixes in (("60", "00"), ("30",), ("688",)))


def plan_triggers(gap, surge, first):
    """One stock-wide cooldown across both labels and inclusive T+10 exits."""
    plans = {event: np.zeros_like(gap) for event in EVENTS}
    last = np.full(gap.shape[1], -11, dtype=np.int32)
    for d in range(first, len(gap)):
        free = d - last > 10
        a, b = gap[d] & free, surge[d] & free
        plans["E_GAP"][d], plans["E_SURGE"][d] = a, b
        last[a | b] = d
    return plans


def entry_masks(opening, previous_close, limits):
    known = np.isfinite(opening) & (opening > 0)
    comparable = np.isfinite(previous_close) & (previous_close > 0)
    # Multiplicative threshold gives a strict, explicit quote equality boundary.
    at_limit = known & comparable & np.isfinite(limits) & (opening >= previous_close * (1 + limits))
    filled = known & comparable & np.isfinite(limits) & ~at_limit
    return filled, ~known, at_limit


@dataclass
class Market:
    ids: np.ndarray
    regime_masks: tuple
    trusted: np.ndarray
    intra: np.ndarray
    overnight: np.ndarray
    amp: np.ndarray
    amount: np.ndarray
    opening: np.ndarray
    plans: dict
    filled: np.ndarray
    missing_open: np.ndarray
    at_limit: np.ndarray
    event_audit: dict


def prepare(tape, opening):
    trusted = (tape.state == TRADE) & np.isfinite(tape.close) & (tape.close > 0)
    prior = np.full_like(tape.close, np.nan)
    prior[1:] = np.where(trusted[:-1], tape.close[:-1], np.nan)
    usable = trusted & (tape.high > tape.low) & np.isfinite(tape.opening) & (tape.opening > 0)
    intra = np.where(usable, ratio(tape.close, tape.opening) - 1, np.nan)
    overnight = np.where(usable, ratio(tape.opening, prior) - 1, np.nan)
    amount = lag_mean(tape.amount, 20)
    amp = lag_mean(ratio(tape.high - tape.low, prior), 60)
    gap_known = np.isfinite(opening) & (opening > 0) & np.isfinite(prior)
    gap = gap_known & (opening >= 1.015 * prior)
    volume = np.where(trusted, tape.volume, np.nan)
    volume20 = lag_mean(volume, 20)
    close_known = (trusted & np.isfinite(tape.opening) & (tape.opening > 0)
                   & np.isfinite(prior) & np.isfinite(volume20) & np.isfinite(volume))
    trigger = close_known & (volume >= 1.5 * volume20) & (tape.close > tape.opening) & (tape.close >= 1.02 * prior)
    surge = np.zeros_like(trigger)
    surge[1:] = trigger[:-1]
    masks = regime_masks(tape.ids)
    cutoff_day = int(np.searchsorted(tape.dates, "2020-08-24"))
    main, growth, star = masks
    limits = np.full_like(opening, np.nan)
    limits[:, main] = .095
    limits[:, star] = .195
    limits[:cutoff_day, growth] = .095
    limits[cutoff_day:, growth] = .195
    filled, missing, limit = entry_masks(opening, prior, limits)
    first = tape.dates.index(FIRST_EVAL)
    gap[:first], surge[:first] = False, False
    plans = plan_triggers(gap, surge, first)
    audit = {key: {
        "raw_triggers": int(raw.sum()), "cooldown_removed": int(raw.sum() - plans[key].sum()),
        "planned": int(plans[key].sum()), "proxy_open_buyable": int((filled & plans[key]).sum()),
        "unfilled_missing_open": int((missing & plans[key]).sum()),
        "unfilled_open_limit_proxy": int((limit & plans[key]).sum()),
        "opening_rule_unknown": int((plans[key] & ~(filled | missing | limit)).sum()),
    } for key, raw in zip(EVENTS, (gap, surge), strict=True)}
    audit["E_GAP"]["trigger_input_unknown_stock_dates"] = int((~gap_known[first:]).sum())
    audit["E_SURGE"]["trigger_input_unknown_stock_dates"] = int((~close_known[first - 1:-1]).sum())
    audit["unique_planned_stock_dates"] = int((plans["E_GAP"] | plans["E_SURGE"]).sum())
    audit["dual_label_single_holding_window_stock_dates"] = int((plans["E_GAP"] & plans["E_SURGE"]).sum())
    return Market(np.asarray(tape.ids), masks, trusted, intra, overnight, amp, amount, opening,
                  plans, filled, missing, limit, audit)


def centered(values):
    """Leave-one-out center, with the same reference membership as the raw prior."""
    return values - (values.sum() - values) / (len(values) - 1)


def orthogonal(raw, pret):
    x = pret - pret.mean()
    y = raw - raw.mean()
    scale = np.linalg.norm(x)
    if scale:
        x /= scale
        result = y - x * (x @ y)
        # One residualized pass removes floating-point projection error.
        result -= x * (x @ result)
    else:
        result = y
    norm = np.linalg.norm(result)
    corr = float((x @ result) / norm) if scale and norm else 0.0
    return result, abs(corr), bool(scale)


@dataclass
class Profile:
    scores: np.ndarray
    baseline: np.ndarray
    groups: dict
    small: np.ndarray
    raw_qualified: int
    fallback: np.ndarray
    max_orthogonality: float
    ortho_groups: int
    ortho_covariate_constant: int


def profile(tape, mkt, d):
    raw, _, _ = long_profile(mkt.intra, d)
    night, _, _ = long_profile(mkt.overnight, d)
    pret = ratio(tape.close[d - 20], tape.close[d - 272]) - 1
    regime = regimes_at(mkt.regime_masks, tape.dates[d])
    amp, amount = mkt.amp[d], mkt.amount[d]
    qualified = np.isfinite(raw)
    _, fallback, groups, _ = risk_groups(mkt.ids, regime, amp, amount, qualified)
    baseline = np.full(len(raw), np.nan)
    score = np.full((len(FEATURES), len(raw)), np.nan)
    small = np.zeros(len(raw), dtype=bool)
    max_corr, constant, runs = 0., 0, 0
    for code in ("L10", "L20"):
        members = np.flatnonzero(qualified & (regime == code) & np.isfinite(amp) & np.isfinite(amount))
        a3, v3 = terciles(amp, members, mkt.ids), terciles(amount, members, mkt.ids)
        small[members] = (a3[members] == 3) & (v3[members] <= 2)
    for members in groups.values():
        baseline[members] = (raw[members].sum() - raw[members]) / (len(members) - 1)
        score[0, members] = raw[members] - baseline[members]
        p = members[np.isfinite(pret[members])]
        if len(p) >= 21:
            score[2, p] = centered(pret[p])
            score[1, p], corr, varying = orthogonal(score[0, p], score[2, p])
            max_corr = max(max_corr, corr)
            constant += not varying
            runs += 1
        o = members[np.isfinite(night[members])]
        if len(o) >= 21:
            score[3, o] = centered(night[o])
    if max_corr >= 1e-10:
        raise ValueError("D2A_ORTHO/PRET_252 orthogonality failure")
    return Profile(score, baseline, groups, small, int(qualified.sum()), fallback, max_corr, runs, constant)
