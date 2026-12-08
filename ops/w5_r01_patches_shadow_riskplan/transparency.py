"""Aggregate frozen feature support and observable proxy exposure by year."""
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from signed_inputs import read_history

FEATURE_STATES = ("NO_EVENT", "NOT_MATURE", "MISSING_NEXT3", "OBSERVED")


def path_states(opening, high, low, close, volume, valid):
    from path_features import pullback_ratio, ratio, trailing

    op, hi, lo, cl, vol = [np.where(valid, col, np.nan)
                           for col in (opening, high, low, close, volume)]
    lag = np.vstack((np.full((1, cl.shape[1]), np.nan), cl[:-1]))
    upper = ratio(hi - np.maximum(op, cl), hi - lo, 0.)
    change = ratio(cl, lag, np.nan) - 1.
    enough_volume = trailing(np.isfinite(vol), 20) == 20
    event = (enough_volume & (vol >= 1.8 * trailing(vol, 20, "mean"))
             & (cl > op) & (change >= .03 - 1e-12) & (upper <= .35))
    days = np.arange(len(vol))[:, None]
    latest = np.maximum.accumulate(np.where(event, days, -1000), axis=0)
    elapsed = days - latest
    state = np.zeros(vol.shape, dtype=np.int8)
    state[elapsed < 3] = 1
    row, col = np.where((elapsed >= 3) & (elapsed < 20))
    positions = latest[row, col, None] + np.arange(1, 4)
    state[row, col] = np.where(np.isfinite(vol[positions, col[:, None]]).all(axis=1), 3, 2)
    values = pullback_ratio(vol, event)
    return state, values, [trailing(valid, n).astype(np.int16) for n in (750, 1250)]


def feature_rows(buckets):
    for (split, scope), items in sorted(buckets.items()):
        for name in ("valid_history_count_750", "valid_history_count_1250"):
            histogram = items[name]
            denominator = sum(histogram.values())
            under = sum(n for count, n in histogram.items() if count < int(name.rsplit("_", 1)[1]))
            for count, n in sorted(histogram.items()):
                yield dict(split=split, scope=scope, feature=name, state=count, count=n,
                           denominator=denominator, ratio=n/denominator, fallback_to_one="",
                           equals_one="", under_window_count=under, under_window_ratio=under/denominator)
        name = "ANOMALY_PULLBACK_VOL_RATIO"
        denominator = sum(items[name].values())
        for i, state in enumerate(FEATURE_STATES):
            n = items[name][i]
            yield dict(split=split, scope=scope, feature=name, state=state, count=n,
                       denominator=denominator, ratio=n/denominator, fallback_to_one=n if i < 3 else 0,
                       equals_one=items["equals_one"][i], under_window_count="", under_window_ratio="")


DEFINITIONS = {
    "STATIC_MAPPING_POSTDATED": ("signed_quote_rows", "name or ST source as-of follows D; exposure to future mapping", "CANNOT_CONFIRM_DATED_NAME_ST"),
    "STATIC_ST_EXCLUDED": ("signed_quote_rows", "signed static roster excludes observation as ST/name", "CANNOT_CONFIRM_DATED_NAME_ST"),
    "STATIC_FALLBACK_2024": ("signed_quote_rows", "static name or ST source dated in 2024 per frozen fallback", "CANNOT_CONFIRM_DATED_NAME_ST"),
    "STATIC_UNKNOWN": ("signed_quote_rows", "static eligibility is unverified and falls outside confirmed static status", "CANNOT_CONFIRM_DATED_NAME_ST"),
    "SUSPENSION_ZERO_VOLUME": ("signed_quote_rows", "zero-volume observation with valid raw OHLC", "CANNOT_CONFIRM_HISTORICAL_SUSPENSION_STATUS"),
    "BETWEEN_OBSERVATIONS_GAP": ("between_first_and_last_rows", "missing quote stock-day between first/last signed observed row", "CANNOT_CONFIRM_DELIST_PAUSE_OR_SOURCE_GAP"),
    "DELIST_OR_PAUSE": ("signed_quote_rows", "dated listing/discontinuation and pause master required", "CANNOT_CONFIRM_DELIST_PAUSE_DATED_MASTER"),
    "BJ_EXCLUDED": ("signed_quote_rows", "zero BJ rows inside signed SH/SZ scope; external BJ stock-day denominator absent", "CANNOT_CONFIRM_EXTERNAL_BJ_STOCK_DAYS"),
    "NEXT_OPEN_UP_LIMIT": ("next_open_common_pool", "strict nominal raw upper-limit rejection, including non-flat openings", "CANNOT_CONFIRM_EXCHANGE_OPEN_BOOK"),
    "NEXT_OPEN_UNCERTAIN": ("next_open_common_pool", "strict raw open band/base unknown; includes possible historical ST bands", "CANNOT_CONFIRM_EXCHANGE_OPEN_BOOK"),
    "NEXT_OPEN_MISSING": ("next_open_common_pool", "strict missing, invalid or zero-volume next open", "CANNOT_CONFIRM_EXCHANGE_OPEN_BOOK"),
    "RAW_RESUMPTION_CANDIDATE": ("signed_quote_rows", "valid raw OHLCV day after missing/invalid but previously observed; source gap is possible", "CANNOT_CONFIRM_DATED_RESUMPTION"),
    "NEXT_OPEN_RESUMPTION_CANDIDATE": ("next_open_common_pool", "valid next-day raw quote after no valid raw quote on D", "CANNOT_CONFIRM_DATED_RESUMPTION"),
    "NEXT_OPEN_LOWER_EXIT_BLOCKED": ("next_open_common_pool", "strict exit blocked including lower limit and verification failures", "CANNOT_CONFIRM_EXCHANGE_OPEN_BOOK"),
    "NEXT_OPEN_LOWER_BAND": ("next_open_common_pool", "legacy confirmed raw one-price lower-band open; other possible lower opens are left in exit blocked", "CANNOT_CONFIRM_EXCHANGE_OPEN_BOOK"),
}


def pit_rows(buckets):
    for year, totals in sorted(buckets.items()):
        for reason, (denominator, definition, caveat) in DEFINITIONS.items():
            n = None if reason in ("DELIST_OR_PAUSE", "BJ_EXCLUDED") else totals[reason]
            stock_days = totals[denominator]
            yield dict(year=year, split="IS" if year <= 2021 else "REVEALED_DIAGNOSTIC",
                       year_last_date=totals["year_last_date"], source=reason, denominator_scope=denominator,
                       denominator_stock_days=stock_days, observed_proxy_count=n,
                       observed_proxy_ratio=n/stock_days if n is not None and stock_days else None,
                       strict_PIT_delta_stock_days=None, strict_PIT_delta_ratio=None,
                       evidence_status=caveat, definition=definition, signed_BJ_quote_rows=totals["bj_signed"])


def summarize(entries, adapters, out):
    loader, _, _, reader = adapters
    quotes, pool, routing = read_history(entries)
    dates = routing.trade_date.to_numpy(dtype="datetime64[D]")
    years = dates.astype("datetime64[Y]").astype(int) + 1970
    regimes = routing.market_regime.to_numpy()
    static = pd.read_csv(entries["static"], dtype={"ts_code": str}).set_index("ts_code", verify_integrity=True)
    codes = np.unique(quotes.ts_code.to_numpy())
    pool_codes = pool.ts_code.to_numpy()
    quote_codes = quotes.ts_code.to_numpy()
    code_idx = np.searchsorted(codes, quote_codes)
    pool_idx = np.searchsorted(codes, pool_codes)
    order = np.argsort(code_idx, kind="stable")
    pool_order = np.argsort(pool_idx, kind="stable")
    code_bound = np.searchsorted(code_idx[order], np.arange(len(codes)+1))
    pool_bound = np.searchsorted(pool_idx[pool_order], np.arange(len(codes)+1))
    feature = {(split, scope): {name: Counter() for name in (
        "valid_history_count_750", "valid_history_count_1250", "ANOMALY_PULLBACK_VOL_RATIO", "equals_one")}
               for split in ("IS", "REVEALED_DIAGNOSTIC") for scope in ("SIGNED_VALID_QUOTE", "SIGNED_COMMON_POOL")}
    yearly = {year: Counter(year_last_date=str(dates[years == year][-1])) for year in range(2008, 2027)}
    offsets = np.arange(len(dates))[:, None]
    for i in range(0, len(codes), 128):
        end = min(i+128, len(codes))
        q = quotes.iloc[order[code_bound[i]:code_bound[end]]]
        p = pool.iloc[pool_order[pool_bound[i]:pool_bound[end]]]
        tape = loader._aligned(q, p, dates, regimes, 0, {"read_only": True})
        qd, qs = loader._axis_keys(q, dates, tape.codes)
        valid = tape.ohlc_valid & tape.volume_positive
        state, ratio, (count750, count1250) = path_states(
            tape.open, tape.high, tape.low, tape.close, tape.volume, valid)
        for (split, scope), buckets in feature.items():
            years_selected = (years >= 2008) & ((years <= 2021) if split == "IS" else (years >= 2022))
            idx = years_selected[:, None] & (valid if scope == "SIGNED_VALID_QUOTE" else tape.common_pool)
            for name, values in (("valid_history_count_750", count750), ("valid_history_count_1250", count1250),
                                 ("ANOMALY_PULLBACK_VOL_RATIO", state), ("equals_one", state[ratio == 1.])):
                selected = values[idx] if name != "equals_one" else state[idx & (ratio == 1.)]
                buckets[name].update(dict(enumerate(np.bincount(selected))))
        raw = {}
        for col in ("raw_open", "raw_high", "raw_low", "raw_close", "qfq_relative_factor"):
            values = np.full(valid.shape, np.nan)
            values[qd, qs] = q[col].to_numpy(dtype=float)
            raw[col.removeprefix("raw_")] = values
        good_raw = valid & loader._bar_valid(*(raw[x] for x in ("open", "high", "low", "close")))
        up, unknown, exit_blocked, missing = reader.strict_open_flags(dates, tape.codes, good_raw, raw)
        mapped = static.reindex(tape.codes)
        name_date, st_date = [pd.to_datetime(mapped[col], errors="coerce").to_numpy(dtype="datetime64[D]")
                              for col in ("name_observed_on", "st_observed_on")]
        observed_later = (dates[:, None] < name_date) | (dates[:, None] < st_date)
        fallback = (name_date.astype("datetime64[Y]").astype(int)+1970 == 2024) | (st_date.astype("datetime64[Y]").astype(int)+1970 == 2024)
        known = mapped.static_evidence_known.eq(True).to_numpy()
        is_st = mapped.known_static_excluded.eq(True).to_numpy() & known
        present = tape.observed_quote
        between = ((offsets >= present.argmax(axis=0)) &
                   (offsets <= len(dates)-1-present[::-1].argmax(axis=0)))
        previously_seen = np.maximum.accumulate(good_raw, axis=0)[:-1]
        for year, totals in yearly.items():
            mask = years == year
            opens = mask[1:, None] & tape.common_pool[:-1]
            totals.update({
                "signed_quote_rows": int(present[mask].sum()),
                "signed_common_pool": int(tape.common_pool[mask].sum()),
                "between_first_and_last_rows": int(between[mask].sum()),
                "next_open_common_pool": int(opens.sum()),
                "STATIC_MAPPING_POSTDATED": int((present[mask] & observed_later[mask]).sum()),
                "STATIC_ST_EXCLUDED": int((present[mask] & is_st).sum()),
                "STATIC_FALLBACK_2024": int((present[mask] & fallback).sum()),
                "STATIC_UNKNOWN": int((present[mask] & ~known).sum()),
                "SUSPENSION_ZERO_VOLUME": int(tape.suspended[mask].sum()),
                "BETWEEN_OBSERVATIONS_GAP": int((between[mask] & ~present[mask]).sum()),
                "NEXT_OPEN_UP_LIMIT": int((opens & up[1:]).sum()),
                "NEXT_OPEN_UNCERTAIN": int((opens & unknown[1:]).sum()),
                "NEXT_OPEN_MISSING": int((opens & missing[1:]).sum()),
                "RAW_RESUMPTION_CANDIDATE": int((mask[1:, None] & good_raw[1:] & ~good_raw[:-1] &
                    previously_seen).sum()),
                "NEXT_OPEN_RESUMPTION_CANDIDATE": int((opens & good_raw[1:] & ~good_raw[:-1]).sum()),
                "NEXT_OPEN_LOWER_EXIT_BLOCKED": int((opens & exit_blocked[1:]).sum()),
                "NEXT_OPEN_LOWER_BAND": int((opens & tape.one_price_down[1:]).sum()),
                "bj_signed": int(present[mask][:, np.char.endswith(tape.codes.astype(str), ".BJ")].sum()),
            })
    totals_by_year = pd.DataFrame({y: {k:v for k,v in row.items() if k != "year_last_date"}
                                   for y, row in yearly.items()}).T
    control = pd.read_csv(entries["coverage"]).set_index("year").loc[2008:2026]
    if (not totals_by_year.signed_quote_rows.eq(control.quote_rows).all()
            or not totals_by_year.signed_common_pool.eq(control.eligible_rows).all()):
        raise ValueError("YEARLY_COVERAGE_PARITY_FAILED")
    pd.DataFrame(feature_rows(feature)).to_csv(Path(out) / "R09_FEATURE_STATE_TRANSPARENCY.csv", index=False)
    pd.DataFrame(pit_rows(yearly)).to_csv(Path(out) / "STATIC_PROXY_VS_PIT_ELIGIBILITY_DIFF.csv", index=False)
    return {"quote_stock_days": int(control.quote_rows.sum()), "common_stock_days": int(control.eligible_rows.sum()),
            "year_rows": len(yearly), "annual_coverage_parity": True, "FIT": 0}


def add_inventory_exposure(diff_csv, feature_csv, source, signed_quotes):
    """Add TDX inventory proxy counts without upgrading them to dated PIT eligibility."""
    from signed_inputs import bind_file, table

    inventory = pd.read_csv(bind_file(source["path"], source["sha256"]),
                            usecols=["market", "security_code", "classification", "year", "record_count"],
                            dtype={"security_code": str})
    signed = table(signed_quotes, ("ts_code",))
    signed_codes = set(signed.ts_code.unique())
    archive_a = inventory.loc[inventory.market.isin(["sh", "sz"])
                              & inventory.classification.eq("individual_stock")].copy()
    keys = archive_a.security_code + "." + archive_a.market.str.upper()
    absents = archive_a.loc[~keys.isin(signed_codes)].groupby("year").record_count.sum()
    bj = inventory.loc[inventory.market.eq("bj")
                       & inventory.security_code.str.match(r"^92\d{4}$", na=False)].groupby("year").record_count.sum()

    frame = pd.read_csv(diff_csv)
    frame["inventory_reference_sha256"] = ""
    frame["comparison_cutoff_basis"] = "Signed-market window"
    for mask, counts, scope, status, description in (
        (frame.source.eq("DELIST_OR_PAUSE"), absents, "signed_quote_plus_archive_only_SH_SZ_records",
         "ARCHIVE_ONLY_EXPOSURE_PIT_DELTA_CANNOT_CONFIRM",
         "Outside signed whole-window SH/SZ codes, TDX individual-stock yearly record count; delisting versus coverage cannot be inferred."),
        (frame.source.eq("BJ_EXCLUDED") & frame.year.ge(2022), bj, "signed_quote_plus_TDX_BJ_92_prefix_records",
         "BJ_ARCHIVE_PROXY_PIT_DELTA_CANNOT_CONFIRM",
         "TDX BJ 92-prefix annual record count; raw/action, dated security master and strict buyability remain unverified."),
    ):
        values = frame.loc[mask, "year"].map(counts).fillna(0).astype(int)
        combined = frame["denominator_stock_days"] + values
        frame.loc[mask, "observed_proxy_count"] = values
        frame.loc[mask, "denominator_scope"] = scope
        frame.loc[mask, "denominator_stock_days"] = combined
        frame.loc[mask, "observed_proxy_ratio"] = values / combined
        frame.loc[mask, "evidence_status"] = status
        frame.loc[mask, "definition"] = description
        frame.loc[mask, "inventory_reference_sha256"] = source["sha256"]
        frame.loc[mask, "comparison_cutoff_basis"] = "TDX 2026 inventory is an earlier snapshot; annual 2026 ratio is mixed-cutoff."
    frame.loc[frame.source.eq("BJ_EXCLUDED") & frame.year.eq(2021), "definition"] = (
        "Signed BJ count is zero; TDX 2021 annual records mix pre/post exchange opening, so no dated estimate is asserted.")
    frame.to_csv(diff_csv, index=False)

    feature = pd.read_csv(feature_csv, dtype={"state": str})
    feature["fallback_to_one_ratio_total"] = np.nan
    feature["equals_one_ratio_total"] = np.nan
    selected = feature.feature.eq("ANOMALY_PULLBACK_VOL_RATIO")
    rows = feature.loc[selected]
    sums = rows.groupby(["split", "scope"])[["fallback_to_one", "equals_one"]].transform("sum")
    feature.loc[selected, "fallback_to_one_ratio_total"] = sums.fallback_to_one / rows.denominator
    feature.loc[selected, "equals_one_ratio_total"] = sums.equals_one / rows.denominator
    feature.to_csv(feature_csv, index=False)
