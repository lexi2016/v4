"""Condition-time feature tape and the five-dimensional research summaries."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np
import pandas as pd

from whitebox_data import board

AGES = (1, 3, 5)
DIMENSIONS = {
    "ACTIVITY": ("RET_1D", "RET_3D", "RET_5D", "VR20", "VR60", "AMP_1D",
                 "CLV", "BODY_RATIO", "UP_SHADOW_RATIO", "NR_20", "VCV_20"),
    "STRUCTURE": ("WHITE_GT_YELLOW", "WHITE_BIAS", "YELLOW_BIAS", "MA_ALIGNMENT",
                  "PULLBACK_FROM_HIGH20", "MA3_VOL_OVER_MA20_VOL"),
    "POSITION": ("POS250", "low60_gain", "RESID_MOM_60", "RESID_PCT"),
    "LIQUIDITY": ("AMT20", "AMT20_PCT", "ASYM_ILLIQ"),
}
TERMINAL_COST = .003


def ratio(a, b, valid):
    return np.divide(a, b, out=np.full(np.shape(a), np.nan), where=valid & (b > 0))


def percentile_tape(values, pool):
    out = np.empty(values.shape, dtype=np.float32)
    for i in range(0, len(values), 64):
        end = i + 64
        block = np.where(pool[i:end], values[i:end], np.nan)
        out[i:end] = pd.DataFrame(block, copy=False).rank(axis=1, method="average", pct=True).to_numpy()
    return out


def make_features(stage):
    tape = stage.tape
    dims = tape.close.shape
    values = {name: np.full(dims, np.nan, dtype=np.float32)
              for names in DIMENSIONS.values() for name in names
              if name not in ("AMT20_PCT", "RESID_PCT")}
    good = tape.ohlc_valid & tape.volume_positive
    for begin in range(0, dims[1], 96):
        section = slice(begin, begin + 96)
        valid = good[:, section]
        close, op, high, low, volume, amount = (
            np.where(valid, a[:, section], np.nan)
            for a in (tape.close, tape.open, tape.high, tape.low, tape.volume, tape.amount)
        )
        factor = stage.factor_module.compute_daily_features(close, op, amount,
                                                            tape.common_pool_ew_return).values
        for key in ("NR_20", "VCV_20", "ASYM_ILLIQ", "RESID_MOM_60"):
            values[key][:, section] = factor[key]
        spread = high - low
        flat = valid & (spread == 0)
        for key, numerator in (
            ("CLV", close - low), ("BODY_RATIO", np.abs(close - op)),
            ("UP_SHADOW_RATIO", high - np.maximum(op, close)),
        ):
            normalized = ratio(numerator, spread, valid)
            normalized[flat] = .5 if key == "CLV" else 0.
            values[key][:, section] = normalized
        lag = np.full_like(close, np.nan)
        lag[1:] = close[:-1]
        values["AMP_1D"][:, section] = ratio(spread, lag, valid)
        for age in AGES:
            values[f"RET_{age}D"][age:, section] = ratio(close[age:], close[:-age], valid[age:]) - 1.
        for j in range(valid.shape[1]):
            k = begin + j
            rows = np.flatnonzero(valid[:, j])
            if not len(rows):
                continue
            price = pd.Series(close[rows, j])
            series = price.to_numpy()
            vol = pd.Series(volume[rows, j])
            am = pd.Series(amount[rows, j])
            hi = pd.Series(high[rows, j])
            lo = pd.Series(low[rows, j])

            def mean(column, window):
                return column.rolling(window, min_periods=window).mean().to_numpy()

            white = price.ewm(alpha=2 / 11, adjust=False).mean().ewm(alpha=2 / 11, adjust=False).mean().to_numpy()
            yellow = sum(mean(price, h) for h in (14, 28, 57, 114)) / 4.
            lag_low60 = lo.rolling(60, min_periods=60).min().to_numpy()
            max20 = hi.rolling(20, min_periods=20).max().to_numpy()
            m5, m10, m20, m60 = (mean(price, h) for h in (5, 10, 20, 60))
            v20, v60 = (mean(vol, h) for h in (20, 60))
            has_white = np.isfinite(white) & np.isfinite(yellow)
            ma_valid = np.isfinite(m60)
            values["WHITE_GT_YELLOW"][rows, k] = np.where(has_white, white > yellow, np.nan)
            values["WHITE_BIAS"][rows, k] = series / white - 1.
            values["YELLOW_BIAS"][rows, k] = series / yellow - 1.
            values["MA_ALIGNMENT"][rows, k] = np.where(
                ma_valid, np.where((m5 > m10) & (m10 > m20) & (m20 > m60), 1.,
                                   np.where((m5 < m10) & (m10 < m20) & (m20 < m60), -1., 0.)),
                np.nan
            )
            values["PULLBACK_FROM_HIGH20"][rows, k] = series / max20 - 1.
            values["MA3_VOL_OVER_MA20_VOL"][rows, k] = mean(vol, 3) / v20
            values["VR20"][rows, k], values["VR60"][rows, k] = vol.to_numpy() / v20, vol.to_numpy() / v60
            values["POS250"][rows, k] = price.rolling(250, min_periods=250).rank(method="average", pct=True)
            values["low60_gain"][rows, k] = series / lag_low60 - 1.
            values["AMT20"][rows, k] = mean(am, 20)
    values["AMT20_PCT"] = percentile_tape(values["AMT20"], tape.common_pool)
    values["RESID_PCT"] = percentile_tape(values["RESID_MOM_60"], tape.common_pool)
    return values


@dataclass(slots=True)
class Outcomes:
    strict: np.ndarray
    legacy: np.ndarray
    h5: np.ndarray
    h10: np.ndarray


def outcomes(stage):
    tape = stage.tape
    n = stage.stop - stage.start
    shape = n, len(tape.codes)
    strict, legacy, h5, h10 = (np.full(shape, np.nan, dtype=np.float32) for _ in range(4))
    for local, d in enumerate(range(stage.start, stage.stop)):
        strict[local], legacy[local] = board(stage, d, strict=True), board(stage, d, strict=False)
        if d + 1 >= stage.stop:
            continue
        entry = d + 1
        acceptable = ~(stage.entry_blocked[entry] | stage.entry_unknown[entry] | stage.missing[entry])
        for matrix, horizon in ((h5, 5), (h10, 10)):
            leave = entry + horizon
            if leave >= stage.stop:
                continue
            flags = stage.legacy_limit
            available = (acceptable & flags.confirmed_bar[leave] & ~flags.close_blocked[leave]
                         & ~flags.close_unknown[leave] & ~flags.known_suspended[leave])
            gross = ratio(tape.close[leave], tape.open[entry], available)
            matrix[local] = gross * (1 - TERMINAL_COST) / (1 + TERMINAL_COST) - 1.
    return Outcomes(strict, legacy, h5, h10)


def summary(values):
    finite = values[np.isfinite(values)]
    if not len(finite):
        return {"n": 0, "mean": None, "q25": None, "median": None, "q75": None,
                "win_rate": None, "p5": None, "p95": None}
    tails = np.quantile(finite, (.05, .25, .5, .75, .95))
    return {
        "n": len(finite), "mean": float(np.mean(finite, dtype=np.float64)),
        "q25": float(tails[1]), "median": float(tails[2]), "q75": float(tails[3]),
        "win_rate": float((finite > 0).mean()), "p5": float(tails[0]), "p95": float(tails[4]),
    }


def portraits(stage, features, result, split):
    row_slice = slice(stage.start, stage.stop)
    pool = stage.tape.common_pool[row_slice]
    valid = stage.tape.ohlc_valid[row_slice] & stage.tape.volume_positive[row_slice]
    regimes = stage.raw_regimes[row_slice]
    rows = []
    for regime, mask in (("R1", regimes == "R1"), ("NORMAL_R2_R5", regimes != "R1")):
        groups = {
            "TOP200_WINNERS": result.strict == 1,
            "COMMON_POOL_OTHERS_OBSERVED": result.strict == 0,
            "FULL_MARKET_REST_DESCRIPTIVE": valid & (result.strict != 1),
            "FULL_QUOTE_MARKET_OUTSIDE_FROZEN_POOL": valid & ~pool,
            "COMMON_POOL_UNRESOLVED_TOP200": pool & ~np.isfinite(result.strict),
        }
        for cohort, group in groups.items():
            take = group & mask[:, None]
            total = int(take.sum())
            if not total:
                continue
            row = {"split": split, "regime_group": regime, "cohort": cohort, "stock_days": total}
            for dim, columns in DIMENSIONS.items():
                for column in columns:
                    rows.append({**row, "dimension": dim, "feature": column,
                                 **summary(features[column][row_slice][take])})
            for horizon, matrix in ((5, result.h5), (10, result.h10)):
                rows.append({**row, "dimension": "NET_OUTCOME_60BP", "feature": f"H{horizon}",
                             **summary(matrix[take])})
            for bucket, bounds in (("LOW", (0., .2)), ("MID", (.2, .6)), ("HIGH", (.6, 1.))):
                x = features["POS250"][row_slice][take]
                category = np.where(np.isfinite(x), (x >= bounds[0] if bucket != "HIGH" else x > .6)
                                    & (x < bounds[1] if bucket == "LOW" else x <= bounds[1]), np.nan)
                rows.append({**row, "dimension": "POSITION", "feature": f"POS250_{bucket}_SHARE",
                             **summary(category)})
    return rows


def board_industry(stage, result, split):
    mapping = stage.industry
    if not mapping:
        return [{"split": split, "industry_scope": "CANNOT_CONFIRM_NO_ADMITTED_MAPPING",
                 "status": "STATIC_INDUSTRY_EXPLORATORY_ONLY", "covered_winners": 0,
                 "total_winners": int(np.nansum(result.strict)), "hhi": None, "top3_share": None}]
    codes = [mapping.get(code, ("", ""))[0] for code in stage.tape.codes]
    asof = next(iter(mapping.values()))[1]
    output = []
    for d, hit in enumerate(result.strict):
        indices = np.flatnonzero(hit == 1)
        if not len(indices):
            continue
        count = defaultdict(int)
        for code in indices:
            if codes[code]:
                count[codes[code]] += 1
        names = sorted(count, key=lambda name: (-count[name], name))
        covered = sum(count.values())
        row = {
            "split": split, "trade_date": str(stage.tape.days[stage.start + d]),
            "market_regime": str(stage.raw_regimes[stage.start + d]),
            "status": "STATIC_INDUSTRY_EXPLORATORY_ONLY", "industry_scope": "STATIC_MAPPING_DESCRIPTIVE",
            "static_map_asof": asof, "total_winners": len(indices), "covered_winners": covered,
            "hhi": sum((value / covered) ** 2 for value in count.values()) if covered else None,
            "top3_share": sum(count[name] for name in names[:3]) / covered if covered else None,
        }
        for index, name in enumerate(names[:3], 1):
            row[f"industry_{index}"] = name
            row[f"industry_{index}_winners"] = count[name]
        output.append(row)
    return output
