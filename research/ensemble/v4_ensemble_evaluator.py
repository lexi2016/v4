#!/usr/bin/env python3
"""Offline V4 evaluation against sealed-by-SHA score exports. No fit or service entrypoint."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from hashlib import file_digest
from itertools import combinations
import json
import os
from pathlib import Path
import re

import numpy as np
import pandas as pd
import pyarrow.parquet as pq


FLAGS = {"FIT": 0, "RESEARCH_ONLY": True, "orders_sent": False,
         "production_allowed": False, "pit_certified": False, "verified_fills": 0}
SCORE_COLS = ("trade_date", "ts_code", "raw_score", "rank_in_pool", "top5_flag",
              "fold_year", "train_max_exit", "model_tag")
RAW = ("raw_open", "raw_high", "raw_low", "raw_close")
ASSETS = ("base", "pool", "routing")
REGIMES = ("R1", "R2", "R3", "R4", "R5")
SPEARMAN = "01_SPEARMAN_SUMMARY.csv"
RESONANCE = "02_RESONANCE_SUMMARY.csv"
PORTFOLIO = "03_PORTFOLIO_SUMMARY.csv"
NAV = "DUAL_CORE_NAV_CURVES.csv"
HISTORY = "SPEARMAN_DAILY_TRACE.csv"
GAPS = "MODEL_SOURCE_COVERAGE.csv"
PRICE_BASIS = "OWNER_AUTHORIZED_PROPORTIONAL_QFQ_ASOF_20261204"


@dataclass(frozen=True)
class PinnedFile:
    path: Path
    sha256: str
    size: int
    stamp: tuple[int, ...]
    rows: int | None

    def check_unchanged(self) -> None:
        if stamp(self.path) != self.stamp:
            raise ValueError(f"Pinned file changed after ingest preflight: {self.path}")

    def reference(self) -> dict:
        return {"path": str(self.path), "sha256": self.sha256, "bytes": self.size,
                **({"rows": self.rows} if self.rows is not None else {})}


@dataclass
class Model:
    model_id: str
    tag: str
    receipt: PinnedFile
    score_files: dict[int, PinnedFile]
    declared_gaps: dict[str, str] | None


@dataclass
class Axis:
    sessions: pd.DatetimeIndex
    regimes: np.ndarray
    first: int
    window_start: dict[str, int]
    year_bounds: dict[int, tuple[int, int]]

    def index(self, dates) -> np.ndarray:
        keys = self.sessions.get_indexer(pd.to_datetime(dates))
        if (keys < 0).any():
            raise ValueError("Input includes date outside the signed routing axis")
        return keys


@dataclass
class Tape:
    codes: pd.Index
    opening: np.ndarray
    closing: np.ndarray
    tradable: np.ndarray
    has_liquid_quote: np.ndarray
    eligible: np.ndarray


@dataclass
class DayScore:
    ids: np.ndarray
    values: np.ndarray
    order: np.ndarray


def stamp(path: Path) -> tuple[int, ...]:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def pin(path: Path, expected: str, *, size=None, rows=None) -> PinnedFile:
    if not re.fullmatch("[0-9a-f]{64}", expected) or not path.is_absolute()             or path.is_symlink() or not path.is_file():
        raise ValueError(f"Invalid SHA or source path: {path}")
    before = stamp(path)
    with path.open("rb") as f:
        actual = file_digest(f, "sha256").hexdigest()
    if actual != expected or stamp(path) != before or (size is not None and before[2] != size):
        raise ValueError(f"SHA-256, size, or stability mismatch: {path}")
    return PinnedFile(path, expected, before[2], before, rows)


def parse_year_items(raw) -> dict[int, dict]:
    if isinstance(raw, list):
        pairs = [(int(row["year"]), row) for row in raw]
    elif isinstance(raw, dict):
        pairs = []
        for year, refs in raw.items():
            if isinstance(refs, list):
                if len(refs) != 1:
                    raise ValueError("Expected one annual score file per model and year")
                refs = refs[0]
            pairs.append((int(year), refs))
    else:
        raise ValueError("Unknown annual manifest shape")
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
        raise ValueError("Duplicate annual manifest year")
    return mapping


def authority_hashes(section) -> dict:
    refs = section.values() if isinstance(section, dict) else section
    out = {}
    for ref in refs:
        if isinstance(ref, dict) and "path" in ref and "sha256" in ref:
            name = Path(ref["path"]).name
            if name in out and out[name] != ref["sha256"]:
                raise ValueError(f"Conflicting source binding for {name}")
            out[name] = ref["sha256"]
    return out


def pin_inputs(config: dict) -> tuple[dict, list[Model]]:
    if config["schema_version"] != 1:
        raise ValueError("Unsupported registry schema")
    anchors = {name: pin(Path(config["assets"][name]["path"]),
                         config["assets"][name]["sha256"]) for name in ASSETS}
    expected = {p.path.name: p.sha256 for p in anchors.values()}
    begin, end = (pd.Timestamp(config["window"][k]).year for k in ("start", "end"))
    years = set(range(begin, end + 1))
    models = []
    ids = [x["id"] for x in config["models"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate model id")
    for spec in config["models"]:
        if not spec["enabled"]:
            continue
        root = Path(spec["root"])
        receipt_name = Path(spec["receipt"])
        if len(receipt_name.parts) != 1:
            raise ValueError("Receipt must be under its registered model root")
        receipt = pin(root / receipt_name, spec["receipt_sha256"])
        contract = json.loads(receipt.path.read_bytes())
        receipt.check_unchanged()
        verdict = contract
        for field in spec["independent_verdict_path"]:
            verdict = verdict[field]
        if verdict != spec["independent_verdict"]:
            raise ValueError(f"{spec['id']}: owner receipt lacks registered independent verdict")
        if contract.get("pit_certified") is not False:
            raise ValueError("Receipt must explicitly bind late-anchor research basis")
        sources = authority_hashes(contract[spec["authority_section"]])
        if any(sources.get(name) != sha for name, sha in expected.items()):
            raise ValueError(f"{spec['id']}: receipt is not tied to all three registered V4 inputs")
        refs = parse_year_items(contract[spec["annual_scores_section"]])
        if set(refs) != years:
            raise ValueError(f"{spec['id']}: annual manifest does not exactly match requested years")
        bindings = {}
        for year in sorted(years):
            record = refs[year]
            name = spec["file_pattern"].format(year=year)
            if Path(record.get("file", record.get("path"))).name != name or Path(name).name != name:
                raise ValueError(f"{spec['id']} {year}: unexpected annual path")
            bindings[year] = pin(root / name, record["sha256"], size=record["bytes"], rows=record["rows"])
        gaps = None
        if spec["gap_section"]:
            gaps = {}
            for year in sorted(years):
                for day, reason in contract[spec["gap_section"]][str(year)]["gaps"].items():
                    iso = pd.Timestamp(datetime.strptime(day, "%Y%m%d")).date().isoformat()
                    if not isinstance(reason, str) or not reason:
                        raise ValueError("Missing gap provenance")
                    gaps[iso] = reason
        models.append(Model(spec["id"], spec["model_tag"], receipt, bindings, gaps))
    rules = config["rules"]
    model_ids = {m.model_id for m in models}
    fusion_models = rules["fusion_models"]
    if not 2 <= len(models) <= 3 or not 2 <= len(fusion_models) <= 3             or len(set(fusion_models)) != len(fusion_models) or set(fusion_models) - model_ids             or rules["primary"] not in model_ids:
        raise ValueError("Invalid active models or portfolio routing")
    if rules["r1_ensemble"] != "COMMON_TOP10_THEN_COMMON_TOP20_THEN_ROUND_ROBIN"             or rules["portfolio_sleeves"] != 5 or rules["top_k"] != [10, 20]             or rules["event_horizons"] != [3, 4, 5] or rules["round_trip_bp"] != [40, 60]             or rules["annualization_sessions"] != 252:
        raise ValueError("Registry rules depart from the frozen evaluation contract")
    return anchors, models


def load_axis(source: PinnedFile, config: dict) -> Axis:
    source.check_unchanged()
    route = pd.read_csv(source.path, usecols=["trade_date", "market_regime", "market_state"])
    source.check_unchanged()
    sessions = pd.DatetimeIndex(pd.to_datetime(route["trade_date"], format="%Y-%m-%d", errors="raise"))
    states = route["market_regime"].to_numpy()
    if not sessions.is_unique or not sessions.is_monotonic_increasing             or not route["market_regime"].isin(REGIMES).all()             or not (route["market_regime"] == ("R" + route["market_state"].astype(str))).all()             or sessions[-1] != pd.Timestamp(config["window"]["end"]):
        raise ValueError("Invalid signed axis, regime, or cutoff")
    first = int(sessions.searchsorted(pd.Timestamp(config["window"]["start"])))
    begins = {label: int(sessions.searchsorted(pd.Timestamp(year=year, month=1, day=1)))
              for label, year in config["windows"].items()}
    years = {int(y): (int(a[0]), int(a[-1]))
             for y in np.unique(sessions.year[first:])
             if len(a := np.flatnonzero(sessions.year == y))}
    if first != min(begins.values()) or first != min(v[0] for v in years.values()):
        raise ValueError("Evaluation windows must start at first session of the registered years")
    return Axis(sessions, states, first, begins, years)


def index_codes(codes: pd.Index, keys) -> np.ndarray:
    ids = codes.get_indexer(keys)
    if (ids < 0).any():
        raise ValueError("Unmapped security in admitted source")
    return ids


def setup_tape(anchors: dict, axis: Axis) -> Tape:
    base, pool = anchors["base"], anchors["pool"]
    base.check_unchanged()
    pf = pq.ParquetFile(base.path)
    codes = pd.Index(sorted(pf.read(columns=["ts_code"])["ts_code"].unique().to_pylist()))
    if not codes.to_series().str.fullmatch(r"[0-9]{6}\.(?:SH|SZ)").all():
        raise ValueError("Base contains unexpected security scope")
    shape = len(axis.sessions), len(codes)
    tape = Tape(codes, np.full(shape, np.nan), np.full(shape, np.nan),
                np.zeros(shape, dtype=bool), np.zeros(shape, dtype=bool), np.zeros(shape, dtype=bool))
    for record in pf.iter_batches(columns=["trade_date", "ts_code", "open", "close",
                                           *RAW, "volume", "amount", "qualification"]):
        batch = record.to_pandas(date_as_object=False)
        days = axis.index(batch["trade_date"])
        ids = index_codes(codes, batch["ts_code"])
        if np.isfinite(tape.opening[days, ids]).any()                 or len(np.unique(days * shape[1] + ids)) != len(ids):
            raise ValueError("Duplicate V4 daily base key")
        quotes = batch[["open", "close", *RAW]].to_numpy(dtype=float)
        if not (np.isfinite(quotes) & (quotes > 0)).all():
            raise ValueError("Signed base contains invalid OHLC")
        tape.opening[days, ids], tape.closing[days, ids] = quotes[:, 0], quotes[:, 1]
        raw_valid = batch["volume"].to_numpy() > 0
        amount = batch["amount"].to_numpy()
        raw_valid &= np.isfinite(amount) & (amount > 0)
        tape.has_liquid_quote[days, ids] = raw_valid
        tape.tradable[days, ids] = raw_valid & ~np.all(quotes[:, 2:] == quotes[:, 2:3], axis=1)
        eligible = batch["qualification"].eq("ELIGIBLE").to_numpy()
        if not raw_valid[eligible].all():
            raise ValueError("Eligible base row lacks raw liquidity evidence")
        tape.eligible[days, ids] = eligible
    base.check_unchanged()
    pool.check_unchanged()
    seen = np.zeros(shape, dtype=bool)
    for record in pq.ParquetFile(pool.path).iter_batches(columns=["trade_date", "ts_code"]):
        batch = record.to_pandas(date_as_object=False)
        days, ids = axis.index(batch["trade_date"]), index_codes(codes, batch["ts_code"])
        if seen[days, ids].any() or len(np.unique(days * shape[1] + ids)) != len(ids):
            raise ValueError("Duplicate V4 common pool key")
        seen[days, ids] = True
    pool.check_unchanged()
    if not np.array_equal(seen, tape.eligible) or not seen.any(axis=1).all():
        raise ValueError("V4 pool does not exactly match the eligible base keys and signed axis")
    return tape


def load_model_year(model: Model, year: int, tape: Tape, axis: Axis) -> tuple[dict, list[dict]]:
    source = model.score_files[year]
    source.check_unchanged()
    pf = pq.ParquetFile(source.path)
    if pf.metadata.num_rows != source.rows:
        raise ValueError(f"Annual score row count mismatch: {source.path}")
    f = pf.read(columns=SCORE_COLS).to_pandas(date_as_object=False)
    source.check_unchanged()
    f = f.loc[f["model_tag"].eq(model.tag)].copy()
    if f.empty or f[list(SCORE_COLS)].isna().any().any():
        raise ValueError(f"Empty or null model score record: {model.model_id} {year}")
    f["day"] = axis.index(f["trade_date"])
    f["code_id"] = index_codes(tape.codes, f["ts_code"])
    f["finite"] = np.isfinite(f["raw_score"])
    begin, end = axis.year_bounds[year]
    if not (f["day"].between(begin, end) & f["fold_year"].eq(year)
            & (f["train_max_exit"] < axis.sessions[begin])).all():
        raise ValueError(f"Annual holdout/split boundary mismatch: {model.model_id} {year}")
    if not tape.eligible[f["day"], f["code_id"]].all() or f.duplicated(["day", "code_id"]).any():
        raise ValueError(f"Duplicate/off-pool scores: {model.model_id} {year}")
    batches = {}
    for day, g in f.groupby("day", sort=True):
        rank = g["rank_in_pool"].to_numpy()
        expected_top = (rank >= 1) & (rank <= 5)
        flags = g["top5_flag"].to_numpy(dtype=bool)
        if not np.array_equal(np.sort(rank), np.arange(1, len(rank) + 1))                 or (flags.any() and not np.array_equal(flags, expected_top)):
            raise ValueError(f"Inconsistent owner ranks: {model.model_id} {axis.sessions[day].date()}")
        if (flags & ~g["finite"].to_numpy()).any():
            raise ValueError("Falsely flagged an unscored Top5 seat")
        if flags.any() and not g["finite"].all():
            raise ValueError("Owner rank is incomplete despite native Top5")
        iso = axis.sessions[day].date().isoformat()
        declared = model.declared_gaps is not None and iso in model.declared_gaps
        if model.declared_gaps is not None and declared == bool(flags.any()):
            raise ValueError(f"Rank availability differs from owner gap ledger on {iso}")
        ids = g["code_id"].to_numpy()
        good = g["finite"].to_numpy()
        batches[day] = DayScore(ids[good], g["raw_score"].to_numpy()[good],
                                ids[np.argsort(rank)] if flags.any() else np.array([], dtype=int))
    empty = DayScore(np.array([], dtype=int), np.array([], dtype=float), np.array([], dtype=int))
    coverage = []
    for day in range(begin, end + 1):
        day_scores = batches.get(day, empty)
        iso = axis.sessions[day].date().isoformat()
        gap = (model.declared_gaps or {}).get(iso, "")
        if model.declared_gaps is not None and day not in batches and not gap:
            raise ValueError(f"Unrecorded score-date gap: {model.model_id} {iso}")
        if not len(day_scores.order) and not gap:
            gap = "NO_NATIVE_TOP5" if day in batches else "NO_ROW_FOR_DATE"
        coverage.append({"trade_date": iso, "model": model.model_id, "regime": axis.regimes[day],
                         "finite_scores": len(day_scores.values), "native_rank_rows": len(day_scores.order),
                         "coverage": gap or "OWNER_NATIVE_RANK_AVAILABLE"})
        batches[day] = day_scores
    return batches, coverage


def rank_correlation(left: DayScore, right: DayScore) -> tuple[int, float, str]:
    ids, a, b = np.intersect1d(left.ids, right.ids, assume_unique=True, return_indices=True)
    n = len(ids)
    if n < 2:
        return n, np.nan, "FEWER_THAN_2_COMMON_FINITE"
    x = pd.Series(left.values[a]).rank(method="average").to_numpy()
    y = pd.Series(right.values[b]).rank(method="average").to_numpy()
    xc, yc = x - x.mean(), y - y.mean()
    denom = np.linalg.norm(xc) * np.linalg.norm(yc)
    return (n, float(np.clip(np.dot(xc, yc) / denom, -1, 1)), "OK") if denom else (
        n, np.nan, "CONSTANT_COMMON_SCORE")


def ensemble_order(orders: list[np.ndarray]) -> list[int]:
    """Pick without access to future quotes. Shared ranks break ties before code order."""
    if any(len(q) == 0 for q in orders):
        return []
    picks = []
    ranks = [{int(code): r for r, code in enumerate(q[:20], 1)} for q in orders]
    for cutoff in (10, 20):
        shared = set.intersection(*(set(map(int, q[:cutoff])) for q in orders))
        chosen = sorted(shared - set(picks), key=lambda c: (sum(r[c] for r in ranks), c))
        picks.extend(chosen[:5 - len(picks)])
    for rank in range(max(len(q) for q in orders)):
        for q in orders:
            if rank < len(q) and int(q[rank]) not in picks and len(picks) < 5:
                picks.append(int(q[rank]))
        if len(picks) == 5:
            break
    return picks


def daily_evidence(models: list[Model], tape: Tape, axis: Axis, config: dict):
    pairs = list(combinations([m.model_id for m in models], 2))
    consensus = pairs + ([tuple(m.model_id for m in models)] if len(models) == 3 else [])
    selections = {m.model_id: {} for m in models} | {"A_ICE_FUSION": {}, "B_ICE_ONLY": {}}
    exposure, correlations, coverage, top_availability = [], [], [], []
    rules = config["rules"]
    for year, (begin, end) in axis.year_bounds.items():
        current = {}
        for model in models:
            current[model.model_id], rows = load_model_year(model, year, tape, axis)
            coverage.extend(rows)
        for day in range(begin, end + 1):
            by_model = {m: records[day] for m, records in current.items()}
            for m, val in by_model.items():
                selections[m][day] = val.order[:5].tolist()
            if axis.regimes[day] == "R1":
                fused = ensemble_order([by_model[m].order for m in rules["fusion_models"]])
                selections["A_ICE_FUSION"][day] = fused
                selections["B_ICE_ONLY"][day] = fused
            else:
                selections["A_ICE_FUSION"][day] = selections[rules["primary"]][day]
                selections["B_ICE_ONLY"][day] = []
            for a, b in pairs:
                n, rho, why = rank_correlation(by_model[a], by_model[b])
                correlations.append((day, f"{a}+{b}", n, rho, why))
            for group in consensus:
                source = [by_model[m].order for m in group]
                label = "+".join(group)
                for k in rules["top_k"]:
                    if any(len(q) < k for q in source):
                        continue
                    top_availability.append((day, label, k))
                    counts = Counter(int(code) for q in source for code in q[:k])
                    for code, hits in counts.items():
                        if hits in {1, len(group)}:
                            exposure.append((day, label, k, code, hits == len(group)))
        print("verified score regimes for", year, "sessions", end - begin + 1, flush=True)
    return (pd.DataFrame(correlations, columns=["day", "pair", "common_finite", "spearman", "status"]),
            pd.DataFrame(exposure, columns=["day", "group", "top_k", "code", "resonance"]),
            pd.DataFrame(top_availability, columns=["day", "group", "top_k"]),
            pd.DataFrame(coverage), selections, ["+".join(group) for group in consensus])


def scopes(axis: Axis):
    ranges = [("PERIOD", label, start, len(axis.sessions) - 1)
              for label, start in axis.window_start.items()]
    ranges += [("YEAR", str(year), a, b) for year, (a, b) in axis.year_bounds.items()]
    for scope, label, first, last in ranges:
        for regime in ("ALL", *REGIMES):
            m = np.zeros(len(axis.sessions), dtype=bool)
            m[first:last + 1] = True
            if regime != "ALL":
                m &= axis.regimes == regime
            yield scope, label, first, last, regime, m


def summarize_rho(daily: pd.DataFrame, axis: Axis) -> pd.DataFrame:
    rows = []
    for pair, group in daily.groupby("pair", sort=True):
        days = group["day"].to_numpy()
        for scope, period, _, _, regime, m in scopes(axis):
            x = group.loc[m[days]]
            rho = x["spearman"].dropna()
            rows.append({"scope": scope, "window": period, "regime": regime, "pair": pair,
                         "calendar_days": int(m.sum()), "usable_days": len(rho),
                         "missing_overlap_days": int(x["status"].eq("FEWER_THAN_2_COMMON_FINITE").sum()),
                         "constant_score_days": int(x["status"].eq("CONSTANT_COMMON_SCORE").sum()),
                         "common_finite_keys": int(x["common_finite"].sum()),
                         "median_common_finite_per_usable_day": x.loc[rho.index, "common_finite"].median(),
                         "spearman_mean": rho.mean(), "spearman_median": rho.median()})
    return pd.DataFrame(rows)


def attach_outcomes(exposure: pd.DataFrame, tape: Tape, horizons: list[int]) -> pd.DataFrame:
    d, c = exposure["day"].to_numpy(dtype=int), exposure["code"].to_numpy(dtype=int)
    end = tape.opening.shape[0] - 1
    entry = np.minimum(d + 1, end)
    buy = tape.tradable[entry, c]
    entry_has_quote = tape.has_liquid_quote[entry, c]
    for h in horizons:
        ex = np.minimum(d + h + 1, end)
        mature = d + h + 1 <= end
        valid_exit = tape.tradable[ex, c]
        exit_has_quote = tape.has_liquid_quote[ex, c]
        eligible = mature & buy & valid_exit
        ret = np.full(len(d), np.nan)
        ret[eligible] = tape.opening[ex[eligible], c[eligible]] / tape.opening[entry[eligible], c[eligible]] - 1
        exposure[f"gross_{h}"] = ret
        exposure[f"status_{h}"] = np.select(
            [~mature, ~entry_has_quote, ~buy, ~exit_has_quote, ~valid_exit],
            ["NOT_MATURED", "ENTRY_QUOTE_PROXY_EXCLUDED", "ENTRY_ONE_PRICE_PROXY_EXCLUDED",
             "EXIT_QUOTE_PROXY_EXCLUDED", "EXIT_ONE_PRICE_PROXY_EXCLUDED"],
            default="OPEN_QUOTE_PROXY_ONLY")
    return exposure


def distribution(x: np.ndarray) -> tuple:
    if len(x) == 0:
        return np.nan, np.nan, np.nan, np.nan
    low, high = np.quantile(x, [.01, .99])
    return float(x.mean()), float(np.median(x)), float(np.clip(x, low, high).mean()), float((x > 0).mean())


def paired_event_rows(sub: pd.DataFrame, h: int, cost: int) -> dict:
    returns = sub[f"gross_{h}"].to_numpy(dtype=float)
    days = sub["day"].to_numpy()
    is_shared = sub["resonance"].to_numpy(dtype=bool)
    valid = np.isfinite(returns)
    res, ctrl = valid & is_shared, valid & ~is_shared
    same = np.intersect1d(days[res], days[ctrl])
    on_date = np.isin(days, same)
    a, b = returns[res & on_date] - cost / 10000, returns[ctrl & on_date] - cost / 10000
    r = {"matched_signal_days": len(same), "resonance_n": len(a), "exclusive_n": len(b),
         "pre_match_resonance_usable": int(res.sum()), "pre_match_exclusive_usable": int(ctrl.sum()),
         "not_matured_stock_days": int(sub[f"status_{h}"].eq("NOT_MATURED").sum()),
         "entry_missing_quote_stock_days": int(sub[f"status_{h}"].eq("ENTRY_QUOTE_PROXY_EXCLUDED").sum()),
         "entry_one_price_stock_days": int(sub[f"status_{h}"].eq("ENTRY_ONE_PRICE_PROXY_EXCLUDED").sum()),
         "exit_missing_quote_stock_days": int(sub[f"status_{h}"].eq("EXIT_QUOTE_PROXY_EXCLUDED").sum()),
         "exit_one_price_stock_days": int(sub[f"status_{h}"].eq("EXIT_ONE_PRICE_PROXY_EXCLUDED").sum())}
    for name, av, bv in zip(("mean", "median", "winsor1_mean", "win_rate"),
                            distribution(a), distribution(b), strict=True):
        r[f"resonance_{name}"], r[f"exclusive_{name}"], r[f"delta_{name}"] = av, bv, av - bv
    return r


def summarize_events(exposure, available, group_names, tape, axis, config):
    rules = config["rules"]
    attach_outcomes(exposure, tape, rules["event_horizons"])
    rows = []
    for group in group_names:
        for k in rules["top_k"]:
            sub = exposure.loc[exposure["group"].eq(group) & exposure["top_k"].eq(k)]
            days = sub["day"].to_numpy()
            dates = available.loc[available["group"].eq(group) & available["top_k"].eq(k), "day"].to_numpy(dtype=int)
            for scope, period, _, _, regime, m in scopes(axis):
                use = sub.loc[m[days]]
                for h in rules["event_horizons"]:
                    for c in rules["round_trip_bp"]:
                        rows.append({"scope": scope, "window": period, "regime": regime, "group": group,
                                     "top_k": k, "horizon": h, "round_trip_bp": c,
                                     "calendar_days": int(m.sum()), "native_top_k_ready_days": int(m[dates].sum()),
                                     **paired_event_rows(use, h, c)})
    return pd.DataFrame(rows)


@dataclass
class Ticket:
    code: int
    quantity: float
    sell_at: int
    exit_fee: float
    last_mark: float


def replay_curve(tape: Tape, selections: dict, first: int, last: int, signal_mask: np.ndarray,
                 cost_bp: int, sleeve_count=5) -> pd.DataFrame:
    """Five cash-funded cohorts; orders are determined on D, independently of quotes on D+1."""
    half_fee = cost_bp / 20000
    cash = np.full(sleeve_count, 1 / sleeve_count)
    live: list[list[Ticket]] = [[] for _ in cash]
    trace = []
    for day in range(first, last + 1):
        sold = bought = buy_turnover = sell_turnover = stale = blocked = 0
        deferred_one_price = deferred_missing = excluded_one_price = excluded_missing = no_cash = 0
        for sleeve, tickets in enumerate(live):
            retained = []
            for t in tickets:
                if day >= t.sell_at and tape.tradable[day, t.code]:
                    gross = t.quantity * tape.opening[day, t.code]
                    cash[sleeve] += gross - t.exit_fee
                    sell_turnover += gross
                    sold += 1
                else:
                    if day >= t.sell_at:
                        if tape.has_liquid_quote[day, t.code]:
                            deferred_one_price += 1
                        else:
                            deferred_missing += 1
                    retained.append(t)
            live[sleeve] = retained
        # The first row establishes capital. Selection begins at this window's first close.
        pick = selections.get(day - 1, []) if day > first and signal_mask[day - 1] else []
        if len(pick) > 5 or len(set(pick)) != len(pick):
            raise ValueError("Invalid funded sleeve selection")
        sleeve = (day - first - 1) % sleeve_count
        if live[sleeve] and pick:
            blocked = len(pick)
        elif pick:
            notional = cash[sleeve] / 5 / (1 + half_fee)
            for code in pick:
                if notional <= 0:
                    no_cash += 1
                    continue
                if not tape.tradable[day, code]:
                    if tape.has_liquid_quote[day, code]:
                        excluded_one_price += 1
                    else:
                        excluded_missing += 1
                    continue
                opening = tape.opening[day, code]
                live[sleeve].append(Ticket(code, notional / opening, day + 5, notional * half_fee, opening))
                cash[sleeve] -= notional * (1 + half_fee)
                buy_turnover += notional
                bought += 1
        equity = float(cash.sum())
        gross_value = 0.0
        liabilities = 0.0
        for tickets in live:
            for t in tickets:
                if tape.has_liquid_quote[day, t.code]:
                    t.last_mark = tape.closing[day, t.code]
                else:
                    stale += 1
                gross_value += t.quantity * t.last_mark
                liabilities += t.exit_fee
        equity += gross_value - liabilities
        if cash.min() < -1e-12 or equity <= 0 or any(len(tickets) > 5 for tickets in live):
            raise ValueError("Non-funded position or nonpositive NAV")
        trace.append({"day": day, "nav": equity, "cash": float(cash.sum()),
                      "gross_marked_inventory": gross_value, "accrued_exit_fees": liabilities,
                      "buy_notional": buy_turnover, "sell_notional": sell_turnover,
                      "planned": len(pick), "bought": bought, "sold": sold,
                      "entry_excluded": excluded_one_price + excluded_missing + no_cash,
                      "entry_one_price": excluded_one_price, "entry_missing_quote": excluded_missing,
                      "entry_no_cash": no_cash, "reuse_blocked": blocked,
                      "due_exit_still_missing": deferred_one_price + deferred_missing,
                      "due_exit_one_price": deferred_one_price, "due_exit_missing_quote": deferred_missing,
                      "stale_marks": stale,
                      "open_positions": sum(map(len, live))})
    return pd.DataFrame(trace)


def portfolio_metrics(curve: pd.DataFrame, axis: Axis, ann: int) -> dict:
    nav = curve["nav"].to_numpy()
    days = curve["day"].to_numpy()
    first, end = axis.sessions[days[0]], axis.sessions[days[-1]]
    periodic = nav[1:] / nav[:-1] - 1
    years = (end - first).days / 365.2425
    growth = nav[-1] ** (1 / years) - 1 if years > 0 else np.nan
    sd = periodic.std(ddof=1) if len(periodic) >= 2 else np.nan
    sharpe = periodic.mean() / sd * np.sqrt(ann) if sd > 0 else np.nan
    underwater = nav / np.maximum.accumulate(nav) - 1
    trough = int(np.argmin(underwater))
    peak = int(np.argmax(nav[:trough + 1]))
    maxdd = float(underwater[trough])
    return {"calendar_days": len(nav), "terminal_nav": nav[-1], "cagr": growth,
            "annualized_sharpe": sharpe, "max_drawdown": maxdd,
            "drawdown_peak_date": axis.sessions[days[peak]].date().isoformat(),
            "drawdown_trough_date": axis.sessions[days[trough]].date().isoformat(),
            "calmar": growth / abs(maxdd) if maxdd < 0 else np.nan,
            "annualized_two_way_turnover": (curve["buy_notional"].sum() + curve["sell_notional"].sum())
                                          / nav.mean() * ann / len(nav),
            "planned_seats": int(curve["planned"].sum()), "bought_seats": int(curve["bought"].sum()),
            "sold_seats": int(curve["sold"].sum()), "entry_excluded_seats": int(curve["entry_excluded"].sum()),
            "entry_one_price_seats": int(curve["entry_one_price"].sum()),
            "entry_missing_quote_seats": int(curve["entry_missing_quote"].sum()),
            "entry_no_cash_seats": int(curve["entry_no_cash"].sum()),
            "blocked_reuse_seats": int(curve["reuse_blocked"].sum()),
            "deferred_exit_seat_sessions": int(curve["due_exit_still_missing"].sum()),
            "deferred_one_price_exit_seat_sessions": int(curve["due_exit_one_price"].sum()),
            "deferred_missing_exit_quote_seat_sessions": int(curve["due_exit_missing_quote"].sum()),
            "stale_mark_seat_sessions": int(curve["stale_marks"].sum()),
            "terminal_open_positions": int(curve.iloc[-1]["open_positions"]),
            "terminal_cash": float(curve.iloc[-1]["cash"])}


def evaluate_portfolios(tape: Tape, axis: Axis, selections: dict, config: dict):
    metrics, traces = [], []
    rules = config["rules"]
    for scope, window, a, b, regime, mask in scopes(axis):
        if scope == "PERIOD" and regime != "ALL":
            continue
        for strategy, picks in selections.items():
            for cost in rules["round_trip_bp"]:
                curve = replay_curve(tape, picks, a, b, mask, cost, rules["portfolio_sleeves"])
                meta = {"scope": scope, "window": window, "signal_regime": regime, "strategy": strategy,
                        "hold_sessions": 5, "round_trip_bp": cost, "active_signal_regime_days": int(mask.sum())}
                metrics.append(meta | portfolio_metrics(curve, axis, rules["annualization_sessions"]))
                if scope == "PERIOD":
                    curve.insert(0, "trade_date", axis.sessions[curve.pop("day")].strftime("%Y-%m-%d"))
                    curve.insert(0, "round_trip_bp", cost)
                    curve.insert(0, "strategy", strategy)
                    curve.insert(0, "window", window)
                    traces.append(curve)
    return pd.DataFrame(metrics), pd.concat(traces, ignore_index=True)


def write_json(path: Path, value) -> None:
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def csv(path: Path, frame: pd.DataFrame) -> None:
    with path.open("x", encoding="utf-8", newline="") as f:
        frame.to_csv(f, index=False, float_format="%.12g")


def result_reference(path: Path) -> dict:
    with path.open("rb") as f:
        return {"bytes": path.stat().st_size, "sha256": file_digest(f, "sha256").hexdigest()}


def input_report(config_path, anchors, models):
    return FLAGS | {"status": "SHA_AND_BYTE_SIZE_VERIFIED_BEFORE_ANY_PARQUET_DECODING",
                    "registry": result_reference(config_path),
                    "assets": {label: ref.reference() for label, ref in anchors.items()},
                    "model_sources": {m.model_id: {"model_tag": m.tag, "receipt": m.receipt.reference(),
                                      "score_assets": {y: ref.reference() for y, ref in m.score_files.items()},
                                      "native_declared_gap_days": (len(m.declared_gaps)
                                                                    if m.declared_gaps is not None else None)}
                                      for m in models}}


CONTRACT = (
    "Spearman averages tied ascending raw-score ranks over each day's finite shared signed-pool keys. "
    "Raw-score coverage includes scored owner gap days on which B1 did not issue native Top5.",
    "Top-k uses only authenticated native ordinals. Any model lacking native Top5 or fewer than k "
    "scores makes the day unavailable for that comparison. Controls are names in exactly one model's Top-k; "
    "events use only signal dates with at least one usable resonance and one usable exclusive stock for the same horizon. "
    "Each usable stock-day has equal weight; winsorization clips each group at its own 1st and 99th percentiles.",
    "Outcomes use the signed common axis. D+1 open enters, D+4/D+5/D+6 open exits H3/H4/H5; "
    "year tables group by signal year and may use scheduled exits in the next year when already observed. "
    "Both entry and exit require positive raw volume and amount and conservatively exclude every one-price raw OHLC bar. "
    "An observed one-price mark does not establish ability to execute. Exchange limits and auction fills are not verified. "
    "Trade net return is exit/entry-1 minus total round-trip basis points.",
    "Portfolio A uses primary native Top5 on R2-R5, mixes on R1. Portfolio B uses that same R1 "
    "rule only. R1 requires native rank availability from the configured fusion models. Common Top10 first, "
    "then common Top20, each by summed native rank then security code; remaining seats filled via "
    "round-robin native ranks in registry order. Signal selections are frozen before execution quotes.",
    "Portfolio simulates five rotating sleeved cash accounts, no leverage, five equal cash tickets "
    "per active cohort, blocked/missing entries remain cash, no replacement. D+6 open scheduled exits; missing "
    "or one-price exits delay until next supported non-one-price quote; settle before reuse and block new "
    "entries only for that sleeve. Marks use observed positive-volume/amount closes, including price marks "
    "on one-price days, or carry the latest supported mark. "
    "Round-trip cost is split in two on entry notional, with exit cost accrued on opening. "
    "Turnover sums proxy buy and sell traded notionals / mean daily NAV, annualized on 252 sessions. "
    "Independent windows and yearly signal-regime cohorts start at NAV 1 on the first session, use all "
    "calendar sessions in that window and retain terminal inventory marked rather than simulating future exits; "
    "year-regime masks filter only signals, never timetable/settlement. CAGR uses elapsed calendar years, "
    "Sharpe daily excess versus zero with 252 multiplier and sample standard deviation.",
    "Holdout had been owner-unsealed and later-day QFQ/static ST are authorized research proxies. "
    "Historic fit occurred in the source annual weights; this evaluation runs no FIT and does not promote OLD28."
)


def summary_document(corr, events, portfolios, coverage, axis, config):
    ids = [m["id"] for m in config["models"] if m["enabled"]]
    pair = "+".join(ids[:2])
    notes = [
        "# V4 B1-59 × OLD28 历史整合评测", "",
        f"共同时间轴 {axis.sessions[axis.first].date()} 至 {axis.sessions[-1].date()}，"
        f"共 {len(axis.sessions)-axis.first:,} 个交易日。"
        "沿用属主授权的等比前复权晚锚与静态 ST，PIT 未认证，收益均为开盘报价代理。"
        "进出均保守排除原始四价相同的报价，实际成交未知。",
        "", "## 日截面 Spearman 与 H5 共振净均值增量", "",
        "| 区间 | 日数 | 全态均值／中位 | R1 均值／中位（天数） | Top10 40／60bp | Top20 40／60bp | Top10／Top20 配对天数 |",
        "|---|---:|---:|---:|---:|---:|---:|"
    ]
    def pct(x):
        return f"{x:+.4%}" if pd.notna(x) else "—"
    for window in axis.window_start:
        c = corr.loc[corr["window"].eq(window) & corr["pair"].eq(pair)].set_index("regime")
        e = events.loc[events["window"].eq(window) & events["group"].eq(pair)
                       & events["regime"].eq("ALL") & events["horizon"].eq(5)]
        all_ = c.loc["ALL"]
        r1 = c.loc["R1"]
        cells, counts = [], []
        for k in config["rules"]["top_k"]:
            p = e.loc[e["top_k"].eq(k)].sort_values("round_trip_bp")
            cells.append("／".join(pct(x) for x in p["delta_mean"]))
            counts.append(str(int(p["matched_signal_days"].iloc[0])))
        notes.append(f"| {window} | {int(all_['calendar_days']):,} | "
                     f"{all_['spearman_mean']:.4f}／{all_['spearman_median']:.4f} | "
                     f"{r1['spearman_mean']:.4f}／{r1['spearman_median']:.4f}（{int(r1['usable_days'])}） | "
                     f"{' | '.join(cells)} | {'／'.join(counts)} |")
    notes.extend(["", "## H5 五槽期末净值", "",
                  "| 区间 | B1-59 40／60bp | OLD28 40／60bp | A 40／60bp | B 40／60bp |",
                  "|---|---:|---:|---:|---:|"])
    for window in axis.window_start:
        vals = []
        for strategy in [*ids[:2], "A_ICE_FUSION", "B_ICE_ONLY"]:
            p = portfolios.loc[portfolios["window"].eq(window) & portfolios["strategy"].eq(strategy)]
            vals.append("／".join(f"{x:.4f}" for x in p.sort_values("round_trip_bp")["terminal_nav"]))
        notes.append(f"| {window} | {' | '.join(vals)} |")
    notes.extend(["", "A 在 R2–R5 用 B1-59，在 R1 用共振优先的双核。B 仅在 R1 发信号；"
                  "其它日期闲置资金留现金，先前仓位按 H5 合同退出。每窗重新以 1.0 开始。",
                  "", "模型源排名覆盖", ""])
    for m, sub in coverage.groupby("model"):
        gaps = sub.loc[sub["native_rank_rows"].eq(0)]
        notes.append(f"- {m} 有原生排名 {len(sub)-len(gaps):,} 日，缺 {len(gaps):,} 日，"
                     f"R1 缺 {gaps['regime'].eq('R1').sum():,} 日。未补造票。")
    notes.extend(["", "共振结果是匹配日期的描述统计，非显著性或实盘结论。"
                  "OLD28 上游研究产物已验收，原业务决策 HOLD_KEEP_OLD31。"
                  "本批 FIT=0、orders_sent=false、production_allowed=false、8873/18874 访问=0。", ""])
    return "\n".join(notes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--preflight-only", action="store_true")
    a = parser.parse_args()
    config = json.loads(a.registry.read_text(encoding="utf-8"))
    anchors, models = pin_inputs(config)
    report = input_report(a.registry, anchors, models)
    # An existing directory is intentional for resumable handoff. Never overwrite its artifacts.
    a.output.mkdir(parents=True, exist_ok=True)
    write_json(a.output / "SOURCE_PREFLIGHT.json", report)
    print("SHA/bytes preflight PASS", len(models), "models", flush=True)
    if a.preflight_only:
        return
    axis = load_axis(anchors["routing"], config)
    tape = setup_tape(anchors, axis)
    daily, exposure, availability, coverage, orders, groups = daily_evidence(models, tape, axis, config)
    corr = summarize_rho(daily, axis)
    events = summarize_events(exposure, availability, groups, tape, axis, config)
    portfolio, nav = evaluate_portfolios(tape, axis, orders, config)
    daily.insert(0, "trade_date", axis.sessions[daily.pop("day")].strftime("%Y-%m-%d"))
    daily.insert(1, "regime", axis.regimes[axis.index(daily["trade_date"])])
    outputs = {SPEARMAN: corr, RESONANCE: events, PORTFOLIO: portfolio, NAV: nav, HISTORY: daily, GAPS: coverage}
    for filename, frame in outputs.items():
        csv(a.output / filename, frame)
    summary = a.output / "ENSEMBLE_ONE_PAGE.md"
    with summary.open("x", encoding="utf-8") as f:
        f.write(summary_document(corr, events, portfolio, coverage, axis, config))
    items = {filename: result_reference(a.output / filename) | {"rows": len(frame)}
             for filename, frame in outputs.items()}
    items[summary.name] = result_reference(summary)
    coverage_evidence = {}
    for model_id, sub in coverage.groupby("model", sort=True):
        md = {}
        for label, first in axis.window_start.items():
            x = sub.loc[sub["trade_date"].ge(axis.sessions[first].date().isoformat())]
            md[label] = {"signal_sessions": len(x), "native_rank_dates": int(x["native_rank_rows"].gt(0).sum()),
                         "native_rank_gap_dates": int(x["native_rank_rows"].eq(0).sum()),
                         "finite_score_dates": int(x["finite_scores"].gt(0).sum()),
                         "r1_calendar_dates": int(x["regime"].eq("R1").sum()),
                         "r1_native_rank_gap_dates": int((x["regime"].eq("R1") & x["native_rank_rows"].eq(0)).sum()),
                         "gap_reasons": {str(k): int(v) for k, v in
                             x.loc[x["native_rank_rows"].eq(0), "coverage"].value_counts().items()}}
        coverage_evidence[model_id] = md
    write_json(a.output / "ENSEMBLE_EVALUATION_RECEIPT.json", FLAGS | {
        "status": "CANDIDATE_FOR_INDEPENDENT_REVIEW", "source_preflight": result_reference(a.output / "SOURCE_PREFLIGHT.json"),
        "evaluator": result_reference(Path(__file__)), "registry": report["registry"], "files": items,
        "range": [axis.sessions[axis.first].date().isoformat(), axis.sessions[-1].date().isoformat()],
        "calendar_sessions": len(axis.sessions) - axis.first, "model_coverage": coverage_evidence,
        "no_fit_dependency_imported": not any(name.startswith("sklearn") for name in __import__("sys").modules),
        "pool_and_price_basis": PRICE_BASIS, "proxy_only": True, "methodology": CONTRACT,
        "disabled_model_ids": [m["id"] for m in config["models"] if not m["enabled"]],
        "rules": config["rules"], "8873_18874_accesses": 0, "network": "offline execution expected",
        "observed_parent_pid": os.getppid()})
    print("Completed", len(axis.sessions) - axis.first, "sessions", flush=True)


if __name__ == "__main__":
    main()
