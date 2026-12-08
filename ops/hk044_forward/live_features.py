"""Bounded V4 D-1 factor projection for the HK-044 decision packet."""
from __future__ import annotations

from datetime import date, timedelta
import json

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from v3_shared_data.shared_data.hk_0_2 import read_verified_hk_0_2_live_projection

from .evidence import file_sha, require

DAY_FIELDS = ["close", "high", "low", "amount", "trade"]
DNA_MANIFEST_SHA = "9b8927962dd3bf60ae959bad824ed5cf890d0cf1dc9c8a8f728a917e273be4db"
DNA_ARTIFACT_SHA = "ee2e1783e0218aa6b6eead365d730a6bf5b9ac215740cfcb6b930efbf8ac3367"
TICK_LIMITS = (0.25, 0.5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 9995)
TICK_SIZES = (0.001, 0.005, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5)


def read_asset(shared, codes, prior):
    end = prior.replace("-", "")
    floor = (date.fromisoformat(prior) - timedelta(days=65)).strftime("%Y%m%d")
    frame, identity, manifest = read_verified_hk_0_2_live_projection(
        shared, start=floor, end=end, symbols=tuple(sorted(codes)), columns=tuple(DAY_FIELDS)
    )
    native = identity["native_observation"] or {}
    require(native.get("fields", {}).get("price", {}).get("transform") == "NONE",
            "native VIPDOC price-transform evidence absent")
    return frame, identity, manifest


def supported_spread(close):
    index = np.searchsorted(TICK_LIMITS, close, side="right")
    return TICK_SIZES[index] * 10_000 / close if index < len(TICK_SIZES) and close > 0 else None


def finite_or_none(value):
    return float(value) if np.isfinite(value) else None


def derive(panel, observed, prior_quotes, codes, prior, lots, sfc_exclusions, profile):
    verified_prior = {
        "HK." + k: float(v["close_hkd"]) for k, v in prior_quotes.items()
        if v.get("currency") == "HKD" and v.get("close_hkd")
    }
    prior_number = int(prior.replace("-", ""))
    days = sorted(int(day) for day in panel["trade_date"].unique() if int(day) < prior_number)[-41:]
    require(len(days) >= 21, "V4 live rolling projection lacks 21 previous service rows")
    parity = panel[panel["trade_date"].eq(days[-1])].set_index("code_norm")
    report = {code: row for code, row in observed.items() if row.get("currency") == "HKD"}
    compatible = set()
    for code in codes:
        prior_row = prior_quotes.get(code[3:], {})
        if code in parity.index and prior_row.get("turnover_hkd") and verified_prior.get(code):
            native = parity.loc[code]
            if (np.isclose(native.amount, float(prior_row["turnover_hkd"]), atol=2, rtol=2e-6)
                    and np.isclose(native.close, verified_prior[code], atol=0.00005, rtol=1e-7)):
                compatible.add(code)
    frozen = []
    for code, frame in panel.groupby("code_norm", sort=True):
        row = report.get(code[3:])
        base = {"code": code, "d1_date": prior, "eligible": True, "sfc_excluded": code in sfc_exclusions,
                "board_lot": lots.get(code), **profile.get(code, {})}
        if row is None or row["quote_status"] != "QUOTED":
            frozen.append({**base, "feature_status": "D1_NO_FINAL_QUOTE"})
            continue
        close_now = row["close_hkd"]
        if close_now is None or close_now <= 0:
            frozen.append({**base, "feature_status": "D1_NO_FINAL_CLOSE"})
            continue
        current = {key: float(row[name]) if row[name] is not None else np.nan for key, name in (
            ("close", "close_hkd"), ("high", "high_hkd"), ("low", "low_hkd"), ("amount", "turnover_hkd")
        )}
        stored = frame.set_index("trade_date").reindex(days)
        closings = np.r_[stored.close.to_numpy(), current["close"]]
        high = np.r_[stored.high.to_numpy(), current["high"]]
        low = np.r_[stored.low.to_numpy(), current["low"]]
        amounts = np.r_[stored.amount.to_numpy(), current["amount"]]
        with np.errstate(divide="ignore", invalid="ignore"):
            returns = closings[1:] / np.where(closings[:-1] > 0, closings[:-1], np.nan) - 1
            m20 = np.flatnonzero(np.round(high[1:] / np.where(closings[:-1] > 0, closings[:-1], np.nan), 10) >= 1.2)
            mean_amount = np.mean(amounts[-20:]) if code in compatible and np.all(amounts[-20:] > 0) else np.nan
            now = date.fromisoformat(prior)
            last_m20 = None
            if len(m20):
                event_day = str((days + [prior_number])[int(m20[-1]) + 1])
                last_m20 = (now - date(int(event_day[:4]), int(event_day[4:6]), int(event_day[6:]))).days
            clv = (current["close"] - current["low"]) / (current["high"] - current["low"]) if current["high"] > current["low"] else np.nan
            range20 = np.max(high[-20:]) / np.min(low[-20:]) - 1 if np.min(low[-20:]) > 0 else np.nan
            features = {
                "d1_close": current["close"], "d1_amount_hkd": current["amount"],
                "d1_ret1d": returns[-1], "ret_5d": closings[-1] / closings[-6] - 1,
                "ret_20d": closings[-1] / closings[-21] - 1, "max_1d_ret_5d": np.max(returns[-5:]),
                "range_20d": range20, "vol_ratio_20d": current["amount"] / mean_amount,
                "d1_clv": clv,
            }
        if code not in compatible:
            # A mismatch in the report/panel predecessor cannot be imputed.
            for field in ("d1_ret1d", "ret_5d", "ret_20d", "max_1d_ret_5d", "range_20d", "d1_clv"):
                features[field] = np.nan
            last_m20 = None
        frozen.append({**base, **{key: finite_or_none(val) for key, val in features.items()},
                       "d1_tick_bp": supported_spread(current["close"]), "days_since_last_surge20": last_m20,
                       "feature_status": "OWNER_AND_HKEX_PARITY" if code in compatible else "CANNOT_CONFIRM_PREDECESSOR"})
    found = {row["code"] for row in frozen}
    for code in sorted(codes - found):
        frozen.append({"code": code, "d1_date": prior, "eligible": True, "sfc_excluded": code in sfc_exclusions,
                       "feature_status": "D1_OWNER_PROJECTION_MISSING", "board_lot": lots.get(code),
                       **profile.get(code, {})})
    return sorted(frozen, key=lambda row: row["code"]), {
        "days_projected": len(days), "expected_codes": len(codes), "predecessor_amount_close_parity": len(compatible),
        "market_breadth_ma20_d1": "UNKNOWN_UNTIL_MATCHED_BROAD_UNIVERSE",
        "turnover_formula": "D1 HKEX HKD turnover / mean of 20 service sessions including D1",
        "price_basis": "UNADJUSTED_HKD",
    }


def archive_profile(path, manifest_path, codes):
    require(file_sha(manifest_path) == DNA_MANIFEST_SHA, "unregistered historical DNA manifest")
    manifest = json.loads(manifest_path.read_text())
    expected = next(item for item in manifest["files"] if item["path"] == path.name)
    require(expected["d0_max"] <= "2025-12-31" and expected["sha256"] == DNA_ARTIFACT_SHA,
            "sealed or unregistered archive denied before data access")
    require(path.resolve().parent == manifest_path.resolve().parent, "DNA artifact escapes its verified owner")
    sha = file_sha(path)
    require(sha == expected["sha256"] and path.stat().st_size == expected["bytes"], "DNA event SHA/size mismatch")
    table = pq.ParquetFile(path)
    require(table.metadata.num_rows == expected["rows"], "DNA event archive row count differs")
    frame = pq.read_table(path, columns=["code", "d0_date", "is_d0_top5", "is_d0_intraday20"],
                          filters=[("code", "in", sorted(codes))]).to_pandas()
    dates = pd.to_datetime(frame.d0_date)
    require(dates.between(expected["d0_min"], expected["d0_max"]).all(), "DNA archive date range mismatch")
    window_end = pd.Timestamp(expected["d0_max"])
    profile = {}
    for code, rows in frame[frame.code.isin(codes)].groupby("code"):
        top5, m20 = rows.is_d0_top5, rows.is_d0_intraday20
        prior_event = pd.to_datetime(rows.loc[m20.eq(True), "d0_date"]).max()
        profile[code] = {
            "hist_t5_cnt": None if top5.isna().any() else int(top5.sum()),
            "hist_m20_cnt": None if m20.isna().any() else int(m20.sum()),
            "days_since_last_m20": None if pd.isna(prior_event) else int((window_end - prior_event).days),
            "profile_sha256": sha, "profile_first_date": expected["d0_min"], "profile_last_date": expected["d0_max"],
        }
    return profile
