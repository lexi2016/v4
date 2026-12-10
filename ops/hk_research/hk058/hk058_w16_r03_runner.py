"""HK-058 R03 offline ablation on sealed HK050/051/052 historical inputs."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
from collections import Counter
import json
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.csv as arrow_csv
import pyarrow.parquet as pq


ARMS = {
    "B0": ("B0_SAFE_SUBNEW", (20,)),
    "A1": ("A1_SUBNEW_IN_LOCKUP_G4", (20,)),
    "A2": ("A2_SUBNEW_SAFE_G4_H20", (20,)),
    "A3": ("A3_OLDSTOCK_NEWIN_G4_H20", (20,)),
    "P1": ("P1_POCKET_PIVOT", (10, 20)),
    "P2": ("P2_IMPULSE_TIGHT_VCP", (10, 20)),
    "P3": ("P3_SAFE_G4_H10", (10,)),
}
CLOCKS = ("D0_VWAP", "NEXT1_OPEN")
LEGAL_FIELDS = (
    "d1_date", "d1_close", "d1_amount_hkd", "d1_tick_bp", "d1_ret1d",
    "d1_open", "d1_prev_close", "d1_high", "d1_low", "vol_ratio_20d", "d1_clv",
    "dd_from_high_60d", "wy_gap", "range_20d", "ret_5d", "market_breadth_ma20_d1",
    "days_since_last_surge20",
)
NEW_SFC_START = pd.Timestamp("2023-11-18")
MAX_DATE = pd.Timestamp("2025-12-31")


def load_r02(path):
    spec = importlib.util.spec_from_file_location("hk056_w16_r02_runner", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_rows(r02, destination, rows):
    r02.dump_csv(pd.DataFrame(rows), destination)


def read_sfc(path):
    source = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(source, dict):
        source = source.get("sfc_index_embedded", source)
        records = source["records"]
        provenance = {name:source[name] for name in
                      ("official_source_url","historic_legacy_count","official_gap_added","coverage","status")
                      if name in source}
    else:
        records = source
        provenance = "RECORD_LIST"
    assert isinstance(records, list) and records
    normalized = []
    identities = set()
    for row in records:
        code = str(row.get("code") or row["stock_code"]).split(".")[-1].zfill(5)
        announced = pd.Timestamp(row["announcement_date"])
        assert announced == announced.normalize() and announced <= MAX_DATE
        assert len(code) == 5 and code.isdigit()
        identity = code, announced
        if identity in identities:
            continue
        identities.add(identity)
        normalized.append({
            "code": "HK." + code, "announcement_date": announced,
            "source_url": row.get("source_url") or row.get("announcement_link") or row.get("source_ref") or row.get("source") or row.get("url") or "",
        })
    return sorted(normalized, key=lambda row: (row["announcement_date"], row["code"])), provenance


def mask_sfc(panel, records):
    affected = np.zeros(len(panel), dtype=bool)
    verified = panel.eligibility_status.eq("VERIFIED_BUY")
    hit_tape = []
    by_code = panel.groupby("code", sort=False).indices
    for notice in records:
        announced = notice["announcement_date"]
        index = by_code.get(notice["code"], np.empty(0, dtype=int))
        dates = panel.d1_date.iloc[index]
        in_window = (dates.gt(announced) & dates.lt(announced + pd.Timedelta(days=365))).to_numpy()
        index = index[in_window]
        affected[index] = True
        if announced < NEW_SFC_START:
            continue
        matched = panel.iloc[index[verified.iloc[index].to_numpy()]]
        base = {
            "code":notice["code"], "announcement_date":str(announced.date()),
            "source_url":notice["source_url"], "matched_verified_rows":len(matched),
            "first_d1":str(matched.d1_date.min().date()) if len(matched) else None,
            "last_d1":str(matched.d1_date.max().date()) if len(matched) else None,
        }
        hit_tape.append(base)
    return pd.Series(affected, index=panel.index), hit_tape


def read_listings(reader, path):
    assert path.name == "HK058_VERIFIED_LIST_DATES.parquet"
    dates = reader.parquet(path, ["code", "list_date"])
    assert dates.code.is_unique and dates.code.str.fullmatch(r"HK\.\d{5}").all()
    dates["list_date"] = pd.to_datetime(dates.list_date, errors="raise")
    assert dates.list_date.dropna().le(MAX_DATE).all()
    return dates.set_index("code").list_date


def percentile_average(frame, universe, directions):
    eligible = frame.loc[universe]
    return sum(
        eligible.groupby("d0_date", sort=False)[field].rank(pct=True, ascending=ascending)
        for field, ascending in directions.items()
    ) / len(directions)


def signal_masks(r02, frame, flags, intervals, calendar, records, listing_dates):
    panel = frame.loc[frame.d0_date.ge(r02.START)].copy().reset_index(drop=True)
    verified = panel.eligibility_status.eq("VERIFIED_BUY")
    panel["amount_rank"] = panel.loc[verified].groupby("d0_date",sort=False).d1_amount_hkd.rank(pct=True)
    temporary = panel.code.str.fullmatch(r"HK\.(?:029|085)\d{2}")
    red, tape = mask_sfc(panel, records)
    new_notice_red, _ = mask_sfc(panel, [n for n in records if n["announcement_date"] >= NEW_SFC_START])

    clean = verified & ~temporary & ~red
    clean &= panel.d1_close.ge(2) & panel.d1_amount_hkd.ge(15_000_000)
    clean &= panel.d1_tick_bp.between(0,35) & panel.amount_rank.le(.85) & panel.d1_ret1d.abs().lt(.30)

    panel["list_date"] = panel.code.map(listing_dates)
    panel["ipo_age"] = (panel.d1_date - panel.list_date).dt.days
    young = panel.ipo_age.between(15,395)
    lockup = panel.ipo_age.between(150,210) | panel.ipo_age.between(335,395)
    long_trend = panel.wy_gap.gt(0)
    pure_long = clean & long_trend
    steady_context = (
        panel.dd_from_high_60d.ge(-.20) & panel.range_20d.le(.35) & panel.ret_5d.le(.10)
        & panel.d1_clv.ge(.50) & panel.market_breadth_ma20_d1.ge(.50)
    )

    starts = intervals.loc[
        intervals.evidence_grade.eq("OFFICIAL_VERIFIED") & intervals.buy_effective_from.notna(),
        ["code","buy_effective_from"],
    ].groupby("code").buy_effective_from.min()
    first = panel.code.map(starts)
    known = first.ge(r02.START) & panel.d1_date.ge(first)
    panel["td_since_inc"] = np.where(
        known, calendar.searchsorted(panel.d1_date) - calendar.searchsorted(first), np.nan,
    )

    steady = pure_long & steady_context
    young_lockup = young & lockup
    young_safe = young & ~lockup
    old_newin = panel.ipo_age.gt(395) & panel.td_since_inc.between(10,120)
    safe = pure_long & young_safe

    common_rank = {"dd_from_high_60d":True, "range_20d":False, "d1_amount_hkd":True}
    panel["accum_score"] = percentile_average(panel, clean, common_rank)
    candle_span = panel.d1_high - panel.d1_low
    valid_candle = (
        panel.d1_low.gt(0) & candle_span.gt(0)
        & panel.d1_high.ge(panel[["d1_open","d1_close"]].max(axis=1))
        & panel.d1_low.le(panel[["d1_open","d1_close"]].min(axis=1))
    )
    denominator = candle_span.where(valid_candle)
    panel["d1_body_ratio"] = (panel.d1_close - panel.d1_open) / denominator
    panel["d1_upper_wick_ratio"] = (panel.d1_high - panel[["d1_open","d1_close"]].max(axis=1)) / denominator
    pivot_context = (
        panel.market_breadth_ma20_d1.ge(.45) & panel.dd_from_high_60d.ge(-.18)
        & panel.range_20d.le(.35) & panel.ret_5d.between(-.03,.10)
        & panel.vol_ratio_20d.between(1.3,3.5) & panel.d1_ret1d.gt(0)
        & panel.d1_body_ratio.ge(.45) & panel.d1_clv.ge(.65) & panel.d1_upper_wick_ratio.le(.25)
    )
    impulse_context = (
        panel.market_breadth_ma20_d1.ge(.45) & panel.days_since_last_surge20.between(3,25)
        & panel.dd_from_high_60d.ge(-.20) & panel.range_20d.le(.35)
        & panel.ret_5d.between(-.08,.03) & panel.vol_ratio_20d.le(.85) & panel.d1_clv.ge(.50)
    )
    panel["pivot_score"] = percentile_average(panel, safe, {"vol_ratio_20d":True, "d1_clv":True, "range_20d":False})
    panel["impulse_score"] = percentile_average(panel, safe, {"vol_ratio_20d":False, "d1_clv":True, "range_20d":False})

    masks = {
        "B0": (safe, "amount_rank", clean & young_safe),
        "A1": (steady & young_lockup, "accum_score", clean & steady_context & young_lockup),
        "A2": (steady & young_safe, "accum_score", clean & steady_context & young_safe),
        "A3": (steady & old_newin, "accum_score", clean & steady_context & old_newin),
        "P1": (safe & pivot_context, "pivot_score", clean & young_safe & pivot_context),
        "P2": (safe & impulse_context, "impulse_score", clean & young_safe & impulse_context),
        "P3": (steady & young_safe, "accum_score", clean & steady_context & young_safe),
    }
    assert masks["A1"][0].le(steady).all() and masks["A2"][0].le(steady).all()
    assert (masks["A1"][0] | masks["A2"][0]).equals(steady & young)
    assert not (masks["A1"][0] & masks["A2"][0]).any()
    assert masks["A2"][0].equals(masks["P3"][0])
    executable = panel.d0_volume.gt(0) & panel.d0_vwap.gt(0)
    eligible_keys = pd.MultiIndex.from_frame(flags.loc[flags.eligibility_status.eq("VERIFIED_BUY"),r02.KEY])
    next_keys = pd.MultiIndex.from_arrays([panel.next1_date,panel.code])
    panel["next_buy_verified"] = next_keys.isin(eligible_keys)
    picks = {}
    selection = []
    for arm,(mask, rank_field, before_tomb) in masks.items():
        blocked_tomb = before_tomb & ~long_trend
        assert mask.le(before_tomb).all()
        allowed = mask & executable & panel[rank_field].notna()
        picked = panel.loc[allowed].copy()
        picked["score"] = picked[rank_field]
        picked.sort_values(["d0_date","score","code"], ascending=[True,False,True], inplace=True)
        assert picked.wy_gap.gt(0).all() and not picked.code.str.fullmatch(r"HK\.(?:029|085)\d{2}").any()
        if arm != "B0":
            assert picked.dd_from_high_60d.ge(-.20).all()
        signal_csv = picked[r02.KEY+["score"]].to_csv(index=False, float_format="%.17g")
        selection.append({
            "arm":arm, "qualified_signal_keys_and_score_sha256":hashlib.sha256(signal_csv.encode("utf-8")).hexdigest(),
            "before_tomb_signal_candidates":int(before_tomb.sum()),
            "tomb_nonpositive_or_unobserved_wy_removed":int(blocked_tomb.sum()),
            "signal_count_before_d0_execution":int(mask.sum()),
            "executable_d0_count":len(picked),
            "next1_verified_flag_count":int(picked.next_buy_verified.sum()),
        })
        picks[arm] = picked

    assert picks["A2"][r02.KEY+["score"]].equals(picks["P3"][r02.KEY+["score"]])
    assert all(reader_count == 1 for reader_count in
               panel.groupby("d1_date").market_breadth_ma20_d1.nunique())
    age_missing = verified & (panel.list_date.isna() | panel.ipo_age.lt(0))
    coverage = {
        "verified_buy_rows":int(verified.sum()),
        "verified_buy_codes":int(panel.loc[verified,"code"].nunique()),
        "verified_rows_unusable_listing_date":int(age_missing.sum()),
        "verified_codes_missing_listing_date":int(panel.loc[verified & panel.list_date.isna(),"code"].nunique()),
        "verified_rows_negative_ipo_age":int((verified & panel.ipo_age.lt(0)).sum()),
        "clean_rows_after_sfc":int(clean.sum()),
        "sfc_affected_verified_rows":int((red & verified).sum()),
        "new_sfc_affected_verified_rows":int((new_notice_red & verified).sum()),
        "new_sfc_affected_verified_rows_2024_2025":int((new_notice_red & verified & panel.d0_date.ge("2024-01-01")).sum()),
        "new_sfc_notice_count":len(tape),
        "temporary_verified_rows":int((verified & temporary).sum()),
    }
    return picks, selection, coverage, tape


def check_h10_quote_grid(paired):
    usable = paired.loc[paired.h10_exit_date.notna() & paired.h10_price.gt(0),
                        ["h10_exit_date","code","h10_price"]]
    marks = paired.loc[paired.d0_close.gt(0), ["d0_date","code","d0_close"]]
    marks = marks.rename(columns={"d0_date":"h10_exit_date"})
    joined = usable.merge(marks,on=["h10_exit_date","code"],how="inner",validate="many_to_one")
    assert len(joined)
    error = (joined.h10_price - joined.d0_close).abs()
    assert error.max() == 0, {"stage":"H10_NORMALIZED_PRICE", "max":float(error.max()), "mismatches":int(error.gt(0).sum())}
    return {"directly_comparable_rows":len(joined),"h10_label_rows":len(usable),
            "max_abs_error_hkd":float(error.max())}


def lossless_cash_ledger(csv_gz, dst):
    money_columns = ("cash_before_open","buy_debits","close_credits","cash_after_close","nav")
    options = arrow_csv.ConvertOptions(column_types={k:pa.decimal128(20,6) for k in money_columns})
    table = arrow_csv.read_csv(csv_gz, convert_options=options)
    with dst.open("xb") as stream:
        pq.write_table(table,stream,compression="zstd",compression_level=10,use_dictionary=True,
                       write_page_checksum=True,row_group_size=65536)
    assert pq.read_table(dst).equals(table)
    return len(table)


def run_books(r02, picks, calendar, marks, lots, output, sfc_coverage):
    metrics = []
    flagged = []
    admissions = []
    windows = {("OOS_B_SFC_FIXED" if name == "OOS_B" else name): bounds for name,bounds in r02.WINDOWS.items()}
    header = (
        "window,group,horizon,clock,book,slippage,lot_policy,day,cash_before_open,"
        "buy_debits,close_credits,cash_after_close,nav,open_slots_end,opened_today,stale_position_marks\n"
    )
    cash_path = output / "daily_cash_ledger.csv.gz"
    with cash_path.open("xb") as raw:
        with gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0,compresslevel=3) as ledger:
            ledger.write(header.encode("utf-8"))
            for window,(lower,upper) in windows.items():
                first = int(calendar.searchsorted(pd.Timestamp(lower),side="left"))
                last = int(calendar.searchsorted(pd.Timestamp(upper),side="right")) - 1
                before = len(metrics)
                for arm,(name,horizons) in ARMS.items():
                    for horizon in horizons:
                        for clock in CLOCKS:
                            setups, skips = r02.make_setups(picks[arm],calendar,first,last,clock,horizon,marks)
                            axes = {"window":window,"group":arm,"horizon":horizon,"clock":clock}
                            admissions.append({
                                **axes, "setups":sum(map(len,setups.values())),**skips,
                            })
                            for stress,book in ((False,"BOOK_RAW"),(True,"BOOK_CA_ADVERSARIAL")):
                                for ticks in (1,5):
                                    identity = {**axes,"strategy":name,"book":book,
                                                "slippage":f"{ticks}T","lot_policy":"BOARD_LOT"}
                                    result, alerts, days = r02.replay(
                                        setups,calendar,first,last,marks,lots,"BOARD_LOT",ticks,stress,identity,
                                    )
                                    result["sfc_scope"] = sfc_coverage
                                    metrics.append(result)
                                    flagged.extend(alerts)
                                    token = f"{window},{arm},{horizon},{clock},{book},{ticks}T,BOARD_LOT"
                                    cash_lines = [
                                        f"{token},{r02.iso(calendar[i])},{op:.6f},{buy:.6f},{sell:.6f},"
                                        f"{balance:.6f},{nav:.6f},{slots},{opened},{stale}\n"
                                        for i,op,buy,sell,balance,nav,slots,opened,stale in days
                                    ]
                                    ledger.write("".join(cash_lines).encode("utf-8"))
                print(f"{window}: {len(metrics)-before} scenarios",flush=True)
    results = pd.DataFrame(metrics)
    expected = len(windows) * sum(len(h) for _,h in ARMS.values()) * len(CLOCKS) * 2 * 2
    dimensions = ["window","group","horizon","clock","book","slippage","lot_policy"]
    assert len(results) == expected == 288 and not results.duplicated(dimensions).any()
    assert set(results.window) == set(windows) and set(results.group) == set(ARMS)
    assert all(item.get(reason,0) == 0 for item in admissions for reason in (
        "terminal_mark_missing_at_or_after_entry","frozen_exit_price_unavailable",
        "noncausal_or_outside_exit","no_mark_source",
    ))
    for window in windows:
        r02.dump_csv(results.loc[results.window.eq(window)],output/f"window_metrics_{window}.csv")
    alert_columns = [
        "window","group","horizon","clock","strategy","book","slippage","lot_policy","code",
        "signal_d0","entry_date","exit_date","exit_observation_date","quantity","entry_px","raw_exit_px",
        "used_nominal_exit_px","raw_gross","net_pnl_hkd","closed_at_window_end","h20_anom_flag",
        "h20_flag_potential_post_exit","h20_flag_outside_window_excluded","ratio_ge_2p2",
        "jump_observed_days","stress_applied","classification",
    ]
    r02.dump_csv(pd.DataFrame(flagged,columns=alert_columns),output/"flagged_corp_action_trades.csv")
    write_rows(r02, output/"entry_admission_counts.csv", admissions)
    ledger_rows = lossless_cash_ledger(cash_path,output/"daily_cash_ledger.parquet")
    return results, {"scenarios":expected,"daily_ledger_rows":ledger_rows,"flagged_rows":len(flagged)}


def report_deltas(r02, metrics, output):
    pair_dimensions = ["window","clock","book","slippage","lot_policy"]
    b0 = metrics.loc[metrics.group.eq("B0"),pair_dimensions+["net_return"]].rename(
        columns={"net_return":"b0_safe_h20_return"}
    )
    result = metrics.merge(b0,on=pair_dimensions,validate="many_to_one")
    result["excess_vs_b0_safe_h20"] = result.net_return - result.b0_safe_h20_return
    comparable = result.group.isin(("A2","P1","P2","P3"))
    earned = result.net_return.gt(0) & result.excess_vs_b0_safe_h20.gt(0) & result.top3_factor_set1_net_return.gt(0)
    result["three_gates"] = np.where(comparable,np.where(earned,"PASS","FAIL"),"NO_SAME_MOTHER_POOL_TEST")
    result.loc[result.group.eq("B0"),"three_gates"] = "BENCHMARK"
    r02.dump_csv(result,output/"three_gate_matrix.csv")
    a = result.loc[result.group.eq("A1"),pair_dimensions+["net_return","trades"]].rename(
        columns={"net_return":"a1_lockup","trades":"a1_trades"}
    )
    b = result.loc[result.group.eq("A2"),pair_dimensions+["net_return","trades"]].rename(
        columns={"net_return":"a2_safe","trades":"a2_trades"}
    )
    c = result.loc[result.group.eq("A3"),pair_dimensions+["net_return","trades"]].rename(
        columns={"net_return":"a3_old_newin","trades":"a3_trades"}
    )
    holdout = result.loc[result.group.eq("P3"),pair_dimensions+["net_return","trades"]].rename(
        columns={"net_return":"p3_same_signal_h10","trades":"p3_trades"}
    )
    deltas = a.merge(b,on=pair_dimensions,validate="one_to_one").merge(c,on=pair_dimensions,validate="one_to_one")
    deltas = deltas.merge(holdout,on=pair_dimensions,validate="one_to_one")
    deltas["a2_minus_a1_lockup_effect_pp"] = 100*(deltas.a2_safe-deltas.a1_lockup)
    deltas["a2_minus_a3_structural_contrast_pp"] = 100*(deltas.a2_safe-deltas.a3_old_newin)
    deltas["p3_h10_minus_a2_h20_same_signal_pp"] = 100*(deltas.p3_same_signal_h10-deltas.a2_safe)
    r02.dump_csv(deltas,output/"single_variable_and_structural_deltas.csv")


def run(config, r02):
    started = time.monotonic()
    reader = r02.Reader()
    active, archive, owner, out = config.active, config.archive, config.owner, config.out
    source = active / "HK052_ELIGIBILITY_EXEC_CLOCK_20261209/out"
    keys = r02.KEY
    panel = reader.parts(owner/"panels","HK050_RESEARCH_PANEL_*.parquet",keys+list(LEGAL_FIELDS),16)
    flags = reader.parquet(source/"HK052_HK050_ELIGIBILITY_FLAGS.parquet",keys+["eligibility_status"])
    raw_labels = reader.parts(owner/"hk051","HK051_UNGATED_HORIZON_LABELS_*.parquet",keys+r02.LABEL_COLS,4)
    raw_prices = reader.parts(source,"HK052_EXEC_CLOCK_PROXIES_2015_2025_part*.parquet",keys+r02.PRICE_COLS,8)
    intervals = reader.parquet(source/"HK052_SOUTHBOUND_ELIGIBILITY_INTERVALS_2014_2025.parquet",
                               ["code","buy_effective_from","evidence_grade"])
    lots = r02.lot_rows(reader.parquet(source/"HK052_LOT_SIZE.parquet",
                                      ["code","lot_size","as_of_date","evidence_grade"]))
    labels, h20 = r02.validate_exits(raw_labels,raw_prices)
    del raw_labels, raw_prices
    h10 = check_h10_quote_grid(labels)
    assert panel.d1_date.notna().all() and panel.d1_date.lt(panel.d0_date).all()
    assert panel.code.str.fullmatch(r"HK\.\d{5}").all()
    dates = r02.calendar(active,archive,panel)
    frame = r02.one_to_one(r02.one_to_one(panel,flags),labels)
    del panel, labels
    marks, mark_info = r02.build_marks(frame.loc[frame.d0_date.ge(r02.START)],dates)

    records, scope = read_sfc(config.sfc_json)
    listing_dates = read_listings(reader,config.list_dates)
    picks, selection, coverage, sfc_tape = signal_masks(r02,frame,flags,intervals,dates,records,listing_dates)
    assert frame.d0_date.max() == MAX_DATE
    assert all(reader.columns.get(k,0)==0 for k in r02.FORBIDDEN_COLS)
    del frame, flags, intervals
    write_rows(r02,out/"arm_selection_audit.csv",selection)
    r02.dump_csv(pd.DataFrame(sfc_tape,columns=[
        "code","announcement_date","source_url","matched_verified_rows","first_d1","last_d1",
    ]),out/"new_sfc_notice_hit_roster.csv")
    print("key parity:",h20,h10,"input coverage:",coverage,flush=True)

    sfc_scope = "R03_SFC_DATED_ARCHIVE_PLUS_NEW_EVIDENCE"
    metrics, book_info = run_books(r02,picks,dates,marks,lots,out,sfc_scope)
    report_deltas(r02,metrics,out)
    source_info = {
        "sfc_scope":sfc_scope,"sfc_source_coverage":scope,"sfc_policy":"announcement_date < d1_date < announcement_date + 365 days",
        "sfc_max_announcement":max(str(r["announcement_date"].date()) for r in records),
        "sfc_rows":len(records),"sfc_sha256":r02.sha256(config.sfc_json),
        "h10_grid":h10,"h20_grid":h20,"marks":mark_info,"coverage":coverage,
        "r02_reused_script_sha256":r02.sha256(config.r02_runner),
        "book_build":book_info,
        "listing_age_policy":"D1 date minus evidence-backed first listing date, null excluded",
        "accumulation_rank_domain":"daily CLEAN_2025 same domain for A1 A2 A3 and P3, before D0 admission",
        "mechanism_rank_domain":"daily U_SAFE_SUBNEW same domain for P1 P2, before D0 admission",
        "market_breadth":"sealed HK050 market_breadth_ma20_d1",
        "signal_day":"as-of D1 close; D0 VWAP/executability separated from percentile ranks",
        "new_entry_age":"D1 ordinal minus earliest official already-effective BUY session ordinal, A3 only",
        "benchmark":"B0 uses daily VERIFIED_BUY amount rank inside U_SAFE_SUBNEW, H20",
        "benchmark_comparability":"A2/P1/P2/P3 use U_SAFE_SUBNEW; A1/A3 gains against B0 displayed without same-pool gate",
        "structural_contrast":"A3 simultaneously changes age pool and admission by recent official entry; A2 minus A3 is structural",
        "tomb_policy":"All arms wy_gap>0, strategy arms dd_from_high_60d>=-.20 or tighter, no G2 predicate, no D0 negative-gap admission or scoring",
    }
    receipt = r02.model_receipt(reader,{
        "custody":"PARENT_RECHECK","zero_2026_by_scoped_projection":"PASS","zero_static_meta":"PASS",
        "new_sfc_and_listing_coverage":"OUTPUTS_WRITTEN","cash_readback":"TEST_SEPARATELY",
    },source_info,started)
    receipt.update(task="HK-058 v1 W16-R03",strict_a="BLOCKED_STRICT_A_LEAVE_BLANK",result="PARTIAL_FREE_PROXY")
    r02.canonical_json(out/"machine_acceptance.json",receipt)
    print(f"HK058 COMPLETE {book_info}",flush=True)


def configuration():
    path = Path(__file__).resolve().parent
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--active",type=Path,required=True)
    cli.add_argument("--archive",type=Path,required=True)
    cli.add_argument("--owner",type=Path,required=True)
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--sfc-json",type=Path,default=path/"HK058_SFC_CONCENTRATION_UPTO_20251231.json")
    cli.add_argument("--list-dates",type=Path,default=path/"HK058_VERIFIED_LIST_DATES.parquet")
    cli.add_argument("--r02-runner",type=Path,
                     default=path.parent/"HK056_W16_R02_20261210/hk056_w16_r02_runner.py")
    result = cli.parse_args()
    assert result.out.parent.resolve() == path and not result.out.exists()
    assert result.sfc_json.resolve().is_relative_to(path) and result.list_dates.resolve().is_relative_to(path)
    assert result.sfc_json.is_file() and result.list_dates.is_file()
    return result


if __name__ == "__main__":
    config = configuration()
    frozen = load_r02(config.r02_runner)
    config.out.mkdir()
    run(config,frozen)
