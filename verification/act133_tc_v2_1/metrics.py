"""Frozen V2.1/V1.5/common-pool evaluation and staggered five-seat cash paths."""

from dataclasses import dataclass
from math import ceil, sqrt

import numpy as np
import pandas as pd

from execution import HORIZONS, COSTS, OPEN, BLOCK, NOT_MATURED, MISSING, UNKNOWN, STATE_NAMES
from prior_bounded import BREADTH, V15, ROUTING, projected, digest

MODELS = ("V2.1", "V1.5", "BASE_UNIVERSE_EW")
WINDOWS = (("PERIOD", 2006, 2012), ("PERIOD", 2013, 2017), ("PERIOD", 2018, 2024),
           ("PERIOD", 2025, 2026), ("REFERENCE", 2013, 2026), ("REFERENCE", 2022, 2026),
           ("FULL", 2006, 2026))
PRIMARY_WINDOWS = ("2006-2026", "2022-2026")
PRIMARY_H = (4, 5)
BOOTSTRAP_COUNT = 4999
BLOCK_LENGTH = 40
TAIL = .05 / (len(PRIMARY_H) * len(PRIMARY_WINDOWS))


def context(market):
    breadth = pd.read_csv(BREADTH, dtype={"trade_date": str})
    bdates = pd.DatetimeIndex(pd.to_datetime(breadth.trade_date, format="%Y%m%d"))
    denom = breadth.valid_b60.to_numpy()
    b = np.divide(breadth.above_ma60.to_numpy(), denom, out=np.full(len(denom), np.nan), where=denom > 0)
    previous = np.r_[np.full(5, np.nan), b[:-5]]
    regime = np.select([b < .20, b < .3491, b < .554590], [1, 2, 3], default=4)
    regime[(regime == 4) & (b < previous)] = 5
    regime[~np.isfinite(b) | ((regime >= 4) & ~np.isfinite(previous))] = 0
    pos = bdates.get_indexer(market.sessions)
    routing = pd.read_csv(ROUTING)
    if ((pos < 0).any() or not bdates[bdates >= market.sessions[0]].equals(market.sessions)
            or not pd.DatetimeIndex(pd.to_datetime(routing.trade_date)).equals(market.sessions)
            or not np.array_equal(routing.market_state, regime[pos])):
        raise RuntimeError("Five-state breadth-derived routing differs from the pinned sidecar or calendar")

    selected = []
    start = 0
    for frame in projected(V15, ["trade_date", "ts_code", "selected_rank"], "stage2", {}):
        end = start + len(frame)
        if (not np.array_equal(market.axis.get_indexer(frame.trade_date), market.pool_dates[start:end])
                or not np.array_equal(market.codes.get_indexer(frame.ts_code), market.pool_codes[start:end])):
            raise RuntimeError(f"V1.5 row keys differ from pinned pool at offset {start}")
        selected.append(frame.loc[frame.selected_rank.notna()])
        start = end
    if start != len(market.pool_codes):
        raise RuntimeError("V1.5 projected row count mismatch")
    old = pd.concat(selected, ignore_index=True)
    daily = old.groupby("trade_date", sort=False)
    if not np.array_equal(daily.size().reindex(market.sessions, fill_value=0), routing.selected_rows):
        raise RuntimeError("V1.5 daily selected count differs from frozen replay")
    picks = {}
    for session, frame in daily:
        frame = frame.sort_values("selected_rank")
        if len(frame) > 5 or not np.array_equal(frame.selected_rank, np.arange(1, len(frame)+1)):
            raise RuntimeError("Frozen V1.5 selected_rank does not form a 1-based prefix")
        picks[session] = market.codes.get_indexer(frame.ts_code)
    empty = np.array([], dtype=np.int64)
    return regime[pos], [picks.get(day, empty) for day in market.sessions], {
        "comparator_match_rows": start, "v1_5_frozen_selected_seats": len(old),
        "v1_5_seat_field": "selected_rank",
        "state_unknown_sessions": int((regime[pos] == 0).sum()),
    }


@dataclass
class Book:
    n: int

    def __post_init__(self):
        self.shape = (len(MODELS), len(HORIZONS), self.n)
        self.entry_counts = np.zeros((*self.shape, 5), dtype=np.int32)
        self.status_counts = np.zeros_like(self.entry_counts)
        self.hit = np.zeros((*self.shape, len(COSTS)), dtype=np.int32)
        self.hold = np.zeros(self.shape, dtype=np.int64)
        self.delayed = np.zeros(self.shape, dtype=np.int32)
        self.daily = np.full(self.shape, np.nan)
        self.seats = [[[] for _ in HORIZONS] for _ in MODELS[:2]]
        self.challenger = [[] for _ in HORIZONS]

    def append(self, d, m, hi, h, outcome):
        filled = outcome.status == OPEN
        usable = outcome.gross[filled]
        self.entry_counts[m, hi, d] = np.bincount(outcome.entry, minlength=5)
        self.status_counts[m, hi, d] = np.bincount(outcome.status, minlength=5)
        self.hold[m, hi, d] = outcome.holding[filled].sum()
        self.delayed[m, hi, d] = (outcome.holding[filled] > h).sum()
        if usable.size:
            self.daily[m, hi, d] = usable.mean()
            self.hit[m, hi, d] = (usable[:, None] > np.asarray(COSTS)[None, :] / 10000).sum(axis=0)
        if m < 2:
            self.seats[m][hi].append(usable)
        if m == 0:
            self.challenger[hi].append(outcome)


def evaluate(market, execution, candidate, old):
    book = Book(len(market.sessions))
    for d, market_index in enumerate(market.session_rows):
        lo, hi = market.offsets[market_index:market_index+2]
        ids = market.pool_codes[lo:hi]
        for h_index, h in enumerate(HORIZONS):
            book.append(d, 0, h_index, h, execution.label(d, candidate[d], h))
            book.append(d, 1, h_index, h, execution.label(d, old[d], h))
            book.append(d, 2, h_index, h, execution.label(d, ids, h))
        if (d + 1) % 1000 == 0 or d + 1 == book.n:
            print(f"OUTCOMES {d + 1}/{book.n}", flush=True)
    return book


def lower_bound(paired):
    """One-sided circular 40-session bootstrap, paired by signal day."""
    if np.isfinite(paired).sum() < 2 * BLOCK_LENGTH:
        return None
    rng = np.random.default_rng(133)
    draws = np.empty(BOOTSTRAP_COUNT)
    count = ceil(len(paired) / BLOCK_LENGTH)
    offsets = np.arange(BLOCK_LENGTH)
    for lo in range(0, BOOTSTRAP_COUNT, 64):
        hi = min(lo + 64, BOOTSTRAP_COUNT)
        starts = rng.integers(0, len(paired), size=(hi-lo, count, 1))
        slots = ((starts + offsets) % len(paired)).reshape(hi-lo, -1)[:, :len(paired)]
        vals = paired[slots]
        support = np.isfinite(vals).sum(axis=1)
        draws[lo:hi] = np.divide(np.nansum(vals, axis=1), support,
                                 out=np.full(hi-lo, np.nan), where=support > 0)
    return float(np.nanquantile(draws, TAIL))


def masks(sessions, regime):
    years = sessions.year.to_numpy()
    for scope, start, stop in WINDOWS:
        yield scope, f"{start}-{stop}", "ALL", (years >= start) & (years <= stop)
    for year in sorted(set(years)):
        for code in range(1, 6):
            yield "ANNUAL_BY_REGIME", str(year), f"R{code}", (years == year) & (regime == code)


def ratio(a, b):
    return float(a/b) if b else None


def ret_stats(gross):
    if not len(gross):
        return [None] * 4
    lo, hi = np.quantile(gross, [.01, .99])
    tail = max(1, ceil(len(gross)*.05))
    return np.array([gross.mean(), np.median(gross), np.clip(gross, lo, hi).mean(),
                     np.partition(gross, tail-1)[:tail].mean()]) * 10000


def summarize(book, sessions, regime):
    records = []
    for scope, window, mode, mask in masks(sessions, regime):
        days = np.flatnonzero(mask)
        for m, model in enumerate(MODELS):
            for hi, h in enumerate(HORIZONS):
                daily = book.daily[m, hi, mask]
                if m < 2:
                    gross = np.concatenate([book.seats[m][hi][d] for d in days]) if len(days) else np.array([])
                else:
                    gross = daily[np.isfinite(daily)]
                entry_by_day = book.entry_counts[m, hi, mask]
                entry = entry_by_day.sum(axis=0, dtype=np.int64)
                status = book.status_counts[m, hi, mask].sum(axis=0, dtype=np.int64)
                diff = daily - book.daily[2, hi, mask]
                joint = np.isfinite(diff)
                is_primary = m == 0 and window in PRIMARY_WINDOWS and h in PRIMARY_H
                bound = lower_bound(diff) if is_primary else None
                stats = ret_stats(gross)
                for ci, cost in enumerate(COSTS):
                    net, med, winsor, es05 = [float(v - cost) if v is not None else None for v in stats]
                    records.append({
                        "scope": scope, "window": window, "regime": mode, "model": model,
                        "horizon": h, "round_trip_bps": cost, "calendar_days": len(days),
                        "signal_days": int(entry_by_day.sum(axis=1).astype(bool).sum()),
                        "signal_seats": int(entry.sum()), "entered_seats": int(entry[OPEN]),
                        "filled_seats": int(status[OPEN]), "unfillable_d1_seats": int(entry[BLOCK]),
                        "unfillable_d1_denominator": int(entry[OPEN] + entry[BLOCK]),
                        "unfillable_d1_rate": ratio(entry[BLOCK], entry[OPEN] + entry[BLOCK]),
                        "missing_d1": int(entry[MISSING]), "unknown_d1": int(entry[UNKNOWN]),
                        "missing_or_unknown_exit": int(status[MISSING] + status[UNKNOWN] - entry[MISSING] - entry[UNKNOWN]),
                        "not_matured_seats": int(status[NOT_MATURED]),
                        "delayed_filled_seats": int(book.delayed[m, hi, mask].sum()),
                        "net_mean_bp": net, "net_median_bp": med, "winsor1_mean_bp": winsor,
                        "ES05_bp": es05, "paired_days": int(joint.sum()),
                        "paired_excess_vs_ew_bp": float(np.mean(diff[joint]) * 10000) if joint.any() else None,
                        "paired_familywise_lower_bp": bound * 10000 if bound is not None else None,
                        "hit_rate": ratio(book.hit[m, hi, mask, ci].sum(), status[OPEN] + entry[BLOCK]),
                        "avg_hold_days": ratio(book.hold[m, hi, mask].sum(), status[OPEN]),
                    })
    return pd.DataFrame.from_records(records)


def gates(summary):
    rows = []
    for window in PRIMARY_WINDOWS:
        for h in PRIMARY_H:
            sub = summary.loc[(summary.model == "V2.1") & (summary.window == window)
                              & (summary.horizon == h)].set_index("round_trip_bps")
            result = pd.to_numeric(pd.Series([sub.loc[40, "net_mean_bp"], sub.loc[60, "net_mean_bp"],
                                              sub.loc[40, "paired_excess_vs_ew_bp"],
                                              sub.loc[40, "paired_familywise_lower_bp"]]), errors="coerce").to_numpy(dtype=float)
            conditions = np.array(result) > [15, 0, 0, 0]
            rows.append(dict(zip(
                ("window", "horizon", "net40_bp", "net60_bp", "paired_excess_bp", "lower_bp", "economic_pass"),
                (window, h, *(v if np.isfinite(v) else None for v in result), bool(conditions.all())), strict=True)))
    return rows


def curve(sessions, ledgers, h, cost, route):
    """Use ACT-132's h staggered sleeves and fixed five seats with cash settlement."""
    n = len(sessions)
    # Slots retain ACT-132's five-seat denominator within each staggered sleeve.
    cash = np.full(h, 1.0 / h, dtype=np.float64)
    principal = np.zeros((h, 5), dtype=np.float64)
    settlements = [[] for _ in range(n)]
    nav = np.zeros(n, dtype=np.float64)
    cash_path = np.zeros(n, dtype=np.float64)
    unresolved_principal = np.zeros(n, dtype=np.float64)
    counts = dict.fromkeys(("issued_seats", "entry_known_unfillable", "entry_quote_gaps",
                           "unmatured_d1_seats", "settled_trades", "unresolved_exit_quote_gaps",
                           "unmatured_open_trades", "blocked_slot_reuse", "delayed_settled_trades"), 0)
    settlements_gap = np.zeros(n, dtype=np.float64)
    gap_tied = 0.0
    fee_fraction = float(cost) / 10000.0
    for i in range(n):
        for sleeve, seat, gross, delayed in settlements[i]:
            cash[sleeve] += principal[sleeve, seat] * (1.0 + gross - fee_fraction)
            principal[sleeve, seat] = 0.0
            counts["settled_trades"] += 1
            counts["delayed_settled_trades"] += delayed
        d = i - 1
        if d >= 0 and route[d]:
            sleeve = d % h
            observation = ledgers[d]
            counts["issued_seats"] += len(observation.entry)
            seat_size = min((cash[sleeve] + principal[sleeve].sum()) / 5,
                            cash[sleeve] / max(1, int(np.count_nonzero(principal[sleeve] == 0))))
            for seat, ea in enumerate(observation.entry):
                if principal[sleeve, seat] > 0 or seat_size <= 0:
                    counts["blocked_slot_reuse"] += 1
                    continue
                if ea != OPEN:
                    key = "entry_known_unfillable" if ea == BLOCK else "entry_quote_gaps"
                    counts[key] += 1
                    continue
                cash[sleeve] -= seat_size
                principal[sleeve, seat] = seat_size
                if observation.status[seat] == OPEN:
                    when = observation.exit_day[seat]
                    if not i < when < n:
                        raise RuntimeError("Funded trade settlement date is outside the future calendar")
                    settlements[when].append((sleeve, seat, observation.gross[seat],
                                              int(observation.holding[seat] > h)))
                elif observation.status[seat] == NOT_MATURED:
                    counts["unmatured_open_trades"] += 1
                else:
                    counts["unresolved_exit_quote_gaps"] += 1
                    # The slot is already tied. Record a data gap only when its
                    # frozen exit observation date has arrived.
                    when = int(observation.exit_day[seat])
                    if when < n:
                        settlements_gap[when] += seat_size
        gap_tied += settlements_gap[i]
        nav[i] = cash.sum() + principal.sum()
        cash_path[i] = cash.sum()
        unresolved_principal[i] = gap_tied
        if nav[i] <= 0 or np.any(cash < -1e-12):
            raise RuntimeError("Cash path generated negative cash or non-positive NAV")
    if route[-1]:
        counts["unmatured_d1_seats"] = len(ledgers[-1].entry)
        counts["issued_seats"] += counts["unmatured_d1_seats"]
    if sum(counts[k] for k in counts if k not in ("issued_seats", "delayed_settled_trades")) != counts["issued_seats"]:
        raise RuntimeError("Every frozen issued seat must land in exactly one cash-path category")
    changes = nav / np.r_[1.0, nav[:-1]] - 1.0
    years = (sessions[-1] - sessions[0]).days / 365.2425
    observed = {
        "terminal_nav": float(nav[-1]),
        "cagr": float(nav[-1] ** (1 / years) - 1) if years else None,
        "settlement_nav_max_drawdown": float(np.min(nav / np.maximum.accumulate(np.r_[1.0, nav])[1:] - 1)),
        "settlement_nav_sharpe": float(changes.mean() / changes.std(ddof=1) * sqrt(252))
        if len(nav) > 1 and changes.std(ddof=1) > 0 else None,
    }
    has_gap = counts["entry_quote_gaps"] + counts["unresolved_exit_quote_gaps"]
    right_censored = counts["unmatured_open_trades"] + counts["unmatured_d1_seats"]
    stats = {"status": ("OBSERVABLE_PARTIAL_DATA_GAPS" if has_gap else
                        "OBSERVABLE_RIGHT_CENSORED" if right_censored else "FULLY_SETTLED_PROXY"),
             **{f"observable_{k}": v for k, v in observed.items()},
             **{k: None if has_gap or right_censored else v for k, v in observed.items()}, **counts}
    return nav, cash_path, unresolved_principal, stats


def curves(book, sessions, regime, path):
    tracks = {"ALL_WEATHER": np.ones(book.n, dtype=bool), "R1_ONLY": regime == 1,
              "NO_R5": (regime > 0) & (regime != 5)}
    records = []
    with path.open("w") as handle:
        for hi, h in enumerate(HORIZONS):
            for track, route in tracks.items():
                for cost in COSTS:
                    nav, cash, unresolved, stats = curve(sessions, book.challenger[hi], h, cost, route)
                    header = not records
                    pd.DataFrame({"trade_date": sessions.strftime("%Y-%m-%d"), "track": track, "horizon": h,
                                  "round_trip_bps": cost, "observable_nav": nav, "free_cash": cash,
                                  "tied_cost_basis": nav - cash,
                                  "unresolved_exit_cost_basis": unresolved}).to_csv(
                        handle, index=False, header=header, float_format="%.10g")
                    records.append({"track": track, "horizon": h, "round_trip_bps": cost, **stats})
    return records
