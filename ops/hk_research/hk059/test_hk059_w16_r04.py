"""Read back every HK-059 Module B scenario and exercise locked pattern formulas."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from hk059_w16_r04_runner import CAP, COHORTS, METRIC_KEYS, PROTOTYPES, feature_table, max_drawdown_15


def scenario_bars(count, ignite_at):
    dates = pd.bdate_range("2024-01-02", periods=count)
    close = 10 * np.power(1.006, np.arange(count, dtype=float))
    close[ignite_at] = close[ignite_at-1] * 1.05
    amount = np.where(np.arange(count) < 40, 100., 200.)
    amount[ignite_at] = 400.
    bars = pd.DataFrame({
        "date":dates, "open":close*.997, "high":close*1.002, "low":close*.98,
        "close":close, "amount":amount, "trade":1000,
    })
    return dates,bars


def test_formulas():
    market,bars = scenario_bars(78,77)
    confirmed = feature_table(bars,market)
    t = confirmed.iloc[-1]
    assert t.acc3 and t.acc3_prior5_background
    assert t.ud_amt_ratio_20 == 5 and t.red_ratio_20 == 1
    assert abs(t.ret_1d_t-.05) < 1e-12
    assert t.ignition_amount_to_prior20_median == 2
    actual_prefix = feature_table(bars.iloc[:-1],market[:-1])
    pd.testing.assert_frame_equal(confirmed.iloc[:-1],actual_prefix)
    market, bars = scenario_bars(60,59)
    first_full = feature_table(bars,market)
    t = first_full.iloc[-1]
    assert t.acc1 and not t.acc3_prior5_background and not t.acc3
    missing_day = feature_table(bars.drop(index=50),market)
    assert pd.isna(missing_day.iloc[-1].vol_expand_20_60)
    assert not missing_day.iloc[-1].acc1 and not missing_day.iloc[-1].acc2
    recovery = pd.Series([100,102,120,100,121]+[122]*10,dtype=float)
    assert abs(max_drawdown_15(recovery).iloc[-1] - (100/120-1)) < 1e-12
    unchanged = bars.iloc[:20].copy()
    for field in ("open","high","low","close"):
        unchanged[field] = 100.
    flat = feature_table(unchanged,market[:20])
    assert flat.iloc[-1].vw_clv_15 == 0.


def readback(p):
    cases = pd.read_csv(p/"A_ACC_scenarios.csv")
    assert len(cases) == 576 and not cases.duplicated(METRIC_KEYS).any()
    assert set(cases.prototype) == set(PROTOTYPES) and set(cases.cohort) == set(COHORTS)
    cash=pq.read_table(p/"daily_cash_ledger.parquet").to_pandas()
    fields=("cash_before_open","buy_debits","close_credits","cash_after_close","nav")
    for field in fields:
        cash[field]=cash[field].astype(float)
    assert not cash.duplicated(METRIC_KEYS+["day"]).any()
    assert pd.to_datetime(cash.day).max() <= CAP
    assert cash.cash_before_open.ge(0).all() and cash.cash_after_close.ge(0).all()
    assert cash.buy_debits.le(cash.cash_before_open+1e-5).all()
    assert cash.opened_today.between(0,3).all() and cash.open_slots_end.between(0,10).all()
    grouped=cash.groupby(METRIC_KEYS,sort=False)
    expected_prev=grouped.cash_after_close.shift().fillna(1_000_000)
    assert np.max(abs(expected_prev-cash.cash_before_open)) < 1e-5
    cash_max=float(abs(cash.cash_after_close-(cash.cash_before_open-cash.buy_debits+cash.close_credits)).max())
    assert cash_max < 1e-5
    table=cases.set_index(METRIC_KEYS)
    tape=pq.read_table(p/"A_ACC_all_trade_fills.parquet").to_pandas()
    assert len(tape) == cases.trades.sum()
    for field in ("signal_d0","entry_date","exit_date","exit_observation_date"):
        assert pd.to_datetime(tape[field]).max() <= CAP
    assert tape.entry_date.le(tape.exit_date).all() and tape.exit_observation_date.le(tape.exit_date).all()
    assert (tape.sell_credit_hkd-tape.buy_paid_hkd-tape.net_pnl_hkd).abs().max() < 1e-8
    subtotals=tape.groupby(METRIC_KEYS).agg(trade_count=("code","size"),pnl=("net_pnl_hkd","sum"))
    trade_summary=table.join(subtotals,how="left").fillna({"pnl":0,"trade_count":0})
    assert trade_summary.trades.eq(trade_summary.trade_count).all()
    assert (trade_summary.pnl-(trade_summary.final_nav_hkd-1_000_000)).abs().max() < .002
    maximum_metric_residual=0.
    for key, timeline in grouped:
        pair=table.loc[key]
        nav=np.r_[1_000_000,timeline.nav.to_numpy()]
        factors=nav[1:]/nav[:-1]
        returns=factors-1
        dispersion=returns.std(ddof=1)
        sharpe= (np.sqrt(252)*returns.mean()/dispersion) if dispersion else None
        if sharpe is None:
            assert pd.isna(pair.annualized_sharpe_rf0_252)
        else:
            assert abs(sharpe-pair.annualized_sharpe_rf0_252) < 1e-8
        dd=(1-nav/np.maximum.accumulate(nav)).max()
        good=np.flatnonzero(returns > 0)
        top=good[np.argsort(-returns[good], kind="stable")[:3]]
        factors[top]=1.
        rebuilt=(nav[-1]/1_000_000-1,dd,float(factors.prod()-1))
        original=pair[["net_return","max_drawdown","top3_factor_set1_net_return"]].to_numpy(dtype=float)
        maximum_metric_residual=max(maximum_metric_residual,float(np.max(abs(rebuilt-original))))
        assert timeline.iloc[-1].open_slots_end == 0 and len(timeline) == pair.service_days
        assert int(timeline.opened_today.sum()) == pair.trades
    assert maximum_metric_residual < 1e-8
    robust=cases.net_return.gt(0) & cases.top3_factor_set1_net_return.gt(0)
    locks=cases.assign(qualify=robust).groupby([k for k in METRIC_KEYS if k!="slippage"]).qualify.transform("all")
    assert locks.eq(cases.three_gates_both_costs).all()
    pairs=pd.read_csv(p/"S1_veto_paired_deltas.csv")
    assert len(pairs)==192 and ((pairs.net_return_with_veto-pairs.net_return_no_veto)*100
                               - pairs.with_minus_without_veto_net_pp).abs().max() < 1e-7
    receipt=json.loads((p/"machine_acceptance.json").read_text())
    assert receipt["external_http"] == receipt["TOUCH_2026_PLUS_HIST"] == receipt["2026_file_open_count"] == 0
    assert receipt["2026_bytes_read"] == 0 and not any(receipt["forbidden_column_read_counts"].values())
    return {
        "status":"PASS","cases":len(cases),"daily_cash_rows":len(cash),"closed_trade_rows":len(tape),
        "max_cash_residual_hkd":cash_max,"max_return_drawdown_top3_residual":maximum_metric_residual,
        "max_frozen_source_exit_date":str(pd.to_datetime(tape.exit_date).max().date()),
        "formula_fixture":"PASS","frozen_scenario_cash_and_trade_readback":"PASS",
    }


def verify_unchanged_s1(old, corrected):
    cohorts = ("S1_WITH_VETO", "S1_NO_LOCKUP_VETO")
    checks = {
        "signals": ("A_ACC_unconditional_signals.parquet", ["prototype","cohort","d0_date","code"]),
        "metrics": ("A_ACC_scenarios.csv", METRIC_KEYS),
        "fills": ("A_ACC_all_trade_fills.parquet", METRIC_KEYS + ["entry_date","code"]),
        "cash": ("daily_cash_ledger.parquet", METRIC_KEYS + ["day"]),
        "veto": ("S1_veto_paired_deltas.csv", [name for name in METRIC_KEYS if name != "cohort"]),
    }
    verified = {}
    for name,(filename,sort_keys) in checks.items():
        original = old / filename
        rerun = corrected / filename
        if original.suffix == ".parquet":
            left,right = [pq.read_table(path,filters=[("cohort","in",cohorts)]).to_pandas()
                          for path in (original,rerun)]
        else:
            left,right = [pd.read_csv(path) for path in (original,rerun)]
            if "cohort" in left:
                left = left.loc[left.cohort.isin(cohorts)]
                right = right.loc[right.cohort.isin(cohorts)]
        left = left.sort_values(sort_keys).reset_index(drop=True)
        right = right.sort_values(sort_keys).reset_index(drop=True)
        pd.testing.assert_frame_equal(left,right,check_exact=True)
        verified[name] = {
            "row_count":len(right), "exact":True,
            "cohort_counts":right.cohort.value_counts().to_dict() if "cohort" in right else None,
        }
    return verified


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("results",type=Path)
    cli.add_argument("--previous-s1-reference",type=Path)
    config=cli.parse_args()
    test_formulas()
    report=readback(config.results)
    if config.previous_s1_reference is not None:
        report["unchanged_s1_vs_original_attempt"] = verify_unchanged_s1(config.previous_s1_reference,config.results)
    with (config.results/"writer_tape_readback.json").open("x") as out:
        json.dump(report,out,ensure_ascii=False,indent=2)
    print(json.dumps(report))


if __name__=="__main__":
    main()
