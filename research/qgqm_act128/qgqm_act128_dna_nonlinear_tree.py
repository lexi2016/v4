"""ACT-128 preregistered development-only nonlinear DNA evaluation."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import pickle
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic
import warnings

import numpy as np
from scipy.stats import rankdata
from sklearn import __version__ as sklearn_version
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from research.qgqm_act107a import engine as d1
from research.qgqm_act111 import engine as d2
from research.qgqm_act113 import engine as pullback
from research.qgqm_act115 import engine as paper
from research.qgqm_act117 import replay as inherited
from research.qgqm_act126 import qgqm_v2_p0_top5_screen as act126
from research.qgqm_act127 import qgqm_v2_act127_vwap_lmsw_screen as act127

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
CONTROL = ROOT / "controller"
TEMP = ROOT / "temp_cache"
PREREG = CONTROL / "writer_preregistered.json"
OUT = CONTROL / "writer_evidence.json"
IO = CONTROL / "writer_audited_io.json"
PREARM = CONTROL / "writer_prefit_arm0_parity.json"
FIT_LOG = CONTROL / "writer_fit_log.jsonl"
POOL = TEMP / "approved_roster.json"
LOWER, UPPER, OOS_FIRST = "2018-06-01", "2023-12-29", "2020-01-02"
DNA_START, EMBARGO, FOLDS = 271, 10, 16
BLOCK, NULL_DRAWS, BOOT_DRAWS = 20, 199, 1999
SEEDS = {"identity": 128_01, "bootstrap": 128_02, "explain": 128_03}
DNA = ("D2A_ORTHO", "OVERNIGHT_DNA_ORTHO", "INTRADAY_STD_12B", "INTRADAY_SKEW_12B",
       "GAP_UP_FADE_RATE", "WICK_CLV_MED", "VWAP_TAIL_ASYM", "LMSW_C2_AMT",
       "VOL_ASYM_UP_DOWN", "AMP_MED_252", "PULSE_RATE_252", "D1_SHOCK_ABSORB")
CONTEXT = ("LOG_AMT_20D", "REALIZED_VOL_20D", "EVENT_TYPE", "MICRO_STRESS_DOWN3_RATIO")
FEATURES = DNA + CONTEXT
EVENTS = ("E_SURGE", "E_PULLBACK")
ARM_0, ARM_0_FUSE, ARM_1, ARM_2, ARM_2_FUSE = ARMS = ("Arm 0", "Arm 0-FUSE", "Arm 1", "Arm 2", "Arm 2-FUSE")
PARAMETERS = {"max_depth": 3, "max_leaf_nodes": 7, "min_samples_leaf": 80, "learning_rate": .05,
              "max_iter": 80, "l2_regularization": 5., "random_state": 128, "early_stopping": False}
MODEL_ROOT = TEMP / "fold_models"
MODEL_FILES = tuple(MODEL_ROOT / f"quarter_{i:02}_{arm}.pkl" for i in range(FOLDS) for arm in ("context", "dna"))
CHECKPOINT_FILES = tuple(p.with_suffix(".json") for p in MODEL_FILES)
PREOUT = {"development": [LOWER, UPPER], "out_of_sample_account_entries": [OOS_FIRST, UPPER],
          "source_bundle_sha256": act126.V1_BUNDLE, "V1_2_FIT_CUMULATIVE": 291, "orders_sent": False,
          "PFT_V4_ZERO_CONTACT": True, "minute_read": 0, "grid_search": False}
METHOD = {
    **PREOUT,
    "d": "signal close; legacy candidate book and account on next exchange session e=d+1; quarters classify e. The first OOS signal is 2019-12-31 for planned entry 2020-01-02.",
    "book": "Exact ACT115 engine, top floor(n_known/5), lexical security IDs on ties. Both event books isolated, unfilled slots stay cash, use dated deferrals, preserve 2023-12-29 final marks. Arm1 and Arm2 use identical ACT115 known-D2A eligibility, features may be NaN, no maturity or fill filter on ranking. FUSE vetoes are applied AFTER frozen aperture, without replacements, and apply to new positions only.",
    "baseline_gate": "E_SURGE/LOW_AMOUNT/40bp metrics rounded to percent 2dp match ACT115 +25.98/-23.20; compare all four event/fee baselines to signed magnitudes at same precision and report exact order/trade/curve diagnostics, without declaring rounded parity exact path parity.",
    "pre2020": "Reuse engine event/cooldown generation from earliest entry 2018-06-04 for training only. Preserve the archived ACT115 event-policy reset at first OOS entry.",
    "features": list(FEATURES),
    "DNA_scope": "inclusive [d-271,d-20]; first row ON returns and amplitude have no in-window prev close; first 20 pulse positions have no in-window reference; native VWAP final pairing and Huber warm-up carried from ACT127. Every DNA component uses that time interval; missing entities pass through as NaN.",
    "D2A_strict": "Leave-one-out peer centering + ACT111 orthogonal residual against adjusted PRET last/first inside 252 prices; peer amount and amplitude over final complete 20/60 positions of the window and regime on d-20. Same operator for ON, with separate feature availability. Arm0 preserves legacy planned-entry formula and near-day peer axes on the bounded tape. Legacy archive used pre-domain HFQ events excluded here. Signed archive retained only for read-only benchmark; inability to establish rounded parity blocks breakthrough, though all bounded arms still execute.",
    "intraday_std_skew": "standard deviation ddof=0 of 12 block means, with ACT107A 15/day block, >=8 blocks and >=168 block-qualified days; population moment skew with >=168 daily valid rows and positive variance",
    "gap_wick_amount_amp_pulse_D1": "ACT110A HFQ gap >=1.015 with a consecutive trusted close, fade strict C<O (>=1 eligible gap); CLV median H>L (>=120); log amount CNY median green−red (>=20 each); amplitude median (>=120 adjacent); pulses z>2 from previous-20 log CNY, >=12 per prior and >=100 in-window nonzero-MAD pairs; D1 upper-shadow share ACT107A long profile, larger represents more upper tail.",
    "ACT127_native": "VWAP is ACT127 raw tail-asymmetry block statistic. LMSW is ACT127 exact fitted raw Huber c2 (single-stock slope, prior 60 positions entirely in window), without its hypothesis-specific empirical Bayes or extra FWL.",
    "context": "log of positive 20-session mean of raw CNY amount; sample SD of 20 consecutive adjusted daily returns, both windows through d; EVENT_TYPE SURGE=1 PULLBACK=0; exact lexical lowest floor(0.2*n) among trusted positive-CNY all-roster amount on date d, observed close/adjacent-close down >3% share. Unknown returns not counted in rate denominator; report coverage.",
    "fuse": "raw C<1.35 or any observed raw L<1.15 in 10 exchange sessions; five-session observed median CNY<12m or <25% of 120-session observed median and adjusted five-session decline >15%. No imputation. Micro crisis follows 5% board-approx down-limit close or 40% down >3%, remains frozen until 3 consecutive observed days both <1% and <15%. Unmapped board limit excluded from that rate; old PIT ST flags unavailable; missing evidence preserves crisis state and resets calm streak.",
    "label": "entry=e=d+1 if ACT115 OPEN_OK, target close at e+5 or first later ACT115 CLOSE_OK, with actual 40bp multiplicative net fees. No endpoint outside 2023-12-29. Each fold sees only signal and actual settlement <= quarter-first-entry−10 exchange sessions. Then winsorize available outcomes within (signal date,event) at 1/99%, subtract within-cell winsor mean. OOS response diagnostic uses eventual known settlement within development; account eligibility remains ex ante.",
    "HGB": PARAMETERS, "arm_fits": "one Arm1 and one Arm2 per each of 16 quarters; 32 orthogonal research fits, no V1.2 fit. No oos re-fit or search; n_iter=80. Synthetic smoke recorded separately.",
    "identity": "199 seeded uniform block bijections within identical observed OOS candidate-day stratum and joint event-eligibility support trajectories, 20 adjacent exchange sessions, final partial kept. Daily strata from lagged executable amount quintile, context realized-vol tertile, strict-window PRET tertile, stable board; unknown strata stay fixed. Same donor security for whole block/all 12 DNA coordinates including NaN; original four context coordinates and OOS tree stay fixed. Test mean signed within-day/event centered rank [-1,1] × realized 40bp net returns on fixed settled support; inclusive one-sided p=(1+#null>=observed−1e−14)/200. E_SURGE is primary; PULLBACK and pooled diagnostic.",
    "inference": "Arm2−Arm1 realized paired daily account return CI per book, Arm2/Arm2-FUSE−Arm0 20-session noncircular block 1,999 percentile CI; ACT126 Hansen consistent SPA joint per event/fee and adjusted arm p. Censor only exact six ACT117 (entry,code) attempts separately in each arm, keep all other policy settings.",
    "importance": "For three seeded whole-feature shuffles within signal date on all OOS rows, average MSE increase on fixed centered settled outcomes; all 16 and upper 10. Pair interaction equals joint MSE degradation minus two marginal degradations on the same two perturbations. Report all 120 and five largest absolute interactions; descriptive, no gate/refit.",
    "verdict": "E_SURGE LOW_AMOUNT 40bp Arm2 vs Arm0 only: signed old baseline parity, exact p_ID<.05 with movable support; Arm2−Arm1 paired 20d CI lower>0; Arm2−Arm0 paired CI lower>0; 4/4 yearly net excess; both Calmar and Sharpe positive deltas OR both CAGR and signed MaxDD positive deltas. Separate Arm0-FUSE risk overlay iff paired 20d bootstrap MaxDD improvement CI lower>0, can never qualify nonlinear DNA.",
    "seeds": SEEDS, "audit": "ACT126 signed reader and OpenFence; extension adds exact run-owned checkpoints/evidence and nothing else; no persistence of actual price or full feature matrix."}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def div(a, b):
    return act126.valid_divide(a, b)


def save(path, content):
    inherited.write(path, content)


class Capture(act127.RawCapture):
    """Project raw yuan lows/closes through the existing signed capture."""
    def __init__(self, dates, ids):
        super().__init__(dates, ids)
        self.raw_low = np.full((len(dates), len(ids)), np.nan)
        self.raw_close = np.full_like(self.raw_low, np.nan)

    @contextmanager
    def bound(self):
        local = inherited.local_daily
        previous = local._rehab_state

        def record(code, sources, roots, ledger):
            result = previous(code, sources, roots, ledger)
            if self.pending and result[0] is not None:
                positions = np.fromiter(self.pending, dtype=int, count=len(self.pending))
                o, h, l, c, _, shares = np.asarray(tuple(self.pending.values()), dtype=float).T
                good = (l > 0) & (l <= np.minimum(o, c)) & (np.maximum(o, c) <= h) & (shares > 0)
                self.raw_low[positions[good], self.col] = l[good] / 100.
                self.raw_close[positions[good], self.col] = c[good] / 100.
            return result

        local._rehab_state = record
        try:
            with super().bound():
                yield
        finally:
            local._rehab_state = previous


def signed_read():
    captures = []
    fences = []
    previous_capture = act127.RawCapture
    previous_class = inherited.audited_io.OpenFence

    def capture(*args):
        value = Capture(*args)
        captures.append(value)
        return value

    class EvidenceFence(previous_class):
        def __init__(self, reads, outputs):
            run_reads = {p: "task_model_checkpoint" for p in (*MODEL_FILES, *CHECKPOINT_FILES)}
            super().__init__({**reads, **run_reads}, (*outputs, OUT, PREARM, FIT_LOG, *MODEL_FILES, *CHECKPOINT_FILES,
                                                   *(p.with_suffix(p.suffix + ".tmp") for p in (*MODEL_FILES, *CHECKPOINT_FILES))))
            fences.append(self)

    act127.RawCapture = capture
    inherited.audited_io.OpenFence = EvidenceFence
    inherited.POOL = POOL
    act126.PRE_PATH = PREREG
    act126.IO_PATH = IO
    act126.EVIDENCE_PATH = OUT
    try:
        tape, opening, raw, first, oracle, io, observed = act127.authenticated_read()
    finally:
        act127.RawCapture = previous_capture
        inherited.audited_io.OpenFence = previous_class
    assert observations_match(tape, observed) and observed is captures[0]
    return tape, opening, raw, first, oracle, io, observed, fences[0]


def observations_match(tape, observed):
    return observed.raw_close.shape == tape.close.shape and observed.raw_low.shape == tape.close.shape


@contextmanager
def event_start(date):
    original = d2.FIRST_EVAL, pullback.FIRST_EVAL
    d2.FIRST_EVAL = pullback.FIRST_EVAL = date
    try:
        yield
    finally:
        d2.FIRST_EVAL, pullback.FIRST_EVAL = original


def plan_sets(tape, opening, first):
    market = d2.prepare(tape, opening)
    pb, _ = pullback.build_pullbacks(tape, market)
    plans = {"E_SURGE": market.plans["E_SURGE"], "E_PULLBACK": pb}
    choices, coverage = paper.candidate_tapes(tape, market, plans, first, lambda m: print(m, flush=True))
    # Early history must be past-only and must not change the frozen OOS event-policy reset.
    with event_start(tape.dates[1]):
        early_market = d2.prepare(tape, opening)
        early_pb, _ = pullback.build_pullbacks(tape, early_market)
    early = {"E_SURGE": early_market.plans["E_SURGE"], "E_PULLBACK": early_pb}
    del early_market
    ids = np.asarray(tape.ids)
    early_days = {event: [] for event in EVENTS}
    for entry in range(DNA_START + 1, first):
        needed = early["E_SURGE"][entry] | early["E_PULLBACK"][entry]
        scores = d2.profile(tape, market, entry).scores[1] if needed.any() else np.full(len(ids), np.nan)
        low, _ = paper.eligible_domains(market, tape.dates[entry], entry)
        for event in EVENTS:
            members = np.flatnonzero(early[event][entry] & low)
            early_days[event].append(paper.split_day(members, scores, ids))
    days = {event: (*early_days[event], *choices[(event, "LOW_AMOUNT")]) for event in EVENTS}
    assert all(len(options) == len(tape.dates) - DNA_START - 1 for options in days.values())
    return market, days, {event: coverage[(event, "LOW_AMOUNT")] for event in EVENTS}


def compare_baseline(days, quotes, dates, signed):
    trials = {}
    audit = {}
    for event in EVENTS:
        top, _ = paper.orders(days[event])
        trials[event] = {}
        audit[event] = {}
        for fees, cost in paper.FEES.items():
            trial = paper.run_account(top, quotes, *cost)
            serialized = paper.serialize_path(trial, dates)
            expected = signed["books"][event]["LOW_AMOUNT"][fees]["arms"][paper.TOP]["trial"]
            metrics, prior = serialized["metrics"], expected["metrics"]
            compatible = all(round(100*metrics[k], 2) == round(100*prior[k], 2) for k in ("CAGR", "MaxDD"))
            audit[event][fees] = {"rounded_CAGR_MaxDD_equal": compatible,
                                  "serialized_equal": serialized == expected,
                                  "metrics": {k: [metrics[k], prior[k]] for k in
                                              ("CAGR", "MaxDD", "Sharpe", "trade_count", "buy_fill_count", "final_NAV")}}
            trials[event][fees] = trial
    result = {"gate_rounded_primary": audit["E_SURGE"]["40"]["rounded_CAGR_MaxDD_equal"],
              "compare": audit, "ACT115_SHA256": inherited.ACT115_SHA}
    save(PREARM, result)
    print("ACT128_ARM0_PARITY", json.dumps(result, separators=(",", ":")), flush=True)
    return trials, result


def masked_median(x, minimum):
    out = np.nanmedian(x, axis=0)
    return np.where(np.isfinite(x).sum(axis=0) >= minimum, out, np.nan)


def window_amount(a, d, length, minimum=1):
    return masked_median(a[max(0, d-length+1):d+1], minimum)


def window_ratio_masks(tape, market, observed):
    """Compute close-known Group 2 inputs and three causal entry vetoes."""
    shape = tape.close.shape
    trusted = market.trusted & np.isfinite(tape.amount) & (tape.amount > 0)
    close = np.where(market.trusted, tape.close, np.nan)
    change = act126.ratio_change(close)
    amt = np.where(trusted, tape.amount * 1000., np.nan)
    log_m = np.full(shape, np.nan)
    vol = np.full(shape, np.nan)
    micro = np.full(shape[0], np.nan)
    down_limit = np.full_like(micro, np.nan)
    denom = np.zeros((shape[0], 3), np.int32)
    crisis = np.zeros(shape[0], bool)
    price_veto = np.zeros(shape, bool)
    cliff_veto = np.zeros_like(price_veto)
    reason = np.zeros((shape[0], 3), np.int32)
    ids = np.asarray(tape.ids)
    frozen, streak = False, 0
    for d in range(1, shape[0]):
        valid = np.flatnonzero(trusted[d])
        order = valid[np.lexsort((ids[valid], amt[d, valid]))]
        group = order[:len(order) // 5]
        support = group[np.isfinite(change[d, group])]
        limits = np.where(market.regime_masks[0] |
                          (market.regime_masks[1] & (tape.dates[d] < "2020-08-24")), .095,
                          np.where(market.regime_masks[1] | market.regime_masks[2], .195, np.nan))
        lim = support[np.isfinite(limits[support])]
        denom[d] = [len(group), len(support), len(lim)]
        if len(support):
            micro[d] = np.mean(change[d, support] < -.03)
        if len(lim):
            down_limit[d] = np.mean(change[d, lim] <= -limits[lim])
        both = np.isfinite(micro[d]) and np.isfinite(down_limit[d])
        breached = (micro[d] >= .40) or (down_limit[d] >= .05)
        if breached:
            frozen, streak = True, 0
        elif frozen:
            streak = streak + 1 if both and micro[d] < .15 and down_limit[d] < .01 else 0
            if streak == 3:
                frozen = False
        crisis[d] = frozen
        if d >= 19:
            a, ret = amt[d-19:d+1], change[d-19:d+1]
            log_m[d] = np.log(np.where(np.isfinite(a).all(axis=0), np.nansum(a, axis=0) / 20., np.nan))
            vol[d] = np.where(np.isfinite(ret).all(axis=0), np.std(ret, axis=0, ddof=1), np.nan)
        if d >= DNA_START:
            raw_look = observed.raw_low[d-9:d+1]
            price_veto[d] = (observed.raw_close[d] < 1.35) | (raw_look < 1.15).any(axis=0)
            short = window_amount(amt, d, 5)
            long = window_amount(amt, d, 120)
            decline = div(close[d], close[d-5]) - 1
            cliff_veto[d] = (short < 12e6) | ((short < .25 * long) & (decline < -.15))
            reason[d] = [int(price_veto[d].sum()), int(cliff_veto[d].sum()), int(frozen)]
    return (log_m, vol, micro, down_limit, denom, crisis, price_veto, cliff_veto, reason, close, amt, change)


def old_peer_orthogonal(tape, market, d, amount, amp, own, pret):
    cutoff = d - 20
    regimes = d2.regimes_at(market.regime_masks, tape.dates[cutoff])
    _, _, groups, _ = d1.risk_groups(market.ids, regimes, amp, amount, np.isfinite(own))
    result = np.full_like(own, np.nan)
    for members in groups.values():
        leave = d2.centered(own[members])
        keep = np.isfinite(pret[members])
        if keep.sum() >= 21:
            subset = members[keep]
            result[subset], _, _ = d2.orthogonal(leave[keep], d2.centered(pret[subset]))
    return result


def pulses(amt):
    out = np.full_like(amt, np.nan)
    logs = np.log(amt)
    for stock in range(amt.shape[1]):
        value = logs[:, stock]
        med, mad, _ = act126.prior_robust(value)
        valid = np.isfinite(value) & np.isfinite(med) & np.isfinite(mad) & (mad > 0)
        out[valid, stock] = ((value[valid] - med[valid]) / (1.4826 * mad[valid])) > 2.
    return out


def block_mean(x):
    v = x.reshape(12, 21, x.shape[-1])
    avg, counts = d1.averages(v.swapaxes(0, 1), 15)
    valid = np.isfinite(avg)
    result, _ = d1.averages(avg, 8)
    return np.where(np.where(valid, counts, 0).sum(axis=0) >= 168, result, np.nan), avg


@dataclass
class Samples:
    X: np.ndarray
    entry: np.ndarray
    stock: np.ndarray
    event: np.ndarray
    strata: np.ndarray
    outcome: np.ndarray
    settlement: np.ndarray
    prediction: np.ndarray


def construct_samples(tape, market, days, observed_raw, bank, quotes, context):
    log_m, vol, micro, _, _, _, _, _, _, close, amt, _ = context
    high_range = np.where(market.trusted, tape.high - tape.low, np.nan)
    previous = np.vstack((np.full(tape.close.shape[1], np.nan), close[:-1]))
    day_amp = div(high_range, previous)
    shadow = np.where(market.trusted, d1.upper_shadow(tape), np.nan)
    clv = observed_raw[2]
    pulse = pulses(amt)
    next_exit = np.full_like(quotes.closing_state, -1, dtype=np.int32)
    next_closing = np.full(len(tape.ids), -1, dtype=np.int32)
    for i in range(len(tape.dates)-1, -1, -1):
        next_closing = np.where(quotes.closing_state[i] == paper.CLOSE_OK, i, next_closing)
        next_exit[i] = next_closing
    board = np.fromiter((act126.board_id(x) for x in tape.ids), dtype=np.int16, count=len(tape.ids))
    out, all_entry, all_stock, all_event, all_strata, all_outcomes, all_closed = [], [], [], [], [], [], []
    for e in range(DNA_START + 1, len(tape.dates)):
        d = e - 1
        day = tuple(days[event][e-DNA_START-1] for event in EVENTS)
        picks = tuple(np.sort(np.r_[c.veto, c.bottom]) for c in day)
        union = np.union1d(*picks)
        if not len(union):
            continue
        start, end = d - 271, d - 19
        sl = slice(start, end)
        intra = market.intra[sl]
        overnight = market.overnight[sl].copy()
        overnight[0] = np.nan
        daily_pret = div(close[end-1], close[start]) - 1
        peer_amount = np.mean(amt[end-20:end], axis=0)
        peer_amp = np.mean(day_amp[end-60:end], axis=0)
        intraday, means = block_mean(intra)
        night, _ = block_mean(overnight)
        intraday_orth = old_peer_orthogonal(tape, market, d, peer_amount, peer_amp, intraday, daily_pret)
        night_orth = old_peer_orthogonal(tape, market, d, peer_amount, peer_amp, night, daily_pret)
        own_intra = intra[:, union]
        std = np.where(np.isfinite(intraday[union]), np.nanstd(means[:, union], axis=0), np.nan)
        center = own_intra - np.nanmean(own_intra, axis=0)
        variance = np.nanmean(center ** 2, axis=0)
        skew = np.where(np.isfinite(own_intra).sum(axis=0) >= 168,
                        div(np.nanmean(center ** 3, axis=0), variance ** 1.5), np.nan)
        gap = np.isfinite(overnight[:, union]) & (overnight[:, union] >= .015)
        fade = div((gap & (market.intra[sl, union] < 0)).sum(axis=0),
                   (gap & np.isfinite(market.intra[sl, union])).sum(axis=0))
        log_window = np.log(amt[sl, union])
        up = masked_median(np.where(own_intra > 0, log_window, np.nan), 20)
        down = masked_median(np.where(own_intra < 0, log_window, np.nan), 20)
        amplitude = day_amp[sl, union].copy()
        amplitude[0] = np.nan
        activity = pulse[start+20:end, union]
        pulse_rate = np.where(np.isfinite(activity).sum(axis=0) >= 100, np.nanmean(activity, axis=0), np.nan)
        shadow_score, _, _ = d1.long_profile(shadow[:, union], d)
        matrix = np.column_stack((intraday_orth[union], night_orth[union], std, skew, fade,
                                  masked_median(clv[sl, union], 120),
                                  bank[0, d-DNA_START, union], bank[4, d-DNA_START, union],
                                  up-down, masked_median(amplitude, 120), pulse_rate, shadow_score,
                                  log_m[d, union], vol[d, union], np.zeros(len(union)), np.full(len(union), micro[d])))
        amt_bin, vol_bin, pret_bin = (act126.strata_bin(market.amount[e], 5),
                                     act126.strata_bin(vol[d], 3), act126.strata_bin(daily_pret, 3))
        match = (amt_bin >= 0) & (vol_bin >= 0) & (pret_bin >= 0)
        stratum = np.where(match, 45*board + 9*amt_bin + 3*vol_bin + pret_bin, -1)
        for i, indices in enumerate(picks):
            if not len(indices):
                continue
            subset = matrix[np.searchsorted(union, indices)]
            subset[:, 14] = 1 if i == 0 else 0
            settle = next_exit[e+paper.HOLD, indices] if e+paper.HOLD < len(tape.dates) else np.full(len(indices), -1)
            valid = (settle >= 0) & (quotes.opening_state[e, indices] == paper.OPEN_OK)
            settle = np.where(valid, settle, -1)
            y = np.where(valid, div(quotes.closes[np.maximum(0, settle), indices], quotes.opens[e, indices])
                         * (1-paper.FEES["40"][1])/(1+paper.FEES["40"][0]) - 1, np.nan)
            out.append(subset.astype(np.float32))
            all_entry.append(np.full(len(indices), e, np.int32))
            all_stock.append(indices)
            all_event.append(np.full(len(indices), i, np.int8))
            all_strata.append(stratum[indices])
            all_outcomes.append(y)
            all_closed.append(settle)
        if e % 120 == 0:
            print(f"ACT128_FEATURE_ENTRY={e}/{len(tape.dates)-1}", flush=True)
    x, e, i, event, strata, y, stop = (np.concatenate(items) for items in
        (out, all_entry, all_stock, all_event, all_strata, all_outcomes, all_closed))
    assert x.shape == (len(e), 16)
    return Samples(x, e, i, event, strata, y, stop, np.full((len(e), 2), np.nan))


def groups(keys, indices):
    """Preserve the existing total order inside each explicit key."""
    separate = np.flatnonzero(np.r_[True, keys[1:] != keys[:-1]]) if len(keys) else np.empty(0, int)
    return tuple(indices[lo:hi] for lo, hi in zip(separate, np.r_[separate[1:], len(keys)], strict=True)) if len(separate) else ()


def label_transform(sample, allowed):
    target = np.full(len(sample.entry), np.nan)
    idx = np.flatnonzero(allowed & np.isfinite(sample.outcome))
    key = sample.entry[idx] * 2 + sample.event[idx]
    for members in groups(key, idx):
        returns = sample.outcome[members]
        low, high = np.quantile(returns, (.01, .99))
        safe = np.clip(returns, low, high)
        target[members] = safe - safe.mean()
    return target


def array_sha(value, dtype=None):
    converted = np.asarray(value, dtype=dtype if dtype is not None else value.dtype)
    return sha256(np.ascontiguousarray(converted).tobytes()).hexdigest()


def atomic_bytes(path, raw):
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def model_checkpoint(fold, arm, train, target, test, detail, chosen):
    model_path = MODEL_FILES[2*fold + arm]
    meta_path = CHECKPOINT_FILES[2*fold + arm]
    recipe = {
        **detail,
        "model_arm": ARMS[2+arm],
        "ordered_features": list(FEATURES[chosen]),
        "source_sha256": detail["frozen_script_sha256"],
        "training_features_sha256": array_sha(train, "<f4"),
        "training_targets_sha256": array_sha(target, "<f8"),
        "test_features_sha256": array_sha(test, "<f4"),
        "parameters": PARAMETERS,
    }
    if model_path.exists() != meta_path.exists():
        raise ValueError("INCOMPLETE_MODEL_CHECKPOINT__PRESERVE_FOR_DIAGNOSIS")
    if model_path.exists():
        manifest = json.loads(meta_path.read_bytes())
        if manifest["recipe"] != recipe:
            raise ValueError("RETAINED_MODEL_INPUT_IDENTITY_CHANGED")
        raw = model_path.read_bytes()
        if len(raw) != manifest["bytes"] or sha256(raw).hexdigest() != manifest["sha256"]:
            raise ValueError("RETAINED_MODEL_BYTES_UNAUTHENTICATED")
        model = pickle.loads(raw)
        predicted = model.predict(test)
        if array_sha(predicted, "<f8") != manifest["oos_prediction_sha256"]:
            raise ValueError("CHECKPOINT_PREDICTION_PARITY_MISMATCH")
        return model, predicted, manifest, False
    model = HistGradientBoostingRegressor(**PARAMETERS)
    model.fit(train, target)
    if model.n_iter_ != PARAMETERS["max_iter"] or model.n_features_in_ != len(FEATURES[chosen]):
        raise ValueError("LOCKED_HGB_ITERATION_OR_FEATURE_COUNT_MISMATCH")
    predicted = model.predict(test)
    raw = pickle.dumps(model, protocol=5)
    restored = pickle.loads(raw)
    if not np.array_equal(predicted, restored.predict(test)):
        raise ValueError("FOLD_MODEL_EXACT_RELOAD_OOS_PREDICTION_MISMATCH")
    manifest = {"recipe": recipe, "name": model_path.name, "bytes": len(raw), "sha256": sha256(raw).hexdigest(),
                "oos_prediction_sha256": array_sha(predicted, "<f8"), "reload_predictions_exact": True,
                "n_iter": int(restored.n_iter_)}
    atomic_bytes(model_path, raw)
    atomic_bytes(meta_path, act126.canonical(manifest) + b"\n")
    return restored, predicted, manifest, True


def train_oos(sample, dates, first, prereg, plan_only=False):
    quarter = np.asarray([int(d[:4])*4 + (int(d[5:7])-1)//3 for d in dates])
    codes = np.unique(quarter[first:])
    if len(codes) != FOLDS:
        raise ValueError("PREDECLARED_16_QUARTERS_REQUIRED")
    selection = (slice(12, 16), slice(0, 16))
    models, details, manifests, new, reused = [], [], [], 0, 0
    for fold, code in enumerate(codes):
        window = np.flatnonzero(quarter == code)
        start, stop = window[0], window[-1]
        cutoff = start - EMBARGO
        allowed = (sample.entry - 1 <= cutoff) & (sample.settlement >= 0) & (sample.settlement <= cutoff)
        excluded_for_late = (sample.entry - 1 <= cutoff) & (sample.settlement > cutoff)
        target = label_transform(sample, allowed)
        train = np.flatnonzero(np.isfinite(target))
        test = np.flatnonzero((sample.entry >= start) & (sample.entry <= stop))
        if len(train) < 2*PARAMETERS["min_samples_leaf"] or not len(test):
            raise ValueError(f"FROZEN_FOLD_INSUFFICIENT_ROWS:{fold}:{len(train)}:{len(test)}")
        if np.any(sample.settlement[train] >= start) or np.intersect1d(train, test).size:
            raise ValueError("TRAIN_TEST_PURGE_BREACH")
        info = {"fold": fold, "quarter": f"{code//4}Q{code%4+1}",
                "test_entry_start": dates[start], "test_entry_end": dates[stop],
                "test_signal_start": dates[start-1], "test_signal_end": dates[stop-1],
                "training_signal_cutoff": dates[cutoff], "training_last_signal": dates[sample.entry[train].max()-1],
                "training_last_actual_settlement": dates[sample.settlement[train].max()],
                "pending_at_cutoff_excluded": int(excluded_for_late.sum()),
                "training_rows": len(train), "test_rows": len(test),
                "training_rows_by_event": [int(np.sum(sample.event[train] == event)) for event in (0, 1)],
                "test_rows_by_event": [int(np.sum(sample.event[test] == event)) for event in (0, 1)],
                "training_rows_with_deferred_exit": int(np.sum(sample.settlement[train] > sample.entry[train] + paper.HOLD)),
                "frozen_script_sha256": prereg["source"]["sha256"],
                "train_cutoff_index": int(cutoff), "first_test_entry_index": int(start)}
        details.append(info)
        models.append((test, None))
        if plan_only:
            continue
        for arm, chosen in enumerate(selection):
            model, predicted, manifest, fitted = model_checkpoint(
                fold, arm, sample.X[train, chosen], target[train], sample.X[test, chosen], info, chosen)
            sample.prediction[test, arm] = predicted
            if arm == 1:
                models[-1] = (test, model)
            manifests.append(manifest)
            new += int(fitted)
            reused += int(not fitted)
            with FIT_LOG.open("a", encoding="utf-8") as log:
                log.write(json.dumps({"fit_this_invocation": fitted, **manifest}, allow_nan=False) + "\n")
        print(f"ACT128_FOLD={fold+1}/{FOLDS} TRAIN={len(train)} TEST={len(test)}", flush=True)
    oos = sample.entry >= first
    if not plan_only and (not np.isfinite(sample.prediction[oos]).all() or np.isfinite(sample.prediction[~oos]).any()):
        raise ValueError("PREDICTION_COVERAGE_NOT_EXACTLY_OUT_OF_SAMPLE")
    return models, details, {"new_nonlinear_fits_this_invocation": new, "hash_verified_checkpoint_reloads": reused,
                             "unique_nonlinear_fold_arm_fits": len(manifests), "V1_2_FIT_CUMULATIVE": 291,
                             "V1_2_fit_this_run": 0, "model_manifest": manifests}


def account_choices(sample, market_days, first, dates, ids, context):
    crisis, price, cliff = context[5:8]
    choices = {}
    support = {}
    for event_no, event in enumerate(EVENTS):
        top, _ = paper.orders(market_days[event])
        chosen = {ARM_0: top, ARM_0_FUSE: [], ARM_1: [], ARM_2: [], ARM_2_FUSE: []}
        event_rows = np.flatnonzero((sample.entry >= first) & (sample.event == event_no))
        by_entry = {sample.entry[index[0]]: index for index in groups(sample.entry[event_rows], event_rows)}
        verify_aperture = []
        for offset, old in enumerate(top):
            e = first + offset
            d = e - 1
            allowed = lambda candidates: np.empty(0, int) if crisis[d] else candidates[~(price[d, candidates] | cliff[d, candidates])]
            chosen[ARM_0_FUSE].append(allowed(old))
            group = by_entry.get(e, np.empty(0, int))
            symbols = sample.stock[group]
            quota = len(group) // 5
            if quota != len(old):
                raise ValueError("ARM1_ARM2_FIXED_OOS_APERTURE_DRIFT")
            verify_aperture.append(quota)
            for col, arm in enumerate((ARM_1, ARM_2)):
                scores = sample.prediction[group, col]
                if not np.isfinite(scores).all():
                    raise ValueError("ACCOUNT_RANKING_PLANNED_ROW_NOT_SCORED")
                plan = symbols[np.lexsort((ids[symbols], -scores))[:quota]]
                chosen[arm].append(plan)
                if arm == ARM_2:
                    chosen[ARM_2_FUSE].append(allowed(plan))
        support[event] = {
            "known_d2a_common_recipient_stock_days": int(len(event_rows)),
            "arm0_arm1_arm2_pre_veto_quota": sum(verify_aperture),
            "oos_candidate_dates": len(by_entry),
            "null_count_each_feature": np.sum(~np.isfinite(sample.X[event_rows]), axis=0).tolist(),
            "opening_attempt_aperture_by_arm": {arm: sum(map(len, plans)) for arm, plans in chosen.items()},
            "market_wide_fuse_suppressed_entry_sessions": int(np.sum(crisis[first-1:len(dates)-1])),
        }
        choices[event] = {arm: tuple(plan) for arm, plan in chosen.items()}
    return choices, support


def resample_positions(dates_n, seed):
    full = (dates_n + BLOCK - 1)//BLOCK
    rng = np.random.Generator(np.random.PCG64(seed))
    starts = rng.integers(0, dates_n - BLOCK + 1, size=(BOOT_DRAWS, full))
    return (starts[:, :, None] + np.arange(BLOCK)).reshape(BOOT_DRAWS, -1)[:, :dates_n]


def interval(returns, draws):
    stat = returns[draws].mean(axis=1)
    return {"paired_calendar_sessions": len(returns), "mean_daily_return_diff": float(returns.mean()),
            "lower": float(np.quantile(stat, .025)), "upper": float(np.quantile(stat, .975)),
            "block_sessions": BLOCK, "repetitions": BOOT_DRAWS}


def maxdd_samples(returns, draws):
    path = (1. + returns[draws]).cumprod(axis=1)
    high = np.maximum.accumulate(np.maximum(path, 1.), axis=1)
    return np.min(path / high - 1, axis=1)


def paper_accounts(choices, baseline, quotes, dates, omissions, ids):
    draws = resample_positions(len(dates), SEEDS["bootstrap"])
    books, sensitivity = {}, {}
    for event, priority in choices.items():
        books[event], sensitivity[event] = {}, {}
        for fee, costs in paper.FEES.items():
            results = {arm: baseline[event][fee] if arm == ARM_0 else paper.run_account(rows, quotes, *costs)
                       for arm, rows in priority.items()}
            daily = {arm: paper.daily_returns(result.nav) for arm, result in results.items()}
            pair_keys = ((ARM_2, ARM_0), (ARM_2_FUSE, ARM_0), (ARM_2, ARM_1))
            spread = {a + " − " + b: daily[a] - daily[b] for a, b in pair_keys}
            ci = {n: interval(diff, draws) for n, diff in spread.items()}
            columns = [ARM_2 + " − " + ARM_0, ARM_2_FUSE + " − " + ARM_0]
            spa = act126.consistent_spa(np.column_stack(tuple(spread[k] for k in columns)))
            delta = maxdd_samples(daily[ARM_0_FUSE], draws) - maxdd_samples(daily[ARM_0], draws)
            drawdown = {"lower": float(np.quantile(delta, .025)), "upper": float(np.quantile(delta, .975)),
                        "block_sessions": BLOCK, "repetitions": BOOT_DRAWS}
            books[event][fee] = {"arms": {arm: paper.serialize_path(path, dates) for arm, path in results.items()},
                                 "inference": {"paired_daily_return_CI95": ci, "SPA_columns": columns,
                                               "Hansen_SPA": spa, "Arm_0_FUSE_MaxDD_gain_CI95": drawdown}}
            sensitivity[event][fee] = {}
            for arm, daily_choices in priority.items():
                stripped = tuple(np.asarray([i for i in row if (d, int(i)) not in omissions], dtype=int)
                                 for d, row in enumerate(daily_choices))
                claimed = sum(len(a) - len(b) for a, b in zip(daily_choices, stripped, strict=True))
                changed = paper.run_account(stripped, quotes, *costs)
                measured = paper.performance(changed, dates)
                base_measured = books[event][fee]["arms"][arm]["metrics"]
                sensitivity[event][fee][arm] = {"deleted_frozen_candidate_attempt_keys": claimed,
                                                 "metrics": measured,
                                                 "CAGR_difference": measured["CAGR"]-base_measured["CAGR"],
                                                 "MaxDD_difference": measured["MaxDD"]-base_measured["MaxDD"]}
    return books, sensitivity


def null_donors(sample, first, dates_n, rng):
    rows = np.flatnonzero(sample.entry >= first)
    permutation = np.broadcast_to(rows, (NULL_DRAWS, len(rows))).copy().astype(np.int32)
    located = np.full(len(sample.entry), -1, np.int32)
    located[rows] = np.arange(len(rows))
    groups_count = movable_blocks = potential = 0
    for start in range(first, dates_n, BLOCK):
        end = min(start + BLOCK, dates_n)
        current = rows[(sample.entry[rows] >= start) & (sample.entry[rows] < end)]
        if not len(current):
            continue
        names = np.unique(sample.stock[current])
        lookup = np.searchsorted(names, sample.stock[current])
        shape = (end-start, len(names))
        strata = np.full(shape, -1, np.int16)
        presence = np.zeros(shape, np.int16)
        event_rows = np.full((*shape, 2), -1, np.int32)
        pos = sample.entry[current] - start
        strata[pos, lookup] = sample.strata[current]
        np.bitwise_or.at(presence, (pos, lookup), 1 << sample.event[current])
        event_rows[pos, lookup, sample.event[current]] = current
        # Unknown strata remain attached to the original stock for this entire block.
        unknown = np.any((presence > 0) & (strata < 0), axis=0)
        allowed = np.flatnonzero(~unknown)
        candidates, _, _ = act126.block_groups(strata[:, allowed], presence[:, allowed])
        groups_count += len(candidates)
        if candidates:
            movable_blocks += 1
        for group in candidates:
            stocks = allowed[group]
            indexes = np.asarray(stocks)
            lattice = event_rows[:, indexes, :]
            dt, stock_pos, kind = np.where(lattice >= 0)
            recipient = lattice[dt, stock_pos, kind]
            possible = rng.permuted(np.broadcast_to(indexes, (NULL_DRAWS, len(stocks))), axis=1)
            donor = event_rows[dt, possible[:, stock_pos], kind]
            if np.any(donor < 0) or np.any(sample.strata[recipient] != sample.strata[donor]):
                raise ValueError("BLOCK_IDENTITY_NOT_STRATIFIED")
            permutation[:, located[recipient]] = donor
            potential += len(recipient)
    return rows, permutation, {"recipient_rows_with_any_possible_move": int(potential),
                               "exchangeable_groups": groups_count, "movable_calendar_blocks": movable_blocks}


def rank_payoff(pred, portfolio, sample, subsets):
    values = np.zeros((pred.shape[0], len(subsets)))
    n = np.zeros(len(subsets), dtype=int)
    pos = np.flatnonzero(np.isfinite(sample.outcome[portfolio]))
    day_event = sample.entry[portfolio[pos]] * 2 + sample.event[portfolio[pos]]
    for take in groups(day_event, pos):
        if len(take) < 2:
            continue
        event = sample.event[portfolio[take[0]]]
        ranks = rankdata(pred[:, take], method="average", axis=1)
        strategy = 2*(ranks-1)/(len(take)-1)-1
        strat_payoff = strategy @ sample.outcome[portfolio[take]]
        for i, target in enumerate(subsets):
            if target == event or target is None:
                values[:, i] += strat_payoff
                n[i] += len(take)
    return np.divide(values, n, out=np.full_like(values, np.nan), where=n>0), n


def permuted_predictions(sample, models, rows, permutation):
    slots = np.full(len(sample.entry), -1, dtype=np.int32)
    slots[rows] = np.arange(len(rows))
    result = np.full((len(permutation), len(rows)), np.nan)
    for recipients, model in models:
        block_pos = slots[recipients]
        if np.any(block_pos < 0):
            raise ValueError("IDENTITY_PREDICT_REQUIRES_OOS_MODEL")
        # Batch all draws for each held-out fold to avoid repeated estimator dispatch.
        for start in range(0, len(permutation), 20):
            end = min(start+20, len(permutation))
            shape = (end-start, len(recipients), len(FEATURES))
            work = np.broadcast_to(sample.X[recipients], shape).copy()
            work[:, :, :12] = sample.X[permutation[start:end, block_pos], :12]
            result[start:end, block_pos] = model.predict(work.reshape(-1, len(FEATURES))).reshape(shape[:2])
    if not np.isfinite(result).all():
        raise ValueError("IDENTITY_PREDICTION_MATRIX_INCOMPLETE")
    return result


def identity_test(sample, models, first, dates_n):
    rng = np.random.Generator(np.random.PCG64(SEEDS["identity"]))
    rows, permutation, support = null_donors(sample, first, dates_n, rng)
    pred = permuted_predictions(sample, models, rows, permutation)
    matrix = np.vstack((sample.prediction[rows, 1], pred))
    scores, n = rank_payoff(matrix, rows, sample, (0, 1, None))
    result = {"support": support, "repetitions": NULL_DRAWS, "seed": SEEDS["identity"],
              "block_sessions": BLOCK, "donor_matrix_sha256": array_sha(permutation, "<i4")}
    for k, name in enumerate((*EVENTS, "UNION")):
        chosen = np.ones(len(rows), bool) if k==2 else sample.event[rows] == k
        changed = (permutation[:, chosen] != rows[chosen]).sum(axis=1)
        meaningful = int(np.count_nonzero(np.abs(scores[1:, k] - scores[0, k]) > 1e-14))
        reference = float(scores[0, k]) if np.isfinite(scores[0, k]) else None
        tail = int(np.sum(scores[1:, k] >= scores[0, k] - 1e-14)) if reference is not None else NULL_DRAWS
        result[name] = {"p_ID": (1+tail)/(1+NULL_DRAWS), "true_prediction_rank_net_return": reference,
                        "null_prediction_rank_net_return": [float(x) if np.isfinite(x) else None for x in scores[1:, k]],
                        "null_median_prediction_rank_net_return": float(np.nanmedian(scores[1:, k])) if reference is not None else None,
                        "tail_count": tail, "paired_rows_for_rank_contribution": int(n[k]),
                        "mean_moved_recipients_per_draw": float(changed.mean()),
                        "draws_with_statistic_changes": meaningful,
                        "status": "MEASURED" if meaningful and reference is not None else "CANNOT_CONFIRM_NO_INFORMATIVE_MOVEMENT"}
    return result


def explain_importance(sample, models, first):
    indices = np.flatnonzero(sample.entry >= first)
    target = label_transform(sample, sample.entry >= first)[indices]
    measured = np.isfinite(target)
    actual = sample.prediction[indices, 1]
    base_loss = np.mean((actual[measured] - target[measured]) ** 2)
    if not np.isfinite(base_loss):
        raise ValueError("EXPLAIN_INSUFFICIENT_MATURED_LABELS")
    n = len(FEATURES)
    pairs = [(i, j) for i in range(n) for j in range(i+1, n)]
    singles = np.zeros(n)
    interactions = np.zeros(len(pairs))
    position = np.full(len(sample.entry), -1, dtype=int)
    position[indices] = np.arange(len(indices))
    rng = np.random.Generator(np.random.PCG64(SEEDS["explain"]))
    # Across both event contexts on a signal date so EVENT_TYPE can move.
    same_day = groups(sample.entry[indices], np.arange(len(indices)))
    for repeat in range(3):
        donor = np.broadcast_to(np.arange(len(indices)), (n, len(indices))).copy()
        for positions in same_day:
            donor[:, positions] = rng.permuted(np.broadcast_to(positions, (n, len(positions))), axis=1)
        sse = np.zeros(n+len(pairs))
        counters = measured.sum()
        for absolute, model in models:
            group = position[absolute]
            retained = measured[group]
            anchors = absolute[retained]
            recipient = group[retained]
            y = target[recipient]
            if not len(y):
                continue
            baseline_x = sample.X[anchors]
            altered = sample.X[indices[donor[:, recipient]], np.arange(n)[:, None]]
            for a, changes in enumerate((*((i,) for i in range(n)), *pairs)):
                packed = baseline_x.copy()
                for column in changes:
                    packed[:, column] = altered[column]
                residual = model.predict(packed) - y
                sse[a] += residual @ residual
        gain = sse/counters - base_loss
        singles += gain[:n]/3.
        interactions += (gain[n:] - np.asarray(tuple(gain[i]+gain[j] for i, j in pairs)))/3.
        print(f"ACT128_EXPLAIN_REPEAT={repeat+1}/3", flush=True)
    all_features = sorted(({"feature": FEATURES[i], "delta_MSE": float(value)} for i, value in enumerate(singles)),
                          key=lambda item: (-item["delta_MSE"], item["feature"]))
    all_pairs = sorted(({"features": [FEATURES[i], FEATURES[j]], "joint_minus_marginal_delta_MSE": float(value)}
                        for (i, j), value in zip(pairs, interactions, strict=True)),
                       key=lambda item: (-abs(item["joint_minus_marginal_delta_MSE"]), item["features"]))
    return {"base_oos_mse": float(base_loss), "evaluated_matured_labels": int(measured.sum()),
            "repeat_n": 3, "all16": all_features, "top10": all_features[:10],
            "all120_pairs": all_pairs, "top5_pairs": all_pairs[:5]}


def verdict(books, identity, baseline_parity):
    event = books["E_SURGE"]["40"]
    arms = event["arms"]
    baseline, challenger = arms[ARM_0]["metrics"], arms[ARM_2]["metrics"]
    inference = event["inference"]
    intervals = inference["paired_daily_return_CI95"]
    improvement = {key: (challenger[key] - baseline[key] if challenger[key] is not None and baseline[key] is not None
                         else None) for key in ("CAGR", "MaxDD", "Calmar", "Sharpe")}
    annual = {year: challenger["annual"][year]-baseline["annual"][year] for year in paper.YEARS}
    paired_performance = any(all(improvement[key] is not None and improvement[key] > 0 for key in both)
                             for both in (("Calmar", "Sharpe"), ("CAGR", "MaxDD")))
    rig = identity["E_SURGE"]
    gates = {"signed_ACT115_baseline_parity": baseline_parity, "whole_dna_identity_p_lt_05": rig["p_ID"] < .05 and rig["status"] == "MEASURED",
             "Arm2_significant_excess_over_Arm1": intervals[ARM_2 + " − " + ARM_1]["lower"] > 0,
             "Arm2_significant_excess_over_Arm0": intervals[ARM_2 + " − " + ARM_0]["lower"] > 0,
             "material_positive_performance_metric_pairs": paired_performance,
             "positive_Arm2_minus_Arm0_in_all_4_years": all(x > 0 for x in annual.values())}
    label = "NONLINEAR_DNA_BREAKTHROUGH_CONFIRMED" if all(gates.values()) else "NO_BREAKTHROUGH_OVER_V1_2"
    overlay = ("FUSE_RISK_OVERLAY_WORTH_KEEPING" if inference["Arm_0_FUSE_MaxDD_gain_CI95"]["lower"] > 0
               else "FUSE_RISK_OVERLAY_NOT_ESTABLISHED")
    return label, {"criteria": gates, "paired_performance_difference": improvement, "annual_net_excess": annual,
                   "risk_overlay_label": overlay}


def fixture_checks():
    # A late settled sibling must not affect the centered labels of its date/event.
    x = np.zeros((4, len(FEATURES)), dtype=np.float32)
    dummy = Samples(x, np.full(4, 9), np.arange(4), np.array([0, 0, 0, 1]),
                    np.zeros(4), np.array([.01, .03, 3., .40]), np.array([14, 14, 350, 14]), np.zeros((4, 2)))
    known = label_transform(dummy, dummy.settlement <= 14)
    assert np.allclose(known[[0, 1, 3]], [-.0098, .0098, 0], atol=1e-14)
    assert np.isnan(known[2])
    # Block matching must preserve both day and event, and unknown strata never move.
    d = np.array([15, 15, 15, 16, 16, 16])
    p = Samples(x[[0, 1, 2, 0, 1, 2]], d, np.tile(np.arange(3), 2), np.zeros(6, int),
                np.tile([0, 0, -1], 2), np.zeros(6), np.zeros(6, int), np.zeros((6, 2)))
    rows, moved, stats = null_donors(p, 15, 17, np.random.default_rng(4))
    assert np.array_equal(moved[:, 2], np.full(NULL_DRAWS, 2))
    assert np.array_equal(p.stock[moved[:, :2]], p.stock[moved[:, 3:5]])
    assert np.array_equal(p.entry[moved], np.broadcast_to(p.entry[rows], moved.shape))
    assert stats["recipient_rows_with_any_possible_move"] == 4
    logic = maxdd_samples(np.array([-.1, .2, -.1]), np.array([[0, 1, 2], [2, 1, 0]]))
    assert np.allclose(logic, [-.1, -.1])
    model = HistGradientBoostingRegressor(**PARAMETERS)
    candidate = np.arange(200, dtype=np.float32)[:, None]
    model.fit(candidate, np.sin(candidate[:, 0]))
    assert model.n_iter_ == 80
    restored = pickle.loads(pickle.dumps(model, protocol=5))
    assert np.array_equal(model.predict(candidate), restored.predict(candidate))
    return {"delayed_sibling_excluded_before_transform": True, "joint_identity_whole_block_and_unknown_fixed": True,
            "bootstrap_includes_initial_cash_peak": True, "synthetic_HGB_exact_80_reload": True,
            "synthetic_fit_this_invocation": 1, "historical_data_accessed": False}


def configuration(workers):
    return {"method": METHOD, "source": act126.fingerprint(HERE),
            "firmware": {"ACT115_engine_sha256": digest(Path(paper.__file__)),
                         "ACT127_feature_kernel_source_sha256": sha256(act127.NATIVE.encode()).hexdigest(),
                         "ACT126_source_sha256": digest(Path(act126.__file__)),
                         "frozen_bundle_sha256": act126.V1_BUNDLE},
            "version": {"python": sys.version.split()[0], "sklearn": sklearn_version, "numpy": np.__version__},
            "max_openmp_and_native_workers": workers,
            "baselines": {"ACT115_signed_summary_sha256": inherited.ACT115_SHA,
                          "ACT117_signed_evidence_sha256": act126.ORACLE_SHA},
            "primary_gate_predictors": [ARM_0, ARM_1, ARM_2]}


def sample_governance(sample, dates, first):
    mature = np.isfinite(sample.outcome)
    end_censored = sample.entry + paper.HOLD >= len(dates)
    present = {}
    for name, mask in (("pre_OOS", sample.entry < first), ("OOS", sample.entry >= first)):
        held = (sample.settlement > sample.entry + paper.HOLD) & mask & mature
        present[name] = {"event_rows": int(mask.sum()), "retained_settled_outcomes": int((mask & mature).sum()),
                         "exact_deferred_exit_rows": int(held.sum()),
                         "including_final_right_edge_entry_rows": int((mask & end_censored).sum()),
                         "open_unfillable_or_unsettled_all": int((mask & ~mature).sum()),
                         "longest_deferral_exchange_sessions": int((sample.settlement[held] - sample.entry[held] - paper.HOLD).max())
                         if held.any() else None}
    return present


def summarize_market_context(context, first, dates):
    micro, down_limit, denom, crisis, _, _, reason = context[2:9]
    window = slice(first-1, len(dates)-1)
    freezes = np.flatnonzero(crisis[window]) + first-1
    return {"fuse_crisis_signal_dates": [dates[d] for d in freezes], "number_crisis_signal_dates": len(freezes),
            "down3_ratio_max": float(np.nanmax(micro[window])), "approx_down_limit_rate_max": float(np.nanmax(down_limit[window])),
            "quintile_member_stock_dates": int(denom[window, 0].sum()),
            "down3_known_stock_dates": int(denom[window, 1].sum()),
            "down_limit_proxy_known_stock_dates": int(denom[window, 2].sum()),
            "raw_price_veto_stock_dates": int(reason[window, 0].sum()),
            "amount_decline_veto_stock_dates": int(reason[window, 1].sum()),
            "PIT_ST_status_confirmed": False}


def research(pre, workers):
    started = monotonic()
    _, kernel = act127.compile_kernel()
    signed = json.loads(inherited.signed_bytes(act126.ACT115, inherited.ACT115_SHA, 4_971_303))
    prereg_hash = digest(PREREG)
    approved_roster_sha = digest(POOL)
    # XGBoost, GPU, external stores and new data collection are unreachable here.
    act127.WORKERS = workers
    act126.WORKERS = workers
    tape, opening, raw, first, oracle, io, capture, fence = signed_read()
    dates, ids = tape.dates, np.asarray(tape.ids)
    if (dates[0], dates[first], dates[-1], len(dates), len(ids)) != (LOWER, OOS_FIRST, UPPER, 1358, 3875):
        raise ValueError("EXACT_FROZEN_HISTORY_RANGE_OR_ROSTER_DRIFT")
    market, full_days, candidate_counts = plan_sets(tape, opening, first)
    market_days = {event: full_days[event][first-DNA_START-1:] for event in EVENTS}
    raw_quotes = paper.execution_quotes(tape, market, 0)
    quotes = paper.Quotes(raw_quotes.opens[first:], raw_quotes.closes[first:],
                          raw_quotes.opening_state[first:], raw_quotes.closing_state[first:])
    baseline, parity = compare_baseline(market_days, quotes, dates[first:], signed)
    prefit = monotonic() - started
    context = window_ratio_masks(tape, market, capture)
    bank, native_checks = act127.features(tape, capture, DNA_START, kernel)
    samples = construct_samples(tape, market, full_days, raw, bank, raw_quotes, context)
    del bank, raw
    models, folds, fit = train_oos(samples, dates, first, pre)
    fit["synthetic_fit_preflight_only"] = 1
    choices, support = account_choices(samples, market_days, first, dates, ids, context)
    six = [(d["buy_session"], d["security_id"]) for d in oracle["P1_03"]["deferred_lots"]]
    if len(six) != 6 or len(set(six)) != 6:
        raise ValueError("ACT117_FROZEN_SIX_OMISSION_KEYS_DRIFT")
    id_dict = {symbol: i for i, symbol in enumerate(ids)}
    omissions = {(dates.index(day)-first, id_dict[symbol]) for day, symbol in six}
    books, sensitivity = paper_accounts(choices, baseline, quotes, dates[first:], omissions, ids)
    identity = identity_test(samples, models, first, len(dates))
    importance = explain_importance(samples, models, first)
    label, decisions = verdict(books, identity, parity["gate_rounded_primary"])
    current = fence.ledger()
    valid_io = (io["real_2024_plus_decoded_bytes"] == io["pre_domain_numeric_bytes"] == current["minute_read"] ==
                current["outside_allowlist_successful_opens"] == current["unexpected_open_attempts_denied"] == 0)
    if not valid_io:
        raise ValueError("FINAL_ACT128_DOMAIN_ISOLATION_INVARIANT")
    result = {"status": "DEVELOPMENT_EXPERIMENT_COMPLETE", "adjudication": label, "decision": decisions,
              "governance": {**PREOUT, "real_2024_plus_decoded_bytes": 0, "pre_domain_numeric_bytes": 0,
                             "disabled_supplemental_ledger_contact": False, "buy_gate_updated": False,
                             "production_allowed": False, "fits_separate_nonlinear_experiment": 32},
              "baseline_parity": parity, "folds": folds, "fit": fit, "books": books, "identity": identity,
              "importance": importance, "sensitivity": {"six_frozen_session_code_keys": six, "books": sensitivity},
              "source_identity": pre["source"], "frozen_method": METHOD,
              "runtime": {"seconds": monotonic()-started, "arm0_read_and_replay_seconds": prefit,
                          "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss, "workers": workers, **pre["version"]},
              "receipts": {"approved_roster_sha256": approved_roster_sha, "preregistration_sha256": prereg_hash,
                           "read_fence": current, "strict_numeric_decoder": io, "native_feature_checks": native_checks},
              "candidate_coverage": {"frozen_tapes_coverage": candidate_counts, "account_arm_eligibility": support},
              "actual_outcome_support": sample_governance(samples, dates, first),
              "context_coverage": summarize_market_context(context, first, dates),
              "oos_session_count": len(dates)-first, "test_account_sessions": list(dates[first:])}
    save(OUT, result)
    primary = "40"
    print("ACT128_FINISHED", json.dumps({"adjudication": label, "primary_Arm0_parity": parity["gate_rounded_primary"],
          "p_ID": identity["E_SURGE"]["p_ID"],
          "primary_metrics": {arm: {metric: books["E_SURGE"][primary]["arms"][arm]["metrics"][metric]
                                    for metric in ("CAGR", "MaxDD", "Sharpe")}
                              for arm in (ARM_0, ARM_2, ARM_2_FUSE)},
          "nonlinear_fits": fit["unique_nonlinear_fold_arm_fits"]}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--workers", type=int, default=10)
    args = parser.parse_args()
    if not 1 <= args.workers <= 14:
        parser.error("worker cap must be within 1..14")
    warnings.filterwarnings("ignore", category=RuntimeWarning)
    with threadpool_limits(limits=args.workers, user_api="openmp"):
        with threadpool_limits(limits=min(args.workers, 3), user_api="blas"):
            if args.self_test:
                print(json.dumps(fixture_checks(), ensure_ascii=False))
                return
            current = configuration(args.workers)
            if args.freeze:
                save(PREREG, current)
                print("ACT128_PREREGISTRATION_LOCKED", digest(PREREG), flush=True)
                return
            if current != json.loads(PREREG.read_bytes()):
                raise ValueError("PREREGISTRATION_OR_SOURCE_DRIFT")
            for path in (OUT, IO, PREARM):
                if path.exists():
                    raise ValueError("ACT128_EXISTING_RUN_EVIDENCE_REQUIRES_CONTROLLER_CHECKPOINT_SCOPE")
            MODEL_ROOT.mkdir(mode=0o700, exist_ok=True)
            fixture_checks()
            research(current, args.workers)


if __name__ == "__main__":
    main()
