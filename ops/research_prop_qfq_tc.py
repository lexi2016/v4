"""Replay the frozen ACT-129 V1.5 rule on the admitted proportional-QFQ research pool."""

import argparse
from collections import Counter
import importlib.util
import json
import multiprocessing as mp
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ops import research_prop_qfq_20y as base

PREVIOUS = base.RUNS / "PK_FULL_HISTORY_01_20261206"
TC_HOME = base.RUNS / "TC_ACT129_UNIFIED_HIST_20261206"
OLD_OUTCOMES = PREVIOUS / "output/PK_FULL_HIST_UNIFIED_OUTCOMES.parquet"
OLD_SCORES = PREVIOUS / "output/TC_FULL_HIST_FROZEN_SCORE_COMPONENT.parquet"
OLD_OUTCOMES_SHA = "39074a3d00e666578b6e4bcf59c9d33071a9cc84141169f56fdaf7df9295d382"
OLD_SCORES_SHA = "22aedc77057197ec5b52803aa8996f4dfceb3f33ed0a01f32d8100d300e08cb4"
SOURCE_PINS = "fc2b064aca5a9f5578568686540d649ac087d35c3bda2175ebafefd78ed726ed"
ADAPTER_SHA = "cda976f25e608a79e1c8e18e40dcd71327aa2e48d1fab93794bcd7f0bc16339c"
REPLAY_MODEL = "36ad8aaf096b90dd49cebbd82ea37616c0a5f0a8"
COSTS = (0, 40, 60)
HORIZONS = {3: 4, 4: 5, 5: 6}
PERIODS = ((2006, 2012), (2013, 2017), (2018, 2024), (2025, 2026))
SCORE_NAME = "TC_ACT129_V15_PROP_QFQ_DAILY_SCORES_2006_2026.parquet"
SCORE = None


def load_legacy():
    base.checked(TC_HOME / "logs/SOURCE_PINS.json", SOURCE_PINS)
    path = base.check_file(PREVIOUS / "replay_tc_full_history.py", ADAPTER_SHA)
    spec = importlib.util.spec_from_file_location("frozen_tc_history_replay", path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(PREVIOUS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(PREVIOUS))
    pins, frozen, temperature = module.load_frozen()
    if pins["PK10_TC_EXECUTION_DICTIONARY_V1_5_REGIME_LIQ.json"]["commit"] != REPLAY_MODEL:
        raise ValueError("Frozen V1.5 model commit mismatch")
    return module, frozen, temperature


def inputs(out):
    manifest = json.loads((out / "PK20Y_PROP_QFQ_POOL_MANIFEST.json").read_bytes())
    if (manifest["POOL_AND_PRICE_BASIS"], manifest["source_generation"], manifest["start"], manifest["end"]) != (
            base.BASIS, base.GENERATION, base.START, base.ASOF):
        raise ValueError("Pool authority mismatch")
    names = (base.BASE_NAME, base.POOL_NAME, "PK20Y_PROP_QFQ_BREADTH.csv", "CHECKPOINT_PRE2006_WARMUP.parquet")
    files = []
    for name in names:
        item = manifest["files"][name]
        p = out / name
        files.append(base.check_file(p, item["sha256"], item["bytes"]))
    quotes_path, pool_path, breadth_path, warm_path = files
    pool = pq.ParquetFile(pool_path).read(use_threads=False).to_pandas()
    pools = [(d, sorted(batch["ts_code"].tolist())) for d, batch in pool.groupby("trade_date", sort=True)]
    if len(pools) != manifest["counts"]["sessions"] or len(pool) != manifest["counts"]["pool_rows"]:
        raise ValueError("Pool physical row/date reconciliation")
    del pool
    market = pd.read_csv(breadth_path)
    if (market.trade_date.duplicated().any() or market.trade_date.max() != base.ASOF
            or market.trade_date.lt(20050701).any()):
        raise ValueError("Market chronology bound changed")
    axis = pd.DatetimeIndex(pd.to_datetime(market["trade_date"], format="%Y%m%d")).date
    date_idx = {day: k for k, day in enumerate(axis)}
    start = next(k for k, d in enumerate(axis) if d.year >= 2006)
    if list(axis[start:]) != [d for d, _ in pools]:
        raise ValueError("Frozen market axis and physical pool dates differ")
    store = pq.ParquetFile(quotes_path)
    codes = sorted(set(store.read(columns=["ts_code"], use_threads=False)["ts_code"].unique().to_pylist()))
    code_idx = {key: i for i, key in enumerate(codes)}
    cube = np.full((len(codes), len(axis), 6), np.nan, dtype=np.float64)
    exists = np.zeros(cube.shape[:2], dtype=bool)
    one_price = np.zeros(cube.shape[:2], dtype=bool)
    fields = ["trade_date", "ts_code", *base.QUOTE_NAMES, *base.RAW_NAMES, "volume", "amount"]

    def ingest(table):
        df = table.to_pandas()
        df = df.loc[df.trade_date.isin(date_idx)]
        df = df.loc[df.ts_code.isin(code_idx)]
        i = df["ts_code"].map(code_idx).to_numpy(dtype=np.int64)
        j = df["trade_date"].map(date_idx).to_numpy(dtype=np.int64)
        if exists[i, j].any() or len(np.unique(i * len(axis) + j)) != len(i):
            raise ValueError("Duplicated research quote key")
        exists[i, j] = True
        cube[i, j] = df[[*base.QUOTE_NAMES, "volume", "amount"]].to_numpy()
        raw = df[list(base.RAW_NAMES)].to_numpy()
        one_price[i, j] = (raw == raw[:, :1]).all(axis=1)

    for part in store.iter_batches(columns=fields, use_threads=False):
        ingest(pa.Table.from_batches([part]))
    for part in pq.ParquetFile(warm_path).iter_batches(columns=fields, use_threads=False):
        ingest(pa.Table.from_batches([part]))
    if exists[:, start:].sum() != manifest["counts"]["base_rows"]:
        raise ValueError("Bounded tape failed all base quote reconciliation")
    return pools, cube, exists, one_price, code_idx, axis, market


def market_map(market, axis, state_fn):
    valid = market["valid_b60"].to_numpy()
    total = market["source_observed"].to_numpy()
    above = market["above_ma60"].to_numpy()
    div = np.divide(above, valid, out=np.full(len(axis), np.nan), where=valid > 0)
    cov = np.divide(valid, total, out=np.zeros(len(axis)), where=total > 0)
    state = state_fn(div)
    return {d: {"D": k, "state": int(state[k]), "coverage": float(cov[k]),
                "breadth": float(div[k]) if np.isfinite(div[k]) else None,
                "breadth_valid": int(valid[k]), "universe_quote_rows": int(total[k])}
            for k, d in enumerate(axis)}


def execute_seats(selected, axis, tape, date_index, cutoff=None):
    cube, one_price, codes = tape
    selected = selected.sort_values(["trade_date", "selected_rank"]).reset_index(drop=True).copy()
    start = selected["trade_date"].map(date_index).to_numpy(dtype=np.int64)
    positions = selected["ts_code"].map(codes).to_numpy(dtype=np.int64)
    last = len(axis) - 1 if cutoff is None else date_index[cutoff]
    entry = start + 1
    entry_mature = entry <= last
    entry_capped = np.minimum(entry, last)
    e = cube[positions, entry_capped]
    entry_ok = np.isfinite(e[:, 0]) & (e[:, 0] > 0) & (e[:, 4] > 0)
    entry_ohlc = (np.isfinite(e[:, :4]) & (e[:, :4] > 0)).all(axis=1)
    one = one_price[positions, entry_capped]
    selected["entry_scheduled_trade_date"] = np.where(entry_mature, axis[entry_capped], None)
    selected["execution_status"] = np.where(entry_mature, "UNKNOWN_EXEC", "NOT_MATURED")
    for period, shift in HORIZONS.items():
        ex = start + shift
        matured = ex <= last
        capped = np.minimum(ex, last)
        x = cube[positions, capped]
        exit_ok = np.isfinite(x[:, 0]) & (x[:, 0] > 0) & (x[:, 4] > 0)
        eligible = matured & entry_ok & entry_ohlc & ~one & exit_ok
        selected[f"h{period}_exit_scheduled_trade_date"] = np.where(matured, axis[capped], None)
        selected[f"h{period}_proxy_status"] = np.select(
            [~matured, ~entry_ok, ~entry_ohlc, one, ~exit_ok],
            ["NOT_MATURED", "MISSING_POSITIVE_VOLUME_ENTRY_QUOTE", "MISSING_ENTRY_OHLC",
             "ONE_PRICE_ENTRY_BAR_EXCLUDED_FROM_PROXY", "MISSING_POSITIVE_VOLUME_EXIT_QUOTE"],
            default="QUOTE_PROXY_ONLY",
        )
        gross = np.divide(x[:, 0], e[:, 0], out=np.full(len(selected), np.nan), where=eligible) - 1
        for cost in COSTS:
            selected[f"h{period}_quote_proxy_net_{cost}bp"] = gross - cost / 10000
    return selected


def picks(rows, market):
    picks = [{"trade_date": d, "ts_code": c, "selected_rank": rank, "selected_tier": tier,
              "selected_score": s, "market_state": market["market_state"], "market_stage": market["market_stage"]}
             for d, c, _, _, _, _, _, _, _, rank, tier, s in rows if rank is not None]
    return sorted(picks, key=lambda row: row["selected_rank"])


def receipt_daily(day, market):
    tiers = market["selected_tiers"]
    return {k: value for k, value in market.items() if k not in ("selected_tiers", "split_role")} | {
        "market_regime": f"R{market['market_state']}" if market["market_state"] in range(1, 6) else "UNKNOWN",
        "tiers": json.dumps(tiers, sort_keys=True),
        "risk_notes": "" if market["selected_rows"] == 5 else "FROZEN_SELECTOR_RETURNED_FEWER_THAN_FIVE"}


def smoke(pools, axis, tape, out):
    requested = pd.to_datetime(["2006-01-04", "2008-09-16", "2010-06-01", "2012-05-08", "2014-12-15",
                                "2017-10-16", "2023-05-18", "2024-07-12", "2025-02-05", "2026-12-04"]).date
    dates = pd.DatetimeIndex([d for d, _ in pools]).date
    sample = [pools[int(np.searchsorted(dates, date))] for date in requested]
    labels, seats = [], []
    for task in sample:
        scored, meta = SCORE(task)
        labels.append(receipt_daily(task[0], meta))
        seats.extend(picks(scored, meta))
    frame = execute_seats(pd.DataFrame(seats), axis, tape, {d: k for k, d in enumerate(axis)})
    uses = []
    for n in HORIZONS:
        values = frame[f"h{n}_proxy_status"]
        matured = values.ne("NOT_MATURED")
        uses.append({"horizon": n, "proxy_eligible": int(values.eq("QUOTE_PROXY_ONLY").sum()),
                     "matured_seats": int(matured.sum())})
    useful = sum(x["proxy_eligible"] for x in uses)
    denom = sum(x["matured_seats"] for x in uses)
    covered = sum(x["selected_rows"] > 0 for x in labels)
    status = "PASS" if denom and useful / denom >= .8 and covered >= 8 else "HOLD"
    base.write_json(out / "TC20Y_10_DAY_SMOKE_RECEIPT.json", {
        **base.FLAGS, "status": status, "session_attempts": len(sample), "scored_sessions": covered,
        "requested_dates": [x.isoformat() for x in requested], "dates": labels,
        "proxy_denominators": uses, "usable_matured_share": (useful / denom if denom else None),
        "actual_fills_verified": 0, "score_commit": REPLAY_MODEL,
    })
    frame.to_csv(out / "TC20Y_10_DAY_SMOKE_SEATS.csv", index=False)
    print("10-DAY SMOKE", status, covered, useful, denom, flush=True)
    if status != "PASS":
        raise ValueError("10-day smoke did not meet 80% proxy-covered matured denominator")


def score_history(pools, axis, tape, workers, out, schema):
    all_seats, daily = [], []
    checkpoint = out / "TC_SCORE_CHECKPOINT"
    checkpoint.mkdir(exist_ok=True)
    manifest_sha = base.digest(out / "PK20Y_PROP_QFQ_POOL_MANIFEST.json")
    for year in range(2006, 2027):
        batch = [entry for entry in pools if entry[0].year == year]
        datapath = checkpoint / f"score_{year}.parquet"
        sidecar = checkpoint / f"score_{year}.json"
        if datapath.is_file() and sidecar.is_file():
            evidence = json.loads(sidecar.read_bytes())
            base.check_file(datapath, evidence["sha256"])
            if (evidence["model_id"] != REPLAY_MODEL or evidence["source_pool_manifest_sha256"] != manifest_sha
                    or [x["trade_date"] for x in evidence["daily"]] != [d.isoformat() for d, _ in batch]):
                raise ValueError(f"Frozen checkpoint dates changed: {year}")
            daily.extend(evidence["daily"])
            all_seats.extend(evidence["top_seats"])
            print("Reused year", year, flush=True)
            continue
        if datapath.exists() or sidecar.exists():
            raise RuntimeError(f"Incomplete score checkpoint needs inspection: {year}")
        days, year_seats = [], []
        partial = datapath.with_suffix(".tmp")
        with pq.ParquetWriter(partial, schema, compression="zstd") as artifact, \
                mp.get_context("fork").Pool(workers) as children:
            for (day, exact_pool), (records, market) in zip(batch, children.imap(SCORE, batch, chunksize=3), strict=True):
                if len(records) != len(exact_pool):
                    raise ValueError("Unexpected frozen batch row denominator")
                output = pa.Table.from_arrays([pa.array(items, type=field.type)
                                               for items, field in zip(zip(*records, strict=True), schema, strict=True)],
                                              schema=schema)
                artifact.write_table(output)
                days.append(receipt_daily(day, market))
                year_seats.extend(picks(records, market))
        partial.rename(datapath)
        base.write_json(sidecar, {"sha256": base.digest(datapath), "model_id": REPLAY_MODEL,
                                  "source_pool_manifest_sha256": manifest_sha,
                                  "daily": days, "top_seats": [dict(x, trade_date=x["trade_date"].isoformat())
                                                             for x in year_seats]})
        daily.extend(days)
        all_seats.extend(year_seats)
        print("Fresh year", year, "sessions", len(days), "seats", len(year_seats), flush=True)

    final = out / SCORE_NAME
    partial = final.with_suffix(".tmp")
    with pq.ParquetWriter(partial, schema, compression="zstd") as composed:
        for year in range(2006, 2027):
            prev = pq.ParquetFile(checkpoint / f"score_{year}.parquet")
            for batch in prev.iter_batches(use_threads=False):
                composed.write_batch(batch)
    partial.rename(final)
    seats = pd.DataFrame(all_seats)
    seats["trade_date"] = pd.to_datetime(seats["trade_date"], format="mixed").dt.date
    settled = execute_seats(seats, axis, tape, {d: k for k, d in enumerate(axis)})
    return final, daily, settled


def group_metrics(daily, selected, horizon, bps):
    field = f"h{horizon}_quote_proxy_net_{bps}bp"
    pst = selected[f"h{horizon}_proxy_status"]
    valid = selected[field].notna()
    by_day = selected.loc[valid].groupby("trade_date")[field].mean().sort_index()
    path = (1 + by_day).cumprod()
    marks = pd.concat([pd.Series([1.0]), path], ignore_index=True)
    changes = marks.div(marks.cummax()).sub(1)
    return {"horizon": horizon, "round_trip_bps": bps, "sessions": len(daily),
            "dates_with_seats": int(daily["selected_rows"].gt(0).sum()),
            "dates_with_five": int(daily["selected_rows"].eq(5).sum()), "selected_seats": len(selected),
            "proxy_dates": len(by_day), "proxy_usable_seats": int(valid.sum()),
            "unknown_execution_seats": len(selected) - int(pst.eq("NOT_MATURED").sum()),
            "not_matured_seats": int(pst.eq("NOT_MATURED").sum()),
            "matured_proxy_unavailable_seats": int((pst.ne("NOT_MATURED") & ~valid).sum()),
            "proxy_positive_win_rate": float(selected.loc[valid, field].gt(0).mean()) if valid.any() else None,
            "proxy_mean_net_return": float(selected.loc[valid, field].mean()) if valid.any() else None,
            "proxy_daily_cohort_curve_max_drawdown": float(changes.min()) if len(by_day) else None}


def summary(days, seats):
    days = pd.DataFrame(days)
    days["trade_date"] = pd.to_datetime(days["trade_date"]).dt.date
    dates = pd.DatetimeIndex(days["trade_date"])
    rows = []
    for kind, groups in (
            ("PERIOD", ((f"{lo}-{hi}", dates.year.isin(range(lo, hi + 1)), "ALL") for lo, hi in PERIODS)),
            ("ANNUAL_BY_REGIME", ((str(y), (dates.year == y) & days["market_regime"].eq(label), label)
                                  for y in range(2006, 2027) for label in ("R1", "R2", "R3", "R4", "R5", "UNKNOWN")))):
        for label, cut, regime in groups:
            d = days.loc[cut]
            s = seats.loc[seats["trade_date"].isin(d["trade_date"])]
            for h in HORIZONS:
                for c in COSTS:
                    rows.append({"scope": kind, "window": label, "regime": regime, **group_metrics(d, s, h, c)})
    return rows


def compare_old(seats, axis, tape):
    base.check_file(OLD_SCORES, OLD_SCORES_SHA)
    base.check_file(OLD_OUTCOMES, OLD_OUTCOMES_SHA)
    scores = pq.ParquetFile(OLD_SCORES).read(columns=["trade_date", "ts_code", "selected_rank"]).to_pandas()
    old_picks = scores.loc[scores.selected_rank.notna()]
    old_fields = [f"h{h}_scheduled_open_quote_proxy_net_return_{c}bp" for h in HORIZONS for c in COSTS]
    old = pq.ParquetFile(OLD_OUTCOMES).read(columns=["trade_date", "ts_code", *old_fields]).to_pandas()
    old = old_picks.merge(old, how="left", on=["trade_date", "ts_code"], validate="one_to_one")
    cutoff = pd.Timestamp("2024-12-31").date()
    date_index = {d: k for k, d in enumerate(axis)}
    new = seats.loc[(pd.DatetimeIndex(seats["trade_date"]).year >= 2015) & seats["trade_date"].le(cutoff),
                    ["trade_date", "ts_code", "selected_rank"]]
    new = execute_seats(new, axis, tape, date_index, cutoff=cutoff)
    records = {"window": "2015-2024", "basis": "same signal dates; each side own Top5; cutoff 2024-12-31",
               "old_total_seats": len(old), "new_total_seats": len(new)}
    for h in HORIZONS:
        for c in COSTS:
            new_cost = f"h{h}_quote_proxy_net_{c}bp"
            old_cost = f"h{h}_scheduled_open_quote_proxy_net_return_{c}bp"
            n = new.loc[new[new_cost].notna(), ["trade_date", new_cost]]
            o = old.loc[old[old_cost].notna(), ["trade_date", old_cost]]
            both = set(n["trade_date"]) & set(o["trade_date"])
            n = n.loc[n["trade_date"].isin(both), new_cost]
            o = o.loc[o["trade_date"].isin(both), old_cost]
            key = f"h{h}_{c}bp"
            records.update({f"{key}_matched_dates": len(both), f"{key}_old_proxy_seats": len(o),
                            f"{key}_new_proxy_seats": len(n), f"{key}_old_proxy_mean": o.mean(),
                            f"{key}_new_proxy_mean": n.mean(), f"{key}_new_minus_old_mean": n.mean() - o.mean(),
                            f"{key}_old_win": o.gt(0).mean(), f"{key}_new_win": n.gt(0).mean()})
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        raise ValueError("Worker count falls outside measured workbench boundary")
    out = base.OUT
    pools, cube, exists, one, codes, axis, market = inputs(out)
    adapter, frozen, state = load_legacy()
    markets = market_map(market, axis, state)
    adapter.WORK = frozen.select_at_close, cube, exists, codes, markets
    global SCORE
    SCORE = adapter.score
    # Forked workers receive the already loaded immutable objects. This wrapper
    # is importable and picklable even though the legacy module is path-loaded.
    sys.modules[adapter.__name__] = adapter
    tape = cube, one, codes
    smoke(pools, axis, tape, out)
    schema = pq.ParquetFile(base.check_file(OLD_SCORES, OLD_SCORES_SHA)).schema_arrow.with_metadata(
        base.METADATA | {b"model_commit": REPLAY_MODEL.encode(), b"split_role": b"fixed-rule historical replay, FIT 0"})
    scores, daily, seats = score_history(pools, axis, tape, args.workers, out, schema)
    paths = {name: out / name for name in (
        "TC20Y_PROP_QFQ_DAILY_ROUTING.csv", "TC20Y_PROP_QFQ_DAILY_TOP5_AND_QUOTE_OUTCOMES.parquet",
        "TC20Y_PROP_QFQ_2006_2026_SUMMARY.csv", "TC20Y_PROP_VS_AFFINE_QFQ_2015_2024.csv")}
    daily_file, seat_file, report, comparison = paths.values()
    base.write_csv(daily_file, daily)
    pq.write_table(pa.Table.from_pandas(seats, preserve_index=False).replace_schema_metadata(base.METADATA | {
        b"execution": b"opening quote proxy only; exclude all one-price raw entry bars; no actual fills",
        b"horizon": b"buy at D+1 open; sell D+4/5/6 open after 3/4/5 scheduled sessions",
        b"cost": b"both-side round-trip fixed bps deducted from gross return",
        b"maturity": b"only through 2026-12-04, no later data consumed",
    }), seat_file, compression="zstd")
    base.write_csv(report, summary(daily, seats))
    base.write_csv(comparison, [compare_old(seats, axis, tape)])
    if len(daily) != len(pools) or pq.ParquetFile(scores).metadata.num_rows != sum(len(p) for _, p in pools):
        raise ValueError("Final score/date physical reconciliation")
    base.write_json(out / "TC20Y_PROP_QFQ_REPLAY_RECEIPT.json", {
        **base.FLAGS, "score_commit": REPLAY_MODEL, "status": "CANDIDATE_FOR_INDEPENDENT_REVIEW",
        "sessions": len(daily), "dates_with_five": sum(x["selected_rows"] == 5 for x in daily),
        "dates_with_available_scores": sum(x["finite_T12_scores"] > 0 for x in daily),
        "total_selected_seats": len(seats), "actual_execution_verified": 0,
        "score_outcome_note": "R6 opening quote proxy only; no actual fills; missing and immature excluded from proxy rates, recorded as missing",
        "max_drawdown_note": "Compounding of equal-weight daily signal cohort proxy returns with overlapping holds; not a funded portfolio equity curve",
        "pool_manifest_sha256": base.digest(out / "PK20Y_PROP_QFQ_POOL_MANIFEST.json"),
        "source_pins_sha256": SOURCE_PINS, "historic_adapter_sha256": ADAPTER_SHA, "affine_baseline_score_sha256": OLD_SCORES_SHA,
        "affine_baseline_outcomes_sha256": OLD_OUTCOMES_SHA,
        "proxy_status_by_horizon": {f"H{h}": dict(Counter(seats[f"h{h}_proxy_status"])) for h in HORIZONS},
        "files": {p.name: base.file_record(p) for p in (scores, *paths.values(),
                   out / "TC20Y_10_DAY_SMOKE_RECEIPT.json", out / "TC20Y_10_DAY_SMOKE_SEATS.csv")},
    })


if __name__ == "__main__":
    main()
