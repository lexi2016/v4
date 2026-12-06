"""ACT-132 disconnected zero-fit two-stage research runner."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from fractions import Fraction
import os
from pathlib import Path
import sys
import uuid
from math import lcm

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from tc132_inputs import (
    BASE, CUTOFF, DISPATCH, END, ENGINE_BASELINE, INDUSTRY, KEY, OUTPUT, PINS, POOL,
    STAGE0, V15, V15_MODEL, WORK, check_control, digest, file_stat, industry_map,
    load_arrays, projected, save_json,
)

MODEL = "TC_V2_0_FROZEN"
FLAGS = {"FIT": 0, "sweep_count": 0, "RESEARCH_ONLY": True, "production_allowed": False,
         "buy_gate_updated": False, "orders_sent": False, "pit_certified": False,
         "industry_pit": "SNAPSHOT_ONLY"}
DATES_TO_CHECK = ("2024-07-12", "2026-12-04")
DICT = WORK / "TC_V2_0_FROZEN_DICTIONARY_20261207.json"
CANARY = WORK / "STAGE1_CANARY_RECEIPT.json"
FREEZE = WORK / "STAGE1_FREEZE_RECEIPT.json"
FREEZE_SEAL = WORK / "STAGE1_FREEZE_RECEIPT.sha256"
SCORE_FILE = OUTPUT / "TC_V2_0_PROP_QFQ_DAILY_SCORES_2006_2026.parquet"
HORIZONS = (3, 4, 5, 10, 20)
COSTS = (0, 40, 60)
CODE_FILES = ("tc132_runner.py", "tc132_inputs.py", "tc132_metrics.py", "run_isolated.sh")
SCHEMA = pa.schema([("trade_date", pa.date32()), ("ts_code", pa.string()), ("raw_score", pa.float64()),
                    ("rank_in_pool", pa.int32()), ("top5_flag", pa.int8()), ("model_tag", pa.string())])
RULE = {
    **FLAGS,
    "model_tag": MODEL,
    "formula": {
        "history": "Strict consecutive exchange sessions. D inclusive for 5/20-day windows. 21 positive closes for ret20/max20/amp20/FIP20.",
        "amt20": "Arithmetic mean of original amount on D-19..D.",
        "amp20": "Mean of (H-L)/previous close for D-19..D, matching TC rules_r02.day_features.",
        "ret20": "close[D]/close[D-20]-1.",
        "max20": "Max of 20 signed simple close-to-close returns. Strict boundary uses exact ratios of decimal-string QFQ prices, as in frozen TC rules_rev1.rev1_features.",
        "clv": "Signed (2*C-H-L)/(H-L) for CLV_D and CLV20_mean. H=L gives 0.",
        "fip20": "sign(ret20) * (count(up)-count(down))/20. Flat days remain in the denominator.",
        "vol_ratio": "Mean original volume D-4..D divided by mean original volume D-19..D.",
        "percentile": "(Average ascending 1-based rank - 0.5)/finite count in exact common pool for each factor. No rank for missing observations.",
    },
    "gates": {"amt_q_min": .25, "amp_min": .030, "amp_q_min": .40, "amp_max": .080,
              "max20_strict_max": .095, "ret20_strict_min": 0, "ret20_q_max": .85,
              "close_must_exceed_ma20": True, "clv_d_min": .40},
    "weights": {"fip20_q": .40, "negative_vol_ratio_q": .30, "clv20_q": .30},
    "selection": {"order": "raw_score DESC, ts_code ASC", "rank_in_pool": "1-based across all triggered rows",
                  "max_per_l1": 1, "max_seats": 5, "missing_l1": "UNKNOWN_IND", "fallback": False},
    "comparison": {"model_v15_commit": V15_MODEL, "tape_owner_commit": ENGINE_BASELINE,
                   "round_trip_bps": COSTS, "horizons": HORIZONS,
                   "execution": "R6 quote proxy: D+1 positive-volume open, all OHLC positive; all-equal raw OHLC entry excluded. D+H+1 positive-volume open exit. Maturity uses index and full sample cut. Costs subtracted from arithmetic gross. Actual fills unknown.",
                   "ew": "Equal weight of eligible open quotes in the same common pool on each signal date, paired excess only over dates with both observations.",
                   "significance": "One-sided lower confidence bounds via 4,999 40-session circular blocks, seed 132; family-wise 5% with 5 horizons x 2 primary windows, using paired daily mean differences.",
                   "curves": "Five equally funded seats per cohort; H interleaved sleeves by signal date index modulo H; exits credited before reinvesting at the same open. Cash for absent or known one-price-excluded seats and non-routing. Unknown whole-cohort sleeves carry no fabricated mark; observed-path metrics omit unknown cohorts and identify that censoring. NAV uses settled sleeve capital."},
}


def utc():
    return datetime.now(timezone.utc).isoformat()


def sources():
    return {filename: digest(WORK / filename) for filename in CODE_FILES}


def network_guard():
    """Record and reject attempted socket calls independently of Seatbelt."""
    attempts = Counter()
    if os.environ.get("ACT132_ISOLATION_PHASE") not in ("canary", "stage1", "stage2"):
        raise RuntimeError("Use the paired Seatbelt isolation launcher")

    def audit(event, args):
        if event.startswith("socket."):
            attempts[event] += 1
            raise PermissionError(f"Network operation forbidden: {event}")

    sys.addaudithook(audit)
    return attempts


def below_return_ceiling(closes, ret1, ceiling):
    """Use prior TC's exact decimal ratio for values near the strict fence."""
    allowed = (ret1 < ceiling).all(axis=1)
    exact = Fraction(str(ceiling))
    near = np.isclose(ret1, ceiling, rtol=0, atol=1e-14)
    # Other clearly above-fence returns stay failed even if a near-fence bar
    # in the same row passes when resolved using its original QFQ decimals.
    for i in np.flatnonzero(near.any(axis=1)):
        if (ret1[i, ~near[i]] < ceiling).all():
            allowed[i] = all(
                Fraction(str(closes[i, j+1])) / Fraction(str(closes[i, j])) - 1 < exact
                for j in np.flatnonzero(near[i])
            )
    return allowed


def score_day(window, g, weights):
    """Evaluate strictly historical features for one exact same-day pool."""
    with np.errstate(divide="ignore", invalid="ignore"):
        close = window[:, :, 3]
        high, low = window[:, 1:, 1], window[:, 1:, 2]
        spread = high - low
        clv = np.divide(2 * close[:, 1:] - high - low, spread,
                        out=np.zeros_like(spread), where=spread != 0)
        ret1 = close[:, 1:] / close[:, :-1] - 1
        ret20 = close[:, -1] / close[:, 0] - 1
        amp20 = (spread / close[:, :-1]).mean(axis=1)
        max20 = ret1.max(axis=1)
        amt20 = window[:, 1:, 5].mean(axis=1)
        ma20 = close[:, 1:].mean(axis=1)
        vratio = window[:, -5:, 4].mean(axis=1) / window[:, 1:, 4].mean(axis=1)
        fip = np.sign(ret20) * np.sign(ret1).mean(axis=1)
        clv_mean = clv.mean(axis=1)
    obs = pd.DataFrame({"amt20": amt20, "amp20": amp20, "ret20": ret20,
                        "fip20_q": fip, "negative_vol_ratio_q": -vratio, "clv20_q": clv_mean})
    obs = obs.where(np.isfinite(obs))
    q = obs.rank(method="average").sub(.5).div(obs.count().replace(0, np.nan))
    valid = np.isfinite(obs).all(axis=1).to_numpy() & np.isfinite(max20) & np.isfinite(clv[:, -1])
    max_pass = below_return_ceiling(close, ret1, g["max20_strict_max"])
    hit = (valid & q.amt20.ge(g["amt_q_min"]).to_numpy()
           & (amp20 >= g["amp_min"]) & q.amp20.ge(g["amp_q_min"]).to_numpy() & (amp20 <= g["amp_max"])
           & max_pass & (close[:, -1] > ma20)
           & (ret20 > g["ret20_strict_min"]) & q.ret20.le(g["ret20_q_max"]).to_numpy()
           & (clv[:, -1] >= g["clv_d_min"]))
    # Frozen scores are rational weighted mid-ranks. The common integer
    # numerator gives mathematical ties the same score across Arrow batches.
    ranks = obs[list(weights)].rank(method="average")
    counts = ranks.count()
    raw = np.full(len(obs), np.nan)
    if hit.any():
        denominator = lcm(*(int(2 * n) for n in counts))
        units = np.array([int(round(weights[key] * 10)) * (denominator // (2 * int(counts[key])))
                          for key in ranks])
        numerators = (2 * ranks.loc[hit].to_numpy() - 1).astype(np.int64)
        raw[hit] = (numerators @ units) / (10 * denominator)
    return raw, valid, (amp20, q.amp20.to_numpy(), max20, max_pass, ret20, q.ret20.to_numpy(), clv[:, -1])


def first_industry_seats(order, ids, industries, max_seats):
    picked, seen = [], set()
    for i in order:
        industry = industries[ids[i]]
        if industry not in seen:
            seen.add(industry)
            picked.append(i)
        if len(picked) == max_seats:
            break
    return np.asarray(picked, dtype=np.int64)


def quote_status(cube, one_price, day, symbols, h):
    entry, exit = day + 1, day + h + 1
    if exit >= cube.shape[0]:
        return np.full(len(symbols), 0, dtype=np.int8), None, None
    e, x = cube[entry, symbols], cube[exit, symbols]
    entry_ok = (e[:, 0] > 0) & (e[:, 4] > 0)
    entry_ohlc = (np.isfinite(e[:, :4]) & (e[:, :4] > 0)).all(axis=1)
    exit_ok = (x[:, 0] > 0) & (x[:, 4] > 0)
    status = np.select([~entry_ok, ~entry_ohlc, one_price[entry, symbols], ~exit_ok],
                       [1, 2, 3, 4], default=5)
    return status, e[:, 0], x[:, 0]


def make_rows(session, names, raw, rank, chosen):
    flags = np.zeros(len(names), dtype=np.int8)
    flags[chosen] = 1
    trade_date = pa.array(np.full(len(names), session.to_datetime64().astype("datetime64[D]")), type=pa.date32())
    return pa.Table.from_arrays([
        trade_date, pa.array(names), pa.array(raw, from_pandas=True),
        pa.array(rank, mask=rank == 0, type=pa.int32()), pa.array(flags),
        pa.array([MODEL] * len(names)),
    ], schema=SCHEMA)


def run(phase, rule, arrays, baseline_daily=None, comparator=None):
    axis, sessions, codes, cube, one_price, ordinals, symbols = arrays
    names = codes.to_numpy()
    mapping = industry_map()
    industries = [mapping.get(symbol, "UNKNOWN_IND") for symbol in names]
    ends = np.r_[0, np.flatnonzero(np.diff(ordinals)) + 1, len(ordinals)]
    counted, block, named = [], [], {}
    v2_daily = []
    coverage = Counter()
    score_tmp = SCORE_FILE.with_suffix(".parquet.partial")
    parquet = None
    if phase == "stage2":
        parquet = pq.ParquetWriter(score_tmp, SCHEMA, compression="zstd")
    year_written = None
    try:
        for i, session in enumerate(sessions):
            if phase == "canary" and i >= 10:
                break
            start, stop = ends[i:i+2]
            day = ordinals[start]
            ids = symbols[start:stop]
            if day < 20 or len(np.unique(ids)) != len(ids):
                raise RuntimeError("Insufficient warm-up axis or duplicate pool rows")
            raw, valid, data = score_day(cube[day-20:day+1, ids].transpose(1, 0, 2),
                                         rule["gates"], rule["weights"])
            triggered = np.flatnonzero(np.isfinite(raw))
            order = triggered[np.lexsort((names[ids[triggered]], -raw[triggered]))]
            rank = np.zeros(len(ids), dtype=np.int32)
            rank[order] = np.arange(1, len(order) + 1)
            selection = rule["selection"]
            picked = first_industry_seats(order, ids, industries, selection["max_seats"])
            amp, qamp, maxret, max_pass, ret, qret, clv = data
            g = rule["gates"]
            if (not (amp[order] >= g["amp_min"]).all() or not (qamp[order] >= g["amp_q_min"]).all()
                    or not (amp[order] <= g["amp_max"]).all() or not max_pass[order].all()
                    or not (qret[order] <= g["ret20_q_max"]).all() or not (ret[order] > 0).all()
                    or not (clv[order] >= g["clv_d_min"]).all()
                    or len(set(industries[x] for x in ids[picked])) != len(picked)):
                raise RuntimeError(f"Frozen structure violation on {session.date()}")
            counted.append((len(ids), len(triggered), len(picked), int(valid.sum())))
            coverage.update(industries[x] for x in ids[picked])
            if phase == "canary":
                for h in HORIZONS[:3]:
                    status, _, _ = quote_status(cube, one_price, day, ids[picked], h)
                    coverage[f"H{h}_matured"] += int((status != 0).sum())
                    coverage[f"H{h}_usable"] += int((status == 5).sum())
                v2_daily.append({"date": str(session.date()), "selected": len(picked), "valid_features": int(valid.sum()),
                                 "pool": len(ids), "triggered": len(order)})
            if phase == "stage2":
                if year_written != session.year and block:
                    parquet.write_table(pa.concat_tables(block))
                    block.clear()
                    print(f"STAGE2 score checkpoint year={year_written} last_written_session={i}", flush=True)
                year_written = session.year
                block.append(make_rows(session, names[ids], raw, rank, picked))
                comparator(i, day, ids, picked, baseline_daily[i])
                if str(session.date()) in DATES_TO_CHECK:
                    named[str(session.date())] = {
                        "selected": [{"ts_code": names[ids[j]], "industry": industries[ids[j]], "amp20": amp[j],
                                      "q_amp20": qamp[j], "max20": maxret[j], "clv_d": clv[j],
                                      "raw_score": raw[j], "rank_in_pool": int(rank[j])} for j in picked],
                        "trigger_count": len(order), "pool_count": len(ids),
                    }
            if i and i % 750 == 0:
                print(f"{phase} sessions={i + 1} date={session.date()}", flush=True)
        if parquet and block:
            parquet.write_table(pa.concat_tables(block))
    finally:
        if parquet:
            parquet.close()
    if phase == "stage2":
        spot = pq.ParquetFile(score_tmp)
        if spot.schema_arrow != SCHEMA or spot.metadata.num_rows != len(ordinals):
            raise RuntimeError("V2 score schema or count differs from exact alignment contract")
        checked = 0
        artifact_seats = 0
        for batch in spot.iter_batches(use_threads=False):
            frame = batch.to_pandas(date_as_object=False)
            nxt = checked + len(frame)
            if (not np.array_equal(axis.get_indexer(frame.trade_date), ordinals[checked:nxt])
                    or not np.array_equal(codes.get_indexer(frame.ts_code), symbols[checked:nxt])
                    or not frame.model_tag.eq(MODEL).all()
                    or not frame.raw_score.notna().eq(frame.rank_in_pool.notna()).all()
                    or not frame.top5_flag.isin([0, 1]).all()
                    or (frame.top5_flag.eq(1) & frame.rank_in_pool.isna()).any()):
                raise RuntimeError(f"Six-column score readback mismatch at offset {checked}")
            artifact_seats += int(frame.top5_flag.sum())
            checked = nxt
        if checked != len(ordinals) or artifact_seats != sum(row[2] for row in counted):
            raise RuntimeError("Six-column score readback did not reconcile")
        score_tmp.replace(SCORE_FILE)
    info = np.asarray(counted)
    return {
        "sessions": len(counted), "pool_rows": int(info[:, 0].sum()), "triggered_rows": int(info[:, 1].sum()),
        "selected_seats": int(info[:, 2].sum()), "dates_with_any_seat": int((info[:, 2] > 0).sum()),
        "median_daily_trigger_share": float(np.median(info[:, 1] / info[:, 0])),
        "full_feature_denominator": int(info[:, 3].sum()),
        "full_feature_rate": float(info[:, 3].sum() / info[:, 0].sum()),
        "structure_violations": 0, "coverage_counts": dict(coverage), "sample_dates": named, "canary_dates": v2_daily,
    }


def phase_info(phase, started, attempts, proof):
    return {**FLAGS, "phase": phase, "pid": os.getpid(), "started_utc": started,
            "finished_utc": utc(), "engine_sha256": sources(), "dispatch_sha256": digest(DISPATCH),
            "network_attempts": dict(attempts), "access_8873": 0, "access_18874": 0,
            "network_policy": "macOS Seatbelt deny network* plus Python socket audit",
            "sandbox_profile_sha256": digest(WORK / f"{phase}.sb"),
            "parquet_physical_reads": proof,
            "post_2021_rows_read": (sum(item["post_2021_rows_read"] for item in proof.values())
                                    if phase != "stage2" else None)}


def frozen_run(phase, attempts):
    started = utc()
    check_control()
    proof = {}
    arrays = load_arrays(phase, proof)
    results = run(phase, RULE, arrays)
    record = phase_info(phase, started, attempts, proof)
    record["result"] = results
    if attempts or record["post_2021_rows_read"]:
        raise RuntimeError("Frozen Stage 1 isolation violated")
    if phase == "canary":
        useful = sum(results["coverage_counts"][f"H{h}_usable"] for h in HORIZONS[:3])
        total = sum(results["coverage_counts"][f"H{h}_matured"] for h in HORIZONS[:3])
        share = useful / total if total else None
        record.update({"quote_proxy_mature_usable": useful, "quote_proxy_mature_denominator": total,
                       "effective_denominator_rate": share,
                       "denominator_basis": "R6 H3/H4/H5 selected mature quotes; no returns computed"})
        record["status"] = "PASS" if share is not None and share >= .80 and results["sessions"] == 10 else "HOLD"
        save_json(CANARY, record)
        print("CANARY", record["status"], f"{useful}/{total}", results["selected_seats"], flush=True)
        if record["status"] != "PASS":
            raise RuntimeError("First-ten-session valid denominator below dispatch cutoff")
        return

    canary = json_load(CANARY)
    if canary["pid"] == os.getpid() or canary["status"] != "PASS" or canary["engine_sha256"] != sources():
        raise RuntimeError("Separate first ten-session context or same engine proof absent")
    preflight = json_load(STAGE0)
    for source in (BASE, POOL):
        item = proof[source.name]
        expected = preflight["parquet_group_plan"][source.name]["dev_groups"]
        if item["allowed_groups"] != expected or item["decoded_rows"] != sum(g["rows"] for g in expected):
            raise RuntimeError("Stage 1 physical row groups differ from signed bounds")
    if any(item["payload_read_blocked_violations"] for item in proof.values()):
        raise RuntimeError("A physical payload read was blocked in Stage 1")
    if any(path.exists() for path in (DICT, FREEZE, FREEZE_SEAL)):
        raise RuntimeError("An existing frozen dictionary or seal must be preserved")
    save_json(DICT, RULE)
    record.update({"status": "PASS", "canary_sha256": digest(CANARY), "stage0_sha256": digest(STAGE0),
                   "dictionary_sha256": digest(DICT), "dictionary_file": DICT.name,
                   "metadata_read_qualification": "Exact trailer plus metadata footer only; no payload byte overlap with any excluded row-group columns.",
                   "preflight_identity_scope": "Controller Stage 0 full opaque byte SHA applies to base/pool/V1.5. Stage 1 never hashes or opens V1.5 or hashes shared base/pool.",
                   "canary_pid": canary["pid"], "cutoff": CUTOFF.isoformat(), "fit_attempts": 0})
    save_json(FREEZE, record)
    with FREEZE_SEAL.open("x") as seal:
        seal.write(digest(FREEZE) + "\n")
    print("FREEZE", record["dictionary_sha256"], results["sessions"], results["triggered_rows"], flush=True)


def json_load(path):
    import json
    return json.loads(path.read_bytes())


def stage2(attempts):
    from tc132_metrics import create_products, load_context, OutcomeBook

    started = utc()
    check_control()
    if digest(FREEZE) != FREEZE_SEAL.read_text().strip():
        raise RuntimeError("Stage 1 seal mismatch")
    freeze = json_load(FREEZE)
    rule = json_load(DICT)
    if (freeze["status"] != "PASS" or freeze["post_2021_rows_read"] != 0 or freeze["network_attempts"]
            or freeze["dictionary_sha256"] != digest(DICT) or freeze["engine_sha256"] != sources()
            or freeze["dispatch_sha256"] != digest(DISPATCH) or freeze["canary_sha256"] != digest(CANARY)):
        raise RuntimeError("Required Stage 1 freeze is absent or changed")
    for source in BASE, POOL:
        if freeze["parquet_physical_reads"][source.name]["file_identity"]["after"] != file_stat(source):
            raise RuntimeError(f"Shared archive changed since physical Stage 1: {source.name}")
    launch = WORK / "STAGE2_EXECUTION_STARTED.json"
    import json
    with launch.open("x") as file:
        json.dump({"started_utc": started, "nonce": uuid.uuid4().hex, "pid": os.getpid(),
                   "freeze_sha256": digest(FREEZE), "dictionary_sha256": digest(DICT)}, file)
    print("STAGE2 single invocation", os.getpid(), flush=True)
    from tc132_inputs import check_pin
    for source in BASE, POOL, V15:
        check_pin(source)
    arrays = load_arrays("stage2", {})
    regimes, old_picks, sidecars = load_context(arrays)
    book = OutcomeBook(arrays, regimes)
    results = run("stage2", rule, arrays, old_picks, book.add)
    create_products(book, results, phase_info("stage2", started, attempts, {}), freeze, sidecars)
    print("STAGE2 outputs generated", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["canary", "stage1", "stage2"])
    args = parser.parse_args()
    if args.phase != os.environ.get("ACT132_ISOLATION_PHASE"):
        raise RuntimeError("The Seatbelt phase differs from CLI")
    attempts = network_guard()
    if args.phase == "stage2":
        stage2(attempts)
    else:
        frozen_run(args.phase, attempts)


if __name__ == "__main__":
    sys.modules["tc132_runner"] = sys.modules[__name__]
    main()
