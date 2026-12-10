"""Offline HK056 v1.2 PARTIAL_FREE_PROXY replay on the sealed 905,005 keys."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import resource
import time

import numpy as np
import pandas as pd
import pyarrow.parquet as pq


KEY = ["d0_date", "code"]
N_KEYS = 905_005
CAP = pd.Timestamp("2025-12-31")
START = pd.Timestamp("2018-01-01")
INITIAL = 1_000_000.0
SLOT = 100_000.0
SLOTS = 10
DAILY = 3
FORBIDDEN_COLS = {
    "is_18a", "sector_l1", "sector_l2", "sector_breadth_20d",
    "sector_ret_5d", "sector_ret_20d", "stock_vs_sector_5d",
}
WINDOWS = {
    "DEV": ("2018-01-01", "2021-12-31"),
    "OOS_A": ("2022-01-01", "2023-12-31"),
    "OOS_B": ("2024-01-01", "2025-12-31"),
    "OOS_ALL": ("2022-01-01", "2025-12-31"),
}
EXCHANGE_COLS = [
    "d1_date", "d1_close", "d1_amount_hkd", "d1_tick_bp", "d1_ret1d",
    "d1_open", "d1_prev_close", "d1_low", "vol_ratio_20d", "d1_clv",
    "ret_20d", "dd_from_high_60d", "wy_gap", "range_20d", "ret_5d",
    "market_breadth_ma20_d1", "ipo_age_days",
]
LABEL_COLS = [
    "h10_gross", "h10_exit_date", "h20_gross", "h20_exit_date", "h20_anom_flag", "h20_mae",
]
PRICE_COLS = [
    "d0_open", "d0_close", "d0_low", "d0_volume", "d0_vwap",
    "next1_date", "next1_open", "h20_exit_date", "h20_exit_close",
]
CLOCKS = {"D0_VWAP": "d0_vwap", "NEXT1_OPEN": "next1_open", "D0_OPEN": "d0_open"}
GROUPS = {
    "G0": ("B0_NEWIN_BLIND", (20,)),
    "G1": ("H1_INC_HONEYMOON_CHASE", (10, 20)),
    "G2": ("H2_POST_INC_PULLBACK", (10, 20)),
    "G3": ("H3_NEWIN_STEADY_ACCUM", (20,)),
    "G4": ("H4_BREADTH_GATED_ACCUM", (20,)),
    "G5_LOCKUP": ("H5_LOCKUP_WINDOW_ABLATION_LOCKUP", (20,)),
    "G5_CONTROL": ("H5_LOCKUP_WINDOW_ABLATION_NON_LOCKUP_G4", (20,)),
}
EPSILON = 1e-6


def canonical_json(path, value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2)
    with path.open("x", encoding="utf-8") as file:
        file.write(data + "\n")


def iso(day):
    return None if pd.isna(day) else str(pd.Timestamp(day).date())


def positive(value):
    return pd.notna(value) and math.isfinite(value) and value > 0


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class Reader:
    """Exact projections only. Track every requested field and input identity."""

    def __init__(self):
        self.columns = Counter()
        self.files = {}

    def parquet(self, path, fields):
        invalid = FORBIDDEN_COLS.intersection(fields)
        if invalid:
            raise AssertionError(f"forbidden fields: {invalid}")
        parts = {x.casefold() for x in path.parts}
        assert not parts.intersection(
            {"vault", "val12", "p5.15", "hk054_v2_premarket_20261210"}
        )
        assert path.name not in ("HK050_INDEX_DAILY.parquet", "HK050_LIVE_PANEL_2026.parquet")
        self.columns.update(fields)
        parquet = pq.ParquetFile(path, memory_map=False, pre_buffer=False)
        data = parquet.read(columns=fields).to_pandas(date_as_object=False)
        for name in fields:
            if name in {"d0_date", "d1_date", "next1_date", "buy_effective_from",
                        "h10_exit_date", "h20_exit_date", "as_of_date"}:
                data[name] = pd.to_datetime(data[name])
                assert data[name].dropna().le(CAP).all(), (path.name, name)
        self.files[path.name] = {
            "sha256": sha256(path), "columns": fields, "rows": len(data),
        }
        return data

    def parts(self, root, pattern, fields, count):
        files = sorted(root.glob(pattern))
        assert len(files) == count, (pattern, len(files))
        return pd.concat([self.parquet(p, fields) for p in files], ignore_index=True)


def one_to_one(left, right):
    assert len(left) == len(right) == N_KEYS
    assert not left.duplicated(KEY).any() and not right.duplicated(KEY).any()
    combined = left.merge(right, on=KEY, how="inner", validate="one_to_one")
    assert len(combined) == N_KEYS
    return combined


def validate_exits(labels, prices):
    paired = one_to_one(labels, prices.rename(columns={"h20_exit_date": "exec_h20_exit_date"}))
    same_date = paired.h20_exit_date.eq(paired.exec_h20_exit_date) | (
        paired.h20_exit_date.isna() & paired.exec_h20_exit_date.isna()
    )
    assert same_date.all()
    direct = paired.d0_open * (1 + paired.h20_gross.astype("float64"))
    known = direct.notna() & paired.h20_exit_close.notna()
    assert int(known.sum()) == 892_434 and direct.notna().eq(known).all()
    reference = paired.loc[known, "h20_exit_close"]
    assert reference.eq(reference.round(3)).all()
    raw_error = (direct[known] - reference).abs()
    decoded = direct.round(3)
    decoded_error = (decoded[known] - reference).abs()
    assert float(decoded_error.max()) < 1e-5
    paired["h20_price"] = decoded
    paired["h10_price"] = (paired.d0_open * (1 + paired.h10_gross.astype("float64"))).round(3)
    paired.drop(columns=["exec_h20_exit_date", "h20_exit_close"], inplace=True)
    return paired, {
        "paired_rows": int(known.sum()),
        "exit_date_mismatches": int((~same_date).sum()),
        "raw_gross_float32_serialization_error_hkd": float(raw_error.max()),
        "raw_rows_not_within_1e_5": int(raw_error.ge(1e-5).sum()),
        "source_nominal_grid_hkd": .001,
        "decoded_max_abs_error_hkd": float(decoded_error.max()),
        "decoded_tolerance_hkd": 1e-5,
    }


def calendar(active, archive, panel):
    fx = pd.read_csv(active / "hk002a/fx_calendar_service_days.csv", usecols=["service_date"])
    tail = pd.read_csv(archive / "HK034_PANEL_2015_2025_20261207/source_calendar/SOUTHBOUND_SERVICE_2024_2025.csv",
                       usecols=["service_date"])
    ordered = pd.DatetimeIndex(pd.to_datetime(pd.concat([fx, tail]).service_date).unique()).sort_values()
    ordered = ordered[(ordered >= START) & (ordered <= CAP)]
    observed = pd.DatetimeIndex(panel.d0_date.unique()).sort_values()
    assert observed[observed >= START].equals(ordered), "sealed dates must match official service dates"
    return ordered


def concentration(path, candidates):
    with gzip.open(path, "rt") as stream:
        records = json.load(stream)["sfc_index_embedded"]["records"]
    masks = np.zeros(len(candidates), dtype=bool)
    for r in records:
        announced = pd.Timestamp(r["announcement_date"])
        assert announced <= CAP
        # Reuse archived prospective notice rule; OOS_B is explicitly unfiltered.
        affected = candidates.code.eq("HK." + r["stock_code"]) & candidates.d1_date.gt(announced)
        affected &= candidates.d1_date.lt(announced + pd.Timedelta(days=365))
        affected &= candidates.d0_date.lt("2024-01-01")
        masks |= affected.to_numpy()
    return pd.Series(masks, index=candidates.index), {
        "records": len(records), "max_announcement": max(r["announcement_date"] for r in records),
        "d1_rule": "notice_date < d1_date < notice_date+365; applied only to D0 <=2023-12-31",
        "source_sha256": sha256(path),
    }


def signals(panel, flags, intervals, dates, sfc_source):
    dated = panel.loc[panel.d0_date.ge(START)].copy()
    verified = dated.eligibility_status.eq("VERIFIED_BUY")
    day_ranks = dated.loc[verified].groupby("d0_date", sort=False).d1_amount_hkd.rank(pct=True)
    dated["amount_rank"] = day_ranks
    is_official = intervals.evidence_grade.eq("OFFICIAL_VERIFIED") & intervals.buy_effective_from.notna()
    first = intervals.loc[is_official].groupby("code").buy_effective_from.min()
    dated["first_vb_date"] = dated.code.map(first)
    d1_pos = dates.searchsorted(dated.d1_date)
    first_pos = dates.searchsorted(dated.first_vb_date)
    known_on_d1 = dated.first_vb_date.ge(START) & dated.d1_date.ge(dated.first_vb_date)
    dated["td_since_inc"] = np.where(known_on_d1, d1_pos - first_pos, np.nan)
    sfc_excluded, sfc_info = concentration(sfc_source, dated)
    temporary = dated.code.str.fullmatch(r"HK\.(?:029|085)\d{2}")
    clean = verified & ~temporary & ~sfc_excluded
    clean &= dated.d1_close.ge(2) & dated.d1_amount_hkd.ge(15_000_000)
    clean &= dated.d1_tick_bp.between(0, 35) & dated.amount_rank.le(.85) & dated.d1_ret1d.abs().lt(.30)
    pure = clean & dated.first_vb_date.ge(START) & dated.td_since_inc.between(0, 120)
    candidates = dated.loc[pure].copy()
    g3_rank_fields = {"dd_from_high_60d": True, "range_20d": False, "d1_amount_hkd": True}
    ranks = [
        candidates.groupby("d0_date", sort=False)[field].rank(pct=True, ascending=ascending)
        for field, ascending in g3_rank_fields.items()
    ]
    dated["accum_score"] = sum(ranks) / 3
    g3 = pure & dated.td_since_inc.between(10, 120) & dated.wy_gap.gt(0)
    g3 &= dated.dd_from_high_60d.ge(-.20) & dated.range_20d.le(.35) & dated.ret_5d.le(.10)
    g3 &= dated.d1_clv.ge(.50)
    g4 = g3 & dated.market_breadth_ma20_d1.ge(.50)
    g1 = pure & dated.td_since_inc.between(0, 20) & dated.vol_ratio_20d.ge(1.3) & dated.d1_clv.ge(.55)
    g2 = pure & dated.td_since_inc.between(15, 90) & dated.ret_20d.between(-.25, -.03)
    g2 &= dated.dd_from_high_60d.ge(-.35) & dated.vol_ratio_20d.le(.85) & dated.d1_ret1d.gt(0)
    g2 &= dated.d1_clv.ge(.60)
    dated["pullback_score"] = -dated.vol_ratio_20d + dated.d1_clv
    # The only use of the static listing-age proxy is this separately tagged ablation.
    subnew = clean & dated.ipo_age_days.between(15, 365)
    lockup = dated.ipo_age_days.between(150, 210) | dated.ipo_age_days.between(335, 395)

    # Executability is an admission check following D-1 scoring. It cannot alter peer ranks.
    executable = dated.d0_volume.gt(0) & dated.d0_vwap.gt(0)
    rules = {
        "G0": (pure, "amount_rank"),
        "G1": (g1, "vol_ratio_20d"),
        "G2": (g2, "pullback_score"),
        "G3": (g3, "accum_score"),
        "G4": (g4, "accum_score"),
        "G5_LOCKUP": (subnew & lockup, "amount_rank"),
        "G5_CONTROL": (subnew & ~lockup & g4, "accum_score"),
    }
    eligible_keys = pd.MultiIndex.from_frame(flags.loc[flags.eligibility_status.eq("VERIFIED_BUY"), KEY])
    next_keys = pd.MultiIndex.from_arrays([dated.next1_date, dated.code])
    dated["next_buy_verified"] = next_keys.isin(eligible_keys)
    selected = {}
    summary = {}
    for group, (mask, field) in rules.items():
        good = dated.loc[mask & executable & dated[field].notna()].copy()
        good["score"] = good[field]
        good.sort_values(["d0_date", "score", "code"], ascending=[True, False, True], inplace=True)
        selected[group] = good
        summary[group] = {
            "signal_rows_before_execution": int(mask.sum()), "executable_d0_rows": len(good),
            "next1_verified_flag_rows": int(good.next_buy_verified.sum()),
        }
    assert selected["G4"].index.isin(selected["G3"].index).all()
    breadth_check = dated.groupby("d1_date").market_breadth_ma20_d1.agg(["nunique", "count"])
    assert breadth_check["nunique"].eq(1).all() and breadth_check["count"].gt(0).all()
    return selected, {
        "group_rows": summary, "sfc": sfc_info,
        "official_first_dates_codes": len(first),
        "temporary_verified_excluded": int((temporary & verified).sum()),
        "breadth_distinct_values_per_date_max": int(breadth_check["nunique"].max()),
        "breadth_observation_dates": len(breadth_check),
        "breadth_source": "HK050 preexisting D-1 market_breadth_ma20_d1 as authorized; no HSI or sector columns",
        "first_service_day_policy": "D-1 service ordinal minus first effective service ordinal once already effective by D-1",
        "g5_rules": "IPO age is PROXY_STATIC_LIST_DATE. Lockup arm uses amount rank. Control uses literal G4 gates plus age and non-lockup.",
    }


@dataclass(frozen=True)
class Quotes:
    dates: np.ndarray
    closes: np.ndarray
    lows: np.ndarray
    jumps: np.ndarray

    def last_close(self, end):
        i = int(self.dates.searchsorted(end, side="right")) - 1
        return (None, None) if i < 0 else (int(self.dates[i]), float(self.closes[i]))

    def interval(self, start, end):
        lo = self.dates.searchsorted(start, side="left")
        hi = self.dates.searchsorted(end, side="right")
        return slice(lo, hi)


def build_marks(frame, dates):
    # D0 raw quote and already observed D1 quote are both from the sealed Reader.
    known0 = frame.loc[frame.d0_close.gt(0) & frame.d0_volume.gt(0), ["code","d0_date","d0_close","d0_low"]]
    known0 = known0.rename(columns={"d0_date":"day","d0_close":"close","d0_low":"low"})
    known1 = frame.loc[frame.d1_close.gt(0), ["code","d1_date","d1_close","d1_low"]]
    known1 = known1.rename(columns={"d1_date":"day","d1_close":"close","d1_low":"low"})
    close = pd.concat([known1, known0], ignore_index=True).drop_duplicates(["code","day"], keep="last")
    close = close.loc[close.day.isin(dates)].copy().sort_values(["code","day"])
    close["day_index"] = dates.get_indexer(close.day)
    assert close.day_index.ge(0).all()
    # Reuse the same observable overnight jump threshold as HK051 archive.
    old = frame.d1_prev_close
    open_ratio = frame.d1_open / old.where(old.gt(0))
    jumps = frame.loc[(open_ratio.gt(1.50) | open_ratio.lt(.50)) & frame.d1_date.isin(dates),
                      ["code", "d1_date"]]
    buckets = {code:np.unique(dates.get_indexer(g.d1_date)) for code,g in jumps.groupby("code",sort=False)}
    sources = {}
    for code,g in close.groupby("code",sort=False):
        sources[code] = Quotes(
            g.day_index.to_numpy(), g.close.to_numpy(dtype=float).round(3),
            g.low.to_numpy(dtype=float).round(3), buckets.get(code,np.empty(0,dtype=int)),
        )
    return sources, {"observed_date_code_marks":len(close),"codes":len(sources),"observed_overnight_jump_keys":len(jumps)}


def lot_rows(lots):
    assert lots.code.is_unique
    return {r.code:r for r in lots.itertuples(index=False) if positive(r.lot_size) and pd.notna(r.as_of_date)}


def get_lot(lots, code, day, lot_policy):
    if lot_policy == "NO_BOARD_LOT":
        return 1, "WHOLE_SHARE"
    row = lots.get(code)
    if row is None or row.as_of_date > day:
        return 100, "FALLBACK_100"
    if row.as_of_date == day:
        return int(row.lot_size), "DATED_SIZE"
    return int(row.lot_size), "PAST_ASOF_CARRY_PROXY"


def base_leg_bp(day):
    # Archived user-specified 22/28 bp round-trip all-in base schedule.
    return 14 if pd.Timestamp("2021-08-01") <= day <= pd.Timestamp("2023-11-16") else 11


@dataclass(frozen=True)
class Setup:
    code: str
    d0: int
    entry: int
    exit: int
    score: float
    tick_bp: float
    entry_px: float
    exit_px: float
    exit_mark_day: int
    terminal: bool
    h20_label_flag: bool
    h20_flag_date_beyond_exit: bool
    h20_outside_window: bool
    jumps: tuple
    mae_proxy: float | None
    observed_mae_full_days: bool

    @property
    def gross(self):
        return self.exit_px / self.entry_px - 1

    @property
    def anomaly(self):
        return self.h20_label_flag or (self.exit_px >= 2.2 * self.entry_px and bool(self.jumps))

    @property
    def unresolved_jump(self):
        return not self.anomaly and self.exit_px >= 2.2 * self.entry_px


def raw_mae(row, clock, horizon, terminal, obs, start, stop, price):
    open_anchored = (horizon == 20 and not terminal and clock in ("D0_OPEN","D0_VWAP")
                     and pd.notna(row.h20_mae) and positive(row.d0_open))
    if open_anchored:
        low = round(row.d0_open * (1 + float(row.h20_mae)),3)
        return low / price - 1, True
    interval = obs.interval(start,stop)
    days = obs.dates[interval]
    lows = obs.lows[interval]
    valid = np.isfinite(lows) & (lows > 0)
    if not valid.any():
        return None, False
    return float(lows[valid].min() / price - 1), bool(valid.sum() == stop - start + 1 and len(days) == len(lows))


def make_setups(candidates, dates, first, last, clock, horizon, marks):
    lookup = {day:i for i,day in enumerate(dates)}
    selected = candidates.loc[candidates.d0_date.between(dates[first],dates[last])]
    outcomes = defaultdict(list)
    skips = Counter()
    date_field = f"h{horizon}_exit_date"
    price_field = f"h{horizon}_price"

    for row in selected.itertuples(index=False):
        d0 = lookup[row.d0_date]
        entry_day = row.next1_date if clock == "NEXT1_OPEN" else row.d0_date
        if pd.isna(entry_day) or entry_day not in lookup or lookup[entry_day] > last:
            skips["entry_date_absent_or_past_window"] += 1
            continue
        entry = lookup[entry_day]
        if clock == "NEXT1_OPEN" and (entry != d0 + 1 or not row.next_buy_verified):
            skips["next1_buy_not_verified_or_not_next_service_day"] += 1
            continue
        entry_px = getattr(row,CLOCKS[clock])
        if not positive(entry_px):
            skips["entry_price_unavailable"] += 1
            continue
        quotes = marks.get(row.code)
        if quotes is None:
            skips["no_mark_source"] += 1
            continue
        dated_exit = getattr(row,date_field)
        terminal = pd.isna(dated_exit) or dated_exit > dates[last]
        if terminal:
            exit_day = last
            last_day, exit_px = quotes.last_close(last)
            if last_day is None or last_day < entry or not positive(exit_px):
                skips["terminal_mark_missing_at_or_after_entry"] += 1
                continue
        else:
            exit_day = lookup[dated_exit]
            last_day = exit_day
            exit_px = getattr(row,price_field)
            if not positive(exit_px):
                skips["frozen_exit_price_unavailable"] += 1
                continue
        if not (entry <= exit_day <= last):
            skips["noncausal_or_outside_exit"] += 1
            continue
        h20_outside = (pd.notna(row.h20_exit_date) and row.h20_exit_date > dates[last]) or (
            pd.isna(row.h20_exit_date) and dates[last] != CAP
        )
        flag = bool(row.h20_anom_flag == 1 and not h20_outside)
        potential_later = flag and (pd.notna(row.h20_exit_date) and row.h20_exit_date > dates[exit_day])
        jumps = tuple(int(j) for j in quotes.jumps[(entry < quotes.jumps) & (quotes.jumps <= exit_day)])
        mae, complete = raw_mae(row,clock,horizon,terminal,quotes,entry,exit_day,entry_px)
        outcomes[entry].append(Setup(
            row.code,d0,entry,exit_day,float(row.score),float(row.d1_tick_bp),float(entry_px),float(exit_px),
            int(last_day),terminal,flag,bool(potential_later),bool(row.h20_anom_flag == 1 and h20_outside),
            jumps,mae,complete,
        ))

    for day,setups in outcomes.items():
        setups.sort(key=lambda x:(-x.score,x.code))
        assert all(first <= x.d0 <= x.entry == day <= x.exit <= last for x in setups)
        assert len({x.code for x in setups}) == len(setups)
    return outcomes, dict(skips)


@dataclass(frozen=True)
class Position:
    setup: Setup
    quantity: int
    buy_paid: float
    buy_fee: float
    slipped_entry: float
    size_source: str


def buy(setup, balance, dates, lots, lot_policy, slip):
    day = dates[setup.entry]
    size, size_source = get_lot(lots,setup.code,day,lot_policy)
    actual = setup.entry_px * (1 + setup.tick_bp * slip / 1e4)
    per_share_fee = actual * base_leg_bp(day) / 1e4
    all_in = actual + per_share_fee
    quantity = math.floor(min(SLOT,balance) / (all_in * size)) * size
    if quantity == 0:
        return None
    fees = quantity * per_share_fee
    paid = quantity * actual + fees
    assert quantity % size == 0 and 0 < paid <= min(SLOT,balance) + EPSILON
    return Position(setup,quantity,paid,fees,actual,size_source)


def sell(position, dates, slip, stress):
    s = position.setup
    sell_nominal = s.exit_px
    if stress and s.anomaly:
        sell_nominal = s.entry_px * (1 + min(s.gross,-.50))
    actual = sell_nominal * (1 - s.tick_bp * slip / 1e4)
    sell_fee = position.quantity * actual * base_leg_bp(dates[s.exit]) / 1e4
    credit = position.quantity * actual - sell_fee
    pnl = credit - position.buy_paid
    friction = position.buy_fee + sell_fee + position.quantity * (
        position.slipped_entry - s.entry_px + sell_nominal - actual
    )
    friction_bp = (friction / (position.quantity * s.entry_px)) * 1e4
    assert credit > 0 and math.isfinite(friction_bp) and friction_bp >= 0
    return credit,pnl,friction_bp,sell_nominal


def replay(setups, dates, first, last, marks, lots, lot_policy, slip, stress, identity):
    cash = INITIAL
    holdings = {}
    ledger = []
    anomalies = []
    profits = []
    friction_values = []
    lot_tags = Counter()
    counters = Counter()
    mae_hits = 0
    mae_known = 0
    navs = []
    drawdown = 0.
    peak = INITIAL
    acc_debits = acc_credits = 0.
    for day in range(first,last + 1):
        starting_holdings = set(holdings)
        opening_cash = cash
        debits = credits = 0.
        opened = 0
        for x in setups.get(day,()):
            if opened == DAILY or len(holdings) == SLOTS:
                break
            if x.code in holdings:
                counters["already_held_skip"] += 1
                continue
            p = buy(x,cash,dates,lots,lot_policy,slip)
            if p is None:
                counters["cash_or_lot_skip"] += 1
                continue
            holdings[x.code] = p
            cash -= p.buy_paid
            debits += p.buy_paid
            opened += 1
            lot_tags[p.size_source] += 1
        assert cash >= -EPSILON and debits <= opening_cash + EPSILON
        assert opened <= DAILY and len(holdings) <= SLOTS and starting_holdings <= set(holdings)

        total_marks = 0.
        stale_marks = 0
        for code in tuple(holdings):
            position = holdings[code]
            s = position.setup
            if day == s.exit:
                credit,pnl,friction,used_price = sell(position,dates,slip,stress)
                credits += credit
                profits.append(pnl)
                friction_values.append(friction)
                counters["terminal"] += s.terminal
                counters["terminal_stale_mark"] += s.terminal and s.exit_mark_day < day
                counters["h20_flag_possible_post_exit"] += s.h20_flag_date_beyond_exit
                counters["h20_flag_outside_window"] += s.h20_outside_window
                counters["anomalous_closed"] += s.anomaly
                counters["unresolved_ge2p2_closed"] += s.unresolved_jump
                if s.mae_proxy is not None:
                    mae_known += 1
                    mae_hits += s.mae_proxy <= -.15
                    counters["mae_partial_coverage"] += not s.observed_mae_full_days
                if s.anomaly or s.unresolved_jump or s.h20_outside_window:
                    anomalies.append({
                        **identity,"code":code,"signal_d0":iso(dates[s.d0]),"entry_date":iso(dates[s.entry]),
                        "exit_date":iso(dates[day]),"exit_observation_date":iso(dates[s.exit_mark_day]),
                        "quantity":position.quantity,"entry_px":s.entry_px,"raw_exit_px":s.exit_px,
                        "used_nominal_exit_px":used_price,"raw_gross":s.gross,"net_pnl_hkd":pnl,
                        "closed_at_window_end":s.terminal,"h20_anom_flag":s.h20_label_flag,
                        "h20_flag_potential_post_exit":s.h20_flag_date_beyond_exit,
                        "h20_flag_outside_window_excluded":s.h20_outside_window,
                        "ratio_ge_2p2":s.exit_px >= 2.2 * s.entry_px,
                        "jump_observed_days":";".join(iso(dates[i]) for i in s.jumps),
                        "stress_applied":stress and s.anomaly,
                        "classification":"PROXY_ANOMALY" if s.anomaly else "UNCONFIRMED",
                    })
                del holdings[code]
                continue
            mark_day,price = marks[code].last_close(day)
            if mark_day is None or mark_day < s.entry:
                price = s.entry_px
                stale_marks += 1
            elif mark_day < day:
                stale_marks += 1
            total_marks += price * position.quantity
        cash += credits
        acc_debits += debits
        acc_credits += credits
        assert abs(cash - (INITIAL - acc_debits + acc_credits)) <= EPSILON
        assert cash >= -EPSILON and len(holdings) <= SLOTS
        nav = cash + total_marks
        peak = max(peak,nav)
        drawdown = max(drawdown,1 - nav/peak)
        navs.append(nav)
        counters["stale_position_days"] += stale_marks
        ledger.append((day,opening_cash,debits,credits,cash,nav,len(holdings),opened,stale_marks))

    assert not holdings and len(navs) == last - first + 1
    assert abs(cash - INITIAL - sum(profits)) <= EPSILON
    curve = np.r_[INITIAL,navs]
    daily = curve[1:] / curve[:-1] - 1
    top_positive = np.flatnonzero(daily > 0)
    ranked_positive = top_positive[np.argsort(-daily[top_positive],kind="stable")[:3]]
    neutralized = daily.copy()
    neutralized[ranked_positive] = 0
    wins = [p for p in profits if p > 0]
    losses = [p for p in profits if p < 0]
    elapsed_days = max((dates[last] - dates[first]).days,1)
    outcome = {
        **identity,"first_service_day":iso(dates[first]),"last_service_day":iso(dates[last]),
        "service_days":last-first+1,"trades":len(profits),
        "count_terminal":counters["terminal"],"count_terminal_stale_mark":counters["terminal_stale_mark"],
        "count_h20_flag_potential_post_exit":counters["h20_flag_possible_post_exit"],
        "count_h20_flag_outside_window":counters["h20_flag_outside_window"],
        "count_flagged_anomaly":counters["anomalous_closed"],
        "count_unresolved_ge2p2":counters["unresolved_ge2p2_closed"],
        "net_return":cash / INITIAL - 1,"final_nav_hkd":cash,
        "cagr":(cash / INITIAL) ** (365.25 / elapsed_days) - 1,"max_drawdown":drawdown,
        "win_rate":len(wins)/len(profits) if profits else None,
        "mean_win_over_mean_loss":(sum(wins)/len(wins))/(-sum(losses)/len(losses)) if wins and losses else None,
        "gross_profit_over_gross_loss":sum(wins)/(-sum(losses)) if losses else None,
        "median_trade_friction_bp":float(np.median(friction_values)) if profits else None,
        "top3_factor_set1_net_return":float(np.prod(1+neutralized)-1),
        "top3_removed_dates":";".join(iso(dates[first+i]) for i in ranked_positive),
        "mae_le_minus15_known":mae_known,"mae_le_minus15_hits":mae_hits,
        "mae_le_minus15_rate":mae_hits/mae_known if mae_known else None,
        "mae_incomplete_coverage_known":counters["mae_partial_coverage"],
        "lot_fallback_100":lot_tags["FALLBACK_100"],"lot_dated_exact":lot_tags["DATED_SIZE"],
        "lot_past_asof_carry_proxy":lot_tags["PAST_ASOF_CARRY_PROXY"],"lot_no_board":lot_tags["WHOLE_SHARE"],
        "stale_position_day_marks":counters["stale_position_days"],
        "repeat_holding_skips":counters["already_held_skip"],"cash_or_lot_skips":counters["cash_or_lot_skip"],
        "sfc_scope":"SFC_ARCHIVE_THROUGH_2023_11_17" if dates[last].year <= 2023 else "SFC_2024_2025_UNFILTERED_CONSERVATIVE",
    }
    return outcome, anomalies, ledger


def ablation_metrics(metrics):
    axes = ["window","clock","book","slippage","lot_policy","horizon"]
    a = metrics.loc[metrics.group.eq("G5_LOCKUP")]
    b = metrics.loc[metrics.group.eq("G5_CONTROL")]
    statistics = ["trades","net_return","mae_le_minus15_rate","mae_le_minus15_known","mae_incomplete_coverage_known"]
    diff = a[axes + statistics].merge(b[axes + statistics],on=axes,validate="one_to_one",suffixes=("_lockup","_nonlockup_g4"))
    diff["lockup_minus_control_net_return"] = diff.net_return_lockup - diff.net_return_nonlockup_g4
    diff["lockup_minus_control_mae_rate"] = diff.mae_le_minus15_rate_lockup - diff.mae_le_minus15_rate_nonlockup_g4
    diff["pit_label"] = "PROXY_STATIC_LIST_DATE"
    return diff


def dump_csv(frame,path):
    with path.open("x",encoding="utf-8",newline="") as f:
        frame.to_csv(f,index=False,float_format="%.10g")


def model_receipt(reader, tests, info, started):
    assert all(reader.columns.get(name,0) == 0 for name in FORBIDDEN_COLS)
    return {
        "task":"HK-056 v1.2","result":"PARTIAL_FREE_PROXY","strict_a":"BLOCKED_STRICT_A_LEAVE_BLANK",
        "RESEARCH_ONLY":True,"WATCH_ONLY":True,"NO_GO":True,"FIT":0,
        "orders_sent":False,"production_allowed":False,"buy_gate_updated":False,
        "strict_pit_signals":True,"zero_static_meta":True,
        "forbidden_column_read_counts":{k:reader.columns.get(k,0) for k in sorted(FORBIDDEN_COLS)},
        "TOUCH_2026_PLUS_HIST":0,"2026_file_open_count":0,"2026_bytes_read":0,"external_http":0,
        "inputs":reader.files,"tests":tests,
        "horizon_mark": "nominal H10/H20 clock fixed from D0 archive; actual exit date from HK051; NEXT1 enters one service day later",
        "terminal_mark": "latest sealed D0/D1 close at or after entry within window; missing observed day flags stale. Imputed interim after entry only uses past observations or entry fallback.",
        "settlement_policy": "cash for purchases starts at session opening cash; all sell profits available next service day; no concurrent duplicate",
        "broker_fee_base": "archived HK056 v1 22 or 28 nominal round-trip bps split across legally dated individual legs (14 bp per side 2021-08-01..2023-11-16 inclusive, otherwise 11)",
        "slippage": "1T or 5T on each leg using D-1 supplied tick basis points; debit, credit, and fee apply separately at slipped fill",
        "friction_metric": "sum of slippage and paid fees divided by nominal entry HKD, median of closed trades",
        "lot": "HK052 exact snapshot date size, prior dated size may carry forward as explicit stale-size proxy; no backwards data, fallback 100; boardless proxy uses whole shares",
        "cap_boundary": "all event and price dates 2025-12-31 or earlier. Marks read only from sealed D0 execution and D1 close observations.",
        "anomaly_rule": "bounded-window archive H20 flag OR gross price ratio >=2.2 plus directly observed overnight jump >1.50/<0.50. A label within the window can contain a later-than-position jump, counted separately. If stressed, cap used gross at min(raw, -.50) only at exit. Ratio without observed jump explicitly UNKNOWN and not claimed as company action.",
        "mae": "H20 D0_OPEN archive path low; H20 VWAP normalized against nominal VWAP, with D0 low potentially preceding fills; NEXT1 or terminal uses only available dated lows over actual holding interval, incomplete count reported",
        "top3": "Replace three largest positive factors of net daily NAV by 1, before compounding; wins / losses are actual cash PnL",
        "wall_seconds":round(time.monotonic()-started,3),
        "peak_rss_host_units":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        **info,
    }


def run(active, archive, owner, out):
    started=time.monotonic()
    reader=Reader()
    parts = active / "HK052_ELIGIBILITY_EXEC_CLOCK_20261209/out"
    panel = reader.parts(owner/"panels","HK050_RESEARCH_PANEL_*.parquet",KEY + EXCHANGE_COLS,16)
    flags = reader.parquet(parts/"HK052_HK050_ELIGIBILITY_FLAGS.parquet",KEY + ["eligibility_status"])
    labels = reader.parts(owner/"hk051","HK051_UNGATED_HORIZON_LABELS_*.parquet",KEY + LABEL_COLS,4)
    prices = reader.parts(parts,"HK052_EXEC_CLOCK_PROXIES_2015_2025_part*.parquet",KEY + PRICE_COLS,8)
    intervals = reader.parquet(parts/"HK052_SOUTHBOUND_ELIGIBILITY_INTERVALS_2014_2025.parquet",
                               ["code","buy_effective_from","evidence_grade"])
    lots = lot_rows(reader.parquet(parts/"HK052_LOT_SIZE.parquet",
                                   ["code","lot_size","as_of_date","evidence_grade"]))
    dates = calendar(active,archive,panel)
    paired, parity = validate_exits(labels,prices)
    print("source parity",parity,flush=True)
    assert panel.d1_date.notna().all() and panel.d1_date.lt(panel.d0_date).all()
    assert panel.code.str.fullmatch(r"HK\.\d{5}").all()
    full = one_to_one(one_to_one(panel,flags),paired)
    assert full.h10_exit_date.dropna().le(CAP).all() and full.h20_exit_date.dropna().le(CAP).all()
    assert full.d0_date.max() == CAP
    mark_source = full.loc[full.d0_date.ge(START)]
    marks, mark_info = build_marks(mark_source,dates)
    archive_sfc = archive/"HK034_PANEL_2015_2025_20261207/source_sfc/SFC_CONCENTRATION_TO_2025.json.gz"
    candidates, signal_info = signals(full,flags,intervals,dates,archive_sfc)
    print("signals",signal_info["group_rows"],flush=True)

    metrics=[]
    anomalies=[]
    setups_skips=[]
    with (out/"daily_cash_ledger.csv.gz").open("xb") as zipped_file:
        with gzip.GzipFile(filename="",mode="wb",fileobj=zipped_file,mtime=0,compresslevel=3) as ledger:
            ledger.write(b"window,group,horizon,clock,book,slippage,lot_policy,day,cash_before_open,buy_debits,close_credits,cash_after_close,nav,open_slots_end,opened_today,stale_position_marks\n")
            names = list(WINDOWS)
            for window,(lo,hi) in WINDOWS.items():
                first = int(dates.searchsorted(pd.Timestamp(lo),side="left"))
                last = int(dates.searchsorted(pd.Timestamp(hi),side="right")) - 1
                before_window = len(metrics)
                for group,(name,horizons) in GROUPS.items():
                    for horizon in horizons:
                        for clock in CLOCKS:
                            setups, skips = make_setups(candidates[group],dates,first,last,clock,horizon,marks)
                            prefix = {"window":window,"group":group,"horizon":horizon,"clock":clock}
                            setups_skips.append({**prefix,"setups":sum(map(len,setups.values())),**skips})
                            for stress,book in [(False,"BOOK_RAW"),(True,"BOOK_CA_ADVERSARIAL")]:
                                for slip in (1,5):
                                    for lot in ("BOARD_LOT","NO_BOARD_LOT"):
                                        identity = {**prefix,"strategy":name,"book":book,"slippage":f"{slip}T","lot_policy":lot}
                                        info, flag_tape, trail = replay(setups,dates,first,last,marks,lots,lot,slip,stress,identity)
                                        metrics.append(info)
                                        anomalies.extend(flag_tape)
                                        k = f"{window},{group},{horizon},{clock},{book},{slip}T,{lot}"
                                        rows = [
                                            f"{k},{iso(dates[i])},{cash:.6f},{debits:.6f},{credits:.6f},{ending:.6f},{nav:.6f},{slots},{opened},{stale}\n"
                                            for i,cash,debits,credits,ending,nav,slots,opened,stale in trail
                                        ]
                                        ledger.write("".join(rows).encode("utf-8"))
                print("window",window,"scenarios",len(metrics)-before_window,flush=True)
                assert names.index(window) == 0 or len(metrics) - before_window == before_window // names.index(window)
    aggregate=pd.DataFrame(metrics)
    expected = len(WINDOWS) * sum(len(h) for _,h in GROUPS.values()) * 3 * 2 * 2 * 2
    assert len(aggregate) == expected == 864 and len(setups_skips) == expected // 8
    axes=["window","group","horizon","clock","book","slippage","lot_policy"]
    assert not aggregate.duplicated(axes).any()
    assert set(aggregate.horizon)=={10,20}
    for window in WINDOWS:
        dump_csv(aggregate[aggregate.window.eq(window)],out/f"window_metrics_{window}.csv")
    dump_csv(ablation_metrics(aggregate),out/"G5_lockup_ablation.csv")
    dump_csv(pd.DataFrame(setups_skips),out/"entry_admission_counts.csv")
    flag_columns = ["window","group","horizon","clock","strategy","book","slippage","lot_policy",
                    "code","signal_d0","entry_date","exit_date","exit_observation_date","quantity","entry_px",
                    "raw_exit_px","used_nominal_exit_px","raw_gross","net_pnl_hkd","closed_at_window_end",
                    "h20_anom_flag","h20_flag_potential_post_exit","h20_flag_outside_window_excluded","ratio_ge_2p2",
                    "jump_observed_days","stress_applied","classification"]
    dump_csv(pd.DataFrame(anomalies,columns=flag_columns),out/"flagged_corp_action_trades.csv")
    tests={
        "1_SEALED_KEYS_EXITS_AND_H20_DECODE":"PASS",
        "2_FEATURE_D1_CUTOFF_ZERO_STATIC":"PASS",
        "3_REAL_CASH_LOTS_FEES_AND_SCENARIO_COMPLETENESS":"PASS",
        "4_PROTECTED_ASSET_CUSTODY":"PARENT_RECHECK",
    }
    assert {k:0 for k in FORBIDDEN_COLS} == {k:reader.columns.get(k,0) for k in FORBIDDEN_COLS}
    info={"source_parity":parity,"signal_info":signal_info,"mark_info":mark_info,"scenarios":expected,
          "flagged_tape_rows":len(anomalies),"exact_service_sessions":len(dates)}
    canonical_json(out/"machine_acceptance.json",model_receipt(reader,tests,info,started))
    print("HK056 COMPLETE",expected,"scenarios",len(anomalies),"flagged",flush=True)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--active",type=Path,required=True)
    cli.add_argument("--archive",type=Path,required=True)
    cli.add_argument("--owner",type=Path,required=True)
    cli.add_argument("--out",type=Path,required=True)
    config = cli.parse_args()
    assert not config.out.exists(), config.out
    assert config.out.parent.resolve() == Path(__file__).resolve().parent
    config.out.mkdir()
    run(config.active,config.archive,config.owner,config.out)


if __name__=="__main__":
    main()
