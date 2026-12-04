"""ACT-130-R2, signed historical daily research with deterministic scores and no fitting."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic
import warnings

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.stats import rankdata
from threadpoolctl import threadpool_limits

from research.qgqm_act117 import replay as prior
from research.qgqm_act126 import qgqm_v2_p0_top5_screen as signed
from research.qgqm_act127 import qgqm_v2_act127_vwap_lmsw_screen as source


HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
CONTROL = ROOT / "controller"
ROSTER = ROOT / "temp_cache/approved_roster.json"
METHOD_RECEIPT = CONTROL / "writer_method.json"
IO_RECEIPT = CONTROL / "writer_act130_io.json"
SUMMARY = ROOT / "deliverables/ACT130_SUMMARY.json"
REPORT = ROOT / "deliverables/ACT130_REPORT.md"
FIRST, LAST, EVAL_FIRST = "2018-06-01", "2023-12-29", "2020-01-02"
HORIZONS = (1, 2, 3, 5)
TOP = (5, 10)
YEARS = ("2020", "2021", "2022", "2023")
FEES = {40: (.001, .003), 20: (.0005, .0015)}
NAMES = ("K1_OICS_20", "K2_VES_20", "K3_PIT_CGO_60", "K4_FLUB_OA",
         "K5_DLSR_SPRING", "K6_PATH_NORM_10")
LANES = ("E_SURGE_LOW_AMOUNT", "E_PULLBACK_LOW_AMOUNT", "ALL_POOL")
TRIGGERS = ("TRIG_FLUB_OA", "TRIG_DLSR_SPRING", "TRIG_VES_BREAK")
DRAWS, SEED, EPS = 1999, 130_20261204, 1e-6
METHOD = {
    "signal_calendar": [EVAL_FIRST, LAST],
    "allowed_calendar": [FIRST, LAST],
    "horizons": list(HORIZONS),
    "top_sizes": list(TOP),
    "fees": {str(k): list(v) for k, v in FEES.items()},
    "features": list(NAMES),
    "input": "ACT128-authenticated ACT127/126 historical reader, exact approved roster and signed local factors; R2 permits physical mixed ZIP bytes; all decoded/derived/output market rows must be in-domain",
    "clock": "d close known, d+1 open, d+h close; h=1 is the entry session close; signal-date year; never read later data to complete a label",
    "d2a": "frozen ACT117 core_profile(d) and daily_scores, 12x21 [d-271,d-20] for the raw personality and prior endpoint d-272 for PRET; peer axes at d close, event and LOW_AMOUNT from the frozen next-session plan, using its known board calendar",
    "cs_z": "cross-sectional on d-close eligible traded mapped A-share stocks; raw median ±3*MAD clipping, then population z; zero clipped scale maps to zero; lexical security ID ties",
    "rolling": "exchange sessions, require full window, no fill; Wilder true range ingredients with simple rolling means, return population SD, K4 prior 3-session maximum ties earliest",
    "k3_vwap": "raw TDX CNY amount/shares, transformed by exactly the source session HFQ affine before smoothing, only missing/nonpositive amount uses HFQ typical price; rolling 60-session RP with oldest VWAP seed and each subsequent lambda computed from then-current trailing 60 volume",
    "ranking": "freeze up-to-N slots at d close, no replacement, lexical ID ties; historical V1.2 open and fixed-close quote eligibility applied to the labels after rank; missing/out-of-domain/unfillable slots stay unobserved and tallied",
    "pair_a": "each K Arm2 vs restricted Arm0 uses identical signal-day/stock eligibility and same eligible-pool daily excess benchmark; inference uses both arms observed on the same date; arm0 full-lane appears separately",
    "pair_b": "two rank plans use identical date/return clocks and common LOW_AMOUNT daily benchmark; compare both observed on same day; report raw daily trigger counts independent of future availability",
    "metrics": "net = (C/O)*(1-sell_fee)/(1+buy_fee)-1; equal-day return/excess, daily and pooled-slot wins; quintiles frozen before labels, average-tie Spearman on observed outcomes; paired annual figures",
    "time_ci": "nonoverlapping three-calendar-month block resampling with 1999 draws, both paired arms fixed before resampling; percentile 95% CI and one-sided centered difference p with +1 correction",
    "stock_ci": "stock-cluster sandwich, paired-sample centered arm influences with equal-day weights; normal 95% CI with G/(G-1) finite-cluster correction, conditional on dates",
    "multiplicity": "six-mechanism BH/BY per lane x horizon x TopN x fee, absent marginal p retained at one internally; Hansen SPA consistent per same family and intersection of all six matched dates, reuse fixed 20-exchange-session HAC and block bootstrap",
    "confirm_test_a": "40bp E_SURGE/LOW_AMOUNT or E_PULLBACK/LOW_AMOUNT candidate lower time CI >0, six-term BH q<.05, Hansen SPA adjusted candidate p<.05, at least 3/4 annual paired return means >0",
    "confirm_test_b": "40bp one trigger at same TopN across all four horizons, >=200 matched days per horizon, net excess and hit-rate lower time CI >0, at least 3 simultaneous positive annual return and hit-rate differences",
    "arm3": "descriptive same-sample term selection only, set of passing terms per lane/horizon/TopN/fee is raw one-sided block p<.05; rerank using z(D2A)+mean(z(terms)) on stockwise complete support",
    "rng_seed": SEED,
    "bootstrap_draws": DRAWS,
    "research_only": True,
    "fit_count": 0,
}


def finite_mean(values, axis=None):
    mask = np.isfinite(values)
    total = np.where(mask, values, 0.).sum(axis=axis)
    count = mask.sum(axis=axis)
    return ratio(total, count)


def ratio(numerator, denominator):
    a, b = np.broadcast_arrays(numerator, denominator)
    valid = np.isfinite(a) & np.isfinite(b) & (b != 0)
    return np.divide(a, b, out=np.full(a.shape, np.nan), where=valid)


def lag(values, periods=1):
    out = np.full_like(values, np.nan, dtype=float)
    if periods < len(values):
        out[periods:] = values[:len(values) - periods]
    return out


def rolling_mean(values, width):
    valid = np.isfinite(values)
    accum = np.vstack((np.zeros(values.shape[1]), np.cumsum(np.where(valid, values, 0.), axis=0)))
    count = np.vstack((np.zeros(values.shape[1], dtype=np.int32), np.cumsum(valid, axis=0, dtype=np.int32)))
    out = np.full_like(values, np.nan)
    if len(values) >= width:
        total = accum[width:] - accum[:-width]
        known = count[width:] - count[:-width] == width
        out[width - 1:] = np.where(known, total / width, np.nan)
    return out


def zscore(values, active):
    visible = np.where(active, values, np.nan)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="All-NaN slice encountered")
        middle = np.nanmedian(visible, axis=1, keepdims=True)
        mad = np.nanmedian(np.abs(visible - middle), axis=1, keepdims=True)
    clipped = np.clip(visible, middle - 3. * mad, middle + 3. * mad)
    center = finite_mean(clipped, axis=1)[:, None]
    resid = clipped - center
    scale = np.sqrt(finite_mean(np.square(resid), axis=1))[:, None]
    scaled = ratio(resid, scale)
    return np.where(np.isfinite(clipped) & (scale == 0), 0., scaled)


def price_anchor(vwap, volume):
    lam = np.clip(.03 * ratio(volume, rolling_mean(volume, 60) + EPS), .005, .25)
    out = np.full_like(vwap, np.nan)
    if len(vwap) >= 60:
        rows = len(vwap) - 59
        level = vwap[:rows].copy()
        for offset in range(1, 60):
            weight = lam[offset:offset + rows]
            level = (1 - weight) * level + weight * vwap[offset:offset + rows]
        out[59:] = level
    return out


def features(opening, high, low, close, volume, vwap, active):
    previous = lag(close)
    ret = ratio(close, previous) - 1
    tr = np.maximum.reduce((high - low, np.abs(high - previous), np.abs(low - previous)))
    atr20 = rolling_mean(tr, 20)
    vol20 = rolling_mean(volume, 20)
    clv = ratio(2 * close - high - low, high - low + EPS)
    body = ratio(close - opening, high - low + EPS)
    with np.errstate(divide="ignore", invalid="ignore"):
        k1 = 20 * rolling_mean(np.log(ratio(opening, previous)) - np.log(ratio(close, opening)), 20)
        log_atr = np.log(ratio(rolling_mean(tr, 5), atr20 + EPS))
        log_vol = np.log(ratio(rolling_mean(volume, 5), vol20 + EPS))
    log_atr[~np.isfinite(log_atr)] = np.nan
    log_vol[~np.isfinite(log_vol)] = np.nan
    k2 = -.5 * zscore(log_atr, active) - .5 * zscore(log_vol, active)
    k3 = ratio(close - price_anchor(vwap, volume), close + EPS)

    prior_returns = np.stack((lag(ret, 3), lag(ret, 2), lag(ret)))
    where_max = np.argmax(np.where(np.isfinite(prior_returns), prior_returns, -np.inf), axis=0)
    fully_seen = np.isfinite(prior_returns).all(axis=0)

    def max_day(values):
        source_days = np.stack((lag(values, 3), lag(values, 2), lag(values)))
        picked = np.take_along_axis(source_days, where_max[None], axis=0)[0]
        return np.where(fully_seen, picked, np.nan)

    max_ret = max_day(ret)
    old_low, old_high, old_volume = max_day(low), max_day(high), max_day(volume)
    retain = ratio(close - old_low, old_high - old_low + EPS)
    with np.errstate(divide="ignore", invalid="ignore"):
        calm = -np.log(ratio(volume, old_volume + EPS))
    calm[~np.isfinite(calm)] = np.nan
    k4 = zscore(retain, active) + .5 * zscore(calm, active)
    flub = active & (max_ret >= .05) & (retain >= .7) & (volume <= old_volume)

    pivot = np.full_like(low, np.nan)
    if len(low) > 20:
        pivot[20:] = np.min(sliding_window_view(low[:-1], 20, axis=0), axis=-1)
    k5 = zscore(clv, active) - .5 * zscore(ratio(low - pivot, atr20 + EPS), active)
    spring = active & (low <= 1.01 * pivot) & (close >= pivot) & (clv >= .30)
    variance = rolling_mean(np.square(ret), 20) - np.square(rolling_mean(ret, 20))
    norm10 = ratio(10 * rolling_mean(ret, 10), np.sqrt(10 * np.maximum(variance, 0)) + EPS)
    k6 = (zscore(rolling_mean(clv, 5), active) + zscore(rolling_mean(body, 5), active)
          - .5 * zscore(np.abs(norm10), active))

    ves = np.zeros_like(active)
    for day, (eligible, score) in enumerate(zip(active, k2, strict=True)):
        stocks = np.flatnonzero(eligible & np.isfinite(score))
        ordered = stocks[np.argsort(-score[stocks], kind="stable")]
        ves[day, ordered[:(len(ordered) + 4) // 5]] = True
    ves &= (close > opening) & (volume > 1.2 * vol20)
    return np.where(active[None], np.stack((k1, k2, k3, k4, k5, k6)), np.nan), (flub, spring, ves)


class VwapCapture(signed.RawObserver):
    """Project only admitted raw A/V records through the identical session HFQ transform."""

    def __init__(self, dates, ids):
        super().__init__(dates, ids)
        self.vwap = np.full((len(dates), len(ids)), np.nan)
        self.projection = None
        self.projected = 0

    @contextmanager
    def bound(self):
        local = prior.local_daily
        original_factors, original_affine = local._rehab_state, local.hfq_affine

        def factors(code, sources, roots, ledger):
            result = original_factors(code, sources, roots, ledger)
            if self.projection is not None:
                raise ValueError("UNCONSUMED_HFQ_VWAP_PROJECTION")
            if self.pending and result[0] is not None:
                positions = np.fromiter(self.pending, dtype=int, count=len(self.pending))
                if np.any((positions < 0) | (positions >= len(self.vwap))):
                    raise ValueError("VWAP_POSITION_OUTSIDE_SIGNED_AXIS")
                _, _, _, _, amount, volume = np.asarray(tuple(self.pending.values()), dtype=float).T
                self.projection = positions, self.col, np.where(amount > 0, ratio(amount, volume), np.nan)
            return result

        def affine(calendar, factor_history):
            transforms = original_affine(calendar, factor_history)
            if self.projection is not None:
                positions, symbol, raw_vwap = self.projection
                self.projection = None
                slope, offset = np.asarray(transforms)[positions].T
                adjusted = raw_vwap * slope + offset
                valid = np.isfinite(adjusted) & (adjusted > 0)
                self.vwap[positions[valid], symbol] = adjusted[valid]
                self.projected += int(valid.sum())
            return transforms

        local._rehab_state, local.hfq_affine = factors, affine
        try:
            with super().bound():
                yield
        finally:
            local._rehab_state, local.hfq_affine = original_factors, original_affine


def signed_read():
    original_capture = source.RawCapture
    original_fence = prior.audited_io.OpenFence
    fences = []

    class EvidenceFence(original_fence):
        def __init__(self, reads, outputs):
            super().__init__(reads, (*outputs, SUMMARY, REPORT))
            fences.append(self)

    source.RawCapture, prior.audited_io.OpenFence = VwapCapture, EvidenceFence
    prior.POOL = ROSTER
    signed.PRE_PATH = METHOD_RECEIPT
    signed.IO_PATH = IO_RECEIPT
    signed.EVIDENCE_PATH = CONTROL / "writer_act130_evidence.json"
    signed.FEATURE_PATH = CONTROL / "writer_act130_feature_checkpoint.json"
    try:
        tape, opening, _, first, _, io, capture = source.authenticated_read()
    finally:
        source.RawCapture, prior.audited_io.OpenFence = original_capture, original_fence
    fence, = fences
    if (len(tape.ids), len(tape.dates)) != (3875, 1358) or not (
            tape.dates[0] == FIRST and tape.dates[-1] == LAST and tape.dates[first] == EVAL_FIRST):
        raise ValueError("SIGNED_HFQ_CALENDAR_OR_ROSTER_DRIFT")
    if capture.projection is not None or capture.projected <= 0 or capture.vwap.shape != tape.close.shape:
        raise ValueError("SIGNED_VWAP_PROJECTION_RECONCILIATION_FAILED")
    if not io["strict_2024_plus_zero_decode_pass"] or io["source_bundle_sha256"] != signed.V1_BUNDLE:
        raise ValueError("STRICT_SIGNED_GOVERNANCE_FAILED")
    return tape, opening, first, io, capture, fence


def signal_panels(tape, opening, first):
    radar = prior.radar
    histories = prior.build_histories(tape, opening, first)
    shape = tape.close.shape
    d2 = np.full(shape, np.nan)
    low = np.zeros(shape, dtype=bool)
    event = np.zeros(shape, dtype=np.uint8)
    ids = tape.ids
    for d in range(first, len(tape.dates) - 1):
        planned = d + 1
        regimes = tuple(radar.regime_for(code, tape.dates[planned]) for code in ids)
        amounts, amps = zip(*(history.group_inputs(planned) for history in histories), strict=True)
        tiers = radar.amount_tiers(regimes, amounts, ids)
        low[d, [i for i, tier in tiers.items() if tier == 1]] = True
        event[d] = [1 if h.events[d] == radar.SURGE else 2 if h.events[d] == radar.PULLBACK else 0
                    for h in histories]
        profiles = tuple(radar.core_profile(d, history.intraday, history.close) for history in histories)
        scores, _ = radar.daily_scores(regimes, amps, amounts, profiles, ids)
        if scores:
            indices, values = zip(*scores.items(), strict=True)
            d2[d, list(indices)] = values
        if (d - first + 1) % 250 == 0:
            print(f"ACT130_SIGNAL_SESSIONS={d - first + 1}", flush=True)
    return d2, low, event


@dataclass(frozen=True)
class Outcome:
    gross_ratio: np.ndarray
    failures: dict


def outcomes(tape, opening, first):
    rows = np.arange(first, len(tape.dates))
    result = {}
    for horizon in HORIZONS:
        signal = rows[rows + horizon < len(tape.dates)]
        entry, due = signal + 1, signal + horizon
        limits = np.asarray([[{"L10": .095, "L20": .195}.get(prior.radar.regime_for(code, tape.dates[i]), np.nan)
                              for code in tape.ids] for i in entry])
        trusted = tape.state == prior.TRADE
        known_open = np.isfinite(opening[entry]) & (opening[entry] > 0) & trusted[signal] & np.isfinite(limits)
        no_fill = known_open & (opening[entry] >= tape.close[signal] * (1 + limits))
        entry_ok = known_open & ~no_fill
        prev = tape.close[signal].copy()
        for step in range(1, horizon):
            quote = tape.close[signal + step]
            prev = np.where(trusted[signal + step], quote, prev)
        flat = tape.high[due] == tape.low[due]
        exit_limit = trusted[due] & flat & (tape.close[due] < prev)
        executed = entry_ok & trusted[due] & ~exit_limit
        gross = np.full((len(rows), len(tape.ids)), np.nan)
        gross[:len(signal)] = np.where(executed, ratio(tape.close[due], opening[entry]), np.nan)
        result[horizon] = Outcome(gross, {
            "calendar_matured_signal_sessions": len(signal),
            "right_edge_unmatured_sessions": len(rows) - len(signal),
            "date_last_calendar_matured_signal": tape.dates[signal[-1]] if len(signal) else None,
            "entry_open_or_regime_unknown_stock_days": int((~known_open).sum()),
            "entry_up_limit_proxy_stock_days": int(no_fill.sum()),
            "missing_due_close_after_entry_stock_days": int((entry_ok & ~trusted[due]).sum()),
            "one_price_down_due_after_entry_stock_days": int((entry_ok & exit_limit).sum()),
            "observed_return_stock_days": int(executed.sum()),
        })
    return result


@dataclass(frozen=True)
class Ranking:
    names: np.ndarray
    support: tuple


def ranking(score, eligible):
    slots = np.full((len(score), max(TOP)), -1, dtype=np.int32)
    support = []
    for d, (s, valid) in enumerate(zip(score, eligible, strict=True)):
        pool = np.flatnonzero(valid & np.isfinite(s))
        ordered = pool[np.argsort(-s[pool], kind="stable")]
        n = min(len(ordered), slots.shape[1])
        slots[d, :n] = ordered[:n]
        support.append(ordered)
    return Ranking(slots, tuple(support))


def net(returns, fee):
    buy, sell = FEES[fee]
    return returns * (1 - sell) / (1 + buy) - 1


def observed_top(plan, gross):
    candidate = np.take_along_axis(gross, np.maximum(plan.names, 0), axis=1)
    return np.where(plan.names >= 0, candidate, np.nan)


def pool_means(gross, masks):
    return finite_mean(np.where(masks, gross, np.nan), axis=1)


def scalar(value):
    return float(value) if np.isfinite(value) else None


def record_stats(top_gross, benchmark_gross, names, n, fee, dates):
    slates = net(top_gross[:, :n], fee)
    top = finite_mean(slates, axis=1)
    benchmark = net(benchmark_gross, fee)
    win = np.where(np.isfinite(slates), slates > 0, np.nan)
    ret = top - benchmark
    daily_win = finite_mean(win, axis=1)
    known = np.isfinite(ret)

    def subset(use):
        obs = known & use
        return {
            "scored_days": int(obs.sum()),
            "net_excess": scalar(finite_mean(ret[obs])),
            "net_return": scalar(finite_mean(top[obs])),
            "common_pool_net_return": scalar(finite_mean(benchmark[obs])),
            "pooled_win_rate": scalar(finite_mean(win[obs])),
            "daily_win_rate": scalar(finite_mean(daily_win[obs])),
            "observed_slots": int(np.isfinite(slates[obs]).sum()),
        }

    result = subset(np.ones(len(dates), dtype=bool))
    result["annual"] = {year: subset(np.char.startswith(dates, year)) for year in YEARS}
    picks = names[:, :n] >= 0
    result["signal_days_with_ranked_slots"] = int(picks.any(axis=1).sum())
    result["pre_ranked_slots"] = int(picks.sum())
    result["short_slates_before_any_execution"] = int(((picks.sum(axis=1) < n) & picks.any(axis=1)).sum())
    result["unobserved_pre_ranked_slots"] = int((picks & ~np.isfinite(slates)).sum())
    return result, ret, daily_win, slates


def rank_diagnostics(plan, score, gross):
    ic = np.full(len(gross), np.nan)
    quintiles = np.full((len(gross), 5), np.nan)
    for d, pool in enumerate(plan.support):
        values = gross[d, pool]
        final = np.isfinite(values)
        if final.sum() >= 5:
            a, b = rankdata(score[d, pool[final]]), rankdata(values[final])
            a -= a.mean()
            b -= b.mean()
            ic[d] = ratio(a @ b, np.linalg.norm(a) * np.linalg.norm(b))
        if len(pool) >= 5:
            for j, block in enumerate(np.array_split(values[::-1], 5)):
                quintiles[d, j] = finite_mean(block)
    return ic, quintiles


def report_rank_diagnostics(ic, gross_quintiles, fee):
    groups = net(gross_quintiles, fee)
    means = [scalar(v) for v in finite_mean(groups, axis=0)]
    finite = [v is not None for v in means]
    return {
        "spearman_ic": scalar(finite_mean(ic)),
        "ic_days": int(np.isfinite(ic).sum()),
        "quintile_net_returns_q1_to_q5": means,
        "quintile_observed_days_q1_to_q5": np.isfinite(groups).sum(axis=0).tolist(),
        "q5_minus_q1": scalar(finite_mean(groups[:, 4] - groups[:, 0])),
        "q4_minus_q5": scalar(finite_mean(groups[:, 3] - groups[:, 4])),
        "q4_above_q5": bool(finite_mean(groups[:, 3] - groups[:, 4]) > 0) if finite[3] and finite[4] else None,
        "five_quintile_monotone_nondecreasing": (
            bool(all(a <= b for a, b in zip(means[:-1], means[1:], strict=True))) if all(finite) else None),
    }


def time_bootstrap(series, dates):
    finite = np.isfinite(series)
    if not finite.any():
        return {"days": 0, "calendar_quarter_blocks": 0, "estimate": None, "ci95": None, "p_one_sided": None}
    use_dates, values = dates[finite], series[finite]
    quarters = np.array([int(d[:4]) * 4 + (int(d[5:7]) - 1) // 3 for d in use_dates])
    unique, groups = np.unique(quarters, return_inverse=True)
    totals = np.bincount(groups, weights=values)
    counts = np.bincount(groups)
    observed = float(values.mean())
    record = {"days": len(values), "calendar_quarter_blocks": len(unique), "estimate": observed,
              "ci95": None, "p_one_sided": None, "calendar_quarter_observations": counts.tolist()}
    if len(unique) < 4:
        return record
    generator = np.random.default_rng(SEED)
    draws = generator.integers(len(unique), size=(DRAWS, len(unique)))
    samples = totals[draws].sum(axis=1) / counts[draws].sum(axis=1)
    record["ci95"] = np.quantile(samples, [.025, .975]).tolist()
    record["p_one_sided"] = float((1 + np.count_nonzero(samples - observed >= observed - 1e-14)) / (DRAWS + 1))
    return record


def stock_cluster(first_names, first_values, second_names, second_values, pair, delta, n_symbols):
    n_days = int(pair.sum())
    if not n_days:
        return {"clusters": 0, "ci95": None}
    carrier = np.zeros(n_symbols)
    stocked = np.zeros(n_symbols, dtype=bool)
    for ids, values, sign in ((first_names, first_values, 1.), (second_names, second_values, -1.)):
        ids, values = ids[pair], values[pair]
        valid = np.isfinite(values)
        weights = sign / (n_days * valid.sum(axis=1))
        residual = values - finite_mean(finite_mean(values, axis=1))
        contributions = residual * weights[:, None]
        np.add.at(carrier, ids[valid], contributions[valid])
        stocked[ids[valid]] = True
    clusters = int(stocked.sum())
    se = np.sqrt((carrier @ carrier) * clusters / (clusters - 1)) if clusters > 1 else np.nan
    return {"clusters": clusters, "std_error": scalar(se), "ci95": (
        [float(delta - 1.959963984540054 * se), float(delta + 1.959963984540054 * se)]
        if np.isfinite(se) else None)}


def paired(row_a, row_b, dates, names_a, names_b, n_symbols):
    _, a, aw, a_slots = row_a
    _, b, bw, b_slots = row_b
    delta, win = a - b, aw - bw
    result = time_bootstrap(delta, dates)
    pair = np.isfinite(delta)
    result["stock_cluster"] = stock_cluster(names_a[:, :a_slots.shape[1]], a_slots,
                                            names_b[:, :b_slots.shape[1]], b_slots,
                                            pair, result["estimate"], n_symbols)
    result["win_rate_delta"] = time_bootstrap(win, dates)
    result["annual"] = {}
    for year in YEARS:
        year_mask = np.char.startswith(dates, year)
        year_pair = pair & year_mask
        result["annual"][year] = {
            "matched_days": int(year_pair.sum()),
            "net_excess_delta": scalar(finite_mean(delta[year_pair])),
            "win_rate_delta": scalar(finite_mean(win[year_pair])),
            "challenger_net_excess": scalar(finite_mean(a[year_pair])),
            "baseline_net_excess": scalar(finite_mean(b[year_pair])),
            "challenger_daily_win_rate": scalar(finite_mean(aw[year_pair])),
            "baseline_daily_win_rate": scalar(finite_mean(bw[year_pair])),
        }
    return result, delta


def lane_test(score, normalized, baseline, baseline_z, lane, labels, dates):
    metrics = {}
    standalone = ranking(baseline, lane)
    reverse = ranking(-score[0], lane)
    for h, outcome in labels.items():
        benchmark = pool_means(outcome.gross_ratio, lane)
        top_observed = observed_top(standalone, outcome.gross_ratio)
        reverse_observed = observed_top(reverse, outcome.gross_ratio)
        diag = rank_diagnostics(reverse, -score[0], outcome.gross_ratio)
        metrics[h] = {n: {fee: {
            "arm0_full_lane": record_stats(top_observed, benchmark, standalone.names, n, fee, dates)[0],
            "k1_reverse_diagnostic": {
                **record_stats(reverse_observed, benchmark, reverse.names, n, fee, dates)[0],
                **report_rank_diagnostics(*diag, fee),
            },
            "mechanisms": {},
        } for fee in FEES} for n in TOP}

    trials = {h: {n: {f: [] for f in FEES} for n in TOP} for h in HORIZONS}
    for j, name in enumerate(NAMES):
        standalone_score = score[j]
        arm1 = ranking(standalone_score, lane)
        combined = .5 * baseline_z + .5 * normalized[j]
        support = lane & np.isfinite(combined)
        baseline_matched = ranking(baseline, support)
        arm2 = ranking(combined, support)
        for h, outcome in labels.items():
            gross = outcome.gross_ratio
            top1 = observed_top(arm1, gross)
            top2 = observed_top(arm2, gross)
            top0 = observed_top(baseline_matched, gross)
            benchmark = pool_means(gross, lane)
            matched_benchmark = pool_means(gross, support)
            diag1 = rank_diagnostics(arm1, standalone_score, gross)
            diag2 = rank_diagnostics(arm2, combined, gross)
            for n in TOP:
                for fee in FEES:
                    one = record_stats(top1, benchmark, arm1.names, n, fee, dates)[0]
                    two = record_stats(top2, matched_benchmark, arm2.names, n, fee, dates)
                    zero = record_stats(top0, matched_benchmark, baseline_matched.names, n, fee, dates)
                    delta, path = paired(two, zero, dates, arm2.names, baseline_matched.names, gross.shape[1])
                    trials[h][n][fee].append(path)
                    metrics[h][n][fee]["mechanisms"][name] = {
                        "arm1": {**one, **report_rank_diagnostics(*diag1, fee)},
                        "arm2": {**two[0], **report_rank_diagnostics(*diag2, fee)},
                        "arm0_matched": zero[0],
                        "arm2_minus_arm0": delta,
                    }

    arm3_cache = {}
    harmonic = np.sum(1 / np.arange(1, len(NAMES) + 1))
    for h, outcome in labels.items():
        gross = outcome.gross_ratio
        for n in TOP:
            for fee in FEES:
                cell = metrics[h][n][fee]
                changes = [cell["mechanisms"][name]["arm2_minus_arm0"] for name in NAMES]
                raw_p = [m["p_one_sided"] for m in changes]
                numbers = [p if p is not None else 1. for p in raw_p]
                bh, _ = signed.bh(numbers)
                by, _ = signed.bh([p * harmonic for p in numbers])
                spa = signed.consistent_spa(np.column_stack(trials[h][n][fee]))
                cell["hansen_spa"] = spa
                for i, change in enumerate(changes):
                    change["bh_q"] = float(bh[i]) if raw_p[i] is not None else None
                    change["by_q"] = float(by[i]) if raw_p[i] is not None else None
                    change["spa_adjusted_p"] = spa["adjusted_candidate_p"][i]
                    change["years_net_excess_delta_positive"] = positive_years(change)
                passing = tuple(i for i, p in enumerate(raw_p) if p is not None and p < .05)
                if not passing:
                    cell["arm3"] = {"status": "NO_PASSING_TERM", "passing_terms": []}
                    continue
                if passing not in arm3_cache:
                    combined = baseline_z + normalized[list(passing)].mean(axis=0)
                    support = lane & np.isfinite(combined)
                    arm3_cache[passing] = ranking(combined, support), ranking(baseline, support), support
                plan, reference, support = arm3_cache[passing]
                bench = pool_means(gross, support)
                entries = record_stats(observed_top(plan, gross), bench, plan.names, n, fee, dates)
                ref = record_stats(observed_top(reference, gross), bench, reference.names, n, fee, dates)
                increment, _ = paired(entries, ref, dates, plan.names, reference.names, gross.shape[1])
                cell["arm3"] = {
                    "status": "EX_POST_DIAGNOSTIC", "passing_terms": [NAMES[i] for i in passing],
                    "metrics": entries[0], "matched_arm0": ref[0], "increment": increment,
                }
    return metrics


def trigger_test(triggers, surge, baseline, eligible, labels, dates):
    common = eligible & np.isfinite(baseline)
    trigger_signals = {"E_SURGE": surge & eligible,
                       **{name: trigger & eligible for name, trigger in zip(TRIGGERS, triggers, strict=True)}}
    plans = {name: ranking(baseline, mask & common) for name, mask in trigger_signals.items()}
    trigger_counts = {}
    for name, mask in trigger_signals.items():
        counts = mask.sum(axis=1)
        trigger_counts[name] = {
            "calendar_signal_days": len(counts), "active_trigger_days": int((counts > 0).sum()),
            "stock_day_triggers": int(counts.sum()), "daily_average_trigger_count": float(counts.mean()),
            "conditional_daily_average_trigger_count": scalar(finite_mean(counts[counts > 0])),
            "d2a_known_trigger_stock_days": int((mask & common).sum()),
            "annual": {year: {"calendar_days": int(use.sum()), "active_trigger_days": int((counts[use] > 0).sum()),
                              "daily_average_trigger_count": scalar(finite_mean(counts[use]))}
                       for year in YEARS if (use := np.char.startswith(dates, year)).any()},
        }
    results = {}
    for h, outcome in labels.items():
        gross = outcome.gross_ratio
        benchmark = pool_means(gross, eligible)
        top = {name: observed_top(plan, gross) for name, plan in plans.items()}
        results[h] = {}
        for n in TOP:
            results[h][n] = {}
            for fee in FEES:
                arms = {name: record_stats(top[name], benchmark, plan.names, n, fee, dates)
                        for name, plan in plans.items()}
                changes = {}
                for name in TRIGGERS:
                    change, _ = paired(arms[name], arms["E_SURGE"], dates, plans[name].names,
                                       plans["E_SURGE"].names, gross.shape[1])
                    change["years_net_excess_delta_positive"] = positive_years(change)
                    change["years_both_return_and_win_delta_positive"] = positive_years(change, win=True)
                    change["all_four_years_both_positive"] = change["years_both_return_and_win_delta_positive"] == 4
                    changes[name] = change
                results[h][n][fee] = {"arms": {k: v[0] for k, v in arms.items()}, "vs_E_SURGE": changes}
    return {"trigger_counts": trigger_counts, "results": results}


def positive_years(change, win=False):
    return sum((v["net_excess_delta"] is not None and v["net_excess_delta"] > 0) and
               (not win or (v["win_rate_delta"] is not None and v["win_rate_delta"] > 0))
               for v in change["annual"].values())


def positive_ci(cell):
    return cell["ci95"] is not None and cell["ci95"][0] > 0


def decision(test_a, test_b):
    confirmed_a, exploratory_a = [], []
    for lane in LANES[:2]:
        for h, horizon in test_a[lane].items():
            for n, variants in horizon.items():
                for name, row in variants[40]["mechanisms"].items():
                    c = row["arm2_minus_arm0"]
                    if not positive_ci(c):
                        continue
                    record = {"lane": lane, "horizon": h, "top": n, "mechanism": name,
                              "delta": c["estimate"], "block_ci95": c["ci95"], "bh_q": c["bh_q"],
                              "spa_adjusted_p": c["spa_adjusted_p"],
                              "positive_years": c["years_net_excess_delta_positive"]}
                    if (c["bh_q"] is not None and c["bh_q"] < .05 and c["spa_adjusted_p"] is not None
                            and c["spa_adjusted_p"] < .05 and c["years_net_excess_delta_positive"] >= 3):
                        confirmed_a.append(record)
                    else:
                        exploratory_a.append(record)
    confirmed_b, exploratory_b = [], []
    for n in TOP:
        for name in TRIGGERS:
            changes = [test_b["results"][h][n][40]["vs_E_SURGE"][name] for h in HORIZONS]
            qualifying = [h for h, c in zip(HORIZONS, changes, strict=True)
                          if c["days"] >= 200 and positive_ci(c) and positive_ci(c["win_rate_delta"])
                          and c["years_both_return_and_win_delta_positive"] >= 3]
            if len(qualifying) == len(HORIZONS):
                confirmed_b.append({"trigger": name, "top": n, "qualified_horizons": qualifying})
            else:
                promising = [h for h, c in zip(HORIZONS, changes, strict=True) if positive_ci(c)]
                if promising:
                    exploratory_b.append({"trigger": name, "top": n, "positive_return_horizons": promising,
                                          "qualifying_horizons": qualifying})

    if confirmed_a or confirmed_b:
        verdict = "DAILY_KB_BREAKTHROUGH_CONFIRMED"
    elif exploratory_a or exploratory_b:
        verdict = "EXPLORATORY_PROMISING_NEEDS_REFINEMENT"
    else:
        verdict = "NO_BREAKTHROUGH_OVER_D2A_ORTHO"
    return verdict, {"test_a_confirmed": confirmed_a, "test_b_confirmed": confirmed_b,
                     "test_a_exploratory": exploratory_a, "test_b_exploratory": exploratory_b}


def pct(value, units="%"):
    return "无可核样本" if value is None else f"{value * (10000 if units == 'bp' else 100):+.2f}{units}"


def make_report(result):
    a, b = result["test_a"], result["test_b"]
    lines = [
        "# ACT-130-R2 千股千面日线超短机制同台检验",
        "",
        f"裁决 **{result['adjudication']}**。2018-06-01 至 2023-12-29 使用本机签名 HFQ 日线，"
        f"2020-01-02 起共 {result['coverage']['evaluation_signal_days']} 个信号日，"
        "d+1 开盘与 d+h 收盘按 T+1、T+2、T+3、T+5 分别统计，以 40bp 为主口径。",
        "",
        "## Test A · 各机制主赛道增量最大的单元",
        "",
        "以下单元按已观测同日净超额增量展示，确认标准仍按预注册家族校正及年度要求执行。",
        "",
        "| 机制 | 赛道 | 持有期／Top | 配对日 | Arm 2 − Arm 0 | 三月块 95% CI | 按股 95% CI | BH q | SPA p | 正增量年 |",
        "|---|---|---|---:|---:|---|---|---:|---:|---:|",
    ]

    def ci_display(ci):
        return "无可核样本" if ci is None else f"[{pct(ci[0], 'bp')}, {pct(ci[1], 'bp')}]"

    def prob(value):
        return "—" if value is None else f"{value:.4f}"

    for name in NAMES:
        candidates = [(lane, h, n, a[lane][h][n][40]["mechanisms"][name]["arm2_minus_arm0"])
                      for lane in LANES[:2] for h in HORIZONS for n in TOP]
        observed = [v for v in candidates if v[3]["estimate"] is not None]
        if not observed:
            lines.append(f"| {name} | — | — | 0 | — | — | — | — | — | — |")
            continue
        lane, h, n, c = max(observed, key=lambda cell: cell[3]["estimate"])
        lines.append(f"| {name} | {lane} | T+{h}／{n} | {c['days']} | {pct(c['estimate'], 'bp')} | "
                     f"{ci_display(c['ci95'])} | {ci_display(c['stock_cluster']['ci95'])} | {prob(c['bh_q'])} | "
                     f"{prob(c['spa_adjusted_p'])} | {c['years_net_excess_delta_positive']}/4 |")
    lines += ["", "## Test B · 40bp 触发对照", "",
              "| 触发 | 持有期 | Top | 日均触发 | 配对日 | 相对 E_SURGE 净超额 | 胜率变化 | 双正增量年 |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for name in TRIGGERS:
        for h in HORIZONS:
            for n in TOP:
                c = b["results"][h][n][40]["vs_E_SURGE"][name]
                count = b["trigger_counts"][name]["daily_average_trigger_count"]
                lines.append(f"| {name} | T+{h} | {n} | {count:.2f} | {c['days']} | "
                             f"{pct(c['estimate'], 'bp')} | {pct(c['win_rate_delta']['estimate'])} | "
                             f"{c['years_both_return_and_win_delta_positive']}/4 |")
    lines += ["", "## 残差与覆盖", "",
              f"- 步骤 A 主赛道确认单元 {len(result['decision']['test_a_confirmed'])} 个，"
              f"探索单元 {len(result['decision']['test_a_exploratory'])} 个。步骤 B 同一 TopN 四期限全部达标 "
              f"{len(result['decision']['test_b_confirmed'])} 组。",
              "- 增量为同日配对的日等权净超额。排名基于 d 日已知信息，遇到次日入场不可用或到期收盘缺失时按原排名标记未观察，"
              "按期限独立核算。净超额不代表可成交组合收益。",
              "- 20bp、逐年、逐机制、逐赛道与逐期限、按股区间、K1 反向和 K3 五分位结果见摘要。"
              "Arm 3 为同样本通过项合成的描述性对照。",
              "- R2 的 2024+ 数值解码、结构化物化、输出三项均为 0 行。"
              "混年日线 ZIP 可进行签名验真。分钟读取为 0，FIT=0，V1.2 累计 FIT=291，orders_sent=false。", ""]
    return "\n".join(lines)


def run():
    started = monotonic()
    if json.loads(METHOD_RECEIPT.read_bytes()) != METHOD:
        raise ValueError("FROZEN_METHOD_DRIFT")
    # Resolve scipy's lazy ranking dispatch before the signed path audit hook is installed.
    rankdata(np.array([1., 2., 2.]))
    np.char.startswith(np.asarray([EVAL_FIRST]), YEARS[0])
    tape, opening, first, io, capture, fence = signed_read()
    print("ACT130_SIGNED_READER_PASS", flush=True)
    dates = np.asarray(tape.dates[first:])
    active = (tape.state == prior.TRADE) & np.isfinite(tape.opening) & np.isfinite(tape.high)
    active &= np.isfinite(tape.low) & np.isfinite(tape.close) & (tape.volume > 0)
    board = np.asarray([prior.radar.regime_for(code, LAST) is not None for code in tape.ids])
    active &= board
    vwap = capture.vwap
    no_amount = ~np.isfinite(tape.amount) | (tape.amount <= 0)
    vwap = np.where(no_amount, (tape.high + tape.low + tape.close) / 3., vwap)
    feature_set, trig = features(np.where(active, tape.opening, np.nan), np.where(active, tape.high, np.nan),
                                 np.where(active, tape.low, np.nan), np.where(active, tape.close, np.nan),
                                 np.where(active, tape.volume, np.nan), np.where(active, vwap, np.nan), active)
    feature_set = feature_set[:, first:]
    # D2A and trigger inputs are absent when no in-scope next session exists.
    baseline, low, event = signal_panels(tape, opening, first)
    baseline, low, event = baseline[first:], low[first:], event[first:]
    active = active[first:]
    baseline_z = zscore(baseline, active)
    normalized = np.stack([zscore(x, active) for x in feature_set])
    labels = outcomes(tape, opening, first)
    lane_masks = ((event == 1) & low & active, (event == 2) & low & active, active)
    test_a = {}
    for lane, mask in zip(LANES, lane_masks, strict=True):
        test_a[lane] = lane_test(feature_set, normalized, baseline, baseline_z, mask, labels, dates)
        print(f"ACT130_LANE_PASS={lane}", flush=True)
    test_b = trigger_test(tuple(x[first:] for x in trig), event == 1, baseline, low & active, labels, dates)
    verdict, record = decision(test_a, test_b)
    file_io = fence.ledger()
    future_decoder_bytes = io["post_2023_dynamic_feature_decoded_bytes"]
    materialized = sum(d > LAST for d in tape.dates)
    out_of_bound = sum(d > LAST for d in dates.tolist())
    if (future_decoder_bytes or materialized or out_of_bound or file_io["minute_read"]
            or file_io["outside_allowlist_successful_opens"] or file_io["unexpected_open_attempts_denied"]):
        raise ValueError("ACT130_FINAL_R2_DOMAIN_VIOLATION")
    result = {
        "task": "ACT-130-R2", "adjudication": verdict, "decision": record, "method": METHOD,
        "governance": {
            "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
            "PFT_V4_ZERO_CONTACT": True, "FIT_THIS_ROUND": 0, "V1_2_FIT_CUMULATIVE": 291, "minute_read": 0,
            "2024+_decoded_rows": 0, "2024+_materialized_rows": materialized, "2024+_output_rows": out_of_bound,
            "2024+_bytes_read": "R2_MIXED_CONTAINER_PHYSICAL_READ_AUTHORIZED_NOT_MEASURED",
            "source_bundle_sha256": io["source_bundle_sha256"], "V1_2_source_verification": "MATCH",
            "projected_daily_calendar_count": len(tape.dates), "projected_daily_range": [tape.dates[0], tape.dates[-1]],
            "structured_row_bound": "projected tape has only admitted calendar rows; all dated aggregates are drawn from this axis",
            "prohibited_position_control_or_fuse": False, "file_open_audit": file_io, "numeric_decoder_audit": io,
        },
        "coverage": {
            "approved_roster": len(tape.ids), "signed_calendar_sessions": len(tape.dates),
            "evaluation_signal_days": len(dates),
            "evaluation_date_first": dates[0], "evaluation_date_last": dates[-1],
            "test_a_signal_stock_days": {lane: int(mask.sum()) for lane, mask in zip(LANES, lane_masks, strict=True)},
            "d2a_finite_stock_days": int(np.isfinite(baseline).sum()),
            "feature_finite_stock_days": {name: int(np.isfinite(values).sum())
                                          for name, values in zip(NAMES, feature_set, strict=True)},
            "date_eligible_hfq_vwap_projections": capture.projected,
            "k3_permitted_missing_amount_typical_price_rows": int(np.count_nonzero(no_amount[first:] & active)),
            "outcome_horizons": {h: v.failures for h, v in labels.items()},
        },
        "runtime": {"wall_seconds": monotonic() - started, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss,
                    "python": sys.executable, "numpy": np.__version__},
        "test_a": test_a, "test_b": test_b,
    }
    prior.write(SUMMARY, result)
    with REPORT.open("x", encoding="utf-8") as file:
        file.write(make_report(result))
    print("ACT130_EXECUTED", verdict, json.dumps(result["runtime"]), flush=True)


def self_test():
    calendar = (FIRST, LAST)
    decoder = signed.StrictFactors(calendar, ())
    probe = decoder.probe()
    assert probe["forbidden_numeric_decodes_blocked"] == 2
    days, stocks = 160, 15
    rng = np.random.default_rng(130)
    close = 100 * np.exp(np.cumsum(rng.normal(0, .02, (days, stocks)), axis=0))
    opening = close * np.exp(rng.normal(0, .01, close.shape))
    high, low = np.maximum(opening, close) * 1.01, np.minimum(opening, close) * .99
    volume = rng.uniform(1., 100., close.shape)
    active = np.ones_like(high, dtype=bool)
    data = (opening, high, low, close, volume, (high + low + close) / 3., active)
    forward, triggers = features(*data)
    split = 151
    prefix, early_trig = features(*(x[:split] for x in data))
    assert np.allclose(prefix, forward[:, :split], equal_nan=True)
    assert all(np.array_equal(a, b[:split]) for a, b in zip(early_trig, triggers, strict=True))
    assert np.all(np.isfinite(forward[:, split - 1]))
    fixed = np.ones_like(close) * 13
    anchor = price_anchor(fixed, fixed)
    assert np.allclose(anchor[118:], 13)
    scores = np.arange(5., 0., -1)[None]
    plan = ranking(scores, np.ones_like(scores, dtype=bool))
    values = observed_top(plan, np.array([[np.nan, 2., 3., 4., 5.]]))
    assert np.isnan(values[0, 0]) and np.array_equal(values[0, 1:5], [2., 3., 4., 5.])
    assert plan.names[0, 5] == -1
    series = np.repeat([.009, .01, .011, .008], 2)
    synthetic_dates = np.array(["2020-01-02", "2020-01-03", "2020-04-02", "2020-04-03",
                                "2020-07-02", "2020-07-03", "2020-10-02", "2020-10-03"])
    check = time_bootstrap(series, synthetic_dates)
    assert check["calendar_quarter_blocks"] == 4 and check["ci95"][0] > 0 and check["p_one_sided"] < .05
    from types import SimpleNamespace
    bars = SimpleNamespace(dates=tuple(f"2020-01-{i:02d}" for i in range(2, 9)), ids=("000001.SZ", "000002.SZ"),
                           close=np.full((7, 2), 10.), high=np.full((7, 2), 11.),
                           low=np.full((7, 2), 9.), state=np.full((7, 2), prior.TRADE))
    opens = np.full((7, 2), 10.)
    opens[1, 0] = 11.
    bars.close[2, 1] = 10.6
    labels = outcomes(bars, opens, 0)
    assert np.isnan(labels[1].gross_ratio[0, 0]) and labels[1].gross_ratio[0, 1] == 1
    assert labels[2].gross_ratio[0, 1] == 1.06 and np.isnan(labels[5].gross_ratio[-5:]).all()
    assert labels[5].failures["right_edge_unmatured_sessions"] == 5
    print(json.dumps({"fixture": "PASS", "decoder_negative_probe": probe, "prefix_fixture_rows": split,
                      "no_ranking_substitution": True, "fixed_horizon_and_up_limit_guard": True,
                      "calendar_block_fixture": check}, allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with threadpool_limits(limits=6):
        if args.self_test:
            self_test()
        elif args.freeze:
            prior.write(METHOD_RECEIPT, METHOD)
            print("ACT130_METHOD_SHA256", sha256(METHOD_RECEIPT.read_bytes()).hexdigest(), flush=True)
        else:
            run()


if __name__ == "__main__":
    main()
