"""Verify R03 sealed evidence, cash, and common-pool comparison from its outputs."""

from pathlib import Path
import argparse
import json
import math

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from hk058_w16_r03_runner import ARMS, CLOCKS, MAX_DATE, load_r02


KEYS = ["window","group","horizon","clock","book","slippage","lot_policy"]
MONEY = ["cash_before_open","buy_debits","close_credits","cash_after_close","nav"]
FORBIDDEN = [
    "is_18a","sector_l1","sector_l2","sector_breadth_20d","sector_ret_5d","sector_ret_20d","stock_vs_sector_5d",
]


def check_metrics(folder, initial):
    output = pd.read_csv(folder/"three_gate_matrix.csv")
    index = output.set_index(KEYS)
    assert len(index) == 288 and index.index.is_unique
    assert set(output.group) == set(ARMS) and set(output.clock) == set(CLOCKS)
    tape = pq.read_table(folder/"daily_cash_ledger.parquet").to_pandas()
    for field in MONEY:
        tape[field] = tape[field].astype(float)
    assert not tape.duplicated(KEYS+["day"]).any()
    assert pd.to_datetime(tape.day).max() <= MAX_DATE
    group = tape.groupby(KEYS, sort=False)
    prev_close = group.cash_after_close.shift().fillna(initial)
    assert (tape.cash_before_open-prev_close).abs().max() < 1e-5
    terms = tape.cash_before_open - tape.buy_debits + tape.close_credits
    max_residual = (tape.cash_after_close - terms).abs().max()
    assert max_residual < 1e-5
    assert tape.buy_debits.le(tape.cash_before_open + 1e-5).all()
    assert tape.cash_before_open.ge(0).all() and tape.cash_after_close.ge(0).all()
    assert tape.opened_today.between(0,3).all() and tape.open_slots_end.between(0,10).all()
    max_error = 0.
    for key, frame in group:
        reference = index.loc[key]
        nav = np.r_[initial,frame.nav.to_numpy()]
        factors = nav[1:] / nav[:-1]
        maxdd = (1 - nav/np.maximum.accumulate(nav)).max()
        positive = np.flatnonzero(factors > 1)
        dropped = positive[np.argsort(-factors[positive],kind="stable")[:3]]
        factors[dropped] = 1.
        verify = [nav[-1]/initial-1, maxdd, float(factors.prod()-1)]
        archived = reference[["net_return","max_drawdown","top3_factor_set1_net_return"]].to_numpy(dtype=float)
        max_error = max(max_error,float(np.max(abs(archived - verify))))
        assert frame.iloc[-1].open_slots_end == 0
        assert len(frame) == reference.service_days and int(frame.opened_today.sum()) == reference.trades
        assert frame.day.is_monotonic_increasing
    assert max_error < 1e-8
    gates = output.loc[output.group.isin(["A2","P1","P2","P3"])]
    derived = gates.net_return.gt(0) & gates.excess_vs_b0_safe_h20.gt(0) & gates.top3_factor_set1_net_return.gt(0)
    assert derived.eq(gates.three_gates.eq("PASS")).all()
    assert output.loc[output.group.isin(["A1","A3"]), "three_gates"].eq("NO_SAME_MOTHER_POOL_TEST").all()
    arms = pd.read_csv(folder/"arm_selection_audit.csv").set_index("arm")
    assert arms.loc["A2","qualified_signal_keys_and_score_sha256"] == arms.loc["P3","qualified_signal_keys_and_score_sha256"]
    assert arms.loc["A2","executable_d0_count"] == arms.loc["P3","executable_d0_count"]
    assert arms.before_tomb_signal_candidates.ge(arms.signal_count_before_d0_execution).all()
    return len(tape),float(max_residual),max_error


def check_dates(folder):
    m=json.loads((folder/"machine_acceptance.json").read_text(encoding="utf-8"))
    assert m["TOUCH_2026_PLUS_HIST"] == m["2026_file_open_count"] == m["2026_bytes_read"] == m["external_http"] == 0
    assert pd.Timestamp(m["sfc_max_announcement"]) <= MAX_DATE
    assert m["h10_grid"]["max_abs_error_hkd"] == m["h20_grid"]["decoded_max_abs_error_hkd"] == 0.
    assert m["forbidden_column_read_counts"] == dict.fromkeys(FORBIDDEN,0)
    for input_record in m["inputs"].values():
        assert set(input_record["columns"]).isdisjoint(FORBIDDEN)
    roster = pd.read_csv(folder/"new_sfc_notice_hit_roster.csv")
    assert pd.to_datetime(roster.announcement_date).dropna().le(MAX_DATE).all()
    directions = pd.read_csv(folder/"flagged_corp_action_trades.csv")
    for name in ("signal_d0","entry_date","exit_date","exit_observation_date"):
        assert pd.to_datetime(directions[name]).dropna().le(MAX_DATE).all()
    stressed = directions.loc[directions.stress_applied.eq(True)]
    theoretical = stressed.entry_px * (1 + np.minimum(stressed.raw_gross,-.50))
    assert np.isclose(theoretical,stressed.used_nominal_exit_px,atol=1e-7,rtol=0).all()


def main():
    location=Path(__file__).resolve().parent
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("results",type=Path)
    cli.add_argument("--r02-runner",type=Path,default=location.parent/"HK056_W16_R02_20261210/hk056_w16_r02_runner.py")
    args=cli.parse_args()
    frozen=load_r02(args.r02_runner)
    check_dates(args.results)
    count, cash,maxerr = check_metrics(args.results,frozen.INITIAL)
    receipt={"status":"PASS","cash_rows":count,"max_cash_residual_hkd":cash,
             "max_return_drawdown_top3_readback_error":maxerr}
    assert math.isfinite(maxerr)
    frozen.canonical_json(args.results/"writer_tape_readback.json",receipt)
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
