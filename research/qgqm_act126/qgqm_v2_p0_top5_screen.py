"""ACT-126 single preregistered V2 development screen, never an order or live-data entry."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from statistics import NormalDist
import sys
from time import monotonic
import warnings

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view as windows
from scipy.stats import rankdata

from research.qgqm_act114 import engine as v114
from research.qgqm_act117 import replay as prior
from research.qgqm_act121 import qgqm_v1_2_forward_settlement as frozen_settlement
from research.qgqm_act124 import qgqm_v1_2_runtime_sop_runner as source_guard

TASK = Path(__file__).parents[3]
CTRL = TASK / "controller"
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
ACT115 = ARCHIVE / "ACT115_QGQM_D2A_PAPER_ACCOUNT_20261202/deliverables/ACT115_QGQM_D2A_PAPER_ACCOUNT_SUMMARY_20261202.json"
ORACLE = ARCHIVE / "ACT117_QGQM_V1_P0_REPAIR_20261203/controller/writer_evidence.json"
ORACLE_SHA = "59c3c4e004c141b2a6386aa17295635b11a6db4a796cb93e381be7f85afe528c"
HERE = Path(__file__).resolve()
NAMES = ("GAP-RM-EB", "GAP×OC-COUPLING", "WICK-LOCATION", "AOI-OC", "DORMANCY-PULSE")
CENSOR = (None, .045, .095, .195)
CENSOR_KEYS = ("none", "4.5%", "9.5%", "19.5%")
COHORTS = ("LOW_AMOUNT_EVENTS", "E_SURGE", "E_PULLBACK", "LOW_AMOUNT")
LAGS = (60, 120, 252, 500)
BLOCK, PERMS, BOOTSTRAPS = 20, 199, 1999
RNG_ID, RNG_SPA = 126_1204, 126_2204
Q, ORTH_TOL, D3_MAX, DSR_CUTOFF = .05, 1e-10, .80, .95
MIN_ROLL, VOLUME_SCALE_EPS = 12, 1e-18
FIRST, LAST = "2018-06-01", "2023-12-29"
FIRST_EVAL = "2020-01-02"
V1_BUNDLE = "6c8882c925b035dc9719b127db308f495273e143ba98e6935fcc3ffb1f1c35b4"
WORKERS = min(12, max(1, (os.cpu_count() or 4) - 3))
PRE_PATH = CTRL / "writer_preregistered.json"
EVIDENCE_PATH = CTRL / "writer_evidence.json"
IO_PATH = CTRL / "writer_audited_io.json"
FEATURE_PATH = CTRL / "writer_feature_checkpoint.json"

RULES = {
    "scope": [FIRST, LAST], "evaluation_start": FIRST_EVAL, "hypotheses": list(NAMES),
    "preregistered_primary_tests": 5, "grid_sweep": False, "FIT_V1_2_CUMULATIVE": 291,
    "historical_window": "[d-271,d-20] inclusive (252 exchange positions); first 20 outputs missing; no ffill; candidate rows require positive finite amount and valid traded candle",
    "affine_factor_base": "identity before admitted in-domain factors, no numeric pre-domain coefficients",
    "raw_candles": "raw TDX O,H,L,C retained only as in-memory derived gap/OC/CLV and one-price proxy after signed archive/native merge; H=L masks intraday path outputs",
    "realized_vol": "population SD of 60 consecutive trusted HFQ C/C[-1]-1 values through d-1",
    "gap_rm": "raw gap requires actual prior exchange close; 12+ valid gaps over previous 20 positions inside window, linear prior abs-gap q80, strict > max(2*1.4826*MAD, q80); first possible event at window+20 using at most 19 known prior in-window gaps (never use gap at W[0]). HFQ sign(g)*(C[t+3]/C[t]-1) inside window, >=3 observations; Normal-Normal empirical Bayes by frozen LOW_AMOUNT flag and realized-vol tertile, same-day group>=3, unweighted moments tau²=max(0, var(group sample means)-mean(within/N)).",
    "gap_coupling": "pairwise-valid within-stock Spearman(raw gap, raw OC), >=80",
    "wick": "median raw CLV, H>L, >=120",
    "aoi": "median up minus down log(1e-18+abs(raw OC)/amount CNY), >=20 per side; paired AONLY median -log(CNY amount) up-minus-down; same outcome support in AOI raw, AONLY-only and PRESS-with-AONLY comparisons",
    "pulse": "log CNY amount; preceding 20 exchange positions >=12 valid, robust z strict>2; nonzero MAD; adjacent valid pair Pearson pulse autocorrelation >=100",
    "orthogonality": {"method": "exact PRESS LOO on intercept PRET frozen D2A_ORTHO (plus AONLY for controlled AOI); exact in-sample fit is only intermediate", "max_raw_pearson_both_lt": ORTH_TOL, "weighted_check": "common PRESS (1-h) leverage weights for exact score equations", "d3_veto": "daily abs Pearson with exact ACT114 D3_VOL_ASYM_ORTHO median <0.80"},
    "match": {"daily": "lag20 amount quintile, lag60 close volatility tertile, PRET tertile, ID board (main SH, main SZ, ChiNext, STAR, other); equal values in same empirical rank bin; frozen LOW_AMOUNT is separate ACT117 regime amount tercile", "block": BLOCK, "rule": "one whole-block bijection in identical daily stratum and joint candidate support trajectories; undefined stratum cannot contribute; final partial block retained; no coarsening", "repeats": PERMS, "rng_base": RNG_ID},
    "identity": "untrained ascending full eligible cross-section centered rank weight [-1,1], dot with fixed stock/day HFQ net return, mean over all selected stock-days; 1+(perm>=true) /200, inclusive tie; primary LOW_AMOUNT union of frozen E_SURGE and E_PULLBACK. Other cohorts and all censorship arms diagnostic. No-discordance null p=1 with reported effective swaps.",
    "censor": "no-drop, then remove observation if one-price raw H=L and abs(raw close/adjacent raw prior close-1) >= 4.5%, 9.5%, or 19.5% on label as-of d-1, entry d or fixed exit d+5",
    "outcome": "trusted prior close and observed HFQ open at d, trusted close at d+5, buy 10bp sell 30bp. Frozen directional upper opening proxy, trusted adjacent prior close, mapped regime and observed HFQ open required; at fixed due reject missing close and one-price down relative to preceding last trusted mark. These are net research proxies, no deferred quote or out-of-domain use.",
    "persistence": {"lags": list(LAGS), "estimator": "mean daily Spearman exact jointly known support n>=5; analytical matched-block permutation expectation with additionally identical lag-availability trajectory", "half_life": "first observed lag below half own Persistence_60, otherwise unidentified; no extrapolation"},
    "bh_e_bh": {"q": Q, "e_calibrator": "100*I(p<=.01); exact rank p within exchangeability hypothesis"},
    "spa": {"benchmark": "frozen PRET and D2A score summed equal daily percentile weights", "challenger": "same plus candidate equal percentile rank, top floor(N/5) as-of eligible event LOW_AMOUNT, independently pre-rank both fixed portfolios before opening. Frozen known unfillable openings cash only for those selected IDs, any other missing or blocked scheduled exit censors the paired day without refill. Shared complete days across five, sub-five cash for both. Full exchange time axis retained; HAC and block means use complete-case influence with exact edge centering.", "block": BLOCK, "replicates": BOOTSTRAPS, "rng": RNG_SPA, "method": "Hansen consistent recenter, one-sided studentized max, fixed Bartlett HAC lag19, noncircular full 20-session draws and common partial final draw; exact expected edge-mean centering"},
    "dsr": {"trials": 5, "unit": "nonannualized daily matched incremental net returns; complete nonoverlapping 20-session calendar blocks use means of defined shared matched days with missing counts disclosed", "probability_gte": DSR_CUTOFF},
    "gates": [
        "PRESS raw corr all defined dates within tolerance, weighted check, historical D3 collinearity below threshold",
        "persistence positive and real exceeds matched expectation at every registered lag",
        "primary true>median and p<=.05, movable support >0, positive primary uplift in all censor arms",
        "LOW_AMOUNT standalone p<=.05 and positive uplift; AOI additionally controlled p<=.05 and controlled uplift exceeds AONLY",
        "BH and e-BH both on exactly five no-drop primary hypotheses",
        "joint Hansen SPA p<=.05 and adjusted species p<=.05",
        "20-session block DSR >= .95"
    ],
    "stop": ">=2 measured failing gates ELIMINATED_TWO_STRIKES; any failure or unconfirmed means no advancement; no threshold rescue.",
}


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def obj_sha(obj):
    return sha256(canonical(obj)).hexdigest()


def valid_divide(a, b):
    valid = np.isfinite(a) & np.isfinite(b) & (b > 0)
    return np.divide(a, b, out=np.full(np.broadcast_shapes(np.shape(a), np.shape(b)), np.nan), where=valid)


def ratio_change(x):
    out = np.full_like(x, np.nan)
    out[1:] = valid_divide(x[1:], x[:-1]) - 1
    return out


def fingerprint(path):
    b = path.read_bytes()
    return {"sha256": sha256(b).hexdigest(), "bytes": len(b)}


class StrictFactors(prior.audited_io.DecodeFence):
    """Compose approved numeric fencing and lexical lower-bound pruning."""

    def __init__(self, dates, members):
        super().__init__(dates, members)
        self.first = dates[0].encode()

    def loads_factor(self, raw):
        keys = prior.local_daily.EX_DATE.findall(raw)
        if len(keys) == 1 and keys[0] < self.first:
            self.counters["pre_domain_decode_attempts_blocked"] += 1
            raise PermissionError("HFQ_PRE_DOMAIN_REJECTED_BEFORE_NUMERIC_LOAD")
        return super().loads_factor(raw)

    @contextmanager
    def strict(self):
        local = prior.local_daily
        with self.installed():
            reader = local.rehab_prefix

            def bounded(raw, symbol, declared, ledger):
                # The metadata/source hash was authenticated before deriving
                # this lexical view. Keep the signed record count and dates.
                dates, skip = [], []
                for match in local.JSON_LEAF.finditer(raw):
                    date_match = local.EX_DATE.search(match.group())
                    if date_match is None:
                        continue
                    key = date_match[1]
                    text = key.decode("ascii")
                    if date.fromisoformat(text).isoformat() != text:
                        raise ValueError("NONCANONICAL_SIGNED_FACTOR_DATE")
                    dates.append(key)
                    if key < self.first:
                        skip.append(match.span())
                inside = [key for key in dates if self.first <= key <= self.cutoff_header]
                if len(dates) != declared or len(set(inside)) != len(inside):
                    raise ValueError("SIGNED_FACTOR_HEADER_COUNT_OR_DUPLICATE")
                if not skip:
                    return reader(raw, symbol, declared, ledger)
                left, slices = 0, []
                for lo, hi in skip:
                    slices.append(raw[left:lo])
                    left = hi
                slices.append(raw[left:])
                ledger["rehab_pre_domain_rows_skipped_before_value_decode"] += len(skip)
                return reader(b"".join(slices), symbol, declared - len(skip), ledger)

            local.rehab_prefix = bounded
            try:
                yield
            finally:
                local.rehab_prefix = reader


class RawObserver:
    """Observe authenticated merged in-domain candles without a second decode."""

    def __init__(self, dates, ids):
        self.values = np.full((4, len(dates), len(ids)), np.nan)
        self.ids = ids
        self.pending, self.col = None, 0

    @contextmanager
    def bound(self):
        local = prior.local_daily
        record_fn, rehab_fn = local.raw_day_records, local._rehab_state

        def record(raw, keys, ledger):
            parsed = record_fn(raw, keys, ledger)
            if self.pending is None:
                self.pending = parsed
            return parsed

        def rehab(code, sources, roots, ledger):
            if self.pending is None or self.ids[self.col] != code:
                raise ValueError("RAW_OBSERVER_READER_SEQUENCE")
            results = rehab_fn(code, sources, roots, ledger)
            if self.pending and results[0] is not None:
                rows = np.fromiter(self.pending, dtype=int, count=len(self.pending))
                candles = np.array(tuple(self.pending.values()), dtype=float)
                o, h, l, c, _, v = candles.T
                valid = (l > 0) & (l <= np.minimum(o, c)) & (np.maximum(o, c) <= h) & (v > 0)
                path = valid & (h > l)
                prev = np.full(self.values.shape[1], np.nan)
                prev[rows[valid]] = c[valid]
                before = np.r_[np.nan, prev[:-1]][rows]
                dest = self.values[:, :, self.col]
                dest[0, rows[path]] = valid_divide(o[path], before[path]) - 1
                dest[1, rows[path]] = c[path] / o[path] - 1
                dest[2, rows[path]] = (2 * c[path] - h[path] - l[path]) / (h[path] - l[path])
                one = valid & (h == l)
                dest[3, rows[one]] = valid_divide(c[one], before[one]) - 1
            self.col += 1
            self.pending = None
            return results

        local.raw_day_records, local._rehab_state = record, rehab
        try:
            yield
        finally:
            local.raw_day_records, local._rehab_state = record_fn, rehab_fn


def read_historical():
    """Reuse authenticated signed reader, with two-sided actual numeric fencing."""
    source_guard.verify_bundle(HERE.parents[1])
    prior.prewarm()
    reads = {p: "signed_source_metadata" for p in prior.FROZEN_LOCAL}
    reads.update({prior.POOL: "signed_pool", ACT115: "signed_act115_summary", prior.CALENDAR: "signed_calendar_projection",
                  ORACLE: "signed_act117_evidence", Path(prior.radar.__file__).resolve(): "frozen_act117_source",
                  PRE_PATH: "locked_preregistration", HERE: "act126_source"})
    for p in (HERE.parents[1] / "qgqm_act121").glob("qgqm_v1_2_*.py"):
        reads[p.resolve()] = "frozen_v1_2_source"
    fence = prior.audited_io.OpenFence(reads, (EVIDENCE_PATH, IO_PATH, FEATURE_PATH))
    fence.verify_probe(TASK / "temp_cache/act126_forbidden_synthetic_probe.bin")
    ids, dates = prior.allowed_roster(), prior.allowed_calendar()
    if (dates[0], dates[-1]) != (FIRST, LAST):
        raise ValueError("HISTORICAL_RANGE_DRIFT")
    signed = json.loads(prior.signed_bytes(ACT115, prior.ACT115_SHA, 4_971_303))
    oracle = json.loads(prior.signed_bytes(ORACLE, ORACLE_SHA))
    first = dates.index(FIRST_EVAL)
    if tuple(oracle["prefix_parity"]["daily_fingerprints"]) != dates[first:] or tuple(signed["account_dates"]) != dates[first:]:
        raise ValueError("HISTORICAL_SESSION_ALIGNMENT_DRIFT")
    fence.add_inputs(prior.resolve_inputs(ids))
    decoder = StrictFactors(dates, map(prior.local_daily._member_path, ids))
    probe = decoder.probe()
    try:
        decoder.loads_factor(b'{"ex_div_date":"2018-05-31","backward_adj_factorA":7}')
    except PermissionError as exp:
        if str(exp) != "HFQ_PRE_DOMAIN_REJECTED_BEFORE_NUMERIC_LOAD":
            raise
        probe["pre_domain_factor_blocked"] = decoder.counters.pop("pre_domain_decode_attempts_blocked")
    else:
        raise ValueError("MISSING_NUMERIC_LOWER_FENCE")
    audit = {"rehab_pre_domain_rows_skipped_before_value_decode": 0}
    observer = RawObserver(dates, ids)
    with decoder.strict(), observer.bound():
        tape, opening = prior.old_radar.read_with_opening_view(
            dates, ids, (None,) * len(ids), prior.AUTHORITY, prior.CONFIG, (prior.REHAB_ROOT,), audit,
            lambda n, total, _: print(f"ACT126_SIGNED_READER={n}/{total}", flush=True),
        )
    if observer.col != len(ids) or observer.pending is not None or decoder.counters["pre_domain_decode_attempts_blocked"]:
        raise ValueError("ACT126_OBSERVER_OR_FACTOR_FENCE")
    inherited = signed["provenance"]["local_daily"]
    exact = ("history_authority", "archive_zip", "archive_primary_members", "source_config", "rehab_checkpoints",
             "selected_member_fingerprints", "daily_numeric_records_decoded", "predecode_noncalendar_records_skipped",
             "rehab_later_rows_skipped_before_value_decode")
    if any(audit[k] != inherited[k] for k in exact):
        raise ValueError("SIGNED_READER_INVARIANT_CHANGED")
    ledger = decoder.ledger(audit, fence.ledger(), probe)
    ledger.update(rehab_pre_domain_rows_skipped_before_value_decode=audit.get("rehab_pre_domain_rows_skipped_before_value_decode", 0),
                  pre_domain_numeric_bytes=0, real_2024_plus_decoded_bytes=0, signed_input_member_and_metadata_match=True,
                  factor_binding="signed raw response per source; lower/upper date headers only outside scope; no pre-domain rebasing coefficients used",
                  factor_fingerprint_in_domain=audit["selected_rehab_fingerprints"], hfq_coverage=audit["coverage"],
                  source_bundle_sha256=V1_BUNDLE)
    if not ledger["strict_2024_plus_zero_decode_pass"] or ledger["real_file_open_ledger"]["outside_allowlist_successful_opens"]:
        raise ValueError("OPEN_OR_DECODE_FENCE_FAILED")
    prior.write(IO_PATH, ledger)
    shape = tape.close.shape
    if observer.values.shape != (4, *shape):
        raise ValueError("SIGNED_RAW_PROJECTION_SHAPE")
    trusted = (tape.state == prior.TRADE) & np.isfinite(tape.amount) & (tape.amount > 0)
    adjacent = trusted.copy()
    adjacent[1:] &= trusted[:-1]
    adjacent[0] = False
    observer.values[0, ~adjacent] = np.nan
    observer.values[3, ~adjacent] = np.nan
    observer.values[1:3] = np.where(trusted, observer.values[1:3], np.nan)
    print("ACT126_SIGNED_IO_ZERO_OUTSIDE_DOMAIN", flush=True)
    return tape, opening, observer.values, first, oracle, ledger


def prior_robust(x, *, quantile=False):
    """At t return robust stats of the 20 preceding exchange positions."""
    prior20 = windows(x, 20)[:-1]
    valid = np.isfinite(prior20).sum(axis=1)
    med = np.nanmedian(prior20, axis=1)
    mad = 1.4826 * np.nanmedian(np.abs(prior20 - med[:, None]), axis=1)
    cutoff = None
    if quantile:
        absolute = np.sort(np.abs(prior20), axis=1)
        q_index = .8 * np.maximum(valid - 1, 0)
        lower = np.floor(q_index).astype(int)
        upper = np.ceil(q_index).astype(int)
        arr = np.arange(len(prior20))
        delta = q_index - lower
        cutoff = (1 - delta) * absolute[arr, lower] + delta * absolute[arr, upper]
        cutoff = np.pad(np.where(valid >= MIN_ROLL, cutoff, np.nan), (20, 0), constant_values=np.nan)
    return (np.pad(np.where(valid >= MIN_ROLL, med, np.nan), (20, 0), constant_values=np.nan),
            np.pad(np.where(valid >= MIN_ROLL, mad, np.nan), (20, 0), constant_values=np.nan), cutoff)


def row_corr(a, b, good, minimum):
    """Rowwise Pearson on exact pairwise common support."""
    aa, bb = np.where(good, a, 0.), np.where(good, b, 0.)
    count = good.sum(axis=1)
    n = np.maximum(count, 1)
    a_sum, b_sum = aa.sum(axis=1), bb.sum(axis=1)
    xy = (aa * bb).sum(axis=1) - a_sum * b_sum / n
    xx = (aa * aa).sum(axis=1) - a_sum * a_sum / n
    yy = (bb * bb).sum(axis=1) - b_sum * b_sum / n
    both_vary = (xx > 1e-12) & (yy > 1e-12) & (count >= minimum)
    scale = np.sqrt(np.maximum(xx, 0) * np.maximum(yy, 0))
    out = np.divide(xy, scale, out=np.full(count.shape, np.nan), where=both_vary)
    return np.clip(out, -1, 1)


def stock_features(gap, oc, clv, close, amt_thousand, starts, days):
    """Compute all five features for one stock with no out-of-window source."""
    _, mad_gap, q_gap = prior_robust(gap, quantile=True)
    event = np.abs(gap) > np.maximum(2 * mad_gap, q_gap)
    response = np.full_like(gap, np.nan)
    response[:-3] = np.sign(gap[:-3]) * (valid_divide(close[3:], close[:-3]) - 1)
    good = event & np.isfinite(response)
    # A gap at W[0] would need C immediately before W, so do not let it
    # contribute even to the first local-scale observation inside W.
    left = starts + 21
    valid_events = windows(good, 228)[left]
    event_returns = np.where(valid_events, windows(response, 228)[left], 0.)
    n = valid_events.sum(axis=1)
    sums = event_returns.sum(axis=1)
    sqs = (event_returns * event_returns).sum(axis=1)
    at = starts + 20
    first_local = windows(gap, 19)[starts + 1]
    valid_first = np.isfinite(first_local).sum(axis=1)
    med_first = np.nanmedian(first_local, axis=1)
    mad_first = 1.4826 * np.nanmedian(np.abs(first_local - med_first[:, None]), axis=1)
    sorted_first = np.sort(np.abs(first_local), axis=1)
    point = .8 * np.maximum(valid_first - 1, 0)
    floor, ceil = np.floor(point).astype(int), np.ceil(point).astype(int)
    loc = np.arange(len(first_local))
    q_first = (1 - (point-floor)) * sorted_first[loc, floor] + (point-floor) * sorted_first[loc, ceil]
    event_first = ((valid_first >= MIN_ROLL) & (np.abs(gap[at]) > np.maximum(2 * mad_first, q_first))
                   & np.isfinite(response[at]))
    y0 = np.where(event_first, response[at], 0.)
    n += event_first
    sums += y0
    sqs += y0 * y0
    denominator = np.maximum(n, 1)
    avg = np.where(n >= 3, sums / denominator, np.nan)
    sample_noise = np.where(n >= 3, np.maximum(0., (sqs - sums * sums / denominator))
                            / np.maximum(n - 1, 1) / denominator, np.nan)

    length, cut = 232, starts + 20
    gwin, owin = windows(gap, length)[cut], windows(oc, length)[cut]
    valid_oc = np.isfinite(gwin) & np.isfinite(owin)
    gr = rankdata(np.where(valid_oc, gwin, np.nan), axis=1, nan_policy="omit")
    rr = rankdata(np.where(valid_oc, owin, np.nan), axis=1, nan_policy="omit")
    coupling = row_corr(gr, rr, valid_oc, 80)
    cwin = windows(clv, length)[cut]
    wick = np.where(np.isfinite(cwin).sum(axis=1) >= 120, np.nanmedian(cwin, axis=1), np.nan)

    amount_cny = amt_thousand * 1_000.
    amount_log = np.log(np.where(amount_cny > 0, amount_cny, np.nan))
    oo = np.isfinite(oc) & np.isfinite(amount_log)
    signed_up, signed_down = oo & (oc > 0), oo & (oc < 0)
    impact = np.log(VOLUME_SCALE_EPS + valid_divide(np.abs(oc), amount_cny))
    up, down = windows(signed_up, length)[cut], windows(signed_down, length)[cut]
    au, ad = windows(impact, length)[cut], windows(-amount_log, length)[cut]
    sides = (up.sum(axis=1) >= 20) & (down.sum(axis=1) >= 20)
    aoi = np.where(sides, np.nanmedian(np.where(up, au, np.nan), axis=1)
                   - np.nanmedian(np.where(down, au, np.nan), axis=1), np.nan)
    aonly = np.where(sides, np.nanmedian(np.where(up, ad, np.nan), axis=1)
                     - np.nanmedian(np.where(down, ad, np.nan), axis=1), np.nan)

    amed, amad, _ = prior_robust(amount_log)
    awake = np.where(np.isfinite(amount_log) & np.isfinite(amed) & (amad > 0), (amount_log - amed) > 2 * amad, np.nan)
    aw = windows(awake, length)[cut]
    now, before = aw[:, 1:], aw[:, :-1]
    pulse = row_corr(now, before, np.isfinite(now) & np.isfinite(before), 100)
    return avg, sample_noise, n, coupling, wick, aoi, aonly, pulse


def extract_features(tape, raws, first):
    shape = tape.close.shape
    days = np.arange(first, shape[0])
    starts = days - 271
    values = np.empty((8, len(days), shape[1]))

    def process(lo, hi):
        out = np.empty((8, len(days), hi - lo))
        for col in range(lo, hi):
            out[:, :, col-lo] = stock_features(*raws[:3, :, col], np.where(np.isfinite(tape.amount[:, col]) & (tape.amount[:, col] > 0), tape.close[:, col], np.nan),
                                                    tape.amount[:, col], starts, days)
        return lo, hi, out

    chunk = 12
    slices = [(lo, min(lo + chunk, shape[1])) for lo in range(0, shape[1], chunk)]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for start in range(0, len(slices), 2 * WORKERS):
            tasks = [pool.submit(process, lo, hi) for lo, hi in slices[start:start + 2 * WORKERS]]
            for future in tasks:
                lo, hi, data = future.result()
                values[:, :, lo:hi] = data
            print(f"ACT126_FEATURES={hi}/{shape[1]}", flush=True)
    assert hi == shape[1]
    return values


def percentile(x):
    if len(x) < 2:
        return np.zeros(len(x), dtype=float)
    return (rankdata(x, method="average") - 1) / (len(x) - 1)


def strata_bin(x, bins):
    out = np.full(x.shape, -1, dtype=np.int16)
    good = np.flatnonzero(np.isfinite(x))
    if len(good):
        percent = (rankdata(x[good], method="average") - .5) / len(good)
        out[good] = np.minimum(np.floor(percent * bins).astype(int), bins - 1)
    return out


def board_id(code):
    if code.startswith("688"):
        return 3
    if code.startswith("30"):
        return 2
    if code.startswith("00"):
        return 1
    if code.startswith("60"):
        return 0
    return 4


def pearson(x, y, w=None):
    if len(x) < 5:
        return None
    if w is None:
        x, y = x - x.mean(), y - y.mean()
    else:
        x = (x - np.average(x, weights=w)) * np.sqrt(w)
        y = (y - np.average(y, weights=w)) * np.sqrt(w)
    den = np.linalg.norm(x) * np.linalg.norm(y)
    return float(np.clip(np.dot(x, y) / den, -1, 1)) if den > 1e-20 else None


def loo(y, *covars):
    keep = np.isfinite(y) & np.logical_and.reduce(tuple(np.isfinite(x) for x in covars))
    values = np.full_like(y, np.nan)
    if keep.sum() < len(covars) + 3:
        return values, None
    xs = [x[keep] - x[keep].mean() for x in covars]
    row_norms = [np.linalg.norm(x) for x in xs]
    if min(row_norms) < 1e-12:
        return values, None
    design = np.column_stack((np.ones(keep.sum()) / np.sqrt(keep.sum()), *(x / v for x, v in zip(xs, row_norms))))
    orth, triangular = np.linalg.qr(design, mode="reduced")
    if np.abs(np.diag(triangular)).min() < 1e-11:
        return values, None
    weights = 1 - (orth * orth).sum(axis=1)
    if weights.min() <= 1e-10:
        return values, None
    target = y[keep]
    resid = (target - orth @ (orth.T @ target)) / weights
    if np.linalg.norm(resid) <= 1e-12 * max(1., np.linalg.norm(target)):
        # Collinear/dead signals cannot receive artificially high ranks.
        return values, None
    values[keep] = resid
    return values, {
        "raw": [pearson(resid, x) for x in xs],
        "weighted": [pearson(resid, x, weights) for x in xs], "n": int(keep.sum()),
    }


def moments_eb(raw, noise, low, vol):
    out = np.full_like(raw, np.nan)
    for is_low in (False, True):
        for bucket in range(3):
            use = (low == is_low) & (vol == bucket) & np.isfinite(raw) & np.isfinite(noise)
            if use.sum() < 3:
                continue
            x, v = raw[use], noise[use]
            prior_mean = x.mean()
            tau = max(0., x.var(ddof=1) - v.mean())
            weight = np.divide(tau, tau + v, out=np.zeros_like(v), where=tau + v > 0)
            out[use] = prior_mean + weight * (x - prior_mean)
    return out


def lag_volatility(close):
    changes = ratio_change(close)
    valid = np.isfinite(changes)
    x = np.where(valid, changes, 0.)
    add0 = lambda a: np.vstack((np.zeros((1, a.shape[1]), dtype=a.dtype), np.cumsum(a, axis=0)))
    n, s, q = add0(valid.astype(np.int32)), add0(x), add0(x*x)
    spread = (q[60:] - q[:-60]) / 60 - ((s[60:] - s[:-60]) / 60) ** 2
    out = np.full_like(close, np.nan)
    out[60:] = np.where(n[60:-1] - n[:-61] == 60, np.sqrt(np.maximum(spread[:-1], 0)), np.nan)
    return out


def frozen_day(tape, opening, first, oracle, features):
    v1 = prior.radar
    dates, ids = tape.dates, tape.ids
    count, stocks = len(dates)-first, len(ids)
    history = prior.build_histories(tape, opening, first)
    market = prior.old_radar.prepare(tape, opening)
    d3_inputs = v114.Observations.build(tape.close, tape.volume, market.trusted)
    vol = lag_volatility(tape.close)
    board = np.fromiter((board_id(s) for s in ids), dtype=np.int16, count=stocks)
    strata = np.full((count, stocks), -1, dtype=np.int16)
    pret_all = np.full((count, stocks), np.nan)
    d2_all = np.full_like(pret_all, np.nan)
    event, low = np.zeros((count, stocks), dtype=np.int8), np.zeros((count, stocks), dtype=bool)
    residual = np.full((7, count, stocks), np.nan)
    raw_quality = [[] for _ in NAMES]
    d3_tally = [[] for _ in NAMES]
    control_quality = []
    oracle_days = oracle["prefix_parity"]["daily_fingerprints"]
    event_mismatch = {k: 0 for k in v1.EVENTS}
    event_counts = {k: 0 for k in v1.EVENTS}
    for local, d in enumerate(range(first, len(dates))):
        day = v1.evaluate_index(dates, d, ids, history, include_all_scores=True)
        low[local, [i for i, tier in day.amount_tiers.items() if tier == 1]] = True
        for k, code in ((v1.SURGE, 1), (v1.PULLBACK, 2)):
            event[local, [i for i, e in enumerate(day.events) if e == k]] = code
            cohort = day.cohorts[k]
            event_counts[k] += len(cohort.members)
            check = {"candidate_ids": cohort.members, "N": len(cohort.known),
                     "known_ids": tuple(sorted(cohort.known)), "Q5": cohort.top,
                     "Q1": cohort.bottom, "D2A_TOP_PICK_order": cohort.top}
            # Event coverage is still computed by the frozen kernel. A bounded
            # affine base legitimately changes original archived values.
            event_mismatch[k] += v1.content_hash(check) != oracle_days[dates[d]][k][0]
        d2 = d2_all[local]
        for i, value in day.scores.items():
            d2[i] = value
        pret = pret_all[local]
        pret[:] = valid_divide(tape.close[d - 20], tape.close[d - 272]) - 1
        amount_bin, vol_bin, pret_bin = (strata_bin(market.amount[d], 5), strata_bin(vol[d], 3), strata_bin(pret, 3))
        valid = (amount_bin >= 0) & (vol_bin >= 0) & (pret_bin >= 0)
        strata[local, valid] = (((amount_bin[valid] * 3 + vol_bin[valid]) * 3 + pret_bin[valid]) * 5 + board[valid])
        gap, gap_noise, _, coupling, wick, aoi, aonly, pulse = features[:, local]
        scores = moments_eb(gap, gap_noise, low[local], vol_bin), coupling, wick, aoi, pulse
        d3 = v114.project(tape, market, d3_inputs, d).scores[0]
        for i, x in enumerate(scores):
            res, qa = loo(x, pret, d2)
            residual[i, local] = res
            if qa is not None:
                raw_quality[i].append(qa)
            shared = np.isfinite(res) & np.isfinite(d3)
            c = pearson(res[shared], d3[shared])
            if c is not None:
                d3_tally[i].append((c, int(shared.sum())))
        residual[5, local], _ = loo(aonly, pret, d2)
        residual[6, local], qa = loo(aoi, pret, d2, aonly)
        if qa is not None:
            control_quality.append(qa)
        if (local + 1) % 100 == 0 or d == len(dates) - 1:
            print(f"ACT126_FROZEN_V1_CONTROL_PROJECTION={local+1}/{count}", flush=True)
    return (residual, pret_all, d2_all, strata, event, low, raw_quality, d3_tally, control_quality,
            {"method_sha256": v1.METHOD_HASH, "event_counts": event_counts,
             "archived_same_method_daily_cohort_digest_differences_by_event": event_mismatch,
             "comparison_scope": "same exact frozen rules, with bounded HFQ base; archived full-prefix parity is not assumed"})


def outcome_panel(tape, opening, one_price_raw, first):
    """Frozen open/no-fill and due-day one-price-down exclusions on fixed maturity horizon."""
    offset = frozen_settlement.EXIT_OFFSET
    d = np.arange(first, len(tape.dates) - offset)
    stop = d + offset
    trusted = tape.state == prior.TRADE
    valid_open = np.isfinite(opening[d]) & (opening[d] > 0)
    prior_trust = trusted[d - 1]
    raw_regimes = np.array([[prior.radar.regime_for(code, tape.dates[i]) for code in tape.ids] for i in d])
    regime = np.where(raw_regimes == "L10", .095, np.where(raw_regimes == "L20", .195, np.nan))
    known_open = valid_open & prior_trust & np.isfinite(regime)
    no_fill = known_open & (opening[d] >= tape.close[d - 1] * (1 + regime))
    due_trust = trusted[stop]
    prev_mark = tape.close[d - 1].copy()
    for i in range(offset):
        prev_mark = np.where(trusted[d+i], tape.close[d+i], prev_mark)
    exit_block = due_trust & (tape.high[stop] == tape.low[stop]) & (tape.close[stop] < prev_mark)
    traded = known_open & ~no_fill & due_trust & ~exit_block
    ret = (valid_divide(tape.close[stop], opening[d])
           * (1 - frozen_settlement.SELL_FEE) / (1 + frozen_settlement.BUY_FEE) - 1)
    ret = np.where(traded, ret, np.nan)
    largest = np.fmax(np.fmax(np.abs(one_price_raw[d-1]), np.abs(one_price_raw[d])), np.abs(one_price_raw[stop]))
    return ret, no_fill, tuple(np.ones_like(traded) if cap is None else ~(largest >= cap) for cap in CENSOR), {
        "sessions_fixed_maturity_inside_domain": len(d), "date_first": tape.dates[d[0]], "date_last": tape.dates[d[-1]],
        "unmatured_right_edge_sessions": offset,
        "stock_sessions_with_fixed_maturity_window": int(traded.size),
        "missing_open_positions": int((~valid_open).sum()),
        "unknown_regime_or_untrusted_adjoining_prior_close_positions": int((valid_open & ~known_open).sum()),
        "strict_frozen_upper_open_proxy_blocked_positions": int(no_fill.sum()),
        "missing_due_close_after_entry_gate_positions": int((known_open & ~no_fill & ~due_trust).sum()),
        "one_price_directional_down_due_after_entry_gate_positions": int((known_open & ~no_fill & exit_block).sum()),
        "qualified_research_return_proxies": int(traded.sum()),
        "comparison": "same signed in-domain T+5 net return in every candidate and benchmark; potentially unfillable or missing closes excluded by frozen side-specific rules; no deferred execution projected",
    }


def block_groups(strata, support, extra=None):
    features = [strata.T, support.T.astype(np.int16)]
    if extra is not None:
        features.append(extra.T.astype(np.int16))
    features = np.ascontiguousarray(np.column_stack(features))
    keys = features.view(np.dtype((np.void, features.shape[1] * features.itemsize))).ravel()
    _, rev, counts = np.unique(keys, return_inverse=True, return_counts=True)
    order = np.argsort(rev, kind="stable")
    sizes = np.r_[0, np.cumsum(counts)]
    groups = tuple(order[sizes[k]:sizes[k+1]] for k in np.flatnonzero(counts > 1))
    return groups, rev, counts


def score_rank(scores, support):
    norm = np.zeros_like(scores)
    for d in range(len(norm)):
        rows = np.flatnonzero(support[d])
        if len(rows):
            norm[d, rows] = 2 * percentile(scores[d, rows]) - 1
    return norm


def day_outcomes(candidate, scores, pret, d2a, yields, known_no_fill, event_support):
    baseline = np.zeros(len(yields))
    improved = np.zeros(len(yields))
    counts = np.zeros(len(yields), dtype=int)
    exclusions = no_fill_baseline = no_fill_challenger = 0
    returns = np.where(known_no_fill, 0., yields)
    for d in range(len(yields)):
        # Candidate, cohort and its quota are known at d-1. Never replace any
        # selected ID using d-open or d+5 availability, even on one arm only.
        keep = np.flatnonzero(candidate[d] & event_support[d])
        n = len(keep) // 5
        if n == 0:
            continue
        ref = (percentile(pret[d, keep]) + percentile(d2a[d, keep]))
        challenger = ref + percentile(scores[d, keep])
        base_ids = keep[np.argsort(-ref, kind="stable")[:n]]
        trial_ids = keep[np.argsort(-challenger, kind="stable")[:n]]
        b, v = returns[d, base_ids], returns[d, trial_ids]
        counts[d] = n
        no_fill_baseline += int(known_no_fill[d, base_ids].sum())
        no_fill_challenger += int(known_no_fill[d, trial_ids].sum())
        if not (np.isfinite(b).all() and np.isfinite(v).all()):
            baseline[d], improved[d] = np.nan, np.nan
            exclusions += 1
            continue
        baseline[d], improved[d] = b.mean(), v.mean()
    daily = improved - baseline
    valid = np.isfinite(daily)
    return daily, {"initially_ranked_sessions_with_frozen_quota": int((counts > 0).sum()),
                   "invested_analytical_sessions_with_paired_outcome": int(((counts > 0)&valid).sum()),
                   "cash_proxy_no_supported_asof_cohort_sessions": int((counts == 0).sum()),
                   "paired_sessions_censored_after_rank_without_refill": exclusions,
                   "known_open_no_fill_cash_positions_v1": no_fill_baseline,
                   "known_open_no_fill_cash_positions_v2": no_fill_challenger,
                   "original_selected_positions_each_arm": int(counts.sum()),
                   "mean_baseline_on_defined_pair_days": float(baseline[valid].mean()) if valid.any() else None,
                   "mean_challenger_on_defined_pair_days": float(improved[valid].mean()) if valid.any() else None,
                   "mean_increment_on_defined_pair_days": float(daily[valid].mean()) if valid.any() else None}


def group_draws(rng, n):
    return rng.permuted(np.broadcast_to(np.arange(n), (PERMS, n)), axis=1)


def identity_tests(scores, common_support, strata, yields, censors, cohorts, rng_index):
    length, stocks = strata.shape
    score = score_rank(scores[:length], common_support)
    columns = [(key, cap, cohorts[i] & censors[j]) for i, key in enumerate(COHORTS)
               for j, cap in enumerate(CENSOR_KEYS)]
    total = np.zeros(len(columns))
    actual = np.zeros(len(columns))
    null_diff = np.zeros((PERMS, len(columns)))
    moved_exposure = np.zeros((PERMS, len(columns)), dtype=np.int64)
    active_blocks = np.zeros(len(columns), dtype=np.int64)
    potential = np.zeros(len(columns), dtype=np.int64)
    days_in_scope = np.zeros(len(columns), dtype=np.int64)
    distinct_groups = singleton = exchangeable_stock_blocks = 0
    rng = np.random.Generator(np.random.PCG64(RNG_ID + rng_index))
    for begin in range(0, length, BLOCK):
        end = min(begin + BLOCK, length)
        part = slice(begin, end)
        shape = (end - begin, stocks, len(columns))
        y_stack = np.zeros(shape)
        eligible_stack = np.zeros(shape, dtype=bool)
        for k, (_, _, selection) in enumerate(columns):
            elig = selection[part] & common_support[part] & np.isfinite(yields[part])
            eligible_stack[:, :, k] = elig
            y_stack[:, :, k] = np.where(elig, yields[part], 0.)
        scores_block = score[part]
        total += eligible_stack.sum(axis=(0, 1))
        actual += np.einsum("ij,ijk->k", scores_block, y_stack)
        days_in_scope += np.count_nonzero(eligible_stack.any(axis=1), axis=0)
        groups, rev, sizes = block_groups(strata[part], common_support[part])
        distinct_groups += len(sizes)
        singleton += int(np.count_nonzero(sizes == 1))
        exchangeable_stock_blocks += int(np.count_nonzero(sizes[rev] > 1))
        block_potential = np.zeros(len(columns), dtype=np.int64)
        for ids in groups:
            aggr = eligible_stack[:, ids].sum(axis=0)
            touches = aggr.sum(axis=0)
            if not touches.any():
                continue
            block_potential += touches
            src = group_draws(rng, len(ids))
            donor = scores_block[:, ids][:, src]
            move = src != np.arange(len(ids))
            original = scores_block[:, None, ids]
            null_diff += np.einsum("dri,diq->rq", donor - original, y_stack[:, ids], optimize=True)
            moved_exposure += move.astype(np.int64) @ aggr
        potential += block_potential
        active_blocks += (block_potential > 0)
    outputs = {name: {} for name in COHORTS}
    for k, (name, cap, _) in enumerate(columns):
        if total[k] > 0:
            true = float(actual[k] / total[k])
            changes = null_diff[:, k] / total[k]
            # Tiny summation ties are put on the null side, never on the
            # discovery side; with no swaps each change is exactly zero.
            tails = int(np.count_nonzero(changes >= -1e-14))
            p = (1 + tails) / (1 + PERMS)
            median = float(np.median(changes))
            uplift = -median
            exact = (true + changes).tolist()
        else:
            true = uplift = median = None
            tails = PERMS
            p = 1.
            exact = [None] * PERMS
        real_nontrivial = int(np.count_nonzero(moved_exposure[:, k]))
        outputs[name][cap] = {
            "T_true": true, "T_perm_median": None if true is None else true + median,
            "uplift_true_minus_median": uplift, "p_ID": p, "inclusive_tail_count": tails,
            "permutation_T": exact, "candidate_stock_sessions": int(total[k]), "candidate_dates": int(days_in_scope[k]),
            "movable_recipient_stock_sessions": int(potential[k]),
            "movable_fraction": float(potential[k] / total[k]) if total[k] else None,
            "blocks_with_movable_outcome_support": int(active_blocks[k]),
            "draws_with_nontrivial_recipient_moves": real_nontrivial,
            "draws_changing_statistic_at_1e14_tolerance": (int(np.count_nonzero(np.abs(changes) > 1e-14))
                                                          if total[k] else 0),
            "per_draw_recipient_moves": {"min": int(moved_exposure[:, k].min()),
                                          "median": float(np.median(moved_exposure[:, k])),
                                          "max": int(moved_exposure[:, k].max())},
        }
    return outputs, {"days": length, "full_blocks": length // BLOCK, "final_short_block_days": length % BLOCK,
                     "stocks": stocks, "block_strata_path_groups": distinct_groups, "singleton_path_groups": singleton,
                     "structurally_exchangeable_stock_blocks": exchangeable_stock_blocks,
                     "stock_block_universe": stocks * math.ceil(length / BLOCK),
                     "numeric_tie_tolerance": 1e-14, "seed": RNG_ID + rng_index}


def persistence(scores, strata):
    length = len(scores)
    support = np.isfinite(scores) & (strata >= 0)
    by_lag = {}
    for lag in LAGS:
        own, null, sizes, movable = [], [], [], []
        for begin in range(0, length, BLOCK):
            end = min(begin + BLOCK, length)
            if end <= lag:
                continue
            past_ok = np.zeros((end-begin, scores.shape[1]), dtype=bool)
            first = max(begin, lag)
            past_ok[first-begin:] = support[first-lag:end-lag]
            _, groups, group_count = block_groups(strata[begin:end], support[begin:end], past_ok)
            for d in range(first, end):
                good = support[d] & past_ok[d-begin]
                n = int(good.sum())
                if n < 5:
                    continue
                a, b = rankdata(scores[d-lag, good]), rankdata(scores[d, good])
                a, b = a - a.mean(), b - b.mean()
                den = np.linalg.norm(a) * np.linalg.norm(b)
                if den == 0:
                    continue
                used = groups[good]
                counts = np.bincount(used, minlength=len(group_count))
                sums = np.bincount(used, weights=b, minlength=len(group_count))
                expected = sums[used] / counts[used]
                own.append(float(a @ b / den))
                null.append(float(a @ expected / den))
                sizes.append(n)
                movable.append(int(np.count_nonzero(counts[used] > 1)))
        true = float(np.mean(own)) if own else None
        shuffled = float(np.mean(null)) if null else None
        by_lag[str(lag)] = {"own": true, "mean_shuffled": shuffled, "uplift": None if true is None else true-shuffled,
                           "defined_days": len(own), "matched_stock_sessions": sum(sizes), "movable_stock_sessions": sum(movable)}
    base = by_lag["60"]["own"]
    half = next((h for h in LAGS[1:] if by_lag[str(h)]["own"] is not None
                 and by_lag[str(h)]["own"] < .5 * base), None) if base is not None and base > 0 else None
    status = ("IDENTIFIED_ON_GRID" if half else "UNDEFINED_NONPOSITIVE_OR_MISSING_60" if base is None or base <= 0
              else "NOT_IDENTIFIED_WITHIN_500")
    return {"by_lag": by_lag, "half_life_exchange_sessions": half, "half_life_status": status}


def bh(p_values):
    p = np.asarray(p_values, dtype=float)
    order = np.argsort(p, kind="stable")
    n = len(p)
    q = np.zeros(n)
    q[order] = np.minimum(1., np.minimum.accumulate((p[order] * n / np.arange(1, n+1))[::-1])[::-1])
    return q, q <= Q


def e_bh(p_values):
    e = np.where(np.asarray(p_values) <= .01, 100., 0.)
    order = np.argsort(-e, kind="stable")
    exceeds = e[order] >= len(e) / (Q * np.arange(1, len(e)+1))
    keep = np.zeros(len(e), dtype=bool)
    if exceeds.any():
        keep[order[:np.flatnonzero(exceeds)[-1] + 1]] = True
    return e, keep


def consistent_spa(x):
    n, k = x.shape
    common = np.isfinite(x).all(axis=1)
    usable_dates = int(common.sum())
    if n < BLOCK*2 or usable_dates < BLOCK*2:
        return {"p_value": None, "stat": None, "adjusted_candidate_p": [None]*k, "lrv": [0.]*k,
                "status": "CANNOT_CONFIRM_INSUFFICIENT_SHARED_PAIR_DAYS", "sample_sessions":n,
                "shared_pair_days": usable_dates, "bootstrap_replicates": 0}
    mean = x[common].mean(axis=0)
    zero = np.where(common[:, None], (x - mean) / common.mean(), 0.)
    lrv = (zero * zero).mean(axis=0)
    for lag in range(1, BLOCK):
        lrv += 2 * (1 - lag / BLOCK) * (zero[lag:] * zero[:-lag]).sum(axis=0) / n
    usable = lrv > 1e-24
    est = np.sqrt(np.maximum(lrv, 0))
    observed = np.divide(np.sqrt(n) * mean, est, out=np.zeros_like(mean), where=usable)
    lower = -np.sqrt(2 * np.log(np.log(n)))
    null_mean = np.where(observed < lower, mean, 0.)
    r = np.random.Generator(np.random.PCG64(RNG_SPA))
    starts = n - BLOCK + 1
    full, tail = divmod(n, BLOCK)
    start_indices = r.integers(0, starts, size=(BOOTSTRAPS, full + bool(tail)))
    positions = start_indices[:, :, None] + np.arange(BLOCK)
    flattened = positions.reshape(BOOTSTRAPS, -1)[:, :n]
    bootstrap = zero[flattened].mean(axis=1)

    # Center resampled complete-case influence exactly for the noncircular
    # edges. Missing portfolio outcomes are never treated as observed zeros.
    full_window_means = np.vstack((np.zeros(k), np.cumsum(zero, axis=0)))
    expected_full = (full_window_means[BLOCK:] - full_window_means[:-BLOCK]).mean(axis=0)
    expected_tail = ((full_window_means[tail:starts+tail] - full_window_means[:starts]).mean(axis=0)
                     if tail else np.zeros(k))
    expected = (full * expected_full + expected_tail) / n
    sim = np.divide(np.sqrt(n) * (bootstrap - expected + null_mean), est, out=np.zeros_like(bootstrap), where=usable)
    maximum = np.maximum(0, sim.max(axis=1))
    global_stat = float(max(0, observed.max()))
    p = (1 + int(np.count_nonzero(maximum >= global_stat - 1e-14))) / (1 + BOOTSTRAPS)
    adjusted = [(1 + int(np.count_nonzero(maximum >= max(0., t) - 1e-14))) / (1 + BOOTSTRAPS) for t in observed]
    return {"status":"CONDITIONAL_ON_SHARED_COMPLETE_PAIRED_OUTCOMES",
            "p_value": p, "stat": global_stat, "adjusted_candidate_p": adjusted, "serial_aware_t": observed.tolist(),
            "frozen_hac_lag": BLOCK-1, "pinned_consistent_threshold": float(lower), "lrv": lrv.tolist(),
            "sample_sessions": n, "shared_pair_days": usable_dates, "censored_in_any_pair_days": n - usable_dates,
            "full_blocks_per_draw": full, "final_partial_sessions": tail,
            "bootstrap_replicates": BOOTSTRAPS,
            "bootstrap_start_matrix_sha256": sha256(start_indices.astype("<i8", copy=False).tobytes()).hexdigest(),
            "blocks_candidate_starts": starts, "matched_pool_edge_center": expected.tolist()}


def dsr(x):
    k = x.shape[1]
    calendar_blocks = len(x) // BLOCK
    common = np.isfinite(x).all(axis=1)
    daily = np.where(common[:, None], x, np.nan)
    b = np.nanmean(daily[:calendar_blocks*BLOCK].reshape(calendar_blocks, BLOCK, k), axis=1)
    block_support = common[:calendar_blocks*BLOCK].reshape(calendar_blocks, BLOCK).sum(axis=1)
    b = b[block_support > 0]
    blocks = len(b)
    estimate = {"complete_calendar_20_session_units": calendar_blocks, "blocks_with_defined_shared_pairs": blocks,
                "shared_pair_days_per_complete_block": block_support.tolist(), "unused_final_sessions": len(x)%BLOCK,
                "fixed_trials": k, "scope": "Bailey–López de Prado on nonoverlapping mean 20-session incremental returns with common complete-case outcomes; dependence and effective-trial assumptions remain approximate."}
    if blocks < 3:
        return estimate | {"per_candidate": [{"DSR": None, "block_sharpe": None, "skew": None,
                                               "pearson_kurtosis": None} for _ in range(k)]}
    mean, std = b.mean(axis=0), b.std(axis=0, ddof=1)
    sharpe = np.divide(mean, std, out=np.full_like(mean, np.nan), where=std > 0)
    valid = np.isfinite(sharpe)
    normal, gamma = NormalDist(), .5772156649015329
    trials_sd = float(sharpe[valid].std(ddof=1)) if valid.sum() >= 2 else None
    deflated = (trials_sd * ((1-gamma)*normal.inv_cdf(1-1/k) + gamma*normal.inv_cdf(1-1/(k*math.e)))
                if trials_sd is not None else None)
    outputs = []
    for j, s in enumerate(sharpe):
        if not np.isfinite(s) or deflated is None:
            outputs.append({"DSR": None, "block_sharpe": None, "skew": None, "pearson_kurtosis": None})
            continue
        norm = (b[:, j] - mean[j]) / b[:, j].std()
        skew, kurt = float(np.mean(norm**3)), float(np.mean(norm**4))
        variance = 1 - skew*s + (kurt - 1)*s*s/4
        prob = normal.cdf(float((s-deflated)*np.sqrt(blocks-1) / np.sqrt(variance))) if variance > 0 else None
        outputs.append({"DSR": prob, "block_sharpe": float(s), "skew": skew, "pearson_kurtosis": kurt})
    return estimate | {"finite_trial_sharpes": int(valid.sum()), "trial_sharpe_sample_sd": trials_sd,
                       "deflated_benchmark_sharpe": deflated, "per_candidate": outputs}


def ortho_report(quality, d3):
    def summarize(values):
        numbers = [abs(p) for p in values if p is not None]
        return {"n_dates": len(numbers), "max_abs": max(numbers, default=None),
                "median_abs": float(np.median(numbers)) if numbers else None,
                "dates_above_frozen_tolerance": sum(x >= ORTH_TOL for x in numbers)}

    num_covars = len(quality[0]["raw"]) if quality else 2
    raw = [summarize([v["raw"][i] for v in quality]) for i in range(num_covars)]
    weighted = [summarize([v["weighted"][i] for v in quality]) for i in range(num_covars)]
    expected = 2 if num_covars <= 2 else 3
    if len(raw) != expected:
        raise ValueError("PRESS_REGRESSOR_COUNT_DRIFT")
    d3stats = {"days": len(d3), "matched_stock_sessions": sum(n for _, n in d3),
               "median_abs_corr": float(np.median([abs(c) for c, _ in d3])) if d3 else None,
               "max_abs_corr": max((abs(c) for c, _ in d3), default=None)}
    return {"raw_PRESS_pearson": raw, "leverage_weighted_pearson": weighted, "D3_VOL_ASYM_ORTHO": d3stats,
            "daily_defined": len(quality), "orthogonal_stock_sessions": sum(v["n"] for v in quality),
            "in_sample_reprojection_used_for_ranking": False,
            "definition": "True leave-one-out e/(1-h) is generally not exactly orthogonal unweighted. The weighted PRESS score equations are checked separately; the preregistered unweighted gate is enforced as written."}


def go(condition, defined=True):
    return ("PASS" if condition else "FAIL") if defined else "CANNOT_CONFIRM"


def positive(cell):
    return (cell["uplift_true_minus_median"] is not None and cell["uplift_true_minus_median"] > 1e-14
            and cell["movable_recipient_stock_sessions"] > 0)


def pass_identity(cell):
    return positive(cell) and cell["p_ID"] <= Q


def full_screen(tape, opening, raw, first, oracle, io):
    features = extract_features(tape, raw, first)
    feature_counts = dict(zip(("GAP_EVENT_MEAN", "GAP_EB_NOISE", "GAP_EVENT_N", "GAP_CORR", "WICK", "AOI", "AONLY", "PULSE"),
                              np.isfinite(features).sum(axis=(1, 2)).tolist()))
    prior.write(FEATURE_PATH, {"known_feature_stock_sessions": feature_counts, "archived_market_rows_written": 0})
    z, pret, d2, strata, event, low, quality, d3, aonly_quality, baseline_contract = frozen_day(
        tape, opening, first, oracle, features)
    del features
    yields, known_no_fill, censors, payoff = outcome_panel(tape, opening, raw[3], first)
    length = len(yields)
    low_slice = low[:length]
    event_slice = event[:length]
    cohorts = (low_slice & (event_slice > 0), low_slice & (event_slice == 1),
               low_slice & (event_slice == 2), low_slice)
    right_censored = len(strata) - length
    identity_yields = np.pad(yields, ((0, right_censored), (0, 0)), constant_values=np.nan)
    identity_censors = tuple(np.pad(mask, ((0, right_censored), (0, 0)), constant_values=False) for mask in censors)
    identity_cohorts = tuple(np.pad(mask, ((0, right_censored), (0, 0)), constant_values=False) for mask in cohorts)
    eligible_z = np.isfinite(z) & (strata >= 0)
    # Test AOI and its amount-only/nuisance-adjusted variants on identical
    # support, with exactly the same same-day paths and seeds.
    aoi_common = eligible_z[[3, 5, 6]].all(axis=0)
    results, daily = {}, []
    for i, name in enumerate(NAMES):
        use = aoi_common if i == 3 else eligible_z[i]
        report, swap = identity_tests(z[i], use, strata, identity_yields, identity_censors, identity_cohorts, i)
        descriptive = persistence(np.where(use, z[i], np.nan), strata)
        matched, performance = day_outcomes(use[:length], z[i, :length], pret[:length], d2[:length], yields, known_no_fill, cohorts[0])
        daily.append(matched)
        features_diagnostics = {"orthogonality": ortho_report(quality[i], d3[i]), "persistence": descriptive,
                                "identity": report, "exchangeability_layout": swap, "matched_performance": performance}
        if i == 3:
            placebo, placebo_layout = identity_tests(z[5], use, strata, identity_yields, identity_censors, identity_cohorts, i)
            controlled, controlled_layout = identity_tests(z[6], use, strata, identity_yields, identity_censors, identity_cohorts, i)
            if placebo_layout != swap or controlled_layout != swap:
                raise ValueError("AOI_COMPARISON_SUPPORT_DRIFT")
            features_diagnostics["AOI_placebo"] = {
                "amount_only": placebo, "conditional_on_amount_only": controlled,
                "conditional_PRESS": ortho_report(aonly_quality, []),
                "fixed_common_support_and_same_seed": True, "degenerate_AOI_EB_control_not_reintroduced": True,
            }
        results[name] = features_diagnostics
        print(f"ACT126_IDENTITY_AND_PERSISTENCE={i+1}/5", flush=True)
    array = np.column_stack(daily)
    stat_spa, stat_dsr = consistent_spa(array), dsr(array)
    p_values = [v["identity"][COHORTS[0]]["none"]["p_ID"] for v in results.values()]
    bh_q, bh_rejected = bh(p_values)
    es, e_rejected = e_bh(p_values)
    for i, name in enumerate(NAMES):
        r = results[name]
        q_o, p_o = r["orthogonality"], r["persistence"]["by_lag"]
        identity = r["identity"][COHORTS[0]]
        a_only = r["identity"]["LOW_AMOUNT"]["none"]
        ortho_defined = (all(x["max_abs"] is not None for x in q_o["raw_PRESS_pearson"]+q_o["leverage_weighted_pearson"])
                         and q_o["D3_VOL_ASYM_ORTHO"]["median_abs_corr"] is not None)
        ortho_pass = ortho_defined and (max(x["max_abs"] for x in q_o["raw_PRESS_pearson"] + q_o["leverage_weighted_pearson"]) < ORTH_TOL
                                        and q_o["D3_VOL_ASYM_ORTHO"]["median_abs_corr"] < D3_MAX)
        persist_defined = all(x["own"] is not None for x in p_o.values())
        persist_pass = persist_defined and all(x["own"] > 0 and x["uplift"] > 1e-14
                                              and x["movable_stock_sessions"] > 0 for x in p_o.values())
        stand_defined = a_only["T_true"] is not None
        stand_pass = pass_identity(a_only)
        if i == 3:
            control = r["AOI_placebo"]["conditional_on_amount_only"][COHORTS[0]]["none"]
            placebo = r["AOI_placebo"]["amount_only"][COHORTS[0]]["none"]
            stand_defined = stand_defined and control["T_true"] is not None and placebo["T_true"] is not None
            stand_pass = (stand_pass and stand_defined and pass_identity(control)
                          and control["uplift_true_minus_median"] > placebo["uplift_true_minus_median"] + 1e-14)
        compound = (pass_identity(identity["none"]) and all(positive(x) for x in identity.values()))
        corrected = stat_dsr["per_candidate"][i]["DSR"]
        gates = {
            "1_LOO_D3": go(ortho_pass, ortho_defined),
            "2_PERSISTENCE": go(persist_pass, persist_defined),
            "3_IDENTITY_CENSOR": go(compound, all(x["T_true"] is not None for x in identity.values())),
            "4_LO_LOW_AMOUNT_PLACEBO": go(stand_pass, stand_defined),
            "5_BH_E_BH": go(bool(bh_rejected[i] and e_rejected[i])),
            "6_SPA": go(stat_spa["p_value"] is not None and stat_spa["p_value"] <= Q and stat_spa["adjusted_candidate_p"][i] <= Q, stat_spa["lrv"][i] > 1e-24),
            "7_DSR": go(corrected is not None and corrected >= DSR_CUTOFF, corrected is not None),
        }
        strikes = sum(v == "FAIL" for v in gates.values())
        r.update({"gates": gates, "strikes": strikes, "failed_gates": [k for k,v in gates.items() if v=="FAIL"],
                  "verdict": "ADVANCE_RESEARCH_ONLY" if set(gates.values()) == {"PASS"} else
                             "ELIMINATED_TWO_STRIKES" if strikes >= 2 else "DO_NOT_ADVANCE",
                  "primary_p_ID": p_values[i], "BH_q": float(bh_q[i]), "BH_reject": bool(bh_rejected[i]),
                  "e_value": float(es[i]), "eBH_reject": bool(e_rejected[i]), "DSR": stat_dsr["per_candidate"][i],
                  "SPA_adjusted_p": stat_spa["adjusted_candidate_p"][i]})
    return {"status": "PASS_SCREEN_EXECUTED", "task": "ACT-126", "source_bundle_sha256": V1_BUNDLE,
            "four_frozen_source_files_verified": source_guard.verify_bundle(HERE.parents[1]),
            "source_identity": fingerprint(HERE), "preregistration_sha256": fingerprint(PRE_PATH)["sha256"],
            "fixture_checks": synthetic_checks(), "signed_io": io, "frozen_baseline": baseline_contract,
            "development_axis": {"start": tape.dates[0], "end": tape.dates[-1], "exchange_sessions": len(tape.dates),
                                 "security_ids": len(tape.ids), "first_evaluation": tape.dates[first],
                                 "eval_sessions_including_right_edge": len(tape.dates)-first,
                                 "actual_return_outcome_ledger": payoff},
            "features": {"known_stock_session_counts": feature_counts,
                         "feature_panel_persisted": False, "requested_workers_max": WORKERS},
            "candidates": results, "BH": {"q": Q,"hypotheses":5,"rejected": int(bh_rejected.sum())},
            "eBH": {"q": Q,"hypotheses":5,"rejected": int(e_rejected.sum())},
            "SPA": stat_spa, "DSR": stat_dsr,
            "scope": "Development falsification; exact daily strata matched over whole time blocks may leave mostly singletons. Conditional exchangeability and higher-dimensional confounding are not proven. This is not live/forward certification.",
            "governance": {"real_2024_plus_decoded_bytes": 0, "minute_read": 0, "PFT_V4_ZERO_CONTACT": True,
                           "orders_sent": False, "buy_gate_updated": False, "production_allowed": False,
                           "RESEARCH_ONLY": True, "V1_2_FIT_CUMULATIVE": 291, "V2_locked_trials":5,
                           "V2_hyperparameter_trials":0},
           }


def synthetic_checks():
    rng = np.random.Generator(np.random.PCG64(125))
    gap, oc, clv, amount = rng.normal(size=(4, 330))
    gap, oc = gap/50, oc/50
    close = 10 * np.cumprod(1 + rng.normal(0, .01, 330))
    a = np.exp(amount)*5_000
    starts, days = np.array([20]), np.array([291])
    data = stock_features(gap, oc, clv, close, a, starts, days)
    if not all(np.isfinite(x).all() for x in data):
        raise AssertionError("SYNTH_ALL_FEATURES_DEFINED")
    perturbed = [v.copy() for v in (gap, oc, clv, close, a)]
    for x in perturbed:
        x[:20], x[272:] = x[:20]*200., x[272:]*200.
    altered = stock_features(*perturbed, starts, days)
    if any(not np.allclose(x, y, rtol=1e-9, atol=1e-11) for x,y in zip(data, altered)):
        raise AssertionError("SYNTH_FEATURE_WINDOW_FENCE")
    x, y, zz = rng.normal(size=(3, 31))
    score, proof = loo(y, x, zz)
    for i in range(len(x)):
        known = np.arange(len(x)) != i
        mm = np.column_stack((np.ones(len(x)), x, zz))
        explicit = y[i] - mm[i] @ np.linalg.lstsq(mm[known], y[known], rcond=None)[0]
        if not np.isclose(score[i], explicit):
            raise AssertionError("SYNTH_PRESS_DIRECT_LOO")
    if max(abs(v) for v in proof["weighted"]) >= ORTH_TOL:
        raise AssertionError("SYNTH_PRESS_WEIGHTED_SCORE_EQUATIONS")
    values = np.arange(12.).reshape(4,3)
    all_good = np.ones_like(values, dtype=bool)
    unique = np.tile(np.arange(3), (len(values), 1))
    iid, layout = identity_tests(values, all_good, unique, values, (all_good,)*4, (all_good,)*4, 0)
    if any(c["p_ID"] != 1 or c["movable_recipient_stock_sessions"] != 0
           for cohort in iid.values() for c in cohort.values()):
        raise AssertionError("SYNTH_SINGLETON_P_EXACT")
    strata = np.array([[1,1,1],[1,2,1],[1,2,1],[1,2,1]])
    groups, _, _ = block_groups(strata, all_good)
    if len(groups) != 1 or tuple(groups[0]) != (0, 2):
        raise AssertionError("SYNTH_BLOCK_PATH_STRATUM_PRESERVATION")
    same, _ = identity_tests(values, all_good, strata, values, (all_good,)*4, (all_good,)*4, 0)
    audited = same[COHORTS[0]]["none"]
    if audited["movable_recipient_stock_sessions"] != 8 or audited["draws_with_nontrivial_recipient_moves"] < 1:
        raise AssertionError("SYNTH_NONTRIVIAL_MATCHED_EXPOSURE")
    fx = StrictFactors((FIRST, LAST), ())
    io = {"rehab_pre_domain_rows_skipped_before_value_decode": 0,
          "rehab_later_rows_skipped_before_value_decode": 0}
    factor_mock = (b'{"code":"SZ.000001","data":[{"ex_div_date":"2018-05-31","backward_adj_factorA":"FORBIDDEN"},'
                   b'{"ex_div_date":"2018-06-01","backward_adj_factorA":1.1,"backward_adj_factorB":0.5},'
                   b'{"ex_div_date":"2024-01-02","backward_adj_factorA":"FORBIDDEN"}]}')
    with fx.strict():
        factor_pass = prior.local_daily.rehab_prefix(factor_mock, "000001.SZ", 3, io)
    if (factor_pass != [(FIRST,1.1,.5)] or set(io.values()) != {1}
            or fx.counters["historic_hfq_factor_rows_decoded"] != 1):
        raise AssertionError("SYNTH_TWO_SIDED_FACTOR_NUMERIC_FENCE")
    elig = np.ones((2, 10), dtype=bool)
    ranked = np.tile(np.arange(10.), (2, 1))
    eventual = np.ones_like(ranked)
    eventual[:, -1] = np.nan
    no_fill_case = np.zeros_like(elig)
    no_fill_case[1, -1] = True
    locked_rows, portfolio_audit = day_outcomes(elig, ranked, ranked, ranked, eventual, no_fill_case, elig)
    if not np.isnan(locked_rows[0]) or locked_rows[1] != 0. or portfolio_audit["original_selected_positions_each_arm"] != 4:
        raise AssertionError("SYNTH_PREOPEN_IDS_NO_OUTCOME_REFILL")
    lowest_missing = np.ones((1,5))
    lowest_missing[0,0] = np.nan
    five = np.arange(5., dtype=float)[None, :]
    five_elig = np.ones_like(five, dtype=bool)
    stable, membership = day_outcomes(five_elig, five, five, five, lowest_missing, ~five_elig, five_elig)
    if stable[0] != 0. or membership["original_selected_positions_each_arm"] != 1:
        raise AssertionError("SYNTH_FUTURE_MISSING_LOWEST_RANK_DOES_NOT_CHANGE_QUOTA")
    canary = rng.normal(size=(65, 5))
    canary[::5, 1] = np.nan
    cov = consistent_spa(canary)
    if not 0 < cov["p_value"] <= 1 or cov["final_partial_sessions"] != 5 or dsr(canary)["complete_calendar_20_session_units"] != 3:
        raise AssertionError("SYNTH_TIME_AXIS_BOOTSTRAP")
    bh_result, bh_pass = bh([.005,.020,.12,1,1])
    e_result, e_pass = e_bh([.005,.020,.12,1,1])
    if bh_pass.tolist() != [True,True,False,False,False] or e_pass.tolist()!=[True,False,False,False,False]:
        raise AssertionError("SYNTH_MULTIPLE_TEST_CORRECTION")
    if np.isnan(lag_volatility(np.cumprod(1+rng.normal(0,.01,(65,2)),axis=0))[61]).any():
        raise AssertionError("SYNTH_LAG60_EXCLUDES_D")
    return {"status":"PASS", "checks":["single_stock_window_and_future_mutation","explicit_train_excluding_row_vs_PRESS",
                                     "weighted_score_equations","all_singletons_fixed_rank_null_p1","exact_path_group_preserve",
                                     "nontrivial_recipient_exposure","two_sided_factor_numeric_fence","fixed_preopen_membership_no_refill","lowest_rank_future_missing_keeps_quota",
                                     "SPA_final_partial_and_DSR_block_unit",
                                     "BH_and_valid_p_to_e_BH","no_today_in_lag60"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--freeze", action="store_true", help="only synthetic tests, source identity and immutable preregistration")
    mode.add_argument("--run", action="store_true", help="evaluate exact prior freeze via authenticated in-domain reader")
    mode.add_argument("--self-test", action="store_true", help="only deterministic synthetic checks")
    args = parser.parse_args()
    warnings.filterwarnings("ignore", message="All-NaN slice encountered", category=RuntimeWarning)
    warnings.filterwarnings("ignore", message="Mean of empty slice", category=RuntimeWarning)
    version = {"python": sys.version.split()[0], "numpy": np.__version__}
    checks = synthetic_checks()
    if args.self_test:
        print(json.dumps(checks, ensure_ascii=False), flush=True)
        return
    locked = {"preregistered_method": RULES, "source_identity": fingerprint(HERE), "version": version, "synthetic": checks}
    if args.freeze:
        prior.write(PRE_PATH, locked)
        print(f"ACT126_PREREGISTERED_BEFORE_REAL_DECODE={fingerprint(PRE_PATH)['sha256']}", flush=True)
        return
    if json.loads(PRE_PATH.read_bytes()) != locked:
        raise ValueError("PREREGISTRATION_SOURCE_OR_METHOD_DRIFT")
    if any(p.exists() for p in (EVIDENCE_PATH, IO_PATH, FEATURE_PATH)):
        raise ValueError("ACT126_DO_NOT_REPLAY_WITHOUT_CONTROLLER_SCOPE")
    # Ensure lazy BLAS/LAPACK, threading, ZIP and UFunc helpers are loaded
    # before the historical OpenFence denies every unbound path/process.
    with ThreadPoolExecutor(max_workers=1) as job:
        if not job.submit(lambda: True).result():
            raise AssertionError("THREAD_PREWARM")
    start = monotonic()
    out = full_screen(*read_historical())
    out.update(runtime={"seconds": monotonic()-start, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss, **version})
    prior.write(EVIDENCE_PATH, out)
    print(json.dumps({"status":out["status"], "BH":out["BH"]["rejected"], "eBH":out["eBH"]["rejected"],
                      "SPA":out["SPA"]["p_value"], "verdicts":{k:v["verdict"] for k,v in out["candidates"].items()}}), flush=True)


if __name__ == "__main__":
    main()
