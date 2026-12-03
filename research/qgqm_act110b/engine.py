"""Frozen price-volume D2 profiles and retrospective open-event cohorts."""
from dataclasses import dataclass

import numpy as np

from research.qgqm_act105.engine import TRADE
from research.qgqm_act107a.engine import (
    DERANGEMENTS, long_profile, market_regimes, risk_groups, terciles,
)

TRAITS = ("D2A", "D2B")
EVENTS = ("E_GAP", "E_SURGE")
HORIZONS = (0, 5, 10)
FIRST_EVAL = "2020-01-02"
DIRECTION = {"D2A": 1, "D2B": -1}


def ratio(numerator, denominator):
    good = np.isfinite(numerator) & np.isfinite(denominator) & (denominator > 0)
    return np.divide(numerator, denominator, out=np.full_like(numerator, np.nan), where=good)


def lag_mean(values, width):
    valid = np.isfinite(values)
    zero = np.zeros_like(values[:1])
    cumulative = np.concatenate((zero, np.cumsum(np.where(valid, values, 0), axis=0)))
    count = np.concatenate((zero.astype(np.int32), np.cumsum(valid, axis=0, dtype=np.int32)))
    result = np.full_like(values, np.nan)
    result[width:] = np.divide(cumulative[width:-1] - cumulative[:-width-1], width)
    result[width:][count[width:-1] - count[:-width-1] != width] = np.nan
    return result


def first_within_five(flags):
    out = np.zeros_like(flags)
    last = np.full(flags.shape[1], -5, dtype=np.int32)
    for day, triggered in enumerate(flags):
        accepted = triggered & (day - last >= 5)
        out[day] = accepted
        last[accepted] = day
    return out


@dataclass
class Signals:
    values: dict
    gap_coverage: np.ndarray
    surge_coverage: np.ndarray
    triggers: dict
    buyable: np.ndarray
    traded: np.ndarray
    amp: np.ndarray
    amount: np.ndarray


def prepare(tape):
    prior = np.full_like(tape.close, np.nan)
    traded = (tape.state == TRADE) & np.isfinite(tape.close) & (tape.close > 0)
    prior[1:] = np.where(traded[:-1], tape.close[:-1], np.nan)
    open_known = traded & np.isfinite(tape.opening) & (tape.opening > 0)
    range_known = np.isfinite(tape.high) & np.isfinite(tape.low)
    buyable = open_known & range_known & (tape.high > tape.low)
    gap_coverage = open_known & np.isfinite(prior)
    gap = gap_coverage & (tape.opening >= 1.015 * prior)
    intra = ratio(tape.close, tape.opening) - 1
    intra[~buyable] = np.nan
    fade = np.where(buyable & gap, (tape.close < tape.opening).astype(float), np.nan)
    volume20 = lag_mean(np.where(traded, tape.volume, np.nan), 20)
    close_observable = open_known & np.isfinite(prior) & np.isfinite(volume20) & np.isfinite(tape.volume)
    surge_close = (close_observable & (tape.volume >= 1.5 * volume20)
                   & (tape.close > tape.opening) & (tape.close >= 1.02 * prior))
    surge = np.zeros_like(surge_close)
    surge[1:] = surge_close[:-1]
    surge_coverage = np.zeros_like(surge_close)
    surge_coverage[1:] = close_observable[:-1]
    first = tape.dates.index(FIRST_EVAL)
    # First eligible trigger is evaluated in the frozen evaluation window.
    gap[:first] = False
    surge[:first] = False
    amp = lag_mean(ratio(tape.high - tape.low, prior), 60)
    amount = lag_mean(tape.amount, 20)
    return Signals({"D2A": intra, "D2B": fade}, gap_coverage, surge_coverage,
                   {"E_GAP": first_within_five(gap), "E_SURGE": first_within_five(surge)},
                   buyable, traded, amp, amount)


def raw_profile(values, day, trait):
    if trait == "D2A":
        level, blocks, days = long_profile(values, day)
        return level, blocks / (blocks + 12), days
    window = values[day - 271:day - 19]
    observed = np.isfinite(window).sum(axis=0)
    rate = np.divide(np.nansum(window, axis=0), observed,
                     out=np.full(values.shape[1], np.nan), where=observed >= 15)
    return rate, observed / (observed + 20), observed


@dataclass
class Profiles:
    baseline: np.ndarray
    residual: np.ndarray
    prediction: np.ndarray
    groups: dict
    fallback: np.ndarray
    slice_small_elastic: np.ndarray
    support: np.ndarray
    raw_qualified: int


def profiles(tape, signals, day, trait):
    raw, weight, support = raw_profile(signals.values[trait], day, trait)
    regimes = market_regimes(tape.ids, tape.dates[day])
    amp, amount = signals.amp[day], signals.amount[day]
    qualified = np.isfinite(raw)
    _, fallback, groups, _ = risk_groups(tape.ids, regimes, amp, amount, qualified)
    baseline = np.full(len(raw), np.nan)
    for members in groups.values():
        baseline[members] = (raw[members].sum() - raw[members]) / (len(members) - 1)
    residual = weight * (raw - baseline)
    small = np.zeros(len(raw), dtype=bool)
    ids = np.asarray(tape.ids)
    for regime in ("L10", "L20"):
        members = np.flatnonzero(qualified & (regimes == regime) & np.isfinite(amp) & np.isfinite(amount))
        a3 = terciles(amp, members, ids)
        m3 = terciles(amount, members, ids)
        small[members] = (a3[members] == 3) & (m3[members] <= 2)
    return Profiles(baseline, residual, predict(baseline, residual, trait), groups, fallback,
                    small, support, int(qualified.sum()))


def predict(baseline, residual, trait):
    result = baseline + residual
    return np.clip(result, 0, 1) if trait == "D2B" else result


def deranged(size, rng):
    """Rejection sample uniform full permutations without fixed points in batches."""
    if size < 2:
        raise ValueError("derangement needs two members")
    identity = np.arange(size, dtype=np.int32)
    output = np.empty((DERANGEMENTS, size), dtype=np.int32)
    used = 0
    while used < DERANGEMENTS:
        candidates = np.broadcast_to(identity, (max(8, (DERANGEMENTS - used) * 3), size))
        draw = rng.permuted(candidates, axis=1)
        accepted = draw[np.all(draw != identity, axis=1)][:DERANGEMENTS - used]
        output[used:used + len(accepted)] = accepted
        used += len(accepted)
    return output


def ranks(values, columns):
    """Sort descending, resolving exact ties by frozen lexical code order."""
    return np.lexsort((np.broadcast_to(columns, values.shape), -values), axis=-1)


def buckets(order):
    # Largest residual buckets go first to the best score, for P and every X.
    return np.array_split(order, 5, axis=-1)
