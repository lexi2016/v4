"""HK-059 R04 Module B. Locked daily accumulation patterns and frozen cash replay."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

CAP = pd.Timestamp("2025-12-31")
START = pd.Timestamp("2018-01-01")
WINDOWS = {
    "DEV": ("2018-01-01", "2021-12-31"),
    "OOS1": ("2022-01-01", "2023-12-31"),
    "OOS2": ("2024-01-01", "2025-12-31"),
    "OOS_ALL": ("2022-01-01", "2025-12-31"),
}
COHORTS = ("S1_WITH_VETO", "S1_NO_LOCKUP_VETO", "S2_WITH_VETO")
PROTOTYPES = ("A-ACC1", "A-ACC2", "A-ACC3")
CLOCKS = ("D0_VWAP", "NEXT1_OPEN")
RAW_COLUMNS = ["code", "date", "open", "high", "low", "close", "trade", "amount"]
PANEL_FEATURES = [
    "d1_date", "d1_close", "d1_amount_hkd", "d1_tick_bp", "d1_ret1d", "d1_open",
    "d1_prev_close", "d1_low", "d1_clv", "wy_gap", "dd_from_high_60d", "range_20d",
    "ret_5d", "market_breadth_ma20_d1",
]
METRIC_KEYS = ["window", "prototype", "cohort", "horizon", "clock", "book", "slippage", "lot_policy"]
CASH_COLUMNS = [
    *METRIC_KEYS, "day", "cash_before_open", "buy_debits", "close_credits",
    "cash_after_close", "nav", "open_slots_end", "opened_today", "stale_position_marks",
]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def declared_bounded_panel(path):
    parquet = pq.ParquetFile(path, memory_map=False, pre_buffer=False)
    date_column = parquet.schema.names.index("date")
    for i in range(parquet.num_row_groups):
        bounds = parquet.metadata.row_group(i).column(date_column).statistics
        assert bounds and bounds.has_min_max and pd.Timestamp(bounds.max) <= CAP, (path, i)
    return parquet.read(columns=RAW_COLUMNS).to_pandas()


def fallback_bars(config, eligible):
    """Pure 2018–2023 shards and physically selected day groups for 2024–2025."""
    hk002 = config.active / "hk002a"
    source_proofs = []
    periods = []
    for period in ("2018_2021", "2022_2023"):
        source = hk002 / period / "daily_bars.parquet"
        full = declared_bounded_panel(source)
        source_proofs.append({
            "path": str(source), "sha256": digest(source), "rows": len(full),
            "first": str(pd.Timestamp(full.date.min()).date()), "last": str(pd.Timestamp(full.date.max()).date()),
        })
        periods.append(full)
    hk034_home = config.archive / "HK034_PANEL_2015_2025_20261207"
    hk034 = load_module("hk034_bounded_quote_extension", hk034_home / "export_hk034.py")
    extension, proof = hk034.quote_extension(hk002 / "2024_plus" / "daily_bars.parquet")
    original = config.active / "HK052_ELIGIBILITY_EXEC_CLOCK_20261209/evidence/execution.json"
    pinned = json.loads(original.read_text(encoding="utf-8"))["raw_receipt"]["extension"]
    assert proof == pinned
    periods.append(extension)
    raw = pd.concat(periods, ignore_index=True).loc[:, RAW_COLUMNS]
    raw["date"] = pd.to_datetime(raw.date)
    dates = pd.DatetimeIndex(raw.date.unique()).sort_values()
    assert dates.max() == CAP and dates.min() >= START
    raw = raw.loc[raw.code.isin(eligible)].copy()
    if not raw.empty:
        module = config.archive / "HK032_MONSTER_RADAR_V1_20261207/part2_hk031_precision_r1/quote_precision.py"
        decoder = load_module("hk032_nominal_quote_precision",module)
        for field in ("open", "high", "low", "close"):
            raw[field] = decoder.decode(raw[field].to_numpy(dtype=np.float32))[0]
    provenance = {
        "mode": "HK002A_PURE_2018_2023_AND_HK034_BOUNDED_2024_2025",
        "legacy": source_proofs, "extension": {
            k: proof[k] for k in ("first","last","row_groups_opened","excluded_groups","rows","physical_payload_read_bytes")
        },
        "extension_selected_groups_exact_hk052": True,
        "decoder_sha256": digest(module), "warmup_before_2018_available": False,
    }
    return raw, dates, provenance


def sealed_bars(config, eligible):
    if config.raw_history is None:
        return fallback_bars(config, eligible)
    path = config.raw_history
    raw = declared_bounded_panel(path)
    raw["date"] = pd.to_datetime(raw.date)
    dates = pd.DatetimeIndex(raw.date.unique()).sort_values()
    assert dates.max() == CAP and dates.min() <= START
    raw = raw.loc[raw.code.isin(eligible)].copy()
    return raw, dates, {
        "mode":"DATE_CAPPED_LOCAL_COMPLETE_KLINE", "path":str(path),
        "sha256":digest(path), "warmup_before_2018_available":bool(dates.min() < START),
    }


def max_drawdown_15(close):
    values = close.to_numpy(dtype=float)
    result = np.full(values.shape, np.nan)
    if len(values) >= 15:
        windows = np.lib.stride_tricks.sliding_window_view(values, 15)
        highwater = np.maximum.accumulate(windows, axis=1)
        result[14:] = np.min(windows / highwater - 1, axis=1)
    return pd.Series(result,index=close.index)


def feature_table(bars, dates):
    """Index each code against the complete HK market-date clock before rolling."""
    daily = bars.set_index("date").sort_index().reindex(dates)
    op, hi, lo, cl = (daily[name] for name in ("open","high","low","close"))
    geometry = (
        daily[["open","high","low","close"]].gt(0).all(axis=1)
        & hi.ge(daily[["open","close"]].max(axis=1)) & lo.le(daily[["open","close"]].min(axis=1))
    )
    witnessed = geometry & daily.trade.gt(0) & daily.amount.gt(0)
    op, hi, lo, cl = (price.where(geometry) for price in (op,hi,lo,cl))
    # Explicit zero turnover is observed. An absent raw code-date is left unknown.
    amount = daily.amount.where(daily.amount.ge(0))
    amount = amount.where(witnessed | amount.eq(0))
    prev = cl.shift()
    ret1 = cl / prev - 1
    red = witnessed & (cl.gt(op) | (cl.ge(prev) & cl.ge((hi+lo)/2)))
    neutral = witnessed & ~red
    width = hi - lo
    clv = ((2*cl-hi-lo)/width.where(width.gt(0))).where(width.ne(0),0)
    red_mean = amount.where(red,0).rolling(20).sum() / red.rolling(20).sum().replace(0,np.nan)
    non_red_count = neutral.rolling(20).sum()
    normal_mean = amount.where(neutral,0).rolling(20).sum() / non_red_count.replace(0,np.nan)
    traded = witnessed.rolling(20).sum()
    amount_count = amount.notna().rolling(20).sum()
    ud = (red_mean / normal_mean).where(non_red_count.ne(0),5.0).where(traded.ge(18) & amount_count.eq(20))
    ratio = red.rolling(20).mean().where(amount_count.eq(20))
    expand = amount.rolling(20).mean() / amount.shift(20).rolling(40).median().replace(0,np.nan)
    max_ret = ret1.rolling(20).max()
    short_ret = cl / cl.shift(20) - 1
    ma20 = cl.rolling(20).mean()
    dd = max_drawdown_15(cl)
    wclv = (clv.where(witnessed,0)*amount).rolling(15).sum() / amount.rolling(15).sum().replace(0,np.nan)
    pre_surge = cl.shift().rolling(10).max()
    kick = amount / amount.shift().rolling(20).median().replace(0,np.nan)
    common = witnessed & max_ret.lt(.15) & cl.ge(ma20)
    acc1 = common & ratio.ge(.65) & ud.ge(1.50) & expand.between(1.30,3.50) & short_ret.between(.03,.25)
    acc2 = common & wclv.ge(.25) & ratio.ge(.60) & expand.ge(1.30) & dd.ge(-.08)
    history = (acc1 | acc2).shift(1,fill_value=False).rolling(5).max().eq(1)
    acc3 = witnessed & history & ret1.between(.02,.10) & cl.gt(pre_surge) & kick.between(1.50,4.50)
    return pd.DataFrame({
        "raw_d1_close":cl, "raw_d1_amount":amount, "acc1":acc1, "acc2":acc2, "acc3":acc3,
        "red_ratio_20":ratio, "ud_amt_ratio_20":ud, "vol_expand_20_60":expand,
        "ret_20":short_ret, "max_ret1_20":max_ret, "ma20_t":ma20, "max_dd_15":dd,
        "vw_clv_15":wclv, "ret_1d_t":ret1, "prior_close_max_10":pre_surge,
        "ignition_amount_to_prior20_median":kick, "acc3_prior5_background":history,
        "raw_trade_days_last20":traded,
    },index=dates)


def build_features(config, keys):
    eligible = set(keys.code)
    raw, dates, provenance = sealed_bars(config, eligible)
    assert raw.code.str.fullmatch(r"HK\.\d{5}").all()
    assert raw.date.notna().all() and raw.date.max() <= CAP
    assert not raw.duplicated(["code","date"]).any()
    keys_by_code = {code: pd.DatetimeIndex(part.d1_date.unique()) for code, part in keys.groupby("code",sort=False)}
    raw_proof = {"usable_raw_codes":int(raw.code.nunique()),"usable_raw_rows":len(raw)}
    parts = []
    for code, bars in raw.groupby("code", sort=False):
        known = feature_table(bars, dates)
        target = known.loc[known.index.intersection(keys_by_code[code])].rename_axis("d1_date").reset_index()
        target.insert(0,"code",code)
        parts.append(target)
    assert parts
    features = pd.concat(parts,ignore_index=True)
    assert not features.duplicated(["code","d1_date"]).any()
    return features, {
        **provenance, **raw_proof, "market_sessions":len(dates), "market_first":str(dates.min().date()),
        "market_last":str(dates.max().date()), "requested_D1_keys":len(keys), "feature_D1_keys":len(features),
    }


def select_signals(config, r02, r03, frame, flags):
    panel = frame.loc[frame.d0_date.ge(START)].copy().reset_index(drop=True)
    verified = panel.eligibility_status.eq("VERIFIED_BUY")
    panel["amount_rank"] = panel.loc[verified].groupby("d0_date",sort=False).d1_amount_hkd.rank(pct=True)
    source_dir = config.active / "HK058_W16_R03_20261210"
    list_path = source_dir / "HK058_VERIFIED_LIST_DATES.parquet"
    sfc_path = source_dir / "HK058_SFC_CONCENTRATION_UPTO_20251231.json"
    list_dates = r03.read_listings(r02.Reader(),list_path)
    notices, _ = r03.read_sfc(sfc_path)
    red, _ = r03.mask_sfc(panel,notices)
    panel["ipo_age"] = (panel.d1_date - panel.code.map(list_dates)).dt.days

    temporary = panel.code.str.fullmatch(r"HK\.(?:029|085)\d{2}")
    liquidity = (
        panel.d1_close.ge(2) & panel.d1_amount_hkd.ge(15_000_000) & panel.d1_tick_bp.between(0,35)
        & panel.amount_rank.le(.85) & panel.d1_ret1d.abs().lt(.30)
    )
    clean = verified & ~temporary & liquidity & ~red
    steady = (
        panel.wy_gap.gt(0) & panel.dd_from_high_60d.ge(-.20) & panel.range_20d.le(.35)
        & panel.ret_5d.le(.10) & panel.d1_clv.ge(.50) & panel.market_breadth_ma20_d1.ge(.50)
    )
    within_lockup = panel.ipo_age.between(150,210) | panel.ipo_age.between(335,395)
    clean_known_age = clean & panel.ipo_age.ge(0)
    young = panel.ipo_age.between(15,395)
    s1_base = clean_known_age & steady & young
    s2_base = clean_known_age & ~within_lockup
    panel["s1_no_veto"] = s1_base
    panel["s1_with_veto"] = s1_base & ~within_lockup
    panel["s2_with_veto"] = s2_base
    selected = panel.loc[s1_base | s2_base].copy()
    candidate_keys = selected[["code","d1_date"]].drop_duplicates()
    features, raw_provenance = build_features(config,candidate_keys)
    selected = selected.merge(features,on=["code","d1_date"],how="left",validate="many_to_one")
    matched = selected.raw_d1_close.notna() & selected.raw_d1_amount.notna()
    close_consistent = pd.Series(np.isclose(selected.d1_close,selected.raw_d1_close,rtol=0,atol=.001),
                                 index=selected.index)
    amount_consistent = pd.Series(np.isclose(selected.d1_amount_hkd,selected.raw_d1_amount,rtol=1e-6,atol=.005),
                                  index=selected.index)
    consistent = matched & close_consistent & amount_consistent
    exec_d0 = selected.d0_volume.gt(0) & selected.d0_vwap.gt(0)
    lockup = selected.ipo_age.between(150,210) | selected.ipo_age.between(335,395)
    pools = {
        "S1_WITH_VETO": selected.s1_with_veto,
        "S1_NO_LOCKUP_VETO": selected.s1_no_veto,
        "S2_WITH_VETO": selected.s2_with_veto,
    }
    assert (pools["S1_NO_LOCKUP_VETO"] & ~pools["S1_WITH_VETO"]).equals(selected.s1_no_veto & lockup)
    assert not (selected.s2_with_veto & lockup).any()
    assert int(selected.s2_with_veto.sum()) == int(s2_base.sum())
    eligible = pd.MultiIndex.from_frame(flags.loc[flags.eligibility_status.eq("VERIFIED_BUY"),r02.KEY])
    selected["next_buy_verified"] = pd.MultiIndex.from_arrays([selected.next1_date,selected.code]).isin(eligible)
    kept_features = [
        "red_ratio_20","ud_amt_ratio_20","vol_expand_20_60","ret_20","max_ret1_20","ma20_t",
        "max_dd_15","vw_clv_15","ret_1d_t","prior_close_max_10","ignition_amount_to_prior20_median",
        "acc3_prior5_background","raw_trade_days_last20",
    ]
    picks = {}
    audit = []
    features_tape = []
    for cohort, pool in pools.items():
        for proto, column in zip(PROTOTYPES,("acc1","acc2","acc3")):
            known = consistent & selected[column].eq(True) & pool
            observed = selected.loc[known & exec_d0].copy()
            observed["score"] = observed.amount_rank
            observed.sort_values(["d0_date","score","code"],ascending=[True,False,True],inplace=True)
            p = observed[["code","d0_date","d1_date","ipo_age","score",*kept_features]].copy()
            p.insert(0,"cohort",cohort)
            p.insert(0,"prototype",proto)
            features_tape.append(p)
            picks[(proto,cohort)] = observed
            audit.append({
                "prototype":proto,"cohort":cohort,"cohort_gate_rows":int(pool.sum()),
                "cohort_rows_raw_join_consistent":int((pool & consistent).sum()),
                "prototype_signal_rows":int(known.sum()),"after_d0_executability":len(observed),
                "next1_verified":int(observed.next_buy_verified.sum()),
            })
    for proto in PROTOTYPES:
        left = pd.MultiIndex.from_frame(picks[(proto,"S1_WITH_VETO")][r02.KEY])
        right = pd.MultiIndex.from_frame(picks[(proto,"S1_NO_LOCKUP_VETO")][r02.KEY])
        assert left.isin(right).all()
        assert left.isin(pd.MultiIndex.from_frame(picks[(proto,"S2_WITH_VETO")][r02.KEY])).all()
    source_link = {
        "list_dates": str(list_path), "list_sha256":digest(list_path),
        "sfc_notices":len(notices),"sfc_sha256":digest(sfc_path),
        "sfc_max_announcement":str(max(r["announcement_date"] for r in notices).date()),
        "verified_buy_rows":int(verified.sum()),"verified_buy_codes":int(panel.loc[verified,"code"].nunique()),
        "sfc_verified_rows":int((red & verified).sum()),
        "unknown_or_negative_age_clean_steady_rows":int((clean & steady & ~panel.ipo_age.ge(0)).sum()),
        "s1_exact_a2_parent_keys_before_raw_join":int(panel.s1_with_veto.sum()),
        "s1_exact_a2_parent_keys_after_raw_match":int((selected.s1_with_veto & consistent).sum()),
        "full_clean_verified_known_age_before_veto":int(clean_known_age.sum()),
        "s2_full_clean_nonlockup_before_raw_join":int(s2_base.sum()),
        "s2_full_clean_nonlockup_after_raw_match":int((selected.s2_with_veto & consistent).sum()),
        "s2_clean_admitted_without_steady_predicates":int((s2_base & ~steady).sum()),
        "union_s1_no_veto_or_s2_before_raw_join":len(selected),
        "raw_ohlca_join_rows":int(matched.sum()),
        "raw_ohlca_consistent_join_rows":int(consistent.sum()),
        "raw_d1_close_mismatch":int((matched & ~close_consistent).sum()),
        "raw_d1_amount_mismatch":int((matched & ~amount_consistent).sum()),
        "features_all60_amount_known_on_consistent_keys":int((consistent & selected.vol_expand_20_60.notna()).sum()),
        "raw_provenance":raw_provenance,
    }
    return picks, audit, pd.concat(features_tape,ignore_index=True), source_link


def record_replay(r02, setups, dates, first, last, marks, lots, ticks, stress, identity):
    """Capture each immutable R02 sell fill without changing cash-engine logic."""
    original = r02.sell
    fills = []

    def trace_sell(position, calendar, leg_steps, adversarial):
        credit, pnl, friction, used_price = original(position,calendar,leg_steps,adversarial)
        s = position.setup
        fills.append({
            **identity,"code":s.code,"signal_d0":r02.iso(calendar[s.d0]),
            "signal_score":s.score,"entry_date":r02.iso(calendar[s.entry]),
            "exit_date":r02.iso(calendar[s.exit]),"exit_observation_date":r02.iso(calendar[s.exit_mark_day]),
            "quantity":position.quantity,"lot_source":position.size_source,"tick_bp":s.tick_bp,
            "entry_nominal_hkd":s.entry_px,"entry_slipped_hkd":position.slipped_entry,
            "entry_fee_hkd":position.buy_fee,"buy_paid_hkd":position.buy_paid,"exit_raw_hkd":s.exit_px,
            "exit_used_hkd":used_price,"sell_credit_hkd":credit,"net_pnl_hkd":pnl,"friction_bp":friction,
            "terminal_window_exit":s.terminal,"stale_terminal_close":s.terminal and s.exit_mark_day < s.exit,
            "known_h20_anomaly":s.h20_label_flag,"possible_h20_flag_after_exit":s.h20_flag_date_beyond_exit,
            "outside_window_h20_anomaly":s.h20_outside_window,
            "anomaly_pressure_applied":adversarial and s.anomaly,"unresolved_2p2_jump":s.unresolved_jump,
            "mae_proxy_return":s.mae_proxy,"mae_known_full_days":s.observed_mae_full_days,
        })
        return credit, pnl, friction, used_price

    r02.sell = trace_sell
    try:
        result, _, ledger = r02.replay(setups,dates,first,last,marks,lots,"BOARD_LOT",ticks,stress,identity)
    finally:
        r02.sell = original
    assert result["trades"] == len(fills)
    curve = np.r_[r02.INITIAL,[row[5] for row in ledger]]
    changes = curve[1:] / curve[:-1] - 1
    dispersion = changes.std(ddof=1)
    result["annualized_sharpe_rf0_252"] = float(math.sqrt(252)*changes.mean()/dispersion) if dispersion else None
    result["sfc_scope"] = "HK058_OFFICIAL_BOUNDED_SFC_ALL_WINDOWS"
    return result, fills, ledger


def run_grid(r02, r03, picks, dates, marks, lots, output):
    metrics = []
    trades = []
    admissions = []
    cash = output / "daily_cash_ledger.csv.gz"
    with cash.open("xb") as gz_host:
        with gzip.GzipFile(filename="",mode="wb",fileobj=gz_host,mtime=0,compresslevel=3) as stream:
            stream.write((",".join(CASH_COLUMNS)+"\n").encode("utf-8"))
            for window,(start,end) in WINDOWS.items():
                first = int(dates.searchsorted(pd.Timestamp(start),side="left"))
                last = int(dates.searchsorted(pd.Timestamp(end),side="right")) - 1
                for (proto,cohort), candidates in picks.items():
                    for horizon in (10,20):
                        for clock in CLOCKS:
                            setups, skips = r02.make_setups(candidates,dates,first,last,clock,horizon,marks)
                            axes = {"window":window,"prototype":proto,"cohort":cohort,"horizon":horizon,"clock":clock}
                            admissions.append({**axes,"setups":sum(map(len,setups.values())),**skips})
                            for stress,book in ((False,"BOOK_RAW"),(True,"BOOK_CA_ADVERSARIAL")):
                                for ticks in (1,5):
                                    identity = {**axes,"book":book,"slippage":f"{ticks}T","lot_policy":"BOARD_LOT"}
                                    result, fills, ledger = record_replay(
                                        r02,setups,dates,first,last,marks,lots,ticks,stress,identity,
                                    )
                                    metrics.append(result)
                                    trades.extend(fills)
                                    prefix = ",".join(str(identity[k]) for k in METRIC_KEYS)
                                    cash_lines = [
                                        f"{prefix},{r02.iso(dates[i])},{op:.6f},{debit:.6f},{credit:.6f},"
                                        f"{balance:.6f},{nav:.6f},{slots},{opened},{stale}\n"
                                        for i,op,debit,credit,balance,nav,slots,opened,stale in ledger
                                    ]
                                    stream.write("".join(cash_lines).encode("utf-8"))
                print(f"{window} scenario production finished",flush=True)

    complete = pd.DataFrame(metrics)
    assert len(complete) == 576 and not complete.duplicated(METRIC_KEYS).any()
    assert complete.trades.sum() == len(trades)
    assert all(item.get(reason,0) == 0 for item in admissions for reason in (
        "terminal_mark_missing_at_or_after_entry","frozen_exit_price_unavailable",
        "noncausal_or_outside_exit","no_mark_source",
    ))
    complete["net_positive"] = complete.net_return.gt(0)
    complete["top3_neutralized_positive"] = complete.top3_factor_set1_net_return.gt(0)
    complete["per_cost_positive_both"] = complete.net_positive & complete.top3_neutralized_positive
    fixed_axes = [field for field in METRIC_KEYS if field != "slippage"]
    assert complete.groupby(fixed_axes).slippage.nunique().eq(2).all()
    complete["three_gates_both_costs"] = complete.groupby(fixed_axes).per_cost_positive_both.transform("all")
    r02.dump_csv(complete,output/"A_ACC_scenarios.csv")
    scenario_records = json.loads(complete.to_json(orient="records",double_precision=15))
    r02.canonical_json(output/"A_ACC_scenarios.json",scenario_records)
    r02.dump_csv(pd.DataFrame(admissions),output/"entry_admission_counts.csv")
    trade_frame = pd.DataFrame(trades)
    trade_frame.to_parquet(output/"A_ACC_all_trade_fills.parquet",index=False,compression="zstd")
    if not trade_frame.empty:
        alerts = (
            trade_frame.known_h20_anomaly | trade_frame.outside_window_h20_anomaly
            | trade_frame.unresolved_2p2_jump | trade_frame.anomaly_pressure_applied
        )
        r02.dump_csv(trade_frame.loc[alerts],output/"A_ACC_anomaly_trade_fills.csv")
    pairs = complete.loc[complete.cohort.isin(("S1_WITH_VETO","S1_NO_LOCKUP_VETO"))]
    pair_columns = [field for field in METRIC_KEYS if field != "cohort"]
    data = ["net_return","trades","max_drawdown","top3_factor_set1_net_return"]
    paired = pairs.loc[pairs.cohort.eq("S1_WITH_VETO"),pair_columns+data].merge(
        pairs.loc[pairs.cohort.eq("S1_NO_LOCKUP_VETO"),pair_columns+data],
        on=pair_columns,validate="one_to_one",suffixes=("_with_veto","_no_veto"),
    )
    assert len(paired) == 192
    paired["with_minus_without_veto_net_pp"] = 100*(paired.net_return_with_veto-paired.net_return_no_veto)
    r02.dump_csv(paired,output/"S1_veto_paired_deltas.csv")
    rows = r03.lossless_cash_ledger(cash,output/"daily_cash_ledger.parquet")
    return {"scenarios":len(complete),"paired_veto_cells":len(paired),"cash_rows":rows,"trade_fill_rows":len(trades)}


def run(config, r02, r03):
    started = time.monotonic()
    reader = r02.Reader()
    root = config.active / "HK052_ELIGIBILITY_EXEC_CLOCK_20261209/out"
    panel = reader.parts(config.owner/"panels","HK050_RESEARCH_PANEL_*.parquet",r02.KEY+PANEL_FEATURES,16)
    flags = reader.parquet(root/"HK052_HK050_ELIGIBILITY_FLAGS.parquet",r02.KEY+["eligibility_status"])
    raw_labels = reader.parts(config.owner/"hk051","HK051_UNGATED_HORIZON_LABELS_*.parquet",r02.KEY+r02.LABEL_COLS,4)
    raw_prices = reader.parts(root,"HK052_EXEC_CLOCK_PROXIES_2015_2025_part*.parquet",r02.KEY+r02.PRICE_COLS,8)
    lots = r02.lot_rows(reader.parquet(root/"HK052_LOT_SIZE.parquet",
                                      ["code","lot_size","as_of_date","evidence_grade"]))
    labels, h20 = r02.validate_exits(raw_labels,raw_prices)
    del raw_labels,raw_prices
    h10 = r03.check_h10_quote_grid(labels)
    assert panel.d1_date.notna().all() and panel.d1_date.lt(panel.d0_date).all()
    dates = r02.calendar(config.active,config.archive,panel)
    frame = r02.one_to_one(r02.one_to_one(panel,flags),labels)
    del panel,labels
    marks, mark_audit = r02.build_marks(frame.loc[frame.d0_date.ge(START)],dates)
    picks, cohort_audit, features, lineage = select_signals(config,r02,r03,frame,flags)
    del frame,flags
    print("cohort and source audit",json.dumps({"cohorts":cohort_audit,"sources":lineage},ensure_ascii=False),flush=True)
    r02.dump_csv(pd.DataFrame(cohort_audit),config.out/"A_ACC_cohort_counts.csv")
    features.to_parquet(config.out/"A_ACC_unconditional_signals.parquet",index=False,compression="zstd")
    scenarios = run_grid(r02,r03,picks,dates,marks,lots,config.out)
    assert all(reader.columns.get(k,0)==0 for k in r02.FORBIDDEN_COLS)
    receipt = r02.model_receipt(reader,{
        "protected_assets":"PARENT_RECHECK","zero_2026_scoped_quotes":"PASS",
        "zero_static_meta":"PASS","unfitted_rule_grid":"PASS","cash_readback":"TEST_SEPARATELY",
    },{
        "source_lineage":lineage,"opening_and_cash_grid":scenarios,"mark_audit":mark_audit,
        "h10_nominal_price_recovery":h10,"h20_nominal_price_recovery":h20,
        "r02_runner_sha256":digest(config.r02_runner),"r03_runner_sha256":digest(config.r03_runner),
        "raw_rule_clock":"all windows computed on union HK market sessions from complete raw per-code quotes, signal t is sealed D1. ACC3 previous five market sessions exclude t.",
        "drawdown":"minimum close/highwater-1 over the 15-session window; no interpolation for unknown closes",
        "raw_bar_null_policy":"missing native record remains unknown, known zero amount is distinct from unknown. Positive trade bars only count as potential true-red and nonred amounts.",
        "candidate_reconciliation":"no signal when raw D1 close or amount fails sealed HK050 overlap, or raw required windows are insufficient",
        "s1_cohort":"HK058 A2 CLEAN+STEADY, listing age 15–395 on D1. Veto is solely 150–210 and 335–395 inclusive.",
        "s2_cohort":"full CLEAN VERIFIED_BUY, amount rank <=.85 in entire date VERIFIED_BUY; known nonnegative listing age, same lockup veto. No S1 steady conditions.",
        "ranking":"daily D1 turnover rank within VERIFIED_BUY from R03, tie by code. No prototype fitted score.",
        "trade_clock_disclosure":"D1 close sets signal for recorded D0 VWAP or first next exchange Connect execution open. VWAP during D1 is not modeled.",
        "three_gates":"same-window net >0 and Top3-neutralized >0 in both 1T and 5T. Sharpe uses rf0 and sqrt(252).",
        "FIT":0,"production_allowed":False,"buy_gate_updated":False,
        "orders_sent":False,"NOTE":"Module B scope only; independent 101 asset check elsewhere.",
    },started)
    receipt.update(task="HK059 v2 W16-R04 Module B",result="PARTIAL_FREE_PROXY",strict_a="BLOCKED_STRICT_A_LEAVE_BLANK")
    r02.canonical_json(config.out/"machine_acceptance.json",receipt)
    print("HK059 MODULE B COMPLETE",scenarios,flush=True)


def configuration():
    package = Path(__file__).resolve().parent
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--active",type=Path,required=True)
    cli.add_argument("--archive",type=Path,required=True)
    cli.add_argument("--owner",type=Path,required=True)
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--r02-runner",type=Path,
                     default=package.parent/"HK056_W16_R02_20261210/hk056_w16_r02_runner.py")
    cli.add_argument("--r03-runner",type=Path,
                     default=package.parent/"HK058_W16_R03_20261210/hk058_w16_r03_runner.py")
    cli.add_argument("--raw-history",type=Path)
    config = cli.parse_args()
    assert config.out.parent.resolve() == package and not config.out.exists()
    if config.raw_history is not None:
        assert config.raw_history.resolve().is_relative_to(package)
    return config


if __name__ == "__main__":
    config = configuration()
    r02 = load_module("hk056_w16_r02_runner",config.r02_runner)
    r03 = load_module("hk058_w16_r03_runner",config.r03_runner)
    config.out.mkdir()
    run(config,r02,r03)
