"""Frozen B1-47 staggered short-horizon books and OOS diagnostics."""

from dataclasses import dataclass
from itertools import product
import math
import multiprocessing as mp
import os

import numpy as np
from scipy.special import ndtr, ndtri
from scipy.stats import kurtosis, skew


HORIZONS = (2, 3, 5)
HEADS = ("REG_RANK", "CLF_WIN", "HYBRID_50_50")
HEAD_SCORE = dict(zip(HEADS, ("reg", "p_win", "hybrid"), strict=True))
TOP_COUNTS = (3, 5)
EXITS = ("FIXED_TH", "EARLY_STOP_D2")
CASH_POLICIES = ("ALWAYS", "R67_HALF_TOP2")
FEES = (40, 60)
INITIAL = 1_000_000.0
WORKERS = 18
TOP5_LIVE_FIRST = 20261104
LIVE_LAST = 20261203
OOS_FIRST = 20230103
HISTORY_LAST = 20261201
DESIGN_LAST = 20251231
BREADTH = 2
BEAR = .35
ICE = .20
FAMILY_SIZE = 72
BOOTSTRAP_BLOCK = 20
BOOTSTRAP_TRIALS = 10_000
BOOTSTRAP_SEED = 20261204
MIN_BOOTSTRAP_OBSERVATIONS = 20


@dataclass(frozen=True)
class Arm:
    horizon: int
    head: str
    top: int
    exit_rule: str
    cash_policy: str

    @property
    def key(self):
        return f"T{self.horizon}_{self.head}_TOP{self.top}_{self.exit_rule}_{self.cash_policy}"


ARMS = tuple(Arm(*spec) for spec in product(HORIZONS, HEADS, TOP_COUNTS, EXITS, CASH_POLICIES))
DESIGN = {h: Arm(h, "HYBRID_50_50", 5, "FIXED_TH", "ALWAYS") for h in HORIZONS}
ANCHOR = DESIGN[5]
_REPLAY_CONTEXT = None


def signal_days(history, first=OOS_FIRST, last=HISTORY_LAST):
    dates = np.asarray(history["calendar"])
    return np.flatnonzero((dates >= first) & (dates <= last))


def _market_regime(values):
    numbers = []
    for item in values:
        if isinstance(item, str):
            numbers.append(int(item[1:]) if item in {"R6", "R7"} else -1)
        else:
            numbers.append(item)
    return np.asarray(numbers)


def rank_days(history, prediction, head, market_days):
    """Only rank observable signal-close rows; chronology cannot change these ranks."""
    scores = np.asarray(prediction[HEAD_SCORE[head]])
    signal = history["signal"]
    row_codes = np.asarray(history["codes"])[history["code"]]
    pool = np.flatnonzero(np.isfinite(scores) & (signal >= market_days[0]) & (signal <= market_days[-1]))
    order = np.lexsort((row_codes[pool], -scores[pool], signal[pool]))
    sorted_rows = pool[order]
    boundaries = np.searchsorted(signal[sorted_rows], np.r_[market_days, market_days[-1] + 1])
    return tuple(sorted_rows[a:b][:5] for a, b in zip(boundaries[:-1], boundaries[1:], strict=True))


def pressure_days(history, prediction, top5, market_days):
    """Thresholds are frozen in each fold; no OOS re-estimation."""
    regime = _market_regime(history["regime"])
    p_win = np.asarray(prediction["p_win"])
    cut = np.asarray(prediction["stress_probability_cut"])
    row_axis = len(cut) == len(p_win)
    pressure = np.zeros(len(market_days), dtype=np.bool_)
    for i, (day, rows) in enumerate(zip(market_days, top5, strict=True)):
        if regime[day] not in (6, 7) or len(rows) < 5:
            continue
        threshold = cut[rows[:5]] if row_axis else cut[day]
        values = p_win[rows[:5]]
        if np.all(np.isfinite(threshold)) and np.all(np.isfinite(values)):
            if not np.all(threshold == np.asarray(threshold).flat[0]):
                raise RuntimeError("B147_BEAR_CUT_INCONSISTENT_FOR_SAME_DAY")
            pressure[i] = float(values.mean()) < float(np.asarray(threshold).flat[0])
    return pressure


def _positive_price(value):
    return math.isfinite(value) and value > 0


def _price_factor(history, symbol, date, entry, current):
    if not (_positive_price(entry) and _positive_price(current)):
        return None
    scale = float(history["action_scale"][symbol, date])
    shift = float(history["action_shift"][symbol, date])
    basis = entry * scale + shift
    restated = current * scale + shift
    if not (_positive_price(basis) and _positive_price(restated)):
        return None
    return restated / basis


def _mark_multiplier(history, symbol, mark_day, entry):
    price = float(history["market_close"][symbol, mark_day])
    return _price_factor(history, symbol, mark_day, entry, price)


def _maturity(history, arm, row, cutoff, fee):
    """Return actual exit index, open/close timing and fee-adjusted gross multiplier."""
    horizon = arm.horizon
    row_day = int(history["signal"][row])
    scheduled = row_day + horizon
    fixed_day = int(history["exit"][horizon][row])
    fixed_price = float(history["exit_price"][horizon][row])
    early = arm.exit_rule == "EARLY_STOP_D2" and bool(history["early_trigger"][row])
    if early:
        exit_day = int(history["early_exit"][horizon][row])
        price = float(history["early_exit_price"][horizon][row])
        on_open = True
        benchmark = float(history["benchmark_early"][row_day])
        benchmark_exit = int(history["benchmark_early_exit"][row_day])
    else:
        exit_day, price = fixed_day, fixed_price
        on_open = exit_day > scheduled
        benchmark = float(history["benchmark"][horizon][row_day])
        benchmark_exit = int(history["benchmark_exit"][horizon][row_day])
    if exit_day < 0 or exit_day > cutoff:
        return -1, on_open, None, None
    symbol = int(history["code"][row])
    entry = float(history["market_open"][symbol, row_day + 1])
    gross = _price_factor(history, symbol, exit_day, entry, price)
    if exit_day < (row_day + 2 if early else scheduled) or gross is None:
        raise RuntimeError("B147_MATURE_PATH_INVALID")
    side = fee / 20_000.
    net = gross * ((1. - side) / (1. + side))
    if math.isfinite(benchmark) and benchmark > -1 and 0 <= benchmark_exit <= cutoff:
        # Signed benchmarks are 40bp roundtrip; restate fee for the corresponding replay.
        benchmark = (benchmark + 1) * ((1 - side) / (1 + side)) * (1.002 / .998) - 1
    else:
        benchmark = None
    return exit_day, on_open, net, benchmark


@dataclass
class Lot:
    row: int
    code: int
    signal_day: int
    buy_day: int
    initial_open: float
    cost: float
    current_mark: float
    exit_day: int
    on_open: bool
    net_exit_multiplier: float | None
    benchmark: float | None


def _settle(lot, side, date, cash, sleeve, records):
    value = lot.cost * lot.net_exit_multiplier
    cash[sleeve] += value
    records.append((lot.row, lot.signal_day, lot.buy_day, date, lot.cost,
                    value / lot.cost - 1., lot.benchmark, value * side / (1. - side)))


def replay(history, arm, fee, market_days, picks, pressure):
    """Trade exactly each day's frozen ranks in one sleeve, with no sleeve cash transfers."""
    if fee not in FEES or not len(market_days) or np.any(np.diff(market_days) != 1):
        raise ValueError("B147_REPLAY_DAYS_OR_FEES")
    start, end = int(market_days[0]), int(market_days[-1])
    h = arm.horizon
    side = fee / 20_000.
    cash = np.full(h, INITIAL / h, dtype=np.float64)
    holdings = [[] for _ in range(h)]
    nav, cash_path, open_positions = np.zeros((3, len(market_days), h), dtype=np.float64)
    reported_picks, targeted, filled, rejected = np.zeros((4, len(market_days)), dtype=np.int16)
    attempted = np.zeros(len(market_days), dtype=np.bool_)
    order_value, entry_fees, stress = np.zeros((3, len(market_days)), dtype=np.float64)
    records = []
    fill_records = []
    day_pick_rows = []
    for local, day in enumerate(market_days):
        half = arm.cash_policy == "R67_HALF_TOP2" and pressure[local]
        target = 2 if half else arm.top
        selected = picks[local][:target]
        day_pick_rows.append(selected)
        reported_picks[local] = len(selected)
        targeted[local] = target
        stress[local] = half
        for sleeve, lots in enumerate(holdings):
            retained = []
            for lot in lots:
                if lot.on_open and lot.exit_day == day:
                    _settle(lot, side, day, cash, sleeve, records)
                else:
                    retained.append(lot)
            holdings[sleeve] = retained

        if local:
            signal_local = local - 1
            sleeve = signal_local % h
            selected = day_pick_rows[signal_local]
            attempted[signal_local] = True
            quota = cash[sleeve] * (.5 if stress[signal_local] else 1.) / int(targeted[signal_local])
            for row in selected:
                symbol = int(history["code"][row])
                opened = float(history["market_open"][symbol, day])
                if (not history["buy_open"][symbol, day] or not _positive_price(opened)
                        or quota <= 0):
                    rejected[signal_local] += 1
                    continue
                exit_day, on_open, paid_exit, benchmark = _maturity(history, arm, row, end, fee)
                cash[sleeve] -= quota
                if cash[sleeve] < -1e-7:
                    raise RuntimeError("B147_NEGATIVE_SLEEVE_CASH")
                if abs(cash[sleeve]) < 1e-7:
                    cash[sleeve] = 0.
                entry_fees[signal_local] += quota * side / (1. + side)
                order_value[signal_local] += quota / (1. + side)
                filled[signal_local] += 1
                fill_records.append((int(row), int(day - 1), int(day)))
                holdings[sleeve].append(Lot(int(row), symbol, int(day - 1), int(day), opened, quota,
                                            quota / (1. + side), exit_day, on_open, paid_exit, benchmark))

        # Closing sales cannot fund this morning's purchases.
        for sleeve, lots in enumerate(holdings):
            retained = []
            for lot in lots:
                if not lot.on_open and lot.exit_day == day:
                    _settle(lot, side, day, cash, sleeve, records)
                else:
                    marked = _mark_multiplier(history, lot.code, day, lot.initial_open)
                    if marked is not None:
                        lot.current_mark = lot.cost / (1. + side) * marked
                    retained.append(lot)
            holdings[sleeve] = retained
            open_positions[local, sleeve] = len(retained)
            cash_path[local, sleeve] = cash[sleeve]
            nav[local, sleeve] = cash[sleeve] + sum(lot.current_mark for lot in retained)

    total_nav = nav.sum(axis=1)
    if not np.all(np.isfinite(total_nav) & (total_nav > 0)):
        raise RuntimeError("B147_REPLAY_INVALID_ACCOUNT_NAV")
    daily = total_nav / np.r_[INITIAL, total_nav[:-1]] - 1.
    records.sort(key=lambda entry: (entry[1], entry[0], entry[3]))
    return dict(daily=daily, nav=nav, cash_path=cash_path, open_positions=open_positions,
                reported_picks=reported_picks, targeted=targeted, filled=filled, rejected=rejected,
                attempted=attempted, records=records, pick_rows=day_pick_rows, fill_records=fill_records,
                stress=stress.astype(bool), entry_fees=entry_fees, order_value=order_value,
                first_index=start, last_index=end, worker_pid=os.getpid())


def _drawdown(total):
    nav = np.r_[1., total]
    return float(np.min(nav / np.maximum.accumulate(nav) - 1.))


def _trade_metrics(records, values):
    mature = len(records)
    if not mature:
        return {"filled_mature_trades": 0, "benchmark_comparable_trades": 0, "absolute_win": None,
                "beat_all_a_win": None, "avg_win_over_avg_loss": None, "trade_net_mean": None,
                "median_filled_amount20": None}
    pnl = np.asarray([r[5] for r in records], dtype=np.float64)
    benchmark = np.asarray([np.nan if r[6] is None else r[6] for r in records], dtype=np.float64)
    has_benchmark = np.isfinite(benchmark)
    win, loss = pnl[pnl > 0], pnl[pnl < 0]
    return {"filled_mature_trades": mature, "benchmark_comparable_trades": int(has_benchmark.sum()),
            "absolute_win": float(np.mean(pnl > 0)),
            "beat_all_a_win": float(np.mean(pnl[has_benchmark] > benchmark[has_benchmark]))
            if np.any(has_benchmark) else None,
            "avg_win_over_avg_loss": float(win.mean() / -loss.mean()) if len(win) and len(loss) else None,
            "trade_net_mean": float(pnl.mean()), "median_filled_amount20": float(np.median(values))}


def _tier_metrics(replayed, selected, day_mask, records, amount20, lower, upper, include_upper=False):
    def tier(rows):
        vals = amount20[rows]
        return (vals >= lower) & ((vals <= upper) if include_upper else (vals < upper))

    pick_flags = [np.any(tier(rows)) for rows in selected]
    fill_rows = [(row, day) for row, day, _ in replayed["fill_records"]
                 if day_mask[day - replayed["first_index"]] and bool(tier(row))]
    mature = [row for row in records if bool(tier(row[0]))]
    return {"pick_days": int(np.sum(pick_flags)), "pick_days_over_qualified":
            float(np.mean(pick_flags)) if pick_flags else None, "fills": len(fill_rows),
            "filled_signal_days": len({day for _, day in fill_rows}),
            **_trade_metrics(mature, amount20[[r[0] for r in mature]])}


def metrics(replayed, mask, amount20):
    days = int(mask.sum())
    r = np.asarray(replayed["daily"])[mask]
    comp = np.cumprod(1 + r)
    cagr = float(comp[-1] ** (252. / days) - 1) if days else None
    dd = _drawdown(comp) if days else None
    records = [r for r in replayed["records"] if mask[r[1] - replayed["first_index"]]]
    fill_rows = [r[0] for r in replayed["fill_records"] if mask[r[1] - replayed["first_index"]]]
    vals = amount20[np.asarray(fill_rows, dtype=np.int64)]
    selects = [replayed["pick_rows"][i] for i in np.flatnonzero(mask)]
    n_picks = replayed["reported_picks"][mask]
    observed = replayed["attempted"][mask]
    qualified_fills = replayed["filled"][mask]
    trade_results = _trade_metrics(records, amount20[np.asarray([r[0] for r in records], dtype=np.int64)])
    return {"days": days, "selected_days": int(np.count_nonzero(n_picks)),
            "full_target_pick_days": int(np.count_nonzero(n_picks >= replayed["targeted"][mask])),
            "any_pick_coverage": float(np.mean(n_picks > 0)) if days else None,
            "pick_coverage": float(np.mean(n_picks >= replayed["targeted"][mask])) if days else None,
            "actual_entry_coverage": float(np.mean(qualified_fills[observed] > 0)) if observed.any() else None,
            "observed_entry_signal_days": int(observed.sum()),
            "stress_days": int(np.count_nonzero(replayed["stress"][mask])),
            "selected_rows": int(np.sum(n_picks)), "filled_trades": int(np.sum(qualified_fills)),
            "entry_rejects": int(np.sum(replayed["rejected"][mask])),
            "terminal_open_trade_count": int(np.sum(qualified_fills)) - len(records),
            "cagr": cagr, "maxdd": dd, "calmar": cagr / -dd if dd is not None and dd < 0 else None,
            "return": float(comp[-1] - 1) if days else None, **trade_results,
            "median_filled_amount20": float(np.median(vals)) if len(vals) else None,
            "notional_bought": float(np.sum(replayed["order_value"][mask])),
            "fees_paid_entry": float(np.sum(replayed["entry_fees"][mask])),
            "fees_paid_exit": float(sum(r[7] for r in records)),
            "amount20_tiers": {
                "LIGHT_50M_LT150M": _tier_metrics(replayed, selects, mask, records, amount20, 50e6, 150e6),
                "MID_150M_TO500M": _tier_metrics(replayed, selects, mask, records, amount20, 150e6, 500e6, True),
            }}


def slice_masks(history, market_days):
    dates = np.asarray(history["calendar"])[market_days]
    b60 = np.asarray(history["market"])[market_days, BREADTH]
    design = dates <= DESIGN_LAST
    bear = np.isfinite(b60) & (b60 < BEAR)
    ice = np.isfinite(b60) & (b60 < ICE)
    masks = {
        "OOS_2023_2026": np.ones(len(dates), dtype=bool),
        "BEAR_B60_LT35": bear, "ICE_B60_LT20": ice,
        "MICROCAP_STAMPEDE_2024_JAN_FEB": (dates >= 20240101) & (dates <= 20240229),
        "LIVE_MONTH_2026_NOV": (dates >= 20261101) & (dates <= 20261130),
    }
    masks.update({str(year): dates // 10000 == year for year in (2023, 2024, 2025, 2026)})
    masks.update({"DESIGN_ICE": design & ice, "DESIGN_BEAR": design & bear})
    return masks


def bh_adjust(p):
    order = np.argsort(p, kind="stable")
    n = len(order)
    sorted_q = np.asarray(p)[order] * n / np.arange(1, n + 1)
    adjusted = np.empty(n, dtype=np.float64)
    adjusted[order] = np.minimum.accumulate(sorted_q[::-1])[::-1].clip(0, 1)
    return adjusted


def paired_audit(daily, baseline, seed=BOOTSTRAP_SEED):
    """Compare all 71 alternatives against one fixed same-date return stream."""
    n, m = daily.shape
    result = {"family_size": m - 1, "actual_trials": BOOTSTRAP_TRIALS, "matched_sessions": n,
              "status": "EVALUATED", "raw_p": [None] * m, "adjusted_q": [None] * m}
    if n <= MIN_BOOTSTRAP_OBSERVATIONS:
        result.update(status="INSUFFICIENT_SESSIONS", actual_trials=0)
        return result
    challenges = np.flatnonzero(np.arange(m) != baseline)
    diff = daily[:, challenges] - daily[:, baseline, None]
    observed = diff.mean(axis=0)
    centered = diff - observed
    copied = np.concatenate((centered, centered[:BOOTSTRAP_BLOCK]))
    prefix = np.vstack((np.zeros(len(challenges)), np.cumsum(copied, axis=0)))
    full_blocks, tail = divmod(n, BOOTSTRAP_BLOCK)
    bounds = np.arange(n)
    full = prefix[bounds + BOOTSTRAP_BLOCK] - prefix[bounds]
    rem = prefix[bounds + tail] - prefix[bounds] if tail else None
    exceed = np.zeros(len(challenges), dtype=np.int32)
    random = np.random.default_rng(seed)
    for offset in range(0, BOOTSTRAP_TRIALS, 250):
        samples = min(250, BOOTSTRAP_TRIALS - offset)
        starts = random.integers(0, n, size=(samples, full_blocks + (tail > 0)))
        sums = full[starts[:, :full_blocks]].sum(axis=1)
        if tail:
            sums += rem[starts[:, -1]]
        exceed += np.sum(sums / n >= observed, axis=0)
    raw = (exceed + 1.) / (BOOTSTRAP_TRIALS + 1.)
    q = bh_adjust(raw)
    for i, value, adj in zip(challenges, raw, q, strict=True):
        result["raw_p"][int(i)] = float(value)
        result["adjusted_q"][int(i)] = float(adj)
    return result


def dsr_audit(daily):
    """Bailey/LP deflation, Gaussian expected maximum across declared 40bp arms."""
    n, arms = daily.shape
    result = {"n_trials_declared": arms, "valid_census": 0, "status": "EVALUATED",
              "deflated_sharpe": [None] * arms, "mean_abs_off_diagonal_corr": None}
    if n < 4:
        result["status"] = "INSUFFICIENT_SESSIONS"
        return result
    sd = daily.std(axis=0, ddof=1)
    active = np.isfinite(sd) & (sd > 0)
    census = int(np.sum(active))
    result["valid_census"] = census
    if census < 2:
        result["status"] = "INSUFFICIENT_VALID_ARM_PATHS"
        return result
    # The declared search space remains fixed if a valid-path Sharpe is undefined.
    values = daily[:, active]
    sharpe = values.mean(axis=0) / sd[active]
    sigma = sharpe.std(ddof=1)
    gamma = .5772156649015329
    hurdle = sigma * ((1 - gamma) * ndtri(1 - 1 / arms) + gamma * ndtri(1 - 1 / (arms * math.e)))
    variance = 1 - skew(values, axis=0, bias=False) * sharpe
    variance += (kurtosis(values, axis=0, fisher=False, bias=False) - 1) * sharpe ** 2 / 4
    with np.errstate(invalid="ignore", divide="ignore"):
        z = (sharpe - hurdle) * np.sqrt(n - 1) / np.sqrt(variance)
    result["benchmark_max_null_sharpe_daily"] = float(hurdle)
    corr = np.corrcoef(values, rowvar=False)
    off_diagonal = corr[np.triu_indices(census, 1)]
    denom = len(off_diagonal)
    result["mean_abs_off_diagonal_corr"] = float(np.sum(np.abs(off_diagonal)) / denom) if denom else None
    for i, value in zip(np.flatnonzero(active), ndtr(z), strict=True):
        if np.isfinite(value):
            result["deflated_sharpe"][int(i)] = float(value)
    return result


def select_design(results):
    def candidate(h):
        records = results[(DESIGN[h], 40)]["slices"]
        ice = records["DESIGN_ICE"]
        bear = records["DESIGN_BEAR"]
        return {"horizon": h, "ice_days": ice["days"], "ice_coverage": ice["pick_coverage"],
                "ice_calmar": ice["calmar"], "bear_calmar": bear["calmar"],
                "bear_absolute_win": bear["absolute_win"]}

    tests = [candidate(h) for h in HORIZONS]
    eligible = [t for t in tests if t["ice_days"] >= 20 and (t["ice_coverage"] or 0) >= .8
                and t["ice_calmar"] is not None]
    pool = eligible or [t for t in tests if any(t[m] is not None for m in (
        "ice_calmar", "bear_calmar", "bear_absolute_win"))]
    if not pool:
        raise RuntimeError("B147_NO_EVALUABLE_DESIGN_HORIZON")

    def key(record):
        metrics = (record[m] for m in ("ice_calmar", "bear_calmar", "bear_absolute_win"))
        return (*[x if x is not None else -math.inf for x in metrics], -record["horizon"])

    winner = max(pool, key=key)
    return {"winner_horizon": winner["horizon"], "arm": DESIGN[winner["horizon"]].key,
            "last_design_signal_date": DESIGN_LAST,
            "candidates": tests, "coverage_fallback_used": not bool(eligible)}


def _fee_run(job):
    arm, fee, design_only = job
    history, days, masks, cached = _REPLAY_CONTEXT
    ranking, pressure = cached[arm.horizon, arm.head]
    if design_only:
        end = int(np.searchsorted(history["calendar"][days], DESIGN_LAST, side="right"))
        days = days[:end]
        ranking, pressure = ranking[:end], pressure[:end]
        masks = {name: mask[:end] for name, mask in masks.items() if name.startswith("DESIGN_")}
    else:
        masks = {name: mask for name, mask in masks.items() if not name.startswith("DESIGN_")}
    book = replay(history, arm, fee, days, ranking, pressure)
    arm_metrics = {name: metrics(book, mask, history["amount20"]) for name, mask in masks.items()}
    end_book_cash = book["cash_path"][-1]
    end_book_nav = book["nav"][-1]
    receipt = {"initial_each": INITIAL / arm.horizon,
               "initial_total": INITIAL, "final_cash": end_book_cash.tolist(),
               "final_nav": end_book_nav.tolist(), "final_total_nav": float(end_book_nav.sum()),
               "final_open_lots": book["open_positions"][-1].astype(int).tolist(),
               "inter_sleeve_transfers": 0, "cash_funded_at_open": True, "daily_nav_marked": True,
               "min_sleeve_cash": float(np.min(book["cash_path"])), "worker_pid": book["worker_pid"]}
    return job, {"slices": arm_metrics, "daily": book["daily"], "ledger": receipt}


def replay_all(history, predictions, workers=WORKERS, *, progress=None):
    global _REPLAY_CONTEXT
    days = signal_days(history)
    if len(days) != 947 or days[0] < 1 or len(ARMS) != FAMILY_SIZE:
        raise RuntimeError("B147_SIGNED_HISTORICAL_OOS_AXIS")
    masks = slice_masks(history, days)
    cached = {}
    for horizon, head in product(HORIZONS, HEADS):
        prediction = predictions[horizon]
        ranking = rank_days(history, prediction, head, days)
        # The proposed basket controls its own Top5 risk gate without looking at D+1.
        cached[horizon, head] = ranking, pressure_days(history, prediction, ranking, days)

    jobs = [(*x, False) for x in product(ARMS, FEES)]
    jobs.extend((DESIGN[h], 40, True) for h in HORIZONS)
    _REPLAY_CONTEXT = history, days, masks, cached
    main, design = {}, {}
    try:
        # Fork an already resident numeric market projection. Children only read shared source arrays.
        with mp.get_context("fork").Pool(workers) as pool:
            for i, (job, data) in enumerate(pool.imap_unordered(_fee_run, jobs, chunksize=1), start=1):
                arm, fee, design_only = job
                if design_only:
                    design[arm, fee] = data
                else:
                    main[arm, fee] = data
                if progress and (i % 18 == 0 or i == len(jobs)):
                    progress("B147_REPLAY_PROGRESS", done=i, jobs=len(jobs))
    finally:
        _REPLAY_CONTEXT = None
    if len(main) != len(ARMS) * len(FEES) or len(design) != len(HORIZONS):
        raise RuntimeError("B147_MISSING_ARM_REPLAYS")
    return main, select_design(design), days, masks


def _top_gain(fits, arm, window):
    totals = {}
    models = 0
    for fit in fits:
        intent = fit["intent"]
        if int(intent["horizon"]) != arm.horizon:
            continue
        if arm.head != "HYBRID_50_50" and intent["head"] != arm.head:
            continue
        if window in {"2023", "2024", "2025", "2026"} and int(intent["year"]) != int(window):
            continue
        if window == "MICROCAP_STAMPEDE_2024_JAN_FEB" and int(intent["year"]) != 2024:
            continue
        if window == "LIVE_MONTH_2026_NOV" and int(intent["year"]) != 2026:
            continue
        if window in {"BEAR_B60_LT35", "ICE_B60_LT20"} and intent["regime"] != "BEAR":
            continue
        gains = fit["gain_by_feature"]
        total = sum(gains.values())
        if total > 0:
            models += 1
            for name, gain in gains.items():
                totals[name] = totals.get(name, 0.) + float(gain / total)
    return [[name, value / models] for name, value
            in sorted(totals.items(), key=lambda entry: (-entry[1], entry[0]))[:5]]


def summarize(history, predicted, fits, progress=None):
    """Construct the auditable compact history result; live state is a separate invocation."""
    result, design, days, masks = replay_all(history, predicted, progress=progress)
    daily40 = np.column_stack([result[arm, 40]["daily"] for arm in ARMS])
    anchor = ARMS.index(ANCHOR)
    audit = {}
    for name, mask in masks.items():
        if name.startswith("DESIGN_"):
            continue
        fit_input = daily40[mask]
        audit[name] = {"bh": paired_audit(fit_input, anchor), "dsr": dsr_audit(fit_input)}
    payoffs = {}
    for arm_idx, arm in enumerate(ARMS):
        top_gain = {name: _top_gain(fits, arm, name)
                    for name in audit}
        fees = {}
        for fee in FEES:
            data = result[arm, fee]
            metrics_used = data["slices"]
            for name, row in metrics_used.items():
                row["bh_q_40bp"] = audit[name]["bh"]["adjusted_q"][arm_idx]
                row["raw_p_40bp"] = audit[name]["bh"]["raw_p"][arm_idx]
                row["dsr_40bp"] = audit[name]["dsr"]["deflated_sharpe"][arm_idx]
            fees[str(fee)] = {"slices": metrics_used, "ledger": data["ledger"]}
        payoffs[arm.key] = {"horizon": arm.horizon, "head": arm.head, "top_n": arm.top,
                            "exit": arm.exit_rule, "stress_policy": arm.cash_policy,
                            "top_five_gain_share": top_gain, "fees": fees}

    # The fit review can independently reproduce every paired audit from this compact matrix.
    return {"accounts": payoffs, "design_selection": design, "statistical_audits": audit,
            "return_axis": {"date": history["calendar"][days].tolist(), "arm": [arm.key for arm in ARMS],
                            "masked_day_indices": {name: np.flatnonzero(mask).tolist() for name, mask in masks.items()}},
            "daily_return_40bp": daily40,
            "b60_unknown_oos_days": int(np.count_nonzero(~np.isfinite(history["market"][days, BREADTH])))}


def fixed_sample_rows(history, horizon, prediction, drivers, first=TOP5_LIVE_FIRST, last=LIVE_LAST):
    """Signal-close choices plus only those realized outcomes observable by source cutoff."""
    days = signal_days(history, first, last)
    rows = []
    if not len(days):
        return rows
    ranked = rank_days(history, prediction, "HYBRID_50_50", days)
    cutoff_index = len(history["calendar"]) - 1
    names_source = history.get("names_source")
    for day, selected in zip(days, ranked, strict=True):
        date = int(history["calendar"][day])
        breadth = float(history["market"][day, BREADTH])
        for rank, row in enumerate(selected, 1):
            code = int(history["code"][row])
            entry = int(day + 1)
            exit_index = int(history["exit"][horizon][row])
            realized = float(history["returns"][horizon][row])
            if entry > cutoff_index:
                status = "PENDING_MATURITY"
            elif not math.isfinite(history["market_open"][code, entry]):
                new_partial_day = (history["calendar"][entry] > HISTORY_LAST
                                   and history.get("live_provenance", {}).get("status") == "PARTIAL")
                status = "PENDING_MATURITY" if new_partial_day else "NO_VERIFIED_D1_OPEN"
            elif not history["buy_open"][code, entry]:
                status = "D1_OPEN_NOT_EXECUTABLE"
            elif exit_index < 0 or exit_index > cutoff_index or not math.isfinite(realized):
                status = "PENDING_MATURITY"
            else:
                status = "MATURED"
            rows.append({"date": date, "rank": rank, "symbol": str(history["codes"][code]),
                         "name": str(history["names"][code]),
                         "name_source": str(names_source[code]) if names_source is not None else "CANNOT_CONFIRM",
                         "amount20_yi": float(history["amount20"][row] / 1e8),
                         "b60_pct": breadth * 100 if math.isfinite(breadth) else None,
                         "pred_win_prob": float(prediction["p_win"][row]),
                         "hybrid_score": float(prediction["hybrid"][row]),
                         "key_drivers": drivers(int(row)),
                         "d1_open_to_tH_net_ret_40bp": realized if status == "MATURED" else None,
                         "maturity_status": status, "horizon": horizon,
                         "actual_exit_date": int(history["calendar"][exit_index])
                         if status == "MATURED" else None,
                         "session_status": "PARTIAL" if date > HISTORY_LAST else "SIGNED_HISTORY"})
    return rows
