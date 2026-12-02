"""Read-only ACT089 breadth and matured support on the ACT088-gated universe."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "act088_evo_ablation"))
from bound_data import (
    HORIZON, LAST, SAMPLE_CODES, UNKNOWN, benchmark_outcomes, module_refs,
)
from stage_a import emastep


def maturity_support(close, low, slots, moving_mean):
    """One frozen W/Y touch per date. Resolve only on the third market session."""
    amount = len(close)
    white = np.full(amount, np.nan)
    ema1 = ema2 = None
    for index, value in enumerate(close):
        if np.isfinite(value):
            ema1 = emastep(ema1, value)
            ema2 = emastep(ema2, ema1)
            white[index] = ema2
    yellow = sum(moving_mean(close, w) for w in (14, 28, 57, 114)) / 4
    touches_w = (white > 0) & (low >= .98*white) & (low <= 1.02*white)
    touches_y = (yellow > 0) & (low >= .98*yellow) & (low <= 1.02*yellow)
    return support_from_touches(touches_w, touches_y, white, yellow, low, slots)


def support_from_touches(touches_w, touches_y, white, yellow, low, slots):
    n = len(slots)
    positions = np.arange(n)
    touch = touches_w | touches_y
    complete = touch & (positions + 3 < n)
    next_min = np.full(n, np.nan)
    if n > 3:
        complete[:-3] &= np.diff(slots, n=1)[:-2] == 1
        complete[:-3] &= np.diff(slots, n=1)[1:-1] == 1
        complete[:-3] &= np.diff(slots, n=1)[2:] == 1
        next_min[:-3] = np.minimum(np.minimum(low[1:-2], low[2:-1]), low[3:])
        complete &= np.isfinite(next_min)
    success = complete & ((touches_w & (next_min >= white)) | (touches_y & (next_min >= yellow)))
    left = np.maximum(positions - 59, 0)
    # Query D may access only touch-date h if all confirmations through
    # h+3 have matured by D; an h at D-2/D-1/D is always excluded.
    right = np.searchsorted(slots, slots - 3, side="right")
    start = np.minimum(left, right)
    completed_prefix = np.r_[0, complete.cumsum()]
    success_prefix = np.r_[0, success.cumsum()]
    mature = completed_prefix[right] - completed_prefix[start]
    hits = success_prefix[right] - success_prefix[start]
    return hits, mature


def habits(close, opening, low, slots, moving_mean):
    # Evaluate close-to-prev-traded-close; require a bullish same-session body.
    big = np.zeros(len(close), dtype=bool)
    with np.errstate(invalid="ignore", divide="ignore"):
        big[1:] = (close[1:] > opening[1:]) & (close[1:]/close[:-1] >= 1.05)
    count = np.r_[0, big.cumsum()]
    i = np.arange(len(close))
    big20 = count[i+1] - count[np.maximum(i-19, 0)]
    hits, mature = maturity_support(close, low, slots, moving_mean)
    return big20, hits, mature


def compute_stock(entry, expected, keep, state, calendar, offset):
    """One unbuffered approved prefix read, deriving both phases from that buffer."""
    inp, src = module_refs()
    raw = inp.read_prefix(entry)
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"locked native prefix digest mismatch: {entry['code']}")
    rows = np.frombuffer(raw, dtype=src.NATIVE)
    latest = int(rows["date"][-1])
    if latest > LAST:
        raise ValueError("native read escaped the evaluation cutoff")
    x = np.searchsorted(calendar, rows["date"])
    valid = ((x < len(calendar)) & (calendar[np.minimum(x, len(calendar)-1)] == rows["date"])
             & src.price_mask(rows))
    x, t = x[valid], rows[valid]
    adjustments, _ = src.adjustments(t["date"], t["close"]*.01, state["actions"].get(entry["code"], []))
    positive = t["volume"] > 0
    t, adj, x = t[positive], adjustments[positive], x[positive]
    in_window = x >= offset
    loc = x[in_window] - offset
    n = len(state["dates"])
    opening, close, low = (t[f]*.01*adj for f in ("open", "close", "low"))

    px = {k:np.full(n, np.nan) for k in ("open", "close")}
    px["open"][loc], px["close"][loc] = opening[in_window], close[in_window]
    good = np.isfinite(px["open"]) & np.isfinite(px["close"]) & (px["open"] > 0) & (px["close"] > 0)
    previous = np.full(n, np.nan)
    earlier = np.flatnonzero(in_window)
    earlier = earlier[earlier > 0]
    previous[x[earlier]-offset] = close[earlier-1]
    one = np.zeros(n, dtype=bool)
    one[loc] = t["high"][in_window] == t["low"][in_window]
    comparable = np.isfinite(previous) & (previous > 0)
    px["buy"] = good & (~one | (comparable & (px["open"] <= previous)))
    px["sell"] = good & (~one | (comparable & (px["close"] >= previous)))
    px["one_price_up"] = one & comparable & (px["open"] > previous)
    px["good"] = good
    benchmark = benchmark_outcomes(px)

    ma60 = src.moving_mean_exact(close, 60)
    observed = np.isfinite(close[in_window]) & np.isfinite(ma60[in_window]) & good[loc]
    bread_valid = np.zeros(n, dtype=bool)
    bread_above = np.zeros(n, dtype=bool)
    bread_valid[loc] = observed
    bread_above[loc] = observed & (close[in_window] > ma60[in_window])
    if keep:
        # Identical arithmetic/series to ACT088 for the inherited 2.2% gate.
        ranges = t["high"].astype(float) - t["low"]
        amp = np.full(len(x), np.nan)
        with np.errstate(invalid="ignore", divide="ignore"):
            amp[1:] = ranges[1:] * adj[1:] / (t["close"][:-1] * adj[:-1])
        px["amplitude"] = np.full(n, np.nan)
        px["amplitude"][loc] = src.moving_mean_exact(amp, 60)[in_window]
        for k, values in zip(("big_yang20","stabilized60","mature60"),
                             habits(close, opening, low, x, src.moving_mean_exact), strict=True):
            px[k] = np.zeros(n, dtype=np.int16)
            px[k][loc] = values[in_window]
    return entry["code"], px if keep else None, benchmark, bread_valid, bread_above, len(raw), latest


def collect(state, entries, counts, mapping, workers, canary=False):
    cal = np.array(state["calendar"])
    n = len(state["dates"])
    off = len(cal) - n
    p = n - HORIZON
    gross = np.zeros(p)
    first = np.zeros(p, dtype=np.int32)
    opening = np.zeros_like(first)
    buyable = np.zeros_like(first)
    paired = np.zeros_like(first)
    without_d = np.zeros_like(first)
    whole_valid = np.zeros(n, dtype=np.int32)
    whole_above = np.zeros_like(whole_valid)
    grouped = {}
    prices = {}
    total = latest = stock_count = 0
    source_groups = Counter()

    if canary:
        entries = [(e,h) for e,h in entries if e["code"] in SAMPLE_CODES]
        if set(e["code"] for e,_ in entries) != set(SAMPLE_CODES):
            raise ValueError("locked representative canary stocks missing")
    budget = sum(e["valid_prefix_bytes"] for e,_ in entries)
    def work(pair):
        e, expected = pair
        return compute_stock(e, expected, canary or e["code"] in counts, state, cal, off)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for code, px, benchmark, valid, above, consumed, date in pool.map(work, entries, buffersize=2*workers):
            ratios, at_d, observed, can_buy, can_pair = benchmark
            total += consumed
            latest = max(latest, date)
            stock_count += 1
            if px is not None:
                prices[code] = px
            gross += ratios
            first += at_d
            opening += observed
            buyable += can_buy
            paired += can_pair
            without_d += can_pair & ~at_d
            whole_valid += valid
            whole_above += above
            l2 = mapping.get(code, UNKNOWN)
            source_groups[l2] += 1
            if l2 != UNKNOWN:
                if l2 not in grouped:
                    grouped[l2] = (np.zeros(n,dtype=np.int32), np.zeros(n,dtype=np.int32))
                a, b = grouped[l2]
                a += valid
                b += above
            if stock_count % 1000 == 0:
                print(f"ACT089 native prefixes {stock_count}/{len(entries)}, bytes={total}", flush=True)
    if (stock_count != len(entries) or total != budget or latest > LAST
            or np.any(opening < buyable) or np.any(buyable < paired) or np.any(whole_valid < whole_above)
            or not canary and (np.any(paired <= 0) or np.any(whole_valid <= 0) or set(prices) != set(counts))):
        raise ValueError("market, source bounds or benchmark reconciliation failed")
    # Exact strict comparison under small integer counts; no division or
    # floating-point tie promotion. UNKNOWN is never inserted in this map.
    hot_l2 = {k:(den > 0) & (whole_valid > 0) & (num*whole_valid > whole_above*den)
              for k,(den,num) in grouped.items()}
    benchmark = dict(gross=gross, raw_covered_counts=first, entry_observed_counts=opening,
                     buyable_counts=buyable, paired_counts=paired, paired_without_D_bar=without_d)
    breadth = dict(whole_valid=whole_valid, whole_above=whole_above, grouped=grouped,
                   hot_l2=hot_l2, source_groups=dict(source_groups))
    receipt = dict(symbols=stock_count, candidate_symbols=len(prices),
                   expected_prefix_bytes=budget, actual_prefix_bytes=total, latest_record_date=latest,
                   prohibited_2024_plus_bytes=0, synthetic_bars=0)
    return prices, benchmark, breadth, receipt
