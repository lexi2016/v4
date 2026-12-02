"""Frozen ACT094 causal feature extraction on the ACT093 one-read adapter."""
from collections import defaultdict

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import native_evo as parent
from rules_evo import leading

STRESS = "V43_STRESS_RESILIENT_TURN"
LAG = "V43_LAG_TO_LEAD"
FAILED = "V43_FAILED_BREAKDOWN_RECLAIM"
PULL = "V43_FIRST_PULLBACK_RECLAIM"
PULL_ALL = PULL + "_ALL_TEMP"
HOT_T03 = "HOT_T03_2SLOT"
ARMS = STRESS, LAG, FAILED, PULL, PULL_ALL
COLD = .3491
HIGH = .554590
NEW = 2 * (1 << len(parent.act092.TACTICS))
T03 = 1 << parent.T03


def prior_window(values, slots, span, reduction):
    """Trailing consecutive-market observations, excluding decision row."""
    out = np.full(len(values), np.nan)
    if len(values) > span:
        good = slots[span:] - slots[:-span] == span
        out[span:][good] = reduction(sliding_window_view(values, span)[:-1][good], axis=1)
    return out


def relative_close(close, slots, here, before):
    out = np.full(len(here), np.nan)
    prev = np.searchsorted(slots, slots[here] - before)
    good = slots[prev] == slots[here] - before
    out[good] = close[here[good]] / close[prev[good]] - 1.
    return out


def first_reclaim(close, high, low, volume, w, y, slots, mean):
    out = np.zeros(len(close), dtype=bool)
    cross, _ = parent.rising_cross(w, y, slots)
    contiguous = np.zeros(len(close), dtype=bool)
    contiguous[1:] = np.diff(slots) == 1
    dry = volume <= .90 * mean(volume, 5)
    above = w > y
    for crossed in np.flatnonzero(cross & contiguous):
        stop = min(crossed + 24, len(close))
        stays = ((slots[crossed:stop] - slots[crossed]) == np.arange(stop - crossed))
        running = np.logical_and.accumulate(stays & above[crossed:stop])
        limit = crossed + int(np.count_nonzero(running))
        window = np.arange(crossed + 1, min(crossed + 21, limit))
        departed = window[close[window] >= 1.03 * w[window]]
        if not len(departed):
            continue
        window = window[window > departed[0]]
        touches = window[low[window] <= w[window]]
        if not len(touches):
            continue
        touch = touches[0]
        if not dry[touch] or close[touch] < w[touch]:
            continue
        ceiling = high[touch]
        for d in range(touch + 1, min(touch + 4, limit)):
            if close[d] < w[d]:
                break
            if close[d] > ceiling:
                out[d] = True
                break
            ceiling = max(ceiling, high[d])
    return out


def stress_mask(close, high, low, atr, slots, breadth):
    with np.errstate(divide="ignore", invalid="ignore"):
        dc = (close - low) / (high - low)
    stressed = (breadth < COLD) & (dc <= .50) & (high > low)
    recent = prior_window(stressed, slots, 3, np.any) == 1.
    extension = close - prior_window(high, slots, 3, np.max)
    return (breadth < COLD) & recent & (extension > 0.) & (extension <= .5 * atr)


def failed_mask(close, low, volume, atr, slots, breadth):
    former = prior_window(low, slots, 20, np.min)
    vol_ok = volume >= 1.5 * prior_window(volume, slots, 20, np.mean)
    event = vol_ok & (close < former) & (former - close <= atr)
    reclaim = np.zeros(len(close), dtype=bool)
    for span in (1, 2, 3):
        if len(close) <= span:
            continue
        hit = (event[:-span] & (close[span:] > former[:-span]) &
               ((slots[span:] - slots[:-span]) == span))
        for elapsed in range(1, span):
            hit &= close[elapsed:len(close) - span + elapsed] <= former[:-span]
        reclaim[span:] |= hit
    return reclaim & vol_ok & (breadth < HIGH)


def additional(entry, tape, state, calendar, offset, prices, raw, maintained):
    facts = parent.eval_facts(entry, tape, state, calendar, offset, prices, raw, maintained)
    close, _, low, slots, mean = maintained
    _, native = parent.act092.module_refs()
    rows = np.frombuffer(raw, dtype=native.NATIVE)
    i = np.searchsorted(calendar, rows["date"])
    valid = ((i < len(calendar)) & (calendar[np.minimum(i, len(calendar) - 1)] == rows["date"]) &
             native.price_mask(rows) & (rows["volume"] > 0))
    if not np.array_equal(i[valid], slots):
        raise ValueError("ACT094 native volume clock diverged from ACT093")
    rows = rows[valid]
    high = rows["high"].astype(float) / rows["close"] * close
    volume = rows["volume"].astype(float)
    true_range = np.full(len(close), np.nan)
    true_range[1:] = np.maximum.reduce((high[1:] - low[1:],
                                        abs(high[1:] - close[:-1]),
                                        abs(low[1:] - close[:-1])))
    atr = prior_window(true_range, slots, 14, np.mean)
    # The first TR in each ATR window must have a contiguous prior close.
    atr[np.isnan(prior_window(close, slots, 15, np.min))] = np.nan
    b = np.full(len(slots), np.nan)
    current = np.flatnonzero(slots >= offset)
    loc = slots[current] - offset
    b[current] = state["breadth"][loc]
    w, y = parent.white_yellow(close, mean, parent.source.emastep)
    amount, shape = parent.act092.aligned_amount_shape(raw, state, calendar, offset)
    d = tape["d"].astype(int)
    amp = prices["amplitude"][d]
    good = ((tape["daily"] == 1) & (tape["flags"][:, 10] == 0) &
            (amount[d] >= parent.act092.MIN_AMOUNT_SUM) &
            (amount[d] < parent.act092.MAX_AMOUNT_SUM) & (amp >= .022) & (amp <= .065))
    eligible = d[good]
    actual_idx = np.searchsorted(slots, eligible + offset)
    if not (np.isfinite(shape[eligible]).all() and np.array_equal(slots[actual_idx], eligible + offset)):
        raise ValueError("ACT094 eligibility requires exact same-bar shape")
    with np.errstate(divide="ignore", invalid="ignore"):
        dist = close / w - 1.
    breakout = close > prior_window(close, slots, 3, np.max)
    pull = first_reclaim(close, high, low, volume, w, y, slots, mean)
    masks = {
        STRESS: stress_mask(close, high, low, atr, slots, b),
        LAG: (b >= HIGH) & breakout & (dist >= 0.) & (dist <= .08),
        FAILED: failed_mask(close, low, volume, atr, slots, b),
        PULL: (b >= HIGH) & pull,
        PULL_ALL: np.isfinite(b) & pull,
    }
    for arm, mask in masks.items():
        sel = eligible[mask[actual_idx]]
        facts[arm] = tuple(zip(sel.tolist(), shape[sel].tolist(), strict=True))
    raw_t03 = {d0: s for d0, s in facts["raw_T03"]}
    facts[HOT_T03] = tuple((int(d0), raw_t03[d0]) for d0, j in zip(eligible, actual_idx, strict=True)
                            if d0 in raw_t03 and b[j] >= HIGH and w[j] > y[j])
    n = len(state["dates"])
    r60 = relative_close(close, slots, current, 60)
    r20 = facts["stock_R20"][loc]
    r_old = (1. + r60) / (1. + r20) - 1.
    # Calculate exact endpoints directly for the old return, independently of
    # the D close magnitude, to avoid deriving cross-sectional ties by division.
    old_end = np.searchsorted(slots, slots[current] - 20)
    old_start = np.searchsorted(slots, slots[current] - 60)
    known = np.isfinite(r_old)
    r_old[known] = close[old_end[known]] / close[old_start[known]] - 1.
    facts["R60"] = np.full(n, np.nan)
    facts["Rold"] = np.full(n, np.nan)
    facts["R60"][loc] = r60
    facts["Rold"][loc] = r_old
    facts["amount20"] = amount / 20.
    return facts


def hot60_state(facts, mapping, breadth):
    codes = defaultdict(list)
    for c in sorted(facts):
        if c in mapping:
            codes[mapping[c]].append(c)
    groups = {}
    for label, symbols in codes.items():
        arrays = {name: np.stack([facts[c][name] for c in symbols])
                  for name in ("R60", "Rold", "amount20", "stock_R20")}
        for name in ("R60", "stock_R20"):
            x = arrays[name]
            mask = np.isfinite(x)
            count = mask.sum(axis=0)
            arrays[name + "_mean"] = np.divide(np.where(mask, x, 0.).sum(axis=0), count,
                                                where=count > 0, out=np.full(len(breadth), np.nan))
        groups[label] = symbols, arrays
    qualified = [set() for _ in breadth]
    hot_labels = [[] for _ in breadth]
    for d in np.flatnonzero(np.asarray(breadth) >= HIGH):
        ranks = [(label, values["R60_mean"][d]) for label, (_, values) in groups.items()
                 if np.isfinite(values["R60_mean"][d])]
        hot = sorted(ranks, key=lambda x: (-x[1], x[0]))[:leading(len(ranks), 30)]
        hot_labels[d] = [[label, float(value)] for label, value in hot]
        for label, _ in hot:
            symbols, z = groups[label]
            lows = []
            for name in ("Rold", "amount20"):
                x = z[name][:, d]
                observed = np.flatnonzero(np.isfinite(x))
                ranked = observed[np.argsort(x[observed], kind="stable")]
                lows.append(set(ranked[:leading(len(ranked), 50)]))
            new, base = z["stock_R20"][:, d], z["stock_R20_mean"][d]
            qualified[d].update(symbols[j] for j in lows[0] & lows[1] if new[j] > base)
    return qualified, hot_labels


def signal_batches(facts, mapping, breadth, hot20):
    lag, hot60 = hot60_state(facts, mapping, breadth)
    hot20_l2 = [set(row[0] for row in groups) for groups in hot20]
    batch = {name: [[] for _ in breadth] for name in (*ARMS, HOT_T03)}
    for c, fs in facts.items():
        for arm in ARMS:
            for d, shape in fs[arm]:
                if arm != LAG or c in lag[d]:
                    batch[arm][d].append((d, c, NEW, shape))
        for d, shape in fs[HOT_T03]:
            if mapping.get(c) in hot20_l2[d]:
                batch[HOT_T03][d].append((d, c, T03 | NEW, shape))
    return batch, hot60


def collect(state, entries, candidates, workers, examples=False):
    from types import SimpleNamespace

    def watch(stock, context, calendar, offset):
        entry, tape, expected = stock
        source, native = parent.act092.module_refs()
        raw = []
        features = []

        def once(index):
            if raw or index is not entry:
                raise ValueError("ACT094 prefix adapter received a repeated or unauthorized read")
            raw.append(source.read_prefix(index))
            return raw[0]

        def capture(*args):
            if features:
                raise ValueError("ACT094 repeated stock feature initialization")
            features.append(args)
            return parent.source.habits(*args)

        kernel = parent.act092.shadow(parent.source.compute_stock,
                                      module_refs=lambda: (SimpleNamespace(read_prefix=once), native),
                                      habits=capture)
        code, px, bench, _, _, actual, latest = kernel(entry, expected, True, context, calendar, offset)
        if len(raw) != 1 or len(raw[0]) != actual or len(features) != 1:
            raise ValueError("ACT094 prefix usage did not reconcile")
        facts = additional(entry, tape, context, calendar, offset, px, raw[0], features[0])
        return code, px, (bench,), actual, latest, facts

    single = parent.act092.shadow(parent.collect, HORIZONS=(10,), watch=watch)
    return single(state, entries, candidates, workers, examples=examples)
