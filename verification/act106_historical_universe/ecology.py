"""Causal native features and descriptive cohort counts over physically admitted rows."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
import numpy as np

from sources import BOARDS, BJ_OPEN, END, STAR_OPEN, START, actions, digest, kernel, numeric, require

BANDS = ("EXTREME_COLD", "LOW_GOLDEN", "MID", "HIGH", "UNKNOWN")
STATE = ("UNKNOWN", "W_GE_Y", "W_LT_Y")
AMOUNT = ("LT_50M", "50M_LT_200M", "200M_LT_500M", "GE_500M", "UNKNOWN")
J = ("LT_20", "20_TO_80", "GT_80", "UNKNOWN")
LANES = ("effective_date_adjusted", "raw_companion")
CTX = {}


def init(days):
    CTX.update(days=np.asarray(days, dtype=np.int32), acts=actions(), src=kernel())


def j_buckets(close, high, low):
    out = np.full(len(close), 3, dtype=np.uint8)
    if len(close) < 9:
        return out
    view = np.lib.stride_tricks.sliding_window_view
    high9 = view(high, 9).max(axis=1)
    low9 = view(low, 9).min(axis=1)
    k = d = 50.
    for index, (cp, hi, lo) in enumerate(zip(close[8:], high9, low9, strict=True), 8):
        if np.isfinite(cp) and hi > lo:
            rsv = 100. * (cp - lo) / (hi - lo)
            k = (2. * k + rsv) / 3.
            d = (2. * d + k) / 3.
            j = 3. * k - 2. * d
            out[index] = 0 if j < 20 else 2 if j > 80 else 1
    return out


def lane(close, high, low, trading, global_idxs, source):
    moving = source.moving_mean_exact(close, 60)
    breadth = np.where(np.isfinite(moving), 1 + (close > moving), 0).astype(np.uint8)
    c, h, l = close[trading], high[trading], low[trading]
    w = source.ema10(source.ema10(c))
    y = sum(source.moving_mean_exact(c, length) for length in (14, 28, 57, 114)) / 4.
    wy = np.zeros(len(close), dtype=np.uint8)
    wy[trading] = np.where(np.isfinite(w) & np.isfinite(y), 1 + (w < y), 0)
    j = np.full(len(close), 3, dtype=np.uint8)
    j[trading] = j_buckets(c, h, l)
    returns = np.full(len(close), np.nan)
    valid = ((np.diff(global_idxs) == 1) & trading[1:] & trading[:-1]
             & np.isfinite(close[1:]) & np.isfinite(close[:-1]))
    np.divide(close[1:], close[:-1], where=valid, out=returns[1:])
    returns[1:] -= 1.
    return breadth, wy, j, returns


def amount_buckets(values, trading, global_idxs, source):
    bands = np.full(len(values), 4, dtype=np.uint8)
    turn = values[trading].copy()
    slots = global_idxs[trading]
    turn[~np.isfinite(turn) | (turn <= 0)] = np.nan
    avg = source.moving_mean_exact(turn, 20)
    if len(avg) >= 20:
        avg[19:][slots[19:] - slots[:-19] != 19] = np.nan
    bands[trading] = np.where(np.isfinite(avg), np.searchsorted([5e7, 2e8, 5e8], avg, side="right"), 4)
    return bands


def symbol(entry):
    src, days = CTX["src"], CTX["days"]
    blob = numeric(entry)
    r = np.frombuffer(blob, dtype=src.NATIVE)
    dates = r["date"]
    source_counts = dict(rows=len(r), complete_ohlcv=0, positive_volume=0, positive_amount=0,
                         zero_volume_rows=0, adjusted_ohlcv=0, raw_rank_eligible_rows=0,
                         adjusted_rank_eligible_rows=0, effective_date_adjustment={}, outside_calendar=0)
    audit = dict(entry, admitted_rows=len(r), subrange_sha256=digest(blob),
                 admitted_date_key_sha256=digest(dates.tobytes()), counts=source_counts)
    if not len(r):
        return audit, np.empty(0, dtype=np.int32), np.empty(0, dtype=np.uint8), ()
    start = {"BJ": BJ_OPEN, "STAR": STAR_OPEN}.get(entry["board"], START)
    require(dates[0] == entry["first_admitted_date"] and dates[-1] == entry["last_signed_date"]
            and start <= dates[0] <= dates[-1] <= END and np.all(np.diff(dates) > 0),
            f"invalid admitted date range: {entry['code']}")
    idx = np.searchsorted(days, dates)
    valid_index = (idx < len(days)) & (days[np.minimum(idx, len(days) - 1)] == dates)
    require(np.all(valid_index), f"native bar outside frozen market calendar: {entry['code']}")
    good = src.price_mask(r)
    volumes = r["volume"]
    amount = r["amount"]
    trading = (volumes > 0) & good
    source_counts.update(complete_ohlcv=int(good.sum()), positive_volume=int(trading.sum()),
                         positive_amount=int((np.isfinite(amount) & (amount > 0)).sum()),
                         zero_volume_rows=int((volumes == 0).sum()))
    rr = r[good]
    indices = idx[good]
    raw = [rr[name].astype(np.float64) * .01 for name in ("close", "high", "low")]
    events = CTX["acts"].get(entry["code"], ())
    factors, receipt = src.adjustments(rr["date"], raw[0], events)
    adj = [price * factors for price in raw]
    raw_lane = lane(*raw, trading[good], indices, src)
    adj_lane = lane(*adj, trading[good], indices, src)
    source_counts.update(adjusted_ohlcv=int(np.isfinite(adj[0]).sum()),
                         raw_rank_eligible_rows=int(np.isfinite(raw_lane[-1]).sum()),
                         adjusted_rank_eligible_rows=int(np.isfinite(adj_lane[-1]).sum()),
                         effective_date_adjustment=dict(sorted(receipt.items())),
                         source_effective_date_event_count=len(events))
    buckets = np.full(len(r), 4, dtype=np.uint8)
    buckets[good] = amount_buckets(amount[good], trading[good], indices, src)
    expanded = []
    for lane_values in (adj_lane, raw_lane):
        spread = [np.full(len(r), default, dtype=dtype) for default, dtype in
                  ((0, np.uint8), (0, np.uint8), (3, np.uint8), (np.nan, np.float64))]
        for target, vector in zip(spread, lane_values, strict=True):
            target[good] = vector
        expanded.append(spread)
    return audit, idx, buckets, expanded


def band(rate):
    return 4 if rate is None else int(np.searchsorted([.20, .3491, .5546], rate, side="right"))


def split_state(counts):
    unknown, bull, bear = [int(n) for n in counts]
    total = unknown + bull + bear
    return dict(counts=dict(zip(STATE, (unknown, bull, bear), strict=True)),
                all_denominator=total, known_denominator=bull + bear,
                bear_over_all=bear / total if total else None,
                bear_over_known=bear / (bull + bear) if bull + bear else None)


def matrix(row, cols):
    return np.bincount(row * len(J) + cols, minlength=len(AMOUNT) * len(J)).reshape(len(AMOUNT), len(J))


def by_board(arr, selected):
    counts = np.bincount(arr[selected], minlength=len(BOARDS))
    denominator = len(selected)
    return {board: {"count": int(count), "share": float(count / denominator) if denominator else None}
            for board, count in zip(BOARDS, counts, strict=True)}


def session_metrics(days, board_codes, present, amounts, arrays, limit):
    breadth, state, j, returns = arrays
    rate_prior = None
    daily = []
    for day_ix, day in enumerate(days):
        on = np.flatnonzero(present[day_ix])
        current = state[day_ix, on]
        bearish = on[current == 2]
        above = int((breadth[day_ix] == 2).sum())
        known = int((breadth[day_ix] != 0).sum())
        rate = above / known if known else None
        rankable = np.flatnonzero(np.isfinite(returns[day_ix]))
        indices = np.lexsort((rankable, -returns[day_ix, rankable]))[:limit]
        top = rankable[indices]
        t_minus_1 = state[day_ix-1, top] if day_ix else np.empty(0, dtype=np.uint8)
        daily.append(dict(date=day, market_temperature=BANDS[band(rate)],
                          breadth=dict(above=above, known=known, missing=len(on) - known, fraction=rate),
                          ecosystem=split_state(np.bincount(current, minlength=3)),
                          bearish_liquidity_and_j=matrix(amounts[day_ix, bearish], j[day_ix, bearish]).tolist(),
                          top=dict(previous_session=days[day_ix-1] if day_ix else None,
                                   previous_temperature=BANDS[band(rate_prior)],
                                   eligible=len(rankable), selected=len(top),
                                   state=split_state(np.bincount(t_minus_1, minlength=3)),
                                   boards=by_board(board_codes, top),
                                   st_overlay={"st": None, "non_st": None, "unknown": len(top)})))
        rate_prior = rate
    return daily


def distribution(values):
    if not values:
        return None
    q = np.quantile(values, [0, .25, .50, .75, 1.])
    return dict(zip(("min", "p25", "median", "p75", "max"), map(float, q), strict=True))


def summarize(daily):
    windows = {"2019-2021": (20190102, 20211231), "2022-2023": (20220101, END)}
    output = {}
    for window, (start, end) in windows.items():
        summary = {}
        interval = [row for row in daily if start <= row["date"] <= end]
        for b in BANDS:
            cohort = [row for row in interval if row["market_temperature"] == b]
            day_counts = [list(row["ecosystem"]["counts"].values()) for row in cohort]
            state_sum = np.sum(day_counts, axis=0, dtype=np.int64) if cohort else np.zeros(3, dtype=np.int64)
            densities = [row["bearish_liquidity_and_j"] for row in cohort]
            grid = np.sum(densities, axis=0, dtype=np.int64) if cohort else np.zeros((len(AMOUNT), len(J)), dtype=int)
            rank_rows = [row["top"] for row in interval if row["top"]["previous_temperature"] == b]
            top_counts = [list(row["state"]["counts"].values()) for row in rank_rows]
            top_sum = np.sum(top_counts, axis=0, dtype=np.int64) if rank_rows else np.zeros(3, dtype=np.int64)
            board_counts = Counter()
            for row in rank_rows:
                board_counts.update({key: value["count"] for key, value in row["boards"].items()})
            total = int(top_sum.sum())
            summary[b] = dict(sessions=len(cohort), pooled=split_state(state_sum),
                              daily_bear_over_all=distribution([r["ecosystem"]["bear_over_all"] for r in cohort
                                                               if r["ecosystem"]["bear_over_all"] is not None]),
                              daily_bear_over_known=distribution([r["ecosystem"]["bear_over_known"] for r in cohort
                                                                 if r["ecosystem"]["bear_over_known"] is not None]),
                              bearish_liquidity_and_j=grid.tolist(),
                              top=dict(sessions=len(rank_rows), eligible=sum(r["eligible"] for r in rank_rows),
                                       selected=total, state=split_state(top_sum),
                                       boards={key: {"count": board_counts[key],
                                                     "share": board_counts[key] / total if total else None}
                                               for key in BOARDS},
                                       st_overlay={"st": None, "non_st": None, "unknown": total}))
        output[window] = summary
    return output


def run_a(entries, days, workers):
    shape = (len(days), len(entries))
    present = np.zeros(shape, dtype=bool)
    amount = np.full(shape, 4, dtype=np.uint8)
    arrays = [[np.full(shape, default, dtype=dtype) for default, dtype in
               ((0, np.uint8), (0, np.uint8), (3, np.uint8), (np.nan, np.float64))]
              for _ in LANES]
    boards = np.array([BOARDS.index(e["board"]) for e in entries])
    records = []
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn"),
                             initializer=init, initargs=(days,)) as pool:
        for col, result in enumerate(pool.map(symbol, entries, chunksize=16)):
            audit, row, buckets, lanes = result
            records.append(audit)
            present[row, col] = True
            amount[row, col] = buckets
            for target, lane_data in zip(arrays, lanes, strict=(len(row) != 0)):
                for dest, observations in zip(target, lane_data, strict=True):
                    dest[row, col] = observations
    return records, {name: {"by_session": daily, "by_window_and_temperature": summarize(daily)}
                     for name, lane in zip(LANES, arrays, strict=True)
                     if (daily := session_metrics(days, boards, present, amount, lane, 200))}
